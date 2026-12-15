from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator
from typing import Annotated


UserRole = Literal["admin", "manager", "reviewer", "viewer", "participant"]
StandingDuty = Literal["center", "department_head", "office_head", "staff"]
ProjectRole = Literal["team_lead", "team_member", "department_head", "office_head", "surveyor", "reader"]
DepartmentUid = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]


class SelfProfile(BaseModel):
    gender: Literal["male", "female", "undisclosed"] | None = None
    phone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] | None = None


class ProfileFields(SelfProfile):
    department_uid: DepartmentUid | None = None
    job_title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = None


def normalize_username(value: str) -> str:
    value = value.strip().lower()
    if not value:
        raise ValueError("username cannot be empty")
    if not value.replace("_", "").replace("-", "").isalnum():
        raise ValueError("username supports letters, numbers, underscore and hyphen only")
    return value


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        return normalize_username(value)


class RegisterRequest(ProfileFields):
    username: str = Field(min_length=3, max_length=80)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=8, max_length=128)
    invite_code: str | None = Field(default=None, max_length=100)
    requested_duty: StandingDuty | None = None

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        return normalize_username(value)

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("display_name cannot be empty")
        return value


class UserRead(ProfileFields):
    user_uid: str
    username: str
    display_name: str
    role: UserRole
    is_active: bool
    is_approved: bool = True
    office_scope_uid: str | None = None
    last_login_at: datetime | None
    created_at: datetime
    standing_duty: StandingDuty | None = None
    requested_duty: StandingDuty | None = None


class AuthMeResponse(UserRead):
    permissions: list[str]
    business_roles: list[str] = Field(default_factory=list)
    assignments: list[dict] = Field(default_factory=list)


class LoginResponse(BaseModel):
    user: AuthMeResponse
    csrf_token: str


class CsrfResponse(BaseModel):
    csrf_token: str


class UserCreate(ProfileFields):
    username: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=6, max_length=128)
    role: UserRole = "participant"
    standing_duty: StandingDuty | None = None
    is_active: bool = True
    office_scope_uid: str | None = Field(default=None, min_length=32, max_length=32)

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        return normalize_username(value)

    @field_validator("display_name")
    @classmethod
    def validate_display_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("display_name cannot be empty")
        return value


class UserUpdate(ProfileFields):
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    role: UserRole | None = None
    is_active: bool | None = None
    office_scope_uid: str | None = Field(default=None, min_length=32, max_length=32)
    standing_duty: StandingDuty | None = None


class PendingUserSelection(BaseModel):
    user_uids: list[str] = Field(min_length=1, max_length=200)

    @field_validator("user_uids")
    @classmethod
    def unique_user_uids(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)):
            raise ValueError("user_uids must be unique")
        if any(len(value) != 32 or not all(char in "0123456789abcdef" for char in value.lower()) for value in values):
            raise ValueError("user_uids must contain valid user identifiers")
        return values


class UserBatchApprove(PendingUserSelection):
    role: Literal["manager", "reviewer", "viewer", "participant"] = "participant"
    office_scope_uid: str | None = Field(default=None, min_length=32, max_length=32)
    department_uid: DepartmentUid | None = None
    standing_duty: StandingDuty | None = None
    project_uid: DepartmentUid | None = None
    project_role: ProjectRole | None = None
    project_unit_uid: DepartmentUid | None = None


class UserBatchDismiss(PendingUserSelection):
    pass


class InviteCreate(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    role: Literal["manager", "reviewer", "viewer", "participant"] = "participant"
    max_uses: int = Field(default=20, ge=1, le=200)
    valid_days: int = Field(default=7, ge=1, le=30)
    office_scope_uid: str | None = Field(default=None, min_length=32, max_length=32)
    department_uid: DepartmentUid | None = None
    standing_duty: StandingDuty | None = None
    project_uid: DepartmentUid | None = None
    project_role: ProjectRole | None = None
    project_unit_uid: DepartmentUid | None = None

    @field_validator("label")
    @classmethod
    def normalize_label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("邀请用途不能为空")
        return value


class InviteRead(BaseModel):
    invite_uid: str
    code_prefix: str
    label: str
    role: Literal["manager", "reviewer", "viewer", "participant"]
    office_scope_uid: str | None
    max_uses: int
    used_count: int
    expires_at: datetime
    revoked_at: datetime | None
    created_by_username: str
    created_at: datetime
    department_uid: DepartmentUid | None = None
    standing_duty: StandingDuty | None = None
    project_uid: DepartmentUid | None = None
    project_role: ProjectRole | None = None
    project_unit_uid: DepartmentUid | None = None


class InviteCreated(InviteRead):
    code: str


class PasswordResetRequest(BaseModel):
    new_password: str = Field(min_length=6, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=6, max_length=128)
