# Portal starter pack

Neutral starting content for the Commonbook portal, so a new installation shows a filled portal on day one. Copy
this folder into a git repository your organisation owns, change the texts, and point Commonbook at it. See the guide
"The portal" in the documentation for the settings.

```text
index.md              the welcome text on the front page
onboarding/*.md       "Help, I am new": one step per file (title, order)
guidelines/*.md       one guideline per file (title, order); the file name is the guideline's id
faq/*.md              one question per file (question, order); the text is the answer
news/*.md             hand-written posts (title, date: YYYY-MM-DD)
connect/*.md          one assistant per file (title, order); {{mcp_url}} and {{public_url}} are filled in
```

File names are lower case letters, digits and dashes, ending in `.md`. This README is not shown in the portal.

Changing the text of a guideline (its title or body) gives it a new version: everyone who confirmed the old version
is asked to confirm again. Changing only `order` does not.

Raw HTML in these files is shown as text, images are shown as their description, and links work only for `https:`,
`http:`, `mailto:` and links within the portal.
