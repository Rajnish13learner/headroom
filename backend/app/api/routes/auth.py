"""Sign-up, sign-in and session identity.

Sign-in resolves the workspace *before* it looks at the credentials, because e-mail is
only unique within an organisation (D-102). The organisation row itself carries no RLS - it
is the tenant, not tenant-owned - so an unbound session can read it; the session is then
bound to that organisation and every later statement is inside the tenant.
"""

from fastapi import APIRouter, Request
from sqlalchemy import exists, or_, select
from sqlalchemy.orm import joinedload

from app.api.deps import ClaimsDep, CurrentUser, SessionDep
from app.api.presenters import user_out
from app.core.config import get_settings
from app.core.hardening import client_ip, login_limiter
from app.core.security import create_access_token, verify_password
from app.core.tenancy import bind_session
from app.domain.enums import Channel, Role
from app.domain.errors import AuthenticationFailed, Forbidden, NotFound
from app.models import Department, Organization, User
from app.schemas import (
    AcceptInviteIn,
    DemoAccount,
    LoginIn,
    SignupIn,
    TokenOut,
    UserOut,
)
from app.services import audit
from app.services.org_service import accept_invitation, create_organization

router = APIRouter(prefix="/auth", tags=["auth"])


async def _is_approver(session: SessionDep, user: User) -> bool:
    """Does anyone route to this person? Decides whether approver tabs are shown."""
    if user.role in (Role.HR_ADMIN, Role.HOD, Role.MANAGER):
        return True
    q = select(
        or_(
            exists().where(User.manager_id == user.id, User.org_id == user.org_id),
            exists().where(Department.hod_id == user.id, Department.org_id == user.org_id),
        )
    )
    return bool(await session.scalar(q))


@router.post("/signup", response_model=TokenOut, status_code=201)
async def signup(body: SignupIn, session: SessionDep, request: Request) -> TokenOut:
    """Create a workspace. The creator becomes its first HR administrator."""
    settings = get_settings()
    if not settings.allow_public_signup:
        raise Forbidden(
            "This deployment doesn't accept new workspaces. Please contact your administrator."
        )
    # Same limiter as sign-in: workspace creation is cheap for us and expensive to clean up.
    login_limiter.check(f"signup|{client_ip(request)}")

    workspace = await create_organization(
        session,
        name=body.organization_name,
        slug=body.workspace,
        admin_name=body.name,
        admin_email=body.email,
        password=body.password,
        timezone=body.timezone,
        industry_preset=body.industry_preset,
    )
    org, admin = workspace.organization, workspace.admin
    return TokenOut(
        access_token=create_access_token(admin.id, org.id, admin.role.value),
        user=user_out(admin, is_approver=True, org=org),
    )


@router.post("/login", response_model=TokenOut)
async def login(body: LoginIn, session: SessionDep, request: Request) -> TokenOut:
    slug = body.workspace.strip().lower()
    email = body.email.strip().lower()
    login_limiter.check(f"{client_ip(request)}|{slug}|{email}")

    org = await session.scalar(
        select(Organization).where(Organization.slug == slug, Organization.is_active.is_(True))
    )
    # One message for "no such workspace", "no such user" and "wrong password": none of the
    # three should be learnable by someone guessing.
    if org is None:
        raise AuthenticationFailed(_BAD_CREDENTIALS)
    await bind_session(session, org.id)

    # Everything the response needs is loaded here, inside the bound transaction, rather
    # than lazily during serialisation - which would both fail on an async session and
    # read on a transaction that the commit below has already unbound.
    user = await session.scalar(
        select(User)
        .options(
            joinedload(User.department),
            joinedload(User.manager),
            joinedload(User.delegate),
        )
        .where(User.email == email)
    )
    if user is None or not verify_password(body.password, user.password_hash):
        raise AuthenticationFailed(_BAD_CREDENTIALS)
    if not user.is_active:
        raise AuthenticationFailed(
            "This account has been deactivated. Please contact your HR administrator."
        )
    is_approver = await _is_approver(session, user)

    audit.record(
        session,
        org_id=org.id,
        actor_id=user.id,
        channel=Channel.UI,
        action="auth.login",
        entity="user",
        entity_id=user.id,
    )
    await session.commit()
    return TokenOut(
        access_token=create_access_token(user.id, org.id, user.role.value),
        user=user_out(user, is_approver=is_approver, org=org),
    )


_BAD_CREDENTIALS = "That workspace, email and password combination doesn't match. Please try again."


@router.post("/accept-invitation", response_model=TokenOut)
async def accept_invite(
    body: AcceptInviteIn, session: SessionDep, request: Request
) -> TokenOut:
    """Set a password from an invitation link and sign in."""
    login_limiter.check(f"invite|{client_ip(request)}")
    user = await accept_invitation(session, token=body.token, password=body.password)
    loaded = await session.scalar(
        select(User)
        .options(
            joinedload(User.department),
            joinedload(User.manager),
            joinedload(User.delegate),
            joinedload(User.organization),
        )
        .where(User.id == user.id)
    )
    assert loaded is not None
    return TokenOut(
        access_token=create_access_token(loaded.id, loaded.org_id, loaded.role.value),
        user=user_out(
            loaded,
            is_approver=await _is_approver(session, loaded),
            org=loaded.organization,
        ),
    )


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser, session: SessionDep) -> UserOut:
    return user_out(
        user, is_approver=await _is_approver(session, user), org=user.organization
    )


@router.get("/workspace/{slug}", response_model=dict)
async def workspace_lookup(slug: str, session: SessionDep) -> dict[str, str]:
    """Confirm a workspace address exists, so the sign-in form can show its name.

    Deliberately minimal: a name, nothing about who is in it. An attacker learns only
    whether a slug is taken, which they would also learn from sign-up.
    """
    org = await session.scalar(
        select(Organization).where(
            Organization.slug == slug.strip().lower(), Organization.is_active.is_(True)
        )
    )
    if org is None:
        raise NotFound("We couldn't find a workspace at that address.")
    return {"slug": org.slug, "name": org.name}


@router.get("/demo-accounts", response_model=list[DemoAccount])
async def demo_accounts(claims: ClaimsDep) -> list[DemoAccount]:
    """One-click demo sign-ins, *including passwords*.

    Gated on an explicit ``DEMO_MODE`` flag rather than on whether demo data happens to be
    seeded: handing out working credentials is exactly the kind of thing that must require
    someone to have said yes on purpose.
    """
    settings = get_settings()
    if not (settings.demo_mode and settings.seed_demo_data):
        raise NotFound("Demo accounts are not available on this deployment.")
    from app.seed import DEMO_ACCOUNTS, DEMO_PASSWORD, DEMO_SLUG

    return [
        DemoAccount(**a, workspace=DEMO_SLUG, password=DEMO_PASSWORD) for a in DEMO_ACCOUNTS
    ]
