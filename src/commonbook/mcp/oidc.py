# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign in to the admin page with the organisation's OpenID Connect provider.

Optional: off unless a COMMONBOOK_OIDC_* variable is set. Any provider that follows OpenID Connect Core 1.0 and
Discovery 1.0 works; nothing here is specific to one product.

The flow is the authorization code flow with PKCE (S256), state and nonce. The endpoints come from
<issuer>/.well-known/openid-configuration, whose `issuer` must equal the configured issuer exactly. state, nonce and the
PKCE verifier travel in a short-lived signed HttpOnly cookie, so a callback only counts in the browser that started
the sign-in, and only once. The ID token's signature is checked with the provider's published keys (PyJWT, which the
MCP SDK already brings); only a provider whose discovery document lists no asymmetric algorithm may sign with the
client secret (HS256/384/512), and COMMONBOOK_OIDC_ID_TOKEN_ALG can pin one algorithm. iss, aud, azp, exp, iat and
nonce are checked too. Claims the ID token does not carry (some providers send groups or email_verified only there) are
read from the UserInfo endpoint, whose `sub` must equal the ID token's; email and email_verified come as a pair from
one source. At most FINISH_MAX sign-ins are finished at once, since each may wait for the provider.

An administrator is a member of one of COMMONBOOK_OIDC_ADMIN_GROUPS (read from the claim COMMONBOOK_OIDC_GROUPS_CLAIM),
or the owner of one of COMMONBOOK_OIDC_ADMIN_EMAILS when the provider says `email_verified` is true, or a person given
the administrator role in Commonbook (accounts.py; the server then calls issue()). Only an administrator gets a
session: a cookie signed (HMAC-SHA256) with a key derived from the client secret, holding the subject, a display name,
why they are an administrator (`via`) and the expiry, nothing secret. The server keeps no session list, so a session
ends at its expiry or when the browser drops the cookie at sign-out; it cannot be revoked earlier, except by changing
the client secret, which ends every session. A session that came from a Commonbook role is the exception: the server
checks the role on each request (accounts.py), so taking the role away ends it.

With the portal on (commonbook.portal), someone who is not an administrator can get a member session for the portal
only: start(to="portal") marks the sign-in, and the portal calls member_session(). A member cookie has its own name
and is signed with its own key, so it is never read as an administrator's session.

Outbound calls use the standard library, follow no redirects, and have a timeout and a cap on the answer. Errors never
carry the client secret, a code, a token or what the provider answered.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field

import jwt  # PyJWT with cryptography: a dependency of the MCP SDK (mcp requires pyjwt[crypto])

from ..review import fetch
from ..search.results import clean_text
from ..sources.forges import check_url

log = logging.getLogger("commonbook.oidc")

ISSUER_ENV = "COMMONBOOK_OIDC_ISSUER"  # the provider's issuer URL, exactly as its discovery document states it
CLIENT_ID_ENV = "COMMONBOOK_OIDC_CLIENT_ID"
CLIENT_SECRET_ENV = "COMMONBOOK_OIDC_CLIENT_SECRET"
PUBLIC_URL_ENV = "COMMONBOOK_PUBLIC_URL"  # how browsers reach Commonbook, for example https://commonbook.example
ADMIN_GROUPS_ENV = "COMMONBOOK_OIDC_ADMIN_GROUPS"  # comma separated group names
GROUPS_CLAIM_ENV = "COMMONBOOK_OIDC_GROUPS_CLAIM"  # the claim that holds the groups; default "groups"
ADMIN_EMAILS_ENV = "COMMONBOOK_OIDC_ADMIN_EMAILS"  # comma separated; count only when email_verified is true
SCOPES_ENV = "COMMONBOOK_OIDC_SCOPES"  # space separated; default "openid profile email"
SESSION_SECONDS_ENV = "COMMONBOOK_OIDC_SESSION_SECONDS"
ALLOW_HTTP_ENV = "COMMONBOOK_OIDC_ALLOW_HTTP"  # "true": allow plain http, for a local test only
ID_TOKEN_ALG_ENV = "COMMONBOOK_OIDC_ID_TOKEN_ALG"  # optional: the one algorithm the ID token must be signed with
# Any of these set switches sign-in on, and then the required ones must all be set.
OIDC_ENVS = (ISSUER_ENV, CLIENT_ID_ENV, CLIENT_SECRET_ENV, ADMIN_GROUPS_ENV, GROUPS_CLAIM_ENV, ADMIN_EMAILS_ENV,
             SCOPES_ENV, SESSION_SECONDS_ENV, ALLOW_HTTP_ENV, ID_TOKEN_ALG_ENV)

LOGIN_PATH = "/admin/login"
CALLBACK_PATH = "/admin/callback"
LOGOUT_PATH = "/admin/logout"
ME_PATH = "/admin/api/me"
WELL_KNOWN = "/.well-known/openid-configuration"
KEY_SET_TYPES = ("application/json", "application/jwk-set+json")  # RFC 7517, section 8.5 registers the second

GROUPS_CLAIM_DEFAULT = "groups"
SCOPES_DEFAULT = "openid profile email"
SESSION_DEFAULT = 8 * 3600
SESSION_MIN, SESSION_MAX = 300, 24 * 3600
LOGIN_SECONDS = 600  # how long a started sign-in may take
MIN_SECRET_LENGTH = 32  # the session key is derived from the client secret, so it must be hard to guess
TIMEOUT_SECONDS = 10  # for each whole answer of the provider
ANSWER_MAX = 256 * 1024  # bytes read of one answer of the provider
DISCOVERY_SECONDS = 3600  # how long the discovery document and the keys are kept
RETRY_SECONDS = 30  # after a failed discovery, the next try waits this long
KEYS_REFETCH_SECONDS = 60  # an unknown key id fetches the keys again, at most this often
LEEWAY_SECONDS = 60  # clock difference allowed with the provider
ID_TOKEN_MAX_AGE = 600  # an ID token issued longer ago than this (plus the leeway) is refused
COOKIE_MAX = 3800  # bytes; browsers keep at least 4096 per cookie, name and attributes included
CODE_MAX = 4096
SPENT_MAX = 10000  # finished sign-ins remembered, so a callback cannot be used twice
FINISH_MAX = 4  # sign-ins finishing at the same time; each may wait TIMEOUT_SECONDS for the provider
# Finished sign-ins of one subject kept in the used list at the same time (each for at most LOGIN_SECONDS). One account
# with scripted sign-ins can then hold at most this many of the SPENT_MAX entries.
SUBJECT_SIGN_INS_MAX = 10
TOO_MANY_FOR_SUBJECT = "this account signed in too often in the last minutes; try again in 10 minutes"
NAME_MAX = 100
EMAIL_MAX = 254  # RFC 5321 path limit
SUB_MAX = 255  # OpenID Connect Core 1.0, section 2: sub "MUST NOT exceed 255 ASCII characters"

# Signature algorithms accepted for the ID token, when the provider lists them, with the key type they need. "none" is
# never accepted.
ASYMMETRIC_ALGS = {"RS256": "RSA", "RS384": "RSA", "RS512": "RSA", "PS256": "RSA", "PS384": "RSA", "PS512": "RSA",
                   "ES256": "EC", "ES384": "EC", "ES512": "EC", "EdDSA": "OKP"}
# Keyed with the client secret (OpenID Connect Core 1.0, section 3.1.3.7). Used only when the provider's discovery
# document lists no asymmetric algorithm at all, so a token can never pick the client secret as its key while the
# provider has a published key.
# RFC 7518, section 3.2: the key must be at least as long as the hash, so a client secret shorter than that rules the
# algorithm out.
HMAC_ALGS = {"HS256": 32, "HS384": 48, "HS512": 64}

UNAVAILABLE = "sign-in with the identity provider is unavailable right now"
BUSY = "too many sign-ins are being finished right now; try again in a minute"
_B64 = re.compile(r"[A-Za-z0-9_-]+")
_SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5b\x5d-\x7e]+")  # RFC 6749, section 3.3
_ERROR_CODE = re.compile(r"[a-z_]{1,40}")


class OidcError(Exception):
    """A sign-in that failed. The message is safe to show and to log: a fixed text, never a code, a token, the client
    secret or what the provider answered. `status` is the HTTP status the callback answers with."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def _now() -> float:  # a seam for tests
    return time.time()


def _monotonic() -> float:  # a seam for tests
    return time.monotonic()


# ---------- configuration ----------
@dataclass(frozen=True)
class OidcConfig:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    public_url: str  # scheme://host[:port], lower case, no default port, no path: the Origin a browser sends
    admin_groups: frozenset[str] = frozenset()
    admin_emails: frozenset[str] = frozenset()  # lower case
    groups_claim: str = GROUPS_CLAIM_DEFAULT
    scopes: str = SCOPES_DEFAULT
    session_seconds: int = SESSION_DEFAULT
    allow_http: bool = False
    id_token_alg: str | None = None  # the pinned ID token algorithm, or None for what discovery lists

    @property
    def redirect_uri(self) -> str:
        return self.public_url + CALLBACK_PATH

    @property
    def secure(self) -> bool:
        """Cookies get Secure and the __Host- prefix unless Commonbook itself is reached over plain http."""
        return self.public_url.startswith("https://")

    def __repr__(self) -> str:  # the secret must not end up in a log line or a traceback
        return f"OidcConfig(issuer={self.issuer!r}, client_id={self.client_id!r}, public_url={self.public_url!r})"


def _plain(value: str, name: str) -> str:
    if any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise ValueError(f"{name} must not hold spaces or control characters")
    return value


def _url(value: str, name: str, allow_http: bool, query: bool = False) -> urllib.parse.ParseResult:
    parsed = urllib.parse.urlparse(value)
    if not parsed.hostname or parsed.username or parsed.password or (parsed.query and not query) or parsed.fragment:
        raise ValueError(f"{name} must be a plain URL without credentials, query or fragment")
    try:
        parsed.port  # noqa: B018  # raises on a port that is not a number
    except ValueError:
        raise ValueError(f"{name} has an invalid port") from None
    hint = f"; set {ALLOW_HTTP_ENV}=true to allow plain http for a local test" if parsed.scheme == "http" else ""
    try:
        check_url(value, allow_http, name)
    except ValueError:
        raise ValueError(f"{name} must be an https URL{hint}") from None
    return parsed


def public_origin(value: str, allow_http: bool = False) -> str:
    """COMMONBOOK_PUBLIC_URL as the origin a browser sends: lower case scheme and host, the port only when it is not
    the scheme's default. Commonbook is served from the root, so the URL may have no path."""
    parsed = _url(value.strip(), PUBLIC_URL_ENV, allow_http)
    if parsed.path not in ("", "/") or parsed.params:
        raise ValueError(f"{PUBLIC_URL_ENV} must have no path: Commonbook is served from the root of its host")
    scheme, host, port = parsed.scheme.lower(), parsed.hostname or "", parsed.port
    host = f"[{host}]" if ":" in host else host
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" + (f":{port}" if port is not None and port != default else "")


def _list(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def load_config(env: Mapping[str, str]) -> OidcConfig | None:
    """Sign-in settings from the environment; None when no COMMONBOOK_OIDC_* variable is set. A partial or invalid
    setup raises ValueError, naming the variable, never a value of the secret."""
    if not any((env.get(k) or "").strip() for k in OIDC_ENVS):
        return None
    issuer, client_id, secret, public = ((env.get(k) or "").strip()
                                         for k in (ISSUER_ENV, CLIENT_ID_ENV, CLIENT_SECRET_ENV, PUBLIC_URL_ENV))
    groups, emails = _list(env.get(ADMIN_GROUPS_ENV) or ""), _list(env.get(ADMIN_EMAILS_ENV) or "")
    missing = [k for k, v in ((ISSUER_ENV, issuer), (CLIENT_ID_ENV, client_id), (CLIENT_SECRET_ENV, secret),
                              (PUBLIC_URL_ENV, public)) if not v]
    if not (groups or emails):
        missing.append(f"{ADMIN_GROUPS_ENV} or {ADMIN_EMAILS_ENV}")
    if missing:
        raise ValueError(f"sign-in with an identity provider needs {ISSUER_ENV}, {CLIENT_ID_ENV}, {CLIENT_SECRET_ENV}, "
                         f"{PUBLIC_URL_ENV} and {ADMIN_GROUPS_ENV} or {ADMIN_EMAILS_ENV}; missing: {', '.join(missing)}")
    allow_http = (env.get(ALLOW_HTTP_ENV) or "").strip().lower() == "true"
    _url(issuer, ISSUER_ENV, allow_http)
    _plain(client_id, CLIENT_ID_ENV)
    _plain(secret, CLIENT_SECRET_ENV)
    if len(secret) < MIN_SECRET_LENGTH:
        raise ValueError(f"{CLIENT_SECRET_ENV} is shorter than {MIN_SECRET_LENGTH} characters; the session key is "
                         f"derived from it, so let the identity provider generate a longer one")
    for email in emails:
        # ASCII only, so that comparing in lower case is plain ASCII case folding: Unicode lower() maps several
        # different characters to one, and an internationalised address could then match another person's.
        if not email.isascii() or "@" not in email or any(c.isspace() for c in email):
            raise ValueError(f"{ADMIN_EMAILS_ENV} holds an entry that is not a plain ASCII e-mail address")
    claim = (env.get(GROUPS_CLAIM_ENV) or "").strip() or GROUPS_CLAIM_DEFAULT
    _plain(claim, GROUPS_CLAIM_ENV)
    if len(claim) > 200:
        raise ValueError(f"{GROUPS_CLAIM_ENV} is longer than 200 characters")
    scopes = " ".join((env.get(SCOPES_ENV) or "").split()) or SCOPES_DEFAULT
    if not all(_SCOPE_TOKEN.fullmatch(s) for s in scopes.split()) or "openid" not in scopes.split():
        raise ValueError(f"{SCOPES_ENV} must be scope names separated by spaces, openid among them")
    raw_seconds = (env.get(SESSION_SECONDS_ENV) or "").strip()
    seconds = SESSION_DEFAULT
    if raw_seconds:
        if not raw_seconds.isascii() or not raw_seconds.isdigit() or not SESSION_MIN <= int(raw_seconds) <= SESSION_MAX:
            raise ValueError(f"{SESSION_SECONDS_ENV} must be a whole number of seconds from {SESSION_MIN} to {SESSION_MAX}")
        seconds = int(raw_seconds)
    alg = (env.get(ID_TOKEN_ALG_ENV) or "").strip() or None
    if alg is not None and alg not in ASYMMETRIC_ALGS and alg not in HMAC_ALGS:
        raise ValueError(f"{ID_TOKEN_ALG_ENV} must be one of {', '.join([*ASYMMETRIC_ALGS, *sorted(HMAC_ALGS)])}")
    if alg in HMAC_ALGS and len(secret.encode("utf-8")) < HMAC_ALGS[alg]:
        raise ValueError(f"{ID_TOKEN_ALG_ENV} {alg} needs a {CLIENT_SECRET_ENV} of at least {HMAC_ALGS[alg]} bytes")
    return OidcConfig(issuer=issuer, client_id=client_id, client_secret=secret,
                      public_url=public_origin(public, allow_http), admin_groups=frozenset(groups),
                      admin_emails=frozenset(e.lower() for e in emails), groups_claim=claim, scopes=scopes,
                      session_seconds=seconds, allow_http=allow_http, id_token_alg=alg)


# ---------- signed values ----------
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def seal(key: bytes, payload: dict) -> str:
    """payload as base64url JSON, a dot, and its HMAC-SHA256 under `key`."""
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    return f"{body}.{_b64(hmac.new(key, body.encode('ascii'), hashlib.sha256).digest())}"


def unseal(key: bytes, value: str | None) -> dict | None:
    """The payload of a value made by seal() with the same key, or None for anything else. The MAC is compared in
    constant time before the payload is read."""
    if not value or len(value) > COOKIE_MAX:
        return None
    body, dot, mac = value.partition(".")
    if not dot or not _B64.fullmatch(body) or not _B64.fullmatch(mac):
        return None
    expected = _b64(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, mac):
        return None
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def derive_key(config: OidcConfig, purpose: str) -> bytes:
    """A key for one purpose, from the client secret. Issuer and client id are part of it, so a session made for one
    provider setup is not valid for another."""
    label = f"commonbook-oidc {purpose} v1\n{config.issuer}\n{config.client_id}"
    return hmac.new(config.client_secret.encode(), label.encode(), hashlib.sha256).digest()


SESSION_VIAS = ("group", "email", "role")  # why a session's holder is an administrator; "" in a cookie made before
# Why a portal member got in: everyone the provider signs in, a member group, the member role in Commonbook, or being
# an administrator (who also gets a member cookie, for links from mail or chat) by the provider ("admin") or by the
# administrator role in Commonbook ("admin-role"). The portal checks each one on every request.
MEMBER_VIAS = ("everyone", "group", "role", "admin", "admin-role")


@dataclass(frozen=True)
class Session:
    sub: str
    name: str
    expires: int
    via: str = ""  # one of SESSION_VIAS for an administrator, MEMBER_VIAS for a member
    role: str = "admin"  # "admin" (the admin cookie) or "member" (the portal's cookie, never valid as an admin's)


# ---------- the provider ----------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect from the provider is an error: the endpoints are the ones discovery named, and the token request
    carries the client secret."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]  # stdlib signature
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


@dataclass(frozen=True)
class Metadata:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None
    algorithms: tuple[str, ...]
    basic_auth: bool  # client_secret_basic at the token endpoint; client_secret_post otherwise
    iss_parameter: bool  # the provider puts `iss` in the authorization response (RFC 9207)


class Provider:
    """The provider's discovery document and keys, fetched on first use and kept for DISCOVERY_SECONDS. A failed fetch
    is tried again at most every RETRY_SECONDS; meanwhile an older document, if there is one, is still used."""

    def __init__(self, config: OidcConfig):
        self.config = config
        self._lock = threading.Lock()
        self._meta: Metadata | None = None
        self._meta_at = 0.0
        self._failed_at: float | None = None
        self._keys: list[dict] | None = None
        self._keys_at = 0.0

    def _endpoint(self, doc: dict, name: str, required: bool = True) -> str | None:
        value = doc.get(name)
        if value is None and not required:
            return None
        if not isinstance(value, str):
            raise OidcError(f"the discovery document has no {name}")
        try:
            _url(value, name, self.config.allow_http, query=True)
        except ValueError:
            raise OidcError(f"the {name} in the discovery document is not a plain https URL") from None
        return value

    def _get_json(self, url: str, what: str, headers: Mapping[str, str] | None = None,
                  data: bytes | None = None, json_types: tuple[str, ...] = ("application/json",)) -> tuple[dict, str]:
        req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                     headers={"Accept": "application/json", "User-Agent": "commonbook-oidc",
                                              **(headers or {})})
        try:
            raw, answered = fetch(_OPENER, req, TIMEOUT_SECONDS, ANSWER_MAX + 1)
            content_type = answered.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            e.close()
            raise OidcError(f"the identity provider's {what} answered with HTTP {e.code}") from None
        except TimeoutError:
            raise OidcError(f"the identity provider's {what} did not answer in time") from None
        except (OSError, http.client.HTTPException, ValueError):
            raise OidcError(f"the identity provider's {what} could not be reached") from None
        if len(raw) > ANSWER_MAX:
            raise OidcError(f"the identity provider's {what} answer is too large")
        media = content_type.partition(";")[0].strip().lower()
        if media not in json_types:
            return {}, media
        try:
            doc = json.loads(raw)
        except (ValueError, RecursionError):
            doc = None
        if not isinstance(doc, dict):
            raise OidcError(f"the identity provider's {what} did not answer with a JSON object")
        return doc, media

    def _discover(self) -> Metadata:
        doc, media = self._get_json(self.config.issuer.rstrip("/") + WELL_KNOWN, "discovery document")
        if media != "application/json":
            raise OidcError("the identity provider's discovery document is not JSON")
        if doc.get("issuer") != self.config.issuer:  # Discovery 1.0, section 4.3: identical, no normalisation
            raise OidcError(f"the discovery document names another issuer than {ISSUER_ENV}")
        types = doc.get("response_types_supported")
        if not isinstance(types, list) or "code" not in types:
            raise OidcError("the identity provider does not offer the authorization code flow")
        methods = doc.get("code_challenge_methods_supported")
        if methods is not None and (not isinstance(methods, list) or "S256" not in methods):
            raise OidcError("the identity provider does not offer PKCE with S256")
        listed = doc.get("id_token_signing_alg_values_supported")
        listed = [a for a in listed if isinstance(a, str)] if isinstance(listed, list) else []
        # Asymmetric algorithms when the provider lists any; the client secret as key only when it lists none.
        secret_bytes = len(self.config.client_secret.encode("utf-8"))
        algs = (tuple(a for a in listed if a in ASYMMETRIC_ALGS)
                or tuple(a for a in listed if a in HMAC_ALGS and secret_bytes >= HMAC_ALGS[a]))
        if self.config.id_token_alg is not None:
            algs = tuple(a for a in algs if a == self.config.id_token_alg)
        if not algs:
            raise OidcError("the identity provider signs ID tokens with no algorithm Commonbook accepts"
                            + (f" (it does not offer {ID_TOKEN_ALG_ENV})" if self.config.id_token_alg else ""))
        auth = doc.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])  # the default, Discovery 1.0
        if not isinstance(auth, list) or not {"client_secret_basic", "client_secret_post"} & set(auth):
            raise OidcError("the identity provider accepts neither client_secret_basic nor client_secret_post")
        return Metadata(
            authorization_endpoint=self._endpoint(doc, "authorization_endpoint") or "",
            token_endpoint=self._endpoint(doc, "token_endpoint") or "",
            jwks_uri=self._endpoint(doc, "jwks_uri") or "",
            userinfo_endpoint=self._endpoint(doc, "userinfo_endpoint", required=False),
            algorithms=algs, basic_auth="client_secret_basic" in auth,
            iss_parameter=doc.get("authorization_response_iss_parameter_supported") is True)

    def metadata(self) -> Metadata:
        with self._lock:
            now = _monotonic()
            if self._meta is not None and now - self._meta_at < DISCOVERY_SECONDS:
                return self._meta
            if self._failed_at is not None and now - self._failed_at < RETRY_SECONDS:
                if self._meta is not None:
                    return self._meta
                raise OidcError(UNAVAILABLE, 503)
            try:
                meta = self._discover()
            except OidcError as e:
                self._failed_at = now
                log.warning("oidc: discovery failed: %s", e)
                if self._meta is not None:
                    return self._meta
                raise OidcError(UNAVAILABLE, 503) from None
            if meta != self._meta:
                self._keys = None  # other endpoints: fetch the keys again
            self._meta, self._meta_at, self._failed_at = meta, now, None
            return meta

    def _fetch_keys(self, meta: Metadata) -> list[dict]:
        doc, media = self._get_json(meta.jwks_uri, "key set", json_types=KEY_SET_TYPES)
        if media not in KEY_SET_TYPES:
            raise OidcError("the identity provider's key set is not JSON")
        keys = doc.get("keys")
        if not isinstance(keys, list):
            raise OidcError("the identity provider's key set has no keys")
        return [k for k in keys if isinstance(k, dict)]

    def signing_key(self, meta: Metadata, alg: str, kid: object) -> object:
        """The provider's public key for this ID token: the key with its `kid` (or the only one of the right type when
        the token names none), usable for signatures and for `alg`. An unknown kid fetches the keys again, at most
        every KEYS_REFETCH_SECONDS, so a rotated key is found."""
        with self._lock:
            now = _monotonic()
            if self._keys is None or now - self._keys_at >= DISCOVERY_SECONDS:
                self._keys, self._keys_at = self._fetch_keys(meta), now
            found = _pick_key(self._keys, alg, kid)
            if found is None and now - self._keys_at >= KEYS_REFETCH_SECONDS:
                self._keys, self._keys_at = self._fetch_keys(meta), now
                found = _pick_key(self._keys, alg, kid)
        if found is None:
            raise OidcError("the ID token is signed with a key the identity provider does not publish", 400)
        try:
            return jwt.PyJWK(found, alg).key
        except (jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise OidcError("the identity provider publishes a key Commonbook cannot read") from None

    def exchange(self, meta: Metadata, code: str, verifier: str) -> dict:
        """The token response for an authorization code (OpenID Connect Core 1.0, section 3.1.3)."""
        cfg = self.config
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": cfg.redirect_uri,
                "code_verifier": verifier}
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Cache-Control": "no-store"}
        if meta.basic_auth:  # RFC 6749, section 2.3.1: both parts form-urlencoded first
            pair = f"{urllib.parse.quote_plus(cfg.client_id)}:{urllib.parse.quote_plus(cfg.client_secret)}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode("ascii")
        else:
            form.update(client_id=cfg.client_id, client_secret=cfg.client_secret)
        doc, media = self._get_json(meta.token_endpoint, "token endpoint", headers,
                                    urllib.parse.urlencode(form).encode())
        if media != "application/json" or not isinstance(doc.get("id_token"), str):
            raise OidcError("the identity provider's token endpoint sent no ID token")
        return doc

    def userinfo(self, meta: Metadata, access_token: str, sub: str) -> dict | None:
        """The UserInfo claims, or None when the provider has no UserInfo endpoint or answers in a form other than
        JSON (a signed or encrypted answer is not read). Claims about another subject are refused (OpenID Connect
        Core 1.0, section 5.3.2)."""
        if not meta.userinfo_endpoint:
            return None
        doc, media = self._get_json(meta.userinfo_endpoint, "user info endpoint",
                                    {"Authorization": f"Bearer {access_token}"})
        if media != "application/json":
            log.info("oidc: the user info answer is not JSON; using the ID token's claims only")
            return None
        if doc.get("sub") != sub:
            raise OidcError("the identity provider's user info is about another user", 400)
        return doc


def _pick_key(keys: list[dict], alg: str, kid: object) -> dict | None:
    kty = ASYMMETRIC_ALGS.get(alg)
    usable = [k for k in keys if k.get("kty") == kty and k.get("use", "sig") == "sig"
              and k.get("alg", alg) == alg]
    if isinstance(kid, str):
        usable = [k for k in usable if k.get("kid") == kid]
    elif kid is not None:
        return None
    return usable[0] if len(usable) == 1 else None


# ---------- the sign-in ----------
@dataclass(frozen=True)
class Started:
    url: str  # where to send the browser
    cookie: str  # the signed pre-login cookie


@dataclass(frozen=True)
class Finished:
    sub: str  # who signed in, for the log
    session: Session | None  # None: signed in, but not an administrator
    cookie: str | None  # the signed session cookie, for an administrator
    via: str  # "group", "email", "role" (issue) or "" (not an administrator)
    name: str = ""  # display_name of the claims
    email: str | None = None  # the e-mail address the provider gave, cleaned; None when it gave none
    email_verified: bool = False
    groups: frozenset[str] = frozenset()  # from the groups claim, for the portal's member check
    to: str = "admin"  # where the sign-in was started: one of DESTINATIONS, never a URL
    back: str = ""  # a page of that destination to return to (back_path), checked again by the destination
    recorded: bool = True  # False: the database did not take this sign-in (accounts.after_sign_in)


# Where a sign-in can return to. A fixed name in the signed pre-login cookie, so the callback never redirects to an
# address that came from a request.
DESTINATIONS = ("admin", "portal")
BACK_MAX = 1000


def back_path(value: object) -> str:
    """A return page as the signed pre-login cookie may carry it: a path on this site ("/x", not "//x"), at most
    BACK_MAX printable ASCII characters without a backslash, else "". The destination checks it against its own
    pages before it redirects (portal.return_target)."""
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//") or len(value) > BACK_MAX:
        return ""
    return value if all(33 <= ord(c) < 127 and c != "\\" for c in value) else ""


class OidcLogin:
    """One configured provider: starts and finishes sign-ins, and reads session cookies."""

    def __init__(self, config: OidcConfig, provider: Provider | None = None):
        self.config = config
        self.provider = provider or Provider(config)
        self._login_key = derive_key(config, "login")
        self._session_key = derive_key(config, "session")
        self._member_key = derive_key(config, "member")  # another key: a member cookie can never pass as an admin's
        self._spent: dict[str, float] = {}
        self._by_subject: dict[str, list[tuple[float, str]]] = {}  # subject -> (expiry, state digest) in _spent
        self._spent_lock = threading.Lock()
        self._finishing = threading.BoundedSemaphore(FINISH_MAX)
        prefix = "__Host-" if config.secure else ""
        self.session_cookie = f"{prefix}commonbook-admin"
        self.member_cookie = f"{prefix}commonbook-member"
        self.login_cookie = f"{prefix}commonbook-login"

    def __repr__(self) -> str:
        return f"OidcLogin({self.config!r})"

    def start(self, to: str = "admin", back: str = "") -> Started:
        """A new sign-in: the provider's authorization URL and the pre-login cookie that holds state, nonce, the
        PKCE verifier and where to return (`to`, one of DESTINATIONS, and a page there, `back`: back_path() or
        dropped). OidcError(503) when the provider's discovery document cannot be had."""
        if to not in DESTINATIONS:
            raise ValueError(f"to must be one of {', '.join(DESTINATIONS)}")
        meta = self.provider.metadata()
        state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        challenge = _b64(hashlib.sha256(verifier.encode("ascii")).digest())  # RFC 7636, section 4.2: S256
        params = {"response_type": "code", "client_id": self.config.client_id,
                  "redirect_uri": self.config.redirect_uri, "scope": self.config.scopes, "state": state,
                  "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
        endpoint = meta.authorization_endpoint
        url = endpoint + ("&" if urllib.parse.urlparse(endpoint).query else "?") + urllib.parse.urlencode(params)
        cookie = seal(self._login_key, {"p": "login", "state": state, "nonce": nonce, "verifier": verifier,
                                        "to": to, "back": back_path(back), "exp": int(_now()) + LOGIN_SECONDS})
        return Started(url, cookie)

    def _spend(self, state: str, expires: float) -> bool:
        """Mark a sign-in as finished; False when it already was. An entry is never pushed out before its pre-login
        cookie expires: when SPENT_MAX unexpired entries are kept, new sign-ins wait (OidcError 503)."""
        digest = hashlib.sha256(state.encode()).hexdigest()
        now = _now()
        with self._spent_lock:
            for key in [k for k, exp in self._spent.items() if exp < now]:
                del self._spent[key]
            if digest in self._spent:
                return False
            if len(self._spent) >= SPENT_MAX:
                raise OidcError(BUSY, 503)
            self._spent[digest] = expires
            return True

    def _unspend(self, state: str) -> None:
        """Forget a sign-in whose code the provider did not accept: that code cannot be used again anyway, so
        keeping it would only let made-up codes fill the list."""
        with self._spent_lock:
            self._spent.pop(hashlib.sha256(state.encode()).hexdigest(), None)

    def _count_subject(self, sub: str, state: str, expires: float) -> None:
        """Tie a used sign-in to the subject whose code it was. A subject that has SUBJECT_SIGN_INS_MAX unexpired ones
        already is refused (OidcError 429), and this sign-in leaves the list: the provider has taken its code, and a
        provider must refuse a code that is used twice (RFC 6749, section 4.1.2), so the list keeps only the entries
        that bound one account's share of it."""
        digest = hashlib.sha256(state.encode()).hexdigest()
        now = _now()
        with self._spent_lock:
            for key in list(self._by_subject):
                kept = [(exp, d) for exp, d in self._by_subject[key] if exp >= now and d in self._spent]
                if kept:
                    self._by_subject[key] = kept
                else:
                    del self._by_subject[key]
            mine = self._by_subject.setdefault(sub, [])
            if len(mine) >= SUBJECT_SIGN_INS_MAX:
                self._spent.pop(digest, None)
                raise OidcError(TOO_MANY_FOR_SUBJECT, 429)
            mine.append((expires, digest))

    def uncount(self, sub: str) -> None:
        """Take back the subject's last _count_subject: Commonbook could not finish that sign-in because its database
        was down, and trying again must not lock the person out."""
        with self._spent_lock:
            mine = self._by_subject.get(sub)
            if mine:
                self._spent.pop(mine.pop()[1], None)

    def finish(self, params: Mapping[str, str], login_cookie: str | None) -> Finished:
        """Finish a sign-in from the callback's query parameters and the pre-login cookie. OidcError with a status for
        every way it can fail."""
        started = unseal(self._login_key, login_cookie)
        if (started is None or started.get("p") != "login" or not isinstance(started.get("exp"), int)
                or not all(isinstance(started.get(k), str) for k in ("state", "nonce", "verifier"))):
            raise OidcError("this sign-in was not started in this browser; start again", 400)
        if started["exp"] < _now():
            raise OidcError("this sign-in took too long; start again", 400)
        state = params.get("state") or ""
        if not hmac.compare_digest(state.encode(), started["state"].encode()):
            raise OidcError("this answer does not belong to the sign-in this browser started; start again", 400)
        error = params.get("error")
        if error is not None:  # not recorded as used: nothing was sent to the provider, and nothing is granted
            code = error if _ERROR_CODE.fullmatch(error) else "other"
            log.info("oidc: the identity provider answered the sign-in with error=%s", code)
            raise OidcError("the identity provider did not sign you in", 403)
        code = params.get("code") or ""
        if not code or len(code) > CODE_MAX:
            raise OidcError("the identity provider sent no usable code", 400)
        # Every callback past this point may call the provider and wait for it; anyone can start a sign-in, so only
        # FINISH_MAX of them run at once and the rest are turned away instead of holding a worker thread each.
        if not self._finishing.acquire(blocking=False):
            log.warning("oidc: sign-in refused: %d sign-ins are being finished already", FINISH_MAX)
            raise OidcError(BUSY, 503)
        try:
            if not self._spend(started["state"], started["exp"]):
                raise OidcError("this sign-in was already used; start again", 400)
            try:
                meta = self.provider.metadata()
                iss = params.get("iss")
                if iss is not None or meta.iss_parameter:  # RFC 9207, section 2.4
                    if iss != self.config.issuer:
                        raise OidcError("the answer comes from another identity provider", 400)
                tokens = self.provider.exchange(meta, code, started["verifier"])
            except BaseException:
                self._unspend(started["state"])
                raise
            claims = self.validate_id_token(meta, tokens["id_token"], started["nonce"])
            self._count_subject(claims["sub"], started["state"], started["exp"])
            access = tokens.get("access_token")
            if isinstance(access, str) and access and str(tokens.get("token_type", "")).lower() == "bearer":
                info = self.provider.userinfo(meta, access, claims["sub"])
                if info is not None:
                    claims = merge_userinfo(claims, info, self.config.groups_claim)
        finally:
            self._finishing.release()
        via = self.admin_by(claims)
        name = display_name(claims)
        email = clean_text(claims.get("email"), EMAIL_MAX, fence_safe=False) or None
        verified = claims.get("email_verified") is True
        groups = self.groups_of(claims)
        to = started.get("to") if started.get("to") in DESTINATIONS else "admin"
        back = back_path(started.get("back"))
        if not via:
            return Finished(claims["sub"], None, None, "", name, email, verified, groups, to, back)
        return self.issue(claims["sub"], name, via, email, verified, groups, to, back)

    def issue(self, sub: str, name: str, via: str, email: str | None = None, email_verified: bool = False,
              groups: frozenset[str] = frozenset(), to: str = "admin", back: str = "") -> Finished:
        """A session and its cookie for someone who is an administrator `via` one of SESSION_VIAS. `groups`, `to`
        and `back` are carried on from the sign-in, for the portal."""
        if via not in SESSION_VIAS:
            raise ValueError(f"via must be one of {', '.join(SESSION_VIAS)}")
        if to not in DESTINATIONS:
            raise ValueError(f"to must be one of {', '.join(DESTINATIONS)}")
        now = int(_now())
        session = Session(sub, name, now + self.config.session_seconds, via)
        cookie = seal(self._session_key, {"p": "session", "sub": session.sub, "name": session.name, "iat": now,
                                          "exp": session.expires, "via": via})
        return Finished(session.sub, session, cookie, via, name, email, email_verified, groups, to, back_path(back))

    def validate_id_token(self, meta: Metadata, token: str, nonce: str) -> dict:
        """The ID token's claims after the checks of OpenID Connect Core 1.0, section 3.1.3.7: signature with the
        provider's published key (or the client secret, for a provider without one), iss, aud (only this client), azp, exp, iat and nonce."""
        cfg = self.config
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise OidcError("the ID token is not a JWT", 400) from None
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in meta.algorithms:
            raise OidcError("the ID token is signed with an algorithm that is not allowed", 400)
        if cfg.id_token_alg is not None and alg != cfg.id_token_alg:
            raise OidcError("the ID token is signed with an algorithm that is not allowed", 400)
        if alg in HMAC_ALGS:  # only listed when the provider offers no asymmetric algorithm, see Provider._discover
            key: object = cfg.client_secret.encode("utf-8")
        else:
            key = self.provider.signing_key(meta, alg, header.get("kid"))
        try:
            claims = jwt.decode(token, key, algorithms=[alg], audience=cfg.client_id, issuer=cfg.issuer,  # type: ignore[arg-type]
                                leeway=LEEWAY_SECONDS, options={"require": ["iss", "sub", "aud", "exp", "iat"]})
        except jwt.ExpiredSignatureError:
            raise OidcError("the ID token has expired", 400) from None
        except jwt.InvalidAudienceError:
            raise OidcError("the ID token is not meant for this client", 400) from None
        except jwt.InvalidIssuerError:
            raise OidcError("the ID token comes from another issuer", 400) from None
        except jwt.PyJWTError:
            raise OidcError("the ID token is not valid", 400) from None
        aud = claims.get("aud")
        if set(aud if isinstance(aud, list) else [aud]) != {cfg.client_id}:  # PyJWT accepts extra audiences
            raise OidcError("the ID token is also meant for other clients", 400)
        if "azp" in claims and claims["azp"] != cfg.client_id:
            raise OidcError("the ID token was issued to another client", 400)
        iat = claims.get("iat")
        if not isinstance(iat, (int, float)) or iat < _now() - ID_TOKEN_MAX_AGE - LEEWAY_SECONDS:
            raise OidcError("the ID token was issued too long ago", 400)
        got = claims.get("nonce")
        if not isinstance(got, str) or not hmac.compare_digest(got.encode(), nonce.encode()):
            raise OidcError("the ID token does not belong to this sign-in", 400)
        sub = claims.get("sub")
        # Printable ASCII only: the subject goes into the session and every log line about this administrator.
        if not isinstance(sub, str) or not sub or len(sub) > SUB_MAX or not all(" " <= c <= "~" for c in sub):
            raise OidcError("the ID token has no usable subject", 400)
        return claims

    def admin_by(self, claims: Mapping[str, object]) -> str:
        """"group" or "email" when the claims make this person an administrator, "" otherwise. A group claim may be a
        list of names or one name; an e-mail address counts only with email_verified exactly true."""
        if self.groups_of(claims) & self.config.admin_groups:
            return "group"
        email = claims.get("email")
        if (claims.get("email_verified") is True and isinstance(email, str) and email.isascii()
                and email.lower() in self.config.admin_emails):  # ASCII on both sides: lower() is ASCII case folding
            return "email"
        return ""

    def groups_of(self, claims: Mapping[str, object]) -> frozenset[str]:
        """The group names in the configured groups claim: a list of names or one name."""
        groups = claims.get(self.config.groups_claim)
        if isinstance(groups, str):
            return frozenset({groups})
        if isinstance(groups, list):
            return frozenset(g for g in groups if isinstance(g, str))
        return frozenset()

    def member_session(self, sub: str, name: str, via: str) -> tuple[Session, str]:
        """A portal member's session and its signed cookie, for someone the portal let in after finish(), `via` one of
        MEMBER_VIAS. Sealed with its own key, so read_session() refuses it: a member never reaches the admin API."""
        if via not in MEMBER_VIAS:
            raise ValueError(f"via must be one of {', '.join(MEMBER_VIAS)}")
        now = int(_now())
        session = Session(sub, name, now + self.config.session_seconds, via, "member")
        cookie = seal(self._member_key, {"p": "member", "sub": sub, "name": name, "iat": now, "exp": session.expires,
                                         "via": via})
        return session, cookie

    def read_member(self, cookie: str | None) -> Session | None:
        """The member session of a valid, unexpired member cookie, or None."""
        return self._read(self._member_key, "member", cookie)

    def read_session(self, cookie: str | None) -> Session | None:
        """The session of a valid, unexpired session cookie, or None."""
        return self._read(self._session_key, "session", cookie)

    def _read(self, key: bytes, purpose: str, cookie: str | None) -> Session | None:
        payload = unseal(key, cookie)
        if payload is None or payload.get("p") != purpose:
            return None
        sub, name, iat, exp = (payload.get(k) for k in ("sub", "name", "iat", "exp"))
        if not (isinstance(sub, str) and sub and isinstance(name, str) and isinstance(iat, int)
                and isinstance(exp, int)):
            return None
        now = _now()
        if exp <= now or iat > now + LEEWAY_SECONDS or exp - iat > self.config.session_seconds:
            return None
        via = payload.get("via", "")
        if purpose == "session":
            if via != "" and via not in SESSION_VIAS:
                return None
            return Session(sub, name, exp, via)
        if via not in MEMBER_VIAS:
            return None
        return Session(sub, name, exp, via, "member")


def merge_userinfo(claims: Mapping[str, object], info: Mapping[str, object], groups_claim: str) -> dict:
    """The ID token's claims with what the UserInfo answer adds, key by key. `email` and `email_verified` travel as
    a pair: when UserInfo names an address, both come from UserInfo (a missing email_verified there is not made true
    by the ID token's); otherwise both stay as the ID token has them. The caller has checked that UserInfo is about
    the same `sub` (OpenID Connect Core 1.0, section 5.3.2)."""
    merged = {**claims, **{k: info[k] for k in (groups_claim, "name", "preferred_username") if k in info}}
    if "email" in info:
        merged.pop("email_verified", None)
        merged.update({k: info[k] for k in ("email", "email_verified") if k in info})
    return merged


def display_name(claims: Mapping[str, object]) -> str:
    """What the page shows: name, else preferred_username, else email, else the subject; cleaned and capped."""
    for key in ("name", "preferred_username", "email", "sub"):
        text = clean_text(claims.get(key), NAME_MAX, fence_safe=False)
        if text:
            return text
    return "unknown"
