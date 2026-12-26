# Memory, profile and entities

🇬🇧 English · 🇮🇹 [Italiano](../it/memory.md) · ⬅️ [Index](index.md)

PicoBot keeps three kinds of long-term knowledge, all **private per user** and stored in `data/picobot.db`.

| Kind | What | Example | Switch |
|---|---|---|---|
| **Memories** | Durable facts about you | "I'm a portfolio manager" | `ENABLE_MEMORY` |
| **Profile** | Structured preferences | "answer in bullet points", "I follow AAPL and ENI" | `ENABLE_LEARNING` |
| **Entities** | Recurring projects and people | "I work on project Harbor with Sara" | `ENABLE_LEARNING` |

## Profile fields

| Field | Meaning | Example |
|---|---|---|
| `name`, `preferred_name` | Name and how to address you | `Marco` |
| `lingua` | Preferred answer language | `English` |
| `fuso_orario` | IANA time zone | `Europe/Rome` |
| `formato_risposta` | Preferred answer format | `short, bullet points` |
| `titoli_seguiti` | Followed tickers, comma-separated | `AAPL, ENI.MI` |

Just say it in conversation: "I follow AAPL and ENI", "always answer in bullet points". Later, "quotes of my
stocks" uses the saved tickers.

## Who reads and writes

- **At runtime only the router writes** (agentic mode: it saves when you state something, without extra LLM calls).
- `SimpleTeam` and `ComplexTeam` leaders read all three layers **read-only** (memories, profile and entities) and
  have a read-only `search_entities` tool for non-expanded or archived entities; `Finance` and `Integrations` read
  profile and entities read-only.
- Teams called directly (`/simple`, `/complex`) do not update memory during the request, but facts surfaced in those
  turns are picked up by **Auto Dream** (see below).

## Auto Dream (nightly consolidation)

Inspired by Claude Code's Auto Dream, [`dream.py`](../../src/picobot/dream.py) runs sleep-time consolidation
100% on `data/picobot.db`, isolated per `user_id` and **with no external tools** (no network, code, MCP or email):

1. **Gates and lock:** on the nightly cron (`dream.dream_cron`, default `30 3 * * *`) it runs only when the user has
   no active request and all three gates pass (`dream.dream_min_hours`, `dream.dream_min_runs`, `dream.dream_idle_min`).
2. **Orientation and snapshot:** reads `agno_memories`, `PicoProfile` and `EntityMemory` (active and archived) and
   writes a lossless JSON snapshot in `picobot_dream_runs` before applying changes (keeping the newest
   `dream.dream_history_keep` snapshots per user).
3. **Signal gathering:** reads only completed top-level turns in `agno_runs` past the watermark (including `/simple`,
   `/complex`, `/riassumi` and email; excluding `sched-*` runs), stripping raw tool payloads; above
   `dream.dream_chunk_chars` it summarizes chronological chunks in parallel (map-reduce).
4. **Consolidation and guardrails:** a stateless agent on `LLM_DREAM_MODEL_ID` (fallback `LLM_STRONG_MODEL_ID` →
   `LLM_MODEL_ID`) outputs a Pydantic-validated JSON plan: deduplicates memories while keeping atomic facts within
   `dream.dream_max_memories`, resolves conflicts (*recency wins*), anchors relative dates to `YYYY-MM-DD`, updates
   profile and entities (`aliases`, `facts`, `events`, `relationships`) and archives completed projects (`archived_at`).
   An anti-wipe guard aborts automatically if the plan returns `0` memories when `≥ 4` exist.

The watermark advances in `picobot_dream_state` without ever deleting `agno_runs`. When `dream.dream_notify: true`,
a Telegram summary is sent after nightly cycles that apply changes.

## Viewing, consolidating and deleting

| Channel | View | Dream (run / status / rollback) | Delete everything |
|---|---|---|---|
| Telegram | `/memory` | `/dream [dry\|status\|undo]` | `/forget` + confirm button |
| CLI | `/memory` | `/dream [dry\|status\|undo]` | `/forget` + `y` |
| API | `GET /v1/memory` | `GET /v1/dream`, `POST /v1/dream`, `POST /v1/dream/undo` | `DELETE /v1/memory?confirm=true` |

`/dream` and `/dream dry` (preview without DB writes) share a per-user cooldown (`dream.dream_cooldown_s`, default
`300` s); `status` and `undo` are instant with zero LLM cost.

`/forget` deletes memories, profile, entities, and Dream state/snapshots for **your** user only. It does not delete
conversation sessions or scheduled tasks; use `/new` for a fresh conversation and `/unschedule` for tasks.

## Sharing across channels

Memory is keyed by user ID:

| Channel | User ID |
|---|---|
| Telegram | Your numeric Telegram ID |
| CLI | `CLI_USER_ID` |
| API | The `user_id` paired with the token in `API_TOKENS` |

Use the same value (your Telegram ID) everywhere to have one profile.

## Cost

Profile and entity tools add about 1,100 tokens to every router call. Set `ENABLE_LEARNING=false` to save them, or
`ENABLE_MEMORY=false` to disable memories. `ENABLE_SESSION_SUMMARIES=true` adds session summaries at the price of
one extra LLM call per run.
