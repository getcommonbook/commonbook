---
name: search-before-you-build
description: At the start of a task that touches tooling, and before writing a new script, skill, MCP server, CLI or tool, ask Commonbook what your organisation already has and who owns it, then reuse or extend what fits with its owner. USE WHEN starting a task you might otherwise do by hand (investigating, checking, operating, automating); about to create a new script, tool, skill, agent, MCP server, CLI, exporter, integration, automation or helper; "write a script that", "build a tool for", "make a skill for"; "which of my skills are not in Commonbook", "scan my skills", "never ask about this skill again", "which skills do I skip", "ask about this skill again", "stop skipping"; before adding a dependency-sized piece of code. NOT FOR editing existing files in the current repo, one-line shell commands, or searching notes and documentation (use your notes search).
---

# Search before you build

Commonbook lists the skills and MCP servers your organisation approved, and more of what is in its git when an administrator switched that on, with the owner of each. Its hook already puts the closest matches for each task into your context (lines starting with `[commonbook:task]`); use those first.

## Ideal State

- At the start of a task that touches tooling, what already exists for it is known: from the hook's lines, or from `find_existing` with the task in one plain sentence.
- Before a new script, skill, agent, MCP server, CLI or tool is written, `find_existing` was called with the intent in one plain sentence, once for each of them.
- When a hit fits, it was used or reused as is, or extended together with its owner, instead of rebuilt or redone by hand.
- A hit that is a skill was checked for an agent in its `agents/` folder when the user wanted an agent. It was installed only after the user saw the file and said yes.
- When nothing fits (`find_existing` found nothing, or nothing that matched strongly enough), building your own is fine.
- After a new skill or agent was written for the user, they were asked once whether it may be shared through Commonbook (only when `share_skill` is available). A `[commonbook:share]` line from the hook is that question, or asks for the periodic scan of all their skills.
- A skill the user never wants to be asked about is on their skip list, and comes off it when they say so.

## Anti-criteria

- Never block or delay the user's task because Commonbook is unreachable: say so in one line and continue.
- Never copy a hit's code into a new place without telling the user who owns it.
- Never share a skill without the user's yes to the exact text.
- Never write the shared version of a skill over a local copy before the user has seen the difference and chosen that.

## Tool contract

MCP server `commonbook`, tool `find_existing`. Its `report_outcome` tool is optional: the hook already measures which hits you use, so you do not need to call it. Describe the intent as what it should do, not how: "send an alert to Telegram from a shell script", not "curl telegram api".

The skills scan, the skip list and the bundle are one script, installed with the hook: `python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/commonbook/hooks/commonbook_skills.py"`.

| The user wants | Arguments |
|---|---|
| Which local skills are missing from Commonbook | none (sends names and descriptions; `--dry-run` shows them first) |
| Which local skills differ from the shared version | none: the same scan says it, with what to do then |
| Leave such a difference and not be asked about it until either side changes | `--leave NAME...` (after a scan) |
| Never be asked about a skill again | `--skip NAME...` |
| See which skills are skipped | `--skipped` |
| Be asked again | `--unskip NAME...` |
| Collect a skill's files to share it | `--bundle NAME` (prints the JSON for `share_skill` and the files it left out, or why it cannot be shared) |

Without the script (only the MCP server is connected) `compare_skills` does the comparison; there is no skip list then.

## Output format

Tell the user in one or two lines what you found and what you chose, with the owner when you reuse or extend.
