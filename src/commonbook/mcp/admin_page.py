# SPDX-License-Identifier: AGPL-3.0-or-later
"""The administrator page: one self-contained HTML document with one inline style and one inline script.

The server sends it with a Content-Security-Policy that carries the sha256 hash of exactly those two elements, so the
page has no inline event handler attributes, no style attributes, no external resource and no eval. All server text is
placed in the DOM with textContent or text nodes only; the skill text is untrusted.

It signs in one of two ways, as GET /admin/api/config says is possible: a pasted bearer token kept in sessionStorage
(sent as an Authorization header, cookies omitted), or the identity provider through the plain link to /admin/login,
after which the browser holds an HttpOnly session cookie the page never reads (requests then send same-origin
cookies and no Authorization header).

The sections for tokens, people, administrators and the audit come from accounts_page.py and are put in where the
markers /*ACCOUNTS_STYLE*/, <!--ACCOUNTS_SECTIONS--> and /*ACCOUNTS_SCRIPT*/ stand.
"""

from . import accounts_page

PAGE: str = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Commonbook administration</title>
<style>
:root {
  color-scheme: light dark;
  --bg: #ffffff;
  --fg: #1a1a1a;
  --muted: #5c5c5c;
  --line: #c9c9c9;
  --panel: #f6f6f6;
  --accent: #0b57d0;
  --accent-fg: #ffffff;
  --danger: #b3261e;
  --ok: #1b6e2d;
  --warn: #8a5a00;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #121212;
    --fg: #ececec;
    --muted: #a8a8a8;
    --line: #3d3d3d;
    --panel: #1c1c1c;
    --accent: #8ab4f8;
    --accent-fg: #101010;
    --danger: #f2b8b5;
    --ok: #8fd19e;
    --warn: #f0c36d;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--fg);
  font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
}
header, main { max-width: 60rem; margin: 0 auto; padding: 0.75rem 1rem; }
header { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; justify-content: space-between;
  border-bottom: 1px solid var(--line); }
h1 { font-size: 1.25rem; margin: 0; }
h2 { font-size: 1.1rem; margin: 0; overflow-wrap: anywhere; }
h3 { font-size: 0.95rem; margin: 1rem 0 0.25rem; }
.bar { display: flex; flex-wrap: wrap; gap: 0.5rem; margin: 0.5rem 0 1rem; }
button {
  font: inherit;
  min-height: 2.5rem;
  padding: 0.25rem 0.9rem;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--panel);
  color: var(--fg);
  cursor: pointer;
}
a.button {
  display: inline-flex;
  align-items: center;
  min-height: 2.5rem;
  padding: 0.25rem 0.9rem;
  border: 1px solid var(--accent);
  border-radius: 4px;
  background: var(--accent);
  color: var(--accent-fg);
  text-decoration: none;
}
.who { margin: 0; color: var(--muted); overflow-wrap: anywhere; align-self: center; }
button.primary { background: var(--accent); color: var(--accent-fg); border-color: var(--accent); }
button.danger { color: var(--danger); border-color: var(--danger); }
button:disabled { opacity: 0.55; cursor: not-allowed; }
:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
label { display: block; font-weight: 600; margin-bottom: 0.25rem; }
input[type="password"] {
  font: inherit;
  width: 100%;
  max-width: 28rem;
  min-height: 2.5rem;
  padding: 0.25rem 0.5rem;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--bg);
  color: var(--fg);
}
.hint { color: var(--muted); margin: 0.25rem 0 0.75rem; }
.error { color: var(--danger); font-weight: 600; overflow-wrap: anywhere; }
.status { min-height: 1.5rem; margin: 0 0 0.75rem; overflow-wrap: anywhere; }
.status.ok { color: var(--ok); }
.status.bad { color: var(--danger); font-weight: 600; }
.card { border: 1px solid var(--line); border-radius: 6px; padding: 0.75rem 1rem; margin: 0 0 1rem;
  background: var(--panel); }
.meta { color: var(--muted); margin: 0.1rem 0 0; font-size: 0.9rem; }
ul { margin: 0.25rem 0; padding-left: 1.25rem; }
li { overflow-wrap: anywhere; }
.none { color: var(--muted); margin: 0.25rem 0; }
.verdict { font-weight: 700; }
.verdict.ok { color: var(--ok); }
.verdict.doubt { color: var(--warn); }
.verdict.reject { color: var(--danger); }
pre {
  margin: 0.25rem 0 0;
  padding: 0.5rem;
  max-height: 22rem;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: var(--bg);
  font: 0.85rem/1.4 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.actions { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; margin-top: 0.75rem; }
.confirm { font-weight: 600; overflow-wrap: anywhere; }
/*ACCOUNTS_STYLE*/
[hidden] { display: none !important; }
</style>
</head>
<body>
<header>
  <h1>Commonbook administration</h1>
  <div class="bar" id="session-bar" hidden>
    <p class="who" id="who"></p>
    <button type="button" id="refresh">Refresh</button>
    <button type="button" id="signout">Sign out</button>
  </div>
</header>
<main>
  <section id="signin-view" aria-labelledby="signin-title" hidden>
    <h2 id="signin-title">Sign in</h2>
    <div id="oidc-signin" hidden>
      <p class="hint">Sign in with your organisation's account. Only administrators get in.</p>
      <div class="bar"><a class="button" id="oidc-link" href="/admin/login">Sign in with your identity provider</a></div>
    </div>
    <div id="token-signin" hidden>
      <p class="hint">Paste your Commonbook token. It is kept in this browser tab only
        and is gone when you close it or sign out.</p>
      <form id="signin-form" autocomplete="off">
        <label for="token">Commonbook token</label>
        <input type="password" id="token" name="token" autocomplete="off" spellcheck="false" required>
        <div class="bar"><button type="submit" class="primary" id="signin-button">Sign in</button></div>
      </form>
    </div>
    <p class="error" id="signin-error" role="alert"></p>
  </section>
  <section id="list-view" aria-labelledby="list-title" hidden>
    <h2 id="list-title">Proposals waiting for review</h2>
    <p class="status" id="status" role="status" aria-live="polite"></p>
    <p id="loading" class="hint" hidden>Loading proposals...</p>
    <p id="empty" class="hint" hidden>No proposals waiting.</p>
    <p id="list-error" class="error" role="alert" hidden></p>
    <div id="proposals"></div>
  </section>
<!--ACCOUNTS_SECTIONS-->
</main>
<script>
(function () {
  "use strict";

  var API = "/admin/api/proposals";
  var CONFIG = "/admin/api/config";
  var ME = "/admin/api/me";
  var LOGOUT = "/admin/logout";
  var NOT_ADMIN = "this token is not an administrator";  // the server's 403 text for a token that is no administrator
  var KEY = "commonbook-admin-token";
  var TIMEOUT_MS = 30000;

  // How this tab is signed in: "token" (a bearer token from sessionStorage), "oidc" (the session cookie the
  // identity provider sign-in left; HttpOnly, so this page never sees it) or "" (not signed in).
  var mode = "";
  var config = { oidc: false, tokens: false, accounts: false };

  var el = {
    bar: document.getElementById("session-bar"),
    who: document.getElementById("who"),
    refresh: document.getElementById("refresh"),
    signout: document.getElementById("signout"),
    signinView: document.getElementById("signin-view"),
    oidcSignin: document.getElementById("oidc-signin"),
    tokenSignin: document.getElementById("token-signin"),
    signinForm: document.getElementById("signin-form"),
    signinButton: document.getElementById("signin-button"),
    token: document.getElementById("token"),
    signinError: document.getElementById("signin-error"),
    listView: document.getElementById("list-view"),
    status: document.getElementById("status"),
    loading: document.getElementById("loading"),
    empty: document.getElementById("empty"),
    listError: document.getElementById("list-error"),
    proposals: document.getElementById("proposals")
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

  function showSignIn(message) {
    mode = "";
    el.listView.hidden = true;
    clearAccounts();
    el.bar.hidden = true;
    el.who.textContent = "";
    el.signinView.hidden = false;
    el.oidcSignin.hidden = !config.oidc;
    el.tokenSignin.hidden = !config.tokens;
    el.signinError.textContent = message || "";
    el.token.value = "";
    if (config.tokens) { el.token.focus(); }
  }

  function showList(who) {
    el.signinView.hidden = true;
    el.listView.hidden = false;
    el.bar.hidden = false;
    el.who.textContent = who;
  }

  function errorText(status, body) {
    if (body && typeof body.error === "string" && body.error) { return body.error; }
    if (status === 404) { return "This proposal no longer exists."; }
    if (status === 409) { return "This proposal cannot be approved."; }
    if (status === 502 || status === 503) { return "Storage is not reachable. Try again later."; }
    return "The server answered with status " + status + ".";
  }

  // Resolves to {status, body}; rejects with Error(message) when the request itself failed. With a token the request
  // carries it and no cookie; otherwise it carries the same-origin session cookie, if the browser has one.
  function request(method, path, payload) {
    var controller = new AbortController();
    var timer = window.setTimeout(function () { controller.abort(); }, TIMEOUT_MS);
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
        return { status: response.status, body: body };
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

  function formatDate(value) {
    var date = new Date(value);
    if (typeof value !== "string" || isNaN(date.getTime())) { return String(value); }
    return date.toLocaleString();
  }

  function addList(card, title, items, emptyText) {
    card.appendChild(make("h3", "", title));
    if (!items.length) { card.appendChild(make("p", "none", emptyText)); return; }
    var list = make("ul", "");
    items.forEach(function (item) { list.appendChild(make("li", "", item)); });
    card.appendChild(list);
  }

  function stringList(value) {
    if (!Array.isArray(value)) { return []; }
    return value.map(function (item) { return String(item); });
  }

  function renderReview(card, review) {
    card.appendChild(make("h3", "", "AI review"));
    if (!review || typeof review !== "object") {
      card.appendChild(make("p", "none", "No AI review"));
      return;
    }
    var verdict = String(review.verdict);
    var line = make("p", "");
    line.appendChild(document.createTextNode("Verdict: "));
    var word = make("span", "verdict" + (/^(ok|doubt|reject)$/.test(verdict) ? " " + verdict : ""), verdict);
    line.appendChild(word);
    card.appendChild(line);
    if (review.summary) { card.appendChild(make("p", "", review.summary)); }
    var points = stringList(review.points);
    if (points.length) {
      var list = make("ul", "");
      points.forEach(function (point) { list.appendChild(make("li", "", point)); });
      card.appendChild(list);
    }
  }

  function renderProposal(proposal) {
    var name = String(proposal.name);
    var card = make("article", "card");
    var headingId = "proposal-" + String(proposal.id) + "-name";
    card.setAttribute("aria-labelledby", headingId);
    var heading = make("h2", "", name);
    heading.id = headingId;
    card.appendChild(heading);
    var isMcp = proposal.kind === "mcp";
    var when = (isMcp ? "MCP server" : "Skill") + ", proposed " + formatDate(proposal.created) +
      " (id " + String(proposal.id) + ")";
    card.appendChild(make("p", "meta", when));
    addList(card, "Automatic checks", stringList(proposal.checks), "No findings");
    renderReview(card, proposal.review);

    var preId = "proposal-" + String(proposal.id) + "-text";
    card.appendChild(make("h3", "", isMcp ? "MCP.md" : "SKILL.md"));
    var pre = make("pre", "", proposal.skill_md);
    pre.id = preId;
    pre.tabIndex = 0;
    pre.setAttribute("aria-label", "SKILL.md text of " + name);
    card.appendChild(pre);

    var actions = make("div", "actions");
    card.appendChild(actions);
    showChoices(actions, proposal, name, card);
    return card;
  }

  function actionButton(label, className, name) {
    var button = make("button", className, label);
    button.type = "button";
    button.setAttribute("aria-label", label + " " + name);
    return button;
  }

  function showChoices(actions, proposal, name, card) {
    actions.textContent = "";
    var approve = actionButton("Approve", "primary", name);
    var reject = actionButton("Reject", "danger", name);
    approve.addEventListener("click", function () { askConfirm(actions, proposal, name, card, "approve"); });
    reject.addEventListener("click", function () { askConfirm(actions, proposal, name, card, "reject"); });
    actions.appendChild(approve);
    actions.appendChild(reject);
  }

  var ACTIONS = {
    approve: {
      path: "/approve",
      question: "Approve ",
      yes: "Yes, approve",
      done: function (name) { return "Approved " + name + ": agents can find it after the next index run."; }
    },
    reject: {
      path: "/reject",
      question: "Reject ",
      yes: "Yes, reject",
      done: function (name) { return "Rejected " + name + "."; }
    }
  };

  function askConfirm(actions, proposal, name, card, kind) {
    var spec = ACTIONS[kind];
    actions.textContent = "";
    actions.appendChild(make("span", "confirm", spec.question + name + "?"));
    var yes = actionButton(spec.yes, kind === "approve" ? "primary" : "danger", name);
    var cancel = actionButton("Cancel", "", name);
    cancel.setAttribute("aria-label", "Cancel " + kind + " of " + name);
    yes.setAttribute("aria-label", spec.yes + " " + name);
    cancel.addEventListener("click", function () {
      showChoices(actions, proposal, name, card);
      actions.querySelector("button").focus();
    });
    yes.addEventListener("click", function () { perform(actions, yes, cancel, proposal, name, card, kind); });
    actions.appendChild(yes);
    actions.appendChild(cancel);
    cancel.focus();
  }

  function perform(actions, yes, cancel, proposal, name, card, kind) {
    var spec = ACTIONS[kind];
    yes.disabled = true;
    cancel.disabled = true;
    setStatus("Working on " + name + "...", "");
    // The commit this page showed goes along: the server refuses when the proposal changed since.
    request("POST", API + "/" + encodeURIComponent(String(proposal.id)) + spec.path,
            { sha: String(proposal.sha || "") }).then(function (result) {
      if (handleAuth(result.status, result.body)) { return; }
      if (result.status === 200 && result.body && result.body.ok === true) {
        card.remove();
        setStatus(spec.done(name), "ok");
        updateEmpty();
        el.refresh.focus();
        return;
      }
      setStatus(errorText(result.status, result.body), "bad");
      showChoices(actions, proposal, name, card);
      actions.querySelector("button").focus();
    }, function (err) {
      setStatus(err.message, "bad");
      showChoices(actions, proposal, name, card);
      actions.querySelector("button").focus();
    });
  }

  function updateEmpty() {
    el.empty.hidden = el.proposals.children.length > 0;
  }

  function validProposal(item) {
    return item && typeof item === "object" && item.id !== undefined && item.id !== null &&
      typeof item.name === "string" && typeof item.skill_md === "string";
  }

  var loadSerial = 0;
  var whoText = "";

  function load(keepStatus) {
    var serial = ++loadSerial;
    showList(whoText);
    if (!keepStatus) { setStatus("", ""); }
    el.listError.hidden = true;
    el.empty.hidden = true;
    el.loading.hidden = false;
    el.proposals.textContent = "";
    el.refresh.disabled = true;
    loadAccounts();
    request("GET", API).then(function (result) {
      if (serial !== loadSerial) { return; }
      el.loading.hidden = true;
      el.refresh.disabled = false;
      if (handleAuth(result.status, result.body)) { return; }
      if (result.status !== 200 || !result.body || !Array.isArray(result.body.proposals)) {
        el.listError.textContent = result.status === 200 ?
          "The server sent an answer this page does not understand." : errorText(result.status, result.body);
        el.listError.hidden = false;
        return;
      }
      result.body.proposals.filter(validProposal).forEach(function (proposal) {
        el.proposals.appendChild(renderProposal(proposal));
      });
      updateEmpty();
    }, function (err) {
      if (serial !== loadSerial) { return; }
      el.loading.hidden = true;
      el.refresh.disabled = false;
      el.listError.textContent = err.message;
      el.listError.hidden = false;
    });
  }

  el.signinForm.addEventListener("submit", function (event) {
    event.preventDefault();
    var value = el.token.value.trim();
    if (!value) { el.signinError.textContent = "Paste your token first."; return; }
    setToken(value);
    el.token.value = "";
    el.signinError.textContent = "";
    mode = "token";
    whoText = "Signed in with a Commonbook token";
    load(false);
  });
  el.refresh.addEventListener("click", function () { load(false); });
  el.signout.addEventListener("click", function () {
    loadSerial++;
    el.proposals.textContent = "";
    clearAccounts();
    setStatus("", "");
    if (mode !== "oidc") {
      setToken("");
      showSignIn("");
      return;
    }
    el.signout.disabled = true;
    // The session cookie is HttpOnly: only the server can clear it.
    request("POST", LOGOUT, {}).then(function (result) {
      el.signout.disabled = false;
      if (result.status === 204) { showSignIn("You are signed out of Commonbook."); return; }
      setStatus("Sign-out failed: " + errorText(result.status, result.body), "bad");
    }, function (err) {
      el.signout.disabled = false;
      setStatus("Sign-out failed: " + err.message, "bad");
    });
  });

  // What this server offers decides the sign-in view; an earlier session (token or cookie) is picked up again.
  function start() {
    request("GET", CONFIG).then(function (result) {
      if (result.status !== 200 || !result.body) { throw new Error(errorText(result.status, result.body)); }
      config.oidc = result.body.oidc === true;
      config.tokens = result.body.tokens === true;
      config.accounts = result.body.accounts === true;
      if (config.tokens && getToken()) {
        mode = "token";
        whoText = "Signed in with a Commonbook token";
        load(false);
        return;
      }
      if (!config.oidc) { showSignIn(""); return; }
      return request("GET", ME).then(function (me) {
        if (me.status === 200 && me.body && me.body.via === "oidc") {
          mode = "oidc";
          whoText = "Signed in as " + String(me.body.name);
          load(false);
          return;
        }
        showSignIn("");
      });
    }).then(null, function (err) {
      config.tokens = true;
      showSignIn("The sign-in options could not be loaded: " + err.message);
    });
  }

/*ACCOUNTS_SCRIPT*/
  start();
}());
</script>
</body>
</html>
"""
PAGE = (PAGE.replace("/*ACCOUNTS_STYLE*/", accounts_page.STYLE.strip())
        .replace("<!--ACCOUNTS_SECTIONS-->", accounts_page.SECTIONS.strip("\n"))
        .replace("/*ACCOUNTS_SCRIPT*/", accounts_page.SCRIPT.strip("\n")))
