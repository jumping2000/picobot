<div align="center">

# 🤖 PicoBot

**Multi-agent personal assistant built on Agno 3 — Telegram, CLI and REST API**

🇬🇧 English · 🇮🇹 [Italiano](README_IT.md)

[![Version](https://img.shields.io/badge/version-0.11.2-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Agno](https://img.shields.io/badge/Agno-3.x-FF6B35)](https://github.com/agno-agi/agno)
[![FastAPI](https://img.shields.io/badge/FastAPI-REST%20API-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Telegram](https://img.shields.io/badge/Telegram-bot-26A5E4?logo=telegram&logoColor=white)](https://core.telegram.org/bots)
[![Docker](https://img.shields.io/badge/Docker-compose-2496ED?logo=docker&logoColor=white)](compose.yaml)
[![MCP](https://img.shields.io/badge/MCP-supported-8A2BE2)](https://modelcontextprotocol.io/)
[![LLM](https://img.shields.io/badge/LLM-OpenRouter%20%7C%20OpenAI-412991?logo=openai&logoColor=white)](https://openrouter.ai/)
[![SQLite](https://img.shields.io/badge/storage-SQLite-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![CI/CD](https://github.com/jumping2000/picobot/actions/workflows/release_ci-cd.yml/badge.svg)](https://github.com/jumping2000/picobot/actions/workflows/release_ci-cd.yml)
[![Docker image](https://img.shields.io/badge/image-ghcr.io-2496ED?logo=docker&logoColor=white)](https://github.com/jumping2000/picobot/pkgs/container/picobot)
[![Last commit](https://img.shields.io/github/last-commit/jumping2000/picobot)](https://github.com/jumping2000/picobot/commits/main)
[![Code size](https://img.shields.io/github/languages/code-size/jumping2000/picobot)](https://github.com/jumping2000/picobot)

</div>

---

PicoBot is a self-hosted personal assistant. A cheap **router** model answers simple questions on its own and
delegates the rest to one of three paths: a fast **SimpleTeam** (web search, market quotes, small Python scripts, and
connected MCP services), a powerful **ComplexTeam** (deep research, analysis, Word/PowerPoint/Excel documents via
skills and MCP) or a **document summary workflow**. It remembers a per-user profile, recurring projects and people,
and runs scheduled tasks with cron.

> [!NOTE]
> The agents' prompts are written in Italian, but PicoBot answers in the user's language. A few commands keep their
> Italian name (e.g. `/riassumi` = summarize).

## ✨ Features

| | |
|---|---|
| 🧭 **Cost-aware routing** | Cheap model for routing and simple tasks, strong model only for the ComplexTeam |
| 👥 **Two agent teams** | SimpleTeam (Web, Finance, Coder, Integrations) and ComplexTeam (Researcher, Analyst, Writer, Critic) |
| 📄 **Office documents** | Creates `.docx`, `.pptx`, `.xlsx` files through installable [Agent Skills](docs/en/skills.md) |
| 🔌 **MCP servers** | Any MCP server (stdio or HTTP) with dynamic router catalog, background health check & retry, `/mcp_reload`, and annotation-based confirmations — see [mcp](docs/en/mcp.md) |
| 🎤 **Voice messages** | Telegram voice notes and audio files transcribed locally (faster-whisper on CPU, Italian and English), then executed like typed text — see [voice](docs/en/voice.md) |
| 📚 **Summaries** | Documents (PDF, DOCX, TXT, MD, CSV, JSON, LOG; parallel map-reduce above 100,000 characters) and web pages (`/riassumi <link>`) |
| 🌐 **Up-to-date search** | Agents know today's date and time; web and news search ask one engine at a time (Brave Search API first when `BRAVE_API_KEY` is set, then DuckDuckGo/Keenable/Bing/Yahoo ordered by 24h reliability), and `extract_from_webpage` extracts targeted data from specific pages through a stateless Context Firewall |
| 🧠 **Memory & Auto Dream** | Memories, structured profile (language, time zone, format, tickers) and entities private per user, read-only across team leaders (+ `search_entities`), with nightly sleep-time consolidation on SQLite, anti-wipe guard and `/dream [dry\|status\|undo]` — see [memory](docs/en/memory.md) |
| ⏰ **Scheduler** | Recurring tasks, with cron or in plain words ("every weekday at 8am…"); the result goes back to the channel that created them |
| 🧩 **Skills from chat** | Admins install and remove skills from Telegram or the CLI (`/skill_add <link>`, a `.zip` attachment, `/skill_remove`) |
| ⚙️ **YAML configuration** | Secrets in `.env`, everything else in `config/config.yaml`, split into blocks and checked at startup |
| 🔎 **Request trace** | Optional: `/trace` shows teams, agents, tools, soft errors, `reasoning_tokens` and `SessionSummary` cost for your last request |
| 🛡️ **Human-in-the-loop** | Generated code always runs **after your confirmation**, in a separate, resource-limited process |
| ✉️ **Email channel** | PicoBot has its own [AgentMail](https://agentmail.to) inbox: mail from allowed senders is answered in the same thread, documents in and files out, and it can send mail with `send_email` — see [channels](docs/en/channels.md) |
| 💬 **Three channels** | Telegram (confirm buttons), interactive CLI, REST API with bearer tokens and optional TLS |

## 🏗️ Architecture

```mermaid
flowchart TD
    U([User: Telegram · CLI · API]) --> R{{"Router<br/>cheap model<br/>session, memory, profile (write)"}}
    R -- "chat, general questions<br/>(1 LLM call)" --> U
    R -- summarize_document --> W["DocSummary workflow<br/>extract → map (>100k chars) → reduce"]
    R --> S["SimpleTeam · cheap model<br/>+ MCP (Integrations) · read-only memory"]
    R --> C["ComplexTeam · strong model<br/>skills + MCP · Critic loop"]
    S --> S1[Web] & S2[Finance] & S3[Coder] & S4[Integrations]
    C --> C1[Researcher] & C2[Analyst] & C3[Writer] & C4[Critic]
    SCH[["Scheduler (cron, SQLite)<br/>+ Auto Dream nightly"]] -. same prompts .-> R
```

More details in [docs/en/architecture.md](docs/en/architecture.md).

## 🚀 Quick start

> [!IMPORTANT]
> You need an [OpenRouter](https://openrouter.ai/) (or OpenAI-compatible) API key and at least one channel:
> a Telegram bot token or an API token.

```bash
git clone https://github.com/jumping2000/picobot.git && cd picobot
cp .env.example .env            # set OPENROUTER_API_KEY, TELEGRAM_* and/or API_TOKENS (and ADMIN_USER_IDS)
cp config/config_example.yaml config/config.yaml   # optional: every other setting
mkdir -p data workspace skills && sudo chown -R 1000 data workspace skills
docker compose up -d            # prebuilt images from ghcr.io (linux/amd64, linux/arm64)
```

> [!TIP]
> Two compose files: `compose.yaml` uses the prebuilt images, `compose-build.yaml` builds them locally (needed when
> a skill requires extra libraries): `docker compose -f compose-build.yaml up -d --build`. In both, voice
> transcription (`stt`) starts only with its profile: add `--profile stt`, or `COMPOSE_PROFILES=stt` in `.env`.
> See [getting-started](docs/en/getting-started.md#prebuilt-image-or-local-build).

- **Telegram**: write to your bot, then `/help`.
- **CLI**: `docker compose exec -it picobot python -m picobot cli`
- **API**: `curl localhost:8000/health`; interactive docs at `http://localhost:8000/docs`

```bash
curl -X POST localhost:8000/v1/chat -H "Authorization: Bearer $TOKEN" -H "content-type: application/json" \
     -d '{"message":"create a one-page docx about AAPL quotes", "approve_code": true}'
curl -OJ localhost:8000/v1/files/<id> -H "Authorization: Bearer $TOKEN"
```

Full guide: [docs/en/getting-started.md](docs/en/getting-started.md).

## 🎯 Explicit routing

The router chooses by itself, but you can pick the path:

| Channel | SimpleTeam | ComplexTeam | Summary |
|---|---|---|---|
| Telegram / CLI | `/simple <request>` | `/complex <request>` | `/riassumi [instructions]` or `/riassumi <link>` |
| REST API | `"target": "simple"` | `"target": "complex"` | `POST /v1/summarize` |
| Natural language | "use the SimpleTeam to…" | "use the ComplexTeam to…" | "summarize this document" |

> [!TIP]
> Commands bypass the router, so they cost fewer calls and always take the path you chose. Natural-language
> requests are honored by the router, but with the cheap model this is not 100% guaranteed.

## 💰 Cost profile

Measured with the simulated model used in the tests:

| Request | LLM calls |
|---|---|
| "hello" | 1 cheap call (~2,900 tokens) |
| Quote, web search, script | ~5–6 cheap calls; 2 fewer with `/simple` |
| Office document | ~9, of which ~7 on the strong model |
| Summary of a document up to 100,000 characters | 1 workflow call + 2 router calls; only 1 with `/riassumi` |

## 🔐 Security at a glance

> [!WARNING]
> Generated code has **unrestricted network access** and runs as the bot's user (it can read `data/`). The real
> isolation boundary is the container. MCP tools ask for confirmation when marked destructive or write-capable (`confirm: "auto"`), while unannotated tools are trusted unless you set `"unannotated": "confirm"` — configure only trusted servers.

- Telegram is **fail-closed**: without authorized IDs, the bot does not start.
- API tokens are compared in constant time; the API binds to `127.0.0.1` by default; direct HTTPS is supported.
- Code runs only after confirmation, at most 6 runs per request, with timeout, CPU/RAM/file-size limits and a
  stripped environment (no API keys).
- Delivered files can only come from `workspace/outputs/`; Agno telemetry is **off** by default.
- Skills are installed from chat only by admins (`ADMIN_USER_IDS`, empty = off), only from `https://`, never from
  local networks. `./skills` is writable by the container, including by confirmed generated code.

Details: [docs/en/security.md](docs/en/security.md).

## 📖 Documentation

| Topic | English | Italiano |
|---|---|---|
| Overview | [index](docs/en/index.md) | [indice](docs/it/index.md) |
| Installation & first run | [getting-started](docs/en/getting-started.md) | [per iniziare](docs/it/getting-started.md) |
| Configuration (`.env`, `config.yaml`) | [configuration](docs/en/configuration.md) | [configurazione](docs/it/configuration.md) |
| Architecture | [architecture](docs/en/architecture.md) | [architettura](docs/it/architecture.md) |
| Telegram & CLI | [channels](docs/en/channels.md) | [canali](docs/it/channels.md) |
| REST API | [api](docs/en/api.md) | [api](docs/it/api.md) |
| Skills & dependencies | [skills](docs/en/skills.md) | [skill](docs/it/skills.md) |
| MCP servers | [mcp](docs/en/mcp.md) | [mcp](docs/it/mcp.md) |
| Memory, profile, entities | [memory](docs/en/memory.md) | [memoria](docs/it/memory.md) |
| Voice messages (STT) | [voice](docs/en/voice.md) | [vocali](docs/it/voice.md) |
| Scheduled tasks | [scheduler](docs/en/scheduler.md) | [scheduler](docs/it/scheduler.md) |
| Security | [security](docs/en/security.md) | [sicurezza](docs/it/security.md) |
| Development & tests | [development](docs/en/development.md) | [sviluppo](docs/it/development.md) |
| Troubleshooting | [troubleshooting](docs/en/troubleshooting.md) | [risoluzione problemi](docs/it/troubleshooting.md) |

## 🧪 Tests

```bash
uv run --group dev pytest tests     # fake LLM, no API key needed
```

Manual acceptance checklist: [docs/en/manual-qa.md](docs/en/manual-qa.md). Changelog: [CHANGELOG.md](CHANGELOG.md).
CI runs the suite on Python 3.11–3.13 and publishes the Docker image on every release:
see [development → CI/CD](docs/en/development.md#cicd).

## 🧰 Tech stack

[Agno 3](https://github.com/agno-agi/agno) · [python-telegram-bot 21](https://python-telegram-bot.org/) ·
[FastAPI](https://fastapi.tiangolo.com/) + Uvicorn · [APScheduler 3](https://apscheduler.readthedocs.io/) ·
SQLite · [yfinance](https://github.com/ranaroussi/yfinance) · [DDGS](https://pypi.org/project/ddgs/) · [Brave Search API](https://brave.com/search/api/) ·
[MCP](https://modelcontextprotocol.io/) · pypdf · python-docx · trafilatura · PyYAML · [uv](https://docs.astral.sh/uv/)

## 📜 License

Released under the [MIT License](LICENSE).

> [!NOTE]
> The license covers PicoBot's code only. Skills you install in `skills/` (e.g. the sample `docx`, `pptx`, `xlsx`)
> keep their own licenses and are not part of this repository.
