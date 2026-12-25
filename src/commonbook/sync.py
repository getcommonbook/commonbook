# SPDX-License-Identifier: AGPL-3.0-or-later
"""commonbook-sync: keep the database current. Index the forges, load the result, wait, repeat.

One cycle = take out of the database what the settings no longer allow (Store.keep_only), then commonbook-index
(incremental on the head commit) followed by commonbook-load. Each cycle
logs one JSON line on stdout. With a gold set (--gold or $COMMONBOOK_EVAL_GOLD) the retrieval eval runs after
a cycle that changed the index, when the gold set changed, or when the last run is a day old; it is stored in
eval_runs and logged as one line too. A failed eval never fails the cycle. A failed cycle is logged and retried after the interval, and
still deletes the searches and reuse signals that are past their retention; the process only
ends on SIGTERM/SIGINT (or after one cycle with --once). Tokens are read from the environment by the
indexer and never logged: error text is scrubbed first of every secret-looking environment value, the variables
the config names as token_env, and the password in COMMONBOOK_DSN. A repository that fails to index or load is
listed under "failed" and does not stop the others.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import yaml

from . import evals
from .db.store import Store
from .indexer.run import read_config, redact, token_envs
from .indexer.run import run as run_indexer

EVAL_MAX_AGE = 24 * 3600  # run the eval at least once a day, also when nothing changed
GOLD_ENV = "COMMONBOOK_EVAL_GOLD"


def _redact(text: str, config: Path | str | None = None) -> str:
    """Scrub secrets from text (indexer.run.redact), including the token_env variables the config names."""
    envs: list[str] = []
    if config is not None:
        try:
            envs = token_envs(yaml.safe_load(Path(config).read_text()) or {})
        except (OSError, yaml.YAMLError):  # an unreadable config is often the very error being logged
            envs = []
    return redact(text, envs)


def _log(event: dict) -> None:
    line = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **event}
    print(json.dumps(line, ensure_ascii=False, default=str), flush=True)


def cycle(config: Path, cache: Path, out: Path) -> dict:
    """Run the indexer, then bring the database in line with its output. Raises on failure. What the settings do not take
    leaves the database first: that needs no forge, and reading them all can take long or fail."""
    t0 = time.time()
    _, scope = read_config(config)
    store = Store()
    try:
        store.ensure()
        gone = store.keep_only(scope if scope.known(store.loaded_versions()) else None)
    finally:
        store.close()
    if any(gone.values()):
        _log({"event": "removed", **gone})
    index = run_indexer(config, cache, out)
    index["failed"] = [_redact(str(f), config) for f in index.get("failed", [])]
    store = Store()  # a fresh connection pool per cycle: a restarted database heals on the next one
    try:
        store.ensure()
        db = store.sync(out)  # one repository that fails to load is listed in db["failed"]; the others still load
    finally:
        store.close()
    if db.get("failed"):
        db["failed"] = [_redact(str(f), config) for f in db["failed"]]
    return {"index": index, "db": db, "seconds": round(time.time() - t0, 1)}


def prune(config: Path) -> dict:
    """Delete what is past its retention after a cycle that failed: Store.sync() does it, and never got there. The
    days COMMONBOOK_SEARCH_RETENTION_DAYS promises count also while a forge or a load keeps failing. Never raises."""
    try:
        store = Store()
        try:
            db = store.prune()
        finally:
            store.close()
    except Exception as e:
        db = {"searches_pruned": None, "signals_pruned": None, "counts_pruned": None,
              "failed": [f"search log retention: {type(e).__name__}: {str(e)[:300]}"]}
    return {**db, "failed": [_redact(str(f), config) for f in db["failed"]]}


def _changed(stats: dict) -> bool:
    db = stats.get("db") or {}
    return bool(db.get("loaded") or db.get("dropped"))


def evaluate(gold: Path, changed: bool, now: float | None = None, store_factory: Callable[[], Store] = Store) -> dict | None:
    """Run and record the eval when it is due. Returns the log line, or None when it was not due."""
    now = time.time() if now is None else now
    sha = evals.gold_sha(Path(gold).read_text(encoding="utf-8"))
    store = store_factory()
    try:
        last = store.last_eval()
        if not changed and last and last["gold_sha"] == sha and now - last["at"] < EVAL_MAX_AGE:
            return None
        report = evals.run(store, gold)
        run_id = store.record_eval(report)
    finally:
        store.close()
    return {"event": "eval", "ok": True, "run": run_id, "gold_sha": report["gold_sha"],
            **{m: report[m] for m in evals.METRICS},
            "misses": [m["id"] for m in report["misses"]]}


def serve(a: argparse.Namespace, stop: threading.Event, sleep: Callable[[float], object] | None = None) -> int:
    """The loop. `sleep` is injectable for tests; the default wakes up early when `stop` is set."""
    sleep = sleep or stop.wait
    failed = False
    while not stop.is_set():
        try:
            stats = cycle(a.config, a.cache, a.out)
            failed = False
            _log({"event": "cycle", "ok": True, **stats})
            if getattr(a, "gold", None):
                try:
                    line = evaluate(a.gold, _changed(stats))
                    if line:
                        _log(line)
                except Exception as e:  # the eval is a check on the index, never a reason to fail the sync
                    _log({"event": "eval", "ok": False, "error": _redact(f"{type(e).__name__}: {e}", a.config)[:500]})
        except (Exception, SystemExit) as e:  # SystemExit: Store.ensure() refuses a database built with another model
            failed = True
            _log({"event": "cycle", "ok": False, "error": _redact(f"{type(e).__name__}: {e}", a.config)[:500],
                  "db": prune(a.config)})
        if a.once:
            break
        sleep(a.interval)
    return 1 if (a.once and failed) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="commonbook-sync", description="Index your forges and load the result into Postgres, repeatedly.")
    ap.add_argument("-c", "--config", type=Path, default=Path("repos.yaml"))
    ap.add_argument("--cache", type=Path, default=Path(".commonbook/repos"))
    ap.add_argument("--out", type=Path, default=Path(".commonbook/index"))
    ap.add_argument("--interval", type=float, default=900, help="seconds between cycles (default 900)")
    ap.add_argument("--once", action="store_true", help="run one cycle and exit (status 1 if it failed)")
    ap.add_argument("--gold", type=Path, default=os.environ.get(GOLD_ENV) or None,
                    help=f"gold set for the retrieval eval after each change (default ${GOLD_ENV}; none: no eval)")
    a = ap.parse_args(argv)
    if a.interval <= 0:
        ap.error("--interval must be greater than 0")

    stop = threading.Event()
    # A signal during a cycle lets that cycle finish (loading is transactional per repository); during the wait it ends at once.
    previous = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        _log({"event": "start", "interval": a.interval, "once": a.once, "config": str(a.config)})
        code = serve(a, stop)
        _log({"event": "stop"})
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return code


if __name__ == "__main__":
    sys.exit(main())
