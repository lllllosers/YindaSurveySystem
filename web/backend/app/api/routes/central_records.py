from __future__ import annotations

import csv
from hashlib import sha256
import io
import mimetypes
from pathlib import Path
from typing import Annotated
from urllib.parse import quote
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_permission
from app.db.session import get_db
from app.models.auth import User
from app.models.central_record import CentralEngineeringAsset, CentralSurveyMedia, CentralSurveyRecord
from app.models.result_submission import ResultSubmission
from app.models.project import Project
from app.schemas.central_record import (
    CentralRecordDetail,
    CentralRecordPage,
    CentralRecordRead,
    CentralRecordSummary,
)
from app.services import access_scope, business, central_record_service, engineering_assets
from app.services.audit_service import AuditActor, record_event_safely
from app.services import online_entry_service, original_form_export, result_submission_service
from app.services.master_data_service import get_snapshot


router = APIRouter(prefix="/central-records", tags=["Central Records"])
DbSession = Annotated[Session, Depends(get_db)]
RecordReader = Annotated[User, Depends(require_permission("central_records.read"))]


def _csv_cell(value: object) -> object:
    """Prevent spreadsheet software from evaluating user-controlled formulas."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _name_maps() -> tuple[dict[str, str], dict[str, str]]:
    snapshot = get_snapshot()
    organizations = {
        item.stable_uid: item.name
        for item in [*snapshot.departments, *snapshot.offices]
    }
    canals = {item.stable_uid: item.name for item in snapshot.canals}
    return organizations, canals


def to_read(
    record: CentralSurveyRecord,
    asset: CentralEngineeringAsset,
) -> CentralRecordRead:
    organizations, canals = _name_maps()
    return CentralRecordRead(
        survey_record_uid=record.survey_record_uid,
        engineering_asset_uid=record.engineering_asset_uid,
        asset_name=asset.asset_name,
        asset_type=asset.asset_type,
        business_code=asset.business_code,
        project_uid=record.project_uid,
        survey_batch_uid=record.survey_batch_uid,
        form_code=record.form_code,
        organization_unit_uid=record.organization_unit_uid,
        organization_name=organizations.get(record.organization_unit_uid, record.organization_unit_uid),
        canal_unit_uid=record.canal_unit_uid,
        canal_name=canals.get(record.canal_unit_uid, record.canal_unit_uid),
        source_task_uid=record.source_task_uid,
        source_management_scope_uid=record.source_management_scope_uid,
        record_status=record.record_status,
        revision_no=record.revision_no,
        current_submission_uid=record.current_submission_uid,
        imported_at=record.imported_at,
        updated_at=record.updated_at,
    )


def _query(
    db: Session,
    user: User,
    *,
    project_uid: str | None,
    survey_batch_uid: str | None,
    form_code: str | None,
    organization_unit_uid: str | None,
    canal_unit_uid: str | None,
    search: str | None,
    limit: int,
    offset: int,
    engineering_asset_uid: str | None = None,
    asset_type: str | None = None,
    grade: str | None = None,
):
    if organization_unit_uid:
        access_scope.require_office(user, organization_unit_uid)
    return central_record_service.list_records(
        db,
        project_uid=project_uid,
        survey_batch_uid=survey_batch_uid,
        form_code=form_code,
        organization_unit_uid=access_scope.office_scope(user) or organization_unit_uid,
        visibility=business.central_record_filter(user, CentralSurveyRecord.project_uid),
        engineering_asset_uid=engineering_asset_uid,
        asset_type=asset_type, grade=grade,
        canal_unit_uid=canal_unit_uid,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.get("/summary", response_model=CentralRecordSummary)
def get_summary(user: RecordReader, db: DbSession):
    return central_record_service.summary(db, access_scope.office_scope(user),
                                          visibility=business.central_record_filter(user, CentralSurveyRecord.project_uid))


@router.get("/export.csv")
def export_records(
    user: RecordReader,
    db: DbSession,
    project_uid: str | None = None,
    survey_batch_uid: str | None = None,
    form_code: str | None = None,
    organization_unit_uid: str | None = None,
    canal_unit_uid: str | None = None,
    search: str | None = None,
    engineering_asset_uid: str | None = None,
    asset_type: str | None = None,
    grade: str | None = None,
):
    rows, _ = _query(
        db,
        user,
        project_uid=project_uid,
        survey_batch_uid=survey_batch_uid,
        form_code=form_code,
        organization_unit_uid=organization_unit_uid,
        canal_unit_uid=canal_unit_uid,
        search=search,
        limit=100000,
        offset=0,
        engineering_asset_uid=engineering_asset_uid,
        asset_type=asset_type, grade=grade,
    )
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "调查记录UID", "工程名称", "工程类型", "业务编号", "表单代码",
        "管理单位", "渠道", "记录状态", "版本", "来源任务UID", "成果提交UID",
    ])
    for record, asset in rows:
        item = to_read(record, asset)
        writer.writerow([_csv_cell(value) for value in [
            item.survey_record_uid, item.asset_name, item.asset_type, item.business_code,
            item.form_code, item.organization_name, item.canal_name, item.record_status,
            item.revision_no, item.source_task_uid, item.current_submission_uid,
        ]])
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="central-records.csv"'},
    )


@router.get("", response_model=CentralRecordPage)
def get_records(
    user: RecordReader,
    db: DbSession,
    project_uid: str | None = None,
    survey_batch_uid: str | None = None,
    form_code: str | None = None,
    organization_unit_uid: str | None = None,
    canal_unit_uid: str | None = None,
    search: str | None = None,
    engineering_asset_uid: str | None = None,
    asset_type: str | None = None,
    grade: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    rows, total = _query(
        db,
        user,
        project_uid=project_uid,
        survey_batch_uid=survey_batch_uid,
        form_code=form_code,
        organization_unit_uid=organization_unit_uid,
        canal_unit_uid=canal_unit_uid,
        search=search,
        limit=limit,
        offset=offset,
        engineering_asset_uid=engineering_asset_uid,
        asset_type=asset_type, grade=grade,
    )
    return CentralRecordPage(
        items=[to_read(record, asset) for record, asset in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/engineering-assets")
def list_engineering_assets(user: RecordReader, db: DbSession, search: str = Query(default="", max_length=120),
                            limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0)):
    records = select(
        CentralSurveyRecord.engineering_asset_uid, func.count().label("record_count"),
    ).where(business.central_record_filter(user, CentralSurveyRecord.project_uid),
            CentralSurveyRecord.record_status.is_distinct_from("voided"))
    if scope := access_scope.office_scope(user):
        records = records.where(CentralSurveyRecord.organization_unit_uid == scope)
    counts = records.group_by(CentralSurveyRecord.engineering_asset_uid).subquery()
    query = select(CentralEngineeringAsset, counts.c.record_count, Project.name).join(
        counts, counts.c.engineering_asset_uid == CentralEngineeringAsset.engineering_asset_uid,
    ).outerjoin(Project, Project.project_uid == CentralEngineeringAsset.project_uid)
    if search.strip():
        pattern = f"%{search.strip()}%"
        query = query.where(CentralEngineeringAsset.asset_name.ilike(pattern) |
                            CentralEngineeringAsset.business_code.ilike(pattern))
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    items = db.execute(query.order_by(CentralEngineeringAsset.updated_at.desc(), CentralEngineeringAsset.id)
                       .limit(limit).offset(offset))
    organizations, canals = _name_maps()
    return {"total": total, "items": [
        {**engineering_assets.brief(asset), "project_name": project_name, "record_count": count,
         "organization_name": organizations.get(asset.organization_unit_uid),
         "canal_name": canals.get(asset.canal_unit_uid)}
        for asset, count, project_name in items
    ]}


@router.get("/{survey_record_uid}", response_model=CentralRecordDetail)
def get_record(survey_record_uid: str, user: RecordReader, db: DbSession):
    result = central_record_service.get_record(db, survey_record_uid)
    if result is None:
        raise HTTPException(status_code=404, detail="Central record not found.")
    record, asset, inspections, media = result
    access_scope.require_office(user, record.organization_unit_uid)
    if db.scalar(select(CentralSurveyRecord.id).where(
        CentralSurveyRecord.id == record.id, business.central_record_filter(user, CentralSurveyRecord.project_uid),
    )) is None:
        raise HTTPException(status_code=404, detail="正式成果不属于当前授权范围。")
    return CentralRecordDetail(
        **to_read(record, asset).model_dump(),
        record_payload=record.payload_json,
        asset_payload=asset.payload_json,
        inspections=[item.payload_json for item in inspections],
        media=[item.payload_json for item in media],
    )


@router.get("/{survey_record_uid}/original-form.xlsx")
def export_original_form(survey_record_uid: str, user: RecordReader, db: DbSession, request: Request):
    result = central_record_service.get_record(db, survey_record_uid)
    if result is None:
        raise HTTPException(status_code=404, detail="调查记录不存在。")
    record, asset, inspections, _ = result
    access_scope.require_office(user, record.organization_unit_uid)
    if db.scalar(select(CentralSurveyRecord.id).where(
        CentralSurveyRecord.id == record.id, business.central_record_filter(user, CentralSurveyRecord.project_uid),
    )) is None:
        raise HTTPException(status_code=404, detail="正式成果不属于当前授权范围。")
    if record.record_status == "voided":
        raise HTTPException(status_code=409, detail="已作废的成果请通过历史版本查询。")
    try:
        content, filename = original_form_export.export_central_original_form(record, asset, inspections)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail="正式原表模板缺失，请联系系统管理员。") from exc
    record_event_safely(
        actor=AuditActor(user_id=user.id, user_uid=user.user_uid, username=user.username, role=user.role),
        method="GET", path=request.url.path, status_code=200,
        client_ip=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        summary="导出正式原表",
    )
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/{survey_record_uid}/media/{media_uid}")
def open_record_media(survey_record_uid: str, media_uid: str, user: RecordReader, db: DbSession):
    record = db.scalar(select(CentralSurveyRecord).where(CentralSurveyRecord.survey_record_uid == survey_record_uid))
    if record is None:
        raise HTTPException(status_code=404, detail="调查记录不存在。")
    access_scope.require_office(user, record.organization_unit_uid)
    if db.scalar(select(CentralSurveyRecord.id).where(
        CentralSurveyRecord.id == record.id, business.central_record_filter(user, CentralSurveyRecord.project_uid),
    )) is None:
        raise HTTPException(status_code=404, detail="正式成果不属于当前授权范围。")
    media = db.scalar(
        select(CentralSurveyMedia).where(
            CentralSurveyMedia.survey_record_uid == survey_record_uid,
            CentralSurveyMedia.media_uid == media_uid,
        )
    )
    if media is None:
        raise HTTPException(status_code=404, detail="没有找到该调查影像。")
    payload = media.payload_json if isinstance(media.payload_json, dict) else {}
    filename = Path(str(payload.get("original_filename") or "survey-media")).name
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"

    if media.package_path.startswith("online:"):
        item = {**payload, "storage_relative_path": media.package_path.removeprefix("online:")}
        try:
            path = online_entry_service.online_media_path(item)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=410, detail=str(exc)) from exc
        if _file_sha256(path) != media.file_sha256:
            raise HTTPException(status_code=409, detail="调查影像完整性检查未通过。")
        return FileResponse(
            path,
            media_type=media_type,
            filename=filename,
            content_disposition_type="inline",
        )

    submission = db.scalar(
        select(ResultSubmission).where(
            ResultSubmission.submission_uid == media.current_submission_uid
        )
    )
    if submission is None:
        raise HTTPException(status_code=410, detail="调查影像对应的成果归档不存在。")
    try:
        package_path = result_submission_service.submission_file_path(submission)
        with zipfile.ZipFile(package_path, "r") as archive:
            info = archive.getinfo(media.package_path)
            if info.file_size != media.file_size:
                raise HTTPException(status_code=409, detail="调查影像大小与入库记录不一致。")
    except (FileNotFoundError, KeyError, zipfile.BadZipFile) as exc:
        raise HTTPException(status_code=410, detail="调查影像归档无法读取。") from exc

    def stream_archive_member():
        with zipfile.ZipFile(package_path, "r") as archive:
            with archive.open(media.package_path, "r") as source:
                while chunk := source.read(1024 * 1024):
                    yield chunk

    headers = {
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}",
        "Content-Length": str(media.file_size),
    }
    return StreamingResponse(stream_archive_member(), media_type=media_type, headers=headers)
