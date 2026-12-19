# SPDX-License-Identifier: AGPL-3.0-or-later
"""The portal's Markdown against hostile text: nothing a repository writes may become a tag, attribute or link that
can run or load something."""
from __future__ import annotations

import time
from html.parser import HTMLParser

import pytest

from commonbook.portal.content import FILE_MAX
from commonbook.portal.markdown import FORMAT_MAX, TEXT_MAX, Budget, format_doc, render, safe_href

ALLOWED_TAGS = {"p", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "table", "thead", "tbody", "tr",
                "th", "td", "em", "strong", "s", "code", "pre", "hr", "br", "a", "div", "span"}
ALLOWED_ATTRS = {"a": {"href", "rel"}, "ol": {"start"}}
# The only div and span the renderer writes, with every attribute pinned to its value: the keyboard-reachable scroll
# region around a table or a code block, and an image's alt text. Never anything from the text.
PINNED = {
    "div": [{"class": "table-wrap", "role": "region", "tabindex": "0", "aria-label": "Table, scrolls sideways"},
            {"class": "table-wrap code", "role": "region", "tabindex": "0", "aria-label": "Code, scrolls sideways"}],
    "span": [{"class": "img-alt"}],
}


class _Check(HTMLParser):
    """Every tag and attribute in rendered output, and every href."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))

    handle_startendtag = handle_starttag


def _safe(out: str) -> _Check:
    parser = _Check()
    parser.feed(out)
    parser.close()
    for tag, attrs in parser.tags:
        assert tag in ALLOWED_TAGS, (tag, out)
        if tag in PINNED:
            assert attrs in PINNED[tag], (tag, attrs, out)
        else:
            assert set(attrs) <= ALLOWED_ATTRS.get(tag, set()), (tag, attrs, out)
        if tag == "a":
            assert safe_href(attrs["href"]), attrs
            assert attrs["rel"] == "nofollow noopener noreferrer"
    lowered = out.lower()
    for bad in ("<script", "<img", "<iframe", "<svg", "<object", "<embed", "<style", "<form", "<input", "<meta",
                "<link", "<base", "<b "):
        assert bad not in lowered, (bad, out)
    return parser


HOSTILE = [
    "<script>alert(1)</script>",
    "<SCRIPT SRC=//evil.example/x.js></SCRIPT>",
    '<img src=x onerror="alert(1)">',
    "<svg onload=alert(1)>",
    '<iframe src="https://evil.example"></iframe>',
    '<a href="javascript:alert(1)">click</a>',
    "<style>body{display:none}</style>",
    "<!-- comment --><b onmouseover=alert(1)>x</b>",
    '<div style="background:url(javascript:alert(1))">x</div>',
    "[click](javascript:alert(1))",
    "[click](JaVaScRiPt:alert(1))",
    "[click](  javascript:alert(1)  )",
    "[click](java\tscript:alert(1))",
    "[click](&#106;avascript:alert(1))",
    "[click](&#x6A;avascript&#x3A;alert(1))",
    "[click](javascript&colon;alert(1))",
    "[click](vbscript:msgbox(1))",
    "[click](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)",
    "[click](data:image/png;base64,iVBORw0KGgo=)",
    "[click](file:///etc/passwd)",
    "[click](//evil.example/path)",
    "[click](/\\evil.example)",
    "[click](\\\\evil.example)",
    '[click](https://ok.example "onmouseover=alert(1)")',
    '[click](https://ok.example" onmouseover="alert(1))',
    "<javascript:alert(1)>",
    "<https://ok.example/?q=<script>>",
    "![x](javascript:alert(1))",
    '![x" onerror="alert(1)](https://evil.example/x.png)',
    "![tracking pixel](https://evil.example/pixel.png)",
    "[ref]\n\n[ref]: javascript:alert(1)",
    "[ref]\n\n[ref]: https://ok.example 'title'",
    "*[nested **[link](javascript:alert(1))** inside]*",
    "[outer [inner](javascript:x)](https://ok.example)",
    "`<script>alert(1)</script>`",
    "```html\n<script>alert(1)</script>\n```",
    "```\" onmouseover=\"alert(1)\n</code></pre><script>alert(1)</script>\n```",
    "&lt;script&gt;alert(1)&lt;/script&gt;",
    "&#60;script&#62;alert(1)&#60;/script&#62;",
    "| a | b |\n|:--|--:|\n| <script>x</script> | [y](javascript:z) |",
    "# heading <script>alert(1)</script>",
    "> quote <img src=x onerror=alert(1)>",
    "1. one\n2. <iframe>",
    "2147483648. start number",
    "‮evil‬ zero​width \x00nul \x1b[31mred",
    "<scr<script>ipt>alert(1)</script>",
    "[a](https://ok.example/<script>)",
    "[a](<javascript:alert(1)>)",
    "[a](mailto:someone@example.org)",
]


@pytest.mark.parametrize("text", HOSTILE)
def test_hostile_text_renders_without_anything_that_can_run(text):
    out = render(text)
    hrefs = [attrs["href"] for tag, attrs in _safe(out).tags if tag == "a"]
    # Off-site only to the one harmless host of the corpus; a relative link stays on this site ("/%5Cevil.example"
    # is a path here: only a literal backslash would count as a slash in a browser).
    assert all(h.lower().startswith(("https://ok.example", "mailto:")) or (":" not in h and not h.startswith("//"))
               for h in hrefs), hrefs


def test_raw_html_is_shown_as_text():
    out = render('<script>alert(1)</script> and <b onclick="x()">bold</b>')
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "&lt;b onclick=&quot;x()&quot;&gt;bold&lt;/b&gt;" in out


def test_good_markdown_keeps_its_shape():
    out = render("# Title\n\nSome *em* and **strong** and `code`.\n\n- [site](https://ok.example/a?b=1&c=2)\n"
                 "- [mail](mailto:a@example.org)\n- [page](/portal/faq)\n- [anchor](#top)\n\n> quote\n\n---\n\n"
                 "| h |\n|---|\n| c |\n\n3. three\n4. four\n\n~~old~~")
    assert "<h2>Title</h2>" in out and "<em>em</em>" in out and "<strong>strong</strong>" in out
    assert '<a href="https://ok.example/a?b=1&amp;c=2" rel="nofollow noopener noreferrer">site</a>' in out
    assert '<a href="mailto:a@example.org"' in out and '<a href="/portal/faq"' in out and '<a href="#top"' in out
    assert "<blockquote>" in out and "<hr>" in out and "<table>" in out and "<td>c</td>" in out
    assert '<ol start="3">' in out and "<s>old</s>" in out
    _safe(out)


def test_refused_links_keep_their_text():
    out = render("[click here](javascript:alert(1)) and [there](//evil.example)")
    assert "click here" in out and "there" in out and "<a" not in out


def test_images_become_their_description():
    out = render("![a diagram of <the> flow](https://evil.example/x.png)")
    assert "<img" not in out and "a diagram of &lt;the&gt; flow" in out and "evil.example" not in out


def test_headings_follow_on_from_the_page_and_skip_no_level():
    assert render("# a\n\n## b") == "<h2>a</h2>\n<h3>b</h3>\n"
    assert render("### a\n\n#### b", 3) == "<h3>a</h3>\n<h4>b</h4>\n"  # a document that starts at ###
    assert "<h6>f</h6>" in render("# a\n\n###### f", 2)  # deeper than h6 stays h6
    assert render("plain") == "<p>plain</p>\n"


def test_invisible_and_control_characters_are_removed():
    out = render("a‮b​c\x00d\x1be")
    assert "‮" not in out and "​" not in out and "\x00" not in out and "\x1b" not in out


@pytest.mark.parametrize("text", [
    "[" * 50_000, "*" * 50_000, "_a" * 30_000, ">" * 20_000 + " deep", "- " * 20_000 + "x", "`" * 40_000,
    "<" * 50_000, "&" * 50_000, "![" * 30_000, "[a](" * 20_000, "x\n" * 60_000, "| a " * 20_000 + "|\n|---|",
])
def test_very_long_or_deeply_nested_input_renders_quickly(text):
    started = time.monotonic()
    _safe(render(text))
    assert time.monotonic() - started < 10


PATHOLOGICAL = ["[", "*", "_a", ">", "- ", "`", "<", "&", "![", "[a](", "x\n", "| a ", "*_", "[a]: "]
FORMAT_DOC_SECONDS = 1.5  # per document, whatever it holds; about 0.8 s for the worst found, on a laptop


@pytest.mark.parametrize("unit", PATHOLOGICAL)
def test_one_document_formats_within_a_bound_whatever_it_holds(unit):
    for size in (FORMAT_MAX, FILE_MAX):  # just formatted, and the largest file the portal reads
        text = (unit * (size // len(unit) + 1))[:size]
        started = time.perf_counter()
        out, how = format_doc(text)
        assert time.perf_counter() - started < FORMAT_DOC_SECONDS, (unit, size)
        _safe(out)
        assert how == ("markdown" if size <= FORMAT_MAX else "too long")


def test_a_batch_stops_formatting_when_its_budget_is_spent():
    budget = Budget(0.5)
    slow = "![" * (FORMAT_MAX // 2)
    started = time.perf_counter()
    hows = [format_doc(slow, 2, budget)[1] for _ in range(6)]
    assert time.perf_counter() - started < 0.5 + 2 * FORMAT_DOC_SECONDS
    assert hows[0] == "markdown" and hows[-1] == "out of time"


def test_plain_text_is_escaped_and_keeps_its_paragraphs():
    out, how = format_doc("<script>x</script>\n\nsecond\nline" + " " * FORMAT_MAX)
    _safe(out)
    assert how == "too long" and "&lt;script&gt;" in out and "<br>" in out and "shown without its formatting" in out


def test_text_beyond_the_limit_is_cut_with_a_note():
    out = render("a " * TEXT_MAX)
    assert "too long to show" in out


@pytest.mark.parametrize("url, ok", [
    ("https://ok.example", True), ("http://ok.example", True), ("mailto:a@example.org", True), ("/portal", True),
    ("relative/path", True), ("#anchor", True), ("?q=1", True), ("HTTPS://OK.EXAMPLE", True),
    ("javascript:alert(1)", False), ("JAVASCRIPT:x", False), ("data:text/html,x", False), ("vbscript:x", False),
    ("file:///etc/passwd", False), ("//evil.example", False), ("/\\evil.example", False), ("\\\\evil", False),
    ("ftp://x.example", False), ("https://ok.example/a b", False), ('https://ok.example/"', False),
    ("https://ok.example/<x>", False), ("", False), (None, False), ("h" * 3000, False), ("java\nscript:x", False),
])
def test_safe_href(url, ok):
    assert safe_href(url) is ok
