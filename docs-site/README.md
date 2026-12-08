# Commonbook documentation site

Astro Starlight, with Pagefind search built in (it runs in the browser, no server). Pages are in
`src/content/docs/`; the brand colours and fonts are in `src/styles/brand.css` (from `BRAND.md`), with the fonts
self-hosted, so the site loads nothing from third parties.

```sh
bun install
bun run dev                         # http://localhost:4321/commonbook/
DOCS_BASE=/ bun run build           # a build served from the root, for a preview
```

`DOCS_SITE` and `DOCS_BASE` set where the site is served (default `https://getcommonbook.github.io` and
`/commonbook`). Contact and donation details live in `src/site/contact.json`; a release build (`DOCS_RELEASE=1`, as
the GitHub Pages job runs it) fails while they are still `{{placeholders}}`.

Links between pages are relative (`../configure/`), so they work under any base path; CI checks that they resolve.
