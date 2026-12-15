from io import BytesIO
from uuid import uuid4

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import delete, select

from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models.auth import RegistrationInvite, User
from app.models.business import BusinessGrant
from app.models.project import Project
from app.services.master_data_service import get_snapshot
from tests.auth_helpers import TEST_PASSWORD, create_test_user, login_client


API = "/api/v1"


def test_onboarding_profile_and_project_grants(monkeypatch, request):
    monkeypatch.setattr(settings, "registration_mode", "open")
    admin, center = (create_test_user(role) for role in ("admin", "participant"))
    names = [admin.username, center.username]
    project_name = f"RC2-{uuid4().hex}"

    def cleanup():
        with SessionLocal() as db:
            users = select(User.user_uid).where(User.username.in_(names))
            db.execute(delete(BusinessGrant).where(BusinessGrant.user_uid.in_(users)))
            db.execute(delete(RegistrationInvite).where(RegistrationInvite.created_by_username == admin.username))
            db.execute(delete(Project).where(Project.name == project_name))
            db.execute(delete(User).where(User.username.in_(names)))
            db.commit()

    request.addfinalizer(cleanup)
    control, leader, applicant = TestClient(app), TestClient(app), TestClient(app)
    admin_headers = {"X-CSRF-Token": login_client(control, admin.username)}
    lead_headers = {"X-CSRF-Token": login_client(leader, center.username)}
    assert control.post(API + "/business/grants", headers=admin_headers,
                        json={"username": center.username, "role": "center"}).status_code == 200
    project = leader.post(API + "/projects", headers=lead_headers, json={"name": project_name})
    assert project.status_code == 201, project.text
    project_uid = project.json()["project_uid"]
    office = get_snapshot().offices[0]
    person = {"username": "apply-" + uuid4().hex, "display_name": "模拟申请人", "password": TEST_PASSWORD,
              "department_uid": office.stable_uid, "requested_duty": "center", "phone": "01000000123"}
    names.append(person["username"])
    assert applicant.post(API + "/auth/register", json=person).status_code == 201
    users = control.get(API + "/users").json()
    pending = next(row for row in users if row["username"] == person["username"])
    assert pending["requested_duty"] == "center" and not pending["is_approved"]
    assert control.post(API + "/users/batch-approve", headers=admin_headers,
                        json={"user_uids": [pending["user_uid"]], "standing_duty": "staff"}).status_code == 200
    p_headers = {"X-CSRF-Token": login_client(applicant, person["username"])}
    profile = applicant.patch(API + "/auth/me", headers=p_headers,
                              json={"phone": "01000000999", "standing_duty": "center", "department_uid": None}).json()
    assert profile["phone"] == "01000000999" and profile["standing_duty"] == "staff"
    assert profile["department_uid"] == office.stable_uid and profile["assignments"] == []
    grant = {"user_uids": [pending["user_uid"]], "project_uid": project_uid, "role": "surveyor", "unit_uid": office.stable_uid}
    denied = applicant.post(API + "/business/grants/batch", headers=p_headers, json={**grant, "confirm": True})
    assert denied.status_code == 403
    for confirm, status in ((False, "ready"), (True, "granted"), (True, "duplicate")):
        result = control.post(API + "/business/grants/batch", headers=admin_headers, json={**grant, "confirm": confirm})
        assert result.status_code == 200 and result.json()[0]["status"] == status, result.text
    assert len(applicant.get(API + "/auth/me").json()["assignments"]) == 1
    directory = control.get(API + "/business/personnel", params={"search": person["username"]}).json()
    assert directory[0]["department_uid"] == office.stable_uid and "phone" not in directory[0]
    assert applicant.post(API + "/auth/change-password", headers=p_headers,
        json={"current_password": TEST_PASSWORD, "new_password": "RC2-password-2"}).status_code == 204
    assert applicant.get(API + "/auth/me").status_code == 401
    assert applicant.post(API + "/auth/login", json={"username": person["username"], "password": "RC2-password-2"}).status_code == 200

    invite = control.post(API + "/users/invites", headers=admin_headers, json={
        "label": "RC2 模拟邀请", "max_uses": 1, "department_uid": office.stable_uid, "standing_duty": "staff",
        "project_uid": project_uid, "project_role": "surveyor", "project_unit_uid": office.stable_uid,
    })
    assert invite.status_code == 201, invite.text
    monkeypatch.setattr(settings, "registration_mode", "invite_only")
    guest = TestClient(app)
    invitee = {**person, "username": "invite-" + uuid4().hex, "invite_code": invite.json()["code"], "department_uid": None}
    names.append(invitee["username"])
    assert guest.post(API + "/auth/register", json=invitee).status_code == 201
    login_client(guest, invitee["username"])
    me = guest.get(API + "/auth/me").json()
    assert me["department_uid"] == office.stable_uid and me["assignments"][0]["role"] == "surveyor"

    template = control.get(API + "/users/roster-template")
    assert template.status_code == 200
    source = load_workbook(BytesIO(template.content))
    roster_name = "roster-" + uuid4().hex
    names.append(roster_name)
    source.active.append((roster_name, "模拟名册人员", None, office.name, None, "00123"))
    source.active.append((invitee["username"], "重复账号", None, office.name, None, None))
    buffer = BytesIO()
    source.save(buffer)
    for confirm, expected in ((False, "ready"), (True, "created")):
        result = control.post(API + "/users/roster", params={"confirm": confirm}, headers=admin_headers,
                              files={"file": ("roster.xlsx", buffer.getvalue())})
        assert result.status_code == 200, result.text
        assert [row["status"] for row in result.json()] == [expected, "duplicate"]
