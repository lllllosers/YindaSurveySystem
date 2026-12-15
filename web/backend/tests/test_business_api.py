from collections import defaultdict
from hashlib import sha256
from pathlib import Path
import shutil
from io import BytesIO
from zipfile import ZipFile
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.db.session import SessionLocal
from app.main import app
from app.models.business import BusinessGrant
from app.models.delivery import FormalVersion
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project, SurveyBatch
from app.services.online_entry_service import ONLINE_MEDIA_ROOT
from app.services.master_data_service import get_snapshot
from shared.protocol.task_package_reader import load_survey_task_package
from tests.auth_helpers import cleanup_test_user, create_test_user, login_client
from tests.test_result_workflow_api import cleanup_workflow, make_formal_result_package
from tests.test_survey_tasks_api import cleanup_task


API = "/api/v1"


def test_project_grants_subdivision_and_explicit_close(tmp_path: Path):
    actors = {label: create_test_user("admin" if label == "admin" else "participant") for label in (
        "admin", "center", "team", "department", "office", "surveyor", "outside",
    )}
    clients = {label: TestClient(app) for label in actors}
    headers = {label: {"X-CSRF-Token": login_client(clients[label], row.username)} for label, row in actors.items()}
    project_uid = None
    task_uids = []
    submissions = []
    online_uids = []

    def post(label, path, payload=None, expected=200):
        response = clients[label].post(API + path, headers=headers[label], json=payload)
        assert response.status_code == expected, response.text
        return response.json()

    def grant(label, target, role, unit=None, expected=200):
        return post(label, "/business/grants", {
            "username": actors[target].username, "role": role, "unit_uid": unit,
            "project_uid": project_uid if role != "center" else None,
        }, expected)

    def version(entry):
        return {key: entry[key] for key in ("entry_uid", "revision_no", "review_stage")}

    try:
        post("admin", "/business/grants", {"username": actors["center"].username, "role": "center"})
        project = post("center", "/projects", {"name": f"B05-A 测试 {uuid4().hex}", "create_default_batch": True}, 201)
        project_uid = project["project_uid"]
        assert project["managed"]
        batch_uid = clients["center"].get(API + f"/projects/{project_uid}/batches").json()[0]["survey_batch_uid"]
        team = clients["center"].put(API + f"/business/projects/{project_uid}/team",
                                    headers=headers["center"], json={"name": "测试专班"})
        assert team.status_code == 200, team.text

        snapshot = get_snapshot()
        by_office = defaultdict(list)
        for item in snapshot.management_scopes:
            by_office[item.organization_master_key].append(item)
        office = next(item for item in snapshot.offices if len(by_office[item.master_key]) > 1)
        department = next(item for item in snapshot.departments if item.master_key == office.parent_master_key)
        outside = next(item for item in snapshot.offices if item.parent_master_key != department.master_key)
        scope, excluded = by_office[office.master_key][:2]

        grant("center", "team", "team_member", department.stable_uid)
        grant("center", "team", "reader")
        grant("center", "department", "department_head", department.stable_uid)
        grant("department", "office", "office_head", office.stable_uid)
        grant("office", "surveyor", "surveyor", office.stable_uid)
        grant("center", "outside", "office_head", outside.stable_uid)
        grant("department", "outside", "office_head", outside.stable_uid, 403)
        assert clients["admin"].get(API + f"/projects/{project_uid}").status_code == 200

        payload = {
            "project_uid": project_uid, "survey_batch_uid": batch_uid, "task_name": "处级模拟调查",
            "target_unit_type": "department", "target_master_key": department.master_key,
            "selected_management_scope_uids": [scope.stable_uid], "form_codes": ["form_2_1"], "draft": True,
        }
        root = post("team", "/survey-tasks", payload, 201)
        root_uid = root["task_uid"]
        task_uids.append(root_uid)
        assert root["status"] == "draft"
        assert clients["department"].get(API + f"/survey-tasks/{root_uid}").status_code == 404
        assert post("team", f"/survey-tasks/{root_uid}/issue")["status"] == "issued"
        assert clients["office"].get(API + f"/survey-tasks/{root_uid}").status_code == 404
        assert clients["department"].get(API + f"/survey-tasks/{root_uid}").json()["can_split"]
        child = {**payload, "parent_task_uid": root_uid, "target_unit_type": "water_office",
                 "target_master_key": office.master_key, "draft": False}
        post("department", "/survey-tasks", {**child, "selected_management_scope_uids": [excluded.stable_uid]}, 400)
        post("department", "/survey-tasks", {**child, "form_codes": ["form_2_2"]}, 400)
        post("outside", "/survey-tasks", child, 403)
        result = post("department", "/survey-tasks", {**child, "assignee_username": actors["surveyor"].username}, 201)
        child_uid = result["task_uid"]
        task_uids.append(child_uid)
        assert any(child_uid in row["path"] for row in clients["surveyor"].get(API + "/collaboration/todos").json()["items"])
        inbox = clients["surveyor"].get(API + "/collaboration/notices").json()
        issued = next(row for row in inbox["items"] if child_uid in row["path"])
        assert post("outside", f"/collaboration/notices/read?notice_id={issued['id']}")["changed"] == 0
        assert post("surveyor", f"/collaboration/notices/read?notice_id={issued['id']}")["changed"] == 1
        assert any(child_uid in row["path"] for row in clients["surveyor"].get(API + "/collaboration/todos").json()["items"])
        assert result["root_task_uid"] == result["parent_task_uid"] == root_uid
        assert result["task_depth"] == 1
        assert result["form_codes"] == ["form_2_1"]
        frozen_scope = result["frozen_scopes"][0]
        assert clients["outside"].get(API + f"/survey-tasks/{child_uid}").status_code == 404
        result = clients["surveyor"].get(API + f"/survey-tasks/{child_uid}/download")
        assert result.status_code == 200, result.text
        package = tmp_path / "child.ydtask"
        package.write_bytes(result.content)
        contents = load_survey_task_package(package)
        assert contents.task["lineage"]["parent_task_uid"] == root_uid
        assert clients["outside"].get(API + "/survey-tasks").json()["total"] == 0

        assert post("surveyor", f"/survey-tasks/{child_uid}/start")["status"] == "in_progress"
        for index in (1, 2):
            data, asset_uid, record_uid = make_formal_result_package(
                project_uid=project_uid, batch_uid=batch_uid, task_uid=child_uid,
                scope=frozen_scope, asset_suffix=f"-{index}",
            )
            files = {"file": ("batch.ydresult", data, "application/octet-stream")}
            if index == 1:
                denied = clients["outside"].post(API + "/result-submissions/upload", headers=headers["outside"], files=files)
                assert denied.status_code == 404, denied.text
            uploaded = clients["surveyor"].post(API + "/result-submissions/upload", headers=headers["surveyor"], files=files)
            assert uploaded.status_code == 201, uploaded.text
            uid = uploaded.json()["submission_uid"]
            submissions.append((uid, record_uid, asset_uid))
            assert post("center", f"/result-submissions/{uid}/preflight")["status"] == "preflight_passed"
            post("center", f"/result-submissions/{uid}/review", {"decision": "accepted"})
            assert post("center", f"/result-submissions/{uid}/import")["status"] == "imported"
            assert clients["admin"].get(API + f"/central-records/{record_uid}").status_code == 200
            assert clients["surveyor"].get(API + f"/survey-tasks/{child_uid}").json()["status"] == "in_progress"
        assets = clients["department"].get(API + f"/survey-tasks/{child_uid}/engineering-assets")
        assert assets.status_code == 200, assets.text
        assert {item["engineering_asset_uid"] for item in assets.json()} == {item[2] for item in submissions}
        assert clients["outside"].get(API + f"/survey-tasks/{child_uid}/engineering-assets").status_code == 404

        definition = clients["surveyor"].get(API + "/online-entries/form-definitions").json()[0]
        form_data = {
            field["key"]: "2026-12" if field["input_type"] == "month" else
            1 if field["input_type"] in {"decimal", "signed_decimal", "integer"} else
            field["choices"][0] if field["choices"] else "模拟"
            for field in definition["fields"] if field["required"]
        }
        content = {
            "task_uid": child_uid, "management_scope_uid": scope.stable_uid, "form_code": definition["form_code"],
            "form_data": form_data, "evaluations": [
                {**item, "grade": definition["grade_options"][0]} for item in definition["evaluation_items"]
            ],
            "conclusion": {"survey_date": "2026-12-12", "overall_grade": definition["grade_options"][0],
                           "surveyor_signatures": "现场调查人员", "survey_comment": "验证分级审核"},
        }

        def draft(name, **extra):
            row = post("surveyor", "/online-entries", {
                **content, "form_data": {**form_data, definition["asset_name_field"]: name}, **extra,
            }, 201)
            online_uids.append(row["entry_uid"])
            return row

        first = draft("B05-B 首次调查新工程")
        second = draft("B05-B 同任务第二个新工程")
        uid = first["entry_uid"]
        media_params = {"filename": "现场.jpg", "upload_uid": uuid4().hex, "revision_no": first["revision_no"]}
        blob = b"synthetic-photo"
        upload = clients["surveyor"].put(API + f"/online-entries/{uid}/media", params=media_params,
                                          headers=headers["surveyor"], content=blob)
        assert upload.status_code == 201, upload.text
        media = upload.json()
        assert media["file_sha256"] == sha256(blob).hexdigest()
        assert clients["surveyor"].put(API + f"/online-entries/{uid}/media", params=media_params,
                                       headers=headers["surveyor"], content=blob).json()["media_uid"] == media["media_uid"]
        saved = clients["surveyor"].put(API + f"/online-entries/{uid}", headers=headers["surveyor"],
                                         json={**content, "revision_no": first["revision_no"]})
        assert saved.status_code == 409, saved.text
        post("surveyor", f"/survey-tasks/{child_uid}/request_close", expected=409)
        posted = post("surveyor", "/online-entries/batch-submit", {"entries": [
            {**version(first), "revision_no": media["entry_revision"]}, version(second),
        ]})
        assert all(item["ok"] for item in posted), posted
        first = clients["department"].get(API + f"/online-entries/{uid}").json()
        second = clients["department"].get(API + f"/online-entries/{second['entry_uid']}").json()
        assert first["review_stage"] == second["review_stage"] == "department"
        assert any(uid in row["path"] for row in clients["department"].get(API + "/collaboration/todos").json()["items"])
        assert not any(uid in row["path"] for row in clients["outside"].get(API + "/collaboration/notices").json()["items"])
        assert first["submitted_by_username"] == actors["surveyor"].username
        post("admin", f"/online-entries/{uid}/review", {**version(first), "decision": "accept"}, 403)
        assert clients["outside"].get(API + f"/online-entries/{uid}").status_code == 404
        approved = post("department", "/online-entries/batch-review", {
            "entries": [version(first), version(second)], "decision": "accept",
        })
        assert all(item["ok"] and item["review_stage"] == "team" for item in approved), approved
        first = clients["team"].get(API + f"/online-entries/{uid}").json()
        second = clients["team"].get(API + f"/online-entries/{second['entry_uid']}").json()
        refused = post("team", f"/online-entries/{uid}/review", {
            **version(first), "decision": "reject", "notes": "请补充现场情况",
        })
        assert refused["status"] == "rejected"
        assert any(uid in row["path"] and "退回" in row["title"]
                   for row in clients["surveyor"].get(API + "/collaboration/notices").json()["items"])
        assert not any(uid in row["path"] for row in clients["team"].get(API + "/collaboration/todos").json()["items"])
        post("team", f"/online-entries/{second['entry_uid']}/review", {**version(second), "decision": "accept"})

        repaired = clients["surveyor"].put(API + f"/online-entries/{uid}", headers=headers["surveyor"], json={
            **content, "form_data": refused["form_data"], "revision_no": refused["revision_no"],
            "conclusion": {**content["conclusion"], "survey_comment": "已补充现场情况"},
        })
        assert repaired.status_code == 200, repaired.text
        revised = post("surveyor", f"/online-entries/{uid}/submit?revision_no={repaired.json()['revision_no']}")
        assert revised["review_stage"] == "department"
        assert len(revised["review_history"]) == 2
        pass_to_team = post("department", f"/online-entries/{uid}/review", {**version(revised), "decision": "accept"})
        assert pass_to_team["review_stage"] == "team"
        completed = post("team", f"/online-entries/{uid}/review", {**version(pass_to_team), "decision": "accept"})
        assert completed["status"] == "imported"
        post("team", f"/online-entries/{uid}/review", {**version(pass_to_team), "decision": "accept"}, 409)
        ledger = clients["admin"].get(API + "/central-records/engineering-assets", params={"search": first["asset_name"]}).json()
        assert ledger["total"] == 1
        asset_uid = ledger["items"][0]["engineering_asset_uid"]
        records = clients["admin"].get(API + "/central-records", params={"engineering_asset_uid": asset_uid}).json()
        assert records["total"] == 1
        formal_uid = records["items"][0]["survey_record_uid"]
        formal_media = clients["admin"].get(API + f"/central-records/{formal_uid}/media/{media['media_uid']}")
        assert formal_media.content == blob
        assert clients["surveyor"].get(API + f"/survey-tasks/{child_uid}").json()["status"] == "in_progress"

        next_batch = post("center", f"/projects/{project_uid}/batches", {
            "batch_name": "复查批次", "batch_code": "NEXT", "status": "active",
        }, 201)["survey_batch_uid"]
        configured = clients["center"].patch(API + f"/projects/{project_uid}", headers=headers["center"],
                                              json={"office_review_required": True})
        assert configured.status_code == 200
        next_root_payload = {**payload, "survey_batch_uid": next_batch, "engineering_asset_uids": [asset_uid], "draft": False}
        choices = post("team", "/survey-tasks/engineering-candidates", next_root_payload)
        assert asset_uid in {item["engineering_asset_uid"] for item in choices}
        next_root = post("team", "/survey-tasks", next_root_payload, 201)
        task_uids.append(next_root["task_uid"])
        next_child = post("department", "/survey-tasks", {
            **child, "survey_batch_uid": next_batch, "parent_task_uid": next_root["task_uid"],
        }, 201)
        task_uids.append(next_child["task_uid"])
        assert next_child["engineering_asset_uids"] == [asset_uid]
        reused = draft("复查工程", task_uid=next_child["task_uid"], engineering_asset_uid=asset_uid)
        follow_up = reused["entry_uid"]
        submitted = post("surveyor", f"/online-entries/{follow_up}/submit?revision_no={reused['revision_no']}")
        assert submitted["review_stage"] == "office"
        submitted = post("office", f"/online-entries/{follow_up}/review", {**version(submitted), "decision": "accept"})
        submitted = post("department", f"/online-entries/{follow_up}/review", {**version(submitted), "decision": "accept"})
        assert post("team", f"/online-entries/{follow_up}/review", {**version(submitted), "decision": "accept"})["status"] == "imported"
        records = clients["admin"].get(API + "/central-records", params={"engineering_asset_uid": asset_uid}).json()
        assert records["total"] == 2
        assert clients["admin"].get(API + f"/central-records/{formal_uid}/media/{media['media_uid']}").content == blob
        assert clients["team"].get(API + f"/central-records/{formal_uid}").status_code == 200
        assert clients["outside"].get(API + f"/central-records/{formal_uid}").status_code == 403
        post("team", f"/delivery/records/{formal_uid}/revise", {"reason": "只读角色不能发起修订"}, 403)
        grant("center", "team", "team_lead")
        lead_ledger = clients["team"].get(API + "/central-records/engineering-assets", params={"search": first["asset_name"]})
        assert lead_ledger.status_code == 200, lead_ledger.text
        assert lead_ledger.json()["items"][0]["record_count"] == 2

        coverage = clients["surveyor"].put(API + f"/delivery/tasks/{child_uid}/coverage/{scope.stable_uid}",
            headers=headers["surveyor"], json={"outcome": "surveyed"})
        assert coverage.status_code == 200, coverage.text
        assert post("surveyor", f"/survey-tasks/{child_uid}/request_close")["status"] == "pending_close"
        post("surveyor", f"/survey-tasks/{child_uid}/close", expected=409)
        post("department", f"/survey-tasks/{root_uid}/request_close", expected=409)
        assert post("department", f"/survey-tasks/{child_uid}/close")["status"] == "closed"
        assert post("department", f"/survey-tasks/{root_uid}/request_close")["status"] == "pending_close"
        assert post("team", f"/survey-tasks/{root_uid}/close")["status"] == "closed"
        next_coverage = clients["surveyor"].put(
            API + f"/delivery/tasks/{next_child['task_uid']}/coverage/{scope.stable_uid}",
            headers=headers["surveyor"], json={"outcome": "surveyed"},
        )
        assert next_coverage.status_code == 200, next_coverage.text
        post("surveyor", f"/survey-tasks/{next_child['task_uid']}/request_close")
        post("department", f"/survey-tasks/{next_child['task_uid']}/close")
        post("department", f"/survey-tasks/{next_root['task_uid']}/request_close")
        post("team", f"/survey-tasks/{next_root['task_uid']}/close")
        requirement = clients["center"].put(API + f"/delivery/projects/{project_uid}/requirements", headers=headers["center"],
            json={"report_required": True})
        assert requirement.status_code == 200, requirement.text
        post("center", f"/delivery/projects/{project_uid}/close", {"reason": "仍缺报告"}, 409)
        report = clients["center"].post(API + f"/delivery/projects/{project_uid}/reports", headers=headers["center"],
            files={"file": ("survey.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")})
        assert report.status_code == 200, report.text
        archive = post("center", f"/delivery/projects/{project_uid}/close", {"reason": "模拟结项确认"})
        post("center", f"/projects/{project_uid}/batches", {
            "batch_name": "结项后禁止新增批次", "batch_code": "ARCHIVED-WRITE",
        }, 409)
        frozen = next(item["sha256"] for item in archive["records"] if item["uid"] == formal_uid)
        original_version = clients["team"].get(API + f"/delivery/records/{formal_uid}/versions").json()["effective"]
        revised = post("surveyor", f"/delivery/records/{formal_uid}/revise", {"reason": "补正调查结论"})
        revision_uid = revised["entry_uid"]
        online_uids.append(revision_uid)
        payload = clients["surveyor"].get(API + f"/online-entries/{revision_uid}").json()
        updated = clients["surveyor"].put(API + f"/online-entries/{revision_uid}", headers=headers["surveyor"], json={
            "form_data": payload["form_data"], "evaluations": payload["evaluations"],
            "revision_no": payload["revision_no"], "conclusion": {**payload["conclusion"], "survey_comment": "修订后调查结论"},
        })
        assert updated.status_code == 200, updated.text
        pending = post("surveyor", f"/online-entries/{revision_uid}/submit?revision_no={updated.json()['revision_no']}")
        assert clients["team"].get(API + f"/delivery/records/{formal_uid}/versions").json()["effective"] == original_version
        for actor in ("office", "department", "team"):
            pending = post(actor, f"/online-entries/{revision_uid}/review", {**version(pending), "decision": "accept"})
        assert pending["status"] == "imported"
        versions = clients["team"].get(API + f"/delivery/records/{formal_uid}/versions").json()
        assert versions["effective"]["revision_no"] > original_version["revision_no"]
        assert versions["history"][0] == original_version
        assert clients["admin"].get(API + f"/central-records/{formal_uid}/media/{media['media_uid']}").content == blob
        package = clients["team"].get(API + "/delivery/export.zip", params={"project_uid": project_uid, "archived": "true"})
        assert package.status_code == 200, package.text
        with ZipFile(BytesIO(package.content)) as bundle:
            import json
            assert json.loads(bundle.read(f"records/{formal_uid}.json")) == original_version
            assert frozen in bundle.read("archive.json").decode()
            reports = [name for name in bundle.namelist() if name.startswith("reports/")]
            assert len(reports) == 1 and bundle.read(reports[0]) == b"%PDF-1.4\n%%EOF"
        stats = clients["team"].get(API + "/delivery/statistics", params={"project_uid": project_uid}).json()
        assert stats["formal_count"] == len(archive["records"])
        assert stats["engineering_count"] < stats["formal_count"]
        post("admin", f"/delivery/records/{formal_uid}/void", {"reason": "测试授权作废"})
        filtered = clients["team"].get(API + "/delivery/statistics", params={"project_uid": project_uid}).json()
        assert filtered["formal_count"] == stats["formal_count"] - 1
        with SessionLocal() as db:
            from app.models.central_record import CentralSurveyRecord
            db.execute(delete(CentralSurveyRecord).where(CentralSurveyRecord.survey_record_uid == formal_uid))
            db.execute(delete(FormalVersion).where(FormalVersion.record_uid.in_([item["uid"] for item in archive["records"]])))
            db.commit()
    finally:
        for online_uid in reversed(online_uids):
            cleanup_workflow(online_uid, None, None, None)
            shutil.rmtree(ONLINE_MEDIA_ROOT / online_uid, ignore_errors=True)
        with SessionLocal() as db:
            db.execute(delete(OnlineSurveyEntry).where(OnlineSurveyEntry.entry_uid.in_(online_uids)))
            db.commit()
        for uid, record_uid, asset_uid in submissions:
            cleanup_workflow(uid, None, record_uid, asset_uid)
        for uid in reversed(task_uids):
            cleanup_task(uid)
        with SessionLocal() as db:
            db.execute(delete(BusinessGrant).where(BusinessGrant.user_uid.in_([user.user_uid for user in actors.values()])))
            if project_uid:
                project_id = db.scalar(select(Project.id).where(Project.project_uid == project_uid))
                db.execute(delete(SurveyBatch).where(SurveyBatch.project_id == project_id))
                db.execute(delete(Project).where(Project.id == project_id))
            db.commit()
        for actor in actors.values():
            cleanup_test_user(actor.user_uid)
