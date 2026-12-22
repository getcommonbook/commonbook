# SPDX-License-Identifier: AGPL-3.0-or-later
"""Guideline confirmations on the admin page (mcp/confirmations.py): counts, names only on request, the CSV export,
and who may ask. A fake identity provider, the portal's starter content and an in-memory store; never a real one."""
from __future__ import annotations

import csv
import io
import shutil
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from test_accounts import ALICE, BOB, FakeAccountStore, _as
from test_oidc import ADMIN, PUBLIC, USER, FakeIdP, _env, _sign_in
from test_portal import _portal_sign_in
from test_portal_pages import Tree
from test_share import FakeGitea

from commonbook.confirmations import capped, csv_cell
from commonbook.mcp import accounts as acc
from commonbook.mcp import confirmations as conf
from commonbook.mcp import server as srv
from commonbook.portal import app as portal_app
from commonbook.portal import load_config

STARTER = Path(__file__).resolve().parent.parent / "integrations" / "portal-starter"
GUIDELINE = "working-with-ai"


class Store(FakeAccountStore):
    """The account store of test_accounts plus the confirmations the portal keeps."""

    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []

    def ensure_portal_tables(self):
        pass

    def portal_snapshot(self, issuer):
        self._up()
        people = [p["subject"] for p in self.people.values() if p["issuer"] == issuer]
        return people, [p["subject"] for i, p in self.people.items() if "member" in self.roles.get(i, ())]

    def confirm(self, person, guideline, version, at):
        self.rows.insert(0, {"person": person, "guideline": guideline, "version": version, "at": at})

    def confirmations(self, limit=10000):
        self._up()
        return [{"person": r["person"], "subject": self.people[r["person"]]["subject"],
                 "name": self.people[r["person"]]["name"] or "", "email": self.people[r["person"]]["email"],
                 "guideline": r["guideline"], "version": r["version"], "at": r["at"]} for r in self.rows[:limit]]


@pytest.fixture
def idp():
    fake = FakeIdP()
    yield fake
    fake.close()


@pytest.fixture
def store():
    return Store()


@pytest.fixture
def gitea():  # the admin page, and with it this API, exists only with sharing set up
    fake = FakeGitea()
    yield fake
    fake.close()


def _client(tmp_path, idp, store, gitea, portal=True):
    login = srv.load_login(_env(idp))
    site = None
    if portal:
        folder = tmp_path / "content"
        shutil.copytree(STARTER, folder)
        site = load_config({portal_app.DIR_ENV: str(folder)}, login)
    tokens = srv.load_tokens(None, f"alice:{srv.hash_token(ALICE)}, bob:{srv.hash_token(BOB)}")
    accounts = acc.Accounts(lambda: store, srv.token_sources(None, tokens), frozenset({"alice"}), login.config,
                            portal=site is not None)
    server = srv.build_server(lambda: store, share_target=gitea.target, admins=frozenset({"alice"}), reviewer=None,
                              oidc=login, accounts=accounts, portal=site)
    app = srv.http_app(server, "0.0.0.0", tokens, oidc=login, accounts=accounts, portal=site)
    return TestClient(app, base_url=PUBLIC), login.config.issuer


def _version(client) -> str:
    r = client.get(conf.PATH, headers=_as(ALICE))
    assert r.status_code == 200, r.text
    return next(g["version"] for g in r.json()["guidelines"] if g["id"] == GUIDELINE)


def _people(store, issuer) -> tuple[int, int, int, int]:
    """Four people: one confirmed the current version, one an older one, one nothing, and one at another issuer."""
    ada = store.record_sign_in(issuer, "s-ada", "Ada", "ada@example.org", True, "")
    bob = store.record_sign_in(issuer, "s-bob", "=HYPERLINK(\"x\")", "+bob@example.org", True, "")
    cy = store.record_sign_in(issuer, "s-cy", "Cy", None, False, "")
    other = store.record_sign_in("https://other.example", "s-zed", "Zed", "zed@example.org", True, "")
    return ada, bob, cy, other


def test_the_page_learns_that_the_portal_is_on(tmp_path, idp, store, gitea):
    client, _ = _client(tmp_path, idp, store, gitea)
    with client:
        assert client.get(srv.ADMIN_CONFIG).json() == {"oidc": True, "tokens": True, "accounts": True, "portal": True}
    client, _ = _client(tmp_path / "x", idp, store, gitea, portal=False)
    with client:
        assert client.get(srv.ADMIN_CONFIG).json() == {"oidc": True, "tokens": True, "accounts": True}
        assert client.get(conf.PATH, headers=_as(ALICE)).status_code == 404  # no portal, no route


@pytest.mark.parametrize("path", [conf.PATH, conf.PATH + "?guideline=" + GUIDELINE,
                                  conf.CSV_PATH + "?guideline=" + GUIDELINE])
def test_only_an_administrator_may_ask(tmp_path, idp, store, gitea, path):
    client, _ = _client(tmp_path, idp, store, gitea)
    with client:
        assert client.get(path).status_code == 401
        r = client.get(path, headers=_as(BOB))
        assert r.status_code == 403 and r.json() == {"error": srv.NOT_ADMIN_TOKEN}
        assert r.headers["cache-control"] == "no-store"
        assert client.get(path, headers=_as(ALICE)).status_code == 200
        assert _sign_in(client, idp, ADMIN).status_code == 303  # an administrator's session cookie reaches it too
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-store"


def test_the_session_paths_are_exact():
    for path in (conf.PATH, conf.CSV_PATH):
        assert srv.ADMIN_SESSION_PATHS.fullmatch(path), path
    for path in (conf.PATH + "/", conf.PATH + "x", conf.PATH + ".json", conf.CSV_PATH + "/1", "/admin/api/confirm"):
        assert not srv.ADMIN_SESSION_PATHS.fullmatch(path), path


def test_counts_per_guideline_and_version_without_names(tmp_path, idp, store, gitea):
    client, issuer = _client(tmp_path, idp, store, gitea)
    with client:
        version = _version(client)
        ada, bob, cy, other = _people(store, issuer)
        store.confirm(bob, GUIDELINE, "f" * 64, "2026-11-01T10:00:00+00:00")
        store.confirm(ada, GUIDELINE, version, "2026-12-18T10:00:00+00:00")
        store.confirm(other, GUIDELINE, version, "2026-12-18T11:00:00+00:00")  # another issuer: not counted
        r = client.get(conf.PATH, headers=_as(ALICE))
    assert r.status_code == 200
    body = r.json()
    assert body["people_known"] == 3 and body["limited"] is False
    g = next(g for g in body["guidelines"] if g["id"] == GUIDELINE)
    assert (g["current"], g["older"], g["open"], g["missing"]) == (1, 1, 1, 2)
    assert g["versions"] == [{"version": version, "current": True, "people": 1},
                             {"version": "f" * 64, "current": False, "people": 1}]
    other_guideline = next(g for g in body["guidelines"] if g["id"] != GUIDELINE)
    assert (other_guideline["current"], other_guideline["older"], other_guideline["open"]) == (0, 0, 3)
    for name in ("Ada", "HYPERLINK", "Cy", "Zed", "example.org"):
        assert name not in r.text, name  # names only when asked for one guideline


def test_names_for_one_guideline_on_request(tmp_path, idp, store, gitea, caplog):
    caplog.set_level("INFO", logger="commonbook.confirmations")
    client, issuer = _client(tmp_path, idp, store, gitea)
    with client:
        version = _version(client)
        ada, bob, cy, _ = _people(store, issuer)
        store.confirm(bob, GUIDELINE, "e" * 64, "2026-10-01T10:00:00+00:00")
        store.confirm(bob, GUIDELINE, "f" * 64, "2026-11-01T10:00:00+00:00")
        store.confirm(ada, GUIDELINE, version, "2026-12-18T10:00:00+00:00")
        r = client.get(conf.PATH, params={"guideline": GUIDELINE}, headers=_as(ALICE))
        assert r.status_code == 200
        body = r.json()
        assert body["guideline"]["id"] == GUIDELINE and body["guideline"]["version"] == version
        assert [(p["name"], p["state"], p["version"]) for p in body["people"]] == [
            ("Cy", "open", None), ("=HYPERLINK(\"x\")", "older", "f" * 64), ("Ada", "current", version)]
        assert body["people"][1]["at"] == "2026-11-01T10:00:00+00:00"  # the latest older confirmation
        assert "admin=alice via=token listed people guideline=working-with-ai (3)" in caplog.text
        assert client.get(conf.PATH, params={"guideline": "nope"}, headers=_as(ALICE)).status_code == 404
        assert client.get(conf.PATH + "?guideline=a&guideline=b", headers=_as(ALICE)).status_code == 400
        assert client.get(conf.PATH + "?guideline=", headers=_as(ALICE)).status_code == 400
        assert client.get(conf.PATH, params={"guideline": "x" * 300}, headers=_as(ALICE)).status_code == 400


def test_the_csv_export_cannot_run_formulas(tmp_path, idp, store, gitea, caplog):
    caplog.set_level("INFO", logger="commonbook.confirmations")
    client, issuer = _client(tmp_path, idp, store, gitea)
    with client:
        version = _version(client)
        ada, bob, cy, _ = _people(store, issuer)
        store.confirm(ada, GUIDELINE, version, "2026-12-18T10:00:00+00:00")
        r = client.get(conf.CSV_PATH, params={"guideline": GUIDELINE, "state": "all"}, headers=_as(ALICE))
        assert r.status_code == 200
        assert r.headers["content-type"] == "text/csv; charset=utf-8"
        assert r.headers["content-disposition"] == 'attachment; filename="guideline-confirmations.csv"'
        assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
        rows = list(csv.reader(io.StringIO(r.text)))
        assert rows[0] == ["guideline", "guideline_title", "current_version", "name", "email", "state",
                           "confirmed_version", "confirmed_at"]
        by_name = {row[3]: row for row in rows[1:]}
        assert set(by_name) == {"Cy", "'=HYPERLINK(\"x\")", "Ada"}
        assert by_name["'=HYPERLINK(\"x\")"][4] == "'+bob@example.org"
        assert by_name["Ada"][5:] == ["current", version, "2026-12-18T10:00:00+00:00"]
        assert "exported people guideline=working-with-ai state=all (3)" in caplog.text

        r = client.get(conf.CSV_PATH, params={"guideline": GUIDELINE, "state": "open"}, headers=_as(ALICE))
        assert [row[3] for row in csv.reader(io.StringIO(r.text))][1:] == ["'=HYPERLINK(\"x\")", "Cy"]
        store.confirm(bob, GUIDELINE, "f" * 64, "2026-11-01T10:00:00+00:00")  # Bob: an older version only
        groups = {state: [row[3] for row in csv.reader(io.StringIO(client.get(
            conf.CSV_PATH, params={"guideline": GUIDELINE, "state": state}, headers=_as(ALICE)).text))][1:]
            for state in ("open", "older", "missing")}
        assert groups == {"open": ["Cy"], "older": ["'=HYPERLINK(\"x\")"], "missing": ["Cy", "'=HYPERLINK(\"x\")"]}
        for params in ({}, {"guideline": GUIDELINE, "state": "maybe"}, {"guideline": ""}):
            assert client.get(conf.CSV_PATH, params=params, headers=_as(ALICE)).status_code == 400, params
        assert client.get(conf.CSV_PATH, params={"guideline": "nope"}, headers=_as(ALICE)).status_code == 404


def test_a_store_that_is_down_says_so_without_details(tmp_path, idp, store, gitea, caplog):
    client, _ = _client(tmp_path, idp, store, gitea)
    with client:
        store.down = True
        for path in (conf.PATH, conf.CSV_PATH + "?guideline=" + GUIDELINE):
            r = client.get(path, headers=_as(ALICE))
            assert r.status_code == 503 and r.json() == {"error": conf.UNAVAILABLE}, path
    assert "the database is down" not in caplog.text


def test_content_that_cannot_be_read_says_so(tmp_path, idp, store, gitea):
    client, _ = _client(tmp_path, idp, store, gitea)
    shutil.rmtree(tmp_path / "content")
    with client:
        r = client.get(conf.PATH, headers=_as(ALICE))
    assert r.status_code == 503 and r.json() == {"error": conf.CONTENT_UNAVAILABLE}


class _Doc:
    def __init__(self, gid, version):
        self.id, self.title, self.version = gid, gid.title(), version


def test_counts_say_when_they_rest_on_the_newest_rows_only():
    people = [{"id": 1, "issuer": "i", "name": "A"}]
    rows = [{"person": 1, "guideline": "g", "version": "v", "at": "2026-12-01T00:00:00+00:00"}] * 3
    # a read of limit + 1 rows: more than the limit means limited; exactly the limit is complete (the portal's rule)
    for limit, limited in ((2, True), (3, False), (4, False)):
        counted, more = capped(rows, limit)
        assert more is limited and len(counted) == min(limit, 3)
        answer = conf.summary([_Doc("g", "v")], people, counted, "i", more, rows_max=limit)
        assert answer["limited"] is limited and answer["rows_max"] == limit
    assert conf.summary([_Doc("g", "v")], people, rows, None, False)["people_known"] == 0  # no issuer: nobody is known


# The leading characters of OWASP's "CSV Injection" page (https://owasp.org/www-community/attacks/CSV_Injection):
# = + - @, tab, carriage return, line feed and the full-width variants; leading whitespace is this module's own addition.
@pytest.mark.parametrize(("value", "cell"), [
    ("=1+2", "'=1+2"), ("+1", "'+1"), ("-1", "'-1"), ("@SUM(A1)", "'@SUM(A1)"),
    ("\tx", "'\tx"), ("\rx", "'\rx"), ("\nx", "'\nx"),
    ("＝SUM(A1)", "'＝SUM(A1)"), ("＋1", "'＋1"), ("－1", "'－1"), ("＠A1", "'＠A1"),
    (" =1+1", "' =1+1"), (" =1+1", "' =1+1"), ("　＝1", "'　＝1"), ("  @x", "'  @x"),
    ("Ada", "Ada"), (None, ""), ("a=b", "a=b"), ("ada@example.org", "ada@example.org"), (" Ada", " Ada"),
])
def test_a_cell_that_looks_like_a_formula_is_text(value, cell):
    assert csv_cell(value) == cell  # the one function both pages use (commonbook.confirmations)


def test_a_defused_cell_stays_one_quoted_field():
    doc = _Doc("g", "v")
    text = conf.csv_text(doc, [{"name": '=HYPERLINK("http://x","y")', "email": "＝1", "state": "open",
                                "version": None, "at": None}])
    row = list(csv.reader(io.StringIO(text)))[1]
    assert row[3] == '\'=HYPERLINK("http://x","y")' and row[4] == "'＝1"
    assert '"\'=HYPERLINK(""http://x"",""y"")"' in text  # every field quoted, embedded quotes doubled


def test_the_export_is_refused_when_the_counts_rest_on_the_newest_rows_only(tmp_path, idp, store, gitea, monkeypatch):
    monkeypatch.setattr(conf, "ROWS_MAX", 2)
    client, issuer = _client(tmp_path, idp, store, gitea)
    with client:
        version = _version(client)
        ada, bob, cy, _ = _people(store, issuer)
        store.confirm(ada, GUIDELINE, version, "2026-10-01T10:00:00+00:00")  # the oldest: beyond the limit
        store.confirm(bob, GUIDELINE, version, "2026-11-01T10:00:00+00:00")
        store.confirm(cy, GUIDELINE, version, "2026-12-01T10:00:00+00:00")
        r = client.get(conf.CSV_PATH, params={"guideline": GUIDELINE, "state": "open"}, headers=_as(ALICE))
        assert r.status_code == 409 and r.json() == {"error": conf.LIMITED_EXPORT.format(n=2)}
        assert "not confirmed" in r.json()["error"]
        summary = client.get(conf.PATH, headers=_as(ALICE)).json()
        assert summary["limited"] is True and summary["rows_max"] == 2  # the page warns too
        monkeypatch.setattr(conf, "ROWS_MAX", 4)
        r = client.get(conf.CSV_PATH, params={"guideline": GUIDELINE, "state": "open"}, headers=_as(ALICE))
        assert r.status_code == 200 and "s-" not in r.text


def test_a_portal_member_cookie_never_reaches_the_confirmations(tmp_path, idp, store, gitea):
    client, _ = _client(tmp_path, idp, store, gitea)
    with client:
        r = _portal_sign_in(client, idp, USER)
        assert r.status_code == 303 and client.cookies.get("__Host-commonbook-member")
        assert client.cookies.get("__Host-commonbook-admin") is None
        for path in (conf.PATH, conf.PATH + "?guideline=" + GUIDELINE, conf.CSV_PATH + "?guideline=" + GUIDELINE):
            r = client.get(path)
            assert r.status_code == 401, path
            assert "Dana" not in r.text and "example.org" not in r.text


def _portal_counts(client) -> list[tuple[int, int, int]]:
    """(confirmed the current version, an older one only, not the current one) per guideline, as /portal/admin's
    confirmations page shows them, in the content's order."""
    page = client.get(portal_app.CONFIRMATIONS_PATH)
    assert page.status_code == 200, page.text
    table = next(t for t in Tree(page.text).all("table") if "Per guideline" in t.text())
    rows = [[" ".join(c.text().split()) for c in tr.walk() if c.tag == "td"] for tr in table.walk() if tr.tag == "tr"]
    return [(int(r[1]), int(r[2]), int(r[3])) for r in rows if r]


def test_the_portal_and_the_admin_page_count_the_same(tmp_path, idp, store, gitea):
    """One count for both pages (commonbook.confirmations): the same store, rows and people give the same numbers on
    /portal/admin and in /admin/api/confirmations, other issuers and older versions included."""
    client, issuer = _client(tmp_path, idp, store, gitea)
    with client:
        version = _version(client)
        ada, bob, cy, other = _people(store, issuer)
        dan = store.record_sign_in(issuer, "s-dan", "Dan", "dan@example.org", True, "")
        store.confirm(ada, GUIDELINE, version, "2026-12-01T10:00:00+00:00")
        store.confirm(bob, GUIDELINE, "0" * 64, "2026-11-01T10:00:00+00:00")
        store.confirm(dan, GUIDELINE, "0" * 64, "2026-10-01T10:00:00+00:00")
        store.confirm(dan, GUIDELINE, version, "2026-12-02T10:00:00+00:00")  # older first, then the current one
        store.confirm(other, GUIDELINE, version, "2026-12-03T10:00:00+00:00")  # another issuer: counts nowhere
        assert _portal_sign_in(client, idp, ADMIN).status_code == 303  # the portal's administrator, a person too
        portal = _portal_counts(client)
        api = client.get(conf.PATH, headers=_as(ALICE)).json()
        admin_page = [(g["current"], g["older"], g["missing"]) for g in api["guidelines"]]
        assert all(g["missing"] == g["older"] + g["open"] for g in api["guidelines"])
        assert portal == admin_page and len(portal) >= 2
        assert admin_page[[g["id"] for g in api["guidelines"]].index(GUIDELINE)] == (2, 1, 3)
        assert all(sum(row[::2]) == api["people_known"] for row in admin_page)  # confirmed + not confirmed = everyone


def test_the_portal_and_the_admin_page_link_to_each_other(tmp_path, idp, store, gitea):
    """The portal's administrators' hub and confirmations page link to the admin page; the admin page carries the
    portal's menu, with that hub as the current place, and its confirmations section links to the portal's page."""
    from commonbook.mcp.admin_page import PAGE

    client, _ = _client(tmp_path, idp, store, gitea)
    with client:
        assert _portal_sign_in(client, idp, ADMIN).status_code == 303
        hub = client.get(portal_app.ADMIN_PATH).text
        assert f'href="{portal_app.ADMIN_PAGE_PATH}"' in hub and f'href="{portal_app.CONFIRMATIONS_PATH}"' in hub
        page = client.get(portal_app.CONFIRMATIONS_PATH).text
        assert f'href="{portal_app.ADMIN_PAGE_PATH}#confirmations-view"' in page
        served = client.get(srv.ADMIN_PATH)
        assert f'<a href="{portal_app.ADMIN_PATH}" aria-current="true">' in served.text
        assert served.headers["content-security-policy"] == srv._csp(served.text)  # the hashes are of this very page
    assert portal_app.ADMIN_PAGE_PATH == "/admin" and 'id="confirmations-view"' in PAGE
    assert f'PORTAL_CONFIRMATIONS = "{portal_app.CONFIRMATIONS_PATH}"' in PAGE
