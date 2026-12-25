---
title: Install
description: Run Commonbook with Docker Compose and index your first repositories.
---
This page takes you from an empty machine to a working index. On a clean VM with a good connection, the first
build took under a minute and the first sync of two small repositories about 10 seconds. Plan 15 minutes for the
whole page. Install time grows with the number of repositories and the speed of your connection: a few dozen
repositories can take several minutes to clone and embed the first time.

## What you need

- A Linux machine (or VM) with **Docker**, the **Compose plugin** and **BuildKit (buildx)**. The build needs
  BuildKit: the Dockerfile uses `RUN --mount`, and without buildx the build fails. See
  [Install Docker](#install-docker) below.
- About **2 GB of free memory** and **3 GB of free disk**. Measured on a clean VM: the Commonbook image is about
  570 MB, the Postgres image about 460 MB and the embedding model about 240 MB. The three containers together used
  about 1.3 GB of memory after the first sync (the reference install in
  [Running it for a team](../../guides/production/#resources) uses about 1.5 GB with many more repositories).
- **Read-only tokens** for the forges you want to index:
  - GitHub: a fine-grained token with *Contents: read* on the repositories.
  - Gitea: a token with the scope `read:repository`.
- `git`, `openssl` and `curl` to fetch the code, make a server token and test the server.
- An account that can run `docker` (see below). Installing packages needs `sudo`.

## Install Docker

Skip this if `docker compose version` and `docker buildx version` both print a version.

On Debian and Ubuntu, this installs everything this page needs, including `git`. A Debian cloud image has no `git`
yet:

```sh
sudo apt update
sudo apt install docker.io docker-compose docker-buildx git openssl curl
```

On Debian 13 this gave Compose v2 as a Docker plugin, so the commands below (`docker compose ...`) work as written.
On other systems, or if you want a newer Docker, use Docker's own repository and install `docker-ce`,
`docker-compose-plugin` and `docker-buildx-plugin`: see
[Install Docker Engine](https://docs.docker.com/engine/install/).

Then let your user talk to Docker, and log in again so the new group applies:

```sh
sudo usermod -aG docker "$USER"
# log out and back in (or reconnect your SSH session), then check:
docker ps
```

Without the `docker` group, every `docker` command in this guide needs `sudo`.

## 1. Get the code

```sh
git clone https://github.com/getcommonbook/commonbook.git
cd commonbook
git checkout <release-tag>      # the newest tag under Releases, e.g. v0.8.1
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

`.env` holds secrets: never commit it, and make it readable by you only:

```sh
chmod 600 .env
```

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

Commonbook lists only the skills and MCP servers an administrator approved. The sync fails until you
[set up sharing](../../guides/share-skills/#setup-for-the-administrator) or say what else to index. Sharing needs a Gitea
server. If all your repositories are on GitHub, use `index_found`. For a first look, add this line at the top of `repos.yaml`:

```yaml
index_found: [skill, mcp]
```

This lists the skills and MCP servers in your repositories. For scripts and documents too, use `[skill, mcp, tool, doc]`.
[What the index takes](../../guides/configure/#what-the-index-takes) has the details.

See [Configure](../../guides/configure/) for Gitea, filters and more sources. Create `repos.yaml` before you start the
stack: if it is missing, Docker creates a directory with that name instead.

## 4. Start it

```sh
docker compose up -d --build
```

This builds the image and starts three containers: `postgres`, `sync` and `mcp`. The first build took 45 seconds on
the test VM (cold cache, good connection). Only the MCP server is published, and only on `127.0.0.1:8080`.

## 5. Check that it works

Follow the sync until the first cycle is done:

```sh
docker compose logs -f sync
```

`logs -f` keeps running until you press Ctrl-C; stopping it does not stop the sync.

The first cycle downloads the embedding model (about 240 MB) and clones your repositories. With two small
repositories it took about 10 seconds; it grows with the number of repositories and with your connection. You are
done when a line like this appears. Every line starts with a timestamp:

```json
{"ts": "2026-12-09T07:36:21+00:00", "event": "cycle", "ok": true, "index": {...}, "db": {...}, "seconds": 1.9}
```

To print only that line and leave, without watching the log:

```sh
docker compose logs --no-log-prefix sync | grep '"event": "cycle"'
```

If the grep prints nothing yet, the first cycle is still running; run it again in a few seconds.
A line with `"ok": false` and an `error` means the whole cycle failed. A cycle with `"ok": true` can still list
repositories under `failed` in its `index` or `db` part: read those reasons too (see
[The sync log](../../guides/production/#the-sync-log)).

Then check that the server is up and has an index:

```sh
curl -s http://127.0.0.1:8080/healthz              # ok
curl -s http://127.0.0.1:8080/metrics | grep commonbook_artifacts   # counts per kind
```

If you see only the lines with `# HELP` and `# TYPE`, the index is empty. Approve a skill first, or set `index_found`.

Next: [your first search](../first-search/).

:::note
To reach the server from other machines, put a reverse proxy with TLS in front of it. See
[Running it for a team](../../guides/production/).
:::
