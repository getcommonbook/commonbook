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

### `compare_skills`

Says which of the agent's local skills the index already has. Use it on a machine that has only the MCP connection;
it is the same comparison as [`POST /skills/compare`](#http-endpoints), with the same limits, the same one-at-a-time
gate and the same counters. The agent reads the frontmatter of each local `SKILL.md` and passes only what is in the
table. Nothing is uploaded or shared.

| Parameter | Type | Meaning |
|---|---|---|
| `skills` | list of 1 to 50 objects | the local skills to compare |
| `skills[].name` | string, at most 120 characters | the name from the frontmatter |
| `skills[].description` | string, at most 1000 characters | the description from the frontmatter |
| `skills[].folder` | string, optional | the name of the skill's folder, when it differs from the name |

Any other field is refused, so the content of a skill cannot be sent along. It returns Markdown with three groups:
not in the index, a similar skill is in the index (with its name, similarity and link), and a skill of this name is
in the index (with its link). The server stores no text of the call.

Unlike the [scan script](../../guides/claude-code/#which-of-my-skills-are-not-in-commonbook-yet), the agent decides
what it sends: there is no `--dry-run`. The tool description tells the agent to show the user the names and descriptions
first, to wait for their OK, and to leave out what the user does not want compared.

### `share_skill`

Proposes one local skill for the organisation's shared skills, as a pull request that the server opens with its
own token. The user needs no repository, token or git. The tool is listed only when the administrator has set the
[`COMMONBOOK_SHARE_*`](../environment/) variables; Gitea is the only forge for now.

| Parameter | Type | Meaning |
|---|---|---|
| `skill_md` | string, at most 65536 characters | the full text of the skill's `SKILL.md`, private details replaced |

What the server does, in this order:

1. It reads `name` and `description` from the frontmatter; both are required.
2. It refuses when a skill of that name is already in the index, and gives its link.
3. It checks the text by pattern for secrets (private keys, access tokens, passwords, a password in a URL) and
   private details (e-mail addresses, private IP addresses, home folder paths). A finding stops the call; the answer
   names the line and the kind, never the value.
4. It puts the file at `skills/<name>/SKILL.md` on a new branch `share/<name>-<random>` and opens a pull request.

The answer is the link of the pull request. Merging it is the approval: nothing reaches the index before that, and
the indexer picks the skill up afterwards, provided the shared skills repository is one of the indexed
[sources](../../guides/configure/). The pull request does not record who sent it; the server log has the caller's name
and the skill's folder name. A caller can make 5 proposals per hour.

Limits to know: the pattern check cannot recognise a host name, a person or a customer, so the tool description
tells the agent to replace those and to show the user the exact text first, and whoever merges still reads the
file. One file per call: a skill that needs scripts or other files cannot be shared this way yet.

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
| `POST /skills/compare` | yes | for the skills scan: which local skills the index already has. Body and answer below |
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

`POST /skills/compare` takes the names and descriptions of local skills and says, per skill, whether the index
already has it. It is what the skills scan of the Claude Code integration calls. The body has exactly one field,
`skills`: 1 to 50 objects with `name` (at most 120 characters), `description` (at most 1000) and optionally `folder`
(the name of the skill's folder, at most 120). Anything else is a 400, so the content of a skill cannot be sent along,
and so is a name that is in the list twice. The body is
at most 768 KiB; the `Content-Type` and `Origin` rules are those of `/hint`. The answer is `{"notice", "similar_min_sim", "skills"}`: `notice` says that names and summaries are quoted repository
data, `similar_min_sim` is the threshold the server used, and `skills` has one entry per skill, in the same order:

| `status` | Meaning | `match` |
|---|---|---|
| `indexed` | an indexed skill has the same name (case ignored), or is named after the folder in `folder` and sits in a folder of that name: the indexer names a skill after its folder when it cannot read the frontmatter | that skill |
| `similar` | no skill of that name, but the closest indexed skill has a cosine similarity of at least `COMMONBOOK_SKILL_SIMILAR_MIN_SIM` (default 0.75) | that skill, with `sim` |
| `new` | neither | `null` |

`match` has `name`, `repo`, `path`, `web_url`, `summary` and `sim`. The server stores no text of this request:
no search is logged and no signal is written. It keeps a count per agent (`commonbook_skill_compare_requests_total`
and `commonbook_skill_compare_skills_total` on `/metrics`, in memory, from zero at each start) and writes one log line
with the agent name and the number of skills. One comparison runs at a time, because a request searches once per
skill: a request that has waited 10 seconds gets a 429 with `Retry-After: 5`. 503 when the database is unreachable.

The token goes in `Authorization: Bearer <token>`. Without any token configured the server refuses to listen on
anything but `127.0.0.1`, `localhost` or `::1`.
