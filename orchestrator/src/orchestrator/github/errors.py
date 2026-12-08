"""The GitHub adapter's refusals: why a connection, an App credential or a minted token cannot
be used, and GitHub's own words for a refused call."""

from __future__ import annotations

from githubkit.exception import RequestFailed

__all__ = [
    "AppCredentialError",
    "AppNotInstalled",
    "ConnectionRefused",
    "NotTheAppOwners",
    "RepositoryNotProven",
    "TokenScopeNotGranted",
    "refusal_reason",
    "split_repo",
]


def split_repo(repo: str) -> tuple[str, str]:
    """`"owner/name"` → `("owner", "name")`. The repo string is `project.github_repo`."""
    owner, _, name = repo.partition("/")
    if not owner or not name:
        raise ValueError(f"repo must be 'owner/name', got {repo!r}")
    return owner, name


def refusal_reason(exc: RequestFailed) -> str:
    """GitHub's own words for a refusal, read out of the response body.

    `str(exc)` is httpx's generic "Request failed" and the repr names only the status, so every
    422 read identically and told the operator nothing about which call refused or why.
    """
    fallback = f"HTTP {exc.response.status_code}"
    try:
        body = exc.response.json()
    except Exception:  # a refusal with no JSON body still has to produce a message
        return fallback
    if not isinstance(body, dict):
        return fallback
    parts = [str(body.get("message") or fallback)]
    errors = body.get("errors")
    if isinstance(errors, list):
        parts += [
            str(detail)
            for item in errors
            if isinstance(item, dict) and (detail := item.get("message") or item.get("code"))
        ]
    return "; ".join(parts)


class AppCredentialError(RuntimeError):
    """The App credentials cannot mint a token, and no retry will change that.

    A present-but-wrong App credential passes `_require_app` (the connection is complete) and
    fails later, on the mint call, where githubkit reports every failure as one exception family —
    read as retryable, the orchestrator would spin at attempt 1 forever. Two faults, each with its
    own evidence; the exception class alone is never enough.

    1. The key will not sign. githubkit wraps every non-timeout exception out of `client.send`
       into `RequestError`, so a PyJWT failure and a dropped TCP connection arrive as the same
       class. The discriminator is `__cause__`: a garbage PEM yields a PyJWT `InvalidKeyError`
       cause, a network fault an `httpx.HTTPError` one.
    2. The key signs and GitHub rejects it. A valid PEM belonging to a different App gets a 401; a
       wrong installation id gets a 404. Both arrive as `RequestFailed` (a
       `RequestError` subclass) with `__cause__` None, so the evidence is the HTTP status on the
       mint route. Both are deterministic — the next tick signs the identical JWT and is refused
       identically.

    Deliberately NOT classified, because escalating it would misdirect the fix: 403 on that route
    (a suspended installation or an org policy — an operator fixes it in GitHub's UI, not in the
    connection; the deployment's own App says when it is suspended, and that is held), 5xx and
    timeouts (ordinary transient failure), and any failure on a route that
    is not the installation access-tokens endpoint.

    A `RuntimeError` subclass because `_PERMANENT_CONFIG_ERRORS` already carries bare
    `RuntimeError` for this family, so no failure boundary needs changing.
    """


class ConnectionRefused(AppCredentialError):
    """GitHub refuses the project's connection, not the ticket: the worker holds the ticket
    instead of counting it toward quarantine, and it resumes once the connection works again."""


class AppNotInstalled(AppCredentialError):
    """The App has no installation on `owner`."""

    def __init__(self, app_id: str, owner: str) -> None:
        super().__init__(f"the GitHub App {app_id} is not installed on {owner}")
        self.owner = owner


class NotTheAppOwners(AppNotInstalled, ConnectionRefused):
    """A project's own connection holds the deployment's App, whose key reaches every customer,
    and `repo` is not on the account that owns the App."""

    def __init__(self, repo: str, owner: str) -> None:
        RuntimeError.__init__(
            self,
            f"{repo} is not on {owner}, which owns this deployment's GitHub App. A project that "
            "holds the App's own key reaches that account alone. Choose the Factorial GitHub App "
            "on Git source",
        )
        self.owner = split_repo(repo)[0]


class RepositoryNotProven(ConnectionRefused):
    """The deployment's App may not act on this repository for this project."""

    def __init__(self, why: str) -> None:
        super().__init__(f"{why}. Choose the repository again on Git source.")


class TokenScopeNotGranted(RuntimeError):
    """GitHub minted a token that is not the one the run asked for — failed, never degraded.

    Raised by `mint_run_token` when the reply's `permissions` block does not MATCH the request, in
    either direction (`check_granted`). Both are 201s carrying a perfectly usable token:

    * too narrow — an App missing a scope simply gets a token without it (documented behaviour),
      and the run dies deep inside a container on a 403 nobody can attribute;
    * too wide — the agent holds authority the project's ceiling never granted, and nothing
      downstream would notice. A ceiling that can be exceeded without stopping the run is not a
      ceiling, so this is a failure rather than a warning.
    """
