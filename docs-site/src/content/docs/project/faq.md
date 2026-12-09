---
title: FAQ
description: Short answers to the questions people ask first.
---
### Does my code leave my machines?

No. Commonbook runs on your infrastructure, the embedding model runs locally on the CPU, and there is no telemetry.
The only outgoing connections are to your forges, and once to download the model. Search texts are stored in your own
Postgres, see [What is stored](../../guides/production/#what-is-stored).

### Do teams have to register their tools?

No. Commonbook reads your repositories as they are. A `SKILL.md`, a script with a shebang in `scripts/`, an MCP
server's `package.json`, a README: that is enough.

### Does it block my agents?

Never. The hook always exits successfully and only adds context. The agent and you decide whether to reuse, extend or
build.

### Does it work with other agents than Claude Code?

The server is a standard MCP server, so any MCP client can call `find_existing`. The skill, the hook and the
installer are for Claude Code, and that is the only client we test.

### Which languages?

The default embedding model is multilingual, so a task in Dutch finds a tool described in English and the other way
round.

### What about secrets in repositories?

Commonbook stores names, paths and short summaries (the first few hundred characters of a description), not whole
files. It does not scan for secrets, so do not index repositories that hold them in their READMEs or frontmatter.

### How is this different from code search or a service catalogue?

Code search finds lines of code when you know what to look for. A service catalogue needs every team to register and
keep their entries up to date. Commonbook puts one index over every kind of reusable work in your git without anyone
registering anything, shows the owner per hit, and counts how often agents use what they were shown.

### Why AGPL-3.0?

So that improvements to Commonbook stay open, also when someone runs a modified version as a service. Using it
inside your organisation is free and puts no obligations on your own code. The skill gate and the skills template
are meant to be copied into your repositories, so they are Apache-2.0.

### What does it cost?

Nothing. See [Getting help](../help/) for support, and
[Support the project](../support-the-project/) if you want to give something back.
