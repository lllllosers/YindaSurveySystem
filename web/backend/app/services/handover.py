"""Read Desktop V1.2.2 backups into a reviewable, non-overwriting intake."""

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
from uuid import uuid4
from zipfile import ZipFile

from sqlalchemy import delete, select, text

from app.core.config import settings
from app.models.central_record import CentralEngineeringAsset, CentralInspectionResult, CentralSurveyMedia, CentralSurveyRecord
from app.models.delivery import HandoverRecord
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project, SurveyBatch
from app.models.survey_task import SurveyTask
from app.services import formal_records, online_entry_service as online
from app.services.disk_space import require_free_space
from shared.forms.engineering.registry import get_engineering_form_definition


ROOT = settings.storage_dir / "desktop_handover"
CHUNK = 1024 * 1024
UID = re.compile(r"^[0-9a-fA-F]{32}$")
CONCLUSION = ("survey_date", "overall_grade", "survey_comment", "surveyor_signatures",
              "water_office_manager_signature", "engineering_section_chief_signature", "department_head_signature")
TABLES = (
    "projects", "survey_batches", "organization_units", "canal_units", "canal_management_scopes",
    "survey_task_issues", "survey_task_issue_scopes", "survey_task_workspaces", "survey_task_workspace_scopes",
    "engineering_assets", "survey_records", "form_versions", "form_definitions", "inspection_results", "survey_media",
    "survey_result_imports", "survey_result_import_record_changes",
)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def read_database(path: Path):
    with path.open("rb") as source:
        if source.read(16) != b"SQLite format 3\x00":
            raise ValueError("请选择 Desktop SQLite 数据库备份。")
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.row_factory = sqlite3.Row
        names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"projects", "survey_batches", "organization_units", "survey_records"} <= names:
            raise ValueError("缺少 Desktop 项目、批次、组织或调查记录表。")
        return {name: [dict(row) for row in connection.execute(f'SELECT * FROM "{name}" ORDER BY id')]
                if name in names else [] for name in TABLES}
    finally:
        connection.close()


def safe_archive_members(archive: ZipFile):
    members = {}
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        parts = PurePosixPath(name).parts
        if not parts or name.startswith("/") or any(":" in p or p == ".." for p in parts):
            raise ValueError("关联文件 ZIP 含有不安全的文件路径。")
        normalized = PurePosixPath(*parts).as_posix().removeprefix("local_data/")
        if normalized in members:
            raise ValueError("关联文件 ZIP 含有重名路径。")
        members[normalized] = info
    return members


def media_source(archive, members, item, target=None):
    path = str(item.get("stored_relative_path") or "").replace("\\", "/")
    info = members.get(path)
    expected = item.get("file_size")
    if not info or not isinstance(expected, int) or expected < 0 or info.file_size != expected:
        return False
    if expected > settings.max_media_upload_bytes:
        return False
    checksum = sha256()
    output = None
    try:
        if target:
            target.parent.mkdir(parents=True, exist_ok=True)
            require_free_space(target.parent, expected)
            output = target.open("xb")
        with archive.open(info) as source:
            while chunk := source.read(CHUNK):
                checksum.update(chunk)
                if output:
                    output.write(chunk)
        return checksum.hexdigest() == item.get("file_sha256")
    finally:
        if output:
            output.close()


def source_units(tables, unit_uid: str):
    org = {item["id"]: item for item in tables["organization_units"]}
    root = next((key for key, item in org.items() if item.get("organization_unit_uid") == unit_uid), None)
    if root is None:
        raise ValueError("所选来源单位的稳定 UID 不在备份内。")
    allowed = {root, *(key for key, item in org.items() if item.get("parent_id") == root)}
    return {key: org[key] for key in allowed}


def inspect(tables, unit_uid, archive=None):
    organizations = source_units(tables, unit_uid)
    members = safe_archive_members(archive) if archive else {}
    index = {table: {item["id"]: item for item in rows} for table, rows in tables.items()}
    evaluations = defaultdict(list)
    media = defaultdict(list)
    received = defaultdict(list)
    for item in tables["inspection_results"]:
        evaluations[item["survey_record_id"]].append({k: v for k, v in item.items() if k not in {"id", "survey_record_id"}})
    for item in tables["survey_media"]:
        media[item["survey_record_id"]].append({k: v for k, v in item.items() if k not in {"id", "survey_record_id"}})
    for item in tables["survey_result_import_record_changes"]:
        if item.get("change_type") in {"new", "updated", "existing"}:
            submission = index["survey_result_imports"].get(item["result_import_id"], {})
            received[item["survey_record_uid"]].append({
                **{k: submission.get(k) for k in ("package_uid", "result_uid", "package_sha256", "imported_at")},
                "revision_no": item["incoming_revision_no"],
            })
    for record in tables["survey_records"]:
        org = organizations.get(record.get("organization_unit_id"))
        if org is None:
            continue
        uid = str(record.get("survey_record_uid") or "")
        version = index["form_versions"].get(record.get("form_version_id"), {})
        form = index["form_definitions"].get(version.get("form_definition_id"), {})
        asset = index["engineering_assets"].get(record.get("engineering_asset_id"), {})
        project = index["projects"].get(record.get("project_id"), {})
        batch = index["survey_batches"].get(record.get("survey_batch_id"), {})
        canal = index["canal_units"].get(record.get("canal_unit_id"), {})
        state = str(record.get("record_status") or "")
        try:
            source_version = max(1, int(record.get("revision_no") or 1))
        except (ValueError, TypeError):
            source_version = 1
        stage = ("draft" if state == "draft" else
                 "reported" if state == "completed" and any(r["revision_no"] == source_version for r in received[uid]) else
                 "completed" if state == "completed" else "unknown")
        missing = []
        attachments = media[record["id"]]
        for item in attachments:
            try:
                valid = archive is not None and media_source(archive, members, item)
            except (OSError, RuntimeError, ValueError):
                valid = False
            if not valid:
                missing.append(item.get("original_filename") or item.get("media_uid"))
        fields = json.loads(record.get("record_data_json") or "{}")
        if not isinstance(fields, dict):
            raise ValueError(f"调查记录 {uid} 的表单字段格式不正确。")
        data = {
            "survey_record_uid": uid, "source_task_uid": record.get("source_task_uid"),
            "source_management_scope_uid": record.get("source_management_scope_uid"),
            "project_uid": project.get("project_uid"), "survey_batch_uid": batch.get("survey_batch_uid"),
            "organization_unit_uid": org.get("organization_unit_uid"), "canal_unit_uid": canal.get("canal_unit_uid"),
            "engineering_asset_uid": asset.get("engineering_asset_uid"), "revision_no": source_version,
            "record_type": record.get("record_type"), "record_status": state,
            "business_code": record.get("business_code"), "record_data": fields,
            "created_at": record.get("created_at"), "updated_at": record.get("updated_at"),
            "form": {**{key: form.get(key) for key in ("form_code", "form_number", "form_name", "asset_type")},
                     **{key: version.get(key) for key in ("version_code", "version_name", "effective_date")}},
            **{key: record.get(key) for key in CONCLUSION},
        }
        asset_data = {k: v for k, v in asset.items() if k != "id" and not k.endswith("_id")}
        asset_data.update(project_uid=data["project_uid"], organization_unit_uid=data["organization_unit_uid"],
                          canal_unit_uid=data["canal_unit_uid"],
                          first_survey_batch_uid=index["survey_batches"].get(asset.get("first_survey_batch_id"), {}).get("survey_batch_uid"))
        errors = []
        definition = get_engineering_form_definition(form.get("form_code")) if form.get("form_code") else None
        if definition is None or definition.asset_type != asset.get("asset_type"):
            errors.append("来源调查表与工程类型无法按正式附表确认。")
        if not all(UID.fullmatch(str(data.get(k) or "")) for k in (
            "survey_record_uid", "project_uid", "survey_batch_uid", "organization_unit_uid", "canal_unit_uid",
            "engineering_asset_uid",
        )) or not form.get("form_code") or record.get("record_type") != "engineering":
            errors.append("缺少工程调查所需的稳定 UID、工程档案或正式附表。")
        if (batch.get("project_id") != record.get("project_id") or asset.get("project_id") != record.get("project_id")
                or asset.get("organization_unit_id") != record.get("organization_unit_id")
                or asset.get("canal_unit_id") != record.get("canal_unit_id")):
            errors.append("工程、调查记录或批次的归属不一致。")
        snapshot = {
            "record": data, "asset": asset_data, "evaluations": evaluations[record["id"]], "media": attachments,
            "missing_media": missing, "errors": errors, "stage": stage,
            "desktop_receipts": received[uid], "project": {"name": project.get("name"), "short_name": project.get("short_name")},
            "batch": {"batch_name": batch.get("batch_name"), "batch_code": batch.get("batch_code")},
            "organization_name": org.get("name"), "canal_name": canal.get("name"),
        }
        fingerprint = digest({k: snapshot[k] for k in ("record", "asset", "evaluations", "media")})
        yield fingerprint, snapshot


def desktop_replacement(current, snapshot):
    record = snapshot["record"]
    identity = ("project_uid", "survey_batch_uid", "organization_unit_uid", "canal_unit_uid", "engineering_asset_uid",
                "source_task_uid", "source_management_scope_uid")
    return (current.payload_json.get("source_channel") == "desktop_backup" and current.record_status != "voided"
            and record["record_status"] == "completed" and current.revision_no < record["revision_no"]
            and all(getattr(current, key) == record[key] for key in identity)
            and current.form_code == record["form"]["form_code"]
            and any(receipt["revision_no"] == record["revision_no"] for receipt in snapshot["desktop_receipts"]))


def record_conflict(db, snapshot):
    record, asset = snapshot["record"], snapshot["asset"]
    current = db.scalar(select(CentralSurveyRecord).where(CentralSurveyRecord.survey_record_uid == record["survey_record_uid"]))
    if current is not None and not desktop_replacement(current, snapshot):
        return "该调查记录 UID 已有正式版本，请先核对现有成果。"
    if db.scalar(select(OnlineSurveyEntry.id).where(
        OnlineSurveyEntry.source_record_uid == record["survey_record_uid"],
    ).limit(1)):
        return "该调查记录 UID 已在 Web 办理。"
    current = db.scalar(select(CentralEngineeringAsset).where(
        CentralEngineeringAsset.engineering_asset_uid == record["engineering_asset_uid"],
    ))
    if current is not None and (current.project_uid, current.organization_unit_uid, current.canal_unit_uid,
                                current.asset_type, current.business_code) != (
        record["project_uid"], record["organization_unit_uid"], record["canal_unit_uid"],
        asset.get("asset_type"), asset.get("business_code"),
    ):
        return "相同工程 UID 的归属、类型或编号不同。"
    return None


def register_asset(db, snapshot, source_uid):
    record, asset = snapshot["record"], snapshot["asset"]
    asset_uid = record["engineering_asset_uid"]
    existing = db.scalar(select(CentralEngineeringAsset).where(CentralEngineeringAsset.engineering_asset_uid == asset_uid))
    if existing is None:
        db.add(CentralEngineeringAsset(
            engineering_asset_uid=asset_uid, project_uid=record["project_uid"],
            organization_unit_uid=record["organization_unit_uid"], canal_unit_uid=record["canal_unit_uid"],
            asset_name=asset.get("asset_name"), asset_type=asset.get("asset_type"), business_code=asset.get("business_code"),
            revision_no=max(1, int(asset.get("revision_no") or 1)), content_sha256=digest(asset),
            payload_json=asset, current_submission_uid=source_uid,
        ))


def ensure_project_batch(db, snapshot):
    record = snapshot["record"]
    project = db.scalar(select(Project).where(Project.project_uid == record["project_uid"]).with_for_update())
    if project is None:
        project = Project(project_uid=record["project_uid"], name=snapshot["project"]["name"] or "Desktop 历史项目",
                          short_name=snapshot["project"]["short_name"], managed=False)
        db.add(project)
        db.flush()
    batch = db.scalar(select(SurveyBatch).where(SurveyBatch.survey_batch_uid == record["survey_batch_uid"]))
    if batch is None:
        batch = SurveyBatch(project_id=project.id, survey_batch_uid=record["survey_batch_uid"], status="active",
                            batch_code=snapshot["batch"]["batch_code"] or f"H-{record['survey_batch_uid'][:12]}",
                            batch_name=snapshot["batch"]["batch_name"] or "Desktop 历史批次")
        db.add(batch)
        db.flush()
    if batch.project_id != project.id:
        raise ValueError("现有批次 UID 归属于其他项目。")
    return project, batch


def copy_media(item: HandoverRecord):
    archive_path = ROOT / item.run_uid / "attachments.zip"
    if not item.snapshot_json["media"]:
        return []
    copied = []
    with ZipFile(archive_path) as archive:
        members = safe_archive_members(archive)
        for media in item.snapshot_json["media"]:
            uid = str(media["media_uid"])
            if not re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F-]{36}", uid):
                raise ValueError("影像 UID 无效。")
            if not re.fullmatch(r"[0-9a-f]{64}", str(media.get("file_sha256") or "")):
                raise ValueError("影像 SHA-256 无效。")
            directory = online.ONLINE_MEDIA_ROOT / item.source_uid / uid
            suffix = Path(media.get("original_filename") or "").suffix.lower()
            if suffix not in online.PHOTO_EXTENSIONS | online.VIDEO_EXTENSIONS:
                suffix = ".bin"
            path = directory / f"handover-{media['file_sha256']}{suffix}"
            temp = directory / f"{uuid4().hex}.part"
            try:
                if not media_source(archive, members, media, temp):
                    raise ValueError("源影像缺失或校验失败。")
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
            copied.append({**media, "storage_relative_path": path.relative_to(settings.file_base).as_posix(),
                           "uploaded_at": datetime.now(timezone.utc).isoformat()})
    return copied


def apply_record(db, item, actor, action, notes):
    snapshot = item.snapshot_json
    record = snapshot["record"]
    if snapshot["errors"] or snapshot["missing_media"]:
        raise ValueError("资料缺失或有冲突，请补齐资料后重新预检。")
    if item.action_json:
        raise ValueError("该版本已经处理。")
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:uid))"), {"uid": item.source_uid})
    project, batch = ensure_project_batch(db, snapshot)
    if project.archive_json:
        raise ValueError("项目已结项，历史接续需先核对归档。")
    current = formal_records.locked_record(db, item.source_uid)
    if conflict := record_conflict(db, snapshot):
        raise ValueError(conflict)
    if action == "formal":
        if item.stage not in {"completed", "reported", "unknown"} or not notes.strip():
            raise ValueError("历史正式成果须经核实并填写确认依据。")
        if record["record_status"] != "completed":
            raise ValueError("只有已完成录入的历史记录可确认入库。")
    else:
        if current is not None:
            raise ValueError("已有正式版本的历史记录不能转为新草稿。")
        task = db.scalar(select(SurveyTask).where(SurveyTask.task_uid == record["source_task_uid"]).with_for_update())
        if (task is None or task.project_id != project.id or task.survey_batch_id != batch.id
                or task.status not in {"issued", "downloaded", "in_progress", "result_received"}):
            raise ValueError("请先接续仍在办理的原任务，或核对任务归属。")
        from app.services import business
        from app.services.access_scope import require_office
        business.require_task(db, actor, task)
        require_office(actor, record["organization_unit_uid"])
        if not (business.can_handle(actor, task) if project.managed else actor.role == "manager" or business.is_center(actor)):
            raise ValueError("该账号无权办理此来源任务。")
        if not any((scope.get("management_scope_uid"), scope.get("organization_unit_uid"), scope.get("canal_uid"))
                   == (record["source_management_scope_uid"], record["organization_unit_uid"], record["canal_unit_uid"])
                   for scope in task.frozen_snapshot_json.get("management_scopes", [])):
            raise ValueError("调查记录与原任务冻结范围不一致。")
        if record["form"]["form_code"] not in {item["form_code"] for item in task.frozen_snapshot_json.get("forms", [])}:
            raise ValueError("调查表不在原任务冻结范围内。")
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:uid))"), {"uid": "asset:" + record["engineering_asset_uid"]})
    if conflict := record_conflict(db, snapshot):
        raise ValueError(conflict)
    if current is not None:
        previous = formal_records.preserve(db, current)
        if (not {entry["media_uid"] for entry in previous["media"]} <= {entry["media_uid"] for entry in snapshot["media"]}
                or not {entry["item_code"] for entry in previous["evaluations"]} <= {entry["item_code"] for entry in snapshot["evaluations"]}):
            raise ValueError("新版来源资料缺少原版本的评价或影像，不能覆盖。")
    media = copy_media(item)
    register_asset(db, snapshot, item.run_uid)
    if action == "formal":
        data = {**record, "source_channel": "desktop_backup", "source_confirmation": notes,
                "source_fingerprint": item.source_sha256, "desktop_receipts": snapshot["desktop_receipts"]}
        next_record = CentralSurveyRecord(
            survey_record_uid=item.source_uid, engineering_asset_uid=record["engineering_asset_uid"],
            project_uid=record["project_uid"], survey_batch_uid=record["survey_batch_uid"],
            form_code=record["form"]["form_code"], organization_unit_uid=record["organization_unit_uid"],
            canal_unit_uid=record["canal_unit_uid"], source_task_uid=record["source_task_uid"],
            source_management_scope_uid=record["source_management_scope_uid"], record_status="completed",
            revision_no=record["revision_no"], content_sha256=digest(data), payload_json=data, current_submission_uid=item.run_uid,
        )
        if current is None:
            db.add(next_record)
        else:
            current.revision_no = next_record.revision_no
            current.payload_json = data
            current.content_sha256 = next_record.content_sha256
            current.current_submission_uid = item.run_uid
            db.execute(delete(CentralInspectionResult).where(CentralInspectionResult.survey_record_uid == item.source_uid))
            db.execute(delete(CentralSurveyMedia).where(CentralSurveyMedia.survey_record_uid == item.source_uid))
        for evaluation in snapshot["evaluations"]:
            db.add(CentralInspectionResult(survey_record_uid=item.source_uid, item_code=evaluation["item_code"],
                payload_json={**evaluation, "survey_record_uid": item.source_uid}, current_submission_uid=item.run_uid))
        for entry in media:
            db.add(CentralSurveyMedia(media_uid=entry["media_uid"], survey_record_uid=item.source_uid,
                package_path=f"online:{entry['storage_relative_path']}", file_sha256=entry["file_sha256"],
                file_size=entry["file_size"], payload_json={k: v for k, v in entry.items() if k != "storage_relative_path"},
                current_submission_uid=item.run_uid))
    else:
        db.add(OnlineSurveyEntry(
            entry_uid=item.source_uid, source_record_uid=item.source_uid, task_uid=task.task_uid,
            project_uid=record["project_uid"], survey_batch_uid=record["survey_batch_uid"],
            management_scope_uid=record["source_management_scope_uid"], organization_unit_uid=record["organization_unit_uid"],
            organization_name=snapshot["organization_name"] or task.organization_name, canal_unit_uid=record["canal_unit_uid"],
            canal_name=snapshot["canal_name"] or "", form_code=record["form"]["form_code"],
            form_name=record["form"]["form_name"], engineering_asset_uid=record["engineering_asset_uid"],
            asset_name=snapshot["asset"].get("asset_name"), form_data_json=record["record_data"],
            evaluations_json=snapshot["evaluations"], conclusion_json={k: record.get(k) for k in CONCLUSION},
            media_json=media, revision_no=record["revision_no"], created_by_user_uid=actor.user_uid,
            created_by_username=actor.username,
        ))
        if task.status in {"issued", "downloaded"}:
            task.status = "in_progress"
    item.action_json = {"action": action, "actor_uid": actor.user_uid, "notes": notes,
                        "at": datetime.now(timezone.utc).isoformat()}
    db.flush()
