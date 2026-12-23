# SPDX-License-Identifier: AGPL-3.0-or-later
"""Find the reusable work in a checked-out repository.

Four kinds, each detected from files that already exist (nobody registers anything):
  skill  a directory with SKILL.md (Claude Code / Agent Skills); name and summary from its frontmatter
  mcp    an MCP server: a package.json or pyproject.toml that depends on an MCP SDK, or a directory with MCP.md
         (a description of an MCP server without its code: name and summary from its frontmatter)
  tool   a script or CLI: an executable file with a shebang in a script-like place
  doc    README.md files and Markdown under docs/

A skill folder owns everything in and below it: no tool or doc is made from its files (scripts/, docs/, a README.md),
so a shared skill is one entry. A SKILL.md or an MCP server below it is still an entry of its own. Not so for a
SKILL.md at the top of a repository: the repository keeps its tools and docs (only its top README.md is the skill's).

Everything here reads untrusted repository content, so: files are read only through read_inside (no symlinks,
regular files only, bounded size), frontmatter is parsed without YAML aliases and only up to FRONTMATTER_CHARS, only
scalar metadata values are kept, and every text field is cleaned of control and invisible characters before it
leaves detect(). Every regular expression here runs in time linear in its input (no nested or overlapping quantifiers
on attacker text), and the summary fallbacks only look at a bounded window after a marker. A Deadline passed to
detect() is checked between files, so one repository cannot hold up a sync.
"""
from __future__ import annotations

import json
import os
import re
import stat
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import yaml

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".tox", "vendor", "site-packages"}
# Hidden directories are skipped (backups, build contexts, caches) except these, where agents keep skills and hooks.
DOT_DIRS = {".claude", ".github", ".gitea", ".codex", ".agents", ".cursor"}
TOOL_DIRS = {"bin", "scripts", "script", "tools", "cli", "hack"}
TOOL_EXT = {".sh", ".bash", ".py", ".ts", ".js", ".mjs", ".rb", ".pl", ""}
# A folder with one of these names is a skill or MCP server all the same when it sits in a folder skills/ or mcps/ and
# holds the file that says so: they are ordinary names for a skill, and share_skill accepts them.
NAMED_LIKE_SKIPPED = {"skills": "SKILL.md", "mcps": "MCP.md"}
MCP_NPM = re.compile(r"^(@modelcontextprotocol/(sdk|server)|fastmcp|mcp-framework)$")
# One way to match each part (extras are [^\]]*, not .*): linear time on a dependency string of any length. After the
# name comes a version, a version in brackets, a marker (;) or an address (@), or nothing.
MCP_PY = re.compile(r"^(mcp|fastmcp)(\[[^\]]*\])?\s*([<>=!~(;@].*)?$", re.I)
MAX_BYTES = 512_000
SUMMARY_CHARS = 400
NAME_CHARS = 120
VERSION_CHARS = 40
PATH_CHARS = 1024
BODY_CHARS = 8000
OWNER_CHARS = 64
MAX_OWNERS = 10
FRONTMATTER_CHARS = 65_536  # a longer frontmatter block is not parsed (YAML parsing cost grows with it)
SCAN_CHARS = 4096  # the summary fallbacks look at most this far past a marker
SCAN_MARKERS = 8  # and at no more than this many markers per file

# Characters that do not show or that turn text around, as a pattern. Removed from every text field here and refused in
# a proposal (sources/share.py): control characters other than tab, line feed and carriage return, and every code point
# with the Unicode property Default_Ignorable_Code_Point (zero-width and direction marks, bidi controls, fillers,
# variation selectors, the tag block), plus the interlinear annotation marks. Three of those have a use in ordinary
# text and stay when they stand where that use is, so at most one of them per visible character:
#   U+FE0E and U+FE0F  right after an emoji or symbol, and in a keycap (a digit, # or *, then U+20E3)
#   U+200D             between two emoji (a family, a profession) and after a letter of a joining script
#   U+200C             after a letter of a joining script (Persian and Hindi spell words with it)
# Direction marks have an ordinary use too, in Arabic and Hebrew, but they also reorder what a reader sees.
_EMOJI = ("\u00a9\u00ae\u203c\u2049\u2122\u2139\u2190-\u21ff\u2300-\u23ff\u24c2\u25a0-\u27bf\u2900-\u297f\u2b00-\u2bff"
          "\u3030\u303d\u3297\u3299\U0001f000-\U0001faff")
# Arabic, Syriac, N'Ko, the scripts of India and Sri Lanka, Myanmar, Khmer and Mongolian, without the characters among
# them that are hidden themselves.
_JOINING = "\u0600-\u061b\u061d-\u08ff\u0900-\u0dff\u1000-\u109f\u1780-\u17b3\u17b6-\u17ff\u1810-\u18af"
_HIDDEN = (
    "\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b\u200e\u200f"
    "\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0d\ufeff\uffa0\ufff0-\ufffb\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
    "\U000e0000-\U000e0fff")


def hidden(more: str) -> re.Pattern[str]:
    """A pattern for one hidden character, or one of `more`. The character comes first and what stands before it is
    looked up afterwards: that way the search skips ordinary text fast."""
    return re.compile(
        f"[{more}{_HIDDEN}\u200c\u200d\ufe0e\ufe0f](?:(?<![\u200c\u200d\ufe0e\ufe0f])"
        f"|(?<=[\ufe0e\ufe0f])(?<![{_EMOJI}0-9#*].)|(?<=[0-9#*][\ufe0e\ufe0f])(?!\u20e3)"
        f"|(?<=\u200c)(?<![{_JOINING}].)"
        f"|(?<=\u200d)(?<![{_JOINING}{_EMOJI}].)(?<![{_EMOJI}]\ufe0f.)|(?<=[{_EMOJI}\ufe0f]\u200d)(?![{_EMOJI}]))")


_INVISIBLE = hidden("\r\ud800-\udfff")  # and carriage returns and lone surrogates


def clean_text(s: str) -> str:
    """A multi-line text field (body): invisible and control characters removed, tabs and newlines kept."""
    return _INVISIBLE.sub("", s)


def clean_line(s: str, limit: int) -> str:
    """A one-line text field (name, version, owner, path, summary): cleaned, whitespace collapsed, capped.

    str.split() also splits on the Unicode line breaks U+0085, U+2028 and U+2029, so none survives in a one-line field.
    """
    return " ".join(clean_text(s).split())[:limit]


class IndexTimeout(Exception):
    """Reading one repository took longer than its time budget."""


class Deadline:
    """A point on the monotonic clock after which reading a repository stops; check() raises IndexTimeout then."""

    def __init__(self, seconds: float | None):
        if seconds is not None and not seconds > 0:
            raise ValueError(f"a deadline needs a positive number of seconds, not {seconds!r}")
        self.seconds = seconds
        self.at = None if seconds is None else time.monotonic() + seconds

    def check(self) -> None:
        if self.at is not None and time.monotonic() > self.at:
            raise IndexTimeout(f"reading the repository took longer than {self.seconds:g} s; skipped this run")


def _scalar(v: object, limit: int) -> str | None:
    """A metadata value from untrusted YAML, JSON or TOML: only str, int, float and bool count; the rest is dropped."""
    if not isinstance(v, (str, int, float, bool)):
        return None
    try:
        s = str(v)
    except ValueError:  # an int with more digits than Python will print
        return None
    return clean_line(s, limit) or None


def _mapping(v: object) -> dict:
    return v if isinstance(v, dict) else {}


@dataclass
class Artifact:
    kind: str
    path: str  # repo-relative; for skills and MCP servers the directory
    name: str
    summary: str = ""
    version: str | None = None
    owners: list[str] = field(default_factory=list)
    body: str = ""  # text for embedding and full-text search (trimmed)
    # The file with the name and summary, then the one with the body when that is another one, as they are called in the
    # repository. For the check on secrets (indexer/run.py), never stored.
    sources: list[str] = field(default_factory=list, repr=False)


@dataclass(frozen=True)
class Unreadable:
    """A SKILL.md, or an MCP.md that is meant as an MCP server, whose frontmatter cannot be read. Never its text."""
    kind: str
    path: str  # the directory, as in Artifact
    file: str  # the file as it is called in the repository
    line: int | None = None  # where reading stopped, when known


def read_inside(root: Path, p: Path, limit: int = MAX_BYTES) -> str | None:
    """Read a regular file below `root` without following any symlink. None when it is absent or refused.

    Refused: a path outside root, a symlink as the file or as any directory between root and the file, anything
    that is not a regular file (device, FIFO, socket), and a file larger than `limit`. At most limit + 1 bytes are
    read whatever st_size says (/proc files report 0). O_NONBLOCK keeps a FIFO from blocking the open.
    """
    try:
        rel = p.relative_to(root)
    except ValueError:
        return None
    if ".." in rel.parts or not rel.parts:
        return None
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        if not p.resolve(strict=True).is_relative_to(root.resolve()):
            return None
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except (OSError, RuntimeError):  # RuntimeError: a symlink loop in resolve()
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        chunks, total = [], 0
        while total <= limit:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > limit:  # grew after fstat, or lied about its size
            return None
        return b"".join(chunks).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


class _NoAliasLoader(yaml.SafeLoader):
    """SafeLoader that refuses aliases: frontmatter needs none, and they are how a billion-laughs document grows."""

    def compose_node(self, parent, index):  # type: ignore[no-untyped-def]  # PyYAML's own signature is untyped
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise yaml.composer.ComposerError(None, None, "YAML aliases are not allowed in frontmatter", event.start_mark)
        return super().compose_node(parent, index)


class FrontmatterError(ValueError):
    """Frontmatter the indexer cannot use; `line` is the line of the text where reading it stopped, when known."""

    def __init__(self, line: int | None = None):
        super().__init__("the frontmatter cannot be read")
        self.line = line


def read_frontmatter(text: str) -> tuple[dict, str]:
    """The frontmatter as a mapping and the text after it. FrontmatterError when there is no closed block of at most
    FRONTMATTER_CHARS, or it is not a YAML mapping (bad, aliased or absurdly nested, or with a value PyYAML cannot build)."""
    text = text.removeprefix("\ufeff")
    end = text.find("\n---", 3, FRONTMATTER_CHARS) if text.startswith("---") else -1
    if end < 0:
        raise FrontmatterError
    try:
        meta = yaml.load(text[3:end], Loader=_NoAliasLoader) or {}  # noqa: S506  # SafeLoader subclass
    except yaml.MarkedYAMLError as e:
        raise FrontmatterError(e.problem_mark.line + 1 if e.problem_mark else None) from None
    except Exception:  # PyYAML raises whatever int(), a lookup or a failed match raises for a value it cannot build
        raise FrontmatterError from None
    if not isinstance(meta, dict):
        raise FrontmatterError
    return meta, text[end + 4 :]


def _frontmatter(text: str) -> tuple[dict, str]:
    """read_frontmatter, with no frontmatter for one that cannot be read."""
    try:
        return read_frontmatter(text)
    except FrontmatterError:
        return {}, text


# A line that sets the name or description a listing needs, whatever else is wrong with it.
_LISTING_KEY = re.compile(r"^[ \t{\"']*(?:name|description)[\"']?[ \t]*:", re.I | re.M)


def _declared(text: str | None, skill: bool) -> tuple[dict, str, FrontmatterError | None]:
    """The frontmatter of a SKILL.md or MCP.md, the text after it, and the error when it is there and cannot be read.
    What it was meant to say is not guessed, and the text is then only what follows a proper closing line, so that no
    summary is made from the frontmatter itself. None is a file that read_inside does not give.

    A --- after empty lines, spaces or characters that do not show starts no frontmatter, but was meant to when a name or
    description follows. Without those it is an ordinary line in a document, except at the very start of a SKILL.md."""
    if text is None:
        return {}, "", FrontmatterError()
    try:
        return *read_frontmatter(text), None
    except FrontmatterError as e:
        first = text.startswith("---")
        cleaned = clean_text(text)
        block = text if first else cleaned.lstrip()
        if not block.startswith("---"):
            return {}, text, None
        end = block.find("\n---", 3, FRONTMATTER_CHARS)
        if not (first and skill) and not _LISTING_KEY.search(block, 3, end if end >= 0 else FRONTMATTER_CHARS):
            return {}, text, None
        closing, _, body = block[end + 4 :].partition("\n") if end >= 0 else ("", "", "")
        error = e if first else FrontmatterError(cleaned.count("\n", 0, len(cleaned) - len(block)) + 1)
        return {}, "" if closing.strip() else body, error


def _first_paragraph(md: str) -> str:
    para: list[str] = []
    in_code = False
    for line in md.splitlines():
        s = line.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code or s.startswith(("#", "<", "![", "[![", "|", "---")):
            if para:
                break
            continue
        if not s:
            if para:
                break
            continue
        para.append(s)
    return " ".join(para)[:SUMMARY_CHARS]


def _title(md: str) -> str | None:
    for line in md.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return None


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def _walk(root: Path, deadline: Deadline):
    for dirpath, dirnames, filenames in os.walk(root):
        deadline.check()  # a tree of many empty directories costs time too
        here = Path(dirpath)
        main = NAMED_LIKE_SKIPPED.get(here.name)
        dirnames[:] = sorted(d for d in dirnames if (not d.startswith(".") or d in DOT_DIRS) and (
            d not in SKIP_DIRS or (main is not None and d != "node_modules" and (here / d / main).is_file())))
        for f in sorted(filenames):
            yield here / f


def _text_of(root: Path, p: Path) -> str | None:
    """The text of a file as read_inside gives it, without a byte order mark, as some Windows editors write."""
    text = read_inside(root, p)
    return None if text is None else text.removeprefix("\ufeff")


def read_text(root: Path, p: Path) -> str:
    """The text of a file as read_inside gives it, "" when it gives none."""
    return _text_of(root, p) or ""


def _list(v: object) -> list:
    return v if isinstance(v, list) else []


def _unreadable(kind: str, root: Path, p: Path, error: FrontmatterError) -> Unreadable:
    path = _rel(root, p.parent) if p.parent != root else "."
    return Unreadable(kind, clean_line(path, PATH_CHARS) or ".", _rel(root, p), error.line)  # the path as sanitize() has it


def _skill(root: Path, p: Path, unreadable: list[Unreadable]) -> Artifact:
    text = _text_of(root, p)
    meta, body, error = _declared(text, skill=True)
    if error is not None:  # still a skill, named after its directory
        unreadable.append(_unreadable("skill", root, p, error))
    text = text or ""
    d = p.parent
    name = _scalar(meta.get("name"), NAME_CHARS) or d.name
    summary = _scalar(meta.get("description"), SUMMARY_CHARS) or _first_paragraph(body)
    return Artifact("skill", _rel(root, d) if d != root else ".", name, summary, _scalar(meta.get("version"), VERSION_CHARS), body=text[:BODY_CHARS])


def _mcp_listing(root: Path, p: Path, unreadable: list[Unreadable]) -> Artifact | None:
    """A directory with MCP.md: an MCP server described for others (what it does, how to connect), without the code.
    Only with a name and a description in its frontmatter: a file that merely is called MCP.md (notes about MCP) is
    an ordinary document. One that sets a name or description in frontmatter that cannot be read goes in `unreadable`."""
    text = _text_of(root, p)
    meta, _, error = _declared(text, skill=False)
    if error is not None:
        unreadable.append(_unreadable("mcp", root, p, error))
        return None
    d = p.parent
    name = _scalar(meta.get("name"), NAME_CHARS)
    summary = _scalar(meta.get("description"), SUMMARY_CHARS)
    if not name or not summary:
        return None
    return Artifact("mcp", _rel(root, d) if d != root else ".", name, summary, _scalar(meta.get("version"), VERSION_CHARS), body=text[:BODY_CHARS])


def _mcp_npm(root: Path, p: Path) -> Artifact | None:
    try:
        pkg = json.loads(read_text(root, p) or "{}")
    except (ValueError, RecursionError):  # JSONDecodeError is a ValueError; RecursionError: absurd nesting
        return None
    if not isinstance(pkg, dict):
        return None
    deps = {**_mapping(pkg.get("dependencies")), **_mapping(pkg.get("devDependencies")), **_mapping(pkg.get("peerDependencies"))}
    if not any(MCP_NPM.match(k) for k in deps):
        return None
    d = p.parent
    readme = read_text(root, d / "README.md")
    summary = _scalar(pkg.get("description"), SUMMARY_CHARS) or _first_paragraph(readme)
    name = _scalar(pkg.get("name"), NAME_CHARS) or d.name
    return Artifact("mcp", _rel(root, d) if d != root else ".", name, summary, _scalar(pkg.get("version"), VERSION_CHARS), body=readme[:BODY_CHARS])


def _mcp_py(root: Path, p: Path) -> Artifact | None:
    try:
        data = tomllib.loads(read_text(root, p))
    except (ValueError, RecursionError):  # TOMLDecodeError is a ValueError
        return None
    proj = _mapping(data.get("project"))
    deps = list(_list(proj.get("dependencies")))
    for extra in _mapping(proj.get("optional-dependencies")).values():
        deps += _list(extra)
    deps += list(_mapping(_mapping(_mapping(data.get("tool")).get("poetry")).get("dependencies")).keys())
    if not any(MCP_PY.match(str(x).strip()) for x in deps if isinstance(x, str)):
        return None
    d = p.parent
    readme = read_text(root, d / "README.md")
    summary = _scalar(proj.get("description"), SUMMARY_CHARS) or _first_paragraph(readme)
    name = _scalar(proj.get("name"), NAME_CHARS) or d.name
    return Artifact("mcp", _rel(root, d) if d != root else ".", name, summary, _scalar(proj.get("version"), VERSION_CHARS), body=readme[:BODY_CHARS])


def _leading_comment(text: str) -> str:
    """The first comment block or docstring after the shebang: what the script says it does."""
    lines = text.splitlines()[1:40]
    out: list[str] = []
    m = re.search(r'^\s*(?:"""|\'\'\')(.+?)(?:"""|\'\'\')', "\n".join(lines), re.S)
    if m:
        return " ".join(m.group(1).split())[:SUMMARY_CHARS]
    for line in lines:
        s = line.strip()
        if s.startswith(("#", "//")):
            t = s.lstrip("#/ ").strip()
            if t and not t.lower().startswith(("spdx-", "-*-", "shellcheck", "copyright")) and not set(t) <= set("-=*"):
                out.append(t)
            elif out:
                break
        elif s.startswith(("/*", "*")):
            t = s.lstrip("/* ").strip()
            if t:
                out.append(t)
        elif s == "" and not out:
            continue
        else:
            break
    if out:
        return " ".join(out)[:SUMMARY_CHARS]
    return _usage(text)


_ARGPARSE = re.compile(r"ArgumentParser\(")
_DESCRIPTION = re.compile(r"description\s*=\s*([\"'])")
_USAGE = re.compile(r"[Uu]sage:")
_USAGE_LINE = re.compile(r"\s*([^\n\"']+)")
_REDIRECT = re.compile(r"\d?>&?\d?")  # a trailing redirection such as >&2 or 2>&1


def _argparse_description(text: str) -> str:
    """description="..." in one of the first SCAN_MARKERS ArgumentParser( calls, read from a bounded window.

    Same result as the regex ArgumentParser\\([^)]*?description\\s*=\\s*(["'])(.+?)\\1 for a description that ends
    within SCAN_CHARS, but each step is a find over a bounded window: no backtracking over the whole file.
    """
    for n, m in enumerate(_ARGPARSE.finditer(text)):
        if n >= SCAN_MARKERS:
            break
        window = text[m.end() : m.end() + SCAN_CHARS]
        args = window.split(")", 1)[0]  # description= must come before the call's first ")"
        d = _DESCRIPTION.search(args)
        if not d:
            continue
        quote, start = d.group(1), d.end()
        end = window.find(quote, start + 1)  # the value holds at least one character, as (.+?) did
        if end > start:
            return " ".join(window[start:end].split())[:SUMMARY_CHARS]
    return ""


def _usage_line(text: str) -> str:
    """The text after the first SCAN_MARKERS "usage:" markers that has any, up to a newline or a quote."""
    for n, m in enumerate(_USAGE.finditer(text)):
        if n >= SCAN_MARKERS:
            break
        u = _USAGE_LINE.match(text, m.end(), m.end() + SCAN_CHARS)
        if not u:
            continue
        line = u.group(1).rstrip()
        for k in range(min(4, len(line)), 0, -1):  # a redirection is at most 4 characters; drop the longest one
            if _REDIRECT.fullmatch(line, len(line) - k):
                line = line[: len(line) - k]
                break
        words = line.replace("$0", "").split()
        if words:
            return ("usage: " + " ".join(words))[:SUMMARY_CHARS]
    return ""


def _usage(text: str) -> str:
    """Fallback when there is no leading comment: an argparse description or a usage line."""
    return _argparse_description(text) or _usage_line(text)


def _tool(root: Path, p: Path) -> Artifact | None:
    rel = p.relative_to(root)
    parts = rel.parts
    if p.suffix not in TOOL_EXT:
        return None
    in_tool_dir = any(x.lower() in TOOL_DIRS for x in parts[:-1])
    try:
        executable = os.access(p, os.X_OK)
    except OSError:
        executable = False
    if not (in_tool_dir or executable):
        return None
    text = read_text(root, p)
    if not text.startswith("#!"):
        return None
    return Artifact("tool", rel.as_posix(), p.name, _leading_comment(text), body=text[:4000])


def _doc(root: Path, p: Path) -> Artifact | None:
    rel = p.relative_to(root)
    is_readme = p.name.lower() == "readme.md"
    in_docs = "docs" in (x.lower() for x in rel.parts[:-1])
    if not (is_readme or (in_docs and p.suffix.lower() in {".md", ".mdx"})):
        return None
    text = read_text(root, p)
    if not text.strip():
        return None
    _, body = _frontmatter(text)
    name = _title(body) or (p.parent.name if is_readme and p.parent != root else root.name if is_readme else p.stem)
    return Artifact("doc", rel.as_posix(), name, _first_paragraph(body), body=body[:BODY_CHARS])


def sanitize(a: Artifact) -> Artifact:
    """Every text field cleaned and capped; one-line fields have their whitespace and newlines collapsed."""
    a.path = clean_line(a.path, PATH_CHARS) or "."
    a.name = clean_line(a.name, NAME_CHARS) or a.path
    a.summary = clean_line(a.summary, SUMMARY_CHARS)
    a.version = _scalar(a.version, VERSION_CHARS)
    a.owners = clean_owners(a.owners)
    a.body = clean_text(a.body)[:BODY_CHARS]
    return a


def clean_owners(owners: list[str]) -> list[str]:
    """At most MAX_OWNERS owners of at most OWNER_CHARS characters each; empty ones dropped."""
    out = [clean_line(o, OWNER_CHARS) for o in owners if isinstance(o, str)]
    return [o for o in out if o][:MAX_OWNERS]


def detect(root: Path, skip: frozenset[str] = frozenset(), deadline: Deadline | None = None,
           unreadable: list[Unreadable] | None = None) -> list[Artifact]:
    """All artifacts below root. `skip`: repo-relative paths to leave out (the checkout's symlinks, stored as files).

    `deadline` is checked before every directory and file; past it, IndexTimeout is raised and nothing is returned.
    `unreadable`: receives every skill and MCP server whose frontmatter cannot be read.
    """
    unreadable = [] if unreadable is None else unreadable
    deadline = deadline or Deadline(None)
    root = root.resolve()
    found: list[Artifact] = []
    owned_dirs: set[Path] = set()  # skill and MCP directories: their README is part of them, not a separate doc
    skill_dirs: set[Path] = set()  # below the top, with a SKILL.md: no file in or below one is an entry of its own
    files = [p for p in _walk(root, deadline) if not p.is_symlink() and _rel(root, p) not in skip]
    mcp_dirs: set[Path] = set()
    listings: set[Path] = set()  # MCP.md files that are an MCP server: not also a document

    def add(a: Artifact, *read: Path) -> None:
        a.sources = [_rel(root, f) for f in read]
        found.append(a)

    for p in files:
        deadline.check()
        if p.name in ("package.json", "pyproject.toml") and p.parent in mcp_dirs:
            continue  # this directory is already an MCP server
        if p.name == "SKILL.md":
            add(_skill(root, p, unreadable), p)
            owned_dirs.add(p.parent)
            if p.parent != root:  # a SKILL.md at the top: the repository keeps its tools and docs
                skill_dirs.add(p.parent)
        elif p.name == "package.json" and (a := _mcp_npm(root, p)):
            add(a, p, p.parent / "README.md")
            owned_dirs.add(p.parent)
            mcp_dirs.add(p.parent)
        elif p.name == "pyproject.toml" and (a := _mcp_py(root, p)):
            add(a, p, p.parent / "README.md")
            owned_dirs.add(p.parent)
            mcp_dirs.add(p.parent)
    for p in files:  # a description counts only where the code did not already make the directory an MCP server
        deadline.check()
        if p.name == "MCP.md" and p.parent not in mcp_dirs and (a := _mcp_listing(root, p, unreadable)):
            add(a, p)
            mcp_dirs.add(p.parent)
            listings.add(p)
    for p in files:
        deadline.check()
        if (p.parent in owned_dirs and p.name.lower() == "readme.md") or p in listings:
            continue
        if any(d in skill_dirs for d in p.parents):
            continue  # every file of a skill folder (scripts, docs, references) is part of that skill
        a = _tool(root, p) or _doc(root, p)
        if a:
            add(a, p)
    return [sanitize(a) for a in found]
