"""Opt-in frozen EXE acceptance using a pre-created dedicated test database.

Never installs a service. Database tests are restricted to loopback and yinda_console_* names.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import httpx
from openpyxl import load_workbook
import psycopg
from psycopg.types.json import Jsonb

from backend.tests.task_fixtures import write_desktop_task_history
from deployment.backup_database import business_snapshot
from deployment.backup_files import file_info, inventory
from deployment.config import DeploymentConfig
from deployment.database import connect_engine, inspect_database
from deployment.installer import install_payload
from deployment.upgrade_database import business_fields
from deployment.windows_lock import MaintenancePermissionError, require_maintenance_admin
from branding import PRODUCT_EXE
from server_console_core import lan_ipv4
from shared.forms.engineering.registry import get_engineering_form_definitions
from shared.protocol.constants import CURRENT_TASK_SCHEMA_VERSION, SURVEY_TASK_PACKAGE_KIND
from shared.protocol.task_package_reader import load_survey_task_package


def capture_backup_inputs(config):
    directories, paths = inventory(config.storage_dir)
    files = {name: file_info(config.data_root / name) for name in paths}
    engine = connect_engine(config)
    try:
        with engine.connect() as connection:
            tables = inspect_database(connection)["tables"]
            records = business_snapshot(connection, tables, files, config.storage_dir)
            return directories, files, records, business_fields(connection)
    finally:
        engine.dispose()


def verify_running_backup_rejected(config, process, call):
    backups = config.data_root / "backups"
    before = {path.name for path in backups.iterdir()}
    inputs = capture_backup_inputs(config)
    attempt = call("--backup")
    assert attempt.returncode != 0, "Direct CLI backup succeeded while the backend was running."
    assert process.poll() is None, "The running backend exited during the backup attempt."
    for route in ("/api/v1/health", "/api/v1/health/database"):
        response = httpx.get(config.local_url + route, trust_env=False, timeout=2)
        assert response.status_code == 200
        assert response.json()["installation_id"] == config.installation_id
    assert {path.name for path in backups.iterdir()} == before, "Rejected backup created an output entry."
    assert capture_backup_inputs(config) == inputs, "Rejected backup changed business data or storage."


def verify_task_download(client, root, detail, contract, scope, filename):
    task_uid = detail["task_uid"]
    response = client.get(f"/api/v1/survey-tasks/{task_uid}/download")
    assert response.status_code == 200, response.text
    path = root / filename
    path.write_bytes(response.content)
    package = load_survey_task_package(path)
    assert package.manifest["package_kind"] == SURVEY_TASK_PACKAGE_KIND
    assert package.manifest["task_schema_version"] == package.task["task_schema_version"] == CURRENT_TASK_SCHEMA_VERSION
    assert package.manifest["package_uid"] == detail["package_uid"]
    assert package.manifest["task_uid"] == package.task["task_uid"] == task_uid
    assert package.task["lineage"] == {"parent_task_uid": None, "root_task_uid": task_uid, "depth": 0}
    assert package.task["project"]["project_uid"] == detail["project_uid"]
    assert package.task["survey_batch"]["survey_batch_uid"] == detail["survey_batch_uid"]
    assert package.task["assignment"]["organization_unit_uid"] == detail["organization_unit_uid"]
    assert package.task["assignment"]["department_uid"] == detail["department_uid"]
    assert package.task["scope"] == {
        "selected_management_scope_uids": [scope["management_scope_uid"]], "selected_management_scope_count": 1,
    }
    frozen_scope, = package.management_scopes
    assert {key: frozen_scope[key] for key in scope} == scope
    assert len(package.forms) == 14 and package.forms == tuple(contract["items"])
    assert detail["form_contract_version"] == contract["form_contract_version"]
    assert sha256(response.content).hexdigest() == detail["file_sha256"]
    return {key: detail[key] for key in ("task_uid", "package_uid", "project_uid", "survey_batch_uid",
                                         "source_channel", "form_contract_version", "file_sha256")} | {
        "scope": scope, "task_schema_version": CURRENT_TASK_SCHEMA_VERSION, "form_count": len(package.forms),
    }


def verify_task_workflows(client, root, project_uid, csrf, contract):
    headers = {"X-CSRF-Token": csrf}
    batch = client.post(f"/api/v1/projects/{project_uid}/batches", headers=headers, json={
        "batch_name": "冻结验证批次", "batch_code": "FROZEN-TASK",
        "start_date": "2026-09-01", "end_date": "2026-12-31", "status": "active",
    })
    assert batch.status_code == 201, batch.text
    batch_uid = batch.json()["survey_batch_uid"]
    response = client.get("/api/v1/master-data/snapshot")
    assert response.status_code == 200, response.text
    snapshot = response.json()
    scope = next(row for row in snapshot["management_scopes"] if row["status"] == "active")
    office = next(row for row in snapshot["offices"] if row["master_key"] == scope["organization_master_key"])
    canal = next(row for row in snapshot["canals"] if row["master_key"] == scope["canal_master_key"])
    created = client.post("/api/v1/survey-tasks", headers=headers, json={
        "project_uid": project_uid, "survey_batch_uid": batch_uid, "task_name": "冻结验证下发",
        "target_unit_type": "water_office", "target_master_key": office["master_key"],
        "selected_management_scope_uids": [scope["stable_uid"]],
    })
    assert created.status_code == 201, created.text
    issued = created.json()
    assert issued["source_channel"] == "web_center" and issued["status"] == "issued"
    assert (issued["project_uid"], issued["survey_batch_uid"]) == (project_uid, batch_uid)
    assert issued["organization_unit_uid"] == office["stable_uid"]
    issued_scope = {key: scope[key] for key in (
        "range_mode", "start_stake_text", "start_stake_value", "end_stake_text", "end_stake_value",
    )} | {"management_scope_uid": scope["stable_uid"], "canal_uid": canal["stable_uid"],
          "organization_unit_uid": office["stable_uid"]}
    issued_evidence = verify_task_download(client, root, issued, contract, issued_scope, "issued.ydtask")

    source = root / "desktop-center-backup.db"
    history = write_desktop_task_history(source)
    database_bytes = source.read_bytes()
    imported = client.post("/api/v1/survey-tasks/handover-desktop-database", headers=headers,
        files={"file": (source.name, database_bytes, "application/vnd.sqlite3")})
    assert imported.status_code == 200, imported.text
    report = imported.json()
    assert report["database_sha256"] == sha256(database_bytes).hexdigest()
    assert report["imported_task_uids"] == [history["task_uid"]]
    assert report["imported_tasks"] == report["created_projects"] == report["created_batches"] == 1
    assert not report["issues"] and report["conflict_tasks"] == 0
    restored = client.get(f"/api/v1/survey-tasks/{history['task_uid']}")
    assert restored.status_code == 200, restored.text
    detail = restored.json()
    assert detail["source_channel"] == "desktop_handover" and detail["source_filename"] == source.name
    for key in ("task_uid", "package_uid", "project_uid", "department_uid"):
        assert detail[key] == history[key]
    assert detail["survey_batch_uid"] == history["batch_uid"]
    assert detail["organization_unit_uid"] == history["office_uid"]
    historical_scope = {"management_scope_uid": history["scope_uid"], "canal_uid": history["canal_uid"],
        "organization_unit_uid": history["office_uid"], "range_mode": "segment_known",
        "start_stake_text": "0+000", "start_stake_value": 0.0, "end_stake_text": "1+000", "end_stake_value": 1000.0}
    restored_evidence = verify_task_download(client, root, detail, contract, historical_scope, "recovered.ydtask")
    return {"issued": issued_evidence, "desktop_rebuilt": restored_evidence | {"sqlite_sha256": report["database_sha256"]}}


def verify_business_resources(client, config, root, project_uid):
    """Seed only this guarded test DB, then export through the frozen HTTP server."""
    snapshot = client.get("/api/v1/master-data/snapshot")
    assert snapshot.status_code == 200, snapshot.text
    snapshot = snapshot.json()
    assert snapshot["offices"] and snapshot["canals"]
    office = snapshot["offices"][0]["stable_uid"]
    canal = snapshot["canals"][0]["stable_uid"]
    asset_uid = uuid4().hex
    definitions = get_engineering_form_definitions()
    assert len(definitions) == 14
    rows = []
    with psycopg.connect(host=config.db_host, port=config.db_port, dbname=config.db_name,
                        user=config.db_user, password=config.db_password) as connection:
        connection.execute("""INSERT INTO central_engineering_assets
            (engineering_asset_uid,project_uid,asset_name,business_code,revision_no,content_sha256,payload_json,current_submission_uid)
            VALUES (%s,%s,%s,%s,1,%s,%s,%s)""",
            (asset_uid, project_uid, "冻结交付测试工程", "FROZEN-001", "0"*64,
             Jsonb({"start_stake_text": "1+000", "end_stake_text": "1+100"}), "a"*32))
        for definition in definitions:
            uid = uuid4().hex
            record_data = {field.key: "冻结验收值" for field in definition.fields}
            record_data.update(start_stake="1+000", end_stake="1+100")
            connection.execute("""INSERT INTO central_survey_records
                (survey_record_uid,engineering_asset_uid,project_uid,survey_batch_uid,form_code,
                organization_unit_uid,canal_unit_uid,revision_no,content_sha256,payload_json,current_submission_uid)
                VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s)""",
                (uid, asset_uid, project_uid, "b"*32, definition.form_code, office, canal, "0"*64,
                 Jsonb({"record_data": record_data, "overall_grade": "B", "survey_comment": "冻结资源验证"}), "a"*32))
            rows.append((uid, definition))
    exported = root / "exports"
    exported.mkdir()
    for uid, definition in rows:
        response = client.get(f"/api/v1/central-records/{uid}/original-form.xlsx")
        assert response.status_code == 200, (definition.form_code, response.text[:500])
        assert response.content.startswith(b"PK")
        workbook = load_workbook(BytesIO(response.content))
        try:
            export = definition.original_form_export_definition
            sheet = workbook[export.sheet_name]
            assert sheet[export.conclusion_binding.overall_grade_cell].value == "B"
            assert sheet[export.conclusion_binding.survey_comment_cell].value == "冻结资源验证"
        finally:
            workbook.close()
        (exported / (definition.form_code + ".xlsx")).write_bytes(response.content)
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--db-port", type=int, required=True)
    parser.add_argument("--web-port", type=int, default=58137)
    parser.add_argument("--create-database", action="store_true")
    parser.add_argument("--pg-bin", default="")
    parser.add_argument("--lan", action="store_true")
    args = parser.parse_args()
    if not args.database.startswith("yinda_console_") or not args.root.is_absolute():
        raise SystemExit("只允许显式的 yinda_console_* 测试数据库及绝对测试目录。")
    try:
        require_maintenance_admin()
    except MaintenancePermissionError as exc:
        raise SystemExit(str(exc)) from None
    config = DeploymentConfig(install_root=args.root / "program", data_root=args.root / "data",
        db_host="127.0.0.1", db_port=args.db_port, db_name=args.database,
        db_user=args.database + "_app" if args.create_database else os.environ["YINDA_TEST_DB_USER"],
        db_password="Frozen-App-Test-Password-2026!" if args.create_database else os.environ["YINDA_TEST_DB_PASSWORD"],
        listen_host="0.0.0.0" if args.lan else "127.0.0.1", web_port=args.web_port, pg_bin=args.pg_bin,
        allowed_hosts=",".join(["127.0.0.1", "localhost", *(lan_ipv4() if args.lan else [])]))
    package = args.server.resolve().parents[2]
    install_payload(package, config.install_root)
    config.save()
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    server = config.install_root / "service/YindaWebServer/YindaWebServer.exe"
    command = [str(server), "--config", str(config.config_file)]
    password = "Pass1234"  # The documented minimum must initialize and log in.
    def call(action, payload=None):
        return subprocess.run([*command, action], input=json.dumps(payload) if payload else None,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **options)

    console = config.install_root / PRODUCT_EXE
    def console_probes(report_name):
        report = args.root / report_name
        gui = subprocess.run([str(console), "--home", str(config.install_root), "--probe-health", str(report)],
                             timeout=30, **options)
        assert gui.returncode == 0
        health = json.loads(report.read_text(encoding="utf-8"))
        assert health["source"] == "frozen"
        assert [probe["route"] for probe in health["probes"]] == ["/api/v1/health", "/api/v1/health/database"]
        assert not health["ready"], health  # Independent process has no owned WinSW tree.
        return health["probes"]

    checks = []
    manifest = json.loads((package / "build-manifest.json").read_text(encoding="utf-8"))
    assert manifest["gui_entry"] == "launcher.py" and manifest["operations_entry"] == "server_console_core.py"
    contract_path = "shared/forms/engineering_form_contract.json"
    source_contract = (Path(__file__).resolve().parents[1] / contract_path).read_bytes()
    frozen_contract = f"service/YindaWebServer/_internal/{contract_path}"
    contract_sha256 = sha256(source_contract).hexdigest()
    assert manifest["files"][frozen_contract] == contract_sha256
    assert (package / frozen_contract).read_bytes() == source_contract
    contract = json.loads(source_contract.decode("utf-8-sig"))
    checks.append("single_gui_and_operations_entry_in_manifest")
    if args.create_database:
        provision = call("--provision", {"username": os.environ["YINDA_TEST_DB_USER"],
            "password": os.environ["YINDA_TEST_DB_PASSWORD"], "create_dedicated": True})
        assert provision.returncode == 0, provision.stdout + provision.stderr
        checks.append("frozen_controlled_dedicated_database_and_user_creation")
    init = call("--initialize", {"mode": "new", "username": "admin", "password": password})
    assert init.returncode == 0, init.stdout + init.stderr
    checks.append("frozen_initialize_postgresql17_alembic_admin")
    assert call("--check").returncode == 0
    checks.append("frozen_preflight")
    diagnostic = call("--diagnose")
    assert diagnostic.returncode == 0 and json.loads(diagnostic.stdout)["ok"], diagnostic.stdout
    checks.append("frozen_full_environment_diagnostics")
    log = (args.root / "server.log").open("wb")
    process = None
    def start():
        p = subprocess.Popen([*command, "--serve"], stdout=log, stderr=log, stdin=subprocess.DEVNULL, **options)
        try:
            for _ in range(80):
                if p.poll() is not None:
                    raise RuntimeError("冻结服务程序提前退出，请查看测试日志。")
                try:
                    response = httpx.get(config.local_url + "/api/v1/health", trust_env=False, timeout=2)
                    if response.status_code == 200 and response.json().get("installation_id") == config.installation_id:
                        return p
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(0.25)
            raise RuntimeError("冻结服务程序未就绪。")
        except Exception:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=15)
            raise
    try:
        process = start()
        checks.append("frozen_server_http_database_health")
        assert console.is_file()
        gui = subprocess.run([str(console), "--home", str(config.install_root), "--smoke-test"],
                             timeout=30, **options)
        assert gui.returncode == 0
        assert httpx.get(config.local_url + "/api/v1/health", trust_env=False).status_code == 200
        checks.append("console_exit_does_not_stop_independent_web_process")
        probes = console_probes("frozen-console-health.json")
        assert all(probe["ok"] and probe["phase"] == "complete" for probe in probes), probes
        checks.append("frozen_gui_http_and_database_probes_without_scm")
        with httpx.Client(base_url=config.local_url, trust_env=False) as client:
            assert client.get("/").status_code == 200
            assert client.get("/api/v1/health/database").json() == {
                "status": "ok", "installation_id": config.installation_id}
            assert client.get("/docs").status_code == 404
            assert client.get("/api/v1/projects").status_code == 401
            login = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
            assert login.status_code == 200, login.text
            assert "secure" not in login.headers["set-cookie"].lower()
            assert "httponly" in login.headers["set-cookie"].lower()
            csrf = login.json()["csrf_token"]
            assert client.post("/api/v1/projects", json={"name": "Frozen acceptance", "status": "active"}).status_code == 403
            created = client.post("/api/v1/projects", headers={"X-CSRF-Token": csrf},
                                  json={"name": "Frozen acceptance", "status": "active"})
            assert created.status_code == 201, created.text
            project_uid = created.json()["project_uid"]
            checks.append("vue_spa_production_auth_cookie_csrf_project_creation")
            task_evidence = verify_task_workflows(client, args.root, project_uid, csrf, contract)
            checks.extend(("frozen_task_issuance_and_shared_download_verification",
                           "frozen_desktop_sqlite_task_rebuild_and_shared_download_verification"))
            assert verify_business_resources(client, config, args.root, project_uid) == 14
            checks.append("frozen_shared_master_data_and_fourteen_real_excel_http_exports")
        if args.lan:
            for address in lan_ipv4():
                assert httpx.get(f"http://{address}:{config.web_port}/api/v1/health", trust_env=False).status_code == 200
            checks.append("lan_listen_and_server_own_ipv4_http_only_not_peer_acceptance")
        duplicate = call("--serve")
        assert duplicate.returncode != 0
        assert httpx.get(config.local_url + "/api/v1/health", trust_env=False).status_code == 200
        checks.append("duplicate_instance_rejected_original_survives")
        verify_running_backup_rejected(config, process, call)
        checks.append("backup_refused_while_web_can_write")
        sentinel = config.storage_dir / "runtime-retention.bin"
        sentinel.write_bytes(b"must-survive-restart")
        assert call("--stop").returncode == 0
        assert process.wait(timeout=40) == 0
        try:
            httpx.get(config.local_url + "/api/v1/health", trust_env=False, timeout=2)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            pass
        else:
            raise AssertionError("Web listener remained reachable after stopping the independent process.")
        checks.append("windows_named_event_graceful_stop")
        probes = console_probes("frozen-console-stopped.json")
        assert all(not probe["ok"] and probe["phase"] == "connect" and probe["http_status"] is None
                   and probe["origin"] for probe in probes), probes
        checks.append("frozen_gui_connection_failure_preserves_diagnostic_phase")
        backup = call("--backup")
        assert backup.returncode == 0, backup.stdout + backup.stderr
        backup_path = Path(backup.stdout.strip().removeprefix("备份完成："))
        assert (backup_path / "database.dump").read_bytes().startswith(b"PGDMP")
        assert (backup_path / "storage/runtime-retention.bin").read_bytes() == b"must-survive-restart"
        assert json.loads((backup_path / "manifest.json").read_text(encoding="utf-8"))["complete"]
        checks.append("frozen_database_and_storage_backup_with_completion_marker")
        process = start()
        with httpx.Client(base_url=config.local_url, trust_env=False) as client:
            login = client.post("/api/v1/auth/login", json={"username": "admin", "password": password})
            assert login.status_code == 200
            projects = client.get("/api/v1/projects").json()
            assert any(row["project_uid"] == project_uid for row in projects)
        assert sentinel.read_bytes() == b"must-survive-restart"
        checks.append("project_admin_storage_survive_binary_restart")
        blocked = call("--initialize", {"mode": "new", "username": "other", "password": password})
        assert blocked.returncode != 0
        checks.append("frozen_reinitialize_refused")
    finally:
        if process and process.poll() is None:
            call("--stop")
            process.wait(timeout=40)
        log.close()
    original_config = config.config_file.read_text(encoding="utf-8")
    try:
        for key, error in (("DATA_LAYOUT", "DATA_LAYOUT=flat"), ("DATA_ROOT", "数据根"),
                           ("INSTALLATION_ID", "安装实例标识")):
            incomplete = "\n".join(line for line in original_config.splitlines() if not line.startswith(f"{key}="))
            config.config_file.write_text(incomplete, encoding="utf-8")
            refused = call("--serve")
            assert refused.returncode != 0 and error in refused.stdout, refused.stdout
            assert config.config_file.read_text(encoding="utf-8") == incomplete
            assert sentinel.read_bytes() == b"must-survive-restart"
    finally:
        config.config_file.write_text(original_config, encoding="utf-8")
    checks.append("frozen_rejects_missing_formal_config_and_preserves_data")
    (args.root / "acceptance.json").write_text(json.dumps({"passed": checks, "form_contract_sha256": contract_sha256,
        "task_workflows": task_evidence,
        "not_verified": ["SCM_install_start_stop_LocalService", "SCM_backup_stop_resume", "Windows_logoff", "Windows_reboot_automatic_start", "other_LAN_computer_access"]}, indent=2), encoding="utf-8")
    print(json.dumps({"passed": checks}, indent=2))


if __name__ == "__main__":
    main()
