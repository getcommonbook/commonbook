# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tokens, people, roles and the audit on the admin page (mcp/accounts.py), against an in-memory store.

The SQL of db/store.py is tested against a real Postgres in test_store.py (COMMONBOOK_TEST_DSN)."""
from __future__ import annotations

import itertools
import json
import logging
import re
from datetime import UTC, datetime

import pytest
from starlette.testclient import TestClient
from test_oidc import ADMIN, PUBLIC, USER, FakeIdP, _env, _sign_in
from test_share import SKILL, FakeGitea

from commonbook.db.store import ROLES, TokenLimit
from commonbook.mcp import accounts as acc
from commonbook.mcp import oidc
from commonbook.mcp import server as srv
from commonbook.sources import share

ALICE = "alice-token-0123456789abcdef-0123456789"  # an administrator's environment token
BOB = "bob-token-fedcba9876543210-9876543210"  # an environment token, not an administrator
PAGE = {"Origin": PUBLIC, "Content-Type": "application/json"}


def _as(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


class FakeAccountStore:
    """What db.store.Store does for accounts, in memory, with the same answers. `down` makes every call fail."""

    def __init__(self):
        self.down = False
        self.people: dict[int, dict] = {}
        self.roles: dict[int, set[str]] = {}
        self.grants: dict[tuple[int, str], tuple] = {}  # (person, role) -> (who, at)
        self.tokens: dict[int, dict] = {}
        self.env_usage: dict[str, str] = {}
        self.hooks: dict[str, dict] = {}
        self.entries: list[dict] = []
        self.touches: list[tuple[dict, dict]] = []
        self.snapshots = 0
        self._ids = itertools.count(1)

    def _up(self) -> None:
        if self.down:
            raise RuntimeError("the database is down")

    def skills_named(self, names):
        return []

    def _person_id(self, issuer, subject):
        return next((i for i, p in self.people.items() if (p["issuer"], p["subject"]) == (issuer, subject)), None)

    def _actor(self, actor):
        if actor.get("token"):
            return ("token " + actor["token"], None)
        pid = self._person_id(actor["issuer"], actor["subject"])
        if pid is None:
            pid = self.record_sign_in(actor["issuer"], actor["subject"], actor.get("name"), None, False, "")
        return (None, pid)

    def _audit(self, action, who, target_token=None, target_person=None, role=None, proposal=None):
        self.entries.append({"action": action, "actor": who, "target_token": target_token, "proposal": proposal,
                             "target_person": target_person, "role": role, "at": _now()})

    def account_snapshot(self, issuer):
        self._up()
        self.snapshots += 1
        tokens = [(i, t["name"], t["digest"]) for i, t in sorted(self.tokens.items()) if t["revoked_at"] is None]
        admins = [p["subject"] for i, p in self.people.items() if p["issuer"] == issuer and "admin" in self.roles.get(i, ())]
        return tokens, admins

    def touch_tokens(self, database, environment):
        self._up()
        self.touches.append((dict(database), dict(environment)))
        for i, at in database.items():
            self.tokens[i]["last_used_at"] = datetime.fromtimestamp(at, UTC).isoformat()
        for name, at in environment.items():
            self.env_usage[name] = datetime.fromtimestamp(at, UTC).isoformat()

    def create_token(self, name, digest, actor, active_max):
        self._up()
        if sum(1 for t in self.tokens.values() if t["revoked_at"] is None) >= active_max:
            raise TokenLimit(f"there are {active_max} active tokens already; revoke unused ones first")
        if any(t["name"] == name and t["revoked_at"] is None for t in self.tokens.values()):
            return None
        who = self._actor(actor)
        token_id = next(self._ids)
        self.tokens[token_id] = {"name": name, "digest": digest, "created_at": _now(), "created_by": who,
                                 "last_used_at": None, "revoked_at": None, "revoked_by": None}
        self._audit("token_create", who, target_token=name)
        return token_id

    def revoke_token(self, token_id, actor):
        self._up()
        token = self.tokens.get(token_id)
        if token is None or token["revoked_at"] is not None:
            return None
        who = self._actor(actor)
        token.update(revoked_at=_now(), revoked_by=who)
        self._audit("token_revoke", who, target_token=token["name"])
        return token["name"]

    def _who(self, who):
        if who is None:
            return None
        if who[0]:
            return who[0]
        p = self.people.get(who[1])
        return None if p is None else (p["name"] or p["email"] or p["subject"])

    def list_tokens(self):
        self._up()
        rows = [{"id": i, "name": t["name"], "created_at": t["created_at"], "created_by": self._who(t["created_by"]),
                 "last_used_at": t["last_used_at"], "revoked_at": t["revoked_at"], "revoked_by": self._who(t["revoked_by"])}
                for i, t in sorted(self.tokens.items(), key=lambda kv: (kv[1]["revoked_at"] is not None, -kv[0]))]
        return rows, dict(self.env_usage)

    def record_hook_version(self, agent, hook):
        self._up()
        self.hooks[agent] = {"hook": hook, "seen_at": _now()}

    def hook_versions(self):
        self._up()
        return {agent: dict(seen) for agent, seen in self.hooks.items()}

    def record_sign_in(self, issuer, subject, name, email, email_verified, idp_admin):
        self._up()
        pid = self._person_id(issuer, subject)
        if pid is None:
            pid = 1000 + len(self.people) + len(self.entries)
            while pid in self.people:
                pid += 1
            self.people[pid] = {"issuer": issuer, "subject": subject, "first_seen": _now()}
        self.people[pid].update(name=name, email=email, email_verified=bool(email_verified), idp_admin=idp_admin,
                                last_sign_in=_now())
        return pid

    def roles_of(self, issuer, subject):
        self._up()
        pid = self._person_id(issuer, subject)
        return set(self.roles.get(pid, ())) if pid is not None else set()

    def list_people(self):
        self._up()
        return [{"id": i, **p, "roles": sorted(self.roles.get(i, ())),
                 "granted": {r: {"by": self._who(self.grants[(i, r)][0]), "at": self.grants[(i, r)][1]}
                             for r in sorted(self.roles.get(i, ()))}}
                for i, p in sorted(self.people.items(), key=lambda kv: kv[1]["last_sign_in"], reverse=True)]

    def person(self, person_id):
        self._up()
        p = self.people.get(person_id)
        return None if p is None else {"id": person_id, "issuer": p["issuer"], "subject": p["subject"],
                                       "roles": sorted(self.roles.get(person_id, ()))}

    def set_role(self, person_id, role, grant, actor):
        self._up()
        if role not in ROLES:
            raise ValueError("role")
        if person_id not in self.people:
            return None
        who = self._actor(actor)
        held = self.roles.setdefault(person_id, set())
        if (role in held) == grant:
            return False
        (held.add if grant else held.discard)(role)
        if grant:
            self.grants[(person_id, role)] = (who, _now())
        else:
            self.grants.pop((person_id, role), None)
        self._audit("role_grant" if grant else "role_revoke", who, target_person=person_id, role=role)
        return True

    def forget_person(self, person_id, actor):
        self._up()
        who = self._actor(actor)
        if person_id not in self.people:
            return False
        del self.people[person_id]
        self.roles.pop(person_id, None)
        self._audit("person_forget", who if who[1] != person_id else (who[0], None))
        return True

    def record_proposal(self, action, number, name, actor):
        self._up()
        self._audit(action, self._actor(actor), target_token=name, proposal=number)

    def record_shared(self, action, what, actor):
        self._up()
        self._audit(action, self._actor(actor), target_token=what)

    def proposal_handlers(self, numbers):
        self._up()
        return {(e["proposal"], e["target_token"]): self._who(e["actor"]) or "a removed person"
                for e in self.entries if e["proposal"] in numbers}

    def audit(self, limit=100):
        self._up()
        out = []
        for i, e in reversed(list(enumerate(self.entries, 1))):
            actor = self._who(e["actor"]) or "a removed person"
            if e["target_token"] is not None:
                target = "token " + e["target_token"]
            else:
                p = self.people.get(e["target_person"])
                target = (p["name"] or p["email"] or p["subject"]) if p else "a removed person"
            out.append({"id": i, "at": e["at"], "action": e["action"], "actor": actor, "target": target, "role": e["role"]})
        return out[:limit]


@pytest.fixture
def gitea():
    fake = FakeGitea()
    yield fake
    fake.close()


@pytest.fixture
def idp():
    fake = FakeIdP()
    yield fake
    fake.close()


@pytest.fixture
def store():
    return FakeAccountStore()


@pytest.fixture
def clock(monkeypatch):
    """accounts' monotonic clock, moved by hand."""
    now = [1000.0]
    monkeypatch.setattr(acc, "_monotonic", lambda: now[0])
    return now


def _setup(gitea, store, idp=None, admins=frozenset({"alice"}), check_tokens=True):
    login = srv.load_login(_env(idp)) if idp is not None else None
    tokens = srv.load_tokens(None, f"alice:{srv.hash_token(ALICE)}, bob:{srv.hash_token(BOB)}")
    accounts = acc.Accounts(lambda: store, srv.token_sources(None, tokens), admins,
                            login.config if login is not None else None, check_tokens=check_tokens)
    server = srv.build_server(lambda: store, share_target=gitea.target, admins=admins, reviewer=None, oidc=login,
                              accounts=accounts)
    app = srv.http_app(server, "0.0.0.0", tokens, oidc=login, accounts=accounts)
    return TestClient(app, base_url=PUBLIC), accounts


def _create(client, name, headers=None):
    return client.post(acc.TOKENS_PATH, headers=headers or _as(ALICE), json={"name": name})


def _log(caplog) -> str:
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith(("commonbook", "uvicorn")))


# ---------- who may call what ----------
ROUTES = [("GET", acc.TOKENS_PATH, None), ("POST", acc.TOKENS_PATH, {"name": "ci-bot"}),
          ("POST", acc.TOKENS_PATH + "/1/revoke", {}), ("GET", acc.PEOPLE_PATH, None),
          ("POST", acc.PEOPLE_PATH + "/1000/grant", {"role": "admin"}),
          ("POST", acc.PEOPLE_PATH + "/1000/revoke", {"role": "admin"}),
          ("POST", acc.PEOPLE_PATH + "/1000/forget", {}), ("GET", acc.ADMINISTRATORS_PATH, None),
          ("GET", acc.AUDIT_PATH, None)]


def _call(client, method, path, body, headers=None):
    if method == "GET":
        return client.get(path, headers=headers or {})
    return client.post(path, headers=headers or {}, json=body)


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_every_route_needs_an_administrator(gitea, idp, store, method, path, body):
    client, _ = _setup(gitea, store, idp)
    with client:
        store.tokens[1] = {"name": "old", "digest": b"x" * 32, "created_at": _now(), "created_by": None,
                           "last_used_at": None, "revoked_at": None, "revoked_by": None}
        assert _sign_in(client, idp, USER).status_code == 403  # a person who is not an administrator: no session
        assert _call(client, method, path, body).status_code == 401  # anonymous, and that person's browser
        assert _call(client, method, path, body, _as("wrong-token-0123456789abcdef-0123456789")).status_code == 401
        r = _call(client, method, path, body, _as(BOB))
        assert r.status_code == 403 and r.headers["cache-control"] == "no-store"
        r = _call(client, method, path, body, _as(ALICE))
        assert r.status_code in (200, 201), r.text
        assert r.headers["cache-control"] == "no-store" and r.headers["content-type"] == "application/json"

        client.cookies.clear()
        assert _sign_in(client, idp, ADMIN).status_code == 303
        if method == "POST":
            for headers in ({}, {"Origin": "https://evil.example", "Content-Type": "application/json"},
                            {"Origin": PUBLIC, "Content-Type": "text/plain"}):
                r = client.post(path, headers=headers, content=b"{}")
                assert r.status_code in (403, 415), (headers, r.status_code)
                assert r.headers["cache-control"] == "no-store"
        r = _call(client, method, path, body, PAGE if method == "POST" else None)
        assert r.status_code in (200, 201, 404, 409), r.text  # the token admin already changed it, or it is gone


def test_withdrawing_and_putting_back_is_for_administrators_and_is_audited(gitea, idp, store):
    from test_share import _put

    _put(gitea, "main", "skills/water-garden/SKILL.md", SKILL.encode())
    commit = gitea.record("first")
    client, _ = _setup(gitea, store, idp)
    where = f"{srv.ADMIN_SHARED}/skill/water-garden"
    with client:
        version = client.get(srv.ADMIN_SHARED, headers=_as(ALICE)).json()["shared"][0]["version"]
        withdraw, restore = {"version": version}, {"commit": commit, "version": ""}
        assert _sign_in(client, idp, USER).status_code == 403  # a person who is not an administrator: no session
        routes = [("GET", srv.ADMIN_SHARED, None), ("GET", where + "/versions", None),
                  ("GET", f"{where}/changes?commit={commit}", None), ("POST", where + "/withdraw", withdraw),
                  ("POST", where + "/restore", restore)]
        for method, path, body in routes:
            assert srv.ADMIN_SESSION_PATHS.fullmatch(path.partition("?")[0]), path
            assert _call(client, method, path, body).status_code == 401
            refused = _call(client, method, path, body, _as(BOB))
            assert refused.status_code == 403 and refused.headers["cache-control"] == "no-store"
        for path in (where, where + "/other", f"{srv.ADMIN_SHARED}/skill/../withdraw", f"{srv.ADMIN_SHARED}/tool/x/withdraw"):
            assert not srv.ADMIN_SESSION_PATHS.fullmatch(path), path

        assert _sign_in(client, idp, ADMIN).status_code == 303
        for path, body in ((where + "/withdraw", withdraw), (where + "/restore", restore)):
            for headers in ({}, {"Origin": "https://evil.example", "Content-Type": "application/json"},
                            {"Origin": PUBLIC, "Content-Type": "text/plain"}):
                assert client.post(path, headers=headers, content=json.dumps(body)).status_code in (403, 415)
        assert store.entries == [] and "skills/water-garden/SKILL.md" in gitea._files_of("main")

        assert client.post(where + "/withdraw", headers=PAGE, json=withdraw).json() == {"ok": True, "note": ""}
        assert client.post(where + "/withdraw", headers=PAGE, json=withdraw).status_code == 404  # refused: no entry
        assert client.post(where + "/restore", headers=_as(ALICE), json=restore).json() == {"ok": True, "note": ""}
        entries = client.get(acc.AUDIT_PATH, headers=_as(ALICE)).json()["entries"]
        assert [(e["action"], e["actor"]) for e in entries] == [("shared_restore", "token alice"), ("shared_withdraw", "Ada Admin")]
        assert [e["target_token"] for e in store.entries] == ["skill water-garden",
                                                              f"skill water-garden (version of commit {commit[:12]})"]
        store.down = True  # done in the storage repository by now: the answer says the audit lacks it
        done = client.post(where + "/withdraw", headers=_as(ALICE), json=withdraw).json()
        assert done["ok"] is True and "could not be written to the audit trail" in done["note"]
        store.down = False


def test_an_action_without_an_answer_is_in_the_audit_as_unknown(gitea, store, monkeypatch, caplog):
    from test_share import _put

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(share, "MERGE_LOOK_SECONDS", 0.0)
    _put(gitea, "main", "skills/water-garden/SKILL.md", SKILL.encode())
    gitea.record("first")
    share.propose(gitea.target, SKILL.replace("Water Garden", "Pdf Tools"))
    client, _ = _setup(gitea, store)
    where = f"{srv.ADMIN_SHARED}/skill/water-garden/withdraw"
    with client:
        version = {"version": client.get(srv.ADMIN_SHARED, headers=_as(ALICE)).json()["shared"][0]["version"]}
        gitea.change_status = gitea.merge_status = 500
        assert client.post(where, headers=_as(ALICE), json=version).status_code == 503
        sha = {"sha": gitea.pulls[7]["head"]["sha"]}
        assert client.post(f"{srv.ADMIN_API}/7/approve", headers=_as(ALICE), json=sha).status_code == 502
        assert [(e["action"], e["target_token"]) for e in store.entries] == [
            ("shared_withdraw", "skill water-garden (outcome unknown)"), ("proposal_approve", "pdf-tools (outcome unknown)")]
        store.down = True
        lost = client.post(where, headers=_as(ALICE), json=version)
        assert lost.status_code == 503 and "could not be written to the audit trail" in lost.json()["error"]
        store.down = False
        gitea.change_status = 403  # a clear refusal: nothing was done
        assert client.post(where, headers=_as(ALICE), json=version).status_code == 409 and len(store.entries) == 2
    assert "withdraw skill water-garden (outcome unknown)" in _log(caplog)


def test_a_forged_role_session_is_refused(gitea, idp, store):
    client, accounts = _setup(gitea, store, idp)
    with client:
        login = srv.load_login(_env(idp))
        made = login.issue("u-9", "Nobody", "role")  # signed with the right key, but u-9 has no role
        client.cookies.set(login.session_cookie, made.cookie, domain="commonbook.example")
        assert client.get(oidc.ME_PATH).status_code == 401
        assert client.get(acc.TOKENS_PATH).status_code == 401


def test_a_role_session_without_accounts_is_refused(gitea, idp):
    login = srv.load_login(_env(idp))
    tokens = srv.load_tokens(None, f"alice:{srv.hash_token(ALICE)}")
    server = srv.build_server(lambda: None, share_target=gitea.target, admins=frozenset({"alice"}), reviewer=None,
                              oidc=login)
    with TestClient(srv.http_app(server, "0.0.0.0", tokens, oidc=login), base_url=PUBLIC) as client:
        client.cookies.set(login.session_cookie, login.issue("u-1", "Ada", "role").cookie, domain="commonbook.example")
        assert client.get(oidc.ME_PATH).status_code == 401
        client.cookies.set(login.session_cookie, login.issue("u-1", "Ada", "group").cookie, domain="commonbook.example")
        assert client.get(oidc.ME_PATH).status_code == 200


def test_the_page_learns_that_accounts_are_on(gitea, store):
    client, _ = _setup(gitea, store)
    with client:
        assert client.get(srv.ADMIN_CONFIG).json() == {"oidc": False, "tokens": True, "accounts": True}


def test_the_session_paths_are_exact():
    paths = re.compile(acc.SESSION_PATHS)
    for path in ("/admin/api/tokens", "/admin/api/tokens/12/revoke", "/admin/api/people", "/admin/api/people/3/grant",
                 "/admin/api/people/3/revoke", "/admin/api/people/3/forget", "/admin/api/administrators",
                 "/admin/api/audit"):
        assert paths.fullmatch(path) and srv.ADMIN_SESSION_PATHS.fullmatch(path), path
    for path in ("/admin/api/tokens/", "/admin/api/tokens/x/revoke", "/admin/api/people/3", "/admin/api/audit/1",
                 "/admin/api/tokens/1/revoke/", "/admin/api/peoplex", "/mcp", "/admin/api/tokensx"):
        assert not srv.ADMIN_SESSION_PATHS.fullmatch(path), path


def test_the_shared_rules_stay_equal_to_the_server():
    assert acc.AGENT_NAME.pattern == srv._AGENT_NAME.pattern
    assert acc.ADMINS_ENV == srv.ADMINS_ENV
    assert srv.DEFAULT_AGENT in acc.RESERVED_NAMES


# ---------- tokens ----------
def test_create_list_use_and_revoke(gitea, store, caplog):
    caplog.set_level(logging.DEBUG)
    client, _ = _setup(gitea, store)
    with client:
        r = _create(client, "ci-bot")
        assert r.status_code == 201
        made = r.json()
        raw = made["token"]
        assert re.fullmatch(r"[0-9a-f]{64}", raw)  # 32 bytes from secrets
        assert made["name"] == "ci-bot" and made["notice"] == acc.NEW_TOKEN_NOTICE
        assert store.tokens[made["id"]]["digest"] == bytes.fromhex(srv.hash_token(raw))

        assert client.get(srv.ADMIN_API, headers=_as(raw)).status_code == 403  # known, not an administrator
        listed = client.get(acc.TOKENS_PATH, headers=_as(ALICE))
        assert listed.status_code == 200 and raw not in listed.text and srv.hash_token(raw) not in listed.text
        rows = {t["name"]: t for t in listed.json()["tokens"]}
        assert rows["alice"] == {"name": "alice", "source": "environment", "defined_in": srv.TOKENS_ENV, "admin": True,
                                 "last_used_at": rows["alice"]["last_used_at"], "hook": None}
        assert rows["alice"]["last_used_at"] is not None  # this very request, noted in memory
        assert rows["bob"]["admin"] is False and rows["bob"]["last_used_at"] is None
        assert rows["ci-bot"]["source"] == "database" and rows["ci-bot"]["created_by"] == "token alice"
        assert rows["ci-bot"]["revoked_at"] is None and rows["ci-bot"]["ignored"] is False
        assert set(rows["ci-bot"]) == {"id", "name", "source", "created_at", "created_by", "last_used_at", "revoked_at",
                                       "revoked_by", "admin", "ignored", "hook"}

        r = client.post(f"{acc.TOKENS_PATH}/{made['id']}/revoke", headers=_as(ALICE))
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert client.get(srv.ADMIN_API, headers=_as(raw)).status_code == 401  # the very next request
        again = client.post(f"{acc.TOKENS_PATH}/{made['id']}/revoke", headers=_as(ALICE))
        assert again.status_code == 404
        revoked = {t["name"]: t for t in client.get(acc.TOKENS_PATH, headers=_as(ALICE)).json()["tokens"]}["ci-bot"]
        assert revoked["revoked_at"] and revoked["revoked_by"] == "token alice"
        assert _create(client, "ci-bot").status_code == 201  # a revoked name can be used again
    log = _log(caplog)
    assert raw not in log and srv.hash_token(raw) not in log
    assert f"admin=alice via=token created token name=ci-bot id={made['id']}" in log
    assert f"admin=alice via=token revoked token name=ci-bot id={made['id']}" in log


def test_the_token_list_shows_which_hook_each_token_runs(gitea, store):
    client, _ = _setup(gitea, store)

    def hooks():
        return {t["name"]: t["hook"] for t in client.get(acc.TOKENS_PATH, headers=_as(ALICE)).json()["tokens"]}

    with client:
        made = _create(client, "ci-bot").json()
        assert hooks() == {"alice": None, "bob": None, "ci-bot": None}
        for agent, hook in (("alice", acc.SHIPPED_HOOK), ("bob", None), ("ci-bot", "0123456789ab")):
            store.record_hook_version(agent, hook)
        seen = hooks()
        assert (seen["alice"]["id"], seen["alice"]["current"]) == (acc.SHIPPED_HOOK, True)
        assert (seen["bob"]["id"], seen["bob"]["current"]) == (None, False)  # a hook that sends no version
        assert (seen["ci-bot"]["id"], seen["ci-bot"]["current"]) == ("0123456789ab", False)
        assert seen["ci-bot"]["seen_at"] == store.hooks["ci-bot"]["seen_at"]

        client.post(f"{acc.TOKENS_PATH}/{made['id']}/revoke", headers=_as(ALICE))
        _create(client, "ci-bot")  # the new token of that name has not been used with any hook
        rows = [t for t in client.get(acc.TOKENS_PATH, headers=_as(ALICE)).json()["tokens"] if t["name"] == "ci-bot"]
        assert [(t["revoked_at"] is None, bool(t["hook"])) for t in rows] == [(True, False), (False, True)]


def test_the_raw_token_is_in_exactly_one_response(gitea, store, idp):
    client, _ = _setup(gitea, store, idp)
    with client:
        raw = _create(client, "ci-bot").json()["token"]
        for path in (acc.TOKENS_PATH, acc.PEOPLE_PATH, acc.ADMINISTRATORS_PATH, acc.AUDIT_PATH, srv.ADMIN_CONFIG,
                     srv.ADMIN_PATH):
            r = client.get(path, headers=_as(ALICE))
            assert raw not in r.text and srv.hash_token(raw) not in r.text, path
    assert all(raw not in repr(t) for t in store.tokens.values())


def test_names_follow_the_rules_and_live_in_one_place(gitea, store):
    client, _ = _setup(gitea, store)
    with client:
        for bad in ("", " ci", "ci bot", "-ci", "a" * 65, "ci:bot", 7, None, "ci\n"):
            r = client.post(acc.TOKENS_PATH, headers=_as(ALICE), json={"name": bad})
            assert r.status_code == 400, bad
        for taken in ("bob", "alice", "default"):
            r = _create(client, taken)
            assert r.status_code == 409, taken
        assert srv.TOKENS_ENV in _create(client, "bob").json()["error"]
        assert _create(client, "ci-bot").status_code == 201
        r = _create(client, "ci-bot")
        assert r.status_code == 409 and "revoke it first" in r.json()["error"]
        assert client.post(acc.TOKENS_PATH, headers=_as(ALICE), json={"name": "x", "token": "mine"}).status_code == 400
        assert client.post(acc.TOKENS_PATH, headers=_as(ALICE), json=["x"]).status_code == 400
        assert client.post(acc.TOKENS_PATH, headers={**_as(ALICE), "Content-Type": "text/plain"},
                           content=b'{"name": "x"}').status_code == 415
        assert client.post(acc.TOKENS_PATH, headers=_as(ALICE), content=b"{" * 2000,
                           ).status_code in (400, 413, 415)
    assert [t["name"] for t in store.tokens.values()] == ["ci-bot"]


def test_a_database_token_whose_name_the_environment_gained_is_ignored(gitea, store, caplog):
    caplog.set_level(logging.WARNING)
    raw = "db-token-for-bob-0123456789abcdef0123456789"
    store.tokens[5] = {"name": "bob", "digest": bytes.fromhex(srv.hash_token(raw)), "created_at": _now(),
                       "created_by": ("token alice", None), "last_used_at": None, "revoked_at": None, "revoked_by": None}
    client, _ = _setup(gitea, store)
    with client:
        assert client.get(srv.ADMIN_API, headers=_as(raw)).status_code == 401
        rows = [t for t in client.get(acc.TOKENS_PATH, headers=_as(ALICE)).json()["tokens"] if t["name"] == "bob"]
        assert [(t["source"], t.get("ignored")) for t in rows] == [("environment", None), ("database", True)]
    assert "database token bob (id 5) is ignored" in _log(caplog)


def test_a_limit_on_active_tokens(gitea, store, monkeypatch):
    monkeypatch.setattr(acc, "ACTIVE_TOKENS_MAX", 2)
    client, _ = _setup(gitea, store)
    with client:
        assert _create(client, "a1").status_code == 201
        assert _create(client, "a2").status_code == 201
        r = _create(client, "a3")
        assert r.status_code == 409 and "active tokens already" in r.json()["error"]


def test_no_database_tokens_when_the_server_runs_without_tokens(gitea, store):
    client, _ = _setup(gitea, store, check_tokens=False)
    with client:
        r = _create(client, "ci-bot")
        assert r.status_code == 409 and srv.TOKENS_ENV in r.json()["error"]
        assert client.get(acc.TOKENS_PATH, headers=_as(ALICE)).json()["can_create"] is False


# ---------- the database down, and the cache ----------
def test_environment_tokens_work_while_the_database_is_down(gitea, store, clock):
    client, _ = _setup(gitea, store)
    with client:
        raw = _create(client, "ci-bot").json()["token"]
        assert client.get(srv.ADMIN_API, headers=_as(raw)).status_code == 403
        store.down = True
        assert client.get(srv.ADMIN_API, headers=_as(ALICE)).status_code == 200
        assert client.get(srv.ADMIN_API, headers=_as(BOB)).status_code == 403
        assert client.get(srv.ADMIN_API, headers=_as(raw)).status_code == 403  # the copy is still young
        clock[0] += acc.STALE_SECONDS
        r = client.get(srv.ADMIN_API, headers=_as(raw))  # too old to use: refused, and the agent keeps its token
        assert r.status_code == 503 and r.headers["retry-after"] == "10" and "www-authenticate" not in r.headers
        assert client.get(srv.ADMIN_API, headers=_as(ALICE)).status_code == 200
        listed = client.get(acc.TOKENS_PATH, headers=_as(ALICE))
        assert listed.status_code == 200 and listed.json()["database"] is False
        assert [t["name"] for t in listed.json()["tokens"]] == ["alice", "bob"]
        for method, path, body in ROUTES[1:]:
            r = _call(client, method, path, body, _as(ALICE))
            if path == acc.ADMINISTRATORS_PATH:  # what the environment says is still shown
                assert r.status_code == 200 and r.json()["database"] is False and r.json()["tokens"]
                continue
            assert r.status_code == 503 and r.headers["cache-control"] == "no-store", path
        store.down = False
        clock[0] += acc.CACHE_SECONDS
        assert client.get(srv.ADMIN_API, headers=_as(raw)).status_code == 403  # back once a read succeeds


def test_another_instance_sees_a_revocation_within_the_cache_time(gitea, store, clock):
    first, _ = _setup(gitea, store)
    second, _ = _setup(gitea, store)
    with first, second:
        made = _create(first, "ci-bot").json()
        assert second.get(srv.ADMIN_API, headers=_as(made["token"])).status_code == 403
        assert first.post(f"{acc.TOKENS_PATH}/{made['id']}/revoke", headers=_as(ALICE)).status_code == 200
        assert first.get(srv.ADMIN_API, headers=_as(made["token"])).status_code == 401  # this instance: at once
        clock[0] += acc.CACHE_SECONDS - 0.5
        assert second.get(srv.ADMIN_API, headers=_as(made["token"])).status_code == 403  # the other: its copy
        clock[0] += 0.5
        assert second.get(srv.ADMIN_API, headers=_as(made["token"])).status_code == 401  # within CACHE_SECONDS


def test_a_revocation_holds_here_even_when_the_next_read_fails(gitea, store, clock):
    client, _ = _setup(gitea, store)
    with client:
        made = _create(client, "ci-bot").json()
        assert client.get(srv.ADMIN_API, headers=_as(made["token"])).status_code == 403
        assert client.post(f"{acc.TOKENS_PATH}/{made['id']}/revoke", headers=_as(ALICE)).status_code == 200
        store.down = True
        assert client.get(srv.ADMIN_API, headers=_as(made["token"])).status_code == 503  # not in the copy: refused
        store.down = False
        clock[0] += acc.CACHE_SECONDS
        assert client.get(srv.ADMIN_API, headers=_as(made["token"])).status_code == 401


def test_a_database_token_is_told_to_come_back_after_a_restart_without_a_database(gitea, store, clock):
    first, _ = _setup(gitea, store)
    with first:
        raw = _create(first, "ci-bot").json()["token"]
    store.down = True
    restarted, _ = _setup(gitea, store)  # no copy of the tokens yet
    with restarted:
        for method, path in (("POST", srv.MCP_PATH), ("POST", srv.HINT_PATH), ("GET", srv.ADMIN_API)):
            for token in (raw, "unknown-token-0123456789abcdef0123456789"):  # nobody can tell the two apart now
                r = restarted.request(method, path, headers=_as(token), json={} if method == "POST" else None)
                assert r.status_code == 503 and r.headers["retry-after"] == "10", (path, r.text)
                assert r.json() == {"error": acc.UNAVAILABLE}
            assert restarted.request(method, path).status_code == 401  # no token at all: nothing to check
        store.down = False
        clock[0] += acc.CACHE_SECONDS
        assert restarted.get(srv.ADMIN_API, headers=_as(raw)).status_code == 403
        assert restarted.get(srv.ADMIN_API, headers=_as("unknown-token-0123456789abcdef0123456789")).status_code == 401


def test_a_new_token_is_not_called_unknown_before_the_copy_is_read_again(gitea, store, clock):
    client, _ = _setup(gitea, store)
    with client:
        client.get(srv.ADMIN_API, headers=_as("unknown-token-0123456789abcdef0123456789"))  # a copy without the token
        raw = _create(client, "ci-bot").json()["token"]
        store.down = True
        assert client.get(srv.ADMIN_API, headers=_as(raw)).status_code == 503


def test_a_role_session_that_cannot_be_checked_is_503_and_can_still_sign_out(gitea, store, idp, clock):
    client, _ = _setup(gitea, store, idp)
    with client:
        assert _sign_in(client, idp, USER).status_code == 403
        store.roles[next(iter(store.people))] = {"admin"}
        clock[0] += acc.CACHE_SECONDS
        assert _sign_in(client, idp, USER).status_code == 303 and client.get(oidc.ME_PATH).status_code == 200
        store.down = True
        clock[0] += acc.STALE_SECONDS
        for path in (oidc.ME_PATH, srv.ADMIN_API, acc.PEOPLE_PATH):
            r = client.get(path)
            assert r.status_code == 503 and r.headers["retry-after"] == "10" and "Uma" not in r.text, path
        assert client.get(srv.ADMIN_API, headers=_as(ALICE)).status_code == 200  # a token needs no session
        assert client.post(oidc.LOGOUT_PATH, headers=PAGE).status_code == 204


def test_the_copy_is_read_once_per_cache_time_not_per_request(gitea, store, clock):
    client, _ = _setup(gitea, store)
    with client:
        raw = _create(client, "ci-bot").json()["token"]
        client.get(srv.ADMIN_API, headers=_as(raw))
        reads = store.snapshots
        for _ in range(20):
            assert client.get(srv.ADMIN_API, headers=_as(raw)).status_code == 403
            assert client.get(srv.ADMIN_API, headers=_as("unknown-token-0123456789abcdef0123456789")).status_code == 401
        assert store.snapshots == reads
        clock[0] += acc.CACHE_SECONDS
        client.get(srv.ADMIN_API, headers=_as(raw))
        assert store.snapshots == reads + 1


def test_a_failed_read_is_not_retried_on_every_request(gitea, store, clock):
    client, _ = _setup(gitea, store)
    with client:
        store.down = True
        calls = []
        real = store.account_snapshot
        store.account_snapshot = lambda issuer: (calls.append(1), real(issuer))[1]
        for _ in range(10):
            assert client.get(srv.ADMIN_API, headers=_as("unknown-token-0123456789abcdef0123456789")).status_code == 503
        assert len(calls) == 1
        clock[0] += acc.CACHE_SECONDS
        client.get(srv.ADMIN_API, headers=_as("unknown-token-0123456789abcdef0123456789"))
        assert len(calls) == 2


def test_last_used_is_written_at_most_once_a_minute(gitea, store, clock):
    client, _ = _setup(gitea, store)
    with client:
        raw = _create(client, "ci-bot").json()["token"]
        for _ in range(30):
            client.get(srv.ADMIN_API, headers=_as(raw))
            client.get(srv.ADMIN_API, headers=_as(BOB))
        assert store.touches == []
        clock[0] += acc.LAST_USED_SECONDS
        client.get(srv.ADMIN_API, headers=_as(raw))  # due: the next read writes first
        client.get(acc.TOKENS_PATH, headers=_as(ALICE))
        assert len(store.touches) == 1
        database, environment = store.touches[0]
        assert list(database) == [next(iter(store.tokens))] and set(environment) <= {"bob", "alice"} and "bob" in environment
        listed = {t["name"]: t for t in client.get(acc.TOKENS_PATH, headers=_as(ALICE)).json()["tokens"]}
        assert listed["ci-bot"]["last_used_at"] and listed["bob"]["last_used_at"]


def test_a_failed_write_of_last_used_is_kept_for_the_next_time(gitea, store, clock):
    accounts = acc.Accounts(lambda: store, {"alice": srv.TOKENS_ENV}, frozenset({"alice"}))
    accounts.note_use(env="alice")
    clock[0] += acc.LAST_USED_SECONDS
    store.down = True
    accounts._load()
    assert accounts._used_env and store.touches == []
    store.down = False
    clock[0] += acc.LAST_USED_SECONDS
    accounts._load()
    assert list(store.touches[0][1]) == ["alice"] and not accounts._used_env


# ---------- people and roles ----------
def test_a_role_given_in_commonbook(gitea, store, idp, caplog):
    caplog.set_level(logging.INFO)
    share.propose(gitea.target, SKILL)
    client, _ = _setup(gitea, store, idp)
    with client:
        r = _sign_in(client, idp, {**USER, "email": "uma@example.org", "email_verified": True})
        assert r.status_code == 403
        people = client.get(acc.PEOPLE_PATH, headers=_as(ALICE)).json()
        assert people["roles"] == ["admin", "member"] and people["oidc"] is True and people["portal"] is False
        uma = next(p for p in people["people"] if p["name"] == "Uma User")
        assert uma["email"] == "uma@example.org" and uma["email_verified"] is True and uma["roles"] == []
        assert uma["idp_admin"] == "" and uma["me"] is False and "subject" not in uma and "issuer" not in uma

        granted = client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/grant", headers=_as(ALICE), json={"role": "admin"})
        assert granted.status_code == 200 and granted.json() == {"ok": True, "changed": True}
        assert client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/grant", headers=_as(ALICE),
                           json={"role": "admin"}).json() == {"ok": True, "changed": False}
        assert client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/grant", headers=_as(ALICE),
                           json={"role": "owner"}).status_code == 400
        assert client.post(f"{acc.PEOPLE_PATH}/999/grant", headers=_as(ALICE), json={"role": "admin"}).status_code == 404

        assert _sign_in(client, idp, USER).status_code == 303  # now she gets in
        me = client.get(oidc.ME_PATH).json()
        assert me["via"] == "oidc" and me["sub"] == "u-2"
        assert client.get(srv.ADMIN_API).status_code == 200
        admins = client.get(acc.ADMINISTRATORS_PATH).json()
        assert [(p["name"], p["via"], p["me"]) for p in admins["people"]] == [("Uma User", ["role"], True)]
        assert admins["people"][0]["role_granted"]["by"] == "token alice"
        assert admins["people"][0]["role_granted"]["at"].startswith("20")
        listed = next(p for p in client.get(acc.PEOPLE_PATH).json()["people"] if p["me"])
        assert listed["granted"]["admin"]["by"] == "token alice"
        assert admins["tokens"] == [{"name": "alice", "defined_in": srv.ADMINS_ENV}]
        assert admins["groups"] == ["cb-admins"] and admins["emails"] == ["boss@example.org"]

        r = client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/revoke", headers=_as(ALICE), json={"role": "admin"})
        assert r.status_code == 200 and r.json()["changed"] is True
        assert client.get(srv.ADMIN_API).status_code == 401  # her session ends with the role, at once
        assert client.get(oidc.ME_PATH).status_code == 401
        assert _sign_in(client, idp, USER).status_code == 403
    log = _log(caplog)
    assert f"admin=alice via=token grant person={uma['id']} role=admin changed=True" in log
    assert "signed in: admin=u-2 via=oidc (role)" in log


BOSS = {"sub": "u-3", "name": "Bo Boss", "email": "boss@example.org", "email_verified": True, "groups": ["staff"]}
CHANGES = (("grant", {"role": "admin"}), ("revoke", {"role": "admin"}), ("grant", {"role": "member"}),
           ("revoke", {"role": "member"}), ("forget", {}))


def _refused_on_self(client, person_id):
    for change, body in CHANGES:
        r = client.post(f"{acc.PEOPLE_PATH}/{person_id}/{change}", headers=PAGE, json=body)
        assert r.status_code == 409 and r.json()["error"] == acc.SELF_CHANGE, (change, r.text)


@pytest.mark.parametrize("claims,via", [(ADMIN, "group"), (BOSS, "email")])
def test_nobody_gives_themselves_a_role_that_outlasts_their_group(gitea, store, idp, claims, via):
    client, _ = _setup(gitea, store, idp)
    with client:
        assert _sign_in(client, idp, claims).status_code == 303
        me = next(p for p in client.get(acc.PEOPLE_PATH).json()["people"] if p["me"])
        assert me["idp_admin"] == via
        _refused_on_self(client, me["id"])
        assert store.roles.get(me["id"], set()) == set() and me["id"] in store.people  # nothing changed
        assert [e["action"] for e in store.entries] == []
        # The same session may still change someone else.
        client.cookies.clear()
        assert _sign_in(client, idp, USER).status_code == 403
        assert _sign_in(client, idp, claims).status_code == 303
        uma = next(p for p in client.get(acc.PEOPLE_PATH).json()["people"] if p["name"] == "Uma User")
        assert client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/grant", headers=PAGE, json={"role": "admin"}).status_code == 200


def test_nobody_changes_the_role_their_session_rests_on(gitea, store, idp):
    client, _ = _setup(gitea, store, idp)
    with client:
        assert _sign_in(client, idp, USER).status_code == 403
        uma = next(p for p in client.get(acc.PEOPLE_PATH, headers=_as(ALICE)).json()["people"])
        client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/grant", headers=_as(ALICE), json={"role": "admin"})
        assert _sign_in(client, idp, USER).status_code == 303
        assert client.get(oidc.ME_PATH).json()["sub"] == "u-2"
        _refused_on_self(client, uma["id"])
        assert client.get(srv.ADMIN_API).status_code == 200  # still in, role still there
        assert store.roles[uma["id"]] == {"admin"}


def test_a_token_administrator_has_no_person_so_the_self_rule_does_not_apply(gitea, store, idp):
    client, _ = _setup(gitea, store, idp)
    with client:
        # Even a person whose name equals the token's name is someone else to the token.
        assert _sign_in(client, idp, {**USER, "name": "alice"}).status_code == 403
        person = next(p for p in client.get(acc.PEOPLE_PATH, headers=_as(ALICE)).json()["people"])
        assert person["me"] is False
        for change, body in CHANGES:
            r = client.post(f"{acc.PEOPLE_PATH}/{person['id']}/{change}", headers=_as(ALICE), json=body)
            assert r.status_code == 200, (change, r.text)


def test_environment_administrators_stay(gitea, store, idp):
    client, _ = _setup(gitea, store, idp)
    with client:
        assert _sign_in(client, idp, ADMIN).status_code == 303
        ada = next(p for p in client.get(acc.PEOPLE_PATH).json()["people"])
        assert client.post(f"{acc.PEOPLE_PATH}/{ada['id']}/forget", headers=_as(ALICE), json={}).status_code == 200
        assert client.get(srv.ADMIN_API).status_code == 200  # the group made her session; removing her row changes nothing
        assert client.get(acc.PEOPLE_PATH).json()["people"] == []
        assert _sign_in(client, idp, ADMIN).status_code == 303  # and she comes back at the next sign-in
        admins = client.get(acc.ADMINISTRATORS_PATH).json()
        assert [(p["name"], p["via"]) for p in admins["people"]] == [("Ada Admin", ["group"])]
        assert "role_granted" not in admins["people"][0]  # only a role given in Commonbook is marked
        # no route changes a token administrator: environment tokens have no database id
        assert client.post(f"{acc.TOKENS_PATH}/0/revoke", headers=PAGE, json={}).status_code == 404


def test_sign_in_works_while_the_database_is_down(gitea, store, idp, caplog):
    caplog.set_level(logging.WARNING)
    client, _ = _setup(gitea, store, idp)
    with client:
        store.down = True
        assert _sign_in(client, idp, ADMIN).status_code == 303  # a group administrator still signs in
        client.cookies.clear()
        for _ in range(oidc.SUBJECT_SIGN_INS_MAX + 2):  # whether a role makes them one is unknown; no lockout for it
            r = _sign_in(client, idp, USER)
            assert r.status_code == 503 and r.headers["retry-after"] == "10" and "not a Commonbook" not in r.text
        assert client.get(oidc.ME_PATH).status_code == 401
    assert store.people == {} and "could not record a sign-in" in _log(caplog)


def test_removing_a_person_keeps_the_audit_without_the_name(gitea, store, idp):
    client, _ = _setup(gitea, store, idp)
    with client:
        assert _sign_in(client, idp, USER).status_code == 403
        uma = next(p for p in client.get(acc.PEOPLE_PATH, headers=_as(ALICE)).json()["people"])
        client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/grant", headers=_as(ALICE), json={"role": "admin"})
        assert _sign_in(client, idp, USER).status_code == 303
        made = _create(client, "uma-laptop", PAGE).json()
        assert client.get(acc.TOKENS_PATH).json()["tokens"][-1]["created_by"] == "Uma User"
        client.cookies.clear()
        assert client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/forget", headers=_as(ALICE), json={}).status_code == 200
        assert client.post(f"{acc.PEOPLE_PATH}/{uma['id']}/forget", headers=_as(ALICE), json={}).status_code == 404
        entries = client.get(acc.AUDIT_PATH, headers=_as(ALICE)).json()["entries"]
        assert [(e["action"], e["actor"], e["target"], e["role"]) for e in entries] == [
            ("person_forget", "token alice", "a removed person", None),
            ("token_create", "a removed person", "token uma-laptop", None),
            ("role_grant", "token alice", "a removed person", "admin")]
        assert "Uma" not in str(entries) and "u-2" not in str(entries)
        assert made["id"] in store.tokens  # her token stays until someone revokes it


def test_the_audit(gitea, store):
    client, _ = _setup(gitea, store)
    with client:
        made = _create(client, "ci-bot").json()
        client.post(f"{acc.TOKENS_PATH}/{made['id']}/revoke", headers=_as(ALICE))
        r = client.get(acc.AUDIT_PATH, headers=_as(ALICE))
        assert [(e["action"], e["actor"], e["target"]) for e in r.json()["entries"]] == [
            ("token_revoke", "token alice", "token ci-bot"), ("token_create", "token alice", "token ci-bot")]
        assert all(e["at"] for e in r.json()["entries"])
        assert len(client.get(acc.AUDIT_PATH + "?limit=1", headers=_as(ALICE)).json()["entries"]) == 1
        for bad in ("0", "501", "x", "-1", "1.5"):
            assert client.get(acc.AUDIT_PATH + "?limit=" + bad, headers=_as(ALICE)).status_code == 400, bad


# ---------- startup ----------
def test_token_sources_name_the_variable():
    tokens = srv.load_tokens("single-token-0123456789abcdef0123456789", f"ci:{srv.hash_token(ALICE)}")
    assert srv.token_sources("single-token-0123456789abcdef0123456789", tokens) == {
        "default": srv.TOKEN_ENV, "ci": srv.TOKENS_ENV}
    assert srv.token_sources(None, tokens[1:]) == {"ci": srv.TOKENS_ENV}


def test_main_still_hashes_a_token(monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(ALICE + "\n"))
    assert srv.main(["--hash-token"]) == 0
    assert capsys.readouterr().out.strip() == srv.hash_token(ALICE)
