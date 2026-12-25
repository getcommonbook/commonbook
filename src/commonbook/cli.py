# SPDX-License-Identifier: AGPL-3.0-or-later
"""Command-line entry points: commonbook-load (index output -> database), commonbook-search, commonbook-eval and
commonbook-report."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .db.store import KINDS, Store
from .search import results


def load(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="commonbook-load", description="Load the indexer output into Postgres.")
    ap.add_argument("--index", type=Path, default=Path(".commonbook/index"))
    ap.add_argument("--force", action="store_true", help="reload every repository")
    a = ap.parse_args(argv)
    t0 = time.time()
    st = Store()
    try:
        st.ensure()
        stats = st.sync(a.index, a.force)
    finally:
        st.close()
    stats["seconds"] = round(time.time() - t0, 1)
    print(json.dumps(stats))
    return 0


def search(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="commonbook-search", description="Find existing work before you build it.")
    ap.add_argument("query")
    ap.add_argument("-k", type=int, default=5)
    ap.add_argument("--kind", action="append", choices=KINDS)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    st = Store()
    try:
        t0 = time.time()
        hits = results.find(st, a.query, a.k, a.kind)
        ms = round((time.time() - t0) * 1000)
    finally:
        st.close()
    if a.json:
        print(json.dumps({"ms": ms, "hits": hits}, ensure_ascii=False, indent=1))
        return 0
    for i, h in enumerate(hits, 1):
        owners = ", ".join(h["owners"]) + (" (repo owner)" if h["owner_source"] == "repo" else "")
        print(f"{i}. [{h['kind']}] {h['name']}  ({h['repo']}/{h['path']})")
        if h["summary"]:
            print(f"   {h['summary'][:160]}")
        print(f"   owner: {owners} · commit {h['commit_sha'][:7]} · {h['last_commit'] or '?'}")
    print(f"({ms} ms)", file=sys.stderr)
    return 0


GOLD_ENV = "COMMONBOOK_EVAL_GOLD"


def eval_(argv: list[str] | None = None) -> int:
    import os

    from . import evals

    ap = argparse.ArgumentParser(prog="commonbook-eval",
                                 description="Score search against a gold set of tasks (see evals/retrieval/README.md).")
    ap.add_argument("--gold", type=Path, default=os.environ.get(GOLD_ENV),
                    help=f"gold set TSV (default ${GOLD_ENV})")
    ap.add_argument("--record", action="store_true", help="store the run in eval_runs (what /metrics shows)")
    ap.add_argument("--json", action="store_true", help="print the whole report as JSON")
    ap.add_argument("--min-sim", type=float, default=evals.MIN_SIM, help="the hook's threshold (default 0.40)")
    ap.add_argument("--min-recall5", type=float, help="exit 1 when recall@5 is below this: a gate before a deploy")
    a = ap.parse_args(argv)
    if not a.gold:
        ap.error(f"--gold or ${GOLD_ENV} is required")
    st = Store()
    try:
        report = evals.run(st, a.gold, a.min_sim)
        if a.record:
            report["run_id"] = st.record_eval(report)
    finally:
        st.close()
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print(f"recall@1 {report['recall_at_1']:.2f}  recall@5 {report['recall_at_5']:.2f}  "
              f"MRR@5 {report['mrr_at_5']:.2f}  shown by hook {report['shown_by_hook']:.2f}  "
              f"false alarms {report['false_alarms']}/{report['negatives']}  (gold {report['gold_sha']}, "
              f"{report['positives']} tasks)")
        for m in report["misses"]:
            print(f"  miss   {m['id']}: {m['intent']}  (top: {m['top']})")
        for h in report["hidden_by_hook"]:
            print(f"  hidden {h['id']}: rank {h['rank']}, sim {h['sim']:.2f}: {h['intent']}")
        for h in report["held_by_gate"]:
            print(f"  held   {h['id']}: {h['reason']}: {h['intent']}")
        for f in report["false_alarm_list"]:
            print(f"  alarm  {f['id']}: sim {f['sim']:.2f}: {f['intent']}")
    if a.min_recall5 is not None and report["recall_at_5"] < a.min_recall5:
        print(f"FAIL: recall@5 {report['recall_at_5']:.2f} < {a.min_recall5:.2f}", file=sys.stderr)
        return 1
    return 0


def format_report(report: dict) -> str:
    """The reuse report as plain text: shown, used and used/shown per agent and in total, then the most used hits, on
    how many prompts the hint gate held something back, and the shared items agents fetched or started."""
    def ratio(value: float | None) -> str:
        return "-" if value is None else f"{value:.2f}"

    lines = [f"Hook hits, last {report['days']} days (shown: put in an agent's context; used: the agent then read, ran "
             "or called it, whatever the reason)", f"{'agent':<24} {'shown':>7} {'used':>7} {'used/shown':>11}"]
    for row in report["agents"]:
        lines.append(f"{row['agent']:<24} {row['shown']:>7} {row['used']:>7} {ratio(row['ratio']):>11}")
    total = report["total"]
    lines.append(f"{'total':<24} {total['shown']:>7} {total['used']:>7} {ratio(total['ratio']):>11}")
    if report["top_used"]:
        lines.append("Most used:")
        for row in report["top_used"]:
            lines.append(f"  {row['used']:>4} used / {row['shown']:>4} shown  [{row['kind']}] {row['repo']}/{row['path']}")
    else:
        lines.append("Most used: none in this period")
    if report["held"]:
        lines.append("Held back by the server, prompts per reason:")
        lines += [f"  {row['prompts']:>4} {row['reason']}" for row in report["held"]]
    if report["fetched"]:
        lines.append("Fetched with get_skill or get_mcp:")
        lines += [f"  {row['fetches']:>4} by {row['agents']} agent{'s'[: row['agents'] != 1]}  [{row['kind']}] {row['name']}"
                  for row in report["fetched"]]
    if report["started"]:
        lines.append("Started, installed copies of shared skills:")
        lines += [f"  {row['starts']:>4} by {row['agents']} agent{'s'[: row['agents'] != 1]}  [{row['kind']}] {row['name']}"
                  for row in report["started"]]
    return "\n".join(lines)


def report(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="commonbook-report",
                                 description="Did agents use what the hook showed them? Hits shown and used per agent.")
    ap.add_argument("--days", type=int, default=7, help="look back this many days (default 7)")
    ap.add_argument("--top", type=int, default=10, help="list this many most used hits (default 10)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.days < 1 or a.top < 1:
        ap.error("--days and --top must be 1 or more")
    st = Store()
    try:
        data = st.hint_report(a.days, a.top)
    finally:
        st.close()
    print(json.dumps(data, ensure_ascii=False, indent=1) if a.json else format_report(data))
    return 0
