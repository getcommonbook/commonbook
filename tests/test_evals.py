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


def test_score_takes_recall_from_find_existing_and_the_rest_from_the_hook():
    gold = evals.read_gold(GOLD)
    reboot, impact = hit("tools", "scripts/reboot-check/reboot-check.ts", 0.66), hit("tools", "scripts/impact/impact.ts", 0.43)
    copy = hit("other", "a", 0.7, also=["docs:skills/agent-ask/talk.sh"])  # a copy counts
    notes = hit("docs", "skills/notes", 0.49)
    found = {"r1": [reboot], "r2": [hit("ops", "x", 0.5), hit("y", "z", 0.45), hit("y", "w", 0.44), impact], "r3": [],
             "n1": []}
    shown = {"r1": [reboot], "r2": [hit("ops", "x", 0.5), hit("y", "z", 0.45), hit("y", "w", 0.44)], "r3": [copy],
             "n1": [notes]}
    r = evals.score(gold, found, shown)
    assert r["positives"] == 3 and r["negatives"] == 1
    assert r["recall_at_1"] == round(1 / 3, 4) and r["recall_at_5"] == round(2 / 3, 4)
    assert r["mrr_at_5"] == round((1 + 1 / 4) / 3, 4)
    assert r["shown_by_hook"] == round(2 / 3, 4)  # r1 and r3
    assert r["hidden_by_hook"] == [{"id": "r2", "intent": "who depends on a container", "rank": 4, "sim": 0.43}]
    assert [m["id"] for m in r["misses"]] == ["r3"]
    assert r["false_alarms"] == 1 and r["false_alarm_list"] == [{"id": "n1", "intent": "yes go ahead", "sim": 0.49}]


def test_score_reports_a_miss_with_the_top_hit():
    gold = evals.read_gold("r1\treboot\ttools:scripts/reboot-check/\n")
    r = evals.score(gold, {"r1": [hit("ops", "scripts/ensure.sh", 0.6)]}, {})
    assert r["recall_at_5"] == 0.0 and r["misses"] == [{"id": "r1", "intent": "reboot", "top": "ops:scripts/ensure.sh"}]


class FakeStore:
    def __init__(self, hits=(), last=None):
        self.hits, self.last, self.calls, self.recorded, self.closed = list(hits), last, [], [], False

    def search(self, q, k=5, kinds=None, min_sim=0.0, names=(), aside=()):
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


def test_query_merges_copies_and_drops_what_the_agent_does_not_get():
    st = FakeStore(COPY_HITS)
    found, shown, held = evals.query(st, [("q", "charging plan", ["charging:skills/charger"])], 0.0, 0.40)
    assert st.calls == [("charging plan", evals.K, None), ("charging plan", evals.HOOK_K, None)]
    first = {"repo": "charging", "path": "skills/charger", "sim": 0.43, "also": ["charging:skills/charger/charger"]}
    assert found["q"] == [first, {"repo": "ops", "path": "x.py", "sim": 0.2, "also": []}] and shown["q"] == [first]
    assert held == {}


def _tools(*sims):
    return [{"kind": "tool", "name": f"t{i}", "summary": f"s{i}", "repo": "code/b/ops", "path": f"t{i}", "sim": sim}
            for i, sim in enumerate(sims)]


@pytest.mark.parametrize("expected, sims, find_floor, recall, shown", [
    ("t0", (0.35,), None, 0.0, 0.0),  # below find_existing's default floor: the agent never sees it
    ("t0", (0.35,), "0.3", 1.0, 0.0),
    ("t3", (0.6, 0.6, 0.6, 0.6), None, 1.0, 0.0),  # fourth: find_existing shows five, the hook three
    ("t2", (0.6, 0.6, 0.6, 0.6), None, 1.0, 1.0),
    ("t0", (0.45,), "0.5", 0.0, 1.0),  # the two floors are separate settings
])
def test_each_number_follows_the_path_it_is_named_after(tmp_path, monkeypatch, expected, sims, find_floor, recall, shown):
    monkeypatch.delenv(results.FIND_MIN_SIM_ENV, raising=False)
    if find_floor:
        monkeypatch.setenv(results.FIND_MIN_SIM_ENV, find_floor)
    p = tmp_path / "gold.tsv"
    p.write_text(f"q\tdo a thing\tops:{expected}\n", encoding="utf-8")
    r = evals.run(FakeStore(_tools(*sims)), p)
    assert (r["recall_at_5"], r["shown_by_hook"]) == (recall, shown)


def test_the_hook_side_goes_through_the_hint_gate(tmp_path, monkeypatch):
    p = tmp_path / "gold.tsv"
    p.write_text("q\tyes, clean up the volumes\tops:t0\nn\tyes, carry out the plan\t\n", encoding="utf-8")
    r = evals.run(FakeStore(_tools(0.6)), p)
    assert (r["recall_at_5"], r["shown_by_hook"], r["false_alarms"]) == (1.0, 0.0, 0)
    assert r["held_by_gate"] == [{"id": "q", "intent": "yes, clean up the volumes", "reason": "go_ahead"}]
    monkeypatch.setenv(results.GATE_ENV, "0")
    r = evals.run(FakeStore(_tools(0.6)), p)
    assert (r["shown_by_hook"], r["false_alarms"], r["held_by_gate"]) == (1.0, 1, [])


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
