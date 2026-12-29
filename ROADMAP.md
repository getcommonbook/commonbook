# Roadmap

What works today is in [Status](docs-site/src/content/docs/project/status.md), and what changed per version in
[CHANGELOG.md](CHANGELOG.md).

## Done

- v0.1.0: the indexer for GitHub and Gitea, hybrid search on Postgres with pgvector, the MCP server, the skill and hook
  for Claude Code, the retrieval eval, the skill gate and the documentation site.
- v0.2.0: sharing skills and MCP servers, the admin page with an AI review, agent tokens, roles and an audit, sign-in
  with an identity provider, and the portal.
- v0.3.0: new versions of shared skills, fuller search results with a date per item, more accurate reuse numbers, and
  a sync that carries on when one git source is down.
- v0.4.0: fewer hints on prompts that ask for no new work, and a scan that says when a local skill differs from the
  shared version.
- v0.5.1: a preview of what approving a proposal puts in the index, withdrawing a shared skill or putting back an earlier
  version, and the outcome of a proposal for the agent that made it.
- v0.6.0: only what an administrator approved is listed unless you choose otherwise, a check for secrets on what is found in
  repositories, and an MCP registry with the approved MCP servers.
- v0.7.0: the portal says when a search finds nothing, the admin page says what a proposal runs and what nobody checked, and
  the sync log names what it cannot read.
- v0.8.0: counts of how often a shared item is fetched and an installed copy of a shared skill is started, and fewer uses
  of a hint that go unseen. v0.8.1 also counts copies that somebody adapted.
- v0.9.0: agents can be shared inside a skill, with what they may do on the admin page, and the hook sees new agents, copied
  files and every new component.

## Not built

Ideas without a date: extension requests to owners, publishing to org skills, duplicate clusters, a dashboard of what
reuse saves, an agent directory (agents can be shared inside a skill), team routing, shared memory, chat on the portal, a Helm chart.

Telemetry that phones home will not come.

New ideas: open an issue with the label `after-v1`.
