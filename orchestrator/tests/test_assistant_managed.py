"""The assistant on the deployment's Claude key: `claude_sdk` with auth mode `managed`. No
credential is stored for it; the API's credential route answers the lent key per turn."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from orchestrator.api.services import assistant_settings as svc
from orchestrator.api.services.assistant_send import SendRefused, queue_user_message
from orchestrator.assistant.config import AssistantSettings
from orchestrator.assistant.github_token import OrganizationTokens
from orchestrator.assistant.proposals import _settle, record_proposal
from orchestrator.assistant.runner import RunnerDeps, run_turn
from orchestrator.assistant.turns import enqueue_turn
from orchestrator.db.models import (
    ChatConversation,
    ChatItemKind,
    ChatProposalStatus,
    ChatTurn,
    ChatTurnStatus,
    ChatTurnTrigger,
    OrganizationSetting,
)
from orchestrator.mcp_server.chat.scope import ChatScope
from orchestrator.plans import Credit, Unmetered
from orchestrator.settings import ManagedModel, Settings
from runtime.assistant.contract import TurnDone, TurnStop
from tests.api_harness import (
    TOKEN,
    build_app,
    client_for,
    make_settings,
    mcp_deps_for,
    mcp_settings,
)
from tests.assistant_fakes import (
    FakeBackend,
    FakeTokenFetch,
    StoredCredential,
    enable_assistant,
    seed_conversation,
    sessions_of,
)
from tests.members import new_organization
from tests.test_assistant_runner import OWNER, _claim, kinds, sent

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.usefixtures("master_key"),
]

LENT = ManagedModel(anthropic_api_key=SecretStr("sk-ant-lent"))
MANAGED = AssistantSettings(enabled=True, backend="claude_sdk", auth_mode="managed")


def _lending(settings: Settings) -> Settings:
    settings.model.managed = LENT
    return settings


async def test_credential_route_answers_managed_key(async_session: AsyncSession) -> None:
    organization = await new_organization(async_session)
    await svc.save_assistant_settings(async_session, organization.id, MANAGED, by="test")
    body = {"backend": "claude_sdk", "auth_mode": "managed"}
    path = f"/api/orgs/{organization.slug}/assistant/credential"
    bearer = {"Authorization": f"Bearer {TOKEN}"}

    async with client_for(build_app(_lending(make_settings()), async_session)) as client:
        lent = await client.post(path, json=body, headers=bearer)
    async with client_for(build_app(make_settings(), async_session)) as client:
        gone = await client.post(path, json=body, headers=bearer)

    assert lent.status_code == 200, lent.text
    assert lent.json() == {"credential": "sk-ant-lent"}
    assert lent.headers["cache-control"] == "no-store"
    assert gone.status_code == 409
    assert gone.json()["code"] == "not_configured"


async def test_managed_mode_without_key_not_ready(async_session: AsyncSession) -> None:
    organization = await new_organization(async_session)

    gone = await svc.assistant_not_ready(
        async_session, organization.id, MANAGED, multi_org=True, managed_key=False
    )
    lent = await svc.assistant_not_ready(
        async_session, organization.id, MANAGED, multi_org=True, managed_key=True
    )

    assert gone == svc.MANAGED_KEY_GONE
    assert lent is None


class _Spent(Unmetered):
    async def credit_exhausted(self, *_: Any, **__: Any) -> Credit | None:
        resets_at = datetime(2027, 1, 1, tzinfo=UTC)
        return Credit(limit_usd=20, used_usd=Decimal(20), resets_at=resets_at)


async def test_managed_turn_refused_when_exhausted(async_session: AsyncSession) -> None:
    organization = await new_organization(async_session)
    await svc.save_assistant_settings(async_session, organization.id, MANAGED, by="test")
    conversation = await seed_conversation(async_session, organization_id=organization.id)

    with pytest.raises(SendRefused) as refused:
        await queue_user_message(
            async_session,
            conversation.id,
            text="hi",
            page=None,
            multi_org=True,
            managed=LENT,
            plans=_Spent(),
        )

    assert refused.value.code == "managed_credit_exhausted"
    assert "$20.00" in refused.value.detail


class _NoAccess(Unmetered):
    async def without_access(self, *_: Any, **__: Any) -> bool:
        return True


async def test_managed_send_refused_without_access(async_session: AsyncSession) -> None:
    organization = await new_organization(async_session)
    await svc.save_assistant_settings(async_session, organization.id, MANAGED, by="test")
    conversation = await seed_conversation(async_session, organization_id=organization.id)

    with pytest.raises(SendRefused) as refused:
        await queue_user_message(
            async_session,
            conversation.id,
            text="hi",
            page=None,
            multi_org=True,
            managed=LENT,
            plans=_NoAccess(),
        )

    assert refused.value.code == "no_access"
    assert "no active trial or subscription" in refused.value.detail


def _runner_deps(
    maker: async_sessionmaker[AsyncSession],
    backend: FakeBackend,
    credential: Any,
    *,
    lend: bool = True,
) -> RunnerDeps:
    settings = _lending(mcp_settings()) if lend else mcp_settings()
    return RunnerDeps(
        sessions=sessions_of(maker),
        settings=lambda: settings,
        backend_for=lambda _kind: backend,
        clock=lambda: datetime.now(UTC),
        tools=lambda _cache: mcp_deps_for(settings, maker),
        github_tokens=OrganizationTokens(lambda _org: FakeTokenFetch()),
        credential=credential,
    )


async def _lent(_org: str, assistant: AssistantSettings) -> SecretStr | None:
    assert assistant.auth_mode == "managed"
    return LENT.anthropic_api_key


@pytest.mark.usefixtures("clean_chat")
async def test_managed_turn_stamps_model_key(maker: async_sessionmaker[AsyncSession]) -> None:
    backend = FakeBackend([TurnDone(stop=TurnStop.END)])
    await enable_assistant(maker)
    own = await sent(maker)
    await run_turn(own.id, _runner_deps(maker, backend, StoredCredential(maker)), owner=OWNER)
    async with maker() as session:
        conversation = await session.get_one(ChatConversation, own.conversation_id)
        await svc.save_assistant_settings(
            session, conversation.organization_id, MANAGED, by="test"
        )
        await session.commit()
    managed = await sent(maker, conversation_id=own.conversation_id)
    await run_turn(managed.id, _runner_deps(maker, backend, _lent), owner=OWNER)

    async with maker() as session:
        stamped = [
            (await session.get_one(ChatTurn, turn.id)).model_key for turn in (own, managed)
        ]
    assert stamped == ["own", "managed"]
    assert backend.specs[-1].auth_mode == "api_key"
    assert backend.specs[-1].credential.get_secret_value() == "sk-ant-lent"


async def _settled(maker: async_sessionmaker[AsyncSession], plans: Unmetered) -> int:
    """An approved proposal settled in a new organization that saved no settings."""
    async with maker() as session:
        organization = await new_organization(session)
        conversation = await seed_conversation(session, organization_id=organization.id)
        first = await enqueue_turn(session, conversation.id, trigger=ChatTurnTrigger.USER)
        assert first is not None
        first.status = ChatTurnStatus.DONE
        scope = ChatScope(
            turn_id=first.id,
            conversation_id=conversation.id,
            owner=conversation.owner,
            organization_id=organization.id,
        )
        proposal = await record_proposal(
            session,
            scope=scope,
            tool="factorial_ticket_retry",
            args={},
            preview={},
            ttl=timedelta(minutes=5),
            now=datetime.now(UTC),
        )
        await session.commit()
        proposal_id, item_id = proposal.id, proposal.item_id
    async with maker() as session:
        await _settle(
            session,
            proposal_id,
            conversation.id,
            status=ChatProposalStatus.SUCCEEDED,
            result={},
            line="Approved.",
            now=datetime.now(UTC),
            item_id=item_id,
            managed=LENT,
            plans=plans,
        )
    return conversation.id


@pytest.mark.usefixtures("clean_chat")
async def test_proposal_continuation_runs_on_the_managed_default(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    await _settled(maker, Unmetered())
    backend = FakeBackend([TurnDone(stop=TurnStop.END)])
    continuation = await _claim(maker)
    await run_turn(continuation.id, _runner_deps(maker, backend, _lent), owner=OWNER)

    async with maker() as session:
        ran = await session.get_one(ChatTurn, continuation.id)
    assert ran.trigger == ChatTurnTrigger.APPROVAL
    assert ran.model_key == "managed"
    assert backend.specs[-1].credential.get_secret_value() == "sk-ant-lent"


@pytest.mark.usefixtures("clean_chat")
async def test_no_continuation_without_access(maker: async_sessionmaker[AsyncSession]) -> None:
    conversation_id = await _settled(maker, _NoAccess())

    async with maker() as session:
        turns = (
            await session.scalars(
                select(ChatTurn).where(
                    ChatTurn.conversation_id == conversation_id,
                    ChatTurn.trigger == ChatTurnTrigger.APPROVAL,
                )
            )
        ).all()
        notices = await kinds(maker, conversation_id, ChatItemKind.NOTICE)
    assert turns == []
    assert "no active trial or subscription" in notices[-1].payload["text"]


@pytest.mark.usefixtures("clean_chat")
async def test_no_continuation_once_the_month_s_credit_is_used(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """An approval must not spend past the credit a typed message is refused at."""
    conversation_id = await _settled(maker, _Spent())

    async with maker() as session:
        turns = (
            await session.scalars(
                select(ChatTurn).where(
                    ChatTurn.conversation_id == conversation_id,
                    ChatTurn.trigger == ChatTurnTrigger.APPROVAL,
                )
            )
        ).all()
        notices = await kinds(maker, conversation_id, ChatItemKind.NOTICE)
    assert turns == []
    assert "model credit" in notices[-1].payload["text"]


@pytest.mark.usefixtures("clean_chat")
async def test_default_turn_runs_managed_without_the_key_in_this_process(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    # In the image the assistant process's settings never hold the lent key; the API's does.
    async with maker() as session:
        organization = await new_organization(session)
        conversation = await seed_conversation(session, organization_id=organization.id)
        await session.commit()
    turn = await sent(maker, conversation_id=conversation.id)
    backend = FakeBackend([TurnDone(stop=TurnStop.END)])

    await run_turn(turn.id, _runner_deps(maker, backend, _lent, lend=False), owner=OWNER)

    async with maker() as session:
        ran = await session.get_one(ChatTurn, turn.id)
    assert ran.status == ChatTurnStatus.DONE
    assert ran.model_key == "managed"
    assert backend.specs[-1].credential.get_secret_value() == "sk-ant-lent"


async def test_credential_route_refuses_managed_without_key(async_session: AsyncSession) -> None:
    organization = await new_organization(async_session)
    path = f"/api/orgs/{organization.slug}/assistant/credential"
    async with client_for(build_app(make_settings(), async_session)) as client:
        refused = await client.post(
            path,
            json={"backend": "claude_sdk", "auth_mode": "managed"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    assert refused.status_code == 409
    assert refused.json()["code"] == "not_configured"


async def test_default_is_managed_without_stored_credential(async_session: AsyncSession) -> None:
    organization = await new_organization(async_session)

    lent = await svc.load_assistant_settings(async_session, organization.id, managed_key=True)
    plain = await svc.load_assistant_settings(async_session, organization.id, managed_key=False)

    assert (lent.backend, lent.auth_mode, lent.enabled) == ("claude_sdk", "managed", True)
    assert (plain.backend, plain.auth_mode, plain.enabled) == ("claude_sdk", "api_key", False)


async def test_stored_credential_keeps_backend(async_session: AsyncSession) -> None:
    organization = await new_organization(async_session)
    codex = AssistantSettings(backend="codex_cli", auth_mode="api_key", model="gpt-5.3-codex")
    await svc.save_assistant_settings(async_session, organization.id, codex, by="test")
    await svc.set_assistant_credential(
        async_session, organization.id, "codex_cli", "api_key", "sk-openai", by="test"
    )

    loaded = await svc.load_assistant_settings(async_session, organization.id, managed_key=True)

    assert (loaded.backend, loaded.auth_mode) == ("codex_cli", "api_key")


async def test_a_document_saved_with_the_removed_person_budget_still_loads(
    async_session: AsyncSession,
) -> None:
    """Every organization that saved before the per-person budget went stored it; refusing the
    key would turn their assistant off."""
    organization = await new_organization(async_session)
    async_session.add(
        OrganizationSetting(
            organization_id=organization.id,
            key=svc.SETTING_KEY,
            value={"enabled": True, "daily_budget_usd": "20.00"},
            updated_by="test",
        )
    )
    await async_session.flush()

    loaded = await svc.load_assistant_settings(async_session, organization.id, managed_key=True)

    assert loaded == AssistantSettings(enabled=True)
