# SPDX-License-Identifier: AGPL-3.0-or-later
"""The colour tokens of the Front door design, light and dark, and the contrast every pair must reach.

One table for the portal and the admin page. Each token is (light, dark); the stylesheet writes them as
light-dark(), so the theme follows color-scheme: the system's setting, or the one a person chose (data-theme on <html>).
PAIRS lists every foreground and background that meet on a page with the WCAG 2.2 minimum (4.5:1 for text, 3:1 for
input borders, focus rings and markers); contrast() computes it the WCAG way, and a test holds every pair to it in
both themes and with prefers-contrast: more (MORE_CONTRAST replaces tokens there).
"""
from __future__ import annotations

from dataclasses import dataclass

TOKENS: dict[str, tuple[str, str]] = {
    "bg": ("#F2F5EF", "#111714"),  # page ground, a light sage
    "surface": ("#FFFFFF", "#19201C"),  # cards, fields, navigation pills
    "ink": ("#1C2420", "#E8EEE9"),  # text
    "ink-2": ("#4A5550", "#A8B4AD"),  # meta and hints
    "line": ("#D2DAD3", "#2D3832"),  # decorative borders of cards (the text or shape identifies them)
    "field": ("#727E76", "#7A877F"),  # input borders
    "accent": ("#0B6E69", "#5CC4B9"),  # links, buttons, focus (the brand's teal)
    "accent-2": ("#084F4B", "#8FDCD2"),  # hover; links on the teal tint
    "on-accent": ("#FFFFFF", "#0C1A18"),  # button text
    "teal-tint": ("#DCEDE9", "#163029"),  # best match, item header, door icons, chips
    "sun": ("#F7E7D0", "#33281A"),  # first week, waiting items, show-once token
    "sun-ink": ("#7A420B", "#F0B873"),  # text on sun, progress text
    "sun-mark": ("#A65B12", "#E8A456"),  # progress beads and trail (the brand's ochre; not text)
    "ok": ("#22693A", "#8AD3A2"),  # confirmed
    "danger": ("#A82A1E", "#F59E92"),  # reject, revoke, errors
    "mark-left": ("#0B6E69", "#5CC4B9"),
    "mark-right": ("#A65B12", "#E8A456"),
    "mark-shared": ("#1B2130", "#111714"),
    # A block of exact text (the admin page's SKILL.md). Light: the dark slab of the design. Dark: recessed, the page
    # ground under a card with light text, not an inverted bright block.
    "code-bg": ("#1C2420", "#111714"),
    "code-ink": ("#F2F5EF", "#E8EEE9"),
}

# With prefers-contrast: more: decorative borders become input-strength borders and meta text becomes text.
MORE_CONTRAST: dict[str, str] = {"line": "field", "ink-2": "ink"}


@dataclass(frozen=True)
class Pair:
    fg: str
    bg: str
    minimum: float
    use: str


PAIRS: tuple[Pair, ...] = (
    Pair("ink", "bg", 4.5, "text on the page"),
    Pair("ink", "surface", 4.5, "text on a card"),
    Pair("ink", "teal-tint", 4.5, "text on the teal tint"),
    Pair("ink", "sun", 4.5, "text on the sun tint"),
    Pair("ink-2", "bg", 4.5, "meta on the page"),
    Pair("ink-2", "surface", 4.5, "meta on a card"),
    Pair("ink-2", "teal-tint", 4.5, "meta on the teal tint"),
    Pair("ink-2", "sun", 4.5, "meta on the sun tint"),
    Pair("accent", "bg", 4.5, "links on the page"),
    Pair("accent", "surface", 4.5, "links on a card"),
    Pair("accent-2", "teal-tint", 4.5, "links on the teal tint"),
    Pair("accent-2", "sun", 4.5, "links on the sun tint"),
    Pair("on-accent", "accent", 4.5, "primary button text"),
    Pair("on-accent", "accent-2", 4.5, "primary button text, hover"),
    Pair("bg", "ink", 4.5, "current navigation item, code blocks"),
    Pair("code-ink", "code-bg", 4.5, "exact text on the admin page (SKILL.md)"),
    Pair("sun-ink", "sun", 4.5, "progress text on the sun tint"),
    Pair("sun-ink", "surface", 4.5, "progress text on a card"),
    Pair("ok", "surface", 4.5, "confirmed text"),
    Pair("ok", "bg", 4.5, "confirmed text on the page"),
    Pair("danger", "surface", 4.5, "danger and error text"),
    Pair("danger", "sun", 4.5, "error text on the sun tint"),
    Pair("field", "surface", 3.0, "input border"),
    Pair("field", "bg", 3.0, "input border on the page"),
    Pair("sun-mark", "surface", 3.0, "progress marker"),
    Pair("accent", "bg", 3.0, "focus ring on the page"),
    Pair("accent", "surface", 3.0, "focus ring on a card"),
    Pair("accent", "teal-tint", 3.0, "focus ring on the teal tint"),
    Pair("accent", "sun", 3.0, "focus ring on the sun tint"),
)


def tokens_css() -> str:
    """The tokens as custom properties, each a light-dark() pair, and the prefers-contrast: more overrides."""
    props = "".join(f"--{name}:light-dark({light},{dark});" for name, (light, dark) in TOKENS.items())
    more = "".join(f"--{name}:var(--{to});" for name, to in MORE_CONTRAST.items())
    # Browsers without light-dark() (Baseline since May 2024) would drop every token; give them plain values,
    # with the dark ones by system preference or the chosen theme.
    light = "".join(f"--{name}:{pair[0]};" for name, pair in TOKENS.items())
    dark = "".join(f"--{name}:{pair[1]};" for name, pair in TOKENS.items())
    fallback = (f"@supports not (color:light-dark(#000,#fff)){{:root{{{light}}}"
                f"@media screen and (prefers-color-scheme:dark){{:root:not([data-theme=light]){{{dark}}}}}"
                f"@media screen{{:root[data-theme=dark]{{{dark}}}}}}}\n")
    return f":root{{{props}}}\n{fallback}@media (prefers-contrast:more){{:root{{{more}}}}}\n"


def _luminance(colour: str) -> float:
    value = colour.lstrip("#")
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    """The WCAG 2.x contrast ratio of two #RRGGBB colours, from 1 to 21."""
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def resolved(theme: int, more: bool = False) -> dict[str, str]:
    """Every token's colour in one theme (0 light, 1 dark), with or without prefers-contrast: more."""
    colours = {name: pair[theme] for name, pair in TOKENS.items()}
    if more:
        colours.update({name: colours[to] for name, to in MORE_CONTRAST.items()})
    return colours
