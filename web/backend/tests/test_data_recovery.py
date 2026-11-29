"""Exercise the real PG17 and file recovery path inside an opt-in isolated cluster."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

WEB = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WEB))
from app.db.session import SessionLocal
from app.main import app
from app.services import result_submission_service, survey_task_service
from deployment import backup_files, data_maintenance, startup_state
from deployment.config import DeploymentConfig
from deployment.database import connect_engine, initialize
from deployment.provision import create_dedicated_database
from deployment.service import ServiceManager
from server_console_core import ServerManager
from server_entry import health_only_until_complete
from tests.auth_helpers import cleanup_test_user, create_test_user, login_client
from tests.test_result_workflow_api import accept_formal, create_project_batch_and_task, make_formal_result_package


def seed_business():
    admin = create_test_user("admin")
    manager = create_test_user("manager")
    client = TestClient(app)
    csrf = login_client(client, admin.username)
    office = TestClient(app)
    office_csrf = login_client(office, manager.username)
    project, batch, task, scope = create_project_batch_and_task(client, csrf, uuid4().hex[:8])
    task_uid = task["task_uid"]
    task_url = f"/api/v1/survey-tasks/{task_uid}/download"
    downloaded = client.get(task_url)
    assert downloaded.status_code == 200
    package, _, record = make_formal_result_package(project_uid=project, batch_uid=batch,
                                                    task_uid=task_uid, scope=scope, media_count=1)
    uploaded = office.post("/api/v1/result-submissions/upload", headers={"X-CSRF-Token": office_csrf},
                           files={"file": ("isolation.ydresult", package, "application/octet-stream")})
    assert uploaded.status_code == 201, uploaded.text
    uid = uploaded.json()["submission_uid"]
    accept_formal(client, csrf, uid)
    imported = client.post(f"/api/v1/result-submissions/{uid}/import", headers={"X-CSRF-Token": csrf})
    assert imported.status_code == 200, imported.text
    with ZipFile(io.BytesIO(package)) as archive:
        media = json.loads(archive.read("data/survey_media.json"))["items"][0]
        image = archive.read(media["package_path"])
    media_url = f"/api/v1/central-records/{record}/media/{media['media_uid']}"
    assert client.get(media_url).content == image
    return admin, manager, client, project, task_url, downloaded.content, media_url, image


@pytest.mark.skipif(os.environ.get("YINDA_UNIFIED_TEST_CLUSTER") != "1", reason="opt-in isolated PG17 only")
def test_r10_health_only_window_preserves_real_audit_records(tmp_path):
    journal = tmp_path / "data-maintenance.json"
    journal.touch()

    def audit_count():
        with SessionLocal() as session:
            return session.scalar(text("SELECT count(*) FROM audit_events"))

    paths = ("/api/v1/health", "/api/v1/health/database")
    mutations = ("POST", "PUT", "PATCH", "DELETE")
    before = audit_count()
    with TestClient(health_only_until_complete(app, journal)) as client:
        for path in paths:
            assert client.get(path).status_code == 200
            for method in (*mutations, "HEAD", "OPTIONS"):
                assert client.request(method, path).status_code == 503
        for path in ("/api/v1/projects", "/api/v1/health/", "/api/v1/%68ealth"):
            assert client.get(path, follow_redirects=False).status_code == 503
        assert client.post("/api/v1/projects", json={"name": "blocked"}).status_code == 503
        assert audit_count() == before

        journal.unlink()
        assert client.get("/api/v1/projects").status_code == 401
        for path in paths:
            assert client.get(path).status_code == 200
            for method in mutations:
                assert client.request(method, path).status_code == 405
        admin = create_test_user("admin")
        try:
            login_client(client, admin.username)
            assert client.get("/api/v1/projects").status_code == 200
        finally:
            cleanup_test_user(admin.user_uid)
    after = audit_count()
    assert after == before + 9
    print(json.dumps({"R10": {"audit_before": before, "audit_pending": before, "audit_after": after,
                              "health_get": 200, "blocked_requests": 503, "normal_health_mutations": 405,
                              "normal_authenticated_business_get": 200}}))


@pytest.mark.parametrize("link_kind", ("hardlink", "junction"))
def test_r11_refuses_to_use_or_remove_linked_original(tmp_path, isolated_maintenance_acl, link_kind):
    config = DeploymentConfig(tmp_path / "program", tmp_path / "data", db_password="isolated-test-password")
    config.ensure_directories()
    config.save()
    (config.storage_dir / "file").write_bytes(b"pristine")
    folder = backup_files.create_target(config)
    folders, files = backup_files.copy_storage(config.storage_dir, folder / "storage")
    manifest = {"format": backup_files.FORMAT, "complete": True, "created_at": "test", "database": config.db_name,
                "installation_id": config.installation_id, "alembic": "head", "build": {"version": "test"},
                "database_identity": {}, "directories": folders,
                "files": files | {"database.dump": {"size": 1, "sha256": "0" * 64}}}
    record = {"operation": "restore", "phase": "changing", "token": uuid4().hex, "safety": {"name": folder.name}}
    root = data_maintenance.transaction_root(config, record)
    old = root / "old/storage"
    outside = tmp_path / "unrelated"
    outside.mkdir()
    external_file = outside / "file"
    external_file.write_bytes(b"pristine")
    if link_kind == "junction":
        winapi = pytest.importorskip("_winapi")
        old.parent.mkdir(parents=True)
        winapi.CreateJunction(str(outside), str(old))
    else:
        old.mkdir(parents=True)
        os.link(external_file, old / "file")
    try:
        replacement = data_maintenance.rollback_storage(config, record, manifest, None)
        assert replacement != old and replacement.is_relative_to(root)
        assert record["original_storage"]["condition"] == "unsafe"
        assert data_maintenance.cleanup(config, record)
        assert external_file.read_bytes() == (replacement / "file").read_bytes()
        assert (replacement / "file").stat().st_nlink == 1
        if link_kind == "junction":
            assert old.is_junction()
        else:
            assert external_file.stat().st_nlink == 2
    finally:
        if link_kind == "junction":
            old.rmdir()


@pytest.mark.skipif(os.environ.get("YINDA_UNIFIED_TEST_CLUSTER") != "1", reason="opt-in isolated PG17 only")
def test_backup_restore_real_database_and_files(tmp_path, monkeypatch, isolated_maintenance_acl):
    import ctypes
    token = uuid4().hex[:8]
    config = DeploymentConfig(tmp_path / "program", tmp_path / "persistent", db_port=int(os.environ["DB_PORT"]),
        db_name="yinda_04a_" + token, db_user="yinda_04a_user_" + token,
        db_password="Only-04A-Password-2026!", pg_bin=os.environ["YINDA_TEST_PG_BIN"])
    config.save()
    create_dedicated_database(config, {"username": os.environ["DB_USER"], "password": os.environ["DB_PASSWORD"],
                                       "create_dedicated": True})
    initialize(config, "new", "admin", "Only-04A-Admin-2026!")
    engine = connect_engine(config)
    monkeypatch.setitem(SessionLocal.kw, "bind", engine)
    monkeypatch.setattr(survey_task_service, "BACKEND_ROOT", config.data_root)
    monkeypatch.setattr(survey_task_service, "TASK_STORAGE_ROOT", config.storage_dir / "tasks")
    monkeypatch.setattr(result_submission_service, "BACKEND_ROOT", config.data_root)
    monkeypatch.setattr(result_submission_service, "STORAGE_ROOT", config.storage_dir)
    monkeypatch.setattr(result_submission_service, "INCOMING_DIR", config.storage_dir / "incoming")
    monkeypatch.setattr(result_submission_service, "SUBMISSIONS_DIR", config.storage_dir / "result_submissions")
    monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: True)
    monkeypatch.setattr(ServiceManager, "protect_config", lambda _: None)
    monkeypatch.setattr(ServiceManager, "recover_residual", lambda _: None)
    state = {"owned": True, "state": "stopped", "account": "LocalService"}
    monkeypatch.setattr(ServiceManager, "status", lambda _: state)
    monkeypatch.setattr(ServiceManager, "control", lambda *_: pytest.fail("stopped service must stay stopped"))
    admin, operator, old_cookie, project, task_url, task_bytes, media_url, image = seed_business()
    config_before = config.config_file.read_bytes()
    console = ServerManager(config.install_root)
    (config.storage_dir / "extra").mkdir()
    (config.storage_dir / "extra/loose.bin").write_bytes(b"storage-A")
    console.backup()
    a = backup_files.history(config)[0]
    assert a["integrity"] == backup_files.PENDING
    console.verify_backup(a["name"])
    manifest_a, digest_a = backup_files.verify(Path(a["path"]))
    assert manifest_a["business"]["packaged_media"] == 1
    assert manifest_a["business"]["referenced_files"] == 2
    assert all(manifest_a["business"]["table_counts"][table] for table in (
        "users", "projects", "survey_batches", "master_offices", "master_canals", "audit_events"))
    assert manifest_a["files"]["storage/extra/loose.bin"]["sha256"] == sha256(b"storage-A").hexdigest()

    with engine.begin() as connection:
        original_name = connection.scalar(text("SELECT name FROM projects WHERE project_uid=:uid"), {"uid": project})
        connection.execute(text("UPDATE projects SET name='项目B' WHERE project_uid=:uid"), {"uid": project})
        connection.execute(text("DELETE FROM auth_sessions"))
    (config.storage_dir / "extra/loose.bin").write_bytes(b"storage-B")
    (config.storage_dir / "extra/only-b.bin").write_bytes(b"only B")
    assert "已恢复选定备份" in console.restore_data(a["name"], digest_a)
    safety = backup_files.history(config)[0]
    assert original_name != "项目B"
    assert config.config_file.read_bytes() == config_before
    assert old_cookie.get("/api/v1/auth/me").status_code == 401
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT name FROM projects WHERE project_uid=:uid"), {"uid": project}) == original_name
        assert connection.scalar(text("SELECT role FROM users WHERE user_uid=:uid"), {"uid": operator.user_uid}) == "manager"
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == manifest_a["alembic"]
        assert connection.scalar(text("SELECT count(*) FROM auth_sessions")) == 0
    backup_files.check_storage(config.storage_dir, manifest_a)
    with TestClient(app) as reading:
        login_client(reading, admin.username)
        task = reading.get(task_url)
        assert task.status_code == 200 and task.content == task_bytes
        media = reading.get(media_url)
        assert media.status_code == 200 and media.content == image

    assert "已恢复选定备份" in console.restore_data(safety["name"], safety["digest"])
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT name FROM projects WHERE project_uid=:uid"), {"uid": project}) == "项目B"
    manifest_b, _ = backup_files.verify(Path(safety["path"]))
    backup_files.check_storage(config.storage_dir, manifest_b)
    assert (config.storage_dir / "extra/only-b.bin").read_bytes() == b"only B"

    held = config.data_root / "held-storage"
    config.storage_dir.rename(held)
    with pytest.raises(RuntimeError, match="离线诊断"):
        console.restore_data(a["name"], digest_a)
    assert not config.storage_dir.exists() and not startup_state.data_path(config).exists()
    held.rename(config.storage_dir)

    task_package = next(config.storage_dir.rglob("*.ydtask"))
    task_package.write_bytes(b"corrupted-current-task")
    with pytest.raises(RuntimeError, match="离线诊断"):
        console.restore_data(a["name"], digest_a)
    assert not startup_state.data_path(config).exists()
    assert task_package.read_bytes() == b"corrupted-current-task"
    task_package.write_bytes(task_bytes)
    backup_files.check_storage(config.storage_dir, manifest_b)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT name FROM projects WHERE project_uid=:uid"), {"uid": project}) == "项目B"

    def clone_a():
        dest = backup_files.create_target(config)
        shutil.copytree(Path(a["path"]), dest, dirs_exist_ok=True)
        return dest

    bad = clone_a()
    (bad / "manifest.json").unlink()
    with pytest.raises(RuntimeError, match="清单缺失"):
        console.verify_backup(bad.name)
    (bad / "manifest.json").write_bytes((Path(a["path"]) / "manifest.json").read_bytes())
    (bad / "storage/extra/loose.bin").write_bytes(b"tampered!")
    with pytest.raises(RuntimeError, match="SHA-256"):
        console.verify_backup(bad.name)
    assert next(item for item in backup_files.history(config) if item["name"] == bad.name)["integrity"] == backup_files.DAMAGED
    for changes, reason in (({"installation_id": uuid4().hex}, "其他安装"), ({"alembic": "other"}, "结构版本")):
        foreign = clone_a()
        (foreign / "manifest.json").write_text(json.dumps(manifest_a | changes), encoding="utf-8")
        _, altered_digest = backup_files.verify(foreign)
        with pytest.raises(RuntimeError, match=reason):
            console.restore_data(foreign.name, altered_digest)
        assert not startup_state.data_path(config).exists()

    original_action = ServiceManager.server_action

    invalid_archive = clone_a()
    dump_file = invalid_archive / "database.dump"
    archive_bytes = dump_file.read_bytes()
    dump_file.write_bytes(archive_bytes[:-64])  # Keep the TOC intact and truncate the last data block.
    manifest_invalid = manifest_a | {"files": manifest_a["files"] | {"database.dump": backup_files.file_info(dump_file)}}
    (invalid_archive / "manifest.json").write_text(json.dumps(manifest_invalid), encoding="utf-8")
    _, invalid_digest = backup_files.verify(invalid_archive)
    rollback_checked = []

    def observe_tool(self, action, **kwargs):
        try:
            return original_action(self, action, **kwargs)
        except RuntimeError:
            if action == "--data-restore":
                with engine.connect() as connection:
                    assert connection.scalar(text("SELECT name FROM projects WHERE project_uid=:uid"), {"uid": project}) == "项目B"
                    assert connection.scalar(text("SELECT count(*) FROM public.survey_tasks")) == 1
                rollback_checked.append(True)
            raise

    with monkeypatch.context() as mocked:
        mocked.setattr(ServiceManager, "server_action", observe_tool)
        with pytest.raises(RuntimeError, match="pg_restore 执行失败"):
            console.restore_data(invalid_archive.name, invalid_digest)
    assert rollback_checked == [True] and not startup_state.data_path(config).exists()
    backup_files.check_storage(config.storage_dir, manifest_b)

    def fail_safety(self, action, **kwargs):
        if action == "--data-backup":
            raise RuntimeError("synthetic safety backup failure")
        assert action != "--data-restore"
        return original_action(self, action, **kwargs)
    with monkeypatch.context() as mocked:
        mocked.setattr(ServiceManager, "server_action", fail_safety)
        with pytest.raises(RuntimeError, match="safety backup failure"):
            console.restore_data(a["name"], digest_a)
    assert not startup_state.data_path(config).exists()
    backup_files.check_storage(config.storage_dir, manifest_b)

    original_move = data_maintenance.move_storage
    def fail_second_move(source, target):
        if source.parent.name == "new":
            raise OSError("synthetic move failure")
        return original_move(source, target)
    with monkeypatch.context() as mocked:
        mocked.setattr(data_maintenance, "move_storage", fail_second_move)
        with pytest.raises(RuntimeError, match="原数据库与业务文件已从安全备份恢复"):
            console.restore_data(a["name"], digest_a)
    backup_files.check_storage(config.storage_dir, manifest_b)

    class Interrupted(BaseException):
        pass

    def interrupt_move(source, target):
        if source.parent.name == "new":
            raise Interrupted
        return original_move(source, target)
    def assert_start_blocked():
        command = [sys.executable, str(WEB / "server_entry.py"), "--config", str(config.config_file), "--serve"]
        attempt = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=25)
        assert attempt.returncode == 1 and startup_state.DATA_PENDING in attempt.stdout

    journal = startup_state.data_path(config)
    for fault in ("missing_file", "sha256"):
        with monkeypatch.context() as mocked:
            mocked.setattr(data_maintenance, "move_storage", interrupt_move)
            with pytest.raises(Interrupted):
                console.restore_data(a["name"], digest_a)
        pending = startup_state.read_state(config, journal)
        assert pending["phase"] == "changing"
        root = data_maintenance.transaction_root(config, pending)
        broken = root / "old/storage/extra/loose.bin"
        if fault == "missing_file":
            broken.unlink()
        else:
            broken.write_bytes(b"damaged-B")
        safety_path = backup_files.backup_path(config, pending["safety"]["name"])
        assert backup_files.verify(safety_path)[1] == pending["safety"]["digest"]
        assert_start_blocked()
        if fault == "sha256":
            def staging_failed(*_):
                raise OSError("synthetic re-stage failure")

            with monkeypatch.context() as mocked:
                mocked.setattr(data_maintenance, "stage_storage", staging_failed)
                with pytest.raises(OSError, match="re-stage failure"):
                    ServerManager(config.install_root).recover_data()
            diagnostic = startup_state.read_state(config, journal)["original_storage"]
            assert diagnostic["condition"] == "damaged" and "SHA-256" in diagnostic["detail"]
            assert_start_blocked()
        result = ServerManager(config.install_root).recover_data()
        assert "原数据库与业务文件" in result and "原暂存目录已保留" in result
        assert str(root / "old/storage") in result and not journal.exists()
        diagnostic = json.loads((root / "rollback-diagnostic.json").read_text(encoding="utf-8"))
        assert diagnostic["condition"] == "damaged" and diagnostic["path"] == str(root / "old/storage")
        if fault == "missing_file":
            assert not broken.exists() and broken.parent.is_dir()
        else:
            assert broken.read_bytes() == b"damaged-B"
        assert backup_files.verify(safety_path)[1] == pending["safety"]["digest"]
        backup_files.check_storage(config.storage_dir, manifest_b)
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT name FROM projects WHERE project_uid=:uid"), {"uid": project}) == "项目B"
        print(json.dumps({"R11": fault, "rollback": "safety backup", "safety_digest": pending["safety"]["digest"],
                          "original_retained": True, "database_and_storage_match": True}))

    phases = []
    state["state"] = "running"
    def control(_, action):
        phases.append(action)
        if action == "start":
            assert startup_state.check_backend_start(config) is True
            with pytest.raises(RuntimeError, match="上次数据维护"):
                startup_state.check_backend_start(config)
            if phases.count("start") == 1:
                raise RuntimeError("synthetic readiness failure")
        state["state"] = "running" if action == "start" else "stopped"
    with monkeypatch.context() as mocked:
        mocked.setattr(ServiceManager, "control", control)
        with pytest.raises(RuntimeError, match="Web 未恢复就绪"):
            console.restore_data(a["name"], digest_a)
        assert startup_state.read_state(config, startup_state.data_path(config))["phase"] == "target_ready"
        backup_files.check_storage(config.storage_dir, manifest_a)
        assert "已接续" in ServerManager(config.install_root).recover_data()
    assert phases == ["stop", "start", "start"] and not startup_state.data_path(config).exists()
    print(json.dumps({"PG": 17, "alembic": manifest_a["alembic"], "A_files": len(manifest_a["files"]) - 1,
                      "B_files": len(manifest_b["files"]) - 1, "task_sha256": sha256(task_bytes).hexdigest(),
                      "media_sha256": sha256(image).hexdigest(), "safety_backup": safety["name"],
                      "checks": ["A-B-A", "safety B", "revoked cookie", "manifest and SHA-256",
                                 "installation and revision", "real pg_restore transaction rollback",
                                 "missing safety", "directory error", "interrupted pair", "independent start denied",
                                 "one-time start and readiness retry"]}, ensure_ascii=False))
    engine.dispose()
