"""Tenant context and its enforcement in Postgres.

Headroom is multi-tenant on a shared schema: every tenant-owned table carries ``org_id``
and is protected by Row-Level Security. This module is the single place that binds "which
organisation is this request for?" to the database session.

Three properties we need, and how each is obtained (D-101):

1. **The tenant is never taken from client input.** It comes out of the verified JWT, is
   put in a ``ContextVar``, and the session layer reads it from there. A request body or
   query string can never influence it.

2. **Tenant context must not survive a pooled connection.** ``SET`` at session level does
   survive, and would leak one tenant's context into the next request that happens to get
   the same connection. So we use ``set_config(..., is_local => true)``, which is scoped to
   the *transaction*, and we open an explicit transaction to hold it.

3. **The database must enforce isolation even if the application forgets to filter.**
   RLS policies compare ``org_id`` against ``current_setting('app.org_id')``. But a table's
   *owner* bypasses RLS by default, and in most deployments the application connects as the
   owner - so the migration marks every tenant table ``FORCE ROW LEVEL SECURITY`` and we
   ``SET LOCAL ROLE`` to the unprivileged ``headroom_app`` role for the duration of the
   transaction. That role owns nothing and has ``NOBYPASSRLS``, so the policies bind even
   when the underlying connection belongs to a superuser.

``SET LOCAL ROLE`` also means a bug in the application cannot DDL its way out: the app role
is granted DML only.

**Why an event listener and not just explicit calls.** Both settings are released when the
transaction ends, so a service that commits and then reads again - which ``LeaveService``
does on nearly every write, to return the fresh state - would run that second read on a
*new, unbound* transaction. Nothing would be visible under a non-superuser owner, and the
bug would hide on any deployment that happens to connect as a superuser. So binding hangs
off SQLAlchemy's ``after_begin``: every transaction on every session re-applies whatever
organisation is in context, for as long as the request lasts.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

APP_ROLE = "headroom_app"
ORG_SETTING = "app.org_id"

# None = no tenant bound. Platform-level work (migrations, the org-signup transaction that
# creates the organisation row itself, background jobs that sweep every tenant) runs
# unbound and must scope its own queries explicitly.
_current_org: ContextVar[int | None] = ContextVar("current_org_id", default=None)


class TenantNotBound(RuntimeError):
    """Raised when tenant-scoped work is attempted without an organisation in context."""


def set_current_org(org_id: int | None) -> Token[int | None]:
    return _current_org.set(org_id)


def reset_current_org(token: Token[int | None]) -> None:
    _current_org.reset(token)


def current_org_id() -> int | None:
    return _current_org.get()


def require_org_id() -> int:
    org_id = _current_org.get()
    if org_id is None:
        raise TenantNotBound(
            "No organisation is bound to this context. Tenant-scoped work must run inside "
            "a request authenticated for an organisation, or inside use_org()."
        )
    return org_id


@contextmanager
def use_org(org_id: int | None) -> Iterator[None]:
    """Bind an organisation for a block of work (background jobs, seeding, tests)."""
    token = set_current_org(org_id)
    try:
        yield
    finally:
        reset_current_org(token)


@event.listens_for(Session, "after_begin")
def _bind_new_transaction(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    """Apply the current organisation to every transaction as it opens.

    Runs inside SQLAlchemy's greenlet for async sessions, so driver-level SQL is allowed
    here. ``org_id`` is an ``int`` taken from a verified token, and is re-checked as one
    before it reaches the statement, so the interpolation cannot carry anything else -
    ``SET LOCAL ROLE`` accepts no bind parameters, which is why it is interpolated at all.
    """
    org_id = _current_org.get()
    if org_id is None:
        return
    connection.exec_driver_sql(f"SELECT set_config('{ORG_SETTING}', '{int(org_id)}', true)")
    connection.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")


async def bind_session(session: AsyncSession, org_id: int | None) -> None:
    """Bind ``session`` to ``org_id`` - now, and for every later transaction on it.

    Two things happen, and both are needed:

    * the organisation goes into the context variable, so ``after_begin`` re-binds each
      transaction the session opens from here on (including the one that follows a commit);
    * if a transaction is *already* open, it is bound in place. Sign-up relies on this: the
      new organisation's row is pending in that very transaction, so there is no way to
      bind by starting a fresh one.
    """
    set_current_org(org_id)
    if not session.in_transaction():
        await session.begin()  # the listener binds it
        return
    await session.execute(
        text(f"SELECT set_config('{ORG_SETTING}', :org_id, true)"),
        {"org_id": str(int(org_id)) if org_id is not None else ""},
    )
    await session.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
