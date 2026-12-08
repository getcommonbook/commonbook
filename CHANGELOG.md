# Changelog

## Unreleased: security release

Upgrade note: the index format is now 3, so the first sync after the upgrade does **one full reindex** of every
repository. See `docs-site/src/content/docs/project/upgrading.md`.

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
