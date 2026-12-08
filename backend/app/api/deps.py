"""FastAPI dependencies: token claims, tenant-bound DB session, current user, role guards.

Dependency order is load-bearing. ``token_claims`` decodes the bearer token with no
database access, so ``db_session`` can bind the organisation before issuing any statement.
Everything downstream then runs inside a session that physically cannot see another
tenant's rows, which means ``get_current_user`` needs no ``org_id`` filter of its own -
and if someone later forgets one somewhere else, RLS still holds the line.
"""

from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.db import get_sessionmaker
from app.core.security import TokenClaims, decode_access_token
from app.core.tenancy import bind_session, reset_current_org, set_current_org
from app.domain.enums import Role
from app.domain.errors import AuthenticationFailed, Forbidden
from app.models import Organization, User
from app.services.leave_service import LeaveService
from app.services.org_service import policy_for_org

_bearer = HTTPBearer(auto_error=False)


async def token_claims(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> TokenClaims | None:
    """Verified claims, or None for anonymous routes. No database access."""
    return decode_access_token(creds.credentials) if creds else None


ClaimsDep = Annotated[TokenClaims | None, Depends(token_claims)]


async def db_session(claims: ClaimsDep):  # type: ignore[no-untyped-def]
    """One session per request, bound to the caller's organisation from the first statement."""
    org_id = claims.org_id if claims else None
    ctx = set_current_org(org_id)
    try:
        async with get_sessionmaker()() as session:
            if org_id is not None:
                await bind_session(session, org_id)
            yield session
    finally:
        reset_current_org(ctx)


SessionDep = Annotated[AsyncSession, Depends(db_session)]


async def get_current_user(session: SessionDep, claims: ClaimsDep) -> User:
    if claims is None:
        raise AuthenticationFailed("Please sign in to continue.")
    # No org filter needed: the session is bound, so a user from another organisation is
    # not merely filtered out - it is invisible.
    user = await session.scalar(
        select(User)
        .options(
            joinedload(User.department),
            joinedload(User.manager),
            joinedload(User.delegate),
            joinedload(User.organization),
        )
        .where(User.id == claims.user_id)
    )
    if user is None:
        raise AuthenticationFailed("Your account no longer exists. Please sign in again.")
    if not user.is_active:
        raise AuthenticationFailed(
            "This account has been deactivated. Please contact your HR administrator."
        )
    if not user.organization.is_active:
        raise AuthenticationFailed("This workspace is no longer active.")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


async def get_current_org(user: CurrentUser) -> Organization:
    return user.organization


CurrentOrg = Annotated[Organization, Depends(get_current_org)]


def require_roles(*roles: Role):  # type: ignore[no-untyped-def]
    _LABEL = {
        Role.HR_ADMIN: "HR administrators",
        Role.HOD: "department heads",
        Role.MANAGER: "managers",
        Role.EMPLOYEE: "employees",
    }

    async def _guard(user: CurrentUser) -> User:
        if user.role not in roles:
            raise Forbidden(
                "This area is only available to " + ", ".join(_LABEL[r] for r in roles) + "."
            )
        return user

    return _guard


HRUser = Annotated[User, Depends(require_roles(Role.HR_ADMIN))]


def get_leave_service(session: SessionDep, user: CurrentUser) -> LeaveService:
    """Policy and clock both come from the caller's organisation, not the environment."""
    org = user.organization
    return LeaveService(
        session,
        org_id=org.id,
        policy=policy_for_org(org),
        timezone=org.timezone,
    )


LeaveServiceDep = Annotated[LeaveService, Depends(get_leave_service)]
