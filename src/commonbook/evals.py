# SPDX-License-Identifier: AGPL-3.0-or-later
"""Retrieval eval: does Commonbook surface the right artifact for a task?

A gold set is a TSV file: id, intent, expected. Expected is a |-separated list of "repo:path-prefix" (repo is the
last part of the repo URL); any match counts, also on a copy of the artifact in another repository. An empty
expected means the intent has nothing to find: any hit the hook shows is then a false alarm. Lines starting with #
are comments.

Every task is searched twice: once through results.find_above(), the path of find_existing, with its floor and default
number of results (recall, MRR), and once through results.find_hint(), the path of the hook with its hint gate (shown by
hook, false alarms). A task that the gate held something back of is listed with the reason.
Nothing is written to the searches log.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from .search import results

K = 5  # find_existing's default number of results
HOOK_K = 3  # the hook's HINT_K: how many results it asks for
MIN_SIM = 0.40  # the hook's default COMMONBOOK_HINT_MIN_SIM: below it the agent does not see the hit
Hits = dict[str, list[dict]]  # per gold id
METRICS = ("recall_at_1", "recall_at_5", "mrr_at_5", "shown_by_hook", "false_alarms")


def read_gold(text: str) -> list[tuple[str, str, list[str]]]:
    out, seen = [], set()
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
            raise ValueError(f"gold line {n}: need id<TAB>intent[<TAB>expected]")
        qid = parts[0].strip()
        if qid in seen:
            raise ValueError(f"gold line {n}: duplicate id {qid}")
        seen.add(qid)
        expected = [e.strip() for e in (parts[2] if len(parts) > 2 else "").split("|") if e.strip()]
        out.append((qid, parts[1].strip(), expected))
    if not any(e for _, _, e in out):
        raise ValueError("gold set has no intent with an expected artifact")
    return out


def gold_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _short(repo: str | None) -> str:
    return (repo or "").rstrip("/").rsplit("/", 1)[-1]


def query(store, gold: list[tuple[str, str, list[str]]], find_floor: float,
          hook_floor: float) -> tuple[Hits, Hits, dict[str, str]]:
    """What an agent gets for each gold id: from find_existing (its default of K results), and from the hook (HOOK_K
    results), with the hint gate as the environment sets it. Per hit: repo, path, similarity and the copies merged into
    it. Last, per gold id, why the gate held something back."""
    def short(groups: list[dict]) -> list[dict]:
        return [{"repo": _short(g.get("repo")), "path": g.get("path"), "sim": g.get("sim"),
                 "also": [f"{_short(a.get('repo'))}:{a.get('path')}" for a in g.get("also_in") or []]} for g in groups]

    gate, prefixes = results.gate_on(), results.agent_prefixes()
    found, shown, held = {}, {}, {}
    for qid, intent, _ in gold:
        found[qid] = short(results.find_above(store, intent, K, find_floor)[0])
        groups, reason, _ = results.find_hint(store, intent, HOOK_K, hook_floor, gate=gate, prefixes=prefixes)
        shown[qid] = short(groups)
        if reason:
            held[qid] = reason
    return found, shown, held


def _matches(hit: dict, expected: list[str]) -> bool:
    keys = [f"{hit.get('repo')}:{hit.get('path')}", *hit.get("also", [])]
    return any(key.startswith(e) for key in keys for e in expected)


def score(gold: list[tuple[str, str, list[str]]], found: Hits, shown: Hits) -> dict:
    """Recall@1/@5 and MRR@5 over what find_existing returned (`found`), the share of tasks and the false alarms over
    what the hook showed (`shown`), plus the cases."""
    pos = [g for g in gold if g[2]]
    neg = [g for g in gold if not g[2]]
    at1 = at5 = by_hook = 0
    mrr = 0.0
    misses, hidden, alarms = [], [], []
    for qid, intent, exp in pos:
        hits = found.get(qid, [])
        in_hook = any(_matches(h, exp) for h in shown.get(qid, []))
        by_hook += in_hook
        rank = next((n for n, h in enumerate(hits, 1) if _matches(h, exp)), None)
        if rank is None:
            top = hits[0] if hits else {}
            misses.append({"id": qid, "intent": intent, "top": f"{top.get('repo')}:{top.get('path')}" if top else None})
            continue
        at5 += 1
        at1 += rank == 1
        mrr += 1 / rank
        if not in_hook:
            hidden.append({"id": qid, "intent": intent, "rank": rank, "sim": hits[rank - 1].get("sim") or 0.0})
    for qid, intent, _ in neg:
        if shown.get(qid):
            alarms.append({"id": qid, "intent": intent, "sim": max(h.get("sim") or 0.0 for h in shown[qid])})
    n = len(pos)
    return {
        "positives": n, "negatives": len(neg),
        "recall_at_1": round(at1 / n, 4), "recall_at_5": round(at5 / n, 4), "mrr_at_5": round(mrr / n, 4),
        "shown_by_hook": round(by_hook / n, 4), "false_alarms": len(alarms),
        "misses": misses, "hidden_by_hook": hidden, "false_alarm_list": alarms,
    }


def run(store, path: Path, min_sim: float = MIN_SIM) -> dict:
    """Read the gold set, search it and score it; `min_sim` is the hook's floor, find_existing's comes from
    COMMONBOOK_FIND_MIN_SIM as in the server. The report carries the gold set's hash."""
    text = Path(path).read_text(encoding="utf-8")
    gold = read_gold(text)
    found, shown, held = query(store, gold, results.find_min_sim(), min_sim)
    report = score(gold, found, shown)
    # Only tasks with something to find: there the gate can be wrong.
    report["held_by_gate"] = [{"id": q, "intent": i, "reason": held[q]} for q, i, expected in gold if expected and q in held]
    report["gold_sha"] = gold_sha(text)
    return report
