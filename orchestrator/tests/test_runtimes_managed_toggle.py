"""An organization removes the Factorial Managed runtime for good, and gets it back in one click."""

from __future__ import annotations

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.api.services.organizations import default_organization_id
from orchestrator.db.models import Organization, Runtime, StepKind, StepRun, StepRunStatus
from orchestrator.factorial.managed_runtime import MANAGED_SLUG, REMOVED_KEY, managed_details
from orchestrator.settings import ManagedModel, ManagedSandbox, Settings
from tests.api_harness import build_app, client_for, make_settings, seed_project, seed_ticket

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.usefixtures("master_key"),
    pytest.mark.asyncio(loop_scope="session"),
]

BUILD = "factorial-claude:0b8f0a52-1111-4222-8333-444455556666"
MANAGED = "/api/orgs/default/runtimes/managed"


def _managed() -> Settings:
    settings = make_settings(
        managed=ManagedSandbox(api_key=SecretStr("e2b"), templates={"claude": BUILD})
    )
    settings.model.managed = ManagedModel(anthropic_api_key=SecretStr("sk-ant"))
    return settings


async def _fresh_default(session: AsyncSession, *, removed: bool = False) -> Organization:
    organization = await session.get(Organization, await default_organization_id(session))
    assert organization is not None
    await session.execute(
        delete(Runtime).where(
            Runtime.organization_id == organization.id, Runtime.slug == MANAGED_SLUG
        )
    )
    rest = {k: v for k, v in (organization.settings or {}).items() if k != REMOVED_KEY}
    organization.settings = {**rest, REMOVED_KEY: True} if removed else rest
    await session.flush()
    return organization


async def _managed_row(session: AsyncSession, organization: Organization) -> Runtime:
    row = Runtime(
        organization_id=organization.id,
        slug=MANAGED_SLUG,
        name="Factorial Managed",
        type="claude_api",
        details=managed_details(),
        metadata_={},
    )
    session.add(row)
    await session.flush()
    return row


async def _removed(session: AsyncSession, organization: Organization) -> bool:
    await session.refresh(organization)
    return bool((organization.settings or {}).get(REMOVED_KEY))


async def test_delete_managed_sets_flag(auth: dict[str, str], async_session: AsyncSession) -> None:
    organization = await _fresh_default(async_session)
    row = await _managed_row(async_session, organization)
    async with client_for(build_app(_managed(), async_session)) as client:
        response = await client.delete(f"/api/runtimes/{row.id}", headers=auth)
    assert response.status_code == 204, response.text
    assert await _removed(async_session, organization)


async def test_delete_live_keeps_flag_clear(
    auth: dict[str, str], async_session: AsyncSession
) -> None:
    organization = await _fresh_default(async_session)
    row = await _managed_row(async_session, organization)
    ticket = await seed_ticket(async_session, await seed_project(async_session))
    async_session.add(
        StepRun(ticket_id=ticket.id, step_name="plan", kind=StepKind.AGENT, attempt=1,
                status=StepRunStatus.RUNNING, runtime_run_id="run-1", runtime_id=row.id)
    )
    await async_session.flush()
    async with client_for(build_app(_managed(), async_session)) as client:
        response = await client.delete(f"/api/runtimes/{row.id}", headers=auth)
    assert response.status_code == 409
    assert not await _removed(async_session, organization)


async def test_readd_creates_and_clears_flag(
    auth: dict[str, str], async_session: AsyncSession
) -> None:
    organization = await _fresh_default(async_session, removed=True)
    async with client_for(build_app(_managed(), async_session)) as client:
        response = await client.post(MANAGED, headers=auth)
    assert response.status_code == 201, response.text
    assert response.json()["slug"] == MANAGED_SLUG
    assert not await _removed(async_session, organization)
    rows = await async_session.scalars(
        select(Runtime).where(
            Runtime.organization_id == organization.id, Runtime.slug == MANAGED_SLUG
        )
    )
    assert len(rows.all()) == 1


async def test_readd_when_present_409(auth: dict[str, str], async_session: AsyncSession) -> None:
    organization = await _fresh_default(async_session)
    await _managed_row(async_session, organization)
    async with client_for(build_app(_managed(), async_session)) as client:
        response = await client.post(MANAGED, headers=auth)
    assert response.status_code == 409
    assert "already" in response.json()["detail"]


async def test_readd_not_offered_409_keeps_flag(
    auth: dict[str, str], async_session: AsyncSession
) -> None:
    organization = await _fresh_default(async_session, removed=True)
    async with client_for(build_app(make_settings(), async_session)) as client:
        response = await client.post(MANAGED, headers=auth)
    assert response.status_code == 409
    assert "not offer" in response.json()["detail"]
    assert await _removed(async_session, organization)


async def test_options_report_managed_default(
    auth: dict[str, str], async_session: AsyncSession
) -> None:
    organization = await _fresh_default(async_session)
    async with client_for(build_app(_managed(), async_session)) as client:
        absent = (await client.get(MANAGED, headers=auth)).json()
        await _managed_row(async_session, organization)
        present = (await client.get(MANAGED, headers=auth)).json()
    async with client_for(build_app(make_settings(), async_session)) as client:
        unoffered = (await client.get(MANAGED, headers=auth)).json()
    assert absent == {"offered": True, "present": False}
    assert present == {"offered": True, "present": True}
    assert unoffered["offered"] is False


async def test_org_settings_read_and_write_after_managed_delete(
    auth: dict[str, str], async_session: AsyncSession
) -> None:
    organization = await _fresh_default(async_session)
    row = await _managed_row(async_session, organization)
    async with client_for(build_app(_managed(), async_session)) as client:
        assert (await client.delete(f"/api/runtimes/{row.id}", headers=auth)).status_code == 204
        read = await client.get("/api/orgs/default", headers=auth)
        assert read.status_code == 200, read.text
        assert read.json()["settings"] == {"managed_runtime_removed": True}
        write = await client.patch(
            "/api/orgs/default/settings", headers=auth, json={REMOVED_KEY: False}
        )
    assert write.status_code == 200, write.text
    assert write.json() == {"managed_runtime_removed": True}
    assert await _removed(async_session, organization)
