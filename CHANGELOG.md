# Changelog

## Unreleased

Upgrade note: run `install.sh` again on every machine with the Claude Code hook. The database stays the same.

- The hook asks once whether a new agent (`.claude/agents/`) or a new skill inside a project (`.claude/skills/`) may be
  shared. Before, it asked only about skills in `~/.claude/skills`. An agent is shared inside a skill. The MCP server's
  own instructions name agents too.

## 0.9.0 (2026-12-27)

Upgrade note: run `install.sh` again on every machine with the Claude Code hook. The database stays the same. See
`docs-site/src/content/docs/project/upgrading.md`.

- An agent of Claude Code can be shared inside a skill, as `agents/<name>.md`. The admin page names the agents of a proposal
  and says when one sets hooks, MCP servers or a permission mode, or gets every tool. The user who proposes it is told the
  same. The guide has an example.
- The skills scan says when an agent that you installed from a shared skill differs from the shared version.
- The hook recognises new agents: in a prompt ("design a product owner agent", "I'm thinking about an agent for…") and as a
  new file in `.claude/agents/`.
- The hook sees files that are placed with `cp`, `mv` or `install`. Backups, renames and copies of a tool under its own
  name get no reminder.
- One `find_existing` call no longer silences the reminder at a new file for the rest of the session. It covers one new
  component, and the next one gets a reminder again. A second `SKILL.md` in a session never got one before.
- To know that later, the hook keeps the paths of new files per session in `commonbook/state/`. They are never sent.
- The installer warns when LifeOS generates `settings.json`. When that version may drop the hooks, it prints the entries for
  `settings.user.json`.
- A command with a very long heredoc that never ends no longer slows the hook down.
- The docs say that adding only the MCP server gives no hook and no skill, and the portal's connect page explains
  `--allow-insecure-http`.

## 0.8.1 (2026-12-25)

Upgrade note: run `install.sh` again on every machine with the Claude Code hook. The database stays the same. See
`docs-site/src/content/docs/project/upgrading.md`.

- The skills scan recognises a copy of a shared skill that somebody adapted, for example by putting their own name in it.
  When the name is the same and so are at least 70% of the words at the start of the description, the report says "probably a copy"
  and starts of that skill are counted. Before, it said "perhaps another skill" and 0.8.0 never counted it.

## 0.8.0 (2026-12-25)

Upgrade note: run `install.sh` again on every machine with the Claude Code hook. The server makes two new tables by itself.
See `docs-site/src/content/docs/project/upgrading.md`.

- The server counts how often agents fetch a shared skill or MCP server with `get_skill` or `get_mcp`.
  `commonbook-report` lists the items, and `/metrics` has `commonbook_fetches_total{agent, kind}`, without
  their names. The counts follow `COMMONBOOK_SEARCH_RETENTION_DAYS`.
- The hook reports when an installed copy of a shared skill is started, with the Skill tool or typed as `/name`. A skill
  is installed once and then used many times, so fetches alone say little about use. Only the folder name of the shared
  skill is sent, never the name of another skill. The number is in `commonbook-report` and in
  `commonbook_starts_total{agent, kind}`. `COMMONBOOK_HINT_SIGNALS=0` turns it off.
- The hook recognises a clone or worktree whose folder has another name than the repository, by the remote in its git
  config. A use of a hit in such a folder was not counted before.
- Calling `my_proposals` no longer counts as using an MCP server called `commonbook`.
- The docs say what `used` means: the agent touched the item after it was shown. It does not say that the hint was the
  reason.

## 0.7.0 (2026-12-24)

Upgrade note: the first sync reads every repository again, once. Search keeps answering meanwhile. Installed hooks need no
change, and neither does the database. If you have your own portal repository, two starter pages have a better text about
privacy. See `docs-site/src/content/docs/project/upgrading.md`.

- The sync log names every skill and MCP server whose frontmatter cannot be read, with the path and the line, in
  `index.unreadable`. An MCP server with a colon in an unquoted description used to stay out of the search without a word.
- The sync log also says why a folder in `skills/` or `mcps/` of the shared repository is not in the index, and what to
  rename or move.
- A skill with frontmatter that cannot be read no longer shows that frontmatter as its summary.
- API: each item in `GET /admin/api/shared` has `indexed`: `true`, `false`, or `null` when the database cannot be read.

### Admin page

- A proposal no longer says "No findings". The page says which patterns the automatic checks look for, and that nobody
  checked what the proposal does.
- A proposal names its scripts, its files marked as executable, and what an MCP server connects to or starts. The question
  before you approve repeats this.
- A new version of an MCP server that keeps a `server.json` that breaks a rule can no longer be approved. The page says
  which rule. A version that repairs or removes the file can be approved.
- Files are shown in full height, with their number of lines.
- A shared item that is not in the index has a warning.
- The advice of the AI review is no longer green, and the page says that the AI can be wrong.

### Portal

- The search shows only items that are close enough to the question, by the same limit as `find_existing`
  (`COMMONBOOK_FIND_MIN_SIM`), and says so when it finds nothing. It used to call its first result the best match, whatever
  you typed. A name with a typing error is still found, with "Did you mean this?".
- A page past the last one shows the last page.
- The page of a shared skill or MCP server has a sentence to copy to your assistant, which then fetches it.
- After you confirm a guideline, the button to the next one is readable and "Confirmed" stays out of its circle.
- The starter pages about privacy and Claude Code say what the hook and the weekly skills scan send, how long the server
  keeps it, and that secrets in a question are not filtered out.

## 0.6.0 (2026-12-23)

Upgrade note: the first sync removes everything from the index that no administrator approved. To keep it, put
`index_found: [skill, mcp, tool, doc]` in `repos.yaml` before you upgrade. To list only approved items, the `sync` service
needs `COMMONBOOK_SHARE_URL` and `COMMONBOOK_SHARE_REPO`; the new `compose.yaml` passes them. When they are missing or wrong
the sync fails and the index stays as it was. Installed hooks need no change, and neither does the database. The MCP registry is off until you set `COMMONBOOK_REGISTRY`. See
`docs-site/src/content/docs/project/upgrading.md`.

- By default the index holds only the approved skills and MCP servers of the shared repository. `index_found` in
  `repos.yaml` adds what is found in repositories, per kind. What these settings no longer allow also leaves the index files
  and the cached copies, before a forge is asked. `COMMONBOOK_SHARE_REPO=none` says that there is no shared repository.
- `COMMONBOOK_SHARE_WEB_URL`: the address in the links of your Gitea, when it is not `COMMONBOOK_SHARE_URL`. Set it for the
  sync and the server; without it the sync refuses to guess.
- An unknown, empty or wrong field in `repos.yaml` stops the sync before it removes anything.
- An item that holds a secret is not indexed. The sync log names the repository, the path, the line and the kind of secret
  in `index.refused`, never the value. Private addresses, e-mail addresses and home folders do not keep an item out; the
  log counts them.
- A cached copy with damaged git settings is made again. The sync only removes folders and index files it made itself.
- Docs: how to share a script worth reusing, as a skill with the script in its folder.
- Docs: the install, upgrade and reference pages were checked against the code. The example environment file has the new
  variables.
- Your own MCP registry: GitHub Copilot in VS Code and other programs that read an MCP registry can list the MCP servers an
  administrator approved, at `/v0.1/servers`. It is read-only and holds nothing else. `COMMONBOOK_REGISTRY=token` asks for a
  Commonbook token; `open` lets everybody who can reach the server read the list. VS Code sends no token, so it needs
  `open` or a proxy that adds one. See `docs-site/src/content/docs/guides/mcp-registry.md`.
- `share_mcp` takes `server_json`: the address or package of the MCP server in the official server.json format. It is
  checked against the official schema, and a value in the place of a secret is refused. A server without it works
  as before, but is not in the registry.
- `share_mcp` takes `update`, for a new version of a shared MCP server. `get_mcp` gives the version to pass, and the
  `server.json`.
- Admin page: an MCP server shows what its `server.json` makes a program do, and a new version shows its differences.
- API: a proposal of an MCP server has `connection`, and its `files` can hold the `server.json`.
- `compose.yaml` passes `COMMONBOOK_REGISTRY` to the server, empty unless you set it.

## 0.5.1 (2026-12-23)

There is no version 0.5.0. The tag `v0.5.0` was put on the code of 0.4.0 by mistake, and release tags cannot be moved or
removed here. Do not use it.

Upgrade note, from 0.4.0: installed hooks need no change, and neither does the database. See
`docs-site/src/content/docs/project/upgrading.md`.

- Docs: `docs/code-scanning.md` says why each closed CodeQL alert was closed, and what was tested.
- A server with another embedding model than the index refuses to search and names both models in its log. It used to
  compare vectors of two models, which gives wrong hits, or a database error that did not say why. Give the server and
  the sync the same `COMMONBOOK_DENSE_MODEL` and `COMMONBOOK_SPARSE_MODEL`.
- Docs: how to change the embedding model and keep tokens, people and searches, under "Running it for a team". The advice
  was a fresh database, which loses them.
- Docs: what a backup of the database is for. The page said that only searches and outcomes are lost without one, but so
  are agent tokens, roles, guideline confirmations and the audit.
- `SECURITY.md`: the known limitations on tokens, metrics, the portal, the database role and `get_skill` match what the
  server does.
- Skill gate: a pull request that only removes a skill is reported as "No skills to check" and no longer as "No skills
  changed".

### Admin page

- Each waiting proposal shows what approving it would put in the index: name, kind, owner, summary and path, made by the
  indexer itself. When the index cannot use the text, the page says that the proposal cannot be approved as it is, and why.
- Under it are the closest items that are in the index now, at most five, with their owner, a link and how close they
  are. An item with the same name is marked. Nothing of a preview is indexed or written to the search log.
- API: `GET /admin/api/proposals/<id>/preview?sha=<commit>`, for administrators only.

### Index

- A `CODEOWNERS` that is a symlink is no longer read as if the path it points to were a list of rules for GitHub. On
  GitHub, and in `.github/`, it is skipped and the next place counts. In the places Gitea reads, Commonbook does what
  Gitea does: it does not follow the symlink and takes that path as the text of the file. The owners of a repository
  this applies to change at its next commit.

### Shared skills

- An administrator can withdraw a shared skill or MCP server on the admin page. It is removed with a normal commit, so
  the history stays. From then on agents cannot fetch it, and after the next index run they cannot find it either.
- An administrator can put back an earlier version, or a withdrawn skill, after seeing the differences per file. Images
  come back too. An old version that fails today's checks is refused with the reason.
- Both go through a pull request that Commonbook merges at once. The bot account needs the same rights as for approving,
  so the default branch of the storage repository can stay protected against pushes. If it requires approvals or status
  checks, the forge refuses these two, because nobody can review them before the merge. These pull requests are not in
  the lists of proposals.
- The new tool `my_proposals` shows an agent what became of the proposals made with its own token. It does not know
  proposals from before this version.
- An administrator can give a reason when rejecting a proposal. The agent that proposed it can read it.
- A reject call to the admin API can still go without a body. A call with a body now needs
  `Content-Type: application/json` and a JSON object; before, the body was ignored.
- The server approves, withdraws and puts back one thing at a time. An approval after which the skill has no `SKILL.md`,
  because somebody changed the storage repository at the same moment, is reported.
- The audit trail has two new actions, `shared_withdraw` and `shared_restore`. An entry ends with `(outcome unknown)`
  when the storage repository did not say whether the change was made. The database does not change. Version 0.4.0 shows
  the new entries with the word "token" in front of the name.

## 0.4.0 (2026-12-23)

Upgrade note, from 0.3.0: run `integrations/claude-code/install.sh` again from a normal terminal, on every machine with
the hook, to compare your skills with the shared ones. Fewer hints work without that. See
`docs-site/src/content/docs/project/upgrading.md`.

### Hints

- The server gives no hint on an approval or on words about how to work. When it is not sure, it gives the hint.
- A message from another agent gets a hint only when it asks for work. An order in the middle of a sentence, or of two
  words, can be missed. `COMMONBOOK_HINT_GATE=0` turns this and the rule above off.
- Items in test, trial, sample, fixture and attachment folders are left out of hints. `find_existing` still finds them.
- `COMMONBOOK_HINT_AGENT_PREFIXES` names what messages between your agents start with, when the server does not
  recognise them.
- The search log keeps why a hint was held back, and which hits (new column `searches.held`, new table
  `search_held_totals`). `commonbook-report` and `commonbook_hints_held_total` count them per reason.
- The retrieval eval follows the same rules, so "shown by hook" and the false alarms can drop. It lists the tasks whose
  hint was held.

### Shared skills

- The skills scan says whether your copy of a shared skill is the same as the shared version or differs from it, and in
  which files. The agent shows the difference and asks what to do: take the shared version, propose yours, or leave it.
  The scan and the hook change nothing themselves.
- `commonbook_skills.py --leave NAME` keeps a difference and stops the question until either side changes. `--json` has
  a new field `shared` per skill.
- API: `POST /skills/compare` also answers with a digest per file of the shared skill. The comparison is made on your
  machine, and the scan sends nothing it did not send before. Old hooks keep working.
- When several indexed skills have the same name, the comparison shows the one in the shared repository.
- Files in `node_modules` can no longer be shared, and `get_skill` leaves them out. Reject a waiting proposal that has
  them.
- `--skip`, `--exclude` and `--bundle` look for the name of a skill first, and for the name of its folder only when no
  skill has that name. `--exclude NAME` no longer also leaves out another skill whose folder has that name. A name that
  still fits two skills is refused.

## 0.3.0 (2026-12-22)

Upgrade note, from 0.2.0: run `integrations/claude-code/install.sh` again on every machine with the hook, and copy `skillgate.py`
again if you use the skill gate. The first sync reads every repository again, once. See
`docs-site/src/content/docs/project/upgrading.md`.

### Search

- A search returns `k` different items whenever that many are close enough. Weak hits and copies of one skill used to
  take places, so agents often saw one or two hits where there were more. The same copy is now shown every time.
- "Updated N days ago" is the date of the item itself. It was the date of the last commit in the repository. An item
  without a known date says "update date unknown". For this the sync keeps the last 2000 commits of each repository,
  without file contents, in its cache.
- Owners can change. `CODEOWNERS` is read the way GitHub or Gitea reads it, and a rule for a skill's folder owns the skill.
- Skills and MCP servers in a folder named `build`, `dist`, `vendor` or `venv` are found, and so are MCP servers on
  `@modelcontextprotocol/server` or with a dependency such as `mcp (>=1.2,<2)`.
- `commonbook-search` shows copies as one result.
- The retrieval eval scores what agents get, so `commonbook_eval_score` can drop without a change in the search. Check
  a `--min-recall5` gate or an alert on it. In the JSON report `below_threshold` is now `hidden_by_hook`.
- `compose.yaml` passes `COMMONBOOK_FIND_MIN_SIM` to the server and the sync. It reached neither before. With a compose
  file of your own, set it for both.

### Claude Code hook

- More real use of a hit is counted: `get_skill` and `get_mcp`, edits, a skill typed as `/name`, and a script run after
  `cd` or by its full path. Text that only mentions a hit no longer counts: a `report_outcome`, a comment with its link,
  a WebFetch prompt. Expect fewer `used` signals from MCP tools.
- Run `install.sh` from a normal terminal. It registers the MCP server again, once, so that a new `--token-file` takes
  effect. Hook entries you moved to `settings.local.json` stay there and are updated; the installer stops when that file
  is invalid JSON.
- The admin page shows for each token which hook it last used, and whether that is the one this server ships. The hook
  sends its version for this (12 characters, a hash of its own file). New table: `agent_hooks`.
- Slash commands, notifications, short build prompts and `~~~` code blocks no longer leave the machine. The docs promised
  this already.
- A server that answers slowly no longer costs you the hint. The hook waits at most 2 seconds for it, and stops after
  4 seconds in all.
- No more reminders for files in the temporary folders of macOS, or for files that only sit under `~/tools` or `~/bin`.
- The uninstaller cleans the settings before it removes files, stops at invalid JSON, and also reads
  `settings.local.json`. A missing hook file no longer blocks prompts. Installing with another `--url` moves the MCP
  server too.
- API: `POST /hint` takes `min_sim` and `hook`. Hooks that send neither keep working.

### Sharing skills

- `share_skill` and `share_mcp` refuse frontmatter that the index cannot read, and say what to change. Such a proposal
  could be approved and then never show up in a search. The frontmatter of a proposal can be at most 8192 characters.
- The check for private details also finds quoted names (`"api_key": "..."`), Google and npm keys, Slack webhooks, and
  addresses or home folders before a full stop. A value with a letter and a digit after a name such as `password` or
  `token` is refused when in doubt; plain code, paths and web addresses pass.
- One broken proposal or a very large pull request no longer hides the other proposals on the admin page.
- More invisible characters are refused. The joiners that Persian and Hindi need, and those in emoji, are allowed.
- A proposal that was changed on the forge stays in the list, with only a button to reject it. It used to disappear and
  keep its name taken. API: `unreadable` in `GET /admin/api/proposals`.
- A slow merge is no longer reported as a failure, a proposal that fails leaves no branch behind, and long AI reviews in
  other scripts than Latin are kept.
- Skill gate: it reads every file of a skill, and fails on files under `skills/` that belong to no skill.

### When something is down

- With the database down, members of the portal and agents with a token from the admin page get 503 with `Retry-After`.
  Members ended up in a sign-in loop and were locked out for ten minutes; agents got a 401. Alerts on those codes need
  a look. `/metrics` and `/hint` answer 503 when a query fails.
- A source that cannot be listed no longer stops the sync for the others, and its repositories stay in search. A
  damaged or missing `state.json` and a damaged cached clone repair themselves. A repository that its own source no
  longer lists still leaves search.
- A file with odd YAML values no longer fails its whole repository.
- Old searches and signals are deleted after a failed sync cycle too.
- The sync changes the database schema only when something is missing, and waits at most 3 seconds for a lock.
- The AI review and the identity provider have one time limit for the whole answer.

### Portal and admin page

- What people search for on the portal stays out of Commonbook's access log. A reverse proxy has its own log: leave out
  the query for `/portal` there.
- Signing out on `/admin` ends the portal session too.
- An administrator who opens a portal admin page from a mail or chat gets a way in instead of only a refusal.
- `/portal/admin` and the log name the content files that are left out, with the reason.
- Corrected messages, button labels and late answers on the admin page. Pages print in light colours with the dark theme.

### Proposals for shared skills

- `share_skill` can propose a new version of a skill that is in the shared skills already (parameter `update`,
  with the new field `version` of `get_skill`). The admin page shows such a proposal as differences per file, and
  approving is refused when the skill changed in the meantime.
  API: `update` in `GET /admin/api/proposals` and in `GET /admin/api/proposals/handled`.
- Admin page: **Review with AI** on a waiting proposal asks the AI reviewer for a judgement, also for a proposal made
  before the review was set up, and **Review again with AI** replaces an earlier one. It reads the commit shown on the
  page and refuses when the proposal changed since. API: `POST /admin/api/proposals/<id>/review`.
- An AI review of a proposal runs in the background and gives the model five minutes. It was 60 seconds, too short for a
  thinking model with a large skill, so such proposals stayed without a review. The admin page shows next to the button
  that the AI is reading and for how long, and why a review failed.
- Admin page: messages of a section stay in view while you scroll through it.
- Admin page: **Handled proposals** lists the newest 50 that were approved or rejected, with the outcome, who decided and
  the AI review. API: `GET /admin/api/proposals/handled`. The audit now records who approved or rejected a proposal
  (new column `admin_audit.proposal`, added at start).

## 0.2.0 (2026-12-22)

Upgrade note: from 0.1.0, run one SQL step for the new PostgreSQL image and run the hook installer again. The first
sync reads every repository again. See `docs-site/src/content/docs/project/upgrading.md`.

- Dependencies: fastembed 0.9.1 to 0.10.0 (the default models gave the same vectors in a comparison of 111 texts, in
  about half the time, so nothing needs embedding again), mcp 2.3.0 to 2.4.0. For development: jsdom 26.1.0 to 31.3.0,
  which needs Bun 1.5.0 (CI and the docs build moved from 1.4.5).
- The package and the MCP server now report the release's version number; 0.1.0 reported 0.0.1.
- Admin page: an "AI review" section to choose the provider that gives new proposals a first judgement: Anthropic,
  OpenAI, Z.ai, or any OpenAI- or Anthropic-compatible base URL. "List models" asks the provider for its models, "Save
  and test" judges a sample skill, "Turn off" deletes the key. It works from the next proposal on, without a restart,
  and needs no new environment variable. The API key is stored encrypted with a key derived from
  `COMMONBOOK_SHARE_TOKEN` (after changing that token, enter the API key again), is never sent back, logged or
  audited, and is used only for the address it was saved for. Changes are in the audit. A reviewer set in the
  environment (`COMMONBOOK_REVIEW_URL`, `COMMONBOOK_REVIEW_MODEL`) still wins and is shown read-only. A plain http
  address needs `COMMONBOOK_REVIEW_ALLOW_HTTP=true`. New table: `review_settings`, made at the next start.
- Admin page: with the portal on, it keeps the portal's menu (Administration is the current place), and it follows and
  offers the same System, Light or Dark choice as the portal.
- Sharing: a skill can now bring the other text files of its folder (scripts, references, templates).
  `share_skill(skill_md, files)` takes `files` as a map from a path relative to the skill folder to its text; callers
  that send only `skill_md` work as before. A skill may have at most 50 files besides `SKILL.md`, 65536 characters
  each and 524288 characters in total. Paths must stay inside the skill folder. No part of a path may be named
  `SKILL.md`, `MCP.md`, `package.json` or `pyproject.toml` (any case, any depth), and no file below the top level may
  be a `README.md`: the indexer would read each as an entry of its own. No text, `SKILL.md` and `MCP.md` included,
  may hold a NUL, a lone surrogate (this used to crash the call), or invisible, bidi or control characters, DEL
  among them. The full list is in the MCP reference:
  [path and character rules](docs-site/src/content/docs/reference/mcp.md#path-and-character-rules). A refusal names
  the path and the line, never the content. The pattern check runs on every file and every path and names where it
  found something (`scripts/run.sh line 2: private IP address`; `path of notes/***.md: access token`, with the
  matched part replaced; findings in `SKILL.md` now read `SKILL.md line N: kind`). A proposal is one commit with all
  its files, made with Gitea's "Modify multiple files in a repository" call, and one pull request. Binary files cannot
  be shared: the agent leaves them out and tells the user. `share_mcp` stays one file.
- Admin page: the list and approving read what a proposal changes from its head commit, the one the forge is told to
  merge, and no longer from the pull request's file list. Gitea updates that list in the background after a push, so
  it could show an older commit and let an unseen file through. The head commit must have one parent, the pull
  request's `merge_base`. Its git tree may differ from that parent's only by new plain or executable files in the
  proposal's own folder: the `SKILL.md` and at most 50 more, with no symlink and no submodule. The page shows each
  extra file under the `SKILL.md`, open, with its path as a heading, and the admin API returns them as `files`. The AI
  review sees every file, each after a header with its path.
- `get_skill` and `get_mcp`: `get_skill` returns one JSON object, `{"skill_md": ..., "files": {path: text}}`, the
  shape `share_skill` takes, and only files that keep the path and character rules. Every character outside ASCII is
  written as a `\uXXXX` escape, and so are DEL and the C1 controls; the `Q` of the words of the fence markers is
  escaped in any case. Files over 65536 characters, symlinks, submodules, folders that are too deep and folders past
  the listing limit are left out and counted; a folder counts once, so the number is a lower bound. A file that
  Gitea's folder listing gives as over 262144 bytes is counted without being downloaded, and so is a file whose
  answer is cut off at the 1 MiB read limit or is not valid JSON, with a warning in the log that names the path,
  never the content. A network or HTTP error still fails the call. The tool description gives the full path rules an
  agent must keep when it writes the files (at most 200 characters, 5 parts and 100 characters a part). `get_mcp`
  returns only `MCP.md`, and refuses one that holds the words of the fence markers in any case or spelled with
  look-alike characters; the refusal now says "fence markers".
- Indexer: a skill folder is one entry. Nothing in or below a folder with a `SKILL.md`, in any indexed repository,
  becomes a `tool` or `doc` entry of its own (scripts, executables, documents, a `README.md` at any level); a deeper
  `SKILL.md` and an MCP server inside it still do. A `SKILL.md` at the top of a repository is an exception: the rest
  of that repository keeps its own entries, apart from its top `README.md`. Every file named `SKILL.md` counts, with
  or without frontmatter: a template called `SKILL.md` in `docs/` makes `docs/` one skill entry. The index format is
  now 4, so the first sync after the upgrade reads every repository again.
- Claude Code hook: a new skill with more files than its `SKILL.md` (scripts, references, subfolders) is now asked
  about too. The question is skipped only for a skill `share_skill` cannot take, for example one with a symlink inside,
  a file that breaks the path and character rules, or frontmatter the server would refuse (no `---` block, no
  `name`, a name that gives no folder name of 1 to 64 letters, digits and dashes, a `description` under 20
  characters). The hook checks the same rules as the server, tested against `share.check_files`, and the agent then
  says why in one line. Hidden files and folders, `__pycache__`, `node_modules` and files that are not text (binary
  or not UTF-8) are left out and never sent; a binary file no longer stops a skill from being shared, but a
  `SKILL.md` that is not text does. A file over its size limit whose first 8 KiB look like text is read on in 64 KiB
  blocks, at most 16 MiB per file and 32 MiB per skill, to find out whether it is binary after all. Text read to its
  end and still over the limit is refused; a file that cannot be read to its end within those limits is left out
  with the reason `too long to check`. New:
  `commonbook_skills.py --bundle NAME` prints a skill as JSON (`skill_md` and `files`, exactly as `share_skill` takes
  them, and `left_out`, each left-out file or folder with its reason), or the reason it cannot be shared (exit
  code 11). The agent is told to name the left-out files to the user and never to send them. The skills scan marks
  only skills that cannot be shared, with the reason (`share_problem` in `--json`), instead of every skill with more
  than one file. Run `install.sh` again to get it.
- Docs for sharing skills with more than one file: the agent's order is now described correctly (collect the files,
  remove private details, show every file, wait for the OK, only then send), and so is the order of the server's
  checks. The path and character rules are in one place, the MCP reference, and the other pages link to it. The MCP
  reference now gives `share_skill`'s answer with "with N more files", the `path of <file>: kind` form and the cap of
  20 for the admin `checks`, and how `get_skill` escapes text. The portal's item page shows only the `SKILL.md`, and
  Upgrading says to run `install.sh` again and explains index format 4.
- Claude Code hook: the agent now asks which of your skills may be shared. A new `Stop` hook asks once about a skill
  that appeared in `~/.claude/skills`, and every 7 days (`COMMONBOOK_HINT_SCAN_DAYS`) has the agent run the skills scan
  and ask about the ones that are not in Commonbook. "Never ask again" is a skip list: `commonbook_skills.py --skip`,
  `--unskip` and `--skipped`, also through the `search-before-you-build` skill. A skipped skill is not sent either.
  `COMMONBOOK_HINT_SHARE=0` switches it off. Run `install.sh` again to get it. For clients without the hook, the MCP
  server's instructions tell the agent to ask after it wrote a skill.
- Portal: a new look, the "Front door" design, on every page, in light and dark (the browser's setting, or a choice
  kept in the browser) and from a 320 px phone to a wide screen. The front page has a search field, four doors (I am
  new here, What am I allowed to do, connect my assistant, find a skill or tool), your first week and what you still
  have to confirm. The navigation says what a person comes for: Start here, Connect, Guidelines (with the number still
  to confirm), Questions, News, Skills and tools, and Administration for administrators. Start here shows each step
  with "Done when" and lets a person tick it (in their own browser only); the guidelines step is done by itself once
  every guideline is confirmed. Search results lead with the best match and say whom to ask. A guideline shows its
  status at the top, its date, what changed since an older version, a confirm box at the end, and afterwards a
  "Confirmed" banner with the next guideline. Questions have a link each (`?open=`) and a "Still stuck?" block that
  the footer's "Get help" points at. Copy buttons for the server address, commands and links. Clear empty, error and
  busy states. Every text of the portal's own pages is in `src/commonbook/portal/text.py`.
- Portal: confirming a guideline and signing out are now plain HTML forms that work without JavaScript. They need the
  same exact `Origin` as before, now also `Sec-Fetch-Site: same-origin` when the browser sends it, and take a form
  body as well as JSON (JSON answers as before; a form gets a 303 to a page). The pages now send
  `Referrer-Policy: same-origin` instead of `no-referrer`, because with `no-referrer` a browser sends `Origin: null` on
  a form of the page's own site; other sites still get no referrer. CSP adds `form-action 'self'`. New pages:
  `/portal/signed-out`, and `/portal/admin` for administrators.
- Portal: administrators see per guideline how many people confirmed its current version, how many only an older
  one, and who has not confirmed it yet (people who signed in), and can download that and all confirmations as CSV
  (`/portal/admin/confirmations.csv`, `?missing=<guideline>`), with cells that a spreadsheet would run as a formula
  defused (the OWASP list, full-width forms and leading whitespace included). Only people at the configured
  identity provider are counted. Past the newest 10,000 confirmations the page warns and the CSV answers 409.
- Portal content: optional frontmatter `summary`, `updated` and `change` for guidelines, `done` and
  `check: guidelines` for onboarding steps, `topic` for questions, and `lang` for any file. None of them changes a
  guideline's version. The starter pack uses them, and its connect pages say how to check that it works.
- Portal Markdown: a table or code block scrolls in a region a keyboard can reach; an image is shown as
  "[Image: description]", and as nothing without a description. FAQ answers start at `<h3>`, under the question.
- A shared design system in `src/commonbook/ui/` (colour tokens with their WCAG contrast pairs, stylesheet, icons),
  for the portal and the admin page.

- PostgreSQL image: pgvector 0.8.7 to 1.0.0, now built on Debian 13. An existing database needs one manual step after
  the upgrade (update the extension, reindex, refresh the collation version); see "To pgvector 1.0" in Upgrading. CI
  tests and scans the same version.
- Admin page: new design ("Front door", the portal's look, from the shared `src/commonbook/ui/` stylesheet, icons and
  brand mark, plus the page's own rules) and the fixes from the UX and accessibility reviews. A
  section navigation with counts (proposals, active tokens, people); light and dark follow the system; tables become
  stacked cards on narrow screens; one date format in UTC inside `<time>`. Every confirmation (approve, reject,
  revoke, each role change, remove person) is one native `<dialog>` that names the action and its consequence, starts
  on Cancel and gives focus back; Remove person sits under **More**. Focus moves to a visible place when content
  appears or disappears (sign-in, sign-out, a finished action), status messages are live regions, busy buttons keep
  focus (`aria-disabled`), input borders reach 3:1, headings follow on (h3 names, h4 inside a proposal), every table
  is named once. A `<noscript>` message replaces the blank page without JavaScript. A session from the identity
  provider warns five minutes before it ends. The new token is labelled "(shown once)", and the browser asks before
  leaving the page until it is hidden. With the portal on, the page links to the portal's administration
  (`/portal/admin`, which links back) and gets a **Guideline confirmations** section: counts per guideline and version, names only on request (a filter), and a CSV export; it
  says that people who never signed in are unknown to Commonbook. New routes `GET /admin/api/confirmations` and
  `GET /admin/api/confirmations.csv` (administrators only, logged per list; CSV cells that look like a formula get a
  leading `'`); `GET /admin/api/config` adds `"portal": true` when the portal is on. People get a filter; the audit
  trail a filter by kind and "Showing the latest 100 changes". The page keeps its hash-based CSP with one style and
  one script, text through `textContent`, no storage but the tab's token, and the same sign-out rule.
- Guideline confirmations are counted once, in `src/commonbook/confirmations.py`, for both `/portal/admin` and the
  admin page: the same people (signed in at the configured identity provider), the same rule for the 10,000 newest
  rows (limited only when there are more; the admin page used to say so at exactly 10,000) and the same CSV cell
  defusing, so the two pages always show the same numbers. The portal's confirmations page links to the admin page's
  section and back. The admin page's columns are the portal's (current, older only, not the current version), and its
  first list, "have not confirmed the current version", now includes people who confirmed only an older version
  (before, it listed only people who confirmed none; that group is now "confirmed no version", `state=open`; new
  `state=missing` and `"missing"` count). The `ui` tokens add `code-bg` and `code-ink` (exact text, recessed in dark) and a refresh icon.
- Portal: a browser that opens a portal page without a session (`signed-in` access) is now sent to the sign-in and
  back to that page afterwards, instead of a 401 page; the return page is limited to the portal's own pages. A page
  address with a slash after it (`/portal/`) no longer gets the JSON 401 of the agents' API: BearerAuth lets every
  path under `/portal` through, and the portal redirects it to the page or answers 404.
- Admin page: users and tokens. An administrator can list every agent token (name, where it is defined, created when
  and by whom, last used, revoked; never the token or its hash), make a token for a named agent (32 random bytes,
  shown once, stored as its sha256 in the new `agent_tokens` table) and revoke it, effective from the next request
  without a restart. Tokens in `COMMONBOOK_MCP_TOKENS` and `COMMONBOOK_MCP_TOKEN` work as before, are shown read-only
  and keep working while the database is down; a name can be in one place only. Each server process keeps a copy of
  the database tokens that it reads again after 5 seconds, and refuses database tokens when it could not read them for
  30 seconds; "last used" is written about once a minute. Everyone who signs in with the identity provider is now
  recorded (`people`: issuer, subject, name, e-mail address, last sign-in), so an administrator can give them the
  administrator role (`person_roles`) or take it away, which ends a session that rests on it at once. Administrators
  from the environment (token names, groups, e-mail addresses) cannot be removed on the page, and a signed-in
  administrator cannot change their own roles or record (409), so nobody gives themselves a role that outlasts their
  group at the provider. Such a role is the exception to groups: the page and `GET /admin/api/administrators` list
  people with a role granted in Commonbook apart, with who granted it and when. Every change is written to the audit trail (`admin_audit`), which the page shows. New routes
  under `/admin/api/tokens`, `/admin/api/people`, `/admin/api/administrators` and `/admin/api/audit`; see the guide
  section "Users and tokens". The tables are created by the server and by the sync job. `--hash-token` works as before.
- Portal: web pages for the people of the organisation at `/portal`, generated from git and served by the MCP server
  over HTTP. Optional, off unless `COMMONBOOK_PORTAL_DIR`, or `COMMONBOOK_PORTAL_URL`, `COMMONBOOK_PORTAL_REPO` and
  `COMMONBOOK_PORTAL_TOKEN` (a Gitea repository), are set; a partial or invalid setup stops the server at start. Pages:
  a welcome text with the latest news, "Help, I am new" (a checklist), "How do I connect" (setup commands with this
  server's address, never a token), guidelines, questions with a filter, news, and search and browse through the
  index with a detail page per item (owners, link, and the text of a shared skill or MCP server). The content is
  Markdown with frontmatter in a documented layout; a starter pack ships in `integrations/portal-starter/` and in the
  image at `/app/portal-starter`. `COMMONBOOK_PORTAL_ACCESS` is `signed-in` (default; needs `COMMONBOOK_OIDC_*`) or
  `network`. Sign-in with the identity provider now also works without sharing set up when the portal is on: anyone
  the provider signs in (or, with `COMMONBOOK_PORTAL_MEMBER_GROUPS`, a member of those groups, or a person given the
  new `member` role on the admin page) gets a member session in its own cookie, `__Host-commonbook-member`, which
  never reaches the admin API and is checked on each request: removing the person or the role it rests on ends it.
  Portal sign-ins are recorded in `people` like admin sign-ins. At most 2 portal searches run at once (429 after 5
  seconds of waiting). Markdown is formatted once per content snapshot in a worker thread, at most 32000 characters
  per text and 5 seconds per refresh (the rest as plain text); shared texts are cached per name and commit. The account routes now log a failed store call by the kind of error only, not its message. A signed-in person
  confirms a version of a guideline; each confirmation (the person, guideline, version hash, time) is stored in the
  new table `guideline_confirmations` and removed with the person, and a changed guideline asks for a new confirmation. Administrators see them at
  `/portal/admin/confirmations` and export them as JSON (also with an administrator's token). The sync now records
  when each indexed item is first loaded and when its content changes (new table `artifact_seen`, no personal data),
  for the news; the first load into an empty table is not news. Markdown is rendered with raw HTML off and an
  allow-list of elements; links only to `https:`, `http:`, `mailto:` and within the site; images as their
  description. Every page has a strict hash-based Content Security Policy with `frame-ancestors 'none'`. New
  dependency: `markdown-it-py` (MIT, with `mdurl`, MIT). See the guide "The portal".
- Admin page: administrators can sign in with the organisation's OpenID Connect identity provider (any provider that
  follows the standard, for example authentik, Keycloak or Authelia), instead of pasting a token. Optional, off unless
  `COMMONBOOK_OIDC_ISSUER`, `COMMONBOOK_OIDC_CLIENT_ID`, `COMMONBOOK_OIDC_CLIENT_SECRET`, `COMMONBOOK_PUBLIC_URL` and
  `COMMONBOOK_OIDC_ADMIN_GROUPS` or `COMMONBOOK_OIDC_ADMIN_EMAILS` are set; a partial setup stops the server at start.
  Authorization code flow with PKCE (`S256`), `state` and `nonce`; endpoints from discovery, whose issuer must match
  exactly; the ID token's signature (against the provider's published keys; the client secret only for a provider
  that lists no asymmetric algorithm; `COMMONBOOK_OIDC_ID_TOKEN_ALG` pins one) and claims are checked, and claims it
  lacks are read from the user info endpoint (`email` with `email_verified` only as a pair). At most 4 sign-ins are
  finished at once, and one account (`sub`) finishes at most 10 within the 10 minutes a started sign-in lasts, so it
  cannot fill the list of used sign-ins; a failed callback leaves an existing session alone. Administrator addresses
  are ASCII only.
  An administrator gets a signed `HttpOnly`, `Secure`, `SameSite=Strict` session cookie (8 hours by default,
  `COMMONBOOK_OIDC_SESSION_SECONDS`) that cannot be revoked before it expires except by changing the client secret.
  A request with that cookie that changes something needs an `Origin` equal to `COMMONBOOK_PUBLIC_URL` and a JSON
  body. New routes `/admin/login`, `/admin/callback`, `/admin/logout`, `/admin/api/me` (only with sign-in set up) and
  `/admin/api/config`. Token administrators (`COMMONBOOK_ADMINS`) work as before, alone or next to it. The server log
  now names every admin action as `admin=<name> via=token|oidc` with the action's name (it said `inner` before).
  PyJWT (with `cryptography`), which the MCP SDK already required, is now named as a dependency.
- Skills scan, the first step towards sharing skills through Commonbook. `POST /skills/compare` takes the names and
  descriptions of local skills (at most 50 per request, nothing else: the content of a skill is refused) and answers
  per skill `indexed` (an indexed skill has the same name, or the name of the skill's folder), `similar` (the closest indexed skill is at or above
  `COMMONBOOK_SKILL_SIMILAR_MIN_SIM`, default 0.75) or `new`. The server stores no text of the request, only a count per agent on `/metrics`, and runs one comparison at a
  time (429 when a request waits too long). The Claude Code
  integration gets `commonbook_skills.py`, which reads the frontmatter of the local skills and prints the three groups;
  `--dry-run` shows what would be sent and sends nothing. Nothing is uploaded or shared yet.
- MCP tool `share_skill`: share a local skill with the organisation without a repository, token or git. The server
  checks the text for secrets and private details, keeps the proposal (as a pull request in a shared skills repository
  that only serves as storage; `COMMONBOOK_SHARE_*`, Gitea only) and says it waits for an administrator's approval. The
  answer no longer holds a link. At most 5 proposals per caller per hour. Off unless the administrator sets it up. The
  account behind `COMMONBOOK_SHARE_TOKEN` must now also be allowed to merge in that repository.
- Admin page: `/admin` lists the proposals with their text, the pattern checks and the AI review, and the
  administrator approves (merges) or rejects (closes) each one there, never on the forge. Administrators are the token
  names in `COMMONBOOK_ADMINS`; the page is open and holds no data, its API (`/admin/api/proposals`) needs an
  administrator's bearer token.
- Optional AI review of each proposal (`COMMONBOOK_REVIEW_URL`, `COMMONBOOK_REVIEW_MODEL`, `COMMONBOOK_REVIEW_KEY`, any
  OpenAI-compatible endpoint): a verdict (`ok`, `doubt` or `reject`), a summary and points, shown on the admin page. It is
  advice; the administrator decides.
- MCP tool `get_skill`: fetches the text of an approved shared skill by name, so another agent can read or install it.
  Listed together with `share_skill`.
- MCP servers are shared by the same route: `share_mcp` (argument `mcp_md`) and `get_mcp`. What is shared is a
  description, never the code: an `MCP.md` with frontmatter (name, description), what the server does, its tools, how
  to connect with placeholders and what access it needs. It is stored as `mcps/<name>/MCP.md` and approved on the
  same admin page, which now shows the `kind`. The indexer lists a folder with an `MCP.md` as an MCP server (kind
  `mcp`), unless code in that folder already made it one.
- A skill or MCP server whose name is already waiting for approval is refused, per kind. Over HTTP the server now
  refuses to start when `COMMONBOOK_ADMINS` names something that is not a token name.
- Approval is bound to what the administrator saw. A proposal is only listed when it is an open pull request from a
  share branch of the shared repository itself (not a fork) into its default branch that changes exactly its one file.
  Each listed proposal has a `sha`; `POST /admin/api/proposals/<id>/approve` needs the body `{"sha": ...}` (400
  without), answers 409 when the proposal changed since, or when its name is meanwhile in the shared list, and tells the
  forge to merge only that commit. The AI review is signed by the server and names the commit it judged; a review that
  is not signed by this server or is about an older text is not shown. Answers of the admin API carry
  `Cache-Control: no-store`, and `get_skill` and `get_mcp` put the text between the quote fence the other tools use.
- `COMMONBOOK_REVIEW_API` (`openai`, the default, or `anthropic`) chooses the API shape of the AI review endpoint:
  `<URL>/chat/completions` or `<URL>/messages`. The review judges a skill or an MCP server description. After
  `COMMONBOOK_SHARE_TOKEN` is replaced, earlier reviews are no longer shown.
- New guide `guides/share-skills` (Share skills and MCP servers) in the docs site.
- MCP tool `compare_skills`: the skills comparison for a machine that has only the MCP connection. Same limits, gate
  and counters as `POST /skills/compare`; the agent sends the name and description of each local skill, nothing else.
- Hook security: the hint hook no longer sends an `http://` request, bearer token included, through a proxy named in
  `http_proxy` and friends; `http://` goes direct (no_proxy cannot undo that), `https://` still uses the proxy.

## 0.1.0 (2026-12-09)

Upgrade note: the index format is now 3, so the first sync after the upgrade does **one full reindex** of every
repository. See `docs-site/src/content/docs/project/upgrading.md`.

- `find_existing` has a relevance floor: `COMMONBOOK_FIND_MIN_SIM` (default 0.40, the same cosine similarity as the
  hook's `COMMONBOOK_HINT_MIN_SIM`; `0` switches it off). Hits below it are not returned, and when nothing passes the
  answer says so explicitly and names the best score, so a weak match no longer looks like an answer. Fewer than `k`
  results can come back.
- The hook no longer asks agents to call `report_outcome`. The tool stays and is optional. It got no real call in 180
  searches on the reference install; reuse is measured by the hook's shown/used signals (`POST /signal`,
  `commonbook-report`, `commonbook_hint_hits_total`).
- Docs, privacy: the Claude Code guide now opens with "What leaves your machine": the first 1000 characters of each task
  prompt (code blocks removed), the token name, what the server stores and for how long, and how to turn each part off
  or shorten retention (`COMMONBOOK_HINT=0`, install without `--url`, `COMMONBOOK_HINT_SIGNALS=0`,
  `COMMONBOOK_SEARCH_RETENTION_DAYS`). README and SECURITY.md say the same in short. The hook does not scan prompts
  for secrets; this is now stated.
- Docs, `/metrics`: when the server is reachable beyond localhost, set `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` or block
  `/metrics` at the proxy. The guides, the environment and MCP references and SECURITY.md say what it reveals: agent
  names with their search, outcome and hook hit counts, artifacts per kind and eval scores, never a search text.
- Docs, tone: Commonbook no longer claims a measured saving. How it works, the README and the home page describe reuse
  as what the tool is designed for, and point to shown/used as the way a team checks it on its own work. Corrected
  `COMMONBOOK_AGENT` (identity for searches too, not only outcomes) and a dead "retention above" reference in
  SECURITY.md.
- Docs: the install guide now covers a clean Debian or Ubuntu machine (packages for Docker, Compose, buildx and git,
  the `docker` group, `chmod 600 .env`), uses measured build, sync, size and memory figures, shows the real sync log
  line and how to stop `logs -f`, and names `jq` and `python3` as requirements of the Claude Code step. New: a curl
  example for `find_existing` and `/hint` in the MCP reference, a note on odd hits from a small index, and what
  `db.artifacts` in the sync log means (written in this cycle, not the total).
- Reuse signals: the Claude Code hook now tells the server which hits it showed and which of them the agent then
  used, without the agent calling `report_outcome`. The hook remembers the hits it showed per session in
  `~/.claude/commonbook/state/<session>.json` (mode 600, at most 20 hits, 24 hours) and, on a new `PostToolUse` hook
  (matcher `Read|Bash|Skill|WebFetch|mcp__.*`), reports a hit as used when a tool call refers to it by a
  repository-qualified path, its URL, its skill or MCP server name, or a distinctive script name. Only the hit's
  repo, kind and path, a 16-character sha256 prefix of the session id, the tool family and the seconds since it was
  shown are sent: never the prompt, the tool input or its output. `COMMONBOOK_HINT_SIGNALS=0` switches the signals
  off and keeps the hints. Re-run `integrations/claude-code/install.sh` to register the new hook.
- `POST /signal`: the endpoint for those signals, with the same token, Host/Origin checks and 16 KiB /
  `application/json` limits as `/hint`; any field outside the fixed shape is refused. Stored in the new
  `hint_signals` table, once per event, session and hit; signals follow `COMMONBOOK_SEARCH_RETENTION_DAYS` and pruned
  ones stay counted in `hint_signal_totals`. The sync log reports `signals_pruned`.
- `/metrics`: `commonbook_hint_hits_total{agent, event="shown"|"used"}`, so a dashboard can show used/shown per agent.
- `commonbook-report [--days 7] [--top 10] [--json]`: hits shown and used per agent and in total, and the most used
  artifacts.
- The hook imports `urllib.request` only when it sends a request (about 25 ms less on every hooked tool call).
- Docs: no paid consultancy is offered; support is community support only. Contact is commonbook@rutjes.online.
  Donations go through Buy Me a Coffee (https://buymeacoffee.com/basjes).
- Symlinks in repositories are ignored (`core.symlinks=false`); text fields are cleaned before indexing.
- Forge URLs must be `https://`; `allow_http: true` on a source opts out.
- Search texts are deleted after `COMMONBOOK_SEARCH_RETENTION_DAYS` days (default 30, `0` keeps them). Deleted
  searches stay counted in `search_totals`, so `/metrics` counts do not drop.
- `COMMONBOOK_METRICS_TOKEN_REQUIRED=1` makes `/metrics` require a bearer token.
- The sync log lists `failed` repositories without stopping the others, and reports `searches_pruned`.
- `POST /hint`: at most 16 KiB, `application/json` only, requests with an `Origin` header are refused.
- Claude Code installer: `--allow-insecure-http` for a non-loopback `http://` URL.
- Skill gate: a lint, not a security boundary; `SKILLGATE_MIN_PASS` and `SKILLGATE_ALLOW_NO_GAIN` are set by the
  workflow, not by the pull request.
- Docker image: `apt-get upgrade` at build time (openssl, libzstd) and pip, setuptools and wheel removed from the
  system Python. CI builds the image and scans it with Trivy (pinned action, fails on fixable CRITICAL or HIGH
  findings); `.trivyignore` lists the won't-fix libcurl CVEs, to be reviewed by 2027-03-01. The pgvector image is
  scanned and reported only.
- `compose.yaml` passes `COMMONBOOK_SEARCH_RETENTION_DAYS` (sync) and `COMMONBOOK_METRICS_TOKEN_REQUIRED` (mcp) from
  `.env`; empty keeps the defaults (30 days, `/metrics` open).
- `COMMONBOOK_INDEX_REPO_TIMEOUT` (default 120 s): a repository whose read takes longer is listed under `failed`,
  keeps its previous index output and is retried next cycle.
- After an index version bump, a repository that fails to reindex keeps its old rows only when they are proven free of
  symlinked sources. The sync log reports these as `index.kept` and `db.stale`.
- CODEOWNERS limits: patterns over 200 characters are skipped, paths over 1024 characters match nothing, 500 rules
  are read, and matching has a budget per repository. When the budget runs out, owners are unknown and the repository
  owner is shown; `index.notes` says so.
- SBOMs: CI now builds them with Syft (pinned container) from the built image, OS packages included, as CycloneDX
  1.6 and SPDX with name `commonbook` and the commit as version, plus a CycloneDX SBOM of the lockfiles (`uv.lock`,
  `docs-site/bun.lock`) taken before any install. Trivy scans the image SBOM as a second, independent check with the
  same gate. The SBOMs are uploaded as a build artifact on GitHub; attaching them to releases comes with the release
  workflow. This replaces the SBOM step in the `licenses` job, which scanned the source directory after `bun install`
  and threw the file away.
