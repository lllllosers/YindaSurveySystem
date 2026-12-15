from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_permission
from app.db.session import get_db
from app.models.auth import User
from app.models.business import BusinessGrant
from app.models.master_data import MasterDepartment, MasterOffice
from app.models.project import Project
from app.schemas.auth import DepartmentUid, InviteCreate, PendingUserSelection, ProfileFields, UserCreate
from app.services import auth_service, business


router = APIRouter(prefix="/business", tags=["Project Organization"])
Db = Annotated[Session, Depends(get_db)]
People = Annotated[User, Depends(require_permission("business.people"))]
Team = Annotated[User, Depends(require_permission("business.team"))]
Role = Literal["center", "team_lead", "team_member", "department_head", "office_head", "surveyor", "reader"]
DEPARTMENT_ROLES = {"team_member", "department_head"}
OFFICE_ROLES = {"office_head", "surveyor"}


class GrantScope(BaseModel):
    role: Role
    unit_uid: str | None = Field(default=None, min_length=32, max_length=32)
    project_uid: str | None = Field(default=None, min_length=32, max_length=32)


class GrantCreate(GrantScope):
    username: str = Field(min_length=1, max_length=80)


class AccountCreate(GrantCreate, ProfileFields):
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=128)


class TeamName(BaseModel):
    name: str = Field(min_length=1, max_length=160, pattern=r"\S")


class BatchGrant(GrantScope, PendingUserSelection):
    confirm: bool = False


class CopyGrants(BaseModel):
    source_project_uid: DepartmentUid
    target_project_uid: DepartmentUid
    confirm: bool = False


def project_for(db: Session, uid: str | None, *, lock: bool = False) -> Project | None:
    if uid is None:
        return None
    query = select(Project).where(Project.project_uid == uid, Project.managed.is_(True))
    project = db.scalar(query.with_for_update() if lock else query)
    if project is None:
        raise HTTPException(status_code=404, detail="调查项目不存在。")
    return project


def grant_read(row: BusinessGrant, user: User, *, can_revoke: bool = True) -> dict:
    return {
        "id": row.id, "user_uid": user.user_uid, "username": user.username,
        "display_name": user.display_name, "role": row.role, "unit_uid": row.unit_uid,
        "granted_at": row.granted_at, "revoked_at": row.revoked_at, "can_revoke": can_revoke,
    }


def manages_project_personnel(actor: User, project: Project | None) -> bool:
    return bool(project and "team_lead" in business.roles(actor, project.id))


def personnel_scope(actor: User, project: Project | None, unit_uid: str | None):
    if actor.role == "admin" or business.is_center(actor):
        return true()
    current = select(BusinessGrant.user_uid).where(
        BusinessGrant.project_id == project.id, BusinessGrant.revoked_at.is_(None),
    )
    if unit_uid is None:
        return User.user_uid.in_(current)
    offices = select(MasterOffice.stable_uid).where(MasterOffice.parent_department_uid == unit_uid)
    if not manages_project_personnel(actor, project):
        current = current.where(BusinessGrant.unit_uid == unit_uid)
    return or_(User.department_uid == unit_uid, User.department_uid.in_(offices),
               User.department_uid.is_(None) & (User.office_scope_uid == unit_uid), User.user_uid.in_(current))


def can_set_personnel_department(actor: User, project: Project | None, department_uid: str | None, unit_uid: str | None) -> bool:
    return (department_uid == unit_uid or actor.role == "admin" or business.is_center(actor)
            or manages_project_personnel(actor, project))


def person_payload(user: User) -> dict:
    return dict(user_uid=user.user_uid, username=user.username, display_name=user.display_name,
                department_uid=user.department_uid or user.office_scope_uid, standing_duty=user.standing_duty)


@router.get("/personnel")
def find_personnel(db: Db, actor: People, project_uid: DepartmentUid | None = None, role: Role = "center",
                   unit_uid: DepartmentUid | None = None, department_uid: DepartmentUid | None = None,
                   search: str = ""):
    project = project_for(db, project_uid)
    if not business.can_grant(db, actor, project, role, unit_uid):
        business.forbid()
    query = select(User).where(User.is_active.is_(True), User.is_approved.is_(True),
                              personnel_scope(actor, project, unit_uid))
    if department_uid:
        query = query.where(or_(User.department_uid == department_uid,
                                User.department_uid.is_(None) & (User.office_scope_uid == department_uid)))
    if term := search.strip()[:80]:
        query = query.where(or_(User.username.icontains(term, autoescape=True),
                                User.display_name.icontains(term, autoescape=True)))
    return [person_payload(user) for user in db.scalars(query.order_by(User.display_name, User.id).limit(100))]


@router.post("/invites", status_code=201)
def scoped_invite(payload: InviteCreate, request: Request, db: Db, actor: People):
    if (payload.role != "participant" or not payload.project_uid or not payload.project_role
            or payload.standing_duty not in {None, "staff"}):
        business.forbid()
    project = project_for(db, payload.project_uid)
    target = payload.project_unit_uid
    if not business.can_grant(db, actor, project, payload.project_role, target):
        business.forbid()
    if not can_set_personnel_department(actor, project, payload.department_uid, target):
        business.forbid()
    try:
        invite, code = auth_service.create_invite(db, payload, actor)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request.state.audit_summary = "创建项目人员注册邀请"
    request.state.audit_details = {"invite_uid": invite.invite_uid, "project_uid": payload.project_uid}
    return {"code": code, "invite_uid": invite.invite_uid, "expires_at": invite.expires_at}


def process_grants(db, project, actor, targets, confirm):
    report = []
    for user, role, unit_uid in targets:
        item = dict(**person_payload(user), role=role, unit_uid=unit_uid)
        if not user.is_active or not user.is_approved:
            item.update(status="failed", reason="账号未启用或未批准。")
        elif not business.can_grant(db, actor, project, role, unit_uid):
            item.update(status="failed", reason="项目角色或责任范围超出授权。")
        elif confirm:
            _, created = business.add_grant(db, project, actor, user, role, unit_uid)
            item["status"] = "granted" if created else "duplicate"
        else:
            existing = db.scalar(select(BusinessGrant.id).where(
                BusinessGrant.user_uid == user.user_uid, BusinessGrant.project_id == (project.id if project else None),
                BusinessGrant.role == role, BusinessGrant.unit_uid == unit_uid, BusinessGrant.revoked_at.is_(None),
            ).limit(1))
            item["status"] = "duplicate" if existing else "ready"
        report.append(item)
    if confirm:
        db.commit()
    return report


@router.post("/grants/batch")
def batch_grants(payload: BatchGrant, request: Request, db: Db, actor: People):
    project = project_for(db, payload.project_uid, lock=payload.confirm)
    if (project and project.archive_json) or not business.can_grant(db, actor, project, payload.role, payload.unit_uid):
        business.forbid()
    query = select(User).where(User.user_uid.in_(payload.user_uids),
                               personnel_scope(actor, project, payload.unit_uid)).order_by(User.id)
    rows = list(db.scalars(query.with_for_update() if payload.confirm else query))
    report = process_grants(db, project, actor, [(user, payload.role, payload.unit_uid) for user in rows], payload.confirm)
    found = {user.user_uid for user in rows}
    report.extend(dict(user_uid=uid, status="failed", reason="该人员不存在或超出查询范围。")
                  for uid in payload.user_uids if uid not in found)
    request.state.audit_summary = "批量业务授权" if payload.confirm else "预览批量业务授权"
    request.state.audit_details = {"project_uid": payload.project_uid, "role": payload.role, "count": len(report)}
    return report


@router.post("/grants/copy")
def copy_grants(payload: CopyGrants, request: Request, db: Db, actor: People):
    from app.services.access_scope import require_project

    source = project_for(db, payload.source_project_uid)
    target = project_for(db, payload.target_project_uid, lock=payload.confirm)
    require_project(db, actor, source.id)
    require_project(db, actor, target.id)
    if source.id == target.id or target.archive_json:
        raise HTTPException(status_code=400, detail="请选择另一个未结项的目标项目。")
    query = select(BusinessGrant, User).join(User, User.user_uid == BusinessGrant.user_uid).where(
        BusinessGrant.project_id == source.id, BusinessGrant.revoked_at.is_(None)).order_by(User.id, BusinessGrant.id)
    rows = db.execute(query.with_for_update(of=User) if payload.confirm else query).all()
    targets = [(user, grant.role, grant.unit_uid) for grant, user in rows
               if business.can_grant(db, actor, source, grant.role, grant.unit_uid)]
    request.state.audit_summary = "复制项目人员授权" if payload.confirm else "预览复制项目人员授权"
    request.state.audit_details = {"source": source.project_uid, "target": target.project_uid, "count": len(targets)}
    return process_grants(db, target, actor, targets, payload.confirm)


@router.get("/grants")
def list_grants(db: Db, actor: People, project_uid: str | None = None):
    project = project_for(db, project_uid)
    if project is None and actor.role != "admin":
        business.forbid()
    if project is not None:
        from app.services.access_scope import require_project
        require_project(db, actor, project.id)
    rows = db.execute(
        select(BusinessGrant, User).join(User, User.user_uid == BusinessGrant.user_uid)
        .where(BusinessGrant.project_id == (project.id if project else None))
        .order_by(BusinessGrant.id)
    )
    result = []
    for row, user in rows:
        can_manage = business.can_grant(db, actor, project, row.role, row.unit_uid)
        if can_manage or business.roles(actor, project.id if project else None) & {"center", "team_lead"}:
            result.append(grant_read(row, user, can_revoke=can_manage))
    return result


@router.put("/projects/{project_uid}/team")
def save_team(project_uid: str, payload: TeamName, request: Request, db: Db, actor: Team):
    project = project_for(db, project_uid, lock=True)
    if not business.roles(actor, project.id) & {"center", "team_lead"}:
        business.forbid()
    project.team_name = payload.name.strip()
    db.commit()
    request.state.audit_summary = "保存调查专班"
    request.state.audit_details = {"project_uid": project_uid}
    return {"team_name": project.team_name}


def save_grant(db: Session, project: Project | None, actor: User, user: User, payload: GrantScope):
    db.refresh(user, with_for_update=True)
    if not user.is_active or not user.is_approved:
        raise HTTPException(status_code=400, detail="请先启用并批准该账号。")
    row, _ = business.add_grant(db, project, actor, user, payload.role, payload.unit_uid)
    db.commit()
    db.refresh(row)
    return grant_read(row, user)


@router.post("/grants")
def post_grant(payload: GrantCreate, request: Request, db: Db, actor: People):
    project = project_for(db, payload.project_uid, lock=True)
    if not business.can_grant(db, actor, project, payload.role, payload.unit_uid):
        business.forbid()
    user = auth_service.get_user_by_username(db, payload.username.strip().lower())
    if user is None:
        raise HTTPException(status_code=404, detail="账号不存在。")
    request.state.audit_summary = "授予调查业务角色"
    request.state.audit_details = {"project_uid": payload.project_uid, "role": payload.role, "unit_uid": payload.unit_uid}
    return save_grant(db, project, actor, user, payload)


@router.post("/accounts")
def post_account(payload: AccountCreate, request: Request, db: Db, actor: People):
    project = project_for(db, payload.project_uid, lock=True)
    if not business.can_grant(db, actor, project, payload.role, payload.unit_uid):
        business.forbid()
    if not can_set_personnel_department(actor, project, payload.department_uid, payload.unit_uid):
        business.forbid()
    try:
        user = auth_service.create_user(db, UserCreate(
            username=payload.username, display_name=payload.display_name,
            password=payload.password, role="participant", department_uid=payload.department_uid,
            gender=payload.gender, phone=payload.phone, job_title=payload.job_title,
        ), commit=False)
        result = save_grant(db, project, actor, user, payload)
    except (IntegrityError, auth_service.DuplicateUsernameError, ValueError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="账号已存在或账号资料无效。") from exc
    request.state.audit_summary = "创建并授权调查业务账号"
    request.state.audit_details = {"project_uid": payload.project_uid, "role": payload.role, "user_uid": user.user_uid}
    return result


@router.post("/grants/{grant_id}/revoke")
def revoke(grant_id: int, request: Request, db: Db, actor: People):
    row = db.scalar(select(BusinessGrant).where(BusinessGrant.id == grant_id).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail="授权记录不存在。")
    project = db.get(Project, row.project_id) if row.project_id is not None else None
    if not business.can_grant(db, actor, project, row.role, row.unit_uid):
        business.forbid()
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        row.revoked_by = actor.user_uid
        from app.services.collaboration import notify

        user = auth_service.get_user_by_uid(db, row.user_uid)
        if user is not None:
            notify(db, [user], "grant_removed", project.project_uid if project else user.user_uid, row.id)
        db.commit()
    request.state.audit_summary = "撤销调查业务授权"
    request.state.audit_details = {"grant_id": grant_id}
    return {"revoked": True}
