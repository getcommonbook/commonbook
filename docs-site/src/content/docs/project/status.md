---
title: Status
description: What works today, what is planned, and what to expect from a hobby project.
---
**Hobby project. Best effort. No SLA.** Commonbook is built in spare time. Expect gaps, breaking changes and slow
replies; weeks without activity can happen.

## Works today

- Indexing GitHub and Gitea repositories: skills, MCP servers, scripts and CLIs, docs, with owners from `CODEOWNERS`.
- Hybrid search and the MCP server (`find_existing`, `report_outcome`), over HTTP and stdio.
- [Sharing skills and MCP servers](../../guides/share-skills/): an agent proposes one, an administrator approves or
  rejects it on the admin page, optionally with a first judgement from an AI model. The shared repository is on Gitea.
- Sign-in with an OpenID Connect provider, agent tokens and roles on the admin page, and an audit of what
  administrators changed.
- The [portal](../../guides/portal/) for people: search, news, help for new colleagues, and guidelines to confirm.
- Claude Code integration: skill, hint hook and installer.
- The retrieval eval with Prometheus metrics. On the reference install (33 repositories, 30 real tasks) the right
  work is in the top 5 for 97% of the tasks. That was measured before the eval counted the relevance floor of
  `find_existing`.
- The skill gate for a repository of skills, on GitHub Actions and Gitea Actions.

## Not yet

- Other forges (GitLab, Bitbucket) and other clients than Claude Code are not tested.
- Sharing skills through GitHub.
- Code search inside files: Commonbook indexes descriptions and the start of a text, not every line of code.
- Access rights per agent or team: every token finds everything that is indexed.

See `ROADMAP.md` in the repository for what comes next.
