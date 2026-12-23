# Portal starter pack

Neutral starting content for the Commonbook portal, so a new installation shows a filled portal on day one. Copy
this folder into a git repository your organisation owns, change the texts, and point Commonbook at it. See the guide
"The portal" in the documentation for the settings.

```text
index.md              the front page: its title and one short paragraph under it
onboarding/*.md       "Start here": one step per file (title, order, done, check)
guidelines/*.md       one guideline per file (title, order, summary, updated, change); the file name is its id
faq/*.md              one question per file (question, order, topic); the text is the answer
news/*.md             hand-written posts (title, date: YYYY-MM-DD)
connect/*.md          one assistant per file (title, order); {{mcp_url}} and {{public_url}} are filled in
```

File names are lower case letters, digits and dashes, ending in `.md`. This README is not shown in the portal.

The optional fields:

- `done` (onboarding): one sentence after "Done when:", so a newcomer knows when a step is finished.
- `check: guidelines` (onboarding): the portal marks the step done by itself once the person confirmed every
  guideline. Other steps are ticked by the person, in their own browser only.
- `summary` (guidelines): one line under the guideline's title in the list.
- `updated` (guidelines): the day of this version, shown as "Version of 18 December 2026".
- `change` (guidelines): what changed in this version, shown to people who confirmed an older one.
- `topic` (faq): groups the questions in the list at the top of the page once there are more than eight.
- `lang` (any file): a language tag such as `nl` when the text is not in the portal's language.

Changing the text of a guideline (its title or body) gives it a new version: everyone who confirmed the old version
is asked to confirm again. Changing only `order`, `summary`, `updated` or `change` does not.

`faq/what-is-commonbook.md` says that everything listed was approved. Change that sentence when you use `index_found`.

`faq/what-does-the-portal-store.md` and `connect/claude-code.md` say what the Claude Code hook sends and that the server keeps
it for 30 days. Change that number when you set `COMMONBOOK_SEARCH_RETENTION_DAYS` to something else.

Raw HTML in these files is shown as text, images are shown as their description, and links work only for `https:`,
`http:`, `mailto:` and links within the portal.
