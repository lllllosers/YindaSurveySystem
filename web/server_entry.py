"""Frozen Web Server CLI. Contains no GUI, interpreter or external command dependency."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import socket
import sys
import threading

WEB = Path(__file__).resolve().parent
sys.path.insert(0, str(WEB))
sys.path.insert(0, str(WEB / "backend"))


@contextmanager
def exclusive_instance(config):
    """Keep writes and file backup mutually exclusive for this installation."""
    from deployment.service import event_name

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    mutex = kernel.CreateMutexW(None, False, event_name(config, "instance"))
    mutex_error = ctypes.get_last_error()
    if not mutex or mutex_error == 183:
        if mutex:
            kernel.CloseHandle(mutex)
        if mutex_error == 183:
            raise RuntimeError(f"启动互斥锁已存在（请求进程 PID {os.getpid()}）。请等待本安装的后台或备份退出。")
        raise RuntimeError(f"无法创建部署互斥锁，Windows 错误 {mutex_error}。")
    try:
        yield
    finally:
        kernel.CloseHandle(mutex)


def log_bind_failure(config, host, stage, error):
    from deployment.service import ServiceManager

    failure = ServiceManager(config).bind_failure(host, error)
    logging.getLogger(__name__).error("%s 监听失败 · 阶段 %s · 请求进程 PID %s · errno=%s · winerror=%s · %s",
        datetime.now().astimezone().isoformat(timespec="seconds"), stage, os.getpid(),
        failure.errno, failure.winerror, failure)


def open_lan_listeners(config, stack):
    sockets = []
    for host in config.listen_addresses:
        listener = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        try:
            if sys.platform == "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            listener.bind((host, config.web_port))
            listener.listen(2048)
        except OSError as error:
            log_bind_failure(config, host, "实际监听", error)
            listener.close()
            if host != config.office_ip:
                raise
            logging.getLogger(__name__).warning("局域网监听未建立，本机网页继续提供服务。")
        else:
            sockets.append(listener)
    return sockets


def serve(config) -> int:
    from deployment.config import DeploymentConfig
    from deployment.startup_state import check_backend_start, data_path, upgrade_pending

    current, _ = DeploymentConfig.read_runtime(config.config_file, config.install_root)
    if current != config:
        raise RuntimeError("启动期间运行配置已有变化，请重新启动。")
    maintenance_start = check_backend_start(config)
    from deployment.database import preflight
    from deployment.service import event_name, port_bind_error
    import uvicorn
    from app.core.config import settings

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    stop = None
    try:
        preflight(config)
        if not (settings.frontend_dist / "index.html").is_file():
            raise RuntimeError("缺少正式 Vue 页面。")
        if config.network_mode != "lan" and (error := port_bind_error(config.listen_host, config.web_port)) is not None:
            log_bind_failure(config, config.listen_host, "启动预检", error)
            raise RuntimeError("无法绑定 Web 监听地址，请查看服务日志中的端口和进程信息。")
        class SecurityAttributes(ctypes.Structure):
            _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wintypes.BOOL)]

        convert = ctypes.WinDLL("advapi32", use_last_error=True).ConvertStringSecurityDescriptorToSecurityDescriptorW
        convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        descriptor = ctypes.c_void_p()
        # Only the creator, LocalService, SYSTEM and an elevated administrator can signal the stop event.
        if not convert("D:P(A;;GA;;;OW)(A;;GA;;;LS)(A;;GA;;;SY)(A;;0x0002;;;BA)", 1, ctypes.byref(descriptor), None):
            raise RuntimeError(f"无法设置停止事件权限，Windows 错误 {ctypes.get_last_error()}。")
        try:
            attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
            stop = kernel.CreateEventW(ctypes.byref(attributes), True, False, event_name(config, "stop"))
            event_error = ctypes.get_last_error()
        finally:
            kernel.LocalFree.argtypes = [ctypes.c_void_p]
            kernel.LocalFree(descriptor)
        if not stop:
            raise RuntimeError(f"无法创建服务停止事件，Windows 错误 {event_error}。")
        from app.main import app
        if config.network_mode == "lan":
            from deployment.network import OfficeSourceFilter
            app = OfficeSourceFilter(app)
        if maintenance_start:
            if maintenance_start == "upgrade":
                app = health_only_until_complete(app, pending=lambda: upgrade_pending(config))
            else:
                app = health_only_until_complete(app, data_path(config))
        logging_config = deepcopy(uvicorn.config.LOGGING_CONFIG)
        for formatter in logging_config["formatters"].values():
            formatter["fmt"] = "%(asctime)s " + formatter["fmt"]
        server = uvicorn.Server(uvicorn.Config(app, host=config.listen_host, port=config.web_port,
            proxy_headers=False, workers=1, timeout_graceful_shutdown=30, log_config=logging_config))
        def watch():
            while not finished.is_set():
                if kernel.WaitForSingleObject(stop, 250) == 0:
                    server.should_exit = True
                    return
        finished = threading.Event()
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            with ExitStack() as sockets_stack:
                sockets = open_lan_listeners(config, sockets_stack) if config.network_mode == "lan" else None
                server.run(sockets=sockets)
        finally:
            finished.set()
            watcher.join(2)
        return 0 if server.started else 1
    finally:
        if stop:
            kernel.CloseHandle(stop)


def health_only_until_complete(app, journal=None, *, pending=None):
    from starlette.responses import JSONResponse
    from deployment.config import path_present

    health_paths = {"/api/v1/health", "/api/v1/health/database"}
    pending = pending or (lambda: path_present(journal))
    open_for_business = False

    async def gated(scope, receive, send):
        nonlocal open_for_business
        if not open_for_business and scope["type"] in {"http", "websocket"}:
            open_for_business = not pending()
            if not open_for_business:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1013})
                    return
                path = scope["path"]
                if (scope["method"] != "GET" or path not in health_paths
                        or scope.get("raw_path", path.encode("utf-8")) != path.encode("utf-8")):
                    await JSONResponse({"detail": "数据维护尚在核验，请稍后重试。"}, status_code=503)(scope, receive, send)
                    return
        await app(scope, receive, send)
    return gated


def maintenance_action(config, action, payload):
    from deployment.backup_database import backup_preflight, create_full_backup, database_operation
    from deployment.startup_state import (check_other_maintenance, data_path, journal_path, read_state,
                                          NETWORK_PENDING)
    from deployment.windows_lock import bind_tool_processes, maintenance_lock

    if read_state(config, journal_path(config)) is not None:
        raise RuntimeError(NETWORK_PENDING)
    check_other_maintenance(config, allow_data=action != "backup")
    bind_tool_processes()
    if action == "backup":
        with maintenance_lock(), exclusive_instance(config):
            check_other_maintenance(config)
            print(f"备份完成：{create_full_backup(config)}")
        return
    if action == "data-preflight":
        if "name" in payload:
            print(database_operation(config, payload["name"], payload["digest"], "check"))
        else:
            print(backup_preflight(config))
        return
    with exclusive_instance(config):
        record = read_state(config, data_path(config))
        if not record:
            raise RuntimeError("缺少本安装的数据维护记录。")
        if action == "data-backup" and record["phase"] == "preparing":
            print(create_full_backup(config, purpose=record["operation"]))
        elif (action in {"data-restore", "data-validate"} and record["phase"] == "changing"
              or action == "data-validate" and record["phase"] in {"target_ready", "rollback_ready"}):
            reverting = record.get("rolling_back") or record["phase"] == "rollback_ready"
            selection = record["safety" if reverting else "selected"]
            print(database_operation(config, selection["name"], selection["digest"],
                                     "restore" if action == "data-restore" else "validate"))
        else:
            raise RuntimeError("数据维护记录与请求阶段不匹配。")


def stop_server(config) -> int:
    from deployment.service import event_name
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenEventW(2, False, event_name(config, "stop"))
    if not handle:
        code = ctypes.get_last_error()
        if code == 2:
            return 0
        raise RuntimeError(f"无法打开停止事件，Windows 错误 {code}。")
    try:
        if not kernel.SetEvent(handle):
            raise RuntimeError(f"无法发送停止事件，Windows 错误 {ctypes.get_last_error()}。")
        return 0
    finally:
        kernel.CloseHandle(handle)


def check_task_form_contract(expected_sha256: str | None) -> None:
    from app.services.survey_task_service import load_form_contract
    from shared.forms.engineering.registry import get_engineering_form_definitions

    items, version, digest = load_form_contract()
    identity_fields = ("form_code", "form_number", "form_name", "asset_type")
    actual = [tuple(item[field] for field in identity_fields) for item in items]
    definitions = get_engineering_form_definitions()
    expected = [tuple(getattr(form, field) for field in identity_fields) for form in definitions]
    if len(actual) != 14 or actual != expected or version != "2026-09-v1.2.0":
        raise RuntimeError("Task form contract identities or version do not match the formal registry.")
    if expected_sha256 is not None and digest != expected_sha256:
        raise RuntimeError("Task form contract SHA-256 does not match the build input.")
    print(f"Task form contract: {len(items)} forms, {version}, SHA-256 {digest}")


def main() -> int:
    if getattr(sys, "frozen", False):
        sys.dont_write_bytecode = True
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path)
    parser.add_argument("--expected-form-contract-sha256")
    group = parser.add_mutually_exclusive_group(required=True)
    for action in ("serve", "stop", "check", "initialize", "smoke-test", "diagnose", "status", "backup",
                   "upgrade-worker", "upgrade-smoke-test",
                   "data-preflight", "data-backup", "data-restore", "data-validate", "provision", "postgres-check"):
        group.add_argument("--" + action, action="store_true")
    args = parser.parse_args()
    if args.upgrade_smoke_test:
        os.environ.update(DB_PASSWORD="upgrade-smoke-only-secret", APP_ENV="test")
        from deployment.upgrade_worker import smoke_test
        smoke_test()
        return 0
    if args.smoke_test:
        # Import real binary dependencies and resource readers without any database connection.
        os.environ["DB_PASSWORD"] = "smoke-test-only-secret"
        os.environ["APP_ENV"] = "test"
        from app.main import app
        from app.db.base import Base
        from app.core.config import settings
        from deployment.database import migration_config
        from alembic.script import ScriptDirectory
        from app.services.master_data_service import load_contract
        from app.services.original_form_export import REPOSITORY_ROOT
        assert (settings.frontend_dist / "index.html").is_file()
        assert len(list((REPOSITORY_ROOT / "templates" / "excel").glob("form_2_*_V1.xlsx"))) == 14
        check_task_form_contract(args.expected_form_contract_sha256)
        assert load_contract()[0]["departments"]
        assert ScriptDirectory.from_config(migration_config()).get_current_head()
        print("Web Server binary/resources smoke test passed.")
        return 0
    from deployment.config import DeploymentConfig, safe_error
    from deployment.windows_lock import MaintenancePermissionError, require_maintenance_admin
    try:
        action = next((name for name in ("backup", "data-preflight", "data-backup", "data-restore", "data-validate")
                       if getattr(args, name.replace("-", "_"))), None)
        if action:
            if action != "data-preflight":
                require_maintenance_admin()
            raw = sys.stdin.read(16384) if action != "backup" else ""
            payload = json.loads(raw) if raw else {}
            # Checking a selected archive writes a schema snapshot in the private config directory.
            if action == "data-preflight" and "name" in payload:
                require_maintenance_admin()
        if not args.config or not args.config.is_absolute() or not args.config.is_file():
            raise ValueError("缺少正式运行配置。")
        install_root = Path(sys.executable).resolve().parents[2] if getattr(sys, "frozen", False) and not args.upgrade_worker else None
        config, values = DeploymentConfig.read_runtime(args.config, install_root)
        # A service always uses its own file, never ambient developer DB_* or cwd .env.
        for key in ("APP_ENV", "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DATA_ROOT", "DATA_LAYOUT",
                    "INSTALLATION_ID", "PG_BIN", "SESSION_COOKIE_SECURE", "ENABLE_HSTS", "TRANSPORT_MODE", "ALLOWED_HOSTS", "REGISTRATION_MODE"):
            os.environ.pop(key, None)
        for key in tuple(os.environ):
            if key.upper().startswith("PG") and key != "PG_BIN":
                os.environ.pop(key)
        os.environ.update({k: v for k, v in values.items() if v is not None})
        os.environ.update({key.upper(): str(value) for key, value in asdict(config).items()})
        os.environ["YINDA_CONFIG_FILE"] = str(args.config)
        if args.upgrade_worker:
            from deployment.upgrade_worker import run_worker
            from deployment.upgrade_diagnostics import failure_info, write_failure
            from deployment.upgrade_handoff import paths, status
            request = json.loads(sys.stdin.read(16384))
            try:
                return run_worker(config, request)
            except Exception as error:
                record = status(config)
                if record.get("token") == request.get("token"):
                    write_failure(paths(config, record), "entry", failure_info(error, record["phase"], "启动升级执行程序"))
                return 1
        if args.stop:
            return stop_server(config)
        from deployment.database import initialize, preflight
        if args.check:
            print(preflight(config))
        elif args.status:
            from deployment.diagnostics import database_status
            print(json.dumps(database_status(config)))
        elif args.diagnose:
            from deployment.diagnostics import diagnose
            print(json.dumps(diagnose(config), ensure_ascii=False))
        elif action:
            maintenance_action(config, action, payload)
        elif args.provision:
            from deployment.startup_state import check_other_maintenance
            from deployment.provision import create_dedicated_database
            check_other_maintenance(config)
            print(create_dedicated_database(config, json.loads(sys.stdin.read(16384))))
        elif args.postgres_check:
            from deployment.provision import check_postgres
            payload = sys.stdin.read(16384)
            print(check_postgres(config, json.loads(payload) if payload else None))
        elif args.initialize:
            from deployment.startup_state import check_other_maintenance
            check_other_maintenance(config)
            payload = json.loads(sys.stdin.read(16384))
            print(initialize(config, payload["mode"], payload["username"], payload["password"]))
        else:
            with exclusive_instance(config):
                return serve(config)
        return 0
    except MaintenancePermissionError as exc:
        print(str(exc))
        return 1
    except Exception as exc:
        print(safe_error(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
