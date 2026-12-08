// A release build (DOCS_RELEASE=1) must not ship the {{PLACEHOLDERS}} from src/site/contact.json.
// A preview build only warns, so the pages can be reviewed before the details are known.
// Only the Buy Me a Coffee placeholders are tolerated for now (TODO: remove once the handle is known).
import { readFileSync } from "node:fs";

const ALLOWED = [];
const contact = JSON.parse(readFileSync(new URL("../src/site/contact.json", import.meta.url), "utf8"));
const open = Object.entries(contact).filter(([, v]) => /\{\{.*\}\}/.test(v));
const blocking = open.filter(([, v]) => !ALLOWED.includes(v)).map(([k]) => k);
const tolerated = open.filter(([, v]) => ALLOWED.includes(v)).map(([k]) => k);
if (tolerated.length) {
  console.warn(`warning: contact.json still has the Buy Me a Coffee placeholder: ${tolerated.join(", ")}`);
}
if (blocking.length) {
  const msg = `contact.json still has placeholders: ${blocking.join(", ")}`;
  if (process.env.DOCS_RELEASE === "1") {
    console.error(`error: ${msg}`);
    process.exit(1);
  }
  console.warn(`warning: ${msg} (fine for a preview, a release build fails)`);
}
