"""`factorial-ticket`: one command an agent reads its ticket and comments on it with, on the path
the run's environment names, written into every run and run there by whatever `python3` it has."""

from __future__ import annotations

import ast
import io
import json
import ssl
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from http.client import HTTPMessage
from pathlib import Path
from types import SimpleNamespace

import certifi
import pytest

from runtime import ticket_command
from runtime.ticket_command import (
    ENV_TICKET_KEY,
    ENV_TICKET_PATH,
    ENV_TICKET_REPO,
    MAX_COMMENT_BYTES,
    MAX_PAGES,
    PATH_NONE,
    ca_files,
    main,
    tls_context,
)

#: A ticket outside the repository the run's token covers: no path reaches it.
OFF_HOST = {ENV_TICKET_PATH: PATH_NONE, ENV_TICKET_KEY: "REF-12"}
GITHUB = {
    ENV_TICKET_PATH: "forge",
    ENV_TICKET_KEY: "12",
    ENV_TICKET_REPO: "acme/app",
    "GH_TOKEN": "ghs_test",
}
GITLAB = {
    ENV_TICKET_PATH: "forge",
    ENV_TICKET_KEY: "12",
    ENV_TICKET_REPO: "group/app",
    "GIT_FORGE": "gitlab",
    "GITLAB_HOST": "gitlab.example",
    "GITLAB_TOKEN": "glpat-test",
}
ISSUES = "https://api.github.com/repos/acme/app/issues"
PROJECT = "https://gitlab.example/api/v4/projects/group%2Fapp/issues"

Answer = tuple[int, Mapping[str, str], bytes]
Call = tuple[str, str, Mapping[str, str], bytes | None]

ISSUE = {"title": "t", "body": "b", "state": "open"}
#: What GitHub answers a view of issue 12 with no comments.
VIEW: dict[tuple[str, str], Answer | list[Answer]] = {
    ("GET", f"{ISSUES}/12"): (200, {}, json.dumps(ISSUE).encode()),
    ("GET", f"{ISSUES}/12/comments?per_page=100"): (200, {}, b"[]"),
}
COMMENTED: dict[tuple[str, str], Answer | list[Answer]] = {
    ("POST", f"{ISSUES}/12/comments"): (201, {}, b"{}")
}


class Recorder:
    """A `Send` that answers from a table and records each call. A list answers in turn."""

    def __init__(self, answers: Mapping[tuple[str, str], Answer | list[Answer]]) -> None:
        self.answers = {key: list(v) if isinstance(v, list) else v for key, v in answers.items()}
        self.calls: list[Call] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> Answer:
        self.calls.append((method, url, headers, body))
        answer = self.answers.get((method, url))
        assert answer is not None, f"no answer for {method} {url}"
        return answer.pop(0) if isinstance(answer, list) else answer


class Raising:
    """A `Send` whose every call fails in transport."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls: list[str] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> Answer:
        self.calls.append(url)
        raise self.error


def run(
    argv: Sequence[str],
    env: Mapping[str, str],
    send: Recorder | Raising,
    stdin: bytes = b"",
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, env=env, stdin=io.BytesIO(stdin), stdout=out, stderr=err, send=send)
    return code, out.getvalue(), err.getvalue()


def _note(tmp_path: Path, text: str | bytes) -> str:
    note = tmp_path / "note.md"
    if isinstance(text, bytes):
        note.write_bytes(text)
    else:
        note.write_text(text)
    return str(note)


def _without(env: Mapping[str, str], *keys: str) -> dict[str, str]:
    return {key: value for key, value in env.items() if key not in keys}


# --- the file itself ----------------------------------------------------------------------------


SOURCE = Path(ticket_command.__file__)


def test_the_command_parses_as_python_3_9_and_imports_only_the_stdlib() -> None:
    tree = ast.parse(SOURCE.read_text(), feature_version=(3, 9))
    imported = {
        a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    }
    imported |= {
        n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module
    }
    assert imported - set(sys.stdlib_module_names) - {"__future__"} <= {"certifi"}


def _run_time_nodes(tree: ast.Module) -> list[ast.AST]:
    """Every node Python 3.9 evaluates when it runs the file. Under `from __future__ import
    annotations` an annotation is a string, and a TYPE_CHECKING block never runs."""
    skipped: set[int] = set()
    for node in ast.walk(tree):
        unevaluated: list[ast.AST] = []
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name):
            if node.test.id == "TYPE_CHECKING":
                unevaluated += node.body
        elif isinstance(node, ast.arg) and node.annotation is not None:
            unevaluated.append(node.annotation)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.returns:
            unevaluated.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            unevaluated.append(node.annotation)
        skipped.update(id(inner) for part in unevaluated for inner in ast.walk(part))
    return [node for node in ast.walk(tree) if id(node) not in skipped]


def test_the_command_evaluates_no_union_operator_when_it_runs() -> None:
    """`X | None` raises TypeError on 3.9 when it is evaluated, and parsing cannot see that. The
    rule is blunter than the hazard: no `|` at all outside annotations and TYPE_CHECKING."""
    tree = ast.parse(SOURCE.read_text())
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )
    unions = [
        node.lineno
        for node in _run_time_nodes(tree)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr)
    ]
    assert unions == []


# --- the gateway path ---------------------------------------------------------------------------


def test_view_on_the_none_path_refuses_and_promises_only_what_the_step_declared() -> None:
    """Inputs carry the ticket's body or comments only when the step declares them, so an agent
    told they are always there reads a missing comment as no comment."""
    send = Recorder({})
    code, out, err = run(["view"], OFF_HOST, send)
    assert (code, out) == (1, "") and send.calls == []
    assert "outside the repository" in err
    assert "what its step declares" in err and "body and comments" not in err


def test_view_of_another_key_on_the_none_path_refuses() -> None:
    send = Recorder({})
    code, _, err = run(["view", "REF-7"], OFF_HOST, send)
    assert code == 1 and send.calls == [] and "outside the repository" in err


def test_comment_on_the_none_path_refuses_without_a_call() -> None:
    send = Recorder({})
    code, _, err = run(["comment", "--body-file", "-"], OFF_HOST, send, stdin=b"hi")
    assert code == 1 and send.calls == [] and "outside the repository" in err


def test_a_dash_reads_the_comment_from_stdin() -> None:
    send = Recorder(COMMENTED)
    code, _, _ = run(["comment", "--body-file", "-"], GITHUB, send, stdin=b"from stdin")
    assert code == 0
    body = send.calls[0][3]
    assert body is not None and json.loads(body) == {"body": "from stdin"}


@pytest.mark.parametrize("text", ["", "  \n\t"])
def test_an_empty_comment_is_refused_before_any_call(tmp_path: Path, text: str) -> None:
    send = Recorder({})
    code, _, err = run(["comment", "--body-file", _note(tmp_path, text)], GITHUB, send)
    assert code == 1 and "empty" in err and send.calls == []


def test_a_comment_over_the_limit_is_refused_before_any_call(tmp_path: Path) -> None:
    send = Recorder({})
    over = _note(tmp_path, "x" * (MAX_COMMENT_BYTES + 1))
    code, _, err = run(["comment", "--body-file", over], GITHUB, send)
    assert code == 1 and send.calls == [] and str(MAX_COMMENT_BYTES) in err

    send = Recorder(COMMENTED)
    at = _note(tmp_path, "x" * MAX_COMMENT_BYTES)
    code, _, _ = run(["comment", "--body-file", at], GITHUB, send)
    assert code == 0 and len(send.calls) == 1


def test_the_limit_counts_bytes_not_characters(tmp_path: Path) -> None:
    send = Recorder({})
    text = "\N{LATIN SMALL LETTER E WITH ACUTE}" * (MAX_COMMENT_BYTES // 2 + 1)
    code, _, err = run(["comment", "--body-file", _note(tmp_path, text)], GITHUB, send)
    assert code == 1 and send.calls == [] and str(MAX_COMMENT_BYTES) in err


def test_a_non_ascii_comment_is_sent_as_utf_8_not_escaped(tmp_path: Path) -> None:
    text = "\N{CJK UNIFIED IDEOGRAPH-6F22}" * 15_000
    send = Recorder(COMMENTED)
    code, _, _ = run(["comment", "--body-file", _note(tmp_path, text)], GITHUB, send)
    assert code == 0
    body = send.calls[0][3]
    assert body is not None and b"\\u" not in body
    assert json.loads(body) == {"body": text}


def test_a_comment_that_is_not_utf_8_is_refused_before_any_call(tmp_path: Path) -> None:
    send = Recorder({})
    code, _, err = run(["comment", "--body-file", _note(tmp_path, b"\xff\xfe ok")], GITHUB, send)
    assert code == 1 and "UTF-8" in err and send.calls == []


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["delete"],
        ["comment"],
        ["comment", "--body-file", "/nonexistent/x.md"],
        ["view", "a", "b"],
        ["view", "  "],
    ],
)
def test_a_usage_error_exits_2_and_calls_nothing(argv: list[str]) -> None:
    send = Recorder({})
    code, _, err = run(argv, GITHUB, send)
    assert code == 2 and send.calls == []
    assert err.startswith(("usage: factorial-ticket", "factorial-ticket: "))


@pytest.mark.parametrize("argv", [["REF-7"], ["view", "REF-7", "REF-9"]])
def test_a_usage_error_does_not_echo_what_it_could_not_take(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """argparse quotes an argument it could not take, and prints to the process's own stderr."""
    code, _, err = run(argv, GITHUB, Recorder({}))
    assert code == 2 and "usage: factorial-ticket" in err
    assert "REF-" not in err + capsys.readouterr().err


def test_a_run_with_no_stdin_still_views(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only `--body-file -` reads stdin; a process started without one has `sys.stdin` None."""
    monkeypatch.setattr(sys, "stdin", None)
    send = Recorder(VIEW)
    out = io.StringIO()
    assert main(["view"], env=GITHUB, stdout=out, stderr=io.StringIO(), send=send) == 0
    assert json.loads(out.getvalue())["title"] == "t"


def test_help_exits_0_on_the_runs_stdout() -> None:
    code, out, _ = run(["--help"], GITHUB, Recorder({}))
    assert code == 0 and "view" in out and "comment" in out


def test_a_run_without_a_ticket_path_is_refused_and_told_why() -> None:
    send = Recorder({})
    code, _, err = run(["view"], _without(GITHUB, ENV_TICKET_PATH), send)
    assert code == 1 and "FACTORIAL_TICKET_PATH is not set" in err and send.calls == []


@pytest.mark.parametrize("path", ["ftp", "gateway"])
def test_a_run_on_an_unknown_ticket_path_is_refused_and_told_the_known_ones(path: str) -> None:
    """`gateway` is the path of a run spawned before the run gateway was removed."""
    send = Recorder({})
    code, _, err = run(["view"], {**GITHUB, ENV_TICKET_PATH: path}, send)
    assert code == 1 and send.calls == []
    assert "FACTORIAL_TICKET_PATH" in err and "forge or none" in err


# --- the forge path: GitHub ---------------------------------------------------------------------


def test_github_view_reads_the_issue_and_its_comments_into_the_one_shape() -> None:
    issue = {
        "number": 12,
        "title": "Add login",
        "body": "As a user",
        "state": "open",
        "labels": [{"name": "bug"}],
        "assignees": [{"login": "alice"}],
        "html_url": "https://github.com/acme/app/issues/12",
    }
    comments = [
        {"user": {"login": "alice"}, "created_at": "2026-12-01T10:00:00Z", "body": "see #7"}
    ]
    send = Recorder(
        {
            ("GET", f"{ISSUES}/12"): (200, {}, json.dumps(issue).encode()),
            ("GET", f"{ISSUES}/12/comments?per_page=100"): (200, {}, json.dumps(comments).encode()),
        }
    )
    code, out, _ = run(["view"], GITHUB, send)
    assert code == 0
    assert json.loads(out) == {
        "key": "12",
        "display": "#12",
        "title": "Add login",
        "body": "As a user",
        "state": "open",
        "labels": ["bug"],
        "assignees": ["alice"],
        "url": "https://github.com/acme/app/issues/12",
        "comments": [{"author": "alice", "created_at": "2026-12-01T10:00:00Z", "body": "see #7"}],
    }
    assert {call[2]["Authorization"] for call in send.calls} == {"Bearer ghs_test"}


def test_an_issue_with_no_body_reads_as_empty_text() -> None:
    issue = {"title": "t", "body": None, "state": "open", "labels": [], "assignees": []}
    send = Recorder(
        {
            ("GET", f"{ISSUES}/12"): (200, {}, json.dumps(issue).encode()),
            ("GET", f"{ISSUES}/12/comments?per_page=100"): (200, {}, b"[]"),
        }
    )
    code, out, _ = run(["view"], GITHUB, send)
    assert code == 0 and json.loads(out)["body"] == ""


def test_github_comments_follow_the_next_link_for_at_most_ten_pages() -> None:
    first = f"{ISSUES}/12/comments?per_page=100"
    answers: dict[tuple[str, str], Answer | list[Answer]] = {
        ("GET", f"{ISSUES}/12"): (200, {}, b'{"title": "t", "state": "open"}')
    }
    for page in range(1, 13):
        url = first if page == 1 else f"{first}&page={page}"
        comment = {"user": {"login": "alice"}, "created_at": "", "body": f"page {page}"}
        link = {"Link": f'<{first}&page={page + 1}>; rel="next", <{first}&page=12>; rel="last"'}
        answers["GET", url] = (200, link if page < 12 else {}, json.dumps([comment]).encode())
    send = Recorder(answers)
    code, out, _ = run(["view"], GITHUB, send)
    assert code == 0
    assert len(send.calls) == 1 + MAX_PAGES
    assert [c["body"] for c in json.loads(out)["comments"]] == [
        f"page {page}" for page in range(1, MAX_PAGES + 1)
    ]


def test_a_next_link_to_another_host_is_not_followed() -> None:
    """Every page is asked with the run's token, so only the API's own host is asked."""
    first = f"{ISSUES}/12/comments?per_page=100"
    elsewhere = "https://elsewhere.example/repos/acme/app/issues/12/comments?page=2"
    link = {"link": f'<{elsewhere}>; rel="next"'}
    send = Recorder(
        {
            ("GET", f"{ISSUES}/12"): (200, {}, b'{"title": "t", "state": "open"}'),
            ("GET", first): (200, link, b"[]"),
        }
    )
    code, _, _ = run(["view"], GITHUB, send)
    assert code == 0 and len(send.calls) == 2


def test_github_comment_posts_to_the_issue(tmp_path: Path) -> None:
    send = Recorder({("POST", f"{ISSUES}/12/comments"): (201, {}, b"{}")})
    code, out, _ = run(["comment", "--body-file", _note(tmp_path, "ok")], GITHUB, send)
    assert code == 0 and out.strip() == "commented on #12"
    body = send.calls[0][3]
    assert body is not None and json.loads(body) == {"body": "ok"}
    assert send.calls[0][2]["Authorization"] == "Bearer ghs_test"


def test_a_comment_the_host_answers_201_is_written_whatever_the_answers_body(
    tmp_path: Path,
) -> None:
    send = Recorder({("POST", f"{ISSUES}/12/comments"): (201, {}, b"")})
    code, out, _ = run(["comment", "--body-file", _note(tmp_path, "ok")], GITHUB, send)
    assert code == 0 and out.strip() == "commented on #12"


def test_a_host_refusal_prints_the_hosts_message_and_never_the_comment(tmp_path: Path) -> None:
    send = Recorder(
        {
            ("POST", f"{ISSUES}/12/comments"): (
                403,
                {},
                b'{"message": "Resource not accessible by integration"}',
            )
        }
    )
    code, _, err = run(["comment", "--body-file", _note(tmp_path, "SECRET-PLAN")], GITHUB, send)
    assert code == 1 and "Resource not accessible by integration" in err and "403" in err
    assert "SECRET-PLAN" not in err


def test_an_enterprise_server_is_asked_on_its_own_api_with_its_token() -> None:
    env = GITHUB | {"GH_HOST": "ghe.example", "GH_ENTERPRISE_TOKEN": "ghe_test"}
    send = Recorder(
        {
            ("GET", "https://ghe.example/api/v3/repos/acme/app/issues/12"): (200, {}, b"{}"),
            ("GET", "https://ghe.example/api/v3/repos/acme/app/issues/12/comments?per_page=100"): (
                200,
                {},
                b"[]",
            ),
        }
    )
    code, _, _ = run(["view"], env, send)
    assert code == 0
    assert send.calls[0][1] == "https://ghe.example/api/v3/repos/acme/app/issues/12"
    assert send.calls[0][2]["Authorization"] == "Bearer ghe_test"


def test_the_runs_own_api_url_is_asked_before_any_host_rule(tmp_path: Path) -> None:
    """A host run carries `GIT_API_URL`, the API the orchestrator itself asks."""
    env = GITHUB | {
        "GH_HOST": "ghe.example",
        "GH_ENTERPRISE_TOKEN": "ghe_test",
        "GIT_API_URL": "https://ghe.example/custom/api/",
    }
    send = Recorder(
        {
            ("POST", "https://ghe.example/custom/api/repos/acme/app/issues/12/comments"): (
                201,
                {},
                b"{}",
            )
        }
    )
    code, _, _ = run(["comment", "--body-file", _note(tmp_path, "ok")], env, send)
    assert code == 0 and send.calls[0][2]["Authorization"] == "Bearer ghe_test"


@pytest.mark.parametrize(("env", "token"), [(GITHUB, "GH_TOKEN"), (GITLAB, "GITLAB_TOKEN")])
def test_a_forge_run_without_its_token_is_refused_before_any_call(
    env: dict[str, str], token: str
) -> None:
    send = Recorder({})
    code, _, err = run(["view"], _without(env, token), send)
    assert code == 1 and token in err and send.calls == []


@pytest.mark.parametrize(
    "env",
    [
        _without(GITHUB, ENV_TICKET_REPO),
        _without(GITHUB, ENV_TICKET_KEY),
        {**GITHUB, ENV_TICKET_KEY: "REF-12"},
    ],
    ids=["no-repository", "no-key", "a-key-that-is-no-issue-number"],
)
def test_a_forge_run_without_its_own_ticket_is_refused_before_any_call(
    env: dict[str, str],
) -> None:
    send = Recorder({})
    code, _, err = run(["view"], env, send)
    missing = ENV_TICKET_REPO if ENV_TICKET_REPO not in env else ENV_TICKET_KEY
    assert code == 1 and missing in err and send.calls == []


# --- the forge path: GitLab ---------------------------------------------------------------------


def test_gitlab_uses_the_issue_and_notes_api_with_its_private_token(tmp_path: Path) -> None:
    send = Recorder({("POST", f"{PROJECT}/12/notes"): (201, {}, b"{}")})
    code, out, _ = run(["comment", "--body-file", _note(tmp_path, "ok")], GITLAB, send)
    assert code == 0 and out.strip() == "commented on #12"
    ((_, _, headers, body),) = send.calls
    assert headers["PRIVATE-TOKEN"] == "glpat-test" and "Authorization" not in headers
    assert body is not None and json.loads(body) == {"body": "ok"}

    issue = {
        "iid": 12,
        "title": "Add login",
        "description": "As a user",
        "state": "opened",
        "labels": ["bug", "ui"],
        "assignees": [{"username": "alice"}],
        "web_url": "https://gitlab.example/group/app/-/issues/12",
    }
    notes = [
        {
            "author": {"username": "bob"},
            "created_at": "2026-12-01T09:00:00Z",
            "body": "changed the description",
            "system": True,
        },
        {
            "author": {"username": "alice"},
            "created_at": "2026-12-01T10:00:00Z",
            "body": "see #7",
            "system": False,
        },
    ]
    send = Recorder(
        {
            ("GET", f"{PROJECT}/12"): (200, {}, json.dumps(issue).encode()),
            ("GET", f"{PROJECT}/12/notes?sort=asc&per_page=100"): (
                200,
                {},
                json.dumps(notes).encode(),
            ),
        }
    )
    code, out, _ = run(["view"], GITLAB, send)
    assert code == 0
    assert json.loads(out) == {
        "key": "12",
        "display": "#12",
        "title": "Add login",
        "body": "As a user",
        "state": "open",
        "labels": ["bug", "ui"],
        "assignees": ["alice"],
        "url": "https://gitlab.example/group/app/-/issues/12",
        "comments": [{"author": "alice", "created_at": "2026-12-01T10:00:00Z", "body": "see #7"}],
    }
    assert {call[2]["PRIVATE-TOKEN"] for call in send.calls} == {"glpat-test"}


def test_gitlab_notes_follow_the_next_page_header() -> None:
    first = f"{PROJECT}/12/notes?sort=asc&per_page=100"

    def note(body: str) -> bytes:
        return json.dumps([{"author": {"username": "a"}, "created_at": "", "body": body}]).encode()

    send = Recorder(
        {
            ("GET", f"{PROJECT}/12"): (200, {}, b'{"state": "closed"}'),
            ("GET", first): (200, {"X-Next-Page": "2"}, note("one")),
            ("GET", f"{first}&page=2"): (200, {"x-next-page": ""}, note("two")),
        }
    )
    code, out, _ = run(["view"], GITLAB, send)
    assert code == 0 and [c["body"] for c in json.loads(out)["comments"]] == ["one", "two"]
    assert json.loads(out)["state"] == "closed"


def test_a_gitlab_sandbox_is_found_by_its_host_alone(tmp_path: Path) -> None:
    """A sandbox's agent env names GitLab by `GITLAB_HOST` and carries no `GIT_FORGE`. Its token
    is a placeholder the egress proxy overwrites, so the command sends whatever it holds."""
    env = {
        ENV_TICKET_PATH: "forge",
        ENV_TICKET_KEY: "12",
        ENV_TICKET_REPO: "group/app",
        "GITLAB_HOST": "gitlab.example",
        "GITLAB_TOKEN": "glpat-injected-at-egress",
        "GH_TOKEN": "ghs_placeholder",
    }
    send = Recorder({("POST", f"{PROJECT}/12/notes"): (201, {}, b"{}")})
    code, _, _ = run(["comment", "--body-file", _note(tmp_path, "ok")], env, send)
    assert code == 0
    assert send.calls[0][2]["PRIVATE-TOKEN"] == "glpat-injected-at-egress"


def test_a_gitlab_host_run_asks_its_own_api_url(tmp_path: Path) -> None:
    env = _without(GITLAB, "GITLAB_HOST") | {
        "GIT_HTTP_HOST": "gitlab.example",
        "GIT_API_URL": "https://gitlab.example/gitlab/api/v4",
    }
    url = "https://gitlab.example/gitlab/api/v4/projects/group%2Fapp/issues/12/notes"
    send = Recorder({("POST", url): (201, {}, b"{}")})
    code, _, _ = run(["comment", "--body-file", _note(tmp_path, "ok")], env, send)
    assert code == 0


def test_a_gitlab_run_names_its_host_by_git_http_host_when_glab_has_none(tmp_path: Path) -> None:
    env = _without(GITLAB, "GITLAB_HOST") | {"GIT_HTTP_HOST": "gitlab.example"}
    send = Recorder({("POST", f"{PROJECT}/12/notes"): (201, {}, b"{}")})
    code, _, _ = run(["comment", "--body-file", _note(tmp_path, "ok")], env, send)
    assert code == 0


# --- the forge path: keys and transport ---------------------------------------------------------


def test_a_forge_key_is_an_issue_number() -> None:
    send = Recorder(
        {
            ("GET", f"{ISSUES}/5"): (200, {}, b'{"title": "t", "state": "open"}'),
            ("GET", f"{ISSUES}/5/comments?per_page=100"): (200, {}, b"[]"),
        }
    )
    code, out, _ = run(["view", " #5 "], GITHUB, send)
    assert code == 0 and send.calls[0][1] == f"{ISSUES}/5"
    assert json.loads(out)["display"] == "#5"


@pytest.mark.parametrize(
    "key",
    [
        "https://github.com/acme/app/issues/5",
        "##5",
        "5a",
        "\N{FULLWIDTH DIGIT FIVE}",
    ],
)
def test_a_forge_key_that_is_not_an_issue_number_is_refused_with_no_call_or_echo(
    key: str,
) -> None:
    send = Recorder({})
    code, _, err = run(["view", key], GITHUB, send)
    assert code == 1 and send.calls == []
    assert key.strip("#") not in err


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError("timed out"), TimeoutError("timed out"), ConnectionResetError()],
)
def test_an_unreachable_host_exits_1_and_names_it(error: Exception) -> None:
    send = Raising(error)
    code, _, err = run(["view"], GITHUB, send)
    assert code == 1 and "could not reach api.github.com" in err and len(send.calls) == 1


def test_an_api_url_urllib_cannot_take_exits_1_without_the_token() -> None:
    """A URL with no scheme: the run's own transport refuses it before any connection."""
    code, out, err = _main({**GITHUB, "GIT_API_URL": "api.example.test"})
    assert (code, out) == (1, "")
    assert "could not reach api.example.test/repos/acme/app/issues/12" in err
    assert "ghs_test" not in err


def test_a_url_error_on_a_url_that_does_not_parse_still_names_it() -> None:
    url = "https://[api.example.test"
    send = Raising(urllib.error.URLError("refused"))
    code, _, err = run(["view"], {**GITHUB, "GIT_API_URL": url}, send)
    assert code == 1 and f"could not reach {url}/repos/acme/app/issues/12 (refused)" in err


def test_a_next_link_that_does_not_parse_is_not_followed() -> None:
    issue = json.dumps({"number": 12, "title": "T", "body": "", "state": "open"}).encode()
    page = (200, {"Link": '<https://[api.github.com/x?page=2>; rel="next"'}, b"[]")
    send = Recorder(
        {
            ("GET", f"{ISSUES}/12"): (200, {}, issue),
            ("GET", f"{ISSUES}/12/comments?per_page=100"): page,
        }
    )
    code, out, _ = run(["view"], GITHUB, send)
    assert code == 0 and json.loads(out)["comments"] == []
    assert len(send.calls) == 2


CERTIFI = SimpleNamespace(where=lambda: "/certifi/cacert.pem")
#: A PEM bundle `load_verify_locations` reads: the worker's own certifi, which its tests have.
READABLE_CA = certifi.where()


def test_each_ca_file_the_run_names_is_added_once_then_certifi_when_it_imports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "certifi", None)
    assert ca_files({}) == []
    assert ca_files({"SSL_CERT_FILE": " /etc/run-ca.pem "}) == ["/etc/run-ca.pem"]
    both = {"CURL_CA_BUNDLE": "/a", "SSL_CERT_FILE": "/b", "GIT_SSL_CAINFO": "/a"}
    assert ca_files(both) == ["/a", "/b"]

    monkeypatch.setitem(sys.modules, "certifi", CERTIFI)
    assert ca_files({"REQUESTS_CA_BUNDLE": "/c"}) == ["/c", "/certifi/cacert.pem"]


def test_the_systems_trust_store_is_kept_and_certifi_and_the_runs_ca_files_are_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sandbox's egress proxy presents a certificate its own CA signed, and that CA is in the
    system's store alone: certifi's bundle, which the run's `python3` may import, must add to that
    store and never replace it."""
    loaded: list[str] = []
    system = ssl.SSLContext.load_default_certs

    def load_default_certs(
        self: ssl.SSLContext, purpose: ssl.Purpose = ssl.Purpose.SERVER_AUTH
    ) -> None:
        loaded.append("the system's store")
        system(self, purpose)

    def load_verify_locations(
        self: ssl.SSLContext,
        cafile: str | None = None,
        capath: str | None = None,
        cadata: str | None = None,
    ) -> None:
        if cafile is not None:
            loaded.append(cafile)

    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", load_default_certs)
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", load_verify_locations)
    monkeypatch.setitem(sys.modules, "certifi", CERTIFI)

    context, skipped = tls_context({"SSL_CERT_FILE": "/etc/run-ca.pem"})

    assert loaded == ["the system's store", "/etc/run-ca.pem", "/certifi/cacert.pem"]
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname and skipped == []


def test_a_ca_file_that_cannot_be_read_refuses_before_any_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def no_call(*args: object, **kwargs: object) -> None:
        raise AssertionError("a call went out")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", no_call)
    monkeypatch.setitem(sys.modules, "certifi", None)
    missing = tmp_path / "gone.pem"
    out, err = io.StringIO(), io.StringIO()

    code = main(["view"], env={**GITHUB, "SSL_CERT_FILE": str(missing)}, stdout=out, stderr=err)

    assert code == 1 and f"cannot use the CA file {missing}" in err.getvalue()
    assert out.getvalue() == ""


class _Answered:
    """What `OpenerDirector.open` returns for a 200."""

    status = 200
    headers = HTTPMessage()

    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Answered:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _opened(monkeypatch: pytest.MonkeyPatch, answer: _Answered | Exception) -> list[str]:
    """The real transport, its opener answering every request with `answer`."""
    urls: list[str] = []

    def open_(
        self: urllib.request.OpenerDirector, request: urllib.request.Request, timeout: float = 0
    ) -> _Answered:
        urls.append(request.full_url)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_)
    monkeypatch.setitem(sys.modules, "certifi", None)
    return urls


def _main(
    env: Mapping[str, str], argv: Sequence[str] = ("view",), stdin: bytes = b""
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, env=env, stdin=io.BytesIO(stdin), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_a_ca_file_that_cannot_be_read_is_skipped_when_another_the_run_names_loads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A worker shell's REQUESTS_CA_BUNDLE can name a deleted virtualenv's bundle, which gh, git
    and curl never read, beside a CA file that serves."""
    urls = _opened(monkeypatch, _Answered(b"{}"))
    env = {**GITHUB, "SSL_CERT_FILE": READABLE_CA, "REQUESTS_CA_BUNDLE": str(tmp_path / "gone")}

    code, out, err = _main(env, ["comment", "--body-file", "-"], b"ok")

    assert (code, err) == (0, "") and out.strip() == "commented on #12"
    assert urls == [f"{ISSUES}/12/comments"]


def test_every_ca_file_the_run_names_unreadable_refuses_naming_each(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    urls = _opened(monkeypatch, AssertionError("a call went out"))
    one, other = tmp_path / "one.pem", tmp_path / "other.pem"
    env = {**GITHUB, "SSL_CERT_FILE": str(one), "GIT_SSL_CAINFO": str(other)}

    code, out, err = _main(env)

    assert code == 1 and out == "" and urls == []
    assert "cannot use any CA file this run names" in err and str(one) in err and str(other) in err


def test_a_call_that_fails_tls_names_the_ca_files_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    unverified = "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"
    _opened(monkeypatch, urllib.error.URLError(ssl.SSLCertVerificationError(1, unverified)))
    gone = tmp_path / "gone.pem"
    env = {**GITHUB, "SSL_CERT_FILE": READABLE_CA, "REQUESTS_CA_BUNDLE": str(gone)}

    code, _, err = _main(env)

    assert code == 1 and "could not reach api.github.com" in err
    assert "certificate verify failed" in err and f"could not be read: {gone}" in err


# --- the default send ---------------------------------------------------------------------------


def _redirect(method: str, to: str) -> urllib.request.Request | None:
    handler = ticket_command._SameOriginRedirects()
    sent = urllib.request.Request(
        f"{ISSUES}/12", method=method, headers={"Authorization": "Bearer ghs_test"}
    )
    return handler.redirect_request(sent, io.BytesIO(), 301, "Moved", HTTPMessage(), to)


def test_a_redirect_is_followed_only_by_a_read_on_the_same_host() -> None:
    """A redirect carries the request's headers, the run's token among them, and urllib turns a
    redirected POST into a GET that would answer 200 for a comment never written."""
    moved = "https://api.github.com/repositories/1/issues/12"
    followed = _redirect("GET", moved)
    assert followed is not None and followed.full_url == moved
    assert followed.get_header("Authorization") == "Bearer ghs_test"
    assert _redirect("GET", "https://elsewhere.example/issues/12") is None
    assert _redirect("GET", "http://api.github.com/repositories/1/issues/12") is None
    assert _redirect("POST", moved) is None
