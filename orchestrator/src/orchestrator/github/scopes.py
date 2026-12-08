"""What a GitHub token is asked for and what GitHub granted: the permission profiles, and the
granted-equals-requested check every mint passes (design.md §7.1, S7)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

from githubkit_schemas.latest.types import AppPermissionsType
from pydantic import BaseModel

from orchestrator.github.errors import RepositoryNotProven

__all__ = [
    "APP_PERMISSIONS",
    "MAX_TOKEN_REPOS",
    "PERMISSION_LEVEL_RANK",
    "READ_PERMISSIONS",
    "check_granted",
    "check_repositories",
    "format_scopes",
    "granted_permissions",
    "parse_expiry",
]


# The orchestrator's own installation profile, and the default profile for an agent run: what a
# manifest with no `permissions:` key requests, and what an unset `permission_ceiling` permits
# (design.md §7.1 item 5; `factorial/permission_policy.py`). A manifest may request less — S7
# threads the request through `mint_run_token` as an argument.
#
# `workflows: write` is NEVER requested (design.md §7.2): agents push branches to the *same*
# repository and `ci_green` is a postcondition, so CI runs agent-authored code with repository
# secrets before any human sees it. Write access to `.github/workflows/` would turn an injected
# ticket body into arbitrary code execution in CI, upstream of the human gate every other
# guarantee rests on. Do not add it, and do not add deploy-class permissions either until the App
# Runtime phase (§7.1.4).
#
# `checks: read` is what makes `ci_green` observable at all: check-run reads ride the
# orchestrator's own installation token, and an installation access token carries only what the
# mint REQUESTS — granting `checks` in GitHub's UI does nothing on its own, so without this entry
# every check-run read 403s and `ci_green` can never hold. Keeping one shared profile (design.md
# §7.1) means the agents' default request widens with it, by one read-only scope; weigh that
# against forking a second profile before narrowing it. Requesting `read` against an installation
# granting `write` is correct, not a mismatch: GitHub caps the minted token at the request, and
# `check_granted` compares the reply against that request.
APP_PERMISSIONS: Final[AppPermissionsType] = {
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "metadata": "read",
    "checks": "read",
}

#: How the two permission levels order, in the one place both layers read it from:
#: `factorial.permission_policy` compares a *request* against an operator ceiling, `check_granted`
#: below compares the same request against what GitHub handed back. Two tables would be two
#: chances to disagree about where `write` sits relative to `read`.
PERMISSION_LEVEL_RANK: Final[Mapping[str, int]] = {"read": 1, "write": 2}

#: The one scope GitHub attaches to an installation token nobody asked for, and therefore the one
#: unrequested grant `check_granted` tolerates. A pair, not a bare name: `metadata: write` was
#: never implicit and is a real violation. Another implicit grant gets added here by hand, with a
#: design.md §7.1 item 6 note.
_IMPLICIT_GRANT: Final[tuple[str, str]] = ("metadata", "read")

#: The assistant's token (design.md §7.18): every scope its tools read, none of them at `write`.
#: No chat tool writes to GitHub; a proposal's write runs in the API, on the App's own token.
READ_PERMISSIONS: Final[Mapping[str, str]] = {
    "contents": "read",
    "issues": "read",
    "pull_requests": "read",
    "checks": "read",
    "metadata": "read",
}
#: GitHub's cap on `repositories` in one mint.
MAX_TOKEN_REPOS: Final = 500


def check_granted(requested: Mapping[str, str], granted: Mapping[str, str]) -> list[str]:
    """Every way the token GitHub minted differs from the one that was asked for. Empty == ok.

    Two-directional, unlike `permission_policy.check_permissions`, which treats a ceiling wider
    than the request as fine: a token wider than the request is what S7 exists to prevent. A
    project capped at `contents: read` must not end up holding a `contents: write` token because
    the App's installation happened to have one — nothing downstream would notice, and the ceiling
    would have bought nothing. So the granted set must EQUAL the requested set, and three kinds of
    violation are all collected and named:

    * a requested scope missing, or granted below the level asked for — the run cannot do its job;
    * a requested scope granted ABOVE the level asked for — the run can do more than the ceiling
      allowed;
    * a granted scope NAME nobody requested — same reason, and `metadata: write` counts.

    One carve-out: `metadata: read`, which GitHub attaches to every installation token whether or
    not it was asked for. Another implicit grant gets added here deliberately, with a note in
    design.md §7.1 item 6 — never by widening this to "extras are fine".

    Pure: the caller owns the exception and the logging, so the comparison is testable against a
    hand-written response with no App, no network and no key.
    """
    problems: list[str] = []
    for scope, level in sorted(requested.items()):
        actual = granted.get(scope)
        if actual is None:
            problems.append(f"{scope}: requested {level}, not granted at all")
            continue
        # Total lookups, failing closed in both directions: an unrecognized level ranks 0 when it
        # stands for what was granted (covers nothing) and 3 when it stands for what was requested
        # (nothing covers it), so an unknown level can never compare as an exact match.
        granted_rank = PERMISSION_LEVEL_RANK.get(actual, 0)
        wanted_rank = PERMISSION_LEVEL_RANK.get(level, 3)
        if granted_rank < wanted_rank:
            problems.append(f"{scope}: requested {level}, granted only {actual}")
        elif granted_rank > wanted_rank:
            problems.append(f"{scope}: requested {level}, granted {actual} (more than requested)")
    for scope, level in sorted(granted.items()):
        if scope in requested or (scope, level) == _IMPLICIT_GRANT:
            continue
        problems.append(f"{scope}: granted {level}, never requested")
    return problems


def granted_permissions(granted: Any) -> dict[str, str]:
    """The scope → level map out of an `InstallationToken.permissions` field.

    That field is typed `Missing[AppPermissions]`, and all three union members are reachable: the
    model itself (optional fields defaulting to `UNSET`), githubkit's `UNSET` sentinel when the
    reply carried no `permissions` key, and `None` when it carried `"permissions": null` —
    githubkit models every optional property as nullable, so a null is parsed, not rejected. The
    `isinstance(granted, BaseModel)` guard covers the last two, both yielding `{}`; inside the
    model, `isinstance(level, str)` separates a real level from the per-field `UNSET` enum member
    and from a scope-level null.

    An empty map is never a pass: `check_granted` then names every requested scope as ungranted
    and the mint fails — no token facts arrived, so nothing about the token was verified.
    """
    if not isinstance(granted, BaseModel):
        return {}
    return {scope: level for scope, level in granted.model_dump().items() if isinstance(level, str)}


def check_repositories(requested: Mapping[str, int], granted: object) -> None:
    """The repositories a shared App's token covers must be the proven ones, by ID and by name: a
    repository renamed, or its name taken by a new one, is held until a person chooses again."""
    found = (
        {str(repo.full_name).lower(): int(repo.id) for repo in granted}
        if isinstance(granted, list)
        else {}
    )
    if found != dict(requested):
        raise RepositoryNotProven(
            f"GitHub's token does not cover exactly {', '.join(sorted(requested))}"
        )


def format_scopes(scopes: Mapping[str, str]) -> str:
    return ", ".join(f"{scope}:{level}" for scope, level in sorted(scopes.items())) or "(none)"


def parse_expiry(value: str) -> datetime:
    """GitHub returns `2026-08-19T12:00:00Z`; `fromisoformat` handles the `Z` on 3.11+."""
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
