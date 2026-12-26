# Memoria, profilo ed entità

🇮🇹 Italiano · 🇬🇧 [English](../en/memory.md) · ⬅️ [Indice](index.md)

PicoBot conserva tre tipi di conoscenza a lungo termine, tutti **privati per utente** e salvati in `data/picobot.db`.

| Tipo | Cosa | Esempio | Interruttore |
|---|---|---|---|
| **Memorie** | Fatti duraturi su di te | "sono un gestore di portafoglio" | `ENABLE_MEMORY` |
| **Profilo** | Preferenze strutturate | "rispondimi a punti", "seguo AAPL e ENI" | `ENABLE_LEARNING` |
| **Entità** | Progetti e persone ricorrenti | "lavoro al progetto Harbor con Sara" | `ENABLE_LEARNING` |

## Campi del profilo

| Campo | Significato | Esempio |
|---|---|---|
| `name`, `preferred_name` | Nome e come chiamarti | `Marco` |
| `lingua` | Lingua preferita per le risposte | `italiano` |
| `fuso_orario` | Fuso orario IANA | `Europe/Rome` |
| `formato_risposta` | Formato preferito delle risposte | `breve a punti` |
| `titoli_seguiti` | Ticker seguiti, separati da virgola | `AAPL, ENI.MI` |

Basta dirlo in conversazione: "seguo AAPL e ENI", "rispondimi sempre a punti". Poi "quotazione dei miei titoli"
usa i titoli salvati.

## Chi legge e chi scrive

- **In tempo reale scrive solo il router** (modalità agentic: salva quando dichiari qualcosa, senza chiamate LLM in più).
- I leader di `SimpleTeam` e `ComplexTeam` leggono **in sola lettura** tutti e tre gli strati (memorie, profilo ed
  entità) e dispongono del tool read-only `search_entities` per consultare entità non espanse o archiviate; l'agente
  `Finance` e `Integrations` leggono profilo ed entità in sola lettura.
- I team richiamati direttamente (`/simple`, `/complex`) non aggiornano la memoria durante la richiesta, ma i fatti
  emersi nei loro turni vengono recuperati dal ciclo **Auto Dream** (vedi sotto).

## Auto Dream (consolidamento notturno)

Ispirato ad Auto Dream di Claude Code, il motore [`dream.py`](../../src/picobot/dream.py) esegue un consolidamento
*sleep-time* 100% su `data/picobot.db`, isolato per singolo `user_id` e **privo di tool esterni** (nessuna rete, codice,
MCP o invio email):

1. **Gate e lock:** sul cron notturno (`dream.dream_cron`, default `30 3 * * *`) parte solo se l'utente non ha
   richieste attive e sono soddisfatti tutti e tre i gate (`dream.dream_min_hours`, `dream.dream_min_runs`,
   `dream.dream_idle_min`).
2. **Orientamento e snapshot:** legge `agno_memories`, `PicoProfile` ed `EntityMemory` (attive e archiviate) e
   salva uno snapshot JSON lossless in `picobot_dream_runs` prima di applicare modifiche (mantiene gli ultimi
   `dream.dream_history_keep` snapshot per utente).
3. **Signal gathering:** legge i soli turni top-level completati in `agno_runs` dopo il watermark (inclusi `/simple`,
   `/complex`, `/riassumi` ed email; esclusi gli schedule `sched-*`), senza payload grezzi dei tool; oltre
   `dream.dream_chunk_chars` condensa le finestre temporali in parallelo (map-reduce).
4. **Consolidamento e guardrail:** un agente stateless su `LLM_DREAM_MODEL_ID` (fallback `LLM_STRONG_MODEL_ID` →
   `LLM_MODEL_ID`) restituisce un piano JSON validato con Pydantic: deduplica memorie mantenendole atomiche entro
   `dream.dream_max_memories`, risolve conflitti (*recency wins*), ancora date relative in `YYYY-MM-DD`, aggiorna
   profilo ed entità (`aliases`, `facts`, `events`, `relationships`) e archivia progetti conclusi (`archived_at`).
   Una guardia anti-svuotamento blocca automaticamente il piano se propone `0` memorie a fronte di `≥ 4` esistenti.

Il watermark avanza in `picobot_dream_state` senza mai cancellare `agno_runs`. Con `dream.dream_notify: true`
viene inviato un riepilogo Telegram al termine dei cicli notturni con modifiche.

## Visualizzare, consolidare e cancellare

| Canale | Visualizza | Dream (consolidamento / stato / rollback) | Cancella tutto |
|---|---|---|---|
| Telegram | `/memory` | `/dream [dry\|status\|undo]` | `/forget` + bottone di conferma |
| CLI | `/memory` | `/dream [dry\|status\|undo]` | `/forget` + `y` |
| API | `GET /v1/memory` | `GET /v1/dream`, `POST /v1/dream`, `POST /v1/dream/undo` | `DELETE /v1/memory?confirm=true` |

`/dream` e `/dream dry` (anteprima senza modifiche al DB) condividono un cooldown per utente (`dream.dream_cooldown_s`,
default `300` s); `status` e `undo` sono immediati e a costo zero LLM.

`/forget` cancella memorie, profilo, entità e anche lo stato/snapshot Dream solo del **tuo** utente. Non cancella le
sessioni di conversazione né i task programmati: usa `/new` per una conversazione nuova e `/unschedule` per i task.

## Condivisione tra canali

La memoria è legata all'id utente:

| Canale | Id utente |
|---|---|
| Telegram | Il tuo id numerico Telegram |
| CLI | `CLI_USER_ID` |
| API | Lo `user_id` associato al token in `API_TOKENS` |

Usa lo stesso valore (il tuo id Telegram) ovunque per avere un unico profilo.

## Costi

I tool di profilo ed entità aggiungono circa 1.100 token a ogni chiamata del router. Imposta
`ENABLE_LEARNING=false` per risparmiarli, o `ENABLE_MEMORY=false` per disattivare le memorie.
`ENABLE_SESSION_SUMMARIES=true` aggiunge i riassunti di sessione al prezzo di una chiamata LLM in più per run.
