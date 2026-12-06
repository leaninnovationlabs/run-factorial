"""A tracker's non-secret connection settings, for a tracker that is not the code host.

A tracker such as one on its own site keeps where that site is, and what it learnt when it was
connected, in `project.settings[<its key>]`. Its registration states the fields (`fields`), how
to check their shape without the network (`check`), and how to ask the tracker whether the
credentials being saved work (`connect`). The connection route runs both before it stores
anything, and a whole-settings write runs `check`, so no write puts an unchecked address in front
of the tracker's client.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import SecretStr

__all__ = ["ConnectionRefused", "SettingField", "TrackerSettings"]


@dataclass(frozen=True, slots=True)
class SettingField:
    """One input of the tracker's connection form."""

    name: str
    label: str
    kind: Literal["url", "text", "email", "choice", "pem"]
    required: bool
    help: str
    choices: tuple[str, ...] = ()
    default: str | None = None


class ConnectionRefused(Exception):
    """The tracker refused the connection being saved. Its message is shown as given, so it never
    carries a credential."""


@dataclass(frozen=True, slots=True)
class TrackerSettings:
    #: The key in `project.settings` the bag is kept under.
    key: str
    fields: tuple[SettingField, ...]
    #: The bag as it is stored, or `ValueError` saying why it cannot be. No network.
    check: Callable[[object], dict[str, object]]
    #: `(checked bag, the credentials being saved) -> the bag to store`, with what the tracker
    #: reported added to it; `ConnectionRefused` when the tracker refuses them.
    connect: Callable[
        [Mapping[str, object], Mapping[str, SecretStr]], Awaitable[dict[str, object]]
    ]
