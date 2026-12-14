from __future__ import annotations

from hashlib import sha256
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import shutil
from threading import Event
import zipfile
from uuid import uuid4

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import delete, event, select

from app.db.session import SessionLocal
from app.db.session import engine
from app.main import app
from app.models.central_record import (
    CentralEngineeringAsset,
    CentralInspectionResult,
    CentralSurveyMedia,
    CentralSurveyRecord,
)
from app.models.result_submission import ResultSubmission
from app.models.online_entry import OnlineSurveyEntry
from app.models.survey_task import SurveyTask
from app.models.delivery import FormalVersion
from app.services.master_data_service import get_snapshot
from app.services.result_submission_service import BACKEND_ROOT as RESULT_BACKEND_ROOT
from app.services.survey_task_service import BACKEND_ROOT as TASK_BACKEND_ROOT
from tests.auth_helpers import cleanup_test_user, create_test_user, login_client


def encode_json(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def create_project_batch_and_task(
    client: TestClient,
    csrf: str,
    token: str,
    *,
    department: bool = False,
) -> tuple[str, str, dict, object]:
    project = client.post(
        "/api/v1/projects",
        headers={"X-CSRF-Token": csrf},
        json={"name": f"成果闭环测试-{token}", "short_name": "闭环测试", "status": "active"},
    )
    assert project.status_code == 201, project.text
    project_uid = project.json()["project_uid"]
    batch = client.post(
        f"/api/v1/projects/{project_uid}/batches",
        headers={"X-CSRF-Token": csrf},
        json={
            "batch_name": f"成果闭环批次-{token}",
            "batch_code": f"FLOW-{token}",
            "start_date": "2026-09-01",
            "end_date": "2026-12-31",
            "status": "active",
        },
    )
    assert batch.status_code == 201, batch.text
    batch_uid = batch.json()["survey_batch_uid"]
    scope = get_snapshot().management_scopes[0]
    office = next(
        item for item in get_snapshot().offices
        if item.master_key == scope.organization_master_key
    )
    task = client.post(
        "/api/v1/survey-tasks",
        headers={"X-CSRF-Token": csrf},
        json={
            "project_uid": project_uid,
            "survey_batch_uid": batch_uid,
            "task_name": "成果闭环正式协议测试",
            "target_unit_type": "department" if department else "water_office",
            "target_master_key": office.parent_master_key if department else office.master_key,
            "selected_management_scope_uids": [scope.stable_uid],
        },
    )
    assert task.status_code == 201, task.text
    task_data = task.json()
    return project_uid, batch_uid, task_data, task_data["frozen_scopes"][0]


def make_formal_result_package(
    *,
    project_uid: str,
    batch_uid: str,
    task_uid: str,
    scope,
    record_count: int = 1,
    media_count: int = 0,
    media_uid_length: int = 36,
    source_task_uids: tuple[str, ...] | None = None,
    asset_suffix: str = "",
) -> tuple[bytes, str, str]:
    source_task_uids = source_task_uids or (task_uid,)
    single_source_task_uid = source_task_uids[0] if len(source_task_uids) == 1 else None
    package_uid = uuid4().hex
    result_uid = uuid4().hex
    asset_uid = uuid4().hex
    record_uid = uuid4().hex
    created_at = "2026-09-25T12:00:00+08:00"
    asset = {
        "engineering_asset_uid": asset_uid,
        "project_uid": project_uid,
        "asset_name": f"自动化测试防渗渠段{asset_suffix}",
        "asset_type": "lined_channel_section",
        "organization_unit_uid": scope["organization_unit_uid"],
        "canal_unit_uid": scope["canal_uid"],
        "business_code": f"TEST-001{asset_suffix}",
        "code_scheme_version": "V1",
        "single_stake_text": None,
        "single_stake_value": None,
        "start_stake_text": "0+000",
        "start_stake_value": 0,
        "end_stake_text": "0+100",
        "end_stake_value": 100,
        "first_survey_batch_uid": batch_uid,
        "status": "active",
        "notes": "自动化测试数据",
        "created_at": created_at,
        "updated_at": created_at,
        "revision_no": 1,
    }
    record = {
        "survey_record_uid": record_uid,
        "source_task_uid": task_uid,
        "source_management_scope_uid": scope["management_scope_uid"],
        "project_uid": project_uid,
        "survey_batch_uid": batch_uid,
        "form": {
            "form_code": "form_2_1",
            "form_number": "2.1",
            "form_name": "防渗衬砌渠道渠段工程状况调查表",
            "asset_type": "lined_channel_section",
            "version_code": "V2",
            "version_name": "2026起止桩号统一版",
            "effective_date": "2026-09-23",
        },
        "record_type": "engineering",
        "organization_unit_uid": scope["organization_unit_uid"],
        "canal_unit_uid": scope["canal_uid"],
        "engineering_asset_uid": asset_uid,
        "business_code": f"TEST-001{asset_suffix}",
        "survey_date": "2026-09-25",
        "overall_grade": "良好",
        "survey_comment": "自动化测试",
        "surveyor_signatures": "测试员",
        "water_office_manager_signature": None,
        "engineering_section_chief_signature": None,
        "department_head_signature": None,
        "record_status": "completed",
        "record_data": {"lining_condition": "正常"},
        "void_reason": None,
        "created_at": created_at,
        "updated_at": created_at,
        "revision_no": 1,
    }
    inspection = {
        "survey_record_uid": record_uid,
        "item_code": "lining",
        "category": "渠道工程",
        "item_name": "衬砌状态",
        "grade": "良好",
        "description": "结构完整",
        "remark": None,
        "updated_at": created_at,
    }
    assets, records, inspections, media = [], [], [], []
    media_files = {}
    for index in range(record_count):
        next_asset_uid = asset_uid if index == 0 else uuid4().hex
        next_record_uid = record_uid if index == 0 else uuid4().hex
        assets.append({**asset, "engineering_asset_uid": next_asset_uid,
                       "asset_name": asset["asset_name"] + (f"-{index}" if index else "")})
        records.append({**record, "engineering_asset_uid": next_asset_uid, "survey_record_uid": next_record_uid,
                        "source_task_uid": source_task_uids[index % len(source_task_uids)]})
        inspections.append({**inspection, "survey_record_uid": next_record_uid})
    for index in range(media_count):
        uid = str(uuid4()) if media_uid_length == 36 else uuid4().hex
        path = f"media/{uid}.png"
        # A one pixel PNG, embedded so the fixture needs no image dependency.
        content = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jBZwAAAAASUVORK5CYII="
        )
        media_files[path] = content
        media.append({
            "media_uid": uid, "survey_record_uid": records[index % record_count]["survey_record_uid"],
            "media_kind": "photo", "media_role": "overview", "item_code": None,
            "part_name": None, "sequence_no": index + 1, "original_filename": f"photo-{index}.png",
            "package_path": path, "file_sha256": sha256(content).hexdigest(), "file_size": len(content),
        })
    result = {
        "result_schema_version": "2.2",
        "result_uid": result_uid,
        "result_name": "成果闭环测试包",
        "source_task_uid": single_source_task_uid,
        "source_task_uids": list(source_task_uids),
        "submission_task_uid": task_uid,
        "project": {"project_uid": project_uid, "name": "测试项目", "short_name": "测试"},
        "survey_batch": {
            "survey_batch_uid": batch_uid,
            "batch_name": "测试批次",
            "batch_code": "FLOW",
            "start_date": "2026-09-01",
            "end_date": "2026-12-31",
        },
        "creator": "pytest",
        "notes": None,
        "counts": {
            "engineering_assets": len(assets),
            "survey_records": len(records),
            "inspection_results": len(inspections),
            "survey_media": len(media),
        },
        "created_at": created_at,
    }
    payloads = {
        "result.json": encode_json(result),
        "data/engineering_assets.json": encode_json({"items": assets}),
        "data/survey_records.json": encode_json({"items": records}),
        "data/inspection_results.json": encode_json({"items": inspections}),
        "data/survey_media.json": encode_json({"items": media}),
        **media_files,
    }
    manifest = {
        "package_uid": package_uid,
        "package_format_version": "1.0",
        "package_kind": "survey_result",
        "result_schema_version": "2.2",
        "created_at": created_at,
        "app_version": "1.2.0",
        "app_version_label": "V1.2.0",
        "result_uid": result_uid,
        "source_task_uid": single_source_task_uid,
        "source_task_uids": list(source_task_uids),
        "submission_task_uid": task_uid,
        "project_uid": project_uid,
        "survey_batch_uid": batch_uid,
        "files": [
            {"path": path, "sha256": sha256(content).hexdigest(), "size": len(content)}
            for path, content in sorted(payloads.items())
        ],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", encode_json(manifest))
        for path, content in payloads.items():
            archive.writestr(path, content)
    return buffer.getvalue(), asset_uid, record_uid


def cleanup_workflow(submission_uid: str | None, task_uid: str | None, record_uid: str | None, asset_uid: str | None) -> None:
    with SessionLocal() as db:
        if submission_uid:
            for model in (CentralInspectionResult, CentralSurveyMedia, CentralSurveyRecord, CentralEngineeringAsset):
                db.execute(delete(model).where(model.current_submission_uid == submission_uid))
        if record_uid:
            db.execute(delete(CentralInspectionResult).where(CentralInspectionResult.survey_record_uid == record_uid))
            db.execute(delete(CentralSurveyMedia).where(CentralSurveyMedia.survey_record_uid == record_uid))
            db.execute(delete(CentralSurveyRecord).where(CentralSurveyRecord.survey_record_uid == record_uid))
        if asset_uid:
            db.execute(delete(CentralEngineeringAsset).where(CentralEngineeringAsset.engineering_asset_uid == asset_uid))
        if submission_uid:
            row = db.scalar(select(ResultSubmission).where(ResultSubmission.submission_uid == submission_uid))
            if row is not None:
                folder = (RESULT_BACKEND_ROOT / row.stored_relative_path).parent
                db.delete(row)
                db.commit()
                shutil.rmtree(folder, ignore_errors=True)
        if task_uid:
            task = db.scalar(select(SurveyTask).where(SurveyTask.task_uid == task_uid))
            if task is not None:
                folder = (TASK_BACKEND_ROOT / task.stored_relative_path).parent
                db.delete(task)
                db.commit()
                shutil.rmtree(folder, ignore_errors=True)
        db.commit()


def test_formal_result_preflight_review_import_and_query() -> None:
    token = uuid4().hex[:8]
    admin = create_test_user("admin")
    manager = create_test_user("manager")
    client = TestClient(app)
    csrf = login_client(client, admin.username)
    manager_client = TestClient(app)
    manager_csrf = login_client(manager_client, manager.username)
    project_uid = batch_uid = task_uid = submission_uid = None
    asset_uid = record_uid = None
    try:
        project_uid, batch_uid, task, scope = create_project_batch_and_task(client, csrf, token)
        task_uid = task["task_uid"]
        package, asset_uid, record_uid = make_formal_result_package(
            project_uid=project_uid,
            batch_uid=batch_uid,
            task_uid=task_uid,
            scope=scope,
        )
        uploaded = manager_client.post(
            "/api/v1/result-submissions/upload",
            headers={"X-CSRF-Token": manager_csrf},
            files={"file": ("formal.ydresult", package, "application/octet-stream")},
        )
        assert uploaded.status_code == 201, uploaded.text
        submission_uid = uploaded.json()["submission_uid"]
        assert uploaded.json()["submission_task_uid"] == task_uid

        preflight = client.post(
            f"/api/v1/result-submissions/{submission_uid}/preflight",
            headers={"X-CSRF-Token": csrf},
        )
        assert preflight.status_code == 200, preflight.text
        assert preflight.json()["status"] == "preflight_passed"
        assert preflight.json()["preflight_summary"]["new_records"] == 1

        self_review = manager_client.post(
            f"/api/v1/result-submissions/{submission_uid}/review",
            headers={"X-CSRF-Token": manager_csrf},
            json={"decision": "accepted", "notes": "不能审核自己上传的成果包"},
        )
        assert self_review.status_code == 403

        reviewed = client.post(
            f"/api/v1/result-submissions/{submission_uid}/review",
            headers={"X-CSRF-Token": csrf},
            json={"decision": "accepted", "notes": "自动化审核通过"},
        )
        assert reviewed.status_code == 200, reviewed.text
        assert reviewed.json()["status"] == "accepted"

        imported = client.post(
            f"/api/v1/result-submissions/{submission_uid}/import",
            headers={"X-CSRF-Token": csrf},
        )
        assert imported.status_code == 200, imported.text
        assert imported.json()["status"] == "imported"
        assert imported.json()["records"] == 1

        detail = client.get(f"/api/v1/central-records/{record_uid}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["asset_name"] == "自动化测试防渗渠段"
        assert len(detail.json()["inspections"]) == 1
        assert detail.json()["source_task_uid"] == task_uid

        task_detail = client.get(f"/api/v1/survey-tasks/{task_uid}")
        assert task_detail.status_code == 200
        assert task_detail.json()["status"] == "result_received"
        close_task = client.post(f"/api/v1/survey-tasks/{task_uid}/close", headers={"X-CSRF-Token": csrf})
        assert close_task.status_code == 200, close_task.text
        assert close_task.json()["status"] == "closed"
    finally:
        cleanup_workflow(submission_uid, task_uid, record_uid, asset_uid)
        if batch_uid:
            client.delete(f"/api/v1/survey-batches/{batch_uid}", headers={"X-CSRF-Token": csrf})
        if project_uid:
            client.delete(f"/api/v1/projects/{project_uid}", headers={"X-CSRF-Token": csrf})
        cleanup_test_user(manager.user_uid)
        cleanup_test_user(admin.user_uid)


def test_desktop_preflight_blocks_name_already_waiting_for_web_review() -> None:
    token = uuid4().hex[:8]
    admin = create_test_user("admin")
    client = TestClient(app)
    csrf = login_client(client, admin.username)
    project_uid = batch_uid = task_uid = submission_uid = None
    asset_uid = record_uid = None
    web_entry_uid = uuid4().hex
    try:
        project_uid, batch_uid, task, scope = create_project_batch_and_task(client, csrf, token)
        task_uid = task["task_uid"]
        package, asset_uid, record_uid = make_formal_result_package(
            project_uid=project_uid,
            batch_uid=batch_uid,
            task_uid=task_uid,
            scope=scope,
        )
        with SessionLocal() as db:
            db.add(OnlineSurveyEntry(
                entry_uid=web_entry_uid,
                task_uid=task_uid,
                project_uid=project_uid,
                survey_batch_uid=batch_uid,
                management_scope_uid=scope["management_scope_uid"],
                organization_unit_uid=scope["organization_unit_uid"],
                organization_name=scope["organization_name"],
                canal_unit_uid=scope["canal_uid"],
                canal_name=scope["canal_name"],
                form_code="form_2_1",
                form_name="防渗衬砌渠道渠段工程状况调查表",
                asset_name="自动化测试防渗渠段",
                form_data_json={},
                evaluations_json=[],
                conclusion_json={},
                status="submitted",
                created_by_user_uid=admin.user_uid,
                created_by_username=admin.username,
            ))
            db.commit()

        uploaded = client.post(
            "/api/v1/result-submissions/upload",
            headers={"X-CSRF-Token": csrf},
            files={"file": ("duplicate.ydresult", package, "application/octet-stream")},
        )
        assert uploaded.status_code == 201, uploaded.text
        submission_uid = uploaded.json()["submission_uid"]
        preflight = client.post(
            f"/api/v1/result-submissions/{submission_uid}/preflight",
            headers={"X-CSRF-Token": csrf},
        )
        assert preflight.status_code == 200, preflight.text
        assert preflight.json()["status"] == "conflict"
        assert any(
            item["code"] == "ASSET_POSSIBLE_DUPLICATE"
            for item in preflight.json()["preflight_issues"]
        )
    finally:
        with SessionLocal() as db:
            db.execute(delete(OnlineSurveyEntry).where(OnlineSurveyEntry.entry_uid == web_entry_uid))
            db.commit()
        cleanup_workflow(submission_uid, task_uid, record_uid, asset_uid)
        if batch_uid:
            client.delete(f"/api/v1/survey-batches/{batch_uid}", headers={"X-CSRF-Token": csrf})
        if project_uid:
            client.delete(f"/api/v1/projects/{project_uid}", headers={"X-CSRF-Token": csrf})
        cleanup_test_user(admin.user_uid)


@pytest.fixture
def formal_media_submission():
    admin = create_test_user("admin")
    client = TestClient(app)
    csrf = login_client(client, admin.username)
    project_uid = batch_uid = task_uid = submission_uid = None
    try:
        project_uid, batch_uid, task, scope = create_project_batch_and_task(client, csrf, uuid4().hex[:8], department=True)
        task_uid = task["task_uid"]

        def upload(uid_length=36):
            nonlocal submission_uid
            package, _, _ = make_formal_result_package(
                project_uid=project_uid, batch_uid=batch_uid, task_uid=task_uid, scope=scope,
                record_count=10, media_count=25, media_uid_length=uid_length,
                source_task_uids=(uuid4().hex, uuid4().hex),
            )
            response = client.post("/api/v1/result-submissions/upload", headers={"X-CSRF-Token": csrf},
                                   files={"file": ("media.ydresult", package, "application/octet-stream")})
            assert response.status_code == 201, response.text
            assert response.json()["inspection_error_count"] == 0, response.text
            submission_uid = response.json()["submission_uid"]
            with zipfile.ZipFile(io.BytesIO(package)) as archive:
                documents = {name: json.loads(archive.read(f"data/{name}.json"))["items"]
                             for name in ("engineering_assets", "survey_records", "inspection_results", "survey_media")}
            return submission_uid, documents

        yield client, csrf, task_uid, upload
    finally:
        cleanup_workflow(submission_uid, task_uid, None, None)
        if batch_uid:
            client.delete(f"/api/v1/survey-batches/{batch_uid}", headers={"X-CSRF-Token": csrf})
        if project_uid:
            client.delete(f"/api/v1/projects/{project_uid}", headers={"X-CSRF-Token": csrf})
        cleanup_test_user(admin.user_uid)


def accept_formal(client, csrf, uid):
    headers = {"X-CSRF-Token": csrf}
    preflight = client.post(f"/api/v1/result-submissions/{uid}/preflight", headers=headers)
    assert preflight.status_code == 200, preflight.text
    assert preflight.json()["status"] == "preflight_passed", preflight.text
    reviewed = client.post(f"/api/v1/result-submissions/{uid}/review", headers=headers,
                           json={"decision": "accepted", "notes": "回归审核"})
    assert reviewed.status_code == 200, reviewed.text
    return reviewed.json()


def test_desktop_followup_requires_complete_children_and_preserves_original():
    admin = create_test_user("admin")
    client = TestClient(app)
    csrf = login_client(client, admin.username)
    headers = {"X-CSRF-Token": csrf}
    project, batch, task, scope = create_project_batch_and_task(client, csrf, uuid4().hex[:8])
    task_uid = task["task_uid"]
    original, asset_uid, record_uid = make_formal_result_package(
        project_uid=project, batch_uid=batch, task_uid=task_uid, scope=scope, media_count=1,
    )
    uploads = []

    def upload(data):
        response = client.post("/api/v1/result-submissions/upload", headers=headers,
                               files={"file": ("version.ydresult", data, "application/octet-stream")})
        assert response.status_code == 201, response.text
        uid = response.json()["submission_uid"]
        uploads.append(uid)
        return uid

    def followup(mode):
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            payload = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(payload.pop("manifest.json"))
        result = json.loads(payload["result.json"])
        manifest["package_uid"] = uuid4().hex
        manifest["result_uid"] = result["result_uid"] = uuid4().hex
        evaluations_path = "data/inspection_results.json"
        evaluation = json.loads(payload[evaluations_path])
        if mode == "same-version":
            evaluation["items"][0]["description"] = "同版本不应改写评价"
        if mode == "missing":
            media_path = "data/survey_media.json"
            attachment = json.loads(payload[media_path])["items"][0]
            del payload[attachment["package_path"]]
            payload[media_path] = encode_json({"items": []})
            result["counts"]["survey_media"] = 0
        if mode in {"missing", "complete"}:
            name = "data/survey_records.json"
            records = json.loads(payload[name])
            records["items"][0]["revision_no"] = 2
            payload[name] = encode_json(records)
        if mode == "complete":
            name = "data/engineering_assets.json"
            assets = json.loads(payload[name])
            assets["items"][0].update(asset_name="新版工程名称", revision_no=2)
            payload[name] = encode_json(assets)
            evaluation["items"][0]["description"] = "比对通过后的新版评价"
        payload[evaluations_path] = encode_json(evaluation)
        payload["result.json"] = encode_json(result)
        manifest["files"] = [{"path": name, "sha256": sha256(data).hexdigest(), "size": len(data)}
                             for name, data in sorted(payload.items())]
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", encode_json(manifest))
            for name, data in payload.items():
                archive.writestr(name, data)
        return stream.getvalue()

    def import_result(uid):
        accept_formal(client, csrf, uid)
        response = client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    try:
        initial_uid = upload(original)
        assert import_result(initial_uid)["changed_records"] == 1
        record_path = f"/api/v1/central-records/{record_uid}"
        before = client.get(record_path).json()
        assert import_result(upload(followup("repeat")))["changed_records"] == 0
        for mode, code in (("same-version", "RECORD_REVISION_CONFLICT"), ("missing", "RECORD_INCOMPLETE_REPLACEMENT")):
            uid = upload(followup(mode))
            response = client.post(f"/api/v1/result-submissions/{uid}/preflight", headers=headers)
            assert response.status_code == 200 and response.json()["status"] == "conflict", response.text
            assert code in {item["code"] for item in response.json()["preflight_issues"]}
            assert client.get(record_path).json() == before
        assert import_result(upload(followup("complete")))["changed_records"] == 1
        current = client.get(record_path).json()
        assert current["revision_no"] == 2 and current["asset_name"] == "新版工程名称"
        version = client.get(f"/api/v1/delivery/records/{record_uid}/versions").json()["history"][0]
        assert version["asset"]["asset_name"] == before["asset_name"]
        assert version["evaluations"][0]["description"] == "结构完整"
        assert current["media"][0]["file_sha256"] == before["media"][0]["file_sha256"]
    finally:
        with SessionLocal() as db:
            db.execute(delete(FormalVersion).where(FormalVersion.record_uid == record_uid))
            db.commit()
        for uid in reversed(uploads):
            cleanup_workflow(uid, None, record_uid, asset_uid)
        cleanup_workflow(None, task_uid, None, None)
        client.delete(f"/api/v1/survey-batches/{batch}", headers=headers)
        client.delete(f"/api/v1/projects/{project}", headers=headers)
        cleanup_test_user(admin.user_uid)


def assert_formal_counts(uid, expected):
    with SessionLocal() as db:
        for model, count in zip((CentralEngineeringAsset, CentralSurveyRecord, CentralInspectionResult, CentralSurveyMedia), expected):
            assert len(list(db.scalars(select(model).where(model.current_submission_uid == uid)))) == count


@pytest.mark.parametrize("uid_length", [36, 32])
def test_formal_ten_records_twenty_five_media(formal_media_submission, uid_length):
    client, csrf, task_uid, upload = formal_media_submission
    uid, documents = upload(uid_length)
    reviewed = accept_formal(client, csrf, uid)
    headers = {"X-CSRF-Token": csrf}
    repeated = client.post(f"/api/v1/result-submissions/{uid}/preflight", headers=headers)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["status"] == "accepted"
    for field in ("reviewed_at", "reviewed_by_username", "review_notes"):
        assert repeated.json()[field] == reviewed[field]
    imported = client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers)
    assert imported.status_code == 200, imported.text
    assert imported.json()["records"] == 10
    assert imported.json()["media"] == 25
    assert_formal_counts(uid, (10, 10, 10, 25))
    with SessionLocal() as db:
        saved_records = {item.survey_record_uid: item for item in db.scalars(
            select(CentralSurveyRecord).where(CentralSurveyRecord.current_submission_uid == uid))}
        for item in documents["survey_records"]:
            assert saved_records[item["survey_record_uid"]].payload_json == item
            assert saved_records[item["survey_record_uid"]].source_task_uid == item["source_task_uid"]
        actual = {item.media_uid: item for item in db.scalars(select(CentralSurveyMedia).where(CentralSurveyMedia.current_submission_uid == uid))}
        for item in documents["survey_media"]:
            saved = actual[item["media_uid"]]
            assert len(saved.media_uid) == uid_length
            for field in ("package_path", "file_sha256", "file_size", "survey_record_uid"):
                assert getattr(saved, field) == item[field]
            assert saved.payload_json == item
        assert db.scalar(select(SurveyTask).where(SurveyTask.task_uid == task_uid)).status == "result_received"
    duplicate = client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers)
    assert duplicate.status_code == 409, duplicate.text
    assert_formal_counts(uid, (10, 10, 10, 25))
    assert client.get(f"/api/v1/result-submissions/{uid}").json()["status"] == "imported"


@pytest.mark.parametrize("table", ["central_engineering_assets", "central_survey_records",
                                  "central_inspection_results", "central_survey_media", "result_submissions"])
def test_formal_database_failure_rolls_back_and_retries(formal_media_submission, table):
    client, csrf, task_uid, upload = formal_media_submission
    uid, _ = upload()
    accept_formal(client, csrf, uid)
    headers = {"X-CSRF-Token": csrf}

    def fail_in_postgres(conn, cursor, statement, parameters, context, executemany):
        verb = "UPDATE" if table == "result_submissions" else "INSERT INTO"
        if statement.startswith(f"{verb} {table} "):
            # Real PostgreSQL error inside the import transaction, not a mock
            # commit. The media and submission status changes also participate.
            cursor.execute("SELECT 1 / 0")

    event.listen(engine, "before_cursor_execute", fail_in_postgres)
    try:
        failed = client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers)
    finally:
        event.remove(engine, "before_cursor_execute", fail_in_postgres)
    assert failed.status_code == 500, failed.text
    assert "已回滚" not in failed.text
    assert "刷新页面确认最终状态" in failed.json()["detail"]
    assert "traceback" not in failed.text.lower()
    assert "division" not in failed.text.lower()
    assert_formal_counts(uid, (0, 0, 0, 0))
    assert client.get(f"/api/v1/result-submissions/{uid}").json()["status"] == "accepted"
    assert client.get(f"/api/v1/survey-tasks/{task_uid}").json()["status"] == "result_received"
    retried = client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers)
    assert retried.status_code == 200, retried.text
    assert_formal_counts(uid, (10, 10, 10, 25))


@pytest.mark.parametrize("operation", ["preflight", "import"])
def test_new_conflict_invalidates_previous_review(formal_media_submission, operation):
    client, csrf, task_uid, upload = formal_media_submission
    uid, _ = upload()
    accept_formal(client, csrf, uid)
    headers = {"X-CSRF-Token": csrf}
    # Cancellation is a real business conflict that can occur after review.
    with SessionLocal() as db:
        task = db.scalar(select(SurveyTask).where(SurveyTask.task_uid == task_uid))
        task.status = "cancelled"
        db.commit()
    response = client.post(f"/api/v1/result-submissions/{uid}/{operation}", headers=headers)
    assert response.status_code == (200 if operation == "preflight" else 409), response.text
    detail = client.get(f"/api/v1/result-submissions/{uid}").json()
    assert detail["status"] == "conflict"
    assert detail["reviewed_at"] is None
    assert detail["reviewed_by_username"] is None
    assert detail["review_notes"] is None
    assert any(issue["code"] == "SUBMISSION_TASK_CANCELLED" for issue in detail["preflight_issues"])
    assert_formal_counts(uid, (0, 0, 0, 0))
    with SessionLocal() as db:
        db.scalar(select(SurveyTask).where(SurveyTask.task_uid == task_uid)).status = "result_received"
        db.commit()
    # The old approval cannot authorize importing once the conflict is fixed.
    assert client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers).status_code == 409
    accept_formal(client, csrf, uid)
    assert client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers).status_code == 200


@pytest.mark.parametrize("first_commits", [True, False])
def test_concurrent_import_requests_are_serialized(formal_media_submission, first_commits):
    client, csrf, _, upload = formal_media_submission
    uid, _ = upload()
    accept_formal(client, csrf, uid)
    headers = {"X-CSRF-Token": csrf}
    first_writing, second_locking = Event(), Event()

    def coordinate(conn, cursor, statement, parameters, context, executemany):
        if first_writing.is_set() and "result_submissions" in statement and "FOR UPDATE" in statement:
            second_locking.set()
        if statement.startswith("INSERT INTO central_survey_media ") and not first_writing.is_set():
            first_writing.set()
            assert second_locking.wait(10), "Second request did not reach the submission lock"
            if not first_commits:
                cursor.execute("SELECT 1 / 0")

    second_client = TestClient(app)
    second_client.cookies.update(client.cookies)

    def second_request():
        assert first_writing.wait(10), "First request did not reach media write"
        # The first transaction is still running. A plain GET legitimately
        # sees accepted; a manual retry must still wait on FOR UPDATE.
        latest = second_client.get(f"/api/v1/result-submissions/{uid}")
        assert latest.status_code == 200, latest.text
        assert latest.json()["status"] == "accepted"
        return second_client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers)

    event.listen(engine, "before_cursor_execute", coordinate)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(client.post, f"/api/v1/result-submissions/{uid}/import", headers=headers)
            second = pool.submit(second_request)
            assert first.result(timeout=20).status_code == (200 if first_commits else 500)
            assert second.result(timeout=20).status_code == (409 if first_commits else 200)
    finally:
        event.remove(engine, "before_cursor_execute", coordinate)
        second_client.close()
    assert_formal_counts(uid, (10, 10, 10, 25))


def test_import_500_may_follow_a_successful_commit(formal_media_submission, monkeypatch):
    from app.services import result_workflow_service

    client, csrf, task_uid, upload = formal_media_submission
    uid, _ = upload()
    accept_formal(client, csrf, uid)
    original_import = result_workflow_service.import_submission

    def lose_commit_acknowledgement(*args):
        original_import(*args)
        # Simulate loss of the commit acknowledgement after PostgreSQL has
        # committed, so a subsequent rollback cannot undo the saved result.
        raise ConnectionError("private SQL parameters and traceback")

    monkeypatch.setattr(result_workflow_service, "import_submission", lose_commit_acknowledgement)
    headers = {"X-CSRF-Token": csrf}
    response = client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers)
    assert response.status_code == 500, response.text
    assert response.json()["detail"] == "成果入库处理发生异常，请刷新页面确认最终状态。如未完成，请联系管理员检查服务日志。"
    assert "已回滚" not in response.text
    assert "private SQL" not in response.text
    assert "traceback" not in response.text
    assert client.get(f"/api/v1/result-submissions/{uid}").json()["status"] == "imported"
    assert client.get(f"/api/v1/survey-tasks/{task_uid}").json()["status"] == "result_received"
    assert_formal_counts(uid, (10, 10, 10, 25))
    assert client.post(f"/api/v1/result-submissions/{uid}/import", headers=headers).status_code == 409
