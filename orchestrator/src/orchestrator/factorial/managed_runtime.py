"""The "Factorial Managed" runtime every organization starts with, when this deployment lends both
its E2B team and its Claude key. An organization that deletes it keeps it deleted."""

from __future__ import annotations

import hashlib
import logging
from typing import Final

from sqlalchemy import exists, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.db.models import Organization, Runtime
from orchestrator.factorial.runtimes import parse_runtime_details
from orchestrator.settings import Settings

logger = logging.getLogger(__name__)

MANAGED_SLUG: Final = "factorial-managed"
MANAGED_NAME: Final = "Factorial Managed"
REMOVED_KEY: Final = "managed_runtime_removed"
_TYPE: Final = "claude_api"
# A name hashed as `worker/singleton.py` hashes its own, so it cannot meet the other keys.
SEED_LOCK_KEY: Final[int] = int.from_bytes(
    hashlib.sha256(b"factorial-managed-runtime-seed").digest()[:8], "big", signed=True
)


def managed_details() -> dict[str, object]:
    """What the create route stores for a Claude API runtime on both Factorial Managed Keys."""
    return parse_runtime_details(
        _TYPE, {"isolation": "e2b", "sandbox_key": "managed", "model_key": "managed"}
    ).model_dump(mode="json", exclude_defaults=True)


def is_managed(runtime: Runtime) -> bool:
    """The seeded runtime, not one a person made under its slug."""
    return (
        runtime.slug == MANAGED_SLUG
        and runtime.type == _TYPE
        and runtime.details == managed_details()
    )


def can_seed(settings: Settings) -> bool:
    return (
        settings.model.managed.anthropic_api_key is not None
        and f"{_TYPE}@e2b" in settings.managed_offers
    )


def _partly_configured(settings: Settings) -> bool:
    sandbox = settings.runtime.e2b.managed
    return bool(
        sandbox.api_key is not None
        or sandbox.templates
        or settings.model.managed.anthropic_api_key is not None
    )


async def seed_managed_runtime(
    session: AsyncSession,
    organization: Organization,
    settings: Settings,
    *,
    actor: str,
    force: bool = False,
) -> Runtime | None:
    """`force` is a person asking for it back: it clears the removed flag once the runtime is
    there, added now or already present; a seed that cannot run or fails leaves the flag set.
    The create route records no event for a runtime, so neither does this."""
    if not can_seed(settings):
        return None
    # The lock a delete takes to set the flag, so a delete since the caller read the row is seen.
    await session.refresh(organization, with_for_update=True)
    removed = bool((organization.settings or {}).get(REMOVED_KEY))
    if removed and not force:
        return None
    taken = await session.scalar(
        select(
            exists().where(
                Runtime.organization_id == organization.id, Runtime.slug == MANAGED_SLUG
            )
        )
    )
    if taken:
        if removed:
            _clear_removed(organization)
        return None
    row = Runtime(
        organization_id=organization.id,
        slug=MANAGED_SLUG,
        name=MANAGED_NAME,
        type=_TYPE,
        details=managed_details(),
        metadata_={},
    )
    async with session.begin_nested():
        session.add(row)
        await session.flush()
    if removed:
        _clear_removed(organization)
    logger.info("seeded runtime %r in %r for %s", MANAGED_SLUG, organization.slug, actor)
    return row


def _clear_removed(organization: Organization) -> None:
    organization.settings = {k: v for k, v in organization.settings.items() if k != REMOVED_KEY}


async def seed_all_orgs(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> int:
    """Run once at API start. A task that finds the advisory lock held skips; the unique
    (organization, slug) constraint is the backstop."""
    if not can_seed(settings):
        if _partly_configured(settings):
            logger.warning(
                "the Factorial Managed runtime is not seeded: it needs the managed E2B key, a "
                "claude template, an offered claude_api@e2b and the managed Anthropic key"
            )
        return 0
    seeded = 0
    async with session_factory() as session:
        locked = await session.scalar(
            text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": SEED_LOCK_KEY}
        )
        if not locked:
            logger.info("another API task is seeding the Factorial Managed runtime")
            return 0
        organizations = await session.scalars(select(Organization).order_by(Organization.id))
        for organization in organizations.all():
            try:
                if await seed_managed_runtime(
                    session, organization, settings, actor="startup"
                ):
                    seeded += 1
            except IntegrityError:
                logger.info("runtime %r already in %r", MANAGED_SLUG, organization.slug)
        await session.commit()
    logger.info("seeded the Factorial Managed runtime in %d organizations", seeded)
    return seeded
