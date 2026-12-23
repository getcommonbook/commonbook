// @ts-check
// The Commonbook documentation site (Astro Starlight; Pagefind search is built in and runs offline in the browser).
// DOCS_SITE and DOCS_BASE set where it is served: GitHub Pages for the project, or / for a local preview.
import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";

const site = process.env.DOCS_SITE || "https://getcommonbook.github.io";
const base = process.env.DOCS_BASE ?? "/commonbook";

export default defineConfig({
  site,
  base,
  telemetry: false,
  integrations: [
    starlight({
      title: "Commonbook",
      description: "Commonbook is an open-source developer portal for AI agents. Its first job: show your coding agent what your teams already have, before it builds.",
      logo: { light: "./src/assets/lockup.svg", dark: "./src/assets/lockup-dark.svg", replacesTitle: true, alt: "commonbook" },
      favicon: "/favicon.svg",
      customCss: ["@fontsource/inter/400.css", "@fontsource/inter/600.css", "@fontsource/literata/600.css", "./src/styles/brand.css"],
      head: [
        { tag: "meta", attrs: { property: "og:image", content: new URL(`${base.replace(/\/$/, "")}/social-card.png`, site).href } },
      ],
      editLink: { baseUrl: "https://github.com/getcommonbook/commonbook/edit/main/docs-site/" },
      lastUpdated: false,
      sidebar: [
        { label: "Start", items: ["start/how-it-works", "start/install", "start/first-search"] },
        { label: "Guides", items: ["guides/configure", "guides/claude-code", "guides/skill-gate", "guides/share-skills", "guides/mcp-registry", "guides/portal", "guides/search-quality", "guides/production"] },
        { label: "Reference", items: ["reference/mcp", "reference/environment"] },
        { label: "Project", items: ["project/faq", "project/status", "project/upgrading", "project/help", "project/support-the-project"] },
      ],
    }),
  ],
});
