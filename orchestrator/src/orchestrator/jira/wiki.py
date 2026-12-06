"""Markdown to Jira Data Center's wiki markup, and back.

Factorial writes Markdown; Jira Data Center stores rich text as wiki markup. `markdown_to_wiki`
parses with markdown-it-py (CommonMark, HTML off, tables and strikethrough on) into a small
document tree, fits the tree to what wiki markup can say (a list item is one line, so its
paragraphs join with a forced break, and a heading, quote, table or code block in it becomes
its text), and writes it out. Every character of the text that Jira could read as markup is
escaped, a link goes only to a web or mail address, and an image is written as a link, so what
Factorial writes mentions nobody, embeds nothing and runs no macro. `wiki_to_markdown` reads what
a person wrote in Jira as Markdown that keeps every word of its text, in time linear in its
length, and never raises.

The two meet in a fixed point: markup written from the Markdown read back from
`markdown_to_wiki(x)` is `markdown_to_wiki(x)` again. `normalized(x)`, the round trip, is
therefore what Jira shows for `x`, and it is the tracker's `inert_comment`. To keep the fixed
point, both sides move whitespace at the edge of bold, italic or struck text outside the mark,
and the reader escapes every character Markdown would read as syntax.
"""

from __future__ import annotations

import html
import re
from bisect import bisect_right
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any, Final

from markdown_it import MarkdownIt
from markdown_it.common.utils import isMdAsciiPunct, isPunctChar, isWhiteSpace
from markdown_it.token import Token

__all__ = ["ImageUrl", "markdown_to_wiki", "normalized", "wiki_to_markdown"]

#: An image's target, a file name or a URL -> the URL it reads at, or None.
ImageUrl = Callable[[str], "str | None"]

Node = dict[str, Any]

_PARSER: Final = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
#: Beyond this depth of quotes and lists the reader nests nothing further.
_MAX_DEPTH: Final = 100
_FORMATTING: Final = ("strong", "em", "strike")
_MARK_ORDER: Final = {"link": 0, "strong": 1, "em": 2, "strike": 3, "code": 4}
_LANGUAGE: Final = re.compile(r"[A-Za-z0-9_+#.\-]{1,40}")
_ENTITY_PATTERN: Final = r"&(?:[A-Za-z][A-Za-z0-9]{1,31}|#[0-9]{1,7}|#[xX][0-9A-Fa-f]{1,6});"
_ENTITY: Final = re.compile(_ENTITY_PATTERN)
#: The addresses a written link may go to; any other target is written as its text.
_LINKABLE: Final = re.compile(r"(?:https?|mailto):", re.IGNORECASE)
_WEB: Final = re.compile(r"https?://", re.IGNORECASE)

# --- wiki syntax --------------------------------------------------------------------------------

#: Every character Jira can read as markup, and how text writes it.
_WIKI_ESCAPES: Final = str.maketrans(
    {**{char: "\\" + char for char in "*_-+^~?{}[]|!#"}, "\\": "&#92;", "&": "&amp;"}
)
_WIKI_DELIMITERS: Final = {"strong": "*", "em": "_", "strike": "-"}
_WIKI_HEADING_START: Final = re.compile(r"h[1-6]\.")
_HEADING_LINE: Final = re.compile(r"h([1-6])\.\s+(.*)", re.DOTALL)
_QUOTE_LINE: Final = re.compile(r"bq\.\s+(.*)", re.DOTALL)
_LIST_LINE: Final = re.compile(r"([*#-]+)\s+(.*)", re.DOTALL)
#: Parameters stop at a `{`, so a tag never closed fails at the next tag, not at the line's end.
_TAG: Final = re.compile(r"\{(quote|panel|code|noformat)(?::([^{}\n]*))?\}")
_BRACED: Final = re.compile(r"\{([*_\-+^~])\}")
_COLOR: Final = re.compile(r"\{color(?::[^{}\n]*)?\}")
#: A run of characters the inline scanner passes over.
_PLAIN: Final = re.compile(r"[^\\&{\[!?*_\-+^~]+")
#: The places a construct can end, found once per line; an escaped character is skipped.
_STOPS: Final = re.compile(r"\\.|\]|!|\}\}|\|")
_LITERAL: Final = re.compile(r"\\(.)|" + _ENTITY_PATTERN)
#: `~name`, a person: anything else after a `~` is text.
_MENTION: Final = re.compile(r"~[^\s*?{}\[\]|!^~]+")
#: An image's parameters, `thumbnail` or `width=300, align=right`: text that is not stays text.
#: A value keeps its own trailing spaces, so no two quantifiers compete for the same character.
_IMAGE_PARAM: Final = r"\s*[A-Za-z][\w\-]*(?:=[^,|!]*|\s*)"
_IMAGE_PARAMS: Final = re.compile(rf"{_IMAGE_PARAM}(?:,{_IMAGE_PARAM})*|\s*")
_MARK_OF: Final = {"*": "strong", "_": "em", "??": "em", "-": "strike"}

# --- Markdown syntax ----------------------------------------------------------------------------

_ESCAPED: Final = frozenset("\\`*_[]|~")
_AUTOLINK_AFTER: Final = re.compile(
    r"[A-Za-z][A-Za-z0-9+.\-]{1,31}:|[A-Za-z0-9.!#$%&'*+/=?^_`{|}~\-]+@"
)
_AUTOLINK: Final = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]{1,31}:[^\s<>]*")
_ORDINAL_START: Final = re.compile(r"([0-9]+)([.)])")
_BARE_MARKER: Final = re.compile(r"[-*+]|[0-9]+[.)]")
#: A line that would make the line above it a table's header.
_DELIMITER_ROW: Final = re.compile(r":[:\- \t]*")
_DELIMITERS: Final = {"strong": "**", "em": "*", "strike": "~~"}


def _no_image(target: str) -> str | None:
    del target
    return None


def normalized(text: str) -> str:
    """`text` as Jira shows it once written: the round trip through wiki markup."""
    return wiki_to_markdown(markdown_to_wiki(text))


# --- Markdown -> tree ---------------------------------------------------------------------------


def _document(text: str) -> list[Node]:
    root: Node = {"type": "doc", "content": []}
    stack = [root]
    for token in _PARSER.parse(text):
        kind = token.type
        if kind in ("thead_open", "thead_close", "tbody_open", "tbody_close"):
            continue
        if token.nesting == -1:
            stack.pop()
            continue
        if token.nesting == 1:
            node = _opened(token)
            stack[-1]["content"].append(node)
            stack.append(node)
            continue
        parent = stack[-1]
        if kind == "inline":
            nodes = _inline(token.children or [])
            if parent["type"] in ("heading", "tableHeader", "tableCell"):
                # A setext heading can break a line; the heading the writer makes cannot.
                nodes = [_space_for_break(node) for node in nodes]
            nodes = _tidy(nodes)
            if parent["type"] in ("tableHeader", "tableCell"):
                parent["content"].append(_paragraph(nodes))
            else:
                parent["content"].extend(nodes)
        elif kind in ("fence", "code_block"):
            parent["content"].append(_code_block(token))
        elif kind == "hr":
            parent["content"].append({"type": "rule"})
    return _fit(root["content"], "doc")


def _opened(token: Token) -> Node:
    kind = token.type.removesuffix("_open")
    if kind == "heading":
        return {"type": "heading", "attrs": {"level": int(token.tag[1])}, "content": []}
    names = {
        "paragraph": "paragraph",
        "bullet_list": "bulletList",
        "ordered_list": "orderedList",
        "list_item": "listItem",
        "blockquote": "blockquote",
        "table": "table",
        "tr": "tableRow",
        "th": "tableHeader",
        "td": "tableCell",
    }
    return {"type": names.get(kind, "paragraph"), "content": []}


def _space_for_break(node: Node) -> Node:
    return {"type": "text", "text": " "} if node["type"] == "hardBreak" else node


def _code_block(token: Token) -> Node:
    text = token.content.removesuffix("\n")
    node: Node = {"type": "codeBlock", "content": []}
    words = token.info.split() if token.type == "fence" else []
    if words and _LANGUAGE.fullmatch(words[0]):
        node["attrs"] = {"language": words[0]}
    if text:
        node["content"] = [{"type": "text", "text": text}]
    return node


def _inline(children: Sequence[Token]) -> list[Node]:
    nodes: list[Node] = []
    marks: list[Node] = []
    for child in children:
        kind = child.type
        if kind in ("softbreak", "hardbreak"):
            nodes.append({"type": "hardBreak"})
        elif kind == "code_inline":
            _add_text(nodes, child.content, [*marks, {"type": "code"}])
        elif kind in ("strong_open", "em_open", "s_open"):
            marks.append({"type": {"s_open": "strike"}.get(kind, kind.removesuffix("_open"))})
        elif kind in ("strong_close", "em_close", "s_close"):
            _drop_last(marks, {"s_close": "strike"}.get(kind, kind.removesuffix("_close")))
        elif kind == "link_open":
            marks.append(_link_mark(str(child.attrGet("href") or "")))
        elif kind == "link_close":
            _drop_last(marks, "link")
        elif kind == "image":
            src = str(child.attrGet("src") or "")
            linked = any(mark["type"] == "link" for mark in marks)
            own = [] if linked else [_link_mark(src)]
            _add_text(nodes, child.content or src, [*marks, *own])
        elif child.content:
            _add_text(nodes, child.content, marks)
    return nodes


def _link_mark(href: str) -> Node:
    """A link to a web or mail address; anything else, which Jira could read as a mention, an
    attachment or an anchor, is a mark that keeps the text and writes no link."""
    if _LINKABLE.match(href):
        return {"type": "link", "attrs": {"href": href}}
    return {"type": "link", "attrs": {"href": None}}


def _drop_last(marks: list[Node], kind: str) -> None:
    for index in range(len(marks) - 1, -1, -1):
        if marks[index]["type"] == kind:
            del marks[index]
            return


def _add_text(nodes: list[Node], text: str, marks: Sequence[Mapping[str, Any]]) -> None:
    if not text:
        return
    node: Node = {"type": "text", "text": text}
    canonical = _canonical(marks)
    if canonical:
        node["marks"] = canonical
    nodes.append(node)


def _canonical(marks: Sequence[Mapping[str, Any]]) -> list[Node]:
    """One of each mark, in a fixed order. Monospace keeps only a link, as Jira's `{{x}}` holds
    no formatting; a link without an address is dropped."""
    code = any(mark.get("type") == "code" for mark in marks)
    seen: dict[str, Node] = {"code": {"type": "code"}} if code else {}
    for mark in marks:
        kind = mark.get("type")
        if kind == "link":
            href = (mark.get("attrs") or {}).get("href")
            if href:
                seen.setdefault("link", {"type": "link", "attrs": {"href": str(href)}})
        elif kind in _FORMATTING and not code:
            seen.setdefault(str(kind), {"type": kind})
    return sorted(seen.values(), key=lambda mark: _MARK_ORDER[mark["type"]])


def _marks_of(node: Mapping[str, Any]) -> list[Node]:
    return list(node.get("marks") or [])


def _has(node: Mapping[str, Any], kind: str) -> bool:
    return any(mark["type"] == kind for mark in _marks_of(node))


def _without(node: Mapping[str, Any], kind: str, text: str) -> Node:
    marks = [mark for mark in _marks_of(node) if mark["type"] != kind]
    copy: Node = {"type": "text", "text": text}
    if marks:
        copy["marks"] = marks
    return copy


def _with_text(node: Mapping[str, Any], text: str) -> Node:
    return {**node, "text": text}


def _tidy(nodes: list[Node]) -> list[Node]:
    """Merge neighbours that carry the same marks, and take each formatting mark off the
    whitespace at the edges of its run: neither Markdown nor wiki markup can write `* a*`."""
    nodes = _merged(nodes)
    for kind in _FORMATTING:
        nodes = _merged(_trimmed(nodes, kind))
    return nodes


def _trimmed(nodes: list[Node], kind: str) -> list[Node]:
    out: list[Node] = []
    index = 0
    while index < len(nodes):
        if not _has(nodes[index], kind):
            out.append(nodes[index])
            index += 1
            continue
        last = index
        while last + 1 < len(nodes) and _has(nodes[last + 1], kind):
            last += 1
        run = nodes[index : last + 1]
        first, end = 0, len(run)
        lead: list[Node] = []
        while first < end and run[first]["type"] == "text":
            text = run[first]["text"]
            core = text.lstrip()
            if core == text:
                break
            lead.append(_without(run[first], kind, text[: len(text) - len(core)]))
            if core:
                run[first] = _with_text(run[first], core)
                break
            first += 1
        trail: list[Node] = []
        while end > first and run[end - 1]["type"] == "text":
            text = run[end - 1]["text"]
            core = text.rstrip()
            if core == text:
                break
            trail.append(_without(run[end - 1], kind, text[len(core) :]))
            if core:
                run[end - 1] = _with_text(run[end - 1], core)
                break
            end -= 1
        out.extend(lead)
        out.extend(run[first:end])
        out.extend(reversed(trail))
        index = last + 1
    return out


def _merged(nodes: list[Node]) -> list[Node]:
    out: list[Node] = []
    for node in nodes:
        if node["type"] == "text" and not node.get("text"):
            continue
        previous = out[-1] if out else None
        if (
            previous is not None
            and node["type"] == "text"
            and previous["type"] == "text"
            and _marks_of(previous) == _marks_of(node)
        ):
            out[-1] = _with_text(previous, previous["text"] + node["text"])
        else:
            out.append(node)
    return out


def _fit(children: list[Node], parent: str) -> list[Node]:
    """`children` as wiki markup can write them inside `parent`. In a quote, a heading becomes a
    bold paragraph, a quote gives up its own content, a table its rows as paragraphs, and a rule
    goes; an ordered list starts at one; an empty heading, paragraph or quote goes."""
    out: list[Node] = []
    nested = parent in ("listItem", "blockquote")
    for node in children:
        kind = node["type"]
        if kind in ("bulletList", "orderedList"):
            node["content"] = [_fit_item(item) for item in node["content"]]
        elif kind == "blockquote":
            node["content"] = _fit(node["content"], "blockquote")
        if nested and kind == "heading":
            made = [_paragraph(_bold(node["content"]))]
        elif nested and kind == "blockquote":
            made = node["content"]
        elif nested and kind == "table":
            made = [_paragraph(_row_text(row)) for row in node["content"]]
        elif nested and kind == "rule":
            made = []
        else:
            made = [node]
        out.extend(
            made_node
            for made_node in made
            if made_node["type"] not in ("paragraph", "heading", "blockquote")
            or made_node["content"]
        )
    return out


def _fit_item(item: Node) -> Node:
    """A list item as one line and the lists under it: its paragraphs, and the text of its code,
    quotes and tables, join with forced breaks."""
    inline: list[Node] = []
    lists: list[Node] = []
    for block in _fit(item["content"], "listItem"):
        kind = block["type"]
        if kind in ("bulletList", "orderedList"):
            lists.append(block)
            continue
        if kind == "codeBlock":
            pieces: list[Node] = []
            for line in _code_text(block).split("\n"):
                if line:
                    if pieces:
                        pieces.append({"type": "hardBreak"})
                    pieces.append({"type": "text", "text": line, "marks": [{"type": "code"}]})
        else:
            pieces = block["content"]
        if pieces and inline:
            inline.append({"type": "hardBreak"})
        inline.extend(pieces)
    item["content"] = ([_paragraph(_tidy(inline))] if inline else []) + lists
    return item


def _paragraph(content: list[Node]) -> Node:
    return {"type": "paragraph", "content": content}


def _bold(nodes: list[Node]) -> list[Node]:
    bold = [
        {**node, "marks": _canonical([*_marks_of(node), {"type": "strong"}])}
        if node["type"] == "text"
        else node
        for node in nodes
    ]
    return _tidy(bold)


def _row_text(row: Mapping[str, Any]) -> list[Node]:
    nodes: list[Node] = []
    for index, cell in enumerate(row["content"]):
        if index:
            nodes.append({"type": "text", "text": " | "})
        for paragraph in cell["content"]:
            nodes.extend(paragraph.get("content", []))
    return _tidy(nodes)


def _code_text(node: Mapping[str, Any]) -> str:
    return "".join(
        _text_of(child.get("text")) for child in _children(node) if child.get("type") == "text"
    )


# --- tree -> wiki -------------------------------------------------------------------------------


def markdown_to_wiki(text: str) -> str:
    return _wiki_blocks(_document(text), in_quote=False)


def _wiki_blocks(blocks: Sequence[Node], *, in_quote: bool) -> str:
    parts = (_wiki_block(node, in_quote=in_quote) for node in blocks)
    return "\n\n".join(part for part in parts if part)


def _wiki_block(node: Node, *, in_quote: bool) -> str:
    kind = node["type"]
    if kind == "paragraph":
        return _wiki_paragraph(node["content"])
    if kind == "heading":
        text = _edges(_wiki_line(node["content"]))
        return f"h{node['attrs']['level']}. {text}" if text else ""
    if kind in ("bulletList", "orderedList"):
        return "\n".join(_wiki_list(node, ""))
    if kind == "codeBlock":
        return _wiki_code(node, in_quote=in_quote)
    if kind == "blockquote":
        inner = _wiki_blocks(node["content"], in_quote=True)
        return f"{{quote}}\n{inner}\n{{quote}}" if inner else ""
    if kind == "rule":
        return "----"
    if kind == "table":
        return "\n".join(_wiki_row(row) for row in node["content"])
    return ""


def _segments(pieces: Sequence[Node]) -> list[list[Node]]:
    lines: list[list[Node]] = [[]]
    for piece in pieces:
        if piece["type"] == "hardBreak":
            lines.append([])
        else:
            lines[-1].append(piece)
    return lines


def _wiki_paragraph(pieces: Sequence[Node]) -> str:
    """A line per break, except that a break beside an empty line is the forced break `\\\\`:
    an empty line would end the paragraph."""
    rendered = [_wiki_line(segment) for segment in _segments(pieces)]
    lines = [rendered[0]]
    for previous, segment in pairwise(rendered):
        if previous and segment:
            lines.append(segment)
        else:
            lines[-1] += "\\\\" + segment
    return "\n".join(_line_safe(line) for line in lines)


def _line_safe(line: str) -> str:
    """`line` with nothing at its start that Jira reads as a heading or a quote, and its edge
    whitespace as entities, which Jira would trim."""
    if _WIKI_HEADING_START.match(line):
        line = "&#104;" + line[1:]
    elif line.startswith("bq."):
        line = "&#98;" + line[1:]
    return _edges(line)


def _wiki_list(node: Mapping[str, Any], prefix: str) -> list[str]:
    marker = prefix + ("#" if node["type"] == "orderedList" else "*")
    lines: list[str] = []
    for item in node["content"]:
        rest = item["content"]
        if rest and rest[0]["type"] == "paragraph":
            text = _edges("\\\\".join(_wiki_line(line) for line in _segments(rest[0]["content"])))
            if text:
                lines.append(f"{marker} {text}")
            rest = rest[1:]
        for nested in rest:
            lines.extend(_wiki_list(nested, marker))
    return lines


def _wiki_code(node: Mapping[str, Any], *, in_quote: bool) -> str:
    """`{code}`, or `{noformat}` when the code holds `{code`, or a line of monospace text per
    line when it holds both: the code must not close the block early. In a quote, `{quote` in
    the code would close the quote, so it takes the lines."""
    text = _code_text(node)
    folded = text.lower()
    clash = in_quote and "{quote" in folded
    if "{code" not in folded and not clash:
        language = _attrs(node).get("language")
        tag = f"{{code:{language}}}" if language else "{code}"
        return f"{tag}\n{text}\n{{code}}" if text else f"{tag}\n{{code}}"
    if "{noformat" not in folded and not clash:
        return f"{{noformat}}\n{text}\n{{noformat}}"
    return "\n".join(_wiki_code_span(line) for line in text.split("\n") if line)


def _wiki_row(row: Mapping[str, Any]) -> str:
    cells = row["content"]
    separator = "||" if cells and cells[0]["type"] == "tableHeader" else "|"
    texts = [_wiki_cell(cell) or " " for cell in cells]
    return separator + separator.join(texts) + separator


def _wiki_cell(cell: Mapping[str, Any]) -> str:
    pieces = [piece for paragraph in cell["content"] for piece in paragraph["content"]]
    return _edges(_wiki_line(pieces))


def _wiki_escaped(text: str) -> str:
    return text.translate(_WIKI_ESCAPES)


def _wiki_code_span(text: str) -> str:
    return "{{" + _wiki_escaped(text) + "}}"


def _wiki_url(href: str) -> str:
    """`href` with every character that would end a wiki link, or split it, percent-encoded."""
    return "".join(
        "".join(f"%{byte:02X}" for byte in char.encode())
        if char in "|[]{}!\\" or char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F
        else char
        for char in href
    )


def _wiki_line(pieces: Sequence[Node]) -> str:
    """One line of inline pieces as wiki markup. Marks nest as in `_Line`; a mark beside a letter
    or digit takes the braced form `{*}`, which Jira reads anywhere."""
    tokens: list[tuple[str, Any, int]] = []
    stack: list[tuple[tuple[str, str], int]] = []
    for index, piece in enumerate(pieces):
        keys, content = _wiki_piece(piece)
        stale = next((at for at, (key, _) in enumerate(stack) if key not in keys), None)
        if stale is not None:
            while len(stack) > stale:
                key, opened = stack.pop()
                tokens.append(("close", key, opened))
        held = [key for key, _ in stack]
        opening = [key for key in keys if key not in held]
        opening.sort(key=lambda key: (-_run(pieces, index, key), _MARK_ORDER[key[0]]))
        for key in opening:
            stack.append((key, len(tokens)))
            tokens.append(("open", key, len(tokens)))
        tokens.append(("text", content, len(tokens)))
    while stack:
        key, opened = stack.pop()
        tokens.append(("close", key, opened))
    braced: set[int] = set()
    for at, (kind, key, opened) in enumerate(tokens):
        if kind == "close" and key[0] != "link":
            before = tokens[opened - 1] if opened else None
            after = tokens[at + 1] if at + 1 < len(tokens) else None
            if (before is not None and before[0] == "text" and before[1][-1].isalnum()) or (
                after is not None and after[0] == "text" and after[1][0].isalnum()
            ):
                braced.add(opened)
    out: list[str] = []
    for kind, key, opened in tokens:
        if kind == "text":
            out.append(key)
        elif key[0] == "link":
            out.append("[" if kind == "open" else f"|{_wiki_url(key[1])}]")
        else:
            delimiter = _WIKI_DELIMITERS[key[0]]
            out.append(f"{{{delimiter}}}" if opened in braced else delimiter)
    return "".join(out)


def _wiki_piece(piece: Mapping[str, Any]) -> tuple[list[tuple[str, str]], str]:
    text = _text_of(piece.get("text"))
    keys = _keys(piece)
    if _has(piece, "code"):
        return keys, _wiki_code_span(text)
    if keys == [("link", text)] and _wiki_url(text) == text:
        return [], f"[{text}]"
    return keys, _wiki_escaped(text)


# --- wiki -> tree -------------------------------------------------------------------------------


def wiki_to_markdown(text: object, *, image_url: ImageUrl = _no_image) -> str:
    """`text` as Markdown; empty for anything that is not a string."""
    if not isinstance(text, str):
        return ""
    blocks = _WikiReader(image_url).read(text)
    return "\n".join(_Markdown().blocks(blocks)).strip("\n")


@dataclass
class _Open:
    """A quote or panel being read: the lines and finished blocks inside it, in order."""

    kind: str
    title: str = ""
    entries: list[str | list[Node]] = field(default_factory=list[str | list[Node]])


@dataclass(frozen=True, slots=True)
class _Delimiter:
    mark: str
    raw: str
    opens: bool
    closes: bool


class _WikiReader:
    def __init__(self, image_url: ImageUrl) -> None:
        self._image_url = image_url

    # --- blocks ---

    def read(self, text: str) -> list[Node]:
        stack = [_Open("doc")]
        quotes = 0
        for entry in _tagged(text.replace("\r\n", "\n").replace("\r", "\n")):
            top = stack[-1]
            if isinstance(entry, str):
                top.entries.append(entry)
            elif entry[0] in ("code", "noformat"):
                top.entries.append([_code_node(entry[1], entry[2])])
            elif entry[0] == "quote" and top.kind == "quote":
                stack.pop()
                quotes -= 1
                stack[-1].entries.append(self._closed(top, quotes + 1))
            elif entry[0] == "panel" and entry[1] is None and top.kind == "panel":
                stack.pop()
                stack[-1].entries.append(self._closed(top, quotes))
            elif len(stack) > _MAX_DEPTH:
                title = _panel_title(entry[1]) if entry[0] == "panel" else ""
                if title:
                    top.entries.append([_paragraph([_strong(title)])])
            else:
                kind = entry[0]
                stack.append(_Open(kind, _panel_title(entry[1]) if kind == "panel" else ""))
                quotes += kind == "quote"
        while len(stack) > 1:
            top = stack.pop()
            stack[-1].entries.append(self._closed(top, quotes))
            quotes -= top.kind == "quote"
        return self._blocks(stack[0].entries, 0)

    def _closed(self, container: _Open, quotes: int) -> list[Node]:
        blocks = self._blocks(container.entries, quotes)
        if container.kind == "quote":
            return [{"type": "blockquote", "content": blocks}] if blocks else []
        head = [_paragraph([_strong(container.title)])] if container.title else []
        return head + blocks

    def _blocks(self, entries: Sequence[str | list[Node]], depth: int) -> list[Node]:
        out: list[Node] = []
        lines: list[str] = []
        mode = ""

        def flush() -> None:
            nonlocal lines, mode
            if lines:
                if mode == "paragraph":
                    out.append(_paragraph(self._paragraph(lines)))
                elif mode == "list":
                    out.extend(self._list(lines, depth))
                else:
                    out.extend(self._table(lines))
            lines, mode = [], ""

        for entry in entries:
            if not isinstance(entry, str):
                flush()
                out.extend(entry)
                continue
            line = entry.strip()
            heading = _HEADING_LINE.fullmatch(line)
            quoted = _QUOTE_LINE.fullmatch(line)
            if not line:
                flush()
            elif heading is not None:
                flush()
                content = self._inline(heading[2])
                if content:
                    out.append(
                        {"type": "heading", "attrs": {"level": int(heading[1])}, "content": content}
                    )
            elif quoted is not None:
                flush()
                content = self._inline(quoted[1])
                if content:
                    out.append({"type": "blockquote", "content": [_paragraph(content)]})
            elif line == "----":
                flush()
                out.append({"type": "rule"})
            else:
                kind = (
                    "list"
                    if _LIST_LINE.fullmatch(line)
                    else "table"
                    if line.startswith("|")
                    else "paragraph"
                )
                if kind != mode:
                    flush()
                    mode = kind
                lines.append(line)
        flush()
        return out

    def _paragraph(self, lines: Sequence[str]) -> list[Node]:
        pieces: list[Node] = []
        for index, line in enumerate(lines):
            if index:
                pieces.append({"type": "hardBreak"})
            pieces.extend(self._inline(line))
        return pieces

    def _list(self, lines: Sequence[str], depth: int) -> list[Node]:
        """Lines `*`, `#*`, `**` and so on as nested lists: the marker's length is the depth, its
        last character the kind. A missing level gets an empty item; levels past the limit join
        the deepest."""
        deepest = max(1, _MAX_DEPTH - depth)
        roots: list[Node] = []
        stack: list[Node] = []
        for line in lines:
            found = _LIST_LINE.fullmatch(line)
            assert found is not None
            markers = found[1]
            level = min(len(markers), deepest)
            del stack[level:]
            while len(stack) < level:
                kind = _list_kind(markers[len(stack) if len(stack) + 1 < level else -1])
                node: Node = {"type": kind, "content": []}
                if stack:
                    items = stack[-1]["content"]
                    if not items:
                        items.append({"type": "listItem", "content": []})
                    items[-1]["content"].append(node)
                else:
                    roots.append(node)
                stack.append(node)
            kind = _list_kind(markers[-1])
            if stack[-1]["type"] != kind:
                node = {"type": kind, "content": []}
                if len(stack) > 1:
                    stack[-2]["content"][-1]["content"].append(node)
                else:
                    roots.append(node)
                stack[-1] = node
            content = self._inline(found[2])
            stack[-1]["content"].append(
                {"type": "listItem", "content": [_paragraph(content)] if content else []}
            )
        return roots

    def _table(self, lines: Sequence[str]) -> list[Node]:
        rows: list[Node] = []
        for line in lines:
            cells = [
                {
                    "type": "tableHeader" if header else "tableCell",
                    "content": [_paragraph(self._inline(text.strip()))],
                }
                for header, text in _cells(line)
            ]
            if cells:
                rows.append({"type": "tableRow", "content": cells})
        return [{"type": "table", "content": rows}] if rows else []

    # --- inline ---

    def _inline(self, line: str, *, links: bool = True) -> list[Node]:
        """One line of wiki markup as pieces: text with marks, breaks, and Markdown written
        already (`raw`) for an image or an address. The scan only moves forward, and every place
        a construct can end is found once, before it."""
        stops = _Stops(line)
        tokens: list[Any] = []
        buffer: list[str] = []

        def flush() -> None:
            if buffer:
                tokens.append("".join(buffer))
                buffer.clear()

        index, length = 0, len(line)
        while index < length:
            plain = _PLAIN.match(line, index)
            if plain is not None:
                buffer.append(plain[0])
                index = plain.end()
                continue
            char = line[index]
            if char == "\\":
                if line.startswith("\\\\", index):
                    flush()
                    tokens.append({"type": "hardBreak"})
                else:
                    buffer.append(line[index + 1 : index + 2] or "\\")
                index += 2
                continue
            if char == "&":
                entity = _ENTITY.match(line, index)
                buffer.append(html.unescape(entity[0]) if entity else "&")
                index = entity.end() if entity else index + 1
                continue
            if char == "{":
                if line.startswith("{{", index):
                    end = stops.after("}}", index + 2)
                    if end is None:
                        buffer.append("{{")
                        index += 2
                        continue
                    flush()
                    code = _literal(line[index + 2 : end])
                    tokens.append({"type": "text", "text": code, "marks": [{"type": "code"}]})
                    index = end + 2
                    continue
                braced = _BRACED.match(line, index)
                if braced is not None:
                    flush()
                    tokens.append(_Delimiter(braced[1], braced[0], True, True))
                    index = braced.end()
                    continue
                color = _COLOR.match(line, index)
                if color is not None:
                    index = color.end()
                    continue
                buffer.append("{")
                index += 1
                continue
            if char == "[" and links:
                end = stops.after("]", index + 1)
                if end is not None:
                    flush()
                    tokens.append(self._bracket(line[index + 1 : end]))
                    index = end + 1
                    continue
            if char == "!":
                end = stops.after("!", index + 1)
                target, bar, params = line[index + 1 : end or index].partition("|")
                if (
                    end is not None
                    and target
                    and target.strip() == target
                    and (not bar or _IMAGE_PARAMS.fullmatch(params))
                ):
                    flush()
                    tokens.append(self._image(_literal(target)))
                    index = end + 1
                    continue
            if char in "*_-+^~" or line.startswith("??", index):
                width = 2 if char == "?" else 1
                before = line[index - 1] if index else ""
                after = line[index + width : index + width + 1]
                opens = not before.isalnum() and after != "" and not after.isspace()
                closes = before != "" and not before.isspace() and not after.isalnum()
                flush()
                tokens.append(_Delimiter(line[index : index + width], "", opens, closes))
                index += width
                continue
            buffer.append(char)
            index += 1
        flush()
        return _built(tokens)

    def _bracket(self, content: str) -> list[Node]:
        """`[~name]`, `[^file]`, `[url]`, `[text|target]`, as Markdown that notifies nobody."""
        if _MENTION.fullmatch(content):
            return [{"type": "text", "text": "@" + _literal(content[1:])}]
        if content.startswith("^"):
            return self._attachment(_literal(content[1:]), [])
        bar = _first_unescaped_bar(content)
        if bar is None:
            target = content.strip()
            if not _LINKABLE.match(target):
                return self._inline(content, links=False)
            if _AUTOLINK.fullmatch(target) and _reads_as_itself(target):
                return [{"type": "raw", "text": f"<{target}>"}]
            return _linked([{"type": "text", "text": target}], target)
        inner = self._inline(content[:bar], links=False)
        target = content[bar + 1 :].strip()
        if not target:
            return inner
        if _MENTION.fullmatch(target):
            return inner or [{"type": "text", "text": "@" + _literal(target[1:])}]
        if not inner:
            inner = [{"type": "text", "text": target}]
        if target.startswith("^"):
            return self._attachment(_literal(target[1:]), inner)
        return _linked(inner, target)

    def _attachment(self, name: str, inner: list[Node]) -> list[Node]:
        url = self._image_url(name)
        shown = inner or [{"type": "text", "text": name}]
        return _linked(shown, url) if url else shown

    def _image(self, target: str) -> Node:
        url = self._image_url(target)
        if url is not None:
            return {"type": "raw", "text": f"![{_escaped(target)}]({_destination(url)})"}
        if _WEB.match(target):
            return {"type": "raw", "text": f"![]({_destination(target)})"}
        return {"type": "text", "text": f"(image: {target})"}


def _tagged(text: str) -> Iterator[str | tuple[str, str | None, str]]:
    """`text` as lines and the block macros between them: `(name, params, "")` for a quote or a
    panel tag, `(name, params, body)` for a code or noformat block with everything to its closing
    tag, or to the end when there is none."""
    position = 0
    while True:
        found = _next_tag(text, position)
        if found is None:
            yield from text[position:].split("\n")
            return
        yield from text[position : found.start()].split("\n")
        name, params = found[1], found[2]
        if name in ("code", "noformat"):
            close = f"{{{name}}}"
            end = text.find(close, found.end())
            body = text[found.end() : end if end >= 0 else len(text)]
            yield (name, params, body.removeprefix("\n").removesuffix("\n"))
            position = end + len(close) if end >= 0 else len(text)
        else:
            yield (name, params, "")
            position = found.end()


def _next_tag(text: str, position: int) -> re.Match[str] | None:
    """The next block macro tag that is neither escaped nor part of `{{`."""
    while True:
        found = _TAG.search(text, position)
        if found is None:
            return None
        start = found.start()
        slashes = 0
        while start - slashes > 0 and text[start - slashes - 1] == "\\":
            slashes += 1
        if slashes % 2 == 0 and not (start and text[start - 1] == "{"):
            return found
        position = start + 1


def _code_node(params: str | None, body: str) -> Node:
    first = (params or "").split("|")[0].strip()
    node: Node = {"type": "codeBlock", "content": []}
    if _LANGUAGE.fullmatch(first):
        node["attrs"] = {"language": first}
    if body:
        node["content"] = [{"type": "text", "text": body}]
    return node


def _panel_title(params: str | None) -> str:
    for part in (params or "").split("|"):
        name, _, value = part.partition("=")
        if name.strip() == "title":
            return _literal(value.strip())
    return ""


def _list_kind(marker: str) -> str:
    return "orderedList" if marker == "#" else "bulletList"


def _cells(line: str) -> list[tuple[bool, str]]:
    """A table row's cells, each with whether `||` opened it. A `|` in a link, in monospace or
    escaped is not a separator."""
    stops = _Stops(line)
    cells: list[tuple[bool, str]] = []
    start: int | None = None
    header = False
    index, length = 0, len(line)
    while index < length:
        char = line[index]
        end: int | None = None
        if char == "\\":
            index += 2
            continue
        if char == "[":
            end = stops.after("]", index + 1)
        elif line.startswith("{{", index):
            end = stops.after("}}", index + 2)
        if end is not None:
            index = end + 1
            continue
        if char == "|":
            if start is not None:
                cells.append((header, line[start:index]))
            header = line.startswith("||", index)
            index += 2 if header else 1
            start = index
            continue
        index += 1
    if start is not None and start < length:
        cells.append((header, line[start:]))
    return cells


class _Stops:
    """Where each closing construct sits in a line, outside escapes, for a lookup by position:
    a scan that tried each opener against the rest of the line would be quadratic."""

    def __init__(self, line: str) -> None:
        self._at: dict[str, list[int]] = {"]": [], "!": [], "}}": [], "|": []}
        for found in _STOPS.finditer(line):
            if found[0][0] != "\\":
                self._at[found[0]].append(found.start())

    def after(self, kind: str, position: int) -> int | None:
        places = self._at[kind]
        index = bisect_right(places, position - 1)
        return places[index] if index < len(places) else None


def _first_unescaped_bar(text: str) -> int | None:
    return _Stops(text).after("|", 0)


def _literal(text: str) -> str:
    """Text with its escapes and entities read: what it says, not how it was written."""
    return _LITERAL.sub(lambda found: found[1] or html.unescape(found[0]), text)


def _reads_as_itself(url: str) -> bool:
    """Whether Markdown reads `<url>` as a link whose text and address are both `url`: it
    decodes percent-escapes in the text, and the writer writes `[url]` only for such a link."""
    return _PARSER.normalizeLink(url) == url and _PARSER.normalizeLinkText(url) == url


def _linked(pieces: list[Node], href: str) -> list[Node]:
    link = {"type": "link", "attrs": {"href": href}}
    return [
        {**piece, "marks": [*_marks_of(piece), link]} if piece["type"] == "text" else piece
        for piece in pieces
    ]


def _strong(text: str) -> Node:
    return {"type": "text", "text": text, "marks": [{"type": "strong"}]}


def _built(tokens: Sequence[Any]) -> list[Node]:
    """Pair the delimiters and give the text between each pair its mark. A closer takes the
    nearest opener of its kind that is not right before it; openers left between the two stay
    text, so the pairs nest and each delimiter is looked at once."""
    partner: dict[int, int] = {}
    openers: list[int] = []
    by_mark: dict[str, list[int]] = {}
    for index, token in enumerate(tokens):
        if not isinstance(token, _Delimiter):
            continue
        own = by_mark.setdefault(token.mark, [])
        if token.closes and own and own[-1] != index - 1:
            opener = own[-1]
            while openers[-1] != opener:
                by_mark[tokens[openers.pop()].mark].pop()
            openers.pop()
            own.pop()
            partner[opener], partner[index] = index, opener
        elif token.opens:
            openers.append(index)
            own.append(index)
    pieces: list[Node] = []
    marks: list[Node] = []
    for index, token in enumerate(tokens):
        if isinstance(token, _Delimiter):
            if index not in partner:
                _add_text(pieces, token.raw or token.mark, marks)
            elif partner[index] > index:
                marks.append({"type": _MARK_OF.get(token.mark, "kept")})
            else:
                marks.pop()
        elif isinstance(token, str):
            _add_text(pieces, token, marks)
        elif isinstance(token, list):
            for piece in token:
                if piece["type"] == "text":
                    _add_text(pieces, piece["text"], [*marks, *_marks_of(piece)])
                else:
                    pieces.append(piece)
        elif token["type"] == "text":
            _add_text(pieces, token["text"], [*marks, *_marks_of(token)])
        else:
            pieces.append(token)
    return pieces


# --- tree -> Markdown ---------------------------------------------------------------------------


def _children(node: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    content = node.get("content")
    if not isinstance(content, list):
        return []
    return [child for child in content if isinstance(child, dict)]


def _attrs(node: Mapping[str, Any]) -> Mapping[str, Any]:
    attrs = node.get("attrs")
    return attrs if isinstance(attrs, dict) else {}


def _text_of(value: object) -> str:
    return value if isinstance(value, str) else ""


class _Markdown:
    """The tree as Markdown, with every character Markdown would read as syntax escaped, so the
    writer reads back the same tree."""

    def blocks(self, children: Sequence[Mapping[str, Any]]) -> list[str]:
        lines: list[str] = []
        for _, _, block in self._rendered(children):
            if not block:
                continue
            if lines:
                lines.append("")
            lines.extend(block)
        return lines

    def _rendered(
        self, children: Sequence[Mapping[str, Any]]
    ) -> Iterator[tuple[str, Mapping[str, Any], list[str]]]:
        """Each block as `(kind, node, lines)`. A list right after a list of its own kind takes
        the other marker, so the two stay two lists."""
        previous: str | None = None
        alternate = False
        for child in children:
            kind = str(child.get("type"))
            alternate = kind == previous and not alternate
            yield kind, child, self.block(child, alternate=alternate)
            previous = kind

    def block(self, node: Mapping[str, Any], *, alternate: bool = False) -> list[str]:
        kind = node.get("type")
        content = _children(node)
        if kind == "paragraph":
            return self.paragraph(content)
        if kind == "heading":
            return [self._heading(content, _attrs(node))]
        if kind == "bulletList":
            return self._bullets(content, "*" if alternate else "-")
        if kind == "orderedList":
            return self._numbers(content, ")" if alternate else ".")
        if kind == "codeBlock":
            return _fenced(content, _attrs(node))
        if kind == "blockquote":
            quoted = self.blocks(content)
            return [f"> {line}" if line else ">" for line in quoted] or [">"]
        if kind == "rule":
            return ["---"]
        if kind == "table":
            return self._table(content)
        return []

    def paragraph(self, nodes: Sequence[Mapping[str, Any]]) -> list[str]:
        lines = _Line.split(_pieces(nodes))
        while lines and not lines[-1]:
            lines.pop()
        rendered = [_block_safe(_Line(line).render()) for line in lines]
        # An empty line inside a paragraph is a break of its own: a backslash at a line's end.
        return [line or "\\" for line in rendered]

    def _heading(self, content: Sequence[Mapping[str, Any]], attrs: Mapping[str, Any]) -> str:
        level = attrs.get("level")
        level = level if isinstance(level, int) and 1 <= level <= 6 else 1
        pieces = [_space_for_break(dict(piece)) for piece in _pieces(content)]
        text = _Line(_tidy(pieces)).render()
        if text.endswith("#"):
            text = text[:-1] + "\\#"
        return f"{'#' * level} {text}".rstrip()

    def _item_lines(self, item: Mapping[str, Any]) -> list[str]:
        lines: list[str] = []
        for index, (kind, _, block) in enumerate(self._rendered(_children(item))):
            if index == 0:
                lines.extend(block or [""])
                continue
            if not block:
                continue
            # A list cannot interrupt a paragraph with a bare marker; below an empty first line
            # there is no paragraph to interrupt.
            if (
                kind not in ("bulletList", "orderedList") or _BARE_MARKER.fullmatch(block[0])
            ) and lines != [""]:
                lines.append("")
            lines.extend(block)
        return lines or [""]

    def _bullets(self, items: Sequence[Mapping[str, Any]], marker: str) -> list[str]:
        lines: list[str] = []
        for item in items:
            body = self._item_lines(item)
            lines.append(f"{marker} {body[0]}".rstrip())
            lines.extend(f"  {line}" if line else "" for line in body[1:])
        return lines

    def _numbers(self, items: Sequence[Mapping[str, Any]], close: str) -> list[str]:
        lines: list[str] = []
        for number, item in enumerate(items, 1):
            marker = f"{number}{close}"
            body = self._item_lines(item)
            lines.append(f"{marker} {body[0]}".rstrip())
            pad = " " * (len(marker) + 1)
            lines.extend(f"{pad}{line}" if line else "" for line in body[1:])
        return lines

    def _table(self, rows: Sequence[Mapping[str, Any]]) -> list[str]:
        cells = [list(_children(row)) for row in rows]
        cells = [row for row in cells if row]
        if not cells:
            return []
        width = max(len(row) for row in cells)
        texts = [[self._cell(cell) for cell in row] + [""] * (width - len(row)) for row in cells]
        lines = [texts[0], ["---"] * width, *texts[1:]]
        return ["| " + " | ".join(row) + " |" for row in lines]

    def _cell(self, cell: Mapping[str, Any]) -> str:
        content = [node for paragraph in _children(cell) for node in _children(paragraph)]
        pieces = [_space_for_break(dict(piece)) for piece in _pieces(content)]
        return _Line(_tidy(pieces), in_table=True).render()


def _pieces(nodes: Sequence[Mapping[str, Any]]) -> list[Node]:
    pieces: list[Node] = []
    for node in nodes:
        if node.get("type") == "text":
            _add_text(pieces, _text_of(node.get("text")), _marks_of(node))
        else:
            pieces.append(dict(node))
    return _tidy(pieces)


def _fenced(content: Sequence[Mapping[str, Any]], attrs: Mapping[str, Any]) -> list[str]:
    text = "".join(_text_of(node.get("text")) for node in content if node.get("type") == "text")
    language = _text_of(attrs.get("language"))
    if not _LANGUAGE.fullmatch(language):
        language = ""
    runs = [len(run) for run in re.findall(r"`+", text)]
    fence = "`" * max(3, max(runs, default=0) + 1)
    return [fence + language, *(text.split("\n") if text else []), fence]


# --- one line of inline Markdown ----------------------------------------------------------------


def _punct(char: str) -> bool:
    return isMdAsciiPunct(ord(char)) or isPunctChar(char)


def _space(char: str) -> bool:
    return isWhiteSpace(ord(char))


def _word(char: str) -> bool:
    """Neither whitespace nor punctuation, as Markdown judges a delimiter's neighbours."""
    return not _space(char) and not _punct(char)


def _escaped(text: str) -> str:
    out: list[str] = []
    for index, char in enumerate(text):
        if char in _ESCAPED:
            out.append("\\" + char)
        elif char == "<" and _AUTOLINK_AFTER.match(text, index + 1):
            out.append("\\<")
        elif char == "&" and _ENTITY.match(text, index):
            out.append("\\&")
        else:
            out.append(char)
    return "".join(out)


def _entity(char: str) -> str:
    return f"&#{ord(char)};"


def _edges(line: str) -> str:
    """Whitespace at either end of a line as entities: Markdown and Jira both strip it there."""
    core = line.strip()
    if core == line:
        return line
    if not core:
        return "".join(_entity(char) for char in line)
    lead = line[: len(line) - len(line.lstrip())]
    trail = line[len(line.rstrip()) :]
    return "".join(map(_entity, lead)) + core + "".join(map(_entity, trail))


def _block_safe(line: str) -> str:
    """`line` with nothing at its start that Markdown would read as the start of a block."""
    if line[:1] in ("#", ">", "-", "+", "=") or _DELIMITER_ROW.fullmatch(line):
        return "\\" + line
    ordinal = _ORDINAL_START.match(line)
    if ordinal is not None:
        return f"{ordinal[1]}\\{ordinal[2]}{line[ordinal.end() :]}"
    return line


def _destination(href: str) -> str:
    safe = "".join(
        f"%{ord(char):02X}" if char in " <>\\" or ord(char) < 0x20 or ord(char) == 0x7F else char
        for char in href
    )
    safe = _ENTITY.sub(lambda found: "\\" + found[0], safe)
    return f"<{safe}>" if not safe or "(" in safe or ")" in safe else safe


def _code_span(text: str, *, in_table: bool) -> str:
    text = text.replace("\n", " ")
    if in_table:
        text = text.replace("|", "\\|")
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    # markdown-it-py strips one space from each end when `strip()`, which also takes a
    # no-break space, leaves something.
    pad = (
        " "
        if text.startswith("`")
        or text.endswith("`")
        or (text.startswith(" ") and text.endswith(" ") and text.strip())
        else ""
    )
    return f"{fence}{pad}{text}{pad}{fence}"


class _Line:
    """One line of inline pieces rendered as Markdown. Marks open as late and close as early as
    they can, the longest run outermost, and a delimiter whose neighbours Markdown would not let
    open or close gets one of them written as an entity. A `*` run opened right after a `*` run
    closed would read as one run, so it opens with `_` instead."""

    def __init__(self, pieces: Sequence[Mapping[str, Any]], *, in_table: bool = False) -> None:
        self._pieces = list(pieces)
        self._in_table = in_table
        self._out: list[str] = []
        self._fix_next = False
        self._star_closed = False
        self._used: dict[tuple[str, str], str] = {}

    @staticmethod
    def split(pieces: Sequence[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
        lines: list[list[Mapping[str, Any]]] = [[]]
        for piece in pieces:
            if piece.get("type") == "hardBreak":
                lines.append([])
            else:
                lines[-1].append(piece)
        return lines

    def render(self) -> str:
        stack: list[tuple[str, str]] = []
        pieces = self._pieces
        for index, piece in enumerate(pieces):
            wanted = _keys(piece)
            stale = next((at for at, key in enumerate(stack) if key not in wanted), None)
            if stale is not None:
                while len(stack) > stale:
                    self._close(stack.pop())
            opening = [key for key in wanted if key not in stack]
            opening.sort(key=lambda key: (-_run(pieces, index, key), _MARK_ORDER[key[0]]))
            content = self._content(piece)
            for at, key in enumerate(opening):
                follows = _opener(opening[at + 1]) if at + 1 < len(opening) else content
                self._open(key, follows)
                stack.append(key)
            self._emit(content)
        while stack:
            self._close(stack.pop())
        return _edges("".join(self._out))

    def _content(self, piece: Mapping[str, Any]) -> str:
        text = _text_of(piece.get("text"))
        if piece.get("type") == "raw":
            return text.replace("|", "\\|") if self._in_table else text
        if _has(piece, "code"):
            return _code_span(text, in_table=self._in_table)
        return _escaped(text)

    def _last(self) -> str:
        for chunk in reversed(self._out):
            if chunk:
                return chunk[-1]
        return " "

    def _emit(self, content: str) -> None:
        if self._fix_next and content and _word(content[0]):
            content = _entity(content[0]) + content[1:]
        self._fix_next = self._star_closed = False
        self._out.append(content)

    def _open(self, key: tuple[str, str], follows: str) -> None:
        delimiter = _opener(key)
        if key[0] == "link":
            if self._last() == "!":
                self._rewrite_last("\\!")
        elif self._star_closed and key[0] in ("strong", "em"):
            delimiter = "_" * len(delimiter)
        elif follows and _punct(follows[0]) and _word(self._last()):
            self._rewrite_last(_entity(self._last()))
        self._used[key] = delimiter
        self._fix_next = self._star_closed = False
        self._out.append(delimiter)

    def _close(self, key: tuple[str, str]) -> None:
        if key[0] == "link":
            self._fix_next = self._star_closed = False
            self._out.append(f"]({_destination(key[1])})")
            return
        delimiter = self._used.pop(key, _DELIMITERS[key[0]])
        # `_` cannot close before a letter or digit; `*` cannot after punctuation either.
        self._fix_next = delimiter[0] == "_" or _punct(self._last())
        self._star_closed = delimiter[0] == "*"
        self._out.append(delimiter)

    def _rewrite_last(self, replacement: str) -> None:
        for at in range(len(self._out) - 1, -1, -1):
            if self._out[at]:
                self._out[at] = self._out[at][:-1] + replacement
                return


def _keys(piece: Mapping[str, Any]) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    for mark in _marks_of(piece):
        kind = mark["type"]
        if kind == "link":
            keys.append(("link", str(mark["attrs"]["href"])))
        elif kind in _FORMATTING:
            keys.append((kind, ""))
    return keys


def _opener(key: tuple[str, str]) -> str:
    return "[" if key[0] == "link" else _DELIMITERS[key[0]]


def _run(pieces: Sequence[Mapping[str, Any]], start: int, key: tuple[str, str]) -> int:
    length = 0
    for piece in pieces[start:]:
        if key not in _keys(piece):
            break
        length += 1
    return length
