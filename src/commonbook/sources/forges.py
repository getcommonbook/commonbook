# SPDX-License-Identifier: AGPL-3.0-or-later
"""List repositories on GitHub and Gitea with their default branch and head commit.

Standard library only. Tokens come from the environment (GITHUB_TOKEN, GITEA_TOKEN) and are
sent as headers; they never end up in clone URLs, logs or the index. The Authorization header is
dropped when a redirect leaves the scheme and host it was meant for, and forge and clone URLs must be
https unless the source says `allow_http: true` (a token over plain http is readable on the wire).
"""
from __future__ import annotations

import fnmatch
import json
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Repo:
    forge: str  # "github" | "gitea"
    full_name: str  # owner/name
    clone_url: str
    default_branch: str
    web_url: str
    archived: bool = False
    head_sha: str | None = None
    token_env: str = ""
    token_host: str = ""  # host[:port] git may send the token to; empty: never send it
    source: str = ""  # which source of the config listed it, as _source_name writes it
    empty: bool = False  # no commits yet: there is nothing to read

    @property
    def key(self) -> str:
        host = urllib.parse.urlparse(self.web_url).netloc
        return f"{host}/{self.full_name}"


class _AuthStripRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but keep the credential (Authorization, X-Api-Key) only while scheme and host stay what
    they were."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]  # stdlib signature
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old, nxt = urllib.parse.urlparse(req.full_url), urllib.parse.urlparse(new.full_url)
            if (old.scheme, old.netloc.lower()) != (nxt.scheme, nxt.netloc.lower()):
                for name in list(new.headers):  # urllib stores header names capitalised
                    if name.lower() in ("authorization", "x-api-key"):
                        new.remove_header(name)
        return new


_OPENER = urllib.request.build_opener(_AuthStripRedirect)


def check_url(url: str, allow_http: bool, what: str) -> str:
    """Return url when its scheme is https (or http with allow_http); raise ValueError otherwise."""
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if scheme == "https" or (scheme == "http" and allow_http):
        return url
    hint = " (set allow_http: true on the source to allow plain http)" if scheme == "http" else ""
    raise ValueError(f"{what} {url!r} is not https{hint}")


def _get(url: str, token: str | None, scheme: str = "token") -> tuple[object, dict]:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "commonbook-indexer"})
    if token:
        req.add_header("Authorization", f"{scheme} {token}")
    with _OPENER.open(req, timeout=30) as r:
        return json.loads(r.read()), dict(r.headers)


def _included(name: str, include: list[str], exclude: list[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in include or ["*"]) and not any(fnmatch.fnmatch(name, p) for p in exclude or [])


def _host(url: str) -> str:
    return urllib.parse.urlparse(url).netloc.rsplit("@", 1)[-1].lower()


def _allow_http(src: dict) -> bool:
    return src.get("allow_http") is True


def gitea(src: dict) -> list[Repo]:
    base = check_url(src["url"].rstrip("/"), _allow_http(src), "gitea url")
    owner = src["owner"]
    token = os.environ.get(src.get("token_env", "GITEA_TOKEN")) or None
    out: list[Repo] = []
    page = 1
    while True:
        # /repos/search needs only the repository scope (a /users/... listing would also need read:user),
        # and returns just what the token may see; filter on the owner here.
        res, _ = _get(f"{base}/api/v1/repos/search?limit=50&page={page}", token)
        if not isinstance(res, dict) or not isinstance(res.get("data"), list):
            raise ValueError("the forge sent no list of repositories")  # not an empty list: that would drop them all
        data = res["data"]
        if not data:
            break
        for r in data:
            if r["owner"]["login"].lower() != owner.lower():
                continue
            if not _included(r["name"], src.get("include", []), src.get("exclude", [])):
                continue
            if r.get("archived") and not src.get("archived", False):
                continue
            clone = check_url(r["clone_url"], _allow_http(src), f"clone URL of {r['full_name']}")
            out.append(Repo("gitea", r["full_name"], clone, r["default_branch"], r["html_url"], r.get("archived", False),
                            token_env=src.get("token_env", "GITEA_TOKEN"), token_host=_host(base), empty=bool(r.get("empty"))))
        page += 1
    return [r if r.empty else _with_head_gitea(base, r, token) for r in out]


def _with_head_gitea(base: str, r: Repo, token: str | None) -> Repo:
    try:
        data, _ = _get(f"{base}/api/v1/repos/{r.full_name}/branches/{urllib.parse.quote(r.default_branch, safe='')}", token)
        sha = data["commit"]["id"]  # type: ignore[index]
    except Exception:
        sha = None
    return Repo(**{**r.__dict__, "head_sha": sha})


def github(src: dict) -> list[Repo]:
    token = os.environ.get(src.get("token_env", "GITHUB_TOKEN")) or None
    base = check_url(src.get("api", "https://api.github.com").rstrip("/"), _allow_http(src), "github api")
    # Git hosts live next to their API: github.com for api.github.com, the same host for Enterprise (/api/v3).
    api_host = _host(base)
    token_host = api_host.removeprefix("api.")
    who = f"orgs/{src['org']}" if "org" in src else f"users/{src['user']}"
    out: list[Repo] = []
    page = 1
    while True:
        data, _ = _get(f"{base}/{who}/repos?per_page=100&page={page}", token, "Bearer")
        if not isinstance(data, list):
            raise ValueError("the forge sent no list of repositories")
        if not data:
            break
        for r in data:
            if not _included(r["name"], src.get("include", []), src.get("exclude", [])):
                continue
            if r.get("archived") and not src.get("archived", False):
                continue
            if r.get("size", 1) == 0:
                continue
            clone = check_url(r["clone_url"], _allow_http(src), f"clone URL of {r['full_name']}")
            out.append(Repo("github", r["full_name"], clone, r["default_branch"], r["html_url"], r.get("archived", False),
                            token_env=src.get("token_env", "GITHUB_TOKEN"), token_host=token_host))
        page += 1
    res = []
    for r in out:
        try:
            data, _ = _get(f"{base}/repos/{r.full_name}/commits/{urllib.parse.quote(r.default_branch, safe='')}", token, "Bearer")
            sha = data["sha"]  # type: ignore[index]
        except Exception:
            sha = None
        res.append(Repo(**{**r.__dict__, "head_sha": sha}))
    return res


_FIELDS: dict[str, type] = {"type": str, "include": list, "exclude": list, "archived": bool, "token_env": str, "allow_http": bool}
_OWN_FIELDS: dict[str, dict[str, type]] = {"gitea": {"url": str, "owner": str}, "github": {"api": str, "org": str, "user": str}}


def check_sources(sources: object) -> None:
    """ValueError unless this is a list of sources that can be asked. A mistake in one would look as if its repositories
    were gone, so nothing is read or removed before all of them are right."""
    if not isinstance(sources, list) or not sources:
        raise ValueError("sources must be a list with at least one source")
    for n, src in enumerate(sources, 1):
        kind = src.get("type") if isinstance(src, dict) else None
        if kind not in ("gitea", "github"):
            raise ValueError(f"source {n}: type must be gitea or github")
        fields = _FIELDS | _OWN_FIELDS[kind]
        for key, value in src.items():
            if key not in fields:
                raise ValueError(f"source {n}: unknown key {key!r}; a {kind} source can have {', '.join(fields)}")
            if type(value) is not fields[key] or value == "" or (
                    isinstance(value, list) and not all(isinstance(v, str) and v for v in value)):
                raise ValueError(f"source {n}: {key} must be " + {str: "a text", list: "a list of texts", bool: "true or false"}[fields[key]])
        if kind == "gitea" and not ("url" in src and "owner" in src):
            raise ValueError(f"source {n}: a gitea source needs url and owner")
        if kind == "github" and ("org" in src) == ("user" in src):
            raise ValueError(f"source {n}: a github source needs either org or user")
        address = "url" if kind == "gitea" else "api"
        if address in src and not _host(check_url(src[address], _allow_http(src), f"source {n}: {address}")):
            raise ValueError(f"source {n}: {address} has no host")


class SourcesFailed(Exception):
    """Some sources could not be listed: `failed` says which and why, `repos` holds what the others listed."""

    def __init__(self, repos: list[Repo], failed: dict[str, str]):
        super().__init__("; ".join(f"{source}: {why}" for source, why in failed.items()))
        self.repos = repos
        self.failed = failed


def _source_name(src: dict) -> str:
    """A source as the log and state.json name it: its type, address (without user info) and owner."""
    url = str(src.get("api", "https://api.github.com") if src.get("type") == "github" else src.get("url") or "")
    try:
        where = _host(url) + urllib.parse.urlparse(url).path.rstrip("/")
    except ValueError:
        where = "(not a valid address)"
    return f"{src.get('type')} {where} {src.get('org') or src.get('user') or src.get('owner')}"


def list_repos(sources: list[dict]) -> list[Repo]:
    """The repositories of every source. A source that fails does not stop the others: SourcesFailed is raised after
    the last one. When no source could be listed there is nothing to go on with, and its own error is raised."""
    repos: list[Repo] = []
    failed: dict[str, str] = {}
    errors: list[Exception] = []
    for s in sources:
        name = _source_name(s)
        try:
            repos += [replace(r, source=name) for r in (gitea(s) if s["type"] == "gitea" else github(s))]
        except Exception as e:  # network, an odd answer, a source without an owner
            failed[name] = f"{type(e).__name__}: {e}"
            errors.append(e)
    if errors and len(errors) == len(sources):
        raise errors[-1]
    if errors:
        raise SourcesFailed(repos, failed)
    return repos
