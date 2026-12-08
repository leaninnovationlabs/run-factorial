"""The Always rows of a project's egress table: what its sandbox runs reach beyond the list."""

from __future__ import annotations

from orchestrator.api.routes.admin import _without_configuration
from orchestrator.api.schemas.admin import AlwaysEgressOut, ProjectDetail
from orchestrator.api.services.projects import always_egress_rows
from orchestrator.db.models import Project, Runtime


def _project(settings: dict[str, object]) -> Project:
    return Project(name="p", github_repo="o/r", settings=settings)


def test_a_claude_sandbox_on_github_reaches_github_the_claude_api_and_permitted_mcp() -> None:
    project = _project(
        {
            "mcp_allowlist": [
                {"name": "docs", "transport": "http", "url": "https://docs.example.com/mcp"},
                {"name": "local", "transport": "stdio", "command": "npx", "args": ["x@1.0.0"]},
            ]
        }
    )
    runtime = Runtime(slug="c", type="claude_api", details={"isolation": "e2b"})

    rows = always_egress_rows(project, "github", [runtime, runtime])

    assert [(row.host, row.purpose, row.when_used) for row in rows] == [
        ("github.com", "GitHub", False),
        ("api.github.com", "GitHub", False),
        ("codeload.github.com", "GitHub", False),
        ("*.githubusercontent.com", "GitHub", False),
        ("api.anthropic.com", "Claude API", False),
        ("docs.example.com", "MCP server docs, when an agent uses it", True),
    ]


def test_a_codex_sandbox_names_its_api_apart_from_its_sign_in() -> None:
    runtime = Runtime(slug="x", type="codex_api", details={"isolation": "e2b"})

    rows = always_egress_rows(_project({}), "github", [runtime])

    assert [(row.host, row.purpose) for row in rows][-3:] == [
        ("api.openai.com", "OpenAI API"),
        ("chatgpt.com", "ChatGPT sign-in"),
        ("auth.openai.com", "ChatGPT sign-in"),
    ]


def test_a_host_runtime_gets_no_always_rows() -> None:
    runtime = Runtime(slug="c", type="claude_api", details={"isolation": "local_cli"})

    assert always_egress_rows(_project({}), "github", [runtime]) == []


def test_a_caller_without_projects_read_gets_no_always_rows() -> None:
    detail = ProjectDetail.model_construct(
        settings={},
        ticket_source=None,
        always_egress=[AlwaysEgressOut(host="github.com", purpose="GitHub")],
    )

    assert _without_configuration(detail).always_egress == []
