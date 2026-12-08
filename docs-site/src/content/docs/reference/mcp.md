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

### `report_outcome`

Records what the agent decided after a search.

| Parameter | Type | Meaning |
|---|---|---|
| `intent` | string | the intent it searched for |
| `outcome` | `reused`, `extended` or `built` | what it did |
| `repo`, `kind`, `path` | strings | the work it reused or extended |
| `reason` | string | required for `built`: why nothing that exists fits |

## HTTP endpoints

| Path | Token | What |
|---|---|---|
| `POST /mcp` | yes | MCP (streamable HTTP) |
| `POST /hint` | yes | for the hook: `{"intent": "...", "k": 1..5}` returns the top hits as compact JSON. Limits below |
| `GET /healthz` | no | `ok` when the server process is up |
| `GET /metrics` | no, unless `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` | Prometheus text: eval scores, artifacts per kind, searches and outcomes per agent; 503 when the database is unreachable |

`POST /hint` is meant for the hook, not for browsers, and is strict:

- the body is at most 16 KiB (413 above that, also when the request has no `Content-Length`);
- the `Content-Type` must be `application/json` (415 otherwise);
- a request that carries an `Origin` header is refused (403) unless the server listens on loopback and the origin is
  a loopback one. No browser client uses this route. `/metrics` gets the same Host and Origin checks.

The token goes in `Authorization: Bearer <token>`. Without any token configured the server refuses to listen on
anything but `127.0.0.1`, `localhost` or `::1`.
