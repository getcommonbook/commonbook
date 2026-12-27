# SPDX-License-Identifier: AGPL-3.0-or-later
"""The local skill scan (integrations/claude-code/hooks/commonbook_skills.py): frontmatter reading, the directory scan,
dry run, batching, every error path, output cleaning, and end-to-end runs as a subprocess against a local server."""
import ast
import functools
import hashlib
import http.server
import importlib.util
import json
import operator
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "integrations" / "claude-code" / "hooks" / "commonbook_skills.py"
_spec = importlib.util.spec_from_file_location("commonbook_skills_under_test", SCRIPT)
scan_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scan_mod)

SECRET = "tok-9f2a-SECRET-VALUE"


# --- the script itself -------------------------------------------------------------------------------------------

def test_script_is_stdlib_only_and_python39_syntax():
    source = SCRIPT.read_text(encoding="utf-8")
    assert source.startswith("# SPDX-License-Identifier: AGPL-3.0-or-later\n")
    tree = ast.parse(source, feature_version=(3, 9))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"argparse", "difflib", "functools", "hashlib", "http", "importlib", "json", "os", "re", "socket", "stat", "sys", "time",
                        "typing", "urllib"}


def test_left_out_skills_are_exactly_the_ones_the_installer_ships():
    shipped = {p.name for p in (ROOT / "integrations" / "claude-code" / "skills").iterdir() if p.is_dir()}
    assert scan_mod.COMMONBOOK_SKILLS == shipped


def test_limits_match_the_server():
    server = (ROOT / "src" / "commonbook" / "mcp" / "server.py").read_text(encoding="utf-8")
    assert "SKILLS_MAX = {}".format(scan_mod.BATCH_MAX) in server
    assert "SKILL_NAME_MAX = {}".format(scan_mod.NAME_MAX) in server
    assert "SKILL_DESCRIPTION_MAX = {}".format(scan_mod.DESCRIPTION_MAX) in server


# --- frontmatter parser ------------------------------------------------------------------------------------------

def fm(*lines):
    return "\n".join(("---",) + lines + ("---", "body text", ""))


VALID = [
    ("plain", fm("name: foo", "description: Does a thing"), {"name": "foo", "description": "Does a thing"}),
    ("plain with colon inside", fm("name: foo", "description: Use when: x"),
     {"name": "foo", "description": "Use when: x"}),
    ("plain multi-line", fm("name: foo", "description: one", "  two", "", "  three"),
     {"name": "foo", "description": "one two three"}),
    ("plain with trailing comment", fm("name: foo # the name", "description: d"), {"name": "foo", "description": "d"}),
    ("hash inside a word is text", fm("name: foo", "description: C# and F#"),
     {"name": "foo", "description": "C# and F#"}),
    ("single quoted", fm("name: 'foo'", "description: 'it''s: fine # really'"),
     {"name": "foo", "description": "it's: fine # really"}),
    ("single quoted multi-line", fm("name: foo", "description: 'a", "  b'"), {"name": "foo", "description": "a b"}),
    ("double quoted escapes", fm('name: "foo"', 'description: "tab\\there \\"q\\" \\u00e9 \\x41 \\\\"'),
     {"name": "foo", "description": 'tab here "q" \u00e9 A \\'}),
    ("double quoted multi-line", fm("name: foo", 'description: "a', '  b"'), {"name": "foo", "description": "a b"}),
    ("double quoted escaped line break", fm("name: foo", 'description: "ab\\', '   cd"'),
     {"name": "foo", "description": "abcd"}),
    ("quoted then comment", fm("name: foo", 'description: "x" # note'), {"name": "foo", "description": "x"}),
    ("folded", fm("name: foo", "description: >", "  line one", "  line two"),
     {"name": "foo", "description": "line one line two"}),
    ("folded strip", fm("name: foo", "description: >-", "  a", "", "  b"), {"name": "foo", "description": "a b"}),
    ("literal keep", fm("name: foo", "description: |+", "  a", "  b", "", ""), {"name": "foo", "description": "a b"}),
    ("literal with indent digit", fm("name: foo", "description: |2", "    deep", "  shallow"),
     {"name": "foo", "description": "deep shallow"}),
    ("value on the next line", fm("name: foo", "description:", "  next line text"),
     {"name": "foo", "description": "next line text"}),
    ("other keys are skipped", fm("allowed-tools: [Read, Grep]", "metadata:", "  a: 1", "  b: 2", "name: foo",
                                  "description: d", "model: opus"), {"name": "foo", "description": "d"}),
    ("comments and blank lines", fm("# a comment", "", "name: foo", "description: d"),
     {"name": "foo", "description": "d"}),
    ("crlf and bom", "\ufeff---\r\nname: foo\r\ndescription: d\r\n---\r\nbody", {"name": "foo", "description": "d"}),
    ("dots close the block", "---\nname: foo\ndescription: d\n...\nbody", {"name": "foo", "description": "d"}),
    ("empty value is empty", fm("name: foo", "description:"), {"name": "foo", "description": ""}),
    ("only the wanted keys are returned", fm("name: foo"), {"name": "foo"}),
]


@pytest.mark.parametrize("label, text, expected", VALID, ids=[v[0] for v in VALID])
def test_frontmatter_values(label, text, expected):
    assert scan_mod.parse_frontmatter(text) == expected


INVALID = [
    ("no frontmatter", "# just a heading\n", "no frontmatter"),
    ("empty file", "", "no frontmatter"),
    ("not closed", "---\nname: foo\ndescription: d\n", "not closed"),
    ("duplicate name", fm("name: a", "name: b", "description: d"), "name appears twice"),
    ("duplicate description", fm("name: a", "description: x", "description: y"), "description appears twice"),
    ("unclosed single quote", fm("name: foo", "description: 'oops"), "not closed"),
    ("unclosed double quote", fm("name: foo", 'description: "oops'), "not closed"),
    ("text after the closing quote", fm("name: foo", "description: 'a' b"), "after the closing quote"),
    ("unknown escape", fm("name: foo", 'description: "\\q"'), "unknown escape"),
    ("bad hex escape", fm("name: foo", 'description: "\\u12"'), "bad \\u escape"),
    ("surrogate escape", fm("name: foo", 'description: "\\ud800"'), "bad \\u escape"),
    ("flow list", fm("name: foo", "description: [a, b]"), "not text"),
    ("flow mapping", fm("name: foo", "description: {a: b}"), "not text"),
    ("block list", fm("name: foo", "description:", "  - a", "  - b"), "not text"),
    ("nested mapping", fm("name: foo", "description:", "  a: b"), "not text"),
    ("anchor", fm("name: foo", "description: &x text"), "indicator"),
    ("alias", fm("name: foo", "description: *x"), "indicator"),
    ("tag", fm("name: foo", "description: !!str text"), "indicator"),
    ("bad block header", fm("name: foo", "description: >x", "  a"), "block scalar header"),
    ("block dedent", fm("name: foo", "description: |", "    a", "  b"), "indented inconsistently"),
    ("text after a comment", fm("name: foo", "description: a # c", "  more"), "after a comment"),
    ("junk line at the left edge", fm("name: foo", "just some words", "description: d"), "not a key"),
    ("a list at the left edge", fm("- a", "- b"), "not a key"),
]


@pytest.mark.parametrize("label, text, reason", INVALID, ids=[v[0] for v in INVALID])
def test_frontmatter_that_cannot_be_read_is_an_error_not_a_guess(label, text, reason):
    with pytest.raises(scan_mod.FrontmatterError, match=re.escape(reason)):
        scan_mod.parse_frontmatter(text)


# --- the directory scan ------------------------------------------------------------------------------------------

def make_skill(root, folder, name="x", description="does x", raw=None):
    directory = Path(root) / folder
    directory.mkdir(parents=True, exist_ok=True)
    text = raw if raw is not None else "---\nname: {}\ndescription: {}\n---\nSECRET BODY LINE\n".format(name, description)
    (directory / "SKILL.md").write_text(text, encoding="utf-8")
    return directory


def skipped_for(skipped, fragment):
    return [s["reason"] for s in skipped if fragment in s["path"]]


def test_scan_finds_skills_in_order_and_ignores_folders_without_skill_md(tmp_path):
    make_skill(tmp_path, "b-skill", "bee", "does b")
    make_skill(tmp_path, "a-skill", "ay", "does a")
    (tmp_path / "not-a-skill").mkdir()
    (tmp_path / "loose.md").write_text("x")
    skills, skipped, left_out = scan_mod.scan([str(tmp_path)])
    assert [s["name"] for s in skills] == ["ay", "bee"]
    assert skills[0]["description"] == "does a" and skills[0]["source"] == str(tmp_path)
    assert skipped == [] and left_out == []


def test_a_symlinked_skill_folder_is_followed_and_counted_once(tmp_path):
    shared = tmp_path / "shared"
    make_skill(shared, "kb", "kb", "shared skill")
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "kb").symlink_to(shared / "kb")
    (skills_dir / "kb-again").symlink_to(shared / "kb")  # a second entry for the same folder
    skills, skipped, _ = scan_mod.scan([str(skills_dir)])
    assert [(s["name"], s["description"]) for s in skills] == [("kb", "shared skill")] and skipped == []


def test_a_symlinked_skill_md_is_never_followed_and_a_bad_folder_link_is_listed(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("---\nname: leaked\ndescription: leaked\n---\n")
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    real = make_skill(skills_dir, "linked-file", "x", "y")
    (real / "SKILL.md").unlink()
    (real / "SKILL.md").symlink_to(secret)
    shared = tmp_path / "shared"
    make_skill(shared, "far", "far", "d")
    (shared / "far" / "SKILL.md").unlink()
    (shared / "far" / "SKILL.md").symlink_to(secret)
    (skills_dir / "via-link").symlink_to(shared / "far")  # followed folder, but its SKILL.md is a symlink
    (skills_dir / "dangling").symlink_to(tmp_path / "nowhere")
    (skills_dir / "to-file").symlink_to(secret)
    skills, skipped, _ = scan_mod.scan([str(skills_dir)])
    assert skills == []
    assert skipped_for(skipped, "linked-file") == ["SKILL.md is a symlink, not followed"]
    assert skipped_for(skipped, "via-link") == ["SKILL.md is a symlink, not followed"]
    assert skipped_for(skipped, "dangling") == ["symlink that does not point to a directory"]
    assert skipped_for(skipped, "to-file") == ["symlink that does not point to a directory"]


def test_scan_reads_nothing_but_skill_md_and_a_fifo_cannot_hang_it(tmp_path):
    folder = make_skill(tmp_path, "one", "one", "d")
    (folder / "README.md").write_text("---\nname: other\ndescription: other\n---\n")
    fifo = tmp_path / "fifo-skill"
    fifo.mkdir()
    os.mkfifo(fifo / "SKILL.md")
    skills, skipped, _ = scan_mod.scan([str(tmp_path)])
    assert [s["name"] for s in skills] == ["one"]
    assert skipped_for(skipped, "fifo-skill") == ["SKILL.md is not a regular file"]


@pytest.mark.parametrize("raw, reason", [
    ("---\ndescription: d\n---\n", "frontmatter has no name"),
    ("---\nname: n\n---\n", "frontmatter has no description"),
    ("---\nname: n\ndescription: >\n---\n", "frontmatter has no description"),
    ("# no frontmatter\n", "no frontmatter"),
    ("---\nname: n\ndescription: 'open\n---\n", "not closed"),
])
def test_scan_lists_unreadable_skills_with_the_reason(tmp_path, raw, reason):
    make_skill(tmp_path, "bad", raw=raw)
    skills, skipped, _ = scan_mod.scan([str(tmp_path)])
    assert skills == []
    assert len(skipped) == 1 and reason in skipped[0]["reason"]
    assert skipped[0]["path"] == str(tmp_path / "bad" / "SKILL.md")


def test_scan_skips_invalid_utf8_and_a_frontmatter_beyond_the_byte_cap(tmp_path):
    (tmp_path / "latin").mkdir()
    (tmp_path / "latin" / "SKILL.md").write_bytes(b"---\nname: n\ndescription: caf\xe9\n---\n")
    make_skill(tmp_path, "huge", raw="---\nname: n\ndescription: d\n" + "# pad\n" * 20000 + "---\n")
    skills, skipped, _ = scan_mod.scan([str(tmp_path)])
    assert skills == []
    assert skipped_for(skipped, "latin") == ["SKILL.md is not valid UTF-8"]
    assert "not closed" in skipped_for(skipped, "huge")[0]


def test_a_multibyte_character_cut_by_the_byte_cap_is_not_an_error(tmp_path):
    head = "---\nname: n\ndescription: d\n---\n"
    body = "\u00e9" * (scan_mod.MAX_SKILL_MD_BYTES // 2 + 10)
    make_skill(tmp_path, "wide", raw=head + body)
    skills, skipped, _ = scan_mod.scan([str(tmp_path)])
    assert [s["name"] for s in skills] == ["n"] and skipped == []


def test_duplicate_names_keep_the_first_and_list_the_rest(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    make_skill(first, "one", "Deploy", "first one")
    make_skill(second, "two", "deploy", "second one")
    make_skill(second, "three", "other", "third")
    skills, skipped, _ = scan_mod.scan([str(first), str(second)])
    assert [(s["name"], s["description"]) for s in skills] == [("Deploy", "first one"), ("other", "third")]
    assert len(skipped) == 1 and "kept the first" in skipped[0]["reason"]
    assert skipped[0]["path"] == str(second / "two" / "SKILL.md")


def test_the_same_directory_given_twice_is_read_once(tmp_path):
    make_skill(tmp_path, "one", "one", "d")
    link = tmp_path.parent / (tmp_path.name + "-link")
    link.symlink_to(tmp_path)
    skills, skipped, _ = scan_mod.scan([str(tmp_path), str(link)])
    assert len(skills) == 1 and skipped == []


def test_the_installers_own_skill_is_left_out(tmp_path):
    make_skill(tmp_path, "search-before-you-build", "search-before-you-build", "ours")
    make_skill(tmp_path, "renamed", "Search-Before-You-Build", "ours in another folder")
    make_skill(tmp_path, "mine", "mine", "d")
    skills, skipped, left_out = scan_mod.scan([str(tmp_path)])
    assert [s["name"] for s in skills] == ["mine"]
    assert left_out == ["renamed", "search-before-you-build"] and skipped == []


def test_a_long_description_is_cut_and_flagged_and_a_long_name_is_skipped(tmp_path):
    make_skill(tmp_path, "long", "long", "word " * 400)
    make_skill(tmp_path, "exact", "exact", "x" * 1000)
    make_skill(tmp_path, "longname", "n" * 121, "d")
    make_skill(tmp_path, "namefits", "n" * 120, "d")
    skills, skipped, _ = scan_mod.scan([str(tmp_path)])
    by_name = {s["name"]: s for s in skills}
    assert len(by_name["long"]["description"]) <= 1000 and by_name["long"]["description_cut"] is True
    assert by_name["long"]["description"] == by_name["long"]["description"].strip()
    assert by_name["exact"]["description_cut"] is False and len(by_name["exact"]["description"]) == 1000
    assert "n" * 120 in by_name
    assert skipped_for(skipped, "longname") == ["name is 121 characters, the limit is 120"]


def test_outgoing_text_is_only_whitespace_collapsed(tmp_path):
    raw = '---\nname: "\u2699\\uFE0F-setup"\ndescription: "tab\\there\\u202ereversed\\u200b zero  \\u0007bell"\n---\n'
    make_skill(tmp_path, "ctl", raw=raw)
    skills, _, _ = scan_mod.scan([str(tmp_path)])
    assert skills[0]["name"] == "\u2699\ufe0f-setup"  # the variation selector survives: the server looks it up
    assert skills[0]["description"] == "tab here\u202ereversed\u200b zero \x07bell"
    [body] = scan_mod.build_requests(skills)
    assert body["skills"][0]["name"] == "\u2699\ufe0f-setup"


def test_a_name_with_nothing_visible_is_skipped(tmp_path):
    make_skill(tmp_path, "blank", raw='---\nname: "\\u200b\\u200d"\ndescription: d\n---\n')
    skills, skipped, _ = scan_mod.scan([str(tmp_path)])
    assert skills == [] and skipped_for(skipped, "blank") == ["name has no visible character"]


def test_what_is_printed_has_no_control_or_invisible_characters(tmp_path, capsys, monkeypatch):
    raw = '---\nname: "a\\x1b[31mb\\u202e"\ndescription: "tab\\there\\u200b \\u0007bell"\n---\n'
    make_skill(tmp_path / "skills", "ctl", raw=raw)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("COMMONBOOK_HINT_CONFIG", str(tmp_path / "none.json"))
    scan_mod._hook.cache_clear()
    scan_mod.main(["--dry-run"])
    out = capsys.readouterr().out
    assert "a[31mb" in out and "tab here bell" in out
    assert not any(c in out for c in "\x1b\x07\u202e\u200b")
    scan_mod._hook.cache_clear()


def test_the_folder_is_sent_only_when_it_differs_from_the_name(tmp_path):
    make_skill(tmp_path, "pdf", "pdf-tools", "d")
    make_skill(tmp_path, "same", "SAME", "d")  # equal ignoring case
    make_skill(tmp_path, "sp  aced", "sp aced", "d")  # equal after whitespace collapse
    make_skill(tmp_path, "f" * 121, "long-folder", "d")  # too long to send
    shared = tmp_path / "shared"
    make_skill(shared, "real-folder", "via-link", "d")
    (tmp_path / "entry-name").symlink_to(shared / "real-folder")
    skills, skipped, _ = scan_mod.scan([str(tmp_path)])
    folders = {s["name"]: s.get("folder") for s in skills}
    assert folders == {"pdf-tools": "pdf", "SAME": None, "sp aced": None, "long-folder": None, "via-link": "entry-name"}
    bodies = {e["name"]: e for b in scan_mod.build_requests(skills) for e in b["skills"]}
    assert bodies["pdf-tools"] == {"name": "pdf-tools", "description": "d", "folder": "pdf"}
    assert bodies["SAME"] == {"name": "SAME", "description": "d"}
    assert bodies["via-link"]["folder"] == "entry-name"


def test_the_default_skills_dir_follows_claude_config_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert scan_mod.default_config_dir() == str(tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    assert scan_mod.default_config_dir() == os.path.join(os.path.expanduser("~"), ".claude")


# --- batching ----------------------------------------------------------------------------------------------------

def fake_skills(count):
    return [{"name": "s{}".format(i), "description": "d{}".format(i), "description_cut": False, "source": "/x"}
            for i in range(count)]


@pytest.mark.parametrize("count, sizes", [(0, []), (1, [1]), (50, [50]), (51, [50, 1]), (120, [50, 50, 20])])
def test_batches_hold_at_most_fifty_in_order_with_only_name_and_description(count, sizes):
    bodies = scan_mod.build_requests(fake_skills(count))
    assert all(set(b) == {"skills"} for b in bodies)
    assert [len(b["skills"]) for b in bodies] == sizes
    flat = [e for b in bodies for e in b["skills"]]
    assert [e["name"] for e in flat] == ["s{}".format(i) for i in range(count)]
    assert all(set(e) == {"name", "description"} for e in flat)


# --- answers: shape checks and cleaning --------------------------------------------------------------------------

BATCH = [{"name": "a", "description": "d"}, {"name": "b", "description": "d"}]


def answer(*items, **extra):
    body = {"notice": "n", "similar_min_sim": 0.75, "skills": list(items)}
    body.update(extra)
    return json.dumps(body).encode()


def match(**over):
    base = {"name": "m", "repo": "git.example/o/r", "path": "skills/m", "web_url": "https://git.example/o/r/m",
            "summary": "s", "sim": 0.8}
    base.update(over)
    return base


def test_a_good_answer_is_parsed():
    parsed = scan_mod.parse_answer(answer({"name": "a", "status": "new", "match": None},
                                          {"name": "b", "status": "similar", "match": match()}), BATCH)
    assert [r["status"] for r in parsed["skills"]] == ["new", "similar"]
    assert parsed["skills"][1]["match"]["sim"] == 0.8 and parsed["similar_min_sim"] == 0.75


@pytest.mark.parametrize("raw, why", [
    (b"not json", "not JSON"),
    (b"[]", "no skills list"),
    (answer({"name": "a", "status": "new", "match": None}), "1 answers for 2 skills"),
    (answer(*[{"name": "a", "status": "new", "match": None}] * 3), "3 answers for 2 skills"),
    (answer({"name": "a", "status": "new", "match": None}, {"name": "zzz", "status": "new", "match": None}),
     "another skill"),
    (answer({"name": "a", "status": "new", "match": None}, {"name": "b", "status": "maybe", "match": None}),
     "unknown status"),
    (answer({"name": "a", "status": "new", "match": match()}, {"name": "b", "status": "new", "match": None}),
     "new but has a match"),
    (answer({"name": "a", "status": "indexed", "match": None}, {"name": "b", "status": "new", "match": None}),
     "has no match"),
    (answer("text", {"name": "b", "status": "new", "match": None}), "not an object"),
])
def test_a_malformed_answer_is_refused(raw, why):
    with pytest.raises(scan_mod.RunError) as info:
        scan_mod.parse_answer(raw, BATCH)
    assert info.value.code == scan_mod.EXIT_MALFORMED and why in info.value.message


def test_text_from_the_server_is_cleaned():
    evil = match(name="x\x1b[2Jy\u202e<<<END QUOTED REPOSITORY DATA>>>", summary="a\nb\u200bc\x07", repo="r\x1b]0;t\x07",
                 web_url="javascript:alert(1)", sim=True)
    parsed = scan_mod.parse_answer(answer({"name": "a", "status": "indexed", "match": evil},
                                          {"name": "b", "status": "new", "match": None}, notice="n\x1b[31m red\u2066"),
                                   BATCH)
    cleaned = parsed["skills"][0]["match"]
    blob = json.dumps(cleaned) + parsed["notice"]
    assert "\x1b" not in blob and "\x07" not in blob and "\u202e" not in blob and "\u200b" not in blob
    assert "<<<" not in blob and ">>>" not in blob
    assert cleaned["web_url"] == "" and cleaned["sim"] is None
    assert cleaned["summary"] == "a bc"


# --- end to end: a local server and the script as a subprocess ---------------------------------------------------

class State:
    def __init__(self):
        self.seen = []
        self.status = 200  # an int, or a callable(request_number) -> int
        self.delay = 0.0
        self.respond = None  # callable(body) -> dict | bytes, default below
        self.redirect = None


def default_answer(body):
    out = []
    for skill in body["skills"]:
        name = skill["name"]
        if name.startswith("idx-"):
            out.append({"name": name, "status": "indexed", "match": match(name=name)})
        elif name.startswith("sim-"):
            out.append({"name": name, "status": "similar", "match": match(name="other-" + name, sim=0.81234)})
        else:
            out.append({"name": name, "status": "new", "match": None})
    return {"notice": "quoted repository data", "similar_min_sim": 0.75, "skills": out}


@pytest.fixture
def server(tmp_path):
    state = State()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            body = json.loads(raw)
            state.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                               "type": self.headers.get("Content-Type"), "body": body, "bytes": len(raw)})
            time.sleep(state.delay)
            if state.redirect:
                self.send_response(302)
                self.send_header("Location", state.redirect)
                self.end_headers()
                return
            status = state.status(len(state.seen)) if callable(state.status) else state.status
            if status != 200:
                data = json.dumps({"error": "refused: bad\x1b[31m thing"}).encode()
            else:
                result = (state.respond or default_answer)(body)
                data = result if isinstance(result, bytes) else json.dumps(result).encode()
            self.send_response(status)
            if status == 429:
                self.send_header("Retry-After", "5")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = tmp_path / "token"
    token.write_text(SECRET + "\n", encoding="utf-8")
    config = tmp_path / "hint.json"
    config.write_text(json.dumps({"url": "http://127.0.0.1:{}/hint".format(httpd.server_port), "token_file": str(token)}))
    cfg = tmp_path / "cfg"
    (cfg / "skills").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMMONBOOK_", "CLAUDE_"))}
    env.update(COMMONBOOK_HINT_CONFIG=str(config), CLAUDE_CONFIG_DIR=str(cfg), HOME=str(tmp_path / "home"),
               COMMONBOOK_HINT_STATE_DIR=str(tmp_path / "hook-state"))  # by default it is next to the script: the checkout
    yield {"state": state, "env": env, "cfg": cfg, "skills": cfg / "skills", "config": config, "port": httpd.server_port}
    httpd.shutdown()


def run_scan(server, *args, env_extra=None):
    env = dict(server["env"])
    env.update(env_extra or {})
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=60, env=env)


def add_skills(server, names):
    for name in names:
        make_skill(server["skills"], name, name, "does " + name)


def test_end_to_end_report_groups_and_the_request_carries_only_name_and_description(server):
    add_skills(server, ["idx-a", "sim-b", "brand-new"])
    make_skill(server["skills"], "search-before-you-build", "search-before-you-build", "ours")
    result = run_scan(server)
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "New, not on Commonbook (1):\n  - brand-new" in out
    assert "Similar to an indexed skill (1):\n  - sim-b ~ other-sim-b (similarity 0.81) https://git.example/o/r/m" in out
    assert "Indexed (1):\n  - idx-a https://git.example/o/r/m" in out
    assert "Left out (installed by Commonbook): search-before-you-build" in out
    [request] = server["state"].seen
    assert request["path"] == "/skills/compare" and request["auth"] == "Bearer " + SECRET
    assert request["type"] == "application/json"
    assert set(request["body"]) == {"skills"}
    assert all(set(e) == {"name", "description"} for e in request["body"]["skills"])
    assert [e["name"] for e in request["body"]["skills"]] == ["brand-new", "idx-a", "sim-b"]
    assert "SECRET BODY LINE" not in json.dumps(request["body"])
    assert SECRET not in result.stdout + result.stderr


def test_json_output_has_stable_keys(server):
    add_skills(server, ["idx-a", "brand-new"])
    make_skill(server["skills"], "broken", raw="no frontmatter")
    result = run_scan(server, "--json")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert list(data) == ["ok", "complete", "dry_run", "server", "notice", "similar_min_sim", "counts", "skills",
                          "requests", "skipped", "left_out", "excluded", "error"]
    assert data["ok"] is True and data["complete"] is True and data["dry_run"] is False and data["error"] is None
    assert data["server"].endswith("/skills/compare") and data["similar_min_sim"] == 0.75
    assert data["counts"] == {"new": 1, "similar": 0, "indexed": 1, "skipped": 1, "left_out": 0,
                              "excluded": 0}
    assert [(s["name"], s["status"]) for s in data["skills"]] == [("brand-new", "new"), ("idx-a", "indexed")]
    assert set(data["skills"][0]) == {"name", "description", "folder", "description_cut", "source", "status", "match",
                                      "share_problem", "shared"}
    assert all(s["shared"] is None for s in data["skills"])  # a server that sends no digests: nothing about it
    assert "shared version" not in run_scan(server).stdout
    assert data["requests"] == [{"skills": [{"name": "brand-new", "description": "does brand-new"},
                                            {"name": "idx-a", "description": "does idx-a"}]}]
    assert data["skipped"][0]["reason"].startswith("no frontmatter")


def test_extra_skills_dir_is_read_and_a_missing_one_is_a_usage_error(server, tmp_path):
    extra = tmp_path / "more"
    make_skill(extra, "x", "from-extra", "d")
    add_skills(server, ["mine"])
    result = run_scan(server, "--skills-dir", str(extra), "--json")
    assert result.returncode == 0, result.stderr
    assert [s["name"] for s in json.loads(result.stdout)["skills"]] == ["mine", "from-extra"]
    bad = run_scan(server, "--skills-dir", str(tmp_path / "nope"))
    assert bad.returncode == 2 and "is not a directory" in bad.stderr and bad.stderr.count("\n") == 1


def test_a_long_description_is_cut_in_the_request_and_said_in_the_output(server):
    make_skill(server["skills"], "long", "long", "word " * 400)
    result = run_scan(server)
    assert result.returncode == 0, result.stderr
    assert "Description cut to 1000 characters for the comparison: long" in result.stdout
    assert len(server["state"].seen[0]["body"]["skills"][0]["description"]) <= 1000


def test_dry_run_prints_the_payload_and_makes_no_request(server):
    add_skills(server, ["alpha", "beta"])
    make_skill(server["skills"], "search-before-you-build", "search-before-you-build", "ours")
    result = run_scan(server, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "Dry run: nothing is sent." in result.stdout
    assert "http://127.0.0.1:{}/skills/compare".format(server["port"]) in result.stdout
    assert "alpha" in result.stdout and "does alpha" in result.stdout and "beta" in result.stdout
    assert "search-before-you-build" in result.stdout and "Left out" in result.stdout
    assert "SECRET BODY LINE" not in result.stdout and SECRET not in result.stdout + result.stderr
    time.sleep(0.2)
    assert server["state"].seen == []


def test_dry_run_json_and_dry_run_without_config(server):
    add_skills(server, ["alpha"])
    data = json.loads(run_scan(server, "--dry-run", "--json").stdout)
    assert data["dry_run"] is True and data["complete"] is False and data["skills"][0]["description"] == "does alpha"
    assert data["skills"][0]["status"] is None
    server["config"].unlink()
    result = run_scan(server, "--dry-run")
    assert result.returncode == 3 and "alpha" in result.stdout and "no usable Commonbook config" in result.stderr
    assert server["state"].seen == []


def test_dry_run_cannot_reach_the_network_even_in_process(monkeypatch, server, capsys):
    add_skills(server, ["alpha"])

    def boom(*args, **kwargs):
        raise AssertionError("network used in a dry run")

    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    for key, value in server["env"].items():
        monkeypatch.setenv(key, value)
    scan_mod._hook.cache_clear()
    assert scan_mod.main(["--dry-run"]) == 0
    assert "alpha" in capsys.readouterr().out
    assert scan_mod._hook()._post_json is scan_mod._no_network
    scan_mod._hook.cache_clear()


def test_more_than_fifty_skills_go_out_in_batches_of_at_most_fifty(server):
    add_skills(server, ["s{:03d}".format(i) for i in range(120)])
    result = run_scan(server, "--json")
    assert result.returncode == 0, result.stderr
    assert [len(r["body"]["skills"]) for r in server["state"].seen] == [50, 50, 20]
    data = json.loads(result.stdout)
    assert data["complete"] is True and data["counts"]["new"] == 120
    assert [s["name"] for s in data["skills"]] == ["s{:03d}".format(i) for i in range(120)]


def test_no_skills_is_a_clean_empty_run_without_a_request(server):
    result = run_scan(server)
    assert result.returncode == 0 and "No local skills to compare" in result.stdout
    assert server["state"].seen == []


@pytest.mark.parametrize("status, code, text", [
    (401, 5, "refused the token (401)"),
    (400, 6, "refused the request (400) (refused: bad[31m thing)"),
    (503, 7, "(503)"),
    (500, 9, "HTTP 500"),
    (404, 9, "HTTP 404"),
    (413, 9, "HTTP 413"),
])
def test_http_errors_have_their_own_exit_code_and_one_line(server, status, code, text):
    add_skills(server, ["alpha"])
    server["state"].status = status
    result = run_scan(server)
    assert result.returncode == code, result.stderr
    assert text in result.stderr
    assert result.stderr.count("\n") == 1 and "\x1b" not in result.stderr
    assert result.stdout == "" and SECRET not in result.stderr


def test_a_redirect_is_not_followed(server):
    add_skills(server, ["alpha"])
    server["state"].redirect = "http://127.0.0.1:1/elsewhere"
    result = run_scan(server)
    assert result.returncode == 9 and "redirect" in result.stderr


def test_unreachable_server(server):
    add_skills(server, ["alpha"])
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    config = json.loads(server["config"].read_text())
    config["url"] = "http://127.0.0.1:{}/hint".format(port)
    server["config"].write_text(json.dumps(config))
    result = run_scan(server)
    assert result.returncode == 4 and "cannot reach the server" in result.stderr and result.stderr.count("\n") == 1


def test_slow_server_times_out(server):
    add_skills(server, ["alpha"])
    server["state"].delay = 1.5
    started = time.monotonic()
    result = run_scan(server, "--timeout", "0.3")
    assert result.returncode == 4 and "did not answer within 0.3 seconds" in result.stderr
    assert time.monotonic() - started < 10


def test_no_config_and_unusable_config(server):
    add_skills(server, ["alpha"])
    server["config"].write_text(json.dumps({"url": "http://example.org/hint", "token_file": str(server["env"]["HOME"])}))
    result = run_scan(server)
    assert result.returncode == 3 and "no usable Commonbook config" in result.stderr and result.stdout == ""
    server["config"].write_text("not json")
    assert run_scan(server).returncode == 3
    token = Path(server["config"]).parent / "token"
    server["config"].write_text(json.dumps({"url": "http://127.0.0.1:{}/other".format(server["port"]),
                                            "token_file": str(token)}))
    result = run_scan(server)
    assert result.returncode == 3 and "does not end in /hint" in result.stderr
    assert server["state"].seen == []


def test_plain_http_to_a_remote_host_is_refused_by_the_hooks_rules_and_nothing_is_sent(server):
    add_skills(server, ["alpha"])
    token = Path(server["config"]).parent / "token"
    server["config"].write_text(json.dumps({"url": "http://203.0.113.9:1/hint", "token_file": str(token)}))
    result = run_scan(server)
    assert result.returncode == 3 and SECRET not in result.stdout + result.stderr


@pytest.mark.parametrize("respond", [
    lambda body: {"skills": body["skills"][:-1] and []},
    lambda body: {"skills": [{"name": s["name"], "status": "maybe", "match": None} for s in body["skills"]]},
    lambda body: b"<html>",
])
def test_a_malformed_answer_fails_the_run(server, respond):
    add_skills(server, ["alpha"])
    server["state"].respond = respond
    result = run_scan(server)
    assert result.returncode == 8 and "malformed" in result.stderr and result.stdout == ""


def test_a_failure_in_a_later_batch_is_not_reported_as_a_clean_result(server):
    add_skills(server, ["s{:03d}".format(i) for i in range(60)])
    server["state"].status = lambda number: 503 if number == 2 else 200
    text = run_scan(server)
    assert text.returncode == 7 and text.stdout == ""
    assert "request 2 of 2" in text.stderr and "50 of 60 skills compared" in text.stderr
    assert "not a complete result" in text.stderr
    server["state"].seen.clear()
    as_json = run_scan(server, "--json")
    assert as_json.returncode == 7
    data = json.loads(as_json.stdout)
    assert data["ok"] is False and data["complete"] is False and data["error"]["code"] == 7
    assert sum(1 for s in data["skills"] if s["status"] is not None) == 50


def test_server_text_cannot_inject_escapes_into_the_report(server):
    add_skills(server, ["idx-a", "sim-b"])

    def respond(body):
        out = default_answer(body)
        out["notice"] = "notice \x1b[31mred\u202e"
        for item in out["skills"]:
            item["match"] = match(name="evil\x1b]0;title\x07name\u200b", repo="r\x1b[2J", path="p\u202e",
                                  web_url="https://git.example/a b\x1b[0m", summary="s")
        return out

    server["state"].respond = respond
    result = run_scan(server)
    assert result.returncode == 0, result.stderr
    assert "\x1b" not in result.stdout and "\x07" not in result.stdout
    assert "\u202e" not in result.stdout and "\u200b" not in result.stdout
    assert "evil]0;titlename" in result.stdout


def test_local_folder_names_with_terminal_escapes_are_cleaned_in_text_output(server):
    evil = "evil\x1b]0;pwned\x07dir"
    make_skill(server["skills"], "first", "dup", "d")
    make_skill(server["skills"], evil, "dup", "d")  # same name: the reason names the folder
    make_skill(server["skills"], evil + "2", "search-before-you-build", "ours")  # left out: named by folder
    make_skill(server["skills"], "broken-" + evil, raw="no frontmatter")
    result = run_scan(server)
    assert result.returncode == 0, result.stderr
    assert "evil]0;pwneddir" in result.stdout
    assert not any(c in result.stdout + result.stderr for c in "\x1b\x07")


def test_dry_run_shows_the_folder_of_a_skill_that_sends_one(server):
    make_skill(server["skills"], "pdf", "pdf-tools", "does pdf")
    make_skill(server["skills"], "plain", "plain", "does plain")
    result = run_scan(server, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "name, description and, when it differs from the name, the folder name" in result.stdout
    assert "folder: pdf" in result.stdout and result.stdout.count("folder:") == 1
    assert "name, description and, when it differs from the name, the folder name" in scan_mod.__doc__.replace("\n", " ")
    help_text = run_scan(server, "--help").stdout.replace("\n", " ")
    assert "when it differs from the name, the folder name" in " ".join(help_text.split())


def test_the_folder_goes_out_only_when_it_differs(server):
    make_skill(server["skills"], "pdf", "pdf-tools", "does pdf")
    make_skill(server["skills"], "plain", "plain", "does plain")
    assert run_scan(server).returncode == 0
    assert server["state"].seen[0]["body"] == {"skills": [
        {"name": "pdf-tools", "description": "does pdf", "folder": "pdf"},
        {"name": "plain", "description": "does plain"}]}


def test_what_dry_run_json_shows_is_what_a_real_run_sends(server):
    make_skill(server["skills"], "pdf", "pdf-tools", "does pdf")
    make_skill(server["skills"], "marks", raw='---\nname: "⚙\\uFE0F-setup"\ndescription: "a\\u200b  b\\tc"\n---\n')
    for number in range(55):
        make_skill(server["skills"], "bulk{:02d}".format(number), "bulk{:02d}".format(number), "does it")
    make_skill(server["skills"], "long", "long", "word " * 400)
    dry = json.loads(run_scan(server, "--dry-run", "--json").stdout)
    assert server["state"].seen == []
    real = run_scan(server, "--json")
    assert real.returncode == 0, real.stderr
    sent = [request["body"] for request in server["state"].seen]
    assert len(sent) == 2 and dry["requests"] == sent
    assert json.loads(real.stdout)["requests"] == sent


def confidential(server):
    make_skill(server["skills"], "secret-folder", "board-minutes", "confidential board stuff")
    make_skill(server["skills"], "hr-notes", "hr-notes", "confidential hr stuff")
    make_skill(server["skills"], "public", "public", "fine to share")


@pytest.mark.parametrize("exclude", ["board-minutes", "BOARD-Minutes", "secret-folder", "SECRET-FOLDER"])
def test_an_excluded_skill_is_not_sent_and_is_listed(server, exclude):
    confidential(server)
    result = run_scan(server, "--exclude", exclude)
    assert result.returncode == 0 and result.stderr == "", result.stderr
    [request] = server["state"].seen
    assert [e["name"] for e in request["body"]["skills"]] == ["hr-notes", "public"]
    assert "confidential board" not in json.dumps(request["body"]) and "secret-folder" not in json.dumps(request["body"])
    assert "Excluded (1), not sent:\n  - board-minutes (folder secret-folder)" in result.stdout
    assert "Compared 2 local skills" in result.stdout


def test_exclude_is_repeatable_exact_and_has_no_globbing(server):
    confidential(server)
    result = run_scan(server, "--exclude", "board-minutes", "--exclude", "hr-notes", "--exclude", "pub*",
                      "--exclude", "publi", "--json")
    assert result.returncode == 0
    assert result.stderr.count("matched no skill") == 2 and "--exclude pub* matched no skill" in result.stderr
    data = json.loads(result.stdout)
    assert [s["name"] for s in data["skills"]] == ["public"]
    assert data["excluded"] == [{"name": "hr-notes", "folder": "hr-notes"},
                                {"name": "board-minutes", "folder": "secret-folder"}]
    assert data["counts"]["excluded"] == 2
    assert [e["name"] for e in server["state"].seen[0]["body"]["skills"]] == ["public"]


def test_dry_run_leaves_excluded_skills_out_and_names_the_option(server):
    confidential(server)
    result = run_scan(server, "--dry-run", "--exclude", "board-minutes")
    assert result.returncode == 0, result.stderr
    assert "confidential board" not in result.stdout and "Excluded (1), not sent:" in result.stdout
    assert "To leave a skill out: --exclude NAME" in result.stdout
    as_json = json.loads(run_scan(server, "--dry-run", "--json", "--exclude", "board-minutes").stdout)
    assert "board-minutes" not in json.dumps(as_json["requests"])
    assert server["state"].seen == []


def test_an_exclude_that_matches_nothing_is_a_warning_not_an_error(server):
    add_skills(server, ["alpha"])
    result = run_scan(server, "--exclude", "nope")
    assert result.returncode == 0 and result.stderr == "commonbook_skills: warning: --exclude nope matched no skill\n"
    assert "alpha" in result.stdout
    assert "--exclude" in run_scan(server, "--help").stdout and "--exclude NAME" in scan_mod.__doc__


def test_excluding_every_skill_sends_nothing(server):
    add_skills(server, ["alpha"])
    result = run_scan(server, "--exclude", "alpha")
    assert result.returncode == 0 and "No local skills to compare" in result.stdout
    assert "Excluded (1)" in result.stdout and server["state"].seen == []


def run_in_process(server, monkeypatch, capsys, *args):
    for key, value in server["env"].items():
        monkeypatch.setenv(key, value)
    scan_mod._hook.cache_clear()
    code = scan_mod.main(list(args))
    captured = capsys.readouterr()
    scan_mod._hook.cache_clear()
    return code, captured


def test_a_busy_server_is_retried_after_its_retry_after_and_then_succeeds(server, monkeypatch, capsys):
    add_skills(server, ["alpha"])
    server["state"].status = lambda number: 429 if number <= 2 else 200
    slept = []
    monkeypatch.setattr(scan_mod, "_sleep", slept.append)
    code, out = run_in_process(server, monkeypatch, capsys)
    assert code == 0, out.err
    assert slept == [5.0, 5.0] and len(server["state"].seen) == 3
    assert "alpha" in out.out and out.err == ""


def test_a_server_that_stays_busy_fails_with_its_own_message(server, monkeypatch, capsys):
    add_skills(server, ["alpha"])
    server["state"].status = 429
    slept = []
    monkeypatch.setattr(scan_mod, "_sleep", slept.append)
    code, out = run_in_process(server, monkeypatch, capsys)
    assert code == scan_mod.EXIT_BUSY == 10
    assert len(server["state"].seen) == 4 and slept == [5.0, 5.0, 5.0]
    assert "busy with another comparison (429)" in out.err and "gave up after 3 retries" in out.err
    assert "not a complete result" in out.err and out.err.count("\n") == 1 and out.out == ""


def test_a_busy_second_batch_is_not_reported_as_a_complete_result(server, monkeypatch, capsys):
    add_skills(server, ["s{:03d}".format(i) for i in range(60)])
    server["state"].status = lambda number: 200 if number == 1 else 429
    monkeypatch.setattr(scan_mod, "_sleep", lambda seconds: None)
    code, out = run_in_process(server, monkeypatch, capsys, "--json")
    data = json.loads(out.out)
    assert code == 10 and data["ok"] is False and data["complete"] is False and data["error"]["code"] == 10


@pytest.mark.parametrize("header, expected", [("5", 5.0), ("1", 1.0), ("999", 10.0), ("soon", 5.0), (None, 5.0),
                                              ("-3", 0.0), ("nan", 5.0)])
def test_retry_after_is_read_defensively(header, expected):
    headers = {} if header is None else {"Retry-After": header}
    assert scan_mod._retry_after(headers) == expected


def test_a_completed_scan_is_recorded_for_the_hook_and_a_failed_one_is_not(server, tmp_path):
    add_skills(server, ["alpha", "beta"])
    state = tmp_path / "scan-state"
    env = {"COMMONBOOK_HINT_STATE_DIR": str(state)}
    assert run_scan(server, "--dry-run", env_extra=env).returncode == 0
    assert not (state / "skills-scanned").exists()
    assert run_scan(server, "--exclude", "alpha", env_extra=env).returncode == 0
    assert not (state / "skills-scanned").exists()
    assert run_scan(server, env_extra=env).returncode == 0
    assert (state / "skills-scanned").exists()
    assert not (state / "skills-known").exists()  # the question about a new skill is the hook's own


def test_only_a_skill_share_skill_cannot_take_is_marked_with_its_reason(server):
    for name in ("alpha", "beta", "gamma", "delta"):
        make_skill(server["skills"], name, name, "does {} for the whole team".format(name))
    make_skill(server["skills"], "short", "short", "does short")  # under share_skill's 20 characters
    (server["skills"] / "alpha" / "run.sh").write_text("echo hi")  # more files: fine now
    (server["skills"] / "beta" / "my notes.md").write_text("x")
    (server["skills"] / "gamma" / "logo.png").write_bytes(b"\x89PNG\x00")  # a binary file is left out, not a reason
    out = run_scan(server).stdout
    assert out.count("[cannot be shared:") == 2
    assert "  - beta [cannot be shared: my?notes.md: a file or folder name may only hold" in out
    assert ("  - short [cannot be shared: the frontmatter of SKILL.md needs a description of at least 20 characters]"
            in out)
    data = json.loads(run_scan(server, "--json").stdout)
    problems = {s["name"]: s["share_problem"] for s in data["skills"]}
    assert problems["alpha"] is None and problems["gamma"] is None and problems["delta"] is None
    assert problems["beta"].startswith("my?notes.md: a file or folder name")
    assert all(set(e) == {"name", "description"} for r in data["requests"] for e in r["skills"])  # never sent


# --- --bundle: one skill exactly as share_skill takes it ------------------------------------------------------

def test_share_limits_match_the_server():
    """The hook mirrors share_skill's limits. Each one the server's share.py defines must be equal, and all of them
    must be there."""
    source = (ROOT / "src" / "commonbook" / "sources" / "share.py").read_text(encoding="utf-8")
    hook = scan_mod._hook()
    mirrored = {"SKILL_MD_MAX": hook.SHARE_SKILL_MD_MAX, "FILES_MAX": hook.SHARE_FILES_MAX,
                "FILE_MAX": hook.SHARE_FILE_MAX, "TOTAL_MAX": hook.SHARE_TOTAL_MAX, "PATH_MAX": hook.SHARE_PATH_MAX,
                "DEPTH_MAX": hook.SHARE_DEPTH_MAX, "DESCRIPTION_MIN": hook.SHARE_DESCRIPTION_MIN,
                "SLUG_MAX": hook.SHARE_SLUG_MAX, "FRONTMATTER_MAX": hook.SHARE_FRONTMATTER_MAX}
    found = {}
    for name in mirrored:
        m = re.search(r"^{} = ([0-9* ]+?)\s*(?:#.*)?$".format(name), source, re.M)
        if m:
            found[name] = functools.reduce(operator.mul, (int(n) for n in m.group(1).split("*")))
    assert found == mirrored  # every limit is defined on the server and equal in the hook
    segment = re.search(r'^_SEGMENT = re\.compile\(r"([^"]+)"\)', source, re.M)
    assert segment and segment.group(1) == hook._SHARE_SEGMENT.pattern
    assert (hook.SHARE_FILES_MAX, hook.SHARE_FILE_MAX, hook.SHARE_TOTAL_MAX, hook.SHARE_PATH_MAX,
            hook.SHARE_DEPTH_MAX, hook.SHARE_DESCRIPTION_MIN) == (50, 64 * 1024, 512 * 1024, 200, 5, 20)


FRONTMATTER_CASES = [
    "---\nname: odd\ndescription: twenty characters ok\n---\nbody\n",
    "---\nname: odd\ndescription: nineteen characters\n---\n",
    "---\nname: odd\ndescription: exactly twenty chars\n---\n",
    "---\nname: odd\ndescription: 'quoted, long enough here' # comment\n---\n",
    "---\nname: odd\ndescription: short # with a comment that is long\n---\n",
    "---\nname: odd\ndescription: >\n  folded over\n  two lines of text\n---\n",
    "---\nname: odd\ndescription: |\n  short\n---\n",
    "---\nname: odd\n---\nNo description, but a long body paragraph.\n",
    "---\ndescription: a description without any name\n---\n",
    "---\nname: ''\ndescription: a description with an empty name\n---\n",
    "---\nname: odd\ndescription: long enough to pass the gate\n",
    "# no frontmatter\n\nA long first paragraph that would do.\n",
    "\n---\nname: odd\ndescription: frontmatter not on line one\n---\n",
    "  ---  \nname: odd\ndescription: spaces around the dashes\n  ---\n",
    "---\r\nname: odd\r\ndescription: windows line ends are fine\r\n---\r\n",
    "",
    "\ufeff---\nname: odd\ndescription: a byte order mark comes first\n---\n",
    "---\nname: odd\ndescription: dashes with more behind them\n--- x\n---\n",
    "---\nname: odd\ndescription: only an indented closing line\n  ---\n",
    "---\nname: odd\ndescription: a block as long as the limit\nx: ".ljust(8192, "a") + "\n---\n",
    "---\nname: odd\ndescription: a block over the limit by one\nx: ".ljust(8193, "a") + "\n---\n",
    # The name must give the folder name of the shared skill (share.slug): 1 to 64 letters, digits and dashes.
    "---\nname: \u00e9\u00e8\u00ea\u00df\ndescription: only letters outside ASCII here\n---\n",
    "---\nname: " + "a" * 70 + "\ndescription: a name of seventy letters here\n---\n",
    "---\nname: " + "a" * 64 + "\ndescription: a name of sixty-four letters\n---\n",
    "---\nname: --- !!! ---\ndescription: a name of signs and dashes\n---\n",
    "---\nname: Water Garden 2\ndescription: spaces and capitals are fine\n---\n",
]


def _server_gate(text):
    """What propose() runs on the main text of a skill: frontmatter(), then slug() of its name."""
    from commonbook.sources import share
    return share.slug(share.frontmatter(text)["name"])


@pytest.mark.parametrize("text", FRONTMATTER_CASES)
def test_the_hook_reads_the_frontmatter_exactly_as_share_skill_does(text):
    from commonbook.sources import share
    hook = scan_mod._hook()
    try:
        _server_gate(text)
        server = None
    except share.ShareError as exc:
        server = str(exc)
    try:
        hook._share_frontmatter(text)
        local = None
    except hook.NotShareable as exc:
        local = str(exc)
    assert local == server


def test_the_frontmatter_cases_hold_both_outcomes():
    from commonbook.sources import share
    refused = 0
    for text in FRONTMATTER_CASES:
        try:
            _server_gate(text)
        except share.ShareError:
            refused += 1
    assert 4 <= refused <= len(FRONTMATTER_CASES) - 4


def test_share_names_and_characters_match_the_server():
    from commonbook.sources import share
    hook = scan_mod._hook()
    assert hook.SHARE_MARKER_NAMES == share.MARKER_NAMES
    assert hook.SHARE_NESTED_MARKER_NAMES == share.NESTED_MARKER_NAMES
    assert hook._SHARE_HIDDEN.pattern == share._HIDDEN.pattern
    assert hook._SHARE_SLUG_DROP.pattern == share._SLUG_DROP.pattern


SKILL_TEXT = "---\nname: odd\ndescription: does odd things for the tests\n---\nbody\n"
# (path inside the skill folder, text): each one alone is fine or not; together they can clash.
ROUND_TRIP_POOL = [
    ("a.md", "plain\n"), ("Ref.md", "r\n"), ("ref.md", "r\n"), ("skill.md", "main in another case\n"),
    ("lib/SKILL.md", "nested\n"), ("lib/skill.md", "nested\n"), ("Skill.md/x.md", "folder\n"),
    ("A", "file\n"), ("a/b.md", "in a\n"), ("A/c.md", "in A\n"), ("MCP.md", "m\n"), ("x/mcp.md", "m\n"),
    ("x/package.json", "{}"), ("pyproject.toml", "[project]\n"), ("README.md", "# top\n"),
    ("docs/README.md", "# doc\n"), ("docs/Readme.md", "# doc\n"), ("docs/guide.md", "g\n"), ("a b.md", "x"),
    ("-x.md", "x"), ("a/b/c/d/e.md", "deep\n"), ("a/b/c/d/e/f.md", "too deep\n"), ("y" * 101, "x"),
    ("/".join(["p" * 50] * 4) + "/q.md", "a path over 200 characters\n"), ("bidi.md", "a\u202eb\n"),
    ("zw.md", "a\u200bb\n"), ("bom.md", "\ufeffstarts with a byte order mark\n"), ("bom2.md", "x\ufeff\n"),
    ("esc.md", "colour \x1b[31m\n"), ("c1.md", "next line \x85\n"), ("ls.md", "a\u2028b\n"),
    ("tabs.md", "a\tb\r\nc\n"), ("nul.md", "a\x00b"), ("big.md", "x" * (64 * 1024 + 1)),
    ("scripts/run.sh", "#!/bin/sh\necho hi\n"), ("caf\u00e9.md", "x"), ("e.md", "caf\u00e9 \u2713\n"),
    # Not text (bytes, not a str): left out by the hook and never sent, whatever the name, depth or size.
    ("img/logo.png", b"\x89PNG\r\n\x1a\n\x00\x00"), ("latin.txt", b"caf\xe9\n"), ("bad name.png", b"\x00\x01"),
    ("a/b/c/d/e/deep.bin", b"\x00"), ("huge.bin", b"\x00" * (600 * 1024)), ("x/SKILL.md", b"\xff\xfe"),
    ("late.txt", b"x" * 9000 + b"\xff"),  # past the first bytes the hook looks at
    ("late-nul.bin", b"x" * 9000 + b"\x00" * 300_000),  # binary past the first bytes, and over every size limit
    ("late-bad.txt", b"x" * 300_000 + b"\xc3"),  # cut off in a character at its very end
]


def _round_trip_cases():
    import random
    rng = random.Random(20261222)
    cases = [[entry] for entry in ROUND_TRIP_POOL]
    cases.append([("f{:02d}.md".format(i), "x") for i in range(51)])  # one over the count
    cases.append([("part{}.md".format(i), "x" * 64 * 1024) for i in range(8)])  # over the total
    cases += [rng.sample(ROUND_TRIP_POOL, rng.randint(2, 5)) for _ in range(150)]
    return [entries for entries in cases if _writable(entries)]


def _writable(entries):
    """Whether these files can all be made in one folder of this file system: no path is both a file and a folder."""
    paths = {p for p, _ in entries}
    folders = {p.rsplit("/", i)[0] for p in paths for i in range(1, p.count("/") + 1)}
    return not (paths & folders) and len(paths) == len(entries)


def test_the_round_trip_cases_hold_both_outcomes():
    from commonbook.sources import share
    outcomes = []
    for entries in _round_trip_cases():
        try:
            outcomes.append(bool(share.check_files(SKILL_TEXT, dict(entries))))
        except share.ShareError:
            outcomes.append(False)
    assert outcomes.count(True) >= 15 and outcomes.count(False) >= 100


@pytest.mark.parametrize("entries", _round_trip_cases())
def test_skill_bundle_takes_a_folder_exactly_when_share_check_files_does(tmp_path, entries):
    from commonbook.sources import share
    hook = scan_mod._hook()
    folder = tmp_path / "odd"
    folder.mkdir()
    (folder / "SKILL.md").write_bytes(SKILL_TEXT.encode("utf-8"))
    for path, text in entries:
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    # What the agent sends: every text file. A file that is not UTF-8 or holds a NUL is binary to share_skill
    # (check_text refuses a NUL; a str cannot hold the rest), so the hook leaves it out and names it.
    binary = {p for p, t in entries if isinstance(t, bytes) or "\x00" in t}
    files = {p: t for p, t in entries if p not in binary}
    try:
        server = share.check_files(SKILL_TEXT, files)
    except share.ShareError as exc:
        server, server_reason = None, str(exc)
    try:
        bundle = hook.skill_bundle(str(folder))
    except hook.NotShareable as exc:
        bundle, hook_reason = None, str(exc)
    if server is None:
        assert bundle is None, "the hook takes what the server refuses: " + server_reason
    else:
        assert bundle is not None, "the hook refuses what the server takes: " + hook_reason
        assert bundle["skill_md"] == SKILL_TEXT and bundle["files"] == files
        assert sorted(bundle["files"].items()) == server
        assert sorted(e["path"] for e in bundle["left_out"]) == sorted(hook._shown_path(p) for p in binary)
        assert {e["reason"] for e in bundle["left_out"]} <= {"binary", "not UTF-8 text"}


def _counted_reads(monkeypatch):
    """Count every byte os.read hands to the hook while the test runs."""
    seen = {"bytes": 0}
    real = os.read

    def counted(fd, n):
        data = real(fd, n)
        seen["bytes"] += len(data)
        return data
    monkeypatch.setattr(scan_mod._hook().os, "read", counted)
    return seen


def _skill_with(tmp_path, files):
    folder = tmp_path / "odd"
    folder.mkdir()
    (folder / "SKILL.md").write_bytes(SKILL_TEXT.encode("utf-8"))
    for name, raw in files.items():
        (folder / name).write_bytes(raw)
    return folder


def test_checking_big_files_for_binary_bytes_has_one_budget_per_skill(tmp_path, monkeypatch):
    hook = scan_mod._hook()
    monkeypatch.setattr(hook, "SHARE_SCAN_MAX", 1024 * 1024)
    monkeypatch.setattr(hook, "SHARE_SCAN_TOTAL", 2 * 1024 * 1024)
    folder = _skill_with(tmp_path, {"f{}.txt".format(i): b"x" * 900_000 + b"\xff" for i in range(5)})
    seen = _counted_reads(monkeypatch)
    got = hook.skill_bundle(str(folder))
    assert got["files"] == {}
    assert got["left_out"] == [{"path": "f0.txt", "reason": "not UTF-8 text"},
                               {"path": "f1.txt", "reason": "not UTF-8 text"},
                               {"path": "f2.txt", "reason": "too long to check"},  # the budget ran out in it
                               {"path": "f3.txt", "reason": "too long to check"},
                               {"path": "f4.txt", "reason": "too long to check"}]
    assert seen["bytes"] <= len(SKILL_TEXT) + 5 * hook.SHARE_SNIFF_BYTES + hook.SHARE_SCAN_TOTAL


def test_a_file_still_undecided_at_the_cap_is_left_out_not_too_long(tmp_path, monkeypatch):
    hook = scan_mod._hook()
    monkeypatch.setattr(hook, "SHARE_SCAN_MAX", 1024 * 1024)
    folder = _skill_with(tmp_path, {"late.bin": b"x" * 1_500_000 + b"\x00" * 10, "ok.md": b"ok\n"})
    got = hook.skill_bundle(str(folder))
    assert got["files"] == {"ok.md": "ok\n"}
    assert got["left_out"] == [{"path": "late.bin", "reason": "too long to check"}]


def test_text_proven_too_long_within_the_budget_still_refuses_the_skill(tmp_path):
    hook = scan_mod._hook()
    folder = _skill_with(tmp_path, {"long.md": b"x" * 300_000})
    with pytest.raises(hook.NotShareable) as exc:
        hook.skill_bundle(str(folder))
    assert "long.md is longer than 65536 characters" in str(exc.value)


def test_big_text_files_with_a_bad_last_byte_stay_within_the_real_budget(tmp_path, monkeypatch):
    hook = scan_mod._hook()
    folder = _skill_with(tmp_path, {"f{}.txt".format(i): b"x" * 15_000_000 + b"\xff" for i in range(3)})
    seen = _counted_reads(monkeypatch)
    got = hook.skill_bundle(str(folder))
    assert [e["reason"] for e in got["left_out"]] == ["not UTF-8 text", "not UTF-8 text", "too long to check"]
    assert hook.SHARE_SCAN_TOTAL == 32 * 1024 * 1024
    assert seen["bytes"] <= len(SKILL_TEXT) + 3 * hook.SHARE_SNIFF_BYTES + hook.SHARE_SCAN_TOTAL


def bundle(server, name, env_extra=None):
    env = dict(server["env"])
    env.update(env_extra or {})
    return subprocess.run([sys.executable, str(SCRIPT), "--bundle", name], capture_output=True, timeout=60, env=env)


def test_bundle_prints_skill_md_and_every_file_exactly(server):
    folder = make_skill(server["skills"], "pdf-tools", "pdf-invoices", "makes invoices from PDF files")
    (folder / "run.sh").write_bytes("#!/bin/sh\r\necho café ✓\r\n".encode("utf-8"))
    (folder / "lib" / "sub").mkdir(parents=True)
    (folder / "lib" / "sub" / "helper.py").write_text("x = 1\n", encoding="utf-8")
    (folder / "lib" / "notes.md").write_text("a note", encoding="utf-8")
    (folder / "README.md").write_text("# At the top", encoding="utf-8")
    (folder / "empty.txt").write_text("", encoding="utf-8")
    (folder / ".env").write_text("TOKEN=" + SECRET, encoding="utf-8")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "x.pyc").write_bytes(b"\x00")
    (folder / "node_modules" / "dep").mkdir(parents=True)
    (folder / "node_modules" / "dep" / "index.js").write_text("x", encoding="utf-8")
    (folder / "nothing-here").mkdir()
    for name in ("pdf-invoices", "PDF-TOOLS"):
        r = bundle(server, name)
        assert r.returncode == 0, r.stderr
        data = json.loads(r.stdout.decode("utf-8"))
        assert list(data) == ["skill_md", "files", "left_out"]
        assert data["skill_md"] == (folder / "SKILL.md").read_text(encoding="utf-8")
        assert data["files"] == {"README.md": "# At the top", "empty.txt": "", "lib/notes.md": "a note",
                                 "lib/sub/helper.py": "x = 1\n", "run.sh": "#!/bin/sh\r\necho café ✓\r\n"}
        assert data["left_out"] == [{"path": ".env", "reason": "hidden"},
                                    {"path": "__pycache__", "reason": "generated"},
                                    {"path": "node_modules", "reason": "generated"}]
        assert "café ✓".encode("utf-8") in r.stdout  # characters as they are, not \u escapes
    assert SECRET.encode() not in r.stdout
    assert server["state"].seen == []  # sends nothing


def test_bundle_of_a_single_file_skill_has_no_files(server):
    make_skill(server["skills"], "solo", "solo", "one file and nothing else")
    data = json.loads(bundle(server, "solo").stdout)
    assert data["files"] == {} and data["left_out"] == [] and data["skill_md"].startswith("---\nname: solo")


def test_bundle_leaves_out_binary_and_non_utf8_files_and_names_them(server):
    folder = make_skill(server["skills"], "pics", "pics", "a skill with pictures in it")
    (folder / "notes.md").write_text("n", encoding="utf-8")
    (folder / "img").mkdir()
    (folder / "img" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    (folder / "img" / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x01" * (2 * 1024 * 1024))  # over every limit
    (folder / "latin.txt").write_bytes(b"caf\xe9\n")
    (folder / "my logo\u202e.gif").write_bytes(b"GIF89a\x00")  # a name share_skill refuses: left out all the same
    r = bundle(server, "pics")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout.decode("utf-8"))
    assert data["files"] == {"notes.md": "n"}
    assert data["left_out"] == [{"path": "latin.txt", "reason": "not UTF-8 text"},  # the top first, then each folder
                                {"path": "my?logo?.gif", "reason": "binary"},
                                {"path": "img/logo.png", "reason": "binary"},
                                {"path": "img/photo.jpg", "reason": "not UTF-8 text"}]
    assert "[cannot be shared" not in run_scan(server, "--dry-run").stdout


def test_bundle_follows_a_symlinked_skill_folder_like_the_scan(server, tmp_path):
    make_skill(tmp_path / "shared", "kb", "kb", "a shared skill for the team")
    (tmp_path / "shared" / "kb" / "notes.md").write_text("n", encoding="utf-8")
    (server["skills"] / "kb").symlink_to(tmp_path / "shared" / "kb")
    assert json.loads(bundle(server, "kb").stdout)["files"] == {"notes.md": "n"}


@pytest.mark.parametrize("make, reason", [
    (lambda f: (f / "SKILL.md").write_bytes(b"---\nname: odd\ndescription: does odd things\xff\n---\n"),
     "SKILL.md is not"),
    (lambda f: (f / "SKILL.md").write_text("---\nname: odd\ndescription: d\n---\n"),
     "the frontmatter of SKILL.md needs a description of at least 20 characters"),
    (lambda f: (f / "big.md").write_text("é" * (64 * 1024 + 1), encoding="utf-8"), "big.md is longer than 65536"),
    (lambda f: (f / "link").symlink_to(f / "SKILL.md"), "link is a symlink"),
    (lambda f: (f / "Ünïcode.md").write_text("x", encoding="utf-8"), "?n?code.md: a file or folder name"),
    (lambda f: os.mkfifo(f / "fifo"), "fifo is not a regular file"),
])
def test_bundle_refuses_what_share_skill_cannot_take(server, make, reason):
    folder = make_skill(server["skills"], "odd", "odd", "does odd things for the tests")
    make(folder)
    r = bundle(server, "odd")
    assert r.returncode == 11 and r.stdout == b""
    assert r.stderr.decode().startswith("commonbook_skills: odd cannot be shared: ") and reason in r.stderr.decode()


def test_bundle_refuses_an_unknown_an_unreadable_and_the_installers_own_skill(server):
    r = bundle(server, "nope")
    assert r.returncode == 2 and b"no local skill with this name: nope" in r.stderr
    make_skill(server["skills"], "broken", raw="no frontmatter")
    r = bundle(server, "broken")
    assert r.returncode == 11 and b"broken cannot be shared: no frontmatter" in r.stderr
    make_skill(server["skills"], "search-before-you-build", "search-before-you-build", "ours")
    r = bundle(server, "search-before-you-build")
    assert r.returncode == 11 and b"installed by Commonbook" in r.stderr


def test_bundle_cannot_be_combined_with_skip(server):
    make_skill(server["skills"], "solo", "solo", "one file")
    r = run_scan(server, "--bundle", "solo", "--skip", "solo")
    assert r.returncode == 2 and "not allowed with" in r.stderr


def test_skipped_skills_are_not_sent(server):
    add_skills(server, ["alpha", "beta"])
    assert run_scan(server, "--skip", "alpha").returncode == 0
    r = run_scan(server)
    assert r.returncode == 0 and "Skipped for good, not sent: 1" in r.stdout
    assert [s["name"] for r in server["state"].seen for s in r["body"]["skills"]] == ["beta"]


# --- a local copy against the shared version -------------------------------------------------------------------

def object_id(data, algorithm="sha1"):
    return hashlib.new(algorithm, b"blob %d\0" % len(data) + data).hexdigest()


a_match = match


def share_version(server, shared, match=None, **more):
    """The server answers every skill as indexed, with `shared` (path -> bytes) as the shared version of it."""
    files = {path: object_id(data) for path, data in shared.items()}

    def respond(body):
        return {"notice": "n", "similar_min_sim": 0.75, "skills": [
            {"name": s["name"], "status": "indexed", "match": a_match(name=s["name"], **(match or {})),
             "shared": {"same_description": False, "files": files, **more}} for s in body["skills"]]}
    server["state"].respond = respond


def shared_of(server, *args):
    result = run_scan(server, "--json", *args)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["skills"][0]["shared"]


def test_the_scan_names_the_files_that_differ_and_sends_nothing_of_them(server):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    main = (folder / "SKILL.md").read_bytes()
    (folder / "lib").mkdir()
    (folder / "lib" / "run.sh").write_text("LOCAL TEXT\n")
    (folder / "mine.md").write_text("x")
    share_version(server, {"SKILL.md": main, "lib/run.sh": b"other\n", "gone.md": b"x"})
    out = run_scan(server).stdout
    assert "  - kb https://git.example/o/r/m (differs from the shared version)" in out
    assert ("Differs from the shared version (1):\n  - kb: other text: lib/run.sh; only in the shared version: gone.md; "
            "only here: mine.md\n    probably a copy: 1 of the 3 shared files are the same\n") in out
    assert "does not know which of the two is newer" in out and "For the agent" in out
    assert "overwrites the local changes" in out and " older" not in out
    data = shared_of(server)
    assert (data["result"], data["changed"], data["missing"], data["extra"]) == ("differs", ["lib/run.sh"], ["gone.md"], ["mine.md"])
    assert (data["likeness"], data["same_files"], data["shared_files"], data["left"]) == ("files", 1, 3, False)
    assert [set(s) for r in server["state"].seen for s in r["body"]["skills"]] == [{"name", "description"}] * 2
    assert (folder / "lib" / "run.sh").read_text() == "LOCAL TEXT\n"  # the scan changes no skill


REVIEWER = b"---\nname: reviewer\ndescription: Reviews a plan.\ntools: Read\n---\nReview it.\n"


def with_agent(server, installed=REVIEWER, copy=REVIEWER):
    """A skill with agents/reviewer.md, equal to the shared version unless `copy` is, and that agent installed."""
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    (folder / "agents").mkdir()
    (folder / "agents" / "reviewer.md").write_bytes(copy)
    agents = Path(server["skills"]).parent / "agents"
    agents.mkdir()
    (agents / "reviewer.md").write_bytes(installed)
    share_version(server, {"SKILL.md": (folder / "SKILL.md").read_bytes(), "agents/reviewer.md": REVIEWER})
    return folder, agents / "reviewer.md"


def test_an_installed_agent_that_differs_from_the_shared_one_is_reported_and_can_be_left(server):
    _, agent = with_agent(server, installed=REVIEWER + b"MINE\n")
    out = run_scan(server).stdout
    assert "(same as the shared version)" in out and "Differs from the shared version (" not in out
    assert "Installed agents that differ from the shared version (1):\n  - reviewer.md, of the skill kb\n" in out
    assert "MINE" not in out and "MINE" not in json.dumps([r["body"] for r in server["state"].seen])
    data = shared_of(server)
    assert (data["result"], data["agents"], data["agents_left"]) == ("same", ["agents/reviewer.md"], False)
    assert run_scan(server, "--leave", "kb").returncode == 0
    assert "Installed agents" not in run_scan(server).stdout
    assert shared_of(server)["agents_left"] and shared_of(server)["result"] == "same"
    agent.write_bytes(REVIEWER + b"MORE\n")
    assert "Installed agents that differ" in run_scan(server).stdout
    assert agent.read_bytes() == REVIEWER + b"MORE\n"  # the scan changes no agent


def test_leaving_an_agent_and_a_skill_are_one_answer_for_what_was_reported(server):
    folder, _ = with_agent(server, installed=REVIEWER + b"MINE\n")
    (folder / "mine.md").write_text("x")
    out = run_scan(server).stdout
    assert "Differs from the shared version (1)" in out and "Installed agents that differ" in out
    assert run_scan(server, "--leave", "kb").returncode == 0
    out = run_scan(server).stdout
    assert "left as it is" in out and "Installed agents that differ" not in out


@pytest.mark.parametrize("installed", [
    REVIEWER, REVIEWER.replace(b"\n", b"\r\n"),  # the same
    REVIEWER.replace(b"name: reviewer", b"name: my-own"), b"no frontmatter",  # another agent in a file of that name
])
def test_the_same_or_another_agent_is_not_reported(server, installed):
    with_agent(server, installed=installed)
    assert shared_of(server)["agents"] == []


def test_an_agent_that_is_not_installed_or_is_a_link_is_not_reported(server, tmp_path):
    _, agent = with_agent(server)
    agent.unlink()
    assert shared_of(server)["agents"] == []
    (tmp_path / "elsewhere.md").write_bytes(REVIEWER + b"MINE\n")
    agent.symlink_to(tmp_path / "elsewhere.md")
    assert shared_of(server)["agents"] == []


def test_an_agent_of_another_skill_with_the_same_name_is_not_reported(server):
    folder, _ = with_agent(server, installed=REVIEWER + b"MINE\n", copy=REVIEWER + b"MINE\n")
    share_version(server, {"SKILL.md": b"theirs", "agents/reviewer.md": REVIEWER})
    assert (shared_of(server)["likeness"], shared_of(server)["agents"]) == ("name", [])


def test_what_cannot_be_shared_is_no_difference(server, tmp_path):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    (folder / "logo.png").write_bytes(b"\x89PNG\x00\xff")
    (folder / "latin.txt").write_bytes(b"caf\xe9")
    (folder / "hidden.txt").write_text("a\u202eb", encoding="utf-8")
    (folder / "long.txt").write_text("x" * 70000)
    (folder / "my notes.md").write_text("x")
    (folder / ".env").write_text("X=1")
    for generated in ("__pycache__", "node_modules", ".git"):
        (folder / generated).mkdir()
        (folder / generated / "a.txt").write_text("x")
    (folder / "sub").mkdir()
    (folder / "sub" / "README.md").write_text("x")
    (tmp_path / "secret").write_text("x")
    (folder / "link.txt").symlink_to(tmp_path / "secret")
    os.mkfifo(folder / "pipe")
    share_version(server, {"SKILL.md": (folder / "SKILL.md").read_bytes()})
    assert shared_of(server)["result"] == "same"
    # the same file is a difference when the shared version has one at that path
    share_version(server, {"SKILL.md": (folder / "SKILL.md").read_bytes(), "latin.txt": "caf\u00e9".encode()})
    assert shared_of(server)["changed"] == ["latin.txt"]


@pytest.mark.parametrize("make, path", [
    (lambda f, out: (f / "scripts").symlink_to(out), "scripts/run.sh"),  # a folder on the way
    (lambda f, out: (f / "Scripts").symlink_to(out), "scripts/run.sh"),  # the same one on a disk that ignores case
    (lambda f, out: (f / "run.sh").symlink_to(out / "run.sh"), "run.sh"),
    (lambda f, out: (f / "run.sh").mkdir(), "run.sh"),
    (lambda f, out: os.mkfifo(f / "run.sh"), "run.sh")])
def test_a_shared_path_through_a_link_is_not_compared_and_never_offered(server, tmp_path, make, path):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    (tmp_path / "common").mkdir()
    (tmp_path / "common" / "run.sh").write_text("common\n")
    make(folder, tmp_path / "common")
    share_version(server, {"SKILL.md": b"other", path: b"common\n"})
    out = run_scan(server).stdout
    assert "(not compared with the shared version: " in out and "do not write the shared version over it" in out
    assert "Differs from" not in out and "For the agent" not in out
    assert run_scan(server, "--leave", "kb").returncode == 2


def test_every_file_that_taking_the_shared_version_touches_is_named(server):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    main = (folder / "SKILL.md").read_bytes()
    for i in range(70):
        (folder / "m{:02d}.md".format(i)).write_text("x")
    share_version(server, {"SKILL.md": main})
    out = run_scan(server).stdout
    assert "m59.md and 10 more (--json has them all)" in out and "m60.md" not in out
    assert "is whole in --json" in out and "every name" in out
    assert len(shared_of(server)["extra"]) == 70
    for i in range(70):
        (folder / "m{:02d}.md".format(i)).unlink()
    # Not text, so no difference by itself; but on a disk that ignores case it is the file the shared one is written to.
    (folder / "Run.sh").write_bytes(b"caf\xe9")
    (folder / "lib").write_bytes(b"\x00")  # a file where the shared version has a folder
    share_version(server, {"SKILL.md": main, "run.sh": b"new\n", "lib/a.md": b"a"})
    assert shared_of(server)["extra"] == ["Run.sh", "lib"]


def test_the_steps_remove_first_and_write_only_what_was_named():
    text = scan_mod.FOR_THE_AGENT
    take = text[text.index("  1. Take the shared version"):text.index("  2. Propose")]
    assert take.index("run the scan again") < take.index("stop") < take.index("first remove")  # an edit made meanwhile
    assert "the lines you showed are no longer the ones in the files" in take
    assert text.index("first remove the files named as only here") < text.index("then write only the files named as")
    assert "upper and lower case" in text and "left_out" in text


def sent_names(server):
    server["state"].seen.clear()
    result = run_scan(server)
    assert result.returncode == 0, result.stderr
    return [s["name"] for r in server["state"].seen for s in r["body"]["skills"]]


@pytest.mark.parametrize("folder", ["zz", "invoices"])
def test_the_name_the_scan_prints_always_means_that_skill(server, folder):
    """Skill pdf in folder zz or invoices, and skill Invoices in folder pdf: also with the two names swapped."""
    make_skill(server["skills"], "pdf", "Invoices", "does invoices for everyone")
    make_skill(server["skills"], folder, "pdf", "does pdf for everyone")
    share_version(server, {"SKILL.md": b"x"})
    assert sorted(sent_names(server)) == ["Invoices", "pdf"]
    for name, other in (("pdf", "Invoices"), ("Invoices", "pdf")):
        assert "name: " + name in json.loads(run_scan(server, "--bundle", name).stdout)["skill_md"]
        assert "Left as it is: {}.".format(name) in run_scan(server, "--leave", name).stdout
        assert run_scan(server, "--skip", name).returncode == 0
        assert sent_names(server) == [other]
        assert run_scan(server, "--unskip", name).returncode == 0
        server["state"].seen.clear()
        assert run_scan(server, "--exclude", name).returncode == 0
        assert [s["name"] for s in server["state"].seen[0]["body"]["skills"]] == [other]
    assert run_scan(server, "--skip", "pdf", "invoices").returncode == 0
    listed = run_scan(server, "--skipped").stdout
    assert "  - pdf (skill Invoices)" in listed and "  - {} (skill pdf)".format(folder) in listed


def test_two_folders_of_one_name_are_told_apart_by_the_skill_name(server, tmp_path):
    make_skill(server["skills"], "docs", "writer", "writes the docs for everyone")
    more = tmp_path / "more"
    make_skill(more, "docs", "reader", "reads the docs for everyone")
    both = ("--skills-dir", str(more))
    share_version(server, {"SKILL.md": b"x"})
    assert run_scan(server, *both).returncode == 0
    for option in ("--leave", "--skip", "--bundle", "--exclude"):
        server["state"].seen.clear()
        r = run_scan(server, *both, option, "docs")
        assert r.returncode == 2 and "writer, reader" in r.stderr and r.stdout == "" and server["state"].seen == [], option
    for name, other in (("writer", "reader"), ("reader", "writer")):
        assert run_scan(server, *both, "--skip", name).returncode == 0
        assert [s["name"] for s in json.loads(run_scan(server, *both, "--json").stdout)["skills"]] == [other]
        assert run_scan(server, *both, "--unskip", name).returncode == 0
    # A list from before: the folder name of a skill in another folder than the user's own still counts.
    skip = server["config"].with_name("skills-skip.json")
    make_skill(more, "old", "older", "does old things for everyone")
    skip.write_text('["old"]')
    assert [s["name"] for s in json.loads(run_scan(server, *both, "--json").stdout)["skills"]] == ["writer", "reader"]
    assert run_scan(server, *both, "--unskip", "older").returncode == 0 and json.loads(skip.read_text()) == []


def test_an_edit_of_a_file_too_big_to_read_asks_again(server):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    (folder / "data.txt").write_text("x" * 300_000)
    share_version(server, {"SKILL.md": (folder / "SKILL.md").read_bytes(), "data.txt": b"x"})
    assert shared_of(server)["changed"] == ["data.txt"]
    assert run_scan(server, "--leave", "kb").returncode == 0
    assert shared_of(server)["left"]
    (folder / "data.txt").write_text("y" * 300_001)
    assert not shared_of(server)["left"]


def test_generated_folders_are_left_out_on_both_sides():
    from commonbook.sources import share
    for name in scan_mod._hook().SHARE_SKIP_DIRS:
        for path in (name + "/a.js", "lib/" + name + "/a.js", name):
            assert not scan_mod._shareable_path(path)
            with pytest.raises(share.ShareError):
                share.check_path(path)


@pytest.mark.parametrize("algorithm", ["sha1", "sha256"])
@pytest.mark.parametrize("local, shared", [(b"a\r\nb\r\n", b"a\nb\n"), (b"a\nb\n", b"a\r\nb\r\n"), (b"a\r\nb\n", b"a\r\nb\n")])
def test_line_endings_alone_are_no_difference(tmp_path, local, shared, algorithm):
    (tmp_path / "SKILL.md").write_bytes(local)
    found = scan_mod.compare_copy(str(tmp_path), {"SKILL.md": object_id(shared, algorithm)})
    assert found["same"] == 1 and found["changed"] == []
    assert scan_mod.compare_copy(str(tmp_path), {"SKILL.md": object_id(shared + b" ", algorithm)})["changed"] == ["SKILL.md"]


def test_the_report_says_how_sure_it_is_that_this_is_a_copy(server):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    share_version(server, {"SKILL.md": b"something else"})
    assert "    perhaps another skill: only the name is the same" in run_scan(server).stdout
    share_version(server, {"SKILL.md": b"something else"}, same_description=True)
    assert "    probably a copy: the description is the same" in run_scan(server).stdout
    assert "most words of the description" not in run_scan(server).stdout
    share_version(server, {"SKILL.md": (folder / "SKILL.md").read_bytes()})
    assert "(same as the shared version)" in run_scan(server).stdout
    share_version(server, {"SKILL.md": b"something else"})
    assert "    a copy: in an earlier scan the two were the same" in run_scan(server).stdout


SHARED_TEXT = "Rewrites the author's English texts so they read naturally and sound like them, keeping every fact"


@pytest.mark.parametrize("mine, theirs, copy", [
    (SHARED_TEXT.replace("the author's", "Kim's").replace("like them", "like Kim"), SHARED_TEXT, True),
    (SHARED_TEXT.replace("the author's", "Kim's") + " and more " * 40, SHARED_TEXT[:60] + "...", True),  # the server cuts it
    (SHARED_TEXT.upper(), SHARED_TEXT, True),
    (SHARED_TEXT + " and more" * 40, SHARED_TEXT, True),  # what was added at the end does not count
    ("Makes English prose sound human by removing stock phrases, stiff openings and long dashes from it", SHARED_TEXT, False),
    (" ".join(reversed(SHARED_TEXT.split())), SHARED_TEXT, False),  # the same words, in another order
    ("Waters the garden daily", "Waters the garden", False),  # too short to say
    ("Waters the garden", "", False), ("Waters the garden", "...", False)])
def test_a_copy_with_a_few_words_changed_is_a_copy(server, tmp_path, mine, theirs, copy):
    folder = make_skill(server["skills"], "kb", "kb", mine)
    share_version(server, {"SKILL.md": b"something else"}, match={"summary": theirs})
    assert shared_of(server)["likeness"] == ("wording" if copy else "name")
    copies = json.loads((tmp_path / "hook-state" / "skills-copies").read_text())
    assert copies[str(folder)].get("shared") == ("m" if copy else None)  # the hook counts its starts
    assert ("probably a copy: most words of the description are the same" in run_scan(server).stdout) == copy


def test_the_scan_remembers_which_skill_is_a_copy_for_the_hook(server, tmp_path):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    main = (folder / "SKILL.md").read_bytes()

    def remembered():
        run_scan(server)
        return json.loads((tmp_path / "hook-state" / "skills-copies").read_text())[str(folder)].get("shared")

    share_version(server, {"SKILL.md": b"something else"})
    assert remembered() is None  # only the name is the same: perhaps another skill
    share_version(server, {"SKILL.md": main})
    assert remembered() == "m"  # the folder of the shared skill, from the match the server gave
    share_version(server, {"SKILL.md": b"something else"})
    assert remembered() == "m"  # it was the same once
    share_version(server, {"SKILL.md": main})
    (folder / "SKILL.md").write_text("---\nname: kb\ndescription: another skill\n---\nx\n")
    copies = tmp_path / "hook-state" / "skills-copies"
    copies.write_text(json.dumps({str(folder): {"shared": "m"}}))
    share_version(server, {"SKILL.md": main})
    assert remembered() is None
    copies.write_text(json.dumps({str(folder): {"seen": "0", "shared": "m"}}))
    server["state"].respond = None  # the server no longer has a shared version of it
    assert remembered() is None


def test_a_difference_the_user_leaves_is_not_asked_about_until_a_side_changes(server):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    mine = (folder / "SKILL.md").read_bytes()
    nothing = run_scan(server, "--leave", "kb")
    assert nothing.returncode == 2 and "no difference" in nothing.stderr
    share_version(server, {"SKILL.md": b"theirs"})
    assert "Differs from" in run_scan(server).stdout and "Differs from" in run_scan(server).stdout  # no answer yet
    sent = len(server["state"].seen)
    assert run_scan(server, "--leave", "kb", "no-such").returncode == 2  # changes nothing
    assert not shared_of(server)["left"]
    left = run_scan(server, "--leave", "KB")
    assert left.returncode == 0 and "asks again when" in left.stdout and len(server["state"].seen) == sent + 1
    out = run_scan(server).stdout
    assert "(differs from the shared version, left as it is)" in out
    assert "Differs from the shared version (" not in out and "For the agent" not in out
    (folder / "SKILL.md").write_bytes(mine.replace(b"\n", b"\r\n"))
    assert shared_of(server)["left"]  # line endings only
    (folder / "SKILL.md").write_bytes(mine + b"more\n")
    assert not shared_of(server)["left"]
    (folder / "SKILL.md").write_bytes(mine)
    assert shared_of(server)["left"]
    share_version(server, {"SKILL.md": b"theirs, changed"})
    assert not shared_of(server)["left"]


@pytest.mark.parametrize("shared", [
    "text", [], {}, {"files": []}, {"files": {}}, {"files": {"run.sh": "a" * 40}},
    {"files": {"SKILL.md": "not an id"}}, {"files": {"SKILL.md": None}}, {"files": {"SKILL.md": "A" * 40}},
    {"files": {"SKILL.md": "a" * 40, "../../x": "a" * 40}}, {"files": {"SKILL.md": "a" * 40, "a\x1b[2J": "a" * 40}},
    {"files": {"SKILL.md": "a" * 40, **{"f%d" % i: "a" * 40 for i in range(51)}}}])
def test_digests_that_cannot_be_read_are_a_problem_of_that_skill_only(server, shared):
    make_skill(server["skills"], "kb", "kb", "does kb")
    share_version(server, {})
    good = server["state"].respond
    server["state"].respond = lambda body: {**good(body), "skills": [{**s, "shared": shared} for s in good(body)["skills"]]}
    result = run_scan(server)
    assert result.returncode == 0 and "Differs" not in result.stdout and "\x1b" not in result.stdout
    assert "(not compared with the shared version: the server's list of its files could not be read)" in result.stdout


def test_a_copy_that_cannot_be_compared_says_why(server, tmp_path):
    folder = make_skill(server["skills"], "kb", "kb", "does kb")
    share_version(server, {}, files=None, problem="it is \x1b[2Jbusy")
    assert "(not compared with the shared version: it is " in run_scan(server).stdout
    for i in range(33):
        (folder / "f{}.txt".format(i)).write_text("x" * 65000)
    share_version(server, {"SKILL.md": b"x"})
    data = shared_of(server)
    assert data["result"] == "unknown" and data["problem"] == "the local folder has too much text to compare"


def test_a_broken_state_file_and_a_linked_folder(server, tmp_path):
    make_skill(tmp_path / "elsewhere", "kb", "kb", "does kb")
    (server["skills"] / "kb").symlink_to(tmp_path / "elsewhere" / "kb")
    share_version(server, {"SKILL.md": b"x"})
    state = tmp_path / "hook-state"
    state.mkdir()
    for broken in (b"\xff", b"[]", b'{"/x": 1, "/y": {"seen": 2}}'):
        (state / "skills-copies").write_bytes(broken)
        assert "the local folder is a symlink, so a change is made where it points" in run_scan(server).stdout
    saved = json.loads((state / "skills-copies").read_text())
    assert list(saved) == [str(tmp_path / "elsewhere" / "kb")] and (state / "skills-copies").stat().st_mode & 0o777 == 0o600


def test_a_dry_run_says_where_the_comparison_is_made(server):
    make_skill(server["skills"], "kb", "kb", "does kb")
    assert "the comparison with the shared version of a skill is made here" in run_scan(server, "--dry-run").stdout
    assert shared_of(server, "--dry-run") is None and server["state"].seen == []


def test_a_hundred_skills_take_two_requests_and_little_time(server):
    text = b"line of text\n" * 200
    for i in range(100):
        folder = make_skill(server["skills"], "s%03d" % i, "s%03d" % i, "does it")
        for f in range(5):
            (folder / "f{}.md".format(f)).write_bytes(text)
    share_version(server, {"SKILL.md": b"x", **{"f%d.md" % f: text for f in range(5)}})
    started = time.monotonic()
    result = run_scan(server)
    assert "Differs from the shared version (100):" in result.stdout and len(server["state"].seen) == 2
    assert time.monotonic() - started < 10  # about half a second; the bound is for a busy test machine
