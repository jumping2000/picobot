# Troubleshooting

🇬🇧 English · 🇮🇹 [Italiano](../it/troubleshooting.md) · ⬅️ [Index](index.md)

Log messages and errors are in Italian; the original text is quoted so you can search the logs
(`docker compose logs picobot`).

## Startup

| Message | Cause | Fix |
|---|---|---|
| `OPENROUTER_API_KEY (o OPENAI_API_KEY) non configurata.` | No LLM key | Set it in `.env` |
| `TELEGRAM_ALLOWED_USER_IDS vuoto: nessuno sarebbe autorizzato...` | Telegram enabled with no authorized users | Add your ID, or start with `--no-telegram` |
| `Nessun canale attivo: configura TELEGRAM_BOT_TOKEN, API_TOKENS e/o AGENTMAIL_API_KEY + email.inbox_id.` | None of Telegram, API and email configured | Configure at least one |
| `API_TOKENS non configurato: API disattivata.` (warning) | API without tokens | Set `API_TOKENS` or ignore |
| `API esposta senza TLS...` (warning) | API on a non-local address without certificates | Set `API_SSL_CERTFILE`/`API_SSL_KEYFILE` |
| `Configurazione non valida: config/config.yaml: <block>.<key>: ...` | Unknown key or key in the wrong block, invalid value, undefined `${NAME}`, key reserved for `.env`, repeated key, non-UTF-8 file | Fix the key it names (compare with `config/config_example.yaml`), then `docker compose restart` |
| `<KEY> (ambiente/.env) prevale su <block>.<key> (config/config.yaml)` (warning) | The same setting is both in `.env` and in the YAML: `.env` wins | Remove the line from `.env`, then `docker compose up -d` (`restart` does not re-read `.env`) |
| `ADMIN_USER_IDS non valido: ...` | `ADMIN_USER_IDS` is not a comma-separated list of numeric ids | Fix it in `.env`, then `docker compose up -d` |
| The `stt` container does not start, or stays `Exited (0)` | The `stt` profile is not active, or the container was created by the other compose file | `COMPOSE_PROFILES=stt` in `.env` (or `--profile stt`), then `docker compose up -d`; with `compose-build.yaml` always add `-f compose-build.yaml` |
| `PermissionError` on `/app/data` or `/app/workspace` | Host folders not writable by UID 1000 | `sudo chown -R 1000 data workspace` |
| `Non posso scrivere nella cartella delle skill...` (from `/skill_add` or `/skill_remove`) | `./skills` not writable by UID 1000, or the mount is still `:ro` in the compose file | `sudo chown -R 1000 skills`; if the compose file still has `:ro`, remove it and run `docker compose up -d` again |

## Telegram

| Symptom | Fix |
|---|---|
| The bot does not answer | Check `Accesso negato: user_id=...` in the logs and add that ID to `TELEGRAM_ALLOWED_USER_IDS` |
| "Richiesta scaduta o non tua." on a button | The confirmation expired (`CONFIRM_TIMEOUT_S`) or was requested by another user |
| The button does not arrive, or the code is "refused" although you pressed Confirm | Run `/selftest` (admins). In the log: `Conferma richiesta` = button sent; `Click conferma` = click received; `Click conferma ignorato ... token sconosciuto o scaduto` = the click came after the timeout; no `Click` line = Telegram did not deliver it. If the model never calls `run_python`, there is no button: check the tools in `/trace` |
| "Formato non supportato" | Only PDF, DOCX, TXT, MD, CSV, JSON, LOG are accepted |
| "File troppo grande" | Raise `MAX_UPLOAD_MB` |
| "Nessun testo estraibile (PDF scansionato? serve OCR)." | Scanned PDF without a text layer: OCR is not included |
| "PDF protetto da password." | Remove the password first |

## Code and files

| Symptom | Cause / fix |
|---|---|
| "Esecuzione NON consentita in questo contesto..." | No confirmation possible: scheduled task, or API without `"approve_code": true` |
| "limite raggiunto (6 esecuzioni approvate per richiesta)" | Raise `CODE_MAX_RUNS` or simplify the request |
| "Timeout: esecuzione interrotta dopo 30s." | Raise `CODE_TIMEOUT_S` |
| Node script aborts while creating a `.pptx` | Raise `CODE_NODE_MEM_MB` (≥ 1024; default 1536) |
| `Cannot find module 'docx'` / `pptxgenjs` | Package missing from `deps/npm.txt`: `uv run picobot skills deps --write`, then rebuild |
| "Rifiutato: il file deve stare dentro outputs/" | Agents must write deliverables in `workspace/outputs/` |
| "Rifiutato: estensione non ammessa" | Add the extension to `OUTPUT_EXTENSIONS` |
| Excel formulas show no values | Expected without LibreOffice: they are computed when the file is opened in Excel |
| API `404` on `/v1/files/{id}` | Wrong token/user, or the file is older than `OUTBOX_TTL_H` |

## Skills and MCP

| Symptom | Fix |
|---|---|
| `Skill '<name>' ignorata: ...` | Run `uv run picobot skills validate`; folder name must equal `name` in `SKILL.md` |
| A new skill is not seen | It is reloaded at the next request; check that it is in `./skills` on the host |
| `skill '<name>' gia' installata: usa --force` | Add `--force` to replace it |
| `Solo un amministratore può installare o rimuovere skill.` | Put your id in `ADMIN_USER_IDS` (`.env`) and apply with `docker compose up -d` (a plain `restart` does not re-read `.env`); with the key empty the commands are off |
| `il repository risponde con un redirect...` | From chat, git does not follow HTTP redirects: use the repository's current URL (for example `github.com` without `www.`, or ending in `.git` on GitLab) |
| `MCP: server '<name>' non disponibile, salto` | Check command or URL (URLs must start with `http://` or `https://`); inspect state with `/mcp` and reload after fixing with `/mcp_reload` (the supervisor also retries automatically with backoff) |
| `MCP: server '<name>' config non valida, salto: picobot.<field>: ...` | Unknown key or invalid value inside that server's `picobot` block: fix the named field in `config/mcp_config.json` and run `/mcp_reload` |
| `MCP: server '<name>' saltato per collisione sui tool ...` | Two servers sharing an agent scope expose the same tool name (e.g. `search`): set `"tool_prefix": "<prefix>"` or `exclude_tools` in one server's `picobot` block, then `/mcp_reload` |
| `MCP: config non valida` | Invalid JSON syntax in `config/mcp_config.json` |
| `⚠️ Azione MCP non eseguita: ...` | Confirmation was denied or timed out, or the request came from a channel that cannot approve confirmable MCP actions (email, schedules, or API without `"approve_code": true`) |
| `text brave: HTTP 401/403/429` | Invalid `BRAVE_API_KEY` or exhausted Brave quota: search automatically falls back to DuckDuckGo and places Brave at the end of the queue for 24 hours |
| `news brave: HTTP 400 (OPTION_NOT_IN_PLAN)` | Your Brave plan includes LLM Context but not the News endpoint: news queries fall back to DuckDuckGo/Bing/Yahoo while Brave stays first for `web_search` |

## Scheduler

| Message | Fix |
|---|---|
| `Cron non valido (...)` | Use 5 fields: `min hour day month weekday` |
| `Intervallo minimo 30 minuti (controllo costi).` | Space runs out more, or lower `SCHEDULE_MIN_INTERVAL_MIN` |
| `Massimo 10 schedule per utente.` | Delete tasks or raise `MAX_SCHEDULES_PER_USER` |
| Task never runs | Tasks run only in `picobot serve`; check that the process is up and `TIMEZONE` is right |

## Following the path of a request

With `trace.trace_enabled: true` in `config/config.yaml` (then `docker compose restart`), every request leaves a JSON line in `data/trace.jsonl`, and
`/trace` shows your last one:

```text
2026-10-26T08:00 telegram | 4.2s | 1830 token | completed
Richiesta: write a Word document on the history of Siena
PicoBot (0.9s, 410 tok)
  - delegate_task_to_member({"member_id": "complexteam", ...}) -> File created and delivered.
  ComplexTeam (3.1s, 980 tok)
    - list_skills({"query": "word"}) -> - docx: Create and edit Word documents...
    Writer (2.0s, 440 tok)
      - run_node({"code": "const docx = require('docx')..."}) -> exit=0
      - deliver_file({"path": "outputs/siena.docx"}) -> Consegnato: siena.docx (8123 byte).
File: siena.docx
```

It shows which team the router chose, which agents worked and where a chain of tools stops (for example
`exit=1 ... Cannot find module 'docx'`). The summary of each request (`Richiesta: ...`) always goes to the process
log, even with the trace off (see [Logs](#logs)).
To follow them live: `tail -f data/trace.jsonl`.

> [!NOTE]
> The file holds request and tool texts, cut to 200 characters. It stays in `data/` and above `TRACE_MAX_MB`
> (5 MB) it becomes `trace.jsonl.1`, overwriting the previous one.

## Logs

The process log (`docker compose logs picobot`) is set with the `logging` block of `config/config.yaml`
(`log_level`, `log_format`) or with `LOG_LEVEL` / `LOG_FORMAT`. Every line written during a request carries the
request id, the channel and the user:

```text
2026-11-15 08:15:40,199 INFO    picobot.tools.sandbox [d21f4fdb telegram/220808358] Codice: ... esecuzione 1/6 exit=0 durata=0.4s
2026-11-15 08:15:52,031 INFO    picobot.service [d21f4fdb telegram/220808358] Richiesta: target=auto esito=completed durata=12.3s token=5120 file=1 percorso=PicoBot > ComplexTeam > Writer tool=[delegate_task_to_member, run_node, deliver_file]
```

Outside a request (startup, email polling) the three fields are `-`.

| Level | What it holds |
|---|---|
| `DEBUG` | Every successful tool call (name, parameter names, duration), the tail of the output of failed code |
| `INFO` | Startup, outcome of every request, code executions and refusals, cancelled or expired confirmations, schedules, email |
| `WARNING` | Recoverable problems: failed tool, request in error, MCP server unavailable, mailbox not readable |
| `ERROR` | Lost features and unhandled exceptions (with traceback) |

Best practices:

- **Development**: `log_level: DEBUG`, `log_format: text`.
- **Production**: `log_level: INFO`, `log_format: json`. `compose.yaml` rotates the Docker logs (5 files of 10 MB).
  To group one request: `docker compose logs --no-log-prefix picobot | jq -c 'select(.req=="d21f4fdb")'`.
- `WARNING` only if the logs are too many: you lose the request outcomes.
- `DEBUG` in production only to diagnose, then back to `INFO`.
- Secrets, code, tool arguments and message text never go to the logs. `httpx`, `httpcore`, `openai` and
  `apscheduler` stay at `WARNING` or above even in `DEBUG`: the first two carry the Telegram token in URLs,
  `openai` writes the prompts.

To change level or format: edit `config/config.yaml` and `docker compose restart` (or `.env` and
`docker compose up -d`).

## Resetting

```bash
docker compose down
rm data/picobot.db data/telegram_state.pkl   # WARNING: deletes sessions, memories, profiles and schedules
docker compose up -d
```
