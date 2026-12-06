"""A tracker's non-secret connection settings: saved beside its credentials, checked against the
tracker before anything is stored, and listed with the installed trackers for the dashboard.

The reference tracker stands in for any tracker that is not a code host, so nothing here names
Jira.
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.adapters.connection import TrackerSettings
from orchestrator.db.models import Project, TicketSource
from orchestrator.secrets import store
from tests.api_harness import seed_project
from tests.reference_tracker import (
    REFERENCE_SETTINGS,
    REFERENCE_TOKEN,
    REFERENCE_WEBHOOK_SECRET,
    ReferenceTracker,
    reference_entry,
)
from tests.tracker_entries import registered

pytestmark = [
    pytest.mark.usefixtures("master_key"),
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.postgres,
]

SITE = "https://tracker.example"
GOOD = {REFERENCE_TOKEN: "good", REFERENCE_WEBHOOK_SECRET: "hook-secret"}


async def _on_reference(session: AsyncSession) -> Project:
    project = await seed_project(session)
    session.add(TicketSource(project_id=project.id, kind="reference", external_ref="REF"))
    await session.flush()
    return project


def _url(project: Project) -> str:
    return f"/api/projects/{project.id}/tracker-connection"


async def test_a_connection_stores_settings_and_what_connect_found(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await _on_reference(async_session)

    with registered(reference_entry(ReferenceTracker(), settings=REFERENCE_SETTINGS)):
        saved = await client.put(
            _url(project), headers=auth, json={"settings": {"site_url": SITE}, "values": GOOD}
        )
        read = await client.get(_url(project), headers=auth)

    assert saved.status_code == 200, saved.text
    await async_session.refresh(project)
    assert project.settings["reference"] == {"site_url": SITE, "account_id": "ref-bot"}
    for name, value in GOOD.items():
        stored = await store.get(async_session, project.id, name)
        assert stored is not None and stored.get_secret_value() == value
    assert saved.json()["settings"] == project.settings["reference"]
    assert read.json() == saved.json()
    assert saved.json()["webhook_url"].endswith(
        f"/webhooks/trackers/reference/projects/{project.id}"
    )


async def test_a_refused_connection_stores_nothing(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await _on_reference(async_session)
    before = dict(project.settings)

    with registered(reference_entry(ReferenceTracker(), settings=REFERENCE_SETTINGS)):
        refused = await client.put(
            _url(project),
            headers=auth,
            json={"settings": {"site_url": SITE}, "values": {**GOOD, REFERENCE_TOKEN: "bad"}},
        )

    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "the token was refused"
    assert await store.list_names(async_session, project.id) == []
    await async_session.refresh(project)
    assert project.settings == before


async def test_a_bad_shape_is_refused_before_connect(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await _on_reference(async_session)
    asked: list[Mapping[str, object]] = []

    async def connect(
        bag: Mapping[str, object], credentials: Mapping[str, SecretStr]
    ) -> dict[str, object]:
        asked.append(bag)
        return dict(bag)

    spied = TrackerSettings(
        key=REFERENCE_SETTINGS.key,
        fields=REFERENCE_SETTINGS.fields,
        check=REFERENCE_SETTINGS.check,
        connect=connect,
    )
    with registered(reference_entry(ReferenceTracker(), settings=spied)):
        refused = await client.put(
            _url(project), headers=auth, json={"settings": {"site_url": "ftp://x"}, "values": GOOD}
        )

    assert refused.status_code == 422, refused.text
    assert asked == []
    assert await store.list_names(async_session, project.id) == []


async def test_a_settings_patch_cannot_write_a_refused_bag(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    """A whole-settings write reaches the same bag, so it is held to the same check: otherwise a
    PATCH could point the tracker's client at an address inside the deployment."""
    project = await _on_reference(async_session)

    with registered(reference_entry(ReferenceTracker(), settings=REFERENCE_SETTINGS)):
        refused = await client.patch(
            f"/api/projects/{project.id}",
            headers=auth,
            json={"settings": {**project.settings, "reference": {"site_url": "http://127.0.0.1"}}},
        )

    assert refused.status_code == 422, refused.text
    await async_session.refresh(project)
    assert "reference" not in project.settings


async def test_trackers_lists_installed_trackers_for_the_dashboard(
    client: AsyncClient, auth: dict[str, str]
) -> None:
    one_assignee = ReferenceTracker(max_assignees=1)
    with registered(reference_entry(one_assignee, settings=REFERENCE_SETTINGS)):
        listed = await client.get("/api/trackers", headers=auth)

    assert listed.status_code == 200, listed.text
    by_kind = {tracker["kind"]: tracker for tracker in listed.json()}
    assert {"github", "gitlab", "reference"} <= set(by_kind)
    assert [tracker["kind"] for tracker in listed.json()] == sorted(by_kind)
    reference = by_kind["reference"]
    assert reference["fields"][0]["name"] == "site_url"
    assert reference["credentials"] == [REFERENCE_TOKEN, REFERENCE_WEBHOOK_SECRET]
    assert (reference["webhook"], reference["code_host"]) == (True, False)
    assert reference["webhook_credential"] == REFERENCE_WEBHOOK_SECRET
    assert reference["settings_key"] == "reference"
    assert reference["max_assignees"] == 1
    assert reference["labels_defined_on_use"] is False
    github = by_kind["github"]
    assert (github["code_host"], github["settings_key"], github["max_assignees"]) == (
        True,
        None,
        None,
    )
    assert github["webhook_credential"] is None
    assert github["ref_label"] == "Issues repository"


async def test_a_connection_answer_never_carries_a_value(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await _on_reference(async_session)

    with registered(reference_entry(ReferenceTracker(), settings=REFERENCE_SETTINGS)):
        saved = await client.put(
            _url(project), headers=auth, json={"settings": {"site_url": SITE}, "values": GOOD}
        )
        read = await client.get(_url(project), headers=auth)
        listed = await client.get("/api/trackers", headers=auth)

    for answer in (saved, read, listed):
        assert not any(value in answer.text for value in GOOD.values()), answer.url


async def _mapped(session: AsyncSession) -> Project:
    project = await _on_reference(session)
    project.settings = {
        **project.settings,
        "forge": "github",
        "tracker_users": {"Ann": "acc-1", "bob": "acc-gone"},
    }
    await session.flush()
    return project


async def test_tracker_users_lists_names(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    """A tracker user is an id nobody reads, so each comes back with the tracker's name for it;
    an id the tracker does not know has none."""
    project = await _mapped(async_session)

    with registered(reference_entry(ReferenceTracker())):
        listed = await client.get(f"/api/projects/{project.id}/tracker-users", headers=auth)

    assert listed.status_code == 200, listed.text
    assert listed.json() == {
        "entries": [
            {"login": "Ann", "user": "acc-1", "name": "Alice Example"},
            {"login": "bob", "user": "acc-gone", "name": None},
        ]
    }


async def test_tracker_users_search_finds_people(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await _mapped(async_session)
    url = f"/api/projects/{project.id}/tracker-users/search"

    with registered(reference_entry(ReferenceTracker())):
        found = await client.get(url, headers=auth, params={"q": "bob"})
        empty = await client.get(url, headers=auth, params={"q": ""})
        long = await client.get(url, headers=auth, params={"q": "x" * 101})

    assert found.status_code == 200, found.text
    assert found.json() == [{"id": "acc-2", "name": "Bob Example"}]
    assert (empty.status_code, long.status_code) == (422, 422)


async def test_a_code_host_tracker_has_no_people_to_look_up(
    client: AsyncClient, auth: dict[str, str], async_session: AsyncSession
) -> None:
    project = await seed_project(async_session)

    listed = await client.get(f"/api/projects/{project.id}/tracker-users", headers=auth)
    found = await client.get(
        f"/api/projects/{project.id}/tracker-users/search", headers=auth, params={"q": "ann"}
    )

    assert (listed.status_code, found.status_code) == (409, 409)
