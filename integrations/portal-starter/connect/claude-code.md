---
title: Claude Code
order: 1
# Adapt: change "30 days" when COMMONBOOK_SEARCH_RETENTION_DAYS is not 30 on your server (0 keeps the texts forever).
---
**Before you install:** the installer adds a hook that sends the first 1000 characters of each task prompt of four words
or more, without fenced code blocks, to this Commonbook server, which keeps them for 30 days with the name of your token.
Passwords and other secrets are not filtered out, so never put them in a prompt; to switch the hook off, set
`COMMONBOOK_HINT=0` in the environment Claude Code starts with.

The hook also reports which suggested items it showed you and which of them your assistant used (how soon, and with what
kind of tool), with a code for the session but no text; that is kept for 30 days too. It also reports when you or your
assistant start an installed copy of a shared skill, with only the name of that skill, and Commonbook counts that per
day for 30 days. About once a week it asks your assistant to compare your own skills with Commonbook: that sends their
names, folder names and descriptions, which are not stored. The full list is under [What does this portal store about
me?](/portal/faq?open=what-does-the-portal-store#q-what-does-the-portal-store)

Save the token you got from the AI platform team in a file only you can read, for example `~/.commonbook.token`
(`chmod 600 ~/.commonbook.token`). Then run, from a normal terminal (not inside Claude Code):

```sh
git clone https://github.com/getcommonbook/commonbook.git
commonbook/integrations/claude-code/install.sh --url {{mcp_url}} --token-file ~/.commonbook.token
```

Does the address above start with `http://`, and is it not `localhost`? Then the installer stops, because your token would
cross the network unencrypted. Ask the AI platform team for an `https://` address. If they say that plain HTTP is fine on your
network, add `--allow-insecure-http` to the second command.

This installs the search-before-you-build skill, the hook and the connection to this Commonbook server. The
token stays in its file: it is not put on a command line or into Claude Code's settings. It needs `jq` and
`python3`; `--dry-run` shows what would change and `--uninstall` removes it again.

Do not add only the MCP server (`claude mcp add`): your assistant then has the tools, but not the hook and the skill that
make it look for existing work by itself.

## Check that it works

Start Claude Code in a project and ask: "Does Commonbook have a skill for reading PDF files?" The answer names
what Commonbook found, or says that nothing similar exists. If it says it cannot reach Commonbook, check the token
file and the address above.
