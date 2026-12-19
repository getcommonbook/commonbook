# SPDX-License-Identifier: AGPL-3.0-or-later
"""Inline SVG icons and the brand mark, for pages under a strict Content-Security-Policy.

Every icon is a 24 x 24 outline drawn by `.ico` in the stylesheet (stroke and fill come from CSS, never from
presentation attributes), hidden from assistive technology: the text next to it says what it means. The brand mark and
the outlined Literata wordmark (assets/brand/wordmark.svg, copied next to this file) are defined once per page as
symbols in SYMBOLS and drawn with <use href="#...">. Nothing here takes outside input.
"""
from __future__ import annotations

import re
from importlib.resources import files

PATHS: dict[str, str] = {
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
    "skill": '<path d="M5 4h10l4 4v12H5z"/><path d="M15 4v4h4M8.5 12.5h7M8.5 16h5"/>',
    "mcp": '<path d="M9 3v5M15 3v5M7 8h10v3a5 5 0 0 1-10 0zM12 16v5"/>',
    "tool": '<path d="M14.5 6.5a4 4 0 0 0-5.3 5.3L4 17l3 3 5.2-5.2a4 4 0 0 0 5.3-5.3l-2.6 2.6-2.4-.6-.6-2.4z"/>',
    "doc": '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/><path d="M9 11h6M9 14.5h6M9 18h4"/>',
    "check": '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    "alert": '<path d="M12 4 2.8 20h18.4z"/><path d="M12 10v4.5M12 17.3v.2"/>',
    "info": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5M12 7.8v.2"/>',
    "copy": ('<rect x="8.5" y="8.5" width="11" height="11" rx="1.5"/><path d="M15.5 8.5V5.5a1 1 0 0 0-1-1h-9a1 1 0 0 '
             '0-1 1v9a1 1 0 0 0 1 1h3"/>'),
    "user": '<circle cx="12" cy="8.5" r="3.8"/><path d="M4.5 20a7.5 7.5 0 0 1 15 0"/>',
    "users": ('<circle cx="9" cy="9" r="3.3"/><path d="M3 19.5a6 6 0 0 1 12 0"/><path d="M15.5 6a3.3 3.3 0 0 1 0 '
              '6.4M17.5 14.2a6 6 0 0 1 3.5 5.3"/>'),
    "key": '<circle cx="8" cy="15" r="4"/><path d="m11 12 8.5-8.5M16 7l2.5 2.5M14 9l2 2"/>',
    "shield": '<path d="M12 3 5 6v5.5c0 4.3 3 7.7 7 9.5 4-1.8 7-5.2 7-9.5V6z"/><path d="m9 12 2.2 2.2L15.5 10"/>',
    "list": '<path d="M9 6.5h11M9 12h11M9 17.5h11"/><path d="M4.5 6.5h.5M4.5 12h.5M4.5 17.5h.5"/>',
    "home": '<path d="m4 11 8-7 8 7"/><path d="M6.5 9.5V20h11V9.5"/><path d="M10 20v-5.5h4V20"/>',
    "compass": '<circle cx="12" cy="12" r="8.5"/><path d="m15.5 8.5-2 5-5 2 2-5z"/>',
    "plug": '<path d="M9 3v5M15 3v5M7 8h10v3a5 5 0 0 1-10 0zM12 16v5"/>',
    "book": '<path d="M12 6.5C10 5 7.5 4.5 4 5v13.5c3.5-.5 6 0 8 1.5 2-1.5 4.5-2 8-1.5V5c-3.5-.5-6 0-8 1.5zM12 6.5V20"/>',
    "question": ('<circle cx="12" cy="12" r="8.5"/><path d="M9.6 9.5a2.5 2.5 0 1 1 3.4 2.3c-.6.3-1 .8-1 1.5v.5M12 '
                 '16.8v.2"/>'),
    "news": '<path d="M4 7.5h3l8-3.5v15l-8-3.5H4z"/><path d="M7 16.5 8.5 21M18 9.5a3 3 0 0 1 0 4.5"/>',
    "sun": ('<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 '
            '17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4"/>'),
    "moon": '<path d="M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10z"/>',
    "monitor": '<rect x="3" y="4.5" width="18" height="12" rx="1.5"/><path d="M8.5 20h7M12 16.5V20"/>',
    "external": '<path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    "lock": '<rect x="5" y="10.5" width="14" height="10" rx="1.5"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5"/>',
    "inbox": '<path d="M3.5 13.5 6 5h12l2.5 8.5V19h-17z"/><path d="M3.5 13.5h5l1 2.5h5l1-2.5h5"/>',
    "door": '<path d="M6 21V4h10v17M4 21h16"/><path d="M13 12.5v.5"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "path": '<circle cx="6" cy="18" r="2.2"/><circle cx="18" cy="6" r="2.2"/><path d="M8 17c6 0 2-10 8-10.5"/>',
    "print": '<path d="M7 9V4h10v5"/><rect x="4" y="9" width="16" height="7" rx="1.5"/><path d="M7 14h10v6H7z"/>',
    "signout": '<path d="M14 4h5v16h-5"/><path d="M10 8l-4 4 4 4M6 12h10"/>',
    "refresh": '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4h-4"/>',
}


def icon(name: str, cls: str = "i") -> str:
    """One icon as inline SVG; `name` is a key of PATHS (a programming error otherwise), `cls` a constant."""
    return f'<svg class="ico {cls}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">{PATHS[name]}</svg>'


def _wordmark_path() -> str:
    svg = files(__package__).joinpath("wordmark.svg").read_text(encoding="utf-8")
    found = re.search(r'<path transform="translate\(0 80\.7\)" fill="#1B2130" d="([-0-9.MQLHVZCTSA ]+)"', svg)
    if found is None:  # the file ships with the package; a different one is a build error
        raise RuntimeError("commonbook/ui/wordmark.svg has no wordmark path")
    return found.group(1)


SYMBOLS = (
    '<svg class="symbols" aria-hidden="true" focusable="false" width="0" height="0">'
    '<symbol id="cb-mark" viewBox="0 0 32 32">'
    '<path class="mk-left" d="M18.5 10C15 6.5 9 5.5 3.5 7V25.5C8 25.2 11.5 25.8 13.5 26.6L16 27.5L18.5 26.6Z"/>'
    '<path class="mk-right" d="M13.5 10C17 6.5 23 5.5 28.5 7V25.5C24 25.2 20.5 25.8 18.5 26.6L16 27.5L13.5 26.6Z"/>'
    '<path class="mk-shared" d="M13.5 10.13C15.32 8.4 16.9 8.4 18.5 10V26.6L16 27.5L13.5 26.6Z"/></symbol>'
    f'<symbol id="cb-word" viewBox="0 0 685 87"><path class="mk-word" transform="translate(0 80.7)" '
    f'd="{_wordmark_path()}"/></symbol></svg>'
)


def mark(cls: str = "mark") -> str:
    return f'<svg class="{cls}" viewBox="0 0 32 32" aria-hidden="true" focusable="false"><use href="#cb-mark"/></svg>'


def wordmark(label: str, cls: str = "wordmark") -> str:
    """The wordmark as an image named `label` (escaped by the caller)."""
    return f'<svg class="{cls}" viewBox="0 0 685 87" role="img" aria-label="{label}"><use href="#cb-word"/></svg>'
