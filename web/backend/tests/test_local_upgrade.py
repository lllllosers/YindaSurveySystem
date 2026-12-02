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


@pytest.mark.parametrize("changed", (False, True))
def test_legacy_incident_closes_only_unmodified_installation(tmp_path, monkeypatch, changed):
    from deployment import upgrade_handoff as handoff, upgrade_scm
    from deployment.network import network_snapshot
    from deployment.startup_state import upgrade_path

    config = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="test-only-secret")
    config.ensure_directories()
    config.save()
    source = {"source_commit": packages.LEGACY}
    scm = {"start_type": 2, "delayed": True, "failure": {}}
    record = {"installation_id": config.installation_id, "token": uuid4().hex, "phase": "quiescing",
              "source": source, "target": {"source_commit": "83c7278eea335e8b3cdd5e4f4b89f13d0a57dc8a"},
              "scm": scm, "network": network_snapshot(config), "was_running": True}
    work = handoff.paths(config, record)
    for name in ("target", "worker"):
        (work / name).mkdir(parents=True)
    (work / "handoff.json").write_text(json.dumps({"token": record["token"]}), "utf-8")
    scratch = config.install_root / f".upgrade-{record['token']}"
    scratch.mkdir()
    if changed:
        (scratch / "suppressed").mkdir()
    state = upgrade_path(config)
    state.write_text(json.dumps(record), "utf-8")
    before = state.read_bytes()
    monkeypatch.setattr(handoff, "program_identity", lambda *_, **opts: source)
    monkeypatch.setattr(handoff, "owned_state", lambda _: "running")
    monkeypatch.setattr(upgrade_scm, "safety_config", lambda _: scm)
    monkeypatch.setattr(upgrade_scm, "check_wrapper", lambda _: None)
    monkeypatch.setattr(handoff.ServiceManager, "control", lambda *_: pytest.fail("old service must not be changed"))
    monkeypatch.setattr(handoff, "spawn_worker", lambda *_: pytest.fail("old worker must not run"))
    if changed:
        with pytest.raises(RuntimeError, match="痕迹"):
            handoff.close_legacy_incident.__wrapped__(config.install_root)
        assert state.read_bytes() == before
    else:
        assert "变更前安全结束" in handoff.close_legacy_incident.__wrapped__(config.install_root)
        assert handoff.status(config)["phase"] == "rolled_back"
        assert (work / "legacy-incident-original.json").read_bytes() == before
        handoff.cleanup_finished.__wrapped__(config.install_root)
        assert (work / "worker").is_dir() and (work / "target").is_dir()


def test_upgrade_progress_output_and_dual_failure_diagnostics(tmp_path, monkeypatch):
    import errno
    from types import SimpleNamespace
    import console_windows
    import psutil
    from deployment import upgrade_worker as worker
    from deployment.upgrade_diagnostics import export_report, step

    config = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="test-only-secret")
    config.ensure_directories()
    config.save()
    record = {"installation_id": config.installation_id, "token": uuid4().hex, "phase": "prepared", "handoff_protocol": 2}
    work, _ = worker.work_paths(config, record)
    work.mkdir()
    request = {"pid": 12, "created": 1, "token": record["token"]}
    (work / "handoff-go.json").write_text(json.dumps(request), "utf-8")
    monkeypatch.setattr(psutil, "Process", lambda _: SimpleNamespace(create_time=lambda: 1, name=lambda: "python.exe", wait=lambda **_: None))
    monkeypatch.setattr(console_windows, "ConsoleInstance", lambda: SimpleNamespace(claim=lambda _: None, release=lambda _: None, handles={}))
    monkeypatch.setattr(worker, "bind_tool_processes", lambda: None)
    monkeypatch.setattr(worker.ServiceManager, "status", lambda _: {"state": "running", "owned": True})

    def fail_upgrade(cfg, live, *args):
        worker.save(cfg, live, "quiescing", "准备停止后台")
        with step("设置服务启动类型"):
            raise OSError(errno.EINVAL, "password=should-not-be-exported")

    def fail_rollback(cfg, live, *args):
        worker.save(cfg, live, "reverting", "准备回退")
        with step("核对服务配置"):
            raise RuntimeError("session=should-not-be-exported")

    monkeypatch.setattr(worker, "upgrade", fail_upgrade)
    monkeypatch.setattr(worker, "rollback", fail_rollback)
    with monkeypatch.context() as broken_output:
        broken_output.setattr("builtins.print", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EINVAL, "broken output")))
        worker.save(config, record, "prepared")
        assert worker.run_worker.__wrapped__(config, request) == 1
    final = worker.read_state(config, worker.upgrade_path(config))
    assert final["first_failure"]["errno"] == errno.EINVAL
    assert final["recovery_failure"]["kind"] == "readback"
    assert final["first_failure"]["location"]
    report = tmp_path / "diagnostics.json"
    export_report(config.install_root, report)
    raw = report.read_text("utf-8")
    assert "should-not-be-exported" not in raw and config.db_password not in raw
    assert len(json.loads(raw)["events"]) == 2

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
    target, _, size, archive_sha = packages.inspect_zip(path, destination=staging)
    assert archive_sha == digest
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
    (True, False, "missing-file"), (True, False, "changed-file"), (True, False, "extra-file"),
])
def test_program_switch_and_rollback_preserve_runtime(tmp_path, payload, monkeypatch, isolated_maintenance_acl,
                                                       running, inside, failure):
    from deployment import startup_state, upgrade_worker as w
    from deployment import backup_files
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
    if failure == "migration-interrupted":
        record["target"]["upgrade"]["alembic"] = "upgrade_test_01"
        target_path = work / "target" / packages.MANIFEST
        target_manifest = json.loads(target_path.read_text("utf-8"))
        target_manifest["upgrade"]["alembic"] = "upgrade_test_01"
        target_path.write_text(json.dumps(target_manifest, ensure_ascii=False), "utf-8")
        record["target"] = packages.program_identity(work / "target")
    (config.storage_dir / "data.bin").write_bytes(b"business")
    before = {name: path.read_bytes() for name, path in w.runtime_paths(config).items()}
    markers = []
    state = {"status": "running" if running else "stopped", "scm": record["scm"].copy()}
    file_fault = failure in {"missing-file", "changed-file", "extra-file"}
    manifest = {}

    class Manager:
        def control(self, action, **kwargs):
            markers.append(action)
            if action == "start" and startup_state.upgrade_pending(config):
                assert startup_state.check_backend_start(config) == "upgrade"
                with pytest.raises(RuntimeError, match="本地升级"):
                    startup_state.check_backend_start(config)
                if failure == "readiness":
                    raise RuntimeError("synthetic readiness failure")
                if failure == "missing-file":
                    (config.storage_dir / "data.bin").unlink()
                elif failure == "changed-file":
                    (config.storage_dir / "data.bin").write_bytes(b"badbytes")
                elif failure == "extra-file":
                    (config.storage_dir / "extra.bin").write_bytes(b"extra")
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
    monkeypatch.setattr(w, "confirm_consoles_closed", lambda *_: None)
    monkeypatch.setattr(w, "restore_scm", lambda *_: state.update(scm=record["scm"].copy()))
    monkeypatch.setattr(w, "set_start_type", lambda _, kind: state["scm"].update(start_type=kind, delayed=False))
    monkeypatch.setattr(w.database, "migration_path", lambda *_: None)
    monkeypatch.setattr(w.database, "before_upgrade", lambda *_, **kwargs: {"identity": "isolated", "size": 1})

    def migrate(_, r, save):
        assert failure == "migration-interrupted", "same-structure upgrade must not run migrations"
        save("target catalog")
        raise RuntimeError("synthetic interruption after migration")

    monkeypatch.setattr(w.database, "migrate", migrate)

    def verify_target(*_):
        assert startup_state.upgrade_pending(config) and state["status"] == ("running" if running else "stopped")
        if file_fault:
            backup_files.check_storage(config.storage_dir, manifest)

    monkeypatch.setattr(w.database, "verify_target", verify_target)
    monkeypatch.setattr(w.database, "exact_safety", lambda *_: (work / "verified-safety", manifest))
    monkeypatch.setattr(w.database, "restore_upgrade_database", lambda *_: markers.append("db-rollback"))
    monkeypatch.setattr(w.database, "verify_original", lambda *_: None)
    if not file_fault:
        monkeypatch.setattr(w, "check_storage", lambda *_: None)

    def backup(*args, **kwargs):
        assert not (program / packages.PRODUCT_EXE).exists()
        assert not (program / packages.BACKEND / "YindaWebServer.exe").exists()
        assert state["status"] == "stopped" and state["scm"]["start_type"] == 4
        if failure == "backup":
            raise RuntimeError("synthetic backup failure")
        if file_fault:
            (work / "verified-safety").mkdir()
            folders, files = backup_files.copy_storage(config.storage_dir, work / "verified-safety/storage")
            manifest.update(format=backup_files.FORMAT, complete=True, directories=folders,
                            created_at="test", database=config.db_name, alembic=packages.LEGACY_REVISION,
                            installation_id=config.installation_id, database_identity={}, build={"version": "test"},
                            files=files | {"database.dump": {"size": 1, "sha256": "0" * 64}})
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
                messages = {"changed-file": "业务文件 SHA-256", "missing-file": "业务目录",
                            "extra-file": "业务目录", "snapshot": "制作原程序快照"}
                message = messages.get(failure, "synthetic")
                with pytest.raises((RuntimeError, OSError), match=message):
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
    assert not (config.storage_dir / "extra.bin").exists()


def test_rollback_service_pending_only_reconciles_scm(tmp_path, monkeypatch):
    from deployment import startup_state, upgrade_worker as worker
    from server_console_core import ServerManager

    config = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="isolated-test-password")
    config.ensure_directories()
    config.save()
    record = {"installation_id": config.installation_id, "token": uuid4().hex, "was_running": True,
              "service_pending": True}
    work, _ = worker.work_paths(config, record)
    work.mkdir()
    worker.save(config, record, "rolled_back")
    manager = ServerManager(config.install_root)
    for action in ("start", "stop", "restart"):
        with pytest.raises(RuntimeError, match="后台启停状态待处理"):
            manager._control.__wrapped__(manager, action)
    with pytest.raises(RuntimeError, match="后台启停状态待处理"):
        manager.stable_config()
    assert "后台启停状态待处理" in manager.logs("operations")
    assert startup_state.check_backend_start(config) is False

    class Service:
        running = False
        start_fails = True

        def control(self, action, *, verify):
            assert action == "start" and not verify
            if self.start_fails:
                raise RuntimeError("injected SCM start failure")
            self.running = True

        def wait_ready(self):
            return False

    service = Service()
    monkeypatch.setattr(worker, "owned_state", lambda *_, **kw: "running" if service.running else "stopped")
    monkeypatch.setattr(worker, "set_start_type", lambda *_: None)
    monkeypatch.setattr(worker, "restore_scm", lambda *_: None)
    monkeypatch.setattr(worker.database, "restore_upgrade_database", lambda *_: pytest.fail("database restore repeated"))
    monkeypatch.setattr(worker, "activate_storage", lambda *_: pytest.fail("storage restore repeated"))
    assert worker.finish_original_service(config, record, service) == 1
    assert startup_state.read_state(config, startup_state.upgrade_path(config))["service_pending"]
    service.start_fails = False
    assert worker.finish_original_service(config, record, service) == 0
    finished = startup_state.read_state(config, startup_state.upgrade_path(config))
    assert not finished["service_pending"] and "网页就绪待核对" in finished["detail"]
    assert manager.stable_config() == config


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
def test_pg17_same_structure_rejects_business_changes_and_restores(tmp_path, monkeypatch, isolated_maintenance_acl):
    from app.db.session import SessionLocal
    from app.services import result_submission_service, survey_task_service
    from deployment import database, upgrade_database as upgrade
    from deployment.backup_database import create_full_backup
    from deployment.backup_files import verify
    from deployment.provision import create_dedicated_database
    from tests.test_data_recovery import seed_business

    token = uuid4().hex[:8]
    config = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_port=int(os.environ["DB_PORT"]),
        db_name="yinda_04br1_" + token, db_user="yinda_04br1_user_" + token,
        db_password="Only-04BR1-Password-2026!", pg_bin=os.environ["YINDA_TEST_PG_BIN"])
    config.save()
    create_dedicated_database(config, {"username": os.environ["DB_USER"], "password": os.environ["DB_PASSWORD"],
                                       "create_dedicated": True})
    database.initialize(config, "new", "admin", "Only-04BR1-Admin-2026!")
    source = {"source_commit": packages.LEGACY, "upgrade": {"alembic": packages.LEGACY_REVISION}}
    target = source | {"source_commit": "1" * 40}
    (config.install_root / packages.MANIFEST).write_text(json.dumps(source | {"version": "synthetic source"}), "utf-8")
    engine = database.connect_engine(config)
    monkeypatch.setitem(SessionLocal.kw, "bind", engine)
    monkeypatch.setattr(survey_task_service, "BACKEND_ROOT", config.data_root)
    monkeypatch.setattr(survey_task_service, "TASK_STORAGE_ROOT", config.storage_dir / "tasks")
    monkeypatch.setattr(result_submission_service, "BACKEND_ROOT", config.data_root)
    monkeypatch.setattr(result_submission_service, "STORAGE_ROOT", config.storage_dir)
    monkeypatch.setattr(result_submission_service, "INCOMING_DIR", config.storage_dir / "incoming")
    monkeypatch.setattr(result_submission_service, "SUBMISSIONS_DIR", config.storage_dir / "result_submissions")
    seed_business()
    before = upgrade.before_upgrade(config, source, offline=True, same_structure=True)
    backup = create_full_backup(config, purpose="upgrade", expected_revision=packages.LEGACY_REVISION)
    manifest, digest = verify(backup)
    record = {"phase": "verifying", "source": source, "target": target, "database": before,
              "safety": {"name": backup.name, "digest": digest}}
    assert manifest["business"]["packaged_media"] == 1
    assert manifest["business"]["table_counts"]["central_survey_records"] > 0
    assert manifest["business"]["table_counts"]["master_canals"] > 0
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM auth_sessions"))
    upgrade.verify_target(config, record)
    assert upgrade.before_upgrade(config, source, offline=True, same_structure=True)["fields"] == before["fields"]

    for change in ("DELETE FROM master_canals", "UPDATE central_survey_records SET payload_json = '{}'::json",
                   "UPDATE central_inspection_results SET item_code = 'replaced-inspection-key'",
                   "UPDATE master_offices SET parent_department_uid = repeat('0', 32) "
                   "WHERE id = (SELECT min(id) FROM master_offices)"):
        with engine.connect() as connection, connection.begin() as transaction:
            assert connection.execute(text(change)).rowcount > 0
            with pytest.raises(RuntimeError, match="关键业务记录"):
                upgrade.validate_business(connection, config, database.inspect_database(connection), manifest, before, exact=True)
            transaction.rollback()
    with engine.begin() as connection:
        assert connection.execute(text("DELETE FROM central_survey_records")).rowcount > 0
    with pytest.raises(RuntimeError, match="关键业务记录"):
        upgrade.verify_target(config, record)
    record["phase"] = "reverting"
    upgrade.restore_upgrade_database(config, record, tmp_path)
    upgrade.verify_original(config, record)
    engine.dispose()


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
        upgrade.verify_target(config, record)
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
