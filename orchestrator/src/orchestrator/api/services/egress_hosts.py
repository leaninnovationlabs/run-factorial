"""The deployment's known egress hosts (`egress_host`): new projects' defaults and the Add menu."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.api.schemas.admin import EgressMenuOut
from orchestrator.db.models import EgressHost


async def known_egress_hosts(session: AsyncSession) -> list[EgressHost]:
    return list(
        await session.scalars(select(EgressHost).order_by(EgressHost.position, EgressHost.host))
    )


def default_hosts(rows: list[EgressHost]) -> list[str]:
    return [row.host for row in rows if row.is_default]


def egress_menu(rows: list[EgressHost]) -> list[EgressMenuOut]:
    groups: dict[str, list[str]] = {}
    for row in rows:
        if row.menu_group:
            groups.setdefault(row.menu_group, []).append(row.host)
    return [EgressMenuOut(label=label, hosts=hosts) for label, hosts in groups.items()]
