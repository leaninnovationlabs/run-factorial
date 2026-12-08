"""Shared by the process, agent and MCP models: the spec version, the bases, durations, the
secret-reference spelling and a secret declaration."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Annotated, Final, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer
from pydantic.alias_generators import to_camel

# --------------------------------------------------------------------------- spec version

#: Both names are permanent, and neither is translated on the way in. `process_version.content`
#: is append-only (design.md §2.8) and re-parsed on every tick by `worker/tick_context.py`'s
#: `_load_pinned_config`, so every snapshot written before the `.factorial` rename says
#: `adlc/v1` for ever. Narrowing this would fail the tick of every live ticket rather than
#: migrate anything. New files are written with the second (issue #138).
SpecVersion = Literal["adlc/v1", "factorial/v1"]


# --------------------------------------------------------------------------- bases


class _Base(BaseModel):
    """Snake_case keys in YAML (agent manifests)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)


class _CamelBase(BaseModel):
    """camelCase keys in YAML (`process.yaml`: ticketLabel, maxAttempts, onSuccess, ...)."""

    model_config = ConfigDict(
        extra="forbid", populate_by_name=True, frozen=True, alias_generator=to_camel
    )


# ------------------------------------------------------------------------ durations

_DURATION = re.compile(r"^(\d+)([smh])$")
_UNIT_SECONDS: Final[Mapping[str, int]] = {"s": 1, "m": 60, "h": 3600}


def _parse_duration(value: object) -> object:
    if isinstance(value, timedelta):
        return value
    if isinstance(value, str):
        match = _DURATION.match(value.strip())
        if match is None:
            raise ValueError(
                f"Invalid duration {value!r}. Write <int><s|m|h>, for example '30s', '10m' or '1h'."
            )
        return timedelta(seconds=int(match.group(1)) * _UNIT_SECONDS[match.group(2)])
    return value


def _format_duration(value: timedelta) -> str:
    seconds = int(value.total_seconds())
    for unit, size in (("h", 3600), ("m", 60)):
        if seconds and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


#: `1h` / `10m` / `30s` in YAML, `timedelta` in code, compact string again on dump.
Duration = Annotated[
    timedelta,
    BeforeValidator(_parse_duration),
    PlainSerializer(_format_duration, return_type=str),
]


def _unique_across_scopes(field: str, local: tuple[str, ...], shared: tuple[str, ...]) -> None:
    """A skill or server is addressed by name in the container, so only one file may claim it."""
    names = [*local, *shared]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ValueError(
            f"{', '.join(repeated)} declared more than once across {field}.local and "
            f"{field}.shared. A name must be unique across scopes."
        )


#: `{secrets.KEY}` — the only substitution allowed in an MCP header or env value, so a server
#: manifest can name a credential without holding one. `runtime.contract.McpServerSpec`'s
#: `rendered_headers` / `rendered_env` expand it from the secrets injected at spawn, so no value
#: ever lives in `.factorial/`, an event, or a `RunSpec` field. The spelling is duplicated in the
#: contract because the orchestrator validates it and the runtime renders it, and neither may
#: import the other (design.md §7.5).
SECRET_REF: Final = re.compile(r"\{secrets\.([A-Za-z_][A-Za-z0-9_]*)\}")


class SecretDecl(_Base):
    """What must be minted for this agent — a manifest, not an isolation boundary (§7.4)."""

    key: str = Field(min_length=1)
    description: str | None = None
