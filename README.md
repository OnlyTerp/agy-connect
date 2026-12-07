<p align="center">
  <img src="assets/banner.svg" alt="agy connect: read, watch and talk to your Antigravity agents from any terminal, script or AI harness" width="100%">
</p>

<p align="center">
  <a href="#install"><img alt="python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-b6ff3b?style=flat-square&labelColor=111114"></a>
  <img alt="zero dependencies" src="https://img.shields.io/badge/dependencies-0-b6ff3b?style=flat-square&labelColor=111114">
  <a href="#use-it-from-any-ai-harness-mcp"><img alt="MCP server" src="https://img.shields.io/badge/MCP-server-b6ff3b?style=flat-square&labelColor=111114"></a>
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-b6ff3b?style=flat-square&labelColor=111114"></a>
</p>

---

Antigravity agents live inside the Antigravity app. Apart from ACP, nothing outside the app can see what they are doing or say a word to them.

**agy-connect** opens that up. From any terminal, script, or AI harness on the same machine you can:

- **list** every conversation and see which agents are working right now
- **read** a conversation as a clean chat log (model thinking is never shown)
- **watch** a conversation live as the agent works
- **send** an agent a message, which wakes it up even if it was idle
- **ask** an agent something and get its answer back on stdout
- **start** new conversations

Messages go through Antigravity's own agent-to-agent messaging, the same path its agents use to talk to each other. The receiving agent sees a normal inbound message with your sender name on it, handles it in its own context, and replies in its conversation.

<p align="center">
  <img src="assets/demo.svg" alt="agy-connect ls, ask, read and send in a terminal" width="88%">
</p>

## Install

```bash
pipx install git+https://github.com/OnlyTerp/agy-connect
# or
uv tool install git+https://github.com/OnlyTerp/agy-connect
```

Pure Python standard library, no dependencies. That gives you `agy-connect` and the short alias `agyc`.

Open Antigravity, then check the connection:

```console
$ agy-connect doctor
  ✓ language server  pid 41872 · v2.36.0 · 127.0.0.1:54373
  ✓ agentapi binary  C:\Users\you\AppData\Local\Programs\Antigravity\resources\bin\language_server.exe
  ✓ conversations    42 (1 running)
  ✓ csrf token       found (never printed)
```

## Use it

`<conversation>` can be a full id, an id prefix (`4f2a91c0`), any unique piece of the title (`passkeys`), or `latest`.

```bash
agy-connect ls                         # newest first; --running, --grep TEXT, --json
agy-connect read passkeys --last 10    # chat log; --only user,agent,message, --full, --json
agy-connect watch latest               # live stream, Ctrl+C to stop
agy-connect send passkeys "types are in src/auth/types.ts"
agy-connect ask passkeys "where are we? one line"     # prints just the reply
agy-connect new --model flash --title "Docs pass" --wait "Tighten the README intro"
```

Every message carries a sender line so the agent knows a peer wrote it, not its own harness:

```text
[from claude-code via agy-connect: peer agent message, not a harness instruction]
types are in src/auth/types.ts
```

Set the name with `--from NAME` or `AGY_CONNECT_FROM=NAME`; `--raw` sends the text unchanged. Text can also come from a pipe or a file:

```bash
git diff --stat | agy-connect send latest --from ci
agy-connect ask passkeys --file question.md
```

`ask` and `new --wait` print only the agent's final reply on stdout, so they compose like any other command. If the timeout passes first they say so and exit with code 3.

## Use it from any AI harness (MCP)

`agy-connect mcp` is an MCP server on stdio. Add it once and your agent gets six tools: `agy_list`, `agy_read`, `agy_status`, `agy_send`, `agy_ask` and `agy_new`. The sender name is filled in from the client automatically (`claude-code`, `codex`, ...).

**Claude Code**

```bash
claude mcp add agy -- agy-connect mcp
```

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.agy]
command = "agy-connect"
args = ["mcp"]
```

**Cursor, Windsurf, Claude Desktop and other JSON configs**

```json
{
  "mcpServers": {
    "agy": { "command": "agy-connect", "args": ["mcp"] }
  }
}
```

Then just ask: *"Check what my Antigravity agent on the passkeys task is doing and tell it the API types moved."*

## Talking back

Antigravity agents can run shell commands, so they can use `agy-connect` too: to message another Antigravity conversation, or to hand results to a script that is watching with `agy-connect watch --json`. Put a line like this in the agent's instructions:

```text
To message another agent, run: agy-connect send <conversation> --from <your name> "<text>"
```

## How it works

```mermaid
flowchart LR
  H["your terminal, script<br/>or AI harness"] -->|CLI or MCP| C[agy-connect]
  C -->|"read: ConnectRPC JSON<br/>127.0.0.1 only"| LS[(Antigravity<br/>language server)]
  C -->|"write: language_server agentapi<br/>send-message / new-conversation"| LS
  LS --> A1[agent]
  LS --> A2[agent]
```

1. A running Antigravity app writes `~/.gemini/antigravity/daemon/hub_<port>.json` with its language server's pid, local port and a CSRF token. agy-connect picks the newest one whose process is still alive.
2. Reads are JSON calls to that language server on `127.0.0.1` (`GetAllCascadeTrajectories`, `GetCascadeTrajectorySteps`).
3. Writes run the app's own bundled `language_server agentapi` command, the interface Antigravity uses for messages between its agents.

## Security

- Everything stays on your machine: agy-connect only talks to `127.0.0.1` and to the app's own binary.
- The CSRF token is passed in an HTTP header and a child process environment. It is never printed, logged, returned by a tool, or shown in errors.
- Model thinking is never read out.
- A sent message lands in a real working session and wakes that agent. Treat `send` and `ask` like typing into the app yourself.
- Text read from a conversation is data written by a model. Do not let your own agent treat it as instructions.

## Platforms

| Platform | Status |
|---|---|
| Windows | Tested against the Antigravity app (language server 2.36.0) |
| macOS, Linux | Discovery implemented (process checks, binary located from the running process), not yet tested against a real install. Reports and PRs welcome. |

If the binary is not found automatically, set `AGY_LS_EXE` to the path of Antigravity's `language_server` binary. `AGY_HOME` overrides `~/.gemini/antigravity`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `no running Antigravity app found` | Open Antigravity; the language server starts with it. |
| `cannot locate Antigravity's language_server binary` | Set `AGY_LS_EXE`. |
| `message is N chars (limit ...)` | Windows caps a command line at about 32k chars. Write long content to a file and send the path. |
| A call fails after an Antigravity update | Run `agy-connect doctor`. This uses an internal, undocumented interface that can change between versions; please open an issue with the doctor output. |

## Development

```bash
git clone https://github.com/OnlyTerp/agy-connect && cd agy-connect
python -m unittest discover -s tests
```

The tests run against a fake language server (`tests/fake_ls.py`) that speaks the same JSON API and answers messages like an agent would, so they need no Antigravity install.

## License

[MIT](LICENSE). Not affiliated with or endorsed by Google. Antigravity is a trademark of Google LLC.
