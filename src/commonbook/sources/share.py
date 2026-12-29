# SPDX-License-Identifier: AGPL-3.0-or-later
"""Propose a skill for the organisation's shared skills repository, as a pull request.

The administrator sets this up once on the server (COMMONBOOK_SHARE_URL, COMMONBOOK_SHARE_REPO and
COMMONBOOK_SHARE_TOKEN); a user needs no repository, token or git. A proposal is one commit on a new branch with the
SKILL.md and the other text files of the skill's folder, plus a pull request, so nothing reaches the index until
somebody with rights on that repository merges it: the merge is the approval, and the indexer picks the skill up
afterwards like any other file in git. A new version of a skill that is already there goes the same way: its commit
changes, adds and removes files in that skill's folder only. An MCP server is its MCP.md and, when a program must be
able to connect to it from the MCP registry (mcp/registry.py), a server.json beside it, held to the rules of
server_json.py when it is proposed, approved and put back.

Before anything is sent, every text is checked for secrets and for private details (see find_private). The check
names the file, the line and the kind of finding, never the value. The proposal does not name who sent it: it carries
a mark from which only this server can tell whether a given caller did (_sender_mark), for proposals_of().

The name and description are read by the indexer's own code (indexer/detect.py), so a proposal that is accepted is
indexed under what the administrator saw. Gitea is the only forge for now. The token is sent as a header, never put in
a URL or a log line, and error text from the forge is not passed on.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import http.client
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from ..indexer.codeowners import GITEA_LOCATIONS, read_as_gitea
from ..indexer.detect import _LISTING_KEY, FRONTMATTER_CHARS, MAX_BYTES, NAME_CHARS, Deadline, FrontmatterError, clean_line, hidden, read_frontmatter
from . import server_json
from .forges import _OPENER, Repo, check_url

log = logging.getLogger("commonbook.share")

URL_ENV = "COMMONBOOK_SHARE_URL"  # base URL of the Gitea server, for example https://git.example
REPO_ENV = "COMMONBOOK_SHARE_REPO"  # owner/name of the shared skills repository
NO_REPO = "none"  # as its value: there is no shared repository
WEB_URL_ENV = "COMMONBOOK_SHARE_WEB_URL"  # the address in the links of that Gitea, when it is not the one in URL_ENV
TOKEN_ENV = "COMMONBOOK_SHARE_TOKEN"  # a token that may write to that one repository
ALLOW_HTTP_ENV = "COMMONBOOK_SHARE_ALLOW_HTTP"  # "true": allow plain http (the token is then readable on the wire)

SKILL_MD_MAX = 64 * 1024  # characters
FRONTMATTER_MAX = 8 * 1024  # characters before the closing ---: the admin page parses it on every load, and YAML is slow
# A skill may bring more text files from its folder (scripts, references, templates). Limits in characters:
FILES_MAX = 50  # extra files besides SKILL.md
FILE_MAX = 64 * 1024  # one extra file
TOTAL_MAX = 512 * 1024  # SKILL.md and every extra file together
PATH_MAX = 200  # one path inside the skill folder
SEGMENT_MAX = 100  # one part of that path (_SEGMENT: a letter or digit and at most 99 more)
DEPTH_MAX = 5  # folders and the file name together: "a/b/c/d/e.md" is the deepest path
SLUG_MAX = 64
DESCRIPTION_MIN = 20
TIMEOUT_SECONDS = 20
ANSWER_MAX = 1024 * 1024  # bytes read of one answer of the forge
# What can be shared: kind -> (folder in the shared repository, file name, branch prefix of a proposal).
SHARED = {"skill": ("skills", "SKILL.md", "share"), "mcp": ("mcps", "MCP.md", "share-mcp")}
# Branch prefix of a proposal for a new version of what is shared already.
UPDATE_PREFIXES = {"skill": "share-update", "mcp": "share-mcp-update"}
LABELS = {"skill": "skill", "mcp": "MCP server"}
SERVER_JSON = "server.json"  # beside an MCP.md, optional: what a program needs to connect (server_json.py)
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")  # no leading dot, so no hidden file and no ".."
_SLUG_DROP = re.compile(r"[^a-z0-9]+")


class ShareError(Exception):
    """A proposal that could not be made or handled. The message is safe to show to the caller; `status` is the
    HTTP status the admin API answers with. `made` names what was changed all the same, for the audit: with `unsure`
    the forge did not say whether it was."""

    def __init__(self, message: str, status: int = 502, made: str = "", unsure: bool = False):
        super().__init__(message)
        self.status = status
        self.made = made
        self.unsure = unsure


@dataclass(frozen=True)
class Update:
    """What a new version of a shared skill does to the files of its folder: paths inside it, sorted."""
    added: list[str]
    changed: list[str]
    removed: list[str]
    same: list[str]


@dataclass(frozen=True)
class Target:
    base_url: str
    repo: str
    token: str
    until: float | None = None  # time.monotonic() after which no call is made or waited for; see _within
    web_url: str = ""  # the address in the links of this Gitea, when it is not base_url

    @property
    def key(self) -> str:
        return _key(self.web_url or self.base_url, self.repo)

    def __repr__(self) -> str:  # the token must not end up in a log line or a traceback
        return f"Target(base_url={self.base_url!r}, repo={self.repo!r})"


def _check_address(url: str, web_url: str, repo: str) -> None:
    """ValueError when these are no plain base URLs and owner/name; never with the value, which can hold a password."""
    if not _REPO.fullmatch(repo) or ".." in repo:
        raise ValueError(f"{REPO_ENV} must be owner/name")
    for name, value in ((URL_ENV, url), (WEB_URL_ENV, web_url or url)):
        try:
            parsed = urllib.parse.urlparse(value)
        except ValueError:
            parsed = urllib.parse.urlparse("")
        if not parsed.netloc or "@" in parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError(f"{name} must be a plain base URL")


def _key(url: str, repo: str) -> str:
    """The index key (host/owner/name, in lower case) of a repository on the Gitea with this address in its links."""
    return f"{urllib.parse.urlparse(url).netloc}/{repo}".lower()


def approved_key(env: Mapping[str, str] | None = None) -> str | None:
    """The index key of the shared repository, for the indexer, which has no token. None: not set. "": the operator says
    that there is none. ValueError for half a setup or a wrong value."""
    env = os.environ if env is None else env
    url, web_url, repo = ((env.get(k) or "").strip() for k in (URL_ENV, WEB_URL_ENV, REPO_ENV))
    if repo.lower() == NO_REPO:
        return ""
    if not (url or repo):
        return None
    if not (url and repo):
        raise ValueError(f"{URL_ENV if repo else REPO_ENV} is not set for the sync, and {REPO_ENV if repo else URL_ENV} is")
    _check_address(url, web_url, repo)
    return _key(web_url or url, repo)


def approved_place(kind: str, path: str) -> bool:
    """Whether approving puts an item of this kind at this path (its folder) of the shared repository."""
    folder, _, name = path.partition("/")
    return kind in SHARED and folder == SHARED[kind][0] and bool(name) and "/" not in name


def _within(target: Target, seconds: float) -> Target:
    """The same repository, with a deadline for all calls made with it together."""
    return replace(target, until=time.monotonic() + seconds)


def load_target(env: Mapping[str, str] | None = None) -> Target | None:
    """The shared skills repository from the environment; None when sharing is not set up (none of the three
    variables is set). A partial or invalid setup raises ValueError, so a typo does not silently switch it off."""
    env = os.environ if env is None else env
    url, web_url, repo, token = ((env.get(k) or "").strip() for k in (URL_ENV, WEB_URL_ENV, REPO_ENV, TOKEN_ENV))
    if not (url or repo or token) or repo.lower() == NO_REPO:
        return None
    missing = [k for k, v in ((URL_ENV, url), (REPO_ENV, repo), (TOKEN_ENV, token)) if not v]
    if missing:
        raise ValueError(f"sharing needs {URL_ENV}, {REPO_ENV} and {TOKEN_ENV}; missing: {', '.join(missing)}")
    _check_address(url, web_url, repo)
    allow_http = (env.get(ALLOW_HTTP_ENV) or "").strip().lower() == "true"
    return Target(check_url(url, allow_http, URL_ENV).rstrip("/"), repo, token, web_url=web_url)


def slug(name: str) -> str:
    """The folder name of a shared skill: lower case letters, digits and single dashes."""
    text = _SLUG_DROP.sub("-", name.strip().lower()).strip("-")
    if not text or len(text) > SLUG_MAX:
        raise ShareError(f"the skill name must give a folder name of 1 to {SLUG_MAX} letters, digits and dashes")
    return text


def frontmatter(skill_md: str, file: str = "SKILL.md") -> dict[str, str]:
    """name and description from the frontmatter of a SKILL.md or MCP.md, read by the indexer's own reader and cleaned
    as it cleans them (it shows the first SUMMARY_CHARS characters of the description as the summary). Refused, with
    what to change: frontmatter the indexer could not read, or a name or description it would index as something else
    than the text says. The Claude Code hook mirrors the checks that need no YAML (commonbook_hint.py)."""
    lines = skill_md.removeprefix("\ufeff").split("\n")
    if lines[0].rstrip() != "---":
        raise ShareError(f"{file} must start with a frontmatter block (--- on the first line)")
    closing = next((i for i, line in enumerate(lines[1:], 1) if line.startswith("---")), 0)
    if not closing or lines[closing].rstrip() != "---":
        raise ShareError(f"the frontmatter block of {file} is not closed with ---")
    if len("\n".join(lines[:closing])) > FRONTMATTER_MAX:
        raise ShareError(f"the frontmatter of {file} is longer than {FRONTMATTER_MAX} characters; move text to the body")
    try:
        meta, _ = read_frontmatter(skill_md)
    except FrontmatterError as e:
        where = f" (line {e.line})" if e.line else ""
        raise ShareError(f"the frontmatter of {file} is not YAML the index can read{where}; for a text with a colon, "
                         "a # or quotes, write \"description: >\" and put the text on the next line, indented") from None
    fields: dict[str, str] = {}
    for key in ("name", "description"):
        value = meta.get(key)
        if value is not None and not isinstance(value, str):
            raise ShareError(f"the {key} in the frontmatter of {file} is not read as text; put it between double quotes")
        if sum(re.match(rf"['\"]?{key}['\"]?\s*:", line) is not None for line in lines[1:closing]) > 1:
            raise ShareError(f"the frontmatter of {file} has more than one {key}; keep one")
        fields[key] = clean_line(value or "", SKILL_MD_MAX)
    name, description = fields["name"], fields["description"]
    if not name:
        raise ShareError(f"the frontmatter of {file} needs a name")
    if len(name) > NAME_CHARS:
        raise ShareError(f"the name in the frontmatter of {file} is longer than {NAME_CHARS} characters")
    if len(description) < DESCRIPTION_MIN:
        raise ShareError(f"the frontmatter of {file} needs a description of at least {DESCRIPTION_MIN} characters")
    return {"name": name, "description": description}


def _private_v4(m: re.Match[str]) -> bool:
    a, b = int(m.group(1)), int(m.group(2))
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168) or (a == 100 and 64 <= b <= 127)


def _mixed_text(value: str) -> bool:
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def _mixed(m: re.Match[str]) -> bool:
    return _mixed_text(m.group("value"))


# The end of a name that says something about a secret and does not hold it: token_endpoint, password_hasher, secretName.
# A whole word of the name, so PASSWORD_PROFILE does not end in "file".
_PLACES = "endpoint|ur[il]|path|file|dir"
_KINDS = "hasher|alg|algorithm|method|type|name|ref|class|model|header|arn"
_ABOUT = re.compile(rf"(?:^|_)(?i:{_PLACES}|{_KINDS})$|(?<=[a-z0-9])(?=[A-Z])(?i:{_PLACES}|{_KINDS})$|^izer$")
_ABOUT_PLACE = re.compile(rf"(?:^|_)(?i:{_PLACES})$|(?<=[a-z0-9])(?=[A-Z])(?i:{_PLACES})$")
# One part of a readable name: words in one case or in camelCase, with at most one number (sha256, b64encode, PBKDF2Hasher).
# A random value changes case and has digits all over. Every run of letters can be read in one way only, so this is linear.
_LETTERS = r"(?:(?:[A-Z]+(?![A-Za-z])|[A-Z]?[a-z]{2,}(?![a-z]))+|[A-Za-z])?"
_WORD = re.compile(rf"{_LETTERS}\d{{0,4}}{_LETTERS}|\d{{1,12}}")
# Digits that belong to a term or a version. Any other digit in readable words can be a year or number in a password.
_TERM = re.compile(r"(?i:(?<![a-z])(?:sha(?:1|224|256|384|512)|md5|oauth2|saml2|base64|b64|utf8|pbkdf2|argon2|s3|k8s"
                   r"|v\d{1,2}|(?:db|app|key|token)\d))(?!\d)|(?<=[a-z])V\d{1,2}(?![\da-z])")
_DATE = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-][\d:]+)?")
_PLACE = re.compile(r"https?://[^/]+/|(?:~|\.{1,2})/|/(?:app|etc|home|mnt|opt|root|run|secrets|srv|tmp|usr|var|vault)/")
_PLACEHOLDER = re.compile(r"your[-_](?:[a-z]+[-_])*(?:key|token|secret|password)(?:[-_]\d+)?")
_SETTING = re.compile(r"(?:settings|config|cfg|conf|self|this|process|import|os|env|environ|args|opts|options|params|props"
                      r"|ctx|context|var|local|module|secrets|credentials|creds)\.(?:\w+\.)*\w*(?i:key|token|secret|password)\w*")
_ENV_LINE = re.compile(r"[A-Z0-9_]+[=:]")
_NAMED_INSIDE = re.compile(r"(?i)(?:password|passwd|secret|token|api[_-]?key)\w{0,40}:")  # a value with a name of its own
_LITERAL = re.compile(r"['\"]([^\s'\"]{12,200})['\"]")


def _words(value: str) -> bool:
    return all(_WORD.fullmatch(part) for part in re.split(r"[-_./:]", value))


def _code(m: re.Match[str], value: str, after: str) -> bool:
    """Whether a readable value without quotes is code: a call or lookup (hashlib.sha256(data)), a setting that names
    what it holds (settings.openai_v1_key), or any variable behind a name in quotes ({"api_key": openai_v1_key}). Not
    in NAME=value or NAME: value, which is how an env file looks, and not with a number between the brackets."""
    if m.group("quote") or _ENV_LINE.match(m.group(0)) or not ("." in value or "_" in value):
        return False
    if after[:1] in ("(", "["):
        return not after[1:2].isdigit() and ((")" if after[0] == "(" else "]") in after or not after[1:].strip())
    return _SETTING.fullmatch(value) is not None or m.group("named") is not None


def _secret(m: re.Match[str]) -> bool:
    """Whether the value behind a name like password or api_key can be a secret. When in doubt it is: the sender can
    write a line differently, and a password that was shared cannot be taken back. Only a value of readable words is
    let through, with no digits but those of a term or version, when it is code, a web address or a path. Behind a name
    in quotes (JSON) also a date, a placeholder, and any readable value of a name that is only about a secret."""
    value = m.group("value").rstrip("\\,;")
    if not _mixed(m):
        return False
    named, about = m.group("named") is not None, m.group("about")
    if named and (_DATE.fullmatch(value) or _PLACEHOLDER.fullmatch(value)):
        return False
    if len(value) > 200 or not _words(value.removeprefix("~")) or _NAMED_INSIDE.search(value):
        return True
    if named and _ABOUT.search(about):
        return False
    after = m.string[m.end():m.end() + 200]
    if any(_mixed_text(t) and (t.isalnum() or not _words(t)) for t in _LITERAL.findall(after)):
        return True  # a text that can be a secret follows it on the line
    place = _PLACE.match(value) or (value[0] == "/" and _ABOUT_PLACE.search(about))
    return any(c.isdigit() for c in _TERM.sub("", value)) or not (place or _code(m, value, after))


# (kind, pattern, extra test). Kinds are what the caller is told; the matched text is never returned.
# Every repeat that can start at many positions of a line is bounded, so a long line costs linear time.
_FINDINGS: tuple[tuple[str, re.Pattern[str], object], ...] = (
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), None),
    ("access token", re.compile(
        r"\b(?:AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}"
        r"|xox[abprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,}|AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])|npm_[A-Za-z0-9]{36}"
        # a Slack webhook is a secret as a whole; the example in Slack's own documentation ends in a row of X
        r"|hooks\.slack\.com/(?:services|workflows|triggers)/\w{1,40}/\w{1,40}/(?:\w{1,40}/)?(?!X+\b)\w{16,})"), None),
    ("JSON web token", re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{5}"), None),
    ("authorization header", re.compile(r"(?i)\bauthorization:\s{0,5}(?:token|basic|bearer)\s{1,5}(?P<value>[^\s'\"<>{}$]{16,})"), _mixed),
    ("bearer token", re.compile(r"(?i)\bbearer\s{1,5}(?P<value>[A-Za-z0-9._~+/-]{20,})"), _mixed),
    ("password in a URL", re.compile(r"\b[a-z][a-z0-9+.-]{0,20}://(?:[^\s/:@]{0,100}:[^\s/@]{1,200}"
                                    r"|[0-9A-Fa-f]{32,64}:?)@"), None),  # a token as the user, without a password
    # The name may be quoted ("api_key": "..."), with the quotes escaped too. _secret says which values are none.
    ("secret value", re.compile(
        r"(?i)(?:password|passwd|secret|token|api[_-]?key)(?P<about>\w{0,40})(?P<named>\\?['\"])?\s{0,5}[:=]\s{0,5}"
        r"(?P<quote>\\?['\"])?(?P<value>[^\s'\"<>{}$()\[\]`]{12,})"),
     _secret),
    ("e-mail address", re.compile(
        r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@(?!example\.)[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}\b"), None),
    ("private IP address", re.compile(r"(?<![\d.])(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}(?!\d|\.\d)"), _private_v4),
    ("home folder path", re.compile(
        r"(?:/home/|/Users/|[A-Za-z]:\\Users\\)"
        r"(?!(?:you|user|me|name|(?:user|your)[_-]?name)(?![A-Za-z0-9_-]|\.[A-Za-z0-9]))[A-Za-z0-9._-]+"), None),
)
FINDINGS_MAX = 20
SECRET_KINDS = frozenset(("private key", "access token", "JSON web token", "authorization header", "bearer token",
                          "password in a URL", "secret value"))
# A sign-in that a manual writes as an example: postgresql://user:password@localhost, https://x:${TOKEN}@git.example.
# Only with no user, a plain word or a placeholder as the user: a token can stand there too. Or the default account of a
# program on this machine: postgres:postgres@localhost. A variable without braces is in capitals or named after what it
# holds ($db_password): a password can start with a $ too.
_PUT_HERE = (r"(?-i:\$[A-Z][A-Z0-9_]{0,59})|\$(?:[a-z]{1,20}_){0,3}(?:pass(?:word|wd)?|pwd|secret|token|key)"
             r"|\$?\{{1,2}\w{1,60}\}{1,2}|<[\w -]{1,60}>")
_EXAMPLE_LOGIN = re.compile(rf"(?i)://(?:(?:[a-z][a-z_.-]{{0,23}}\d{{0,2}}|{_PUT_HERE})?:"
                            rf"(?:pass(?:word|wd)?|pwd|secret|token|x{{3,60}}|\*{{3,60}}|\.{{3}}|{_PUT_HERE})@"
                            r"|([a-z]{1,16}):\1@(?=(?:localhost|127\.0\.0\.1|\[::1\])(?![\w.-])))")
# A token that is only a row of x after its prefix.
_EXAMPLE_TOKEN = re.compile(r"(?<![\w-])(?:sk-(?:ant-|proj-)?|gh[pousr]_|github_pat_|glpat-|npm_)(?:x{8,}+|X{8,}+)(?![\w-])")


def find_secrets(text: str, each: Callable[[], None] = lambda: None) -> tuple[list[tuple[int, str]], int]:
    """(line, kind) of every line that holds a secret, by the patterns of find_private, and how many lines hold only a
    private detail (an address, an e-mail address, a home folder). For the indexer, which reads what is in git already
    and keeps no secret; a detail is no reason to leave out what a team made for its own servers. An example of a
    sign-in in a URL or of a token does not count, but whatever else is in its line does. `each` is called for every
    line, and may raise to stop."""
    found, details = [], 0
    for number, line in enumerate(text.splitlines(), 1):
        each()
        kind = _finding(line)
        if kind == "access token":
            line = _EXAMPLE_TOKEN.sub("", line)
            kind = _finding(line)
        if kind == "password in a URL":  # nothing more serious in the line, so no token of a known form is taken out
            kind = _finding(_EXAMPLE_LOGIN.sub("://", line))
        if kind in SECRET_KINDS:
            found.append((number, str(kind)))
        else:
            details += kind is not None
    return found, details


def find_private(text: str) -> list[str]:
    """Secrets and private details in a text, as "line N: kind", at most FINDINGS_MAX. A pattern check: it catches
    the common shapes (keys, tokens, passwords, e-mail addresses, private IP addresses, home folder paths) and
    cannot know a host name, a person or a customer. The person who merges the proposal still reads it."""
    found: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        kind = _finding(line)
        if kind:
            found.append(f"line {number}: {kind}")
            if len(found) >= FINDINGS_MAX:
                return found
    return found


def _finding(line: str) -> str | None:
    """The first, most serious kind of finding in one line, or None."""
    for kind, pattern, test in _FINDINGS:
        if any(test is None or test(m) for m in pattern.finditer(line)):  # type: ignore[operator]
            return kind
    return None


def redacted(path: str) -> tuple[str, str | None]:
    """A path as findings name it, and the kind of finding in the path itself (None for none). A part of the path
    that is a finding is replaced by "***", so a message never carries the value."""
    kind = _finding(path)
    for _, pattern, test in _FINDINGS if kind else ():
        path = pattern.sub(lambda m: "***" if test is None or test(m) else m.group(0), path)  # type: ignore[operator]
    return path, kind


def _shown(path: object) -> str:
    """A path as a refusal names it: quoted, cut short, control characters escaped. Never the content."""
    return json.dumps(redacted(str(path)[:PATH_MAX + 1])[0])  # a secret in a path is never repeated, whatever the refusal


# File names the indexer reads as an index entry of their own (indexer/detect.py): a SKILL.md or MCP.md anywhere,
# a package.json or pyproject.toml (an MCP server when it depends on an MCP SDK), and a README.md below the top of
# the folder (a document; the one at the top belongs to the skill). Inside a proposal they would add an entry with a
# name and description of its own to the index, so no part of a path may have one of these names, in any case.
MARKER_NAMES = ("skill.md", "mcp.md", "package.json", "pyproject.toml")
NESTED_MARKER_NAMES = ("readme.md",)
# Folders of generated files. The hook leaves them out (SHARE_SKIP_DIRS there), so a shared file in one could never be
# compared, and a new version from a user's copy would drop it.
GENERATED_NAMES = ("node_modules",)  # __pycache__, the other one, already fails _SEGMENT
# Characters a reader does not see or that turn text around: the ones the indexer removes (detect.hidden, which says
# where a joiner or an emoji selector may stand), and the Unicode line and paragraph separators. A byte order mark is
# fine as the first character of a text.
_HIDDEN = hidden("\u2028\u2029")
_SURROGATE = re.compile("[\ud800-\udfff]")  # a lone surrogate: no UTF-8 for it


def _line(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def check_text(where: str, text: str) -> None:
    """Refuse a text that holds a NUL, a lone surrogate or a hidden character (_HIDDEN). `where` names the file; the
    refusal names it and the line, never the content."""
    if "\0" in text:
        raise ShareError(f"{where} holds a NUL character; only text files can be shared")
    m = _SURROGATE.search(text)
    if m:
        raise ShareError(f"{where} line {_line(text, m.start())} is not valid Unicode text (a lone surrogate)")
    m = _HIDDEN.search(text, 1 if text.startswith("\ufeff") else 0)
    if m:
        raise ShareError(f"{where} line {_line(text, m.start())} holds an invisible, bidi or control character "
                         f"(U+{ord(m.group()):04X}) in a place where it has no use; remove it")


def check_path(path: object, main: str = "SKILL.md") -> list[str]:
    """The parts of one path of an extra file, after the checks every path must pass on its own: relative, POSIX,
    inside the skill folder, safe characters, not too long or deep, not `main` itself, no name the indexer reads
    as an entry of its own (MARKER_NAMES, NESTED_MARKER_NAMES) and nothing generated (GENERATED_NAMES). Raises ShareError that names the path."""
    if not isinstance(path, str):
        raise ShareError("files must map a path to the text of that file")
    where = _shown(path)
    if not path or len(path) > PATH_MAX:
        raise ShareError(f"the path {where} must be 1 to {PATH_MAX} characters")
    if "\\" in path or "\0" in path:
        raise ShareError(f"the path {where} must use / between folders, with no backslash or NUL")
    if path.startswith("/"):
        raise ShareError(f"the path {where} must be relative to the skill folder, not absolute")
    segments = path.split("/")
    if len(segments) > DEPTH_MAX:
        raise ShareError(f"the path {where} is deeper than {DEPTH_MAX} levels")
    for segment in segments:
        if not segment:
            raise ShareError(f"the path {where} has an empty part (// or a / at the end)")
        if segment == "..":
            raise ShareError(f"the path {where} goes up with ..; it must stay inside the skill folder")
        if segment.startswith("."):
            raise ShareError(f"the path {where} has a hidden part (a name that starts with a dot)")
        if not _SEGMENT.fullmatch(segment):
            raise ShareError(f"the path {where} may only use letters, digits, '.', '_' and '-' in each part, "
                             f"starting with a letter or digit, at most {SEGMENT_MAX} characters a part")
    if path.lower() == main.lower():
        raise ShareError(f"the path {where} is {main} itself: pass that text as the main text, not in files")
    for segment in segments:
        if segment.lower() in MARKER_NAMES:
            raise ShareError(f"the path {where} has a part named {segment}: the index would read it as an entry "
                             "of its own; rename it")
        if segment in GENERATED_NAMES:
            raise ShareError(f"the path {where} has a part named {segment}, which holds generated files: leave it out")
    if len(segments) > 1 and segments[-1].lower() in NESTED_MARKER_NAMES:
        raise ShareError(f"the path {where} is a README.md in a subfolder: the index would read it as a document "
                         "of its own; rename it or move it to the top of the skill folder")
    return segments


def check_files(skill_md: str, files: Mapping[str, str] | None, main: str = "SKILL.md") -> list[tuple[str, str]]:
    """The extra files of a skill as (path, text), sorted by path, after the checks of their shape: count, size,
    paths (check_path, and no two that differ only in case or are a file and a folder at once) and every text,
    `main` included (check_text). `main` is the file name of the main text, which no extra file may take. Raises
    ShareError that names the path and the line, never the content."""
    if len(skill_md) > SKILL_MD_MAX:
        raise ShareError(f"{main} is longer than {SKILL_MD_MAX} characters")
    check_text(main, skill_md)
    if not files:
        return []
    if not isinstance(files, Mapping):
        raise ShareError("files must map a path to the text of that file")
    if len(files) > FILES_MAX:
        raise ShareError(f"at most {FILES_MAX} files besides {main}")
    total = len(skill_md)
    seen: dict[str, str] = {}  # lower case path -> path, for duplicates that differ only in case
    folders: set[str] = set()  # lower case folders the paths go through
    for path, text in files.items():
        segments = check_path(path, main)
        if not isinstance(text, str):
            raise ShareError("files must map a path to the text of that file")
        where = _shown(path)
        lower = path.lower()
        if lower in seen:
            raise ShareError(f"the paths {_shown(seen[lower])} and {where} differ only in upper and lower case")
        seen[lower] = path
        folders.update("/".join(segments[:i]).lower() for i in range(1, len(segments)))
        if len(text) > FILE_MAX:
            raise ShareError(f"the file {where} is longer than {FILE_MAX} characters")
        check_text(f"the file {where}", text)
        total += len(text)
    clash = sorted(folders & seen.keys())
    if clash:
        raise ShareError(f"the path {_shown(seen[clash[0]])} is both a file and a folder")
    if total > TOTAL_MAX:
        raise ShareError(f"{main} and its files are longer than {TOTAL_MAX} characters together")
    return sorted(files.items())


def findings(skill_md: str, files: list[tuple[str, str]] | None = None, main: str = "SKILL.md") -> list[str]:
    """find_private over the main text and every extra file, as "<path> line N: kind", and over every path of an
    extra file, as "path of <path>: kind" with the matched part left out; at most FINDINGS_MAX."""
    found: list[str] = []
    for path, text in [(main, skill_md), *(files or [])]:
        shown, kind = redacted(path)
        if kind:
            found.append(f"path of {shown}: {kind}")
        found.extend(f"{shown} {finding}" for finding in find_private(text))
        if len(found) >= FINDINGS_MAX:
            return found[:FINDINGS_MAX]
    return found


class _AnswerTooLong(ValueError):
    """An answer of the forge over ANSWER_MAX."""


def _call(target: Target, method: str, path: str, body: dict | None = None,  # type: ignore[no-untyped-def]
          kind: type | tuple[type, ...] | None = dict, most: int = ANSWER_MAX):
    """One call to the forge's API for the shared repository; the JSON answer must be a `kind` (dict or list, or a
    tuple of both). An empty answer (204) counts as an empty `kind` (the first of a tuple). None: the answer is not
    read, for a call that repeats what it was sent (it can be over `most`, the bytes read of an answer)."""
    url = f"{target.base_url}/api/v1/repos/{target.repo}{path}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "commonbook-share",
        "Authorization": f"token {target.token}"})
    left = TIMEOUT_SECONDS if target.until is None else min(TIMEOUT_SECONDS, target.until - time.monotonic())
    if left <= 0:
        raise TimeoutError("no time left")
    with _OPENER.open(req, timeout=left) as r:
        if kind is None:
            return None
        raw = bytearray()
        while len(raw) <= most:  # in parts, so an answer that trickles in stops at the deadline too
            part = r.read1(min(256 * 1024, most + 1 - len(raw)))
            if not part:
                break
            raw += part
            if target.until is not None and time.monotonic() > target.until:
                raise TimeoutError("no time left")
    if len(raw) > most:
        raise _AnswerTooLong("answer too long")
    answer = json.loads(raw) if raw.strip() else (kind[0] if isinstance(kind, tuple) else kind)()
    if not isinstance(answer, kind):
        raise ValueError("unexpected answer")
    return answer


BODY = (
    "Proposed through Commonbook (`share_skill`). The sender is not named here.\n\n"
    "Commonbook checked the text for secrets and private details by pattern; that check cannot know a host name, "
    "a person or a customer, so read every file before you merge. After the merge agents read these texts as "
    "instructions: check that it only does what its description says. Merging is the approval: after the next index run "
    "every agent of the organisation can find this skill.\n"
)


def _update_operations(target: Target, base: str, kind: str, name: str, texts: Mapping[str, str],
                       version: str) -> tuple[list[dict], Update]:
    """The file operations that turn the shared skill or MCP server `name` into `texts` (path in its folder -> text), and what they
    do. `version` is the one get_skill or get_mcp gave the sender: when the folder changed since, a new version made from that copy
    would undo the change, so it is refused. A file that the tool serves and that is not in `texts` is removed; one it leaves out (an image, a file that is
    too big) stays, since the sender never saw it. Each operation names the object it replaces, so the forge refuses it
    when the file changed in the meantime."""
    folder, label = SHARED[kind][0], LABELS[kind]
    cache: dict = {}
    oid = _folder_id(target, _branch_tip(target, base), folder, name, cache)
    if oid is None:
        raise ShareError(f"there is no shared {label} named {name} to update; leave update out to propose a new {label}", 404)
    if version != oid:
        raise ShareError(f"the shared {label} {name} is not at the version you gave; fetch it again with get_{kind}, make "
                         "your changes in that text and pass its version", 409)
    old = _tree(target, oid, cache, recursive=True, most=FOLDER_ENTRIES_MAX)
    if old is None:
        raise ShareError(f"the shared {label} {name} has more files than Commonbook can update", 409)
    old = {path: entry for path, entry in old.items() if entry[1] != "tree"}
    missing = old.keys() - texts.keys()
    served = {SERVER_JSON} if kind == "mcp" else {p for p, _ in shared_files(target, kind, name)[1]} if missing else set()
    update = Update([], [], sorted(missing & served), sorted(missing - served))
    after = [path.split("/") for path in (old.keys() - served) | texts.keys()]
    folders = {"/".join(parts[:i]) for parts in after for i in range(1, len(parts))}
    if len(after) + len(folders) > FOLDER_ENTRIES_MAX:  # _proposal_files would not list it, so nobody could handle it
        raise ShareError(f"the shared {label} {name} would have more files than Commonbook can update", 409)
    where = f"{folder}/{name}"
    operations = [{"operation": "delete", "path": f"{where}/{path}", "sha": old[path][2]} for path in update.removed]
    for path, text in sorted(texts.items()):
        raw = text.encode()
        content = base64.b64encode(raw).decode()
        if path not in old:
            update.added.append(path)
            operations.append({"operation": "create", "path": f"{where}/{path}", "content": content})
            continue
        mode, _, sha = old[path]
        if mode not in _FILE_MODES:
            raise ShareError(f"{_shown(path)} is not a plain file in the shared {label}, so it cannot be updated here", 409)
        if sha == _blob_id(raw, len(sha)):
            update.same.append(path)
        else:
            update.changed.append(path)
            operations.append({"operation": "update", "path": f"{where}/{path}", "content": content, "sha": sha})
    if not operations:
        raise ShareError(f"nothing to update: the shared {label} {name} already has exactly these files", 409)
    if kind == "mcp" and SERVER_JSON in update.changed:
        was = _server_at(target, old[SERVER_JSON][2])
        if was is not None and was["version"] == server_json_of(texts[SERVER_JSON])["version"]:
            raise ShareError(f"{SERVER_JSON} changed but its version did not; give it a new version, so programs see the "
                             "difference")
    update.same.sort()
    return operations, update


def _blob_id(raw: bytes, length: int) -> str:
    """The object id git gives a file with these bytes, in a repository whose ids are `length` hex characters."""
    return hashlib.new("sha256" if length == 64 else "sha1", b"blob %d\0" % len(raw) + raw).hexdigest()


# ---------- the server.json of an MCP server ----------
def server_json_files(data: object) -> dict[str, str]:
    """What a server.json that an agent sends adds to the files of its proposal, for propose()."""
    if data is None:
        return {}
    try:
        return {SERVER_JSON: server_json.write(data)}
    except server_json.Invalid as e:
        raise ShareError(f"{SERVER_JSON} {e}") from None


def server_json_of(text: str) -> dict:
    """The server.json in `text`, held to the rules of a proposal; ShareError with the reason when it breaks one. The
    texts are also checked as a program reads them, without the escapes of JSON."""
    try:
        data = server_json.read(text)
    except server_json.Invalid as e:
        raise ShareError(f"{SERVER_JSON}: {redacted(str(e))[0]}") from None
    for path, value in server_json.strings(data):
        where = f"{SERVER_JSON} at {redacted(path)[0]}"
        check_text(where, value)
        kind = _finding(value)
        if kind:
            raise ShareError(f"{where} holds a private detail: {kind}")
    return data


def _server_at(target: Target, oid: str) -> dict | None:
    """The server.json with this object id; None when it is not one that a proposal could bring."""
    raw = _blob(target, oid)
    try:
        return server_json_of(raw.decode("utf-8")) if raw is not None and len(raw) <= FILE_MAX * 4 else None
    except (ShareError, UnicodeDecodeError):
        return None


def server_files(target: Target, commit: str, cache: dict) -> dict[str, str]:
    """The object id of the server.json of every shared MCP server that has one, by folder name, at `commit`: the folders
    mcps/<name>/ with an MCP.md and a server.json that are plain files, and nothing deeper."""
    folder, file, _ = SHARED["mcp"]
    top = _tree(target, commit, cache)
    entry = (top or {}).get(folder)
    inside = _tree(target, entry[2], cache, recursive=True) if entry and entry[1] == "tree" else {}
    if top is None or inside is None:
        raise ShareError("the shared skills repository has too many entries to list", 409)
    plain = {path: oid for path, (mode, _, oid) in inside.items() if mode in _FILE_MODES}
    return {name: plain[path] for path in plain if path.endswith(f"/{SERVER_JSON}")
            and _SEGMENT.fullmatch(name := path.removesuffix(f"/{SERVER_JSON}")) and f"{name}/{file}" in plain}


def _check_server_name(target: Target, commit: str, name: str, text: str) -> None:
    """Refuse a server.json whose server name another shared MCP server has already: a program finds a server by it."""
    wanted = server_json_of(text)["name"].lower()
    others = [oid for folder, oid in server_files(target, commit, {}).items() if folder != name] if commit else []
    with ThreadPoolExecutor(LOOK_WORKERS, thread_name_prefix="commonbook-servers") as pool:
        if any(other and other["name"].lower() == wanted for other in pool.map(lambda oid: _server_at(target, oid), others)):
            raise ShareError(f"another shared MCP server has the name in this {SERVER_JSON} already; choose another name", 409)


def propose(target: Target, skill_md: str, kind: str = "skill",
            files: Mapping[str, str] | None = None, update: str = "", agent: str | None = None) -> dict:
    """Put one SKILL.md (kind "skill") or MCP.md (kind "mcp"), and for a skill its extra text files (path in the
    skill folder -> text), for an MCP server its server.json (server_json_files), in one commit on a new branch of the
    shared repository and open a pull request for it.
    With `update`, the version get_skill or get_mcp gave of one that is shared already, they are a new version of it,
    complete: a file left out is removed. `agent` is the caller, who can then follow the proposal (proposals_of); its
    name is not stored.
    Returns the folder name, the link and the number of the pull request, and under "update" what a new version does
    to the files (None for a new skill). Raises ShareError with a message for the caller."""
    folder, file, prefix = SHARED[kind]
    if files and kind == "mcp" and set(files) != {SERVER_JSON}:
        raise ShareError(f"only a skill can bring more files; an MCP server is its {file} and {SERVER_JSON}")
    extra = check_files(skill_md, files, file)
    name = slug(frontmatter(skill_md, file)["name"])
    found = findings(skill_md, extra, file)
    if found:
        raise ShareError("not sent: remove or replace these first, then try again: " + "; ".join(found))
    server = dict(extra).get(SERVER_JSON) if kind == "mcp" else None
    if server is not None:
        server_json_of(server)
    branch = f"{UPDATE_PREFIXES[kind] if update else prefix}/{name}-{secrets.token_hex(4)}"
    label = LABELS[kind]
    title = f"{'Update' if update else 'Share'} {label}: {name}"
    done: Update | None = None
    # Gitea's change-files call (POST /contents): every file in one commit on the new branch, made from `branch`.
    operations = [{"operation": "create", "path": f"{folder}/{name}/{path}",
                   "content": base64.b64encode(text.encode()).decode()} for path, text in [(file, skill_md), *extra]]
    made = False  # whether the branch may be there
    try:
        base = _default_branch(target)
        if any(isinstance(p, dict) and _proposal(p, target, base) == (kind, name) for p in _open_pulls(target)):
            raise ShareError(f"a {label} named {name} is already waiting for approval", 409)
        if server is not None:
            _check_server_name(target, _tip(target)[1], name, server)
        if update:
            operations, done = _update_operations(target, base, kind, name, {file: skill_md, **dict(extra)}, update)
        made = True
        try:
            _call(target, "POST", "/contents", {"branch": base, "new_branch": branch,
                                                "message": title, "files": operations}, kind=None)
        except urllib.error.HTTPError as e:
            made = e.code >= 500
            # Gitea answers 422 for a file that is already there, but also for a branch that exists or a path it
            # refuses; only a folder of this name on the default branch is "already there".
            if e.code == 422 and not update and _exists(target, f"{folder}/{name}", base):
                raise ShareError(f"a {label} named {name} is already in the shared skills repository") from None
            raise
        pull = _call(target, "POST", "/pulls", {"base": base, "head": branch, "title": title,
                                                "body": BODY + (_sender_mark(target, branch, agent) if agent else "")})
    except ShareError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as e:  # urllib's HTTPError is an OSError
        if made:
            _delete_branch(target, branch)
        if isinstance(e, urllib.error.HTTPError):
            raise ShareError(f"the shared skills repository refused the proposal (HTTP {e.code}); "
                             "tell the Commonbook administrator") from None
        raise ShareError("the shared skills repository could not be reached; try again later") from None
    link, number = pull.get("html_url"), pull.get("number")
    return {"name": name, "url": link if isinstance(link, str) else "", "id": number if isinstance(number, int) else 0,
            "sha": _head_sha(pull), "update": done}


def _pulls(target: Target, state: str, sort: str, most: int | None = None) -> list:
    """The first `most` (PROPOSALS_MAX) pull requests of the shared repository in this state and order. When a page of them is
    over ANSWER_MAX they are read one by one, and one that is too long by itself (no proposal: propose() makes them
    far smaller) is None."""
    def read(limit: int, page: int) -> list:
        return _call(target, "GET", f"/pulls?state={state}&sort={sort}&limit={limit}&page={page}", kind=list)

    found: list = []
    for start in range(0, most or PROPOSALS_MAX, PULLS_PAGE):
        try:
            pulls = read(PULLS_PAGE, start // PULLS_PAGE + 1)
        except _AnswerTooLong:
            pulls = []
            for number in range(start + 1, start + PULLS_PAGE + 1):
                try:
                    one = read(1, number)
                except _AnswerTooLong:
                    one = [None]
                if not one:
                    break
                pulls += one
        found += pulls
        if len(pulls) < PULLS_PAGE:
            break
    return found


def _open_pulls(target: Target) -> list:
    """The oldest PROPOSALS_MAX open pull requests of the shared repository, oldest first."""
    return _pulls(target, "open", "oldest")


def _delete_branch(target: Target, branch: str) -> None:
    """Remove the branch of a proposal that is over or never became one. A branch that stays is clutter, no proposal,
    so a failure is only logged."""
    try:
        _call(target, "DELETE", "/branches/" + urllib.parse.quote(branch, safe="/"), kind=None)
    except (OSError, ValueError, http.client.HTTPException) as e:
        log.warning("the branch %s of the shared repository could not be removed (%s)", branch, type(e).__name__)


def _exists(target: Target, path: str, ref: str) -> bool:
    """Whether a file or folder is at `path` on `ref`."""
    try:
        _call(target, "GET", f"/contents/{urllib.parse.quote(path)}?" + urllib.parse.urlencode({"ref": ref}),
              kind=(dict, list))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise
    return True


# ---------- handling proposals (the admin page) ----------
_BRANCH = re.compile(r"(share|share-mcp|share-update|share-mcp-update)/([a-z0-9]+(?:-[a-z0-9]+)*)-[0-9a-f]{8}")
_KIND_OF = {prefix: kind for kind, (_, _, prefix) in SHARED.items()} | {prefix: kind for kind, prefix in UPDATE_PREFIXES.items()}
PROPOSALS_MAX = 50
PULLS_PAGE = 25  # pull requests of one call: each can hold a review, and an answer is read up to ANSWER_MAX
# Tree listings (GET /git/trees/{sha}): entries asked for per page (Gitea caps it at DEFAULT_GIT_TREES_PER_PAGE,
# 1000 unless the forge's administrator changed it), and at most this many entries in one folder of the shared
# repository (its top, or skills/ or mcps/) before the listing is given up as not a proposal.
TREE_PAGE = 1000
TREE_MAX = 20_000
# Entries of the folder of one proposal, read recursively: every file brings at most DEPTH_MAX - 1 folders.
FOLDER_ENTRIES_MAX = DEPTH_MAX * (FILES_MAX + 1)
_TREE_MODE = "040000"
_EXECUTABLE = "100755"
_FILE_MODES = ("100644", _EXECUTABLE)  # a plain or an executable file; a symlink is 120000, a submodule 160000
# The longest review (review.py: 600 characters and 8 points of 200) takes 4 bytes a character and a third more as base64.
REVIEW_MARK_MAX = 16_000
_REVIEW_MARK = re.compile(rf"<!-- commonbook-review:([A-Za-z0-9+/=]{{1,{REVIEW_MARK_MAX}}}):([0-9a-f]{{64}}) -->")
_SENDER_MARK = re.compile(r"<!-- commonbook-sender:([0-9a-f]{64}) -->")
OWN_PULLS_MAX = 200  # pull requests of each state that proposals_of() looks through
OWN_SECONDS = 30.0  # and how long all its calls to the forge may take together
WRITE_WAIT_SECONDS = 15.0  # how long an approval, withdrawal or restore waits for another one of this server
_WRITES = threading.Lock()
REASON_MAX = 300  # characters of the reason an administrator may give with a rejection
_REASON_MARK = re.compile(r"<!-- commonbook-reason:([A-Za-z0-9+/=]{1,1600}):([0-9a-f]{64}) -->")
MERGE_LOOKS = 5  # after a merge call without an answer: how often to look whether it went through
MERGE_LOOK_SECONDS = 2.0  # and how long to wait before each look
_SHA = re.compile(r"[0-9a-f]{40,64}")
VERDICTS = ("ok", "doubt", "reject")


def _forge(what: str, gone: str = "this proposal is no longer there"):  # type: ignore[no-untyped-def]
    """Decorator: forge and network errors of an admin action become ShareError with a neutral message; `gone` for a 404."""
    def wrap(fn):  # type: ignore[no-untyped-def]
        @functools.wraps(fn)  # the admin log names the action by its function name
        def inner(*args, **kwargs):  # type: ignore[no-untyped-def]
            try:
                return fn(*args, **kwargs)
            except ShareError:
                raise
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise ShareError(gone, 404) from None
                raise ShareError(f"the shared skills repository refused to {what} (HTTP {e.code})") from None
            except (OSError, ValueError, http.client.HTTPException):
                raise ShareError("the shared skills repository could not be reached; try again later", 503) from None
        return inner
    return wrap


@contextmanager
def _one_write() -> Iterator[None]:
    """One change of the default branch at a time: what an action checked is still so when it writes. It holds for this
    server only; somebody who pushes to the forge is noticed afterwards."""
    if not _WRITES.acquire(timeout=WRITE_WAIT_SECONDS):
        raise ShareError("another change to the shared skills is being made; refresh and try again in a moment", 409)
    try:
        yield
    finally:
        _WRITES.release()


def _head_sha(pull: dict) -> str:
    head = pull.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    return sha if isinstance(sha, str) and _SHA.fullmatch(sha) else ""


def _branch_of(pull: dict) -> re.Match[str] | None:
    """The branch name of a pull request, matched as (prefix, folder name), when it is one propose() makes."""
    head = pull.get("head")
    ref = head.get("ref") if isinstance(head, dict) else None
    if pull.get("state") == "closed" and isinstance(ref, str) and ref.startswith("refs/pull/"):
        ref = head.get("label")  # type: ignore[union-attr]  # the branch is removed: Gitea keeps its name here
    return _BRANCH.fullmatch(ref) if isinstance(ref, str) else None


def _is_update(pull: dict) -> bool:
    m = _branch_of(pull)
    return m is not None and m.group(1) in UPDATE_PREFIXES.values()


def _proposal(pull: dict, target: Target, default_branch: str, state: str = "open") -> tuple[str, str] | None:
    """(kind, folder name) when this pull request is an open proposal as propose() makes them, else None: open,
    from a share branch of the shared repository itself (not a fork: the page reads the file from this repository)
    into its default branch. With state "closed": the same for one that was approved or rejected."""
    head, base = pull.get("head"), pull.get("base")
    m = _branch_of(pull)
    if not m or not isinstance(head, dict) or pull.get("state") != state or not isinstance(base, dict) or (state == "open" and pull.get("merged") is True):
        return None
    repo = head.get("repo")
    full_name = repo.get("full_name") if isinstance(repo, dict) else None
    if not isinstance(full_name, str) or full_name.lower() != target.repo.lower() or base.get("ref") != default_branch:
        return None
    return _KIND_OF[m.group(1)], m.group(2)


Tree = dict[str, tuple[str, str, str]]  # path -> (mode, type, object id), as Gitea lists a git tree


def _tree(target: Target, sha: str, cache: dict, recursive: bool = False, most: int = TREE_MAX) -> Tree | None:
    """The entries of the git tree of commit or tree `sha` (GET /git/trees/{sha}), every page of them; recursive:
    every entry below it, folders included, by its path inside it. None when there are more than `most`. A tree
    of a given id never changes, so `cache` keeps the listings of one admin request, and under "sizes" the bytes of
    each file by its object id, as far as the forge says."""
    if (sha, recursive) in cache:
        return cache[(sha, recursive)]
    if not _SHA.fullmatch(sha):
        raise ValueError("not an object id")
    found: Tree = {}
    page = 1
    while True:
        query = {"page": page, "per_page": TREE_PAGE, **({"recursive": "true"} if recursive else {})}
        answer = _call(target, "GET", f"/git/trees/{sha}?{urllib.parse.urlencode(query)}")
        batch = answer.get("tree") or []  # Gitea answers null for a page past the end
        if not isinstance(batch, list):
            raise ValueError("unexpected answer")
        for entry in batch:
            values = [entry.get(k) if isinstance(entry, dict) else None for k in ("path", "mode", "type", "sha")]
            path, mode, kind, oid = values
            if not all(isinstance(v, str) for v in values) or not path or path in found or not _SHA.fullmatch(oid):
                raise ValueError("unexpected tree entry")
            found[path] = (mode, kind, oid)  # type: ignore[assignment]
            if kind == "blob" and isinstance(entry.get("size"), int):
                cache.setdefault("sizes", {})[oid] = entry["size"]
        if len(found) > most:
            cache[(sha, recursive)] = None
            return None
        if answer.get("truncated") is not True:
            break
        total = answer.get("total_count")
        if not batch or (isinstance(total, int) and len(found) >= total):
            # A last page that is still "truncated": the forge cut the listing short at its own limit.
            cache[(sha, recursive)] = None
            return None
        page += 1
    cache[(sha, recursive)] = found
    return found


def _changed(new: Tree, old: Tree) -> set[str]:
    return {path for path in new.keys() | old.keys() if new.get(path) != old.get(path)}


def _branch_tip(target: Target, branch: str) -> str:
    commit = _call(target, "GET", "/branches/" + urllib.parse.quote(branch, safe="/")).get("commit")
    sha = commit.get("id") if isinstance(commit, dict) else None
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise ValueError("no commit")
    return sha


def _folder_id(target: Target, sha: str, folder: str, name: str, cache: dict) -> str | None:
    """The tree id of `folder`/`name` at commit `sha`; None when it is not there or not a folder."""
    oid = sha
    for part in (folder, name):
        listing = _tree(target, oid, cache)
        entry = listing.get(part) if listing else None
        if entry is None or entry[:2] != (_TREE_MODE, "tree"):
            return None
        oid = entry[2]
    return oid


def _only_folder(target: Target, sha: str, base: str, folder: str, name: str, cache: dict) -> tuple[str, str | None] | None:
    """The tree ids of `folder`/`name` at commit `sha` and at commit `base` (None when it is new), when that folder
    is the one thing that differs between the two: the top of the repository differs only in `folder`, and `folder`
    only in the entry `name`, a folder. Trees are compared by object id, so an unchanged folder is never read. None
    otherwise."""
    top, old_top = _tree(target, sha, cache), _tree(target, base, cache)
    if top is None or old_top is None or _changed(top, old_top) != {folder}:
        return None
    mode, kind, oid = top[folder]
    old = old_top.get(folder)
    if (mode, kind) != (_TREE_MODE, "tree") or (old is not None and old[:2] != (_TREE_MODE, "tree")):
        return None
    inside, old_inside = _tree(target, oid, cache), (_tree(target, old[2], cache) if old else {})
    if inside is None or old_inside is None or _changed(inside, old_inside) != {name} or name not in inside:
        return None
    before = old_inside.get(name)
    if inside[name][:2] != (_TREE_MODE, "tree") or (before is not None and before[:2] != (_TREE_MODE, "tree")):
        return None
    return inside[name][2], before[2] if before else None


def _proposal_files(target: Target, pull: dict, kind: str, name: str, sha: str,
                    cache: dict | None = None) -> tuple[list[str], Update | None] | None:
    """The extra files that a proposal brings at its head commit `sha` (paths inside its folder, sorted) and, for a new
    version of a shared skill, what it does to the files of that skill; or None when that commit does not change files
    the way a proposal does. Approving merges the whole pull request, so what the
    commit brings must be new files in the proposal's own folder and nothing else, its SKILL.md (or MCP.md) among
    them, at most FILES_MAX more for a skill and only a server.json for an MCP server, plain or executable files only (no symlink,
    no submodule): anything else would be merged without the administrator having seen it. A new version may also change
    and remove files of the skill's folder, which must be there already; files it leaves alone are only named.

    Everything is read from the commit `sha` itself, the one approve() tells the forge to merge, never from the pull
    request's file list (the forge computes that one later, after a push). The commit must have one parent, the pull
    request's merge base (the commit propose() made its branch from, which is on the default branch), so the merge
    adds exactly the difference between the two; its trees are compared by object id."""
    cache = {} if cache is None else cache
    folder, file, _ = SHARED[kind]
    base = pull.get("merge_base")
    if not isinstance(base, str) or not _SHA.fullmatch(base) or not _SHA.fullmatch(sha):
        return None
    commit = _call(target, "GET", f"/git/commits/{sha}?stat=false&verification=false&files=false")
    parents = commit.get("parents")
    if not isinstance(parents, list) or len(parents) != 1 or not isinstance(parents[0], dict) \
            or parents[0].get("sha") != base:
        return None
    ids = _only_folder(target, sha, base, folder, name, cache)
    if ids is None or (ids[1] is not None) != _is_update(pull):
        return None
    listing = _tree(target, ids[0], cache, recursive=True, most=FOLDER_ENTRIES_MAX)
    before = _tree(target, ids[1], cache, recursive=True, most=FOLDER_ENTRIES_MAX) if ids[1] else {}
    if listing is None or before is None:
        return None
    before = {path: entry for path, entry in before.items() if entry[1] != "tree"}
    paths, folders = [], []
    same = []
    for path, entry in listing.items():
        mode, entry_kind, _ = entry
        if (mode, entry_kind) == (_TREE_MODE, "tree"):
            folders.append(path)  # a folder: it counts by the files in it, and must hold one
            continue
        if before.get(path) == entry:
            same.append(path)
            continue
        if entry_kind != "blob" or mode not in _FILE_MODES:
            return None
        if ids[1] and mode != (before[path][0] if path in before else _FILE_MODES[0]):
            return None  # a new version never changes whether a file can be run, and the page would not show it
        paths.append(path)
    if file not in paths + same or len(paths) > FILES_MAX + 1:
        return None
    if kind == "mcp" and set(paths) - {file, SERVER_JSON}:
        return None
    if any(not any(p.startswith(f + "/") for p in paths + same) for f in folders):
        return None  # an empty folder: its name would never pass the path rules, so nothing that was not shown merges
    extra = [p for p in paths if p != file]
    update = Update(sorted(p for p in paths if p not in before), sorted(p for p in paths if p in before),
                    sorted(before.keys() - listing.keys()), sorted(same)) if ids[1] else None
    try:
        return [p for p, _ in check_files("", dict.fromkeys(extra, ""), file)], update  # the path rules of a proposal
    except ShareError:
        return None


def _text_at(target: Target, path: str, ref: str | None) -> str | None:
    """The text of one file of the shared repository at `ref` (the default branch for None); None when it is not a
    plain file (a symlink or a submodule) or not UTF-8 text."""
    content = _entry_at(target, path, ref).get("content")
    try:
        return base64.b64decode(content).decode("utf-8") if isinstance(content, str) else None
    except ValueError:  # bad base64 or not UTF-8 (UnicodeDecodeError is a ValueError)
        return None


def _entry_at(target: Target, path: str, ref: str | None) -> dict:
    """What the forge says of a plain file ("content" in base64) or a symlink ("target") at `path`; empty for a
    folder, which it answers with a list, or a submodule."""
    query = "?" + urllib.parse.urlencode({"ref": ref}) if ref else ""
    answer = _call(target, "GET", f"/contents/{urllib.parse.quote(path)}{query}", kind=(dict, list))
    field = {"file": "content", "symlink": "target"}.get(answer.get("type")) if isinstance(answer, dict) else None
    return {field: answer.get(field)} if field else {}


def _proposal_texts(target: Target, pull: dict, kind: str, name: str, sha: str,
                    cache: dict | None = None) -> tuple[str, list[tuple[str, str]], Update | None] | None:
    """The SKILL.md (or MCP.md) and the extra files of a proposal at commit `sha`, exactly the files that commit
    adds or changes, and what a new version does to the skill's files; None when it is not shaped like a proposal or a
    text is not within the limits propose() holds. The SKILL.md is there also when a new version leaves it alone."""
    shaped = _proposal_files(target, pull, kind, name, sha, cache) if sha else None
    if shaped is None:
        return None
    extra, update = shaped
    folder, file, _ = SHARED[kind]
    main = _text_at(target, f"{folder}/{name}/{file}", sha)
    texts = {path: _text_at(target, f"{folder}/{name}/{path}", sha) for path in extra}
    if main is None or any(text is None for text in texts.values()):
        return None
    try:
        return main, check_files(main, texts, file), update  # type: ignore[arg-type]
    except ShareError:
        return None


def _update_shown(target: Target, kind: str, name: str, base: str, update: Update) -> dict:
    """What the admin page needs beside the new texts to show a new version as differences: per file what happens to
    it and its text at commit `base` (None when that is not text the page can show), and the files left alone."""
    folder, main, _ = SHARED[kind]

    def before(path: str) -> str | None:
        try:
            return _text_at(target, f"{folder}/{name}/{path}", base)
        except ValueError:  # an answer cut off at ANSWER_MAX: a file too big
            return None

    changes = [{"path": p, "change": "added", "old": None} for p in update.added]
    changes += [{"path": p, "change": "changed", "old": before(p)} for p in update.changed]
    changes += [{"path": p, "change": "removed", "old": before(p)} for p in update.removed]
    return {"changes": sorted(changes, key=lambda c: (c["path"] != main, c["path"])), "same": update.same}


def update_note(update: Update) -> str:
    """What a new version does to the files, as text for the AI reviewer. JSON, so an odd path stays one value."""
    return json.dumps({"changed": update.changed, "added": update.added, "removed": update.removed,
                       "unchanged": update.same})


def _default_branch(target: Target) -> str:
    base = _call(target, "GET", "").get("default_branch")
    if not isinstance(base, str) or not base:
        raise ValueError("no default branch")
    return base


def _review_key(target: Target) -> bytes:
    return hashlib.sha256(b"commonbook-review\0" + target.token.encode()).digest()


def _signed(target: Target, what: str, *parts: str) -> str:
    """A signature over `parts` that only this server can make (its key comes from the server's token), for one use."""
    key = hashlib.sha256(f"commonbook-{what}\0".encode() + target.token.encode()).digest()
    return hmac.new(key, "\0".join(parts).encode(), hashlib.sha256).hexdigest()


def _sender_mark(target: Target, branch: str, agent: str) -> str:
    """The mark of who proposed: a signature over the branch and the caller's name. It shows neither the name nor that
    two proposals have the same sender, and it is worth nothing in another pull request."""
    return f"\n<!-- commonbook-sender:{_signed(target, 'sender', branch, agent)} -->\n"


def _reason_mark(target: Target, branch: str, reason: str) -> str:
    packed = base64.b64encode(reason.encode()).decode()
    return f"\n<!-- commonbook-reason:{packed}:{_signed(target, 'reason', branch, packed)} -->\n"


def _branch_name(pull: dict) -> str:
    m = _branch_of(pull)
    return m.group(0) if m else ""


def _reason_of(target: Target, pull: dict) -> str:
    """The reason an administrator gave when they rejected this proposal in Commonbook; "" for none."""
    body = pull.get("body")
    m = _REASON_MARK.search(body) if isinstance(body, str) else None
    if not m or not hmac.compare_digest(_signed(target, "reason", _branch_name(pull), m.group(1)), m.group(2)):
        return ""
    try:
        return base64.b64decode(m.group(1), validate=True).decode()
    except ValueError:
        return ""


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


@_forge("list the proposals")
def proposals(target: Target) -> list[dict]:
    """The open proposals, oldest first: id, kind, name, the text as proposed (under "skill_md" for both kinds),
    its extra files as [{"path", "text"}] sorted by path, for a new version of a shared skill what changes ("update", see
    _update_shown; its "files" are then only the added and changed ones), when, the pattern findings on every file (they may have
    changed since they were sent), the facts a reviewer must not miss (_facts) and the AI review when one was attached. Every text is read at the head commit
    `sha`, the one approve() is bound to. A proposal whose text cannot be shown, for one because somebody changed it on
    the forge, holds its name too: it is listed with id, kind, name, sha, when, and "unreadable": True only, and reject()
    takes it."""
    base = _default_branch(target)
    found: list[dict] = []
    cache: dict = {}  # tree listings by object id: proposals made from the same commit share its trees
    for pull in _open_pulls(target):
        what = _proposal(pull, target, base) if isinstance(pull, dict) else None
        if what is None or not isinstance(pull.get("number"), int):
            continue
        kind, name = what
        sha, created = _head_sha(pull), pull.get("created_at")
        entry = {"id": pull["number"], "kind": kind, "name": name, "sha": sha,
                 "created": created if isinstance(created, str) else ""}
        try:
            shown = _proposal_shown(target, pull, kind, name, sha, cache)
        except (urllib.error.HTTPError, ValueError):
            shown = None  # the branch or a file is gone, or the forge describes it in a way a proposal is not
        except (OSError, http.client.HTTPException):
            raise  # the forge is away: that says nothing about this proposal
        except Exception as e:  # one proposal never hides the others
            log.warning("proposal %d cannot be shown: %s", pull["number"], type(e).__name__)
            shown = None
        found.append(entry | (shown or {"unreadable": True}))
    return found


def _proposal_shown(target: Target, pull: dict, kind: str, name: str, sha: str, cache: dict) -> dict | None:
    """What proposals() lists of one proposal beside its id, kind, name, sha and date; None when it cannot be shown."""
    texts = _proposal_texts(target, pull, kind, name, sha, cache)
    if texts is None:
        return None
    text, extra, changes = texts
    kept = _kept_server(target, kind, name, sha, changes)
    unusable = _unusable(text, kind, extra, kept)
    connection = _connection(dict(extra).get(SERVER_JSON, kept)) if kind == "mcp" else None
    return {"skill_md": text, "files": [{"path": path, "text": body} for path, body in extra],
            "update": _update_shown(target, kind, name, pull["merge_base"], changes) if changes else None,
            "checks": ([unusable] if unusable else []) + findings(text, extra, SHARED[kind][1]),
            "facts": _facts(target, kind, name, sha, extra, changes, connection or [], cache),
            "review": _review_of(target, pull.get("body"), sha),
            **({"connection": connection} if kind == "mcp" else {})}


# What counts as a script, by its path or its first line: better one too many than one that is not named. The endings are
# of languages whose source is run as it is; one that is compiled first (go, rs, java) is not here. The docs name them all.
SCRIPT_FOLDER = "scripts"
SCRIPT_ENDINGS = frozenset((
    "applescript", "awk", "bash", "bat", "cjs", "cmd", "command", "csh", "cts", "exs", "fish", "jl", "js", "jsx", "ksh", "lua",
    "mjs", "mk", "mts", "php", "pl", "ps1", "psm1", "py", "pyw", "r", "rb", "sh", "tcl", "tcsh", "ts", "tsx", "vbs", "zsh"))
SCRIPT_NAMES = ("gnumakefile", "makefile", "rakefile")  # in full: files with commands that a tool runs


def is_script(path: str, text: str) -> bool:
    """Whether a file of a proposal is called a script: it is in a folder "scripts", its name has an ending of
    SCRIPT_ENDINGS or is one of SCRIPT_NAMES, or its first line with text starts with #!. Dots and spaces at the end of
    a name do not count: Windows leaves them out. Commands inside a Markdown text are not seen."""
    *folders, name = (part.rstrip(". ") for part in path.lower().split("/"))
    return (SCRIPT_FOLDER in folders or name in SCRIPT_NAMES or ("." in name and name.rpartition(".")[2] in SCRIPT_ENDINGS)
            or text.removeprefix("\ufeff").lstrip().startswith("#!"))


AGENT_FOLDER = "agents"
# What an agent file can set that widens what the agent may do or runs commands, by the names Claude Code uses. Claude Code
# itself ignores these three in an agent that comes with a plugin, "for security reasons".
AGENT_POWERS = {"hooks": "hooks", "mcpservers": "MCP servers", "permissionmode": "a permission mode"}


def agents_in(extra: Iterable[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """The paths of the files that are agent definitions, and a line for each that says what it may do when that is more
    than a list of tools. A Markdown file is one when it starts with frontmatter and is in a folder "agents", or when its
    frontmatter has a name and a description, or cannot be read and seems to have one of them. A user can install it as an agent of their own; in the skill it does nothing."""
    paths: list[str] = []
    powers: list[str] = []
    for path, text in extra:
        *folders, name = path.lower().split("/")
        if not name.endswith(".md") or not text.removeprefix("\ufeff").startswith("---"):
            continue
        try:
            meta = read_frontmatter(text)[0]
        except FrontmatterError:  # Claude Code may read what the index does not, such as an alias
            meta = None
            listing = bool(_LISTING_KEY.search(text, 0, FRONTMATTER_CHARS))
        else:
            listing = bool(meta.get("name") and meta.get("description"))
        if AGENT_FOLDER not in folders and not listing:
            continue
        paths.append(path)
        if meta is None:
            says = ["settings that cannot be read"]
        else:
            keys = {str(key).lower() for key in meta}
            says = [label for key, label in AGENT_POWERS.items() if key in keys]
            tools = meta.get("tools")  # an empty list gives no tools, and Claude Code ignores "Tools"
            if "tools" not in meta:
                says.append("every tool (it has no tools list)")
            elif "*" in (tools if isinstance(tools, list) else [part.strip() for part in str(tools).split(",")]):
                says.append("every tool (tools: *)")
        if says:
            powers.append(f"Gives the agent {path} {', '.join(says)}")
    return paths, powers


def _facts(target: Target, kind: str, name: str, sha: str, extra: list[tuple[str, str]], changes: Update | None,
           connection: list[str], cache: dict) -> dict[str, list[str]]:
    """What a reviewer must not miss, without a judgement: the paths that are scripts (is_script), the paths marked as
    executable in git, the lines of `connection` that say where an MCP server connects to or which package it
    starts, and the agents with what they may do (agents_in). Of a new version only the files it adds or changes. The marks come from the tree listings that
    _proposal_files left in `cache`, so this asks the forge nothing more."""
    folder, main, _ = SHARED[kind]
    oid = _folder_id(target, sha, folder, name, cache)
    listing = (_tree(target, oid, cache, recursive=True, most=FOLDER_ENTRIES_MAX) if oid else None) or {}
    brought = [path for path, _ in extra] + ([main] if changes is None or main in changes.changed else [])
    agents, powers = agents_in(extra)
    return {"scripts": [path for path, text in extra if is_script(path, text)],
            "executable": sorted(path for path in brought if path in listing and listing[path][0] == _EXECUTABLE),
            "connects": [line for line in connection if line.startswith(("Connects to ", "Installs and runs the "))],
            "agents": agents, "powers": powers}


def _server_text(target: Target, name: str, sha: str) -> str:
    """The server.json of the MCP server `name` at commit `sha`; "", which breaks a rule, when it is not a text file or is
    too big to read."""
    try:
        return _text_at(target, f"{SHARED['mcp'][0]}/{name}/{SERVER_JSON}", sha) or ""
    except _AnswerTooLong:
        return ""


def _kept_server(target: Target, kind: str, name: str, sha: str, changes: Update | None) -> str | None:
    """The server.json that a new version of an MCP server leaves as it is, None when there is none. Approving shares it
    again, and it can break a rule: somebody pushed it, or the rules became stricter."""
    if kind != "mcp" or changes is None or SERVER_JSON not in changes.same:
        return None
    return _server_text(target, name, sha)


def _connection(text: str | None) -> list[str] | None:
    """What the server.json of a proposed MCP server says, in lines for a person; None when it has none, and no lines
    when it breaks a rule (the checks say which)."""
    if text is None:
        return None
    try:
        return server_json.summary(server_json_of(text))
    except ShareError:
        return []


def _unusable(text: str, kind: str, extra: Iterable[tuple[str, str]] = (), kept: str | None = None) -> str | None:
    """Why the index could not list this SKILL.md or MCP.md by its name and description (changed on the forge, or
    proposed before share_skill read it as the index does), or why the server.json beside an MCP.md breaks a rule, the
    one it brings or the one it leaves as it is (`kept`, _kept_server); None when all can be used."""
    problems = []
    try:
        frontmatter(text, SHARED[kind][1])
    except ShareError as e:
        problems.append(str(e))
    brought = dict(extra).get(SERVER_JSON) if kind == "mcp" else None
    server = kept if brought is None else brought
    if server is not None:
        try:
            server_json_of(server)
        except ShareError as e:
            problems.append(str(e) if brought is not None else
                            f"{e} (this new version does not change it; one that repairs or removes it can be approved)")
    return "; ".join(problems) or None


@_forge("list the handled proposals")
def handled(target: Target) -> list[dict]:
    """The proposals that were approved or rejected, newest first, at most PROPOSALS_MAX: id, kind, name, outcome
    ("approved" or "rejected"), whether it was a new version, when, the reason of a rejection when one was given, and the
    AI review when one was attached. Their texts are not read. Twice as many pull requests are looked through, since those
    of a withdrawal or restore are among them."""
    base = _default_branch(target)
    found: dict[int, dict] = {}
    for pull in _pulls(target, "closed", "recentupdate", 2 * PROPOSALS_MAX):
        what = _proposal(pull, target, base, "closed") if isinstance(pull, dict) else None
        if what is None or not isinstance(pull.get("number"), int):
            continue
        merged = pull.get("merged") is True
        at = (pull.get("merged_at") if merged else None) or pull.get("closed_at")
        found[pull["number"]] = {
            "id": pull["number"], "kind": what[0], "name": what[1], "outcome": "approved" if merged else "rejected",
            "update": _is_update(pull), "at": at if isinstance(at, str) else "",
            "reason": "" if merged else _reason_of(target, pull),
            "review": _review_of(target, pull.get("body"), _head_sha(pull))}
    return sorted(found.values(), key=lambda p: (p["at"], p["id"]), reverse=True)[:PROPOSALS_MAX]


@_forge("list your proposals")
def proposals_of(target: Target, agent: str) -> list[dict]:
    """The proposals that caller `agent` made, newest first, among the OWN_PULLS_MAX oldest open and the
    OWN_PULLS_MAX last changed closed pull requests: kind, name, whether it is a new version, state ("waiting",
    "approved" or "rejected"), since when, the link, the reason of a rejection when one was given, and for an approved
    one whether that skill or MCP server is shared now ("shared"). One without the caller's mark is not listed: it is
    somebody else's, or from before the marks, or made with an earlier COMMONBOOK_SHARE_TOKEN. It gives up after
    OWN_SECONDS."""
    target = _within(target, OWN_SECONDS)
    base = _default_branch(target)
    found: dict[int, dict] = {}
    tip = ""
    cache: dict = {}
    for state, sort in (("open", "oldest"), ("closed", "recentupdate")):
        for pull in _pulls(target, state, sort, OWN_PULLS_MAX):
            what = _proposal(pull, target, base, state) if isinstance(pull, dict) else None
            body = pull.get("body") if what is not None else None
            m = _SENDER_MARK.search(body) if isinstance(body, str) else None
            if what is None or not m or not isinstance(pull.get("number"), int) or not hmac.compare_digest(
                    _signed(target, "sender", _branch_name(pull), agent), m.group(1)):
                continue
            merged = pull.get("merged") is True
            since = pull.get("created_at") if state == "open" else (pull.get("merged_at") if merged else None) or pull.get("closed_at")
            if merged and not tip:
                tip = _branch_tip(target, base)
            # Read from the listings of the folders, which `cache` keeps: no call for each proposal.
            there = merged and _folder_id(target, tip, SHARED[what[0]][0], what[1], cache) is not None
            link = pull.get("html_url")
            found[pull["number"]] = {
                "kind": what[0], "name": what[1], "update": _is_update(pull),
                "state": "waiting" if state == "open" else "approved" if merged else "rejected",
                "since": since if isinstance(since, str) else "", "url": link if isinstance(link, str) else "",
                "reason": "" if merged else _reason_of(target, pull), "shared": there}
    return [found[number] for number in sorted(found, reverse=True)]


def _open_proposal(target: Target, number: int) -> tuple[str, str, dict]:
    """(kind, name, pull request) of one open proposal, readable or not; ShareError 404 for anything else."""
    pull = _call(target, "GET", f"/pulls/{number}")
    what = _proposal(pull, target, _default_branch(target))
    if what is None:
        raise ShareError("this proposal is no longer there", 404)
    return what[0], what[1], pull


@_forge("approve the proposal")
def approve(target: Target, number: int, sha: str) -> str:
    """Merge one open proposal and remove its branch. `sha` is the commit the administrator was shown: a proposal
    that changed since is refused, and the forge is told to merge that commit only. Every file the pull request
    changes must be a file of the proposal's folder (see _proposal_files), so what is merged is what the admin page
    showed. A new version is refused when the skill itself changed since it was proposed: the forge would mix the two
    into a text nobody read. So is one the index could not list by its name, or with a server.json that breaks a rule. Returns the folder name; ShareError with
    `made` when it was merged but the main file is not there, because somebody changed the forge at the same moment."""
    kind, name, pull = _open_proposal(target, number)
    current = _head_sha(pull)
    texts = _proposal_texts(target, pull, kind, name, current)
    if texts is None:
        raise ShareError("this proposal is no longer there", 404)
    if not sha or sha != current:
        raise ShareError("this proposal changed after you opened it; refresh and read it again", 409)
    unusable = _unusable(texts[0], kind, texts[1], _kept_server(target, kind, name, current, texts[2]))
    if unusable:
        raise ShareError(f"{unusable}. Reject this proposal and have it proposed again", 409)
    with _one_write():
        _merge(target, number, sha, kind, name, pull, dict(texts[1]).get(SERVER_JSON) if kind == "mcp" else None)
    return name


def _merge(target: Target, number: int, sha: str, kind: str, name: str, pull: dict, server: str | None) -> None:
    """The last checks of approve() and the merge; the caller holds _one_write. `server` is the server.json that the
    proposal brings, if any."""
    folder, file, _ = SHARED[kind]
    default = _default_branch(target)
    if _is_update(pull):
        cache: dict = {}
        now, then = (_folder_id(target, commit, SHARED[kind][0], name, cache)
                     for commit in (_branch_tip(target, default), pull["merge_base"]))
        if now is None:
            raise ShareError(f"the shared {LABELS[kind]} {name} was withdrawn after this new version was proposed; reject it, or "
                             "put back the version it was made from first", 409)
        if now != then:
            raise ShareError(f"the shared {LABELS[kind]} {name} changed after this new version was proposed; reject it and have "
                             "it proposed again", 409)
    elif _exists(target, f"{SHARED[kind][0]}/{name}", default):
        raise ShareError(f"{name} is already in the shared list; reject this proposal", 409)
    if server is not None:
        _check_server_name(target, _branch_tip(target, default), name, server)
    try:
        _call(target, "POST", f"/pulls/{number}/merge",
              {"do": "merge", "delete_branch_after_merge": True, "head_commit_id": sha})
    except urllib.error.HTTPError as e:
        if e.code in (405, 409):
            raise ShareError("this proposal cannot be approved as it is (it conflicts with the shared skills, or the "
                             "repository does not let Commonbook merge); if something else was approved just now, "
                             "try again in a moment", 409) from None
        if e.code < 500:
            raise
        if not _merged_after_all(target, number, sha):
            raise ShareError(f"the shared skills repository refused to approve the proposal (HTTP {e.code})", 502, name,
                             unsure=True) from None
    except (OSError, ValueError, http.client.HTTPException):  # no answer in time, or half of one
        if not _merged_after_all(target, number, sha):
            raise ShareError("the storage repository did not say in time whether it approved this proposal; refresh in "
                             "a moment to see, and try again if it is still here", 503, name, unsure=True) from None
    try:
        whole = _exists(target, f"{folder}/{name}/{file}", default)
    except (OSError, ValueError, http.client.HTTPException) as e:
        log.warning("approved %s, but could not look at it afterwards (%s)", name, type(e).__name__)
        return
    if not whole:
        raise ShareError(f"{name} was approved, but it has no {file} now: somebody changed it in the storage repository "
                         "at the same moment. Refresh, then withdraw it or put back an earlier version", 409, name)


def _merged_after_all(target: Target, number: int, sha: str) -> bool:
    """Whether the forge merged commit `sha` of this pull request, although its answer to the merge call was lost: a
    slow forge finishes after the call timed out. A deadline of `target` ends the looks."""
    for _ in range(MERGE_LOOKS):
        time.sleep(MERGE_LOOK_SECONDS)
        if target.until is not None and time.monotonic() > target.until:
            break
        try:
            pull = _call(target, "GET", f"/pulls/{number}")
        except (OSError, ValueError, http.client.HTTPException):
            continue
        if pull.get("merged") is True:
            return _head_sha(pull) == sha
    return False


def check_reason(reason: object) -> str:
    """The reason of a rejection as it is kept: one line, or ShareError 400. It goes to the proposer's agent and stays
    in the storage repository, so it is checked like a proposal."""
    if not isinstance(reason, str):
        raise ShareError("the reason must be text", 400)
    reason = " ".join(reason.split())
    if len(reason) > REASON_MAX:
        raise ShareError(f"the reason is longer than {REASON_MAX} characters", 400)
    try:
        check_text("the reason", reason)
    except ShareError as e:
        raise ShareError(str(e), 400) from None
    kind = _finding(reason)
    if kind:
        raise ShareError(f"the reason holds a private detail ({kind}); leave it out", 400)
    return reason


@_forge("reject the proposal")
def reject(target: Target, number: int, reason: str = "") -> str:
    """Close one open proposal and remove its branch, also when its text cannot be shown. A `reason` is kept with it, for
    the page and for the one who proposed it. Returns the skill's folder name."""
    _, name, pull = _open_proposal(target, number)
    body = pull.get("body") if isinstance(pull.get("body"), str) else ""
    said = _REASON_MARK.sub("", body)  # of an earlier try that kept the reason but did not close it: the last one wins
    if reason:
        said += _reason_mark(target, _branch_name(pull), reason)
    _call(target, "PATCH", f"/pulls/{number}", {"state": "closed", **({"body": said} if said != body else {})})
    _delete_branch(target, pull["head"]["ref"])
    return name


def _shown_proposal(target: Target, number: int, sha: str) -> tuple[str, str, dict, str]:
    """(kind, name, pull request, default branch) of one open proposal that is still at commit `sha`, the one the
    administrator was shown."""
    pull = _call(target, "GET", f"/pulls/{number}")
    default = _default_branch(target)
    what = _proposal(pull, target, default)
    current = _head_sha(pull)
    if what is None or not current:
        raise ShareError("this proposal is no longer there", 404)
    if sha != current:
        raise ShareError("this proposal changed after you opened it; refresh and read it again", 409)
    return *what, pull, default


@_forge("read the proposal")
def proposal_texts(target: Target, number: int, sha: str) -> tuple[str, str, str, list[tuple[str, str]], Update | None]:
    """(kind, folder name, SKILL.md or MCP.md text, extra files, what a new version does to the files) of one open proposal at commit `sha`, the one the
    administrator was shown, read with the same checks as approve()."""
    kind, name, pull, _ = _shown_proposal(target, number, sha)
    texts = _proposal_texts(target, pull, kind, name, sha)
    if texts is None:
        raise ShareError("this proposal is no longer there", 404)
    return kind, name, *texts


@dataclass(frozen=True)
class Unindexed:
    """What the indexer needs of an open proposal to say how it would record it (Previews in mcp/server.py)."""
    repo: Repo
    kind: str
    path: str  # its folder in the shared repository
    update: bool  # a new version of a shared skill or MCP server
    files: dict[str, bytes]  # path in the repository -> content: the SKILL.md or MCP.md, and CODEOWNERS
    problem: str | None  # why approve() refuses it: the index cannot read its name, or its server.json breaks a rule


@_forge("read the proposal")
def unindexed(target: Target, number: int, sha: str, deadline: Deadline) -> Unindexed:
    """One open proposal at commit `sha`, for the indexer. The other files of a skill are not read: the indexer makes
    no entries from the files of a skill folder, and check_path refuses the names it would. The server.json of an MCP
    server is read only for `problem`. CODEOWNERS comes from the
    default branch, where the indexer reads it after the merge. `deadline` is checked between the calls."""
    kind, name, pull, default = _shown_proposal(target, number, sha)
    deadline.check()
    folder, file, _ = SHARED[kind]
    path = f"{folder}/{name}"
    text = _text_at(target, f"{path}/{file}", sha)
    if text is None:
        raise ShareError("this proposal is no longer there", 404)
    server = None
    if kind == "mcp":
        deadline.check()
        try:
            server = _server_text(target, name, sha)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
    files = {f"{path}/{file}": text.encode()}
    for place in GITEA_LOCATIONS:  # the first one that the indexer can read counts (codeowners.load)
        deadline.check()
        try:
            entry = _entry_at(target, place, default)
        except _AnswerTooLong:  # more than the indexer reads
            continue
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            continue
        content, link = entry.get("content"), entry.get("target")
        raw = base64.b64decode(content) if isinstance(content, str) else None
        if isinstance(link, str) and read_as_gitea(place, "gitea"):
            raw = link.encode()  # as the checkout holds a symlink
        if raw is not None and len(raw) <= MAX_BYTES:
            files[place] = raw
            break
    full_name = pull["head"]["repo"]["full_name"]  # as the forge writes it, which is what the index holds
    repo = Repo("gitea", full_name, "", default, f"{target.base_url}/{full_name}")
    return Unindexed(repo, kind, path, _is_update(pull), files,
                     _unusable(text, kind, [(SERVER_JSON, server)] if server is not None else []))


@_forge("store the review")
def attach_review(target: Target, number: int, review: dict, sha: str) -> None:
    """Keep the AI review with the proposal (in the text of the pull request), for the admin page. It is signed
    and names the commit it judged, so nobody else can put a review there and it does not outlive a change."""
    packed = base64.b64encode(json.dumps({"sha": sha, "review": review}, ensure_ascii=False).encode()).decode()
    if len(packed) > REVIEW_MARK_MAX:
        raise ValueError("review too long")
    signed = hmac.new(_review_key(target), packed.encode(), hashlib.sha256).hexdigest()
    body = _call(target, "GET", f"/pulls/{number}").get("body")
    kept = "".join(f"\n{m.group(0)}\n" for mark in (_SENDER_MARK, _REASON_MARK)
                   if isinstance(body, str) and (m := mark.search(body)))  # the review replaces only an earlier review
    _call(target, "PATCH", f"/pulls/{number}",
          {"body": f"{BODY}{kept}\n<!-- commonbook-review:{packed}:{signed} -->\n"})


def _main_text(target: Target, kind: str, name: str) -> str:
    """The SKILL.md or MCP.md of an approved entry, on the default branch."""
    folder, file, _ = SHARED[kind]
    text = _text_at(target, f"{folder}/{name}/{file}", None)
    if text is None:
        raise ValueError("not a text file")
    return text[:SKILL_MD_MAX]


def _not_shared(kind: str, name: str) -> ShareError:
    return ShareError(f"no shared {LABELS[kind]} named {name}", 404)


@_forge("read it")
def shared(target: Target, kind: str, name: str) -> str:
    """The SKILL.md of an approved shared skill, or the MCP.md of an approved shared MCP server (on the default
    branch)."""
    try:
        return _main_text(target, kind, slug(name))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise _not_shared(kind, slug(name)) from None
        raise


@_forge("read it")
def shared_mcp(target: Target, name: str) -> tuple[str, str | None, str]:
    """The MCP.md and the server.json of an approved shared MCP server (None when it has none, "" when it breaks a rule),
    and its version: the id of its folder's git tree, which a proposal for a new version must name. All are of one
    commit. The version is empty when the MCP.md may be cut short: nobody can make a new version from that."""
    folder, file, _ = SHARED["mcp"]
    name = slug(name)
    _, tip = _tip(target)
    cache: dict = {}
    version = _folder_id(target, tip, folder, name, cache) if tip else None
    entries = (_tree(target, version, cache) or {}) if version else {}
    if version is None or file not in entries:
        raise _not_shared("mcp", name)
    main = _text_at(target, f"{folder}/{name}/{file}", tip)
    if main is None:
        raise ValueError("not a text file")
    server = None
    if SERVER_JSON in entries:
        server = _text_at(target, f"{folder}/{name}/{SERVER_JSON}", tip) or ""
        try:
            server_json_of(server)
        except ShareError as e:
            log.warning("the shared MCP server %s: %s", name, e)
            server = ""
    return main[:SKILL_MD_MAX], server, version if len(main) < SKILL_MD_MAX else ""


def _too_big(size: object) -> bool:
    """Whether a file of `size` bytes (the size of a folder listing's entry, when there is one) is surely over
    FILE_MAX characters: one character is at most 4 bytes of UTF-8."""
    return isinstance(size, int) and not isinstance(size, bool) and size > FILE_MAX * 4


def _folder_files(target: Target, folder: str) -> tuple[list[str], int]:
    """The paths of the plain files below `folder` on the default branch (relative to it, sorted), at most
    FILES_MAX + 1 of them and DEPTH_MAX deep, and how many entries were left out without a path: a file past
    FILES_MAX + 1, a file over FILE_MAX by its listed size (never fetched), a symlink or submodule (not text files), a
    folder at DEPTH_MAX parts (every file in it would be too deep) and a folder past the listing limit. A folder that
    is not looked into counts once, whatever it holds."""
    paths: list[str] = []
    more = 0
    todo, listed = [""], 0
    while todo and listed <= FILES_MAX:  # many empty subfolders still cost a bounded number of calls
        here = todo.pop()
        listed += 1
        entries = _call(target, "GET", f"/contents/{urllib.parse.quote(f'{folder}/{here}'.rstrip('/'))}", kind=list)
        for entry in entries:
            path = entry.get("path") if isinstance(entry, dict) else None
            if not isinstance(path, str) or not path.startswith(f"{folder}/"):
                continue
            relative = path[len(folder) + 1:]
            kind = entry.get("type")  # type: ignore[union-attr]
            if kind == "dir" and relative.count("/") < DEPTH_MAX - 1:
                todo.append(relative)
            elif kind == "file" and _too_big(entry.get("size")):  # type: ignore[union-attr]
                more += 1  # never fetched: its answer could be over ANSWER_MAX
            elif kind == "file" and len(paths) < FILES_MAX + 1:
                paths.append(relative)
            else:
                more += 1  # a folder too deep, a symlink, a submodule, or a file past the count
    return sorted(paths), more + len(todo)


def _servable(paths: list[str], main: str) -> tuple[list[str], int]:
    """The paths a proposal could have had (check_path, no two that differ only in case, none both a file and a
    folder), so an agent that writes the files never writes outside the skill folder, a hidden file or a second
    index entry; and how many were left out. On a clash the first in sorted order stays."""
    kept: list[str] = []
    files: set[str] = set()
    folders: set[str] = set()
    for path in sorted(paths):
        try:
            segments = [s.lower() for s in check_path(path, main)]
        except ShareError:
            continue
        mine = {"/".join(segments[:i]) for i in range(1, len(segments))}
        lower = "/".join(segments)
        if lower in files or lower in folders or mine & files:
            continue
        kept.append(path)
        files.add(lower)
        folders |= mine
    return kept, len(paths) - len(kept)


@_forge("read it")
def shared_skill_files(target: Target, name: str) -> tuple[str, list[tuple[str, str]], int, str]:
    """shared_files of a skill, and its version: the id of its folder's git tree, which a proposal for a new version
    must name. It is read before the files, so a change in between makes the version old, never the texts. Empty when
    the texts are not what is there (a SKILL.md cut short, or an answer of the forge that could not be read): nobody
    can make a new version from those."""
    folder = SHARED["skill"][0]
    version = _folder_id(target, _branch_tip(target, _default_branch(target)), folder, slug(name), {}) or ""
    main, extra, more, whole = _read_shared(target, "skill", name)
    return main, extra, more, version if whole else ""


@_forge("read it")
def shared_files(target: Target, kind: str, name: str) -> tuple[str, list[tuple[str, str]], int]:
    """An approved shared skill (or MCP server) with its extra files: the SKILL.md (or MCP.md), the other text files
    of its folder as (path, text) sorted by path, and how many files or folders were left out. All texts together
    stay within TOTAL_MAX characters and at most FILES_MAX extra files, each at most FILE_MAX. Left out and counted:
    what _folder_files leaves out (symlinks, submodules, files over FILE_MAX by their listed size, folders too deep or
    past the listing limit), a file at a path a proposal could not have (_servable), one over FILE_MAX or the rest of
    the total, one whose answer is cut off at ANSWER_MAX or is not the JSON asked for, and one that is not UTF-8 text
    or holds a character check_text refuses."""
    return _read_shared(target, kind, name)[:3]


def _read_shared(target: Target, kind: str, name: str) -> tuple[str, list[tuple[str, str]], int, bool]:
    """What shared_files returns, and whether every text could be read as it is."""
    folder, file, _ = SHARED[kind]
    name = slug(name)
    whole = True
    try:
        main = _main_text(target, kind, name)
        whole = len(main) < SKILL_MD_MAX  # at the limit it may be cut short
        found, more = _folder_files(target, f"{folder}/{name}")
        paths, dropped = _servable([p for p in found if p != file], file)
        more += dropped
        extra: list[tuple[str, str]] = []
        budget = TOTAL_MAX - len(main)
        for path in paths:
            try:
                text = _text_at(target, f"{folder}/{name}/{path}", None)
            except ValueError:  # an answer cut off at ANSWER_MAX (a file too big, unlisted size) or not the JSON asked
                log.warning("get_skill left out %r: the forge's answer was cut off or not JSON (a file over %d bytes, "
                            "or an odd answer)", f"{folder}/{name}/{path}", ANSWER_MAX)
                text, whole = None, False
            try:
                check_text(path, text or "")
            except ShareError:
                text = None
            if text is None or len(text) > FILE_MAX or len(text) > budget or len(extra) >= FILES_MAX:
                more += 1
                continue
            extra.append((path, text))
            budget -= len(text)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise _not_shared(kind, name) from None
        raise
    return main, extra, more, whole


# ---------- which files a shared skill has, for a client that compares its own copy ----------
LOOK_SECONDS = 4.0  # SharedDigests.of stops reading files after this, and waits this long for another caller
LOOK_WORKERS = 8  # files read at the same time to learn whether get_skill gives them
NOT_WHOLE = "it has too many or too large files for get_skill to give it whole"
NOT_NOW = "the shared skills could not be read in time; the next scan tries again"


def shared_path(target: Target, row: Mapping[str, object]) -> str:
    """The path of an indexed item in the shared repository; "" for one of another repository."""
    return str(row.get("path") or "") if str(row.get("repo") or "").lower() == target.key else ""


def shared_folder(target: Target, row: Mapping[str, object]) -> str:
    """The folder name of an indexed skill in the shared repository, when get_skill gives that skill by its indexed
    name; "" for any other."""
    folder, _, name = shared_path(target, row).partition("/")
    if folder != SHARED["skill"][0]:
        return ""
    try:
        return name if slug(str(row.get("name") or "")) == name else ""
    except ShareError:
        return ""


class SharedDigests:
    """Per shared skill the git object id of every file get_skill gives, so a client can compare its own copy without
    sending anything of it. The ids come from the forge's listing of skills/, not from the files.

    Every call asks the forge for the tip of the default branch (two small requests), so an approved change shows at
    once; the listing is read again only when the tip moved. A listing does not say whether a file is text that
    get_skill gives, so each extra file is read once per content, and what was learned is kept by object id while the
    file is there. One caller at a time talks to the forge."""

    def __init__(self, target: Target):
        self._target = target
        self._lock = threading.Lock()
        self._commit = self._tree_id = ""
        self._skills: dict[str, Tree] | None = {}  # folder name -> its listing; None: too many entries to list
        self._sizes: dict[str, int] = {}  # object id -> bytes
        self._lengths: dict[str, int | None] = {}  # object id -> characters; None: get_skill leaves the file out

    def of(self, names: Iterable[str]) -> dict[str, dict[str, str] | str]:
        """Folder name -> {path: object id}, or the reason (NOT_WHOLE, NOT_NOW) when there is nothing to compare with.
        A name that is not in the shared repository (any more) is left out."""
        names = list(names)
        until = time.monotonic() + LOOK_SECONDS
        if not self._lock.acquire(timeout=LOOK_SECONDS):
            return dict.fromkeys(names, NOT_NOW)
        try:
            self._refresh()
            if self._skills is None:
                return dict.fromkeys(names, NOT_WHOLE)
            chosen = {name: self._candidates(self._skills[name]) for name in names
                      if SHARED["skill"][1] in self._skills.get(name, {})}
            self._read({oid: f"{SHARED['skill'][0]}/{name}/{path}" for name, files in chosen.items()
                        for path, oid in (files or {}).items() if self._unknown(path, oid)}, until)
            return {name: self._given(files) for name, files in chosen.items()}
        except (OSError, ValueError, http.client.HTTPException) as e:  # urllib's HTTPError is an OSError
            log.warning("could not list the files of the shared skills: %s", type(e).__name__)
            return dict.fromkeys(names, NOT_NOW)
        finally:
            self._lock.release()

    def _refresh(self) -> None:
        commit = _branch_tip(self._target, _default_branch(self._target))
        if commit == self._commit:
            return
        cache: dict = {}
        entry = (_tree(self._target, commit, cache) or {}).get(SHARED["skill"][0])
        tree_id = entry[2] if entry is not None and entry[:2] == (_TREE_MODE, "tree") else ""
        if tree_id != self._tree_id:
            listing = _tree(self._target, tree_id, cache, recursive=True) if tree_id else {}
            skills: dict[str, Tree] = {}
            for path, found in (listing or {}).items():
                name, _, inside = path.partition("/")
                if inside:
                    skills.setdefault(name, {})[inside] = found
            self._skills = None if listing is None else skills
            self._sizes = cache.get("sizes", {})
            there = {found[2] for found in (listing or {}).values()}
            # list: a read that outlived its request (see _read) may still add to it.
            self._lengths = {oid: length for oid, length in list(self._lengths.items()) if oid in there}
        self._commit, self._tree_id = commit, tree_id

    def _candidates(self, listing: Tree) -> dict[str, str] | None:
        """The files get_skill would read, by path; None when it would stop before the end (see _folder_files)."""
        main = SHARED["skill"][1]
        folders = [p for p, entry in listing.items() if entry[1] == "tree" and p.count("/") < DEPTH_MAX - 1]
        files = {p: oid for p, (mode, _, oid) in listing.items()
                 if mode in _FILE_MODES and p.count("/") < DEPTH_MAX and not _too_big(self._sizes.get(oid))}
        if main not in files or len(files) > FILES_MAX + 1 or len(folders) > FILES_MAX:  # the skill's own folder is one
            return None
        return {p: files[p] for p in [main, *_servable([p for p in files if p != main], main)[0]]}

    def _unknown(self, path: str, oid: str) -> bool:
        """Whether a file must be read first. A SKILL.md is always given, so only one that may be cut short is."""
        if path == SHARED["skill"][1] and self._sizes.get(oid, SKILL_MD_MAX) < SKILL_MD_MAX:
            return False
        return oid not in self._lengths

    def _read(self, wanted: dict[str, str], until: float) -> None:
        """Learn the length of the files in `wanted` (object id -> path in the repository) until the time is up. What
        is not read by then, or cannot be read now, stays unknown."""
        commit, lengths = self._commit, self._lengths

        def read(oid: str, path: str) -> None:
            text: str | None
            try:
                text = _text_at(self._target, path, commit)
                check_text(path, text or "")
            except (_AnswerTooLong, ShareError):
                text = None
            lengths[oid] = len(text) if text is not None and len(text) <= FILE_MAX else None

        if not wanted:
            return
        pool = ThreadPoolExecutor(LOOK_WORKERS, thread_name_prefix="commonbook-shared")
        try:
            wait([pool.submit(read, *item) for item in wanted.items()], timeout=max(0.0, until - time.monotonic()))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _given(self, files: dict[str, str] | None) -> dict[str, str] | str:
        """The files get_skill gives, out of _candidates; or why there is nothing to compare with."""
        if files is None:
            return NOT_WHOLE
        if any(self._unknown(path, oid) for path, oid in files.items()):
            return NOT_NOW
        main = SHARED["skill"][1]
        length = self._lengths.get(files[main], self._sizes.get(files[main]))
        extra = {path: oid for path, oid in files.items() if path != main and self._lengths[oid] is not None}
        if length is None or length >= SKILL_MD_MAX or length + sum(self._lengths[o] or 0 for o in extra.values()) > TOTAL_MAX:
            return NOT_WHOLE
        return {main: files[main], **extra}


def shared_skill(target: Target, name: str) -> str:
    return shared(target, "skill", name)


# ---------- after the approval: withdraw a skill or MCP server, or put back an earlier version (the admin page) ----------
# Both go the way of a proposal, with the same rights on the forge: one commit on a new branch (POST /contents), a pull
# request, and its merge, all in one action (_change). History is never rewritten, so what was withdrawn or replaced can
# be put back. The commit holds operations on files inside one folder, skills/<name> or mcps/<name>, and each names the
# object it replaces: the forge refuses the commit when a file changed in the meantime. A change of the folder between
# our last check and the merge can be combined with it by git; that is reported, not refused (_merge_change).
#
# The branch starts with CHANGE_PREFIX, which no proposal has (_BRANCH), so such a pull request is never listed, approved
# or rejected as one, also when a crash leaves it open. propose() chooses its own branch names, so a sender cannot make
# one of these.
#
# The merge style is "merge", as for approve(): the commit itself, with its title, becomes part of the default branch,
# beside a merge commit that repeats it and that `git log -- path` therefore leaves out. shelf() reads those titles.
#
# `version` is the id of the folder's git tree, as in get_skill. The admin page sends the one it showed, and an action on
# another one is refused. An earlier version is named by its commit, which must be one of the commits of the default
# branch that changed the folder: a rejected proposal is none.
#
# What is put back passes the checks of a new proposal (check_files, frontmatter, findings). A file that is not text,
# such as an image, cannot be checked that way: it comes back byte for byte, up to BLOB_MAX, and the page says so.
#
# A folder that holds another SKILL.md or MCP.md deeper inside is several entries of the index under one name. The page
# would name one of them, so such a folder is not listed, withdrawn or replaced here.
CHANGE_PREFIX = "commonbook"
# One of these holds the turn to write (_one_write) for at most CHANGE_SECONDS + CHANGE_END_SECONDS, or CHANGE_SECONDS +
# CLEAN_UP_SECONDS when it does not come to a merge call. Each is a deadline for all calls together.
CHANGE_SECONDS = 45.0  # everything before the merge call
CHANGE_END_SECONDS = 60.0  # the merge call and everything after it
CLEAN_UP_SECONDS = 15.0  # the last part of that: closing what was not merged, and the look at the result
MERGEABLE_LOOK_SECONDS = 0.5  # Gitea merges a new pull request only after it checked it for conflicts: how often to look
CHANGE_BODY = ("An administrator withdrew this or put back an earlier version on Commonbook's admin page. Commonbook merges "
               "this pull request itself, at once. If it is still open, that did not finish: close it.\n")
GONE = "this is no longer in the shared skills repository"
CHANGED = "it changed after you opened it; refresh and look again"
OTHERS = "its folder holds other skills or MCP servers too; change it in the storage repository"
VERSIONS_MAX = 20  # earlier versions listed: the newest different ones among the last commits (one page of the forge)
WITHDRAWN_PAGES = 10  # pages of commits (50 each) looked through for what was withdrawn
WITHDRAW_ENTRIES_MAX = 1000  # files and folders of one withdrawal
BLOB_MAX = 5 * 1024 * 1024  # bytes of one file that is put back; Gitea gives at most 10 MiB
WRITE_MAX = 10 * 1024 * 1024  # bytes of all files of a version that is put back
PLAN_SECONDS = 60.0  # how long reading a version may take in total
_BLOB_ANSWER_MAX = BLOB_MAX // 3 * 4 + 64 * 1024  # as base64 in JSON
_WITHDRAWN = re.compile(r"Withdraw (?:skill|MCP server): (\S+)")
_LFS = b"version https://git-lfs.github.com/spec/"


def _place(kind: str, name: str) -> tuple[str, str]:
    """(folder of this kind, its main file); refused for a name that is not one plain folder name."""
    if kind not in SHARED or not _SEGMENT.fullmatch(name):
        raise ShareError(GONE, 404)
    return SHARED[kind][0], SHARED[kind][1]


def _tip(target: Target) -> tuple[str, str]:
    """The default branch and its last commit; "" for a repository without a commit."""
    base = _default_branch(target)
    try:
        return base, _branch_tip(target, base)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return base, ""
        raise


def certain_tip(target: Target) -> str:
    """The last commit of the default branch; "" only when the forge itself says that the repository is empty (Gitea's
    `empty`). A branch that is not found in any other repository is a failure, not a list without entries."""
    repo = _call(target, "GET", "")
    base = repo.get("default_branch")
    if not isinstance(base, str) or not base:
        raise ValueError("no default branch")
    try:
        return _branch_tip(target, base)
    except urllib.error.HTTPError as e:
        if e.code == 404 and repo.get("empty") is True:
            return ""
        raise


def _commits(target: Target, path: str, tip: str, page: int = 1) -> list[dict]:
    """The commits up to `tip` that changed `path`, newest first, one page (50 in Gitea, whatever limit is asked):
    {"commit", "at", "title"}. git leaves out a merge that only repeats one of its sides."""
    query = urllib.parse.urlencode({"sha": tip, "path": path, "page": page, "stat": "false", "verification": "false",
                                    "files": "false"})
    try:
        answer = _call(target, "GET", f"/commits?{query}", kind=list)
    except urllib.error.HTTPError as e:
        if e.code == 404:  # nothing ever changed this path
            return []
        raise
    found = []
    for entry in answer:
        sha, inner = (entry.get("sha"), entry.get("commit")) if isinstance(entry, dict) else (None, None)
        if not isinstance(sha, str) or not _SHA.fullmatch(sha) or not isinstance(inner, dict):
            raise ValueError("unexpected commit")
        at, message = entry.get("created"), inner.get("message")
        found.append({"commit": sha, "at": at if isinstance(at, str) else "",
                      "title": message.strip().split("\n")[0][:200] if isinstance(message, str) else ""})
    return found


def history(target: Target, tip: str, page: int) -> dict[str, tuple[str, list[str]]]:
    """One page of the commits up to `tip`: id -> (when it was committed, its parents). Empty past the end."""
    query = urllib.parse.urlencode({"sha": tip, "page": page, "limit": 50, "stat": "false", "verification": "false",
                                    "files": "false"})
    found = {}
    for entry in _call(target, "GET", f"/commits?{query}", kind=list):
        sha, at, parents = (entry.get(k) for k in ("sha", "created", "parents")) if isinstance(entry, dict) else (None,) * 3
        ids = [p.get("sha") if isinstance(p, dict) else None for p in parents] if isinstance(parents, list) else [None]
        if not isinstance(sha, str) or not isinstance(at, str) or not all(isinstance(i, str) for i in ids):
            raise ValueError("unexpected commit")
        found[sha] = (at, ids)
    return found


def _files_in(target: Target, tree: str | None, cache: dict, most: int = FOLDER_ENTRIES_MAX) -> Tree:
    """The files of the folder with this tree id, by path; none for None."""
    listing = _tree(target, tree, cache, recursive=True, most=most) if tree else {}
    if listing is None:
        raise ShareError("its folder has more files than Commonbook can handle here", 409)
    return {path: entry for path, entry in listing.items() if entry[1] != "tree"}


def _holds_others(paths: Iterable[str], main: str) -> bool:
    """Whether one of these paths in a folder is the main file of another skill or MCP server."""
    return any(path != main and path.rpartition("/")[2].lower() in ("skill.md", "mcp.md") for path in paths)


@_forge("list the shared skills", GONE)
def shelf(target: Target) -> dict:
    """What is shared now, by name: {"kind", "name", "version"}, and what was withdrawn in Commonbook and is not
    shared now, newest first: {"kind", "name", "at"}. A folder that holds others (_holds_others) is in neither."""
    now: list[dict] = []
    withdrawn: list[dict] = []
    _, tip = _tip(target)
    cache: dict = {}
    top = _tree(target, tip, cache) if tip else {}
    for kind, (folder, file, _) in SHARED.items():
        entry = (top or {}).get(folder)
        inside = _tree(target, entry[2], cache, recursive=True) if entry and entry[1] == "tree" else {}
        if top is None or inside is None:
            raise ShareError("the shared skills repository has too many entries to list", 409)
        names = {name: found[2] for name, found in inside.items() if found[1] == "tree" and _SEGMENT.fullmatch(name)}
        paths: dict[str, list[str]] = {}
        for path in inside:
            name, _, below = path.partition("/")
            paths.setdefault(name, []).append(below)
        now += [{"kind": kind, "name": name, "version": oid} for name, oid in sorted(names.items())
                if not _holds_others(paths[name], file)]
        for page in range(1, WITHDRAWN_PAGES + 1) if tip else ():
            commits = _commits(target, folder, tip, page)
            for commit in commits:
                m = _WITHDRAWN.fullmatch(commit["title"])
                if m and m.group(1) not in names and _SEGMENT.fullmatch(m.group(1)):
                    names[m.group(1)] = ""  # the newest withdrawal is the one that counts
                    withdrawn.append({"kind": kind, "name": m.group(1), "at": commit["at"]})
            if not commits:
                break
    return {"shared": now, "withdrawn": sorted(withdrawn, key=lambda w: w["at"], reverse=True)}


@_forge("list the versions", GONE)
def versions(target: Target, kind: str, name: str) -> dict:
    """{"current": its version now, "" when it is withdrawn; "versions": the earlier ones that differ from it and from
    each other, newest first, at most VERSIONS_MAX: {"commit", "at", "title"}}."""
    folder, _ = _place(kind, name)
    _, tip = _tip(target)
    cache: dict = {}
    current = _folder_id(target, tip, folder, name, cache) if tip else None
    seen, found = {current, None}, []
    for commit in _commits(target, f"{folder}/{name}", tip) if tip else ():
        tree = _folder_id(target, commit["commit"], folder, name, cache)
        if tree in seen:
            continue
        seen.add(tree)
        found.append(commit)
        if len(found) >= VERSIONS_MAX:
            break
    if current is None and not found:
        raise ShareError(GONE, 404)
    return {"current": current or "", "versions": found}


@dataclass
class _Plan:
    """Putting back an earlier version: the files now and then, by path, and why it is refused ("" when it is not)."""
    base: str
    current: str
    before: Tree
    after: Tree
    raw: dict[str, bytes | None] = field(default_factory=dict)  # object id -> bytes; None: too big to read
    problem: str = ""

    def differing(self) -> list[str]:
        return sorted(p for p in self.before.keys() | self.after.keys()
                      if self.before.get(p, ("", "", ""))[2] != self.after.get(p, ("", "", ""))[2])

    def text(self, files: Tree, path: str) -> str | None:
        """The text of a file, "" when it is not there; None when it is not text or too long to show."""
        if path not in files:
            return ""
        text = _as_text(self.raw.get(files[path][2]))
        return text if text is not None and len(text) <= FILE_MAX else None


def _as_text(raw: bytes | None) -> str | None:
    if raw is None or b"\0" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _blob(target: Target, oid: str) -> bytes | None:
    """The bytes of one git object, compared with its id; None when it is over BLOB_MAX."""
    try:
        content = _call(target, "GET", f"/git/blobs/{oid}", most=_BLOB_ANSWER_MAX).get("content")
    except _AnswerTooLong:
        return None
    if not isinstance(content, str):  # over the forge's own limit
        return None
    raw = base64.b64decode(content)
    if _blob_id(raw, len(oid)) != oid:
        raise ValueError("the forge sent other bytes than asked for")
    return raw if len(raw) <= BLOB_MAX else None


def _plan(target: Target, kind: str, name: str, commit: str) -> _Plan:
    folder, file = _place(kind, name)
    base, tip = _tip(target)
    if not tip or commit not in {c["commit"] for c in _commits(target, f"{folder}/{name}", tip)}:
        raise ShareError(f"that is not an earlier version of this {LABELS[kind]}", 404)
    cache: dict = {}
    current = _folder_id(target, tip, folder, name, cache)
    wanted = _folder_id(target, commit, folder, name, cache)
    if wanted is None:
        raise ShareError(f"that commit does not hold this {LABELS[kind]}", 404)
    plan = _Plan(base, current or "", _files_in(target, current, cache), _files_in(target, wanted, cache))
    sizes = cache.get("sizes", {})
    try:
        _check_listing(plan, kind, file, sizes)
        differing = set(plan.differing())
        # Of the files now, only those that are small enough to be shown.
        ids = sorted({entry[2] for entry in plan.after.values()} | {
            entry[2] for path, entry in plan.before.items()
            if path in differing and entry[0] in _FILE_MODES and not _too_big(sizes.get(entry[2], BLOB_MAX))})
        with ThreadPoolExecutor(LOOK_WORKERS, thread_name_prefix="commonbook-restore") as pool:
            plan.raw = dict(zip(ids, pool.map(lambda oid: _blob(target, oid), ids), strict=True))
        _check_plan(plan, kind, file, name)
        if kind == "mcp" and SERVER_JSON in plan.after:
            _check_server_name(target, tip, name, _as_text(plan.raw[plan.after[SERVER_JSON][2]]) or "")
    except ShareError as e:
        plan.problem = str(e)
    return plan


def _check_listing(plan: _Plan, kind: str, file: str, sizes: Mapping[str, int]) -> None:
    """What the listings of the two versions tell, before any file is read; ShareError with the reason."""
    if _holds_others(plan.before, file):
        raise ShareError(OTHERS)
    odd = next((path for path, entry in sorted(plan.after.items()) if entry[0] not in _FILE_MODES), None)
    if odd is not None:
        raise ShareError(f"{_shown(odd)} is a symlink or a submodule")
    if file not in plan.after:
        raise ShareError(f"it has no {file}")
    if kind == "mcp" and plan.after.keys() - {file, SERVER_JSON}:
        raise ShareError(f"it has more files; an MCP server is its {file} and {SERVER_JSON}")
    check_files("", {path: "" for path in plan.after if path != file}, file)  # their number and paths
    total = 0
    for path, entry in sorted(plan.after.items()):
        size = sizes.get(entry[2], BLOB_MAX)  # one the forge does not tell counts as the largest
        if size > BLOB_MAX:
            raise ShareError(f"the file {_shown(path)} is larger than {BLOB_MAX // 1024 // 1024} MB")
        total += size
    if total > WRITE_MAX:
        raise ShareError(f"its files are larger than {WRITE_MAX // 1024 // 1024} MB together")
    for old, new in ((plan.before, plan.after), (plan.after, plan.before)):
        folders = {path[:at] for path in new for at, char in enumerate(path) if char == "/"}
        clash = sorted(folders & old.keys())
        if clash:  # the forge refuses to make one of the other in one commit
            raise ShareError(f"{_shown(clash[0])} is a file in one version and a folder in the other; withdraw it first, "
                             "then put this version back")


def _check_plan(plan: _Plan, kind: str, file: str, name: str) -> None:
    """The checks of propose() on every file of the version; ShareError with the reason. A file that is not text keeps
    the rules of _check_listing."""
    raw = {path: plan.raw.get(entry[2]) for path, entry in plan.after.items()}
    for path, data in raw.items():
        if data is None:
            raise ShareError(f"the file {_shown(path)} is larger than {BLOB_MAX // 1024 // 1024} MB")
        if data.startswith(_LFS):
            raise ShareError(f"the file {_shown(path)} is in Git LFS, which Commonbook cannot put back")
    texts = {path: _as_text(data) for path, data in raw.items()}
    main = texts.pop(file)
    if main is None:
        raise ShareError(f"its {file} is not text")
    extra = check_files(main, {path: text or "" for path, text in texts.items()}, file)
    if kind == "mcp" and SERVER_JSON in texts:
        server_json_of(texts[SERVER_JSON] or "")
    named = slug(frontmatter(main, file)["name"])
    found = findings(main, extra, file)
    if found:
        raise ShareError("it holds private details: " + "; ".join(found))
    if named != name:
        raise ShareError(f"the name in its {file} does not belong to the folder {name}, so get_skill and get_mcp could "
                         "not find it")


@_forge("read that version", GONE)
def changes(target: Target, kind: str, name: str, commit: str) -> dict:
    """What putting back the version of `commit` does, for the administrator to read first: "current" (the version to
    send along with restore()), "changes" per file ({"path", "change": "added", "changed" or "removed", "old", "new"};
    a text that is None cannot be shown), "same" (files that stay), "unmarked" (files that come back without their
    executable mark) and "marked" (files that keep one they did not have then), since the forge's API cannot change
    that mark, and "problem" ("" or why it is refused)."""
    plan = _plan(_within(target, PLAN_SECONDS), kind, name, commit)
    main = SHARED[kind][1]
    differing = plan.differing()
    listed = [{"path": path, "change": "added" if path not in plan.before else "changed" if path in plan.after else "removed",
               "old": plan.text(plan.before, path), "new": plan.text(plan.after, path)}
              for path in sorted(differing, key=lambda p: (p != main, p))]
    unmarked = [path for path, entry in sorted(plan.after.items())
                if entry[0] == "100755" and plan.before.get(path, ("", "", ""))[0] != "100755"]
    marked = [path for path, entry in sorted(plan.after.items())
              if entry[0] == "100644" and plan.before.get(path, ("", "", ""))[0] == "100755"]
    return {"current": plan.current, "changes": listed, "same": sorted(plan.after.keys() - set(differing)),
            "unmarked": unmarked, "marked": marked, "problem": plan.problem}


@dataclass
class _Wanted:
    """What a withdrawal or restore makes of one folder: the version it is at, and its files afterwards (object id by
    path, none for a withdrawal)."""
    kind: str
    name: str
    version: str
    files: dict[str, str]


def _change(target: Target, base: str, message: str, what: _Wanted, operations: list[dict]) -> str:
    """Make one commit on a branch of its own, open a pull request for it and merge that. Returns what the
    administrator must know beside that it worked, "" for nothing. The caller holds _one_write, and `target` has the
    deadline of CHANGE_SECONDS for everything before the merge. When it does not come to a merge the pull request is
    closed and its branch removed. "Nothing was changed" is only said when the pull request is known not to be merged;
    ShareError is `unsure` when that is not known."""
    branch = f"{CHANGE_PREFIX}/{message.split()[0].lower()}-{secrets.token_hex(8)}"
    number, asked = 0, False
    try:
        try:
            _call(target, "POST", "/contents", {"branch": base, "new_branch": branch, "message": message,
                                                "files": operations}, kind=None)
        except urllib.error.HTTPError as e:
            if e.code in (404, 409, 422):  # a file is gone, is there already, or is another object than it names
                raise ShareError(CHANGED, 409) from None
            raise
        asked = True
        pull = _call(target, "POST", "/pulls", {"base": base, "head": branch, "title": message.split("\n")[0],
                                                "body": CHANGE_BODY})
        if not isinstance(pull.get("number"), int):
            raise ValueError("no pull request")
        number = pull["number"]
        sha = _mergeable(target, number, what)
        if not _still(target, what):
            raise ShareError(CHANGED, 409)
    except Exception as e:
        end = _within(target, CLEAN_UP_SECONDS)
        merged: bool | None = False
        if asked:
            merged = _drop(end, number, branch, what)
        else:
            _delete_branch(end, branch)
        if merged:  # somebody did it by hand on the forge
            return _told(end, what, True)
        if isinstance(e, ShareError):
            raise
        if merged is None:
            return _told(end, what, False)
        if isinstance(e, urllib.error.HTTPError):
            raise ShareError(f"the shared skills repository refused this (HTTP {e.code}); nothing was changed") from None
        if isinstance(e, (OSError, ValueError, http.client.HTTPException)):
            raise ShareError("the shared skills repository did not answer in time or as expected; nothing was changed, try "
                             "again later", 503) from None
        raise
    return _merge_change(target, number, branch, sha, what)


def _still(target: Target, what: _Wanted) -> bool:
    """Whether the folder is still at the version that the administrator saw."""
    return (_folder_id(target, _tip(target)[1], SHARED[what.kind][0], what.name, {}) or "") == what.version


def _mergeable(target: Target, number: int, what: _Wanted) -> str:
    """The head commit of our own pull request, once the forge can merge it. The commit must be the one we asked for:
    on top of the default branch, and changing only this folder, from the version shown into the wanted files."""
    while (pull := _call(target, "GET", f"/pulls/{number}")).get("mergeable") is False:
        # Gitea says false while it checks, but also for a conflict, and then for good: that is a changed folder.
        if not _still(target, what):
            raise ShareError(CHANGED, 409)
        time.sleep(MERGEABLE_LOOK_SECONDS)  # the deadline of `target` ends this
    sha, base = _head_sha(pull), pull.get("merge_base")
    if not sha or not isinstance(base, str) or not _SHA.fullmatch(base):
        raise ValueError("unexpected pull request")
    parents = _call(target, "GET", f"/git/commits/{sha}?stat=false&verification=false&files=false").get("parents")
    if not isinstance(parents, list) or [p.get("sha") if isinstance(p, dict) else None for p in parents] != [base]:
        raise ValueError("unexpected commit")
    folder = SHARED[what.kind][0]
    cache: dict = {}
    if (_folder_id(target, base, folder, what.name, cache) or "") != what.version:
        raise ShareError(CHANGED, 409)
    top, old_top = _tree(target, sha, cache), _tree(target, base, cache)
    if top is None or old_top is None or _changed(top, old_top) != {folder}:
        raise ValueError("unexpected change")
    inside, old_inside = (_tree(target, t[folder][2], cache) if folder in t else {} for t in (top, old_top))
    if inside is None or old_inside is None or _changed(inside, old_inside) != {what.name} \
            or _ids_at(target, sha, what, cache) != what.files:
        raise ValueError("unexpected change")
    return sha


def _merge_change(target: Target, number: int, branch: str, sha: str, what: _Wanted) -> str:
    """The merge of _change() and a look at what came of it, together within CHANGE_END_SECONDS. The merge call pins our
    commit, not the default branch: when somebody changes the folder after the last check, git refuses a conflict but
    combines everything else, also other lines of the same file. That is not refused, _told() reports it."""
    end, looks = _within(target, CHANGE_END_SECONDS), _within(target, CHANGE_END_SECONDS - CLEAN_UP_SECONDS)
    refused = 0
    merged: bool | None = True
    try:
        _call(looks, "POST", f"/pulls/{number}/merge",
              {"do": "merge", "delete_branch_after_merge": True, "head_commit_id": sha})
    except (OSError, ValueError, http.client.HTTPException) as e:  # refused, no answer in time, or half of one
        refused = e.code if isinstance(e, urllib.error.HTTPError) and e.code < 500 else 0
        if not refused and _merged_after_all(looks, number, sha):
            _delete_branch(end, branch)  # the forge may have stopped before it did
        else:  # closed, so it is not merged later, unless the forge is doing that now
            merged = _drop(end, number, branch, what)
    if merged is False and refused in (405, 409):
        raise ShareError("the storage repository did not merge this, so nothing was changed. Somebody changed it at the same "
                         "moment, the repository does not let Commonbook merge, or it asks for approvals or status checks "
                         "first. Refresh and look again", 409)
    if merged is False and refused:
        raise ShareError(f"the shared skills repository refused to merge this (HTTP {refused}); nothing was changed")
    return _told(end, what, merged is True)


def _told(target: Target, what: _Wanted, merged: bool) -> str:
    """What came of a change that is merged, or of which that is not known: the note for the administrator, or
    ShareError with `unsure`."""
    try:
        whole = _ids_at(target, _tip(target)[1], what, {}) == what.files
    except (OSError, ValueError, http.client.HTTPException, ShareError):
        if merged:
            return "It was done, but Commonbook could not look at the result: refresh and look at what is there now."
        whole = False
    if whole:
        return ""
    if merged:
        return "Somebody changed its folder at the same moment: refresh and look at what is there now."
    raise ShareError("the storage repository did not say in time whether this was done; refresh in a moment to see", 503,
                     what.name, unsure=True)


def _drop(target: Target, number: int, branch: str, what: _Wanted) -> bool | None:
    """Close a pull request of _change() and remove its branch, then say whether it was merged after all, for example
    by hand on the forge; None when that is not known. Without a number the answer to making it was lost: Gitea closes a
    pull request whose branch is removed, and the folder tells whether something happened. One that stays open is no
    proposal, so a failure is only logged."""
    if number:
        try:
            _call(target, "PATCH", f"/pulls/{number}", {"state": "closed"}, kind=None)
        except (OSError, ValueError, http.client.HTTPException) as e:
            log.warning("pull request %d of the shared repository could not be closed (%s)", number, type(e).__name__)
    _delete_branch(target, branch)
    try:
        if not number:
            return False if _still(target, what) else None
        pull = _call(target, "GET", f"/pulls/{number}")
    except (OSError, ValueError, http.client.HTTPException, ShareError):
        return None
    if pull.get("merged") is True:
        return True
    return False if pull.get("merged") is False and pull.get("state") == "closed" else None


def _ids_at(target: Target, sha: str, what: _Wanted, cache: dict) -> dict[str, str]:
    """The object id of every file in the folder at commit `sha`, by path."""
    tree = _folder_id(target, sha, SHARED[what.kind][0], what.name, cache)
    return {path: entry[2] for path, entry in _files_in(target, tree, cache, WITHDRAW_ENTRIES_MAX).items()}


@_forge("withdraw it", GONE)
def withdraw(target: Target, kind: str, name: str, version: str) -> str:
    """Remove every file of one shared skill or MCP server in one commit, when it is still at `version`. Returns the
    note of _change."""
    folder, file = _place(kind, name)
    with _one_write():
        target = _within(target, CHANGE_SECONDS)
        base, tip = _tip(target)
        cache: dict = {}
        current = _folder_id(target, tip, folder, name, cache) if tip else None
        if current is None:
            raise ShareError(GONE, 404)
        if current != version:
            raise ShareError(CHANGED, 409)
        files = _files_in(target, current, cache, WITHDRAW_ENTRIES_MAX)
        if _holds_others(files, file):
            raise ShareError(OTHERS, 409)
        if any(entry[1] != "blob" for entry in files.values()):
            raise ShareError("its folder holds a submodule; remove it in the storage repository", 409)
        operations = [{"operation": "delete", "path": f"{folder}/{name}/{path}", "sha": entry[2]}
                      for path, entry in sorted(files.items())]
        return _change(target, base, f"Withdraw {LABELS[kind]}: {name}", _Wanted(kind, name, version, {}), operations)


@_forge("put it back", GONE)
def restore(target: Target, kind: str, name: str, commit: str, version: str) -> str:
    """Make the folder of one skill or MCP server what it was at `commit`, in one commit on top, when it is still at
    `version` ("" for one that is withdrawn). Returns the note of _change. The files are read before its turn to write."""
    folder, _ = _place(kind, name)
    plan = _plan(_within(target, PLAN_SECONDS), kind, name, commit)
    if plan.current != version:
        raise ShareError(CHANGED, 409)
    if plan.problem:
        raise ShareError(f"this version cannot be put back: {plan.problem}", 409)
    operations = []
    for path in plan.differing():
        old, new = plan.before.get(path), plan.after.get(path)
        if old is not None and old[0] not in _FILE_MODES:
            raise ShareError(f"{_shown(path)} is a symlink or a submodule now; remove it in the storage repository", 409)
        operation = {"operation": "delete" if new is None else "create" if old is None else "update",
                     "path": f"{folder}/{name}/{path}"}
        if old is not None:
            operation["sha"] = old[2]
        if new is not None:
            operation["content"] = base64.b64encode(plan.raw[new[2]] or b"").decode()
        operations.append(operation)
    if not operations:
        raise ShareError("nothing to put back: it already has exactly these files", 409)
    wanted = _Wanted(kind, name, version, {path: entry[2] for path, entry in plan.after.items()})
    with _one_write():
        target = _within(target, CHANGE_SECONDS)
        if (_folder_id(target, _tip(target)[1], folder, name, {}) or "") != version:
            raise ShareError(CHANGED, 409)
        return _change(target, plan.base, f"Restore {LABELS[kind]}: {name}\n\nThe version of commit {commit}.", wanted,
                       operations)
