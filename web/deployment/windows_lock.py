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


def exclusive_maintenance(operation):
    @wraps(operation)
    def wrapped(*args, **kwargs):
        if os.name == "nt" and not ctypes.windll.shell32.IsUserAnAdmin():
            raise PermissionError("此操作需要 Windows 管理员权限，请重新打开正式控制台并批准 UAC 请求。")
        with maintenance_lock():
            return operation(*args, **kwargs)
    return wrapped
