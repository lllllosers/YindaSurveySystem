from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from deployment.config import DeploymentConfig, atomic_write, safe_error
from deployment.database import check_adoption
from deployment.service import ServiceManager, event_name, port_available
from deployment import service
from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def config(tmp_path):
    return DeploymentConfig(install_root=tmp_path / "引大 程序", data_root=tmp_path / "引大 数据",
        db_password="test-${NO_EXPAND}-pass'\\\"word", allowed_hosts="127.0.0.1,localhost,192.168.1.20")


def test_config_roundtrip_absolute_paths_and_secret(config, monkeypatch, tmp_path):
    config.save()
    monkeypatch.chdir(tmp_path.parent)
    loaded = DeploymentConfig.load(config.install_root)
    assert loaded == config
    assert config.db_password not in repr(loaded)
    assert config.db_password not in (config.install_root / "config/deployment.json").read_text()


def test_first_registration_write_preserves_competing_file(tmp_path):
    path = tmp_path / "runtime.env"
    atomic_write(path, "original", replace_existing=False)
    with pytest.raises(FileExistsError):
        atomic_write(path, "other", replace_existing=False)
    assert path.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("update", [dict(data_root=Path("relative")),
    dict(web_port=0), dict(allowed_hosts="*"), dict(listen_host="8.8.8.8"), dict(db_password="short")])
def test_config_rejects_invalid_values(config, update):
    with pytest.raises(ValueError):
        replace(config, **update).validate()


def test_config_rejects_program_volume_root_as_data_directory(config):
    with pytest.raises(ValueError):
        replace(config, data_root=Path(config.install_root.anchor)).validate()


def test_no_persistent_directory_inside_release(config):
    with pytest.raises(ValueError):
        replace(config, data_root=config.install_root / "service" / "data").validate()


def test_all_business_paths_share_one_base(config):
    settings = Settings(_env_file=None, db_password="test-password", data_root=config.data_root)
    assert settings.storage_dir == config.data_root / "storage"
    assert settings.backups_dir == config.data_root / "backups"
    assert settings.file_base / "storage/tasks/x.ydtask" == settings.storage_dir / "tasks/x.ydtask"


def production(data_root, **kwargs):
    return Settings(_env_file=None, db_password="test-only-password", app_env="production",
        allowed_hosts="testserver,127.0.0.1", data_root=data_root,
        data_layout="flat", installation_id=uuid4().hex, **kwargs)


def test_lan_http_keeps_production_guards(tmp_path):
    settings = production(tmp_path, transport_mode="lan_http", session_cookie_secure=False)
    assert settings.effective_registration_mode == "invite_only"
    app = create_app(settings)
    assert app.docs_url is None and app.openapi_url is None
    client = TestClient(app)
    assert client.get("/api/v1/projects").status_code == 401
    assert client.get("/docs").status_code == 404
    assert client.get("/api/v1/health", headers={"host": "unknown.example"}).status_code == 400
    assert "access-control-allow-origin" not in client.get("/api/v1/health", headers={"origin": "http://localhost:8848"}).headers


@pytest.mark.parametrize("kwargs", [{}, {"transport_mode": "lan_http", "session_cookie_secure": True},
    {"transport_mode": "lan_http", "enable_hsts": True}])
def test_http_requires_explicit_transport_and_valid_cookie_pair(tmp_path, kwargs):
    with pytest.raises(ValidationError, match="SESSION_COOKIE_SECURE"):
        production(tmp_path, **kwargs)


def test_new_deployment_cannot_overwrite_any_table_or_file(config):
    with pytest.raises(RuntimeError, match="已有"):
        check_adoption(config, "new", {"tables": {"users"}, "revision": None})
    config.ensure_directories()
    sentinel = config.storage_dir / "keep.bin"
    sentinel.write_bytes(b"retained")
    with pytest.raises(RuntimeError, match="已有"):
        check_adoption(config, "new", {"tables": set(), "revision": None})
    assert sentinel.read_bytes() == b"retained"


def test_continue_requires_identity_and_storage(config):
    with pytest.raises(RuntimeError, match="标识"):
        check_adoption(config, "continue", {"tables": set(), "revision": None})
    config.save()
    config.state_file.write_text(json.dumps({"database": ["elsewhere", 5432, "wrong"]}))
    with pytest.raises(RuntimeError, match="不匹配"):
        check_adoption(config, "continue", {"tables": set(), "revision": None})
    config.state_file.write_text(json.dumps({"database": [config.db_host, config.db_port, config.db_name],
        "data_root": str(config.data_root.resolve()), "data_layout": config.data_layout,
        "installation_id": config.installation_id, "phase": "initializing"}))
    with pytest.raises(RuntimeError, match="丢失"):
        check_adoption(config, "continue", {"tables": set(), "revision": None})


def test_service_xml_low_privilege_and_graceful_stop(config):
    manager = ServiceManager(config)
    manager.write_xml()
    xml = ET.parse(manager.wrapper.with_suffix(".xml")).getroot()
    assert xml.findtext("id") == service.SERVICE_ID == "YindaWebCenterService"
    assert xml.findtext("name") == "Yinda Web Center"
    assert xml.findtext("serviceaccount/user") == "LocalService"
    assert xml.findtext("startmode") == "Automatic"
    assert "--stop" in xml.findtext("stoparguments")
    assert config.db_password not in manager.wrapper.with_suffix(".xml").read_text(encoding="utf-8")
    assert xml.findall("onfailure")[-1].get("action") == "none"


def test_foreign_service_never_controlled(config, monkeypatch):
    manager = ServiceManager(config)
    monkeypatch.setattr(manager, "status", lambda: {"state": "running", "owned": False})
    monkeypatch.setattr(service, "run", lambda *a, **k: pytest.fail("must not execute"))
    with pytest.raises(RuntimeError, match="不属于"):
        manager.control("stop")


def test_repeated_start_and_busy_port(config, monkeypatch):
    manager = ServiceManager(config)
    monkeypatch.setattr(manager, "status", lambda: {"state": "running", "owned": True})
    monkeypatch.setattr(manager, "wait_ready", lambda: True)
    assert "就绪" in manager.control("start")
    monkeypatch.setattr(manager, "status", lambda: {"state": "stopped", "owned": True})
    monkeypatch.setattr(manager, "legacy_task", lambda: False)
    monkeypatch.setattr(manager, "server_action", lambda action: "ok")
    monkeypatch.setattr(service, "port_bind_error", lambda *a: OSError(10048, "synthetic busy port"))
    with pytest.raises(RuntimeError, match="端口"):
        manager.control("start")


def test_legacy_task_blocks_start(config, monkeypatch):
    manager = ServiceManager(config)
    monkeypatch.setattr(manager, "status", lambda: {"state": "stopped", "owned": True})
    monkeypatch.setattr(manager, "legacy_task", lambda: True)
    with pytest.raises(RuntimeError, match="旧版"):
        manager.control("start")


def test_real_port_occupancy_never_terminates_owner():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        assert not port_available("127.0.0.1", server.getsockname()[1])
        assert server.fileno() >= 0


def test_occupied_port_reports_real_pid_before_deployment_mutates(config, monkeypatch):
    import os
    from deployment import installer

    if sys.platform != "win32":
        pytest.skip("Windows deployment")
    monkeypatch.setattr(installer.ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    monkeypatch.setattr(ServiceManager, "status", lambda self: {"state": "absent", "owned": False})
    monkeypatch.setattr(ServiceManager, "legacy_task", lambda self: False)
    monkeypatch.setattr(installer, "install_payload", lambda *args: pytest.fail("must check port before copying"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        config = replace(config, listen_host="127.0.0.1", web_port=listener.getsockname()[1])
        with pytest.raises(installer.DeploymentError, match=rf"PID {os.getpid()}") as failure:
            installer.deploy(config.install_root, config, "new", "admin", "test-only-password")
        assert failure.value.step == "environment"
        assert not config.config_file.exists()
        with socket.create_connection(("127.0.0.1", config.web_port), timeout=2):
            pass


@pytest.mark.usefixtures("isolated_maintenance_acl")
def test_uninstall_archives_without_touching_database_or_foreign_listener(config, monkeypatch):
    config = replace(config, data_root=config.install_root / "data")
    config.ensure_directories()
    config.save()
    (config.storage_dir / "probe.bin").write_bytes(b"retained")
    (config.data_root / "backups/probe.dump").write_bytes(b"backup")
    manager = ServiceManager(config)
    monkeypatch.setattr(service.ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    present = True
    operations = []
    original_run = service.run

    def delete(args, **kwargs):
        nonlocal present
        if args[0] != "sc.exe":
            return original_run(args, **kwargs)
        operations.append(args)
        present = False
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(manager, "status", lambda: {"owned": present, "state": "stopped" if present else "absent"})
    monkeypatch.setattr(manager, "control", lambda action: operations.append(action))
    monkeypatch.setattr(manager, "recover_residual", lambda: operations.append("confirm absent"))
    monkeypatch.setattr(service, "run", delete)
    result = manager.uninstall()
    assert result.archived, result.message + "\n" + result.diagnostics
    assert operations == ["stop", ["sc.exe", "delete", service.SERVICE_ID], "confirm absent"]
    archive, = config.install_root.parent.glob(config.install_root.name + "-data-*")
    assert (archive / "storage/probe.bin").read_bytes() == b"retained"
    assert (archive / "backups/probe.dump").read_bytes() == b"backup"
    assert not config.data_root.exists()


@pytest.mark.usefixtures("isolated_maintenance_acl")
def test_uninstall_retries_after_open_log_and_preserves_existing_archive(config, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows directory rename with an open child file")
    config = replace(config, data_root=config.install_root / "data")
    config.ensure_directories()
    config.save()
    retained = {"storage/results/survey.bin": b"\x00survey", "backups/database.dump": b"\xffbackup",
                "logs/operations.log": b"test log"}
    for name, contents in retained.items():
        path = config.data_root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)

    now = datetime(2026, 11, 20, 12)
    existing = config.install_root.with_name(config.install_root.name + "-data-" + now.strftime("%Y%m%d-%H%M%S-%f"))
    existing.mkdir()
    (existing / "existing").write_bytes(b"prior archive")
    from deployment import uninstall_archive
    monkeypatch.setattr(uninstall_archive, "datetime", SimpleNamespace(now=lambda: now))
    monkeypatch.setattr(service.ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    manager = ServiceManager(config)
    monkeypatch.setattr(manager, "status", lambda: {"state": "absent", "owned": False})
    monkeypatch.setattr(manager, "recover_residual", lambda: None)
    monkeypatch.setattr(manager, "control", lambda *_: pytest.fail("an absent service must not be stopped"))
    monkeypatch.setattr(manager, "checked", lambda *_: pytest.fail("an absent service must not be deleted"))

    with (config.data_root / "logs/operations.log").open("rb"):
        first = manager.uninstall()
        assert first.archive_pending
        assert "服务已移除，归档待处理" in first.message
        assert str(config.data_root) in first.message
        assert "Windows 错误" in first.message
        assert "源目录" in first.diagnostics and "目标父目录" in first.diagnostics
        assert all((config.data_root / name).read_bytes() == data for name, data in retained.items())
    late_collision = existing.with_name(existing.name + "-1")
    late_collision.mkdir()
    (late_collision / "existing").write_bytes(b"late archive")
    assert manager.retry_archive().archived
    from deployment.uninstall_archive import read_archive
    new_archive = existing.with_name(existing.name + "-2")
    assert read_archive(config.install_root)["target"] == str(new_archive)
    assert (late_collision / "existing").read_bytes() == b"late archive"
    assert all((new_archive / name).read_bytes() == data for name, data in retained.items())
    assert not config.data_root.exists()
    assert list(existing.iterdir()) == [existing / "existing"]
    assert (existing / "existing").read_bytes() == b"prior archive"


def test_event_names_are_install_specific(config):
    assert event_name(config, "stop").startswith(r"Global\YindaWebCenterService-stop-")
    assert event_name(config, "stop") != event_name(replace(config, data_root=config.data_root / "other"), "stop")


@pytest.mark.usefixtures("isolated_maintenance_acl")
def test_uninstall_reopens_after_firewall_and_residual_failures(config, monkeypatch):
    from deployment import windows_network
    from deployment.network import network_values
    from deployment.uninstall_archive import read_archive
    from server_console_core import ServerManager
    config = replace(config, data_root=config.install_root / "data", **network_values("local", 58228))
    config.ensure_directories()
    config.save()
    (config.storage_dir / "proof.bin").write_bytes(b"archive proof")
    monkeypatch.setattr(service.ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    monkeypatch.setattr(ServiceManager, "status", lambda _: {"state": "absent", "owned": False})
    monkeypatch.setattr(ServiceManager, "control", lambda *_: pytest.fail("absent service"))
    phases = []

    class Firewall:
        def __init__(self, *_):
            pass

        def write(self, spec):
            assert spec is None
            phases.append("firewall")
            if phases == ["firewall"]:
                raise RuntimeError("synthetic rule failure")

    def residual(_):
        phases.append("residual")
        if phases.count("residual") == 1:
            raise RuntimeError("synthetic residual")

    monkeypatch.setattr(windows_network, "Firewall", Firewall)
    monkeypatch.setattr(ServiceManager, "recover_residual", residual)
    assert ServerManager(config.install_root).uninstall().archive_pending
    assert read_archive(config.install_root)["phase"] == "firewall"
    assert ServerManager(config.install_root).retry_archive().archive_pending
    assert read_archive(config.install_root)["phase"] == "residual"
    assert (config.storage_dir / "proof.bin").read_bytes() == b"archive proof"
    result = ServerManager(config.install_root).retry_archive()
    assert result.archived and phases == ["firewall", "firewall", "residual", "residual"]
    assert ServerManager(config.install_root).status()["archive"] == result


@pytest.mark.parametrize("enabled", ["true", "false"])
def test_legacy_task_is_blocking_even_when_disabled(config, monkeypatch, enabled):
    calls = []
    def query(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=f"<Task><Settings><Enabled>{enabled}</Enabled></Settings></Task>", stderr="")
    monkeypatch.setattr(service, "run", query)
    assert ServiceManager(config).legacy_task()
    assert calls == [["schtasks.exe", "/Query", "/TN", "YindaWebCenter", "/XML"]]


@pytest.mark.parametrize("message", ["The system cannot find the path specified.", "系统找不到指定的文件。"])
def test_absent_legacy_task_is_not_blocking(config, monkeypatch, message):
    monkeypatch.setattr(service, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=message))
    assert not ServiceManager(config).legacy_task()


def test_legacy_task_query_denied_does_not_proceed(config, monkeypatch):
    monkeypatch.setattr(service, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="Access is denied."))
    with pytest.raises(RuntimeError, match="无法确认"):
        ServiceManager(config).legacy_task()


@pytest.mark.parametrize("operation", ["deploy", "install", "start", "restart"])
def test_legacy_task_notice_is_consistent_without_mutations(config, monkeypatch, operation):
    from deployment import installer
    if sys.platform != "win32":
        pytest.skip("Windows administrator check")
    monkeypatch.setattr(service.ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    monkeypatch.setattr(ServiceManager, "status", lambda self: {"state": "absent" if operation in {"install", "deploy"} else "stopped", "owned": True})
    monkeypatch.setattr(ServiceManager, "legacy_task", lambda self: True)
    monkeypatch.setattr(service, "run", lambda *a, **k: pytest.fail("must not mutate service/task"))
    monkeypatch.setattr(installer, "install_payload", lambda *a: pytest.fail("must not copy payload"))
    monkeypatch.setattr(config, "save", lambda: pytest.fail("must not save configuration"))
    with pytest.raises(RuntimeError) as error:
        if operation == "deploy":
            installer.deploy(config.install_root, config, "new", "admin", "test-only-password")
        elif operation == "install":
            ServiceManager(config).install()
        else:
            ServiceManager(config).control(operation)
    assert service.LEGACY_TASK_NOTICE in str(error.value)
    for text in ("已禁用", "已停止", "导出", "移除", "不会自动删除"):
        assert text in str(error.value)


def test_database_errors_do_not_expose_credentials():
    from sqlalchemy.exc import OperationalError
    assert "password-secret" not in safe_error(OperationalError("dsn password-secret", {}, Exception("password-secret")))


def test_real_legacy_task_detection_and_service_status(config):
    if sys.platform != "win32":
        pytest.skip("Windows-only SCM and Task Scheduler")
    manager = ServiceManager(config)
    status = manager.status()
    assert status["state"] in {"absent", "stopped", "starting", "running", "stopping", "unknown"}
    # Read-only: the probe does not modify any existing service/task.
    assert isinstance(manager.legacy_task(), bool)


def test_online_legacy_relative_path_reads_from_relocated_storage(config, monkeypatch):
    from app.services import online_entry_service as media
    base = config.data_root
    root = base / "storage/online_media"
    file = root / "entry/media/image.jpg"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"existing-photo")
    monkeypatch.setattr(media, "BACKEND_ROOT", base)
    monkeypatch.setattr(media, "ONLINE_MEDIA_ROOT", root)
    assert media.online_media_path({"storage_relative_path": "storage/online_media/entry/media/image.jpg"}) == file.resolve()
    with pytest.raises(RuntimeError, match="越界"):
        media.online_media_path({"storage_relative_path": "storage/online_media/../../../outside.jpg"})


@pytest.mark.parametrize("scenario, reason", [
    ("healthy", "已就绪"),
    ("generic_http", "健康检查"),
    ("other_installation", "健康检查"),
    ("foreign_scm", "未确认运行"),
    ("unconfirmed_listener", "进程树"),
    ("db_down", "健康检查"),
    ("scm_pid_changed", "身份发生变化"),
    ("listener_replaced", "身份发生变化"),
    ("access_denied", "AccessDenied"),
    ("process_exited", "NoSuchProcess"),
    ("scm_query_failed", "TimeoutExpired"),
])
def test_r01_checks_service_tree_and_both_health_endpoints(config, monkeypatch, scenario, reason):
    import subprocess
    from uuid import uuid4
    import psutil

    config.save()
    manager = ServiceManager(config)
    state = {"state": "running", "owned": scenario != "foreign_scm", "pid": 200}
    snapshots = iter([state, dict(state, pid=300 if scenario == "scm_pid_changed" else 200)])
    identities = iter([((400, 1), (200, 1)), ((400, 2 if scenario == "listener_replaced" else 1), (200, 1))])
    requests = []

    def status():
        if scenario == "scm_query_failed":
            raise subprocess.TimeoutExpired("sc", 1)
        return next(snapshots)

    def listener(_):
        if scenario == "access_denied":
            raise psutil.AccessDenied(400)
        if scenario == "process_exited":
            raise psutil.NoSuchProcess(400)
        return None if scenario == "unconfirmed_listener" else next(identities)

    def open_request(route):
        requests.append(config.local_url + route)
        payload = {"status": "ok", "installation_id": config.installation_id}
        code = 503 if scenario == "db_down" and route.endswith("/database") else 200
        if scenario == "generic_http":
            payload.pop("installation_id")
        elif scenario == "other_installation":
            payload["installation_id"] = uuid4().hex
        return SimpleNamespace(status=code, length=0, read=lambda size: json.dumps(payload).encode())

    from contextlib import nullcontext
    monkeypatch.setattr(manager, "status", status)
    monkeypatch.setattr(manager, "listener_identity", listener)
    class Connection:
        def __init__(self, *args, **kwargs): pass
        def connect(self): pass
        def close(self): pass
        def request(self, method, route, *, headers): self.response = open_request(route)
        def getresponse(self): return nullcontext(self.response)

    monkeypatch.setattr(service, "HTTPConnection", Connection)
    result = manager.check_readiness()
    assert result["ready"] is (scenario == "healthy")
    assert reason in result["reason"]
    if scenario in {"foreign_scm", "unconfirmed_listener", "access_denied", "process_exited", "scm_query_failed"}:
        assert not requests
    else:
        assert requests == [config.local_url + "/api/v1/health", config.local_url + "/api/v1/health/database"]


def test_health_transport_handles_http_protocol_and_safe_diagnostics(config):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    identity = "a" * 32
    payload = json.dumps({"status": "ok", "installation_id": identity}).encode()
    replies = {"/api/v1/health": (200, payload), "/api/v1/health/database": (200, payload),
               "/redirect": (307, b""), "/broken": (200, b"secret-not-json"),
               "/oversized": (200, b"a" * 4097), "/truncated": (200, payload)}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = replies[self.path]
            self.send_response(status)
            self.send_header("Location", "/api/v1/health")
            self.send_header("Content-Length", str(len(body) + int(self.path == "/truncated")))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        config.listen_host = "127.0.0.1"
        config.web_port = server.server_port
        config.installation_id = "aaaaaaaaaaaa4aaa8aaaaaaaaaaaaaaa"
        resolved_identity = config.require_installation_id()
        for route in ("/api/v1/health", "/api/v1/health/database"):
            replies[route] = 200, json.dumps({"status": "ok", "installation_id": resolved_identity}).encode()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert all(result["ok"] for result in service.probe_installation_health(config))
            for route, phase, error in (("/redirect", "response_headers", "HTTPError"),
                    ("/broken", "parse", "JSONDecodeError"), ("/oversized", "parse", "HealthResponseTooLarge"),
                    ("/truncated", "read", "IncompleteRead"), ("/api/v1/health", "identity", "InstallationIdentityMismatch")):
                result = service.probe_health(config.local_url, route, "other")
                assert (result["ok"], result["phase"], result["error"]) == (False, phase, error)
                assert "secret-not-json" not in json.dumps(result)
        finally:
            server.shutdown()
            thread.join(timeout=3)
    refused = service.probe_health(config.local_url, "/api/v1/health", identity)
    assert refused["phase"] == "connect" and refused["http_status"] is None and not refused["ok"]
    assert refused["origin"]


@pytest.mark.parametrize("belongs", [True, False])
def test_listener_must_descend_from_registered_wrapper(config, monkeypatch, belongs):
    import psutil

    manager = ServiceManager(config)
    wrapper = SimpleNamespace(pid=200, exe=lambda: str(manager.wrapper), is_running=lambda: True, create_time=lambda: 1)
    listener = SimpleNamespace(pid=400, exe=lambda: str(manager.server), is_running=lambda: True, create_time=lambda: 2,
        cmdline=lambda: [str(manager.server), "--config", str(config.config_file), "--serve"],
        parents=lambda: [wrapper] if belongs else [])
    socket = SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip="0.0.0.0", port=config.web_port), pid=400)
    monkeypatch.setattr(psutil, "Process", {200: wrapper, 400: listener}.__getitem__)
    monkeypatch.setattr(psutil, "net_connections", lambda kind: [socket])
    assert manager.listener_identity({"pid": 200, "account": r"NT AUTHORITY\LocalService"}) == (
        (((400, 2), (200, 1)), ("0.0.0.0",)) if belongs else None)


def test_console_status_uses_shared_readiness(config, monkeypatch):
    from server_console_core import ServerManager
    import server_console_core

    config.save()
    config.ensure_directories()
    monkeypatch.setattr(server_console_core, "lan_ipv4", lambda: [])
    monkeypatch.setattr(ServiceManager, "server_action", lambda *_: '{"connected":true}')
    for ready in (False, True):
        monkeypatch.setattr(ServiceManager, "check_readiness", lambda _: {
            "ready": ready, "service": {"state": "running", "owned": True}, "reason": "测试结果"})
        result = ServerManager(config.install_root).status()
        assert result["database"]["connected"]
        assert result["web"] is ready
        assert result["readiness"] == "测试结果"


def test_formal_bundle_rejects_runtime_and_secret_paths():
    from build_formal_windows import validate_package_files

    validate_package_files(["service/YindaWebServer/_internal/alembic.ini", "WinSW-LICENSE.txt"])
    for name in ("data/config/runtime.env", "data/storage/probe.bin", "service/.ENV.local",
                 "data/backups/database.dump", "config/deployment.json"):
        with pytest.raises(RuntimeError, match="交付包包含"):
            validate_package_files([name])


def test_server_smoke_fails_when_task_contract_is_missing_or_differs(monkeypatch, tmp_path):
    from hashlib import sha256
    from app.services import survey_task_service
    from server_entry import check_task_form_contract

    original = survey_task_service.FORM_CONTRACT_PATH.read_bytes()
    digest = sha256(original).hexdigest()
    check_task_form_contract(digest)
    resource = tmp_path / "engineering_form_contract.json"
    monkeypatch.setattr(survey_task_service, "FORM_CONTRACT_PATH", resource)
    survey_task_service.load_form_contract.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="正式附表契约读取失败"):
            check_task_form_contract(digest)
        resource.write_bytes(original + b"\n")
        with pytest.raises(RuntimeError, match="SHA-256"):
            check_task_form_contract(digest)
    finally:
        survey_task_service.load_form_contract.cache_clear()
