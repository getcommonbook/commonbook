# SPDX-License-Identifier: AGPL-3.0-or-later
"""commonbook index: list repositories, update changed ones, detect artifacts, write them out.

Incremental on the head commit: a repository whose head SHA equals the one from the last run
is not cloned, fetched or re-read. Output is one JSONL file per repository under --out; the
database writer (M2) reads these, so the index can be rebuilt without touching the forges.

Reading one checked-out repository (detect and CODEOWNERS) has a time budget, COMMONBOOK_INDEX_REPO_TIMEOUT
seconds (default 120); a repository over it is listed under "failed" and nothing of it is written this run.
The git commands of the checkout have their own timeouts.

After an INDEX_VERSION bump a repository that fails is not dropped from the database when its old rows are safe to
keep (state.json "kept"); see _keep_old_rows for when they are not.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from ..sources import share
from ..sources.checkout import cached_head, checkout, last_changes, remove_copies, symlinks
from ..sources.forges import Repo, SourcesFailed, check_sources, list_repos
from . import codeowners
from .detect import Artifact, Deadline, clean_line, clean_owners, clean_text, detect, read_text

# Bump when detection or the output format changes: a run with a new version re-reads every repository.
# 3: no symlinks followed, text fields cleaned (an index written by 2 may hold content from outside a repository).
# 4: the files of a skill folder below the top of a repository are part of the skill, no tool or doc entries of their
#    own; a SKILL.md at the top keeps the repository's tools and docs (only its top README.md is the skill's).
# 5: last_commit is when the item itself changed; before it was the date of the head commit (store.ITEM_DATES_VERSION).
#    Also: skills in folders named build, dist, vendor and the like, MCP servers on current SDKs, CODEOWNERS as each forge
#    reads it, escaped links, and the joiners and emoji selectors that belong in a text stay in it.
# 8: only what an administrator approved unless index_found says more (Scope), and nothing with a secret (_secrets).
INDEX_VERSION = 8  # 6 and 7 were never released
# The first version that never follows a symlink: rows from an older one may hold content from outside a repository.
NO_SYMLINKS_VERSION = 3
TIMEOUT_ENV = "COMMONBOOK_INDEX_REPO_TIMEOUT"
TIMEOUT_DEFAULT = 120.0  # seconds to read one checked-out repository

FOUND = "index_found"  # in repos.yaml: the kinds to index wherever they are found, next to what is approved
FOUND_KINDS = ("skill", "mcp", "tool", "doc")
REFUSED_SHOWN = 5  # findings per item in the log

_SECRET_NAME = ("TOKEN", "PASSWORD", "SECRET")
_MIN_SECRET_LEN = 6  # shorter values would blank out ordinary words
_URL_CREDENTIALS = re.compile(r"(?<=://)[^/\s:@]*:[^/\s@]+@")
_DSN_PASSWORD = re.compile(r"(?i)\bpassword\s*=\s*('(?:[^'\\]|\\.)*'|\S+)")


def token_envs(cfg: dict) -> list[str]:
    """The environment variables the sources in a config read their tokens from (token_env, or the default)."""
    names = []
    for s in cfg.get("sources", []) if isinstance(cfg, dict) else []:
        if isinstance(s, dict):
            default = "GITHUB_TOKEN" if s.get("type") == "github" else "GITEA_TOKEN"
            names.append(str(s.get("token_env") or default))
    return names


def _secret_values(extra_envs: Iterable[str]) -> list[str]:
    values = [v for k, v in os.environ.items() if any(p in k.upper() for p in _SECRET_NAME)]
    values += [os.environ.get(k, "") for k in extra_envs]
    dsn = os.environ.get("COMMONBOOK_DSN", "")
    for m in _DSN_PASSWORD.finditer(dsn):
        values.append(m.group(1).strip("'"))
    for m in _URL_CREDENTIALS.finditer(dsn):
        values.append(m.group(0).split(":", 1)[1].rstrip("@"))
    # Longest first, so a secret that contains another is replaced whole.
    return sorted({v for v in values if len(v) >= _MIN_SECRET_LEN}, key=len, reverse=True)


def redact(text: str, extra_envs: Iterable[str] = ()) -> str:
    """Text with every secret replaced by [redacted]: values of *TOKEN*/*PASSWORD*/*SECRET* variables, of the
    variables in `extra_envs` (a source's token_env), the password in COMMONBOOK_DSN, and user:password@ in URLs."""
    for value in _secret_values(extra_envs):
        text = text.replace(value, "[redacted]")
    return _URL_CREDENTIALS.sub("[redacted]@", text)


def index_file(key: str) -> str:
    """The name of the output file of a repository."""
    return re.sub(r"[^A-Za-z0-9._-]+", "__", key) + ".jsonl"


@dataclass(frozen=True)
class Scope:
    """What the index takes: the approved items of the shared repository, and the kinds of `found` from any repository.
    It decides what may be in the database, the index files and the cache."""
    shared: str = ""  # its index key, lower case; "" when there is none
    found: tuple[str, ...] = ()

    def takes(self, repo: str, kind: str, path: str) -> bool:
        return kind in self.found or (self.reads_shared(repo) and share.approved_place(kind, path))

    def reads_shared(self, repo: str) -> bool:
        return bool(self.shared) and repo.lower() == self.shared

    def reads(self, repo: str) -> bool:
        return bool(self.found) or self.reads_shared(repo)

    def known(self, repos: Iterable[str]) -> bool:
        """Whether the shared repository is one of these, which were indexed before. If not, its name can be a typing
        mistake, and nothing may be removed until the forges answered."""
        return not self.shared or any(map(self.reads_shared, repos))

    def stamp(self, repo: str) -> str:
        """What goes for one repository, as state.json keeps it: another stamp means that it is read again."""
        return " ".join(["approved"] * self.reads_shared(repo) + sorted(self.found))


def read_config(config: Path) -> tuple[dict, Scope]:
    """repos.yaml, and the scope from it and the environment, before any forge is asked and anything is removed.
    ValueError for whatever is wrong, unknown or missing: a mistake must not decide what agents see."""
    cfg = yaml.safe_load(config.read_text())
    if not isinstance(cfg, dict):
        raise ValueError(f"{config.name} is empty or no list of settings")
    if unknown := [str(k) for k in cfg if k not in ("sources", FOUND)]:
        raise ValueError(f"unknown setting in {config.name}: {', '.join(unknown)}; it can have sources and {FOUND}")
    check_sources(cfg.get("sources"))
    found = cfg.get(FOUND, [])
    if not isinstance(found, list) or not all(kind in FOUND_KINDS for kind in found):
        raise ValueError(f"{FOUND} must be a list of kinds, of {', '.join(FOUND_KINDS)}")
    key = share.approved_key()
    if key is None and not {"skill", "mcp"} <= set(found):
        raise ValueError(f"{share.URL_ENV} and {share.REPO_ENV} are not set for the sync, so the approved items would leave the "
                         f"index. Set them, or set {share.REPO_ENV}={share.NO_REPO} if you have no shared repository")
    if not key and not found:
        raise ValueError(f"there is no shared repository and {FOUND} is empty, so there is nothing to index")
    return cfg, Scope(key or "", tuple(dict.fromkeys(found)))


def _check_shared(scope: Scope, listed: list[Repo], down: dict[str, str], known: dict[str, str]) -> None:
    """ValueError when no source has the shared repository, so that a wrong setting never takes the approved items away.
    A source that is down has it when it listed it in an earlier run (`known`: who listed each repository)."""
    if not scope.shared or any(scope.reads_shared(k) for k in (*(r.key for r in listed), *(k for k, s in known.items() if s in down))):
        return
    name = scope.shared.partition("/")[2]
    alike = sorted(r.key for r in listed if r.full_name.lower() == name)
    raise ValueError(
        f"the shared repository {scope.shared} is in none of the sources, so nothing was read and what was approved stays"
        + (f". These did not answer: {', '.join(sorted(down))}" if down else "")
        + (f". They have {', '.join(alike)}. Is that the one? Then set {share.WEB_URL_ENV} to the address in its links, "
           "for the sync and the mcp service" if alike
           else f". Check {share.URL_ENV} and {share.REPO_ENV}, and the sources and their token"))


def _tidy(scope: Scope, cache: Path, out: Path, stays: Callable[[str], bool], names: Iterable[str]) -> list[str]:
    """Take out of the index files and the cache what the scope does not take, and every repository that does not stay.
    `names`: the repositories whose files are ours, whatever is in them. Another file is ours when it is called after the
    repository in its rows, and is left alone when not. Returns a line for each copy that could not be removed."""
    ours = {index_file(key): key for key in names}
    for f in out.glob("*.jsonl"):
        key = ours.get(f.name)
        try:
            rows = [json.loads(line) for line in _lines(f.read_text(encoding="utf-8"))]
            left = [r for r in rows if scope.takes(r["repo"], r["kind"], r["path"])]
            key = key or next((r["repo"] for r in rows if index_file(r["repo"]) == f.name), None)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            rows = left = None  # its repository is read again when it is still there
        if key is None:
            continue
        if left is None or not stays(key):
            f.unlink()
        elif len(left) < len(rows):
            _write_whole(f, _jsonl(left))
    return remove_copies(cache, stays)


def _secrets(root: Path, a: Artifact, deadline: Deadline) -> tuple[list[str], int, int]:
    """The secrets in what the index would keep of an item: the first REFUSED_SHOWN as "<path> line N: <kind>" and never
    the value, how many there are, and how many lines hold a private detail. The file with the text is read whole, also
    past what is stored, so a secret is not missed because it is cut in two. The other fields are looked at as they are
    stored: a name or summary can join lines, and stands in another file for an MCP server with code."""
    def look(file: str, stored: str = "") -> tuple[list[tuple[int, str]], int]:
        return share.find_secrets(clean_text(read_text(root, root / file) or stored), deadline.check)

    first, file = a.sources[0], a.sources[-1]
    lines, details = look(file, a.body)
    shown = [f"{_named(file)} line {n}: {kind}" for n, kind in lines[:REFUSED_SHOWN]]
    count = len(lines)
    declared = None  # the secrets of the first file, looked for once
    for name, value in (("path", a.path), ("name", a.name), ("summary", a.summary), ("version", a.version or ""),
                        ("owner", " ".join(a.owners))):
        for kind in dict.fromkeys(kind for _, kind in share.find_secrets(value)[0]):
            if declared is None:
                declared = lines if first == file else look(first)[0]
            at = next((f"line {n}" for n, k in declared if k == kind), "")
            if at and first == file:
                continue  # counted above
            count += 1
            if len(shown) < REFUSED_SHOWN:
                shown.append(f"{_named(first)} {at or f'({name})'}: {kind}")
    return shown, count, details


def _named(path: str) -> str:
    """A path for the log, without a secret in it."""
    return clean_line(share.redacted(path)[0], 300)


def repo_timeout() -> float:
    """Seconds to read one repository, from COMMONBOOK_INDEX_REPO_TIMEOUT (default 120). A bad value raises."""
    raw = os.environ.get(TIMEOUT_ENV, "").strip()
    if not raw:
        return TIMEOUT_DEFAULT
    try:
        seconds = float(raw)
    except ValueError:
        raise ValueError(f"{TIMEOUT_ENV} must be a number of seconds, not {raw!r}") from None
    if not (math.isfinite(seconds) and seconds > 0):
        raise ValueError(f"{TIMEOUT_ENV} must be more than 0 seconds, not {raw!r}")
    return seconds


def _jsonl(rows: list[dict]) -> str:
    """One JSON object per line, ASCII only: no U+2028, U+2029 or U+0085 inside a line for any reader to split on."""
    return "".join(json.dumps(x, ensure_ascii=True) + "\n" for x in rows)


def _lines(text: str) -> list[str]:
    """The lines of a JSONL file: split on newline only (str.splitlines also splits on Unicode line breaks)."""
    return [x for x in text.split("\n") if x.strip()]


def _item_dates(repo: Repo, cache: Path, root: Path, sha: str, items: list[Artifact],
                notes: list[str] | None) -> list[str | None]:
    """Per item the time of its last change (sources.checkout.last_changes), None when unknown. No history costs the
    dates, never the repository: `notes` gets a line."""
    # A skill at the top of a repository is its SKILL.md and README.md; the other files are items of their own.
    top = [p.name for p in root.iterdir() if p.name == "SKILL.md" or p.name.lower() == "readme.md"]
    files = [top if (a.kind, a.path) == ("skill", ".") else [a.path] for a in items]
    try:
        changed = last_changes(repo, cache, sha, {f for group in files for f in group})
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        if notes is not None:
            notes.append(f"{repo.key}: no change dates: {e}")
        return [None] * len(items)
    return [max((changed[f] for f in group if f in changed), default=None) for group in files]


def index_repo(repo: Repo, cache: Path, timeout: float | None = None, notes: list[str] | None = None,
               scope: Scope | None = None, refused: list[str] | None = None) -> tuple[list[dict], str]:
    """Check out one repository and return its rows and head commit.

    `timeout`: seconds for reading the checkout (detect and CODEOWNERS); past it IndexTimeout is raised and no rows
    are returned. `notes`: receives a line when a part of CODEOWNERS was not read, when its lookups ran out of budget
    (some owners are unknown then), when the change dates are unknown because there is no history, and when items name
    private details. `scope`: what to take; None takes everything. `refused`: receives a line for every item that is
    left out because it holds a secret.
    """
    path, sha = checkout(repo, cache)
    deadline = Deadline(timeout)  # starts after the checkout: its git commands have their own timeouts
    items, rows = read_tree(repo, path, sha, deadline, symlinks(path), notes, scope, refused)
    for row, when in zip(rows, _item_dates(repo, cache, path, sha, items, notes)):
        row["last_commit"] = when
    return rows, sha


def read_tree(repo: Repo, path: Path, sha: str, deadline: Deadline, skip: frozenset[str] = frozenset(),
              notes: list[str] | None = None, scope: Scope | None = None,
              refused: list[str] | None = None) -> tuple[list[Artifact], list[dict]]:
    """The artifacts in the files of `repo` at commit `sha`, which stand in the folder `path`, and their rows with
    owners, without the change dates. The preview of a proposal (Previews in mcp/server.py) uses this too, so it shows what the
    index will hold. `skip`: the symlinks, see detect and codeowners.load. `notes`, `scope` and `refused`:
    see index_repo."""
    rules = codeowners.load(path, repo.forge, skip)
    left_out = rules.note()
    if left_out and notes is not None:
        notes.append(f"{repo.key}: {left_out}")
    tree = f"{repo.web_url}/{'src/branch' if repo.forge == 'gitea' else 'tree'}/{urllib.parse.quote(repo.default_branch)}"
    budget = codeowners.Budget()
    rows = []
    unknown = private = 0
    items: list[Artifact] = []
    for a in detect(path, skip=skip, deadline=deadline):
        deadline.check()
        if scope is not None and not scope.takes(repo.key, a.kind, a.path):
            continue
        folder = a.kind in ("skill", "mcp")  # named by its folder: a rule for /skills/foo/ is about it
        found = codeowners.owners_for(rules, "" if a.path == "." else f"{a.path}/" if folder else a.path, budget)
        if found is None:  # budget spent: CODEOWNERS may name someone, but we stopped looking
            unknown += 1
        owners = clean_owners(found or [])
        source = "codeowners" if owners else "repo"
        if not owners:  # no CODEOWNERS line: the repository owner is who to ask
            owners = clean_owners([repo.full_name.split("/")[0]])
        a.owners = owners
        secrets, count, details = _secrets(path, a, deadline)
        if secrets:
            if refused is not None:
                more = f", and {count - len(secrets)} more" if count > len(secrets) else ""
                refused.append(f"{repo.key}: {_named(a.path)} is not indexed, it holds a secret: {', '.join(secrets)}{more}")
            continue
        private += details
        items.append(a)
        row = asdict(a)
        del row["sources"]
        row["owner_source"] = source
        web = f"{tree}/{urllib.parse.quote(a.path, safe='/@')}"  # a # or ? in a name would cut the link short
        row.update(repo=repo.key, web_url=clean_line(web, 2048), commit_sha=sha)
        rows.append(row)
    if private and notes is not None:
        notes.append(f"{repo.key}: {private} lines of indexed items hold a private detail (a private IP address, an e-mail "
                     "address or a home folder)")
    if unknown and notes is not None:
        notes.append(f"{repo.key}: CODEOWNERS lookups stopped after {budget.steps} NFA steps; "
                     f"{unknown} artifacts name the repository owner instead")
    return items, rows


def _kinds(target: Path) -> Counter | None:
    """Artifact kinds in an existing output file; None when it does not parse."""
    try:
        return Counter(json.loads(line)["kind"] for line in _lines(target.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _old_paths(target: Path) -> list[str] | None:
    """The artifact paths in an index file of an older version; None when it is missing or does not parse."""
    try:
        return [str(json.loads(line)["path"]) for line in _lines(target.read_text(encoding="utf-8"))]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _ancestors(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _symlink_sourced(paths: list[str], links: frozenset[str]) -> bool:
    """Whether any artifact could have been read through a symlink by an indexer that followed them.

    An artifact path that is a symlink, sits below one, or has one inside it (a skill's SKILL.md, an MCP server's
    README.md; "." holds the whole repository), and a symlink at or above a CODEOWNERS location (owners).
    """
    if not links:
        return False
    if "." in paths:
        return True
    wanted = set(paths)
    for p in paths:
        if p in links or any(a in links for a in _ancestors(p)):
            return True
    for link in links:
        if any(a in wanted for a in _ancestors(link)):
            return True
    return any(loc in links or any(a in links for a in _ancestors(loc)) for loc in codeowners.LOCATIONS)


def _keep_old_rows(key: str, old_sha: str, old_version: int | None, paths: list[str] | None,
                   cache: Path) -> tuple[bool, str]:
    """Whether the database may keep a repository's rows from an older index version while it fails to reindex.

    Rows from NO_SYMLINKS_VERSION or later: yes. Older rows: only when the cached clone is still at the commit they
    came from and its tree has no symlink they could have been read through. When that cannot be checked (no cached
    clone, another commit, an unreadable old file) they are dropped: an older indexer followed symlinks, so such rows
    may hold files from outside the repository (/proc/self/environ, another checkout), and a repository missing until
    its next good run costs less than serving that.
    """
    v = f"index version {old_version}" if old_version is not None else "an unversioned index"
    if old_version is not None and old_version >= NO_SYMLINKS_VERSION:
        return True, f"kept its rows from {v}"
    if paths is None:
        return False, f"dropped its rows from {v}: the old index file does not read"
    clone = cache / key
    if cached_head(clone) != old_sha:
        return False, f"dropped its rows from {v}: no cached clone at their commit to rule out symlinked sources"
    try:
        links = symlinks(clone)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False, f"dropped its rows from {v}: could not list the symlinks of the cached clone"
    if _symlink_sourced(paths, links):
        return False, f"dropped its rows from {v}: they may have been read through a symlink"
    return True, f"kept its rows from {v}: no symlink among their sources"


def _version(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _saved_state(state_file: Path) -> dict:
    """state.json as the last run left it. One that is missing or does not read counts as empty: every repository is
    then read again, which costs one long run."""
    try:
        saved = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) and isinstance(saved.get("repos"), dict) else {}


def _write_whole(target: Path, text: str) -> None:
    """Replace a file in one step, so a run that is stopped half-way leaves the old one."""
    fresh = target.with_name(target.name + ".new")
    fresh.write_text(text, encoding="utf-8")
    os.replace(fresh, target)


def _names(value: object) -> set[str]:
    return {v for v in value if isinstance(v, str)} if isinstance(value, list) else set()


def _unknown(before: object, lost: bool, whole: bool, listed: set[str], failing: set[str], unlisted: set[str],
             gone: set[str]) -> dict | None:
    """What state.json says about repositories it does not name but the database may hold: they keep their rows.

    `before`: what it said last time; `lost`: there was no usable state.json. `whole`: this run listed every source and
    left nothing out. Until a run is whole, any repository may still exist, except those seen to go:
    {"rows_from": n, "except": [...]}. After it, only the listed ones that have not been read yet:
    {"rows_from": n, "among": [...]}, of which `failing` failed now and `unlisted` were not looked at.
    Rows of an index version before `rows_from` may have been read through a symlink, so those do not stay.
    """
    before = before if isinstance(before, dict) else {}
    if lost or "except" in before:
        if not whole:
            return {"rows_from": NO_SYMLINKS_VERSION, "except": sorted((_names(before.get("except")) | gone) - listed)}
        among = failing
    else:
        among = _names(before.get("among")) & (failing | unlisted)
    return {"rows_from": NO_SYMLINKS_VERSION, "among": sorted(among)} if among else None


def run(config: Path, cache: Path, out: Path, force: bool = False, only: str | None = None) -> dict:
    """Index every repository the config lists; returns the stats (failed, kept and notes are lists of lines).

    state.json: {"_version": INDEX_VERSION, "repos": {key: sha}, "kept": {key: version}, "sources": {key: source}}.
    "kept" names repositories that failed after a version bump and whose rows the database keeps from that older
    version (until they index). "sources" says which source listed a repository (Repo.source): one that a failing
    source listed last time is not taken for removed. "unknown" is there after state.json was lost, while the database
    can hold repositories this file does not name and that may still exist (_unknown). "found" and "shared" are the Scope
    of this run: Store.sync removes what it does not take. "read_with" is the Scope.stamp each repository was read with:
    another one means reading it again at the same commit. "refused" keeps the lines about items with a secret, so that
    every run lists them until they are gone.

    What the settings do not take leaves the index files and the cache twice: before the forges are asked, as far as that
    is certain without them, and after they answered. A setting that is wrong or missing raises and changes nothing.
    """
    timeout = repo_timeout()
    cfg, scope = read_config(config)  # raises before anything is touched
    out.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    state_file = out / "state.json"
    saved = _saved_state(state_file)
    state = saved["repos"] if "_version" in saved else {}
    listed_by = saved["sources"] if isinstance(saved.get("sources"), dict) else {}
    read_with = dict(saved["read_with"]) if isinstance(saved.get("read_with"), dict) else {}
    refused: dict[str, list[str]] = dict(saved["refused"]) if isinstance(saved.get("refused"), dict) else {}
    before = [k for name in ("repos", "kept", "sources") if isinstance(saved.get(name), dict) for k in saved[name]]
    if scope.known(before):
        _tidy(scope, cache, out, scope.reads, before)
    kept: dict[str, int | None] = {}
    old: dict[str, tuple[str, list[str] | None]] = {}  # after a bump: key -> (sha, artifact paths) of the old output
    old_version = _version(saved.get("_version"))
    if saved.get("_version") != INDEX_VERSION:
        # Output of another version is not kept as output: an older version may have written what it should not
        # have (content from outside a repository). Whether the database may keep its rows for a repository that
        # fails this run is decided per repository (_keep_old_rows), from the paths read here.
        force = True
        for key, sha in state.items():
            old[key] = (str(sha), _old_paths(out / index_file(key)))
        state = {}
    saved_kept = saved.get("kept")
    if isinstance(saved_kept, dict):  # found safe to keep earlier, each with the version that wrote its rows
        kept = {str(k): _version(v) for k, v in saved_kept.items()}
    named = {*state, *kept, *old}
    tracked = set(listed_by)  # also those listed since state.json was lost and not read yet
    secret_envs = token_envs(cfg)
    t0 = time.time()
    down: dict[str, str] = {}  # the sources that could not be listed, and why
    try:
        repos = list_repos(cfg["sources"])
    except SourcesFailed as e:
        repos, down = e.repos, e.failed
    _check_shared(scope, repos, down, listed_by)
    for key in old:  # only now: a run that fails above leaves state.json and the files it names as they were
        (out / index_file(key)).unlink(missing_ok=True)
    repos = [r for r in repos if scope.reads(r.key) and not r.empty]  # the others count as no longer listed
    state, kept, old = ({k: v for k, v in x.items() if scope.reads(k)} for x in (state, kept, old))
    listed_by |= {r.key: r.source for r in repos}
    listed = {r.key for r in repos}
    if only:
        repos = [r for r in repos if only in r.key]
    stats: dict = {"repos": len(repos), "indexed": 0, "unchanged": 0, "failed": [], "refused": [], "kept": [], "notes": [],
                   "kinds": Counter()}
    stats["failed"] += [redact(f"{source}: could not list its repositories, so they stay as they were: {why}", secret_envs)
                        for source, why in down.items()]

    def unlisted(key: str) -> bool:
        """Whether this repository is missing because its source is down. Not known which source: then any may be."""
        return bool(down) and listed_by.get(key, next(iter(down))) in down

    there = {key.lower() for key in listed}  # a cached copy keeps the capitals a name had when it was made
    stats["failed"] += _tidy(scope, cache, out, lambda key: scope.reads(key) and (
        bool(only) or key.lower() in there or unlisted(key)), [*before, *listed])
    seen = set()
    for r in repos:
        seen.add(r.key)
        target = out / index_file(r.key)
        same = state.get(r.key) == r.head_sha and read_with.get(r.key) == scope.stamp(r.key)
        if not force and r.head_sha and same and target.exists():
            kinds = _kinds(target)
            if kinds is not None:
                stats["unchanged"] += 1
                stats["kinds"].update(kinds)
                continue  # a file that does not read back is indexed again below
        # Decided before the checkout, which may replace the cached clone the decision reads.
        keep = _keep_old_rows(r.key, old[r.key][0], old_version, old[r.key][1], cache) if r.key in old else None
        held_back: list[str] = []
        try:
            rows, sha = index_repo(r, cache, timeout, stats["notes"], scope, held_back)
        except Exception as e:  # one bad repo must not stop the run
            line = f"{r.key}: {e}"
            if keep is not None:
                line += f"; {keep[1]}"
                if keep[0]:
                    kept[r.key] = old_version
            elif r.key in kept:
                line += f"; still serving its rows from index version {kept[r.key]}"
            stats["failed"].append(redact(line, secret_envs))
            continue
        _write_whole(target, _jsonl(rows))
        state[r.key] = sha
        read_with[r.key] = scope.stamp(r.key)
        refused[r.key] = held_back
        kept.pop(r.key, None)
        stats["indexed"] += 1
        stats["kinds"].update(x["kind"] for x in rows)
    if not only:
        for key in [k for k in state if k not in seen and not unlisted(k)]:  # repo removed or excluded: drop it
            (out / index_file(key)).unlink(missing_ok=True)
            del state[key]
        kept = {k: v for k, v in kept.items() if k in seen or unlisted(k)}
    # Not attempted this run (filtered out by --only, or their source is down): their old rows stay under the same rule
    # as a failure.
    for key, (sha, paths) in old.items():
        if key not in seen and (only or unlisted(key)) and _keep_old_rows(key, sha, old_version, paths, cache)[0]:
            kept[key] = old_version
    stats["kept"] = sorted(kept)
    doc: dict = {"_version": INDEX_VERSION, "repos": state, "found": list(scope.found), "shared": scope.shared,
                 "read_with": {k: v for k, v in read_with.items() if k in state}}
    if left_out := {k: v for k, v in refused.items() if v and k in state}:
        doc["refused"] = left_out
    stats["refused"] = [redact(line, secret_envs) for key in sorted(left_out) for line in left_out[key]]
    if kept:
        doc["kept"] = kept
    held = {*state, *kept}
    away = {k for k in listed_by if k not in seen and (only or unlisted(k))}
    unknown = _unknown(saved.get("unknown"), "_version" not in saved, not down and not only, listed, seen - held,
                       away - held,
                       set() if only else (named | {k for k in tracked if not unlisted(k)}) - seen - held)
    if unknown:
        doc["unknown"] = unknown
        # Remember who listed them: a source that answers and no longer lists one tells that it is gone.
        held.update(unknown["among"] if "among" in unknown else listed_by.keys() - set(unknown["except"]))
    sources = {k: v for k, v in listed_by.items() if v and k in held}
    if sources:
        doc["sources"] = sources
    _write_whole(state_file, json.dumps(doc, indent=1, sort_keys=True) + "\n")
    stats["seconds"] = round(time.time() - t0, 1)
    stats["kinds"] = dict(stats["kinds"])
    stats["notes"] = [redact(n, secret_envs) for n in stats["notes"]]
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="commonbook index", description="Index the approved skills and MCP servers from your "
                                 "git forges, and the kinds that index_found in the config names.")
    ap.add_argument("-c", "--config", type=Path, default=Path("repos.yaml"))
    ap.add_argument("--cache", type=Path, default=Path(".commonbook/repos"))
    ap.add_argument("--out", type=Path, default=Path(".commonbook/index"))
    ap.add_argument("--force", action="store_true", help="re-read every repository, also unchanged ones")
    ap.add_argument("--only", help="only repositories whose key contains this text")
    a = ap.parse_args(argv)
    try:
        stats = run(a.config, a.cache, a.out, a.force, a.only)
    except Exception as e:  # a forge or config error: one redacted line instead of a traceback that may hold a token
        try:
            envs = token_envs(yaml.safe_load(a.config.read_text()) or {})
        except (OSError, yaml.YAMLError):
            envs = []
        print(redact(f"commonbook index: {type(e).__name__}: {e}", envs), file=sys.stderr)
        return 1
    print(redact(json.dumps(stats, indent=1)))
    return 1 if stats["failed"] and not stats["indexed"] and not stats["unchanged"] else 0


if __name__ == "__main__":
    sys.exit(main())
