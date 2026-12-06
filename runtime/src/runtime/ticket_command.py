"""factorial-ticket: the one command an agent reads its ticket and comments on it with, whatever
tracker holds the ticket.

    factorial-ticket view [KEY]                 print a ticket as one JSON object
    factorial-ticket comment --body-file PATH   comment on the run's own ticket; PATH - is stdin

Exit 0 is success, 1 a refusal, which says why, and 2 a usage error.

Factorial writes this file into each run at every launch (decision 111), and the run's
environment names the path the command takes; the agent never chooses it. On `forge` the ticket
is an issue of the repository the run's code-host token covers, and the command asks that host's
REST API with that token. On `none` the ticket is anywhere else, a separate issues repository or
a tracker that hosts no code: no path reaches it from the run (decision 112), so the command
refuses, and the run has only what its step declares of the ticket in its inputs. A refusal
never repeats the comment or a key the agent supplied.

The file runs under whatever `python3` the run has, a sandbox template's included. It must stay
standard library only (`certifi` is used when it imports) and Python 3.9: no `match`, and no `|`
evaluated at run time. Annotations are strings, and the aliases are TYPE_CHECKING only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from http.client import HTTPException
from typing import TYPE_CHECKING, Any, BinaryIO, Final, NamedTuple, NoReturn, TextIO

if TYPE_CHECKING:
    from http.client import HTTPMessage
    from typing import IO

    Answer = tuple[int, Mapping[str, str], bytes]
    #: `(method, url, headers, body) -> (status, response headers, response body)`.
    Send = Callable[[str, str, Mapping[str, str], bytes | None], Answer]

PROG: Final = "factorial-ticket"

ENV_TICKET_KEY: Final = "FACTORIAL_TICKET_KEY"
ENV_TICKET_PATH: Final = "FACTORIAL_TICKET_PATH"
ENV_TICKET_REPO: Final = "FACTORIAL_TICKET_REPO"

PATH_FORGE: Final = "forge"
PATH_NONE: Final = "none"
TICKET_ENV: Final = frozenset({ENV_TICKET_KEY, ENV_TICKET_PATH, ENV_TICKET_REPO})

EXIT_OK: Final = 0
EXIT_REFUSED: Final = 1
EXIT_USAGE: Final = 2

MAX_COMMENT_BYTES: Final = 61_440
TIMEOUT_SECONDS: Final = 30
MAX_PAGES: Final = 10
PER_PAGE: Final = 100

CA_ENV: Final = ("CURL_CA_BUNDLE", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "GIT_SSL_CAINFO")

OUT_OF_REACH: Final = (
    "this run cannot read or comment on tickets: its ticket is outside the repository its token "
    "covers. Your task's inputs hold what its step declares of the ticket, if anything"
)


class _Stop(Exception):
    """Ends the command with `code`, printing `usage` and `reason` when there are any."""

    def __init__(self, code: int, reason: str = "", usage: str = "") -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.usage = usage


def _refused(reason: str) -> _Stop:
    return _Stop(EXIT_REFUSED, reason)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse quotes what it could not take, and that may be a ticket key.
        del message
        raise _Stop(EXIT_USAGE, f"see {PROG} --help", usage=self.format_usage())


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog=PROG, description="Read this run's ticket, or comment on it.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="{view,comment}")
    view = commands.add_parser(
        "view", help="print a ticket as JSON", description="Print a ticket as one JSON object."
    )
    view.add_argument(
        "key", nargs="?", metavar="KEY", help="a ticket of the run's ticket source; default its own"
    )
    comment = commands.add_parser(
        "comment",
        help="comment on this run's own ticket",
        description="Comment on this run's own ticket.",
    )
    comment.add_argument(
        "--body-file", required=True, metavar="PATH", help="the comment, as Markdown; - is stdin"
    )
    return parser


class _Request(NamedTuple):
    command: str
    key: str | None
    #: The comment as read, checked once the run's path is known.
    raw: bytes | None
    text: str | None = None


def _request(argv: Sequence[str], stdin: BinaryIO | None, stdout: TextIO) -> _Request:
    try:
        with contextlib.redirect_stdout(stdout):
            args = _parser().parse_args(list(argv))
    except SystemExit as done:
        # Only --help exits here; every parse error raises `_Stop` first.
        raise _Stop(EXIT_OK if done.code in (0, None) else EXIT_USAGE) from None
    if args.command == "view":
        key = None if args.key is None else args.key.strip()
        if key == "":
            raise _Stop(EXIT_USAGE, "KEY is empty")
        return _Request("view", key, None)
    return _Request("comment", None, _body(args.body_file, stdin))


def _body(path: str, stdin: BinaryIO | None) -> bytes:
    if path == "-":
        return (sys.stdin.buffer if stdin is None else stdin).read()
    try:
        with open(path, "rb") as file:
            return file.read()
    except OSError as exc:
        raise _Stop(EXIT_USAGE, f"cannot read the body file {path}: {exc.strerror}") from None


def _comment(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _refused("the comment is not UTF-8 text") from None
    if not text.strip():
        raise _refused("the comment is empty")
    if len(raw) > MAX_COMMENT_BYTES:
        raise _refused(f"the comment is over {MAX_COMMENT_BYTES} bytes")
    return text


def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or url
    except ValueError:
        return url


def _call(
    send: Send, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None
) -> Answer:
    try:
        return send(method, url, headers, body)
    # ValueError: a URL urllib cannot take, such as an API URL with no scheme.
    except (urllib.error.URLError, OSError, TimeoutError, HTTPException, ValueError) as exc:
        cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        detail = str(cause).strip()
        suffix = f" ({detail})" if detail else ""
        raise _refused(f"could not reach {_host(url)}{suffix}") from None


def _header(headers: Mapping[str, str], name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value.strip()
    return ""


def _decoded(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        return None


def _reason(body: bytes) -> str:
    """A refusal's own words: a code host's `error` or `message`."""
    answer = _decoded(body)
    if isinstance(answer, dict):
        for field in ("error", "message"):
            said = answer.get(field)
            if isinstance(said, str) and said.strip():
                return said.strip()
            if said:
                return json.dumps(said)
    return "no reason given"


def _check(status: int, body: bytes, url: str, ok: Sequence[int] = (200,)) -> None:
    if status not in ok:
        raise _refused(f"refused ({status}) by {_host(url)}: {_reason(body)}")


def _answer(status: int, body: bytes, url: str) -> Any:
    _check(status, body, url)
    answer = _decoded(body)
    if answer is None:
        raise _refused(f"{_host(url)} answered {status} with no JSON")
    return answer


# --- the forge path -----------------------------------------------------------------------------


class _Forge(NamedTuple):
    gitlab: bool
    api: str
    headers: Mapping[str, str]


def _forge(env: Mapping[str, str]) -> _Forge:
    """The run's code host, from the variables `gh` and `glab` read in the run. A sandbox names
    GitLab by `GITLAB_HOST` alone; a host run also carries `GIT_API_URL`, the API the
    orchestrator itself asks."""
    api_url = env.get("GIT_API_URL", "").strip().rstrip("/")
    common = {"User-Agent": PROG}
    if env.get("GIT_FORGE") == "gitlab" or env.get("GITLAB_HOST", "").strip():
        host = env.get("GITLAB_HOST", "").strip() or env.get("GIT_HTTP_HOST", "").strip()
        api = api_url or (f"https://{host}/api/v4" if host else "")
        if not api:
            raise _refused("this run names no GitLab host (GITLAB_HOST is not set)")
        return _Forge(True, api, {**common, "PRIVATE-TOKEN": _token(env, "GITLAB_TOKEN")})
    gh_host = env.get("GH_HOST", "").strip()
    enterprise = bool(gh_host) and gh_host != "github.com"
    api = api_url or (f"https://{gh_host}/api/v3" if enterprise else "https://api.github.com")
    token = _token(env, "GH_ENTERPRISE_TOKEN" if enterprise else "GH_TOKEN")
    headers = {
        **common,
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    return _Forge(False, api, headers)


def _token(env: Mapping[str, str], name: str) -> str:
    token = env.get(name, "").strip()
    if not token:
        raise _refused(f"this run holds no code-host token ({name} is not set)")
    return token


def _issue_number(key: str) -> str | None:
    """An issue number from `12` or `#12`, else None."""
    text = key.strip()
    if text.startswith("#"):
        text = text[1:]
    return text if re.fullmatch("[0-9]+", text) else None


def _forge_path(request: _Request, env: Mapping[str, str], send: Send) -> str:
    repo = env.get(ENV_TICKET_REPO, "").strip()
    if not repo:
        raise _refused(f"this run names no ticket repository ({ENV_TICKET_REPO} is not set)")
    if request.key is not None:
        number = _issue_number(request.key)
        if number is None:
            raise _refused("a ticket on this run's code host is an issue number, such as 12 or #12")
    else:
        own = env.get(ENV_TICKET_KEY, "").strip()
        if not own:
            raise _refused(f"this run names no issue for its ticket ({ENV_TICKET_KEY} is not set)")
        number = _issue_number(own)
        if number is None:
            raise _refused(f"this run's ticket is not an issue number ({ENV_TICKET_KEY})")
    forge = _forge(env)
    if forge.gitlab:
        issue = f"{forge.api}/projects/{urllib.parse.quote(repo, safe='')}/issues/{number}"
    else:
        issue = f"{forge.api}/repos/{urllib.parse.quote(repo, safe='/')}/issues/{number}"
    if request.command == "comment":
        target = f"{issue}/notes" if forge.gitlab else f"{issue}/comments"
        data = json.dumps({"body": request.text}, ensure_ascii=False).encode("utf-8")
        headers = {**forge.headers, "Content-Type": "application/json"}
        status, _, body = _call(send, "POST", target, headers, data)
        # Written once the status says so, whatever the body.
        _check(status, body, target, ok=(200, 201))
        return f"commented on #{number}"
    status, _, body = _call(send, "GET", issue, forge.headers)
    found = _answer(status, body, issue)
    if not isinstance(found, dict):
        raise _refused(f"{_host(issue)} answered with no issue")
    if forge.gitlab:
        notes = _pages(send, f"{issue}/notes?sort=asc&per_page={PER_PAGE}", forge)
        return json.dumps(_gitlab_ticket(number, found, notes), indent=2)
    comments = _pages(send, f"{issue}/comments?per_page={PER_PAGE}", forge)
    return json.dumps(_github_ticket(number, found, comments), indent=2)


def _pages(send: Send, first: str, forge: _Forge) -> list[dict[str, Any]]:
    """At most `MAX_PAGES` pages: GitHub's by its `Link` header, GitLab's by `X-Next-Page`."""
    found: list[dict[str, Any]] = []
    url: str | None = first
    for _ in range(MAX_PAGES):
        if url is None:
            break
        status, headers, body = _call(send, "GET", url, forge.headers)
        page = _answer(status, body, url)
        if not isinstance(page, list):
            raise _refused(f"{_host(url)} answered with no list of comments")
        found.extend(item for item in page if isinstance(item, dict))
        url = _gitlab_next(first, headers) if forge.gitlab else _github_next(first, headers)
    return found


def _gitlab_next(first: str, headers: Mapping[str, str]) -> str | None:
    page = _header(headers, "X-Next-Page")
    return f"{first}&page={page}" if re.fullmatch("[0-9]+", page) else None


def _github_next(first: str, headers: Mapping[str, str]) -> str | None:
    for link in _header(headers, "Link").split(","):
        target, _, params = link.partition(";")
        url = target.strip().lstrip("<").rstrip(">")
        rel = re.search(r'\brel="?([^";]*)', params)
        if rel and "next" in rel.group(1).split() and _same_origin(first, url):
            return url
    return None


def _same_origin(one: str, other: str) -> bool:
    try:
        a, b = urllib.parse.urlsplit(one), urllib.parse.urlsplit(other)
    except ValueError:
        return False
    return (a.scheme, a.netloc) == (b.scheme, b.netloc)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _field(value: object, name: str) -> str:
    return _text(value.get(name)) if isinstance(value, dict) else ""


def _names(values: object, name: str) -> list[str]:
    """Each item's `name` field; an item that is text is its own name, as GitLab's labels are."""
    if not isinstance(values, list):
        return []
    return [item if isinstance(item, str) else _field(item, name) for item in values]


def _github_ticket(
    number: str, issue: dict[str, Any], comments: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "key": number,
        "display": f"#{number}",
        "title": _text(issue.get("title")),
        "body": _text(issue.get("body")),
        "state": _text(issue.get("state")),
        "labels": _names(issue.get("labels"), "name"),
        "assignees": _names(issue.get("assignees"), "login"),
        "url": _text(issue.get("html_url")),
        "comments": [
            {
                "author": _field(comment.get("user"), "login"),
                "created_at": _text(comment.get("created_at")),
                "body": _text(comment.get("body")),
            }
            for comment in comments
        ],
    }


def _gitlab_ticket(
    number: str, issue: dict[str, Any], notes: list[dict[str, Any]]
) -> dict[str, Any]:
    state = _text(issue.get("state"))
    return {
        "key": number,
        "display": f"#{number}",
        "title": _text(issue.get("title")),
        "body": _text(issue.get("description")),
        "state": "open" if state == "opened" else state,
        "labels": _names(issue.get("labels"), "name"),
        "assignees": _names(issue.get("assignees"), "username"),
        "url": _text(issue.get("web_url")),
        "comments": [
            {
                "author": _field(note.get("author"), "username"),
                "created_at": _text(note.get("created_at")),
                "body": _text(note.get("body")),
            }
            for note in notes
            # GitLab's own record of a change: a label added, a description edited.
            if not note.get("system")
        ],
    }


# --- the default transport ----------------------------------------------------------------------


def _named_ca_files(env: Mapping[str, str]) -> list[str]:
    """Each CA file the run names, as curl and git find them."""
    found: list[str] = []
    for name in CA_ENV:
        path = env.get(name, "").strip()
        if path and path not in found:
            found.append(path)
    return found


def ca_files(env: Mapping[str, str]) -> list[str]:
    """The CA files trusted beside the system's own store: each the run names, then certifi's
    bundle when it imports, which a worker's virtualenv has."""
    found = _named_ca_files(env)
    try:
        import certifi
    except ImportError:
        return found
    bundle = certifi.where()
    return found if bundle in found else [*found, bundle]


def tls_context(env: Mapping[str, str]) -> tuple[ssl.SSLContext, list[str]]:
    """The system's trust store with `ca_files` added to it, and the files skipped as unreadable.
    Added, never in its place: a sandbox's egress proxy presents a certificate signed by a CA
    installed in that store alone. One variable can name a bundle long deleted that no other tool
    reads, so a file is skipped, and only a run none of whose named files loads is refused."""
    context = ssl.create_default_context()
    failed: dict[str, str] = {}
    for cafile in ca_files(env):
        try:
            context.load_verify_locations(cafile=cafile)
        except OSError as exc:
            failed[cafile] = str(exc)
    named = _named_ca_files(env)
    if named and all(path in failed for path in named):
        if len(named) == 1:
            raise _refused(f"cannot use the CA file {named[0]}: {failed[named[0]]}")
        each = "; ".join(f"{path}: {failed[path]}" for path in named)
        raise _refused(f"cannot use any CA file this run names ({each})")
    return context, list(failed)


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect carries the request's headers, the run's token among them, so it is followed
    only to the same scheme and host. A redirected POST is never followed: urllib would send it
    again as a GET, whose 200 would read as a comment written."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if req.get_method() != "GET" or not _same_origin(req.full_url, newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _urllib_send(env: Mapping[str, str]) -> Send:
    context, skipped = tls_context(env)
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context), _SameOriginRedirects()
    )

    def send(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> Answer:
        request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
        try:
            with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                return response.status, dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            # A status the host answered, refusal or not: the caller reads it.
            with exc:
                return exc.code, dict(exc.headers.items()), exc.read()
        except urllib.error.URLError as exc:
            # A skipped file is named only once a certificate fails, where it may be the cause.
            if skipped and isinstance(exc.reason, ssl.SSLError):
                unread = ", ".join(skipped)
                raise urllib.error.URLError(
                    f"{exc.reason}; these CA files could not be read: {unread}"
                ) from None
            raise

    return send


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdin: BinaryIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    send: Send | None = None,
) -> int:
    environ: Mapping[str, str] = os.environ if env is None else env
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    try:
        request = _request(sys.argv[1:] if argv is None else argv, stdin, out)
        path = environ.get(ENV_TICKET_PATH, "").strip()
        if not path:
            raise _refused(f"this run was given no ticket access ({ENV_TICKET_PATH} is not set)")
        if path == PATH_NONE:
            raise _refused(OUT_OF_REACH)
        if path != PATH_FORGE:
            raise _refused(
                f"this run was given no ticket access ({ENV_TICKET_PATH} is not "
                f"{PATH_FORGE} or {PATH_NONE})"
            )
        if request.raw is not None:
            request = request._replace(text=_comment(request.raw))
        transport = _urllib_send(environ) if send is None else send
        printed = _forge_path(request, environ, transport)
    except _Stop as stop:
        if stop.usage:
            print(stop.usage, end="", file=err)
        if stop.reason:
            print(f"{PROG}: {stop.reason}", file=err)
        return stop.code
    print(printed, file=out)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
