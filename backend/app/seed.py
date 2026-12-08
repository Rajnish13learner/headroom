"""Idempotent demo data: **two** organisations on one deployment.

Two, not one, on purpose. Multi-tenancy you cannot see is multi-tenancy nobody believes:
with Northwind and Meridian side by side, the isolation is demonstrable in the UI (sign in
to one, you cannot reach the other's people, requests, documents or audit trail) and the
per-organisation policy is visible too - they run different thresholds, different
timezones and different vocabulary.

Northwind Logistics (preset ``logistics``) carries the full scenario, including every
approver-routing edge case and every operational extra. Meridian Health (preset
``healthcare``) is smaller and exists mainly to be the other tenant, with a genuinely
different configuration so "policy is per customer" is not just a claim.

All names are fictional and e-mails use the ``.demo`` TLD, so nothing here can be mistaken
for a real mailbox.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core import clock
from app.core.db import get_sessionmaker, open_session
from app.core.logging import log
from app.core.security import hash_password
from app.core.tenancy import bind_session, use_org
from app.domain.enums import Action, Role
from app.models import BlackoutPeriod, Department, LeaveRequest, Organization, User
from app.seed_docs import make_pdf
from app.services.leave_service import Actor, LeaveService, Upload
from app.services.org_service import policy_for_org

DEMO_PASSWORD = "Headroom@2026"
DEMO_SLUG = "northwind"
SECOND_SLUG = "meridian"

# Shown on the login page as one-click sign-ins. All in the Northwind workspace.
DEMO_ACCOUNTS: list[dict[str, object]] = [
    {
        "name": "Rohan Mehta",
        "email": "rohan@northwind.demo",
        "role": Role.EMPLOYEE,
        "title": "Warehouse Technician",
        "blurb": "Employee. Apply, see team capacity live, upload documents.",
    },
    {
        "name": "Ananya Sharma",
        "email": "ananya@northwind.demo",
        "role": Role.MANAGER,
        "title": "Operations Manager",
        "blurb": "Manager (L1). Team calendar, approve/reject/ask for info.",
    },
    {
        "name": "Vikram Rao",
        "email": "vikram@northwind.demo",
        "role": Role.HOD,
        "title": "Head of Operations",
        "blurb": "Department head (L2). On leave today - Meera covers his queue.",
    },
    {
        "name": "Meera Joshi",
        "email": "meera@northwind.demo",
        "role": Role.HOD,
        "title": "Head of Customer Service",
        "blurb": "Dept head + Vikram's delegate. Sees a reused certificate flagged.",
    },
    {
        "name": "Priya Nair",
        "email": "priya@northwind.demo",
        "role": Role.HR_ADMIN,
        "title": "HR Business Partner",
        "blurb": "HR admin. People, departments, settings, freeze windows, audit log.",
    },
    {
        "name": "Kabir Singh",
        "email": "kabir@northwind.demo",
        "role": Role.EMPLOYEE,
        "title": "Customer Service Agent",
        "blurb": "Edge case: manager is also dept head, so L2 routes to HR.",
    },
]


@dataclass(slots=True)
class _People:
    by_key: dict[str, User]

    def __getitem__(self, key: str) -> User:
        return self.by_key[key]


async def seed() -> bool:
    """Create both demo workspaces. Returns False if anything is already seeded."""
    async with get_sessionmaker()() as session:
        if await session.scalar(select(func.count()).select_from(Organization)):
            return False

    # Each workspace is seeded inside its own tenant scope, so binding one does not leak
    # into the next - creating the second organisation's row would be rejected if it did.
    with use_org(None):
        northwind_id = await _seed_northwind()
    with use_org(None):
        meridian_id = await _seed_meridian()
    log.info("seeded_demo_data", organizations=[northwind_id, meridian_id])
    return True


async def _new_org(session: AsyncSession, **kwargs: object) -> Organization:
    """Insert the organisation row unbound, then bind the session to it.

    Order matters: the row cannot be written under its own RLS context because that
    context does not exist until the row does.
    """
    org = Organization(**kwargs)  # type: ignore[arg-type]
    session.add(org)
    await session.flush()
    await bind_session(session, org.id)
    return org


def _svc(session: AsyncSession, org: Organization) -> LeaveService:
    return LeaveService(
        session, org_id=org.id, policy=policy_for_org(org), timezone=org.timezone
    )


# --------------------------------------------------------------------------- tenant 1
async def _seed_northwind() -> int:
    async with get_sessionmaker()() as session:
        org = await _new_org(
            session,
            name="Northwind Logistics",
            slug=DEMO_SLUG,
            timezone="Asia/Kolkata",
            industry_preset="logistics",
            escalation_threshold_days=3,
            max_span_days=30,
            min_team_available_ratio=0.5,
        )
        pw = hash_password(DEMO_PASSWORD)

        def u(name: str, local: str, role: Role, title: str) -> User:
            return User(
                org_id=org.id,
                name=name,
                email=f"{local}@northwind.demo",
                role=role,
                title=title,
                password_hash=pw,
            )

        ops = Department(org_id=org.id, name="Operations")
        cs = Department(org_id=org.id, name="Customer Service")
        people_dept = Department(org_id=org.id, name="People & Culture")
        session.add_all([ops, cs, people_dept])
        await session.flush()

        p = {
            "priya": u("Priya Nair", "priya", Role.HR_ADMIN, "HR Business Partner"),
            "arjun": u("Arjun Desai", "arjun", Role.HR_ADMIN, "Head of HR"),
            "vikram": u("Vikram Rao", "vikram", Role.HOD, "Head of Operations"),
            "ananya": u("Ananya Sharma", "ananya", Role.MANAGER, "Operations Manager"),
            "rohan": u("Rohan Mehta", "rohan", Role.EMPLOYEE, "Warehouse Technician"),
            "sneha": u("Sneha Iyer", "sneha", Role.EMPLOYEE, "Inventory Analyst"),
            "dev": u("Dev Patel", "dev", Role.EMPLOYEE, "Forklift Operator"),
            "isha": u("Isha Kulkarni", "isha", Role.EMPLOYEE, "Dispatch Coordinator"),
            "meera": u("Meera Joshi", "meera", Role.HOD, "Head of Customer Service"),
            "kabir": u("Kabir Singh", "kabir", Role.EMPLOYEE, "Customer Service Agent"),
            "tara": u("Tara Menon", "tara", Role.EMPLOYEE, "Customer Service Agent"),
        }
        session.add_all(p.values())
        await session.flush()

        for k in ("priya", "arjun"):
            p[k].department_id = people_dept.id
        p["priya"].manager_id = p["arjun"].id
        p["vikram"].department_id, p["vikram"].manager_id = ops.id, p["arjun"].id
        p["ananya"].department_id, p["ananya"].manager_id = ops.id, p["vikram"].id
        for k in ("rohan", "sneha", "dev", "isha"):
            p[k].department_id, p[k].manager_id = ops.id, p["ananya"].id
        p["meera"].department_id, p["meera"].manager_id = cs.id, p["arjun"].id
        # Edge case: these two report to someone who is *also* their department head, so a
        # second sign-off cannot be the same person and has to fall through to HR.
        for k in ("kabir", "tara"):
            p[k].department_id, p[k].manager_id = cs.id, p["meera"].id
        ops.hod_id, cs.hod_id, people_dept.hod_id = (
            p["vikram"].id,
            p["meera"].id,
            p["arjun"].id,
        )
        p["vikram"].delegate_id = p["meera"].id  # covers his queue while he is away
        await session.commit()

        today = clock.today(org.timezone)

        def d(n: int) -> date:
            return today + timedelta(days=n)

        peak = date(today.year, 12, 20)
        if peak < today:
            peak = date(today.year + 1, 12, 20)
        session.add_all(
            [
                BlackoutPeriod(
                    org_id=org.id,
                    name="Peak dispatch window",
                    department_id=ops.id,
                    from_date=d(28),
                    to_date=d(34),
                    reason="Quarter-end outbound volume: full floor staffing required.",
                    created_by=p["arjun"].id,
                ),
                BlackoutPeriod(
                    org_id=org.id,
                    name="Year-end peak",
                    from_date=peak,
                    to_date=peak + timedelta(days=14),
                    reason="Highest order volume of the year.",
                    created_by=p["arjun"].id,
                ),
            ]
        )
        await session.commit()

        cert = make_pdf(
            [
                "CITYVIEW HOSPITAL, BENGALURU",
                "MEDICAL CERTIFICATE",
                "",
                f"This is to certify that Mr. Rohan Mehta was examined on {d(1):%d %b %Y}",
                "for a ligament injury of the right knee and is advised surgery and rest",
                f"from {d(14):%d %b %Y} to {d(18):%d %b %Y}.",
                "",
                "Dr. Kavita Rao, MBBS, MS (Ortho)  Reg. No. KMC-45821",
            ]
        )
        edited = make_pdf(
            [
                "CITY CARE CLINIC",
                "Medical certificate for Isha Kulkarni",
                f"Advised rest from {d(15):%d %b %Y} to {d(18):%d %b %Y} (viral fever).",
                "Dr. S. Menon",
            ],
            producer="Adobe Photoshop 25.0",
        )
        svc = _svc(session, org)

        # Vikram is on approved leave today, which is what activates Meera as his delegate.
        away = await svc.submit(
            Actor(p["vikram"]), from_date=d(0), to_date=d(2), reason="Family function in Mysuru"
        )
        await svc.decide(
            Actor(p["arjun"]), away.id, Action.APPROVE, comment="Enjoy. Meera covers."
        )

        await svc.submit(
            Actor(p["sneha"]), from_date=d(7), to_date=d(8), reason="Sister's engagement in Chennai"
        )
        knee = await svc.submit(
            Actor(p["rohan"]),
            from_date=d(14),
            to_date=d(18),
            reason="Knee surgery and recovery",
            uploads=[Upload("medical-certificate.pdf", "application/pdf", cert)],
        )
        await svc.decide(
            Actor(p["ananya"]),
            knee.id,
            Action.APPROVE,
            comment="Approved from my side. Cover arranged.",
        )
        dev_req = await svc.submit(
            Actor(p["dev"]), from_date=d(14), to_date=d(16), reason="Annual family trip"
        )
        await svc.decide(Actor(p["ananya"]), dev_req.id, Action.APPROVE, comment="Approved.")
        # A document whose PDF metadata says it passed through an image editor.
        await svc.submit(
            Actor(p["isha"]),
            from_date=d(15),
            to_date=d(18),
            reason="Viral fever, advised rest",
            uploads=[Upload("clinic-note.pdf", "application/pdf", edited)],
        )
        agent_req = await svc.submit(
            Actor(p["tara"]), from_date=d(3), to_date=d(3), reason="Passport appointment"
        )
        await svc.decide(
            Actor(p["meera"]), agent_req.id, Action.APPROVE, comment="Fine, swap done with Kabir."
        )
        # The same file as Rohan's, on someone else's request -> verification flags it.
        info = await svc.submit(
            Actor(p["kabir"]),
            from_date=d(21),
            to_date=d(25),
            reason="Family emergency back home",
            uploads=[Upload("certificate.pdf", "application/pdf", cert)],
        )
        await svc.decide(
            Actor(p["meera"]),
            info.id,
            Action.REQUEST_INFO,
            comment="Can you confirm whether you can cover the 23rd morning shift?",
        )
        rej = await svc.submit(
            Actor(p["sneha"]), from_date=d(30), to_date=d(31), reason="Short trip to Goa"
        )
        await svc.decide(
            Actor(p["ananya"]),
            rej.id,
            Action.REJECT,
            comment="Peak dispatch window that week; please pick other dates.",
        )

        await _precheck_documents(session, org.id)
        return org.id


# --------------------------------------------------------------------------- tenant 2
async def _seed_meridian() -> int:
    """A second customer with deliberately different policy: stricter document threshold,
    a different timezone, and a higher minimum staffing ratio (a ward cannot run thin)."""
    async with get_sessionmaker()() as session:
        org = await _new_org(
            session,
            name="Meridian Health",
            slug=SECOND_SLUG,
            timezone="Europe/London",
            industry_preset="healthcare",
            escalation_threshold_days=2,
            max_span_days=21,
            max_advance_days=180,
            min_team_available_ratio=0.75,
        )
        pw = hash_password(DEMO_PASSWORD)

        def u(name: str, local: str, role: Role, title: str) -> User:
            return User(
                org_id=org.id,
                name=name,
                email=f"{local}@meridian.demo",
                role=role,
                title=title,
                password_hash=pw,
            )

        nursing = Department(org_id=org.id, name="Nursing")
        session.add(nursing)
        await session.flush()

        p = {
            "harriet": u("Harriet Blake", "harriet", Role.HR_ADMIN, "People Lead"),
            "olu": u("Olu Adeyemi", "olu", Role.HOD, "Head of Nursing"),
            "fiona": u("Fiona Clarke", "fiona", Role.MANAGER, "Ward Sister"),
            "sam": u("Sam Whitfield", "sam", Role.EMPLOYEE, "Staff Nurse"),
            "aisha": u("Aisha Rahman", "aisha", Role.EMPLOYEE, "Staff Nurse"),
            "tomas": u("Tomas Novak", "tomas", Role.EMPLOYEE, "Healthcare Assistant"),
        }
        session.add_all(p.values())
        await session.flush()
        p["olu"].department_id, p["olu"].manager_id = nursing.id, p["harriet"].id
        p["fiona"].department_id, p["fiona"].manager_id = nursing.id, p["olu"].id
        for k in ("sam", "aisha", "tomas"):
            p[k].department_id, p[k].manager_id = nursing.id, p["fiona"].id
        nursing.hod_id = p["olu"].id
        await session.commit()

        today = clock.today(org.timezone)
        svc = _svc(session, org)

        # Two days: under Meridian's threshold, so one sign-off and no document.
        short = await svc.submit(
            Actor(p["sam"]),
            from_date=today + timedelta(days=10),
            to_date=today + timedelta(days=11),
            reason="Pre-booked family weekend",
        )
        await svc.decide(
            Actor(p["fiona"]), short.id, Action.APPROVE, comment="Bank staff arranged."
        )
        await svc.submit(
            Actor(p["aisha"]),
            from_date=today + timedelta(days=11),
            to_date=today + timedelta(days=11),
            reason="Medical appointment",
        )
        # Three days: over *their* threshold though under Northwind's, so it needs a
        # document and a second sign-off. The same request would behave differently in the
        # other workspace - which is the point of per-organisation policy.
        note = make_pdf(
            [
                "MERIDIAN OCCUPATIONAL HEALTH",
                "FIT NOTE",
                f"Tomas Novak is advised rest from {today + timedelta(days=16):%d %b %Y}",
                f"to {today + timedelta(days=18):%d %b %Y} following a minor procedure.",
                "Dr. H. Whitmore, Occupational Health",
            ]
        )
        escalated = await svc.submit(
            Actor(p["tomas"]),
            from_date=today + timedelta(days=16),
            to_date=today + timedelta(days=18),
            reason="Minor procedure and recovery",
            uploads=[Upload("fit-note.pdf", "application/pdf", note)],
        )
        await svc.decide(
            Actor(p["fiona"]),
            escalated.id,
            Action.APPROVE,
            comment="Cover confirmed; over to Olu for the second sign-off.",
        )
        await _precheck_documents(session, org.id)
        return org.id


async def _precheck_documents(session: AsyncSession, org_id: int) -> None:
    """Run the offline document heuristics over everything seeded (no API key needed)."""
    from app.ai.doc_check import analyse

    reqs = (
        await session.scalars(
            select(LeaveRequest)
            .options(selectinload(LeaveRequest.employee), selectinload(LeaveRequest.attachments))
            .where(LeaveRequest.org_id == org_id)
        )
    ).all()
    for r in reqs:
        for att in r.attachments:
            await session.refresh(att, ["content"])
            att.ai_check = await analyse(session, att, r, model=None, live=False, org_id=org_id)
    await session.commit()


async def seed_into(org_id: int) -> None:  # pragma: no cover - convenience for scripts
    async for session in open_session(org_id):
        await _precheck_documents(session, org_id)
