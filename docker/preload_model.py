# SPDX-License-Identifier: AGPL-3.0-or-later
"""Download the embedding models into FASTEMBED_CACHE_PATH. Used by the Dockerfile (--build-arg PRELOAD_MODEL=1)."""
from commonbook.search import embed

embed.embed_passages(["warm up"])
print(f"cached {embed.DENSE_MODEL} and {embed.SPARSE_MODEL}")
