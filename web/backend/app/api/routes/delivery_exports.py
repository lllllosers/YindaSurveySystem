from collections import Counter, defaultdict
import csv
import io
import json
from pathlib import Path
import re
import shutil
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from starlette.background import BackgroundTask

from app.api.routes.delivery import Db, Reader, REPORT_ROOT, get_project, require_close_permission
from app.core.config import settings
from app.models.central_record import CentralEngineeringAsset, CentralSurveyRecord
from app.models.delivery import FormalVersion
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project, SurveyBatch
from app.models.survey_task import SurveyTask
from app.services import access_scope, business, central_record_service, formal_records, original_form_export
from app.services.disk_space import require_free_space
from app.services.master_data_service import get_snapshot


router = APIRouter(prefix="/delivery", tags=["Delivery exports"])


class Filters(BaseModel):
    project_uid: str | None = None
    survey_batch_uid: str | None = None
    organization_unit_uid: str | None = None
    canal_unit_uid: str | None = None
    form_code: str | None = None
    asset_type: str | None = None
    grade: str | None = None
    search: str | None = Field(default=None, max_length=120)


def records_query(user, filters):
    org = filters.organization_unit_uid
    if org:
        access_scope.require_office(user, org)
    constraints = central_record_service._filters(
        project_uid=filters.project_uid, survey_batch_uid=filters.survey_batch_uid,
        organization_unit_uid=access_scope.office_scope(user) or org, canal_unit_uid=filters.canal_unit_uid,
        form_code=filters.form_code, search=filters.search,
    )
    if filters.asset_type:
        constraints.append(CentralEngineeringAsset.asset_type == filters.asset_type)
    if filters.grade:
        constraints.append(CentralSurveyRecord.payload_json["overall_grade"].as_string() == filters.grade)
    return select(CentralSurveyRecord, CentralEngineeringAsset).join(
        CentralEngineeringAsset, CentralEngineeringAsset.engineering_asset_uid == CentralSurveyRecord.engineering_asset_uid,
    ).where(*constraints, business.central_record_filter(user, CentralSurveyRecord.project_uid))


def summarize(db, user, filters):
    formal_count = 0
    assets = {}
    grades = Counter()
    for record, asset in db.execute(records_query(user, filters).execution_options(yield_per=250)):
        formal_count += 1
        assets[asset.engineering_asset_uid] = asset.asset_type or "未分类"
        grades[str(record.payload_json.get("overall_grade") or "未评价")] += 1
    tasks = select(SurveyTask).join(Project, Project.id == SurveyTask.project_id).join(
        SurveyBatch, SurveyBatch.id == SurveyTask.survey_batch_id,
    ).where(SurveyTask.task_uid.in_(business.visible_task_uids(user)), SurveyTask.status != "cancelled")
    if filters.project_uid:
        tasks = tasks.where(Project.project_uid == filters.project_uid)
    if filters.survey_batch_uid:
        tasks = tasks.where(SurveyBatch.survey_batch_uid == filters.survey_batch_uid)
    units = defaultdict(Counter)
    master = get_snapshot()
    org_names = {item.stable_uid: item.name for item in (*master.departments, *master.offices)}
    task_list = list(db.scalars(tasks))
    child_coverage = defaultdict(set)
    for task in task_list:
        if task.parent_task_uid and task.status == "closed":
            child_coverage[task.parent_task_uid].update((task.coverage_json or {}).keys())
    for task in task_list:
        if filters.organization_unit_uid and filters.organization_unit_uid != task.organization_unit_uid:
            continue
        if filters.canal_unit_uid and not any(scope.get("canal_uid") == filters.canal_unit_uid
                                               for scope in task.frozen_snapshot_json.get("management_scopes", [])):
            continue
        counter = units[task.organization_unit_uid]
        counter["closed" if task.status == "closed" else "open"] += 1
        counter["assigned_scopes"] += len(task.selected_scope_uids)
        counter["confirmed_scopes"] += len(set(task.selected_scope_uids) & (
            set(task.coverage_json or {}) | child_coverage[task.task_uid]))
        counter["no_engineering"] += sum(item["outcome"] == "no_engineering" for item in (task.coverage_json or {}).values())
    online = select(OnlineSurveyEntry).where(
        OnlineSurveyEntry.task_uid.in_(tasks.with_only_columns(SurveyTask.task_uid)),
        OnlineSurveyEntry.status.in_(("draft", "submitted", "rejected")),
    )
    for key in ("organization_unit_uid", "canal_unit_uid", "form_code"):
        if value := getattr(filters, key):
            online = online.where(getattr(OnlineSurveyEntry, key) == value)
    types = {item["form_code"]: item["asset_type"] for item in survey_forms()}
    pending = Counter()
    new_in_progress = 0
    for row in db.scalars(online.execution_options(yield_per=250)):
        if ((filters.grade and row.conclusion_json.get("overall_grade") != filters.grade)
                or (filters.search and filters.search.lower() not in (row.asset_name or "").lower())
                or (filters.asset_type and types.get(row.form_code) != filters.asset_type)):
            continue
        pending[row.status] += 1
        if not row.revision_base_sha256:
            new_in_progress += 1
    return {"engineering_count": len(assets), "survey_count": formal_count + new_in_progress,
            "formal_count": formal_count, "pending_count": pending["submitted"], "returned_count": pending["rejected"],
            "draft_count": pending["draft"],
            "by_type": dict(Counter(assets.values())), "by_grade": dict(grades),
            "units": [{"name": org_names.get(uid, uid), "uid": uid, **counts} for uid, counts in units.items()]}


def survey_forms():
    from app.services.survey_task_service import load_form_contract

    return load_form_contract()[0]


def csv_bytes(headers, rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["'" + item if isinstance(item, str) and item.lstrip().startswith(("=", "+", "-", "@"))
                         else item for item in row])
    return stream.getvalue().encode("utf-8-sig")


def stats_csv(summary):
    rows = [(label, "", summary[key]) for key, label in (
        ("engineering_count", "有效工程数"), ("survey_count", "调查记录数"), ("formal_count", "正式成果数"),
        ("pending_count", "待审核数"), ("returned_count", "退回数"),
    )]
    rows += [(label, name, value) for key, label in (("by_type", "工程分类"), ("by_grade", "总体评价"))
             for name, value in summary[key].items()]
    rows += [(label, unit["name"], unit.get(key, 0)) for unit in summary["units"] for key, label in (
        ("closed", "已办结任务"), ("open", "未办结任务"), ("assigned_scopes", "分派范围项次"),
        ("confirmed_scopes", "确认范围项次"), ("no_engineering", "无工程确认项次"),
    )]
    return csv_bytes(("指标", "分类或单位", "数量"), rows)


@router.get("/statistics")
def statistics(user: Reader, db: Db, filters: Filters = Depends()):
    return summarize(db, user, filters)


@router.get("/statistics.csv")
def statistics_csv(user: Reader, db: Db, filters: Filters = Depends()):
    return Response(stats_csv(summarize(db, user, filters)), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="statistics.csv"'})


@router.get("/ledger.csv")
def ledger_csv(user: Reader, db: Db, filters: Filters = Depends()):
    with FileResponseBuilder("engineering-ledger.csv") as output:
        with output.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(("工程UID", "工程名称", "工程类型", "业务编号", "项目UID", "匹配的有效调查记录数"))
            for asset, count in db.execute(select(CentralEngineeringAsset, grouped_asset_count(records_query(user, filters))).where(
                CentralEngineeringAsset.engineering_asset_uid.in_(
                    records_query(user, filters).with_only_columns(CentralSurveyRecord.engineering_asset_uid))
            ).order_by(CentralEngineeringAsset.id).execution_options(yield_per=250)):
                values = (asset.engineering_asset_uid, asset.asset_name, asset.asset_type, asset.business_code, asset.project_uid, count)
                writer.writerow(["'" + item if isinstance(item, str) and item.lstrip().startswith(("=", "+", "-", "@"))
                                 else item for item in values])
    return file_response(output, "engineering-ledger.csv")


def grouped_asset_count(query):
    from sqlalchemy import func

    matching = query.with_only_columns(CentralSurveyRecord.engineering_asset_uid).subquery()
    return select(func.count()).select_from(matching).where(
        matching.c.engineering_asset_uid == CentralEngineeringAsset.engineering_asset_uid).scalar_subquery()


def member_name(name):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name or "file"))[:180]


class FileResponseBuilder:
    def __init__(self, filename):
        directory = settings.storage_dir / ".delivery_exports"
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f"{uuid4().hex}-{filename}"

    def __enter__(self):
        return self.path

    def __exit__(self, exc_type, *_):
        if exc_type:
            self.path.unlink(missing_ok=True)


def file_response(path, filename):
    return FileResponse(path, filename=filename, background=BackgroundTask(path.unlink, missing_ok=True))


def archived_snapshots(db, project):
    for reference in project.archive_json["records"]:
        version = db.scalar(select(FormalVersion).where(FormalVersion.record_uid == reference["uid"],
                                                        FormalVersion.content_sha256 == reference["sha256"]))
        if version is None:
            raise HTTPException(409, "归档成果版本缺失。")
        yield version.snapshot_json


def write_record(db, archive, snapshot, errors, include_media):
    record, asset = snapshot["record"], snapshot["asset"]
    uid = record["survey_record_uid"]
    archive.writestr(f"records/{uid}.json", json.dumps(snapshot, ensure_ascii=False))
    try:
        content, filename = original_form_export.export_central_original_form(
            SimpleNamespace(form_code=record["form"]["form_code"], organization_unit_uid=record["organization_unit_uid"],
                            canal_unit_uid=record["canal_unit_uid"], survey_record_uid=uid, payload_json=record),
            SimpleNamespace(business_code=asset.get("business_code"), asset_name=asset.get("asset_name"), payload_json=asset),
            [SimpleNamespace(item_code=item["item_code"], payload_json=item) for item in snapshot["evaluations"]],
        )
        archive.writestr(f"forms/{uid}-{member_name(filename)}", content)
    except (ValueError, FileNotFoundError, KeyError) as exc:
        errors.append({"record_uid": uid, "form_error": str(exc)})
    if include_media:
        for item in snapshot["media"]:
            try:
                require_free_space(settings.storage_dir, int(item["file_size"]))
                if not formal_records.verify_media(db, item):
                    raise ValueError("影像 SHA-256 或大小不一致。")
                with formal_records.open_media(db, item) as source, archive.open(
                    f"media/{uid}/{item['media_uid']}-{member_name(item.get('original_filename'))}", "w", force_zip64=True,
                ) as target:
                    shutil.copyfileobj(source, target, length=1024**2)
            except (OSError, KeyError, ValueError) as exc:
                errors.append({"record_uid": uid, "media_uid": item.get("media_uid"), "media_error": str(exc)})


@router.get("/export.zip")
def export_package(user: Reader, db: Db, filters: Filters = Depends(), include_media: bool = False,
                   archived: bool = Query(False)):
    project = None
    if archived:
        if not filters.project_uid:
            raise HTTPException(400, "请选择结项项目。")
        project = get_project(db, filters.project_uid)
        require_close_permission(project, user)
        if not project.archive_json:
            raise HTTPException(409, "项目还没有固定归档版本。")
        snapshots = archived_snapshots(db, project)
        include_media = True
    else:
        snapshots = (formal_records.snapshot(db, row) for row, _ in db.execute(
            records_query(user, filters).execution_options(yield_per=100)))
    filename = "project-archive.zip" if archived else "survey-export.zip"
    errors = []
    with FileResponseBuilder(filename) as output:
        with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=True) as archive:
            for snapshot in snapshots:
                write_record(db, archive, snapshot, errors, include_media)
            if project:
                archive.writestr("archive.json", json.dumps(project.archive_json, ensure_ascii=False))
                for report in project.archive_json["reports"]:
                    suffix = Path(report["filename"]).suffix.lower()
                    archive.write(REPORT_ROOT / project.project_uid / f"{report['uid']}{suffix}",
                                  f"reports/{report['uid']}-{member_name(report['filename'])}")
            else:
                archive.writestr("statistics.csv", stats_csv(summarize(db, user, filters)))
            archive.writestr("issues.json", json.dumps(errors, ensure_ascii=False))
    return file_response(output, filename)
