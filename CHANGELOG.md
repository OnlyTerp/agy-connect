# Changelog

## 0.1.0

First release.

- `ls`, `read`, `watch`, `status`, `send`, `ask`, `new` and `doctor` commands.
- `agy-connect mcp`: an MCP server on stdio with `agy_list`, `agy_read`, `agy_status`, `agy_send`, `agy_ask` and `agy_new`.
- Python API: `from agy_connect import Agy`.
- Finds every running Antigravity language server (desktop app, `agy` CLI); `--hub` / `AGY_CONNECT_HUB` picks one.
- Messages carry a sender line so the receiving agent can tell a peer from its own harness.
