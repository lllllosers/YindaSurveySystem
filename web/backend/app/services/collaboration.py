from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from app.models.auth import User
from app.models.business import BusinessGrant
from app.models.notice import BusinessNotice
from app.models.online_entry import OnlineSurveyEntry
from app.models.project import Project
from app.models.result_submission import ResultSubmission
from app.models.survey_task import SurveyTask
from app.services import access_scope, business


TITLES = {
    "task_issued": "有新调查任务", "task_reassigned": "调查任务责任人已调整",
    "task_request_close": "调查任务申请办结", "task_close": "调查任务已办结",
    "task_return": "办结申请已退回", "entry_review": "收到待审核调查记录",
    "entry_progress": "调查记录已通过本级审核", "entry_rejected": "调查记录已退回修改",
    "entry_imported": "调查成果已审核入库", "grant_added": "调查业务授权已更新",
    "grant_removed": "调查业务授权已撤销",
    "package_review": "收到待审核 Desktop 成果包", "package_accepted": "Desktop 成果包审核接收",
    "package_rejected": "Desktop 成果包已退回", "package_imported": "Desktop 成果包已正式入库",
}


def active_users(db, where):
    return db.scalars(select(User).where(User.is_active.is_(True), User.is_approved.is_(True), where))


def participants(db, project):
    assignments = select(BusinessGrant.user_uid).where(
        BusinessGrant.revoked_at.is_(None), or_(BusinessGrant.project_id == project.id, BusinessGrant.role == "center"),
    )
    where = User.user_uid.in_(assignments)
    if not project.managed:
        where = or_(where, User.role.in_(("admin", "manager", "reviewer")))
    return active_users(db, where)


def notify(db, users, kind: str, uid: str, occurrence):
    key = f"{kind}:{uid}:{occurrence}"
    values = [dict(recipient_id=user.id, event_key=key, kind=kind, object_uid=uid)
              for user in users if user.is_active and user.is_approved]
    if values:
        db.execute(insert(BusinessNotice).values(values).on_conflict_do_nothing(
            constraint="uq_business_notice_recipient_event"
        ))


def task_event(db, task, project, action: str, stamp):
    if not project.managed:
        return
    authorized = business.can_dispatch if action == "request_close" else business.can_handle
    notify(db, (user for user in participants(db, project) if authorized(user, task)),
           f"task_{action}", task.task_uid, stamp)


def entry_event(db, entry, task, project, submitted: bool = False):
    from app.services.online_entry_service import can_review

    stamp = f"{entry.revision_no}:{entry.review_stage or entry.status}"
    if entry.status == "submitted":
        notify(db, (user for user in participants(db, project)
                    if (not access_scope.office_scope(user) or access_scope.office_scope(user) == entry.organization_unit_uid)
                    and can_review(entry, task, project, user)), "entry_review", entry.entry_uid, stamp)
    if not submitted:
        owners = active_users(db, User.user_uid.in_({entry.created_by_user_uid, entry.submitted_by_user_uid}))
        kind = {"submitted": "entry_progress", "rejected": "entry_rejected", "imported": "entry_imported"}[entry.status]
        notify(db, owners, kind, entry.entry_uid, stamp)


def visible_notices(user):
    tasks = business.visible_task_uids(user)
    entries = select(OnlineSurveyEntry.entry_uid).where(OnlineSurveyEntry.task_uid.in_(tasks))
    if scope := access_scope.office_scope(user):
        entries = entries.where(OnlineSurveyEntry.organization_unit_uid == scope)
    return select(BusinessNotice).where(BusinessNotice.recipient_id == user.id, or_(
        BusinessNotice.kind.startswith("grant_"),
        BusinessNotice.kind.startswith("task_") & BusinessNotice.object_uid.in_(tasks),
        BusinessNotice.kind.startswith("entry_") & BusinessNotice.object_uid.in_(entries),
        BusinessNotice.kind.startswith("package_") & BusinessNotice.object_uid.in_(
            select(ResultSubmission.submission_uid).where(business.submission_filter(user))
        ),
    ))


def package_event(db, row):
    status = {"preflight_passed": "review", "accepted": "accepted", "rejected": "rejected", "imported": "imported"}.get(row.status)
    if status is None:
        return
    if status == "review":
        project = db.scalar(select(Project).where(Project.project_uid == row.project_uid))
        if project is None:
            return
        users = (user for user in participants(db, project) if user.user_uid != row.uploader_user_uid and
                 (business.is_center(user) if project.managed else user.role in {"admin", "manager", "reviewer"}) and
                 db.scalar(select(ResultSubmission.id).where(ResultSubmission.id == row.id, business.submission_filter(user))))
    else:
        users = active_users(db, User.user_uid == row.uploader_user_uid)
    notify(db, users, f"package_{status}", row.submission_uid, row.file_sha256)


def notice_read(row):
    if row.kind.startswith("task_"):
        path = f"/tasks?task_uid={row.object_uid}"
    elif row.kind == "entry_review":
        path = f"/online-reviews?entry_uid={row.object_uid}"
    elif row.kind.startswith("entry_"):
        path = f"/online-entry?entry_uid={row.object_uid}"
    elif row.kind.startswith("package_"):
        path = f"/results/{row.object_uid}"
    else:
        path = "/profile"
    return dict(id=row.id, title=TITLES[row.kind], path=path, read=row.read_at is not None, created_at=row.created_at)
