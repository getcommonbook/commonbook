---
name: search-before-you-build
description: At the start of a task that touches tooling, and before writing a new script, skill, MCP server, CLI or tool, ask Commonbook what your organisation already has and who owns it; when you then build, report whether you reused, extended or built. USE WHEN starting a task you might otherwise do by hand (investigating, checking, operating, automating); about to create a new script, tool, skill, MCP server, CLI, exporter, integration, automation or helper; "write a script that", "build a tool for", "make a skill for"; before adding a dependency-sized piece of code. NOT FOR editing existing files in the current repo, one-line shell commands, or searching notes and documentation (use your notes search).
---

# Search before you build

Commonbook indexes the skills, MCP servers, scripts, CLIs and docs in your organisation's git, with the owner of each. Its hook already puts the closest matches for each task into your context (lines starting with `[commonbook:task]`); use those first.

## Ideal State

- At the start of a task that touches tooling, what already exists for it is known: from the hook's lines, or from `find_existing` with the task in one plain sentence.
- Before a new script, skill, MCP server, CLI or tool is written, `find_existing` was called with the intent in one plain sentence.
- When a hit fits, it was used or reused as is, or extended together with its owner, instead of rebuilt or redone by hand.
- When you were about to build, `report_outcome` was called once after the decision: `reused` or `extended` with the hit's repo, kind and path, or `built` with the reason nothing fit. Only looking up what exists needs no report.

## Anti-criteria

- Never block or delay the user's task because Commonbook is unreachable: say so in one line and continue.
- Never copy a hit's code into a new place without telling the user who owns it.
- Never call `report_outcome` before the decision is made, or more than once per intent.

## Tool contract

MCP server `commonbook` (tools `find_existing`, `report_outcome`). Describe the intent as what it should do, not how: "send an alert to Telegram from a shell script", not "curl telegram api".

## Output format

Tell the user in one or two lines what you found and what you chose, with the owner when you reuse or extend.
