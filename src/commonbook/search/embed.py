# SPDX-License-Identifier: AGPL-3.0-or-later
"""Embeddings for artifacts and queries: one dense model and BM25, both via fastembed, on CPU.

The default is a small multilingual MiniLM with 384 dimensions, chosen to run on a CPU.
Another model that fastembed supports is a setting plus a rebuild of the index; the store refuses to mix models.
"""
from __future__ import annotations

import os
from functools import lru_cache

DENSE_MODEL = os.environ.get("COMMONBOOK_DENSE_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
SPARSE_MODEL = os.environ.get("COMMONBOOK_SPARSE_MODEL", "Qdrant/bm25")
THREADS = int(os.environ.get("COMMONBOOK_THREADS", "2"))
# fastembed's default batch of 256 long passages took a 1 GB container past its limit (OOM-killed in a test
# deploy, 2026-12-05). Small batches keep peak memory flat at a small cost in speed.
BATCH = int(os.environ.get("COMMONBOOK_EMBED_BATCH", "16"))
E5 = "e5" in DENSE_MODEL.lower()


@lru_cache(maxsize=1)
def _dense():
    from fastembed import TextEmbedding

    return TextEmbedding(DENSE_MODEL, threads=THREADS)


@lru_cache(maxsize=1)
def _sparse():
    from fastembed import SparseTextEmbedding

    return SparseTextEmbedding(SPARSE_MODEL)


@lru_cache(maxsize=1)
def dim() -> int:
    return len(next(iter(_dense().embed(["passage: test"]))))


def artifact_text(a: dict) -> str:
    """What an artifact is about, for both embeddings: kind, name and summary first, then the start of its text."""
    head = f"{a['kind']}: {a['name']}. {a.get('summary') or ''}".strip()
    return f"{head}\n{(a.get('body') or '')[:1500]}"


def embed_passages(texts: list[str]):
    pre = [f"passage: {t}" for t in texts] if E5 else texts
    return list(_dense().embed(pre, batch_size=BATCH)), list(_sparse().embed(texts, batch_size=BATCH))


def embed_query(q: str):
    dq = next(iter(_dense().embed([f"query: {q}" if E5 else q])))
    sq = next(iter(_sparse().query_embed(q)))
    return dq, sq


def vec_literal(v) -> str:
    """A vector as pgvector text; 9 significant digits keep float32 exact."""
    return "[" + ",".join(f"{float(x):.9g}" for x in v) + "]"


def sparse_terms(s) -> tuple[list[int], list[float]]:
    """fastembed BM25 as (token ids, weights) without duplicate ids; colliding hashes are summed."""
    merged: dict[int, float] = {}
    for i, w in zip(s.indices.tolist(), s.values.tolist()):
        merged[int(i)] = merged.get(int(i), 0.0) + float(w)
    return list(merged), list(merged.values())
