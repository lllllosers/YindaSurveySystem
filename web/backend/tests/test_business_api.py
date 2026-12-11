from collections import defaultdict
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.db.session import SessionLocal
from app.main import app
from app.models.business import BusinessGrant
from app.models.project import Project, SurveyBatch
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

    def post(label, path, payload=None, expected=200):
        response = clients[label].post(API + path, headers=headers[label], json=payload)
        assert response.status_code == expected, response.text
        return response.json()

    def grant(label, target, role, unit=None, expected=200):
        return post(label, "/business/grants", {
            "username": actors[target].username, "role": role, "unit_uid": unit,
            "project_uid": project_uid if role != "center" else None,
        }, expected)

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
        assert clients["admin"].get(API + f"/projects/{project_uid}").status_code == 404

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
            assert clients["admin"].get(API + f"/central-records/{record_uid}").status_code == 404
            assert clients["surveyor"].get(API + f"/survey-tasks/{child_uid}").json()["status"] == "in_progress"
        assets = clients["department"].get(API + f"/survey-tasks/{child_uid}/engineering-assets")
        assert assets.status_code == 200, assets.text
        assert {item["engineering_asset_uid"] for item in assets.json()} == {item[2] for item in submissions}
        assert clients["outside"].get(API + f"/survey-tasks/{child_uid}/engineering-assets").status_code == 404
        assert post("surveyor", f"/survey-tasks/{child_uid}/request_close")["status"] == "pending_close"
        post("surveyor", f"/survey-tasks/{child_uid}/close", expected=409)
        post("department", f"/survey-tasks/{root_uid}/request_close", expected=409)
        assert post("department", f"/survey-tasks/{child_uid}/close")["status"] == "closed"
        assert post("department", f"/survey-tasks/{root_uid}/request_close")["status"] == "pending_close"
        assert post("team", f"/survey-tasks/{root_uid}/close")["status"] == "closed"
    finally:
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
