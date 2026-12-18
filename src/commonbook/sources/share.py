# SPDX-License-Identifier: AGPL-3.0-or-later
"""Propose a skill for the organisation's shared skills repository, as a pull request.

The administrator sets this up once on the server (COMMONBOOK_SHARE_URL, COMMONBOOK_SHARE_REPO and
COMMONBOOK_SHARE_TOKEN); a user needs no repository, token or git. A proposal is one SKILL.md on a new branch plus
a pull request, so nothing reaches the index until somebody with rights on that repository merges it: the merge is
the approval, and the indexer picks the skill up afterwards like any other file in git.

Before anything is sent, the text is checked for secrets and for private details (see find_private). The check
names the line and the kind of finding, never the value. The proposal does not record who sent it.

Standard library only. Gitea is the only forge for now. The token is sent as a header, never put in a URL or a
log line, and error text from the forge is not passed on.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass

from .forges import _OPENER, check_url

URL_ENV = "COMMONBOOK_SHARE_URL"  # base URL of the Gitea server, for example https://git.example
REPO_ENV = "COMMONBOOK_SHARE_REPO"  # owner/name of the shared skills repository
TOKEN_ENV = "COMMONBOOK_SHARE_TOKEN"  # a token that may write to that one repository
ALLOW_HTTP_ENV = "COMMONBOOK_SHARE_ALLOW_HTTP"  # "true": allow plain http (the token is then readable on the wire)

SKILL_MD_MAX = 64 * 1024  # characters
SLUG_MAX = 64
DESCRIPTION_MIN = 20
TIMEOUT_SECONDS = 20
ANSWER_MAX = 1024 * 1024  # bytes read of one answer of the forge
# What can be shared: kind -> (folder in the shared repository, file name, branch prefix of a proposal).
SHARED = {"skill": ("skills", "SKILL.md", "share"), "mcp": ("mcps", "MCP.md", "share-mcp")}
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_SLUG_DROP = re.compile(r"[^a-z0-9]+")


class ShareError(Exception):
    """A proposal that could not be made or handled. The message is safe to show to the caller; `status` is the
    HTTP status the admin API answers with."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Target:
    base_url: str
    repo: str
    token: str

    def __repr__(self) -> str:  # the token must not end up in a log line or a traceback
        return f"Target(base_url={self.base_url!r}, repo={self.repo!r})"


def load_target(env: Mapping[str, str] | None = None) -> Target | None:
    """The shared skills repository from the environment; None when sharing is not set up (none of the three
    variables is set). A partial or invalid setup raises ValueError, so a typo does not silently switch it off."""
    env = os.environ if env is None else env
    url, repo, token = ((env.get(k) or "").strip() for k in (URL_ENV, REPO_ENV, TOKEN_ENV))
    if not (url or repo or token):
        return None
    missing = [k for k, v in ((URL_ENV, url), (REPO_ENV, repo), (TOKEN_ENV, token)) if not v]
    if missing:
        raise ValueError(f"sharing needs {URL_ENV}, {REPO_ENV} and {TOKEN_ENV}; missing: {', '.join(missing)}")
    if not _REPO.fullmatch(repo) or ".." in repo:
        raise ValueError(f"{REPO_ENV} must be owner/name")
    allow_http = (env.get(ALLOW_HTTP_ENV) or "").strip().lower() == "true"
    parsed = urllib.parse.urlparse(url)
    if not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(f"{URL_ENV} must be a plain base URL")
    return Target(check_url(url, allow_http, URL_ENV).rstrip("/"), repo, token)


def slug(name: str) -> str:
    """The folder name of a shared skill: lower case letters, digits and single dashes."""
    text = _SLUG_DROP.sub("-", name.strip().lower()).strip("-")
    if not text or len(text) > SLUG_MAX:
        raise ShareError(f"the skill name must give a folder name of 1 to {SLUG_MAX} letters, digits and dashes")
    return text


def frontmatter(skill_md: str, file: str = "SKILL.md") -> dict[str, str]:
    """name and description from the frontmatter of a SKILL.md or MCP.md, the two fields the indexer needs. A small reader for
    `key: value` lines (quotes stripped, `>`/`|` blocks and continuation lines joined); it is a gate, not a YAML
    parser: the indexer reads the merged file itself."""
    lines = skill_md.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ShareError(f"{file} must start with a frontmatter block (--- on the first line)")
    try:
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration:
        raise ShareError(f"the frontmatter block of {file} is not closed with ---") from None
    fields: dict[str, str] = {}
    key = None
    for line in lines[1:end]:
        m = re.match(r"([A-Za-z_][A-Za-z0-9_-]*):(.*)$", line)
        if m:
            key, value = m.group(1), m.group(2).strip()
            if value[:1] in ("'", '"') and value.find(value[0], 1) > 0:
                value = value[1:value.find(value[0], 1)]  # a quoted value ends at its closing quote
            else:
                value = re.sub(r"\s+#.*$", "", value)  # a YAML comment after a plain value
            fields[key] = "" if value in (">", "|", ">-", "|-", ">+", "|+") else value
        elif key and line[:1] in (" ", "\t"):
            fields[key] = f"{fields[key]} {line.strip()}".strip()
    name, description = fields.get("name", ""), fields.get("description", "")
    if not name:
        raise ShareError(f"the frontmatter of {file} needs a name")
    if len(description) < DESCRIPTION_MIN:
        raise ShareError(f"the frontmatter of {file} needs a description of at least {DESCRIPTION_MIN} characters")
    return {"name": name, "description": description}


def _private_v4(m: re.Match[str]) -> bool:
    a, b = int(m.group(1)), int(m.group(2))
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 100 and 64 <= b <= 127)


def _mixed(m: re.Match[str]) -> bool:
    value = m.group("value")
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


# (kind, pattern, extra test). Kinds are what the caller is told; the matched text is never returned.
# Every repeat that can start at many positions of a line is bounded, so a long line costs linear time.
_FINDINGS: tuple[tuple[str, re.Pattern[str], object], ...] = (
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), None),
    ("access token", re.compile(
        r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}"
        r"|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,})"), None),
    ("JSON web token", re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{5}"), None),
    ("authorization header", re.compile(r"(?i)\bauthorization:\s{0,5}(?:token|basic|bearer)\s{1,5}(?P<value>[^\s'\"<>{}$]{16,})"), _mixed),
    ("bearer token", re.compile(r"(?i)\bbearer\s{1,5}(?P<value>[A-Za-z0-9._~+/-]{20,})"), _mixed),
    ("password in a URL", re.compile(r"\b[a-z][a-z0-9+.-]{0,20}://[^\s/:@]{1,100}:[^\s/@]{1,200}@"), None),
    ("secret value", re.compile(
        r"(?i)(?:password|passwd|secret|token|api[_-]?key)\w{0,40}\s{0,5}[:=]\s{0,5}['\"]?(?P<value>[^\s'\"<>{}$()\[\]`]{12,})"),
     _mixed),
    ("e-mail address", re.compile(
        r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@(?!example\.)[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}\b"), None),
    ("private IP address", re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}(?![\d.])"), _private_v4),
    ("home folder path", re.compile(r"(?:/home/|/Users/|[A-Za-z]:\\Users\\)(?!(?:you|user|username|me|name)\b)[A-Za-z0-9._-]+"), None),
)
FINDINGS_MAX = 20


def find_private(text: str) -> list[str]:
    """Secrets and private details in a text, as "line N: kind", at most FINDINGS_MAX. A pattern check: it catches
    the common shapes (keys, tokens, passwords, e-mail addresses, private IP addresses, home folder paths) and
    cannot know a host name, a person or a customer. The person who merges the proposal still reads it."""
    found: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern, test in _FINDINGS:
            if any(test is None or test(m) for m in pattern.finditer(line)):  # type: ignore[operator]
                found.append(f"line {number}: {kind}")  # one finding per line: the first, most serious kind
                if len(found) >= FINDINGS_MAX:
                    return found
                break
    return found


def _call(target: Target, method: str, path: str, body: dict | None = None, kind: type = dict):  # type: ignore[no-untyped-def]
    """One call to the forge's API for the shared repository; the JSON answer must be a `kind` (dict or list). An
    empty answer (204) counts as an empty `kind`."""
    url = f"{target.base_url}/api/v1/repos/{target.repo}{path}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "commonbook-share",
        "Authorization": f"token {target.token}"})
    with _OPENER.open(req, timeout=TIMEOUT_SECONDS) as r:
        raw = r.read(ANSWER_MAX)
    answer = json.loads(raw) if raw.strip() else kind()
    if not isinstance(answer, kind):
        raise ValueError("unexpected answer")
    return answer


BODY = (
    "Proposed through Commonbook (`share_skill`). The sender is not recorded here.\n\n"
    "Commonbook checked the text for secrets and private details by pattern; that check cannot know a host name, "
    "a person or a customer, so read the file before you merge. After the merge agents read this text as "
    "instructions: check that it only does what its description says. Merging is the approval: after the next index run "
    "every agent of the organisation can find this skill.\n"
)


def propose(target: Target, skill_md: str, kind: str = "skill") -> dict[str, str]:
    """Put one SKILL.md (kind "skill") or MCP.md (kind "mcp") on a new branch of the shared repository and open a
    pull request for it. Returns the folder name, the link and the number of the pull request. Raises ShareError
    with a message for the caller."""
    folder, file, prefix = SHARED[kind]
    if len(skill_md) > SKILL_MD_MAX:
        raise ShareError(f"{file} is longer than {SKILL_MD_MAX} characters")
    name = slug(frontmatter(skill_md, file)["name"])
    found = find_private(skill_md)
    if found:
        raise ShareError("not sent: remove or replace these first, then try again: " + "; ".join(found))
    path = f"/contents/{folder}/{name}/{file}"
    branch = f"{prefix}/{name}-{secrets.token_hex(4)}"
    label = "skill" if kind == "skill" else "MCP server"
    try:
        base = _default_branch(target)
        waiting = _call(target, "GET", f"/pulls?state=open&sort=oldest&limit={PROPOSALS_MAX}", kind=list)
        if any(isinstance(p, dict) and _proposal(p, target, base) == (kind, name) for p in waiting):
            raise ShareError(f"a {label} named {name} is already waiting for approval", 409)
        try:
            _call(target, "POST", path, {
                "content": base64.b64encode(skill_md.encode()).decode(), "message": f"Share {label}: {name}",
                "branch": base, "new_branch": branch})
        except urllib.error.HTTPError as e:
            if e.code == 422:  # Gitea: the file is already there
                raise ShareError(f"a {label} named {name} is already in the shared skills repository") from None
            raise
        pull = _call(target, "POST", "/pulls", {"base": base, "head": branch, "title": f"Share {label}: {name}", "body": BODY})
    except ShareError:
        raise
    except urllib.error.HTTPError as e:
        raise ShareError(f"the shared skills repository refused the proposal (HTTP {e.code}); "
                         "tell the Commonbook administrator") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ShareError("the shared skills repository could not be reached; try again later") from None
    link, number = pull.get("html_url"), pull.get("number")
    return {"name": name, "url": link if isinstance(link, str) else "", "id": number if isinstance(number, int) else 0,
            "sha": _head_sha(pull)}


# ---------- handling proposals (the admin page) ----------
_BRANCH = re.compile(r"(share|share-mcp)/([a-z0-9]+(?:-[a-z0-9]+)*)-[0-9a-f]{8}")
_KIND_OF = {prefix: kind for kind, (_, _, prefix) in SHARED.items()}
PROPOSALS_MAX = 50
_REVIEW_MARK = re.compile(r"<!-- commonbook-review:([A-Za-z0-9+/=]{1,8000}):([0-9a-f]{64}) -->")
_SHA = re.compile(r"[0-9a-f]{40,64}")
VERDICTS = ("ok", "doubt", "reject")


def _forge(what: str):  # type: ignore[no-untyped-def]
    """Decorator: forge and network errors of an admin action become ShareError with a neutral message."""
    def wrap(fn):  # type: ignore[no-untyped-def]
        @functools.wraps(fn)  # the admin log names the action by its function name
        def inner(*args, **kwargs):  # type: ignore[no-untyped-def]
            try:
                return fn(*args, **kwargs)
            except ShareError:
                raise
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise ShareError("this proposal is no longer there", 404) from None
                raise ShareError(f"the shared skills repository refused to {what} (HTTP {e.code})") from None
            except (OSError, ValueError, http.client.HTTPException):
                raise ShareError("the shared skills repository could not be reached; try again later", 503) from None
        return inner
    return wrap


def _head_sha(pull: dict) -> str:
    head = pull.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    return sha if isinstance(sha, str) and _SHA.fullmatch(sha) else ""


def _proposal(pull: dict, target: Target, default_branch: str) -> tuple[str, str] | None:
    """(kind, folder name) when this pull request is an open proposal as propose() makes them, else None: open,
    from a share branch of the shared repository itself (not a fork: the page reads the file from this repository)
    into its default branch."""
    head, base = pull.get("head"), pull.get("base")
    ref = head.get("ref") if isinstance(head, dict) else None
    m = _BRANCH.fullmatch(ref) if isinstance(ref, str) else None
    if not m or pull.get("state") != "open" or pull.get("merged") is True or not isinstance(base, dict):
        return None
    repo = head.get("repo")
    full_name = repo.get("full_name") if isinstance(repo, dict) else None
    if not isinstance(full_name, str) or full_name.lower() != target.repo.lower() or base.get("ref") != default_branch:
        return None
    return _KIND_OF[m.group(1)], m.group(2)


def _only_its_file(target: Target, number: int, kind: str, name: str) -> bool:
    """Whether the pull request changes exactly the one file a proposal is: approving merges the whole pull
    request, so anything more would be merged without the administrator having seen it."""
    folder, file, _ = SHARED[kind]
    files = _call(target, "GET", f"/pulls/{number}/files?limit=5", kind=list)
    if len(files) != 1 or not isinstance(files[0], dict):
        return False
    one = files[0]  # a new file only: a rename would move an approved text here and delete it where it was
    return (one.get("filename") == f"{folder}/{name}/{file}" and one.get("status") == "added"
            and not one.get("previous_filename"))


def _default_branch(target: Target) -> str:
    base = _call(target, "GET", "").get("default_branch")
    if not isinstance(base, str) or not base:
        raise ValueError("no default branch")
    return base


def _review_key(target: Target) -> bytes:
    return hashlib.sha256(b"commonbook-review\0" + target.token.encode()).digest()


def _review_of(target: Target, body: object, sha: str) -> dict | None:
    """The AI review kept in the text of the pull request, when Commonbook itself put it there (the mark is signed
    with a key derived from the server's token) and it is about the commit `sha`. Anything else is no review."""
    m = _REVIEW_MARK.search(body) if isinstance(body, str) else None
    if not m:
        return None
    signed = hmac.new(_review_key(target), m.group(1).encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signed, m.group(2)):
        return None
    try:
        packed = json.loads(base64.b64decode(m.group(1), validate=True))
    except ValueError:
        return None
    review = packed.get("review") if isinstance(packed, dict) else None
    if not isinstance(review, dict) or review.get("verdict") not in VERDICTS or not sha or packed.get("sha") != sha:
        return None
    points = review.get("points")
    return {"verdict": review["verdict"], "summary": str(review.get("summary") or "")[:600],
            "points": [str(p)[:200] for p in points[:8]] if isinstance(points, list) else []}


def _file(target: Target, kind: str, name: str, ref: str | None) -> str:
    folder, file, _ = SHARED[kind]
    path = f"/contents/{folder}/{name}/{file}"
    if ref:
        path += "?" + urllib.parse.urlencode({"ref": ref})
    content = _call(target, "GET", path).get("content")
    if not isinstance(content, str):
        raise ValueError("no content")
    return base64.b64decode(content).decode("utf-8", "replace")[:SKILL_MD_MAX]


@_forge("list the proposals")
def proposals(target: Target) -> list[dict]:
    """The open proposals, oldest first: id, kind, name, the text as proposed (under "skill_md" for both kinds),
    when, the pattern findings on that text (it may have changed since it was sent) and the AI review when one
    was attached."""
    base = _default_branch(target)
    pulls = _call(target, "GET", f"/pulls?state=open&sort=oldest&limit={PROPOSALS_MAX}", kind=list)
    found = []
    for pull in pulls:
        what = _proposal(pull, target, base) if isinstance(pull, dict) else None
        sha = _head_sha(pull) if isinstance(pull, dict) else ""
        if what is None or not sha or not isinstance(pull.get("number"), int):
            continue
        kind, name = what
        try:
            if not _only_its_file(target, pull["number"], kind, name):
                continue
            text = _file(target, kind, name, pull["head"]["ref"])
        except urllib.error.HTTPError:
            continue  # the branch or the file is gone: nothing to approve
        created = pull.get("created_at")
        found.append({"id": pull["number"], "kind": kind, "name": name, "sha": sha, "skill_md": text,
                      "created": created if isinstance(created, str) else "", "checks": find_private(text),
                      "review": _review_of(target, pull.get("body"), sha)})
    return found


def _open_proposal(target: Target, number: int) -> tuple[str, str, str, str]:
    """(kind, name, branch, head commit) of one open proposal; ShareError 404 for anything else."""
    pull = _call(target, "GET", f"/pulls/{number}")
    what = _proposal(pull, target, _default_branch(target))
    sha = _head_sha(pull)
    if what is None or not sha or not _only_its_file(target, number, *what):
        raise ShareError("this proposal is no longer there", 404)
    return what[0], what[1], pull["head"]["ref"], sha


@_forge("approve the proposal")
def approve(target: Target, number: int, sha: str) -> str:
    """Merge one open proposal and remove its branch. `sha` is the commit the administrator was shown: a proposal
    that changed since is refused, and the forge is told to merge that commit only. Returns the folder name."""
    kind, name, _, current = _open_proposal(target, number)
    if not sha or sha != current:
        raise ShareError("this proposal changed after you opened it; refresh and read it again", 409)
    try:
        _file(target, kind, name, None)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    else:
        raise ShareError(f"{name} is already in the shared list; reject this proposal", 409)
    try:
        _call(target, "POST", f"/pulls/{number}/merge",
              {"do": "merge", "delete_branch_after_merge": True, "head_commit_id": sha})
    except urllib.error.HTTPError as e:
        if e.code in (405, 409):
            raise ShareError("this proposal cannot be approved as it is (it conflicts with the shared skills, or the "
                             "repository does not let Commonbook merge)", 409) from None
        raise
    return name


@_forge("reject the proposal")
def reject(target: Target, number: int) -> str:
    """Close one open proposal and remove its branch. Returns the skill's folder name."""
    _, name, ref, _ = _open_proposal(target, number)
    _call(target, "PATCH", f"/pulls/{number}", {"state": "closed"})
    try:
        _call(target, "DELETE", "/branches/" + urllib.parse.quote(ref, safe="/"))
    except (urllib.error.HTTPError, OSError, ValueError, http.client.HTTPException):
        pass  # the proposal is closed; a branch that stays behind is clutter, not a proposal
    return name


@_forge("store the review")
def attach_review(target: Target, number: int, review: dict, sha: str) -> None:
    """Keep the AI review with the proposal (in the text of the pull request), for the admin page. It is signed
    and names the commit it judged, so nobody else can put a review there and it does not outlive a change."""
    packed = base64.b64encode(json.dumps({"sha": sha, "review": review}).encode()).decode()
    if len(packed) > 8000:
        raise ValueError("review too long")
    signed = hmac.new(_review_key(target), packed.encode(), hashlib.sha256).hexdigest()
    _call(target, "PATCH", f"/pulls/{number}", {"body": f"{BODY}\n<!-- commonbook-review:{packed}:{signed} -->\n"})


@_forge("read it")
def shared(target: Target, kind: str, name: str) -> str:
    """The SKILL.md of an approved shared skill, or the MCP.md of an approved shared MCP server (on the default
    branch)."""
    try:
        return _file(target, kind, slug(name), None)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            label = "skill" if kind == "skill" else "MCP server"
            raise ShareError(f"no shared {label} named {slug(name)}", 404) from None
        raise


def shared_skill(target: Target, name: str) -> str:
    return shared(target, "skill", name)
