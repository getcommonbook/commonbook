---
title: The portal
description: A web portal for the people of your organisation, served by Commonbook and generated from git. Onboarding, how to connect, guidelines to confirm, questions, news, and search through the skills and MCP servers.
---
The portal is a set of web pages for the people of your organisation, not for their agents. Commonbook serves it
under `/portal`. It is optional and off unless you set it up.

| Page | What it shows | Where it comes from |
|---|---|---|
| Home (`/portal`) | a welcome line with a search field, four doors (I am new here, What am I allowed to do, connect my assistant, find a skill or MCP server), your first week, what you still have to confirm, and the latest news | `index.md` in the content, and the index |
| Start here (`/portal/start`) | the first steps, one at a time, each with "Done when" | `onboarding/` |
| Connect (`/portal/connect`) | per assistant the commands to set it up, with this server's address and copy buttons | `connect/` |
| Guidelines (`/portal/guidelines`) | the guidelines, and for each one whether you confirmed its current version; your own record, to print | `guidelines/`, and the database |
| Questions (`/portal/faq`) | the questions and answers, with a filter and a link to each question | `faq/` |
| News (`/portal/news`) | new and updated skills and MCP servers from the index, and hand-written posts | the index, and `news/` |
| Skills and MCP servers (`/portal/catalog`) | search and browse through everything indexed; per item its owners, its link, and for a shared skill or MCP server its text | the index, and the [shared repository](../share-skills/) |
| Administration (`/portal/admin`) | for administrators: the confirmations, the admin page (when skill sharing is on), and which content the portal shows | the database |
| Confirmations (`/portal/admin/confirmations`) | per guideline how many people confirmed its current version, who has not yet, and every confirmation | the database |

The portal is generated from git. There is no editor, no upload and no page builder: to change a page, change a file
in the content repository. Text from a repository is shown as text: it can never run in a reader's browser (see
[Safe by construction](#safe-by-construction)).

## The content

The content is a folder of Markdown files with frontmatter, in a git repository your organisation owns. Commonbook
ships a starter pack in `integrations/portal-starter/`, with neutral texts that work on day one:

```text
index.md              the front page: its title and one short paragraph under it
onboarding/*.md       "Start here": one step per file (title, order, done, check)
guidelines/*.md       one guideline per file (title, order, summary, updated, change); the file name is its id
faq/*.md              one question per file (question, order, topic); the text is the answer
news/*.md             hand-written posts (title, date: YYYY-MM-DD)
connect/*.md          one assistant per file (title, order)
```

A file looks like this:

```markdown
---
title: Working with AI assistants
order: 1
---
## Allowed

- Use the assistants the organisation provides for your work.
```

- **File names** are lower case letters, digits and dashes, ending in `.md`, at most 64 characters before `.md`.
  Other files in these folders, subfolders and symbolic links are left out, and so is a file over 64 KiB. At most 200
  files per folder are read. `/portal/admin` lists each file that is left out, with the reason, and the server log has
  the same. Names that start with a dot, such as `.gitkeep`, are not mentioned.
- **`title`** (`question` in `faq/`) is the heading. Without one the first `# ` heading of the text is used, and
  without that the file name.
- **`order`** sorts the files of a folder, lowest first, then by file name; a file without it counts as 1000.
- **`date`** is required in `news/`, as `YYYY-MM-DD`. Posts are shown newest first.
- **`summary`** (guidelines): one line under the guideline's title in the list.
- **`updated`** (guidelines): the day of this version, as `YYYY-MM-DD`; the page says "Version of 18 December
  2026" and the confirm box "You are confirming the version of ...". Without it the page shows the version code; administrators see the code under each guideline on the confirmations page.
- **`change`** (guidelines): one sentence on what changed, shown to people who confirmed an older version. Without
  it they read that the author did not describe the change.
- **`done`** (onboarding): the sentence after "Done when:" on the step.
- **`check: guidelines`** (onboarding): the portal marks this step done by itself once the person confirmed every
  guideline. Every other step a person ticks themselves; the ticks are kept in their own browser only
  (`localStorage`), and the server never sees them.
- **`topic`** (faq): with more than eight questions, the page starts with a list of them, grouped by topic.
- **`lang`** (any file): a language tag such as `nl` or `pt-BR` when the text is not in English; the page marks the
  text with it, so a screen reader reads it in that language. Anything that is not a language tag is ignored.

`summary`, `updated`, `change`, `done`, `check`, `topic` and `lang` are not part of a guideline's version: fixing
them asks nobody to confirm again.
- In `connect/` and `index.md`, `{{mcp_url}}` becomes the server's MCP address (`<COMMONBOOK_PUBLIC_URL>/mcp`) and
  `{{public_url}}` the public URL. The commands on the page never hold a token: each person asks for their own.

To start, copy `integrations/portal-starter/` into a new repository, change the texts (the frontmatter comments that
start with `# Adapt:` point at what to change), and point Commonbook at it.

Two starter texts tell people what the optional Claude Code hook sends and what the server keeps:
`faq/what-does-the-portal-store.md` and, before the install command, `connect/claude-code.md`. They say that the start of
each task prompt is kept for 30 days and that secrets are not filtered out. They also say that the hook reports which
suggested items it showed and which were used, also kept for 30 days, and that the weekly comparison of skills sends their
names, folder names and descriptions, which are not stored. Change the 30 days when you set
`COMMONBOOK_SEARCH_RETENTION_DAYS` to something else. The full list is under
[What leaves your machine](../claude-code/#what-leaves-your-machine). A portal that already has its own copy of these files
does not get the new texts by itself: copy them over.

### Where Commonbook reads it

Choose one:

- **A Gitea repository** (`COMMONBOOK_PORTAL_URL`, `COMMONBOOK_PORTAL_REPO`, `COMMONBOOK_PORTAL_TOKEN`). Commonbook
  reads the default branch through the forge's API, at one commit: every page shows the same version. It checks the
  branch at most once per `COMMONBOOK_PORTAL_CACHE_SECONDS` (default 300) and reads the files again only when the
  commit moved. Give it a token of an account that can read this one repository and nothing else.
- **A folder** (`COMMONBOOK_PORTAL_DIR`). Commonbook reads the files from disk, again at most once per
  `COMMONBOOK_PORTAL_CACHE_SECONDS`. Use it for the starter pack (the container image holds it at
  `/app/portal-starter`), or for a checkout of a repository on any forge that you keep up to date yourself, mounted
  read-only into the `mcp` container.

When the content cannot be read, the portal keeps showing the last version it read. Before the first successful
read, the content pages answer that the portal's content could not be read; search and browse still work.

Why not the index? The indexer keeps a short summary and at most 8000 characters of text per item and leaves the
frontmatter out, which is not enough to show a guideline and know its exact version. Reading through the forge also
means a changed guideline shows within minutes, without waiting for the next sync.

## Setup

| Variable | Default | Meaning |
|---|---|---|
| `COMMONBOOK_PORTAL_DIR` | unset | the content as a folder |
| `COMMONBOOK_PORTAL_URL` | unset | or as a Gitea repository: the base URL of the Gitea server |
| `COMMONBOOK_PORTAL_REPO` | unset | `owner/name` of the content repository |
| `COMMONBOOK_PORTAL_TOKEN` | unset | a token that can read that repository |
| `COMMONBOOK_PORTAL_ACCESS` | `signed-in` | `signed-in`: only people who signed in with your identity provider; `network`: anyone who can reach the server |
| `COMMONBOOK_PORTAL_MEMBER_GROUPS` | unset | comma separated group names; when set, only members of these groups (and administrators) get in |
| `COMMONBOOK_PORTAL_CACHE_SECONDS` | `300` | how often the content is checked for changes, from `10` to `86400` |
| `COMMONBOOK_PORTAL_ALLOW_HTTP` | unset | `true` allows plain `http` for the Gitea URL and the public URL, for a local test only |
| `COMMONBOOK_PUBLIC_URL` | unset | the URL browsers use to reach Commonbook, without a path. Required for the portal |

Set `COMMONBOOK_PORTAL_DIR` or the three Gitea variables, not both. The portal is on when one of them is set, and only
with `--transport http`. A setup that is not complete or not valid stops the server at start, with a message that
says which variable is wrong. `COMMONBOOK_PORTAL_ACCESS=signed-in`, the default, needs
[sign-in with your identity provider](../share-skills/#sign-in-with-your-identity-provider): the `COMMONBOOK_OIDC_*`
variables, including at least one administrator list (`COMMONBOOK_OIDC_ADMIN_GROUPS` or
`COMMONBOOK_OIDC_ADMIN_EMAILS`). The portal can use that sign-in without skill sharing being set up.

As with the other variables, add the ones you use to the `mcp` service's `environment:` in `compose.yaml`. For the
starter pack:

```yaml
COMMONBOOK_PORTAL_DIR: /app/portal-starter
COMMONBOOK_PUBLIC_URL: ${COMMONBOOK_PUBLIC_URL}
```

## Who sees what

| | Reading pages and search | Confirming a guideline | Administration and confirmations pages | Confirmations export (`.json`, `.csv`) |
|---|---|---|---|---|
| Not signed in, `signed-in` access | no: to the sign-in, and back to that page after it | no | no | no |
| Not signed in, `network` access | yes | no | no | no |
| Signed in (member) | yes | yes | no | no |
| Signed in administrator | yes | yes | yes | yes |
| Administrator token (`COMMONBOOK_ADMINS`) | no | no | no | yes, with `Authorization: Bearer` |
| Any other token | no | no | no | no |

:::caution[`network` access shows everything to everyone on the network]
With `COMMONBOOK_PORTAL_ACCESS=network`, anyone who can reach the server reads the whole index without signing in:
every indexed item, with its summary, owners, repository, path and link, the full shared texts of the
[shared repository](../share-skills/), the news and all the portal's content. Use it only on a network where everyone
may see all of that, and keep the server off the internet. Signed-in access is the default for that reason.
:::

The server checks this on every request; the pages hide nothing that the server would allow.

**Signing in.** A browser that opens a portal page without a session, with `signed-in` access, is sent to
`/portal/login` (303) and, after signing in, back to that page. The page travels in the signed pre-login cookie and
only a portal page can be named (the pages in the table above, with their query); anything else returns to the front
page, so the sign-in cannot send anyone to another site. A request that sends a token, asks for JSON
(`Accept: application/json`) or is not a `GET` keeps the 401. A page address with a slash after it (`/portal/`) goes
to the page without it (308).

`/portal/login` sends the browser to your identity provider, through the same client and redirect URI
as the admin page (`<COMMONBOOK_PUBLIC_URL>/admin/callback`): you register nothing new. Coming back, a person in an
administrator (by group, e-mail address or the administrator role on the admin page) gets the administrator's
session; anyone else the provider signs in becomes a **member**. With `COMMONBOOK_PORTAL_MEMBER_GROUPS` set, only a
member of one of those groups does, or a person an administrator gave the **member** role on the admin page
([People and roles](../share-skills/#people-and-roles), shown there when the portal is on; a person must sign in once
before they can get a role). Everyone else gets a page that says they may not use the portal, and no session. Every
sign-in, admitted or not, is recorded once per person in the `people` table, as for the admin page.

Without `COMMONBOOK_PORTAL_MEMBER_GROUPS`, **everyone your provider can sign in** to this client gets in. That is
right when the client is only offered to your own people; when your provider serves other organisations or guests
too, set the groups, or limit the client at the provider.

**The member session** is a separate cookie, `__Host-commonbook-member`: signed with its own key (derived from the
client secret, like the admin session), `HttpOnly`, `Secure`, `SameSite=Lax`, and as long as
`COMMONBOOK_OIDC_SESSION_SECONDS`. It is never accepted where an administrator is needed: a member cannot reach the
admin page's API, whatever they send. It is `Lax` so a link to the portal from mail or chat opens it signed in.
Administrators who sign in through the portal get both cookies. The administrator's cookie is `Strict`, so the browser
leaves it off when a link on another site opens `/portal/admin`. That page then says it is only for administrators, with
the button **Open this page again**, which does send the cookie. Signing out, here or on `/admin`, clears both.

**Each request checks the member session** against the same copy of the database that checks an administrator's
role (read again when it is older than 5 seconds; another server process sees a change within that time, the one that
made it at once). A member session ends when:

- the person is removed on the admin page;
- they got in by the member role, and it is taken away;
- they got in as an administrator by the administrator role, and it is taken away (and they are not a member
  otherwise);
- the server now has member groups and they got in without them, or the other way round.

When the database cannot be read for 30 seconds, nobody can check a member session. The portal then answers with a page
that says it is unavailable (503), until the database is back: see
[When the database is down](../production/#when-the-database-is-down).
**Group membership is only known at sign-in**: someone taken out of a member group (or out of an administrator group,
for an administrator's member cookie) keeps reading the portal until the cookie expires, at most
`COMMONBOOK_OIDC_SESSION_SECONDS` (8 hours by default), as an administrator by group keeps the admin page. Keep that
lifetime short, or take the person out of the client at your provider and remove them here.

**Changes need the page's origin.** Confirming a guideline and signing out are plain HTML forms that `POST` to the
portal, so they work without JavaScript. Each request must carry exactly one `Origin` header equal to
`COMMONBOOK_PUBLIC_URL`, and a body that is a form (`application/x-www-form-urlencoded`) or JSON; when the browser
sends `Sec-Fetch-Site`, it must say `same-origin`. A form on another site carries that site's origin (or `null`), so
it is refused whatever `SameSite` does. The pages send `Referrer-Policy: same-origin` for this: with `no-referrer` a
browser sends `Origin: null` even on a form of the page's own site (the Fetch standard, "serializing a request
origin"). Other sites still get no referrer. A confirm answers with the guideline's page (303), which then shows
**Confirmed** and the next guideline to read; signing out answers with `/portal/signed-out`. When the session ended
before the form was sent, the browser goes to the sign-in and back to the page the form was on.

## Guidelines and confirmations

Each guideline has a version: the SHA-256 of its title and text. On its page a signed-in person reads it and chooses
**I have read this version and I will follow it** at the end of the text. The page then opens with **Confirmed**
and a link to the next guideline still to confirm, and says "You confirmed this version on ...". The navigation shows
how many guidelines the person still has to confirm.

When the title or the text of a guideline changes, its version changes, and the guidelines page shows **Changed
since you confirmed** until the person confirms the new version. Changing only `order`, the frontmatter comments, or
blank lines at the start or end does not change the version. A confirmation sent for a version that is no longer the
current one is refused.

A confirmation is evidence that a person said they read that version. It is not proof that they understood it. The
page shows a guideline's version as the first 12 characters of the hash; the export has the full hash, so you can
check it against the file in git at any commit.

An administrator sees on `/portal/admin/confirmations`, per guideline, how many people confirmed its current
version, how many confirmed only an older one, and how many people who signed in have not confirmed the current
version. **Not confirmed yet** opens the list of those people (name, e-mail address, subject, last sign-in), to
download as CSV. Below that are all confirmations, newest first (at most 10000), also per guideline. "Who has not
confirmed" counts the people in the `people` table who signed in through this server's identity provider; someone who
never signed in is not in it.

The confirmations download as JSON from `/portal/admin/confirmations.json` and as CSV from
`/portal/admin/confirmations.csv` (add `?missing=<guideline id>` for who has not confirmed it), also with an
administrator's token, for example:

```sh
curl -H "Authorization: Bearer $TOKEN" https://commonbook.example/portal/admin/confirmations.json
```

In the CSV, a cell that starts with `=`, `+`, `-`, `@`, a tab, a carriage return, a line feed or a full-width
`＝` `＋` `－` `＠` (also after leading spaces) gets a `'` in front, so a spreadsheet shows a name such as
`=HYPERLINK(...)` as text instead of running it.

The [admin page](../share-skills/#guideline-confirmations) adds counts per guideline and version, and lists the
people who have not confirmed the current version (or any other group) on request, with a CSV export. Both pages count
with the same code (`src/commonbook/confirmations.py`), so their numbers are always the same: only people who signed
in at least once through this server's identity provider, from the newest 10000 confirmations (with a warning, and no
CSV, when there are more). With skill sharing on, this page and `/portal/admin` link to the admin page, and the admin
page keeps the portal's menu and light or dark choice.

## Search, browse and news

**Skills and MCP servers** uses the same hybrid search as the agents' `find_existing`, with a filter by kind and pages of
20 results, at most five pages for a search. Without a search text it lists everything indexed by name. The search
texts people type are not stored or logged by Commonbook, unlike the agents' searches. A reverse proxy in front of it does
log them unless you [tell it not to](#behind-a-reverse-proxy).

A search shows the items that reach the same floor as in `find_existing`
([`COMMONBOOK_FIND_MIN_SIM`](../../reference/environment/), read when the server starts), and the items whose name looks
like what was typed: "incidnet" still finds `incident-report`. An item that is there for its name only says "Did you mean
this?", never "Best match". When nothing is left, the page says so and offers the whole catalogue and help. With
`COMMONBOOK_FIND_MIN_SIM=0` there is no floor: every search then shows the closest items it has, however weak, the
first one as "Best match", and names are not compared.

A search can miss an item that is described in other words than you typed. Browsing without a search text leaves nothing
out for that reason: it lists every item by name, up to 500 pages of 20 (choose a kind to get further in a larger index).

At most 2 portal searches run at once; a
search that waits 5 seconds for its turn gets a page that says to try again (429). The bound is on the work rather
than per visitor, because behind a reverse proxy every visitor has the proxy's address; it keeps the agents' searches,
which use the same model, from waiting behind people's searches, also with `COMMONBOOK_PORTAL_ACCESS=network`.
Browsing without a search text is not bound: it does not use the model.

An item's page shows its name, kind, summary, owners, version, repository, path and a link to it on the forge. **How to
use it** gives one sentence to copy and give to a connected assistant when the item is a skill or an MCP server that
[`get_skill` or `get_mcp`](../../reference/mcp/) can fetch: it is in the [shared repository](../share-skills/), in the place
where an approval puts it, and its text could be read. The sentence names the item and asks the assistant to show what it
does and to wait for a yes. For every other item, and without skill sharing, the page says that connected assistants find
the item when they search, and links to its repository.

For a skill or an MCP server in the shared repository, the page also shows the shared text, as Markdown and as
the exact text: the `SKILL.md` or `MCP.md` only. The other files of a shared skill are not shown on the page; an agent
fetches them with `get_skill`. The `server.json` of a shared MCP server is not shown either. The text is read from the forge once per name and indexed commit and kept for 5
minutes (a failed read for 30 seconds), at most 128 texts; one read runs at a time, and a page that waits more than
5 seconds for its turn shows the text as unavailable. The full text of other repositories is not shown: it stays on the forge, behind the forge's own
access rights.

**News** lists, for the last 30 days, the items that are new in the index or whose name,
summary, version, owners or text changed, together with the hand-written posts. The sync job records when it first
loads each item and when its content changes (the table `artifact_seen`). The first load into an empty index, at
installation or at the upgrade that adds this table, is not news: otherwise everything would be new at once. An item
that leaves the index leaves the news.

## What is stored

| What | Contents | How long |
|---|---|---|
| People (`people`, `person_roles`) | the same records as for the admin page: per person who signed in their issuer and subject (`sub`), name, e-mail address and whether it is verified, first and last sign-in, and their roles. See [People and roles](../share-skills/#people-and-roles) | until the person is removed |
| Guideline confirmations (`guideline_confirmations`) | the person (a row in `people`), the guideline's id (its file name), the version (hash) and the time | until the person is removed |
| First seen and changed (`artifact_seen`) | per indexed item its repository, kind, path, a hash of its content, and when it was first loaded and last changed. No personal data | kept, also after the item leaves the index |

The confirmations pages and their exports show each person's subject, current name and e-mail address from
`people`. The portal stores nothing else. The search texts people type are not stored, and the server log has no
search text, no cookie, and no subject next to a confirmation. It does log each sign-in and sign-out with the
subject, as for the admin page.

To delete what Commonbook holds about one person, remove them on the admin page (**Remove person** under People and
roles): their name, e-mail address, roles and guideline confirmations are deleted together. If they sign in again
they are a new record, and the guidelines page asks them to confirm again. Without the admin page, the same in the
database:

```sql
DELETE FROM people WHERE issuer = 'https://id.example' AND subject = 'the-subject';
```

for example with `docker compose exec postgres psql -U commonbook commonbook`. Backups of the `pgdata` volume still
hold the data until those backups expire.

## Safe by construction

Everything on these pages that comes from a repository, the forge or the identity provider is escaped. The Markdown
renderer is [markdown-it-py](https://github.com/executablebooks/markdown-it-py) with raw HTML off, and Commonbook
writes the HTML itself from a short list of allowed elements:

- raw HTML in a file is shown as text;
- an image is shown as its description ("[Image: ...]"), and as nothing when it has none: the portal loads nothing
  from elsewhere;
- a table or a code block scrolls sideways inside its own region, which a keyboard can reach;
- a link works only for `https:`, `http:`, `mailto:` and addresses within the site, and opens with
  `rel="nofollow noopener noreferrer"`; any other link is shown as its text;
- invisible and control characters are removed, and text over 100000 characters is cut;
- each text is formatted once, when the content is read, in a worker thread: a page request only puts the result on
  the page. A text over 32000 characters, and every text after 5 seconds of formatting in one refresh, is shown as
  plain text instead, with a note, and the log says which file (`portal: faq/x.md is shown as plain text: too long`).
  Some Markdown costs far more to parse than prose (60000 characters of `![` take over a second), so this keeps one
  file from slowing the server down.

Every page has a strict Content Security Policy: no script or style but the page's own, named by hash, nothing from
another origin, forms only to the portal itself (`form-action 'self'`), and no framing (`frame-ancestors 'none'`).
Pages also send `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin` and `Cache-Control: no-store`.
There is no JavaScript framework and no build step. Everything works without JavaScript; the one small script on each
page only adds what needs it: copy buttons, the choice of a light or dark theme (kept in the browser), the ticks on
the Start here steps (kept in the browser), opening a linked question, and printing your own confirmations.

## The design

The pages follow the Front door design: warm, plain and calm, in light and dark (the browser's setting, or the
reader's choice), from a 320 px phone to a wide screen. The shared design system is in `src/commonbook/ui/`: the
colour tokens with their contrast pairs, the stylesheet and the icons, as Python, for the portal and the admin page.
Every text of the portal's own pages is in `src/commonbook/portal/text.py`, ready for a translation. The pages are
checked by tests against an accessibility checklist (WCAG 2.2 AA): one `<h1>`, headings that skip no level, a skip
link, a label on every field, unique ids, captions on tables, dates as `<time>`, the contrast of every colour pair in
both themes, logical CSS properties only, and motion only when the reader allows it.

When the server listens on `127.0.0.1` (the default), the portal answers only requests for `127.0.0.1`, `localhost`
or the host of `COMMONBOOK_PUBLIC_URL`, against DNS rebinding.

## Behind a reverse proxy

Proxy `/portal` and everything under `/portal/` to port 8080, next to the paths in
[Running it for a team](../production/). With `signed-in` access also proxy `/admin/callback`, where the identity
provider sends the browser back. Pass the `Host` and `Origin` headers through unchanged, and set
`COMMONBOOK_PUBLIC_URL` to the URL browsers use. The portal is only at `/portal`; to open it at `/`, redirect `/` to
`/portal` in the proxy.

A proxy's own access log holds the query of each request, and so what people search for. Leave the query out for
`/portal`: see [Running it for a team](../production/).
