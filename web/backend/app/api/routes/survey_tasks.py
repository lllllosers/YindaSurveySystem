from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app.api.dependencies.auth import require_permission
from app.db.session import get_db
from app.models.auth import User
from app.models.central_record import CentralEngineeringAsset
from app.models.project import Project, SurveyBatch
from app.models.survey_task import SurveyTask
from app.schemas.survey_task import (
    DesktopDatabaseHandoverRead,
    FrozenScopeRead,
    SurveyTaskCreate,
    TaskAction,
    TaskAssigneeUpdate,
    SurveyTaskDetail,
    SurveyTaskPage,
    SurveyTaskRead,
    SurveyTaskSummary,
)
from app.services import survey_task_service
from app.services import business, engineering_assets
from app.services.auth_service import get_user_by_uid
from app.services.disk_space import InsufficientStorageError


router = APIRouter(prefix="/survey-tasks", tags=["Survey Tasks"])
DbSession = Annotated[Session, Depends(get_db)]
TaskReader = Annotated[User, Depends(require_permission("tasks.read"))]
TaskWriter = Annotated[User, Depends(require_permission("tasks.write"))]
TaskDownloader = Annotated[User, Depends(require_permission("tasks.download"))]
TaskAdministrator = Annotated[User, Depends(require_permission("*"))]
LegacyTaskWriter = Annotated[User, Depends(require_permission("tasks.import_legacy"))]
TaskActor = Annotated[User, Depends(require_permission("tasks.read"))]


def to_read(row: SurveyTask, project: Project, batch: SurveyBatch, user: User) -> SurveyTaskRead:
    frozen = row.frozen_snapshot_json if isinstance(row.frozen_snapshot_json, dict) else {}
    handover = frozen.get("handover") if isinstance(frozen.get("handover"), dict) else {}
    return SurveyTaskRead(
        task_uid=row.task_uid,
        package_uid=row.package_uid,
        project_uid=project.project_uid,
        project_name=project.name,
        survey_batch_uid=batch.survey_batch_uid,
        batch_name=batch.batch_name,
        batch_code=batch.batch_code,
        task_name=row.task_name,
        notes=row.notes,
        target_unit_type=row.target_unit_type,
        department_uid=row.department_uid,
        department_name=row.department_name,
        organization_unit_uid=row.organization_unit_uid,
        organization_name=row.organization_name,
        parent_task_uid=row.parent_task_uid,
        root_task_uid=row.root_task_uid,
        task_depth=row.task_depth,
        managed=project.managed,
        assignee_user_uid=row.assignee_user_uid,
        can_split=(project.managed and row.target_unit_type == "department"
                   and row.status in {"issued", "downloaded", "in_progress", "result_received"}
                   and business.can_handle(user, row)),
        can_reassign=survey_task_service.can_reassign(row, project, user),
        can_handle=(project.managed and row.target_unit_type == "water_office" and business.can_handle(user, row)),
        actions=survey_task_service.task_actions(row, project, user),
        selected_scope_count=row.selected_scope_count,
        reference_canal_count=row.reference_canal_count,
        reference_organization_count=row.reference_organization_count,
        form_count=row.form_count,
        file_sha256=row.file_sha256,
        file_size=row.file_size,
        status=row.status,
        download_count=row.download_count,
        first_downloaded_at=row.first_downloaded_at,
        last_downloaded_at=row.last_downloaded_at,
        created_by_username=row.created_by_username,
        created_at=row.created_at,
        source_channel=(
            "desktop_handover"
            if handover.get("source")
            in {"desktop_existing_task", "desktop_database_handover"}
            else "web_center"
        ),
        source_filename=(
            str(handover.get("original_filename"))
            if handover.get("original_filename")
            else None
        ),
    )


def require_task(db: Session, task_uid: str) -> tuple[SurveyTask, Project, SurveyBatch]:
    result = survey_task_service.get_task(db, task_uid)
    if result is None:
        raise HTTPException(status_code=404, detail="Survey task not found.")
    return result


@router.get("", response_model=SurveyTaskPage)
def get_tasks(
    user: TaskReader,
    db: DbSession,
    project_uid: str | None = None,
    survey_batch_uid: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    source_channel: str | None = None,
    keyword: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    if source_channel not in {None, "web_center", "desktop_handover"}:
        raise HTTPException(status_code=422, detail="任务来源筛选条件无效。")
    rows, total, summary = survey_task_service.list_tasks(
        db,
        project_uid=project_uid,
        survey_batch_uid=survey_batch_uid,
        status=status_filter,
        source_channel=source_channel,
        keyword=keyword,
        visible_task_uids=business.visible_task_uids(user),
        limit=limit,
        offset=offset,
    )
    return SurveyTaskPage(
        items=[to_read(row, project, batch, user) for row, project, batch in rows],
        total=total,
        limit=limit,
        offset=offset,
        summary=SurveyTaskSummary(**summary),
    )


@router.post("", response_model=SurveyTaskDetail, status_code=status.HTTP_201_CREATED)
def post_task(payload: SurveyTaskCreate, request: Request, creator: TaskWriter, db: DbSession):
    try:
        row = survey_task_service.create_task(db, payload, creator)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    project = db.get(Project, row.project_id)
    batch = db.get(SurveyBatch, row.survey_batch_id)
    assert project is not None and batch is not None
    request.state.audit_summary = "保存调查任务草稿" if payload.draft else "新建并下发调查任务"
    request.state.audit_details = {
        "task_uid": row.task_uid,
        "package_uid": row.package_uid,
        "target_unit_type": row.target_unit_type,
        "organization_name": row.organization_name,
        "selected_scope_count": row.selected_scope_count,
    }
    return to_detail(row, project, batch, creator)


@router.post("/handover-desktop-database", response_model=DesktopDatabaseHandoverRead)
async def handover_desktop_database(
    request: Request,
    importer: TaskAdministrator,
    db: DbSession,
    file: UploadFile = File(...),
):
    try:
        report = await survey_task_service.import_desktop_task_history_database(
            db, upload=file, importer=importer
        )
    except survey_task_service.TaskUploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InsufficientStorageError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_summary = "从桌面中心库接续正式下发任务"
    request.state.audit_details = {
        "source_filename": report["source_filename"],
        "database_sha256": report["database_sha256"],
        "discovered_tasks": report["discovered_tasks"],
        "imported_tasks": report["imported_tasks"],
        "existing_tasks": report["existing_tasks"],
        "conflict_tasks": report["conflict_tasks"],
    }
    return report


@router.post("/import-existing", response_model=SurveyTaskDetail, status_code=status.HTTP_201_CREATED)
async def import_existing_task(
    request: Request,
    importer: LegacyTaskWriter,
    db: DbSession,
    file: UploadFile = File(...),
):
    try:
        row, reused = await survey_task_service.import_existing_task_package(
            db, upload=file, importer=importer
        )
    except survey_task_service.TaskUploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InsufficientStorageError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except survey_task_service.TaskPackageConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    project = db.get(Project, row.project_id)
    batch = db.get(SurveyBatch, row.survey_batch_id)
    assert project is not None and batch is not None
    request.state.audit_summary = "重复登记既有桌面任务" if reused else "接续既有桌面调查任务"
    request.state.audit_details = {
        "task_uid": row.task_uid,
        "package_uid": row.package_uid,
        "source_filename": Path(file.filename or "").name,
        "reused": reused,
    }
    return to_detail(row, project, batch, importer)


def to_detail(row: SurveyTask, project: Project, batch: SurveyBatch, user: User) -> SurveyTaskDetail:
    base = to_read(row, project, batch, user).model_dump()
    frozen = row.frozen_snapshot_json if isinstance(row.frozen_snapshot_json, dict) else {}
    scopes = frozen.get("management_scopes")
    if not isinstance(scopes, list):
        scopes = []
    assignee = get_user_by_uid(object_session(row), row.assignee_user_uid) if row.assignee_user_uid else None
    return SurveyTaskDetail(
        **base,
        coverage=row.coverage_json or {},
        can_confirm_scope=project.managed and not project.archive_json and business.can_handle(user, row)
        and row.status in {"issued", "downloaded", "in_progress", "result_received"},
        assignee_username=assignee.username if assignee else None,
        selected_management_scope_uids=[str(v) for v in row.selected_scope_uids],
        form_codes=[item["form_code"] for item in frozen.get("forms", [])],
        engineering_asset_uids=frozen.get("engineering_asset_uids"),
        frozen_scopes=[FrozenScopeRead.model_validate(item) for item in scopes],
        master_data_version=str(frozen.get("master_data_version", "")),
        master_contract_sha256=str(frozen.get("master_contract_sha256", "")),
        form_contract_version=str(frozen.get("form_contract_version", "")),
    )


@router.get("/{task_uid}", response_model=SurveyTaskDetail)
def get_task(task_uid: str, user: TaskReader, db: DbSession):
    row, project, batch = require_task(db, task_uid)
    business.require_task(db, user, row)
    return to_detail(row, project, batch, user)


@router.post("/engineering-candidates")
def preview_engineering_assets(payload: SurveyTaskCreate, user: TaskWriter, db: DbSession,
                               search: str = Query(default="", max_length=120)):
    try:
        project, _, parent, _, _, frozen = survey_task_service.prepare_task(db, payload, user, lock=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not project.managed:
        business.forbid()
    query = survey_task_service.asset_candidates(project, parent, frozen)
    if search.strip():
        pattern = f"%{search.strip()}%"
        query = query.where(CentralEngineeringAsset.asset_name.ilike(pattern) |
                            CentralEngineeringAsset.business_code.ilike(pattern))
    return [engineering_assets.brief(item) for item in db.scalars(
        query.order_by(CentralEngineeringAsset.asset_name, CentralEngineeringAsset.id).limit(100)
    )]


@router.get("/{task_uid}/engineering-assets")
def get_task_engineering_assets(
    task_uid: str, user: TaskReader, db: DbSession,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    scope_uid: str | None = None,
    form_code: str | None = None,
    search: str = Query(default="", max_length=120),
):
    """List existing engineering identities eligible for this task."""
    row, project, _ = require_task(db, task_uid)
    business.require_task(db, user, row)
    allowed = business.can_dispatch(user, row) or business.can_handle(user, row) or user.role == "admin"
    if (project.managed and not allowed) or (not project.managed and user.role not in {"admin", "manager"}):
        business.forbid()
    frozen = row.frozen_snapshot_json
    scopes = [item for item in frozen["management_scopes"] if scope_uid is None or item["management_scope_uid"] == scope_uid]
    forms = [item["form_code"] for item in frozen["forms"] if form_code is None or item["form_code"] == form_code]
    query = engineering_assets.candidates(project.project_uid, scopes, forms)
    assigned = frozen.get("engineering_asset_uids")
    if assigned is not None:
        query = query.where(CentralEngineeringAsset.engineering_asset_uid.in_(assigned))
    if search.strip():
        pattern = f"%{search.strip()}%"
        query = query.where(CentralEngineeringAsset.asset_name.ilike(pattern) |
                            CentralEngineeringAsset.business_code.ilike(pattern))
    return [engineering_assets.brief(item) for item in db.scalars(
        query.order_by(CentralEngineeringAsset.asset_name, CentralEngineeringAsset.id).offset(offset).limit(limit)
    )]


@router.get("/{task_uid}/download")
def download_task(task_uid: str, request: Request, user: TaskDownloader, db: DbSession):
    row, project, batch = require_task(db, task_uid)
    business.require_task(db, user, row, download=True)
    if row.status == "cancelled":
        raise HTTPException(status_code=409, detail="Cancelled task cannot be downloaded.")
    try:
        path = survey_task_service.task_file_path(row)
    except survey_task_service.TaskFileMissingError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        survey_task_service.register_download(db, row, managed=project.managed)
    except survey_task_service.TaskStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    request.state.audit_summary = "下载调查任务文件"
    request.state.audit_details = {"task_uid": task_uid, "download_count": row.download_count}
    return FileResponse(
        path,
        media_type="application/zip",
        filename=survey_task_service.safe_download_name(row, batch),
    )


@router.patch("/{task_uid}/assignee", response_model=SurveyTaskDetail)
def update_assignee(task_uid: str, payload: TaskAssigneeUpdate, request: Request, user: TaskActor, db: DbSession):
    row, project, batch = require_task(db, task_uid)
    business.require_task(db, user, row)
    db.refresh(row, with_for_update=True)
    if not survey_task_service.can_reassign(row, project, user):
        business.forbid()
    previous = row.assignee_user_uid
    try:
        row.assignee_user_uid = survey_task_service.resolve_assignee(
            db, project, row.target_unit_type, row.organization_unit_uid, payload.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row.assignee_user_uid != previous and row.status != "draft":
        from datetime import datetime
        from app.services.collaboration import task_event

        task_event(db, row, project, "reassigned", datetime.now().isoformat())
    db.commit()
    request.state.audit_summary = "调整任务指定办理人员"
    request.state.audit_details = {"task_uid": task_uid, "previous_user_uid": previous,
                                   "assignee_user_uid": row.assignee_user_uid}
    return to_detail(row, project, batch, user)


@router.post("/{task_uid}/{action}", response_model=SurveyTaskRead)
def update_task_status(task_uid: str, action: TaskAction, request: Request, user: TaskActor, db: DbSession):
    row, project, batch = require_task(db, task_uid)
    business.require_task(db, user, row)
    if not project.managed and action == "cancel" and user.role not in {"admin", "manager"}:
        business.forbid()
    try:
        survey_task_service.transition_task(db, row, project, user, action)
    except survey_task_service.TaskStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    request.state.audit_summary = "更新调查任务状态"
    request.state.audit_details = {"task_uid": task_uid, "action": action, "status": row.status}
    return to_read(row, project, batch, user)
