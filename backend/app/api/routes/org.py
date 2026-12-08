"""Workspace administration: settings, departments and people.

The inherited project had no equivalent of this file: departments, reporting lines and
roles came out of ``seed.py``, so onboarding a company meant editing Python and
redeploying. These endpoints are what make the product self-serve.

All of it is HR-administrator only, and every mutation lands in the same append-only audit
trail as a leave decision - "who changed Priya's manager, and when?" is as answerable as
"who approved this leave?".
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, status
from sqlalchemy import func, select

from app.api.deps import CurrentOrg, CurrentUser, HRUser, SessionDep
from app.api.presenters import department_out, org_settings_out, person_out
from app.core import clock
from app.models import Department, User
from app.schemas import (
    DepartmentIn,
    DepartmentOut,
    DepartmentPatch,
    OrgOverviewOut,
    OrgSettingsIn,
    OrgSettingsOut,
    PersonCreatedOut,
    PersonIn,
    PersonOut,
    PersonPatch,
)
from app.services import org_service

router = APIRouter(prefix="/org", tags=["organisation"])


# ------------------------------------------------------------------------- settings
@router.get("/settings", response_model=OrgSettingsOut)
async def get_settings_(_: HRUser, org: CurrentOrg) -> OrgSettingsOut:
    return org_settings_out(org)


@router.patch("/settings", response_model=OrgSettingsOut)
async def update_settings(
    body: OrgSettingsIn, user: HRUser, org: CurrentOrg, session: SessionDep
) -> OrgSettingsOut:
    updated = await org_service.update_organization(
        session, org, user, body.model_dump(exclude_unset=True, exclude_none=True)
    )
    return org_settings_out(updated)


@router.get("/overview", response_model=OrgOverviewOut)
async def overview(_: HRUser, org: CurrentOrg, session: SessionDep) -> OrgOverviewOut:
    return OrgOverviewOut(**await org_service.org_overview(session, org.id))  # type: ignore[arg-type]


@router.get("/timezones", response_model=list[str])
async def timezones(_: CurrentUser) -> list[str]:
    """Timezones offered in the settings UI, rather than a free-text field to mistype."""
    import zoneinfo

    return sorted(
        z for z in zoneinfo.available_timezones() if "/" in z and not z.startswith("Etc/")
    )


# ---------------------------------------------------------------------- departments
@router.get("/departments", response_model=list[DepartmentOut])
async def list_departments(
    user: CurrentUser, org: CurrentOrg, session: SessionDep
) -> list[DepartmentOut]:
    """Readable by anyone signed in: the apply form and people pickers need the names."""
    depts = await org_service.list_departments(session, org.id)
    counts = dict(
        (
            await session.execute(
                select(User.department_id, func.count())
                .where(User.org_id == org.id, User.is_active.is_(True))
                .group_by(User.department_id)
            )
        ).all()
    )
    return [department_out(d, counts.get(d.id, 0)) for d in depts]


@router.post("/departments", response_model=DepartmentOut, status_code=status.HTTP_201_CREATED)
async def create_department(
    body: DepartmentIn, user: HRUser, org: CurrentOrg, session: SessionDep
) -> DepartmentOut:
    dept = await org_service.add_department(
        session, org, user, name=body.name, hod_id=body.hod_id
    )
    await session.refresh(dept, ["hod"])
    return department_out(dept)


@router.patch("/departments/{dept_id}", response_model=DepartmentOut)
async def patch_department(
    dept_id: int,
    body: DepartmentPatch,
    user: HRUser,
    org: CurrentOrg,
    session: SessionDep,
) -> DepartmentOut:
    dept = await org_service.update_department(
        session,
        org,
        user,
        dept_id,
        name=body.name,
        hod_id=body.hod_id,
        clear_hod=body.clear_hod,
    )
    await session.refresh(dept, ["hod"])
    return department_out(dept)


@router.delete("/departments/{dept_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_department(
    dept_id: int, user: HRUser, org: CurrentOrg, session: SessionDep
) -> None:
    await org_service.delete_department(session, org, user, dept_id)


# --------------------------------------------------------------------------- people
@router.get("/people", response_model=list[PersonOut])
async def list_people(
    _: HRUser,
    org: CurrentOrg,
    session: SessionDep,
    include_inactive: bool = Query(default=True, alias="includeInactive"),
) -> list[PersonOut]:
    people = await org_service.list_people(session, org.id, include_inactive=include_inactive)
    return [person_out(p) for p in people]


@router.get("/people/{user_id}", response_model=PersonOut)
async def get_person(
    user_id: int, _: HRUser, org: CurrentOrg, session: SessionDep
) -> PersonOut:
    return person_out(await org_service.get_person(session, org.id, user_id))


@router.post("/people", response_model=PersonCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_person(
    body: PersonIn, user: HRUser, org: CurrentOrg, session: SessionDep
) -> PersonCreatedOut:
    result = await org_service.add_person(
        session,
        org,
        user,
        name=body.name,
        email=body.email,
        role=body.role,
        title=body.title,
        employee_code=body.employee_code,
        manager_id=body.manager_id,
        department_id=body.department_id,
        joined_on=body.joined_on,
        password=body.password,
    )
    person = await org_service.get_person(session, org.id, result.user.id)
    return PersonCreatedOut(person=person_out(person), invitation_token=result.token)


@router.patch("/people/{user_id}", response_model=PersonOut)
async def patch_person(
    user_id: int, body: PersonPatch, user: HRUser, org: CurrentOrg, session: SessionDep
) -> PersonOut:
    updated = await org_service.update_person(
        session, org, user, user_id, body.model_dump(exclude_unset=True)
    )
    return person_out(updated)


@router.post("/people/{user_id}/resend-invitation", response_model=dict)
async def resend_invitation(
    user_id: int, user: HRUser, org: CurrentOrg, session: SessionDep
) -> dict[str, str]:
    token = await org_service.resend_invitation(session, org, user, user_id)
    return {"invitationToken": token}


@router.get("/directory", response_model=list[dict])
async def directory(
    user: CurrentUser, org: CurrentOrg, session: SessionDep
) -> list[dict[str, Any]]:
    """Names and reporting lines, for pickers anyone may use (manager, HOD, delegate).

    Deliberately not ``/people``: it carries no e-mail, employee code or joining date, so
    an ordinary employee can fill in a form without being handed the staff list.
    """
    rows = (
        await session.execute(
            select(User.id, User.name, User.title, User.role, Department.name)
            .join(Department, Department.id == User.department_id, isouter=True)
            .where(User.org_id == org.id, User.is_active.is_(True))
            .order_by(User.name)
        )
    ).all()
    return [
        {
            "id": r[0],
            "name": r[1],
            "title": r[2],
            "role": r[3].value,
            "department": r[4],
        }
        for r in rows
    ]


@router.get("/today", response_model=dict)
async def org_today(org: CurrentOrg, _: CurrentUser) -> dict[str, str]:
    """The organisation's current date, so the client never computes "today" in its own
    timezone and disagrees with the server about whether a date is in the past."""
    return {"today": clock.today(org.timezone).isoformat(), "timezone": org.timezone}
