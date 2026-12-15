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
from app.services.auth_service import HEADQUARTERS_UID
from app.services.master_data_service import get_snapshot
from tests.auth_helpers import TEST_PASSWORD, create_test_user, login_client


API = "/api/v1"


def test_onboarding_profile_and_project_grants(monkeypatch, request):
    monkeypatch.setattr(settings, "registration_mode", "open")
    admin, center = (create_test_user(role) for role in ("admin", "participant"))
    names = [admin.username, center.username]
    project_name = f"人员归属-{uuid4().hex}"

    def cleanup():
        with SessionLocal() as db:
            users = select(User.user_uid).where(User.username.in_(names))
            db.execute(delete(BusinessGrant).where(BusinessGrant.user_uid.in_(users)))
            db.execute(delete(RegistrationInvite).where(RegistrationInvite.created_by_username.in_(names)))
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
    master = get_snapshot()
    office = master.offices[0]
    responsibility = next(row for row in master.departments if row.master_key == office.parent_master_key)
    public_choices = applicant.get(API + "/auth/registration-departments").json()
    assert {"uid": HEADQUARTERS_UID, "name": "机关", "kind": "headquarters"} in public_choices
    assert any(row["uid"] == office.stable_uid for row in public_choices)
    assert all(row.stable_uid != HEADQUARTERS_UID for row in [*master.departments, *master.offices])
    person = {"username": "apply-" + uuid4().hex, "display_name": "模拟申请人", "password": TEST_PASSWORD,
              "department_uid": HEADQUARTERS_UID, "requested_duty": "center", "phone": "01000000123"}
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
    assert profile["department_uid"] == HEADQUARTERS_UID and profile["assignments"] == []
    grant = {"user_uids": [pending["user_uid"]], "project_uid": project_uid,
             "role": "team_member", "unit_uid": responsibility.stable_uid}
    denied = applicant.post(API + "/business/grants/batch", headers=p_headers, json={**grant, "confirm": True})
    assert denied.status_code == 403
    for confirm, status in ((False, "ready"), (True, "granted"), (True, "duplicate")):
        result = control.post(API + "/business/grants/batch", headers=admin_headers, json={**grant, "confirm": confirm})
        assert result.status_code == 200 and result.json()[0]["status"] == status, result.text
    me = applicant.get(API + "/auth/me").json()
    assert me["department_uid"] == HEADQUARTERS_UID and me["assignments"][0]["unit_uid"] == responsibility.stable_uid
    directory = control.get(API + "/business/personnel",
                            params={"search": person["username"], "department_uid": HEADQUARTERS_UID}).json()
    assert directory[0]["department_uid"] == HEADQUARTERS_UID and "phone" not in directory[0]
    assert control.get(API + "/business/personnel",
                       params={"search": person["username"], "department_uid": office.stable_uid}).json() == []
    assert control.post(API + "/business/grants/batch", headers=admin_headers,
                        json={**grant, "unit_uid": HEADQUARTERS_UID, "confirm": True}).status_code == 403
    assert applicant.post(API + "/auth/change-password", headers=p_headers,
        json={"current_password": TEST_PASSWORD, "new_password": "RC2-password-2"}).status_code == 204
    assert applicant.get(API + "/auth/me").status_code == 401
    assert applicant.post(API + "/auth/login", json={"username": person["username"], "password": "RC2-password-2"}).status_code == 200

    invite = leader.post(API + "/business/invites", headers=lead_headers, json={
        "label": "机关人员模拟邀请", "max_uses": 1, "department_uid": HEADQUARTERS_UID, "standing_duty": "staff",
        "project_uid": project_uid, "project_role": "team_member", "project_unit_uid": responsibility.stable_uid,
    })
    assert invite.status_code == 201, invite.text
    monkeypatch.setattr(settings, "registration_mode", "invite_only")
    guest = TestClient(app)
    invitee = {**person, "username": "invite-" + uuid4().hex, "invite_code": invite.json()["code"], "department_uid": None}
    names.append(invitee["username"])
    assert guest.post(API + "/auth/register", json=invitee).status_code == 201
    login_client(guest, invitee["username"])
    me = guest.get(API + "/auth/me").json()
    assert me["department_uid"] == HEADQUARTERS_UID and me["assignments"][0]["role"] == "team_member"

    legacy = {**person, "username": "office-" + uuid4().hex, "role": "office_head",
              "department_uid": office.stable_uid, "unit_uid": office.stable_uid, "project_uid": project_uid}
    names.append(legacy["username"])
    assert leader.post(API + "/business/accounts", headers=lead_headers, json=legacy).status_code == 200
    local = TestClient(app)
    local_headers = {"X-CSRF-Token": login_client(local, legacy["username"])}
    local_me = local.get(API + "/auth/me").json()
    assert local_me["department_uid"] == office.stable_uid and local_me["assignments"][0]["role"] == "office_head"
    assert local.post(API + "/business/accounts", headers=local_headers, json={
        **legacy, "username": "denied-" + uuid4().hex, "role": "surveyor", "department_uid": HEADQUARTERS_UID,
    }).status_code == 403
    assert local.get(API + "/business/personnel", params={"project_uid": project_uid, "role": "surveyor",
        "unit_uid": office.stable_uid, "department_uid": HEADQUARTERS_UID}).json() == []

    template = control.get(API + "/users/roster-template")
    assert template.status_code == 200
    source = load_workbook(BytesIO(template.content))
    roster_name = "roster-" + uuid4().hex
    names.append(roster_name)
    source.active.append((roster_name, "模拟名册人员", None, "机关", None, "00123"))
    source.active.append((invitee["username"], "重复账号", None, office.name, None, None))
    buffer = BytesIO()
    source.save(buffer)
    for confirm, expected in ((False, "ready"), (True, "created")):
        result = control.post(API + "/users/roster", params={"confirm": confirm}, headers=admin_headers,
                              files={"file": ("roster.xlsx", buffer.getvalue())})
        assert result.status_code == 200, result.text
        assert [row["status"] for row in result.json()] == [expected, "duplicate"]
    users = control.get(API + "/users").json()
    assert next(row for row in users if row["username"] == roster_name)["department_uid"] == HEADQUARTERS_UID
