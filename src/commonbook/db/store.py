# SPDX-License-Identifier: AGPL-3.0-or-later
"""Postgres + pgvector store for artifacts, and the hybrid search over it.

Adapted from an earlier internal knowledge-base prototype, where this layout was measured against Qdrant:
- artifacts: one row per artifact with its dense vector inline (STORAGE PLAIN); exact cosine, no ANN index
  (a full scan of ~10k rows takes milliseconds).
- artifact_terms: the BM25 sparse vector as an inverted index (token, artifact, tf weight). The query computes
  IDF over the whole table: ln((N - df + 0.5) / (df + 0.5) + 1). Score = sum(idf * weight).
- Both ranked lists are fused with reciprocal rank fusion.
- Rescue: the best vector hit, when its cosine similarity is at least COMMONBOOK_RESCUE_SIM (0.50), counts as if
  both lists ranked it first. Without it a strong match that BM25 misses (a Dutch question against an English
  summary) loses to items that sit low in both lists. Measured with evals/retrieval (2026-12-06).
cb_meta pins the models and the dimension; a different model needs a fresh database.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..search import embed

RRF_K = int(os.environ.get("COMMONBOOK_RRF_K", "60"))
RESCUE_SIM = float(os.environ.get("COMMONBOOK_RESCUE_SIM", "0.50"))  # above 1 turns the rescue off
DSN = os.environ.get("COMMONBOOK_DSN", "host=127.0.0.1 port=5432 dbname=commonbook user=commonbook")  # password: PGPASSWORD
KINDS = ("skill", "mcp", "tool", "doc")
OUTCOMES = ("reused", "extended", "built")  # must match the CHECK on events.outcome


SEARCH_HITS_KEPT = 3
SEARCH_HIT_FIELDS = ("repo", "kind", "path", "name", "score")
RETENTION_ENV = "COMMONBOOK_SEARCH_RETENTION_DAYS"
RETENTION_DEFAULT = 30  # days; 0 keeps every search

# Postgres refuses NUL in text, and no other C0 control belongs in a stored field either (tab and newline do).
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f]")
INTENT_CHARS = 1000  # find_existing and report_outcome accept at most this many; /hint cuts to fewer


def _text(v: object) -> str:
    """A row value as storable text: strings cleaned of control characters, anything else as compact JSON."""
    if isinstance(v, str):
        return _CONTROL.sub("", v)
    return _CONTROL.sub("", json.dumps(v, ensure_ascii=False, separators=(",", ":"), default=str))


def _opt_text(v: object) -> str | None:
    return None if v is None else _text(v)


def clean_intent(intent: str) -> str:
    """An agent's intent as stored: control characters (NUL among them) removed, trimmed, capped."""
    return _CONTROL.sub("", intent or "").strip()[:INTENT_CHARS]


def _lines(text: str) -> list[str]:
    """The lines of a JSONL file: split on newline only (str.splitlines also splits on U+2028 and U+2029, which an
    indexer before ensure_ascii wrote unescaped inside strings)."""
    return [x for x in text.split("\n") if x.strip()]


def clean_row(r: dict) -> dict:
    """One indexer row made safe to store, whatever wrote the JSONL: text fields cleaned, owners a list of text."""
    owners = r.get("owners")
    return {**r,
            "kind": _text(r.get("kind")), "path": _text(r.get("path")), "name": _text(r.get("name")),
            "summary": _text(r.get("summary") or ""), "body": _text(r.get("body") or "")[:8000],
            "owners": [_text(o) for o in owners] if isinstance(owners, list) else [],
            "owner_source": _text(r.get("owner_source") or "repo"), "version": _opt_text(r.get("version")),
            "last_commit": _opt_text(r.get("last_commit")), "commit_sha": _text(r.get("commit_sha")),
            "web_url": _opt_text(r.get("web_url"))}


def _repo_keys(f: Path) -> set[str]:
    """The repository keys named on the lines of an index file that do parse (for a file that does not, whole)."""
    keys = set()
    try:
        lines = _lines(f.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return keys
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("repo"), str):
            keys.add(row["repo"])
    return keys


def retention_days() -> int:
    """Days of search log to keep, from COMMONBOOK_SEARCH_RETENTION_DAYS (default 30; 0 = keep forever)."""
    raw = os.environ.get(RETENTION_ENV, "").strip()
    if not raw:
        return RETENTION_DEFAULT
    try:
        days = int(raw)
    except ValueError:
        raise ValueError(f"{RETENTION_ENV} must be a whole number of days (0 keeps everything), not {raw!r}") from None
    if days < 0:
        raise ValueError(f"{RETENTION_ENV} must be 0 or more, not {days}")
    return days


def check_event(intent: str, outcome: str, kind: str | None = None, reason: str | None = None) -> tuple[str, str | None]:
    """Validate an outcome event before it is written. Returns the cleaned (intent, reason).

    A 'built' outcome needs a reason: that is what makes the choice to build visible later.
    """
    intent = clean_intent(intent)
    if not intent:
        raise ValueError("intent is empty: say what you were about to build")
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(OUTCOMES)}, not {outcome!r}")
    if kind is not None and kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}, not {kind!r}")
    reason = _CONTROL.sub("", reason or "").strip() or None
    if outcome == "built" and reason is None:
        raise ValueError("outcome 'built' needs a reason: why did nothing that exists fit?")
    return intent, reason


class Store:
    def __init__(self, dsn: str = DSN):
        from psycopg_pool import ConnectionPool

        self.pool = ConnectionPool(
            dsn, min_size=1, max_size=4, timeout=30, open=False,
            # jit=off: on tables this small, JIT compilation costs more than the query (measured on the prototype).
            kwargs={"autocommit": True, "connect_timeout": 10, "options": "-c statement_timeout=60000 -c jit=off"},
        )
        self.pool.open(wait=True, timeout=60)

    def close(self):
        self.pool.close()

    # ---------- schema ----------
    def ensure(self):
        d = embed.dim()
        with self.pool.connection() as c:
            c.execute("CREATE EXTENSION IF NOT EXISTS vector")
            c.execute("""CREATE TABLE IF NOT EXISTS cb_meta (
                id integer PRIMARY KEY CHECK (id = 1), dense_model text NOT NULL, sparse_model text NOT NULL,
                dim integer NOT NULL, created_at timestamptz NOT NULL DEFAULT now())""")
            c.execute("INSERT INTO cb_meta (id, dense_model, sparse_model, dim) VALUES (1, %s, %s, %s) ON CONFLICT DO NOTHING",
                      (embed.DENSE_MODEL, embed.SPARSE_MODEL, d))
            row = c.execute("SELECT dense_model, sparse_model, dim FROM cb_meta").fetchone()
            if tuple(row) != (embed.DENSE_MODEL, embed.SPARSE_MODEL, d):
                raise SystemExit(f"database was built with {row[0]}/{row[1]} ({row[2]}-dim), not {embed.DENSE_MODEL}/"
                                 f"{embed.SPARSE_MODEL} ({d}-dim): use a fresh database for another model")
            c.execute("""CREATE TABLE IF NOT EXISTS repos (
                key text PRIMARY KEY, commit_sha text NOT NULL, loaded_at timestamptz NOT NULL DEFAULT now())""")
            c.execute(f"""CREATE TABLE IF NOT EXISTS artifacts (
                id           bigserial PRIMARY KEY,
                repo         text NOT NULL REFERENCES repos (key) ON DELETE CASCADE,
                kind         text NOT NULL CHECK (kind IN {KINDS}),
                path         text NOT NULL,
                name         text NOT NULL,
                summary      text NOT NULL DEFAULT '',
                owners       text[] NOT NULL DEFAULT '{{}}',
                owner_source text NOT NULL DEFAULT 'repo',
                version      text,
                last_commit  timestamptz,
                commit_sha   text NOT NULL,
                web_url      text,
                body         text NOT NULL DEFAULT '',
                embedding    vector({d}) NOT NULL,
                UNIQUE (repo, kind, path))""")
            c.execute("ALTER TABLE artifacts ALTER COLUMN embedding SET STORAGE PLAIN")
            c.execute("""CREATE TABLE IF NOT EXISTS artifact_terms (
                token    bigint NOT NULL,
                artifact bigint NOT NULL REFERENCES artifacts (id) ON DELETE CASCADE,
                w        real NOT NULL,
                PRIMARY KEY (token, artifact) INCLUDE (w))""")
            c.execute("CREATE INDEX IF NOT EXISTS artifact_terms_artifact ON artifact_terms (artifact)")
            # Outcomes outlive a re-index: they point at repo/kind/path, not at an artifact row id.
            c.execute("""CREATE TABLE IF NOT EXISTS events (
                id       bigserial PRIMARY KEY,
                at       timestamptz NOT NULL DEFAULT now(),
                intent   text NOT NULL,
                repo     text, kind text, path text,
                outcome  text NOT NULL CHECK (outcome IN ('reused','extended','built')),
                reason   text)""")
            # Who reported it: the token name over HTTP, COMMONBOOK_AGENT over stdio, NULL when unknown.
            c.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS agent text")
            # Every find_existing call, so searches without a reported outcome are visible too.
            c.execute("""CREATE TABLE IF NOT EXISTS searches (
                id     bigserial PRIMARY KEY,
                at     timestamptz NOT NULL DEFAULT now(),
                agent  text,
                intent text NOT NULL,
                k      int NOT NULL,
                kinds  text[],
                hits   jsonb NOT NULL,
                ms     int NOT NULL)""")
            c.execute("CREATE INDEX IF NOT EXISTS searches_at ON searches (at)")
            # Searches deleted by the retention, counted per agent ('' for none), so usage() totals never go down.
            c.execute("""CREATE TABLE IF NOT EXISTS search_totals (
                agent text PRIMARY KEY,
                pruned bigint NOT NULL DEFAULT 0)""")
            # The indexer version a repository was loaded from: a new version reloads it even at the same commit.
            c.execute("ALTER TABLE repos ADD COLUMN IF NOT EXISTS index_version int")
            # Every retrieval eval run (commonbook-eval --record, or the sync after a change): scores plus the cases.
            c.execute("""CREATE TABLE IF NOT EXISTS eval_runs (
                id        bigserial PRIMARY KEY,
                at        timestamptz NOT NULL DEFAULT now(),
                gold_sha  text NOT NULL,
                artifacts int NOT NULL,
                report    jsonb NOT NULL)""")

    # ---------- loading ----------
    def loaded_versions(self) -> dict[str, tuple[str, int | None]]:
        """Per loaded repository: (commit sha, indexer version it was loaded from; None before versions were kept)."""
        with self.pool.connection() as c:
            return {k: (s, v) for k, s, v in c.execute("SELECT key, commit_sha, index_version FROM repos").fetchall()}

    def replace_repo(self, key: str, sha: str, rows: list[dict], index_version: int | None = None):
        """Swap all artifacts of one repository in one transaction: searchers never see half a repo."""
        rows = [clean_row(r) for r in rows]
        dv, sv = embed.embed_passages([embed.artifact_text(r) for r in rows]) if rows else ([], [])
        with self.pool.connection() as c, c.transaction():
            c.execute("DELETE FROM repos WHERE key = %s", (key,))  # artifacts and terms go via CASCADE
            c.execute("INSERT INTO repos (key, commit_sha, index_version) VALUES (%s, %s, %s)", (key, sha, index_version))
            terms = []
            for r, d, s in zip(rows, dv, sv):
                aid = c.execute(
                    """INSERT INTO artifacts (repo, kind, path, name, summary, owners, owner_source, version, last_commit,
                       commit_sha, web_url, body, embedding)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector)
                       ON CONFLICT (repo, kind, path) DO NOTHING RETURNING id""",
                    (key, r["kind"], r["path"], r["name"], r.get("summary") or "", r.get("owners") or [],
                     r.get("owner_source", "repo"), None if r.get("version") is None else str(r["version"]),
                     r.get("last_commit"), r["commit_sha"], r.get("web_url"), (r.get("body") or "")[:8000],
                     embed.vec_literal(d))).fetchone()
                if aid is None:
                    continue
                tok, tw = embed.sparse_terms(s)
                terms.extend((t, aid[0], w) for t, w in zip(tok, tw))
            with c.cursor() as cur, cur.copy("COPY artifact_terms (token, artifact, w) FROM STDIN") as cp:
                for row in terms:
                    cp.write_row(row)

    def drop_repo(self, key: str):
        with self.pool.connection() as c:
            c.execute("DELETE FROM repos WHERE key = %s", (key,))

    def sync(self, index_dir: Path, force: bool = False) -> dict:
        """Bring the database in line with the indexer output (state.json + one JSONL per repository).

        One repository that does not load (an unreadable file, a row Postgres refuses) is listed in `failed` and
        keeps what it had; the others load. A repository loaded from another indexer version is reloaded, also at
        the same commit. A repository in state.json "kept" (it failed to reindex after a version bump, and the
        indexer found its older rows safe to keep) keeps its rows and is listed in `stale`; any other repository
        that is loaded but not in "repos" is dropped. Afterwards the search log is pruned to
        COMMONBOOK_SEARCH_RETENTION_DAYS.
        """
        state = json.loads((index_dir / "state.json").read_text())
        wanted: dict[str, str] = state.get("repos", {})
        kept = state.get("kept")
        kept = {k for k in kept if isinstance(k, str)} if isinstance(kept, dict) else set()
        version = state.get("_version")
        version = version if isinstance(version, int) and not isinstance(version, bool) else None
        have = self.loaded_versions()
        stats: dict = {"loaded": 0, "unchanged": 0, "dropped": 0, "artifacts": 0, "failed": [], "stale": [],
                       "searches_pruned": 0}
        files: dict[str, list[dict]] = {}
        broken: set[str] = set()
        for f in sorted(index_dir.glob("*.jsonl")):
            try:
                rows = [json.loads(x) for x in _lines(f.read_text(encoding="utf-8"))]
                if rows:
                    files[rows[0]["repo"]] = rows
            except (OSError, ValueError, KeyError, TypeError) as e:
                broken.update(_repo_keys(f))
                stats["failed"].append(f"{f.name}: unreadable index file ({type(e).__name__})")
        for key, sha in wanted.items():
            if not force and have.get(key) == (sha, version):
                stats["unchanged"] += 1
                continue
            if key in broken:
                continue  # already reported; keep what is loaded
            rows = files.get(key, [])
            try:
                self.replace_repo(key, sha, rows, version)
            except Exception as e:  # one bad repository must not stop the others (the transaction rolled back)
                stats["failed"].append(f"{key}: {type(e).__name__}: {str(e)[:300]}")
                continue
            stats["loaded"] += 1
            stats["artifacts"] += len(rows)
        for key in set(have) - set(wanted):
            if key in kept:
                stats["stale"].append(f"{key}: kept its rows from index version {have[key][1]}; it failed to reindex")
                continue
            self.drop_repo(key)
            stats["dropped"] += 1
        try:
            stats["searches_pruned"] = self.prune_searches()
        except Exception as e:  # the search log is housekeeping, never a reason to fail the load
            stats["searches_pruned"] = None
            stats["failed"].append(f"search log retention: {type(e).__name__}: {str(e)[:300]}")
        return stats

    def prune_searches(self, days: int | None = None) -> int:
        """Delete searches older than `days` (default: retention_days(); 0 deletes nothing). Returns how many.

        The deleted rows are first added to search_totals per agent, so usage() keeps counting them."""
        days = retention_days() if days is None else days
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            raise ValueError(f"days must be 0 or a positive whole number, not {days!r}")
        if days == 0:
            return 0
        with self.pool.connection() as c, c.transaction():
            rows = c.execute(
                """WITH gone AS (DELETE FROM searches WHERE at < now() - make_interval(days => %s::int) RETURNING agent)
                   SELECT coalesce(agent, ''), count(*) FROM gone GROUP BY 1""", (days,)).fetchall()
            for agent, n in rows:
                c.execute("""INSERT INTO search_totals (agent, pruned) VALUES (%s, %s)
                             ON CONFLICT (agent) DO UPDATE SET pruned = search_totals.pruned + EXCLUDED.pruned""",
                          (agent, int(n)))
        return sum(int(n) for _, n in rows)

    # ---------- outcomes ----------
    def record_event(self, intent: str, outcome: str, repo: str | None = None, kind: str | None = None,
                     path: str | None = None, reason: str | None = None, agent: str | None = None) -> int:
        """Record whether an agent reused, extended or built. Returns the event id.

        `agent` is the caller identity from the transport (token name or COMMONBOOK_AGENT), never from the agent's
        own arguments.
        """
        intent, reason = check_event(intent, outcome, kind, reason)
        repo, path = _opt_text(repo), _opt_text(path)
        agent = _CONTROL.sub("", agent or "").strip() or None
        with self.pool.connection() as c:
            row = c.execute(
                "INSERT INTO events (intent, repo, kind, path, outcome, reason, agent) VALUES (%s,%s,%s,%s,%s,%s,%s)"
                " RETURNING id",
                (intent, repo, kind, path, outcome, reason, agent)).fetchone()
        return int(row[0])

    def record_search(self, intent: str, k: int, kinds: list[str] | None, hits: list[dict], ms: int,
                      agent: str | None = None) -> int:
        """Record one find_existing call: what was asked, by whom, the top hits shown and how long it took."""
        top = [{f: h.get(f) for f in SEARCH_HIT_FIELDS} for h in hits[:SEARCH_HITS_KEPT]]
        intent = clean_intent(intent)  # NUL would make Postgres refuse the row, and the search would go unlogged
        agent = _CONTROL.sub("", agent or "").strip() or None
        with self.pool.connection() as c:
            row = c.execute(
                "INSERT INTO searches (agent, intent, k, kinds, hits, ms) VALUES (%s,%s,%s,%s,%s::jsonb,%s) RETURNING id",
                (agent, intent, int(k), kinds, json.dumps(top), int(ms))).fetchone()
        return int(row[0])

    def record_eval(self, report: dict) -> int:
        """Store one eval run with the number of artifacts it ran against."""
        with self.pool.connection() as c:
            n = c.execute("SELECT count(*) FROM artifacts").fetchone()[0]
            row = c.execute("INSERT INTO eval_runs (gold_sha, artifacts, report) VALUES (%s,%s,%s::jsonb) RETURNING id",
                            (report["gold_sha"], int(n), json.dumps(report))).fetchone()
        return int(row[0])

    def last_eval(self) -> dict | None:
        """The newest eval run: at (epoch seconds), gold_sha, artifacts and the report. None before the first."""
        with self.pool.connection() as c:
            row = c.execute("SELECT extract(epoch FROM at), gold_sha, artifacts, report FROM eval_runs"
                            " ORDER BY id DESC LIMIT 1").fetchone()
        if not row:
            return None
        report = row[3] if isinstance(row[3], dict) else json.loads(row[3])
        return {"at": float(row[0]), "gold_sha": row[1], "artifacts": int(row[2]), "report": report}

    def usage(self) -> dict:
        """Totals for /metrics: artifacts per kind, searches per agent (hook calls end in ':hook'), outcomes per
        agent. Searches removed by the retention still count (search_totals), so the counts only grow."""
        with self.pool.connection() as c:
            kinds = c.execute("SELECT kind, count(*) FROM artifacts GROUP BY kind").fetchall()
            searches = c.execute(
                """SELECT agent, sum(n) FROM (
                       SELECT coalesce(agent, '') AS agent, count(*) AS n FROM searches GROUP BY 1
                       UNION ALL SELECT agent, pruned FROM search_totals) u GROUP BY agent""").fetchall()
            events = c.execute("SELECT coalesce(agent, ''), outcome, count(*) FROM events GROUP BY 1, 2").fetchall()
        return {"artifacts": {k: int(n) for k, n in kinds},
                "searches": {a: int(n) for a, n in searches},
                "outcomes": [(a, o, int(n)) for a, o, n in events]}

    def outcome_stats(self, days: int = 28) -> dict[str, int]:
        """Events per outcome over the last `days` days; every outcome is present, zero when absent."""
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise ValueError(f"days must be a positive whole number, not {days!r}")
        with self.pool.connection() as c:
            rows = c.execute(
                "SELECT outcome, count(*) FROM events WHERE at >= now() - make_interval(days => %s::int) GROUP BY outcome",
                (days,)).fetchall()
        stats = dict.fromkeys(OUTCOMES, 0)
        for outcome, n in rows:
            stats[outcome] = int(n)
        return stats

    # ---------- search ----------
    def search(self, q: str, k: int = 5, kinds: list[str] | None = None) -> list[dict]:
        dq, sq = embed.embed_query(q)
        kind_where = "WHERE kind = ANY(%(kinds)s)" if kinds else ""
        kind_join = "JOIN artifacts a ON a.id = tt.artifact AND a.kind = ANY(%(kinds)s)" if kinds else ""
        sql = f"""
        WITH d AS (
            SELECT id, row_number() OVER (ORDER BY dist, id) AS r FROM (
                SELECT id, embedding <=> %(v)s::vector AS dist FROM artifacts {kind_where}
                ORDER BY dist, id LIMIT %(n)s) x),
        qt AS (SELECT DISTINCT unnest(%(toks)s::bigint[]) AS tok),
        idf AS (
            SELECT qt.tok, ln((nn.n - df.n + 0.5) / (df.n + 0.5) + 1) AS idf
            FROM qt CROSS JOIN (SELECT count(*)::float8 AS n FROM artifacts) nn
            CROSS JOIN LATERAL (SELECT count(*)::float8 AS n FROM artifact_terms WHERE token = qt.tok) df),
        s AS (
            SELECT tt.artifact AS id, sum(idf.idf * tt.w) AS score
            FROM idf JOIN artifact_terms tt ON tt.token = idf.tok {kind_join}
            GROUP BY tt.artifact ORDER BY score DESC, tt.artifact LIMIT %(n)s),
        b AS (SELECT id, row_number() OVER (ORDER BY score DESC, id) AS r FROM s),
        f AS (SELECT id, sum(1.0 / (r + %(rrf)s)) AS score FROM (SELECT * FROM d UNION ALL SELECT * FROM b) u GROUP BY id)
        SELECT f.score + CASE WHEN d.r = 1 AND 1 - (a.embedding <=> %(v)s::vector) >= %(rescue)s
                              THEN 1.0 / (1 + %(rrf)s) ELSE 0 END AS fused,
               a.repo, a.kind, a.path, a.name, a.summary, a.owners, a.owner_source, a.version,
               a.last_commit, a.commit_sha, a.web_url, 1 - (a.embedding <=> %(v)s::vector) AS sim
        FROM f JOIN artifacts a USING (id) LEFT JOIN d USING (id) ORDER BY fused DESC, a.id LIMIT %(k)s"""
        args = {"v": embed.vec_literal(dq), "n": max(k * 4, 20), "toks": [int(x) for x in sq.indices.tolist()],
                "rrf": RRF_K, "k": k, "kinds": kinds, "rescue": RESCUE_SIM}
        cols = ["score", "repo", "kind", "path", "name", "summary", "owners", "owner_source", "version",
                "last_commit", "commit_sha", "web_url", "sim"]
        with self.pool.connection() as c:
            rows = c.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(zip(cols, r))
            d["score"] = round(float(d["score"]), 4)
            d["sim"] = round(float(d["sim"]), 4) if d["sim"] is not None else None
            d["last_commit"] = d["last_commit"].isoformat() if d["last_commit"] else None
            out.append(d)
        return out
