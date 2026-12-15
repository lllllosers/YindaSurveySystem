from __future__ import annotations

from datetime import date, datetime
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import sqlite3
from uuid import uuid4

from fastapi import UploadFile

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.auth import User
from app.models.business import BusinessGrant
from app.models.result_submission import ResultSubmission
from app.models.online_entry import OnlineSurveyEntry
from app.services import auth_service, business, engineering_assets
from app.models.central_record import CentralEngineeringAsset
from app.models.project import Project, SurveyBatch
from app.models.survey_task import SurveyTask
from app.schemas.survey_task import SurveyTaskCreate
from app.services.master_data_service import REPOSITORY_ROOT, get_snapshot
from app.services.disk_space import require_free_space
from shared.protocol.constants import (
    CURRENT_TASK_SCHEMA_VERSION as TASK_SCHEMA_VERSION,
    SURVEY_TASK_PACKAGE_KIND as PACKAGE_KIND,
)
from shared.protocol.package import encode_json_bytes, write_package
from shared.protocol.task_package_reader import load_survey_task_package


BACKEND_ROOT = settings.file_base
TASK_STORAGE_ROOT = BACKEND_ROOT / "storage" / "tasks"
TASK_INCOMING_ROOT = BACKEND_ROOT / "storage" / "incoming_tasks"
FORM_CONTRACT_PATH = REPOSITORY_ROOT / "shared" / "forms" / "engineering_form_contract.json"
APP_VERSION = "1.2.0"
APP_VERSION_LABEL = "V1.2.0"
UPLOAD_CHUNK_SIZE = 1024 * 1024


class TaskNotFoundError(ValueError):
    pass


class TaskFileMissingError(FileNotFoundError):
    pass


class TaskStateError(ValueError):
    pass


class TaskUploadTooLargeError(ValueError):
    pass


class TaskPackageConflictError(ValueError):
    pass


def _encode_json(data: dict) -> bytes:
    return encode_json_bytes(data)


@lru_cache(maxsize=1)
def load_form_contract() -> tuple[list[dict], str, str]:
    try:
        raw = FORM_CONTRACT_PATH.read_bytes()
        document = json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("正式附表契约读取失败。") from exc
    if not isinstance(document, dict) or document.get("contract_schema_version") != "1.0":
        raise RuntimeError("正式附表契约版本不受支持。")
    items = document.get("items")
    if not isinstance(items, list) or len(items) != 14 or not all(isinstance(v, dict) for v in items):
        raise RuntimeError("正式附表契约必须完整包含附表2.1～2.14。")
    codes = [item.get("form_code") for item in items]
    if any(not isinstance(code, str) or not code for code in codes) or len(codes) != len(set(codes)):
        raise RuntimeError("正式附表契约包含无效或重复 form_code。")
    return items, str(document["form_contract_version"]), sha256(raw).hexdigest()


def _build_context(payload: SurveyTaskCreate, *, use_live_scopes: bool = True) -> dict:
    snapshot = get_snapshot()
    departments = {item.master_key: item for item in snapshot.departments}
    offices = {item.master_key: item for item in snapshot.offices}
    canals = {item.master_key: item for item in snapshot.canals}
    scopes = {item.stable_uid: item for item in snapshot.management_scopes}

    if payload.target_unit_type == "department":
        target = departments.get(payload.target_master_key)
        if target is None:
            raise ValueError("任务目标管理处不存在于当前正式主数据。")
        if target.status != "active":
            raise ValueError("已停用的管理处不能接收新调查任务。")
        department = target
        eligible_office_keys = {
            office.master_key for office in offices.values()
            if office.parent_master_key == department.master_key
            and office.status == "active"
        }
    else:
        target = offices.get(payload.target_master_key)
        if target is None:
            raise ValueError("任务目标水管所不存在于当前正式主数据。")
        if target.status != "active":
            raise ValueError("已停用的管理所不能接收新调查任务。")
        department = departments.get(target.parent_master_key)
        if department is None:
            raise RuntimeError("目标水管所缺少有效所属管理处。")
        if department.status != "active":
            raise ValueError("目标管理所所属管理处已停用。")
        eligible_office_keys = {target.master_key}

    selected = []
    for uid in (payload.selected_management_scope_uids if use_live_scopes else []):
        scope = scopes.get(uid)
        if scope is None:
            raise ValueError(f"所选分管范围不存在：{uid}。")
        if scope.organization_master_key not in eligible_office_keys:
            raise ValueError("所选分管范围不属于任务目标单位。")
        if scope.status != "active":
            raise ValueError("调查任务不能包含停用的分管范围。")
        selected.append(scope)

    reference_canal_keys: set[str] = set()
    for scope in selected:
        current = canals.get(scope.canal_master_key)
        visited: set[str] = set()
        while current is not None:
            if current.status != "active":
                raise ValueError("调查任务不能包含已停用的渠道。")
            if current.master_key in visited:
                raise RuntimeError("正式渠系层级存在循环引用。")
            visited.add(current.master_key)
            reference_canal_keys.add(current.master_key)
            current = canals.get(current.parent_master_key) if current.parent_master_key else None

    selected_owner_keys = {scope.organization_master_key for scope in selected}
    reference_offices = sorted(
        (offices[key] for key in selected_owner_keys), key=lambda item: item.sort_order
    )
    reference_canals = [
        item for item in snapshot.canals if item.master_key in reference_canal_keys
    ]
    return {
        "snapshot": snapshot,
        "department": department,
        "target": target,
        "selected_scopes": selected,
        "reference_offices": reference_offices,
        "reference_canals": reference_canals,
        "offices": offices,
        "canals": canals,
    }


def _build_documents(
    *,
    project: Project,
    batch: SurveyBatch,
    payload: SurveyTaskCreate,
    task_uid: str,
    package_uid: str,
    created_at: str,
    parent: SurveyTask | None = None,
) -> tuple[dict, dict[str, bytes], dict]:
    context = _build_context(payload, use_live_scopes=parent is None)
    snapshot = context["snapshot"]
    department = context["department"]
    target = context["target"]
    offices = context["offices"]
    canals = context["canals"]
    selected_scopes = context["selected_scopes"]
    form_items, form_version, form_hash = load_form_contract()

    organization_reference = [
        {
            "organization_uid": department.stable_uid,
            "parent_organization_uid": None,
            "name": department.name,
            "unit_type": "department",
            "business_code": department.business_code,
            "status": "active",
            "description": department.description,
            "sort_order": department.sort_order,
        }
    ]
    organization_reference.extend(
        {
            "organization_uid": office.stable_uid,
            "parent_organization_uid": department.stable_uid,
            "name": office.name,
            "unit_type": "water_office",
            "business_code": office.business_code,
            "status": "active",
            "description": office.description,
            "sort_order": office.sort_order,
        }
        for office in context["reference_offices"]
    )
    canal_reference = [
        {
            "canal_uid": canal.stable_uid,
            "parent_canal_uid": (
                canals[canal.parent_master_key].stable_uid
                if canal.parent_master_key else None
            ),
            "name": canal.name,
            "canal_level": canal.canal_level,
            "status": "active",
            "description": canal.description,
            "sort_order": canal.sort_order,
        }
        for canal in context["reference_canals"]
    ]
    scope_reference = [
        {
            "management_scope_uid": scope.stable_uid,
            "canal_uid": canals[scope.canal_master_key].stable_uid,
            "organization_unit_uid": offices[scope.organization_master_key].stable_uid,
            "range_mode": scope.range_mode,
            "start_stake_text": scope.start_stake_text,
            "start_stake_value": scope.start_stake_value,
            "end_stake_text": scope.end_stake_text,
            "end_stake_value": scope.end_stake_value,
            "sort_order": scope.sort_order,
            "status": scope.status,
            "description": scope.description,
        }
        for scope in selected_scopes
    ]
    task_document = {
        "task_schema_version": TASK_SCHEMA_VERSION,
        "task_uid": task_uid,
        "lineage": {"parent_task_uid": None, "root_task_uid": task_uid, "depth": 0},
        "task_name": payload.task_name,
        "notes": payload.notes,
        "project": {
            "project_uid": project.project_uid,
            "name": project.name,
            "short_name": project.short_name,
        },
        "survey_batch": {
            "survey_batch_uid": batch.survey_batch_uid,
            "batch_name": batch.batch_name,
            "batch_code": batch.batch_code,
            "start_date": batch.start_date.isoformat() if batch.start_date else None,
            "end_date": batch.end_date.isoformat() if batch.end_date else None,
        },
        "assignment": {
            "target_unit_type": payload.target_unit_type,
            "department_uid": department.stable_uid,
            "department_name": department.name,
            "organization_unit_uid": target.stable_uid,
            "organization_name": target.name,
        },
        "scope": {
            "selected_management_scope_uids": payload.selected_management_scope_uids,
            "selected_management_scope_count": len(payload.selected_management_scope_uids),
        },
        "created_at": created_at,
    }
    if parent is not None:
        task_document["lineage"] = {
            "parent_task_uid": parent.task_uid, "root_task_uid": parent.root_task_uid,
            "depth": parent.task_depth + 1,
        }
        previous = parent.frozen_snapshot_json
        organizations = {department.stable_uid, target.stable_uid}
        organization_reference = [entry for entry in previous["organizations"] if entry["organization_uid"] in organizations]
        frozen_scopes = [entry for entry in previous["management_scopes"]
                         if entry["management_scope_uid"] in payload.selected_management_scope_uids
                         and entry["organization_unit_uid"] == target.stable_uid]
        if len(frozen_scopes) != len(payload.selected_management_scope_uids) or len(organization_reference) != 2:
            raise ValueError("子任务单位及分管范围必须来自上级冻结任务。")
        scope_reference = [{key: value for key, value in entry.items() if key not in {"canal_name", "organization_name"}}
                           for entry in frozen_scopes]
        parent_canals = {item["canal_uid"]: item for item in previous["canals"]}
        canal_uids = set()
        for entry in scope_reference:
            uid = entry["canal_uid"]
            while uid and uid not in canal_uids:
                canal_uids.add(uid)
                uid = parent_canals[uid].get("parent_canal_uid")
        canal_reference = [item for uid, item in parent_canals.items() if uid in canal_uids]
        form_items = previous["forms"]
        form_version, form_hash = previous.get("form_contract_version", ""), previous.get("form_contract_sha256", "")
        names = {item["organization_uid"]: item["name"] for item in organization_reference}
        task_document["assignment"].update(department_name=names[department.stable_uid], organization_name=names[target.stable_uid])
    else:
        frozen_scopes = [
            {**item, "canal_name": canals[scope.canal_master_key].name,
             "organization_name": offices[scope.organization_master_key].name}
            for item, scope in zip(scope_reference, selected_scopes, strict=True)
        ]
    if payload.form_codes is not None:
        requested = set(payload.form_codes)
        if not requested <= {item["form_code"] for item in form_items}:
            raise ValueError("所选工程类型不在任务可用的调查表范围内。")
        form_items = [item for item in form_items if item["form_code"] in requested]
    payload_files = {
        "task.json": _encode_json(task_document),
        "reference/organization_units.json": _encode_json({"items": organization_reference}),
        "reference/canal_units.json": _encode_json({"items": canal_reference}),
        "reference/canal_management_scopes.json": _encode_json({"items": scope_reference}),
        "reference/forms.json": _encode_json({"items": form_items}),
    }
    manifest = {
        "package_kind": PACKAGE_KIND,
        "task_schema_version": TASK_SCHEMA_VERSION,
        "created_at": created_at,
        "app_version": APP_VERSION,
        "app_version_label": APP_VERSION_LABEL,
        "task_uid": task_uid,
        "parent_task_uid": task_document["lineage"]["parent_task_uid"],
        "root_task_uid": task_document["lineage"]["root_task_uid"],
        "task_depth": task_document["lineage"]["depth"],
        "project_uid": project.project_uid,
        "survey_batch_uid": batch.survey_batch_uid,
    }
    frozen = {
        "task": task_document,
        "organizations": organization_reference,
        "canals": canal_reference,
        "management_scopes": frozen_scopes,
        "forms": form_items,
        "master_data_version": snapshot.summary.master_data_version,
        "master_contract_sha256": snapshot.summary.contract_sha256,
        "form_contract_version": form_version,
        "form_contract_sha256": form_hash,
    }
    if parent is not None:
        for key in ("master_data_version", "master_contract_sha256"):
            frozen[key] = parent.frozen_snapshot_json.get(key, "")
    return manifest, payload_files, frozen


def _write_package(path: Path, package_uid: str, manifest: dict, payload_files: dict[str, bytes]) -> None:
    try:
        write_package(
            path,
            package_uid=package_uid,
            manifest=manifest,
            payload_files=payload_files,
        )
    except Exception:
        shutil.rmtree(path.parent, ignore_errors=True)
        raise


def resolve_assignee(
    db: Session, project: Project, target: str, unit_uid: str,
    username: str | None, user_uid: str | None = None,
) -> str | None:
    if username and username.strip():
        assignee = auth_service.get_user_by_username(db, username.strip().lower())
        if assignee is None or (user_uid and user_uid != assignee.user_uid):
            raise ValueError("指定办理账号不存在或账号身份不匹配。")
        user_uid = assignee.user_uid
    if user_uid is None:
        return None
    participants = {"department_head"} if target == "department" else {"office_head", "surveyor"}
    eligible = db.scalar(select(User.id).join(BusinessGrant, BusinessGrant.user_uid == User.user_uid).where(
        User.user_uid == user_uid, User.is_active.is_(True), User.is_approved.is_(True),
        BusinessGrant.project_id == project.id, BusinessGrant.unit_uid == unit_uid,
        BusinessGrant.role.in_(participants), BusinessGrant.revoked_at.is_(None),
    ).limit(1))
    if not project.managed or eligible is None:
        raise ValueError("指定办理人员须已取得目标单位的项目办理授权。")
    return user_uid


def prepare_task(db: Session, payload: SurveyTaskCreate, creator: User, *, lock: bool):
    project = db.scalar(select(Project).where(Project.project_uid == payload.project_uid))
    batch = db.scalar(select(SurveyBatch).where(SurveyBatch.survey_batch_uid == payload.survey_batch_uid))
    if project is None:
        raise ValueError("指定项目不存在。")
    if batch is None or batch.project_id != project.id:
        raise ValueError("指定调查批次不存在或不属于当前项目。")
    if project.status != "active" or batch.status != "active":
        raise ValueError("只能为启用项目中的进行中调查批次创建任务。")

    parent = None
    if payload.parent_task_uid:
        query = select(SurveyTask).where(SurveyTask.task_uid == payload.parent_task_uid)
        parent = db.scalar(query.with_for_update() if lock else query)
        if parent is None or parent.project_id != project.id or parent.survey_batch_id != batch.id:
            raise ValueError("上级任务不属于所选项目和批次。")
        business.require_task(db, creator, parent)
        if (parent.target_unit_type != "department" or payload.target_unit_type != "water_office"
                or parent.status not in {"issued", "downloaded", "in_progress", "result_received"}):
            raise ValueError("仅允许从办理中的管理处任务分派水管所子任务。")
    elif project.managed and payload.target_unit_type != "department":
        raise ValueError("项目任务须先向管理处下发。")
    if not project.managed and (creator.role not in {"admin", "manager"} or payload.draft or parent):
        business.forbid()
    if project.managed and not project.team_name:
        raise ValueError("请先为项目建立调查专班。")

    task_uid = uuid4().hex
    package_uid = uuid4().hex
    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    manifest, payload_files, frozen = _build_documents(
        project=project,
        batch=batch,
        payload=payload,
        task_uid=task_uid,
        package_uid=package_uid,
        created_at=created_at,
        parent=parent,
    )
    assignment = frozen["task"]["assignment"]
    role = business.roles(creator, project.id, assignment["department_uid"])
    if project.managed and not role.intersection(
        {"department_head"} if parent else {"center", "team_lead", "team_member"}
    ):
        business.forbid()
    if parent is not None and assignment["department_uid"] != parent.department_uid:
        raise ValueError("子任务目标不属于上级任务的管理处。")
    return project, batch, parent, manifest, payload_files, frozen


def asset_candidates(project: Project, parent: SurveyTask | None, frozen: dict):
    query = engineering_assets.candidates(
        project.project_uid, frozen["management_scopes"], [item["form_code"] for item in frozen["forms"]],
    )
    inherited = parent.frozen_snapshot_json.get("engineering_asset_uids") if parent else None
    if inherited is not None:
        query = query.where(CentralEngineeringAsset.engineering_asset_uid.in_(inherited))
    return query


def create_task(db: Session, payload: SurveyTaskCreate, creator: User) -> SurveyTask:
    project, batch, parent, manifest, payload_files, frozen = prepare_task(db, payload, creator, lock=True)
    task_uid, package_uid = manifest["task_uid"], uuid4().hex
    inherited = parent.frozen_snapshot_json.get("engineering_asset_uids") if parent else None
    if payload.engineering_asset_uids is not None or inherited is not None:
        if not project.managed:
            raise ValueError("已有工程分派适用于分级授权项目。")
        requested = set(payload.engineering_asset_uids or inherited or [])
        eligible = db.scalars(asset_candidates(project, parent, frozen).where(
            CentralEngineeringAsset.engineering_asset_uid.in_(requested),
        ))
        selected = {asset.engineering_asset_uid for asset in eligible}
        if not selected or (payload.engineering_asset_uids is not None and requested != selected):
            raise ValueError("所选工程不属于任务范围、工程类型或上级已分派工程。")
        frozen["engineering_asset_uids"] = sorted(selected)
    assignment = frozen["task"]["assignment"]
    assignee_uid = resolve_assignee(db, project, payload.target_unit_type, assignment["organization_unit_uid"],
                                    payload.assignee_username, payload.assignee_user_uid)
    now = datetime.now().astimezone()
    final_path = TASK_STORAGE_ROOT / f"{now.year:04d}" / f"{now.month:02d}" / task_uid / "package.ydtask"
    _write_package(final_path, package_uid, manifest, payload_files)
    file_bytes = final_path.read_bytes()
    assignment = frozen["task"]["assignment"]
    row = SurveyTask(
        task_uid=task_uid,
        package_uid=package_uid,
        project_id=project.id,
        survey_batch_id=batch.id,
        task_name=payload.task_name,
        notes=payload.notes,
        target_unit_type=payload.target_unit_type,
        department_uid=assignment["department_uid"],
        department_name=assignment["department_name"],
        organization_unit_uid=assignment["organization_unit_uid"],
        organization_name=assignment["organization_name"],
        parent_task_uid=manifest["parent_task_uid"],
        root_task_uid=manifest["root_task_uid"],
        task_depth=manifest["task_depth"],
        assignee_user_uid=assignee_uid,
        selected_scope_uids=frozen["task"]["scope"]["selected_management_scope_uids"],
        frozen_snapshot_json=frozen,
        selected_scope_count=len(frozen["management_scopes"]),
        reference_canal_count=len(frozen["canals"]),
        reference_organization_count=len(frozen["organizations"]),
        form_count=len(frozen["forms"]),
        stored_relative_path=final_path.relative_to(BACKEND_ROOT).as_posix(),
        file_sha256=sha256(file_bytes).hexdigest(),
        file_size=len(file_bytes),
        status="draft" if payload.draft else "issued",
        created_by_user_uid=creator.user_uid,
        created_by_username=creator.username,
    )
    db.add(row)
    if parent is not None and not payload.draft and parent.status in {"issued", "downloaded"}:
        parent.status = "in_progress"
    try:
        if not payload.draft:
            from app.services.collaboration import task_event

            task_event(db, row, project, "issued", "initial")
        db.commit()
    except Exception:
        db.rollback()
        shutil.rmtree(final_path.parent, ignore_errors=True)
        raise
    db.refresh(row)
    return row


def _parse_package_date(value: object) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


async def _save_task_upload(upload: UploadFile, target: Path) -> tuple[str, int]:
    digest = sha256()
    size = 0
    require_free_space(target.parent, upload.size or 0)
    with target.open("wb") as output:
        while True:
            chunk = await upload.read(UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            if size > settings.max_task_upload_bytes:
                raise TaskUploadTooLargeError("任务文件超过当前安全上限。")
            if upload.size is None:
                require_free_space(target.parent, len(chunk))
            digest.update(chunk)
            output.write(chunk)
    return digest.hexdigest(), size


async def _save_desktop_database_upload(upload: UploadFile, target: Path) -> tuple[str, int]:
    digest = sha256()
    size = 0
    require_free_space(target.parent, upload.size or 0)
    with target.open("wb") as output:
        while True:
            chunk = await upload.read(UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            if size > settings.max_desktop_database_upload_bytes:
                raise TaskUploadTooLargeError("数据库备份超过当前安全上限。")
            if upload.size is None:
                require_free_space(target.parent, len(chunk))
            digest.update(chunk)
            output.write(chunk)
    return digest.hexdigest(), size


def _task_package_reader(path: Path):
    return load_survey_task_package(path)


def _legacy_frozen_snapshot(contents, *, filename: str) -> dict:
    task = dict(contents.task)
    organizations = [dict(item) for item in contents.organizations]
    canals = [dict(item) for item in contents.canals]
    scopes = [dict(item) for item in contents.management_scopes]
    forms = [dict(item) for item in contents.forms]
    organization_names = {
        str(item.get("organization_uid") or ""): str(item.get("name") or "")
        for item in organizations
    }
    canal_names = {
        str(item.get("canal_uid") or ""): str(item.get("name") or "")
        for item in canals
    }
    for item in scopes:
        item["organization_name"] = organization_names.get(
            str(item.get("organization_unit_uid") or ""), ""
        )
        item["canal_name"] = canal_names.get(str(item.get("canal_uid") or ""), "")
    form_versions = {
        str(item.get("version_code") or "") for item in forms if item.get("version_code")
    }
    return {
        "task": task,
        "organizations": organizations,
        "canals": canals,
        "management_scopes": scopes,
        "forms": forms,
        "master_data_version": "任务下发时桌面端快照",
        "master_contract_sha256": "",
        "form_contract_version": "、".join(sorted(form_versions)) or "桌面端任务包快照",
        "form_contract_sha256": "",
        "handover": {
            "source": "desktop_existing_task",
            "original_filename": filename,
            "registered_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        },
    }


async def import_existing_task_package(
    db: Session,
    *,
    upload: UploadFile,
    importer: User,
) -> tuple[SurveyTask, bool]:
    """Register a task already issued by the production desktop system.

    The original package and every stable UID are preserved.  This gives the
    Web center the immutable issued-task evidence it needs to accept the
    corresponding historical or still-outstanding result packages.
    """
    filename = Path(upload.filename or "desktop-task.ydtask").name.strip()
    if not filename.lower().endswith(".ydtask"):
        raise ValueError("请选择由桌面端生成的调查任务文件（.ydtask）。")
    TASK_INCOMING_ROOT.mkdir(parents=True, exist_ok=True)
    incoming_uid = uuid4().hex
    temp_path = TASK_INCOMING_ROOT / f"{incoming_uid}.part"
    try:
        file_sha256, file_size = await _save_task_upload(upload, temp_path)
        try:
            contents = _task_package_reader(temp_path)
        except ValueError as exc:
            raise ValueError("任务文件检查未通过，请使用桌面端原始任务文件。") from exc

        manifest = dict(contents.manifest)
        task = dict(contents.task)
        task_uid = str(task["task_uid"])
        package_uid = str(manifest.get("package_uid") or "")
        if len(package_uid) != 32:
            raise ValueError("任务文件缺少有效的文件身份信息。")

        existing = db.scalar(select(SurveyTask).where(SurveyTask.task_uid == task_uid))
        if existing is not None:
            if db.get(Project, existing.project_id).managed:
                raise TaskPackageConflictError("该任务已属于 Web 分级授权项目。")
            if existing.file_sha256 == file_sha256:
                return existing, True
            raise TaskPackageConflictError("相同任务已经登记，但文件内容不同，请核对原始任务文件。")
        package_owner = db.scalar(select(SurveyTask).where(SurveyTask.package_uid == package_uid))
        if package_owner is not None:
            raise TaskPackageConflictError("该任务文件身份已经被其他任务占用，请核对原始文件。")

        project_doc = task.get("project") if isinstance(task.get("project"), dict) else {}
        batch_doc = task.get("survey_batch") if isinstance(task.get("survey_batch"), dict) else {}
        project_uid = str(project_doc.get("project_uid") or "")
        batch_uid = str(batch_doc.get("survey_batch_uid") or "")
        project = db.scalar(select(Project).where(Project.project_uid == project_uid).with_for_update())
        if project is not None and project.archive_json:
            raise TaskPackageConflictError("项目已结项，不能接续新任务。")
        if project is not None and project.managed:
            raise TaskPackageConflictError("历史任务请先登记到原有项目，分级授权项目的接续需另行处理。")
        if project is None:
            project = Project(
                project_uid=project_uid,
                name=str(project_doc.get("name") or "桌面端历史调查项目")[:200],
                short_name=(str(project_doc.get("short_name") or "").strip()[:100] or None),
                status="active",
            )
            db.add(project)
            db.flush()
        batch = db.scalar(select(SurveyBatch).where(SurveyBatch.survey_batch_uid == batch_uid))
        if batch is None:
            batch = SurveyBatch(
                survey_batch_uid=batch_uid,
                project_id=project.id,
                batch_name=str(batch_doc.get("batch_name") or "桌面端历史调查批次")[:200],
                batch_code=str(batch_doc.get("batch_code") or f"HISTORY-{batch_uid[:8]}")[:50],
                start_date=_parse_package_date(batch_doc.get("start_date")),
                end_date=_parse_package_date(batch_doc.get("end_date")),
                status="active",
            )
            db.add(batch)
            db.flush()
        elif batch.project_id != project.id:
            raise TaskPackageConflictError("任务文件中的项目与调查批次归属不一致。")

        frozen = _legacy_frozen_snapshot(contents, filename=filename)
        assignment = task.get("assignment") if isinstance(task.get("assignment"), dict) else {}
        scope = task.get("scope") if isinstance(task.get("scope"), dict) else {}
        lineage = task.get("lineage") if isinstance(task.get("lineage"), dict) else {}
        selected_uids = [str(value) for value in scope.get("selected_management_scope_uids", [])]
        target_type = str(assignment.get("target_unit_type") or "water_office")
        parent_task_uid = lineage.get("parent_task_uid")
        root_task_uid = str(lineage.get("root_task_uid") or task_uid)
        task_depth = int(lineage.get("depth") or 0)

        now = datetime.now().astimezone()
        final_dir = TASK_STORAGE_ROOT / "handover" / f"{now.year:04d}" / f"{now.month:02d}" / task_uid
        final_dir.mkdir(parents=True, exist_ok=False)
        final_path = final_dir / "package.ydtask"
        shutil.move(str(temp_path), str(final_path))
        row = SurveyTask(
            task_uid=task_uid,
            package_uid=package_uid,
            project_id=project.id,
            survey_batch_id=batch.id,
            task_name=str(task.get("task_name") or "桌面端历史调查任务")[:240],
            notes=(str(task.get("notes") or "").strip()[:2000] or None),
            target_unit_type=target_type,
            department_uid=str(assignment.get("department_uid") or ""),
            department_name=str(assignment.get("department_name") or ""),
            organization_unit_uid=str(assignment.get("organization_unit_uid") or ""),
            organization_name=str(assignment.get("organization_name") or ""),
            parent_task_uid=str(parent_task_uid) if parent_task_uid else None,
            root_task_uid=root_task_uid,
            task_depth=task_depth,
            selected_scope_uids=selected_uids,
            frozen_snapshot_json=frozen,
            selected_scope_count=len(selected_uids),
            reference_canal_count=len(contents.canals),
            reference_organization_count=len(contents.organizations),
            form_count=len(contents.forms),
            stored_relative_path=final_path.relative_to(BACKEND_ROOT).as_posix(),
            file_sha256=file_sha256,
            file_size=file_size,
            status="downloaded",
            download_count=1,
            first_downloaded_at=now,
            last_downloaded_at=now,
            created_by_user_uid=importer.user_uid,
            created_by_username=importer.username,
        )
        db.add(row)
        try:
            db.commit()
            db.refresh(row)
        except Exception:
            db.rollback()
            shutil.rmtree(final_dir, ignore_errors=True)
            raise
        return row, False
    finally:
        temp_path.unlink(missing_ok=True)
        await upload.close()


_HEX_UID = re.compile(r"^[0-9a-f]{32}$")
_DESKTOP_DATABASE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
_DESKTOP_HISTORY_REQUIRED_COLUMNS = {
    "id",
    "task_uid",
    "source_package_uid",
    "project_uid",
    "project_name_snapshot",
    "survey_batch_uid",
    "batch_name_snapshot",
    "batch_code_snapshot",
    "department_uid",
    "department_name_snapshot",
    "organization_unit_uid",
    "organization_name_snapshot",
    "task_name",
    "selected_scope_count",
    "task_created_at",
}
_DESKTOP_SCOPE_REQUIRED_COLUMNS = {
    "task_issue_id",
    "management_scope_uid",
    "canal_unit_uid",
    "organization_unit_uid",
    "canal_name_snapshot",
    "canal_level_snapshot",
    "range_mode",
    "sort_order",
    "source_scope_status",
}


def _desktop_table_columns(connection: sqlite3.Connection, table_name: str) -> set[str]:
    return {
        str(row["name"])
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }


def _desktop_table_rows(connection: sqlite3.Connection, table_name: str) -> list[dict]:
    if not _desktop_table_columns(connection, table_name):
        return []
    return [dict(row) for row in connection.execute(f"SELECT * FROM {table_name}").fetchall()]


def _require_desktop_uid(value: object, field_name: str) -> str:
    uid = str(value or "").strip()
    if not _HEX_UID.fullmatch(uid):
        raise ValueError(f"{field_name} 不是有效的 32 位任务身份。")
    return uid


def _desktop_organization_reference(issue: dict, scopes: list[dict], source_rows: list[dict]) -> list[dict]:
    source_by_uid = {
        str(row.get("organization_unit_uid") or ""): row
        for row in source_rows
        if row.get("organization_unit_uid")
    }
    department_uid = _require_desktop_uid(issue.get("department_uid"), "department_uid")
    target_uid = _require_desktop_uid(issue.get("organization_unit_uid"), "organization_unit_uid")
    target_type = str(issue.get("target_unit_type") or "water_office").strip()
    if target_type not in {"department", "water_office"}:
        raise ValueError("任务目标单位类型不受支持。")
    if target_type == "department" and target_uid != department_uid:
        raise ValueError("处级任务的目标单位身份与所属管理处不一致。")

    owner_uids = {
        _require_desktop_uid(row.get("organization_unit_uid"), "scope.organization_unit_uid")
        for row in scopes
    }
    if target_type == "water_office" and owner_uids != {target_uid}:
        raise ValueError("水管所任务包含了其他单位的分管范围。")

    department_source = source_by_uid.get(department_uid, {})
    result = [
        {
            "organization_uid": department_uid,
            "parent_organization_uid": None,
            "name": str(issue.get("department_name_snapshot") or "历史管理处"),
            "unit_type": "department",
            "business_code": department_source.get("business_code"),
            "status": "active",
            "description": department_source.get("description"),
            "sort_order": int(department_source.get("sort_order") or 0),
        }
    ]
    office_uids = owner_uids | ({target_uid} if target_type == "water_office" else set())
    for index, uid in enumerate(sorted(office_uids), start=1):
        source = source_by_uid.get(uid, {})
        name = (
            str(issue.get("organization_name_snapshot") or "")
            if uid == target_uid
            else str(source.get("name") or "")
        )
        result.append(
            {
                "organization_uid": uid,
                "parent_organization_uid": department_uid,
                "name": name or f"历史分管单位（{uid[:8]}）",
                "unit_type": "water_office",
                "business_code": source.get("business_code"),
                "status": "active",
                "description": source.get("description"),
                "sort_order": int(source.get("sort_order") or index),
            }
        )
    return result


def _desktop_canal_reference(scopes: list[dict], source_rows: list[dict]) -> list[dict]:
    source_by_uid = {
        str(row.get("canal_unit_uid") or ""): row
        for row in source_rows
        if row.get("canal_unit_uid")
    }
    uid_by_id = {
        row.get("id"): str(row.get("canal_unit_uid"))
        for row in source_rows
        if row.get("id") is not None and row.get("canal_unit_uid")
    }
    snapshots: dict[str, dict] = {}
    for scope in scopes:
        uid = _require_desktop_uid(scope.get("canal_unit_uid"), "scope.canal_unit_uid")
        snapshot = {
            "name": str(scope.get("canal_name_snapshot") or "").strip(),
            "canal_level": str(scope.get("canal_level_snapshot") or "").strip(),
        }
        if not snapshot["name"] or snapshot["canal_level"] not in {"01", "02", "03", "04"}:
            raise ValueError("下发历史中的渠道快照不完整。")
        if uid in snapshots and snapshots[uid] != snapshot:
            raise ValueError("同一渠道在下发历史中存在互相冲突的冻结名称或级别。")
        snapshots[uid] = snapshot

    included = set(snapshots)
    pending = list(included)
    while pending:
        row = source_by_uid.get(pending.pop())
        parent_uid = uid_by_id.get(row.get("parent_id")) if row else None
        if parent_uid and parent_uid not in included:
            included.add(parent_uid)
            pending.append(parent_uid)

    result = []
    for uid in included:
        source = source_by_uid.get(uid, {})
        parent_uid = uid_by_id.get(source.get("parent_id"))
        frozen = snapshots.get(uid, {})
        level = str(frozen.get("canal_level") or source.get("canal_level") or "04")
        if level not in {"01", "02", "03", "04"}:
            level = "04"
        result.append(
            {
                "canal_uid": uid,
                "parent_canal_uid": parent_uid if parent_uid in included else None,
                "name": str(frozen.get("name") or source.get("name") or f"历史渠道（{uid[:8]}）"),
                "canal_level": level,
                "status": "active",
                "description": source.get("description"),
                "sort_order": int(source.get("sort_order") or 0),
            }
        )
    return sorted(result, key=lambda item: (item["sort_order"], item["name"], item["canal_uid"]))


def _build_desktop_history_documents(
    issue: dict,
    scopes: list[dict],
    *,
    organization_rows: list[dict],
    canal_rows: list[dict],
    source_filename: str,
    database_sha256: str,
) -> tuple[str, str, dict, dict[str, bytes], dict]:
    task_uid = _require_desktop_uid(issue.get("task_uid"), "task_uid")
    package_uid = _require_desktop_uid(issue.get("source_package_uid"), "source_package_uid")
    project_uid = _require_desktop_uid(issue.get("project_uid"), "project_uid")
    batch_uid = _require_desktop_uid(issue.get("survey_batch_uid"), "survey_batch_uid")
    if not scopes or int(issue.get("selected_scope_count") or 0) != len(scopes):
        raise ValueError("任务下发历史中的分管范围数量不一致。")
    if any(str(item.get("source_scope_status") or "") != "active" for item in scopes):
        raise ValueError("任务下发历史包含非启用范围，无法重建原始正式任务。")

    target_type = str(issue.get("target_unit_type") or "water_office").strip()
    organizations = _desktop_organization_reference(issue, scopes, organization_rows)
    canals = _desktop_canal_reference(scopes, canal_rows)
    organization_names = {item["organization_uid"]: item["name"] for item in organizations}
    management_scopes = []
    for item in scopes:
        range_mode = str(item.get("range_mode") or "")
        if range_mode not in {"whole", "segment_known", "segment_unknown"}:
            raise ValueError("任务下发历史包含无效的分段方式。")
        management_scopes.append(
            {
                "management_scope_uid": _require_desktop_uid(
                    item.get("management_scope_uid"), "management_scope_uid"
                ),
                "canal_uid": _require_desktop_uid(item.get("canal_unit_uid"), "canal_unit_uid"),
                "organization_unit_uid": _require_desktop_uid(
                    item.get("organization_unit_uid"), "organization_unit_uid"
                ),
                "range_mode": range_mode,
                "start_stake_text": item.get("start_stake_text"),
                "start_stake_value": item.get("start_stake_value"),
                "end_stake_text": item.get("end_stake_text"),
                "end_stake_value": item.get("end_stake_value"),
                "sort_order": int(item.get("sort_order") or 0),
                "status": "active",
                "description": item.get("description"),
            }
        )
    selected_uids = [item["management_scope_uid"] for item in management_scopes]
    if len(selected_uids) != len(set(selected_uids)):
        raise ValueError("任务下发历史包含重复的分管范围身份。")

    parent_task_uid = str(issue.get("parent_task_uid") or "").strip() or None
    root_task_uid = str(issue.get("root_task_uid") or "").strip() or task_uid
    if parent_task_uid:
        _require_desktop_uid(parent_task_uid, "parent_task_uid")
    _require_desktop_uid(root_task_uid, "root_task_uid")
    task_depth = int(issue.get("task_depth") or 0)
    if task_depth < 0:
        raise ValueError("任务层级不能小于零。")

    created_at = str(issue.get("task_created_at") or issue.get("issued_at") or "").strip()
    if not created_at:
        created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    task_document = {
        "task_schema_version": TASK_SCHEMA_VERSION,
        "task_uid": task_uid,
        "lineage": {
            "parent_task_uid": parent_task_uid,
            "root_task_uid": root_task_uid,
            "depth": task_depth,
        },
        "task_name": str(issue.get("task_name") or "桌面端历史调查任务"),
        "notes": str(issue.get("notes") or "").strip() or None,
        "project": {
            "project_uid": project_uid,
            "name": str(issue.get("project_name_snapshot") or "桌面端历史调查项目"),
            "short_name": str(issue.get("project_short_name_snapshot") or "").strip() or None,
        },
        "survey_batch": {
            "survey_batch_uid": batch_uid,
            "batch_name": str(issue.get("batch_name_snapshot") or "桌面端历史调查批次"),
            "batch_code": str(issue.get("batch_code_snapshot") or f"HISTORY-{batch_uid[:8]}"),
            "start_date": issue.get("batch_start_date_snapshot"),
            "end_date": issue.get("batch_end_date_snapshot"),
        },
        "assignment": {
            "target_unit_type": target_type,
            "department_uid": str(issue.get("department_uid")),
            "department_name": str(issue.get("department_name_snapshot") or "历史管理处"),
            "organization_unit_uid": str(issue.get("organization_unit_uid")),
            "organization_name": str(issue.get("organization_name_snapshot") or "历史任务单位"),
        },
        "scope": {
            "selected_management_scope_uids": selected_uids,
            "selected_management_scope_count": len(selected_uids),
        },
        "created_at": created_at,
    }
    form_items, form_version, form_hash = load_form_contract()
    payload_files = {
        "task.json": _encode_json(task_document),
        "reference/organization_units.json": _encode_json({"items": organizations}),
        "reference/canal_units.json": _encode_json({"items": canals}),
        "reference/canal_management_scopes.json": _encode_json({"items": management_scopes}),
        "reference/forms.json": _encode_json({"items": form_items}),
    }
    manifest = {
        "package_kind": PACKAGE_KIND,
        "task_schema_version": TASK_SCHEMA_VERSION,
        "created_at": created_at,
        "app_version": str(issue.get("app_version") or APP_VERSION),
        "app_version_label": f"V{str(issue.get('app_version') or APP_VERSION).lstrip('Vv')}",
        "task_uid": task_uid,
        "parent_task_uid": parent_task_uid,
        "root_task_uid": root_task_uid,
        "task_depth": task_depth,
        "project_uid": project_uid,
        "survey_batch_uid": batch_uid,
    }
    canal_names = {item["canal_uid"]: item["name"] for item in canals}
    frozen_scopes = [
        {
            **item,
            "canal_name": canal_names.get(item["canal_uid"], ""),
            "organization_name": organization_names.get(item["organization_unit_uid"], ""),
        }
        for item in management_scopes
    ]
    frozen = {
        "task": task_document,
        "organizations": organizations,
        "canals": canals,
        "management_scopes": frozen_scopes,
        "forms": form_items,
        "master_data_version": "桌面端正式下发历史快照",
        "master_contract_sha256": "",
        "form_contract_version": form_version,
        "form_contract_sha256": form_hash,
        "handover": {
            "source": "desktop_database_handover",
            "original_filename": source_filename,
            "database_sha256": database_sha256,
            "registered_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        },
    }
    return task_uid, package_uid, manifest, payload_files, frozen


def _ensure_handover_project_batch(db: Session, issue: dict) -> tuple[Project, SurveyBatch, bool, bool]:
    project_uid = _require_desktop_uid(issue.get("project_uid"), "project_uid")
    batch_uid = _require_desktop_uid(issue.get("survey_batch_uid"), "survey_batch_uid")
    project = db.scalar(select(Project).where(Project.project_uid == project_uid).with_for_update())
    created_project = project is None
    if project is not None and project.archive_json:
        raise TaskPackageConflictError("项目已结项，不能接续新任务。")
    if project is not None and project.managed:
        raise TaskPackageConflictError("历史任务请先登记到原有项目，分级授权项目的接续需另行处理。")
    if project is None:
        project = Project(
            project_uid=project_uid,
            name=str(issue.get("project_name_snapshot") or "桌面端历史调查项目")[:200],
            short_name=(str(issue.get("project_short_name_snapshot") or "").strip()[:100] or None),
            status="active",
        )
        db.add(project)
        db.flush()

    batch = db.scalar(select(SurveyBatch).where(SurveyBatch.survey_batch_uid == batch_uid))
    created_batch = batch is None
    if batch is None:
        batch_code = str(issue.get("batch_code_snapshot") or f"HISTORY-{batch_uid[:8]}")[:50]
        code_owner = db.scalar(
            select(SurveyBatch).where(
                SurveyBatch.project_id == project.id,
                SurveyBatch.batch_code == batch_code,
            )
        )
        if code_owner is not None:
            raise TaskPackageConflictError(
                f"批次编号“{batch_code}”已由另一批次使用，请先核对项目批次。"
            )
        batch = SurveyBatch(
            survey_batch_uid=batch_uid,
            project_id=project.id,
            batch_name=str(issue.get("batch_name_snapshot") or "桌面端历史调查批次")[:200],
            batch_code=batch_code,
            start_date=_parse_package_date(issue.get("batch_start_date_snapshot")),
            end_date=_parse_package_date(issue.get("batch_end_date_snapshot")),
            status="active",
        )
        db.add(batch)
        db.flush()
    elif batch.project_id != project.id:
        raise TaskPackageConflictError("桌面下发历史中的项目与调查批次归属不一致。")
    return project, batch, created_project, created_batch


async def import_desktop_task_history_database(
    db: Session,
    *,
    upload: UploadFile,
    importer: User,
    source_units: set[str] | None = None,
) -> dict:
    """Read immutable issued-task history from a desktop SQLite backup.

    The source is opened read-only and is never migrated or modified. Drafts,
    current survey records and media are intentionally outside this handover.
    """
    filename = Path(upload.filename or "desktop-backup.db").name.strip()
    if Path(filename).suffix.lower() not in _DESKTOP_DATABASE_SUFFIXES:
        raise ValueError("请选择桌面端数据库备份文件（.db、.sqlite 或 .sqlite3）。")
    TASK_INCOMING_ROOT.mkdir(parents=True, exist_ok=True)
    temp_path = TASK_INCOMING_ROOT / f"{uuid4().hex}.sqlite.part"
    try:
        database_sha256, _ = await _save_desktop_database_upload(upload, temp_path)
        with temp_path.open("rb") as source:
            header = source.read(16)
        if header != b"SQLite format 3\x00":
            raise ValueError("所选文件不是有效的 SQLite 数据库备份。")
        try:
            connection = sqlite3.connect(
                f"{temp_path.resolve().as_uri()}?mode=ro&immutable=1",
                uri=True,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
        except sqlite3.Error as exc:
            raise ValueError("数据库备份无法以只读方式打开，请重新制作完整备份。") from exc

        try:
            issue_columns = _desktop_table_columns(connection, "survey_task_issues")
            scope_columns = _desktop_table_columns(connection, "survey_task_issue_scopes")
            if not issue_columns or not scope_columns:
                raise ValueError("该数据库没有正式任务下发历史，请改用原始 .ydtask 文件接续。")
            missing_issue = _DESKTOP_HISTORY_REQUIRED_COLUMNS - issue_columns
            missing_scope = _DESKTOP_SCOPE_REQUIRED_COLUMNS - scope_columns
            if missing_issue or missing_scope:
                raise ValueError("任务下发历史结构不完整，请先使用当前桌面端完成数据库升级。")

            issues = [dict(row) for row in connection.execute("SELECT * FROM survey_task_issues ORDER BY id")]
            if source_units is not None:
                issues = [issue for issue in issues if issue.get("organization_unit_uid") in source_units]
            scope_rows = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM survey_task_issue_scopes ORDER BY task_issue_id, sort_order, id"
                )
            ]
            scopes_by_issue: dict[int, list[dict]] = {}
            for row in scope_rows:
                scopes_by_issue.setdefault(int(row["task_issue_id"]), []).append(row)
            organization_rows = _desktop_table_rows(connection, "organization_units")
            canal_rows = _desktop_table_rows(connection, "canal_units")
        finally:
            connection.close()

        report = {
            "source_filename": filename,
            "database_sha256": database_sha256,
            "discovered_tasks": len(issues),
            "imported_tasks": 0,
            "existing_tasks": 0,
            "conflict_tasks": 0,
            "created_projects": 0,
            "created_batches": 0,
            "imported_task_uids": [],
            "issues": [],
        }
        created_project_uids: set[str] = set()
        created_batch_uids: set[str] = set()
        for issue in issues:
            label = str(issue.get("task_name") or issue.get("task_uid") or "未命名任务")
            final_dir: Path | None = None
            committing = False
            try:
                task_uid = _require_desktop_uid(issue.get("task_uid"), "task_uid")
                package_uid = _require_desktop_uid(issue.get("source_package_uid"), "source_package_uid")
                db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"desktop-task:{task_uid}"})
                existing = db.scalar(select(SurveyTask).where(SurveyTask.task_uid == task_uid))
                if existing is not None:
                    if existing.package_uid == package_uid:
                        report["existing_tasks"] += 1
                        db.commit()
                        continue
                    raise TaskPackageConflictError("相同任务身份已登记，但任务文件身份不同。")
                package_owner = db.scalar(select(SurveyTask).where(SurveyTask.package_uid == package_uid))
                if package_owner is not None:
                    raise TaskPackageConflictError("任务文件身份已由另一个任务占用。")

                task_uid, package_uid, manifest, payload_files, frozen = _build_desktop_history_documents(
                    issue,
                    scopes_by_issue.get(int(issue["id"]), []),
                    organization_rows=organization_rows,
                    canal_rows=canal_rows,
                    source_filename=filename,
                    database_sha256=database_sha256,
                )
                project, batch, created_project, created_batch = _ensure_handover_project_batch(db, issue)
                final_dir = TASK_STORAGE_ROOT / "handover-db" / task_uid
                final_path = final_dir / "package.ydtask"
                _write_package(final_path, package_uid, manifest, payload_files)
                _task_package_reader(final_path)
                file_bytes = final_path.read_bytes()
                task = frozen["task"]
                assignment = task["assignment"]
                lineage = task["lineage"]
                now = datetime.now().astimezone()
                row = SurveyTask(
                    task_uid=task_uid,
                    package_uid=package_uid,
                    project_id=project.id,
                    survey_batch_id=batch.id,
                    task_name=str(task["task_name"])[:240],
                    notes=(str(task.get("notes") or "").strip()[:2000] or None),
                    target_unit_type=str(assignment["target_unit_type"]),
                    department_uid=str(assignment["department_uid"]),
                    department_name=str(assignment["department_name"]),
                    organization_unit_uid=str(assignment["organization_unit_uid"]),
                    organization_name=str(assignment["organization_name"]),
                    parent_task_uid=lineage["parent_task_uid"],
                    root_task_uid=str(lineage["root_task_uid"]),
                    task_depth=int(lineage["depth"]),
                    selected_scope_uids=list(task["scope"]["selected_management_scope_uids"]),
                    frozen_snapshot_json=frozen,
                    selected_scope_count=len(frozen["management_scopes"]),
                    reference_canal_count=len(frozen["canals"]),
                    reference_organization_count=len(frozen["organizations"]),
                    form_count=len(frozen["forms"]),
                    stored_relative_path=final_path.relative_to(BACKEND_ROOT).as_posix(),
                    file_sha256=sha256(file_bytes).hexdigest(),
                    file_size=len(file_bytes),
                    status="downloaded",
                    download_count=1,
                    first_downloaded_at=now,
                    last_downloaded_at=now,
                    created_by_user_uid=importer.user_uid,
                    created_by_username=importer.username,
                )
                db.add(row)
                db.flush()
                committing = True
                db.commit()
                report["imported_tasks"] += 1
                report["imported_task_uids"].append(task_uid)
                if created_project:
                    created_project_uids.add(project.project_uid)
                if created_batch:
                    created_batch_uids.add(batch.survey_batch_uid)
            except Exception as exc:
                # Before commit, the task lock still excludes competing writers.
                # A commit exception may have followed a successful commit.
                if final_dir is not None and not committing:
                    shutil.rmtree(final_dir, ignore_errors=True)
                db.rollback()
                report["conflict_tasks"] += 1
                if len(report["issues"]) < 100:
                    report["issues"].append(f"{label}：{str(exc) or '无法接续'}")
        report["created_projects"] = len(created_project_uids)
        report["created_batches"] = len(created_batch_uids)
        return report
    except sqlite3.Error as exc:
        raise ValueError("数据库备份读取失败，请确认备份完整且未损坏。") from exc
    finally:
        temp_path.unlink(missing_ok=True)
        await upload.close()


def list_tasks(
    db: Session,
    *,
    project_uid: str | None = None,
    survey_batch_uid: str | None = None,
    status: str | None = None,
    source_channel: str | None = None,
    keyword: str | None = None,
    office_scope_uid: str | None = None,
    visible_task_uids=None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[tuple[SurveyTask, Project, SurveyBatch]], int, dict[str, int]]:
    context_filters = []
    if visible_task_uids is not None:
        context_filters.append(SurveyTask.task_uid.in_(visible_task_uids))
    if office_scope_uid:
        context_filters.extend((SurveyTask.target_unit_type == "water_office", SurveyTask.organization_unit_uid == office_scope_uid))
    if project_uid:
        context_filters.append(Project.project_uid == project_uid)
    if survey_batch_uid:
        context_filters.append(SurveyBatch.survey_batch_uid == survey_batch_uid)
    normalized_keyword = str(keyword or "").strip()
    if normalized_keyword:
        pattern = f"%{normalized_keyword}%"
        context_filters.append(
            or_(
                SurveyTask.task_name.ilike(pattern),
                SurveyTask.organization_name.ilike(pattern),
                SurveyTask.department_name.ilike(pattern),
                Project.name.ilike(pattern),
                SurveyBatch.batch_name.ilike(pattern),
                SurveyBatch.batch_code.ilike(pattern),
            )
        )
    handover_source = SurveyTask.frozen_snapshot_json["handover"]["source"].as_string()
    if source_channel == "desktop_handover":
        context_filters.append(
            handover_source.in_({"desktop_existing_task", "desktop_database_handover"})
        )
    elif source_channel == "web_center":
        context_filters.append(
            or_(
                handover_source.is_(None),
                ~handover_source.in_({"desktop_existing_task", "desktop_database_handover"}),
            )
        )

    filters = list(context_filters)
    if status:
        filters.append(SurveyTask.status == status)
    base = (
        select(SurveyTask, Project, SurveyBatch)
        .join(Project, Project.id == SurveyTask.project_id)
        .join(SurveyBatch, SurveyBatch.id == SurveyTask.survey_batch_id)
        .where(*filters)
    )
    count_query = (
        select(func.count()).select_from(SurveyTask)
        .join(Project, Project.id == SurveyTask.project_id)
        .join(SurveyBatch, SurveyBatch.id == SurveyTask.survey_batch_id)
        .where(*filters)
    )
    rows = list(db.execute(base.order_by(SurveyTask.created_at.desc()).limit(limit).offset(offset)).all())
    summary_rows = db.execute(
        select(SurveyTask.status, func.count(SurveyTask.id))
        .join(Project, Project.id == SurveyTask.project_id)
        .join(SurveyBatch, SurveyBatch.id == SurveyTask.survey_batch_id)
        .where(*context_filters)
        .group_by(SurveyTask.status)
    ).all()
    summary = {
        "draft": 0,
        "in_progress": 0,
        "pending_close": 0,
        "issued": 0,
        "downloaded": 0,
        "result_received": 0,
        "closed": 0,
        "cancelled": 0,
    }
    for task_status, count in summary_rows:
        if task_status in summary:
            summary[str(task_status)] = int(count)
    summary["total"] = sum(summary.values())
    return rows, int(db.scalar(count_query) or 0), summary


def get_task(db: Session, task_uid: str) -> tuple[SurveyTask, Project, SurveyBatch] | None:
    return db.execute(
        select(SurveyTask, Project, SurveyBatch)
        .join(Project, Project.id == SurveyTask.project_id)
        .join(SurveyBatch, SurveyBatch.id == SurveyTask.survey_batch_id)
        .where(SurveyTask.task_uid == task_uid)
    ).one_or_none()


def task_file_path(row: SurveyTask) -> Path:
    path = (BACKEND_ROOT / row.stored_relative_path).resolve()
    root = TASK_STORAGE_ROOT.resolve()
    if path == root or root not in path.parents:
        raise RuntimeError("任务包存储路径越界。")
    if not path.is_file():
        raise TaskFileMissingError("服务器上的任务包文件不存在。")
    if sha256(path.read_bytes()).hexdigest() != row.file_sha256:
        raise RuntimeError("服务器上的任务包完整性校验失败。")
    return path


def register_download(db: Session, row: SurveyTask, *, managed: bool = False) -> None:
    db.refresh(row, with_for_update=True)
    if row.status in {"draft", "cancelled"}:
        raise TaskStateError("当前任务不能下载。")
    now = datetime.now().astimezone()
    row.download_count += 1
    row.first_downloaded_at = row.first_downloaded_at or now
    row.last_downloaded_at = now
    if not managed and row.status == "issued":
        row.status = "downloaded"
    db.commit()


def can_reassign(row: SurveyTask, project: Project, user: User) -> bool:
    return (project.managed and row.status in {"draft", "issued", "in_progress", "result_received", "downloaded"}
            and (row.status != "draft" or row.created_by_user_uid == user.user_uid)
            and business.can_dispatch(user, row))


def task_actions(row: SurveyTask, project: Project, user: User) -> list[str]:
    if not project.managed:
        if user.role in {"admin", "manager"}:
            if row.status == "result_received":
                return ["close"]
            if row.status in {"issued", "downloaded"}:
                return ["cancel"]
        return []
    dispatch = business.can_dispatch(user, row)
    handle = business.can_handle(user, row)
    if row.status == "draft":
        return ["issue", "cancel"] if dispatch and row.created_by_user_uid == user.user_uid else []
    if row.status == "pending_close":
        return ["close", "return"] if dispatch else []
    if row.status in {"issued", "downloaded", "in_progress", "result_received"}:
        actions = []
        if handle:
            actions.append("start" if row.status in {"issued", "downloaded"} else "request_close")
        if dispatch:
            actions.append("cancel")
        return actions
    return []


def transition_task(db: Session, row: SurveyTask, project: Project, user: User, action: str) -> None:
    db.refresh(row, with_for_update=True)
    if project.archive_json:
        raise TaskStateError("项目已结项。")
    if action not in task_actions(row, project, user):
        raise TaskStateError("当前任务状态或业务授权不允许此操作。")
    if action in {"request_close", "cancel"}:
        active_child = db.scalar(select(SurveyTask.id).where(
            SurveyTask.parent_task_uid == row.task_uid,
            SurveyTask.status.not_in({"closed", "cancelled"} if action == "request_close" else {"cancelled"}),
        ).limit(1))
        if active_child is not None:
            raise TaskStateError("请先处理该任务的下级任务。")
    if action in {"request_close", "close"} and project.managed:
        own_coverage = dict(row.coverage_json or {})
        for child_coverage in db.scalars(select(SurveyTask.coverage_json).where(
            SurveyTask.parent_task_uid == row.task_uid, SurveyTask.status == "closed",
        )):
            own_coverage.update(child_coverage or {})
        if not set(row.selected_scope_uids) <= set(own_coverage):
            raise TaskStateError("仍有调查范围未确认完成或无工程。")
    if action in {"request_close", "close"} and project.managed:
        open_online = db.scalar(select(OnlineSurveyEntry.id).where(
            OnlineSurveyEntry.task_uid == row.task_uid, OnlineSurveyEntry.status != "imported",
        ).limit(1))
        open_packages = db.scalar(select(ResultSubmission.id).where(
            ResultSubmission.submission_task_uid == row.task_uid,
            ResultSubmission.status.in_({"uploaded", "inspected", "preflight_passed", "reviewing", "accepted", "conflict"}),
        ).limit(1))
        if open_online is not None or open_packages is not None:
            raise TaskStateError("该任务仍有未完成录入、审核或入库的成果，不能办结。")
    if action == "cancel" and any(db.scalar(select(model.id).where(condition).limit(1)) is not None for model, condition in (
        (OnlineSurveyEntry, OnlineSurveyEntry.task_uid == row.task_uid),
        (ResultSubmission, ResultSubmission.submission_task_uid == row.task_uid),
    )):
        raise TaskStateError("已有调查记录或成果的任务不能取消。")
    if action == "issue" and row.parent_task_uid:
        parent = db.scalar(select(SurveyTask).where(SurveyTask.task_uid == row.parent_task_uid).with_for_update())
        if parent is None or parent.status not in {"issued", "downloaded", "in_progress", "result_received"}:
            raise TaskStateError("上级任务当前不能分派。")
        if parent.status in {"issued", "downloaded"}:
            parent.status = "in_progress"
    row.status = {
        "issue": "issued", "start": "in_progress", "request_close": "pending_close",
        "close": "closed", "return": "in_progress", "cancel": "cancelled",
    }[action]
    if action in {"issue", "request_close", "close", "return"}:
        from app.services.collaboration import task_event

        task_event(db, row, project, "issued" if action == "issue" else action, datetime.now().isoformat())
    db.commit()


def safe_download_name(row: SurveyTask, batch: SurveyBatch) -> str:
    base = re.sub(r"[\\/:*?\"<>|\r\n]+", "_", f"{batch.batch_code}_{row.organization_name}_{row.task_name}")
    return f"{base[:160]}_{row.task_uid[:8]}.ydtask"
