# SPDX-License-Identifier: AGPL-3.0-or-later
"""The portal: the same knowledge as the MCP server, for people, on /portal of the Commonbook server.

Optional, off unless a COMMONBOOK_PORTAL_* variable is set. Pages: help for new colleagues, how to connect an
assistant, guidelines to confirm, questions and answers, news, and search over the index. Its text is Markdown from a
git repository the organisation owns (content.py), rendered so that nothing from a repository can run (markdown.py,
pages.py). Who may see what: app.py. The server wires it in with build_server(portal=...) and http_app(portal=...).
"""
from __future__ import annotations

from .app import (EXPORT_PATH, LOGIN_PATH, PREFIX, ROUTE_PATHS, HostGuard, Portal, PortalConfig, admin_page_nav, after_sign_in,
                  cannot_check, load, load_config)

__all__ = ["EXPORT_PATH", "LOGIN_PATH", "PREFIX", "ROUTE_PATHS", "HostGuard", "Portal", "PortalConfig", "admin_page_nav",
           "after_sign_in", "cannot_check", "load", "load_config"]
