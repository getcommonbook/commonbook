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
        c.execute("DROP TABLE IF EXISTS search_totals, searches, events, artifact_terms, artifacts, repos, cb_meta CASCADE")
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
                                  "searches_pruned": 0}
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
