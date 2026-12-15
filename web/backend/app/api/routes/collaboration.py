from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.api.dependencies.auth import AuthContext, get_auth_context, get_current_user
from app.db.session import get_db
from app.models.auth import User
from app.models.notice import BusinessNotice
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project
from app.models.result_submission import ResultSubmission
from app.models.survey_task import SurveyTask
from app.services import access_scope, auth_service, business, collaboration, online_entry_service, survey_task_service


router = APIRouter(prefix="/collaboration", tags=["Collaboration"])
Db = Annotated[Session, Depends(get_db)]
Current = Annotated[User, Depends(get_current_user)]


@router.get("/notices")
def notices(db: Db, actor: Current):
    visible = collaboration.visible_notices(actor)
    unread = db.scalar(select(func.count()).select_from(visible.where(BusinessNotice.read_at.is_(None)).subquery()))
    rows = db.scalars(visible.order_by(BusinessNotice.id.desc()).limit(50))
    return {"unread": unread, "items": [collaboration.notice_read(row) for row in rows]}


@router.post("/notices/read")
def mark_read(db: Db, request: Request, context: Annotated[AuthContext, Depends(get_auth_context)], notice_id: int | None = None):
    if not auth_service.verify_csrf_token(context.session, request.headers.get("X-CSRF-Token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")
    visible = collaboration.visible_notices(context.user).with_only_columns(BusinessNotice.id)
    if notice_id is not None:
        visible = visible.where(BusinessNotice.id == notice_id)
    result = db.execute(update(BusinessNotice).where(BusinessNotice.id.in_(visible), BusinessNotice.read_at.is_(None))
                        .values(read_at=datetime.now(timezone.utc)))
    db.commit()
    return {"changed": result.rowcount}


@router.get("/todos")
def todos(db: Db, actor: Current):
    items = []
    visible = business.visible_task_uids(actor)
    if actor.role == "admin":
        count = db.scalar(select(func.count()).select_from(User).where(User.is_approved.is_(False)))
        if count:
            items.append(dict(title=f"{count} 项注册申请待审核", path="/users?pending=1"))
    tasks = db.execute(select(SurveyTask, Project).join(Project, Project.id == SurveyTask.project_id).where(
        SurveyTask.task_uid.in_(visible), SurveyTask.status.not_in({"closed", "cancelled"}),
    ).order_by(SurveyTask.updated_at.desc()))
    for task, project in tasks:
        if project.archive_json:
            continue
        actions = set(survey_task_service.task_actions(task, project, actor))
        labels = [("issue", "待分派"), ("start", "待办理"), ("request_close", "办理中"), ("close", "待确认办结")]
        if label := next((label for action, label in labels if action in actions), None):
            items.append(dict(title=f"{label} · {task.task_name}", path=f"/tasks?task_uid={task.task_uid}"))
    entries = select(OnlineSurveyEntry, SurveyTask, Project).join(SurveyTask, SurveyTask.task_uid == OnlineSurveyEntry.task_uid).join(
        Project, Project.id == SurveyTask.project_id).where(OnlineSurveyEntry.task_uid.in_(visible),
                                                         OnlineSurveyEntry.status.in_({"submitted", "rejected"}))
    if scope := access_scope.office_scope(actor):
        entries = entries.where(OnlineSurveyEntry.organization_unit_uid == scope)
    for entry, task, project in db.execute(entries.order_by(OnlineSurveyEntry.updated_at.desc())):
        name = entry.asset_name or entry.form_name
        if online_entry_service.can_review(entry, task, project, actor):
            items.append(dict(title=f"待审核 · {name}", path=f"/online-reviews?entry_uid={entry.entry_uid}"))
        if entry.status == "rejected" and entry.created_by_user_uid == actor.user_uid and (not project.archive_json or entry.revision_base_sha256):
            items.append(dict(title=f"退回待修改 · {name}", path=f"/online-entry?entry_uid={entry.entry_uid}"))
    if actor.role in {"admin", "reviewer"} or business.is_center(actor):
        packages = db.scalars(select(ResultSubmission).where(business.submission_filter(actor),
            ResultSubmission.status.in_({"preflight_passed", "reviewing"}), ResultSubmission.uploader_user_uid != actor.user_uid))
        for row in packages:
            try:
                business.require_result_operation(db, actor, row, legacy_roles={"admin", "reviewer"})
            except HTTPException:
                continue
            items.append(dict(title=f"待审核 · {row.result_name}", path=f"/results/{row.submission_uid}"))
    return {"items": items[:60]}
