"""API contracts (Pydantic v2). camelCase on the wire to match the brief's payload
(``employeeName``, ``fromDate``...), snake_case in Python. These models are the single
source of truth: the frontend's TypeScript types are generated from the OpenAPI spec."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, EmailStr, Field
from pydantic.alias_generators import to_camel

from app.domain.enums import Action, Channel, LeaveStatus, Role, StepDecision


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


# ---- auth -------------------------------------------------------------------
class LoginIn(ApiModel):
    """Sign-in is scoped to a workspace.

    E-mail alone is not an identity here: it is unique *within* an organisation, so the
    same person can be in two customers' workspaces with one address (D-102).
    """

    workspace: str = Field(
        min_length=1, max_length=63, description="The organisation's workspace address (slug)."
    )
    email: EmailStr
    password: str = Field(min_length=1)


class OrgOut(ApiModel):
    id: int
    name: str
    slug: str
    timezone: str
    industry_preset: str | None = None


class OrgSettingsOut(OrgOut):
    escalation_threshold_days: int
    max_span_days: int
    max_advance_days: int
    max_upload_mb: int
    max_documents: int
    min_team_available_ratio: float


class OrgSettingsIn(ApiModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    timezone: str | None = None
    escalation_threshold_days: int | None = Field(default=None, ge=1, le=365)
    max_span_days: int | None = Field(default=None, ge=1, le=365)
    max_advance_days: int | None = Field(default=None, ge=1, le=1095)
    max_upload_mb: int | None = Field(default=None, ge=1, le=100)
    max_documents: int | None = Field(default=None, ge=1, le=20)
    min_team_available_ratio: float | None = Field(default=None, ge=0, le=1)


class SignupIn(ApiModel):
    """Create a workspace and its first HR administrator."""

    organization_name: str = Field(min_length=2, max_length=160)
    workspace: str | None = Field(
        default=None,
        min_length=3,
        max_length=63,
        description="Preferred workspace address. Derived from the company name if omitted.",
    )
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    timezone: str | None = None
    industry_preset: str | None = Field(default=None, max_length=40)


class AcceptInviteIn(ApiModel):
    token: str = Field(min_length=10, max_length=256)
    password: str = Field(min_length=10, max_length=128)


class UserOut(ApiModel):
    id: int
    name: str
    email: str
    role: Role
    title: str | None = None
    department: str | None = None
    manager_name: str | None = None
    delegate_id: int | None = None
    delegate_name: str | None = None
    is_approver: bool = False
    organization: OrgOut | None = None


class TokenOut(ApiModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class DemoAccount(ApiModel):
    name: str
    email: str
    workspace: str
    role: Role
    title: str | None
    password: str
    blurb: str


# ---- leave ------------------------------------------------------------------
class LeaveCreate(ApiModel):
    """JSON form of a submission (used by the AI assistant). The HTTP endpoint accepts the
    same fields as multipart so documents can be attached in one request."""

    from_date: date
    to_date: date
    reason: str = Field(max_length=500)


class StepOut(ApiModel):
    level: int
    approver_id: int
    approver_name: str
    approver_role: Role
    decision: StepDecision
    comment: str | None
    decided_at: datetime | None
    acted_by_name: str | None = None  # set when a delegate decided


class AttachmentOut(ApiModel):
    id: int
    filename: str
    content_type: str
    size: int
    created_at: datetime
    verification: str = "PENDING"
    verification_note: str | None = None
    ai_check: dict[str, Any] | None = None


class CommentOut(ApiModel):
    id: int
    author_name: str
    author_role: Role
    kind: str
    body: str
    created_at: datetime


class LeaveSummary(ApiModel):
    id: int
    employee_id: int
    employee_name: str
    department: str | None
    from_date: date
    to_date: date
    total_days: int
    working_days: int
    reason: str
    status: LeaveStatus
    requires_documents: bool
    current_level: int | None
    channel: Channel
    version: int
    created_at: datetime
    updated_at: datetime
    attachment_count: int = 0
    blackout_name: str | None = None
    flagged_documents: int = 0


class LeaveDetail(LeaveSummary):
    steps: list[StepOut]
    attachments: list[AttachmentOut]
    comments: list[CommentOut]
    allowed_actions: list[Action] = Field(
        description="Actions the *current viewer* may perform - the UI renders only these."
    )


class DecisionIn(ApiModel):
    comment: str | None = Field(default=None, max_length=1000)
    version: int | None = Field(
        default=None, description="Version the approver was looking at (optimistic lock)."
    )


class PolicyOut(ApiModel):
    escalation_threshold_days: int
    max_span_days: int
    max_advance_days: int
    max_upload_mb: int
    max_documents: int
    allowed_document_types: list[str]


# ---- people & departments (administration) ----------------------------------
class PersonOut(ApiModel):
    id: int
    name: str
    email: str
    role: Role
    title: str | None = None
    employee_code: str | None = None
    department_id: int | None = None
    department: str | None = None
    manager_id: int | None = None
    manager_name: str | None = None
    is_active: bool = True
    joined_on: date | None = None
    has_password: bool = True


class PersonIn(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    role: Role = Role.EMPLOYEE
    title: str | None = Field(default=None, max_length=120)
    employee_code: str | None = Field(default=None, max_length=40)
    manager_id: int | None = None
    department_id: int | None = None
    joined_on: date | None = None
    password: str | None = Field(
        default=None,
        min_length=10,
        max_length=128,
        description="Set a password directly instead of sending an invitation.",
    )


class PersonPatch(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    email: EmailStr | None = None
    role: Role | None = None
    title: str | None = Field(default=None, max_length=120)
    employee_code: str | None = Field(default=None, max_length=40)
    manager_id: int | None = None
    department_id: int | None = None
    joined_on: date | None = None
    is_active: bool | None = None


class PersonCreatedOut(ApiModel):
    person: PersonOut
    invitation_token: str | None = Field(
        default=None,
        description="Present when the person was invited. Until e-mail delivery exists "
        "this is returned so the administrator can pass on the link.",
    )


class DepartmentOut(ApiModel):
    id: int
    name: str
    hod_id: int | None = None
    hod_name: str | None = None
    member_count: int = 0


class DepartmentIn(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    hod_id: int | None = None


class DepartmentPatch(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    hod_id: int | None = None
    clear_hod: bool = False


class OrgOverviewOut(ApiModel):
    people: int
    active_people: int
    pending_invitations: int
    departments: int
    leave_requests: int


class AuditOut(ApiModel):
    id: int
    actor_name: str | None
    channel: Channel
    action: str
    entity: str
    entity_id: int | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    meta: dict[str, Any] | None
    correlation_id: str | None
    created_at: datetime


class StatsOut(ApiModel):
    by_status: dict[str, int]
    total: int
    pending_over_48h: int
    via_assistant: int


T = TypeVar("T")


class Page(ApiModel, Generic[T]):
    items: list[T]
    total: int
