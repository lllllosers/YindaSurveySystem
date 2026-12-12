from datetime import datetime, timezone
from pathlib import Path
import shutil
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_permission
from app.core.config import settings
from app.db.session import get_db
from app.models.auth import User
from app.models.central_record import CentralSurveyRecord
from app.models.delivery import FormalVersion
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project
from app.models.result_submission import ResultSubmission
from app.models.survey_task import SurveyTask
from app.services import access_scope, business, formal_records, survey_task_service
from app.services.handover import CONCLUSION, digest
from app.api.routes.handover import save_upload


router = APIRouter(prefix="/delivery", tags=["Business delivery"])
Db = Annotated[Session, Depends(get_db)]
Reader = Annotated[User, Depends(require_permission("central_records.read"))]
Writer = Annotated[User, Depends(require_permission("online_entries.write"))]
TaskUser = Annotated[User, Depends(require_permission("tasks.read"))]
ProjectUser = Annotated[User, Depends(require_permission("projects.read"))]
Admin = Annotated[User, Depends(require_permission("users.manage"))]
REPORT_ROOT = settings.storage_dir / "project_reports"


class Reason(BaseModel):
    reason: str = Field(min_length=1, max_length=2000, pattern=r"\S")


class Reassign(Reason):
    username: str | None = Field(default=None, max_length=80)


class Coverage(BaseModel):
    outcome: Literal["surveyed", "no_engineering"]
    notes: str = Field(default="", max_length=1000)


class ProjectRequirements(BaseModel):
    report_required: bool


def get_project(db, uid, *, lock=False):
    query = select(Project).where(Project.project_uid == uid)
    project = db.scalar(query.with_for_update() if lock else query)
    if project is None:
        raise HTTPException(404, "项目不存在。")
    return project


def get_task(db, uid, *, lock=False):
    query = select(SurveyTask).where(SurveyTask.task_uid == uid)
    task = db.scalar(query.with_for_update() if lock else query)
    if task is None:
        raise HTTPException(404, "任务不存在。")
    return task


def require_record_read(db, uid, user):
    row = db.scalar(select(CentralSurveyRecord).where(CentralSurveyRecord.survey_record_uid == uid,
        business.central_record_filter(user, CentralSurveyRecord.project_uid)))
    if not row:
        raise HTTPException(404, "成果不存在。")
    access_scope.require_office(user, row.organization_unit_uid)
    return row


@router.get("/revision-candidates")
def revision_candidates(user: Writer, db: Db):
    rows = db.execute(select(CentralSurveyRecord, SurveyTask, Project)
        .join(SurveyTask, SurveyTask.task_uid == CentralSurveyRecord.source_task_uid)
        .join(Project, Project.id == SurveyTask.project_id)
        .where(CentralSurveyRecord.source_task_uid.in_(business.visible_task_uids(user)),
               CentralSurveyRecord.record_status != "voided")
        .order_by(CentralSurveyRecord.imported_at.desc()).limit(200))
    return [{"uid": row.survey_record_uid, "revision": row.revision_no,
             "label": row.payload_json.get("business_code") or row.survey_record_uid, "task": task.task_name}
            for row, task, project in rows if (
                business.can_handle(user, task) if project.managed else user.role == "manager" or business.is_center(user)
            )]


@router.post("/records/{uid}/revise")
def revise(uid: str, payload: Reason, request: Request, user: Writer, db: Db):
    current = formal_records.locked_record(db, uid)
    if current is None or current.record_status == "voided" or not current.source_task_uid:
        raise HTTPException(409, "没有可修订的有效成果或原责任任务。")
    task = get_task(db, current.source_task_uid)
    project = db.get(Project, task.project_id)
    business.require_task(db, user, task)
    if not (business.can_handle(user, task) if project.managed else user.role == "manager" or business.is_center(user)):
        business.forbid()
    if (current.project_uid != project.project_uid or current.organization_unit_uid != task.organization_unit_uid
            and task.target_unit_type == "water_office"):
        raise HTTPException(409, "成果与原责任单位不一致。")
    if db.scalar(select(OnlineSurveyEntry.id).where(
        OnlineSurveyEntry.source_record_uid == uid, OnlineSurveyEntry.status != "imported",
    ).limit(1)):
        raise HTTPException(409, "该成果已有在办修订。")
    if not current.source_management_scope_uid:
        raise HTTPException(409, "成果缺少原冻结调查范围。")
    snapshot = formal_records.snapshot(db, current)
    prior = snapshot["record"]
    media = []
    for attachment in snapshot["media"]:
        item = {**attachment, "retained": True, "uploaded_at": attachment.get("uploaded_at") or current.imported_at.isoformat(),
                "media_role": attachment.get("media_role") or "历史影像",
                "media_kind": attachment.get("media_kind") or "photo",
                "original_filename": attachment.get("original_filename") or attachment["media_uid"],
                "part_name": attachment.get("part_name"), "notes": attachment.get("notes")}
        if attachment["package_path"].startswith("online:"):
            item["storage_relative_path"] = attachment["package_path"].removeprefix("online:")
        media.append(item)
    entry = OnlineSurveyEntry(
        entry_uid=uuid4().hex, source_record_uid=uid, revision_base_sha256=current.content_sha256,
        task_uid=task.task_uid, project_uid=current.project_uid, survey_batch_uid=current.survey_batch_uid,
        management_scope_uid=current.source_management_scope_uid, organization_unit_uid=current.organization_unit_uid,
        organization_name=task.organization_name, canal_unit_uid=current.canal_unit_uid, canal_name="",
        form_code=current.form_code, form_name=prior.get("form", {}).get("form_name") or current.form_code,
        engineering_asset_uid=current.engineering_asset_uid, asset_name=snapshot["asset"].get("asset_name"),
        form_data_json=prior.get("record_data") or {}, evaluations_json=snapshot["evaluations"],
        conclusion_json={**{key: prior.get(key) for key in CONCLUSION}, "revision_reason": payload.reason.strip()},
        media_json=media, revision_no=current.revision_no + 1,
        created_by_user_uid=user.user_uid, created_by_username=user.username,
    )
    db.add(entry)
    db.commit()
    request.state.audit_summary = "发起调查成果修订"
    request.state.audit_details = {"record_uid": uid, "entry_uid": entry.entry_uid, "reason": payload.reason.strip()}
    return {"entry_uid": entry.entry_uid, "task_uid": task.task_uid}


@router.get("/records/{uid}/versions")
def versions(uid: str, user: Reader, db: Db):
    record = require_record_read(db, uid, user)
    items = db.scalars(select(FormalVersion).where(FormalVersion.record_uid == uid).order_by(FormalVersion.id.desc()))
    return {"effective": formal_records.snapshot(db, record), "history": [item.snapshot_json for item in items]}


@router.post("/records/{uid}/void")
def void_record(uid: str, payload: Reason, request: Request, user: Reader, db: Db):
    if user.role != "admin" and not business.is_center(user):
        business.forbid()
    require_record_read(db, uid, user)
    record = formal_records.locked_record(db, uid)
    if record.record_status == "voided":
        raise HTTPException(409, "成果已作废。")
    if db.scalar(select(OnlineSurveyEntry.id).where(
        OnlineSurveyEntry.source_record_uid == uid, OnlineSurveyEntry.status != "imported",
    ).limit(1)):
        raise HTTPException(409, "请先处理在办修订。")
    formal_records.preserve(db, record)
    record.record_status = "voided"
    record.revision_no += 1
    record.payload_json = {**record.payload_json, "record_status": "voided", "void_reason": payload.reason.strip(),
                           "revision_no": record.revision_no}
    record.content_sha256 = digest(record.payload_json)
    db.commit()
    request.state.audit_summary = "正式调查成果作废"
    request.state.audit_details = {"record_uid": uid, "reason": payload.reason.strip()}
    return {"status": "voided"}


@router.put("/tasks/{uid}/coverage/{scope_uid}")
def save_coverage(uid: str, scope_uid: str, payload: Coverage, request: Request, user: TaskUser, db: Db):
    task = get_task(db, uid, lock=True)
    business.require_task(db, user, task)
    project = db.get(Project, task.project_id)
    if project.archive_json or not business.can_handle(user, task):
        business.forbid()
    if task.status not in {"issued", "downloaded", "in_progress", "result_received"} or scope_uid not in task.selected_scope_uids:
        raise HTTPException(409, "任务或调查范围当前不能确认。")
    if payload.outcome == "no_engineering" and not payload.notes.strip():
        raise HTTPException(400, "请说明已调查无相关工程的情况。")
    task.coverage_json = {**(task.coverage_json or {}), scope_uid: {
        "outcome": payload.outcome, "notes": payload.notes.strip(), "actor_uid": user.user_uid,
        "at": datetime.now(timezone.utc).isoformat(),
    }}
    if task.status in {"issued", "downloaded"}:
        task.status = "in_progress"
    db.commit()
    request.state.audit_summary = "确认调查范围完成情况"
    request.state.audit_details = {"task_uid": uid, "scope_uid": scope_uid, "outcome": payload.outcome}
    return task.coverage_json


@router.post("/tasks/{uid}/reopen")
def reopen(uid: str, payload: Reason, request: Request, _: Admin, db: Db):
    task = get_task(db, uid, lock=True)
    if task.status != "closed" or db.get(Project, task.project_id).archive_json:
        raise HTTPException(409, "仅能重开未结项项目中的已办结任务。")
    parent = None
    if task.parent_task_uid:
        parent = get_task(db, task.parent_task_uid, lock=True)
        if parent.status != "in_progress":
            raise HTTPException(409, "请先将上级任务恢复为办理中。")
    task.status = "in_progress"
    db.commit()
    request.state.audit_summary = "管理员重新开启调查任务"
    request.state.audit_details = {"task_uid": uid, "reason": payload.reason.strip()}
    return {"status": task.status}


@router.put("/tasks/{uid}/responsibility")
def correct_responsibility(uid: str, payload: Reassign, request: Request, _: Admin, db: Db):
    task = get_task(db, uid, lock=True)
    project = db.get(Project, task.project_id)
    if project.archive_json or task.status in {"closed", "cancelled"}:
        raise HTTPException(409, "结项或已结束任务不能调整调查责任人。")
    previous = task.assignee_user_uid
    try:
        task.assignee_user_uid = survey_task_service.resolve_assignee(
            db, project, task.target_unit_type, task.organization_unit_uid, payload.username, None,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.commit()
    request.state.audit_summary = "管理员纠正任务责任归属"
    request.state.audit_details = {"task_uid": uid, "previous": previous, "current": task.assignee_user_uid,
                                   "reason": payload.reason.strip()}
    return {"assignee_user_uid": task.assignee_user_uid}


def require_close_permission(project, user):
    if user.role != "admin" and not (business.roles(user, project.id) & {"center", "team_lead"}):
        business.forbid()


@router.get("/projects/{uid}")
def project_delivery(uid: str, user: ProjectUser, db: Db):
    project = get_project(db, uid)
    access_scope.require_project(db, user, project.id)
    can_close = user.role == "admin" or bool(business.roles(user, project.id) & {"center", "team_lead"})
    return {"report_required": project.report_required, "reports": project.reports_json or [],
            "archive": project.archive_json, "can_close": can_close}


@router.put("/projects/{uid}/requirements")
def requirements(uid: str, payload: ProjectRequirements, user: ProjectUser, db: Db):
    project = get_project(db, uid, lock=True)
    require_close_permission(project, user)
    if project.archive_json:
        raise HTTPException(409, "项目已经结项。")
    project.report_required = payload.report_required
    db.commit()
    return {"report_required": project.report_required}


@router.post("/projects/{uid}/reports")
async def upload_report(uid: str, request: Request, user: ProjectUser, db: Db, file: UploadFile = File(...)):
    project = get_project(db, uid, lock=True)
    require_close_permission(project, user)
    if project.archive_json:
        raise HTTPException(409, "项目已经结项。")
    filename = Path(file.filename or "").name
    suffix = Path(filename).suffix.lower()
    if suffix not in {".docx", ".doc", ".pdf"}:
        raise HTTPException(400, "请选择 Word 或 PDF 报告。")
    report_uid = uuid4().hex
    path = REPORT_ROOT / uid / f"{report_uid}{suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        checksum = await save_upload(file, path, settings.max_media_upload_bytes)
        if not path.stat().st_size:
            raise HTTPException(400, "报告为空。")
    except Exception:
        path.unlink(missing_ok=True)
        raise
    item = {"uid": report_uid, "filename": filename, "sha256": checksum, "size": path.stat().st_size,
            "actor_uid": user.user_uid, "at": datetime.now(timezone.utc).isoformat()}
    project.reports_json = [*(project.reports_json or []), item]
    db.commit()
    request.state.audit_summary = "上传项目调查报告"
    request.state.audit_details = {"project_uid": uid, "report_uid": report_uid}
    return item


@router.get("/projects/{uid}/reports/{report_uid}")
def download_report(uid: str, report_uid: str, user: ProjectUser, db: Db):
    project = get_project(db, uid)
    access_scope.require_project(db, user, project.id)
    item = next((r for r in project.reports_json or [] if r["uid"] == report_uid), None)
    if item is None:
        raise HTTPException(404, "报告不存在。")
    path = REPORT_ROOT / uid / f"{report_uid}{Path(item['filename']).suffix.lower()}"
    if not path.is_file():
        raise HTTPException(410, "报告文件缺失。")
    return FileResponse(path, filename=item["filename"])


@router.post("/projects/{uid}/close")
def close_project(uid: str, payload: Reason, request: Request, user: ProjectUser, db: Db):
    project = get_project(db, uid, lock=True)
    require_close_permission(project, user)
    if project.archive_json:
        raise HTTPException(409, "项目已经结项。")
    if db.scalar(select(SurveyTask.id).where(SurveyTask.project_id == project.id,
                                            SurveyTask.status.not_in(("closed", "cancelled"))).limit(1)):
        raise HTTPException(409, "仍有未办结任务。")
    if db.scalar(select(OnlineSurveyEntry.id).where(
        OnlineSurveyEntry.project_uid == uid, OnlineSurveyEntry.status != "imported",
    ).limit(1)):
        raise HTTPException(409, "仍有草稿、审核、退回或修订记录。")
    if db.scalar(select(ResultSubmission.id).where(ResultSubmission.project_uid == uid,
           ResultSubmission.status.in_(("uploaded", "inspected", "preflight_passed", "reviewing", "accepted", "conflict"))).limit(1)):
        raise HTTPException(409, "仍有未处理的成果包。")
    if project.report_required and not project.reports_json:
        raise HTTPException(409, "本项目要求先归档调查报告。")
    records = db.scalars(select(CentralSurveyRecord).where(CentralSurveyRecord.project_uid == uid,
                        CentralSurveyRecord.record_status != "voided").order_by(CentralSurveyRecord.survey_record_uid).with_for_update())
    references = []
    for record in records:
        formal_records.preserve(db, record)
        references.append({"uid": record.survey_record_uid, "sha256": record.content_sha256})
    project.archive_json = {"closed_at": datetime.now(timezone.utc).isoformat(), "actor_uid": user.user_uid,
                            "reason": payload.reason.strip(), "records": references, "reports": project.reports_json or []}
    project.status = "archived"
    db.commit()
    request.state.audit_summary = "项目结项并冻结归档版本"
    request.state.audit_details = {"project_uid": uid, "records": len(references), "reason": payload.reason.strip()}
    return project.archive_json


@router.get("/storage")
def storage(_: Admin, db: Db):
    usage = shutil.disk_usage(settings.file_base)
    return {"capacity_bytes": usage.total, "free_bytes": usage.free,
            "invalid_submissions": db.scalar(select(func.count()).select_from(ResultSubmission).where(
                ResultSubmission.status.in_(("invalid", "conflict")),
            ))}
