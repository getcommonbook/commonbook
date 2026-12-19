# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Front door design system shared by Commonbook's pages for people (the portal) and administrators.

tokens.py holds the colours (names as in the design's tokens) and the contrast each pair must reach; css.py the one
stylesheet a page carries inline (its sha256 goes into the page's Content-Security-Policy); icons.py the inline SVG
icons and the brand mark. Nothing here reads a request or a repository: every value is fixed at import.
"""
from __future__ import annotations

from .css import STYLE, stylesheet
from .icons import PATHS, SYMBOLS, icon, mark, wordmark
from .tokens import MORE_CONTRAST, PAIRS, TOKENS, Pair, contrast, resolved, tokens_css

__all__ = ["MORE_CONTRAST", "PAIRS", "PATHS", "STYLE", "SYMBOLS", "TOKENS", "Pair", "contrast", "icon", "mark",
           "resolved", "stylesheet", "tokens_css", "wordmark"]
