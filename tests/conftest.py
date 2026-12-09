# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest


@pytest.fixture(autouse=True)
def _hook_state_outside_the_checkout(tmp_path_factory, monkeypatch):
    """The hint hook remembers shown hits next to its own folder by default, which in a checkout is
    integrations/claude-code/state. Every test (and every hook subprocess that copies os.environ) gets its own
    empty state folder instead, so tests neither write into the checkout nor see each other's sessions."""
    monkeypatch.setenv("COMMONBOOK_HINT_STATE_DIR", str(tmp_path_factory.mktemp("hook-state")))
