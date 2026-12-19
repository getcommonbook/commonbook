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


def test_exactly_one_style_and_one_script(parsed: _Tags) -> None:
    names = [tag for tag, _ in parsed.tags]
    assert names.count("style") == 1
    assert names.count("script") == 1
    assert len(PAGE.lower().split("<style")) == 2
    assert len(PAGE.lower().split("<script")) == 2


def test_script_and_style_are_inline(parsed: _Tags) -> None:
    for tag, attrs in parsed.tags:
        if tag in ("style", "script"):
            assert "src" not in attrs
    assert parsed.data["script"][0].strip()
    assert parsed.data["style"][0].strip()


def test_no_external_resources(parsed: _Tags) -> None:
    allowed_tags = {"html", "head", "meta", "title", "style", "body", "header", "h1", "div", "button", "main",
                    "section", "h2", "p", "form", "label", "input", "script", "a"}
    for tag, attrs in parsed.tags:
        assert tag in allowed_tags, f"unexpected tag {tag}"
        assert tag not in ("link", "img", "iframe", "object", "embed", "source", "video", "audio", "base")
        for name, value in attrs.items():
            if (tag, name, value) == ("a", "href", "/admin/login"):
                continue  # the one link: the sign-in with the identity provider, on this server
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
    assert "localStorage" not in PAGE
    assert "sessionStorage" in PAGE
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
        "No findings",
        "No AI review",
        "Sign out",
        "Refresh",
        "Authorization",
        "Bearer ",
        "agents can find it after the next index run.",
    ):
        assert text in PAGE, text


def test_signs_in_with_a_token_or_the_identity_provider(parsed: _Tags) -> None:
    links = [attrs for tag, attrs in parsed.tags if tag == "a"]
    assert links == [{"class": "button", "id": "oidc-link", "href": "/admin/login"}]
    for path in ("/admin/api/config", "/admin/api/me", "/admin/logout"):
        assert path in PAGE, path
    # A token goes with no cookie; without one, the same-origin session cookie goes and no Authorization header.
    assert 'credentials: mode === "token" ? "omit" : "same-origin"' in PAGE
    assert 'if (mode === "token") { headers["Authorization"]' in PAGE
    # A session belongs only to an administrator, so a 403 is "not an administrator" only for a token.
    for text in ("Your session has ended. Sign in again.", "This token is not an administrator.", "Signed in as "):
        assert text in PAGE, text


def test_supports_light_and_dark() -> None:
    assert "prefers-color-scheme: dark" in PAGE


# ---------- tokens, people, administrators and the audit ----------
def test_the_account_parts_are_in_the_one_style_and_script(parsed: _Tags) -> None:
    from commonbook.mcp import accounts_page

    for marker in ("/*ACCOUNTS_STYLE*/", "<!--ACCOUNTS_SECTIONS-->", "/*ACCOUNTS_SCRIPT*/"):
        assert marker not in PAGE, marker
    assert accounts_page.STYLE.strip() in parsed.data["style"][0]
    assert accounts_page.SCRIPT.strip("\n") in parsed.data["script"][0]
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
    assert ".granted { color: var(--warn); font-weight: 700; }" in accounts_page.STYLE
