"""Regression for independent service starts and interrupted installation."""
from contextlib import nullcontext
import ctypes
import faulthandler
import json
import os
from pathlib import Path
import subprocess
import sys
from dataclasses import replace
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

WEB = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WEB))
from deployment import service, startup_state, windows_lock, windows_network
from deployment.config import DeploymentConfig
from deployment.network import Adapter, network_snapshot, network_values
from deployment.service import SERVICE_ID, ServiceManager
from server_console_core import ServerManager


@pytest.fixture
def config(tmp_path):
    current = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="isolated-test-password",
                               **network_values("local", 58218))
    current.save()
    current.ensure_directories()
    return current


def network_record(config, **changes):
    return {"installation_id": config.installation_id, "phase": "applying", "before": network_snapshot(config),
            "was_running": True, "rule_touched": False, "rule_before": None} | changes


@pytest.mark.parametrize("phase", ["applying", "restoring", "verifying_apply", "verifying_restore", None])
def test_independent_entry_rejects_pending_network_before_database_or_listener(config, phase):
    record = network_record(config, phase=phase, staged=network_snapshot(config), nonce="1" * 32)
    startup_state.journal_path(config).write_text(json.dumps(record), encoding="utf-8")
    result = subprocess.run([sys.executable, str(WEB / "server_entry.py"), "--config", str(config.config_file), "--serve"],
                            capture_output=True, encoding="utf-8", timeout=25)
    assert result.returncode == 1
    assert startup_state.NETWORK_PENDING in result.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows kernel events")
def test_network_start_permit_is_one_use_cross_process_and_bound_to_staged_config(config):
    command = [sys.executable, "-c", "from pathlib import Path; from deployment.config import DeploymentConfig;"
               "from deployment.startup_state import check_backend_start; import sys;"
               "check_backend_start(DeploymentConfig.load(Path(sys.argv[1])))", str(config.install_root)]
    env = dict(os.environ, PYTHONPATH=str(WEB), PYTHONUTF8="1")

    def invoke():
        return subprocess.run(command, env=env, capture_output=True, encoding="utf-8", timeout=15)

    with startup_state.network_start_permit(config, network_record(config), "verifying_apply"):
        with pytest.raises(RuntimeError, match="网络变更尚待恢复"):
            startup_state.check_backend_start(replace(config, web_port=58219))
        assert invoke().returncode == 0
        repeated = invoke()
        assert repeated.returncode != 0 and startup_state.NETWORK_PENDING in repeated.stderr
    with startup_state.network_start_permit(config, network_record(config), "verifying_restore"):
        pass  # A maintenance process can exit before its signal is used.
    expired = invoke()
    assert expired.returncode != 0 and startup_state.NETWORK_PENDING in expired.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows service installation path")
@pytest.mark.parametrize("managed, already_registered", [(True, False), (True, True), (False, False), (False, True)])
def test_install_and_resume_share_rule_gate_and_enable_autostart_after_readiness(config, monkeypatch, managed,
                                                                                already_registered):
    adapter = Adapter("7e99934d-8f71-408e-a858-cd2a5c65b924", "Synthetic", "192.168.1.103", 24,
                      "192.168.1.1", "Dhcp", "Private", "物理网卡")
    if managed:
        config = replace(config, **network_values("lan", config.web_port, adapter, firewall=True))
        config.save()
    manager = ServiceManager(config)
    manager.server.parent.mkdir(parents=True)
    manager.server.touch()
    manager.wrapper.touch()
    observed = []
    state = {"state": "stopped" if already_registered else "absent", "start_type": 2, "rule": None, "fail": managed}

    def status(self):
        return {"state": state["state"], "owned": state["state"] != "absent", "account": "LocalService",
                "start_type": state["start_type"], "delayed": state["start_type"] == 2}

    def checked(self, args, message, **kwargs):
        if args == [self.wrapper, "install"]:
            assert ElementTree.parse(self.wrapper.with_suffix(".xml")).findtext("startmode") == "Manual"
            assert not managed or state["rule"]["active"]
            observed.append("registered-manual")
            state.update(state="stopped", start_type=3)
        elif args == ["sc.exe", "config", SERVICE_ID, "start=", "demand"]:
            observed.append("set-manual")
            state["start_type"] = 3
        elif args == ["sc.exe", "config", SERVICE_ID, "start=", "delayed-auto"]:
            assert observed[-1] == "ready"
            xml = ElementTree.parse(self.wrapper.with_suffix(".xml"))
            assert xml.findtext("startmode") == "Automatic"
            assert xml.findtext("delayedAutoStart") == "true"
            observed.append("enable-auto")
            state["start_type"] = 2
        else:
            pytest.fail(f"unexpected service command: {args!r}")
        return SimpleNamespace(returncode=0)

    def control(self, action, **kwargs):
        assert action == "start" and state["start_type"] == 3
        xml = ElementTree.parse(self.wrapper.with_suffix(".xml"))
        assert xml.findtext("id") == SERVICE_ID
        assert xml.findtext("startmode") == "Manual"
        assert xml.find("delayedAutoStart") is None
        assert xml.findtext("serviceaccount/user") == "LocalService"
        startup_state.check_backend_start(self.config)
        assert not managed or state["rule"]["active"]
        observed.append("ready")
        state["state"] = "running"
        return "ready"

    class Firewall:
        def __init__(self, *_):
            assert managed, "unmanaged configuration must not access the firewall"

        def read(self):
            return state["rule"]

        def write(self, rule):
            observed.append("firewall-write" if rule else "firewall-rollback")
            state["rule"] = rule | {"active": True} if rule else None
            if rule and state["fail"]:
                raise RuntimeError("synthetic firewall error after write")
            return state["rule"]

    def repair_data_permissions(self):
        assert self.config.data_root == config.data_root
        assert self.config.config_file.is_file()
        observed.append("protect-data")

    def protect_program_root(self):
        assert self.config.install_root == config.install_root
        assert self.wrapper == manager.wrapper and self.wrapper.is_file()
        observed.append("protect-program")

    def reject_native_operation(*args, **kwargs):
        pytest.fail("simulated installation must not perform native permission or service changes")

    monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    monkeypatch.setattr(windows_lock, "maintenance_lock", nullcontext)
    monkeypatch.setattr(service, "protect_config_acl", reject_native_operation)
    monkeypatch.setattr(service, "run", reject_native_operation)
    monkeypatch.setattr(windows_network, "powershell", reject_native_operation)
    monkeypatch.setattr(windows_network, "Firewall", Firewall)
    monkeypatch.setattr(windows_network, "network_adapters", lambda: [adapter])
    monkeypatch.setattr(ServiceManager, "status", status)
    monkeypatch.setattr(ServiceManager, "checked", checked)
    monkeypatch.setattr(ServiceManager, "control", control)
    monkeypatch.setattr(ServiceManager, "repair_data_permissions", repair_data_permissions)
    monkeypatch.setattr(ServiceManager, "protect_program_root", protect_program_root)
    for method in ("check_port", "server_action", "recover_residual", "legacy_task"):
        monkeypatch.setattr(ServiceManager, method, lambda *_, **__: None)

    console = ServerManager(config.install_root)
    before = config.config_file.read_bytes()
    protection = ["protect-data", "protect-program"] + (["set-manual"] if already_registered else [])
    # A stuck native file operation must leave a traceback and fail the test run.
    faulthandler.dump_traceback_later(30, exit=True)
    try:
        if managed:
            with pytest.raises(RuntimeError, match="synthetic firewall"):
                console.install()
            assert observed == protection + ["firewall-write", "firewall-rollback"]
            assert state["rule"] is None
            assert state["state"] == ("stopped" if already_registered else "absent")
            assert not already_registered or state["start_type"] == 3
            with pytest.raises(RuntimeError, match="接续安装"):
                console.start()
            with pytest.raises(RuntimeError, match="接续安装"):
                startup_state.check_backend_start(config)
            assert observed == protection + ["firewall-write", "firewall-rollback"]
            observed.clear()
            state["fail"] = False
        assert console.retry_startup() == "ready"
    finally:
        faulthandler.cancel_dump_traceback_later()
    firewall = ["firewall-write"] if managed else []
    registration = [] if already_registered else ["registered-manual"]
    assert observed == protection + firewall + registration + ["ready", "enable-auto"]
    assert state["start_type"] == 2 and startup_state.install_phase(config) == "complete"
    assert config.config_file.read_bytes() == before


def test_old_managed_install_failure_blocks_automatic_start_but_old_unmanaged_config_is_preserved(config):
    adapter = Adapter("7e99934d-8f71-408e-a858-cd2a5c65b924", "Synthetic", "192.168.1.103", 24,
                      "192.168.1.1", "Dhcp", "Private", "物理网卡")
    managed = replace(config, **network_values("lan", config.web_port, adapter, firewall=True))
    path = config.config_file.with_name("install-status.json")
    path.write_text(json.dumps({"events": [{"step": "install", "state": "failed"}]}), encoding="utf-8")
    startup_state.check_backend_start(config)
    with pytest.raises(RuntimeError, match="防火墙核验尚未完成"):
        startup_state.check_backend_start(managed)
    startup_state.write_install_phase(managed, "verifying")
    startup_state.check_backend_start(managed)
    with pytest.raises(RuntimeError, match="防火墙核验尚未完成"):
        startup_state.check_backend_start(replace(managed, web_port=58318))


def test_lost_rule_during_final_verification_reblocks_independent_start(config, monkeypatch):
    manager = ServiceManager(config)
    startup_state.write_install_phase(config, "verifying")

    def lost_rule(self):
        raise RuntimeError("rule unavailable during final verification")

    monkeypatch.setattr(ServiceManager, "verify_install_firewall", lost_rule)
    monkeypatch.setattr(ServiceManager, "install_autostart", lambda *_: pytest.fail("auto must remain disabled"))
    with pytest.raises(RuntimeError, match="rule unavailable"):
        manager.finish_install()
    with pytest.raises(RuntimeError, match="防火墙核验尚未完成"):
        startup_state.check_backend_start(config)
