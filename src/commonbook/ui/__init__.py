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

__all__ = ["MORE_CONTRAST", "PAIRS", "PATHS", "STYLE", "SYMBOLS", "THEME_BUTTONS", "THEME_KEY", "THEME_SCRIPT", "TOKENS", "Pair", "contrast", "icon", "mark",
           "resolved", "stylesheet", "tokens_css", "wordmark"]


# The light/dark choice for a page that does not run the portal's script: the admin page. The portal (portal/pages.py)
# keeps a person's choice in localStorage under THEME_KEY; both pages are on one origin, so this script reads and writes
# the same key and the choice holds on both. It runs in <head>, before the first paint, and stores nothing else.
# THEME_BUTTONS is the same group of buttons as in the portal's footer, hidden until the script runs.
THEME_KEY = "commonbook-theme"  # the THEME key of portal/pages.py; a test keeps them equal
THEME_SCRIPT = """
(function () {
  "use strict";
  var KEY = "commonbook-theme", root = document.documentElement;
  function apply(value) {
    if (value === "light" || value === "dark") { root.dataset.theme = value; } else { delete root.dataset.theme; }
  }
  try { apply(window.localStorage.getItem(KEY)); } catch (e) { /* storage refused: the system's setting */ }
  document.addEventListener("DOMContentLoaded", function () {
    var buttons = document.querySelectorAll("button[data-theme-set]");
    function press() {
      buttons.forEach(function (b) {
        b.setAttribute("aria-pressed", String(b.dataset.themeSet === (root.dataset.theme || "system")));
      });
    }
    buttons.forEach(function (b) {
      b.addEventListener("click", function () {
        var value = b.dataset.themeSet;
        apply(value);
        try {
          if (value === "system") { window.localStorage.removeItem(KEY); } else { window.localStorage.setItem(KEY, value); }
        } catch (e) { /* storage refused: the choice lasts until the page closes */ }
        press();
      });
      b.closest(".theme").hidden = false;
    });
    press();
    window.addEventListener("storage", function (event) {  // changed in another tab
      if (event.key === KEY) { apply(event.newValue); press(); }
    });
  });
}());
"""
THEME_BUTTONS = (
    '<div class="theme" role="group" aria-labelledby="theme-l" hidden><span id="theme-l" class="theme-l">Theme</span>'
    + "".join(f'<button type="button" data-theme-set="{value}" aria-pressed="false">{icon(ico)}<span>{label}</span></button>'
              for value, ico, label in (("system", "monitor", "System"), ("light", "sun", "Light"), ("dark", "moon", "Dark")))
    + "</div>"
)
