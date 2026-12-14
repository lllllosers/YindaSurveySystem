from collections import Counter
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import sqlite3
from typing import Annotated, Literal
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_permission
from app.core.config import settings
from app.db.session import get_db
from app.models.auth import User
from app.models.central_record import CentralEngineeringAsset
from app.models.delivery import HandoverRecord, HandoverRun
from app.models.project import Project
from app.services import handover, survey_task_service
from app.services.disk_space import InsufficientStorageError, require_free_space


router = APIRouter(prefix="/handover", tags=["Desktop handover"])
Operator = Annotated[User, Depends(require_permission("handover.manage"))]
Db = Annotated[Session, Depends(get_db)]


class Resolution(BaseModel):
    record_ids: list[int] = Field(min_length=1, max_length=100)
    action: Literal["formal", "draft"]
    notes: str = Field(min_length=1, max_length=2000)
    assignee: str | None = Field(default=None, max_length=80)


class EnableProject(BaseModel):
    project_uid: str = Field(min_length=32, max_length=32)
    team_name: str = Field(min_length=1, max_length=160, pattern=r"\S")


async def save_upload(upload, path, limit):
    size = 0
    checksum = sha256()
    with path.open("xb") as output:
        while chunk := await upload.read(handover.CHUNK):
            size += len(chunk)
            if size > limit:
                raise HTTPException(413, "文件超过当前上传上限。")
            require_free_space(path.parent, len(chunk))
            output.write(chunk)
            checksum.update(chunk)
    return checksum.hexdigest()


def file_digest(path):
    checksum = sha256()
    with path.open("rb") as source:
        while chunk := source.read(handover.CHUNK):
            checksum.update(chunk)
    return checksum.hexdigest()


def brief(run):
    return {"uid": run.uid, "unit_uid": run.unit_uid, "filename": run.filename, "status": run.status,
            "summary": run.summary_json, "created_at": run.created_at}


@router.get("")
def list_runs(_: Operator, db: Db, offset: int = Query(0, ge=0)):
    return [brief(run) for run in db.scalars(select(HandoverRun).order_by(HandoverRun.created_at.desc()).offset(offset).limit(50))]


@router.post("/preflight")
async def preflight(request: Request, user: Operator, db: Db, unit_uid: str = Form(...),
                    database: UploadFile = File(...), attachments: UploadFile | None = File(None)):
    run_uid = uuid4().hex
    folder = handover.ROOT / run_uid
    folder.mkdir(parents=True, exist_ok=False)
    source = folder / "desktop.db"
    media = folder / "attachments.zip"
    try:
        db_sha = await save_upload(database, source, settings.max_desktop_database_upload_bytes)
        media_sha = await save_upload(attachments, media, settings.max_media_upload_bytes) if attachments else None
        tables = handover.read_database(source)
        units = handover.source_units(tables, unit_uid)
        counts = Counter(new=0, duplicate=0, conflict=0, missing=0, failed=0)
        issues = []
        with (ZipFile(media) if attachments else nullcontext()) as archive:
            for fingerprint, snapshot in handover.inspect(tables, unit_uid, archive):
                uid = snapshot["record"]["survey_record_uid"]
                already_registered = db.scalar(select(HandoverRecord).where(
                    HandoverRecord.source_uid == (uid if handover.UID.fullmatch(uid) else fingerprint[:32]),
                    HandoverRecord.source_sha256 == fingerprint,
                ))
                warning = handover.record_conflict(db, snapshot)
                if already_registered and (not already_registered.snapshot_json["missing_media"] or snapshot["missing_media"]):
                    counts["duplicate"] += 1
                elif snapshot["errors"]:
                    counts["failed"] += 1
                elif snapshot["missing_media"]:
                    counts["missing"] += 1
                elif warning:
                    counts["conflict"] += 1
                else:
                    counts["new"] += 1
                if len(issues) < 100 and (snapshot["errors"] or snapshot["missing_media"] or warning):
                    issues.append({"uid": uid, "errors": snapshot["errors"], "missing_media": snapshot["missing_media"],
                                   "conflict": warning})
        unit_uids = [row.get("organization_unit_uid") for row in units.values()]
        run = HandoverRun(
            uid=run_uid, unit_uid=unit_uid, filename=Path(database.filename or "desktop.db").name[:255],
            database_sha256=db_sha, media_sha256=media_sha, actor_uid=user.user_uid, status="preview",
            summary_json={**counts, "preflight_issues": issues, "unit_uids": unit_uids, "projects": len(tables["projects"]),
                          "batches": len(tables["survey_batches"]), "scopes": len(tables["canal_management_scopes"]),
                          "tasks": sum(row.get("organization_unit_uid") in unit_uids for row in tables["survey_task_issues"]),
                          "workspaces": sum(row.get("organization_unit_id") in units for row in tables["survey_task_workspaces"])},
        )
        db.add(run)
        db.commit()
    except (ValueError, TypeError, KeyError, sqlite3.Error, BadZipFile, InsufficientStorageError, HTTPException) as exc:
        source.unlink(missing_ok=True)
        media.unlink(missing_ok=True)
        folder.rmdir()
        if isinstance(exc, HTTPException):
            raise
        if isinstance(exc, InsufficientStorageError):
            raise HTTPException(507, "接续空间不足。") from exc
        raise HTTPException(400, str(exc)) from exc
    request.state.audit_summary = "历史资料接续预检"
    request.state.audit_details = {"run_uid": run_uid, "unit_uid": unit_uid, "counts": dict(counts)}
    return brief(run)


def get_run(db, uid, *, lock=False):
    query = select(HandoverRun).where(HandoverRun.uid == uid)
    run = db.scalar(query.with_for_update() if lock else query)
    if not run:
        raise HTTPException(404, "未找到接续批次。")
    return run


@router.get("/{uid}")
def details(uid: str, _: Operator, db: Db, offset: int = Query(0, ge=0)):
    run = get_run(db, uid)
    rows = db.scalars(select(HandoverRecord).where(HandoverRecord.run_uid == uid).order_by(HandoverRecord.id)
                      .offset(offset).limit(100))
    return {**brief(run), "items": [{
        "id": row.id, "uid": row.source_uid, "stage": row.stage, "action": row.action_json,
        "name": row.snapshot_json["asset"].get("asset_name"),
        "project_uid": row.snapshot_json["record"]["project_uid"],
        "revision": row.snapshot_json["record"]["revision_no"],
        "errors": row.snapshot_json["errors"], "missing_media": row.snapshot_json["missing_media"],
        "suspected_assets": row.snapshot_json.get("suspected_assets", []),
        "receipt_count": len(row.snapshot_json["desktop_receipts"]),
    } for row in rows]}


@router.get("/{uid}/source-index")
def source_index(uid: str, _: Operator, db: Db):
    run = get_run(db, uid)
    tables = handover.read_database(handover.ROOT / uid / "desktop.db")
    units = handover.source_units(tables, run.unit_uid)
    records = [record for record in tables["survey_records"] if record.get("organization_unit_id") in units]
    projects = {record["project_id"] for record in records}
    batches = {record["survey_batch_id"] for record in records}
    canals = {record["canal_unit_id"] for record in records}
    scopes = [row for row in tables["canal_management_scopes"] if row.get("organization_unit_id") in units]
    canals.update(row.get("canal_unit_id") for row in scopes)
    return {"projects": [row for row in tables["projects"] if row["id"] in projects],
            "batches": [row for row in tables["survey_batches"] if row["id"] in batches],
            "organizations": list(units.values()), "canals": [row for row in tables["canal_units"] if row["id"] in canals],
            "management_scopes": scopes}


@router.post("/{uid}/confirm")
async def confirm(uid: str, request: Request, user: Operator, db: Db):
    run = get_run(db, uid, lock=True)
    if run.status != "preview":
        return brief(run)
    folder = handover.ROOT / run.uid
    source = folder / "desktop.db"
    archive = folder / "attachments.zip"
    if (not source.is_file() or file_digest(source) != run.database_sha256
            or (run.media_sha256 and (not archive.is_file() or file_digest(archive) != run.media_sha256))):
        raise HTTPException(409, "接续原件缺失或与预检时的 SHA-256 不一致。")
    counts = Counter(new=0, duplicate=0, conflict=0, missing=0, failed=0)
    tables = handover.read_database(source)
    if not run.summary_json.get("records_registered"):
        register_candidates(db, run, tables, archive, counts)
        run.summary_json = {**run.summary_json, **counts, "records_registered": True}
        db.commit()
    # Each task importer can commit independently. Keep this batch retryable
    # until both stages finish, with the candidate counts kept from the first pass.
    if run.summary_json.get("tasks") and "task_result" not in run.summary_json:
        unit_uids = set(run.summary_json["unit_uids"])
        with source.open("rb") as file:
            try:
                report = await survey_task_service.import_desktop_task_history_database(
                    db, upload=UploadFile(file, filename="desktop.db"), importer=user, source_units=unit_uids,
                )
            except ValueError as exc:
                report = {"issues": [str(exc)]}
        run.summary_json = {**run.summary_json, "task_result": report}
        db.commit()
    if run.summary_json.get("workspaces") and "workspace_result" not in run.summary_json:
        result = await import_workspaces(db, run, tables, folder, archive, user)
        run.summary_json = {**run.summary_json, "workspace_result": result}
    run.status = "confirmed"
    db.commit()
    request.state.audit_summary = "确认接续候选及历史任务"
    request.state.audit_details = {"run_uid": uid, "counts": {key: run.summary_json[key] for key in counts}}
    return brief(run)


def register_candidates(db, run, tables, archive, counts):
    # Serialize candidate identity decisions so repeated source batches cannot
    # create duplicate candidates, including simultaneous uploads.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('desktop-intake'))"))
    with (ZipFile(archive) if archive.exists() else nullcontext()) as media:
        for fingerprint, snapshot in handover.inspect(tables, run.unit_uid, media):
            record = snapshot["record"]
            source_uid = record["survey_record_uid"]
            if not handover.UID.fullmatch(source_uid):
                snapshot["original_record_uid"] = source_uid
                source_uid = fingerprint[:32]
            identical = db.scalar(select(HandoverRecord).where(
                HandoverRecord.source_uid == source_uid, HandoverRecord.source_sha256 == fingerprint,
            ))
            if identical and (not identical.snapshot_json["missing_media"] or snapshot["missing_media"]):
                counts["duplicate"] += 1
                continue
            if warning := handover.record_conflict(db, snapshot):
                snapshot["errors"].append(warning)
                counts["conflict"] += 1
            elif snapshot["errors"]:
                counts["failed"] += 1
            elif snapshot["missing_media"]:
                counts["missing"] += 1
            else:
                counts["new"] += 1
            name = snapshot["asset"].get("asset_name")
            if name:
                snapshot["suspected_assets"] = list(db.scalars(select(CentralEngineeringAsset.engineering_asset_uid).where(
                    CentralEngineeringAsset.project_uid == record["project_uid"],
                    CentralEngineeringAsset.asset_name == name,
                    CentralEngineeringAsset.engineering_asset_uid != record["engineering_asset_uid"],
                ).limit(10)))
            if identical:
                identical.run_uid = run.uid
                identical.snapshot_json = snapshot
            else:
                db.add(HandoverRecord(run_uid=run.uid, source_uid=source_uid, source_sha256=fingerprint,
                                      stage=snapshot["stage"], snapshot_json=snapshot))
            db.flush()


async def import_workspaces(db, run, tables, folder, archive, user):
    workspace_result = Counter(imported=0, missing=0, failed=0)
    problems = []
    units = handover.source_units(tables, run.unit_uid)
    with (ZipFile(archive) if archive.exists() else nullcontext()) as package_zip:
        members = handover.safe_archive_members(package_zip) if package_zip else {}
        for workspace in tables["survey_task_workspaces"]:
            if workspace["organization_unit_id"] not in units:
                continue
            relative = str(workspace.get("managed_package_relative_path") or "").replace("\\", "/")
            member = members.get(relative)
            if member is None:
                workspace_result["missing"] += 1
                problems.append(f"{workspace['task_uid']}：缺少原始任务包")
                continue
            temp = folder / f"{uuid4().hex}.ydtask"
            try:
                if member.file_size > settings.max_task_upload_bytes:
                    raise ValueError("原始任务包超过容量上限。")
                require_free_space(folder, member.file_size)
                checksum = sha256()
                with package_zip.open(member) as source_file, temp.open("xb") as output:
                    while chunk := source_file.read(handover.CHUNK):
                        checksum.update(chunk)
                        output.write(chunk)
                if checksum.hexdigest() != workspace.get("source_package_sha256"):
                    raise ValueError("原始任务包校验失败。")
                parsed = survey_task_service._task_package_reader(temp)
                if (parsed.task.get("task_uid") != workspace["task_uid"] or
                        parsed.task.get("assignment", {}).get("organization_unit_uid")
                        != units[workspace["organization_unit_id"]].get("organization_unit_uid")):
                    raise ValueError("任务包身份或来源单位不一致。")
                with temp.open("rb") as file:
                    await survey_task_service.import_existing_task_package(
                        db, upload=UploadFile(file, filename="workspace.ydtask"), importer=user,
                    )
                workspace_result["imported"] += 1
            except (ValueError, OSError, BadZipFile) as exc:
                workspace_result["failed"] += 1
                problems.append(f"{workspace['task_uid']}：{exc}")
            finally:
                temp.unlink(missing_ok=True)
    return {**workspace_result, "issues": problems}


@router.post("/{uid}/enable-project")
def enable_project(uid: str, payload: EnableProject, request: Request, user: Operator, db: Db):
    run = get_run(db, uid)
    project = db.scalar(select(Project).where(Project.project_uid == payload.project_uid).with_for_update())
    rows = db.scalars(select(HandoverRecord).where(HandoverRecord.run_uid == uid))
    if (run.status != "confirmed" or project is None or project.archive_json or not any(
        item.snapshot_json["record"]["project_uid"] == payload.project_uid and not item.snapshot_json["errors"] for item in rows
    )):
        raise HTTPException(409, "该项目未在当前接续批次登记，或已结项。")
    if not project.managed:
        project.managed = True
        project.team_name = payload.team_name.strip()
        db.commit()
    request.state.audit_summary = "启用历史项目分级办理"
    request.state.audit_details = {"run_uid": uid, "project_uid": project.project_uid, "operator": user.user_uid}
    return {"project_uid": project.project_uid, "team_name": project.team_name}


@router.post("/{uid}/resolve")
def resolve(uid: str, payload: Resolution, request: Request, user: Operator, db: Db):
    if get_run(db, uid).status != "confirmed":
        raise HTTPException(409, "请先完成接续批次登记。")
    if not payload.notes.strip():
        raise HTTPException(400, "请填写接续依据。")
    assignee = user
    if payload.action == "draft":
        assignee = db.scalar(select(User).where(User.username == payload.assignee, User.is_active.is_(True)))
        if assignee is None:
            raise HTTPException(400, "请指定具有原任务权限的有效账号。")
    results = []
    for item_id in dict.fromkeys(payload.record_ids):
        try:
            item = db.scalar(select(HandoverRecord).where(HandoverRecord.id == item_id,
                                                      HandoverRecord.run_uid == uid).with_for_update())
            if item is None:
                raise ValueError("该记录不属于当前接续批次。")
            handover.apply_record(db, item, assignee, payload.action, payload.notes.strip())
            db.commit()
            results.append({"id": item_id, "ok": True})
        except (ValueError, HTTPException, IntegrityError, OSError, BadZipFile) as exc:
            db.rollback()
            message = exc.detail if isinstance(exc, HTTPException) else str(exc) if isinstance(exc, ValueError) else "写入冲突或源文件无法读取。"
            results.append({"id": item_id, "ok": False, "detail": message})
    request.state.audit_summary = "确认历史成果或移交在办调查"
    request.state.audit_details = {"run_uid": uid, "action": payload.action, "notes": payload.notes, "results": results}
    return results
