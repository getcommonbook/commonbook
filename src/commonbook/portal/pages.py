# SPDX-License-Identifier: AGPL-3.0-or-later
"""The portal's HTML: server-rendered pages with one shared stylesheet and one small script.

Every page carries exactly STYLE and SCRIPT inline, and csp() allows exactly their sha256 hashes, computed from these
constants, never from a rendered page: text from a repository can therefore never add a script or a style that the
policy would allow. Text from repositories and from the identity provider goes through esc() or through
portal.markdown; no attribute is ever built from it except an escaped href. No inline event handlers: the script
listens for clicks on buttons with data-post, the only way the pages change something (POST with JSON, same origin).
"""
from __future__ import annotations

import base64
import hashlib
import html
import urllib.parse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .text import TEXT, t

STYLE = """
:root { color-scheme: light dark; --bg: #ffffff; --fg: #1a1a1a; --muted: #595959; --line: #c9c9c9; --panel: #f4f4f4;
  --accent: #0b57d0; --accent-fg: #ffffff; --ok: #1b6e2d; --warn: #7a4f00; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #121212; --fg: #ececec; --muted: #b0b0b0; --line: #3d3d3d; --panel: #1c1c1c; --accent: #8ab4f8;
    --accent-fg: #101010; --ok: #8fd19e; --warn: #f0c36d; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 16px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; }
a { color: var(--accent); }
a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible, summary:focus-visible {
  outline: 3px solid var(--accent); outline-offset: 2px; }
.skip { position: absolute; left: -9999px; }
.skip:focus { left: 1rem; top: 1rem; background: var(--bg); padding: 0.5rem; z-index: 1; }
header, main, footer { max-width: 60rem; margin: 0 auto; padding: 0.75rem 1rem; }
header { border-bottom: 1px solid var(--line); }
.top { display: flex; flex-wrap: wrap; gap: 0.5rem 1rem; align-items: center; justify-content: space-between; }
.brand { font-weight: 700; text-decoration: none; color: var(--fg); }
nav ul { list-style: none; display: flex; flex-wrap: wrap; gap: 0.25rem 1rem; padding: 0; margin: 0.5rem 0 0; }
nav a[aria-current="page"] { font-weight: 700; color: var(--fg); }
.who { display: flex; gap: 0.5rem; align-items: center; color: var(--muted); }
h1 { font-size: 1.6rem; margin: 0.5rem 0 1rem; }
h2 { font-size: 1.25rem; margin: 1.5rem 0 0.5rem; }
h3 { font-size: 1.05rem; margin: 1.25rem 0 0.25rem; }
button, .button { font: inherit; min-height: 2.5rem; padding: 0.25rem 0.9rem; border: 1px solid var(--accent);
  border-radius: 4px; background: var(--accent); color: var(--accent-fg); cursor: pointer; text-decoration: none;
  display: inline-flex; align-items: center; }
button.quiet { background: var(--panel); color: var(--fg); border-color: var(--line); }
button:disabled { opacity: 0.6; cursor: default; }
input, select { font: inherit; min-height: 2.5rem; padding: 0.25rem 0.5rem; border: 1px solid var(--muted);
  border-radius: 4px; background: var(--bg); color: var(--fg); }
form.search { display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: flex-end; margin: 0 0 1rem; }
form.search label { display: flex; flex-direction: column; gap: 0.25rem; }
form.search input[type="search"] { min-width: min(24rem, 100%); }
.card { border: 1px solid var(--line); border-radius: 6px; padding: 0.75rem 1rem; margin: 0 0 0.75rem; }
.card h2, .card h3 { margin-top: 0; }
.meta { color: var(--muted); font-size: 0.95rem; }
.kind { display: inline-block; border: 1px solid var(--line); border-radius: 3px; padding: 0 0.4rem;
  font-size: 0.85rem; color: var(--muted); }
.ok { color: var(--ok); }
.warn { color: var(--warn); }
.md pre, pre.exact { background: var(--panel); padding: 0.75rem; overflow-x: auto; border-radius: 4px; }
.md code, pre code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.92rem; }
.md blockquote { border-left: 3px solid var(--line); margin-left: 0; padding-left: 1rem; color: var(--muted); }
.md table, table.list { border-collapse: collapse; margin: 0.5rem 0; }
.md th, .md td, table.list th, table.list td { border: 1px solid var(--line); padding: 0.3rem 0.6rem;
  text-align: left; vertical-align: top; }
.md, .card, td { overflow-wrap: anywhere; }
ol.steps > li { margin-bottom: 1rem; }
dl.item { display: grid; grid-template-columns: max-content 1fr; gap: 0.25rem 1rem; }
dl.item dt { font-weight: 600; }
dl.item dd { margin: 0; }
.pager { display: flex; gap: 1rem; margin: 1rem 0; }
#status { min-height: 1.5rem; }
footer { color: var(--muted); font-size: 0.9rem; border-top: 1px solid var(--line); margin-top: 2rem; }
"""

# Clicks on <button data-post="/path" data-body="{json}" data-next="/path">: POST the body as JSON to a same-origin
# path, then go to data-next (or reload). The text of a failure comes from the server or from data-failed.
SCRIPT = """
document.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-post]");
  if (!button) return;
  const status = document.getElementById("status");
  button.disabled = true;
  try {
    const response = await fetch(button.dataset.post, {
      method: "POST", credentials: "same-origin", headers: {"Content-Type": "application/json"},
      body: button.dataset.body || "{}"});
    if (response.ok) {
      location.assign(button.dataset.next || location.href);
      return;
    }
    const answer = await response.json().catch(() => ({}));
    status.textContent = typeof answer.error === "string" ? answer.error : button.dataset.failed;
  } catch (error) {
    status.textContent = button.dataset.failed;
  }
  button.disabled = false;
});
"""


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def csp() -> str:
    """The Content-Security-Policy of every portal page: only STYLE and SCRIPT, same-origin fetch and forms."""
    return (f"default-src 'none'; script-src {_hash(SCRIPT)}; style-src {_hash(STYLE)}; connect-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def link(path: str, params: Mapping[str, object] | None = None) -> str:
    """A same-site href, escaped for an attribute."""
    query = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items()})
    return esc(path + ("?" + query if query else ""))


@dataclass(frozen=True)
class Viewer:
    role: str  # "anonymous", "member" or "admin"
    sub: str = ""
    name: str = ""

    @property
    def signed_in(self) -> bool:
        return self.role != "anonymous"


@dataclass(frozen=True)
class Chrome:
    """What every page needs to draw its frame."""
    viewer: Viewer
    sign_in: str | None  # the sign-in path, None when sign-in is not set up
    nav: tuple[tuple[str, str], ...]  # (path, text key)
    admin_nav: tuple[tuple[str, str], ...]
    logout: str


def page(chrome: Chrome, current: str, title: str, body: str) -> str:
    """A whole document. `title` is plain text; `body` is HTML built by this module."""
    items = chrome.nav + (chrome.admin_nav if chrome.viewer.role == "admin" else ())
    nav = "".join(
        f'<li><a href="{esc(path)}"{" aria-current=\"page\"" if path == current else ""}>{esc(t(key))}</a></li>'
        for path, key in items)
    if chrome.viewer.signed_in:
        who = (f'<span>{esc(t("signed_in_as", name=chrome.viewer.name or chrome.viewer.sub))}</span>'
               f'<button type="button" class="quiet" data-post="{esc(chrome.logout)}" data-next="{esc(chrome.nav[0][0])}"'
               f' data-failed="{esc(t("request_failed"))}">{esc(t("sign_out"))}</button>')
    elif chrome.sign_in:
        who = f'<a class="button" href="{esc(chrome.sign_in)}">{esc(t("sign_in"))}</a>'
    else:
        who = ""
    return (f'<!DOCTYPE html>\n<html lang="{esc(TEXT["lang"])}">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="referrer" content="no-referrer">\n'
            f'<title>{esc(title)} - {esc(t("site"))}</title>\n<style>{STYLE}</style>\n</head>\n<body>\n'
            f'<a class="skip" href="#main">{esc(t("skip"))}</a>\n'
            f'<header>\n<div class="top"><a class="brand" href="{esc(chrome.nav[0][0])}">{esc(t("site"))}</a>'
            f'<div class="who">{who}</div></div>\n'
            f'<nav aria-label="{esc(t("nav_label"))}"><ul>{nav}</ul></nav>\n</header>\n'
            f'<main id="main">\n<h1>{esc(title)}</h1>\n<p id="status" role="status" aria-live="polite"></p>\n'
            f'{body}\n</main>\n<footer><p>{esc(t("footer"))}</p></footer>\n'
            f'<script>{SCRIPT}</script>\n</body>\n</html>\n')


def paragraphs(*texts: str, cls: str = "") -> str:
    attr = f' class="{esc(cls)}"' if cls else ""
    return "".join(f"<p{attr}>{esc(text)}</p>\n" for text in texts)


def definition_list(rows: Iterable[tuple[str, str]]) -> str:
    """<dl> from (plain-text term, HTML value) pairs; the caller escaped each value."""
    return '<dl class="item">' + "".join(f"<dt>{esc(term)}</dt><dd>{value}</dd>" for term, value in rows) + "</dl>\n"


def table(headers: Iterable[str], rows: Iterable[Iterable[str]], caption: str) -> str:
    """A table of plain-text cells: every header and cell is escaped here."""
    head = "".join(f'<th scope="col">{esc(h)}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in rows)
    return (f'<table class="list"><caption class="meta">{esc(caption)}</caption><thead><tr>{head}</tr></thead>'
            f"<tbody>{body}</tbody></table>\n")


def post_button(path: str, body: str, label: str, next_path: str) -> str:
    """A button the script turns into a POST of `body` (JSON text) to `path`."""
    return (f'<button type="button" data-post="{esc(path)}" data-body="{esc(body)}" data-next="{esc(next_path)}"'
            f' data-failed="{esc(t("request_failed"))}">{esc(label)}</button>\n')
