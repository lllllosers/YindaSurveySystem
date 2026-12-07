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
WAN = {"wan": "192.168.140.196", "external_port": 8000}


def test_windows_inventory_executes_network_adapter_filter(monkeypatch):
    from dataclasses import asdict

    rows = [asdict(OFFICE), asdict(replace(OFFICE, address="203.0.113.2"))]
    def inventory(script):
        assert script == windows_network.INVENTORY
        return rows

    monkeypatch.setattr(windows_network, "powershell", inventory)
    assert windows_network.network_adapters() == [OFFICE]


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
    assert access_addresses(new, [OFFICE.address])["cross"] == "http://192.168.140.196:8000"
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
    {"wan": "8.8.8.8"}, {"wan": "192.168.140.196:8001"}, {"external_port": -1}, {"external_port": 65536},
])
def test_invalid_cross_office_network_is_rejected(params):
    with pytest.raises(ValueError):
        network_values("lan", 8000, OFFICE, **(WAN | params))


def test_windows_rule_uses_private_sources_and_scoped_web_listener(config, monkeypatch):
    values = network_values("lan", 8000, OFFICE, **WAN, firewall=True)
    managed = replace(config, **values)
    spec = windows_network.rule_spec(managed, [OFFICE])
    assert spec["remote"] == ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]
    assert spec["local"] == [OFFICE.address] and spec["interface"] == [OFFICE.alias]
    assert spec["profile"] == "Private" and spec["port"] == ["8000"] and spec["protocol"] == "TCP"
    with pytest.raises(ValueError, match="已变化"):
        windows_network.rule_spec(managed, [replace(OFFICE, profile="Public")])
    assert windows_network.same_rule(spec | {"remote": ["10.0.0.0/255.0.0.0", "172.16.0.0/255.240.0.0",
                                                         "192.168.0.0/255.255.0.0"], "active": True}, spec)
    calls = []
    monkeypatch.setattr(windows_network, "run", lambda *a, **k: calls.append((a, k)) or SimpleNamespace(returncode=1))
    firewall = windows_network.Firewall(managed, managed.install_root / "synthetic.exe")
    with pytest.raises(RuntimeError, match="归属"):
        firewall.write(spec)
    assert len(calls) == 1
    assert json.loads(calls[0][1]["input"])["name"].endswith(config.installation_id)
    assert "ownership mismatch" in windows_network.FIREWALL
    assert "Remove-NetFirewallRule -InputObject $rule" in windows_network.FIREWALL


def test_lan_source_and_host_accept_actual_route_and_keep_public_access_blocked(config):
    import asyncio
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    managed = replace(config, **network_values("lan", 8000, OFFICE, **WAN))
    async def accepted(scope, receive, send):
        await send({"status": 200})

    app = OfficeSourceFilter(TrustedHostMiddleware(accepted, allowed_hosts=managed.allowed_hosts.split(",")))
    async def probe(peer, host):
        result = []
        async def send(message):
            result.append(message)
        headers = [(b"host", host.encode()), (b"x-forwarded-for", b"127.0.0.1")]
        await app({"type": "http", "client": (peer, 1234), "headers": headers}, None, send)
        return result[0]["status"]

    for peer in ("127.0.0.1", "192.168.1.20", "192.168.10.254", "10.4.3.2", "172.31.4.5"):
        assert asyncio.run(probe(peer, OFFICE.address + ":8000")) == 200
    assert asyncio.run(probe("192.168.10.254", WAN["wan"] + ":8000")) == 200
    assert asyncio.run(probe("192.168.10.254", "unlisted.example")) == 400
    for peer in ("203.0.113.2", "172.32.0.1", "not-an-ip"):
        assert asyncio.run(probe(peer, WAN["wan"])) == 403


def test_v090_config_is_preserved_and_upgrade_reconciles_only_owned_firewall(config, monkeypatch):
    from deployment import upgrade_worker

    values = network_values("lan", 8000, OFFICE, **WAN, firewall=True)
    old = replace(config, **(values | {"upstream_subnet": "192.168.140.0/24", "forward_source": "192.168.140.0/24"}))
    old.save()
    before = old.config_file.read_bytes()
    assert DeploymentConfig.load(old.install_root) == old
    expected = windows_network.rule_spec(old, [OFFICE])
    previous = expected | {"remote": ["192.168.1.0/24", "192.168.140.0/24"], "active": True}
    state = {"rule": previous}
    journal = []

    class FakeFirewall:
        def __init__(self, cfg, program):
            assert cfg == old and program == manager.server

        def read(self):
            return state["rule"]

        def write(self, spec):
            assert journal == [previous]  # Persist the original rule before the first write.
            state["rule"] = spec | {"active": True}
            return state["rule"]

    monkeypatch.setattr(upgrade_worker, "Firewall", FakeFirewall)
    monkeypatch.setattr(upgrade_worker, "network_adapters", lambda: [OFFICE])
    monkeypatch.setattr(upgrade_worker, "save", lambda cfg, record, *_: journal.append(record["firewall_before"]))
    record = {}
    manager = SimpleNamespace(server=old.install_root / "service/YindaWebServer/YindaWebServer.exe")
    upgrade_worker.apply_upgrade_firewall(old, record, manager)
    assert windows_network.same_rule(state["rule"], expected)
    upgrade_worker.restore_upgrade_firewall(old, record, manager)
    assert state["rule"] == previous and old.config_file.read_bytes() == before
    monkeypatch.setattr(upgrade_worker, "network_adapters", lambda: [])
    deferred = {}
    upgrade_worker.apply_upgrade_firewall(old, deferred, manager)
    assert deferred.get("network_warning") and "firewall_before" not in deferred and state["rule"] == previous
    assert network_values("lan", 8000, OFFICE, wan=WAN["wan"])["external_port"] == 8000
    assert network_values("lan", 8000, OFFICE, external_port=8080)["allowed_hosts"].endswith(OFFICE.address)


def test_startup_diagnostics_record_busy_local_port(config, caplog):
    import os
    import socket
    from deployment.service import port_bind_error
    from server_entry import log_bind_failure

    with socket.socket() as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        error = port_bind_error("127.0.0.1", port)
        assert isinstance(error, OSError)
        log_bind_failure(replace(config, web_port=port), "127.0.0.1", "启动预检", error)
    assert f"127.0.0.1:{port}" in caplog.text and f"PID {os.getpid()}" in caplog.text
    assert f"errno={error.errno}" in caplog.text and "启动预检" in caplog.text


def test_missing_office_address_does_not_stop_real_loopback_listener(config, caplog):
    from contextlib import ExitStack
    import socket
    from deployment.service import lan_ipv4
    from server_entry import open_lan_listeners

    missing = next(address for address in ("192.0.2.1", "198.51.100.1") if address not in lan_ipv4())
    with socket.socket() as initial:
        initial.bind(("127.0.0.1", 0))
        port = initial.getsockname()[1]
    config = replace(config, network_mode="lan", office_ip=missing, web_port=port)
    with ExitStack() as cleanup:
        listeners = open_lan_listeners(config, cleanup)
        assert [listener.getsockname() for listener in listeners] == [("127.0.0.1", port)]
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            pass
    assert "实际监听" in caplog.text and "本机网页继续" in caplog.text


def test_readiness_uses_owned_loopback_when_office_address_is_unavailable(config, monkeypatch):
    import psutil
    from deployment import service

    config = replace(config, **network_values("lan", 8000, OFFICE))
    manager = service.ServiceManager(config)
    wrapper = SimpleNamespace(pid=200, exe=lambda: str(manager.wrapper), is_running=lambda: True, create_time=lambda: 1)
    listener = SimpleNamespace(pid=400, exe=lambda: str(manager.server), is_running=lambda: True, create_time=lambda: 2,
        cmdline=lambda: [str(manager.server), "--config", str(config.config_file), "--serve"], parents=lambda: [wrapper])
    def socket_for(address, pid):
        return SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip=address, port=8000), pid=pid)
    monkeypatch.setattr(psutil, "Process", {200: wrapper, 400: listener}.__getitem__)
    monkeypatch.setattr(psutil, "net_connections", lambda kind: [socket_for("127.0.0.1", 400), socket_for(OFFICE.address, 999)])
    monkeypatch.setattr(manager, "status", lambda: {"pid": 200, "owned": True, "state": "running", "account": "LocalService"})
    monkeypatch.setattr(service, "probe_installation_health", lambda _: [{"ok": True}, {"ok": True}])
    result = manager.check_readiness()
    assert result["ready"] and result["lan_ready"] is False and "本机网页可用" in result["reason"]


@pytest.mark.parametrize(("winerror", "reason"), [(10049, "address_unavailable"), (10048, "address_in_use"),
                                                 (10013, "excluded_port"), (10022, "other")])
def test_rollback_service_resumes_locally_only_for_missing_address(config, monkeypatch, winerror, reason):
    from deployment import service, upgrade_worker
    from deployment.startup_state import upgrade_path
    from uuid import uuid4

    config = replace(config, **network_values("lan", 8000, OFFICE, **WAN))
    config.save()
    storage = config.data_root / "storage" / "keep.dat"
    storage.parent.mkdir(exist_ok=True)
    storage.write_bytes(b"keep")
    error = OSError(winerror, "synthetic bind error")
    error.winerror = winerror
    monkeypatch.setattr(service, "port_bind_error", lambda address, _: error if address == OFFICE.address else None)
    monkeypatch.setattr(service, "excluded_ipv4_port", lambda _: "8000–8099")
    monkeypatch.setattr(service.ServiceManager, "listener_owners", lambda *_: "")
    state = {"running": False}

    class Manager(service.ServiceManager):
        def recover_residual(self):
            pass

        def protect_config(self):
            pass

        def control(self, action, *, verify):
            assert action == "start" and self.config.network_mode == "local"
            state["running"] = True

        def wait_ready(self):
            return True

    monkeypatch.setattr(upgrade_worker, "ServiceManager", Manager)
    monkeypatch.setattr(upgrade_worker, "owned_state", lambda *_, **__: "running" if state["running"] else "stopped")
    monkeypatch.setattr(upgrade_worker, "set_start_type", lambda *_: None)
    monkeypatch.setattr(upgrade_worker, "restore_scm", lambda *_: None)
    record = {"token": uuid4().hex, "installation_id": config.installation_id, "phase": "rolled_back", "was_running": True,
              "service_pending": True, "network": network_snapshot(config)}
    work, _ = upgrade_worker.work_paths(config, record)
    work.mkdir()
    expected_to_start = winerror == 10049
    assert upgrade_worker.finish_original_service(config, record, Manager(config)) == (0 if expected_to_start else 1)
    saved = json.loads(upgrade_path(config).read_text(encoding="utf-8"))
    assert saved["phase"] == "rolled_back" and saved["service_pending"] is not expected_to_start
    assert saved["recovery_failure"]["winerror"] == winerror and saved["recovery_failure"]["bind_reason"] == reason
    actual = DeploymentConfig.load(config.install_root)
    assert actual == (replace(config, **network_values("local", 8000)) if expected_to_start else config)
    assert storage.read_bytes() == b"keep"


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
    proposed = network_values("lan", 58184, OFFICE, **WAN, firewall=True)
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
