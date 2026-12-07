"""Windows named locks for service maintenance and console ownership."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from functools import wraps
import os


class SecurityAttributes(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wintypes.BOOL)]


def api(library, name, result, *arguments):
    function = getattr(ctypes.WinDLL(library, use_last_error=True), name)
    function.restype, function.argtypes = result, arguments
    return function


@contextmanager
def security_attributes(sddl):
    convert = api("advapi32", "ConvertStringSecurityDescriptorToSecurityDescriptorW", wintypes.BOOL,
                  wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p)
    descriptor = ctypes.c_void_p()
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield ctypes.byref(SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False))
    finally:
        api("kernel32", "LocalFree", ctypes.c_void_p, ctypes.c_void_p)(descriptor)


def close_handle(handle):
    api("kernel32", "CloseHandle", wintypes.BOOL, wintypes.HANDLE)(handle)


def wait(handle, timeout=0):
    result = api("kernel32", "WaitForSingleObject", wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD)(handle, timeout)
    if result == 0xFFFFFFFF:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


def acquire_mutex(name, *, source=False):
    create = api("kernel32", "CreateMutexExW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR,
                 wintypes.DWORD, wintypes.DWORD)
    # Real maintenance and elevated consoles can coordinate across administrator accounts.
    acl = "D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;OW)" + ("(A;;0x00100001;;;AU)" if source else "")
    with security_attributes(acl) as attributes:
        handle = create(attributes, name, 0, 0x00100001)  # SYNCHRONIZE | MUTEX_MODIFY_STATE
        error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        if wait(handle) in (0, 0x80):  # includes ownership recovered after a process exited
            return handle
    except OSError:
        close_handle(handle)
        raise
    close_handle(handle)
    return None


def release_mutex(handle):
    try:
        api("kernel32", "ReleaseMutex", wintypes.BOOL, wintypes.HANDLE)(handle)
    finally:
        close_handle(handle)


@contextmanager
def maintenance_lock():
    if os.name != "nt":
        yield
        return
    # There is one SCM service ID per machine, including during first install.
    handle = acquire_mutex(r"Global\YindaWebCenterService-maintenance-v1")
    if not handle:
        raise RuntimeError("另一个进程正在维护 Web Center，请等待该操作结束后重试。")
    try:
        yield
    finally:
        release_mutex(handle)


class MaintenancePermissionError(PermissionError):
    """The Windows token lacks permission for protected maintenance writes."""


def require_maintenance_admin():
    if os.name == "nt" and not ctypes.windll.shell32.IsUserAnAdmin():
        raise MaintenancePermissionError("此操作需要 Windows 管理员权限，请重新打开正式控制台并批准 UAC 请求。")


def exclusive_maintenance(operation):
    @wraps(operation)
    def wrapped(*args, **kwargs):
        require_maintenance_admin()
        with maintenance_lock():
            return operation(*args, **kwargs)
    return wrapped


def bind_tool_processes():
    """Bind a short-lived CLI and its descendants before launching any PG tool."""
    if os.name != "nt":
        return

    class BasicLimits(ctypes.Structure):
        _fields_ = [("per_process", ctypes.c_int64), ("per_job", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
                    ("active_processes", wintypes.DWORD), ("affinity", ctypes.c_size_t),
                    ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class Limits(ctypes.Structure):
        _fields_ = [("basic", BasicLimits), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    job = api("kernel32", "CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = Limits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    configure = api("kernel32", "SetInformationJobObject", wintypes.BOOL, wintypes.HANDLE,
                    ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    assign = api("kernel32", "AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
    current = api("kernel32", "GetCurrentProcess", wintypes.HANDLE)()
    if not configure(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not assign(job, current):
        error = ctypes.get_last_error()
        close_handle(job)
        raise RuntimeError(f"无法保护 PostgreSQL 工具的进程退出（Windows 错误 {error}）。")
    # The kernel closes this non-inheritable handle on CLI exit, including forced termination.
