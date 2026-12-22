# Server MCP

🇮🇹 Italiano · 🇬🇧 [English](../en/mcp.md) · ⬅️ [Indice](index.md)

PicoBot collega qualsiasi server [Model Context Protocol](https://modelcontextprotocol.io/) (locale via `stdio` o remoto
via HTTP) dichiarato in `config/mcp_config.json` (montato in sola lettura su `/app/config`).
Senza il file, o senza server abilitati, il bot parte normalmente senza aggiungere agenti né istruzioni extra ai prompt.

Per iniziare copia il file di esempio (un server `filesystem` limitato a `/app/workspace`):

```bash
cp config/mcp_config_example.json config/mcp_config.json
```

`config/mcp_config.json` è ignorato da git perché contiene l'elenco dei tuoi servizi.

## Come gli agenti usano gli MCP

```mermaid
flowchart TD
    J["config/mcp_config.json"] --> R["McpRegistry + supervisore<br/>connect · ping · retry · reload"]
    R -- "catalogo (nome + descrizione)" --> RT{{"Router PicoBot<br/>modello economico"}}
    R -- "scope: simple | all" --> I["Integrations<br/>(SimpleTeam · modello economico)"]
    R -- "scope: complex | all" --> CA["Researcher + Analyst<br/>(ComplexTeam · modello forte)"]
    I & CA --> G["mcp_guard<br/>conferma da annotazioni MCP"]
    G -- "azioni distruttive / scrittura" --> U([Conferma utente: Telegram · CLI · API approve_code])
```

- **Catalogo dinamico nel router.** Per ogni server attualmente connesso, il router e i leader dei team ricevono nel
  prompt il nome e una descrizione breve del servizio. Quando chiedi qualcosa che riguarda un servizio collegato
  (domotica, wiki personale, documentazione di librerie, serie storiche), il router sa di dover delegare invece di
  rispondere a memoria. Se un server cade o non ce n'è nessuno, sparisce dal catalogo.
- **Integrations (`SimpleTeam`, modello economico).** È l'agente dedicato alle consultazioni e alle azioni rapide sui
  server MCP ("che temperatura c'è in salotto?", "accendi la luce della cucina", "cerca X nella mia wiki"). Viene
  creato solo se almeno un server abilitato ha `scope` `simple` o `all`.
- **Researcher e Analyst (`ComplexTeam`, modello forte).** Ricevono i server con `scope` `complex` o `all`, così
  possono interrogare i tuoi servizi durante ricerche multi-step, analisi e preparazione di documenti Office.
  **Writer** e **Critic** non ricevono mai tool MCP: il Writer formatta e consegna il materiale raccolto dal team,
  risparmiando migliaia di token di schemi JSON a ogni passaggio.
- **Istruzioni del server.** Molti server MCP inviano all'handshake una guida d'uso (`instructions`, per esempio quali
  tool chiamare prima). PicoBot la legge alla connessione e la inietta nel contesto degli agenti che montano quel
  server, troncandola a `picobot.max_instructions_chars` caratteri.

## Formato di `config/mcp_config.json`

Il file segue il formato di Claude Desktop e VS Code (`mcpServers`), con in più il flag opzionale `enabled`, l'alias
`type` e il blocco opzionale `picobot` per le impostazioni specifiche di PicoBot:

```json
{
  "mcpServers": {
    "home-assistant": {
      "type": "streamableHttp",
      "url": "${HA_MCP_URL}",
      "timeout_seconds": 30,
      "picobot": {
        "description": "Domotica di casa: luci, sensori, clima e automazioni",
        "scope": "all",
        "confirm": "auto",
        "exclude_tools": ["ha_manage_backup"],
        "max_instructions_chars": 2000
      }
    },
    "llmbase": {
      "url": "http://192.168.1.214:5555/mcp/",
      "headers": {
        "X-API-Key": "${LLMBASE_API_KEY}"
      },
      "picobot": {
        "description": "Knowledge base personale (wiki): ricerca e domande sugli appunti",
        "include_tools": ["kb_search", "kb_ask", "kb_get", "kb_list"],
        "instructions": "Per domande aperte usa kb_ask; per cercare una nota usa kb_search e poi kb_get."
      }
    },
    "curvo": {
      "url": "https://curvo.eu/backtest/mcp",
      "picobot": {
        "tool_prefix": "curvo",
        "scope": "complex"
      }
    },
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem@1.0.0", "/app/workspace"],
      "enabled": false
    }
  }
}
```

### Chiavi del server (livello principale)

| Chiave | Default | Significato |
|---|---|---|
| `command` + `args` | — | Server locale `stdio` avviato come sottoprocesso (nell'immagine Docker ci sono `npx` e `uvx`) |
| `env` | — | Variabili d'ambiente aggiuntive passate al sottoprocesso `stdio` |
| `url` | — | Endpoint `http://` o `https://` di un server remoto (alternativo a `command`) |
| `headers` | — | Header HTTP inviati al server remoto (es. `Authorization` o `X-API-Key`) |
| `transport` | `streamable-http` con `url`, `stdio` con `command` | Trasporto MCP: `streamable-http`, `sse` o `stdio` |
| `type` | — | Alias di `transport` compatibile con Claude Desktop / VS Code (`streamableHttp` e `http` → `streamable-http`, `sse` → `sse`, `stdio` → `stdio`) |
| `timeout_seconds` | `30` | Timeout di lettura/connessione in secondi (`1`–`600`), applicato sia a `stdio` sia a HTTP |
| `enabled` | `true` | `false` disabilita il server senza rimuoverlo dal file (le sue `${VAR}` non vengono valutate) |
| `picobot` | `{}` | Opzioni specifiche di PicoBot (tabella seguente) |

Eventuali altre chiavi di primo livello usate da altri client vengono ignorate; nel blocco `picobot`, invece, una
chiave sconosciuta o un valore non valido vengono segnalati con il percorso esatto (`picobot.<chiave>`) ed escludono
solo quel server.

### Blocco `picobot`

| Chiave | Default | Significato |
|---|---|---|
| `description` | prima frase delle istruzioni del server (max 120 car.), altrimenti il nome | Riga mostrata nel catalogo del router e dei leader |
| `instructions` | istruzioni inviate dal server all'handshake | Sostituisce le istruzioni del server per gli agenti che ne ricevono i tool |
| `max_instructions_chars` | `2000` | Lunghezza massima delle istruzioni iniettate nell'agente (`0` = nessuna istruzione) |
| `include_tools` | tutti | Lista dei soli tool da esporre (riduce il consumo di token sui server molto ampi) |
| `exclude_tools` | nessuno | Lista dei tool da nascondere agli agenti (es. backup o funzioni amministrative) |
| `tool_prefix` | nessuno | Aggiunge `<prefisso>_` ai nomi dei tool del server (utile per evitare collisioni, es. `curvo_search`) |
| `confirm` | `"auto"` | Policy di conferma umana: `"auto"`, `"all"`, `"none"` oppure una lista di nomi di tool |
| `unannotated` | `"trust"` | Comportamento di `"auto"` sui tool privi di annotazioni MCP: `"trust"` (nessuna conferma) o `"confirm"` (chiedi conferma) |
| `scope` | `"all"` | Chi riceve i tool: `"simple"` (solo Integrations), `"complex"` (solo Researcher e Analyst) o `"all"` (entrambi) |

> [!TIP]
> **Controllo dei costi e collisioni.** All'avvio il log riporta per ogni server il numero di tool e il peso del loro
> schema JSON (`schema ~53.2k car.`). Se un server espone decine di tool di amministrazione che non usi, filtrali con
> `include_tools` o `exclude_tools`. Se due server negli stessi agenti espongono un tool con lo stesso nome (per
> esempio `search`), PicoBot salta il secondo con un avviso: assegna `tool_prefix` a uno dei due. Non impostare
> `tool_prefix` sui server le cui istruzioni interne citano già i tool col loro nome esatto (come `ha-mcp`).

## Segreti e sanificazione

I segreti restano in `.env`, mai in chiaro in `mcp_config.json`: in qualunque stringa del blocco (`url`, `headers`,
`args`, `env`) scrivi `${NOME}` e PicoBot lo sostituisce con il valore letto da `.env` o dall'ambiente (l'ambiente ha
la precedenza). È supportata solo la forma `${NOME}`.

- Se una variabile `${NOME}` non è definita, viene saltato **solo** quel server con un avviso che nomina la variabile.
- Quando possibile passa chiavi e token in `headers` o `env` invece che nell'URL, e usa `https://` fuori da una rete
  locale fidata.
- Se comunque l'URL contiene un percorso segreto (come gli endpoint privati di Home Assistant) e la connessione
  fallisce, PicoBot **oscura automaticamente** sia il percorso/query degli URL sia i valori espansi da `${NOME}` nei
  log, in `/mcp` e in `GET /v1/mcp`.

## Conferma delle azioni (`mcp_guard`)

Prima di eseguire un tool MCP, l'hook `mcp_guard` verifica se il tool richiede l'approvazione dell'utente secondo
`picobot.confirm`:

- **`"auto"` (default):** legge le annotazioni standard MCP (`ToolAnnotations`) dichiarate dal server:
  - chiede conferma se `destructiveHint` è `true` oppure `readOnlyHint` è `false`;
  - non chiede conferma se `readOnlyHint` è `true`;
  - se il server non fornisce annotazioni per quel tool, segue `picobot.unannotated` (`"trust"` di default, oppure
    `"confirm"` per chiedere comunque).
- **`"all"`:** chiede conferma per qualsiasi tool di quel server.
- **`"none"`:** non chiede mai conferma per quel server.
- **Lista di nomi** (es. `["kb_ingest", "kb_domains_delete"]`): chiede conferma solo per i tool elencati (accetta sia
  il nome originale sia quello con `tool_prefix`).

> [!WARNING]
> Le annotazioni MCP sono dichiarate dal server stesso, e molti server non annotano ancora i propri tool. Per un
> server con accesso in scrittura che **non** espone annotazioni (`conferma=0 tool` nel log di avvio o in `/mcp`),
> imposta `"unannotated": "confirm"`, `"confirm": "all"` oppure elenca i tool di scrittura in `"confirm"`.

### Come funziona la conferma sui vari canali

Quando un tool richiede conferma:

| Canale | Comportamento |
|---|---|
| **Telegram** | Mostra un messaggio `🔌 <server> vuole eseguire «<titolo>» (<tool>)` con l'anteprima degli argomenti (max 400 caratteri) e i bottoni **Conferma** / **Annulla** |
| **CLI** | Chiede conferma al terminale con `[y/N]` |
| **API REST** | Consentito **solo** se la richiesta `POST /v1/chat` porta `"approve_code": true`; altrimenti rifiutato |
| **Email e schedule** | **Sempre rifiutato** (anche quando l'esecuzione di codice è pre-approvata): i tool di sola lettura continuano invece a funzionare regolarmente |

La risposta (sì o no) vale per **quel tool** fino alla fine della richiesta corrente, così l'agente non ripete la
stessa domanda né entra in ciclo dopo un rifiuto. Se l'azione viene rifiutata o scade il timeout
(`code.confirm_timeout_s`), il tool non viene invocato e PicoBot appende in fondo alla risposta l'avviso fisso:

```text
⚠️ Azione MCP non eseguita: conferma negata o scaduta.
```

## Disponibilità dinamica e supervisore

I server MCP possono non essere pronti all'avvio del bot (per esempio un altro container o un NAS che riparte più
lentamente) oppure cadere e tornare mentre PicoBot è acceso. Un task supervisore in background gestisce l'intero
ciclo di vita delle connessioni:

- **Avvio non bloccante:** i server raggiungibili vengono collegati subito; quelli spenti entrano nello stato `down` e
  il bot parte comunque.
- **Health check in background:** ogni `mcp.mcp_health_interval_s` secondi (default `60`, minimo `10`, in
  `config/config.yaml`) il supervisore invia un ping ai server connessi, senza aggiungere latenza alle richieste degli
  utenti. Se inoltre un tool fallisce durante una conversazione per un errore di rete o sessione caduta, il controllo
  di quel server parte immediatamente.
- **Riconnessione con backoff:** i server nello stato `down` vengono riprovati con attesa esponenziale (`60 s`,
  `120 s`, `240 s`… fino a `mcp.mcp_retry_max_s`, default `600 s` = 10 minuti).
- **Aggiornamento a caldo degli agenti:** appena un server cade o torna disponibile, alla richiesta successiva PicoBot
  aggiorna sul posto i tool di Integrations, Researcher e Analyst e il catalogo nel prompt del router.

## Comandi e API di stato e reload

| Strumento | Chi può usarlo | Cosa fa |
|---|---|---|
| `/mcp` | Admin su Telegram (`ADMIN_USER_IDS`), sempre nella CLI | Mostra lo stato di ogni server: tool caricati, `scope`, numero di tool con conferma, o da quanto è giù, prossimo tentativo e motivo sanificato |
| `/mcp_reload` | Admin su Telegram (`ADMIN_USER_IDS`), sempre nella CLI | Rilegge `config/mcp_config.json` (e `.env` su disco) senza riavviare il processo: connette i server nuovi o modificati, riprova quelli giù, chiude quelli rimossi e lascia intatte le connessioni invariate |
| `GET /v1/mcp` | API REST (con token Bearer) | Restituisce conteggi e dettaglio JSON di ogni server (senza URL, header o segreti) |
| `GET /health` | Pubblico | Include solo i conteggi numerici `"mcp": {"configured": N, "connected": K}` |

Esempio di `/mcp`:

```text
✅ home-assistant — 10 tool · scope all · conferma 3 tool
❌ llmbase — giù da 4 min · prossimo tentativo 21:15 · ConnectError: All connection attempts failed
⏸ filesystem — disabilitato
```

Se lanci `/mcp_reload` mentre un'altra chat ha una richiesta in corso, i nuovi server diventano subito disponibili per
le richieste successive, mentre la chiusura delle vecchie sessioni sostituite o rimosse viene rimandata in automatico
appena la richiesta attiva termina. Se il file JSON contiene un errore di sintassi, `/mcp_reload` lo segnala e
mantiene attiva la configurazione precedente.
