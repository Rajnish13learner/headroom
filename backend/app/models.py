"""ORM models (SQLAlchemy 2.0 typed declarative).

Every table except ``organizations`` is tenant-owned: it carries ``org_id``, it is covered
by an RLS policy (see the tenancy migration), and **every unique constraint on it includes
``org_id``**. That last point is a correctness requirement, not tidiness: Postgres checks
unique and foreign-key constraints *without* applying row security, so a globally unique
``users.email`` would answer "does this person work at another customer?" through a
duplicate-key error. Scoping the constraint to the organisation closes that channel, at the
cost of making e-mail ambiguous across tenants - which is why sign-in takes a workspace
slug (D-102).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    literal_column,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, ExcludeConstraint
from sqlalchemy.orm import Mapped, declared_attr, mapped_column, relationship

from app.core.db import Base, TimestampMixin
from app.domain.enums import Channel, LeaveStatus, Role, StepDecision


def _enum(e: type) -> Enum:
    # VARCHAR + CHECK instead of native PG enums: adding a status later is a trivial migration.
    return Enum(e, native_enum=False, length=32, validate_strings=True)


class OrgScoped:
    """Mixin for tenant-owned tables.

    ``ondelete="CASCADE"`` means deleting an organisation removes its data outright; there
    is no cross-tenant row that could be orphaned by it.
    """

    @declared_attr
    @classmethod
    def org_id(cls) -> Mapped[int]:
        return mapped_column(
            ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
        )


class Organization(TimestampMixin, Base):
    """A customer. The only table without ``org_id`` - it *is* the tenant.

    Policy lives here as columns rather than environment variables, so two customers on one
    deployment can run different rules (D-103). Phase 2 moves the per-leave-type parts of
    policy into their own tables; these are the organisation-wide defaults.
    """

    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    # Workspace identifier used at sign-in and (later) as a subdomain.
    slug: Mapped[str] = mapped_column(String(63), unique=True, index=True)
    is_active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))

    # Which industry preset the organisation was created from: shapes the vocabulary and
    # the default capacity/freeze/evidence rules. NULL = the neutral default.
    industry_preset: Mapped[str | None] = mapped_column(String(40))

    # "Today" is evaluated here, not in UTC: a Kolkata user applying at 00:30 must not be
    # told their leave starts in the past. Per-location overrides arrive in Phase 2.
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")

    # --- policy (organisation-wide defaults) ---
    escalation_threshold_days: Mapped[int] = mapped_column(
        Integer, default=3, server_default="3"
    )
    max_span_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    max_advance_days: Mapped[int] = mapped_column(Integer, default=365, server_default="365")
    max_upload_mb: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    max_documents: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    min_team_available_ratio: Mapped[float] = mapped_column(
        Numeric(4, 3), default=0.5, server_default="0.5"
    )

    departments: Mapped[list[Department]] = relationship(
        back_populates="organization", cascade="all, delete-orphan"
    )


class Department(OrgScoped, Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("org_id", "name", name="uq_departments_org_id_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    hod_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", use_alter=True, ondelete="SET NULL")
    )

    hod: Mapped[User | None] = relationship(foreign_keys=[hod_id])
    organization: Mapped[Organization] = relationship(back_populates="departments")


class User(OrgScoped, TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        # Org-scoped, not global: see the module docstring.
        UniqueConstraint("org_id", "email", name="uq_users_org_id_email"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254))
    # NULL until an invited user sets a password: an invited-but-not-joined account exists
    # in the org chart (so it can be made someone's manager) but cannot sign in.
    password_hash: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(_enum(Role), default=Role.EMPLOYEE)
    title: Mapped[str | None] = mapped_column(String(120))
    employee_code: Mapped[str | None] = mapped_column(String(40))
    manager_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL")
    )
    # Deactivated users keep their history and their place in the audit trail; they simply
    # cannot sign in and are excluded from approver routing and capacity counts.
    is_active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
    joined_on: Mapped[date | None] = mapped_column(Date)

    # Out-of-office delegate: acts on this user's approvals while they are on approved leave.
    delegate_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    manager: Mapped[User | None] = relationship(remote_side=[id], foreign_keys=[manager_id])
    delegate: Mapped[User | None] = relationship(remote_side=[id], foreign_keys=[delegate_id])
    department: Mapped[Department | None] = relationship(foreign_keys=[department_id])
    organization: Mapped[Organization] = relationship()


class LeaveRequest(OrgScoped, TimestampMixin, Base):
    __tablename__ = "leave_requests"
    __table_args__ = (
        CheckConstraint("to_date >= from_date", name="date_order"),
        CheckConstraint("total_days > 0", name="positive_days"),
        # The DB itself guarantees no overlapping *active* leave per employee, even under
        # concurrent submissions. ``org_id`` is an equality member so the constraint's own
        # index is tenant-leading and its violations can't describe another tenant's rows.
        # Requires the btree_gist extension.
        ExcludeConstraint(
            ("org_id", "="),
            ("employee_id", "="),
            (
                func.daterange(
                    literal_column("from_date"), literal_column("to_date"), literal_column("'[]'")
                ),
                "&&",
            ),
            name="no_overlapping_active_leave",
            using="gist",
            where=text("status NOT IN ('REJECTED', 'CANCELLED')"),
        ),
        Index("ix_leave_requests_org_id_status", "org_id", "status"),
        Index("ix_leave_requests_org_id_employee_id", "org_id", "employee_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    from_date: Mapped[date] = mapped_column(Date)
    to_date: Mapped[date] = mapped_column(Date)
    total_days: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[LeaveStatus] = mapped_column(_enum(LeaveStatus))
    requires_documents: Mapped[bool] = mapped_column(default=False)
    current_level: Mapped[int | None] = mapped_column(Integer)
    info_requested_level: Mapped[int | None] = mapped_column(Integer)
    channel: Mapped[Channel] = mapped_column(_enum(Channel), default=Channel.UI)
    blackout_id: Mapped[int | None] = mapped_column(
        ForeignKey("blackout_periods.id", ondelete="SET NULL")
    )
    # Optimistic locking: concurrent approver actions can't both win.
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012

    employee: Mapped[User] = relationship(foreign_keys=[employee_id])
    blackout: Mapped[BlackoutPeriod | None] = relationship()
    steps: Mapped[list[ApprovalStep]] = relationship(
        back_populates="request", order_by="ApprovalStep.level", cascade="all, delete-orphan"
    )
    attachments: Mapped[list[Attachment]] = relationship(
        back_populates="request", order_by="Attachment.id", cascade="all, delete-orphan"
    )
    comments: Mapped[list[Comment]] = relationship(
        back_populates="request", order_by="Comment.id", cascade="all, delete-orphan"
    )


class ApprovalStep(OrgScoped, Base):
    __tablename__ = "approval_steps"
    __table_args__ = (
        UniqueConstraint("org_id", "request_id", "level", name="uq_step_level"),
        Index("ix_approval_steps_org_id_approver_id", "org_id", "approver_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("leave_requests.id", ondelete="CASCADE"))
    level: Mapped[int] = mapped_column(Integer)
    approver_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approver_role: Mapped[Role] = mapped_column(_enum(Role))
    decision: Mapped[StepDecision] = mapped_column(
        _enum(StepDecision), default=StepDecision.PENDING
    )
    comment: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Who actually decided - differs from approver_id when a delegate acted.
    acted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    request: Mapped[LeaveRequest] = relationship(back_populates="steps")
    approver: Mapped[User] = relationship(foreign_keys=[approver_id])
    acted_by: Mapped[User | None] = relationship(foreign_keys=[acted_by_id])


class Attachment(OrgScoped, TimestampMixin, Base):
    __tablename__ = "attachments"
    __table_args__ = (
        Index("ix_attachments_org_id_request_id", "org_id", "request_id"),
        # Reuse detection is deliberately *within* a tenant: one customer must never learn
        # that another customer holds the same file.
        Index("ix_attachments_org_id_sha256", "org_id", "sha256"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("leave_requests.id", ondelete="CASCADE"))
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    # Verification: fingerprint for reuse detection, AI pre-check, human decision.
    sha256: Mapped[str | None] = mapped_column(String(64))
    ai_check: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    verification: Mapped[str] = mapped_column(
        String(16), default="PENDING", server_default="PENDING"
    )  # VERIFIED|FLAGGED
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_note: Mapped[str | None] = mapped_column(Text)

    request: Mapped[LeaveRequest] = relationship(back_populates="attachments")


class Comment(OrgScoped, TimestampMixin, Base):
    __tablename__ = "comments"
    __table_args__ = (Index("ix_comments_org_id_request_id", "org_id", "request_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("leave_requests.id", ondelete="CASCADE"))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(32))  # APPROVE|REJECT|INFO_REQUEST|INFO_RESPONSE|...
    body: Mapped[str] = mapped_column(Text)

    request: Mapped[LeaveRequest] = relationship(back_populates="comments")
    author: Mapped[User] = relationship()


class AuditLog(OrgScoped, TimestampMixin, Base):
    """Append-only. The application never updates or deletes rows (enforced by a trigger)."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_logs_org_id_id", "org_id", "id"),
        Index("ix_audit_logs_org_id_action", "org_id", "action"),
        Index("ix_audit_logs_org_id_entity_id", "org_id", "entity", "entity_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    channel: Mapped[Channel] = mapped_column(_enum(Channel))
    action: Mapped[str] = mapped_column(String(64))
    entity: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    meta: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB)
    correlation_id: Mapped[str | None] = mapped_column(String(64))

    actor: Mapped[User | None] = relationship()


class AgentRun(OrgScoped, TimestampMixin, Base):
    """Trace of every AI run: what it saw, which tools it called, what it produced."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        Index("ix_agent_runs_org_id_user_id", "org_id", "user_id"),
        Index("ix_agent_runs_org_id_thread_id", "org_id", "thread_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(32))  # assistant | copilot
    thread_id: Mapped[str | None] = mapped_column(String(64))
    input: Mapped[str] = mapped_column(Text)
    output: Mapped[str | None] = mapped_column(Text)
    steps: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(120))
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)


class BlackoutPeriod(OrgScoped, TimestampMixin, Base):
    """Freeze windows where leave needs HOD review regardless of length.

    Named ``blackout_periods`` on disk for continuity; the product calls them freeze
    windows, because "blackout" reads as an airline term.
    """

    __tablename__ = "blackout_periods"
    __table_args__ = (CheckConstraint("to_date >= from_date", name="date_order"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    reason: Mapped[str | None] = mapped_column(Text)
    from_date: Mapped[date] = mapped_column(Date)
    to_date: Mapped[date] = mapped_column(Date)
    department_id: Mapped[int | None] = mapped_column(
        ForeignKey("departments.id", ondelete="CASCADE")
    )  # NULL = organisation-wide
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    department: Mapped[Department | None] = relationship()


class Notification(OrgScoped, TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_org_id_user_id", "org_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str | None] = mapped_column(Text)
    request_id: Mapped[int | None] = mapped_column(
        ForeignKey("leave_requests.id", ondelete="CASCADE")
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Invitation(OrgScoped, TimestampMixin, Base):
    """A pending invitation for someone to join an organisation.

    The token is stored as a SHA-256 hash, never in the clear: a database dump must not
    hand anyone a working sign-up link.
    """

    __tablename__ = "invitations"
    __table_args__ = (
        UniqueConstraint("org_id", "token_hash", name="uq_invitations_org_id_token_hash"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), index=True)
    invited_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(foreign_keys=[user_id])


#: Tables that carry ``org_id`` and are covered by RLS. The tenancy migration and the
#: cross-tenant isolation tests both read this list, so adding a tenant table without
#: protecting it fails the test suite rather than leaking quietly.
TENANT_TABLES: tuple[str, ...] = (
    "departments",
    "users",
    "leave_requests",
    "approval_steps",
    "attachments",
    "comments",
    "audit_logs",
    "agent_runs",
    "blackout_periods",
    "notifications",
    "invitations",
)
