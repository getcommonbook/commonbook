---
title: Data, secrets and personal information
order: 2
summary: What never goes into a prompt, and what to replace before you share a skill.
updated: 2026-12-18
# Adapt: link your own data classification and privacy policy.
---
## Never put into a prompt

- Passwords, tokens, private keys and other secrets.
- Personal data of customers or colleagues, unless the assistant is approved for it.
- Information that is marked confidential.

## Good to know

- The Commonbook hook sends the first part of each task prompt to the Commonbook server, which keeps it for a
  limited time. Do not paste secrets into prompts.
- When you share a skill or describe an MCP server, replace names, hosts and addresses with neutral examples.
  The connection details of an MCP server (`server.json`) are the exception: they hold the real address or package, but
  never a secret.

When in doubt, ask before you send.
