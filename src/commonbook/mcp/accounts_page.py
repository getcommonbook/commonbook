# SPDX-License-Identifier: AGPL-3.0-or-later
"""The admin page's sections for the AI review, tokens, people, guideline confirmations, administrators and the audit
(review.py, accounts.py, confirmations.py).

admin_page.py puts these three parts into its one style element, its main element and its one script, so the page
keeps exactly one inline style and one inline script, both hashed in the Content-Security-Policy. The script part runs
inside the page's own function and uses its helpers (request, handleAuth, make, formatDate, timeNode, errorText,
addList, askConfirm, setBusy, isBusy, focusable, setCount, config). Server text goes into the page with textContent
only. A new token is shown once, in a read-only field, until the administrator presses "Done, hide it"; it is never
stored in the browser. Tables turn into stacked cards on a narrow screen (data-label on every cell, see table.cards in commonbook.ui and ADMIN_STYLE).

The guideline confirmations section shows only with the portal on (config.portal). It shows counts per guideline;
names only after the administrator picks a guideline and a state and asks for them, and the CSV export of that list.
"""

from ..ui import icon

STYLE: str = r"""
.secret,input.secret{font-family:var(--mono);font-size:var(--t-s)}
.once{background:var(--sun);border-radius:var(--r-card);padding:var(--s5);margin-block:var(--s4);display:grid;gap:var(--s3)}
.once h3{margin:0;font-size:var(--t-l)}
.once .warning{margin:0}
.warning{color:var(--sun-ink);font-weight:700}
.table-wrap{overflow-x:auto;margin-block:var(--s2) var(--s4);border:0;border-radius:0}  /* cards draw their own borders */
.ro{color:var(--ink-2);font-style:italic;font-size:var(--t-s);overflow-wrap:anywhere}
.granted { color: var(--sun-ink); font-weight: 700; }
.more{display:inline-block}
.more>summary{cursor:pointer;display:inline-flex;align-items:center;min-block-size:40px;padding:.35rem .9rem;border-radius:10px;
  border:2px solid var(--line);font-weight:700;font-size:var(--t-s);color:var(--ink)}
.more[open]>summary{margin-block-end:var(--s2)}
.filter{display:flex;flex-wrap:wrap;gap:var(--s3);align-items:end;margin-block:var(--s3)}
.filter>div{flex:1 1 14rem;min-inline-size:0}
.filter select{inline-size:100%}
.filter>div.narrow{flex:0 1 auto}
.counts{font-weight:700}
.review-form{display:grid;gap:var(--s4);max-inline-size:40rem;margin-block-start:var(--s4)}
.review-form select,.review-form input{inline-size:100%}
.review-form .addr input{inline-size:auto}
.review-form .hint{margin-block:var(--s1) 0}
#review-custom:not([hidden]){display:grid;gap:var(--s4)}
"""

_KEY, _USERS, _BOOK, _SHIELD, _LIST, _CHECK = (icon(name) for name in ("key", "users", "book", "shield", "list", "check"))

SECTIONS: str = r"""
  <section id="review-view" class="section" aria-labelledby="review-title" hidden>
    <h2 id="review-title">""" + _CHECK + r"""AI review</h2>
    <p class="hint">An AI model reads each new proposal and gives a first judgement next to it. It is advice: an
      administrator still approves or rejects. The full text of every new proposal goes to the provider you choose here,
      which may charge for it.</p>
    <div id="review-now"></div>
    <form id="review-form" class="review-form" autocomplete="off" hidden>
      <div><label class="lab" for="review-provider">Provider</label>
        <select id="review-provider" name="review-provider"></select></div>
      <div id="review-custom" hidden>
        <div><label class="lab" for="review-url">Base URL</label>
          <input type="text" id="review-url" name="review-url" autocomplete="off" spellcheck="false" maxlength="500"
            aria-describedby="review-url-hint">
          <p class="hint" id="review-url-hint">The address before /chat/completions or /messages, often ending in /v1.</p></div>
        <div><label class="lab" for="review-api">API</label>
          <select id="review-api" name="review-api">
            <option value="openai">OpenAI-compatible (Chat Completions)</option>
            <option value="anthropic">Anthropic-compatible (Messages)</option>
          </select></div>
      </div>
      <div><label class="lab" for="review-key">API key</label>
        <input type="password" id="review-key" name="review-key" autocomplete="off" spellcheck="false" maxlength="2000"
          aria-describedby="review-key-hint">
        <p class="hint" id="review-key-hint"></p></div>
      <div><label class="lab" for="review-model">Model</label>
        <div class="addr">
          <input type="text" id="review-model" name="review-model" autocomplete="off" spellcheck="false" maxlength="200"
            list="review-models" aria-describedby="review-model-hint">
          <button type="button" class="btn soft" id="review-list">List models</button>
        </div>
        <datalist id="review-models"></datalist>
        <p class="hint" id="review-model-hint">The provider's own name for the model. "List models" fills in the choices
          when the provider has a list.</p></div>
      <div class="actions">
        <button type="submit" class="btn" id="review-save">Save and test</button>
        <button type="button" class="btn soft" id="review-test">Test only</button>
        <button type="button" class="btn danger" id="review-off" hidden>Turn off</button>
      </div>
    </form>
    <p class="status" id="review-status" role="status" aria-live="polite" tabindex="-1"></p>
  </section>
  <section id="tokens-view" class="section" aria-labelledby="tokens-title" hidden>
    <h2 id="tokens-title">""" + _KEY + r"""Agent tokens</h2>
    <p class="hint">Agents connect with a token. Members do not make their own: create one here for each agent and
      give it to its owner. Tokens from the environment are shown but can only be changed where they are defined. Last
      use is written about once a minute.</p>
    <form id="token-form" autocomplete="off" hidden>
      <label class="lab" for="token-name">Name of the agent for a new token</label>
      <p class="hint" id="token-name-hint">1 to 64 letters, digits, '.', '_' or '-', starting with a letter or digit.</p>
      <div class="addr">
        <input type="text" id="token-name" name="token-name" autocomplete="off" spellcheck="false" maxlength="64"
          aria-describedby="token-name-hint" required>
        <button type="submit" class="btn" id="token-create">Create token</button>
      </div>
    </form>
    <div id="new-token" class="once" hidden></div>
    <p class="status" id="tokens-status" role="status" aria-live="polite" tabindex="-1"></p>
    <div id="tokens"></div>
  </section>
  <section id="people-view" class="section" aria-labelledby="people-title" hidden>
    <h2 id="people-title">""" + _USERS + r"""People and roles</h2>
    <p class="hint">Everyone who signed in with the identity provider at least once. Administrators by group or e-mail
      address come from the settings and stay administrators whatever you do here.</p>
    <div class="filter" id="people-filter-box" hidden>
      <div><label class="lab" for="people-filter">Filter by name or e-mail</label>
        <input type="search" id="people-filter" name="people-filter" autocomplete="off" spellcheck="false"
          aria-describedby="people-shown"></div>
    </div>
    <p class="hint" id="people-shown" role="status"></p>
    <p class="status" id="people-status" role="status" aria-live="polite" tabindex="-1"></p>
    <div id="people"></div>
  </section>
  <section id="confirmations-view" class="section" aria-labelledby="confirmations-title" hidden>
    <h2 id="confirmations-title">""" + _BOOK + r"""Guideline confirmations</h2>
    <p class="hint">Who confirmed which version of each guideline in the portal. Commonbook only knows people who
      signed in at least once: someone who never signed in is unknown here and is not counted.</p>
    <p class="hint" id="confirm-portal"></p>
    <div id="confirmations"></div>
    <form id="confirm-filter" class="filter" hidden>
      <div><label class="lab" for="confirm-guideline">Guideline</label>
        <select id="confirm-guideline" name="confirm-guideline"></select></div>
      <div><label class="lab" for="confirm-state">People who</label>
        <select id="confirm-state" name="confirm-state">
          <option value="missing">have not confirmed the current version</option>
          <option value="older">confirmed an older version only</option>
          <option value="open">confirmed no version</option>
          <option value="current">confirmed the current version</option>
          <option value="all">any of these</option>
        </select></div>
      <div class="narrow"><button type="submit" class="btn soft" id="confirm-show">Show names</button></div>
    </form>
    <p class="status" id="confirmations-status" role="status" aria-live="polite" tabindex="-1"></p>
    <div id="confirmation-people"></div>
  </section>
  <section id="admins-view" class="section" aria-labelledby="admins-title" hidden>
    <h2 id="admins-title">""" + _SHIELD + r"""Administrators and why</h2>
    <div id="admins"></div>
  </section>
  <section id="audit-view" class="section" aria-labelledby="audit-title" hidden>
    <h2 id="audit-title">""" + _LIST + r"""Audit trail</h2>
    <p class="hint">Every token created or revoked, every role given or taken away, every proposal approved or rejected,
      everything withdrawn or put back and every change of the AI review, newest first.</p>
    <div class="filter" id="audit-filter-box" hidden>
      <div><label class="lab" for="audit-filter">Show</label>
        <select id="audit-filter" name="audit-filter">
          <option value="">All changes</option>
          <option value="token_create">Created token</option>
          <option value="token_revoke">Revoked token</option>
          <option value="role_grant">Gave role</option>
          <option value="role_revoke">Took away role</option>
          <option value="person_forget">Removed person</option>
          <option value="review_set">Set AI review</option>
          <option value="review_off">Turned off AI review</option>
          <option value="proposal_approve">Approved proposal</option>
          <option value="proposal_reject">Rejected proposal</option>
          <option value="shared_withdraw">Withdrew</option>
          <option value="shared_restore">Put back an earlier version</option>
        </select></div>
    </div>
    <p class="hint" id="audit-shown" role="status"></p>
    <div id="audit"></div>
  </section>
"""

SCRIPT: str = r"""
  // ---------- tokens, people, guideline confirmations, administrators and the audit ----------
  var TOKENS = "/admin/api/tokens";
  var PEOPLE = "/admin/api/people";
  var CONFIRMATIONS = "/admin/api/confirmations";
  var ADMINISTRATORS = "/admin/api/administrators";
  var AUDIT = "/admin/api/audit";
  var AUDIT_LIMIT = 100;  // what /admin/api/audit answers without a limit (accounts.AUDIT_DEFAULT)
  var NAME_RULE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  var accountsSerial = 0;  // goes up at each sign-out
  var tableSerial = 0;

  var acc = {
    views: ["review-view", "tokens-view", "people-view", "admins-view", "audit-view"].map(function (id) {
      return document.getElementById(id);
    }),
    navItems: ["nav-review", "nav-tokens", "nav-people", "nav-admins", "nav-audit"].map(function (id) {
      return document.getElementById(id);
    }),
    form: document.getElementById("token-form"),
    name: document.getElementById("token-name"),
    create: document.getElementById("token-create"),
    created: document.getElementById("new-token"),
    tokensStatus: document.getElementById("tokens-status"),
    tokens: document.getElementById("tokens"),
    peopleFilterBox: document.getElementById("people-filter-box"),
    peopleFilter: document.getElementById("people-filter"),
    peopleShown: document.getElementById("people-shown"),
    peopleStatus: document.getElementById("people-status"),
    people: document.getElementById("people"),
    confView: document.getElementById("confirmations-view"),
    confNav: document.getElementById("nav-confirmations"),
    conf: document.getElementById("confirmations"),
    confForm: document.getElementById("confirm-filter"),
    confGuideline: document.getElementById("confirm-guideline"),
    confState: document.getElementById("confirm-state"),
    confShow: document.getElementById("confirm-show"),
    confStatus: document.getElementById("confirmations-status"),
    confPeople: document.getElementById("confirmation-people"),
    admins: document.getElementById("admins"),
    auditFilterBox: document.getElementById("audit-filter-box"),
    auditFilter: document.getElementById("audit-filter"),
    auditShown: document.getElementById("audit-shown"),
    audit: document.getElementById("audit")
  };

  function note(node, text, kind) {
    node.textContent = text || "";
    node.className = "status" + (kind ? " " + kind : "");
  }

  function button(label, className, ariaLabel) {
    var node = make("button", className, label);
    node.type = "button";
    node.setAttribute("aria-label", ariaLabel);
    return node;
  }

  // Leaving the page while a new token is shown loses it for good: the browser asks first (where it supports it).
  function keepNewToken(event) {
    event.preventDefault();
    event.returnValue = "";
  }

  function clearNewToken() {
    acc.created.textContent = "";
    acc.created.hidden = true;
    window.removeEventListener("beforeunload", keepNewToken);
  }

  function clearAccounts() {
    accountsSerial++;
    acc.views.concat([acc.confView]).forEach(function (view) { view.hidden = true; });
    acc.navItems.concat([acc.confNav]).forEach(function (item) { item.hidden = true; });
    clearNewToken();
    clearReview();
    [acc.tokens, acc.people, acc.conf, acc.confPeople, acc.admins, acc.audit].forEach(function (node) {
      node.textContent = "";
    });
    [acc.tokensStatus, acc.peopleStatus, acc.confStatus].forEach(function (node) { note(node, "", ""); });
    acc.peopleShown.textContent = "";
    acc.auditShown.textContent = "";
    acc.peopleFilter.value = "";
    acc.auditFilter.value = "";
    acc.peopleFilterBox.hidden = true;
    acc.auditFilterBox.hidden = true;
    acc.confForm.hidden = true;
    setCount("tokens", null);
    setCount("people", null);
  }

  function loadAccounts() {
    if (!config.accounts) { clearAccounts(); return; }
    acc.views.forEach(function (view) { view.hidden = false; });
    acc.navItems.forEach(function (item) { item.hidden = false; });
    acc.confView.hidden = !config.portal;
    acc.confNav.hidden = !config.portal;
    loadReview();
    loadTokens();
    loadPeople();
    if (config.portal) { loadConfirmations(); }
    loadAdmins();
    loadAudit();
  }

  // A table that becomes stacked cards on a narrow screen: `headers` are the column names, and each cell gets its
  // column name as data-label. The scroll region is named by the caption. The explicit roles keep the table a table
  // for assistive technology when the narrow layout changes its CSS display.
  function table(caption, headers) {
    var captionId = "table-caption-" + String(++tableSerial);
    var wrap = make("div", "table-wrap");
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-labelledby", captionId);
    wrap.tabIndex = 0;
    var node = make("table", "cards");
    node.setAttribute("role", "table");
    var cap = make("caption", "", caption);
    cap.id = captionId;
    node.appendChild(cap);
    var head = make("thead", "");
    head.setAttribute("role", "rowgroup");
    var row = make("tr", "");
    row.setAttribute("role", "row");
    headers.forEach(function (text) {
      var th = make("th", "", text);
      th.scope = "col";
      th.setAttribute("role", "columnheader");
      row.appendChild(th);
    });
    head.appendChild(row);
    node.appendChild(head);
    var body = make("tbody", "");
    body.setAttribute("role", "rowgroup");
    node.appendChild(body);
    wrap.appendChild(node);
    return { wrap: wrap, body: body, headers: headers };
  }

  function newRow() {
    var row = make("tr", "");
    row.setAttribute("role", "row");
    return row;
  }

  function label(row, node) {
    var name = row.parentTable ? row.parentTable.headers[row.children.length] : "";
    if (name) { node.setAttribute("data-label", name); }
  }

  function rowHead(row, text) {
    var th = make("th", /\S{18}/.test(text) ? "brk" : "", text);
    th.scope = "row";
    th.setAttribute("role", "rowheader");
    label(row, th);
    row.appendChild(th);
    return th;
  }

  function cell(row, text) {
    var td = make("td", /\S{18}/.test(text) ? "brk" : "", text);  // a long address or name may break anywhere
    td.setAttribute("role", "cell");
    label(row, td);
    row.appendChild(td);
    return td;
  }

  function timeCell(row, value, otherwise) {
    var td = cell(row, "");
    td.appendChild(timeNode(value, otherwise));
    return td;
  }

  function rowOf(t) {
    var row = newRow();
    row.parentTable = t;
    return row;
  }

  function dateOr(value, otherwise) {
    return typeof value === "string" && value ? formatDate(value) : otherwise;
  }

  // GET one account route into `target`; `render(body, target)` fills it. The target is marked busy meanwhile. Only
  // the last request for a target fills it, and none does after a sign-out (clearAccounts).
  function fetchInto(path, target, render) {
    var serial = accountsSerial;
    var turn = target.turn = (target.turn || 0) + 1;
    function late() { return serial !== accountsSerial || turn !== target.turn; }
    target.textContent = "";
    target.setAttribute("aria-busy", "true");
    target.appendChild(make("p", "hint", "Loading..."));
    request("GET", path).then(function (result) {
      if (late()) { return; }
      target.removeAttribute("aria-busy");
      if (handleAuth(result.status, result.body)) { return; }
      target.textContent = "";
      if (result.status !== 200 || !result.body || typeof result.body !== "object") {
        target.appendChild(make("p", "error", errorText(result.status, result.body)));
        return;
      }
      render(result.body, target);
    }, function (err) {
      if (late()) { return; }
      target.removeAttribute("aria-busy");
      target.textContent = "";
      target.appendChild(make("p", "error", err.message));
    });
  }

  // ----- the AI review: provider, model and key (review.py). The key field is write-only: no key ever comes back. -----
  var REVIEW = "/admin/api/review";
  var REVIEW_WAIT_MS = 55000;  // a model may take a while; the server gives up after 45 seconds
  var rev = {
    now: document.getElementById("review-now"),
    form: document.getElementById("review-form"),
    provider: document.getElementById("review-provider"),
    custom: document.getElementById("review-custom"),
    url: document.getElementById("review-url"),
    api: document.getElementById("review-api"),
    key: document.getElementById("review-key"),
    keyHint: document.getElementById("review-key-hint"),
    model: document.getElementById("review-model"),
    models: document.getElementById("review-models"),
    list: document.getElementById("review-list"),
    save: document.getElementById("review-save"),
    test: document.getElementById("review-test"),
    off: document.getElementById("review-off"),
    status: document.getElementById("review-status"),
    saved: null,
    dirty: false,  // what was typed and not saved yet: a refresh leaves it alone
    serial: 0  // goes up when the section is cleared, not on a refresh: a running test still ends
  };

  function clearReview() {
    rev.serial++;
    rev.dirty = false;
    [rev.save, rev.test, rev.list, rev.off].forEach(function (b) { setBusy(b, false); });
    rev.now.textContent = "";
    rev.form.hidden = true;
    rev.key.value = "";
    rev.models.textContent = "";
    rev.saved = null;
    note(rev.status, "", "");
  }

  function loadReview() { fetchInto(REVIEW, rev.now, renderReviewSettings); }

  function renderReviewSettings(body, target) {
    var providers = Array.isArray(body.providers) ? body.providers : [];
    var set = body.settings && typeof body.settings === "object" ? body.settings : null;
    var where = set ? String(set.base_url) : "";
    if (!rev.dirty) { rev.provider.textContent = ""; }
    providers.concat([{ id: "custom", name: "Another provider or your own server" }]).forEach(function (p) {
      if (!rev.dirty) {
        var option = make("option", "", p.name);
        option.value = String(p.id);
        rev.provider.appendChild(option);
      }
      if (set && set.provider === p.id && p.id !== "custom") { where = String(p.name); }
    });
    var line = make("p", "");
    if (set) {
      var broken = set.key === "unreadable";
      line.appendChild(make("span", broken ? "chip sun" : "chip ok", broken ? "Needs its key again" : "On"));
      line.appendChild(document.createTextNode(" " + String(set.model) + " at " + where));
    } else {
      line.appendChild(make("span", "chip line", "Off"));
      line.appendChild(document.createTextNode(" New proposals get no AI review."));
    }
    target.appendChild(line);
    if (set && set.updated_at) {
      var when = make("p", "hint", "Set ");
      when.appendChild(timeNode(set.updated_at, "-"));
      when.appendChild(document.createTextNode(" by " +
        (set.updated_by ? String(set.updated_by) : "someone who was removed since")));
      target.appendChild(when);
    }
    if (body.source === "environment") {
      target.appendChild(make("p", "ro", "Read-only: change it in COMMONBOOK_REVIEW_URL and COMMONBOOK_REVIEW_MODEL, " +
        "or unset them to choose here."));
      if (body.unused_key === true) {
        target.appendChild(make("p", "hint", "An API key saved here earlier is still stored, and not used."));
        var remove = make("button", "btn danger", "Delete the saved key");
        remove.type = "button";
        remove.addEventListener("click", function () {
          askReviewOff(remove, "Delete the saved API key?", "The AI review from the environment stays on.", "Yes, delete",
            "The saved key is deleted.");
        });
        target.appendChild(remove);
      }
      rev.form.hidden = true;
      return;
    }
    var own = !!set && set.provider === "custom";
    rev.saved = set;
    rev.off.hidden = !set;
    rev.form.hidden = false;
    if (rev.dirty) { showReviewFields(); return; }
    rev.provider.value = set ? String(set.provider) : rev.provider.options[0].value;
    rev.url.value = own ? String(set.base_url) : "";
    rev.api.value = own ? String(set.api) : "openai";
    rev.model.value = set ? String(set.model) : "";
    rev.key.value = "";
    showReviewFields();
  }

  // The saved key goes with its own address only: for any other the server asks for a key, and this hint says so.
  function showReviewFields() {
    var custom = rev.provider.value === "custom";
    var same = !!rev.saved && rev.saved.provider === rev.provider.value &&
      (!custom || (rev.saved.base_url === rev.url.value.trim().replace(/\/+$/, "") && rev.saved.api === rev.api.value));
    rev.custom.hidden = !custom;
    if (same && rev.saved.key === "saved") {
      rev.keyHint.textContent = "A key is saved. Leave this empty to keep it.";
    } else if (same && rev.saved.key === "unreadable") {
      rev.keyHint.textContent = "The saved key can no longer be read. Enter it again.";
    } else if (custom) {
      rev.keyHint.textContent = "Leave this empty if your server needs no key. A key is stored encrypted and never shown again.";
    } else {
      rev.keyHint.textContent = "An API key from the provider's developer console; a chat or coding subscription is not " +
        "one. It is stored encrypted and never shown again.";
    }
  }

  ["input", "change"].forEach(function (type) {
    rev.form.addEventListener(type, function () { rev.dirty = true; });
  });
  rev.provider.addEventListener("change", function () {
    rev.model.value = rev.saved && rev.saved.provider === rev.provider.value ? String(rev.saved.model) : "";
    rev.key.value = "";  // a key belongs to one provider
    rev.models.textContent = "";
    note(rev.status, "", "");
    showReviewFields();
  });
  rev.url.addEventListener("input", showReviewFields);
  rev.api.addEventListener("change", showReviewFields);

  function reviewForm() {
    return { provider: rev.provider.value, api: rev.api.value, base_url: rev.url.value, model: rev.model.value,
             key: rev.key.value };
  }

  // One request of this section at a time. done(body) runs when the answer says ok; anything else becomes the status
  // text, after "before" (what already worked).
  function reviewCall(trigger, path, payload, before, working, done) {
    if (isBusy(trigger)) { return; }
    var serial = rev.serial;
    function busy(on) { [rev.save, rev.test, rev.list, rev.off].forEach(function (b) { setBusy(b, on); }); }
    busy(true);
    note(rev.status, before + working, "");
    request("POST", REVIEW + path, payload, REVIEW_WAIT_MS).then(function (result) {
      if (serial !== rev.serial) { return; }
      busy(false);
      if (handleAuth(result.status, result.body)) { return; }
      if (result.status === 200 && result.body && result.body.ok === true) { done(result.body); return; }
      note(rev.status, before + errorText(result.status, result.body), "bad");
    }, function (err) {
      if (serial !== rev.serial) { return; }
      busy(false);
      note(rev.status, before + err.message, "bad");
    });
  }

  function testReview(trigger, payload, before) {
    reviewCall(trigger, "/test", payload, before, "Testing with a sample skill...", function (body) {
      note(rev.status, before + "The connection works: the model judged a sample skill as \"" + String(body.verdict) + "\".", "ok");
    });
  }

  rev.form.addEventListener("submit", function (event) {
    event.preventDefault();
    reviewCall(rev.save, "", reviewForm(), "", "Saving...", function () {
      rev.dirty = false;
      rev.key.value = "";
      loadReview();
      loadAudit();
      testReview(rev.save, {}, "Saved. ");
    });
  });
  rev.test.addEventListener("click", function () { testReview(rev.test, reviewForm(), ""); });
  rev.list.addEventListener("click", function () {
    reviewCall(rev.list, "/models", reviewForm(), "", "Asking the provider for its models...", function (body) {
      var names = stringList(body.models);
      rev.models.textContent = "";
      names.forEach(function (name) {
        var option = make("option", "");
        option.value = name;
        rev.models.appendChild(option);
      });
      note(rev.status, names.length + (names.length === 1 ? " model" : " models") + " found. Choose one in the Model field.", "ok");
      rev.model.focus();
    });
  });
  function askReviewOff(trigger, title, text, yes, done) {
    askConfirm(trigger, title, text, yes, true, function () {
      reviewCall(rev.off, "/off", {}, "", "Deleting...", function () {
        rev.dirty = false;
        loadReview();
        loadAudit();
        note(rev.status, done, "ok");
        rev.status.focus();
      });
    });
  }
  rev.off.addEventListener("click", function () {
    askReviewOff(rev.off, "Turn off the AI review?", "New proposals get no AI review, and the saved API key is deleted.",
      "Yes, turn off", "The AI review is off and the saved key is deleted.");
  });

  // ----- tokens -----
  function loadTokens() { fetchInto(TOKENS, acc.tokens, renderTokens); }

  function tokenState(token) {
    if (token.revoked_at) {
      return "Revoked " + dateOr(token.revoked_at, "") + (token.revoked_by ? " by " + String(token.revoked_by) : "");
    }
    if (token.ignored === true) { return "Ignored: the environment has a token with this name"; }
    return token.admin === true ? "Active, administrator" : "Active";
  }

  function hookState(hook) {
    if (hook.current === true) { return "Up to date"; }
    return hook.id ? "Another version than this server ships" : "An older version, which does not say which it is";
  }

  function renderTokens(body, target) {
    acc.form.hidden = body.can_create !== true;
    if (body.database === false) {
      target.appendChild(make("p", "error", "The database is not reachable: only tokens from the environment are shown."));
    }
    var tokens = Array.isArray(body.tokens) ? body.tokens : [];
    var t = table("Agent tokens", ["Name", "Defined in", "Created", "Last used", "Claude Code hook", "State", "Action"]);
    var active = 0;
    tokens.forEach(function (token) {
      if (!token || typeof token.name !== "string") { return; }
      var env = token.source === "environment";
      if (!token.revoked_at && token.ignored !== true) { active++; }
      var row = rowOf(t);
      rowHead(row, token.name);
      cell(row, env ? "Environment: " + String(token.defined_in) : "Commonbook");
      var created = timeCell(row, env ? null : token.created_at, "-");
      if (!env && token.created_by) { created.appendChild(document.createTextNode(" by " + String(token.created_by))); }
      timeCell(row, token.last_used_at, "Never");
      var hook = cell(row, token.hook ? hookState(token.hook) + ", last seen " : "Not seen");
      if (token.hook) { hook.appendChild(timeNode(token.hook.seen_at, "-")); }
      cell(row, tokenState(token));
      var action = cell(row, "");
      if (env) {
        action.appendChild(make("span", "ro", "Read-only: change it in " + String(token.defined_in)));
      } else if (!token.revoked_at) {
        offerRevoke(action, token);
      }
      t.body.appendChild(row);
    });
    setCount("tokens", active);
    if (!t.body.children.length) {
      target.appendChild(make("p", "none", "No tokens yet. Create one above for each agent."));
      return;
    }
    target.appendChild(t.wrap);
  }

  function offerRevoke(action, token) {
    action.textContent = "";
    var revoke = button("Revoke", "btn sm danger", "Revoke token " + token.name);
    revoke.addEventListener("click", function () {
      askConfirm(revoke, "Revoke the token " + token.name + "?",
        "An agent that uses it is refused from its next request. This cannot be undone; make a new token instead.",
        "Yes, revoke", true, function () { revokeToken(revoke, token); });
    });
    action.appendChild(revoke);
  }

  function revokeToken(revoke, token) {
    setBusy(revoke, true);
    note(acc.tokensStatus, "Revoking " + token.name + "...", "");
    request("POST", TOKENS + "/" + encodeURIComponent(String(token.id)) + "/revoke", {}).then(function (result) {
      if (handleAuth(result.status, result.body)) { return; }
      setBusy(revoke, false);
      if (result.status === 200 && result.body && result.body.ok === true) {
        note(acc.tokensStatus, "Revoked " + token.name + ".", "ok");
        loadTokens();
        loadAudit();
        acc.tokensStatus.focus();
        return;
      }
      note(acc.tokensStatus, errorText(result.status, result.body), "bad");
      if (focusable(revoke)) { revoke.focus(); }
    }, function (err) {
      setBusy(revoke, false);
      note(acc.tokensStatus, err.message, "bad");
      if (focusable(revoke)) { revoke.focus(); }
    });
  }

  function showNewToken(name, token, notice) {
    acc.created.textContent = "";
    var heading = make("h3", "", "New token for " + name);
    heading.id = "new-token-title";
    acc.created.appendChild(heading);
    acc.created.setAttribute("role", "region");
    acc.created.setAttribute("aria-labelledby", "new-token-title");
    var warning = make("p", "warning", typeof notice === "string" && notice ? notice :
      "Copy this token now and give it to its owner through a private channel. It will not be shown again.");
    warning.id = "new-token-warning";
    acc.created.appendChild(warning);
    var label = make("label", "lab", "Token for " + name + " (shown once)");
    label.htmlFor = "new-token-value";
    acc.created.appendChild(label);
    var line = make("div", "addr");
    var field = make("input", "secret");
    field.type = "text";
    field.id = "new-token-value";
    field.readOnly = true;
    field.spellcheck = false;
    field.autocomplete = "off";
    field.value = token;
    field.setAttribute("aria-describedby", "new-token-warning");
    field.addEventListener("focus", function () { field.select(); });
    line.appendChild(field);
    var copied = make("p", "status", "");
    copied.setAttribute("role", "status");
    var copy = button("Copy token", "btn", "Copy token for " + name);
    var done = button("Done, hide it", "btn soft", "Done, hide it: the token for " + name);
    copy.addEventListener("click", function () {
      field.focus();
      field.select();
      if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(field.value).then(function () {
          note(copied, "Copied to the clipboard.", "ok");
        }, function () {
          note(copied, "Copying did not work: the token is selected, press Ctrl+C or Cmd+C.", "bad");
        });
      } else {
        note(copied, "The token is selected: press Ctrl+C or Cmd+C to copy it.", "");
      }
    });
    done.addEventListener("click", function () {
      clearNewToken();
      note(acc.tokensStatus, "The token for " + name + " is hidden. It cannot be shown again.", "");
      acc.name.focus();
    });
    line.appendChild(copy);
    line.appendChild(done);
    acc.created.appendChild(line);
    acc.created.appendChild(copied);
    acc.created.hidden = false;
    window.addEventListener("beforeunload", keepNewToken);
    field.focus();
  }

  acc.form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (isBusy(acc.create)) { return; }
    var name = acc.name.value.trim();
    if (!NAME_RULE.test(name)) {
      note(acc.tokensStatus, "Use 1 to 64 letters, digits, '.', '_' or '-', starting with a letter or digit.", "bad");
      acc.name.focus();
      return;
    }
    setBusy(acc.create, true);
    clearNewToken();
    note(acc.tokensStatus, "Creating a token for " + name + "...", "");
    request("POST", TOKENS, { name: name }).then(function (result) {
      setBusy(acc.create, false);
      if (handleAuth(result.status, result.body)) { return; }
      if (result.status === 201 && result.body && typeof result.body.token === "string") {
        acc.name.value = "";
        note(acc.tokensStatus, "Created a token for " + name + ".", "ok");
        showNewToken(name, result.body.token, result.body.notice);
        loadTokens();
        loadAudit();
        return;
      }
      note(acc.tokensStatus, errorText(result.status, result.body), "bad");
      acc.name.focus();
    }, function (err) {
      setBusy(acc.create, false);
      note(acc.tokensStatus, err.message, "bad");
      acc.name.focus();
    });
  });

  // ----- people -----
  function loadPeople() { fetchInto(PEOPLE, acc.people, renderPeople); }

  function hasRole(person, role) {
    return Array.isArray(person.roles) && person.roles.indexOf(role) >= 0;
  }

  function hasAdminRole(person) { return hasRole(person, "admin"); }

  // "role granted in Commonbook by <who> on <date>", from {by, at}; such a role outlasts removal from a group.
  function grantText(grant) {
    var by = grant && typeof grant.by === "string" && grant.by ? grant.by : "someone who was removed since";
    return "role granted in Commonbook by " + by + " on " + dateOr(grant && grant.at, "an unknown date");
  }

  function roleGrant(person, role) {
    return person.granted && typeof person.granted === "object" ? person.granted[role] : null;
  }

  function adminGrant(person) { return roleGrant(person, "admin"); }

  function adminReasons(person) {
    var why = [];
    if (person.idp_admin === "group") { why.push("yes, by group (at last sign-in)"); }
    if (person.idp_admin === "email") { why.push("yes, by e-mail address (at last sign-in)"); }
    if (hasAdminRole(person)) { why.push("yes, " + grantText(adminGrant(person))); }
    return why.length ? why.join("; ") : "no";
  }

  function personName(person) {
    var name = typeof person.name === "string" && person.name ? person.name : "(no name)";
    return person.me === true ? name + " (you)" : name;
  }

  function renderPeople(body, target) {
    if (body.oidc !== true) {
      target.appendChild(make("p", "hint", "Sign-in with an identity provider is not set up, so nobody signs in here."));
    }
    var people = Array.isArray(body.people) ? body.people : [];
    acc.portal = body.portal === true;  // the portal is on: show its member role too
    var t = table("People who signed in", ["Name", "E-mail", "Last sign-in", "Administrator"]
      .concat(acc.portal ? ["Portal member role"] : [], ["Action"]));
    people.forEach(function (person) {
      if (!person || typeof person.id !== "number") { return; }
      var row = rowOf(t);
      var email = typeof person.email === "string" ? person.email : "";
      row.filterText = (personName(person) + " " + email).toLowerCase();
      rowHead(row, personName(person));
      cell(row, email ? email + (person.email_verified === true ? "" : " (not verified)") : "-");
      timeCell(row, person.last_sign_in, "-");
      var reasons = cell(row, adminReasons(person));
      if (hasAdminRole(person)) { reasons.className = "granted"; }
      if (acc.portal) {
        cell(row, hasRole(person, "member") ? "yes, " + grantText(roleGrant(person, "member")) : "no");
      }
      offerPerson(cell(row, ""), person);
      t.body.appendChild(row);
    });
    var n = t.body.children.length;
    setCount("people", n);
    if (!n) {
      acc.peopleFilterBox.hidden = true;
      acc.peopleShown.textContent = "";
      target.appendChild(make("p", "none", "Nobody has signed in yet. A person must sign in once before they can get a role."));
      return;
    }
    acc.peopleFilterBox.hidden = false;
    target.appendChild(t.wrap);
    filterPeople(true);
  }

  // The filter hides rows that do not contain the typed text in the name or e-mail address; the count follows a
  // moment after typing stops, so a screen reader hears it once.
  var filterTimer = 0;
  function filterPeople(now) {
    var words = acc.peopleFilter.value.trim().toLowerCase();
    var rows = acc.people.querySelectorAll("tbody tr");
    var shown = 0;
    Array.prototype.forEach.call(rows, function (row) {
      row.hidden = !!words && String(row.filterText || "").indexOf(words) < 0;
      if (!row.hidden) { shown++; }
    });
    window.clearTimeout(filterTimer);
    function say() {
      acc.peopleShown.textContent = words ? "Showing " + shown + " of " + rows.length + " people." :
        rows.length + (rows.length === 1 ? " person." : " people.");
    }
    if (now) { say(); } else { filterTimer = window.setTimeout(say, 600); }
  }
  acc.peopleFilter.addEventListener("input", function () { filterPeople(false); });

  var PERSON_CHANGES = {
    grant: {
      path: "/grant", body: { role: "admin" }, label: "Make administrator", className: "soft",
      question: function (name) { return "Make " + name + " an administrator of Commonbook?"; },
      consequence: "The role counts from their next sign-in and stays when they leave an administrator group at " +
        "the identity provider, until someone takes it away here.",
      yes: "Yes, make administrator",
      done: function (name) { return name + " is an administrator from their next sign-in."; }
    },
    revoke: {
      path: "/revoke", body: { role: "admin" }, label: "Take away administrator role", className: "danger",
      question: function (name) { return "Take the administrator role away from " + name + "?"; },
      consequence: "A session that rests on it ends at once. Administrators by group or e-mail address stay.",
      yes: "Yes, take it away",
      done: function (name) { return name + " no longer has the administrator role."; }
    },
    grantMember: {
      path: "/grant", body: { role: "member" }, label: "Give portal access", className: "soft",
      question: function (name) { return "Let " + name + " into the portal?"; },
      consequence: "They can use the portal from their next sign-in, also when they are in none of its member groups.",
      yes: "Yes, give access",
      done: function (name) { return name + " can use the portal from their next sign-in."; }
    },
    revokeMember: {
      path: "/revoke", body: { role: "member" }, label: "Take away portal access", className: "danger",
      question: function (name) { return "Take the portal member role away from " + name + "?"; },
      consequence: "It counts from their next sign-in.",
      yes: "Yes, take it away",
      done: function (name) { return name + " no longer has the portal member role."; }
    },
    forget: {
      path: "/forget", body: {}, label: "Remove person", className: "danger",
      question: function (name) { return "Remove " + name + " from Commonbook?"; },
      consequence: "Name, e-mail address, roles and guideline confirmations are deleted. This cannot be undone. " +
        "They are added again when they sign in.",
      yes: "Yes, remove",
      done: function (name) { return name + " was removed."; }
    }
  };

  function offerPerson(action, person) {
    action.textContent = "";
    if (person.me === true) {
      action.appendChild(make("span", "hint", "Another administrator can change this."));
      return;
    }
    var name = personName(person);
    var box = make("div", "actions");
    var kinds = [hasAdminRole(person) ? "revoke" : "grant"];
    if (acc.portal) { kinds.push(hasRole(person, "member") ? "revokeMember" : "grantMember"); }
    var buttons = [];
    function choice(kind, parent) {
      var spec = PERSON_CHANGES[kind];
      var node = button(spec.label, "btn sm " + spec.className, spec.label + ": " + name);
      node.addEventListener("click", function () {
        askConfirm(node, spec.question(name), spec.consequence, spec.yes, spec.className === "danger", function () {
          changePerson(node, buttons, person, kind);
        });
      });
      buttons.push(node);
      parent.appendChild(node);
    }
    kinds.forEach(function (kind) { choice(kind, box); });
    // Removing a person deletes data: one step further away than the routine role changes.
    var more = make("details", "more");
    more.appendChild(make("summary", "", "More"));
    choice("forget", more);
    box.appendChild(more);
    action.appendChild(box);
  }

  function changePerson(trigger, buttons, person, kind) {
    var spec = PERSON_CHANGES[kind];
    var name = personName(person);
    function busy(on) { buttons.forEach(function (node) { setBusy(node, on); }); }
    busy(true);
    note(acc.peopleStatus, "Working on " + name + "...", "");
    request("POST", PEOPLE + "/" + encodeURIComponent(String(person.id)) + spec.path, spec.body).then(function (result) {
      if (handleAuth(result.status, result.body)) { return; }
      busy(false);
      if (result.status === 200 && result.body && result.body.ok === true) {
        note(acc.peopleStatus, spec.done(name), "ok");
        loadPeople();
        if (config.portal) { loadConfirmations(); }
        loadAdmins();
        loadAudit();
        acc.peopleStatus.focus();
        return;
      }
      note(acc.peopleStatus, errorText(result.status, result.body), "bad");
      if (focusable(trigger)) { trigger.focus(); }
    }, function (err) {
      busy(false);
      note(acc.peopleStatus, err.message, "bad");
      if (focusable(trigger)) { trigger.focus(); }
    });
  }

  // ----- administrators -----
  function loadAdmins() { fetchInto(ADMINISTRATORS, acc.admins, renderAdmins); }

  function viaText(via) {
    if (via === "group") { return "group at the identity provider (at last sign-in)"; }
    if (via === "email") { return "e-mail address in the settings (at last sign-in)"; }
    return String(via);
  }

  function renderAdmins(body, target) {
    target.appendChild(make("p", "hint", "Administrators from the environment cannot be removed on this page; " +
      "change the settings of the deployment for that."));
    if (body.database === false) {
      target.appendChild(make("p", "error", "The database is not reachable: people are not shown."));
    }
    var tokens = Array.isArray(body.tokens) ? body.tokens : [];
    addList(target, "Tokens named in COMMONBOOK_ADMINS", tokens.map(function (t) { return String(t && t.name); }), "None");
    if (body.oidc === true) {
      addList(target, "Groups in COMMONBOOK_OIDC_ADMIN_GROUPS (claim " + String(body.groups_claim) + ")",
        stringList(body.groups), "None");
      addList(target, "E-mail addresses in COMMONBOOK_OIDC_ADMIN_EMAILS", stringList(body.emails), "None");
    }
    var people = (Array.isArray(body.people) ? body.people : []).filter(function (p) { return p && typeof p === "object"; });
    function line(p) {
      var name = typeof p.name === "string" && p.name ? p.name : "(no name)";
      var via = Array.isArray(p.via) ? p.via.map(function (v) {
        return v === "role" ? grantText(p.role_granted) : viaText(v);
      }).join("; ") : "";
      return name + (p.me === true ? " (you)" : "") + (p.email ? " <" + String(p.email) + ">" : "") + ": " + via;
    }
    var granted = people.filter(function (p) { return p.role_granted && typeof p.role_granted === "object"; });
    addList(target, "People who are administrators by group or e-mail address",
      people.filter(function (p) { return granted.indexOf(p) < 0; }).map(line), "None yet");
    target.appendChild(make("h3", "granted", "People with an administrator role granted in Commonbook"));
    target.appendChild(make("p", "hint", "The exception: such a role stays when the person leaves the group at the " +
      "identity provider. Take it away here when it is no longer needed."));
    if (!granted.length) { target.appendChild(make("p", "none", "None")); return; }
    var list = make("ul", "");
    granted.forEach(function (p) { list.appendChild(make("li", "granted", line(p))); });
    target.appendChild(list);
  }

  // ----- audit -----
  function loadAudit() { fetchInto(AUDIT, acc.audit, renderAudit); }

  var AUDIT_TEXT = {
    token_create: "Created token",
    token_revoke: "Revoked token",
    role_grant: "Gave role",
    role_revoke: "Took away role",
    person_forget: "Removed person",
    review_set: "Set AI review",
    review_off: "Turned off AI review",
    proposal_approve: "Approved proposal",
    proposal_reject: "Rejected proposal",
    shared_withdraw: "Withdrew",
    shared_restore: "Put back an earlier version"
  };

  function renderAudit(body, target) {
    var entries = (Array.isArray(body.entries) ? body.entries : []).filter(function (entry) {
      return entry && typeof entry === "object";
    });
    if (!entries.length) {
      acc.auditFilterBox.hidden = true;
      acc.auditShown.textContent = "";
      target.appendChild(make("p", "none", "Nothing changed yet."));
      return;
    }
    var t = table("Changes, newest first", ["When", "Who", "What", "Target"]);
    entries.forEach(function (entry) {
      var row = rowOf(t);
      row.action = String(entry.action);
      rowHead(row, "").appendChild(timeNode(entry.at, "-"));
      cell(row, entry.actor ? String(entry.actor) : "unknown");
      var what = Object.prototype.hasOwnProperty.call(AUDIT_TEXT, entry.action) ? AUDIT_TEXT[entry.action] : String(entry.action);
      cell(row, what + (entry.role ? " " + String(entry.role) : ""));
      cell(row, entry.target ? String(entry.target) : "-");
      t.body.appendChild(row);
    });
    acc.auditFilterBox.hidden = false;
    target.appendChild(t.wrap);
    filterAudit();
  }

  function filterAudit() {
    var action = acc.auditFilter.value;
    var rows = acc.audit.querySelectorAll("tbody tr");
    var shown = 0;
    Array.prototype.forEach.call(rows, function (row) {
      row.hidden = !!action && row.action !== action;
      if (!row.hidden) { shown++; }
    });
    var latest = rows.length >= AUDIT_LIMIT ? "the latest " + rows.length + " changes" :
      rows.length + (rows.length === 1 ? " change" : " changes");
    acc.auditShown.textContent = action ? "Showing " + shown + " of " + latest + "." : "Showing " + latest + ".";
  }
  acc.auditFilter.addEventListener("change", filterAudit);

  // ----- guideline confirmations (only with the portal on) -----
  function loadConfirmations() { fetchInto(CONFIRMATIONS, acc.conf, renderConfirmations); }

  function count(value) { return typeof value === "number" && isFinite(value) ? value : 0; }
  function people(n) { return n === 1 ? "1 person" : n + " people"; }

  function renderConfirmations(body, target) {
    var guidelines = (Array.isArray(body.guidelines) ? body.guidelines : []).filter(function (g) {
      return g && typeof g === "object" && typeof g.id === "string";
    });
    target.appendChild(make("p", "counts", "Commonbook knows " + people(count(body.people_known)) + " who signed in."));
    if (body.limited === true) {
      target.appendChild(make("p", "hint", "Counted from the latest " + count(body.rows_max) +
        " confirmations; older ones are left out."));
    }
    if (!guidelines.length) {
      acc.confForm.hidden = true;
      target.appendChild(make("p", "none", "The portal has no guidelines yet."));
      return;
    }
    var t = table("Confirmations per guideline", ["Guideline", "Confirmed the current version",
      "Confirmed an older version only", "Not the current version", "Versions confirmed"]);
    guidelines.forEach(function (g) {
      var row = rowOf(t);
      rowHead(row, typeof g.title === "string" && g.title ? g.title : g.id);
      cell(row, String(count(g.current)));
      cell(row, String(count(g.older)));
      cell(row, String(count(g.missing)));  // the same three numbers as the portal's page
      var versions = (Array.isArray(g.versions) ? g.versions : []).filter(function (v) { return v && typeof v === "object"; });
      cell(row, versions.length ? versions.map(function (v) {
        return String(v.version).slice(0, 12) + (v.current === true ? " (current)" : "") + ": " + people(count(v.people));
      }).join("; ") : "None yet");
      t.body.appendChild(row);
    });
    target.appendChild(t.wrap);
    var keep = acc.confGuideline.value;
    acc.confGuideline.textContent = "";
    guidelines.forEach(function (g) {
      var option = make("option", "", typeof g.title === "string" && g.title ? g.title : g.id);
      option.value = g.id;
      acc.confGuideline.appendChild(option);
    });
    if (guidelines.some(function (g) { return g.id === keep; })) { acc.confGuideline.value = keep; }
    acc.confForm.hidden = false;
  }

  var STATE_TEXT = { current: "Confirmed the current version", older: "Confirmed an older version only",
    open: "Confirmed no version", missing: "Not the current version" };

  function namesSentence(n, state, title) {
    var many = n !== 1;
    if (state === "missing") { return people(n) + (many ? " have" : " has") + " not confirmed the current version of " + title + "."; }
    if (state === "open") { return people(n) + " confirmed no version of " + title + "."; }
    if (state === "older") { return people(n) + " confirmed only an older version of " + title + "."; }
    if (state === "current") { return people(n) + " confirmed the current version of " + title + "."; }
    return people(n) + " who signed in, with their state for " + title + ".";
  }

  function renderNames(body, target, gid, state) {
    var all = (Array.isArray(body.people) ? body.people : []).filter(function (p) { return p && typeof p === "object"; });
    var shown = state === "all" ? all : all.filter(function (p) {
      return state === "missing" ? p.state !== "current" : p.state === state;
    });
    var guideline = body.guideline && typeof body.guideline === "object" ? body.guideline : {};
    var title = typeof guideline.title === "string" && guideline.title ? guideline.title : gid;
    note(acc.confStatus, namesSentence(shown.length, state, title), "");
    if (!shown.length) { target.appendChild(make("p", "none", "Nobody in this list.")); return; }
    var t = table(title + ": " + (state === "all" ? "everyone who signed in" : STATE_TEXT[state].toLowerCase()),
      ["Name", "E-mail", "State", "Confirmed on"]);
    shown.forEach(function (p) {
      var row = rowOf(t);
      rowHead(row, typeof p.name === "string" && p.name ? p.name : "(no name)");
      cell(row, typeof p.email === "string" && p.email ? p.email : "-");
      var what = Object.prototype.hasOwnProperty.call(STATE_TEXT, p.state) ? STATE_TEXT[p.state] : String(p.state);
      cell(row, p.state === "older" && typeof p.version === "string" ? what + " (" + p.version.slice(0, 12) + ")" : what);
      timeCell(row, p.at, "-");
      t.body.appendChild(row);
    });
    target.appendChild(t.wrap);
    var file = "guideline-confirmations-" + gid.replace(/[^A-Za-z0-9._-]/g, "-") + "-" + state + ".csv";
    var actions = make("div", "actions");
    var csv = button("Download as CSV", "btn soft", "Download as CSV: this list");
    csv.addEventListener("click", function () {
      download(CONFIRMATIONS + ".csv?guideline=" + encodeURIComponent(gid) + "&state=" + encodeURIComponent(state),
               file, acc.confStatus, csv);
    });
    actions.appendChild(csv);
    target.appendChild(actions);
  }

  acc.confForm.addEventListener("submit", function (event) {
    event.preventDefault();
    var gid = acc.confGuideline.value;
    var state = acc.confState.value;
    if (!gid) { return; }
    fetchInto(CONFIRMATIONS + "?guideline=" + encodeURIComponent(gid), acc.confPeople, function (body, target) {
      renderNames(body, target, gid, state);
    });
  });

  // Fetches a file with this tab's sign-in and hands it to the browser as a download; nothing is kept afterwards.
  function download(path, filename, statusNode, trigger) {
    if (isBusy(trigger)) { return; }
    setBusy(trigger, true);
    note(statusNode, "Preparing " + filename + "...", "");
    request("GET", path).then(function (result) {
      setBusy(trigger, false);
      if (handleAuth(result.status, result.body)) { return; }
      if (result.status !== 200 || typeof result.text !== "string") {
        note(statusNode, errorText(result.status, result.body), "bad");
        return;
      }
      var url = URL.createObjectURL(new Blob([result.text], { type: "text/csv;charset=utf-8" }));
      var link = make("a", "", filename);
      link.href = url;
      link.download = filename;
      link.hidden = true;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(function () { URL.revokeObjectURL(url); }, 10000);
      note(statusNode, "Downloaded " + filename + ".", "ok");
    }, function (err) {
      setBusy(trigger, false);
      note(statusNode, err.message, "bad");
    });
  }
"""
