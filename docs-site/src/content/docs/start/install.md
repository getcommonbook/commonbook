---
title: Install
description: Run Commonbook with Docker Compose and index your first repositories.
---
This page takes you from an empty machine to a working index. Plan about 30 minutes, most of it waiting for the
first build and the first sync.

## What you need

- A Linux machine (or VM) with **Docker** and the **Compose plugin**. It needs about **2 GB of free memory** and
  **5 GB of disk** (the image is about 1.6 GB, the embedding model about 250 MB).
- **Read-only tokens** for the forges you want to index:
  - GitHub: a fine-grained token with *Contents: read* on the repositories.
  - Gitea: a token with the scope `read:repository`.
- `git` and `openssl` to fetch the code and make a server token.

## 1. Get the code

```sh
git clone https://github.com/getcommonbook/commonbook.git
cd commonbook
git checkout <release-tag>      # the newest tag under Releases, e.g. v0.1.0
```

Run a release tag rather than `main`: `main` moves between releases and is not what the releases were checked
against. To update, fetch and check out the next tag, then run `docker compose up -d --build` again.

## 2. Set the secrets

```sh
cp .env.example .env
```

Open `.env` and fill in:

| Variable | What to put there |
|---|---|
| `POSTGRES_PASSWORD` | any long random string (`openssl rand -hex 24`); only the containers use it. It starts empty in `.env.example` on purpose: the stack refuses to start until you set it |
| `COMMONBOOK_MCP_TOKEN` | the token your agents send; make one with `openssl rand -hex 32` |
| `GITHUB_TOKEN` | your GitHub token, if you index GitHub |
| `GITEA_TOKEN` | your Gitea token, if you index Gitea |

`.env` holds secrets: never commit it.

## 3. Say what to index

```sh
cp repos.example.yaml repos.yaml
```

Edit `repos.yaml`. A minimal file for one GitHub organisation:

```yaml
sources:
  - type: github
    org: your-org
    include: ["*"]          # fine for your own organisation; for others, list the repositories you trust
```

See [Configure](../../guides/configure/) for Gitea, filters and more sources. Create `repos.yaml` before you start the
stack: if it is missing, Docker creates a directory with that name instead.

## 4. Start it

```sh
docker compose up -d --build
```

This builds the image and starts three containers: `postgres`, `sync` and `mcp`. Only the MCP server is published,
and only on `127.0.0.1:8080`.

## 5. Check that it works

Follow the sync until the first cycle is done:

```sh
docker compose logs -f sync
```

The first cycle downloads the embedding model and clones your repositories, so it takes a few minutes. You are done
when a line like this appears:

```json
{"event": "cycle", "ok": true, ...}
```

Then check that the server is up and has an index:

```sh
curl -s http://127.0.0.1:8080/healthz              # ok
curl -s http://127.0.0.1:8080/metrics | grep commonbook_artifacts   # counts per kind
```

Next: [your first search](../first-search/).

:::note
To reach the server from other machines, put a reverse proxy with TLS in front of it. See
[Running it for a team](../../guides/production/).
:::
