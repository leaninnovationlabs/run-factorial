"""Markdown to Jira Data Center's wiki markup and back.

Factorial writes Markdown and Jira stores wiki markup. A body converted once and read back
converts to the same markup again (the fixed point), so a comment reads back as `inert_comment`
showed it and a predicate that looks for it finds it unchanged. What Factorial writes mentions,
embeds and runs nothing: every character Jira reads as syntax is escaped. What a person writes
in Jira reads as Markdown that keeps every word of its text, however odd, in time linear in its
length.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from orchestrator.adapters.bindings import marker_line
from orchestrator.api.services.intake import (
    _issue_body,  # pyright: ignore[reportPrivateUsage]
    _marker,  # pyright: ignore[reportPrivateUsage]
)
from orchestrator.jira.wiki import markdown_to_wiki, normalized, wiki_to_markdown

BODY = "Let people sign in with their work account."
QUICK_ACTIONS = (
    "## Verdict\n/label ~x\n  /close\n\t/unlabel ~triage\n/assign @acc-1\nok\n```\n/keep\n```"
)
MARKED = _issue_body("Asked.", "alice", "factorial-request:1:0123456789abcdef")

CORPUS: list[str] = [
    "first",
    "hello",
    BODY,
    "## Verdict\n\nok",
    QUICK_ACTIONS,
    MARKED,
    "",
    "# H1\n\n### H3\n\n###### H6",
    "plain paragraph\nwith a soft break",
    "- a\n- b\n- c",
    "1. one\n2. two",
    "3. three\n4. four",
    "100. hundred\n101. next",
    "- a\n  - b\n    - c\n      - d",
    "1. a\n   1. b\n      1. c",
    "- a\n\n  b\n- c",
    "- - nested first",
    "+ plus\n+ list",
    "- a\n* b",
    "1. a\n1) b",
    "```python\nprint('x')\n```",
    "````\n```\n````",
    "~~~\ntilde fence\n~~~",
    "    indented code\n    block",
    "> quoted\n> text",
    "> - a\n> - b",
    "> > nested quote",
    "> # heading in a quote",
    "- # heading in an item\n- > quote in an item\n- ---",
    "a\n\n---\n\nb",
    "Setext\n===\n\nOther\n---",
    "| a | b |\n| --- | :-: |\n| 1 | 2 |\n| 3 | `x\\|y` |",
    "| only |\n| --- |",
    "- | a | b |\n  | --- | --- |\n  | 1 | 2 |",
    "**strong** *em* `code` ~~strike~~ [link](https://x.test)",
    "***both*** and **a *b* c**",
    "**a `b` c**",
    "``a`b``",
    "`` ` ``",
    "[a](https://x.test/a_(b))",
    "[ref][r]\n\n[r]: https://x.test/r",
    "Hello![a](https://x.test)",
    "snake_case and 2*3*4 and a*b",
    "\\*not em\\* and \\_not\\_",
    "**Note:**text",
    "\\# not a heading\n1\\. not a list\n\\> not a quote\n\\- not an item",
    "ends with a backslash\\\nnext",
    "line one\r\nline two\r\n",
    "tab\tinside\n\tleading tab",
    "hard  \nbreak",
    "<b>x</b> &amp; &copy; &#35; <https://x.test>",
    "x <a@b.test> y",
    "[~accountid:abc] @alice /label ~x",
    "![alt](https://x.test/i.png) and ![](https://x.test/j.png)",
    "- [ ] not a task in commonmark",
    "a \\| b\n\\--- \\| ---",
    "trailing #\n\n# Heading #",
    "**a&#32;**b and *&#32;c*",
    ">",
    "two\nlines\n===",
    "a | b\n:-",
    "<http://x.test/&#32;>",
    "- a\n   1) -",
    "1. 11. x",
    "- >\n  text",
    "\u00a0",
    "a\n\n\u00a0",
    "_b_**&**=",
    "` \u00a0 `",
    "999999999. a\n1. b",
    "See [`auth.py`](https://x.test/auth.py) and **[b `c`](https://x.test)**",
    "[https://x.test/a%20b](https://x.test/a%20b)",
    "a\\\n\\\nb",
]

#: Markdown whose TEXT is Jira syntax: none of it is Markdown syntax.
INERT = [
    r"[~admin] look",
    r"{html}<b>x</b>{html}",
    r"!https://tracker.example/p.png!",
    r"h1. Big",
    r"bq. quoted",
    r"\---",
    r"a \\ b",
    r"[^secret.pdf]",
    r"a | b",
    r"{color:red}x{color}",
    r"\* not a list",
    r"\# not a heading",
    r"{noformat}x",
    r"{code:java}x",
    r"\----",
    r"\&#92; and \&copy;",
]

_MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
#: A macro tag: skips an escaped brace and the braces of `{{x}}`.
_MACRO = re.compile(r"(?<!\\)(?<!\{)\{(?!\{)([^}\s]*)\}")
_PUNCTUATION_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")


def _plain(text: str) -> str:
    """`text` without a backslash before ASCII punctuation, the one way two Markdown spellings of
    the same text differ."""
    return _PUNCTUATION_ESCAPE.sub(r"\1", text)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9]+", text))


@pytest.mark.parametrize("text", CORPUS)
def test_round_trip_is_a_fixed_point(text: str) -> None:
    once = markdown_to_wiki(text)
    assert markdown_to_wiki(wiki_to_markdown(once)) == once


def test_the_corpus_is_large_enough() -> None:
    assert len(CORPUS) >= 40


@pytest.mark.parametrize("text", ["first", "hello", BODY, "## Verdict\n\nok"])
def test_plain_bodies_read_back_as_written(text: str) -> None:
    assert normalized(text) == text


def test_the_marker_line_stays_last() -> None:
    marker = _marker(1)

    shown = normalized(_issue_body("Asked.", "alice", marker))

    assert shown.rstrip().splitlines()[-1] == marker_line(marker)


def test_a_comment_reads_back_as_it_was_shown() -> None:
    """`inert_comment` is `normalized(body)`, and polling reads the stored markup back: the two
    must be the same text, or a predicate never finds the comment."""
    for text in CORPUS + INERT:
        shown = normalized(text)
        assert normalized(shown) == shown, text


@pytest.mark.parametrize("text", INERT + CORPUS)
def test_nothing_written_is_live_markup(text: str) -> None:
    # Jira renders nothing inside {code} or {noformat}, so only the text outside them is checked.
    wiki = re.sub(
        r"(?<!\\)\{(code|noformat)[^}]*\}.*?\{\1\}", "", markdown_to_wiki(text), flags=re.S
    )
    tokens = _MARKDOWN.parse(text)
    assert "[~" not in wiki and "[^" not in wiki
    assert not re.search(r"(?<!\\)!\S", wiki)
    assert all(re.fullmatch(r"code(:\S*)?|noformat|quote|[*_-]", m) for m in _MACRO.findall(wiki))
    lines = wiki.splitlines()
    assert not any(line.startswith("bq. ") for line in lines)
    headings = sum(token.type == "heading_open" for token in tokens)
    assert sum(bool(re.match(r"h[1-6]\. ", line)) for line in lines) <= headings
    if not any(token.type in {"bullet_list_open", "ordered_list_open"} for token in tokens):
        assert not any(re.match(r"[*#-]+ ", line) for line in lines)
    if not any(token.type == "hr" for token in tokens):
        assert "----" not in lines


@pytest.mark.parametrize("text", INERT)
def test_jira_syntax_in_a_comment_reads_back_as_the_text(text: str) -> None:
    assert _plain(normalized(text)) == _plain(text)


def test_a_person_s_text_reads_as_markdown() -> None:
    text = (Path(__file__).parent / "fixtures/jira_wiki_person.txt").read_text()
    attachments = {
        "screenshot.png": "https://jira.acme.example/secure/attachment/10001/screenshot.png",
        "report.pdf": "https://jira.acme.example/secure/attachment/10002/report.pdf",
    }

    shown = wiki_to_markdown(text, image_url=attachments.get)

    assert shown == (
        "## Login is slow\n"
        "\n"
        "Hi @bob, the **login** page *really* hangs in `auth.py`, ~~not~~ always. See "
        "[the runbook](https://acme.example/runbook) and "
        "<https://jira.acme.example/browse/ABC-7>.\n"
        "A new sup and sub, *cited*, **mid**word, a \\*star\\* \u00a9 & done.\n"
        "Line one\n"
        "Line two\n"
        "\n"
        "> Do not restart the cache.\n"
        "\n"
        "> Quoted **once**.\n"
        "\n"
        "**Steps**\n"
        "\n"
        "1. Open the page\n"
        "   - as a guest\n"
        "2. Wait\n"
        "\n"
        "Red text stays.\n"
        "\n"
        "````python\n"
        "def login():\n"
        "    return ```slow```\n"
        "````\n"
        "\n"
        "```\n"
        "raw *text* [~bob]\n"
        "```\n"
        "\n"
        "| Browser | Seconds |\n"
        "| --- | --- |\n"
        "| Firefox \\| ESR | 12 |\n"
        "| [docs](https://x.test/a) | `x\\|y` |\n"
        "\n"
        "---\n"
        "\n"
        "![screenshot.png](https://jira.acme.example/secure/attachment/10001/screenshot.png)"
        " and (image: diagram.png) and ![](https://cdn.example/x.png)\n"
        "See [report.pdf](https://jira.acme.example/secure/attachment/10002/report.pdf)"
        " and missing.pdf."
    )


@pytest.mark.parametrize(
    "junk",
    [
        "{code}unclosed",
        "{color:red}x",
        "*" * 30_000,
        "{{",
        "\n".join("*" * n + " x" for n in range(1, 5001)),
        "|a|{panel}b{panel}|",
        "[~",
        "!",
        "[|]",
        "[" * 20_000 + "]",
        "{{" * 20_000,
        "!a" * 20_000,
        "{panel:title=deep}\n" * 5_000 + "kept",
        "{quote}\n" * 5_000 + "kept",
        "{panel}\n{quote}\n" * 3_000 + "kept",
        "* a\n*# b\n*#* c\n# d",
        "(/) done (x) not (!)",
        "Done!Next|keep this! here",
        "[|~bob] said",
        "[a|~~x~~] z",
        # Parameters that only nearly read as an image's: no backtracking may multiply them.
        "See !x.png|" + ",".join(["a=   "] * 40) + "|! please",
        "See !x.png|a=" + " " * 32_000 + "|! please",
        # Tags never closed, past Jira's default text limit, as an administrator can raise it.
        "{code:" * 10_922,
        "{color:" * 9_362,
        "{panel:" * 9_362,
    ],
)
def test_odd_text_keeps_its_words_and_never_raises(junk: str) -> None:
    start = time.monotonic()
    out = wiki_to_markdown(junk)
    assert time.monotonic() - start < 1.0
    # A macro's name and parameters are markup, not words.
    assert _words(re.sub(r"\{[a-z]+(?::[^}]*)?\}", " ", junk)) <= _words(out)


def test_an_image_resolves_through_image_url() -> None:
    url = "https://jira.acme.example/secure/attachment/10001/shot.png"

    assert wiki_to_markdown("!shot.png|thumbnail!", image_url={"shot.png": url}.get) == (
        f"![shot.png]({url})"
    )
    assert wiki_to_markdown("!shot.png!") == "(image: shot.png)"
    assert wiki_to_markdown("!https://h.example/x.png!") == "![](https://h.example/x.png)"


def test_a_mention_reads_as_a_name_and_notifies_nobody() -> None:
    shown = wiki_to_markdown("ask [~bob] or [Bob|~bob]")

    assert shown == "ask @bob or Bob"
    assert "[~" not in markdown_to_wiki(shown)


def test_whitespace_at_a_mark_s_edge_moves_outside_it() -> None:
    assert markdown_to_wiki("**&#32;login** page") == "&#32;*login* page"


def test_a_mark_against_a_letter_takes_the_braced_form() -> None:
    assert markdown_to_wiki("**mid**word and x*y*z") == "{*}mid{*}word and x{_}y{_}z"


def test_a_link_jira_could_follow_somewhere_unsafe_is_its_text() -> None:
    assert markdown_to_wiki("[a](<https://x.test/a b|c!>) [b](/relative) [c](~admin)") == (
        "[a|https://x.test/a%20b%7Cc%21] b c"
    )


def test_a_link_on_monospace_text_keeps_its_address() -> None:
    wiki = "[{{auth.py}}|https://x.test/auth.py]"

    assert markdown_to_wiki("[`auth.py`](https://x.test/auth.py)") == wiki
    assert wiki_to_markdown(wiki) == "[`auth.py`](https://x.test/auth.py)"


def test_an_empty_line_in_a_paragraph_is_a_forced_break() -> None:
    """An empty line would end the paragraph, so a break beside one is `\\\\` instead."""
    assert markdown_to_wiki("a\\\n\\\nb") == "a\\\\\\\\b"


@pytest.mark.parametrize(
    ("markdown", "wiki"),
    [
        ("```python\nx = 1\n```", "{code:python}\nx = 1\n{code}"),
        ("```\n{code}\n```", "{noformat}\n{code}\n{noformat}"),
        ("```\n{code}\n{noformat}\n```", "{{\\{code\\}}}\n{{\\{noformat\\}}}"),
        ("> ```\n> {quote}\n> ```", "{quote}\n{{\\{quote\\}}}\n{quote}"),
    ],
)
def test_code_never_closes_early(markdown: str, wiki: str) -> None:
    assert markdown_to_wiki(markdown) == wiki


@pytest.mark.parametrize("junk", [None, 3, [], {"type": "doc"}])
def test_junk_is_empty(junk: object) -> None:
    assert wiki_to_markdown(junk) == ""
