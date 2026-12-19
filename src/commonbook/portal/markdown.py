# SPDX-License-Identifier: AGPL-3.0-or-later
"""Markdown from repositories to HTML that cannot run anything.

The text comes from repositories many people can write to, so it is hostile until shown otherwise. markdown-it-py
(CommonMark, raw HTML off) only parses; the HTML is written here, from an allow-list of token types, with every text
and attribute value escaped. What is not on the list becomes escaped text, so a token type a later version of the
library adds cannot slip through. Links keep only http, https, mailto and relative targets (not "//host"); images
become their alt text in a span (nothing for an empty one), so a page never loads anything from elsewhere. No
attribute from the text is written but href (and start on an ordered list): no class, id, style or event handler.
The only other attributes are constants of this module: a table or a code block sits in a scroll region a keyboard
can reach (WRAP), named by a text from text.py. The page's Content-Security-Policy is the second layer.
"""
from __future__ import annotations

import html
import re
import time

from markdown_it import MarkdownIt
from markdown_it.token import Token

from ..indexer.detect import clean_text
from .text import t as text_of

TEXT_MAX = 100_000  # characters of one document that are rendered; the rest is cut with a note
# markdown-it-py parses in time that grows with the length, but some text costs far more per character than prose:
# 60,000 characters of "![" take about 1.6 s, 100 times as long as prose. So a document is formatted only up to
# FORMAT_MAX characters (at most about 0.8 s of that kind of text) and a batch of documents (one refresh of the
# portal's content) gets FORMAT_SECONDS in all; what is over either is shown as plain text.
FORMAT_MAX = 32_000
FORMAT_SECONDS = 5.0
HREF_MAX = 2000
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
SCHEMES = frozenset({"http", "https", "mailto"})
# Block and inline tags written for the token types of the same name (`<type>_open` and `<type>_close`).
_TAGS = {"paragraph": "p", "bullet_list": "ul", "ordered_list": "ol", "list_item": "li", "blockquote": "blockquote",
         "table": "table", "thead": "thead", "tbody": "tbody", "tr": "tr", "th": "th", "td": "td",
         "em": "em", "strong": "strong", "s": "s"}
# Wide tables and code scroll sideways inside a region of their own that takes keyboard focus (WCAG 2.1.1, 1.4.10).
WRAP = '<div class="table-wrap{cls}" role="region" tabindex="0" aria-label="{label}">'


def safe_href(url: object) -> bool:
    """Whether a link target may be written: http, https or mailto, or relative to this site. Refused: any other
    scheme (javascript:, data:, vbscript:, file:), a protocol-relative "//host" or "\\host", and anything with
    whitespace, quotes, angle brackets or a backslash in it."""
    if not isinstance(url, str) or not url or len(url) > HREF_MAX:
        return False
    if any(c.isspace() or c in "\"'<>\\`" or ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    scheme = _SCHEME.match(url)
    if scheme:
        return scheme.group(1).lower() in SCHEMES
    return not url.startswith("//")


def _parser() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False, "maxNesting": 20})
    md.enable(["table", "strikethrough"])
    md.disable(["html_block", "html_inline"])
    md.validateLink = safe_href  # type: ignore[method-assign]  # a refused target stays text, not a link
    return md


_MD = _parser()


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _plain(tokens: list[Token] | None) -> str:
    """The text of inline tokens without any markup, for an image's alt text."""
    out = []
    for t in tokens or []:
        if t.type in ("text", "code_inline"):
            out.append(t.content)
        elif t.children:
            out.append(_plain(t.children))
    return "".join(out)


def _inline(tokens: list[Token] | None) -> str:
    out: list[str] = []
    links: list[bool] = []  # per open link: whether an <a> was written for it
    for t in tokens or []:
        kind = t.type
        if kind == "text":
            out.append(_esc(t.content))
        elif kind == "code_inline":
            out.append(f"<code>{_esc(t.content)}</code>")
        elif kind == "softbreak":
            out.append("\n")
        elif kind == "hardbreak":
            out.append("<br>\n")
        elif kind == "link_open":
            href = t.attrGet("href")
            ok = safe_href(href)
            links.append(ok)
            if ok:
                out.append(f'<a href="{_esc(str(href))}" rel="nofollow noopener noreferrer">')
        elif kind == "link_close":
            if links.pop() if links else False:
                out.append("</a>")
        elif kind == "image":
            alt = _plain(t.children).strip()
            if alt:
                out.append(f'<span class="img-alt">[{_esc(text_of("markdown_image"))}: {_esc(alt)}]</span>')
        elif kind.endswith(("_open", "_close")) and kind.rsplit("_", 1)[0] in _TAGS:
            tag = _TAGS[kind.rsplit("_", 1)[0]]
            out.append(f"<{tag}>" if kind.endswith("_open") else f"</{tag}>")
        elif t.children:
            out.append(_inline(t.children))
        elif t.content:
            out.append(_esc(t.content))
    out.extend("</a>" for ok in links if ok)  # links left open by a malformed stream
    return "".join(out)


def _level(token: Token) -> int:
    return int(token.tag[1:]) if token.tag[1:].isdigit() else 6


class Budget:
    """Seconds of formatting left for a batch of documents."""

    def __init__(self, seconds: float = FORMAT_SECONDS):
        self.left = seconds


def plain(text: str) -> str:
    """A text as escaped paragraphs, without any formatting: for a document too long or too costly to format."""
    text = clean_text(text if isinstance(text, str) else "")
    cut = len(text) > TEXT_MAX
    blocks = [b.strip("\n") for b in re.split(r"\n[ \t]*\n", text[:TEXT_MAX]) if b.strip()]
    out = [f"<p>{_esc(text_of('markdown_plain'))}</p>\n"]
    out += [f"<p>{_esc(b).replace(chr(10), '<br>' + chr(10))}</p>\n" for b in blocks]
    if cut:
        out.append(f"<p>{_esc(text_of('markdown_cut'))}</p>\n")
    return "".join(out)


def format_doc(text: str, top: int = 2, budget: Budget | None = None) -> tuple[str, str]:
    """(HTML, how): render() when the text is at most FORMAT_MAX characters and the budget has time left, else
    plain(); how is "markdown", "too long" or "out of time". The time render() took is taken from the budget."""
    if len(text) > FORMAT_MAX:
        return plain(text), "too long"
    if budget is not None and budget.left <= 0:
        return plain(text), "out of time"
    start = time.perf_counter()
    out = render(text, top)
    if budget is not None:
        budget.left -= time.perf_counter() - start
    return out, "markdown"


def render(text: str, top: int = 2) -> str:
    """Markdown as safe HTML. The document's highest heading becomes <h{top}> and the others keep their depth below
    it (at most h6), so headings follow on from the page's own and skip no level."""
    text = clean_text(text if isinstance(text, str) else "")
    cut = len(text) > TEXT_MAX
    if cut:
        text = text[:TEXT_MAX]
    tokens = _MD.parse(text)
    shift = top - min((_level(t) for t in tokens if t.type == "heading_open"), default=top)
    out: list[str] = []
    for t in tokens:
        kind = t.type
        if kind == "inline":
            out.append(_inline(t.children))
        elif kind in ("heading_open", "heading_close"):
            level = max(1, min(_level(t) + shift, 6))
            out.append(f"<h{level}>" if kind == "heading_open" else f"</h{level}>\n")
        elif kind in ("fence", "code_block"):
            wrap = WRAP.format(cls=" code", label=_esc(text_of("markdown_code")))
            out.append(f"{wrap}<pre><code>{_esc(t.content)}</code></pre></div>\n")
        elif kind in ("table_open", "table_close"):
            wrap = WRAP.format(cls="", label=_esc(text_of("markdown_table")))
            out.append(f"{wrap}<table>" if kind == "table_open" else "</table></div>\n")
        elif kind == "hr":
            out.append("<hr>\n")
        elif kind == "ordered_list_open":
            start = t.attrGet("start")
            number = start if isinstance(start, int) else int(start) if isinstance(start, str) and start.isdigit() else 1
            out.append(f'<ol start="{min(number, 10**9)}">' if number != 1 else "<ol>")
        elif kind.endswith(("_open", "_close")) and kind.rsplit("_", 1)[0] in _TAGS:
            if kind.startswith("paragraph") and t.hidden:
                continue  # a tight list item: its text without <p>
            tag = _TAGS[kind.rsplit("_", 1)[0]]
            out.append(f"<{tag}>" if kind.endswith("_open") else f"</{tag}>\n")
        elif t.content:
            out.append(f"<p>{_esc(t.content)}</p>\n")
    if cut:
        out.append(f"<p>{_esc(text_of("markdown_cut"))}</p>\n")
    return "".join(out)
