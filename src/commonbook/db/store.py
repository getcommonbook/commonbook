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
cb_meta pins the models and the dimension: ensure() and search() refuse another model. Changing it means dropping the
four tables of the index, never the rest (docs-site, guides/production.md, "Change the embedding model").
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Iterable, Sequence
from pathlib import Path

from ..indexer.run import Scope, index_file
from ..search import embed
from ..sources import share

log = logging.getLogger("commonbook.store")

RRF_K = int(os.environ.get("COMMONBOOK_RRF_K", "60"))
RESCUE_SIM = float(os.environ.get("COMMONBOOK_RESCUE_SIM", "0.50"))  # above 1 turns the rescue off
DSN = os.environ.get("COMMONBOOK_DSN", "host=127.0.0.1 port=5432 dbname=commonbook user=commonbook")  # password: PGPASSWORD
KINDS = ("skill", "mcp", "tool", "doc")
OUTCOMES = ("reused", "extended", "built")  # must match the CHECK on events.outcome
# Reuse signals from the Claude Code hook (POST /signal): a hit it showed, and a hit the agent then used.
SIGNAL_EVENTS = ("shown", "used")  # must match the CHECK on hint_signals.event
SIGNAL_VIAS = ("read", "bash", "skill", "webfetch", "mcp", "other")  # the tool family of a "used" signal
ITEM_DATES_VERSION = 5  # indexer.run.INDEX_VERSION from which last_commit is the date of the item itself
NO_SECRETS_VERSION = 8  # and from which the indexer looked for secrets in every item
_SESSION_HASH = re.compile(r"[0-9a-f]{16}")
_ANY_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f]")  # a signal field is one line: no tab or newline either


SEARCH_HITS_KEPT = 3
SEARCH_HIT_FIELDS = ("repo", "kind", "path", "name", "score")
RETENTION_ENV = "COMMONBOOK_SEARCH_RETENTION_DAYS"
RETENTION_DEFAULT = 30  # days; 0 keeps every search

# Postgres refuses NUL in text, and no other C0 control belongs in a stored field either (tab and newline do).
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f]")
NAMES_MAX = 100_000  # names() gives at most this many
NAME_CHARS_MAX = 120  # and none that is longer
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


def _items(rows: list[dict]) -> dict[tuple[str, str], tuple[str, str]]:
    """(kind, path) -> (name, summary) of index rows, as replace_repo stores them: of two with the same key the first."""
    out: dict[tuple[str, str], tuple[str, str]] = {}
    for r in map(clean_row, rows):
        out.setdefault((r["kind"], r["path"]), (r["name"], r["summary"]))
    return out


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


def _ratio(used: int, shown: int) -> float | None:
    return round(used / shown, 3) if shown else None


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


SIGNAL_HITS_MAX = 5  # hits per signal; the hook shows at most 3 per prompt
SIGNAL_REPO_MAX = 500  # as report_outcome's repo
SIGNAL_PATH_MAX = 1000  # as report_outcome's path
SIGNAL_SECONDS_MAX = 7 * 24 * 3600  # shown -> used; the hook forgets a hit after 24 hours


def _signal_text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value or len(value) > limit or value != value.strip() or _ANY_CONTROL.search(value):
        raise ValueError(f"{field} must be a trimmed string of 1 to {limit} characters without control characters")
    return value


def check_signal(event: object, session: object, hits: object, via: object = None) -> list[dict]:
    """Validate one reuse signal. Returns the hits in the same shape ({repo, kind, path}, plus seconds for "used"),
    duplicates removed, so the result passes this check again; raises ValueError with a message that quotes nothing
    from the input.

    event: "shown" or "used". session: 16 lower-case hex characters (a hash the hook makes of its session id).
    hits: 1 to SIGNAL_HITS_MAX objects with repo, kind and path, plus seconds (0 to SIGNAL_SECONDS_MAX) for "used"
    and nothing else. via: one of SIGNAL_VIAS for "used", absent for "shown".
    """
    if event not in SIGNAL_EVENTS:
        raise ValueError(f"event must be one of {', '.join(SIGNAL_EVENTS)}")
    if not isinstance(session, str) or not _SESSION_HASH.fullmatch(session):
        raise ValueError("session must be 16 lower-case hex characters")
    used = event == "used"
    if used and via not in SIGNAL_VIAS:
        raise ValueError(f"via must be one of {', '.join(SIGNAL_VIAS)} for a used signal")
    if not used and via is not None:
        raise ValueError("via is only for a used signal")
    if not isinstance(hits, list) or not 1 <= len(hits) <= SIGNAL_HITS_MAX:
        raise ValueError(f"hits must be a list of 1 to {SIGNAL_HITS_MAX} objects")
    allowed = {"repo", "kind", "path", "seconds"} if used else {"repo", "kind", "path"}
    out: dict[tuple[str, str, str], dict] = {}
    for hit in hits:
        if not isinstance(hit, dict) or not set(hit) <= allowed:
            raise ValueError(f"each hit must be an object with only {', '.join(sorted(allowed))}")
        repo = _signal_text(hit.get("repo"), "repo", SIGNAL_REPO_MAX)
        path = _signal_text(hit.get("path"), "path", SIGNAL_PATH_MAX)
        kind = hit.get("kind")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        seconds = hit.get("seconds")
        if used and (isinstance(seconds, bool) or not isinstance(seconds, int) or not 0 <= seconds <= SIGNAL_SECONDS_MAX):
            raise ValueError(f"seconds must be a whole number from 0 to {SIGNAL_SECONDS_MAX} for a used signal")
        item = {"repo": repo, "kind": kind, "path": path}
        if used:
            item["seconds"] = seconds
        out.setdefault((repo, kind, path), item)
    return list(out.values())


# What is in the schema already, as _Schema names it.
_CATALOGUE = """WITH mine AS (SELECT r.oid, r.relname, r.relkind FROM pg_class r JOIN pg_namespace n ON n.oid = r.relnamespace
                              WHERE n.nspname = current_schema()),
                     cols AS (SELECT m.relname || '.' || a.attname AS name, a.attstorage
                              FROM mine m JOIN pg_attribute a ON a.attrelid = m.oid
                              WHERE m.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped)
                SELECT 'extension', extname::text FROM pg_extension
                UNION ALL SELECT 'relation', relname::text FROM mine
                UNION ALL SELECT 'column', name FROM cols
                UNION ALL SELECT 'plain', name FROM cols WHERE attstorage = 'p'"""
_DDL = (("extension", re.compile(r"CREATE EXTENSION IF NOT EXISTS (\w+)")),
        ("relation", re.compile(r"CREATE (?:TABLE|(?:UNIQUE )?INDEX) IF NOT EXISTS (\w+)")),
        ("column", re.compile(r"ALTER TABLE (\w+) ADD COLUMN IF NOT EXISTS (\w+)")),
        ("plain", re.compile(r"ALTER TABLE (\w+) ALTER COLUMN (\w+) SET STORAGE PLAIN")))
LOCK_TIMEOUT = "3s"  # how long a change of the schema waits for its lock; every query on the table waits behind it


class _Schema:
    """Runs the statements that make the schema, each only when the catalogue lacks what it makes: also a statement
    with IF NOT EXISTS takes its lock first, and the sync runs all of them on every cycle. A lock that does not come
    within LOCK_TIMEOUT is an error; the next cycle tries again."""

    def __init__(self, c):
        self._c = c
        self._there = {(kind, name) for kind, name in c.execute(_CATALOGUE).fetchall()}

    def has_table(self, name: str) -> bool:
        return ("relation", name) in self._there

    def execute(self, ddl: str) -> None:
        found = next(((kind, ".".join(m.groups())) for kind, pattern in _DDL if (m := pattern.match(ddl))), None)
        if found is None:
            raise ValueError(f"_Schema does not know how to see whether this is needed: {ddl[:60]}")
        if found in self._there:
            return
        with self._c.transaction():
            self._c.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
            self._c.execute(ddl)


def _create_signal_tables(c: _Schema) -> None:
    # Reuse signals: one row per (event, session, hit). No text of the prompt or the tool call: the hit's id, a hash of
    # the session id, the tool family and the seconds between shown and used.
    c.execute(f"""CREATE TABLE IF NOT EXISTS hint_signals (
        id      bigserial PRIMARY KEY,
        at      timestamptz NOT NULL DEFAULT now(),
        event   text NOT NULL CHECK (event IN {SIGNAL_EVENTS}),
        agent   text,
        session text NOT NULL,
        repo    text NOT NULL,
        kind    text NOT NULL,
        path    text NOT NULL,
        via     text,
        seconds int,
        UNIQUE (event, session, repo, kind, path))""")
    c.execute("CREATE INDEX IF NOT EXISTS hint_signals_at ON hint_signals (at)")
    # Signals deleted by the retention, per agent ('' for none) and event, so /metrics counts never go down.
    c.execute("""CREATE TABLE IF NOT EXISTS hint_signal_totals (
        agent  text NOT NULL,
        event  text NOT NULL,
        pruned bigint NOT NULL DEFAULT 0,
        PRIMARY KEY (agent, event))""")


def _create_item_counts(c: _Schema) -> None:
    """How often an agent fetched a shared item with get_skill or get_mcp ('fetched'), or started an installed copy of
    one ('started', from the hook): one row per day (UTC), agent ('' for none), event, kind and name. Both count only
    what is shared, so the names are those of shared items."""
    c.execute("""CREATE TABLE IF NOT EXISTS item_counts (
        day   date NOT NULL,
        agent text NOT NULL,
        event text NOT NULL CHECK (event IN ('fetched', 'started')),
        kind  text NOT NULL,
        name  text NOT NULL,
        n     bigint NOT NULL DEFAULT 0,
        PRIMARY KEY (day, agent, event, kind, name))""")
    # Counts deleted by the retention, per agent, event and kind, so /metrics counts never go down.
    c.execute("""CREATE TABLE IF NOT EXISTS item_totals (
        agent  text NOT NULL,
        event  text NOT NULL,
        kind   text NOT NULL,
        pruned bigint NOT NULL DEFAULT 0,
        PRIMARY KEY (agent, event, kind))""")


def _create_held(c: _Schema) -> None:
    """After the searches table. Why the hint gate held something back (results.hold_reason, results.find_hint), NULL
    when it did not; and the ones deleted by the retention, per agent ('' for none), for /metrics."""
    c.execute("ALTER TABLE searches ADD COLUMN IF NOT EXISTS held text")
    c.execute("""CREATE TABLE IF NOT EXISTS search_held_totals (
        agent  text NOT NULL,
        reason text NOT NULL,
        pruned bigint NOT NULL DEFAULT 0,
        PRIMARY KEY (agent, reason))""")


# Roles a person can be given on the admin page; checked here, not by a CHECK, so a role is easy to add. "member" lets
# a person into the portal (commonbook.portal) when its member groups would not.
ROLES = ("admin", "member")
AUDIT_ACTIONS = ("token_create", "token_revoke", "role_grant", "role_revoke", "person_forget", "review_set",
                 "review_off", "proposal_approve", "proposal_reject", "shared_withdraw", "shared_restore")
AUDIT_MAX = 500  # entries one audit() call returns at most


class TokenLimit(ValueError):
    """create_token: the most active tokens there may be are there already."""


def _create_account_tables(c: _Schema) -> None:
    # People who signed in with the identity provider: who they are there (issuer + subject), the name and e-mail it
    # gave, and whether its groups or e-mail list made them an administrator at their last sign-in ('group', 'email'
    # or ''). Remove a person with forget_person; the audit keeps the entry without the name.
    c.execute("""CREATE TABLE IF NOT EXISTS people (
        id             bigserial PRIMARY KEY,
        issuer         text NOT NULL,
        subject        text NOT NULL,
        name           text,
        email          text,
        email_verified boolean NOT NULL DEFAULT false,
        idp_admin      text NOT NULL DEFAULT '',
        first_seen     timestamptz NOT NULL DEFAULT now(),
        last_sign_in   timestamptz NOT NULL DEFAULT now(),
        UNIQUE (issuer, subject))""")
    # Roles given in Commonbook, one row per person and role. Who gave it is a token name or a person.
    c.execute("""CREATE TABLE IF NOT EXISTS person_roles (
        person            bigint NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        role              text NOT NULL,
        granted_at        timestamptz NOT NULL DEFAULT now(),
        granted_by_token  text,
        granted_by_person bigint REFERENCES people (id) ON DELETE SET NULL,
        PRIMARY KEY (person, role))""")
    # Agent tokens made on the admin page: only the sha256 of the token. A revoked row stays, for the list and the
    # audit; its name can then be used again.
    c.execute("""CREATE TABLE IF NOT EXISTS agent_tokens (
        id                bigserial PRIMARY KEY,
        name              text NOT NULL,
        digest            bytea NOT NULL UNIQUE,
        created_at        timestamptz NOT NULL DEFAULT now(),
        created_by_token  text,
        created_by_person bigint REFERENCES people (id) ON DELETE SET NULL,
        last_used_at      timestamptz,
        revoked_at        timestamptz,
        revoked_by_token  text,
        revoked_by_person bigint REFERENCES people (id) ON DELETE SET NULL)""")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS agent_tokens_active_name ON agent_tokens (name) WHERE revoked_at IS NULL")
    # When a token from the environment was last used; the environment itself is never written.
    c.execute("""CREATE TABLE IF NOT EXISTS env_token_usage (
        name         text PRIMARY KEY,
        last_used_at timestamptz NOT NULL)""")
    # The Claude Code hook each agent last asked /hint with, by token name. No hook id: one from before it sent any.
    c.execute("""CREATE TABLE IF NOT EXISTS agent_hooks (
        agent   text PRIMARY KEY,
        hook    text,
        seen_at timestamptz NOT NULL DEFAULT now())""")
    # The AI review chosen on the admin page (review.ReviewSettings): one row, or none when it is off. key_box is the
    # API key, encrypted by the server before it gets here.
    c.execute("""CREATE TABLE IF NOT EXISTS review_settings (
        one               boolean PRIMARY KEY DEFAULT true CHECK (one),
        provider          text NOT NULL,
        api               text NOT NULL,
        base_url          text NOT NULL,
        model             text NOT NULL,
        key_box           bytea,
        updated_at        timestamptz NOT NULL DEFAULT now(),
        updated_by_token  text,
        updated_by_person bigint REFERENCES people (id) ON DELETE SET NULL)""")
    # Every change made on the admin page to tokens, roles, proposals and the AI review: who (a token name or a person), what, and
    # to whom. For the AI review target_token holds the model's name, never the key.
    c.execute("""CREATE TABLE IF NOT EXISTS admin_audit (
        id            bigserial PRIMARY KEY,
        at            timestamptz NOT NULL DEFAULT now(),
        action        text NOT NULL,
        actor_token   text,
        actor_person  bigint REFERENCES people (id) ON DELETE SET NULL,
        target_token  text,
        target_person bigint REFERENCES people (id) ON DELETE SET NULL,
        role          text)""")
    # The number of the pull request, for an approved or rejected proposal; target_token then holds its name.
    c.execute("ALTER TABLE admin_audit ADD COLUMN IF NOT EXISTS proposal bigint")
    c.execute("CREATE INDEX IF NOT EXISTS admin_audit_at ON admin_audit (at)")


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _actor(c, actor: dict) -> tuple[str | None, int | None]:
    """(token name, person id) of who made a change. A person who has a session but no row (signed in before people
    were recorded) gets a row with what the session knows."""
    if actor.get("token"):
        return _text(actor["token"]), None
    issuer, subject = actor.get("issuer"), actor.get("subject")
    if not issuer or not subject:
        raise ValueError("an actor is a token name or an issuer and a subject")
    c.execute("INSERT INTO people (issuer, subject, name) VALUES (%s, %s, %s) ON CONFLICT (issuer, subject) DO NOTHING",
              (issuer, subject, _opt_text(actor.get("name"))))
    row = c.execute("SELECT id FROM people WHERE issuer = %s AND subject = %s", (issuer, subject)).fetchone()
    return None, int(row[0])


def _audit(c, action: str, actor: tuple[str | None, int | None], target_token: str | None = None,
           target_person: int | None = None, role: str | None = None, proposal: int | None = None) -> None:
    if action not in AUDIT_ACTIONS:
        raise ValueError(f"unknown audit action {action!r}")
    c.execute("""INSERT INTO admin_audit (action, actor_token, actor_person, target_token, target_person, role, proposal)
                 VALUES (%s, %s, %s, %s, %s, %s, %s)""",
              (action, actor[0], actor[1], target_token, target_person, role, proposal))


# How a person or token that made a change is shown: the token name, the person's current name (e-mail, subject), or
# a fixed text once the person is removed.
_WHO = """CASE WHEN {t} IS NOT NULL THEN 'token ' || {t}
               WHEN {p} IS NOT NULL THEN coalesce({alias}.name, {alias}.email, {alias}.subject)
               ELSE NULL END"""


def _create_portal_tables(c: _Schema) -> None:
    # After _create_account_tables: a confirmation points at a person.
    # When each artifact was first loaded and when its content last changed, for the portal's news. Kept per
    # (repo, kind, path) after the artifact is gone, so one that comes back is not new again. `initial` marks the rows
    # of the first load into an empty table: at installation or upgrade everything is there at once, which is no news.
    c.execute("""CREATE TABLE IF NOT EXISTS artifact_seen (
        repo       text NOT NULL,
        kind       text NOT NULL,
        path       text NOT NULL,
        digest     text NOT NULL,
        first_seen timestamptz NOT NULL DEFAULT now(),
        changed_at timestamptz NOT NULL DEFAULT now(),
        initial    boolean NOT NULL DEFAULT false,
        PRIMARY KEY (repo, kind, path))""")
    # Guideline confirmations, the evidence: who (a person in `people`), which guideline, which version of its text (a
    # hash), and when. One row per person, guideline and version. Removing the person (forget_person) removes them.
    c.execute("""CREATE TABLE IF NOT EXISTS guideline_confirmations (
        id        bigserial PRIMARY KEY,
        at        timestamptz NOT NULL DEFAULT now(),
        person    bigint NOT NULL REFERENCES people (id) ON DELETE CASCADE,
        guideline text NOT NULL,
        version   text NOT NULL,
        UNIQUE (person, guideline, version))""")
    c.execute("CREATE INDEX IF NOT EXISTS guideline_confirmations_at ON guideline_confirmations (at)")


def artifact_digest(row: dict) -> str:
    """What counts as a change of an artifact for the news: its name, summary, version, owners and text."""
    keys = ("name", "summary", "version", "owners", "body")
    return hashlib.sha256(json.dumps([row.get(k) for k in keys], ensure_ascii=False, default=str).encode()).hexdigest()


CONFIRM_TEXT_MAX = 255  # subject (OpenID Connect caps it at 255), guideline id and version
ISSUER_MAX = 2000


def check_confirmation(issuer: object, subject: object, guideline: object, version: object) -> tuple[str, str, str, str]:
    """A guideline confirmation as it is stored, or ValueError (quoting nothing of the input)."""
    values = []
    for field, value, most in (("issuer", issuer, ISSUER_MAX), ("subject", subject, CONFIRM_TEXT_MAX),
                               ("guideline", guideline, CONFIRM_TEXT_MAX), ("version", version, CONFIRM_TEXT_MAX)):
        if not isinstance(value, str) or not value or len(value) > most or _ANY_CONTROL.search(value):
            raise ValueError(f"{field} must be 1 to {most} characters without control characters")
        values.append(value)
    return values[0], values[1], values[2], values[3]


def _may_exist(unknown: object, key: str, version: int | None) -> bool:
    """Whether state.json "unknown" (indexer/run.py _unknown) leaves open that this loaded repository still exists and
    lets rows of its index version stay. A state.json without it leaves nothing open."""
    if not isinstance(unknown, dict) or not isinstance(unknown.get("rows_from"), int):
        return False
    if version is None or version < unknown["rows_from"]:
        return False
    among, gone = unknown.get("among"), unknown.get("except")
    return key in among if isinstance(among, list) else isinstance(gone, list) and key not in gone


class OtherModel(RuntimeError):
    """The index was built with other embedding models than this process uses. The text names models only."""


class Store:
    def __init__(self, dsn: str = DSN, open_wait: float = 60.0, wait: float = 30.0):
        """`open_wait`: seconds to wait for the first connection; `wait`: for one of the pool, on each query."""
        from psycopg_pool import ConnectionPool

        self.pool = ConnectionPool(
            dsn, min_size=1, max_size=4, timeout=wait, open=False,
            # jit=off: on tables this small, JIT compilation costs more than the query (measured on the prototype).
            kwargs={"autocommit": True, "connect_timeout": 10, "options": "-c statement_timeout=60000 -c jit=off"},
        )
        self.pool.open(wait=True, timeout=open_wait)

    def close(self):
        self.pool.close()

    # ---------- schema ----------
    def ensure(self):
        d = embed.dim()
        with self.pool.connection() as c:
            s = _Schema(c)
            s.execute("CREATE EXTENSION IF NOT EXISTS vector")
            s.execute("""CREATE TABLE IF NOT EXISTS cb_meta (
                id integer PRIMARY KEY CHECK (id = 1), dense_model text NOT NULL, sparse_model text NOT NULL,
                dim integer NOT NULL, created_at timestamptz NOT NULL DEFAULT now())""")
            c.execute("INSERT INTO cb_meta (id, dense_model, sparse_model, dim) VALUES (1, %s, %s, %s) ON CONFLICT DO NOTHING",
                      (embed.DENSE_MODEL, embed.SPARSE_MODEL, d))
            row = c.execute("SELECT dense_model, sparse_model, dim FROM cb_meta").fetchone()
            if tuple(row) != (embed.DENSE_MODEL, embed.SPARSE_MODEL, d):
                raise SystemExit(f"database was built with {row[0]}/{row[1]} ({row[2]}-dim), not {embed.DENSE_MODEL}/"
                                 f"{embed.SPARSE_MODEL} ({d}-dim): set the old model again, or follow \"Change the "
                                 "embedding model\" in the docs (Running it for a team)")
            s.execute("""CREATE TABLE IF NOT EXISTS repos (
                key text PRIMARY KEY, commit_sha text NOT NULL, loaded_at timestamptz NOT NULL DEFAULT now())""")
            s.execute(f"""CREATE TABLE IF NOT EXISTS artifacts (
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
            s.execute("ALTER TABLE artifacts ALTER COLUMN embedding SET STORAGE PLAIN")
            s.execute("""CREATE TABLE IF NOT EXISTS artifact_terms (
                token    bigint NOT NULL,
                artifact bigint NOT NULL REFERENCES artifacts (id) ON DELETE CASCADE,
                w        real NOT NULL,
                PRIMARY KEY (token, artifact) INCLUDE (w))""")
            s.execute("CREATE INDEX IF NOT EXISTS artifact_terms_artifact ON artifact_terms (artifact)")
            # Outcomes outlive a re-index: they point at repo/kind/path, not at an artifact row id.
            s.execute("""CREATE TABLE IF NOT EXISTS events (
                id       bigserial PRIMARY KEY,
                at       timestamptz NOT NULL DEFAULT now(),
                intent   text NOT NULL,
                repo     text, kind text, path text,
                outcome  text NOT NULL CHECK (outcome IN ('reused','extended','built')),
                reason   text)""")
            # Who reported it: the token name over HTTP, COMMONBOOK_AGENT over stdio, NULL when unknown.
            s.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS agent text")
            # Every find_existing call, so searches without a reported outcome are visible too.
            s.execute("""CREATE TABLE IF NOT EXISTS searches (
                id     bigserial PRIMARY KEY,
                at     timestamptz NOT NULL DEFAULT now(),
                agent  text,
                intent text NOT NULL,
                k      int NOT NULL,
                kinds  text[],
                hits   jsonb NOT NULL,
                ms     int NOT NULL)""")
            s.execute("CREATE INDEX IF NOT EXISTS searches_at ON searches (at)")
            # Searches deleted by the retention, counted per agent ('' for none), so usage() totals never go down.
            s.execute("""CREATE TABLE IF NOT EXISTS search_totals (
                agent text PRIMARY KEY,
                pruned bigint NOT NULL DEFAULT 0)""")
            _create_held(s)
            # The indexer version a repository was loaded from: a new version reloads it even at the same commit.
            s.execute("ALTER TABLE repos ADD COLUMN IF NOT EXISTS index_version int")
            # Older rows hold the date of the head commit, which says nothing about the item: no date until they reload.
            c.execute("""UPDATE artifacts SET last_commit = NULL FROM repos WHERE repos.key = artifacts.repo
                         AND last_commit IS NOT NULL AND coalesce(index_version, 0) < %s""", (ITEM_DATES_VERSION,))
            # Every retrieval eval run (commonbook-eval --record, or the sync after a change): scores plus the cases.
            s.execute("""CREATE TABLE IF NOT EXISTS eval_runs (
                id        bigserial PRIMARY KEY,
                at        timestamptz NOT NULL DEFAULT now(),
                gold_sha  text NOT NULL,
                artifacts int NOT NULL,
                report    jsonb NOT NULL)""")
            _create_signal_tables(s)
            _create_item_counts(s)
            _create_account_tables(s)
            _create_portal_tables(s)

    def ensure_portal_tables(self):
        """Only the portal's tables, and the people table they point at. The portal calls this once before it first
        uses them, so it works right after an upgrade, before the sync job's next cycle runs ensure()."""
        with self.pool.connection() as c:
            s = _Schema(c)
            _create_account_tables(s)
            _create_portal_tables(s)

    def ensure_signal_tables(self):
        """Only the reuse-signal tables, the fetch counts, and what the hint gate adds to the search log when that is
        there. The MCP server calls this when it opens the store, so /hint, /signal and /metrics work right after an
        upgrade, before the sync job's next cycle runs ensure()."""
        with self.pool.connection() as c:
            s = _Schema(c)
            _create_signal_tables(s)
            _create_item_counts(s)
            if s.has_table("searches"):
                _create_held(s)

    def ensure_account_tables(self):
        """Only the tables of tokens, people, roles and the audit, for the same reason as ensure_signal_tables."""
        with self.pool.connection() as c:
            s = _Schema(c)
            _create_account_tables(s)

    # ---------- tokens, people and roles (mcp/accounts.py) ----------
    def account_snapshot(self, issuer: str | None) -> tuple[list[tuple[int, str, bytes]], list[str]]:
        """What every request needs: (id, name, sha256 digest) of each token that is not revoked, and the subjects at
        `issuer` that hold the admin role (none without an issuer)."""
        with self.pool.connection() as c:
            tokens = c.execute("SELECT id, name, digest FROM agent_tokens WHERE revoked_at IS NULL ORDER BY id").fetchall()
            admins = c.execute(
                """SELECT p.subject FROM people p JOIN person_roles r ON r.person = p.id
                   WHERE p.issuer = %s AND r.role = 'admin'""", (issuer,)).fetchall() if issuer else []
        return [(int(i), n, bytes(d)) for i, n, d in tokens], [s for (s,) in admins]

    def portal_snapshot(self, issuer: str) -> tuple[list[str], list[str]]:
        """What the portal checks on each request (accounts.py, with the portal on): the subjects at `issuer` of
        everyone recorded in people, and of those who hold the member role."""
        with self.pool.connection() as c:
            people = c.execute("SELECT subject FROM people WHERE issuer = %s", (issuer,)).fetchall()
            members = c.execute(
                """SELECT p.subject FROM people p JOIN person_roles r ON r.person = p.id
                   WHERE p.issuer = %s AND r.role = 'member'""", (issuer,)).fetchall()
        return [s for (s,) in people], [s for (s,) in members]

    def touch_tokens(self, database: dict[int, float], environment: dict[str, float]) -> None:
        """Last-used times (epoch seconds) of database tokens by id and environment tokens by name; never moves a
        time back."""
        with self.pool.connection() as c, c.transaction():
            for token_id, at in database.items():
                c.execute("UPDATE agent_tokens SET last_used_at = greatest(last_used_at, to_timestamp(%s)) WHERE id = %s",
                          (float(at), int(token_id)))
            for name, at in environment.items():
                c.execute("""INSERT INTO env_token_usage (name, last_used_at) VALUES (%s, to_timestamp(%s))
                             ON CONFLICT (name) DO UPDATE
                             SET last_used_at = greatest(env_token_usage.last_used_at, EXCLUDED.last_used_at)""",
                          (_text(name), float(at)))

    def create_token(self, name: str, digest: bytes, actor: dict, active_max: int) -> int | None:
        """Store a new token's hash under `name` and audit it. None when a token of that name is active, TokenLimit
        when `active_max` tokens are active already. The raw token never reaches this method."""
        with self.pool.connection() as c, c.transaction():
            c.execute("LOCK TABLE agent_tokens IN SHARE ROW EXCLUSIVE MODE")  # the count and the insert as one step
            active = c.execute("SELECT count(*) FROM agent_tokens WHERE revoked_at IS NULL").fetchone()[0]
            if int(active) >= active_max:
                raise TokenLimit(f"there are {active_max} active tokens already; revoke unused ones first")
            who = _actor(c, actor)
            row = c.execute(
                """INSERT INTO agent_tokens (name, digest, created_by_token, created_by_person) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (name) WHERE revoked_at IS NULL DO NOTHING RETURNING id""",
                (name, digest, who[0], who[1])).fetchone()
            if row is None:
                return None
            _audit(c, "token_create", who, target_token=name)
        return int(row[0])

    def revoke_token(self, token_id: int, actor: dict) -> str | None:
        """Revoke a database token and audit it; its name, or None when there is no such active token."""
        with self.pool.connection() as c, c.transaction():
            who = _actor(c, actor)
            row = c.execute(
                """UPDATE agent_tokens SET revoked_at = now(), revoked_by_token = %s, revoked_by_person = %s
                   WHERE id = %s AND revoked_at IS NULL RETURNING name""", (who[0], who[1], int(token_id))).fetchone()
            if row is None:
                return None
            _audit(c, "token_revoke", who, target_token=row[0])
        return row[0]

    def list_tokens(self) -> tuple[list[dict], dict[str, str]]:
        """Every database token, newest first, without its digest; and when each environment token was last used."""
        with self.pool.connection() as c:
            rows = c.execute(
                f"""SELECT t.id, t.name, t.created_at, {_WHO.format(t='t.created_by_token', p='t.created_by_person', alias='cp')},
                           t.last_used_at, t.revoked_at,
                           {_WHO.format(t='t.revoked_by_token', p='t.revoked_by_person', alias='rp')}
                    FROM agent_tokens t
                    LEFT JOIN people cp ON cp.id = t.created_by_person
                    LEFT JOIN people rp ON rp.id = t.revoked_by_person
                    ORDER BY t.revoked_at IS NOT NULL, t.id DESC""").fetchall()
            usage = c.execute("SELECT name, last_used_at FROM env_token_usage").fetchall()
        tokens = [{"id": int(i), "name": n, "created_at": _iso(ca), "created_by": cb, "last_used_at": _iso(lu),
                   "revoked_at": _iso(ra), "revoked_by": rb} for i, n, ca, cb, lu, ra, rb in rows]
        return tokens, {n: _iso(at) for n, at in usage}

    def record_hook_version(self, agent: str, hook: str | None) -> None:
        """The hook `agent` just asked /hint with; only the latest is kept."""
        with self.pool.connection() as c:
            c.execute("""INSERT INTO agent_hooks (agent, hook) VALUES (%s, %s)
                         ON CONFLICT (agent) DO UPDATE SET hook = EXCLUDED.hook, seen_at = now()""", (_text(agent), hook))

    def hook_versions(self) -> dict[str, dict]:
        """By token name: the id of the hook it last ran (None for one that sent none) and when."""
        with self.pool.connection() as c:
            rows = c.execute("SELECT agent, hook, seen_at FROM agent_hooks").fetchall()
        return {agent: {"hook": hook, "seen_at": _iso(at)} for agent, hook, at in rows}

    def record_sign_in(self, issuer: str, subject: str, name: str | None, email: str | None, email_verified: bool,
                       idp_admin: str) -> int:
        """Add or update the person who just signed in; their id."""
        with self.pool.connection() as c:
            row = c.execute(
                """INSERT INTO people (issuer, subject, name, email, email_verified, idp_admin)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (issuer, subject) DO UPDATE SET name = EXCLUDED.name, email = EXCLUDED.email,
                       email_verified = EXCLUDED.email_verified, idp_admin = EXCLUDED.idp_admin, last_sign_in = now()
                   RETURNING id""",
                (issuer, subject, _opt_text(name), _opt_text(email), bool(email_verified), idp_admin)).fetchone()
        return int(row[0])

    def roles_of(self, issuer: str, subject: str) -> set[str]:
        with self.pool.connection() as c:
            rows = c.execute("""SELECT r.role FROM person_roles r JOIN people p ON p.id = r.person
                                WHERE p.issuer = %s AND p.subject = %s""", (issuer, subject)).fetchall()
        return {r for (r,) in rows}

    def list_people(self) -> list[dict]:
        """Everyone who signed in, most recent first, with their roles and, per role, who gave it and when
        (`granted`: {role: {"by", "at"}}; "by" is None when that person was removed since)."""
        with self.pool.connection() as c:
            rows = c.execute(
                """SELECT p.id, p.issuer, p.subject, p.name, p.email, p.email_verified, p.idp_admin, p.first_seen,
                          p.last_sign_in, coalesce(array_agg(r.role ORDER BY r.role) FILTER (WHERE r.role IS NOT NULL), '{}')
                   FROM people p LEFT JOIN person_roles r ON r.person = p.id
                   GROUP BY p.id ORDER BY p.last_sign_in DESC, p.id DESC""").fetchall()
            grants = c.execute(
                f"""SELECT r.person, r.role, r.granted_at,
                           {_WHO.format(t='r.granted_by_token', p='r.granted_by_person', alias='gp')}
                    FROM person_roles r LEFT JOIN people gp ON gp.id = r.granted_by_person""").fetchall()
        granted: dict[int, dict] = {}
        for pid, role, at, by in grants:
            granted.setdefault(int(pid), {})[role] = {"by": by, "at": _iso(at)}
        return [{"id": int(i), "issuer": iss, "subject": sub, "name": n, "email": e, "email_verified": bool(v),
                 "idp_admin": a, "first_seen": _iso(f), "last_sign_in": _iso(ls), "roles": list(roles),
                 "granted": granted.get(int(i), {})}
                for i, iss, sub, n, e, v, a, f, ls, roles in rows]

    def person(self, person_id: int) -> dict | None:
        """One person as list_people shows them, or None."""
        with self.pool.connection() as c:
            row = c.execute("SELECT id, issuer, subject FROM people WHERE id = %s", (int(person_id),)).fetchone()
            if row is None:
                return None
            roles = c.execute("SELECT role FROM person_roles WHERE person = %s", (int(person_id),)).fetchall()
        return {"id": int(row[0]), "issuer": row[1], "subject": row[2], "roles": [r for (r,) in roles]}

    def set_role(self, person_id: int, role: str, grant: bool, actor: dict) -> bool | None:
        """Give (grant=True) or take away a role and audit it. True when something changed, False when the person
        already had (or did not have) it, None when there is no such person."""
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        with self.pool.connection() as c, c.transaction():
            if c.execute("SELECT 1 FROM people WHERE id = %s FOR UPDATE", (int(person_id),)).fetchone() is None:
                return None
            who = _actor(c, actor)
            if grant:
                row = c.execute("""INSERT INTO person_roles (person, role, granted_by_token, granted_by_person)
                                   VALUES (%s, %s, %s, %s) ON CONFLICT (person, role) DO NOTHING RETURNING person""",
                                (int(person_id), role, who[0], who[1])).fetchone()
            else:
                row = c.execute("DELETE FROM person_roles WHERE person = %s AND role = %s RETURNING person",
                                (int(person_id), role)).fetchone()
            if row is None:
                return False
            _audit(c, "role_grant" if grant else "role_revoke", who, target_person=int(person_id), role=role)
        return True

    def forget_person(self, person_id: int, actor: dict) -> bool:
        """Delete a person and their roles. The audit keeps its entries, without the name: they show a removed
        person. False when there is no such person."""
        with self.pool.connection() as c, c.transaction():
            who = _actor(c, actor)
            if who[1] == int(person_id):
                who = (who[0], None)  # the row is about to go; ON DELETE SET NULL would clear it anyway
            row = c.execute("DELETE FROM people WHERE id = %s RETURNING id", (int(person_id),)).fetchone()
            if row is None:
                return False
            _audit(c, "person_forget", who)
        return True

    # ---------- the AI review (review.ReviewSettings) ----------
    def review_settings(self) -> dict | None:
        """What the admin page saved, or None when nothing is. `key_box` is the encrypted key, None without one."""
        with self.pool.connection() as c:
            row = c.execute(
                f"""SELECT s.provider, s.api, s.base_url, s.model, s.key_box, s.updated_at,
                           {_WHO.format(t='s.updated_by_token', p='s.updated_by_person', alias='up')}
                    FROM review_settings s LEFT JOIN people up ON up.id = s.updated_by_person""").fetchone()
        if row is None:
            return None
        return {"provider": row[0], "api": row[1], "base_url": row[2], "model": row[3],
                "key_box": bytes(row[4]) if row[4] is not None else None, "updated_at": _iso(row[5]), "updated_by": row[6]}

    def set_review_settings(self, provider: str, api: str, base_url: str, model: str, key_box: bytes | None,
                            actor: dict) -> None:
        """Save the one row and audit it with the model's name."""
        with self.pool.connection() as c, c.transaction():
            who = _actor(c, actor)
            c.execute("""INSERT INTO review_settings (provider, api, base_url, model, key_box, updated_by_token,
                                                      updated_by_person) VALUES (%s, %s, %s, %s, %s, %s, %s)
                         ON CONFLICT (one) DO UPDATE SET provider = EXCLUDED.provider, api = EXCLUDED.api,
                             base_url = EXCLUDED.base_url, model = EXCLUDED.model, key_box = EXCLUDED.key_box,
                             updated_at = now(), updated_by_token = EXCLUDED.updated_by_token,
                             updated_by_person = EXCLUDED.updated_by_person""",
                      (provider, api, base_url, _text(model), key_box, who[0], who[1]))
            _audit(c, "review_set", who, target_token=_text(model))

    def update_review_model(self, provider: str, api: str, base_url: str, model: str, actor: dict) -> bool:
        """Change the model and keep the saved key, in one statement. False when no key is saved for this address and
        API any more."""
        with self.pool.connection() as c, c.transaction():
            who = _actor(c, actor)
            row = c.execute("""UPDATE review_settings SET provider = %s, model = %s, updated_at = now(),
                                   updated_by_token = %s, updated_by_person = %s
                               WHERE base_url = %s AND api = %s AND key_box IS NOT NULL RETURNING model""",
                            (provider, _text(model), who[0], who[1], base_url, api)).fetchone()
            if row is None:
                return False
            _audit(c, "review_set", who, target_token=row[0])
        return True

    def clear_review_settings(self, actor: dict) -> bool:
        """Delete the row and the key in it, and audit it. False when there was none."""
        with self.pool.connection() as c, c.transaction():
            who = _actor(c, actor)
            row = c.execute("DELETE FROM review_settings RETURNING model").fetchone()
            if row is None:
                return False
            _audit(c, "review_off", who, target_token=row[0])
        return True

    # ---------- who approved or rejected a proposal (the proposals themselves are on the forge) ----------
    def record_proposal(self, action: str, number: int, name: str, actor: dict) -> None:
        with self.pool.connection() as c, c.transaction():
            _audit(c, action, _actor(c, actor), target_token=_text(name), proposal=number)

    def record_shared(self, action: str, what: str, actor: dict) -> None:
        """A shared skill or MCP server that was withdrawn or put back; `what` names it as the audit shows it, for
        example "skill water-garden"."""
        with self.pool.connection() as c, c.transaction():
            _audit(c, action, _actor(c, actor), target_token=_text(what))

    def proposal_handlers(self, numbers: list[int]) -> dict[tuple[int, str], str]:
        """(number, name) -> who handled it last, for the proposals of which that is known."""
        with self.pool.connection() as c:
            rows = c.execute(
                f"""SELECT DISTINCT ON (a.proposal, a.target_token) a.proposal, a.target_token,
                           coalesce({_WHO.format(t='a.actor_token', p='a.actor_person', alias='ap')}, 'a removed person')
                    FROM admin_audit a LEFT JOIN people ap ON ap.id = a.actor_person
                    WHERE a.proposal = ANY(%s) ORDER BY a.proposal, a.target_token, a.id DESC""", (numbers,)).fetchall()
        return {(int(n), name): who for n, name, who in rows}

    def audit(self, limit: int = 100) -> list[dict]:
        """The newest `limit` audit entries (at most AUDIT_MAX)."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= AUDIT_MAX:
            raise ValueError(f"limit must be a whole number from 1 to {AUDIT_MAX}")
        with self.pool.connection() as c:
            rows = c.execute(
                f"""SELECT a.id, a.at, a.action, {_WHO.format(t='a.actor_token', p='a.actor_person', alias='ap')},
                           a.actor_person IS NULL AND a.actor_token IS NULL,
                           a.target_token, coalesce(tp.name, tp.email, tp.subject), a.role
                    FROM admin_audit a
                    LEFT JOIN people ap ON ap.id = a.actor_person
                    LEFT JOIN people tp ON tp.id = a.target_person
                    ORDER BY a.id DESC LIMIT %s""", (limit,)).fetchall()
        out = []
        for i, at, action, actor, actor_gone, target_token, target_person, role in rows:
            # A person target is gone once the person is removed: ON DELETE SET NULL leaves neither id nor name.
            if action in ("review_set", "review_off"):
                target = f"model {target_token}"
            elif action in ("proposal_approve", "proposal_reject"):
                target = f"proposal {target_token}"
            elif action in ("shared_withdraw", "shared_restore"):
                target = target_token
            else:
                target = f"token {target_token}" if target_token is not None else target_person or "a removed person"
            out.append({"id": int(i), "at": _iso(at), "action": action,
                        "actor": "a removed person" if actor_gone else actor, "target": target, "role": role})
        return out

    # ---------- loading ----------
    def loaded_versions(self) -> dict[str, tuple[str, int | None]]:
        """Per loaded repository: (commit sha, indexer version it was loaded from; None before versions were kept)."""
        with self.pool.connection() as c:
            return {k: (s, v) for k, s, v in c.execute("SELECT key, commit_sha, index_version FROM repos").fetchall()}

    def loaded_items(self) -> dict[str, dict[tuple[str, str], tuple[str, str]]]:
        """Per loaded repository what _items gives for its rows."""
        out: dict[str, dict[tuple[str, str], tuple[str, str]]] = {}
        with self.pool.connection() as c:
            for repo, kind, path, name, summary in c.execute("SELECT repo, kind, path, name, summary FROM artifacts").fetchall():
                out.setdefault(repo, {})[(kind, path)] = (name, summary)
        return out

    def drop_items(self, repo: str, items: Iterable[tuple[str, str]]) -> None:
        """Remove these (kind, path) of one repository from the index; their terms go via CASCADE."""
        with self.pool.connection() as c, c.transaction():
            for kind, path in items:
                c.execute("DELETE FROM artifacts WHERE repo = %s AND kind = %s AND path = %s", (repo, kind, path))

    def _secret_items(self, repo: str) -> dict[tuple[str, str], str]:
        """(kind, path) -> kind of secret, for the items of one repository that hold one."""
        with self.pool.connection() as c:
            rows = c.execute("SELECT kind, path, name, summary, coalesce(version, ''), array_to_string(owners, ' '), body"
                             " FROM artifacts WHERE repo = %s", (repo,)).fetchall()
        return {(kind, path): found[0][1] for kind, path, *texts in rows
                if (found := [hit for text in (path, *texts) for hit in share.find_secrets(text or "")[0]])}

    def keep_only(self, scope: Scope | None) -> dict:
        """Remove what the scope does not take (None: that is not known), and every item with a secret from rows that an
        older indexer wrote without looking for one. Needs no forge and no index files. {"dropped": how many
        repositories are out of scope, "items": how many items of the others, "refused": a line for each item with a
        secret, without the value}."""
        done: dict = {"dropped": 0, "items": 0, "refused": []}
        items = self.loaded_items()
        for key, (_, version) in self.loaded_versions().items():
            if scope is not None and not scope.reads(key):
                self.drop_repo(key)
                done["dropped"] += 1
                continue
            if scope is not None and (left_out := [i for i in items.get(key, {}) if not scope.takes(key, *i)]):
                self.drop_items(key, left_out)
                done["items"] += len(left_out)
            if (version or 0) < NO_SECRETS_VERSION and (secret := self._secret_items(key)):
                self.drop_items(key, secret)
                done["refused"] += [f"{key}: {share.redacted(path)[0]} is removed, it holds a secret: {kind}"
                                    for (_, path), kind in secret.items()]
        return done

    def replace_repo(self, key: str, sha: str, rows: list[dict], index_version: int | None = None,
                     initial: bool = False):
        """Swap all artifacts of one repository in one transaction: searchers never see half a repo. artifact_seen
        notes each artifact the first time it is loaded and each change of its content (artifact_digest); `initial`
        marks the first load into an empty index, which the news leaves out."""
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
                c.execute("""INSERT INTO artifact_seen (repo, kind, path, digest, initial) VALUES (%s,%s,%s,%s,%s)
                             ON CONFLICT (repo, kind, path) DO UPDATE SET digest = EXCLUDED.digest, changed_at = now()
                             WHERE artifact_seen.digest <> EXCLUDED.digest""",
                          (key, r["kind"], r["path"], artifact_digest(r), initial))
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
        indexer found its older rows safe to keep) keeps its rows and is listed in `stale`, and so is one that
        "unknown" leaves open (state.json was lost, and the indexer cannot tell yet whether it is gone); any other
        repository that is loaded but not in "repos" is dropped. Afterwards the search log is pruned to
        COMMONBOOK_SEARCH_RETENTION_DAYS.

        Nothing stays that the indexer's Scope ("found" and "shared" in state.json) does not take, and no item with a
        secret, also not of a repository that keeps its older rows (keep_only). A repository is reloaded when its index
        file holds other items than the database: with another scope the indexer finds other items at the same commit.
        """
        state = json.loads((index_dir / "state.json").read_text())
        wanted: dict[str, str] = state.get("repos", {})
        kept = state.get("kept")
        kept = {k for k in kept if isinstance(k, str)} if isinstance(kept, dict) else set()
        version = state.get("_version")
        version = version if isinstance(version, int) and not isinstance(version, bool) else None
        scope = None  # an index file from before there was one: take it as it is
        if isinstance(state.get("found"), list) and isinstance(state.get("shared"), str):
            scope = Scope(state["shared"], tuple(state["found"]))
            wanted = {key: sha for key, sha in wanted.items() if scope.reads(key)}
        have = self.loaded_versions()
        loaded = self.loaded_items()
        with self.pool.connection() as c:
            initial = not c.execute("SELECT EXISTS (SELECT 1 FROM artifact_seen)").fetchone()[0]
        stats: dict = {"loaded": 0, "unchanged": 0, "dropped": 0, "artifacts": 0, "failed": [], "stale": [],
                       "searches_pruned": 0}
        files: dict[str, list[dict]] = {}
        broken: set[str] = set()
        for f in sorted(index_dir.glob("*.jsonl")):
            try:
                rows = [json.loads(x) for x in _lines(f.read_text(encoding="utf-8"))]
                if rows:
                    files[rows[0]["repo"]] = [r for r in rows if scope is None or scope.takes(r["repo"], r["kind"], r["path"])]
            except (OSError, ValueError, KeyError, TypeError) as e:
                broken.update(_repo_keys(f))
                stats["failed"].append(f"{f.name}: unreadable index file ({type(e).__name__})")
        for key, sha in wanted.items():
            rows = files.get(key, [])
            # An empty file does not say whose it is, so it is looked up by name; no file at all says nothing.
            read = key in files or (index_dir / index_file(key)).exists()
            same = key in broken or not read or _items(rows) == loaded.get(key, {})
            if not force and have.get(key) == (sha, version) and same:
                stats["unchanged"] += 1
                continue
            if key in broken:
                continue  # already reported; keep what is loaded
            try:
                self.replace_repo(key, sha, rows, version, initial=initial)
            except Exception as e:  # one bad repository must not stop the others (the transaction rolled back)
                stats["failed"].append(f"{key}: {type(e).__name__}: {str(e)[:300]}")
                continue
            stats["loaded"] += 1
            stats["artifacts"] += len(rows)
        for key in set(have) - set(wanted):
            if scope is not None and not scope.reads(key):
                continue  # keep_only drops it
            if key in kept:
                stats["stale"].append(f"{key}: kept its rows from index version {have[key][1]}; it failed to reindex")
                continue
            if _may_exist(state.get("unknown"), key, have[key][1]):
                stats["stale"].append(f"{key}: kept its rows from index version {have[key][1]}; state.json was lost and "
                                      "this repository has not been read since")
                continue
            self.drop_repo(key)
            stats["dropped"] += 1
        left_out = self.keep_only(scope)
        stats["dropped"] += left_out["dropped"]
        stats["stale"] += left_out["refused"]
        pruned = self.prune()
        stats["failed"] += pruned.pop("failed")
        return {**stats, **pruned}

    def prune(self) -> dict:
        """Delete the searches, reuse signals and item counts that are past their retention: how many of each, None for one that
        failed, and why in `failed`. Never raises: this is housekeeping, no reason to fail a load. The sync also calls
        this after a cycle that failed, when the tables may not be there yet: then there is nothing to delete."""
        from psycopg.errors import UndefinedTable

        out: dict = {"failed": []}
        for key, what, run in (("searches_pruned", "search log", self.prune_searches),
                               ("signals_pruned", "signal", self.prune_hint_signals),
                               ("counts_pruned", "count", self.prune_counts)):
            try:
                out[key] = run()
            except UndefinedTable:
                out[key] = 0
            except Exception as e:
                out[key] = None
                out["failed"].append(f"{what} retention: {type(e).__name__}: {str(e)[:300]}")
        return out

    def prune_searches(self, days: int | None = None) -> int:
        """Delete searches older than `days` (default: retention_days(); 0 deletes nothing). Returns how many.

        The deleted rows are first added to search_totals and search_held_totals, so usage() keeps counting them."""
        days = retention_days() if days is None else days
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            raise ValueError(f"days must be 0 or a positive whole number, not {days!r}")
        if days == 0:
            return 0
        with self.pool.connection() as c, c.transaction():
            rows = c.execute(
                """WITH gone AS (DELETE FROM searches WHERE at < now() - make_interval(days => %s::int)
                                 RETURNING agent, held)
                   SELECT coalesce(agent, ''), held, count(*) FROM gone GROUP BY 1, 2""", (days,)).fetchall()
            for agent, held, n in rows:
                c.execute("""INSERT INTO search_totals (agent, pruned) VALUES (%s, %s)
                             ON CONFLICT (agent) DO UPDATE SET pruned = search_totals.pruned + EXCLUDED.pruned""",
                          (agent, int(n)))
                if held is not None:
                    c.execute("""INSERT INTO search_held_totals (agent, reason, pruned) VALUES (%s, %s, %s)
                                 ON CONFLICT (agent, reason) DO UPDATE SET pruned = search_held_totals.pruned + EXCLUDED.pruned""",
                              (agent, held, int(n)))
        return sum(int(n) for _, _, n in rows)

    def prune_hint_signals(self, days: int | None = None) -> int:
        """Delete reuse signals older than `days` (default: retention_days(), the same as the search log; 0 deletes
        nothing). The deleted rows are first added to hint_signal_totals, so usage() keeps counting them."""
        days = retention_days() if days is None else days
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            raise ValueError(f"days must be 0 or a positive whole number, not {days!r}")
        if days == 0:
            return 0
        with self.pool.connection() as c, c.transaction():
            rows = c.execute(
                """WITH gone AS (DELETE FROM hint_signals WHERE at < now() - make_interval(days => %s::int)
                                 RETURNING agent, event)
                   SELECT coalesce(agent, ''), event, count(*) FROM gone GROUP BY 1, 2""", (days,)).fetchall()
            for agent, event, n in rows:
                c.execute("""INSERT INTO hint_signal_totals (agent, event, pruned) VALUES (%s, %s, %s)
                             ON CONFLICT (agent, event) DO UPDATE SET pruned = hint_signal_totals.pruned + EXCLUDED.pruned""",
                          (agent, event, int(n)))
        return sum(int(n) for _, _, n in rows)

    def prune_counts(self, days: int | None = None) -> int:
        """Delete item counts older than `days` (default: retention_days(), the same as the search log; 0 deletes
        nothing); returns how many fetches and starts. They are first added to item_totals, without the item and the
        day."""
        days = retention_days() if days is None else days
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            raise ValueError(f"days must be 0 or a positive whole number, not {days!r}")
        if days == 0:
            return 0
        with self.pool.connection() as c, c.transaction():
            rows = c.execute(
                """WITH gone AS (DELETE FROM item_counts WHERE day < (now() AT TIME ZONE 'UTC')::date - %s::int
                                 RETURNING agent, event, kind, n)
                   SELECT agent, event, kind, sum(n) FROM gone GROUP BY 1, 2, 3""", (days,)).fetchall()
            for agent, event, kind, n in rows:
                c.execute("""INSERT INTO item_totals (agent, event, kind, pruned) VALUES (%s, %s, %s, %s)
                             ON CONFLICT (agent, event, kind)
                             DO UPDATE SET pruned = item_totals.pruned + EXCLUDED.pruned""",
                          (agent, event, kind, int(n)))
        return sum(int(row[3]) for row in rows)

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
                      agent: str | None = None, held: str | None = None, left_out: Sequence[dict] = ()) -> int:
        """Record one find_existing call or hint: what was asked, by whom, the top hits shown and how long it took.
        `held` is why the hint gate held something back; what it held follows the hits, marked "held"."""
        top = [{f: h.get(f) for f in SEARCH_HIT_FIELDS} for h in hits[:SEARCH_HITS_KEPT]]
        top += [{**{f: h.get(f) for f in SEARCH_HIT_FIELDS}, "held": True} for h in left_out[:SEARCH_HITS_KEPT]]
        intent = clean_intent(intent)  # NUL would make Postgres refuse the row, and the search would go unlogged
        agent = _CONTROL.sub("", agent or "").strip() or None
        with self.pool.connection() as c:
            # The column is named only when it is needed: other searches are logged also before it is there.
            row = c.execute(
                f"INSERT INTO searches (agent, intent, k, kinds, hits, ms{', held' if held else ''})"
                f" VALUES (%s,%s,%s,%s,%s::jsonb,%s{',%s' if held else ''}) RETURNING id",
                (agent, intent, int(k), kinds, json.dumps(top), int(ms), *([held] if held else []))).fetchone()
        return int(row[0])

    def record_item(self, event: str, kind: str, name: str, agent: str | None = None) -> None:
        """Count one fetch ("fetched") or start ("started") of a shared item. `agent` is the caller identity from the
        transport, never from the request. The caller has checked that the item is a shared one."""
        agent = _CONTROL.sub("", agent or "").strip()
        with self.pool.connection() as c:
            c.execute("""INSERT INTO item_counts (day, agent, event, kind, name, n)
                         VALUES ((now() AT TIME ZONE 'UTC')::date, %s, %s, %s, %s, 1)
                         ON CONFLICT (day, agent, event, kind, name) DO UPDATE SET n = item_counts.n + 1""",
                      (agent, event, kind, name))

    def skills_at(self, path: str) -> list[dict]:
        """repo, path and name of the indexed skills at exactly this path, one per repository that has it."""
        with self.pool.connection() as c:
            rows = c.execute("SELECT repo, path, name FROM artifacts WHERE kind = 'skill' AND path = %s", (path,)).fetchall()
        return [{"repo": r, "path": p, "name": n} for r, p, n in rows]

    def record_hint_signals(self, event: str, session: str, hits: list[dict], via: str | None = None,
                            agent: str | None = None) -> int:
        """Record one reuse signal from the hook; returns how many hits were new. Idempotent: a hit counts once per
        (event, session). A used hit also counts as shown, so used never exceeds shown when a shown signal was lost.

        `agent` is the caller identity from the transport (token name), never from the request body.
        """
        hits = check_signal(event, session, hits, via)
        agent = _CONTROL.sub("", agent or "").strip() or None
        rows = [(event, h, via, h.get("seconds")) for h in hits]
        if event == "used":
            rows += [("shown", h, None, None) for h in hits]
        new = 0
        with self.pool.connection() as c:
            for ev, h, v, seconds in rows:
                row = c.execute(
                    """INSERT INTO hint_signals (event, agent, session, repo, kind, path, via, seconds)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (event, session, repo, kind, path) DO NOTHING RETURNING id""",
                    (ev, agent, session, h["repo"], h["kind"], h["path"], v, seconds)).fetchone()
                if row is not None and ev == event:
                    new += 1
        return new

    def hint_report(self, days: int = 7, top: int = 10) -> dict:
        """Reuse over the last `days` days: hits shown and used per agent and in total, and the `top` most used
        artifacts with how often each was shown. `ratio` is used/shown, None when nothing was shown. `held`: on how
        many prompts the hint gate held something back, per reason, as far back as the search log goes. `fetched`: how
        often agents fetched each shared item with get_skill or get_mcp, and how many agents did. `started`: the same for
        starts of an installed copy of a shared skill."""
        for name, value in (("days", days), ("top", top)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive whole number, not {value!r}")
        with self.pool.connection() as c:
            per_agent = c.execute(
                """SELECT coalesce(agent, ''), count(*) FILTER (WHERE event = 'shown'), count(*) FILTER (WHERE event = 'used')
                   FROM hint_signals WHERE at >= now() - make_interval(days => %s::int) GROUP BY 1 ORDER BY 1""",
                (days,)).fetchall()
            most_used = c.execute(
                """SELECT repo, kind, path, count(*) FILTER (WHERE event = 'used') AS used,
                          count(*) FILTER (WHERE event = 'shown') AS shown
                   FROM hint_signals WHERE at >= now() - make_interval(days => %s::int)
                   GROUP BY repo, kind, path HAVING count(*) FILTER (WHERE event = 'used') > 0
                   ORDER BY used DESC, shown DESC, repo, kind, path LIMIT %s""", (days, top)).fetchall()
            held = c.execute(
                """SELECT held, count(*) FROM searches WHERE held IS NOT NULL
                   AND at >= now() - make_interval(days => %s::int) GROUP BY 1 ORDER BY 2 DESC, 1""", (days,)).fetchall()
            fetched, started = (c.execute(
                """SELECT kind, name, sum(n), count(DISTINCT agent) FROM item_counts
                   WHERE event = %s AND day > (now() AT TIME ZONE 'UTC')::date - %s::int
                   GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2 LIMIT %s""", (event, days, top)).fetchall()
                for event in ("fetched", "started"))
        agents = [{"agent": a or "unknown", "shown": int(s), "used": int(u), "ratio": _ratio(int(u), int(s))}
                  for a, s, u in per_agent]
        shown, used = sum(a["shown"] for a in agents), sum(a["used"] for a in agents)
        return {"days": days, "agents": agents,
                "total": {"shown": shown, "used": used, "ratio": _ratio(used, shown)},
                "top_used": [{"repo": r, "kind": k, "path": p, "used": int(u), "shown": int(s)}
                             for r, k, p, u, s in most_used],
                "held": [{"reason": r, "prompts": int(n)} for r, n in held],
                "fetched": [{"kind": k, "name": m, "fetches": int(n), "agents": int(a)} for k, m, n, a in fetched],
                "started": [{"kind": k, "name": m, "starts": int(n), "agents": int(a)} for k, m, n, a in started]}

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
        agent, reuse signals per agent and event, fetches and starts per agent, event and kind, and prompts of which the
        hint gate held something back per agent and reason. What the retention removed still counts (search_totals,
        hint_signal_totals, search_held_totals, item_totals), so the counts only grow."""
        with self.pool.connection() as c:
            kinds = c.execute("SELECT kind, count(*) FROM artifacts GROUP BY kind").fetchall()
            searches = c.execute(
                """SELECT agent, sum(n) FROM (
                       SELECT coalesce(agent, '') AS agent, count(*) AS n FROM searches GROUP BY 1
                       UNION ALL SELECT agent, pruned FROM search_totals) u GROUP BY agent""").fetchall()
            events = c.execute("SELECT coalesce(agent, ''), outcome, count(*) FROM events GROUP BY 1, 2").fetchall()
            signals = c.execute(
                """SELECT agent, event, sum(n) FROM (
                       SELECT coalesce(agent, '') AS agent, event, count(*) AS n FROM hint_signals GROUP BY 1, 2
                       UNION ALL SELECT agent, event, pruned FROM hint_signal_totals) u GROUP BY agent, event""").fetchall()
            held = c.execute(
                """SELECT agent, reason, sum(n) FROM (
                       SELECT coalesce(agent, '') AS agent, held AS reason, count(*) AS n FROM searches
                       WHERE held IS NOT NULL GROUP BY 1, 2
                       UNION ALL SELECT agent, reason, pruned FROM search_held_totals) u GROUP BY agent, reason""").fetchall()
            items = c.execute(
                """SELECT agent, event, kind, sum(n) FROM (
                       SELECT agent, event, kind, n FROM item_counts
                       UNION ALL SELECT agent, event, kind, pruned FROM item_totals) u
                   GROUP BY agent, event, kind""").fetchall()
        return {"artifacts": {k: int(n) for k, n in kinds},
                "searches": {a: int(n) for a, n in searches},
                "outcomes": [(a, o, int(n)) for a, o, n in events],
                "hint_signals": [(a, e, int(n)) for a, e, n in signals],
                "held": [(a, r, int(n)) for a, r, n in held],
                "items": [(a, e, k, int(n)) for a, e, k, n in items]}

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

    # ---------- the portal ----------
    _ROW_COLS = ("repo", "kind", "path", "name", "summary", "owners", "owner_source", "version", "last_commit",
                 "commit_sha", "web_url")

    def _rows(self, sql: str, args: dict, extra: tuple[str, ...] = ()) -> list[dict]:
        cols = self._ROW_COLS + extra
        with self.pool.connection() as c:
            rows = c.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(zip(cols, r))
            for k in ("last_commit", "at"):
                if k in d and d[k] is not None:
                    d[k] = d[k].isoformat()
            out.append(d)
        return out

    def browse(self, kinds: list[str] | None = None, offset: int = 0, limit: int = 20) -> list[dict]:
        """Indexed artifacts in name order (case ignored), for people browsing without a search."""
        for name, value in (("offset", offset), ("limit", limit)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be 0 or a positive whole number")
        where = "WHERE kind = ANY(%(kinds)s)" if kinds else ""
        return self._rows(f"""SELECT {', '.join(self._ROW_COLS)} FROM artifacts {where}
                              ORDER BY lower(name), repo, kind, path OFFSET %(offset)s LIMIT %(limit)s""",
                          {"kinds": kinds, "offset": offset, "limit": limit})

    def artifact(self, repo: str, kind: str, path: str) -> dict | None:
        """One indexed artifact by its key, without its text; None when it is not in the index."""
        rows = self._rows(f"SELECT {', '.join(self._ROW_COLS)} FROM artifacts WHERE repo = %(repo)s AND kind = %(kind)s"
                          " AND path = %(path)s", {"repo": repo, "kind": kind, "path": path})
        return rows[0] if rows else None

    def items_of(self, repo: str) -> set[tuple[str, str]]:
        """(kind, path) of everything indexed of one repository, by its key in lower case."""
        with self.pool.connection() as c:
            return set(c.execute("SELECT kind, path FROM artifacts WHERE lower(repo) = %s", (repo,)).fetchall())

    def news(self, days: int = 30, limit: int = 50) -> list[dict]:
        """Artifacts that are new (first loaded) or updated (their content changed) in the last `days` days, newest
        first: each row has `event` ("new" or "updated") and `at`. Only artifacts still in the index; the first load
        of an empty index is left out."""
        for name, value in (("days", days), ("limit", limit)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive whole number")
        cols = ", ".join(f"a.{c}" for c in self._ROW_COLS)
        return self._rows(
            f"""SELECT {cols}, e.event, e.at FROM artifacts a
                JOIN LATERAL (
                    SELECT CASE WHEN s.changed_at > s.first_seen THEN 'updated' ELSE 'new' END AS event,
                           s.changed_at AS at
                    FROM artifact_seen s
                    WHERE s.repo = a.repo AND s.kind = a.kind AND s.path = a.path
                      AND s.changed_at >= now() - make_interval(days => %(days)s::int)
                      AND NOT (s.initial AND s.changed_at = s.first_seen)) e ON true
                ORDER BY e.at DESC, a.id LIMIT %(limit)s""", {"days": days, "limit": limit}, ("event", "at"))

    def confirm_guideline(self, issuer: str, subject: str, name: str | None, guideline: str, version: str) -> str:
        """Record that the person (issuer, subject) confirmed this version of a guideline; returns when (ISO 8601).
        Confirming the same version again keeps the first time. A person without a row (the sign-in could not record
        them) gets one, as the admin page's changes do."""
        issuer, subject, guideline, version = check_confirmation(issuer, subject, guideline, version)
        with self.pool.connection() as c, c.transaction():
            c.execute("""INSERT INTO people (issuer, subject, name) VALUES (%s, %s, %s)
                         ON CONFLICT (issuer, subject) DO NOTHING""", (issuer, subject, _opt_text(name or None)))
            person = c.execute("SELECT id FROM people WHERE issuer = %s AND subject = %s",
                               (issuer, subject)).fetchone()[0]
            c.execute("""INSERT INTO guideline_confirmations (person, guideline, version) VALUES (%s, %s, %s)
                         ON CONFLICT (person, guideline, version) DO NOTHING""", (person, guideline, version))
            row = c.execute("""SELECT at FROM guideline_confirmations WHERE person = %s AND guideline = %s
                               AND version = %s""", (person, guideline, version)).fetchone()
        return row[0].isoformat()

    def confirmations_of(self, issuer: str, subject: str) -> list[dict]:
        """What one person confirmed: guideline, version and when, newest first."""
        with self.pool.connection() as c:
            rows = c.execute("""SELECT g.guideline, g.version, g.at FROM guideline_confirmations g
                                JOIN people p ON p.id = g.person WHERE p.issuer = %s AND p.subject = %s
                                ORDER BY g.at DESC, g.id DESC""", (issuer, subject)).fetchall()
        return [{"guideline": g, "version": v, "at": at.isoformat()} for g, v, at in rows]

    def confirmations(self, limit: int = 10000) -> list[dict]:
        """Every confirmation, newest first, for an administrator: the person (id, subject, current name and e-mail),
        guideline, version and when."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive whole number")
        with self.pool.connection() as c:
            rows = c.execute("""SELECT p.id, p.subject, p.name, p.email, g.guideline, g.version, g.at
                                FROM guideline_confirmations g JOIN people p ON p.id = g.person
                                ORDER BY g.at DESC, g.id DESC LIMIT %s""", (limit,)).fetchall()
        return [{"person": int(i), "subject": s, "name": n or "", "email": e, "guideline": g, "version": v,
                 "at": at.isoformat()} for i, s, n, e, g, v, at in rows]

    # ---------- search ----------
    def skills_named(self, names: list[str]) -> list[dict]:
        """The indexed skills whose name is one of `names`, case and surrounding whitespace ignored; the most
        recently changed first, so the caller's first row per name is the freshest copy. `sim` is None: this is
        a lookup by name, not a search."""
        wanted = sorted({n.strip().lower() for n in names if isinstance(n, str) and n.strip()})
        if not wanted:
            return []
        cols = ["repo", "kind", "path", "name", "summary", "owners", "owner_source", "version", "last_commit",
                "commit_sha", "web_url"]
        sql = f"""SELECT {', '.join(cols)} FROM artifacts
                  WHERE kind = 'skill' AND lower(btrim(name)) = ANY(%(names)s)
                  ORDER BY last_commit DESC NULLS LAST, id"""
        with self.pool.connection() as c:
            rows = c.execute(sql, {"names": wanted}).fetchall()
        out = []
        for r in rows:
            d = dict(zip(cols, r))
            d["last_commit"] = d["last_commit"].isoformat() if d["last_commit"] else None
            d["sim"] = None
            out.append(d)
        return out

    def names(self, kinds: list[str] | None = None) -> list[str]:
        """The different names in the index, in lower case as search() compares them, so that results.names_like can
        compare them with what somebody typed. At most NAMES_MAX, and none longer than NAME_CHARS_MAX."""
        kind_where = "AND kind = ANY(%(kinds)s)" if kinds else ""
        with self.pool.connection() as c:
            rows = c.execute(f"""SELECT DISTINCT lower(btrim(name)) FROM artifacts
                                 WHERE length(name) <= %(chars)s {kind_where} ORDER BY 1 LIMIT %(most)s""",
                             {"kinds": kinds, "chars": NAME_CHARS_MAX, "most": NAMES_MAX}).fetchall()
        return [r[0] for r in rows]

    def search(self, q: str, k: int = 5, kinds: list[str] | None = None, min_sim: float = 0.0,
               names: Sequence[str] = (), aside: Sequence[str] = ()) -> list[dict]:
        """The rows of the k best distinct artifacts, best artifact first, every copy of each one included. Copies are
        grouped before the ranking (the rule of results.group), so they take no places from other artifacts.

        With `min_sim` above 0 the artifacts at or above that similarity, and those called one of `names` (lower case),
        come first; the rest follows with the closest first. The caller drops the rest: then nothing below the floor
        takes the place of something above it, and when nothing passes, the first row has the best score there is.

        With `aside` (folder names, lower case) the artifacts below such a folder are ranked and cut to k on their own,
        after the others, and every row says in `aside` which of the two it is. They take no places from the others.

        OtherModel when the index was built with other models: the similarities would mean nothing. It is looked up on
        each search, because the sync can rebuild the index while this process runs."""
        dq, sq = embed.embed_query(q)
        kind_where = "WHERE kind = ANY(%(kinds)s)" if kinds else ""
        # The folders above the item: the path without its last part.
        in_aside = "string_to_array(lower(regexp_replace(path, '/?[^/]*/?$', '')), '/') && %(aside)s::text[]" if aside else "false"
        sql = f"""
        WITH a AS MATERIALIZED (
            SELECT id, path, kind, lower(btrim(name)) AS name, embedding <=> %(v)s::vector AS dist,
                   lower(btrim(regexp_replace(summary, '\\s+', ' ', 'g'))) AS summary, {in_aside} AS aside
            FROM artifacts {kind_where}),
        qt AS (SELECT DISTINCT unnest(%(toks)s::bigint[]) AS tok),
        idf AS (
            SELECT qt.tok, ln((nn.n - df.n + 0.5) / (df.n + 0.5) + 1) AS idf
            FROM qt CROSS JOIN (SELECT count(*)::float8 AS n FROM artifacts) nn
            CROSS JOIN LATERAL (SELECT count(*)::float8 AS n FROM artifact_terms WHERE token = qt.tok) df),
        s AS (
            SELECT tt.artifact AS id, sum(idf.idf * tt.w) AS score
            FROM idf JOIN artifact_terms tt ON tt.token = idf.tok GROUP BY tt.artifact),
        g AS (
            SELECT kind, name, summary, CASE WHEN summary = '' THEN lower(regexp_replace(rtrim(path, '/'), '^.*/', ''))
                                             ELSE '' END AS file, aside,
                   array_agg(id) AS ids, min(dist) AS dist, max(s.score) AS words
            FROM a LEFT JOIN s USING (id) GROUP BY 1, 2, 3, 4, 5),
        r AS (
            SELECT *, round((1 - dist)::numeric, 4) >= %(floor)s OR name = ANY(%(names)s::text[]) AS passes,
                   row_number() OVER (PARTITION BY aside ORDER BY dist, name, kind, summary, file) AS dr,
                   row_number() OVER (PARTITION BY aside ORDER BY words DESC NULLS LAST, name, kind, summary, file) AS br
            FROM g),
        f AS (
            SELECT *, CASE WHEN dr <= %(n)s THEN 1.0 / (dr + %(rrf)s) ELSE 0 END
                      + CASE WHEN br <= %(n)s AND words IS NOT NULL THEN 1.0 / (br + %(rrf)s) ELSE 0 END
                      + CASE WHEN dr = 1 AND 1 - dist >= %(rescue)s THEN 1.0 / (1 + %(rrf)s) ELSE 0 END AS fused
            FROM r),
        t AS (
            SELECT ids, fused, aside, row_number() OVER (
                PARTITION BY aside ORDER BY passes DESC, CASE WHEN passes THEN 0 ELSE dist END, fused DESC, dr) AS place
            FROM f)
        SELECT t.fused, x.repo, x.kind, x.path, x.name, x.summary, x.owners, x.owner_source, x.version,
               x.last_commit, x.commit_sha, x.web_url, 1 - (x.embedding <=> %(v)s::vector) AS sim, t.aside
        FROM t JOIN artifacts x ON x.id = ANY(t.ids) WHERE t.place <= %(k)s ORDER BY t.aside, t.place, x.repo, x.path"""
        args = {"v": embed.vec_literal(dq), "n": max(k * 12, 20), "toks": [int(x) for x in sq.indices.tolist()],
                "rrf": RRF_K, "k": k, "kinds": kinds, "rescue": RESCUE_SIM, "names": list(names), "aside": list(aside),
                "floor": min_sim if min_sim > 0 else -2.0}  # -2: below every cosine, so everything passes
        cols = ["score", "repo", "kind", "path", "name", "summary", "owners", "owner_source", "version",
                "last_commit", "commit_sha", "web_url", "sim", "aside"]
        with self.pool.connection() as c:
            built = c.execute("SELECT dense_model, sparse_model FROM cb_meta").fetchone()
            if built is not None and tuple(built[:2]) != (embed.DENSE_MODEL, embed.SPARSE_MODEL):
                why = (f"the index was built with {built[0]}/{built[1]} and this process uses {embed.DENSE_MODEL}/"
                       f"{embed.SPARSE_MODEL}: give the server and the sync the same COMMONBOOK_DENSE_MODEL and "
                       "COMMONBOOK_SPARSE_MODEL")
                log.error("search refused: %s", why)  # the callers log the kind of error only
                raise OtherModel(why)
            rows = c.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(zip(cols, r))
            d["score"] = round(float(d["score"]), 4)
            d["sim"] = round(float(d["sim"]), 4) if d["sim"] is not None else None
            if not aside:
                del d["aside"]
            d["last_commit"] = d["last_commit"].isoformat() if d["last_commit"] else None
            out.append(d)
        return out
