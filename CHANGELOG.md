# Changelog

All notable changes to PicoBot are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [0.11.2] - 2026-12-26

### Added

- **Deterministic delegation guard (`src/picobot/tools/delegation_guard.py`)**: mounted as the outermost
  `tool_hooks` entry on the router (`PicoBot`), `SimpleTeam`, and `ComplexTeam`. Automatically normalizes invalid
  `delegate_task_to_member` IDs (inner member names such as `"Web"`/`"Researcher"` redirected to
  `"simpleteam"`/`"complexteam"`, case mismatches, qualified prefixes, and close typos like `"simpletam"`),
  eliminating wasted LLM retry rounds while mutating Agno's live `self.arguments` dict in place.
- **`memory.history_max_tool_calls`** (default `0`, range `0`–`50`): passed as `max_tool_calls_from_history` on
  the router to drop bloated historical tool payloads while keeping past `user`/`assistant` turns, cutting token
  usage and preventing few-shot imitation of past delegation errors.

### Changed

- **Cleaner prompts for delegation and structured results**: updated `ROUTER`, `SIMPLE_LEADER`, and `WEB` prompts
  to specify exact lowercase team IDs (`simpleteam`/`complexteam`) and forward structured tables returned by tools
  directly without redundant preambles.
- **Improved `/trace` observability (`src/picobot/trace.py`)**: now flags soft tool errors (`Member with ID ... not
  found in the team`, `ERRORE_FETCH`, `CONTENUTO_INSUFFICIENTE`, `LIMITE_RAGGIUNTO`, `Rifiutato:`) with
  `[ERRORE]`, reports `reasoning_tokens` when present, and splits `session_summary_model` tokens into a dedicated
  `SessionSummary` node without double-counting totals.
- **`.env.example` note on `LLM_EXTRACTOR_MODEL_ID`**: recommends a fast non-reasoning model when `LLM_MODEL_ID` is a
  reasoning/thinking model.

### Fixed

- **Less DOM boilerplate in `WebExtractor` (`src/picobot/tools/web_extractor.py`)**: `_clean_html` now strips
  known cookie/consent banners (Cookiebot, OneTrust, Iubenda, Complianz, generic cookie/GDPR banners while never
  removing `html`/`body`/`main`/`article`), `[hidden]` elements, truly empty `<a>` links (preserving image-only
  links with meaningful `alt` text), and consecutive duplicate Markdown navigation-link lines.

## [0.11.1] - 2026-12-26

### Added

- **Auto Dream sleep-time memory consolidation (`src/picobot/dream.py`)**: 100% SQLite-based nightly consolidation
  isolated per `user_id` with no external tools (no network, code execution, MCP or email). Runs via an APScheduler
  system job (`dream.dream_cron`, default `30 3 * * *`) gated by `dream.dream_min_hours`, `dream.dream_min_runs`
  and `dream.dream_idle_min` (optional Telegram summary with `dream.dream_notify: true`).
  - Recovers blind-spot facts from completed top-level `agno_runs` (including `/simple`, `/complex`, `/riassumi`
    and email; excluding `sched-*` runs), stripping raw tool payloads and using parallel map-reduce above
    `dream.dream_chunk_chars`.
  - Runs a stateless `Dreamer` agent (`LLM_DREAM_MODEL_ID` optional override, falling back to `LLM_STRONG_MODEL_ID`
    → `LLM_MODEL_ID`) returning a Pydantic-validated `DreamPlan` JSON with deduplication, conflict resolution
    (*recency wins*), `YYYY-MM-DD` date anchoring, hard caps (`dream.dream_max_memories`), anti-wipe safety guard
    (aborts if `0` memories returned when `≥ 4` exist), and rich `EntityMemory` updates (`aliases`, `facts`,
    `events`, `relationships`, `archived_at`).
  - Saves lossless pre-Dream SQLite snapshots (`picobot_dream_runs`, keeping the newest `dream.dream_history_keep`
    per user) with `/dream [dry|status|undo]` (Telegram/CLI, cooldown `dream.dream_cooldown_s`), REST endpoints
    `GET /v1/dream`, `POST /v1/dream` (`429` on cooldown, `409` if disabled), `POST /v1/dream/undo` (`404` if none),
    `archived_entities` in `GET /v1/memory`, and full cleanup on `/forget`.
- **Read-only `search_entities` lookup tool**: exposed on `SimpleTeam` and `ComplexTeam` leaders to query
  non-expanded or archived entities in the user's private namespace.

### Changed

- **Shared read-only 3-layer memory visibility**: `SimpleTeam` and `ComplexTeam` leaders now read `agno_memories`
  alongside `PicoProfile` and `EntityMemory` in read-only mode (no extra LLM calls or write tools outside the router).
- **Controlled daytime agentic loops (`TeamMode.coordinate`)**: wired `memory.team_max_iterations` into router/team
  `tool_call_limit` budgets, added `memory.agent_max_tool_calls` (Critic capped at `4`) and optional
  `memory.compress_tool_results`, enabled `share_member_interactions=True` on `ComplexTeam`, and added a bounded
  `Critic` revision loop (`[DATI/ANALISI]` / `[TESTO/FORMATO]`).

## [0.11.0] - 2026-12-25

### Added

- **`extract_from_webpage` deep web extraction tool with Context Firewall** (`Web` in `SimpleTeam` and `Researcher`
  in `ComplexTeam`): 2-tier fetch keeping raw HTML/Markdown out of the main agent history.
  - **Level 1 (default)**: `curl_cffi` `AsyncSession` with Chrome TLS impersonation, manual hop-by-hop redirects
    (`allow_redirects=False`, max 5) with SSRF checks on every hop reusing `web.py`, DNS-rebinding pinning via
    `CURLOPT_RESOLVE` and `CurlInfo.PRIMARY_IP` verification, streaming `5 MB` cap, overall timeout
    (`web.web_extract_timeout_s`, default `25 s`), and textual `Content-Type` allowlist (HTML, XHTML, JSON, plain text,
    XML/RSS/Atom; binaries rejected).
  - **Level 2 (optional external JS renderer, off by default)**: HTTP client configured via `web.js_renderer_url` and
    `web.js_renderer_type` (`crawl4ai` `POST /crawl` or `generic` `POST {"url": ...}`) with optional
    `JS_RENDERER_API_KEY` Bearer token in `.env`; triggered explicitly via `render_js=True` or automatically on HTTP
    `403`/`429`/`503`, empty SPA shells, and common anti-bot challenge pages. Always validates target and returned
    redirect URLs against local/private networks.
- **High-fidelity HTML/JSON/XML extraction pipeline and stateless `WebExtractor` sub-agent**: extracts `<title>`,
  `<meta name="description">`, and compacted `application/ld+json` structured data before stripping `<script>` tags,
  resolves relative `<a href>` links to absolute URLs for multi-page drill-down, preserves meaningful `<img alt>`
  labels (including image-only links), and runs extraction inside a stateless Agno sub-agent (`LLM_EXTRACTOR_MODEL_ID`
  optional override, falling back to `LLM_MODEL_ID`) with `<pagina>` untrusted-data delimiters, parallel map-reduce
  above `web.web_extract_chunk_chars` (default `60,000`) up to `web.web_extract_max_chars` (default `240,000`),
  per-request URL cache and fetch cap (`web.web_extract_max_fetches`, default `6`), and token/duration accounting in
  `/trace` (`RunCtx.subagent_runs`). `/riassumi <url>` remains unchanged on `trafilatura`.
- **`WITH_SKILL_DEPS` Docker build argument** (`Dockerfile` and `compose-build.yaml`, default `true`): setting
  `WITH_SKILL_DEPS=false` skips `deps/*.txt` and `deps/setup.sh` for a slim core image (`688 MB` rootfs / `947 MB` on
  Docker Desktop) when Office skill packages are not needed.

### Changed

- **Lighter Docker image (no feature loss)**: `picobot` drops from `2.24 GB` (`1,666 MB` rootfs) to `1.61 GB`
  (`1,174 MB` rootfs) on Docker Desktop while keeping every Office skill library, `pandoc`, `markitdown`, `npx`, `uvx`,
  `git`, and `curl`. Node.js 20, `npm`, and `npx` are now copied from `node:20-slim` instead of Debian's `nodejs`/`npm`
  packages (eliminating ~370 apt packages such as `python3.13`, `webpack`, and `libssl-dev`); `UV_COMPILE_BYTECODE=1`
  is replaced by `PYTHONDONTWRITEBYTECODE=1` (saving ~155 MB of `.pyc` files); `site-packages/**/tests`, `__pycache__`,
  TypeScript definitions/maps, and duplicate ESM `.mjs` bundles in `react-icons` are pruned inside their install layers.

## [0.10.0] - 2026-12-21

### Added

- **MCP supervisor and registry (`McpRegistry`)**: periodic background liveness pings (`mcp.mcp_health_interval_s`,
  default 60 s), exponential backoff retries for unreachable servers (`mcp.mcp_retry_max_s`, default 600 s), immediate
  health check on transport errors, and automatic in-place updates of agent tool lists and router prompts without
  restarting the process.
- **`Integrations` specialist in `SimpleTeam`** (cheap model): handles quick queries and actions on connected MCP
  servers (smart home, personal knowledge bases, reference docs), created automatically whenever at least one enabled
  MCP server targets `simple` or `all`.
- **Dynamic MCP catalog and server instructions**: the router and team leaders receive a live catalog (`name` + short
  description) of connected MCP servers so they delegate instead of answering from memory; agents mounting an MCP
  server receive its handshake `instructions` (or a custom override), truncated to `picobot.max_instructions_chars`
  (default 2,000).
- **Per-server `picobot` block in `config/mcp_config.json`**: `description`, `instructions`, `max_instructions_chars`,
  `include_tools`, `exclude_tools`, `tool_prefix`, `confirm`, `unannotated` and `scope` (`simple` | `complex` | `all`),
  plus top-level `type` alias (`streamableHttp`, `http`, `sse`, `stdio`), HTTP `timeout_seconds` support, tool-name
  collision detection and secret/URL path sanitization in errors and status views.
- **Annotation-based MCP confirmation (`mcp_guard`)**: `confirm: "auto"` inspects standard MCP `ToolAnnotations`
  (`destructiveHint`, `readOnlyHint`), asking once per tool per request on Telegram and in the CLI, allowing the REST
  API only with `"approve_code": true`, and always refusing confirmable MCP actions on email and scheduled runs, with
  a fixed `⚠️ Azione MCP non eseguita` notice when refused.
- **MCP runtime commands and API**: `/mcp` and `/mcp_reload` (admins on Telegram, always in the CLI, with safe
  deferred session close while requests are in flight), authenticated `GET /v1/mcp`, and numeric `"mcp"` counts in
  public `GET /health`.
- **Brave Search for news & configurable token budget**: `search_news` now tries Brave's `/res/v1/news/search` first
  when `BRAVE_API_KEY` is set (falling back to DuckDuckGo/Bing/Yahoo and tracking `news` reliability separately from
  `web_search`); `web.brave_max_tokens` (`1024`–`32768`, default `2048`) configures the LLM Context token budget, and
  publication dates/sources are extracted from Brave responses when available.

### Changed

- In `ComplexTeam`, MCP tools (`scope` `complex` or `all`) are now attached only to **Researcher** and **Analyst**;
  **Writer** and **Critic** no longer carry MCP tool schemas.
- **Brave Search reliability, locale mapping, and log privacy**: `web.region` values are safely translated to Brave ISO
  parameters (`uk-en` → `GB`, `wt-wt` → `ALL`, with automatic locale-less retry on HTTP `422` and query trimming to 50
  words / 400 characters); an HTTP `200` empty match from Brave falls through to the next engine without penalizing
  Brave's 24-hour score; error logs record only HTTP status and Brave error codes (never URLs containing user queries).

## [0.9.2] - 2026-11-15

### Added

- Brave Search (official API, LLM Context endpoint) is now the first web search engine, before DuckDuckGo and
  Keenable. It returns page excerpts instead of one-line descriptions, joined in `description` like the other
  engines, about 2048 tokens per search. It needs `BRAVE_API_KEY` in `.env`; without a key it is skipped. Web only,
  no news. It calls the REST API with httpx because the `brave-search` package pins `httpx<0.26` and does not install.

## [0.9.1] - 2026-11-15

### Changed

- Code confirmation on Telegram and in the CLI is asked **once per request**, at the first execution: the answer
  covers the following executions of the same message (at most `code.code_max_runs`), and a refusal blocks them
  all. The next message asks again. The CLI now uses a new context for every request.
- `code.allow_code` is the only switch for every kind of code, skill scripts included. API (`approve_code`),
  schedules (approved at creation) and email (pre-approved) are unchanged.
- Log format: `%(asctime)s %(levelname)s %(name)s [req channel/user] message`. The summary line of each request
  (`Richiesta: target=… esito=… durata=… token=… file=… percorso=… tool=[…]`) is always logged, also with
  `trace.trace_enabled: false`. Agno and uvicorn lines use the same format.
- `code.confirm_timeout_s` is now 300 s (was 120). When a confirmation expires the bot writes that no code was run.
- The CODER, ANALYST and WRITER prompts tell the model to call `run_python` / `run_node` when asked to run or
  calculate and never to invent the output of a program it did not run.

### Added

- `run_skill_script(skill, script, args)`: Analyst and Writer can run a `.py` or `.js` script from a skill's
  `scripts/` folder, in PicoBot's sandbox (clean environment, timeout, CPU/memory limits, workspace as working
  folder) and with the same rules as `run_python` / `run_node`.
- `get_skill_script` is back, **read-only**: the agents can read a skill's scripts but cannot run them through Agno.
- Every code execution and refusal is logged at INFO level (`Codice: utente=… canale=… tipo=… esecuzione N/6
  exit=… durata=…`), without the code.
- The reason for a refused confirmation is logged: `Conferma annullata dall'utente` or `Conferma scaduta senza
  risposta` (Telegram), and a retry within an already refused request shows `motivo=gia' rifiutato in questa
  richiesta`.
- `logging` block in `config/config.yaml`: `log_level` (`LOG_LEVEL`, default `INFO`) and `log_format`
  (`LOG_FORMAT`: `text` or `json`, one JSON line per event). Every line written during a request carries a request
  id (`req`), the channel and the user.
- Tool calls are logged by an Agno hook: failures at WARNING, successes at DEBUG (name, parameter names, duration;
  never the arguments). Schedules log start and end; the sandbox logs a missing executable at WARNING and, at DEBUG,
  the tail of the output of failed code.
- `compose.yaml` and `compose-build.yaml` rotate the Docker logs (5 files of 10 MB).
- `/selftest` (Telegram, admins): checks that `outputs/` is writable, Python and Node are present, the confirmation
  button works, code runs and a file is delivered.
- Fixed notices in the reply, written by PicoBot and not by the model: `⚠️ Codice non eseguito: <reason>` when code
  was refused, expired or not allowed, and `⚠️ Nessun file è stato consegnato in questa richiesta.` when the reply
  names a document (.docx, .pptx, .xlsx, .pdf, .csv) but none was delivered.
- Telegram log lines for every confirmation: `Conferma richiesta` when the button is sent, `Click conferma` for
  every click, also the ignored ones (unknown or expired token, other user). Polling asks Telegram explicitly for
  `message` and `callback_query` updates.
- `deps/`: libraries for the Anthropic Office skills (`pdfplumber`, `pdf2image`, `reportlab`, `markitdown`,
  `react`, `react-dom`, `react-icons`, `sharp`, `poppler-utils`, `pandoc`, `qpdf`). LibreOffice is left out.

### Security

- Installed skills can run their own scripts. Install only skills whose scripts you have read and keep
  `ADMIN_USER_IDS` short. After the first confirmation of a request, the following executions are not shown before
  they run. See `docs/en/security.md`.
- `openai` and `httpcore2` logs stay at WARNING even with `LOG_LEVEL=DEBUG`: at DEBUG `openai` writes the prompts.

## [0.9.0] - 2026-11-12

### Added

- Email channel with an [AgentMail](https://docs.agentmail.to/) inbox (`AGENTMAIL_API_KEY`, `email.inbox_id`). It
  polls the inbox every `email.poll_interval_s` seconds and answers, in the same thread, mail from the addresses in
  `EMAIL_ALLOWED_SENDERS` (`address[:user_id]`, to share memory and schedules with a Telegram user); mail from anyone
  else is ignored. One session per thread, attachments handled like Telegram documents (`/riassumi` included),
  replies carry the files created by the agents (6 MB per mail). Processed mail ids are kept in the
  `picobot_email_seen` table, and mail that arrived while PicoBot was stopped is processed once. `picobot serve
  --no-email` turns the channel off; email can be the only channel.
- `send_email` tool: the agents can email a result, files included, to any address from every channel. The reply to
  that mail has the context of what was sent. Schedules created by email deliver their result by email.
- `unschedule_task` tool: delete a schedule in plain words from any channel.
- `code.allow_code` in `config/config.yaml` (default `true`): `false` stops every channel from running code.
- Schedules can run code if approved at creation (`| codice` in `/schedule`, `con_codice` in the router tool,
  `approve_code` in `POST /v1/schedules`); `/schedules` marks them `[codice]`.

### Security

- With `code.allow_code: true`, mail from an allowed sender runs code **without confirmation** (email has no one to
  ask). Keep `EMAIL_ALLOWED_SENDERS` short, or set `allow_code: false`. See `docs/en/security.md`.

## [0.8.4] - 2026-11-10

### Added

- CI/CD: a push to `main` with a version that has no release yet now publishes the images and creates the GitHub
  release by itself, after a 5-minute wait. A newer push to `main` cancels the run and the wait restarts. The release
  title and description come from the first section of `CHANGELOG.md` (`.github/scripts/changelog_release.py`).
- CI/CD: the SBOMs are optional. `SBOM: 'yes'` (or `'no'`) in the `env` block at the top of
  `.github/workflows/release_ci-cd.yml` turns them, and their release and artifact attachments, on or off; the Trivy
  reports are always attached.

## [0.8.3] - 2026-11-09

### Added

- Keenable (Agno `KeenableTools`) is now one of the web search engines, second after DuckDuckGo. It works without a
  key on the public endpoint; an optional `KEENABLE_API_KEY` raises the rate limits. It has no news search, so the
  news engines are unchanged.
- Web and news search now try the engines in order of reliability: before each search they are sorted by the share of
  attempts that returned results in the last 24 hours (an engine with no attempts counts as fully reliable, so a
  fallen one is retried after a day). Attempts are logged for 7 days in the `picobot_search_log` table of
  `picobot.db`.

### Changed

- The engine order in `tools/websearch.py` is only the starting order, no longer fixed.

## [0.8.1] - 2026-10-30

### Added

- `telegram.reply_format` in `config/config.yaml` (`markdown` default, `markdownv2`, `html`) chooses how replies are formatted on Telegram. In every mode the model's Markdown is converted: tables become an aligned fixed-width block, `**bold**` and headings become bold, lists use "•", and long replies are split without breaking a block or a formatting. Scheduled-task messages are formatted too and, like replies, fall back to plain text if Telegram rejects them.

### Changed

- The current date and time are now the first instruction of the router and of every team and agent, in Italian
  with the weekday ("Oggi è venerdì 30 ottobre 2026, ore 13:35 (Europe/Rome)…"). Before, agno appended them in
  English at the end of the system prompt, which for the teams comes after members, memories and the session
  summary, so weaker models could miss the date when answering about "today".

## [0.8.0] - 2026-10-30

### Added

- Admins can install and remove skills from Telegram and the CLI chat. `/skill_add <link>` takes an `https://` URL
  (a `.zip` URL is downloaded, any other URL is cloned as a git repository); on Telegram a `.zip` attachment with
  caption `/skill_add` works too, and the CLI chat also accepts a local path. `/skill_remove <name>` removes a
  skill. If the skill is already installed the bot asks before replacing it. The new `ADMIN_USER_IDS` key (comma
  separated Telegram ids, in `.env`) says who is an admin: empty means the commands are off for everyone, and
  `ALLOW_ALL_USERS=true` alone makes nobody an admin. Hosts on local or private networks are refused, git does not
  follow redirects from chat, and every install and removal is logged with user, channel, source and outcome.
- Settings can live in `config/config.yaml`, split into blocks (`memory:`, `web:`, `code:`, …) whose keys have the
  same names as before. Copy `config/config_example.yaml`, which lists every key with its default and a comment, and
  change only what you need. The example sets `voice.stt_url` to `http://stt:8000`, so voice messages are on: leave
  it empty if you do not run the `stt` service. Secrets stay in `.env` and can be referenced as `${NAME}`. An unknown key, a key in the
  wrong block, a wrong value or a key reserved for `.env` stops the startup with a message naming `block.key`.

### Changed

- `./skills` is now mounted read-write in both compose files and the image contains `git`. Existing installs must
  run `sudo chown -R 1000 skills` once on the host; the container user (UID 1000) cannot write to it otherwise,
  and the chat commands answer with that hint. `git clone` in `picobot skills add` now has a 120 s timeout and never
  asks for credentials.
- `.env.example` now lists only the keys that must stay in `.env` (LLM keys and models, Telegram token and ids,
  `ADMIN_USER_IDS`, `API_TOKENS`, `CLI_USER_ID`). Environment variables keep working and win over `config.yaml`, so
  an existing `.env` behaves as before; to move a setting into the YAML file, remove its line from `.env`. The log
  warns when a key is set in both.
- In `compose.yaml` the `stt` service now starts only with the `stt` profile, as in `compose-build.yaml`. If you use
  voice messages, add `COMPOSE_PROFILES=stt` to `.env` (or `--profile stt` to `docker compose`).
- Documentation: the two compose files (`compose.yaml` with prebuilt images, `compose-build.yaml` for local
  builds) are now described everywhere, with the current date and time given to the agents, the cascading web
  search and the ticker hints in the architecture page, and new manual checks for 0.7.x and 0.8.0.

## [0.7.4] - 2026-10-29

### Fixed

- Finance and Analyst no longer guess the Yahoo symbols of market indices. Before, "how is Piazza Affari doing"
  tried `^FTMIE` and `FTSE.MI` (both not found) one after another. Their instructions now list the symbols of the
  main indices (FTSE MIB is `FTSEMIB.MI`), the exchange suffixes for non-US stocks, and tell them to say so when a
  ticker is not found instead of trying others.
- Web searches no longer fail at random with "No results found". Before, each search asked several engines at
  once, Wikipedia and Grokipedia always first and the others in random order, and most of them answer without
  results; whether it worked depended on DuckDuckGo being picked in time. Now Web and Researcher ask one engine at
  a time and move to the next only when the previous one finds nothing: DuckDuckGo, Yahoo, Startpage, Mojeek for
  the web; DuckDuckGo, Bing, Yahoo for news. When none finds anything the agent gets a message instead of an
  error. Brave (always rate limited) and the two encyclopedias are no longer used.

## [0.7.3] - 2026-10-29

### Fixed

- The agents now know today's date and time (in `TIMEZONE`). Before, "today's news" searched around the model's
  training date, and to find out the date the bot asked to run Python code. The router and every team and agent
  get the current date and time in their system prompt (a few tokens per call); Coder and Analyst are told not to
  run code to get them.

## [0.7.2] - 2026-10-29

### Changed

- Web search no longer depends on DuckDuckGo alone: Web and Researcher use DDGS in `auto` mode, which rotates
  between several engines (Bing, Brave, Google, Yahoo, DuckDuckGo…), so a DuckDuckGo block (403/202) no longer
  ends in "No results found.". New `REGION` setting (default `it-it`) for the region of the results.

## [0.7.1] - 2026-10-28

### Added

- Scheduled tasks in plain words: "every weekday at 8am send me AAPL quotes", from Telegram or the CLI, creates
  a real task (same limits as `/schedule`) and the bot answers with its id and next run time. "Which tasks do I
  have?" lists them. A scheduled run cannot create other tasks.
- Request trace: with `TRACE_ENABLED=true` every request writes one JSON line to `data/trace.jsonl` with the
  teams, agents and tools it went through (texts cut to 200 characters), plus a summary line in the log. `/trace`
  on Telegram and the CLI shows the path of your last request. Off by default; `TRACE_MAX_MB` (5) rotates the file.

### Changed

- A task created from the CLI is delivered to Telegram when `CLI_USER_ID` is an allowed Telegram id, so the CLI
  and Telegram share one task list and the result reaches your chat.

## [0.7.0] - 2026-10-25

### Added

- `/riassumi <link> [instructions]` summarizes a web page (articles and blogs) on Telegram, CLI and API
  (`POST /v1/summarize` with a `url` field instead of `file`). Only the main article text is kept, with no menus
  or footer. The page goes through the same summary workflow as documents and is recorded in the session for
  follow-up questions.
- Links to `localhost`, private networks and cloud metadata are refused, also after a redirect. Without a proxy,
  the IP the connection actually reaches is checked too. Behind a proxy (`HTTPS_PROXY`, `HTTP_PROXY`,
  `ALL_PROXY`), the proxy must deny private destinations itself.
- MCP servers: `${NAME}` placeholders in `config/mcp_config.json`, filled from `.env` or the environment, so
  secrets stay out of the JSON. A server with an undefined variable is skipped with a warning that names the
  variable, never the value.
- MCP servers: `headers` for remote servers (for example an API key).
- Manual acceptance checklist in English (`docs/en/manual-qa.md`).

### Changed

- The Italian manual acceptance checklist moved from `docs/manual-qa.md` to `docs/it/manual-qa.md`.
- New dependencies: `trafilatura` (article extraction) and `python-dotenv` (declared explicitly).

### Fixed

- Code sandbox on Windows: generated Node and Python code now gets `SYSTEMROOT`. Without it Node aborted at
  startup and Python could not import `asyncio`.
- The test suite runs on Windows: no more hang in the Word end-to-end test when Node is installed. Tests that
  need POSIX shells or symlinks are skipped there.
- Docker build from a Windows checkout: `.gitattributes` keeps `deps/` and `*.sh` files with LF line endings, so
  `deps/setup.sh` no longer fails with `set: pipefail: invalid option name`.

## [0.6.0] - 2026-10-23

### Added

- Voice messages on Telegram: voice notes and audio files are transcribed, echoed back to the user and handled
  like a written message.
- Optional `stt` service (compose profile `stt`): faster-whisper behind an OpenAI-compatible endpoint, with size
  and duration limits, one transcription at a time, a non-root image and a benchmark script.
- STT client and settings (`STT_URL`, `STT_TIMEOUT_S`, `MAX_VOICE_S`).
- CI/CD pipeline: tests, Docker build check and image publishing to GHCR, also for the `picobot-stt` image.
- Bilingual documentation (English and Italian) in `docs/en` and `docs/it`, and the MIT license.

### Fixed

- `stt`: the audio duration is read from the file header before decoding; dependencies are locked.
- Docker: the final `uv sync` no longer removes the libraries installed from `deps/pip.txt`.

## [0.5.0] - 2026-10-23

### Added

- Router with two teams: SimpleTeam (quotes, searches, scripts) and ComplexTeam (documents, complex tasks), with
  the Writer as the member that produces files.
- Explicit commands `/simple`, `/complex` and `/riassumi`, and the `target` field in the API.
- Uploaded documents go through the router, which decides between a summary and another task.
- Per-user profile and private entity memory (projects, people); `/memory` and `/forget` cover memories,
  profile and entities.
- `save_text_file` tool; documents up to 100,000 characters are summarized in a single call.

### Fixed

- Agno telemetry is off by default.
- Scripts, HTML and JSON files can be delivered to the user.

## [0.4.0] - 2026-10-23

### Added

- Skills: skill registry, skills available to the ComplexTeam, hot reload and the `/skills` command.
- `picobot skills list|add|remove|validate|deps` admin CLI, with safe installation from a folder, zip or git.
- MCP servers shared by the ComplexTeam, with an `enabled` flag per server.
- Word, PowerPoint and Excel files: `run_node`, a cap on code runs per request and unique script names.
- File delivery with checks (`deliver_file`) on Telegram, CLI and API (`GET /v1/files/{id}`, kept for 24 hours).
- Extension points for system, Python and Node dependencies (`deps/`) and a hardened Docker image.

### Fixed

- The `NODE_PATH` check in the Dockerfile really stops the build.
- Skill zip size is checked before extraction.

## [0.3.0] - 2026-10-23

Baseline, rebuilt from the v0.3 archive.

### Added

- Multi-agent assistant on Agno 3 with Telegram, CLI and REST API channels.
- Router on a cheap model with Finance, Web and Coder specialists; ComplexTeam on a strong model.
- Document summaries (PDF, DOCX, TXT, MD, CSV, JSON, LOG) recorded in the session for follow-up questions.
- Long-term memory, cron scheduler, and Python code execution only after human confirmation.
