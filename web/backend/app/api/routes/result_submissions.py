import logging
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_permission
from app.db.session import get_db
from app.models.auth import User
from app.models.project import Project, SurveyBatch
from app.models.result_submission import ResultSubmission
from app.models.survey_task import SurveyTask
from app.schemas.result_submission import (
    PackageIssueRead,
    ResultImportRead,
    ResultReviewRequest,
    ResultSubmissionPage,
    ResultSubmissionRead,
    ResultSubmissionSummary,
    WorkflowIssueRead,
)
from app.schemas.result_verification import ResultFileVerificationRead
from app.services import result_submission_service
from app.services.disk_space import InsufficientStorageError
from app.services import result_verification_service
from app.services import result_workflow_service
from app.services import access_scope, business


router = APIRouter(
    prefix="/result-submissions",
    tags=["Result Submissions"],
)
logger = logging.getLogger(__name__)
DbSession = Annotated[Session, Depends(get_db)]
ResultReader = Annotated[
    User,
    Depends(require_permission("results.read")),
]
ResultUploader = Annotated[
    User,
    Depends(require_permission("results.upload")),
]
ResultDeleter = Annotated[User, Depends(require_permission("results.upload"))]
ResultVerifier = Annotated[
    User,
    Depends(require_permission("results.verify")),
]
ResultPreflightOperator = Annotated[
    User,
    Depends(require_permission("results.preflight")),
]
ResultReviewer = Annotated[
    User,
    Depends(require_permission("results.review")),
]
ResultImporter = Annotated[
    User,
    Depends(require_permission("results.import")),
]


def locked_submission(db: Session, submission_uid: str) -> ResultSubmission:
    row = db.scalar(
        select(ResultSubmission)
        .where(ResultSubmission.submission_uid == submission_uid)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    return row


DisplayNames = tuple[
    dict[str, str],
    dict[str, str],
    dict[str, tuple[str, str]],
]


def load_display_names(
    db: Session,
    rows: list[ResultSubmission],
) -> DisplayNames:
    project_uids = {row.project_uid for row in rows if row.project_uid}
    batch_uids = {row.survey_batch_uid for row in rows if row.survey_batch_uid}
    task_uids = {row.submission_task_uid for row in rows if row.submission_task_uid}

    projects = (
        db.query(Project).filter(Project.project_uid.in_(project_uids)).all()
        if project_uids
        else []
    )
    batches = (
        db.query(SurveyBatch)
        .filter(SurveyBatch.survey_batch_uid.in_(batch_uids))
        .all()
        if batch_uids
        else []
    )
    tasks = (
        db.query(SurveyTask).filter(SurveyTask.task_uid.in_(task_uids)).all()
        if task_uids
        else []
    )
    return (
        {row.project_uid: row.name for row in projects},
        {row.survey_batch_uid: row.batch_name for row in batches},
        {
            row.task_uid: (row.task_name, row.organization_name)
            for row in tasks
        },
    )


def to_read(
    row: ResultSubmission,
    db: Session,
    display_names: DisplayNames | None = None,
) -> ResultSubmissionRead:
    issues = (
        row.inspection_issues_json
        if isinstance(row.inspection_issues_json, list)
        else []
    )
    counts = (
        row.counts_json
        if isinstance(row.counts_json, dict)
        else {}
    )
    source_task_uids = (
        row.source_task_uids
        if isinstance(row.source_task_uids, list)
        else []
    )
    preflight_issues = (
        row.preflight_issues_json
        if isinstance(row.preflight_issues_json, list)
        else []
    )
    preflight_summary = (
        row.preflight_summary_json
        if isinstance(row.preflight_summary_json, dict)
        else {}
    )
    project_names, batch_names, task_names = display_names or load_display_names(
        db,
        [row],
    )
    task_name, unit_name = task_names.get(row.submission_task_uid or "", (None, None))

    return ResultSubmissionRead(
        submission_uid=row.submission_uid,
        package_uid=row.package_uid,
        result_uid=row.result_uid,
        project_uid=row.project_uid,
        project_name=project_names.get(row.project_uid or ""),
        survey_batch_uid=row.survey_batch_uid,
        survey_batch_name=batch_names.get(row.survey_batch_uid or ""),
        original_filename=row.original_filename,
        file_sha256=row.file_sha256,
        file_size=row.file_size,
        package_format_version=row.package_format_version,
        desktop_app_version=row.desktop_app_version,
        desktop_app_version_label=row.desktop_app_version_label,
        result_name=row.result_name,
        source_task_uids=[str(v) for v in source_task_uids],
        submission_task_uid=row.submission_task_uid,
        submission_task_name=task_name,
        submission_unit_name=unit_name,
        counts=counts,
        status=row.status,
        inspection_error_count=row.inspection_error_count,
        inspection_issues=[
            PackageIssueRead(
                code=str(item.get("code", "")),
                message=str(item.get("message", "")),
                path=(
                    str(item["path"])
                    if item.get("path") is not None
                    else None
                ),
            )
            for item in issues
            if isinstance(item, dict)
        ],
        preflight_error_count=row.preflight_error_count,
        preflight_warning_count=row.preflight_warning_count,
        preflight_issues=[
            WorkflowIssueRead(
                severity=str(item.get("severity", "error")),
                code=str(item.get("code", "")),
                message=str(item.get("message", "")),
                entity_uid=str(item.get("entity_uid", "")),
            )
            for item in preflight_issues
            if isinstance(item, dict)
        ],
        preflight_summary={
            str(key): int(value)
            for key, value in preflight_summary.items()
            if isinstance(value, int)
        },
        preflight_checked_at=row.preflight_checked_at,
        review_notes=row.review_notes,
        reviewed_by_username=row.reviewed_by_username,
        reviewed_at=row.reviewed_at,
        imported_at=row.imported_at,
        storage_status=row.storage_status,
        storage_checked_at=row.storage_checked_at,
        uploader_user_uid=row.uploader_user_uid,
        uploader_username=row.uploader_username,
        uploaded_at=row.uploaded_at,
    )


@router.get("", response_model=ResultSubmissionPage)
def get_submissions(
    user: ResultReader,
    db: DbSession,
    status_filter: str | None = Query(default=None, alias="status"),
    queue: Literal["check", "review", "import", "attention"] | None = None,
    project_uid: str | None = None,
    survey_batch_uid: str | None = None,
    keyword: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=20, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    rows, total, summary = result_submission_service.list_submissions(
        db,
        status=status_filter,
        queue=queue,
        project_uid=project_uid,
        survey_batch_uid=survey_batch_uid,
        keyword=keyword,
        visibility=business.submission_filter(user),
        limit=limit,
        offset=offset,
    )
    display_names = load_display_names(db, rows)
    return ResultSubmissionPage(
        items=[to_read(row, db, display_names) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
        summary=ResultSubmissionSummary(**summary),
    )


@router.post(
    "/upload",
    response_model=ResultSubmissionRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_result(
    request: Request,
    uploader: ResultUploader,
    db: DbSession,
    file: UploadFile = File(...),
):
    try:
        row, reused = await result_submission_service.receive_submission(
            db,
            upload=file,
            uploader=uploader,
        )
    except result_submission_service.UploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InsufficientStorageError as exc:
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    except (
        result_submission_service.DuplicatePackageConflictError,
        result_submission_service.DuplicateResultError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    request.state.audit_summary = (
        "重复成果包，返回既有提交"
        if reused
        else (
            "上传调查成果并完成文件检查"
            if row.status == "inspected"
            else "上传调查成果，文件检查发现问题"
        )
    )
    request.state.audit_details = {
        "submission_uid": row.submission_uid,
        "package_uid": row.package_uid,
        "result_uid": row.result_uid,
        "status": row.status,
        "file_sha256": row.file_sha256,
        "file_size": row.file_size,
        "reused": reused,
    }

    return to_read(row, db)


@router.get(
    "/{submission_uid}",
    response_model=ResultSubmissionRead,
)
def get_submission(
    submission_uid: str,
    user: ResultReader,
    db: DbSession,
):
    row = result_submission_service.get_submission(
        db,
        submission_uid,
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Submission not found.",
        )
    access_scope.require_submission(db, user, row)
    return to_read(row, db)


@router.delete("/{submission_uid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_submission(submission_uid: str, request: Request, user: ResultDeleter, db: DbSession):
    row = locked_submission(db, submission_uid)
    access_scope.require_submission(db, user, row)
    business.require_result_operation(db, user, row, legacy_roles={"admin"})
    try:
        result_submission_service.delete_unprocessed_submission(db, row)
    except result_submission_service.SubmissionDeleteError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    request.state.audit_summary = "删除未入库的成果包"
    request.state.audit_details = {"submission_uid": submission_uid, "status": row.status}
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{submission_uid}/verify",
    response_model=ResultFileVerificationRead,
)
def verify_submission(
    submission_uid: str,
    request: Request,
    user: ResultVerifier,
    db: DbSession,
):
    row = result_submission_service.get_submission(
        db,
        submission_uid,
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Submission not found.",
        )
    access_scope.require_submission(db, user, row)
    business.require_result_operation(db, user, row, legacy_roles={"admin", "manager"})

    try:
        result = result_verification_service.verify_submission_file(
            db,
            row,
        )
    except RuntimeError as exc:
        row.storage_status = "error"
        db.commit()
        raise HTTPException(
            status_code=500,
            detail=str(exc),
        ) from exc

    request.state.audit_summary = "重新检查已上传的成果文件"
    request.state.audit_details = {
        "submission_uid": submission_uid,
        "storage_status": result["storage_status"],
    }

    return result


@router.get("/{submission_uid}/download")
def download_submission(
    submission_uid: str,
    user: ResultReader,
    db: DbSession,
):
    row = result_submission_service.get_submission(
        db,
        submission_uid,
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="Submission not found.",
        )
    access_scope.require_submission(db, user, row)

    try:
        path = result_submission_service.submission_file_path(row)
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=410,
            detail=str(exc),
        ) from exc

    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=row.original_filename,
    )


@router.post(
    "/{submission_uid}/preflight",
    response_model=ResultSubmissionRead,
)
def preflight_submission(
    submission_uid: str,
    request: Request,
    user: ResultPreflightOperator,
    db: DbSession,
):
    row = locked_submission(db, submission_uid)
    access_scope.require_submission(db, user, row)
    business.require_result_operation(db, user, row, legacy_roles={"admin", "manager", "reviewer"})
    try:
        path = result_submission_service.submission_file_path(row)
        result_workflow_service.run_preflight(db, row, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except result_workflow_service.WorkflowStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    request.state.audit_summary = "核对成果任务范围和业务内容"
    request.state.audit_details = {
        "submission_uid": row.submission_uid,
        "submission_task_uid": row.submission_task_uid,
        "status": row.status,
        "errors": row.preflight_error_count,
        "warnings": row.preflight_warning_count,
    }
    return to_read(row, db)


@router.post(
    "/{submission_uid}/review",
    response_model=ResultSubmissionRead,
)
def review_submission(
    submission_uid: str,
    payload: ResultReviewRequest,
    request: Request,
    reviewer: ResultReviewer,
    db: DbSession,
):
    row = locked_submission(db, submission_uid)
    access_scope.require_submission(db, reviewer, row)
    business.require_result_operation(db, reviewer, row, legacy_roles={"admin", "manager", "reviewer"})
    try:
        result_workflow_service.review_submission(
            db,
            row,
            decision=payload.decision,
            notes=payload.notes,
            reviewer=reviewer,
        )
    except result_workflow_service.SelfReviewError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, result_workflow_service.WorkflowStateError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    request.state.audit_summary = (
        "审核接收调查成果" if payload.decision == "accepted" else "审核退回调查成果"
    )
    request.state.audit_details = {
        "submission_uid": row.submission_uid,
        "decision": payload.decision,
        "reviewer": reviewer.username,
    }
    return to_read(row, db)


@router.post(
    "/{submission_uid}/import",
    response_model=ResultImportRead,
)
def import_submission(
    submission_uid: str,
    request: Request,
    user: ResultImporter,
    db: DbSession,
):
    row = locked_submission(db, submission_uid)
    access_scope.require_submission(db, user, row)
    business.require_result_operation(db, user, row, legacy_roles={"admin", "manager"})
    try:
        path = result_submission_service.submission_file_path(row)
        counts = result_workflow_service.import_submission(db, row, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except result_workflow_service.WorkflowStateError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        logger.exception("Formal result import failed: %s", submission_uid)
        raise HTTPException(
            status_code=500,
            detail="成果入库处理发生异常，请刷新页面确认最终状态。如未完成，请联系管理员检查服务日志。",
        ) from None

    request.state.audit_summary = "调查成果正式入库"
    request.state.audit_details = {
        "submission_uid": row.submission_uid,
        **counts,
    }
    return ResultImportRead(
        submission_uid=row.submission_uid,
        status=row.status,
        **counts,
    )
