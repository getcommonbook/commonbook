# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep a shallow working copy of each repository at its head commit.

The token is handed to git through GIT_ASKPASS reading an environment variable, so it is
never written into .git/config, a URL or the process list. The askpass script gives it only
when git asks for the forge's own host (Repo.token_host) over the clone URL's own scheme, so a
redirect to another host, or from https to plain http, gets nothing. The clone URL is http only
when the source set allow_http (forges.check_url).

Checkouts are made with core.symlinks=false: a symlink in the repository becomes a small file
holding the link target, so nothing in the working copy can point outside it. A cached copy made
before this setting is cloned again once.

The working copy has no history. When each item last changed comes from a second copy that holds the commits and folder
listings of the default branch but no file contents (last_changes).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import IO

from .forges import Repo

# $1 is git's prompt: "Username for 'https://host': " or "Password for 'https://user@host': ". The whole prompt is
# taken apart, not matched with wildcards: scheme exact, no path, the host after the last "@" exact. Quoted expansions
# are literal in case patterns and ${p#...}, so the host's [ ] (IPv6) are not globs.
_ASKPASS = """#!/bin/sh
p=$(printf '%s' "$1" | tr 'A-Z' 'a-z')
case "$p" in
  "username for '"*) d=${p#"username for '"} ;;
  "password for '"*) d=${p#"password for '"} ;;
  *) exit 1 ;;
esac
case "$d" in
  *"': ") d=${d%"': "} ;;
  *) exit 1 ;;
esac
case "$d" in
  "$COMMONBOOK_GIT_SCHEME://"*) d=${d#"$COMMONBOOK_GIT_SCHEME://"} ;;
  *) exit 1 ;;
esac
case "$d" in
  */*) exit 1 ;;
esac
[ "${d##*@}" = "$COMMONBOOK_GIT_HOST" ] || exit 1
case "$p" in
  username*) [ "$d" = "$COMMONBOOK_GIT_HOST" ] || exit 1; echo "${COMMONBOOK_GIT_USER:-x-access-token}" ;;
  *) printf '%s\\n' "$COMMONBOOK_GIT_TOKEN" ;;
esac
"""
# host[:port] with a DNS name (underscores allowed), an IPv4 address or a bracketed IPv6 literal; lowercase.
_HOST = re.compile(r"^(?:[a-z0-9._-]+|\[[0-9a-f:.]+\])(?::[0-9]{1,5})?$")
# Every git command here runs with core.symlinks=false (GIT_CONFIG_* in the environment), the clone also stores it.
_NO_SYMLINKS = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.symlinks", "GIT_CONFIG_VALUE_0": "false"}

# The commit history for last_changes: a bare copy next to the working copies, in <cache>/.history/<repository>.
HISTORY = ".history"
HISTORY_DEPTH = 2000  # commits; an item that last changed before them has no date
LEFT_BEHIND_SECONDS = 3600.0  # a temporary folder older than this is of a run that was stopped: no git command takes so long
HISTORY_TIMEOUT = 120.0  # seconds per git command: a repository whose history takes longer has no dates
_HISTORY_REF = "refs/commonbook/head"
_PARTIAL = "commonbook.partial"  # in the copy's git config, set last: whether the forge leaves the file contents out
_LOG_HEAD = re.compile(r"\x01([0-9a-f]{40,64}) ([0-9]+)")  # from --format in last_changes


def _host(url: str) -> str:
    """host[:port] of a URL, lowercased, without user info."""
    return urllib.parse.urlparse(url).netloc.rsplit("@", 1)[-1].lower()


def _env(repo: Repo, askpass: Path) -> dict:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": str(askpass), **_NO_SYMLINKS}
    env.pop("SSH_ASKPASS", None)
    token = os.environ.get(repo.token_env, "") if repo.token_env else ""
    host = (repo.token_host or "").lower()
    scheme = urllib.parse.urlparse(repo.clone_url).scheme.lower()
    # The token goes only to the forge's own host, only when the clone URL is on that host, and only over the clone
    # URL's scheme (http only exists with allow_http): a redirect to http:// on the same host gets nothing.
    if not (host and _HOST.match(host) and _host(repo.clone_url) == host and scheme in ("https", "http")):
        token, host, scheme = "", "", ""
    env["COMMONBOOK_GIT_TOKEN"] = token
    env["COMMONBOOK_GIT_HOST"] = host or "-"  # "-" never matches a prompt: askpass refuses
    env["COMMONBOOK_GIT_SCHEME"] = scheme or "-"
    env["COMMONBOOK_GIT_USER"] = "oauth2" if repo.forge == "gitea" else "x-access-token"
    return env


@contextmanager
def _credentials(repo: Repo) -> Iterator[dict]:
    """The environment for git commands that talk to the forge; the askpass script in it is gone afterwards."""
    with tempfile.TemporaryDirectory() as td:
        askpass = Path(td) / "askpass.sh"
        askpass.write_text(_ASKPASS)
        askpass.chmod(0o700)
        yield _env(repo, askpass)


def _run(args: list[str], cwd: Path | None, env: dict, timeout: float) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, errors="replace",
                       timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {r.stderr.strip()[:300]}")
    return r


def _git(args: list[str], cwd: Path | None, env: dict, timeout: float = 600) -> str:
    return _run(args, cwd, env, timeout).stdout.strip()


def _mark_file(folder: Path) -> Path:
    return folder.with_name(f".{folder.name}.made")


def _mark(folder: Path) -> None:
    """Note beside a copy that we made it, so that it is still known as ours when its git files are damaged. The inode
    number ties the note to this folder: another folder put in its place is not ours."""
    with suppress(OSError):
        _mark_file(folder).write_text(str(folder.stat().st_ino))


def _made_here(folder: Path) -> bool:
    """Whether this module made a folder: the note beside it says so (_mark), or the folder shows it."""
    with suppress(OSError, ValueError):
        if _mark_file(folder).read_text() == str(folder.stat().st_ino):
            return True
    if ours := _looks_ours(folder):
        _mark(folder)
    return ours


def _looks_ours(folder: Path) -> bool:
    """Whether the git settings of a folder are ours, for copies made before there was a note beside them. Every version
    cloned one branch with core.symlinks=false (_clone), and wrote its own settings and its own ref in a history copy
    (_new_history)."""
    working = (folder / ".git").is_dir()
    r = subprocess.run(["git", "config", "--file", str(folder / ".git" / "config" if working else folder / "config"), "--list"],
                       capture_output=True, text=True, errors="replace", timeout=60)
    lines = r.stdout.splitlines()
    if working:
        return "core.symlinks=false" in lines and any(
            line.startswith("remote.origin.fetch=+refs/heads/") and "*" not in line for line in lines)
    return "gc.autodetach=false" in lines or (folder / _HISTORY_REF).parent.is_dir()


def _remove_clone(dest: Path, cache: Path) -> None:
    """Delete a cached copy, after checking that it is a real directory inside the cache and that we made it."""
    if dest.is_symlink() or not dest.resolve().is_relative_to(cache.resolve()) or dest.resolve() == cache.resolve():
        raise RuntimeError(f"refusing to remove {dest}: not a directory inside the cache {cache}")
    if not _made_here(dest):
        raise RuntimeError(f"refusing to remove {dest}: Commonbook did not make it. Move it away, or use another cache folder")
    shutil.rmtree(dest)
    _mark_file(dest).unlink(missing_ok=True)  # last: what a failed removal leaves behind is still ours


def _folders(folder: Path) -> list[Path]:
    try:
        return [p for p in folder.iterdir() if p.is_dir() and not p.is_symlink()]
    except OSError:
        return []


def remove_copies(cache: Path, stays: Callable[[str], bool]) -> list[str]:
    """Delete the cached copies of every repository that does not stay, and what a stopped clone left behind. A folder
    that we did not make is left alone. Returns a line for each one that could not be deleted."""
    gone = [name for top in (cache, cache / HISTORY) if not top.is_symlink()
            for host in _folders(top) if not host.name.startswith(".")
            for owner in _folders(host) for name in _folders(owner)
            if not stays(f"{host.name}/{owner.name}/{name.name}")]
    gone += [left / "repo" for left in _folders(cache) if left.name.startswith((".clone-", HISTORY + "-"))
             and time.time() - left.stat().st_mtime > LEFT_BEHIND_SECONDS]
    failed = []
    for folder in gone:
        try:
            if not _made_here(folder):
                continue
            _remove_clone(folder, cache)
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            failed.append(f"could not remove the cached copy {folder.relative_to(cache)}: {e}")
            continue
        for parent in list(folder.relative_to(cache).parents)[:-1]:  # the owner and the host, when this was the last one
            with suppress(OSError):
                (cache / parent).rmdir()
    return failed


def _clone(repo: Repo, dest: Path, cache: Path, env: dict) -> None:
    """A new clone at dest. It is made beside the cached one, which stays when this fails."""
    with tempfile.TemporaryDirectory(prefix=".clone-", dir=cache) as td:
        fresh = Path(td) / "repo"
        _git(["clone", "--config", "core.symlinks=false", "--depth", "1", "--branch",
              repo.default_branch, "--single-branch", repo.clone_url, str(fresh)], None, env)
        if dest.is_symlink() or dest.exists():
            _remove_clone(dest, cache)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fresh.rename(dest)
        _mark(dest)


def checkout(repo: Repo, cache: Path) -> tuple[Path, str]:
    """Bring the cached copy to the default branch head; return (path, sha). A cached copy git cannot update (a lock
    a stopped run left behind, a damaged file) is replaced by a new clone; a folder that we did not make is not touched
    (RuntimeError). The clone URL is given on every fetch, so a changed one takes effect."""
    dest = cache / repo.key
    cache.mkdir(parents=True, exist_ok=True)
    with _credentials(repo) as env:
        if not dest.exists() or not _made_here(dest):
            _clone(repo, dest, cache, env)
        else:
            try:
                _git(["fetch", "--depth", "1", repo.clone_url, repo.default_branch], dest, env)
                _git(["reset", "--hard", "FETCH_HEAD"], dest, env)
                _git(["clean", "-fdx", "-q"], dest, env)
            except RuntimeError as e:
                try:
                    _clone(repo, dest, cache, env)
                except (RuntimeError, OSError, subprocess.SubprocessError):
                    raise e from None  # the forge is unreachable, for one: the first error says it best
        sha = _git(["rev-parse", "HEAD"], dest, env)
    return dest, sha


def symlinks(path: Path) -> frozenset[str]:
    """Repo-relative paths that git stores as symlinks (mode 120000); with core.symlinks=false they are plain files."""
    r = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=path, capture_output=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"git ls-files failed: {os.fsdecode(r.stderr).strip()[:300]}")
    out = set()
    for entry in os.fsdecode(r.stdout).split("\0"):  # as os.walk names them, also a name that is not UTF-8
        meta, _, name = entry.partition("\t")
        if meta.startswith("120000 "):
            out.add(name)
    return frozenset(out)


def _new_history(repo: Repo, dest: Path, cache: Path, env: dict) -> None:
    """A new history copy at dest. It is made beside the one we have, which stays when this fails or is stopped.

    It starts with one commit, to see whether the forge can leave the file contents out. When it can, the last
    HISTORY_DEPTH commits follow. When it cannot, they are not fetched, because that would download every version of
    every file; the copy then grows with each later fetch."""
    with tempfile.TemporaryDirectory(prefix=".history-", dir=cache) as td:
        fresh = Path(td) / "repo"
        fresh.mkdir()
        _git(["init", "-q", "--bare"], fresh, env, HISTORY_TIMEOUT)
        _git(["config", "gc.autoDetach", "false"], fresh, env, HISTORY_TIMEOUT)  # nothing at work in it after a fetch
        _git(["config", "remote.origin.url", repo.clone_url], fresh, env, HISTORY_TIMEOUT)
        fetch, refs = _history_fetch(repo)
        said = _run([*fetch, "--depth", "1", *refs], fresh, env, HISTORY_TIMEOUT).stderr
        partial = "filtering not recognized" not in said
        if partial:
            _git([*fetch, "--depth", str(HISTORY_DEPTH), *refs], fresh, env, HISTORY_TIMEOUT)
        _git(["config", _PARTIAL, "true" if partial else "false"], fresh, env, HISTORY_TIMEOUT)
        if dest.is_symlink() or dest.exists():
            _remove_clone(dest, cache)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fresh.rename(dest)
        _mark(dest)


def _history_fetch(repo: Repo) -> tuple[list[str], list[str]]:
    """The git fetch for a history copy, in two parts: options go between them."""
    return (["fetch", "--no-tags", "--filter=blob:none"],
            ["origin", f"+refs/heads/{repo.default_branch}:{_HISTORY_REF}"])


def _update_history(repo: Repo, dest: Path, env: dict) -> None:
    """Fetch what is new into the copy at dest. RuntimeError also when the copy has no _PARTIAL: it was left halfway."""
    partial = _git(["config", "--local", "--get", _PARTIAL], dest, env, HISTORY_TIMEOUT) == "true"
    _git(["config", "remote.origin.url", repo.clone_url], dest, env, HISTORY_TIMEOUT)
    since = []
    if not partial:
        # A rewritten head, or a merged branch that is older than this copy, would bring in everything before it, with
        # file contents. So ask for nothing older than the commits this copy starts with.
        starts = _git(["log", "--max-parents=0", "--format=%ct", _HISTORY_REF], dest, env, HISTORY_TIMEOUT).split()
        since = [f"--shallow-since=@{min(map(int, starts))}"]
    fetch, refs = _history_fetch(repo)
    _git([*fetch, *since, *refs], dest, env, HISTORY_TIMEOUT)


def _fetch_history(repo: Repo, dest: Path, cache: Path, env: dict) -> None:
    """Bring the bare copy of the default branch's commits and folder listings up to date. A copy that is damaged or
    was left halfway is made again."""
    if dest.exists():
        try:
            return _update_history(repo, dest, env)
        except (RuntimeError, ValueError, subprocess.SubprocessError):
            pass
    _new_history(repo, dest, cache, env)


def last_changes(repo: Repo, cache: Path, sha: str, paths: Iterable[str]) -> dict[str, str]:
    """When each path (a file, a folder, or "." for the repository) last changed on the default branch up to commit
    `sha`: the commit time of the commit, or of the merge that brought the change in. A path whose last change is
    older than the history we have is left out. RuntimeError, OSError or SubprocessError when there is no history."""
    dest = cache / HISTORY / repo.key
    with _credentials(repo) as env:
        env["LC_ALL"] = "C"  # _new_history reads a warning
        _fetch_history(repo, dest, cache, env)
    # The oldest commit of a shallow copy looks as if it added every file: it dates nothing.
    shallow = dest / "shallow"
    cut_off = set(shallow.read_text().split()) if shallow.exists() else set()
    wanted, found, when = set(paths), {}, ""
    log = ["git", "log", "--first-parent", "-m", "--name-only", "--no-renames", "-z", "--format=%x01%H %ct", sha]
    # GIT_NO_LAZY_FETCH: nothing here needs a file's contents, so git must not go and get any.
    with subprocess.Popen(log, cwd=dest, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"}, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as p:
        timer = threading.Timer(HISTORY_TIMEOUT, p.kill)  # what was read by then is newest first, so it is right
        timer.start()
        try:
            for name in _nul_separated(p.stdout):
                if not name:
                    continue
                head = _LOG_HEAD.fullmatch(name)
                if head:
                    if head[1] in cut_off:
                        break
                    # A commit can claim any time; one past the year 5138 is no date.
                    when = datetime.fromtimestamp(int(head[2]), timezone.utc).isoformat() if len(head[2]) < 12 else ""
                    continue
                parts = name.removeprefix("\n").split("/")
                for path in (".", *("/".join(parts[:n]) for n in range(1, len(parts) + 1))):
                    if path in wanted:
                        wanted.remove(path)
                        if when:
                            found[path] = when
                if not wanted:
                    break
        finally:
            timer.cancel()
            p.kill()
    return found


def _nul_separated(stream: IO[bytes]) -> Iterator[str]:
    """The NUL-terminated names in a stream, one at a time: a log can be far larger than memory."""
    rest = b""
    while chunk := stream.read(65536):
        *names, rest = (rest + chunk).split(b"\0")
        yield from (n.decode("utf-8", "replace") for n in names)


def cached_head(path: Path) -> str | None:
    """HEAD of a cached clone, or None when there is none (no .git, or git fails or hangs)."""
    if path.is_symlink() or not (path / ".git").is_dir():
        return None
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip() or None
