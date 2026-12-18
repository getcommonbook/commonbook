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
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_SLUG_DROP = re.compile(r"[^a-z0-9]+")


class ShareError(Exception):
    """A proposal that could not be made. The message is safe to show to the caller."""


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


def frontmatter(skill_md: str) -> dict[str, str]:
    """name and description from the frontmatter of a SKILL.md, the two fields the indexer needs. A small reader for
    `key: value` lines (quotes stripped, `>`/`|` blocks and continuation lines joined); it is a gate, not a YAML
    parser: the indexer reads the merged file itself."""
    lines = skill_md.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ShareError("SKILL.md must start with a frontmatter block (--- on the first line)")
    try:
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration:
        raise ShareError("the frontmatter block of SKILL.md is not closed with ---") from None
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
        raise ShareError("the frontmatter of SKILL.md needs a name")
    if len(description) < DESCRIPTION_MIN:
        raise ShareError(f"the frontmatter of SKILL.md needs a description of at least {DESCRIPTION_MIN} characters")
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


def _call(target: Target, method: str, path: str, body: dict | None = None) -> dict:
    url = f"{target.base_url}/api/v1/repos/{target.repo}{path}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "commonbook-share",
        "Authorization": f"token {target.token}"})
    with _OPENER.open(req, timeout=TIMEOUT_SECONDS) as r:
        answer = json.loads(r.read(ANSWER_MAX) or b"{}")
    if not isinstance(answer, dict):
        raise ValueError("unexpected answer")
    return answer


BODY = (
    "Proposed through Commonbook (`share_skill`). The sender is not recorded here.\n\n"
    "Commonbook checked the text for secrets and private details by pattern; that check cannot know a host name, "
    "a person or a customer, so read the file before you merge. After the merge agents read this text as "
    "instructions: check that it only does what its description says. Merging is the approval: after the next index run "
    "every agent of the organisation can find this skill.\n"
)


def propose(target: Target, skill_md: str) -> dict[str, str]:
    """Put one SKILL.md on a new branch of the shared skills repository and open a pull request for it. Returns the
    folder name and the link of the pull request. Raises ShareError with a message for the caller."""
    if len(skill_md) > SKILL_MD_MAX:
        raise ShareError(f"SKILL.md is longer than {SKILL_MD_MAX} characters")
    name = slug(frontmatter(skill_md)["name"])
    found = find_private(skill_md)
    if found:
        raise ShareError("not sent: remove or replace these first, then try again: " + "; ".join(found))
    path = f"/contents/skills/{name}/SKILL.md"
    branch = f"share/{name}-{secrets.token_hex(4)}"
    try:
        base = _call(target, "GET", "").get("default_branch")
        if not isinstance(base, str) or not base:
            raise ValueError("no default branch")
        try:
            _call(target, "POST", path, {
                "content": base64.b64encode(skill_md.encode()).decode(), "message": f"Share skill: {name}",
                "branch": base, "new_branch": branch})
        except urllib.error.HTTPError as e:
            if e.code == 422:  # Gitea: the file is already there
                raise ShareError(f"a skill named {name} is already in the shared skills repository") from None
            raise
        pull = _call(target, "POST", "/pulls", {"base": base, "head": branch, "title": f"Share skill: {name}", "body": BODY})
    except ShareError:
        raise
    except urllib.error.HTTPError as e:
        raise ShareError(f"the shared skills repository refused the proposal (HTTP {e.code}); "
                         "tell the Commonbook administrator") from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ShareError("the shared skills repository could not be reached; try again later") from None
    link = pull.get("html_url")
    return {"name": name, "url": link if isinstance(link, str) else ""}
