"""Which runtimes a project may name, and which hosts its E2B runs may reach (decision 25).

The repo's `process.yaml` selects a runtime; operator state in `project.settings` permits it,
the trust direction of the MCP allowlist (design.md §7.5). A runtime whose isolation is `e2b`
sends the repo's code to a third party, so it runs only when the project names it. Host runtimes
are not gated here, so permitting one E2B runtime never refuses a project's host lanes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Final

from orchestrator.adapters.people import TRACKER_USERS_KEY, checked_tracker_users
from orchestrator.db.models import EGRESS_HOST_PATTERN

__all__ = [
    "EGRESS_KEY",
    "EGRESS_NOTES_KEY",
    "EGRESS_NOTE_MAX",
    "RUNTIME_KEY",
    "SettingsInvalid",
    "egress_allowlist",
    "egress_covers",
    "egress_hosts",
    "runtime_permitted",
    "validate_settings",
    "without_stale_notes",
]

RUNTIME_KEY: Final = "runtime_allowlist"
EGRESS_KEY: Final = "egress_allowlist"
#: `{host: note}`: display text for the Egress hosts table. Never read by an egress decision.
EGRESS_NOTES_KEY: Final = "egress_notes"
EGRESS_NOTE_MAX: Final = 80
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")
_HOST: Final = re.compile(EGRESS_HOST_PATTERN)


class SettingsInvalid(ValueError):
    """A `project.settings` list is not the shape it must be."""


def _strings(settings: Mapping[str, object], key: str) -> list[str] | None:
    value = settings.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise SettingsInvalid(f"project.settings.{key} must be a list of strings")
    return list(value)


def runtime_permitted(settings: Mapping[str, object], slug: str, isolation: str) -> bool:
    """A runtime on the host always is; an E2B runtime only when the project lists it."""
    if isolation == "local_cli":
        return True  # never refused over a list that gates E2B runtimes only
    allowed = _strings(settings, RUNTIME_KEY)
    return allowed is not None and slug in allowed


def egress_hosts(hosts: Iterable[str], *, source: str) -> tuple[str, ...]:
    """`hosts` lowercased, or `SettingsInvalid` naming each entry that is not a host. Every
    operator list of egress hosts passes through here: the project's and the deployment's."""
    lowered = tuple(host.strip().lower() for host in hosts)
    bad = [host for host in lowered if not _HOST.fullmatch(host)]
    if bad:
        raise SettingsInvalid(f"{source} holds entries that are not hosts: {', '.join(bad)}")
    return lowered


def egress_allowlist(settings: Mapping[str, object]) -> tuple[str, ...]:
    """The extra hosts this project's E2B runs may reach — package registries, usually."""
    hosts = _strings(settings, EGRESS_KEY) or []
    return egress_hosts(hosts, source=f"project.settings.{EGRESS_KEY}")


def egress_covers(allowed: Iterable[str], host: str) -> bool:
    """Whether a run may reach `host`: listed exactly, or under a `*.` entry."""
    host = host.lower()
    return any(
        host == entry or (entry.startswith("*.") and host.endswith(entry[1:])) for entry in allowed
    )


def validate_settings(settings: Mapping[str, object]) -> None:
    """Refuse a settings write these lists would refuse at every spawn, or that names a code
    host other than GitHub or GitLab, or a GitHub or GitLab host or CA file the clients refuse,
    or a `tracker_users` map its own route would refuse, or a tracker's settings its own check
    would refuse."""
    # Deferred: `orchestrator.gitlab` imports this package through its config reader.
    from orchestrator.adapters.registry import registered_trackers
    from orchestrator.forge.hosts import HostRefused, check_project_github, check_project_gitlab

    if "forge" in settings and settings["forge"] not in ("github", "gitlab"):
        raise SettingsInvalid('project.settings.forge must be "github" or "gitlab".')
    if TRACKER_USERS_KEY in settings:
        try:
            checked_tracker_users(settings[TRACKER_USERS_KEY])
        except ValueError as exc:
            raise SettingsInvalid(str(exc)) from exc
    _strings(settings, RUNTIME_KEY)
    egress_allowlist(settings)
    _check_egress_notes(settings)
    try:
        check_project_gitlab(settings)
        check_project_github(settings)
    except HostRefused as exc:
        raise SettingsInvalid(str(exc)) from exc
    for entry in registered_trackers().values():
        if entry.settings is not None and entry.settings.key in settings:
            try:
                entry.settings.check(settings[entry.settings.key])
            except ValueError as exc:
                raise SettingsInvalid(str(exc)) from exc


def without_stale_notes(settings: dict[str, object]) -> dict[str, object]:
    """`settings` without the note of any host its egress list does not hold: a write that
    shortens the list is never refused over a note it left behind."""
    notes = settings.get(EGRESS_NOTES_KEY)
    if not isinstance(notes, dict):
        return settings
    hosts = settings.get(EGRESS_KEY)
    if not isinstance(hosts, list):
        hosts = []
    listed = {h.strip().lower() for h in hosts if isinstance(h, str)}
    kept = {
        host: n
        for h, n in notes.items()
        if isinstance(h, str) and (host := h.strip().lower()) in listed
    }
    pruned = {k: v for k, v in settings.items() if k != EGRESS_NOTES_KEY}
    if kept:
        pruned[EGRESS_NOTES_KEY] = kept
    return pruned


def _check_egress_notes(settings: Mapping[str, object]) -> None:
    notes = settings.get(EGRESS_NOTES_KEY)
    if notes is None:
        return
    key = f"project.settings.{EGRESS_NOTES_KEY}"
    if not isinstance(notes, dict):
        raise SettingsInvalid(f"{key} must be an object of host to note")
    for host, note in notes.items():
        if not isinstance(note, str) or not note or note != note.strip():
            raise SettingsInvalid(f"{key}.{host} must be trimmed, non-empty text")
        if len(note) > EGRESS_NOTE_MAX or _CONTROL.search(note):
            raise SettingsInvalid(
                f"{key}.{host} must be at most {EGRESS_NOTE_MAX} characters, with no control "
                "characters"
            )
