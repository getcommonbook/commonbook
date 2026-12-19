# SPDX-License-Identifier: AGPL-3.0-or-later
"""The portal's settings and routes, served by the Commonbook server itself under /portal.

Roles, checked on the server for every route (ROUTES names what each one needs):
- anonymous   nothing, unless COMMONBOOK_PORTAL_ACCESS=network: then the pages that only read (READ)
- member      someone the identity provider signed in through /portal/login who is not an administrator (and, with
              COMMONBOOK_PORTAL_MEMBER_GROUPS set, in one of those groups): every READ page, and confirming a
              guideline. A member cookie never reaches the admin API (oidc.py: its own key).
- admin       an administrator's session (oidc.py): everything, plus who confirmed what
- a bearer token of an administrator (COMMONBOOK_ADMINS) reaches only the JSON export of confirmations. Tokens are
  for agents; any other token counts for nothing here.

A request with a session cookie that changes something (confirm, sign out) needs an Origin equal to
COMMONBOOK_PUBLIC_URL and a JSON body, the rule of the admin page. Searches by people are not logged.
"""
from __future__ import annotations

import json
import logging
import os
import posixpath
import threading
import time
import urllib.parse
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import anyio
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from ..db.store import KINDS
from ..indexer.detect import _frontmatter
from ..mcp import accounts as accounts_mod
from ..mcp import oidc as oidc_mod
from ..search import results
from ..sources import share
from ..sources.forges import check_url
from . import pages
from .content import Content, ContentCache, ContentUnavailable, DirSource, Doc, GiteaSource, Source
from .markdown import format_doc
from .pages import Viewer, esc, link
from .text import t

log = logging.getLogger("commonbook.portal")

ACCESS_ENV = "COMMONBOOK_PORTAL_ACCESS"  # signed-in (default) or network
DIR_ENV = "COMMONBOOK_PORTAL_DIR"  # the content as a folder on disk
URL_ENV = "COMMONBOOK_PORTAL_URL"  # or as a Gitea repository: base URL,
REPO_ENV = "COMMONBOOK_PORTAL_REPO"  # owner/name,
TOKEN_ENV = "COMMONBOOK_PORTAL_TOKEN"  # and a token that may read it
ALLOW_HTTP_ENV = "COMMONBOOK_PORTAL_ALLOW_HTTP"  # "true": plain http for the public URL and Gitea, a local test only
MEMBER_GROUPS_ENV = "COMMONBOOK_PORTAL_MEMBER_GROUPS"  # comma separated; empty: anyone the provider signs in
CACHE_ENV = "COMMONBOOK_PORTAL_CACHE_SECONDS"
PORTAL_ENVS = (ACCESS_ENV, DIR_ENV, URL_ENV, REPO_ENV, TOKEN_ENV, ALLOW_HTTP_ENV, MEMBER_GROUPS_ENV, CACHE_ENV)
SIGNED_IN, NETWORK = "signed-in", "network"
CACHE_DEFAULT, CACHE_MIN, CACHE_MAX = 300, 10, 24 * 3600

PREFIX = "/portal"
HOME_PATH = PREFIX
START_PATH = PREFIX + "/start"
CONNECT_PATH = PREFIX + "/connect"
GUIDELINES_PATH = PREFIX + "/guidelines"
GUIDELINE_PATH = PREFIX + "/guideline"  # ?id=
CONFIRM_PATH = PREFIX + "/guideline/confirm"
FAQ_PATH = PREFIX + "/faq"
NEWS_PATH = PREFIX + "/news"
CATALOG_PATH = PREFIX + "/catalog"
ITEM_PATH = PREFIX + "/item"  # ?repo=&kind=&path=
LOGIN_PATH = PREFIX + "/login"
LOGOUT_PATH = PREFIX + "/logout"
CONFIRMATIONS_PATH = PREFIX + "/admin/confirmations"
EXPORT_PATH = PREFIX + "/admin/confirmations.json"
# Every path the portal may serve: BearerAuth lets them through without a token, and the portal checks them itself.
ROUTE_PATHS = frozenset({HOME_PATH, START_PATH, CONNECT_PATH, GUIDELINES_PATH, GUIDELINE_PATH, CONFIRM_PATH, FAQ_PATH,
                         NEWS_PATH, CATALOG_PATH, ITEM_PATH, LOGIN_PATH, LOGOUT_PATH, CONFIRMATIONS_PATH, EXPORT_PATH})
# The pages a sign-in may return to (return_target): the ones a person reads, never sign-in, sign-out, a change or the
# export. NEXT is the parameter of /portal/login that names it.
RETURN_PATHS = frozenset({HOME_PATH, START_PATH, CONNECT_PATH, GUIDELINES_PATH, GUIDELINE_PATH, FAQ_PATH, NEWS_PATH,
                          CATALOG_PATH, ITEM_PATH, CONFIRMATIONS_PATH})
NEXT = "next"
RETURN_FIELDS_MAX = 10


def return_target(value: object) -> str:
    """Where a sign-in may send the browser back to: one of RETURN_PATHS with its query, rebuilt from its parts and
    at most oidc.BACK_MAX characters; HOME_PATH for anything else. Never another host or scheme: the path comes from
    the allow-list, not from the request."""
    if not isinstance(value, str) or not value or len(value) > oidc_mod.BACK_MAX:
        return HOME_PATH
    try:
        parts = urllib.parse.urlsplit(value)
        fields = urllib.parse.parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query),
                                        max_num_fields=RETURN_FIELDS_MAX)
    except ValueError:
        return HOME_PATH
    path = next((p for p in RETURN_PATHS if p == parts.path), None)
    if path is None or parts.scheme or parts.netloc or parts.fragment:
        return HOME_PATH
    query = urllib.parse.urlencode(fields)
    target = path + ("?" + query if query else "")
    return target if oidc_mod.back_path(target) == target else HOME_PATH

# What a route needs. READ: signed in, or anyone with COMMONBOOK_PORTAL_ACCESS=network. SIGNED: a member's or an
# administrator's session. ADMIN: an administrator's session. EXPORT: that, or an administrator's bearer token.
# OPEN: nothing (the route checks what it needs itself).
READ, SIGNED, ADMIN, EXPORT, OPEN = "read", "signed", "admin", "export", "open"
NAV = ((HOME_PATH, "nav_home"), (START_PATH, "nav_start"), (CONNECT_PATH, "nav_connect"),
       (GUIDELINES_PATH, "nav_guidelines"), (FAQ_PATH, "nav_faq"), (NEWS_PATH, "nav_news"),
       (CATALOG_PATH, "nav_catalog"))
ADMIN_NAV = ((CONFIRMATIONS_PATH, "nav_confirmations"),)

PAGE_SIZE = 20
SEARCH_PAGES = 5  # a search shows at most this many pages: it is a ranking, not a list
BROWSE_PAGES = 500
QUERY_MAX = 300
KEY_MAX = 1000  # repo and path of an item link
NEWS_DAYS = 30
NEWS_MAX = 50
HOME_NEWS = 3
BODY_MAX = 1024  # bytes of a confirm or sign-out request
CONFIRMATIONS_MAX = 10000
# Searches the portal runs at once, and how long a request waits for its turn before a 429. A search embeds the query
# with the model the agents' searches use; with COMMONBOOK_PORTAL_ACCESS=network anyone who reaches the server can ask,
# and behind a reverse proxy every visitor has the proxy's address, so the bound is on the work, not per visitor.
SEARCHES_AT_ONCE = 2
SEARCH_WAIT_SECONDS = 5.0
# The shared SKILL.md and MCP.md texts on the item page: read from the forge and formatted once per name and indexed
# commit, then kept this long (a failure for SHARED_FAILED_SECONDS), at most SHARED_MAX of them. One read at a time; a
# request that waits SHARED_WAIT_SECONDS for its turn shows the text as unavailable.
SHARED_SECONDS = 300.0
SHARED_FAILED_SECONDS = 30.0
SHARED_MAX = 128
SHARED_WAIT_SECONDS = 5.0
MEMBER_ROLE = "member"  # the role in db.store.ROLES that lets a person into the portal; a test keeps them in step

PAGE_HEADERS = {"Content-Security-Policy": pages.csp(), "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "X-Frame-Options": "DENY"}
JSON_HEADERS = {"Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}


# ---------- settings ----------
@dataclass(frozen=True)
class PortalConfig:
    access: str  # SIGNED_IN or NETWORK
    public_url: str  # the origin browsers use, as oidc.public_origin gives it
    source: Source = field(repr=False)
    member_groups: frozenset[str] = frozenset()
    cache_seconds: int = CACHE_DEFAULT

    @property
    def mcp_url(self) -> str:
        return self.public_url + "/mcp"


def _gitea_source(url: str, repo: str, token: str, allow_http: bool) -> GiteaSource:
    missing = [k for k, v in ((URL_ENV, url), (REPO_ENV, repo), (TOKEN_ENV, token)) if not v]
    if missing:
        raise ValueError(f"a portal repository needs {URL_ENV}, {REPO_ENV} and {TOKEN_ENV}; missing: {', '.join(missing)}")
    if not share._REPO.fullmatch(repo) or ".." in repo:
        raise ValueError(f"{REPO_ENV} must be owner/name")
    parsed = urllib.parse.urlparse(url)
    if not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(f"{URL_ENV} must be a plain base URL")
    try:
        check_url(url, allow_http, URL_ENV)
    except ValueError:
        raise ValueError(f"{URL_ENV} must be an https URL (or set {ALLOW_HTTP_ENV}=true for a local test)") from None
    return GiteaSource(share.Target(url.rstrip("/"), repo, token))


def load_config(env: Mapping[str, str], login: oidc_mod.OidcLogin | None) -> PortalConfig | None:
    """The portal's settings; None when no COMMONBOOK_PORTAL_* variable is set. A partial or invalid setup raises
    ValueError naming the variable, never the token. `login` is the sign-in with the identity provider, if any."""
    def get(name: str) -> str:
        return (env.get(name) or "").strip()

    if not any(get(k) for k in PORTAL_ENVS):
        return None
    access = get(ACCESS_ENV).lower() or SIGNED_IN
    if access not in (SIGNED_IN, NETWORK):
        raise ValueError(f"{ACCESS_ENV} must be {SIGNED_IN} or {NETWORK}")
    allow_http = get(ALLOW_HTTP_ENV).lower() == "true"
    directory, url, repo, token = get(DIR_ENV), get(URL_ENV), get(REPO_ENV), get(TOKEN_ENV)
    source: Source
    if directory and (url or repo or token):
        raise ValueError(f"set either {DIR_ENV} or {URL_ENV}, {REPO_ENV} and {TOKEN_ENV}, not both")
    if directory:
        root = Path(directory).resolve()
        if not root.is_dir():
            raise ValueError(f"{DIR_ENV} is not a folder")
        source = DirSource(root)
    elif url or repo or token:
        source = _gitea_source(url, repo, token, allow_http)
    else:
        raise ValueError(f"the portal needs its content: set {DIR_ENV}, or {URL_ENV}, {REPO_ENV} and {TOKEN_ENV}")
    if access == SIGNED_IN and login is None:
        raise ValueError(f"{ACCESS_ENV}={SIGNED_IN} (the default) needs sign-in with an identity provider: set "
                         f"{oidc_mod.ISSUER_ENV} and the rest, or set {ACCESS_ENV}={NETWORK}")
    if login is not None:
        public = login.config.public_url
    else:
        raw = get(oidc_mod.PUBLIC_URL_ENV)
        if not raw:
            raise ValueError(f"the portal needs {oidc_mod.PUBLIC_URL_ENV}: how browsers reach Commonbook")
        public = oidc_mod.public_origin(raw, allow_http)
    groups = frozenset(g.strip() for g in get(MEMBER_GROUPS_ENV).split(",") if g.strip())
    if groups and login is None:
        raise ValueError(f"{MEMBER_GROUPS_ENV} needs sign-in with an identity provider")
    seconds = CACHE_DEFAULT
    if get(CACHE_ENV):
        raw_seconds = get(CACHE_ENV)
        if not raw_seconds.isascii() or not raw_seconds.isdigit() or not CACHE_MIN <= int(raw_seconds) <= CACHE_MAX:
            raise ValueError(f"{CACHE_ENV} must be a whole number of seconds from {CACHE_MIN} to {CACHE_MAX}")
        seconds = int(raw_seconds)
    return PortalConfig(access, public, source, groups, seconds)


def load(login: oidc_mod.OidcLogin | None, env: Mapping[str, str] | None = None) -> PortalConfig | None:
    return load_config(os.environ if env is None else env, login)


# ---------- after the identity provider ----------
SIGN_IN_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
                   "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}


def member_via(cfg: PortalConfig, login: oidc_mod.OidcLogin, done: oidc_mod.Finished,
               accounts: accounts_mod.Accounts | None) -> str | None:
    """Why someone who is not an administrator may use the portal (one of oidc.MEMBER_VIAS), or None. Everyone the
    provider signs in without member groups; with them, a member of one, or a person given the "member" role on the
    admin page (people and person_roles, accounts.py). Runs in a worker thread; a role that cannot be read lets
    nobody in."""
    if not cfg.member_groups:
        return "everyone"
    if done.groups & cfg.member_groups:
        return "group"
    if accounts is None:
        return None
    try:
        roles = accounts.store().roles_of(login.config.issuer, done.sub)
    except Exception as e:
        log.warning("portal: could not read the roles of a person who signed in: %s", type(e).__name__)
        return None
    return "role" if MEMBER_ROLE in roles else None


def after_sign_in(cfg: PortalConfig, login: oidc_mod.OidcLogin, done: oidc_mod.Finished,
                  accounts: accounts_mod.Accounts | None = None) -> Response | None:
    """The callback's answer for a sign-in started at /portal/login; None for any other (the admin flow, unchanged).
    Runs in a worker thread, after accounts.after_sign_in recorded the person and gave a role administrator a
    session. An administrator gets the administrator's session, someone else a member session when member_via() lets
    them in. Either way the browser goes back to the page that asked for the sign-in (return_target), or to the
    front page: never to an address outside the portal."""
    if done.to != "portal":
        return None
    secure = login.config.secure
    if done.session is not None and done.cookie is not None:
        log.info("oidc: signed in: admin=%s via=oidc (%s) to=portal", done.sub, done.via)
        response: Response = RedirectResponse(return_target(done.back), status_code=303, headers=SIGN_IN_HEADERS)
        response.set_cookie(login.session_cookie, done.cookie, max_age=login.config.session_seconds, path="/",
                            secure=secure, httponly=True, samesite="strict")
        # And a member cookie: a browser leaves the Strict one off when a link from mail or chat opens the portal,
        # and the administrator then still reads it signed in, as a member.
        # As a member in their own right when they are one; otherwise by what makes them an administrator, so the
        # member cookie ends with the administrator role (member_holds).
        via = member_via(cfg, login, done, accounts) or ("admin-role" if done.via == "role" else "admin")
        _, member = login.member_session(done.sub, done.name, via)
        response.set_cookie(login.member_cookie, member, max_age=login.config.session_seconds, path="/",
                            secure=secure, httponly=True, samesite="lax")
        return response
    via = member_via(cfg, login, done, accounts)
    if via is None:
        log.info("oidc: sign-in refused: sub=%s is not a portal member", done.sub)
        response = PlainTextResponse(f"{t('not_a_member')}\n", status_code=403, headers=SIGN_IN_HEADERS)
        response.delete_cookie(login.member_cookie, path="/", secure=secure, httponly=True, samesite="lax")
        return response
    _, cookie = login.member_session(done.sub, done.name, via)
    log.info("oidc: signed in: member=%s via=%s to=portal", done.sub, via)
    response = RedirectResponse(return_target(done.back), status_code=303, headers=SIGN_IN_HEADERS)
    # Lax: a link to the portal from mail or chat opens it signed in. A member cookie changes nothing without an
    # Origin equal to the public URL and a JSON body, which a cross-site form cannot send.
    response.set_cookie(login.member_cookie, cookie, max_age=login.config.session_seconds, path="/", secure=secure,
                        httponly=True, samesite="lax")
    return response


# ---------- DNS rebinding ----------
_LOOPBACK = ("127.0.0.1", "localhost", "[::1]")


class HostGuard:
    """ASGI wrapper for a server bound to 127.0.0.1, localhost or ::1: a portal request must name a loopback host or
    the public URL's host in its Host header (421 otherwise), so a page on another site cannot read the portal by
    pointing its own host name at 127.0.0.1. Bound to any other address, the reverse proxy in front decides.

    Also, on any address: a GET of a portal page with a slash after it ("/portal/", "/portal/faq/") goes to the page
    with a relative 308, so the Location never depends on the Host header or a proxy's scheme."""

    def __init__(self, app: ASGIApp, bound: str, public_url: str):
        self.app = app
        self.on = bound in ("127.0.0.1", "localhost", "::1")
        self.public_host = urllib.parse.urlparse(public_url).netloc.lower()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.on and scope["type"] == "http" and (scope["path"] == PREFIX or scope["path"].startswith(PREFIX + "/")):
            hosts = [v.decode("latin-1").lower() for k, v in scope.get("headers") or [] if k.lower() == b"host"]
            host = hosts[0] if len(hosts) == 1 else ""
            name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
            if not (host == self.public_host or name in _LOOPBACK):
                await PlainTextResponse("Invalid Host header", status_code=421)(scope, receive, send)
                return
        path = scope.get("path") or ""
        if (scope["type"] == "http" and scope.get("method") in ("GET", "HEAD") and path.endswith("/")
                and path.rstrip("/") in ROUTE_PATHS):
            query = (scope.get("query_string") or b"").decode("latin-1")
            location = path.rstrip("/") + ("?" + query if query else "")
            await Response(status_code=308, headers={"Location": location, "Cache-Control": "no-store"})(
                scope, receive, send)
            return
        await self.app(scope, receive, send)


# ---------- the routes ----------
class StoreDown(Exception):
    """The store could not be opened or a query failed."""


def _when(value: object) -> str:
    """An ISO 8601 time as "YYYY-MM-DD HH:MM UTC"; a date stays a date."""
    if not isinstance(value, str):
        return ""
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value[:20]
    if len(value) == 10:
        return value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _kind(kind: object) -> str:
    return t(f"kind_{kind}") if kind in KINDS else str(kind)


def _wants_page(request: Request) -> bool:
    """A browser opening a page: GET or HEAD, with no Authorization header and with no Accept header or one that
    takes HTML. A script that asks for JSON, or sends a token (an agent's, which the page does not take, or one
    BearerAuth did not know), keeps the 401."""
    if request.method not in ("GET", "HEAD") or "authorization" in request.headers:
        return False
    accept = ",".join(request.headers.getlist("accept")).lower()
    return not accept or "text/html" in accept or "*/*" in accept


def _single(request: Request, name: str) -> str | None:
    values = request.headers.getlist(name)
    return values[0] if len(values) == 1 else None


def _monotonic() -> float:  # a seam for tests
    return time.monotonic()


class SharedTexts:
    """SHARED_* above. get() runs in a worker thread; it returns (the exact text, its HTML), or None when the text
    cannot be shown now."""

    def __init__(self, target: share.Target):
        self.target = target
        self._entries: OrderedDict[tuple[str, str, str], tuple[float, tuple[str, str] | None]] = OrderedDict()
        self._entries_lock = threading.Lock()
        self._reading = threading.Lock()

    def _cached(self, key: tuple[str, str, str]) -> tuple[bool, tuple[str, str] | None]:
        with self._entries_lock:
            entry = self._entries.get(key)
            if entry is None or _monotonic() > entry[0]:
                return False, None
            self._entries.move_to_end(key)
            return True, entry[1]

    def get(self, kind: str, name: str, commit: str) -> tuple[str, str] | None:
        key = (kind, name, commit)
        hit, value = self._cached(key)
        if hit:
            return value
        if not self._reading.acquire(timeout=SHARED_WAIT_SECONDS):
            return None
        try:
            hit, value = self._cached(key)  # read by the request this one waited for
            if hit:
                return value
            try:
                text = share.shared(self.target, kind, name)
            except (share.ShareError, OSError, ValueError) as e:  # urllib's errors are OSErrors
                why = str(e) if isinstance(e, share.ShareError) else type(e).__name__  # a ShareError says nothing secret
                log.info("portal: no shared text for %s %s: %s", kind, name, why)
                value, seconds = None, SHARED_FAILED_SECONDS
            else:
                _, body = _frontmatter(text)
                html, how = format_doc(body, 3)
                if how != "markdown":
                    log.warning("portal: the shared text of %s %s is shown as plain text: %s", kind, name, how)
                value, seconds = (text, html), SHARED_SECONDS
            with self._entries_lock:
                self._entries[key] = (_monotonic() + seconds, value)
                self._entries.move_to_end(key)
                while len(self._entries) > SHARED_MAX:
                    self._entries.popitem(last=False)
            return value
        finally:
            self._reading.release()


class Portal:
    """The portal's routes on one server. `agent_key` is where BearerAuth puts a token's name in the ASGI scope."""

    def __init__(self, cfg: PortalConfig, get_store: Callable[[], object], login: oidc_mod.OidcLogin | None,
                 share_target: share.Target | None, admins: frozenset[str], agent_key: str,
                 accounts: accounts_mod.Accounts | None = None):
        self.cfg = cfg
        self.cache = ContentCache(cfg.source, cfg.cache_seconds, self.fill)
        self.get_store = get_store
        self.login = login
        self.issuer = login.config.issuer if login is not None else ""  # confirming needs sign-in, so a login
        self.share_target = share_target
        self.shared = SharedTexts(share_target) if share_target is not None else None
        self.admins = admins
        self.agent_key = agent_key
        self.accounts = accounts  # checks sessions that rest on the admin role
        self._tables = False
        self._tables_lock = threading.Lock()
        self._search_gate: anyio.Semaphore | None = None  # made on first use, inside the running loop

    # (path, methods, what it needs, handler). Every route of the portal is here, and only here.
    @property
    def routes(self) -> list[tuple[str, list[str], str, Callable[[Request, Viewer], Awaitable[Response]]]]:
        found = [
            (HOME_PATH, ["GET"], READ, self.home), (START_PATH, ["GET"], READ, self.start),
            (CONNECT_PATH, ["GET"], READ, self.connect), (GUIDELINES_PATH, ["GET"], READ, self.guidelines),
            (GUIDELINE_PATH, ["GET"], READ, self.guideline), (CONFIRM_PATH, ["POST"], SIGNED, self.confirm),
            (FAQ_PATH, ["GET"], READ, self.faq), (NEWS_PATH, ["GET"], READ, self.news),
            (CATALOG_PATH, ["GET"], READ, self.catalog), (ITEM_PATH, ["GET"], READ, self.item),
            (CONFIRMATIONS_PATH, ["GET"], ADMIN, self.confirmations), (EXPORT_PATH, ["GET"], EXPORT, self.export),
        ]
        if self.login is not None:
            found += [(LOGIN_PATH, ["GET"], OPEN, self.sign_in), (LOGOUT_PATH, ["POST"], OPEN, self.sign_out)]
        return found

    def add_to(self, server) -> None:  # type: ignore[no-untyped-def]  # an MCPServer; typed loosely to keep the import out
        for path, methods, needs, handler in self.routes:
            server.custom_route(path, methods=methods, include_in_schema=False)(self._guarded(needs, handler))

    def _guarded(self, needs: str, handler: Callable[[Request, Viewer], Awaitable[Response]]):  # type: ignore[no-untyped-def]
        async def endpoint(request: Request) -> Response:
            viewer = await self.viewer(request)
            refusal = self.refusal(request, needs, viewer)
            return refusal if refusal is not None else await handler(request, viewer)
        return endpoint

    # ---------- who ----------
    async def viewer(self, request: Request) -> Viewer:
        if self.login is None:
            return Viewer("anonymous")
        admin = self.login.read_session(request.cookies.get(self.login.session_cookie))
        # A session that rests on the admin role counts only while the person has it (as AdminSessions checks it).
        if admin is not None and admin.via == "role" and (
                self.accounts is None or not await self.accounts.session_holds(admin)):
            admin = None
        if admin is not None:
            return Viewer("admin", admin.sub, admin.name)
        member = self.login.read_member(request.cookies.get(self.login.member_cookie))
        if member is not None and not await self.member_holds(member):
            member = None
        if member is not None:
            return Viewer("member", member.sub, member.name)
        return Viewer("anonymous")

    async def member_holds(self, session: oidc_mod.Session) -> bool:
        """Whether a member cookie still lets its holder in, checked on every request like an administrator's role
        session (accounts.session_holds), from the same copy of the database (at most accounts.CACHE_SECONDS old, and
        refused when it could not be read for accounts.STALE_SECONDS). A removed person is out; "role" needs the member
        role, "admin-role" the administrator role, "everyone" a portal without member groups and "group" one with
        them. Group membership itself is only known at sign-in: a person taken out of a member group (or an
        administrator group, for "admin") keeps reading until the cookie expires, COMMONBOOK_OIDC_SESSION_SECONDS,
        as an administrator by group keeps the admin page."""
        if self.accounts is None:  # no people records to check against (a server built without accounts)
            return True
        state = await self.accounts.person_state(session.sub)
        if state is None:
            return False
        known, member, admin = state
        if not known:
            return False
        return {"everyone": not self.cfg.member_groups, "group": bool(self.cfg.member_groups), "role": member,
                "admin": True, "admin-role": admin}.get(session.via, False)

    def refusal(self, request: Request, needs: str, viewer: Viewer) -> Response | None:
        if needs == OPEN or (needs == READ and (viewer.signed_in or self.cfg.access == NETWORK)):
            return None
        if (needs == SIGNED and viewer.signed_in) or (needs in (ADMIN, EXPORT) and viewer.role == "admin"):
            return None
        token = request.scope.get(self.agent_key)
        if needs == EXPORT:
            if token and token in self.admins:
                return None
            if token:
                return JSONResponse({"error": "this token is not an administrator"}, 403, headers=JSON_HEADERS)
            return JSONResponse({"error": "unauthorized"}, 401, headers=JSON_HEADERS)
        if needs == SIGNED:
            return JSONResponse({"error": t("confirm_needs_session")}, 401, headers=JSON_HEADERS)
        if needs == ADMIN and viewer.signed_in:
            return self.html(403, viewer, "", t("forbidden"), pages.paragraphs(t("forbidden")))
        if self.login is not None and not token and _wants_page(request):
            # A person who opened a link: to the sign-in, and back to this page after it.
            wanted = request.url.path + ("?" + request.url.query if request.url.query else "")
            location = LOGIN_PATH + "?" + urllib.parse.urlencode({NEXT: return_target(wanted)})
            return RedirectResponse(location, status_code=303,
                                    headers=SIGN_IN_HEADERS)
        message = t("sign_in_needed") if self.login is not None else t("sign_in_unavailable")
        return self.html(401, viewer, "", t("sign_in_title"), pages.paragraphs(message))

    # ---------- helpers ----------
    def chrome(self, viewer: Viewer) -> pages.Chrome:
        return pages.Chrome(viewer, LOGIN_PATH if self.login is not None else None, NAV, ADMIN_NAV, LOGOUT_PATH)

    def html(self, status: int, viewer: Viewer, current: str, title: str, body: str,
             extra: Mapping[str, str] | None = None) -> Response:
        return Response(pages.page(self.chrome(viewer), current, title, body), status_code=status,
                        media_type="text/html; charset=utf-8", headers={**PAGE_HEADERS, **(extra or {})})

    async def content(self) -> Content:
        return await run_in_threadpool(self.cache.get)

    def unavailable(self, viewer: Viewer, current: str, title: str, key: str) -> Response:
        return self.html(503, viewer, current, title, pages.paragraphs(t(key)))

    async def store(self, method: str, *args: object) -> object:
        """One store call in a worker thread, the portal's tables made first; StoreDown for any failure. Only the
        kind of error is logged: a database error may quote what it was given."""
        def call() -> object:
            store = self.get_store()
            if method in ("news", "confirm_guideline", "confirmations_of", "confirmations"):
                with self._tables_lock:
                    if not self._tables:
                        store.ensure_portal_tables()  # type: ignore[attr-defined]
                        self._tables = True
            if method == "find":  # the search agents get: results.find, the same grouping of copies
                return results.find(store, *args)
            return getattr(store, method)(*args)
        try:
            return await run_in_threadpool(call)
        except Exception as e:  # a store that cannot be opened (ToolError) or a failed query
            log.warning("portal: the store failed on %s: %s", method, type(e).__name__)
            raise StoreDown() from None

    def fill(self, body: str) -> str:
        """The connect placeholders: what the server knows about itself, never a token."""
        return body.replace("{{mcp_url}}", self.cfg.mcp_url).replace("{{public_url}}", self.cfg.public_url)

    @staticmethod
    def md(doc: Doc) -> str:
        """A text's HTML, made when the content was read (content.parse)."""
        return f'<div class="md">{doc.html}</div>\n'

    async def statuses(self, viewer: Viewer, guidelines: tuple[Doc, ...]) -> dict[str, tuple[str, str]] | None:
        """Per guideline id: (status, when) for a signed-in viewer, status "confirmed", "changed" or "open"; None for
        an anonymous one. StoreDown when the store fails."""
        if not viewer.signed_in:
            return None
        mine = await self.store("confirmations_of", self.issuer, viewer.sub)
        out: dict[str, tuple[str, str]] = {}
        for doc in guidelines:
            rows = [r for r in mine if r["guideline"] == doc.id]  # type: ignore[attr-defined,index]
            same = [r for r in rows if r["version"] == doc.version]
            if same:
                out[doc.id] = ("confirmed", same[0]["at"])
            elif rows:
                out[doc.id] = ("changed", rows[0]["at"])
            else:
                out[doc.id] = ("open", "")
        return out

    # ---------- pages ----------
    async def home(self, request: Request, viewer: Viewer) -> Response:
        title = t("home_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return self.unavailable(viewer, HOME_PATH, title, "content_unavailable")
        parts = [self.md(content.home) if content.home else ""]
        if content.home and content.home.title != content.home.id:
            title = content.home.title
        parts.append(f"<h2>{esc(t('home_sections'))}</h2>\n<ul>")
        parts += [f'<li><a href="{esc(path)}">{esc(t(key))}</a></li>' for path, key in NAV[1:]]
        parts.append("</ul>\n")
        if viewer.signed_in and content.guidelines:
            try:
                statuses = await self.statuses(viewer, content.guidelines) or {}
            except StoreDown:
                statuses = {}
            waiting = [d for d in content.guidelines if statuses.get(d.id, ("open", ""))[0] != "confirmed"]
            parts.append(f"<h2>{esc(t('home_to_confirm'))}</h2>\n")
            if waiting:
                parts.append("<ul>" + "".join(f'<li><a href="{link(GUIDELINE_PATH, {"id": d.id})}">{esc(d.title)}</a></li>'
                                              for d in waiting) + "</ul>\n")
            else:
                parts.append(pages.paragraphs(t("home_all_confirmed"), cls="ok"))
        latest = (await self.news_entries(content))[:HOME_NEWS]
        if latest:
            parts.append(f"<h2>{esc(t('home_news'))}</h2>\n" + "".join(self.news_card(e, short=True) for e in latest))
        return self.html(200, viewer, HOME_PATH, title, "".join(parts))

    async def start(self, request: Request, viewer: Viewer) -> Response:
        title = t("start_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return self.unavailable(viewer, START_PATH, title, "content_unavailable")
        if not content.onboarding:
            return self.html(200, viewer, START_PATH, title, pages.paragraphs(t("content_empty")))
        steps = "".join(f"<li><h2>{esc(d.title)}</h2>\n{self.md(d)}</li>\n" for d in content.onboarding)
        body = pages.paragraphs(t("start_intro")) + f'<ol class="steps">\n{steps}</ol>\n'
        return self.html(200, viewer, START_PATH, title, body)

    async def connect(self, request: Request, viewer: Viewer) -> Response:
        title = t("connect_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return self.unavailable(viewer, CONNECT_PATH, title, "content_unavailable")
        body = [pages.paragraphs(t("connect_intro")),
                pages.definition_list([(t("connect_server"), f"<code>{esc(self.cfg.mcp_url)}</code>")])]
        body += [f'<section class="card"><h2>{esc(d.title)}</h2>\n{self.md(d)}</section>\n' for d in content.connect]
        if not content.connect:
            body.append(pages.paragraphs(t("content_empty")))
        return self.html(200, viewer, CONNECT_PATH, title, "".join(body))

    def status_text(self, status: tuple[str, str] | None) -> tuple[str, str]:
        """(text, css class) of a guideline's status for the viewer."""
        if status is None:
            return t("status_anonymous"), "meta"
        kind, _ = status
        return {"confirmed": (t("status_confirmed"), "ok"), "changed": (t("status_changed"), "warn")}.get(
            kind, (t("status_open"), "warn"))

    async def guidelines(self, request: Request, viewer: Viewer) -> Response:
        title = t("guidelines_title")
        try:
            content = await self.content()
            statuses = await self.statuses(viewer, content.guidelines)
        except ContentUnavailable:
            return self.unavailable(viewer, GUIDELINES_PATH, title, "content_unavailable")
        except StoreDown:
            return self.unavailable(viewer, GUIDELINES_PATH, title, "catalog_unavailable")
        if not content.guidelines:
            return self.html(200, viewer, GUIDELINES_PATH, title, pages.paragraphs(t("content_empty")))
        rows = []
        for d in content.guidelines:
            text, cls = self.status_text(None if statuses is None else statuses.get(d.id))
            rows.append(f'<tr><td><a href="{link(GUIDELINE_PATH, {"id": d.id})}">{esc(d.title)}</a></td>'
                        f'<td class="{cls}">{esc(text)}</td></tr>')
        body = (f'<table class="list"><thead><tr><th scope="col">{esc(t("col_guideline"))}</th>'
                f'<th scope="col">{esc(t("guideline_status"))}</th></tr></thead><tbody>{"".join(rows)}</tbody></table>\n')
        return self.html(200, viewer, GUIDELINES_PATH, title, body)

    async def guideline(self, request: Request, viewer: Viewer) -> Response:
        try:
            content = await self.content()
        except ContentUnavailable:
            return self.unavailable(viewer, GUIDELINES_PATH, t("guidelines_title"), "content_unavailable")
        doc = content.guideline(request.query_params.get("id") or "")
        if doc is None:
            return self.html(404, viewer, GUIDELINES_PATH, t("guidelines_title"), pages.paragraphs(t("guideline_gone")))
        parts = [pages.paragraphs(t("guideline_version", version=doc.version[:12]), cls="meta"), self.md(doc)]
        if viewer.signed_in:
            try:
                status = (await self.statuses(viewer, (doc,)) or {}).get(doc.id, ("open", ""))
            except StoreDown:
                parts.append(pages.paragraphs(t("catalog_unavailable"), cls="warn"))
                return self.html(200, viewer, GUIDELINES_PATH, doc.title, "".join(parts))
            kind, when = status
            if kind == "confirmed":
                parts.append(pages.paragraphs(t("guideline_confirmed", when=_when(when)), cls="ok"))
            else:
                key = "guideline_changed" if kind == "changed" else "guideline_open"
                parts.append(pages.paragraphs(t(key, when=_when(when)), cls="warn"))
                payload = json.dumps({"id": doc.id, "version": doc.version})
                parts.append(pages.post_button(CONFIRM_PATH, payload, t("guideline_confirm"),
                                               GUIDELINE_PATH + "?" + urllib.parse.urlencode({"id": doc.id})))
        elif self.login is not None:
            parts.append(f'<p><a class="button" href="{esc(LOGIN_PATH)}">{esc(t("guideline_sign_in"))}</a></p>\n')
        else:
            parts.append(pages.paragraphs(t("guideline_no_sign_in"), cls="meta"))
        return self.html(200, viewer, GUIDELINES_PATH, doc.title, "".join(parts))

    async def faq(self, request: Request, viewer: Viewer) -> Response:
        title = t("faq_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return self.unavailable(viewer, FAQ_PATH, title, "content_unavailable")
        query = " ".join((request.query_params.get("q") or "").split())[:QUERY_MAX]
        terms = query.casefold().split()
        found = [d for d in content.faq if all(term in f"{d.title}\n{d.body}".casefold() for term in terms)]
        form = (f'<form class="search" method="get" action="{esc(FAQ_PATH)}" role="search">'
                f'<label>{esc(t("faq_search"))}<input type="search" name="q" value="{esc(query)}" maxlength="{QUERY_MAX}">'
                f'</label><button type="submit">{esc(t("faq_search_button"))}</button></form>\n')
        opened = " open" if terms else ""
        items = "".join(f"<details{opened} class=\"card\"><summary>{esc(d.title)}</summary>\n{self.md(d)}</details>\n"
                        for d in found)
        return self.html(200, viewer, FAQ_PATH, title, form + (items or pages.paragraphs(t("faq_none"))))

    async def news_entries(self, content: Content) -> list[dict]:
        """News from the index (new and updated artifacts) and the posts from the content repository, newest first.
        The index part is left out when the store is down."""
        entries: list[dict] = [{"date": d.date or "", "post": d} for d in content.news]
        try:
            rows = await self.store("news", NEWS_DAYS, NEWS_MAX)
        except StoreDown:
            rows = []
        for row in rows:  # type: ignore[attr-defined]
            if isinstance(row, dict):
                entries.append({"date": _when(row.get("at"))[:10], "at": _when(row.get("at")), "row": row})
        entries.sort(key=lambda e: e.get("at") or e["date"], reverse=True)
        return entries

    def item_link(self, row: Mapping[str, object]) -> str:
        return link(ITEM_PATH, {"repo": row.get("repo") or "", "kind": row.get("kind") or "", "path": row.get("path") or ""})

    def news_card(self, entry: dict, short: bool = False) -> str:
        if "post" in entry:
            doc: Doc = entry["post"]
            text = "" if short else self.md(doc)
            return (f'<article class="card"><h3>{esc(doc.title)}</h3><p class="meta">{esc(t("news_post"))}, '
                    f"{esc(doc.date or '')}</p>\n{text}</article>\n")
        row = entry["row"]
        clean = results.sanitize_hit(row)
        label = t("news_new" if row.get("event") == "new" else "news_updated", kind=_kind(clean["kind"]))
        summary = "" if short or not clean["summary"] else f"<p>{esc(clean['summary'])}</p>"
        return (f'<article class="card"><h3><a href="{self.item_link(row)}">{esc(clean["name"])}</a></h3>'
                f'<p class="meta">{esc(label)}, {esc(entry.get("at") or entry["date"])}</p>{summary}</article>\n')

    async def news(self, request: Request, viewer: Viewer) -> Response:
        title = t("news_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return self.unavailable(viewer, NEWS_PATH, title, "content_unavailable")
        entries = await self.news_entries(content)
        body = "".join(self.news_card(e) for e in entries) or pages.paragraphs(t("news_none", days=NEWS_DAYS))
        return self.html(200, viewer, NEWS_PATH, title, body)

    async def catalog(self, request: Request, viewer: Viewer) -> Response:
        title = t("catalog_title")
        query = " ".join((request.query_params.get("q") or "").split())[:QUERY_MAX]
        kind = request.query_params.get("kind") or ""
        kind = kind if kind in KINDS else ""
        raw_page = request.query_params.get("page") or "1"
        number = int(raw_page) if raw_page.isascii() and raw_page.isdigit() and 0 < len(raw_page) < 5 else 1
        number = max(1, min(number, SEARCH_PAGES if query else BROWSE_PAGES))
        kinds = [kind] if kind else None
        options = "".join(f'<option value="{esc(k)}"{" selected" if k == kind else ""}>{esc(_kind(k))}</option>'
                          for k in KINDS)
        form = (f'<form class="search" method="get" action="{esc(CATALOG_PATH)}" role="search">'
                f'<label>{esc(t("catalog_search"))}<input type="search" name="q" value="{esc(query)}" '
                f'maxlength="{QUERY_MAX}"></label>'
                f'<label>{esc(t("catalog_kind"))}<select name="kind"><option value="">{esc(t("catalog_all_kinds"))}'
                f'</option>{options}</select></label><button type="submit">{esc(t("catalog_button"))}</button></form>\n')
        try:
            if query:
                if self._search_gate is None:
                    self._search_gate = anyio.Semaphore(SEARCHES_AT_ONCE)
                with anyio.move_on_after(SEARCH_WAIT_SECONDS) as waiting:
                    await self._search_gate.acquire()
                if waiting.cancelled_caught:
                    log.info("portal: a search waited %s seconds for its turn; answered 429", SEARCH_WAIT_SECONDS)
                    return self.html(429, viewer, CATALOG_PATH, title, form + pages.paragraphs(t("catalog_busy")),
                                     {"Retry-After": "5"})
                try:
                    found = await self.store("find", query, number * PAGE_SIZE + 1, kinds)
                finally:
                    self._search_gate.release()
            else:
                found = await self.store("browse", kinds, (number - 1) * PAGE_SIZE, PAGE_SIZE + 1)
        except StoreDown:
            return self.html(503, viewer, CATALOG_PATH, title, form + pages.paragraphs(t("catalog_unavailable")))
        hits = list(found)  # type: ignore[call-overload]
        if query:
            more = len(hits) > number * PAGE_SIZE and number < SEARCH_PAGES
            hits = hits[(number - 1) * PAGE_SIZE: number * PAGE_SIZE]
        else:
            more = len(hits) > PAGE_SIZE and number < BROWSE_PAGES
            hits = hits[:PAGE_SIZE]
        cards = []
        for raw in hits:
            h = results.sanitize_hit(raw)
            owners = ", ".join(h["owners"]) or t("item_owners_unknown")
            repo = f'<a href="{esc(h["web_url"])}" rel="nofollow noopener noreferrer">{esc(h["repo"])}</a>' \
                if h["web_url"] else esc(h["repo"])
            cards.append(f'<article class="card"><h3><a href="{self.item_link(raw)}">{esc(h["name"])}</a> '
                         f'<span class="kind">{esc(_kind(h["kind"]))}</span></h3>'
                         + (f"<p>{esc(h['summary'])}</p>" if h["summary"] else "")
                         + f'<p class="meta">{esc(t("item_owners"))}: {esc(owners)}. {esc(t("item_repository"))}: {repo}</p>'
                         "</article>\n")
        body = [form, f"<h2>{esc(t('catalog_results'))}</h2>\n" if query else ""]
        body.append("".join(cards) or pages.paragraphs(t("catalog_none")))
        pager = []
        params = {k: v for k, v in (("q", query), ("kind", kind)) if v}
        if number > 1:
            pager.append(f'<a href="{link(CATALOG_PATH, {**params, "page": number - 1})}" rel="prev">'
                         f'{esc(t("catalog_previous"))}</a>')
        if more:
            pager.append(f'<a href="{link(CATALOG_PATH, {**params, "page": number + 1})}" rel="next">'
                         f'{esc(t("catalog_next"))}</a>')
        if pager:
            body.append(f'<nav class="pager" aria-label="{esc(t("catalog_pages"))}">{"".join(pager)}'
                        f'<span class="meta">{esc(t("catalog_page", page=number))}</span></nav>\n')
        return self.html(200, viewer, CATALOG_PATH, title, "".join(body))

    def shared_key(self) -> str | None:
        """The index key of the shared skills repository (host/owner/name, lower case), or None without sharing."""
        if self.share_target is None:
            return None
        return f"{urllib.parse.urlparse(self.share_target.base_url).netloc}/{self.share_target.repo}".lower()

    async def item(self, request: Request, viewer: Viewer) -> Response:
        title = t("catalog_title")
        repo, kind, path = (request.query_params.get(k) or "" for k in ("repo", "kind", "path"))
        if kind not in KINDS or not repo or not path or len(repo) > KEY_MAX or len(path) > KEY_MAX:
            return self.html(404, viewer, CATALOG_PATH, title, pages.paragraphs(t("item_gone")))
        try:
            row = await self.store("artifact", repo, kind, path)
        except StoreDown:
            return self.html(503, viewer, CATALOG_PATH, title, pages.paragraphs(t("catalog_unavailable")))
        if not isinstance(row, dict):
            return self.html(404, viewer, CATALOG_PATH, title, pages.paragraphs(t("item_gone")))
        h = results.sanitize_hit(row)
        rows = [(t("item_kind"), esc(_kind(h["kind"])))]
        if h["summary"]:
            rows.append((t("item_summary"), esc(h["summary"])))
        rows.append((t("item_owners"), esc(", ".join(h["owners"]) or t("item_owners_unknown"))))
        if h["version"]:
            rows.append((t("item_version"), esc(h["version"])))
        rows.append((t("item_repository"), esc(h["repo"])))
        rows.append((t("item_path"), f"<code>{esc(h['path'])}</code>"))
        if h["web_url"]:
            rows.append(("", f'<a href="{esc(h["web_url"])}" rel="nofollow noopener noreferrer">{esc(t("item_open"))}</a>'))
        parts = [pages.definition_list(rows)]
        if kind in ("skill", "mcp") and self.shared is not None and str(row.get("repo") or "").lower() == self.shared_key():
            parts.append(f"<h2>{esc(t('item_text'))}</h2>\n")
            name = posixpath.basename(str(row.get("path") or "").rstrip("/"))
            found = await run_in_threadpool(self.shared.get, kind, name, str(row.get("commit_sha") or ""))
            if found is None:
                parts.append(pages.paragraphs(t("item_text_unavailable"), cls="warn"))
            else:
                text, html = found
                parts.append(pages.paragraphs(t("item_text_note"), cls="meta"))
                parts.append(f'<div class="md">{html}</div>\n')
                parts.append(f'<details><summary>{esc(t("item_text_exact"))}</summary>'
                             f'<pre class="exact">{esc(text)}</pre></details>\n')
        return self.html(200, viewer, CATALOG_PATH, h["name"] or title, "".join(parts))

    # ---------- changes ----------
    def page_refusal(self, request: Request) -> JSONResponse | None:
        """403 unless the one Origin header is the public URL, 415 unless the body says it is JSON (the admin page's
        rule): a form or link on another site cannot use the cookie, even where SameSite does not hold."""
        if _single(request, "origin") != self.cfg.public_url:
            return JSONResponse({"error": "this request must come from the portal"}, 403, headers=JSON_HEADERS)
        content_type = (_single(request, "content-type") or "").partition(";")[0].strip().lower()
        if content_type != "application/json":
            return JSONResponse({"error": "Content-Type must be application/json"}, 415, headers=JSON_HEADERS)
        return None

    @staticmethod
    async def small_json(request: Request) -> object:
        """The JSON body of at most BODY_MAX bytes, or None."""
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > BODY_MAX:
                return None
        try:
            return json.loads(body) if body else {}
        except (ValueError, RecursionError):
            return None

    async def confirm(self, request: Request, viewer: Viewer) -> Response:
        refusal = self.page_refusal(request)
        if refusal is not None:
            return refusal
        body = await self.small_json(request)
        if not isinstance(body, dict) or set(body) != {"id", "version"} or not all(
                isinstance(body[k], str) for k in ("id", "version")):
            return JSONResponse({"error": 'send {"id": ..., "version": ...}'}, 400, headers=JSON_HEADERS)
        try:
            content = await self.content()
        except ContentUnavailable:
            return JSONResponse({"error": t("content_unavailable")}, 503, headers=JSON_HEADERS)
        doc = content.guideline(body["id"])
        if doc is None:
            return JSONResponse({"error": t("guideline_gone")}, 404, headers=JSON_HEADERS)
        if body["version"] != doc.version:
            return JSONResponse({"error": t("guideline_changed_now")}, 409, headers=JSON_HEADERS)
        try:
            at = await self.store("confirm_guideline", self.issuer, viewer.sub, viewer.name, doc.id, doc.version)
        except StoreDown:
            return JSONResponse({"error": t("catalog_unavailable")}, 503, headers=JSON_HEADERS)
        log.info("portal: guideline confirmed: guideline=%s version=%s", doc.id, doc.version[:12])
        return JSONResponse({"ok": True, "at": at}, headers=JSON_HEADERS)

    async def sign_in(self, request: Request, viewer: Viewer) -> Response:
        login = self.login
        assert login is not None  # the route exists only with sign-in
        back = return_target(request.query_params.get(NEXT))
        try:
            started = await run_in_threadpool(login.start, "portal", back)
        except oidc_mod.OidcError as e:
            log.warning("oidc: sign-in could not start: %s", e)
            return PlainTextResponse(f"{t('sign_in_failed')}\n", status_code=503, headers=SIGN_IN_HEADERS)
        response = RedirectResponse(started.url, status_code=302, headers=SIGN_IN_HEADERS)
        response.set_cookie(login.login_cookie, started.cookie, max_age=oidc_mod.LOGIN_SECONDS, path="/",
                            secure=login.config.secure, httponly=True, samesite="lax")
        return response

    async def sign_out(self, request: Request, viewer: Viewer) -> Response:
        login = self.login
        assert login is not None
        refusal = self.page_refusal(request)
        if refusal is not None:
            return refusal
        if viewer.signed_in:
            log.info("oidc: signed out: %s=%s via=portal", viewer.role, viewer.sub)
        response = Response(status_code=204, headers=JSON_HEADERS)
        secure = login.config.secure
        response.delete_cookie(login.member_cookie, path="/", secure=secure, httponly=True, samesite="lax")
        response.delete_cookie(login.session_cookie, path="/", secure=secure, httponly=True, samesite="strict")
        return response

    # ---------- administrators ----------
    async def confirmations(self, request: Request, viewer: Viewer) -> Response:
        title = t("confirmations_title")
        try:
            rows = await self.store("confirmations", CONFIRMATIONS_MAX)
        except StoreDown:
            return self.html(503, viewer, CONFIRMATIONS_PATH, title, pages.paragraphs(t("catalog_unavailable")))
        body = pages.paragraphs(t("confirmations_intro"))
        body += f'<p><a href="{esc(EXPORT_PATH)}">{esc(t("confirmations_export"))}</a></p>\n'
        if not rows:
            body += pages.paragraphs(t("confirmations_none"))
        else:
            cells = [(r["guideline"], r["version"][:12], r["name"], r["subject"], _when(r["at"]))  # type: ignore[index]
                     for r in rows]  # type: ignore[attr-defined]
            body += pages.table([t("col_guideline"), t("col_version"), t("col_name"), t("col_subject"), t("col_when")],
                                cells, t("confirmations_title"))
        return self.html(200, viewer, CONFIRMATIONS_PATH, title, body)

    async def export(self, request: Request, viewer: Viewer) -> Response:
        try:
            rows = await self.store("confirmations", CONFIRMATIONS_MAX)
        except StoreDown:
            return JSONResponse({"error": t("catalog_unavailable")}, 503, headers=JSON_HEADERS)
        who = viewer.sub if viewer.role == "admin" else request.scope.get(self.agent_key)
        log.info("portal: confirmations exported by %s (%d rows)", who, len(rows))  # type: ignore[arg-type]
        return JSONResponse({"confirmations": rows}, headers={
            **JSON_HEADERS, "Content-Disposition": 'attachment; filename="guideline-confirmations.json"'})
