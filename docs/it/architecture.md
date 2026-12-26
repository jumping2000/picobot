# Architettura

🇮🇹 Italiano · 🇬🇧 [English](../en/architecture.md) · ⬅️ [Indice](index.md)

## Panoramica

```mermaid
flowchart LR
    subgraph Canali
        TG[Telegram]
        CLI[CLI]
        API[API REST]
    end
    subgraph Processo["picobot serve (un solo processo)"]
        SVC[PicoBotService]
        R{{Router}}
        ST[SimpleTeam]
        CT[ComplexTeam]
        WF[Workflow DocSummary]
        SCH[Scheduler]
    end
    DB[(SQLite<br/>data/picobot.db)]
    WS[/workspace/]
    SK[/skills/]
    MCP[[Server MCP]]

    TG & CLI & API --> SVC --> R
    R --> ST & CT & WF
    SCH --> SVC
    R --- DB
    SCH --- DB
    ST & CT --- WS
    ST & CT --- MCP
    CT --- SK
```

I canali non toccano mai Agno direttamente: parlano con `PicoBotService`
([`service.py`](../../src/picobot/service.py)), una facciata async sopra router, workflow dei riassunti e scheduler.

## Agenti e team

```
Router (Team coordinate, modello ECONOMICO; sessione, memorie, profilo ed entita' IN SCRITTURA)
 |- risponde da solo a conversazione e domande generali ...... 1 chiamata LLM
 |- summarize_document -> workflow DocSummary (documento caricato, modello economico)
 |- SimpleTeam (modello economico; memorie, profilo ed entità in sola lettura + `search_entities`)
 |    |- Web           ricerca web e notizie (Brave + DDGS + Keenable, un motore alla volta) + estrazione pagine
 |    |- Finance       yfinance (vede i titoli seguiti)
 |    |- Coder         programmi Python (con conferma), file di testo, consegna file
 |    '- Integrations  servizi MCP collegati (creato quando almeno un server abilitato copre simple o all)
 '- ComplexTeam (modello FORTE per tutti i membri; `share_member_interactions=True`; loop Critic ≤ `team_max_iterations`; skill; MCP su Researcher e Analyst; memorie, profilo ed entità in sola lettura + `search_entities`)
      |- Researcher  ricerca web approfondita e servizi MCP
      |- Analyst     ragiona, analizza, calcola (codice, yfinance, MCP); passa il materiale al Writer
      |- Writer      scrive e produce il risultato finale (testo; Word/PowerPoint/Excel con codice) e lo consegna
      '- Critic      rivede la bozza (opzionale, memory.enable_critic)
```

### Tool per agente

| Agente | Tool |
|---|---|
| Router | `summarize_document`, memoria (`add_memory`…), `update_profile`, `remember_about` |
| Web | `web_search`, `search_news` (Brave + DDGS + Keenable a cascata, vedi sotto), `extract_from_webpage` |
| Finance | yfinance (prezzo, info società, storico, raccomandazioni analisti, news) |
| Coder | `save_python_file`, `run_python`, `save_text_file`, `deliver_file` |
| Integrations | Tool dei server MCP con `scope` `simple` o `all` (protetti da `mcp_guard`) |
| Researcher | `web_search`, `search_news`, `extract_from_webpage`, MCP (`scope` `complex` o `all`), skill |
| Analyst | yfinance, `save_python_file`, `run_python`, `run_node`, `read_document`, MCP (`scope` `complex` o `all`), skill — **niente** `deliver_file` |
| Writer | `save_text_file`, `save_python_file`, `run_python`, `run_node`, `deliver_file`, `read_document`, skill |
| Critic | skill (niente codice né MCP) |

L'Analyst non può consegnare file per scelta: prepara il contenuto, il Writer produce e consegna il risultato.

### Data e ora, ricerca web, ticker

- **Data e ora correnti.** Il router e ogni team e agente ricevono la data e l'ora correnti come prima istruzione,
  in italiano e con il giorno della settimana ("Oggi è venerdì 30 ottobre 2026, ore 13:35 (Europe/Rome)…"), nel fuso
  `scheduler.timezone`, ricalcolate a ogni richiesta (`dated` in [`agents.py`](../../src/picobot/agents.py)). Così "le notizie di oggi" cercano davvero oggi e non
  intorno alla data di addestramento del modello; Coder e Analyst non eseguono codice per sapere che giorno è.
- **Ricerca web a cascata** ([`tools/websearch.py`](../../src/picobot/tools/websearch.py)). Web e Researcher
  interrogano un motore alla volta e passano al successivo solo se quello prima non trova nulla:
  - per il web (`web_search`): **Brave Search API** (endpoint LLM Context `/res/v1/llm/context`, attivo solo con
    `BRAVE_API_KEY`, che restituisce estratti di pagina fino a `web.brave_max_tokens` token e la data di pubblicazione
    da `sources`), poi DuckDuckGo, Keenable (`KeenableTools` di Agno), Yahoo, Startpage, Mojeek;
  - per le notizie (`search_news`): **Brave News API** (`/res/v1/news/search`, attivo solo con `BRAVE_API_KEY`), poi
    DuckDuckGo, Bing, Yahoo.
  Se nessuno trova nulla l'agente riceve un messaggio, non un errore. La regione dei risultati è `web.region` (usata
  dai motori DDGS e tradotta nei codici ISO `country`/`search_lang` di Brave, con conversione di `uk-en` in `GB` e
  `wt-wt` in `ALL`).
  L'ordine sopra è solo quello di partenza: prima di ogni ricerca i motori si riordinano per tasso di successo nelle
  ultime 24 ore (separatamente per categoria `text` e `news`), così un motore in errore o fuori quota scende in fondo
  invece di rallentare ogni domanda; se il piano Brave non include News (`HTTP 400 OPTION_NOT_IN_PLAN`), Brave scende
  in coda solo per `news` e resta primo su `web_search`. Una risposta `200 OK` di Brave con zero match per una query
  specifica ripiega comunque sul motore successivo, ma non penalizza Brave nelle statistiche. Un motore senza tentativi
  nella finestra vale `1.0`, quindi dopo 24 ore uno caduto viene riprovato. I tentativi restano 7 giorni nella tabella
  `picobot_search_log` di `picobot.db`; per vedere chi risponde:
  `SELECT category, engine, COUNT(*), AVG(ok) FROM picobot_search_log GROUP BY category, engine`.
- **Estrazione profonda di pagine web (`extract_from_webpage`)** ([`tools/web_extractor.py`](../../src/picobot/tools/web_extractor.py)).
  Disponibile su `Web` e `Researcher`, scarica una pagina specifica con fetch a due livelli: **Livello 1** (default)
  via `curl_cffi` con TLS impersonation di Chrome, redirect hop-by-hop validati contro la rete locale/privata
  (riusa [`web.py`](../../src/picobot/web.py)), pinning DNS anti-rebinding (`CURLOPT_RESOLVE` + `PRIMARY_IP`),
  tetto streaming di 5 MB e allowlist `Content-Type` testuali; **Livello 2** (opzionale, spento se
  `web.js_renderer_url` è vuoto) verso un renderer HTTP esterno (`crawl4ai` `POST /crawl` o `generic`), invocato
  con `render_js=True` o automaticamente su HTTP `403`/`429`/`503`, gusci SPA vuoti o pagine challenge. Prima
  della conversione `markdownify`, la pipeline estrae `<title>`, `<meta description>` e `application/ld+json`,
  risolve i link relativi in URL assoluti per eventuale drill-down multi-pagina e conserva gli attributi `alt`
  significativi delle immagini. L'estrazione avviene in un sub-agent Agno stateless (`WebExtractor`, senza tool né
  memoria, su `LLM_EXTRACTOR_MODEL_ID` o `LLM_MODEL_ID`) con delimitatori `<pagina>` (`DATO NON FIDATO`): una
  singola chiamata sotto `web.web_extract_chunk_chars` (60.000), oppure map-reduce parallelo (max 4) fino a
  `web.web_extract_max_chars` (240.000). `RunCtx` mantiene cache per URL, tetto fetch per richiesta
  (`web.web_extract_max_fetches`, default 6) e registra token/durata in `/trace`. `/riassumi <url>` resta
  deterministico su `trafilatura`.
- **Ticker Yahoo.** Finance e Analyst hanno nelle istruzioni i simboli dei principali indici (FTSE MIB =
  `FTSEMIB.MI`, S&P 500 = `^GSPC`, DAX = `^GDAXI`…), i suffissi di borsa (`.MI`, `.DE`, `.PA`, `.L`, `.AS`) e la
  regola di non provare simboli a caso quando uno non viene trovato.

### Regole di instradamento

Il prompt del router ([`prompts.py`](../../src/picobot/prompts.py)) sceglie sempre la strada **più economica**:

| Richiesta | Strada |
|---|---|
| Conversazione, spiegazioni, domande generali | Risponde il router |
| Quotazioni, dati di mercato, ricerche web, piccoli programmi Python, file di testo semplici | SimpleTeam |
| Consultazioni e azioni rapide sui servizi MCP collegati (domotica, knowledge base, documentazione) | SimpleTeam (`Integrations`) |
| Documenti Word/PowerPoint/Excel/PDF, compiti coperti da una skill, ricerca + analisi + report in più passi (anche usando MCP) | ComplexTeam |
| Documento caricato senza istruzioni o con richiesta di riassunto | `summarize_document` |
| Documento caricato con un'altra richiesta (es. "fammi una presentazione da questo PDF") | ComplexTeam (`read_document`) |
| Scelta esplicita dell'utente ("usa il ComplexTeam…") | La strada richiesta |

I comandi espliciti (`/simple`, `/complex`, `/riassumi`, `target` dell'API) saltano del tutto il router. Lo scambio
viene poi aggiunto alla sessione del router **senza chiamate LLM**, così le domande successive hanno il contesto.

## Workflow DocSummary

```mermaid
flowchart LR
    A[Upload] --> B["extract_text<br/>(pypdf / python-docx / testo)"]
    B --> C{"> DOC_CHUNK_CHARS?"}
    C -- no --> E[Summarizer: 1 chiamata]
    C -- sì --> D["ChunkSummarizer ×N<br/>in parallelo, max 4"] --> E
    E --> F[Riassunto + registrato in sessione]
```

L'estrazione del testo è deterministica (nessun LLM). I PDF scansionati senza livello di testo vengono rifiutati
(l'OCR non è incluso).

## Ciclo di una richiesta

1. Il canale costruisce un `RunCtx` ([`context.py`](../../src/picobot/context.py)): utente, canale, callback di
   conferma, eventuale documento caricato. Viaggia in un `ContextVar`, così i tool lo leggono senza dipendere da Agno.
2. `PicoBotService.ask()` aggiorna le skill e sincronizza sul posto eventuali cambi di stato dei server MCP (`apply_mcp`), poi esegue il router o il team richiesto.
3. I tool di codice (`run_python`, `run_node`, `run_skill_script`) passano da un unico cancello (`allow_code`, approvazione una volta per richiesta in `RunCtx.code_approval`, `CODE_MAX_RUNS`); i tool MCP passano da `mcp_guard`, che chiede conferma una volta per tool per richiesta (`RunCtx.mcp_approvals`) quando il tool è annotato come distruttivo o di scrittura; `deliver_file` aggiunge i file validati a `RunCtx.outputs`.
4. Il canale invia il testo e i file consegnati (Telegram: documenti; CLI: percorsi; API: id di download).

## Dati

| Percorso | Contenuto |
|---|---|
| `data/picobot.db` | Sessioni e run di Agno, memorie, profilo, entità, tabella `picobot_schedules` |
| `data/telegram_state.pkl` | Persistenza di python-telegram-bot (id di sessione delle chat) |
| `data/inbox/` | Documenti caricati, **cancellati** subito dopo l'elaborazione |
| `data/outbox/<hash(utente)>/<id>/` | Copie per l'API dei file consegnati, eliminate dopo `OUTBOX_TTL_H` |
| `workspace/scripts/` | Script salvati e file temporanei `_run-*.py/js` (cancellati dopo l'esecuzione) |
| `workspace/outputs/` | L'unica cartella da cui si possono consegnare file. Sull'host: `./workspace/outputs/`; nel container: `/app/workspace/outputs/` (stessa cartella, bind mount) |

## Mappa dei sorgenti

| Modulo | Ruolo |
|---|---|
| `__main__.py` | Punto d'ingresso (`picobot serve`, `cli`, `skills`) e controlli all'avvio |
| `config.py` | Impostazioni: `.env`, ambiente e `config/config.yaml` a blocchi, con i controlli dello YAML |
| `runner.py` | Avvia canali, server API e scheduler; arresto ordinato |
| `service.py` | Facciata: `ask`, `summarize`, `memory_report`, `forget` |
| `team.py` | Costruzione del router |
| `agents.py` | SimpleTeam, ComplexTeam e i loro membri |
| `prompts.py` | Tutte le istruzioni degli agenti (solo testo) |
| `storage.py` | DB SQLite, memory manager, LearningMachine (profilo + entità), contesto read-only e `search_entities` |
| `dream.py` | Motore Auto Dream (consolidamento notturno su SQLite, snapshot lossless, guardia anti-wipe e undo) |
| `skills.py`, `skills_cli.py` | Registro delle skill con ricarica a caldo; CLI di amministrazione e installazione (anche da chat) |
| `mcp_registry.py`, `mcp_loader.py` | Registro e supervisore MCP (connect, health check, retry con backoff, `/mcp_reload`); wrapper legacy |
| `scheduler.py` | Task cron (APScheduler + SQLite) |
| `documents.py`, `workflows/doc_summary.py` | Estrazione del testo e workflow dei riassunti |
| `web.py` | Download di pagine e file con i controlli anti rete locale (`/riassumi <link>`, `/skill_add`) |
| `trace.py`, `stt.py` | Traccia delle richieste (`/trace`); client del servizio di trascrizione |
| `tools/sandbox.py`, `tools/mcp_guard.py`, `tools/files.py`, `tools/documents.py` | Esecuzione codice, conferma e controllo guasti MCP, consegna file, tool sui documenti |
| `tools/websearch.py`, `tools/web_extractor.py`, `tools/schedule.py` | Ricerca web a cascata ordinata per affidabilità; estrazione profonda pagine web con Context Firewall; task programmati chiesti a parole |
| `channels/telegram.py`, `cli.py`, `api.py`, `common.py` | Canali e funzioni condivise |
