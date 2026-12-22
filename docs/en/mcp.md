# MCP servers

🇬🇧 English · 🇮🇹 [Italiano](../it/mcp.md) · ⬅️ [Index](index.md)

PicoBot connects any [Model Context Protocol](https://modelcontextprotocol.io/) server (local over `stdio` or remote
over HTTP) listed in `config/mcp_config.json` (mounted read-only at `/app/config`).
Without the file, or with no enabled servers, the bot starts normally and adds no extra agents or prompt instructions.

To get started, copy the example file (a `filesystem` server restricted to `/app/workspace`):

```bash
cp config/mcp_config_example.json config/mcp_config.json
```

`config/mcp_config.json` is git-ignored because it holds your own services.

## How agents use MCP servers

```mermaid
flowchart TD
    J["config/mcp_config.json"] --> R["McpRegistry + supervisor<br/>connect · ping · retry · reload"]
    R -- "catalog (name + description)" --> RT{{"Router PicoBot<br/>cheap model"}}
    R -- "scope: simple | all" --> I["Integrations<br/>(SimpleTeam · cheap model)"]
    R -- "scope: complex | all" --> CA["Researcher + Analyst<br/>(ComplexTeam · strong model)"]
    I & CA --> G["mcp_guard<br/>annotation-based confirmation"]
    G -- "write / destructive actions" --> U([User confirmation: Telegram · CLI · API approve_code])
```

- **Dynamic catalog in the router.** For every currently connected server, the router and team leaders receive its name
  and a short description in their system instructions. When you ask about a connected service (smart home, personal
  wiki, library documentation, historical series), the router knows to delegate instead of answering from memory. When
  a server goes down or none is connected, it disappears from the catalog.
- **Integrations (`SimpleTeam`, cheap model).** Dedicated specialist for quick queries and actions on MCP servers
  ("what's the living-room temperature?", "turn on the kitchen light", "search my wiki for X"). It is created only
  when at least one enabled server has `scope` `simple` or `all`.
- **Researcher and Analyst (`ComplexTeam`, strong model).** Receive servers with `scope` `complex` or `all`, so they
  can query your services during multi-step research, analysis, and Office document preparation. **Writer** and
  **Critic** never receive MCP tools: the Writer formats and delivers the material prepared by the team, saving
  thousands of tool-schema tokens on every step.
- **Server instructions.** Many MCP servers return usage guidance during the MCP handshake (`instructions`, such as
  which tool to call first). PicoBot reads those instructions upon connection and injects them into the agents that
  mount the server, truncated to `picobot.max_instructions_chars` characters.

## `config/mcp_config.json` format

The file follows the Claude Desktop and VS Code format (`mcpServers`), plus the optional `enabled` flag, the `type`
alias, and an optional `picobot` block for PicoBot-specific behavior:

```json
{
  "mcpServers": {
    "home-assistant": {
      "type": "streamableHttp",
      "url": "${HA_MCP_URL}",
      "timeout_seconds": 30,
      "picobot": {
        "description": "Smart home: lights, sensors, climate and automations",
        "scope": "all",
        "confirm": "auto",
        "exclude_tools": ["ha_manage_backup"],
        "max_instructions_chars": 2000
      }
    },
    "llmbase": {
      "url": "http://192.168.1.214:5555/mcp/",
      "headers": {
        "X-API-Key": "${LLMBASE_API_KEY}"
      },
      "picobot": {
        "description": "Personal knowledge base (wiki): search and Q&A over notes",
        "include_tools": ["kb_search", "kb_ask", "kb_get", "kb_list"],
        "instructions": "Use kb_ask for open questions; use kb_search followed by kb_get to read specific articles."
      }
    },
    "curvo": {
      "url": "https://curvo.eu/backtest/mcp",
      "picobot": {
        "tool_prefix": "curvo",
        "scope": "complex"
      }
    },
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem@1.0.0", "/app/workspace"],
      "enabled": false
    }
  }
}
```

### Server keys (top level)

| Key | Default | Meaning |
|---|---|---|
| `command` + `args` | — | Local `stdio` server started as a subprocess (the Docker image ships `npx` and `uvx`) |
| `env` | — | Extra environment variables passed to the `stdio` subprocess |
| `url` | — | `http://` or `https://` endpoint of a remote server (mutually exclusive with `command`) |
| `headers` | — | HTTP headers sent to the remote server (e.g. `Authorization` or `X-API-Key`) |
| `transport` | `streamable-http` with `url`, `stdio` with `command` | MCP transport: `streamable-http`, `sse` or `stdio` |
| `type` | — | Claude Desktop / VS Code alias for `transport` (`streamableHttp` and `http` → `streamable-http`, `sse` → `sse`, `stdio` → `stdio`) |
| `timeout_seconds` | `30` | Connection and read timeout in seconds (`1`–`600`), applied to both `stdio` and HTTP |
| `enabled` | `true` | `false` disables the server without removing it (its `${VAR}` placeholders are not evaluated) |
| `picobot` | `{}` | PicoBot-specific options (next table) |

Unknown top-level keys used by other clients are ignored; inside `picobot`, unknown keys or invalid values are logged
with their exact path (`picobot.<key>`) and skip only that server.

### `picobot` block

| Key | Default | Meaning |
|---|---|---|
| `description` | first sentence of the server's handshake instructions (max 120 chars), else server name | Line shown in the router and team-leader catalog |
| `instructions` | instructions sent by the server at handshake | Overrides the server's own instructions for the agents holding its tools |
| `max_instructions_chars` | `2000` | Maximum length of the instructions injected into the agent (`0` = no instructions) |
| `include_tools` | all | Allowlist of tool names to expose (cuts token usage on large servers) |
| `exclude_tools` | none | Denylist of tool names to hide from agents (e.g. backups or admin tools) |
| `tool_prefix` | none | Prepends `<prefix>_` to every tool name of this server (avoids collisions such as `curvo_search`) |
| `confirm` | `"auto"` | Human confirmation policy: `"auto"`, `"all"`, `"none"`, or a list of tool names |
| `unannotated` | `"trust"` | How `"auto"` treats tools without MCP annotations: `"trust"` (no prompt) or `"confirm"` (ask user) |
| `scope` | `"all"` | Which agents get the tools: `"simple"` (Integrations only), `"complex"` (Researcher and Analyst only), or `"all"` (both) |

> [!TIP]
> **Token budget and tool collisions.** At startup, PicoBot logs the tool count and approximate JSON schema size for
> each server (`schema ~53.2k car.`). When a server exposes dozens of admin tools you never ask for, trim them with
> `include_tools` or `exclude_tools`. If two servers sharing an agent scope expose the same tool name (e.g. `search`),
> PicoBot skips the second server with a warning: set `tool_prefix` on one of them. Avoid setting `tool_prefix` on
> servers whose own instructions refer to tools by their exact unprefixed names (such as `ha-mcp`).

## Secrets and error sanitization

Keep secrets in `.env`, never hardcoded in `mcp_config.json`: write `${NAME}` in any string field (`url`, `headers`,
`args`, `env`) and PicoBot replaces it with the value from `.env` or the process environment (environment wins). Only
the `${NAME}` syntax is supported.

- If a `${NAME}` variable is undefined, **only** that server is skipped, with a warning naming the missing variable.
- Prefer passing tokens in `headers` or `env` rather than in `url`, and use `https://` outside a trusted local network.
- Even when an endpoint embeds a secret path (such as Home Assistant private MCP URLs), PicoBot **automatically
  redacts** URL paths/queries/userinfo and expanded `${NAME}` values from logs, `/mcp`, and `GET /v1/mcp`.

## Action confirmation (`mcp_guard`)

Before running an MCP tool, the `mcp_guard` hook checks whether it requires user confirmation according to
`picobot.confirm`:

- **`"auto"` (default):** inspects standard MCP `ToolAnnotations` advertised by the server:
  - asks for confirmation when `destructiveHint` is `true` or `readOnlyHint` is `false`;
  - runs without confirmation when `readOnlyHint` is `true`;
  - when a tool carries no annotations, follows `picobot.unannotated` (`"trust"` by default, or `"confirm"` to ask).
- **`"all"`:** asks for confirmation on every tool of that server.
- **`"none"`:** never asks for confirmation on that server.
- **List of tool names** (e.g. `["kb_ingest", "kb_domains_delete"]`): asks only for the listed tools (matches both
  raw and `tool_prefix`-prefixed names).

> [!WARNING]
> MCP annotations come from the server itself, and many servers do not annotate their tools yet. For a server with
> write capabilities that exposes **no** annotations (`conferma=0 tool` in the startup log or `/mcp`), set
> `"unannotated": "confirm"`, `"confirm": "all"`, or list its mutating tools in `"confirm"`.

### Confirmation rules per channel

When a tool requires confirmation:

| Channel | Behavior |
|---|---|
| **Telegram** | Sends `🔌 <server> vuole eseguire «<title>» (<tool>)` with a preview of the arguments (up to 400 chars) and **Conferma** / **Annulla** inline buttons |
| **CLI** | Prompts in the terminal with `[y/N]` |
| **REST API** | Allowed **only** when `POST /v1/chat` sets `"approve_code": true`; refused otherwise |
| **Email and schedules** | **Always refused** (even when code execution is pre-approved); read-only MCP tools continue to work normally |

An answer (yes or no) is cached for **that tool** for the rest of the current request, preventing repeated prompts or
retry loops after a refusal. When an action is refused or times out (`code.confirm_timeout_s`), the tool is never
called and PicoBot appends a fixed notice to the reply:

```text
⚠️ Azione MCP non eseguita: conferma negata o scaduta.
```

## Dynamic availability and supervisor

MCP servers may not be ready when PicoBot boots (for example another container or a NAS starting slower) or may drop
and recover while the bot is running. A single background supervisor task manages all MCP connections:

- **Non-blocking startup:** reachable servers connect right away; unreachable ones enter `down` state and PicoBot
  starts normally.
- **Background health checks:** every `mcp.mcp_health_interval_s` seconds (default `60`, minimum `10`, configured in
  `config/config.yaml`) the supervisor pings connected servers without adding latency to user requests. If a tool
  call fails mid-conversation with a transport or dead-session error, that server is checked immediately.
- **Exponential backoff retries:** `down` servers are retried automatically (`60 s`, `120 s`, `240 s`… up to
  `mcp.mcp_retry_max_s`, default `600 s` = 10 minutes).
- **Live agent updates:** whenever a server drops or reconnects, the next request updates the tools of Integrations,
  Researcher, and Analyst and refreshes the router catalog in place.

## Status and hot-reload commands & API

| Interface | Access | What it does |
|---|---|---|
| `/mcp` | Admins on Telegram (`ADMIN_USER_IDS`), always in the CLI | Shows every server's status: loaded tools, `scope`, confirmed-tool count, or downtime, next retry time, and sanitized error |
| `/mcp_reload` | Admins on Telegram (`ADMIN_USER_IDS`), always in the CLI | Re-reads `config/mcp_config.json` (and `.env` on disk) without restarting: connects added or changed servers, retries down ones, closes removed ones, and keeps unchanged connections open |
| `GET /v1/mcp` | REST API (Bearer token) | Returns summary counts and per-server JSON status (never URLs, headers, or secrets) |
| `GET /health` | Public | Includes numeric counts only: `"mcp": {"configured": N, "connected": K}` |

Sample `/mcp` output:

```text
✅ home-assistant — 10 tool · scope all · conferma 3 tool
❌ llmbase — giù da 4 min · prossimo tentativo 21:15 · ConnectError: All connection attempts failed
⏸ filesystem — disabilitato
```

If `/mcp_reload` runs while another chat has an active request in flight, new servers become available immediately for
subsequent requests while closing replaced or removed sessions is automatically deferred until the active request
finishes. If the JSON file has a syntax error, `/mcp_reload` reports it and keeps the previous MCP configuration live.
