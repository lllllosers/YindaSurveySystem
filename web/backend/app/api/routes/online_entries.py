import mimetypes
from typing import Annotated
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_permission
from app.db.session import get_db
from app.models.auth import User
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project, SurveyBatch
from app.models.survey_task import SurveyTask
from app.schemas.online_entry import (
    OnlineEntryPage,
    OnlineEntryPayload,
    OnlineEntryRead,
    OnlineEntryReview,
    OnlineEntryUpdate,
    OnlineSubmitBatch,
    OnlineReviewBatch,
    OnlineFormDefinitionRead,
    OnlineMediaRead,
)
from app.services import access_scope, business, engineering_assets, formal_records, online_entry_service
from app.models.central_record import CentralEngineeringAsset
from app.services.disk_space import InsufficientStorageError


router = APIRouter(prefix="/online-entries", tags=["Online Survey Entries"])
DbSession = Annotated[Session, Depends(get_db)]
EntryReader = Annotated[User, Depends(require_permission("online_entries.read"))]
EntryWriter = Annotated[User, Depends(require_permission("online_entries.write"))]
EntryReviewer = Annotated[User, Depends(require_permission("online_entries.review"))]


def _context(db: Session, row: OnlineSurveyEntry) -> tuple[SurveyTask, Project, SurveyBatch]:
    result = db.execute(
        select(SurveyTask, Project, SurveyBatch)
        .select_from(SurveyTask)
        .join(Project, Project.project_uid == row.project_uid)
        .join(SurveyBatch, SurveyBatch.survey_batch_uid == row.survey_batch_uid)
        .where(SurveyTask.task_uid == row.task_uid)
    ).one()
    return result


def to_read(row: OnlineSurveyEntry, task: SurveyTask, project: Project, batch: SurveyBatch,
            user: User, *, duplicate_candidates: list[dict] | None = None) -> OnlineEntryRead:
    return OnlineEntryRead(
        entry_uid=row.entry_uid,
        task_uid=row.task_uid,
        task_name=task.task_name,
        project_uid=row.project_uid,
        project_name=project.name,
        survey_batch_uid=row.survey_batch_uid,
        batch_name=batch.batch_name,
        management_scope_uid=row.management_scope_uid,
        organization_unit_uid=row.organization_unit_uid,
        organization_name=row.organization_name,
        canal_unit_uid=row.canal_unit_uid,
        canal_name=row.canal_name,
        form_code=row.form_code,
        form_name=row.form_name,
        asset_name=row.asset_name,
        engineering_asset_uid=row.engineering_asset_uid,
        form_data=row.form_data_json,
        evaluations=row.evaluations_json,
        conclusion=row.conclusion_json,
        media=[OnlineMediaRead.model_validate(item) for item in (row.media_json or [])],
        status=row.status,
        revision_no=row.revision_no,
        review_stage=row.review_stage,
        can_review=online_entry_service.can_review(row, task, project, user),
        review_history=[{k: v for k, v in cycle.items() if k != "snapshot"} for cycle in row.review_cycles_json or []],
        duplicate_candidates=duplicate_candidates or [],
        review_notes=row.review_notes,
        created_by_username=row.created_by_username,
        modified_by_username=row.modified_by_username,
        submitted_by_username=row.submitted_by_username,
        submitted_at=row.submitted_at,
        reviewed_by_username=row.reviewed_by_username,
        reviewed_at=row.reviewed_at,
        imported_at=row.imported_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def require_entry(db: Session, entry_uid: str) -> OnlineSurveyEntry:
    row = online_entry_service.get_entry(db, entry_uid)
    if row is None:
        raise HTTPException(status_code=404, detail="调查记录不存在。")
    return row


def require_entry_for_update(db: Session, entry_uid: str) -> OnlineSurveyEntry:
    row = db.scalar(
        select(OnlineSurveyEntry)
        .where(OnlineSurveyEntry.entry_uid == entry_uid)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="调查记录不存在。")
    return row


def require_entry_access(db: Session, row: OnlineSurveyEntry, user: User, *, write: bool = False):
    task, project, batch = _context(db, row)
    business.require_task(db, user, task)
    if write and project.archive_json and not row.revision_base_sha256:
        business.forbid()
    if project.managed:
        if write:
            db.refresh(task, with_for_update=True)
            if not business.can_handle(user, task) or (
                not row.revision_base_sha256 and task.status in {"draft", "pending_close", "closed", "cancelled"}
            ):
                business.forbid()
    else:
        access_scope.require_office(user, row.organization_unit_uid)
        if write and user.role != "manager" and not business.is_center(user):
            business.forbid()
    return task, project, batch


def require_owner(row: OnlineSurveyEntry, user: User, project: Project) -> None:
    if row.created_by_user_uid != user.user_uid:
        raise HTTPException(status_code=403, detail="只能修改本人创建的调查记录。")


@router.get("/form-definitions", response_model=list[OnlineFormDefinitionRead])
def get_form_definitions(_: EntryReader):
    return online_entry_service.form_definitions()


@router.get("", response_model=OnlineEntryPage)
def get_entries(
    current_user: EntryReader,
    db: DbSession,
    status_filter: str | None = Query(default=None, alias="status"),
    task_uid: str | None = None,
    mine: bool = False,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    rows, total = online_entry_service.list_entries(
        db,
        status=status_filter,
        task_uid=task_uid,
        creator_uid=current_user.user_uid if mine else None,
        visible_task_uids=business.visible_task_uids(current_user),
        limit=limit,
        offset=offset,
    )
    summary = {status: 0 for status in ("draft", "submitted", "accepted", "rejected", "imported")}
    summary_query = select(OnlineSurveyEntry.status, func.count()).where(
        OnlineSurveyEntry.task_uid.in_(business.visible_task_uids(current_user))
    ).group_by(OnlineSurveyEntry.status)
    if mine:
        summary_query = summary_query.where(OnlineSurveyEntry.created_by_user_uid == current_user.user_uid)
    if access_scope.office_scope(current_user):
        summary_query = summary_query.where(OnlineSurveyEntry.organization_unit_uid == access_scope.office_scope(current_user))
    for entry_status, count in db.execute(summary_query):
        summary[entry_status] = int(count)
    return OnlineEntryPage(
        items=[to_read(row, task, project, batch, current_user) for row, task, project, batch in rows],
        total=total,
        limit=limit,
        offset=offset,
        summary=summary,
    )


@router.post("", response_model=OnlineEntryRead, status_code=status.HTTP_201_CREATED)
def post_entry(payload: OnlineEntryPayload, request: Request, creator: EntryWriter, db: DbSession):
    try:
        row = online_entry_service.create_entry(db, payload, creator)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_summary = "新建在线调查记录草稿"
    request.state.audit_details = {"entry_uid": row.entry_uid, "form_code": row.form_code}
    return to_read(row, *_context(db, row), creator)


@router.get("/{entry_uid}", response_model=OnlineEntryRead)
def get_entry(entry_uid: str, user: EntryReader, db: DbSession):
    row = require_entry(db, entry_uid)
    context = require_entry_access(db, row, user)
    matches = []
    if row.asset_name and row.engineering_asset_uid is None and row.status in {"draft", "rejected"}:
        scope = next((item for item in context[0].frozen_snapshot_json.get("management_scopes", [])
                      if item.get("management_scope_uid") == row.management_scope_uid), None)
        if scope:
            matches = [engineering_assets.brief(item) for item in db.scalars(
                engineering_assets.candidates(row.project_uid, [scope], [row.form_code]).where(
                    func.lower(CentralEngineeringAsset.asset_name) == row.asset_name.lower(),
                ).limit(5)
            )]
    return to_read(row, *context, user, duplicate_candidates=matches)


@router.delete("/{entry_uid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_entry(entry_uid: str, request: Request, user: EntryWriter, db: DbSession, revision_no: int | None = None):
    row = require_entry_for_update(db, entry_uid)
    _, project, _ = require_entry_access(db, row, user, write=True)
    require_owner(row, user, project)
    try:
        online_entry_service.require_version(row, project, revision_no)
        online_entry_service.delete_draft(db, row)
    except online_entry_service.OnlineEntryStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    request.state.audit_summary = "删除未提交的在线调查草稿"
    request.state.audit_details = {"entry_uid": entry_uid}
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{entry_uid}/media", response_model=OnlineMediaRead, status_code=status.HTTP_201_CREATED)
async def upload_entry_media(
    entry_uid: str,
    request: Request,
    user: EntryWriter,
    db: DbSession,
    file: UploadFile = File(...),
    media_role: str = Form(default="现场记录"),
    part_name: str | None = Form(default=None),
    notes: str | None = Form(default=None),
    revision_no: int | None = Form(default=None),
):
    row = require_entry_for_update(db, entry_uid)
    _, project, _ = require_entry_access(db, row, user, write=True)
    require_owner(row, user, project)
    try:
        online_entry_service.require_version(row, project, revision_no)
        item = await online_entry_service.add_media(
            db,
            row,
            upload=file,
            media_role=media_role,
            part_name=part_name,
            notes=notes,
            actor=user,
        )
    except online_entry_service.MediaUploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InsufficientStorageError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except online_entry_service.OnlineEntryStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_summary = "上传在线调查影像"
    request.state.audit_details = {
        "entry_uid": entry_uid,
        "media_uid": item["media_uid"],
        "media_kind": item["media_kind"],
        "file_size": item["file_size"],
    }
    return OnlineMediaRead.model_validate({**item, "entry_revision": row.revision_no})


@router.put("/{entry_uid}/media", response_model=OnlineMediaRead, status_code=status.HTTP_201_CREATED)
async def stream_entry_media(
    entry_uid: str, request: Request, user: EntryWriter, db: DbSession,
    filename: str = Query(min_length=1, max_length=255),
    upload_uid: str = Query(pattern=r"^[0-9a-f]{32}$"),
    revision_no: int = Query(ge=1),
):
    media_uid = uuid5(NAMESPACE_URL, f"yinda:web-media:{entry_uid}:{upload_uid}").hex
    row = require_entry(db, entry_uid)
    task, project, _ = require_entry_access(db, row, user)
    require_owner(row, user, project)
    if project.managed and not business.can_handle(user, task):
        business.forbid()
    previous = next((item for item in row.media_json or [] if item["media_uid"] == media_uid), None)
    if previous:
        return OnlineMediaRead.model_validate({**previous, "entry_revision": row.revision_no})
    try:
        online_entry_service.require_version(row, project, revision_no)
        if row.status not in {"draft", "rejected"}:
            raise online_entry_service.OnlineEntryStateError("调查记录已提交，不能添加影像。")
        # Release the read transaction before receiving a potentially large body.
        db.rollback()
        async with online_entry_service.staged_media(request.stream(), filename, media_uid) as (path, item):
            row = require_entry_for_update(db, entry_uid)
            _, project, _ = require_entry_access(db, row, user, write=True)
            require_owner(row, user, project)
            previous = next((existing for existing in row.media_json or [] if existing["media_uid"] == media_uid), None)
            if previous and previous["file_sha256"] != item["file_sha256"]:
                raise online_entry_service.OnlineEntryStateError("此上传编号对应的文件内容不同。")
            if previous is None:
                online_entry_service.require_version(row, project, revision_no)
                online_entry_service.attach_staged_media(db, row, path, item, user)
            else:
                item = previous
    except online_entry_service.MediaUploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InsufficientStorageError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except online_entry_service.OnlineEntryStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_summary = "上传在线调查影像"
    request.state.audit_details = {"entry_uid": entry_uid, "media_uid": media_uid, "file_size": item["file_size"]}
    return OnlineMediaRead.model_validate({**item, "entry_revision": row.revision_no})


@router.get("/{entry_uid}/media/{media_uid}")
def download_entry_media(entry_uid: str, media_uid: str, user: EntryReader, db: DbSession, download: bool = False):
    row = require_entry(db, entry_uid)
    require_entry_access(db, row, user)
    item = next(
        (value for value in (row.media_json or []) if value.get("media_uid") == media_uid),
        None,
    )
    if item is None:
        raise HTTPException(status_code=404, detail="没有找到该调查影像。")
    if item.get("retained") and not item["package_path"].startswith("online:"):
        from urllib.parse import quote

        def stream():
            with formal_records.open_media(db, item) as source:
                while chunk := source.read(1024**2):
                    yield chunk

        disposition = "attachment" if download else "inline"
        return StreamingResponse(stream(), media_type="application/octet-stream", headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(item['original_filename'], safe='')}",
        })
    try:
        path = online_entry_service.online_media_path(item)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    media_type = mimetypes.guess_type(str(item.get("original_filename") or path.name))[0]
    return FileResponse(
        path,
        media_type=media_type or "application/octet-stream",
        filename=str(item.get("original_filename") or path.name),
        content_disposition_type="attachment" if download else "inline",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.delete("/{entry_uid}/media/{media_uid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_entry_media(
    entry_uid: str,
    media_uid: str,
    request: Request,
    user: EntryWriter,
    db: DbSession,
    revision_no: int | None = None,
):
    row = require_entry_for_update(db, entry_uid)
    _, project, _ = require_entry_access(db, row, user, write=True)
    require_owner(row, user, project)
    try:
        online_entry_service.require_version(row, project, revision_no)
        online_entry_service.remove_media(db, row, media_uid, user)
    except online_entry_service.OnlineEntryStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    request.state.audit_summary = "删除在线调查影像"
    request.state.audit_details = {"entry_uid": entry_uid, "media_uid": media_uid}
    return Response(status_code=204, headers={"X-Entry-Revision": str(row.revision_no)})


@router.put("/{entry_uid}", response_model=OnlineEntryRead)
def put_entry(
    entry_uid: str, payload: OnlineEntryUpdate, request: Request, user: EntryWriter, db: DbSession
):
    row = require_entry_for_update(db, entry_uid)
    task, project, batch = require_entry_access(db, row, user, write=True)
    require_owner(row, user, project)
    try:
        online_entry_service.require_version(row, project, payload.revision_no)
        online_entry_service.update_entry(db, row, payload, user, task, project)
    except online_entry_service.OnlineEntryStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_summary = "保存在线调查记录草稿"
    request.state.audit_details = {"entry_uid": row.entry_uid, "revision_no": row.revision_no}
    return to_read(row, task, project, batch, user)


def submit_one(db: Session, user: User, entry_uid: str, revision_no: int | None):
    row = require_entry_for_update(db, entry_uid)
    task, project, batch = require_entry_access(db, row, user, write=True)
    require_owner(row, user, project)
    try:
        online_entry_service.require_version(row, project, revision_no)
        online_entry_service.submit_entry(db, row, project, user)
    except online_entry_service.OnlineEntryStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return to_read(row, task, project, batch, user)


@router.post("/{entry_uid}/submit", response_model=OnlineEntryRead)
def submit_entry(entry_uid: str, request: Request, user: EntryWriter, db: DbSession, revision_no: int | None = None):
    result = submit_one(db, user, entry_uid, revision_no)
    request.state.audit_summary = "提交在线调查记录审核"
    request.state.audit_details = {"entry_uid": result.entry_uid, "revision_no": result.revision_no}
    return result


def batch_response(db: Session, entries, operation, request: Request, summary: str):
    outcomes = []
    for item in entries:
        try:
            result = operation(item)
            outcomes.append({"entry_uid": item.entry_uid, "ok": True, "status": result.status,
                             "review_stage": result.review_stage})
        except HTTPException as exc:
            db.rollback()
            outcomes.append({"entry_uid": item.entry_uid, "ok": False, "error": exc.detail})
    request.state.audit_summary = summary
    request.state.audit_details = {"entries": outcomes}
    return outcomes


@router.post("/batch-submit")
def batch_submit(payload: OnlineSubmitBatch, request: Request, user: EntryWriter, db: DbSession):
    return batch_response(db, payload.entries,
                          lambda item: submit_one(db, user, item.entry_uid, item.revision_no),
                          request, "分批提交在线调查记录")


def review_one(db: Session, reviewer: User, entry_uid: str, payload: OnlineEntryReview):
    row = require_entry_for_update(db, entry_uid)
    task, project, batch = require_entry_access(db, row, reviewer)
    try:
        online_entry_service.review_entry(db, row, task, project, reviewer, payload.decision, payload.notes,
                                          payload.revision_no, payload.review_stage)
    except online_entry_service.SelfReviewError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (online_entry_service.OnlineEntryStateError, IntegrityError) as exc:
        db.rollback()
        message = str(exc) if isinstance(exc, online_entry_service.OnlineEntryStateError) else "正式成果身份冲突，请核对已有记录。"
        raise HTTPException(status_code=409, detail=message) from exc
    return to_read(row, task, project, batch, reviewer)


@router.post("/batch-review")
def batch_review(payload: OnlineReviewBatch, request: Request, reviewer: EntryReviewer, db: DbSession):
    return batch_response(db, payload.entries, lambda item: review_one(db, reviewer, item.entry_uid, OnlineEntryReview(
        decision=payload.decision, notes=payload.notes, revision_no=item.revision_no, review_stage=item.review_stage,
    )), request, "批量审核在线调查记录")


@router.post("/{entry_uid}/review", response_model=OnlineEntryRead)
def review_entry(entry_uid: str, payload: OnlineEntryReview, request: Request, reviewer: EntryReviewer, db: DbSession):
    result = review_one(db, reviewer, entry_uid, payload)
    request.state.audit_summary = "在线调查记录审核"
    request.state.audit_details = {"entry_uid": result.entry_uid, "decision": payload.decision,
                                   "stage": payload.review_stage, "status": result.status}
    return result
