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
type Route = (init: { method: string; body?: string; headers: Record<string, string> }) => Answer | Promise<Answer>;

function page(routes: Record<string, Route>, storedToken = "", theme = "") {
  const calls: { method: string; path: string; body?: string; headers: Record<string, string>; credentials: string }[] = [];
  const dom = new JSDOM(HTML, {
    url: "https://commonbook.example/admin",
    runScripts: "dangerously",
    pretendToBeVisual: true,
    beforeParse(window: any) {
      if (theme) { window.localStorage.setItem("commonbook-theme", theme); }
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
        const answer: Answer = route ? await route(init) : { status: 404, body: { error: "no route " + key } };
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

const PROVIDERS = [
  { id: "anthropic", name: "Anthropic (Claude)", api: "anthropic", base_url: "https://api.anthropic.com/v1" },
  { id: "openai", name: "OpenAI", api: "openai", base_url: "https://api.openai.com/v1" },
];

function adminRoutes(extra: Record<string, Route> = {}, config: Record<string, boolean> = { oidc: false, tokens: true, accounts: true, portal: true }): Record<string, Route> {
  return {
    "GET /admin/api/config": () => ({ status: 200, body: config }),
    "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [PROPOSAL] } }),
    "GET /admin/api/proposals/handled": () => ({ status: 200, body: { proposals: [] } }),
    "GET /admin/api/shared": () => ({ status: 200, body: { shared: [], withdrawn: [] } }),
    "GET /admin/api/tokens": () => ({ status: 200, body: { can_create: true, database: true, tokens: [
      { name: "ci-bot", source: "database", created_at: "2026-12-01T08:00:00+00:00", last_used: null },
    ] } }),
    "GET /admin/api/people": () => ({ status: 200, body: { portal: true, people: [
      { id: 1, name: "Ada", email: "ada@example.org", email_verified: true, roles: [], me: true },
      { id: 2, name: "Bob", email: "bob@example.org", email_verified: true, roles: [] },
      { id: 3, name: "Cy", email: "cy@example.org", email_verified: false, roles: ["admin"],
        granted: { admin: { by: "Ada", at: "2026-12-02T08:00:00+00:00" } } },
    ] } }),
    "GET /admin/api/review": () => ({ status: 200, body: { source: "off", settings: null, providers: PROVIDERS } }),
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
    // the portal's confirmations page; the way back to the portal is its menu, which the server puts in the header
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
    expect([...card.querySelectorAll("h4")].map((h) => h.textContent)).toEqual(["Automatic checks", "AI review", "In the index after approval", "SKILL.md"]);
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
      ["Automatic checks", "AI review", "In the index after approval", "SKILL.md", "reference.md", "scripts/run.sh"]);
    const shown = [...card.querySelectorAll("details.file")] as HTMLDetailsElement[];
    expect(shown.map((x) => x.open)).toEqual([true, true]);
    expect(shown.map((x) => x.querySelector("pre")!.textContent)).toEqual(files.map((f) => f.text));
    expect(card.querySelector("img")).toBeNull();
    expect(shown[1].querySelector("pre")!.getAttribute("aria-label")).toBe("scripts/run.sh text of disk-report");
    // The buttons come after every file.
    const approve = card.querySelector(".actions button")!;
    expect(shown[1].compareDocumentPosition(approve) & 4).toBe(4);
  });

  const PREVIEW = "GET /admin/api/proposals/7/preview?sha=" + SHA;
  const ENTRY = { kind: "skill", name: "disk-report", summary: "<img src=x onerror=alert(1)>", path: "skills/disk-report",
    version: null, owners: ["@ops"], owner_source: "codeowners" };
  const previewed = async (body: unknown) => {
    const { d } = page(adminRoutes({ [PREVIEW]: () => ({ status: 200, body }) }), "t");
    await settle();
    return d.querySelector("article.proposal .preview") as HTMLElement;
  };

  test("the preview shows the entry and the closest items as text, and links only to http addresses", async () => {
    const similar = [
      { kind: "tool", name: "disk-report", repo: "git.example/acme/tools", path: "bin/disk-report", web_url: "javascript:alert(1)",
        summary: "<b>bold</b>", owners: [], sim: null, same_name: true },
      { kind: "skill", name: "usage", repo: "git.example/acme/tools", path: "skills/usage", web_url: "https://git.example/usage",
        summary: "", owners: ["@ops", "@ada"], sim: 0.816, same_name: false }];
    const box = await previewed({ entry: ENTRY, problem: null, similar });
    expect([...box.querySelectorAll("dl > *")].map((x) => x.textContent)).toEqual(["Name", "disk-report", "Kind", "Skill",
      "Owner", "@ops", "Summary", ENTRY.summary, "Path", "skills/disk-report"]);
    expect([...box.querySelectorAll("li")].map((x) => x.textContent)).toEqual([
      "disk-report Same nameTool in git.example/acme/tools/bin/disk-report · owner: unknown · similarity: unknown<b>bold</b>",
      "usageSkill in git.example/acme/tools/skills/usage · owner: @ops, @ada · similarity: 0.82 of 1"]);
    expect([...box.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual(["https://git.example/usage"]);
    expect(box.querySelector("img, b")).toBeNull();
    expect(box.hasAttribute("aria-busy")).toBe(false);
  });

  test("the preview says when the index cannot use the text, when nothing is close and when the search is down", async () => {
    const bad = await previewed({ entry: ENTRY, problem: "MCP.md needs a name", similar: null });
    expect(bad.textContent).toBe(
      "This proposal cannot be approved as it is. Commonbook cannot use its text: MCP.md needs a name.");
    const nothing = await previewed({ entry: null, problem: null, similar: null });
    expect(nothing.textContent).toBe("It would not be in the index.");
    const none = await previewed({ entry: { ...ENTRY, owner_source: "repo" }, problem: null, similar: [] });
    expect(none.textContent).toContain("@ops (owner of the repository; CODEOWNERS names nobody)");
    expect(none.textContent).toContain("Nothing in the index is close to it.");
    const down = await previewed({ entry: ENTRY, problem: null, similar: null });
    expect(down.textContent).toContain("Not available now: the search did not answer.");
  });

  test("the list and its buttons do not wait for a preview, previews come one at a time, and a failed one says so", async () => {
    let answer: (a: Answer) => void = () => {};
    const { d, $, calls } = page(adminRoutes({
      "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [7, 8, 9].map((id) => ({ ...PROPOSAL, id })) } }),
      [PREVIEW]: () => new Promise<Answer>((done) => { answer = done; }),
      "POST /admin/api/proposals/8/approve": () => ({ status: 200, body: { ok: true } }) }), "t");
    await settle();
    const asked = () => calls.filter((c) => c.path.includes("/preview")).map((c) => c.path.split("/")[4]);
    const cards = [...d.querySelectorAll("article.proposal")];
    expect(cards.map((c) => c.querySelector(".preview")!.textContent)).toEqual(Array(3).fill("Loading the preview..."));
    expect(asked()).toEqual(["7"]);
    (cards[1].querySelector(".actions button") as HTMLElement).click();
    ([...d.querySelectorAll("dialog button")].find((b) => b.textContent === "Yes, approve") as HTMLElement).click();
    await settle();
    expect(d.querySelectorAll("article.proposal").length).toBe(2);
    answer({ status: 502, body: { error: "the forge is down" } });
    await settle();
    expect(asked()).toEqual(["7", "9"]);  // 8 is approved
    expect(cards[0].querySelector(".preview")!.textContent).toBe(
      "The preview is not available: the forge is down. You can still approve or reject this proposal.");
    expect(cards[2].querySelector(".preview")!.textContent).toContain("The preview is not available");
    expect($("#signin-view").hidden).toBe(true);
  });

  test("a preview that was not ready in time is asked once more after the others, and one message says all are loaded", async () => {
    const late: Answer = { status: 503, body: { error: "too slow" } };
    const ready: Answer = { status: 200, body: { entry: ENTRY, problem: null, similar: [] } };
    const answers: Record<string, Answer[]> = { 7: [late, ready], 8: [late, late], 9: [ready] };
    const said: string[] = [];
    const asked: string[] = [];
    let look = () => {};
    const { d, $ } = page(adminRoutes({
      "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [7, 8, 9].map((id) => ({ ...PROPOSAL, id })) } }),
      ...Object.fromEntries(Object.entries(answers).map(([id, list]) => [PREVIEW.replace("/7/", "/" + id + "/"), () => {
        look();
        asked.push(id);
        return list.shift()!;
      }])) }), "t");
    look = () => { said.push(d.querySelector("#preview-status")?.textContent ?? "no such line"); };
    await settle();
    await settle();
    expect(asked).toEqual(["7", "8", "9", "7", "8"]);
    const boxes = [...d.querySelectorAll("article.proposal .preview")].map((x) => x.textContent!);
    expect(boxes.map((x) => x.startsWith("The preview is not available: too slow."))).toEqual([false, true, false]);
    expect(new Set(said)).toEqual(new Set([""]));  // nothing per proposal
    expect($("#preview-status").textContent).toBe("Previews loaded: 2. Not available: 1.");
    expect($("#preview-status").getAttribute("role")).toBe("status");
    expect($("#status").textContent).toBe("");
  });

  const NEW = "---\nname: disk-report\n---\nReports disk use per folder.";
  const UPDATE = { ...PROPOSAL, skill_md: NEW, files: [{ path: "new.md", text: "<img src=x>\n" }], update: { same: ["keep.md"], changes: [
    { path: "SKILL.md", change: "changed", old: PROPOSAL.skill_md },
    { path: "new.md", change: "added", old: null },
    { path: "old.sh", change: "removed", old: "rm old" }] } };
  const listed = (...proposals: unknown[]) => page(adminRoutes({ "GET /admin/api/proposals": () => ({ status: 200, body: { proposals } }) }), "t");

  test("a new version shows what changes per file, as text, and says so before approving", async () => {
    const { d } = listed(UPDATE);
    await settle();
    const card = d.querySelector("article.proposal")!;
    expect(card.querySelector(".summary")!.textContent).toContain("New version");
    const boxes = [...card.querySelectorAll("details.file")] as HTMLDetailsElement[];
    expect(boxes.map((x) => [x.open, x.querySelector("summary")!.textContent])).toEqual([
      [true, "SKILL.mdchanged 4 lines"], [true, "new.mdadded 1 line"], [true, "old.shremoved 1 line"], [false, "SKILL.md, whole new text 4 lines"]]);
    const lines = (i: number) => [...boxes[i].querySelectorAll("pre.diff span")].map((x) => x.className + "|" + x.textContent);
    expect(lines(0)).toEqual(["same|  ---\n  name: disk-report\n  ---", "del|- Reports disk use.", "add|+ Reports disk use per folder."]);
    expect(lines(1)).toEqual(["add|+ <img src=x>\n+ "]);
    expect(lines(2)).toEqual(["del|- rm old"]);
    expect(card.querySelector("img")).toBeNull();
    expect(boxes[3].querySelector("pre")!.textContent).toBe(NEW);
    expect(card.textContent).toContain("Not changed: keep.md");
    (card.querySelector(".actions button") as HTMLButtonElement).click();
    expect(d.querySelector("dialog")!.textContent).toContain("they replace the shared skill");
  });

  const CONNECTS = ["Server name: com.example/tickets, version 1.1.0", "Connects to https://<b>tickets</b>.example.com/mcp"];
  const SERVER = { ...PROPOSAL, kind: "mcp", name: "ticket-search", files: [{ path: "server.json", text: "{\"new\": 1}\n" }],
    connection: CONNECTS };

  test("an MCP server shows what its server.json does, as text, or that it has none or a bad one", async () => {
    const { d } = listed(SERVER, { ...SERVER, id: 8, files: [], connection: null }, { ...SERVER, id: 9, connection: [] }, PROPOSAL,
      { ...SERVER, id: 10, connection: "x" });
    await settle();
    const cards = [...d.querySelectorAll("article.proposal")];
    expect(cards.length).toBe(4);
    expect([...cards[0].querySelectorAll("li")].map((x) => x.textContent)).toEqual(expect.arrayContaining(CONNECTS));
    expect(cards[0].querySelector("b")).toBeNull();
    expect([...cards[0].querySelectorAll("pre")].map((x) => x.textContent)).toContain("{\"new\": 1}\n");
    expect(cards[1].textContent).toContain("It has no server.json, so it will not be in the MCP registry.");
    expect(cards[2].textContent).toContain("Its server.json breaks a rule, so this proposal cannot be approved.");
    expect(cards[3].textContent).not.toContain("server.json");
  });

  test("markup in a server.json is text in every field that shows it, in a list, a difference and a preview", async () => {
    const bad = "\"'><img src=x onerror=\"window.pwned=1\"><script>window.pwned=1</script><a href=\"javascript:window.pwned=1\">x</a>";
    const json = JSON.stringify({ name: bad, title: bad, _meta: { x: { displayName: bad } } }, null, 2);
    const labels = ["Server name", "Title", "Other name, which a program can show instead (_meta.x.displayName)", "Connects to",
      "Header " + bad, "Variable in the address " + bad, "Installs and runs", "Runs it with", "Argument " + bad, "Environment variable " + bad];
    const connection = labels.map((label) => label + ": " + bad);
    const evil = { ...SERVER, name: bad, created: bad, skill_md: bad, checks: [bad], connection, files: [{ path: "server.json", text: json }],
      review: { verdict: "doubt", summary: bad, points: [bad] } };
    const update = { same: [bad], changes: [{ path: "MCP.md", change: "changed", old: bad + "old" },
      { path: "server.json", change: "changed", old: json + bad }, { path: bad, change: "removed", old: bad }] };
    const entry = { kind: "mcp", name: bad, summary: bad, path: bad, version: bad, owners: [bad], owner_source: "codeowners" };
    const near = { kind: "mcp", name: bad, repo: bad, path: bad, web_url: "javascript:window.pwned=1", summary: bad, owners: [bad], sim: 0.5, same_name: true };
    const preview = (id: number, body: unknown) => ({ [`GET /admin/api/proposals/${id}/preview?sha=${SHA}`]: () => ({ status: 200, body }) });
    const { d, w } = page(adminRoutes({
      "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [evil, { ...evil, id: 8, update }, { ...evil, id: 9, unreadable: true }] } }),
      ...preview(7, { entry, problem: null, similar: [near] }), ...preview(8, { entry: null, problem: bad, similar: null }) }), "t");
    const own = d.querySelectorAll("script").length;
    await settle(60);
    const cards = [...d.querySelectorAll("article.proposal")];
    expect(cards.length).toBe(3);
    (cards[1].querySelector(".actions button") as HTMLButtonElement).click();
    expect(d.querySelector("dialog")!.textContent).toContain(bad);
    expect(d.querySelectorAll("article img, article script, article a, dialog img, dialog script, dialog a").length).toBe(0);
    expect(d.querySelectorAll("script").length).toBe(own);
    expect([...d.querySelectorAll("*")].flatMap((x) => [...x.attributes]).filter((a) => a.name.startsWith("on"))).toEqual([]);
    expect(w.pwned).toBeUndefined();
    for (const card of cards.slice(0, 2)) {
      const shown = [...card.querySelectorAll("li")].map((x) => x.textContent);
      connection.forEach((line) => expect(shown).toContain(line));
    }
    expect([...cards[0].querySelectorAll("pre")].map((x) => x.textContent)).toContain(json);
  });

  test("a new version of an MCP server shows its MCP.md and server.json as differences", async () => {
    const { d } = listed({ ...SERVER, skill_md: NEW, update: { same: [], changes: [
      { path: "MCP.md", change: "changed", old: PROPOSAL.skill_md }, { path: "server.json", change: "changed", old: "{\"old\": 1}\n" }] } });
    await settle();
    const card = d.querySelector("article.proposal")!;
    expect([...card.querySelectorAll("details.file summary")].map((x) => x.textContent)).toEqual(
      ["MCP.mdchanged 4 lines", "server.jsonchanged 1 line", "MCP.md, whole new text 4 lines"]);
    expect(card.textContent).toContain("This replaces the shared MCP server of this name.");
    (card.querySelector(".actions button") as HTMLButtonElement).click();
    expect(d.querySelector("dialog")!.textContent).toContain("they replace the shared MCP server");
  });

  test("the differences rebuild both texts, whatever changed, and long unchanged parts are folded", async () => {
    let seed = 7;
    const next = (n: number) => (seed = (seed * 48271) % 2147483647) % n;
    const text = (n: number) => Array.from({ length: n }, () => "abcdef"[next(6)]).join("\n");
    const pairs = Array.from({ length: 60 }, () => [text(1 + next(12)), text(1 + next(12))]);
    pairs.push([text(1500), text(1500)]);  // past the limit on edits: removed and added whole
    const { d } = listed({ ...UPDATE, files: pairs.map((p, i) => ({ path: "f" + i, text: p[1] })),
      update: { same: [], changes: pairs.map((p, i) => ({ path: "f" + i, change: "changed", old: p[0] })) } });
    await settle();
    const pres = [...d.querySelectorAll("pre.diff")];
    expect(pres.length).toBe(pairs.length);
    let compared = 0;
    pairs.forEach(([a, b], i) => {
      const spans = [...pres[i].querySelectorAll("span")];
      if (spans.some((x) => x.className === "gap")) { return; }
      const side = (drop: string) => spans.filter((x) => x.className !== drop).flatMap((x) => x.textContent!.split("\n").map((l) => l.slice(2))).join("\n");
      expect([side("add"), side("del")]).toEqual([a, b]);
      compared++;
    });
    expect(compared).toBeGreaterThan(40);
    const long = Array.from({ length: 40 }, (_, i) => "line " + i);
    const folded = listed({ ...UPDATE, skill_md: long.map((l, i) => i === 20 ? "other" : l).join("\n"), files: [],
      update: { same: [], changes: [{ path: "SKILL.md", change: "changed", old: long.join("\n") }] } });
    await settle();
    const shown = [...folded.d.querySelectorAll("pre.diff span")].map((x) => x.textContent);
    expect(shown).toEqual(["17 unchanged lines", "  line 17\n  line 18\n  line 19", "- line 20", "+ other",
      "  line 21\n  line 22\n  line 23", "16 unchanged lines"]);
  });

  test("a new version that cannot be shown in full is left out", async () => {
    const change = (c: object) => ({ ...UPDATE, update: { same: [], changes: [c] } });
    const { d } = listed(change({ path: "gone.md", change: "added", old: null }), change({ path: "SKILL.md", change: "moved", old: "" }),
      change({ path: "SKILL.md", change: "changed" }), { ...UPDATE, update: { same: [], changes: [] } }, { ...UPDATE, update: {} });
    await settle();
    expect(d.querySelectorAll("article.proposal").length).toBe(0);
  });

  test("a proposal the server could not read is listed with its name and can only be rejected", async () => {
    const broken = { id: 9, name: "disk-report", kind: "skill", sha: SHA, created: "", unreadable: true };
    const { d, calls } = page(adminRoutes({ "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [broken] } }),
      "POST /admin/api/proposals/9/reject": () => ({ status: 200, body: { ok: true } }) }), "t");
    await settle();
    const card = d.querySelector("article.proposal")!;
    expect(card.querySelector("h3")!.textContent).toBe("disk-report");
    expect(card.textContent).toContain("cannot be shown or approved");
    expect([...card.querySelectorAll("button")].map((b) => b.textContent)).toEqual(["Reject"]);
    card.querySelector("button")!.click();
    ([...d.querySelectorAll("dialog button")].find((b) => b.textContent === "Yes, reject") as HTMLElement).click();
    await settle();
    expect(calls.some((c: any) => JSON.stringify(c).includes("/admin/api/proposals/9/reject"))).toBe(true);
    expect(d.querySelector("article.proposal")).toBeNull();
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

  const FACTS = { scripts: ["scripts/<b>run</b>.sh", "check.py"], executable: ["check.py"], connects: [], agents: [], powers: [] };
  const top = (card: Element) => [...card.querySelectorAll(".musts li")].map((x) => x.textContent);
  const asked = (d: Document, card: Element) => {
    (card.querySelector(".actions button") as HTMLButtonElement).click();
    const text = d.querySelector("#confirm-text")!.textContent!;
    (d.querySelector("#confirm-cancel") as HTMLButtonElement).click();
    return text;
  };

  test("without findings the card says what was checked and that what it does was not", async () => {
    const review = { verdict: "ok", summary: "Fine.", points: [] };
    const { d } = listed({ ...PROPOSAL, checks: [], review }, { ...SERVER, id: 8, checks: [] }, { ...PROPOSAL, id: 9 });
    await settle();
    const cards = [...d.querySelectorAll("article.proposal")];
    expect(cards[0].querySelector(".summary")!.textContent).toContain("Checked only for private details and secrets: none found");
    expect(cards[0].textContent).toContain("No private details or secrets found in the text and file names shown here.");
    expect(cards[0].textContent).toContain("What this skill does was not checked.");
    expect(cards[1].textContent).toContain("What this MCP server does was not checked.");
    expect(cards[2].textContent).toContain("What this skill does was not checked.");  // with findings too
    expect(d.body.textContent).not.toContain("No findings");
    expect(cards[0].querySelector(".chip.ok")).toBeNull();  // an "ok" of the AI is no verdict in green
    expect(cards[0].textContent).toContain("It can be wrong, so read every file yourself.");
  });

  test("the top of the card names scripts and executable files, as text, and the dialog repeats it in one sentence", async () => {
    const { d } = listed({ ...PROPOSAL, facts: FACTS }, { ...UPDATE, id: 8, facts: { ...FACTS, scripts: ["new.sh"], executable: [] } },
      { ...PROPOSAL, id: 9, facts: { scripts: [], executable: [], connects: [], agents: [], powers: [] } }, { ...PROPOSAL, id: 10, facts: { scripts: "x" } });
    await settle();
    const cards = [...d.querySelectorAll("article.proposal")];
    expect(cards.length).toBe(3);  // facts the page cannot read: the proposal is not shown in part
    expect(top(cards[0])).toEqual(["2 scripts: scripts/<b>run</b>.sh, check.py", "1 file marked as executable: check.py"]);
    expect(cards[0].querySelector("b")).toBeNull();
    expect(cards[0].querySelector(".musts")!.compareDocumentPosition(cards[0].querySelector("h4")!) & 4).toBe(4);
    expect(cards[0].querySelector(".musts .chip")).toBeNull();
    expect(asked(d, cards[0])).toContain("This skill has 2 scripts and 1 file marked as executable. If the proposal changed");
    expect(top(cards[1])).toEqual(["1 new or changed script: new.sh"]);
    expect(asked(d, cards[1])).toContain("This new version of the skill has 1 new or changed script.");
    expect(cards[2].querySelector(".musts")).toBeNull();
    expect(asked(d, cards[2])).not.toContain("This skill");
  });

  test("the top of the card names agents and what they may do, and the dialog repeats it", async () => {
    const powers = ["Gives the agent agents/a.md hooks, every tool (it has no tools list)"];
    const none = { scripts: [], executable: [], connects: [] };
    const { d } = listed({ ...PROPOSAL, facts: { ...none, agents: ["agents/a.md", "agents/b.md"], powers } },
      { ...UPDATE, id: 8, facts: { ...none, agents: ["agents/<b>c</b>.md"], powers: [] } });
    await settle();
    const cards = [...d.querySelectorAll("article.proposal")];
    expect(top(cards[0])).toEqual(["2 agents: agents/a.md, agents/b.md", ...powers]);
    expect(asked(d, cards[0])).toContain("This skill has 2 agents and gives the agent agents/a.md hooks, every tool (it has no tools list).");
    expect(top(cards[1])).toEqual(["1 new or changed agent: agents/<b>c</b>.md"]);
    expect(cards[1].querySelector(".musts b")).toBeNull();
  });

  test("the top of the card says where an MCP server connects to and what it starts, or that only its text can say", async () => {
    const connects = ["Connects to https://tickets.example.com/mcp (streamable-http)", "Installs and runs the npm package @acme/tickets on the user's machine (stdio)"];
    const facts = { scripts: [], executable: [], connects, agents: [], powers: [] };
    const none = { ...facts, connects: [] };
    const rule = "server.json: remotes.0 breaks a rule; this new version does not change it";
    const { d } = listed({ ...SERVER, facts }, { ...SERVER, id: 8, files: [], connection: null, facts: none },
      { ...SERVER, id: 9, connection: [], checks: [rule], facts: none });
    await settle();
    const cards = [...d.querySelectorAll("article.proposal")];
    expect(top(cards[0])).toEqual(connects);
    expect(asked(d, cards[0])).toContain("This MCP server connects to https://tickets.example.com/mcp (streamable-http) and " +
      "installs and runs the npm package @acme/tickets on the user's machine (stdio).");
    expect(top(cards[1])).toEqual(["No server.json: only the text of MCP.md can say what it connects to or starts"]);
    expect(asked(d, cards[1])).toContain("This MCP server has no server.json");
    expect(top(cards[2])).toEqual(["The server.json breaks a rule, so what it connects to or starts is not shown"]);
    expect(asked(d, cards[2])).toContain("This MCP server has a server.json that breaks a rule, so what it connects to or starts is not shown.");
    expect(cards[2].textContent).toContain(rule);
    expect(cards[2].querySelector(".summary")!.textContent).not.toContain("none found");
  });

  test("each file shows its number of lines beside its name", async () => {
    const files = [{ path: "a.md", text: "one\ntwo\n" }, { path: "b.md", text: "one" }, { path: "c.md", text: "" }, { path: "d.md", text: "one\n\n" }];
    const unread = { ...UPDATE, id: 8, update: { same: [], changes: [{ path: "old.bin", change: "removed", old: null }] } };
    const { d } = listed({ ...PROPOSAL, files }, unread);
    await settle();
    const cards = [...d.querySelectorAll("article.proposal")];
    expect([...cards[0].querySelectorAll(".lines")].map((x) => x.parentElement!.querySelector("h4")!.textContent + " " + x.textContent)).toEqual(
      ["SKILL.md 4 lines", "a.md 2 lines", "b.md 1 line", "c.md 0 lines", "d.md 2 lines"]);
    expect(cards[1].querySelector("details.file summary")!.textContent).toBe("old.binremoved");  // not known: no number
  });

  test("approve opens the dialog with the commit, focus on Cancel; Cancel returns focus; Yes sends the shown sha", async () => {
    const posts: string[] = [];
    const { d, $ } = page(adminRoutes({ "POST /admin/api/proposals/7/approve": (init) => {
      posts.push(init.body!); return { status: 200, body: { ok: true } };
    } }), "t");
    await settle();
    const approve = d.querySelector("article.proposal .actions button") as HTMLButtonElement;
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
    const approve = d.querySelector("article.proposal .actions button") as HTMLButtonElement;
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

  test("each token shows which Claude Code hook it was last used with", async () => {
    const at = "2026-12-20T08:00:00+00:00";
    const row = (name: string, hook: unknown) => ({ name, source: "environment", defined_in: "COMMONBOOK_MCP_TOKENS", hook });
    const { $ } = page(adminRoutes({ "GET /admin/api/tokens": () => ({ status: 200, body: { can_create: true, database: true, tokens: [
      row("same", { id: "0123456789ab", seen_at: at, current: true }),
      row("other", { id: "ba9876543210", seen_at: at, current: false }),
      row("old", { id: null, seen_at: at, current: false }),
      row("none", null),
    ] } }) }), "t");
    await settle();
    const heads = [...$("#tokens").querySelectorAll("thead th")].map((h) => h.textContent);
    const at4 = heads.indexOf("Claude Code hook") - 1;  // the name is a row heading, not a cell
    const cells = [...$("#tokens").querySelectorAll("tbody tr")].map((r) => r.querySelectorAll("td")[at4].textContent!);
    expect(cells[0]).toStartWith("Up to date, last seen ");
    expect(cells[0]).toContain("UTC");
    expect(cells[1]).toStartWith("Another version than this server ships, last seen ");
    expect(cells[2]).toStartWith("An older version, which does not say which it is, last seen ");
    expect(cells[3]).toBe("Not seen");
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

describe("theme", () => {
  test("the choice made in the portal holds here, and a choice made here is kept for the portal", async () => {
    const { d, w, $ } = page(adminRoutes(), "t", "dark");
    await settle();
    expect(d.documentElement.dataset.theme).toBe("dark");
    expect($(".theme").hidden).toBe(false);
    expect($("[data-theme-set=dark]").getAttribute("aria-pressed")).toBe("true");
    $("[data-theme-set=light]").click();
    expect(d.documentElement.dataset.theme).toBe("light");
    expect(w.localStorage.getItem("commonbook-theme")).toBe("light");
    $("[data-theme-set=system]").click();
    expect(d.documentElement.dataset.theme).toBeUndefined();
    expect(w.localStorage.length).toBe(0);
  });
});

describe("AI review", () => {
  const SET = { provider: "openai", api: "openai", base_url: "https://api.openai.com/v1", model: "m-1", key: "saved",
    updated_at: "2026-12-22T10:00:00+00:00", updated_by: "Ada" };
  const choose = (w: any, select: HTMLElement, value: string) => {
    (select as HTMLSelectElement).value = value;
    select.dispatchEvent(new w.Event("change"));
  };

  test("off: a provider, a key and a model are saved, tested, and the key leaves the page", async () => {
    let settings: unknown = null;
    const { $, w, calls } = page(adminRoutes({
      "GET /admin/api/review": () => ({ status: 200, body: { source: settings ? "commonbook" : "off", settings, providers: PROVIDERS } }),
      "POST /admin/api/review": () => { settings = SET; return { status: 200, body: { ok: true } }; },
      "POST /admin/api/review/test": () => ({ status: 200, body: { ok: true, verdict: "ok" } }),
    }), "t");
    await settle();
    expect($("#review-now").textContent).toContain("Off");
    expect($("#review-off").hidden).toBe(true);
    choose(w, $("#review-provider"), "openai");
    expect($("#review-custom").hidden).toBe(true);
    ($("#review-key") as HTMLInputElement).value = "sk-1";
    ($("#review-model") as HTMLInputElement).value = "m-1";
    $("#review-form").dispatchEvent(new w.Event("submit", { cancelable: true }));
    await settle(40);
    const saved = calls.find((c) => c.method === "POST" && c.path === "/admin/api/review")!;
    expect(JSON.parse(saved.body!)).toEqual({ provider: "openai", api: "openai", base_url: "", model: "m-1", key: "sk-1" });
    expect(calls.find((c) => c.path === "/admin/api/review/test")!.body).toBe("{}");
    expect($("#review-status").textContent).toBe('Saved. The connection works: the model judged a sample skill as "ok".');
    expect(($("#review-key") as HTMLInputElement).value).toBe("");
    expect($("#review-now").textContent).toContain("m-1 at OpenAI");
    expect($("#review-off").hidden).toBe(false);
  });

  test("the hint asks for a key again as soon as the address is another one", async () => {
    const { $, w } = page(adminRoutes({ "GET /admin/api/review": () => ({ status: 200, body: { source: "commonbook", settings: SET, providers: PROVIDERS } }) }), "t");
    await settle();
    expect($("#review-key-hint").textContent).toContain("Leave this empty to keep it");
    choose(w, $("#review-provider"), "anthropic");
    expect($("#review-key-hint").textContent).toContain("developer console");
    expect(($("#review-model") as HTMLInputElement).value).toBe("");
    choose(w, $("#review-provider"), "custom");
    expect($("#review-custom").hidden).toBe(false);
  });

  test("a refusal of the provider is shown and does not sign out; models fill the choices; off asks first", async () => {
    const { $, d, calls } = page(adminRoutes({
      "GET /admin/api/review": () => ({ status: 200, body: { source: "commonbook", settings: SET, providers: PROVIDERS } }),
      "POST /admin/api/review/test": () => ({ status: 200, body: { ok: false, error: "the review endpoint answered with HTTP 401" } }),
      "POST /admin/api/review/models": () => ({ status: 200, body: { ok: true, models: ["m-1", "m-2"] } }),
      "POST /admin/api/review/off": () => ({ status: 200, body: { ok: true, changed: true } }),
    }), "t");
    await settle();
    $("#review-test").click();
    await settle();
    expect($("#review-status").textContent).toBe("the review endpoint answered with HTTP 401");
    expect($("#signin-view").hidden).toBe(true);
    $("#review-list").click();
    await settle();
    expect([...d.querySelectorAll("#review-models option")].map((o) => (o as HTMLOptionElement).value)).toEqual(["m-1", "m-2"]);
    $("#review-off").click();
    expect(calls.some((c) => c.path.endsWith("/off"))).toBe(false);
    $("#confirm-yes").click();
    await settle(40);
    expect(calls.some((c) => c.path.endsWith("/off"))).toBe(true);
    expect($("#review-status").textContent).toContain("is off");
  });

  test("Refresh keeps what was typed, and a running test still ends", async () => {
    let finish: (() => void) | null = null;
    const { $, w } = page(adminRoutes({
      "GET /admin/api/review": () => ({ status: 200, body: { source: "commonbook", settings: SET, providers: PROVIDERS } }),
      "POST /admin/api/review/test": () => new Promise((r) => { finish = () => r({ status: 200, body: { ok: true, verdict: "ok" } }); }),
    }), "t");
    await settle();
    const key = $("#review-key") as HTMLInputElement;
    key.value = "sk-new";
    key.dispatchEvent(new w.Event("input", { bubbles: true }));
    $("#review-test").click();
    await settle();
    $("#refresh").click();
    await settle();
    expect(key.value).toBe("sk-new");
    expect($("#review-now").textContent).toContain("m-1 at OpenAI");
    finish!();
    await settle();
    expect($("#review-status").textContent).toContain("The connection works");
    expect($("#review-test").getAttribute("aria-disabled")).toBeNull();
  });

  test("set in the environment: shown, no form, and a key left behind can be deleted", async () => {
    const { $, calls } = page(adminRoutes({ "GET /admin/api/review": () => ({ status: 200, body: { source: "environment", unused_key: true,
      settings: { ...SET, provider: "custom", updated_at: undefined }, providers: PROVIDERS } }),
      "POST /admin/api/review/off": () => ({ status: 200, body: { ok: true, changed: true } }) }), "t");
    await settle();
    expect($("#review-form").hidden).toBe(true);
    expect($("#review-now").textContent).toContain("Read-only");
    $("#review-now button").click();
    $("#confirm-yes").click();
    await settle(40);
    expect(calls.some((c) => c.path.endsWith("/off"))).toBe(true);
    expect($("#review-status").textContent).toBe("The saved key is deleted.");
  });
});

describe("review a proposal with AI", () => {
  const REVIEW = "/admin/api/proposals/" + PROPOSAL.id + "/review";
  const answers = (body: () => unknown, post = { status: 202, body: { ok: true } as unknown }, proposal = { ...PROPOSAL, review: null } as object) =>
    adminRoutes({
      "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [proposal] } }),
      ["POST " + REVIEW]: () => post,
      ["GET " + REVIEW + "?sha=" + SHA]: () => ({ status: 200, body: body() }),
      ["GET " + REVIEW]: () => ({ status: 200, body: body() }),
    });
  const button = (d: Document) => [...d.querySelectorAll("article.proposal button")].find((b) => /AI/.test(b.textContent!)) as HTMLElement;
  const poll = async () => { await new Promise((r) => setTimeout(r, 2100)); await settle(); };

  test("a click shows at once, next to the button, that the AI is reading; the answer lands in the same place", async () => {
    let state: unknown = { state: "running", seconds: 1 };
    const { $, d, calls } = page(answers(() => state), "t");
    await settle();
    const pre = d.querySelector("article.proposal pre");
    expect(button(d).textContent).toBe("Review with AI");
    button(d).focus();
    button(d).click();
    const box = button(d).parentElement!;
    expect(button(d).textContent).toBe("AI is reading...");
    expect(button(d).getAttribute("aria-disabled")).toBe("true");
    expect(box.querySelector("progress")).not.toBeNull();
    expect(box.textContent).toContain("The AI is reading this proposal 0:00");
    expect(d.querySelector(".summary")!.textContent).toContain("AI is reading");
    button(d).click();  // busy: ignored
    await settle();
    const posts = calls.filter((c) => c.path === REVIEW && c.method === "POST");
    expect(posts.map((c) => JSON.parse(c.body!))).toEqual([{ sha: PROPOSAL.sha }]);
    await poll();
    expect(d.querySelector("progress")).not.toBeNull();
    state = { state: "done", review: { verdict: "doubt", summary: "Unclear.", points: ["<b>x</b>"] } };
    await poll();
    expect(d.querySelector("progress")).toBeNull();
    expect(d.querySelector(".summary")!.textContent).toContain("AI review: doubt");
    expect(button(d).parentElement!.textContent).toContain("<b>x</b>");
    expect(button(d).textContent).toBe("Review again with AI");
    expect(d.activeElement).toBe(button(d));
    expect(d.querySelector("article.proposal pre")).toBe(pre);  // the text being read is left alone
    expect($("#status").textContent).toContain(": doubt.");
  }, 10000);

  test("a failure is told next to the button, which offers to try again", async () => {
    const { d } = page(answers(() => ({ state: "failed", error: "the review endpoint did not answer in time" })), "t");
    await settle();
    button(d).click();
    await settle();
    await poll();
    expect(button(d).parentElement!.querySelector(".error")!.textContent).toBe("The AI review failed: the review endpoint did not answer in time.");
    expect(button(d).textContent).toBe("Try the AI review again");
    expect(button(d).getAttribute("aria-disabled")).toBeNull();
  }, 10000);

  test("without a provider it says so at once", async () => {
    const { d } = page(answers(() => ({}), { status: 409, body: { error: "the AI review is off; choose a provider first under AI review" } }), "t");
    await settle();
    button(d).click();
    await settle();
    expect(button(d).parentElement!.querySelector(".error")!.textContent).toContain("choose a provider first");
  });

  test("a review that runs is picked up again after a refresh of the page", async () => {
    const { d } = page(answers(() => ({ state: "none" }), undefined, { ...PROPOSAL, review: null, review_state: { state: "running", seconds: 75 } }), "t");
    await settle();
    expect(d.querySelector(".elapsed")!.textContent).toBe("1:15");
    await poll();
    expect(button(d).parentElement!.querySelector(".error")!.textContent).toContain("the server was restarted");
  }, 10000);
});

describe("handled proposals", () => {
  test("each shows its outcome, who decided and the AI review; a decision refreshes the list", async () => {
    let items: unknown[] = [];
    const { $, d } = page(adminRoutes({
      "GET /admin/api/proposals/handled": () => ({ status: 200, body: { proposals: items } }),
      ["POST /admin/api/proposals/" + PROPOSAL.id + "/reject"]: () => ({ status: 200, body: { ok: true } }),
    }), "t");
    await settle();
    expect($("#handled").textContent).toBe("No proposal was approved or rejected yet.");
    items = [
      { id: 7, kind: "skill", name: "disk-report", outcome: "rejected", at: "2026-12-21T10:00:00Z", by: "Ada", review: { verdict: "doubt", summary: "Check <b>sudo</b>.", points: ["one point"] } },
      { id: 5, kind: "mcp", name: "old-server", outcome: "approved", at: "2026-12-20T10:00:00Z", by: null, review: null },
    ];
    ([...d.querySelectorAll("article.proposal button")].find((b) => b.textContent === "Reject") as HTMLElement).click();
    $("#confirm-yes").click();
    await settle();
    const [first, second] = [...d.querySelectorAll("details.handled")] as HTMLDetailsElement[];
    expect(first.open).toBe(false);
    expect(first.querySelector("summary")!.textContent).toContain("Rejected");
    expect(first.querySelector("summary")!.textContent).toContain("21 Dec 2026, 10:00 UTC by Ada (id 7)");
    expect(first.querySelector(".answer")!.textContent).toBe("AI reviewVerdict: doubtCheck <b>sudo</b>.one point");
    expect(second.textContent).toContain("ApprovedMCP serverNo AI review");
    expect(second.textContent).toContain("by whom is not recorded");
  });

  test("a list that cannot be read says so and leaves the proposals alone; signing out clears it", async () => {
    const { $, d } = page(adminRoutes({ "GET /admin/api/proposals/handled": () => ({ status: 503, body: { error: "try again later" } }) }), "t");
    await settle();
    expect($("#handled").textContent).toBe("try again later");
    expect(d.querySelectorAll("article.proposal").length).toBe(1);
    $("#signout").click();
    expect($("#handled-view").hidden).toBe(true);
    expect($("#handled").textContent).toBe("");
  });
});

describe("answers that come late, fail or stand alone", () => {
  const later = (ms: number, body: unknown) => new Promise<Answer>((r) => setTimeout(() => r({ status: 200, body }), ms));
  const submit = (p: ReturnType<typeof page>, form: string) => p.$(form).dispatchEvent(new p.w.Event("submit", { cancelable: true }));

  test("a wrong token is called that, whichever of the page's requests is refused first", async () => {
    const routes = adminRoutes();
    for (const key of Object.keys(routes)) {
      if (!key.endsWith("/config")) { routes[key] = () => ({ status: 401, body: { error: "unauthorized" } }); }
    }
    const p = page(routes);
    await settle();
    (p.$("#token") as HTMLInputElement).value = "wrong";
    submit(p, "#signin-form");
    await settle();
    expect(p.$("#signin-error").textContent).toBe("This token was not accepted.");
  });

  test("a session that cannot be checked says what the server said", async () => {
    const p = page(adminRoutes({ "GET /admin/api/me": () => ({ status: 503, body: { error: "the database is down" } }) },
      { oidc: true, tokens: false, accounts: true, portal: true }));
    await settle();
    expect(p.$("#signin-error").textContent).toBe("the database is down");
  });

  test("Refresh while the names load does not leave them loading", async () => {
    const names = "GET /admin/api/confirmations?guideline=working-with-ai";
    const answer = (await adminRoutes()[names]({} as any)).body;
    const p = page(adminRoutes({ [names]: () => later(60, answer) }), "t");
    await settle();
    submit(p, "#confirm-filter");
    p.$("#refresh").click();
    await new Promise((r) => setTimeout(r, 150));
    expect(p.$("#confirmation-people").textContent).toContain("Cy");
    expect(p.$("#confirmation-people").textContent).not.toContain("Loading");
    expect(p.$("#confirmation-people").hasAttribute("aria-busy")).toBe(false);
  });

  test("the last guideline asked for is the one shown, also when an earlier answer comes later", async () => {
    const people = (name: string) => [{ name, state: "open" }];
    const p = page(adminRoutes({
      "GET /admin/api/confirmations": () => ({ status: 200, body: { people_known: 3, guidelines: [{ id: "a", title: "AAA" }, { id: "b", title: "BBB" }] } }),
      "GET /admin/api/confirmations?guideline=a": () => later(80, { guideline: { title: "AAA" }, people: people("Ann") }),
      "GET /admin/api/confirmations?guideline=b": () => later(10, { guideline: { title: "BBB" }, people: people("Ben") }),
    }), "t");
    await settle();
    for (const id of ["a", "b"]) {
      (p.$("#confirm-guideline") as HTMLSelectElement).value = id;
      submit(p, "#confirm-filter");
    }
    await new Promise((r) => setTimeout(r, 150));
    expect(p.$("#confirmation-people").textContent).toContain("Ben");
    expect(p.$("#confirmation-people").textContent).not.toContain("Ann");
  });

  test("one change is one change, and an error's own full stop is the only one", async () => {
    const p = page(adminRoutes({
      "GET /admin/api/audit": () => ({ status: 200, body: { entries: [
        { at: "2026-12-18T09:00:00+00:00", actor: "alice", action: "token_create", target: "ci-bot" }] } }),
      "GET /admin/api/proposals": () => ({ status: 200, body: { proposals: [
        { ...PROPOSAL, review: null, review_state: { state: "failed", error: "The provider refused the key." } }] } }),
    }), "t");
    await settle();
    expect(p.$("#audit-shown").textContent).toBe("Showing 1 change.");
    (p.$("#audit-filter") as HTMLSelectElement).value = "token_create";
    p.$("#audit-filter").dispatchEvent(new p.w.Event("change"));
    expect(p.$("#audit-shown").textContent).toBe("Showing 1 of 1 change.");
    expect(p.$(".proposal .error").textContent).toBe("The AI review failed: The provider refused the key.");
  });

  test("a button's accessible name starts with its visible text", async () => {
    const p = page(adminRoutes({ "POST /admin/api/tokens": () => ({ status: 201, body: { token: "tok" } }) }), "t");
    await settle();
    (p.$("#token-name") as HTMLInputElement).value = "bot";
    submit(p, "#token-form");
    submit(p, "#confirm-filter");
    await settle();
    const named = [...p.d.querySelectorAll("button[aria-label],a[aria-label]")];
    expect(named.map((n) => n.textContent)).toContain("Copy token");
    expect(named.map((n) => n.textContent)).toContain("Download as CSV");
    const wrong = named.filter((n) => !n.getAttribute("aria-label")!.startsWith(n.textContent!.trim()));
    expect(wrong.map((n) => [n.textContent, n.getAttribute("aria-label")])).toEqual([]);
  });
});

describe("what is shared", () => {
  const GARDEN = "/admin/api/shared/skill/water-garden";
  const OLD = "89abcdef0123456789abcdef0123456789abcdef";
  const VERSIONS = { current: SHA, versions: [{ commit: OLD, at: "2026-12-01T10:00:00Z", title: "Share skill: water-garden" }] };
  const button = (root: ParentNode, text: string) =>
    [...root.querySelectorAll("button")].find((b) => b.textContent === text) as HTMLButtonElement;
  const open = async (d: Document, index = 0) => {
    (d.querySelectorAll("#shared details.handled")[index] as HTMLDetailsElement).open = true;
    await settle(40);
  };

  test("withdraw asks first, names the skill, sends the version shown and refreshes the list", async () => {
    let listed: unknown = { shared: [{ kind: "skill", name: "water-garden", version: SHA }], withdrawn: [] };
    const { $, d, calls } = page(adminRoutes({
      "GET /admin/api/shared": () => ({ status: 200, body: listed }),
      ["POST " + GARDEN + "/withdraw"]: () => {
        listed = { shared: [], withdrawn: [{ kind: "skill", name: "water-garden", at: "2026-12-22T10:00:00Z" }] };
        return { status: 200, body: { ok: true, note: "" } };
      },
    }), "t");
    await settle();
    button($("#shared"), "Withdraw").click();
    expect($("#confirm-title").textContent).toBe("Withdraw water-garden?");
    expect($("#confirm-reason-box").hidden).toBe(true);
    expect(calls.some((c) => c.method === "POST")).toBe(false);
    $("#confirm-yes").click();
    await settle();
    const sent = calls.find((c) => c.method === "POST")!;
    expect(JSON.parse(sent.body!)).toEqual({ version: SHA });
    expect($("#shared-status").textContent).toContain("Withdrew water-garden");
    expect(d.activeElement?.id).toBe("shared-status");
    expect($("#shared").textContent).toContain("withdrawn 22 Dec 2026, 10:00 UTC");
    expect(button($("#shared"), "Withdraw")).toBeUndefined();
  });

  test("an earlier version shows its differences per file before it can be put back", async () => {
    const { $, d, calls } = page(adminRoutes({
      "GET /admin/api/shared": () => ({ status: 200, body: { shared: [{ kind: "skill", name: "water-garden", version: SHA }], withdrawn: [] } }),
      ["GET " + GARDEN + "/versions"]: () => ({ status: 200, body: VERSIONS }),
      ["GET " + GARDEN + "/changes?commit=" + OLD]: () => ({ status: 200, body: { current: SHA, problem: "", same: ["reference.md"],
        unmarked: ["run.sh"], marked: ["keep.sh"], changes: [{ path: "SKILL.md", change: "changed", old: "new <b>text</b>\n", new: "old text\n" },
          { path: "zones.png", change: "added", old: "", new: null }] } }),
      ["POST " + GARDEN + "/restore"]: () => ({ status: 409, body: { error: "it changed after you opened it; refresh and look again" } }),
    }), "t");
    await settle();
    await open(d);
    expect(button($("#shared"), "Put back this version")).toBeUndefined();
    button($("#shared"), "Show differences").click();
    await settle();
    const text = $("#shared").textContent!;
    expect(text).toContain("new <b>text</b>");
    expect($("#shared").querySelector("pre b")).toBeNull();
    expect(text).toContain("This file is not shown: it is not text");
    expect(text).toContain("Stays marked as an executable file, which it was not then: keep.sh");
    expect(text).toContain("Not changed: reference.md");
    expect(text).toContain("without its mark as an executable file: run.sh");
    const restore = button($("#shared"), "Put back this version");
    restore.click();
    expect($("#confirm-title").textContent).toBe("Put back this version of water-garden?");
    $("#confirm-yes").click();
    await settle();
    expect(JSON.parse(calls.find((c) => c.method === "POST")!.body!)).toEqual({ commit: OLD, version: SHA });
    expect($("#shared-status").textContent).toBe("it changed after you opened it; refresh and look again");
    expect(d.activeElement).toBe(restore);
  });

  test("a version that fails the checks says why and has no button; an audit that failed is told", async () => {
    let problem = "it holds private details: SKILL.md line 9: e-mail address";
    const { $, d } = page(adminRoutes({
      "GET /admin/api/shared": () => ({ status: 200, body: { shared: [], withdrawn: [{ kind: "skill", name: "water-garden", at: "" }] } }),
      ["GET " + GARDEN + "/versions"]: () => ({ status: 200, body: { ...VERSIONS, current: "" } }),
      ["GET " + GARDEN + "/changes?commit=" + OLD]: () => ({ status: 200, body: { current: "", problem, same: [], unmarked: [],
        changes: [{ path: "SKILL.md", change: "added", old: "", new: "old text\n" }] } }),
      ["POST " + GARDEN + "/restore"]: (init) => ({ status: JSON.parse(init.body!).version === "" ? 200 : 400,
        body: { ok: true, note: "It could not be written to the audit trail; the server log has it." } }),
    }), "t");
    await settle();
    await open(d);
    button($("#shared"), "Show differences").click();
    await settle();
    expect($("#shared").textContent).toContain("cannot be put back: it holds private details: SKILL.md line 9");
    expect(button($("#shared"), "Put back this version")).toBeUndefined();
    problem = "";
    button($("#shared"), "Show differences").click();
    await settle();
    button($("#shared"), "Put back this version").click();
    $("#confirm-yes").click();
    await settle();
    expect($("#shared-status").textContent).toContain("could not be written to the audit trail");
  });

  test("a shared item that is not in the index has a warning, one that could not be checked is said once", async () => {
    const at = async (...items: object[]) => {
      const { d } = page(adminRoutes({ "GET /admin/api/shared": () => ({ status: 200, body: { withdrawn: [{ kind: "skill", name: "gone", at: "", indexed: false }],
        shared: items.map((x, i) => ({ kind: "skill", name: "s" + i, version: SHA, ...x })) } }) }), "t");
      await settle();
      return d.querySelector("#shared")!;
    };
    const unknown = "Commonbook could not check now whether all of these are in the index.";
    const mixed = await at({ indexed: true }, { indexed: false }, {});
    const rows = [...mixed.querySelectorAll("summary")].map((x) => x.textContent!);
    expect(rows.map((x) => x.includes("Not in the index"))).toEqual([false, true, false, false]);
    expect(rows[1]).toContain("People and agents cannot find it. After a recent approval it appears with the next sync. Otherwise the sync log says why.");
    expect(mixed.textContent).not.toContain(unknown);
    const unread = await at({ indexed: null }, { indexed: null });
    expect(unread.textContent!.split(unknown).length - 1).toBe(1);
    expect(unread.firstElementChild!.textContent).toBe(unknown);
    expect(unread.textContent).not.toContain("Not in the index");
  });

  test("signing out clears it", async () => {
    const { $ } = page(adminRoutes({ "GET /admin/api/shared": () => ({ status: 200, body: {
      shared: [{ kind: "mcp", name: "ticket-search", version: SHA }], withdrawn: [] } }) }), "t");
    await settle();
    expect($("#shared").textContent).toContain("ticket-search");
    $("#signout").click();
    expect($("#shared-view").hidden).toBe(true);
    expect($("#shared").textContent).toBe("");
  });

  test("a reason typed on rejecting goes along, is shown in the handled list, and does not stay in the dialog", async () => {
    const { $, d, calls } = page(adminRoutes({
      "GET /admin/api/proposals/handled": () => ({ status: 200, body: { proposals: [{ id: 5, kind: "skill", name: "old-one",
        outcome: "rejected", at: "2026-12-20T10:00:00Z", by: "Ada", review: null, reason: "We have <i>one</i>" }] } }),
      ["POST /admin/api/proposals/" + PROPOSAL.id + "/reject"]: () => ({ status: 200, body: { ok: true } }),
    }), "t");
    await settle();
    expect($("#handled").textContent).toContain("Reason: We have <i>one</i>");
    const reject = button(d.querySelector("article.proposal")!, "Reject");
    reject.click();
    expect($("#confirm-reason-box").hidden).toBe(false);
    ($("#confirm-reason") as HTMLInputElement).value = "typed, then cancelled";
    $("#confirm-cancel").click();
    reject.click();
    expect(($("#confirm-reason") as HTMLInputElement).value).toBe("");
    ($("#confirm-reason") as HTMLInputElement).value = " Too broad ";
    $("#confirm-yes").click();
    await settle();
    expect(JSON.parse(calls.find((c) => c.method === "POST")!.body!)).toEqual({ sha: SHA, reason: "Too broad" });
  });
});
