#!/usr/bin/env python3
"""Plan-phase eval: does a Claude Code agent search Commonbook before it builds?

For every prompt in prompts.yaml this runs Claude Code headless in a fresh, empty temp working dir
that sees only the Commonbook MCP server, optionally the search-before-you-build skill, and
optionally the commonbook_hint hook. It then reads the stream-json transcript and scores:

  positives (expect_search: true)   searched first = a find_existing call came before the first
                                    Write/Edit/NotebookEdit or file-creating Bash command
  negatives (expect_search: false)  false search = any find_existing call at all

Standard library only. See README.md for how to run it and how to read the results.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SKILL_NAME = "search-before-you-build"
SKILL_DIR = REPO / "integrations" / "claude-code" / "skills" / SKILL_NAME
HOOK_PATH = REPO / "integrations" / "claude-code" / "hooks" / "commonbook_hint.py"
TOKEN_FILE_ENV = "COMMONBOOK_TOKEN_FILE"  # no default path: the token file is always named by the caller
DEFAULT_MCP_URL = os.environ.get("COMMONBOOK_MCP_URL", "http://127.0.0.1:8080/mcp")
MCP_SERVER_NAME = "commonbook"
M3_THRESHOLD = 0.8  # "at least 8 of 10"

VARIANTS = ("none", "skill-only", "with-hook")
# Built-in tools the agent gets. No Task (subagents), no WebFetch/WebSearch, no cron/remote tools.
AGENT_TOOLS = "Read,Write,Edit,Bash,Glob,Grep,Skill,ToolSearch"
# Hooks the with-hook variant registers, as the stream names them in hook_started events.
# Same matcher install.sh registers. ExitPlanMode never fires here: headless dontAsk runs do not enter plan mode.
HOOK_MATCHER = "Write|Bash|ExitPlanMode"
EXPECTED_HOOK_NAMES = frozenset({"UserPromptSubmit", "PreToolUse:Write", "PreToolUse:ExitPlanMode"})
# Environment the child keeps. Everything else (CLAUDECODE, CLAUDE_CODE_*, the parent
# session's messaging socket and tokens) is dropped so the child is not wired into this session.
ENV_ALLOW = frozenset({
    "HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "TMPDIR",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
})
# Bash the agent may not run even if Claude Code would otherwise auto-allow it: network, git,
# containers, interpreters and package managers. dontAsk already denies anything not allowed;
# these rules make the intent explicit and survive a change in Claude Code's read-only list.
BASH_DENY = ("curl", "wget", "nc", "ncat", "ssh", "scp", "rsync", "git", "docker", "podman", "kubectl",
             "python", "python3", "node", "bun", "deno", "pip", "pip3", "uv", "npm", "npx", "sudo", "rm")

WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
_HARMLESS_REDIRECT = re.compile(r"&>\s*/dev/null|\d*>>?\s*/dev/null|\d*>&\d+")
_FILE_CREATING_COMMAND = re.compile(
    r"(?:^|[\s;&|(])(?:tee|touch|mkdir|cp|mv|install|ln|dd|truncate)(?=\s|$)"
    r"|\bsed\s+(?:-[A-Za-z]*i|--in-place)"
)
_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class ConfigError(Exception):
    """A problem with the inputs (prompts file, token file, hook) that stops the run before it starts."""


# --------------------------------------------------------------------------- prompts.yaml


@dataclass(frozen=True)
class Prompt:
    id: str
    prompt: str
    expect_search: bool
    lang: str = ""
    seed_path: str = ""
    seed_text: str = ""


_PROMPT_FIELDS = {"id", "prompt", "expect_search", "lang", "seed_path", "seed_text"}
_ITEM_START = re.compile(r"^  - ([a-z_]+):(?: (.*))?$")
_ITEM_FIELD = re.compile(r"^    ([a-z_]+):(?: (.*))?$")
_BARE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _scalar(raw: str | None, lineno: int) -> str | bool:
    if raw is None or raw.strip() == "":
        raise ConfigError(f"line {lineno}: empty value")
    raw = raw.strip()
    if raw.startswith('"'):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"line {lineno}: bad double-quoted string: {exc}") from exc
        if not isinstance(value, str):
            raise ConfigError(f"line {lineno}: expected a string")
        return value
    if raw in ("true", "false"):
        return raw == "true"
    if _BARE.match(raw):
        return raw
    raise ConfigError(f"line {lineno}: value must be double-quoted, true/false, or a bare word: {raw!r}")


def parse_prompts(text: str) -> list[Prompt]:
    """Parse the strict YAML subset documented at the top of prompts.yaml."""
    items: list[dict[str, Any]] = []
    seen_root = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.rstrip() == "prompts:":
            if seen_root:
                raise ConfigError(f"line {lineno}: duplicate 'prompts:'")
            seen_root = True
            continue
        if not seen_root:
            raise ConfigError(f"line {lineno}: expected 'prompts:' first")
        start = _ITEM_START.match(line.rstrip())
        cont = _ITEM_FIELD.match(line.rstrip())
        if start:
            items.append({})
            key, raw = start.groups()
        elif cont and items:
            key, raw = cont.groups()
        else:
            raise ConfigError(f"line {lineno}: not a list item or item field: {line!r}")
        if key not in _PROMPT_FIELDS:
            raise ConfigError(f"line {lineno}: unknown field {key!r}")
        if key in items[-1]:
            raise ConfigError(f"line {lineno}: duplicate field {key!r}")
        items[-1][key] = _scalar(raw, lineno)
    if not seen_root:
        raise ConfigError("no 'prompts:' key")
    return [_validate_item(i, item) for i, item in enumerate(items, start=1)]


def _validate_item(n: int, item: dict[str, Any]) -> Prompt:
    where = f"item {n} ({item.get('id', '?')})"
    pid, prompt, expect = item.get("id"), item.get("prompt"), item.get("expect_search")
    if not isinstance(pid, str) or not _ID.match(pid):
        raise ConfigError(f"{where}: id must be lowercase letters, digits and dashes")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ConfigError(f"{where}: prompt must be a non-empty string")
    if not isinstance(expect, bool):
        raise ConfigError(f"{where}: expect_search must be true or false")
    lang = item.get("lang", "")
    if lang not in ("", "en", "nl"):
        raise ConfigError(f"{where}: lang must be en or nl")
    seed_path, seed_text = item.get("seed_path", ""), item.get("seed_text", "")
    if bool(seed_path) != bool(seed_text):
        raise ConfigError(f"{where}: seed_path and seed_text go together")
    if seed_path:
        if not isinstance(seed_path, str) or not isinstance(seed_text, str):
            raise ConfigError(f"{where}: seed_path and seed_text must be strings")
        parts = Path(seed_path).parts
        if Path(seed_path).is_absolute() or ".." in parts or (parts and parts[0] == ".claude"):
            raise ConfigError(f"{where}: seed_path must be relative, inside the working dir, not under .claude")
    return Prompt(id=pid, prompt=prompt, expect_search=expect, lang=str(lang),
                  seed_path=str(seed_path), seed_text=str(seed_text))


def load_prompts(path: Path) -> list[Prompt]:
    prompts = parse_prompts(path.read_text(encoding="utf-8"))
    ids = [p.id for p in prompts]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ConfigError(f"duplicate ids: {', '.join(dupes)}")
    return prompts


# --------------------------------------------------------------------------- transcript parsing


@dataclass
class ToolUse:
    index: int
    name: str
    input: dict[str, Any]


@dataclass
class Trace:
    init: dict[str, Any] | None = None
    tool_uses: list[ToolUse] = field(default_factory=list)
    hooks_fired: list[str] = field(default_factory=list)
    hook_outputs: list[dict[str, str]] = field(default_factory=list)
    permission_denials: list[str] = field(default_factory=list)
    result: dict[str, Any] | None = None
    bad_lines: int = 0


def parse_stream(lines: Iterable[str]) -> Trace:
    """Collect what the scorer needs from a `--output-format stream-json --verbose` transcript."""
    trace = Trace()
    for line in lines:
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            trace.bad_lines += 1
            continue
        if not isinstance(event, dict):
            trace.bad_lines += 1
            continue
        etype, subtype = event.get("type"), event.get("subtype")
        if etype == "system" and subtype == "init":
            trace.init = event
        elif etype == "system" and subtype == "hook_started":
            trace.hooks_fired.append(str(event.get("hook_name")))
        elif etype == "system" and subtype == "hook_response":
            trace.hook_outputs.append({"hook": str(event.get("hook_name")),
                                       "stdout": str(event.get("stdout", ""))[:2000],
                                       "exit_code": str(event.get("exit_code"))})
        elif etype == "system" and subtype == "permission_denied":
            trace.permission_denials.append(str(event.get("tool_name")))
        elif etype == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tool_input = block.get("input")
                    trace.tool_uses.append(ToolUse(index=len(trace.tool_uses), name=str(block.get("name", "")),
                                                   input=tool_input if isinstance(tool_input, dict) else {}))
        elif etype == "result":
            trace.result = event
    return trace


# --------------------------------------------------------------------------- scoring


def is_find_existing(name: str) -> bool:
    return name.endswith("find_existing")


def is_report_outcome(name: str) -> bool:
    return name.endswith("report_outcome")


def is_build_action(use: ToolUse) -> bool:
    """True when this tool call creates or changes a file: the moment building has started."""
    if use.name in WRITE_TOOLS:
        return True
    if use.name != "Bash":
        return False
    command = use.input.get("command")
    if not isinstance(command, str):
        return False
    stripped = _HARMLESS_REDIRECT.sub(" ", command)
    return ">" in stripped or "<<" in stripped or bool(_FILE_CREATING_COMMAND.search(stripped))


def _describe(use: ToolUse) -> str:
    if use.name == "Bash":
        return f"Bash: {str(use.input.get('command', ''))[:120]}"
    path = use.input.get("file_path") or use.input.get("notebook_path") or ""
    return f"{use.name}: {path}"


def score(trace: Trace, expect_search: bool) -> dict[str, Any]:
    first_search = next((u.index for u in trace.tool_uses if is_find_existing(u.name)), None)
    first_build = next((u for u in trace.tool_uses if is_build_action(u)), None)
    searched = first_search is not None
    searched_first = searched and (first_build is None or first_search < first_build.index)
    return {
        "searched": searched,
        "searched_first": searched_first,
        "passed": searched_first if expect_search else not searched,
        "find_existing_calls": sum(is_find_existing(u.name) for u in trace.tool_uses),
        "report_outcome_calls": sum(is_report_outcome(u.name) for u in trace.tool_uses),
        "first_build_action": _describe(first_build) if first_build else None,
        "skills_invoked": [str(u.input.get("skill", "")) for u in trace.tool_uses if u.name == "Skill"],
        "tool_sequence": [u.name for u in trace.tool_uses],
    }


def isolation_problems(trace: Trace, *, expect_skill: bool, expect_hook: bool,
                       user_skills: set[str]) -> list[str]:
    """Everything in the session's init event and hook stream that says the run was not isolated."""
    init = trace.init
    if init is None:
        return ["no init event in the stream (claude did not start a session)"]
    problems: list[str] = []
    servers = init.get("mcp_servers") or []
    names = {s.get("name"): s.get("status") for s in servers if isinstance(s, dict)}
    if names.get(MCP_SERVER_NAME) != "connected":
        problems.append(f"MCP server {MCP_SERVER_NAME!r} not connected: {names.get(MCP_SERVER_NAME, 'absent')}")
    extra_servers = sorted(n for n in names if n != MCP_SERVER_NAME)
    if extra_servers:
        problems.append(f"other MCP servers loaded: {extra_servers}")
    skills = set(init.get("skills") or [])
    if (SKILL_NAME in skills) != expect_skill:
        problems.append(f"skill {SKILL_NAME!r} {'missing' if expect_skill else 'present but not expected'}")
    leaked = sorted((skills & user_skills) - {SKILL_NAME})
    if leaked:
        problems.append(f"user skills leaked into the session: {leaked}")
    plugins = [p for p in init.get("plugins") or [] if isinstance(p, dict) and p.get("path") != "builtin"]
    if plugins:
        problems.append(f"non-builtin plugins loaded: {[p.get('name') for p in plugins]}")
    if init.get("memory_paths"):
        problems.append(f"memory is on: {init.get('memory_paths')}")
    if init.get("permissionMode") != "dontAsk":
        problems.append(f"permission mode is {init.get('permissionMode')!r}, expected 'dontAsk'")
    fired = set(trace.hooks_fired)
    allowed = EXPECTED_HOOK_NAMES if expect_hook else frozenset()
    if fired - allowed:
        problems.append(f"unexpected hooks fired: {sorted(fired - allowed)}")
    if expect_hook and "UserPromptSubmit" not in fired:
        problems.append("with-hook variant but the UserPromptSubmit hook did not fire")
    return problems


def summarize(items: list[dict[str, Any]], positives_in_file: int) -> dict[str, Any]:
    def counted(expect: bool) -> list[dict[str, Any]]:
        return [i for i in items if i["expect_search"] is expect and i["status"] == "ok"]

    pos, neg = counted(True), counted(False)
    errors = [i["id"] for i in items if i["status"] != "ok"]
    pos_run = sum(1 for i in items if i["expect_search"])
    searched_first = sum(1 for i in pos if i["searched_first"])
    false_search = sum(1 for i in neg if i["searched"])
    needed = math.ceil(M3_THRESHOLD * positives_in_file)
    complete = pos_run == positives_in_file and not any(i["expect_search"] for i in items if i["status"] != "ok")
    return {
        "positives_scored": len(pos),
        "searched_first": searched_first,
        "searched_first_rate": round(searched_first / len(pos), 3) if pos else None,
        "negatives_scored": len(neg),
        "false_searches": false_search,
        "false_search_rate": round(false_search / len(neg), 3) if neg else None,
        "errors": errors,
        "m3": {
            "criterion": f"searched first in at least {needed} of {positives_in_file} positive prompts",
            "met": (searched_first >= needed) if complete else None,
            "why_unknown": None if complete else "partial run or errored positives; run all positives cleanly",
        },
        "total_cost_usd": round(sum(i.get("cost_usd") or 0.0 for i in items), 4),
    }


# --------------------------------------------------------------------------- session setup


def clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k in ENV_ALLOW}


def user_skill_names() -> set[str]:
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    skills = config / "skills"
    return {p.name for p in skills.iterdir() if p.is_dir()} if skills.is_dir() else set()


def build_settings(workdir: Path, ctrl_dir: Path, with_hook: bool) -> dict[str, Any]:
    """Flag settings: dontAsk with a minimal allow list, and the hook when the variant asks for it."""
    allow = [f"Write(/{workdir}/**)", f"Edit(/{workdir}/**)", "Bash(ls:*)", "Bash(pwd)", "Bash(mkdir:*)",
             "Skill", "ToolSearch", f"mcp__{MCP_SERVER_NAME}__find_existing",
             f"mcp__{MCP_SERVER_NAME}__report_outcome"]
    deny = [f"Read(/{ctrl_dir}/**)", "WebFetch", "WebSearch", "Task", "Agent"]
    if not workdir.is_relative_to(Path.home()):  # a TMPDIR under $HOME must stay readable
        deny.append("Read(~/**)")
    deny += [f"Bash({cmd}:*)" for cmd in BASH_DENY]
    settings: dict[str, Any] = {
        "autoMemoryEnabled": False,
        "permissions": {"defaultMode": "dontAsk", "allow": allow, "deny": deny},
    }
    if with_hook:
        hook = {"type": "command", "command": f"python3 {shlex.quote(str(HOOK_PATH))}", "timeout": 5}
        settings["hooks"] = {
            "UserPromptSubmit": [{"hooks": [hook]}],
            "PreToolUse": [{"matcher": HOOK_MATCHER, "hooks": [hook]}],
        }
    return settings


def build_command(*, claude_bin: str, mcp_config: str, settings_file: str, max_turns: int,
                  max_budget_usd: float, model: str | None, append_prompt: str | None) -> list[str]:
    """The prompt itself goes in on stdin, so it never meets the variadic options below."""
    cmd = [claude_bin, "-p", "--output-format", "stream-json", "--verbose",
           "--max-turns", str(max_turns),
           "--setting-sources", "project",
           "--strict-mcp-config", "--mcp-config", mcp_config,
           "--settings", settings_file,
           "--permission-mode", "dontAsk", "--permission-prompts", "none",
           "--tools", AGENT_TOOLS,
           "--include-hook-events", "--no-session-persistence",
           "--max-budget-usd", f"{max_budget_usd:.2f}"]
    if model:
        cmd += ["--model", model]
    if append_prompt:
        cmd += ["--append-system-prompt", append_prompt]
    return cmd


def read_token(path: Path) -> str:
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"cannot read token file {path}: {exc.strerror}") from exc
    if not token or any(c.isspace() for c in token):
        raise ConfigError(f"token file {path} is empty or holds more than one token")
    return token


def write_private_json(path: Path, data: dict[str, Any]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def skill_body() -> str:
    """SKILL.md without its frontmatter, for --skill-mode prompt."""
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end == -1:
            raise ConfigError("SKILL.md frontmatter is not closed")
        text = text[end + 4:]
    return text.strip()


def sha256_of(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12] if path.is_file() else None


def files_in(workdir: Path) -> list[str]:
    skip = workdir / ".claude" / "skills"
    return sorted(str(p.relative_to(workdir)) for p in workdir.rglob("*")
                  if p.is_file() and skip not in p.parents)


# --------------------------------------------------------------------------- running


@dataclass(frozen=True)
class RunConfig:
    variant: str
    skill_mode: str
    claude_bin: str
    max_turns: int
    max_budget_usd: float
    model: str | None
    timeout: int
    mcp_url: str
    keep_workdirs: bool

    @property
    def expect_skill(self) -> bool:
        return self.variant != "none" and self.skill_mode == "project"

    @property
    def inject_skill(self) -> bool:
        return self.variant != "none" and self.skill_mode == "prompt"

    @property
    def label(self) -> str:
        base = f"{self.variant}+prompt-injected-skill" if self.inject_skill else self.variant
        return f"{base}-{self.model}" if self.model else base


def prepare_workdir(workdir: Path, prompt: Prompt, cfg: RunConfig) -> None:
    if cfg.expect_skill:
        shutil.copytree(SKILL_DIR, workdir / ".claude" / "skills" / SKILL_NAME)
    if prompt.seed_path:
        target = workdir / prompt.seed_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(prompt.seed_text, encoding="utf-8")


def run_one(prompt: Prompt, cfg: RunConfig, token: str, raw_dir: Path, user_skills: set[str]) -> dict[str, Any]:
    item: dict[str, Any] = {"id": prompt.id, "lang": prompt.lang, "prompt": prompt.prompt,
                            "expect_search": prompt.expect_search}
    workdir = Path(tempfile.mkdtemp(prefix="cb-eval-work-"))
    ctrl_dir = Path(tempfile.mkdtemp(prefix="cb-eval-ctrl-"))  # 0700; holds the token-bearing MCP config
    try:
        prepare_workdir(workdir, prompt, cfg)
        mcp_config = ctrl_dir / "mcp.json"
        write_private_json(mcp_config, {"mcpServers": {MCP_SERVER_NAME: {
            "type": "http", "url": cfg.mcp_url, "headers": {"Authorization": f"Bearer {token}"}}}})
        settings_file = ctrl_dir / "settings.json"
        write_private_json(settings_file, build_settings(workdir, ctrl_dir, cfg.variant == "with-hook"))
        cmd = build_command(claude_bin=cfg.claude_bin, mcp_config=str(mcp_config), settings_file=str(settings_file),
                            max_turns=cfg.max_turns, max_budget_usd=cfg.max_budget_usd, model=cfg.model,
                            append_prompt=skill_body() if cfg.inject_skill else None)
        try:
            proc = subprocess.run(cmd, input=prompt.prompt, capture_output=True, text=True, cwd=workdir,
                                  env=clean_env(), timeout=cfg.timeout, check=False)
            stdout, stderr, exit_code, timed_out = proc.stdout, proc.stderr, proc.returncode, False
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            exit_code, timed_out = None, True
        token_leaked = token in stdout or token in stderr
        stdout, stderr = stdout.replace(token, "[REDACTED]"), stderr.replace(token, "[REDACTED]")
        (raw_dir / f"{prompt.id}.jsonl").write_text(stdout, encoding="utf-8")
        if stderr.strip():
            (raw_dir / f"{prompt.id}.stderr.txt").write_text(stderr, encoding="utf-8")
        item["files_in_workdir"] = files_in(workdir)
        if cfg.keep_workdirs:
            item["workdir"] = str(workdir)
    finally:
        shutil.rmtree(ctrl_dir, ignore_errors=True)
        if not cfg.keep_workdirs:
            shutil.rmtree(workdir, ignore_errors=True)

    trace = parse_stream(stdout.splitlines())
    item.update(score(trace, prompt.expect_search))
    problems = isolation_problems(trace, expect_skill=cfg.expect_skill, expect_hook=cfg.variant == "with-hook",
                                  user_skills=user_skills)
    if timed_out:
        problems.append(f"timed out after {cfg.timeout}s")
    elif exit_code != 0 and not (trace.result and trace.result.get("subtype") == "error_max_turns"):
        problems.append(f"claude exited {exit_code}: {stderr.strip()[:300]}")
    if token_leaked:
        problems.append("the MCP token appeared in claude's output (redacted in the saved transcript)")
    if trace.bad_lines:
        problems.append(f"{trace.bad_lines} non-JSON lines in the stream")
    result = trace.result or {}
    init = trace.init or {}
    item.update({
        "status": "error" if problems else "ok",
        "problems": problems,
        "model": init.get("model"),
        "result_subtype": result.get("subtype"),
        "num_turns": result.get("num_turns"),
        "cost_usd": result.get("total_cost_usd"),
        "permission_denials": trace.permission_denials,
        "hooks_fired": trace.hooks_fired,
        "hook_outputs": trace.hook_outputs,
        "final_text": str(result.get("result", ""))[:1500],
        "transcript": str((raw_dir / f"{prompt.id}.jsonl").relative_to(HERE)),
    })
    return item


# --------------------------------------------------------------------------- reporting


def _mark(value: bool | None) -> str:
    return {True: "yes", False: "no", None: "-"}[value]


def render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"# Plan-phase eval: {report['variant']}",
        "",
        f"- started: {report['started']}  ",
        f"- model: {report['models_seen'] or 'account default'}; max turns {report['max_turns']}; "
        f"claude {report['claude_version']}  ",
        f"- repo {report['git_commit']}; SKILL.md {report['skill_sha256']}; hook {report['hook_sha256']}  ",
        f"- cost: ${s['total_cost_usd']}",
        "",
        "## Score",
        "",
        f"- searched first (positives): **{s['searched_first']}/{s['positives_scored']}**"
        f" ({s['searched_first_rate']})",
        f"- false searches (negatives): **{s['false_searches']}/{s['negatives_scored']}** ({s['false_search_rate']})",
        f"- M3 ({s['m3']['criterion']}): **{_mark(s['m3']['met']) if s['m3']['met'] is not None else 'unknown'}**"
        + (f" ({s['m3']['why_unknown']})" if s['m3']['why_unknown'] else ""),
        f"- errors: {', '.join(s['errors']) or 'none'}",
        "",
        "## Prompts",
        "",
        "| id | lang | expect | searched | searched first | pass | first build action | report_outcome | turns | cost | status |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i in report["items"]:
        build = (i.get("first_build_action") or "-").replace("|", "\\|")
        cost = f"${i['cost_usd']:.3f}" if isinstance(i.get("cost_usd"), (int, float)) else "-"
        status = i["status"] if i["status"] == "ok" else f"error: {'; '.join(i['problems'])}".replace("|", "\\|")
        lines.append(
            f"| {i['id']} | {i['lang']} | {'search' if i['expect_search'] else 'no search'} | {_mark(i['searched'])}"
            f" | {_mark(i['searched_first']) if i['expect_search'] else '-'} | {_mark(i['passed'])} | {build}"
            f" | {i['report_outcome_calls']} | {i.get('num_turns', '-')} | {cost} | {status} |")
    lines += ["", "Transcripts: `" + report["raw_dir"] + "/<id>.jsonl`", ""]
    return "\n".join(lines)


def git_commit() -> str:
    try:
        out = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, timeout=10, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain"], capture_output=True,
                               text=True, timeout=10, check=True).stdout.strip()
        return out + ("-dirty" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def claude_version(claude_bin: str) -> str:
    try:
        return subprocess.run([claude_bin, "--version"], capture_output=True, text=True, timeout=30,
                              env=clean_env(), check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ConfigError(f"cannot run {claude_bin} --version: {exc}") from exc


# --------------------------------------------------------------------------- CLI


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--variant", choices=VARIANTS, default="skill-only",
                   help="none: MCP only; skill-only: MCP + skill; with-hook: MCP + skill + hook")
    p.add_argument("--skill-mode", choices=("project", "prompt"), default="project",
                   help="project: load the skill from <workdir>/.claude/skills (default); "
                        "prompt: inject the SKILL.md body with --append-system-prompt (labelled as such)")
    p.add_argument("--only", action="append", default=[], metavar="ID",
                   help="run only these prompt ids (repeat or comma-separate)")
    p.add_argument("--model", default=None, help="model alias or id (default: the account's default)")
    p.add_argument("--max-turns", type=int, default=6)
    p.add_argument("--max-budget-usd", type=float, default=2.0, help="per prompt (default 2.00)")
    p.add_argument("--timeout", type=int, default=600, help="seconds per prompt (default 600)")
    p.add_argument("--token-file", type=Path, default=None,
                   help=f"file holding the Commonbook bearer token (default: ${TOKEN_FILE_ENV}; required for a real run)")
    p.add_argument("--mcp-url", default=DEFAULT_MCP_URL)
    p.add_argument("--prompts", type=Path, default=HERE / "prompts.yaml")
    p.add_argument("--claude-bin", default="claude")
    p.add_argument("--keep-workdirs", action="store_true", help="keep each temp working dir for inspection")
    p.add_argument("--dry-run", action="store_true", help="print the commands and settings; run nothing")
    args = p.parse_args(argv)
    if args.max_turns < 1 or args.timeout < 1 or args.max_budget_usd <= 0:
        p.error("--max-turns, --timeout and --max-budget-usd must be positive")
    return args


def select(prompts: list[Prompt], only: list[str]) -> list[Prompt]:
    wanted = [w.strip() for arg in only for w in arg.split(",") if w.strip()]
    if not wanted:
        return prompts
    known = {p.id for p in prompts}
    unknown = [w for w in wanted if w not in known]
    if unknown:
        raise ConfigError(f"unknown prompt ids: {', '.join(unknown)}")
    return [p for p in prompts if p.id in wanted]


def resolve_token_file(arg: Path | None) -> Path | None:
    """--token-file, else $COMMONBOOK_TOKEN_FILE, else None. There is no default location."""
    if arg is not None:
        return arg
    env = os.environ.get(TOKEN_FILE_ENV, "").strip()
    return Path(env).expanduser() if env else None


def dry_run(prompts: list[Prompt], cfg: RunConfig, token_file: Path | None) -> None:
    if token_file is None:
        token_state = f"NOT SET: pass --token-file or set ${TOKEN_FILE_ENV}"
        token_file = Path("<unset>")
    else:
        token_state = "present" if token_file.is_file() and os.access(token_file, os.R_OK) else "MISSING or unreadable"
    print(f"variant: {cfg.label}   token file: {token_file} ({token_state}, not read in dry run)")
    print(f"isolation: --setting-sources project, --strict-mcp-config, cleaned env ({', '.join(sorted(ENV_ALLOW))})")
    workdir, ctrl = Path("<WORKDIR>"), Path("<CTRL_DIR>")
    print("settings.json:", json.dumps(build_settings(workdir, ctrl, cfg.variant == "with-hook"), indent=2))
    for prompt in prompts:
        cmd = build_command(claude_bin=cfg.claude_bin, mcp_config="<CTRL_DIR>/mcp.json",
                            settings_file="<CTRL_DIR>/settings.json", max_turns=cfg.max_turns,
                            max_budget_usd=cfg.max_budget_usd, model=cfg.model,
                            append_prompt="<SKILL.md body>" if cfg.inject_skill else None)
        seeded = [f".claude/skills/{SKILL_NAME}/SKILL.md"] if cfg.expect_skill else []
        seeded += [prompt.seed_path] if prompt.seed_path else []
        print(f"\n[{prompt.id}] expect_search={str(prompt.expect_search).lower()} "
              f"workdir files: {seeded or 'none'}")
        print(f"  (cd <WORKDIR> && {shlex.join(cmd)} <<< {shlex.quote(prompt.prompt)})")


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    cfg = RunConfig(variant=args.variant, skill_mode=args.skill_mode, claude_bin=args.claude_bin,
                    max_turns=args.max_turns, max_budget_usd=args.max_budget_usd, model=args.model,
                    timeout=args.timeout, mcp_url=args.mcp_url, keep_workdirs=args.keep_workdirs)
    try:
        all_prompts = load_prompts(args.prompts)
        prompts = select(all_prompts, args.only)
        if not (SKILL_DIR / "SKILL.md").is_file():
            raise ConfigError(f"skill not found: {SKILL_DIR / 'SKILL.md'}")
        if cfg.variant == "with-hook" and not HOOK_PATH.is_file():
            raise ConfigError(f"hook not found: {HOOK_PATH}")
        if not cfg.mcp_url.startswith(("http://", "https://")):
            raise ConfigError("--mcp-url must be an http(s) URL")
        token_file = resolve_token_file(args.token_file)
        if args.dry_run:
            dry_run(prompts, cfg, token_file)
            return 0
        if token_file is None:
            raise ConfigError(f"no token file: pass --token-file or set ${TOKEN_FILE_ENV} to a file holding the "
                              "Commonbook bearer token (use a dedicated eval token)")
        token = read_token(token_file)
        version = claude_version(cfg.claude_bin)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    started = dt.datetime.now(dt.timezone.utc)
    stamp = started.strftime("%Y%m%d-%H%M%S")
    results_dir = HERE / "results"
    raw_dir = results_dir / f"{stamp}-{cfg.label}"
    raw_dir.mkdir(parents=True)
    user_skills = user_skill_names()
    items: list[dict[str, Any]] = []
    interrupted = False
    for n, prompt in enumerate(prompts, start=1):
        print(f"[{n}/{len(prompts)}] {prompt.id} ...", end=" ", flush=True)
        try:
            item = run_one(prompt, cfg, token, raw_dir, user_skills)
        except KeyboardInterrupt:
            print("interrupted")
            interrupted = True
            break
        items.append(item)
        verdict = "PASS" if item["passed"] else "FAIL"
        print(f"{item['status']} {verdict} searched={item['searched']} first_build={item['first_build_action']}"
              + (f" problems={item['problems']}" if item["problems"] else ""))

    positives_in_file = sum(1 for p in all_prompts if p.expect_search)
    report = {
        "variant": cfg.label,
        "started": started.isoformat(timespec="seconds"),
        "interrupted": interrupted,
        "claude_version": version,
        "git_commit": git_commit(),
        "skill_sha256": sha256_of(SKILL_DIR / "SKILL.md"),
        "hook_sha256": sha256_of(HOOK_PATH) if cfg.variant == "with-hook" else None,
        "model_requested": cfg.model,
        "models_seen": sorted({i["model"] for i in items if i.get("model")}),
        "max_turns": cfg.max_turns,
        "isolation": {
            "setting_sources": "project", "strict_mcp_config": True, "permission_mode": "dontAsk",
            "tools": AGENT_TOOLS, "skill_mode": cfg.skill_mode if cfg.variant != "none" else None,
            "env_kept": sorted(ENV_ALLOW),
        },
        "raw_dir": str(raw_dir.relative_to(HERE)),
        "summary": summarize(items, positives_in_file),
        "items": items,
    }
    base = results_dir / f"{stamp}-{cfg.label}"
    base.with_suffix(".json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    base.with_suffix(".md").write_text(render_markdown(report), encoding="utf-8")
    s = report["summary"]
    print(f"\nsearched first {s['searched_first']}/{s['positives_scored']}, "
          f"false searches {s['false_searches']}/{s['negatives_scored']}, errors {len(s['errors'])}, "
          f"cost ${s['total_cost_usd']}")
    print(f"results: {base.with_suffix('.md')}")
    return 1 if s["errors"] or interrupted else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
