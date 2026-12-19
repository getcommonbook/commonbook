# SPDX-License-Identifier: AGPL-3.0-or-later
"""The admin page's sections for tokens, people, administrators and the audit (accounts.py).

admin_page.py puts these three parts into its one style element, its main element and its one script, so the page
keeps exactly one inline style and one inline script, both hashed in the Content-Security-Policy. The script part runs
inside the page's own function and uses its helpers (request, handleAuth, make, formatDate, errorText, addList, config).
Server text goes into the page with textContent only. A new token is shown once, in a read-only field, until the
administrator presses "Done, hide it"; it is never stored in the browser.
"""

STYLE: str = r"""
.accounts { margin-top: 2rem; padding-top: 1rem; border-top: 1px solid var(--line); }
input[type="text"] {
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
input.secret { max-width: 100%; font: 0.95rem/1.4 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.warning { color: var(--warn); font-weight: 700; }
.table-wrap { overflow-x: auto; margin: 0.5rem 0 1rem; }
table { border-collapse: collapse; width: 100%; font-size: 0.95rem; }
caption { text-align: left; font-weight: 600; padding: 0 0 0.25rem; }
th, td { text-align: left; vertical-align: top; padding: 0.4rem 0.5rem; border-bottom: 1px solid var(--line);
  overflow-wrap: anywhere; }
td .actions { margin-top: 0; }
.granted { color: var(--warn); font-weight: 700; }
"""

SECTIONS: str = r"""
  <section id="tokens-view" class="accounts" aria-labelledby="tokens-title" hidden>
    <h2 id="tokens-title">Agent tokens</h2>
    <p class="hint">Agents connect with a token. Tokens from the environment are shown but can only be changed where
      they are defined. Last use is written about once a minute.</p>
    <form id="token-form" autocomplete="off" hidden>
      <label for="token-name">Name of the agent for a new token</label>
      <p class="hint" id="token-name-hint">1 to 64 letters, digits, '.', '_' or '-', starting with a letter or digit.</p>
      <input type="text" id="token-name" name="token-name" autocomplete="off" spellcheck="false" maxlength="64"
        aria-describedby="token-name-hint" required>
      <div class="bar"><button type="submit" class="primary" id="token-create">Create token</button></div>
    </form>
    <div id="new-token" class="card" hidden></div>
    <p class="status" id="tokens-status" role="status" aria-live="polite" tabindex="-1"></p>
    <div id="tokens"></div>
  </section>
  <section id="people-view" class="accounts" aria-labelledby="people-title" hidden>
    <h2 id="people-title">People and roles</h2>
    <p class="hint">Everyone who signed in with the identity provider at least once. Administrators by group or e-mail
      address come from the settings and stay administrators whatever you do here.</p>
    <p class="status" id="people-status" role="status" aria-live="polite" tabindex="-1"></p>
    <div id="people"></div>
  </section>
  <section id="admins-view" class="accounts" aria-labelledby="admins-title" hidden>
    <h2 id="admins-title">Administrators and why</h2>
    <div id="admins"></div>
  </section>
  <section id="audit-view" class="accounts" aria-labelledby="audit-title" hidden>
    <h2 id="audit-title">Audit trail</h2>
    <p class="hint">Every token created or revoked and every role given or taken away, newest first.</p>
    <div id="audit"></div>
  </section>
"""

SCRIPT: str = r"""
  // ---------- tokens, people, administrators and the audit ----------
  var TOKENS = "/admin/api/tokens";
  var PEOPLE = "/admin/api/people";
  var ADMINISTRATORS = "/admin/api/administrators";
  var AUDIT = "/admin/api/audit";
  var NAME_RULE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  var accountsSerial = 0;

  var acc = {
    views: ["tokens-view", "people-view", "admins-view", "audit-view"].map(function (id) {
      return document.getElementById(id);
    }),
    form: document.getElementById("token-form"),
    name: document.getElementById("token-name"),
    create: document.getElementById("token-create"),
    created: document.getElementById("new-token"),
    tokensStatus: document.getElementById("tokens-status"),
    tokens: document.getElementById("tokens"),
    peopleStatus: document.getElementById("people-status"),
    people: document.getElementById("people"),
    admins: document.getElementById("admins"),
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

  function clearNewToken() {
    acc.created.textContent = "";
    acc.created.hidden = true;
  }

  function clearAccounts() {
    accountsSerial++;
    acc.views.forEach(function (view) { view.hidden = true; });
    clearNewToken();
    [acc.tokens, acc.people, acc.admins, acc.audit].forEach(function (node) { node.textContent = ""; });
    note(acc.tokensStatus, "", "");
    note(acc.peopleStatus, "", "");
  }

  function loadAccounts() {
    if (!config.accounts) { clearAccounts(); return; }
    accountsSerial++;
    acc.views.forEach(function (view) { view.hidden = false; });
    loadTokens();
    loadPeople();
    loadAdmins();
    loadAudit();
  }

  function table(caption, headers) {
    var wrap = make("div", "table-wrap");
    wrap.setAttribute("role", "region");
    wrap.setAttribute("aria-label", caption);
    wrap.tabIndex = 0;
    var node = make("table", "");
    node.appendChild(make("caption", "", caption));
    var head = make("thead", "");
    var row = make("tr", "");
    headers.forEach(function (text) {
      var th = make("th", "", text);
      th.scope = "col";
      row.appendChild(th);
    });
    head.appendChild(row);
    node.appendChild(head);
    var body = make("tbody", "");
    node.appendChild(body);
    wrap.appendChild(node);
    return { wrap: wrap, body: body };
  }

  function rowHead(row, text) {
    var th = make("th", "", text);
    th.scope = "row";
    row.appendChild(th);
  }

  function cell(row, text) {
    var td = make("td", "", text);
    row.appendChild(td);
    return td;
  }

  function dateOr(value, otherwise) {
    return typeof value === "string" && value ? formatDate(value) : otherwise;
  }

  // GET one account route into `target`; `render(body, target)` fills it.
  function fetchInto(path, target, render) {
    var serial = accountsSerial;
    target.textContent = "";
    target.appendChild(make("p", "hint", "Loading..."));
    request("GET", path).then(function (result) {
      if (serial !== accountsSerial) { return; }
      if (handleAuth(result.status, result.body)) { return; }
      target.textContent = "";
      if (result.status !== 200 || !result.body || typeof result.body !== "object") {
        target.appendChild(make("p", "error", errorText(result.status, result.body)));
        return;
      }
      render(result.body, target);
    }, function (err) {
      if (serial !== accountsSerial) { return; }
      target.textContent = "";
      target.appendChild(make("p", "error", err.message));
    });
  }

  // ----- tokens -----
  function loadTokens() { fetchInto(TOKENS, acc.tokens, renderTokens); }

  function tokenState(token) {
    if (token.revoked_at) {
      return "Revoked " + dateOr(token.revoked_at, "") + (token.revoked_by ? " by " + String(token.revoked_by) : "");
    }
    if (token.ignored === true) { return "Ignored: the environment has a token with this name"; }
    return token.admin === true ? "Active, administrator" : "Active";
  }

  function renderTokens(body, target) {
    acc.form.hidden = body.can_create !== true;
    if (body.database === false) {
      target.appendChild(make("p", "error", "The database is not reachable: only tokens from the environment are shown."));
    }
    var tokens = Array.isArray(body.tokens) ? body.tokens : [];
    var t = table("Agent tokens", ["Name", "Defined in", "Created", "Last used", "State", "Action"]);
    tokens.forEach(function (token) {
      if (!token || typeof token.name !== "string") { return; }
      var env = token.source === "environment";
      var row = make("tr", "");
      rowHead(row, token.name);
      cell(row, env ? "Environment: " + String(token.defined_in) : "Commonbook");
      cell(row, env ? "-" : dateOr(token.created_at, "-") + (token.created_by ? " by " + String(token.created_by) : ""));
      cell(row, dateOr(token.last_used_at, "Never"));
      cell(row, tokenState(token));
      var action = cell(row, "");
      if (env) {
        action.textContent = "Read-only: change it in " + String(token.defined_in);
      } else if (!token.revoked_at) {
        offerRevoke(action, token);
      }
      t.body.appendChild(row);
    });
    if (!t.body.children.length) { target.appendChild(make("p", "none", "No tokens.")); return; }
    target.appendChild(t.wrap);
  }

  function offerRevoke(action, token) {
    action.textContent = "";
    var revoke = button("Revoke", "danger", "Revoke token " + token.name);
    revoke.addEventListener("click", function () { confirmRevoke(action, token); });
    action.appendChild(revoke);
  }

  function confirmRevoke(action, token) {
    action.textContent = "";
    var box = make("div", "actions");
    box.appendChild(make("span", "confirm", "Revoke " + token.name + "? An agent that uses it is refused from its next request."));
    var yes = button("Yes, revoke", "danger", "Yes, revoke token " + token.name);
    var cancel = button("Cancel", "", "Cancel revoking token " + token.name);
    cancel.addEventListener("click", function () {
      offerRevoke(action, token);
      action.querySelector("button").focus();
    });
    yes.addEventListener("click", function () {
      yes.disabled = true;
      cancel.disabled = true;
      note(acc.tokensStatus, "Revoking " + token.name + "...", "");
      request("POST", TOKENS + "/" + encodeURIComponent(String(token.id)) + "/revoke", {}).then(function (result) {
        if (handleAuth(result.status, result.body)) { return; }
        if (result.status === 200 && result.body && result.body.ok === true) {
          note(acc.tokensStatus, "Revoked " + token.name + ".", "ok");
          loadTokens();
          loadAudit();
          acc.tokensStatus.focus();
          return;
        }
        note(acc.tokensStatus, errorText(result.status, result.body), "bad");
        offerRevoke(action, token);
        action.querySelector("button").focus();
      }, function (err) {
        note(acc.tokensStatus, err.message, "bad");
        offerRevoke(action, token);
        action.querySelector("button").focus();
      });
    });
    box.appendChild(yes);
    box.appendChild(cancel);
    action.appendChild(box);
    cancel.focus();
  }

  function showNewToken(name, token, notice) {
    acc.created.textContent = "";
    var heading = make("h3", "", "New token for " + name);
    heading.id = "new-token-title";
    acc.created.appendChild(heading);
    acc.created.setAttribute("role", "region");
    acc.created.setAttribute("aria-labelledby", "new-token-title");
    var warning = make("p", "warning", typeof notice === "string" && notice ? notice :
      "Copy this token now. It will not be shown again.");
    warning.id = "new-token-warning";
    acc.created.appendChild(warning);
    var label = make("label", "", "Token for " + name + " (shown once)");
    label.htmlFor = "new-token-value";
    acc.created.appendChild(label);
    var field = make("input", "secret");
    field.type = "text";
    field.id = "new-token-value";
    field.readOnly = true;
    field.spellcheck = false;
    field.autocomplete = "off";
    field.value = token;
    field.setAttribute("aria-describedby", "new-token-warning");
    field.addEventListener("focus", function () { field.select(); });
    acc.created.appendChild(field);
    var copied = make("p", "status", "");
    copied.setAttribute("role", "status");
    var box = make("div", "actions");
    var copy = button("Copy token", "primary", "Copy the token for " + name);
    var done = button("Done, hide it", "", "Done: hide the token for " + name);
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
      acc.name.focus();
    });
    box.appendChild(copy);
    box.appendChild(done);
    acc.created.appendChild(box);
    acc.created.appendChild(copied);
    acc.created.hidden = false;
    field.focus();
  }

  acc.form.addEventListener("submit", function (event) {
    event.preventDefault();
    var name = acc.name.value.trim();
    if (!NAME_RULE.test(name)) {
      note(acc.tokensStatus, "Use 1 to 64 letters, digits, '.', '_' or '-', starting with a letter or digit.", "bad");
      acc.name.focus();
      return;
    }
    acc.create.disabled = true;
    clearNewToken();
    note(acc.tokensStatus, "Creating a token for " + name + "...", "");
    request("POST", TOKENS, { name: name }).then(function (result) {
      acc.create.disabled = false;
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
      acc.create.disabled = false;
      note(acc.tokensStatus, err.message, "bad");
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
      var row = make("tr", "");
      rowHead(row, personName(person));
      cell(row, typeof person.email === "string" && person.email ?
        person.email + (person.email_verified === true ? "" : " (not verified)") : "-");
      cell(row, dateOr(person.last_sign_in, "-"));
      var reasons = cell(row, adminReasons(person));
      if (hasAdminRole(person)) { reasons.className = "granted"; }
      if (acc.portal) {
        cell(row, hasRole(person, "member") ? "yes, " + grantText(roleGrant(person, "member")) : "no");
      }
      offerPerson(cell(row, ""), person);
      t.body.appendChild(row);
    });
    if (!t.body.children.length) {
      target.appendChild(make("p", "none", "Nobody has signed in yet. A person must sign in once before they can get a role."));
      return;
    }
    target.appendChild(t.wrap);
  }

  var PERSON_CHANGES = {
    grant: {
      path: "/grant", body: { role: "admin" }, label: "Make administrator", className: "primary",
      question: function (name) { return "Make " + name + " an administrator of Commonbook?"; },
      yes: "Yes, make administrator",
      done: function (name) { return name + " is an administrator from their next sign-in."; }
    },
    revoke: {
      path: "/revoke", body: { role: "admin" }, label: "Take away administrator role", className: "danger",
      question: function (name) { return "Take the administrator role away from " + name + "? A session that rests on it ends at once."; },
      yes: "Yes, take it away",
      done: function (name) { return name + " no longer has the administrator role."; }
    },
    grantMember: {
      path: "/grant", body: { role: "member" }, label: "Give portal access", className: "",
      question: function (name) { return "Let " + name + " into the portal, also outside its member groups?"; },
      yes: "Yes, give access",
      done: function (name) { return name + " can use the portal from their next sign-in."; }
    },
    revokeMember: {
      path: "/revoke", body: { role: "member" }, label: "Take away portal access", className: "danger",
      question: function (name) { return "Take the portal member role away from " + name + "? It counts from their next sign-in."; },
      yes: "Yes, take it away",
      done: function (name) { return name + " no longer has the portal member role."; }
    },
    forget: {
      path: "/forget", body: {}, label: "Remove person", className: "danger",
      question: function (name) { return "Remove " + name + " from Commonbook? Name, e-mail address, roles and guideline confirmations are deleted. They are added again when they sign in."; },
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
    kinds.concat(["forget"]).forEach(function (kind) {
      var spec = PERSON_CHANGES[kind];
      var choice = button(spec.label, spec.className, spec.label + ": " + name);
      choice.addEventListener("click", function () { confirmPerson(action, person, kind); });
      box.appendChild(choice);
    });
    action.appendChild(box);
  }

  function confirmPerson(action, person, kind) {
    var spec = PERSON_CHANGES[kind];
    var name = personName(person);
    action.textContent = "";
    var box = make("div", "actions");
    box.appendChild(make("span", "confirm", spec.question(name)));
    var yes = button(spec.yes, spec.className, spec.yes + ": " + name);
    var cancel = button("Cancel", "", "Cancel: " + spec.label + " " + name);
    cancel.addEventListener("click", function () {
      offerPerson(action, person);
      action.querySelector("button").focus();
    });
    yes.addEventListener("click", function () {
      yes.disabled = true;
      cancel.disabled = true;
      note(acc.peopleStatus, "Working on " + name + "...", "");
      request("POST", PEOPLE + "/" + encodeURIComponent(String(person.id)) + spec.path, spec.body).then(function (result) {
        if (handleAuth(result.status, result.body)) { return; }
        if (result.status === 200 && result.body && result.body.ok === true) {
          note(acc.peopleStatus, spec.done(name), "ok");
          loadPeople();
          loadAdmins();
          loadAudit();
          acc.peopleStatus.focus();
          return;
        }
        note(acc.peopleStatus, errorText(result.status, result.body), "bad");
        offerPerson(action, person);
        action.querySelector("button").focus();
      }, function (err) {
        note(acc.peopleStatus, err.message, "bad");
        offerPerson(action, person);
        action.querySelector("button").focus();
      });
    });
    box.appendChild(yes);
    box.appendChild(cancel);
    action.appendChild(box);
    cancel.focus();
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
    person_forget: "Removed person"
  };

  function renderAudit(body, target) {
    var entries = Array.isArray(body.entries) ? body.entries : [];
    if (!entries.length) { target.appendChild(make("p", "none", "Nothing changed yet.")); return; }
    var t = table("Changes, newest first", ["When", "Who", "What", "Target"]);
    entries.forEach(function (entry) {
      if (!entry || typeof entry !== "object") { return; }
      var row = make("tr", "");
      rowHead(row, dateOr(entry.at, "-"));
      cell(row, entry.actor ? String(entry.actor) : "unknown");
      var what = Object.prototype.hasOwnProperty.call(AUDIT_TEXT, entry.action) ? AUDIT_TEXT[entry.action] : String(entry.action);
      cell(row, what + (entry.role ? " " + String(entry.role) : ""));
      cell(row, entry.target ? String(entry.target) : "-");
      t.body.appendChild(row);
    });
    target.appendChild(t.wrap);
  }
"""
