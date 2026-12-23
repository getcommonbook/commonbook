# SPDX-License-Identifier: AGPL-3.0-or-later
"""The portal's pages in the Front door design, against the accessibility checklist A1-A17 (the review's section 3.1),
for every page, role and state: anonymous, member and administrator; empty, error, confirmed and unconfirmed.

Also the flows that must work without the script: confirming a guideline and signing out are plain forms, under the
same Origin rule as the script's requests. And what administrators see of who has not confirmed a guideline.

With COMMONBOOK_PORTAL_RENDER_DIR set, every page checked here is also written to that folder as <name>.html, to look
at (the design gallery is built from it). Nothing is written otherwise."""
from __future__ import annotations

import base64
import csv
import functools
import io
import os
import re
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode

import pytest
from test_oidc import ADMIN, ALICE, PUBLIC, USER, FakeIdP
from test_portal import (BOB, CONFIRM_BUTTON, STARTER, FakeStore, _checked, _client, _content, _hit, _member,
                         _portal_sign_in)
from test_share import MCP, SKILL, FakeGitea

from commonbook.mcp import oidc
from commonbook.portal import app as portal_app
from commonbook.portal import content as portal_content
from commonbook.portal import pages as portal_pages
from commonbook.portal.markdown import render
from commonbook.portal.text import TEXT
from commonbook.ui import PAIRS, STYLE, contrast, resolved

FORM = {"Origin": PUBLIC, "Content-Type": "application/x-www-form-urlencoded"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
ISO_DAY = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


@pytest.fixture
def idp():
    fake = FakeIdP()
    yield fake
    fake.close()


# ---------- a small document tree ----------
class Node:
    def __init__(self, tag: str, attrs: dict, parent: "Node | None"):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: list[Node | str] = []

    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)

    def walk(self):
        yield self
        for c in self.children:
            if isinstance(c, Node):
                yield from c.walk()

    def ancestors(self):
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())


class Tree(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.at = self.root
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs), self.at)
        self.at.children.append(node)
        if tag not in VOID:
            self.at = node

    def handle_startendtag(self, tag, attrs):
        self.at.children.append(Node(tag, dict(attrs), self.at))

    def handle_endtag(self, tag):
        node = self.at
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:
            self.at = node.parent

    def handle_data(self, data):
        self.at.children.append(data)

    def all(self, tag: str | None = None) -> list[Node]:
        return [n for n in self.root.walk() if tag is None or n.tag == tag]


def _focusable(node: Node) -> bool:
    if "hidden" in node.attrs or node.attrs.get("type") == "hidden":
        return False
    return (node.tag == "a" and "href" in node.attrs) or node.tag in ("button", "input", "select", "textarea",
                                                                       "summary") or node.attrs.get("tabindex") == "0"


def _named(node: Node, ids: dict[str, Node]) -> bool:
    if (node.attrs.get("aria-label") or "").strip():
        return True
    ref = node.attrs.get("aria-labelledby")
    return bool(ref) and all(r in ids and ids[r].text().strip() for r in ref.split())


# ---------- the checklist ----------
def audit(name: str, r, *, query: str = "") -> Tree:
    """A1-A11 and A17 on one rendered page (A10 is test_portal._checked). `query`: the search it shows, if any."""
    _checked(r)
    tree = Tree(r.text)
    where = f"{name} ({r.status_code})"
    html_tag = tree.all("html")[0]
    # A1: one h1, one main, a title, the language and direction from text.py
    h1s, mains, titles = tree.all("h1"), tree.all("main"), tree.all("title")
    assert len(h1s) == 1 and len(mains) == 1 and len(titles) == 1, where
    title = titles[0].text()
    assert title.strip(), where
    assert html_tag.attrs.get("lang") == TEXT["lang"] and html_tag.attrs.get("dir") == TEXT["dir"], where
    # A2: the title says what the page is
    h1 = " ".join(h1s[0].text().split())
    if r.status_code == 404:
        assert title.startswith("Not found"), (where, title)
    elif r.status_code == 503:
        assert title.startswith("Unavailable"), (where, title)
    elif r.status_code == 401:
        assert title.startswith("Sign in"), (where, title)
    elif query and r.status_code == 200:
        assert f"“{query}”" in title and "page " in title, (where, title)
    elif r.status_code == 200 and "catalog" not in name:
        assert title == f"{h1} - Commonbook", (where, title, h1)
    # A3: the first heading is the h1, and no level is skipped going down
    levels = [int(n.tag[1]) for n in tree.all() if re.fullmatch(r"h[1-6]", n.tag)]
    assert levels and levels[0] == 1, (where, levels)
    for before, after in zip(levels, levels[1:]):
        assert after <= before + 1, (where, levels)
    # A4: the skip link comes first and its target exists
    body = tree.all("body")[0]
    first = next(n for n in body.walk() if _focusable(n))
    assert first.tag == "a" and first.attrs.get("href") == "#main" and "skip" in first.classes(), where
    ids: dict[str, Node] = {}
    for node in tree.all():
        if "id" in node.attrs:
            # A6: ids are unique
            assert node.attrs["id"] not in ids, (where, node.attrs["id"])
            ids[node.attrs["id"]] = node
    assert "main" in ids and ids["main"].tag == "main", where
    for node in tree.all():
        for attr in ("aria-labelledby", "aria-describedby", "aria-controls"):
            for ref in (node.attrs.get(attr) or "").split():
                assert ref in ids, (where, attr, ref)
    # A5: every field has a label
    for node in tree.all():
        if node.tag in ("input", "select", "textarea") and node.attrs.get("type") != "hidden":
            labels = [lab for lab in tree.all("label") if lab.attrs.get("for") == node.attrs.get("id")]
            wrapped = any(a.tag == "label" for a in node.ancestors())
            assert (labels and labels[0].text().strip()) or wrapped or node.attrs.get("aria-labelledby"), (where, node.attrs)
    # A7: no empty <dt>; the portal's own tables have a caption, th[scope] and a named scroll region
    for dt in tree.all("dt"):
        assert dt.text().strip(), where
    for table in tree.all("table"):
        wrap = table.parent
        assert wrap is not None and wrap.tag == "div" and "table-wrap" in wrap.classes(), where
        assert wrap.attrs.get("role") == "region" and wrap.attrs.get("tabindex") == "0" and _named(wrap, ids), where
        if not any("md" in a.classes() for a in table.ancestors()):
            assert any(c.tag == "caption" for c in table.walk()), where
            assert all(th.attrs.get("scope") for th in table.walk() if th.tag == "th"), where
    # A8: every <pre> scrolls in a region a keyboard reaches
    for pre in tree.all("pre"):
        wrap = pre.parent
        assert wrap is not None and "table-wrap" in wrap.classes() and wrap.attrs.get("tabindex") == "0", where
        assert _named(wrap, ids), where
    # A9 (forms now): no element needs the script to work; what only the script can use is hidden until it runs
    for node in tree.all():
        assert "data-post" not in node.attrs, where
        if "data-js" in node.attrs:
            assert "hidden" in node.attrs, (where, node.tag)
    for form in tree.all("form"):
        if form.attrs.get("method") == "post":
            assert form.attrs.get("action", "").startswith("/portal/"), where
            assert any(n.tag == "button" and n.attrs.get("type") == "submit" for n in form.walk()), where
    # A17: every date is a <time datetime> with an ISO 8601 value, and no bare date is left in the text
    for node in tree.all("time"):
        datetime.fromisoformat(node.attrs["datetime"])

    def bare(node: Node) -> str:
        if node.tag in ("time", "script", "style", "code", "pre"):
            return ""
        return "".join(c if isinstance(c, str) else bare(c) for c in node.children)
    assert not ISO_DAY.search(bare(body)), (where, ISO_DAY.search(bare(body)))
    _dump(name, r.text)
    return tree


def _dump(name: str, html: str) -> None:
    folder = os.environ.get("COMMONBOOK_PORTAL_RENDER_DIR")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        (Path(folder) / f"{name}.html").write_text(html, encoding="utf-8")


def _store() -> FakeStore:
    hits = [_hit(f"tool-{i:02d}", kind="tool" if i % 3 else "skill", summary=f"Does thing {i}.",
                 last_commit="2026-11-20T09:00:00+00:00") for i in range(25)]
    hits[0] = _hit("pdf-tools", summary="Read, split and merge PDF files.", last_commit="2026-12-06T09:00:00+00:00",
                   also_in=[])
    news = [{**hits[0], "event": "new", "at": "2026-12-17T08:30:00+00:00"},
            {**hits[1], "event": "updated", "at": "2026-12-16T14:00:00+00:00"}]
    return FakeStore(hits=hits, artifacts=hits, news=news)


ITEM = {"repo": "git.example/acme/tools", "kind": "skill", "path": "skills/pdf-tools"}
READ_PAGES = [
    ("home", portal_app.HOME_PATH, {}), ("start", portal_app.START_PATH, {}), ("connect", portal_app.CONNECT_PATH, {}),
    ("guidelines", portal_app.GUIDELINES_PATH, {}),
    ("guideline", portal_app.GUIDELINE_PATH, {"id": "working-with-ai"}),
    ("guideline-missing", portal_app.GUIDELINE_PATH, {"id": "no-such-guideline"}),
    ("faq", portal_app.FAQ_PATH, {}), ("faq-open", portal_app.FAQ_PATH, {"open": "get-a-token"}),
    ("faq-search", portal_app.FAQ_PATH, {"q": "token"}), ("faq-none", portal_app.FAQ_PATH, {"q": "zebra-unicorn"}),
    ("news", portal_app.NEWS_PATH, {}), ("news-posts", portal_app.NEWS_PATH, {"show": "posts"}),
    ("catalog", portal_app.CATALOG_PATH, {}), ("catalog-page-2", portal_app.CATALOG_PATH, {"page": "2"}),
    ("catalog-search", portal_app.CATALOG_PATH, {"q": "pdf"}),
    ("catalog-kind", portal_app.CATALOG_PATH, {"q": "pdf", "kind": "mcp"}),
    ("item", portal_app.ITEM_PATH, ITEM), ("item-missing", portal_app.ITEM_PATH, {**ITEM, "path": "skills/gone"}),
]
EXPECTED_STATUS = {"guideline-missing": 404, "item-missing": 404}


def _query(params: dict) -> str:
    return params.get("q", "") if params.get("q") else ""


# ---------- every page, role and state ----------
@pytest.mark.parametrize("role", ["anonymous", "member", "admin"])
def test_every_page_meets_the_checklist_for_each_role(tmp_path, idp, role):
    folder = _content(tmp_path / "c")
    store = _store()
    if role == "anonymous":
        client = _client(folder, idp, access="network", store=store)
    else:
        client = _member(folder, idp, ADMIN if role == "admin" else USER, store=store)
    with client:
        for name, path, params in READ_PAGES:
            r = client.get(path, params=params)
            assert r.status_code == EXPECTED_STATUS.get(name, 200), (name, r.text[:300])
            audit(f"{role}-{name}", r, query=_query(params) if name.startswith("catalog") else "")
        if role == "admin":
            for name, params in (("admin", {}),):
                audit(f"{role}-{name}", client.get(portal_app.ADMIN_PATH, params=params))
            for name, params in (("confirmations", {}), ("confirmations-missing", {"missing": "working-with-ai"}),
                                 ("confirmations-one", {"guideline": "working-with-ai"})):
                r = client.get(portal_app.CONFIRMATIONS_PATH, params=params)
                assert r.status_code == 200, name
                audit(f"{role}-{name}", r)
        elif role == "member":
            r = client.get(portal_app.ADMIN_PATH)
            assert r.status_code == 403
            audit(f"{role}-forbidden", r)


def test_confirmed_unconfirmed_and_changed_guidelines_meet_the_checklist(tmp_path, idp, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(portal_content, "_monotonic", lambda: clock[0])
    folder = _content(tmp_path / "c")
    store = _store()
    with _member(folder, idp, store=store) as client:
        r = client.get(portal_app.GUIDELINE_PATH, params={"id": "working-with-ai"})
        tree = audit("member-guideline-unconfirmed", r)
        assert CONFIRM_BUTTON in r.text and "To confirm" in r.text and 'href="#confirm"' in r.text
        version = _version(r.text)
        done = client.post(portal_app.CONFIRM_PATH, data={"id": "working-with-ai", "version": version}, headers=FORM,
                           follow_redirects=False)
        assert done.status_code == 303
        assert done.headers["location"] == portal_app.GUIDELINE_PATH + "?id=working-with-ai&confirmed=1"
        r = client.get(done.headers["location"])
        tree = audit("member-guideline-confirmed", r)
        banner = [n for n in tree.all() if "confirmed" in n.classes() and n.attrs.get("role") == "status"]
        assert banner and "Confirmed" in banner[0].text() and "Data, secrets" in banner[0].text()  # the next one
        assert CONFIRM_BUTTON not in r.text
        audit("member-guidelines-one-confirmed", client.get(portal_app.GUIDELINES_PATH))
        audit("member-home-one-to-confirm", client.get(portal_app.HOME_PATH))
        audit("member-start-one-to-confirm", client.get(portal_app.START_PATH))

        text = (folder / "guidelines/working-with-ai.md").read_text()
        changed = text.replace("updated: 2026-12-18\n", "updated: 2026-12-19\nchange: Added a rule on screenshots.\n")
        (folder / "guidelines/working-with-ai.md").write_text(changed + "\n- Screenshots count as data too.\n")
        clock[0] += 1000
        r = client.get(portal_app.GUIDELINE_PATH, params={"id": "working-with-ai"})
        audit("member-guideline-changed", r)
        assert "Changed since you confirmed" in r.text and "What changed: Added a rule on screenshots." in r.text
        assert "The text has changed since" in r.text and CONFIRM_BUTTON in r.text
        # Confirming the old version from a page left open: the page again, saying why, with the form for the new one.
        stale = client.post(portal_app.CONFIRM_PATH, data={"id": "working-with-ai", "version": version}, headers=FORM)
        assert stale.status_code == 409
        tree = audit("member-guideline-stale", stale)
        assert [n for n in tree.all() if n.attrs.get("role") == "alert" and "changed" in n.text()]
        assert _version(stale.text) != version

        for gid in ("working-with-ai", "data-and-secrets"):
            page = client.get(portal_app.GUIDELINE_PATH, params={"id": gid}).text
            assert client.post(portal_app.CONFIRM_PATH, data={"id": gid, "version": _version(page)}, headers=FORM,
                               follow_redirects=False).status_code == 303
        r = client.get(portal_app.GUIDELINE_PATH, params={"id": "data-and-secrets", "confirmed": "1"})
        audit("member-guideline-all-confirmed", r)
        assert "You have confirmed every guideline." in r.text
        start = client.get(portal_app.START_PATH)
        audit("member-start-all-confirmed", start)
        assert 'data-computed="done"' in start.text  # the guideline step, from the stored confirmations
        audit("member-guidelines-all-confirmed", client.get(portal_app.GUIDELINES_PATH))
        audit("member-home-all-confirmed", client.get(portal_app.HOME_PATH))


def _version(page: str) -> str:
    found = re.search(r'name="version" value="([0-9a-f]+)"', page)
    assert found, page
    return found.group(1)


def test_a_shared_item_with_a_sentence_to_copy_meets_the_checklist(tmp_path, idp):
    gitea = FakeGitea()
    try:
        items = []
        for kind, path, name, text in (("skill", "skills/water-garden/SKILL.md", "Water Garden", SKILL),
                                       ("mcp", "mcps/ticket-search/MCP.md", "Ticket Search", MCP)):
            gitea.files[("main", path)] = base64.b64encode(text.encode()).decode()
            items.append(_hit(name, kind=kind, repo=gitea.target.key, path=path.rpartition("/")[0]))
        with _member(_content(tmp_path / "c"), idp, store=FakeStore(artifacts=items), share_target=gitea.target) as client:
            for item in items:
                r = client.get(portal_app.ITEM_PATH, params={k: item[k] for k in ("repo", "kind", "path")})
                tree = audit(f"member-item-shared-{item['kind']}", r)
                assert len([n for n in tree.all("p") if "say" in n.classes() and n.attrs.get("data-copy")]) == 1
    finally:
        gitea.close()


class DownStore(FakeStore):
    """People and sessions still work; the index and the confirmations do not."""

    def _down(self, *args, **kwargs):
        raise RuntimeError("database says: password=hunter2")

    search = browse = artifact = news = confirmations_of = confirmations = _down


def test_error_and_empty_states_meet_the_checklist(tmp_path, idp, monkeypatch):
    folder = _content(tmp_path / "c")
    with _member(folder, idp, store=DownStore()) as client:  # the index and the confirmations cannot be read
        for name, path, params, status in (("catalog-down", portal_app.CATALOG_PATH, {"q": "pdf"}, 503),
                                           ("guidelines-down", portal_app.GUIDELINES_PATH, {}, 503),
                                           ("item-down", portal_app.ITEM_PATH, ITEM, 503),
                                           ("guideline-down", portal_app.GUIDELINE_PATH, {"id": "working-with-ai"}, 200),
                                           ("home-down", portal_app.HOME_PATH, {}, 200)):
            r = client.get(path, params=params)
            assert r.status_code == status, name
            audit(f"member-{name}", r)
        assert "These work as usual" in client.get(portal_app.CATALOG_PATH, params={"q": "pdf"}).text
    with _member(folder, idp, store=FakeStore()) as client:  # nothing indexed yet
        for name, params in (("catalog-empty", {}), ("catalog-nothing", {"q": "pdf"})):
            audit(f"member-{name}", client.get(portal_app.CATALOG_PATH, params=params), query=params.get("q", ""))
        audit("member-news-empty", client.get(portal_app.NEWS_PATH, params={"show": "index"}))
    with _member(folder, idp, store=FakeStore(hits=[_hit("incident-report", sim=0.1)])) as client:
        for name, params in (("catalog-none", {"q": "zzzz"}), ("catalog-none-kind", {"q": "zzzz", "kind": "skill"}),
                             ("catalog-by-name", {"q": "incidnet"})):
            audit(f"member-{name}", client.get(portal_app.CATALOG_PATH, params=params), query=params["q"])
    empty = tmp_path / "empty"
    (empty / "guidelines").mkdir(parents=True)
    with _member(empty, idp, store=FakeStore()) as client:  # a portal repository with no files yet
        for name, path in (("home-empty", portal_app.HOME_PATH), ("start-empty", portal_app.START_PATH),
                           ("connect-empty", portal_app.CONNECT_PATH), ("guidelines-empty", portal_app.GUIDELINES_PATH),
                           ("faq-empty", portal_app.FAQ_PATH), ("news-empty-content", portal_app.NEWS_PATH)):
            r = client.get(path)
            assert r.status_code == 200, name
            audit(f"member-{name}", r)
    gone = tmp_path / "gone"
    shutil_copy = _content(gone)
    with _member(shutil_copy, idp, store=FakeStore()) as client:
        for child in sorted(gone.rglob("*"), reverse=True):  # the content folder disappears
            child.unlink() if child.is_file() else child.rmdir()
        gone.rmdir()
        r = client.get(portal_app.FAQ_PATH)
        assert r.status_code == 503
        audit("member-content-unavailable", r)


def test_the_front_page_claims_nothing_it_cannot_know(tmp_path, idp):
    folder = _content(tmp_path / "c", **{"onboarding/rules.md": "---\ntitle: Read the rules\ncheck: guidelines\n---\nRead."})
    with _member(folder, idp, store=DownStore()) as client:
        page = client.get(portal_app.HOME_PATH).text
        assert 'data-computed="todo"' in page and 'data-computed="done"' not in page
        assert "to confirm</h2>" not in page and TEXT["home_all_confirmed"] not in page
        assert TEXT["home_confirm_unknown"] in page and "hunter2" not in page
        assert 'data-computed="done"' not in client.get(portal_app.START_PATH).text


def test_an_administrator_who_follows_a_link_is_offered_the_way_in(tmp_path, idp):
    folder = _content(tmp_path / "c")
    again = f"{portal_app.CONFIRMATIONS_PATH}?missing=working-with-ai"
    sign_in = f"{portal_app.LOGIN_PATH}?{urlencode({portal_app.NEXT: again})}"
    with _member(folder, idp, ADMIN, store=_store()) as client:
        client.cookies.delete("__Host-commonbook-admin")  # Strict: the browser leaves it off a link in web mail
        r = client.get(again, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403
        audit("admin-from-a-link", r)
        assert f'<a class="btn" href="{again}">{TEXT["forbidden_open_again"]}</a>' in r.text  # sent from here, it is there
        assert f'href="{sign_in}"' in r.text
        r = client.get(again, headers={"Sec-Fetch-Site": "same-origin"})
        assert r.status_code == 403 and TEXT["forbidden_open_again"] not in r.text  # it would only come back here
        assert f'href="{sign_in}"' in r.text


def test_nobody_is_told_to_sign_in_where_there_is_no_sign_in(tmp_path):
    with _client(_content(tmp_path / "c"), None, access="network", store=_store()) as client:
        listed = client.get(portal_app.GUIDELINES_PATH)
        one = client.get(portal_app.GUIDELINE_PATH, params={"id": "working-with-ai"})
        for r in (listed, one):
            assert r.status_code == 200 and TEXT["status_anonymous"] not in r.text
        assert 'href="#confirm"' not in one.text and TEXT["guideline_no_sign_in"] in one.text


def test_administrators_see_which_content_files_are_left_out_and_why(tmp_path, idp, caplog, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(portal_content, "_monotonic", lambda: clock[0])
    folder = _content(tmp_path / "c", **{
        "guidelines/Our Rules.md": "# Rules", "faq/big.md": "x" * (portal_content.FILE_MAX + 1),
        "news/undated.md": "# No date", "faq/<b>.txt": "x", "guidelines/.gitkeep": ""})
    (folder / "faq" / "more").mkdir()
    (folder / "connect" / "linked.md").symlink_to(folder / "index.md")
    with _member(folder, idp, ADMIN, store=_store()) as client:
        r = client.get(portal_app.ADMIN_PATH)
        audit("admin-left-out", r)
        for shown in ("guidelines/Our Rules.md: the name", "faq/big.md: larger than 64 KiB", "news/undated.md: a news post",
                      "faq/&lt;b&gt;.txt: the name", "faq/more: ", "connect/linked.md: "):
            assert shown in r.text, shown
        assert ".gitkeep" not in r.text and "6 files" in r.text
        logged = [rec for rec in caplog.records if "left out" in rec.getMessage()]
        assert len(logged) == 6 and all(rec.levelname == "WARNING" for rec in logged)
        clock[0] += 3600  # read again, nothing changed: not in the log again
        client.get(portal_app.ADMIN_PATH)
        assert len([rec for rec in caplog.records if "left out" in rec.getMessage()]) == 6


def test_a_busy_search_and_a_refused_or_failed_sign_in_meet_the_checklist(tmp_path, idp, monkeypatch):
    folder = _content(tmp_path / "c")
    monkeypatch.setattr(portal_app, "SEARCHES_AT_ONCE", 0)  # every search waits for a turn that never comes
    monkeypatch.setattr(portal_app, "SEARCH_WAIT_SECONDS", 0.01)
    with _member(folder, idp, store=_store()) as client:
        r = client.get(portal_app.CATALOG_PATH, params={"q": "pdf"})
        assert r.status_code == 429 and r.headers["retry-after"] == "5" and "Try again" in r.text
        audit("member-catalog-busy", r, query="pdf")
    with _client(folder, idp) as client:
        r = client.get(portal_app.HOME_PATH, headers={"Accept": "application/json"})
        assert r.status_code == 401
        audit("anonymous-sign-in-needed", r)
    with _client(folder, idp, **{portal_app.MEMBER_GROUPS_ENV: "portal-users"}) as client:
        r = _portal_sign_in(client, idp, USER)
        assert r.status_code == 403
        tree = audit("anonymous-not-a-member", r)
        assert not tree.all("nav") or all("crumbs" in n.classes() for n in tree.all("nav"))  # no navigation

    def broken(*args, **kwargs):
        raise oidc.OidcError("the identity provider did not answer")
    monkeypatch.setattr(oidc.OidcLogin, "start", broken)
    with _client(folder, idp) as client:
        r = client.get(portal_app.LOGIN_PATH, params={"next": portal_app.FAQ_PATH})
        assert r.status_code == 503 and f'href="{portal_app.LOGIN_PATH}?next=%2Fportal%2Ffaq"' in r.text
        audit("anonymous-sign-in-failed", r)


def test_search_results_lead_with_the_best_match_and_whom_to_ask(tmp_path, idp):
    hits = [_hit("pdf-tools", summary="Read, split and merge PDF files.", owners=["@team-documents"],
                 last_commit="2026-12-06T09:00:00+00:00"),
            _hit("pdf-forms", kind="mcp", summary="Fill in PDF forms from structured data.", owners=[],
                 last_commit="2026-10-01T09:00:00+00:00"),
            _hit("scan-to-text", kind="tool", summary="Turn scanned pages into searchable text.",
                 owners=["@platform/ocr"])]
    with _member(_content(tmp_path / "c"), idp, store=FakeStore(hits=hits, artifacts=hits)) as client:
        r = client.get(portal_app.CATALOG_PATH, params={"q": "pdf"})
        tree = audit("member-catalog-few", r, query="pdf")
        results = [n for n in tree.all("li") if "result" in n.classes()]
        assert len(results) == 3 and "best" in results[0].classes() and "Best match" in results[0].text()
        assert "Ask @team-documents" in results[0].text() and "Owner unknown" in results[1].text()
        assert tree.all("ol") and 'aria-current="true"' in r.text  # a ranking, with "All" kinds chosen


# ---------- without the script ----------
def test_a_form_whose_session_ended_goes_to_the_sign_in_and_back(tmp_path, idp):
    folder = _content(tmp_path / "c")
    store = FakeStore()
    with _client(folder, idp, store=store) as client:
        page = portal_app.GUIDELINE_PATH + "?id=working-with-ai"
        r = client.post(portal_app.CONFIRM_PATH, data={"id": "working-with-ai", "version": "x"},
                        headers={**FORM, "Referer": PUBLIC + page}, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == portal_app.LOGIN_PATH + "?next=%2Fportal%2Fguideline%3Fid%3Dworking-with-ai"
        r = client.post(portal_app.CONFIRM_PATH, data={"id": "working-with-ai", "version": "x"},
                        headers={**FORM, "Referer": "https://evil.example/portal/faq"}, follow_redirects=False)
        assert r.headers["location"] == portal_app.LOGIN_PATH + "?next=%2Fportal"  # never another site's page
        r = client.post(portal_app.CONFIRM_PATH, json={"id": "working-with-ai", "version": "x"},
                        headers={"Origin": PUBLIC})
        assert r.status_code == 401  # a script keeps its JSON answer
    assert store.rows == []


def test_signing_out_is_a_form_that_works_without_the_script(tmp_path, idp):
    folder = _content(tmp_path / "c")
    with _member(folder, idp) as client:
        home = client.get(portal_app.HOME_PATH).text
        assert f'<form method="post" action="{portal_app.LOGOUT_PATH}"' in home
        r = client.post(portal_app.LOGOUT_PATH, headers=FORM, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == portal_app.SIGNED_OUT_PATH
        cleared = " ".join(r.headers.get_list("set-cookie"))
        assert "__Host-commonbook-member=" in cleared and "__Host-commonbook-admin=" in cleared
        out = client.get(portal_app.SIGNED_OUT_PATH)
        tree = audit("anonymous-signed-out", out)
        assert out.status_code == 200 and f'href="{portal_app.LOGIN_PATH}"' in out.text
        assert not [n for n in tree.all("nav") if "nav" in n.classes()]  # no navigation to pages it cannot open
        assert client.post(portal_app.LOGOUT_PATH, headers={**FORM, "Origin": "https://evil.example"}).status_code == 403
        assert client.post(portal_app.LOGOUT_PATH, headers={**FORM, "Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_the_header_and_navigation(tmp_path, idp):
    folder = _content(tmp_path / "c")
    with _member(folder, idp, store=_store()) as client:
        tree = audit("member-home-header", client.get(portal_app.HOME_PATH))
        nav = next(n for n in tree.all("nav") if "nav" in n.classes())
        names = [" ".join(a.text().split()) for a in nav.walk() if a.tag == "a"]
        assert names[:2] == ["Start here", "Connect"] and names[-1] == "Skills and MCP servers"  # the brand is home
        assert any(n.startswith("Guidelines") and "2 to confirm" in n for n in names)  # the count, also in words
        assert not [a for a in nav.walk() if a.tag == "a" and a.attrs.get("aria-current")]
        brand = next(n for n in tree.all("a") if "brand" in n.classes())
        assert brand.attrs.get("aria-current") == "page" and brand.attrs["href"] == portal_app.HOME_PATH
        assert not [n for n in tree.all("search") if "headsearch" in n.classes()]  # the front page has its own
        faq = Tree(client.get(portal_app.FAQ_PATH).text)
        assert [n for n in faq.all("search") if "headsearch" in n.classes()]
        theme = [n for n in tree.all() if "theme" in n.classes()][0]
        assert "hidden" in theme.attrs and "data-js" in theme.attrs  # only with the script, which remembers the choice
        assert "Uma User" in tree.all("header")[0].text()


# ---------- what administrators see ----------
def test_administrators_see_who_has_not_confirmed_and_can_export_it(tmp_path, idp):
    folder = _content(tmp_path / "c")
    store = FakeStore()
    hostile = {"sub": "u-3", "name": "=HYPERLINK(\"https://evil.example\")", "groups": ["staff"]}
    with _member(folder, idp, USER, store=store) as uma:
        page = uma.get(portal_app.GUIDELINE_PATH, params={"id": "working-with-ai"}).text
        assert uma.post(portal_app.CONFIRM_PATH, data={"id": "working-with-ai", "version": _version(page)},
                        headers=FORM, follow_redirects=False).status_code == 303
        assert uma.get(portal_app.CSV_PATH).status_code == 401  # a member's session is not enough
    with _member(folder, idp, hostile, store=store):
        pass
    with _member(folder, idp, ADMIN, store=store) as admin:
        r = admin.get(portal_app.CONFIRMATIONS_PATH)
        tree = audit("admin-confirmations-two-people", r)
        summary = next(t for t in tree.all("table") if "Per guideline" in t.text())
        rows = [[" ".join(c.text().split()) for c in tr.walk() if c.tag == "td"] for tr in summary.walk() if tr.tag == "tr"]
        rows = [row for row in rows if row]
        page = admin.get(portal_app.GUIDELINE_PATH, params={"id": "working-with-ai"}).text
        code = TEXT["guideline_version_code"].format(code=_version(page)[:12])
        assert rows[0] == [f"Working with AI assistants{code}", "1", "0", "2"]  # Uma confirmed; the hostile name and Ada not
        r = admin.get(portal_app.CONFIRMATIONS_PATH, params={"missing": "working-with-ai"})
        audit("admin-confirmations-not-yet", r)
        assert "Ada Admin" in r.text and "Uma User" not in r.text
        assert "=HYPERLINK(&quot;https://evil.example&quot;)" in r.text  # escaped on the page
        exported = admin.get(portal_app.CSV_PATH, params={"missing": "working-with-ai"})
        assert exported.status_code == 200 and exported.headers["content-type"].startswith("text/csv")
        assert "attachment" in exported.headers["content-disposition"]
        lines = list(csv.reader(io.StringIO(exported.text)))
        assert lines[0][:2] == ["guideline", "name"]
        names = {line[1] for line in lines[1:]}
        assert "Ada Admin" in names and "'=HYPERLINK(\"https://evil.example\")" in names  # not run as a formula
        everything = list(csv.reader(io.StringIO(admin.get(portal_app.CSV_PATH).text)))
        assert everything[0] == ["guideline", "version", "current_version", "name", "email", "subject", "at"]
        assert everything[1][0] == "working-with-ai" and everything[1][2] == "yes"
        assert admin.get(portal_app.CSV_PATH, params={"missing": "no-such"}).status_code == 404
        hub = admin.get(portal_app.ADMIN_PATH)
        audit("admin-hub", hub)
        assert portal_app.CONFIRMATIONS_PATH in hub.text and "Portal content: a folder" in hub.text
        assert 'href="/admin"' not in hub.text  # no sharing: no admin page to send them to
    with _client(folder, idp) as robot:
        bearer = {"Authorization": f"Bearer {ALICE}"}
        assert robot.get(portal_app.CSV_PATH, headers=bearer).status_code == 200
        assert robot.get(portal_app.CSV_PATH, headers={"Authorization": f"Bearer {BOB}"}).status_code == 403


# ---------- the stylesheet and the tokens ----------
def test_a_page_prints_in_the_light_colours_whatever_the_theme():
    """The paper is white: the light ink of the dark theme is not readable on it."""
    printing = STYLE[STYLE.rindex("@media print{"):]
    assert ":root,:root[data-theme]{color-scheme:light}" in printing
    assert STYLE.index(":root[data-theme=dark]{color-scheme:dark}") < STYLE.rindex("@media print{")  # so print wins
    fallback = STYLE[STYLE.index("@supports not (color:light-dark("):].split("\n", 1)[0]
    for dark in ("(prefers-color-scheme:dark)", ":root[data-theme=dark]"):  # browsers without light-dark()
        assert fallback.rindex("@media screen", 0, fallback.index(dark)) > 0


def test_every_colour_pair_meets_its_contrast_in_both_themes_and_with_more_contrast():  # A12
    for theme in (0, 1):
        for more in (False, True):
            colours = resolved(theme, more)
            for pair in PAIRS:
                ratio = contrast(colours[pair.fg], colours[pair.bg])
                assert ratio >= pair.minimum, (theme, more, pair, round(ratio, 2))


# ---------- the colours a text really gets, from the stylesheet ----------
_COMPOUND = re.compile(r"(?P<tag>[a-z][a-z0-9]*|\*)?(?P<rest>(?:[.#][\w-]+|:not\([.#]?[\w-]+\)|:hover)*)")


def _fits(node: Node, compound: str, hover: bool) -> bool | None:
    """Whether one compound selector matches; None for a selector this small matcher does not read."""
    found = _COMPOUND.fullmatch(compound)
    if found is None:
        return None
    if found["tag"] not in (None, "*", node.tag):
        return False
    for part in re.findall(r"[.#][\w-]+|:not\([^)]*\)|:hover", re.sub(r":not\(([^)]*)\)", "", found["rest"])):
        if part == ":hover":
            if not hover:
                return False
        elif part[1:] not in (node.classes() if part[0] == "." else {node.attrs.get("id")}):
            return False
    return not any(_fits(node, inner, hover) for inner in re.findall(r":not\(([^)]*)\)", found["rest"]))


def _matches(node: Node, selector: str, hover: bool) -> bool | None:
    """A selector of compounds with a space or > between them, read from the right."""
    parts = re.sub(r"\s*>\s*", " > ", selector).split()
    fits = _fits(node, parts.pop(), hover)
    if not fits:
        return fits
    while parts:
        child = parts[-1] == ">"
        if child:
            parts.pop()
        wanted = parts.pop()
        above = [node.parent] if child else list(node.ancestors())
        found = next((n for n in above if n is not None and _fits(n, wanted, False)), None)
        if found is None:
            return False
        node = found
    return True


def _specificity(selector: str) -> tuple[int, int, int]:
    plain = re.sub(r":not\(([^)]*)\)", r"\1", selector)
    return (plain.count("#"), len(re.findall(r"\.[\w-]|:hover", plain)), len(re.findall(r"(?:^|[\s>])[a-z]", plain)))


@functools.cache
def _style_rules() -> list[tuple[str, dict[str, str]]]:
    """(selector, declarations) of every rule outside an @ block, in order."""
    css, flat, depth, at = STYLE, [], 0, 0
    for found in re.finditer(r"@[a-z-]+[^{;]*\{", css):  # leave the @ blocks out
        if found.start() < at:
            continue
        flat.append(css[at:found.start()])
        depth, at = 1, found.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[at], 0)
            at += 1
    flat.append(css[at:])
    rules = []
    for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", "".join(flat)):
        declared = dict(d.split(":", 1) for d in body.split(";") if ":" in d)
        rules += [(s.strip(), {k.strip(): v.strip() for k, v in declared.items()})
                  for s in re.split(r",(?![^(]*\))", selectors)]
    return rules


def _token(node: Node, prop: str, hover: bool) -> str | None:
    """The colour token the stylesheet gives `node` itself for `prop` ("color" or "background")."""
    best: tuple | None = None
    for i, (selector, declared) in enumerate(_style_rules()):
        if prop in declared and _matches(node, selector, hover):
            best = max(best or (), (_specificity(selector), i, declared[prop]))
    found = re.fullmatch(r"var\(--([\w-]+)\)", best[2]) if best else None
    return found.group(1) if found else None


def _shown(node: Node, prop: str, hover: bool) -> str:
    """The same, from the nearest element that has one."""
    for n in (node, *node.ancestors()):
        token = _token(n, prop, hover and n is node)
        if token is not None:
            return token
    raise AssertionError((node.tag, node.attrs, prop))


def test_both_confirmation_blocks_are_readable_and_keep_their_text_out_of_the_circle(tmp_path, idp):
    with _member(_content(tmp_path / "c"), idp, store=_store()) as client:
        pages = []
        for gid in ("working-with-ai", "data-and-secrets"):  # one more to confirm, then all of them confirmed
            page = client.get(portal_app.GUIDELINE_PATH, params={"id": gid}).text
            pages.append(client.post(portal_app.CONFIRM_PATH, data={"id": gid, "version": _version(page)}, headers=FORM))
    buttons = []
    for r in pages:
        blocks = [n for n in Tree(r.text).all() if "confirmed" in n.classes()]
        assert [n.attrs.get("role") for n in blocks] == ["status", None]
        for block in blocks:
            circle, words = [n for n in block.children if isinstance(n, Node)][:2]
            assert "big" in circle.classes() and circle.text().strip() == "" and circle.children  # only the icon
            assert "onfirmed" in words.text() and "big" not in words.classes()
            for node in block.walk():
                if not any(isinstance(c, str) and c.strip() for c in node.children):
                    continue
                for hover in (False, True):
                    fg, bg = _shown(node, "color", hover), _shown(node, "background", hover)
                    for colours in (resolved(theme, more) for theme in (0, 1) for more in (False, True)):
                        ratio = contrast(colours[fg], colours[bg])
                        assert ratio >= 4.5, (node.text(), fg, bg, hover, round(ratio, 2))
                if "btn" in node.classes():
                    buttons.append((_shown(node, "color", False), _shown(node, "background", False)))
    assert buttons == [("on-accent", "accent"), ("accent", "surface")]


def test_the_stylesheet_uses_logical_properties_and_moves_only_when_allowed():  # A14, A15
    physical = re.compile(r"(?<![\w-])(left|right|margin-left|margin-right|padding-left|padding-right|border-left|"
                          r"border-right)\s*:|text-align\s*:\s*(left|right)")
    assert not physical.search(STYLE), physical.search(STYLE)
    blocks = []
    for found in re.finditer(r"@media \(prefers-reduced-motion:\s*no-preference\)\s*\{", STYLE):
        depth, i = 1, found.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(STYLE[i], 0)
            i += 1
        blocks.append((found.start(), i))
    for found in re.finditer(r"(?<![\w-])(transition|animation)(-[a-z-]+)?\s*:|@starting-style|@keyframes", STYLE):
        assert any(a < found.start() < b for a, b in blocks), STYLE[found.start() - 40: found.end() + 40]


def test_markdown_images_tables_and_code_are_accessible():  # A13, A8
    out = render("![A diagram of the flow](https://evil.example/x.png)\n\n![](https://evil.example/pixel.png)\n\n"
                 "| a | b |\n|---|---|\n| 1 | 2 |\n\n```\ncode\n```\n")
    assert '<span class="img-alt">[Image: A diagram of the flow]</span>' in out
    assert out.count("img-alt") == 1 and "evil.example" not in out  # an empty description renders nothing
    assert '<div class="table-wrap" role="region" tabindex="0" aria-label="Table, scrolls sideways"><table>' in out
    assert '<div class="table-wrap code" role="region" tabindex="0" aria-label="Code, scrolls sideways"><pre>' in out


# ---------- the content model ----------
def test_the_new_frontmatter_is_read_and_does_not_change_a_version():
    plain = portal_content.parse_doc("guidelines", "x.md", "---\ntitle: X\n---\nThe rule.\n")
    full = portal_content.parse_doc("guidelines", "x.md", "---\ntitle: X\nsummary: One line.\nupdated: 2026-12-18\n"
                                    "change: Fixed a typo.\nlang: nl\n---\nThe rule.\n")
    assert full.version == plain.version
    assert (full.summary, full.updated, full.change, full.lang) == ("One line.", "2026-12-18", "Fixed a typo.", "nl")
    bad = portal_content.parse_doc("guidelines", "x.md", "---\ntitle: X\nupdated: 2026-02-30\nlang: '\"><b>'\n---\nx\n")
    assert bad.updated is None and bad.lang == ""  # not a day, not a language tag: left out
    step = portal_content.parse_doc("onboarding", "s.md", "---\ntitle: S\ndone: It works.\ncheck: guidelines\n---\nx\n")
    assert (step.done, step.check) == ("It works.", "guidelines")
    other = portal_content.parse_doc("onboarding", "s.md", "---\ntitle: S\ncheck: everything\n---\nx\n")
    assert other.check == ""
    question = portal_content.parse_doc("faq", "q.md", "---\nquestion: Q?\ntopic: Tokens\n---\nA.\n")
    assert question.topic == "Tokens"


def test_the_starter_pack_has_what_the_design_needs():
    snapshot = portal_content.parse(portal_content.DirSource(STARTER).files(None), "files")
    assert all(d.summary and d.updated for d in snapshot.guidelines)
    assert all(d.done for d in snapshot.onboarding)
    assert [d.id for d in snapshot.onboarding if d.check == "guidelines"] == ["read-the-guidelines"]
    assert all("## Check that it works" in d.body for d in snapshot.connect)
    assert snapshot.home is not None and "- New here?" not in snapshot.home.body  # the four doors replace the list


# ---------- review points: CSV cells, the row limit, other issuers, the fragment ----------
@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠"])
def test_a_csv_cell_that_starts_like_a_formula_gets_a_quote(start):
    """Every leading character on the OWASP CSV Injection page, also after leading whitespace."""
    assert portal_app._csv_cell(start + "1+2") == "'" + start + "1+2"
    assert portal_app._csv_cell("  " + start + "1+2") == "'  " + start + "1+2"
    assert portal_app._csv_cell("　" + start + "SUM(A1)") == "'　" + start + "SUM(A1)"


@pytest.mark.parametrize("value,expected", [("Ada Admin", "Ada Admin"), ("a=b", "a=b"), ("", ""), (None, ""),
                                            (" plain", " plain"), (42, "42")])
def test_a_csv_cell_without_a_formula_start_is_unchanged(value, expected):
    assert portal_app._csv_cell(value) == expected


def _summary_rows(admin) -> list[list[str]]:
    tree = Tree(admin.get(portal_app.CONFIRMATIONS_PATH).text)
    summary = next(t for t in tree.all("table") if "Per guideline" in t.text())
    rows = [[" ".join(c.text().split()) for c in tr.walk() if c.tag == "td"] for tr in summary.walk() if tr.tag == "tr"]
    return [row[1:] for row in rows if row]


def _confirm_first(folder, idp, store) -> str:
    """Uma confirms working-with-ai; returns its version."""
    with _member(folder, idp, USER, store=store) as uma:
        version = _version(uma.get(portal_app.GUIDELINE_PATH, params={"id": "working-with-ai"}).text)
        assert uma.post(portal_app.CONFIRM_PATH, data={"id": "working-with-ai", "version": version},
                        headers=FORM, follow_redirects=False).status_code == 303
    return version


def test_confirmations_from_another_issuer_count_nowhere(tmp_path, idp):
    folder = _content(tmp_path / "c")
    store = FakeStore()
    version = _confirm_first(folder, idp, store)
    store.confirm_guideline("https://other-idp.example", "x-1", "Other Issuer", "working-with-ai", version)
    store.confirm_guideline("https://other-idp.example", "x-1", "Other Issuer", "data-and-secrets", "0" * 64)
    with _member(folder, idp, ADMIN, store=store) as admin:
        # Uma confirmed, Ada not; the other issuer's person is in no column: confirmed + not confirmed = 2 people.
        assert _summary_rows(admin) == [["1", "0", "1"], ["0", "0", "2"]]
        assert "Other Issuer" not in admin.get(portal_app.CONFIRMATIONS_PATH, params={"missing": "working-with-ai"}).text


def test_the_summary_counts_only_people_known_here():
    doc = portal_content.Doc(id="g", title="G", body="", version="v2")
    people = [{"id": 1}, {"id": 2}]
    rows = [{"person": 1, "guideline": "g", "version": "v2"}, {"person": 2, "guideline": "g", "version": "v1"},
            {"person": 9, "guideline": "g", "version": "v2"}, {"person": 1, "guideline": "other", "version": "v1"}]
    summary = portal_app.summarize_confirmations(doc, rows, people)
    assert summary.current == {1} and summary.older == {2} and [p["id"] for p in summary.missing] == [2]
    assert len(summary.current) + len(summary.missing) == len(people)
    everyone = portal_app.summarize_confirmations(doc, rows, None)  # the people could not be read
    assert everyone.current == {1, 9} and everyone.older == {2} and everyone.missing is None


def test_past_the_row_limit_the_page_warns_and_the_csv_is_refused(tmp_path, idp, monkeypatch):
    folder = _content(tmp_path / "c")
    store = FakeStore()
    _confirm_first(folder, idp, store)
    with _member(folder, idp, ADMIN, store=store) as admin:
        assert TEXT["confirmations_limited_title"] not in admin.get(portal_app.CONFIRMATIONS_PATH).text
        assert admin.get(portal_app.CSV_PATH).status_code == 200  # one row, limit not reached
        monkeypatch.setattr(portal_app, "CONFIRMATIONS_MAX", 1)
        assert admin.get(portal_app.CSV_PATH).status_code == 200  # exactly at the limit: complete
        store.confirm_guideline(oidc_issuer(store), "u-2", "Uma User", "data-and-secrets", "0" * 64)
        page = admin.get(portal_app.CONFIRMATIONS_PATH)
        audit("admin-confirmations-limited", page)
        assert TEXT["confirmations_limited_title"] in page.text
        assert TEXT["confirmations_limited_title"] in admin.get(portal_app.CONFIRMATIONS_PATH,
                                                                params={"missing": "working-with-ai"}).text
        for params in ({}, {"missing": "working-with-ai"}):
            refused = admin.get(portal_app.CSV_PATH, params=params)
            assert refused.status_code == 409 and "1 confirmations" in refused.json()["error"]
        # the JSON export follows the same rule: a file without the oldest confirmations would look complete
        refused = admin.get(portal_app.EXPORT_PATH)
        assert refused.status_code == 409 and "1 confirmations" in refused.json()["error"]
        monkeypatch.setattr(portal_app, "CONFIRMATIONS_MAX", 2)
        assert len(admin.get(portal_app.EXPORT_PATH).json()["confirmations"]) == 2  # exactly at the limit: complete


def oidc_issuer(store: FakeStore) -> str:
    """The issuer the people in the fake store signed in with (all from the test identity provider)."""
    return next(i for (i, _s) in store.people)


def test_a_malformed_fragment_cannot_stop_the_script():
    """decodeURIComponent throws on "#%E0"; every call sits in a try, or the theme buttons and copy bars after it
    would never be set up (checked in Chromium with a harness page too)."""
    calls = portal_pages.SCRIPT.count("decodeURIComponent(")
    guarded = len(re.findall(r"try \{[^}]*decodeURIComponent\(", portal_pages.SCRIPT))
    assert calls >= 1 and guarded == calls


def test_without_the_people_the_page_says_it_cannot_count(tmp_path, idp, monkeypatch):
    """The admin API answers 503 when the people cannot be read; the portal page then shows no numbers either (they
    would include other issuers), but says it cannot count right now."""
    folder = _content(tmp_path / "c")
    store = FakeStore()
    _confirm_first(folder, idp, store)
    store.confirm_guideline("https://other-idp.example", "x-1", "Other Issuer", "working-with-ai", "0" * 64)
    with _member(folder, idp, ADMIN, store=store) as admin:
        assert _summary_rows(admin)  # the people can be read: numbers
        monkeypatch.setattr(store, "list_people", lambda: (_ for _ in ()).throw(RuntimeError("down")))
        page = admin.get(portal_app.CONFIRMATIONS_PATH)
        assert page.status_code == 200
        assert TEXT["confirmations_cannot_count"] in page.text and TEXT["confirmations_people_unknown"] in page.text
        assert "Per guideline" not in page.text  # no summary table with numbers
        audit("admin-confirmations-cannot-count", page)
