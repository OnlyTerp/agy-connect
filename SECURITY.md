# Security

agy-connect reads a local CSRF token that Antigravity writes for its own language server and uses it to call that server on `127.0.0.1`. The token must never leave the process: not in output, logs, errors, MCP results or command lines.

If you find a way to make agy-connect print or leak the token, send a message to a conversation the caller did not name, or reach anything other than the local language server, please report it privately through [GitHub security advisories](https://github.com/OnlyTerp/agy-connect/security/advisories/new) instead of a public issue.

Never paste a `hub_*.json` file or its `csrfToken` value into an issue.
