"""Every organization starts with the Factorial Managed runtime, unless it removed it."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.access.decision import Caller
from orchestrator.api.services import membership
from orchestrator.db.models import AppUser, Organization, Runtime
from orchestrator.factorial.managed_runtime import (
    MANAGED_NAME,
    MANAGED_SLUG,
    REMOVED_KEY,
    managed_details,
    seed_all_orgs,
    seed_managed_runtime,
)
from orchestrator.plans import Unmetered
from orchestrator.settings import ManagedModel, ManagedSandbox, Settings
from tests.api_harness import make_settings

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

BUILD = "factorial-claude:0b8f0a52-1111-4222-8333-444455556666"


def _managed(*, model_key: bool = True) -> Settings:
    settings = make_settings(
        managed=ManagedSandbox(api_key=SecretStr("e2b"), templates={"claude": BUILD})
    )
    if model_key:
        settings.model.managed = ManagedModel(anthropic_api_key=SecretStr("sk-ant"))
    return settings


async def _org(session: AsyncSession, **settings: object) -> Organization:
    organization = Organization(
        slug=f"seed-{uuid4().hex[:8]}", name="S", updated_by="t", settings=dict(settings)
    )
    session.add(organization)
    await session.flush()
    return organization


async def _runtimes(session: AsyncSession, organization_id: int) -> list[Runtime]:
    return list(
        (
            await session.scalars(
                select(Runtime).where(
                    Runtime.organization_id == organization_id, Runtime.slug == MANAGED_SLUG
                )
            )
        ).all()
    )


async def test_new_org_gets_managed_runtime(
    isolated_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with isolated_maker() as session:
        user = AppUser(email=f"{uuid4().hex[:8]}@example.com", name="U")
        session.add(user)
        await session.flush()
        organization = await membership.create_organization(
            session, Caller(user.email), name="N", slug=f"new-{uuid4().hex[:8]}",
            setup_token=False, plans=Unmetered(), settings=_managed(),
        )
        await session.commit()
        [row] = await _runtimes(session, organization.id)
    assert (row.name, row.type) == (MANAGED_NAME, "claude_api")
    assert row.details == managed_details()
    assert row.details == {"isolation": "e2b", "sandbox_key": "managed", "model_key": "managed"}


async def test_no_seed_without_managed_key(
    isolated_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with isolated_maker() as session:
        organization = await _org(session)
        assert await seed_managed_runtime(
            session, organization, _managed(model_key=False), actor="t"
        ) is None
        assert await _runtimes(session, organization.id) == []


async def test_seed_skips_existing_slug(
    isolated_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with isolated_maker() as session:
        organization = await _org(session)
        session.add(
            Runtime(organization_id=organization.id, slug=MANAGED_SLUG, name="Mine",
                    type="claude_api", details={})
        )
        await session.flush()
        assert await seed_managed_runtime(session, organization, _managed(), actor="t") is None
        [row] = await _runtimes(session, organization.id)
        assert row.name == "Mine"


async def test_seed_respects_removed_flag(
    isolated_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with isolated_maker() as session:
        organization = await _org(session, **{REMOVED_KEY: True})
        assert await seed_managed_runtime(session, organization, _managed(), actor="t") is None
        assert await _runtimes(session, organization.id) == []


async def test_force_clears_flag(isolated_maker: async_sessionmaker[AsyncSession]) -> None:
    async with isolated_maker() as session:
        organization = await _org(session, **{REMOVED_KEY: True}, other=1)
        await session.commit()
        row = await seed_managed_runtime(
            session, organization, _managed(), actor="t", force=True
        )
        await session.commit()
        assert row is not None
    async with isolated_maker() as session:
        stored = await session.get(Organization, organization.id)
        assert stored is not None and stored.settings == {"other": 1}


async def test_seed_all_orgs_seeds_existing_and_is_idempotent(
    isolated_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with isolated_maker() as session:
        before = len((await session.scalars(select(Organization.id))).all())
        made = [await _org(session), await _org(session)]
        await session.commit()
    assert await seed_all_orgs(isolated_maker, _managed()) == before + 2
    assert await seed_all_orgs(isolated_maker, _managed()) == 0
    async with isolated_maker() as session:
        for organization in made:
            assert len(await _runtimes(session, organization.id)) == 1


async def test_seed_all_orgs_skips_removed(
    isolated_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with isolated_maker() as session:
        removed = await _org(session, **{REMOVED_KEY: True})
        await session.commit()
    await seed_all_orgs(isolated_maker, _managed())
    async with isolated_maker() as session:
        assert await _runtimes(session, removed.id) == []


async def test_seed_sees_a_removal_after_the_row_was_read(
    isolated_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with isolated_maker() as session:
        organization = await _org(session)
        await session.commit()
    async with isolated_maker() as reader:
        stale = await reader.get_one(Organization, organization.id)
        async with isolated_maker() as deleter:
            removing = await deleter.get_one(Organization, organization.id)
            removing.settings = {REMOVED_KEY: True}
            await deleter.commit()
        assert await seed_managed_runtime(reader, stale, _managed(), actor="t") is None
        assert await _runtimes(reader, organization.id) == []
