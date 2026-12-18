# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign in to the admin page with an OpenID Connect provider: a fake provider on 127.0.0.1, never a real one."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient
from test_share import SKILL, FakeGitea, FakeStore

from commonbook.mcp import oidc
from commonbook.mcp import server as srv
from commonbook.sources import share

CLIENT_ID = "commonbook"
SECRET = "client-secret-" + "0123456789abcdef" * 3
PUBLIC = "https://commonbook.example"
ALICE = "alice-token-0123456789abcdef-0123456789"
ADMIN = {"sub": "u-1", "name": "Ada Admin", "groups": ["staff", "cb-admins"]}
USER = {"sub": "u-2", "name": "Uma User", "groups": ["staff"]}


class FakeIdP:
    """An OpenID Connect provider: discovery, keys, token and user info endpoints. `authorize` stands in for the
    browser's visit to the authorization endpoint and returns the code the provider would send back."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "key-1"
        self.grants: dict[str, dict] = {}  # code -> what the authorization request asked for, and the claims
        self.access: dict[str, dict] = {}  # access token -> user info claims
        self.doc_changes: dict = {}
        self.discovery_status = 200
        self.jwks_type = "application/json"
        self.token_requests: list[dict] = []
        self.discovery_calls = 0
        self.jwks_calls = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self, code, body, content_type="application/json"):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    fake.discovery_calls += 1
                    return self._answer(fake.discovery_status, fake.doc())
                if self.path == "/jwks":
                    fake.jwks_calls += 1
                    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(fake.key.public_key()))
                    return self._answer(200, {"keys": [{**public, "kid": fake.kid, "use": "sig", "alg": "RS256"}]},
                                        fake.jwks_type)
                if self.path == "/userinfo":
                    token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                    if token not in fake.access:
                        return self._answer(401, {"error": "invalid_token"})
                    return self._answer(200, fake.access[token])
                return self._answer(404, {})

            def do_POST(self):
                if self.path != "/token":
                    return self._answer(404, {})
                form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
                fake.token_requests.append(form)
                basic = "Basic " + base64.b64encode(f"{CLIENT_ID}:{SECRET}".encode()).decode()
                if self.headers.get("Authorization") != basic:
                    return self._answer(401, {"error": "invalid_client", "error_description": SECRET})
                grant = fake.grants.pop(form.get("code"), None)  # a code is used once
                if grant is None or form.get("redirect_uri") != grant["redirect_uri"]:
                    return self._answer(400, {"error": "invalid_grant"})
                challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest())
                if challenge.rstrip(b"=").decode() != grant["code_challenge"]:
                    return self._answer(400, {"error": "invalid_grant"})
                now = int(time.time())
                claims = {"iss": fake.issuer, "aud": CLIENT_ID, "exp": now + 300, "iat": now,
                          "nonce": grant["nonce"], **grant["claims"]}
                claims = {k: v for k, v in {**claims, **grant["id_token"]}.items() if v is not None}
                headers = {"kid": grant.get("kid", fake.kid)}
                if grant.get("alg", "RS256") == "HS256":
                    id_token = jwt.encode(claims, SECRET, algorithm="HS256")
                else:
                    id_token = jwt.encode(claims, grant.get("sign_with", fake.key), algorithm="RS256",
                                          headers=headers)
                access = "at-" + secrets.token_hex(16)
                fake.access[access] = grant["userinfo"]
                return self._answer(200, {"id_token": id_token, "access_token": access, "token_type": "Bearer",
                                          "expires_in": 300})

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @property
    def issuer(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def doc(self) -> dict:
        base = self.issuer
        return {"issuer": base, "authorization_endpoint": f"{base}/authorize", "token_endpoint": f"{base}/token",
                "jwks_uri": f"{base}/jwks", "userinfo_endpoint": f"{base}/userinfo",
                "response_types_supported": ["code"], "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256", "HS256"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["client_secret_basic"], **self.doc_changes}

    def authorize(self, url: str, claims: dict, id_token: dict | None = None, userinfo: dict | None = None,
                  **extra) -> str:
        """The code for a sign-in request sent to the authorization endpoint at `url`."""
        assert url.startswith(f"{self.issuer}/authorize?")
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        assert params["response_type"] == "code" and params["client_id"] == CLIENT_ID
        assert params["code_challenge_method"] == "S256" and params["scope"].split()[0] == "openid"
        code = "code-" + secrets.token_hex(16)
        self.grants[code] = {**params, "claims": claims, "id_token": id_token or {},
                             "userinfo": {"sub": claims["sub"]} if userinfo is None else userinfo, **extra}
        return code

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def idp():
    fake = FakeIdP()
    yield fake
    fake.close()


@pytest.fixture
def gitea():
    fake = FakeGitea()
    yield fake
    fake.close()


def _env(idp: FakeIdP, **changes) -> dict[str, str]:
    env = {oidc.ISSUER_ENV: idp.issuer, oidc.CLIENT_ID_ENV: CLIENT_ID, oidc.CLIENT_SECRET_ENV: SECRET,
           oidc.PUBLIC_URL_ENV: PUBLIC, oidc.ADMIN_GROUPS_ENV: "cb-admins", oidc.ADMIN_EMAILS_ENV: "Boss@Example.org",
           oidc.ALLOW_HTTP_ENV: "true"}
    return {k: v for k, v in {**env, **changes}.items() if v is not None}


def _client(gitea, idp, admins=frozenset(), **env) -> TestClient:
    login = srv.load_login(_env(idp, **env))
    tokens = srv.load_tokens(None, f"alice:{srv.hash_token(ALICE)}")
    server = srv.build_server(lambda: FakeStore(), share_target=gitea.target, admins=admins, reviewer=None,
                              oidc=login)
    return TestClient(srv.http_app(server, "0.0.0.0", tokens, oidc=login), base_url=PUBLIC)


def _start(client: TestClient):
    r = client.get(oidc.LOGIN_PATH, follow_redirects=False)
    assert r.status_code == 302, r.text
    return r


def _sign_in(client: TestClient, idp: FakeIdP, claims: dict, **grant):
    """The whole browser round trip; the callback's response."""
    code = idp.authorize(_start(client).headers["location"], claims, **grant)
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(idp.grants[code]["redirect_uri"]).query))
    assert state == {}  # the redirect URI is fixed, nothing added to it
    return client.get(oidc.CALLBACK_PATH, params={"code": code, "state": idp.grants[code]["state"]},
                      follow_redirects=False)


PAGE = {"Origin": PUBLIC, "Content-Type": "application/json"}


def _server_log(caplog) -> str:
    """What the server logged; the test client logs the URLs it requests itself, a browser does not."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith(("commonbook", "uvicorn")))


def _set_cookies(response) -> dict[str, str]:
    return {h.split("=", 1)[0]: h for h in response.headers.get_list("set-cookie")}


# ---------- the whole way ----------
def test_an_administrator_signs_in_lists_and_approves(gitea, idp, caplog):
    caplog.set_level(logging.DEBUG)
    share.propose(gitea.target, SKILL)
    with _client(gitea, idp) as client:
        start = _start(client)
        login_cookie = _set_cookies(start)["__Host-commonbook-login"]
        for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=600"):
            assert part in login_cookie
        url = start.headers["location"]
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        assert params["redirect_uri"] == f"{PUBLIC}/admin/callback" and params["scope"] == "openid profile email"
        assert len(params["state"]) >= 43 and len(params["nonce"]) >= 43 and len(params["code_challenge"]) == 43
        code = idp.authorize(url, ADMIN)
        done = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": params["state"]}, follow_redirects=False)
        assert done.status_code == 303 and done.headers["location"] == "/admin"
        cookies = _set_cookies(done)
        session = cookies["__Host-commonbook-admin"]
        for part in ("HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=28800"):
            assert part in session
        assert "Domain" not in session and "Max-Age=0" in cookies["__Host-commonbook-login"]
        assert done.headers["referrer-policy"] == "no-referrer" and done.headers["cache-control"] == "no-store"
        assert idp.token_requests[0]["redirect_uri"] == f"{PUBLIC}/admin/callback"

        me = client.get(oidc.ME_PATH)
        assert me.status_code == 200 and me.json()["via"] == "oidc" and me.json()["name"] == "Ada Admin"
        listed = client.get(srv.ADMIN_API)
        assert listed.status_code == 200 and [p["id"] for p in listed.json()["proposals"]] == [7]
        approved = client.post(f"{srv.ADMIN_API}/7/approve", headers=PAGE, json={"sha": f"{7:040x}"})
        assert approved.status_code == 200 and approved.json() == {"ok": True}
    assert gitea.pulls[7]["merged"] is True
    assert "admin=u-1 via=oidc approve proposal=7 name=water-garden" in _server_log(caplog)
    for secret in (SECRET, code, *idp.access):
        assert secret not in _server_log(caplog)


def test_the_page_learns_what_is_configured_and_nothing_more(gitea, idp):
    with _client(gitea, idp) as client:
        assert client.get(srv.ADMIN_CONFIG).json() == {"oidc": True, "tokens": False}
    with _client(gitea, idp, admins=frozenset({"alice"})) as client:
        assert client.get(srv.ADMIN_CONFIG).json() == {"oidc": True, "tokens": True}
        assert client.get(srv.ADMIN_PATH).status_code == 200


def test_groups_as_one_string_and_from_user_info_only(gitea, idp):
    with _client(gitea, idp) as client:
        assert _sign_in(client, idp, {"sub": "u-3", "groups": "cb-admins"}).status_code == 303
    with _client(gitea, idp) as client:  # a provider that puts groups only in the user info answer
        r = _sign_in(client, idp, {"sub": "u-4"}, userinfo={"sub": "u-4", "groups": ["cb-admins"], "name": "Ida"})
        assert r.status_code == 303 and client.get(oidc.ME_PATH).json()["name"] == "Ida"


def test_a_custom_groups_claim(gitea, idp):
    with _client(gitea, idp, **{oidc.GROUPS_CLAIM_ENV: "roles"}) as client:
        assert _sign_in(client, idp, {"sub": "u-5", "groups": ["cb-admins"]}).status_code == 403
        assert _sign_in(client, idp, {"sub": "u-5", "roles": ["cb-admins"]}).status_code == 303


def test_user_info_about_someone_else_is_refused(gitea, idp):
    with _client(gitea, idp) as client:
        r = _sign_in(client, idp, {"sub": "u-6"}, userinfo={"sub": "u-1", "groups": ["cb-admins"]})
        assert r.status_code == 400 and "another user" in r.text
        assert client.get(oidc.ME_PATH).status_code == 401


def test_a_verified_email_counts_an_unverified_one_does_not(gitea, idp):
    with _client(gitea, idp) as client:
        r = _sign_in(client, idp, {"sub": "u-7", "email": "boss@example.org", "email_verified": False})
        assert r.status_code == 403 and client.get(oidc.ME_PATH).status_code == 401
        r = _sign_in(client, idp, {"sub": "u-7", "email": "boss@example.org", "email_verified": "true"})
        assert r.status_code == 403  # only the JSON value true counts
        r = _sign_in(client, idp, {"sub": "u-7", "email": "BOSS@example.org", "email_verified": True})
        assert r.status_code == 303 and client.get(oidc.ME_PATH).status_code == 200


def test_someone_who_is_not_an_administrator_gets_403_and_no_session(gitea, idp, caplog):
    caplog.set_level(logging.INFO)
    share.propose(gitea.target, SKILL)
    with _client(gitea, idp) as client:
        r = _sign_in(client, idp, USER)
        assert r.status_code == 403 and "not a Commonbook administrator" in r.text
        assert r.headers["content-type"].startswith("text/plain")
        assert all("Max-Age=0" in c for c in r.headers.get_list("set-cookie"))
        assert client.get(oidc.ME_PATH).status_code == 401
        assert client.get(srv.ADMIN_API).status_code == 401
        assert client.post(f"{srv.ADMIN_API}/7/reject", headers=PAGE).status_code == 401
    assert gitea.pulls[7]["state"] == "open"
    assert "sub=u-2 is not an administrator" in _server_log(caplog)


def test_a_key_set_served_as_jwk_set_json(gitea, idp):
    idp.jwks_type = "application/jwk-set+json"
    with _client(gitea, idp) as client:
        assert _sign_in(client, idp, ADMIN).status_code == 303


def test_an_hs256_id_token_signed_with_the_client_secret(gitea, idp):
    with _client(gitea, idp) as client:
        assert _sign_in(client, idp, ADMIN, alg="HS256").status_code == 303


def test_a_rotated_key_is_fetched_again(gitea, idp, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(oidc, "_monotonic", lambda: clock[0])
    with _client(gitea, idp) as client:
        assert _sign_in(client, idp, ADMIN).status_code == 303
        idp.key, idp.kid = rsa.generate_private_key(public_exponent=65537, key_size=2048), "key-2"
        clock[0] += oidc.KEYS_REFETCH_SECONDS + 1
        assert _sign_in(client, idp, ADMIN).status_code == 303
    assert idp.jwks_calls == 2


# ---------- what must fail ----------
def test_wrong_state_and_a_missing_or_replayed_pre_login_cookie(gitea, idp):
    with _client(gitea, idp) as client:
        code = idp.authorize(_start(client).headers["location"], ADMIN)
        wrong = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": "x" * 43}, follow_redirects=False)
        assert wrong.status_code == 400 and "does not belong" in wrong.text

    with _client(gitea, idp) as client:  # a callback in a browser that never started the sign-in
        url = _start(client).headers["location"]
        code = idp.authorize(url, ADMIN)
        client.cookies.clear()
        r = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": idp.grants[code]["state"]},
                       follow_redirects=False)
        assert r.status_code == 400 and "not started in this browser" in r.text

    with _client(gitea, idp) as client:  # the same answer and pre-login cookie twice
        start = _start(client)
        cookie = client.cookies.get("__Host-commonbook-login")
        code = idp.authorize(start.headers["location"], ADMIN)
        params = {"code": code, "state": idp.grants[code]["state"]}
        assert client.get(oidc.CALLBACK_PATH, params=params, follow_redirects=False).status_code == 303
        client.cookies.set("__Host-commonbook-login", cookie, domain="commonbook.example")
        again = client.get(oidc.CALLBACK_PATH, params=params, follow_redirects=False)
        assert again.status_code == 400 and "already used" in again.text


def test_an_expired_or_forged_pre_login_cookie(gitea, idp, monkeypatch):
    with _client(gitea, idp) as client:
        code = idp.authorize(_start(client).headers["location"], ADMIN)
        state = idp.grants[code]["state"]
        cookie = client.cookies.get("__Host-commonbook-login")
        body, mac = cookie.split(".")
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        forged = base64.urlsafe_b64encode(json.dumps({**payload, "exp": payload["exp"] + 9999}).encode())
        client.cookies.set("__Host-commonbook-login", forged.decode().rstrip("=") + "." + mac, domain="commonbook.example")
        r = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": state}, follow_redirects=False)
        assert r.status_code == 400 and "not started in this browser" in r.text
        client.cookies.set("__Host-commonbook-login", cookie, domain="commonbook.example")
        monkeypatch.setattr(oidc, "_now", lambda: time.time() + oidc.LOGIN_SECONDS + 5)
        r = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": state}, follow_redirects=False)
        assert r.status_code == 400 and "took too long" in r.text


@pytest.mark.parametrize("change,message", [
    ({"nonce": "not-the-nonce"}, "does not belong to this sign-in"),
    ({"nonce": None}, "does not belong to this sign-in"),
    ({"iss": "https://other.example"}, "another issuer"),
    ({"aud": "someone-else"}, "not meant for this client"),
    ({"aud": [CLIENT_ID, "someone-else"]}, "also meant for other clients"),
    ({"azp": "someone-else"}, "issued to another client"),
    ({"exp": int(time.time()) - 3600, "iat": int(time.time()) - 3900}, "expired"),
    ({"iat": int(time.time()) - 3600}, "too long ago"),
    ({"sub": None}, "not valid"),
])
def test_a_wrong_id_token_is_refused(gitea, idp, change, message):
    with _client(gitea, idp) as client:
        r = _sign_in(client, idp, ADMIN, id_token=change)
        assert r.status_code == 400 and message in r.text, r.text
        assert client.get(oidc.ME_PATH).status_code == 401


def test_a_subject_that_could_forge_a_log_line_is_refused(gitea, idp):
    with _client(gitea, idp) as client:
        r = _sign_in(client, idp, {**ADMIN, "sub": "u-1\nINFO forged"})
        assert r.status_code == 400 and "no usable subject" in r.text


def test_an_unexpected_error_in_the_callback_is_a_plain_502(gitea, idp, monkeypatch, caplog):
    caplog.set_level(logging.INFO)

    def broken(*args):
        raise KeyError(SECRET)

    with _client(gitea, idp) as client:
        start = _start(client)
        code = idp.authorize(start.headers["location"], ADMIN)
        monkeypatch.setattr(oidc.Provider, "exchange", broken)
        r = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": idp.grants[code]["state"]},
                       follow_redirects=False)
    assert r.status_code == 502 and SECRET not in r.text and SECRET not in _server_log(caplog)
    assert "unexpected KeyError" in _server_log(caplog)
    assert any("commonbook-login=" in c and "Max-Age=0" in c for c in r.headers.get_list("set-cookie"))


def test_an_id_token_signed_with_another_key_or_no_key(gitea, idp):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with _client(gitea, idp) as client:  # the right key id, the wrong key
        r = _sign_in(client, idp, ADMIN, sign_with=other)
        assert r.status_code == 400 and "not valid" in r.text
        assert client.get(oidc.ME_PATH).status_code == 401
    with _client(gitea, idp) as client:
        r = _sign_in(client, idp, ADMIN, kid="unknown")
        assert r.status_code == 400 and "does not publish" in r.text
    unsigned = jwt.encode({"iss": idp.issuer, "aud": CLIENT_ID, "sub": "u-1"}, None, algorithm="none")
    login = srv.load_login(_env(idp))
    with pytest.raises(oidc.OidcError) as e:
        login.validate_id_token(login.provider.metadata(), unsigned, "n")
    assert "algorithm that is not allowed" in str(e.value)


def test_the_answer_of_another_issuer_and_a_provider_error(gitea, idp):
    with _client(gitea, idp) as client:
        code = idp.authorize(_start(client).headers["location"], ADMIN)
        r = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": idp.grants[code]["state"],
                                                   "iss": "https://other.example"}, follow_redirects=False)
        assert r.status_code == 400 and "another identity provider" in r.text
    with _client(gitea, idp) as client:
        code = idp.authorize(_start(client).headers["location"], ADMIN)
        r = client.get(oidc.CALLBACK_PATH, params={"error": "access_denied", "error_description": "<b>no</b>",
                                                   "state": idp.grants[code]["state"]}, follow_redirects=False)
        assert r.status_code == 403 and "<b>" not in r.text and "access_denied" not in r.text
    with _client(gitea, idp) as client:
        code = idp.authorize(_start(client).headers["location"], ADMIN)
        state = idp.grants[code]["state"]
        r = client.get(f"{oidc.CALLBACK_PATH}?code={code}&state={state}&state={state}", follow_redirects=False)
        assert r.status_code == 400 and "repeats a parameter" in r.text
    idp.doc_changes = {"authorization_response_iss_parameter_supported": True}
    with _client(gitea, idp) as client:  # a provider that says it sends iss must send it
        r = _sign_in(client, idp, ADMIN)
        assert r.status_code == 400 and "another identity provider" in r.text


def test_discovery_with_another_issuer_or_down_makes_sign_in_unavailable(gitea, idp, monkeypatch):
    idp.doc_changes = {"issuer": idp.issuer + "/"}
    with _client(gitea, idp) as client:
        r = client.get(oidc.LOGIN_PATH, follow_redirects=False)
        assert r.status_code == 503 and "unavailable" in r.text
        assert client.get(srv.ADMIN_PATH).status_code == 200  # the server and the page stay up
        assert client.get(srv.ADMIN_CONFIG).json()["oidc"] is True
    idp.doc_changes = {}
    idp.discovery_status = 500
    clock = [5000.0]
    monkeypatch.setattr(oidc, "_monotonic", lambda: clock[0])
    with _client(gitea, idp) as client:
        assert client.get(oidc.LOGIN_PATH, follow_redirects=False).status_code == 503
        calls = idp.discovery_calls
        assert client.get(oidc.LOGIN_PATH, follow_redirects=False).status_code == 503
        assert idp.discovery_calls == calls  # not asked again within RETRY_SECONDS
        idp.discovery_status = 200
        clock[0] += oidc.RETRY_SECONDS + 1
        assert client.get(oidc.LOGIN_PATH, follow_redirects=False).status_code == 302
        clock[0] += 60
        assert client.get(oidc.LOGIN_PATH, follow_redirects=False).status_code == 302
        assert idp.discovery_calls == calls + 1  # cached


@pytest.mark.parametrize("changes,message", [
    ({"authorization_endpoint": "ftp://idp.example/authorize"}, "unavailable"),
    ({"code_challenge_methods_supported": ["plain"]}, "unavailable"),
    ({"id_token_signing_alg_values_supported": ["none"]}, "unavailable"),
    ({"response_types_supported": ["id_token"]}, "unavailable"),
])
def test_discovery_that_cannot_be_used(gitea, idp, changes, message):
    idp.doc_changes = changes
    with _client(gitea, idp) as client:
        r = client.get(oidc.LOGIN_PATH, follow_redirects=False)
        assert r.status_code == 503 and message in r.text


def test_https_endpoints_are_required_without_the_escape(idp):
    login = srv.load_login({**_env(idp, **{oidc.ALLOW_HTTP_ENV: None}), oidc.ISSUER_ENV: "https://idp.example"})
    assert login.config.allow_http is False
    provider = login.provider
    with pytest.raises(oidc.OidcError):
        provider._endpoint({"token_endpoint": "http://idp.example/token"}, "token_endpoint")
    assert provider._endpoint({"token_endpoint": "https://idp.example/token"}, "token_endpoint")


def test_the_redirect_uri_never_comes_from_the_host_header(gitea, idp):
    with _client(gitea, idp) as client:
        r = client.get(oidc.LOGIN_PATH, headers={"Host": "evil.example", "X-Forwarded-Host": "evil.example"},
                       follow_redirects=False)
        params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(r.headers["location"]).query))
        assert params["redirect_uri"] == f"{PUBLIC}/admin/callback"


# ---------- the session ----------
def _signed_in(gitea, idp, **env) -> TestClient:
    client = _client(gitea, idp, **env)
    client.__enter__()
    assert _sign_in(client, idp, ADMIN).status_code == 303
    return client


def test_a_tampered_or_expired_session_cookie(gitea, idp, monkeypatch):
    client = _signed_in(gitea, idp)
    try:
        cookie = client.cookies.get("__Host-commonbook-admin")
        body, mac = cookie.split(".")
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        other = base64.urlsafe_b64encode(json.dumps({**payload, "sub": "u-9"}).encode()).decode().rstrip("=")
        for bad in (f"{other}.{mac}", f"{body}.{mac[:-2]}AA", body, "", "x" * 5000):
            client.cookies.set("__Host-commonbook-admin", bad, domain="commonbook.example")
            assert client.get(oidc.ME_PATH).status_code == 401
            assert client.get(srv.ADMIN_API).status_code == 401
        client.cookies.set("__Host-commonbook-admin", cookie, domain="commonbook.example")
        assert client.get(oidc.ME_PATH).status_code == 200
        monkeypatch.setattr(oidc, "_now", lambda: time.time() + 8 * 3600 + 1)
        assert client.get(oidc.ME_PATH).status_code == 401
    finally:
        client.__exit__(None, None, None)


def test_a_session_of_another_client_secret_is_not_valid(gitea, idp):
    client = _signed_in(gitea, idp)
    cookie = client.cookies.get("__Host-commonbook-admin")
    client.__exit__(None, None, None)
    with _client(gitea, idp, **{oidc.CLIENT_SECRET_ENV: SECRET + "-new"}) as other:
        other.cookies.set("__Host-commonbook-admin", cookie, domain="commonbook.example")
        assert other.get(oidc.ME_PATH).status_code == 401


def test_a_shorter_session_lifetime(gitea, idp, monkeypatch):
    client = _signed_in(gitea, idp, **{oidc.SESSION_SECONDS_ENV: "600"})
    try:
        assert client.get(oidc.ME_PATH).status_code == 200
        monkeypatch.setattr(oidc, "_now", lambda: time.time() + 601)
        assert client.get(oidc.ME_PATH).status_code == 401
    finally:
        client.__exit__(None, None, None)


def test_cookie_posts_need_the_page_origin_and_json(gitea, idp):
    share.propose(gitea.target, SKILL)
    client = _signed_in(gitea, idp)
    try:
        url = f"{srv.ADMIN_API}/7/reject"
        assert client.post(url).status_code == 403
        assert client.post(url, headers={"Content-Type": "application/json"}).status_code == 403
        for origin in ("https://evil.example", "null", "http://commonbook.example", "https://commonbook.example:8443",
                       "https://commonbook.example.evil.example"):
            r = client.post(url, headers={"Origin": origin, "Content-Type": "application/json"})
            assert r.status_code == 403 and r.json() == {"error": "this request must come from the admin page"}
        form = client.post(url, headers={"Origin": PUBLIC}, data={"a": "b"})
        assert form.status_code == 415
        approve = f"{srv.ADMIN_API}/7/approve"
        assert client.post(approve, headers={"Origin": "https://evil.example"}, json={"sha": f"{7:040x}"}).status_code == 403
        assert gitea.pulls[7]["state"] == "open"
        assert client.post(url, headers=PAGE).json() == {"ok": True}
        assert client.get(srv.ADMIN_API).json() == {"proposals": []}  # a GET needs no Origin
    finally:
        client.__exit__(None, None, None)


def test_sign_out_clears_the_cookie(gitea, idp, caplog):
    caplog.set_level(logging.INFO)
    client = _signed_in(gitea, idp)
    try:
        assert client.post(oidc.LOGOUT_PATH, headers={"Origin": "https://evil.example",
                                                      "Content-Type": "application/json"}).status_code == 403
        assert client.get(oidc.ME_PATH).status_code == 200
        r = client.post(oidc.LOGOUT_PATH, headers=PAGE, json={})
        assert r.status_code == 204
        cleared = _set_cookies(r)["__Host-commonbook-admin"]
        assert "Max-Age=0" in cleared and "Secure" in cleared and "Path=/" in cleared
        assert client.get(oidc.ME_PATH).status_code == 401
        assert client.get(srv.ADMIN_API).status_code == 401
    finally:
        client.__exit__(None, None, None)
    assert "signed out: admin=u-1 via=oidc" in _server_log(caplog)


def test_plain_http_for_a_local_test_drops_secure_and_the_prefix(gitea, idp):
    login = srv.load_login(_env(idp, **{oidc.PUBLIC_URL_ENV: "http://localhost:8080/"}))
    assert login.config.public_url == "http://localhost:8080" and login.config.secure is False
    assert (login.session_cookie, login.login_cookie) == ("commonbook-admin", "commonbook-login")
    server = srv.build_server(lambda: FakeStore(), share_target=gitea.target, admins=frozenset(), reviewer=None,
                              oidc=login)
    with TestClient(srv.http_app(server, "127.0.0.1", [], oidc=login), base_url="http://localhost:8080") as client:
        start = client.get(oidc.LOGIN_PATH, follow_redirects=False)
        assert "Secure" not in _set_cookies(start)["commonbook-login"]
        code = idp.authorize(start.headers["location"], ADMIN)
        done = client.get(oidc.CALLBACK_PATH, params={"code": code, "state": idp.grants[code]["state"]},
                          follow_redirects=False)
        assert done.status_code == 303 and "Secure" not in _set_cookies(done)["commonbook-admin"]
        assert client.get(oidc.ME_PATH).status_code == 200
        assert client.post(oidc.LOGOUT_PATH, headers={"Origin": "http://localhost:8080",
                                                      "Content-Type": "application/json"}).status_code == 204


# ---------- tokens, routes and paths ----------
def test_token_administrators_still_work_next_to_sign_in(gitea, idp, caplog):
    caplog.set_level(logging.INFO)
    share.propose(gitea.target, SKILL)
    with _client(gitea, idp, admins=frozenset({"alice"})) as client:
        bearer = {"Authorization": f"Bearer {ALICE}"}
        assert client.get(oidc.ME_PATH, headers=bearer).json() == {"via": "token", "name": "alice"}
        assert client.get(srv.ADMIN_API, headers=bearer).status_code == 200
        # A bearer request needs no Origin: no browser sends one on its own.
        assert client.post(f"{srv.ADMIN_API}/7/reject", headers=bearer).json() == {"ok": True}
    assert "admin=alice via=token reject proposal=7" in _server_log(caplog)


def test_a_token_that_is_not_an_administrator_is_refused_even_with_a_session(gitea, idp):
    client = _signed_in(gitea, idp)
    try:
        bob = {"Authorization": f"Bearer {ALICE}"}  # alice is a token here, but not an administrator
        assert client.get(srv.ADMIN_API, headers=bob).status_code == 403
        assert client.get(oidc.ME_PATH, headers=bob).status_code == 403
    finally:
        client.__exit__(None, None, None)


def test_sign_in_routes_exist_only_when_configured(gitea):
    tokens = srv.load_tokens(None, f"alice:{srv.hash_token(ALICE)}")
    server = srv.build_server(lambda: FakeStore(), share_target=gitea.target, admins=frozenset({"alice"}),
                              reviewer=None, oidc=None)
    bearer = {"Authorization": f"Bearer {ALICE}"}
    with TestClient(srv.http_app(server, "0.0.0.0", tokens), base_url=PUBLIC) as client:
        for path in (oidc.LOGIN_PATH, oidc.CALLBACK_PATH, oidc.ME_PATH):
            assert client.get(path).status_code == 401  # not an open path
            assert client.get(path, headers=bearer).status_code == 404
        assert client.post(oidc.LOGOUT_PATH, headers=bearer).status_code == 404
        assert client.get(srv.ADMIN_CONFIG).json() == {"oidc": False, "tokens": True}


@pytest.mark.parametrize("path", ["/admin/login/", "/Admin/login", "/ADMIN/LOGIN", "/admin/login/x", "/admin/loginx",
                                  "/admin/callback/../api/proposals", "/admin/api/me/", "/admin/api/mex",
                                  "/admin/api/proposals/", "/admin/api/proposals/7/approve/",
                                  "/admin/api/proposals/7/merge", "/admin/api/proposalsx", "/admin/api", "/mcp",
                                  "/admin/api/config/x", "/hint"])
def test_open_paths_are_exact(gitea, idp, path):
    with _client(gitea, idp) as client:
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 401, (path, r.status_code)


def test_encoded_slashes_reach_the_same_route_as_the_plain_path(gitea, idp):
    # The ASGI path is percent-decoded once, and BearerAuth and the router both read that one value: an encoded
    # path is the plain path to both, so it cannot slip past the one into another route of the other.
    with _client(gitea, idp) as client:
        assert client.get("/admin%2Flogin", follow_redirects=False).status_code == 302
        assert client.get("/admin%2Fapi%2Fproposals").status_code == 401
        assert client.get("/admin/api/proposals%2F7%2Fapprove").status_code == 401
        assert client.get("/admin/login%2F", follow_redirects=False).status_code == 401


def test_a_session_reaches_only_the_admin_api(gitea, idp):
    client = _signed_in(gitea, idp)
    try:
        for path in ("/mcp", "/hint", "/skills/compare", "/signal", "/metrics/x"):
            assert client.post(path, json={}).status_code == 401, path  # no Origin: RouteGuard refuses one here
        assert client.get(srv.ADMIN_API).status_code == 200
    finally:
        client.__exit__(None, None, None)


# ---------- configuration ----------
def test_no_variables_means_no_sign_in():
    assert oidc.load_config({}) is None and srv.load_login({}) is None
    assert oidc.load_config({oidc.PUBLIC_URL_ENV: PUBLIC}) is None


@pytest.mark.parametrize("changes,named", [
    ({oidc.ISSUER_ENV: None}, oidc.ISSUER_ENV),
    ({oidc.CLIENT_ID_ENV: None}, oidc.CLIENT_ID_ENV),
    ({oidc.CLIENT_SECRET_ENV: None}, oidc.CLIENT_SECRET_ENV),
    ({oidc.PUBLIC_URL_ENV: None}, oidc.PUBLIC_URL_ENV),
    ({oidc.ADMIN_GROUPS_ENV: None, oidc.ADMIN_EMAILS_ENV: None}, oidc.ADMIN_GROUPS_ENV),
    ({oidc.ALLOW_HTTP_ENV: None}, oidc.ISSUER_ENV),
    ({oidc.ISSUER_ENV: "https://idp.example?x=1"}, oidc.ISSUER_ENV),
    ({oidc.ISSUER_ENV: "https://user:pw@idp.example"}, oidc.ISSUER_ENV),
    ({oidc.PUBLIC_URL_ENV: "https://commonbook.example/sub"}, oidc.PUBLIC_URL_ENV),
    ({oidc.PUBLIC_URL_ENV: "commonbook.example"}, oidc.PUBLIC_URL_ENV),
    ({oidc.CLIENT_SECRET_ENV: "short"}, oidc.CLIENT_SECRET_ENV),
    ({oidc.CLIENT_SECRET_ENV: SECRET + " x"}, oidc.CLIENT_SECRET_ENV),
    ({oidc.ADMIN_EMAILS_ENV: "not-an-address"}, oidc.ADMIN_EMAILS_ENV),
    ({oidc.SCOPES_ENV: "profile email"}, oidc.SCOPES_ENV),
    ({oidc.SESSION_SECONDS_ENV: "10"}, oidc.SESSION_SECONDS_ENV),
    ({oidc.SESSION_SECONDS_ENV: "8h"}, oidc.SESSION_SECONDS_ENV),
    ({oidc.SESSION_SECONDS_ENV: "999999"}, oidc.SESSION_SECONDS_ENV),
])
def test_a_partial_or_invalid_setup_is_an_error(idp, changes, named):
    with pytest.raises(ValueError) as e:
        oidc.load_config(_env(idp, **changes))
    assert named in str(e.value) and SECRET not in str(e.value)


def test_only_one_optional_variable_is_also_a_partial_setup():
    with pytest.raises(ValueError):
        oidc.load_config({oidc.GROUPS_CLAIM_ENV: "roles"})


def test_the_setup_and_the_secret_stays_out_of_repr(idp):
    config = oidc.load_config(_env(idp, **{oidc.PUBLIC_URL_ENV: "HTTPS://Commonbook.Example:443/",
                                           oidc.SCOPES_ENV: " openid  profile email groups ",
                                           oidc.ADMIN_GROUPS_ENV: " cb-admins, ,ops "}))
    assert config.public_url == "https://commonbook.example" and config.scopes == "openid profile email groups"
    assert config.admin_groups == {"cb-admins", "ops"} and config.admin_emails == {"boss@example.org"}
    assert config.redirect_uri == "https://commonbook.example/admin/callback"
    assert config.session_seconds == 8 * 3600 and config.groups_claim == "groups"
    assert SECRET not in repr(config) and SECRET not in repr(oidc.OidcLogin(config))
    assert oidc.public_origin("https://[::1]:8443") == "https://[::1]:8443"


def test_main_refuses_sign_in_without_sharing_and_a_partial_setup(monkeypatch, capsys, idp):
    for name, value in _env(idp).items():
        monkeypatch.setenv(name, value)
    assert srv.main(["--transport", "http"]) == 2
    err = capsys.readouterr().err
    assert "needs sharing" in err and SECRET not in err
    monkeypatch.delenv(oidc.CLIENT_SECRET_ENV)
    assert srv.main(["--transport", "http"]) == 2
    err = capsys.readouterr().err
    assert oidc.CLIENT_SECRET_ENV in err and "missing" in err


def test_no_secret_in_logs_or_error_texts(gitea, idp, caplog):
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []
    with _client(gitea, idp) as client:
        for change in ({"nonce": "x"}, {"aud": "x"}, {}):
            r = _sign_in(client, idp, USER if not change else ADMIN, id_token=change)
            seen.append(r.text)
        # A token endpoint that refuses the client: its answer (which here even holds the secret) is not shown.
        login = srv.load_login(_env(idp, **{oidc.CLIENT_SECRET_ENV: SECRET + "-wrong"}))
        meta = login.provider.metadata()
        with pytest.raises(oidc.OidcError) as e:
            login.provider.exchange(meta, "code-1", "v" * 43)
        seen.append(str(e.value))
    assert "HTTP 401" in seen[-1]
    secrets_ = [SECRET, SECRET + "-wrong", *idp.access, *(f["code"] for f in idp.token_requests)]
    for text in [*seen, _server_log(caplog)]:
        for secret in secrets_:
            assert secret not in text


@pytest.mark.parametrize("path,shown", [
    ("/admin/callback?code=c-1&state=s-1", "/admin/callback?(hidden)"),
    ("/admin/%63allback?code=c-1&state=s-1", "/admin/%63allback?(hidden)"),
    ("/admin/callback", "/admin/callback"),
    ("/admin/api/proposals?x=1", "/admin/api/proposals?x=1"),
])
def test_the_access_log_hides_the_callback_query(path, shown):
    # The arguments uvicorn's access log passes (uvicorn/protocols/http/h11_impl.py): client, method, path, version,
    # status.
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:5000", "GET", path, "1.1", 303), None)
    assert srv.HideCallbackQuery().filter(record) is True
    assert record.getMessage() == f'127.0.0.1:5000 - "GET {shown} HTTP/1.1" 303'


def test_seal_and_unseal():
    key = b"k" * 32
    value = oidc.seal(key, {"a": 1})
    assert oidc.unseal(key, value) == {"a": 1}
    assert oidc.unseal(b"j" * 32, value) is None
    for bad in (None, "", "a", "a.b.c", value + "x", "é." + value.split(".")[1], value.replace(".", "..")):
        assert oidc.unseal(key, bad) is None
