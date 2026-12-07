"""Read and temporarily suppress the owned Windows service during upgrades."""
import base64
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
from xml.etree import ElementTree

from deployment.network_change import owned_state
from deployment.backup_files import safe_path
from deployment.service import SERVICE_ID, ServiceError
from deployment.upgrade_diagnostics import step
from deployment.upgrade_package import PRODUCT_EXE
from deployment.windows_lock import api


def check_wrapper(manager):
    path = manager.wrapper.with_suffix(".xml")
    safe_path(path)
    cfg = manager.config
    xml = ElementTree.parse(path).getroot()
    expected = {
        "id": SERVICE_ID, "executable": str(manager.server), "stopexecutable": str(manager.server),
        "startarguments": subprocess.list2cmdline(["--config", str(cfg.config_file), "--serve"]),
        "stoparguments": subprocess.list2cmdline(["--config", str(cfg.config_file), "--stop"]),
        "workingdirectory": str(manager.server.parent), "serviceaccount/domain": "NT AUTHORITY",
        "serviceaccount/user": "LocalService", "logpath": str(cfg.data_root / "logs"),
    }
    if xml.tag != "service" or any(xml.findtext(name) != value for name, value in expected.items()):
        raise RuntimeError("WinSW XML 与当前程序、运行配置或 LocalService 不匹配。")


def safety_config(manager):
    import winreg
    current = manager.status()
    if not current["owned"] or current.get("account", "").casefold() not in {"localservice", r"nt authority\localservice"}:
        raise RuntimeError("无法确认本安装的 LocalService 后台归属。")
    if current.get("query_exit") or current.get("state") == "unknown":
        error = ServiceError("无法确认 Windows 后台服务状态。", status=current)
        error.returncode = current.get("query_exit")
        raise error
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Services\{SERVICE_ID}") as key:
        failure = {}
        for name in ("FailureActions", "FailureActionsOnNonCrashFailures"):
            try:
                value, _ = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                value = None
            failure[name] = base64.b64encode(value).decode() if isinstance(value, bytes) else value
    return {"start_type": current["start_type"], "delayed": current["delayed"], "failure": failure}


def set_start_type(manager, start_type, delayed=None):
    text = {2: "delayed-auto" if delayed else "auto", 3: "demand", 4: "disabled"}[start_type]
    with step("设置服务启动类型"):
        manager.checked(["sc.exe", "config", SERVICE_ID, "start=", text], "无法设置升级期间的服务启动类型。")
    with step("核对服务配置"):
        actual = safety_config(manager)
        if delayed is not None and actual["delayed"] != delayed:
            set_delayed_start(delayed)
            actual = safety_config(manager)
        if actual["start_type"] != start_type or (delayed is not None and actual["delayed"] != delayed):
            raise RuntimeError("服务启动类型回读与预期不符。")
    return actual


def set_delayed_start(delayed):
    open_manager = api("advapi32", "OpenSCManagerW", wintypes.HANDLE,
                       wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    open_service = api("advapi32", "OpenServiceW", wintypes.HANDLE,
                       wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD)
    close = api("advapi32", "CloseServiceHandle", wintypes.BOOL, wintypes.HANDLE)
    change = api("advapi32", "ChangeServiceConfig2W", wintypes.BOOL,
                 wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p)
    scm = open_manager(None, None, 0x0001)  # SC_MANAGER_CONNECT
    if not scm:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        service = open_service(scm, SERVICE_ID, 0x0002)  # SERVICE_CHANGE_CONFIG
        if not service:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            value = wintypes.BOOL(delayed)
            if not change(service, 3, ctypes.byref(value)):  # SERVICE_CONFIG_DELAYED_AUTO_START_INFO
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            close(service)
    finally:
        close(scm)


def restore_scm(manager, record):
    before = record["scm"]
    if safety_config(manager)["failure"] != before["failure"]:
        raise RuntimeError("SCM 故障重启配置已变化，请由维护人员核对。")
    if set_start_type(manager, before["start_type"], before["delayed"]) != before:
        raise RuntimeError("SCM 配置回读与维护前不一致。")


def stop_installation(manager, record):
    with step("读取原服务配置"):
        if safety_config(manager)["failure"] != record["scm"]["failure"]:
            raise RuntimeError("原 SCM 故障重启配置已变化。")
    set_start_type(manager, 4)
    if owned_state(manager, recovering=True) != "stopped":
        manager.control("stop")
    if owned_state(manager) != "stopped":
        raise RuntimeError("尚未停止并确认后台写入退出。")
    manager.recover_residual()


def confirm_consoles_closed(config, viewer=None):
    import psutil
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").casefold() != PRODUCT_EXE.casefold():
            continue
        try:
            executable = Path(process.exe())
            arguments = process.cmdline()
            if executable == viewer and "--upgrade-progress" in arguments:
                continue
            homes = [Path(arg) for flag, arg in zip(arguments, arguments[1:]) if flag == "--home"]
            if executable == config.install_root / PRODUCT_EXE or config.install_root in homes:
                raise RuntimeError("安装控制台仍在运行，请关闭后再接续。")
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            raise RuntimeError("无法确认另一控制台的归属，请先关闭其他控制台。") from None
