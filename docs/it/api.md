# API REST

🇮🇹 Italiano · 🇬🇧 [English](../en/api.md) · ⬅️ [Indice](index.md)

Applicazione FastAPI ([`channels/api.py`](../../src/picobot/channels/api.py)). Documentazione OpenAPI interattiva:
`http://localhost:8000/docs`.

## Autenticazione

Tutti gli endpoint tranne `/health` richiedono:

```
Authorization: Bearer <token>
```

I token si configurano in `API_TOKENS` come coppie `token:user_id`. Lo `user_id` seleziona memoria, profilo,
schedule e file: usa il tuo id Telegram per condividerli con Telegram. Token mancante o non valido → `401`.

> [!WARNING]
> Senza TLS il token viaggia in chiaro. Se esponi l'API (`API_BIND=0.0.0.0`), imposta `API_SSL_CERTFILE` e
> `API_SSL_KEYFILE`, oppure mettila dietro un reverse proxy HTTPS.

## Endpoint

| Metodo | Percorso | Descrizione |
|---|---|---|
| `GET` | `/health` | `{"status": "ok", "version": "0.11.2", "mcp": {"configured": 2, "connected": 2}}` — senza autenticazione |
| `GET` | `/v1/mcp` | Stato dettagliato dei server MCP (senza URL o segreti) |
| `POST` | `/v1/chat` | Invia un messaggio |
| `GET` | `/v1/files/{id}` | Scarica un file consegnato (24 h) |
| `POST` | `/v1/summarize` | Riassume un documento caricato o una pagina web (form) |
| `GET` | `/v1/memory` | Memorie, profilo, entità e conteggio archiviate |
| `DELETE` | `/v1/memory?confirm=true` | Cancella memorie, profilo, entità e storico Dream |
| `GET` | `/v1/dream` | Stato Auto Dream, turni in attesa e ultimo diff |
| `POST` | `/v1/dream` | Esegue consolidamento (`{"dry_run": true}` per anteprima; `429` in cooldown) |
| `POST` | `/v1/dream/undo` | Ripristina l'ultimo snapshot pre-Dream (`404` se assente) |
| `GET` | `/v1/schedules` | Elenco dei task |
| `POST` | `/v1/schedules` | Crea un task |
| `DELETE` | `/v1/schedules/{id}` | Elimina un task |

### `POST /v1/chat`

Richiesta:

| Campo | Tipo | Default | Note |
|---|---|---|---|
| `message` | stringa | — | 1-8.000 caratteri |
| `session_id` | stringa | casuale | `[A-Za-z0-9_-]`, max 80. Riusalo per continuare una conversazione |
| `approve_code` | bool | `false` | Pre-approva l'esecuzione di codice e le azioni MCP che richiedono conferma per **questa richiesta** |
| `target` | `auto` \| `simple` \| `complex` | `auto` | `auto` = decide il router |

Risposta:

```json
{
  "answer": "Ecco il tuo documento...",
  "session_id": "a1b2c3d4",
  "files": [{"id": "3f2c...e9", "name": "relazione.docx", "size": 18234}]
}
```

> [!IMPORTANT]
> L'API non ha una conferma interattiva. Senza `"approve_code": true` gli agenti non possono eseguire codice (quindi
> non possono generare file Office) né invocare tool MCP che richiedono conferma. Con il flag attivo, in quella
> richiesta sono approvate fino a `CODE_MAX_RUNS` esecuzioni di codice e le azioni MCP soggette a conferma.

Le richieste con lo stesso `session_id` vengono serializzate.

### `GET /v1/files/{id}`

Restituisce il file come allegato. Un file di un altro utente, un file scaduto e un id non valido danno tutti lo
stesso `404`. I file vengono eliminati dopo `OUTBOX_TTL_H` (24 h).

### `POST /v1/summarize`

Form (multipart con `file`, oppure normale con `url`):

| Campo | Obbligatorio | Note |
|---|---|---|
| `file` | uno tra `file` e `url` | PDF, DOCX, TXT, MD, CSV, JSON, LOG; max `MAX_UPLOAD_MB` |
| `url` | uno tra `file` e `url` | Pagina web `http`/`https` (articoli, blog); rete privata rifiutata |
| `instruction` | no | es. "in 5 punti" (max 1.000 caratteri) |
| `session_id` | no | Usa il valore restituito in `/v1/chat` per le domande successive |

Risposta: `{"summary": "...", "session_id": "..."}`. Sempre diretto (senza router). Una pagina non
scaricabile o senza articolo leggibile dà `422` con il motivo.

### `GET /v1/mcp`

Restituisce il riepilogo numerico e lo stato di ciascun server MCP configurato (senza mai esporre URL, comandi,
header o variabili d'ambiente):

```json
{
  "mcp": {"configured": 2, "connected": 2},
  "servers": [
    {
      "name": "home-assistant",
      "status": "connected",
      "scope": "all",
      "tools": ["ha_get_overview", "ha_search", "ha_call_write_tool"],
      "tools_count": 3,
      "confirm_tools": ["ha_call_write_tool"],
      "description": "Domotica di casa",
      "schema_chars": 18420,
      "instructions_chars": 2000,
      "last_error": "",
      "down_since": null,
      "next_retry_at": null
    }
  ]
}
```

### `GET /v1/memory`

```json
{
  "memories": ["Lavora nella finanza"],
  "profile": {"lingua": "italiano", "titoli_seguiti": "AAPL, ENI.MI"},
  "entities": [{"name": "Harbor", "type": "progetto", "description": "Progetto con Sara"}]
}
```

Campi del profilo: `name`, `preferred_name`, `lingua`, `fuso_orario`, `formato_risposta`, `titoli_seguiti`.
Vengono restituiti solo quelli valorizzati.

### Schedule

```bash
# crea
curl -X POST localhost:8000/v1/schedules -H "Authorization: Bearer $TOKEN" -H "content-type: application/json" \
     -d '{"cron": "0 8 * * 1-5", "prompt": "quotazioni AAPL e MSFT"}'
# -> 201 {"id": 3}
# crea un task che può eseguire codice (vedi sotto)
curl -X POST localhost:8000/v1/schedules -H "Authorization: Bearer $TOKEN" -H "content-type: application/json"      -d '{"cron": "0 8 * * 1", "prompt": "report vendite in xlsx", "approve_code": true}'
curl localhost:8000/v1/schedules -H "Authorization: Bearer $TOKEN"
curl -X DELETE localhost:8000/v1/schedules/3 -H "Authorization: Bearer $TOKEN"   # -> 204
```

Corpo di `POST /v1/schedules`: `cron` e `prompt` (obbligatori), `approve_code` (bool, default `false`). Con
`"approve_code": true` il task può eseguire codice a **ogni** esecuzione, senza nessuno che confermi: lo approvi una
volta sola, alla creazione. L'approvazione resta salvata con il task (`approve_code` in `GET /v1/schedules`; `1` =
può eseguire codice) e si revoca eliminando e ricreando il task. `code.allow_code: false` blocca comunque
l'esecuzione.

Ogni voce di `GET /v1/schedules` contiene `id`, `cron`, `prompt`, `approve_code`, `created_at`, `last_run` e
`last_result`: i task creati dall'API non vengono notificati, i risultati si leggono qui.

## Codici di errore

| Codice | Quando |
|---|---|
| `400` | `DELETE /v1/memory` senza `?confirm=true` |
| `401` | Token mancante o non valido |
| `404` | File, schedule o snapshot Dream non trovato (o non tuo) |
| `409` | `POST /v1/dream` con Auto Dream disabilitato |
| `429` | `POST /v1/dream` durante il cooldown (`dream.dream_cooldown_s`) |
| `413` | Upload oltre `MAX_UPLOAD_MB` |
| `415` | Formato del documento non supportato |
| `422` | Errore di validazione, cron non valido, intervallo troppo breve, limite di schedule, documento illeggibile |
| `500` | Errore interno durante `/v1/chat` |

## Esempi

```bash
TOKEN=...
# chat, decide il router
curl -X POST localhost:8000/v1/chat -H "Authorization: Bearer $TOKEN" -H "content-type: application/json" \
     -d '{"message": "Qual è il cambio EUR/USD?"}'
# ComplexTeam diretto, con codice approvato
curl -X POST localhost:8000/v1/chat -H "Authorization: Bearer $TOKEN" -H "content-type: application/json" \
     -d '{"message": "PowerPoint di 3 slide su PicoBot", "target": "complex", "approve_code": true}'
# download
curl -OJ localhost:8000/v1/files/<id> -H "Authorization: Bearer $TOKEN"
# riassunto
curl -X POST localhost:8000/v1/summarize -H "Authorization: Bearer $TOKEN" \
     -F file=@relazione.pdf -F instruction="in 5 punti"
curl -X POST localhost:8000/v1/summarize -H "Authorization: Bearer $TOKEN" \
     -F url=https://microservices.io/post/architecture/2026/09/29/architecting-with-llms.html -F instruction="in 5 punti"
```
