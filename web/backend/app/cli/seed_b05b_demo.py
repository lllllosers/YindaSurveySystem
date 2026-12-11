"""Add B05-B walkthrough records to the existing local B05-A demo."""

from base64 import b64decode
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select

from app.cli.seed_b05a_demo import PROJECT_NAME
from app.core.config import settings
from app.db.session import SessionLocal
from app.models.auth import User
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project, SurveyBatch
from app.models.survey_task import SurveyTask
from app.schemas.online_entry import OnlineEntryPayload
from app.schemas.survey_task import SurveyTaskCreate
from app.services import online_entry_service as online
from app.services import survey_task_service
from app.services.master_data_service import get_snapshot


def content(task_uid: str, scope_uid: str, name: str) -> OnlineEntryPayload:
    definition = next(item for item in online.form_definitions() if item["form_code"] == "form_2_1")
    fields = {}
    for field in definition["fields"]:
        if not field["required"]:
            continue
        if field["choices"]:
            value = field["choices"][0]
        elif field["input_type"] == "month":
            value = "2026-12"
        elif field["input_type"] in {"decimal", "signed_decimal", "integer"}:
            value = 1
        else:
            value = "模拟现场资料"
        fields[field["key"]] = value
    fields[definition["asset_name_field"]] = name
    grade = definition["grade_options"][0]
    return OnlineEntryPayload(
        task_uid=task_uid, management_scope_uid=scope_uid, form_code=definition["form_code"],
        form_data=fields, evaluations=[{
            "item_code": item["item_code"], "category": item["category"], "item_name": item["item_name"],
            "grade": grade, "description": "B05-B 模拟调查", "remark": "",
        } for item in definition["evaluation_items"]],
        conclusion={"survey_date": "2026-12-12", "overall_grade": grade,
                    "surveyor_signatures": "模拟现场调查员", "survey_comment": "请核对现场情况与示例影像。"},
    )


def main() -> None:
    if (settings.app_env != "development" or settings.db_host != "127.0.0.1"
            or settings.db_name != "yinda_b05a_demo" or settings.data_root is None):
        raise SystemExit("仅可在独立 DATA_ROOT 的本机 yinda_b05a_demo 开发库运行。")
    snapshot = get_snapshot()
    scope = snapshot.management_scopes[0]
    office = next(item for item in snapshot.offices if item.master_key == scope.organization_master_key)
    with SessionLocal() as db:
        project = db.scalar(select(Project).where(Project.name == PROJECT_NAME))
        if project is None:
            raise SystemExit("请先完成 B05-A 模拟数据初始化。")
        actors = {}
        for role in ("lead", "dept", "surveyor", "office"):
            actor = db.scalar(select(User).where(User.username == f"b05a_{role}"))
            if actor is None:
                raise SystemExit(f"缺少原 B05-A 模拟账号 b05a_{role}。")
            actors[role] = actor
        batch = db.scalar(select(SurveyBatch).where(SurveyBatch.project_id == project.id, SurveyBatch.batch_code == "DEFAULT"))
        if batch is None or batch.status != "active":
            raise SystemExit("原模拟项目需要有效的默认调查批次。")

        def get_task(name: str, role: str, unit_type: str, master_key: str, parent_uid: str | None = None):
            existing = db.scalar(select(SurveyTask).where(SurveyTask.project_id == project.id, SurveyTask.task_name == name))
            return existing or survey_task_service.create_task(db, SurveyTaskCreate(
                project_uid=project.project_uid, survey_batch_uid=batch.survey_batch_uid,
                task_name=name, target_unit_type=unit_type, target_master_key=master_key,
                selected_management_scope_uids=[scope.stable_uid], form_codes=["form_2_1"],
                parent_task_uid=parent_uid,
            ), actors[role])

        root = get_task("B05-B 演示 · 处级核查", "lead", "department", office.parent_master_key)
        task = get_task("B05-B 演示 · 水管所录入与审核", "dept", "water_office", office.master_key, root.task_uid)

        def new_record(name: str):
            if db.scalar(select(OnlineSurveyEntry.id).where(
                OnlineSurveyEntry.task_uid == task.task_uid, OnlineSurveyEntry.asset_name == name,
            ).limit(1)) is not None:
                return None
            return online.create_entry(db, content(task.task_uid, scope.stable_uid, name), actors["surveyor"])

        draft = new_record("B05-B · 可直接提交的模拟渠段")
        if draft is not None:
            # A tiny synthetic PNG for exercising the linked media viewer.
            data = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMB/6Xei1kAAAAASUVORK5CYII=")
            incoming = online.ONLINE_MEDIA_ROOT / ".incoming"
            incoming.mkdir(parents=True, exist_ok=True)
            path = incoming / f"{uuid4().hex}.part"
            path.write_bytes(data)
            try:
                online.attach_staged_media(db, draft, path, {
                    "media_uid": uuid4().hex, "original_filename": "模拟现场照片.png",
                    "media_kind": "photo", "media_role": "模拟现场记录", "part_name": None, "notes": None,
                    "file_size": len(data), "file_sha256": sha256(data).hexdigest(),
                    "uploaded_at": draft.created_at.isoformat(),
                }, actors["surveyor"])
            finally:
                path.unlink(missing_ok=True)
        for label, decision in (("待专班审核的模拟渠段", None), ("已退回的模拟渠段", "reject"),
                                ("已入库的模拟渠段", "accept")):
            row = new_record(f"B05-B · {label}")
            if row is None:
                continue
            online.submit_entry(db, row, project, actors["surveyor"])
            if row.review_stage == "office":
                online.review_entry(db, row, task, project, actors["office"], "accept", None,
                                    row.revision_no, row.review_stage)
            online.review_entry(db, row, task, project, actors["dept"], "accept", None,
                                row.revision_no, row.review_stage)
            if decision:
                notes = "请补录渠段巡查情况。" if decision == "reject" else None
                online.review_entry(db, row, task, project, actors["lead"], decision, notes,
                                    row.revision_no, row.review_stage)
        print(task.task_uid)


if __name__ == "__main__":
    main()
