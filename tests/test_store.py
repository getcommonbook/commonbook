# SPDX-License-Identifier: AGPL-3.0-or-later
"""Store + hybrid search against a real Postgres with pgvector.

Runs only when COMMONBOOK_TEST_DSN points at a throwaway database (it drops the tables) and the
`server` extra is installed. Example: COMMONBOOK_TEST_DSN="host=127.0.0.1 dbname=cbtest user=cb" uv run pytest
"""
import json
import os

import pytest

DSN = os.environ.get("COMMONBOOK_TEST_DSN")
pytest.importorskip("fastembed")
pytestmark = pytest.mark.skipif(not DSN, reason="COMMONBOOK_TEST_DSN not set")


def _row(kind, path, name, summary, owners=("@team-a",)):
    return {"kind": kind, "path": path, "name": name, "summary": summary, "owners": list(owners), "owner_source": "codeowners",
            "version": None, "body": summary, "repo": "git.example/acme/tools", "web_url": None, "commit_sha": "a" * 40,
            "last_commit": "2026-12-01T10:00:00+01:00"}


@pytest.fixture
def store():
    from commonbook.db.store import Store

    s = Store(DSN)
    with s.pool.connection() as c:
        c.execute("DROP TABLE IF EXISTS guideline_confirmations, review_settings, admin_audit, env_token_usage, agent_hooks, "
                  "agent_tokens, "
                  "person_roles, people CASCADE")
        c.execute("DROP TABLE IF EXISTS artifact_seen, item_counts, item_totals, hint_signal_totals, hint_signals, search_held_totals, search_totals, searches, events, "
                  "artifact_terms, "
                  "artifacts, repos, cb_meta CASCADE")
    s.ensure()
    yield s
    s.close()


def test_sync_search_and_incremental(store, tmp_path):
    rows = [
        _row("skill", "skills/pdf-invoices", "pdf-invoices", "Extract line items and totals from PDF invoices."),
        _row("tool", "scripts/backup.sh", "backup.sh", "Back up Postgres volumes to S3 every night.", ("@ops",)),
        _row("mcp", "mcp/jira", "jira-mcp", "Read and create Jira tickets over MCP."),
        _row("doc", "docs/deploy.md", "Deploying", "How we deploy services with Docker Compose."),
    ]
    (tmp_path / "state.json").write_text(json.dumps({"_version": 2, "repos": {"git.example/acme/tools": "a" * 40}}))
    (tmp_path / "x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    assert store.sync(tmp_path) == {"loaded": 1, "unchanged": 0, "dropped": 0, "artifacts": 4, "failed": [], "stale": [],
                                  "searches_pruned": 0, "signals_pruned": 0, "counts_pruned": 0}
    assert store.sync(tmp_path)["unchanged"] == 1

    hits = store.search("parse a pdf invoice", k=2)
    assert hits[0]["name"] == "pdf-invoices" and hits[0]["owners"] == ["@team-a"]
    assert all(isinstance(h["sim"], float) and -1.0 <= h["sim"] <= 1.0 for h in hits)
    assert store.search("nightly database backup", k=1)[0]["path"] == "scripts/backup.sh"
    assert [h["kind"] for h in store.search("tickets", k=3, kinds=["mcp"])] == ["mcp"]

    (tmp_path / "state.json").write_text(json.dumps({"_version": 2, "repos": {}}))
    assert store.sync(tmp_path)["dropped"] == 1
    assert store.search("pdf", k=3) == []


def test_record_event_and_stats(store):
    store.ensure()  # a second ensure() must be harmless (ALTER ... IF NOT EXISTS)
    a = store.record_event("parse pdf invoices", "reused", repo="git.example/acme/tools", kind="skill",
                           path="skills/pdf-invoices", agent="alice")
    b = store.record_event("nightly backup", "built", reason="nothing for S3", agent="bob")
    assert isinstance(a, int) and b > a
    with pytest.raises(ValueError):
        store.record_event("x", "built")  # built needs a reason
    assert store.outcome_stats() == {"reused": 1, "extended": 0, "built": 1}
    with store.pool.connection() as c:
        rows = c.execute("SELECT outcome, agent, path FROM events ORDER BY id").fetchall()
    assert rows == [("reused", "alice", "skills/pdf-invoices"), ("built", "bob", None)]


def test_record_search(store):
    store.ensure()  # idempotent with the searches table
    hits = [{"repo": f"r{i}", "kind": "skill", "path": f"p{i}", "name": f"n{i}", "score": 0.5 - i / 10,
             "summary": "not kept", "owners": ["x"]} for i in range(5)]
    a = store.record_search("parse pdf invoices", 5, ["skill"], hits, 17, agent="alice")
    b = store.record_search("nightly backup", 3, None, [], 4, agent=" ")
    assert b > a
    with store.pool.connection() as c:
        rows = c.execute("SELECT agent, intent, k, kinds, hits, ms FROM searches ORDER BY id").fetchall()
    assert rows[0][:4] == ("alice", "parse pdf invoices", 5, ["skill"])
    assert rows[0][4] == [{"repo": f"r{i}", "kind": "skill", "path": f"p{i}", "name": f"n{i}", "score": 0.5 - i / 10}
                          for i in range(3)]
    assert rows[0][5] == 17
    assert rows[1] == (None, "nightly backup", 3, None, [], 4)


def test_record_eval_last_eval_and_usage(store):
    store.ensure()
    assert store.last_eval() is None
    first = store.record_eval({"gold_sha": "aaa", "recall_at_5": 0.9})
    second = store.record_eval({"gold_sha": "bbb", "recall_at_5": 0.95, "misses": [{"id": "r08"}]})
    assert second > first
    last = store.last_eval()
    assert last["gold_sha"] == "bbb" and last["report"]["misses"] == [{"id": "r08"}]
    assert isinstance(last["at"], float) and last["artifacts"] >= 0
    store.record_search("q", 3, None, [], 1, agent="alice:hook")
    store.record_search("q", 3, None, [], 1, agent="alice")
    store.record_event("pdf", "built", reason="none fit", agent="alice")
    u = store.usage()
    assert u["searches"]["alice:hook"] >= 1 and u["searches"]["alice"] >= 1
    assert ("alice", "built", 1) in u["outcomes"] or any(o[:2] == ("alice", "built") for o in u["outcomes"])


# ---------- hostile index files, version reloads, search log retention ----------
def _index(tmp_path, repos: dict[str, list[dict]], version=3):
    for f in tmp_path.glob("*.jsonl"):
        f.unlink()
    shas = {}
    for i, (key, rows) in enumerate(repos.items()):
        shas[key] = "a" * 40
        (tmp_path / f"r{i}.jsonl").write_text("".join(json.dumps({**r, "repo": key}) + "\n" for r in rows))
    (tmp_path / "state.json").write_text(json.dumps({"_version": version, "repos": shas}))


def test_one_bad_repository_does_not_stop_the_others(store, tmp_path):
    good = _row("skill", "skills/ok", "ok", "A fine skill.")
    nul = {**_row("doc", "docs/env.md", "env\x00name", "GITEA_TOKEN=x\x00PGPASSWORD=y"), "body": "a\x00b",
           "owners": ["@o\x00k"], "version": {"major": 1}}
    bad = _row("nonsense-kind", "x", "x", "violates the kind CHECK")
    _index(tmp_path, {"git.example/a/good": [good], "git.example/a/nul": [nul], "git.example/a/bad": [bad]})
    (tmp_path / "zz.jsonl").write_text('{"repo": "git.example/a/broken", "kind": "skill"}\n{not json\n')
    state = json.loads((tmp_path / "state.json").read_text())
    state["repos"]["git.example/a/broken"] = "b" * 40
    (tmp_path / "state.json").write_text(json.dumps(state))

    stats = store.sync(tmp_path)
    assert stats["loaded"] == 2 and stats["artifacts"] == 2
    assert len(stats["failed"]) == 2
    assert any(f.startswith("git.example/a/bad: ") for f in stats["failed"])
    assert any(f.startswith("zz.jsonl: unreadable") for f in stats["failed"])
    with store.pool.connection() as c:
        row = c.execute("SELECT name, summary, body, owners, version FROM artifacts WHERE repo = 'git.example/a/nul'").fetchone()
        repos = {k for (k,) in c.execute("SELECT key FROM repos").fetchall()}
    assert row == ("envname", "GITEA_TOKEN=xPGPASSWORD=y", "ab", ["@ok"], '{"major":1}')
    assert repos == {"git.example/a/good", "git.example/a/nul"}


def test_a_new_index_version_reloads_at_the_same_commit(store, tmp_path):
    _index(tmp_path, {"git.example/a/x": [_row("skill", "skills/old", "old", "Old content.")]}, version=2)
    assert store.sync(tmp_path)["loaded"] == 1
    assert store.sync(tmp_path)["unchanged"] == 1
    _index(tmp_path, {"git.example/a/x": [_row("skill", "skills/new", "new", "New content.")]}, version=3)
    stats = store.sync(tmp_path)
    assert stats["loaded"] == 1 and stats["unchanged"] == 0
    with store.pool.connection() as c:
        assert c.execute("SELECT name FROM artifacts").fetchall() == [("new",)]


def test_search_log_retention_keeps_usage_counts(store, tmp_path, monkeypatch):
    for agent in ("alice", "alice", "bob", None):
        store.record_search("q", 3, None, [], 1, agent=agent)
    with store.pool.connection() as c:
        c.execute("UPDATE searches SET at = now() - interval '40 days' WHERE agent = 'alice' OR agent IS NULL")
        c.execute("INSERT INTO searches (at, agent, intent, k, hits, ms) VALUES (now() - interval '10 days', 'bob', 'q', 3, '[]', 1)")
    before = store.usage()["searches"]
    assert store.prune_searches(0) == 0  # 0 keeps everything
    monkeypatch.setenv("COMMONBOOK_SEARCH_RETENTION_DAYS", "30")
    _index(tmp_path, {})
    assert store.sync(tmp_path)["searches_pruned"] == 3
    with store.pool.connection() as c:
        assert c.execute("SELECT count(*) FROM searches").fetchone()[0] == 2
    assert store.usage()["searches"] == before == {"alice": 2, "bob": 2, "": 1}
    store.record_search("q", 3, None, [], 1, agent="alice")
    assert store.usage()["searches"]["alice"] == 3
    monkeypatch.setenv("COMMONBOOK_SEARCH_RETENTION_DAYS", "5")
    assert store.prune_searches() == 1  # bob's 10-day-old search
    assert store.usage()["searches"]["bob"] == 2


def test_retention_setting_is_validated(monkeypatch):
    from commonbook.db.store import retention_days

    monkeypatch.delenv("COMMONBOOK_SEARCH_RETENTION_DAYS", raising=False)
    assert retention_days() == 30
    monkeypatch.setenv("COMMONBOOK_SEARCH_RETENTION_DAYS", "0")
    assert retention_days() == 0
    for bad in ("-1", "ten", "1.5"):
        monkeypatch.setenv("COMMONBOOK_SEARCH_RETENTION_DAYS", bad)
        with pytest.raises(ValueError):
            retention_days()


# ---------- NUL in an agent's intent; Unicode line separators; rows kept after a version bump ----------
def test_nul_and_controls_in_an_intent_are_cleaned_not_refused(store):
    sid = store.record_search("find the backup script\x00\x01 " + "x" * 2000, 3, None, [], 5, agent="al\x00ice")
    eid = store.record_event("pdf\x00 parser", "built", repo="r\x00", path="p\x00", reason="none\x00 fit", agent="bob")
    with store.pool.connection() as c:
        intent, agent = c.execute("SELECT intent, agent FROM searches WHERE id = %s", (sid,)).fetchone()
        ev = c.execute("SELECT intent, repo, path, reason FROM events WHERE id = %s", (eid,)).fetchone()
    assert intent.startswith("find the backup script x") and len(intent) == 1000 and agent == "alice"
    assert ev == ("pdf parser", "r", "p", "none fit")


def test_an_index_file_with_raw_unicode_line_separators_loads(store, tmp_path):
    row = {**_row("skill", "skills/sep", "sep", "one two"), "body": "a b c\u0085d"}
    (tmp_path / "r0.jsonl").write_text(json.dumps({**row, "repo": "git.example/a/sep"}, ensure_ascii=False) + "\n",
                                       encoding="utf-8")  # as the indexer wrote before ensure_ascii
    (tmp_path / "state.json").write_text(json.dumps({"_version": 3, "repos": {"git.example/a/sep": "a" * 40}}))
    stats = store.sync(tmp_path)
    assert stats["loaded"] == 1 and not stats["failed"]
    with store.pool.connection() as c:
        assert c.execute("SELECT body FROM artifacts WHERE repo = 'git.example/a/sep'").fetchone() == ("a b c\u0085d",)


def test_a_kept_repository_keeps_its_rows_and_others_are_dropped(store, tmp_path):
    _index(tmp_path, {"git.example/a/kept": [_row("skill", "skills/k", "k", "Kept.")],
                      "git.example/a/gone": [_row("skill", "skills/g", "g", "Gone.")]}, version=2)
    assert store.sync(tmp_path)["loaded"] == 2
    for f in tmp_path.glob("*.jsonl"):
        f.unlink()
    # Version 3 failed on both; the indexer found the first one's old rows safe to keep.
    (tmp_path / "state.json").write_text(json.dumps({"_version": 3, "repos": {}, "kept": {"git.example/a/kept": 2}}))
    stats = store.sync(tmp_path)
    assert stats["dropped"] == 1 and stats["stale"] == ["git.example/a/kept: kept its rows from index version 2; "
                                                        "it failed to reindex"]
    with store.pool.connection() as c:
        assert c.execute("SELECT repo, name FROM artifacts").fetchall() == [("git.example/a/kept", "k")]
    (tmp_path / "state.json").write_text(json.dumps({"_version": 3, "repos": {}}))  # not kept any more
    assert store.sync(tmp_path)["dropped"] == 1


def test_what_the_scope_does_not_take_goes_and_comes_back(store, tmp_path):
    shared, other = "git.example/acme/shared", "git.example/acme/other"
    rows = [_row("skill", "skills/k", "k", "A skill."), _row("skill", "old/k", "old", "Not approved."),
            _row("doc", "README.md", "Readme", "A document.")]
    _index(tmp_path, {shared: rows, other: rows}, version=8)
    state = json.loads((tmp_path / "state.json").read_text())

    def sync(found, **more):
        (tmp_path / "state.json").write_text(json.dumps({**state, "found": found, "shared": shared, **more}))
        store.sync(tmp_path)
        return {(r["repo"], r["path"]) for r in store.browse()}

    everything = {(repo, r["path"]) for repo in (shared, other) for r in rows}
    assert sync(["skill", "doc"]) == everything
    assert sync([]) == {(shared, "skills/k")}
    again = store.sync(tmp_path)  # the other one is not read at all, so not loaded and dropped each time either
    assert (again["loaded"], again["unchanged"], again["dropped"]) == (0, 1, 0)
    assert sync(["doc"]) == {(shared, "skills/k"), (shared, "README.md"), (other, "README.md")}  # at the same commit
    assert sync(["skill", "doc"]) == everything
    only_shared = {shared: state["repos"][shared]}  # the other one keeps its older rows, but not what nobody approved
    assert sync([], repos=only_shared, kept={other: 5}) == {(shared, "skills/k")}


def test_the_items_of_one_repository(store):
    store.replace_repo("git.example/Acme/Shared", "a" * 40, [_row("skill", "skills/k", "k", "A skill.")], 9)
    store.replace_repo("git.example/acme/other", "a" * 40, [_row("mcp", "mcps/m", "m", "A server.")], 9)
    assert store.items_of("git.example/acme/shared") == {("skill", "skills/k")}
    assert store.items_of("git.example/acme/none") == set()


def test_older_rows_with_a_secret_go_without_a_forge(store):
    from commonbook.indexer.run import Scope

    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    repo = "git.example/acme/shared"
    rows = [_row("skill", "skills/k", "k", "A skill."), _row("skill", "skills/s", "s", f"Uses {key}.")]
    store.replace_repo(repo, "a" * 40, rows, 6)
    assert {r["path"] for r in store.browse()} == {"skills/k", "skills/s"}
    done = store.keep_only(None)
    assert {r["path"] for r in store.browse()} == {"skills/k"}
    assert done == {"dropped": 0, "items": 0, "refused": [f"{repo}: skills/s is removed, it holds a secret: access token"]}
    assert store.keep_only(None)["refused"] == [] and store.keep_only(Scope("git.example/acme/other"))["dropped"] == 1
    assert store.browse() == []


def test_a_repository_the_index_lost_track_of_keeps_its_rows(store, tmp_path):
    _index(tmp_path, {"git.example/a/lost": [_row("skill", "skills/l", "l", "Lost.")],
                      "git.example/a/gone": [_row("skill", "skills/g", "g", "Gone.")]}, version=5)
    assert store.sync(tmp_path)["loaded"] == 2
    state = {"_version": 5, "repos": {}, "unknown": {"rows_from": 3, "except": ["git.example/a/gone"]}}
    (tmp_path / "state.json").write_text(json.dumps(state))
    stats = store.sync(tmp_path)
    assert stats["dropped"] == 1 and len(stats["stale"]) == 1
    with store.pool.connection() as c:
        assert c.execute("SELECT repo, name FROM artifacts").fetchall() == [("git.example/a/lost", "l")]


# ---------- reuse signals from the hook ----------
SESSION = "0123456789abcdef"
TOOL = {"repo": "git.example/acme/tools", "kind": "tool", "path": "scripts/backup.sh"}
SKILL = {"repo": "git.example/acme/tools", "kind": "skill", "path": "skills/pdf"}


def test_hint_signals_are_idempotent_and_used_implies_shown(store):
    store.ensure()  # idempotent with the signal tables
    assert store.record_hint_signals("shown", SESSION, [TOOL, SKILL], agent="alice") == 2
    assert store.record_hint_signals("shown", SESSION, [TOOL], agent="alice") == 0
    assert store.record_hint_signals("used", SESSION, [{**TOOL, "seconds": 12}], via="bash", agent="alice") == 1
    assert store.record_hint_signals("used", SESSION, [{**TOOL, "seconds": 99}], via="read", agent="alice") == 0
    # a used signal whose shown signal was lost still counts as shown
    assert store.record_hint_signals("used", "fedcba9876543210", [{**SKILL, "seconds": 0}], via="skill", agent="bob") == 1
    with store.pool.connection() as c:
        rows = c.execute("SELECT event, agent, session, kind, via, seconds FROM hint_signals ORDER BY id").fetchall()
    assert rows == [("shown", "alice", SESSION, "tool", None, None), ("shown", "alice", SESSION, "skill", None, None),
                    ("used", "alice", SESSION, "tool", "bash", 12),
                    ("used", "bob", "fedcba9876543210", "skill", "skill", 0),
                    ("shown", "bob", "fedcba9876543210", "skill", None, None)]
    signals = sorted(store.usage()["hint_signals"])
    assert signals == [("alice", "shown", 2), ("alice", "used", 1), ("bob", "shown", 1), ("bob", "used", 1)]
    report = store.hint_report(7, 10)
    assert report["total"] == {"shown": 3, "used": 2, "ratio": 0.667}
    assert report["agents"] == [{"agent": "alice", "shown": 2, "used": 1, "ratio": 0.5},
                                {"agent": "bob", "shown": 1, "used": 1, "ratio": 1.0}]
    # skills/pdf was shown to alice and to bob (implied by bob's use): more often shown, so listed first at equal use
    assert [(r["path"], r["used"], r["shown"]) for r in report["top_used"]] == [("skills/pdf", 1, 2),
                                                                               ("scripts/backup.sh", 1, 1)]


def test_fetches_are_counted_per_day_agent_and_item(store):
    for agent in ("alice", "alice", "bob\x00", None):
        store.record_item("fetched", "skill", "pdf-invoices", agent)
    store.record_item("fetched", "mcp", "jira", "alice")
    with store.pool.connection() as c:
        rows = c.execute("SELECT agent, kind, name, n FROM item_counts ORDER BY 1, 2").fetchall()
        assert rows == [("", "skill", "pdf-invoices", 1), ("alice", "mcp", "jira", 1), ("alice", "skill", "pdf-invoices", 2),
                        ("bob", "skill", "pdf-invoices", 1)]
        c.execute("UPDATE item_counts SET day = day - 7 WHERE agent = 'bob'")
    store.record_item("fetched", "skill", "pdf-invoices", "bob")
    assert sorted(store.usage()["items"]) == [
        ("", "fetched", "skill", 1), ("alice", "fetched", "mcp", 1), ("alice", "fetched", "skill", 2), ("bob", "fetched", "skill", 2)]
    assert store.hint_report(7)["fetched"] == [{"kind": "skill", "name": "pdf-invoices", "fetches": 4, "agents": 3},
                                               {"kind": "mcp", "name": "jira", "fetches": 1, "agents": 1}]
    assert store.hint_report(8, 1)["fetched"] == [{"kind": "skill", "name": "pdf-invoices", "fetches": 5, "agents": 3}]


def test_starts_are_counted_apart_from_fetches(store):
    store.record_item("fetched", "skill", "pdf-invoices", "alice")
    for _ in range(2):
        store.record_item("started", "skill", "pdf-invoices", "alice")
    report = store.hint_report(7)
    assert report["fetched"] == [{"kind": "skill", "name": "pdf-invoices", "fetches": 1, "agents": 1}]
    assert report["started"] == [{"kind": "skill", "name": "pdf-invoices", "starts": 2, "agents": 1}]
    with store.pool.connection() as c:
        c.execute("UPDATE item_counts SET day = day - 31")
    assert store.prune_counts(30) == 3 and store.hint_report(7)["started"] == []
    assert sorted(store.usage()["items"]) == [("alice", "fetched", "skill", 1), ("alice", "started", "skill", 2)]
    assert store.skills_at("skills/none") == []


def test_fetch_retention_keeps_the_totals_and_not_the_items(store):
    for _ in range(3):
        store.record_item("fetched", "skill", "pdf-invoices", "alice")
    with store.pool.connection() as c:
        c.execute("UPDATE item_counts SET day = day - 31")
    store.record_item("fetched", "skill", "pdf-invoices", "alice")
    assert store.prune_counts(0) == 0 and store.prune_counts(31) == 0
    assert store.prune_counts(30) == 3 and store.prune_counts(30) == 0
    assert store.usage()["items"] == [("alice", "fetched", "skill", 4)]
    with store.pool.connection() as c:
        assert c.execute("SELECT agent, kind, n FROM item_counts").fetchall() == [("alice", "skill", 1)]
        c.execute("UPDATE item_counts SET day = day - 31")
    assert store.prune_counts(30) == 1 and store.usage()["items"] == [("alice", "fetched", "skill", 4)]


def test_hint_signal_retention_keeps_usage_counts(store, tmp_path, monkeypatch):
    store.record_hint_signals("shown", SESSION, [TOOL, SKILL], agent="alice")
    store.record_hint_signals("used", SESSION, [{**TOOL, "seconds": 5}], via="read")
    with store.pool.connection() as c:
        c.execute("UPDATE hint_signals SET at = now() - interval '40 days' WHERE kind = 'tool'")
    before = sorted(store.usage()["hint_signals"])
    assert store.hint_report(7)["total"] == {"shown": 1, "used": 0, "ratio": 0.0}  # the tool rows are 40 days old
    monkeypatch.setenv("COMMONBOOK_SEARCH_RETENTION_DAYS", "30")
    _index(tmp_path, {})
    assert store.sync(tmp_path)["signals_pruned"] == 2  # the tool's shown (alice) and used (no agent) rows
    with store.pool.connection() as c:
        assert c.execute("SELECT count(*) FROM hint_signals").fetchone()[0] == 1
    assert sorted(store.usage()["hint_signals"]) == before
    assert store.prune_hint_signals(0) == 0


def test_every_hit_carries_a_cosine_so_the_find_floor_applies_to_keyword_hits_too(store, tmp_path):
    """find_existing's floor reads `sim`. The store computes it from the artifact's own embedding for every fused hit,
    whichever list (vector, keyword, rescue) brought it in, so a keyword hit is floored on its real cosine and an
    exact name in the intent keeps it (names_exactly)."""
    from commonbook.search import results

    rows = [
        _row("tool", "scripts/zqxwv-relay.sh", "zqxwv-relay.sh", "Turns the kitchen lights off at night."),
        _row("tool", "scripts/backup.sh", "backup.sh", "Back up Postgres volumes to S3 every night.", ("@ops",)),
        _row("doc", "docs/deploy.md", "Deploying", "How we deploy services with Docker Compose."),
    ]
    (tmp_path / "state.json").write_text(json.dumps({"_version": 2, "repos": {"git.example/acme/tools": "a" * 40}}))
    (tmp_path / "x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    store.sync(tmp_path)

    intent = "where is zqxwv-relay.sh"
    groups = results.find(store, intent, 3)
    assert groups and all(isinstance(g["sim"], float) and -1.0 <= g["sim"] <= 1.0 for g in groups)
    named = next(g for g in groups if g["name"] == "zqxwv-relay.sh")
    # A floor above every similarity: only the hit the intent names survives.
    floor = min(max(g["sim"] for g in groups) + 0.01, 1.0)
    kept, best = results.above_floor(groups, intent, floor)
    assert [g["name"] for g in kept] == ["zqxwv-relay.sh"]
    others = [g["sim"] for g in groups if g is not named]
    assert best == (max(others) if others else None)


def test_a_typo_in_a_name_finds_the_item_in_the_portal(store, tmp_path):
    from commonbook.search import results

    rows = [
        _row("skill", "skills/incident-report", " Incident-Report", "Write down what went wrong and when."),
        _row("tool", "scripts/backup.sh", "backup.sh", "Back up Postgres volumes to S3 every night.", ("@ops",)),
        _row("doc", "docs/backup.md", "backup.sh", "How the nightly backup works."),
        _row("doc", "docs/long.md", "x" * 121, "A title that is no name."),
    ]
    (tmp_path / "state.json").write_text(json.dumps({"_version": 2, "repos": {"git.example/acme/tools": "a" * 40}}))
    (tmp_path / "x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    store.sync(tmp_path)

    assert store.names() == ["backup.sh", "incident-report"] and store.names(["doc"]) == ["backup.sh"]
    # A floor above every similarity: only the name can bring an item in.
    found = results.find_shown(store, "incidnet", 21, 1.0)
    assert [(g["path"], g["by_name"]) for g in found] == [("skills/incident-report", True)]
    assert results.find_shown(store, "zzzz", 21, 1.0) == []
    assert len(results.find_shown(store, "zzzz", 21, 0.0)) == 4


def test_skills_named_is_an_exact_lookup_by_name(store, tmp_path):
    older = {**_row("skill", "old/pdf-invoices", "PDF-Invoices", "An older copy."), "last_commit": "2026-11-01T10:00:00+01:00"}
    rows = [
        _row("skill", "skills/pdf-invoices", " pdf-invoices", "Extract line items and totals from PDF invoices."),
        older,
        _row("skill", "skills/pdf-invoices-eu", "pdf-invoices-eu", "The same for EU invoices."),
        _row("tool", "scripts/pdf-invoices", "pdf-invoices", "A script with the name of the skill."),
    ]
    (tmp_path / "state.json").write_text(json.dumps({"_version": 2, "repos": {"git.example/acme/tools": "a" * 40}}))
    (tmp_path / "x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert store.sync(tmp_path)["artifacts"] == 4

    found = store.skills_named(["PDF-INVOICES ", "does-not-exist", ""])
    # only skills, only the exact name (case and outer whitespace ignored), the most recently changed copy first
    assert [(h["kind"], h["path"]) for h in found] == [("skill", "skills/pdf-invoices"), ("skill", "old/pdf-invoices")]
    assert all(h["sim"] is None and h["repo"] == "git.example/acme/tools" for h in found)
    assert isinstance(found[0]["last_commit"], str)
    assert store.skills_named([]) == [] and store.skills_named(["  "]) == []
    assert store.skills_named(["pdf-invoices%"]) == [] and store.skills_named(["pdf_invoices"]) == []  # no wildcards


# ---------- tokens, people, roles and the audit (mcp/accounts.py) ----------
ISSUER = "https://id.example"
ALICE = {"token": "alice"}


def test_tokens_are_hashes_with_one_active_name(store):
    from commonbook.db.store import TokenLimit

    store.ensure_account_tables()  # idempotent next to ensure()
    a = store.create_token("ci-bot", b"\x01" * 32, ALICE, 10)
    assert isinstance(a, int)
    assert store.create_token("ci-bot", b"\x02" * 32, ALICE, 10) is None  # one active token per name
    assert store.account_snapshot(None) == ([(a, "ci-bot", b"\x01" * 32)], [])
    tokens, usage = store.list_tokens()
    assert [(t["name"], t["created_by"], t["revoked_at"]) for t in tokens] == [("ci-bot", "token alice", None)]
    assert "digest" not in tokens[0] and usage == {}
    assert store.revoke_token(a, ALICE) == "ci-bot" and store.revoke_token(a, ALICE) is None
    assert store.account_snapshot(None) == ([], [])
    b = store.create_token("ci-bot", b"\x02" * 32, ALICE, 1)  # the name is free again
    with pytest.raises(TokenLimit):
        store.create_token("other", b"\x03" * 32, ALICE, 1)
    store.touch_tokens({b: 2_000_000_000.0}, {"alice": 2_000_000_000.0})
    store.touch_tokens({b: 1_000_000_000.0}, {"alice": 1_000_000_000.0})  # never back in time
    tokens, usage = store.list_tokens()
    assert tokens[0]["name"] == "ci-bot" and tokens[0]["revoked_at"] is None
    assert tokens[0]["last_used_at"].startswith("2033") and usage["alice"].startswith("2033")
    assert tokens[1]["revoked_by"] == "token alice"
    assert [e["action"] for e in store.audit()] == ["token_create", "token_revoke", "token_create"]


def test_the_latest_hook_of_each_agent_is_kept(store):
    assert store.hook_versions() == {}
    store.record_hook_version("alice", "0123456789ab")
    store.record_hook_version("bob", None)  # a hook from before it sent its version
    first = store.hook_versions()
    assert {a: s["hook"] for a, s in first.items()} == {"alice": "0123456789ab", "bob": None}
    store.record_hook_version("alice", "ba9876543210")
    later = store.hook_versions()
    assert later["alice"]["hook"] == "ba9876543210" and later["alice"]["seen_at"] > first["alice"]["seen_at"]
    assert later["bob"] == first["bob"]


def test_review_settings_are_one_row_with_an_audit(store):
    assert store.review_settings() is None and store.clear_review_settings(ALICE) is False
    store.set_review_settings("openai", "openai", "https://api.openai.com/v1", "m-1", b"sealed", ALICE)
    uma = {"issuer": ISSUER, "subject": "u-9", "name": "Uma"}
    store.set_review_settings("custom", "anthropic", "https://llm.example/v1", "m-2", None, uma)
    row = store.review_settings()
    assert row.pop("updated_at").startswith("20")
    assert row == {"provider": "custom", "api": "anthropic", "base_url": "https://llm.example/v1", "model": "m-2",
                   "key_box": None, "updated_by": "Uma"}
    store.set_review_settings("openai", "openai", "https://api.openai.com/v1", "m-1", b"sealed", ALICE)
    assert store.review_settings()["key_box"] == b"sealed" and store.review_settings()["updated_by"] == "token alice"
    # another model keeps the saved key; without a key for this address and API there is nothing to keep
    assert store.update_review_model("openai", "openai", "https://api.openai.com/v1", "m-3", ALICE) is True
    assert (store.review_settings()["model"], store.review_settings()["key_box"]) == ("m-3", b"sealed")
    assert store.update_review_model("custom", "openai", "https://llm.example/v1", "m-4", ALICE) is False
    assert store.update_review_model("custom", "anthropic", "https://api.openai.com/v1", "m-4", ALICE) is False
    assert store.clear_review_settings(ALICE) is True and store.review_settings() is None
    assert store.update_review_model("openai", "openai", "https://api.openai.com/v1", "m-5", ALICE) is False
    assert [(e["action"], e["actor"], e["target"]) for e in store.audit()] == [
        ("review_off", "token alice", "model m-3"), ("review_set", "token alice", "model m-3"),
        ("review_set", "token alice", "model m-1"),
        ("review_set", "Uma", "model m-2"), ("review_set", "token alice", "model m-1")]


def test_people_roles_and_removal(store):
    store.ensure()
    uma = store.record_sign_in(ISSUER, "u-2", "Uma User", "uma@example.org", True, "")
    assert store.record_sign_in(ISSUER, "u-2", "Uma U.", None, False, "") == uma  # same person, updated
    assert store.roles_of(ISSUER, "u-2") == set()
    assert store.set_role(uma, "admin", True, ALICE) is True
    assert store.set_role(uma, "admin", True, ALICE) is False
    assert store.set_role(uma + 100, "admin", True, ALICE) is None
    with pytest.raises(ValueError):
        store.set_role(uma, "owner", True, ALICE)
    assert store.roles_of(ISSUER, "u-2") == {"admin"} and store.account_snapshot(ISSUER)[1] == ["u-2"]
    assert store.account_snapshot("https://other.example")[1] == []
    people = store.list_people()
    assert [(p["name"], p["email"], p["roles"]) for p in people] == [("Uma U.", None, ["admin"])]
    assert list(people[0]["granted"]) == ["admin"] and people[0]["granted"]["admin"]["by"] == "token alice"
    assert people[0]["granted"]["admin"]["at"].startswith("20")
    assert store.person(uma)["subject"] == "u-2"
    # someone with a session but no row yet makes a change: they get a row
    ada_actor = {"issuer": ISSUER, "subject": "u-1", "name": "Ada"}
    made = store.create_token("ada-laptop", b"\x04" * 32, ada_actor, 10)
    assert store.list_tokens()[0][0]["created_by"] == "Ada"
    assert store.set_role(uma, "admin", False, ada_actor) is True
    assert store.forget_person(uma, ALICE) is True and store.forget_person(uma, ALICE) is False
    ada = next(p["id"] for p in store.list_people() if p["subject"] == "u-1")
    assert store.forget_person(ada, ALICE) is True
    entries = store.audit()
    assert [(e["action"], e["actor"], e["target"], e["role"]) for e in entries] == [
        ("person_forget", "token alice", "a removed person", None),
        ("person_forget", "token alice", "a removed person", None),
        ("role_revoke", "a removed person", "a removed person", "admin"),
        ("token_create", "a removed person", "token ada-laptop", None),
        ("role_grant", "token alice", "a removed person", "admin")]
    assert store.list_tokens()[0][0]["id"] == made and store.list_tokens()[0][0]["created_by"] is None
    assert len(store.audit(1)) == 1
    with pytest.raises(ValueError):
        store.audit(0)


# ---------- the portal ----------
def _load(tmp_path, sha, rows):
    (tmp_path / "state.json").write_text(json.dumps({"_version": 2, "repos": {"git.example/acme/tools": sha}}))
    (tmp_path / "x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_news_leaves_out_the_first_load_and_shows_new_and_updated(store, tmp_path):
    pdf = _row("skill", "skills/pdf-invoices", "pdf-invoices", "Extract totals from PDF invoices.")
    backup = _row("tool", "scripts/backup.sh", "backup.sh", "Back up Postgres volumes.")
    _load(tmp_path, "a" * 40, [pdf, backup])
    store.sync(tmp_path)
    assert store.news() == []  # the first load into an empty index is no news

    jira = _row("mcp", "mcp/jira", "jira-mcp", "Read and create Jira tickets.")
    _load(tmp_path, "b" * 40, [{**pdf, "summary": "Extract totals and VAT from PDF invoices."}, backup, jira])
    store.sync(tmp_path)
    news = {(n["path"], n["event"]) for n in store.news()}
    assert news == {("skills/pdf-invoices", "updated"), ("mcp/jira", "new")}  # backup.sh did not change
    assert all(isinstance(n["at"], str) and n["owners"] == ["@team-a"] for n in store.news())

    with store.pool.connection() as c:
        c.execute("UPDATE artifact_seen SET first_seen = first_seen - interval '40 days', "
                  "changed_at = changed_at - interval '40 days'")
    assert store.news(days=30) == [] and len(store.news(days=60)) == 2
    assert len(store.news(days=60, limit=1)) == 1
    for bad in (0, -1, True, "30"):
        with pytest.raises(ValueError):
            store.news(days=bad)

    _load(tmp_path, "c" * 40, [backup])  # jira and the pdf skill leave the index: not in the news
    store.sync(tmp_path)
    assert store.news(days=60) == []


def test_browse_and_artifact(store, tmp_path):
    _load(tmp_path, "a" * 40, [_row("skill", "skills/b", "Beta", "b"), _row("tool", "t/a", "alpha", "a"),
                               _row("skill", "skills/c", "gamma", "c")])
    store.sync(tmp_path)
    assert [r["name"] for r in store.browse()] == ["alpha", "Beta", "gamma"]
    assert [r["name"] for r in store.browse(["skill"], offset=1, limit=5)] == ["gamma"]
    one = store.artifact("git.example/acme/tools", "tool", "t/a")
    assert one["name"] == "alpha" and "body" not in one and isinstance(one["last_commit"], str)
    assert store.artifact("git.example/acme/tools", "skill", "t/a") is None
    with pytest.raises(ValueError):
        store.browse(offset=-1)


def test_weak_hits_and_copies_take_no_places_from_good_ones(store, tmp_path, monkeypatch):
    """The floor and the copies are handled over the whole index, before the cut to k."""
    import numpy as np

    from commonbook.db import store as store_mod
    from commonbook.search import embed, results

    dim = embed.dim()

    def vector(sim):
        return [sim, (1 - sim * sim) ** 0.5] + [0.0] * (dim - 2)

    rows = [_row("tool", f"copies/{i:02d}/skills/pdf", "pdf-tool", "Read PDF files.") for i in range(40)]
    rows += [_row("tool", f"weak/{i:02d}", f"weak {i:02d}", "invoice") for i in range(20)]  # the only keyword matches
    rows += [_row("tool", f"good/{i}", f"good {i}", "Something else.") for i in range(3)]
    rows.append(_row("tool", "far/talk.sh", "talk.sh", "Not like it at all."))
    sims = [0.8] * 40 + [0.3 + i / 1000 for i in range(20)] + [0.5, 0.45, 0.41] + [0.1]
    real = embed.embed_passages
    monkeypatch.setattr(store_mod.embed, "embed_passages", lambda texts: ([vector(s) for s in sims], real(texts)[1]))
    _load(tmp_path, "a" * 40, rows)
    assert store.sync(tmp_path)["artifacts"] == len(rows)
    sparse = embed.embed_query("invoice")[1]
    monkeypatch.setattr(store_mod.embed, "embed_query", lambda q: (np.array(vector(1.0)), sparse))

    groups, _ = results.find_above(store, "invoice", 4, 0.40)
    assert [(g["name"], g["copies"]) for g in groups] == [("pdf-tool", 39), ("good 0", 0), ("good 1", 0), ("good 2", 0)]
    assert groups[0]["path"] == "copies/00/skills/pdf"
    groups, _ = results.find_above(store, "invoice for talk.sh", 5, 0.40)
    assert [g["name"] for g in groups][-1] == "talk.sh" and len(groups) == 5
    assert results.find_above(store, "invoice", 3, 0.9) == ([], 0.8)
    assert len(results.find(store, "invoice", 30)) == 25  # without a floor: every distinct artifact there is


def test_items_in_test_folders_take_no_places_in_a_hint_and_are_still_found(store, tmp_path, monkeypatch):
    import numpy as np

    from commonbook.db import store as store_mod
    from commonbook.search import embed, results

    dim = embed.dim()

    def vector(sim):
        return [sim, (1 - sim * sim) ** 0.5] + [0.0] * (dim - 2)

    paths = [f"notes/Attachments/{i:02d}/try.sh" for i in range(30)] + [
        "tests/run.sh", "tools/test-runner/run.sh", "skills/attachments", "scripts/latest/run.sh", "samples.sh"]
    rows = [_row("tool", p, f"item {i}", f"Item number {i}.") for i, p in enumerate(paths)]
    sims = [0.9] * 31 + [0.6, 0.55, 0.5, 0.45]
    real = embed.embed_passages
    monkeypatch.setattr(store_mod.embed, "embed_passages", lambda texts: ([vector(s) for s in sims], real(texts)[1]))
    _load(tmp_path, "a" * 40, rows)
    assert store.sync(tmp_path)["artifacts"] == len(rows)
    sparse = embed.embed_query("item")[1]
    monkeypatch.setattr(store_mod.embed, "embed_query", lambda q: (np.array(vector(1.0)), sparse))

    groups, held, left_out = results.find_hint(store, "item", 4, 0.40)
    assert [g["path"] for g in groups] == ["tools/test-runner/run.sh", "skills/attachments", "scripts/latest/run.sh", "samples.sh"]
    assert held == "test_folder" and len(left_out) == 4 and all(g["path"] in paths[:31] for g in left_out)
    groups, held, left_out = results.find_hint(store, "item", 4, 0.40, gate=False)
    assert all(g["path"] in paths[:31] for g in groups) and held is None and left_out == []
    found, _ = results.find_above(store, "item", 40, 0.40)
    assert len(found) == len(rows) and "aside" not in found[0]


def test_held_hints_are_kept_counted_and_an_older_server_still_writes(store, tmp_path):
    hit = {"repo": "r", "kind": "tool", "path": "tests/x.sh", "name": "x.sh", "score": 0.03}
    store.record_search("yes, carry out the plan", 3, None, [], 4, agent="alice:hook", held="go_ahead", left_out=[hit])
    store.record_search("q", 3, None, [], 4, agent="alice:hook", held="test_folder", left_out=[hit])
    with store.pool.connection() as c:
        # The insert of the release before this one.
        c.execute("INSERT INTO searches (agent, intent, k, kinds, hits, ms) VALUES ('alice', 'q', 3, NULL, '[]'::jsonb, 1)")
        rows = c.execute("SELECT held, hits FROM searches ORDER BY id").fetchall()
        c.execute("UPDATE searches SET at = now() - interval '40 days' WHERE held = 'go_ahead'")
    assert rows == [("go_ahead", [{**hit, "held": True}]), ("test_folder", [{**hit, "held": True}]), (None, [])]
    assert store.hint_report(7)["held"] == [{"reason": "test_folder", "prompts": 1}]
    before = sorted(store.usage()["held"])
    assert before == [("alice:hook", "go_ahead", 1), ("alice:hook", "test_folder", 1)]
    assert store.prune_searches(30) == 1
    assert sorted(store.usage()["held"]) == before


def test_rows_from_before_item_dates_lose_their_date(store, tmp_path):
    _load(tmp_path, "a" * 40, [_row("tool", "t/a", "alpha", "a")])  # index version 2: the date of the head commit
    store.sync(tmp_path)
    store.ensure()
    assert store.browse()[0]["last_commit"] is None
    state = json.loads((tmp_path / "state.json").read_text())
    (tmp_path / "state.json").write_text(json.dumps({**state, "_version": 5}))
    store.sync(tmp_path)
    store.ensure()
    assert store.browse()[0]["last_commit"].startswith("2026-12-01")


def test_guideline_confirmations_keep_the_first_time_per_version(store):
    # u-1 signed in (a people row); u-2 did not get one, so confirming adds it.
    one = store.record_sign_in(ISSUER, "u-1", "Ann Example", "ann@example.org", True, "")
    first = store.confirm_guideline(ISSUER, "u-1", "ignored: the row has a name", "working-with-ai", "v1")
    assert store.confirm_guideline(ISSUER, "u-1", "Ann Example", "working-with-ai", "v1") == first
    store.confirm_guideline(ISSUER, "u-1", "Ann Example", "working-with-ai", "v2")
    store.confirm_guideline(ISSUER, "u-2", "Bo\x00b", "data-and-secrets", "v1")
    store.confirm_guideline("https://other.example", "u-1", "", "data-and-secrets", "v1")  # another person
    mine = store.confirmations_of(ISSUER, "u-1")
    assert [(m["guideline"], m["version"]) for m in mine] == [("working-with-ai", "v2"), ("working-with-ai", "v1")]
    assert mine[1]["at"] == first
    every = store.confirmations()
    assert len(every) == 4 and {e["subject"] for e in every} == {"u-1", "u-2"}
    assert {e["name"] for e in every if e["person"] == one} == {"Ann Example"}
    assert {e["name"] for e in every if e["subject"] == "u-2"} == {"Bob"}  # control characters removed
    assert len(store.confirmations(limit=1)) == 1
    for bad in (("", "u", "n", "g", "v"), (ISSUER, "", "n", "g", "v"), (ISSUER, "u", "n", "g", "x" * 256),
                (ISSUER, "u", "n", "g\n", "v"), (ISSUER, None, "n", "g", "v")):
        with pytest.raises(ValueError):
            store.confirm_guideline(*bad)
    store.ensure_portal_tables()  # harmless when they exist
    assert store.forget_person(one, ALICE) is True  # removing the person on the admin page removes their confirmations
    assert store.confirmations_of(ISSUER, "u-1") == [] and len(store.confirmations()) == 2
    assert store.set_role(store.list_people()[0]["id"], "member", True, ALICE) is True  # the portal's role


def test_another_embedding_model_is_refused_until_the_index_is_dropped(store, tmp_path, monkeypatch):
    """The steps of "Change the embedding model" in guides/production.md, with the SQL that page gives."""
    from pathlib import Path

    from commonbook.db import store as store_mod

    (tmp_path / "state.json").write_text(json.dumps({"_version": 5, "repos": {"git.example/acme/tools": "a" * 40}}))
    (tmp_path / "x.jsonl").write_text(json.dumps(
        _row("tool", "scripts/backup.sh", "backup.sh", "Back up Postgres volumes to S3 every night.")) + "\n")
    store.sync(tmp_path)
    store.create_token("alice", b"d" * 32, {"token": "default"}, 10)
    store.record_event("nightly backup", "built", reason="nothing for S3", agent="alice")
    with store.pool.connection() as c:
        seen = c.execute("SELECT * FROM artifact_seen").fetchall()

    # Another model, with shorter vectors.
    passages, query = store_mod.embed.embed_passages, store_mod.embed.embed_query

    def short_passages(texts):
        dense, sparse = passages(texts)
        return [v[:8] for v in dense], sparse

    def short_query(q):
        dense, sparse = query(q)
        return dense[:8], sparse

    monkeypatch.setattr(store_mod.embed, "DENSE_MODEL", "another/model")
    monkeypatch.setattr(store_mod.embed, "dim", lambda: 8)
    monkeypatch.setattr(store_mod.embed, "embed_passages", short_passages)
    monkeypatch.setattr(store_mod.embed, "embed_query", short_query)
    with pytest.raises(SystemExit):
        store.ensure()
    with pytest.raises(store_mod.OtherModel):
        store.search("nightly database backup")

    guide = Path(__file__).resolve().parents[1] / "docs-site/src/content/docs/guides/production.md"
    sql = next(line for line in guide.read_text(encoding="utf-8").splitlines() if "DROP TABLE" in line).split("'")[1]
    with store.pool.connection() as c:
        c.execute(sql)
    store.ensure()
    assert store.sync(tmp_path)["loaded"] == 1  # from the index files: no repository is read again
    assert store.search("nightly database backup", k=1)[0]["path"] == "scripts/backup.sh"
    assert [t["name"] for t in store.list_tokens()[0]] == ["alice"]
    assert store.outcome_stats()["built"] == 1
    with store.pool.connection() as c:
        assert c.execute("SELECT * FROM artifact_seen").fetchall() == seen  # nothing is news again


def test_who_handled_a_proposal(store):
    uma = {"issuer": ISSUER, "subject": "u-9", "name": "Uma"}
    store.record_proposal("proposal_approve", 7, "water-garden", ALICE)
    store.record_proposal("proposal_reject", 8, "pdf-tools", uma)
    store.record_proposal("proposal_reject", 8, "pdf-tools", ALICE)
    store.record_proposal("proposal_reject", 9, "old-tool", uma)
    assert store.proposal_handlers([7, 8, 10]) == {(7, "water-garden"): "token alice", (8, "pdf-tools"): "token alice"}
    assert store.proposal_handlers([9]) == {(9, "old-tool"): "Uma"}
    assert store.proposal_handlers([]) == {}
    assert [(e["action"], e["target"]) for e in store.audit()][:2] == [
        ("proposal_reject", "proposal old-tool"), ("proposal_reject", "proposal pdf-tools")]
    with store.pool.connection() as c:
        c.execute("DELETE FROM people WHERE subject = 'u-9'")
    assert store.proposal_handlers([9]) == {(9, "old-tool"): "a removed person"}
    store.ensure_account_tables()  # once more on tables that have the column


def test_the_preview_of_a_proposal_finds_the_same_name_however_far_and_writes_nothing(store):
    from commonbook.search import results

    summary = "Extract line items and totals from PDF invoices."
    store.replace_repo("git.example/acme/tools", "a" * 40, [
        _row("skill", "skills/pdf-invoices", "pdf-invoices", summary),
        _row("skill", "skills/pdf-totals", "Pdf Totals", "Read the totals from PDF invoices."),
        _row("doc", "docs/holidays.md", " PDF-Invoices", "Holiday planning for the sales team.")])

    def found(own):
        return [(g["path"], g["same_name"]) for g in results.find_similar(store, "pdf-invoices", summary, 5, 0.4, own)]

    assert sorted(found(lambda hit: False)[:2]) == [("docs/holidays.md", True), ("skills/pdf-invoices", True)]
    assert found(lambda hit: hit["path"] == "skills/pdf-invoices") == [("docs/holidays.md", True), ("skills/pdf-totals", False)]
    with store.pool.connection() as c:
        assert c.execute("SELECT count(*) FROM searches").fetchone() == (0,)
        assert c.execute("SELECT count(*) FROM artifacts").fetchone() == (3,)


def test_a_withdrawal_and_a_restore_are_in_the_audit(store):
    uma = {"issuer": ISSUER, "subject": "u-9", "name": "Uma"}
    store.record_shared("shared_withdraw", "skill water-garden", uma)
    store.record_shared("shared_restore", "skill water-garden (version of commit 0123456789ab)", ALICE)
    assert [(e["action"], e["actor"], e["target"]) for e in store.audit()][:2] == [
        ("shared_restore", "token alice", "skill water-garden (version of commit 0123456789ab)"),
        ("shared_withdraw", "Uma", "skill water-garden")]
