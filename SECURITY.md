# Security Policy

Commonbook is a hobby project maintained on a best-effort basis. There is no SLA.

## Reporting a vulnerability

Please **do not open a public issue** for security problems.

Report privately via **GitHub's "Report a vulnerability" button** under the Security tab. If that is not available to
you, email **commonbook@rutjes.online**. Include:

- what is affected (version, component),
- steps to reproduce or a proof of concept,
- the impact as you see it.

## What to expect

- **Acknowledgement:** I aim for about 7 days, but this is a best-effort project run in spare time. Weeks without
  activity can happen. If you hear nothing after two weeks, write again through the other channel.
- **Assessment and fix:** best effort. Complex issues can take weeks. I will tell you if I cannot fix something.
- **Disclosure:** coordinated. Please give me up to 90 days before publishing details. Reporters are credited unless they prefer not.

## Supported versions

Only the latest release receives fixes.

## Scope

Vulnerabilities in Commonbook itself. Issues in third-party dependencies are best reported upstream. There is no bug bounty.

## Known limitations in v0.1

- **Static bearer tokens, no rate limiting.** Use long random tokens (`openssl rand -hex 32`); the server refuses
  shorter ones. Put the MCP server behind a reverse proxy with TLS and, if it is reachable beyond one host, a firewall
  rule or rate limit. Revoking a token means removing it from the configuration and restarting the server.
- **Every token sees all indexed metadata.** There is no per-agent or per-team scoping. Any valid token can search
  everything the sync job indexed: names, summaries, paths and owners of the work in every repository you list. Index
  only what every holder of a token may know exists. Per-agent tokens give you attribution and revocation, not
  access control.
- **One database role.** The sync job and the MCP server share one Postgres role. The MCP server only needs to read
  artifacts and insert outcome events; a separate least-privilege role is planned.
- **Indexed text is untrusted and can attempt prompt injection.** Names, summaries and paths come from your
  repositories. The MCP server marks its results as data, not instructions, and returns short quoted summaries instead
  of whole files, which reduces the risk. It does not remove it: an agent can still be influenced by text it reads,
  so agents should treat results as data too.
- **Anyone who can push to an indexed repository can put text in front of your agents.** A description in a
  `SKILL.md`, a README or a script header ends up in search results. Index repositories and organisations you trust,
  and list them with `include` instead of `"*"` when the organisation has many contributors or you do not control it.
- **The skill gate is a lint, not a security boundary.** `skill-gate` checks that a skill is findable and well formed.
  It does not stop a determined author, and it does not scan skills for malicious content.

## Image scanning in CI

Every push builds the Docker image and scans it with Trivy (`image-scan` in `.github/workflows/ci.yml`). The job
fails on a fixable CRITICAL or HIGH finding (`ignore-unfixed`). Findings Debian marks as won't-fix are listed with a
reason in `.trivyignore` and reviewed by 2027-03-01. The pgvector image is scanned too, but only reported: its
findings come from upstream. The image build runs `apt-get upgrade` and removes pip, setuptools and wheel from the
system Python; the app runs from its own virtual environment.

## SBOMs

The `image-scan` job also writes a software bill of materials with Syft (a pinned container): one from the built image
(Debian packages, Python packages and Rust crates, as CycloneDX 1.6 and SPDX) and one from the lockfiles only
(`uv.lock`, `docs-site/bun.lock`), taken before any install step. Both are named `commonbook` and carry the commit as
version. Trivy scans the image SBOM again as a second check, with the same gate and `.trivyignore`. On GitHub the files
are kept as the `sbom` build artifact; on Gitea the job log lists the component counts. Attaching the SBOMs to releases
and to the published image is planned with the release workflow.
