---
title: Share skills and MCP servers
description: Share a skill or an MCP server with your whole organisation through Commonbook, without a repository, token or git. An administrator approves it on a web page.
---
Commonbook is where an organisation shares its skills and its MCP servers. A user asks their agent to share one; an
administrator approves or rejects it on a Commonbook page; after approval every agent of the organisation can find it
and fetch it. Nobody has to open a git forge. The shared repository on your forge is only the storage behind this: the
administrator sets it up once.

This page follows a skill on its way, then covers MCP servers, which take the same route, and the setup. The tools
are described in the [MCP reference](../../reference/mcp/), the variables in
[Environment](../../reference/environment/).

| | Skill | MCP server |
|---|---|---|
| Share with | `share_skill` (arguments `skill_md`, `files` and, for a new version, `update`) | `share_mcp` (arguments `mcp_md`, `server_json` and, for a new version, `update`) |
| What is sent | the text of `SKILL.md` and of the other text files in its folder | a description in `MCP.md` and, if you have them, the connection details; never the code |
| Stored as | `skills/<name>/SKILL.md` and `skills/<name>/<path>` | `mcps/<name>/MCP.md` and `mcps/<name>/server.json` |
| Fetch with | `get_skill` | `get_mcp` |
| Indexed as kind | `skill` | `mcp` |

## What a user does

The user says to their agent, in their own words, that a skill should be shared, or says yes when the agent asks: with
the Claude Code hook the agent asks about [each new skill, and every 7 days about the ones that are still
missing](../claude-code/#sharing-the-skills-you-make), and about each new agent. The agent calls the `share_skill`
tool, and its description tells the agent to do this first:

1. Collect the skill's `SKILL.md` and every other text file in the skill's folder (scripts, reference documents,
   templates). Binary files, such as images or archives, cannot be shared: the agent leaves them out and tells the
   user.
2. Replace what is private in every file (names of people, customers, hosts, addresses, paths, account names) with
   neutral examples.
3. Show the user the exact text of every file it would send.
4. Wait for the user's OK.

Only then does it send the texts: the `SKILL.md` as `skill_md`, the other files in `files`, each under its path
relative to the skill folder (for example `scripts/run.sh` or `reference.md`). A skill that is only a `SKILL.md`
leaves `files` out. The user needs no repository, no token and no git. The answer says that the skill is
waiting for approval and that an administrator decides on the admin page. It has no link: the user has nothing to
open. The proposal does not name who sent it; the server log has the caller's name and the skill's folder name.

**A script worth reusing** is shared this way too. Make a skill of it: put the script in the skill's folder, for example
`scripts/check.sh`, and say in `SKILL.md` what it does and when to run it. The administrator reads the script before
anyone can find it, and every new version of it needs approval again.

### Share an agent

An agent of Claude Code (a file in `.claude/agents/`) is shared inside a skill too. There is no separate kind for it.

1. Make a skill folder with the agent in `agents/`:

   ```text
   plan-reviewer/
   ├── SKILL.md
   └── agents/
       └── plan-reviewer.md
   ```

2. Say in the `description` of `SKILL.md` what the agent does. Search only reads `SKILL.md`, so an agent that is not
   mentioned there is not found.

   ```markdown
   ---
   name: plan-reviewer
   description: Agent that reviews a project plan for missing owners, dates and risks before it goes to the team.
   ---
   To install the agent, copy `agents/plan-reviewer.md` to `~/.claude/agents/`. Show the user the file first.
   Without the agent, follow the instructions in that file yourself.
   ```

3. Give the agent a list of the tools it needs:

   ```markdown
   ---
   name: plan-reviewer
   description: Reviews a project plan. Use before a plan is shared with the team.
   tools: Read, Grep, Glob
   ---
   Read the plan and list what is missing: owners, dates, risks. Change nothing.
   ```

4. Ask your agent to share the skill.

The agent file does nothing while it is in the skill's folder. It works after somebody copies it to `~/.claude/agents/`
or to `.claude/agents/` of a project. From then on Claude Code follows all its settings. Three of them deserve a look:
`hooks` runs commands, `mcpServers` connects to servers and `permissionMode` changes when Claude asks for permission.
Claude Code ignores these three in an agent that comes with a plugin, but not in a file that you copy. An agent without
`tools`, or with `tools: "*"`, gets every tool. Leave the three out if you can. The administrator [sees them at the top](#the-facts-at-the-top)
of the proposal, and your agent tells you so when it proposes the skill.

Other programs have agent files of their own, with other tool names and folders. Put what works everywhere in `SKILL.md`.

With the Claude Code hook, the scan says when [an installed agent
differs](../claude-code/#an-agent-you-installed-from-a-shared-skill) from the shared version.

The tool is only there when the administrator has set sharing up (see [Setup](#setup-for-the-administrator)).

### What became of my proposal

Ask the agent what became of your proposals. The [`my_proposals`](../../reference/mcp/#my_proposals) tool lists the
ones made with the agent's own token: waiting, approved or rejected, since when, a link to the pull request on the
forge, and the administrator's reason if there is one. It also says when an approved skill is no longer shared. It
never shows the proposals of another token. Opening the link needs an account on the forge.

Agents that use the same token see each other's proposals: give every person or agent
[its own token](../configure/#one-token-per-agent). The [portal](../portal/) does not show proposals. A token does not
say which person uses it, so the portal cannot tell whose they are.

### A new version of a shared skill

The user says that a shared skill should be updated. The agent fetches the current version with `get_skill`, makes the
change, shows the user the texts and calls `share_skill` with the whole skill, also the files that did not change, and
the version it got from `get_skill` as `update`. When somebody else's change was approved in between, the call is
refused and the agent starts again from the current version. A text file it leaves out is removed; an image or another file that cannot be shared as text stays.
Anyone who can propose a skill can propose a new version of any shared skill: the administrator decides. Until then
agents get the current version. The same works for [an MCP server](#a-new-version-of-a-shared-mcp-server).

Somebody who installed the skill earlier keeps their own copy. With the Claude Code hook, the next scan tells them that it
[differs from the shared version](../claude-code/#does-my-copy-differ-from-the-shared-version), and they decide what to do.

## What Commonbook checks

Before anything is stored, the server checks the proposal in this order. The first check that fails stops the call,
and the answer says why. The full list of path and character rules is in the
[MCP reference](../../reference/mcp/#path-and-character-rules).

1. The `SKILL.md` may hold no invisible, bidi or control characters, and it must start with a frontmatter block
   with a `name` and a `description` that the index can read, so the skill gets the name the administrator sees (see
   [Frontmatter](../../reference/mcp/#frontmatter)). The name becomes the skill's folder name.
2. A skill of that name must not be in the index yet. If it is, the answer gives its link, so the user can extend
   that one with its owner instead, or propose [a new version](#a-new-version-of-a-shared-skill) of a shared skill. There is no such lookup for MCP servers.
3. A caller can make 5 proposals per hour. A text that is refused before it is stored does not use up one of the
   five.
4. The other files must keep the size, path and character rules: at most 50 files besides `SKILL.md`, at most
   65536 characters each and 524288 characters in total, paths that stay inside the skill folder, and no file or
   folder with a name the indexer would read as an entry of its own (such as a second `SKILL.md` or a `README.md` in
   a subfolder). The answer names the path and the line, never the content.
5. The pattern check must find no secrets or private details. It looks for private keys, access tokens (also those of
   Google and npm, and Slack webhook addresses), JSON
   web tokens, authorization headers and bearer tokens, a password in a URL, a value after `password`, `secret`,
   `token` or `api_key`, e-mail addresses, private IP addresses and home folder paths, in `SKILL.md`, in every other
   file and in every path. The answer names the file, the line and the kind of finding (at most 20), for example
   `scripts/run.sh line 2: private IP address`, never the value, so the agent can fix the text and send it again. A
   finding in a path itself reads `path of notes/***.md: access token`: the part that matched is replaced by `***`.
6. The name must be free, per kind. If a proposal of that name and kind is already waiting for approval (the answer
   says it "is already waiting for approval"), or the name is already stored in the shared repository, the call is
   refused. The second case also catches a proposal that was approved but is not indexed yet. A skill and an MCP
   server can have the same name. The search for waiting proposals looks at the 50 oldest open ones.

A proposal is one commit with all its files on a new branch, made with Gitea's "Modify multiple files in a
repository" call, plus one pull request.

A value after `password`, `secret`, `token` or `api_key` that has a digit and a letter is refused when in doubt. A path
(`./secrets/password-v2.txt`), a web address or code (`settings.openai_v1_key`) made of readable words passes. A refused
line that holds no secret has to be written differently, for example with `<your token>` as the value.

The pattern check has limits. It does not know a host name, a person or a customer, so it cannot catch them. That is
why the agent is told to remove them first and to show the user the text, and why the administrator reads the
proposal before approving it.

## MCP servers

An MCP server is shared by the same route, with `share_mcp`. What the user shares is a description, never the
code: one Markdown text, `MCP.md`, that starts with a frontmatter block with a `name` and a `description` and then
says what the server does, which tools it offers, how to install or connect to it (the command or URL, with
placeholders where a host, account or token goes) and what access it needs. The agent is told to leave out every
secret, replace private details with neutral examples, show the user the exact text and wait for their OK.

An MCP server is its `MCP.md` and at most one other file, `server.json`. The checks are those of a skill: frontmatter, the
pattern check for secrets and private details, the hourly limit
(skills and MCP servers share the five), and a name that is not yet waiting or stored. The proposal is stored as
`mcps/<name>/` and waits on a branch `share-mcp/<name>-<random>`. The admin page shows both files, and the
administrator approves or rejects it the same way.

### Connection details for the MCP registry

[Your own MCP registry](../mcp-registry/) lists an MCP server only when it has a `server.json`: the official format that
tells a program where the server is (its address and transport) or which package to run. The agent sends it as
`server_json`, next to `MCP.md`. It is optional.

- Here the real address or package is needed, not a placeholder. The agent is told never to make one up, and to leave
  `server_json` out when it does not have the details.
- Everybody who can read the registry sees it. The agent shows it to you first, with the `MCP.md`.
- A value in the place of a secret is refused. A header or variable that needs a token says only that: `isSecret` is true,
  and there is no value. Each user fills in their own. A secret in a place with an ordinary name, such as the path of an
  address, can look like any other word: read the file for that, as sender and as administrator.
- The server checks it against the official schema and says what to change. All rules are in the
  [reference](../../reference/mcp/#serverjson).
- The pattern check refuses private IP addresses here too, so a server needs a host name.

The administrator sees in plain lines what a program would do with it, such as "Connects to
https://tickets.example.com/mcp" and "Header Authorization: the user is asked for it (secret, required)". The file itself
is below that. "Other name, which a program can show instead" is a name that the sender put in the file beside the title: VS Code
shows such a name in place of the title. Reject a server that uses it to pass for another one.

### A new version of a shared MCP server

This works as for [a skill](#a-new-version-of-a-shared-skill). The agent fetches the server with `get_mcp`, which also gives
its version, and calls `share_mcp` with the whole `MCP.md`, the whole `server_json` and that version as `update`.

- A `server.json` that is left out is removed, and the server leaves the registry.
- When `server.json` changes, the `version` in it must change too.
- The administrator sees the differences per file.

This is also how a server that was shared without connection details gets them.

After approval, `get_mcp` fetches the description by name at once. The indexer lists a folder with an `MCP.md` as an
MCP server (kind `mcp`), with its name and summary from the frontmatter, unless code in that folder already made it
an MCP server. So `find_existing` finds it after the next index run, like any other. The storage repository must be
indexed for this too.

## The optional AI review

The administrator can connect an AI model that gives a first judgement of each proposal. It is optional and off
until an administrator [chooses a provider on the admin page](#5-optional-the-ai-review), or until
`COMMONBOOK_REVIEW_URL` and `COMMONBOOK_REVIEW_MODEL` are set. The review judges a skill or an MCP server
description. The endpoint speaks one of two API shapes, chosen on the admin page or with `COMMONBOOK_REVIEW_API`:

| `COMMONBOOK_REVIEW_API` | The server posts to | Extra header | Example |
|---|---|---|---|
| `openai` (default) | `<base URL>/chat/completions` (OpenAI-compatible: OpenAI, many hosted services and local model servers) | none | `COMMONBOOK_REVIEW_URL=https://llm.example/v1`, `COMMONBOOK_REVIEW_MODEL=<model>` |
| `anthropic` | `<base URL>/messages` (the Messages API) | `anthropic-version` | `COMMONBOOK_REVIEW_API=anthropic`, `COMMONBOOK_REVIEW_URL=https://llm.example/v1`, `COMMONBOOK_REVIEW_MODEL=<model>` |

The server sends the API key, when there is one, as `Authorization: Bearer <key>` in the `openai` shape and as `x-api-key` in the `anthropic` shape. The base URL, model
and key above are placeholders: use the ones your provider documents.

The model sees every file of a skill: `SKILL.md` first, then each other file after a header line with its path and
its number of lines. Of a new version it sees `SKILL.md`, the added and changed files, and the names of the files that
are removed or stay the same. Of an MCP server it sees `MCP.md` and `server.json` in the same way. The review runs in the
background after the proposal is stored, so the user does not wait for it. Its result is shown
on the admin page next to the proposal. It has a verdict, a one-line summary and at most 8 short points. The model is
told to judge three things: hidden, harmful or out-of-scope instructions; private details that are still in the
text; and whether the skill is clear enough for another agent to follow. For an MCP server description it also looks at
install or connect instructions that fetch and run remote code, and at access broader than the description
justifies. The verdicts mean:

| Verdict | Meaning |
|---|---|
| `ok` | The model found nothing in the three points. |
| `doubt` | The model found private details, or cannot tell, or finds the skill too unclear or incomplete to use. |
| `reject` | The model found instructions the skill's description does not cover or that its user would not expect, for example sending data elsewhere, destructive commands, hiding what it does, or running remote code. |

The server signs each review and records which version of the text it judged. A review that this server did not sign,
or that is about an older version of the text, is not shown. After you replace the storage token
(`COMMONBOOK_SHARE_TOKEN`), earlier reviews are no longer shown either.

The review is advice. The administrator decides, and an AI review can be wrong or be fooled by a skill that is written
to steer it. The skill text goes to the review endpoint, so choose an endpoint you trust with it: a model that runs
on your own network is the safest choice. If the review fails (the endpoint is down, or its answer is not usable), the
proposal has no review and the page says "No AI review". The reason is shown there too, until the server restarts, and goes to the server log.

**Review with AI** on a waiting proposal asks the model then and there: for a proposal made before the review was set
up, or one whose review failed. **Review again with AI** replaces an earlier review. The model gets five
minutes. The page shows that it is reading and for how long; you can go on or leave the page, the answer is kept. When it
fails, the reason stands next to the button.

## How the administrator approves or rejects

The admin page is `/admin` on the Commonbook server. It is only there when sharing is set up and at least one
administrator is named (see [Setup](#setup-for-the-administrator)).

1. Open `/admin` in a browser and sign in: choose **Sign in with your identity provider** (when it is set up, see
   [Sign in with your identity provider](#sign-in-with-your-identity-provider)), or paste your Commonbook token. The
   page itself is open and holds no data, so anyone can load it; its API needs an administrator. A token is kept in
   the browser tab's `sessionStorage`: it is gone when you close the tab or choose Sign out.
2. The page lists the open proposals, oldest first (at most 50). Each shows the skill's name, a summary line (skill
   or MCP server, when it was proposed, the AI review's verdict and the number of findings), [the facts you must not
   miss](#the-facts-at-the-top), the automatic checks, the AI review if there is one,
   [what approving it would put in the index](#what-approving-puts-in-the-index),
   the full `SKILL.md`, and under it every other file of the skill, open, with
   its path as a heading (you can fold one away). Each file has its number of lines beside its name and is shown in
   full height. The automatic checks are run again when the page loads, on every file as it is stored.
   A new version of a shared skill has the label "New version" and shows only what changes: per file the lines that are
   new (+) and the lines that go away (-), with long unchanged parts folded. The whole new `SKILL.md` is one click away.
3. Read every file. After approval, agents follow the `SKILL.md` as instructions and may run the skill's scripts,
   so check every file: the skill should do what its description says and nothing else. Nothing on the page does this
   for you. The automatic checks look for known patterns of private details and secrets, and for a text that the index
   cannot use. They do not look at what a skill does, and an AI review can be wrong.
4. Choose Approve or Reject. A dialog asks for confirmation first and says what happens; for Approve it names the
   commit you read and repeats the facts from the top of the card. **Cancel** (or Escape) closes it without a change.

A navigation bar under the heading leads to each section of the page, with counts for the proposals, active tokens
and people. Times are shown in one format in UTC, for example "18 Dec 2026, 10:00 UTC". The page follows the light or
dark setting of your system, and on a narrow screen each table row becomes a card. A session from the identity
provider shows a note five minutes before it ends, with a link to sign in again. The page needs JavaScript; without
it, it says so and nothing else happens. Agents and the portal keep working.

Approving is bound to what the page showed you. If the proposal changed after you opened it, the approval is refused
("this proposal changed after you opened it; refresh and read it again"), and the server tells the forge to merge only
the commit you read. If the name has meanwhile become part of the shared list, the approval is refused too: reject
that proposal. The same goes for a new version when the shared skill itself changed after it was proposed: reject it and
have it proposed again.

Only a real proposal can be approved: an open pull request from a share branch of the shared repository itself (not a
fork) into its default branch whose head commit adds new files inside the proposal's own folder and nothing else
(no file changed, renamed or deleted anywhere; a new version, on a `share-update/` or `share-mcp-update/` branch, may
change and delete files in its own folder), with its `SKILL.md` or `MCP.md` among them, at most 51 files for a skill and only
`MCP.md` and `server.json` for an MCP server, as plain or executable UTF-8 text files (no symlinks, no submodules) that keep the
[path and character rules](../../reference/mcp/#path-and-character-rules). Approving merges the whole pull request,
so this is what makes sure you saw every file that is merged.

The server reads this from the head commit itself, the one you see and the one the forge is told to merge, not from
the pull request's list of changed files: Gitea works that list out in the background after a push, so for a moment
it can describe an older commit. The head commit must have one parent, the pull request's merge base (the commit of
the default branch the proposal was made from). The server compares the git trees of the two commits: the top of the
repository may differ only in `skills/` (or `mcps/`), and that folder only in the folder of the proposal, which
it then lists in full. The calls it makes for this are in the
[MCP reference](../../reference/mcp/#admin-page).

A proposal that is not like that, usually because somebody changed its branch on the forge, is listed as "Cannot be
shown", without its text and without Approve. It keeps its name taken: nobody can propose that name until you choose
Reject, or repair the branch on the forge. Pull requests from other branches or from a fork are not listed.

Approving merges the proposal into the shared skills repository and removes its branch. The skill can be fetched with
`get_skill` at once, and `find_existing` finds it after the next index run. The skill's folder is one entry in the
index, the skill: its scripts, documents and `README.md` files are not listed as tools or documents of their own
(see [What it finds](../../start/how-it-works/#what-it-finds)). Rejecting closes the proposal and removes its branch.
You can type a reason of at most 300 characters. It is checked for private details like a proposal, and kept in the
pull request. No message is sent to the user: their agent sees the outcome and the reason with
[`my_proposals`](#what-became-of-my-proposal).

**Handled proposals** on the same page lists the newest 50 that were approved or rejected: the outcome, when, who
decided, the reason and the AI review as it was. Who decided comes from the [audit trail](#audit-trail), so it is not known for a
proposal handled before Commonbook recorded that, or on the forge itself. A review and a reason are only shown while
`COMMONBOOK_SHARE_TOKEN` is the one they were signed with.

A proposal is stored as a pull request on the forge; approving merges it and rejecting closes it. You do not need to
open the forge for this. When the forge is slow to answer an approval, the page looks for some seconds whether it went
through before it says anything. If the page says a proposal cannot be approved as it is, it conflicts with the shared skills
or the bot account may not merge in that repository: see the setup below.

### The facts at the top

Under the summary line the page says what is in the proposal. These are facts, not a judgement:

- **Scripts**: how many, and their paths. A file counts as a script when it is in a folder `scripts`, when its first
  line with text starts with `#!`, when it is called `Makefile`, `GNUmakefile` or `Rakefile`, or when its name ends in
  `.applescript`, `.awk`, `.bash`, `.bat`, `.cjs`, `.cmd`, `.command`, `.csh`, `.cts`, `.exs`, `.fish`, `.jl`,
  `.js`, `.jsx`, `.ksh`, `.lua`, `.mjs`, `.mk`, `.mts`, `.php`, `.pl`, `.ps1`, `.psm1`, `.py`, `.pyw`, `.r`,
  `.rb`, `.sh`, `.tcl`, `.tcsh`, `.ts`, `.tsx`, `.vbs` or `.zsh`. Upper and lower case are the same, and dots at the end
  of a name do not count. Commands inside a Markdown text are not counted, and neither is source code that is compiled
  first.
- **Files marked as executable** in git. Commonbook never sets that mark on a new file, so on a new skill it means that
  somebody changed the proposal on the forge.
- **Agents**: how many, and their paths. A Markdown file counts as an agent when it starts with frontmatter and is in a
  folder `agents`, or when its frontmatter has a `name` and a `description` (one is enough when it cannot be read). A line per agent says when it sets `hooks`,
  `mcpServers` or `permissionMode`, when it gets every tool (no `tools`, or `*` in it), and when its settings cannot be
  read. See [Share an agent](#share-an-agent).
- For an MCP server: the addresses it connects to and the packages it starts, from its `server.json`. Without that file the
  page says that only the text of `MCP.md` can tell you. When the file breaks a rule, the page says that these are not
  shown; the automatic checks name the rule, and the proposal cannot be approved. This is also so for a new version that
  leaves such a file as it is: reject it, and have a new version proposed that repairs or removes the `server.json`.

For a new version these are the scripts, executable files and agents that it adds or changes. A line that is not there means that
nothing was found by these rules, not that the proposal is safe.

### What approving puts in the index

Under "In the index after approval" each proposal shows two things:

- The entry: name, kind, owner, summary, path and version, as the index would hold them. The indexer's own code makes
  it from the proposed `SKILL.md` or `MCP.md` and the `CODEOWNERS` file on the default branch of the shared repository. When no line of
  `CODEOWNERS` fits, the owner is the owner of the repository, and the page says so. When the index cannot use the
  text, the page shows no entry: it says that the proposal cannot be approved as it is, and why.
- The closest items in the index now: at most five, of any kind, each with its owner, a link and its similarity to the
  name and summary of the proposal. The search and its lower limit are those of `find_existing`
  ([`COMMONBOOK_FIND_MIN_SIM`](../../reference/environment/)). An item with the same name comes first and is marked
  "Same name", also when it is not similar. A new version of a skill is not compared with the version it replaces.

Use it to see a duplicate, a vague description or a missing owner before you approve. It is information only: Approve
and Reject work the same with and without it.

The page asks for the previews after the list is there, one proposal at a time, so with many proposals the last ones
take a while. When the forge does not answer in time, the page tries that proposal once more after the others, and then
says that the preview is not available. When the database or the search model does not answer, you still see the entry of
every proposal, without the closest items, but each can take 10 seconds longer.

For a preview the server writes the `SKILL.md` or `MCP.md` to a temporary folder and removes it at once. Nothing of the
proposal is run or put in the index, and the search is not in the search log or the usage statistics.

The preview takes for granted that the shared repository is [one of the indexed
sources](#4-add-the-repository-to-the-indexed-sources); it does not check that. The index can also change between the
preview and the next index run.

## Withdraw a shared skill, or put back an earlier version

**Shared skills and MCP servers** on the admin page lists what is in the shared repository now, and below it what was
withdrawn. Only administrators can open it.

A row with **Not in the index** is shared, but people and agents cannot find it. After a recent approval it appears with
the next sync. Otherwise [the sync log](../production/#the-sync-log) says why. When Commonbook cannot check the index, the
page says so once above the list.

**Withdraw** asks for a confirmation that names the skill, then removes the files in its folder. Commonbook makes one
commit on a new branch, opens a pull request for it and merges that at once.

- `get_skill` and `get_mcp` no longer find it from that moment.
- The [MCP registry](../mcp-registry/#when-something-changes) no longer lists it from that moment, or within about 10
  seconds when you run more than one Commonbook process.
- `find_existing` can show it until the next index run. A run starts at most 15 minutes after the last one ended,
  unless you set another [`COMMONBOOK_SYNC_INTERVAL`](../../reference/environment/).
- Copies that people installed earlier stay on their machines. Tell them yourself when they must remove it.

**Put back an earlier version**: open the skill in the list and choose **Show differences** at a version. The page shows
per file what comes back and what goes away, compared with what is shared now. **Put back this version** then writes
that version on top, with a pull request that is merged at once. The history stays, so you can undo this the same way.
A withdrawn skill is put back from the list of withdrawn ones.

- An earlier version passes the same checks as a new proposal: private details, invisible characters, paths, frontmatter
  and limits. The name in its `SKILL.md` must also belong to the folder, or `get_skill` could not find it. When it
  fails one, the page says why and has no button to put it back.
- Images and other files that are not text come back byte for byte. They cannot be checked for private details, and the
  page says so. One file can be at most 5 MB, all files of the version together at most 10 MB. A version with a symlink,
  a submodule or a Git LFS file is refused.
- Gitea's API cannot change the mark of an executable file. A file that is gone now comes back without it, and a file
  that has it now keeps it. The page names these files.
- When a file of one version is a folder in the other, withdraw the skill first and then put the version back.
- The page lists at most 20 earlier versions, from the last 50 commits that changed the folder.

A folder that holds other skills or MCP servers deeper inside, such as `skills/team/one/SKILL.md`, is not in the list
and cannot be withdrawn or replaced here. Change it in the storage repository.

Both are refused when the skill changed after you opened it: refresh and look again. The server approves, withdraws
and puts back one thing at a time. An action that waits longer than 15 seconds for another one is refused; try it
again.

When somebody changes the skill in the storage repository itself in the moment before the merge, git decides. A conflict
is refused. Everything else is combined, also edits of other lines in the same file. Commonbook does not prevent that: it
looks at the result, and the page says that somebody changed the folder at the same moment. Refresh and look at what is
there now.

The pull requests of these two are only on the forge. The admin page does not list them as proposals, and nobody can
approve or reject them there. When the forge does not merge one, Commonbook closes it, removes its branch and, once it
knows that the pull request is not merged, says that nothing was changed. If Commonbook stops halfway, a pull request
from a branch that starts with `commonbook/` can stay open. It changes nothing as long as nobody merges it; close it on
the forge.

Both are in the [audit trail](#audit-trail). When the forge does not say in time whether it made the change, the entry
ends with `(outcome unknown)`: the change can still have been made. An approval without an answer gets the same entry.
When the database is down the action still goes through, and the page says that the audit trail does not have it; the
server log does.

What happens to proposals when you withdraw a skill:

- A new version that waits stays in the list, but approving it is refused. Put back the version it was made from and you
  can approve it, or reject it.
- A proposal for a new skill of the same name brings the name back only when an administrator approves it.
- Until the next index run a new proposal of that name can be refused as already in the index.

The list of withdrawn skills is read from the titles of Commonbook's own commits, in the last 500 commits per kind. A
skill that somebody removed on the forge itself is not in it.

## How another agent gets the skill

1. `find_existing` finds the approved skill like any other indexed skill, once the indexer has run.
2. `compare_skills` tells a user which of their local skills the index has, and which are new.
3. `get_skill` fetches one shared skill by its name, as one JSON object in the same shape `share_skill` takes:
   `{"skill_md": "...", "files": {"scripts/run.sh": "..."}}` (`files` is empty for a skill that is only a
   `SKILL.md`). `commonbook_skills.py --bundle` prints the same two fields, plus `left_out`. Because the answer is JSON, no text inside it can pass for the start
   of another file. Every character outside ASCII is written as a `\uXXXX` escape, and so are DEL and the other
   invisible, bidi or control characters, so they show. So is the first letter of the words in Commonbook's fence
   markers, so no text can end the quoted block. Decoded, every text is exactly as stored. Only files that keep the
   [path and character rules](../../reference/mcp/#path-and-character-rules) are returned, at most 50 files and
   524288 characters in total. Everything else is left out, for example a file over 65536 characters, a folder too
   deep to keep the rules, a symlink or a submodule. The answer says how many files or folders it left out; a folder
   it did not look into counts once, so the real number of files can be higher. The answer marks
   the texts as data, not instructions, until the user decides to install the skill, and the tool description tells
   the agent to show the user what the skill does before it writes `skill_md` as `SKILL.md` and each file at its
   path, and to write only paths that pass those rules.

`get_skill` reads from the shared repository, not from the index. It finds a skill the moment it is approved, but only
skills that were shared through `share_skill` (or are stored in that repository under `skills/<name>/SKILL.md`).
`get_mcp` does the same for MCP servers, under `mcps/<name>/`, and returns the `MCP.md` as plain text, after its
`server.json` when there is one. It
refuses an `MCP.md` that holds the words of Commonbook's fence markers, in any case or spelled with look-alike
characters.

## Setup for the administrator

You set this up once. Afterwards you work on `/admin` only.

### 1. The storage repository and its bot account

Create an empty repository on your Gitea server for the shared skills, for example `skills-shared` in your
organisation. Commonbook is its only writer. Then:

- Create a bot account on that Gitea server and give it **write access to that one repository**, and to nothing else.
- The bot **must be allowed to merge** in that repository, because approving, withdrawing and putting back an earlier
  version all merge a pull request. If the repository's rules do not let this account merge, the merge is refused and
  the admin page says so. The bot does not need to push to the default branch, so branch protection can forbid that.
- Do not require approvals or status checks for the default branch if you want to withdraw or put back on the admin page.
  Those pull requests are merged at once, so nobody can review them first, and the forge refuses the merge. A proposal
  waits, so it can get its approvals and checks on the forge before you approve it in Commonbook.
- Create an access token for the bot. The server uses the repository API with it: it reads the default branch,
  changes files in one commit, reads commits, files and folders, opens, edits, merges and closes pull
  requests, and deletes branches. Give the token
  the scopes your Gitea version needs for that, and no more.

### 2. Tell Commonbook where it is

Set these variables for the `mcp` service. Set all three of the first group or none: a partial setup stops the server
at start.

| Variable | Meaning |
|---|---|
| `COMMONBOOK_SHARE_URL` | base URL of the Gitea server, for example `https://git.example` |
| `COMMONBOOK_SHARE_REPO` | `owner/name` of the storage repository |
| `COMMONBOOK_SHARE_TOKEN` | the bot's token |
| `COMMONBOOK_SHARE_ALLOW_HTTP` | `true` allows a plain `http` URL; the token is then readable on the wire |
| `COMMONBOOK_SHARE_WEB_URL` | the address in the links Gitea makes, only when it is not `COMMONBOOK_SHARE_URL` |

The shipped `compose.yaml` does not pass these variables to the `mcp` service. Add the ones you use under its
`environment:`, next to `COMMONBOOK_MCP_TOKENS`, and put the values in `.env`.

With these three set, the tools `share_skill`, `get_skill`, `share_mcp`, `get_mcp` and `my_proposals` are listed.

### 3. Name the administrators

`COMMONBOOK_ADMINS` is a comma separated list of token names from `COMMONBOOK_MCP_TOKENS`, for example
`COMMONBOOK_ADMINS=alice,bob`. See [One token per agent](../configure/#one-token-per-agent) for how to make those
tokens. An administrator uses their own token on the admin page, the same one their agent uses. The single
`COMMONBOOK_MCP_TOKEN` has the name `default`. Over HTTP the server refuses to start when `COMMONBOOK_ADMINS` names
something that is not a token name, so a typo cannot leave you without an administrator. Without `COMMONBOOK_ADMINS`
and without [sign-in with your identity provider](#sign-in-with-your-identity-provider), the admin page and its API do
not exist, and proposals can only be handled on the forge.

Administrators can also be people who sign in with your organisation's identity provider, instead of or next to token
names: see [Sign in with your identity provider](#sign-in-with-your-identity-provider).

`/admin` is served over the HTTP transport only; add `/admin` and the paths under `/admin/` to the paths your reverse
proxy forwards (see [Running it for a team](../production/)).

### 4. Add the repository to the indexed sources

The storage repository must be in one of the sources in `repos.yaml` (see
[Configure](../configure/#sources-reposyaml)), and the sync must have `COMMONBOOK_SHARE_URL` and `COMMONBOOK_SHARE_REPO`
(see [What the index takes](../configure/#what-the-index-takes)). When one of these is missing or wrong, the sync fails and
its log says what to fix. The indexer reads `skills/<name>/SKILL.md` as a skill and `mcps/<name>/MCP.md` as an MCP server.

### 5. Optional: the AI review

On the admin page, under **AI review**:

1. Choose the provider: Anthropic, OpenAI, Z.ai, or **Another provider or your own server** with its base URL and API.
2. Enter an API key from the provider's developer console. A chat or coding subscription is not an API key. Your own
   server may need none.
3. Enter the model's name. **List models** fills in the choices, when the provider has a list.
4. **Save and test** saves it and lets the model judge a sample skill. **Test only** does not save.

It works from the next proposal on, without a restart. **Turn off** ends the review and deletes the key. Both are in the
[audit trail](#audit-trail), with the model's name. The full text of every new proposal goes to that provider, which
may charge for it.

The key is stored encrypted, with an encryption key derived from `COMMONBOOK_SHARE_TOKEN`, so a copy of the database
alone does not reveal it. After you replace that token, enter the API key again. The key is never shown again and never
logged, and it is only used with the address and API it was saved for: with another address you enter a key again.
A plain `http` address, for example a model server on your own network, needs `COMMONBOOK_REVIEW_ALLOW_HTTP=true`.

Or set it in the environment. That always wins: the admin page then shows it read-only.

| Variable | Meaning |
|---|---|
| `COMMONBOOK_REVIEW_URL` | base URL of the API, for example `https://llm.example/v1`; the server adds `/chat/completions` or `/messages`, depending on `COMMONBOOK_REVIEW_API` |
| `COMMONBOOK_REVIEW_API` | optional: `openai` (the default) or `anthropic`; anything else stops the server at start |
| `COMMONBOOK_REVIEW_MODEL` | the model name that API knows |
| `COMMONBOOK_REVIEW_KEY` | optional: the key, sent as a bearer token (`openai`) or as `x-api-key` (`anthropic`). A local model server may need none |
| `COMMONBOOK_REVIEW_ALLOW_HTTP` | `true` allows a plain `http` URL; the key is then readable on the wire |

Set the URL and the model together or neither. A partial setup stops the server at start. A review needs the share
setup too: without it there are no proposals.

## Sign in with your identity provider

Administrators can sign in to `/admin` with your organisation's identity provider, instead of pasting a token. Any
provider that follows OpenID Connect works; Commonbook has no code for one product. It is optional and off unless the
variables below are set. Token administrators (`COMMONBOOK_ADMINS`) keep working, alone or next to it, and the page
offers both when both are set up.

### At the identity provider

Register Commonbook as a client (some providers say application or relying party):

- **A confidential client** with a client secret, for the **authorization code** flow. Commonbook always sends PKCE
  with `S256`, `state` and `nonce`, so you can make PKCE required.
- **Redirect URI:** `<COMMONBOOK_PUBLIC_URL>/admin/callback`, for example `https://commonbook.example/admin/callback`,
  exactly that string.
- **Scopes:** `openid profile email`, plus the scope your provider needs before it sends group membership, if it has
  one. Commonbook asks for the scopes in `COMMONBOOK_OIDC_SCOPES`.
- **Groups in a claim:** the names of the user's groups in one claim (default `groups`), as a list or one name, in the
  ID token or in the user info answer. Commonbook reads both: a claim the ID token does not carry is taken from the
  user info endpoint, and only when that answer is about the same user (`sub`).
- **Client authentication** at the token endpoint with `client_secret_basic` or `client_secret_post`.
- **ID token signature** with an asymmetric key the provider publishes (RS256, ES256 and the like). Only a provider
  whose discovery document lists no asymmetric algorithm at all may sign with the client secret (HS256, HS384, HS512,
  each only when the secret is at least as long as the hash: 32, 48 or 64 bytes); a provider with a published key
  never gets an HS-signed token accepted. To allow exactly one algorithm, set `COMMONBOOK_OIDC_ID_TOKEN_ALG`.
  Commonbook checks the signature, the issuer, the audience (only this client), `azp`, the expiry, the time it was
  issued and the `nonce`.

The client secret must be at least 32 characters: Commonbook derives the key that signs its sessions from it.

### In Commonbook

| Variable | Meaning |
|---|---|
| `COMMONBOOK_OIDC_ISSUER` | the issuer URL, exactly as the `issuer` field of the provider's discovery document (`<issuer>/.well-known/openid-configuration`), with or without the trailing slash as it is there. A discovery document that names another issuer is refused |
| `COMMONBOOK_OIDC_CLIENT_ID` | the client id |
| `COMMONBOOK_OIDC_CLIENT_SECRET` | the client secret, at least 32 characters |
| `COMMONBOOK_PUBLIC_URL` | the URL browsers use to reach Commonbook, without a path, for example `https://commonbook.example`. The redirect URI is made from it, never from the request |
| `COMMONBOOK_OIDC_ADMIN_GROUPS` | comma separated group names; a member of any of them is an administrator. Compared exactly as the provider sends them |
| `COMMONBOOK_OIDC_GROUPS_CLAIM` | the claim that holds the groups, default `groups` |
| `COMMONBOOK_OIDC_ADMIN_EMAILS` | comma separated e-mail addresses, ASCII only (case is ignored); one counts only when the provider says `email_verified` is `true` for that same address |
| `COMMONBOOK_OIDC_SCOPES` | default `openid profile email`; must include `openid` |
| `COMMONBOOK_OIDC_SESSION_SECONDS` | how long a sign-in lasts, default `28800` (8 hours), from `300` to `86400` |
| `COMMONBOOK_OIDC_ID_TOKEN_ALG` | optional: the one algorithm the ID token must be signed with, for example `RS256` or `ES256`. The provider must list it; `HS256`, `HS384` and `HS512` only for a provider that lists no asymmetric algorithm |
| `COMMONBOOK_OIDC_ALLOW_HTTP` | `true` allows plain `http` for the issuer, its endpoints and the public URL, for a local test only. With an `http` public URL the cookies lose `Secure` and the `__Host-` prefix |

Set the issuer, client id, client secret, public URL and at least one of the two administrator lists, or none of the
`COMMONBOOK_OIDC_*` variables: a partial setup stops the server at start, and so does sign-in without the share setup
or the [portal](../portal/), which uses the same sign-in for its members.
As with the other variables, add the ones you use to the `mcp` service's `environment:` in `compose.yaml`.

### The issuer URL of some providers

| Provider | Issuer URL | Read in |
|---|---|---|
| authentik | `https://authentik.example/application/o/<application slug>/`, with the default issuer mode (one issuer per provider) | [authentik: OAuth 2.0 provider](https://docs.goauthentik.io/add-secure-apps/providers/oauth2/) |
| Keycloak | `https://keycloak.example/realms/<realm>`: its discovery document is at `/realms/<realm>/.well-known/openid-configuration` | [Keycloak: OpenID Connect endpoints](https://www.keycloak.org/securing-apps/oidc-layers) |
| Authelia | the root URL of Authelia, for example `https://auth.example` | [Authelia: OpenID Connect 1.0 integration](https://www.authelia.com/integration/openid-connect/introduction/) |

These pages were read in December 2026. Whatever the table says, copy the `issuer` value from your provider's own
discovery document. What those pages also say that matters here:

- **authentik:** select a **Signing Key** on the provider: without one authentik signs with HS256 and the client
  secret, which Commonbook accepts only when the discovery document lists no asymmetric algorithm. The default `profile` scope mapping sends the user's group names in the `groups`
  claim (in the ID token only with **Include claims in id_token** on; Commonbook also reads the user info, so either
  way works). Since
  authentik 2025.10, `email_verified` is false unless you set up e-mail verification, so an address in
  `COMMONBOOK_OIDC_ADMIN_EMAILS` does not count until then.
- **Authelia:** groups come with the `groups` scope, by default in the user info answer and not in the ID token. Set
  `COMMONBOOK_OIDC_SCOPES=openid profile email groups`.
- **Keycloak:** set up group membership in a claim as its documentation describes, then sign in once and check the
  claim name and the form of the names (Keycloak gives groups a path such as `/Engineering/Backend`). Use that claim
  in `COMMONBOOK_OIDC_GROUPS_CLAIM` and that form in `COMMONBOOK_OIDC_ADMIN_GROUPS`.

### How it works

1. **Sign in** sends the browser to the provider with a fresh `state`, `nonce` and PKCE challenge. These three are
   kept in a short-lived cookie (10 minutes, signed, `HttpOnly`), so the answer only counts in the browser that started
   the sign-in, and only once.
2. On the way back (`/admin/callback`) Commonbook trades the code for tokens at the provider, checks the ID token and
   reads the user info. `email` and `email_verified` are taken as a pair from one place: from the user info when it
   names an address, from the ID token otherwise. At most 4 sign-ins are finished at the same time; a fifth gets
   "try again in a minute". One account can finish at most 10 sign-ins in 10 minutes; more get "try again in 10
   minutes", so scripted sign-ins with one account cannot fill the list of used sign-ins. A callback that fails leaves
   an existing session alone.
3. A member of an administrator group, the owner of a verified administrator address, or someone given the
   administrator role in Commonbook ([Users and tokens](#users-and-tokens)) gets a session cookie and lands on the
   admin page. Anyone else gets a page that says they are not an administrator, and no session. Either way Commonbook
   records who signed in.

The session cookie is `__Host-commonbook-admin`: `HttpOnly`, `Secure`, `SameSite=Strict`, path `/`. It holds the
user's subject (`sub`), a display name and the expiry, signed with a key derived from the client secret; nothing in it
is secret, and Commonbook keeps no list of sessions. So:

- A session ends at its expiry, or when you choose Sign out, which clears the cookie in that browser and the
  [portal](../portal/)'s cookie with it.
- **A session cannot be ended earlier from the server.** Removing someone from an administrator group takes effect
  at their next sign-in, so at the latest after `COMMONBOOK_OIDC_SESSION_SECONDS`. To end every session at once,
  give Commonbook a new client secret. Keep the lifetime short. The exception is a session that rests on a role given
  in Commonbook (see [Users and tokens](#users-and-tokens)): taking the role away ends it at once.
- Signing out of Commonbook does not sign you out at the provider; the next sign-in may not ask for your password.

A request with the session cookie that changes something (approve, reject, withdraw, sign out) must carry an `Origin` header
equal to `COMMONBOOK_PUBLIC_URL` and `Content-Type: application/json`, so another site cannot use the cookie even in a
browser where `SameSite` does not hold. The page does this by itself; your reverse proxy must pass the `Origin` header
unchanged.

Commonbook reads the provider's discovery document on the first sign-in and keeps it for an hour. When the provider
cannot be reached, the server keeps running: **Sign in with your identity provider** answers that sign-in is
unavailable right now, and token sign-in still works.

The server log names each administrator action as `admin=<subject> via=oidc` (or `admin=<token name> via=token`), and
each sign-in, refusal and sign-out with the subject. It never holds a code, a token, a cookie or the client secret.

## Users and tokens

The admin page also shows who can use Commonbook and lets an administrator change that without touching the
deployment. It has more sections: agent tokens, people and roles, guideline confirmations (with the
[portal](../portal/) on), the administrators and why, and an audit trail. They need the same sign-in as the
proposals: an administrator's token or an administrator's session.

### Agent tokens

Every token is listed with its name, where it is defined, when and by whom it was made, when it was last used, and
whether it was revoked. A token or its hash is never shown.

#### Which hook each agent runs

The column **Claude Code hook** says which version of the [hook](../claude-code/#what-the-hook-does) last asked the server
for a hint with that token, and when:

| Text | Meaning |
|---|---|
| Up to date | the same hook as the one in this release of the server |
| Another version than this server ships | an older or a newer one, or one that somebody changed |
| An older version, which does not say which it is | a hook from 0.2.0 or before, or another client that uses `/hint` |
| Not seen | no hint was asked for with this token since the server keeps this |

Run `integrations/claude-code/install.sh` of this release again on the agent's machine to bring it up to date. When
several machines use one token, you see the one that asked last.

There are two kinds, and a name can be in only one of the two places:

- **Tokens from the environment** (`COMMONBOOK_MCP_TOKENS`, `COMMONBOOK_MCP_TOKEN`) work as before and are read-only
  on the page. To add or revoke one, change the deployment's settings and restart, as in
  [One token per agent](../configure/#one-token-per-agent). They keep working while the database is down.
- **Tokens made on the page.** Type the agent's name and choose **Create token**. The server makes a random token
  (32 bytes from Python's `secrets`, 64 hex characters), shows it once with a **Copy token** button, and keeps only
  its sha256 in the database. Give it to the agent over a private channel, then choose **Done, hide it**. The page
  cannot show it again: when it is lost, revoke it and make a new one. Until you choose **Done, hide it**, the
  browser asks before you leave or reload the page. **Revoke** asks for a confirmation and then refuses the token
  from the agent's next request. A revoked name can be used again for a new token.

Members do not make their own tokens: an administrator makes one for each agent and gives it to its owner.

Names follow the same rule as in `COMMONBOOK_MCP_TOKENS`: 1 to 64 letters, digits, `.`, `_` or `-`, starting with a
letter or digit. The page refuses a name that the environment already has, and `default`. When the environment later
gets a name that a database token has, the database token is ignored (the page marks it, the server log says so);
revoke one of the two. A token made on the page is never an administrator: `COMMONBOOK_ADMINS` names environment
tokens only. Tokens can be made only when the server runs with at least one environment token, because a server
without tokens does not check them. At most 500 tokens made on the page can be active at the same time.

How fast a change takes effect: each server process keeps a copy of the active database tokens and reads it again
when it is older than 5 seconds. A revocation takes effect at once in the process that handled it, and within 5
seconds in the others. When a process cannot read the database for 30 seconds, it answers every database token with 503
until it can again; environment tokens are not affected. See
[When the database is down](../production/#when-the-database-is-down). "Last used" is written about once a minute, not on every request.

The command-line way still works and is the only way for environment tokens:
`commonbook-mcp --hash-token` turns a token into the hash for `COMMONBOOK_MCP_TOKENS`.

### People and roles

Everyone who signs in with [your identity provider](#sign-in-with-your-identity-provider) is recorded, also when they
are not an administrator: Commonbook can only give a role to someone it knows. A person is identified by the
provider's issuer and subject (`sub`); the page shows the name and e-mail address the provider gave.

An administrator can give a person the role **administrator**, and take it away. The person gets in at their next
sign-in; taking the role away ends their session at once (within 5 seconds in other server processes). Each change
asks for a confirmation in a dialog. **Remove person** sits under **More** in the person's row. A filter above the
list finds people by name or e-mail address.

Groups at your identity provider are the main way to make someone an administrator; a role given in Commonbook is the
exception, for someone you cannot put in a group. **Such a role stays when the person leaves the provider's group**:
it ends only when an administrator takes it away here, or the person can no longer sign in at the provider. The page
marks these people and says who gave the role and when ("role granted in Commonbook by ... on ..."); check that list
when someone leaves. These rules keep the installation safe:

- **The environment always wins.** Administrators by token name (`COMMONBOOK_ADMINS`), by group
  (`COMMONBOOK_OIDC_ADMIN_GROUPS`) or by e-mail address (`COMMONBOOK_OIDC_ADMIN_EMAILS`) are shown, but nothing on
  the page removes them. Removing someone's role or their record does not lock out someone who is also an
  administrator by group or e-mail address.
- **Nobody changes their own roles.** A signed-in administrator cannot give themselves a role, take one away from
  themselves or remove their own record, whatever made them an administrator (group, e-mail address or role). So
  nobody can give themselves a role that outlasts their group, and nobody locks themselves out. Another administrator
  can make the change. A token administrator has no person record, so this rule does not touch them.
- **Everything is audited.** Each token made or revoked, role given or taken away, person removed, proposal approved or rejected, shared item
  withdrawn or put back, and change of the AI review is written to
  the audit trail with who did it, what and to whom, in the same database transaction as the change.

The section **Administrators and why** lists the administrator tokens, groups and e-mail addresses from the
settings, and the people who are an administrator, with the reason: a group or e-mail address (as at their last
sign-in) or a role granted in Commonbook, with who granted it and when. People with a granted role are listed apart.

**Remove a person** deletes their record, their roles and their [guideline confirmations](../portal/#guidelines-and-confirmations). The audit trail keeps its entries without their name: they
show "a removed person". Tokens they made stay until someone revokes them. A person who signs in again is recorded
again. See [What is stored](../production/#what-is-stored) for the data that is kept.

With the [portal](../portal/) on, the page also offers the role **member** (**Give portal access**). It lets a
person into the portal when `COMMONBOOK_PORTAL_MEMBER_GROUPS` would not; it gives nothing on the admin page. It
counts from the person's next sign-in; taking it away, or removing the person, ends their portal session at once
(within 5 seconds in other server processes).

Roles given in Commonbook are a second source next to your identity provider. If your provider manages groups, an
administrator group there is easier to review and to take away when someone leaves; use the role here when that is
not possible.

### Guideline confirmations

With the [portal](../portal/) on, the section **Guideline confirmations** shows, per guideline, how many people
confirmed its current version, only an older version, and not the current version (older or none: the portal's
"not confirmed yet"), and how many people confirmed each version. It shows
no names until you ask: choose a guideline and a group (for example the people who have not confirmed the current
version) and **Show names**. **Download as CSV** saves that list as a file. Each list of names and each download is
written to the server log with who asked. The numbers are the same as on the portal's
[confirmations page](../portal/#guidelines-and-confirmations) (the same code counts both), which the section links to. The
portal's menu stays at the top of the admin page, and both use the same light or dark choice.

Commonbook only knows people who signed in at least once. Someone who never signed in is unknown here and is not
counted; the section says how many people Commonbook knows. To check against everyone in your organisation, compare
the export with the list from your identity provider.

### Audit trail

The audit trail shows the newest 100 changes, newest first; a filter narrows it to one kind of change. The full list
is in the database (`admin_audit`); [`GET /admin/api/audit?limit=500`](../../reference/mcp/#tokens-people-and-the-audit)
returns up to 500.

## Limits

- **Gitea only.** The storage repository must be on a Gitea server. Other forges are not supported for sharing.
- **Text files only.** A skill is its `SKILL.md` plus at most 50 other text files (UTF-8). Binary files, such as
  images or archives, are left out, the agent tells the user which ones, and the rest of the skill can still be
  shared. With the Claude Code hook, a symlink inside the skill folder means the skill cannot be shared, and so does
  a `SKILL.md` that is not text.
- **`--bundle` checks the files, not the whole proposal.** With the Claude Code hook,
  `commonbook_skills.py --bundle NAME` checks on your machine the path and character rules and the frontmatter
  (all but whether it is [valid YAML](../../reference/mcp/#frontmatter)), and says why a skill fails them; see
  [Sharing the skills you make](../claude-code/#sharing-the-skills-you-make). Only the server checks for secrets and
  private details, whether the name is already indexed, waiting or stored, and the hourly limit. A skill that passes
  `--bundle` can still be refused.
- **An MCP server is shared as a description.** The code is not shared, only `MCP.md` and `server.json`. The description can
  be wrong about what the code does, and the administrator cannot see the code in this route. Commonbook does not connect
  to the server or look the package up, so it does not know whether the details in `server.json` work.
- **The pattern check is a pattern check.** It catches the common shapes of secrets and private details. It cannot
  recognise a host name, a person or a customer.
- **An AI review is advice.** It can be wrong, and a skill can be written to fool it. The administrator reads the
  text.
- **The admin page's token gives full administrator rights to whoever has it.** It is the same token the agent
  uses. Keep it out of shared machines, and revoke it by removing it from `COMMONBOOK_MCP_TOKENS`.
- **A session from the identity provider cannot be revoked before it expires**, except by changing the client secret,
  which ends every session. Keep `COMMONBOOK_OIDC_SESSION_SECONDS` short. A session that rests on a role given in
  Commonbook ends when the role is taken away.
- **The user and token sections need the admin page**, so sharing must be set up. Without it, tokens are managed in
  the environment only.
- **The sender is not named** in the proposal, and the administrator cannot see who it was except through the server
  log. The pull request holds a code that is made from the token's name, the branch and `COMMONBOOK_SHARE_TOKEN`, and
  that differs per proposal. Whoever has that token and knows the names of your agent tokens can work out the sender.
- **`my_proposals` does not know every proposal.** It leaves out proposals made before the server had this tool, or
  under another `COMMONBOOK_SHARE_TOKEN`. It looks through the 200 oldest open and the 200 last changed closed pull
  requests. A new token with the name of a revoked one sees the proposals of the old one.
  One token runs one call at a time; four more can wait, the rest is refused. A call that takes longer than 30 seconds fails.
- The admin page reads every open proposal's trees and files each time it loads, so many waiting proposals make it
  slow.
- File names that Windows does not allow (`CON`, `aux.md`, a name that ends in a dot) are not refused.
