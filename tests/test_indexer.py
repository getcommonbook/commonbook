# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import subprocess
from pathlib import Path

import pytest

from commonbook.indexer import codeowners, run as runmod
from commonbook.indexer.detect import detect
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


# ---------- incremental run against a local git repository ----------
def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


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
    cfg.write_text("sources: []\n")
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
