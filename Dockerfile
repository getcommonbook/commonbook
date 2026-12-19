# SPDX-License-Identifier: AGPL-3.0-or-later
#
# One image for every Commonbook process: `commonbook-sync` (indexer + database loader),
# `commonbook-mcp` (the MCP server) and the one-shot CLIs (commonbook-index, -load, -search).
#
#   docker build -t commonbook .
#   docker build --build-arg PRELOAD_MODEL=1 -t commonbook .    # bake the embedding model in (see below)
#
# Needs glibc: onnxruntime (fastembed) has no musl wheels, so do not switch the base to alpine.

# The tag keeps Renovate on 3.14; bump it by hand when a newer minor is ready.
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

# uv 0.13.13, copied from the official image (same version as CI)
COPY --from=ghcr.io/astral-sh/uv@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af /uv /usr/local/bin/uv

# git: the indexer clones the repositories it reads. Nothing else from apt.
# apt-get upgrade picks up Debian security fixes (openssl, libzstd) that are newer than the pinned base image.
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*

# The app runs from /app/.venv (built by uv, which needs no pip). Drop pip, setuptools and wheel from the base
# image's system Python: nothing here uses them, and their vendored libraries (urllib3, msgpack) show up in scans.
RUN python -m pip uninstall -y pip setuptools wheel \
 && rm -f /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.* /usr/local/bin/wheel \
 && rm -rf /usr/local/lib/python3.14/ensurepip/_bundled

ENV UV_COMPILE_BYTECODE=1 \
    ORT_DISABLE_TELEMETRY=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    DO_NOT_TRACK=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/app/.venv/bin:$PATH \
    FASTEMBED_CACHE_PATH=/models

WORKDIR /app

# Dependencies first: this layer only changes when pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --extra server --no-dev --no-install-project

COPY src ./src
# Readable for the non-root user whatever the permissions of the build context were.
RUN chmod -R a+rX /app/src /app/pyproject.toml /app/uv.lock \
 && uv sync --locked --extra server --no-dev --no-cache

COPY docker/healthcheck.py /app/healthcheck.py
# The portal's starter content (COMMONBOOK_PORTAL_DIR=/app/portal-starter), so a new installation has a filled portal.
COPY integrations/portal-starter /app/portal-starter
RUN chmod -R a+rX /app/portal-starter

# Non-root. /models (embedding model cache) and /app/.commonbook (clones + index) are owned by this
# user, so a named volume mounted there starts out writable for it.
RUN useradd --system --uid 10001 --create-home --home-dir /home/commonbook --shell /usr/sbin/nologin commonbook \
 && mkdir -p /models /app/.commonbook \
 && chown commonbook:commonbook /models /app/.commonbook /home/commonbook

# Optional: download the embedding models (the dense model and BM25, as set in commonbook.search.embed)
# at build time, so the image works offline and the first sync does not wait for Hugging Face.
# Off by default; it adds roughly 0.5 GB to the image. A named volume mounted on /models starts
# out with this content, so the cache is shared between containers either way.
ARG PRELOAD_MODEL=0
COPY docker/preload_model.py /tmp/preload_model.py
RUN if [ "$PRELOAD_MODEL" = "1" ]; then python /tmp/preload_model.py && chown -R commonbook:commonbook /models; fi \
 && rm /tmp/preload_model.py

USER commonbook
EXPOSE 8080
CMD ["commonbook-sync"]
