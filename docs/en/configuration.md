# Configuration

🇬🇧 English · 🇮🇹 [Italiano](../it/configuration.md) · ⬅️ [Index](index.md)

PicoBot reads its settings from two files. Source of truth: [`src/picobot/config.py`](../../src/picobot/config.py).

- **`.env`**: keys and secrets, i.e. the [keys listed below](#keys-in-env). Only there: in the YAML they are an error.
- **`config/config.yaml`**: everything else, split into blocks (`memory:`, `web:`, `code:`, …). Start from
  [`config/config_example.yaml`](../../config/config_example.yaml): `cp config/config_example.yaml config/config.yaml`,
  then change only what you need. The example holds the code defaults, except `voice.stt_url`
  (`http://stt:8000`), which turns voice messages on: if you do not run the `stt` service, leave it empty. The
  keys fixed by the Dockerfile (see below) are commented out in it.
  Without `config.yaml` the defaults apply, as in earlier versions.

**Precedence**, strongest first: environment variables, `.env`, `config/config.yaml`, defaults. Environment variable
names still work (`HISTORY_RUNS=10` in `.env` counts as `memory.history_runs: 10`) and **win over the YAML**: to move
a setting into the YAML file, remove its line from `.env`. When a key is set in both, the log shows a warning at
startup such as `HISTORY_RUNS (ambiente/.env) prevale su memory.history_runs (config/config.yaml)`.

**Secrets in the YAML:** a value can be written as `${NAME}` and is taken from `.env` or the environment, as in
`mcp_config.json`.

**Errors:** an unknown block or key (including a valid key in the wrong block), a value of the wrong type, an
undefined `${NAME}` or a key reserved for `.env` stop the startup, with a message such as
`Configurazione non valida: config/config.yaml: memory.histroy_runs: chiave sconosciuta`.

The file is read only at startup: after a change run `docker compose restart`. A change to `.env` needs
`docker compose up -d` instead, because `restart` does not re-read `env_file`.

> **In the Docker image** the `Dockerfile` sets `DATA_DIR`, `WORKSPACE_DIR`, `SKILLS_DIR`, `API_HOST=0.0.0.0` and
> `NODE_PATH`. They are environment variables, so they win: in the container `paths.data_dir`, `paths.workspace_dir`,
> `skills.skills_dir`, `api.api_host` and `code.node_path` in the YAML have no effect.

Booleans accept `true`/`false`. Environment variables are case-insensitive; in the YAML, blocks and keys are written
in lowercase, as in the tables.

## Keys in `.env`

| Variable | Default | Description |
|---|---|---|
| `OPENROUTER_API_KEY` | — | API key. **Required** (or `OPENAI_API_KEY`) |
| `OPENAI_API_KEY` | — | Used only if `OPENROUTER_API_KEY` is empty |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | OpenAI-compatible endpoint |
| `LLM_MODEL_ID` | `openai/gpt-4o-mini` | Cheap model: router, SimpleTeam, document summaries, memory |
| `LLM_STRONG_MODEL_ID` | *(empty)* | Strong model, ComplexTeam only. Empty = `LLM_MODEL_ID` |
| `LLM_EXTRACTOR_MODEL_ID` | *(empty)* | Optional model for the stateless `WebExtractor` sub-agent (`extract_from_webpage`). Empty = `LLM_MODEL_ID` |
| `LLM_DREAM_MODEL_ID` | *(empty)* | Optional model for Auto Dream (`dream.py`). Empty = `LLM_STRONG_MODEL_ID` (then `LLM_MODEL_ID`) |
| `TELEGRAM_BOT_TOKEN` | — | Bot token. Empty = Telegram disabled |
| `TELEGRAM_ALLOWED_USER_IDS` | — | Comma-separated numeric IDs. Empty = **nobody** (the bot refuses to start) |
| `ADMIN_USER_IDS` | — | Comma-separated numeric ids allowed to run admin commands on Telegram (`/skill_add`, `/skill_remove`, `/mcp`, `/mcp_reload`, `/selftest`). Empty = commands off for everyone; `ALLOW_ALL_USERS=true` alone makes nobody an admin |
| `API_TOKENS` | — | Comma-separated `token:user_id` pairs. Empty = API disabled |
| `CLI_USER_ID` | `cli` | User ID of the CLI. Set it to your Telegram ID to share memory |
| `AGENTMAIL_API_KEY` | — | AgentMail API key. Email is enabled only with this key **and** `email.inbox_id` |
| `EMAIL_ALLOWED_SENDERS` | — | Allowed senders, comma-separated `address[:user_id]` (e.g. `io@pippo.com:123456789`); the address is case-insensitive. Without `:user_id` the user_id is the lowercased address. Empty = **no sender allowed**. An entry without `@` or with an empty trailing `:` stops the startup |
| `BRAVE_API_KEY` | *(empty)* | [Brave Search API](https://brave.com/search/api/) key. When set, Brave is tried first for both web search (LLM Context endpoint) and news search; without a key it is skipped |
| `JS_RENDERER_API_KEY` | *(empty)* | Optional Bearer token sent to the Level-2 JS renderer endpoint configured in `web.js_renderer_url` |

Three variables that PicoBot does not read from `config.yaml` also stay in `.env`:

| Variable | Default | Description |
|---|---|---|
| `API_BIND` | `127.0.0.1` | **Compose variable**: host interface the port is published on. `0.0.0.0` exposes it |
| `AGNO_TELEMETRY` | `false` | PicoBot turns Agno telemetry off unless you set it to `true` |
| `KEENABLE_API_KEY` | *(empty)* | Optional. Read by Agno's `KeenableTools`; without it the Keenable web search uses the public endpoint, with lower rate limits. It reaches the process through the compose `env_file`; when running outside Docker, export it in the shell |

## Blocks of `config/config.yaml`

Each table is a block. The **Variable** column is the equivalent environment variable name, still valid.

### `telegram`

| Key | Variable | Default | Description |
|---|---|---|---|
| `telegram.allow_all_users` | `ALLOW_ALL_USERS` | `false` | Authorizes every Telegram user. Avoid on a public bot |
| `telegram.reply_format` | `REPLY_FORMAT` | `markdown` | Format of replies on Telegram: `markdown` (simple), `markdownv2` or `html`. Fixed-width block tables in all three |

### `paths`

| Key | Variable | Default | Description |
|---|---|---|---|
| `paths.data_dir` | `DATA_DIR` | `/app/data` | Database (`picobot.db`), Telegram state, inbox, outbox. Fixed by the Dockerfile in the container |
| `paths.workspace_dir` | `WORKSPACE_DIR` | `/app/workspace` | `scripts/` and `outputs/` of the agents. Fixed by the Dockerfile in the container |
| `paths.mcp_config_path` | `MCP_CONFIG_PATH` | `/app/config/mcp_config.json` | MCP servers JSON file — see [mcp.md](mcp.md) |

### `mcp` (MCP servers supervisor)

| Key | Variable | Default | Description |
|---|---|---|---|
| `mcp.mcp_health_interval_s` | `MCP_HEALTH_INTERVAL_S` | `60` | Seconds between liveness pings on connected MCP servers and retry checks (minimum 10) |
| `mcp.mcp_retry_max_s` | `MCP_RETRY_MAX_S` | `600` | Maximum exponential-backoff delay for unreachable MCP servers, in seconds (minimum 60) |

### `memory` (session, memory and cost)

| Key | Variable | Default | Description |
|---|---|---|---|
| `memory.history_runs` | `HISTORY_RUNS` | `6` | Previous runs included in the router context |
| `memory.history_max_tool_calls` | `HISTORY_MAX_TOOL_CALLS` | `0` | Past tool-call results kept in router history (`0` = keep user/assistant text only, avoids token bloat and error imitation) |
| `memory.enable_memory` | `ENABLE_MEMORY` | `true` | Long-term memories (agentic: the router decides when to save) |
| `memory.enable_learning` | `ENABLE_LEARNING` | `true` | Structured profile and entities |
| `memory.enable_session_summaries` | `ENABLE_SESSION_SUMMARIES` | `false` | Session summaries: **+1 LLM call per run** |
| `memory.enable_critic` | `ENABLE_CRITIC` | `true` | Adds the Critic to the ComplexTeam |
| `memory.team_max_iterations` | `TEAM_MAX_ITERATIONS` | `3` | Max Critic revision rounds and team delegation budget (`1`–`10`) |
| `memory.agent_max_tool_calls` | `AGENT_MAX_TOOL_CALLS` | `12` | Max tool calls per single member agent (`2`–`40`; Critic capped at `4`) |
| `memory.compress_tool_results` | `COMPRESS_TOOL_RESULTS` | `false` | Compress older tool results in team leaders using the cheap model |

### `dream` (nightly sleep-time memory consolidation — Auto Dream)

| Key | Variable | Default | Description |
|---|---|---|---|
| `dream.enable_dream` | `ENABLE_DREAM` | `true` | Enables nightly consolidation and `/dream` |
| `dream.dream_cron` | `DREAM_CRON` | `"30 3 * * *"` | 5-field cron expression in `scheduler.timezone` |
| `dream.dream_min_hours` | `DREAM_MIN_HOURS` | `20` | Minimum hours since the last automatic Dream (`1`–`720`) |
| `dream.dream_min_runs` | `DREAM_MIN_RUNS` | `3` | Minimum new conversational turns waiting for automatic consolidation (`1`–`200`) |
| `dream.dream_idle_min` | `DREAM_IDLE_MIN` | `30` | Minimum user idle minutes before automatic Dream runs (`0`–`1440`) |
| `dream.dream_max_memories` | `DREAM_MAX_MEMORIES` | `20` | Hard cap on atomic consolidated memories per user (`5`–`100`) |
| `dream.dream_chunk_chars` | `DREAM_CHUNK_CHARS` | `60000` | Character threshold above which gathered transcripts use parallel map-reduce (`10000`–`200000`) |
| `dream.dream_history_keep` | `DREAM_HISTORY_KEEP` | `5` | Max pre-Dream snapshots retained per user for `/dream undo` (`1`–`30`) |
| `dream.dream_cooldown_s` | `DREAM_COOLDOWN_S` | `300` | Cooldown between manual `/dream` or `/dream dry` runs (`0`–`3600`) |
| `dream.dream_notify` | `DREAM_NOTIFY` | `false` | If `true`, sends a Telegram summary after automatic cycles that apply changes |

### `web`

| Key | Variable | Default | Description |
|---|---|---|---|
| `web.region` | `REGION` | `it-it` | Region of web and news search results (e.g. `it-it`, `us-en`, `gb-en` or `uk-en`, `wt-wt` for worldwide): passed to DDGS engines and mapped to Brave Search `country`/`search_lang` (`uk` → `GB`, `wt-wt` → `ALL`); does not apply to Keenable |
| `web.brave_max_tokens` | `BRAVE_MAX_TOKENS` | `2048` | Maximum token budget of page excerpts returned by Brave LLM Context per search (`1024`–`32768`) |
| `web.js_renderer_url` | `JS_RENDERER_URL` | *(empty)* | Optional Level-2 HTTP endpoint for JavaScript rendering (e.g. `http://crawl4ai:11235`). Empty = Level-1 `curl_cffi` fetch only |
| `web.js_renderer_type` | `JS_RENDERER_TYPE` | `crawl4ai` | JS renderer protocol: `crawl4ai` (`POST /crawl` with `{"urls": [url]}`) or `generic` (`POST {"url": url}`) |
| `web.web_extract_timeout_s` | `WEB_EXTRACT_TIMEOUT_S` | `25` | Overall fetch timeout per page in `extract_from_webpage`, in seconds (`5`–`120`) |
| `web.web_extract_chunk_chars` | `WEB_EXTRACT_CHUNK_CHARS` | `60000` | Character threshold below which `WebExtractor` runs a single LLM call (`10000`–`200000`); above it uses parallel map-reduce |
| `web.web_extract_max_chars` | `WEB_EXTRACT_MAX_CHARS` | `240000` | Hard cap on page characters passed to the `WebExtractor` sub-agent (`20000`–`500000`) |
| `web.web_extract_max_fetches` | `WEB_EXTRACT_MAX_FETCHES` | `6` | Maximum network fetches per user request made by `extract_from_webpage` (`1`–`30`); cache hits do not count |

### `code` (generated code)

| Key | Variable | Default | Description |
|---|---|---|---|
| `code.code_timeout_s` | `CODE_TIMEOUT_S` | `30` | Wall-clock timeout per execution |
| `code.code_max_output` | `CODE_MAX_OUTPUT` | `4000` | Characters of stdout/stderr returned to the agent |
| `code.confirm_timeout_s` | `CONFIRM_TIMEOUT_S` | `300` | Seconds to answer a confirmation (code: one per request; skill replacement); no answer = refused |
| `code.code_node_mem_mb` | `CODE_NODE_MEM_MB` | `1536` | Address-space limit for Node (pptxgenjs aborts below ~1 GB). Python: fixed 768 MB |
| `code.code_max_runs` | `CODE_MAX_RUNS` | `6` | Approved executions per request, skill scripts included. Every execution and refusal is logged at INFO (`Codice: ...`) |
| `code.allow_code` | `ALLOW_CODE` | `true` | `false` = no channel runs code, skill scripts included. `true` = Telegram/CLI with **one confirmation per request**, API with `approve_code`, schedules approved at creation; anyone in `EMAIL_ALLOWED_SENDERS` can make PicoBot run code by email **without** confirmation |
| `code.node_path` | `NODE_PATH` | *(empty)*; `/usr/local/lib/node_modules` in the image | Global Node packages visible to scripts. Fixed by the Dockerfile in the container |

### `outputs` (delivered files)

| Key | Variable | Default | Description |
|---|---|---|---|
| `outputs.max_output_mb` | `MAX_OUTPUT_MB` | `20` | Max size of a delivered file |
| `outputs.max_output_files` | `MAX_OUTPUT_FILES` | `5` | Max files per request |
| `outputs.output_extensions` | `OUTPUT_EXTENSIONS` | `docx,pptx,xlsx,csv,txt,md,pdf,html,json,py` | Deliverable extensions |
| `outputs.outbox_ttl_h` | `OUTBOX_TTL_H` | `24` | Hours an API file stays downloadable |

### `trace` (request trace)

| Key | Variable | Default | Description |
|---|---|---|---|
| `trace.trace_enabled` | `TRACE_ENABLED` | `false` | One JSON line per request in `data/trace.jsonl` (teams, agents, tools, results); `/trace` shows the last one |
| `trace.trace_max_mb` | `TRACE_MAX_MB` | `5` | Above this size `trace.jsonl` becomes `trace.jsonl.1` |

### `logging` (process log)

| Key | Variable | Default | Description |
|---|---|---|---|
| `logging.log_level` | `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. The CLI stays at `WARNING` unless `DEBUG` |
| `logging.log_format` | `LOG_FORMAT` | `text` | `text` = readable lines (development); `json` = one JSON line per event (production) |

Levels, format and best practices: [Troubleshooting](troubleshooting.md#logs).

### `skills`

| Key | Variable | Default | Description |
|---|---|---|---|
| `skills.enable_skills` | `ENABLE_SKILLS` | `true` | Enables skills in the ComplexTeam |
| `skills.skills_dir` | `SKILLS_DIR` | `/app/skills` | Skills folder (the host CLI falls back to `./skills`). Fixed by the Dockerfile in the container |
| `skills.skills_list_max` | `SKILLS_LIST_MAX` | `50` | Max entries returned by `list_skills` |
| `skills.skills_router_hint_max` | `SKILLS_ROUTER_HINT_MAX` | `15` | Skill names shown to the router |

### `documents`

| Key | Variable | Default | Description |
|---|---|---|---|
| `documents.max_upload_mb` | `MAX_UPLOAD_MB` | `15` | Max uploaded document size |
| `documents.doc_chunk_chars` | `DOC_CHUNK_CHARS` | `100000` | Below this size a summary is a single call; above it, parallel map + reduce |
| `documents.doc_max_chars` | `DOC_MAX_CHARS` | `400000` | Extracted text is truncated here |

### `voice` (voice messages, STT)

| Key | Variable | Default | Description |
|---|---|---|---|
| `voice.stt_url` | `STT_URL` | *(empty = off)* | Transcription service, e.g. `http://stt:8000` |
| `voice.stt_timeout_s` | `STT_TIMEOUT_S` | `180` | Max wait for a transcript |
| `voice.max_voice_s` | `MAX_VOICE_S` | `300` | Max voice duration, checked before downloading |

The variables of the `stt` container (`STT_MODEL`, `STT_BEAM_SIZE`, …) belong to the compose file and are described
in [voice.md](voice.md).

### `scheduler`

| Key | Variable | Default | Description |
|---|---|---|---|
| `scheduler.timezone` | `TIMEZONE` | `Europe/Rome` | Time zone of cron expressions |
| `scheduler.schedule_min_interval_min` | `SCHEDULE_MIN_INTERVAL_MIN` | `30` | Minimum interval between two runs (cost control) |
| `scheduler.max_schedules_per_user` | `MAX_SCHEDULES_PER_USER` | `10` | Tasks per user |

### `api`

| Key | Variable | Default | Description |
|---|---|---|---|
| `api.api_enabled` | `API_ENABLED` | `true` | Global API switch |
| `api.api_host` | `API_HOST` | `127.0.0.1` (`0.0.0.0` in the image) | Bind address inside the process. Fixed by the Dockerfile in the container |
| `api.api_port` | `API_PORT` | `8000` | Port |
| `api.api_ssl_certfile` / `api.api_ssl_keyfile` | `API_SSL_CERTFILE` / `API_SSL_KEYFILE` | — | Direct HTTPS with Uvicorn (both required) |

### `email` (AgentMail channel)

| Key | Variable | Default | Description |
|---|---|---|---|
| `email.inbox_id` | `INBOX_ID` | *(empty = off)* | AgentMail inbox address, e.g. `pippo@agentmail.to`. Email starts only with `AGENTMAIL_API_KEY` in `.env` |
| `email.poll_interval_s` | `POLL_INTERVAL_S` | `60` | Seconds between two checks of the inbox (minimum 10) |

## Startup checks

PicoBot stops with an error if:

- `config/config.yaml` is invalid (see above; this applies to `picobot skills` too);
- no LLM key is set;
- Telegram is enabled but `TELEGRAM_ALLOWED_USER_IDS` is empty and `ALLOW_ALL_USERS` is not `true`;
- Telegram is enabled and `ADMIN_USER_IDS` is not a list of numeric ids;
- no channel is active (none of Telegram, API and email).

It logs a warning (without stopping) if `API_TOKENS` is empty (the API is disabled), if the API listens on a
non-local address without TLS, or if a `config.yaml` key is also set in `.env` or the environment.
