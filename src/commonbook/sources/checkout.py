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
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from pathlib import Path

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


def _git(args: list[str], cwd: Path | None, env: dict) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, errors="replace", timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def _symlinks_off(dest: Path, env: dict) -> bool:
    r = subprocess.run(["git", "config", "--local", "--get", "core.symlinks"], cwd=dest, env=env,
                       capture_output=True, text=True, timeout=60)
    return r.stdout.strip() == "false"


def _remove_clone(dest: Path, cache: Path) -> None:
    """Delete a cached clone, after checking it is a real directory inside the cache."""
    if dest.is_symlink() or not dest.resolve().is_relative_to(cache.resolve()) or dest.resolve() == cache.resolve():
        raise RuntimeError(f"refusing to remove {dest}: not a directory inside the cache {cache}")
    shutil.rmtree(dest)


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


def checkout(repo: Repo, cache: Path) -> tuple[Path, str]:
    """Bring the cached copy to the default branch head; return (path, sha). A cached copy git cannot update (a lock
    a stopped run left behind, a damaged file) is replaced by a new clone. The clone URL is given on every fetch, so a
    changed one takes effect."""
    dest = cache / repo.key
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        askpass = Path(td) / "askpass.sh"
        askpass.write_text(_ASKPASS)
        askpass.chmod(0o700)
        env = _env(repo, askpass)
        # A copy made before core.symlinks=false has its symlinks on disk: start over.
        if not (dest / ".git").exists() or not _symlinks_off(dest, env):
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


def head_commit_time(path: Path) -> str | None:
    """Commit time of HEAD (shallow clones have no per-file history)."""
    r = subprocess.run(["git", "log", "-1", "--format=%cI"], cwd=path, capture_output=True, text=True, timeout=60)
    return r.stdout.strip() or None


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
