# Documentazione di PicoBot

🇮🇹 Italiano · 🇬🇧 [English](../en/index.md) · ⬅️ [README](../../README_IT.md)

PicoBot v0.10 è un assistente personale multi-agente self-hosted, basato su [Agno 3](https://github.com/agno-agi/agno).
Si usa da Telegram, da una CLI interattiva e da un'API REST, tutti serviti da un unico processo.

## Guide

| Pagina | Contenuto |
|---|---|
| [Per iniziare](getting-started.md) | Requisiti, installazione con Docker (immagini pronte o build locale) e in locale, primo avvio |
| [Configurazione](configuration.md) | Chiavi di `.env` e blocchi di `config/config.yaml`, con precedenza e valori predefiniti |
| [Architettura](architecture.md) | Router, team, workflow, scheduler, dati, ciclo di una richiesta |
| [Canali](channels.md) | Telegram, email e CLI: comandi, documenti, conferme |
| [API REST](api.md) | Endpoint, payload, esempi, codici di errore |
| [Skill](skills.md) | Formato Agent Skills, installazione da chat (`/skill_add`) e CLI di amministrazione, dipendenze Docker |
| [MCP](mcp.md) | Collegare e supervisionare server Model Context Protocol (`/mcp`, `/mcp_reload`, conferme) |
| [Messaggi vocali](voice.md) | Note vocali e audio Telegram, il container di trascrizione `stt` |
| [Memoria](memory.md) | Memorie, profilo strutturato, entità, `/memory` e `/forget` |
| [Scheduler](scheduler.md) | Task ricorrenti con cron e relativi limiti |
| [Sicurezza](security.md) | Modello di minaccia, sandbox, autenticazione, limiti noti |
| [Sviluppo](development.md) | Struttura del progetto, test, punti di estensione |
| [Risoluzione problemi](troubleshooting.md) | Errori frequenti e come risolverli |

## Glossario

| Termine | Significato |
|---|---|
| **Router** | Il team Agno di primo livello (`PicoBot`). Risponde da solo o delega; è l'unico agente che scrive memorie, profilo ed entità |
| **SimpleTeam** | Team sul modello economico: Web, Finance, Coder e Integrations (quando sono abilitati server MCP) |
| **ComplexTeam** | Team sul modello forte: Researcher e Analyst (con skill e MCP), Writer e Critic (opzionale, con skill) |
| **DocSummary** | Workflow Agno che riassume un documento caricato |
| **Skill** | Cartella in formato Agent Skills (`SKILL.md` + eventuali script e riferimenti) |
| **Workspace** | `workspace/`: l'unica cartella in cui gira il codice generato; i file consegnati escono da `workspace/outputs/` (sull'host `./workspace/outputs/`, nel container `/app/workspace/outputs/`) |
| **Outbox** | `data/outbox/`: copie per utente dei file consegnati, scaricabili dall'API per 24 ore |
| **HITL** | Human-in-the-loop: il codice generato e le azioni MCP di scrittura/cancellazione girano solo con approvazione esplicita |

## Altri documenti

- [Collaudo manuale](manual-qa.md)
- [Changelog](../../CHANGELOG.md) (in inglese)
