# SPDX-License-Identifier: AGPL-3.0-or-later
"""Retrieval eval: does Commonbook surface the right artifact for a task?

A gold set is a TSV file: id, intent, expected. Expected is a |-separated list of "repo:path-prefix" (repo is the
last part of the repo URL); any match counts, also on a copy of the artifact in another repository. An empty
expected means the intent has nothing to find: a hit at or above the hook's similarity threshold is then a false
alarm. Lines starting with # are comments.

The search goes through results.find(), the same path as find_existing and the hook, and nothing is written to
the searches log.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from .search import results

K = 5
MIN_SIM = 0.40  # the hook's default COMMONBOOK_HINT_MIN_SIM: below it the agent does not see the hit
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


def query(store, gold: list[tuple[str, str, list[str]]], k: int = K) -> dict[str, list[dict]]:
    """Per gold id the hits an agent would get: repo, path, similarity and the copies merged into it."""
    out = {}
    for qid, intent, _ in gold:
        out[qid] = [{"repo": _short(g.get("repo")), "path": g.get("path"), "sim": g.get("sim"),
                     "also": [f"{_short(a.get('repo'))}:{a.get('path')}" for a in g.get("also_in") or []]}
                    for g in results.find(store, intent, k)]
    return out


def _matches(hit: dict, expected: list[str]) -> bool:
    keys = [f"{hit.get('repo')}:{hit.get('path')}", *hit.get("also", [])]
    return any(key.startswith(e) for key in keys for e in expected)


def score(gold: list[tuple[str, str, list[str]]], hits: dict[str, list[dict]], min_sim: float = MIN_SIM) -> dict:
    """Recall@1/@5, MRR@5, the share the hook shows (found and sim >= min_sim) and false alarms, plus the cases."""
    pos = [g for g in gold if g[2]]
    neg = [g for g in gold if not g[2]]
    at1 = at5 = shown = 0
    mrr = 0.0
    misses, hidden, alarms = [], [], []
    for qid, intent, exp in pos:
        found = hits.get(qid, [])
        rank = next((n for n, h in enumerate(found, 1) if _matches(h, exp)), None)
        if rank is None:
            top = found[0] if found else {}
            misses.append({"id": qid, "intent": intent, "top": f"{top.get('repo')}:{top.get('path')}" if top else None})
            continue
        at5 += 1
        at1 += rank == 1
        mrr += 1 / rank
        sim = found[rank - 1].get("sim") or 0.0
        if sim >= min_sim:
            shown += 1
        else:
            hidden.append({"id": qid, "intent": intent, "rank": rank, "sim": sim})
    for qid, intent, _ in neg:
        top = max((h.get("sim") or 0.0 for h in hits.get(qid, [])), default=0.0)
        if top >= min_sim:
            alarms.append({"id": qid, "intent": intent, "sim": top})
    n = len(pos)
    return {
        "positives": n, "negatives": len(neg),
        "recall_at_1": round(at1 / n, 4), "recall_at_5": round(at5 / n, 4), "mrr_at_5": round(mrr / n, 4),
        "shown_by_hook": round(shown / n, 4), "false_alarms": len(alarms),
        "misses": misses, "below_threshold": hidden, "false_alarm_list": alarms,
    }


def run(store, path: Path, min_sim: float = MIN_SIM) -> dict:
    """Read the gold set, search it and score it. The report carries the gold set's hash."""
    text = Path(path).read_text(encoding="utf-8")
    gold = read_gold(text)
    report = score(gold, query(store, gold), min_sim)
    report["gold_sha"] = gold_sha(text)
    return report
