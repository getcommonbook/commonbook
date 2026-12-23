---
title: FAQ
description: Short answers to the questions people ask first.
---
### Does my code leave my machines?

Not by default. Commonbook runs on your infrastructure, the embedding model runs locally on the CPU, and there is no
telemetry. Search texts are stored in your own Postgres. Two options that you switch on yourself do send something out:
the AI review sends the text of a shared skill to the provider you choose, and sign-in talks to your identity provider.
[What leaves the server](../../guides/production/#what-leaves-the-server) has the whole list.

### Do teams have to register their tools?

They share it once. An agent [proposes a skill or MCP server](../../guides/share-skills/) and an administrator approves it.
If you do not want that step, [`index_found`](../../guides/configure/#what-the-index-takes) lists what Commonbook finds in
your repositories as they are.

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

For each item it indexes, Commonbook stores the name, the path, a short summary and up to 8000 characters of its text. An
item in which it finds a secret is not stored, and the sync log says where the secret is. The check knows patterns and
cannot recognise every secret. A skill that somebody shares is checked before it is proposed. See
[Secrets](../../guides/configure/#secrets).

### How is this different from code search or a service catalogue?

Code search finds lines of code when you know what to look for. A service catalogue needs every team to register and
keep their entries up to date. In Commonbook an agent proposes the skill it just made and an administrator approves it.
Commonbook shows the owner per hit, and counts how often agents use what they were shown.

### Why AGPL-3.0?

So that improvements to Commonbook stay open, also when someone runs a modified version as a service. Using it
inside your organisation is free and puts no obligations on your own code. The skill gate and the skills template
are meant to be copied into your repositories, so they are Apache-2.0.

### What does it cost?

Nothing. See [Getting help](../help/) for support, and
[Support the project](../support-the-project/) if you want to give something back.
