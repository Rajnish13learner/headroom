"""Test harness.

Integration tests run against a real Postgres. The exclusion constraint, row versioning,
the append-only trigger and - above all - Row-Level Security are database features, and a
mock of them would test nothing. RLS in particular is the whole isolation story, so it has
to be exercised against the real policies.

Every test gets **two** organisations from the ``org`` fixture. The second one is not
decoration: a single-tenant fixture makes cross-tenant leaks unreachable by construction,
so the tests that matter most could never fail.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest

TEST_DB = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://headroom:headroom@localhost:5432/headroom_test"
)
os.environ.update(
    DATABASE_URL=TEST_DB,
    ENVIRONMENT="test",
    SEED_DEMO_DATA="false",
    DEMO_MODE="false",
    LLM_PROVIDER="fake",
    LOG_LEVEL="WARNING",
)


if sys.platform == "win32":  # psycopg async can't use the Proactor loop (app/core/compat.py)
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]


def _ensure_database() -> None:
    import psycopg

    base, _, name = TEST_DB.replace("postgresql+psycopg://", "postgresql://").rpartition("/")
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{name}"')


def _migrate() -> None:
    from alembic.config import Config

    from alembic import command

    here = os.path.dirname(os.path.dirname(__file__))
    cfg = Config(os.path.join(here, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "alembic"))
    cfg.attributes["database_url"] = TEST_DB
    cfg.attributes["skip_logging"] = True
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session")
def migrated_db() -> None:
    try:
        _ensure_database()
    except Exception as e:  # pragma: no cover
        pytest.skip(
            f"Postgres not reachable for integration tests ({e}). Run: docker compose up -d db"
        )
    _migrate()


@pytest.fixture(scope="session")
async def app(migrated_db: None) -> AsyncIterator[object]:
    from asgi_lifespan import LifespanManager

    from app.main import create_app

    application = create_app()
    async with LifespanManager(application):
        yield application


TENANT_TRUNCATE = (
    "notifications, invitations, blackout_periods, agent_runs, audit_logs, comments, "
    "attachments, approval_steps, leave_requests, departments, users, organizations"
)


@pytest.fixture(autouse=True)
async def _clean(request: pytest.FixtureRequest) -> AsyncIterator[None]:
    if "app" not in request.fixturenames:
        yield
        return
    from app.core.hardening import ai_limiter, login_limiter

    login_limiter.reset()
    ai_limiter.reset()
    from sqlalchemy import text

    from app.core.db import get_engine

    async with get_engine().begin() as conn:
        # TRUNCATE neither fires the append-only row trigger nor consults RLS policies,
        # which is exactly why it is used here and denied to the application role.
        await conn.execute(text(f"TRUNCATE {TENANT_TRUNCATE} RESTART IDENTITY CASCADE"))
    yield


@dataclass
class Tenant:
    """One organisation's ids and bearer tokens.

    Engineering: emp & peer -> mgr -> hod(HOD).  Crew: crew -> lead (manager AND HOD).
    HR: hr, hr2.  ``outsider`` is unrelated to everyone.
    """

    org_id: int
    slug: str
    ids: dict[str, int] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)

    def h(self, who: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[who]}"}


@dataclass
class Org(Tenant):
    """The organisation under test, plus a second one that must stay invisible to it."""

    other: Tenant = None  # type: ignore[assignment]


PASSWORD = "Test@12345"
_SPEC = {
    "hr": "HR_ADMIN",
    "hr2": "HR_ADMIN",
    "hod": "HOD",
    "mgr": "MANAGER",
    "emp": "EMPLOYEE",
    "peer": "EMPLOYEE",
    "lead": "HOD",
    "crew": "EMPLOYEE",
    "outsider": "EMPLOYEE",
}


async def _build_tenant(name: str, slug: str, email_domain: str, **policy: object) -> Tenant:
    """Create one organisation with the standard cast. Mirrors what a real workspace looks
    like after onboarding, built directly for speed."""
    from app.core.db import get_sessionmaker
    from app.core.security import create_access_token, hash_password
    from app.core.tenancy import bind_session
    from app.domain.enums import Role
    from app.models import Department, Organization, User

    pw = hash_password(PASSWORD)
    async with get_sessionmaker()() as s:
        org = Organization(name=name, slug=slug, timezone="UTC", **policy)  # type: ignore[arg-type]
        s.add(org)
        await s.flush()
        await bind_session(s, org.id)

        eng = Department(org_id=org.id, name="Eng")
        crew_d = Department(org_id=org.id, name="Crew")
        other_d = Department(org_id=org.id, name="X")
        s.add_all([eng, crew_d, other_d])
        await s.flush()

        users = {
            k: User(
                org_id=org.id,
                name=k.title(),
                email=f"{k}@{email_domain}",
                role=Role(r),
                password_hash=pw,
            )
            for k, r in _SPEC.items()
        }
        s.add_all(users.values())
        await s.flush()
        u = users
        u["hod"].department_id = eng.id
        u["mgr"].department_id, u["mgr"].manager_id = eng.id, u["hod"].id
        for k in ("emp", "peer"):
            u[k].department_id, u[k].manager_id = eng.id, u["mgr"].id
        u["lead"].department_id = crew_d.id
        u["crew"].department_id, u["crew"].manager_id = crew_d.id, u["lead"].id
        u["outsider"].department_id = other_d.id
        u["outsider"].manager_id = u["hr"].id
        eng.hod_id, crew_d.hod_id = u["hod"].id, u["lead"].id
        await s.commit()
        return Tenant(
            org_id=org.id,
            slug=slug,
            ids={k: v.id for k, v in users.items()},
            tokens={
                k: create_access_token(v.id, org.id, v.role.value) for k, v in users.items()
            },
        )


@pytest.fixture
async def org(app: object) -> Org:
    from app.core.tenancy import use_org

    # Each build is scoped, so the first tenant's binding cannot leak into the second -
    # if it did, creating the second organisation's row would be refused by its own
    # WITH CHECK policy, which is a confusing way to find out.
    with use_org(None):
        primary = await _build_tenant("Acme Ltd", "acme", "acme.demo")
    with use_org(None):
        second = await _build_tenant("Globex Inc", "globex", "globex.demo")
    return Org(
        org_id=primary.org_id,
        slug=primary.slug,
        ids=primary.ids,
        tokens=primary.tokens,
        other=second,
    )


@pytest.fixture
async def client(app: object) -> AsyncIterator[object]:
    import httpx

    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as c:
        yield c
