import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import sys
import json

import pytest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from deployment.config import DeploymentConfig
from deployment import installer
from deployment.installer import DeploymentError, STEPS
from server_setup import SetupWizard
from deployment.network import Adapter, network_values


OFFICE = Adapter("7e99934d-8f71-408e-a858-cd2a5c65b924", "办公室网卡", "192.168.1.20", 24,
                 "192.168.1.1", "Dhcp", "Private", "物理网卡")


def test_postgres_tools_without_registered_service_do_not_create_dependency(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from deployment import postgres, service

    monkeypatch.setattr(postgres, "dump_executable", lambda *_: tmp_path / "pg_dump.exe")
    monkeypatch.setattr(service, "run", lambda *a, **k: SimpleNamespace(returncode=1060, stdout=""))
    result = postgres.installation_status()
    assert result["installed"] and result["pg_bin"] == str(tmp_path)
    assert result["service_name"] == "" and not result["running"]


@pytest.fixture
def config(tmp_path):
    return DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="unique-generated-test-secret")


def test_default_wizard_hides_technical_fields_and_uses_flat_data(config, monkeypatch):
    app = QApplication.instance() or QApplication([])
    import server_setup
    monkeypatch.setattr(server_setup, "installation_status", lambda *a: {"installed": True, "pg_bin": "", "detail": "test PG17"})
    wizard = SetupWizard(config.install_root, None, [OFFICE])
    try:
        assert wizard.inputs["data_root"].text() == str(config.install_root / "data")
        assert wizard.inputs["db_name"].text() == "yinda_web_center"
        assert wizard.inputs["db_user"].text() == "yinda_web_user"
        assert len(wizard.inputs["db_password"].text()) >= 32
        assert all(not toggle.isChecked() and group.isHidden() for toggle, group in wizard.advanced_sections)
        assert wizard.network.mode.currentData() == "lan"
        assert wizard.network.adapter.currentData() == OFFICE
        wizard.inputs["db_admin_password"].setText("temporary-manager-secret")
        wizard.inputs["admin_password"].setText("Pass1234")
        wizard.inputs["repeat_password"].setText("Pass1234")
        wizard.accept()
        assert wizard.result() == wizard.DialogCode.Accepted
        assert wizard.config.data_layout == "flat"
        assert wizard.config.storage_dir == config.install_root / "data/storage"
        assert wizard.config.listen_host == "0.0.0.0"
        assert "192.168.1.20" in wizard.config.allowed_hosts
        assert wizard.password == "Pass1234"
        assert wizard.database_admin["password"] == "temporary-manager-secret"
    finally:
        wizard.clear_secrets()
        wizard.close()
        app.processEvents()


def test_network_modes_are_production_http_without_public_exposure():
    local = network_values("local", 8000)
    assert local["listen_host"] == "127.0.0.1" and local["allowed_hosts"] == "127.0.0.1,localhost"
    assert network_values("lan", 8000, OFFICE)["listen_host"] == "0.0.0.0"
    with pytest.raises(ValueError, match="HTTPS"):
        network_values("public", 8000)


@pytest.mark.parametrize("layout", ["", "DATA_LAYOUT=legacy\n"])
def test_legacy_config_preserved_and_rejected(config, layout):
    config.save()
    assert DeploymentConfig.load(config.install_root).storage_dir == config.data_root / "storage"
    retained = config.data_root / "data/storage/keep.bin"
    retained.parent.mkdir(parents=True)
    retained.write_bytes(b"original")
    text = config.config_file.read_text(encoding="utf-8")
    legacy = layout + "\n".join(line for line in text.splitlines() if not line.startswith("DATA_LAYOUT="))
    config.config_file.write_text(legacy, encoding="utf-8")
    with pytest.raises(ValueError, match="DATA_LAYOUT=flat"):
        DeploymentConfig.load(config.install_root)
    with pytest.raises(ValueError, match="旧版"):
        config.save()
    assert config.config_file.read_text(encoding="utf-8") == legacy
    assert retained.read_bytes() == b"original"
    assert not config.storage_dir.exists()


def test_config_update_preserves_identity_and_rejects_rebinding(config):
    from dataclasses import replace

    config.save()
    updated = replace(config, web_port=8001, installation_id="")
    updated.save()
    assert updated.installation_id == config.installation_id
    assert DeploymentConfig.load(config.install_root) == updated
    with pytest.raises(ValueError, match="不能改绑"):
        replace(updated, db_name="wrong_database").save()
    with pytest.raises(ValueError, match="原程序目录"):
        replace(updated, install_root=config.install_root.with_name("other")).save()
    assert DeploymentConfig.load(config.install_root) == updated
    independent = replace(updated, install_root=config.install_root.with_name("other"),
                          data_root=config.data_root.with_name("other-data"))
    independent.save()
    assert independent.installation_id != updated.installation_id


def test_unidentified_flat_candidate_is_preserved(config):
    config.save()
    old = "\n".join(line for line in config.config_file.read_text(encoding="utf-8").splitlines()
                    if not line.startswith("INSTALLATION_ID="))
    config.config_file.write_text(old, encoding="utf-8")
    with pytest.raises(ValueError, match="安装实例标识"):
        config.save()
    assert config.config_file.read_text(encoding="utf-8") == old


@pytest.mark.parametrize(("failed_action", "failed_step"), [
    pytest.param(None, None, id="None"),
    pytest.param("check-directory-parents", "environment", id="parent-check"),
    pytest.param("check-program-scope", "environment", id="scope-check"),
    pytest.param("protect-program-root", "environment", id="program-protection"),
    pytest.param("protect-config", "environment", id="config-protection"),
    pytest.param("--postgres-check", "postgres", id="postgres"),
    pytest.param("--provision", "database", id="database"),
    pytest.param("--initialize", "initialize", id="initialize"),
    pytest.param("install", "install", id="install"),
    pytest.param("start", "start", id="start"),
    pytest.param(None, "pending", id="pending"),
])
def test_pipeline_has_step_feedback_and_no_later_actions_after_failure(config, monkeypatch, failed_action, failed_step):
    if sys.platform != "win32":
        pytest.skip("Windows setup")
    events, actions = [], []
    database_admin = {"username": "manager", "password": "do-not-store-db-admin"}
    admin_password = "DoNotStoreWebAdmin123!"
    log_dir = config.data_root / "logs"

    def record(action):
        actions.append(action)
        if action == failed_action:
            raise RuntimeError("synthetic installation failure")

    def copy_payload(source, destination):
        assert source == destination == config.install_root
        record("copy-payload")

    monkeypatch.setattr(installer.ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    monkeypatch.setattr(installer, "install_payload", copy_payload)

    class Service:
        def __init__(self, cfg):
            assert cfg is config
            self.config = cfg
            self.log_dir = log_dir

        def status(self):
            record("status")
            return {"state": "absent", "owned": False}

        def legacy_task(self):
            record("legacy-task")
            return False

        def check_port(self):
            record("check-port")

        def check_directory_parents(self):
            record("check-directory-parents")

        def check_program_scope(self):
            record("check-program-scope")

        def protect_program_root(self):
            record("protect-program-root")

        def protect_config(self):
            assert not config.config_file.exists()
            record("protect-config")

        def wait_ready(self):
            record("wait-ready")
            return failed_step != "pending"

        def finish_install(self):
            record("enable-autostart")

        def server_action(self, action, *, payload):
            assert config.config_file.is_file()
            expected = {
                "--postgres-check": database_admin,
                "--provision": database_admin,
                "--initialize": {"mode": "new", "username": "admin", "password": admin_password},
            }
            assert payload == expected[action]
            record(action)
            return "test operation complete"

        def install(self):
            record("install")
            return "test service installed"

        def control(self, action, *, verify):
            assert action == "start" and verify is False
            record(action)
            return "test started"

    monkeypatch.setattr(installer, "ServiceManager", Service)
    expected_actions = [
        "status", "legacy-task", "check-port", "check-directory-parents", "check-program-scope",
        "copy-payload", "protect-program-root", "protect-config", "--postgres-check", "--provision",
        "--initialize", "install", "start", "wait-ready", "enable-autostart",
    ]
    steps = [name for name, _ in STEPS]

    def deploy():
        return installer.deploy(config.install_root, config, "new", "admin", admin_password,
                                database_admin=database_admin, progress=lambda *row: events.append(row))

    if failed_action:
        with pytest.raises(DeploymentError) as error:
            deploy()
        assert error.value.step == failed_step
        assert events[-1][0:2] == (failed_step, "failed")
        assert [row[0] for row in events if row[1] == "complete"] == steps[:steps.index(failed_step)]
        assert actions == expected_actions[:expected_actions.index(failed_action) + 1]
    else:
        result = deploy()
        pending = failed_step == "pending"
        assert result["ok"] == (not pending)
        assert [row[0] for row in events if row[1] == "complete"] == (steps[:-1] if pending else steps)
        assert actions == (expected_actions[:-1] if pending else expected_actions)
        if pending:
            assert events[-1][0:2] == ("verify", "pending")
    assert config.config_file.is_file() == (failed_step != "environment")
    records = [str(events), (log_dir / "install.log").read_text(encoding="utf-8")]
    if config.config_file.is_file():
        records.append(config.config_file.read_text(encoding="utf-8"))
        records.append((config.config_file.parent / "install-status.json").read_text(encoding="utf-8"))
    for record_text in records:
        assert database_admin["password"] not in record_text
        assert admin_password not in record_text


def test_pending_install_recheck_uses_same_readiness_check(config, monkeypatch):
    from dataclasses import replace
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from deployment.service import ServiceManager

    responses = [503, 200, 200, 200]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(responses.pop(0))
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok", "installation_id": config.installation_id}).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        config = replace(config, listen_host="127.0.0.1", web_port=server.server_port)
        config.save()
        config.ensure_directories()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setattr(ServiceManager, "status", lambda self: {"owned": True, "state": "running", "pid": 2900})
            monkeypatch.setattr(ServiceManager, "listener_identity", lambda *a: ((8496, 1), (2900, 1)))
            monkeypatch.setattr(ServiceManager, "control", lambda *a: pytest.fail("recheck must not start/stop SCM"))
            monkeypatch.setattr(ServiceManager, "server_action", lambda *a: pytest.fail("recheck must not initialize"))
            manager = ServiceManager(config)
            assert not manager.wait_ready(timeout=0)
            history = [{"step": name, "state": "complete"} for name, _ in STEPS[:-1]]
            state = config.config_file.parent / "install-status.json"
            state.write_text(json.dumps({"events": history}), encoding="utf-8")
            events = []
            assert installer.recheck(config, lambda *row: events.append(row))["ok"]
            assert [event[0] for event in events if event[1] == "complete"] == [name for name, _ in STEPS]
            probes = [json.loads(line) for line in (manager.log_dir / "startup-probes.log").read_text(encoding="utf-8").splitlines()]
            assert [probe["http_status"] for probe in probes if "http_status" in probe] == [503, 200, 200, 200]
            assert all(probe["time"] and probe["url"].startswith(config.local_url) for probe in probes if "url" in probe)
            assert probes[0]["error"] == "HTTPError"
        finally:
            server.shutdown()
            thread.join()


def test_no_admin_reports_environment_failure_without_touching_database(config, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows setup")
    monkeypatch.setattr(installer.ctypes.windll.shell32, "IsUserAnAdmin", lambda: False)
    monkeypatch.setattr(installer, "ServiceManager", lambda *a: pytest.fail("must not contact DB or SCM"))
    events = []
    with pytest.raises(DeploymentError, match="管理员权限"):
        installer.deploy(config.install_root, config, "new", "admin", "Pass1234", progress=lambda *row: events.append(row))
    assert events[-1][0:2] == ("environment", "failed")
    assert not config.config_file.exists()
