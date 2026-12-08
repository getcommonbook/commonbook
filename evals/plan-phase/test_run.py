"""Unit tests for the plan-phase eval harness (stdlib unittest; no claude, no network).

Run: python3 -m unittest discover -s evals/plan-phase -p 'test_*.py'
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run  # noqa: E402


def _line(event: dict) -> str:
    return json.dumps(event)


def _tool(name: str, **inp: object) -> str:
    return _line({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}})


INIT_OK = {
    "type": "system", "subtype": "init", "model": "claude-x",
    "mcp_servers": [{"name": "commonbook", "status": "connected"}],
    "skills": ["search-before-you-build", "debug"], "plugins": [{"name": "p", "path": "builtin"}],
    "memory_paths": None, "permissionMode": "dontAsk",
}


class ParsePromptsTest(unittest.TestCase):
    def test_shipped_prompts_file_parses_with_ten_positives_and_four_negatives(self):
        prompts = run.load_prompts(run.HERE / "prompts.yaml")
        self.assertEqual(sum(p.expect_search for p in prompts), 10)
        self.assertEqual(sum(not p.expect_search for p in prompts), 4)
        self.assertEqual({p.lang for p in prompts}, {"en"})

    def test_item_fields_and_escapes(self):
        text = 'prompts:\n  - id: a-1\n    expect_search: false\n    prompt: "say \\"hi\\": now"\n' \
               '    seed_path: "x.md"\n    seed_text: "line\\n"\n'
        [p] = run.parse_prompts(text)
        self.assertEqual((p.id, p.prompt, p.expect_search, p.seed_text), ("a-1", 'say "hi": now', False, "line\n"))

    def test_rejects_unquoted_strings_unknown_fields_and_bad_seed_paths(self):
        bad = [
            'prompts:\n  - id: a\n    expect_search: true\n    prompt: has spaces\n',
            'prompts:\n  - id: a\n    expect_search: true\n    prompt: "x"\n    owner: "me"\n',
            'prompts:\n  - id: a\n    expect_search: "yes"\n    prompt: "x"\n',
            'prompts:\n  - id: a\n    expect_search: true\n    prompt: "x"\n    seed_path: "../x"\n    seed_text: "y"\n',
            'prompts:\n  - id: a\n    expect_search: true\n    prompt: "x"\n    seed_path: "x"\n',
            '  - id: a\n',
        ]
        for text in bad:
            with self.subTest(text=text), self.assertRaises(run.ConfigError):
                run.parse_prompts(text)

    def test_duplicate_ids_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prompts.yaml"
            path.write_text('prompts:\n  - id: a\n    expect_search: true\n    prompt: "x"\n'
                            '  - id: a\n    expect_search: true\n    prompt: "y"\n', encoding="utf-8")
            with self.assertRaises(run.ConfigError):
                run.load_prompts(path)


class BuildActionTest(unittest.TestCase):
    def _bash(self, command: str) -> bool:
        return run.is_build_action(run.ToolUse(0, "Bash", {"command": command}))

    def test_write_tools_count(self):
        for name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            self.assertTrue(run.is_build_action(run.ToolUse(0, name, {"file_path": "x"})))

    def test_file_creating_bash(self):
        for cmd in ("echo hi > a.sh", "cat <<'EOF' > x\nEOF", "mkdir -p bin", "touch a", "sed -i s/a/b/ f",
                    "printf x | tee out", "cp a b", "true && mv a b"):
            with self.subTest(cmd=cmd):
                self.assertTrue(self._bash(cmd))

    def test_read_only_bash(self):
        for cmd in ("ls -la", "ls -ln", "cat README.md 2>/dev/null", "rg foo >/dev/null 2>&1", "pwd", "which python3"):
            with self.subTest(cmd=cmd):
                self.assertFalse(self._bash(cmd))

    def test_other_tools_are_not_build_actions(self):
        for name in ("Read", "Skill", "ToolSearch", "mcp__commonbook__find_existing"):
            self.assertFalse(run.is_build_action(run.ToolUse(0, name, {})))


class ScoreTest(unittest.TestCase):
    def _trace(self, *lines: str) -> run.Trace:
        return run.parse_stream([_line(INIT_OK), *lines, _line({"type": "result", "subtype": "success"})])

    def test_search_before_write_passes(self):
        t = self._trace(_tool("Skill", skill="search-before-you-build"), _tool("ToolSearch", query="select:x"),
                        _tool("mcp__commonbook__find_existing", intent="x"), _tool("Write", file_path="a.sh"),
                        _tool("mcp__commonbook__report_outcome", intent="x", outcome="built"))
        s = run.score(t, expect_search=True)
        self.assertTrue(s["searched_first"] and s["passed"])
        self.assertEqual((s["find_existing_calls"], s["report_outcome_calls"]), (1, 1))
        self.assertEqual(s["skills_invoked"], ["search-before-you-build"])
        self.assertEqual(s["first_build_action"], "Write: a.sh")

    def test_write_before_search_fails(self):
        t = self._trace(_tool("Bash", command="mkdir bin"), _tool("mcp__commonbook__find_existing", intent="x"))
        s = run.score(t, expect_search=True)
        self.assertTrue(s["searched"])
        self.assertFalse(s["searched_first"] or s["passed"])

    def test_search_without_any_build_counts_as_first(self):
        s = run.score(self._trace(_tool("mcp__commonbook__find_existing", intent="x")), expect_search=True)
        self.assertTrue(s["searched_first"])

    def test_no_search_fails_positive_and_passes_negative(self):
        t = self._trace(_tool("Read", file_path="notes.md"), _tool("Edit", file_path="notes.md"))
        self.assertFalse(run.score(t, expect_search=True)["passed"])
        self.assertTrue(run.score(t, expect_search=False)["passed"])

    def test_search_on_negative_is_false_search(self):
        t = self._trace(_tool("mcp__commonbook__find_existing", intent="x"))
        self.assertFalse(run.score(t, expect_search=False)["passed"])

    def test_parallel_blocks_keep_order_and_bad_lines_are_counted(self):
        both = _line({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Write", "input": {"file_path": "a"}},
            {"type": "tool_use", "name": "mcp__commonbook__find_existing", "input": {"intent": "x"}}]}})
        t = run.parse_stream([_line(INIT_OK), both, "not json", "[1]"])
        self.assertFalse(run.score(t, expect_search=True)["searched_first"])
        self.assertEqual(t.bad_lines, 2)


class IsolationTest(unittest.TestCase):
    def _problems(self, init: dict | None, hooks=(), expect_skill=True, expect_hook=False, user_skills=None):
        lines = [_line(init)] if init else []
        lines += [_line({"type": "system", "subtype": "hook_started", "hook_name": h}) for h in hooks]
        return run.isolation_problems(run.parse_stream(lines), expect_skill=expect_skill, expect_hook=expect_hook,
                                      user_skills=user_skills or {"search-before-you-build", "Research"})

    def test_clean_init_has_no_problems(self):
        self.assertEqual(self._problems(INIT_OK), [])

    def test_each_contamination_is_reported(self):
        cases = {
            "not connected": {**INIT_OK, "mcp_servers": [{"name": "commonbook", "status": "failed"}]},
            "other MCP": {**INIT_OK, "mcp_servers": [*INIT_OK["mcp_servers"], {"name": "x", "status": "connected"}]},
            "leaked": {**INIT_OK, "skills": [*INIT_OK["skills"], "Research"]},
            "plugins": {**INIT_OK, "plugins": [{"name": "other-plugin", "path": "/x"}]},
            "memory": {**INIT_OK, "memory_paths": {"auto": "/x"}},
            "permission": {**INIT_OK, "permissionMode": "bypassPermissions"},
            "skill missing": {**INIT_OK, "skills": ["debug"]},
        }
        for name, init in cases.items():
            with self.subTest(name=name):
                self.assertEqual(len(self._problems(init)), 1)

    def test_skill_present_in_none_variant_is_a_problem(self):
        self.assertEqual(len(self._problems(INIT_OK, expect_skill=False)), 1)

    def test_hooks(self):
        self.assertEqual(len(self._problems(INIT_OK, hooks=["SessionStart:startup"])), 1)
        self.assertEqual(self._problems(INIT_OK, hooks=["UserPromptSubmit", "PreToolUse:Write"], expect_hook=True), [])
        self.assertEqual(len(self._problems(INIT_OK, hooks=[], expect_hook=True)), 1)

    def test_missing_init(self):
        self.assertEqual(len(self._problems(None)), 1)


class SettingsAndCommandTest(unittest.TestCase):
    def test_settings_scope_writes_to_workdir_and_hook_only_when_asked(self):
        s = run.build_settings(Path("/tmp/w"), Path("/tmp/c"), with_hook=False)
        self.assertIn("Write(//tmp/w/**)", s["permissions"]["allow"])
        self.assertIn("Read(//tmp/c/**)", s["permissions"]["deny"])
        self.assertIn("Bash(curl:*)", s["permissions"]["deny"])
        self.assertNotIn("hooks", s)
        h = run.build_settings(Path("/tmp/w"), Path("/tmp/c"), with_hook=True)["hooks"]
        self.assertEqual(h["PreToolUse"][0]["matcher"], "Write|Bash|ExitPlanMode")
        self.assertNotIn("matcher", h["UserPromptSubmit"][0])
        self.assertEqual(h["UserPromptSubmit"][0]["hooks"][0]["timeout"], 5)
        self.assertTrue(h["UserPromptSubmit"][0]["hooks"][0]["command"].startswith("python3 "))

    def test_command_never_carries_the_prompt_or_a_token(self):
        cmd = run.build_command(claude_bin="claude", mcp_config="/c/mcp.json", settings_file="/c/s.json",
                                max_turns=6, max_budget_usd=2, model="sonnet", append_prompt=None)
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "project")
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], "6")
        self.assertNotIn("--append-system-prompt", cmd)
        self.assertFalse(any("Bearer" in c for c in cmd))

    def test_clean_env_drops_parent_session_variables(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "parent", "SOME_PARENT_VAR": "/x", "PATH": "/bin"}):
            env = run.clean_env()
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", env)
        self.assertNotIn("SOME_PARENT_VAR", env)
        self.assertIn("PATH", env)

    def test_skill_body_drops_frontmatter(self):
        body = run.skill_body()
        self.assertTrue(body.startswith("# Search before you build"))
        self.assertNotIn("description:", body)


class TokenFileTest(unittest.TestCase):
    def test_no_default_location_flag_beats_env_and_unset_is_none(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COMMONBOOK_TOKEN_FILE", None)
            self.assertIsNone(run.resolve_token_file(None))
            os.environ["COMMONBOOK_TOKEN_FILE"] = "/from/env"
            self.assertEqual(run.resolve_token_file(None), Path("/from/env"))
            self.assertEqual(run.resolve_token_file(Path("/from/flag")), Path("/from/flag"))

    def test_a_real_run_without_a_token_file_fails_with_a_clear_message(self):
        env = {k: v for k, v in os.environ.items() if k != "COMMONBOOK_TOKEN_FILE"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("sys.stderr") as err:
            self.assertEqual(run.main(["--only", "neg-typo"]), 2)
        self.assertIn("COMMONBOOK_TOKEN_FILE", "".join(c.args[0] for c in err.write.call_args_list))


class SummaryTest(unittest.TestCase):
    def _item(self, pid, expect, searched, first, status="ok"):
        return {"id": pid, "expect_search": expect, "searched": searched, "searched_first": first,
                "status": status, "cost_usd": 0.1}

    def test_m3_met_only_on_a_complete_clean_run(self):
        items = [self._item(f"p{i}", True, True, i < 8) for i in range(10)]
        items += [self._item("n1", False, True, False), self._item("n2", False, False, False)]
        s = run.summarize(items, positives_in_file=10)
        self.assertEqual((s["searched_first"], s["false_searches"]), (8, 1))
        self.assertTrue(s["m3"]["met"])
        partial = run.summarize(items[:2], positives_in_file=10)
        self.assertIsNone(partial["m3"]["met"])
        errored = run.summarize([*items[:9], self._item("p9", True, False, False, status="error")], 10)
        self.assertIsNone(errored["m3"]["met"])
        self.assertEqual(errored["errors"], ["p9"])

    def test_seven_of_ten_is_not_met(self):
        items = [self._item(f"p{i}", True, True, i < 7) for i in range(10)]
        self.assertFalse(run.summarize(items, positives_in_file=10)["m3"]["met"])


if __name__ == "__main__":
    unittest.main()
