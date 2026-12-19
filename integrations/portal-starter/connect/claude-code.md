---
title: Claude Code
order: 1
---
Save the token you got from the AI platform team in a file only you can read, for example `~/.commonbook.token`
(`chmod 600 ~/.commonbook.token`). Then run, from a normal terminal (not inside Claude Code):

```sh
git clone https://github.com/getcommonbook/commonbook.git
commonbook/integrations/claude-code/install.sh --url {{mcp_url}} --token-file ~/.commonbook.token
```

This installs the search-before-you-build skill, a small hint hook and the connection to this Commonbook server. The
token stays in its file: it is not put on a command line or into Claude Code's settings. It needs `jq` and
`python3`; `--dry-run` shows what would change and `--uninstall` removes it again.
