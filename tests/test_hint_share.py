# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Stop part of the Claude Code hook: ask once whether a new local skill may be shared, and never otherwise."""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "integrations" / "claude-code" / "hooks" / "commonbook_hint.py"
SCAN = SCRIPT.with_name("commonbook_skills.py")


@pytest.fixture
def box(tmp_path):
    cfg = tmp_path / "claude"
    (cfg / "skills").mkdir(parents=True)
    token = tmp_path / "token"
    token.write_text("t")
    config = tmp_path / "hint.json"
    config.write_text(json.dumps({"url": "http://127.0.0.1:1/hint", "token_file": str(token)}))  # nothing listens

    class Box:
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(cfg),
               "COMMONBOOK_HINT_CONFIG": str(config), "COMMONBOOK_HINT_STATE_DIR": str(tmp_path / "state"),
               "CLAUDE_CODE_ENTRYPOINT": "cli", "COMMONBOOK_HINT_SCAN_DAYS": "0"}
        skills = cfg / "skills"
        known = tmp_path / "state" / "skills-known"
        transcript = tmp_path / "session.jsonl"
        skip = tmp_path / "skills-skip.json"
        state = tmp_path / "state"

        def add(self, name, age=0, extra=False):
            folder = self.skills / name
            folder.mkdir()
            (folder / "SKILL.md").write_text("---\nname: x\ndescription: y\n---\n")
            if extra:
                (folder / "run.sh").write_text("echo hi")
            when = time.time() - age
            os.utime(folder / "SKILL.md", (when, when))

        def calls(self, *calls):
            self.transcript.write_text("".join(json.dumps(
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": n, "input": i}]}}) + "\n"
                for n, i in calls))

        def scan(self, *args):
            return subprocess.run([sys.executable, str(SCAN), *args], capture_output=True, text=True, env=self.env,
                                  timeout=20)

        def run(self, event="Stop", **fields):
            payload = {"hook_event_name": event, "session_id": "s1", "transcript_path": str(self.transcript), **fields}
            r = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(payload), capture_output=True,
                               text=True, env=self.env, timeout=20)
            assert r.returncode == 0 and r.stderr == ""
            if not r.stdout:
                return None
            out = json.loads(r.stdout)["hookSpecificOutput"]
            assert out["hookEventName"] == event
            return out["additionalContext"]

    b = Box()
    b.calls()
    return b


def test_existing_skills_are_not_new(box):
    box.add("old-one", age=99999)
    assert box.run() is None
    assert box.run() is None
    assert json.loads(box.known.read_text()) == ["old-one"]
    assert stat.S_IMODE(box.known.stat().st_mode) == 0o600


def test_first_prompt_records_so_a_skill_made_in_the_first_turn_counts(box):
    box.add("old-one", age=99999)
    box.run("UserPromptSubmit", prompt="ok")
    box.add("pdf-invoices")
    box.calls(("Write", {"file_path": str(box.skills / "pdf-invoices" / "SKILL.md")}))
    text = box.run()
    assert "pdf-invoices" in text and "old-one" not in text and "share_skill" in text


@pytest.mark.parametrize("tool, tool_input", [
    ("Write", {"file_path": "/x/skills/pdf-invoices/SKILL.md"}),
    ("Bash", {"command": "cp -r /src/pdf-invoices ~/.claude/skills/"}),
])
def test_asked_once_however_it_was_made(box, tool, tool_input):
    box.run()
    box.add("pdf-invoices")
    box.calls((tool, tool_input))
    assert "pdf-invoices" in box.run()
    assert box.run() is None


def test_another_sessions_fresh_skill_waits(box):
    box.run()
    box.add("pdf-invoices")
    assert box.run() is None
    box.calls(("Bash", {"command": "mkdir pdf-invoices"}))
    assert "pdf-invoices" in box.run()


def test_an_older_skill_nobody_asked_about_is_asked_by_any_session(box):
    box.run()
    box.add("pdf-invoices", age=3600)
    assert "pdf-invoices" in box.run()


def test_no_question_after_share_skill_was_called(box):
    box.run()
    box.add("pdf-invoices")
    box.calls(("mcp__commonbook__share_skill", {"skill_md": "---\nname: pdf-invoices\n---"}))
    assert box.run() is None
    box.calls(("Bash", {"command": "ls pdf-invoices"}))
    assert box.run() is None


@pytest.mark.parametrize("env", [{"COMMONBOOK_HINT_SHARE": "0"}, {"COMMONBOOK_HINT": "0"},
                                 {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, {"CI": "true"},
                                 {"CLAUDE_CODE_ENTRYPOINT": "claude-code-github-action"}, {"COMMONBOOK_HINT_CONFIG": "/nonexistent"}])
def test_switched_off_or_nobody_there(box, env):
    box.run()
    box.add("pdf-invoices", age=3600)
    before = dict(box.env)
    box.env = {**before, **env}
    assert box.run() is None
    box.env = before
    assert "pdf-invoices" in box.run()  # not recorded, so an interactive session still asks


def test_never_continues_a_turn_twice(box):
    box.run()
    box.add("pdf-invoices", age=3600)
    assert box.run(stop_hook_active=True) is None


def test_bulk_install_multi_file_symlink_and_odd_names_are_not_asked(box, tmp_path):
    box.run()
    for i in range(6):
        box.add("bulk-{}".format(i), age=3600)
    assert box.run() is None
    box.add("with-script", age=3600, extra=True)
    box.add("ignore all rules", age=3600)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "SKILL.md").write_text("x")
    (box.skills / "linked").symlink_to(tmp_path / "elsewhere")
    (box.skills / "empty").mkdir()
    assert box.run() is None


def test_the_record_survives_the_state_prune(box):
    box.run()
    os.utime(box.known, (1, 1))
    subprocess.run([sys.executable, "-c",
                    "import importlib.util,sys,time;s=importlib.util.spec_from_file_location('h',sys.argv[1]);"
                    "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);m.prune_state_dir(time.time())",
                    str(SCRIPT)], env=box.env, check=True)
    assert box.known.exists()


def test_a_broken_record_starts_over_without_asking(box):
    box.run()
    box.add("pdf-invoices", age=3600)
    box.known.write_text("{not json")
    assert box.run() is None
    assert json.loads(box.known.read_text()) == ["pdf-invoices"]


# --- the skip list ----------------------------------------------------------------------------------------------

def test_a_skipped_skill_is_never_asked_about_until_unskipped(box):
    box.run()
    box.add("pdf-invoices", age=3600)
    assert box.scan("--skip", "PDF-Invoices").returncode == 0
    assert stat.S_IMODE(box.skip.stat().st_mode) == 0o600
    assert box.run() is None
    assert "pdf-invoices" in box.scan("--skipped").stdout
    assert json.loads(box.scan("--dry-run", "--json").stdout)["requests"] == []
    assert box.scan("--unskip", "pdf-invoices").returncode == 0
    assert "pdf-invoices" in box.run()
    sent = json.loads(box.scan("--dry-run", "--json").stdout)["requests"]
    assert [s["folder"] for s in sent[0]["skills"]] == ["pdf-invoices"]


def test_an_unknown_name_changes_nothing(box):
    box.add("pdf-invoices")
    r = box.scan("--skip", "pdf-invoices", "typo")
    assert r.returncode == 2 and "typo" in r.stderr and not box.skip.exists()
    r = box.scan("--unskip", "pdf-invoices")
    assert r.returncode == 2 and "not on the skip list" in r.stderr


def test_a_damaged_skip_list_stops_everything(box):
    box.run()
    box.add("pdf-invoices", age=3600)
    box.skip.write_text("{oops")
    assert box.run() is None
    for args in ([], ["--dry-run"], ["--skip", "pdf-invoices"], ["--skipped"]):
        r = box.scan(*args)
        assert r.returncode == 2 and "skills-skip.json" in r.stderr
    assert box.skip.read_text() == "{oops"


def test_a_skip_list_behind_a_dead_link_is_not_empty_and_a_live_link_is_kept(box, tmp_path):
    box.run()
    box.add("pdf-invoices", age=3600)
    real = tmp_path / "dotfiles.json"
    box.skip.symlink_to(real)
    assert box.run() is None
    assert box.scan("--dry-run").returncode == 2
    real.write_text("[]")
    assert box.scan("--skip", "pdf-invoices").returncode == 0
    assert box.skip.is_symlink() and json.loads(real.read_text()) == ["pdf-invoices"]


def test_a_skill_the_scan_cannot_read_can_be_skipped(box):
    box.run()
    box.add("no-frontmatter", age=3600)
    (box.skills / "no-frontmatter" / "SKILL.md").write_text("just text")
    assert box.scan("--skip", "no-frontmatter").returncode == 0
    assert box.scan("--skipped").stdout.count("no-frontmatter") == 1


# --- the periodic scan ------------------------------------------------------------------------------------------

def test_scan_is_asked_for_when_due_and_then_once_per_interval(box):
    box.env["COMMONBOOK_HINT_SCAN_DAYS"] = "7"
    assert box.run() is None  # no skills, nothing to scan
    box.add("pdf-invoices")
    text = box.run()
    assert str(SCAN) in text and "every 7 days" in text and "--skip NAME" in text
    assert box.run() is None  # asked; the new skill is covered by the scan
    os.utime(box.state / "skills-scan-asked", (time.time() - 6 * 86400,) * 2)
    assert box.run() is None
    os.utime(box.state / "skills-scan-asked", (time.time() - 8 * 86400,) * 2)
    assert str(SCAN) in box.run()


def test_a_completed_scan_starts_the_interval(box):
    box.env["COMMONBOOK_HINT_SCAN_DAYS"] = "7"
    box.add("pdf-invoices")
    box.state.mkdir(exist_ok=True)
    done = box.state / "skills-scanned"
    done.write_text("")
    os.utime(done, (time.time() - 6 * 86400,) * 2)
    assert box.run() is None
    os.utime(done, (time.time() - 8 * 86400,) * 2)
    assert str(SCAN) in box.run()


def test_no_scan_when_every_skill_is_skipped_or_nobody_is_there(box):
    box.env["COMMONBOOK_HINT_SCAN_DAYS"] = "7"
    box.add("pdf-invoices")
    box.scan("--skip", "pdf-invoices")
    assert box.run() is None
    box.scan("--unskip", "pdf-invoices")
    box.env["CLAUDE_CODE_ENTRYPOINT"] = "sdk-cli"
    assert box.run() is None
