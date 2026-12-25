# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reuse signals in the Claude Code hint hook: which tool calls count as using a hit it showed (and which never do),
the per-session state file, and the shown/used requests to POST /signal, end to end against a local server."""
import hashlib
import http.server
import importlib.util
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "integrations" / "claude-code" / "hooks" / "commonbook_hint.py"
_spec = importlib.util.spec_from_file_location("commonbook_hint_signals", SCRIPT)
hint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hint)

NOW = 1_800_000_000
REPO = "git.example/acme/infra"
TOOL = {"repo": REPO, "kind": "tool", "path": "scripts/sensor-get.sh", "name": "sensor-get.sh",
        "web_url": "https://git.example/acme/infra/src/branch/main/scripts/sensor-get.sh"}
GENERIC_TOOL = {"repo": REPO, "kind": "tool", "path": "scripts/backup.sh", "name": "backup.sh", "web_url": None}
README = {"repo": REPO, "kind": "doc", "path": "README.md", "name": "README", "web_url": None}
SKILL = {"repo": REPO, "kind": "skill", "path": "skills/pdf-invoices", "name": "pdf-invoices",
         "web_url": "https://git.example/acme/infra/src/branch/main/skills/pdf-invoices"}
MCP = {"repo": "github.com/acme/jira-mcp", "kind": "mcp", "path": ".", "name": "@acme/jira-mcp", "web_url": None}
SHARED_MCP = {"repo": "git.example/acme/shared", "kind": "mcp", "path": "mcps/jira", "name": "jira", "web_url": None}
ROOT_SKILL = {"repo": "git.example/acme/kb", "kind": "skill", "path": ".", "name": "kb", "web_url": None}
GITHUB_DOC = {"repo": "github.com/acme/handbook", "kind": "doc", "path": "docs/oncall.md", "name": "On call",
              "web_url": "https://github.com/acme/handbook/tree/main/docs/oncall.md"}


def rec(hit):
    record = hint._record(hit, NOW)
    assert record is not None
    return record


def used(hit, tool_name, tool_input, cwd=None):
    return bool(hint.used_hits([rec(hit)], tool_name, tool_input, cwd))


# --- the matcher ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("hit, tool, tool_input, cwd", [
    (TOOL, "Read", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh"}, None),
    (TOOL, "Bash", {"command": "bash scripts/sensor-get.sh sensor.x"}, "/home/user/repos/infra"),
    (TOOL, "Bash", {"command": "cd /tmp && ~/repos/infra/scripts/sensor-get.sh sensor.x | jq ."}, None),
    (TOOL, "Bash", {"command": "sensor-get.sh sensor.outdoor_temp"}, "/somewhere"),  # distinctive name on PATH
    (TOOL, "Bash", {"command": "sensor-get sensor.outdoor_temp"}, None),  # installed without the extension
    (TOOL, "WebFetch", {"url": TOOL["web_url"], "prompt": "what does it do"}, None),
    (TOOL, "WebFetch", {"url": "https://git.example/acme/infra/raw/branch/dev/scripts/sensor-get.sh"}, None),
    # a tool of another MCP server that reads: the file it is pointed at
    (TOOL, "mcp__gitea__get_file", {"url": "https://git.example/acme/infra/src/commit/abc/scripts/sensor-get.sh"}, None),
    (TOOL, "mcp__files__readTextFile", {"path": "/home/user/repos/infra/scripts/sensor-get.sh"}, None),
    (SKILL, "mcp__files__read_file", {"file_path": "~/.claude/skills/pdf-invoices/SKILL.md"}, None),
    (README, "Read", {"file_path": "/home/user/repos/infra/README.md"}, None),
    (SKILL, "Skill", {"skill": "pdf-invoices", "args": "invoice.pdf"}, None),
    (SKILL, "Skill", {"skill": "acme-plugin:PDF-Invoices"}, None),
    (SKILL, "Read", {"file_path": "/home/user/.claude/skills/pdf-invoices/SKILL.md"}, None),  # an installed copy
    (SKILL, "Read", {"file_path": "/home/user/repos/infra/skills/pdf-invoices/scripts/extract.py"}, None),
    (SKILL, "WebFetch", {"url": SKILL["web_url"] + "/SKILL.md"}, None),
    (MCP, "mcp__jira__create_issue", {"summary": "x"}, None),
    (MCP, "mcp__jira-mcp__search", {}, None),
    (ROOT_SKILL, "Skill", {"skill": "kb"}, None),
    (GITHUB_DOC, "WebFetch", {"url": "https://raw.githubusercontent.com/acme/handbook/main/docs/oncall.md"}, None),
    (GITHUB_DOC, "WebFetch", {"url": "https://github.com/acme/handbook/blob/main/docs/oncall.md#paging"}, None),
    # Commonbook's own get_skill and get_mcp, whatever the server is called
    (SKILL, "mcp__commonbook__get_skill", {"name": "pdf-invoices"}, None),
    (SKILL, "mcp__our_catalogue__get_skill", {"name": " PDF-Invoices "}, None),
    (SKILL, "mcp__plugin_acme_commonbook__get_skill", {"name": "pdf-invoices"}, None),
    (SHARED_MCP, "mcp__commonbook__get_mcp", {"name": "jira"}, None),
    (MCP, "mcp__plugin_acme_jira__search", {}, None),  # the same server, bundled with a plugin
    # the other file tools
    (TOOL, "Edit", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh", "old_string": "a", "new_string": "b"}, None),
    (TOOL, "Write", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh", "content": "x"}, None),
    (TOOL, "Grep", {"pattern": "x", "path": "scripts/sensor-get.sh"}, "/home/user/repos/infra"),
    (TOOL, "Grep", {"pattern": "x", "path": "sensor-get.sh"}, "/home/user/repos/infra/scripts"),
    (SKILL, "Glob", {"pattern": "**/*.py", "path": "/home/user/repos/infra/skills/pdf-invoices"}, None),
    (SKILL, "Edit", {"file_path": "/home/user/.claude/skills/pdf-invoices/SKILL.md"}, None),
    # after a cd in the same command
    (TOOL, "Bash", {"command": "cd /w/infra && ./scripts/sensor-get.sh sensor.x"}, "/somewhere"),
    (TOOL, "Bash", {"command": "cd /w/infra 2>/dev/null || exit 1; bash scripts/sensor-get.sh"}, None),
    (TOOL, "Bash", {"command": "cd '/w/my repos/infra' && \\\n  bash scripts/sensor-get.sh"}, None),
    (TOOL, "Bash", {"command": "cd infra; cd scripts\n./sensor-get.sh x"}, "/w"),
    (TOOL, "Bash", {"command": "(cd /w/infra && scripts/sensor-get.sh)"}, "/w"),
    (TOOL, "Bash", {"command": "ssh host-a 'cd /srv/infra && ./scripts/sensor-get.sh'"}, "/w"),
    # a distinctive name in a folder for installed commands
    (TOOL, "Bash", {"command": "/usr/local/bin/sensor-get.sh sensor.x"}, None),
    (TOOL, "Bash", {"command": "~/.local/bin/sensor-get sensor.x | jq ."}, None),
    (TOOL, "Bash", {"command": "$HOME/bin/sensor-get.sh"}, None),
])
def test_tool_calls_that_use_a_hit(hit, tool, tool_input, cwd):
    assert used(hit, tool, tool_input, cwd)


@pytest.mark.parametrize("hit, tool, tool_input, cwd", [
    # a bare file name is everywhere: README.md, backup.sh
    (README, "Read", {"file_path": "/home/user/repos/other/README.md"}, None),
    (README, "Bash", {"command": "cat README.md"}, "/home/user/repos/other"),
    (GENERIC_TOOL, "Bash", {"command": "./backup.sh --now"}, "/srv"),
    (GENERIC_TOOL, "Bash", {"command": "backup.sh"}, None),
    # the same path in another repository, or a path that only starts the same
    (TOOL, "Read", {"file_path": "/home/user/repos/other/scripts/sensor-get.sh.bak/x"}, None),
    (TOOL, "Read", {"file_path": "/home/user/repos/other/scripts/sensor-get.sh"}, None),
    (TOOL, "Read", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh2"}, None),
    (TOOL, "Read", {"file_path": "/home/user/repos/infra-old/scripts/sensor-get.sh"}, None),
    (TOOL, "Bash", {"command": "echo sensor-getter"}, None),
    (TOOL, "Bash", {"command": "cat scripts/sensor-get.sh"}, "/home/user/repos/other"),
    (TOOL, "Bash", {"command": "./sensor-get.sh sensor.x"}, "/srv/copies"),  # a path: judged as a path, not a name
    # URLs on another host, another repository, or another file of the same repository
    (TOOL, "WebFetch", {"url": "https://evil.example/acme/infra/src/branch/main/scripts/sensor-get.sh"}, None),
    (TOOL, "WebFetch", {"url": "https://git.example/acme/other/src/branch/main/scripts/sensor-get.sh"}, None),
    (TOOL, "WebFetch", {"url": "https://git.example/acme/infra/src/branch/main/scripts/other.sh"}, None),
    (TOOL, "WebFetch", {"url": TOOL["web_url"] + ".orig"}, None),
    (TOOL, "WebFetch", {"url": "https://git.example/acme/infra"}, None),  # the repository is not the artifact
    # names only count through the matching tool and kind
    (SKILL, "Bash", {"command": "echo pdf-invoices"}, None),
    (SKILL, "Skill", {"skill": "pdf"}, None),
    (TOOL, "Skill", {"skill": "sensor-get.sh"}, None),
    (MCP, "mcp__commonbook__find_existing", {"intent": "jira"}, None),
    (MCP, "Skill", {"skill": "jira"}, None),
    ({**MCP, "name": "gh-mcp"}, "mcp__gh__search", {}, None),  # too short to mean one server
    # a skill at the repository root: reading anything in the repository is not using it
    (ROOT_SKILL, "Read", {"file_path": "/home/user/repos/kb/notes/x.md"}, None),
    (ROOT_SKILL, "Read", {"file_path": "/home/user/repos/kb/SKILL.md"}, None),
    # the tool input mentioning nothing
    (TOOL, "Read", {"file_path": "/etc/hosts"}, None),
    (TOOL, "Bash", {"command": ""}, None),
    (TOOL, "Read", {}, None),
    # get_skill and get_mcp for something else, of another kind, or by another tool
    (SKILL, "mcp__commonbook__get_skill", {"name": "pdf"}, None),
    (SKILL, "mcp__commonbook__get_mcp", {"name": "pdf-invoices"}, None),
    (SKILL, "mcp__commonbook__forget_skill", {"name": "pdf-invoices"}, None),
    (SHARED_MCP, "mcp__commonbook__get_skill", {"name": "jira"}, None),
    (MCP, "mcp__plugin_acme_not_jira__search", {}, None),  # which part is the server's name is not certain
    # text a file tool writes or looks for is not the file it works on
    (TOOL, "Edit", {"file_path": "/w/notes.md", "old_string": "x", "new_string": "see /w/infra/scripts/sensor-get.sh"}, None),
    (TOOL, "Write", {"file_path": "/w/notes.md", "content": TOOL["web_url"]}, None),
    (TOOL, "Grep", {"pattern": "infra/scripts/sensor-get.sh", "path": "/w/other"}, None),
    (TOOL, "Grep", {"pattern": "x", "path": "/w/infra/scripts"}, None),
    (TOOL, "TodoWrite", {"todos": [{"content": "read /w/infra/scripts/sensor-get.sh"}]}, None),
    (SKILL, "Write", {"file_path": "/home/user/.claude/skills/pdf-invoices/SKILL.md", "content": "a new one"}, None),
    # a call that only mentions the hit: Commonbook's other tools, and text for another tool
    (TOOL, "mcp__commonbook__report_outcome", {"intent": "read a sensor", "decision": "built", "artifact": TOOL["web_url"]}, None),
    (TOOL, "mcp__commonbook__find_existing", {"intent": "something like " + TOOL["web_url"]}, None),
    (SKILL, "mcp__commonbook__share_skill", {"skill_md": "see ~/.claude/skills/pdf-invoices/SKILL.md"}, None),
    ({**MCP, "name": "commonbook"}, "mcp__commonbook__find_existing", {"intent": "read a sensor"}, None),
    ({**MCP, "name": "commonbook"}, "mcp__commonbook__get_skill", {"name": "pdf-invoices"}, None),
    ({**MCP, "name": "commonbook"}, "mcp__commonbook__my_proposals", {}, None),
    (TOOL, "mcp__gitea__create_issue", {"title": "x", "body": "see " + TOOL["web_url"]}, None),
    (TOOL, "mcp__links__add_bookmark", {"url": TOOL["web_url"]}, None),
    (TOOL, "mcp__gitea__get_file", {"url": "not " + TOOL["web_url"]}, None),
    (TOOL, "mcp__gitea__get_issues", {"query": TOOL["web_url"]}, None),
    (TOOL, "mcp__files__read_file", {"path": "scripts/sensor-get.sh"}, "/w/infra"),  # the server's folder is not known
    (TOOL, "WebFetch", {"url": "https://docs.example/", "prompt": "compare with " + TOOL["web_url"]}, None),
    (TOOL, "Skill", {"skill": "review", "args": "/w/infra/scripts/sensor-get.sh"}, None),
    # a cd to somewhere else, one that may not hold, or one that is over
    (TOOL, "Bash", {"command": "cd /w/other && ./scripts/sensor-get.sh"}, "/w/infra"),
    (TOOL, "Bash", {"command": "cd $D && ./scripts/sensor-get.sh"}, "/w/infra"),
    (TOOL, "Bash", {"command": "(cd /w/infra && ls); ./scripts/sensor-get.sh"}, "/w/other"),
    (TOOL, "Bash", {"command": "cd /w/infra || ./scripts/sensor-get.sh"}, "/w/other"),
    (TOOL, "Bash", {"command": "test -d x || cd /w/infra; ./scripts/sensor-get.sh"}, "/w/other"),
    (TOOL, "Bash", {"command": "echo 'cd /w/infra; ls'; ./scripts/sensor-get.sh"}, "/w/other"),
    (TOOL, "Bash", {"command": "cat > x <<'EOF'\ncd /w/infra\nEOF\n./scripts/sensor-get.sh"}, "/w/other"),
    (TOOL, "Bash", {"command": "ls # cd /w/infra;\n./scripts/sensor-get.sh"}, "/w/other"),
    # a full path outside the folders for installed commands, or a name every machine has
    (TOOL, "Bash", {"command": "/w/other/scripts/sensor-get.sh"}, None),
    (TOOL, "Bash", {"command": "/w/other/bin/sensor-get.sh"}, None),
    (GENERIC_TOOL, "Bash", {"command": "/usr/local/bin/backup.sh"}, None),
])
def test_tool_calls_that_do_not_use_a_hit(hit, tool, tool_input, cwd):
    assert not used(hit, tool, tool_input, cwd)


def _clone(folder, url):
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "config").write_text(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n\tfetch = +refs/*\n')
    return folder


@pytest.mark.parametrize("url", [
    "https://git.example/acme/infra.git", "https://user:secret@git.example/Acme/Infra", "git@git.example:acme/infra.git",
    "ssh://git@10.0.0.5:2222/acme/infra.git/", "https://example.test/gitea/acme/infra"])
def test_a_clone_under_another_name_is_known_by_its_remote(tmp_path, url):
    root = _clone(tmp_path / "work", url)
    assert used(GENERIC_TOOL, "Read", {"file_path": f"{root}/scripts/backup.sh"})
    assert used(README, "Bash", {"command": "cd " + str(root) + " && cat README.md"}, "/")
    assert used(SKILL, "Read", {"file_path": f"{root}/skills/pdf-invoices/extract.py"})
    assert not used(README, "Read", {"file_path": f"{root}/docs/README.md"})
    assert not used(GENERIC_TOOL, "Read", {"file_path": f"{root}/old/scripts/backup.sh"})


@pytest.mark.parametrize("url", ["https://git.example/me/infra.git", "https://git.example/acme/infra-old", "/srv/infra", ""])
def test_a_clone_of_another_repository_is_not_the_hit(tmp_path, url):
    root = _clone(tmp_path / "work", url)
    assert not used(GENERIC_TOOL, "Read", {"file_path": f"{root}/scripts/backup.sh"})


def test_a_worktree_is_known_by_the_remote_of_its_clone(tmp_path):
    main = _clone(tmp_path / "main", "git@git.example:acme/infra.git")
    kept = main / ".git" / "worktrees" / "fix"
    kept.mkdir(parents=True)
    (kept / "commondir").write_text("../..\n")
    tree = tmp_path / "fix"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {kept}\n")
    assert used(GENERIC_TOOL, "Read", {"file_path": f"{tree}/scripts/backup.sh"})
    (tree / ".git").write_text("something else\n")
    hint._remotes_read.clear()  # one hook run looks once
    assert not used(GENERIC_TOOL, "Read", {"file_path": f"{tree}/scripts/backup.sh"})


def test_a_path_that_cannot_be_placed_is_not_looked_up_on_disk(tmp_path):
    root = _clone(tmp_path / "work", "https://git.example/acme/infra")
    path = f"{str(root)[1:]}/scripts/backup.sh"
    assert used(GENERIC_TOOL, "Bash", {"command": "cat /" + path}, None)
    for command in (f'cd "$X" && cat {path}', f"cat {path}"):
        assert not used(GENERIC_TOOL, "Bash", {"command": command}, None)


def test_a_clone_pointing_to_another_machine_or_a_very_deep_path_is_not_looked_up(tmp_path, monkeypatch):
    read = []
    monkeypatch.setattr(hint, "_small_text", lambda path: read.append(path) or "gitdir: //server/share/x\n")
    assert hint._remotes(str(tmp_path / "unc")) == [] and len(read) == 1
    deep = {**GENERIC_TOOL, "path": "a"}
    assert not used(deep, "Read", {"file_path": "/a" * 8000}) and len(read) == 1


def test_only_a_remote_says_whose_clone_it_is(tmp_path):
    root = _clone(tmp_path / "work", "https://git.example/me/other")
    with open(root / ".git" / "config", "a") as handle:
        handle.write('[url "git@git.example:"]\n\tinsteadOf = x\n[submodule "s"]\n\turl = https://git.example/acme/infra\n')
    assert not used(GENERIC_TOOL, "Read", {"file_path": f"{root}/scripts/backup.sh"})


def test_a_name_that_two_shown_hits_share_counts_for_neither():
    other = {**SKILL, "repo": "git.example/acme/office", "web_url": None}
    for tool, tool_input in (("mcp__commonbook__get_skill", {"name": "pdf-invoices"}), ("Skill", {"skill": "pdf-invoices"})):
        assert hint.used_hits([rec(SKILL), rec(other)], tool, tool_input) == []
    path = {"file_path": "/w/office/skills/pdf-invoices/SKILL.md"}
    assert [r["repo"] for r in hint.used_hits([rec(other), rec(TOOL)], "Read", path)] == ["git.example/acme/office"]


def test_generic_hyphenated_names_never_match_by_name():
    hit = {"repo": REPO, "kind": "tool", "path": "docker/docker-entrypoint.sh", "name": "docker-entrypoint.sh"}
    assert not used(hit, "Bash", {"command": "docker-entrypoint.sh start"})
    assert used(hit, "Read", {"file_path": "/repos/infra/docker/docker-entrypoint.sh"})  # repo-qualified still counts


def test_only_the_matching_records_are_returned():
    records = [rec(TOOL), rec(SKILL), rec(README)]
    out = hint.used_hits(records, "Bash", {"command": "cat /r/infra/README.md && sensor-get.sh x"})
    assert [r["path"] for r in out] == ["scripts/sensor-get.sh", "README.md"]


def test_the_scan_is_capped():
    padding = "x " * hint.USE_SCAN_CHARS
    assert not used(TOOL, "Bash", {"command": padding + "/r/infra/scripts/sensor-get.sh"})


@pytest.mark.parametrize("tool, family", [("Read", "read"), ("Bash", "bash"), ("Skill", "skill"),
                                          ("WebFetch", "webfetch"), ("mcp__jira__x", "mcp"), ("Grep", "other")])
def test_tool_family(tool, family):
    assert hint.tool_family(tool) == family


# --- the state file ---------------------------------------------------------------------------------------------

@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    folder = tmp_path / "state"
    monkeypatch.setenv("COMMONBOOK_HINT_STATE_DIR", str(folder))
    monkeypatch.delenv("COMMONBOOK_HINT_SIGNALS", raising=False)
    return folder


@pytest.mark.parametrize("session_id", ["../../etc/passwd", "a/b", "..", "x" * 129, "séssion", "a\x00b", "C:\\x"])
def test_hostile_session_ids_stay_inside_the_state_folder(state_dir, session_id):
    path = hint.state_file(session_id)
    assert os.path.dirname(path) == str(state_dir)
    assert os.path.basename(path) == hashlib.sha256(session_id.encode("utf-8", "replace")).hexdigest() + ".json"


@pytest.mark.parametrize("session_id", [None, "", 42, ["a"], {"a": 1}])
def test_no_session_id_means_no_state(state_dir, session_id):
    assert hint.state_file(session_id) is None


def test_plain_session_ids_are_used_as_they_are(state_dir):
    assert hint.state_file("0b1c-2d_3E") == str(state_dir / "0b1c-2d_3E.json")


def test_state_is_written_private_and_read_back(state_dir):
    path = hint.state_file("s1")
    hint.save_state(path, [rec(TOOL)])
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(state_dir).st_mode) == 0o700
    assert hint.load_state(path, NOW + 10) == [rec(TOOL)]
    assert not [p for p in state_dir.iterdir() if ".tmp-" in p.name]


def test_state_keeps_the_newest_twenty_and_drops_expired_hits(state_dir):
    path = hint.state_file("s1")
    records = [hint._record({**TOOL, "path": f"scripts/t{i}.sh"}, NOW + i) for i in range(25)]
    hint.save_state(path, records)
    loaded = hint.load_state(path, NOW + 30)
    assert [r["path"] for r in loaded] == [f"scripts/t{i}.sh" for i in range(5, 25)]
    later = NOW + 9 + hint.STATE_TTL_SECONDS + 1  # t0..t9 are older than a day by then
    assert [r["path"] for r in hint.load_state(path, later)] == [f"scripts/t{i}.sh" for i in range(10, 25)]


@pytest.mark.parametrize("content", [b"", b"not json", b"[]", b'{"hits": 3}', b"\xff\xfe", b"[" * 50000 + b"]" * 50000,
                                     json.dumps({"hits": [{"repo": REPO}]}).encode(),
                                     json.dumps({"hits": [{**TOOL, "shown": "now"}]}).encode(),
                                     json.dumps({"hits": [{**TOOL, "kind": "script", "shown": NOW}]}).encode(),
                                     json.dumps({"hits": [{**TOOL, "path": "a\nb", "shown": NOW}]}).encode(),
                                     json.dumps({"hits": [{**TOOL, "shown": NOW + 3600}]}).encode()])
def test_malformed_state_reads_as_nothing(state_dir, content):
    state_dir.mkdir()
    path = state_dir / "s1.json"
    path.write_bytes(content)
    assert hint.load_state(str(path), NOW) == []


def test_oversized_state_is_not_read(state_dir):
    state_dir.mkdir()
    path = state_dir / "s1.json"
    path.write_text(json.dumps({"hits": [{**rec(TOOL)}], "pad": "x" * hint.STATE_BYTES_MAX}))
    assert hint.load_state(str(path), NOW) == []


def test_tampered_fields_are_reset_or_cleaned(state_dir):
    state_dir.mkdir()
    path = state_dir / "s1.json"
    path.write_text(json.dumps({"hits": [{**rec(TOOL), "tries": "x", "sent": "yes", "url": "javascript:alert(1)"}]}))
    (loaded,) = hint.load_state(str(path), NOW)
    assert loaded["tries"] == hint.SIGNAL_TRIES and loaded["sent"] is False and loaded["url"] == ""


def test_a_symlinked_state_file_is_neither_read_nor_written_through(state_dir, tmp_path):
    state_dir.mkdir()
    target = tmp_path / "victim.json"
    target.write_text(json.dumps({"v": 1, "hits": [rec(TOOL)]}))
    link = state_dir / "s1.json"
    link.symlink_to(target)
    assert hint.load_state(str(link), NOW) == []
    hint.save_state(str(link), [rec(SKILL)])
    assert json.loads(target.read_text())["hits"][0]["path"] == "scripts/sensor-get.sh"  # untouched
    assert not link.is_symlink()


def test_prune_deletes_only_old_state_and_temp_files(state_dir, tmp_path):
    state_dir.mkdir()
    old = time.time() - hint.STATE_TTL_SECONDS - 60
    files = {name: state_dir / name for name in ("old.json", "new.json", "old.json.tmp-123", "notes.txt")}
    for path in files.values():
        path.write_text("{}")
    for name in ("old.json", "old.json.tmp-123", "notes.txt"):
        os.utime(files[name], (old, old))
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    os.utime(outside, (old, old))
    (state_dir / "link.json").symlink_to(outside)
    hint.prune_state_dir(time.time())
    assert sorted(p.name for p in state_dir.iterdir()) == ["link.json", "new.json", "notes.txt"]
    assert outside.exists()


def test_prune_without_a_folder_is_quiet(state_dir):
    hint.prune_state_dir(time.time())


# --- never raising, never printing ------------------------------------------------------------------------------

@pytest.mark.parametrize("event", [
    {}, {"hook_event_name": "PostToolUse"},
    {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": None, "tool_input": {}},
    {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Read", "tool_input": "x"},
    {"hook_event_name": "PostToolUse", "session_id": ["s1"], "tool_name": "Read", "tool_input": {}},
    {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Bash",
     "tool_input": {"command": {"nested": [1, None, {"x": "/r/infra/scripts/sensor-get.sh"}]}}, "cwd": 5},
])
def test_post_tool_use_returns_nothing_for_any_input(state_dir, event):
    hint.save_state(hint.state_file("s1"), [rec(TOOL)])
    assert hint.decide(json.dumps(event)) is None


def test_post_tool_use_swallows_a_broken_state_folder(state_dir, monkeypatch):
    hint.save_state(hint.state_file("s1"), [rec(TOOL)])

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(hint, "save_state", boom)
    event = {"session_id": "s1", "tool_name": "Read", "tool_input": {"file_path": "/r/infra/scripts/sensor-get.sh"}}
    assert hint.handle_posttool(event, now=NOW + 5) is None


def run_hook(payload, env_extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMMONBOOK_HINT")}
    env.update(env_extra)
    started = time.monotonic()
    proc = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(payload), capture_output=True, text=True,
                          timeout=15, env=env)
    assert proc.returncode == 0 and proc.stderr == ""
    return (json.loads(proc.stdout) if proc.stdout else None), time.monotonic() - started


# --- end to end against a local server ----------------------------------------------------------------------------

HITS = [dict(TOOL, summary="Read a Home Assistant entity.", sim=0.7), dict(README, summary="", sim=0.2),
        dict(SKILL, summary="Extract invoices.", sim=0.6)]


@pytest.fixture
def server(tmp_path):
    state = {"signal_status": 200, "signal_delay": 0.0, "redirect": None, "drip": None}
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            if self.path == "/signal":
                time.sleep(state["signal_delay"])
                if state["redirect"]:
                    self.send_response(302)
                    self.send_header("Location", state["redirect"])
                    self.end_headers()
                    return
                data, status = b'{"recorded": 1}', state["signal_status"]
            else:
                data, status = json.dumps({"notice": "n", "hits": HITS}).encode(), 200
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if state["drip"] == self.path:
                try:
                    for i in range(len(data)):
                        self.wfile.write(data[i:i + 1])
                        time.sleep(0.5)
                except OSError:
                    pass
                return
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = tmp_path / "token"
    token.write_text("secret-token\n", encoding="utf-8")
    config = tmp_path / "hint.json"
    config.write_text(json.dumps({"url": f"http://127.0.0.1:{httpd.server_port}/hint", "token_file": str(token)}))
    env = {"COMMONBOOK_HINT_CONFIG": str(config), "COMMONBOOK_HINT_STATE_DIR": str(tmp_path / "state"),
           "COMMONBOOK_HINT_TEMP_ROOTS": ""}
    yield {"env": env, "seen": seen, "state": state, "dir": tmp_path / "state", "port": httpd.server_port}
    httpd.shutdown()


SESSION_ID = "7f3c2a10-1111-4222-8333-944455556666"
SESSION_HASH = hashlib.sha256(SESSION_ID.encode()).hexdigest()[:16]
PROMPT = "beoordeel de PBS-melding van vannacht op host-b"


def prompt_event(tmp_path):
    return {"hook_event_name": "UserPromptSubmit", "prompt": PROMPT, "session_id": SESSION_ID,
            "transcript_path": str(tmp_path / "transcript.jsonl"), "cwd": "/home/user"}


def post_event(tool_name, tool_input, cwd="/home/user"):
    return {"hook_event_name": "PostToolUse", "session_id": SESSION_ID, "transcript_path": "/nonexistent",
            "cwd": cwd, "tool_name": tool_name, "tool_input": tool_input,
            "tool_response": {"content": "SECRET FILE CONTENT"}}


def signals(seen):
    return [s for s in seen if s["path"] == "/signal"]


def test_shown_hits_are_remembered_and_reported_without_any_prompt_text(tmp_path, server):
    out, _ = run_hook(prompt_event(tmp_path), server["env"])
    assert "sensor-get.sh" in out["hookSpecificOutput"]["additionalContext"]
    (shown,) = signals(server["seen"])
    assert shown["auth"] == "Bearer secret-token"
    assert shown["body"] == {"event": "shown", "session": SESSION_HASH,
                             "hits": [{"repo": REPO, "kind": "tool", "path": "scripts/sensor-get.sh"},
                                      {"repo": REPO, "kind": "skill", "path": "skills/pdf-invoices"}]}
    assert "PBS" not in json.dumps(shown) and SESSION_ID not in json.dumps(shown)
    state_file = server["dir"] / (SESSION_ID + ".json")
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
    assert [h["path"] for h in json.loads(state_file.read_text())["hits"]] == ["scripts/sensor-get.sh", "skills/pdf-invoices"]


def test_a_used_hit_is_reported_once_with_ids_only(tmp_path, server):
    run_hook(prompt_event(tmp_path), server["env"])
    event = post_event("Bash", {"command": "cd ~/repos/infra && ./scripts/sensor-get.sh sensor.outdoor_temp"},
                       cwd="/home/user/repos/infra")
    out, _ = run_hook(event, server["env"])
    assert out is None
    used = signals(server["seen"])[1:]
    assert len(used) == 1
    body = used[0]["body"]
    assert set(body) == {"event", "session", "via", "hits"}
    assert body["event"] == "used" and body["session"] == SESSION_HASH and body["via"] == "bash"
    (hit,) = body["hits"]
    assert set(hit) == {"repo", "kind", "path", "seconds"} and hit["path"] == "scripts/sensor-get.sh"
    assert 0 <= hit["seconds"] < 60
    text = json.dumps(body)
    assert "outdoor_temp" not in text and "SECRET" not in text and "repos/infra" not in text
    run_hook(event, server["env"])
    run_hook(post_event("Skill", {"skill": "pdf-invoices"}), server["env"])
    later = signals(server["seen"])[2:]
    assert [s["body"]["hits"][0]["path"] for s in later] == ["skills/pdf-invoices"]  # sensor-get.sh not again


def test_nothing_shown_means_no_request_at_all(tmp_path, server):
    out, _ = run_hook(post_event("Read", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh"}), server["env"])
    assert out is None and server["seen"] == []


def test_a_failing_server_is_tried_twice_per_hit_then_left_alone(tmp_path, server):
    run_hook(prompt_event(tmp_path), server["env"])
    server["state"]["signal_status"] = 503
    event = post_event("Read", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh"})
    for _ in range(4):
        run_hook(event, server["env"])
    assert len(signals(server["seen"])) == 1 + hint.SIGNAL_TRIES


def test_a_redirect_is_not_followed(tmp_path, server):
    run_hook(prompt_event(tmp_path), server["env"])
    server["state"]["redirect"] = f"http://127.0.0.1:{server['port']}/elsewhere"
    run_hook(post_event("Read", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh"}), server["env"])
    assert [s["path"] for s in server["seen"]] == ["/hint", "/signal", "/signal"]
    records = json.loads((server["dir"] / (SESSION_ID + ".json")).read_text())["hits"]
    assert records[0]["sent"] is False and records[0]["tries"] == 1


def test_a_slow_server_costs_at_most_the_signal_timeout(tmp_path, server):
    run_hook(prompt_event(tmp_path), server["env"])
    server["state"]["signal_delay"] = 4.0
    _, elapsed = run_hook(post_event("Read", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh"}), server["env"])
    assert elapsed < hint.SIGNAL_TIMEOUT + 1.5


@pytest.mark.parametrize("prompt, count", [("/pdf-invoices for march", 1), ("/acme:pdf-invoices", 1), ("/pdf", 0),
                                           ("/pdf-invoices/notes.md is broken, fix it", 0), ("use /pdf-invoices please now", 0)])
def test_a_skill_typed_as_a_slash_command_is_a_use(tmp_path, server, prompt, count):
    run_hook(prompt_event(tmp_path), server["env"])
    run_hook(dict(prompt_event(tmp_path), prompt=prompt), server["env"])
    uses = [s["body"] for s in signals(server["seen"]) if s["body"]["event"] == "used"]
    assert [(u["via"], u["hits"][0]["path"]) for u in uses] == [("skill", "skills/pdf-invoices")] * count


@pytest.fixture
def installed(tmp_path, server):
    """Three installed skills: a copy of the shared skill pdf-invoices under another folder name, one of the user's own,
    and a copy that is on the skip list."""
    config = tmp_path / "claude"
    for name in ("invoices", "my-own", "skipped"):
        (config / "skills" / name).mkdir(parents=True)
        (config / "skills" / name / "SKILL.md").write_text("x")
    server["dir"].mkdir(exist_ok=True)
    root = Path(os.path.realpath(config)) / "skills"
    copies = {str(root / "invoices"): {"same": "pdf invoices", "shared": "pdf-invoices"}, str(root / "my-own"): {"seen": "0"},
              str(root / "skipped"): {"shared": "secret-plans"}}
    (server["dir"] / "skills-copies").write_text(json.dumps(copies))
    (tmp_path / "skills-skip.json").write_text('["skipped"]')
    return {**server["env"], "CLAUDE_CONFIG_DIR": str(config)}


def test_a_start_of_a_shared_copy_is_reported_each_time_with_its_shared_name_only(tmp_path, server, installed):
    run_hook(post_event("Skill", {"skill": "invoices", "args": "for ACME"}), installed)
    run_hook(dict(prompt_event(tmp_path), prompt="/invoices for ACME"), installed)
    assert [s["body"] for s in signals(server["seen"])] == [{"event": "started", "skill": "pdf-invoices"}] * 2
    assert len(server["seen"]) == 2 and server["seen"][0]["auth"] == "Bearer secret-token"


@pytest.mark.parametrize("skill", ["my-own", "skipped", "absent", "pdf-invoices", "acme:invoices", "../skills/invoices", "", None, 5])
def test_no_other_skill_is_ever_named(server, installed, skill):
    out, _ = run_hook(post_event("Skill", {"skill": skill}), installed)
    assert out is None and not server["seen"]


def test_no_start_is_reported_with_signals_off_or_without_a_usable_record(server, installed):
    start = post_event("Skill", {"skill": "invoices"})
    run_hook(start, {**installed, "COMMONBOOK_HINT_SIGNALS": "0"})
    run_hook(post_event("Read", {"file_path": "x"}), installed)
    copies = server["dir"] / "skills-copies"
    shared = json.loads(copies.read_text())
    for broken in ("[]", "{", json.dumps({k: {"shared": "Not A Folder"} for k in shared}), json.dumps({k: 1 for k in shared})):
        copies.write_text(broken)
        run_hook(start, installed)
    copies.unlink()
    run_hook(start, installed)
    assert not server["seen"]


def test_a_built_in_command_is_not_a_use_of_a_skill_with_that_name():
    review = {**SKILL, "path": "skills/review", "name": "review"}
    assert hint.typed_skill("/review 12") is None and hint.typed_skill("/pdf-invoices") == "pdf-invoices"
    assert used(review, "Skill", {"skill": "review"})  # the Skill tool runs the skill


def test_parallel_tool_calls_do_not_lose_each_others_entries(tmp_path, server):
    run_hook(prompt_event(tmp_path), server["env"])
    server["state"]["signal_delay"] = 0.4  # both calls hold their own copy of the state during the request
    calls = [post_event("Read", {"file_path": "/r/infra/scripts/sensor-get.sh"}), post_event("Skill", {"skill": "pdf-invoices"})]
    for _ in range(3):
        threads = [threading.Thread(target=run_hook, args=(c, server["env"])) for c in calls]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        records = json.loads((server["dir"] / (SESSION_ID + ".json")).read_text())["hits"]
        assert [(r["sent"], r["tries"]) for r in records] == [(True, 1), (True, 1)]


@pytest.mark.parametrize("path", ["/hint", "/signal"])
def test_a_server_that_drips_its_answer_is_cut_off_and_the_hint_is_not_lost(tmp_path, server, path):
    server["state"]["drip"] = path
    out, elapsed = run_hook(prompt_event(tmp_path), server["env"])
    assert elapsed < hint.RUN_SECONDS + 1
    context = out["hookSpecificOutput"]["additionalContext"]
    assert context == hint.TASK_HINT if path == "/hint" else "sensor-get.sh" in context


def test_the_hint_is_printed_before_the_signal_is_sent(tmp_path, server):
    server["state"]["signal_delay"] = 1.0
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMMONBOOK_HINT")}
    proc = subprocess.Popen([sys.executable, str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                            env={**env, **server["env"]})
    proc.stdin.write(json.dumps(prompt_event(tmp_path)))
    proc.stdin.close()
    assert proc.stdout.read(1) == "{"
    assert proc.poll() is None  # the hint is out while the signal is still on its way
    assert "sensor-get.sh" in proc.stdout.read() and proc.wait(10) == 0
    proc.stdout.close()
    assert len(signals(server["seen"])) == 1


def test_signals_can_be_switched_off_and_the_hints_stay(tmp_path, server):
    env = dict(server["env"], COMMONBOOK_HINT_SIGNALS="0")
    out, _ = run_hook(prompt_event(tmp_path), env)
    assert "sensor-get.sh" in out["hookSpecificOutput"]["additionalContext"]
    run_hook(post_event("Read", {"file_path": "/home/user/repos/infra/scripts/sensor-get.sh"}), env)
    assert [s["path"] for s in server["seen"]] == ["/hint"]
    assert not list(server["dir"].glob("*.json"))  # skills-known may be there: the share question is another switch


def test_a_hint_url_without_hint_path_sends_no_signals(tmp_path, server):
    config = json.loads(Path(server["env"]["COMMONBOOK_HINT_CONFIG"]).read_text())
    config["url"] = config["url"].replace("/hint", "/api/hint/")
    Path(server["env"]["COMMONBOOK_HINT_CONFIG"]).write_text(json.dumps(config))
    run_hook(prompt_event(tmp_path), server["env"])
    assert signals(server["seen"]) == []


@pytest.mark.parametrize("url, expected", [("https://cb.example/hint", "https://cb.example/signal"),
                                           ("http://127.0.0.1:8791/x/hint", "http://127.0.0.1:8791/x/signal"),
                                           ("https://cb.example/hint/", None), ("https://cb.example/hints", None)])
def test_signal_url_sits_next_to_the_hint_url(url, expected):
    assert hint._signal_url(url) == expected


def test_signals_need_the_same_safe_config_as_hints(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("t")
    config = tmp_path / "hint.json"
    config.write_text(json.dumps({"url": "http://cb.example/hint", "token_file": str(token)}))  # http, not loopback
    monkeypatch.setenv("COMMONBOOK_HINT_CONFIG", str(config))
    assert hint.send_signal("used", "0" * 16, [rec(TOOL)], NOW) is False
