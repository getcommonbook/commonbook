---
title: First search
description: Search the index from the command line, then connect Claude Code.
---
## What you need

- `jq` and `python3` on the machine where you run the Claude Code step below. `integrations/claude-code/install.sh`
  stops with an error without `jq`, and the hook runs as `python3`. On Debian and Ubuntu:
  `sudo apt install jq python3`.
- The commands on this page run from the `commonbook` directory (where `.env` and `compose.yaml` are), unless they
  say otherwise.

## From the command line

Run a search in a one-off container with the same settings as the sync:

```sh
docker compose run --rm --no-deps sync commonbook-search "parse a pdf invoice"
```

You get the closest items in the index, each with its repository, path and owner. Ask about something you know is in it,
such as a skill that was approved. An empty answer can mean that
[nothing is indexed yet](../../guides/configure/#what-the-index-takes).

:::caution
With a small index (a handful of repositories), the closest hits can look odd. The command line search always returns
the closest items it has, even when none of them fits. The example sentence above may therefore return unrelated
documents on your index. This is normal: judge the search with a question you know the answer to. Agents and visitors of the portal do not see such
hits: `find_existing`, the portal and the Claude Code hook leave out what is below a similarity of 0.40 by default, see
[the relevance floor](../../reference/mcp/#find_existing).
:::

## From Claude Code

Write the server token to a file that only you can read, then run the installer from the repository. The first
line only works from the `commonbook` directory, because it reads `.env` there:

```sh
cd commonbook      # the directory with .env; skip if you are already there
umask 077 && grep '^COMMONBOOK_MCP_TOKEN=' .env | cut -d= -f2- > ~/.commonbook.token
integrations/claude-code/install.sh --url http://127.0.0.1:8080/mcp --token-file ~/.commonbook.token
```

Run it from a normal terminal, not from inside a Claude Code session. It installs the `search-before-you-build`
skill, the hint hook and the MCP server. Details are in [Claude Code](../../guides/claude-code/).

Start a new Claude Code session and give it a task that touches tooling, for example *"write a script that checks
whether all our containers have a health check"*. If the index has something that fits, the
agent sees it before it writes anything, and it can call `find_existing` for more.
