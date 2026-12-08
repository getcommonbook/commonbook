---
title: First search
description: Search the index from the command line, then connect Claude Code.
---
## From the command line

Run a search in a one-off container with the same settings as the sync:

```sh
docker compose run --rm --no-deps sync commonbook-search "parse a pdf invoice"
```

You get the closest skills, tools, MCP servers and docs, each with its repository, path and owner. Try a sentence
about something you know exists in your repositories.

## From Claude Code

Write the server token to a file that only you can read, then run the installer from the repository:

```sh
umask 077 && grep '^COMMONBOOK_MCP_TOKEN=' .env | cut -d= -f2- > ~/.commonbook.token
integrations/claude-code/install.sh --url http://127.0.0.1:8080/mcp --token-file ~/.commonbook.token
```

Run it from a normal terminal, not from inside a Claude Code session. It installs the `search-before-you-build`
skill, the hint hook and the MCP server. Details are in [Claude Code](../../guides/claude-code/).

Start a new Claude Code session and give it a task that touches tooling, for example *"write a script that checks
whether all our containers have a health check"*. Before it writes anything, the agent sees what already exists and
calls `find_existing`.
