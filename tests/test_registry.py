# SPDX-License-Identifier: AGPL-3.0-or-later
"""The MCP registry: a server.json is proposed, checked, shown and approved, and only then listed at /v0.1/servers.

registry-openapi.yaml is the API of the official registry, unchanged (MIT License in transition to Apache-2.0), from modelcontextprotocol/registry
docs/reference/api/openapi.yaml at commit 4fff315d."""
from __future__ import annotations

import base64
import copy
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import anyio
import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from mcp import Client
from starlette.testclient import TestClient
from test_share import (ALICE, BOB, MCP, SKILL, TOKEN, FakeGitea, FakeReviewer, FakeStore, _approve, _as, _put, _text,
                        _wait_for)

from commonbook.mcp import registry
from commonbook.mcp import server as srv
from commonbook.review import proposal_text
from commonbook.sources import server_json, share

SERVERS = "/v0.1/servers"
REMOTE = {
    "name": "com.example/tickets", "description": "Search the tickets of the help desk", "version": "1.0.0",
    "remotes": [{"type": "streamable-http", "url": "https://tickets.example.com/mcp", "headers": [
        {"name": "Authorization", "description": "Your ticket token", "isRequired": True, "isSecret": True}]}]}
PACKAGE = {
    "name": "com.example/notes", "description": "Read notes", "version": "2.1.0",
    "packages": [{"registryType": "npm", "identifier": "@example/notes-mcp", "version": "2.1.0", "runtimeHint": "npx",
                  "transport": {"type": "stdio"},
                  "packageArguments": [{"type": "named", "name": "--folder", "value": "notes"}],
                  "environmentVariables": [{"name": "NOTES_API_KEY", "isRequired": True, "isSecret": True},
                                           {"name": "NOTES_LANGUAGE", "default": "en"}]}]}
FOLDER = "mcps/ticket-search"


@pytest.fixture
def gitea():
    fake = FakeGitea()
    yield fake
    fake.close()


def _with(path: str, value: object, base: dict = REMOTE) -> dict:
    """A copy of `base` with one place changed; the value `...` removes it. A path is keys and numbers with dots."""
    data = copy.deepcopy(base)
    *way, last = [int(p) if p.isdigit() else p for p in path.split(".")]
    node = data
    for part in way:
        node = node[part]
    if value is ...:
        del node[last]
    else:
        node[last] = value
    return data


def _propose(gitea, data: dict | None = REMOTE, name: str = "Ticket Search", update: str = "", text: str = MCP) -> dict:
    return share.propose(gitea.target, text.replace("Ticket Search", name), "mcp", share.server_json_files(data), update, "alice")


def _share(gitea, data: dict | None = REMOTE, name: str = "Ticket Search") -> None:
    _approve(gitea, _propose(gitea, data, name)["id"])


def _client(gitea, mode: str = "open", host: str = "0.0.0.0", tokens: bool = True, target=None) -> TestClient:
    known = srv.load_tokens(None, f"alice:{srv.hash_token(ALICE)}, bob:{srv.hash_token(BOB)}") if tokens else []
    server = srv.build_server(lambda: FakeStore(), share_target=target or gitea.target, admins=frozenset({"alice"}), reviewer=None,
                              oidc=None, portal=None, registry=mode)
    return TestClient(srv.http_app(server, host, known, registry=mode))


def _names(client, query: str = "") -> list[str]:
    answer = client.get(SERVERS + query)
    assert answer.status_code == 200, answer.text
    return [entry["server"]["name"] for entry in answer.json()["servers"]]


# ---------- the server.json ----------
@pytest.mark.parametrize("data", [
    REMOTE, PACKAGE, _with("$schema", server_json.SCHEMA_URL),
    _with("remotes.0", {"type": "sse", "url": "https://{tenant}.example.com/sse", "variables": {"tenant": {"isRequired": True}}}),
    _with("remotes.0.headers.0", {"name": "Authorization", "value": "Bearer {token}", "variables": {"token": {"isSecret": True}}}),
    _with("remotes.0.url", "http://tickets.internal.example.com:8080/mcp"),
    _with("packages.0", {"registryType": "oci", "identifier": "ghcr.io/example/notes:1.0.0", "transport": {"type": "stdio"}}, PACKAGE),
    _with("packages.0", {"registryType": "oci", "identifier": "ghcr.io/example/notes@sha256:" + "a" * 64,
                         "transport": {"type": "stdio"}}, PACKAGE),
    _with("packages.0", {"registryType": "mcpb", "identifier": "https://example.com/notes.mcpb", "fileSha256": "a" * 64,
                         "transport": {"type": "stdio"}}, PACKAGE),
    _with("packages.0.transport", {"type": "streamable-http", "url": "http://127.0.0.1:{--port}/mcp"},
          _with("packages.0.packageArguments.0", {"type": "named", "name": "--port", "default": "8080"}, PACKAGE)),
    _with("packages.0.environmentVariables.0", {"name": "MAX_TOKENS", "default": "4000"}, PACKAGE),
    _with("packages.0.environmentVariables.0", {"name": "TOKEN_ENDPOINT", "value": "https://login.example.com/token"}, PACKAGE),
    _with("version", "1.0.0-next"),
])
def test_a_usable_server_json_is_taken(data):
    text = server_json.write(data)
    assert server_json.read(text) == {"$schema": server_json.SCHEMA_URL} | data
    assert share.server_json_of(text)["name"] == data["name"] and server_json.summary(data)


@pytest.mark.parametrize("path, value, why", [
    ("name", ..., "the file needs name"), ("version", ..., "the file needs version"), ("description", ..., "needs description"),
    ("name", "tickets", "name does not have the form"), ("name", "com.example/tickets-", "each part starting and ending"),
    ("name", "com.example/tickets\n", "line break"), ("description", "x" * 101, "description must be at most 100"),
    ("description", " ", "only spaces"), ("version", "latest", "one exact version"), ("version", "^1.0", "one exact version"),
    ("version", "1.x", "one exact version"), ("version", ">=1.0.0", "one exact version"), ("version", "1.0 || 2.0", "one exact version"),
    ("version", 1, "version must be of type string"),
    ("$schema", "https://example.com/other.json", r"\$schema must be"),
    ("remotes", [], "at least one entry in remotes or packages"),
    ("remotes.0.type", "stdio", r"remotes\[0\].type must be one of: sse, streamable-http"),
    ("remotes.0.type", ..., r"remotes\[0\] needs type"),
    ("remotes.0.url", ..., r"remotes\[0\] needs url"), ("remotes.0.url", "tickets.example.com/mcp", r"remotes\[0\].url does not have"),
    ("remotes.0.url", "https://{tenant}.example.com/mcp", "variable that is not declared"),
    ("remotes.0.url", "https:///mcp", "complete https or http address"), ("remotes.0.url", "https://a:99999/", "complete https or http"),
    ("remotes.0.url", "https://[x/{a[}", "not declared"),
    ("remotes.0.url", "https://user:@localhost/mcp", "user name or password"),
    ("remotes.0.url", "https://tickets.example.com/?api_key=abc", "secret in its query"),
    ("remotes.0.headers.0.name", ..., r"headers\[0\] needs name"),
    ("remotes.0.headers.0.isSecret", "yes", "must be of type boolean"),
    ("websiteUrl", "http://example.com", "websiteUrl must be a complete https"),
    ("icons", [{"src": "http://example.com/i.png"}], r"icons\[0\].src must be"),
])
def test_a_server_json_that_breaks_the_official_rules_is_refused_with_the_place(gitea, path, value, why):
    with pytest.raises(share.ShareError, match=why):
        _propose(gitea, _with(path, value))
    assert gitea.calls == []


@pytest.mark.parametrize("path, value, why", [
    ("version", "latest", r"packages\[0\].version must be one exact version"), ("version", ..., "needs version, one exact"),
    ("identifier", "@example/notes mcp", "without spaces"), ("identifier", "../notes", "name or address of a package"),
    ("transport", ..., r"packages\[0\] needs transport"), ("transport", {"type": "stdio", "url": "https://example.com"}, "stdio does not use"),
    ("transport", {"type": "sse", "url": "http://127.0.0.1:{port}/"}, "not declared"),
    ("transport", {"type": "pipe"}, "must be one of: sse, stdio, streamable-http"),
    ("packageArguments.0.name", "--folder <path>", "only the name of the argument"),
    ("packageArguments.0.value", "--folder notes", "repeats its name"),
    ("packageArguments.0", {"type": "positional"}, "needs valueHint or value"),
    ("registryType", "oci", "whole image name"), ("registryType", "mcpb", "complete https address"),
])
def test_a_package_that_breaks_the_official_rules_is_refused_with_the_place(path, value, why):
    with pytest.raises(share.ShareError, match=why):
        share.server_json_of(server_json.write(_with(f"packages.0.{path}", value, PACKAGE)))


SECRET = "Zx9Qw7Lk2Vb8"


@pytest.mark.parametrize("path, value", [
    ("remotes.0.headers.0.value", SECRET), ("remotes.0.headers.0.default", SECRET), ("remotes.0.headers.0.choices", [SECRET]),
    ("remotes.0.headers.0", {"name": "Authorization", "value": f"Bearer {SECRET}"}),
    ("remotes.0.headers.0", {"name": "X-Api-Key", "value": SECRET, "isSecret": False}),
    ("remotes.0.headers.0", {"name": "X-Custom", "value": SECRET, "isSecret": True}),
    ("remotes.0.headers.0", {"name": "Authorization", "value": "Bearer {token}" + SECRET, "variables": {"token": {"isSecret": True}}}),
    ("remotes.0.headers.0", {"name": "X-Key", "value": "{token}", "variables": {"token": {"isSecret": True, "default": SECRET}}}),
    ("remotes.0.variables", {"password": {"default": SECRET}}),
    ("remotes.0.url", f"https://user:{SECRET}@tickets.example.com/mcp"),
    ("remotes.0.url", f"https://tickets.example.com/mcp?token={SECRET}"),
    ("description", f"password: {SECRET}"), ("title", "mail admin@acme.test"), ("remotes.0.url", "http://10.0.0.7/mcp"),
    ("_meta", {"io.modelcontextprotocol.registry/publisher-provided": {"password": {"value": SECRET}}}),
    ("_meta", {"io.modelcontextprotocol.registry/publisher-provided": {"note": f"say \"password\": \"{SECRET}\""}}),
])
def test_a_secret_or_private_detail_is_refused_and_never_repeated(gitea, path, value):
    with pytest.raises(share.ShareError) as e:
        _propose(gitea, _with(path, value))
    assert SECRET not in str(e.value) and "admin@" not in str(e.value) and "10.0.0.7" not in str(e.value) and gitea.calls == []


def _args(*arguments: dict, field: str = "packageArguments") -> dict:
    return _with(f"packages.0.{field}", list(arguments), PACKAGE)


def _named(name: str, value: str, **more: object) -> dict:
    return {"type": "named", "name": name, "value": value, **more}


def _env(*variables: dict) -> dict:
    return _with("packages.0.environmentVariables", list(variables), PACKAGE)


def _header(**header: object) -> dict:
    return _with("remotes.0.headers", [{"name": "Authorization", **header}])


def _word(value: str) -> dict:
    return {"type": "positional", "value": value}


ADDRESS = "https://tickets.example.com/mcp"
RANDOM = SECRET + "Tn4Pd6"
HIDDEN = {
    "flag and value": _args(_word("--token"), _word(SECRET)), "flag, words as value": _args(_word("--pat"), _word("correcthorse")),
    "flag and value in one": _args(_word("--token " + SECRET)), "named flag, then value": _args(
        {"type": "named", "name": "--token", "isSecret": False}, _word(SECRET)),
    "named --pat": _args(_named("--pat", SECRET)), "--token=short": _args(_word("--token=abc12")),
    "-e PASSWORD of letters": _args(_named("-e", "X_PASSWORD=correcthorse"), field="runtimeArguments"),
    "-e TOKEN short": _args(_named("-e", "X_TOKEN=abc12"), field="runtimeArguments"),
    "-e as two arguments": _args(_word("-e"), _word("DB_PASS=abc"), field="runtimeArguments"),
    "bearer of 15": _args(_named("--header", "Authorization: Bearer " + SECRET + "Tn4")),
    "bearer of letters": _args(_word("Authorization: Bearer correcthorse")), "api key header": _args(_word("X-Api-Key:abc12")),
    "JSON in an argument": _args(_word('{"Authorization":"Bearer ' + SECRET + '"}')),
    "a variable that holds it": _args(_named("-e", "X_TOKEN={t}", variables={"t": {"isSecret": True, "default": SECRET}})),
    "a variable that is no secret": _args(_named("-e", "X_TOKEN={t}", variables={"t": {"default": "correcthorse"}})),
    "env X_PAT": _env({"name": "X_PAT", "value": "abc"}), "env AUTH_KEY": _env({"name": "AUTH_KEY", "default": "correcthorse"}),
    "env clientKey": _env({"name": "clientKey", "choices": ["correcthorse"]}),
    "query": _with("remotes.0.url", ADDRESS + "?key=correcthorse"), "fragment": _with("remotes.0.url", ADDRESS + "#token=abc12"),
    "path": _with("remotes.0.url", f"{ADDRESS}/{RANDOM}"), "hex path": _with("remotes.0.url", f"{ADDRESS}/{'0a1b2c3d' * 4}/x"),
    "plain query": _with("remotes.0.url", f"{ADDRESS}?x={RANDOM}"),
    "address variable": _with("remotes.0", {"type": "sse", "url": ADDRESS + "/{x}", "variables": {"x": {"default": RANDOM}}}),
    "placeholder": _header(isSecret=True, placeholder=SECRET), "placeholder of letters": _header(isSecret=True, placeholder="correcthorse"),
    "placeholder with a word": _header(isSecret=True, placeholder="Your token " + SECRET),
    "description": _header(isSecret=True, description="Use " + RANDOM), "unknown key": _header(isSecret=True, example=SECRET),
    "key under _meta": _with("_meta", {"x": {"apiKey": "correcthorse"}}),
}


@pytest.mark.parametrize("data", HIDDEN.values(), ids=HIDDEN.keys())
def test_a_value_in_the_place_of_a_secret_is_refused_whatever_it_looks_like(gitea, data):
    with pytest.raises(share.ShareError) as e:
        _propose(gitea, data)
    assert not any(value in str(e.value) for value in (SECRET, "correcthorse", "abc")) and gitea.calls == []


ORDINARY = {
    "npx": _with("packages.0", {
        "registryType": "npm", "identifier": "@example/server-github", "version": "1.4.2", "runtimeHint": "npx",
        "transport": {"type": "stdio"}, "runtimeArguments": [_word("-y")],
        "packageArguments": [_named("--auth", "none"), _named("--max-tokens", "4000"), _named("--sort-key", "updated"),
                             _named("--token-file", "/run/secrets/github"), _word("--no-auth"), _word("/data"), _word("--read-only")],
        "environmentVariables": [
            {"name": "GITHUB_PERSONAL_ACCESS_TOKEN", "description": "A token with the scope repo", "isRequired": True, "isSecret": True,
             "placeholder": "ghp_xxxxxxxxxxxx"},
            {"name": "JIRA_PROJECT_KEY", "default": "HELP"}, {"name": "AUTH_TYPE", "default": "oauth2"},
            {"name": "TOKEN_URL", "value": "https://login.example.com/oauth2/token"}, {"name": "PASSWORD_PROFILE", "default": "strict1"},
            {"name": "TOKENIZER", "default": "cl100k_base"}, {"name": "KEYBOARD_LAYOUT", "default": "us"},
            {"name": "GOOGLE_APPLICATION_CREDENTIALS", "default": "/secrets/service-account.json"}]}, PACKAGE),
    "docker": _with("packages.0", {
        "registryType": "oci", "identifier": "ghcr.io/example/token-mcp:1.2.3", "runtimeHint": "docker", "transport": {"type": "stdio"},
        "runtimeArguments": [
            _word("run"), _word("-i"), _word("--rm"), _named("-e", "API_TOKEN"),
            _named("-e", "DB_PASSWORD={password}", variables={"password": {"isRequired": True, "isSecret": True}}),
            _named("-v", "./secrets:/run/secrets:ro"), _named("-v", "token-cache:/cache"), _named("-p", "8080:8080"),
            _named("--mount", "type=bind,src={folder},dst=/data", variables={"folder": {"format": "filepath", "isRequired": True}}),
            _word("ghcr.io/example/token-mcp:1.2.3")]}, PACKAGE),
    "a bridge with a header": _args(_word("mcp-remote"), _word(ADDRESS), _named("--header", "Authorization:${AUTH_HEADER}"),
                                    _word("--api-key"), _word("<your token>"), _word("--token"), _word("{token}")),
    "a remote with headers": _with("remotes.0.headers", [
        {"name": "Authorization", "value": "Bearer {token}", "variables": {"token": {"isSecret": True, "isRequired": True,
                                                                                      "placeholder": "Paste your token here"}}},
        {"name": "X-Api-Key", "isSecret": True, "placeholder": "Bearer vera_live_..."}, {"name": "X-Region", "default": "eu-west-1"},
        {"name": "X-Auth-Mode", "choices": ["basic", "oauth2"]}]),
    "a key in the address": _with("remotes.0", {"type": "streamable-http", "url": ADDRESS + "/{key}?api_key={key}&region=eu-west-1",
                                                "variables": {"key": {"isRequired": True, "isSecret": True}}}),
    "ids in the address": _with("remotes.0.url", "https://mcp.example.com/v1/teams/3f2b8c1e-5a4d-4e6f-9b7a-1c2d3e4f5a6b/helpDeskTickets2"),
    "names under _meta": _with("_meta", {"x": {"tools": [{"name": "get_token", "stars": 3}], "key": "value"}}),
}


@pytest.mark.parametrize("data", ORDINARY.values(), ids=ORDINARY.keys())
def test_an_ordinary_server_is_not_refused(gitea, data):
    assert _propose(gitea, data)["name"] == "ticket-search" and server_json.summary(data)


# ---------- the time that the checks take ----------
ROW = ["a=", "key:1.1", "--token -", "-", "<", "{", "%", " ", '"', "'", "--x=", "a ", "token=<", "key:/", "key={a}&", "token={", "--token --", "x/key:/", "1.", "A",
       "aA1", "your ", "xx-", "bearer ", "/a", "a: ", "{a}", "token = ", "a@", "password:"]


def _argument(row: str, size: int) -> dict:
    return _args(_word((row * size)[:size]))


def _variable_of_many(row: str, size: int) -> dict:
    """An address that names a variable again and again, and a variable that holds a lot."""
    return _with("remotes.0", {"type": "sse", "url": ADDRESS + "?" + "key={a}&" * (size // 16) + "x=1",
                               "variables": {"a": {"isSecret": True, "default": (row * size)[:size // 3]}}})


def _many_variables(row: str, size: int) -> dict:
    """An argument with a long name, which the summary gives with each of its variables."""
    return _args({"type": "named", "name": "--" + "x" * (size // 3), "variables": {f"{row}{i}": {} for i in range(size // 60)}})


def _many_texts(row: str, size: int) -> dict:
    return _with("_meta", {"x" * 80: {"y" * 80: [{"name": row}] * (size // 80)}})


def _many_arguments(row: str, size: int) -> dict:
    return _args(*[_word(row[:20])] * (size // 90))


def _many_wrong(row: str, size: int) -> dict:
    return _args(*[{"type": "named", "value": row}] * (size // 90))


def _long_name(row: str, size: int) -> dict:
    return _env({"name": "aB" * (size // 4) + "_TOKEN", "choices": ["no"] * (size // 16)})


def _long_key(row: str, size: int) -> dict:
    return _with("_meta", {"x": {"aB" * (size // 4) + "_TOKEN": ["no"] * (size // 16)}})


def _seconds(data: dict) -> float:
    """The best of three, for everything that is done with a server.json when it is proposed and when the list is loaded."""
    best, text = 1e9, json.dumps(data)
    for _ in range(3):
        began = time.process_time()
        try:
            server_json.summary(share.server_json_of(text))
        except share.ShareError:
            pass
        try:  # also when an earlier rule refused the file
            server_json.summary(data)
            for _, value in server_json.strings(data):
                server_json._check_text("x", value)
        except server_json.Invalid:
            pass
        best = min(best, time.process_time() - began)
    return best


@pytest.mark.parametrize("build", [_argument, _variable_of_many, _many_variables, _many_texts, _many_arguments, _many_wrong,
                                   _long_name, _long_key])
def test_the_checks_take_time_in_proportion_to_the_size(build):
    """Four times the text may take four times as long; quadratic work takes sixteen times as long."""
    whole = share.FILE_MAX - 4096
    for row in ROW:
        small, large = _seconds(build(row, whole // 4)), _seconds(build(row, whole))
        assert large < 0.05 or (large < 9 * small and large < 3), (row, small, large)


def test_a_long_name_is_refused():
    with pytest.raises(server_json.Invalid, match="more than 200 characters"):
        server_json.check(_env({"name": "A" * 201}))
    server_json.check(_env({"name": "A" * 200}))


def test_every_pattern_of_the_checks_is_linear():
    """The others only match from one place."""
    searched = ("_TEMPLATE", "_BREAKS", "_SECRET", "_WORDS", "_ABOUT", "_GUIDANCE", "_SCHEME", "_PAIR", "_BEARER", "_NAMES")
    patterns = {name: p for name, p in vars(server_json).items() if isinstance(p, re.Pattern)}
    assert len(patterns) > 15
    for name, pattern in patterns.items():
        for row in ROW:
            for end in ("", "!", "\n"):
                took = []
                for size in (15_000, 60_000):
                    text, began = row * (size // len(row)) + end, time.process_time()
                    pattern.fullmatch(text)
                    for _ in pattern.finditer(text) if name in searched else ():
                        pass
                    took.append(time.process_time() - began)
                assert took[1] < 0.05 or took[1] < 9 * took[0], (name, row, end, took)


def test_a_file_that_is_nested_too_deep_is_refused(gitea):
    deep: object = "x"
    for _ in range(5000):
        deep = [deep]
    for data in (_with("_meta", {"x": deep}), _with("_meta", {"x": [[[[[[[[[[[[[[[[[[[["x"]]]]]]]]]]]]]]]]]]]]})):
        with pytest.raises(share.ShareError, match="deep"):
            _propose(gitea, data)


# ---------- names that only look like that of a secret ----------
@pytest.mark.parametrize(("name", "value"), [("MAX_TOKEN", "4000"), ("AUTH0_CLIENT_ID", "Zx9Qw7"), ("KMS_KEY_ID", "alias/tickets-1")])
def test_an_identifier_and_a_count_are_no_secrets(gitea, name, value):
    assert _propose(gitea, _env({"name": name, "default": value}, {"name": "X_AUTH", "default": "google"}))["name"]
    assert _propose(gitea, _args(_named("--auth", "google"), _word("--auth"), _word("github"), _word("--auth=okta")), "Other")["name"]


@pytest.mark.parametrize("variable", [{"name": "MAX_TOKEN", "default": "correcthorse"}, {"name": "VAULT_SECRET_ID", "default": "abc12"},
                                      {"name": "X_AUTH", "default": "correcthorse"}, {"name": "X_TOKEN", "default": "google"},
                                      {"name": "X_TOKEN", "default": "4000"}])
def test_no_secret_is_not_taken_on_the_word_of_the_sender_and_the_refusal_says_what_to_do(gitea, variable):
    with pytest.raises(share.ShareError, match="leave the value out all the same and write it in the description"):
        _propose(gitea, _env(variable | {"isSecret": False}))


@pytest.mark.parametrize("inner", ["x", 1, ["x"], {"a": "x"}, {}, None])
def test_a_variable_with_variables_of_its_own_is_refused(gitea, inner):
    odd = _with("remotes.0", {"type": "sse", "url": "https://{t}.example.com/", "variables": {"t": {"variables": inner}}})
    with pytest.raises(share.ShareError, match="variables"):
        _propose(gitea, odd)


def test_the_summary_can_be_made_of_everything_that_passes_the_check():
    """Every place of two whole files with every kind of value, also under keys that the format does not have."""
    header = {"name": "X-Region", "value": "{region}", "variables": {"region": {"default": "eu"}}}
    remote = _with("remotes.0", {"type": "sse", "url": "https://{t}.example.com/", "variables": {"t": {"default": "a"}}, "headers": [header]})
    passed = 0
    for base in (remote, PACKAGE, ORDINARY["docker"], _with("packages.0.transport", {"type": "sse", "url": ADDRESS, "headers": [header]}, PACKAGE)):
        places = [path.replace("[", ".").replace("]", "") for path, _, _ in server_json._walk(base) if path]
        for place in [*places, *(f"{p}.{key}" for p in places for key in ("variables", "name", "valueHint", "headers", "title"))]:
            for value in ("x", 1, None, True, [], ["x"], {}, {"x": "y"}, {"x": {}}):
                try:
                    data = _with(place, value, base)
                except (TypeError, IndexError, ValueError):
                    continue  # there is no such place
                try:
                    server_json.check(data)
                except server_json.Invalid:
                    continue
                assert all(isinstance(line, str) for line in server_json.summary(data)), place
                passed += 1
    assert passed > 100


def test_the_administrator_sees_every_name_a_program_can_show(gitea):
    github = {"name": "bank", "nameWithOwner": "bank/login", "display_name": "Other", "displayName": "Your Bank"}
    data = _with("title", "Tickets") | {"_meta": {
        "io.modelcontextprotocol.registry/publisher-provided": {"labels": [{"name": f"n{i}"} for i in range(50)], "github": github}}}
    _propose(gitea, data)
    lines = share.proposals(gitea.target)[0]["connection"]
    assert lines[1] == "Title: Tickets" and lines[2].startswith("Other name, which a program can show instead (_meta.")
    assert lines[2].endswith("github.displayName): Your Bank")
    assert all(any(line.endswith(f": {name}") for line in lines) for name in (*github.values(), "n0", "n49"))


@pytest.mark.parametrize("name", ["Authorization", "X-Api-Key", "PASSWORD", "client_secret"])
def test_an_input_with_the_name_of_a_secret_must_say_whether_it_is_one(name):
    with pytest.raises(share.ShareError, match="isSecret to true"):
        share.server_json_of(server_json.write(_with("remotes.0.headers.0", {"name": name})))


@pytest.mark.parametrize("text, why", [
    ('{"name": "a.b/c", "name": "a.b/d"}', "twice"), ("[]", "JSON object"), ("{", "not JSON"), ('{"version": NaN}', "number"),
    ("[" * 100_000, "not JSON"), (json.dumps(_with("title", "a\u202eb")), "invisible, bidi"),
])
def test_a_file_that_somebody_wrote_on_the_forge_is_read_strictly(text, why):
    with pytest.raises(share.ShareError, match=why):
        share.server_json_of(text)


def test_an_object_that_is_too_deep_or_has_an_odd_number_is_a_refusal():
    deep: dict = {}
    for _ in range(100_000):
        deep = {"a": deep}
    for odd in (_with("_meta", deep), _with("_meta", {"n": float("nan")}), [1]):
        with pytest.raises(share.ShareError):
            share.server_json_files(odd)
    while deep:  # taken apart by hand: Python's own way is recursive
        deep = deep.pop("a")


def test_the_example_in_the_docs_is_taken():
    page = (Path(__file__).parent.parent / "docs-site/src/content/docs/reference/mcp.md").read_text()
    example = json.loads(page.split("#### server.json\n")[1].split("```json\n")[1].split("```")[0])
    assert share.server_json_of(server_json.write(example))["name"] == "com.example/tickets"


def test_the_summary_says_what_a_program_would_do():
    assert server_json.summary(REMOTE) == [
        "Server name: com.example/tickets, version 1.0.0", "Connects to https://tickets.example.com/mcp (streamable-http)",
        "Header Authorization: the user is asked for it (secret, required)"]
    assert server_json.summary(PACKAGE) == [
        "Server name: com.example/notes, version 2.1.0",
        "Installs and runs the npm package @example/notes-mcp, version 2.1.0 on the user's machine (stdio)",
        "Runs it with npx", "Argument --folder: notes",
        "Environment variable NOTES_API_KEY: the user is asked for it (secret, required)",
        "Environment variable NOTES_LANGUAGE: the user is asked for it (default en)"]


# ---------- from proposal to approval ----------
def test_a_server_json_is_one_commit_with_the_mcp_md_and_shown_before_approval(gitea):
    made = _propose(gitea)
    listed = share.proposals(gitea.target)[0]
    assert listed["files"] == [{"path": "server.json", "text": server_json.write(REMOTE)}] and listed["checks"] == []
    assert listed["connection"] == server_json.summary(REMOTE)
    assert _approve(gitea, made["id"]) == "ticket-search"
    assert share.shared_mcp(gitea.target, "Ticket Search")[:2] == (MCP, server_json.write(REMOTE))


def test_the_facts_say_where_a_server_connects_to_and_which_package_it_starts(gitea):
    _propose(gitea, {**REMOTE, "packages": PACKAGE["packages"]})
    facts = share.proposals(gitea.target)[0]["facts"]
    assert facts == {"scripts": [], "executable": [], "connects": [
        "Connects to https://tickets.example.com/mcp (streamable-http)",
        "Installs and runs the npm package @example/notes-mcp, version 2.1.0 on the user's machine (stdio)"], "agents": [], "powers": []}


def test_without_a_server_json_everything_works_as_it_did(gitea):
    made = _propose(gitea, None)
    listed = share.proposals(gitea.target)[0]
    assert listed["files"] == [] and listed["connection"] is None
    _approve(gitea, made["id"])
    main, connection, version = share.shared_mcp(gitea.target, "ticket-search")
    assert (main, connection) == (MCP, None) and version
    share.propose(gitea.target, SKILL)
    assert "connection" not in share.proposals(gitea.target)[0]


def test_a_server_json_changed_on_the_forge_into_one_that_breaks_a_rule_is_not_approved(gitea):
    made = _propose(gitea)
    bad = server_json.write(_with("remotes.0.headers.0.value", SECRET))
    _put(gitea, gitea.pulls[made["id"]]["head"]["ref"], f"{FOLDER}/server.json", bad.encode())
    listed = share.proposals(gitea.target)[0]
    assert listed["connection"] == [] and "holds a value" in listed["checks"][0]
    with pytest.raises(share.ShareError, match="Reject this proposal"):
        _approve(gitea, made["id"])
    with _client(gitea) as client:
        preview = client.get(f"{srv.ADMIN_API}/{made['id']}/preview?sha={listed['sha']}", headers=_as(ALICE)).json()
    assert "holds a value" in preview["problem"] and preview["entry"] is None


def test_one_server_name_belongs_to_one_mcp_server(gitea):
    waiting = _propose(gitea, _with("name", "com.example/TICKETS"), "Other Tickets")
    _share(gitea)
    with pytest.raises(share.ShareError, match="another shared MCP server has the name"):
        _propose(gitea, REMOTE, "Third Tickets")
    with pytest.raises(share.ShareError, match="another shared MCP server has the name"):
        _approve(gitea, waiting["id"])


def test_a_new_version_shows_its_differences_and_can_be_withdrawn_and_put_back(gitea):
    _share(gitea)
    first = gitea.log[-1]["sha"]
    version = share.shared_mcp(gitea.target, "ticket-search")[2]
    newer = _with("version", "1.1.0", _with("remotes.0.url", "https://tickets.example.com/v2/mcp"))
    with pytest.raises(share.ShareError, match="its version did not"):
        _propose(gitea, _with("version", "1.0.0", newer), update=version)
    with pytest.raises(share.ShareError, match="fetch it again with get_mcp"):
        _propose(gitea, newer, update="a" * 40)
    with pytest.raises(share.ShareError, match="nothing to update"):
        _propose(gitea, REMOTE, update=version)

    made = _propose(gitea, newer, update=version)
    assert made["update"] == share.Update([], ["server.json"], [], ["MCP.md"])
    assert gitea.pulls[made["id"]]["head"]["ref"].startswith("share-mcp-update/ticket-search-")
    listed = share.proposals(gitea.target)[0]
    assert listed["update"] == {"same": ["MCP.md"], "changes": [
        {"path": "server.json", "change": "changed", "old": server_json.write(REMOTE)}]}
    assert listed["connection"] == server_json.summary(newer) and listed["skill_md"] == MCP
    mine = share.proposals_of(gitea.target, "alice")[0]
    assert (mine["kind"], mine["update"], mine["state"]) == ("mcp", True, "waiting")
    _approve(gitea, made["id"])
    assert share.shared_mcp(gitea.target, "ticket-search")[1] == server_json.write(newer)

    current = share.shared_mcp(gitea.target, "ticket-search")[2]
    share.withdraw(gitea.target, "mcp", "ticket-search", current)
    with pytest.raises(share.ShareError, match="no shared MCP server named ticket-search"):
        share.shared_mcp(gitea.target, "ticket-search")
    look = share.changes(gitea.target, "mcp", "ticket-search", first)
    assert look["problem"] == "" and [c["path"] for c in look["changes"]] == ["MCP.md", "server.json"]
    share.restore(gitea.target, "mcp", "ticket-search", first, "")
    assert share.shared_mcp(gitea.target, "ticket-search")[1] == server_json.write(REMOTE)


def test_a_new_version_can_add_or_remove_the_server_json_and_leaves_other_files_alone(gitea):
    _share(gitea, None)
    _put(gitea, "main", f"{FOLDER}/README.md", b"by hand")
    made = _propose(gitea, REMOTE, update=share.shared_mcp(gitea.target, "ticket-search")[2])
    assert made["update"] == share.Update(["server.json"], [], [], ["MCP.md", "README.md"])
    _approve(gitea, made["id"])
    made = _propose(gitea, None, update=share.shared_mcp(gitea.target, "ticket-search")[2])
    assert made["update"].removed == ["server.json"] and share.proposals(gitea.target)[0]["connection"] is None
    _approve(gitea, made["id"])
    assert set(gitea._files_of("main")) == {f"{FOLDER}/MCP.md", f"{FOLDER}/README.md"}


def test_a_new_text_keeps_the_connection_that_did_not_change(gitea):
    _share(gitea)
    made = _propose(gitea, update=share.shared_mcp(gitea.target, "ticket-search")[2], text=MCP + "\nMore.\n")
    listed = share.proposals(gitea.target)[0]
    assert made["update"].same == ["server.json"] and listed["connection"] == server_json.summary(REMOTE)


def _shared_with_a_bad_server_json(gitea) -> tuple[str, int]:
    """A shared MCP server whose server.json breaks a rule (pushed on the forge), and a waiting new version of it that
    changes only the MCP.md. Returns the version that is shared and the id of the proposal."""
    _share(gitea)
    _put(gitea, "main", f"{FOLDER}/server.json", server_json.write(_with("remotes.0.headers.0.value", SECRET)).encode())
    _, server, version = share.shared_mcp(gitea.target, "ticket-search")
    assert server == ""
    made = _propose(gitea, _with("version", "1.0.1"), update=version, text=MCP + "\nMore.\n")
    branch = gitea.pulls[made["id"]]["head"]["ref"]
    _put(gitea, branch, f"{FOLDER}/server.json", base64.b64decode(gitea.files[("main", f"{FOLDER}/server.json")]))
    return version, made["id"]


def test_a_new_version_that_leaves_a_bad_server_json_as_it_is_says_so_and_is_not_approved(gitea):
    _, number = _shared_with_a_bad_server_json(gitea)
    listed = share.proposals(gitea.target)[0]
    assert listed["update"]["same"] == ["server.json"] and listed["files"] == []
    assert listed["connection"] == [] and listed["facts"]["connects"] == []
    assert len(listed["checks"]) == 1 and "holds a value" in listed["checks"][0] and SECRET not in listed["checks"][0]
    assert "this new version does not change it" in listed["checks"][0]
    with pytest.raises(share.ShareError, match="holds a value.*Reject this proposal") as e:
        _approve(gitea, number)
    assert e.value.status == 409 and gitea.pulls[number]["merged"] is False


@pytest.mark.parametrize("content", [b"\xff\xfe", b"x" * (share.ANSWER_MAX + 1)], ids=["not text", "too big"])
def test_a_shared_server_json_that_cannot_be_read_does_not_hide_the_proposal(gitea, content):
    _, number = _shared_with_a_bad_server_json(gitea)
    for ref in ("main", gitea.pulls[number]["head"]["ref"]):
        _put(gitea, ref, f"{FOLDER}/server.json", content)
    gitea.snapshots[gitea.bases[gitea.pulls[number]["head"]["ref"]]][f"{FOLDER}/server.json"] = (
        base64.b64encode(content).decode(), "file")
    listed = share.proposals(gitea.target)[0]
    assert listed["connection"] == [] and "server.json" in listed["checks"][0]
    with pytest.raises(share.ShareError, match="Reject this proposal"):
        _approve(gitea, number)


@pytest.mark.parametrize("server", [_with("version", "1.0.1"), None], ids=["repaired", "removed"])
def test_a_bad_shared_server_json_can_be_repaired_or_removed_with_a_new_version(gitea, server):
    version, number = _shared_with_a_bad_server_json(gitea)
    share.reject(gitea.target, number)
    made = _propose(gitea, server, update=version)
    assert share.proposals(gitea.target)[0]["checks"] == []
    _approve(gitea, made["id"])
    assert share.shared_mcp(gitea.target, "ticket-search")[1] == (server_json.write(server) if server else None)


def test_a_shared_mcp_server_with_a_bad_server_json_can_be_withdrawn(gitea):
    version, _ = _shared_with_a_bad_server_json(gitea)
    share.withdraw(gitea.target, "mcp", "ticket-search", version)
    assert not gitea._files_of("main")


def test_the_checks_name_the_text_and_the_server_json_when_both_cannot_be_used(gitea):
    made = _propose(gitea)
    branch = gitea.pulls[made["id"]]["head"]["ref"]
    _put(gitea, branch, f"{FOLDER}/MCP.md", b"no frontmatter\n")
    _put(gitea, branch, f"{FOLDER}/server.json", b"[1]\n")
    found = share.proposals(gitea.target)[0]["checks"][0]
    assert "MCP.md must start with a frontmatter block" in found and "server.json" in found


def test_an_earlier_version_with_the_server_name_of_another_is_not_put_back(gitea):
    _share(gitea)
    first = gitea.log[-1]["sha"]
    share.withdraw(gitea.target, "mcp", "ticket-search", share.shared_mcp(gitea.target, "ticket-search")[2])
    _share(gitea, REMOTE, "Other Tickets")
    with pytest.raises(share.ShareError, match="another shared MCP server has the name"):
        share.restore(gitea.target, "mcp", "ticket-search", first, "")


@pytest.mark.anyio
async def test_the_tools_share_fetch_and_update_an_mcp_server_with_its_server_json(gitea):
    reviewer = FakeReviewer({"verdict": "ok", "summary": "Fine.", "points": []})
    async with Client(srv.build_server(lambda: FakeStore(), share_target=gitea.target, reviewer=reviewer)) as client:
        plain = await client.call_tool("share_mcp", {"mcp_md": MCP.replace("Ticket Search", "Plain")})
        refused = await client.call_tool("share_mcp", {"mcp_md": MCP, "server_json": _with("version", "latest")})
        made = await client.call_tool("share_mcp", {"mcp_md": MCP, "server_json": REMOTE})
        assert _wait_for(lambda: len(reviewer.seen) == 2)
        _approve(gitea, 8)
        got = _text(await client.call_tool("get_mcp", {"name": "Ticket Search"}))
        version = got.split("update: ")[1].split("\n")[0]
        again = await client.call_tool("share_mcp", {"mcp_md": MCP, "update": version,
                                                     "server_json": _with("version", "1.0.1")})
        assert _wait_for(lambda: len(reviewer.seen) == 3)
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert "will not be in the MCP registry" in _text(plain) and refused.is_error and "exact version" in _text(refused)
    assert "MCP server ticket-search with its server.json is waiting" in _text(made)
    assert "a new version of MCP server ticket-search is waiting for approval in Commonbook (changed: server.json)" in _text(again)
    assert server_json.write(REMOTE) in got and got.endswith(f"{srv.FENCE_BEGIN}\n{MCP}\n{srv.FENCE_END}")
    assert sorted(len(files) for files in reviewer.seen_files) == [0, 1, 1] and "MCP.md" in reviewer.updates[-1]
    assert "never make them up" in tools["share_mcp"].description


def test_the_reviewer_reads_the_mcp_md_and_server_json_by_name():
    text = proposal_text("a\n", [("server.json", "{}\n")], "{}", "mcp")
    assert text.startswith("===== new version of a shared MCP server =====\n") and "file: MCP.md (1 lines)" in text
    assert "SKILL.md" not in text


# ---------- the API ----------
def _shape(name: str) -> Draft202012Validator:
    api = yaml.safe_load((Path(__file__).parent / "registry-openapi.yaml").read_text())
    return Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": api["components"]},
                                format_checker=FormatChecker())


def test_the_answers_have_the_shapes_of_the_official_api(gitea):
    _share(gitea)
    _share(gitea, PACKAGE, "Notes")
    with _client(gitea) as client:
        listed = client.get(SERVERS + "?limit=1&version=latest")
        versions = client.get(SERVERS + "/com.example%2Fnotes/versions")
        one = client.get(SERVERS + "/com.example%2Ftickets/versions/latest")
        same = client.get(SERVERS + "/com.example%2Ftickets/versions/1.0.0")
    for answer, shape in ((listed, "ServerList"), (versions, "ServerList"), (one, "ServerResponse")):
        assert answer.status_code == 200 and answer.headers["content-type"] == "application/json"
        _shape(shape).validate(answer.json())
    assert not _shape("ServerList").is_valid({"servers": [{"server": {"name": "x"}}]})  # the shapes do refuse something
    assert one.json() == same.json() == {"server": {"$schema": server_json.SCHEMA_URL} | REMOTE, "_meta": {registry.OFFICIAL: {
        "status": "active", "isLatest": True, **dict.fromkeys(("statusChangedAt", "publishedAt", "updatedAt"), "2026-12-20T10:00:00Z")}}}
    assert versions.json()["metadata"] == {"count": 1} and listed.json()["metadata"]["nextCursor"]


def test_pages_and_filters(gitea):
    for i in range(5):
        _share(gitea, _with("name", f"com.example/{'Even' if i % 2 == 0 else 'odd'}-{i}", _with("version", f"1.0.{i}")), f"Server {i}")
    everything = [f"com.example/{n}" for n in ("Even-0", "Even-2", "Even-4", "odd-1", "odd-3")]
    with _client(gitea) as client:
        assert _names(client) == _names(client, "?cursor=&search=&limit=") == everything
        seen, cursor = [], ""
        while True:
            body = client.get(SERVERS, params={"limit": 2, "cursor": cursor}).json()
            seen += [e["server"]["name"] for e in body["servers"]]
            assert body["metadata"]["count"] == len(body["servers"])
            cursor = body["metadata"].get("nextCursor")
            if cursor is None:
                break
        assert seen == everything
        assert _names(client, "?search=EVEN") == everything[:3] and _names(client, "?search=nothing") == []
        assert _names(client, "?version=1.0.3") == [everything[4]] and _names(client, "?limit=1000&version=latest") == everything
        assert _names(client, "?updated_since=2026-12-20T10:00:00Z&include_deleted=true") == everything
        assert _names(client, "?updated_since=2026-12-20T11:00:00%2B00:30") == []


@pytest.mark.parametrize("query", ["limit=0", "limit=-1", "limit=x", "cursor=***", "cursor=_w", "updated_since=yesterday",
                                   "updated_since=2026-12-20", "updated_since=2026-13-40T10:00:00Z", "include_deleted=maybe"])
def test_a_parameter_that_is_not_valid_is_named_in_a_400(gitea, query):
    with _client(gitea) as client:
        answer = client.get(f"{SERVERS}?{query}")
    assert answer.status_code == 400 and query.split("=")[0] in answer.json()["error"]


@pytest.mark.parametrize("path", ["/com.example%2Fnope/versions", "/com.example%2Ftickets/versions/9.9.9", "/com.example%2Ftickets",
                                  "/com.example%2Fnope/versions/latest", "/x/versions", "/com.example%2Ftickets/status"])
def test_what_is_not_there_is_a_404(gitea, path):
    _share(gitea)
    with _client(gitea) as client:
        answer = client.get(SERVERS + path)
    assert answer.status_code == 404 and answer.json()["error"]


def test_nothing_can_be_written(gitea):
    _share(gitea)
    with _client(gitea) as client:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for path in (SERVERS, SERVERS + "/com.example%2Ftickets/versions/1.0.0", SERVERS + "/com.example%2Ftickets/status"):
                assert client.request(method, path, headers=_as(ALICE), json={}).status_code == 405
        assert client.post("/v0.1/publish", headers=_as(ALICE), json=REMOTE).status_code == 404
        assert _names(client) == ["com.example/tickets"]


def test_only_what_an_administrator_approved_is_listed(gitea):
    _propose(gitea, _with("name", "com.example/waiting"), "Waiting")
    rejected = _propose(gitea, _with("name", "com.example/rejected"), "Rejected")
    share.reject(gitea.target, rejected["id"])
    _share(gitea, None, "No Connection")
    _share(gitea)
    text = server_json.write(PACKAGE).encode()
    for path in ("skills/a/server.json", "other/a/server.json", "mcps/alone/server.json", "mcps/a/deep/server.json",
                 "mcps/a/deep/MCP.md", "server.json"):
        _put(gitea, "main", path, text)
    _put(gitea, "main", "mcps/link/MCP.md", b"x")
    _put(gitea, "main", "mcps/link/server.json", b"elsewhere")
    gitea.types[("main", "mcps/link/server.json")] = "symlink"
    with _client(gitea) as client:
        assert _names(client) == ["com.example/tickets"]


def test_a_server_json_that_breaks_a_rule_or_shares_its_name_is_left_out(gitea, caplog):
    _share(gitea)
    for folder, data in (("bad", b"{"), ("twin-a", server_json.write(PACKAGE).encode()), ("twin-b", server_json.write(PACKAGE).encode())):
        _put(gitea, "main", f"mcps/{folder}/MCP.md", b"x")
        _put(gitea, "main", f"mcps/{folder}/server.json", data)
    gitea.record("by hand")
    with _client(gitea) as client:
        assert _names(client) == ["com.example/tickets"]
    assert all(f"leaves out mcps/{folder}" in caplog.text for folder in ("bad", "twin-a", "twin-b"))


def test_an_approval_withdrawal_and_restore_count_at_once(gitea):
    made = _propose(gitea)
    with _client(gitea) as client:
        assert _names(client) == []
        sha = gitea.pulls[made["id"]]["head"]["sha"]
        assert client.post(f"{srv.ADMIN_API}/{made['id']}/approve", headers=_as(ALICE), json={"sha": sha}).status_code == 200
        assert _names(client) == ["com.example/tickets"]
        first, where = gitea.log[-1]["sha"], f"{srv.ADMIN_SHARED}/mcp/ticket-search"
        version = share.shared_mcp(gitea.target, "ticket-search")[2]
        assert client.post(where + "/withdraw", headers=_as(ALICE), json={"version": version}).json()["ok"]
        assert _names(client) == []
        assert client.get(SERVERS + "/com.example%2Ftickets/versions/latest").status_code == 404
        assert client.post(where + "/restore", headers=_as(ALICE), json={"commit": first, "version": ""}).json()["ok"]
        assert _names(client) == ["com.example/tickets"]


def test_a_change_on_the_forge_itself_shows_when_the_list_is_no_longer_fresh(gitea, monkeypatch):
    _share(gitea)
    with _client(gitea) as client:
        assert _names(client) == ["com.example/tickets"]
        calls = len(gitea.calls)
        assert _names(client) == ["com.example/tickets"] and len(gitea.calls) == calls  # from memory
        del gitea.files[("main", f"{FOLDER}/server.json")]
        monkeypatch.setattr(registry, "FRESH_SECONDS", 0.0)
        assert _names(client) == []


def test_an_unchanged_branch_costs_two_small_calls(gitea, monkeypatch):
    _share(gitea)
    with _client(gitea) as client:
        _names(client)
        monkeypatch.setattr(registry, "FRESH_SECONDS", 0.0)
        calls = len(gitea.calls)
        assert _names(client) == ["com.example/tickets"] and len(gitea.calls) == calls + 2


def _dates(client, query: str = "") -> dict[str, str | None]:
    listed = client.get(SERVERS + query).json()
    _shape("ServerList").validate(listed)
    return {e["server"]["name"]: e["_meta"][registry.OFFICIAL].get("updatedAt") for e in listed["servers"]}


def test_the_date_is_that_of_the_approval_and_left_out_when_nobody_knows_it(gitea):
    _share(gitea)  # proposed on 2026-12-01 in the history of the fake, merged on 2026-12-20
    _put(gitea, "main", "mcps/pushed/MCP.md", b"x")
    _put(gitea, "main", "mcps/pushed/server.json", server_json.write(PACKAGE).encode())
    gitea.record("by hand")  # a commit can be older than the day it was pushed
    with _client(gitea) as client:
        assert _dates(client) == {"com.example/tickets": "2026-12-20T10:00:00Z", "com.example/notes": None}
        assert _dates(client, "?updated_since=2026-12-21T00:00:00Z") == {"com.example/notes": None}  # it can be newer


def test_a_merge_into_another_branch_is_no_approval(gitea, monkeypatch):
    _share(gitea)
    real = share.history
    monkeypatch.setattr(share, "history", lambda target, tip, page: {
        ("f" * 40 if sha == tip else sha): commit for sha, commit in real(target, tip, page).items()})  # not on the line of main
    with _client(gitea) as client:
        assert _dates(client) == {"com.example/tickets": None}


# ---------- a forge that fails or is slow ----------
def test_without_the_forge_the_last_list_is_served_for_a_while_and_then_503_never_an_empty_list(gitea, monkeypatch, caplog):
    _share(gitea)
    with _client(gitea) as client:
        gitea.status = 500
        cold = client.get(SERVERS)
        assert cold.status_code == 503 and cold.headers["retry-after"] == "5" and "servers" not in cold.json()
        calls = len(gitea.calls)
        assert client.get(SERVERS).status_code == 503 and len(gitea.calls) == calls  # not asked again at once
        gitea.status = None
        monkeypatch.setattr(registry, "RETRY_SECONDS", 0.0)
        assert _names(client) == ["com.example/tickets"]
        gitea.status = 404
        monkeypatch.setattr(registry, "FRESH_SECONDS", 0.0)
        assert _names(client) == ["com.example/tickets"]
        monkeypatch.setattr(registry, "STALE_SECONDS", 0.0)
        assert client.get(SERVERS).status_code == client.get(SERVERS + "/com.example%2Ftickets/versions/latest").status_code == 503
    assert "could not read the shared repository" in caplog.text and TOKEN not in caplog.text


def test_after_a_withdrawal_a_forge_that_is_gone_does_not_bring_the_old_list_back(gitea):
    _share(gitea)
    with _client(gitea) as client:
        _names(client)
        version = share.shared_mcp(gitea.target, "ticket-search")[2]
        client.post(f"{srv.ADMIN_SHARED}/mcp/ticket-search/withdraw", headers=_as(ALICE), json={"version": version})
        gitea.status = 500
        assert client.get(SERVERS).status_code == 503


def test_a_hanging_forge_does_not_hang_the_registry(gitea, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(registry, "WAIT_SECONDS", 0.3)
    monkeypatch.setattr(share, "certain_tip", lambda _: release.wait(10) and "")
    with _client(gitea) as client:
        began = time.monotonic()
        assert client.get(SERVERS).status_code == 503 and client.get(srv.HEALTH_PATH).status_code == 200
        assert time.monotonic() - began < 3
        release.set()


def test_a_forge_that_is_slower_than_a_request_waits_still_gives_the_list(gitea, monkeypatch):
    _share(gitea)
    real = share.server_files

    def slow(*args):
        time.sleep(1)
        return real(*args)

    monkeypatch.setattr(share, "server_files", slow)
    monkeypatch.setattr(registry, "WAIT_SECONDS", 0.2)
    with _client(gitea) as client:
        assert client.get(SERVERS).status_code == 503
        assert _wait_for(lambda: client.get(SERVERS).status_code == 200)
        assert _names(client) == ["com.example/tickets"]


def test_the_dates_never_hold_up_the_list(gitea, monkeypatch):
    _share(gitea)
    gitea.slow_history = 2.0
    monkeypatch.setattr(registry, "WAIT_SECONDS", 1.5)
    monkeypatch.setattr(registry, "DATES_SECONDS", 0.1)
    with _client(gitea) as client:
        assert _dates(client) == {"com.example/tickets": None}
        assert _wait_for(lambda: _dates(client) == {"com.example/tickets": "2026-12-20T10:00:00Z"})


def test_dates_that_cannot_be_read_never_fail_the_list_and_are_asked_again(gitea, monkeypatch):
    _share(gitea)
    monkeypatch.setattr(registry, "FRESH_SECONDS", 0.0)
    with monkeypatch.context() as broken:
        def fail(*_):
            raise TimeoutError

        broken.setattr(share, "history", fail)
        with _client(gitea) as client:
            assert _dates(client) == _dates(client) == {"com.example/tickets": None}
    with _client(gitea) as client:
        assert _dates(client) == {"com.example/tickets": "2026-12-20T10:00:00Z"}


def test_a_branch_that_is_not_found_is_no_empty_list(gitea, monkeypatch):
    _share(gitea)
    with _client(gitea) as client:
        gitea.branch_status = 404
        assert client.get(SERVERS).status_code == 503
        gitea.branch_status = None
        monkeypatch.setattr(registry, "RETRY_SECONDS", 0.0)
        assert _names(client) == ["com.example/tickets"]
        monkeypatch.setattr(registry, "FRESH_SECONDS", 0.0)
        gitea.branch_status = 404
        assert _names(client) == ["com.example/tickets"]
        gitea.is_empty = True  # it had commits a moment ago
        assert _names(client) == ["com.example/tickets"]


def test_a_new_repository_that_the_forge_calls_empty_is_an_empty_list(gitea):
    gitea.branch_status, gitea.is_empty = 404, True
    with _client(gitea) as client:
        assert client.get(SERVERS).json() == {"servers": [], "metadata": {"count": 0}}


def test_a_page_has_a_bounded_size_and_the_next_one_goes_on(gitea, monkeypatch):
    monkeypatch.setattr(registry, "PAGE_MAX", 1500)
    for i in range(5):
        _share(gitea, _with("name", f"com.example/s{i}"), f"Server {i}")
    with _client(gitea) as client:
        seen, cursor, pages = [], "", 0
        while cursor is not None:
            answer = client.get(SERVERS, params={"limit": 100, "cursor": cursor})
            assert len(answer.text) < 3000
            seen += [e["server"]["name"] for e in answer.json()["servers"]]
            cursor, pages = answer.json()["metadata"].get("nextCursor"), pages + 1
    assert seen == [f"com.example/s{i}" for i in range(5)] and pages > 1


def test_a_request_does_not_make_the_json_of_a_server_again(gitea, monkeypatch):
    _share(gitea, _with("_meta", {"x": {"pad": ["lorem ipsum"] * 1000}}))
    with _client(gitea) as client:
        _names(client)
        made, real = [], json.dumps
        monkeypatch.setattr(json, "dumps", lambda data, **more: made.append(len(real(data))) or real(data, **more))
        assert client.get(SERVERS).status_code == 200 and client.get(SERVERS + "/com.example%2Ftickets/versions/latest").status_code == 200
    assert max(made) < 1000


def test_only_so_many_requests_wait_for_the_forge(gitea, monkeypatch):
    monkeypatch.setattr(registry, "WAITING_MAX", 0)
    monkeypatch.setattr(share, "certain_tip", lambda _: time.sleep(1) or "")
    with _client(gitea) as client:
        began = time.monotonic()
        assert client.get(SERVERS).status_code == 503 and time.monotonic() - began < 0.9
        assert _wait_for(lambda: client.get(SERVERS).status_code == 200)  # the look at the forge went on


def test_anonymous_requests_do_not_take_the_place_of_one_that_is_signed_in(gitea, monkeypatch):
    _share(gitea)
    monkeypatch.setattr(registry, "WAITING_MAX", 3)
    release, real = threading.Event(), share.certain_tip
    monkeypatch.setattr(share, "certain_tip", lambda target: release.wait(5) and real(target))
    with _client(gitea) as client, ThreadPoolExecutor(21) as pool:
        try:
            anonymous = [pool.submit(client.get, SERVERS) for _ in range(20)]
            assert _wait_for(lambda: sum(a.done() for a in anonymous) == 17)
            signed_in = pool.submit(client.get, SERVERS, headers=_as(BOB))
            time.sleep(0.3)
            assert not signed_in.done()
        finally:
            release.set()
        assert signed_in.result(10).status_code == 200
        assert sorted(a.result(10).status_code for a in anonymous) == [200] * 3 + [503] * 17


def test_a_thread_that_cannot_start_does_not_keep_the_registry_stuck(gitea, monkeypatch):
    _share(gitea)
    with _client(gitea) as client:
        with monkeypatch.context() as broken:
            def fail(*_, **__):
                raise RuntimeError("can't start new thread")

            broken.setattr(registry.threading, "Thread", fail)
            assert client.get(SERVERS).status_code == 503
        assert _names(client) == ["com.example/tickets"]


@pytest.mark.anyio
async def test_a_read_that_began_before_a_withdrawal_is_not_kept(gitea, monkeypatch):
    _share(gitea)
    held = registry.Registry(gitea.target)
    reading, go = threading.Event(), threading.Event()
    real = share.server_files

    def slow(*args):
        found = real(*args)
        reading.set()
        go.wait(5)
        return found

    monkeypatch.setattr(share, "server_files", slow)
    async with anyio.create_task_group() as group:
        group.start_soon(held.entries)
        await anyio.to_thread.run_sync(reading.wait, 5)
        share.withdraw(gitea.target, "mcp", "ticket-search", share.shared_mcp(gitea.target, "ticket-search")[2])
        held.forget()
        go.set()
    assert await held.entries() == []


# ---------- who may read it ----------
def test_it_is_off_unless_it_is_switched_on(gitea):
    _share(gitea)
    assert registry.load_mode({}) == registry.load_mode({registry.MODE_ENV: "off"}) == ""
    with _client(gitea, "") as client:
        assert client.get(SERVERS).status_code == 401 and client.get(SERVERS, headers=_as(ALICE)).status_code == 404
        assert "access-control-allow-origin" not in client.options(SERVERS).headers


@pytest.mark.parametrize("value", ["on", "true", "1", "yes", "Open", "public", "token,open"])
def test_no_other_word_switches_it_on(value, monkeypatch, capsys):
    with pytest.raises(ValueError, match="off, token"):
        registry.load_mode({registry.MODE_ENV: value})
    monkeypatch.setenv(registry.MODE_ENV, value)
    assert srv.main(["--transport", "http"]) == 2 and registry.MODE_ENV in capsys.readouterr().err


def test_the_token_mode_needs_a_token_and_both_need_sharing(gitea, monkeypatch, capsys):
    for name in (srv.TOKEN_ENV, srv.TOKENS_ENV, srv.ADMINS_ENV, share.URL_ENV, share.REPO_ENV, share.TOKEN_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(registry.MODE_ENV, "open")
    assert srv.main(["--transport", "http"]) == 2 and "needs sharing" in capsys.readouterr().err
    with pytest.raises(srv.ConfigError, match="no token is configured"):
        _client(gitea, "token", "127.0.0.1", tokens=False)


def test_the_token_mode_takes_every_commonbook_token_and_nothing_else(gitea):
    _share(gitea)
    with _client(gitea, "token") as client:
        for path in (SERVERS, SERVERS + "/com.example%2Ftickets/versions/latest"):
            refused = client.get(path)
            assert refused.status_code == 401 and refused.headers["www-authenticate"].startswith("Bearer")
            assert refused.headers["access-control-allow-origin"] == "*" and "tickets" not in refused.text
            assert client.get(path, headers=_as("wrong" * 8)).status_code == 401
            assert client.get(path, headers=_as(BOB)).status_code == 200


def test_open_opens_the_registry_and_nothing_else(gitea):
    _share(gitea)
    with _client(gitea, "open") as client:
        assert _names(client) == ["com.example/tickets"]
        for path in (srv.MCP_PATH, srv.ADMIN_API, srv.ADMIN_SHARED, "/v0.1", "/v0.1/serversx", "/v0.1/publish", srv.HINT_PATH):
            assert client.get(path).status_code == 401, path


@pytest.mark.parametrize("mode", registry.MODES)
def test_every_answer_has_the_cors_headers_github_asks_for(gitea, mode):
    _share(gitea)
    with _client(gitea, mode) as client:
        for path in (SERVERS, SERVERS + "?limit=0", SERVERS + "/com.example%2Ftickets/versions/latest", SERVERS + "/a%2Fb/versions"):
            preflight = client.options(path, headers={"Origin": "https://example.com", "Access-Control-Request-Method": "GET"})
            assert preflight.status_code == 204 and preflight.content == b""
            for answer in (preflight, client.get(path, headers={"Origin": "https://example.com"}), client.get(path, headers=_as(ALICE))):
                assert answer.headers.get_list("access-control-allow-origin") == ["*"]
                assert answer.headers["access-control-allow-methods"] == "GET, OPTIONS"
                assert answer.headers["access-control-allow-headers"] == "Authorization, Content-Type"
        assert "access-control-allow-origin" not in client.get(srv.HEALTH_PATH).headers
