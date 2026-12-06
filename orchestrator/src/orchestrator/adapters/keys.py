"""How a tracker's ticket keys are written, read and shown.

A ticket key is text. Each tracker supplies a grammar that reads a key out of a typed
reference or a branch name and says how to show it, so nothing above the adapters assumes
a key is an issue number.
"""

import re
from dataclasses import dataclass
from typing import Final, Protocol

KEY_MAX_CHARS: Final = 64  # the longest key any wake, ref or route accepts

_NUMBER = r"[1-9][0-9]{0,11}"
_REFERENCE: Final = re.compile(rf"#?({_NUMBER})")
_BRANCH: Final = re.compile(rf"[^/]+/({_NUMBER})(?:-.*)?", re.DOTALL)


@dataclass(frozen=True, slots=True)
class PrReference:
    title_prefix: str
    closing_line: str | None


class KeyGrammar(Protocol):
    def parse(self, text: str) -> str | None: ...

    def in_branch(self, branch: str) -> str | None: ...

    def in_source(self, key: str, ref: str) -> bool:
        """Whether `key`, a key `parse` read, belongs to the ticket source `ref`. A key can parse
        and still be another project's."""
        ...

    def display(self, key: str) -> str: ...

    def pr_reference(self, key: str) -> PrReference: ...


class NumericKeys:
    """Issue numbers: GitHub and GitLab. At most twelve digits, no leading zero."""

    def parse(self, text: str) -> str | None:
        found = _REFERENCE.fullmatch(text)
        return found.group(1) if found else None

    def in_branch(self, branch: str) -> str | None:
        found = _BRANCH.fullmatch(branch)
        return found.group(1) if found else None

    def in_source(self, key: str, ref: str) -> bool:
        return True

    def display(self, key: str) -> str:
        return f"#{key}"

    def pr_reference(self, key: str) -> PrReference:
        return PrReference(f"[Issue #{key}]", f"Closes #{key}.")


NUMERIC_KEYS: Final[KeyGrammar] = NumericKeys()


def issue_number(key: str) -> int | None:
    """The issue number a numeric tracker's key spells, for the code that must hand one to an
    adapter built on numbers. None for any other key."""
    return int(key) if NUMERIC_KEYS.parse(key) == key else None
