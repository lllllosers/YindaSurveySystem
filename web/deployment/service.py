from __future__ import annotations

import ctypes
from ctypes import wintypes
import csv
from dataclasses import dataclass
from datetime import datetime
import errno
import hashlib
from http.client import HTTPConnection, HTTPSConnection, HTTPException, IncompleteRead
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from deployment.config import DeploymentConfig

SERVICE_ID = "YindaWebCenterService"
SERVICE_NAME = "Yinda Web Center"
LEGACY_TASK_NAME = "YindaWebCenter"
LEGACY_TASK_NOTICE = (
    "旧版 YindaWebCenter 计划任务存在时（包括已禁用），部署和启动均会被阻止。"
    "请先确认旧 Web 服务/进程已停止，必要时导出旧任务配置，再由维护人员移除该任务。"
    "本程序不会自动删除历史任务。"
)


class ServiceError(RuntimeError):
    def __init__(self, message, *, result=None, log_dir=None, status=None):
        self.returncode = result.returncode if result is not None else None
        self.status = status
        if result is not None:
            message += f"\n原始退出码：{result.returncode}"
        if status:
            message += (f"\nSCM：{status['state']}，PID {status.get('pid', 0)}，"
                        f"Win32 {status.get('win32_exit', '未知')}，服务退出码 {status.get('service_exit', '未知')}")
        if log_dir:
            message += f"\n日志目录：{log_dir}"
        super().__init__(message)


@dataclass(frozen=True)
class UninstallResult:
    message: str
    archive_pending: bool = False
    archived: bool = False
    diagnostics: str = ""
    retained: bool = False


def run(args, **kwargs):
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    encoding = kwargs.pop("encoding", "mbcs" if os.name == "nt" else "utf-8")
    timeout = kwargs.pop("timeout", 120)
    return subprocess.run([str(a) for a in args], capture_output=True, text=True,
                          encoding=encoding, errors="replace", timeout=timeout, **options, **kwargs)


def lan_ipv4() -> list[str]:
    # Enumerates active adapter unicast addresses; no outbound internet probe.
    if os.name != "nt":
        return []
    class SocketAddress(ctypes.Structure):
        _fields_ = [("address", ctypes.c_void_p), ("length", ctypes.c_int)]
    class Unicast(ctypes.Structure):
        pass
    Unicast._fields_ = [("header", ctypes.c_ulonglong), ("next", ctypes.POINTER(Unicast)), ("socket", SocketAddress)]
    class Adapter(ctypes.Structure):
        pass
    Adapter._fields_ = [("length", wintypes.ULONG), ("index", wintypes.ULONG), ("next", ctypes.POINTER(Adapter)),
        ("name", ctypes.c_char_p), ("unicast", ctypes.POINTER(Unicast)), ("anycast", ctypes.c_void_p),
        ("multicast", ctypes.c_void_p), ("dns", ctypes.c_void_p), ("suffix", ctypes.c_wchar_p),
        ("description", ctypes.c_wchar_p), ("friendly", ctypes.c_wchar_p), ("physical", ctypes.c_ubyte * 8),
        ("physical_length", wintypes.ULONG), ("flags", wintypes.ULONG), ("mtu", wintypes.ULONG),
        ("type", wintypes.ULONG), ("status", ctypes.c_int)]
    api = ctypes.WinDLL("iphlpapi").GetAdaptersAddresses
    api.argtypes = [wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG)]
    api.restype = wintypes.ULONG
    size = wintypes.ULONG(15360)
    for _ in range(3):
        buffer = ctypes.create_string_buffer(size.value)
        result = api(socket.AF_INET, 14, None, buffer, ctypes.byref(size))
        if result != 111:
            break
    if result != 0:
        raise RuntimeError("无法读取有效局域网网卡地址。")
    addresses = []
    adapter = ctypes.cast(buffer, ctypes.POINTER(Adapter))
    while adapter:
        item = adapter.contents
        unicast = item.unicast if item.status == 1 else None
        while unicast:
            address = unicast.contents.socket
            raw = ctypes.string_at(address.address, address.length)
            ip = ipaddress.IPv4Address(raw[4:8])
            if ip.is_private and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                addresses.append(str(ip))
            unicast = unicast.contents.next
        adapter = item.next
    return sorted(set(addresses))


def probe_health(url: str, route: str, installation_id: str) -> dict:
    result = {"time": datetime.now().astimezone().isoformat(), "route": route, "http_status": None,
              "ok": False, "phase": "request_build"}
    connection = None
    try:
        target = urlsplit(url)
        if (target.scheme not in {"http", "https"} or not target.hostname or target.username is not None
                or target.path not in {"", "/"} or target.query or target.fragment):
            raise ValueError("Invalid health endpoint")
        transport = HTTPSConnection if target.scheme == "https" else HTTPConnection
        connection = transport(target.hostname, target.port, timeout=2)
        result["phase"] = "connect"
        connection.connect()
        result["phase"] = "request_send"
        connection.request("GET", route, headers={"Accept": "application/json", "Connection": "close"})
        result["phase"] = "response_headers"
        with connection.getresponse() as response:
            result["http_status"] = response.status
            if response.status != 200:
                return dict(result, error="HTTPError")
            result["phase"] = "read"
            body = response.read(4097)
            if len(body) <= 4096 and response.length:
                raise IncompleteRead(body, response.length)
        result["phase"] = "parse"
        if len(body) > 4096:
            return dict(result, error="HealthResponseTooLarge")
        payload = json.loads(body)
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            return dict(result, error="UnexpectedHealthResponse")
        result["phase"] = "identity"
        if payload.get("installation_id") != installation_id:
            return dict(result, error="InstallationIdentityMismatch")
        result.update(ok=True, phase="complete")
    except (OSError, ValueError, HTTPException, RecursionError) as exc:
        frame = exc.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        code = frame.tb_frame.f_code
        result.update(error=type(exc).__name__, origin=f"{Path(code.co_filename).name}:{frame.tb_lineno}:{code.co_name}")
        for name in ("errno", "winerror"):
            if isinstance(value := getattr(exc, name, None), int):
                result[name] = value
    finally:
        if connection is not None:
            connection.close()
    return result


def probe_installation_health(config: DeploymentConfig) -> list[dict]:
    identity = config.require_installation_id()
    return [probe_health(config.local_url, path, identity)
            for path in ("/api/v1/health", "/api/v1/health/database")]


def describe_probe(probe: dict) -> str:
    if probe["ok"]:
        return "响应及安装身份已确认"
    return " · ".join(str(value) for value in (probe["phase"], probe.get("http_status"),
                                                probe.get("error"), probe.get("origin")) if value is not None)


def port_bind_error(host: str, port: int) -> OSError | None:
    try:
        with socket.socket() as sock:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind((host, port))
    except OSError as error:
        return error
    return None


def port_available(host: str, port: int) -> bool:
    return port_bind_error(host, port) is None


def excluded_ipv4_port(port):
    if os.name != "nt":
        return None
    try:
        result = run(["netsh.exe", "interface", "ipv4", "show", "excludedportrange", "protocol=tcp"], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    ranges = re.findall(r"(?m)^\s*(\d+)\s+(\d+)\s*\*?\s*$", result.stdout)
    return next((f"{first}–{last}" for first, last in ranges if int(first) <= port <= int(last)), None)


class ListenerBindError(RuntimeError):
    def __init__(self, address, port, error, owners, reserved=None):
        self.address, self.port = address, port
        self.errno, self.winerror = error.errno, getattr(error, "winerror", None)
        code = self.winerror or self.errno
        if code in {10049, errno.EADDRNOTAVAIL}:
            self.bind_reason = "address_unavailable"
            reason = "此监听地址当前不在本机网卡上。请检查网络连接或重新选择网卡。"
        elif reserved:
            self.bind_reason = "excluded_port"
            reason = f"端口落在 Windows 排除范围 {reserved}。请由管理员核对系统保留设置。"
        elif code in {10048, errno.EADDRINUSE} or (code in {10013, errno.EACCES} and owners):
            self.bind_reason = "address_in_use"
            reason = "地址或端口当前无法独占。请核对监听进程，或等待连接关闭后重试。"
        elif code in {10013, errno.EACCES}:
            self.bind_reason = "access_denied"
            reason = "系统拒绝绑定。请核对保留端口、系统策略及监听进程。"
        else:
            self.bind_reason = "other"
            reason = "请查看服务日志并核对网卡状态和 Windows 网络设置。"
        super().__init__(f"Web 无法监听 {address}:{port}（Socket 错误 {code}）。{reason}{owners}")


def current_user_sid():
    result = run(["whoami.exe", "/user", "/fo", "csv", "/nh"], timeout=10)
    row = next(csv.reader(result.stdout.strip().splitlines()), [])
    if result.returncode or len(row) != 2 or not re.fullmatch(r"S-1-\d+(?:-\d+)+", row[1]):
        raise RuntimeError("无法识别当前 Windows 操作员的 SID。")
    return row[1]


def protect_config_acl(path: Path, directory: bool, *, service_access="FRFX", reader_sid=None, inherit_read=True):
    """Replace the private ACL; never inherit data-reader access on credentials."""
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    convert = api.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    get_dacl = api.GetSecurityDescriptorDacl
    get_dacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL),
                         ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
    set_security = api.SetNamedSecurityInfoW
    set_security.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD] + [ctypes.c_void_p] * 4
    set_security.restype = wintypes.DWORD
    inherit = "OICI" if directory else ""
    # OWNER RIGHTS suppresses the owner's implicit WRITE_DAC. An unelevated
    # operator can still own an object created by their elevated token.
    sddl = f"D:P(A;{inherit};FA;;;BA)(A;{inherit};FA;;;SY)(A;{inherit};RC;;;OW)"
    read_inherit = inherit if inherit_read else ""
    if service_access:
        sddl += f"(A;{read_inherit};{service_access};;;LS)"
    if reader_sid:
        sddl += f"(A;{read_inherit};FRFX;;;{reader_sid})"
    descriptor = ctypes.c_void_p()
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        dacl, present, defaulted = ctypes.c_void_p(), wintypes.BOOL(), wintypes.BOOL()
        if not get_dacl(descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not present or not dacl:
            raise RuntimeError("无法读取保护配置所需的访问控制列表。")
        result = set_security(str(path), 1, 0x80000004, None, None, dacl, None)
        if result:
            raise ctypes.WinError(result)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(descriptor)


class ServiceManager:
    def __init__(self, config: DeploymentConfig):
        self.config = config
        self.wrapper = config.install_root / "service" / "YindaWebService.exe"
        self.server = config.install_root / "service" / "YindaWebServer" / "YindaWebServer.exe"

    @property
    def log_dir(self):
        return self.config.data_root / "logs"

    def checked(self, args, message, **kwargs):
        result = run(args, **kwargs)
        if result.returncode:
            raise ServiceError(message, result=result, log_dir=self.log_dir)
        return result

    def protect_config(self):
        private = self.config.config_file.parent
        private.mkdir(parents=True, exist_ok=True)
        try:
            if private.is_symlink() or private.is_junction() or self.config.config_file.is_symlink():
                raise RuntimeError("配置目录或文件不能使用链接。")
            protect_config_acl(private, directory=True)
            if self.config.config_file.is_file():
                protect_config_acl(self.config.config_file, directory=False)
        except OSError as exc:
            raise ServiceError(f"保护运行配置失败，Windows 错误 {exc.winerror}。", log_dir=self.log_dir) from None

    def protect_data_root(self):
        from deployment.backup_files import safe_path
        root = self.config.data_root
        safe_path(root)
        if root == root.parent:
            raise RuntimeError("请选择本系统专用的数据目录，不能使用磁盘根目录。")
        protect_config_acl(root, directory=True, reader_sid=current_user_sid(), inherit_read=False)

    def check_directory_parents(self):
        """Conservatively reject broad delete/ACL rights on parent directories."""
        if os.name != "nt":
            return
        from deployment.backup_files import safe_path
        script = r"""
$ErrorActionPreference = 'Stop'
$sid = $env:YINDA_OPERATOR_SID
$unprivileged = @($sid, 'S-1-1-0', 'S-1-5-11', 'S-1-5-32-545')
foreach ($root in @($env:YINDA_PROGRAM_ROOT, $env:YINDA_DATA_ROOT)) {
    $parent = [IO.Directory]::GetParent($root)
    while ($null -ne $parent) {
        if ($parent.Exists -and $parent.FullName -ne $env:YINDA_PROGRAM_ROOT) {
            $acl = Get-Acl -LiteralPath $parent.FullName
            if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -eq $sid) { exit 2 }
            $rights = 64 -bor 262144 -bor 524288
            if ($null -ne $parent.Parent) { $rights = $rights -bor 65536 }
            foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
                if ($rule.AccessControlType -eq 'Allow' -and !$rule.PropagationFlags.HasFlag([Security.AccessControl.PropagationFlags]::InheritOnly) -and
                    $unprivileged -contains $rule.IdentityReference.Value -and ($rule.FileSystemRights -band $rights)) { exit 2 }
            }
        }
        $parent = $parent.Parent
    }
}
"""
        for root in (self.config.install_root, self.config.data_root):
            if root == root.parent:
                raise RuntimeError("请选择本系统专用目录，不能使用磁盘根目录。")
            safe_path(root, missing=True)
        env = os.environ | {"YINDA_OPERATOR_SID": current_user_sid(), "YINDA_PROGRAM_ROOT": str(self.config.install_root),
                            "YINDA_DATA_ROOT": str(self.config.data_root)}
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = run([powershell, "-NoProfile", "-NonInteractive", "-Command", script], env=env, timeout=20)
        if result.returncode == 2:
            raise RuntimeError("当前上级目录允许普通账号替换系统目录。请选择受保护的程序和数据位置。")
        if result.returncode:
            raise ServiceError("无法确认程序和数据上级目录的保护。", result=result)

    def check_program_scope(self):
        from deployment.backup_files import safe_path
        from deployment.upgrade_package import COMPONENTS
        root = self.config.install_root
        allowed = {name.split("/")[0].casefold() for name in COMPONENTS} | {"config", "releases"}
        if self.config.data_root.is_relative_to(root) and self.config.data_root != root:
            allowed.add(self.config.data_root.relative_to(root).parts[0].casefold())
        if safe_path(root, missing=True) is not None and any(
            item.name.casefold() not in allowed and not re.fullmatch(r"\.upgrade-[0-9a-f]{32}", item.name)
            for item in root.iterdir()
        ):
            raise RuntimeError("请选择本系统专用的程序目录。当前目录包含其他程序或文件。")

    def protect_program_root(self):
        self.check_program_scope()
        protect_config_acl(self.config.install_root, directory=True, reader_sid=current_user_sid())

    def repair_data_permissions(self):
        if not ctypes.windll.shell32.IsUserAnAdmin():
            raise RuntimeError("请以管理员身份运行控制台后修复数据访问权限。")
        cfg = self.config
        self.protect_config()
        sid = current_user_sid()
        operator = "*" + sid
        self.protect_data_root()
        for path, service_access in ((cfg.storage_dir, "M"), (self.log_dir, "M"),
                                     (cfg.data_root / "backups", "RX"), (cfg.data_root / "packages", "RX")):
            if not path.is_dir():
                continue
            if path.is_symlink() or path.is_junction():
                raise RuntimeError(f"数据子目录 {path} 使用链接，请由维护人员单独核对权限。")
            self.checked(["icacls.exe", path, "/grant:r", f"*S-1-5-19:(OI)(CI){service_access}",
                          f"{operator}:(OI)(CI)RX", "/Q"], f"数据子目录 {path} 权限设置失败。")
        return f"已为当前 Windows 用户设置日常读取权限。数据目录：{cfg.data_root}"

    def check_readiness(self) -> dict:
        """Observe the same registered service and listener across both health requests."""
        import psutil

        result = {"ready": False, "reason": "", "service": {"state": "unknown", "owned": False}, "probes": []}
        try:
            state = result["service"] = self.status()
            if not state["owned"] or state["state"] != "running":
                result["reason"] = "本安装的 Windows 服务未确认运行。"
                return result
            before = self.listener_identity(state)
            if before is None:
                result["reason"] = "无法确认监听进程属于本安装的 Windows 服务进程树。"
                return result
            probes = result["probes"] = probe_installation_health(self.config)
            final_state = result["service"] = self.status()
            if not final_state["owned"] or final_state["state"] != "running" or (
                    final_state.get("pid"), final_state.get("account")) != (state.get("pid"), state.get("account")) or (
                    self.listener_identity(final_state) != before):
                result["reason"] = "检查期间 Windows 服务或监听进程身份发生变化。"
            elif not all(probe["ok"] for probe in probes):
                failures = [f"{probe['route']} {describe_probe(probe)}" for probe in probes if not probe["ok"]]
                result["reason"] = "健康检查未通过：" + "；".join(failures)
            else:
                result["ready"] = True
                result["lan_ready"] = self.config.network_mode != "lan" or self.config.office_ip in before[1]
                result["reason"] = ("本安装的 Web 和数据库已就绪。" if result["lan_ready"] else
                                    "本机网页可用。局域网未监听，请在网络访问中检查网卡后应用设置。")
        except (OSError, psutil.Error, subprocess.TimeoutExpired, ValueError) as exc:
            result["reason"] = f"无法完成安装实例就绪检查（{type(exc).__name__}）。"
        return result

    def wait_ready(self, *, timeout=45, interval=1):
        deadline = time.monotonic() + timeout
        log_path = self.log_dir / "startup-probes.log"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as output:
            while True:
                check = self.check_readiness()
                for probe in check["probes"]:
                    output.write(json.dumps(probe, ensure_ascii=False) + "\n")
                if not check["ready"]:
                    output.write(json.dumps({"time": datetime.now().astimezone().isoformat(),
                                             "readiness": check["reason"]}, ensure_ascii=False) + "\n")
                output.flush()
                if check["ready"]:
                    return True
                state = check["service"]
                if state["state"] not in {"unknown", "running"} or (state["state"] == "running" and not state["owned"]):
                    raise ServiceError(check["reason"], status=state, log_dir=self.log_dir)
                if time.monotonic() >= deadline:
                    return False
                time.sleep(interval)

    def bind_failure(self, host, error):
        code = getattr(error, "winerror", None) or error.errno
        owners = self.listener_owners(host)
        reserved = excluded_ipv4_port(self.config.web_port) if code in {10013, errno.EACCES} and not owners else None
        return ListenerBindError(host, self.config.web_port, error, owners, reserved)

    def check_port(self, *, allow_lan_fallback=False):
        for host in self.config.listen_addresses:
            if allow_lan_fallback and self.config.network_mode == "lan" and host == self.config.office_ip:
                continue  # The backend tries the office address independently of loopback.
            if (error := port_bind_error(host, self.config.web_port)) is not None:
                raise self.bind_failure(host, error)

    def listener_owners(self, host=None):
        import psutil

        try:
            sockets = psutil.net_connections(kind="tcp")
        except (OSError, psutil.Error):
            return ""
        owners = set()
        addresses = {host} if host else set(self.config.listen_addresses)
        for connection in sockets:
            if connection.status != psutil.CONN_LISTEN or connection.laddr.port != self.config.web_port:
                continue
            address = connection.laddr.ip
            if "0.0.0.0" not in addresses and address not in addresses | {"0.0.0.0", "::"}:
                continue
            pid = connection.pid
            if pid is None:
                continue
            try:
                owners.add(f"{address} {psutil.Process(pid).name()}（PID {pid}）")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                owners.add(f"{address} PID {pid}")
        return "监听进程：" + "、".join(sorted(owners)) + "。" if owners else ""

    def port_owners(self):
        return self.listener_owners() or "未找到可识别的监听进程。"

    def listener_identity(self, state: dict) -> tuple | None:
        import psutil

        if not state.get("pid") or state.get("account", "").casefold() not in {
                r"nt authority\localservice", "localservice"}:
            return None
        wrapper = psutil.Process(state["pid"])
        if Path(wrapper.exe()) != self.wrapper:
            return None
        addresses = set(self.config.listen_addresses)
        if not self.config.network_mode:
            addresses.add("0.0.0.0")
            if self.config.listen_host == "0.0.0.0":
                addresses.add("127.0.0.1")
        listeners = [(item.laddr.ip, item.pid) for item in psutil.net_connections(kind="tcp4")
                     if item.status == psutil.CONN_LISTEN and item.laddr.port == self.config.web_port
                     and item.laddr.ip in addresses | {"0.0.0.0"}]
        if self.config.network_mode:
            if any(ip == "0.0.0.0" for ip, _ in listeners):
                return None
            pids = {pid for ip, pid in listeners if ip == "127.0.0.1"}
        else:
            pids = {pid for _, pid in listeners}
        if len(pids) != 1 or None in pids:
            return None
        pid = pids.pop()
        listener = psutil.Process(pid)
        args = listener.cmdline()
        if (Path(listener.exe()) != self.server or len(args) != 4 or args[1] != "--config"
                or Path(args[2]) != self.config.config_file or args[3] != "--serve"):
            return None
        ancestry = listener.parents()
        if wrapper not in ancestry or not listener.is_running() or not wrapper.is_running():
            return None
        # Birth times disambiguate reused PIDs. Include intermediate frozen launcher processes.
        lineage = tuple((proc.pid, proc.create_time()) for proc in (listener, *ancestry[:ancestry.index(wrapper) + 1]))
        return lineage, tuple(sorted(ip for ip, owner in listeners if owner == pid))

    def residual_processes(self):
        import psutil

        owned = []
        for proc in psutil.process_iter(["name"]):
            if (proc.info["name"] or "").lower() not in {"yindawebserver.exe", "yindawebservice.exe"}:
                continue
            try:
                image = Path(proc.exe())
                if image == self.wrapper:
                    owned.append((proc.pid, "wrapper"))
                elif image == self.server:
                    args = proc.cmdline()
                    if len(args) != 4 or args[1] != "--config" or Path(args[2]) != self.config.config_file:
                        raise RuntimeError(f"PID {proc.pid} 的运行配置无法确认为本安装，请检查进程归属。")
                    owned.append((proc.pid, args[3]))
            except psutil.NoSuchProcess:
                continue
            except psutil.AccessDenied:
                raise RuntimeError(f"无法确认 PID {proc.pid} 的进程归属，请以管理员身份检查。") from None
        return owned

    def recover_residual(self):
        pids = self.residual_processes()
        if not pids:
            return
        state = self.status()
        if not (state["state"] == "absent" or (state["owned"] and state["state"] == "stopped")):
            raise RuntimeError("SCM 状态已变化，请等待服务状态稳定后重试。")
        if any(action == "--serve" for _, action in pids):
            self.server_action("--stop")
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if not self.residual_processes():
                return
            time.sleep(0.5)
        raise ServiceError(f"未确认本安装后台进程 {pids} 已退出。", log_dir=self.log_dir)

    def uninstall(self):
        if not ctypes.windll.shell32.IsUserAnAdmin():
            raise RuntimeError("请以管理员身份运行控制台后卸载。")
        from deployment.startup_state import check_other_maintenance
        from deployment.uninstall_archive import uninstall
        check_other_maintenance(self.config, allow_archive=True)
        return uninstall(self)

    def retry_archive(self):
        from deployment.uninstall_archive import read_archive
        if read_archive(self.config.install_root) is None:
            raise RuntimeError("没有待处理的卸载归档，请先执行卸载。")
        return self.uninstall()

    @staticmethod
    def _archive_diagnostics(data, destination_parent):
        if os.name != "nt":
            return ""
        import psutil

        lines = []
        try:
            process = psutil.Process()
            cwd = Path(process.cwd()).resolve()
            opened = [item.path for item in process.open_files() if Path(item.path).is_relative_to(data)]
            lines.append(f"控制台工作目录 {cwd}" + ("（位于数据目录内）" if cwd.is_relative_to(data) else ""))
            lines.append("控制台可枚举的打开文件 " + ("、".join(opened) or "未发现数据目录内的文件"))
            lines.append("文件枚举可能不完整，仍需核对其他进程和实际访问权限。")
        except (OSError, psutil.Error) as exc:
            lines.append(f"无法检查控制台文件占用（{type(exc).__name__}）。")
        for label, path in (("源目录", data), ("源目录父级", data.parent), ("目标父目录", destination_parent)):
            try:
                result = run(["icacls.exe", path], timeout=5)
                lines.append(f"{label} {path} 的 ACL（退出码 {result.returncode}）\n{(result.stdout + result.stderr).strip()}")
            except (OSError, subprocess.TimeoutExpired) as exc:
                lines.append(f"无法读取{label} {path} 的 ACL（{type(exc).__name__}）。")
        return "\n\n".join(lines)

    def server_command(self, *args) -> list[str]:
        if self.server.is_file():
            return [str(self.server), "--config", str(self.config.config_file), *args]
        if not getattr(sys, "frozen", False):
            return [sys.executable, str(Path(__file__).resolve().parents[1] / "server_entry.py"),
                    "--config", str(self.config.config_file), *args]
        raise RuntimeError("交付包缺少独立 Web Server 程序。")

    def server_action(self, action: str, *, payload: dict | None = None) -> str:
        stream = {"input": json.dumps(payload)} if payload is not None else {"stdin": subprocess.DEVNULL}
        timeout = {"--backup": 7200, "--status": 12, "--stop": 15}.get(action, 120)
        if action.startswith("--data-"):
            timeout = 7200
        result = run(self.server_command(action), **stream, encoding="utf-8", timeout=timeout)
        if result.returncode:
            # server_entry emits only sanitized operational errors.
            raise ServiceError(result.stdout.strip()[-1800:] or "服务程序检查失败，请查看日志与诊断。",
                               result=result, log_dir=self.log_dir)
        return result.stdout.strip()

    def status(self) -> dict:
        if os.name != "nt":
            return {"state": "unsupported", "owned": False}
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Services\{SERVICE_ID}") as key:
                image = winreg.QueryValueEx(key, "ImagePath")[0].strip()
                account = winreg.QueryValueEx(key, "ObjectName")[0]
                startup = winreg.QueryValueEx(key, "Start")[0]
                try:
                    delayed = winreg.QueryValueEx(key, "DelayedAutostart")[0] == 1
                except FileNotFoundError:
                    delayed = False
        except FileNotFoundError:
            return {"state": "absent", "owned": False}
        # Only our exact registered wrapper may be controlled. No PID killing.
        owned = os.path.normcase(image.strip('"')) == os.path.normcase(str(self.wrapper))
        result = run(["sc.exe", "queryex", SERVICE_ID], timeout=10)
        # queryex returns state, Win32 exit, service exit, checkpoint, wait hint and PID in that order.
        numbers = re.findall(r"^[^:\r\n]+:[ \t]*(0x[\da-fA-F]+|\d+)(?=\s|$)", result.stdout, re.MULTILINE)
        status = {"state": "unknown", "owned": owned, "account": account, "automatic": startup == 2,
                  "start_type": startup,
                  "delayed": startup == 2 and delayed,
                  "query_exit": result.returncode}
        if not result.returncode and len(numbers) >= 7:
            _, state, win32, service, _, _, pid = (int(value, 16 if value.startswith("0x") else 10)
                                                  for value in numbers[:7])
            status.update(state={1: "stopped", 2: "starting", 3: "stopping", 4: "running"}.get(state, "unknown"),
                          pid=pid, win32_exit=win32, service_exit=service)
        return status

    def install_autostart(self) -> str:
        if not self.status()["owned"]:
            raise RuntimeError("请先安装此目录的正式 Windows 服务。")
        self.checked(["sc.exe", "config", SERVICE_ID, "start=", "delayed-auto"], "设置开机自启失败。")
        return "已设置 Windows 服务开机延迟自动启动，无需登录或打开控制台。"

    def legacy_task(self) -> bool:
        result = run(["schtasks.exe", "/Query", "/TN", LEGACY_TASK_NAME, "/XML"])
        if result.returncode == 0:
            return True
        # Missing task is distinguished from denied/failed query through exit + text.
        if any(t in (result.stderr + result.stdout).lower() for t in ("cannot find", "找不到", "不存在")):
            return False
        raise RuntimeError("无法确认旧版 YindaWebCenter 计划任务状态；请用管理员权限检查。")

    def write_xml(self, *, automatic=True) -> None:
        cfg = self.config
        root = ET.Element("service")
        def add(key, value):
            ET.SubElement(root, key).text = str(value)
        add("id", SERVICE_ID)
        add("name", SERVICE_NAME)
        add("description", "引大调查 Web 中心正式后台服务")
        add("executable", self.server)
        add("startarguments", subprocess.list2cmdline(["--config", str(cfg.config_file), "--serve"]))
        add("stopexecutable", self.server)
        add("stoparguments", subprocess.list2cmdline(["--config", str(cfg.config_file), "--stop"]))
        add("workingdirectory", self.server.parent)
        add("startmode", "Automatic" if automatic else "Manual")
        if automatic:
            add("delayedAutoStart", "true")
        if cfg.postgres_service_name:
            add("depend", cfg.postgres_service_name)
        add("stoptimeout", "45 sec")
        account = ET.SubElement(root, "serviceaccount")
        ET.SubElement(account, "domain").text = "NT AUTHORITY"
        ET.SubElement(account, "user").text = "LocalService"
        for delay in (10, 30, 60):
            ET.SubElement(root, "onfailure", action="restart", delay=f"{delay} sec")
        ET.SubElement(root, "onfailure", action="none")
        add("resetfailure", "1 hour")
        add("logpath", cfg.data_root / "logs")
        ET.SubElement(root, "log", mode="roll-by-size")
        from deployment.config import atomic_write
        atomic_write(self.wrapper.with_suffix(".xml"), ET.tostring(root, encoding="unicode"))

    def install(self) -> str:
        from deployment.startup_state import write_install_phase

        if not ctypes.windll.shell32.IsUserAnAdmin():
            raise RuntimeError("安装 Windows 服务需要管理员权限，请右键以管理员身份运行控制台。")
        status = self.status()
        if status["state"] != "absent":
            if not status["owned"]:
                raise RuntimeError("同名服务不属于此安装目录，拒绝修改。")
            if status["state"] != "stopped":
                raise RuntimeError("请先停止本安装的服务，再修复服务配置。")
        if self.legacy_task():
            raise RuntimeError(LEGACY_TASK_NOTICE)
        self.check_port()
        if not self.wrapper.is_file() or not self.server.is_file():
            raise RuntimeError("缺少正式交付程序或 WinSW，请使用完整交付包。")
        self.server_action("--check")
        self.repair_data_permissions()
        self.protect_program_root()
        write_install_phase(self.config, "preparing")
        if status["state"] == "stopped":
            self.checked(["sc.exe", "config", SERVICE_ID, "start=", "demand"], "无法暂停安装期间的自动启动。")
            self.confirm_manual_install()
        self.verify_install_firewall(repair=True)
        self.write_xml(automatic=False)
        if status["state"] == "absent":
            self.checked([self.wrapper, "install"], "WinSW 注册服务失败。")
        self.confirm_manual_install()
        write_install_phase(self.config, "verifying")
        return "Windows 服务和获准规则已核验，综合就绪通过后启用延迟自动启动。"

    def confirm_manual_install(self):
        state = self.status()
        if (not state.get("owned") or state["state"] != "stopped" or state.get("start_type") != 3
                or state.get("account", "").casefold() not in {r"nt authority\localservice", "localservice"}):
            raise RuntimeError("未确认本安装的 LocalService 服务已停止并设为手动启动。")

    def verify_install_firewall(self, *, repair=False):
        if not self.config.network_firewall:
            return
        from deployment.windows_network import Firewall, network_adapters, rule_spec, same_rule

        expected = rule_spec(self.config, network_adapters())
        firewall = Firewall(self.config, self.server)
        previous = firewall.read()
        if repair and not same_rule(previous, expected):
            try:
                if not firewall.write(expected).get("active"):
                    raise RuntimeError("Windows 未确认本安装专属防火墙规则生效。")
            except Exception:
                firewall.write(previous)
                raise
        elif not same_rule(previous, expected) or not previous.get("active"):
            raise RuntimeError("本安装专属防火墙规则未通过核验，请接续安装。")

    def finish_install(self):
        """Finalize only after the caller has confirmed the owned backend is ready."""
        from deployment.startup_state import INSTALL_PENDING, install_phase, write_install_phase

        phase = install_phase(self.config)
        if phase == "preparing":
            raise RuntimeError(INSTALL_PENDING)
        if phase != "verifying":
            return
        try:
            self.verify_install_firewall()
        except (OSError, RuntimeError, ValueError):
            write_install_phase(self.config, "preparing")
            raise
        status = self.status()
        if not status.get("owned") or status["state"] != "running":
            raise RuntimeError("尚未确认本安装服务运行，暂不启用开机自启。")
        self.write_xml()
        self.install_autostart()
        status = self.status()
        if not status.get("owned") or not status.get("delayed"):
            raise RuntimeError("尚未确认 SCM 已启用本安装的延迟自动启动。")
        write_install_phase(self.config, "complete")

    def control(self, action: str, *, verify=True) -> str:
        if action not in {"start", "stop", "restart"}:
            raise ValueError("不支持的服务操作。")
        status = self.status()
        if not status["owned"]:
            raise RuntimeError("服务未安装或不属于此目录，拒绝操作。")
        if action == "start" and status["state"] == "running":
            return self._confirm_started() if verify else "Windows 服务已运行。"
        if action in {"start", "restart"}:
            if self.legacy_task():
                raise RuntimeError(LEGACY_TASK_NOTICE)
        if action == "restart":
            self.control("stop")
            return self.control("start", verify=verify)
        if action == "start":
            if status["state"] == "stopped":
                self.recover_residual()
                self.check_port(allow_lan_fallback=True)
            elif status["state"] != "starting":
                raise ServiceError("无法确认服务已停止，请刷新后重试。", status=status, log_dir=self.log_dir)
            self.server_action("--check")
        result = None
        should_submit = status["state"] not in ({"stopped", "stopping"} if action == "stop" else {"starting"})
        if should_submit:
            result = run(["sc.exe", action, SERVICE_ID], timeout=15)
            if result.returncode and not (action == "stop" and result.returncode == 1062):
                raise ServiceError(f"SCM {action} 请求失败。", result=result, status=self.status(), log_dir=self.log_dir)
        expected = "stopped" if action == "stop" else "running"
        deadline = time.monotonic() + (55 if action == "stop" else 45)
        while time.monotonic() < deadline:
            status = self.status()
            if status["state"] == expected and status["owned"]:
                if action == "stop":
                    self.recover_residual()
                    for _ in range(10):
                        errors = [(host, error) for host in self.config.listen_addresses
                                  if (error := port_bind_error(host, self.config.web_port)) is not None]
                        blocking = [(host, error) for host, error in errors if
                                    (getattr(error, "winerror", None) or error.errno) not in {10049, errno.EADDRNOTAVAIL}]
                        if not blocking:
                            if errors:
                                return "服务已停止。原局域网地址当前不在本机网卡上。"
                            return "服务已停止，监听端口已释放。"
                        time.sleep(0.5)
                    return f"本安装服务与后台进程已停止。{self.bind_failure(*blocking[0])}"
                return self._confirm_started() if verify else "Windows 服务已运行。"
            if action == "start" and status["state"] == "stopped" and status.get("win32_exit"):
                break
            time.sleep(0.5)
        raise ServiceError(f"服务 {action} 未达到预期状态。请检查 WinSW wrapper、out、err 日志及系统事件。",
                           result=result, status=status, log_dir=self.log_dir)

    def _confirm_started(self) -> str:
        if not self.wait_ready():
            raise ServiceError("Windows 服务已启动，但 Web 或数据库就绪尚未确认。可重新检查。",
                               log_dir=self.log_dir)
        return "本安装的 Web 和数据库已就绪。"


def event_name(config: DeploymentConfig, kind: str) -> str:
    token = hashlib.sha256(str(config.config_file.resolve()).lower().encode()).hexdigest()[:24]
    return rf"Global\{SERVICE_ID}-{kind}-{token}"
