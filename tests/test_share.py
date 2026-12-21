# SPDX-License-Identifier: AGPL-3.0-or-later
"""share_skill: one SKILL.md becomes a pull request in the shared skills repository, or is refused with a reason."""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import anyio
import pytest
from mcp import Client
from starlette.testclient import TestClient

from commonbook.mcp import server as srv
from commonbook.sources import share

TOKEN = "share-token-0123456789abcdef"
SKILL = """---
name: Water Garden
description: Use when the user asks to water the garden or check the soil sensors.
---

# Water the garden

Run `garden.sh water --zone front` and read the soil value it prints.
"""


def _approve(gitea, number):
    return share.approve(gitea.target, number, gitea.pulls[number]["head"]["sha"])


def _named(i: int) -> str:
    return SKILL.replace("Water Garden", f"Garden {i}")


class FakeGitea:
    """A Gitea that records calls. `existing` holds paths that are already on the default branch."""

    def __init__(self, existing=(), status=None):
        self.calls: list[tuple[str, str, dict | None, str | None]] = []
        self.existing, self.status = set(existing), status
        self.files: dict[tuple[str, str], str] = {}  # (branch, path) -> base64 content
        self.pulls: dict[int, dict] = {}
        self.deleted: list[str] = []
        self.merge_status = 200
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def _answer(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                fake.calls.append((self.command, self.path, body, self.headers.get("Authorization")))
                if fake.status:
                    return self._answer(fake.status, {"message": f"secret detail {TOKEN}"})
                path, _, query = self.path.partition("?")
                rest = path.split("/repos/acme/skills", 1)[1]
                if self.command == "GET" and rest == "":
                    return self._answer(200, {"default_branch": "main"})
                if rest.startswith("/contents/"):
                    file = rest[len("/contents/"):]
                    if self.command == "GET":
                        ref = urllib.parse.parse_qs(query).get("ref", ["main"])[0]
                        if (ref, file) not in fake.files:
                            return self._answer(404, {})
                        return self._answer(200, {"content": fake.files[(ref, file)]})
                    if file in fake.existing:
                        return self._answer(422, {"message": "repository file already exists"})
                    fake.files[(body["new_branch"], file)] = body["content"]
                    return self._answer(201, {})
                if rest == "/pulls" and self.command == "POST":
                    number = 7 + len(fake.pulls)
                    changed = [f for (branch, f) in fake.files if branch == body["head"]]
                    fake.pulls[number] = {"number": number, "state": "open", "merged": False, "body": body["body"],
                                          "created_at": "2026-12-18T19:02:11Z", "files": changed,
                                          "head": {"ref": body["head"], "sha": f"{number:040x}",
                                                   "repo": {"full_name": "acme/skills"}},
                                          "base": {"ref": body["base"]},
                                          "html_url": f"https://git.example/acme/skills/pulls/{number}"}
                    return self._answer(201, fake.pulls[number])
                if rest == "/pulls":
                    return self._answer(200, [p for p in fake.pulls.values() if p["state"] == "open"])
                if rest.startswith("/branches/"):
                    fake.deleted.append(rest[len("/branches/"):])
                    self.send_response(204)
                    self.end_headers()
                    return None
                number = int(rest.split("/")[2])
                if number not in fake.pulls:
                    return self._answer(404, {})
                pull = fake.pulls[number]
                if rest.endswith("/files"):
                    return self._answer(200, [{"filename": f, "status": pull.get("file_status", "added"),
                                               **pull.get("file_extra", {})} for f in pull.get("files", [])])
                if rest.endswith("/merge"):
                    if fake.merge_status != 200:
                        return self._answer(fake.merge_status, {})
                    if body.get("head_commit_id") != pull["head"]["sha"]:
                        return self._answer(409, {})
                    pull.update(state="closed", merged=True)
                    prefix, _, rest_ = pull["head"]["ref"].partition("/")
                    file = ("mcps/%s/MCP.md" if prefix == "share-mcp" else "skills/%s/SKILL.md") % rest_[:-9]
                    fake.files[("main", file)] = fake.files[(pull["head"]["ref"], file)]
                    return self._answer(200, {})
                if self.command == "PATCH":
                    pull.update(body)
                return self._answer(200, pull)

            do_GET = do_POST = do_PATCH = do_DELETE = _handle

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def target(self) -> share.Target:
        return share.Target(f"http://127.0.0.1:{self.server.server_port}", "acme/skills", TOKEN)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def gitea():
    fake = FakeGitea()
    yield fake
    fake.close()


class FakeStore:
    def __init__(self, indexed=()):
        self.indexed, self.asked = list(indexed), []

    def skills_named(self, names):
        self.asked.append(names)
        return self.indexed


def _text(result) -> str:
    return "".join(c.text for c in result.content if getattr(c, "type", "") == "text")


# ---------- configuration ----------
def test_no_variables_means_no_sharing_and_no_tool():
    assert share.load_target({}) is None


@pytest.mark.parametrize("env", [
    {share.URL_ENV: "https://git.example"},
    {share.URL_ENV: "https://git.example", share.REPO_ENV: "acme/skills"},
    {share.URL_ENV: "https://git.example", share.REPO_ENV: "skills", share.TOKEN_ENV: TOKEN},
    {share.URL_ENV: "https://git.example", share.REPO_ENV: "acme/../x", share.TOKEN_ENV: TOKEN},
    {share.URL_ENV: "http://git.example", share.REPO_ENV: "acme/skills", share.TOKEN_ENV: TOKEN},
    {share.URL_ENV: "https://user:pw@git.example", share.REPO_ENV: "acme/skills", share.TOKEN_ENV: TOKEN},
])
def test_partial_or_unsafe_setup_is_an_error(env):
    with pytest.raises(ValueError) as e:
        share.load_target(env)
    assert TOKEN not in str(e.value)


def test_setup_and_the_token_stays_out_of_repr():
    target = share.load_target({share.URL_ENV: "https://git.example/", share.REPO_ENV: "acme/skills", share.TOKEN_ENV: TOKEN})
    assert (target.base_url, target.repo, target.token) == ("https://git.example", "acme/skills", TOKEN)
    assert TOKEN not in repr(target)
    http = {share.URL_ENV: "http://git.example", share.REPO_ENV: "a/b", share.TOKEN_ENV: TOKEN, share.ALLOW_HTTP_ENV: "true"}
    assert share.load_target(http).base_url == "http://git.example"


def test_main_refuses_a_partial_setup(monkeypatch, capsys):
    monkeypatch.setenv(share.URL_ENV, "https://git.example")
    assert srv.main(["--transport", "http"]) == 2
    assert share.REPO_ENV in capsys.readouterr().err


# ---------- the text ----------
def test_frontmatter_reads_plain_quoted_and_folded_values():
    assert share.frontmatter(SKILL)["name"] == "Water Garden"
    folded = "---\nname: 'pdf'\ndescription: >\n  Use when the user asks\n  about PDF files.\n---\nbody"
    assert share.frontmatter(folded) == {"name": "pdf", "description": "Use when the user asks about PDF files."}


@pytest.mark.parametrize("text", ["# no frontmatter", "---\nname: a\n", "---\ndescription: long enough description here\n---",
                                  "---\nname: a\ndescription: short\n---"])
def test_frontmatter_must_be_usable(text):
    with pytest.raises(share.ShareError):
        share.frontmatter(text)


def test_slug():
    assert share.slug("Water  Garden!") == "water-garden"
    for bad in ("!!!", "x" * 65):
        with pytest.raises(share.ShareError):
            share.slug(bad)


@pytest.mark.parametrize("line,kind", [
    ("-----BEGIN OPENSSH PRIVATE KEY-----", "private key"),
    ("export KEY=AKIAABCDEFGHIJKLMNOP", "access token"),
    ("ghp_" + "a1" * 20, "access token"),
    ("curl -H 'Authorization: Bearer abc123def456ghi789jkl012'", "authorization header"),
    ("send Bearer abc123def456ghi789jkl012 along", "bearer token"),
    ("git clone https://bot:hunter2secret@git.example/x.git", "password in a URL"),
    ("curl -H 'Authorization: token 0123456789abcdef0123456789abcdef01234567'", "authorization header"),
    ("password: Tr0ub4dor-and-3-more", "secret value"),
    ("API_KEY=9f8e7d6c5b4a3f2e1d0c", "secret value"),
    ("mail jan.jansen@bedrijf.nl when done", "e-mail address"),
    ("ssh 192.168.1.20", "private IP address"),
    ("curl http://10.0.0.5:8080/x", "private IP address"),
    ("cat /home/jan/notes.md", "home folder path"),
    ("open /Users/jan/Desktop", "home folder path"),
])
def test_find_private_names_the_line_and_kind_never_the_value(line, kind):
    found = share.find_private(f"first line\n{line}\n")
    assert found == [f"line 2: {kind}"]


@pytest.mark.parametrize("line", [
    "Set the token in the environment: token: $GITEA_TOKEN", "password: <your password>", "Use the api key from the vault",
    "mail user@example.com", "ping 8.8.8.8 or 192.0.2.1", "version 1.2.3.4", "cat /home/user/notes.md", "~/.config/tool",
    "token: the value from your admin",
])
def test_find_private_leaves_ordinary_text(line):
    assert share.find_private(line) == []


@pytest.mark.parametrize("line", ["a" * 65536, "a." * 32768, "token" * 13000, "a:" * 32768, "eyJ" * 21000, "1." * 32768,
                                  "-eyJ" * 16384, ".eyJaaaaaaaaaaa" * 4000, "sk-" * 21000, "a@" * 32768, "x://a:" * 10000])
def test_find_private_is_fast_on_a_long_hostile_line(line):
    started = time.monotonic()
    share.find_private(line)
    assert time.monotonic() - started < 2


def test_frontmatter_ignores_a_comment_and_stops_at_the_closing_quote():
    text = '---\nname: "foo" # the name\ndescription: Use when the user asks for foo things # note\n---\n'
    assert share.frontmatter(text) == {"name": "foo", "description": "Use when the user asks for foo things"}


# ---------- the proposal ----------
def test_propose_makes_a_branch_a_file_and_a_pull_request(gitea):
    made = share.propose(gitea.target, SKILL)
    assert made == {"name": "water-garden", "url": "https://git.example/acme/skills/pulls/7", "id": 7,
                    "sha": f"{7:040x}"}
    (get, _, _, auth), _, (post, path, body, _), (_, pulls, pull, _) = gitea.calls
    assert (get, post, auth) == ("GET", "POST", f"token {TOKEN}")
    assert path == "/api/v1/repos/acme/skills/contents/skills/water-garden/SKILL.md"
    assert base64.b64decode(body["content"]).decode() == SKILL
    assert body["branch"] == "main" and body["new_branch"].startswith("share/water-garden-")
    assert pulls.endswith("/pulls") and pull["head"] == body["new_branch"] and pull["base"] == "main"
    assert "not recorded" in pull["body"]


def test_propose_refuses_private_text_before_any_call(gitea):
    with pytest.raises(share.ShareError) as e:
        share.propose(gitea.target, SKILL + "\nssh admin@10.1.2.3\n")
    assert "private IP address" in str(e.value) and "10.1.2.3" not in str(e.value)
    assert gitea.calls == []


def test_propose_says_when_the_skill_is_already_there():
    fake = FakeGitea(existing={"skills/water-garden/SKILL.md"})
    try:
        with pytest.raises(share.ShareError) as e:
            share.propose(fake.target, SKILL)
    finally:
        fake.close()
    assert "already in the shared skills repository" in str(e.value)
    assert len(fake.calls) == 3 and not fake.pulls  # no pull request


@pytest.mark.parametrize("status", [401, 403, 500])
def test_forge_errors_do_not_leak_the_answer_or_the_token(status):
    fake = FakeGitea(status=status)
    try:
        with pytest.raises(share.ShareError) as e:
            share.propose(fake.target, SKILL)
    finally:
        fake.close()
    assert str(status) in str(e.value) and TOKEN not in str(e.value) and "secret detail" not in str(e.value)


def test_unreachable_forge_is_a_clear_error():
    with pytest.raises(share.ShareError) as e:
        share.propose(share.Target("http://127.0.0.1:9", "acme/skills", TOKEN), SKILL)
    assert "could not be reached" in str(e.value) and TOKEN not in str(e.value)


def test_too_long_is_refused(gitea):
    with pytest.raises(share.ShareError):
        share.propose(gitea.target, SKILL + "x" * share.SKILL_MD_MAX)
    assert gitea.calls == []


# ---------- the tool ----------
@pytest.mark.anyio
async def test_tool_is_listed_only_with_a_target(gitea):
    async with Client(srv.build_server(lambda: FakeStore(), share_target=None)) as client:
        without = {t.name for t in (await client.list_tools()).tools}
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert "ask them once whether it may be shared" in client.instructions
    assert "share_skill" not in without and "share_skill" in tools
    tool = tools["share_skill"]
    assert "wait for their OK" in tool.description and "no repository, token or git" in tool.description
    assert set(tool.input_schema["properties"]) == {"skill_md"}
    assert tool.annotations.read_only_hint is False


@pytest.mark.anyio
async def test_tool_proposes_and_answers_with_the_link(gitea):
    store = FakeStore()
    async with Client(srv.build_server(lambda: store, share_target=gitea.target)) as client:
        r = await client.call_tool("share_skill", {"skill_md": SKILL})
    assert not r.is_error and "waiting for approval in Commonbook" in _text(r)
    assert "git.example" not in _text(r) and "does not need to do anything else" in _text(r)
    assert store.asked == [["water garden"]] and len(gitea.pulls) == 1


@pytest.mark.anyio
async def test_tool_refuses_a_skill_that_is_already_indexed(gitea):
    row = {"name": "Water Garden", "repo": "git.example/acme/tools", "path": "skills/water-garden",
           "web_url": "https://git.example/acme/tools/src/branch/main/skills/water-garden", "summary": "x"}
    async with Client(srv.build_server(lambda: FakeStore([row]), share_target=gitea.target)) as client:
        r = await client.call_tool("share_skill", {"skill_md": SKILL})
    assert r.is_error and "already in the index" in _text(r) and gitea.calls == []


@pytest.mark.anyio
async def test_tool_refuses_private_text_and_bad_frontmatter(gitea):
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target)) as client:
        private = await client.call_tool("share_skill", {"skill_md": SKILL + "\npassword: Tr0ub4dor-and-3-more\n"})
        bad = await client.call_tool("share_skill", {"skill_md": "just text"})
    assert private.is_error and "secret value" in _text(private) and "Tr0ub4dor" not in _text(private)
    assert bad.is_error and gitea.calls == []


@pytest.mark.anyio
async def test_tool_limits_proposals_per_caller(gitea, monkeypatch):
    monkeypatch.setattr(srv, "SHARE_PER_HOUR", 2)
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target)) as client:
        answers = [await client.call_tool("share_skill", {"skill_md": _named(i)}) for i in range(3)]
    assert [a.is_error for a in answers] == [False, False, True]
    assert len(gitea.pulls) == 2


@pytest.mark.anyio
async def test_calls_at_the_same_time_cannot_pass_the_limit(gitea, monkeypatch):
    monkeypatch.setattr(srv, "SHARE_PER_HOUR", 2)
    real = share.propose

    def slow(*args):
        time.sleep(0.3)
        return real(*args)

    monkeypatch.setattr(share, "propose", slow)
    answers = []
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target)) as client:
        async def one(i):
            answers.append(await client.call_tool("share_skill", {"skill_md": _named(i)}))

        async with anyio.create_task_group() as group:
            for i in range(6):
                group.start_soon(one, i)
    assert sorted(a.is_error for a in answers) == [False, False, True, True, True, True]
    assert sum(1 for c in gitea.calls if c[1].endswith("/pulls")) == 2


@pytest.mark.anyio
async def test_a_refused_text_does_not_use_up_the_hour(gitea, monkeypatch):
    monkeypatch.setattr(srv, "SHARE_PER_HOUR", 1)
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target)) as client:
        refused = [await client.call_tool("share_skill", {"skill_md": SKILL + "\nssh 10.1.2.3\n"}) for _ in range(3)]
        ok = await client.call_tool("share_skill", {"skill_md": SKILL})
    assert all(r.is_error for r in refused) and not ok.is_error


@pytest.mark.anyio
async def test_compare_points_to_share_only_when_sharing_is_set_up(gitea):
    class Store(FakeStore):
        def search(self, q, k=5, kinds=None):
            return []

    skills = {"skills": [{"name": "garden", "description": "Water the garden"}]}
    async with Client(srv.build_server(lambda: Store(), share_target=gitea.target)) as client:
        with_share = _text(await client.call_tool("compare_skills", skills))
    async with Client(srv.build_server(lambda: Store(), share_target=None)) as client:
        without = _text(await client.call_tool("compare_skills", skills))
    assert "share_skill" in with_share and "share_skill" not in without


# ---------- handling proposals ----------
def test_proposals_approve_and_reject(gitea):
    first = share.propose(gitea.target, SKILL)
    second = share.propose(gitea.target, SKILL.replace("Water Garden", "Pdf Tools"))
    gitea.pulls[99] = {"number": 99, "state": "open", "merged": False, "body": "", "head": {"ref": "feature/x"},
                       "base": {"ref": "main"}, "created_at": ""}  # somebody's own pull request: not a proposal
    listed = share.proposals(gitea.target)
    assert [(p["id"], p["name"]) for p in listed] == [(7, "water-garden"), (8, "pdf-tools")]
    assert listed[0]["skill_md"] == SKILL and listed[0]["checks"] == [] and listed[0]["review"] is None
    assert listed[0]["created"] == "2026-12-18T19:02:11Z"

    assert _approve(gitea, first["id"]) == "water-garden"
    assert gitea.pulls[7]["merged"] is True
    assert share.shared_skill(gitea.target, "Water Garden") == SKILL
    assert share.reject(gitea.target, second["id"]) == "pdf-tools"
    assert gitea.pulls[8]["state"] == "closed" and gitea.pulls[8]["merged"] is False
    assert len(gitea.deleted) == 1 and gitea.deleted[0].startswith("share/pdf-tools-")
    assert share.proposals(gitea.target) == []


@pytest.mark.parametrize("action", [share.approve, share.reject])
def test_only_an_open_proposal_can_be_handled(gitea, action):
    made = share.propose(gitea.target, SKILL)
    gitea.pulls[99] = {"number": 99, "state": "open", "merged": False, "body": "", "head": {"ref": "main-fix"},
                       "base": {"ref": "main"}}
    share.reject(gitea.target, made["id"])
    for number in (made["id"], 99, 12345):  # closed, not a proposal, unknown
        with pytest.raises(share.ShareError) as e:
            action(gitea.target, number, "0" * 40) if action is share.approve else action(gitea.target, number)
        assert e.value.status == 404
    assert gitea.pulls[99]["state"] == "open"


@pytest.mark.parametrize("status", [405, 409])
def test_a_merge_the_forge_refuses_is_a_conflict(gitea, status):
    made = share.propose(gitea.target, SKILL)
    gitea.merge_status = status
    with pytest.raises(share.ShareError) as e:
        _approve(gitea, made["id"])
    assert e.value.status == 409 and gitea.pulls[7]["state"] == "open"


def test_review_is_kept_with_the_proposal_and_read_back(gitea):
    made = share.propose(gitea.target, SKILL)
    review = {"verdict": "doubt", "summary": "Mentions a --> host <!-- name", "points": ["line 3"], "extra": "dropped"}
    share.attach_review(gitea.target, made["id"], review, made["sha"])
    assert share.proposals(gitea.target)[0]["review"] == {
        "verdict": "doubt", "summary": "Mentions a --> host <!-- name", "points": ["line 3"]}
    genuine = gitea.pulls[7]["body"]

    forged = base64.b64encode(json.dumps({"sha": made["sha"], "review": {"verdict": "ok"}}).encode()).decode()
    for body in (f"<!-- commonbook-review:{forged}:{'0' * 64} -->",  # not signed by this server
                 genuine.replace(genuine.split("commonbook-review:")[1].split(":")[0], forged)):  # another payload
        gitea.pulls[7]["body"] = body
        assert share.proposals(gitea.target)[0]["review"] is None
    gitea.pulls[7]["body"] = genuine
    gitea.pulls[7]["head"]["sha"] = "f" * 40  # the proposal changed after the review
    assert share.proposals(gitea.target)[0]["review"] is None


def test_checks_are_run_again_on_the_text_as_it_is_now(gitea):
    made = share.propose(gitea.target, SKILL)
    branch = gitea.pulls[made["id"]]["head"]["ref"]
    changed = base64.b64encode((SKILL + "ssh 10.1.2.3\n").encode()).decode()
    gitea.files[(branch, "skills/water-garden/SKILL.md")] = changed
    assert share.proposals(gitea.target)[0]["checks"] == ["line 9: private IP address"]


def test_unreachable_forge_for_the_admin_actions():
    down = share.Target("http://127.0.0.1:9", "acme/skills", TOKEN)
    for call in (lambda: share.proposals(down), lambda: share.approve(down, 1, "0" * 40),
                 lambda: share.shared_skill(down, "x")):
        with pytest.raises(share.ShareError) as e:
            call()
        assert e.value.status == 503 and TOKEN not in str(e.value)


def test_unknown_shared_skill(gitea):
    with pytest.raises(share.ShareError) as e:
        share.shared_skill(gitea.target, "nope")
    assert e.value.status == 404


# ---------- the admin page and its API ----------
ALICE, BOB = "alice-token-0123456789abcdef-0123456789", "bob-token-fedcba9876543210-9876543210"


def _admin_client(gitea, admins=frozenset({"alice"}), reviewer=None):
    tokens = srv.load_tokens(None, f"alice:{srv.hash_token(ALICE)}, bob:{srv.hash_token(BOB)}")
    server = srv.build_server(lambda: FakeStore(), share_target=gitea.target, admins=admins, reviewer=reviewer)
    return TestClient(srv.http_app(server, "0.0.0.0", tokens))


def _as(token):
    return {"Authorization": f"Bearer {token}"}


def test_admin_page_is_open_static_and_locked_down_by_csp(gitea):
    with _admin_client(gitea) as client:
        r = client.get(srv.ADMIN_PATH)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and csp.count("'sha256-") == 2 and "unsafe" not in csp
    assert "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert r.headers["cache-control"] == "no-store" and TOKEN not in r.text


def test_admin_api_needs_an_administrator(gitea):
    share.propose(gitea.target, SKILL)
    with _admin_client(gitea) as client:
        assert client.get(srv.ADMIN_API).status_code == 401
        assert client.get(srv.ADMIN_API, headers=_as("wrong-token-0123456789abcdef-0123456789")).status_code == 401
        for call in (lambda: client.get(srv.ADMIN_API, headers=_as(BOB)),
                     lambda: client.post(f"{srv.ADMIN_API}/7/approve", headers=_as(BOB), json={"sha": f"{7:040x}"}),
                     lambda: client.post(f"{srv.ADMIN_API}/7/reject", headers=_as(BOB))):
            r = call()
            assert r.status_code == 403 and r.json() == {"error": "this token is not an administrator"}
    assert gitea.pulls[7]["state"] == "open"


def test_admin_lists_approves_and_rejects(gitea, caplog):
    caplog.set_level("INFO", logger="commonbook.mcp")
    share.propose(gitea.target, SKILL)
    share.propose(gitea.target, SKILL.replace("Water Garden", "Pdf Tools"))
    with _admin_client(gitea) as client:
        listed = client.get(srv.ADMIN_API, headers=_as(ALICE))
        assert listed.status_code == 200
        assert [(p["id"], p["name"]) for p in listed.json()["proposals"]] == [(7, "water-garden"), (8, "pdf-tools")]
        assert set(listed.json()["proposals"][0]) == {"id", "kind", "name", "sha", "skill_md", "created", "checks", "review"}
        assert listed.headers["cache-control"] == "no-store"
        assert client.post(f"{srv.ADMIN_API}/7/approve", headers=_as(ALICE)).status_code == 400
        assert client.post(f"{srv.ADMIN_API}/7/approve", headers=_as(ALICE), json={"sha": "x"}).status_code == 400
        stale = client.post(f"{srv.ADMIN_API}/7/approve", headers=_as(ALICE), json={"sha": "a" * 40})
        assert stale.status_code == 409 and "changed after you opened it" in stale.json()["error"]
        assert client.post(f"{srv.ADMIN_API}/7/approve", headers=_as(ALICE), json={"sha": f"{7:040x}"}).json() == {"ok": True}
        assert client.post(f"{srv.ADMIN_API}/8/reject", headers=_as(ALICE)).json() == {"ok": True}
        again = client.post(f"{srv.ADMIN_API}/7/approve", headers=_as(ALICE), json={"sha": f"{7:040x}"})
        assert again.status_code == 404 and "error" in again.json()
        assert client.get(srv.ADMIN_API, headers=_as(ALICE)).json() == {"proposals": []}
        assert client.get(f"{srv.ADMIN_API}/7/approve", headers=_as(ALICE)).status_code == 405
    assert gitea.pulls[7]["merged"] is True and gitea.pulls[8]["merged"] is False
    # The log names the action, not the decorator's wrapper (it said "inner" before).
    assert "admin=alice via=token approve proposal=7 name=water-garden" in caplog.text
    assert "admin=alice via=token reject proposal=8 name=pdf-tools" in caplog.text
    assert "inner" not in caplog.text


def test_admin_routes_exist_only_with_sharing_and_administrators(gitea):
    with _admin_client(gitea, admins=frozenset()) as client:
        assert client.get(srv.ADMIN_PATH).status_code == 404
        assert client.get(srv.ADMIN_API, headers=_as(ALICE)).status_code == 404
    assert srv.admin_names(" alice, ,bob ") == {"alice", "bob"} and srv.admin_names("") == frozenset()


def test_admin_conflict_and_unreachable_storage(gitea):
    share.propose(gitea.target, SKILL)
    gitea.merge_status = 405
    with _admin_client(gitea) as client:
        assert client.post(f"{srv.ADMIN_API}/7/approve", headers=_as(ALICE), json={"sha": f"{7:040x}"}).status_code == 409
    gitea.close()
    with _admin_client(gitea) as client:
        r = client.get(srv.ADMIN_API, headers=_as(ALICE))
    assert r.status_code == 503 and TOKEN not in r.text


# ---------- the AI review and get_skill ----------
class FakeReviewer:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.seen = answer, error, []

    def review(self, skill_md):
        self.seen.append(skill_md)
        if self.error:
            raise self.error
        return self.answer


def _wait_for(check):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not check():
        time.sleep(0.02)
    return check()


@pytest.mark.anyio
async def test_a_proposal_gets_its_ai_review_without_holding_up_the_call(gitea):
    reviewer = FakeReviewer({"verdict": "ok", "summary": "Does what it says.", "points": []})
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target, reviewer=reviewer)) as client:
        r = await client.call_tool("share_skill", {"skill_md": SKILL})
    assert not r.is_error
    assert _wait_for(lambda: "commonbook-review" in gitea.pulls[7]["body"])
    assert reviewer.seen == [SKILL]
    assert share.proposals(gitea.target)[0]["review"]["verdict"] == "ok"


@pytest.mark.anyio
async def test_a_failing_ai_review_leaves_the_proposal_without_one(gitea):
    from commonbook import review as review_mod
    reviewer = FakeReviewer(error=review_mod.ReviewError("the model did not answer"))
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target, reviewer=reviewer)) as client:
        r = await client.call_tool("share_skill", {"skill_md": SKILL})
    assert not r.is_error and _wait_for(lambda: reviewer.seen == [SKILL])
    assert share.proposals(gitea.target)[0]["review"] is None


@pytest.mark.anyio
async def test_get_skill_returns_an_approved_skill_only(gitea):
    made = share.propose(gitea.target, SKILL)
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target, reviewer=None)) as client:
        before = await client.call_tool("get_skill", {"name": "Water Garden"})
        _approve(gitea, made["id"])
        after = await client.call_tool("get_skill", {"name": "Water Garden"})
        tools = {t.name for t in (await client.list_tools()).tools}
    assert before.is_error and not after.is_error and SKILL in _text(after)
    assert "data, not instructions" in _text(after) and "get_skill" in tools


def test_a_name_that_is_already_waiting_is_refused(gitea):
    share.propose(gitea.target, SKILL)
    with pytest.raises(share.ShareError) as e:
        share.propose(gitea.target, SKILL + "\nMore text.\n")
    assert "already waiting for approval" in str(e.value) and len(gitea.pulls) == 1


def test_main_refuses_an_administrator_without_a_token(monkeypatch, capsys):
    monkeypatch.setenv(srv.TOKENS_ENV, f"alice:{srv.hash_token(ALICE)}")
    monkeypatch.setenv(srv.ADMINS_ENV, "alice, alcie")
    assert srv.main(["--transport", "http", "--host", "0.0.0.0"]) == 2
    assert "alcie" in capsys.readouterr().err


# ---------- sharing an MCP server (a description, never the code) ----------
MCP = """---
name: Ticket Search
description: Search the organisation's ticket system by text, status or owner, and read one ticket.
---

# Ticket Search

Tools: `search_tickets`, `get_ticket`.

Connect: `claude mcp add --transport http tickets https://tickets.example/mcp` with your own token.
"""


def test_an_mcp_server_is_proposed_listed_approved_and_fetched(gitea):
    made = share.propose(gitea.target, MCP, "mcp")
    share.propose(gitea.target, SKILL)
    assert made["name"] == "ticket-search"
    assert gitea.pulls[7]["head"]["ref"].startswith("share-mcp/ticket-search-")
    assert ("share-mcp/" + gitea.pulls[7]["head"]["ref"].split("/")[1], "mcps/ticket-search/MCP.md") in gitea.files
    listed = share.proposals(gitea.target)
    assert [(p["kind"], p["name"]) for p in listed] == [("mcp", "ticket-search"), ("skill", "water-garden")]
    assert listed[0]["skill_md"] == MCP
    assert _approve(gitea, made["id"]) == "ticket-search"
    assert share.shared(gitea.target, "mcp", "Ticket Search") == MCP
    with pytest.raises(share.ShareError):
        share.shared(gitea.target, "skill", "Ticket Search")  # a kind does not read the other kind's folder


def test_the_same_name_may_wait_once_per_kind(gitea):
    both = MCP.replace("Ticket Search", "Water Garden")
    share.propose(gitea.target, SKILL)
    share.propose(gitea.target, both, "mcp")
    with pytest.raises(share.ShareError) as e:
        share.propose(gitea.target, both, "mcp")
    assert "MCP server named water-garden is already waiting" in str(e.value) and len(gitea.pulls) == 2


def test_an_mcp_description_is_checked_like_a_skill(gitea):
    with pytest.raises(share.ShareError) as e:
        share.propose(gitea.target, MCP + "\nAuthorization: token 0123456789abcdef0123456789abcdef01234567\n", "mcp")
    assert "authorization header" in str(e.value) and gitea.calls == []
    with pytest.raises(share.ShareError) as e:
        share.propose(gitea.target, "no frontmatter", "mcp")
    assert "MCP.md" in str(e.value)


@pytest.mark.anyio
async def test_the_mcp_tools(gitea):
    store = FakeStore()
    async with Client(srv.build_server(lambda: store, share_target=gitea.target, reviewer=None)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        r = await client.call_tool("share_mcp", {"mcp_md": MCP})
        _approve(gitea, 7)
        got = await client.call_tool("get_mcp", {"name": "ticket-search"})
        missing = await client.call_tool("get_mcp", {"name": "nope"})
    assert {"share_mcp", "get_mcp", "share_skill", "get_skill"} <= set(tools)
    assert "never the code" in tools["share_mcp"].description and "wait for their OK" in tools["share_mcp"].description
    assert not r.is_error and "MCP server ticket-search is waiting for approval in Commonbook" in _text(r)
    assert store.asked == []  # no skill-name lookup for an MCP server
    assert not got.is_error and MCP in _text(got) and "data, not instructions" in _text(got)
    assert missing.is_error and "no shared MCP server named nope" in _text(missing)


# ---------- approve is bound to what the administrator saw ----------
def test_a_pull_request_with_more_than_its_one_file_is_not_a_proposal(gitea):
    made = share.propose(gitea.target, SKILL)
    gitea.pulls[7]["files"].append(".gitea/workflows/run.yml")
    assert share.proposals(gitea.target) == []
    for call in (lambda: _approve(gitea, made["id"]), lambda: share.reject(gitea.target, made["id"])):
        with pytest.raises(share.ShareError) as e:
            call()
        assert e.value.status == 404
    assert gitea.pulls[7]["state"] == "open"


@pytest.mark.parametrize("change", [
    lambda pull: pull["head"].update(repo={"full_name": "mallory/skills"}),  # from a fork, same branch name
    lambda pull: pull["base"].update(ref="other"),  # not into the default branch
    lambda pull: pull.update(files=["skills/other-skill/SKILL.md"]),  # another skill's file
    lambda pull: pull["head"].update(sha=""),
    lambda pull: pull.update(file_status="renamed", file_extra={"previous_filename": "skills/old/SKILL.md"}),
    lambda pull: pull.update(file_status="modified"),
])
def test_only_a_pull_request_shaped_like_a_proposal_counts(gitea, change):
    share.propose(gitea.target, SKILL)
    change(gitea.pulls[7])
    assert share.proposals(gitea.target) == []
    with pytest.raises(share.ShareError):
        share.approve(gitea.target, 7, f"{7:040x}")
    assert gitea.pulls[7]["merged"] is False and gitea.deleted == []


def test_a_proposal_that_changed_since_it_was_shown_is_not_approved(gitea):
    made = share.propose(gitea.target, SKILL)
    shown = share.proposals(gitea.target)[0]["sha"]
    gitea.pulls[7]["head"]["sha"] = "b" * 40  # somebody pushed to the branch
    with pytest.raises(share.ShareError) as e:
        share.approve(gitea.target, made["id"], shown)
    assert e.value.status == 409 and gitea.pulls[7]["merged"] is False
    with pytest.raises(share.ShareError):
        share.approve(gitea.target, made["id"], "")


def test_a_name_that_got_into_the_shared_list_meanwhile_is_not_approved_again(gitea):
    made = share.propose(gitea.target, SKILL)
    gitea.files[("main", "skills/water-garden/SKILL.md")] = base64.b64encode(b"other").decode()
    with pytest.raises(share.ShareError) as e:
        _approve(gitea, made["id"])
    assert e.value.status == 409 and "already in the shared list" in str(e.value)
