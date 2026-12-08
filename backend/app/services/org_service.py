"""Organisation, people and invitation administration.

This is the layer the inherited codebase did not have at all: it had a ``seed.py`` and
nothing else, so onboarding a company meant editing Python. Everything a customer needs to
run their own workspace - departments, people, roles, reporting lines, policy - happens
here, and every change is audited like any leave decision.

Tenant scoping: these functions take ``org_id`` explicitly and filter on it, *and* run on a
tenant-bound session. The redundancy is deliberate. The application filter is what makes
intent obvious when reading the code; RLS is what makes a forgotten filter harmless.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core import clock
from app.core.config import Settings, get_settings
from app.core.security import (
    hash_password,
    hash_token,
    new_invitation_token,
    parse_invitation_token,
)
from app.core.tenancy import bind_session
from app.domain.enums import Channel, Role
from app.domain.errors import Forbidden, NotFound, ValidationFailed
from app.domain.policy import ALLOWED_DOCUMENT_TYPES, LeavePolicy
from app.models import Department, Invitation, LeaveRequest, Organization, User
from app.services import audit

INVITE_TTL_DAYS = 14
RESERVED_SLUGS = frozenset(
    {
        "api", "app", "www", "admin", "static", "assets", "health", "ready", "docs",
        "login", "signup", "support", "help", "status", "mail", "blog", "about",
    }
)  # fmt: skip


# --------------------------------------------------------------------------- policy
def policy_for_org(org: Organization, settings: Settings | None = None) -> LeavePolicy:
    """Turn an organisation's stored configuration into a domain ``LeavePolicy``.

    Platform ceilings clamp the organisation's own values - a customer can be stricter than
    the deployment but never more permissive (D-103).
    """
    s = settings or get_settings()
    return LeavePolicy(
        escalation_threshold_days=max(1, org.escalation_threshold_days),
        max_span_days=min(org.max_span_days, s.max_span_days_ceiling),
        max_advance_days=org.max_advance_days,
        max_document_bytes=min(org.max_upload_mb, s.max_upload_mb) * 1024 * 1024,
        max_documents=min(org.max_documents, s.max_documents_ceiling),
        allowed_document_types=ALLOWED_DOCUMENT_TYPES,
    )


# ----------------------------------------------------------------------------- slugs
def slugify(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    return slug[:63] or "workspace"


def validate_slug(slug: str) -> str:
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])?", slug):
        raise ValidationFailed(
            "A workspace address may use lowercase letters, numbers and hyphens only, "
            "and must be 3-63 characters long.",
            details={"fields": {"slug": "Use lowercase letters, numbers and hyphens."}},
        )
    if slug in RESERVED_SLUGS:
        raise ValidationFailed(
            f"'{slug}' is reserved. Please choose a different workspace address.",
            details={"fields": {"slug": "This address is reserved."}},
        )
    return slug


async def claim_free_slug(session: AsyncSession, preferred: str) -> str:
    """First free variant of ``preferred``. Races still hit the unique index, which the
    caller translates into a field error."""
    base = validate_slug(slugify(preferred))
    taken = set(
        (
            await session.scalars(
                select(Organization.slug).where(Organization.slug.like(f"{base}%"))
            )
        ).all()
    )
    if base not in taken:
        return base
    for n in range(2, 1000):
        candidate = f"{base[: 63 - len(str(n)) - 1]}-{n}"
        if candidate not in taken:
            return candidate
    raise ValidationFailed("Please choose a different workspace address.")


# ------------------------------------------------------------------------- creation
@dataclass(frozen=True, slots=True)
class NewWorkspace:
    organization: Organization
    admin: User


async def create_organization(
    session: AsyncSession,
    *,
    name: str,
    admin_name: str,
    admin_email: str,
    password: str,
    slug: str | None = None,
    timezone: str | None = None,
    industry_preset: str | None = None,
) -> NewWorkspace:
    """Create a workspace and its first HR administrator.

    Runs on an *unbound* session: the organisation row does not exist yet, so there is
    nothing to bind to. As soon as it has an id we bind the session to it, and every row
    after that is written under the tenant's own RLS context - including the first user.
    """
    name = name.strip()
    if len(name) < 2:
        raise ValidationFailed(
            "Please enter your company name.",
            details={"fields": {"name": "Enter at least 2 characters."}},
        )
    password_error = check_password_strength(password)
    if password_error:
        raise ValidationFailed(
            password_error, details={"fields": {"password": password_error}}
        )
    tz = timezone or get_settings().default_timezone
    if not clock.is_valid_timezone(tz):
        raise ValidationFailed(
            f"'{tz}' isn't a timezone we recognise.",
            details={"fields": {"timezone": "Pick a timezone from the list."}},
        )

    org = Organization(
        name=name,
        slug=validate_slug(slug) if slug else await claim_free_slug(session, name),
        timezone=tz,
        industry_preset=industry_preset,
    )
    session.add(org)
    try:
        await session.flush()
    except IntegrityError as e:
        await session.rollback()
        if "organizations_slug" in str(e.orig):
            raise ValidationFailed(
                "That workspace address is already taken.",
                details={"fields": {"slug": "Already taken."}},
            ) from e
        raise

    # From here on the session is the tenant's.
    await bind_session(session, org.id)

    admin = User(
        org_id=org.id,
        name=admin_name.strip(),
        email=_clean_email(admin_email),
        password_hash=hash_password(password),
        role=Role.HR_ADMIN,
        title="HR Administrator",
        joined_on=clock.today(tz),
    )
    session.add(admin)
    await session.flush()

    audit.record(
        session,
        org_id=org.id,
        actor_id=admin.id,
        channel=Channel.UI,
        action="org.created",
        entity="organization",
        entity_id=org.id,
        after={"name": org.name, "slug": org.slug, "timezone": org.timezone},
        meta={"industryPreset": industry_preset},
    )
    await session.commit()
    return NewWorkspace(org, admin)


async def update_organization(
    session: AsyncSession, org: Organization, actor: User, changes: dict[str, object]
) -> Organization:
    """Apply validated settings changes to an organisation."""
    before = _org_snapshot(org)
    tz = changes.get("timezone")
    if isinstance(tz, str) and not clock.is_valid_timezone(tz):
        raise ValidationFailed(
            f"'{tz}' isn't a timezone we recognise.",
            details={"fields": {"timezone": "Pick a timezone from the list."}},
        )
    ratio = changes.get("min_team_available_ratio")
    if ratio is not None and not (0 <= float(ratio) <= 1):  # type: ignore[arg-type]
        raise ValidationFailed(
            "Minimum team availability must be between 0% and 100%.",
            details={"fields": {"minTeamAvailableRatio": "Use a value between 0 and 1."}},
        )
    threshold = changes.get("escalation_threshold_days")
    if threshold is not None and int(threshold) < 1:  # type: ignore[arg-type]
        raise ValidationFailed(
            "The second-approval threshold must be at least 1 day.",
            details={"fields": {"escalationThresholdDays": "Use 1 or more."}},
        )

    for field, value in changes.items():
        if value is not None and hasattr(org, field):
            setattr(org, field, value)
    audit.record(
        session,
        org_id=org.id,
        actor_id=actor.id,
        channel=Channel.UI,
        action="org.updated",
        entity="organization",
        entity_id=org.id,
        before=before,
        after=_org_snapshot(org),
    )
    await session.commit()
    return org


def _org_snapshot(org: Organization) -> dict[str, object]:
    return {
        "name": org.name,
        "timezone": org.timezone,
        "escalationThresholdDays": org.escalation_threshold_days,
        "maxSpanDays": org.max_span_days,
        "maxAdvanceDays": org.max_advance_days,
        "maxUploadMb": org.max_upload_mb,
        "maxDocuments": org.max_documents,
        "minTeamAvailableRatio": float(org.min_team_available_ratio),
    }


# --------------------------------------------------------------------------- people
def check_password_strength(password: str) -> str | None:
    """Return a user-facing message, or None if the password is acceptable.

    Length first, because length does more for a password than character classes do; the
    class requirement is kept modest so it guides rather than frustrates.
    """
    if len(password) < 10:
        return "Please use a password of at least 10 characters."
    if len(password) > 128:
        return "Passwords must be under 128 characters."
    if password.lower() in _COMMON_PASSWORDS:
        return "That password is too common. Please choose something less guessable."
    if password.isdigit() or password.isalpha():
        return "Please mix letters with numbers or symbols."
    return None


_COMMON_PASSWORDS = frozenset(
    {
        "password", "password1", "password123", "passw0rd", "qwerty123", "1234567890",
        "letmein123", "welcome123", "admin12345", "iloveyou1", "changeme1", "football1",
    }
)  # fmt: skip


def _clean_email(email: str) -> str:
    return email.strip().lower()


async def list_people(session: AsyncSession, org_id: int, *, include_inactive: bool = True
                      ) -> list[User]:
    q = (
        select(User)
        .options(joinedload(User.department), joinedload(User.manager))
        .where(User.org_id == org_id)
        .order_by(User.is_active.desc(), User.name)
    )
    if not include_inactive:
        q = q.where(User.is_active.is_(True))
    return list((await session.scalars(q)).unique().all())


async def get_person(session: AsyncSession, org_id: int, user_id: int) -> User:
    user = await session.scalar(
        select(User)
        .options(joinedload(User.department), joinedload(User.manager), joinedload(User.delegate))
        .where(User.id == user_id, User.org_id == org_id)
    )
    if user is None:
        raise NotFound("We couldn't find that person.")
    return user


@dataclass(frozen=True, slots=True)
class InvitedPerson:
    user: User
    token: str | None  # None when the person was created with a password directly


async def add_person(
    session: AsyncSession,
    org: Organization,
    actor: User,
    *,
    name: str,
    email: str,
    role: Role = Role.EMPLOYEE,
    title: str | None = None,
    employee_code: str | None = None,
    manager_id: int | None = None,
    department_id: int | None = None,
    joined_on: date | None = None,
    password: str | None = None,
) -> InvitedPerson:
    """Add someone to the organisation, with an invitation token unless a password is given.

    The account exists in the org chart immediately (so it can be named as a manager or an
    HOD) but cannot sign in until a password is set.
    """
    email = _clean_email(email)
    if not name.strip():
        raise ValidationFailed(
            "Please enter a name.", details={"fields": {"name": "Required."}}
        )
    if password is not None and (err := check_password_strength(password)):
        raise ValidationFailed(err, details={"fields": {"password": err}})
    await _check_refs(session, org.id, manager_id=manager_id, department_id=department_id)

    user = User(
        org_id=org.id,
        name=name.strip(),
        email=email,
        password_hash=hash_password(password) if password else None,
        role=role,
        title=(title or None),
        employee_code=(employee_code or None),
        manager_id=manager_id,
        department_id=department_id,
        joined_on=joined_on or clock.today(org.timezone),
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as e:
        await session.rollback()
        if "uq_users_org_id_email" in str(e.orig):
            raise ValidationFailed(
                f"{email} is already on your team.",
                details={"fields": {"email": "This address is already in use."}},
            ) from e
        raise

    token: str | None = None
    if password is None:
        token, token_hash = new_invitation_token(org.id)
        session.add(
            Invitation(
                org_id=org.id,
                user_id=user.id,
                token_hash=token_hash,
                invited_by=actor.id,
                expires_at=datetime.now(UTC) + timedelta(days=INVITE_TTL_DAYS),
            )
        )
    audit.record(
        session,
        org_id=org.id,
        actor_id=actor.id,
        channel=Channel.UI,
        action="person.added",
        entity="user",
        entity_id=user.id,
        after=_person_snapshot(user),
        meta={"invited": password is None},
    )
    await session.commit()
    return InvitedPerson(user, token)


async def update_person(
    session: AsyncSession,
    org: Organization,
    actor: User,
    user_id: int,
    changes: dict[str, object],
) -> User:
    user = await get_person(session, org.id, user_id)
    before = _person_snapshot(user)

    if "manager_id" in changes or "department_id" in changes:
        await _check_refs(
            session,
            org.id,
            manager_id=changes.get("manager_id"),  # type: ignore[arg-type]
            department_id=changes.get("department_id"),  # type: ignore[arg-type]
        )
    if changes.get("manager_id") == user.id:
        raise ValidationFailed(
            "Someone can't report to themselves.",
            details={"fields": {"managerId": "Pick a different manager."}},
        )
    if "manager_id" in changes and changes["manager_id"] is not None:
        await _check_no_reporting_cycle(session, org.id, user.id, int(changes["manager_id"]))  # type: ignore[arg-type]

    # Demoting the last HR administrator would lock everyone out of administration.
    new_role = changes.get("role")
    deactivating = changes.get("is_active") is False
    if user.role is Role.HR_ADMIN and (
        (new_role is not None and new_role is not Role.HR_ADMIN) or deactivating
    ):
        await _assert_another_hr_admin_remains(session, org.id, user.id)
    if deactivating and user.id == actor.id:
        raise ValidationFailed("You can't deactivate your own account.")

    for field, value in changes.items():
        if field in _MUTABLE_PERSON_FIELDS:
            setattr(user, field, _clean_email(value) if field == "email" else value)  # type: ignore[arg-type]

    try:
        await session.flush()
    except IntegrityError as e:
        await session.rollback()
        if "uq_users_org_id_email" in str(e.orig):
            raise ValidationFailed(
                "That email address is already in use on your team.",
                details={"fields": {"email": "Already in use."}},
            ) from e
        raise

    audit.record(
        session,
        org_id=org.id,
        actor_id=actor.id,
        channel=Channel.UI,
        action="person.updated",
        entity="user",
        entity_id=user.id,
        before=before,
        after=_person_snapshot(user),
    )
    await session.commit()
    return await get_person(session, org.id, user_id)


_MUTABLE_PERSON_FIELDS = frozenset(
    {
        "name", "email", "role", "title", "employee_code",
        "manager_id", "department_id", "joined_on", "is_active",
    }
)  # fmt: skip


async def _assert_another_hr_admin_remains(
    session: AsyncSession, org_id: int, excluding: int
) -> None:
    remaining = await session.scalar(
        select(func.count())
        .select_from(User)
        .where(
            User.org_id == org_id,
            User.role == Role.HR_ADMIN,
            User.is_active.is_(True),
            User.id != excluding,
        )
    )
    if not remaining:
        raise ValidationFailed(
            "This is your only active HR administrator. Promote someone else first, "
            "otherwise nobody could administer the workspace."
        )


async def _check_refs(
    session: AsyncSession,
    org_id: int,
    *,
    manager_id: int | None,
    department_id: int | None,
) -> None:
    """Confirm referenced rows are in *this* organisation.

    RLS already makes another tenant's rows invisible, so this would fail anyway - but it
    fails here with a field-level message instead of a foreign-key error.
    """
    if manager_id is not None:
        ok = await session.scalar(
            select(User.id).where(User.id == manager_id, User.org_id == org_id)
        )
        if not ok:
            raise ValidationFailed(
                "We couldn't find that manager on your team.",
                details={"fields": {"managerId": "Pick someone from your organisation."}},
            )
    if department_id is not None:
        ok = await session.scalar(
            select(Department.id).where(
                Department.id == department_id, Department.org_id == org_id
            )
        )
        if not ok:
            raise ValidationFailed(
                "We couldn't find that department.",
                details={"fields": {"departmentId": "Pick a department from your organisation."}},
            )


async def _check_no_reporting_cycle(
    session: AsyncSession, org_id: int, user_id: int, manager_id: int
) -> None:
    """Walk up the proposed chain. A cycle would make approver routing loop forever."""
    seen = {user_id}
    current: int | None = manager_id
    for _ in range(64):
        if current is None:
            return
        if current in seen:
            raise ValidationFailed(
                "That reporting line loops back on itself.",
                details={"fields": {"managerId": "This would create a reporting cycle."}},
            )
        seen.add(current)
        current = await session.scalar(
            select(User.manager_id).where(User.id == current, User.org_id == org_id)
        )
    raise ValidationFailed("That reporting line is implausibly deep. Please check it.")


def _person_snapshot(user: User) -> dict[str, object]:
    return {
        "name": user.name,
        "email": user.email,
        "role": user.role.value,
        "title": user.title,
        "managerId": user.manager_id,
        "departmentId": user.department_id,
        "isActive": user.is_active,
    }


# ---------------------------------------------------------------------- invitations
async def accept_invitation(session: AsyncSession, *, token: str, password: str) -> User:
    """Set a password against a valid invitation.

    The organisation comes from the token's prefix, so the session is bound *before* the
    lookup and the query never crosses a tenant boundary. A forged prefix simply finds no
    invitation, because the hash it is paired with will not be in that organisation.
    """
    org_id = parse_invitation_token(token)
    await bind_session(session, org_id)
    invite = await session.scalar(
        select(Invitation).where(
            Invitation.org_id == org_id, Invitation.token_hash == hash_token(token)
        )
    )
    if invite is None or invite.accepted_at is not None:
        raise NotFound("That invitation link is no longer valid. Please ask for a new one.")
    if invite.expires_at < datetime.now(UTC):
        raise ValidationFailed("That invitation has expired. Please ask for a new one.")
    if err := check_password_strength(password):
        raise ValidationFailed(err, details={"fields": {"password": err}})

    user = await session.get(User, invite.user_id)
    if user is None or not user.is_active:
        raise NotFound("That invitation link is no longer valid.")
    user.password_hash = hash_password(password)
    invite.accepted_at = datetime.now(UTC)
    audit.record(
        session,
        org_id=invite.org_id,
        actor_id=user.id,
        channel=Channel.UI,
        action="invitation.accepted",
        entity="user",
        entity_id=user.id,
    )
    await session.commit()
    return user


async def resend_invitation(
    session: AsyncSession, org: Organization, actor: User, user_id: int
) -> str:
    user = await get_person(session, org.id, user_id)
    if user.password_hash:
        raise ValidationFailed(f"{user.name} has already set a password.")
    token, token_hash = new_invitation_token(org.id)
    session.add(
        Invitation(
            org_id=org.id,
            user_id=user.id,
            token_hash=token_hash,
            invited_by=actor.id,
            expires_at=datetime.now(UTC) + timedelta(days=INVITE_TTL_DAYS),
        )
    )
    audit.record(
        session,
        org_id=org.id,
        actor_id=actor.id,
        channel=Channel.UI,
        action="invitation.resent",
        entity="user",
        entity_id=user.id,
    )
    await session.commit()
    return token


# --------------------------------------------------------------------- departments
async def list_departments(session: AsyncSession, org_id: int) -> list[Department]:
    q = (
        select(Department)
        .options(joinedload(Department.hod))
        .where(Department.org_id == org_id)
        .order_by(Department.name)
    )
    return list((await session.scalars(q)).unique().all())


async def add_department(
    session: AsyncSession, org: Organization, actor: User, *, name: str, hod_id: int | None = None
) -> Department:
    if not name.strip():
        raise ValidationFailed(
            "Please name the department.", details={"fields": {"name": "Required."}}
        )
    if hod_id is not None:
        await _check_refs(session, org.id, manager_id=hod_id, department_id=None)
    dept = Department(org_id=org.id, name=name.strip(), hod_id=hod_id)
    session.add(dept)
    try:
        await session.flush()
    except IntegrityError as e:
        await session.rollback()
        if "uq_departments_org_id_name" in str(e.orig):
            raise ValidationFailed(
                f"You already have a department called '{name.strip()}'.",
                details={"fields": {"name": "Already exists."}},
            ) from e
        raise
    audit.record(
        session,
        org_id=org.id,
        actor_id=actor.id,
        channel=Channel.UI,
        action="department.added",
        entity="department",
        entity_id=dept.id,
        after={"name": dept.name, "hodId": dept.hod_id},
    )
    await session.commit()
    return dept


async def update_department(
    session: AsyncSession,
    org: Organization,
    actor: User,
    dept_id: int,
    *,
    name: str | None = None,
    hod_id: int | None = None,
    clear_hod: bool = False,
) -> Department:
    dept = await session.scalar(
        select(Department).where(Department.id == dept_id, Department.org_id == org.id)
    )
    if dept is None:
        raise NotFound("We couldn't find that department.")
    before = {"name": dept.name, "hodId": dept.hod_id}
    if hod_id is not None:
        await _check_refs(session, org.id, manager_id=hod_id, department_id=None)
        dept.hod_id = hod_id
    elif clear_hod:
        dept.hod_id = None
    if name is not None and name.strip():
        dept.name = name.strip()
    try:
        await session.flush()
    except IntegrityError as e:
        await session.rollback()
        if "uq_departments_org_id_name" in str(e.orig):
            raise ValidationFailed(
                "You already have a department with that name.",
                details={"fields": {"name": "Already exists."}},
            ) from e
        raise
    audit.record(
        session,
        org_id=org.id,
        actor_id=actor.id,
        channel=Channel.UI,
        action="department.updated",
        entity="department",
        entity_id=dept.id,
        before=before,
        after={"name": dept.name, "hodId": dept.hod_id},
    )
    await session.commit()
    return dept


async def delete_department(
    session: AsyncSession, org: Organization, actor: User, dept_id: int
) -> None:
    dept = await session.scalar(
        select(Department).where(Department.id == dept_id, Department.org_id == org.id)
    )
    if dept is None:
        raise NotFound("We couldn't find that department.")
    members = await session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.department_id == dept_id, User.org_id == org.id)
    )
    if members:
        raise Forbidden(
            f"{dept.name} still has {members} "
            f"{'person' if members == 1 else 'people'} in it. Move them first."
        )
    audit.record(
        session,
        org_id=org.id,
        actor_id=actor.id,
        channel=Channel.UI,
        action="department.deleted",
        entity="department",
        entity_id=dept.id,
        before={"name": dept.name},
    )
    await session.delete(dept)
    await session.commit()


# --------------------------------------------------------------------------- stats
async def org_overview(session: AsyncSession, org_id: int) -> dict[str, object]:
    people = await session.scalar(
        select(func.count()).select_from(User).where(User.org_id == org_id)
    )
    active = await session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.org_id == org_id, User.is_active.is_(True))
    )
    pending_invites = await session.scalar(
        select(func.count())
        .select_from(Invitation)
        .where(Invitation.org_id == org_id, Invitation.accepted_at.is_(None))
    )
    depts = await session.scalar(
        select(func.count()).select_from(Department).where(Department.org_id == org_id)
    )
    requests = await session.scalar(
        select(func.count()).select_from(LeaveRequest).where(LeaveRequest.org_id == org_id)
    )
    return {
        "people": people or 0,
        "activePeople": active or 0,
        "pendingInvitations": pending_invites or 0,
        "departments": depts or 0,
        "leaveRequests": requests or 0,
    }
