---
title: Claude Code
description: The installer, the search-before-you-build skill, the hint hook and its reuse signals.
---
One command connects Claude Code. It installs three things:

- the **`search-before-you-build` skill**, which tells the agent to call `find_existing` at the start of a task that
  touches tooling (`report_outcome` after the decision is optional);
- the **hint hook**, which puts the closest existing work into the agent's context on every task;
- the **MCP server** registration (user scope), when you give it a URL and a token file.

:::caution[Adding only the MCP server is not the same]
`claude mcp add`, or an entry in `.mcp.json`, gives the agent the tools and nothing else: no hook and no skill. The agent
then has to think of `find_existing` by itself. You get no hints with a prompt, no reminder at a new file and no
question about sharing a skill. Run the [installer](#install) to get all three. It leaves an MCP server
called `commonbook` that you added yourself as it is.
:::

## What leaves your machine

Read this before you install the hook. It is the one part of Commonbook that sends text from your machine to the
server.

**What is sent, on every task prompt of four words or more:**

- the first 1000 characters of the prompt, with fenced code blocks (between backticks or tildes) removed, to `POST /hint`;
- the least similarity a hit needs (`COMMONBOOK_HINT_MIN_SIM`), a number;
- the version of the hook: 12 characters of a hash of its own two files, nothing about your machine. An administrator
  sees it next to your token's name, with the time (see [Which hook each agent runs](../share-skills/#which-hook-each-agent-runs));
- your bearer token, which the server maps to the agent name (the token's name).

Slash commands, lines that start with `!` and text that starts with a tag, such as a task notification, are never
sent. Neither is a shorter prompt, also when it asks to build something.

The hook does not look for secrets in the text it sends. A password or key you paste into a prompt is sent and stored like
the rest of it.

For the reuse signals (`POST /signal`) it sends the hit's repository, kind and path, a 16-character sha256 prefix of
the session id, the tool family and the seconds since the hit was shown. Never the prompt, the tool's input or
output, file contents or the session id itself. When you or the agent start an installed copy of a shared skill, it sends
the folder name of that shared skill and nothing else. The name of any other skill is not sent.

The skills scan (`commonbook_skills.py`, see [Which of my skills are not in Commonbook yet](#which-of-my-skills-are-not-in-commonbook-yet))
runs when you start it, or when the agent runs it because the hook says the [periodic scan](#sharing-the-skills-you-make)
is due (every 7 days by default). Claude Code asks for permission first unless your settings
allow the command. It then sends the `name` and `description` from the frontmatter of each local skill to
`POST /skills/compare`, plus the name of the skill's folder when that differs from the name, and nothing else: not
the body of a skill, not other files, not full paths. Run it with `--dry-run` first to see exactly what would be
sent. The server stores no text of that request: it keeps a count per agent and logs the agent name and the number
of skills.

For a skill of the same name in the shared skills, the server answers with a digest per file of the shared version. The scan
compares your copy with those [on your machine](#does-my-copy-differ-from-the-shared-version). No text or digest of your
files is sent.

To see whether `share_skill` could take a skill, the skills scan and the `Stop` hook also read the other files of
each skill folder on your machine. They send none of it. Files leave your machine only when the agent shares a
skill, after you have seen every file and said yes.

**What the server keeps:** each `/hint` call is stored as a search: the time, the agent name with `:hook` added, the
prompt text as sent, the top hits, the time taken and, when the server [held a hint back](#when-you-get-no-hint), the
reason and the hits it held. A prompt that gets no hint is stored too. Signals are stored without any text. Both are
deleted after
`COMMONBOOK_SEARCH_RETENTION_DAYS` days, 30 by default. Anyone who can read your Postgres or a backup of it can read
the stored prompts (see [What is stored](../production/#what-is-stored)).

**How to turn it off or keep less:**

| You want | Do this |
|---|---|
| No hook at all | `COMMONBOOK_HINT=0` in the environment Claude Code starts with, or `install.sh --uninstall` |
| No prompt text sent, but the plain hint | install without `--url`, or delete `~/.claude/commonbook/hint.json`: without it the hook calls no server |
| Hints, but no reuse signals and no record of the hits shown | `COMMONBOOK_HINT_SIGNALS=0` |
| No question about sharing skills and no periodic scan | `COMMONBOOK_HINT_SHARE=0` |
| The question about a new skill, but no periodic scan | `COMMONBOOK_HINT_SCAN_DAYS=0` |
| One skill never sent or asked about | `commonbook_skills.py --skip NAME` |
| Shorter retention on the server | `COMMONBOOK_SEARCH_RETENTION_DAYS=1` in `.env`; the sync deletes on each cycle, also one that fails. `0` keeps everything forever |

The hook reads these when it runs, so a change applies from the next prompt.

## Install

```sh
integrations/claude-code/install.sh --url https://commonbook.example.com/mcp --token-file ~/.commonbook.token
```

- It needs `jq` and `python3`, and runs from a normal terminal: `claude mcp add-json` refuses to run inside a
  Claude Code session.
- It writes to `${CLAUDE_CONFIG_DIR:-~/.claude}` and backs up `settings.json` first. When that file is not valid JSON,
  it stops with an error and changes nothing.
- `--url` should be `https://`. Plain `http://` is only accepted for `localhost`, `127.0.0.1` and `::1`, because the
  bearer token travels with every request. For another `http://` host, add `--allow-insecure-http` if you accept
  that the token crosses the network in clear text.
- When LifeOS generates your `settings.json`, it warns you: see [With LifeOS](#with-lifeos).
- It is safe to run twice, and a second run brings an older install up to date. Run it with another `--url` to move to
  another server: the hook and the MCP server both change. An MCP server called `commonbook` that you added yourself is
  left alone, and the installer says so. Hook entries that you moved to `settings.local.json` stay there and are updated
  there.
- `--dry-run` shows what it would change.
- `--uninstall` removes it again. It first takes its entries out of `settings.json` and `settings.local.json`, then
  deletes its files. When one of the two is not valid JSON, it stops with an error and removes nothing.

The token never ends up on a command line or in Claude Code's config. The MCP server is registered with a
`headersHelper` that reads the token file each time Claude Code connects, so a rotated token is picked up without
running anything again. Keep the file where it is.

### With LifeOS

LifeOS makes `~/.claude/settings.json` again each time it starts, from `settings.system.json` and your own
`LIFEOS/USER/CONFIG/settings.user.json`. Whether hooks that are only in `settings.json` survive that depends on the version.
The installer looks at your copy, also with `--dry-run`, and says which of these it is:

| Your LifeOS | What to do |
|---|---|
| keeps installed hooks | Nothing. Run the installer again after an update of LifeOS. |
| keeps them only while `settings.user.json` has no `hooks` | The same, and do **not** add the entries there: they would replace every other hook, also those of LifeOS. |
| may drop them | Put the entries that the installer prints in `settings.user.json`. |

The entries look like this, one for each of the four events (`UserPromptSubmit`, `PreToolUse`, `PostToolUse` and `Stop`):

```json
{
  "hooks": {
    "UserPromptSubmit": {
      "__merge": "append",
      "values": [
        {
          "hooks": [
            {
              "type": "command",
              "command": "[ ! -r \"/home/you/.claude/commonbook/hooks/commonbook_hint.py\" ] || python3 \"/home/you/.claude/commonbook/hooks/commonbook_hint.py\"",
              "timeout": 5
            }
          ]
        }
      ]
    }
  }
}
```

`"__merge": "append"` adds the entry to the hooks LifeOS has for that event. For an event that LifeOS has no hooks for, the
installer prints a plain list instead, because some versions cannot append to nothing. Copy the entries as the installer prints them:
LifeOS drops the second of two identical entries, but an entry that differs in anything makes the hook run twice.

The installer never writes to `settings.user.json`. It warns you when the entries there are not those of the installed version.
Before `--uninstall`, take them out yourself.

## What the hook does

The hook (`hooks/commonbook_hint.py`, Python 3.9 or newer, standard library only) never blocks and always exits 0.

- **Every task prompt** of four words or more: it asks the server's `/hint` endpoint (at most 2 seconds in total) and adds
  the closest skills, MCP servers and other indexed work to the agent's context, one quoted line each. Only hits with a
  similarity of at least 0.40 count, and each hit is shown once per session. Some prompts
  [get no hint](#when-you-get-no-hint).
- **A build prompt** ("write a script that…", "build a product owner agent", "I'm thinking about a tool for…") also gets a reminder to call `find_existing`. The hook does not ask
  the agent to call `report_outcome`; that tool stays available and is optional.
- **A new reusable file** (a script, a `SKILL.md`, an agent in `.claude/agents/`, or a file under `scripts/`, `tools/`,
  `bin/`, `skills/`, `hooks/` or `mcp/`) gets a reminder, once per file, until the agent has searched for it: see
  [When a new file gets a reminder](#when-a-new-file-gets-a-reminder). Temporary folders
  (`COMMONBOOK_HINT_TEMP_ROOTS`) do not count. `~/tools`, `~/bin` and the like say nothing about what is in them:
  below those a file only counts for its own name or a folder further down.
- **No server or no answer:** one short plain hint per session, and the agent carries on.
- **After a file tool (`Read`, `Edit`, `Write`, `Grep` and so on), `Bash`, `Skill`, `WebFetch` or an MCP call:** when the
  call clearly refers to a hit the hook showed earlier in this session, it reports that hit as used, once (see
  [Was the hit used?](#was-the-hit-used)). The installer registers this as a `PostToolUse` hook; run it again after an
  upgrade.
- **At the end of a turn** (`Stop` hook): a skill that is new in `~/.claude/skills`, or a periodic scan that is due,
  gives the agent one instruction to ask you about sharing (see [Sharing the skills you make](#sharing-the-skills-you-make)).

The hook sends the first 1000 characters of the prompt to `/hint` (see [What leaves your machine](#what-leaves-your-machine)).
The endpoint accepts at most 16 KiB of `application/json` and refuses requests that carry an `Origin` header (see
[HTTP endpoints](../../reference/mcp/#http-endpoints)).

Set `COMMONBOOK_HINT=0` to switch it off. More settings are in [Environment](../../reference/environment/).

### When a new file gets a reminder

The hook sees a file that the agent makes with `Write`, or in the shell with `>`, `>>`, `tee`, `cp`, `mv` or `install`.

**One search covers one component.** A component is a skill or a tool (`skills/pdf`, `tools/dns`, `scripts/rotate.sh`), an
agent file, or for other code the folder it is in. Code directly in the project's root or the working folder counts per file.

- After a call of `find_existing`, the next new component gets no reminder, and neither do the other files of it. The
  component after that does, unless the agent searched again.
- Searches before the first file add up: two different searches cover two components. The same search in other words
  counts once.
- A search right after a reminder belongs to the component of that reminder.
- After the first search, a new file in a component that was there before the session is maintenance: no reminder.
- After three reminders in a row without a search the hook is quiet, until the agent searches again.

**These copies and moves make nothing new**, so they get no reminder: a backup (`x.py.bak`, `x_old.py`, a copy in `backup/`) or
going back to one, a rename or move of a tool, and
a skill or tool that is copied to a second place under its own name, such as from its repository to `~/.claude/skills`.

**The hook does not see** a name that the shell decides at run time (`cp "$f" tools/`), what a script does or what runs
on another machine (`ssh`), nor files from `curl -o`, `rsync`, `git clone` or an archive.

Commonbook has no kind of its own for agents: for a new agent, `find_existing` finds skills and tools that do the same work.

### When you get no hint

A prompt that asks for no new work gets no hint. The server decides this from the words of the prompt, in English and
Dutch, without a language model. When it is not sure about the prompt of a person, it shows the hint. A message from
another agent gets a hint only when it asks for work. The server holds back:

| Reason in the search log | What |
|---|---|
| `agent_message` | a message from another agent or a program, unless it asks for work. It asks for work with an order ("Rotate the tokens on db-2"), a request ("can you check…"), a question, or by saying what is needed ("We need a script that…"). A message that only reports gets no hint, and neither does one that says that no action is needed and asks for nothing else. The server reads the form of the sentences, so it can miss an order in other words. A message of 1000 characters or more that does not say that no action is needed gets the hint: the server does not see how it ends. A message counts as one from another agent when it starts with `[from billing-agent]` (one name, with a small first letter), with `[relay van ops, pane 2]` (a name and a pane or session), with `[Cross-session idle notice]`, or with a tag such as `<task-notification>`. A title that a person writes, such as `[Request from Finance]`, does not count |
| `go_ahead` | a prompt of only approval, choices and words on how to work ("go ahead with all steps", "yes to 1 and 3, no to 2", "work in parallel where possible"). A question, a yes with anything else next to it ("yes, check why the export fails") and a prompt that asks to make something ("make an agent for this") still get the hint |
| `test_folder` | hits below a folder named `test`, `tests`, `testing`, `testen`, `__tests__`, `testdata` (also `test-data` and `test_data`), `testgegevens`, `trial`, `trials`, `proef`, `proeven`, `sample`, `samples`, `voorbeeldbestanden`, `fixture`, `fixtures`, `__fixtures__`, `attachment`, `attachments`, `bijlage` or `bijlagen`. The next best hits take their places. Only the whole name of a folder counts, so `tools/test-runner/run.sh` stays, and so does a file that the prompt names |

`find_existing` has none of these rules and still finds everything.

If your agents send each other messages that start in another way, name those starts in
`COMMONBOOK_HINT_AGENT_PREFIXES` on the server, separated by commas: `Relay>>,Bot:`. `COMMONBOOK_HINT_GATE=0` on the server
turns all of this off, so that every message from an agent gets its hint too. Both need a restart of the server; nothing changes on the machines with the hook.

A build prompt still gets the hook's own reminder, because the hook adds that without the server.

## Sharing the skills you make

A skill on your machine does not reach Commonbook by itself. The hook makes sure you are asked:

- **A new skill.** At the end of the turn in which it appeared, the agent asks whether it may be shared. It does not
  matter how the skill was made: the hook compares the folder names in `~/.claude/skills` with the ones it saw before.
  A new skill that no tool call of this session names is left to the session that made it for 15 minutes.
- **A new agent, or a new skill inside a project.** When a session makes a file in `.claude/agents/` or a folder in a
  project's `.claude/skills/`, the agent asks once at the end of that turn. An agent is shared inside a skill, as
  `agents/<name>.md`, with a `SKILL.md` that says what it is for. The scan below does not look for agents.
- **Every 7 days** (`COMMONBOOK_HINT_SCAN_DAYS`), and the first time after the install, the agent runs the skills scan
  below, lists the skills that are not in Commonbook, and asks which may be shared. For a skill that
  [differs from the shared version](#does-my-copy-differ-from-the-shared-version) it asks what to do.

For each skill you can say:

| Your answer | What happens |
|---|---|
| Share it | the agent collects the skill's files with `--bundle` (below), replaces what is private in each, shows you the exact text of every file, waits for your OK and only then proposes it; an administrator approves it (see [Share skills](../share-skills/)) |
| Not now, or no answer | nothing; it is in the next scan again |
| Never ask again | it goes on your skip list: never sent, listed or asked about |

Change your mind by telling the agent ("which skills do I skip?", "ask about `pdf-invoices` again"), or run it yourself:

```sh
python3 ~/.claude/commonbook/hooks/commonbook_skills.py --skip pdf-invoices other-skill   # never ask again
python3 ~/.claude/commonbook/hooks/commonbook_skills.py --skipped                         # show the list
python3 ~/.claude/commonbook/hooks/commonbook_skills.py --unskip pdf-invoices             # ask again
```

These three send nothing. The list is `~/.claude/commonbook/skills-skip.json`; `install.sh --uninstall` removes it.

A skill may hold more files than its `SKILL.md`: scripts, references, templates, in subfolders too. The agent gets
them all, exactly as `share_skill` takes them, with:

```sh
python3 ~/.claude/commonbook/hooks/commonbook_skills.py --bundle pdf-invoices   # prints JSON, sends nothing
```

It prints one JSON object and exits with code 0:

```json
{
  "skill_md": "...",
  "files": {"scripts/run.sh": "..."},
  "left_out": [{"path": ".env", "reason": "hidden"}, {"path": "icon.png", "reason": "binary"}]
}
```

`skill_md` and `files` are exactly what `share_skill` takes. `left_out` lists what is not shared, each with its
reason:

| Reason | What it is |
|---|---|
| `hidden` | a file or folder whose name starts with a dot (`.env`, `.git`); never read |
| `generated` | a `__pycache__` or `node_modules` folder; never read |
| `binary` | a file with a NUL byte, such as an image |
| `not UTF-8 text` | any other file that is not UTF-8 text |
| `too long to check` | a file over its size limit that the hook could not read to its end to tell whether it is text |

The hook looks at the first 8 KiB of each file to tell text from binary. A file within its size limit is then read
whole, so a NUL byte or invalid UTF-8 anywhere in it leaves it out. A file over its size limit whose first 8 KiB look
like text is read on to check, in blocks of 64 KiB that it does not keep: at most 16 MiB of each file, and at most
32 MiB more for all such files of one skill together. Then:

- a NUL byte leaves the file out as `binary`, and invalid UTF-8 as `not UTF-8 text`;
- text read to its end that is still over the limit is a reason the skill cannot be shared (see the list below);
- a file it cannot read to its end within those limits is left out as `too long to check`. It is never sent and does
  not stop the skill from being shared.

A left-out folder is listed once, not file by file. A binary file is left out whatever its name, and it does not
count towards the 50 files. In `left_out`, a character other than a letter, digit, `.`, `_`, `-` or `/` in a path
is shown as `?`, and a path is cut at 80 characters. The agent is told to name these files to you and never to send
them. A `SKILL.md` that is not text is not left out: then the skill cannot be shared.

If `share_skill` cannot take the skill as it is, `--bundle` prints the reason on stderr instead and exits
with code 11. The most common reasons are:

- a symlink, or anything else that is not a plain file or folder, inside the skill folder (a binary file is not a
  reason: it is left out);
- a file or folder name with characters other than letters, digits, `.`, `-` and `_`, or one that does not start
  with a letter or digit;
- a path deeper than 5 levels or longer than 200 characters;
- more than 50 files besides `SKILL.md`, a file of more than 65536 characters, or more than 524288 characters in
  total;
- a file or folder named like an index entry of its own, such as a second `SKILL.md` or a `README.md` in a subfolder;
- an invisible, bidi or control character in a text;
- frontmatter the server would refuse: a `SKILL.md` that does not start with `---`, a block that is not closed with a
  line that is only `---`, no `name`, a `description` shorter than 20 characters, or a name that gives no folder name of 1 to 64
  letters, digits and dashes (`the skill name must give a folder name of 1 to 64 letters, digits and dashes`);
- more than 1000 entries in the skill folder (files and folders, the left-out ones included).

The full rules are in the [MCP reference](../../reference/mcp/#path-and-character-rules). Exit code 2 means there is
no local skill of that name. `--bundle` checks only what can be checked on your machine. Only the server checks that the
frontmatter is [valid YAML](../../reference/mcp/#frontmatter), looks for secrets and private details, refuses a name that is already indexed, waiting or stored, and holds the limit of 5
proposals per hour.

The question about a new skill is not asked in these cases (the periodic scan does list them):

- more than five skills appeared at once, which is an install and not your own work;
- `share_skill` cannot take the skill as it is (see the list above). The agent then says so in one line, with the
  reason, and asks nothing.

The skills scan marks a skill that `share_skill` cannot take as `[cannot be shared: reason]`. With `--json`, each
skill has the field `share_problem`: the reason, or `null` when it can be shared. A skill you proposed stays in the
scan until an administrator approves it.

Neither question comes in non-interactive runs (`claude -p`, the Agent SDK, CI), or when `share_skill` is not set up on the
server. Only `~/.claude/skills` is watched as a folder. An agent or a skill inside a project is noticed when a tool call of the session makes it, so one that came in with `git clone` or `git pull` is not asked about. Symlinked folders are not watched: a scan does list those, but they do not set it off. On a machine with
only the MCP connection there is no hook: the server tells the agent to ask after it wrote a skill, which depends on the
agent, and there is no periodic scan and no skip list.

## Which of my skills are not in Commonbook yet

The installer puts `commonbook_skills.py` next to the hook. You can run it yourself at any time.

```sh
python3 ~/.claude/commonbook/hooks/commonbook_skills.py --dry-run   # shows what would be sent, sends nothing
python3 ~/.claude/commonbook/hooks/commonbook_skills.py             # asks the server and prints three groups
```

It reads the frontmatter of `~/.claude/skills/*/SKILL.md` (more folders with `--skills-dir DIR`) and asks the server
which of those skills the index already has:

| Group | Meaning |
|---|---|
| new | no indexed skill has this name, and none is close |
| similar | no indexed skill has this name, but the closest one has a cosine similarity of at least `COMMONBOOK_SKILL_SIMILAR_MIN_SIM` (default 0.75); it is shown with its link |
| indexed | an indexed skill has the same name, or the name of the skill's folder |

On a machine with only the MCP connection (no installer run), ask the agent which of your skills are not in
Commonbook yet: it uses the [`compare_skills`](../../reference/mcp/#compare_skills) tool, which does the same
comparison. There the agent decides what it sends, so there is no `--dry-run`; it is told to show you the names
and descriptions first and to wait for your OK.

"Indexed" means a skill with that name is in the index. Follow its link before you conclude it is yours: a common
name such as `deploy` can belong to another team's skill.

To keep a skill out of what is sent, pass `--exclude NAME` (repeatable; the skill's name, or its folder name when no skill has that name). An
excluded skill is listed as excluded and is not in the request.

A skill whose frontmatter cannot be read is listed as skipped with the reason. A description longer than 1000
characters is cut for the comparison, and the output says for which skills. `--json` prints one JSON object instead.
Nothing is uploaded or shared: the scan only reports. The body and the answer of the request are in
[HTTP endpoints](../../reference/mcp/#http-endpoints).

### Does my copy differ from the shared version

The scan compares each local skill with the shared skill of the same name, and says one of these behind it:

| The scan says | Meaning |
|---|---|
| `same as the shared version` | every file is the same |
| `differs from the shared version` | a file has other text, is only in the shared version, or is only on your machine; the report names the files |
| `not compared with the shared version` | with the reason, for example that the server could not read the shared skills in time. When a file or folder of the skill is a symlink on your machine (or a folder where the shared version has a file), it says not to write the shared version over it |

It says nothing when the skill of that name is in another repository than the shared one, when sharing is not set up, or when
the server is older than this check. Skills carry no version, so the scan cannot say which of the two is newer.

A name alone does not prove that your skill is a copy. The report says how sure it is: the two were the same in an earlier
scan, some files are the same, the description is the same, most words of the description are the same, or only the name
is. For "most words" the shared description, as far as the server sends it, is compared with the start of yours: at least 70%
of the words must be the same, in the same order. All but the last count as a copy.

The agent then shows you the lines that differ and asks what to do:

| Your answer | What happens |
|---|---|
| Take the shared version | the agent runs the scan again and asks again when something changed since it showed you the difference. Then it removes the files the scan names as only yours and writes the ones it names as different or missing. **Your own changes in those files are lost**. A file the scan did not name stays as it is |
| Propose mine | your copy goes to the administrator as [a new version](../share-skills/#a-new-version-of-a-shared-skill), after you have seen every file |
| Leave it | nothing changes, and you are not asked again until your copy or the shared version changes |
| No answer | nothing; it is in the next scan again |

The hook and the scan never change a skill themselves. "Leave it" is this command, which sends nothing:

```sh
python3 ~/.claude/commonbook/hooks/commonbook_skills.py --leave pdf-invoices   # after a scan that reported the difference
```

The name is the one the scan prints. The name of the skill's folder works too, when no skill has that name. `--skip`,
`--exclude` and `--bundle` read a name the same way. When two folders of that name fit (with `--skills-dir`), nothing changes
and the message says which names to use.

Of a file of more than 256 KiB the scan looks only at the size and the time it was
last changed, so touching it is enough to be asked again.

The report names at most 60 files of each kind; `--json` has them all.

These do not count as a difference:

- line endings (Windows or Unix);
- hidden files and folders, `__pycache__`, `node_modules` and symlinks;
- a local file that `share_skill` leaves out or refuses, such as an image. If the shared version has a file at that path, it
  does count, and so does a local file whose name differs from a shared one only in upper and lower case.

### An agent you installed from a shared skill

A skill can [bring an agent](../share-skills/#share-an-agent) in `agents/`. When you copied that file to `~/.claude/agents/`
(or `agents/` in `$CLAUDE_CONFIG_DIR`), the scan compares your copy with the shared version too. When they differ, the
report has a line under "Installed agents that differ from the shared version". The agent shows you the difference and asks
whether to take the shared version or leave yours. `--leave` with the name of the skill keeps both the skill and its
agents as they are, until one side changes.

The scan only knows an agent when all of this is so:

- the skill it came from is in your skills folder;
- the file has the same name in both places, and the `name` in it is the same;
- it is directly in `agents/` in both places, not in a folder below it;
- it is a file of its own. A symlink is passed over;
- the skill counts as a copy: more than its name is the same.

It does not look in `.claude/agents/` of a project. The comparison is made on your machine and nothing of the agent is
sent.

### The `shared` field in `--json`

With `--json` each skill has the field `shared`, or `null` when there was nothing to compare with. It holds `result` (`same`,
`differs` or `unknown`), the paths in `changed`, `missing` (only in the shared version) and `extra` (only yours),
`same_files` and `shared_files` (how many), `likeness` (`earlier`, `files`, `description`, `wording` or `name`), `left`, `linked` (your skill
folder is a symlink), `problem`, `agents` (the shared paths of the installed agents that differ, also when `result` is `same`) and
`agents_left`.

With only the MCP connection there is no such check: ask the agent to fetch the skill with `get_skill` and compare it with
yours.

## Was the hit used?

Agents do not report their decisions reliably: on the reference install they made no `report_outcome` call in 180
searches. So the hook measures reuse on its own, and `report_outcome` is optional. Every hit it shows is reported
as `shown`. A later tool call counts as `used` only when it points at that hit without doubt:

- a local path that holds the repository name and then the hit's path, such as `~/repos/infra/scripts/backup.sh`
  for `scripts/backup.sh` in `infra` (a clone), or `skills/<name>/` for a skill (an installed copy). A clone or worktree
  in a folder with another name counts when a remote in its git config has the owner and name of the hit's repository. A
  path after `cd` in
  the same command counts from that folder: `cd ~/repos/infra && ./scripts/backup.sh`;
- the hit's URL, or the same file under another view or branch on the same forge (`blob`, `raw`, `src`), fetched with
  WebFetch or used in a command;
- for a tool of another MCP server: only when its name says that it reads (`read`, `get`, `fetch` or `download`), and
  its `url`, `uri`, `path` or `file_path` is that URL or a full local path as above;
- the skill's name in the Skill tool or typed as `/name`, or the MCP server in an `mcp__<server>__…` tool name;
- the name of the skill or MCP server in Commonbook's own `get_skill` or `get_mcp`;
- a distinctive script name run as a command, also with the full path of a folder such as `/usr/local/bin` or
  `~/.local/bin`: `sensor-get.sh` counts, `backup.sh` and `docker-entrypoint.sh` do not.

A bare file name (`README.md`), the same path in another repository and the repository's own URL never count. For a file
tool only the file or folder it works on counts, not the text it writes or looks for. A call that only mentions a hit
does not count either: a comment with its link, a `report_outcome` or another `find_existing`. When two hits of the
session have the same name, that name counts for neither. A miss costs one uncounted use; a false match would make the
numbers lie.

### What is stored

| Where | What | How long |
|---|---|---|
| Your machine: `~/.claude/commonbook/state/<session>.json` (mode 600, folder 700) | per hit shown in the session: repository, kind, path, name, link, when it was shown, whether it was reported | at most 20 hits per session, each for 24 hours; files older than 24 hours are deleted |
| Your machine: `~/.claude/commonbook/state/<session>.new.json` (mode 600) | which new files and folders a tool call of the agent made: paths only, never sent | at most 256 KB per session; files older than 24 hours are deleted |
| Your machine: `skills-known`, `skills-scanned` and `skills-scan-asked` in the same folder | the folder names of your skills, and when the last scan was done and asked for | until `install.sh --uninstall` |
| Your machine: `skills-copies` in the same folder (mode 600) | per skill that has a shared version: its folder, the folder name of the shared skill when yours is a copy of it, whether the two were ever the same, and a hash of the difference last reported and of the one you chose to leave | until the skill folder is gone, or `install.sh --uninstall` |
| Your machine: `~/.claude/commonbook/skills-skip.json` (mode 600) | the skills you never want to be asked about | until you take them off |
| The server: `hint_signals` | `shown` or `used`, the token name, a 16-character sha256 prefix of the session id, repository, kind and path, and for `used` the tool family and the seconds since it was shown | `COMMONBOOK_SEARCH_RETENTION_DAYS` (default 30 days); pruned rows stay counted in `hint_signal_totals` |
| The server: `item_counts` | per day, token name and shared skill: how often an installed copy of it was started | the same; pruned counts stay counted in `item_totals` |

The prompt, the tool's input and output, file contents and the session id itself are never sent with a signal; the
server refuses any other field. The hint is
printed first. Each request then takes at most 1.5 seconds, a failed one is retried once on a later use
and then dropped (the start of a skill is not sent again), and errors never reach the agent. Set `COMMONBOOK_HINT_SIGNALS=0` to switch the signals off and
keep the hints, or `COMMONBOOK_HINT_STATE_DIR` to move the state folder.

### Reading the numbers

`GET /metrics` has `commonbook_hint_hits_total{agent, event="shown"|"used"}`; divide the two `rate()`s for a
used/shown ratio per agent. This is how you check, on your own team and your own work, whether agents reuse what
Commonbook shows them. Read the ratio as an estimate, not as proof:

- `used` means that the agent touched the item after it was shown. It does not say that the hint was the reason: the user
  may have named the item, or the agent was working on that file already.
- Some uses are missed, such as a copy of the file in a folder that is not a clone.

On the reference install 32 `used` signals were compared with the transcripts of their sessions in December 2026. Three
were clearly the result of the hint, and about 28 quick uses had been missed. For shared skills and MCP servers there is
a second number that needs no hook: `commonbook_fetches_total{agent, kind}` counts how often an agent fetched one with
`get_skill` or `get_mcp`.

A skill is installed once and then used many times. `commonbook_starts_total{agent, kind}` counts those uses: the hook
reports each time the agent starts an installed copy of a shared skill, or somebody types it as `/name`. The hook sends
only the folder name of the shared skill, and the server counts it only when it has a shared skill of that name. The count
misses:

- a copy that the [skills scan](#which-of-my-skills-are-not-in-commonbook-yet) has not compared with the shared version yet: the scan runs once in 7
  days, or when you ask for it;
- a copy that only has its name in common with the shared version, because its files and description are too different, the shared
  description has fewer than 8 words, or its language puts no spaces between words;
- a copy with another name than the shared skill, or one outside `~/.claude/skills`, such as in a project or a plugin;
- an agent that reads the `SKILL.md` itself instead of starting the skill;
- a skill with the name of a built-in command, such as `review`, when somebody types it.

Skills on your skip list are never reported.

`commonbook_hints_held_total{agent, reason}` counts the prompts of which the server
[held something back](#when-you-get-no-hint). On the server, `commonbook-report` prints the last 7 days:

```sh
docker compose exec mcp commonbook-report            # shown, used and used/shown per agent, most used artifacts, prompts held per reason, items fetched and skills started
docker compose exec mcp commonbook-report --days 30 --top 20 --json
```

To read what was held back, and see whether you agree, look in the search log. The held hits are marked `"held": true`:

```sh
docker compose exec postgres psql -U commonbook -d commonbook -c \
  "SELECT at, agent, held, left(intent, 80) AS prompt, hits FROM searches WHERE held IS NOT NULL ORDER BY id DESC LIMIT 20"
```
