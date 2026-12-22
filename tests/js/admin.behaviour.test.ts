// SPDX-License-Identifier: AGPL-3.0-or-later
// Behaviour tests for the admin page in jsdom, run with `bun test` in this folder. They read the page as the server
// sends it from admin.html, written first with `uv run python -m commonbook.mcp.admin_page > tests/js/admin.html`
// (CI does this; ADMIN_PAGE_HTML names another file). A fake fetch answers the admin API; nothing leaves the process.
// jsdom has no layout, so visibility is checked through `hidden`; the look is checked with screenshots, not here.
import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";

const HTML = readFileSync(process.env.ADMIN_PAGE_HTML || new URL("./admin.html", import.meta.url), "utf8");
const NOT_ADMIN = "this token is not an administrator";
const SHA = "0123456789abcdef0123456789abcdef01234567";

type Answer = { status: number; body?: unknown; text?: string };
type Route = (init: { method: string; body?: string; headers: Record<string, string> }) => Answer;

function page(routes: Record<string, Route>, storedToken = "") {
  const calls: { method: string; path: string; body?: string; headers: Record<string, string>; credentials: string }[] = [];
  const dom = new JSDOM(HTML, {
    url: "https://commonbook.example/admin",
    runScripts: "dangerously",
    pretendToBeVisual: true,
    beforeParse(window: any) {
      if (storedToken) { window.sessionStorage.setItem("commonbook-admin-token", storedToken); }
      const proto = window.HTMLDialogElement && window.HTMLDialogElement.prototype;
      if (proto && typeof proto.showModal !== "function") {
        // jsdom without <dialog> methods: the minimum the page relies on (open, close event, first focus).
        proto.showModal = function () { this.setAttribute("open", ""); };
        proto.close = function () {
          if (!this.hasAttribute("open")) { return; }
          this.removeAttribute("open");
          this.dispatchEvent(new window.Event("close"));
        };
        Object.defineProperty(proto, "open", { get() { return this.hasAttribute("open"); } });
      }
      window.URL.createObjectURL = () => "blob:fake";
      window.URL.revokeObjectURL = () => {};
      window.fetch = async (path: string, init: any) => {
        calls.push({ method: init.method, path, body: init.body, headers: init.headers, credentials: init.credentials });
        const key = `${init.method} ${path}`;
        const route = routes[key];
        const answer: Answer = route ? route(init) : { status: 404, body: { error: "no route " + key } };
        const text = answer.text ?? (answer.body === undefined ? "" : JSON.stringify(answer.body));
        return { status: answer.status, text: async () => text };
      };
    },
  });
  const w = dom.window as any;
  const d = w.document as Document;
  const $ = (sel: string) => d.querySelector(sel) as HTMLElement;
  return { dom, w, d, $, calls };
}

const settle = async (rounds = 20) => { for (let i = 0; i < rounds; i++) { await new Promise((r) => setTimeout(r, 0)); } };

const PROPOSAL = {
  id: 7, name: "disk-report", kind: "skill", sha: SHA, created: "2026-12-18T10:00:00+00:00",
  skill_md: "---\nname: disk-report\n---\nReports disk use.", checks: ["uses sudo"],
  review: { verdict: "doubt", summary: "Check the sudo call.", points: ["one point"] },
};

function adminRoutes(extra: Record<string, Route> = {}, config: Record<string, boolean> = { oidc: false, tokens: true, accounts: true, portal: true }): Record<string, Route> {
  return {
    "GET /admin/api/config": () => ({ status: 200, body: config }),
    "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [PROPOSAL] } }),
    "GET /admin/api/tokens": () => ({ status: 200, body: { can_create: true, database: true, tokens: [
      { name: "ci-bot", source: "database", created_at: "2026-12-01T08:00:00+00:00", last_used: null },
    ] } }),
    "GET /admin/api/people": () => ({ status: 200, body: { portal: true, people: [
      { id: 1, name: "Ada", email: "ada@example.org", email_verified: true, roles: [], me: true },
      { id: 2, name: "Bob", email: "bob@example.org", email_verified: true, roles: [] },
      { id: 3, name: "Cy", email: "cy@example.org", email_verified: false, roles: ["admin"],
        granted: { admin: { by: "Ada", at: "2026-12-02T08:00:00+00:00" } } },
    ] } }),
    "GET /admin/api/administrators": () => ({ status: 200, body: { tokens: [], people: [] } }),
    "GET /admin/api/audit": () => ({ status: 200, body: { entries: [
      { at: "2026-12-18T09:00:00+00:00", actor: "alice", action: "token_create", target: "ci-bot" },
      { at: "2026-12-18T09:30:00+00:00", actor: "alice", action: "role_grant", role: "admin", target: "Cy" },
    ] } }),
    "GET /admin/api/confirmations": () => ({ status: 200, body: { people_known: 3, limited: false, rows_max: 10000,
      guidelines: [{ id: "working-with-ai", title: "Working with AI", version: "v2", current: 1, older: 1, open: 1, missing: 2,
        versions: [{ version: "v2", current: true, people: 1 }, { version: "v1", current: false, people: 1 }] }] } }),
    "GET /admin/api/confirmations?guideline=working-with-ai": () => ({ status: 200, body: {
      guideline: { id: "working-with-ai", title: "Working with AI", version: "v2" },
      people: [
        { name: "Cy", email: "cy@example.org", state: "open", version: null, at: null },
        { name: "Bob", email: "bob@example.org", state: "older", version: "v1", at: "2026-11-01T10:00:00+00:00" },
        { name: "Ada", email: "ada@example.org", state: "current", version: "v2", at: "2026-12-18T10:00:00+00:00" },
      ] } }),
    ...extra,
  };
}

describe("sign-in", () => {
  test("without a stored token, focus lands on the token field", async () => {
    const { d, $ } = page(adminRoutes());
    await settle();
    expect($("#signin-view").hidden).toBe(false);
    expect($("#section-nav").hidden).toBe(true);
    expect(d.activeElement?.id).toBe("token");
  });

  test("an empty submit says so and keeps focus on the field", async () => {
    const { d, $, w } = page(adminRoutes());
    await settle();
    $("#signin-form").dispatchEvent(new w.Event("submit", { cancelable: true }));
    expect($("#signin-error").textContent).toBe("Paste your token first.");
    expect(d.activeElement?.id).toBe("token");
  });

  test("a token signs in: the proposals section takes focus, the token goes as a bearer header without cookies", async () => {
    const { d, $, w, calls } = page(adminRoutes());
    await settle();
    ($("#token") as HTMLInputElement).value = "alice-token";
    $("#signin-form").dispatchEvent(new w.Event("submit", { cancelable: true }));
    expect(d.activeElement?.id).toBe("list-view");
    await settle();
    const list = calls.find((c) => c.path === "/admin/api/proposals")!;
    expect(list.headers["Authorization"]).toBe("Bearer alice-token");
    expect(list.credentials).toBe("omit");
    expect(w.localStorage.length).toBe(0);
    expect($("#section-nav").hidden).toBe(false);
    expect($("#count-proposals").textContent).toBe(", 1");
  });

  test("only the server's not-an-administrator answer signs out", async () => {
    const other = page(adminRoutes({ "GET /admin/api/proposals": () => ({ status: 403, body: { error: "origin refused" } }) }), "t");
    await settle();
    expect(other.$("#signin-view").hidden).toBe(true);
    expect(other.$("#list-error").textContent).toBe("origin refused");

    const notAdmin = page(adminRoutes({ "GET /admin/api/proposals": () => ({ status: 403, body: { error: NOT_ADMIN } }) }), "t");
    await settle();
    expect(notAdmin.$("#signin-view").hidden).toBe(false);
    expect(notAdmin.$("#signin-error").textContent).toBe("This token is not an administrator.");
    expect(notAdmin.w.sessionStorage.length).toBe(0);
    expect(notAdmin.d.activeElement?.id).toBe("token");
  });

  test("a session from the identity provider names the person once per layout and warns before it ends", async () => {
    const p = page(adminRoutes({ "GET /admin/api/me": () => ({ status: 200, body: {
      via: "oidc", name: "Ada", sub: "u-1", expires: Math.floor(Date.now() / 1000) + 120 } }) },
      { oidc: true, tokens: false, accounts: true, portal: true }));
    await settle();
    expect(p.$("#who").textContent).toBe("Signed in as Ada");
    expect(p.$("#who-line").textContent).toBe("Signed in as Ada");  // CSS shows one of the two
    expect(p.$("#session-note").textContent).toContain("Your session ends at ");
    // the portal's administrators' hub (which links back to /admin) and its confirmations page
    expect(p.$("#portal-slot a")!.getAttribute("href")).toBe("/portal/admin");
    expect(p.$("#portal-slot a")!.textContent).toBe("Portal administration");
    expect(p.$("#confirm-portal a")!.getAttribute("href")).toBe("/portal/admin/confirmations");
    p.$("#signout").click();  // POST /admin/logout has no fixture: the failure keeps the page and says so
    await settle();
    expect(p.$("#status").textContent).toContain("Sign-out failed");
    expect(p.d.activeElement?.id).toBe("signout");
    p.w.close();  // the session timers would outlive the test
  });

  test("with only the identity provider, a lost session focuses the message", async () => {
    const p = page(adminRoutes({ "GET /admin/api/me": () => ({ status: 401, body: { error: "no session" } }) },
      { oidc: true, tokens: false }));
    await settle();
    expect(p.$("#signin-view").hidden).toBe(false);
    expect(p.d.activeElement?.id).toBe("signin-title");
  });
});

describe("proposals", () => {
  test("names are h3, inner headings h4, dates in UTC inside <time>", async () => {
    const { d } = page(adminRoutes(), "t");
    await settle();
    const card = d.querySelector("article.proposal")!;
    expect(card.querySelector("h3")!.textContent).toBe("disk-report");
    expect([...card.querySelectorAll("h4")].map((h) => h.textContent)).toEqual(["Automatic checks", "AI review", "SKILL.md"]);
    const time = card.querySelector("time")!;
    expect(time.textContent).toBe("18 Dec 2026, 10:00 UTC");
    expect(time.getAttribute("datetime")).toBe("2026-12-18T10:00:00.000Z");
  });

  test("every extra file is shown open under its path as a heading, as text, never as markup", async () => {
    const files = [{ path: "reference.md", text: "# Zones\n<img src=x onerror=alert(1)>" }, { path: "scripts/run.sh", text: "echo hi" }];
    const { d } = page(adminRoutes({ "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [{ ...PROPOSAL, files }] } }) }), "t");
    await settle();
    const card = d.querySelector("article.proposal")!;
    expect([...card.querySelectorAll("h4")].map((h) => h.textContent)).toEqual(
      ["Automatic checks", "AI review", "SKILL.md", "reference.md", "scripts/run.sh"]);
    const shown = [...card.querySelectorAll("details.file")] as HTMLDetailsElement[];
    expect(shown.map((x) => x.open)).toEqual([true, true]);
    expect(shown.map((x) => x.querySelector("pre")!.textContent)).toEqual(files.map((f) => f.text));
    expect(card.querySelector("img")).toBeNull();
    expect(shown[1].querySelector("pre")!.getAttribute("aria-label")).toBe("scripts/run.sh text of disk-report");
    // The buttons come after every file.
    const approve = card.querySelector("button")!;
    expect(shown[1].compareDocumentPosition(approve) & 4).toBe(4);
  });

  test("a proposal with a malformed file list is left out, never shown in part", async () => {
    const bad = [
      { ...PROPOSAL, id: 8, files: "reference.md" },
      { ...PROPOSAL, id: 9, files: [{ path: "a.md" }] },
      { ...PROPOSAL, id: 10, files: [{ path: "", text: "x" }] },
      { ...PROPOSAL, id: 11, files: [null] },
      { ...PROPOSAL, id: 12, files: [{ path: 3, text: "x" }] },
    ];
    const { d } = page(adminRoutes({ "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [...bad, { ...PROPOSAL, files: [] }] } }) }), "t");
    await settle();
    const cards = [...d.querySelectorAll("article.proposal")];
    expect(cards.length).toBe(1);
    expect(cards[0].querySelector("details")).toBeNull();
  });

  test("approve opens the dialog with the commit, focus on Cancel; Cancel returns focus; Yes sends the shown sha", async () => {
    const posts: string[] = [];
    const { d, $ } = page(adminRoutes({ "POST /admin/api/proposals/7/approve": (init) => {
      posts.push(init.body!); return { status: 200, body: { ok: true } };
    } }), "t");
    await settle();
    const approve = d.querySelector("article.proposal button") as HTMLButtonElement;
    expect(approve.getAttribute("aria-label")).toBe("Approve disk-report");
    approve.click();
    const dialog = $("#confirm-dialog") as any;
    expect(dialog.open).toBe(true);
    expect($("#confirm-title").textContent).toBe("Approve disk-report?");
    expect($("#confirm-text").textContent).toContain("commit " + SHA.slice(0, 12));
    expect(d.activeElement?.id).toBe("confirm-cancel");
    $("#confirm-cancel").click();
    expect(dialog.open).toBe(false);
    expect(d.activeElement).toBe(approve);
    expect(posts).toEqual([]);

    approve.click();
    $("#confirm-yes").click();
    await settle();
    expect(posts).toEqual([JSON.stringify({ sha: SHA })]);
    expect($("#status").textContent).toContain("Approved disk-report");
    expect(d.activeElement?.id).toBe("status");
    expect(d.querySelectorAll("article.proposal").length).toBe(0);
    expect($("#count-proposals").textContent).toBe(", 0");
  });

  test("a refused approve keeps the card and puts focus back on the button", async () => {
    const { d, $ } = page(adminRoutes({ "POST /admin/api/proposals/7/approve": () => ({ status: 409, body: { error: "the proposal changed" } }) }), "t");
    await settle();
    const approve = d.querySelector("article.proposal button") as HTMLButtonElement;
    approve.click();
    $("#confirm-yes").click();
    await settle();
    expect($("#status").textContent).toBe("the proposal changed");
    expect(d.activeElement).toBe(approve);
    expect(approve.getAttribute("aria-disabled")).not.toBe("true");
  });
});

describe("tokens", () => {
  test("a new token is shown once, read-only, guarded on leaving, and cleared with Done", async () => {
    const { d, $, w } = page(adminRoutes({ "POST /admin/api/tokens": () => ({ status: 201, body: {
      name: "ci-bot-2", token: "cbt_secret_value", notice: "Copy this token now." } }) }), "t");
    await settle();
    ($("#token-name") as HTMLInputElement).value = "ci-bot-2";
    $("#token-form").dispatchEvent(new w.Event("submit", { cancelable: true }));
    await settle();
    const field = $("#new-token").querySelector("input") as HTMLInputElement;
    expect(field.value).toBe("cbt_secret_value");
    expect(field.readOnly).toBe(true);
    expect($("#new-token").textContent).toContain("(shown once)");
    const ev = new w.Event("beforeunload", { cancelable: true });
    w.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(true);
    const done = [...$("#new-token").querySelectorAll("button")].find((b) => b.textContent === "Done, hide it")!;
    done.click();
    expect($("#new-token").textContent).toBe("");
    expect($("#tokens-status").textContent).toBe("The token for ci-bot-2 is hidden. It cannot be shown again.");
    const after = new w.Event("beforeunload", { cancelable: true });
    w.dispatchEvent(after);
    expect(after.defaultPrevented).toBe(false);
    expect(d.body.innerHTML).not.toContain("cbt_secret_value");
    expect(w.sessionStorage.getItem("commonbook-admin-token")).toBe("t");
  });

  test("revoke asks in the dialog first", async () => {
    const { d, $ } = page(adminRoutes(), "t");
    await settle();
    const revoke = [...$("#tokens").querySelectorAll("button")].find((b) => b.textContent === "Revoke")!;
    revoke.click();
    expect(($("#confirm-dialog") as any).open).toBe(true);
    expect($("#confirm-title").textContent).toBe("Revoke the token ci-bot?");
    expect($("#confirm-yes").textContent).toBe("Yes, revoke");
    expect(d.activeElement?.id).toBe("confirm-cancel");
  });
});

describe("people", () => {
  test("nobody is offered a change to themselves; removing sits behind More; changes ask first", async () => {
    const posts: string[] = [];
    const { d, $ } = page(adminRoutes({ "POST /admin/api/people/2/grant": (init) => {
      posts.push(init.body!); return { status: 200, body: { ok: true } };
    } }), "t");
    await settle();
    const rows = [...$("#people").querySelectorAll("tbody tr")];
    expect(rows.length).toBe(3);
    expect(rows[0].textContent).toContain("Another administrator can change this.");
    expect(rows[0].querySelectorAll("button").length).toBe(0);
    const more = rows[1].querySelector("details.more")!;
    expect(more.querySelector("button")!.textContent).toBe("Remove person");
    expect(rows[2].querySelector("td.granted, [class~=granted]")).not.toBeNull();
    expect($("#count-people").textContent).toBe(", 3");
    const grant = rows[1].querySelector("button") as HTMLButtonElement;
    expect(grant.textContent).toBe("Make administrator");
    grant.click();
    expect($("#confirm-title").textContent).toBe("Make Bob an administrator of Commonbook?");
    expect($("#confirm-yes").textContent).toBe("Yes, make administrator");
    $("#confirm-yes").click();
    await settle();
    expect(posts).toEqual([JSON.stringify({ role: "admin" })]);
    expect($("#people-status").textContent).toBe("Bob is an administrator from their next sign-in.");
    expect(d.activeElement?.id).toBe("people-status");
  });

  test("the filter hides rows and says how many are shown", async () => {
    const { $, w } = page(adminRoutes(), "t");
    await settle();
    expect($("#people-filter-box").hidden).toBe(false);
    const input = $("#people-filter") as HTMLInputElement;
    input.value = "bob";
    input.dispatchEvent(new w.Event("input"));
    const shown = [...$("#people").querySelectorAll("tbody tr")].filter((r) => !(r as HTMLElement).hidden);
    expect(shown.map((r) => r.querySelector("th")!.textContent)).toEqual(["Bob"]);
    await new Promise((r) => setTimeout(r, 700));
    expect($("#people-shown").textContent).toBe("Showing 1 of 3 people.");
  });
});

describe("guideline confirmations", () => {
  test("counts first, names only on request, with a CSV download", async () => {
    const { d, $, w, calls } = page(adminRoutes({
      "GET /admin/api/confirmations.csv?guideline=working-with-ai&state=missing": () => ({ status: 200, text: "\"guideline\"\r\n" }),
    }), "t");
    await settle();
    expect($("#confirmations-view").hidden).toBe(false);
    expect($("#confirmations").textContent).toContain("Commonbook knows 3 people who signed in.");
    expect($("#confirmations").textContent).not.toContain("Bob");
    expect(calls.some((c) => c.path.includes("?guideline="))).toBe(false);
    // the same three numbers as the portal's page: current, older only, not the current version (older + none)
    const counts = [...$("#confirmations").querySelectorAll("tbody td")].slice(0, 3).map((td) => td.textContent);
    expect(counts).toEqual(["1", "1", "2"]);
    // the first group, as on the portal: everyone without the current version, an older one included
    expect(($("#confirm-state") as HTMLSelectElement).value).toBe("missing");
    $("#confirm-filter").dispatchEvent(new w.Event("submit", { cancelable: true }));
    await settle();
    expect($("#confirmations-status").textContent).toBe("2 people have not confirmed the current version of Working with AI.");
    const names = [...$("#confirmation-people").querySelectorAll("tbody th")].map((th) => th.textContent);
    expect(names).toEqual(["Cy", "Bob"]);
    const csv = [...$("#confirmation-people").querySelectorAll("button")].find((b) => b.textContent === "Download as CSV")!;
    csv.click();
    await settle();
    expect($("#confirmations-status").textContent).toBe("Downloaded guideline-confirmations-working-with-ai-missing.csv.");
    expect(d.querySelector("a[download]")).toBeNull();
    ($("#confirm-state") as HTMLSelectElement).value = "open";
    $("#confirm-filter").dispatchEvent(new w.Event("submit", { cancelable: true }));
    await settle();
    expect($("#confirmations-status").textContent).toBe("1 person confirmed no version of Working with AI.");
    expect([...$("#confirmation-people").querySelectorAll("tbody th")].map((th) => th.textContent)).toEqual(["Cy"]);
  });

  test("without the portal, the section and its nav item stay hidden and nothing is asked", async () => {
    const { $, calls } = page(adminRoutes({}, { oidc: false, tokens: true, accounts: true }), "t");
    await settle();
    expect($("#confirmations-view").hidden).toBe(true);
    expect($("#nav-confirmations").hidden).toBe(true);
    expect(calls.some((c) => c.path.startsWith("/admin/api/confirmations"))).toBe(false);
  });
});

describe("audit", () => {
  test("the filter narrows the list and says what is shown", async () => {
    const { $, w } = page(adminRoutes(), "t");
    await settle();
    expect($("#audit-shown").textContent).toBe("Showing 2 changes.");
    const select = $("#audit-filter") as HTMLSelectElement;
    select.value = "role_grant";
    select.dispatchEvent(new w.Event("change"));
    expect($("#audit-shown").textContent).toBe("Showing 1 of 2 changes.");
  });
});
