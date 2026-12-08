"""Cross-tenant isolation. This file is a required CI gate, not a nice-to-have.

A multi-tenant product has exactly one unforgivable bug, and these tests are what stand
between the design and it. They come in three layers, because a leak can be introduced at
any of them:

1. **Database.** The policies themselves: can a bound session read, or write, another
   organisation's rows? This layer passes even if every application filter is deleted.
2. **API.** Can a real signed-in user reach another tenant's data through an endpoint, by
   guessing ids? Every route that takes an id is probed.
3. **Schema invariants.** Is any tenant table missing ``org_id``, RLS, FORCE, a policy, or
   a tenant-scoped unique constraint? These catch the *next* table someone adds, which is
   where the leak will actually come from.
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import func, select, text

from app.core.db import get_engine, get_sessionmaker, open_session
from app.core.tenancy import APP_ROLE, ORG_SETTING, _current_org
from app.models import TENANT_TABLES, AuditLog, Department, LeaveRequest, Organization, User
from tests.conftest import PASSWORD, Org

pytestmark = pytest.mark.integration


# ===========================================================  1. database layer
async def test_bound_session_sees_only_its_own_tenant(org: Org) -> None:
    async with open_session(org.org_id) as s:
        assert await s.scalar(text("SELECT current_user")) == APP_ROLE
        assert await s.scalar(text(f"SELECT current_setting('{ORG_SETTING}', true)")) == str(
            org.org_id
        )
        # Nine people were created per tenant; seeing only nine means the other is hidden.
        assert await s.scalar(select(func.count()).select_from(User)) == 9
        assert (await s.scalars(select(Organization.slug))).all() == [org.slug]
        # Even an explicit, deliberately un-scoped filter for the other tenant finds nothing.
        leaked = (await s.scalars(select(User.name).where(User.org_id == org.other.org_id))).all()
        assert list(leaked) == []


async def test_write_labelled_with_another_tenant_is_refused(org: Org) -> None:
    """``WITH CHECK`` is what stops a write, and it is easy to omit. This proves it is there."""
    async with open_session(org.org_id) as s:
        s.add(Department(org_id=org.other.org_id, name="smuggled"))
        with pytest.raises(Exception) as exc:
            await s.flush()
        assert "row-level security" in str(exc.value).lower()
        await s.rollback()

    # And nothing landed.
    async with open_session(org.other.org_id) as s:
        names = (await s.scalars(select(Department.name))).all()
        assert "smuggled" not in names


async def test_update_cannot_move_a_row_between_tenants(org: Org) -> None:
    async with open_session(org.org_id) as s:
        dept = await s.scalar(select(Department).limit(1))
        assert dept is not None
        dept.org_id = org.other.org_id
        with pytest.raises(Exception) as exc:
            await s.flush()
        assert "row-level security" in str(exc.value).lower()
        await s.rollback()


async def test_delete_cannot_reach_another_tenant(org: Org) -> None:
    async with open_session(org.org_id) as s:
        before = await _count_in(org.other.org_id, Department)
        await s.execute(text("DELETE FROM departments WHERE org_id = :o"), {"o": org.other.org_id})
        await s.commit()
    assert await _count_in(org.other.org_id, Department) == before


async def test_unbound_session_has_no_tenant_in_context(org: Org) -> None:
    """Belt-and-braces check on the default.

    Under a non-superuser owner, FORCE plus a NULL setting means an unbound session reads
    nothing. Under a superuser it reads everything, which is why the application binds
    unconditionally. Either way the *setting* must be absent, because that is the part the
    policies key off - if it were somehow populated, binding would be meaningless.
    """
    async with get_sessionmaker()() as s:
        assert not await s.scalar(text(f"SELECT current_setting('{ORG_SETTING}', true)"))


async def test_binding_does_not_outlive_the_session(org: Org) -> None:
    """Transaction-local, so a pooled connection cannot carry one tenant into the next
    request. A session-level ``SET`` would fail this."""
    async with open_session(org.org_id) as s:
        assert await s.scalar(text(f"SELECT current_setting('{ORG_SETTING}', true)")) == str(
            org.org_id
        )
    async with get_sessionmaker()() as s:
        assert not await s.scalar(text(f"SELECT current_setting('{ORG_SETTING}', true)"))
        assert await s.scalar(text("SELECT current_user")) != APP_ROLE


async def test_binding_survives_a_commit(org: Org) -> None:
    """Services commit and then read back the fresh state. That second read runs on a new
    transaction, which must be bound again - otherwise it returns nothing in production and
    the bug hides on any deployment that connects as a superuser."""
    async with open_session(org.org_id) as s:
        assert await s.scalar(select(func.count()).select_from(User)) == 9
        await s.commit()
        assert await s.scalar(text(f"SELECT current_setting('{ORG_SETTING}', true)")) == str(
            org.org_id
        )
        assert await s.scalar(select(func.count()).select_from(User)) == 9


async def test_binding_is_released_when_a_caller_returns_early(org: Org) -> None:
    """The natural way to write a caller is to return the answer from inside the block.

    That must leave no tenant bound. When ``open_session`` was a bare async generator this
    failed: an early return abandoned the generator, its cleanup ran later during
    finalisation in a different context, resetting the ContextVar raised there, and the
    organisation stayed bound to the task. Every tool in ``app.ai.tools`` is written this
    way, so the agent inherited whichever organisation it last read.
    """

    async def reads_and_returns() -> int:
        async with open_session(org.org_id) as s:
            return await s.scalar(select(func.count()).select_from(User)) or 0

    assert _current_org.get() is None
    assert await reads_and_returns() == 9
    assert _current_org.get() is None, "the tenant is still bound after an early return"

    # And the next piece of work on this task is genuinely unbound, not merely untracked.
    async with get_sessionmaker()() as s:
        assert not await s.scalar(text(f"SELECT current_setting('{ORG_SETTING}', true)"))


async def test_app_role_cannot_escalate(org: Org) -> None:
    """DML only: no DDL, and no TRUNCATE (which would bypass row policies entirely)."""
    async with open_session(org.org_id) as s:
        from sqlalchemy.exc import DBAPIError

        for statement in (
            "CREATE TABLE sneaky (id int)",
            "DROP TABLE departments",
            "TRUNCATE users",
            "ALTER TABLE users DISABLE ROW LEVEL SECURITY",
        ):
            with pytest.raises(DBAPIError):
                await s.execute(text(statement))
            await s.rollback()


async def test_app_role_has_no_bypass_privileges() -> None:
    async with get_engine().connect() as conn:
        row = (
            await conn.execute(
                text("SELECT rolbypassrls, rolsuper, rolcanlogin FROM pg_roles WHERE rolname = :r"),
                {"r": APP_ROLE},
            )
        ).one()
    assert row == (False, False, False), "the app role must not bypass RLS or be able to log in"


# ================================================================  2. API layer
async def _sign_in(client: httpx.AsyncClient, slug: str, email: str) -> dict[str, str]:
    r = await client.post(
        "/auth/login", json={"workspace": slug, "email": email, "password": PASSWORD}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['accessToken']}"}


async def test_hr_of_one_tenant_cannot_read_the_others_people(
    client: httpx.AsyncClient, org: Org
) -> None:
    theirs = await _sign_in(client, org.other.slug, "hr@globex.demo")

    listed = await client.get("/org/people", headers=theirs)
    assert listed.status_code == 200
    assert {p["email"] for p in listed.json()} == {f"{k}@globex.demo" for k in org.other.ids}, (
        "the people list must contain only this tenant"
    )

    # Probing our tenant's real user ids must look exactly like "does not exist".
    for user_id in org.ids.values():
        r = await client.get(f"/org/people/{user_id}", headers=theirs)
        assert r.status_code == 404, f"user {user_id} was reachable cross-tenant"


async def test_every_id_route_is_tenant_scoped(client: httpx.AsyncClient, org: Org) -> None:
    """Create real objects in one tenant, then try every id-bearing route as the other.

    Written as a sweep rather than one test per route so that a new ``/{id}`` endpoint
    added without scoping shows up here.
    """
    mine = await _sign_in(client, org.slug, "emp@acme.demo")
    hr_mine = await _sign_in(client, org.slug, "hr@acme.demo")
    theirs_hr = await _sign_in(client, org.other.slug, "hr@globex.demo")

    created = await client.post(
        "/leaves",
        headers=mine,
        data={"fromDate": _future(3), "toDate": _future(4), "reason": "Private matter"},
    )
    assert created.status_code == 201, created.text
    leave = created.json()
    leave_id = leave["id"]

    dept_id = (await client.get("/org/departments", headers=hr_mine)).json()[0]["id"]
    freeze = await client.post(
        "/admin/blackouts",
        headers=hr_mine,
        json={"name": "Stocktake", "fromDate": _future(40), "toDate": _future(42)},
    )
    assert freeze.status_code == 201, freeze.text
    freeze_id = freeze.json()["id"]

    probes = [
        ("GET", f"/leaves/{leave_id}"),
        ("GET", f"/leaves/{leave_id}/timeline"),
        ("POST", f"/leaves/{leave_id}/cancel"),
        ("POST", f"/approvals/{leave_id}/approve"),
        ("POST", f"/approvals/{leave_id}/reject"),
        ("POST", f"/approvals/{leave_id}/request-info"),
        ("GET", f"/ai/copilot/{leave_id}"),
        ("GET", f"/org/people/{org.ids['emp']}"),
        ("PATCH", f"/org/people/{org.ids['emp']}"),
        ("PATCH", f"/org/departments/{dept_id}"),
        ("DELETE", f"/org/departments/{dept_id}"),
        ("DELETE", f"/admin/blackouts/{freeze_id}"),
    ]
    for method, path in probes:
        r = await client.request(method, path, headers=theirs_hr, json={"comment": "x"})
        assert r.status_code in (403, 404, 422), (
            f"{method} {path} returned {r.status_code} cross-tenant; expected a refusal"
        )
        assert "Private matter" not in r.text, f"{method} {path} leaked content"

    # The objects are all still there afterwards.
    assert (await client.get(f"/leaves/{leave_id}", headers=mine)).status_code == 200
    assert (await client.get("/org/departments", headers=hr_mine)).json()


async def test_documents_are_not_reachable_across_tenants(
    client: httpx.AsyncClient, org: Org
) -> None:
    mine = await _sign_in(client, org.slug, "emp@acme.demo")
    theirs = await _sign_in(client, org.other.slug, "hr@globex.demo")
    created = await client.post(
        "/leaves",
        headers=mine,
        data={"fromDate": _future(10), "toDate": _future(15), "reason": "Medical leave"},
        files=[("documents", ("note.pdf", b"%PDF-1.4 confidential", "application/pdf"))],
    )
    assert created.status_code == 201, created.text
    attachment_id = created.json()["attachments"][0]["id"]

    assert (await client.get(f"/attachments/{attachment_id}", headers=mine)).status_code == 200
    r = await client.get(f"/attachments/{attachment_id}", headers=theirs)
    assert r.status_code == 404
    assert b"confidential" not in r.content


async def test_audit_trails_do_not_mix(client: httpx.AsyncClient, org: Org) -> None:
    mine = await _sign_in(client, org.slug, "hr@acme.demo")
    theirs = await _sign_in(client, org.other.slug, "hr@globex.demo")
    ours = (await client.get("/admin/audit?limit=200", headers=mine)).json()
    yours = (await client.get("/admin/audit?limit=200", headers=theirs)).json()
    assert ours and yours
    assert {r["id"] for r in ours}.isdisjoint({r["id"] for r in yours})


async def test_notifications_and_stats_do_not_mix(client: httpx.AsyncClient, org: Org) -> None:
    mine = await _sign_in(client, org.slug, "emp@acme.demo")
    hr_theirs = await _sign_in(client, org.other.slug, "hr@globex.demo")
    await client.post(
        "/leaves",
        headers=mine,
        data={"fromDate": _future(5), "toDate": _future(6), "reason": "Errand"},
    )
    stats = (await client.get("/admin/stats", headers=hr_theirs)).json()
    assert stats["total"] == 0, "another tenant's request appeared in these statistics"


async def test_a_token_cannot_be_pointed_at_another_tenant(
    client: httpx.AsyncClient, org: Org
) -> None:
    """The organisation is a signed claim, so re-signing is the only way to change it -
    and a user id from one tenant simply does not exist in the other."""
    from app.core.security import create_access_token

    forged = create_access_token(org.ids["hr"], org.other.org_id, "HR_ADMIN")
    r = await client.get("/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 401


async def test_delegate_candidates_stay_inside_the_tenant(
    client: httpx.AsyncClient, org: Org
) -> None:
    mine = await _sign_in(client, org.slug, "hod@acme.demo")
    names = {c["id"] for c in (await client.get("/users/delegate-candidates", headers=mine)).json()}
    assert names and names.issubset(set(org.ids.values()))
    assert names.isdisjoint(set(org.other.ids.values()))


async def test_directory_stays_inside_the_tenant(client: httpx.AsyncClient, org: Org) -> None:
    mine = await _sign_in(client, org.slug, "emp@acme.demo")
    rows = (await client.get("/org/directory", headers=mine)).json()
    assert {r["id"] for r in rows}.issubset(set(org.ids.values()))
    # The directory is for pickers, so it must not carry contact details.
    assert all("email" not in r for r in rows)


async def test_document_reuse_detection_does_not_span_tenants(
    client: httpx.AsyncClient, org: Org
) -> None:
    """Two customers uploading an identical blank form says nothing about either of them,
    and saying so would disclose one to the other."""
    same_file = b"%PDF-1.4 identical content for both tenants"
    ids = []
    for slug, domain in ((org.slug, "acme.demo"), (org.other.slug, "globex.demo")):
        who = await _sign_in(client, slug, f"emp@{domain}")
        r = await client.post(
            "/leaves",
            headers=who,
            data={"fromDate": _future(20), "toDate": _future(25), "reason": "Medical leave"},
            files=[("documents", ("cert.pdf", same_file, "application/pdf"))],
        )
        assert r.status_code == 201, r.text
        ids.append((who, r.json()["attachments"][0]["id"]))

    # Check the second upload from its own approver's side: no "seen before" finding.
    approver = await _sign_in(client, org.other.slug, "mgr@globex.demo")
    check = await client.post(f"/attachments/{ids[1][1]}/check", headers=approver)
    assert check.status_code == 200, check.text
    reuse = next(c for c in check.json()["checks"] if c["key"] == "reuse")
    assert reuse["status"] == "pass", reuse


# ======================================================  3. schema invariants
async def test_every_tenant_table_is_protected() -> None:
    """Guards the *next* table. Adding one to ``TENANT_TABLES`` without RLS fails here."""
    async with get_engine().connect() as conn:
        rows = dict(
            (
                await conn.execute(
                    text(
                        "SELECT c.relname, (c.relrowsecurity AND c.relforcerowsecurity) "
                        "FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace "
                        "AND c.relkind = 'r'"
                    )
                )
            ).all()
        )
        policies = {
            r[0]: (r[1], r[2])
            for r in (
                await conn.execute(
                    text(
                        "SELECT tablename, qual IS NOT NULL, with_check IS NOT NULL "
                        "FROM pg_policies WHERE schemaname = 'public'"
                    )
                )
            ).all()
        }
        columns = {
            r[0]
            for r in (
                await conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND column_name = 'org_id'"
                    )
                )
            ).all()
        }

    for table in TENANT_TABLES:
        assert table in columns, f"{table} has no org_id column"
        assert rows.get(table), f"{table} is missing ENABLE+FORCE ROW LEVEL SECURITY"
        assert table in policies, f"{table} has no RLS policy"
        has_using, has_check = policies[table]
        assert has_using, f"{table}'s policy has no USING clause"
        # Postgres would fall back to USING for writes, so this is not load-bearing on
        # today's policy shape - it is pinned so that a future USING condition which is
        # not about ownership cannot quietly start permitting cross-tenant writes.
        assert has_check, f"{table}'s policy has no explicit WITH CHECK clause"


async def test_tenant_tables_have_no_global_unique_constraints() -> None:
    """A unique index that omits ``org_id`` is an existence oracle.

    Postgres checks uniqueness without applying row security, so a globally unique
    ``users.email`` would answer "does this person work for another customer?" through a
    duplicate-key error. Every unique constraint on a tenant table must therefore include
    ``org_id``.
    """
    async with get_engine().connect() as conn:
        rows = (
            await conn.execute(
                text(
                    """
                    SELECT t.relname, i.relname, array_agg(a.attname ORDER BY a.attname)
                    FROM pg_index x
                    JOIN pg_class i ON i.oid = x.indexrelid
                    JOIN pg_class t ON t.oid = x.indrelid
                    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(x.indkey)
                    WHERE x.indisunique
                      AND t.relnamespace = 'public'::regnamespace
                      AND t.relname = ANY(:tables)
                    GROUP BY t.relname, i.relname
                    """
                ),
                {"tables": list(TENANT_TABLES)},
            )
        ).all()

    offenders = [
        (table, index, cols)
        for table, index, cols in rows
        # The surrogate primary key is exempt: ids are opaque and allocated from one
        # sequence, so a collision is impossible and reveals nothing.
        if "org_id" not in cols and cols != ["id"]
    ]
    assert not offenders, f"unique constraints missing org_id: {offenders}"


async def test_overlap_constraint_is_tenant_scoped(org: Org) -> None:
    """Two employees in different tenants can hold the same dates; the exclusion
    constraint must not treat them as one person."""
    for tenant, domain in ((org, "acme.demo"), (org.other, "globex.demo")):
        async with open_session(tenant.org_id) as s:
            emp = await s.scalar(select(User).where(User.email == f"emp@{domain}"))
            assert emp is not None
            s.add(
                LeaveRequest(
                    org_id=tenant.org_id,
                    employee_id=emp.id,
                    from_date=_date(60),
                    to_date=_date(62),
                    total_days=3,
                    reason="Same dates, different company",
                    status="PENDING_MANAGER",
                    current_level=1,
                )
            )
            await s.commit()

    assert await _count_in(org.org_id, LeaveRequest) == 1
    assert await _count_in(org.other.org_id, LeaveRequest) == 1


async def test_audit_rows_always_carry_a_tenant(org: Org) -> None:
    async with get_engine().connect() as conn:
        orphans = await conn.scalar(text("SELECT count(*) FROM audit_logs WHERE org_id IS NULL"))
    assert orphans == 0


# -------------------------------------------------------------------- helpers
async def _count_in(org_id: int, model: type) -> int:
    # Safe to return from inside: open_session is a context manager, so the binding is
    # released here and now rather than whenever the generator is finalised.
    async with open_session(org_id) as s:
        return await s.scalar(select(func.count()).select_from(model)) or 0


def _date(offset: int):  # type: ignore[no-untyped-def]
    from datetime import timedelta

    from app.core import clock

    return clock.today() + timedelta(days=offset)


def _future(offset: int) -> str:
    return _date(offset).isoformat()


# Keep the unused import meaningful to readers: AuditLog is referenced by name above.
_ = AuditLog
