"""Network authority, compatibility and rollback regression coverage."""
from dataclasses import replace
from pathlib import Path
import json
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from deployment.config import DeploymentConfig
from deployment import network_change, windows_network
from deployment.network import Adapter, access_addresses, network_snapshot, network_values, validate_active, verification_key
from deployment.network import OfficeSourceFilter
from deployment.startup_state import check_backend_start


OFFICE = Adapter("7e99934d-8f71-408e-a858-cd2a5c65b924", "办公室以太网", "192.168.1.103", 24,
                 "192.168.1.1", "Dhcp", "Private", "物理网卡")
WAN = {"wan": "192.168.140.196", "upstream": "192.168.140.0/24", "external_port": 8001}


@pytest.fixture
def config(tmp_path):
    original = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="unique-network-test-secret",
                                allowed_hosts="127.0.0.1,localhost,192.168.1.103,192.168.10.3")
    original.save()
    return original


def test_legacy_config_and_network_identity(config):
    fields = set(network_snapshot(config)) - {"listen_host", "allowed_hosts", "web_port"}
    old = config.config_file.read_text(encoding="utf-8")
    config.config_file.write_text("\n".join(line for line in old.splitlines() if line.split("=", 1)[0].lower() not in fields),
                                  encoding="utf-8")
    read = DeploymentConfig.load(config.install_root)
    assert read.listen_addresses == ("0.0.0.0",)
    assert "192.168.10.3" in access_addresses(read, [OFFICE.address, "192.168.10.3"])["office"]
    assert not read.network_firewall
    new = replace(read, **network_values("lan", 8000, OFFICE, **WAN))
    network_change.save_network(new)
    assert DeploymentConfig.load(config.install_root) == new
    assert new.installation_id == config.installation_id and new.db_password == config.db_password
    assert new.listen_addresses == ("127.0.0.1", OFFICE.address)
    assert new.allowed_hosts.split(",") == ["127.0.0.1", "localhost", OFFICE.address, WAN["wan"]]
    assert access_addresses(new, [OFFICE.address])["cross"].endswith(":8001")
    assert "cross" not in access_addresses(new, ["192.168.1.104"])
    stale = replace(OFFICE, address="192.168.1.104")
    assert verification_key(new, [OFFICE]) != verification_key(new, [stale])
    with pytest.raises(ValueError, match="已变化"):
        validate_active(new, [stale])
    key = verification_key(new, [OFFICE])
    assert key != verification_key(replace(new, external_port=8081), [OFFICE])
    assert key != verification_key(new, [replace(OFFICE, gateway="192.168.1.254")])
    with pytest.raises(ValueError, match="不一致"):
        replace(new, allowed_hosts=new.allowed_hosts + ",example.org").validate()


@pytest.mark.parametrize("params", [
    {"wan": "8.8.8.8"}, {"wan": "192.168.140.196:8001"}, {"upstream": "0.0.0.0/0"},
    {"upstream": "192.168.1.0/24"}, {"upstream": "192.168.140.9/24"},
    {"source": "198.51.100.2"}, {"source": "192.168.1.0/24"}, {"external_port": 65536},
])
def test_invalid_cross_office_network_is_rejected(params):
    with pytest.raises(ValueError):
        network_values("lan", 8000, OFFICE, **(WAN | params))


def test_windows_rule_uses_confirmed_sources_only(config, monkeypatch):
    values = network_values("lan", 8000, OFFICE, **WAN, firewall=True)
    managed = replace(config, **values)
    spec = windows_network.rule_spec(managed, [OFFICE])
    assert spec["remote"] == ["192.168.1.0/24"]  # Unknown NAT never adds upper ranges.
    assert spec["local"] == [OFFICE.address] and spec["interface"] == [OFFICE.alias]
    assert spec["profile"] == "Private" and spec["port"] == ["8000"] and spec["protocol"] == "TCP"
    with pytest.raises(ValueError, match="已变化"):
        windows_network.rule_spec(managed, [replace(OFFICE, profile="Public")])
    assert windows_network.rule_spec(replace(managed, forward_source="192.168.140.0/24"), [OFFICE])["remote"] == [
        "192.168.1.0/24", "192.168.140.0/24"]
    assert "192.168.1.1/32" == network_values("lan", 8000, OFFICE, **WAN, source="192.168.1.1")["forward_source"]
    assert "192.168.140.196/32" == network_values("lan", 8000, OFFICE, **WAN, source=WAN["wan"])["forward_source"]
    assert windows_network.same_rule(spec | {"remote": ["192.168.1.0/255.255.255.0"], "active": True}, spec)
    calls = []
    monkeypatch.setattr(windows_network, "run", lambda *a, **k: calls.append((a, k)) or SimpleNamespace(returncode=1))
    firewall = windows_network.Firewall(managed, managed.install_root / "synthetic.exe")
    with pytest.raises(RuntimeError, match="归属"):
        firewall.write(spec)
    assert len(calls) == 1
    assert json.loads(calls[0][1]["input"])["name"].endswith(config.installation_id)
    assert "ownership mismatch" in windows_network.FIREWALL
    assert "Remove-NetFirewallRule -InputObject $rule" in windows_network.FIREWALL


def test_lan_source_boundary_uses_transport_peer(config):
    import asyncio

    managed = replace(config, **network_values("lan", 8000, OFFICE, **WAN, source="upstream"))
    async def accepted(scope, receive, send):
        await send({"status": 200})

    app = OfficeSourceFilter(accepted, managed)
    async def probe(host):
        result = []
        async def send(message):
            result.append(message)
        await app({"type": "http", "client": (host, 1234), "headers": [(b"x-forwarded-for", b"127.0.0.1")]}, None, send)
        return result[0]["status"]

    for host in ("127.0.0.1", "192.168.1.20", "192.168.140.20"):
        assert asyncio.run(probe(host)) == 200
    for host in ("203.0.113.2", "192.168.141.20", "not-an-ip"):
        assert asyncio.run(probe(host)) == 403


@pytest.mark.parametrize("running, failure", [(True, ""), (False, ""), (True, "port"), (True, "save"),
                                               (True, "firewall"), (True, "readiness"), (True, "recovery"),
                                               (True, "update_rule"), (True, "interrupted_apply"),
                                               (True, "interrupted_restore")])
def test_network_transaction_preserves_identity_and_restores_on_failure(config, monkeypatch, running, failure):
    previous_rule = None
    if failure == "update_rule":
        config = replace(config, **network_values("lan", 8000, OFFICE, firewall=True))
        network_change.save_network(config)
        previous_rule = windows_network.rule_spec(config, [OFFICE])
        failure = ""
    before = network_snapshot(config)
    proposed = network_values("lan", 58184, OFFICE, **WAN, firewall=True, source="upstream")
    state = {"service": "running" if running else "stopped", "rule": previous_rule, "calls": []}
    verification = config.config_file.with_name("network-verification.json")
    verification.write_text("{}", encoding="utf-8")

    class FakeService:
        def __init__(self, current):
            self.config = current
            self.server = current.install_root / "synthetic.exe"

        def status(self):
            return {"owned": True, "state": state["service"], "account": r"NT AUTHORITY\LocalService"}

        def protect_config(self):
            pass

        def check_port(self):
            if failure == "port" and self.config.web_port == proposed["web_port"]:
                raise RuntimeError("test: occupied")

        def recover_residual(self):
            pass

        def control(self, action):
            if action == "start" and sys.platform == "win32":
                check_backend_start(self.config)
            state["calls"].append((action, self.config.web_port))
            state["service"] = "running" if action == "start" else "stopped"
            if action == "start" and self.config.web_port == proposed["web_port"] and failure == "readiness":
                raise RuntimeError("test: not ready")

    class FakeFirewall:
        def __init__(self, *_):
            pass

        def read(self):
            return state["rule"]

        def write(self, spec):
            if not spec and failure == "recovery" and not state.get("retry"):
                raise RuntimeError("test: cleanup failed")
            state["rule"] = spec | {"active": True} if spec else None
            if spec and failure in {"firewall", "recovery"}:
                raise RuntimeError("test: rule command failed after writing")
            return state["rule"]

    monkeypatch.setattr(network_change, "ServiceManager", FakeService)
    monkeypatch.setattr(network_change, "Firewall", FakeFirewall)
    monkeypatch.setattr(network_change, "network_adapters", lambda: [OFFICE])
    save = network_change.save_network

    def save_unless_simulated(value):
        if failure == "save" and value.network_mode:
            raise OSError("test: write failed")
        save(value)

    monkeypatch.setattr(network_change, "save_network", save_unless_simulated)
    if failure.startswith("interrupted_"):
        candidate = replace(config, **proposed)
        if failure == "interrupted_apply":
            save(candidate)
        else:
            candidate = config
        state["service"] = "stopped"
        state["rule"] = windows_network.rule_spec(replace(config, **proposed), [OFFICE]) | {"active": True}
        network_change.journal_path(config).write_text(json.dumps({"installation_id": config.installation_id,
            "phase": "applying" if failure == "interrupted_apply" else "restoring", "before": before,
            "was_running": True, "rule_touched": True, "rule_before": None}), encoding="utf-8")
        verification.unlink()
        with pytest.raises(RuntimeError, match="网络变更尚待恢复"):
            check_backend_start(candidate)
        network_change.restore_network(candidate)
    elif failure:
        with pytest.raises(RuntimeError, match="occupied" if failure == "port" else "恢复"):
            network_change.apply_network(config, proposed, before)
    else:
        assert "已应用" in network_change.apply_network(config, proposed, before)
    if failure == "recovery":
        journal = network_change.journal_path(config)
        assert journal.is_file() and config.db_password not in journal.read_text(encoding="utf-8")
        assert state["service"] == "stopped" and state["rule"]
        assert network_snapshot(DeploymentConfig.load(config.install_root)) == before
        state["retry"] = True
        network_change.restore_network(DeploymentConfig.load(config.install_root))
    actual = DeploymentConfig.load(config.install_root)
    assert network_snapshot(actual) == (before if failure else proposed)
    assert actual.installation_id == config.installation_id and actual.data_root == config.data_root
    assert actual.db_password == config.db_password and actual.db_user == config.db_user
    assert not network_change.journal_path(config).exists()
    assert state["service"] == ("running" if running else "stopped")
    assert bool(state["rule"]) is (not failure)
    assert verification.exists() is (failure == "port")
    if not failure:
        assert state["rule"]["port"] == ["58184"]
    if not running or failure == "port":
        assert not state["calls"]


@pytest.mark.skipif(sys.platform != "win32", reason="requires global Windows maintenance lock")
def test_console_network_apply_joins_existing_maintenance_lock(config, monkeypatch):
    import ctypes
    import threading

    from deployment.windows_lock import maintenance_lock
    from server_console_core import ServerManager

    monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    entered, release = threading.Event(), threading.Event()
    def contender():
        with maintenance_lock():
            entered.set()
            release.wait(10)

    thread = threading.Thread(target=contender)
    thread.start()
    try:
        assert entered.wait(3)
        with pytest.raises(RuntimeError, match="另一个进程正在维护"):
            ServerManager(config.install_root).apply_network({}, {})
    finally:
        release.set()
        thread.join(timeout=5)
