# SPDX-License-Identifier: AGPL-3.0-or-later
"""The administrator page: one self-contained HTML document with one inline style and two inline scripts: the light/dark
choice in <head> (commonbook.ui.THEME_SCRIPT, one choice with the portal) and the page's own.

The server sends it with a Content-Security-Policy that carries the sha256 hash of exactly those elements, so the
page has no inline event handler attributes, no style attributes, no external resource and no eval. All server text is
placed in the DOM with textContent or text nodes only; the skill text is untrusted.

It signs in one of two ways, as GET /admin/api/config says is possible: a pasted bearer token kept in sessionStorage
(sent as an Authorization header, cookies omitted), or the identity provider through the plain link to /admin/login,
after which the browser holds an HttpOnly session cookie the page never reads (requests then send same-origin
cookies and no Authorization header).

The look is the "Front door" design of the portal, from the shared design system commonbook.ui: its stylesheet, then
ADMIN_STYLE with the rules of this page only, in the one style element; its icons and brand mark. Colours follow the
system's light or dark setting, or the choice a person made here or in the portal. With the portal on, page() puts the
portal's own menu in the header and links the brand to its front page. Without JavaScript the page shows a <noscript> text: every view needs the script to sign
in and to load data, and the page holds no data itself.

Every change asks first in one native <dialog> opened with showModal(): its heading is the question, its text the
consequence (aria-labelledby, aria-describedby), focus starts on Cancel, the least destructive choice, Escape closes it,
and focus goes back to the button that opened it (WAI-ARIA APG, modal dialog pattern).

The sections for the AI review, tokens, people, guideline confirmations, administrators and the audit come from accounts_page.py and
are put in where the markers /*ACCOUNTS_STYLE*/, <!--ACCOUNTS_SECTIONS--> and /*ACCOUNTS_SCRIPT*/ stand.
"""

import re

from ..ui import STYLE as SHARED_STYLE
from ..ui import SYMBOLS, THEME_BUTTONS, THEME_SCRIPT, icon, mark, wordmark
from . import accounts_page

# Rules of this page only, after the shared stylesheet (commonbook.ui.STYLE), which holds the tokens, the base rules and
# every component, the admin ones included. A rule here either styles something only this page has or deliberately
# differs from the shared one; each says why when that is not obvious.
ADMIN_STYLE: str = r"""
html{scroll-padding-block-start:1rem}
.brand{margin:0;position:relative}
.btn.danger:hover{background:var(--surface);color:var(--danger);text-decoration:underline}
/* busy: aria-disabled keeps focus on the button; dimmed so it reads as waiting */
.btn[aria-disabled=true],.btn:disabled{opacity:.6;cursor:progress}
input[type=password],select{font:inherit;color:var(--ink);background:var(--surface);border:2px solid var(--field);
  border-radius:var(--r-btn);min-block-size:52px;padding:.6rem 1rem;inline-size:100%}
select{inline-size:auto;max-inline-size:100%}
.hint{margin-block:0 var(--s2)}
.pagehead p{margin:0}
.addr{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center}
.addr input{flex:1 1 16rem;inline-size:auto}
pre.raw{background:var(--code-bg);color:var(--code-ink);border:1px solid var(--line);border-radius:14px;padding:var(--s4) var(--s5);overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.55}
/* the shared table.cards, plus: row names as card titles, long values that break, cells aligned at the top */
table.cards{margin-block-start:var(--s2)}
table.cards th,table.cards td{vertical-align:top;overflow-wrap:break-word}
table.cards .brk{overflow-wrap:anywhere}
table.cards tbody th{min-inline-size:8rem}
table.cards .btn{overflow-wrap:normal}
@container (max-width:44rem){
  table.cards th{display:block}
  table.cards caption{display:block}
  table.cards tbody th,table.cards td{border:0;padding:.2rem 0;display:grid;grid-template-columns:minmax(0,6.5rem) minmax(0,1fr);gap:var(--s3)}
  /* the row's name is the card's title; its column header stays in the table semantics */
  table.cards tbody th{display:block;min-inline-size:0;font-size:var(--t-m);padding-block-end:var(--s1)}
  table.cards td::before{font-weight:400}
}
@media (forced-colors:active){.section{border:2px solid CanvasText}}
@media (prefers-reduced-motion:no-preference){.btn{transition:background-color .15s,border-color .15s}}
"""

# What is shared now: withdraw it, or put back an earlier version. In PAGE at the markers <!--SHARED_SECTION--> and
# /*SHARED_SCRIPT*/.
SHARED_SECTION: str = r"""
  <section id="shared-view" class="section" aria-labelledby="shared-title" tabindex="-1" hidden>
    <h2 id="shared-title"><!--icon:inbox-->Shared skills and MCP servers</h2>
    <p class="hint">What agents can fetch from the shared repository now. Withdraw one, or put back an earlier version. After
      either, agents fetch what is there at once. Searches follow after the next index run: it starts at most 15 minutes
      after the last one ended, unless your setup has another COMMONBOOK_SYNC_INTERVAL. Copies that people installed
      earlier stay on their machines.</p>
    <p class="status" id="shared-status" role="status" aria-live="polite" tabindex="-1"></p>
    <div id="shared"></div>
  </section>
"""

SHARED_SCRIPT: str = r"""
  // ----- what is shared now: withdraw it, or put back an earlier version -----
  var SHARED = "/admin/api/shared";
  var SHARED_WAIT_MS = 90000;  // the server reads or writes every file, and looks again when the storage is slow
  var sharedSerial = 0;
  var shared = {
    view: document.getElementById("shared-view"),
    status: document.getElementById("shared-status"),
    list: document.getElementById("shared")
  };

  function sharedStatus(text, kind) {
    shared.status.textContent = text || "";
    shared.status.className = "status" + (kind ? " " + kind : "");
  }

  function clearShared() {
    sharedSerial++;
    shared.view.hidden = true;
    shared.list.textContent = "";
    sharedStatus("", "");
  }

  function sharedPath(item, what) {
    return SHARED + "/" + encodeURIComponent(item.kind) + "/" + encodeURIComponent(item.name) + "/" + what;
  }

  function sharedLabel(item) { return item.kind === "mcp" ? "MCP server" : "skill"; }

  function validShared(item) {
    return item && typeof item === "object" && typeof item.name === "string" && (item.kind === "skill" || item.kind === "mcp");
  }

  function loadShared() {
    var serial = ++sharedSerial;
    shared.view.hidden = false;
    function show(node) {
      shared.list.textContent = "";
      shared.list.removeAttribute("aria-busy");
      if (node) { shared.list.appendChild(node); }
    }
    if (!shared.list.children.length) { shared.list.appendChild(make("p", "hint", "Loading...")); }
    shared.list.setAttribute("aria-busy", "true");
    request("GET", SHARED).then(function (result) {
      if (serial !== sharedSerial || handleAuth(result.status, result.body)) { return; }
      var body = result.body;
      if (result.status !== 200 || !body || !Array.isArray(body.shared) || !Array.isArray(body.withdrawn)) {
        show(make("p", "error", errorText(result.status, body)));
        return;
      }
      var now = body.shared.filter(validShared), gone = body.withdrawn.filter(validShared);
      show(now.length ? null : make("p", "none", "Nothing is shared yet."));
      if (now.some(function (item) { return item.indexed === null; })) {
        shared.list.appendChild(make("p", "hint", "Commonbook could not check now whether all of these are in the index."));
      }
      now.forEach(function (item) { shared.list.appendChild(renderShared(item, false)); });
      if (gone.length) {
        shared.list.appendChild(make("h3", "", "Withdrawn"));
        gone.forEach(function (item) { shared.list.appendChild(renderShared(item, true)); });
      }
    }, function (err) { if (serial === sharedSerial) { show(make("p", "error", err.message)); } });
  }

  // One skill or MCP server, folded: its versions are asked for when it is opened.
  function renderShared(item, gone) {
    var box = make("details", "handled");
    var summary = make("summary", "");
    summary.appendChild(make(gone ? "h4" : "h3", "", item.name));
    var facts = make("div", "facts");
    facts.appendChild(make("span", "chip", item.kind === "mcp" ? "MCP server" : "Skill"));
    if (gone) {
      var when = make("span", "hint", "withdrawn ");
      when.appendChild(timeNode(item.at, "on an unknown date"));
      facts.appendChild(when);
    } else if (item.indexed === false) {  // null is said once above the list; without the field it is not known
      facts.appendChild(make("span", "chip sun", "Not in the index"));
      facts.appendChild(make("span", "", "People and agents cannot find it. After a recent approval it appears with the " +
        "next sync. Otherwise the sync log says why."));
    }
    summary.appendChild(facts);
    box.appendChild(summary);
    var inside = make("div", "proposal");
    box.appendChild(inside);
    if (!gone) {
      var actions = make("div", "actions");
      var withdraw = actionButton("Withdraw", "btn danger", item.name);
      withdraw.addEventListener("click", function () {
        askConfirm(withdraw, "Withdraw " + item.name + "?", "From then on agents cannot fetch this " + sharedLabel(item) +
          ", and after the next index run they cannot find it either. Copies that people installed stay on their machines. " +
          "A new version of it that waits for approval cannot be approved while it is withdrawn. You can put it back here.",
          "Yes, withdraw", true, function () {
            sharedDo(withdraw, item, "withdraw", { version: String(item.version || "") }, "Withdrew " + item.name +
              ": agents can no longer fetch it. Searches can show it until the next index run.");
          });
      });
      actions.appendChild(withdraw);
      inside.appendChild(actions);
    }
    var earlier = make("div", "");
    inside.appendChild(earlier);
    box.addEventListener("toggle", function () {
      if (box.open && !earlier.children.length) { loadVersions(item, earlier); }
    });
    return box;
  }

  // Fill `target` with what GET `path` answers, or with why there is no answer.
  function sharedInto(path, target, render) {
    target.textContent = "";
    target.appendChild(make("p", "hint", "Loading..."));
    request("GET", path, undefined, SHARED_WAIT_MS).then(function (result) {
      if (!target.isConnected || handleAuth(result.status, result.body)) { return; }
      target.textContent = "";
      if (result.status !== 200 || !result.body) {
        target.appendChild(make("p", "error", errorText(result.status, result.body)));
        return;
      }
      render(result.body);
    }, function (err) {
      target.textContent = "";
      target.appendChild(make("p", "error", err.message));
    });
  }

  function loadVersions(item, target) {
    sharedInto(sharedPath(item, "versions"), target, function (body) {
      var found = (Array.isArray(body.versions) ? body.versions : []).filter(function (v) {
        return v && typeof v === "object" && typeof v.commit === "string";
      });
      target.appendChild(make("h4", "", "Earlier versions"));
      if (!found.length) { target.appendChild(make("p", "none", "There is no earlier version.")); return; }
      var list = make("ul", "");
      var differences = make("div", "");
      found.forEach(function (version) {
        var line = make("li", "");
        line.appendChild(timeNode(version.at, "date unknown"));
        line.appendChild(document.createTextNode(", " + String(version.title || "no title") + " "));
        var look = make("button", "btn sm soft", "Show differences");
        look.type = "button";
        look.setAttribute("aria-label", "Show differences with the version of " + formatDate(version.at) + " of " + item.name);
        look.addEventListener("click", function () { loadChanges(item, version, differences); });
        line.appendChild(look);
        list.appendChild(line);
      });
      target.appendChild(list);
      target.appendChild(differences);
    });
  }

  function loadChanges(item, version, target) {
    sharedInto(sharedPath(item, "changes") + "?commit=" + encodeURIComponent(version.commit), target, function (body) {
      var changes = (Array.isArray(body.changes) ? body.changes : []).filter(function (c) {
        return c && typeof c === "object" && typeof c.path === "string";
      });
      var title = make("h4", "", "Putting back the version of " + formatDate(version.at));
      title.tabIndex = -1;
      target.appendChild(title);
      target.appendChild(make("p", "hint", body.current ?
        "Compared with what is shared now. Lines with + come back, lines with - go away." :
        "It is withdrawn now, so every file comes back."));
      changes.forEach(function (change) { target.appendChild(renderSharedChange(change, item.name)); });
      var same = stringList(body.same), unmarked = stringList(body.unmarked), marked = stringList(body.marked);
      if (same.length) { target.appendChild(make("p", "hint", "Not changed: " + same.join(", "))); }
      if (unmarked.length) {
        target.appendChild(make("p", "hint", "Comes back without its mark as an executable file: " + unmarked.join(", ")));
      }
      if (marked.length) {
        target.appendChild(make("p", "hint", "Stays marked as an executable file, which it was not then: " + marked.join(", ")));
      }
      if (body.problem) {
        target.appendChild(make("p", "error", "This version cannot be put back: " + String(body.problem) + "."));
      } else if (!changes.length) {
        target.appendChild(make("p", "none", "This version has the same files as what is shared now."));
      } else {
        var actions = make("div", "actions");
        var restore = actionButton("Put back this version", "btn", item.name);
        restore.addEventListener("click", function () {
          askConfirm(restore, "Put back this version of " + item.name + "?", "The files become what this page shows (commit " +
            version.commit.slice(0, 12) + "), as a new commit. If something changed since, the server refuses. Agents can " +
            "fetch it at once and find it after the next index run.", "Yes, put back", false, function () {
              sharedDo(restore, item, "restore", { commit: version.commit, version: String(body.current || "") },
                "Put back " + item.name + ": agents can fetch this version now. Searches follow after the next index run.");
            });
        });
        actions.appendChild(restore);
        target.appendChild(actions);
      }
      title.focus();
    });
  }

  function renderSharedChange(change, name) {
    var details = fileBox(change.path, true, change.change);
    if (typeof change.old !== "string" || typeof change.new !== "string") {
      details.appendChild(make("p", "hint", "This file is not shown: it is not text, it is too long, or this version was refused unread. A file that is " +
        "not text is not checked for private details either."));
      return details;
    }
    var pre = renderDiff(change.old, change.new);
    pre.tabIndex = 0;
    pre.setAttribute("aria-label", "Changes in " + change.path + " of " + name);
    details.appendChild(pre);
    return details;
  }

  function sharedDo(trigger, item, what, payload, done) {
    setBusy(trigger, true);
    sharedStatus("Working on " + item.name + "...", "");
    function failed(why) {
      setBusy(trigger, false);
      sharedStatus(why, "bad");
      if (focusable(trigger)) { trigger.focus(); }
    }
    request("POST", sharedPath(item, what), payload, SHARED_WAIT_MS).then(function (result) {
      if (handleAuth(result.status, result.body)) { return; }
      if (result.status !== 200 || !result.body || result.body.ok !== true) {
        failed(errorText(result.status, result.body));
        return;
      }
      sharedStatus(done + (result.body.note ? " " + String(result.body.note) : ""), result.body.note ? "bad" : "ok");
      shared.status.focus();
      loadShared();
      if (config.accounts) { loadAudit(); }
    }, function (err) { failed(err.message); });
  }
"""

PAGE: str = r"""<!doctype html>
<html lang="en" dir="ltr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta name="color-scheme" content="light dark">
<title>Commonbook administration</title>
<script>/*THEME_SCRIPT*/</script>
<style>
/*SHARED_STYLE*/
/*ADMIN_STYLE*/
/* ----- the admin page ----- */
main{padding-block:var(--s2) var(--s8)}
.who-name{margin:0;color:var(--ink-2);overflow-wrap:anywhere}
.pagehead .who-line{display:none;margin:0 0 var(--s3);color:var(--ink-2);font-size:var(--t-s);font-weight:600;overflow-wrap:anywhere}
#refresh{gap:.4rem;position:relative}
.brand{position:relative}
#refresh .i{inline-size:1.1rem;block-size:1.1rem}
/* A phone: the header stays one row. The wordmark and the Refresh label become visually hidden (still read out),
   and the name moves to the line under the heading. */
@media (max-width:30rem){
  .top{flex-wrap:nowrap;gap:var(--s2)}
  .who{flex-wrap:nowrap;gap:var(--s2)}
  .wordmark,#refresh .lbl{position:absolute;inline-size:1px;block-size:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
  .who-name{display:none}
  .pagehead .who-line{display:block}
  #refresh{min-inline-size:44px;justify-content:center;padding-inline:.6rem}}
.noscript{background:var(--sun);border-radius:var(--r-card);padding:var(--s5);margin-block-end:var(--s6)}
.noscript h2{font-size:var(--t-xl);margin-block-end:var(--s2)}
.noscript p:last-child{margin:0}
.adminnav{display:block;margin:0}  /* the list inside carries the layout */
.adminnav ul{list-style:none;display:flex;flex-wrap:wrap;gap:var(--s2);margin:0 0 var(--s6);padding:0}
.adminnav a{display:inline-flex;gap:.4rem;align-items:center;padding:.5rem 1rem;border-radius:var(--r-pill);border:1px solid var(--line);
  background:var(--surface);color:var(--ink);text-decoration:none;font-weight:600;font-size:var(--t-s);min-block-size:44px}
.adminnav a:hover{border-color:var(--accent)}
/* On a phone the navigation stays one row that scrolls sideways, instead of wrapping into many rows. The padding
   keeps the focus ring inside the scrolling box. */
@media (max-width:40rem){
  .adminnav ul{flex-wrap:nowrap;overflow-x:auto;gap:var(--s1);padding:6px 2.5rem 6px 6px;margin-inline:-6px;margin-block-end:var(--s4);
    mask-image:linear-gradient(to right,black calc(100% - 2.5rem),transparent);
    scroll-snap-type:x proximity;scroll-padding-inline:6px 2.5rem;scrollbar-width:thin}
  .adminnav li{flex:none;scroll-snap-align:start}
  .adminnav a{position:relative}  /* keeps the hidden ", 3" of a count inside the scrolling row */
  .adminnav a{padding:.4rem .75rem;white-space:nowrap}}
.dotn{display:inline-grid;place-items:center;min-inline-size:1.5rem;block-size:1.5rem;border-radius:var(--r-pill);background:var(--teal-tint);color:var(--ink);font-size:.8rem;font-weight:700;padding-inline:.35rem}
.dotn.sun{background:var(--sun);color:var(--sun-ink)}
.dotn.sun.zero{background:var(--teal-tint);color:var(--ink)}
.section{background:var(--surface);border:1px solid var(--line);border-radius:var(--r-band);padding:clamp(var(--s4),3.5vw,var(--s6));margin-block-end:var(--s6);container-type:inline-size;scroll-margin-block-start:1rem}
.section>h2{display:flex;gap:var(--s3);align-items:center;font-size:var(--t-2xl);margin-block-end:var(--s2)}
.section>h2 .i{inline-size:1.75rem;block-size:1.75rem;color:var(--accent)}
.section h3{font-size:var(--t-l);font-family:var(--sans);margin-block:var(--s5) var(--s2)}
.signin-box{max-inline-size:36rem}
#oidc-signin:not([hidden])+#token-signin{margin-block-start:var(--s5);padding-block-start:var(--s4);border-block-start:1px solid var(--line)}
#signin-error{margin-block:var(--s3) 0}
#signin-error:empty{margin:0}
/* main takes focus only as the skip link's target; a ring around the whole page says nothing */
main:focus{outline:none}
.status{min-block-size:1.6rem;margin:var(--s2) 0 var(--s3);overflow-wrap:anywhere}
.status:empty{min-block-size:0;margin:0}
/* a message of a section stays in view while the section is longer than the window */
.section>.status:not(:empty){position:sticky;inset-block:0;z-index:1;background:var(--surface);padding-block:var(--s2)}
.reviewing{margin-block:var(--s3);max-inline-size:34rem}
.reviewing progress{display:block;inline-size:100%;block-size:.6rem;accent-color:var(--accent)}
.reviewing p{margin-block:0 var(--s2)}
.elapsed{font-variant-numeric:tabular-nums}
.status.ok{color:var(--ok);font-weight:600}
.status.bad,.error{color:var(--danger);font-weight:600;overflow-wrap:anywhere}
.note{background:var(--sun);color:var(--ink);border-radius:var(--r-btn);padding:var(--s3) var(--s4);margin-block-end:var(--s5)}
.note:empty{display:none}
.none{color:var(--ink-2);margin:var(--s2) 0}
.proposal{border:1px solid var(--line);border-radius:var(--r-card);padding:var(--s5);margin-block-start:var(--s4)}
.proposal h3{font-size:var(--t-xl);margin:0;overflow-wrap:anywhere}
.proposal h4{font-size:var(--t-m);font-family:var(--sans);margin-block:var(--s4) var(--s2)}
.proposal .summary{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:baseline;margin-block:var(--s2) var(--s3)}
.proposal .summary .hint{margin:0;line-height:1.4}
.proposal pre.raw{margin:0}  /* in full: no text above Approve is hidden in a box that scrolls */
.proposal .filehead{display:flex;flex-wrap:wrap;gap:0 var(--s2);align-items:baseline;margin-block:var(--s4) var(--s2)}
.proposal .filehead h4{margin:0}
.proposal .lines{color:var(--ink-2);font-size:var(--t-s);white-space:nowrap}
.proposal .musts{margin-block:0 var(--s3);font-weight:600;overflow-wrap:anywhere}
.proposal details.file{margin-block-start:var(--s4)}
.proposal details.file>summary{cursor:pointer;margin-block-end:var(--s2)}
.proposal details.file>summary h4{display:inline;margin:0;font-family:var(--mono);overflow-wrap:anywhere}
.proposal details.file>summary .chip{margin-inline-start:var(--s2)}
.proposal .update{margin-block:var(--s4) 0}
.proposal .diff span{display:block}
.proposal .diff .add{font-weight:700;border-inline-start:3px solid currentColor;padding-inline-start:var(--s2)}
.proposal .diff .del{opacity:.75;border-inline-start:3px dotted currentColor;padding-inline-start:var(--s2)}
.proposal .diff .same,.proposal .diff .gap{padding-inline-start:calc(var(--s2) + 3px)}
.proposal .diff .gap{font-style:italic}
.proposal ul{padding-inline-start:1.25rem}
.proposal h5{font-size:var(--t-m);font-family:var(--sans);margin-block:var(--s4) var(--s2)}
.proposal .preview li{margin-block-end:var(--s2);overflow-wrap:anywhere}
.proposal .preview li .hint{margin:0}
.handled{border-block-start:1px solid var(--line)}
.handled>summary{cursor:pointer;padding-block:var(--s3)}
.handled>summary h3{display:inline;font-size:var(--t-m);margin:0;overflow-wrap:anywhere}
.handled>summary .facts{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:baseline;margin-block-start:var(--s2)}
.handled>summary h4{font-size:var(--t-m);font-family:var(--sans);display:inline;margin:0;overflow-wrap:anywhere}
.handled>.proposal{margin-block:0 var(--s4)}
.handled .answer{padding-block-end:var(--s4);max-inline-size:44rem}
.handled .answer h4{font-size:var(--t-m);font-family:var(--sans);margin-block:0 var(--s2)}
.handled .answer ul{padding-inline-start:1.25rem}
.actions{display:flex;flex-wrap:wrap;gap:var(--s2);align-items:center;margin-block:var(--s4) 0}
td .actions{margin:0}
dialog{border:0;border-radius:var(--r-card);padding:clamp(var(--s5),4vw,var(--s6));background:var(--surface);color:var(--ink);
  inline-size:min(34rem,calc(100% - 2rem));box-shadow:0 20px 50px -20px color-mix(in srgb,var(--ink) 55%,transparent)}
dialog::backdrop{background:color-mix(in srgb,#000 45%,transparent)}
dialog h2{font-size:var(--t-xl);margin-block-end:var(--s3);overflow-wrap:anywhere}
dialog p{margin:0;overflow-wrap:anywhere}
dialog .actions{margin-block-start:var(--s5)}
.reason{margin-block-start:var(--s4)}
.reason input{inline-size:100%}
@media print{.skip,.who,.adminnav,dialog,.actions,form{display:none}.section{border:1px solid;break-inside:avoid}}
/*ACCOUNTS_STYLE*/
</style>
</head>
<body>
<!--SYMBOLS-->
<a class="skip" href="#main">Skip to the content</a>
<header class="wrap">
<div class="top">
  <!--BRAND-->
  <div class="who" id="session-bar" hidden>
    <p class="who-name" id="who"></p>
    <button type="button" class="btn sm soft" id="refresh"><!--icon:refresh--><span class="lbl">Refresh</span></button>
    <button type="button" class="btn sm soft" id="signout">Sign out</button>
  </div>
</div>
<!--PORTAL_NAV-->
</header>
<main class="wrap" id="main" tabindex="-1">
  <div class="pagehead">
    <h1>Commonbook administration</h1>
    <p class="who-line" id="who-line"></p>
    <p>Proposals to review, the AI review, agent tokens, people and their roles, guideline confirmations and what changed.</p>
  </div>
  <noscript><div class="noscript">
    <h2>This page needs JavaScript</h2>
    <p>The administration page signs you in and loads proposals, tokens and people from the server with a small script
      that is part of this page; the page itself holds no data. Turn on JavaScript for this site and reload the page.</p>
    <p>Without it, agents keep working, and the portal's pages for people work without JavaScript at /portal, if your
      organisation has turned the portal on.</p>
  </div></noscript>
  <p class="note" id="session-note" role="status"></p>
  <section id="signin-view" class="section signin-box" aria-labelledby="signin-title" hidden>
    <h2 id="signin-title" tabindex="-1"><!--icon:lock-->Sign in</h2>
    <div id="oidc-signin" hidden>
      <p class="hint">Sign in with your organisation's account. Only administrators get in.</p>
      <div class="actions"><a class="btn" id="oidc-link" href="/admin/login">Sign in with your identity provider</a></div>
    </div>
    <div id="token-signin" hidden>
      <p class="hint">Paste your Commonbook token. It is kept in this browser tab only
        and is gone when you close it or sign out.</p>
      <!-- autocomplete stays off on purpose: a password manager would keep an administrator token beyond this tab. -->
      <form id="signin-form" autocomplete="off">
        <label class="lab" for="token">Commonbook token</label>
        <input type="password" id="token" name="token" autocomplete="off" spellcheck="false" required
          aria-describedby="signin-error">
        <div class="actions"><button type="submit" class="btn" id="signin-button">Sign in</button></div>
      </form>
    </div>
    <p class="error" id="signin-error" role="alert" tabindex="-1"></p>
  </section>
  <nav class="adminnav" id="section-nav" aria-label="Sections of this page" hidden>
    <ul>
      <li><a href="#list-view">Proposals <span class="dotn sun" id="count-proposals" hidden></span></a></li>
      <li><a href="#handled-view">Handled</a></li>
      <li><a href="#shared-view">Shared</a></li>
      <li id="nav-review" hidden><a href="#review-view">AI review</a></li>
      <li id="nav-tokens" hidden><a href="#tokens-view">Tokens <span class="dotn" id="count-tokens" hidden></span></a></li>
      <li id="nav-people" hidden><a href="#people-view">People <span class="dotn" id="count-people" hidden></span></a></li>
      <li id="nav-confirmations" hidden><a href="#confirmations-view">Confirmations</a></li>
      <li id="nav-admins" hidden><a href="#admins-view">Administrators</a></li>
      <li id="nav-audit" hidden><a href="#audit-view">Audit</a></li>
    </ul>
  </nav>
  <section id="list-view" class="section" aria-labelledby="list-title" tabindex="-1" hidden>
    <h2 id="list-title"><!--icon:inbox-->Proposals waiting for review</h2>
    <p class="hint">Skills and MCP servers that agents shared. Read the text, then approve or reject it.</p>
    <p class="status" id="status" role="status" aria-live="polite" tabindex="-1"></p>
    <p class="sr-only" id="preview-status" role="status"></p>
    <p id="loading" class="hint" hidden>Loading proposals...</p>
    <p id="empty" class="none" hidden>No proposals waiting. New ones appear here when an agent shares a skill or an MCP server.</p>
    <p id="list-error" class="error" role="alert" hidden></p>
    <div id="proposals"></div>
  </section>
  <section id="handled-view" class="section" aria-labelledby="handled-title" tabindex="-1" hidden>
    <h2 id="handled-title"><!--icon:inbox-->Handled proposals</h2>
    <p class="hint">The newest 50 proposals that were approved or rejected. Open one to read its AI review.</p>
    <div id="handled"></div>
  </section>
<!--SHARED_SECTION-->
<!--ACCOUNTS_SECTIONS-->
</main>
<footer><div class="wrap"><!--THEME_BUTTONS--></div></footer>
<dialog id="confirm-dialog" aria-labelledby="confirm-title" aria-describedby="confirm-text">
  <h2 id="confirm-title"></h2>
  <p id="confirm-text"></p>
  <div class="reason" id="confirm-reason-box" hidden>
    <label class="lab" for="confirm-reason">Reason (optional)</label>
    <input type="text" id="confirm-reason" maxlength="300" autocomplete="off" aria-describedby="confirm-reason-hint">
    <p class="hint" id="confirm-reason-hint">The agent that proposed it can read this.</p>
  </div>
  <div class="actions">
    <button type="button" class="btn" id="confirm-yes">Yes</button>
    <button type="button" class="btn soft" id="confirm-cancel">Cancel</button>
  </div>
</dialog>
<script>
(function () {
  "use strict";

  var API = "/admin/api/proposals";
  var CONFIG = "/admin/api/config";
  var ME = "/admin/api/me";
  var LOGOUT = "/admin/logout";
  var LOGIN = "/admin/login";
  var PORTAL_CONFIRMATIONS = "/portal/admin/confirmations";
  var NOT_ADMIN = "this token is not an administrator";  // the server's 403 text for a token that is no administrator
  var KEY = "commonbook-admin-token";
  var TIMEOUT_MS = 30000;
  var WARN_MS = 5 * 60 * 1000;  // a session that ends within this time is announced, with a way to sign in again

  // How this tab is signed in: "token" (a bearer token from sessionStorage), "oidc" (the session cookie the
  // identity provider sign-in left; HttpOnly, so this page never sees it) or "" (not signed in).
  var mode = "";
  var config = { oidc: false, tokens: false, accounts: false, portal: false };

  var el = {
    bar: document.getElementById("session-bar"),
    who: document.getElementById("who"),
    whoLine: document.getElementById("who-line"),
    refresh: document.getElementById("refresh"),
    signout: document.getElementById("signout"),
    sessionNote: document.getElementById("session-note"),
    signinView: document.getElementById("signin-view"),
    signinTitle: document.getElementById("signin-title"),
    oidcSignin: document.getElementById("oidc-signin"),
    tokenSignin: document.getElementById("token-signin"),
    signinForm: document.getElementById("signin-form"),
    signinButton: document.getElementById("signin-button"),
    token: document.getElementById("token"),
    signinError: document.getElementById("signin-error"),
    nav: document.getElementById("section-nav"),
    listView: document.getElementById("list-view"),
    status: document.getElementById("status"),
    previewStatus: document.getElementById("preview-status"),
    loading: document.getElementById("loading"),
    empty: document.getElementById("empty"),
    listError: document.getElementById("list-error"),
    proposals: document.getElementById("proposals"),
    handledView: document.getElementById("handled-view"),
    handled: document.getElementById("handled"),
    dialog: document.getElementById("confirm-dialog"),
    dialogTitle: document.getElementById("confirm-title"),
    dialogText: document.getElementById("confirm-text"),
    dialogReasonBox: document.getElementById("confirm-reason-box"),
    dialogReason: document.getElementById("confirm-reason"),
    dialogYes: document.getElementById("confirm-yes"),
    dialogCancel: document.getElementById("confirm-cancel")
  };

  function getToken() {
    try { return window.sessionStorage.getItem(KEY) || ""; } catch (e) { return ""; }
  }
  function setToken(value) {
    try {
      if (value) { window.sessionStorage.setItem(KEY, value); } else { window.sessionStorage.removeItem(KEY); }
    } catch (e) { /* storage unavailable: the token then lives only in the request that uses it */ }
  }

  function make(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  function setStatus(text, kind) {
    el.status.textContent = text || "";
    el.status.className = "status" + (kind ? " " + kind : "");
  }

  // Whether `node` is in the page and not inside something hidden, so it can take focus.
  function focusable(node) {
    return !!node && document.body.contains(node) && !node.closest("[hidden]");
  }

  // A button that is working on a request: announced as unavailable and ignoring clicks, but still focusable, so
  // focus does not drop to the page when it was on that button.
  function setBusy(button, busy) {
    if (busy) { button.setAttribute("aria-disabled", "true"); } else { button.removeAttribute("aria-disabled"); }
  }
  function isBusy(button) { return button.getAttribute("aria-disabled") === "true"; }

  // ----- the confirmation dialog -----
  var pending = null;
  var returnTo = null;

  // Ask before a change: `title` is the question, `text` what follows from it, `yes` the label of the button that
  // does it, `danger` its style, `run` what it does. Focus starts on Cancel and comes back to `trigger` on close.
  // With `reason` the dialog also has a field for a reason, and `run` gets what was typed.
  function askConfirm(trigger, title, text, yes, danger, run, reason) {
    if (isBusy(trigger) || el.dialog.open) { return; }
    pending = run;
    returnTo = trigger;
    el.dialogTitle.textContent = title;
    el.dialogText.textContent = text;
    el.dialogReasonBox.hidden = !reason;
    el.dialogReason.value = "";
    el.dialogYes.textContent = yes;
    el.dialogYes.className = "btn" + (danger ? " danger" : "");
    if (typeof el.dialog.showModal === "function") { el.dialog.showModal(); } else { el.dialog.setAttribute("open", ""); }
    el.dialogCancel.focus();
  }

  function afterClose() {
    var back = returnTo;
    returnTo = null;
    pending = null;
    if (focusable(back)) { back.focus(); }
  }

  function closeDialog() {
    if (typeof el.dialog.close === "function") {
      el.dialog.close();  // fires "close", which runs afterClose
    } else {
      el.dialog.removeAttribute("open");
      afterClose();
    }
  }

  el.dialog.addEventListener("close", afterClose);
  el.dialogCancel.addEventListener("click", closeDialog);
  el.dialogYes.addEventListener("click", function () {
    var run = pending;
    closeDialog();
    if (run) { run(el.dialogReason.value.trim()); }
  });

  // ----- dates: one format everywhere, "18 Dec 2026, 10:00 UTC" -----
  var DATE = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit",
    minute: "2-digit", hour12: false, timeZone: "UTC" });
  var CLOCK = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "UTC" });

  function formatDate(value) {
    var date = new Date(value);
    if (typeof value !== "string" || isNaN(date.getTime())) { return String(value); }
    return DATE.format(date) + " UTC";
  }

  // A <time> element for a moment from the server, or a text node with `otherwise` when it is not a date.
  function timeNode(value, otherwise) {
    var date = new Date(value);
    if (typeof value !== "string" || !value || isNaN(date.getTime())) { return document.createTextNode(otherwise); }
    var node = make("time", "", DATE.format(date) + " UTC");
    node.dateTime = date.toISOString();
    return node;
  }

  // ----- the section navigation and its counts -----
  function setCount(name, value) {
    var node = document.getElementById("count-" + name);
    if (!node) { return; }
    node.textContent = "";
    if (typeof value !== "number") { node.hidden = true; return; }
    node.appendChild(make("span", "sr-only", ", "));
    node.appendChild(document.createTextNode(String(value)));
    node.classList.toggle("zero", value === 0);  // nothing waiting: no warm colour
    node.hidden = false;
  }

  function showPortalLink() {
    if (!config.portal) { return; }
    var where = document.getElementById("confirm-portal");
    where.textContent = "Every confirmation, and all of them as a CSV file, are on ";
    var page = make("a", "", "the portal's confirmations page");
    page.href = PORTAL_CONFIRMATIONS;
    where.appendChild(page);
    where.appendChild(document.createTextNode(", with the same counts."));
  }

  // ----- the end of a session from the identity provider: a warning first, then the sign-in -----
  var sessionTimers = [];

  function clearSession() {
    sessionTimers.forEach(function (timer) { window.clearTimeout(timer); });
    sessionTimers = [];
    el.sessionNote.textContent = "";
  }

  function warnSession(ends) {
    el.sessionNote.textContent = "";
    el.sessionNote.appendChild(document.createTextNode("Your session ends at " + CLOCK.format(ends) + " UTC. " +
      "To keep working, sign in again before then. A new token shown on this page cannot be shown again after you " +
      "leave it. "));
    var again = make("a", "", "Sign in again");
    again.href = LOGIN;
    el.sessionNote.appendChild(again);
  }

  function scheduleSession(expires) {
    clearSession();
    if (typeof expires !== "number" || !isFinite(expires)) { return; }
    var ends = new Date(expires * 1000);
    var left = ends.getTime() - Date.now();
    if (left > WARN_MS) {
      sessionTimers.push(window.setTimeout(function () { warnSession(ends); }, left - WARN_MS));
    } else if (left > 0) {
      warnSession(ends);
    }
    // When the time is up, ask the server: its 401 brings the sign-in back, with focus on it.
    sessionTimers.push(window.setTimeout(function () {
      request("GET", ME).then(function (result) { handleAuth(result.status, result.body); }, function () {});
    }, Math.max(left, 0) + 1000));
  }

  // ----- views -----
  function showSignIn(message) {
    mode = "";
    clearSession();
    if (el.dialog.open) { returnTo = null; closeDialog(); }
    el.listView.hidden = true;
    el.nav.hidden = true;
    clearAccounts();
    clearHandled();
    clearShared();
    el.proposals.textContent = "";
    el.bar.hidden = true;
    el.who.textContent = "";
    el.whoLine.textContent = "";
    el.signinView.hidden = false;
    el.oidcSignin.hidden = !config.oidc;
    el.tokenSignin.hidden = !config.tokens;
    el.signinError.textContent = message || "";
    el.token.value = "";
    // Focus never stays on a button that just disappeared: the token field, else the message, else the heading.
    if (config.tokens) { el.token.focus(); } else if (message) { el.signinError.focus(); } else { el.signinTitle.focus(); }
  }

  function showList(who) {
    el.signinView.hidden = true;
    el.listView.hidden = false;
    el.handledView.hidden = false;
    el.nav.hidden = false;
    el.bar.hidden = false;
    // The header shows the name on a wide screen, the line under the heading on a narrow one; only one is displayed.
    [el.who, el.whoLine].forEach(function (node) {
      node.textContent = "";
      if (who.name) {
        node.appendChild(make("span", "who-pre", "Signed in as "));
        node.appendChild(document.createTextNode(who.name));
      } else {
        node.textContent = who.text;
      }
    });
    showPortalLink();
  }

  function errorText(status, body) {
    if (body && typeof body.error === "string" && body.error) { return body.error; }
    if (status === 404) { return "It no longer exists."; }
    if (status === 409) { return "It cannot be done as things are now."; }
    if (status === 502 || status === 503) { return "Storage is not reachable. Try again later."; }
    return "The server answered with status " + status + ".";
  }

  // Resolves to {status, body, text}; rejects with Error(message) when the request itself failed. With a token the
  // request carries it and no cookie; otherwise it carries the same-origin session cookie, if the browser has one.
  // It may take `wait` milliseconds, TIMEOUT_MS without it.
  function request(method, path, payload, wait) {
    var controller = new AbortController();
    var timer = window.setTimeout(function () { controller.abort(); }, wait || TIMEOUT_MS);
    var headers = { "Accept": "application/json", "Content-Type": "application/json" };
    if (mode === "token") { headers["Authorization"] = "Bearer " + getToken(); }
    return window.fetch(path, {
      method: method,
      headers: headers,
      body: payload === undefined ? undefined : JSON.stringify(payload),
      credentials: mode === "token" ? "omit" : "same-origin",
      cache: "no-store",
      signal: controller.signal
    }).then(function (response) {
      return response.text().then(function (text) {
        var body = null;
        try { body = text ? JSON.parse(text) : null; } catch (e) { body = null; }
        return { status: response.status, body: body, text: text };
      });
    }, function (err) {
      if (err && err.name === "AbortError") { throw new Error("The server did not answer in time."); }
      throw new Error("The server could not be reached.");
    }).then(function (result) {
      window.clearTimeout(timer);
      return result;
    }, function (err) {
      window.clearTimeout(timer);
      throw err;
    });
  }

  // Returns true when the response was an auth failure and the page went back to sign-in. Only the server's own
  // not-an-administrator answer counts as such; any other 403 (a refused Origin, say) keeps the session and its text
  // is shown where the request was made.
  function handleAuth(status, body) {
    var viaToken = mode === "token";
    // The page asks for several lists at once. The first refusal brought the sign-in back and said why; the others
    // must not replace that.
    if (!mode && (status === 401 || status === 403)) { return true; }
    if (status === 401) {
      setToken("");
      showSignIn(viaToken ? "This token was not accepted." : "Your session has ended. Sign in again.");
      return true;
    }
    if (status === 403 && body && body.error === NOT_ADMIN) {
      setToken("");
      showSignIn("This token is not an administrator.");
      return true;
    }
    return false;
  }

  function addList(card, title, items, emptyText, level) {
    card.appendChild(make(level || "h3", "", title));
    if (!items.length) { card.appendChild(make("p", "none", emptyText)); return; }
    var list = make("ul", "");
    items.forEach(function (item) { list.appendChild(make("li", "", item)); });
    card.appendChild(list);
  }

  function stringList(value) {
    if (!Array.isArray(value)) { return []; }
    return value.map(function (item) { return String(item); });
  }

  // ----- proposals -----
  // On a waiting proposal `running` is true or false; the list of handled ones leaves it out.
  function renderReview(card, review, running) {
    card.appendChild(make("h4", "", "AI review"));
    if (running && !review) { return; }
    if (!review || typeof review !== "object") {
      card.appendChild(make("p", "none", "No AI review"));
      return;
    }
    var line = make("p", "");
    line.appendChild(document.createTextNode("Verdict: "));
    line.appendChild(make("strong", "", String(review.verdict)));
    card.appendChild(line);
    if (running !== undefined) {
      card.appendChild(make("p", "hint", "This is the opinion of an AI model. It can be wrong, so read every file yourself."));
    }
    if (review.summary) { card.appendChild(make("p", "", review.summary)); }
    var points = stringList(review.points);
    if (points.length) {
      var list = make("ul", "");
      points.forEach(function (point) { list.appendChild(make("li", "", point)); });
      card.appendChild(list);
    }
  }

  // "Skill · proposed 18 Dec 2026, 10:00 UTC (id 7) · AI review: doubt · 2 findings", so the queue scans.
  // Nothing in it has the colour of success: neither the AI nor the automatic checks can say that a proposal is safe.
  function summaryLine(proposal, isMcp) {
    var line = make("p", "summary");
    line.appendChild(make("span", "chip", isMcp ? "MCP server" : "Skill"));
    if (proposal.update) { line.appendChild(make("span", "chip sun", "New version")); }
    var when = make("span", "hint");
    when.appendChild(document.createTextNode("proposed "));
    when.appendChild(timeNode(proposal.created, String(proposal.created)));
    when.appendChild(document.createTextNode(" (id " + String(proposal.id) + ")"));
    line.appendChild(when);
    var verdict = proposal.review && typeof proposal.review === "object" ? String(proposal.review.verdict) : "";
    var ai = proposal.review_state ? proposal.review_state.state : "";
    line.appendChild(ai === "running" ? make("span", "chip line", "AI is reading") :
      ai === "failed" && !verdict ? make("span", "chip sun", "AI review failed") :
      make("span", verdict && verdict !== "ok" ? "chip sun" : "chip line",
        verdict ? "AI review: " + verdict : "No AI review"));
    var findings = stringList(proposal.checks).length;
    line.appendChild(make("span", findings ? "chip sun" : "chip line",
      findings === 1 ? "1 finding" : findings ? findings + " findings" :
        "Checked only for private details and secrets: none found"));
    return line;
  }

  // The automatic checks: patterns for private details and secrets in every text and path, and whether the index can use
  // the text (share.py: findings, _unusable). With and without findings it says what they did not look at.
  function renderChecks(card, proposal) {
    addList(card, "Automatic checks", stringList(proposal.checks),
      "No private details or secrets found in the text and file names shown here.", "h4");
    card.appendChild(make("p", "hint", "These checks look for known patterns only, such as keys, passwords, e-mail addresses, " +
      "private IP addresses and home folders. What this " + sharedLabel(proposal) + " does was not checked."));
  }

  // ----- the facts a reviewer must not miss (share.py, _facts): what is there, never whether it is good or bad -----
  function amount(items, one, many) { return items.length + " " + (items.length === 1 ? one : many); }

  // Each fact as {line, for the top of the card; says, for the sentence in the dialog; has: whether that goes after "has"}.
  function factsOf(proposal) {
    var facts = proposal.facts || {}, scripts = stringList(facts.scripts), marked = stringList(facts.executable), agents = stringList(facts.agents);
    var fresh = proposal.update ? "new or changed " : "", found = [], count;
    if (scripts.length) {
      count = amount(scripts, fresh + "script", fresh + "scripts");
      found.push({ line: count + ": " + scripts.join(", "), says: count, has: true });
    }
    if (marked.length) {
      count = amount(marked, fresh + "file", fresh + "files") + " marked as executable";
      found.push({ line: count + ": " + marked.join(", "), says: count, has: true });
    }
    if (agents.length) {
      count = amount(agents, fresh + "agent", fresh + "agents");
      found.push({ line: count + ": " + agents.join(", "), says: count, has: true });
    }
    stringList(facts.connects).concat(stringList(facts.powers)).forEach(function (line) {
      found.push({ line: line, says: line.charAt(0).toLowerCase() + line.slice(1) });
    });
    if (proposal.kind === "mcp" && Array.isArray(proposal.connection) && !proposal.connection.length) {
      found.push({ line: "The server.json breaks a rule, so what it connects to or starts is not shown",
        says: "a server.json that breaks a rule, so what it connects to or starts is not shown", has: true });
    }
    if (proposal.kind === "mcp" && proposal.connection === null) {
      found.push({ line: "No server.json: only the text of MCP.md can say what it connects to or starts",
        says: "no server.json, so only the text of MCP.md can say what it connects to or starts", has: true });
    }
    return found;
  }

  function renderFacts(card, proposal) {
    var facts = factsOf(proposal);
    if (!facts.length) { return; }
    var list = make("ul", "musts");
    list.setAttribute("aria-label", "What to know before you decide");
    facts.forEach(function (fact) { list.appendChild(make("li", "", fact.line)); });
    card.appendChild(list);
  }

  function factsSentence(proposal) {
    var facts = factsOf(proposal), does = [];
    var has = facts.filter(function (fact) { return fact.has; }).map(function (fact) { return fact.says; });
    if (has.length) { does.push("has " + has.join(" and ")); }
    facts.forEach(function (fact) { if (!fact.has) { does.push(fact.says); } });
    if (!does.length) { return ""; }
    return " This " + (proposal.update ? "new version of the " : "") + sharedLabel(proposal) + " " +
      (does.length > 1 ? does.slice(0, -1).join(", ") + " and " : "") + does[does.length - 1] + ".";
  }

  // ----- a new version of a shared skill, as differences -----
  // The lines of two texts as [" " | "-" | "+", line], by Myers' algorithm. Past DIFF_EDITS changed lines the rest is
  // shown as removed and added whole: longer, never wrong, and no text can keep the browser busy.
  var DIFF_EDITS = 600;
  var DIFF_CONTEXT = 3;
  function diffLines(oldText, newText) {
    var a = oldText === "" ? [] : oldText.split("\n");
    var b = newText === "" ? [] : newText.split("\n");
    var start = 0, endA = a.length, endB = b.length;
    while (start < endA && start < endB && a[start] === b[start]) { start++; }
    while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA--; endB--; }
    function mark(sign, lines) { return lines.map(function (line) { return [sign, line]; }); }
    return mark(" ", a.slice(0, start)).concat(diffMiddle(a.slice(start, endA), b.slice(start, endB), mark),
      mark(" ", a.slice(endA)));
  }

  function diffMiddle(a, b, mark) {
    var n = a.length, m = b.length, most = Math.min(n + m, DIFF_EDITS), trace = [], v = { 1: 0 }, d, k, x, y, found = false;
    for (d = 0; d <= most && !found; d++) {
      trace.push(Object.assign({}, v));
      for (k = -d; k <= d; k += 2) {
        x = k === -d || (k !== d && v[k - 1] < v[k + 1]) ? v[k + 1] : v[k - 1] + 1;
        y = x - k;
        while (x < n && y < m && a[x] === b[y]) { x++; y++; }
        v[k] = x;
        if (x >= n && y >= m) { found = true; break; }
      }
    }
    if (!found) { return mark("-", a).concat(mark("+", b)); }
    var out = [];
    x = n; y = m;
    for (d = trace.length - 1; d >= 0; d--) {
      v = trace[d];
      k = x - y;
      var before = k === -d || (k !== d && v[k - 1] < v[k + 1]) ? k + 1 : k - 1;
      var fromX = d ? v[before] : 0, fromY = d ? fromX - before : 0;
      while (x > fromX && y > fromY) { out.push([" ", a[--x]]); y--; }
      if (d) { out.push(x === fromX ? ["+", b[--y]] : ["-", a[--x]]); }
    }
    return out.reverse();
  }

  var DIFF_CLASS = { " ": "same", "-": "del", "+": "add" };
  function renderDiff(oldText, newText) {
    var pre = make("pre", "raw diff");
    var lines = diffLines(oldText, newText);
    var near = [];  // whether a line is within DIFF_CONTEXT lines of a change
    var i, j;
    for (i = 0; i < lines.length; i++) {
      if (lines[i][0] === " ") { continue; }
      for (j = Math.max(0, i - DIFF_CONTEXT); j <= Math.min(lines.length - 1, i + DIFF_CONTEXT); j++) { near[j] = true; }
    }
    // One element per run of lines with the same sign, not per line: a file can have tens of thousands of lines.
    for (i = 0; i < lines.length; i = j) {
      var sign = lines[i][0], run = [];
      for (j = i; j < lines.length && lines[j][0] === sign && !near[j] === !near[i]; j++) {
        run.push(sign + " " + lines[j][1]);
      }
      pre.appendChild(near[i] ? make("span", DIFF_CLASS[sign], run.join("\n")) :
        make("span", "gap", run.length === 1 ? "1 unchanged line" : run.length + " unchanged lines"));
    }
    return pre;
  }

  function mainFile(proposal) { return proposal.kind === "mcp" ? "MCP.md" : "SKILL.md"; }

  function newText(proposal, path) {
    if (path === mainFile(proposal)) { return proposal.skill_md; }
    var file = (proposal.files || []).filter(function (f) { return f.path === path; })[0];
    return file ? file.text : null;
  }

  // "12 lines", beside the name of a file. A line break at the end starts no new line.
  function lineCount(text) {
    var lines = text === "" ? 0 : text.split("\n").length - (text.slice(-1) === "\n" ? 1 : 0);
    return make("span", "lines", lines === 1 ? "1 line" : lines + " lines");
  }

  // `text` is what the lines are counted of; without it no number is shown.
  function fileBox(path, open, chip, text) {
    var details = make("details", "file");
    details.open = open;
    var summary = make("summary", "");
    summary.appendChild(make("h4", "", path));
    if (chip) { summary.appendChild(make("span", chip === "removed" ? "chip sun" : "chip", chip)); }
    if (typeof text === "string") {
      summary.appendChild(document.createTextNode(" "));
      summary.appendChild(lineCount(text));
    }
    details.appendChild(summary);
    return details;
  }

  // Every file the new version changes, adds or removes, open, as differences; the whole new SKILL.md or MCP.md stays at hand.
  function renderUpdate(card, proposal, name) {
    var id = "proposal-" + String(proposal.id), file = mainFile(proposal);
    card.appendChild(make("p", "hint update", "This replaces the shared " + sharedLabel(proposal) +
      " of this name. Lines with + are new, lines with - go away."));
    proposal.update.changes.forEach(function (change, i) {
      var after = change.change === "removed" ? "" : newText(proposal, change.path);
      var details = fileBox(change.path, true, change.change, change.change === "removed" ? change.old : after);
      if (change.old === null && change.change !== "added") {
        details.appendChild(make("p", "hint", "The current version of this file is not text that can be shown here."));
      }
      var pre = renderDiff(change.old || "", after);
      pre.id = id + "-change-" + String(i);
      pre.tabIndex = 0;
      pre.setAttribute("aria-label", "Changes in " + change.path + " of " + name);
      details.appendChild(pre);
      card.appendChild(details);
    });
    var whole = fileBox(file + ", whole new text", false, "", proposal.skill_md);
    var text = make("pre", "raw", proposal.skill_md);
    text.id = id + "-text";
    text.tabIndex = 0;
    text.setAttribute("aria-label", file + " text of " + name);
    whole.appendChild(text);
    card.appendChild(whole);
    if (proposal.update.same.length) {
      card.appendChild(make("p", "hint", "Not changed: " + proposal.update.same.join(", ")));
    }
  }

  // What the server.json of an MCP server makes a program do. The server reads it; the file itself is shown below.
  function renderConnection(card, proposal) {
    card.appendChild(make("h4", "", "For the MCP registry (server.json)"));
    var lines = stringList(proposal.connection);
    if (lines.length) {
      card.appendChild(make("p", "hint", "When the MCP registry is on, programs that read it get this after approval:"));
      var list = make("ul", "");
      lines.forEach(function (line) { list.appendChild(make("li", "", line)); });
      card.appendChild(list);
    } else if (Array.isArray(proposal.connection)) {
      card.appendChild(make("p", "error", "Its server.json breaks a rule, so this proposal cannot be approved. The automatic checks say why."));
    } else {
      card.appendChild(make("p", "none", "It has no server.json, so it will not be in the MCP registry. Agents can find and " +
        "fetch it all the same."));
    }
  }

  // ----- what approving would put in the index: made by the indexer on the server, asked for one proposal at a time
  // after the list is there, so the list never waits for it. It is information: the buttons do not depend on it. -----
  var KINDS = { skill: "Skill", mcp: "MCP server", tool: "Tool", doc: "Document" };

  function ownerText(entry) {
    var owners = stringList(entry.owners).join(", ") || "unknown";
    return entry.owner_source === "repo" ? owners + " (owner of the repository; CODEOWNERS names nobody)" : owners;
  }

  function similarItem(hit) {
    var item = make("li", "");
    var url = typeof hit.web_url === "string" && /^https?:\/\//i.test(hit.web_url) ? hit.web_url : "";
    var name = make(url ? "a" : "strong", "", hit.name);
    if (url) { name.href = url; name.rel = "nofollow noopener noreferrer"; }
    item.appendChild(name);
    if (hit.same_name === true) {
      item.appendChild(document.createTextNode(" "));
      item.appendChild(make("span", "chip sun", "Same name"));
    }
    item.appendChild(make("div", "hint", (KINDS[hit.kind] || String(hit.kind)) + " in " + String(hit.repo) + "/" + String(hit.path) +
      " · owner: " + (stringList(hit.owners).join(", ") || "unknown") +
      " · similarity: " + (typeof hit.sim === "number" ? hit.sim.toFixed(2) + " of 1" : "unknown")));
    if (hit.summary) { item.appendChild(make("div", "", hit.summary)); }
    return item;
  }

  function showPreview(box, preview) {
    if (preview.problem) {
      box.appendChild(make("p", "error", "This proposal cannot be approved as it is. " +
        "Commonbook cannot use its text: " + String(preview.problem) + "."));
      return;
    }
    var entry = preview.entry;
    if (!entry || typeof entry !== "object") {
      box.appendChild(make("p", "none", "It would not be in the index."));
      return;
    }
    var facts = make("dl", "facts");
    [["Name", entry.name], ["Kind", KINDS[entry.kind] || entry.kind], ["Owner", ownerText(entry)],
      ["Summary", entry.summary || "none"], ["Path", entry.path], ["Version", entry.version]].forEach(function (fact) {
      if (!fact[1]) { return; }
      facts.appendChild(make("dt", "", fact[0]));
      facts.appendChild(make("dd", "", fact[1]));
    });
    box.appendChild(facts);
    box.appendChild(make("h5", "", "Closest items in the index now"));
    if (!Array.isArray(preview.similar)) {
      box.appendChild(make("p", "none", "Not available now: the search did not answer."));
    } else if (!preview.similar.length) {
      box.appendChild(make("p", "none", "Nothing in the index is close to it."));
    } else {
      var list = make("ul", "");
      preview.similar.forEach(function (hit) { if (hit && typeof hit === "object") { list.appendChild(similarItem(hit)); } });
      box.appendChild(list);
    }
  }

  // Fill the previews of `waiting` ({proposal, box}) one after another; a new load of the list ends it. One that was
  // not ready in time (503) gets a second try after the others. `count` is for the one message at the end.
  function loadPreviews(waiting, serial, count) {
    if (serial !== loadSerial || !mode) { return; }
    var next = waiting.shift();
    if (!next) {
      if (count.shown + count.failed) {
        el.previewStatus.textContent = "Previews loaded: " + String(count.shown) +
          (count.failed ? ". Not available: " + String(count.failed) : "") + ".";
      }
      return;
    }
    if (!next.box.isConnected) { loadPreviews(waiting, serial, count); return; }  // approved or rejected meanwhile
    function done(preview, why) {
      next.box.textContent = "";
      next.box.removeAttribute("aria-busy");
      count[preview ? "shown" : "failed"] += 1;
      if (preview) { showPreview(next.box, preview); } else {
        next.box.appendChild(make("p", "none", "The preview is not available: " + why.replace(/\.$/, "") +
          ". You can still approve or reject this proposal."));
      }
      loadPreviews(waiting, serial, count);
    }
    request("GET", API + "/" + encodeURIComponent(String(next.proposal.id)) + "/preview?sha=" +
            encodeURIComponent(String(next.proposal.sha || ""))).then(function (result) {
      if (serial !== loadSerial || handleAuth(result.status, result.body)) { return; }
      if (result.status === 503 && !next.again) {
        next.again = true;
        waiting.push(next);
        loadPreviews(waiting, serial, count);
        return;
      }
      if (result.status === 200 && result.body) { done(result.body, ""); } else { done(null, errorText(result.status, result.body)); }
    }, function (err) { if (serial === loadSerial) { done(null, err.message); } });
  }

  function renderFiles(card, proposal, name) {
    var file = mainFile(proposal);
    var head = make("div", "filehead");
    head.appendChild(make("h4", "", file));
    head.appendChild(lineCount(proposal.skill_md));
    card.appendChild(head);
    var pre = make("pre", "raw", proposal.skill_md);
    pre.id = "proposal-" + String(proposal.id) + "-text";
    pre.tabIndex = 0;
    pre.setAttribute("aria-label", file + " text of " + name);
    card.appendChild(pre);
    // The other files of the skill folder: approving merges them too, so each is shown, open, under its path.
    (proposal.files || []).forEach(function (extra, i) {
      var details = fileBox(extra.path, true, "", extra.text);
      var text = make("pre", "raw", extra.text);
      text.id = "proposal-" + String(proposal.id) + "-file-" + String(i);
      text.tabIndex = 0;
      text.setAttribute("aria-label", extra.path + " text of " + name);
      details.appendChild(text);
      card.appendChild(details);
    });
  }

  // A proposal whose text the server could not read as one: there is nothing to approve, and it holds its name until
  // somebody rejects it.
  function renderUnreadable(card, proposal, name, isMcp) {
    var line = make("p", "summary");
    line.appendChild(make("span", "chip", isMcp ? "MCP server" : "Skill"));
    line.appendChild(make("span", "chip sun", "Cannot be shown"));
    line.appendChild(make("span", "hint", "id " + String(proposal.id)));
    card.appendChild(line);
    card.appendChild(make("p", "", "This proposal cannot be shown or approved: its files are not what Commonbook " +
      "proposes. Usually somebody changed it in the storage repository. While it is open, nobody can propose this name " +
      "again. You can reject it here, or repair it in the repository."));
    var actions = make("div", "actions");
    var reject = actionButton("Reject", "btn danger", name);
    reject.addEventListener("click", function () {
      askConfirm(reject, "Reject " + name + "?", "The proposal is closed and its branch is removed.",
        "Yes, reject", true, function (reason) { perform(reject, [reject], proposal, name, card, "reject", reason); }, true);
    });
    actions.appendChild(reject);
    card.appendChild(actions);
    return card;
  }

  function renderProposal(proposal) {
    var name = String(proposal.name);
    var card = make("article", "proposal");
    var headingId = "proposal-" + String(proposal.id) + "-name";
    card.setAttribute("aria-labelledby", headingId);
    var heading = make("h3", "", name);
    heading.id = headingId;
    card.appendChild(heading);
    var isMcp = proposal.kind === "mcp";
    if (proposal.unreadable === true) { return renderUnreadable(card, proposal, name, isMcp); }
    card.appendChild(summaryLine(proposal, isMcp));
    renderFacts(card, proposal);
    renderChecks(card, proposal);
    card.appendChild(reviewBox(proposal, name, card));
    card.appendChild(make("h4", "", "In the index after approval"));
    var preview = make("div", "preview");
    preview.setAttribute("aria-busy", "true");
    preview.appendChild(make("p", "hint", "Loading the preview..."));
    card.appendChild(preview);

    if (isMcp) { renderConnection(card, proposal); }
    if (proposal.update) { renderUpdate(card, proposal, name); } else { renderFiles(card, proposal, name); }

    var actions = make("div", "actions");
    var approve = actionButton("Approve", "btn", name);
    var reject = actionButton("Reject", "btn danger", name);
    var buttons = [approve, reject];
    var sha = String(proposal.sha || "");
    approve.addEventListener("click", function () {
      askConfirm(approve, "Approve " + name + "?", (proposal.update ?
        "You approve the changes shown on this page; they replace the shared " + sharedLabel(proposal) + " (commit " :
        "You approve the text shown on this page (commit ") +
        sha.slice(0, 12) + ")." + factsSentence(proposal) + " If the proposal changed since, the server refuses. Agents can " +
        "find it after the next index run.",
        "Yes, approve", false, function () { perform(approve, buttons, proposal, name, card, "approve"); });
    });
    reject.addEventListener("click", function () {
      askConfirm(reject, "Reject " + name + "?", proposal.update ?
        "The proposal is closed and agents keep the current version." :
        "The proposal is closed and agents will not find it.",
        "Yes, reject", true, function (reason) { perform(reject, buttons, proposal, name, card, "reject", reason); }, true);
    });
    actions.appendChild(approve);
    actions.appendChild(reject);
    card.appendChild(actions);
    return card;
  }

  function actionButton(label, className, name) {
    var button = make("button", className, label);
    button.type = "button";
    button.setAttribute("aria-label", label + " " + name);
    return button;
  }

  var ACTIONS = {
    approve: {
      path: "/approve",
      done: function (name) { return "Approved " + name + ": agents can find it after the next index run."; }
    },
    reject: {
      path: "/reject",
      done: function (name) { return "Rejected " + name + "."; }
    }
  };

  function perform(trigger, buttons, proposal, name, card, kind, reason) {
    var spec = ACTIONS[kind];
    function busy(on) { buttons.forEach(function (button) { setBusy(button, on); }); }
    busy(true);
    setStatus("Working on " + name + "...", "");
    // The commit this page showed goes along: the server refuses when the proposal changed since.
    var payload = { sha: String(proposal.sha || "") };
    if (reason) { payload.reason = reason; }
    request("POST", API + "/" + encodeURIComponent(String(proposal.id)) + spec.path,
            payload).then(function (result) {
      if (handleAuth(result.status, result.body)) { return; }
      busy(false);
      if (result.status === 200 && result.body && result.body.ok === true) {
        card.remove();
        setStatus(spec.done(name), "ok");
        loadHandled();
        if (kind === "approve") { loadShared(); }
        updateEmpty();
        el.status.focus();
        return;
      }
      setStatus(errorText(result.status, result.body), "bad");
      if (focusable(trigger)) { trigger.focus(); }
    }, function (err) {
      busy(false);
      setStatus(err.message, "bad");
      if (focusable(trigger)) { trigger.focus(); }
    });
  }

  // The AI review of one proposal: its answer, a button to ask for one, and while the AI reads how long it has been
  // at it. All of it sits together, where the administrator clicks. The text goes to the provider only on a click.
  var POLL_MS = 2000;
  var POLL_MISSES = 5;  // answers that did not come before the page gives up asking
  function reviewBox(proposal, name, card) {
    var box = make("div", "");
    var state = proposal.review_state && typeof proposal.review_state === "object" ? proposal.review_state : {};
    var running = state.state === "running";
    renderReview(box, proposal.review, running);
    var status = make("div", running ? "reviewing" : "");
    if (running) {
      var line = make("p", "");
      line.appendChild(make("strong", "", "The AI is reading this proposal "));
      var elapsed = make("span", "elapsed", "");
      elapsed.setAttribute("aria-hidden", "true");  // not a new announcement every second
      line.appendChild(elapsed);
      status.appendChild(line);
      var bar = make("progress", "");
      bar.setAttribute("aria-label", "AI review of " + name);
      status.appendChild(bar);
      status.appendChild(make("p", "hint", "This can take a few minutes. You can go on or leave this page: the answer is kept."));
      showElapsed(box, elapsed, Date.now() - 1000 * (Number(state.seconds) || 0));
    } else if (state.state === "failed") {
      status.appendChild(make("p", "error", "The AI review failed: " + String(state.error || "unknown reason").replace(/\.$/, "") + "."));
    }
    box.appendChild(status);
    var label = running ? "AI is reading..." : state.state === "failed" ? "Try the AI review again" :
      proposal.review ? "Review again with AI" : "Review with AI";
    var judge = actionButton(label, "btn sm soft", name);
    setBusy(judge, running);
    judge.addEventListener("click", function () { if (!isBusy(judge)) { startReview(proposal, name, card, box); } });
    box.appendChild(judge);
    if (running) { window.setTimeout(function () { pollReview(proposal, name, card, box, 0); }, POLL_MS); }
    return box;
  }

  function showElapsed(box, node, since) {
    function tick() {
      var s = Math.max(0, Math.floor((Date.now() - since) / 1000));
      node.textContent = Math.floor(s / 60) + ":" + (s % 60 < 10 ? "0" : "") + (s % 60);
      window.setTimeout(function () { if (box.isConnected) { tick(); } }, 1000);
    }
    tick();
  }

  // Draw the review part again after a change, and only that: the administrator may be reading the text below it.
  function redrawReview(proposal, name, card, box, state) {
    var hadFocus = box.contains(document.activeElement);
    proposal.review_state = state;
    var fresh = reviewBox(proposal, name, card);
    box.replaceWith(fresh);
    card.querySelector(".summary").replaceWith(summaryLine(proposal, proposal.kind === "mcp"));
    if (hadFocus) { fresh.querySelector("button").focus({ preventScroll: true }); }
  }

  function startReview(proposal, name, card, box) {
    var fresh = null;
    redrawReview(proposal, name, card, box, { state: "running", seconds: 0 });
    setStatus("The AI is reading " + name + ".", "");
    fresh = card.querySelector(".reviewing").parentNode;
    fresh.setAttribute("data-asking", "");  // no questions about it before the server took it on
    function failed(why) {
      if (!fresh.isConnected) { return; }
      redrawReview(proposal, name, card, fresh, { state: "failed", error: why });
      setStatus("The AI review of " + name + " failed.", "bad");
    }
    request("POST", reviewPath(proposal), { sha: String(proposal.sha || "") }).then(function (result) {
      if (!fresh.isConnected || handleAuth(result.status, result.body)) { return; }
      if (result.status !== 202) { failed(errorText(result.status, result.body)); return; }
      fresh.removeAttribute("data-asking");
    }, function (err) { failed(err.message); });
  }

  function reviewPath(proposal) { return API + "/" + encodeURIComponent(String(proposal.id)) + "/review"; }

  function pollReview(proposal, name, card, box, misses) {
    function later(n) { window.setTimeout(function () { pollReview(proposal, name, card, box, n); }, POLL_MS); }
    function failed(why) {
      redrawReview(proposal, name, card, box, { state: "failed", error: why });
      setStatus("The AI review of " + name + " failed.", "bad");
    }
    function missed(why) { if (misses + 1 < POLL_MISSES) { later(misses + 1); } else { failed(why); } }
    if (!box.isConnected) { return; }
    if (box.hasAttribute("data-asking")) { later(misses); return; }
    request("GET", reviewPath(proposal) + "?sha=" + encodeURIComponent(String(proposal.sha || ""))).then(function (result) {
      if (!box.isConnected || handleAuth(result.status, result.body)) { return; }
      var body = result.body;
      if (result.status !== 200 || !body) { missed(errorText(result.status, body)); return; }
      if (body.state === "running") { later(0); return; }
      if (body.state === "failed") { failed(String(body.error || "")); return; }
      if (body.state !== "done") { failed("the server was restarted while the AI was reading"); return; }
      if (!body.review) { missed("the answer could not be read; refresh the page"); return; }
      proposal.review = body.review;
      redrawReview(proposal, name, card, box, null);
      setStatus("AI review of " + name + ": " + String(proposal.review.verdict) + ".", "ok");
    }, function (err) { if (box.isConnected) { missed(err.message); } });
  }

  function updateEmpty() {
    var n = el.proposals.children.length;
    el.empty.hidden = n > 0;
    setCount("proposals", n);
  }

  // ----- handled proposals: what became of them, and the AI review as it was -----
  var handledSerial = 0;
  function clearHandled() {
    handledSerial++;
    el.handledView.hidden = true;
    el.handled.textContent = "";
  }

  function renderHandled(item) {
    var name = String(item.name);
    var review = item.review && typeof item.review === "object" ? item.review : null;
    var box = make("details", "handled");
    var summary = make("summary", "");
    summary.appendChild(make("h3", "", name));
    var facts = make("div", "facts");
    var approved = item.outcome === "approved";
    facts.appendChild(make("span", approved ? "chip ok" : "chip sun", approved ? "Approved" : "Rejected"));
    facts.appendChild(make("span", "chip", item.kind === "mcp" ? "MCP server" : "Skill"));
    if (item.update === true) { facts.appendChild(make("span", "chip line", "New version")); }
    facts.appendChild(make("span", review && review.verdict === "ok" ? "chip ok" : review ? "chip sun" : "chip line",
      review ? "AI review: " + String(review.verdict) : "No AI review"));
    var when = make("span", "hint");
    when.appendChild(timeNode(item.at, "date unknown"));
    when.appendChild(document.createTextNode((item.by ? " by " + String(item.by) : ", by whom is not recorded") +
      " (id " + String(item.id) + ")"));
    facts.appendChild(when);
    summary.appendChild(facts);
    box.appendChild(summary);
    var answer = make("div", "answer");
    if (item.reason) { answer.appendChild(make("p", "", "Reason: " + String(item.reason))); }
    renderReview(answer, review);
    box.appendChild(answer);
    return box;
  }

  function loadHandled() {
    var serial = ++handledSerial;
    function show(node) {
      el.handled.textContent = "";
      el.handled.removeAttribute("aria-busy");
      if (node) { el.handled.appendChild(node); }
    }
    if (!el.handled.children.length) { el.handled.appendChild(make("p", "hint", "Loading...")); }
    el.handled.setAttribute("aria-busy", "true");
    request("GET", API + "/handled").then(function (result) {
      if (serial !== handledSerial || handleAuth(result.status, result.body)) { return; }
      if (result.status !== 200 || !result.body || !Array.isArray(result.body.proposals)) {
        show(make("p", "error", errorText(result.status, result.body)));
        return;
      }
      var items = result.body.proposals.filter(function (item) { return item && typeof item === "object"; });
      show(items.length ? null : make("p", "none", "No proposal was approved or rejected yet."));
      items.forEach(function (item) { el.handled.appendChild(renderHandled(item)); });
    }, function (err) { if (serial === handledSerial) { show(make("p", "error", err.message)); } });
  }

  function validFile(file) {
    return file && typeof file === "object" && typeof file.path === "string" && file.path !== "" &&
      typeof file.text === "string";
  }

  function validUpdate(item) {
    var update = item.update;
    return typeof update === "object" && Array.isArray(update.same) && Array.isArray(update.changes) &&
      update.changes.length > 0 && update.changes.every(function (c) {
        return c && typeof c === "object" && typeof c.path === "string" && c.path !== "" &&
          (c.old === null || typeof c.old === "string") &&
          (c.change === "removed" || ((c.change === "added" || c.change === "changed") && newText(item, c.path) !== null));
      });
  }

  function validFacts(facts) {
    return !!facts && typeof facts === "object" && ["scripts", "executable", "connects", "agents", "powers"].every(function (key) {
      return Array.isArray(facts[key]);
    });
  }

  // A proposal this page can show in full; one with a malformed file list is left out, never shown in part.
  function validProposal(item) {
    if (!item || typeof item !== "object" || item.id === undefined || item.id === null ||
      typeof item.name !== "string") { return false; }
    return item.unreadable === true || typeof item.skill_md === "string" &&
      (item.files === undefined || (Array.isArray(item.files) && item.files.every(validFile))) &&
      (item.connection === undefined || item.connection === null || Array.isArray(item.connection)) &&
      (item.facts === undefined || validFacts(item.facts)) &&
      (item.update === undefined || item.update === null || validUpdate(item));
  }

  var loadSerial = 0;
  var whoText = { text: "", name: "" };

  function loaded() {
    el.loading.hidden = true;
    el.proposals.removeAttribute("aria-busy");
    setBusy(el.refresh, false);
  }

  function load(keepStatus) {
    var serial = ++loadSerial;
    showList(whoText);
    if (!keepStatus) { setStatus("", ""); }
    el.previewStatus.textContent = "";
    el.listError.hidden = true;
    el.empty.hidden = true;
    el.loading.hidden = false;
    el.proposals.textContent = "";
    el.proposals.setAttribute("aria-busy", "true");
    setCount("proposals", null);
    setBusy(el.refresh, true);
    loadAccounts();
    loadHandled();
    loadShared();
    request("GET", API).then(function (result) {
      if (serial !== loadSerial) { return; }
      loaded();
      if (handleAuth(result.status, result.body)) { return; }
      if (result.status !== 200 || !result.body || !Array.isArray(result.body.proposals)) {
        el.listError.textContent = result.status === 200 ?
          "The server sent an answer this page does not understand." : errorText(result.status, result.body);
        el.listError.hidden = false;
        return;
      }
      var waiting = [];
      result.body.proposals.filter(validProposal).forEach(function (proposal) {
        var card = renderProposal(proposal);
        el.proposals.appendChild(card);
        var box = card.querySelector(".preview");
        if (box) { waiting.push({ proposal: proposal, box: box }); }
      });
      updateEmpty();
      loadPreviews(waiting, serial, { shown: 0, failed: 0 });
    }, function (err) {
      if (serial !== loadSerial) { return; }
      loaded();
      el.listError.textContent = err.message;
      el.listError.hidden = false;
    });
  }

  el.signinForm.addEventListener("submit", function (event) {
    event.preventDefault();
    var value = el.token.value.trim();
    if (!value) {
      el.signinError.textContent = "Paste your token first.";
      el.token.focus();
      return;
    }
    setToken(value);
    el.token.value = "";
    el.signinError.textContent = "";
    mode = "token";
    whoText = { text: "Signed in with a Commonbook token", name: "" };
    load(false);
    el.listView.focus();  // the form just disappeared; the proposals section takes focus
  });
  el.refresh.addEventListener("click", function () {
    if (!isBusy(el.refresh)) { load(false); }
  });
  el.signout.addEventListener("click", function () {
    if (isBusy(el.signout)) { return; }
    loadSerial++;
    el.proposals.textContent = "";
    clearHandled();
    clearShared();
    clearAccounts();
    setStatus("", "");
    if (mode !== "oidc") {
      setToken("");
      showSignIn("");
      return;
    }
    setBusy(el.signout, true);
    // The session cookie is HttpOnly: only the server can clear it.
    request("POST", LOGOUT, {}).then(function (result) {
      setBusy(el.signout, false);
      if (result.status === 204) { showSignIn("You are signed out of Commonbook."); return; }
      setStatus("Sign-out failed: " + errorText(result.status, result.body), "bad");
      el.signout.focus();
    }, function (err) {
      setBusy(el.signout, false);
      setStatus("Sign-out failed: " + err.message, "bad");
      el.signout.focus();
    });
  });

  // What this server offers decides the sign-in view; an earlier session (token or cookie) is picked up again.
  function start() {
    request("GET", CONFIG).then(function (result) {
      if (result.status !== 200 || !result.body) { throw new Error(errorText(result.status, result.body)); }
      config.oidc = result.body.oidc === true;
      config.tokens = result.body.tokens === true;
      config.accounts = result.body.accounts === true;
      config.portal = result.body.portal === true;
      if (config.tokens && getToken()) {
        mode = "token";
        whoText = { text: "Signed in with a Commonbook token", name: "" };
        load(false);
        return;
      }
      if (!config.oidc) { showSignIn(""); return; }
      return request("GET", ME).then(function (me) {
        if (me.status === 200 && me.body && me.body.via === "oidc") {
          mode = "oidc";
          whoText = { text: "", name: String(me.body.name) };
          load(false);
          scheduleSession(me.body.expires);
          return;
        }
        showSignIn(me.status === 401 ? "" : errorText(me.status, me.body));  // 401: nobody is signed in yet
      });
    }).then(null, function (err) {
      config.tokens = true;
      showSignIn("The sign-in options could not be loaded: " + err.message);
    });
  }

/*SHARED_SCRIPT*/
/*ACCOUNTS_SCRIPT*/
  start();
}());
</script>
</body>
</html>
"""
PAGE = (PAGE.replace("/*SHARED_STYLE*/", SHARED_STYLE.strip())
        .replace("/*ADMIN_STYLE*/", ADMIN_STYLE.strip())
        .replace("/*ACCOUNTS_STYLE*/", accounts_page.STYLE.strip())
        .replace("<!--SHARED_SECTION-->", SHARED_SECTION.strip("\n"))
        .replace("/*SHARED_SCRIPT*/", SHARED_SCRIPT.strip("\n"))
        .replace("<!--ACCOUNTS_SECTIONS-->", accounts_page.SECTIONS.strip("\n"))
        .replace("/*ACCOUNTS_SCRIPT*/", accounts_page.SCRIPT.strip("\n"))
        .replace("/*THEME_SCRIPT*/", THEME_SCRIPT)
        .replace("<!--THEME_BUTTONS-->", THEME_BUTTONS)
        .replace("<!--SYMBOLS-->", SYMBOLS))
_TEMPLATE = PAGE
_LOGO = "<!--icon:mark--><!--icon:wordmark-->"
_BRAND = {"mark": mark(), "wordmark": wordmark("Commonbook")}


def page(portal_nav: str = "", portal_home: str = "") -> str:
    """The document. With the portal on: `portal_nav` is its menu (HTML the portal built, portal.admin_page_nav) and
    `portal_home` the path the brand links to, so the frame stays the same for someone who comes from the portal."""
    brand = f'<a class="brand" href="{portal_home}">{_LOGO}</a>' if portal_home else f'<p class="brand">{_LOGO}</p>'
    whole = _TEMPLATE.replace("<!--BRAND-->", brand).replace("<!--PORTAL_NAV-->\n", portal_nav)
    return re.sub(r"<!--icon:([a-z]+)-->", lambda m: _BRAND.get(m.group(1)) or icon(m.group(1)), whole)


PAGE = page()  # as served without the portal

if __name__ == "__main__":  # the page as served, for the behaviour tests in tests/js
    print(PAGE, end="")
