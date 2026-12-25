---
title: How it works
description: The three parts of Commonbook and what happens when an agent asks whether something already exists.
---
Every engineer now has several agents, and each one only sees what its own owner tried or built. Teams end up
building the same scripts, skills and tools again. Commonbook gives every agent one place to ask first:
*does this already exist here, and who owns it?*

## The three parts

1. **Sync** reads the repositories you list in `repos.yaml` on GitHub or Gitea, read-only. It takes the
   approved skills and MCP servers, and the kinds you switched on, and loads their descriptions and the start of their text into Postgres with pgvector. Every 15
   minutes it fetches again. It only re-reads a repository when its head commit or your choice of what to index changed.
2. **The MCP server** answers the agent. `find_existing` takes a sentence about what the agent is about to do and
   returns the closest existing work that is close enough to count, with owner, version and age. `report_outcome`
   can record what the agent then decided; it is optional.
3. **Claude Code integration**: a skill that tells the agent when to search, and a small hook that puts the closest
   hits into the agent's context on every task, so it sees them even when it forgets to ask.

The MCP server can do three more things when you set them up: agents can [share skills](../../guides/share-skills/) that
an administrator approves, people can use the [portal](../../guides/portal/) in their browser, and programs can read the
approved MCP servers from your own [MCP registry](../../guides/mcp-registry/).

## What it finds

By default Commonbook lists only the skills and MCP servers that an administrator
[approved](../../guides/share-skills/). With `index_found` it also lists what it finds in your repositories, per kind, and
no person checks that first. An item in which Commonbook finds a secret is left out. See [What the index takes](../../guides/configure/#what-the-index-takes).

It detects work from files that already exist:

| Kind | Detected from |
|---|---|
| `skill` | a folder with a `SKILL.md` (Claude Code and Agent Skills); name and description from its frontmatter |
| `mcp` | a `package.json` or `pyproject.toml` that depends on an MCP SDK, or a folder with an `MCP.md` that describes an MCP server without its code (see [Share skills and MCP servers](../../guides/share-skills/)). Code wins: a folder that the first rule already made an MCP server is not listed twice |
| `tool` | a script with a shebang that is executable, or in a folder such as `bin/`, `scripts/` or `tools/` |
| `doc` | `README.md` files and Markdown under `docs/` |

A skill folder is one entry. Nothing in or below a folder with a `SKILL.md` becomes a `tool` or `doc` of its own: its
scripts, executables, documents and `README.md` files at any level are part of the skill. Two things inside it are
still entries of their own: a deeper folder with its own `SKILL.md` (another skill) and an MCP server (a
`package.json`, `pyproject.toml` or `MCP.md`). A `SKILL.md` at the top of a repository is the exception: there the
repository's scripts and documents keep their own entries, apart from the top `README.md`, which belongs to the skill.
Only skill folders below the top count as one entry.

Every file named `SKILL.md` makes its folder a skill, with or without frontmatter (without one, the skill is named
after its folder). So a template called `SKILL.md` in `docs/` turns `docs/` into one skill entry, and the documents
next to it are no longer listed on their own. Rename such a template, for example to `SKILL.template.md`. A symlink
named `SKILL.md` does not count, and neither does one in a folder the indexer does not read, such as `node_modules`,
`build`, `dist`, `vendor` or `venv`. Except for `node_modules`, those are fine as the name of a skill or MCP server
itself: `skills/build/SKILL.md` and `mcps/build/MCP.md` are found.

The owner comes from `CODEOWNERS` when the repository has one, otherwise from the repository owner.

### When an item last changed

Each hit says when the item itself changed, not when its repository did. For a folder, such as a skill, every file in it
counts. A change that came in through a merge counts from the day of the merge.

To know this, the sync job keeps the last 2000 commits of each default branch next to its working copy, without file
contents. That is a few MB per repository. An item gets no date when:

- its last change is older than those commits;
- the forge does not support partial clones. GitHub does, and Gitea does unless `DISABLE_PARTIAL_CLONE` is on. On another
  forge, items get a date from their first change after the first sync;
- the history could not be fetched, or took more than two minutes. The sync log says so under `index.notes`, and the next
  commit in that repository tries again.

## How a search works

The search combines meaning and words. Each description is embedded with a small multilingual model that runs on
the CPU, and is also indexed for keyword search (BM25). Both result lists are fused (reciprocal rank fusion), and a
very close match on meaning is kept near the top even when its words differ. Copies of the same work in several
repositories are grouped into one hit.

`find_existing` leaves out hits with a cosine similarity below 0.40 (`COMMONBOOK_FIND_MIN_SIM`). When nothing is left, it
says so and gives the best score it saw. The search in the [portal](../../guides/portal/) uses the same limit, and also shows
an item whose name looks like what you typed.

## Reuse, extend or build

After a search the agent has three honest options:

- **reuse** what exists, as it is;
- **extend** it, because it was close: the agent adds to it or asks the owner to;
- **build**, because nothing fitted.

Commonbook is designed to make the first two happen more often, by putting what exists in front of the agent before it
starts. It does not assume that this works for you: it measures it. The Claude Code hook counts every hit it shows
(`shown`) and every hit the agent then clearly uses (`used`), per agent. `commonbook-report` and `/metrics` give you the
numbers, so your team can see for itself whether agents reuse what they are shown (see
[Was the hit used?](../../guides/claude-code/#was-the-hit-used)). An agent can also say what it decided with the
optional `report_outcome`, with a reason for `built`.

## What it does not do

- It never blocks an agent. It gives advice at the right moment; the agent and you decide.
- It does not rank people. It does keep a log of searches, reuse signals, fetches, starts and any outcomes, per agent or team token,
  in your own Postgres (see [What is stored](../../guides/production/#what-is-stored)); there is no list of who built
  what twice. With the Claude Code hook on, the log includes the first 1000 characters of each task prompt: see
  [What leaves your machine](../../guides/claude-code/#what-leaves-your-machine).
- There is no telemetry: the image switches off the usage reporting of its libraries (`ORT_DISABLE_TELEMETRY`,
  `HF_HUB_DISABLE_TELEMETRY`). The server connects to your forges and, once, to Hugging Face for the embedding model. The
  AI review and sign-in, both off until you set them up, connect to the provider you choose: see
  [What leaves the server](../../guides/production/#what-leaves-the-server).
- Hits carry metadata and a short quoted summary, never the full text of a file, and they are marked as data. That
  reduces the risk that text in an indexed repository steers your agent, but it does not remove it: indexed text is
  untrusted, so index repositories you trust (see [Configure](../../guides/configure/#sources-reposyaml)).
