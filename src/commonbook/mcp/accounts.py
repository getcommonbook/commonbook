# SPDX-License-Identifier: AGPL-3.0-or-later
"""Agent tokens and administrator roles managed on the admin page, next to the ones in the environment.

Tokens. Every token in COMMONBOOK_MCP_TOKENS or COMMONBOOK_MCP_TOKEN works as before and is shown read-only. An
administrator can also make a token for a named agent on the admin page: the server draws TOKEN_BYTES random bytes
from `secrets` (256 bits), answers with the token once, and stores only its sha256 (table agent_tokens). A name lives in
one place only: the page refuses a name the environment has, and a database token whose name the environment gained
later is ignored (and logged). Database tokens are never administrators: COMMONBOOK_ADMINS names environment tokens.

The cache. BearerAuth checks the environment tokens first, without the database, so they work while it is down. Only a
token the environment does not know is looked up in this process's copy of the active database tokens. The copy is read
again when it is older than CACHE_SECONDS, by one read at a time that a request waits for at most WAIT_SECONDS. A copy
older than STALE_SECONDS (the database could not be read for that long) is not used: database tokens and role sessions
are refused until a read succeeds. A revocation on this instance takes the token or role out of the copy at once;
another instance stops accepting it within CACHE_SECONDS (STALE_SECONDS at worst, when it cannot reach the database).
The presented hash is compared in constant time with every hash in the copy.

"Cannot check" is not "not allowed". A yes counts from any copy that may still be used. A no counts only from a copy
younger than CACHE_SECONDS: what an older one lacks may have been added since. Everything else is CannotCheck, which the
callers answer with 503 and Retry-After. Nobody gets in on it, but an agent keeps its token and a person is not sent to
the sign-in, which could not help them.

Last used. A use is noted in memory and written at most every LAST_USED_SECONDS per process, never per request.

People and roles. Everyone who signs in with the identity provider is recorded (table people: issuer, subject, name,
e-mail, whether it is verified, whether the provider's groups or e-mail list made them an administrator, first and last
sign-in), so an administrator can give them a role. ROLES (db/store.py) lists the roles; today only "admin". A person
with the admin role gets a session with via "role", and AdminSessions drops such a session once the role is gone. The
environment always wins: group, e-mail and token administrators are shown but cannot be changed here. Nobody can take
away their own last way in: a session that rests on its role cannot revoke that role or remove its own person.

Every token creation and revocation, role grant and revocation and removal of a person is written to admin_audit in the
same transaction as the change.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..db.store import AUDIT_MAX, ROLES, TokenLimit
from . import oidc as oidc_mod

log = logging.getLogger("commonbook.accounts")

TOKEN_BYTES = 32  # from secrets: 256 bits, written as 64 hex characters, like `openssl rand -hex 32`
CACHE_SECONDS = 5.0  # a copy of the database tokens and roles older than this is read again before it is used
STALE_SECONDS = 30.0  # a copy older than this is not used at all: database tokens and role sessions get a 503
WAIT_SECONDS = 2.0  # the longest a request waits for that read
RETRY_AFTER = {"Retry-After": "10"}  # seconds, on every 503 for CannotCheck
LAST_USED_SECONDS = 60.0  # last-used times are written at most this often per process
ACTIVE_TOKENS_MAX = 500  # active database tokens; each request with an unknown token compares against all of them
AUDIT_DEFAULT = 100
BODY_MAX = 1024  # bytes of a JSON body on these routes
RESERVED_NAMES = frozenset({"default"})  # the name of COMMONBOOK_MCP_TOKEN, also when it is not set
AGENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")  # the rule of server._AGENT_NAME; a test keeps them equal
ADMINS_ENV = "COMMONBOOK_ADMINS"  # server.ADMINS_ENV; a test keeps them equal
# The Claude Code hook this release comes with, as hook_id() in integrations/claude-code/hooks/commonbook_hint.py gives it.
# A constant, because the image and the wheel do not hold integrations/; tests/test_hint.py fails when it is out of date.
SHIPPED_HOOK = "25acc5de5d24"
HOOK_ID = re.compile(r"[0-9a-f]{12}")
UNAVAILABLE = "the database is unavailable right now; try again later"
NO_STORE = {"Cache-Control": "no-store"}
UNCHECKED_KEY = "commonbook.unchecked"  # True in the ASGI scope: nobody can check this request's token or session now
NEW_TOKEN_NOTICE = ("Copy this token now and give it to its owner through a private channel. Commonbook keeps only its "
                    "hash, so it will not be shown again.")
# Nobody changes their own roles or removes themselves: a role given to yourself would outlast your group or e-mail
# address at the identity provider, and taking one away could lock you out.
SELF_CHANGE = "you cannot change your own roles or remove yourself. Ask another administrator to do it."

API = "/admin/api"
TOKENS_PATH = API + "/tokens"
PEOPLE_PATH = API + "/people"
ADMINISTRATORS_PATH = API + "/administrators"
AUDIT_PATH = API + "/audit"
# The paths an administrator's session cookie may reach, for server.ADMIN_SESSION_PATHS (matched against the whole path).
SESSION_PATHS = (re.escape(API) + r"/(?:tokens(?:/[0-9]+/revoke)?|people(?:/[0-9]+/(?:grant|revoke|forget))?"
                 r"|administrators|audit)")


def hook_of(seen: dict | None, since: str | None = None, until: str | None = None) -> dict | None:
    """The hook last seen for a token name, as the token list shows it: its id (None for a hook from before it sent
    one), when, and whether it is the one this release comes with. None when there was none, or not while the token was
    active (`since` to `until`): a name can be used again after a revocation."""
    if seen is None:
        return None
    at = datetime.fromisoformat(seen["seen_at"])
    if (since and at < datetime.fromisoformat(since)) or (until and at > datetime.fromisoformat(until)):
        return None
    return {"id": seen["hook"], "seen_at": seen["seen_at"], "current": seen["hook"] == SHIPPED_HOOK}


def _monotonic() -> float:  # a seam for tests
    return time.monotonic()


class CannotCheck(Exception):
    """The database cannot be read, so nobody knows whether this token or person is allowed. Never let them in on it."""


def cannot_check() -> JSONResponse:
    """The answer to CannotCheck for anything but a page."""
    return JSONResponse({"error": UNAVAILABLE}, status_code=503, headers={**NO_STORE, **RETRY_AFTER})


class AccountStore(Protocol):
    """The part of db.store.Store this module uses; tests pass a fake."""

    def account_snapshot(self, issuer: str | None) -> tuple[list[tuple[int, str, bytes]], list[str]]: ...

    def portal_snapshot(self, issuer: str) -> tuple[list[str], list[str]]: ...

    def touch_tokens(self, database: dict[int, float], environment: dict[str, float]) -> None: ...

    def create_token(self, name: str, digest: bytes, actor: dict, active_max: int) -> int | None: ...

    def revoke_token(self, token_id: int, actor: dict) -> str | None: ...

    def list_tokens(self) -> tuple[list[dict], dict[str, str]]: ...

    def hook_versions(self) -> dict[str, dict]: ...

    def record_sign_in(self, issuer: str, subject: str, name: str | None, email: str | None, email_verified: bool,
                       idp_admin: str) -> int: ...

    def roles_of(self, issuer: str, subject: str) -> set[str]: ...

    def list_people(self) -> list[dict]: ...

    def person(self, person_id: int) -> dict | None: ...

    def set_role(self, person_id: int, role: str, grant: bool, actor: dict) -> bool | None: ...

    def forget_person(self, person_id: int, actor: dict) -> bool: ...

    def audit(self, limit: int = AUDIT_DEFAULT) -> list[dict]: ...


@dataclass(frozen=True)
class Actor:
    """The administrator making a request: an environment token's name, or a signed-in person and why their session
    is an administrator's (oidc.SESSION_VIAS, "" for a cookie from before)."""

    token: str | None = None
    subject: str | None = None
    name: str = ""
    via: str = ""

    def for_store(self, issuer: str | None) -> dict:
        if self.token:
            return {"token": self.token}
        return {"issuer": issuer, "subject": self.subject, "name": self.name}

    @property
    def label(self) -> str:
        """For a log line: the token name or the subject, never a token."""
        return self.token or self.subject or "unknown"

    @property
    def how(self) -> str:
        return "token" if self.token else "oidc"


@dataclass(frozen=True)
class _Copy:
    tokens: tuple[tuple[int, str, bytes], ...]  # (id, name, sha256 digest) of the active database tokens
    admins: frozenset[str]  # subjects at the configured issuer with the admin role
    at: float  # _monotonic() of the read
    people: frozenset[str] = frozenset()  # with the portal on: subjects at the issuer recorded in people
    members: frozenset[str] = frozenset()  # with the portal on: those with the member role


class Accounts:
    """Database tokens, roles and the cache in front of them, for one process.

    `get_store` opens the store (server.OneStore.get); `env_tokens` maps each environment token name to the variable
    that defines it; `admins` are the COMMONBOOK_ADMINS names; `oidc` is the sign-in's configuration, None without one;
    `check_tokens` is False when the server runs without bearer tokens, so a database token would never be asked for;
    `portal` is True when the portal is on, so the page offers its "member" role.
    """

    def __init__(self, get_store: Callable[[], AccountStore], env_tokens: Mapping[str, str],
                 admins: frozenset[str] = frozenset(), oidc: oidc_mod.OidcConfig | None = None,
                 check_tokens: bool = True, portal: bool = False):
        self._get_store = get_store
        self.env_tokens = dict(env_tokens)
        self.admins = admins
        self.oidc = oidc
        self.issuer = oidc.issuer if oidc is not None else None
        self.check_tokens = check_tokens
        self.portal = portal
        self._lock = threading.Lock()
        self._copy: _Copy | None = None
        self._generation = 0  # raised by every change made here: a read that started before it is not kept
        self._loading: tuple[asyncio.AbstractEventLoop, asyncio.Future] | None = None
        self._failed_at: float | None = None
        self._used_db: dict[int, float] = {}
        self._used_env: dict[str, float] = {}
        self._flushed_at = _monotonic()
        self._ignored: set[str] = set()

    # ---------- the copy ----------
    def _flush(self, store: AccountStore) -> None:
        """Write the noted last-used times when LAST_USED_SECONDS have passed; on failure they wait for the next
        time."""
        with self._lock:
            if _monotonic() - self._flushed_at < LAST_USED_SECONDS or not (self._used_db or self._used_env):
                return
            self._flushed_at = _monotonic()
            database, environment = self._used_db, self._used_env
            self._used_db, self._used_env = {}, {}
        try:
            store.touch_tokens(database, environment)
        except Exception as e:
            _failed("could not write when tokens were last used", e)
            with self._lock:
                for key, at in database.items():
                    self._used_db[key] = max(at, self._used_db.get(key, 0.0))
                for name, at in environment.items():
                    self._used_env[name] = max(at, self._used_env.get(name, 0.0))

    def _load(self) -> None:
        """Read the active database tokens and the admin roles (runs in a worker thread; never raises)."""
        with self._lock:
            generation = self._generation
        try:
            store = self._get_store()
            self._flush(store)
            tokens, admins = store.account_snapshot(self.issuer)
            people, members = store.portal_snapshot(self.issuer) if self.portal and self.issuer else ([], [])
        except Exception as e:
            with self._lock:
                self._failed_at = _monotonic()
            _failed("could not read the database tokens and roles", e)
            return
        kept = []
        for token_id, name, digest in tokens:
            if name in self.env_tokens:
                if name not in self._ignored:
                    self._ignored.add(name)
                    log.warning("accounts: database token %s (id %d) is ignored: the environment has a token of that "
                                "name; revoke one of the two", name, token_id)
                continue
            kept.append((token_id, name, digest))
        with self._lock:
            self._failed_at = None
            if generation == self._generation:
                self._copy = _Copy(tuple(kept), frozenset(admins), _monotonic(), frozenset(people), frozenset(members))

    def _start_load(self) -> asyncio.Future | None:
        """The read in progress, a new one, or None while the last failed read is less than CACHE_SECONDS ago."""
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._loading is not None and self._loading[0] is loop and not self._loading[1].done():
                return self._loading[1]
            if self._failed_at is not None and _monotonic() - self._failed_at < CACHE_SECONDS:
                return None
            future = loop.run_in_executor(None, self._load)
            self._loading = (loop, future)
            return future

    async def _current(self) -> _Copy:
        """A copy younger than STALE_SECONDS, read again first when it is older than CACHE_SECONDS; CannotCheck when
        there is none."""
        copy = self._copy
        if copy is None or _monotonic() - copy.at >= CACHE_SECONDS:
            future = self._start_load()
            if future is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(future), WAIT_SECONDS)
                except TimeoutError:
                    pass  # the read goes on; this request uses what there is
            copy = self._copy
        if copy is None or _monotonic() - copy.at >= STALE_SECONDS:
            raise CannotCheck()
        return copy

    @staticmethod
    def _missing(copy: _Copy) -> None:
        """The copy does not have what was asked for. CannotCheck when it should have been read again: a token or a
        person added since would be missing from it too."""
        if _monotonic() - copy.at >= CACHE_SECONDS:
            raise CannotCheck()

    def changed(self, token_id: int | None = None, subject: str | None = None, forgotten: bool = False) -> None:
        """After a change made here: take a revoked token, a role or a removed person out of the copy now, and read it
        again on the next request. `subject` loses both roles until that read; `forgotten` also its people entry."""
        gone = {subject} if subject else set()
        with self._lock:
            self._generation += 1
            copy = self._copy
            if copy is None:
                return
            self._copy = _Copy(tuple(t for t in copy.tokens if t[0] != token_id), copy.admins - gone,
                               min(copy.at, _monotonic() - CACHE_SECONDS),
                               copy.people - gone if forgotten else copy.people, copy.members - gone)

    # ---------- the request path ----------
    async def token_name(self, presented: bytes) -> str | None:
        """The name of the active database token whose sha256 is `presented`, or None; CannotCheck when nobody can
        tell. Every hash in the copy is compared, in constant time, with no early exit."""
        if not self.check_tokens:
            return None
        copy = await self._current()
        match = None
        for token_id, name, digest in copy.tokens:
            if hmac.compare_digest(presented, digest) and match is None:
                match = (token_id, name)
        if match is None:
            self._missing(copy)
            return None
        self.note_use(db=match[0])
        return match[1]

    def note_use(self, env: str | None = None, db: int | None = None) -> None:
        """Remember that a token was used; written later (LAST_USED_SECONDS)."""
        now = time.time()
        with self._lock:
            if env is not None:
                self._used_env[env] = now
            if db is not None:
                self._used_db[db] = now
            due = _monotonic() - self._flushed_at >= LAST_USED_SECONDS
        if due:
            try:
                self._start_load()  # the read writes the times first; nobody waits for it
            except RuntimeError:
                pass  # no event loop in this thread: the next request's read writes them

    async def session_holds(self, session: oidc_mod.Session) -> bool:
        """False for a session that rests on a role the person no longer has; CannotCheck when nobody can tell."""
        if session.via != "role":
            return True
        copy = await self._current()
        if session.sub in copy.admins:
            return True
        self._missing(copy)
        return False

    async def person_allowed(self, sub: str, allowed: Callable[[bool, bool], bool]) -> bool:
        """For the portal's member sessions: whether the person at the configured issuer is recorded in people and
        `allowed` says yes to (holds the member role, holds the admin role). CannotCheck when nobody can tell."""
        copy = await self._current()
        if sub in copy.people and allowed(sub in copy.members, sub in copy.admins):
            return True
        self._missing(copy)
        return False

    # ---------- sign-in ----------
    def after_sign_in(self, login: oidc_mod.OidcLogin, done: oidc_mod.Finished) -> oidc_mod.Finished:
        """Record who signed in, and give a session to someone whose admin role is in Commonbook. Runs in a worker
        thread. A failure to record is logged and noted in the result (`recorded`), for the portal. CannotCheck when
        the roles of someone who is not an administrator otherwise cannot be read."""
        issuer = login.config.issuer
        try:
            store = self._get_store()
        except Exception as e:
            _failed("could not record a sign-in", e)
            if done.session is None:
                raise CannotCheck() from None
            return replace(done, recorded=False)
        try:
            store.record_sign_in(issuer, done.sub, done.name or None, done.email, done.email_verified,
                                 done.via if done.session is not None else "")
        except Exception as e:
            _failed("could not record a sign-in", e)
            done = replace(done, recorded=False)
        else:
            if self.portal:
                self.changed()  # the next request reads the people again, so a new member's session holds at once
        if done.session is not None:
            return done
        try:
            roles = store.roles_of(issuer, done.sub)
        except Exception as e:
            _failed("could not read the roles of a person who signed in", e)
            raise CannotCheck() from None
        if "admin" not in roles:
            return done
        made = login.issue(done.sub, done.name, "role", done.email, done.email_verified, done.groups, done.to,
                           done.back)
        return replace(made, recorded=done.recorded)

    # ---------- what the page shows ----------
    def store(self) -> AccountStore:
        return self._get_store()

    def pending_env_use(self) -> dict[str, float]:
        with self._lock:
            return dict(self._used_env)


def _failed(what: str, e: BaseException) -> None:
    """Log a failed store call by the kind of error only: a database error's message may quote what it was given (a
    name, an e-mail address, a token's hash), and the log is read by more people than the database."""
    log.warning("accounts: %s (%s)", what, type(e).__name__)


def _refuse(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=NO_STORE)


def check_name(name: object, env_tokens: Mapping[str, str]) -> str:
    """A new token's name, or ValueError (status 400) / LookupError (status 409) with the reason."""
    if not isinstance(name, str) or not AGENT_NAME.fullmatch(name):
        raise ValueError("name must be 1 to 64 letters, digits, '.', '_' or '-', starting with a letter or digit")
    if name in env_tokens:
        raise LookupError(f"{name} is a token in {env_tokens[name]}; tokens from the environment cannot be changed "
                          f"here, and a name can be in one place only")
    if name in RESERVED_NAMES:
        raise LookupError(f"{name} is reserved for the token in COMMONBOOK_MCP_TOKEN")
    return name


def add_routes(server, accounts: Accounts, caller: Callable[[Request], tuple[str, str] | JSONResponse],
               json_body: Callable[[Request, int], Awaitable[tuple[object, Response | None]]], session_key: str) -> Callable[[Request], Actor | JSONResponse]:
    """The admin API for tokens, people, administrators and the audit, under /admin/api. Returns its check of who
    asks (the Actor, or the refusal), for the page's other routes. `caller` is the admin
    page's own check (an administrator's bearer token, or an administrator's session with the page's Origin and a JSON
    Content-Type on a change); `json_body` reads a capped JSON body; `session_key` is where AdminSessions put the
    session in the scope."""
    issuer = accounts.issuer

    def actor_of(request: Request) -> Actor | JSONResponse:
        found = caller(request)
        if isinstance(found, JSONResponse):
            found.headers["Cache-Control"] = "no-store"
            return found
        who, how = found
        if how == "token":
            return Actor(token=who)
        session = request.scope.get(session_key)
        if not isinstance(session, oidc_mod.Session):
            return _refuse("unauthorized", 401)
        return Actor(subject=session.sub, name=session.name, via=session.via)

    async def body_of(request: Request, keys: frozenset[str]) -> dict | JSONResponse:
        body, refusal = await json_body(request, BODY_MAX)
        if refusal is not None:
            refusal.headers["Cache-Control"] = "no-store"
            return refusal  # type: ignore[return-value]  # json_body only refuses with a JSONResponse
        if not isinstance(body, dict) or set(body) != keys:
            return _refuse(f"send a JSON object with exactly: {', '.join(sorted(keys))}", 400)
        return body

    async def in_store(action: Callable[..., object], *args: object) -> object:
        return await run_in_threadpool(action, *args)

    def is_self(actor: Actor, person: dict) -> bool:
        return actor.subject is not None and person["issuer"] == issuer and person["subject"] == actor.subject

    # ---------- tokens ----------
    @server.custom_route(TOKENS_PATH, methods=["GET"], include_in_schema=False)
    async def list_tokens(request: Request) -> JSONResponse:
        actor = actor_of(request)
        if isinstance(actor, JSONResponse):
            return actor
        pending = accounts.pending_env_use()
        try:
            database, usage = await in_store(lambda: accounts.store().list_tokens())  # type: ignore[misc]
            hooks: dict = await in_store(lambda: accounts.store().hook_versions())  # type: ignore[assignment]
            available = True
        except Exception as e:
            _failed("could not list the database tokens", e)
            database, usage, hooks, available = [], {}, {}, False
        rows = []
        for name, variable in accounts.env_tokens.items():
            times = [datetime.fromisoformat(usage[name])] if usage.get(name) else []
            if name in pending:
                times.append(datetime.fromtimestamp(pending[name], UTC))
            rows.append({"name": name, "source": "environment", "defined_in": variable, "admin": name in accounts.admins,
                         "last_used_at": max(times).isoformat() if times else None, "hook": hook_of(hooks.get(name))})
        for token in database:
            rows.append({**token, "source": "database", "admin": False,
                         "hook": hook_of(hooks.get(token["name"]), token["created_at"], token["revoked_at"]),
                         "ignored": token["revoked_at"] is None and token["name"] in accounts.env_tokens})
        answer: dict[str, object] = {"tokens": rows, "can_create": accounts.check_tokens, "database": available}
        if not available:
            answer["error"] = UNAVAILABLE
        return JSONResponse(answer, headers=NO_STORE)

    @server.custom_route(TOKENS_PATH, methods=["POST"], include_in_schema=False)
    async def create_token(request: Request) -> JSONResponse:
        actor = actor_of(request)
        if isinstance(actor, JSONResponse):
            return actor
        body = await body_of(request, frozenset({"name"}))
        if isinstance(body, JSONResponse):
            return body
        try:
            name = check_name(body["name"], accounts.env_tokens)
        except ValueError as e:
            return _refuse(str(e), 400)
        except LookupError as e:
            return _refuse(str(e.args[0]), 409)
        if not accounts.check_tokens:
            return _refuse("this server runs without bearer tokens, so it would not check a token made here; set "
                           "COMMONBOOK_MCP_TOKENS first", 409)
        raw = secrets.token_hex(TOKEN_BYTES)
        digest = hashlib.sha256(raw.encode()).digest()
        try:
            token_id = await in_store(lambda: accounts.store().create_token(name, digest, actor.for_store(issuer),
                                                                            ACTIVE_TOKENS_MAX))
        except TokenLimit as e:
            return _refuse(str(e), 409)
        except Exception as e:
            _failed("could not create a token", e)
            return _refuse(UNAVAILABLE, 503)
        if token_id is None:
            return _refuse(f"an active token named {name} exists; revoke it first", 409)
        accounts.changed()
        log.info("accounts: admin=%s via=%s created token name=%s id=%s", actor.label, actor.how, name, token_id)
        return JSONResponse({"id": token_id, "name": name, "token": raw, "notice": NEW_TOKEN_NOTICE}, status_code=201,
                            headers=NO_STORE)

    @server.custom_route(TOKENS_PATH + "/{token_id:int}/revoke", methods=["POST"], include_in_schema=False)
    async def revoke_token(request: Request) -> JSONResponse:
        actor = actor_of(request)
        if isinstance(actor, JSONResponse):
            return actor
        token_id = int(request.path_params["token_id"])
        try:
            name = await in_store(lambda: accounts.store().revoke_token(token_id, actor.for_store(issuer)))
        except Exception as e:
            _failed("could not revoke a token", e)
            return _refuse(UNAVAILABLE, 503)
        if name is None:
            return _refuse("there is no active database token with this id; tokens from the environment are revoked "
                           "by removing them there", 404)
        accounts.changed(token_id=token_id)
        log.info("accounts: admin=%s via=%s revoked token name=%s id=%d", actor.label, actor.how, name, token_id)
        return JSONResponse({"ok": True}, headers=NO_STORE)

    # ---------- people ----------
    def person_row(person: dict, actor: Actor) -> dict:
        return {k: person[k] for k in ("id", "name", "email", "email_verified", "idp_admin", "first_seen",
                                       "last_sign_in", "roles", "granted")} | {"me": is_self(actor, person),
                                                                    "current_issuer": person["issuer"] == issuer}

    @server.custom_route(PEOPLE_PATH, methods=["GET"], include_in_schema=False)
    async def list_people(request: Request) -> JSONResponse:
        actor = actor_of(request)
        if isinstance(actor, JSONResponse):
            return actor
        try:
            people = await in_store(lambda: accounts.store().list_people())
        except Exception as e:
            _failed("could not list people", e)
            return _refuse(UNAVAILABLE, 503)
        return JSONResponse({"people": [person_row(p, actor) for p in people], "roles": list(ROLES),  # type: ignore[union-attr]
                             "oidc": accounts.oidc is not None, "portal": accounts.portal}, headers=NO_STORE)

    async def change_person(request: Request, change: str) -> JSONResponse:
        actor = actor_of(request)
        if isinstance(actor, JSONResponse):
            return actor
        role = None
        if change in ("grant", "revoke"):
            body = await body_of(request, frozenset({"role"}))
            if isinstance(body, JSONResponse):
                return body
            role = body["role"]
            if role not in ROLES:
                return _refuse(f"role must be one of {', '.join(ROLES)}", 400)
        person_id = int(request.path_params["person_id"])
        try:
            person = await in_store(lambda: accounts.store().person(person_id))
        except Exception as e:
            _failed("could not read a person", e)
            return _refuse(UNAVAILABLE, 503)
        if person is None:
            return _refuse("there is no such person", 404)
        if is_self(actor, person):  # type: ignore[arg-type]  # any session; a token administrator has no person
            return _refuse(SELF_CHANGE, 409)
        try:
            if change == "forget":
                done = await in_store(lambda: accounts.store().forget_person(person_id, actor.for_store(issuer)))
            else:
                done = await in_store(lambda: accounts.store().set_role(person_id, role, change == "grant",  # type: ignore[arg-type]
                                                                        actor.for_store(issuer)))
        except Exception as e:
            _failed("could not change a person", e)
            return _refuse(UNAVAILABLE, 503)
        if done is None or (change == "forget" and done is False):
            return _refuse("there is no such person", 404)
        if change != "grant":
            accounts.changed(subject=person["subject"] if person["issuer"] == issuer else None,  # type: ignore[index]
                             forgotten=change == "forget")
        else:
            accounts.changed()
        log.info("accounts: admin=%s via=%s %s person=%d role=%s changed=%s", actor.label, actor.how, change, person_id,
                 role or "-", done)
        return JSONResponse({"ok": True, "changed": bool(done)}, headers=NO_STORE)

    @server.custom_route(PEOPLE_PATH + "/{person_id:int}/grant", methods=["POST"], include_in_schema=False)
    async def grant_role(request: Request) -> JSONResponse:
        return await change_person(request, "grant")

    @server.custom_route(PEOPLE_PATH + "/{person_id:int}/revoke", methods=["POST"], include_in_schema=False)
    async def revoke_role(request: Request) -> JSONResponse:
        return await change_person(request, "revoke")

    @server.custom_route(PEOPLE_PATH + "/{person_id:int}/forget", methods=["POST"], include_in_schema=False)
    async def forget_person(request: Request) -> JSONResponse:
        return await change_person(request, "forget")

    # ---------- who the administrators are ----------
    @server.custom_route(ADMINISTRATORS_PATH, methods=["GET"], include_in_schema=False)
    async def administrators(request: Request) -> JSONResponse:
        actor = actor_of(request)
        if isinstance(actor, JSONResponse):
            return actor
        cfg = accounts.oidc
        answer: dict[str, object] = {
            "tokens": [{"name": n, "defined_in": ADMINS_ENV} for n in sorted(accounts.admins)],
            "groups": sorted(cfg.admin_groups) if cfg else [], "groups_claim": cfg.groups_claim if cfg else None,
            "emails": sorted(cfg.admin_emails) if cfg else [], "oidc": cfg is not None, "database": True}
        try:
            people = await in_store(lambda: accounts.store().list_people())
        except Exception as e:
            _failed("could not list people", e)
            people = []
            answer.update(database=False, error=UNAVAILABLE)
        rows = []
        for p in people:  # type: ignore[union-attr]
            current = p["issuer"] == issuer
            reasons = ([p["idp_admin"]] if p["idp_admin"] and current else []) + \
                      (["role"] if "admin" in p["roles"] and current else [])
            if reasons:
                row = {"id": p["id"], "name": p["name"], "email": p["email"], "via": reasons,
                       "last_sign_in": p["last_sign_in"], "me": is_self(actor, p)}
                if "role" in reasons:  # the exception: it outlasts removal from the provider's group
                    grant = p.get("granted", {}).get("admin") or {}
                    row["role_granted"] = {"by": grant.get("by"), "at": grant.get("at")}
                rows.append(row)
        answer["people"] = rows
        return JSONResponse(answer, headers=NO_STORE)

    # ---------- the audit ----------
    @server.custom_route(AUDIT_PATH, methods=["GET"], include_in_schema=False)
    async def audit(request: Request) -> JSONResponse:
        actor = actor_of(request)
        if isinstance(actor, JSONResponse):
            return actor
        raw = request.query_params.get("limit", str(AUDIT_DEFAULT))
        if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= AUDIT_MAX:
            return _refuse(f"limit must be a whole number from 1 to {AUDIT_MAX}", 400)
        try:
            entries = await in_store(lambda: accounts.store().audit(int(raw)))
        except Exception as e:
            _failed("could not read the audit", e)
            return _refuse(UNAVAILABLE, 503)
        return JSONResponse({"entries": entries}, headers=NO_STORE)

    return actor_of
