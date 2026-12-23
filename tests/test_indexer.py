# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from commonbook.indexer import codeowners, run as runmod
from commonbook.indexer.detect import detect
from commonbook.sources import checkout as checkoutmod
from commonbook.sources.forges import Repo


# ---------- CODEOWNERS ----------
def test_codeowners_last_match_wins_and_patterns():
    rules = codeowners.parse(
        """
# comment
*                @org/platform
*.py             @alice
/skills/         @org/ai-team
docs/**          @docs-team
skills/legacy/   # no owner on purpose
scripts/deploy.sh @bob @carol
"""
    )
    o = lambda p: codeowners.owners_for(rules, p)
    assert o("README.md") == ["@org/platform"]
    assert o("src/app.py") == ["@alice"]
    assert o("skills/pdf/SKILL.md") == ["@org/ai-team"]
    assert o("skills/pdf") == ["@org/ai-team"]  # a skill directory inside /skills/
    assert o("skills") == ["@org/platform"]  # "/skills/" covers what is inside, not the name itself
    assert o("skills/legacy/x.md") == []
    assert o("docs/a/b.md") == ["@docs-team"]
    assert o("scripts/deploy.sh") == ["@bob", "@carol"]
    assert o("other/scripts/deploy.sh") == ["@org/platform"]  # a pattern with a slash is anchored


def test_codeowners_location_order(tmp_path):
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/CODEOWNERS").write_text("* @first\n")
    (tmp_path / "CODEOWNERS").write_text("* @second\n")
    assert codeowners.owners_for(codeowners.load(tmp_path), "x") == ["@first"]


def test_codeowners_star_after_a_slash_is_one_level():
    o = lambda text, p: codeowners.owners_for(codeowners.parse(text), p)
    assert o("docs/* @a", "docs/getting-started.md") == ["@a"]
    assert o("docs/* @a", "docs/build-app/troubleshooting.md") == []  # both as GitHub documents them
    assert o("/skills/* @a", "skills/foo/") == [] and o("docs/** @a", "docs/x/y.md") == ["@a"]
    assert o("* @a", "docs/x/y.md") == ["@a"] and o("docs/*/ @a", "docs/x/y.md") == ["@a"]
    assert o("*.md\t@a\t# the writers", "x.md") == ["@a"]


def test_codeowners_places_and_syntax_per_forge(tmp_path):
    def owners(forge, path):
        return codeowners.owners_for(codeowners.load(tmp_path, forge), path)

    for place in ("docs", ".gitea", ".github"):
        (tmp_path / place).mkdir()
        (tmp_path / place / "CODEOWNERS").write_text(f"docs/.* @{place.strip('.')}\n")
    (tmp_path / "CODEOWNERS").write_text("docs/.* @top\n")
    assert owners("gitea", "docs/a/b.md") == ["@top"]  # the top comes first on Gitea, as an expression
    assert owners("github", "docs/.x") == ["@github"] and owners("github", "docs/a") == []  # .github/, as a glob
    (tmp_path / "CODEOWNERS").unlink()
    assert owners("gitea", "docs/a/b.md") == ["@docs"]
    (tmp_path / "docs/CODEOWNERS").unlink()
    assert owners("gitea", "docs/a/b.md") == ["@gitea"]
    (tmp_path / ".gitea/CODEOWNERS").unlink()
    assert owners("gitea", "docs/.x") == ["@github"] and owners("gitea", "docs/a") == []  # in its own forge's way


def test_gitea_codeowners_are_anchored_expressions_that_add_up():
    rules = codeowners.parse(
        "# comment\n"
        ".*\\\\.go @go-team # the reviewers\n"
        "/skills/.* @ai @bob\n"
        "skills/pdf/.* @alice @bob\n"
        "!docs/.* @code\n"
        "docs/no-owner\n"
        "[Section]\n"
        "with\\ space\\#1 @odd\n"
        "**/README.md @writers\n", gitea=True)
    o = lambda p: codeowners.owners_for(rules, p)
    assert o("src/main.go") == ["@code", "@go-team"]
    assert o("src/main_go") == ["@code"]  # \\. is a full stop, not any character
    assert o("skills/pdf/") == ["@code", "@alice", "@bob", "@ai"]  # every line that matches, the last one first
    assert o("docs/x.md") == [] and o("docs/a/README.md") == ["@writers"]
    assert o("with space#1") == ["@odd", "@code"]
    assert o("old/skills/x") == ["@code"]  # anchored at the start
    assert codeowners.owners_for(codeowners.parse("docs @a\n", gitea=True), "docs/x") == []  # and at the end


# ---------- detection ----------
def _w(root: Path, rel: str, text: str, mode: int | None = None):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    if mode:
        p.chmod(mode)


@pytest.fixture
def sample(tmp_path):
    _w(tmp_path, "README.md", "# Platform tools\n\nShared tooling for all teams.\n")
    _w(tmp_path, "skills/pdf-parse/SKILL.md", "---\nname: pdf-parse\ndescription: Extract tables from PDF invoices.\n---\n# PDF\nbody")
    _w(tmp_path, "skills/pdf-parse/README.md", "# not a separate doc\n\ntext\n")
    _w(tmp_path, "mcp/jira/package.json", json.dumps({"name": "jira-mcp", "version": "1.2.0", "description": "Jira over MCP", "dependencies": {"@modelcontextprotocol/sdk": "^1"}}))
    _w(tmp_path, "mcp/py/pyproject.toml", '[project]\nname = "netbox-mcp"\nversion = "0.3"\ndescription = "NetBox lookups"\ndependencies = ["mcp[cli]>=1.2", "httpx"]\n')
    _w(tmp_path, "web/package.json", json.dumps({"name": "site", "dependencies": {"react": "18"}}))
    _w(tmp_path, "scripts/backup.sh", "#!/bin/bash\n# Back up the Postgres volumes to S3.\n# Runs nightly.\nset -e\n")
    _w(tmp_path, "tools/rotate.py", '#!/usr/bin/env python3\n"""Rotate API tokens for service accounts."""\n')
    _w(tmp_path, "src/lib.py", "def f(): pass\n")
    _w(tmp_path, "src/run-me", "#!/bin/sh\n# executable outside a script dir\n", 0o755)
    _w(tmp_path, "docs/howto/deploy.md", "---\ntitle: x\n---\n# Deploying\n\nHow we deploy.\n")
    _w(tmp_path, "node_modules/x/SKILL.md", "---\nname: ignored\n---\n")
    return tmp_path


def test_detect_kinds(sample):
    arts = {(a.kind, a.path): a for a in detect(sample)}
    assert ("skill", "skills/pdf-parse") in arts
    s = arts[("skill", "skills/pdf-parse")]
    assert s.name == "pdf-parse" and s.summary == "Extract tables from PDF invoices."
    assert arts[("mcp", "mcp/jira")].version == "1.2.0"
    assert arts[("mcp", "mcp/py")].name == "netbox-mcp"
    assert arts[("tool", "scripts/backup.sh")].summary == "Back up the Postgres volumes to S3. Runs nightly."
    assert arts[("tool", "tools/rotate.py")].summary == "Rotate API tokens for service accounts."
    assert ("tool", "src/run-me") in arts
    assert arts[("doc", "docs/howto/deploy.md")].name == "Deploying"
    assert arts[("doc", "README.md")].summary == "Shared tooling for all teams."
    kinds = [k for k, _ in arts]
    assert ("doc", "skills/pdf-parse/README.md") not in arts
    assert not any(p.startswith("node_modules") for _, p in arts)
    assert not any(p == "web" for k, p in arts if k == "mcp")
    assert ("tool", "src/lib.py") not in arts
    assert kinds.count("skill") == 1


# ---------- what the index takes: approved items, and index_found ----------
SOURCES = "[{type: gitea, url: 'https://git.example', owner: acme}]"


SHARED = "git.example/acme/shared"


@pytest.fixture
def places(tmp_path, monkeypatch):
    """One Gitea source with acme/shared and acme/tools; places(found) runs the indexer with that index_found."""
    skill = "---\nname: x\ndescription: A skill.\n---\n"
    for repo in ("shared", "tools"):
        for path in ("skills/x/SKILL.md", "other/y/SKILL.md", "skills/x/deeper/z/SKILL.md"):
            _w(tmp_path / repo, path, skill)
        _w(tmp_path / repo, "mcps/jira/MCP.md", "---\nname: jira\ndescription: A server.\n---\n")
        _w(tmp_path / repo, "scripts/run.sh", "#!/bin/sh\n# Run it.\n", 0o755)
        _w(tmp_path / repo, "README.md", "# Readme\n\nText.\n")
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path / repo, check=True)
        _commit(tmp_path / repo, "2026-01-01")
    checked_out = []
    down = []

    def listed(sources):
        repos = []
        for name in ("shared", "tools"):
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path / name, capture_output=True, text=True, check=True)
            repos.append(Repo("gitea", f"acme/{name}", str(tmp_path / name), "main", f"https://git.example/acme/{name}",
                              head_sha=head.stdout.strip(), source=name))
        if down:
            raise runmod.SourcesFailed([r for r in repos if r.source not in down], {d: "no answer" for d in down})
        return repos

    checkout = runmod.checkout
    monkeypatch.setattr(runmod, "list_repos", listed)
    monkeypatch.setattr(runmod, "checkout", lambda repo, cache: checked_out.append(repo.full_name) or checkout(repo, cache))
    monkeypatch.setenv("COMMONBOOK_SHARE_URL", "https://GIT.example/")
    monkeypatch.setenv("COMMONBOOK_SHARE_REPO", "Acme/Shared")
    out = tmp_path / "out"

    def run(found=()):
        (tmp_path / "repos.yaml").write_text(f"sources: []\nindex_found: [{', '.join(found)}]\n".replace("[]", SOURCES, 1))
        checked_out.clear()
        stats = runmod.run(tmp_path / "repos.yaml", tmp_path / "cache", out)
        assert not [f for f in stats["failed"] if "could not list" not in f]
        return stats

    run.read, run.down, run.root, run.out = checked_out, down, tmp_path, out
    run.items = lambda: {(r["repo"].rpartition("/")[2], r["path"]) for f in out.glob("*.jsonl")
                         for r in map(json.loads, f.read_text().splitlines())}
    return run


APPROVED = {("shared", "skills/x"), ("shared", "mcps/jira")}


def test_only_the_approved_items_of_the_shared_repository_by_default(places):
    assert places()["notes"] == [] and places.items() == APPROVED
    state = json.loads((places.out / "state.json").read_text())
    assert state["found"] == [] and state["shared"] == SHARED


def test_no_other_repository_is_cloned_by_default(places):
    places()
    assert places.read == ["acme/shared"]


def test_index_found_adds_kinds_from_every_repository_and_reads_again_when_it_changes(places):
    places()
    places(["skill"])
    skills = {(repo, path) for repo in ("shared", "tools") for path in ("skills/x", "other/y", "skills/x/deeper/z")}
    assert places.items() == APPROVED | skills and len(places.read) == 2  # at the same commits
    assert places(["skill"])["unchanged"] == 2
    places(["skill", "mcp", "tool", "doc"])
    assert {p for _, p in places.items()} >= {"scripts/run.sh", "README.md"}
    places()
    assert places.items() == APPROVED


APPROVED = {("shared", "skills/x"), ("shared", "mcps/jira")}


@pytest.mark.parametrize("settings,found,why", [
    ({"COMMONBOOK_SHARE_URL": ""}, [], "COMMONBOOK_SHARE_URL is not set"),
    ({"COMMONBOOK_SHARE_REPO": ""}, ["skill", "mcp"], "COMMONBOOK_SHARE_REPO is not set"),
    ({"COMMONBOOK_SHARE_URL": "", "COMMONBOOK_SHARE_REPO": ""}, [], "are not set for the sync"),
    ({"COMMONBOOK_SHARE_URL": "", "COMMONBOOK_SHARE_REPO": ""}, ["doc"], "are not set for the sync"),
    ({"COMMONBOOK_SHARE_REPO": "acme/shraed"}, [], "acme/shraed is in none of the sources"),
    ({"COMMONBOOK_SHARE_REPO": "acme/shraed"}, ["doc"], "acme/shraed is in none of the sources"),
    ({"COMMONBOOK_SHARE_REPO": "none"}, [], "nothing to index")])
def test_a_wrong_or_missing_setting_fails_the_run_and_changes_nothing(places, monkeypatch, settings, found, why):
    places()
    before = {p.name: p.read_text() for p in places.out.iterdir()}
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=why):
        places(found)
    assert {p.name: p.read_text() for p in places.out.iterdir()} == before and places.items() == APPROVED
    assert (places.root / "cache" / SHARED).is_dir()


@pytest.mark.parametrize("down", [False, True])
def test_a_failing_upgrade_keeps_the_files_of_the_approved_items(places, monkeypatch, down):
    places()
    state = json.loads((places.out / "state.json").read_text())
    (places.out / "state.json").write_text(json.dumps({"_version": 5, "repos": state["repos"], "sources": state["sources"]}))
    if down:
        monkeypatch.setattr(runmod, "list_repos", lambda _: (_ for _ in ()).throw(ValueError("no answer")))
    else:
        monkeypatch.setenv("COMMONBOOK_SHARE_REPO", "acme/shraed")
    with pytest.raises(ValueError):
        places()
    assert places.items() == APPROVED


def test_another_address_of_the_forge_is_something_to_say(places, monkeypatch):
    places()
    monkeypatch.setenv("COMMONBOOK_SHARE_URL", "http://gitea:3000")
    with pytest.raises(ValueError, match="They have git.example/acme/shared. Is that the one.*COMMONBOOK_SHARE_WEB_URL"):
        places()
    assert places.items() == APPROVED
    monkeypatch.setenv("COMMONBOOK_SHARE_WEB_URL", "https://git.example")
    assert places()["unchanged"] == 1 and places.items() == APPROVED


def test_no_shared_repository_is_something_to_say(places, monkeypatch):
    places()
    monkeypatch.setenv("COMMONBOOK_SHARE_REPO", "None")
    monkeypatch.delenv("COMMONBOOK_SHARE_URL")
    places(["mcp"])
    assert places.items() == {("shared", "mcps/jira"), ("tools", "mcps/jira")}


@pytest.mark.parametrize("lost", [False, True])
def test_a_repository_of_the_same_name_on_another_forge_never_counts_as_approved(places, monkeypatch, lost):
    listed, here = runmod.list_repos, ["acme/shared", "acme/tools"]
    monkeypatch.setattr(runmod, "list_repos", lambda sources: [
        r if r.full_name == "acme/shared" else replace(r, full_name="acme/shared", web_url="https://other.example/acme/shared")
        for r in listed(sources) if r.full_name in here])
    places()
    before = {p.name: p.read_text() for p in places.out.iterdir()}
    assert set(before) == {"git.example__acme__shared.jsonl", "state.json"}
    here.remove("acme/shared")  # the forge in the settings does not list it any more
    if lost:
        before.pop("state.json")
        (places.out / "state.json").unlink()
    with pytest.raises(ValueError, match="git.example/acme/shared is in none of the sources"):
        places()
    assert {p.name: p.read_text() for p in places.out.iterdir()} == before


def test_an_index_file_that_commonbook_did_not_make_is_left_alone(places):
    places(["skill"])
    mine = {"train.jsonl": '{"text": "mine"}\n', "rows.jsonl": '{"repo": "git.example/acme/tools", "kind": "doc", "path": "x"}\n',
            "broken.jsonl": "{", "empty.jsonl": ""}
    for name, text in mine.items():
        (places.out / name).write_text(text)
    tools = places.out / "git.example__acme__tools.jsonl"
    tools.write_text("{")  # damaged, but state.json names it
    runs = [places(), places()]
    assert not tools.exists() and {name: (places.out / name).read_text() for name in mine} == mine
    assert not runs[1]["failed"]


def test_a_shared_repository_without_a_commit_is_no_mistake(places, monkeypatch):
    listed = runmod.list_repos
    monkeypatch.setattr(runmod, "list_repos", lambda sources: [replace(r, empty=r.full_name == "acme/shared") for r in listed(sources)])
    assert places()["indexed"] == 0 and places.items() == set()


def test_nothing_is_kept_of_a_repository_that_is_no_longer_read(places):
    cache = places.root / "cache"
    tools = "git.example/acme/tools"
    places(["skill"])
    assert (cache / tools).is_dir() and (cache / ".history" / tools).is_dir()
    outside = places.root / "outside"
    _w(outside, "name/file", "stays")
    (cache / "git.example" / "linked").symlink_to(outside)
    (cache / "git.example" / "acme" / "link").symlink_to(outside)
    for name in (".clone-old", ".clone-now"):
        shutil.copytree(cache / tools, cache / name / "repo")
    os.utime(cache / ".clone-old", (1, 1))
    (places.out / "state.json").unlink()  # nothing says any more what was read
    places.down.append("tools")
    places()
    assert not (cache / tools).exists() and not (cache / ".history" / tools).exists()
    assert (cache / SHARED).is_dir() and (cache / ".history" / SHARED).is_dir() and places.items() == APPROVED
    assert (outside / "name" / "file").read_text() == "stays"
    assert not (cache / ".clone-old").exists() and (cache / ".clone-now").exists()


def test_a_source_that_is_down_keeps_its_copies_and_only_what_is_still_taken(places):
    places(["skill", "doc"])
    places.down.append("tools")
    places(["doc"])
    assert (places.root / "cache" / "git.example/acme/tools").is_dir()
    assert places.items() == APPROVED | {("shared", "README.md"), ("tools", "README.md")}


def test_unapproved_items_leave_the_files_when_no_forge_answers(places, monkeypatch):
    places(["skill"])
    monkeypatch.setattr(runmod, "list_repos", lambda _: (_ for _ in ()).throw(OSError("no route to host")))
    with pytest.raises(OSError):
        places()
    assert places.items() == APPROVED
    assert not (places.root / "cache" / "git.example/acme/tools").exists()


def test_older_rows_with_a_secret_go_while_their_repository_fails(places, loaded, monkeypatch):
    places(["skill"])
    state = json.loads((places.out / "state.json").read_text())
    (places.out / "state.json").write_text(json.dumps({"_version": 6, "repos": state["repos"], "sources": state["sources"]}))
    loaded()
    tools = "git.example/acme/tools"
    loaded.memory.secret[tools] = {("skill", "other/y"): "access token"}
    monkeypatch.setattr(runmod, "index_repo", lambda *a: (_ for _ in ()).throw(RuntimeError("does not answer")))
    with pytest.raises(AssertionError):  # places() wants no failure
        places(["skill"])
    stats = loaded()
    assert loaded.paths(tools) == {"skills/x", "skills/x/deeper/z"}
    assert f"{tools}: other/y is removed, it holds a secret: access token" in stats["stale"]


@pytest.mark.parametrize("value", ["skill", "true", "[script]", "[skill, 3]", "{skill: true}", "[[skill]]"])
def test_an_index_found_that_is_no_list_of_kinds_is_refused(tmp_path, value):
    (tmp_path / "repos.yaml").write_text(f"sources: {SOURCES}\nindex_found: {value}\n")
    with pytest.raises(ValueError, match="index_found"):
        runmod.read_config(tmp_path / "repos.yaml")


def test_the_database_keeps_only_what_the_scope_takes(places, loaded):
    places(["skill", "doc"])
    loaded()
    assert loaded.paths("git.example/acme/tools") == {"skills/x", "other/y", "skills/x/deeper/z", "README.md"}
    places.down.append("tools")  # its rows would stay while the source is down
    places()
    loaded()
    assert loaded.paths("git.example/acme/tools") == set() and loaded.paths(SHARED) == {"skills/x", "mcps/jira"}
    places.down.clear()
    places(["doc"])  # at the same commit
    loaded()
    assert loaded.paths("git.example/acme/tools") == {"README.md"}


def test_the_upgrade_removes_what_nobody_approved(places, loaded):
    places(["skill", "mcp", "tool", "doc"])
    state = json.loads((places.out / "state.json").read_text())
    old = {"_version": 5, "repos": state["repos"], "sources": state["sources"]}
    (places.out / "state.json").write_text(json.dumps(old))
    loaded()
    assert "README.md" in loaded.paths("git.example/acme/tools")
    places.down.append("tools")
    places()
    loaded()
    assert loaded.paths("git.example/acme/tools") == set() and loaded.paths(SHARED) == {"skills/x", "mcps/jira"}


# ---------- secrets ----------
KEY = "AKIA" + "ABCDEFGHIJKLMNOP"


def test_an_item_with_a_secret_is_not_indexed_and_the_log_says_where(places):
    tools = places.root / "tools"
    _w(tools, "skills/x/SKILL.md", f"---\nname: x\ndescription: A skill.\n---\n{'text ' * 2000}\nuse {KEY}\n")
    _w(tools, "other/y/SKILL.md", "---\nname: y\ndescription: Asks 10.1.2.3 and mail@acme.test.\n---\nOn 10.1.2.4.\n")
    _commit(tools, "2026-02-01")
    stats = places(["skill"])
    line = "git.example/acme/tools: skills/x is not indexed, it holds a secret: skills/x/SKILL.md line 6: access token"
    assert stats["refused"] == [line] and not stats["failed"]
    assert [n for n in stats["notes"] if n.startswith("git.example/acme/tools: 2 lines of indexed items hold a private detail")]
    assert ("tools", "skills/x") not in places.items() and ("tools", "other/y") in places.items()
    assert KEY not in json.dumps(stats) + "".join(p.read_text() for p in places.out.iterdir())
    again = places(["skill"])
    assert again["unchanged"] == 2 and again["refused"] == [line]  # every run says it, until the file is right
    _w(tools, "skills/x/SKILL.md", "---\nname: x\ndescription: A skill.\n---\n")
    _commit(tools, "2026-03-01")
    assert places(["skill"])["refused"] == [] and ("tools", "skills/x") in places.items()


@pytest.mark.parametrize("files,where", [
    ({"mcp/j/package.json": json.dumps({"name": "j", "description": f"use {KEY}", "dependencies": {"fastmcp": "1"}}, indent=1)},
     "mcp/j/package.json line 3"),
    ({"mcp/j/package.json": json.dumps({"name": "j", "dependencies": {"fastmcp": "1"}}), "mcp/j/README.md": f"# J\n\n{KEY}\n"},
     "mcp/j/README.md line 3"),
    ({"mcp/j/MCP.md": f"---\nname: j\ndescription: A server.\n---\n{KEY}\n"}, "mcp/j/MCP.md line 5"),
    ({"scripts/a.sh": f"#!/bin/sh\n# Does it.\nexport KEY={KEY}\n"}, "scripts/a.sh line 3"),
    # hidden in the file, whole in what would be stored: an escape, an invisible character
    ({"mcp/j/package.json": json.dumps({"name": "j", "description": KEY, "dependencies": {"fastmcp": "1"}}).replace("AKIA", "\\u0041KIA")},
     "mcp/j/package.json (summary)"),
    ({"skills/s/SKILL.md": f"---\nname: s\ndescription: A skill.\n---\n{KEY[:9]}\u200b{KEY[9:]}\n"}, "skills/s/SKILL.md line 5"),
    ({f"skills/{KEY}/SKILL.md": "---\nname: s\ndescription: A skill.\n---\n"}, "skills/***/SKILL.md (path)")])
def test_secrets_are_found_in_everything_that_would_be_stored(tmp_path, files, where):
    for path, text in files.items():
        _w(tmp_path / "r", path, text)
    repo = Repo("gitea", "acme/tools", "", "main", "https://git.example/acme/tools")
    refused: list[str] = []
    items, rows = runmod.read_tree(repo, tmp_path / "r", "a" * 40, runmod.Deadline(None), refused=refused)
    assert items == rows == [] and len(refused) == 1 and f"{where}: access token" in refused[0] and KEY not in refused[0]


# ---------- frontmatter that cannot be read ----------
BROKEN = "---\nname: tickets\ndescription: Reads tickets in the service desk: search, open\n---\n"


def test_frontmatter_that_cannot_be_read_is_reported_until_it_is_repaired(places):
    shared = places.root / "shared"
    _w(shared, "skills/tickets/SKILL.md", BROKEN + "# Tickets\n\nHow to use the service desk.\n")
    _w(shared, "mcps/jira/MCP.md", BROKEN)
    _w(places.root / "tools", "skills/x/SKILL.md", BROKEN)  # not something the index takes: nothing to say about it
    _commit(shared, "2026-02-01")
    _commit(places.root / "tools", "2026-02-01")
    stats = places()
    lines = [f"{SHARED}: mcps/jira/MCP.md line 3: the frontmatter cannot be read, so it is not indexed as an MCP server",
             f"{SHARED}: skills/tickets/SKILL.md line 3: the frontmatter cannot be read, so the skill is indexed under "
             "the name of its folder, without its own name and description"]
    assert sorted(stats["unreadable"]) == lines and stats["refused"] == [] == stats["failed"]
    assert places.items() == {("shared", "skills/x"), ("shared", "skills/tickets")}
    again = places()
    assert again["unchanged"] == 1 and sorted(again["unreadable"]) == lines  # the repository did not change
    _w(shared, "skills/tickets/SKILL.md", BROKEN.replace("desk: search", "desk, search"))
    _commit(shared, "2026-03-01")
    assert places()["unreadable"] == lines[:1]
    _w(shared, "mcps/jira/MCP.md", "---\nname: jira\ndescription: A server.\n---\n")
    _commit(shared, "2026-04-01")
    assert places()["unreadable"] == [] and ("shared", "mcps/jira") in places.items()
    assert "unreadable" not in json.loads((places.out / "state.json").read_text())


def test_a_shared_mcp_md_without_a_name_is_reported_and_one_in_another_repository_is_a_document(places):
    for repo in ("shared", "tools"):
        _w(places.root / repo, "mcps/jira/MCP.md", "# Jira\n\nNo frontmatter.\n")
        _commit(places.root / repo, "2026-02-01")
    line = (f"{SHARED}: mcps/jira is not indexed: its MCP.md has no frontmatter with both a name and a "
            "description")
    assert places(["skill", "mcp"])["unreadable"] == [line] == places(["skill", "mcp"])["unreadable"]
    _w(places.root / "shared", "mcps/jira/MCP.md", "---\nname: jira\ndescription: A server.\n---\n")
    _commit(places.root / "shared", "2026-03-01")
    assert places(["skill", "mcp"])["unreadable"] == [] and ("shared", "mcps/jira") in places.items()


GOOD = "---\nname: n\ndescription: Does it.\n---\n"
NO_FIELDS = "its MCP.md has no frontmatter with both a name and a description"


@pytest.mark.parametrize("files,line", [
    ({"skills/a/skill.md": GOOD}, "skills/a is not indexed: its skill.md must be called SKILL.md, with exactly these capitals"),
    ({"mcps/a/mcp.md": GOOD}, "mcps/a is not indexed: its mcp.md must be called MCP.md, with exactly these capitals"),
    ({"mcps/a/Mcp.md": GOOD}, "mcps/a is not indexed: its Mcp.md must be called MCP.md, with exactly these capitals"),
    ({"skills/team/one/SKILL.md": GOOD},
     "skills/team is not indexed: it has no SKILL.md; skills/team/one/SKILL.md must be skills/one/SKILL.md"),
    ({"skills/team/one/skill.md": GOOD, "skills/team/two/MCP.md": GOOD},
     "skills/team is not indexed: it has no SKILL.md; skills/team/one/skill.md must be skills/one/SKILL.md; "
     "skills/team/two/MCP.md must be mcps/two/MCP.md"),
    ({f"skills/team/s{n}/SKILL.md": GOOD for n in range(7)}, "skills/team is not indexed: it has no SKILL.md; " + "; ".join(
        f"skills/team/s{n}/SKILL.md must be skills/s{n}/SKILL.md" for n in range(5)) + "; 2 more like that"),
    ({"skills/a/MCP.md": GOOD}, "skills/a is not indexed: it has no SKILL.md; skills/a/MCP.md must be mcps/a/MCP.md"),
    ({"skills/team/one/SKILL.md": BROKEN},  # its frontmatter is no reason here, so it must not silence this one
     "skills/team is not indexed: it has no SKILL.md; skills/team/one/SKILL.md must be skills/one/SKILL.md"),
    ({"mcps/both/MCP.md": "# Text\n", "mcps/both/examples/SKILL.md": GOOD}, f"mcps/both is not indexed: {NO_FIELDS}"),
    ({"skills/my tools/notes.md": "x"}, "skills/my tools is not indexed: it has no SKILL.md"),
    ({"skills/.old/SKILL.md": GOOD}, "skills/.old is not indexed: a folder with this name is never read"),
    ({"skills/linked": "../tools/a", "tools/a/SKILL.md": GOOD},
     "skills/linked is not indexed: it is a symbolic link, and those are not followed"),
    ({f"skills/{KEY}/skill.md": GOOD},
     "skills/*** is not indexed: its skill.md must be called SKILL.md, with exactly these capitals"),
    ({"skills/linked": "../README.md", "README.md": "# R\n"}, None),
    ({"skills/README.md": "# R\n", "mcps/notes.txt": "x"}, None),
    ({"skills/a/SKILL.md": GOOD, "skills/a/examples/SKILL.md": GOOD, "skills/a/skill.md": "x"}, None),
    ({"skills/my  tools/SKILL.md": GOOD, "skills/.claude/SKILL.md": GOOD, "other/x/skill.md": GOOD}, None)])
def test_every_folder_of_the_shared_repository_without_an_item_has_a_line(tmp_path, files, line):
    for path, text in files.items():
        _w(tmp_path / "r", path, text)
    repo, lines = Repo("gitea", "acme/shared", "", "main", "https://git.example/acme/shared"), []
    runmod.read_tree(repo, tmp_path / "r", "a" * 40, runmod.Deadline(None), frozenset({"skills/linked"}), scope=runmod.Scope(SHARED),
                     unreadable=lines)
    assert lines == [f"{SHARED}: {line}"] * (line is not None)
    lines.clear()
    other = Repo("gitea", "acme/tools", "", "main", "https://git.example/acme/tools")
    runmod.read_tree(other, tmp_path / "r", "a" * 40, runmod.Deadline(None), scope=runmod.Scope(SHARED, ("mcp",)), unreadable=lines)
    assert lines == []


def test_a_folder_of_indexed_skills_has_no_line_and_a_submodule_has_one(tmp_path):
    _w(tmp_path, "skills/team/one/SKILL.md", GOOD)
    _w(tmp_path, "mcps/both/MCP.md", "# Text\n")
    _w(tmp_path, "mcps/both/examples/SKILL.md", GOOD)
    (tmp_path / "skills/module").mkdir()  # what a checkout has for a submodule
    repo, lines = Repo("gitea", "acme/shared", "", "main", "https://git.example/acme/shared"), []
    _, rows = runmod.read_tree(repo, tmp_path, "a" * 40, runmod.Deadline(None), scope=runmod.Scope(SHARED, ("skill",)), unreadable=lines)
    assert {r["path"] for r in rows} == {"skills/team/one", "mcps/both/examples"}
    assert lines == [f"{SHARED}: skills/module is not indexed: it is a git submodule, and those are not read",
                     f"{SHARED}: mcps/both is not indexed: {NO_FIELDS}"]


@pytest.mark.parametrize("start,line", [("\n", 2), (" ", 1), ("\r\n\r\n", 3), ("\t\n  ", 2), ("\u200b", 1), ("-\u200b", None)])
def test_frontmatter_that_does_not_start_the_file_is_reported_and_not_shown(tmp_path, start, line):
    for path in ("skills/s/SKILL.md", "mcps/m/MCP.md"):
        text = GOOD[1:] if line is None else GOOD
        (tmp_path / path).parent.mkdir(parents=True)
        (tmp_path / path).write_bytes((start + text + "# T\n\nThe body.\n").encode())
    unreadable = []
    [skill] = detect(tmp_path, unreadable=unreadable)
    assert (skill.name, skill.summary) == ("s", "The body.")
    assert [(u.file, u.line) for u in unreadable] == [("skills/s/SKILL.md", line or 1), ("mcps/m/MCP.md", line or 1)]


@pytest.mark.parametrize("text", ["\n---\n\n# Title\n\nJust text.\n", "\n# Title\n\nJust text.\n\n---\nname: prose\n",
                                  "\n---\n# Title\n---\nJust text.\n\nname: prose\n"])
def test_a_rule_line_in_an_ordinary_document_is_not_reported(tmp_path, text):
    _w(tmp_path, "skills/s/SKILL.md", text)
    _w(tmp_path, "notes/MCP.md", text)
    unreadable = []
    assert [(a.kind, a.summary) for a in detect(tmp_path, unreadable=unreadable)] == [("skill", "Just text.")]
    assert unreadable == []


def test_an_index_from_before_the_report_gets_it_and_the_right_summary_at_the_same_commit(places, loaded):
    shared = places.root / "shared"
    _w(shared, "skills/x/SKILL.md", BROKEN)
    _commit(shared, "2026-02-01")
    places()
    file, state_file = places.out / runmod.index_file(SHARED), places.out / "state.json"
    rows = [json.loads(line) for line in file.read_text().splitlines()]
    for row in rows:
        row["summary"] = "name: tickets description: Reads tickets" if row["kind"] == "skill" else row["summary"]
    file.write_text("".join(json.dumps(row) + "\n" for row in rows))  # as version 8 wrote it
    state = json.loads(state_file.read_text())
    del state["unreadable"]
    state_file.write_text(json.dumps(state | {"_version": 8}))
    loaded()
    assert loaded.memory.items[SHARED][("skill", "skills/x")] == ("x", "name: tickets description: Reads tickets")
    assert len(places()["unreadable"]) == 1
    loaded()
    assert loaded.memory.items[SHARED][("skill", "skills/x")] == ("x", "")


@pytest.mark.parametrize("text,line,summary", [
    (BROKEN + "# T\n\nThe first paragraph.\n", 3, "The first paragraph."),
    (BROKEN.replace("\n", "\r\n") + "The first paragraph.\r\n", 3, "The first paragraph."),
    ("\ufeff" + BROKEN, 3, ""),
    ("---\nname: t\ndescription: never closed\n", None, ""),
    ("---\nname: t: x\n--- description: no closing line\nmore: raw\n---\nBody.\n", 2, ""),
    ("---\n- a\n- list\n---\nBody.\n", None, "Body."),
    ("---\nname: t\nx: " + "y" * 70_000 + "\n---\nBody.\n", None, ""),
    ("# T\n\n" + "y" * 600_000, None, "")])  # too large to read at all
def test_a_skill_with_unreadable_frontmatter_never_shows_it(tmp_path, text, line, summary):
    (tmp_path / "skills/t-folder").mkdir(parents=True)
    (tmp_path / "skills/t-folder/SKILL.md").write_bytes(text.encode())
    unreadable = []
    [skill] = [a for a in detect(tmp_path, unreadable=unreadable) if a.kind == "skill"]
    assert (skill.name, skill.summary) == ("t-folder", summary)
    assert [(u.kind, u.path, u.file, u.line) for u in unreadable] == [("skill", "skills/t-folder", "skills/t-folder/SKILL.md", line)]


@pytest.mark.parametrize("text,reported", [
    ("# What MCP is\n\nname: this is prose.\n", False),
    ("---\n\n# What MCP is\n\nA line above the title.\n", False),
    ("---\nA note between lines.\n---\nText.\n", False),
    ("---\ntitle: Notes\n---\nText.\n", False),
    ("---\nname: t\ndescription: never closed\n", True),
    ('---\n{"name": "t", "description": "a}\n---\n', True),
    (BROKEN, True)])
def test_only_an_mcp_md_that_sets_a_name_or_description_is_reported(tmp_path, text, reported):
    _w(tmp_path, "notes/MCP.md", text)
    unreadable = []
    assert not detect(tmp_path, unreadable=unreadable) and [u.file for u in unreadable] == ["notes/MCP.md"] * reported


def test_a_skill_without_any_frontmatter_is_not_reported(tmp_path):
    _w(tmp_path, "skills/plain/SKILL.md", "# Plain\n\nJust text.\n")
    unreadable = []
    assert [a.summary for a in detect(tmp_path, unreadable=unreadable)] == ["Just text."] and unreadable == []


def test_the_report_holds_no_content_and_no_secret(tmp_path):
    _w(tmp_path / "r", f"skills/{KEY}/SKILL.md", BROKEN)
    _w(tmp_path / "r", "skills/s/SKILL.md", BROKEN + f"{KEY}\n")
    repo = Repo("gitea", "acme/tools", "", "main", "https://git.example/acme/tools")
    lines: list[str] = []
    runmod.read_tree(repo, tmp_path / "r", "a" * 40, runmod.Deadline(None), unreadable=lines)
    assert len(lines) == 2 and all("not indexed, because it holds a secret" in line for line in lines)
    assert KEY not in "".join(lines) and "service desk" not in "".join(lines)


def test_files_inside_a_skill_folder_belong_to_the_skill(tmp_path):
    _w(tmp_path, "skills/garden/SKILL.md", "---\nname: garden\ndescription: Water the garden.\n---\n# Garden\n")
    _w(tmp_path, "skills/garden/scripts/run.sh", "#!/bin/sh\n# Water every bed.\n")
    _w(tmp_path, "skills/garden/run-me", "#!/bin/sh\n# Executable at the top of the skill.\n", 0o755)
    _w(tmp_path, "skills/garden/docs/beds.md", "# Beds\n\nWhich bed gets what.\n")
    _w(tmp_path, "skills/garden/lib/deep/tools/x.py", "#!/usr/bin/env python3\n\"\"\"Deep in the skill.\"\"\"\n")
    _w(tmp_path, "skills/garden/lib/README.md", "# Lib\n\nA readme below the top.\n")
    _w(tmp_path, "skills/garden-tools/scripts/other.sh", "#!/bin/sh\n# Not in the skill: a sibling folder.\n")
    _w(tmp_path, "skills/README.md", "# Skills\n\nThe folder above the skills.\n")
    _w(tmp_path, "scripts/backup.sh", "#!/bin/sh\n# Back up.\n")
    _w(tmp_path, "docs/guide.md", "# Guide\n\nA document outside any skill.\n")
    arts = {(a.kind, a.path) for a in detect(tmp_path)}
    assert arts == {("skill", "skills/garden"), ("tool", "skills/garden-tools/scripts/other.sh"),
                    ("doc", "skills/README.md"), ("tool", "scripts/backup.sh"), ("doc", "docs/guide.md")}


def test_a_nested_skill_or_mcp_server_inside_a_skill_folder_is_still_its_own_entry(tmp_path):
    _w(tmp_path, "skills/garden/SKILL.md", "---\nname: garden\ndescription: Water the garden.\n---\n")
    _w(tmp_path, "skills/garden/sub/SKILL.md", "---\nname: sub\ndescription: A skill in a skill.\n---\n")
    _w(tmp_path, "skills/garden/sub/scripts/x.sh", "#!/bin/sh\n# Part of sub.\n")
    _w(tmp_path, "skills/garden/server/package.json", json.dumps(
        {"name": "garden-mcp", "description": "Garden over MCP", "dependencies": {"@modelcontextprotocol/sdk": "1"}}))
    arts = {(a.kind, a.path) for a in detect(tmp_path)}
    assert arts == {("skill", "skills/garden"), ("skill", "skills/garden/sub"), ("mcp", "skills/garden/server")}


def test_a_skill_at_the_top_of_a_repository_does_not_swallow_the_repository(tmp_path):
    _w(tmp_path, "SKILL.md", "---\nname: whole\ndescription: The repository is one skill.\n---\n")
    _w(tmp_path, "README.md", "# Whole\n\nAbout the skill.\n")
    _w(tmp_path, "scripts/run.sh", "#!/bin/sh\n# A script of the repository.\n")
    _w(tmp_path, "docs/x.md", "# X\n\nA document of the repository.\n")
    _w(tmp_path, "skills/inner/SKILL.md", "---\nname: inner\ndescription: A skill below the top.\n---\n")
    _w(tmp_path, "skills/inner/scripts/go.sh", "#!/bin/sh\n# Part of inner.\n")
    assert {(a.kind, a.path) for a in detect(tmp_path)} == {
        ("skill", "."), ("tool", "scripts/run.sh"), ("doc", "docs/x.md"), ("skill", "skills/inner")}


def test_a_folder_hides_its_files_exactly_when_its_skill_md_is_a_skill_entry(tmp_path):
    # The indexer makes a skill of every regular file named SKILL.md it walks, frontmatter or not (_skill): a
    # template docs/SKILL.md is a skill entry, so docs/ is a skill folder. One it does not walk or a symlink is not.
    _w(tmp_path, "docs/SKILL.md", "# Template\n\nCopy this file to start a skill.\n")
    _w(tmp_path, "docs/guide.md", "# Guide\n\nPart of the docs/ skill now.\n")
    _w(tmp_path, "node_modules/x/SKILL.md", "---\nname: ignored\n---\n")
    _w(tmp_path, "node_modules/x/docs/y.md", "# Y\n\nNever walked.\n")
    _w(tmp_path, "guides/docs/z.md", "# Z\n\nA document.\n")
    (tmp_path / "guides" / "docs" / "SKILL.md").symlink_to(tmp_path / "docs" / "SKILL.md")
    arts = {(a.kind, a.path) for a in detect(tmp_path)}
    assert arts == {("skill", "docs"), ("doc", "guides/docs/z.md")}


def test_files_inside_an_mcp_server_folder_stay_entries_of_their_own(tmp_path):
    _w(tmp_path, "mcp/jira/package.json", json.dumps(
        {"name": "jira-mcp", "description": "Jira over MCP", "dependencies": {"@modelcontextprotocol/sdk": "1"}}))
    _w(tmp_path, "mcp/jira/README.md", "# Jira\n\nPart of the server.\n")
    _w(tmp_path, "mcp/jira/scripts/release.sh", "#!/bin/sh\n# Release the server.\n")
    _w(tmp_path, "mcp/jira/docs/setup.md", "# Setup\n\nHow to set it up.\n")
    assert {(a.kind, a.path) for a in detect(tmp_path)} == {
        ("mcp", "mcp/jira"), ("tool", "mcp/jira/scripts/release.sh"), ("doc", "mcp/jira/docs/setup.md")}


def test_a_skill_or_server_named_like_a_skipped_folder_is_found(tmp_path):
    for name in ("build", "dist", "vendor", "venv", "node_modules"):
        _w(tmp_path, f"skills/{name}/SKILL.md", f"---\nname: {name}\ndescription: A skill.\n---\n")
        _w(tmp_path, f"mcps/{name}/MCP.md", f"---\nname: {name}\ndescription: A server.\n---\n")
        _w(tmp_path, f"{name}/skills/x/SKILL.md", "---\nname: built\n---\n")  # what these folders are skipped for
        _w(tmp_path, f"skills/tool/{name}/SKILL.md", "---\nname: built\n---\n")
    _w(tmp_path, "skills/__pycache__/x.py", "")
    _w(tmp_path, "skills/site-packages/scripts/x.sh", "#!/bin/sh\n# No SKILL.md here.\n")
    assert {a.path for a in detect(tmp_path)} == {
        f"{top}/{name}" for top in ("skills", "mcps") for name in ("build", "dist", "vendor", "venv")}


@pytest.mark.parametrize("dependency,found", [
    ("mcp", True), ("mcp ; python_version >= '3.10'", True), ("mcp;python_version>'3'", True), ("mcp (>=1.2,<2)", True),
    ("mcp @ git+https://git.example/mcp.git", True), ("mcp[cli]@git+https://git.example/mcp.git", True),
    ("mcp[cli] (>=1.2)", True), ("fastmcp~=2.0", True), ("mcpx", False), ("mcp-proxy>=1", False), ("mcp.x", False)])
def test_every_way_to_name_the_python_sdk(tmp_path, dependency, found):
    _w(tmp_path, "server/pyproject.toml", f'[project]\nname = "x"\ndependencies = [{json.dumps(dependency)}]\n')
    assert [a.kind for a in detect(tmp_path)] == (["mcp"] if found else [])


@pytest.mark.parametrize("package,found", [("@modelcontextprotocol/server", True), ("@modelcontextprotocol/sdk", True),
                                           ("@modelcontextprotocol/client", False)])
def test_the_typescript_sdk_packages(tmp_path, package, found):
    _w(tmp_path, "server/package.json", json.dumps({"name": "x", "dependencies": {package: "^2"}}))
    assert [a.kind for a in detect(tmp_path)] == (["mcp"] if found else [])


def test_a_byte_order_mark_hides_nothing(tmp_path):
    _w(tmp_path, "skills/a/SKILL.md", "\ufeff---\nname: Garden\ndescription: Water the garden.\n---\n")
    _w(tmp_path, "server/package.json", "\ufeff" + json.dumps({"name": "x", "dependencies": {"fastmcp": "1"}}))
    _w(tmp_path, "docs/a.md", "\ufeff# Title\n\nText.\n")
    assert {(a.kind, a.name) for a in detect(tmp_path)} == {("skill", "Garden"), ("mcp", "x"), ("doc", "Title")}


# ---------- incremental run against a local git repository ----------
def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _first_commit(root):
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")


@pytest.mark.parametrize("forge,rule", [("github", "/skills/foo/ @team"), ("gitea", "/skills/foo/ @team"),
                                        ("gitea", "skills/foo/.* @team")])
def test_a_codeowners_rule_for_its_folder_owns_the_skill(tmp_path, forge, rule):
    origin = tmp_path / "origin"
    _w(origin, "skills/foo/SKILL.md", "---\nname: foo\ndescription: A skill.\n---\n")
    _w(origin, "skills/bar/SKILL.md", "---\nname: bar\ndescription: A skill.\n---\n")
    _w(origin, "CODEOWNERS", rule + "\n")
    _first_commit(origin)
    repo = Repo(forge, "acme/tools", f"file://{origin}", "main", "https://git.example/acme/tools")
    rows, _ = runmod.index_repo(repo, tmp_path / "cache")
    assert {r["name"]: r["owners"] for r in rows} == {"foo": ["@team"], "bar": ["acme"]}


def test_the_link_of_an_entry_is_escaped(tmp_path):
    origin = tmp_path / "origin"
    _w(origin, "docs/what? 100% #1.md", "# What\n\nText.\n")
    _first_commit(origin)
    repo = Repo("github", "acme/tools", f"file://{origin}", "main", "https://github.com/acme/tools")
    (row,) = runmod.index_repo(repo, tmp_path / "cache")[0]
    assert row["path"] == "docs/what? 100% #1.md"
    assert row["web_url"] == "https://github.com/acme/tools/tree/main/docs/what%3F%20100%25%20%231.md"


# ---------- a source that fails, and a damaged state.json ----------
@pytest.fixture
def two_sources(tmp_path, monkeypatch):
    """run(down=...) indexes one repository of each of two sources; the sources in `down` do not answer."""
    from commonbook.sources import forges
    repos = {}
    for owner in ("alpha", "beta"):
        origin = tmp_path / owner
        _w(origin, "skills/x/SKILL.md", f"---\nname: {owner}\ndescription: A skill.\n---\n")
        _first_commit(origin)
        repos[owner] = Repo("gitea", f"{owner}/tools", f"file://{origin}", "main", f"https://git.example/{owner}/tools")
    cfg = tmp_path / "repos.yaml"
    cfg.write_text("".join(f"{'sources:' if o == 'alpha' else ''}\n  - {{type: gitea, url: 'https://git.example', owner: {o}}}"
                           for o in repos) + "\nindex_found: [skill, mcp]\n")

    def run(down=(), gone=(), **kw):
        def gitea(src):
            if src["owner"] in down:
                raise OSError("no route to host")
            return [] if src["owner"] in gone else [repos[src["owner"]]]

        monkeypatch.setattr(forges, "gitea", gitea)
        return runmod.run(cfg, tmp_path / "cache", tmp_path / "out", **kw)

    run.state = tmp_path / "out" / "state.json"
    return run


def test_a_source_that_fails_stops_no_other_and_removes_nothing(two_sources):
    assert two_sources()["indexed"] == 2
    keys = {"git.example/alpha/tools", "git.example/beta/tools"}
    for _ in range(2):  # and it stays so while the source is down
        stats = two_sources(down=["alpha"], force=True)
        assert stats["indexed"] == 1 and set(json.loads(two_sources.state.read_text())["repos"]) == keys
        assert len(stats["failed"]) == 1 and "gitea git.example alpha: could not list" in stats["failed"][0]
        assert (two_sources.state.parent / "git.example__alpha__tools.jsonl").exists()
    two_sources(down=["alpha"], gone=["beta"])  # what a source that answers no longer lists does go
    assert set(json.loads(two_sources.state.read_text())["repos"]) == {"git.example/alpha/tools"}
    two_sources(gone=["alpha"])
    assert set(json.loads(two_sources.state.read_text())["repos"]) == {"git.example/beta/tools"}


def test_no_source_at_all_fails_the_run_and_changes_nothing(two_sources):
    two_sources()
    before = two_sources.state.read_text()
    with pytest.raises(OSError, match="no route to host"):
        two_sources(down=["alpha", "beta"])
    assert two_sources.state.read_text() == before


def test_rows_of_an_older_version_stay_while_their_source_is_down(two_sources):
    two_sources()
    state = json.loads(two_sources.state.read_text())
    two_sources.state.write_text(json.dumps(state | {"_version": runmod.INDEX_VERSION - 1}))
    assert two_sources(down=["alpha"])["kept"] == ["git.example/alpha/tools"]
    assert two_sources(down=["alpha"])["kept"] == ["git.example/alpha/tools"]
    stats = two_sources()
    assert stats["kept"] == [] and stats["indexed"] == 2


@pytest.mark.parametrize("content", ["", '{"_version": 5, "repos": {"a', "[]", "null", '{"_version": 5, "repos": []}', "\x00\xff"])
def test_a_damaged_state_file_costs_one_full_run(two_sources, content):
    two_sources()
    two_sources.state.write_text(content, encoding="latin-1")
    stats = two_sources()
    assert stats["indexed"] == 2 and not stats["failed"]
    assert len(json.loads(two_sources.state.read_text())["repos"]) == 2
    assert [p.name for p in two_sources.state.parent.iterdir() if p.name.endswith(".new")] == []


ALPHA, BETA, GONE = "git.example/alpha/tools", "git.example/beta/tools", "git.example/beta/gone"


@pytest.fixture
def loaded(two_sources):
    """load() runs the loop of Store.sync on the index of two_sources, with a dict (load.have) for the database."""
    from contextlib import nullcontext

    store = pytest.importorskip("commonbook.db.store")

    class Memory(store.Store):
        def __init__(self):
            self.have, self.items, self.secret = {}, {}, {}
            connection = type("C", (), {"execute": lambda *a: self, "fetchone": lambda *a: (True,)})()
            connection.execute = lambda *a: connection
            self.pool = type("P", (), {"connection": lambda _: nullcontext(connection)})()

        def loaded_versions(self):
            return dict(self.have)

        def loaded_items(self):
            return {key: dict(items) for key, items in self.items.items()}

        def _secret_items(self, repo):
            return dict(self.secret.get(repo, {}))

        def drop_items(self, repo, items):
            self.items[repo] = {k: v for k, v in self.items[repo].items() if k not in items}

        def replace_repo(self, key, sha, rows, index_version=None, initial=False):
            self.have[key] = (sha, index_version)
            self.items[key] = store._items(rows)

        def drop_repo(self, key):
            del self.have[key]
            self.items.pop(key, None)

        def prune(self):
            return {"failed": []}

    memory = Memory()

    def load():
        return memory.sync(two_sources.state.parent)

    load.have, load.memory = memory.have, memory
    load.paths = lambda key: {path for _, path in memory.items.get(key, {})}
    return load


@pytest.mark.parametrize("lose", [lambda state: state.unlink(), lambda state: state.write_text('{"_version": 5, "re')])
def test_a_lost_state_file_drops_nothing_while_a_source_is_down(two_sources, loaded, lose):
    two_sources()
    loaded()
    before = dict(loaded.have)
    lose(two_sources.state)
    for _ in range(2):  # the second run reads a state file that is whole, but does not know alpha
        two_sources(down=["alpha"])
        stats = loaded()
        assert loaded.have == before and stats["dropped"] == 0
        assert len(stats["stale"]) == 1 and stats["stale"][0].startswith(f"{ALPHA}: kept")
    two_sources(down=["alpha"], gone=["beta"])  # a repository that is known to be gone still goes
    loaded()
    assert set(loaded.have) == {ALPHA}
    two_sources(down=["alpha"], gone=["beta"])  # also when the loader missed that run
    loaded.have[BETA] = before[BETA]
    loaded()
    assert set(loaded.have) == {ALPHA}
    two_sources(down=["alpha"])  # one that comes back is loaded again
    loaded()
    assert set(loaded.have) == {ALPHA, BETA}
    two_sources(gone=["alpha"])  # every source answers: what is not listed is gone
    assert loaded()["dropped"] == 1 and set(loaded.have) == {BETA}
    assert "unknown" not in json.loads(two_sources.state.read_text())


def test_a_lost_state_file_drops_no_repository_that_fails_or_is_filtered_out(two_sources, loaded, monkeypatch):
    two_sources()
    loaded()
    before = dict(loaded.have)
    loaded.have[GONE] = before[BETA]
    two_sources.state.unlink()
    two_sources(only="beta")
    loaded()
    assert set(loaded.have) == {ALPHA, BETA, GONE}  # nobody looked whether they are still there
    index_repo = runmod.index_repo

    def alpha_fails(repo, *args):
        if repo.key == ALPHA:
            raise RuntimeError("git fetch failed")
        return index_repo(repo, *args)

    monkeypatch.setattr(runmod, "index_repo", alpha_fails)
    for down in ([], [], ["alpha"]):  # listed but failing, twice, and then its source is down as well
        two_sources(down=down)
        loaded()
        assert loaded.have == before  # and GONE went with the first run that listed everything
    two_sources(gone=["alpha"])
    loaded()
    assert set(loaded.have) == {BETA}


@pytest.mark.parametrize("between", [{"down": ["alpha"]}, {"down": ["alpha"], "only": "alpha"}])
def test_a_repository_never_read_since_the_state_was_lost_goes_with_its_own_source(two_sources, loaded, monkeypatch, between):
    two_sources()
    loaded()
    before = dict(loaded.have)
    two_sources.state.unlink()
    index_repo = runmod.index_repo

    def beta_fails(repo, *args):
        if repo.key == BETA:
            raise RuntimeError("git fetch failed")
        return index_repo(repo, *args)

    monkeypatch.setattr(runmod, "index_repo", beta_fails)
    two_sources(down=["alpha"])  # beta is listed and cannot be read
    loaded()
    two_sources(**between)
    loaded()
    assert loaded.have == before
    two_sources(down=["alpha"], gone=["beta"])  # alpha never comes back, and beta's own source does not list it now
    loaded()
    assert set(loaded.have) == {ALPHA}


def test_rows_that_may_come_from_a_symlink_do_not_stay_on_a_lost_state_file(two_sources, loaded):
    two_sources()
    loaded()
    two_sources.state.unlink()
    two_sources(down=["alpha"])
    for version in (runmod.NO_SYMLINKS_VERSION - 1, None):
        loaded.have[ALPHA] = ("a" * 40, version)
        loaded()
        assert ALPHA not in loaded.have
    loaded.have[ALPHA] = ("a" * 40, runmod.NO_SYMLINKS_VERSION)
    loaded()
    assert ALPHA in loaded.have


def test_kept_rows_stay_kept_over_the_next_index_version(two_sources, loaded, monkeypatch):
    two_sources()
    state = json.loads(two_sources.state.read_text())
    two_sources.state.write_text(json.dumps(state | {"_version": 3}))
    loaded()
    two_sources(down=["alpha"])
    monkeypatch.setattr(runmod, "INDEX_VERSION", runmod.INDEX_VERSION + 1)
    for _ in range(2):
        assert two_sources(down=["alpha"])["kept"] == [ALPHA]
        assert json.loads(two_sources.state.read_text())["kept"] == {ALPHA: 3}  # the version that wrote its rows
        loaded()
        assert loaded.have[ALPHA][1] == 3 and loaded.have[BETA][1] == runmod.INDEX_VERSION
    assert two_sources()["kept"] == []


def test_run_is_incremental(sample, tmp_path, monkeypatch):
    origin = sample
    _w(origin, ".github/CODEOWNERS", "* @org/platform\n/skills/ @org/ai\n")
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(origin, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    head = lambda: subprocess.run(["git", "rev-parse", "HEAD"], cwd=origin, capture_output=True, text=True).stdout.strip()

    def fake_list(_):
        return [Repo("gitea", "team/tools", f"file://{origin}", "main", "https://git.example/team/tools", head_sha=head())]

    monkeypatch.setattr(runmod, "list_repos", fake_list)
    cfg = tmp_path / "repos.yaml"
    cfg.write_text(f"sources: {SOURCES}\nindex_found: [skill, mcp, tool, doc]\n")
    out, cache = tmp_path / "out", tmp_path / "cache"

    s1 = runmod.run(cfg, cache, out)
    assert s1["indexed"] == 1 and s1["unchanged"] == 0 and not s1["failed"]
    rows = [json.loads(x) for x in (out / "git.example__team__tools.jsonl").read_text().splitlines()]
    skill = next(r for r in rows if r["kind"] == "skill")
    assert skill["owners"] == ["@org/ai"] and skill["commit_sha"] == head()
    assert skill["web_url"].endswith("/src/branch/main/skills/pdf-parse")

    s2 = runmod.run(cfg, cache, out)
    assert s2["indexed"] == 0 and s2["unchanged"] == 1 and s2["kinds"] == s1["kinds"]

    _w(origin, "scripts/new.sh", "#!/bin/sh\n# A new script.\n")
    _git(origin, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(origin, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "more")
    s3 = runmod.run(cfg, cache, out)
    assert s3["indexed"] == 1 and s3["kinds"]["tool"] == s1["kinds"]["tool"] + 1


def _commit(origin: Path, day: str, message: str = "change") -> None:
    when = f"{day}T12:00:00+00:00"
    _git(origin, "add", "-A")
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", message], cwd=origin, check=True,
                   capture_output=True, env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when})


def _dated_origin(tmp_path, allow_filter: bool = True) -> Path:
    """A repository whose items changed on different days, on a forge with or without partial clones."""
    origin = tmp_path / "origin"
    _w(origin, "skills/old/SKILL.md", "---\nname: old\ndescription: An old skill.\n---\n")
    _w(origin, "scripts/run.sh", "#!/bin/sh\n# Run it.\n")
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "uploadpack.allowFilter", "true" if allow_filter else "false")
    _commit(origin, "2026-01-01")
    _w(origin, "scripts/run.sh", "#!/bin/sh\n# Run it twice.\n")
    _commit(origin, "2026-02-01")
    _w(origin, "skills/old/notes.txt", "a file of the skill\n")
    _commit(origin, "2026-03-01")
    _w(origin, "LICENSE", "text\n")
    _commit(origin, "2026-04-01")
    return origin


def _days(origin: Path, cache: Path, notes: list[str] | None = None) -> dict[str, str | None]:
    repo = Repo("gitea", "team/tools", f"file://{origin}", "main", "https://git.example/team/tools")
    rows, _ = runmod.index_repo(repo, cache, notes=notes)
    return {r["path"]: r["last_commit"] and r["last_commit"][:10] for r in rows}


def test_last_commit_is_the_date_of_the_item_not_of_the_repository(tmp_path):
    origin, cache = _dated_origin(tmp_path), tmp_path / "cache"
    assert _days(origin, cache) == {"skills/old": "2026-03-01", "scripts/run.sh": "2026-02-01"}
    _git(origin, "checkout", "-qb", "work")
    _w(origin, "scripts/run.sh", "#!/bin/sh\n# Run it three times.\n")
    _commit(origin, "2026-05-01")
    _git(origin, "checkout", "-q", "main")
    when = "2026-06-01T12:00:00+00:00"
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "merge", "-q", "--no-ff", "-m", "m", "work"], cwd=origin,
                   check=True, capture_output=True, env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when})
    # a merged change counts from the day it reached the default branch
    assert _days(origin, cache) == {"skills/old": "2026-03-01", "scripts/run.sh": "2026-06-01"}


def test_an_item_older_than_the_history_we_keep_has_no_date(tmp_path, monkeypatch):
    monkeypatch.setattr(checkoutmod, "HISTORY_DEPTH", 3)  # April, March and February; February is where it is cut off
    assert _days(_dated_origin(tmp_path), tmp_path / "cache") == {"skills/old": "2026-03-01", "scripts/run.sh": None}


def test_a_forge_without_partial_clones_dates_only_what_changes_from_now_on(tmp_path):
    origin, cache = _dated_origin(tmp_path, allow_filter=False), tmp_path / "cache"
    assert _days(origin, cache) == {"skills/old": None, "scripts/run.sh": None}
    _w(origin, "scripts/run.sh", "#!/bin/sh\n# Run it three times.\n")
    _commit(origin, "2026-05-01")
    assert _days(origin, cache) == {"skills/old": None, "scripts/run.sh": "2026-05-01"}


def test_a_damaged_history_is_fetched_again_and_a_failing_one_costs_only_the_dates(tmp_path, monkeypatch):
    origin, cache = _dated_origin(tmp_path), tmp_path / "cache"
    _days(origin, cache)
    history = cache / checkoutmod.HISTORY / "git.example/team/tools"
    (history / "config").write_text("[damaged\n")
    assert _days(origin, cache)["scripts/run.sh"] == "2026-02-01"

    def broken(*_):
        raise RuntimeError("git fetch failed: no")

    monkeypatch.setattr(checkoutmod, "_fetch_history", broken)
    notes: list[str] = []
    assert _days(origin, cache, notes) == {"skills/old": None, "scripts/run.sh": None}
    assert notes == ["git.example/team/tools: no change dates: git fetch failed: no"]


def test_a_history_stopped_halfway_is_made_again(tmp_path, monkeypatch):
    origin, cache = _dated_origin(tmp_path), tmp_path / "cache"
    run = checkoutmod._run

    def stopped(args, *rest):
        if str(checkoutmod.HISTORY_DEPTH) in args:
            raise KeyboardInterrupt
        return run(args, *rest)

    monkeypatch.setattr(checkoutmod, "_run", stopped)
    with pytest.raises(KeyboardInterrupt):
        _days(origin, cache)
    monkeypatch.undo()
    assert _days(origin, cache) == {"skills/old": "2026-03-01", "scripts/run.sh": "2026-02-01"}


def test_a_history_already_left_halfway_is_made_again(tmp_path):
    origin, cache = _dated_origin(tmp_path), tmp_path / "cache"
    history = cache / checkoutmod.HISTORY / "git.example/team/tools"
    history.mkdir(parents=True)
    _git(history, "init", "-q", "--bare")

    _git(history, "config", "remote.origin.url", f"file://{origin}")
    _git(history, "fetch", "-q", "--filter=blob:none", "--depth", "1", "origin", "+refs/heads/main:refs/commonbook/head")
    assert _days(origin, cache) == {"skills/old": "2026-03-01", "scripts/run.sh": "2026-02-01"}


@pytest.mark.parametrize("change", ["a rewritten head", "a merge of an old branch"])
def test_a_forge_without_partial_clones_never_sends_what_came_before_the_first_sync(tmp_path, change):
    origin, cache = _dated_origin(tmp_path, allow_filter=False), tmp_path / "cache"
    _days(origin, cache)
    if change == "a rewritten head":
        _git(origin, "reset", "-q", "--soft", "HEAD~1")
        _commit(origin, "2026-05-01")
    else:
        _git(origin, "checkout", "-qb", "work", "HEAD~2")
        _w(origin, "docs.txt", "text\n")
        _commit(origin, "2026-05-01")
        _git(origin, "checkout", "-q", "main")
        _git(origin, "-c", "user.email=t@t", "-c", "user.name=t", "merge", "-q", "--no-ff", "-m", "m", "work")
    _days(origin, cache)
    first = subprocess.run(["git", "rev-list", "--max-parents=0", "main"], cwd=origin, check=True, capture_output=True,
                           text=True).stdout.strip()
    history = cache / checkoutmod.HISTORY / "git.example/team/tools"
    assert subprocess.run(["git", "cat-file", "-e", first], cwd=history, capture_output=True,
                          env={**os.environ, "GIT_NO_LAZY_FETCH": "1"}).returncode != 0
    _w(origin, "scripts/run.sh", "#!/bin/sh\n# Run it three times.\n")
    _commit(origin, "2027-06-01")
    assert _days(origin, cache) == {"skills/old": None, "scripts/run.sh": "2027-06-01"}


def test_a_failed_fetch_keeps_the_history_we_have(tmp_path, monkeypatch):
    origin, cache = _dated_origin(tmp_path, allow_filter=False), tmp_path / "cache"
    _days(origin, cache)
    _w(origin, "scripts/run.sh", "#!/bin/sh\n# Run it three times.\n")
    _commit(origin, "2026-05-01")
    _days(origin, cache)
    run = checkoutmod._run

    def down(args, *rest):
        if "--filter=blob:none" in args:
            raise RuntimeError("git fetch failed: no")
        return run(args, *rest)

    monkeypatch.setattr(checkoutmod, "_run", down)
    assert _days(origin, cache) == {"skills/old": None, "scripts/run.sh": None}
    monkeypatch.undo()
    assert _days(origin, cache) == {"skills/old": None, "scripts/run.sh": "2026-05-01"}


def test_a_skill_at_the_top_is_dated_by_its_own_files(tmp_path):
    origin = tmp_path / "origin"
    _w(origin, "SKILL.md", "---\nname: top\ndescription: The top skill.\n---\n")
    _w(origin, "Readme.md", "# Top\n\nText.\n")
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "config", "uploadpack.allowFilter", "true")
    _commit(origin, "2026-01-01")
    _w(origin, "Readme.md", "# Top\n\nMore text.\n")
    _commit(origin, "2026-02-01")
    _w(origin, "scripts/run.sh", "#!/bin/sh\n# Run it.\n")
    _commit(origin, "2026-03-01")
    assert _days(origin, tmp_path / "cache") == {".": "2026-02-01", "scripts/run.sh": "2026-03-01"}


def test_hidden_leftovers_skipped_and_usage_fallback(tmp_path):
    _w(tmp_path, ".rollback-2026/mcp/package.json", json.dumps({"name": "old", "dependencies": {"@modelcontextprotocol/sdk": "1"}}))
    _w(tmp_path, ".claude/skills/wrap/SKILL.md", "---\nname: wrap\ndescription: Wrap up a session.\n---\n")
    _w(tmp_path, "scripts/send.sh", '#!/usr/bin/env bash\nset -euo pipefail\nif [[ -z "$1" ]]; then\n  echo "usage: $0 <brief_path> [log_path]" >&2\nfi\n')
    _w(tmp_path, "tools/exp.py", '#!/usr/bin/env python3\nimport argparse\np = argparse.ArgumentParser(description="Export PVE backup health.")\n')
    arts = {(a.kind, a.path): a for a in detect(tmp_path)}
    assert not any(k == "mcp" for k, _ in arts)
    assert ("skill", ".claude/skills/wrap") in arts
    assert arts[("tool", "scripts/send.sh")].summary == "usage: <brief_path> [log_path]"
    assert arts[("tool", "tools/exp.py")].summary == "Export PVE backup health."


def test_owner_falls_back_to_repo_owner(sample, tmp_path, monkeypatch):
    _git(sample, "init", "-q", "-b", "main")
    _git(sample, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(sample, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    repo = Repo("github", "acme/tools", f"file://{sample}", "main", "https://github.com/acme/tools")
    rows, _ = runmod.index_repo(repo, tmp_path / "cache")
    assert all(r["owners"] == ["acme"] and r["owner_source"] == "repo" for r in rows)
    assert next(r for r in rows if r["kind"] == "skill")["web_url"] == "https://github.com/acme/tools/tree/main/skills/pdf-parse"


def test_a_directory_with_mcp_md_is_an_mcp_server_unless_the_code_already_is(tmp_path):
    listing = "---\nname: Ticket Search\ndescription: Search the ticket system by text.\n---\n# Ticket Search\nConnect with your own token.\n"
    _w(tmp_path, "mcps/ticket-search/MCP.md", listing)
    _w(tmp_path, "mcps/ticket-search/README.md", "# Still a doc\n\nNotes next to the description.\n")
    _w(tmp_path, "notes/MCP.md", "# What MCP is\n\nNotes about the protocol, no frontmatter.\n")
    _w(tmp_path, "mcp/jira/package.json", json.dumps({"name": "jira-mcp", "dependencies": {"@modelcontextprotocol/sdk": "^1"}}))
    _w(tmp_path, "mcp/jira/MCP.md", "---\nname: other\ndescription: ignored, the code names this server\n---\n")
    found = {(a.kind, a.path): a for a in detect(tmp_path)}
    assert {k for k in found if k[0] == "mcp"} == {("mcp", "mcps/ticket-search"), ("mcp", "mcp/jira")}
    assert not any(path.startswith("notes") for _, path in found)  # a file that is only called MCP.md is no server
    assert ("doc", "mcps/ticket-search/README.md") in found
    assert ("doc", "mcps/ticket-search/MCP.md") not in found
    listed = found[("mcp", "mcps/ticket-search")]
    assert (listed.name, listed.summary) == ("Ticket Search", "Search the ticket system by text.")
    assert "Connect with your own token" in listed.body and found[("mcp", "mcp/jira")].name == "jira-mcp"
