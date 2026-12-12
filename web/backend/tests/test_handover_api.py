from hashlib import sha256
import shutil
import sqlite3

from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.db.session import SessionLocal
from app.main import app
from app.models.delivery import HandoverRecord, HandoverRun
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project, SurveyBatch
from app.services import handover
from tests.auth_helpers import cleanup_test_user, create_test_user, login_client
from tests.b05c_sources import build_sources
from tests.test_result_workflow_api import cleanup_workflow
from tests.test_survey_tasks_api import cleanup_task


def test_backup_handover_is_read_only_idempotent_and_blocks_missing_media(tmp_path, monkeypatch):
    monkeypatch.setattr(handover, "ROOT", tmp_path / "intake")
    source, files, ids, blob = build_sources(tmp_path / "source")
    original = sha256(source.read_bytes()).hexdigest()
    admin = create_test_user("admin")
    manager = create_test_user("manager")
    reviewer = create_test_user("reviewer")
    client = TestClient(app)
    manager_client = TestClient(app)
    reviewer_client = TestClient(app)
    headers = {"X-CSRF-Token": login_client(client, admin.username)}
    manager_headers = {"X-CSRF-Token": login_client(manager_client, manager.username)}
    reviewer_headers = {"X-CSRF-Token": login_client(reviewer_client, reviewer.username)}
    runs = []

    def preview(with_media, path=source):
        payload = {"database": (path.name, path.read_bytes())}
        if with_media:
            payload["attachments"] = (files.name, files.read_bytes())
        result = client.post("/api/v1/handover/preflight", files=payload,
                             data={"unit_uid": ids["office_uid"]}, headers=headers)
        assert result.status_code == 200, result.text
        run = result.json()
        runs.append(run["uid"])
        return run

    def confirm(run):
        path = f"/api/v1/handover/{run['uid']}"
        response = client.post(path + "/confirm", headers=headers)
        assert response.status_code == 200, response.text
        details = client.get(path).json()
        return details, {row["uid"]: row for row in details["items"]}

    def resolve(run, record, action, **extra):
        return client.post(f"/api/v1/handover/{run['uid']}/resolve", headers=headers,
            json={"record_ids": [record["id"]], "action": action, "notes": "负责人核对合成来源", **extra}).json()[0]

    try:
        first = preview(False)
        assert first["summary"]["missing"] == 1
        first, records = confirm(first)
        assert not resolve(first, records[ids["formal_uid"]], "formal")["ok"]
        assert resolve(first, records[ids["draft_uid"]], "draft", assignee=manager.username)["ok"]
        continued = manager_client.get(f"/api/v1/online-entries/{ids['draft_uid']}")
        assert continued.status_code == 200, continued.text
        assert continued.json()["task_uid"] == ids["task_uid"]
        second, repaired = confirm(preview(True))
        assert second["summary"]["duplicate"] == 1
        assert resolve(second, repaired[ids["formal_uid"]], "formal")["ok"]
        formal = client.get(f"/api/v1/central-records/{ids['formal_uid']}").json()
        assert formal["engineering_asset_uid"] == ids["formal_asset"]
        assert formal["inspections"][0]["grade"] == "A"
        assert client.get(f"/api/v1/central-records/{ids['formal_uid']}/media/{ids['media_uid']}").content == blob
        third, _ = confirm(preview(True))
        assert third["summary"]["duplicate"] == 2
        changed = tmp_path / "conflict.db"
        shutil.copyfile(source, changed)
        with sqlite3.connect(changed) as copy:
            copy.execute("UPDATE survey_records SET survey_comment = ? WHERE survey_record_uid = ?",
                         ("同 UID 不明来源改写", ids["formal_uid"]))
        fourth, conflicting = confirm(preview(True, changed))
        assert fourth["summary"]["conflict"] == 1
        assert not resolve(fourth, conflicting[ids["formal_uid"]], "formal")["ok"]
        assert client.get(f"/api/v1/central-records/{ids['formal_uid']}").json()["record_payload"]["survey_comment"] == "原现场调查结论"
        draft_path = f"/api/v1/online-entries/{ids['draft_uid']}"
        draft = continued.json()
        saved = manager_client.put(draft_path, headers=manager_headers, json={
            "revision_no": draft["revision_no"], "form_data": draft["form_data"], "evaluations": draft["evaluations"],
            "conclusion": {**draft["conclusion"], "survey_comment": "在 Web 延续原调查"},
        })
        assert saved.status_code == 200, saved.text
        submitted = manager_client.post(draft_path + "/submit", headers=manager_headers,
                                       params={"revision_no": saved.json()["revision_no"]})
        assert submitted.status_code == 200, submitted.text
        final = reviewer_client.post(draft_path + "/review", headers=reviewer_headers, json={"decision": "accept"})
        assert final.status_code == 200, final.text
        effective = client.get(f"/api/v1/central-records/{ids['draft_uid']}").json()
        assert effective["engineering_asset_uid"] == ids["draft_asset"]
        assert effective["record_payload"]["survey_comment"] == "在 Web 延续原调查"
        assert sha256(source.read_bytes()).hexdigest() == original
    finally:
        cleanup_workflow(ids["draft_uid"], None, None, None)
        for run_uid in runs:
            cleanup_workflow(run_uid, None, None, None)
        cleanup_workflow(None, None, None, ids["draft_asset"])
        cleanup_task(ids["task_uid"])
        with SessionLocal() as db:
            db.execute(delete(OnlineSurveyEntry).where(OnlineSurveyEntry.entry_uid == ids["draft_uid"]))
            db.execute(delete(HandoverRecord).where(HandoverRecord.run_uid.in_(runs)))
            db.execute(delete(HandoverRun).where(HandoverRun.uid.in_(runs)))
            project_id = db.scalar(Project.__table__.select().with_only_columns(Project.id).where(Project.project_uid == ids["project_uid"]))
            if project_id:
                db.execute(delete(SurveyBatch).where(SurveyBatch.project_id == project_id))
                db.execute(delete(Project).where(Project.id == project_id))
            db.commit()
        cleanup_test_user(admin.user_uid)
        cleanup_test_user(manager.user_uid)
        cleanup_test_user(reviewer.user_uid)
