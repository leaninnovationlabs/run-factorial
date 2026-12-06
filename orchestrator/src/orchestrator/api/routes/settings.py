"""An organization's assistant settings and credential (`/api/orgs/{org}/settings/assistant`).

Reading the settings needs `assistant:configure`, as changing them does; `/ready` says only
whether the assistant is on and has a credential, for the chat of anyone who may use it.

Writes are dashboard gestures: the session cookie rides along on a cross-site request, so an
`Origin` naming the dashboard is required, as for MCP tokens. A credential is write-only: no
route returns one, and a read lists only which backend and auth mode have one and who set each.
That holds for a refused one too: these routes' 422 says where and why, never the `input`
FastAPI's own repeats. A credential is stored only for the saved backend and auth mode, so the
page saves a switch before it takes the switch's key; it can remove any.

A save may switch only to a sign-in the deployment offers (`Settings.assistant_offers`). The
saved one stays usable when the list drops it: its settings still save, its credential is still
replaced, and the read lists it beside the offered ones.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from orchestrator.access import Permission
from orchestrator.api.access import needs, require_dashboard_origin
from orchestrator.api.auth import PrincipalDep
from orchestrator.api.deps import OrganizationDep, SessionDep, SettingsDep
from orchestrator.api.guards import NoEchoRoute
from orchestrator.api.schemas import (
    AssistantBackendOut,
    AssistantCredentialIn,
    AssistantCredentialOut,
    AssistantReadyOut,
    AssistantSettingsOut,
    AssistantStoredCredentialOut,
)
from orchestrator.api.services import assistant_settings as svc
from orchestrator.api.services.assistant_send import SendRefused, queue_user_message
from orchestrator.assistant.config import AssistantSettings
from orchestrator.assistant.vocabulary import (
    BACKENDS,
    assistant_offer,
    stores_credential,
    takes_images,
)
from orchestrator.db.models import ChatConversation
from orchestrator.plans import load_plans
from orchestrator.settings import Settings

__all__ = ["router"]


router = APIRouter(tags=["settings"], route_class=NoEchoRoute)

_NO_STORE: Final = {"Cache-Control": "no-store"}
_TEST_TITLE: Final = "Connection test"
_TEST_PROMPT: Final = "Reply with the single word OK."
_SETTINGS_CHANGED: Final = (
    "The assistant's settings changed after this page read them. Reload the page."
)


def _lent(settings: Settings) -> bool:
    return settings.model.managed.anthropic_api_key is not None


def _from_dashboard(request: Request, settings: SettingsDep) -> None:
    require_dashboard_origin(request, settings, "Change the assistant settings from the dashboard.")


_DashboardOnly = Depends(_from_dashboard)


@router.get("/settings/assistant/ready", response_model=AssistantReadyOut)
@needs(Permission.ASSISTANT_USE)
async def get_assistant_ready(
    session: SessionDep, response: Response, organization: OrganizationDep, settings: SettingsDep
) -> AssistantReadyOut:
    response.headers.update(_NO_STORE)
    current = await svc.load_assistant_settings(
        session, organization.id, offers=settings.assistant_offers, managed_key=_lent(settings)
    )
    credential = AssistantCredentialOut.model_validate(
        await svc.credential_state(session, organization.id, current)
    )
    refusal = await svc.assistant_not_ready(
        session,
        organization.id,
        current,
        multi_org=settings.multi_org.enabled,
        managed_key=_lent(settings),
    )
    return AssistantReadyOut(
        enabled=current.enabled,
        credential_set=credential.set,
        credential_updated_at=credential.updated_at,
        ready_to_send=refusal is None,
        refusal=refusal,
        accepts_images=takes_images(current.backend, current.auth_mode),
    )


@router.get("/settings/assistant", response_model=AssistantSettingsOut)
@needs(Permission.ASSISTANT_CONFIGURE)
async def get_assistant(
    session: SessionDep, response: Response, organization: OrganizationDep, settings: SettingsDep
) -> AssistantSettingsOut:
    response.headers.update(_NO_STORE)
    offers = settings.assistant_offers
    current = await svc.load_assistant_settings(
        session, organization.id, offers=offers, managed_key=_lent(settings)
    )
    stored = await svc.stored_credentials(session, organization.id)
    health = await svc.load_assistant_status(session)
    saved = assistant_offer(current.backend, current.auth_mode)
    backends = [
        AssistantBackendOut(
            kind=vocab.kind,
            label=vocab.label,
            auth_modes=modes,
            default_models=dict(vocab.default_models),
        )
        for vocab in BACKENDS.values()
        if (
            modes := [
                mode
                for mode in vocab.credentials
                if assistant_offer(vocab.kind, mode) in offers | {saved}
            ]
        )
    ]
    return AssistantSettingsOut(
        settings=current,
        credentials=[AssistantStoredCredentialOut.model_validate(each) for each in stored],
        backends=backends,
        offered=sorted(offers),
        ready_to_send=await svc.assistant_ready_to_send(
            session,
            organization.id,
            current,
            multi_org=settings.multi_org.enabled,
            managed_key=_lent(settings),
        ),
        status=None if health is None else svc.backend_status(health, current.backend),
    )


@router.put("/settings/assistant", dependencies=[_DashboardOnly])
@needs(Permission.ASSISTANT_CONFIGURE)
async def put_assistant(
    body: AssistantSettings,
    session: SessionDep,
    principal: PrincipalDep,
    response: Response,
    organization: OrganizationDep,
    settings: SettingsDep,
) -> AssistantSettings:
    response.headers.update(_NO_STORE)
    if svc.host_bedrock_refused(body, multi_org=settings.multi_org.enabled):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, svc.HOST_BEDROCK_REFUSED)
    offers = settings.assistant_offers
    saved = await svc.load_assistant_settings(
        session, organization.id, offers=offers, managed_key=_lent(settings)
    )
    if (reason := svc.offer_refused(saved, body, offers)) is not None:
        field = (
            "auth_mode"
            if any(offer.startswith(f"{body.backend}:") for offer in offers)
            else "backend"
        )
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            [{"loc": ["body", field], "msg": reason, "type": "value_error"}],
        )
    if (reason := svc.model_refused(body)) is not None:
        # FastAPI's own shape, so the page draws the reason under the Model field.
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            [{"loc": ["body", "model"], "msg": reason, "type": "value_error"}],
        )
    await svc.save_assistant_settings(session, organization.id, body, by=principal)
    await session.commit()
    return body


@router.put(
    "/settings/assistant/credential/{backend}/{auth_mode}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_DashboardOnly],
    responses={409: {"description": "settings_changed"}},
)
@needs(Permission.ASSISTANT_CONFIGURE)
async def put_credential(
    backend: str,
    auth_mode: str,
    body: AssistantCredentialIn,
    session: SessionDep,
    principal: PrincipalDep,
    organization: OrganizationDep,
    settings: SettingsDep,
) -> Response:
    if not stores_credential(backend, auth_mode):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "This backend and sign-in store no credential."
        )
    current = await svc.load_assistant_settings(
        session, organization.id, offers=settings.assistant_offers, managed_key=_lent(settings)
    )
    if (current.backend, current.auth_mode) != (backend, auth_mode):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"code": "settings_changed", "detail": _SETTINGS_CHANGED},
            headers=_NO_STORE,
        )
    await svc.set_assistant_credential(
        session, organization.id, backend, auth_mode, body.value, by=principal
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_NO_STORE)


@router.delete(
    "/settings/assistant/credential/{backend}/{auth_mode}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_DashboardOnly],
)
@needs(Permission.ASSISTANT_CONFIGURE)
async def delete_credential(
    backend: str, auth_mode: str, session: SessionDep, organization: OrganizationDep
) -> Response:
    await svc.clear_assistant_credential(session, organization.id, backend, auth_mode)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=_NO_STORE)


@router.post(
    "/settings/assistant/test",
    dependencies=[_DashboardOnly],
    responses={409: {}, 429: {}, 503: {}},
)
@needs(Permission.ASSISTANT_CONFIGURE)
async def test_assistant(
    session: SessionDep,
    principal: PrincipalDep,
    organization: OrganizationDep,
    settings: SettingsDep,
) -> JSONResponse:
    """One real turn through the same gate a send meets, in a conversation the Drawer's list
    never shows. A refusal rolls the conversation back with it."""
    assistant = await svc.load_assistant_settings(
        session, organization.id, offers=settings.assistant_offers, managed_key=_lent(settings)
    )
    conversation = ChatConversation(
        organization_id=organization.id,
        owner=principal,
        title=_TEST_TITLE,
        backend_kind=assistant.backend,
        archived_at=datetime.now(UTC),
    )
    session.add(conversation)
    await session.flush()
    try:
        await queue_user_message(
            session,
            conversation.id,
            principal,
            text=_TEST_PROMPT,
            page=None,
            multi_org=settings.multi_org.enabled,
            managed=settings.model.managed,
            plans=load_plans(settings),
        )
    except SendRefused as refusal:
        await session.rollback()
        return JSONResponse(
            status_code=refusal.status,
            content={"code": refusal.code, "detail": refusal.detail},
            headers=_NO_STORE,
        )
    await session.commit()
    return JSONResponse({"conversation_id": conversation.id}, headers=_NO_STORE)
