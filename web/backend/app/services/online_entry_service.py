from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
import shutil
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import UploadFile
from app.core.config import settings
from app.services.disk_space import require_free_space

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.auth import User
from app.services import business
from app.models.central_record import CentralEngineeringAsset, CentralInspectionResult, CentralSurveyMedia, CentralSurveyRecord
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project, SurveyBatch
from app.models.survey_task import SurveyTask
from app.schemas.online_entry import OnlineEntryPayload, OnlineEntryUpdate
from app.services.master_data_service import REPOSITORY_ROOT


BACKEND_ROOT = settings.file_base
ONLINE_MEDIA_ROOT = BACKEND_ROOT / "storage" / "online_media"
MEDIA_CHUNK_SIZE = 1024 * 1024
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
from shared.forms.engineering.registry import (
    get_engineering_form_definition,
    get_engineering_form_definitions,
)


class OnlineEntryStateError(ValueError):
    pass


class SelfReviewError(PermissionError):
    pass


class MediaUploadTooLargeError(ValueError):
    pass


def form_definitions() -> list[dict]:
    result = []
    for definition in get_engineering_form_definitions():
        result.append({
            "form_code": definition.form_code,
            "form_number": definition.form_number,
            "form_name": definition.form_name,
            "asset_type": definition.asset_type,
            "asset_name_field": definition.asset_name_field,
            "fields": [
                {
                    "key": field.key,
                    "label": field.label,
                    "display_label": field.display_label,
                    "input_type": field.input_type,
                    "required": field.required,
                    "unit": field.unit,
                    "placeholder": field.placeholder,
                    "maximum": field.maximum,
                    "choices": list(field.choices or ()),
                }
                for field in definition.fields
            ],
            "sections": [
                {
                    "title": section.title,
                    "rows": [
                        {
                            "field_keys": list(row.field_keys),
                            "label": row.label,
                            "separator": row.separator,
                        }
                        for row in section.rows
                    ],
                }
                for section in definition.sections
            ],
            "evaluation_items": [dict(item) for item in definition.evaluation_items],
            "grade_options": list(definition.grade_options),
            "evaluation_title": definition.evaluation_title,
            "evaluation_note": definition.evaluation_note,
            "conclusion_title": definition.conclusion_title,
        })
    return result


def _task_context(db: Session, task_uid: str, scope_uid: str, form_code: str, *, lock: bool = False):
    query = (
        select(SurveyTask, Project, SurveyBatch)
        .join(Project, Project.id == SurveyTask.project_id)
        .join(SurveyBatch, SurveyBatch.id == SurveyTask.survey_batch_id)
        .where(SurveyTask.task_uid == task_uid)
    )
    result = db.execute(query.with_for_update(of=SurveyTask) if lock else query).one_or_none()
    if result is None:
        raise ValueError("所选调查任务不存在。")
    task, project, batch = result
    if task.status in {"draft", "pending_close", "cancelled", "closed"}:
        raise ValueError("该调查任务已结束，不能继续录入。")
    frozen = task.frozen_snapshot_json if isinstance(task.frozen_snapshot_json, dict) else {}
    scopes = frozen.get("management_scopes") if isinstance(frozen.get("management_scopes"), list) else []
    scope = next((item for item in scopes if item.get("management_scope_uid") == scope_uid), None)
    if scope is None:
        raise ValueError("所选调查范围不属于该任务。")
    allowed_forms = {
        str(item.get("form_code"))
        for item in frozen.get("forms", [])
        if isinstance(item, dict)
    }
    definition = get_engineering_form_definition(form_code)
    if definition is None or form_code not in allowed_forms:
        raise ValueError("所选调查表不属于该任务。")
    return task, project, batch, scope, definition


def _asset_name(definition, form_data: dict) -> str | None:
    value = form_data.get(definition.asset_name_field)
    text = str(value).strip() if value is not None else ""
    return text[:300] or None


def create_entry(db: Session, payload: OnlineEntryPayload, creator: User) -> OnlineSurveyEntry:
    task, project, batch, scope, definition = _task_context(
        db, payload.task_uid, payload.management_scope_uid, payload.form_code, lock=True
    )
    business.require_task(db, creator, task)
    if project.managed and (task.target_unit_type != "water_office" or not business.can_handle(creator, task)):
        business.forbid()
    if not project.managed and creator.role not in {"admin", "manager"}:
        business.forbid()
    if project.managed and task.status in {"issued", "downloaded"}:
        task.status = "in_progress"
    row = OnlineSurveyEntry(
        task_uid=task.task_uid,
        project_uid=project.project_uid,
        survey_batch_uid=batch.survey_batch_uid,
        management_scope_uid=str(scope["management_scope_uid"]),
        organization_unit_uid=str(scope["organization_unit_uid"]),
        organization_name=str(scope.get("organization_name") or task.organization_name),
        canal_unit_uid=str(scope["canal_uid"]),
        canal_name=str(scope.get("canal_name") or ""),
        form_code=definition.form_code,
        form_name=definition.form_name,
        asset_name=_asset_name(definition, payload.form_data),
        form_data_json=payload.form_data,
        evaluations_json=payload.evaluations,
        conclusion_json=payload.conclusion,
        media_json=[],
        created_by_user_uid=creator.user_uid,
        created_by_username=creator.username,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def online_media_path(item: dict) -> Path:
    relative = str(item.get("storage_relative_path") or "")
    path = (BACKEND_ROOT / relative).resolve()
    root = ONLINE_MEDIA_ROOT.resolve()
    if path == root or root not in path.parents:
        raise RuntimeError("调查影像存储路径越界。")
    if not path.is_file():
        raise FileNotFoundError("调查影像文件不存在。")
    return path


async def add_media(
    db: Session,
    row: OnlineSurveyEntry,
    *,
    upload: UploadFile,
    media_role: str,
    part_name: str | None,
    notes: str | None,
) -> dict:
    if row.status not in {"draft", "rejected"}:
        raise OnlineEntryStateError("调查记录已提交，不能再添加影像。")
    filename = Path(upload.filename or "media").name.strip()
    suffix = Path(filename).suffix.lower()
    if suffix in PHOTO_EXTENSIONS:
        media_kind = "photo"
    elif suffix in VIDEO_EXTENSIONS:
        media_kind = "video"
    else:
        raise ValueError("仅支持常用照片和视频文件。")
    media_uid = uuid4().hex
    final_dir = ONLINE_MEDIA_ROOT / row.entry_uid / media_uid
    final_dir.mkdir(parents=True, exist_ok=False)
    final_path = final_dir / f"media{suffix}"
    digest = sha256()
    size = 0
    try:
        require_free_space(final_dir, upload.size or 0)
        with final_path.open("wb") as output:
            while True:
                chunk = await upload.read(MEDIA_CHUNK_SIZE)
                if not chunk:
                    break
                size += len(chunk)
                if size > settings.max_media_upload_bytes:
                    raise MediaUploadTooLargeError("单个影像文件超过当前安全上限。")
                if upload.size is None:
                    require_free_space(final_dir, len(chunk))
                digest.update(chunk)
                output.write(chunk)
        if size == 0:
            raise ValueError("影像文件为空，请重新选择。")
        item = {
            "media_uid": media_uid,
            "original_filename": filename[:255],
            "media_kind": media_kind,
            "media_role": (media_role.strip() or "现场记录")[:80],
            "part_name": (part_name.strip()[:160] or None) if part_name else None,
            "notes": (notes.strip()[:500] or None) if notes else None,
            "file_size": size,
            "file_sha256": digest.hexdigest(),
            "storage_relative_path": final_path.relative_to(BACKEND_ROOT).as_posix(),
            "uploaded_at": datetime.now().astimezone().isoformat(),
        }
        row.media_json = [*(row.media_json or []), item]
        db.commit()
        db.refresh(row)
        return item
    except Exception:
        db.rollback()
        shutil.rmtree(final_dir, ignore_errors=True)
        raise
    finally:
        await upload.close()


def remove_media(db: Session, row: OnlineSurveyEntry, media_uid: str) -> None:
    if row.status not in {"draft", "rejected"}:
        raise OnlineEntryStateError("调查记录已提交，不能删除影像。")
    items = list(row.media_json or [])
    item = next((value for value in items if value.get("media_uid") == media_uid), None)
    if item is None:
        raise ValueError("没有找到该调查影像。")
    path = online_media_path(item)
    row.media_json = [value for value in items if value.get("media_uid") != media_uid]
    db.commit()
    shutil.rmtree(path.parent, ignore_errors=True)


def delete_draft(db: Session, row: OnlineSurveyEntry) -> None:
    if row.status != "draft":
        raise OnlineEntryStateError("只有从未提交审核的草稿可以删除；已提交记录需保留审核历史。")
    media_dir = (ONLINE_MEDIA_ROOT / row.entry_uid).resolve()
    if media_dir.parent != ONLINE_MEDIA_ROOT.resolve():
        raise RuntimeError("草稿影像目录越界，拒绝删除。")
    db.delete(row)
    db.commit()
    if media_dir.exists():
        shutil.rmtree(media_dir)


def update_entry(db: Session, row: OnlineSurveyEntry, payload: OnlineEntryUpdate) -> OnlineSurveyEntry:
    if row.status not in {"draft", "rejected"}:
        raise OnlineEntryStateError("该记录已经提交，不能再修改。")
    definition = get_engineering_form_definition(row.form_code)
    if definition is None:
        raise RuntimeError("调查表定义不存在。")
    next_asset_name = _asset_name(definition, payload.form_data)
    if (
        row.status == "draft"
        and row.form_data_json == payload.form_data
        and row.evaluations_json == payload.evaluations
        and row.conclusion_json == payload.conclusion
        and row.asset_name == next_asset_name
    ):
        return row
    row.form_data_json = payload.form_data
    row.evaluations_json = payload.evaluations
    row.conclusion_json = payload.conclusion
    row.asset_name = next_asset_name
    row.status = "draft"
    row.review_notes = None
    row.revision_no += 1
    db.commit()
    db.refresh(row)
    return row


def validate_for_submit(db: Session, row: OnlineSurveyEntry) -> list[str]:
    definition = get_engineering_form_definition(row.form_code)
    if definition is None:
        return ["调查表定义不存在"]
    data = row.form_data_json if isinstance(row.form_data_json, dict) else {}
    errors = []
    for field in definition.fields:
        value = data.get(field.key)
        if field.required and (value is None or str(value).strip() == ""):
            errors.append(f"请填写“{field.display_label}”")
            continue
        if value is None or str(value).strip() == "":
            continue
        if field.input_type == "choice" and str(value) not in (field.choices or ()):
            errors.append(f"“{field.display_label}”的选项无效")
        elif field.input_type == "month":
            try:
                datetime.strptime(str(value), "%Y-%m")
            except ValueError:
                errors.append(f"“{field.display_label}”的月份无效")
        elif field.input_type in {"decimal", "signed_decimal", "integer"}:
            try:
                number = Decimal(str(value))
                if field.input_type == "integer" and number != number.to_integral_value():
                    errors.append(f"“{field.display_label}”应填写整数")
                if field.maximum is not None and number > field.maximum:
                    errors.append(f"“{field.display_label}”不能大于{field.maximum}")
            except InvalidOperation:
                errors.append(f"“{field.display_label}”应填写数字")
    evaluations = row.evaluations_json if isinstance(row.evaluations_json, list) else []
    grade_by_code = {
        str(item.get("item_code")): str(item.get("grade") or "")
        for item in evaluations if isinstance(item, dict)
    }
    for item in definition.evaluation_items:
        if grade_by_code.get(str(item["item_code"])) not in definition.grade_options:
            errors.append(f"请完成“{item['item_name']}”的评价")
    conclusion = row.conclusion_json if isinstance(row.conclusion_json, dict) else {}
    if not str(conclusion.get("survey_date") or "").strip():
        errors.append("请选择调查日期")
    if str(conclusion.get("overall_grade") or "") not in definition.grade_options:
        errors.append("请选择总体评价")
    if not str(conclusion.get("surveyor_signatures") or "").strip():
        errors.append("请填写调查人员")
    if not str(conclusion.get("survey_comment") or "").strip():
        errors.append("请填写调查意见与建议")
    asset_name = str(row.asset_name or "").strip()
    if asset_name:
        other_entry = db.scalar(
            select(OnlineSurveyEntry).where(
                OnlineSurveyEntry.entry_uid != row.entry_uid,
                OnlineSurveyEntry.project_uid == row.project_uid,
                OnlineSurveyEntry.form_code == row.form_code,
                OnlineSurveyEntry.management_scope_uid == row.management_scope_uid,
                func.lower(OnlineSurveyEntry.asset_name) == asset_name.lower(),
                OnlineSurveyEntry.status.in_(("submitted", "accepted", "imported")),
            )
        )
        if other_entry is not None:
            errors.append("同一任务范围内已有同名调查对象，请先核对，避免重复录入")
        central_asset = db.scalar(
            select(CentralEngineeringAsset).where(
                CentralEngineeringAsset.project_uid == row.project_uid,
                CentralEngineeringAsset.asset_type == definition.asset_type,
                CentralEngineeringAsset.organization_unit_uid == row.organization_unit_uid,
                CentralEngineeringAsset.canal_unit_uid == row.canal_unit_uid,
                func.lower(CentralEngineeringAsset.asset_name) == asset_name.lower(),
            )
        )
        if central_asset is not None:
            errors.append("正式成果库中已有同名调查对象，请不要重复新建；如需修订，应从原记录发起")
    return errors


def submit_entry(db: Session, row: OnlineSurveyEntry) -> OnlineSurveyEntry:
    if row.status not in {"draft", "rejected"}:
        raise OnlineEntryStateError("只有草稿或退回记录可以提交。")
    errors = validate_for_submit(db, row)
    if errors:
        raise ValueError("；".join(errors[:8]))
    row.status = "submitted"
    row.submitted_at = datetime.now().astimezone()
    row.review_notes = None
    db.commit()
    db.refresh(row)
    return row


def list_entries(
    db: Session, *, status: str | None, task_uid: str | None, creator_uid: str | None,
    limit: int, offset: int, office_scope_uid: str | None = None, visible_task_uids=None,
) -> tuple[list[tuple[OnlineSurveyEntry, SurveyTask, Project, SurveyBatch]], int]:
    base = (
        select(OnlineSurveyEntry, SurveyTask, Project, SurveyBatch)
        .select_from(OnlineSurveyEntry)
        .join(SurveyTask, SurveyTask.task_uid == OnlineSurveyEntry.task_uid)
        .join(Project, Project.project_uid == OnlineSurveyEntry.project_uid)
        .join(SurveyBatch, SurveyBatch.survey_batch_uid == OnlineSurveyEntry.survey_batch_uid)
    )
    count_stmt = select(func.count()).select_from(OnlineSurveyEntry)
    for condition in (
        OnlineSurveyEntry.task_uid.in_(visible_task_uids) if visible_task_uids is not None else None,
        OnlineSurveyEntry.status == status if status else None,
        OnlineSurveyEntry.task_uid == task_uid if task_uid else None,
        OnlineSurveyEntry.created_by_user_uid == creator_uid if creator_uid else None,
        OnlineSurveyEntry.organization_unit_uid == office_scope_uid if office_scope_uid else None,
    ):
        if condition is not None:
            base = base.where(condition)
            count_stmt = count_stmt.where(condition)
    rows = db.execute(
        base.order_by(OnlineSurveyEntry.updated_at.desc()).offset(offset).limit(limit)
    ).all()
    return list(rows), int(db.scalar(count_stmt) or 0)


def get_entry(db: Session, entry_uid: str) -> OnlineSurveyEntry | None:
    return db.scalar(select(OnlineSurveyEntry).where(OnlineSurveyEntry.entry_uid == entry_uid))


def _hash(payload: dict) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).hexdigest()


def accept_and_import(db: Session, row: OnlineSurveyEntry, reviewer: User, notes: str | None) -> None:
    if reviewer.role != "admin" and row.created_by_user_uid == reviewer.user_uid:
        raise SelfReviewError("不能审核本人录入的调查记录。")
    if row.status != "submitted":
        raise OnlineEntryStateError("只有待审核记录可以审核。")
    definition = get_engineering_form_definition(row.form_code)
    if definition is None:
        raise RuntimeError("调查表定义不存在。")
    now = datetime.now().astimezone()
    asset_uid = uuid5(NAMESPACE_URL, f"yinda:web-entry:asset:{row.entry_uid}").hex
    record_uid = uuid5(NAMESPACE_URL, f"yinda:web-entry:record:{row.entry_uid}").hex
    business_code = f"WEB-{now:%Y%m%d}-{row.entry_uid[:8].upper()}"
    asset_payload = {
        "engineering_asset_uid": asset_uid,
        "project_uid": row.project_uid,
        "asset_name": row.asset_name,
        "asset_type": definition.asset_type,
        "organization_unit_uid": row.organization_unit_uid,
        "canal_unit_uid": row.canal_unit_uid,
        "business_code": business_code,
        "first_survey_batch_uid": row.survey_batch_uid,
        "status": "active",
        "notes": "Web端在线补录",
        "created_at": row.created_at.isoformat(),
        "updated_at": now.isoformat(),
        "revision_no": row.revision_no,
    }
    conclusion = row.conclusion_json if isinstance(row.conclusion_json, dict) else {}
    record_payload = {
        "survey_record_uid": record_uid,
        "source_task_uid": row.task_uid,
        "source_management_scope_uid": row.management_scope_uid,
        "project_uid": row.project_uid,
        "survey_batch_uid": row.survey_batch_uid,
        "form": {
            "form_code": definition.form_code,
            "form_number": definition.form_number,
            "form_name": definition.form_name,
            "asset_type": definition.asset_type,
            "version_code": "WEB-1",
            "version_name": "Web端在线录入版",
        },
        "record_type": "engineering",
        "organization_unit_uid": row.organization_unit_uid,
        "canal_unit_uid": row.canal_unit_uid,
        "engineering_asset_uid": asset_uid,
        "business_code": business_code,
        "survey_date": conclusion.get("survey_date"),
        "overall_grade": conclusion.get("overall_grade"),
        "survey_comment": conclusion.get("survey_comment"),
        "surveyor_signatures": conclusion.get("surveyor_signatures"),
        "water_office_manager_signature": conclusion.get("water_office_manager_signature"),
        "engineering_section_chief_signature": conclusion.get("engineering_section_chief_signature"),
        "department_head_signature": conclusion.get("department_head_signature"),
        "record_status": "completed",
        "record_data": row.form_data_json,
        "source_channel": "web_online_entry",
        "created_at": row.created_at.isoformat(),
        "updated_at": now.isoformat(),
        "revision_no": row.revision_no,
    }
    asset = CentralEngineeringAsset(
        engineering_asset_uid=asset_uid, project_uid=row.project_uid,
        asset_name=row.asset_name, asset_type=definition.asset_type,
        organization_unit_uid=row.organization_unit_uid, canal_unit_uid=row.canal_unit_uid,
        business_code=business_code, revision_no=row.revision_no,
        content_sha256=_hash(asset_payload), payload_json=asset_payload,
        current_submission_uid=row.entry_uid,
    )
    record = CentralSurveyRecord(
        survey_record_uid=record_uid, engineering_asset_uid=asset_uid,
        project_uid=row.project_uid, survey_batch_uid=row.survey_batch_uid,
        form_code=row.form_code, organization_unit_uid=row.organization_unit_uid,
        canal_unit_uid=row.canal_unit_uid, source_task_uid=row.task_uid,
        source_management_scope_uid=row.management_scope_uid, record_status="completed",
        revision_no=row.revision_no, content_sha256=_hash(record_payload),
        payload_json=record_payload, current_submission_uid=row.entry_uid, imported_at=now,
    )
    db.add_all([asset, record])
    for item in row.evaluations_json:
        payload = {
            "survey_record_uid": record_uid,
            "item_code": item.get("item_code"),
            "category": item.get("category"),
            "item_name": item.get("item_name"),
            "grade": item.get("grade"),
            "description": item.get("description"),
            "remark": item.get("remark"),
            "updated_at": now.isoformat(),
        }
        db.add(CentralInspectionResult(
            survey_record_uid=record_uid,
            item_code=str(item.get("item_code")),
            payload_json=payload,
            current_submission_uid=row.entry_uid,
        ))
    for item in row.media_json or []:
        payload = {
            key: value for key, value in item.items() if key != "storage_relative_path"
        }
        payload.update({
            "survey_record_uid": record_uid,
            "source_channel": "web_online_entry",
        })
        db.add(CentralSurveyMedia(
            media_uid=str(item["media_uid"]),
            survey_record_uid=record_uid,
            package_path=f"online:{item['storage_relative_path']}",
            file_sha256=str(item["file_sha256"]),
            file_size=int(item["file_size"]),
            payload_json=payload,
            current_submission_uid=row.entry_uid,
        ))
    row.status = "imported"
    row.review_notes = notes
    row.reviewed_by_user_uid = reviewer.user_uid
    row.reviewed_by_username = reviewer.username
    row.reviewed_at = now
    row.imported_at = now
    db.commit()


def reject_entry(db: Session, row: OnlineSurveyEntry, reviewer: User, notes: str) -> None:
    if reviewer.role != "admin" and row.created_by_user_uid == reviewer.user_uid:
        raise SelfReviewError("不能审核本人录入的调查记录。")
    if row.status != "submitted":
        raise OnlineEntryStateError("只有待审核记录可以审核。")
    row.status = "rejected"
    row.review_notes = notes
    row.reviewed_by_user_uid = reviewer.user_uid
    row.reviewed_by_username = reviewer.username
    row.reviewed_at = datetime.now().astimezone()
    db.commit()
