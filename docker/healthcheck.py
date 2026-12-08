# SPDX-License-Identifier: AGPL-3.0-or-later
"""Container healthcheck: exit 0 if GET <url> answers 200 within 3 seconds, else 1. Standard library only."""
import sys
import urllib.request

try:
    with urllib.request.urlopen(sys.argv[1], timeout=3) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
