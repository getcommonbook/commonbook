# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for integrations/claude-code/install.sh (real script, fake `claude` on PATH, tmp CLAUDE_CONFIG_DIR)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "integrations" / "claude-code"
SECRET = "s3cr3t-token-VALUE-9f2a"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq is required by install.sh")

FAKE_CLAUDE = """#!/usr/bin/env bash
# Fake claude: logs its arguments, keeps "registered" state in a file.
echo "$@" >> "$FAKE_CLAUDE_LOG"
state="$FAKE_CLAUDE_STATE"
case "$1 $2" in
  "mcp get")    [ -f "$state" ] || exit 1; echo "commonbook:"; echo "  URL: $FAKE_CLAUDE_URL"; exit 0 ;;
  "mcp add-json") cat > "$FAKE_CLAUDE_STDIN"; touch "$state"; echo "Added"; exit 0 ;;
  "mcp remove") rm -f "$state"; exit 0 ;;
esac
exit 0
"""


@pytest.fixture
def env(tmp_path):
    """A copy of the installer with a placeholder hook, an empty config dir and a fake claude."""
    proj = tmp_path / "proj" / "integrations" / "claude-code"
    proj.mkdir(parents=True)
    shutil.copy(SRC / "install.sh", proj / "install.sh")
    shutil.copytree(SRC / "skills", proj / "skills")
    (proj / "hooks").mkdir()
    (proj / "hooks" / "commonbook_hint.py").write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n")
    (proj / "hooks" / "commonbook_skills.py").write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n")

    cfg = tmp_path / "cfg"
    cfg.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "claude"
    fake.write_text(FAKE_CLAUDE)
    fake.chmod(0o755)

    token_file = tmp_path / "token"
    token_file.write_text(SECRET + "\n")
    token_file.chmod(0o600)

    e = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}  # also when Claude Code runs the tests
    e.update(
        CLAUDE_CONFIG_DIR=str(cfg),
        PATH=f"{bindir}{os.pathsep}{e['PATH']}",
        FAKE_CLAUDE_LOG=str(tmp_path / "claude.log"),
        FAKE_CLAUDE_STATE=str(tmp_path / "claude.state"),
        FAKE_CLAUDE_STDIN=str(tmp_path / "claude.stdin"),
        FAKE_CLAUDE_URL="https://cb.example/mcp",
    )
    return {
        "script": proj / "install.sh",
        "cfg": cfg,
        "env": e,
        "token_file": token_file,
        "log": tmp_path / "claude.log",
        "state": tmp_path / "claude.state",
        "stdin": tmp_path / "claude.stdin",
        "skill_src": SRC / "skills" / "search-before-you-build",
    }


def run(env, *args, path=None):
    e = dict(env["env"])
    if path is not None:
        e["PATH"] = path
    return subprocess.run(
        ["bash", str(env["script"]), *args], env=e, capture_output=True, text=True, timeout=60
    )


def hook_commands(settings: dict) -> list[str]:
    out = []
    for entries in settings.get("hooks", {}).values():
        for entry in entries:
            out += [h.get("command", "") for h in entry.get("hooks", [])]
    return [c for c in out if "commonbook_hint.py" in c]


def load(cfg: Path) -> dict:
    return json.loads((cfg / "settings.json").read_text())


def test_fresh_install(env):
    cfg = env["cfg"]
    r = run(env)
    assert r.returncode == 0, r.stderr

    assert (cfg / "skills" / "search-before-you-build" / "SKILL.md").is_file()
    hook = cfg / "commonbook" / "hooks" / "commonbook_hint.py"
    assert hook.is_file()
    assert oct(hook.stat().st_mode & 0o777) == "0o644"
    scan = cfg / "commonbook" / "hooks" / "commonbook_skills.py"
    assert scan.is_file() and oct(scan.stat().st_mode & 0o777) == "0o644"
    assert "commonbook_skills" not in (cfg / "settings.json").read_text(), "the scan is run by hand, not a hook"

    s = load(cfg)
    cmd = f'[ ! -r "{hook}" ] || python3 "{hook}"'
    assert s["hooks"]["UserPromptSubmit"] == [
        {"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}
    ]
    assert s["hooks"]["PreToolUse"] == [
        {"matcher": "Write|Bash|ExitPlanMode", "hooks": [{"type": "command", "command": cmd, "timeout": 5}]}
    ]
    assert s["hooks"]["PostToolUse"] == [
        {"matcher": POST, "hooks": [{"type": "command", "command": cmd, "timeout": 5}]}
    ]
    assert not list(cfg.glob("settings.json.bak-commonbook-*")), "no backup when there was no settings.json"
    assert not list(cfg.glob(".settings.json.commonbook.*")), "temp file left behind"


def test_second_run_is_idempotent(env):
    cfg = env["cfg"]
    (cfg / "settings.json").write_text(json.dumps({"model": "opus", "hooks": {}}))
    assert run(env).returncode == 0
    first = (cfg / "settings.json").read_bytes()
    baks = sorted(p.name for p in cfg.glob("settings.json.bak-commonbook-*"))
    tree = sorted(str(p.relative_to(cfg)) for p in cfg.rglob("*"))

    r = run(env)
    assert r.returncode == 0, r.stderr
    assert (cfg / "settings.json").read_bytes() == first
    assert sorted(p.name for p in cfg.glob("settings.json.bak-commonbook-*")) == baks
    assert sorted(str(p.relative_to(cfg)) for p in cfg.rglob("*")) == tree
    assert "nothing to change" in r.stdout
    assert len(hook_commands(load(cfg))) == 4


def test_existing_hooks_and_keys_preserved_with_backup(env):
    cfg = env["cfg"]
    original = {
        "model": "opus",
        "permissions": {"allow": ["Bash(ls:*)"]},
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo mine", "timeout": 3}]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo bash"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}],
        },
    }
    (cfg / "settings.json").write_text(json.dumps(original, indent=2))
    r = run(env)
    assert r.returncode == 0, r.stderr

    s = load(cfg)
    assert s["model"] == "opus"
    assert s["permissions"] == original["permissions"]
    assert s["hooks"]["Stop"][0] == original["hooks"]["Stop"][0]
    assert len(s["hooks"]["Stop"]) == 2
    assert s["hooks"]["UserPromptSubmit"][0] == original["hooks"]["UserPromptSubmit"][0]
    assert s["hooks"]["PreToolUse"][0] == original["hooks"]["PreToolUse"][0]
    assert len(s["hooks"]["UserPromptSubmit"]) == 2
    assert len(s["hooks"]["PreToolUse"]) == 2
    assert len(hook_commands(s)) == 4

    baks = list(cfg.glob("settings.json.bak-commonbook-*"))
    assert len(baks) == 1
    assert json.loads(baks[0].read_text()) == original


def test_uninstall_restores_pre_install_hooks(env):
    cfg = env["cfg"]
    original = {
        "model": "opus",
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo mine"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "echo stop"}]}],
        },
    }
    (cfg / "settings.json").write_text(json.dumps(original, indent=2))
    assert run(env, "--url", "https://cb.example/mcp", "--token-file", str(env["token_file"])).returncode == 0
    assert env["state"].exists()

    r = run(env, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert load(cfg) == original
    assert not (cfg / "commonbook").exists()
    assert not (cfg / "skills" / "search-before-you-build").exists()
    assert not env["state"].exists(), "mcp server should have been removed"
    assert "mcp remove --scope user commonbook" in env["log"].read_text()


def test_uninstall_from_fresh_install_leaves_no_hooks(env):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    assert run(env, "--uninstall").returncode == 0
    assert load(cfg) == {}
    assert run(env, "--uninstall").returncode == 0  # second uninstall is a no-op


def test_uninstall_keeps_foreign_hook_in_same_entry(env):
    cfg = env["cfg"]
    shared = {
        "hooks": {
            "UserPromptSubmit": [
                {"hooks": [
                    {"type": "command", "command": "echo mine"},
                    {"type": "command", "command": f"python3 {cfg}/commonbook/hooks/commonbook_hint.py", "timeout": 5},
                ]}
            ]
        }
    }
    (cfg / "settings.json").write_text(json.dumps(shared))
    assert run(env, "--uninstall").returncode == 0
    assert load(cfg) == {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}


def test_dry_run_changes_nothing(env):
    cfg = env["cfg"]
    (cfg / "settings.json").write_text(json.dumps({"model": "opus"}))
    before = (cfg / "settings.json").read_bytes()
    listing = sorted(str(p.relative_to(cfg)) for p in cfg.rglob("*"))

    r = run(env, "--dry-run", "--url", "https://cb.example/mcp", "--token-file", str(env["token_file"]))
    assert r.returncode == 0, r.stderr
    assert (cfg / "settings.json").read_bytes() == before
    assert sorted(str(p.relative_to(cfg)) for p in cfg.rglob("*")) == listing
    assert not env["state"].exists()
    assert "add" not in (env["log"].read_text() if env["log"].exists() else "").split()
    assert "would" in r.stdout


def test_dry_run_uninstall_changes_nothing(env):
    cfg = env["cfg"]
    assert run(env, "--url", "https://cb.example/mcp", "--token-file", str(env["token_file"])).returncode == 0
    before = (cfg / "settings.json").read_bytes()
    listing = sorted(str(p.relative_to(cfg)) for p in cfg.rglob("*"))
    r = run(env, "--uninstall", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert (cfg / "settings.json").read_bytes() == before
    assert sorted(str(p.relative_to(cfg)) for p in cfg.rglob("*")) == listing
    assert env["state"].exists()


def test_token_never_in_output_or_argv(env):
    args = ("--url", "https://cb.example/mcp", "--token-file", str(env["token_file"]))
    for extra in ((), ("--dry-run",)):
        r = run(env, *args, *extra)
        assert r.returncode == 0, r.stderr
        assert SECRET not in r.stdout + r.stderr
    r = run(env, *args)  # already registered -> skipped
    assert SECRET not in r.stdout + r.stderr
    assert "already registered" in r.stdout
    r = run(env, "--uninstall")
    assert SECRET not in r.stdout + r.stderr
    assert SECRET not in env["log"].read_text(), "token must not be on any claude command line"


def _helper_header(env) -> str:
    """Run the headersHelper command exactly as Claude Code would (through a shell)."""
    cfg = json.loads(env["stdin"].read_text())
    out = subprocess.run(cfg["headersHelper"], shell=True, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)["Authorization"]


def test_mcp_added_once_via_headers_helper(env):
    args = ("--url", "https://cb.example/mcp", "--token-file", str(env["token_file"]))
    assert run(env, *args).returncode == 0
    assert run(env, *args).returncode == 0
    adds = [ln for ln in env["log"].read_text().splitlines() if ln.startswith("mcp add")]
    assert adds == ["mcp add-json --scope user commonbook -"]

    cfg = json.loads(env["stdin"].read_text())
    assert cfg["type"] == "http" and cfg["url"] == "https://cb.example/mcp"
    assert "headers" not in cfg
    assert SECRET not in env["stdin"].read_text()
    assert _helper_header(env) == f"Bearer {SECRET}"
    assert (env["cfg"] / "commonbook" / ".mcp-added-by-installer").exists()


def test_token_file_whitespace_and_crlf_stripped(env, tmp_path):
    odd = tmp_path / "dir with space" / "tok en"
    odd.parent.mkdir()
    odd.write_bytes(b"  " + SECRET.encode() + b" \r\n\n")
    odd.chmod(0o600)
    r = run(env, "--url", "https://cb.example/mcp", "--token-file", str(odd))
    assert r.returncode == 0, r.stderr
    assert _helper_header(env) == f"Bearer {SECRET}"
    # the helper reads the file at connect time, so a rotated token is picked up
    odd.write_text("rotated-token\r\n")
    assert _helper_header(env) == "Bearer rotated-token"


def test_empty_token_file_is_an_error(env, tmp_path):
    empty = tmp_path / "empty"
    empty.write_text(" \r\n")
    empty.chmod(0o600)
    r = run(env, "--url", "https://cb.example/mcp", "--token-file", str(empty))
    assert r.returncode != 0
    assert "empty" in r.stderr
    assert not env["state"].exists()


def test_uninstall_leaves_mcp_server_it_did_not_add(env):
    env["state"].touch()  # user registered "commonbook" themselves
    assert run(env).returncode == 0
    r = run(env, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert env["state"].exists()
    assert "did not add it" in r.stdout
    assert "claude mcp remove --scope user commonbook" in r.stdout
    assert "mcp remove" not in env["log"].read_text()


def test_install_skips_existing_foreign_mcp_server_without_marker(env):
    env["state"].touch()
    r = run(env, "--url", "https://cb.example/mcp", "--token-file", str(env["token_file"]))
    assert r.returncode == 0, r.stderr
    assert not (env["cfg"] / "commonbook" / ".mcp-added-by-installer").exists()
    assert "add-json" not in env["log"].read_text()


def test_without_claude_on_path_prints_command_without_token(env, tmp_path):
    tools = _tools_dir(tmp_path, with_python=True)
    r = run(env, "--url", "https://cb.example/mcp", "--token-file", str(env["token_file"]), path=str(tools))
    assert r.returncode == 0, r.stderr
    assert "claude mcp add-json --scope user commonbook" in r.stdout
    assert SECRET not in r.stdout + r.stderr
    assert not env["log"].exists()


def _tools_dir(tmp_path: Path, with_python: bool) -> Path:
    """A PATH holding the basic tools and jq (and optionally python3), but no claude."""
    tools = tmp_path / ("tools-py" if with_python else "tools-nopy")
    tools.mkdir()
    names = ["bash", "jq", "cp", "rm", "mv", "mkdir", "rmdir", "cat", "diff", "cmp", "stat", "chmod",
             "mktemp", "date", "install", "dirname", "basename", "tr"]
    if with_python:
        names.append("python3")
    for name in names:
        found = shutil.which(name)
        if found:
            (tools / name).symlink_to(found)
    return tools


def test_missing_python3_is_a_clear_error(env, tmp_path):
    tools = _tools_dir(tmp_path, with_python=False)
    r = run(env, path=str(tools))
    assert r.returncode != 0
    assert "python3 is required" in r.stderr
    assert not (env["cfg"] / "settings.json").exists()
    # uninstall does not need python3
    assert run(env, "--uninstall", path=str(tools)).returncode == 0


def test_hook_path_with_spaces_is_quoted(env, tmp_path):
    spaced = tmp_path / "my cfg"
    spaced.mkdir()
    env["env"]["CLAUDE_CONFIG_DIR"] = str(spaced)
    assert run(env).returncode == 0
    cmds = hook_commands(load(spaced))
    path = f"{spaced}/commonbook/hooks/commonbook_hint.py"
    assert cmds == [f'[ ! -r "{path}" ] || python3 "{path}"'] * 4
    # the command must survive a shell: python3 receives the path as one argument
    out = subprocess.run(cmds[0].replace("python3", "printf '%s\\n'", 1), shell=True,
                         capture_output=True, text=True)
    assert out.stdout.strip() == f"{spaced}/commonbook/hooks/commonbook_hint.py"


def test_settings_symlink_is_written_through(env, tmp_path):
    cfg = env["cfg"]
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"model": "opus"}))
    (cfg / "settings.json").symlink_to(real)

    assert run(env).returncode == 0
    assert (cfg / "settings.json").is_symlink()
    assert json.loads(real.read_text())["model"] == "opus"
    assert len(hook_commands(json.loads(real.read_text()))) == 4

    assert run(env, "--uninstall").returncode == 0
    assert (cfg / "settings.json").is_symlink()
    assert json.loads(real.read_text()) == {"model": "opus"}


def test_hook_with_wrong_mode_is_fixed(env):
    hook = env["cfg"] / "commonbook" / "hooks" / "commonbook_hint.py"
    assert run(env).returncode == 0
    hook.chmod(0o600)
    r = run(env)
    assert r.returncode == 0, r.stderr
    assert oct(hook.stat().st_mode & 0o777) == "0o644"


def test_symlinked_skill_left_alone(env, tmp_path):
    cfg = env["cfg"]
    target = tmp_path / "mine"
    target.mkdir()
    (target / "SKILL.md").write_text("mine")
    (cfg / "skills").mkdir()
    (cfg / "skills" / "search-before-you-build").symlink_to(target)

    r = run(env)
    assert r.returncode == 0, r.stderr
    assert "symlink" in r.stdout
    assert (cfg / "skills" / "search-before-you-build").is_symlink()
    assert (target / "SKILL.md").read_text() == "mine"

    assert run(env, "--uninstall").returncode == 0
    assert (cfg / "skills" / "search-before-you-build").is_symlink()
    assert (target / "SKILL.md").read_text() == "mine"


def test_invalid_settings_json_is_not_overwritten(env):
    cfg = env["cfg"]
    (cfg / "settings.json").write_text("{not json")
    r = run(env)
    assert r.returncode != 0
    assert (cfg / "settings.json").read_text() == "{not json"


def test_url_without_token_file_is_an_error(env):
    r = run(env, "--url", "https://cb.example/mcp")
    assert r.returncode == 2


def test_hint_config_written_with_path_not_token(env):
    args = ("--url", "https://cb.example/mcp", "--token-file", str(env["token_file"]))
    assert run(env, *args).returncode == 0
    path = env["cfg"] / "commonbook" / "hint.json"
    assert json.loads(path.read_text()) == {"url": "https://cb.example/hint", "token_file": str(env["token_file"].resolve())}
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert SECRET not in path.read_text()
    second = run(env, *args)
    assert second.returncode == 0 and "hint:" not in second.stdout  # idempotent
    assert run(env, "--uninstall").returncode == 0
    assert not path.exists()


def test_no_hint_config_without_url(env):
    assert run(env).returncode == 0
    assert not (env["cfg"] / "commonbook" / "hint.json").exists()


# --- security: token file mode, plain http, the printed fallback command -------------------------------------------

URL = "https://cb.example/mcp"


def _nothing_installed(env):
    assert not (env["cfg"] / "commonbook").exists() and not (env["cfg"] / "skills").exists()
    assert not (env["cfg"] / "settings.json").exists() and not env["log"].exists()


def test_world_readable_token_file_is_refused(env):
    env["token_file"].chmod(0o644)
    r = run(env, "--url", URL, "--token-file", str(env["token_file"]))
    assert r.returncode == 2, r.stderr
    assert "refusing token file" in r.stderr and "readable by group or others (mode 644)" in r.stderr
    assert f"chmod 600 {env['token_file'].resolve()}" in r.stderr and "--allow-insecure-token-file" in r.stderr
    assert SECRET not in r.stdout + r.stderr
    _nothing_installed(env)  # refused before any change


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o664, 0o644, 0o660, 0o606])
def test_group_or_other_readable_modes_are_refused(env, mode):
    env["token_file"].chmod(mode)
    r = run(env, "--url", URL, "--token-file", str(env["token_file"]))
    assert r.returncode != 0 and "readable by group or others" in r.stderr
    _nothing_installed(env)


def test_dry_run_also_refuses_a_readable_token_file(env):
    env["token_file"].chmod(0o644)
    r = run(env, "--dry-run", "--url", URL, "--token-file", str(env["token_file"]))
    assert r.returncode == 2 and "refusing token file" in r.stderr


def test_allow_insecure_token_file_installs_with_a_warning(env):
    env["token_file"].chmod(0o644)
    r = run(env, "--url", URL, "--token-file", str(env["token_file"]), "--allow-insecure-token-file")
    assert r.returncode == 0, r.stderr
    assert "readable by group or others (mode 644)" in r.stderr and "--allow-insecure-token-file" in r.stderr
    assert SECRET not in r.stdout + r.stderr
    assert (env["cfg"] / "commonbook" / "hint.json").exists()


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_private_token_file_is_accepted_without_warning(env, mode):
    env["token_file"].chmod(mode)
    r = run(env, "--url", URL, "--token-file", str(env["token_file"]))
    assert r.returncode == 0 and "readable by group" not in r.stderr


def test_token_file_mode_is_checked_through_a_symlink(env, tmp_path):
    env["token_file"].chmod(0o644)
    link = tmp_path / "link"
    link.symlink_to(env["token_file"])
    r = run(env, "--url", URL, "--token-file", str(link))
    assert r.returncode == 2 and "readable by group or others (mode 644)" in r.stderr


@pytest.mark.parametrize("url", ["http://cb.example/mcp", "http://192.168.1.5:8791/mcp", "HTTP://10.0.0.1/mcp",
                                 "http://localhost.evil.example/mcp", "http://127.0.0.1.evil.example/mcp",
                                 "http://127.0.0.1.evil", "http://999.0.0.1/mcp", "http://127.0.0.256/mcp"])
def test_plain_http_to_a_remote_host_is_refused(env, url):
    r = run(env, "--url", url, "--token-file", str(env["token_file"]))
    assert r.returncode == 2
    assert "refusing" in r.stderr and "--allow-insecure-http" in r.stderr
    assert not (env["cfg"] / "commonbook" / "hint.json").exists() and not env["log"].exists()
    assert not (env["cfg"] / "skills").exists()  # nothing was installed


@pytest.mark.parametrize("url", ["http://127.0.0.1:8080/mcp", "http://localhost:8080/mcp", "http://[::1]:8080/mcp",
                                 "http://127.5.5.5/mcp", "https://cb.example/mcp"])
def test_loopback_http_and_https_are_accepted(env, url):
    r = run(env, "--url", url, "--token-file", str(env["token_file"]))
    assert r.returncode == 0, r.stderr
    assert "clear text" not in r.stderr
    assert "allow_insecure_http" not in (env["cfg"] / "commonbook" / "hint.json").read_text()


def test_allow_insecure_http_flag_installs_with_a_warning_and_tells_the_hook(env):
    r = run(env, "--url", "http://cb.example:8791/mcp", "--token-file", str(env["token_file"]), "--allow-insecure-http")
    assert r.returncode == 0, r.stderr
    assert "clear text" in r.stderr
    hint = json.loads((env["cfg"] / "commonbook" / "hint.json").read_text())
    assert hint["url"] == "http://cb.example:8791/hint" and hint["allow_insecure_http"] is True
    assert SECRET not in r.stdout + r.stderr


def test_other_schemes_are_an_error(env):
    r = run(env, "--url", "ftp://cb.example/mcp", "--token-file", str(env["token_file"]))
    assert r.returncode == 2 and "https://" in r.stderr


def _printed_command(stdout: str) -> str:
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip().startswith("claude mcp add-json")]
    assert len(lines) == 1, stdout
    return lines[0]


def test_printed_fallback_command_parses_and_runs(env, tmp_path):
    tools = _tools_dir(tmp_path, with_python=True)
    r = run(env, "--url", URL, "--token-file", str(env["token_file"]), path=str(tools))
    assert r.returncode == 0, r.stderr
    cmd = _printed_command(r.stdout)
    assert subprocess.run(["bash", "-n", "-c", cmd], capture_output=True, text=True).returncode == 0

    json_file = env["cfg"] / "commonbook" / "mcp-add.json"
    assert oct(json_file.stat().st_mode & 0o777) == "0o600"
    assert SECRET not in json_file.read_text() and SECRET not in r.stdout + r.stderr
    written = json.loads(json_file.read_text())
    assert written["type"] == "http" and written["url"] == URL and "headersHelper" in written

    # Run the printed line for real, with the fake claude: the JSON arrives as one argument and is the file's content.
    e = dict(env["env"])
    ran = subprocess.run(["bash", "-c", cmd], env=e, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert ran.returncode == 0, ran.stderr
    args = env["log"].read_text().rstrip("\n")
    assert args.startswith("mcp add-json --scope user commonbook ")
    assert json.loads(args[len("mcp add-json --scope user commonbook "):]) == written


def test_printed_fallback_command_survives_awkward_config_paths(env, tmp_path):
    weird = tmp_path / "my 'cfg' dir"
    weird.mkdir()
    env["env"]["CLAUDE_CONFIG_DIR"] = str(weird)
    tools = _tools_dir(tmp_path, with_python=True)
    r = run(env, "--url", URL, "--token-file", str(env["token_file"]), path=str(tools))
    assert r.returncode == 0, r.stderr
    cmd = _printed_command(r.stdout)
    assert subprocess.run(["bash", "-n", "-c", cmd], capture_output=True, text=True).returncode == 0
    ran = subprocess.run(["bash", "-c", cmd], env=env["env"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert ran.returncode == 0, ran.stderr
    assert json.loads(env["log"].read_text().split(" commonbook ", 1)[1])["url"] == URL


def test_dry_run_without_claude_writes_no_json_file(env, tmp_path):
    tools = _tools_dir(tmp_path, with_python=True)
    r = run(env, "--url", URL, "--token-file", str(env["token_file"]), "--dry-run", path=str(tools))
    assert r.returncode == 0, r.stderr
    assert not (env["cfg"] / "commonbook" / "mcp-add.json").exists()
    assert "claude mcp add-json --scope user commonbook" in r.stdout


def test_uninstall_removes_the_fallback_json_file(env, tmp_path):
    tools = _tools_dir(tmp_path, with_python=True)
    assert run(env, "--url", URL, "--token-file", str(env["token_file"]), path=str(tools)).returncode == 0
    json_file = env["cfg"] / "commonbook" / "mcp-add.json"
    assert json_file.exists()
    assert run(env, "--uninstall", path=str(tools)).returncode == 0
    assert not json_file.exists()


@pytest.mark.parametrize("url", ["http://localhost@evil.example/mcp", "http://evil.example#@localhost/mcp",
                                 "http://evil.example?@127.0.0.1/mcp", "http://evil.example\\@localhost/mcp",
                                 "http://localhost\\@evil.example/mcp", "http://user@cb.example/mcp",
                                 "https://user@cb.example/mcp", "http://[::1]@evil.example/mcp",
                                 "http://evil.example:80#@localhost/mcp", "http://localhost ok@evil.example/mcp",
                                 "http:///mcp", "http://:8791/mcp", "http://localhost:99999999/mcp"])
def test_urls_with_an_ambiguous_authority_are_refused_even_with_allow_insecure_http(env, url):
    """Fable F8: ``http://evil#@localhost`` was taken for a loopback URL. A URL whose host depends on the parser
    (userinfo, ``#``, ``?``, backslash, whitespace before the path) is malformed, with or without the override."""
    for extra in ((), ("--allow-insecure-http",)):
        r = run(env, "--url", url, "--token-file", str(env["token_file"]), *extra)
        assert r.returncode == 2 and "malformed --url" in r.stderr, (url, extra, r.stderr)
        _nothing_installed(env)


@pytest.mark.parametrize("url", ["http://localhost:8791/hint", "http://[::1]:8080/", "http://127.0.0.1:8080/mcp",
                                 "HTTP://LocalHost:1/mcp", "http://localhost./mcp", "http://127.1.2.3/mcp"])
def test_clean_loopback_urls_are_accepted_over_http(env, url):
    r = run(env, "--url", url, "--token-file", str(env["token_file"]))
    assert r.returncode == 0, r.stderr
    assert "clear text" not in r.stderr


# --- PostToolUse (reuse signals) and the hook's state folder --------------------------------------------------------

POST = "Read|Edit|MultiEdit|Write|NotebookEdit|Grep|Glob|Bash|Skill|WebFetch|mcp__.*"


def test_upgrade_adds_post_tool_use_and_fixes_an_old_matcher(env):
    cfg = env["cfg"]
    hook = cfg / "commonbook" / "hooks" / "commonbook_hint.py"
    cmd = f'python3 "{hook}"'
    old = {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}],
                     "PreToolUse": [{"matcher": "Write", "hooks": [{"type": "command", "command": cmd, "timeout": 5}]}],
                     "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
    (cfg / "settings.json").write_text(json.dumps(old))
    r = run(env)
    assert r.returncode == 0, r.stderr
    s = load(cfg)
    assert s["hooks"]["PreToolUse"][0]["matcher"] == "Write|Bash|ExitPlanMode"
    assert s["hooks"]["PostToolUse"] == [
        {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo mine"}]},
        {"matcher": POST, "hooks": [{"type": "command", "command": f'[ ! -r "{hook}" ] || {cmd}', "timeout": 5}]},
    ]
    assert hook_commands(s) == [f'[ ! -r "{hook}" ] || {cmd}'] * 4  # the entries that were there too
    assert "PostToolUse(" in r.stdout


def test_an_entry_whose_hook_file_is_gone_does_not_block_the_prompt(env):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    hook = cfg / "commonbook" / "hooks" / "commonbook_hint.py"
    hook.write_text("print('a hint')\n")
    command = hook_commands(load(cfg))[0]
    assert subprocess.run(command, shell=True, capture_output=True, text=True).stdout == "a hint\n"
    hook.unlink()
    r = subprocess.run(command, shell=True, capture_output=True, text=True)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")  # python3 itself would exit with 2, which blocks a prompt


def test_a_command_the_user_changed_is_left_as_it_is(env):
    cfg = env["cfg"]
    mine = f'COMMONBOOK_HINT_MIN_SIM=0.5 python3 "{cfg}/commonbook/hooks/commonbook_hint.py"'
    (cfg / "settings.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": mine}]}]}}))
    assert run(env).returncode == 0
    assert load(cfg)["hooks"]["Stop"] == [{"hooks": [{"type": "command", "command": mine}]}]


@pytest.mark.parametrize("name", ["settings.json", "settings.local.json"])
def test_uninstall_stops_at_invalid_json_with_everything_still_there(env, name):
    cfg = env["cfg"]
    assert run(env, "--url", URL, "--token-file", str(env["token_file"])).returncode == 0
    good = (cfg / "settings.json").read_text()
    (cfg / name).write_text(good[:-3])
    before = {p: p.read_bytes() for p in cfg.rglob("*") if p.is_file()}
    for extra in ((), ("--dry-run",)):
        r = run(env, "--uninstall", *extra)
        assert r.returncode == 1 and f"{name} is not a JSON object" in r.stderr and "Nothing was changed" in r.stderr
        assert {p: p.read_bytes() for p in cfg.rglob("*") if p.is_file()} == before and env["state"].exists()


def test_uninstall_also_cleans_settings_local_json(env):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    local = cfg / "settings.local.json"
    local.write_text(json.dumps({"model": "opus", **load(cfg)}))
    r = run(env, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert json.loads(local.read_text()) == {"model": "opus"} and load(cfg) == {}


def test_a_second_install_does_not_double_entries_in_settings_local_json(env):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    current = load(cfg)
    old = json.loads(json.dumps(current))
    old["hooks"]["PostToolUse"][0]["matcher"] = "Read"
    old["hooks"]["Stop"][0]["hooks"][0]["command"] = f'python3 "{cfg}/commonbook/hooks/commonbook_hint.py"'
    local = cfg / "settings.local.json"
    local.write_text(json.dumps({"model": "opus", **old}))
    (cfg / "settings.json").write_text("{}")
    assert "settings.local.json" in run(env, "--dry-run").stdout
    r = run(env)
    assert r.returncode == 0, r.stderr
    assert load(cfg) == {} and json.loads(local.read_text()) == {"model": "opus", **current}
    assert "nothing to change" in run(env).stdout


def test_an_install_adds_only_the_entries_that_neither_settings_file_has(env):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    s = load(cfg)
    local = cfg / "settings.local.json"
    local.write_text(json.dumps({"hooks": {"Stop": s["hooks"].pop("Stop")}}))
    before = local.read_text()
    del s["hooks"]["PreToolUse"]
    (cfg / "settings.json").write_text(json.dumps(s))
    assert run(env).returncode == 0
    assert set(load(cfg)["hooks"]) == {"UserPromptSubmit", "PreToolUse", "PostToolUse"} and local.read_text() == before


def test_an_install_stops_at_an_invalid_settings_local_json(env):
    (env["cfg"] / "settings.local.json").write_text("{")
    r = run(env)
    assert r.returncode == 1 and "settings.local.json is not a JSON object" in r.stderr
    assert [p.name for p in env["cfg"].iterdir()] == ["settings.local.json"]


def test_uninstall_finds_its_entries_next_to_odd_ones(env):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    s = load(cfg)
    s["hooks"]["Notification"] = ["odd", {"hooks": "odd"}]
    (cfg / "settings.json").write_text(json.dumps(s))
    assert run(env, "--uninstall").returncode == 0
    assert load(cfg) == {"hooks": {"Notification": ["odd", {"hooks": "odd"}]}}


def test_uninstall_keeps_the_hook_when_the_settings_cannot_be_written(env, tmp_path):
    cfg = env["cfg"]
    real = tmp_path / "read-only.json"
    real.write_text("{}")
    (cfg / "settings.json").symlink_to(real)
    assert run(env).returncode == 0
    real.chmod(0o400)
    if os.access(real, os.W_OK):
        pytest.skip("this user can write any file")
    r = run(env, "--uninstall")
    assert r.returncode == 1 and "could not write" in r.stderr
    assert (cfg / "commonbook" / "hooks" / "commonbook_hint.py").is_file()


# --- a second run with another server ----------------------------------------------------------------------------

NEW_URL = "https://new.example/mcp"


def _adds(env):
    return [ln for ln in env["log"].read_text().splitlines() if ln.startswith(("mcp add", "mcp remove"))]


def test_another_url_moves_the_mcp_server_too(env):
    token = ("--token-file", str(env["token_file"]))
    assert run(env, "--url", URL, *token).returncode == 0
    r = run(env, "--url", NEW_URL, *token, "--dry-run")
    assert r.returncode == 0 and f"would register 'commonbook' again, now with {NEW_URL}" in r.stdout
    assert json.loads(env["stdin"].read_text())["url"] == URL
    r = run(env, "--url", NEW_URL, *token)
    assert r.returncode == 0, r.stderr
    assert json.loads(env["stdin"].read_text())["url"] == NEW_URL
    assert json.loads((env["cfg"] / "commonbook" / "hint.json").read_text())["url"] == "https://new.example/hint"
    assert _adds(env) == ["mcp add-json --scope user commonbook -", "mcp remove --scope user commonbook",
                          "mcp add-json --scope user commonbook -"]
    assert run(env, "--url", NEW_URL, *token).returncode == 0 and len(_adds(env)) == 3  # and then nothing more


def test_an_install_from_before_the_marker_held_the_url(env):
    token = ("--token-file", str(env["token_file"]))
    assert run(env, "--url", URL, *token).returncode == 0
    marker = env["cfg"] / "commonbook" / ".mcp-added-by-installer"
    marker.write_text("")
    other = env["token_file"].with_name("other-token")
    shutil.copy(env["token_file"], other)
    moved = ("--url", URL, "--token-file", str(other))  # the same URL: only the token file is another one
    assert "would register 'commonbook' again" in run(env, *moved, "--dry-run").stdout
    r = run({**env, "env": {**env["env"], "CLAUDECODE": "1"}}, *moved)
    assert r.returncode == 1 and "from a normal terminal" in r.stderr and len(_adds(env)) == 1
    assert run(env, *moved).returncode == 0 and len(_adds(env)) == 3
    assert str(other) in env["stdin"].read_text() and SECRET not in marker.read_text()
    assert run(env, *moved).returncode == 0 and len(_adds(env)) == 3  # and then nothing more


def test_another_url_inside_a_claude_code_session_removes_nothing(env):
    token = ("--token-file", str(env["token_file"]))
    assert run(env, "--url", URL, *token).returncode == 0
    env["env"]["CLAUDECODE"] = "1"
    r = run(env, "--url", NEW_URL, *token)
    assert r.returncode == 1 and "from a normal terminal" in r.stderr
    assert env["state"].exists() and len(_adds(env)) == 1


def test_another_url_leaves_a_server_somebody_else_added(env):
    env["state"].touch()
    r = run(env, "--url", NEW_URL, "--token-file", str(env["token_file"]))
    assert r.returncode == 0 and "not by this installer: left alone" in r.stdout and _adds(env) == []


def test_another_url_without_claude_on_path_says_to_remove_the_old_one(env, tmp_path):
    tools = str(_tools_dir(tmp_path, with_python=True))
    token = ("--token-file", str(env["token_file"]))
    assert "mcp remove" not in run(env, "--url", URL, *token, path=tools).stdout
    assert "mcp remove" not in run(env, "--url", URL, *token, path=tools).stdout
    assert "claude mcp remove --scope user commonbook" in run(env, "--url", NEW_URL, *token, path=tools).stdout


def test_an_old_post_tool_use_entry_of_ours_gets_the_current_matcher(env):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    s = load(cfg)
    s["hooks"]["PostToolUse"][0]["matcher"] = "Read"
    (cfg / "settings.json").write_text(json.dumps(s))
    assert run(env).returncode == 0
    assert load(cfg)["hooks"]["PostToolUse"][0]["matcher"] == POST
    assert len(load(cfg)["hooks"]["PostToolUse"]) == 1


def test_uninstall_removes_post_tool_use_and_the_state_folder(env):
    cfg = env["cfg"]
    (cfg / "settings.json").write_text(json.dumps(
        {"hooks": {"PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "echo mine"}]}]}}))
    assert run(env).returncode == 0
    state = cfg / "commonbook" / "state"
    state.mkdir(mode=0o700)
    (state / "session-1.json").write_text("{}")
    r = run(env, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert load(cfg) == {"hooks": {"PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "echo mine"}]}]}}
    assert not state.exists() and not (cfg / "commonbook").exists()
    assert "state: did remove" in r.stdout


def test_uninstall_leaves_a_symlinked_state_folder_alone(env, tmp_path):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.json").write_text("{}")
    (cfg / "commonbook" / "state").symlink_to(elsewhere)
    r = run(env, "--uninstall")
    assert r.returncode == 0, r.stderr
    assert (elsewhere / "keep.json").is_file()
    assert "is a symlink, left alone" in r.stdout


def test_skill_scan_is_installed_updated_and_removed_with_the_hook(env):
    cfg = env["cfg"]
    scan = cfg / "commonbook" / "hooks" / "commonbook_skills.py"
    assert run(env).returncode == 0 and scan.is_file()
    r = run(env)
    assert "nothing to change" in r.stdout
    scan.write_text("tampered")
    scan.chmod(0o600)
    r = run(env)
    assert "skill scan: did install" in r.stdout
    assert scan.read_text() == (env["script"].parent / "hooks" / "commonbook_skills.py").read_text()
    assert oct(scan.stat().st_mode & 0o777) == "0o644"
    r = run(env, "--uninstall", "--dry-run")
    assert "skill scan: would remove" in r.stdout and scan.is_file()
    r = run(env, "--uninstall")
    assert r.returncode == 0 and "skill scan: did remove" in r.stdout
    assert not scan.exists() and not (cfg / "commonbook").exists()


def test_skill_scan_dry_run_installs_nothing(env):
    r = run(env, "--dry-run")
    assert r.returncode == 0 and "skill scan: would install" in r.stdout
    assert not (env["cfg"] / "commonbook").exists()


def test_scan_hint_is_printed_only_after_a_real_install_with_a_url(env):
    scan = env["cfg"] / "commonbook" / "hooks" / "commonbook_skills.py"
    url = ("--url", "https://cb.example/mcp", "--token-file", str(env["token_file"]))
    assert "skills: to see" not in run(env, "--dry-run", *url).stdout
    plain = run(env)
    assert "skills: to see" not in plain.stdout
    r = run(env, *url)
    assert r.returncode == 0, r.stderr
    line = [ln for ln in r.stdout.splitlines() if ln.startswith("skills: to see")]
    assert len(line) == 1 and f"python3 {scan} --dry-run" in line[0]
    assert SECRET not in r.stdout + r.stderr
    assert "skills: to see" not in run(env, "--uninstall").stdout


def test_dry_run_uninstall_keeps_the_state_folder(env):
    cfg = env["cfg"]
    assert run(env).returncode == 0
    state = cfg / "commonbook" / "state"
    state.mkdir()
    r = run(env, "--uninstall", "--dry-run")
    assert r.returncode == 0 and "state: would remove" in r.stdout
    assert state.is_dir()


# --- a settings.json that LifeOS generates ---------------------------------------------------------------

EVENTS = {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}


ADDS = "export const INSTALLER_OWNED_KEYS = [];\nexport function mergeInstalledHooks() {}\n"
KEEPS = "export const INSTALLER_OWNED_KEYS = [];\n"  # an older one: any hooks in the overlay replace the installed ones


def lifeos(env, system=None, merge=ADDS):
    """Make the config folder look like one of LifeOS. Returns the overlay: the user's own part of the settings."""
    cfg = env["cfg"]
    (cfg / "LIFEOS/TOOLS").mkdir(parents=True)
    (cfg / "LIFEOS/USER/CONFIG").mkdir(parents=True)
    (cfg / "LIFEOS/TOOLS/MergeSettings.ts").write_text(merge)
    (cfg / "settings.system.json").write_text(json.dumps(system or {"env": {}}))
    overlay = cfg / "LIFEOS/USER/CONFIG/settings.user.json"
    overlay.write_text("{}")
    return overlay


def snippet(stderr: str) -> dict:
    """The JSON the warning tells the user to add."""
    return json.JSONDecoder().raw_decode(stderr[stderr.index("\n{\n") + 1 :])[0]


def test_no_warning_about_a_generated_file_on_a_plain_claude_code(env):
    r = run(env)
    assert "LifeOS" not in r.stdout + r.stderr


@pytest.mark.parametrize("dry", [True, False])
@pytest.mark.parametrize("system, merge", [
    ({"hooks": {"Stop": [], "PreToolUse": []}}, ADDS), ({"hooks": {"Stop": []}}, KEEPS), ({}, "older still")])
def test_a_warning_when_lifeos_will_drop_the_hooks(env, dry, system, merge):
    overlay = lifeos(env, system=system, merge=merge)
    r = run(env, *(["--dry-run"] if dry else []))
    assert r.returncode == 0, r.stderr
    assert "warning:" in r.stderr and str(overlay) in r.stderr and "can be gone" in r.stderr
    hooks = snippet(r.stderr)["hooks"]
    # "append" only where LifeOS has a list to append to: without one, some versions copy the marker into settings.json
    assert set(hooks) == EVENTS and {e for e, h in hooks.items() if isinstance(h, dict)} == set(system.get("hooks", {}))
    assert all(h["__merge"] == "append" for h in hooks.values() if isinstance(h, dict))
    hooks = {e: h["values"] if isinstance(h, dict) else h for e, h in hooks.items()}
    assert overlay.read_text() == "{}"  # the user's own file: the installer only says what to add
    if not dry:  # the same text as in settings.json: LifeOS keeps one of two identical entries
        assert json.dumps(hooks) == json.dumps(load(env["cfg"])["hooks"])


@pytest.mark.parametrize("merge", [ADDS, KEEPS])
def test_nothing_to_paste_when_this_lifeos_keeps_installed_hooks(env, merge):
    lifeos(env, merge=merge)
    r = run(env)
    assert "warning:" in r.stderr and "keeps the hooks" in r.stderr and "\n{\n" not in r.stderr
    assert ("replace every other hook" in r.stderr) == (merge == KEEPS)
    assert set(load(env["cfg"])["hooks"]) == EVENTS


def test_an_overlay_with_hooks_of_its_own_gets_ours_when_they_replace_the_installed_ones(env):
    overlay = lifeos(env, merge=KEEPS)
    overlay.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}))
    r = run(env)
    assert "can be gone" in r.stderr and set(snippet(r.stderr)["hooks"]) == EVENTS


def test_old_hooks_in_the_overlay_of_a_lifeos_that_adds_them_have_to_go(env):
    overlay = lifeos(env)
    old = {"hooks": [{"type": "command", "command": 'python3 "/x/commonbook_hint.py"', "timeout": 5}]}
    overlay.write_text(json.dumps({"hooks": {"Stop": [old]}}))
    r = run(env)
    assert "warning:" in r.stderr and "run twice" in r.stderr and "\n{\n" not in r.stderr
    assert set(load(env["cfg"])["hooks"]) == EVENTS  # kept up to date here


def test_nothing_to_paste_when_settings_local_json_has_the_hooks(env):
    assert run(env).returncode == 0
    (env["cfg"] / "settings.json").rename(env["cfg"] / "settings.local.json")
    lifeos(env, system={"hooks": {}})
    r = run(env)
    assert r.returncode == 0 and "warning" not in r.stderr


def test_hooks_in_the_lifeos_overlay_are_not_added_to_settings_json_again(env):
    overlay = lifeos(env, system={"hooks": {}})
    overlay.write_text(json.dumps(snippet(run(env, "--dry-run").stderr)))
    r = run(env)
    assert r.returncode == 0 and "warning" not in r.stderr
    assert str(overlay) in r.stdout and not (env["cfg"] / "settings.json").exists()


def test_old_hooks_in_the_lifeos_overlay_get_the_entries_to_replace_them_with(env):
    overlay = lifeos(env, system={"hooks": {}})
    old = {"hooks": [{"type": "command", "command": 'python3 "/x/commonbook_hint.py"', "timeout": 5}]}
    overlay.write_text(json.dumps({"hooks": {"Stop": [old]}}))  # a plain list is allowed there too
    r = run(env)
    assert "warning:" in r.stderr and "replace them" in r.stderr and set(snippet(r.stderr)["hooks"]) == EVENTS
    assert not (env["cfg"] / "settings.json").exists()


def test_uninstall_says_that_the_lifeos_overlay_still_has_the_hooks(env):
    overlay = lifeos(env, system={"hooks": {}})
    overlay.write_text(json.dumps(snippet(run(env).stderr)))
    r = run(env, "--uninstall")
    assert r.returncode == 0 and str(overlay) in r.stdout and hook_commands(load(env["cfg"])) == []
