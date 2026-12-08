"""Where in a config file a problem is: a path into the YAML, as the lines an editor marks.

Two kinds of path name a place. A validation error's `loc` is a tuple of keys and indexes with
entries of its own mixed in that are no key in the file: a tagged union's tag (a step's `kind`,
right after its index), a condition's member name, a validator's field. The lint layer's `loc` is
a string that names steps rather than numbering them (`steps[plan].onSuccess.comment`).

Both are matched against the composed YAML, and an entry that names nothing is passed over, so
the place marked is the deepest node the path reaches. A path matched to its last entry marks
every line of its node. A path that stops short (a required key that is missing) marks only the
first line of the node it stopped at: the problem is in that node, not in all of it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import yaml

from orchestrator.config.loader import MAX_CONFIG_CHARS, ConfigIssue
from orchestrator.config.models.process import ConfigLoc

__all__ = ["LocatedIssue", "Locator", "locate_issues", "parse_loc"]

_SEGMENT = re.compile(r"([^.\[\]]+)|\[([^\]]*)\]")

#: (index of the path entry, the key node when the entry named a mapping key, the node named).
_Hit = tuple[int, yaml.Node | None, yaml.Node]


@dataclass(frozen=True, slots=True)
class LocatedIssue:
    message: str
    #: The path the problem names, as text, for a reader with no line to go to.
    where: str | None
    #: 1-based and inclusive; None when the problem has no place in the file, or it was not found.
    line: int | None
    end_line: int | None


def parse_loc(path: str) -> ConfigLoc:
    """A lint `loc` as a path: `steps[plan].gate.approvers` is ('steps', 'plan', 'gate',
    'approvers'), and a bracketed number is an index."""
    parts: list[str | int] = []
    for name, bracketed in _SEGMENT.findall(path):
        token = name or bracketed
        parts.append(int(token) if token.isdigit() else token)
    return tuple(parts)


class Locator:
    """Lines for paths into one file's text. The YAML is composed once, on first use, and text
    that does not compose has no places."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._lines = text.split("\n")
        self._root: yaml.Node | None = None
        self._composed = False

    def lines(self, loc: Sequence[str | int]) -> tuple[int, int] | None:
        root = self._compose() if loc else None
        if root is None:
            return None
        parts = tuple(loc)
        hits = _deepest(root, parts, 0, {})
        if not hits:
            return None
        index, key, node = hits[-1]
        start = (key or node).start_mark.line + 1
        if index < len(parts) - 1 and not isinstance(node, yaml.ScalarNode):
            return start, start
        return start, self._trimmed(start, _end_line(node, self._lines))

    def at_line(self, line: int) -> tuple[int, int]:
        """A line a parser reported, kept inside the file: an error at the end of the input can
        name the line after the last."""
        clamped = max(1, min(line, len(self._lines)))
        return clamped, clamped

    def _compose(self) -> yaml.Node | None:
        if not self._composed:
            self._composed = True
            if len(self._text) <= MAX_CONFIG_CHARS:
                try:
                    self._root = yaml.compose(self._text, Loader=yaml.SafeLoader)
                except yaml.YAMLError:
                    self._root = None
        return self._root

    def _trimmed(self, start: int, end: int) -> int:
        """`end`, less the blank and comment-only lines a block ends on."""
        end = max(start, min(end, len(self._lines)))
        while end > start:
            text = self._lines[end - 1].strip()
            if text and not text.startswith("#"):
                break
            end -= 1
        return end


def locate_issues(text: str, issues: Sequence[ConfigIssue]) -> list[LocatedIssue]:
    """Each issue of one file, with the lines it is about when they can be found in `text`."""
    locator = Locator(text)
    located: list[LocatedIssue] = []
    for issue in issues:
        where = ".".join(str(part) for part in issue.loc) or None
        span = locator.at_line(issue.line) if issue.line is not None else locator.lines(issue.loc)
        start, end = span if span is not None else (None, None)
        located.append(LocatedIssue(issue.message, where, start, end))
    return located


def _deepest(node: yaml.Node, parts: ConfigLoc, at: int, memo: dict) -> list[_Hit]:
    """The longest run of `parts[at:]` that names nodes under `node`, in order. Each entry may be
    passed over; on a tie, the run that takes an entry wins."""
    if at == len(parts):
        return []
    cached = memo.get((id(node), at))
    if cached is not None:
        return cached
    best = _deepest(node, parts, at + 1, memo)
    child = _child(node, parts, at)
    if child is not None:
        key, value = child
        taken = [(at, key, value), *_deepest(value, parts, at + 1, memo)]
        if len(taken) >= len(best):
            best = taken
    memo[(id(node), at)] = best
    return best


def _child(
    node: yaml.Node, parts: ConfigLoc, at: int
) -> tuple[yaml.Node | None, yaml.Node] | None:
    part = parts[at]
    if isinstance(node, yaml.MappingNode) and isinstance(part, str):
        # A tagged union puts the member's tag after the list index, and a step's tag is its
        # `kind`, which can also be a key (an agent step has `agent:`).
        if at > 0 and isinstance(parts[at - 1], int) and _scalar(node, "kind") == part:
            return None
        for key, value in node.value:
            if isinstance(key, yaml.ScalarNode) and key.value == part:
                return key, value
        return None
    if isinstance(node, yaml.SequenceNode):
        if isinstance(part, int):
            return (None, node.value[part]) if 0 <= part < len(node.value) else None
        for item in node.value:
            if _scalar(item, "name") == part:
                return None, item
    return None


def _scalar(node: yaml.Node, key: str) -> str | None:
    if not isinstance(node, yaml.MappingNode):
        return None
    for k, v in node.value:
        if isinstance(k, yaml.ScalarNode) and k.value == key and isinstance(v, yaml.ScalarNode):
            return v.value
    return None


def _end_line(node: yaml.Node, lines: Sequence[str]) -> int:
    """The 1-based line a node's last scalar ends on. A collection's own end mark sits at the
    token after it, which can be the next sibling's line, so the last leaf is read instead."""
    while isinstance(node, yaml.MappingNode | yaml.SequenceNode) and node.value:
        last = node.value[-1]
        node = last[1] if isinstance(node, yaml.MappingNode) else last
    mark = node.end_mark
    if isinstance(node, yaml.ScalarNode) and node.style in ("|", ">"):
        # A block scalar's mark is past its last line break, on the next line, unless the file
        # ends on the scalar's last line with no break.
        at_end = mark.line == len(lines) - 1 and mark.column >= len(lines[-1]) and lines[-1].strip()
        return mark.line + 1 if at_end else mark.line
    return mark.line + 1
