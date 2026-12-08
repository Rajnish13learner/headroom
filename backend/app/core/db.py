"""Async SQLAlchemy engine/session management.

Sessions here are *tenant-bound*: see ``app.core.tenancy``. The ordering matters and is
easy to get wrong, so it is spelled out:

``get_session`` depends on ``token_claims``, which decodes the bearer token without
touching the database. That way the organisation is already known when the session opens,
and the very first statement on it binds the tenant - no query ever runs un-scoped.

A session that opens with no claims stays unbound. Exactly four things run that way, all
of them genuinely platform-level and all explicitly scoped in code: resolving a workspace
slug at sign-in, creating a workspace at sign-up, parsing an invitation token, and the
health probes. No authenticated request is ever served on an unbound session.

How much protection "unbound" gives depends on the connecting role, so it is worth being
exact rather than reassuring:

* Connected as a **non-superuser owner** (the usual production setup), FORCE ROW LEVEL
  SECURITY applies, ``current_setting('app.org_id', true)`` is NULL, and ``org_id = NULL``
  matches nothing - an unbound session reads no tenant rows.
* Connected as a **superuser** (the default in docker-compose, and some managed tiers),
  RLS is bypassed outright. FORCE does not change that.

Enforcement therefore does not rest on how the connection happens to be configured: every
tenant-bound session also does ``SET LOCAL ROLE headroom_app``, dropping to a role that is
neither owner nor superuser, for the life of the transaction. That is what makes the
policies bind. ``check_connection_privileges`` logs a warning at startup when the app is a
superuser, because it means the unbound window is wider than it needs to be.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.config import get_settings

# Deterministic constraint names -> clean, reviewable Alembic migrations.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine, _sessionmaker
    if _engine is None:
        s = get_settings()
        _engine = create_async_engine(
            s.database_url,
            pool_pre_ping=True,
            pool_size=s.db_pool_size,
            max_overflow=s.db_max_overflow,
            pool_timeout=s.db_pool_timeout_s,
        )
        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _sessionmaker is not None
    return _sessionmaker


async def dispose_engine() -> None:
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine, _sessionmaker = None, None


@asynccontextmanager
async def open_session(org_id: int | None) -> AsyncIterator[AsyncSession]:
    """A session bound to ``org_id`` for background work, seeding and tests.

    Use it as ``async with open_session(org_id) as session:``.

    **It is a context manager, not a bare async generator, and that is load-bearing.** The
    organisation is scoped to this block, so the binding cannot outlive the session and be
    inherited by the next piece of work on the same task. A bare generator only guarantees
    that if the caller drives it to exhaustion - and the natural way to write a caller is
    to ``return`` the answer from inside the loop, which abandons the generator instead.
    Its cleanup then runs whenever the event loop gets round to finalising it, in a
    different context, where resetting the ContextVar raises and leaves the tenant bound.

    That is not hypothetical: every tool in ``app.ai.tools`` returns from inside the loop,
    so the agent's task used to be left bound to whichever organisation it last read. With
    ``async with``, the exit runs immediately, on return, in the right context.
    """
    from app.core.tenancy import bind_session, use_org

    with use_org(None):
        async with get_sessionmaker()() as session:
            if org_id is not None:
                await bind_session(session, org_id)
            yield session


async def check_connection_privileges() -> None:
    """Log how strong the database-side isolation actually is on this deployment."""
    from sqlalchemy import text

    from app.core.logging import log

    try:
        async with get_engine().connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT current_user, "
                        "(SELECT usesuper FROM pg_user WHERE usename = current_user)"
                    )
                )
            ).one()
    except Exception as e:  # pragma: no cover - never block startup on a diagnostic
        log.warning("privilege_check_failed", error=repr(e))
        return
    user, is_super = row[0], bool(row[1])
    if is_super:
        log.warning(
            "db_connection_is_superuser",
            user=user,
            detail="RLS is bypassed on unbound sessions. Tenant-bound requests are still "
            "enforced via SET LOCAL ROLE. Connect as a non-superuser owner in production.",
        )
    else:
        log.info("db_privileges_ok", user=user, rls_enforced_unbound=True)
