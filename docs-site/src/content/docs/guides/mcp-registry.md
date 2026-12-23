---
title: Your own MCP registry
description: Let GitHub Copilot and other programs that read an MCP registry show the MCP servers an administrator approved in Commonbook, and no others.
---
An MCP registry is a list of MCP servers that a program can read, so people can find a server and install it from their
editor. Commonbook can be that list for your organisation. It holds the MCP servers that were
[shared through Commonbook and approved by an administrator](../share-skills/#mcp-servers), and nothing else. Nothing
comes in from a public registry, and nothing goes to one.

The registry is off until you switch it on. It can only be read: there is no route to publish, change or remove a server.

## What is in it

A shared MCP server is listed when all of this is true:

- An administrator approved it, so it is in `mcps/<name>/` on the default branch of the shared repository.
- It has a `server.json`: the file that says how a program connects.
- That `server.json` keeps [the rules](../../reference/mcp/#serverjson), and no other shared server has the same server
  name. When two have the same name, both are left out. The server log names what is left out.

An MCP server that the indexer found in some repository is never in the registry. Neither is a proposal that waits or was
rejected.

A server that was shared earlier has no `server.json`. Agents still find it and fetch it with `get_mcp`, but it is not in
the registry. Commonbook does not guess how to connect to it. Ask your agent to propose
[a new version](../share-skills/#a-new-version-of-a-shared-mcp-server) with the connection details.

The registry lists the version that is shared now. Earlier versions cannot be asked for.

## Who can read it: choose first

`COMMONBOOK_REGISTRY` has two values that switch the registry on. `off` or empty means off. Any other word stops the server at
start.

| Value | Who can read the list |
|---|---|
| `token` | programs that send a Commonbook token, as for every other address of the server |
| `open` | everybody who can reach the server, without a token |

**What `open` shows.** Per approved server: its name, title and description, its web address or its package, and which
headers, arguments and variables a user must fill in: the whole `server.json`. So internal host names are readable too.
`MCP.md`, the search, the admin page and `/mcp` stay closed.

**Secrets.** Commonbook refuses a `server.json` with a value in a place that by its name is for a secret, such as a
header `Authorization`, an argument `--token` or `?key=` in an address. It also refuses the known shapes of keys, and a part
of a server's address that looks random. [The rules](../../reference/mcp/#serverjson) say what is checked. No check finds
every secret: a password in the path of an address, or under an ordinary name, can look like any other word. The
administrator reads the file before approving, and with `open` everybody reads what was missed.

**To whom.** To everybody who can reach the server. GitHub asks for a header that lets every website read the list
(`Access-Control-Allow-Origin: *`). So a website that a colleague visits can read the list through their browser, also when
your server is only on your own network. Browsers may limit this, but do not count on it. Choose `open` only when the list
may be known.

`open` opens `/v0.1/servers` and what is below it, nothing else.

**Which one do you need?** We read the source of VS Code in December 2026: it sends no token to a registry, and GitHub
documents no setting for one. So VS Code needs `open`, or a reverse proxy that lets only your own network in and adds the
header `Authorization: Bearer <token>`. Such a proxy opens the list to everybody it lets in. How JetBrains, Eclipse, Xcode,
Visual Studio and Copilot CLI sign in to a registry is not verified.

The registry specification says that a registry with sign-in should follow the authorization part of the MCP
specification (OAuth 2.1). Commonbook does not do that: `token` takes the same tokens as the rest of the server.

## Switch it on

1. Set up [sharing](../share-skills/#setup-for-the-administrator) and name an administrator. Without sharing the server
   refuses to start with the registry on.
2. Set `COMMONBOOK_REGISTRY` to `token` or `open` in `.env`. The shipped `compose.yaml` passes it to the `mcp` service, and it
   is empty, so off, until you set it. The three `COMMONBOOK_SHARE_*` variables of step 1 you add there yourself, as the
   sharing guide says.
3. Restart the server. With `open` its log has a warning that says so.
4. Check it. With `token`:

```sh
curl -s https://commonbook.example/v0.1/servers -H "Authorization: Bearer $TOKEN" | jq '.servers[].server.name'
```

With a reverse proxy in front, let `/v0.1/servers` and everything below it through, with `GET` and `OPTIONS`. The proxy
must keep `%2F` in a path or decode it to `/`; both work.

## GitHub Copilot

An owner of the organisation or enterprise on GitHub sets this in the Copilot policies for MCP:

1. **MCP Registry URL**: the address of your Commonbook server without a path, for example
   `https://commonbook.example`. Do not add `/v0.1/servers`. It must be `https`.
2. **Restrict MCP access to registry servers**: **Allow all** shows your registry and lets people use other servers too.
   **Registry only** blocks servers that are not in it.

What to know before you choose **Registry only**, from GitHub's documentation in December 2026:

- It is a public preview, and GitHub does not recommend it as the way to restrict access. It names
  `managed-settings.json` for that.
- It compares names only. Somebody who edits their configuration can get around it. It is no security boundary.
- A server that runs on the user's own machine must be in the registry too, under exactly the name it is installed with.
- It works in Copilot CLI, VS Code, Visual Studio, JetBrains, Eclipse and Xcode, in some of these only in a version before
  release. It does not work for Copilot in the cloud.

## Claude Code

Claude Code has no list of servers to browse and does not read an MCP registry. Its users find shared servers with
`find_existing` and `get_mcp`. To limit which servers it may use, see `managed-mcp.json` and `allowedMcpServers` in its own
documentation.

## When something changes

- **Approve, withdraw and put back** on the admin page count at once.
- A change made on the forge itself, or by another Commonbook process, shows after at most about 10 seconds.
- When the forge does not answer, the registry gives the last list it read, for at most 5 minutes. After that it
  answers 503. It never gives an empty list because the forge is down or does not find the branch. Only a new repository
  that the forge itself calls empty gives an empty list. In those 5 minutes a server that was withdrawn on
  the forge itself can still be listed.
- When the forge is slow, the first requests after a start can get a 503 while the server goes on reading. The list is there
  when it is done.
- A program can keep its own copy of the list. Withdrawing a server does not remove it from machines where it is
  installed.

The addresses, parameters and errors are in the [reference](../../reference/mcp/#mcp-registry).
