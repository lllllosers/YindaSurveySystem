from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies.auth import require_permission
from app.db.session import get_db
from app.models.auth import User
from app.models.business import BusinessGrant
from app.models.master_data import MasterDepartment, MasterOffice
from app.models.project import Project
from app.schemas.auth import UserCreate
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


class AccountCreate(GrantCreate):
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=128)


class TeamName(BaseModel):
    name: str = Field(min_length=1, max_length=160, pattern=r"\S")


def project_for(db: Session, uid: str | None, *, lock: bool = False) -> Project | None:
    if uid is None:
        return None
    query = select(Project).where(Project.project_uid == uid, Project.managed.is_(True))
    project = db.scalar(query.with_for_update() if lock else query)
    if project is None:
        raise HTTPException(status_code=404, detail="调查项目不存在。")
    return project


def allowed(db: Session, actor: User, project: Project | None, role: str, unit_uid: str | None) -> bool:
    if project is None:
        return actor.role == "admin" and role == "center" and unit_uid is None
    if role == "center":
        return False
    if role in DEPARTMENT_ROLES:
        unit = db.scalar(select(MasterDepartment).where(MasterDepartment.stable_uid == unit_uid))
        if unit is None:
            return False
    elif role in OFFICE_ROLES:
        office = db.scalar(select(MasterOffice).where(MasterOffice.stable_uid == unit_uid))
        if office is None:
            return False
    elif unit_uid is not None:
        return False
    if actor.role == "admin" or business.is_center(actor):
        return True
    if role != "team_lead" and "team_lead" in business.roles(actor, project.id):
        return True
    if role in OFFICE_ROLES and "department_head" in business.roles(actor, project.id, office.parent_department_uid):
        return True
    return role == "surveyor" and "office_head" in business.roles(actor, project.id, unit_uid)


def grant_read(row: BusinessGrant, user: User, *, can_revoke: bool = True) -> dict:
    return {
        "id": row.id, "user_uid": user.user_uid, "username": user.username,
        "display_name": user.display_name, "role": row.role, "unit_uid": row.unit_uid,
        "granted_at": row.granted_at, "revoked_at": row.revoked_at, "can_revoke": can_revoke,
    }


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
        can_manage = allowed(db, actor, project, row.role, row.unit_uid)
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
    if not user.is_active or not user.is_approved:
        raise HTTPException(status_code=400, detail="请先启用并批准该账号。")
    project_id = project.id if project else None
    # Lock the target account to serialize repeated grants, including the global grant.
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    row = db.scalar(select(BusinessGrant).where(
        BusinessGrant.project_id == project_id, BusinessGrant.user_uid == user.user_uid,
        BusinessGrant.role == payload.role, BusinessGrant.unit_uid == payload.unit_uid,
        BusinessGrant.revoked_at.is_(None),
    ))
    if row is None:
        row = BusinessGrant(project_id=project_id, user_uid=user.user_uid,
                            role=payload.role, unit_uid=payload.unit_uid, granted_by=actor.user_uid)
        db.add(row)
    db.commit()
    db.refresh(row)
    return grant_read(row, user)


@router.post("/grants")
def post_grant(payload: GrantCreate, request: Request, db: Db, actor: People):
    project = project_for(db, payload.project_uid, lock=True)
    if not allowed(db, actor, project, payload.role, payload.unit_uid):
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
    if not allowed(db, actor, project, payload.role, payload.unit_uid):
        business.forbid()
    try:
        user = auth_service.create_user(db, UserCreate(
            username=payload.username, display_name=payload.display_name,
            password=payload.password, role="participant",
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
    if not allowed(db, actor, project, row.role, row.unit_uid):
        business.forbid()
    if row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        row.revoked_by = actor.user_uid
        db.commit()
    request.state.audit_summary = "撤销调查业务授权"
    request.state.audit_details = {"grant_id": grant_id}
    return {"revoked": True}
