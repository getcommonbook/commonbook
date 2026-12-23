# SPDX-License-Identifier: AGPL-3.0-or-later
"""Static properties of the administrator page that the Content-Security-Policy hash and the threat model rely on."""

import re
from html.parser import HTMLParser

import pytest

from commonbook.mcp.admin_page import PAGE


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.data: dict[str, list[str]] = {}
        self._open: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))
        if tag in ("style", "script"):
            self._open = tag
            self.data.setdefault(tag, []).append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == self._open:
            self._open = None

    def handle_data(self, data: str) -> None:
        if self._open:
            self.data[self._open][-1] += data


@pytest.fixture(scope="module")
def parsed() -> _Tags:
    parser = _Tags()
    parser.feed(PAGE)
    parser.close()
    return parser


def test_starts_with_doctype() -> None:
    assert PAGE.startswith("<!doctype html>")


def test_exactly_one_style_and_two_scripts(parsed: _Tags) -> None:
    names = [tag for tag, _ in parsed.tags]
    assert names.count("style") == 1
    assert names.count("script") == 2  # the theme choice in <head>, then the page's own
    assert len(PAGE.lower().split("<style")) == 2
    assert len(PAGE.lower().split("<script")) == 3


def test_script_and_style_are_inline(parsed: _Tags) -> None:
    for tag, attrs in parsed.tags:
        if tag in ("style", "script"):
            assert "src" not in attrs
    assert all(text.strip() for text in parsed.data["script"])
    assert parsed.data["style"][0].strip()


def test_no_external_resources(parsed: _Tags) -> None:
    allowed_tags = {"html", "head", "meta", "title", "style", "body", "header", "h1", "div", "button", "main",
                    "section", "h2", "p", "form", "label", "input", "script", "a", "nav", "ul", "li", "span",
                    "noscript", "dialog", "select", "option", "datalist", "footer", "svg", "path", "rect", "circle", "symbol", "use"}
    ids = {attrs.get("id") for _, attrs in parsed.tags}
    for tag, attrs in parsed.tags:
        assert tag in allowed_tags, f"unexpected tag {tag}"
        assert tag not in ("link", "img", "iframe", "object", "embed", "source", "video", "audio", "base")
        for name, value in attrs.items():
            if (tag, name, value) == ("a", "href", "/admin/login"):
                continue  # the one link that leaves the page: the sign-in with the identity provider, on this server
            if tag == "a" and name == "href" and value and value.startswith("#"):
                assert value[1:] in ids, f"the fragment {value} names no element on the page"
                continue  # the skip link and the section navigation stay on this page
            if tag == "use" and name == "href":
                # the brand mark and wordmark (commonbook.ui SYMBOLS): only a symbol defined on this page
                assert value and value.startswith("#") and value[1:] in ids, f"use href={value}"
                continue
            assert name not in ("src", "href", "srcset", "action", "formaction", "poster", "data"), name
            assert not re.match(r"\s*(https?:)?//", value or "", re.IGNORECASE), f"{tag}[{name}]={value}"
            assert "javascript:" not in (value or "").lower()


def test_no_http_urls_anywhere() -> None:
    assert "http://" not in PAGE
    assert "https://" not in PAGE
    assert "@import" not in PAGE
    assert "url(" not in PAGE


def test_no_inline_handlers_or_style_attributes(parsed: _Tags) -> None:
    for tag, attrs in parsed.tags:
        for name in attrs:
            assert not name.startswith("on"), f"{tag} has inline handler {name}"
            assert name != "style", f"{tag} has a style attribute"


def test_no_eval_or_dynamic_code() -> None:
    assert not re.search(r"\beval\s*\(", PAGE)
    assert not re.search(r"\bnew\s+Function\b", PAGE)
    assert not re.search(r"\bdocument\.write\b", PAGE)
    assert not re.search(r"\b(setTimeout|setInterval)\s*\(\s*[\"']", PAGE)
    assert "javascript:" not in PAGE.lower()


def test_no_innerhtml_and_no_other_html_sinks() -> None:
    assert "innerHTML" not in PAGE
    assert "outerHTML" not in PAGE
    assert "insertAdjacentHTML" not in PAGE


def test_token_storage_is_session_only() -> None:
    from commonbook.ui import THEME_SCRIPT

    assert "localStorage" not in PAGE.replace(THEME_SCRIPT, "")  # only the theme choice is kept, never a token
    assert "sessionStorage" not in THEME_SCRIPT and "sessionStorage" in PAGE
    assert "document.cookie" not in PAGE


def test_api_paths_present() -> None:
    assert "/admin/api/proposals" in PAGE
    assert "/approve" in PAGE
    assert "/reject" in PAGE


def test_required_texts_present() -> None:
    for text in (
        "This token was not accepted.",
        "This token is not an administrator.",
        "No proposals waiting.",
        "No private details or secrets found",
        "was not checked.",
        "No AI review",
        "Sign out",
        "Refresh",
        "Authorization",
        "Bearer ",
        "agents can find it after the next index run.",
    ):
        assert text in PAGE, text


def test_signs_in_with_a_token_or_the_identity_provider(parsed: _Tags) -> None:
    links = [attrs for tag, attrs in parsed.tags if tag == "a" and not (attrs.get("href") or "").startswith("#")]
    assert links == [{"class": "btn", "id": "oidc-link", "href": "/admin/login"}]
    for path in ("/admin/api/config", "/admin/api/me", "/admin/logout"):
        assert path in PAGE, path
    # A token goes with no cookie; without one, the same-origin session cookie goes and no Authorization header.
    assert 'credentials: mode === "token" ? "omit" : "same-origin"' in PAGE
    assert 'if (mode === "token") { headers["Authorization"]' in PAGE
    # A session belongs only to an administrator, so a 403 is "not an administrator" only for a token.
    for text in ("Your session has ended. Sign in again.", "This token is not an administrator.", "Signed in as "):
        assert text in PAGE, text


def test_supports_light_and_dark() -> None:
    assert "prefers-color-scheme:dark" in PAGE and "light-dark(" in PAGE


# ---------- tokens, people, administrators and the audit ----------
def test_the_account_parts_are_in_the_one_style_and_script(parsed: _Tags) -> None:
    from commonbook.mcp import accounts_page

    for marker in ("/*ACCOUNTS_STYLE*/", "<!--ACCOUNTS_SECTIONS-->", "/*ACCOUNTS_SCRIPT*/"):
        assert marker not in PAGE, marker
    assert accounts_page.STYLE.strip() in parsed.data["style"][0]
    assert accounts_page.SCRIPT.strip("\n") in parsed.data["script"][1]
    assert accounts_page.SECTIONS.strip("\n") in PAGE
    for text in (accounts_page.STYLE, accounts_page.SECTIONS, accounts_page.SCRIPT):
        assert "<script" not in text.lower() and "<style" not in text.lower()


def test_account_api_paths_present() -> None:
    for path in ("/admin/api/tokens", "/admin/api/people", "/admin/api/administrators", "/admin/api/audit",
                 '"/revoke"', '"/grant"', '"/forget"'):
        assert path in PAGE, path


def test_account_sections_have_headings_and_labels(parsed: _Tags) -> None:
    ids = {attrs.get("id") for _, attrs in parsed.tags}
    for section in ("tokens-view", "people-view", "admins-view", "audit-view"):
        attrs = next(a for t, a in parsed.tags if t == "section" and a.get("id") == section)
        assert "hidden" in attrs and attrs["aria-labelledby"] in ids, section
    labelled = {attrs.get("for") for tag, attrs in parsed.tags if tag == "label"}
    for tag, attrs in parsed.tags:
        if tag == "input":
            assert attrs.get("id") in labelled, attrs
    # live regions for what the buttons did, and the status lines can take focus after a change
    for status in ("tokens-status", "people-status"):
        attrs = next(a for _, a in parsed.tags if a.get("id") == status)
        assert attrs["role"] == "status" and attrs["tabindex"] == "-1"


def test_a_new_token_is_shown_once_and_never_kept() -> None:
    from commonbook.mcp import accounts_page

    script = accounts_page.SCRIPT
    for text in ("It will not be shown again.", "Copy token", "Done, hide it", "field.readOnly = true",
                 "navigator.clipboard.writeText", "clearNewToken()", "(shown once)"):
        assert text in script, text
    for forbidden in ("sessionStorage", "localStorage", "console.", "document.cookie", "innerHTML"):
        assert forbidden not in script, forbidden


def test_changes_ask_for_confirmation() -> None:
    for text in ("Yes, revoke", "Yes, make administrator", "Yes, take it away", "Yes, remove", "Cancel",
                 "Read-only: change it in ", "cannot be removed on this page", "Nothing changed yet."):
        assert text in PAGE, text


def test_a_role_granted_in_commonbook_stands_out_and_nobody_is_offered_a_change_to_themselves() -> None:
    from commonbook.mcp import accounts_page

    script = accounts_page.SCRIPT
    for text in ('"role granted in Commonbook by "', "People with an administrator role granted in Commonbook",
                 "stays when the person leaves the group", 'reasons.className = "granted"',
                 "if (person.me === true) {", "Another administrator can change this."):
        assert text in script, text
    assert ".granted { color: var(--sun-ink); font-weight: 700; }" in accounts_page.STYLE


# ---------- the Front door design, accessibility and the behaviour the reviews asked for ----------
def _luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# (foreground, background, minimum, where): every pair the page draws, in both themes. Text 4.5:1, non-text 3:1.
PAIRS = [
    ("ink", "bg", 4.5, "text on the page"), ("ink", "surface", 4.5, "text in a section"),
    ("ink", "sun", 4.5, "text in the session note and the new-token band"), ("ink", "teal-tint", 4.5, "chips"),
    ("ink-2", "bg", 4.5, "signed-in name"), ("ink-2", "surface", 4.5, "hints and meta"),
    ("accent", "bg", 4.5, "links on the page"), ("accent", "surface", 4.5, "soft buttons and links in sections"),
    ("accent-2", "teal-tint", 4.5, "soft button under the pointer"), ("on-accent", "accent", 4.5, "primary button"),
    ("on-accent", "accent-2", 4.5, "primary button under the pointer"), ("sun-ink", "sun", 4.5, "warnings"),
    ("sun-ink", "surface", 4.5, "a role granted in Commonbook"), ("ok", "surface", 4.5, "done messages"),
    ("danger", "surface", 4.5, "errors and danger buttons"), ("code-ink", "code-bg", 4.5, "SKILL.md text"),
    ("field", "surface", 3, "input borders (1.4.11)"), ("field", "bg", 3, "input borders on the page"),
    ("accent", "bg", 3, "focus ring on the page"), ("accent", "surface", 3, "focus ring in a section"),
    ("accent", "sun", 3, "focus ring in the new-token band"),
]


@pytest.mark.parametrize(("fg", "bg", "minimum", "where"), PAIRS)
def test_every_colour_pair_has_enough_contrast_in_both_themes(fg, bg, minimum, where):
    from commonbook.ui import TOKENS

    for theme in (0, 1):
        ratio = _contrast(TOKENS[fg][theme], TOKENS[bg][theme])
        assert ratio >= minimum, f"{where}: {fg} on {bg} is {ratio:.2f}:1 in the {('light', 'dark')[theme]} theme"


def test_the_style_is_the_shared_design_system_then_the_page_rules(parsed: _Tags) -> None:
    from commonbook.mcp.admin_page import ADMIN_STYLE
    from commonbook.ui import STYLE, TOKENS

    style = parsed.data["style"][0]
    # one product: the page starts with the portal's stylesheet, unchanged, and adds its own rules after it
    style = style.strip()
    assert style.startswith(STYLE.strip()) and ADMIN_STYLE.strip() in style
    for name, (light, dark) in TOKENS.items():
        assert f"--{name}:light-dark({light},{dark});" in style, name
    # every colour variable the page uses is a token, and no colour is written outside the shared stylesheet
    defined = set(TOKENS) | set(re.findall(r"--([a-z0-9-]+):", style))
    for used in set(re.findall(r"var\(--([a-z0-9-]+)\)", style)):
        assert used in defined, used
    # the dialog backdrop is a dim veil over the page, the same black in both themes
    outside = style[len(STYLE.strip()):].replace("color-mix(in srgb,#000 45%,transparent)", "")
    assert not re.search(r"#[0-9a-fA-F]{3,6}\b", outside), "a colour outside the shared stylesheet"
    assert "prefers-color-scheme:dark" in style and "@supports not (color:light-dark(" in style


def _without_blocks(style: str, opening: str) -> str:
    """The style without every block that starts with `opening` (braces matched, nesting included)."""
    out, at = [], 0
    while (start := style.find(opening, at)) >= 0:
        out.append(style[at:start])
        depth, i = 0, style.index("{", start)
        while True:
            depth += {"{": 1, "}": -1}.get(style[i], 0)
            i += 1
            if depth == 0:
                break
        at = i
    return "".join(out) + style[at:]


def test_the_style_uses_logical_properties_only(parsed: _Tags) -> None:
    style = parsed.data["style"][0]
    for physical in ("margin-left", "margin-right", "padding-left", "padding-right", "border-left", "border-right",
                     "text-align:left", "text-align: left", "text-align:right", "text-align: right"):
        assert physical not in style, physical
    assert not re.search(r"(?<![-\w])(left|right)\s*:", style)


def test_motion_only_for_people_who_did_not_ask_for_less(parsed: _Tags) -> None:
    style = parsed.data["style"][0]
    outside = _without_blocks(style, "@media (prefers-reduced-motion:no-preference)")
    assert "transition" not in outside and "animation" not in outside


def test_without_javascript_the_page_says_why_and_what_still_works() -> None:
    body = PAGE.split("<body>")[1]
    noscript = re.search(r"<noscript>(.*?)</noscript>", body, re.S)
    assert noscript, "no <noscript>"
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", noscript.group(1)))
    for words in ("This page needs JavaScript", "holds no data", "agents keep working", "/portal"):
        assert words in text, words
    assert "<script" not in noscript.group(1) and "<style" not in noscript.group(1)


def test_input_borders_use_the_field_token(parsed: _Tags) -> None:
    style = parsed.data["style"][0]
    # search and text fields from the shared stylesheet, password and select from the page's own rules
    for selector in (r"input\[type=search\],input\[type=text\]\{", r"input\[type=password\],select\{"):
        rule = re.search(selector + r"[^}]*\}", style)
        assert rule and "border:2px solid var(--field)" in rule.group(0), selector


def test_focus_goes_somewhere_visible_when_the_sign_in_replaces_the_page(parsed: _Tags) -> None:
    by_id = {attrs.get("id"): attrs for _, attrs in parsed.tags}
    assert by_id["signin-title"]["tabindex"] == "-1" and by_id["signin-error"]["tabindex"] == "-1"
    assert by_id["signin-error"]["role"] == "alert" and by_id["token"]["aria-describedby"] == "signin-error"
    assert ('if (config.tokens) { el.token.focus(); } else if (message) { el.signinError.focus(); } '
            'else { el.signinTitle.focus(); }') in PAGE
    # the dialog closes too, and the token form's submit hands focus to the proposals section
    assert "if (el.dialog.open) { returnTo = null; closeDialog(); }" in PAGE
    assert by_id["list-view"]["tabindex"] == "-1" and "el.listView.focus();" in PAGE


def test_the_one_confirmation_dialog_names_its_question_and_consequence(parsed: _Tags) -> None:
    dialogs = [attrs for tag, attrs in parsed.tags if tag == "dialog"]
    assert dialogs == [{"id": "confirm-dialog", "aria-labelledby": "confirm-title", "aria-describedby": "confirm-text"}]
    ids = {attrs.get("id"): tag for tag, attrs in parsed.tags}
    assert ids["confirm-title"] == "h2" and ids["confirm-text"] == "p"
    assert ids["confirm-yes"] == "button" and ids["confirm-cancel"] == "button"
    assert "el.dialog.showModal();" in PAGE and "el.dialogCancel.focus();" in PAGE  # least destructive first
    assert 'el.dialog.addEventListener("close", afterClose);' in PAGE and "back.focus();" in PAGE
    # every change goes through it: no inline question left, no button disabled while it may have focus
    assert 'make("span", "confirm"' not in PAGE and ".disabled = true" not in PAGE
    assert PAGE.count("askConfirm(") >= 4  # approve, reject, revoke, and each change to a person


def test_changes_need_the_dialog_and_removing_a_person_sits_behind_more() -> None:
    from commonbook.mcp import accounts_page

    script = accounts_page.SCRIPT
    assert 'var more = make("details", "more");' in script and 'choice("forget", more);' in script
    assert "kinds.forEach(function (kind) { choice(kind, box); });" in script
    for kind in ("grant", "revoke", "grantMember", "revokeMember", "forget"):
        spec = script.split("    " + kind + ": {", 1)[1].split("\n    }", 1)[0]
        assert "consequence: " in spec and "question: " in spec, kind


def test_headings_follow_on_and_tables_are_named_once() -> None:
    from commonbook.mcp import accounts_page

    assert 'var heading = make("h3", "", name);' in PAGE and 'make("h4", "", "AI review")' in PAGE
    assert 'addList(card, "Automatic checks", stringList(proposal.checks),' in PAGE and 'found in the text and file names shown here.", "h4");' in PAGE
    assert 'make("h2"' not in PAGE  # nothing the script adds competes with the section headings
    script = accounts_page.SCRIPT
    assert 'wrap.setAttribute("aria-labelledby", captionId);' in script and 'wrap.setAttribute("aria-label"' not in script
    assert 'node.setAttribute("data-label", name);' in script  # the stacked cards on a narrow screen
    assert 'target.setAttribute("aria-busy", "true");' in script and 'target.removeAttribute("aria-busy");' in script


def test_the_new_token_is_kept_safe_until_it_is_hidden() -> None:
    from commonbook.mcp import accounts_page

    script = accounts_page.SCRIPT
    assert 'window.addEventListener("beforeunload", keepNewToken);' in script
    assert 'window.removeEventListener("beforeunload", keepNewToken);' in script
    assert '" is hidden. It cannot be shown again."' in script
    assert "give it to its owner through a private channel. It will not be shown again." in script
    assert "acc.name.focus();" in script


def test_dates_are_one_format_in_utc_and_machine_readable() -> None:
    assert "toLocaleString" not in PAGE
    assert 'timeZone: "UTC"' in PAGE and 'make("time", "", DATE.format(date) + " UTC")' in PAGE
    assert "node.dateTime = date.toISOString();" in PAGE


def test_the_session_end_is_announced_before_it_comes() -> None:
    by_id = {}
    parser = _Tags()
    parser.feed(PAGE)
    for _, attrs in parser.tags:
        by_id[attrs.get("id")] = attrs
    assert by_id["session-note"]["role"] == "status"
    for text in ("scheduleSession(me.body.expires);", "var WARN_MS = 5 * 60 * 1000;", "Your session ends at ",
                 "Sign in again", "again.href = LOGIN;", "clearSession();"):
        assert text in PAGE, text


def test_the_section_navigation_and_filters_are_labelled(parsed: _Tags) -> None:
    navs = [attrs for tag, attrs in parsed.tags if tag == "nav"]
    assert navs == [{"class": "adminnav", "id": "section-nav", "aria-label": "Sections of this page", "hidden": None}]
    labelled = {attrs.get("for") for tag, attrs in parsed.tags if tag == "label"}
    for tag, attrs in parsed.tags:
        if tag in ("input", "select"):
            assert attrs.get("id") in labelled, attrs
    for text in ("Filter by name or e-mail", "Showing ", "people.", "Show names", "Download as CSV",
                 "Commonbook only knows people who", "unknown here and is not counted"):
        assert text in PAGE, text


def test_the_csv_download_keeps_nothing() -> None:
    from commonbook.mcp import accounts_page

    script = accounts_page.SCRIPT
    assert "URL.createObjectURL(new Blob([result.text]" in script and "URL.revokeObjectURL(url)" in script
    assert 'CONFIRMATIONS + ".csv?guideline=" + encodeURIComponent(gid)' in script


def test_the_section_navigation_stays_one_row_on_a_phone(parsed: _Tags) -> None:
    style = parsed.data["style"][0]
    narrow = next(block.split("}}", 1)[0] for block in style.split("@media (max-width:40rem){")[1:] if ".adminnav" in block.split("}}", 1)[0])
    assert ".adminnav ul{flex-wrap:nowrap;overflow-x:auto;" in narrow
    # the visually hidden ", 3" of a count is absolutely positioned: without this it escapes the scrolling row and
    # widens the page at 320 px
    assert ".adminnav a{position:relative}" in narrow
    labels = [re.sub(r"<[^>]+>", "", m).strip() for m in re.findall(r'<a href="#[a-z]+-view">(.*?)</a>', PAGE)]
    assert labels == ["Proposals", "Handled", "Shared", "AI review", "Tokens", "People", "Confirmations", "Administrators", "Audit"]


def test_the_files_of_a_proposal_are_shown_in_full_height(parsed: _Tags) -> None:
    rules = [rule for rule in parsed.data["style"][0].split("}") if "pre.raw" in rule or "pre.diff" in rule]
    assert rules and not any("max-block-size" in rule for rule in rules)
    raw = next(rule for rule in rules if "pre.raw{background" in rule)
    assert "white-space:pre-wrap" in raw and "overflow-wrap:anywhere" in raw  # a long line breaks, also on a phone


def test_nothing_says_that_a_proposal_is_safe() -> None:
    assert "No findings" not in PAGE
    assert '=== "ok" ? "chip ok"' not in PAGE.split("function summaryLine")[1].split("function renderHandled")[0]


def test_long_values_may_break_but_words_do_not() -> None:
    from commonbook.mcp import accounts_page

    assert "table.cards th,table.cards td{" in PAGE and "overflow-wrap:break-word}" in PAGE
    assert "table.cards .brk{overflow-wrap:anywhere}" in PAGE
    assert accounts_page.SCRIPT.count('/\\S{18}/.test(text) ? "brk" : ""') == 2  # cells and row names


def test_the_theme_choice_is_the_portals_and_applies_before_the_page_is_drawn(parsed: _Tags) -> None:
    from commonbook.portal import pages
    from commonbook.ui import THEME_KEY, THEME_SCRIPT

    assert parsed.data["script"][0] == THEME_SCRIPT and PAGE.index("<script") < PAGE.index("<body")
    assert f'var KEY = "{THEME_KEY}"' in THEME_SCRIPT and f'THEME = "{THEME_KEY}"' in pages.SCRIPT
    assert [a["data-theme-set"] for tag, a in parsed.tags if "data-theme-set" in a] == ["system", "light", "dark"]


def test_with_the_portal_the_page_keeps_the_portals_menu() -> None:
    from commonbook.mcp.admin_page import page
    from commonbook.portal import PREFIX, admin_page_nav

    with_portal = page(admin_page_nav(), PREFIX)
    header = with_portal.split("<header", 1)[1].split("</header>", 1)[0]
    assert f'<a class="brand" href="{PREFIX}">' in header
    for path in ("/portal/start", "/portal/connect", "/portal/guidelines", "/portal/faq", "/portal/news", "/portal/catalog"):
        assert f'<li><a href="{path}">' in header, path
    assert '<li><a href="/portal/admin" aria-current="true">' in header
    assert 'class="nav"' not in PAGE and '<p class="brand">' in PAGE  # without the portal there is nothing to link to
    for text in (PAGE, with_portal):
        assert not re.search(r"<!--(?!\s)|/\*[A-Z_]+\*/", text.replace("<!-- ", "")), "an unfilled marker"
