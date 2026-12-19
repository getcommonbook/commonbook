# SPDX-License-Identifier: AGPL-3.0-or-later
"""Guideline confirmations counted one way, for the portal's /portal/admin pages and the admin page's
/admin/api/confirmations, so the two can never disagree.

Who counts: the people who signed in through the configured identity provider (at_issuer); a confirmation by anyone
else counts nowhere. How many rows: the newest `limit`, read as limit + 1 so that capped() can say whether there were
more (then an early confirmer can be missing and a count of who has not confirmed would be too high). CSV cells that a
spreadsheet would run as a formula are defused (csv_cell). Nothing here reads a request, a store or a repository.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

ROWS_MAX = 10000  # the newest confirmations a page counts

# The characters that make a spreadsheet read a cell as a formula, from the OWASP CSV Injection page
# (https://owasp.org/www-community/attacks/CSV_Injection): = + - @, tab, carriage return, line feed, and the
# full-width forms of = + - @ that some locales (Japanese) also read as formulas.
FORMULA_START = frozenset("=+-@\t\r\n＝＋－＠")


class Guideline(Protocol):
    id: str
    version: str


def csv_cell(value: object) -> str:
    """A CSV cell that a spreadsheet does not run as a formula: a ' goes in front when the cell starts with one of
    FORMULA_START, also after leading whitespace (a spreadsheet may trim it; no-break and ideographic spaces count).
    The csv module quotes separators and doubles quotes, which the same page asks for."""
    text = "" if value is None else str(value)
    for char in text:  # tab, CR and LF are whitespace and formula starts at once
        if char in FORMULA_START:
            return "'" + text
        if not char.isspace():
            break
    return text


def capped(rows: Iterable[dict], limit: int) -> tuple[list[dict], bool]:
    """The newest `limit` rows of a read of limit + 1, and whether there were more."""
    rows = list(rows)
    return rows[:limit], len(rows) > limit


def at_issuer(people: Iterable[object], issuer: str | None) -> list[dict]:
    """The people who signed in through `issuer`, the identity provider this server is configured with."""
    return [p for p in people
            if isinstance(p, dict) and issuer is not None and p.get("issuer") == issuer and isinstance(p.get("id"), int)]


@dataclass(frozen=True)
class ConfirmationSummary:
    """One guideline's confirmations: who confirmed the current version and who only an older one (person ids), and
    the people who have not confirmed the current version (None when the list of people could not be read)."""
    current: frozenset[int]
    older: frozenset[int]
    missing: tuple[dict, ...] | None

    @property
    def none(self) -> int:
        """How many people confirmed no version at all (0 without the list of people)."""
        return 0 if self.missing is None else sum(1 for p in self.missing if p.get("id") not in self.older)


def summarize_confirmations(doc: Guideline, rows: Sequence[dict], people: Sequence[dict] | None) -> ConfirmationSummary:
    """The confirmations of `doc`, counted over the people known at this server's identity provider only (`people`,
    from at_issuer), so that confirmed + not confirmed is the number of people, and a confirmation from another issuer
    counts nowhere. Without the list of people every row counts and `missing` is None."""
    if people is not None:
        known = {p.get("id") for p in people}
        rows = [r for r in rows if r.get("person") in known]
    mine = [r for r in rows if r.get("guideline") == doc.id]
    current = frozenset(r["person"] for r in mine if r.get("version") == doc.version)
    older = frozenset(r["person"] for r in mine) - current
    missing = None if people is None else tuple(p for p in people if p.get("id") not in current)
    return ConfirmationSummary(current, older, missing)
