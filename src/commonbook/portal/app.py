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

A request with a session cookie that changes something (confirm, sign out) needs exactly one Origin header equal to
COMMONBOOK_PUBLIC_URL, and a body that is JSON (a script) or an HTML form (application/x-www-form-urlencoded, the
pages themselves, which work without a script); a Sec-Fetch-Site header, when the browser sends one, must say
same-origin. A form on another site carries that site's Origin (or "null"), so it is refused whatever SameSite does.
The pages send Referrer-Policy: same-origin: with no-referrer a browser sends "Origin: null" even on a same-origin form
post (Fetch Standard, "serializing a request origin"). Searches by people are not logged.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import posixpath
import re
import threading
import time
import urllib.parse
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import anyio
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from .. import confirmations as shared_confirmations
from ..confirmations import summarize_confirmations
from ..confirmations import csv_cell as _csv_cell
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
from .pages import Viewer, chip, esc, fmt, icon, link, when
from .text import plural, t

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
SIGNED_OUT_PATH = PREFIX + "/signed-out"
ADMIN_PATH = PREFIX + "/admin"
CONFIRMATIONS_PATH = PREFIX + "/admin/confirmations"
EXPORT_PATH = PREFIX + "/admin/confirmations.json"
CSV_PATH = PREFIX + "/admin/confirmations.csv"
ADMIN_PAGE_PATH = "/admin"  # the server's own admin page (mcp/admin_page.py), when it has one
HELP_ID = "help"  # the FAQ's "Still stuck?" block, where the footer's "Get help" goes
# Every path the portal may serve: BearerAuth lets them through without a token, and the portal checks them itself.
ROUTE_PATHS = frozenset({HOME_PATH, START_PATH, CONNECT_PATH, GUIDELINES_PATH, GUIDELINE_PATH, CONFIRM_PATH, FAQ_PATH,
                         NEWS_PATH, CATALOG_PATH, ITEM_PATH, LOGIN_PATH, LOGOUT_PATH, SIGNED_OUT_PATH, ADMIN_PATH,
                         CONFIRMATIONS_PATH, EXPORT_PATH, CSV_PATH})
# The pages a sign-in may return to (return_target): the ones a person reads, never sign-in, sign-out, a change or the
# export. NEXT is the parameter of /portal/login that names it.
RETURN_PATHS = frozenset({HOME_PATH, START_PATH, CONNECT_PATH, GUIDELINES_PATH, GUIDELINE_PATH, FAQ_PATH, NEWS_PATH,
                          CATALOG_PATH, ITEM_PATH, ADMIN_PATH, CONFIRMATIONS_PATH})
NEXT = "next"
SKIPPED_SHOWN = 50  # left-out content files the administration page names; the log has them all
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
# (path, text key, icon). The names follow the UX review: what a person comes for, not how the portal is built.
# No "Home": the brand in the header links to the front page (and is marked as the current page there).
NAV = ((START_PATH, "nav_start", "compass"), (CONNECT_PATH, "nav_connect", "plug"),
       (GUIDELINES_PATH, "nav_guidelines", "shield"), (FAQ_PATH, "nav_faq", "question"),
       (NEWS_PATH, "nav_news", "news"), (CATALOG_PATH, "nav_catalog", "search"))
ADMIN_NAV = ((ADMIN_PATH, "nav_admin", "key"),)


def admin_page_nav() -> str:
    """The portal's menu for the server's own admin page (/admin), which counts as a page under Administration."""
    return pages.nav_html(NAV + ADMIN_NAV, ADMIN_PATH + ADMIN_PAGE_PATH)


PAGE_SIZE = 20
SEARCH_PAGES = 5  # a search shows at most this many pages: it is a ranking, not a list
BROWSE_PAGES = 500
QUERY_MAX = 300
KEY_MAX = 1000  # repo and path of an item link
NEWS_DAYS = 30
NEWS_MAX = 50
HOME_NEWS = 3
BODY_MAX = 1024  # bytes of a confirm or sign-out request
CONFIRMATIONS_MAX = shared_confirmations.ROWS_MAX  # the same limit as the admin page's (confirmations.py)
FAQ_TOC = 8  # more questions than this: a list of them at the top, grouped by topic
JSON_TYPE, FORM_TYPE = "application/json", "application/x-www-form-urlencoded"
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
                "Referrer-Policy": "same-origin", "Cache-Control": "no-store", "X-Frame-Options": "DENY"}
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


def titled(status: int, title: str) -> str:
    """The document title of a page: what it is, after "Not found: " or "Unavailable: " on a 404 or a 503."""
    prefix = {404: "title_not_found", 503: "title_unavailable"}.get(status)
    return f"{t(prefix)}: {title}" if prefix else title


def standalone(status: int, title: str, body: str, sign_in: str | None = None,
               extra: Mapping[str, str] | None = None) -> Response:
    """A page without navigation or search, for someone who is not (or no longer) signed in: a refused sign-in, a
    sign-in that could not start, the signed-out page. `body` is HTML built here and holds the h1."""
    chrome = pages.Chrome(Viewer("anonymous"), sign_in, NAV, ADMIN_NAV, LOGOUT_PATH, HOME_PATH, CATALOG_PATH,
                          FAQ_PATH + "#" + HELP_ID, bare=True)
    return Response(pages.page(chrome, "", titled(status, title), body), status_code=status,
                    media_type="text/html; charset=utf-8",
                    headers={**PAGE_HEADERS, **(extra or {})})


def cannot_check(back: str) -> Response:
    """The 503 page for someone whose session or sign-in cannot be checked because the database is down: nothing of
    the portal's content, and a link to the page they wanted (`back`, as return_target allows it)."""
    action = f'<a class="btn" href="{esc(return_target(back))}">{esc(t("try_again"))}</a>'
    title = t("cannot_check_title")
    return standalone(503, title, pages.state("alert", title, [t("cannot_check")], action, err=True),
                      extra=accounts_mod.RETRY_AFTER)


def member_via(cfg: PortalConfig, login: oidc_mod.OidcLogin, done: oidc_mod.Finished,
               accounts: accounts_mod.Accounts | None) -> str | None:
    """Why someone who is not an administrator may use the portal (one of oidc.MEMBER_VIAS), or None. Everyone the
    provider signs in without member groups; with them, a member of one, or a person given the "member" role on the
    admin page (people and person_roles, accounts.py). Runs in a worker thread; accounts.CannotCheck when
    the role cannot be read."""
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
        raise accounts_mod.CannotCheck() from None
    return "role" if MEMBER_ROLE in roles else None


def after_sign_in(cfg: PortalConfig, login: oidc_mod.OidcLogin, done: oidc_mod.Finished,
                  accounts: accounts_mod.Accounts | None = None) -> Response | None:
    """The callback's answer for a sign-in started at /portal/login; None for any other (the admin flow, unchanged).
    Runs in a worker thread, after accounts.after_sign_in recorded the person and gave a role administrator a
    session. An administrator gets the administrator's session, someone else a member session when member_via() lets
    them in. Either way the browser goes back to the page that asked for the sign-in (return_target), or to the
    front page: never to an address outside the portal.

    When the database did not take the sign-in, the next page could not find the person and would send them straight
    back to the sign-in, again and again. So nobody is redirected then: a member gets no session (CannotCheck), an
    administrator by group or e-mail address gets theirs with the page of cannot_check()."""
    if done.to != "portal":
        return None
    secure = login.config.secure
    if done.session is not None and done.cookie is not None:
        log.info("oidc: signed in: admin=%s via=oidc (%s) to=portal", done.sub, done.via)
        response: Response = (RedirectResponse(return_target(done.back), status_code=303, headers=SIGN_IN_HEADERS)
                              if done.recorded else cannot_check(done.back))
        response.set_cookie(login.session_cookie, done.cookie, max_age=login.config.session_seconds, path="/",
                            secure=secure, httponly=True, samesite="strict")
        if not done.recorded:
            login.uncount(done.sub)
            return response
        # And a member cookie: a browser leaves the Strict one off when a link from mail or chat opens the portal,
        # and the administrator then still reads it signed in, as a member.
        # As a member in their own right when they are one; otherwise by what makes them an administrator, so the
        # member cookie ends with the administrator role (member_holds).
        try:
            member_by = member_via(cfg, login, done, accounts)
        except accounts_mod.CannotCheck:
            member_by = None
        via = member_by or ("admin-role" if done.via == "role" else "admin")
        _, member = login.member_session(done.sub, done.name, via)
        response.set_cookie(login.member_cookie, member, max_age=login.config.session_seconds, path="/",
                            secure=secure, httponly=True, samesite="lax")
        return response
    if not done.recorded:
        raise accounts_mod.CannotCheck()
    via = member_via(cfg, login, done, accounts)
    if via is None:
        log.info("oidc: sign-in refused: sub=%s is not a portal member", done.sub)
        response = standalone(403, t("not_a_member_title"),
                              pages.state("lock", t("not_a_member_title"), [t("not_a_member")]))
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


def _kind(kind: object, form: str = "kind") -> str:
    """The name of a kind of artifact: form "kind" ("Skill"), "kinds" ("Skills") or "kind_lc" ("skill")."""
    return t(f"{form}_{kind}") if kind in KINDS else str(kind)


def _content_type(request: Request) -> str:
    return (_single(request, "content-type") or "").partition(";")[0].strip().lower()


def _initials(owner: str) -> str:
    """Two letters for an owner's badge: "@team-search" gives "TS"; a decoration, hidden from screen readers."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in owner).split() if w]
    return "".join(w[0] for w in words[:2]).upper() or "?"


_SHA = re.compile(r"[0-9a-f]{40,64}")


def _revision_text(revision: str) -> str:
    return t("content_revision_commit", commit=revision[:12]) if _SHA.fullmatch(revision) else t("content_revision_files")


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
        self.floor = results.find_min_sim()  # the floor of find_existing

    # (path, methods, what it needs, handler). Every route of the portal is here, and only here.
    @property
    def routes(self) -> list[tuple[str, list[str], str, Callable[[Request, Viewer], Awaitable[Response]]]]:
        found = [
            (HOME_PATH, ["GET"], READ, self.home), (START_PATH, ["GET"], READ, self.start),
            (CONNECT_PATH, ["GET"], READ, self.connect), (GUIDELINES_PATH, ["GET"], READ, self.guidelines),
            (GUIDELINE_PATH, ["GET"], READ, self.guideline), (CONFIRM_PATH, ["POST"], SIGNED, self.confirm),
            (FAQ_PATH, ["GET"], READ, self.faq), (NEWS_PATH, ["GET"], READ, self.news),
            (CATALOG_PATH, ["GET"], READ, self.catalog), (ITEM_PATH, ["GET"], READ, self.item),
            (ADMIN_PATH, ["GET"], ADMIN, self.admin), (CONFIRMATIONS_PATH, ["GET"], ADMIN, self.confirmations),
            (EXPORT_PATH, ["GET"], EXPORT, self.export), (CSV_PATH, ["GET"], EXPORT, self.export_csv),
        ]
        if self.login is not None:
            found += [(LOGIN_PATH, ["GET"], OPEN, self.sign_in), (LOGOUT_PATH, ["POST"], OPEN, self.sign_out),
                      (SIGNED_OUT_PATH, ["GET"], OPEN, self.signed_out)]
        return found

    def add_to(self, server) -> None:  # type: ignore[no-untyped-def]  # an MCPServer; typed loosely to keep the import out
        for path, methods, needs, handler in self.routes:
            server.custom_route(path, methods=methods, include_in_schema=False)(self._guarded(needs, handler))

    def _guarded(self, needs: str, handler: Callable[[Request, Viewer], Awaitable[Response]]):  # type: ignore[no-untyped-def]
        async def endpoint(request: Request) -> Response:
            unchecked = bool(request.scope.get(accounts_mod.UNCHECKED_KEY))  # an agent's token (BearerAuth)
            try:
                viewer = await self.viewer(request)
            except accounts_mod.CannotCheck:  # nobody, until the database can say who this still is
                viewer, unchecked = Viewer("anonymous"), True
            refusal = await self.refusal(request, needs, viewer)
            if refusal is None:
                return await handler(request, viewer)
            if not unchecked:
                return refusal
            if needs == EXPORT or not (_wants_page(request) or _content_type(request) == FORM_TYPE):
                return accounts_mod.cannot_check()
            return cannot_check(self.referer_target(request) if request.method == "POST" else self.own_target(request))
        return endpoint

    # ---------- who ----------
    async def viewer(self, request: Request) -> Viewer:
        """Who opens this page; accounts.CannotCheck for a session that rests on what the database cannot say now."""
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
        session (accounts.session_holds), from the same copy of the database (at most accounts.CACHE_SECONDS old;
        accounts.CannotCheck when that copy cannot tell). A removed person is out; "role" needs the member
        role, "admin-role" the administrator role, "everyone" a portal without member groups and "group" one with
        them. Group membership itself is only known at sign-in: a person taken out of a member group (or an
        administrator group, for "admin") keeps reading until the cookie expires, COMMONBOOK_OIDC_SESSION_SECONDS,
        as an administrator by group keeps the admin page."""
        if self.accounts is None:  # no people records to check against (a server built without accounts)
            return True
        groups = bool(self.cfg.member_groups)
        if {"everyone": groups, "group": not groups}.get(session.via, False):
            return False  # the server's settings changed since: nothing to ask the database
        return await self.accounts.person_allowed(session.sub, lambda member, admin: {
            "everyone": True, "group": True, "role": member, "admin": True, "admin-role": admin}.get(session.via, False))

    @staticmethod
    def own_target(request: Request) -> str:
        """This page with its query, as return_target allows it."""
        return return_target(request.url.path + ("?" + request.url.query if request.url.query else ""))

    def sign_in_href(self, request: Request) -> str:
        """The sign-in, and back to this page after it (plain /portal/login from the front page)."""
        wanted = self.own_target(request)
        return LOGIN_PATH if wanted == HOME_PATH else LOGIN_PATH + "?" + urllib.parse.urlencode({NEXT: wanted})

    def referer_target(self, request: Request) -> str:
        """The portal page a form was sent from (its Referer, same origin only), as return_target allows it."""
        referer = _single(request, "referer") or ""
        if not referer.startswith(self.cfg.public_url + "/"):
            return HOME_PATH
        parts = urllib.parse.urlsplit(referer)
        return return_target(parts.path + ("?" + parts.query if parts.query else ""))

    async def refusal(self, request: Request, needs: str, viewer: Viewer) -> Response | None:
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
            if self.login is not None and not token and _content_type(request) == FORM_TYPE:
                # A form of a page whose session ended: to the sign-in, and back to that page. Nothing is changed.
                location = LOGIN_PATH + "?" + urllib.parse.urlencode({NEXT: self.referer_target(request)})
                return RedirectResponse(location, status_code=303, headers=SIGN_IN_HEADERS)
            return JSONResponse({"error": t("confirm_needs_session")}, 401, headers=JSON_HEADERS)
        if needs == ADMIN and viewer.signed_in:
            # An administrator can end up here: the browser leaves their Strict cookie off a request that another site
            # started (a link in web mail or chat, the return from the provider), but not off a link on this page.
            elsewhere = request.headers.get("sec-fetch-site") == "cross-site"
            links = [(self.sign_in_href(request), "forbidden_sign_in"), (HOME_PATH, "go_home")]
            if elsewhere:
                links.insert(0, (self.own_target(request), "forbidden_open_again"))
            action = " ".join(f'<a class="btn{" soft" if i else ""}" href="{esc(href)}">{esc(t(key))}</a>'
                              for i, (href, key) in enumerate(links))
            return await self.render(request, 403, viewer, "", t("forbidden_title"), pages.state(
                "lock", t("forbidden_title"),
                [t("forbidden"), t("forbidden_from_elsewhere" if elsewhere else "forbidden_admin")], action))
        if self.login is not None and not token and _wants_page(request):
            # A person who opened a link: to the sign-in, and back to this page after it.
            location = LOGIN_PATH + "?" + urllib.parse.urlencode({NEXT: self.own_target(request)})
            return RedirectResponse(location, status_code=303, headers=SIGN_IN_HEADERS)
        message = t("sign_in_needed") if self.login is not None else t("sign_in_unavailable")
        action = (f'<a class="btn" href="{esc(self.sign_in_href(request))}">{esc(t("sign_in_button"))}</a>'
                  if self.login is not None else "")
        return await self.render(request, 401, viewer, "", t("sign_in_title"),
                                 pages.state("lock", t("sign_in_title"),
                                             [message] + ([t("sign_in_how")] if self.login is not None else []),
                                             action), bare=True)

    # ---------- helpers ----------
    async def render(self, request: Request, status: int, viewer: Viewer, current: str, title: str, body: str,
                     extra: Mapping[str, str] | None = None, search: bool = True, bare: bool = False,
                     waiting: int | None = None) -> Response:
        """A whole page. `waiting`, the guidelines the viewer still has to confirm (the count on Guidelines in the
        navigation), is looked up when the caller does not know it."""
        if waiting is None:
            waiting = await self.waiting(viewer) if viewer.signed_in and not bare else 0
        chrome = pages.Chrome(viewer, self.sign_in_href(request) if self.login is not None else None, NAV, ADMIN_NAV,
                              LOGOUT_PATH, HOME_PATH, CATALOG_PATH, FAQ_PATH + "#" + HELP_ID, waiting, bare)
        return Response(pages.page(chrome, current, titled(status, title), body, search), status_code=status,
                        media_type="text/html; charset=utf-8", headers={**PAGE_HEADERS, **(extra or {})})

    async def waiting(self, viewer: Viewer) -> int:
        """How many guidelines the viewer has not confirmed in their current version; 0 when that cannot be read."""
        try:
            content = await self.content()
            statuses = await self.statuses(viewer, content.guidelines) or {}
        except (ContentUnavailable, StoreDown):
            return 0
        return sum(1 for d in content.guidelines if statuses.get(d.id, ("open", ""))[0] != "confirmed")

    async def content(self) -> Content:
        return await run_in_threadpool(self.cache.get)

    async def unavailable(self, request: Request, viewer: Viewer, current: str, key: str, status: int = 503) -> Response:
        title = t("catalog_unavailable_title") if key == "catalog_unavailable" else t("content_unavailable_title")
        body = pages.state("alert", title, [t(key)], err=True)
        return await self.render(request, status, viewer, current, title, body, waiting=0)

    async def empty(self, request: Request, viewer: Viewer, current: str, title: str, folder: str, lede: str = "") -> Response:
        """A page whose folder of the content repository has no files yet."""
        lines = [t("content_empty")] + ([t("content_empty_admin", folder=folder)] if viewer.role == "admin" else [])
        body = pages.pagehead(title, lede) + pages.state("inbox", t("content_empty"), lines[1:], level=2)
        return await self.render(request, 200, viewer, current, title, body)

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
            if method == "find":  # the search agents get, with its floor, plus names that look like the query
                query, k, kinds = args
                return results.find_shown(store, query, k, self.floor, kinds)  # type: ignore[arg-type]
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
    def md(doc: Doc, cls: str = "md", tag: str = "div") -> str:
        """A text's HTML, made when the content was read (content.parse), with its language when it has its own."""
        lang = f' lang="{esc(doc.lang)}"' if doc.lang else ""
        return f'<{tag} class="{cls}"{lang}>{doc.html}</{tag}>\n'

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

    def status_chip(self, status: tuple[str, str] | None) -> str:
        """A guideline's status for the viewer, as a chip: text and icon, never colour alone. Nothing for an anonymous
        viewer where there is no sign-in."""
        if status is None:
            return chip(t("status_anonymous"), "line", "lock") if self.login is not None else ""
        kind, at = status
        if kind == "confirmed":
            return f'<span class="chip ok">{icon("check")}{fmt("status_confirmed_on", {"date": when(at, short=True)})}</span>'
        if kind == "changed":
            return chip(t("status_changed"), "sun", "alert")
        return chip(t("status_open"), "sun", "clock")

    @staticmethod
    def version_line(doc: Doc) -> str:
        if doc.updated:
            # The date is what a reader needs; the version code is for administrators (confirmations page).
            return f'<p class="version">{icon("clock")}<span>{fmt("guideline_version_dated", {"date": when(doc.updated)})}</span></p>\n'
        return f'<p class="version">{icon("clock")}<span>{esc(t("guideline_version_code", code=doc.version[:12]))}</span></p>\n'

    # ---------- the front page ----------
    async def home(self, request: Request, viewer: Viewer) -> Response:
        title = t("home_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return await self.unavailable(request, viewer, HOME_PATH, "content_unavailable")
        if content.home and content.home.title != content.home.id:
            title = content.home.title
        statuses: dict[str, tuple[str, str]] | None = None  # None: anonymous, or the store is down
        if viewer.signed_in:
            try:
                statuses = await self.statuses(viewer, content.guidelines) if content.guidelines else {}
            except StoreDown:
                pass
        waiting = [d for d in content.guidelines if statuses is not None and statuses[d.id][0] != "confirmed"]
        lede = self.md(content.home, "lede md") if content.home else pages.paragraphs(t("home_lead"), cls="lede")
        parts = [f'<div class="hero"><div class="intro"><h1>{esc(title)}</h1>{lede}'
                 f'<search class="find"><form method="get" action="{esc(CATALOG_PATH)}">'
                 f'<label for="home-q">{esc(t("home_search_label"))}</label><div class="bigsearch">{icon("search")}'
                 f'<input type="search" id="home-q" name="q" maxlength="{QUERY_MAX}">'
                 f'<button class="btn" type="submit">{esc(t("catalog_button"))}</button></div></form></search></div>\n']
        if content.onboarding:
            parts.append(self.week(content, statuses))
        parts.append("</div>\n")
        doors = (("door_start", START_PATH, "compass", {"count": len(content.onboarding)}),
                 ("door_guidelines", GUIDELINES_PATH, "shield", {}), ("door_connect", CONNECT_PATH, "plug", {}),
                 ("door_catalog", CATALOG_PATH, "search", {}))
        parts.append(f'<h2 class="ask">{esc(t("home_ask"))}</h2>\n<ul class="doors">')
        for key, path, ico, values in doors:
            parts.append(f'<li class="door"><span class="ill">{icon(ico)}</span><h3><a href="{esc(path)}">'
                         f'{esc(t(key))}</a></h3><p>{esc(t(key + "_text", **values))}</p>'
                         f'<p class="go">{esc(t(key + "_go"))}</p></li>')
        parts.append("</ul>\n")
        if viewer.signed_in and content.guidelines:
            if statuses is None:
                parts.append(f'<section class="band"><p>{icon("alert")}{esc(t("home_confirm_unknown"))}</p></section>\n')
            elif waiting:
                first = link(GUIDELINE_PATH, {"id": waiting[0].id})
                parts.append(f'<section class="band sun" aria-labelledby="band-h"><h2 id="band-h">'
                             f'{esc(plural("home_to_confirm_count", len(waiting)))}</h2><ul>'
                             + "".join(f'<li><a href="{link(GUIDELINE_PATH, {"id": d.id})}">{esc(d.title)}</a></li>'
                                       for d in waiting)
                             + f'</ul><p><a class="btn" href="{first}">{esc(t("home_read_first", title=waiting[0].title))}</a></p>'
                             '</section>\n')
            else:
                parts.append(f'<section class="band"><p>{icon("check")}{esc(t("home_all_confirmed"))}</p></section>\n')
        elif not viewer.signed_in and self.login is not None and content.guidelines:
            parts.append(f'<section class="band"><p>{esc(t("home_sign_in_for_you"))} '
                         f'<a href="{esc(LOGIN_PATH)}">{esc(t("sign_in"))}</a></p></section>\n')
        latest = (await self.news_entries(content))[:HOME_NEWS]
        if latest:
            parts.append(f'<section aria-labelledby="news-h"><h2 id="news-h" class="sec">{esc(t("home_news"))}</h2>'
                         f'<ul class="feed">{"".join(self.news_item(e, short=True) for e in latest)}</ul>'
                         f'<p><a href="{esc(NEWS_PATH)}">{esc(t("home_all_news"))}</a></p></section>\n')
        return await self.render(request, 200, viewer, HOME_PATH, title, '<div class="home">' + "".join(parts) + "</div>",
                                 search=False, waiting=len(waiting) if viewer.signed_in else 0)

    def computed(self, doc: Doc, statuses: dict[str, tuple[str, str]] | None) -> str | None:
        """"done" or "todo" for a step the portal can check itself (check: guidelines), None for one the reader ticks."""
        if doc.check != "guidelines":
            return None
        done = statuses is not None and all(v[0] == "confirmed" for v in statuses.values())
        return "done" if done else "todo"

    def week(self, content: Content, statuses: dict[str, tuple[str, str]] | None) -> str:
        """The first-week trail on the front page; the script marks the steps ticked in this browser."""
        items = []
        for number, doc in enumerate(content.onboarding, 1):
            state = self.computed(doc, statuses)
            attrs = f' data-step="{esc(doc.id)}" data-title="{esc(doc.title)}"'
            attrs += f' data-computed="{state}"' if state else ""
            cls = ' class="done"' if state == "done" else ""
            items.append(f'<li{cls}{attrs}><a href="{link(START_PATH, fragment="step-" + doc.id)}">'
                         f'<span class="dot" aria-hidden="true"><span class="n">{number}</span>{icon("check")}</span>'
                         f'{esc(doc.title)}<span class="sr-only" data-said>'
                         f'{", " + esc(t("start_status_done")) if state == "done" else ""}</span></a></li>')
        progress = esc(t("home_week_progress", done="{done}", total="{total}"))
        return (f'<aside class="week" aria-labelledby="week-h"><h2 id="week-h">{esc(t("home_week"))}</h2>'
                f'<p class="meta" data-progress="{progress}" data-js hidden></p><ol class="trail">{"".join(items)}</ol>'
                f'<p><a href="{esc(START_PATH)}">{esc(t("home_week_go"))}</a></p></aside>\n')

    # ---------- start here ----------
    async def start(self, request: Request, viewer: Viewer) -> Response:
        title = t("start_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return await self.unavailable(request, viewer, START_PATH, "content_unavailable")
        if not content.onboarding:
            return await self.empty(request, viewer, START_PATH, title, "onboarding")
        statuses = None
        if viewer.signed_in and any(d.check for d in content.onboarding):
            try:
                statuses = await self.statuses(viewer, content.guidelines)
            except StoreDown:
                statuses = None
        steps = []
        for number, doc in enumerate(content.onboarding, 1):
            state = self.computed(doc, statuses)
            attrs = f' id="step-{esc(doc.id)}" data-step="{esc(doc.id)}" data-title="{esc(doc.title)}"'
            attrs += f' data-computed="{state}"' if state else ""
            cls = ' class="done"' if state == "done" else ""
            if state:
                status = chip(t("start_status_done" if state == "done" else "start_status_todo"),
                              "ok" if state == "done" else "sun")
                status = status.replace('<span class=', '<span data-state class=', 1)
            else:
                status = f'<span class="chip line" data-state data-js hidden>{esc(t("start_status_todo"))}</span>'
            here = f'<span class="chip" data-here hidden>{icon("path")}{esc(t("start_here"))}</span>'
            extra = ""
            if doc.check == "guidelines" and statuses is not None:
                done = sum(1 for v in statuses.values() if v[0] == "confirmed")
                extra = pages.paragraphs(t("start_guidelines_progress", done=done, total=len(statuses)), cls="meta")
            done_when = (f'<p class="donewhen">{icon("check")}{esc(t("start_done_when", text=doc.done))}</p>'
                         if doc.done else "")
            tick = ("" if state else f'<label class="did" data-js hidden><input type="checkbox" data-tick> '
                    f'{esc(t("start_mark_done"))}<span class="sr-only">: {esc(doc.title)}</span></label>')
            steps.append(f'<li{cls}{attrs}><span class="bead" aria-hidden="true"></span><div class="step card">'
                         f'<h2><span class="sr-only">{esc(t("start_step", number=number))}</span>{esc(doc.title)}</h2>'
                         f'<p class="tags">{status} {here}</p>{done_when}{extra}{self.md(doc)}{tick}</div></li>\n')
        progress = esc(t("start_progress", done="{done}", total="{total}"))
        lede = (pages.paragraphs(t("start_intro", count=len(content.onboarding)), cls="lede")
                + f'<p class="progress"><span class="chip" data-progress="{progress}" data-js hidden></span></p>'
                + f'<p class="meta" data-js hidden>{esc(t("start_saved_here"))}</p>')
        body = pages.pagehead(title, lede) + f'<ol class="path">\n{"".join(steps)}</ol>\n'
        return await self.render(request, 200, viewer, START_PATH, title, body)

    # ---------- connect ----------
    async def connect(self, request: Request, viewer: Viewer) -> Response:
        title = t("connect_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return await self.unavailable(request, viewer, CONNECT_PATH, "content_unavailable")
        token_help = next((d for d in content.faq if "token" in d.id), None)
        lede = pages.paragraphs(t("connect_intro"), cls="lede")
        if token_help is not None:
            lede += f'<p><a href="{link(FAQ_PATH, {"open": token_help.id}, "q-" + token_help.id)}">{esc(t("connect_token_link"))}</a></p>'
        body = [pages.pagehead(title, lede),
                f'<div class="copyrow"><label for="mcp-url">{esc(t("connect_server"))}</label>'
                f'<input id="mcp-url" type="text" class="mono" readonly value="{esc(self.cfg.mcp_url)}" '
                f'data-copy="{esc(t("copy_address"))}"></div>\n']
        if content.connect:
            body.append(f'<nav class="choose" aria-labelledby="choose-h"><h2 id="choose-h">{esc(t("connect_choose"))}'
                        "</h2><ul>" + "".join(f'<li><a class="chip line" href="#tool-{esc(d.id)}">{icon("plug")}'
                                              f"{esc(d.title)}</a></li>" for d in content.connect) + "</ul></nav>\n")
            body += [f'<section class="tool card" id="tool-{esc(d.id)}" aria-labelledby="tool-{esc(d.id)}-h"><header>'
                     f'<span class="ill">{icon("plug")}</span><h2 id="tool-{esc(d.id)}-h">{esc(d.title)}</h2></header>'
                     f"{self.md(d)}</section>\n" for d in content.connect]
        else:
            body.append(pages.state("inbox", t("content_empty"),
                                    [t("content_empty_admin", folder="connect")] if viewer.role == "admin" else [],
                                    level=2))
        return await self.render(request, 200, viewer, CONNECT_PATH, title, "".join(body))

    # ---------- guidelines ----------
    async def guidelines(self, request: Request, viewer: Viewer) -> Response:
        title = t("guidelines_title")
        try:
            content = await self.content()
            statuses = await self.statuses(viewer, content.guidelines)
        except ContentUnavailable:
            return await self.unavailable(request, viewer, GUIDELINES_PATH, "content_unavailable")
        except StoreDown:
            return await self.unavailable(request, viewer, GUIDELINES_PATH, "catalog_unavailable")
        lede = pages.paragraphs(t("guidelines_intro"), cls="lede")
        if not content.guidelines:
            return await self.empty(request, viewer, GUIDELINES_PATH, title, "guidelines", lede)
        if statuses is not None:
            done = sum(1 for v in statuses.values() if v[0] == "confirmed")
            lede += pages.paragraphs(t("guidelines_progress", done=done, total=len(content.guidelines)), cls="progress")
        cards = []
        for d in content.guidelines:
            status = None if statuses is None else statuses.get(d.id)
            open_ = status is None or status[0] != "confirmed"
            summary = f"<p>{esc(d.summary)}</p>" if d.summary else ""
            dated = f' <span class="meta">{fmt("guideline_version_dated", {"date": when(d.updated)})}</span>' \
                if d.updated else ""
            cards.append(f'<li class="promise{" open" if open_ and statuses is not None else ""}">'
                         f'<h2><a href="{link(GUIDELINE_PATH, {"id": d.id})}">{esc(d.title)}</a></h2>{summary}'
                         f'<p class="tags">{self.status_chip(status)}{dated}</p></li>')
        body = pages.pagehead(title, lede) + f'<ul class="promises">{"".join(cards)}</ul>\n'
        if statuses is not None:
            body += self.my_confirmations(content, statuses)
        waiting = 0 if statuses is None else sum(1 for v in statuses.values() if v[0] != "confirmed")
        return await self.render(request, 200, viewer, GUIDELINES_PATH, title, body, waiting=waiting)

    def my_confirmations(self, content: Content, statuses: dict[str, tuple[str, str]]) -> str:
        """The viewer's own record: what they confirmed and when, to print for themselves."""
        rows = []
        for d in content.guidelines:
            kind, at = statuses.get(d.id, ("open", ""))
            if kind == "open":
                continue
            version = t("version_current") if kind == "confirmed" else t("status_changed")
            rows.append((f'<a href="{link(GUIDELINE_PATH, {"id": d.id})}">{esc(d.title)}</a>', esc(version), when(at)))
        head = f'<section class="mine" aria-labelledby="mine-h"><h2 id="mine-h">{esc(t("my_confirmations"))}</h2>'
        if not rows:
            return head + pages.paragraphs(t("my_confirmations_none"), cls="meta") + "</section>\n"
        printer = (f'<p data-js hidden><button class="btn soft sm" type="button" data-print>{icon("print")}'
                   f'{esc(t("print_record"))}</button></p>')
        return (head + pages.table([t("col_guideline"), t("col_version"), t("col_confirmed")], rows,
                                   t("my_confirmations"), "mine") + printer + "</section>\n")

    async def guideline(self, request: Request, viewer: Viewer) -> Response:
        try:
            content = await self.content()
        except ContentUnavailable:
            return await self.unavailable(request, viewer, GUIDELINES_PATH, "content_unavailable")
        doc = content.guideline(request.query_params.get("id") or "")
        if doc is None:
            return await self.guideline_gone(request, viewer)
        return await self.guideline_page(request, viewer, content, doc,
                                         banner=request.query_params.get("confirmed") == "1")

    async def guideline_gone(self, request: Request, viewer: Viewer) -> Response:
        title = t("guideline_gone_title")
        back = f'<a class="btn" href="{esc(GUIDELINES_PATH)}">{esc(t("guidelines_title"))}</a>'
        return await self.render(request, 404, viewer, GUIDELINES_PATH, title,
                                 pages.state("question", title, [t("guideline_gone")], back))

    async def guideline_page(self, request: Request, viewer: Viewer, content: Content, doc: Doc, banner: bool = False,
                             error: str = "", status_code: int = 200) -> Response:
        """One guideline, with its confirmation for the viewer. `banner`: just confirmed (the form's answer led
        here); it shows only when the store says so. `error`: why a confirmation failed, in the confirm box."""
        statuses: dict[str, tuple[str, str]] | None = None
        store_down = False
        if viewer.signed_in:
            try:
                statuses = await self.statuses(viewer, content.guidelines) or {}
            except StoreDown:
                store_down = True
        status = statuses.get(doc.id, ("open", "")) if statuses is not None else None
        kind, at = status if status is not None else ("", "")
        others = [d for d in content.guidelines if d.id != doc.id]
        next_open = next((d for d in others if statuses is not None and statuses.get(d.id, ("open", ""))[0] != "confirmed"),
                         None)
        parts = []
        if banner and kind == "confirmed":
            follow = (f'<a class="btn" href="{link(GUIDELINE_PATH, {"id": next_open.id})}">'
                      f'{esc(t("confirmed_next", title=next_open.title))}</a>' if next_open is not None
                      else f'<p>{esc(t("confirmed_all"))}</p><a class="btn soft" href="{esc(GUIDELINES_PATH)}">'
                           f'{esc(t("my_confirmations"))}</a>')
            body = fmt("confirmed_banner_body", {"when": when(at)}, title=doc.title)
            parts.append(f'<div class="confirmed" role="status"><span class="big">{icon("check")}</span>'
                         f'<div><p class="title">{esc(t("confirmed_banner_title"))}</p><p>{body}</p></div>'
                         f'<div class="next">{follow}</div></div>\n')
        parts.append(pages.breadcrumb([(t("guidelines_title"), esc(GUIDELINES_PATH)), (doc.title, None)]))
        parts.append(f"<h1>{esc(doc.title)}</h1>\n")
        line = self.status_chip(status) if not store_down else ""
        if line and kind != "confirmed":
            line += f' <a href="#confirm">{esc(t("guideline_go_confirm"))}</a>'
        parts.append(f'<p class="statusline">{line}</p>\n' if line else "")
        parts.append(self.version_line(doc))
        if kind == "changed":
            note = t("guideline_what_changed", text=doc.change) if doc.change else t("guideline_changed_no_note")
            parts.append(f'<div class="changed">{icon("alert")}<p>{esc(note)}</p></div>\n')
        parts.append(self.md(doc, "card reader md", "article"))
        if store_down:
            parts.append(pages.state("alert", t("catalog_unavailable_title"), [t("catalog_unavailable")], err=True,
                                     level=2))
        elif kind == "confirmed":
            parts.append(f'<section class="confirmed end" id="confirm"><span class="big">{icon("check")}</span><div><p>'
                         + fmt("guideline_confirmed", {"when": when(at)})
                         + f'</p><p>{esc(t("guideline_confirmed_more"))}</p></div></section>\n')
        elif viewer.signed_in:
            reread = "<p>" + fmt("guideline_changed", {"when": when(at)}) + "</p>" \
                if kind == "changed" else ""
            confirming = (fmt("guideline_confirming_dated", {"date": when(doc.updated)})
                          if doc.updated else esc(t("guideline_confirming_code", code=doc.version[:12])))
            alert = f'<p class="error" role="alert">{icon("alert")}{esc(error)}</p>' if error else ""
            parts.append(f'<section class="confirm" id="confirm" aria-labelledby="confirm-h">'
                         f'<h2 id="confirm-h">{esc(t("guideline_confirm_title"))}</h2>{reread}<p>{confirming}</p>'
                         f'{alert}<form method="post" action="{esc(CONFIRM_PATH)}" data-once>'
                         f'<input type="hidden" name="id" value="{esc(doc.id)}">'
                         f'<input type="hidden" name="version" value="{esc(doc.version)}">'
                         f'<button class="btn" type="submit">{icon("check")}{esc(t("guideline_confirm"))}</button>'
                         "</form></section>\n")
        elif self.login is not None:
            parts.append(f'<section class="confirm" id="confirm" aria-labelledby="confirm-h">'
                         f'<h2 id="confirm-h">{esc(t("guideline_confirm_title"))}</h2>'
                         f'<p><a class="btn" href="{esc(self.sign_in_href(request))}">{esc(t("guideline_sign_in"))}'
                         "</a></p></section>\n")
        else:
            parts.append(pages.paragraphs(t("guideline_no_sign_in"), cls="meta"))
        index = content.guidelines.index(doc)
        pair = []
        if index > 0:
            prev = content.guidelines[index - 1]
            pair.append(f'<p class="prev"><span class="meta">{esc(t("guideline_prev"))}</span> '
                        f'<a rel="prev" href="{link(GUIDELINE_PATH, {"id": prev.id})}">{esc(prev.title)}</a></p>')
        if index + 1 < len(content.guidelines):
            nxt = content.guidelines[index + 1]
            pair.append(f'<p class="next"><span class="meta">{esc(t("guideline_next"))}</span> '
                        f'<a rel="next" href="{link(GUIDELINE_PATH, {"id": nxt.id})}">{esc(nxt.title)}</a></p>')
        if pair:
            parts.append(f'<nav class="prevnext" aria-label="{esc(t("guidelines_title"))}">{"".join(pair)}</nav>\n')
        url = self.cfg.public_url + GUIDELINE_PATH + "?" + urllib.parse.urlencode({"id": doc.id})
        parts.append(f'<p class="print-only">{esc(t("printed_from", url=url))}</p>\n')
        waiting = None if statuses is None else sum(1 for v in statuses.values() if v[0] != "confirmed")
        return await self.render(request, status_code, viewer, GUIDELINES_PATH, doc.title, "".join(parts),
                                 waiting=waiting if viewer.signed_in else 0)

    # ---------- questions ----------
    async def faq(self, request: Request, viewer: Viewer) -> Response:
        title = t("faq_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return await self.unavailable(request, viewer, FAQ_PATH, "content_unavailable")
        query = " ".join((request.query_params.get("q") or "").split())[:QUERY_MAX]
        wanted = request.query_params.get("open") or ""
        terms = query.casefold().split()
        found = [d for d in content.faq if all(term in f"{d.title}\n{d.body}".casefold() for term in terms)]
        form = (f'<search class="find"><form method="get" action="{esc(FAQ_PATH)}">'
                f'<label for="faq-q">{esc(t("faq_search"))}</label><div class="bigsearch">{icon("search")}'
                f'<input type="search" id="faq-q" name="q" value="{esc(query)}" maxlength="{QUERY_MAX}">'
                f'<button class="btn" type="submit">{esc(t("faq_search_button"))}</button></div></form></search>\n')
        parts = [pages.pagehead(title, pages.paragraphs(t("faq_intro"), cls="lede")), form]
        if terms:
            said = plural("faq_count", len(found), query=query) if found else t("faq_none_query", query=query)
            parts.append(f'<p class="count" role="status">{esc(said)} <a href="{esc(FAQ_PATH)}">'
                         f'{esc(t("faq_show_all"))}</a></p>\n')
        elif len(content.faq) > FAQ_TOC:
            groups: dict[str, list[Doc]] = {}
            for d in content.faq:
                groups.setdefault(d.topic or t("faq_other_topic"), []).append(d)
            lists = "".join((f"<h3>{esc(topic)}</h3>" if len(groups) > 1 else "")
                            + "<ul>" + "".join(f'<li><a href="#q-{esc(d.id)}">{esc(d.title)}</a></li>' for d in docs)
                            + "</ul>" for topic, docs in groups.items())
            parts.append(f'<nav class="toc" aria-labelledby="toc-h"><h2 id="toc-h">{esc(t("faq_all"))}</h2>{lists}</nav>\n')
        elif not content.faq:
            parts.append(pages.state("inbox", t("content_empty"),
                                     [t("content_empty_admin", folder="faq")] if viewer.role == "admin" else [],
                                     level=2))
        items = []
        for d in found:
            opened = " open" if terms or d.id == wanted else ""
            href = link(FAQ_PATH, {"open": d.id}, "q-" + d.id)
            items.append(f'<details class="q" id="q-{esc(d.id)}"{opened}><summary>{icon("question")}<h2>{esc(d.title)}</h2></summary>'
                         f'<div class="answer">{self.md(d)}<p class="meta"><a href="{href}" data-copy-link="{href}" '
                         f'data-copy-label="{esc(t("faq_copy_link", title=d.title))}">{esc(t("faq_link"))}</a></p>'
                         "</div></details>\n")
        parts.append(f'<div class="qa">{"".join(items)}</div>\n' if items else "")
        helper = next((d for d in content.onboarding if d.id == "get-help"), None)
        parts.append(f'<section class="card stuck" id="{HELP_ID}" aria-labelledby="help-h"><h2 id="help-h">'
                     f'{esc(t("faq_still_stuck"))}</h2>'
                     + (self.md(helper) if helper is not None else pages.paragraphs(t("faq_still_stuck_none")))
                     + "</section>\n")
        return await self.render(request, 200, viewer, FAQ_PATH, title, "".join(parts))

    # ---------- news ----------
    async def news_entries(self, content: Content) -> list[dict]:
        """News from the index (new and updated artifacts) and the posts from the content repository, newest first.
        The index part is left out when the store is down."""
        entries: list[dict] = [{"date": d.date or "", "sort": d.date or "", "post": d} for d in content.news]
        try:
            rows = await self.store("news", NEWS_DAYS, NEWS_MAX)
        except StoreDown:
            rows = []
        for row in rows:  # type: ignore[attr-defined]
            if isinstance(row, dict) and isinstance(row.get("at"), str):
                at = str(row["at"])
                moment = pages.moment_of(at)
                day = moment.date().isoformat() if moment is not None else at[:10]
                entries.append({"date": day, "sort": moment.isoformat() if moment else at, "at": at, "row": row})
        entries.sort(key=lambda e: e["sort"], reverse=True)
        return entries

    def item_link(self, row: Mapping[str, object]) -> str:
        return link(ITEM_PATH, {"repo": row.get("repo") or "", "kind": row.get("kind") or "", "path": row.get("path") or ""})

    def news_item(self, entry: dict, short: bool = False) -> str:
        """One entry of a feed, an <li> with an h3."""
        if "post" in entry:
            doc: Doc = entry["post"]
            text = "" if short else self.md(doc)
            target = link(NEWS_PATH, fragment="post-" + doc.id)
            head = f'<a href="{target}">{esc(doc.title)}</a>' if short else esc(doc.title)
            return (f'<li id="post-{esc(doc.id)}"><span class="ic">{icon("news")}</span><div><h3>{head}</h3>'
                    f'<p class="meta">{esc(t("news_post"))} · {when(doc.date)}</p>{text}</div></li>\n')
        row = entry["row"]
        clean = results.sanitize_hit(row)
        label = t("news_new" if row.get("event") == "new" else "news_updated", kind=_kind(clean["kind"], "kind_lc"))
        owners = f' · {esc(t("news_owned_by", owners=", ".join(clean["owners"])))}' if clean["owners"] else ""
        summary = "" if short or not clean["summary"] else f"<p>{esc(clean['summary'])}</p>"
        ico = clean["kind"] if clean["kind"] in KINDS else "doc"
        return (f'<li><span class="ic">{icon(ico)}</span><div><h3><a href="{self.item_link(row)}">{esc(clean["name"])}'
                f'</a></h3><p class="meta">{esc(label)} · {when(entry["at"])}{owners}</p>{summary}</div></li>\n')

    async def news(self, request: Request, viewer: Viewer) -> Response:
        title = t("news_title")
        try:
            content = await self.content()
        except ContentUnavailable:
            return await self.unavailable(request, viewer, NEWS_PATH, "content_unavailable")
        show = request.query_params.get("show") or ""
        show = show if show in ("posts", "index") else ""
        entries = await self.news_entries(content)
        if show:
            entries = [e for e in entries if ("post" in e) == (show == "posts")]
        filters = "".join(
            f'<li><a href="{link(NEWS_PATH, {"show": value} if value else None)}"'
            f'{" aria-current=\"true\"" if value == show else ""}>{esc(t(key))}</a></li>'
            for value, key in (("", "news_filter_all"), ("posts", "news_filter_posts"), ("index", "news_filter_index")))
        parts = [pages.pagehead(title, pages.paragraphs(t("news_intro", days=NEWS_DAYS), cls="lede")),
                 f'<nav class="filters" aria-label="{esc(t("news_filter"))}"><ul>{filters}</ul></nav>\n']
        if not entries:
            parts.append(pages.state("inbox", t("news_none_title"), [t("news_none", days=NEWS_DAYS)], level=2))
        days: dict[str, list[dict]] = {}
        for e in entries:
            days.setdefault(e["date"], []).append(e)
        for day, group in days.items():
            parts.append(f'<section aria-labelledby="day-{esc(day)}"><h2 class="day" id="day-{esc(day)}">{when(day)}</h2>'
                         f'<ul class="feed">{"".join(self.news_item(e) for e in group)}</ul></section>\n')
        return await self.render(request, 200, viewer, NEWS_PATH, title, "".join(parts))

    # ---------- skills and tools ----------
    def result(self, raw: Mapping[str, object], best: bool = False, tag: str = "h3") -> str:
        h = results.sanitize_hit(dict(raw))
        ico = h["kind"] if h["kind"] in KINDS else "doc"
        owners = ", ".join(h["owners"])
        # One meta line: whom to ask, last change, where it lives.
        facts = [f'<strong>{esc(t("item_ask", owners=owners))}</strong>' if owners else esc(t("item_owners_unknown"))]
        ago = pages.age(h.get("last_commit"))
        if ago:
            facts.append(fmt("item_last_change", {"age": pages.ago(h.get("last_commit"))}))
        if h["also_in"]:
            facts.append(esc(plural("item_also_in", len(h["also_in"]))))
        facts.append(esc(h["repo"]))
        tags = chip(_kind(h["kind"]), "line", ico) + (" " + chip(t("catalog_best"), "sun") if best else "")
        if raw.get("by_name"):  # found for its name only: a guess, not a match
            tags += " " + chip(t("catalog_by_name"), "line")
        return (f'<li class="result{" best" if best else ""}"><{tag}><a href="{self.item_link(raw)}">{esc(h["name"])}</a></{tag}>'
                f'<p class="tags">{tags}</p>' + (f"<p>{esc(h['summary'])}</p>" if h["summary"] else "")
                + f'<p class="meta">{" · ".join(facts)}</p></li>\n')

    async def catalog(self, request: Request, viewer: Viewer) -> Response:
        query = " ".join((request.query_params.get("q") or "").split())[:QUERY_MAX]
        kind = request.query_params.get("kind") or ""
        kind = kind if kind in KINDS else ""
        raw_page = request.query_params.get("page") or "1"
        number = int(raw_page) if raw_page.isascii() and raw_page.isdigit() and 0 < len(raw_page) < 5 else 1
        number = max(1, min(number, SEARCH_PAGES if query else BROWSE_PAGES))
        kinds = [kind] if kind else None
        hidden = f'<input type="hidden" name="kind" value="{esc(kind)}">' if kind else ""
        form = (f'<search class="find"><form method="get" action="{esc(CATALOG_PATH)}">'
                f'<label for="catalog-q">{esc(t("catalog_search"))}</label><div class="bigsearch">{icon("search")}'
                f'<input type="search" id="catalog-q" name="q" value="{esc(query)}" maxlength="{QUERY_MAX}">{hidden}'
                f'<button class="btn" type="submit">{esc(t("catalog_button"))}</button></div></form></search>\n')
        base = {"q": query} if query else {}
        chips = [(t("catalog_all_kinds"), link(CATALOG_PATH, base or None), kind == "")]
        chips += [(_kind(k, "kinds"), link(CATALOG_PATH, {**base, "kind": k}), kind == k) for k in KINDS]
        filters = (f'<nav class="filters" aria-label="{esc(t("catalog_kind"))}"><ul>'
                   + "".join(f'<li><a href="{href}"{" aria-current=\"true\"" if on else ""}>{esc(text)}</a></li>'
                             for text, href, on in chips) + "</ul></nav>\n")
        head = pages.pagehead(t("catalog_title"), pages.paragraphs(t("catalog_intro"), cls="lede")) + form + filters
        try:
            if query:
                if self._search_gate is None:
                    self._search_gate = anyio.Semaphore(SEARCHES_AT_ONCE)
                with anyio.move_on_after(SEARCH_WAIT_SECONDS) as waiting:
                    await self._search_gate.acquire()
                if waiting.cancelled_caught:
                    log.info("portal: a search waited %s seconds for its turn; answered 429", SEARCH_WAIT_SECONDS)
                    again = f'<a class="btn" href="{link(CATALOG_PATH, {**base, **({"kind": kind} if kind else {})})}">' \
                            f'{esc(t("try_again"))}</a>'
                    return await self.render(request, 429, viewer, CATALOG_PATH, t("catalog_busy_title"),
                                             head + pages.state("clock", t("catalog_busy_title"), [t("catalog_busy")],
                                                                again, level=2),
                                             {"Retry-After": "5"}, search=False)
                try:
                    found = await self.store("find", query, number * PAGE_SIZE + 1, kinds)
                finally:
                    self._search_gate.release()
            else:
                found = await self.store("browse", kinds, (number - 1) * PAGE_SIZE, PAGE_SIZE + 1)
        except StoreDown:
            still = "".join(f'<li><a href="{esc(p)}">{esc(t(k))}</a></li>'
                            for p, k in ((GUIDELINES_PATH, "nav_guidelines"), (START_PATH, "nav_start"),
                                         (FAQ_PATH, "nav_faq")))
            extra = (f'<h3>{esc(t("catalog_still_work"))}</h3><p>{esc(t("catalog_still_work_text"))}</p>'
                     f"<ul>{still}</ul>")
            return await self.render(request, 503, viewer, CATALOG_PATH, t("catalog_unavailable_title"),
                                     head + pages.state("alert", t("catalog_unavailable_title"),
                                                        [t("catalog_unavailable")], err=True, level=2, extra=extra),
                                     search=False)
        hits = list(found)  # type: ignore[call-overload]
        capped = False
        if query:
            number = min(number, max(1, -(-len(hits) // PAGE_SIZE)))  # past the end: the last page there is
            title = t("catalog_title_results", query=query, page=number)
            heading = t("catalog_results_for", query=query)
            if hits and all(h.get("by_name") for h in hits):
                heading = t("catalog_names_for", query=query)
            more = len(hits) > number * PAGE_SIZE and number < SEARCH_PAGES
            capped = len(hits) > number * PAGE_SIZE and number == SEARCH_PAGES
            hits = hits[(number - 1) * PAGE_SIZE: number * PAGE_SIZE]
        else:
            title = t("catalog_title") if number == 1 else t("catalog_title_page", page=number)
            heading = t("catalog_browse")
            more = len(hits) > PAGE_SIZE and number < BROWSE_PAGES
            hits = hits[:PAGE_SIZE]
        body = [head]
        if hits or not query:
            body.append(f'<h2 class="sec">{esc(heading)}</h2>\n')
        if hits:
            tag = "ol" if query else "ul"
            items = "".join(self.result(raw, best=bool(query) and number == 1 and i == 0 and not raw.get("by_name"))
                            for i, raw in enumerate(hits))
            body.append(f'<{tag} class="results">{items}</{tag}>\n')
        elif query:
            none = (t("catalog_none_kind", query=query, kinds=_kind(kind, "kinds")) if kind
                    else t("catalog_none_query", query=query))
            ways = [(link(CATALOG_PATH, base), "catalog_all_kinds_link")] if kind else []
            ways += [(esc(CATALOG_PATH), "catalog_tip_browse"), (esc(FAQ_PATH + "#" + HELP_ID), "catalog_tip_help")]
            body.append(pages.state("search", none, [t("catalog_tip_words")], " ".join(
                f'<a class="btn{" soft" if i else ""}" href="{href}">{esc(t(key))}</a>'
                for i, (href, key) in enumerate(ways)), level=2))
        else:
            body.append(pages.state("inbox", t("catalog_empty_kind") if kind else t("catalog_empty"), [], level=3))
        if capped:
            body.append(pages.paragraphs(t("catalog_cap", count=SEARCH_PAGES * PAGE_SIZE), cls="meta"))
        pager = []
        params = {k: v for k, v in (("q", query), ("kind", kind)) if v}
        if number > 1:
            pager.append(f'<a class="btn soft sm" href="{link(CATALOG_PATH, {**params, "page": number - 1})}" rel="prev">'
                         f'{esc(t("catalog_previous"))}</a>')
        if pager or more:
            pager.append(f'<span class="meta" aria-current="page">{esc(t("catalog_page", page=number))}</span>')
        if more:
            pager.append(f'<a class="btn soft sm" href="{link(CATALOG_PATH, {**params, "page": number + 1})}" rel="next">'
                         f'{esc(t("catalog_next"))}</a>')
        if pager:
            body.append(f'<nav class="pager" aria-label="{esc(t("catalog_pages"))}">{"".join(pager)}</nav>\n')
        return await self.render(request, 200, viewer, CATALOG_PATH, title, "".join(body), search=False)


    async def item_gone(self, request: Request, viewer: Viewer) -> Response:
        title = t("item_gone_title")
        back = f'<a class="btn" href="{esc(CATALOG_PATH)}">{esc(t("catalog_title"))}</a>'
        return await self.render(request, 404, viewer, CATALOG_PATH, title,
                                 pages.state("search", title, [t("item_gone")], back))

    @staticmethod
    def fetch_name(row: Mapping[str, object], shown: str, text: str) -> str:
        """The name with which get_skill or get_mcp gives this item of the shared repository, whose text is `text`; ""
        when they do not. They look in the folder that share.slug makes of a name: that is the name on the page
        (`shown`), or else the folder's own name, also when a quote in the name would end the quoted name early."""
        kind, path = str(row.get("kind") or ""), str(row.get("path") or "")
        if not share.approved_place(kind, path):
            return ""
        if kind == "mcp":
            from ..mcp.server import fence_safe_text  # here: that module imports this one
            try:
                fence_safe_text(text)
            except share.ShareError:  # get_mcp refuses this text
                return ""
        folder = posixpath.basename(path)
        for name in (shown, folder):
            try:
                if share.slug(name) == folder and not set(name) & set("\"“”"):
                    return name
            except share.ShareError:  # a name no folder can have
                continue
        return ""

    async def item(self, request: Request, viewer: Viewer) -> Response:
        repo, kind, path = (request.query_params.get(k) or "" for k in ("repo", "kind", "path"))
        if kind not in KINDS or not repo or not path or len(repo) > KEY_MAX or len(path) > KEY_MAX:
            return await self.item_gone(request, viewer)
        try:
            row = await self.store("artifact", repo, kind, path)
        except StoreDown:
            return await self.unavailable(request, viewer, CATALOG_PATH, "catalog_unavailable")
        if not isinstance(row, dict):
            return await self.item_gone(request, viewer)
        h = results.sanitize_hit(row)
        ico = h["kind"] if h["kind"] in KINDS else "doc"
        owners = ", ".join(h["owners"])
        self_link = self.item_link(row)
        parts = [pages.breadcrumb([(t("catalog_title"), esc(CATALOG_PATH)), (h["name"], None)])]
        if owners:
            source = t("item_owner_source") if row.get("owner_source") == "codeowners" else t("item_owner_repo")
            ask = (f'<div class="askowner"><span class="initials" aria-hidden="true">{esc(_initials(h["owners"][0]))}'
                   f'</span><div><p><strong>{esc(t("item_ask", owners=owners))}</strong> '
                   f'<span class="meta">({esc(source)})</span></p><p class="meta">{esc(t("item_ask_hint"))}</p></div></div>')
        else:
            ask = (f'<div class="askowner"><span class="initials none" aria-hidden="true">?</span><div><p>'
                   f'{esc(t("item_owners_unknown"))}</p></div></div>')
        actions = ""
        if h["web_url"]:
            actions = (f'<a class="btn" href="{esc(h["web_url"])}" rel="nofollow noopener noreferrer">{icon("external")}'
                       f'{esc(t("item_open"))}</a>')
        parts.append(f'<div class="itemhero"><p class="tags">{chip(_kind(h["kind"]), "line", ico)}</p>'
                     f'<h1>{esc(h["name"] or t("catalog_title"))}</h1>'
                     + (f'<p class="lede">{esc(h["summary"])}</p>' if h["summary"] else "")
                     + f'{ask}<div class="actions" data-copy-link="{self_link}" data-copy-label="{esc(t("copy_link"))}">'
                     f"{actions}</div></div>\n")
        is_shared = (kind in ("skill", "mcp") and self.share_target is not None
                     and bool(share.shared_path(self.share_target, row)))
        found = None
        if is_shared and self.shared is not None:
            folder = posixpath.basename(str(row.get("path") or "").rstrip("/"))
            found = await run_in_threadpool(self.shared.get, kind, folder, str(row.get("commit_sha") or ""))
        fetch = self.fetch_name(row, h["name"], found[0]) if found is not None else ""
        connect = f'<a href="{esc(CONNECT_PATH)}">{esc(t("item_use_connect"))}</a>'
        if fetch:
            use = [f'<p>{esc(t("item_use_first"))} {connect}</p><p>{esc(t("item_use_say"))}</p>'
                   f'<p class="say" data-copy="{esc(t("item_use_copy"))}">{esc(t(f"item_use_say_{kind}", name=fetch))}</p>']
        else:
            use = [f'<p>{esc(t("item_use_agent"))} {connect}</p>']
            if h["web_url"]:
                use.append(f'<p><a href="{esc(h["web_url"])}" rel="nofollow noopener noreferrer">{esc(t("item_use_repo"))}</a></p>')
        parts.append(f'<section aria-labelledby="use-h"><h2 id="use-h">{esc(t("item_use"))}</h2>{"".join(use)}</section>\n')
        facts = [(t("item_owners"), esc(owners or t("item_owners_unknown")))]
        ago = pages.age(h.get("last_commit"))
        if ago:
            facts.append((t("item_last_change_label"), f'{esc(ago)} ({when(h.get("last_commit"), short=True)})'))
        if h["version"]:
            facts.append((t("item_version"), esc(h["version"])))
        facts.append((t("item_repository"), esc(h["repo"])))
        facts.append((t("item_path"), f'<code class="mono">{esc(h["path"])}</code>'))
        parts.append(f'<section aria-labelledby="facts-h"><h2 id="facts-h">{esc(t("item_details"))}</h2><dl class="facts">'
                     + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in facts) + "</dl></section>\n")
        if is_shared:
            parts.append(f"<h2>{esc(t('item_text'))}</h2>\n")
            if found is None:
                parts.append(pages.paragraphs(t("item_text_unavailable"), cls="error"))
            else:
                text, html = found
                parts.append(f'<p class="quote-note">{icon("info")}{esc(t("item_text_note"))}</p>\n')
                parts.append(f'<div class="md card">{html}</div>\n')
                parts.append(f'<details class="raw"><summary>{esc(t("item_text_exact"))}</summary>'
                             f'<div class="table-wrap code" role="region" tabindex="0" aria-label="{esc(t("item_text_exact"))}">'
                             f'<pre class="exact" data-copy="{esc(t("copy_text"))}">{esc(text)}</pre></div></details>\n')
        return await self.render(request, 200, viewer, CATALOG_PATH, h["name"] or t("catalog_title"), "".join(parts))

    # ---------- changes ----------
    def page_refusal(self, request: Request) -> JSONResponse | None:
        """403 unless the one Origin header is the public URL and a Sec-Fetch-Site header, if any, says same-origin;
        415 unless the body says it is JSON or an HTML form. A form or a script on another site cannot use the cookie,
        even where SameSite does not hold: its Origin is its own site (or "null")."""
        sites = request.headers.getlist("sec-fetch-site")
        if _single(request, "origin") != self.cfg.public_url or (sites and sites != ["same-origin"]):
            return JSONResponse({"error": "this request must come from the portal"}, 403, headers=JSON_HEADERS)
        if _content_type(request) not in (JSON_TYPE, FORM_TYPE):
            return JSONResponse({"error": "Content-Type must be application/json or a form"}, 415, headers=JSON_HEADERS)
        return None

    @staticmethod
    async def small_body(request: Request) -> object:
        """The body of at most BODY_MAX bytes as a dict (JSON, or a form with each field once), or None."""
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > BODY_MAX:
                return None
        if _content_type(request) == FORM_TYPE:
            try:
                fields = urllib.parse.parse_qsl(body.decode("utf-8"), keep_blank_values=True,
                                                strict_parsing=bool(body), max_num_fields=RETURN_FIELDS_MAX)
            except (ValueError, UnicodeDecodeError):
                return None
            out = dict(fields)
            return out if len(out) == len(fields) else None
        try:
            return json.loads(body) if body else {}
        except (ValueError, RecursionError):
            return None

    async def confirm(self, request: Request, viewer: Viewer) -> Response:
        refusal = self.page_refusal(request)
        if refusal is not None:
            return refusal
        form = _content_type(request) == FORM_TYPE
        body = await self.small_body(request)
        if not isinstance(body, dict) or set(body) != {"id", "version"} or not all(
                isinstance(body[k], str) for k in ("id", "version")):
            if form:
                title = t("confirm_bad_title")
                back = f'<a class="btn" href="{esc(GUIDELINES_PATH)}">{esc(t("guidelines_title"))}</a>'
                return await self.render(request, 400, viewer, GUIDELINES_PATH, title,
                                         pages.state("alert", title, [t("confirm_bad")], back, err=True))
            return JSONResponse({"error": 'send {"id": ..., "version": ...}'}, 400, headers=JSON_HEADERS)
        try:
            content = await self.content()
        except ContentUnavailable:
            if form:
                return await self.unavailable(request, viewer, GUIDELINES_PATH, "content_unavailable")
            return JSONResponse({"error": t("content_unavailable")}, 503, headers=JSON_HEADERS)
        doc = content.guideline(body["id"])
        if doc is None:
            if form:
                return await self.guideline_gone(request, viewer)
            return JSONResponse({"error": t("guideline_gone")}, 404, headers=JSON_HEADERS)
        if body["version"] != doc.version:
            if form:
                return await self.guideline_page(request, viewer, content, doc, error=t("guideline_changed_now"),
                                                 status_code=409)
            return JSONResponse({"error": t("guideline_changed_now")}, 409, headers=JSON_HEADERS)
        try:
            at = await self.store("confirm_guideline", self.issuer, viewer.sub, viewer.name, doc.id, doc.version)
        except StoreDown:
            if form:
                return await self.guideline_page(request, viewer, content, doc, error=t("confirm_failed"),
                                                 status_code=503)
            return JSONResponse({"error": t("catalog_unavailable")}, 503, headers=JSON_HEADERS)
        log.info("portal: guideline confirmed: guideline=%s version=%s", doc.id, doc.version[:12])
        if form:  # back to the guideline, which now shows the confirmation (Post/Redirect/Get)
            location = GUIDELINE_PATH + "?" + urllib.parse.urlencode({"id": doc.id, "confirmed": "1"})
            return RedirectResponse(location, status_code=303, headers=JSON_HEADERS)
        return JSONResponse({"ok": True, "at": at}, headers=JSON_HEADERS)

    async def sign_in(self, request: Request, viewer: Viewer) -> Response:
        login = self.login
        assert login is not None  # the route exists only with sign-in
        back = return_target(request.query_params.get(NEXT))
        try:
            started = await run_in_threadpool(login.start, "portal", back)
        except oidc_mod.OidcError as e:
            log.warning("oidc: sign-in could not start: %s", e)
            again = LOGIN_PATH + ("" if back == HOME_PATH else "?" + urllib.parse.urlencode({NEXT: back}))
            action = f'<a class="btn" href="{esc(again)}">{esc(t("try_again"))}</a>'
            return standalone(503, t("sign_in_failed_title"),
                              pages.state("alert", t("sign_in_failed_title"), [t("sign_in_failed")], action, err=True))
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
        if _content_type(request) == FORM_TYPE:
            response: Response = RedirectResponse(SIGNED_OUT_PATH, status_code=303, headers=JSON_HEADERS)
        else:
            response = Response(status_code=204, headers=JSON_HEADERS)
        secure = login.config.secure
        response.delete_cookie(login.member_cookie, path="/", secure=secure, httponly=True, samesite="lax")
        response.delete_cookie(login.session_cookie, path="/", secure=secure, httponly=True, samesite="strict")
        return response

    async def signed_out(self, request: Request, viewer: Viewer) -> Response:
        action = f'<a class="btn" href="{esc(LOGIN_PATH)}">{esc(t("signed_out_again"))}</a>'
        return standalone(200, t("signed_out_title"),
                          pages.state("door", t("signed_out_title"), [t("signed_out_body")], action))

    # ---------- administrators ----------
    async def admin(self, request: Request, viewer: Viewer) -> Response:
        title = t("admin_title")
        cards = [(CONFIRMATIONS_PATH, "admin_confirmations", "users")]
        if self.share_target is not None:
            cards.append((ADMIN_PAGE_PATH, "admin_page", "key"))
        hub = "".join(f'<li class="card"><span class="ill">{icon(ico)}</span><h2><a href="{esc(path)}">{esc(t(key))}'
                      f'</a></h2><p>{esc(t(key + "_text"))}</p></li>' for path, key, ico in cards)
        body = pages.pagehead(title, pages.paragraphs(t("admin_intro"), cls="lede")) + f'<ul class="hub">{hub}</ul>\n'
        try:
            content = await self.content()
        except ContentUnavailable:
            body += pages.paragraphs(t("content_unavailable"), cls="error")
        else:
            read = fmt("content_revision", {"when": when(content.read_at)}, revision=_revision_text(content.revision))
            body += f'<p class="meta">{read}</p>\n'
            if content.skipped:
                shown = "".join(f"<li>{esc(line)}</li>" for line in content.skipped[:SKIPPED_SHOWN])
                body += (f'<section aria-labelledby="skipped-h"><h2 id="skipped-h">{esc(t("content_skipped_title"))}</h2>'
                         + pages.paragraphs(plural("content_skipped", len(content.skipped))) + f"<ul>{shown}</ul>")
                if len(content.skipped) > SKIPPED_SHOWN:
                    body += pages.paragraphs(t("content_skipped_more", count=SKIPPED_SHOWN), cls="meta")
                body += "</section>\n"
        return await self.render(request, 200, viewer, ADMIN_PATH, title, body)

    async def people(self) -> list[dict] | None:
        """The people who signed in through this server's identity provider; None when they cannot be read."""
        try:
            found = await self.store("list_people")
        except StoreDown:
            return None
        return shared_confirmations.at_issuer(found, self.issuer)  # type: ignore[arg-type]

    async def read_confirmations(self) -> tuple[list[dict], bool]:
        """The newest CONFIRMATIONS_MAX confirmations, and whether there were more (then an early confirmer can be
        missing from them, and a count of who has not confirmed would be wrong)."""
        rows = await self.store("confirmations", CONFIRMATIONS_MAX + 1)
        return shared_confirmations.capped(rows, CONFIRMATIONS_MAX)  # type: ignore[arg-type]

    async def confirmations(self, request: Request, viewer: Viewer) -> Response:
        title = t("confirmations_title")
        try:
            rows, limited = await self.read_confirmations()
        except StoreDown:
            return await self.unavailable(request, viewer, CONFIRMATIONS_PATH, "catalog_unavailable")
        try:
            content = await self.content()
            guidelines = content.guidelines
        except ContentUnavailable:
            guidelines = ()
        by_id = {d.id: d for d in guidelines}
        people = await self.people()
        crumbs = pages.breadcrumb([(t("admin_title"), esc(ADMIN_PATH)), (title, None)])
        warning = (pages.state("alert", t("confirmations_limited_title"),
                               [t("confirmations_limited", count=CONFIRMATIONS_MAX)], err=True, level=2)
                   if limited else "")
        missing_id = request.query_params.get("missing") or ""
        only_id = request.query_params.get("guideline") or ""
        downloads = (f'<p class="actions"><a class="btn soft sm" href="{esc(EXPORT_PATH)}">{esc(t("confirmations_export"))}</a> '
                     f'<a class="btn soft sm" href="{esc(CSV_PATH)}">{esc(t("confirmations_export_csv"))}</a></p>')
        if missing_id in by_id:
            doc = by_id[missing_id]
            summary = summarize_confirmations(doc, rows, people)
            older, missing = summary.older, summary.missing
            heading = t("confirmations_missing_title", title=doc.title)
            body = crumbs + pages.pagehead(heading) + warning
            if missing is None:
                body += pages.paragraphs(t("confirmations_people_unknown"), cls="error")
            elif not missing:
                body += pages.state("check", t("confirmations_missing_none"), [], level=2)
            else:
                cells = [(esc(p.get("name") or ""), esc(p.get("email") or ""), esc(p.get("subject") or ""),
                          when(p.get("last_sign_in")), esc(t("version_older_only") if p.get("id") in older else ""))
                         for p in missing]
                body += pages.table([t("col_name"), t("col_email"), t("col_subject"), t("col_last_sign_in"),
                                     t("col_older")], cells, heading, "missing")
                body += (f'<p class="actions"><a class="btn soft sm" href="{link(CSV_PATH, {"missing": doc.id})}">'
                         f'{esc(t("confirmations_export_csv"))}</a></p>')
            body += f'<p><a href="{esc(CONFIRMATIONS_PATH)}">{esc(t("confirmations_all"))}</a></p>\n'
            return await self.render(request, 200, viewer, CONFIRMATIONS_PATH, heading, body)
        body = crumbs + pages.pagehead(title, pages.paragraphs(t("confirmations_intro"), cls="lede"), downloads) + warning
        if self.share_target is not None:  # the admin page exists only with sharing; it links back to this page
            body += (f'<p class="meta"><a href="{esc(ADMIN_PAGE_PATH)}#confirmations-view">'
                     f'{esc(t("confirmations_admin_page"))}</a></p>\n')
        if guidelines and people is None:
            # Without the people at this identity provider every row would count, other issuers included, and the
            # numbers would differ from the admin page's (which answers 503): say so instead of counting.
            body += pages.state("alert", t("confirmations_cannot_count"), [t("confirmations_people_unknown")],
                                err=True, level=2)
        elif guidelines:
            summary = []
            for doc in guidelines:
                counted = summarize_confirmations(doc, rows, people)
                current, older, missing = counted.current, counted.older, counted.missing
                count = str(len(missing or ()))
                missing_cell = (f'<a href="{link(CONFIRMATIONS_PATH, {"missing": doc.id})}">{esc(count)}</a>'
                                if missing else esc(count))
                # The version code lives here, for administrators matching exports; readers see the date only.
                summary.append((f'<a href="{link(CONFIRMATIONS_PATH, {"guideline": doc.id})}">{esc(doc.title)}</a>'
                                f'<span class="meta code">{esc(t("guideline_version_code", code=doc.version[:12]))}</span>',
                                esc(str(len(current))), esc(str(len(older))), missing_cell))
            body += pages.table([t("col_guideline"), t("col_current"), t("col_older"), t("col_missing")], summary,
                                t("confirmations_summary"), "summary")
        shown = [r for r in rows if not only_id or r["guideline"] == only_id]
        caption = t("confirmations_for", title=by_id[only_id].title) if only_id in by_id else t("confirmations_all_rows")
        body += f'<h2 class="sec">{esc(caption)}</h2>\n'
        if only_id:
            body += f'<p><a href="{esc(CONFIRMATIONS_PATH)}">{esc(t("confirmations_all"))}</a></p>\n'
        if not shown:
            body += pages.paragraphs(t("confirmations_none"))
        else:
            def version(r: dict) -> str:
                doc = by_id.get(r["guideline"])
                if doc is not None and r["version"] == doc.version:
                    return esc(t("version_current"))
                return esc(t("version_older", code=r["version"][:12]))
            cells = [(esc(by_id[r["guideline"]].title if r["guideline"] in by_id else r["guideline"]), version(r),
                      esc(r["name"]), esc(r["subject"]), when(r["at"])) for r in shown]
            body += pages.table([t("col_guideline"), t("col_version"), t("col_name"), t("col_subject"), t("col_when")],
                                cells, caption, "rows")
        return await self.render(request, 200, viewer, CONFIRMATIONS_PATH, title, body)

    async def export(self, request: Request, viewer: Viewer) -> Response:
        """Every confirmation as JSON; refused (409) past CONFIRMATIONS_MAX like both CSV exports, because a file
        without the oldest confirmations would look complete."""
        try:
            rows, limited = await self.read_confirmations()
        except StoreDown:
            return JSONResponse({"error": t("catalog_unavailable")}, 503, headers=JSON_HEADERS)
        if limited:
            return JSONResponse({"error": t("confirmations_limited", count=CONFIRMATIONS_MAX)}, 409, headers=JSON_HEADERS)
        who = viewer.sub if viewer.role == "admin" else request.scope.get(self.agent_key)
        log.info("portal: confirmations exported by %s (%d rows)", who, len(rows))  # type: ignore[arg-type]
        return JSONResponse({"confirmations": rows}, headers={
            **JSON_HEADERS, "Content-Disposition": 'attachment; filename="guideline-confirmations.json"'})

    async def export_csv(self, request: Request, viewer: Viewer) -> Response:
        """The confirmations as CSV for a spreadsheet; with ?missing=<guideline>, who has not confirmed its current
        version. Cells that a spreadsheet would run as a formula are defused (_csv_cell)."""
        try:
            rows, limited = await self.read_confirmations()
        except StoreDown:
            return JSONResponse({"error": t("catalog_unavailable")}, 503, headers=JSON_HEADERS)
        if limited:  # an incomplete file would look complete in a spreadsheet
            return JSONResponse({"error": t("confirmations_limited", count=CONFIRMATIONS_MAX)}, 409, headers=JSON_HEADERS)
        try:
            guidelines = (await self.content()).guidelines
        except ContentUnavailable:
            guidelines = ()
        by_id = {d.id: d for d in guidelines}
        out = io.StringIO()
        writer = csv.writer(out)
        missing_id = request.query_params.get("missing") or ""
        if missing_id:
            doc = by_id.get(missing_id)
            if doc is None:
                return JSONResponse({"error": t("guideline_gone")}, 404, headers=JSON_HEADERS)
            people = await self.people()
            if people is None:
                return JSONResponse({"error": t("catalog_unavailable")}, 503, headers=JSON_HEADERS)
            counted = summarize_confirmations(doc, rows, people)
            older, missing = counted.older, counted.missing
            writer.writerow(["guideline", "name", "email", "subject", "last_sign_in", "confirmed_older_version"])
            for p in missing or []:
                writer.writerow([_csv_cell(v) for v in (doc.id, p.get("name"), p.get("email"), p.get("subject"),
                                                        p.get("last_sign_in"), "yes" if p.get("id") in older else "no")])
            name, count = f"not-confirmed-{doc.id}.csv", len(missing or [])
        else:
            writer.writerow(["guideline", "version", "current_version", "name", "email", "subject", "at"])
            for r in rows:
                doc = by_id.get(r["guideline"])
                current = "" if doc is None else ("yes" if r["version"] == doc.version else "no")
                writer.writerow([_csv_cell(v) for v in (r["guideline"], r["version"], current, r["name"], r["email"],
                                                        r["subject"], r["at"])])
            name, count = "guideline-confirmations.csv", len(rows)
        who = viewer.sub if viewer.role == "admin" else request.scope.get(self.agent_key)
        log.info("portal: confirmations exported as CSV by %s (%d rows)", who, count)
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8", headers={
            **JSON_HEADERS, "Content-Disposition": f'attachment; filename="{name}"'})

