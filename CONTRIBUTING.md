# Contributing

Thanks for helping. This is a hobby project: replies can take a while.

1. Open an issue first for anything bigger than a typo, so we can agree on the approach.
2. Fork, branch, and open a pull request. Keep it small and focused.
3. Use [uv](https://docs.astral.sh/uv/) (not pip): `uv sync --extra server`, then `uv run pytest` before you push.
   The store tests run when `COMMONBOOK_TEST_DSN` points at a throwaway Postgres with pgvector. CI also runs a
   license scan: permissive licenses (MIT, Apache-2.0, BSD, ISC, PostgreSQL, PSF, MPL-2.0) plus LGPL-3.0 for
   libraries used unmodified. No `ee/` or `enterprise/` code. A change to the admin page also runs its behaviour
   tests in jsdom with [bun](https://bun.sh) (no npm):
   `uv run python -m commonbook.mcp.admin_page > tests/js/admin.html`, then `bun install` and `bun test` in
   `tests/js`.
4. Sign the [Contributor License Agreement](CLA.md). The CLA Assistant bot comments on your first PR with a link.
   You keep your copyright; the CLA lets the maintainer distribute your contribution under the
   project license and, if ever needed, under other terms.

Follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems go through [SECURITY.md](SECURITY.md).
