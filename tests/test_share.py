# SPDX-License-Identifier: AGPL-3.0-or-later
"""share_skill: one SKILL.md becomes a pull request in the shared skills repository, or is refused with a reason."""
from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import anyio
import pytest
from mcp import Client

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


class FakeGitea:
    """A Gitea that records calls. `existing` holds paths that are already on the default branch."""

    def __init__(self, existing=(), status=None):
        self.calls: list[tuple[str, str, dict | None, str | None]] = []
        self.existing, self.status = set(existing), status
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
                if self.command == "GET":
                    return self._answer(200, {"default_branch": "main"})
                if "/contents/" in self.path:
                    if self.path.split("/contents/", 1)[1] in fake.existing:
                        return self._answer(422, {"message": "repository file already exists"})
                    return self._answer(201, {})
                return self._answer(201, {"html_url": "https://git.example/acme/skills/pulls/7"})

            do_GET = do_POST = _handle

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
    assert made == {"name": "water-garden", "url": "https://git.example/acme/skills/pulls/7"}
    (get, _, _, auth), (post, path, body, _), (_, pulls, pull, _) = gitea.calls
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
    assert len(fake.calls) == 2  # no pull request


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
    assert not r.is_error and "https://git.example/acme/skills/pulls/7" in _text(r)
    assert "does not need to do anything else" in _text(r)
    assert store.asked == [["water garden"]] and len(gitea.calls) == 3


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
        answers = [await client.call_tool("share_skill", {"skill_md": SKILL}) for _ in range(3)]
    assert [a.is_error for a in answers] == [False, False, True]
    assert len(gitea.calls) == 6


@pytest.mark.anyio
async def test_calls_at_the_same_time_cannot_pass_the_limit(gitea, monkeypatch):
    monkeypatch.setattr(srv, "SHARE_PER_HOUR", 2)
    real = share.propose

    def slow(target, skill_md):
        time.sleep(0.3)
        return real(target, skill_md)

    monkeypatch.setattr(share, "propose", slow)
    answers = []
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target)) as client:
        async def one():
            answers.append(await client.call_tool("share_skill", {"skill_md": SKILL}))

        async with anyio.create_task_group() as group:
            for _ in range(6):
                group.start_soon(one)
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
