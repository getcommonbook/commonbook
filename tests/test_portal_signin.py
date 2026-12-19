# SPDX-License-Identifier: AGPL-3.0-or-later
"""A browser that opens a portal page without a session, through the server's own middleware (http_app: BearerAuth,
AdminSessions, HostGuard, RouteGuard), in both access modes, with and without agent tokens configured."""
from __future__ import annotations

import urllib.parse

import pytest
from starlette.testclient import TestClient
from test_oidc import ALICE, PUBLIC, USER, FakeIdP, _env
from test_portal import BOB, JSON_PAGE, FakeStore, _content, _site

from commonbook.mcp import accounts as accounts_mod
from commonbook.mcp import oidc
from commonbook.mcp import server as srv
from commonbook.portal import app as portal_app

PAGES = sorted(portal_app.RETURN_PATHS)
READ_PAGES = sorted(portal_app.RETURN_PATHS - {portal_app.ADMIN_PATH, portal_app.CONFIRMATIONS_PATH})


@pytest.fixture
def idp():
    fake = FakeIdP()
    yield fake
    fake.close()


@pytest.fixture
def folder(tmp_path):
    return _content(tmp_path / "content")


def _app(folder, idp, access: str, tokens: bool) -> TestClient:
    """As main() builds it. Without tokens the server must listen on loopback; the Host is the public URL's."""
    login = srv.load_login(_env(idp)) if idp is not None else None
    site = _site(folder, login, access)
    store = FakeStore()
    configured = srv.load_tokens(None, f"alice:{srv.hash_token(ALICE)},bob:{srv.hash_token(BOB)}") if tokens else []
    accounts = accounts_mod.Accounts(lambda: store, {"alice": srv.TOKENS_ENV, "bob": srv.TOKENS_ENV} if tokens else {},
                                     frozenset({"alice"}), login.config if login is not None else None, portal=True,
                                     check_tokens=tokens)
    server = srv.build_server(lambda: store, share_target=None, admins=frozenset({"alice"}), reviewer=None,
                              oidc=login, accounts=accounts, portal=site)
    host = "0.0.0.0" if tokens else "127.0.0.1"
    app = srv.http_app(server, host, configured, oidc=login, accounts=accounts, portal=site)
    return TestClient(app, base_url=PUBLIC, follow_redirects=False)


def _to_sign_in(wanted: str) -> str:
    return portal_app.LOGIN_PATH + "?" + urllib.parse.urlencode({portal_app.NEXT: wanted})


@pytest.mark.parametrize("tokens", [True, False], ids=["tokens", "no-tokens"])
def test_signed_in_mode_sends_a_browser_to_the_sign_in_from_every_page(folder, idp, tokens):
    with _app(folder, idp, "signed-in", tokens) as client:
        for path in PAGES:
            for method in ("GET", "HEAD"):
                r = client.request(method, path)
                assert r.status_code == 303 and r.headers["location"] == _to_sign_in(path), (method, path, r.text)
                assert r.headers["cache-control"] == "no-store"
            r = client.get(path, headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
            assert r.status_code == 303, path
            slash = client.get(path + "/")  # a link with a slash after it: to the page, relative, then as above
            assert slash.status_code == 308 and slash.headers["location"] == path, path
        r = client.get(portal_app.GUIDELINE_PATH, params={"id": "working-with-ai"})
        assert r.headers["location"] == _to_sign_in(portal_app.GUIDELINE_PATH + "?id=working-with-ai")
        assert client.get(portal_app.LOGIN_PATH).status_code == 302


@pytest.mark.parametrize("tokens", [True, False], ids=["tokens", "no-tokens"])
def test_requests_that_are_not_a_browser_opening_a_page_keep_their_401(folder, idp, tokens):
    with _app(folder, idp, "signed-in", tokens) as client:
        for path in PAGES:
            r = client.get(path, headers={"Accept": "application/json"})
            assert r.status_code == 401 and r.headers["content-type"].startswith("text/html"), path
        r = client.post(portal_app.CONFIRM_PATH, json={"id": "working-with-ai", "version": "0" * 64}, headers=JSON_PAGE)
        assert r.status_code == 401 and r.headers["content-type"] == "application/json"
        assert client.get(portal_app.EXPORT_PATH).status_code == 401
        assert client.get(portal_app.HOME_PATH, headers={"Authorization": "Bearer not-a-token"}).status_code == 401
        assert client.get(oidc.ME_PATH).status_code == 401  # the admin side is unchanged


def test_an_agent_token_keeps_its_answers(folder, idp):
    with _app(folder, idp, "signed-in", tokens=True) as client:
        for token in (ALICE, BOB):
            headers = {"Authorization": f"Bearer {token}"}
            r = client.get(portal_app.HOME_PATH, headers=headers)
            assert r.status_code == 401 and r.headers["content-type"].startswith("text/html")  # pages need a person
        assert client.get(portal_app.EXPORT_PATH, headers={"Authorization": f"Bearer {ALICE}"}).status_code == 200
        assert client.get(portal_app.EXPORT_PATH, headers={"Authorization": f"Bearer {BOB}"}).status_code == 403
        assert client.get("/mcp").status_code == 401  # still behind BearerAuth
        assert client.post("/hint", json={}).status_code == 401
        assert client.get(portal_app.PREFIX + "/unknown").status_code == 404  # below the portal: its own 404


@pytest.mark.parametrize("tokens", [True, False], ids=["tokens", "no-tokens"])
@pytest.mark.parametrize("with_login", [True, False], ids=["oidc", "no-oidc"])
def test_network_mode_pages_are_readable_without_a_token(folder, idp, tokens, with_login):
    with _app(folder, idp if with_login else None, "network", tokens) as client:
        for path in READ_PAGES:
            r = client.get(path)
            expected = 404 if path in (portal_app.GUIDELINE_PATH, portal_app.ITEM_PATH) else 200  # no ?id= or key
            assert r.status_code == expected and r.headers["content-type"].startswith("text/html"), path
        r = client.get(portal_app.CONFIRMATIONS_PATH)  # an administrator's page: to the sign-in when there is one
        assert r.status_code == (303 if with_login else 401)


def test_after_the_sign_in_the_person_lands_on_the_page_they_asked_for(folder, idp):
    wanted = portal_app.GUIDELINE_PATH + "?id=working-with-ai"
    with _app(folder, idp, "signed-in", tokens=True) as client:
        r = client.get(wanted)
        r = client.get(r.headers["location"])
        assert r.status_code == 302
        code = idp.authorize(r.headers["location"], USER)
        r = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": idp.grants[code]["state"]})
        assert r.status_code == 303 and r.headers["location"] == wanted
        assert client.get(wanted).status_code == 200


@pytest.mark.parametrize("hostile", [
    "https://evil.example/portal", "//evil.example/portal", "/\\evil.example", "/portal\\faq", "javascript:alert(1)",
    "/admin", "/portal/login", "/portal/logout", "/portal/guideline/confirm", "/portal/admin/confirmations.json",
    "/portal/../admin", "/portal/faq#top", "/portal/faq/", "http:/portal", "/portal?" + "a=1&" * 20,
    "/portal?" + "x" * 2000, "", None, 7,
])
def test_a_sign_in_never_returns_outside_the_portal_pages(folder, idp, hostile):
    assert portal_app.return_target(hostile) == portal_app.HOME_PATH
    with _app(folder, idp, "signed-in", tokens=True) as client:
        r = client.get(portal_app.LOGIN_PATH, params={portal_app.NEXT: hostile} if isinstance(hostile, str) else {})
        code = idp.authorize(r.headers["location"], USER)
        r = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": idp.grants[code]["state"]})
        assert r.status_code == 303 and r.headers["location"] == portal_app.HOME_PATH


def _raw_get(client: TestClient, target: str) -> tuple[int, bytes]:
    """A GET with exactly this request target, as uvicorn hands it on: the path percent-decoded, dot segments and
    double slashes left as they are (an HTTP client would clean them up first)."""
    sent: list[dict] = []
    host = urllib.parse.urlsplit(PUBLIC).netloc

    async def call() -> None:
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
                 "scheme": "https", "path": urllib.parse.unquote(target), "raw_path": target.encode(),
                 "root_path": "", "query_string": b"", "headers": [(b"host", host.encode())],
                 "client": ("127.0.0.1", 50000), "server": (host, 443)}

        async def receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict) -> None:
            sent.append(message)

        await client.app(scope, receive, send)

    client.portal.call(call)  # type: ignore[union-attr]  # the running app's event loop, inside "with client"
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"], b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


ODD_PATHS = {  # request target: what it must get without a token
    "/portal/../admin/api/tokens": 404, "/portal/..%2fmcp": 404, "/portal/%2e%2e/mcp": 404, "/portal//faq": 404,
    "/Portal": 401, "/portalx": 401, "//portal": 401,
}


@pytest.mark.parametrize("access", ["signed-in", "network"])
def test_odd_paths_neither_pass_the_token_check_nor_reach_anything(folder, idp, access):
    with _app(folder, idp, access, tokens=True) as client:
        for target, expected in ODD_PATHS.items():
            status, body = _raw_get(client, target)
            assert status == expected, (target, status, body[:200])
            assert body in (b"Not Found", b'{"error":"unauthorized"}'), (target, body[:200])  # no page, no data
        assert _raw_get(client, portal_app.FAQ_PATH)[0] in (200, 303)  # the helper does reach the portal


def test_a_return_target_is_rebuilt_from_its_parts():
    assert portal_app.return_target("/portal/faq?q=a b") == "/portal/faq?q=a+b"
    assert portal_app.return_target("/portal/catalog?q=%0d%0aSet-Cookie:x") == "/portal/catalog?q=%0D%0ASet-Cookie%3Ax"
    assert portal_app.return_target("/portal/item?repo=r&kind=skill&path=p") == "/portal/item?repo=r&kind=skill&path=p"
    assert oidc.back_path("/portal\r\nx") == "" and oidc.back_path("//x") == "" and oidc.back_path("/a b") == ""
    assert oidc.back_path("/" + "a" * oidc.BACK_MAX) == "" and oidc.back_path("/portal?a=1") == "/portal?a=1"
