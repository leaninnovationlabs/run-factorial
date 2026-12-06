"""The Jira Data Center fake refuses what Jira would, so a test that passes against it sent a
request Jira accepts. A smoke test only: the adapter's own tests exercise the rest."""

from __future__ import annotations

import httpx
import pytest

from tests.jira_fake import JIRA_BASE, JIRA_TOKEN, JiraSite, wiki_text

pytestmark = pytest.mark.asyncio(loop_scope="session")

_AUTH = {"Authorization": f"Bearer {JIRA_TOKEN}"}


async def test_jira_fake_refuses_what_jira_would() -> None:
    site = JiraSite(projects={"ABC", "XYZ"})
    site.add("ABC-12", title="Add login", body=wiki_text("Please."))
    site.move("ABC-12", "XYZ-3")
    async with httpx.AsyncClient(base_url=JIRA_BASE, transport=site.transport()) as http:
        odd = await http.post(
            "/rest/api/2/search",
            headers=_AUTH,
            json={"jql": "assignee = currentUser()", "fields": ["summary"]},
        )
        v3 = await http.get("/rest/api/3/myself", headers=_AUTH)
        moved = await http.get(
            "/rest/api/2/issue/ABC-12", headers=_AUTH, params={"fields": "summary"}
        )

    assert odd.status_code == 400
    assert v3.status_code == 400
    assert v3.json()["errorMessages"] == ["fake: unsupported"]
    assert moved.status_code == 200
    assert (moved.json()["key"], moved.json()["fields"]["summary"]) == ("XYZ-3", "Add login")


async def test_a_wrong_token_is_a_401_with_an_html_body() -> None:
    site = JiraSite(base="https://acme.example/jira")
    async with httpx.AsyncClient(
        base_url="https://acme.example/jira", transport=site.transport()
    ) as http:
        basic = await http.get("/rest/api/2/myself", auth=("factorial-bot", JIRA_TOKEN))
        wrong = await http.get("/rest/api/2/myself", headers={"Authorization": "Bearer guess"})
        right = await http.get("/rest/api/2/myself", headers=_AUTH)

    assert basic.status_code == 401
    assert wrong.status_code == 401
    assert wrong.text.startswith("<html>")
    assert JIRA_TOKEN in wrong.text
    assert right.status_code == 200
    assert right.json()["name"] == "factorial-bot"
    assert site.calls[-1] == ("GET", "/rest/api/2/myself")
