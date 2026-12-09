---
title: MCP server and HTTP API
description: The tools and endpoints of the Commonbook server.
---
The server speaks MCP over streamable HTTP on `/mcp`, and over stdio for a local Claude Code
(`commonbook-mcp`, the default transport).

## Tools

### `find_existing`

Searches the index for work that does what the agent is about to do.

| Parameter | Type | Meaning |
|---|---|---|
| `intent` | string, 1 to 1000 characters | what the agent is about to do or build, in a sentence or two |
| `k` | integer, 1 to 20, default 5 | how many distinct results |
| `kinds` | list of `skill`, `mcp`, `tool`, `doc` | only these kinds; all when left out |

It returns Markdown: per hit the kind, name, repository and path, a link, a short quoted summary, the owner, the
version and when it last changed. The answer is marked as data, not instructions, which reduces the risk of prompt
injection from indexed text but does not remove it: summaries come from your repositories and stay untrusted.

**Relevance floor.** A hit is only returned when its cosine similarity to the intent is at least
`COMMONBOOK_FIND_MIN_SIM` (default `0.40`, the same measure and default as the hook's `COMMONBOOK_HINT_MIN_SIM`).
Hits below the floor are not listed, so a weak match is not presented as an answer. When nothing passes, the answer
says that explicitly and gives only the best score, for example
`Nothing in the index matched strongly enough, so building is fine (best similarity 0.371, floor 0.4).`
Two kinds of hit are kept below the floor: one whose intent names it literally (an identifier-like name such as
`talk.sh` or `netbox-sync`), and one without a usable score. Fewer than `k` results can therefore come back.
An invalid value logs a warning at start and falls back to `0.40`. `COMMONBOOK_FIND_MIN_SIM=0` switches the floor off. See
[Environment](../environment/).

### `report_outcome`

**Optional.** Records what the agent decided after a search. Nothing depends on it: the hook measures reuse by
itself, with the hits it shows and the hits the agent then uses (see
[Was the hit used?](../../guides/claude-code/#was-the-hit-used)). Call it when you want the agent's own reason, for
example why it built instead of reusing.

| Parameter | Type | Meaning |
|---|---|---|
| `intent` | string | the intent it searched for |
| `outcome` | `reused`, `extended` or `built` | what it did |
| `repo`, `kind`, `path` | strings | the work it reused or extended |
| `reason` | string | required for `built`: why nothing that exists fits |

### Try it with curl

MCP over streamable HTTP is a short conversation: `initialize` first, then every call carries the session id the
server gave you. Run this on the machine where the server runs, from the `commonbook` directory. The token is read
from `.env` and never printed:

```sh
TOKEN=$(grep '^COMMONBOOK_MCP_TOKEN=' .env | cut -d= -f2-)
URL=http://127.0.0.1:8080/mcp

# 1. initialize; the answer carries an Mcp-Session-Id header
SID=$(curl -si "$URL" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}' \
  | tr -d '\r' | sed -n 's/^mcp-session-id: //Ip')

# 2. tell the server you are ready (answers 202, no body)
curl -s -o /dev/null "$URL" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H "Mcp-Session-Id: $SID" -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'

# 3. call find_existing; the answer is one server-sent event, so keep only its data line
curl -s "$URL" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -H "Mcp-Session-Id: $SID" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"find_existing","arguments":{"intent":"check whether containers have a health check","k":3}}}' \
  | sed -n 's/^data: //p' | jq -r '.result.content[0].text'
```

Send an `Accept` header that lists both `application/json` and `text/event-stream`: the MCP specification asks
for it, and stricter clients and proxies refuse a request without it. Without a valid token every call answers 401.

The hook endpoint is plain JSON and needs no session:

```sh
curl -s http://127.0.0.1:8080/hint -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"intent": "check whether containers have a health check", "k": 3}' | jq '.hits[] | {kind, name, path}'
```

## HTTP endpoints

| Path | Token | What |
|---|---|---|
| `POST /mcp` | yes | MCP (streamable HTTP) |
| `POST /hint` | yes | for the hook: `{"intent": "...", "k": 1..5}` returns the top hits as compact JSON. Limits below |
| `POST /signal` | yes | for the hook: a hit it showed or that the agent used. Body below; answers `{"recorded": n}` |
| `GET /healthz` | no | `ok` when the server process is up |
| `GET /metrics` | no, unless `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` (set it when the server is reachable beyond localhost) | Prometheus text: eval scores, artifacts per kind, searches and outcomes per agent, hook hits shown and used per agent (`commonbook_hint_hits_total`); 503 when the database is unreachable |

`POST /hint` and `POST /signal` are meant for the hook, not for browsers, and are strict:

- the body is at most 16 KiB (413 above that, also when the request has no `Content-Length`);
- the `Content-Type` must be `application/json` (415 otherwise);
- a request that carries an `Origin` header is refused (403) unless the server listens on loopback and the origin is
  a loopback one. No browser client uses these routes. `/metrics` gets the same Host and Origin checks.

The `POST /signal` body has exactly these fields; anything else is a 400:

| Field | Value |
|---|---|
| `event` | `shown` or `used` |
| `session` | 16 lower-case hex characters (the hook sends a sha256 prefix of its session id) |
| `via` | `used` only: `read`, `bash`, `skill`, `webfetch`, `mcp` or `other` |
| `hits` | 1 to 5 objects with `repo`, `kind` (`skill`, `mcp`, `tool`, `doc`) and `path`, plus `seconds` (0 to 604800) for `used` |

Each hit is recorded once per event and session (a repeat answers `{"recorded": 0}`), and a `used` hit also counts
as `shown`. 503 when the database is unreachable.

The token goes in `Authorization: Bearer <token>`. Without any token configured the server refuses to listen on
anything but `127.0.0.1`, `localhost` or `::1`.
