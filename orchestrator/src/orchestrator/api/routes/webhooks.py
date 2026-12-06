"""Webhook receivers: a wake-up signal and nothing else (design.md §2.1).

Two URLs, because a project brings its own GitHub connection. `/github/apps/{app_id}` is the one
URL of a GitHub App that several projects may share; `/github/projects/{project_id}` is a
token-mode project's own. The webhook secret of an App or token project decides whether it owns
a delivery, so a signature that verifies for one of them never reaches another. A verified
delivery stamps `ticket_source.webhook_verified_at`, and a candidate whose stored secret fails
stamps `webhook_failed_at` at most once per `FAILED_STAMP_GAP`; both overwrite in place, and a
delivery nobody verifies records no event. Anyone can POST here, so a project URL answers a
project that is missing or unconnected with the same 401 as a bad signature, and a candidate with
no secret is never stamped failed.

A project in mode `factorial` has no secret: the deployment's App has one webhook and one secret
for every customer, so a signature says only that GitHub sent the delivery. Whose it is, is
decided by the repository: its ID must be the one the project proved, under the name the project
still holds, for the role it was chosen for. The deployment's secret is tried once, on github.com's
deliveries to that App's URL alone, and no such project is looked up until it verifies. Failing
it stamps no project, since no project can correct it, and answers the same 401 whether or not a
project holds the repository. `app` projects on the same App are judged by their own secrets, and
one kind's failure is never the other's; the answer is 401 only when no secret verifies. Such an
`app` project is a candidate only for the repositories of the account that owns the App, as
`GitHubClient` lets it reach no other: GitHub signs every customer's deliveries with the one
secret it may hold. That owner is read from GitHub once a signature has verified, never before;
while it cannot be read, no such project is woken. An `app` secret that cannot be decrypted is
one that failed.

It verifies the signature, records that a delivery arrived, and issues `NOTIFY` so the worker
polls now instead of on its next tick. It must never create or modify a ticket, step run, label
or PR: observed state comes from polling GitHub, which is what makes a dropped, duplicated or
reordered delivery harmless. The payload is read for what to wake, and for the facts the audit
row shows (`_facts`) — never a title, a body or a comment's text. Every project on the repo,
matched ignoring case, records the delivery. One that names an open ticket wakes that ticket
alone, which the worker serves at once and merges with any wake for it still pending: by its
issue in the project's intake repo when the project's tracker is that code host, or by a branch
in its artifact repo that names the ticket in the tracker's key grammar (`<prefix>/<issue>-…`
for an issue number). An issue or issue comment that names no open ticket, and whose action can
make it admissible (`_ADMITTING_ACTIONS`), asks the worker to judge that one issue for
admission, also at once, since only admission can act on it. Any other delivery wakes the fleet
pass, which `worker.min_pass_gap_seconds` spaces. The App's ping,
installation and authorization deliveries name no repository, and are accepted with neither a
record nor a wake; on the App's URL they still verify, and so stamp each `app` project whose own
secret verifies them. They stamp no project in mode `factorial`: they say nothing of one
repository, and those projects are every customer's.

`/gitlab` keeps the same contract for GitLab: the same body cap, and each candidate checks
`X-Gitlab-Token` against its own secret. A candidate's code host is GitLab: a project whose
tracker is GitLab too is one when its ticket source is the delivery's repo, and a project whose
tracker is elsewhere when its code repo is. A delivery names an open ticket as GitHub's does, by
its issue for a project whose tracker is GitLab, or by a branch (a merge request's, a comment's
on one, a push's or a pipeline's), and wakes that ticket alone. An issue event or a comment on
an issue that names no open ticket asks admission about that issue; any other wakes the fleet
pass, which leases a long-exited ticket only every `EXITED_PASS_INTERVAL`. The audit row keeps
the same facts (`_gitlab_facts`).

`/trackers/{kind}/projects/{project_id}` is a project's own URL on a tracker that is not a code
host. That tracker's registration (`TrackerEntry.webhook`) checks a delivery against the project's
stored webhook credential (`TrackerEntry.webhook_credential`), before anything else of it is read
and with no other credential of the tracker decrypted; it then reads which ticket the delivery is
about. The credential is one the tracker's connection stores, so no run holds it; the ticket
source's `webhook_secret_ref` names an ordinary project secret, and is never read here. A project
that is missing, whose ticket source is of another kind, whose credential is not stored, or whose
tracker has no webhook answers the same 401 as a bad signature, and a verifier that raises has
failed the delivery, logged by the exception's type alone. It stamps the tracker's own columns,
`tracker_webhook_verified_at` and `tracker_webhook_failed_at`, as a GitHub project URL stamps
its own, so the code host's webhook row never reports the tracker's deliveries. The audit row
keeps `tracker` and the facts the tracker reads. The
delivery wakes the open ticket it names, else asks admission about that ticket when the tracker
says its action can make it admissible, else wakes the fleet pass. A key not spelt as the
tracker writes it names nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Final, NamedTuple

from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from pydantic import SecretStr
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import InstrumentedAttribute

from orchestrator.adapters.keys import KEY_MAX_CHARS, KeyGrammar
from orchestrator.adapters.registry import (
    UnknownHost,
    forge_kind_for,
    is_code_host,
    key_grammar,
    registered_trackers,
    tracker_kind_of,
)
from orchestrator.adapters.webhooks import TrackerWebhook
from orchestrator.api.deps import AppOwnerDep, SessionDep, SettingsDep
from orchestrator.api.guards import BodyTooLarge, capped_body
from orchestrator.db.models import (
    Project,
    Ticket,
    TicketSource,
    TicketStatus,
    intake_column,
)
from orchestrator.events import EventType, append, wake_admission, wake_fleet, wake_ticket
from orchestrator.forge.host import github_host
from orchestrator.forge.hosts import HostLookupFailed
from orchestrator.github.connection import (
    WEBHOOK_SECRET,
    connection_for_project,
    proved_repositories,
    webhook_names_deployment_app,
)
from orchestrator.secrets import store
from orchestrator.secrets.crypto import DecryptionError

log = logging.getLogger(__name__)

router = APIRouter(tags=["webhooks"])

_SIGNATURE_PREFIX = "sha256="
#: GitHub sends `github_app_authorization` to every App webhook, subscribed or not.
_NO_REPOSITORY = frozenset({"ping", "github_app_authorization"})
#: GitHub's own cap is 25 MB; nothing we act on is remotely that big. Enforced before the body is
#: buffered: the signature needs the whole body, so the cap is all an anonymous sender meets.
MAX_BODY_BYTES = 2 * 1024 * 1024
#: An anonymous loop of bad deliveries rewrites the stamp, and locks the row, once per gap.
FAILED_STAMP_GAP = timedelta(minutes=1)


def _verify(secret: str, body: bytes, signature: str | None) -> None:
    if not signature or not signature.startswith(_SIGNATURE_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing X-Hub-Signature-256",
        )
    expected = _SIGNATURE_PREFIX + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    # Bytes: compare_digest raises on a str that is not ASCII, and the header is the sender's.
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="bad webhook signature",
        )


#: Deliveries about an issue, numbered in the repo the issues come from. Every other event that
#: names a ticket does it by a branch, which lives in the artifact repo.
_ISSUE_EVENTS = frozenset({"issues", "issue_comment"})
#: The actions that can make an issue that is no ticket admissible. Admission reads open issues
#: only, so a close is never worth a read, and reading a deleted or transferred issue fails.
_ADMITTING_ACTIONS = {
    "issues": frozenset(
        {"opened", "reopened", "edited", "labeled", "unlabeled", "assigned", "unassigned"}
    ),
    "issue_comment": frozenset({"created", "edited"}),
}
#: GitHub bounds what these fields hold; the cap only keeps a malformed one off the audit row.
_FACT_MAX = 200
#: The same for a GitLab delivery's label lists, which carry every label of the issue.
_LABELS_MAX = 20


def _names_no_repository(event: str | None) -> bool:
    return event in _NO_REPOSITORY or (event or "").startswith("installation")


def _payload(body: bytes) -> dict[str, Any]:
    try:
        payload: Any = json.loads(body)
    except (ValueError, RecursionError):
        # Deeply nested input raises RecursionError, and this is reached before any signature.
        return {}
    return payload if isinstance(payload, dict) else {}


def _field(payload: dict[str, Any], *path: str) -> Any:
    value: Any = payload
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _branch(event: str | None, payload: dict[str, Any]) -> str | None:
    """The branch a delivery is about, or None. A push to a tag is about no branch."""
    if event in ("pull_request", "pull_request_review", "pull_request_review_comment"):
        branch = _field(payload, "pull_request", "head", "ref")
    elif event == "push":
        ref = payload.get("ref")
        branch = (
            ref.removeprefix("refs/heads/")
            if isinstance(ref, str) and ref.startswith("refs/heads/")
            else None
        )
    elif event == "check_suite":
        branch = _field(payload, "check_suite", "head_branch")
    else:
        return None
    return branch if isinstance(branch, str) else None


def _issue_named(event: str | None, payload: dict[str, Any]) -> str | None:
    """The issue number an issue or issue comment delivery is about, as a ticket's
    `external_key`, or None."""
    issue = payload.get("issue") if event in _ISSUE_EVENTS else None
    # A comment on a pull request arrives as an issue_comment on the PR's own number.
    if isinstance(issue, dict) and "pull_request" not in issue:
        number = issue.get("number")
        return str(number) if type(number) is int else None
    return None


def _as_written(grammar: KeyGrammar, key: str | None) -> str | None:
    """`key` when it is spelt as the tracker writes its keys, else None. The ticket lookup
    matches a key exactly and admission refuses any other spelling, so another one names
    nothing."""
    if key is None or len(key) > KEY_MAX_CHARS or _postgres_refuses(key):
        return None
    return key if grammar.parse(key) == key else None


def _branch_key(tracker_kind: str, branch: str | None) -> str | None:
    """The ticket a branch names in the project's tracker's grammar (`<prefix>/<issue>-…` for an
    issue number). A tracker that is not installed reads no branch."""
    if branch is None:
        return None
    try:
        grammar = key_grammar(tracker_kind)
    except UnknownHost:
        return None
    return _as_written(grammar, grammar.in_branch(branch))


def _may_admit(event: str | None, payload: dict[str, Any]) -> bool:
    return payload.get("action") in _ADMITTING_ACTIONS.get(event or "", frozenset())


def _facts(event: str | None, payload: dict[str, Any]) -> dict[str, Any]:
    """What the audit row says about a delivery, beyond its event: GitHub's metadata only."""

    def text(*path: str) -> str | None:
        value = _field(payload, *path)
        return value[:_FACT_MAX] if isinstance(value, str) and value else None

    issue = payload.get("issue")
    on_pull_request = isinstance(issue, dict) and "pull_request" in issue
    number = _field(payload, "pull_request", "number") or _field(payload, "issue", "number")
    merged = _field(payload, "pull_request", "merged")
    facts: dict[str, Any] = {
        "action": text("action"),
        "sender": text("sender", "login"),
        "number": number if type(number) is int else None,
        "on_pull_request": True if on_pull_request else None,
        "branch": (_branch(event, payload) or "")[:_FACT_MAX] or None,
        "merged": True if merged is True and payload.get("action") == "closed" else None,
        "label": text("label", "name"),
        "review_state": text("review", "state"),
        "conclusion": text("check_suite", "conclusion"),
    }
    return {key: value for key, value in facts.items() if value is not None}


def _postgres_refuses(text: str) -> bool:
    """A database error would be a 500 for an input read before any signature."""
    return "\x00" in text or any("\ud800" <= char <= "\udfff" for char in text)


def _repo_full_name(payload: dict[str, Any]) -> str | None:
    """The repository the delivery comes from; the project is found from it."""
    repository = payload.get("repository")
    if not isinstance(repository, dict):
        return None
    full_name = repository.get("full_name")
    if not isinstance(full_name, str):
        return None
    if _postgres_refuses(full_name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="repository.full_name is not a name"
        )
    return full_name


def _too_large() -> HTTPException:
    return HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="payload too large")


async def _body(request: Request) -> bytes:
    try:
        return await capped_body(request, MAX_BODY_BYTES)
    except BodyTooLarge:
        raise _too_large() from None


def _has(secret: SecretStr | None) -> bool:
    return secret is not None and bool(secret.get_secret_value())


def _verifies(secret: SecretStr | None, body: bytes, signature: str | None) -> bool:
    """False for an unset or empty secret, which verifies nothing."""
    if secret is None or not secret.get_secret_value():
        return False
    try:
        _verify(secret.get_secret_value(), body, signature)
    except HTTPException:
        return False
    return True


async def _stamp(
    session: SessionDep,
    column: InstrumentedAttribute[datetime | None],
    project_ids: Collection[int],
) -> None:
    """Overwrite the column on each project's existing ticket source; a project with none has
    nowhere to show it, and a delivery never creates one. A failure stamp younger than
    `FAILED_STAMP_GAP` is kept."""
    if not project_ids:
        return
    now = datetime.now(UTC)
    statement = update(TicketSource).where(TicketSource.project_id.in_(project_ids))
    if column is TicketSource.webhook_failed_at or column is TicketSource.tracker_webhook_failed_at:
        statement = statement.where(or_(column.is_(None), column < now - FAILED_STAMP_GAP))
    await session.execute(statement.values({column.key: now}))


def _no_verified(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


@router.post("/github/projects/{project_id}", status_code=status.HTTP_202_ACCEPTED)
async def github_project_webhook(
    project_id: int,
    request: Request,
    session: SessionDep,
    x_hub_signature_256: Annotated[str | None, Header()] = None,
    x_github_event: Annotated[str | None, Header()] = None,
    x_github_delivery: Annotated[str | None, Header()] = None,
) -> Response:
    """A token-mode project's own URL: the signature is checked against that project's secret
    before the payload is parsed."""
    project = await session.get(Project, project_id)
    try:
        connection = (
            await connection_for_project(session, project, with_webhook_secret=True)
            if project is not None
            else None
        )
    except HostLookupFailed as exc:
        log.warning("webhook for project %s: its GitHub host did not resolve: %s", project_id, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Try the delivery again."
        ) from exc
    if connection is None or not _has(connection.webhook_secret):
        raise _no_verified("bad webhook signature")

    body = await _body(request)
    # Signature first: unverified input may touch only the failed-delivery stamp.
    if not _verifies(connection.webhook_secret, body, x_hub_signature_256):
        await _stamp(session, TicketSource.webhook_failed_at, [project_id])
        await session.commit()
        raise _no_verified("bad webhook signature")
    await _stamp(session, TicketSource.webhook_verified_at, [project_id])
    return await _deliver(session, body, x_github_event, x_github_delivery, {project_id})


#: What the receiver writes on a tracker delivery's row itself, and `append`'s own parameters:
#: a tracker's facts never take one.
_RECEIVER_FIELDS: Final = frozenset(
    {"session", "type", "project_id", "ticket_id", "step_run_id", "tracker", "woke"}
)


def _tracker_webhook(kind: str) -> tuple[TrackerWebhook, KeyGrammar, str] | None:
    entry = registered_trackers().get(kind)
    if entry is None or entry.webhook is None or entry.webhook_credential is None:
        return None
    return entry.webhook, entry.keys, entry.webhook_credential


def _tracker_verifies(
    webhook: TrackerWebhook,
    request: Request,
    body: bytes,
    secret: SecretStr,
    kind: str,
    project_id: int,
) -> bool:
    """A verifier that raises against its contract has verified nothing. Only the exception's
    type is logged: its text may quote the secret or the sender's body."""
    try:
        return webhook.verify(request.headers, body, secret.get_secret_value())
    except Exception as exc:
        log.warning(
            "webhook for project %s: the %s tracker's verify raised %s",
            project_id,
            kind,
            type(exc).__name__,
        )
        return False


@router.post("/trackers/{kind}/projects/{project_id}", status_code=status.HTTP_202_ACCEPTED)
async def tracker_project_webhook(
    kind: str, project_id: int, request: Request, session: SessionDep
) -> Response:
    """A tracker's own URL for one project: its registration checks the delivery against the
    project's stored webhook credential before the payload is read. Never against the secret the
    ticket source names: that is an ordinary project secret, which a run can hold."""
    source = (
        await session.execute(select(TicketSource).where(TicketSource.project_id == project_id))
    ).scalar_one_or_none()
    registered = _tracker_webhook(kind)
    if source is None or source.kind != kind or registered is None:
        raise _no_verified("bad webhook signature")
    webhook, keys, credential = registered
    try:
        secret = await store.get(session, project_id, credential)
    except DecryptionError:
        # None from here on: a secret that cannot be decrypted is one that failed, as an `app`
        # secret is on the App's URL.
        log.warning("webhook for project %s: its secret cannot be decrypted", project_id)
        secret = None
    else:
        if not _has(secret):
            raise _no_verified("bad webhook signature")

    body = await _body(request)
    # Signature first: unverified input may touch only the failed-delivery stamp.
    if secret is None or not _tracker_verifies(webhook, request, body, secret, kind, project_id):
        await _stamp(session, TicketSource.tracker_webhook_failed_at, [project_id])
        await session.commit()
        raise _no_verified("bad webhook signature")
    await _stamp(session, TicketSource.tracker_webhook_verified_at, [project_id])

    wake = webhook.read(request.headers, body)
    key = _as_written(keys, wake.key)
    ticket_id = await _open_ticket(session, project_id, key) if key is not None else None
    wakes = _Wakes()
    woke = wakes.add(project_id, ticket_id, key if wake.may_admit else None)
    facts: dict[str, Any] = {
        name: fact for name, fact in wake.facts.items() if name not in _RECEIVER_FIELDS
    }
    await append(
        session,
        type=EventType.WEBHOOK_RECEIVED,
        project_id=project_id,
        ticket_id=ticket_id,
        tracker=kind,
        woke=woke,
        **facts,
    )
    await wakes.send(session)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/github/apps/{app_id}", status_code=status.HTTP_202_ACCEPTED)
async def github_app_webhook(
    app_id: str,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    app_owner: AppOwnerDep,
    x_hub_signature_256: Annotated[str | None, Header()] = None,
    x_github_event: Annotated[str | None, Header()] = None,
    x_github_delivery: Annotated[str | None, Header()] = None,
    x_github_enterprise_host: Annotated[str | None, Header()] = None,
) -> Response:
    """An App's one URL, shared by every project that uses it. The payload and the server's
    host header are read only to pick which projects might own the delivery; each `app`
    candidate's own secret decides, so two projects on one App never see each other's
    deliveries. On the deployment's own App its secret speaks for GitHub, and the proved
    repository picks the `factorial` projects."""
    if _postgres_refuses(app_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="app_id is not an App ID"
        )
    body = await _body(request)
    payload = _payload(body)
    repo = _repo_full_name(payload)
    names_no_repo = _names_no_repository(x_github_event)
    if repo is None and not names_no_repo:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="payload has no repository.full_name"
        )

    app = settings.github_app
    on_github = _effective_host(x_github_enterprise_host) == github_host(None).git_host
    deployments_url = app.configured and app_id == app.app_id and on_github
    # Only with no host header at all: github.com sends none.
    from_github = (
        deployments_url
        and not (x_github_enterprise_host or "").strip()
        and _verifies(app.webhook_secret, body, x_hub_signature_256)
    )
    candidates = await _app_projects(session, app_id, x_github_enterprise_host)
    if not names_no_repo and repo is not None:
        on_repo = {row[0] for row in await _projects_for_repo(session, repo)}
        candidates = {pid: own for pid, own in candidates.items() if pid in on_repo}

    verified: set[int] = set()
    failed: set[int] = set()
    unread = False
    for project_id in candidates:
        try:
            secret = await store.get(session, project_id, WEBHOOK_SECRET)
        except DecryptionError:
            log.warning("webhook for project %s: its secret cannot be decrypted", project_id)
            failed.add(project_id)
            continue
        if _has(secret):
            (verified if _verifies(secret, body, x_hub_signature_256) else failed).add(project_id)
    if on_github and app_owner is not None and webhook_names_deployment_app(app_id, app):
        # Asked of GitHub only once a signature has verified. Unread, it is nobody's, and no
        # project is blamed for a secret it may be right not to hold.
        owner = app_owner.known or (
            await app_owner.read() if verified or from_github else None
        )
        unread = owner is None and bool(verified)
        about = None if names_no_repo else repo
        outside = {
            pid
            for pid, own in candidates.items()
            if (about or own).partition("/")[0].lower() != owner
        }
        verified -= outside
        failed -= outside
        if owner is not None:
            candidates = {pid: own for pid, own in candidates.items() if pid not in outside}
    if from_github and not names_no_repo and repo is not None:
        verified |= await _proving_projects(session, repo, _field(payload, "repository", "id"))
    await _stamp(session, TicketSource.webhook_verified_at, verified)
    await _stamp(session, TicketSource.webhook_failed_at, failed)
    if (candidates or deployments_url) and not (verified or from_github):
        await session.commit()
        if unread:
            # The signature held; only GitHub's answer about the App is missing, so GitHub
            # retries a 503 and the delivery is not lost.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="the GitHub App's owner could not be read; try again",
            )
        if deployments_url:
            _log_unverified()
        raise _no_verified("bad webhook signature")
    return await _deliver(session, body, x_github_event, x_github_delivery, verified)


#: `time.monotonic` of the last `_log_unverified` line.
_unverified_logged: float | None = None


def _log_unverified() -> None:
    """A wrong deployment secret would otherwise show nowhere. Anyone can POST here, so one line
    a gap, with nothing of the sender's in it."""
    global _unverified_logged
    now = time.monotonic()
    if _unverified_logged is None or now - _unverified_logged >= FAILED_STAMP_GAP.total_seconds():
        _unverified_logged = now
        log.warning("a delivery to the deployment's GitHub App did not verify")


def _effective_host(enterprise_host: str | None) -> str:
    return (enterprise_host or "").strip().lower() or github_host(None).git_host


async def _app_projects(
    session: SessionDep, app_id: str, enterprise_host: str | None
) -> dict[int, str]:
    """Each project on the App, with its repository. An App ID is unique only within one GitHub
    server, so a project on another server is no candidate. GitHub Enterprise Server names itself
    in a header; github.com sends none."""
    host = _effective_host(enterprise_host)
    github = Project.settings["github"]
    rows = await session.execute(
        select(Project.id, Project.github_repo, Project.settings)
        .where(github["mode"].as_string() == "app", github["app_id"].as_string() == app_id)
        .order_by(Project.id)
    )
    return {
        int(pid): repo
        for pid, repo, settings in rows
        if github_host(settings).git_host.lower() == host
    }


async def _proving_projects(session: SessionDep, repo: str, repo_id: object) -> set[int]:
    """The `factorial` projects this repository feeds. By ID as well as name: a repository
    deleted and made again, or moved away and its name taken, is not the one proved."""
    if type(repo_id) is not int:
        return set()
    on_repo = [row[0] for row in await _projects_for_repo(session, repo)]
    rows = await session.execute(
        select(Project).where(
            Project.id.in_(on_repo), Project.settings["github"]["mode"].as_string() == "factorial"
        )
    )
    return {
        project.id
        for project in rows.scalars()
        if (await proved_repositories(session, project)).get(repo.lower()) == repo_id
    }


async def _deliver(
    session: SessionDep,
    body: bytes,
    event: str | None,
    delivery: str | None,
    verified: Collection[int],
) -> Response:
    """Record a verified delivery against the projects that verified it and wake the worker."""
    if _names_no_repository(event):
        await session.commit()
        return Response(status_code=status.HTTP_202_ACCEPTED)

    payload = _payload(body)
    repo = _repo_full_name(payload)
    if repo is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="payload has no repository.full_name"
        )

    projects = [row for row in await _projects_for_repo(session, repo) if row[0] in verified]
    if not projects:
        # Verified, but for a repo no project reacts to. Not an error worth alarming on.
        await session.commit()
        return Response(status_code=status.HTTP_202_ACCEPTED)

    issue = _issue_named(event, payload)
    issue_event = event in _ISSUE_EVENTS
    branch = _branch(event, payload)
    facts = _facts(event, payload)
    wakes = _Wakes()
    for project_id, intake_matches, artifacts_match, tracker_kind in projects:
        # An issue's number is a ticket's only in the repo its issues come from, and only when
        # its tracker is that code host; a branch's only in the repo its PRs live in. The other
        # repo's #7 is a different issue.
        if issue_event:
            key = issue if intake_matches and is_code_host(tracker_kind) else None
        else:
            key = _branch_key(tracker_kind, branch) if artifacts_match else None
        ticket_id = await _open_ticket(session, project_id, key) if key is not None else None
        admits = issue_event and _may_admit(event, payload)
        woke = wakes.add(project_id, ticket_id, key if admits else None)
        await append(
            session,
            type=EventType.WEBHOOK_RECEIVED,
            project_id=project_id,
            # Which ticket the delivery woke, if any; the ticket itself is read, never touched.
            ticket_id=ticket_id,
            repo=repo,
            github_event=event,
            delivery=delivery,
            woke=woke,
            **facts,
        )
    await wakes.send(session, repo)
    return Response(status_code=status.HTTP_202_ACCEPTED)


class _Wakes:
    """What one delivery wakes, sent together once every project has recorded it."""

    def __init__(self) -> None:
        self.tickets: list[int] = []
        self.admissions: list[tuple[int, str]] = []
        self.fleet_project: int | None = None

    def add(self, project_id: int, ticket_id: int | None, admit: str | None) -> str:
        """`admit` is the key of the ticket the delivery is about in this project's tracker,
        when its action can make that ticket admissible."""
        if ticket_id is not None:
            self.tickets.append(ticket_id)
            return "ticket"
        if admit is not None:
            # No open ticket: a new issue, a done ticket's, or one still waiting on its entry
            # rule. Only admission can act on it, and a fleet pass would wait out its gap.
            self.admissions.append((project_id, admit))
            return "admission"
        if self.fleet_project is None:
            self.fleet_project = project_id
        return "project"

    async def send(self, session: SessionDep, repo: str | None = None) -> None:
        # Committed here rather than by the request scope, so the NOTIFY has left before the
        # 202 does. One fleet pass reconciles every project.
        for ticket_id in self.tickets:
            await wake_ticket(session, ticket_id)
        for project_id, issue in self.admissions:
            await wake_admission(session, project_id=project_id, issue=issue)
        if self.fleet_project is not None:
            await wake_fleet(session, project_id=self.fleet_project, repo=repo)
        await session.commit()


async def _open_ticket(session: SessionDep, project_id: int, key: str) -> int | None:
    """The project's ticket for this issue, unless it is done: a done ticket is never polled."""
    row = (
        await session.execute(
            select(Ticket.id).where(
                Ticket.project_id == project_id,
                Ticket.external_key == key,
                Ticket.status != TicketStatus.DONE,
            )
        )
    ).first()
    return int(row[0]) if row is not None else None


class _OnRepo(NamedTuple):
    project_id: int
    intake_matches: bool
    artifacts_match: bool
    #: Whose grammar reads the ticket key out of a branch.
    tracker_kind: str


async def _projects_for_repo(session: SessionDep, repo: str) -> list[_OnRepo]:
    """Every project the repo feeds.

    Intake and artifacts can be different repos (data-model.md), and nothing stops two projects
    naming one repo. GitHub owner and repo names are case-insensitive, and the stored name is
    whatever was typed.
    """
    wanted = repo.lower()
    intake = func.lower(intake_column())
    artifacts = func.lower(Project.github_repo)
    rows = await session.execute(
        select(Project, TicketSource.kind, intake == wanted, artifacts == wanted)
        .outerjoin(TicketSource, TicketSource.project_id == Project.id)
        .where(or_(intake == wanted, artifacts == wanted))
        .order_by(Project.id)
    )
    return [
        _OnRepo(project.id, bool(intake_ok), bool(artifacts_ok), tracker_kind_of(project, kind))
        for project, kind, intake_ok, artifacts_ok in rows
    ]


@router.post("/gitlab", status_code=status.HTTP_202_ACCEPTED)
async def gitlab_webhook(
    request: Request,
    session: SessionDep,
    x_gitlab_token: Annotated[str | None, Header()] = None,
    x_gitlab_event: Annotated[str | None, Header()] = None,
) -> Response:
    """Wake-up only. Polling remains authoritative, same contract as the GitHub routes. One URL
    serves every GitLab project, and projects in different organizations may name one repo, so
    each candidate's own secret decides whether the delivery is its."""
    body = await _body(request)
    payload = _payload(body)
    repo = _gitlab_path(payload)
    if repo is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="payload has no project.path_with_namespace",
        )

    candidates = await _gitlab_projects(session, repo)
    if not candidates:
        return Response(status_code=status.HTTP_202_ACCEPTED)

    if not x_gitlab_token:
        raise _no_verified("missing X-Gitlab-Token")

    from orchestrator.gitlab.project_client import webhook_secret_for

    verified: list[tuple[Project, str]] = []
    for project, tracker_kind in candidates:
        secret = await webhook_secret_for(session, project)
        if secret and hmac.compare_digest(x_gitlab_token.encode(), secret.encode()):
            verified.append((project, tracker_kind))
    if not verified:
        raise _no_verified("bad X-Gitlab-Token")

    issue = _gitlab_issue(payload)
    branch = _gitlab_branch(payload)
    may_admit = _gitlab_may_admit(payload)
    facts = _gitlab_facts(payload)
    wakes = _Wakes()
    for project, tracker_kind in verified:
        # GitLab's issues are tickets only of a project whose tracker GitLab is, and a branch
        # names a ticket only in the repo its merge requests live in.
        own_issues = is_code_host(tracker_kind)
        key = issue if own_issues else None
        if key is None and project.github_repo.lower() == repo.lower():
            key = _branch_key(tracker_kind, branch)
        ticket_id = await _open_ticket(session, project.id, key) if key is not None else None
        await append(
            session,
            type=EventType.WEBHOOK_RECEIVED,
            project_id=project.id,
            ticket_id=ticket_id,
            repo=repo,
            gitlab_event=x_gitlab_event,
            woke=wakes.add(project.id, ticket_id, issue if own_issues and may_admit else None),
            **facts,
        )
    await wakes.send(session, repo)
    return Response(status_code=status.HTTP_202_ACCEPTED)


def _gitlab_issue(payload: dict[str, Any]) -> str | None:
    """The iid of the issue an issue event or a comment on an issue is about, as a ticket's
    `external_key`, or None."""
    kind = payload.get("object_kind")
    if kind == "issue":
        iid = _field(payload, "object_attributes", "iid")
    elif kind == "note" and _field(payload, "object_attributes", "noteable_type") == "Issue":
        iid = _field(payload, "issue", "iid")
    else:
        return None
    return str(iid) if type(iid) is int else None


def _gitlab_branch(payload: dict[str, Any]) -> str | None:
    """`_branch` for GitLab: a merge request's source branch, for the request itself, a comment
    on it or its pipeline; else the branch pushed to or built. A merge request's own pipeline
    runs on `refs/merge-requests/<n>/head`, which names no branch."""
    kind = payload.get("object_kind")
    branch: Any = None
    if kind == "merge_request":
        branch = _field(payload, "object_attributes", "source_branch")
    elif kind in ("note", "pipeline"):
        branch = _field(payload, "merge_request", "source_branch")
        built = _field(payload, "object_attributes") if kind == "pipeline" else None
        if branch is None and isinstance(built, dict) and not built.get("tag"):
            ref = built.get("ref")
            branch = ref if isinstance(ref, str) and not ref.startswith("refs/") else None
    elif kind == "push":
        ref = payload.get("ref")
        if isinstance(ref, str) and ref.startswith("refs/heads/"):
            branch = ref.removeprefix("refs/heads/")
    return branch if isinstance(branch, str) else None


def _gitlab_facts(payload: dict[str, Any]) -> dict[str, Any]:
    """`_facts` for GitLab, under the same keys wherever GitLab says the same thing. A label
    change arrives as the whole list before and after, so the row keeps the difference."""

    def text(*path: str) -> str | None:
        value = _field(payload, *path)
        return value[:_FACT_MAX] if isinstance(value, str) and value else None

    def labels(side: str) -> list[str]:
        rows = _field(payload, "changes", "labels", side)
        return [
            row["title"][:_FACT_MAX]
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and isinstance(row.get("title"), str)
        ]

    kind = payload.get("object_kind")
    on_merge_request = (
        kind == "note" and _field(payload, "object_attributes", "noteable_type") == "MergeRequest"
    )
    number: Any = None
    if kind in ("issue", "merge_request"):
        number = _field(payload, "object_attributes", "iid")
    elif kind == "note":
        number = _field(payload, "merge_request" if on_merge_request else "issue", "iid")
    before, after = labels("previous"), labels("current")
    facts: dict[str, Any] = {
        "action": text("object_attributes", "action"),
        "sender": text("user", "username") or text("user_username"),
        "number": number if type(number) is int else None,
        "on_pull_request": True if on_merge_request else None,
        "branch": (_gitlab_branch(payload) or "")[:_FACT_MAX] or None,
        "labels_added": [name for name in after if name not in before][:_LABELS_MAX] or None,
        "labels_removed": [name for name in before if name not in after][:_LABELS_MAX] or None,
        "conclusion": text("object_attributes", "status") if kind == "pipeline" else None,
    }
    return {key: value for key, value in facts.items() if value is not None}


def _gitlab_may_admit(payload: dict[str, Any]) -> bool:
    """`_may_admit` for GitLab: an issue opened, reopened or updated, or a note on one."""
    action = _field(payload, "object_attributes", "action")
    if payload.get("object_kind") == "issue":
        return action in ("open", "reopen", "update")
    return action in (None, "create", "update")


def _gitlab_path(payload: dict[str, Any]) -> str | None:
    project = payload.get("project")
    if isinstance(project, dict):
        path = project.get("path_with_namespace")
        if isinstance(path, str):
            return path
    return None


async def _gitlab_projects(session: SessionDep, repo: str) -> list[tuple[Project, str]]:
    """Every project whose code host is GitLab that `repo` feeds, with its tracker's kind: by its
    ticket source when GitLab is its tracker too, else by the repo its code lives in."""
    rows = await session.execute(
        select(Project, TicketSource.kind, TicketSource.external_ref)
        .join(TicketSource, TicketSource.project_id == Project.id)
        .where(
            or_(
                TicketSource.external_ref == repo,
                func.lower(Project.github_repo) == repo.lower(),
            )
        )
        .order_by(Project.id)
    )
    found: list[tuple[Project, str]] = []
    for project, kind, ref in rows:
        if forge_kind_for(project, kind) != "gitlab":
            continue
        if ref == repo if is_code_host(kind) else project.github_repo.lower() == repo.lower():
            found.append((project, kind))
    return found
