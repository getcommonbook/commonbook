# SPDX-License-Identifier: AGPL-3.0-or-later
"""Guideline confirmations on the admin page, with the portal on: who confirmed which version of each guideline.

GET /admin/api/confirmations answers counts only: per guideline (the portal's current guidelines), how many known
people confirmed the current version, an older version only, or none, how many have not confirmed the current version
(missing: older plus none, the portal's "not confirmed yet"), and how many people confirmed each version.
GET /admin/api/confirmations?guideline=<id> adds, for that one guideline, every known person with their state; the
page shows them only after the administrator asks for a list. GET /admin/api/confirmations.csv?guideline=<id>&state=
<current|older|open|missing|all> is the same list as a CSV file. Both name lists are logged with who asked.

Known people are the ones in the people table at the configured issuer: everyone who signed in at least once. Someone
who never signed in is unknown to Commonbook; the answer says how many people are known instead of guessing a total.
Counts come from the newest ROWS_MAX confirmations; "limited" says when there were more. Who counts, how the rows are
capped and how a CSV cell is defused come from commonbook.confirmations, which the portal's /portal/admin pages use
too, so the two pages always show the same numbers.

Only an administrator reaches these routes (the admin page's own check: a token in COMMONBOOK_ADMINS or an
administrator's session). They only read, so the Origin rule for changes does not come into it.
"""
from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Protocol

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..confirmations import ROWS_MAX as SHARED_ROWS_MAX
from ..confirmations import at_issuer, capped, csv_cell, summarize_confirmations

log = logging.getLogger("commonbook.confirmations")

PATH = "/admin/api/confirmations"
CSV_PATH = PATH + ".csv"
# The paths an administrator's session cookie may reach, for server.ADMIN_SESSION_PATHS (matched against the whole path).
SESSION_PATHS = re.escape(PATH) + r"(?:\.csv)?"
ROWS_MAX = SHARED_ROWS_MAX  # read as ROWS_MAX + 1, to know whether there were more (confirmations.capped)
STATES = ("current", "older", "open")
GROUPS = (*STATES, "missing", "all")  # missing: older or open, everyone without the current version
GUIDELINE_MAX = 255  # a guideline id is a file name; the store caps it at this length too
NO_STORE = {"Cache-Control": "no-store"}
UNAVAILABLE = "the database is unavailable right now; try again later"
CONTENT_UNAVAILABLE = "the portal's content could not be read right now; try again later"
LIMITED_EXPORT = ("there are more than {n} guideline confirmations, so this list could call an early confirmer "
                  "not confirmed; the export is refused until the list can be exact")


class Guideline(Protocol):
    id: str
    title: str
    version: str


class Unavailable(Exception):
    """One of the sources could not be read; the message is safe to show."""


def _states(guidelines: Sequence[Guideline], people: Iterable[dict], rows: Sequence[dict], issuer: str | None
            ) -> tuple[list[dict], dict[str, dict[int, tuple[str, str | None, str | None]]]]:
    """The known people (at `issuer`) and, per guideline id, each known person's (state, version, when). The state
    comes from summarize_confirmations, the one count the portal uses too."""
    known = at_issuer(people, issuer)
    ids = {p["id"] for p in known}
    # Rows come newest first, so the first row per person and version is the latest confirmation of it.
    confirmed: dict[str, dict[int, dict[str, str]]] = {}
    for row in rows:
        person = row.get("person")
        if person in ids:
            confirmed.setdefault(str(row.get("guideline")), {}).setdefault(person, {}).setdefault(
                str(row.get("version")), str(row.get("at")))
    states: dict[str, dict[int, tuple[str, str | None, str | None]]] = {}
    for doc in guidelines:
        counted = summarize_confirmations(doc, rows, known)
        mine = confirmed.get(doc.id, {})
        per: dict[int, tuple[str, str | None, str | None]] = {}
        for p in known:
            versions = mine.get(p["id"], {})
            if p["id"] in counted.current:
                per[p["id"]] = ("current", doc.version, versions.get(doc.version))
            elif p["id"] in counted.older:
                version, at = next(iter(versions.items()))  # the first one seen is the newest
                per[p["id"]] = ("older", version, at)
            else:
                per[p["id"]] = ("open", None, None)
        states[doc.id] = per
    return known, states


def summary(guidelines: Sequence[Guideline], people: Iterable[dict], rows: Sequence[dict], issuer: str | None,
            limited: bool, rows_max: int = ROWS_MAX) -> dict:
    """The counts per guideline, as GET /admin/api/confirmations answers them (`rows` already capped, `limited` when
    there were more). Holds no name."""
    rows = list(rows)
    known, states = _states(guidelines, people, rows, issuer)
    ids = {p["id"] for p in known}
    out = []
    for doc in guidelines:
        per = states[doc.id]
        by_version: dict[str, set[int]] = {}
        for row in rows:
            if str(row.get("guideline")) == doc.id and row.get("person") in ids:
                by_version.setdefault(str(row.get("version")), set()).add(row["person"])
        versions = sorted(({"version": v, "current": v == doc.version, "people": len(who)}
                           for v, who in by_version.items()), key=lambda v: (not v["current"], -v["people"], v["version"]))
        out.append({"id": doc.id, "title": doc.title, "version": doc.version,
                    **{state: sum(1 for s in per.values() if s[0] == state) for state in STATES},
                    "missing": sum(1 for s in per.values() if s[0] != "current"),
                    "versions": versions})
    return {"people_known": len(known), "limited": limited, "rows_max": rows_max, "guidelines": out}


def names(guidelines: Sequence[Guideline], gid: str, people: Iterable[dict], rows: Sequence[dict],
          issuer: str | None) -> list[dict] | None:
    """Every known person with their state for guideline `gid`, people who did not confirm the current version
    first, then by name; None when the portal has no such guideline."""
    doc = next((d for d in guidelines if d.id == gid), None)
    if doc is None:
        return None
    known, states = _states([doc], people, rows, issuer)
    order = {"open": 0, "older": 1, "current": 2}
    listed = []
    for p in known:
        state, version, at = states[gid][p["id"]]
        listed.append({"name": p.get("name") or "", "email": p.get("email") or "", "state": state,
                       "version": version, "at": at})
    return sorted(listed, key=lambda r: (order[r["state"]], r["name"].casefold(), r["email"].casefold()))


def csv_text(doc: Guideline, listed: Sequence[dict]) -> str:
    """The list as CSV: one row per person, with the guideline's id, title and current version."""
    out = io.StringIO()
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(["guideline", "guideline_title", "current_version", "name", "email", "state", "confirmed_version",
                     "confirmed_at"])
    for r in listed:
        writer.writerow([csv_cell(v) for v in (doc.id, doc.title, doc.version, r["name"], r["email"], r["state"],
                                            r["version"] or "", r["at"] or "")])
    return out.getvalue()


def add_routes(server, caller: Callable[[Request], tuple[str, str] | JSONResponse],  # type: ignore[no-untyped-def]
               guidelines: Callable[[], Awaitable[Sequence[Guideline]]],
               rows: Callable[[], Awaitable[Sequence[dict]]],
               people: Callable[[], Awaitable[Sequence[dict]]], issuer: str | None) -> None:
    """The routes on `server` (an MCPServer). `caller` is the admin page's check; `guidelines`, `rows` and `people`
    read the portal's current guidelines, the newest ROWS_MAX + 1 confirmations and everyone who signed in, each
    raising Unavailable when it cannot."""

    def refuse(message: str, status: int) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status, headers=NO_STORE)

    async def read() -> tuple[Sequence[Guideline], list[dict], bool, Sequence[dict]] | JSONResponse:
        try:
            docs, (confirmed, limited), everyone = await guidelines(), capped(await rows(), ROWS_MAX), await people()
        except Unavailable as e:
            return refuse(str(e), 503)
        return docs, confirmed, limited, everyone

    def guideline_of(request: Request) -> str | None | JSONResponse:
        gid = request.query_params.get("guideline")
        if gid is None:
            return None
        if not gid or len(gid) > GUIDELINE_MAX or len(request.query_params.getlist("guideline")) != 1:
            return refuse("guideline must be one guideline id", 400)
        return gid

    @server.custom_route(PATH, methods=["GET"], include_in_schema=False)
    async def confirmations(request: Request) -> JSONResponse:
        found = caller(request)
        if isinstance(found, JSONResponse):
            found.headers["Cache-Control"] = "no-store"
            return found
        gid = guideline_of(request)
        if isinstance(gid, JSONResponse):
            return gid
        data = await read()
        if isinstance(data, JSONResponse):
            return data
        docs, confirmed, limited, everyone = data
        answer = summary(docs, everyone, confirmed, issuer, limited, ROWS_MAX)
        if gid is not None:
            listed = names(docs, gid, everyone, confirmed, issuer)
            if listed is None:
                return refuse("the portal has no guideline with this id", 404)
            doc = next(d for d in docs if d.id == gid)
            answer.update(guideline={"id": doc.id, "title": doc.title, "version": doc.version}, people=listed)
            log.info("confirmations: admin=%s via=%s listed people guideline=%s (%d)", found[0], found[1], gid,
                     len(listed))
        return JSONResponse(answer, headers=NO_STORE)

    @server.custom_route(CSV_PATH, methods=["GET"], include_in_schema=False)
    async def confirmations_csv(request: Request) -> Response:
        found = caller(request)
        if isinstance(found, JSONResponse):
            found.headers["Cache-Control"] = "no-store"
            return found
        gid = guideline_of(request)
        if isinstance(gid, JSONResponse):
            return gid
        if gid is None:
            return refuse("name the guideline: ?guideline=<id>", 400)
        state = request.query_params.get("state", "all")
        if state not in GROUPS or len(request.query_params.getlist("state")) > 1:
            return refuse("state must be one of current, older, open, missing, all", 400)
        data = await read()
        if isinstance(data, JSONResponse):
            return data
        docs, confirmed, limited, everyone = data
        listed = names(docs, gid, everyone, confirmed, issuer)
        if listed is None:
            return refuse("the portal has no guideline with this id", 404)
        if limited:
            # Counted from the newest ROWS_MAX rows only: someone who confirmed long ago would be listed as not
            # confirmed. A file travels without the page's warning, so it is refused rather than marked.
            return refuse(LIMITED_EXPORT.format(n=ROWS_MAX), 409)
        doc = next(d for d in docs if d.id == gid)
        chosen = [r for r in listed
                  if state == "all" or r["state"] == state or (state == "missing" and r["state"] != "current")]
        log.info("confirmations: admin=%s via=%s exported people guideline=%s state=%s (%d)", found[0], found[1], gid,
                 state, len(chosen))
        return Response(csv_text(doc, chosen), media_type="text/csv; charset=utf-8", headers={
            **NO_STORE, "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'attachment; filename="guideline-confirmations.csv"'})
