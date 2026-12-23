# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign in to the admin page with an OpenID Connect provider: a fake provider on 127.0.0.1, never a real one."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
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


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _hmac_token(claims: dict, key: bytes, alg: str = "HS256", headers: dict | None = None) -> str:
    """A JWT with an HMAC signature under any bytes, also the ones PyJWT refuses to use (a public key)."""
    head = _b64url(json.dumps({"alg": alg, "typ": "JWT", **(headers or {})}).encode())
    body = _b64url(json.dumps(claims).encode())
    digest = {"HS256": hashlib.sha256, "HS384": hashlib.sha384, "HS512": hashlib.sha512}[alg]
    return f"{head}.{body}." + _b64url(hmac.new(key, f"{head}.{body}".encode(), digest).digest())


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
        self.token_gate: threading.Event | None = None  # set: the token endpoint waits for it
        self.token_arrivals = threading.Semaphore(0)  # released when a token request starts waiting at the gate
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
                if fake.token_gate is not None:
                    fake.token_arrivals.release()
                    fake.token_gate.wait(10)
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
                alg = grant.get("alg", "RS256")
                if "hmac_key" in grant:  # an HMAC signature under whatever bytes the test names
                    id_token = _hmac_token(claims, grant["hmac_key"], alg, headers)
                elif alg in ("HS256", "HS384", "HS512"):  # by hand: PyJWT warns about a short key for HS512
                    id_token = _hmac_token(claims, SECRET.encode(), alg)
                elif alg == "none":
                    id_token = jwt.encode(claims, None, algorithm="none")
                else:
                    id_token = jwt.encode(claims, grant.get("sign_with", fake.key), algorithm="RS256",
                                          headers=headers)
                access = "at-" + secrets.token_hex(16)
                fake.access[access] = grant["userinfo"]
                return self._answer(200, {"id_token": id_token, "access_token": access, "token_type": "Bearer",
                                          "expires_in": 300})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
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


def test_email_and_email_verified_come_as_a_pair_from_one_source(gitea, idp):
    with _client(gitea, idp) as client:  # user info names an address but does not say it is verified
        r = _sign_in(client, idp, {"sub": "u-8", "email": "other@example.org", "email_verified": True},
                     userinfo={"sub": "u-8", "email": "boss@example.org"})
        assert r.status_code == 403 and client.get(oidc.ME_PATH).status_code == 401
        r = _sign_in(client, idp, {"sub": "u-8", "email": "other@example.org", "email_verified": True},
                     userinfo={"sub": "u-8", "email": "boss@example.org", "email_verified": False})
        assert r.status_code == 403
        r = _sign_in(client, idp, {"sub": "u-8", "email": "boss@example.org", "email_verified": False},
                     userinfo={"sub": "u-8", "email_verified": True})  # no address in user info: the ID token's pair
        assert r.status_code == 403
        r = _sign_in(client, idp, {"sub": "u-8", "email": "boss@example.org", "email_verified": True},
                     userinfo={"sub": "u-8", "email_verified": False})
        assert r.status_code == 303
        r = _sign_in(client, idp, {"sub": "u-8"}, userinfo={"sub": "u-8", "email": "boss@example.org",
                                                             "email_verified": True})
        assert r.status_code == 303


@pytest.mark.parametrize("userinfo", [{"sub": "u-1"}, {"groups": ["cb-admins"]}, {"sub": 1, "groups": ["cb-admins"]},
                                      {"sub": "U-6", "groups": ["cb-admins"]}])
def test_user_info_must_name_the_same_subject(gitea, idp, userinfo):
    with _client(gitea, idp) as client:  # OpenID Connect Core 1.0, section 5.3.2: exactly the ID token's sub
        r = _sign_in(client, idp, {"sub": "u-6"}, userinfo=userinfo)
        assert r.status_code == 400 and "another user" in r.text
        assert client.get(oidc.ME_PATH).status_code == 401


def test_an_address_is_compared_in_ascii_only(gitea, idp):
    kelvin = "K"  # KELVIN SIGN: its Unicode lower case is the ASCII letter k
    assert (kelvin + "ate@example.org").lower() == "kate@example.org"
    with _client(gitea, idp, **{oidc.ADMIN_EMAILS_ENV: "Kate@Example.org"}) as client:
        r = _sign_in(client, idp, {"sub": "u-9", "email": kelvin + "ate@example.org", "email_verified": True})
        assert r.status_code == 403
        r = _sign_in(client, idp, {"sub": "u-9", "email": "KATE@example.ORG", "email_verified": True})
        assert r.status_code == 303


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


def test_the_client_secret_signs_only_for_a_provider_without_asymmetric_algorithms(gitea, idp):
    with _client(gitea, idp) as client:  # the provider lists RS256 and HS256: only RS256 counts
        r = _sign_in(client, idp, ADMIN, alg="HS256")
        assert r.status_code == 400 and "algorithm that is not allowed" in r.text
        assert client.get(oidc.ME_PATH).status_code == 401
    idp.doc_changes = {"id_token_signing_alg_values_supported": ["HS256", "HS384", "HS512"]}
    with _client(gitea, idp) as client:  # a provider without a published key: the client secret is the key
        assert _sign_in(client, idp, ADMIN, alg="HS256").status_code == 303
        assert _sign_in(client, idp, ADMIN, alg="HS384").status_code == 303
        assert len(SECRET.encode()) < 64  # RFC 7518, section 3.2: too short a key for HS512
        r = _sign_in(client, idp, ADMIN, alg="HS512")
        assert r.status_code == 400 and "algorithm that is not allowed" in r.text
        r = _sign_in(client, idp, ADMIN, alg="RS256")  # not listed by this provider
        assert r.status_code == 400 and "algorithm that is not allowed" in r.text


def _public_key_forms(idp: FakeIdP) -> dict[str, bytes]:
    public = idp.key.public_key()
    return {"pem": public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo),
            "jwk": jwt.algorithms.RSAAlgorithm.to_jwk(public).encode()}


@pytest.mark.parametrize("form", ["pem", "jwk"])
def test_an_hs256_token_keyed_with_the_providers_public_key_is_refused(gitea, idp, form):
    key = _public_key_forms(idp)[form]
    with _client(gitea, idp) as client:  # the provider has an asymmetric key: HS256 is not allowed at all
        r = _sign_in(client, idp, ADMIN, alg="HS256", hmac_key=key)
        assert r.status_code == 400 and "algorithm that is not allowed" in r.text
        assert client.get(oidc.ME_PATH).status_code == 401
    idp.doc_changes = {"id_token_signing_alg_values_supported": ["HS256"]}
    with _client(gitea, idp) as client:  # HS256 allowed: the key is the client secret, never a public key
        r = _sign_in(client, idp, ADMIN, alg="HS256", hmac_key=key)
        assert r.status_code == 400 and "not valid" in r.text
        assert client.get(oidc.ME_PATH).status_code == 401


def test_an_unsigned_id_token_is_refused(gitea, idp):
    idp.doc_changes = {"id_token_signing_alg_values_supported": ["RS256", "none"]}
    with _client(gitea, idp) as client:
        r = _sign_in(client, idp, ADMIN, alg="none")
        assert r.status_code == 400 and "algorithm that is not allowed" in r.text
        assert client.get(oidc.ME_PATH).status_code == 401


def test_a_pinned_id_token_algorithm(gitea, idp):
    with _client(gitea, idp, **{oidc.ID_TOKEN_ALG_ENV: "RS256"}) as client:
        assert _sign_in(client, idp, ADMIN).status_code == 303
    with _client(gitea, idp, **{oidc.ID_TOKEN_ALG_ENV: "ES256"}) as client:  # the provider does not offer it
        r = client.get(oidc.LOGIN_PATH, follow_redirects=False)
        assert r.status_code == 503 and "unavailable" in r.text
    idp.doc_changes = {"id_token_signing_alg_values_supported": ["HS256", "HS384"]}
    with _client(gitea, idp, **{oidc.ID_TOKEN_ALG_ENV: "HS384"}) as client:
        r = _sign_in(client, idp, ADMIN, alg="HS256")
        assert r.status_code == 400 and "algorithm that is not allowed" in r.text
        assert _sign_in(client, idp, ADMIN, alg="HS384").status_code == 303
    idp.doc_changes = {}
    with _client(gitea, idp, **{oidc.ID_TOKEN_ALG_ENV: "HS256"}) as client:  # the provider has asymmetric ones
        assert client.get(oidc.LOGIN_PATH, follow_redirects=False).status_code == 503


def test_a_stream_of_unknown_key_ids_fetches_the_keys_at_most_once_a_minute(gitea, idp, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(oidc, "_monotonic", lambda: clock[0])
    with _client(gitea, idp) as client:
        assert _sign_in(client, idp, ADMIN).status_code == 303
        assert idp.jwks_calls == 1
        clock[0] += oidc.KEYS_REFETCH_SECONDS + 1
        for i in range(5):  # the first unknown kid fetches once more, the next ones do not
            assert _sign_in(client, idp, ADMIN, kid=f"bad-{i}").status_code == 400
        assert idp.jwks_calls == 2
        clock[0] += oidc.KEYS_REFETCH_SECONDS + 1
        assert _sign_in(client, idp, ADMIN, kid="bad-again").status_code == 400
        assert idp.jwks_calls == 3
        assert _sign_in(client, idp, ADMIN).status_code == 303  # the known key still works from the cache
        assert idp.jwks_calls == 3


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


def test_a_failed_callback_does_not_sign_an_administrator_out(gitea, idp):
    with _client(gitea, idp) as client:
        assert _sign_in(client, idp, ADMIN).status_code == 303
        for params in ({"code": "made-up", "state": "x" * 43}, {"error": "access_denied", "state": "x" * 43}, {}):
            r = client.get(oidc.CALLBACK_PATH, params=params, follow_redirects=False)  # a link on another site
            assert r.status_code == 400
            assert not any(c.startswith("__Host-commonbook-admin=") for c in r.headers.get_list("set-cookie"))
            assert client.get(oidc.ME_PATH).status_code == 200
        code = idp.authorize(_start(client).headers["location"], ADMIN)  # a real sign-in that fails late
        r = client.get(oidc.CALLBACK_PATH, params={"code": code + "x", "state": idp.grants[code]["state"]},
                       follow_redirects=False)
        assert r.status_code == 502 and client.get(oidc.ME_PATH).status_code == 200
        assert any(c.startswith("__Host-commonbook-login=") and "Max-Age=0" in c
                   for c in r.headers.get_list("set-cookie"))


def _started(client: TestClient, idp: FakeIdP, n: int) -> list[dict]:
    """n sign-ins started in one browser: each one's pre-login cookie, state and code."""
    found = []
    for _ in range(n):
        code = idp.authorize(_start(client).headers["location"], ADMIN)
        found.append({"cookie": client.cookies.get("__Host-commonbook-login"), "code": code,
                      "state": idp.grants[code]["state"]})
    client.cookies.clear()
    return found


def _callback(client: TestClient, started: dict, **params):
    return client.get(oidc.CALLBACK_PATH, params={"code": started["code"], "state": started["state"], **params},
                      headers={"Cookie": f"__Host-commonbook-login={started['cookie']}"}, follow_redirects=False)


def test_only_a_few_sign_ins_are_finished_at_once(gitea, idp, caplog):
    caplog.set_level(logging.INFO)
    idp.token_gate = threading.Event()
    with _client(gitea, idp) as client:
        started = _started(client, idp, oidc.FINISH_MAX + 1)
        results: dict[int, int] = {}

        def finish(i: int) -> None:
            results[i] = _callback(client, started[i]).status_code

        threads = [threading.Thread(target=finish, args=(i,)) for i in range(oidc.FINISH_MAX)]
        for t in threads:
            t.start()
        for _ in range(oidc.FINISH_MAX):  # every one of them is waiting at the provider's token endpoint
            assert idp.token_arrivals.acquire(timeout=10)
        r = _callback(client, started[-1])
        assert r.status_code == 503 and "too many sign-ins" in r.text
        assert len(idp.token_requests) == oidc.FINISH_MAX  # the one turned away did not reach the provider
        idp.token_gate.set()
        for t in threads:
            t.join(10)
        assert results == {i: 303 for i in range(oidc.FINISH_MAX)}
        assert _callback(client, started[-1]).status_code == 303  # not used up: it can be tried again
    assert "sign-ins are being finished already" in _server_log(caplog)


def test_only_a_sign_in_the_provider_accepted_stays_used(gitea, idp):
    with _client(gitea, idp) as client:
        one, two = _started(client, idp, 2)
        r = _callback(client, one, error="access_denied")  # the error path records nothing
        assert r.status_code == 403
        assert _callback(client, {**two, "code": "made-up"}).status_code == 502  # the provider refused this code
        assert _callback(client, one).status_code == 303
        assert _callback(client, two).status_code == 303
        assert "already used" in _callback(client, one).text
        assert "already used" in _callback(client, two).text


def test_a_full_list_of_used_sign_ins_turns_new_ones_away_without_forgetting_any(gitea, idp, monkeypatch):
    monkeypatch.setattr(oidc, "SPENT_MAX", 1)
    with _client(gitea, idp) as client:
        one, two = _started(client, idp, 2)
        assert _callback(client, one).status_code == 303
        r = _callback(client, two)
        assert r.status_code == 503 and "too many sign-ins" in r.text
        assert "already used" in _callback(client, one).text  # still remembered, not pushed out
        monkeypatch.setattr(oidc, "_now", lambda: time.time() + oidc.LOGIN_SECONDS + 5)
        assert "took too long" in _callback(client, one).text  # once expired, the cookie itself is refused


def test_one_account_cannot_fill_the_list_of_used_sign_ins(gitea, idp, monkeypatch):
    monkeypatch.setattr(oidc, "SUBJECT_SIGN_INS_MAX", 2)
    monkeypatch.setattr(oidc, "SPENT_MAX", 4)
    with _client(gitea, idp) as client:
        mine = _started(client, idp, 3)
        assert _callback(client, mine[0]).status_code == 303
        assert _callback(client, mine[1]).status_code == 303
        r = _callback(client, mine[2])  # a code the provider accepted, but this subject has its share already
        assert r.status_code == 429 and "signed in too often" in r.text
        assert "Max-Age=0" in " ".join(r.headers.get_list("set-cookie"))  # pre-login cookie cleared, as on any failure
        # someone else still gets in: this account holds 2 of the 4 places, not 3
        other = []
        for _ in range(2):
            code = idp.authorize(_start(client).headers["location"], {**ADMIN, "sub": "u-other"})
            other.append({"cookie": client.cookies.get("__Host-commonbook-login"), "code": code,
                          "state": idp.grants[code]["state"]})
        client.cookies.clear()
        assert [_callback(client, s).status_code for s in other] == [303, 303]
        assert "already used" in _callback(client, mine[0]).text  # the accepted ones are still remembered
        r = _callback(client, {**_started(client, idp, 1)[0]})  # list full (4): turned away before the provider
        assert r.status_code == 503


def test_the_per_subject_count_forgets_expired_sign_ins(idp, monkeypatch):
    login = srv.load_login(_env(idp))
    clock = [1000.0]
    monkeypatch.setattr(oidc, "_now", lambda: clock[0])
    monkeypatch.setattr(oidc, "SUBJECT_SIGN_INS_MAX", 2)
    for state in ("a", "b"):
        assert login._spend(state, clock[0] + oidc.LOGIN_SECONDS)
        login._count_subject("u-1", state, clock[0] + oidc.LOGIN_SECONDS)
    assert login._spend("c", clock[0] + oidc.LOGIN_SECONDS)
    with pytest.raises(oidc.OidcError) as e:
        login._count_subject("u-1", "c", clock[0] + oidc.LOGIN_SECONDS)
    assert e.value.status == 429 and len(login._spent) == 2  # "c" left the list
    login._count_subject("u-2", "c2", clock[0] + oidc.LOGIN_SECONDS)  # another subject is not affected
    clock[0] += oidc.LOGIN_SECONDS + 1
    assert login._spend("d", clock[0] + oidc.LOGIN_SECONDS)
    login._count_subject("u-1", "d", clock[0] + oidc.LOGIN_SECONDS)  # a and b expired: room again
    assert set(login._by_subject) == {"u-1"}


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
def tampered(mac: str) -> str:
    """The MAC with its last character replaced by another one: always different from the real one."""
    return mac[:-1] + ("B" if mac[-1] != "B" else "C")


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
        for bad in (f"{other}.{mac}", f"{body}.{tampered(mac)}", body, "", "x" * 5000):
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
        member = _set_cookies(r)["__Host-commonbook-member"]  # the portal's session, for whoever has one
        assert "Max-Age=0" in member and "samesite=lax" in member.lower()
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
        for r in (client.get(srv.ADMIN_API, headers=bob), client.get(oidc.ME_PATH, headers=bob)):
            assert r.status_code == 403 and r.json() == {"error": srv.NOT_ADMIN_TOKEN}
        # Other 403s say something else, so the page keeps the session and shows their text.
        r = client.post(f"{srv.ADMIN_API}/7/approve", headers={**PAGE, "Origin": "https://evil.example"}, json={})
        assert r.status_code == 403 and r.json()["error"] != srv.NOT_ADMIN_TOKEN
    finally:
        client.__exit__(None, None, None)


def test_the_page_signs_out_only_on_the_not_an_administrator_answer():
    page = srv.admin_page_html()
    assert f'var NOT_ADMIN = "{srv.NOT_ADMIN_TOKEN}";' in page
    assert "if (status === 403 && body && body.error === NOT_ADMIN) {" in page
    # 7 in admin_page (approve or reject, starting and following an AI review, the preview, the handled list, the review list, the session's end); 6 in accounts_page (every list through
    # fetchInto, revoking and creating a token, a change to a person, the CSV download, the AI review); 3 for what is
    # shared (the list, versions and differences, withdrawing and putting back)
    assert page.count("handleAuth(result.status, result.body)") == 16 and "handleAuth(result.status)" not in page
    assert "This account is not an administrator." not in page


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
        assert client.get(f"{srv.ADMIN_API}/7/preview").status_code == 400  # let in, but it names no commit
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
    ({oidc.ADMIN_EMAILS_ENV: "bøss@example.org"}, oidc.ADMIN_EMAILS_ENV),
    ({oidc.ADMIN_EMAILS_ENV: "Kate@example.org"}, oidc.ADMIN_EMAILS_ENV),
    ({oidc.ID_TOKEN_ALG_ENV: "none"}, oidc.ID_TOKEN_ALG_ENV),
    ({oidc.ID_TOKEN_ALG_ENV: "rs256"}, oidc.ID_TOKEN_ALG_ENV),
    ({oidc.ID_TOKEN_ALG_ENV: "HS512"}, oidc.ID_TOKEN_ALG_ENV),  # SECRET is shorter than 64 bytes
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
    ("/portal/catalog?q=my+private+question", "/portal/catalog?(hidden)"),
    ("/portal/catalog/?q=my+private+question", "/portal/catalog/?(hidden)"),
    ("/%70ortal/faq?q=my+private+question", "/%70ortal/faq?(hidden)"),
    ("/portal/login?next=%2Fportal%2Fcatalog%3Fq%3Dprivate", "/portal/login?(hidden)"),
    ("/portal/no-such-page?q=private", "/portal/no-such-page?(hidden)"),
    ("/portal?q=private", "/portal?(hidden)"),
    ("/portal/faq", "/portal/faq"),
])
def test_the_access_log_hides_the_callback_and_portal_queries(path, shown):
    # The arguments uvicorn's access log passes (uvicorn/protocols/http/h11_impl.py): client, method, path, version,
    # status.
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:5000", "GET", path, "1.1", 303), None)
    assert srv.HideQueries().filter(record) is True
    assert record.getMessage() == f'127.0.0.1:5000 - "GET {shown} HTTP/1.1" 303'


def test_the_access_log_filter_is_there_without_a_sign_in(monkeypatch):
    import uvicorn

    for name in [k for k in os.environ if k.startswith("COMMONBOOK_")]:
        monkeypatch.delenv(name)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: None)
    access = logging.getLogger("uvicorn.access")
    monkeypatch.setattr(access, "filters", [])
    assert srv.main(["--transport", "http"]) == 0
    assert [type(f) for f in access.filters] == [srv.HideQueries]


def test_seal_and_unseal():
    key = b"k" * 32
    value = oidc.seal(key, {"a": 1})
    assert oidc.unseal(key, value) == {"a": 1}
    assert oidc.unseal(b"j" * 32, value) is None
    for bad in (None, "", "a", "a.b.c", value + "x", "é." + value.split(".")[1], value.replace(".", "..")):
        assert oidc.unseal(key, bad) is None
