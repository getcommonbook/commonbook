---
title: Environment variables
description: Every setting Commonbook reads, with its default.
---
## Compose (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `POSTGRES_PASSWORD` | required | the database password |
| `COMMONBOOK_MCP_TOKEN` | required in compose | one raw bearer token, identity `default`, at least 32 characters |
| `COMMONBOOK_MCP_TOKENS` | empty | one token per agent: `name:sha256hex,...` from `commonbook-mcp --hash-token`. An administrator can also make tokens on the admin page; those live in the database, and a name can be in only one of the two places (see [Users and tokens](../../guides/share-skills/#users-and-tokens)) |
| `GITHUB_TOKEN` | empty | read-only GitHub token for `type: github` sources |
| `GITEA_TOKEN` | empty | read-only Gitea token for `type: gitea` sources |
| `COMMONBOOK_SYNC_INTERVAL` | `900` | seconds between sync cycles |
| `COMMONBOOK_SEARCH_RETENTION_DAYS` | `30` | days to keep search texts (the hook's prompt text included) and the hook's reuse signals; `0` keeps them forever, so use `1` for the shortest. Pruned rows stay counted in `/metrics` |
| `COMMONBOOK_METRICS_TOKEN_REQUIRED` | off | `1`, `true` or `yes` makes `GET /metrics` require a bearer token like `/mcp`. Set it when the server is reachable beyond localhost: `/metrics` shows the agent names with their search and hit counts (see [Running it for a team](../../guides/production/#metrics-and-who-can-read-it)) |

## Server and sync

| Variable | Default | Meaning |
|---|---|---|
| `COMMONBOOK_DSN` | set by compose | Postgres connection string |
| `COMMONBOOK_INDEX_REPO_TIMEOUT` | `120` | seconds the indexer may spend reading one repository (detect and CODEOWNERS, after its checkout). A repository over it is listed under `index.failed`, keeps its previous index output and is tried again next cycle. A value that is not a number above `0` is an error |
| `COMMONBOOK_EVAL_GOLD` | empty | gold set the sync scores after each change and at least daily |
| `COMMONBOOK_DENSE_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | embedding model, the same for the server and the sync. Changing it takes [a few steps](../../guides/production/#change-the-embedding-model) |
| `COMMONBOOK_SPARSE_MODEL` | `Qdrant/bm25` | keyword model; the same goes for this one |
| `COMMONBOOK_THREADS` | `2` | CPU threads for embedding |
| `COMMONBOOK_EMBED_BATCH` | `16` | texts per embedding batch |
| `COMMONBOOK_RRF_K` | `60` | rank fusion constant |
| `COMMONBOOK_RESCUE_SIM` | `0.50` | a meaning match at least this close stays near the top |
| `COMMONBOOK_FIND_MIN_SIM` | `0.40` | the least cosine similarity a hit needs to be returned by `find_existing` and shown by the [portal's search](../../guides/portal/#search-browse-and-news); the same measure as `COMMONBOOK_HINT_MIN_SIM`. Hits below it are left out, and when nothing passes the answer says so with the best score. `0` switches the floor off. The retrieval eval reads it too; `compose.yaml` gives `mcp` and `sync` the value from `.env` |
| `COMMONBOOK_HINT_GATE` | on | `0` gives the hook a hint on every prompt, also on one that asks for no new work, and with items from test and attachment folders (see [When you get no hint](../../guides/claude-code/#when-you-get-no-hint)). The retrieval eval reads it too |
| `COMMONBOOK_HINT_AGENT_PREFIXES` | empty | texts that messages between your agents start with, separated by commas, for messages that the server does not recognise by itself. Upper and lower case are the same. The retrieval eval reads it too |
| `COMMONBOOK_SHARE_URL` | unset | base URL of the Gitea server that holds the shared skills repository, for example `https://git.example`. With `COMMONBOOK_SHARE_REPO` and `COMMONBOOK_SHARE_TOKEN` it switches the [`share_skill`](../mcp/#share_skill) and [`get_skill`](../mcp/#get_skill) tools on, and [`share_mcp`](../mcp/#share_mcp) and [`get_mcp`](../mcp/#get_mcp) for MCP servers; set all three or none (a partial setup stops the server at start). The sync needs only the URL and the repository, not the token. See [Share skills](../../guides/share-skills/) |
| `COMMONBOOK_SHARE_REPO` | unset | `owner/name` of the shared skills repository. Add it to the indexed sources too, or the sync fails. `none`: there is no shared repository, see [What the index takes](../../guides/configure/#what-the-index-takes) |
| `COMMONBOOK_SHARE_WEB_URL` | unset | the address in the links that Gitea server makes, when it is not `COMMONBOOK_SHARE_URL`. The sync and the server both need it to know which indexed items are the shared ones |
| `COMMONBOOK_SHARE_TOKEN` | unset | a token of a bot account that has write access to that one repository and is allowed to merge there, because approving a proposal merges it. Give it to an account that can do this and nothing else |
| `COMMONBOOK_SHARE_ALLOW_HTTP` | unset | `true` allows a plain `http` URL; the token is then readable on the wire |
| `COMMONBOOK_ADMINS` | unset | the administrators: a comma separated list of token names from `COMMONBOOK_MCP_TOKENS` (the single `COMMONBOOK_MCP_TOKEN` is named `default`). Over HTTP the server refuses to start when a name is not a token name. Together with the three `COMMONBOOK_SHARE_*` variables it switches the [admin page](../mcp/#admin-page) at `/admin` on; without it, and without `COMMONBOOK_OIDC_*`, there is no page and no API. Tokens made on the admin page are never administrators; people can also be given the administrator role there (see [Users and tokens](../../guides/share-skills/#users-and-tokens)) |
| `COMMONBOOK_REGISTRY` | `off` | `token` or `open` switches [your own MCP registry](../../guides/mcp-registry/) on at `/v0.1/servers` (HTTP only). `token`: a program needs a Commonbook token. `open`: everybody who can reach the server reads the names, descriptions, addresses and packages of the approved MCP servers without a token, and so can every website they visit. Needs the three `COMMONBOOK_SHARE_*` variables. Any other value stops the server at start |
| `COMMONBOOK_OIDC_ISSUER` | unset | the issuer URL of your OpenID Connect provider, exactly as the `issuer` in its discovery document. With `COMMONBOOK_OIDC_CLIENT_ID`, `COMMONBOOK_OIDC_CLIENT_SECRET`, `COMMONBOOK_PUBLIC_URL` and an administrator list it switches [sign-in with your identity provider](../../guides/share-skills/#sign-in-with-your-identity-provider) on for the admin page. Set all of them or no `COMMONBOOK_OIDC_*` variable: a partial setup, or sign-in without the `COMMONBOOK_SHARE_*` setup or the [portal](../../guides/portal/), stops the server at start. The portal uses the same sign-in for its members |
| `COMMONBOOK_OIDC_CLIENT_ID` | unset | the client id Commonbook has at the provider |
| `COMMONBOOK_OIDC_CLIENT_SECRET` | unset | the client secret, at least 32 characters; the key that signs admin sessions is derived from it, so a new secret ends every session |
| `COMMONBOOK_PUBLIC_URL` | unset | the URL browsers use to reach Commonbook, without a path, for example `https://commonbook.example`. The redirect URI `<URL>/admin/callback` is made from it, and a request with the session cookie that changes something must carry it as `Origin`. The portal needs it too, and makes its MCP address `<URL>/mcp` from it |
| `COMMONBOOK_OIDC_ADMIN_GROUPS` | unset | comma separated group names; a member of any of them is an administrator |
| `COMMONBOOK_OIDC_GROUPS_CLAIM` | `groups` | the claim, in the ID token or the user info answer, that holds the group names (a list, or one name) |
| `COMMONBOOK_OIDC_ADMIN_EMAILS` | unset | comma separated e-mail addresses of administrators, ASCII only, compared without case; one counts only when the provider says `email_verified` is `true` for that same address. At least one of the two administrator lists is needed |
| `COMMONBOOK_OIDC_SCOPES` | `openid profile email` | the scopes Commonbook asks for, separated by spaces; must include `openid`. Add the one your provider needs for groups, if any |
| `COMMONBOOK_OIDC_SESSION_SECONDS` | `28800` | how long an admin session lasts, from `300` to `86400`. A session cannot be ended earlier from the server, except one that rests on a role given in Commonbook: taking the role away ends it |
| `COMMONBOOK_OIDC_ID_TOKEN_ALG` | unset | the one algorithm the ID token must be signed with (`RS256`, `ES256`, ...). Unset: any asymmetric algorithm the provider lists, or, for a provider that lists none, `HS256`/`HS384`/`HS512` with the client secret |
| `COMMONBOOK_OIDC_ALLOW_HTTP` | unset | `true` allows plain `http` for the issuer, its endpoints and the public URL, for a local test only |
| `COMMONBOOK_PORTAL_DIR` | unset | the [portal](../../guides/portal/)'s content as a folder, for example `/app/portal-starter` for the starter pack in the image. Setting it, or the three Gitea variables below, switches the portal on at `/portal` (HTTP only). Not together with them |
| `COMMONBOOK_PORTAL_URL` | unset | or the content in a Gitea repository: the base URL of the Gitea server. Set `COMMONBOOK_PORTAL_URL`, `COMMONBOOK_PORTAL_REPO` and `COMMONBOOK_PORTAL_TOKEN` together or none of them |
| `COMMONBOOK_PORTAL_REPO` | unset | `owner/name` of the content repository |
| `COMMONBOOK_PORTAL_TOKEN` | unset | a token that can read that repository; give it to an account that can read nothing else |
| `COMMONBOOK_PORTAL_ACCESS` | `signed-in` | `signed-in`: only people signed in with your identity provider (needs `COMMONBOOK_OIDC_*`); `network`: anyone who can reach the server reads the portal. Confirming a guideline always needs sign-in |
| `COMMONBOOK_PORTAL_MEMBER_GROUPS` | unset | comma separated group names (from `COMMONBOOK_OIDC_GROUPS_CLAIM`); when set, only their members, people given the `member` role on the admin page, and administrators get into the portal. Unset: everyone the provider signs in. Needs `COMMONBOOK_OIDC_*` |
| `COMMONBOOK_PORTAL_CACHE_SECONDS` | `300` | how often the portal checks its content for changes, from `10` to `86400` |
| `COMMONBOOK_PORTAL_ALLOW_HTTP` | unset | `true` allows plain `http` for `COMMONBOOK_PORTAL_URL` and, without sign-in, for `COMMONBOOK_PUBLIC_URL`; for a local test only |
| `COMMONBOOK_REVIEW_URL` | unset | base URL of the review API, for example `https://llm.example/v1`; the server posts to `<URL>/chat/completions` (`COMMONBOOK_REVIEW_API=openai`) or `<URL>/messages` (`anthropic`). With `COMMONBOOK_REVIEW_MODEL` it switches the optional AI review of proposals on and wins over what an administrator [chose on the admin page](../../guides/share-skills/#5-optional-the-ai-review); set both or neither (a partial setup stops the server at start). The text of each proposal is sent to this endpoint |
| `COMMONBOOK_REVIEW_API` | `openai` | the API shape of the review endpoint: `openai` (Chat Completions, also spoken by many hosted services and local model servers) or `anthropic` (Messages API; the server adds an `anthropic-version` header). Any other value stops the server at start |
| `COMMONBOOK_REVIEW_MODEL` | unset | the model name that API knows |
| `COMMONBOOK_REVIEW_KEY` | unset | optional: the key, sent as `Authorization: Bearer` (`openai`) or `x-api-key` (`anthropic`). A local model server may need none |
| `COMMONBOOK_REVIEW_ALLOW_HTTP` | unset | `true` allows a plain `http` URL, here and on the admin page; the key is then readable on the wire |
| `COMMONBOOK_SKILL_SIMILAR_MIN_SIM` | `0.75` | from this cosine similarity `POST /skills/compare` calls an indexed skill `similar` to a local one. Higher than `COMMONBOOK_FIND_MIN_SIM` on purpose: that one asks whether a hit is relevant, this one whether it is probably the same skill. Must be above 0 and at most 1 |
| `COMMONBOOK_AGENT` | empty | identity for searches and outcomes over stdio |
| `FASTEMBED_CACHE_PATH` | set by compose | where the models are cached |

## Claude Code hook

| Variable | Default | Meaning |
|---|---|---|
| `COMMONBOOK_HINT` | on | `0` switches the hook off, hints and signals both. It is the way to stop prompt text leaving the machine (see [What leaves your machine](../../guides/claude-code/#what-leaves-your-machine)) |
| `COMMONBOOK_HINT_CONFIG` | `~/.claude/commonbook/hint.json` | where the hook reads the hint URL and token file |
| `COMMONBOOK_HINT_MIN_SIM` | `0.40` | the least similarity a hit needs to be shown |
| `COMMONBOOK_HINT_TEMP_ROOTS` | `/tmp`, `/var/tmp`, `/dev/shm`, `$TMPDIR` and the macOS ones (`/private/tmp`, `/private/var/tmp`, `/var/folders`, `/private/var/folders`) | folders where new files never get a reminder, separated by colons. What you set replaces the whole list |
| `COMMONBOOK_HINT_SIGNALS` | on | `0` stops the reuse signals and the record of the hits shown; the hints stay |
| `COMMONBOOK_HINT_SHARE` | on | `0` stops the questions about sharing skills, the periodic scan included (see [Sharing the skills you make](../../guides/claude-code/#sharing-the-skills-you-make)) |
| `COMMONBOOK_HINT_SCAN_DAYS` | `7` | days between two periodic skills scans; `0` for none. The question about a new skill stays |
| `COMMONBOOK_HINT_STATE_DIR` | `~/.claude/commonbook/state` | where the hook remembers the hits it showed per session, and the skills it knows |

## Skill gate

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | empty | run the eval on the Claude API |
| `CLAUDE_CODE_OAUTH_TOKEN` | empty | run the eval on a Claude subscription, through the `claude` CLI |
| `SKILLGATE_BACKEND` | `auto` | `api`, `cli` or `auto` |
| `SKILLGATE_MODEL` | `claude-opus-5-5` | the model the eval uses |
| `SKILLGATE_MIN_PASS` | `0.8` | the lowest pass rate an eval file may ask for; set it in the workflow, a pull request cannot lower it |
| `SKILLGATE_ALLOW_NO_GAIN` | off | `1` lets skills that add nothing over no skill pass; only the workflow can set it, `allow_no_gain` in an eval file is ignored otherwise |
