# SPDX-License-Identifier: AGPL-3.0-or-later
"""The portal's HTML: server-rendered pages in the Front door design, with one stylesheet and one small script.

Every page carries exactly STYLE (from commonbook.ui) and SCRIPT inline, and csp() allows exactly their sha256
hashes, computed from these constants, never from a rendered page: text from a repository can therefore never add a
script or a style that the policy would allow. Text from repositories and from the identity provider goes through
esc() or through portal.markdown; no attribute is ever built from it except an escaped href or form value. No inline
event handlers and no style attributes.

Everything works without the script. Confirming a guideline and signing out are plain forms (POST, same origin; the
server checks the Origin header). The script only adds what needs it: copy buttons, the theme choice, ticks on the
onboarding steps kept in this browser, opening a linked question, printing. Elements that are useless without it are
rendered `hidden` and shown by it; its texts come from text.py through data attributes.
"""
from __future__ import annotations

import base64
import hashlib
import html
import urllib.parse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone

from ..ui import STYLE, SYMBOLS, icon, mark, wordmark
from .text import TEXT, plural, t

__all__ = ["STYLE", "SCRIPT", "csp"]

SCRIPT = """
(() => {
  const root = document.documentElement;
  // localStorage, or this page's memory where the browser refuses storage: ticks then last until the page closes.
  const memory = new Map();
  const keep = {
    get(key) {
      try { return localStorage.getItem(key); } catch (e) { return memory.has(key) ? memory.get(key) : null; }
    },
    set(key, value) {
      if (value === null) memory.delete(key); else memory.set(key, value);
      try { if (value === null) localStorage.removeItem(key); else localStorage.setItem(key, value); } catch (e) {}
    },
  };
  const THEME = "commonbook-theme", STEP = "commonbook-start-";
  const chosen = keep.get(THEME);
  if (chosen === "light" || chosen === "dark") root.dataset.theme = chosen;

  document.addEventListener("DOMContentLoaded", () => {
    const say = document.body.dataset;
    const pressTheme = () => {
      for (const b of document.querySelectorAll("button[data-theme-set]")) {
        b.setAttribute("aria-pressed", String(b.dataset.themeSet === (root.dataset.theme || "system")));
      }
    };
    for (const el of document.querySelectorAll("[data-js]")) el.hidden = false;
    pressTheme();
    const navRow = document.querySelector(".nav ul");
    const navHere = document.querySelector(".nav a[aria-current]");
    if (navRow && navHere && navRow.scrollWidth > navRow.clientWidth) {
      const row = navRow.getBoundingClientRect(), here = navHere.getBoundingClientRect();
      navRow.scrollLeft += here.left - row.left - (row.width - here.width) / 2;
    }

    const copyBar = (after, label, value, linkText) => {
      const bar = document.createElement("div");
      bar.className = "copybar";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn sm soft";
      button.textContent = linkText || say.tCopy;
      if (label) button.setAttribute("aria-label", label);
      const status = document.createElement("span");
      status.className = "copied";
      status.setAttribute("role", "status");
      bar.append(button, status);
      after.after(bar);
      button.addEventListener("click", async () => {
        const target = value();
        try {
          await navigator.clipboard.writeText(target.text);
          status.textContent = say.tCopied;
        } catch (error) {
          if (target.node instanceof HTMLInputElement) target.node.select();
          else if (target.node) window.getSelection().selectAllChildren(target.node);
          status.textContent = say.tCopyFailed;
        }
      });
    };
    for (const el of document.querySelectorAll("[data-copy]")) {
      const text = () => ({ node: el, text: el instanceof HTMLInputElement ? el.value : el.textContent });
      copyBar(el.closest(".table-wrap") || el, el.dataset.copy, text);
    }
    for (const pre of document.querySelectorAll(".md pre")) {
      copyBar(pre.closest(".table-wrap") || pre, say.tCopyCode, () => ({ node: pre, text: pre.textContent }));
    }
    for (const el of document.querySelectorAll("[data-copy-link]")) {
      const url = () => ({ node: null, text: new URL(el.dataset.copyLink, location.href).href });
      copyBar(el, el.dataset.copyLabel || "", url, say.tCopyLink);
    }

    const steps = [...document.querySelectorAll("[data-step]")];
    const isDone = (li) => li.dataset.computed
      ? li.dataset.computed === "done" : keep.get(STEP + li.dataset.step) === "1";
    const update = () => {
      let done = 0, here = null;
      for (const li of steps) {
        const yes = isDone(li);
        li.classList.toggle("done", yes);
        const box = li.querySelector("input[data-tick]");
        if (box) box.checked = yes;
        const said = li.querySelector("[data-said]");
        if (said) said.textContent = yes ? ", " + say.tDone : "";
        const state = li.querySelector("[data-state]");
        if (state) {
          state.textContent = yes ? say.tDone : say.tTodo;
          state.className = yes ? "chip ok" : "chip sun";
        }
        if (yes) done += 1; else if (!here) here = li;
      }
      for (const li of steps) {
        li.classList.toggle("here", li === here);
        const mark = li.querySelector("[data-here]");
        if (mark) mark.hidden = li !== here;
      }
      for (const el of document.querySelectorAll("[data-progress]")) {
        el.textContent = el.dataset.progress.replace("{done}", done).replace("{total}", steps.length);
      }
      for (const el of document.querySelectorAll("[data-next]")) {
        el.textContent = here ? el.dataset.next.replace("{title}", here.dataset.title) : el.dataset.all;
      }
    };
    for (const box of document.querySelectorAll("input[data-tick]")) {
      box.addEventListener("change", () => {
        keep.set(STEP + box.closest("[data-step]").dataset.step, box.checked ? "1" : null);
        update();
      });
    }
    if (steps.length) update();

    const openLinked = () => {
      let id = "";
      try { id = decodeURIComponent(location.hash.slice(1)); } catch (e) { return; }  // a malformed fragment
      const found = id.startsWith("q-") ? document.getElementById(id) : null;
      if (found instanceof HTMLDetailsElement) found.open = true;
    };
    openLinked();
    window.addEventListener("hashchange", openLinked);

    let closed = [];
    window.addEventListener("beforeprint", () => {
      closed = [...document.querySelectorAll("details:not([open])")];
      for (const d of closed) d.open = true;
    });
    window.addEventListener("afterprint", () => { for (const d of closed) d.open = false; closed = []; });

    document.addEventListener("click", (event) => {
      const theme = event.target.closest("button[data-theme-set]");
      if (theme) {
        const value = theme.dataset.themeSet;
        if (value === "system") delete root.dataset.theme; else root.dataset.theme = value;
        keep.set(THEME, value === "system" ? null : value);
        pressTheme();
      }
      if (event.target.closest("button[data-print]")) window.print();
    });
    document.addEventListener("submit", (event) => {
      const form = event.target;
      if (!(form instanceof HTMLFormElement) || form.dataset.once === undefined) return;
      if (form.dataset.busy) { event.preventDefault(); return; }
      form.dataset.busy = "1";
      const button = form.querySelector("button[type=submit]");
      if (button) button.setAttribute("aria-disabled", "true");
    });
  });
})();
"""


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def csp() -> str:
    """The Content-Security-Policy of every portal page: only STYLE and SCRIPT, same-origin fetch and forms."""
    return (f"default-src 'none'; script-src {_hash(SCRIPT)}; style-src {_hash(STYLE)}; connect-src 'self'; "
            "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def fmt(key: str, html_values: Mapping[str, str] | None = None, **values: object) -> str:
    """The text `key` as HTML: escaped, with `values` filled in as text (escaped too) and `html_values` as HTML the
    portal built itself (a <time>, a link), never text from elsewhere."""
    marks = {name: f"\x00{i}\x00" for i, name in enumerate(html_values or {})}
    out = esc(t(key, **values, **marks))
    for name, mark in marks.items():
        out = out.replace(mark, (html_values or {})[name])
    return out


def link(path: str, params: Mapping[str, object] | None = None, fragment: str = "") -> str:
    """A same-site href, escaped for an attribute."""
    query = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items()})
    return esc(path + ("?" + query if query else "") + ("#" + fragment if fragment else ""))


# ---------- dates ----------
def moment_of(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def day_text(day: date) -> str:
    return t("date_day", day=day.day, month=t(f"month_{day.month}"), year=day.year)


def when(value: object, short: bool = False) -> str:
    """An ISO 8601 day or moment as a <time> element: "18 December 2026" for a day, "18 Dec 2026, 10:00 UTC" for a
    moment (short: the day only, "18 Dec 2026"). Anything else as escaped text."""
    if isinstance(value, str) and len(value) == 10:
        try:
            day = date.fromisoformat(value)
        except ValueError:
            return esc(value[:20])
        return f'<time datetime="{day.isoformat()}">{esc(day_text(day))}</time>'
    moment = moment_of(value)
    if moment is None:
        return esc(str(value or "")[:20])
    stamp = moment.isoformat(timespec="seconds")
    month = t(f"month_short_{moment.month}")
    if short:
        return f'<time datetime="{stamp}">{esc(t("date_day", day=moment.day, month=month, year=moment.year))}</time>'
    text = t("date_moment", day=moment.day, month=month, year=moment.year, time=moment.strftime("%H:%M"))
    return f'<time datetime="{stamp}">{esc(text)}</time>'


def age(value: object, now: datetime | None = None) -> str | None:
    """How long ago an ISO 8601 moment was, in words ("12 days ago"); None when it is not one."""
    moment = moment_of(value)
    if moment is None:
        return None
    days = ((now or datetime.now(timezone.utc)).date() - moment.date()).days
    if days <= 0:
        return t("age_today")
    if days == 1:
        return t("age_yesterday")
    if days < 60:
        return t("age_days", count=days)
    if days < 730:
        return plural("age_months", days // 30)
    return plural("age_years", days // 365)


def ago(value: object) -> str:
    """age() as a <time> element whose datetime is the moment itself; "" when it is not one."""
    text, found = age(value), moment_of(value)
    if text is None or found is None:
        return ""
    return f'<time datetime="{found.isoformat(timespec="seconds")}">{esc(text)}</time>'


# ---------- the frame ----------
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
    sign_in: str | None  # the href of the sign-in (with the page to return to), None when sign-in is not set up
    nav: tuple[tuple[str, str, str], ...]  # (path, text key, icon)
    admin_nav: tuple[tuple[str, str, str], ...]
    logout: str
    home: str
    search: str  # the catalog: where the header search goes
    help: str  # the href of "Get help"
    waiting: int = 0  # guidelines the viewer still has to confirm
    bare: bool = False  # no navigation and no search: sign-in, sign-out and refusals


def nav_html(items: Iterable[tuple[str, str, str]], current: str, waiting: int = 0) -> str:
    """The portal's menu. `items` are (path, text key, icon); `current` is the path of the page it is on; `waiting`
    the guidelines the viewer still has to confirm."""
    links = []
    for path, key, ico in items:
        count = ""
        if key == "nav_guidelines" and waiting:
            count = (f'<span class="count" aria-hidden="true">{waiting}</span>'
                     f'<span class="sr-only">, {esc(t("nav_waiting", count=waiting))}</span>')
        # The page itself, or a page under it (the confirmations under Administration).
        current_attr = (' aria-current="page"' if path == current
                        else ' aria-current="true"' if current.startswith(path + "/") else "")
        links.append(f'<li><a href="{esc(path)}"{current_attr}>{icon(ico)}{esc(t(key))}{count}</a></li>')
    return f'<nav class="nav" aria-label="{esc(t("nav_label"))}"><ul>{"".join(links)}</ul></nav>\n'


def page(chrome: Chrome, current: str, title: str, body: str, search: bool = True) -> str:
    """A whole document. `title` is plain text (the h1, or what the page is); `body` is HTML built by the portal and
    holds the page's one <h1>. `search`: the header search field (not on pages that have their own)."""
    viewer = chrome.viewer
    nav = ""
    home_current = ' aria-current="page"' if current == chrome.home else ""
    if not chrome.bare:
        nav = nav_html(chrome.nav + (chrome.admin_nav if viewer.role == "admin" else ()), current, chrome.waiting)
    if viewer.signed_in:
        who = (f'<span class="hello"><span class="lead">{esc(t("signed_in_lead"))} </span>'
               f'{esc(viewer.name or viewer.sub)}</span>'
               f'<form method="post" action="{esc(chrome.logout)}" data-once>'
               f'<button class="btn sm soft" type="submit">{icon("signout")}{esc(t("sign_out"))}</button></form>')
    elif chrome.sign_in:
        who = f'<a class="btn sm" href="{esc(chrome.sign_in)}">{esc(t("sign_in"))}</a>'
    else:
        who = ""
    # In the footer with a visible label and visible names; hidden without the script, which is what runs it.
    theme = (f'<div class="theme" role="group" aria-labelledby="theme-l" data-js hidden>'
             f'<span id="theme-l" class="theme-l">{esc(t("theme_label"))}</span>'
             + "".join(f'<button type="button" data-theme-set="{value}" aria-pressed="false">{icon(ico)}'
                       f'<span>{esc(t(key))}</span></button>'
                       for value, key, ico in (("system", "theme_system", "monitor"), ("light", "theme_light", "sun"),
                                               ("dark", "theme_dark", "moon")))
             + "</div>")
    head_search = ""
    if search and not chrome.bare:
        head_search = (f'<search class="headsearch"><form method="get" action="{esc(chrome.search)}">'
                       f'{icon("search")}<label class="sr-only" for="head-q">{esc(t("header_search"))}</label>'
                       f'<input type="search" id="head-q" name="q" maxlength="300">'
                       f'<button class="btn sm" type="submit">{esc(t("header_search_button"))}</button></form></search>')
    say = {"copy": t("copy"), "copied": t("copied"), "copy-failed": t("copy_failed"), "copy-code": t("copy_code"),
           "copy-link": t("copy_link"), "done": t("start_status_done"), "todo": t("start_status_todo")}
    data = "".join(f' data-t-{k}="{esc(v)}"' for k, v in say.items())  # data-t-: never a selector the script uses
    return (f'<!DOCTYPE html>\n<html lang="{esc(TEXT["lang"])}" dir="{esc(TEXT["dir"])}">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="referrer" content="same-origin">\n<meta name="color-scheme" content="light dark">\n'
            f'<title>{esc(title)} - {esc(t("site"))}</title>\n<style>{STYLE}</style>\n<script>{SCRIPT}</script>\n'
            f'</head>\n<body{data}>\n{SYMBOLS}\n<a class="skip" href="#main">{esc(t("skip"))}</a>\n'
            f'<header class="wrap">\n<div class="top"><a class="brand" href="{esc(chrome.home)}"{home_current}>{mark()}'
            f'{wordmark(esc(t("site")))}</a>{head_search}<div class="who">{who}</div></div>\n{nav}</header>\n'
            f'<main id="main"><div class="wrap">\n{body}\n</div></main>\n'
            f'<footer><div class="wrap"><p class="help"><a href="{esc(chrome.help)}">{esc(t("footer_help"))}</a></p>'
            f'<p>{esc(t("footer"))}</p>{theme}</div></footer>\n</body>\n</html>\n')


# ---------- pieces ----------
def paragraphs(*texts: str, cls: str = "") -> str:
    attr = f' class="{esc(cls)}"' if cls else ""
    return "".join(f"<p{attr}>{esc(text)}</p>\n" for text in texts)


def pagehead(title: str, *lede: str) -> str:
    """The page's h1 and its lede; `lede` is HTML."""
    return f'<div class="pagehead"><h1>{esc(title)}</h1>{"".join(lede)}</div>\n'


def chip(text: str, cls: str = "", ico: str | None = None, tag: str = "span") -> str:
    """A tag of plain text, with an optional icon."""
    return f'<{tag} class="chip{" " + cls if cls else ""}">{icon(ico) if ico else ""}{esc(text)}</{tag}>'


def breadcrumb(items: Iterable[tuple[str, str | None]]) -> str:
    """(text, href) pairs; the last one is the current page (its href is ignored)."""
    pairs = list(items)
    parts = [f'<li><a href="{href}">{esc(text)}</a></li>' if href is not None and i < len(pairs) - 1
             else f'<li aria-current="page">{esc(text)}</li>' for i, (text, href) in enumerate(pairs)]
    return f'<nav class="crumbs" aria-label="{esc(t("breadcrumb"))}"><ol>{"".join(parts)}</ol></nav>\n'


def state(ico: str, title: str, texts: Iterable[str], actions: str = "", err: bool = False, level: int = 1,
          extra: str = "") -> str:
    """An empty, error or refusal state: an icon in a halo, a heading, sentences, actions (HTML) and `extra` (HTML)."""
    cls = "state err" if err else "state"
    lines = "".join(f"<p>{esc(x)}</p>" for x in texts)
    next_ = f'<div class="next">{actions}</div>' if actions else ""
    return (f'<div class="{cls}"><span class="halo">{icon(ico)}</span><h{level}>{esc(title)}</h{level}>{lines}'
            f'{extra}{next_}</div>\n')


def table(headers: Iterable[str], rows: Iterable[Iterable[str]], caption: str, name: str) -> str:
    """A table of HTML cells (the caller escaped each one) with a caption, in a scroll region a keyboard can reach,
    named by the caption. `name` makes the caption's id unique on the page."""
    head = "".join(f'<th scope="col">{esc(h)}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return (f'<div class="table-wrap" role="region" tabindex="0" aria-labelledby="cap-{name}">'
            f'<table class="list"><caption id="cap-{name}">{esc(caption)}</caption><thead><tr>{head}</tr></thead>'
            f"<tbody>{body}</tbody></table></div>\n")


def post_form(action: str, fields: Mapping[str, str], label: str, cls: str = "btn", ico: str | None = None) -> str:
    """A form that POSTs `fields` (hidden, escaped) to a same-origin path; one submit button."""
    hidden = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in fields.items())
    return (f'<form method="post" action="{esc(action)}" data-once>{hidden}'
            f'<button class="{cls}" type="submit">{icon(ico) if ico else ""}{esc(label)}</button></form>')
