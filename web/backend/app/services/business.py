from fastapi import HTTPException
from sqlalchemy import and_, false, or_, select, true
from sqlalchemy.orm import Session, object_session

from app.models.auth import User
from app.models.business import BusinessGrant
from app.models.master_data import MasterDepartment, MasterOffice
from app.models.project import Project
from app.models.result_submission import ResultSubmission
from app.models.survey_task import SurveyTask
from app.services.security import permissions_for_role


BUSINESS_PERMISSIONS = {
    "center": {"projects.write", "batches.write", "business.team", "business.people", "tasks.write", "tasks.download",
               "online_entries.review", "results.read", "results.upload", "results.verify",
               "results.preflight", "results.review", "results.import", "central_records.read", "handover.manage", "tasks.import_legacy"},
    "team_lead": {"business.team", "business.people", "tasks.write", "tasks.download", "online_entries.review",
                  "central_records.read"},
    "team_member": {"tasks.write", "tasks.download", "online_entries.review"},
    "department_head": {"business.people", "tasks.write", "tasks.download", "online_entries.review"},
    "office_head": {"business.people", "tasks.download", "online_entries.write", "online_entries.review", "results.read", "results.upload"},
    "surveyor": {"tasks.download", "online_entries.write", "results.read", "results.upload"},
    "reader": {"central_records.read"},
}


def grants(user: User) -> list[BusinessGrant]:
    db = object_session(user)
    if db is None:
        return []
    return list(db.scalars(select(BusinessGrant).where(
        BusinessGrant.user_uid == user.user_uid, BusinessGrant.revoked_at.is_(None),
    )))


def permissions(user: User, assignments: list[BusinessGrant]) -> set[str]:
    values = permissions_for_role(user.role)
    if assignments:
        values.update({"projects.read", "batches.read", "tasks.read", "master_data.read", "online_entries.read"})
    if user.role == "admin":
        values.add("business.people")
    for grant in assignments:
        values.update(BUSINESS_PERMISSIONS[grant.role])
    return values


def roles(user: User, project_id: int | None = None, unit_uid: str | None = None) -> set[str]:
    return {
        row.role for row in grants(user)
        if row.role == "center" or (
            row.project_id == project_id and (row.unit_uid is None or row.unit_uid == unit_uid)
        )
    }


def is_center(user: User) -> bool:
    return "center" in roles(user)


def forbid() -> None:
    raise HTTPException(status_code=403, detail="当前业务授权不允许此操作。")


def can_grant(db: Session, actor: User, project: Project | None, role: str, unit_uid: str | None) -> bool:
    if project is None:
        return actor.role == "admin" and role == "center" and unit_uid is None
    if role == "center":
        return False
    office = None
    if role in {"team_member", "department_head"}:
        if db.scalar(select(MasterDepartment.id).where(MasterDepartment.stable_uid == unit_uid)) is None:
            return False
    elif role in {"office_head", "surveyor"}:
        office = db.scalar(select(MasterOffice).where(MasterOffice.stable_uid == unit_uid))
        if office is None:
            return False
    elif unit_uid is not None:
        return False
    if actor.role == "admin" or is_center(actor):
        return True
    if role != "team_lead" and "team_lead" in roles(actor, project.id):
        return True
    if office is not None and "department_head" in roles(actor, project.id, office.parent_department_uid):
        return True
    return role == "surveyor" and "office_head" in roles(actor, project.id, unit_uid)


def add_grant(db: Session, project: Project | None, actor: User, user: User, role: str, unit_uid: str | None):
    project_id = project.id if project else None
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    row = db.scalar(select(BusinessGrant).where(
        BusinessGrant.project_id == project_id, BusinessGrant.user_uid == user.user_uid,
        BusinessGrant.role == role, BusinessGrant.unit_uid == unit_uid, BusinessGrant.revoked_at.is_(None),
    ))
    if row is not None:
        return row, False
    row = BusinessGrant(project_id=project_id, user_uid=user.user_uid, role=role,
                        unit_uid=unit_uid, granted_by=actor.user_uid)
    db.add(row)
    db.flush()
    from app.services.collaboration import notify

    notify(db, [user], "grant_added", project.project_uid if project else user.user_uid, row.id)
    return row, True


def project_filter(user: User):
    if user.role == "admin":
        return true()
    assignments = grants(user)
    managed = true() if any(g.role == "center" for g in assignments) else Project.id.in_(
        [row.project_id for row in assignments if row.project_id is not None]
    )
    from app.services.access_scope import office_scope, visible_project_ids

    legacy = Project.managed.is_(False) if user.role != "participant" else false()
    if scope := office_scope(user):
        legacy = and_(legacy, Project.id.in_(visible_project_ids(scope)))
    return or_(legacy, and_(Project.managed.is_(True), managed))


def require_project_write(user: User, project: Project) -> None:
    if project.archive_json:
        raise HTTPException(status_code=409, detail="该项目已经结项。")
    if project.managed:
        if not is_center(user):
            forbid()
    elif user.role not in {"admin", "manager"}:
        forbid()


def task_filter(user: User, project_managed, *, download: bool = False):
    if user.role == "admin" and not download:
        return true()
    from app.services.access_scope import office_scope

    legacy = project_managed.is_(False) if user.role != "participant" else false()
    if scope := office_scope(user):
        legacy = and_(legacy, SurveyTask.target_unit_type == "water_office",
                      SurveyTask.organization_unit_uid == scope)
    if download and user.role not in {"admin", "manager", "reviewer"}:
        legacy = false()
    managed = []
    for grant in grants(user):
        if download and "tasks.download" not in BUSINESS_PERMISSIONS[grant.role]:
            continue
        if grant.role == "center":
            managed = [true()]
            break
        project = SurveyTask.project_id == grant.project_id
        if grant.role in {"team_lead", "reader"}:
            managed.append(project)
        elif grant.role in {"team_member", "department_head"}:
            managed.append(and_(project, SurveyTask.department_uid == grant.unit_uid))
        elif grant.role in {"office_head", "surveyor"}:
            office = and_(project, SurveyTask.target_unit_type == "water_office",
                          SurveyTask.organization_unit_uid == grant.unit_uid)
            if grant.role == "surveyor":
                office = and_(office, or_(SurveyTask.assignee_user_uid.is_(None),
                                         SurveyTask.assignee_user_uid == user.user_uid))
            managed.append(office)
    return or_(legacy, and_(project_managed.is_(True), or_(false(), *managed)))


def visible_task_uids(user: User):
    return select(SurveyTask.task_uid).join(Project, Project.id == SurveyTask.project_id).where(
        task_filter(user, Project.managed),
        or_(user.role == "admin", SurveyTask.status != "draft", SurveyTask.created_by_user_uid == user.user_uid),
    )


def require_task(db: Session, user: User, task: SurveyTask, *, download: bool = False) -> None:
    if db.scalar(select(SurveyTask.id).join(Project, Project.id == SurveyTask.project_id).where(
        SurveyTask.id == task.id,
        task_filter(user, Project.managed, download=download),
        or_(user.role == "admin" and not download, SurveyTask.status != "draft", SurveyTask.created_by_user_uid == user.user_uid),
    )) is None:
        raise HTTPException(status_code=404, detail="任务不存在或不属于当前授权范围。")


def dispatch_roles(user: User, task: SurveyTask) -> set[str]:
    return roles(user, task.project_id, task.department_uid)


def can_dispatch(user: User, task: SurveyTask) -> bool:
    allowed = {"department_head"} if task.parent_task_uid else {"center", "team_lead", "team_member"}
    return bool(dispatch_roles(user, task) & allowed)


def can_handle(user: User, task: SurveyTask) -> bool:
    role = roles(user, task.project_id, task.organization_unit_uid)
    if task.target_unit_type == "department":
        return "department_head" in role
    return "office_head" in role or (
        "surveyor" in role and task.assignee_user_uid in {None, user.user_uid}
    )


def legacy_result_filter(project_uid):
    return ~select(Project.id).where(Project.project_uid == project_uid, Project.managed.is_(True)).exists()


def submission_filter(user: User):
    if user.role == "admin":
        return true()
    visible = ResultSubmission.submission_task_uid.in_(visible_task_uids(user))
    from app.services.access_scope import office_scope

    if user.role != "participant" and not office_scope(user):
        return or_(visible, legacy_result_filter(ResultSubmission.project_uid) & ~select(SurveyTask.id).join(
            Project, Project.id == SurveyTask.project_id,
        ).where(SurveyTask.task_uid == ResultSubmission.submission_task_uid, Project.managed.is_(True)).exists())
    return visible


def require_result_operation(db: Session, user: User, row: ResultSubmission, *, legacy_roles: set[str]) -> None:
    task = db.scalar(select(SurveyTask).where(SurveyTask.task_uid == row.submission_task_uid))
    managed = (task is not None and db.get(Project, task.project_id).managed) or db.scalar(
        select(Project.id).where(Project.project_uid == row.project_uid, Project.managed.is_(True))
    ) is not None
    if (managed and not is_center(user)) or (not managed and user.role not in legacy_roles):
        forbid()


def central_record_filter(user: User, project_uid):
    if user.role == "admin":
        return true()
    if is_center(user):
        return true() if user.role != "participant" else ~legacy_result_filter(project_uid)
    managed_project_ids = [row.project_id for row in grants(user) if row.role in {"team_lead", "reader"}]
    managed = select(Project.id).where(
        Project.project_uid == project_uid, Project.managed.is_(True), Project.id.in_(managed_project_ids),
    ).exists()
    if "central_records.read" in permissions_for_role(user.role):
        return or_(legacy_result_filter(project_uid), managed)
    return managed
