# Commonbook: BRAND.md

How Commonbook describes itself in public text: positioning, voice, naming and visual identity. Product language is English.

## Positioning

Category: **a developer portal for AI agents.**

For platform and AI leads in organisations where several teams build with coding agents and keep having the same skills, scripts and tools built again, Commonbook is an open-source developer portal for AI agents. Its first job is a reuse check for coding agents: it makes every agent look first at what already exists inside the organisation, and who owns it, before it builds. Unlike code search or a service catalogue, Commonbook puts one index over the skills and MCP servers an administrator approved. A setting adds what is found in your own git. For each hit it shows the owner. The choice between reuse, extend or build is recorded and measured.

## Purpose and promise

- **Purpose:** make every team's work findable for every agent, so nobody builds the same thing twice.
- **Promise:** *Before your agent builds it, see what your teams already have, and which team to ask.*

## One-liner and boilerplate

Use both word for word, everywhere.

**One-liner:**

> **Commonbook is an open-source developer portal for AI agents. Its first job: show your coding agent what your teams already have, before it builds.**

**Boilerplate:**

> Commonbook is an open-source developer portal for AI agents. Before a coding agent builds a script, skill or tool, Commonbook shows what your teams already have, who owns it and how fresh it is, then records whether the agent reused, extended or built anew. It runs on your own infrastructure and never phones home.

## Pillars

Say nothing stronger in public text than the current state of the project supports.

| Pillar | Objection or wish | Proof |
|---|---|---|
| **1. Finds what exists** | "We don't know what other teams have." | An index over the skills and MCP servers an administrator approved. A setting adds what is found in your own git. Retrieval quality is measured with `commonbook-eval`. |
| **2. Respects the owner** | "Reuse without the owner goes wrong." | The owner per hit, taken from CODEOWNERS. The outcome "extend with the owner" is recorded. |
| **3. Measures the saving** | "Does it actually save anything?" | The `events` table records reused, extended and built-with-reason. |
| **4. Yours to run** | "No lock-in, no data leaving." | AGPL-3.0, self-hosted compose, no telemetry that phones home. Git is the source. |

## Personality traits

| Trait | Not |
|---|---|
| Helpful: gives advice at the right moment | Naggy or blocking: never stops anything |
| Sober: figures and evidence | Hype: no promises the software cannot keep |
| Fair to makers: credits the owner | A police officer: no supervision of people, no rankings of who duplicated work |
| Clear: plain words | Jargon or consultancy talk |
| Lightly witty, like a smart colleague | Funny for the sake of it, or childish |

## Voice

Scale from the Nielsen Norman Group four dimensions of tone.

| Axis | Position |
|---|---|
| funny / serious | a little toward serious (2 of 5 funny) |
| formal / casual | casual |
| respectful / irreverent | respectful |
| enthusiastic / matter-of-fact | matter-of-fact |

- **In the voice:** "Team Payments already has a PDF parser (v1.4, updated last week). Reuse it, or ask them to extend it?"
- **Out of the voice:** the hype-register example under Banned words below.

## Banned words

Words: seamless, leverage, robust, revolutionary, game-changer, supercharge, unlock, magic, effortless, synergy, 10x, AI-powered, next-gen, cutting-edge.

Also banned, because they sound like supervision: monitor (employees), track people, oversight, enforce, compliance police.

Example of the register to avoid: "Supercharge your AI workflow with seamless, AI-powered reuse intelligence!"

## Name

- **Name: Commonbook**, one word. Product name = repo = package = CLI, in lowercase: `commonbook`. In running text: Commonbook. Never "Common Book" or "CommonBook".
- **Pronunciation:** can sound like "Chromebook" when said fast. Usage helps ("ask commonbook", "commonbook found it").

## Tagline

**See what your org already built, and who to ask.**

Alternates, in order of strength:

- Look before your agent builds.
- Reuse first. Build when it's worth it.
- The wheel exists. Your agent should know.

## Visual identity

Concept: "Shared page", an open book whose two pages overlap at the spine; the shared part is what two makers have in common.

- **Files:** `assets/brand/` in the repo: `mark.svg`, `mark-dark.svg`, `mark-mono.svg`, `wordmark.svg`, `wordmark-dark.svg`, `lockup.svg`, `lockup-dark.svg`, `social-card.png`, `social-card-dark.png`.
- **Wordmark:** always lowercase `commonbook`, Literata SemiBold, outlined in the SVG.
- **Palette:** light paper #FAF7F0, ink #1B2130, teal #0B6E69, ochre #A65B12; dark #12161D, #ECE6DA, #5CC4B9, #E8A456. All text colours pass WCAG AA in both modes.
- **Typefaces:** Literata (wordmark, headings) and Inter (body), both SIL OFL 1.1.
- **Minimum sizes:** mark 16 px in colour, 24 px one-colour; wordmark 96 px wide; lockup 140 px wide.
- **Don't:** swap the pages (teal left), add a fourth colour, stretch or rotate, put the mark on teal or ochre, add arrows, rockets, braces or eyes, re-set the wordmark in another font, add shadows or gradients.
