# Architecture

🇬🇧 English · 🇮🇹 [Italiano](../it/architecture.md) · ⬅️ [Index](index.md)

## Overview

```mermaid
flowchart LR
    subgraph Channels
        TG[Telegram]
        CLI[CLI]
        API[REST API]
    end
    subgraph Process["picobot serve (one process)"]
        SVC[PicoBotService]
        R{{Router}}
        ST[SimpleTeam]
        CT[ComplexTeam]
        WF[DocSummary workflow]
        SCH[Scheduler]
    end
    DB[(SQLite<br/>data/picobot.db)]
    WS[/workspace/]
    SK[/skills/]
    MCP[[MCP servers]]

    TG & CLI & API --> SVC --> R
    R --> ST & CT & WF
    SCH --> SVC
    R --- DB
    SCH --- DB
    ST & CT --- WS
    ST & CT --- MCP
    CT --- SK
```

The channels never touch Agno directly: they talk to `PicoBotService`
([`service.py`](../../src/picobot/service.py)), a thin async facade over the router, the summary workflow and the
scheduler.

## Agents and teams

```
Router (coordinate team, CHEAP model; session, memories, profile and entities in WRITE mode)
 |- answers chat and general questions by itself ................ 1 LLM call
 |- summarize_document -> DocSummary workflow (uploaded document, cheap model)
 |- SimpleTeam (cheap model; memories, profile and entities read-only + `search_entities`)
 |    |- Web           web and news search (Brave + DDGS + Keenable, one engine at a time) + page extraction
 |    |- Finance       yfinance (sees the tickers you follow)
 |    |- Coder         Python programs (with confirmation), text files, file delivery
 |    '- Integrations  connected MCP services (created when at least one enabled server targets simple or all)
 '- ComplexTeam (STRONG model for every member; `share_member_interactions=True`; Critic loop ≤ `team_max_iterations`; skills; MCP on Researcher and Analyst; memories, profile and entities read-only + `search_entities`)
      |- Researcher  in-depth web research and MCP services
      |- Analyst     reasons, analyses, computes (code, yfinance, MCP); hands material to the Writer
      |- Writer      writes and produces the final result (text; Word/PowerPoint/Excel with code) and delivers it
      '- Critic      reviews the draft (optional, memory.enable_critic)
```

### Tools per agent

| Agent | Tools |
|---|---|
| Router | `summarize_document`, memory (`add_memory`…), `update_profile`, `remember_about` |
| Web | `web_search`, `search_news` (Brave + DDGS + Keenable in cascade, see below), `extract_from_webpage` |
| Finance | yfinance (price, company info, history, analyst recommendations, news) |
| Coder | `save_python_file`, `run_python`, `save_text_file`, `deliver_file` |
| Integrations | Tools of MCP servers with `scope` `simple` or `all` (guarded by `mcp_guard`) |
| Researcher | `web_search`, `search_news`, `extract_from_webpage`, MCP (`scope` `complex` or `all`), skills |
| Analyst | yfinance, `save_python_file`, `run_python`, `run_node`, `read_document`, MCP (`scope` `complex` or `all`), skills — **no** `deliver_file` |
| Writer | `save_text_file`, `save_python_file`, `run_python`, `run_node`, `deliver_file`, `read_document`, skills |
| Critic | skills (no code, no MCP) |

The Analyst cannot deliver files on purpose: it prepares the content, the Writer produces and delivers the result.

### Date and time, web search, tickers

- **Current date and time.** The router and every team and agent get the current date and time as their first
  instruction, in Italian with the weekday ("Oggi è venerdì 30 ottobre 2026, ore 13:35 (Europe/Rome)…"), in the
  `scheduler.timezone` time zone, recomputed on every request (`dated` in [`agents.py`](../../src/picobot/agents.py)). So "today's news" really searches today,
  not around the model's training date; Coder and Analyst do not run code to find out the date.
- **Cascading web search** ([`tools/websearch.py`](../../src/picobot/tools/websearch.py)). Web and Researcher ask
  one engine at a time and move to the next only when the previous one finds nothing:
  - for the web (`web_search`): **Brave Search API** (LLM Context endpoint `/res/v1/llm/context`, active only when
    `BRAVE_API_KEY` is set, returning page excerpts up to `web.brave_max_tokens` tokens plus publication dates from
    `sources`), then DuckDuckGo, Keenable (Agno `KeenableTools`), Yahoo, Startpage, Mojeek;
  - for news (`search_news`): **Brave News API** (`/res/v1/news/search`, active only when `BRAVE_API_KEY` is set),
    then DuckDuckGo, Bing, Yahoo.
  When none finds anything the agent gets a message, not an error. The region of the results is `web.region` (passed
  to DDGS engines and mapped to Brave's ISO `country`/`search_lang` codes, converting `uk-en` to `GB` and `wt-wt` to
  `ALL`).
  That order is only the starting one: before each search the engines are re-sorted by their success rate over the
  last 24 hours (tracked separately for `text` and `news`), so an engine that errors or hits quota limits drops to the
  end instead of slowing down every query; if a Brave plan does not include News (`HTTP 400 OPTION_NOT_IN_PLAN`), Brave
  drops to the back for `news` only while staying first for `web_search`. An HTTP `200 OK` from Brave with zero matches
  on a narrow query still falls through to the next engine without penalizing Brave's score. An engine with no attempts
  in the window counts as `1.0`, so after 24 hours a fallen engine is tried again. Attempts are kept for 7 days in the
  `picobot_search_log` table of `picobot.db`; to see who answers:
  `SELECT category, engine, COUNT(*), AVG(ok) FROM picobot_search_log GROUP BY category, engine`.
- **Deep web page extraction (`extract_from_webpage`)** ([`tools/web_extractor.py`](../../src/picobot/tools/web_extractor.py)).
  Available on `Web` and `Researcher`, it fetches a target page using a 2-tier strategy: **Level 1** (default)
  via `curl_cffi` with Chrome TLS impersonation, hop-by-hop redirects validated against local/private networks
  (reusing [`web.py`](../../src/picobot/web.py)), anti-DNS-rebinding pinning (`CURLOPT_RESOLVE` + `PRIMARY_IP`),
  a 5 MB streaming cap, and a textual `Content-Type` allowlist; **Level 2** (optional, disabled when
  `web.js_renderer_url` is empty) calling an external HTTP renderer (`crawl4ai` `POST /crawl` or `generic`),
  triggered with `render_js=True` or automatically on HTTP `403`/`429`/`503`, empty SPA shells, and anti-bot
  challenges. Before `markdownify` conversion, the pipeline extracts `<title>`, `<meta description>`, and
  `application/ld+json`, resolves relative links to absolute URLs for multi-page drill-down, and preserves
  meaningful image `alt` labels. Extraction runs inside a stateless Agno sub-agent (`WebExtractor`, no tools or
  memory, using `LLM_EXTRACTOR_MODEL_ID` or `LLM_MODEL_ID`) with `<pagina>` untrusted-data delimiters: one call
  below `web.web_extract_chunk_chars` (60,000), or parallel map-reduce (concurrency 4) up to
  `web.web_extract_max_chars` (240,000). `RunCtx` keeps a per-request URL cache, fetch cap
  (`web.web_extract_max_fetches`, default 6), and records token/duration stats in `/trace`. `/riassumi <url>`
  remains deterministic on `trafilatura`.
- **Yahoo tickers.** Finance and Analyst have in their instructions the symbols of the main indices (FTSE MIB =
  `FTSEMIB.MI`, S&P 500 = `^GSPC`, DAX = `^GDAXI`…), the exchange suffixes (`.MI`, `.DE`, `.PA`, `.L`, `.AS`) and
  the rule not to try symbols at random when one is not found.

### Routing rules

The router prompt ([`prompts.py`](../../src/picobot/prompts.py)) always picks the **cheapest** path:

| Request | Path |
|---|---|
| Chat, explanations, general questions | Router answers directly |
| Quotes, market data, web search, small Python programs, simple text files | SimpleTeam |
| Quick queries and actions on connected MCP services (smart home, personal wiki, docs) | SimpleTeam (`Integrations`) |
| Word/PowerPoint/Excel/PDF documents, tasks covered by a skill, multi-step research + analysis + report (including via MCP) | ComplexTeam |
| Uploaded document with no instruction or a summary request | `summarize_document` |
| Uploaded document with another request (e.g. "make a presentation from this PDF") | ComplexTeam (`read_document`) |
| Explicit user choice ("use the ComplexTeam…") | The requested path |

Explicit commands (`/simple`, `/complex`, `/riassumi`, API `target`) skip the router entirely. The exchange is then
appended to the router session **without LLM calls**, so follow-up questions keep the context.

## DocSummary workflow

```mermaid
flowchart LR
    A[Upload] --> B["extract_text<br/>(pypdf / python-docx / text)"]
    B --> C{"> DOC_CHUNK_CHARS?"}
    C -- no --> E[Summarizer: 1 call]
    C -- yes --> D["ChunkSummarizer ×N<br/>parallel, max 4"] --> E
    E --> F[Summary + recorded in session]
```

Text extraction is deterministic (no LLM). Scanned PDFs without a text layer are rejected (OCR is not included).

## Request lifecycle

1. The channel builds a `RunCtx` ([`context.py`](../../src/picobot/context.py)): user, channel, confirmation
   callback, optional uploaded document. It travels in a `ContextVar`, so tools read it without depending on Agno.
2. `PicoBotService.ask()` refreshes skills and applies in-place any MCP server status changes (`apply_mcp`), then runs the router or the requested team.
3. Code tools (`run_python`, `run_node`, `run_skill_script`) go through one gate (`allow_code`, once-per-request approval in `RunCtx.code_approval`, `CODE_MAX_RUNS`); MCP tools go through `mcp_guard`, which asks once per tool per request (`RunCtx.mcp_approvals`) when a tool is annotated as destructive or write-capable; `deliver_file` adds validated files to `RunCtx.outputs`.
4. The channel sends the text and the delivered files (Telegram: documents; CLI: paths; API: download IDs).

## Data layout

| Path | Contents |
|---|---|
| `data/picobot.db` | Agno sessions and runs, memories, profile, entities, `picobot_schedules` table |
| `data/telegram_state.pkl` | python-telegram-bot persistence (chat session IDs) |
| `data/inbox/` | Uploaded documents, **deleted** right after processing |
| `data/outbox/<hash(user)>/<id>/` | API copies of delivered files, purged after `OUTBOX_TTL_H` |
| `workspace/scripts/` | Saved scripts and temporary `_run-*.py/js` files (deleted after the run) |
| `workspace/outputs/` | The only folder from which files can be delivered. On the host: `./workspace/outputs/`; in the container: `/app/workspace/outputs/` (same folder, bind mount) |

## Source map

| Module | Role |
|---|---|
| `__main__.py` | Entry point (`picobot serve`, `cli`, `skills`) and startup checks |
| `config.py` | Settings: `.env`, environment and block-based `config/config.yaml`, with the YAML checks |
| `runner.py` | Starts channels, API server and scheduler; graceful shutdown |
| `service.py` | Facade: `ask`, `summarize`, `memory_report`, `forget` |
| `team.py` | Router construction |
| `agents.py` | SimpleTeam, ComplexTeam and their members |
| `prompts.py` | All agent instructions (text only) |
| `storage.py` | SQLite DB, memory manager, LearningMachine (profile + entities), read-only leader context and `search_entities` |
| `dream.py` | Auto Dream engine (nightly SQLite consolidation, lossless snapshot, anti-wipe guard and undo) |
| `skills.py`, `skills_cli.py` | Skill registry with hot reload; admin CLI and installation (also from chat) |
| `mcp_registry.py`, `mcp_loader.py` | MCP registry and supervisor (connect, health check, backoff retry, `/mcp_reload`); legacy wrapper |
| `scheduler.py` | Cron tasks (APScheduler + SQLite) |
| `documents.py`, `workflows/doc_summary.py` | Text extraction and summary workflow |
| `web.py` | Page and file downloads with the local-network checks (`/riassumi <link>`, `/skill_add`) |
| `trace.py`, `stt.py` | Request trace (`/trace`); transcription service client |
| `tools/sandbox.py`, `tools/mcp_guard.py`, `tools/files.py`, `tools/documents.py` | Code execution, MCP confirmation & failure tracking, file delivery, document tools |
| `tools/websearch.py`, `tools/web_extractor.py`, `tools/schedule.py` | Cascading web search ordered by reliability; deep web extraction with Context Firewall; scheduled tasks requested in plain words |
| `channels/telegram.py`, `cli.py`, `api.py`, `common.py` | Channels and shared helpers |
