# SPDX-License-Identifier: AGPL-3.0-or-later
"""The retrieval eval: gold parsing, scoring, the shared search path, the CLI gate and when the sync runs it."""
from types import SimpleNamespace

import pytest

from commonbook import cli, evals, sync
from commonbook.search import results

GOLD = """# id\tintent\texpected
r1\treboot check\ttools:scripts/reboot-check/
r2\twho depends on a container\ttools:scripts/impact/|ops:scripts/impact
r3\tsend a message to an agent\tdocs:skills/agent-ask/talk.sh
n1\tyes go ahead\t
"""


def hit(repo, path, sim, also=()):
    return {"repo": repo, "path": path, "sim": sim, "also": list(also)}


def test_read_gold_parses_expected_lists_and_negatives():
    gold = evals.read_gold(GOLD)
    assert [g[0] for g in gold] == ["r1", "r2", "r3", "n1"]
    assert gold[1][2] == ["tools:scripts/impact/", "ops:scripts/impact"]
    assert gold[3][2] == []


@pytest.mark.parametrize("text", ["r1\n", "r1\tx\nr1\ty\tz\n", "n1\tnothing\t\n"])
def test_read_gold_rejects_bad_sets(text):
    with pytest.raises(ValueError):
        evals.read_gold(text)


def test_score_counts_rank_threshold_copies_and_false_alarms():
    gold = evals.read_gold(GOLD)
    hits = {
        "r1": [hit("tools", "scripts/reboot-check/reboot-check.ts", 0.66)],                 # rank 1, shown
        "r2": [hit("ops", "x", 0.5), hit("y", "z", 0.4), hit("tools", "scripts/impact/impact.ts", 0.33)],  # rank 3, hidden
        "r3": [hit("other", "a", 0.7, also=["docs:skills/agent-ask/talk.sh"])],   # a copy counts, rank 1
        "n1": [hit("docs", "skills/notes", 0.49)],                                    # false alarm
    }
    r = evals.score(gold, hits)
    assert r["positives"] == 3 and r["negatives"] == 1
    assert r["recall_at_1"] == round(2 / 3, 4) and r["recall_at_5"] == 1.0
    assert r["mrr_at_5"] == round((1 + 1 / 3 + 1) / 3, 4)
    assert r["shown_by_hook"] == round(2 / 3, 4)
    assert r["below_threshold"] == [{"id": "r2", "intent": "who depends on a container", "rank": 3, "sim": 0.33}]
    assert r["false_alarms"] == 1 and r["false_alarm_list"][0]["id"] == "n1"


def test_score_reports_a_miss_with_the_top_hit():
    gold = evals.read_gold("r1\treboot\ttools:scripts/reboot-check/\n")
    r = evals.score(gold, {"r1": [hit("ops", "scripts/ensure.sh", 0.6)]})
    assert r["recall_at_5"] == 0.0 and r["misses"] == [{"id": "r1", "intent": "reboot", "top": "ops:scripts/ensure.sh"}]


class FakeStore:
    def __init__(self, hits=(), last=None):
        self.hits, self.last, self.calls, self.recorded, self.closed = list(hits), last, [], [], False

    def search(self, q, k=5, kinds=None):
        self.calls.append((q, k, kinds))
        return list(self.hits)

    def last_eval(self):
        return self.last

    def record_eval(self, report):
        self.recorded.append(report)
        return 7

    def close(self):
        self.closed = True


COPY_HITS = [
    {"kind": "skill", "name": "charger", "summary": "Manage the charger", "repo": "code/b/charging", "path": "skills/charger", "sim": 0.43},
    {"kind": "skill", "name": "charger", "summary": "Manage the charger", "repo": "code/b/charging", "path": "skills/charger/charger", "sim": 0.43},
    {"kind": "tool", "name": "x.py", "summary": "x", "repo": "code/b/ops", "path": "x.py", "sim": 0.2},
]


def test_query_uses_the_agents_search_path_and_merges_copies():
    st = FakeStore(COPY_HITS)
    out = evals.query(st, [("q", "charging plan", ["charging:skills/charger"])])
    assert st.calls == [("charging plan", evals.K * results.OVERFETCH, None)]
    assert out["q"][0] == {"repo": "charging", "path": "skills/charger", "sim": 0.43, "also": ["charging:skills/charger/charger"]}
    assert len(out["q"]) == 2


def test_run_adds_the_gold_hash(tmp_path):
    p = tmp_path / "gold.tsv"
    p.write_text("q\tcharging plan\tcharging:skills/charger\n", encoding="utf-8")
    r = evals.run(FakeStore(COPY_HITS), p)
    assert r["recall_at_1"] == 1.0 and r["gold_sha"] == evals.gold_sha(p.read_text(encoding="utf-8"))


def test_cli_gate_fails_below_min_recall(tmp_path, monkeypatch, capsys):
    p = tmp_path / "gold.tsv"
    p.write_text("q\tcharging plan\tother:nothing\n", encoding="utf-8")
    st = FakeStore(COPY_HITS)
    monkeypatch.setattr(cli, "Store", lambda: st)
    assert cli.eval_(["--gold", str(p), "--min-recall5", "0.5"]) == 1
    assert "FAIL" in capsys.readouterr().err and st.closed and st.recorded == []
    assert cli.eval_(["--gold", str(p), "--record"]) == 0
    assert len(st.recorded) == 1


# ---------- when the sync runs the eval ----------
def _gold(tmp_path):
    p = tmp_path / "gold.tsv"
    p.write_text("q\tcharging plan\tcharging:skills/charger\n", encoding="utf-8")
    return p, evals.gold_sha(p.read_text(encoding="utf-8"))


def test_sync_eval_runs_after_a_change(tmp_path):
    p, sha = _gold(tmp_path)
    st = FakeStore(COPY_HITS, last={"at": 1000.0, "gold_sha": sha})
    line = sync.evaluate(p, changed=True, now=1001.0, store_factory=lambda: st)
    assert line["event"] == "eval" and line["run"] == 7 and line["recall_at_5"] == 1.0 and st.closed


def test_sync_eval_skips_when_nothing_is_due(tmp_path):
    p, sha = _gold(tmp_path)
    st = FakeStore(COPY_HITS, last={"at": 1000.0, "gold_sha": sha})
    assert sync.evaluate(p, changed=False, now=1000.0 + sync.EVAL_MAX_AGE - 1, store_factory=lambda: st) is None
    assert st.recorded == [] and st.closed


@pytest.mark.parametrize("last", [None, {"at": 1000.0, "gold_sha": "other"}, {"at": 0.0, "gold_sha": None}])
def test_sync_eval_runs_on_first_run_new_gold_or_a_day_old(tmp_path, last):
    p, sha = _gold(tmp_path)
    if last and last["gold_sha"] is None:
        last = {"at": 0.0, "gold_sha": sha}
    st = FakeStore(COPY_HITS, last=last)
    assert sync.evaluate(p, changed=False, now=float(sync.EVAL_MAX_AGE + 1), store_factory=lambda: st) is not None


def test_a_failing_eval_never_fails_the_cycle(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sync, "cycle", lambda *a: {"db": {"loaded": 1}})
    monkeypatch.setattr(sync, "evaluate", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db gone")))
    a = SimpleNamespace(config=None, cache=None, out=None, once=True, interval=1, gold=tmp_path / "g.tsv")
    assert sync.serve(a, stop=SimpleNamespace(is_set=lambda: False), sleep=lambda s: None) == 0
    out = capsys.readouterr().out
    assert '"event": "cycle", "ok": true' in out and '"event": "eval", "ok": false' in out


def test_the_shipped_example_gold_set_is_valid_and_fictional():
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "evals" / "retrieval" / "gold.tsv").read_text(encoding="utf-8")
    gold = evals.read_gold(text)
    assert sum(1 for g in gold if g[2]) >= 10 and sum(1 for g in gold if not g[2]) >= 3
    repos = {e.split(":", 1)[0] for g in gold for e in g[2]}
    assert repos <= {"platform-tools", "runbooks"}
