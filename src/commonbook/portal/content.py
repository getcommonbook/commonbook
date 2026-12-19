# SPDX-License-Identifier: AGPL-3.0-or-later
"""The portal's content: Markdown files with frontmatter in a git repository the organisation owns.

Layout of that repository (other files and folders are ignored, nothing is read recursively):

    index.md              the welcome text on the portal's front page (optional): title, and a short paragraph
    onboarding/*.md       "Start here": one step per file; title, order, done ("Done when: ..."), check
                          ("guidelines": the step is done when every guideline is confirmed, from the confirmations)
    guidelines/*.md       one guideline per file; title, order, summary (one line for the list), updated
                          (YYYY-MM-DD, "Version of ..."), change (what changed, for people who confirmed an older
                          version). The file name is the guideline's id
    faq/*.md              one question per file; question (or title), order, topic; the text is the answer
    news/*.md             hand-written posts; title, date (YYYY-MM-DD)
    connect/*.md          one assistant or tool per file; title, order; {{mcp_url}} and {{public_url}} are filled in

Any file may also say lang (a language tag such as "nl" or "pt-BR") when its text is not in the portal's language.
File names are lower case letters, digits and dashes, ending in .md; at most FILES_MAX per folder and FILE_MAX bytes
each. Frontmatter is read with the indexer's own reader (safe YAML, no aliases, bounded), and only scalar values
count. Only the title and the text make a guideline's version: summary, updated and change can be fixed without
asking anyone to confirm again.

Two sources, one shape: a Gitea repository read through its API with a read token (GiteaSource, the same client and
redirect rules as sharing), or a folder on disk (DirSource: a git checkout, or the starter pack), read with the
indexer's read_inside (no symlinks, regular files only). ContentCache keeps one parsed snapshot for
COMMONBOOK_PORTAL_CACHE_SECONDS; for Gitea a new snapshot is read only when the branch moved, and always at one
commit. When a refresh fails the last good snapshot stays. Each snapshot is turned into HTML once, when it is read
(in a worker thread, never on the event loop), within markdown.FORMAT_MAX and FORMAT_SECONDS: a request only puts
that HTML on a page.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import http.client
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

from ..indexer.detect import _frontmatter, clean_line, clean_text, read_inside
from ..sources import share
from .markdown import Budget, format_doc

log = logging.getLogger("commonbook.portal")

FOLDERS = ("onboarding", "guidelines", "faq", "news", "connect")
HOME = "index.md"
FILE_MAX = 64 * 1024  # bytes
FILES_MAX = 200  # per folder
TITLE_MAX = 200
ORDER_DEFAULT = 1000
RETRY_SECONDS = 30  # after a failed refresh with a snapshot in hand
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\.md")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SHA = re.compile(r"[0-9a-f]{40,64}")
_LANG = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*")
CHECKS = frozenset({"guidelines"})  # what an onboarding step's `check` may name
NOTE_MAX = 500  # characters of a summary, change note or "done when"
# The top heading level of each folder's text where the portal shows it, the order they are formatted in (what
# matters most first, should the budget run out) and what the home page uses ("").
TOP = {"": 2, "guidelines": 2, "onboarding": 3, "connect": 3, "faq": 3, "news": 4}


class ContentUnavailable(Exception):
    """No snapshot of the content could be read."""


@dataclass(frozen=True)
class Doc:
    id: str  # the file name without .md
    title: str  # plain text
    body: str  # Markdown, rendered with portal.markdown
    version: str  # sha256 of title and body: a changed guideline asks for a new confirmation
    order: int = ORDER_DEFAULT
    date: str | None = None  # YYYY-MM-DD, news posts only
    html: str = field(default="", compare=False)  # the body as safe HTML, made once per snapshot (parse)
    summary: str = ""  # guidelines: one line for the list
    updated: str | None = None  # guidelines: YYYY-MM-DD, the day of this version
    change: str = ""  # guidelines: what changed in this version
    done: str = ""  # onboarding: when the step counts as done
    check: str = ""  # onboarding: one of CHECKS, a status the portal computes
    topic: str = ""  # faq: the group heading
    lang: str = ""  # the language of the text, when it differs from the portal's


@dataclass(frozen=True)
class Content:
    home: Doc | None
    onboarding: tuple[Doc, ...]
    guidelines: tuple[Doc, ...]
    faq: tuple[Doc, ...]
    news: tuple[Doc, ...]
    connect: tuple[Doc, ...]
    revision: str
    skipped: tuple[str, ...] = ()  # "folder/file: why", for the log
    read_at: str = ""  # when this snapshot was read (ISO 8601, UTC), for administrators

    def guideline(self, gid: str) -> Doc | None:
        return next((d for d in self.guidelines if d.id == gid), None)


def version_of(title: str, body: str) -> str:
    """The version of a text: what a person confirms. Line endings do not count; frontmatter other than the title
    (order) does not either."""
    text = f"{title}\n{body}".replace("\r\n", "\n").strip()
    return hashlib.sha256(text.encode()).hexdigest()


def _scalar(value: object, limit: int = TITLE_MAX) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, dt.date)):
        return None
    text = value.isoformat() if isinstance(value, dt.date) else str(value)
    return clean_line(text, limit) or None


def _day(value: object) -> str | None:
    """A real day as YYYY-MM-DD, or None."""
    text = _scalar(value)
    if text is None or not _DATE.fullmatch(text):
        return None
    try:
        dt.date.fromisoformat(text)
    except ValueError:
        return None
    return text


def _extras(folder: str, meta: Mapping[str, object]) -> dict[str, str | None]:
    """The optional frontmatter a folder knows, checked; what does not fit is left out."""
    def note(key: str) -> str:
        return _scalar(meta.get(key), NOTE_MAX) or ""

    lang = _scalar(meta.get("lang")) or ""
    out: dict[str, str | None] = {"lang": lang if _LANG.fullmatch(lang) else ""}
    if folder == "guidelines":
        out.update(summary=note("summary"), updated=_day(meta.get("updated")), change=note("change"))
    elif folder == "onboarding":
        check = _scalar(meta.get("check")) or ""
        out.update(done=note("done"), check=check if check in CHECKS else "")
    elif folder == "faq":
        out.update(topic=_scalar(meta.get("topic")) or "")
    return out


def _first_heading(body: str) -> tuple[str | None, str]:
    """The text of a leading "# " heading and the body without it."""
    stripped = body.lstrip("\n")
    first, _, rest = stripped.partition("\n")
    if first.startswith("# "):
        return clean_line(first[2:], TITLE_MAX) or None, rest
    return None, body


def parse_doc(folder: str, name: str, text: str) -> Doc | str:
    """One file as a Doc, or the reason it is skipped."""
    meta, body = _frontmatter(text)
    body = clean_text(body).replace("\r\n", "\n")
    doc_id = name[:-3]
    title = _scalar(meta.get("question") if folder == "faq" and "question" in meta else meta.get("title"))
    if title is None:
        heading, rest = _first_heading(body)
        title, body = (heading, rest) if heading else (doc_id, body)
    order = meta.get("order")
    order = order if isinstance(order, int) and not isinstance(order, bool) and abs(order) < 10**9 else ORDER_DEFAULT
    date = None
    if folder == "news":
        date = _scalar(meta.get("date"))
        if date is None or not _DATE.fullmatch(date):
            return "a news post needs a date (YYYY-MM-DD) in its frontmatter"
        if _day(date) is None:
            return "the date is not a real day"
    body = body.strip("\n")  # before the version: blank lines at either end are no change of the text
    return Doc(doc_id, title, body, version_of(title, body), order, date, **_extras(folder, meta))  # type: ignore[arg-type]


def _identity(body: str) -> str:
    return body


def parse(files: Mapping[str, str], revision: str, fill: Callable[[str], str] = _identity) -> Content:
    """A snapshot from the files of the content repository, keyed by their path ("index.md", "faq/vpn.md"), each body
    filled in (`fill`) and formatted as HTML. A text that is too long or comes after the formatting budget ran out
    is shown as plain text and logged."""
    found: dict[str, list[Doc]] = {f: [] for f in FOLDERS}
    skipped: list[str] = []
    home = None
    for path in sorted(files):
        folder, _, name = path.rpartition("/")
        if not folder and name == HOME:
            doc = parse_doc("", name, files[path])
            home = doc if isinstance(doc, Doc) else None
            continue
        if folder not in found or not _NAME.fullmatch(name):
            skipped.append(f"{path}: not in the portal layout")
            continue
        doc = parse_doc(folder, name, files[path])
        if isinstance(doc, str):
            skipped.append(f"{path}: {doc}")
        else:
            found[folder].append(doc)
    budget = Budget()

    def formatted(folder: str, doc: Doc) -> Doc:
        out, how = format_doc(fill(doc.body), TOP[folder], budget)
        if how != "markdown":
            log.warning("portal: %s/%s.md is shown as plain text: %s", folder or ".", doc.id, how)
        return replace(doc, html=out)

    home = formatted("", home) if home is not None else None
    found = {f: [formatted(f, d) for d in sorted(found[f], key=lambda d: (d.order, d.id))] for f in TOP if f}
    by_order = {f: tuple(docs) for f, docs in found.items()}
    news = tuple(sorted(found["news"], key=lambda d: (d.date or "", d.id), reverse=True))
    return Content(home, by_order["onboarding"], by_order["guidelines"], by_order["faq"], news, by_order["connect"],
                   revision, tuple(skipped))


# ---------- sources ----------
class Source(Protocol):
    def revision(self) -> str | None:
        """An id of the current state (a commit), or None when the source cannot tell and is read every time."""

    def files(self, revision: str | None) -> dict[str, str]:
        """The portal's files at that revision, keyed by path."""


class DirSource:
    """A folder on disk: a checkout of the content repository, or the starter pack."""

    def __init__(self, root: Path):
        self.root = root

    def __repr__(self) -> str:
        return f"DirSource({str(self.root)!r})"

    def revision(self) -> str | None:
        return None

    def files(self, revision: str | None) -> dict[str, str]:
        if not self.root.is_dir():
            raise OSError("the portal folder is not there")
        out: dict[str, str] = {}
        home = read_inside(self.root, self.root / HOME, FILE_MAX)
        if home is not None:
            out[HOME] = home
        for folder in FOLDERS:
            base = self.root / folder
            if base.is_symlink() or not base.is_dir():
                continue
            names = sorted(e.name for e in os.scandir(base) if _NAME.fullmatch(e.name))[:FILES_MAX]
            for name in names:
                text = read_inside(self.root, base / name, FILE_MAX)  # None for a symlink, a folder or too large
                if text is not None:
                    out[f"{folder}/{name}"] = text
        return out


class GiteaSource:
    """A Gitea repository through its API (GET /repos/{owner}/{repo}/contents/{path}?ref=), with a read token."""

    def __init__(self, target: share.Target):
        self.target = target

    def __repr__(self) -> str:  # the token stays out
        return f"GiteaSource({self.target!r})"

    def revision(self) -> str | None:
        branch = share._call(self.target, "GET", "").get("default_branch")
        if not isinstance(branch, str) or not branch:
            raise ValueError("no default branch")
        head = share._call(self.target, "GET", "/branches/" + urllib.parse.quote(branch, safe=""))
        commit = head.get("commit")
        sha = commit.get("id") if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise ValueError("no head commit")
        return sha

    def _get(self, path: str, revision: str | None, kind: type):  # type: ignore[no-untyped-def]
        query = "?" + urllib.parse.urlencode({"ref": revision}) if revision else ""
        try:
            return share._call(self.target, "GET", "/contents/" + urllib.parse.quote(path) + query, kind=kind)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def _text(self, entry: Mapping[str, object]) -> str | None:
        if entry.get("type") != "file" or entry.get("encoding") not in (None, "base64"):
            return None  # a symlink or a submodule is never followed
        content = entry.get("content")
        if not isinstance(content, str):
            return None
        raw = base64.b64decode(content)
        return raw.decode("utf-8", "replace") if len(raw) <= FILE_MAX else None

    def files(self, revision: str | None) -> dict[str, str]:
        out: dict[str, str] = {}
        home = self._get(HOME, revision, dict)
        if home is not None and (text := self._text(home)) is not None:
            out[HOME] = text
        for folder in FOLDERS:
            entries = self._get(folder, revision, list) or []
            names = sorted(e["name"] for e in entries if isinstance(e, dict) and e.get("type") == "file"
                           and isinstance(e.get("name"), str) and _NAME.fullmatch(e["name"])
                           and isinstance(e.get("size"), int) and e["size"] <= FILE_MAX)[:FILES_MAX]
            for name in names:
                entry = self._get(f"{folder}/{name}", revision, dict)
                if entry is not None and (text := self._text(entry)) is not None:
                    out[f"{folder}/{name}"] = text
        return out


def _monotonic() -> float:  # a seam for tests
    return time.monotonic()


class ContentCache:
    """One parsed snapshot, refreshed at most every `seconds`. One refresh at a time; while it runs, other requests get
    the snapshot in hand. A failed refresh keeps that snapshot and is tried again after RETRY_SECONDS; with no
    snapshot at all, ContentUnavailable."""

    def __init__(self, source: Source, seconds: float, fill: Callable[[str], str] = _identity):
        self.source = source
        self.seconds = seconds
        self.fill = fill
        self._lock = threading.Lock()
        self._content: Content | None = None
        self._at = 0.0

    def get(self) -> Content:
        current = self._content
        if current is not None and _monotonic() - self._at < self.seconds:
            return current
        if not self._lock.acquire(blocking=current is None):
            return current  # type: ignore[return-value]  # not None: only then is the acquire non-blocking
        try:
            current = self._content
            now = _monotonic()
            if current is not None and now - self._at < self.seconds:
                return current
            try:
                revision = self.source.revision()
                if current is not None and revision is not None and revision == current.revision:
                    self._at = now
                    return current
                content = parse(self.source.files(revision), revision or "files", self.fill)
            except (OSError, ValueError, http.client.HTTPException) as e:
                # Only the kind and an HTTP status: a forge's error text is not passed on.
                status = f" (HTTP {e.code})" if isinstance(e, urllib.error.HTTPError) else ""
                log.warning("portal: the content could not be read: %s%s", type(e).__name__, status)
                if current is None:
                    raise ContentUnavailable() from None
                self._at = now - self.seconds + RETRY_SECONDS
                return current
            for line in content.skipped:
                log.info("portal: skipped %s", line)
            content = replace(content, read_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
            self._content, self._at = content, now
            return content
        finally:
            self._lock.release()
