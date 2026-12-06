"""Who a name in a process file is on the project's tracker.

Names in `roles:`, `assign:` and `approvers:` are code-host logins, as review authors and
mergers are. A tracker that is also the code host has the same users, so it needs no map. Any
other tracker reads `project.settings["tracker_users"]`, `{code-host login: tracker user}`, both
ways, and a name with no entry there matches nobody: matching the same spelling on the other host
would make a gate's approver whoever holds that name there.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final

__all__ = [
    "IDENTITY",
    "TRACKER_USERS_KEY",
    "People",
    "checked_tracker_users",
    "people_for",
]

TRACKER_USERS_KEY: Final = "tracker_users"


@dataclass(frozen=True, slots=True)
class People:
    #: Casefolded code-host login -> tracker user. Unread when `identity` is set.
    to_tracker: Mapping[str, str] = field(default_factory=dict)
    identity: bool = True

    def tracker_user(self, login: str) -> str | None:
        if self.identity:
            return login
        return self.to_tracker.get(login.casefold())

    def login(self, tracker_user: str) -> str | None:
        """The code-host login whose tracker user is exactly `tracker_user`; None for one that
        no login, or more than one, names."""
        if self.identity:
            return tracker_user
        found = [login for login, user in self.to_tracker.items() if user == tracker_user]
        return found[0] if len(found) == 1 else None

    def tracker_users(self, logins: Iterable[str]) -> tuple[str, ...]:
        """Each login's tracker user, in order, leaving out a login with none."""
        users = (self.tracker_user(login) for login in logins)
        return tuple(user for user in users if user is not None)


IDENTITY: Final = People()


def people_for(settings: object, *, code_host_tracker: bool) -> People:
    """A project's people. A stored map in the wrong shape is read for what it holds; the
    routes refuse to write one (`checked_tracker_users`)."""
    if code_host_tracker:
        return IDENTITY
    stored = settings.get(TRACKER_USERS_KEY) if isinstance(settings, dict) else None
    entries = stored.items() if isinstance(stored, dict) else ()
    return People(
        {
            login.casefold(): user
            for login, user in entries
            if isinstance(login, str) and isinstance(user, str) and login.strip() and user.strip()
        },
        identity=False,
    )


def checked_tracker_users(value: object) -> dict[str, str]:
    """`value` as a `tracker_users` map, or `ValueError` saying why it cannot be one: it is not
    a map of names to names, a name is blank, two entries spell one login, or two logins name
    one tracker user."""
    if not isinstance(value, dict) or not all(
        isinstance(login, str) and isinstance(user, str) for login, user in value.items()
    ):
        raise ValueError(f"project.settings.{TRACKER_USERS_KEY} must map logins to tracker users")
    if any(not login.strip() or not user.strip() for login, user in value.items()):
        raise ValueError(f"project.settings.{TRACKER_USERS_KEY} holds a blank name")
    logins: dict[str, str] = {}
    users: dict[str, str] = {}
    for login, user in value.items():
        if (other := logins.setdefault(login.casefold(), login)) != login:
            raise ValueError(f"{other} and {login} are one login")
        if (other := users.setdefault(user, login)) != login:
            raise ValueError(f"{other} and {login} both name the tracker user {user}")
    return dict(value)
