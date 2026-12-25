# PicoBot v0.11 — manual acceptance checklist

🇬🇧 English · 🇮🇹 [Italiano](../it/manual-qa.md) · ⬅️ [Index](index.md)

Prerequisites: `.env` with a real LLM key, `TELEGRAM_BOT_TOKEN`, your id in `TELEGRAM_ALLOWED_USER_IDS`, `API_TOKENS`;
skills `docx`, `pptx`, `xlsx` installed in `./skills`; `docker compose up -d` (or `docker compose -f compose-build.yaml up -d --build`) completed without errors.

PicoBot's own messages are in Italian: the expected texts below are quoted as the bot writes them, with a
translation in brackets.

| # | Test | Expected | Result |
|---|---|---|---|
| 1 | Telegram: "make a one-page Word document about the history of Siena" | the ComplexTeam uses the docx skill; the buttons with the Node code arrive; after "Conferma" (Confirm) a `*.docx` arrives that opens in Word | |
| 2 | Telegram: "create a 3-slide PowerPoint presentation about PicoBot" | like 1, an openable `*.pptx` file | |
| 3 | Telegram: "create an Excel file with 12 months and a total column with a formula" | an openable `*.xlsx` file; the reply warns that formulas are calculated when the file is opened | |
| 4 | Host: `uv run picobot skills add <folder or zip of a new skill>`, then `/skills` on Telegram; then `uv run picobot skills remove <name>` and `/skills` again | the skill appears and disappears without restarting the container; a relevant request uses it | |
| 5 | Enable a real server in `config/mcp_config.json` (e.g. Home Assistant or filesystem), run `/mcp_reload` (admin), then `/mcp` and ask a matching question | `/mcp` shows `✅ <name> — N tool`; the request routes to `Integrations` (SimpleTeam) or `Researcher`/`Analyst` (ComplexTeam) and uses the tool | |
| 6 | A request that produces long code (e.g. an 8-slide pptx report) | the `codice.js` attachment arrives first, then the buttons; "Annulla" (Cancel) -> no file created | |
| 7 | Host: `uv run picobot skills add skill.zip` with a valid zip; then with a zip containing `../x` | the first one installs; the second is refused, with nothing left in `skills/` | |
| 8 | API: `POST /v1/chat` with `approve_code: true` asking for a docx; then `GET /v1/files/<id>` with the right token and with another token | download works; with the other token, 404 | |
| 9 | New library for a skill: add a line to `deps/pip.txt` (or `uv run picobot skills deps --write`), `docker compose -f compose-build.yaml up -d --build` | the build completes; the package can be imported by the Analyst's code | |
| 10 | Telegram: "I follow AAPL and ENI", then "quotes of my stocks" | quotes for AAPL and ENI without repeating them; `/memory` shows the profile | |
| 11 | `/simple quote MSFT` and `/complex write a report on X` | they answer without going through the router; a follow-up question has their context | |
| 12 | Send a PDF without a caption; then the same one with the caption "/riassumi in 3 points" | both are summarized; the second without going through the router | |
| 13 | Reply with `/riassumi short` to a PDF sent earlier | a short summary | |
| 14 | Send a PDF with the caption "make a PowerPoint presentation from this PDF" | the ComplexTeam reads the document; the Writer produces the `.pptx` after confirmation | |
| 15 | "I'm working on the Harbor project with Sara", then `/forget` and confirm, then `/memory` | after /forget, no memories, profile or entities | |

**Voice messages (v0.6)** — prerequisites: `voice.stt_url: http://stt:8000` in `config/config.yaml`, `COMPOSE_PROFILES=stt` in `.env` and `docker compose up -d`, `stt` healthy (model downloaded).

| # | Test | Expected | Result |
|---|---|---|---|
| 16 | Voice message in Italian "quotazione di AAPL" | echo "🎤 quotazione di AAPL", then the same reply as for the written sentence | |
| 17 | Voice message in English "what is the weather in London" | correct echo, language `en` (in the `stt` log), reply in English | |
| 18 | Silent voice message (a few seconds of silence) | "Non ho capito il vocale, puoi ripeterlo o scriverlo?" (I didn't understand the voice message, can you repeat or write it?); no reply from the router | |
| 19 | `docker compose stop stt`, then a voice message, then a written message | "Trascrizione non disponibile al momento…" (Transcription not available right now); the written message gets a reply | |
| 20 | mp3 file with the caption "summarize" | echo of the transcription, then a summary of the content | |
| 21 | `docker compose --profile stt run --rm stt python bench.py /models/<it>.ogg /models/<en>.ogg` | a table with times and RTF for `base`/`small` × beam 1/5; write down here the chosen `STT_MODEL` and `STT_BEAM_SIZE` | |

**Web pages**

| # | Test | Expected | Result |
|---|---|---|---|
| 22 | Telegram: `/riassumi https://microservices.io/post/architecture/2026/09/29/architecting-with-llms.html in 5 points`; then a question about the summary | a 5-point summary of the article, without menus; the follow-up question has its context | |
| 23 | `/riassumi http://192.168.1.1/` and `/riassumi <link to an existing online PDF>` | "Indirizzo non consentito (rete locale o privata)." (Address not allowed: local or private network) and "Il link non è una pagina HTML..." (The link is not an HTML page) | |
| 24 | CLI and API: `/riassumi <link>` and `POST /v1/summarize -F url=<link>` | a summary as on Telegram | |

**Dates, web search and tickers (v0.7.3–0.7.4)**

| # | Test | Expected | Result |
|---|---|---|---|
| 25 | Telegram: "what day is it today?" | correct date and time in the `scheduler.timezone` time zone, without offering to run code | |
| 26 | Telegram: "today's news about Piazza Affari" | search uses today's date, not a past one; one engine at a time, in order of reliability (Brave first when `BRAVE_API_KEY` is set and the plan includes News, otherwise DuckDuckGo on a fresh database); `SELECT category, engine, COUNT(*), AVG(ok) FROM picobot_search_log GROUP BY category, engine` on `picobot.db` lists the attempts | |
| 27 | Telegram: "how is the FTSE MIB doing?" | quote from `FTSEMIB.MI` at the first attempt; no yfinance 404 on made-up symbols in the log | |

**Tasks in plain words and trace (v0.7.1)**

| # | Test | Expected | Result |
|---|---|---|---|
| 28 | Telegram: "every weekday at 8am send me the AAPL quote", then "which tasks do I have?" | the bot answers with id and next run; the list shows it; `/unschedule <id>` deletes it | |
| 29 | `trace.trace_enabled: true` in `config/config.yaml`, `docker compose restart`, one request, then `/trace` | `/trace` shows teams, agents and tools of the last request; one line in `data/trace.jsonl` | |

**Skills from chat (v0.8)** — prerequisites: `sudo chown -R 1000 skills` on the host, `ADMIN_USER_IDS=<your id>` in `.env`, `docker compose up -d`.

| # | Test | Expected | Result |
|---|---|---|---|
| 30 | As admin: `/skill_add https://github.com/<org>/<repo-with-one-skill>.git`, then `/skills` | reply with name, description and any dependencies; `/skills` lists it without a restart | |
| 31 | As admin: a `.zip` attachment with caption `/skill_add` of a skill already installed, then "Annulla" (cancel) | Conferma/Annulla question; with "Annulla" the old skill stays | |
| 32 | `/skill_add https://192.168.1.10/x.zip` and `/skill_add http://example.org/x.zip` | "Indirizzo non consentito…" (address not allowed) and "Solo link https://" (https links only); nothing changes in `skills/` | |
| 33 | `/skill_remove <name>`, then `/skills` | "Rimossa: <name>" (removed); it no longer appears | |
| 34 | From an authorized user who is not an admin: `/skill_add <link>` and `/skill_remove <name>` | "Solo un amministratore può installare o rimuovere skill." (admins only); no download | |
| 35 | `/complex` with a request that uses the skill installed in step 30 | the ComplexTeam uses it | |
| 36 | `docker compose logs picobot` | `skill_add` / `skill_remove` lines with user, channel, source (no credentials or query) and outcome | |

**Configuration in `config/config.yaml` (v0.8)**

| # | Test | Expected | Result |
|---|---|---|---|
| 37 | Without `config/config.yaml`: `docker compose up -d` | everything as before | |
| 38 | `cp config/config_example.yaml config/config.yaml`, `docker compose restart` | no "prevale su" (overrides) warning in the log (unless the same keys are in `.env`); same behaviour, except voice messages on (`voice.stt_url`) | |
| 39 | `memory.history_runs: 10` and `web.region: us-en`, `docker compose restart`; then the same key in `.env` too | values active; with the key also in `.env` the log shows "… (ambiente/.env) prevale su memory.history_runs …" | |
| 40 | `histroy_runs: 10` in the `memory` block, `docker compose restart` | the container does not start; `docker compose logs` shows `Configurazione non valida: config/config.yaml: memory.histroy_runs: chiave sconosciuta` | |

**Email channel (AgentMail)** — prerequisites: `AGENTMAIL_API_KEY` and `EMAIL_ALLOWED_SENDERS=<your address>:<your Telegram id>` in `.env`, `email.inbox_id: <AgentMail inbox>` in `config/config.yaml`, then `docker compose restart`. Tests 42 to 44 require waiting at least `email.poll_interval_s` seconds.

| # | Test | Expected | Result |
|---|---|---|---|
| 41 | Telegram: "manda a <your address> un docx con una pagina sulla storia di Siena" (in Italian, as the bot is) | after you confirm the code, the email arrives with the `*.docx` attached | |
| 42 | Reply to that email with "aggiungi un paragrafo sul Palio" | reply in the same thread, with the context of the previous email | |
| 43 | From an address not in `EMAIL_ALLOWED_SENDERS`: email the inbox | no reply | |
| 44 | Email from your address with a PDF attached and the text "riassumilo" | reply with the PDF summary | |
| 45 | Telegram: `/schedule 0 8 * * 1 \| report \| codice`; then `/schedules`; then "elimina lo schedule N" | approval button; after approval `/schedules` shows `[codice]` next to the task; the task is deleted | |
| 46 | `code.allow_code: false`, `docker compose restart`, Telegram: "fammi un docx con ..." | no code runs: "Esecuzione di codice disattivata dalla configurazione (code.allow_code: false)." (code execution disabled by configuration) | |

**Code confirmation and skill scripts** — prerequisites: the `docx` skill installed, `code.allow_code: true`.

| # | Test | Expected | Result |
|---|---|---|---|
| 47 | Telegram: `/complex fammi un docx di due pagine su Siena` | **one** confirmation, with the first code and the note "La conferma vale per tutte le esecuzioni di questa richiesta"; the following executions run without asking; the file arrives | |
| 48 | Same request, press **Annulla** | no execution in that request (the reply says the code was refused); the next message asks again | |
| 49 | Skill `demo` with `scripts/hello.py` printing `sys.argv`; `/complex usa la skill demo e lancia il suo script con argomento X` | confirmation showing `[skill demo] hello.py X` and the script source; the reply contains `X` | |
| 50 | `docker compose logs picobot` after 47-49 | `Codice: utente=… canale=telegram tipo=… esecuzione N/6 exit=…` lines (`tipo=skill:demo/hello.py` for 49) and `Conferma annullata dall'utente` (or `Conferma scaduta senza risposta`) and `Codice rifiutato: … motivo=rifiutato dall'utente` for 48; a retry within the same request logs `motivo=gia' rifiutato in questa richiesta`; no code in the log | |
| 51 | `code.allow_code: false`, `docker compose restart`, repeat 49 | the script does not run: "Esecuzione di codice disattivata dalla configurazione (code.allow_code: false)." | |
| 52 | Telegram (admin): `/selftest` | the confirmation button arrives; press Confirm: the report shows ✅ for `outputs/`, Python and confirmation plus execution (42), and the file `selftest.txt` arrives | |
| 53 | Telegram: `/simple esegui un programma che calcola 6x7`, press **Annulla** | the reply ends with `⚠️ Codice non eseguito: conferma negata o scaduta.`; the log has `Click conferma: ... esito=no` | |
| 54 | Same request, press nothing for 300 s (or set `confirm_timeout_s: 15`) | `⏱ Nessuna risposta entro N s: nessun codice eseguito` arrives; the reply ends with the `⚠️` notice | |
| 55 | Ask for a document (`/complex fammi un report docx su <company>`) and the model does not deliver the file | the reply ends with `⚠️ Nessun file è stato consegnato in questa richiesta.` | |

**MCP servers, confirmations and reload (v0.10)** — prerequisites: `ADMIN_USER_IDS=<your id>` in `.env`, at least one MCP server configured in `config/mcp_config.json`.

| # | Test | Expected | Result |
|---|---|---|---|
| 56 | Telegram (admin): `/mcp`; from a non-admin user: `/mcp` | the admin sees the `✅`/`❌`/`⏸` list with no URLs or secrets; the non-admin gets "Solo un amministratore può consultare o ricaricare i server MCP." | |
| 57 | Read-only question on an MCP service (e.g. "what's the living-room temperature?" or a wiki search) | the router delegates to `SimpleTeam` → `Integrations`, which answers using the MCP tool without asking for confirmation | |
| 58 | Write/destructive MCP action (annotated `destructiveHint: true` or `readOnlyHint: false`), press **Annulla** and then repeat pressing **Conferma** | the `🔌 <server> vuole eseguire ...` button arrives; with **Annulla** the tool does not run and `⚠️ Azione MCP non eseguita: conferma negata o scaduta.` is appended; with **Conferma** the action runs | |
| 59 | Stop a remote MCP server, wait ~1 minute, run `/mcp`; start it again, wait or run `/mcp_reload` | `/mcp` flips to `❌` with downtime and next retry, then returns to `✅` without restarting PicoBot | |

**Deep web extraction (`extract_from_webpage`, v0.11)** — prerequisites: `trace.trace_enabled: true` in `config/config.yaml`.

| # | Test | Expected | Result |
|---|---|---|---|
| 60 | Ask PicoBot to extract a specific section (including links) from a real e-commerce/listing page, then run `/trace` | compact answer containing only the requested data with absolute links; `/trace` lists `extract_from_webpage` and the `WebExtractor` sub-agent with tokens and duration | |
| 61 | Ask PicoBot to extract data from `http://127.0.0.1:8000/health` | immediate SSRF block (`ERRORE_FETCH ... non consentito`) without reading the local endpoint | |
