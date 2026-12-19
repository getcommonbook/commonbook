---
title: Other assistants
order: 2
---
Any assistant that can use a remote MCP server over streamable HTTP can connect:

- Address: `{{mcp_url}}`
- Every request carries the header `Authorization: Bearer <your token>`.

Keep the token out of shared configuration files and out of the command line where your assistant allows that.
