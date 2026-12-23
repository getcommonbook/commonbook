# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge access and secret handling: the token never follows a redirect to another host, plain http needs an
explicit opt-in, and error text and CLI output are scrubbed of tokens and database passwords."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from commonbook.indexer import run as runmod
from commonbook.sources import forges


class _Server:
    """A local HTTP server that records the Authorization header of every request and answers from a table."""

    def __init__(self, routes: dict):
        self.seen: list[tuple[str, str | None]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802  # stdlib name
                outer.seen.append((self.path, self.headers.get("Authorization")))
                status, headers, body = routes.get(self.path.split("?")[0], (404, {}, b"{}"))
                if callable(body):
                    body = body(outer)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v(outer) if callable(v) else v)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servers():
    made = []

    def make(routes):
        s = _Server(routes)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def test_redirect_to_another_host_drops_the_token(servers):
    other = servers({"/data": (200, {"Content-Type": "application/json"}, b'{"ok": true}')})
    # the same address on another port: another netloc, so another origin
    first = servers({"/start": (302, {"Location": f"{other.url}/data"}, b""),
                     "/same": (302, {"Location": "/data"}, b""),
                     "/data": (200, {}, b'{"ok": "same"}')})
    data, _ = forges._get(f"{first.url}/start", "s3cret-token")
    assert data == {"ok": True}
    assert first.seen == [("/start", "token s3cret-token")]
    assert other.seen == [("/data", None)]
    data, _ = forges._get(f"{first.url}/same", "s3cret-token", "Bearer")
    assert data == {"ok": "same"}
    assert first.seen[-1] == ("/data", "Bearer s3cret-token")  # same host: still authenticated


def test_plain_http_forge_needs_an_explicit_opt_in(servers, monkeypatch):
    monkeypatch.setenv("CB_GITEA", "gitea-token-123")

    def search(s):
        if any("page=2" in p for p, _ in s.seen):
            return b'{"data": []}'
        return json.dumps({"data": [{"owner": {"login": "team"}, "name": "tools", "full_name": "team/tools",
                                     "clone_url": f"{s_url}/team/tools.git", "default_branch": "main",
                                     "html_url": f"{s_url}/team/tools"}]}).encode()

    srv = servers({"/api/v1/repos/search": (200, {}, search),
                   "/api/v1/repos/team/tools/branches/main": (200, {}, b'{"commit": {"id": "abc"}}')})
    s_url = srv.url
    src = {"type": "gitea", "url": srv.url, "owner": "team", "token_env": "CB_GITEA"}
    with pytest.raises(ValueError, match="allow_http"):
        forges.list_repos([src])
    assert srv.seen == []  # refused before any request: the token never went over plain http
    with pytest.raises(ValueError, match="allow_http"):
        forges.list_repos([{**src, "allow_http": "yes"}])  # only a real true counts
    (repo,) = forges.list_repos([{**src, "allow_http": True}])
    assert repo.head_sha == "abc" and repo.token_host == f"127.0.0.1:{srv.httpd.server_port}"
    assert all(auth == "token gitea-token-123" for _, auth in srv.seen)


def test_a_source_that_fails_does_not_stop_the_others(servers):
    listing = json.dumps({"data": [{"owner": {"login": "team"}, "name": "tools", "full_name": "team/tools",
                                    "clone_url": "https://git.example/team/tools.git", "default_branch": "main",
                                    "html_url": "https://git.example/team/tools"}]}).encode()
    good = servers({"/api/v1/repos/search": (200, {}, lambda s: listing if len(s.seen) == 1 else b'{"data": []}'),
                    "/api/v1/repos/team/tools/branches/main": (200, {}, b'{"commit": {"id": "abc"}}')})
    odd = servers({"/api/v1/repos/search": (200, {}, b'{"message": "try later"}')})  # an answer, but no list
    lost = servers({})
    src = {"type": "gitea", "owner": "team", "allow_http": True}
    with pytest.raises(forges.SourcesFailed) as e:
        forges.list_repos([src | {"url": s.url} for s in (lost, odd, good)] + [{"type": "github"}])
    assert [r.full_name for r in e.value.repos] == ["team/tools"]
    names = [f"gitea {s.url.removeprefix('http://')} team" for s in (lost, odd)] + ["github api.github.com None"]
    assert list(e.value.failed) == names and e.value.repos[0].source == f"gitea {good.url.removeprefix('http://')} team"
    assert "404" in e.value.failed[names[0]] and "no list of repositories" in e.value.failed[names[1]]


def test_a_source_name_leaves_out_what_is_before_the_at_sign():
    name = forges._source_name({"type": "gitea", "url": "https://user:" + "hunter22" + "@git.example/sub/", "org": "team"})
    assert name == "gitea git.example/sub team"
    odd = {"type": "gitea", "url": "https://[bad", "owner": "team"}
    assert forges._source_name(odd) == "gitea (not a valid address) team"
    with pytest.raises(ValueError):  # two of the same name are two sources: when both fail, none could be listed
        forges.list_repos([odd, dict(odd)])


def test_non_http_schemes_are_refused_even_with_the_opt_in():
    for url in ("file:///etc", "ftp://x/y", "git://x/y", "ext::sh -c id"):
        with pytest.raises(ValueError):
            forges.check_url(url, True, "url")
    assert forges.check_url("https://x/y", False, "url") == "https://x/y"


def test_github_token_host_is_the_git_host():
    # api.github.com serves github.com; an Enterprise API lives on the git host itself.
    assert forges._host("https://api.github.com").removeprefix("api.") == "github.com"
    assert forges._host("https://user:pw@GHE.example:8443/api/v3") == "ghe.example:8443"


# ---------- redaction ----------
def test_redact_covers_token_env_dsn_password_and_url_credentials(monkeypatch):
    monkeypatch.setenv("MY_FORGE_CRED", "custom-forge-value-1")  # no TOKEN/PASSWORD/SECRET in the name
    monkeypatch.setenv("COMMONBOOK_DSN", "host=db dbname=cb user=cb password='dsn pass-9876' sslmode=require")
    monkeypatch.setenv("PGPASSWORD", "pgpass-4321")
    text = ("clone failed with custom-forge-value-1; db said dsn pass-9876 and pgpass-4321; "
            "remote https://bot:ghp_abcdef123456@git.example/x.git")
    out = runmod.redact(text, runmod.token_envs({"sources": [{"type": "gitea", "token_env": "MY_FORGE_CRED"}]}))
    for secret in ("custom-forge-value-1", "dsn pass-9876", "pgpass-4321", "ghp_abcdef123456"):
        assert secret not in out
    assert "https://[redacted]@git.example/x.git" in out


def test_redact_reads_a_uri_dsn_password(monkeypatch):
    monkeypatch.setenv("COMMONBOOK_DSN", "postgresql://cb:uri-pass-5555@db:5432/cb")
    assert "uri-pass-5555" not in runmod.redact("connection to postgresql://cb:uri-pass-5555@db failed; uri-pass-5555")


def test_token_envs_defaults_per_forge():
    assert runmod.token_envs({"sources": [{"type": "github"}, {"type": "gitea"}, {"type": "gitea", "token_env": "X"}]}) \
        == ["GITHUB_TOKEN", "GITEA_TOKEN", "X"]
    assert runmod.token_envs({"sources": "nonsense"}) == [] and runmod.token_envs(None) == []


GITEA = "{type: gitea, url: 'https://git.example', owner: acme}"


@pytest.mark.parametrize("text,why", [
    ("", "empty"), ("# only a comment\n", "empty"), ("[]", "empty"), ("index_found: [skill, mcp]", "sources must be"),
    (f"sources: [{GITEA}]\nindex_found:\n", "index_found must be a list"), ("sources:\nindex_found: [skill, mcp]", "sources must be"),
    ("sources: []\nindex_found: [skill, mcp]", "sources must be"), (f"sources: {GITEA}", "sources must be"),
    (f"sources: [{GITEA}]\nindex_fuond: [skill, mcp]", "unknown setting in repos.yaml: index_fuond"),
    (f"sources: [{GITEA}, null]", "source 2: type"), ("sources: [{type: gitlab}]", "source 1: type"),
    ("sources: [{type: gitea, url: 'https://git.example'}]", "needs url and owner"),
    ("sources: [{type: github}]", "either org or user"), ("sources: [{type: github, org: a, user: b}]", "either org or user"),
    (f"sources: [{GITEA[:-1]}, inclde: [a]}}]", "unknown key 'inclde'"), (f"sources: [{GITEA[:-1]}, include: }}]", "include must be"),
    (f"sources: [{GITEA[:-1]}, include: tools}}]", "include must be"), (f"sources: [{GITEA[:-1]}, exclude: [1]}}]", "exclude must be"),
    (f"sources: [{GITEA[:-1]}, archived: 'no'}}]", "archived must be"), ("sources: [{type: gitea, url: '', owner: a}]", "url must be"),
    ("sources: [{type: gitea, url: 'http://git.example', owner: a}]", "not https"),
    ("sources: [{type: gitea, url: 'https:/git.example', owner: a}]", "no host")])
def test_a_mistake_in_the_config_is_refused_before_anything_is_removed(tmp_path, monkeypatch, text, why):
    for name in ("COMMONBOOK_SHARE_URL", "COMMONBOOK_SHARE_REPO"):
        monkeypatch.setenv(name, {"COMMONBOOK_SHARE_URL": "https://git.example", "COMMONBOOK_SHARE_REPO": "acme/shared"}[name])
    monkeypatch.setattr(runmod, "list_repos", lambda _: [])
    cfg, out = tmp_path / "repos.yaml", tmp_path / "out"
    cfg.write_text(text)
    out.mkdir()
    row = {"repo": "git.example/acme/tools", "kind": "skill", "path": "skills/x"}
    (out / "git.example__acme__tools.jsonl").write_text(json.dumps(row) + "\n")
    (out / "state.json").write_text(json.dumps({"_version": runmod.INDEX_VERSION, "sources": {"git.example/acme/shared": "x"},
                                                "repos": {"git.example/acme/tools": "a", "git.example/acme/shared": "b"}}))
    before = {p.name: p.read_text() for p in out.iterdir()}
    with pytest.raises(ValueError, match=why):
        runmod.run(cfg, tmp_path / "cache", out)
    assert {p.name: p.read_text() for p in out.iterdir()} == before


def test_the_example_config_is_right(monkeypatch):
    monkeypatch.setenv("COMMONBOOK_SHARE_URL", "https://git.example")
    monkeypatch.setenv("COMMONBOOK_SHARE_REPO", "acme/shared")
    assert runmod.read_config(Path(__file__).parents[1] / "repos.example.yaml")[1] == runmod.Scope("git.example/acme/shared")


def test_index_cli_redacts_failures_and_crashes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MY_FORGE_CRED", "custom-forge-value-2")
    cfg = tmp_path / "repos.yaml"
    cfg.write_text("sources:\n  - type: gitea\n    url: https://git.example\n    owner: x\n    token_env: MY_FORGE_CRED\n"
                   "index_found: [skill, mcp]\n")

    def boom(_):
        raise RuntimeError("forge said: bad token custom-forge-value-2")

    monkeypatch.setattr(runmod, "list_repos", boom)
    assert runmod.main(["-c", str(cfg), "--cache", str(tmp_path / "c"), "--out", str(tmp_path / "o")]) == 1
    err = capsys.readouterr().err
    assert "custom-forge-value-2" not in err and "[redacted]" in err

    repo = forges.Repo("gitea", "x/y", "https://git.example/x/y.git", "main", "https://git.example/x/y")
    monkeypatch.setattr(runmod, "list_repos", lambda _: [repo])
    monkeypatch.setattr(runmod, "index_repo", lambda r, c, *a: (_ for _ in ()).throw(RuntimeError("auth custom-forge-value-2")))
    assert runmod.main(["-c", str(cfg), "--cache", str(tmp_path / "c"), "--out", str(tmp_path / "o")]) == 1
    out = capsys.readouterr().out
    assert "custom-forge-value-2" not in out and json.loads(out)["failed"] == ["git.example/x/y: auth [redacted]"]


# ---------- askpass: scheme, crafted prompts, IPv6 and underscore hosts ----------
import subprocess  # noqa: E402  # grouped with the askpass tests

from commonbook.sources import checkout as checkoutmod  # noqa: E402
from commonbook.sources.forges import Repo  # noqa: E402


def _ask(tmp_path, repo: Repo, prompt: str) -> subprocess.CompletedProcess:
    script = tmp_path / "askpass.sh"
    script.write_text(checkoutmod._ASKPASS)
    script.chmod(0o700)
    return subprocess.run([str(script), prompt], env=checkoutmod._env(repo, script), capture_output=True, text=True)


def _repo(clone: str, host: str) -> Repo:
    return Repo("gitea", "a/b", clone, "main", clone.removesuffix(".git"), token_env="CB_TEST_TOKEN", token_host=host)


def test_askpass_answers_only_the_clone_urls_scheme(tmp_path, monkeypatch):
    monkeypatch.setenv("CB_TEST_TOKEN", "tok-123456")
    https = _repo("https://git.example.com/a/b.git", "git.example.com")
    assert _ask(tmp_path, https, "Password for 'https://oauth2@git.example.com': ").stdout.strip() == "tok-123456"
    for prompt in ("Password for 'http://oauth2@git.example.com': ", "Username for 'http://git.example.com': "):
        r = _ask(tmp_path, https, prompt)  # a redirect to plain http on the same host: nothing
        assert r.returncode != 0 and "tok-123456" not in r.stdout
    plain = _repo("http://git.example.com/a/b.git", "git.example.com")  # only exists with allow_http: true
    assert _ask(tmp_path, plain, "Password for 'http://oauth2@git.example.com': ").stdout.strip() == "tok-123456"
    assert _ask(tmp_path, plain, "Password for 'https://oauth2@git.example.com': ").returncode != 0
    ssh = _repo("ssh://git.example.com/a/b.git", "git.example.com")
    assert checkoutmod._env(ssh, tmp_path / "x")["COMMONBOOK_GIT_TOKEN"] == ""


@pytest.mark.parametrize("prompt", [
    "Password for 'https://git.example.com'@127.0.0.1:9': ",  # user info that ends in the forge host (Fable e7)
    "Password for 'https://x@evil.example/y@git.example.com': ",  # a path (credential.useHttpPath) ending in it
    "Username for 'https://oauth2@git.example.com': ",  # a username prompt never carries a user
    "Password for 'https://oauth2@git.example.com' ",  # not git's prompt shape
    "Password for 'https://oauth2@git.example.com:443': ",  # another port is another host
    "Token please",
])
def test_askpass_refuses_crafted_prompts(tmp_path, monkeypatch, prompt):
    monkeypatch.setenv("CB_TEST_TOKEN", "tok-123456")
    r = _ask(tmp_path, _repo("https://git.example.com/a/b.git", "git.example.com"), prompt)
    assert r.returncode != 0 and "tok-123456" not in r.stdout and "oauth2" not in r.stdout


@pytest.mark.parametrize("clone, host, prompt_host", [
    ("https://[fd00::12]:3000/a/b.git", "[fd00::12]:3000", "[fd00::12]:3000"),
    ("https://[::1]/a/b.git", "[::1]", "[::1]"),
    ("https://git_lab.home.arpa/a/b.git", "git_lab.home.arpa", "git_lab.home.arpa"),
    ("https://GIT.Example.com:8443/a/b.git", "git.example.com:8443", "GIT.Example.com:8443"),
])
def test_askpass_accepts_ipv6_literals_and_underscore_hosts(tmp_path, monkeypatch, clone, host, prompt_host):
    monkeypatch.setenv("CB_TEST_TOKEN", "tok-123456")
    repo = _repo(clone, host)
    assert checkoutmod._env(repo, tmp_path / "x")["COMMONBOOK_GIT_TOKEN"] == "tok-123456"
    assert _ask(tmp_path, repo, f"Password for 'https://oauth2@{prompt_host}': ").stdout.strip() == "tok-123456"
    assert _ask(tmp_path, repo, f"Username for 'https://{prompt_host}': ").stdout.strip() == "oauth2"
    assert _ask(tmp_path, repo, "Password for 'https://oauth2@[fd00::13]:3000': ").returncode != 0


@pytest.mark.parametrize("host", ["git.example.com/x", "git example.com", "[fd00::12", "*", "a?b", "[*]", "[::1]x",
                                  "git.example.com:", "user@git.example.com"])
def test_token_host_that_is_not_a_plain_host_gets_no_token(tmp_path, monkeypatch, host):
    assert checkoutmod._HOST.match(host) is None
    monkeypatch.setenv("CB_TEST_TOKEN", "tok-123456")
    repo = _repo("https://git.example.com/a/b.git", host)
    assert checkoutmod._env(repo, tmp_path / "x")["COMMONBOOK_GIT_TOKEN"] == ""
