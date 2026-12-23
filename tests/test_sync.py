# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sync loop with the indexer and the database stubbed out: no network, no Postgres, no model."""
import argparse
import json
import signal
import threading

import pytest

from commonbook import sync
from commonbook.indexer.run import Scope


SHARED = "git.example/acme/shared"


class FakeStore:
    instances: list["FakeStore"] = []
    fail_ensure: BaseException | None = None
    sync_failed: list[str] = []
    loaded: dict = {}
    gone: dict = {}

    def __init__(self):
        self.calls: list[str] = []
        FakeStore.instances.append(self)

    def ensure(self):
        self.calls.append("ensure")
        if FakeStore.fail_ensure:
            raise FakeStore.fail_ensure

    def loaded_versions(self):
        return dict(FakeStore.loaded)

    def keep_only(self, scope):
        self.calls.append("keep_only")
        self.scope = scope
        return FakeStore.gone

    def sync(self, out):
        self.calls.append("sync")
        return {"loaded": 1, "unchanged": 2, "dropped": 0, "artifacts": 5, "failed": list(FakeStore.sync_failed)}

    def prune(self):
        self.calls.append("prune")
        return {"searches_pruned": 3, "signals_pruned": None, "failed": ["signal retention: OperationalError: gone"]}

    def close(self):
        self.calls.append("close")


@pytest.fixture(autouse=True)
def stubs(monkeypatch):
    FakeStore.instances = []
    FakeStore.fail_ensure = None
    FakeStore.sync_failed = []
    FakeStore.loaded = {}
    FakeStore.gone = {"dropped": 0, "items": 0, "refused": []}
    monkeypatch.setattr(sync, "Store", FakeStore)
    monkeypatch.setattr(sync, "read_config", lambda config: ({}, Scope(SHARED)))
    monkeypatch.setattr(sync, "run_indexer", lambda config, cache, out: {"repos": 3, "indexed": 1, "unchanged": 2, "failed": [], "kinds": {"skill": 5}, "seconds": 0.1})


def lines(capsys):
    return [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.strip()]


def args(**kw):
    base = dict(config="repos.yaml", cache="c", out="o", interval=900.0, once=False)
    return argparse.Namespace(**{**base, **kw})


def test_once_runs_one_cycle_and_does_not_sleep(capsys):
    slept = []
    code = sync.serve(args(once=True), threading.Event(), sleep=slept.append)
    assert code == 0 and slept == []
    (rec,) = lines(capsys)
    assert rec["event"] == "cycle" and rec["ok"] is True
    assert rec["index"]["indexed"] == 1 and rec["db"]["artifacts"] == 5
    assert [s.calls for s in FakeStore.instances] == [["ensure", "keep_only", "close"], ["ensure", "sync", "close"]]


def test_what_the_settings_do_not_allow_goes_before_the_forge_is_asked(capsys, monkeypatch):
    monkeypatch.setattr(sync, "run_indexer", lambda *a: (_ for _ in ()).throw(RuntimeError("forge unreachable")))
    FakeStore.loaded = {"git.example/acme/tools": ("a", 7)}  # without the shared one: its name can be a typing mistake
    assert sync.serve(args(once=True), threading.Event()) == 1
    assert FakeStore.instances[0].calls == ["ensure", "keep_only", "close"] and FakeStore.instances[0].scope is None
    assert [r["event"] for r in lines(capsys)] == ["cycle"]
    FakeStore.loaded = {"git.example/Acme/Shared": ("a", 7)}
    FakeStore.gone = {"dropped": 1, "items": 2, "refused": []}
    sync.serve(args(once=True), threading.Event())
    assert FakeStore.instances[2].scope == Scope(SHARED)
    assert [(r["event"], r.get("items")) for r in lines(capsys)] == [("removed", 2), ("cycle", None)]


def test_a_wrong_setting_changes_nothing_in_the_database(capsys, monkeypatch):
    monkeypatch.setattr(sync, "read_config", lambda config: (_ for _ in ()).throw(ValueError("COMMONBOOK_SHARE_URL is not set")))
    assert sync.serve(args(once=True), threading.Event()) == 1
    assert [s.calls for s in FakeStore.instances] == [["prune", "close"]]
    assert "COMMONBOOK_SHARE_URL is not set" in lines(capsys)[0]["error"]


def test_failed_cycle_is_logged_and_the_loop_keeps_going(capsys, monkeypatch):
    runs = []

    def flaky(config, cache, out):
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("forge unreachable")
        return {"repos": 0, "indexed": 0, "unchanged": 0, "failed": [], "kinds": {}}

    monkeypatch.setattr(sync, "run_indexer", flaky)
    stop = threading.Event()
    slept = []

    def fake_sleep(s):
        slept.append(s)
        if len(slept) == 2:
            stop.set()

    assert sync.serve(args(), stop, sleep=fake_sleep) == 0
    recs = lines(capsys)
    assert [r["ok"] for r in recs] == [False, True]
    assert "forge unreachable" in recs[0]["error"]
    assert len(runs) == 2


def test_a_failed_cycle_still_deletes_old_searches(capsys, monkeypatch):
    """The retention is a promise in days; a forge that stays unreachable, or a load that fails, must not stretch it."""
    monkeypatch.setattr(sync, "run_indexer", lambda *a: (_ for _ in ()).throw(RuntimeError("forge unreachable")))
    assert sync.serve(args(once=True), threading.Event()) == 1
    assert [s.calls for s in FakeStore.instances] == [["ensure", "keep_only", "close"], ["prune", "close"]]
    (rec,) = lines(capsys)
    assert rec["ok"] is False and rec["db"] == {"searches_pruned": 3, "signals_pruned": None,
                                                "failed": ["signal retention: OperationalError: gone"]}

    monkeypatch.setattr(sync, "run_indexer", lambda *a: {})
    FakeStore.fail_ensure = SystemExit("database was built with another model")
    assert sync.serve(args(once=True), threading.Event()) == 1
    assert FakeStore.instances[-1].calls == ["prune", "close"]


def test_a_failed_cycle_without_a_database_says_the_search_log_was_not_pruned(capsys, monkeypatch):
    monkeypatch.setenv("PGPASSWORD", "hunter2-hunter2")

    def down():
        raise RuntimeError("no database for hunter2-hunter2")

    monkeypatch.setattr(sync, "Store", down)
    assert sync.serve(args(once=True), threading.Event()) == 1
    (rec,) = lines(capsys)
    assert rec["db"]["searches_pruned"] is None and "search log retention: RuntimeError" in rec["db"]["failed"][0]
    assert "hunter2" not in json.dumps(rec)


def test_interval_is_respected(capsys):
    stop = threading.Event()
    slept = []

    def fake_sleep(s):
        slept.append(s)
        if len(slept) == 3:
            stop.set()

    sync.serve(args(interval=42.5), stop, sleep=fake_sleep)
    assert slept == [42.5, 42.5, 42.5]
    assert len(lines(capsys)) == 3  # one cycle before every sleep


def test_stop_set_before_start_runs_nothing(capsys):
    stop = threading.Event()
    stop.set()
    assert sync.serve(args(), stop, sleep=lambda s: None) == 0
    assert lines(capsys) == []


def test_once_exits_1_when_the_cycle_failed(capsys, monkeypatch):
    monkeypatch.setattr(sync, "run_indexer", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert sync.serve(args(once=True), threading.Event(), sleep=lambda s: None) == 1
    assert lines(capsys)[0]["ok"] is False


def test_database_refusing_the_model_does_not_kill_the_loop(capsys):
    FakeStore.fail_ensure = SystemExit("database was built with another model")
    assert sync.serve(args(once=True), threading.Event()) == 1
    (rec,) = lines(capsys)
    assert rec["ok"] is False and "another model" in rec["error"]
    assert FakeStore.instances[0].calls[-1] == "close"  # the pool is closed even then


def test_tokens_never_reach_the_log(capsys, monkeypatch):
    monkeypatch.setenv("GITEA_TOKEN", "s3cr3t-token-value")
    monkeypatch.setenv("PGPASSWORD", "hunter2-hunter2")

    def boom(config, cache, out):
        raise RuntimeError("git clone failed: auth with s3cr3t-token-value rejected")

    monkeypatch.setattr(sync, "run_indexer", boom)
    sync.serve(args(once=True), threading.Event())
    monkeypatch.setattr(sync, "run_indexer", lambda *a: {"failed": ["org/x: bad credentials hunter2-hunter2"], "kinds": {}})
    sync.serve(args(once=True), threading.Event())
    out = capsys.readouterr().out
    assert "s3cr3t-token-value" not in out and "hunter2-hunter2" not in out
    assert out.count("[redacted]") == 2


def test_custom_token_env_dsn_password_and_load_failures_are_redacted(capsys, monkeypatch, tmp_path):
    cfg = tmp_path / "repos.yaml"
    cfg.write_text("sources:\n  - type: gitea\n    url: https://git.example\n    owner: x\n    token_env: FORGE_CRED_A\n")
    monkeypatch.setenv("FORGE_CRED_A", "forge-cred-value")  # a name without TOKEN in it: only the config says so
    monkeypatch.setenv("COMMONBOOK_DSN", "host=db user=cb password=db-pass-value")
    monkeypatch.setattr(sync, "run_indexer", lambda *a: {"failed": ["org/x: rejected forge-cred-value"], "kinds": {}})
    FakeStore.sync_failed = ["org/y: could not connect with db-pass-value"]
    assert sync.serve(args(once=True, config=cfg), threading.Event()) == 0
    (rec,) = lines(capsys)
    assert rec["index"]["failed"] == ["org/x: rejected [redacted]"]
    assert rec["db"]["failed"] == ["org/y: could not connect with [redacted]"]

    def boom(*a):
        raise RuntimeError("forge-cred-value and db-pass-value")

    monkeypatch.setattr(sync, "run_indexer", boom)
    sync.serve(args(once=True, config=cfg), threading.Event())
    out = capsys.readouterr().out
    assert "forge-cred-value" not in out and "db-pass-value" not in out


def test_main_parses_options_and_restores_signal_handlers(capsys, monkeypatch):
    before = signal.getsignal(signal.SIGTERM)
    seen = {}

    def fake_serve(a, stop, sleep=None):
        seen["a"] = a
        assert signal.getsignal(signal.SIGTERM) is not before  # ours is installed while serving
        signal.raise_signal(signal.SIGTERM)  # SIGTERM only sets the stop flag
        seen["stopped"] = stop.is_set()
        return 0

    monkeypatch.setattr(sync, "serve", fake_serve)
    assert sync.main(["--once", "--interval", "5", "-c", "x.yaml"]) == 0
    assert seen["a"].once and seen["a"].interval == 5 and str(seen["a"].config) == "x.yaml"
    assert seen["stopped"] is True
    assert signal.getsignal(signal.SIGTERM) is before
    events = [r["event"] for r in lines(capsys)]
    assert events == ["start", "stop"]


def test_main_rejects_a_zero_interval():
    with pytest.raises(SystemExit) as e:
        sync.main(["--interval", "0"])
    assert e.value.code == 2
