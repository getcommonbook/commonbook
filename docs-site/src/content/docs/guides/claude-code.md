---
title: Claude Code
description: The installer, the search-before-you-build skill and the hint hook.
---
One command connects Claude Code. It installs three things:

- the **`search-before-you-build` skill**, which tells the agent to call `find_existing` at the start of a task that
  touches tooling, and `report_outcome` after it decides;
- the **hint hook**, which puts the closest existing work into the agent's context on every task;
- the **MCP server** registration (user scope), when you give it a URL and a token file.

## Install

```sh
integrations/claude-code/install.sh --url https://commonbook.example.com/mcp --token-file ~/.commonbook.token
```

- It needs `jq` and `python3`, and runs from a normal terminal: `claude mcp add-json` refuses to run inside a
  Claude Code session.
- It writes to `${CLAUDE_CONFIG_DIR:-~/.claude}` and backs up `settings.json` first.
- `--url` should be `https://`. Plain `http://` is only accepted for `localhost`, `127.0.0.1` and `::1`, because the
  bearer token travels with every request. For another `http://` host, add `--allow-insecure-http` if you accept
  that the token crosses the network in clear text.
- It is safe to run twice. `--dry-run` shows what it would change, `--uninstall` removes it again.

The token never ends up on a command line or in Claude Code's config. The MCP server is registered with a
`headersHelper` that reads the token file each time Claude Code connects, so a rotated token is picked up without
running anything again. Keep the file where it is.

## What the hook does

The hook (`hooks/commonbook_hint.py`, Python 3.9 or newer, standard library only) never blocks and always exits 0.

- **Every task prompt** of four words or more: it asks the server's `/hint` endpoint (at most 2 seconds) and adds
  the closest existing tools, skills, scripts and docs to the agent's context, one quoted line each. Only hits with a
  similarity of at least 0.40 count, and each hit is shown once per session.
- **A build prompt** ("write a script that…") also gets a reminder to call `find_existing` and `report_outcome`.
- **A new reusable file** (a script, a `SKILL.md`, or a file under `scripts/`, `tools/`, `bin/`, `skills/`,
  `hooks/` or `mcp/`) gets a reminder, once per file and at most three times per session. Temporary folders do not
  count.
- **No server or no answer:** one short plain hint per session, and the agent carries on.

The hook sends the first part of the prompt to `/hint`, which accepts at most 16 KiB of `application/json` and
refuses requests that carry an `Origin` header (see [HTTP endpoints](../../reference/mcp/#http-endpoints)).

Set `COMMONBOOK_HINT=0` to switch it off. More settings are in [Environment](../../reference/environment/).
