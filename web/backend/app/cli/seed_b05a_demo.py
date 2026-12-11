"""Populate the local B05-A experience database with synthetic accounts and tasks."""

import os

from sqlalchemy import select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.business import BusinessGrant
from app.models.project import Project, SurveyBatch
from app.models.survey_task import SurveyTask
from app.schemas.auth import UserCreate
from app.schemas.project import ProjectCreate
from app.schemas.survey_task import SurveyTaskCreate
from app.services import auth_service, project_service, survey_task_service
from app.services.master_data_service import get_snapshot


PROJECT_NAME = "B05-A 模拟调查项目"


def main() -> None:
    if (settings.app_env != "development" or settings.db_host != "127.0.0.1"
            or settings.db_name != "yinda_b05a_demo" or settings.data_root is None):
        raise SystemExit("仅可在配置了独立 DATA_ROOT 的本机 yinda_b05a_demo 开发库运行。")
    password = os.environ.get("YINDA_B05A_DEMO_PASSWORD", "")
    if len(password) < 8:
        raise SystemExit("请设置至少 8 个字符的 YINDA_B05A_DEMO_PASSWORD。")

    snapshot = get_snapshot()
    first_scope = snapshot.management_scopes[0]
    office = next(item for item in snapshot.offices if item.master_key == first_scope.organization_master_key)
    department = next(item for item in snapshot.departments if item.master_key == office.parent_master_key)
    other_scope = next(item for item in snapshot.management_scopes
                       if any(unit.master_key == item.organization_master_key and unit.parent_master_key != department.master_key
                              for unit in snapshot.offices))
    other_office = next(item for item in snapshot.offices if item.master_key == other_scope.organization_master_key)
    other_department = next(item for item in snapshot.departments if item.master_key == other_office.parent_master_key)
    selected = [item.stable_uid for item in snapshot.management_scopes if item.organization_master_key == office.master_key]

    with SessionLocal() as db:
        accounts = {
            "admin": "模拟系统管理员", "center": "模拟中心领导", "lead": "模拟专班组长",
            "member": "模拟专班成员", "dept": f"模拟处负责人 · {department.name}",
            "office": f"模拟所负责人 · {office.name}", "surveyor": f"模拟调查员 · {office.name}",
            "outside": f"模拟他所负责人 · {other_office.name}", "reader": "模拟查阅人员",
        }
        users = {}
        for label, display_name in accounts.items():
            username = f"b05a_{label}"
            users[label] = auth_service.get_user_by_username(db, username) or auth_service.create_user(
                db, UserCreate(username=username, display_name=display_name, password=password,
                               role="admin" if label == "admin" else "participant"),
            )
        project = db.scalar(select(Project).where(Project.name == PROJECT_NAME))
        if project is None:
            project = project_service.create_project(db, ProjectCreate(
                name=PROJECT_NAME, short_name="模拟项目", managed=True, create_default_batch=True,
            ))
            project.team_name = "B05-A 模拟调查专班"
        for label, role, unit in (
            ("center", "center", None), ("lead", "team_lead", None),
            ("member", "team_member", department.stable_uid), ("member", "team_member", other_department.stable_uid),
            ("dept", "department_head", department.stable_uid), ("office", "office_head", office.stable_uid),
            ("surveyor", "surveyor", office.stable_uid), ("outside", "office_head", other_office.stable_uid),
            ("reader", "reader", None),
        ):
            project_id = None if role == "center" else project.id
            user_uid = users[label].user_uid
            if db.scalar(select(BusinessGrant.id).where(
                BusinessGrant.project_id == project_id, BusinessGrant.user_uid == user_uid,
                BusinessGrant.role == role, BusinessGrant.unit_uid == unit,
            ).limit(1)) is None:
                db.add(BusinessGrant(user_uid=user_uid, project_id=project_id, role=role, unit_uid=unit,
                                     granted_by=users["admin" if role == "center" else "center"].user_uid))
        db.commit()
        batch = db.scalar(select(SurveyBatch).where(SurveyBatch.project_id == project.id, SurveyBatch.batch_code == "DEFAULT"))
        base = {"project_uid": project.project_uid, "survey_batch_uid": batch.survey_batch_uid, "form_codes": ["form_2_1"]}

        def task(name: str, actor: str, target: str, key: str, scopes: list[str], **options) -> SurveyTask:
            existing = db.scalar(select(SurveyTask).where(SurveyTask.project_id == project.id, SurveyTask.task_name == name))
            return existing or survey_task_service.create_task(db, SurveyTaskCreate(
                **base, task_name=name, target_unit_type=target, target_master_key=key,
                selected_management_scope_uids=scopes, **options,
            ), users[actor])

        root = task("演示 · 第二轮处级任务", "member", "department", department.master_key, selected)
        task("演示 · 水管所调查任务", "dept", "water_office", office.master_key, selected[:1], parent_task_uid=root.task_uid)
        task("演示 · 待分派处级任务", "member", "department", department.master_key, selected)
        task("演示 · 待下发草稿", "lead", "department", department.master_key, selected, draft=True)
        print(f"{project.name} | {department.name} | {office.name}")
        print(" / ".join(user.username for user in users.values()))


if __name__ == "__main__":
    main()
