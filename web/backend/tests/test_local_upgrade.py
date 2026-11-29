"""Package boundaries and real transactional upgrade recovery."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import stat
import sys
from uuid import uuid4
from zipfile import ZipFile, ZipInfo

import pytest
from sqlalchemy import text

WEB = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WEB))
from deployment import upgrade_package as packages
from deployment.config import DeploymentConfig


def package_manifest(files, *, source="1" * 40, generation=1):
    return {"product_name": packages.PRODUCT_NAME + " Web Center", "gui_executable": packages.PRODUCT_EXE,
            "layout": 2, "version": "04-B test", "source_commit": source, "winsw_sha256": packages.WIN_SW_SHA,
            "upgrade": {"protocol": 1, "platform": "windows-x64", "generation": generation,
                        "alembic": packages.LEGACY_REVISION, "sources": {packages.LEGACY: packages.LEGACY_REVISION}},
            "files": {name: sha256(data).hexdigest() for name, data in files.items()}}


def write_package(path, files, manifest, extra=()):
    with ZipFile(path, "w") as zipped:
        for name, data in files.items():
            zipped.writestr("YindaWebCenter/" + name, data)
        if manifest is not None:
            zipped.writestr("YindaWebCenter/build-manifest.json", json.dumps(manifest, ensure_ascii=False))
        for name, data in extra:
            zipped.writestr(name, data)
    return sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def payload(monkeypatch):
    data = {name: name.encode() for name in packages.REQUIRED}
    for name in packages.EXECUTABLES:
        data[name] = b"MZ" + b"\0" * 58 + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86" + name.encode()
    data[packages.BUILD_INFO] = json.dumps({"version": "04-B test", "source_commit": "1" * 40}).encode()
    monkeypatch.setattr(packages, "WIN_SW_SHA", sha256(data[packages.WRAPPER]).hexdigest())
    return data


def test_zip_roundtrip_and_version_contract(tmp_path, payload):
    path = tmp_path / "complete.zip"
    staging = tmp_path / "stage"
    staging.mkdir()
    digest = write_package(path, payload, package_manifest(payload))
    target, _, size = packages.inspect_zip(path, digest, destination=staging)
    assert size and packages.program_identity(staging)["source_commit"] == target["source_commit"]
    legacy = {"source_commit": packages.LEGACY, "upgrade": {"alembic": packages.LEGACY_REVISION}}
    packages.assert_upgrade(legacy, target)
    with pytest.raises(ValueError, match="允许的升级"):
        packages.assert_upgrade(legacy | {"source_commit": "2" * 40}, target)
    with pytest.raises(ValueError, match="允许的升级"):
        packages.assert_upgrade(legacy | {"upgrade": {"alembic": packages.LEGACY_REVISION, "generation": 2}}, target)


@pytest.mark.parametrize("name", ["../escaped.txt", "_internal/../../x", "C:/x", "_internal/CON.txt",
                                  "_internal/aux .txt", "_internal/runtime.env", "_internal/real.sqlite",
                                  "_internal/payload.ps1", "service/YindaWebService.xml", "/absolute"])
def test_zip_unsafe_paths_refused(tmp_path, payload, name):
    path = tmp_path / "unsafe.zip"
    digest = write_package(path, payload, package_manifest(payload), [("YindaWebCenter/" + name, b"x")])
    with pytest.raises(ValueError):
        packages.inspect_zip(path, digest)


@pytest.mark.parametrize("anomaly", ["missing_manifest", "mismatch", "duplicate", "case", "link", "unlisted",
                                    "corrupt", "space", "external_hash"])
def test_zip_checks_discrepancies(tmp_path, payload, monkeypatch, anomaly):
    path = tmp_path / "check.zip"
    manifest = package_manifest(payload)
    extra = []
    if anomaly == "missing_manifest":
        manifest = None
    elif anomaly == "mismatch":
        manifest["files"][packages.PRODUCT_EXE] = "a" * 64
    elif anomaly == "duplicate":
        name = "YindaWebCenter/" + next(iter(payload))
        extra.append((name, b"duplicate"))
    elif anomaly == "case":
        extra.append(("YindaWebCenter/_INTERNAL/ASSETS/BUILD-INFO.JSON", b"case"))
    elif anomaly == "link":
        info = ZipInfo("YindaWebCenter/_internal/link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        extra.append((info, b"target"))
    elif anomaly == "unlisted":
        extra.append(("YindaWebCenter/_internal/not-in-manifest.txt", b"extra"))
    if anomaly == "duplicate":
        with pytest.warns(UserWarning):
            digest = write_package(path, payload, manifest, extra)
    else:
        digest = write_package(path, payload, manifest, extra)
    if anomaly == "corrupt":
        path.write_bytes(path.read_bytes()[:-20])
        digest = sha256(path.read_bytes()).hexdigest()
    if anomaly == "external_hash":
        digest = "0" * 64
    destination = None
    if anomaly == "space":
        destination = tmp_path / "out"
        destination.mkdir()
        from types import SimpleNamespace
        monkeypatch.setattr(packages.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    from zipfile import BadZipFile
    with pytest.raises((ValueError, RuntimeError, BadZipFile)):
        packages.inspect_zip(path, digest, destination=destination)


@pytest.mark.parametrize(("running", "inside", "failure"), [
    (True, False, None), (False, True, None), (True, True, "snapshot"), (True, False, "backup"),
    (False, True, "replace"), (True, False, "readiness"), (False, False, "resume"),
    (True, True, "file-in-use"), (False, False, "migration-interrupted"),
])
def test_program_switch_and_rollback_preserve_runtime(tmp_path, payload, monkeypatch, isolated_maintenance_acl,
                                                       running, inside, failure):
    from deployment import startup_state, upgrade_worker as w
    from deployment.service import ServiceManager
    from deployment.network import network_snapshot
    program = tmp_path / "program"
    data = program / "data" if inside else tmp_path / "persistent"
    config = DeploymentConfig(program, data, db_password="isolated-test-password")
    config.ensure_directories()
    config.save()
    config.state_file.write_text('{"phase":"ready"}', "utf-8")
    adapter = ServiceManager(config)
    adapter.wrapper.parent.mkdir()
    adapter.write_xml()
    assets = dict(payload)
    record = {"installation_id": config.installation_id, "token": uuid4().hex,
              "phase": "prepared", "unpacked_size": 1000, "was_running": running,
              "scm": {"start_type": 2, "delayed": True, "failure": {}}, "network": network_snapshot(config)}
    work, scratch = w.work_paths(config, record)
    work.mkdir()

    def write_image(root, digest, generation, sources):
        items = assets | {packages.BUILD_INFO: json.dumps({"version": "04-B test", "source_commit": digest}).encode()}
        manifest = package_manifest(items, source=digest, generation=generation)
        manifest["upgrade"]["sources"] = sources
        for name, content in items.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (root / packages.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False), "utf-8")
        return packages.program_identity(root)

    record["source"] = write_image(program, "1" * 40, 1, {packages.LEGACY: packages.LEGACY_REVISION})
    record["target"] = write_image(work / "target", "2" * 40, 2, {"1" * 40: packages.LEGACY_REVISION})
    (config.storage_dir / "data.bin").write_bytes(b"business")
    before = {name: path.read_bytes() for name, path in w.runtime_paths(config).items()}
    markers = []
    state = {"status": "running" if running else "stopped", "scm": record["scm"].copy()}

    class Manager:
        def control(self, action, **kwargs):
            markers.append(action)
            if action == "start" and startup_state.upgrade_pending(config):
                assert startup_state.check_backend_start(config) == "upgrade"
                with pytest.raises(RuntimeError, match="本地升级"):
                    startup_state.check_backend_start(config)
                if failure == "readiness":
                    raise RuntimeError("synthetic readiness failure")
            state["status"] = "running" if action == "start" else "stopped"

        def wait_ready(self):
            return True

    manager = Manager()
    monkeypatch.setattr(w, "check_wrapper", lambda _: None)
    monkeypatch.setattr(w, "owned_state", lambda *_, **kwargs: state["status"])
    monkeypatch.setattr(w, "safety_config", lambda _: state["scm"])

    def settle(*args):
        manager.control("stop")
        state["scm"].update(start_type=4, delayed=False)

    monkeypatch.setattr(w, "stop_installation", settle)
    monkeypatch.setattr(w, "confirm_consoles_closed", lambda _: None)
    monkeypatch.setattr(w, "restore_scm", lambda *_: state.update(scm=record["scm"].copy()))
    monkeypatch.setattr(w, "set_start_type", lambda _, kind: state["scm"].update(start_type=kind, delayed=False))
    monkeypatch.setattr(w.database, "migration_path", lambda *_: None)
    monkeypatch.setattr(w.database, "before_upgrade", lambda *_, **kwargs: {"identity": "isolated", "size": 1})
    def migrate(_, r, save):
        save("target catalog")
        if failure == "migration-interrupted":
            raise RuntimeError("synthetic interruption after migration")

    monkeypatch.setattr(w.database, "migrate", migrate)
    monkeypatch.setattr(w.database, "exact_safety", lambda *_: (work / "verified-safety", {}))
    monkeypatch.setattr(w.database, "restore_upgrade_database", lambda *_: markers.append("db-rollback"))
    monkeypatch.setattr(w.database, "verify_original", lambda *_: None)
    monkeypatch.setattr(w, "check_storage", lambda *_: None)

    def backup(*args, **kwargs):
        assert not (program / packages.PRODUCT_EXE).exists()
        assert not (program / packages.BACKEND / "YindaWebServer.exe").exists()
        assert state["status"] == "stopped" and state["scm"]["start_type"] == 4
        if failure == "backup":
            raise RuntimeError("synthetic backup failure")
        return work / "verified-safety"

    monkeypatch.setattr(w, "create_full_backup", backup)
    monkeypatch.setattr(w, "verify_selected", lambda *_: ({}, "digest"))
    w.save(config, record, "prepared")
    if failure:
        if failure == "file-in-use" and os.name != "nt":
            pytest.skip("Windows file sharing only")
        with monkeypatch.context() as injected:
            if failure == "snapshot":
                def fail_snapshot(*args, **kwargs):
                    raise RuntimeError("synthetic snapshot failure")
                injected.setattr(w, "copy_program", fail_snapshot)
            if failure in {"replace", "resume"}:
                original = w.durable_move
                def fail_replace(source, target):
                    if target == program / "_internal":
                        raise OSError("synthetic replacement interruption")
                    original(source, target)
                injected.setattr(w, "durable_move", fail_replace)
            if failure == "file-in-use":
                with (program / packages.PRODUCT_EXE).open("rb"), pytest.raises(OSError):
                    w.upgrade(config, record, work, scratch, manager)
            else:
                with pytest.raises((RuntimeError, OSError), match="synthetic"):
                    w.upgrade(config, record, work, scratch, manager)
        assert startup_state.upgrade_pending(config)
        reopened = startup_state.read_state(config, startup_state.upgrade_path(config))
        assert w.rollback(config, reopened, work, scratch, manager) == 0
        assert packages.program_identity(program) == record["source"]
        assert ("db-rollback" in markers) == bool(reopened.get("safety"))
    else:
        assert w.upgrade(config, record, work, scratch, manager) == 0
        assert packages.program_identity(program) == record["target"]
        assert startup_state.read_state(config, startup_state.upgrade_path(config))["phase"] == "committed"
    assert not startup_state.upgrade_pending(config)
    assert state["status"] == ("running" if running else "stopped") and state["scm"] == record["scm"]
    assert before == {name: path.read_bytes() for name, path in w.runtime_paths(config).items()}
    assert (config.storage_dir / "data.bin").read_bytes() == b"business"


def test_upgrade_commit_point_opens_business_without_offering_rollback(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from deployment import startup_state, upgrade_handoff, upgrade_worker
    from server_entry import health_only_until_complete

    config = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="isolated-test-password")
    config.save()
    record = {"installation_id": config.installation_id, "token": uuid4().hex}
    work, _ = upgrade_worker.work_paths(config, record)
    work.mkdir()
    upgrade_worker.save(config, record, "verifying")
    app = FastAPI()
    writes = []

    @app.get("/api/v1/health")
    def health():
        return {"status": "ok"}

    @app.post("/business")
    def write():
        writes.append("after upgrade")
        return {"recorded": True}

    with TestClient(health_only_until_complete(app, pending=lambda: startup_state.upgrade_pending(config))) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.post("/api/v1/health").status_code == 503
        assert client.post("/business").status_code == 503 and not writes
        upgrade_worker.save(config, record, "committed")
        assert client.post("/business").status_code == 200 and writes == ["after upgrade"]
        assert not startup_state.upgrade_pending(config)
    with pytest.raises(RuntimeError, match="没有待接续"):
        upgrade_handoff.handoff(config.install_root, rollback=True)
    with pytest.raises(RuntimeError, match="不能回退快照"):
        upgrade_worker.rollback(config, record, work, tmp_path, None)


@pytest.mark.skipif(os.environ.get("YINDA_UNIFIED_TEST_CLUSTER") != "1", reason="explicit isolated PG17 only")
@pytest.mark.parametrize("fail_migration", (False, True))
def test_pg17_cross_structure_upgrade_and_transactional_rollback(tmp_path, monkeypatch, isolated_maintenance_acl, fail_migration):
    from alembic.config import Config
    from deployment import database, upgrade_database as upgrade
    from deployment.backup_database import create_full_backup
    from deployment.backup_files import verify
    from deployment.provision import create_dedicated_database
    from app.core.config import BACKEND_DIR

    token = uuid4().hex[:8]
    config = DeploymentConfig(tmp_path / "program", tmp_path / "persistent", db_port=int(os.environ["DB_PORT"]),
        db_name="yinda_04b_" + token, db_user="yinda_04b_user_" + token,
        db_password="Only-04B-Password-2026!", pg_bin=os.environ["YINDA_TEST_PG_BIN"])
    config.save()
    create_dedicated_database(config, {"username": os.environ["DB_USER"], "password": os.environ["DB_PASSWORD"],
                                       "create_dedicated": True})
    database.initialize(config, "new", "admin", "Only-04B-Admin-2026!")
    source = {"source_commit": packages.LEGACY, "upgrade": {"alembic": packages.LEGACY_REVISION}}
    target = {"source_commit": "1" * 40, "upgrade": {"alembic": "upgrade_test_01"}}
    (config.install_root / packages.MANIFEST).write_text(json.dumps(source | {"version": "synthetic source"}), "utf-8")
    uid = uuid4().hex
    engine = database.connect_engine(config)
    sentinel = config.storage_dir / "isolated.bin"
    sentinel.write_bytes(b"before upgrade")
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO projects(project_uid,name,short_name) VALUES(:uid,'原项目','原简称')"),
                           {"uid": uid})
    before = upgrade.before_upgrade(config, source, offline=True)
    backup = create_full_backup(config, purpose="upgrade", expected_revision=packages.LEGACY_REVISION)
    _, digest = verify(backup)

    fixture = tmp_path / "synthetic-migrations"
    shutil.copytree(BACKEND_DIR / "alembic", fixture, ignore=shutil.ignore_patterns("__pycache__"))
    (fixture / "versions" / "upgrade_test.py").write_text(
        "from alembic import op\nfrom sqlalchemy import Column, Integer, String\n"
        "revision = 'upgrade_test_01'\ndown_revision = '20261024_0214'\n"
        "branch_labels = None\ndepends_on = None\n"
        "def upgrade():\n"
        "    op.add_column('projects', Column('upgrade_note', String(50)))\n"
        "    op.execute(\"UPDATE projects SET upgrade_note='transformed', name='changed'\")\n"
        "    op.drop_column('projects', 'short_name')\n"
        "    op.create_table('upgrade_probe', Column('id', Integer, primary_key=True))\n"
        + ("    raise RuntimeError('synthetic migration failure')\n" if fail_migration else ""), encoding="utf-8")
    def synthetic_config():
        cfg = Config(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(fixture))
        return cfg
    monkeypatch.setattr(database, "migration_config", synthetic_config)
    monkeypatch.setattr(upgrade, "migration_config", synthetic_config)
    record = {"phase": "migrating", "source": source, "target": target, "database": before,
              "safety": {"name": backup.name, "digest": digest}}

    def save_catalog(value):
        record["target_catalog"] = value

    if fail_migration:
        with pytest.raises(RuntimeError, match="synthetic migration failure"):
            upgrade.migrate(config, record, save_catalog)
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT to_regclass('public.upgrade_probe')")) is None
            assert connection.scalar(text("SELECT short_name FROM projects")) == "原简称"
    else:
        upgrade.migrate(config, record, save_catalog)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT project_uid,upgrade_note FROM projects")).one() == (uid, "transformed")
            assert connection.scalar(text("SELECT to_regclass('public.upgrade_probe')")) == "upgrade_probe"
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE public.untracked(id int)"))
        record["phase"] = "reverting"
        with pytest.raises(RuntimeError, match="未登记"):
            upgrade.restore_upgrade_database(config, record, tmp_path)
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE public.untracked"))
        with pytest.raises(RuntimeError, match="结构版本"):
            from deployment.backup_database import compatible
            with engine.connect() as connection:
                snap = database.inspect_database(connection)
                manifest, _ = verify(backup)
                compatible(config, manifest, snap, before["identity"])
    record["phase"] = "reverting"
    saved_file = backup / "storage/isolated.bin"
    safety_bytes = saved_file.read_bytes()
    saved_file.write_bytes(b"intentionally damaged safety copy")
    try:
        with pytest.raises(RuntimeError):
            upgrade.restore_upgrade_database(config, record, tmp_path)
    finally:
        saved_file.write_bytes(safety_bytes)
    upgrade.restore_upgrade_database(config, record, tmp_path)
    upgrade.verify_original(config, record)
    upgrade.restore_upgrade_database(config, record, tmp_path)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT project_uid,name,short_name FROM projects")).one() == (uid, "原项目", "原简称")
        assert connection.scalar(text("SELECT to_regclass('public.upgrade_probe')")) is None
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == packages.LEGACY_REVISION
    assert sentinel.read_bytes() == b"before upgrade" and verify(backup)[1] == digest
    print(json.dumps({"PG17": True, "migration_error_injected": fail_migration, "source_revision": packages.LEGACY_REVISION,
                      "synthetic_target_revision": target["upgrade"]["alembic"], "uid_preserved": True,
                      "original_column_restored": True, "target_table_absent": True, "safety": digest}))
    engine.dispose()
