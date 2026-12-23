# SPDX-License-Identifier: AGPL-3.0-or-later
"""The organisation's own MCP registry: the shared MCP servers with a server.json, for programs that read one.

A read-only part of the MCP registry API v0.1 (modelcontextprotocol/registry, docs/reference/api): GET /v0.1/servers with
limit, cursor, search, updated_since, version and include_deleted, and GET /v0.1/servers/{serverName}/versions, .../latest
and .../{version}, with the server name URL-encoded. There is no route that publishes, changes or removes anything.

What is listed comes from the default branch of the shared repository only, where an approval puts it: every folder
mcps/<name>/ with an MCP.md and a server.json that keeps the rules of a proposal (share.server_json_of). The index is not
used, so a server that the indexer found elsewhere is never here. Only the version that is shared now is listed.

The list is kept in memory, as text that only has to be put together. After FRESH_SECONDS the forge is asked whether the
branch moved, and only what changed is read
again. An approval, withdrawal or restore on this server drops the list (forget), so it counts at once. When the forge does
not answer, the last list is served until it is STALE_SECONDS old, and after that the answer is 503: never an empty list.
Only a branch that was read, or a repository that the forge itself calls empty, gives a list without servers.

A look at the forge has READ_SECONDS and goes on when the requests that wait for it give up, so a slow forge delays the
first list and does not prevent it. When a server was approved is looked up after the list is there; until it is known, and
when it cannot be known, the dates are left out.

Off unless COMMONBOOK_REGISTRY is "token" (a Commonbook token, as for every other route) or "open" (no token: everybody who
can reach the server reads the list, and so does every website such a person visits, because of the CORS headers that
GitHub asks for).
"""
from __future__ import annotations

import base64
import http.client
import json
import logging
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime

import anyio
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..sources import share

log = logging.getLogger("commonbook.registry")

MODE_ENV = "COMMONBOOK_REGISTRY"
MODES = ("token", "open")
SERVERS_PATH = "/v0.1/servers"
OFFICIAL = "io.modelcontextprotocol.registry/official"  # the key of the fields a registry adds to an entry
LIMIT_DEFAULT, LIMIT_MAX = 30, 100  # as in the official registry
PAGE_MAX = 256 * 1024  # characters of servers on one page; a page with more ends earlier, so no request costs much
FRESH_SECONDS = 10.0  # how old the list may be before the forge is asked again
WAIT_SECONDS = 5.0  # how long a request waits for the forge
POLL_SECONDS = 0.05  # how often a waiting request looks whether the list is there
WAITING_MAX = 50  # requests that wait at the same time, signed in and anonymous each; one more gets what there is, or a 503
READ_SECONDS = 60.0  # how long one look at the forge may take, and as long again for the dates
DATES_SECONDS = 1.0  # how long a request waits for the dates of a list that is there
RETRY_SECONDS = 5.0  # after a failure, this long before the forge is asked again
STALE_SECONDS = 300.0  # how old a list may be when the forge does not answer
LOG_PAGES = 10  # pages of commits (at most 50 each) looked through for when a server was approved
# What GitHub asks for on these paths, https://docs.github.com/en/copilot (Configure an MCP registry).
CORS = [(b"access-control-allow-origin", b"*"), (b"access-control-allow-methods", b"GET, OPTIONS"),
        (b"access-control-allow-headers", b"Authorization, Content-Type")]
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_REST = re.compile(r"([^/]+/[^/]+)/versions(?:/(.+))?")
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)")


class Unavailable(Exception):
    """There is no list that can be trusted now."""


def load_mode(env: Mapping[str, str] | None = None) -> str:
    """"token", "open", or "" when the registry is off. Any other value is a ValueError, so nobody opens it by a guess."""
    value = ((os.environ if env is None else env).get(MODE_ENV) or "").strip()
    if value not in ("", "off", *MODES):
        raise ValueError(f"{MODE_ENV} must be off, token (programs send a Commonbook token) or open (everybody who can reach "
                         "the server reads the list without a token)")
    return "" if value == "off" else value


def _utc(at: str) -> datetime:
    """A date and time with its zone (RFC 3339); ValueError for anything else."""
    if not _TIME.fullmatch(at):
        raise ValueError("not an RFC 3339 time")
    return datetime.fromisoformat(at).astimezone(UTC)


@dataclass(frozen=True)
class Listed:
    """One server of the list, with its server.json as text, so an answer is put together and not made again."""
    folder: str  # in mcps/
    name: str
    version: str
    text: str
    approved: str = ""  # when, in UTC; "" when that is not known (yet)

    @property
    def key(self) -> str:
        """What the list is sorted and paged by."""
        return self.name.lower()

    def answer(self) -> str:
        """Its ServerResponse. A date that is not known is left out: the format does not need it."""
        meta: dict[str, object] = {"status": "active", "isLatest": True}
        if self.approved:
            meta |= dict.fromkeys(("statusChangedAt", "publishedAt", "updatedAt"), self.approved)
        return f'{{"server":{self.text},"_meta":{json.dumps({OFFICIAL: meta}, separators=(",", ":"))}}}'


class _Read:
    """One look at the forge, in a thread of its own."""

    def __init__(self, generation: int):
        self.generation, self.began = generation, time.monotonic()


class Registry:
    def __init__(self, target: share.Target):
        self._target = target
        self._lock = threading.Lock()  # of what follows
        self._entries: list[Listed] | None = None
        self._seen = 0.0  # when the look at the forge that gave them began (time.monotonic)
        self._stored = 0.0  # when they came in
        self._tip = ""  # the last commit that was read, also after forget()
        self._failed: float | None = None  # when the forge last failed; None when it answered since
        self._generation = 0  # counts forget(): a look that began before it is not kept
        self._reading: _Read | None = None
        self._dating = ""  # the commit for which the dates are being looked up
        self._dated = ""  # and the last one for which they were
        self._waiting = {True: 0, False: 0}  # signed in or not -> requests that wait; only the event loop touches it
        # Learned by object id and commit, which never mean something else, so a look that fails half-way is not for nothing.
        self._servers: dict[str, tuple[str, str, str] | None] = {}
        self._merged: dict[str, str] = {}  # commit -> when it was merged; "" when no merge brought it

    def forget(self) -> None:
        """Drop the list: something was approved, withdrawn or put back."""
        with self._lock:
            self._entries, self._failed, self._reading, self._dating, self._dated = None, None, None, "", ""
            self._generation += 1

    async def entries(self, signed_in: bool = False) -> list[Listed]:
        """Every listed server, by name. A look at the forge goes on when this caller stops waiting, so a slow forge gives the
        list to the next one. Unavailable when there is no list, or only one that is too old. Requests that are `signed_in`
        have places of their own to wait in, which no anonymous request can take."""
        asked = time.monotonic()
        self._waiting[signed_in] += 1
        try:
            return await self._wait(asked, self._waiting[signed_in] <= WAITING_MAX)
        finally:
            self._waiting[signed_in] -= 1

    async def _wait(self, asked: float, may_wait: bool) -> list[Listed]:
        while True:
            now = time.monotonic()
            with self._lock:
                kept = self._entries
                if kept is not None and (now - self._seen < FRESH_SECONDS or self._seen >= asked):
                    # the dates come a moment later: wait for them, but never long
                    if not self._dating or now - self._stored >= DATES_SECONDS:
                        return kept
                elif self._reading is None and (
                        self._failed is None or (self._failed < asked and now - self._failed >= RETRY_SECONDS)):
                    read = _Read(self._generation)
                    try:
                        threading.Thread(target=self._look, args=(read,), name="commonbook-registry", daemon=True).start()
                    except RuntimeError:  # no thread to be had: nothing is being read, so the next request tries again
                        log.warning("the MCP registry could not start a thread to read the shared repository")
                        break
                    self._reading = read  # the thread needs the lock before it looks at this
                elif self._reading is None or now - self._reading.began >= WAIT_SECONDS:
                    break  # it failed a moment ago, or others waited long enough for it already
            if not may_wait or now - asked >= WAIT_SECONDS:
                break
            await anyio.sleep(POLL_SECONDS)
        if kept is None or now - self._seen >= STALE_SECONDS:
            raise Unavailable
        return kept

    def _look(self, read: _Read) -> None:
        """Read the list once and keep it, then look up its dates."""
        found, known, tip, dates = None, None, "", False
        try:
            target = share._within(self._target, READ_SECONDS)
            with self._lock:
                known, last = self._entries, self._tip
            tip = share.certain_tip(target)
            if last and not tip:
                raise ValueError("the repository had commits and is empty now")
            found = known if known is not None and tip == last else self._listed(target, tip) if tip else []
        except (OSError, ValueError, http.client.HTTPException, share.ShareError) as e:  # TimeoutError is an OSError
            log.warning("the MCP registry could not read the shared repository: %s", type(e).__name__)
        finally:  # also after an error nobody thought of: the next request may look again
            with self._lock:
                if self._reading is read:
                    self._reading = None
                    self._failed = time.monotonic() if found is None else None
                    if found is not None:
                        if found is known and self._entries is not None:
                            found = self._entries  # the same list, which may have its dates by now
                        self._entries, self._seen, self._stored, self._tip = found, read.began, time.monotonic(), tip
                    dates = bool(found) and any(not e.approved for e in found or ()) and tip not in (self._dating, self._dated)
                    if dates:
                        self._dating = tip
        if dates:
            self._look_up_dates(tip, read.generation)

    def _listed(self, target: share.Target, tip: str) -> list[Listed]:
        files = share.server_files(target, tip, {})
        known = self._servers

        def learn(oid: str) -> None:
            data = share._server_at(target, oid)
            if data is None:
                log.warning("the MCP registry leaves out mcps/%s: its server.json breaks a rule",
                            next(name for name, there in files.items() if there == oid))
            known[oid] = None if data is None else (
                data["name"], data["version"], json.dumps(data, ensure_ascii=False, separators=(",", ":")))

        with ThreadPoolExecutor(share.LOOK_WORKERS, thread_name_prefix="commonbook-registry") as pool:
            list(pool.map(learn, [oid for oid in set(files.values()) if oid not in known]))
        self._servers = {oid: known[oid] for oid in files.values()}
        usable = {name: found for name, oid in files.items() if (found := known[oid]) is not None}
        names = Counter(found[0].lower() for found in usable.values())
        for name in [name for name, found in usable.items() if names[found[0].lower()] > 1]:
            log.warning("the MCP registry leaves out mcps/%s: another shared MCP server has the same server name", name)
            del usable[name]
        return sorted((Listed(name, *found) for name, found in usable.items()), key=lambda e: e.key)

    def _look_up_dates(self, tip: str, generation: int) -> None:
        """Add to the list when each server was approved: the date of the merge that brought its newest server.json. The list
        does not wait for this and never fails on it."""
        dates: dict[str, str] | None = None
        try:
            with self._lock:
                wanted = [entry.folder for entry in self._entries or []]
            dates = self._dates(share._within(self._target, READ_SECONDS), tip, wanted)
        except (OSError, ValueError, http.client.HTTPException, share.ShareError) as e:
            log.warning("the MCP registry could not look up when its servers were approved: %s", type(e).__name__)
        finally:
            with self._lock:
                if self._generation == generation and self._dating == tip:
                    self._dating = ""
                    if dates is not None and self._entries is not None and self._tip == tip:
                        self._dated = tip
                        self._entries = [replace(e, approved=dates.get(e.folder, "")) for e in self._entries]

    def _dates(self, target: share.Target, tip: str, folders: list[str]) -> dict[str, str]:
        """When the server.json of each folder was approved. Only a merge into the default branch tells that, so the commits
        of that branch are followed from the last one back. A file that somebody pushed, or that was approved more than
        LOG_PAGES pages of commits ago, has no date: that of its commit can be earlier than the day it was shared."""
        def newest(folder: str) -> str:
            commits = share._commits(target, f"{share.SHARED['mcp'][0]}/{folder}/{share.SERVER_JSON}", tip)
            return commits[0]["commit"] if commits else ""

        with ThreadPoolExecutor(share.LOOK_WORKERS, thread_name_prefix="commonbook-registry") as pool:
            brought = dict(zip(folders, pool.map(newest, folders), strict=True))
        merged = {commit: at for commit in set(brought.values()) if (at := self._merged.get(commit)) is not None}
        self._merged = merged
        missing = set(brought.values()) - merged.keys() - {""}
        commits: dict[str, tuple[str, list[str]]] = {}
        at = tip
        for page in range(1, LOG_PAGES + 1):
            if not missing or not at:
                break
            more = share.history(target, tip, page)
            commits |= more
            while at in commits:
                when, parents = commits[at]
                if at in missing:  # it is on the branch without a merge
                    merged[at] = ""
                for commit in missing.intersection(parents[1:]):
                    merged[commit] = _utc(when).isoformat(timespec="seconds").replace("+00:00", "Z")
                missing -= {at, *parents[1:]}
                at = parents[0] if parents else ""
            if not more:
                break
        merged |= dict.fromkeys(missing, "")
        return {folder: merged.get(commit, "") for folder, commit in brought.items()}


# ---------- the API ----------
def _refused(status: int, why: str, headers: Mapping[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"error": why}, status_code=status, headers={**HEADERS, **(headers or {})})


def _cursor(name: str) -> str:
    return base64.urlsafe_b64encode(name.lower().encode()).decode().rstrip("=")


def page_of(entries: list[Listed], asked: Mapping[str, str]) -> tuple[list[Listed], bool]:
    """The servers for one request, and whether there are more; ValueError with the reason for a parameter that is not
    valid. An empty parameter counts as absent. A cursor is the name of the last server given, so a list that changes in
    between skips nothing."""
    def given(key: str) -> str:
        return asked.get(key, "").strip()

    limit = LIMIT_DEFAULT
    if given("limit"):
        if not re.fullmatch(r"[0-9]{1,9}", given("limit")) or int(given("limit")) < 1:
            raise ValueError("limit must be a number of 1 or more")
        limit = min(int(given("limit")), LIMIT_MAX)
    if given("include_deleted").lower() not in ("", "true", "false", "1", "0"):
        raise ValueError("include_deleted must be true or false")
    if given("updated_since"):
        try:
            since = _utc(given("updated_since"))
        except ValueError:
            raise ValueError("updated_since must be an RFC 3339 time, for example 2026-12-01T10:00:00Z") from None
        entries = [e for e in entries if not e.approved or _utc(e.approved) >= since]  # not known: it can be newer
    if given("search"):
        entries = [e for e in entries if given("search").lower() in e.key]
    if given("version") not in ("", "latest"):
        entries = [e for e in entries if e.version == given("version")]
    if given("cursor"):
        try:
            after = base64.b64decode(given("cursor") + "=" * (-len(given("cursor")) % 4), altchars=b"-_", validate=True).decode()
        except ValueError:
            raise ValueError("cursor is not one that this registry gave") from None
        entries = [e for e in entries if e.key > after]
    size, page = 0, []
    for entry in entries[:limit]:
        size += len(entry.text)
        if page and size > PAGE_MAX:
            break
        page.append(entry)
    return page, len(entries) > len(page)


def _json(text: str) -> Response:
    return Response(text, media_type="application/json", headers=HEADERS)


def _list(page: list[Listed], more: bool = False) -> Response:
    metadata = {"nextCursor": _cursor(page[-1].name), "count": len(page)} if more else {"count": len(page)}
    return _json(f'{{"servers":[{",".join(e.answer() for e in page)}],"metadata":{json.dumps(metadata)}}}')


def add_routes(server: MCPServer, registry: Registry, signed_in: Callable[[Request], bool]) -> None:
    async def answer(request: Request, give: Callable[[list[Listed]], Response]) -> Response:
        try:
            return give(await registry.entries(signed_in(request)))
        except Unavailable:
            return _refused(503, "the registry cannot read its list of servers right now; try again later",
                            {"Retry-After": str(int(RETRY_SECONDS))})

    @server.custom_route(SERVERS_PATH, methods=["GET"], include_in_schema=False)
    async def servers(request: Request) -> Response:
        def give(entries: list[Listed]) -> Response:
            try:
                return _list(*page_of(entries, request.query_params))
            except ValueError as e:
                return _refused(400, str(e))

        return await answer(request, give)

    # The server decodes %2F before it chooses a route, so the name is two parts of the path here.
    @server.custom_route(SERVERS_PATH + "/{rest:path}", methods=["GET"], include_in_schema=False)
    async def versions(request: Request) -> Response:
        asked = _REST.fullmatch(request.path_params["rest"])
        if asked is None:
            return _refused(404, "Not found")
        name, version = asked.groups()

        def give(entries: list[Listed]) -> Response:
            entry = next((e for e in entries if e.name == name), None)
            if entry is None or version not in (None, "latest", entry.version):
                return _refused(404, "Server not found")
            return _json(entry.answer()) if version else _list([entry])

        return await answer(request, give)


class Cors:
    """ASGI wrapper, outside the token check: the CORS headers on every answer below SERVERS_PATH, refusals too, and the
    answer to a browser's OPTIONS, which never carries a token."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == SERVERS_PATH or path.startswith(SERVERS_PATH + "/")):
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *CORS]}
            await send(message)

        if scope["method"] == "OPTIONS":
            await Response(status_code=204)(scope, receive, with_headers)
        else:
            await self.app(scope, receive, with_headers)
