"""Logica condivisa dai canali (testo help, parsing /schedule, split messaggi, skill da chat)."""
import asyncio
import errno
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .. import skills_cli
from ..config import Settings
from ..dream import DreamCooldownError, DreamUndoError
from ..mcp_registry import ReloadResult, ServerStatus
from ..scheduler import format_schedules  # noqa: F401  (re-export per i canali)
from ..skills import SkillInfo
from ..trace import format_trace, last_trace

logger = logging.getLogger(__name__)

SKILL_ADMIN_ONLY = "Solo un amministratore può installare o rimuovere skill."
SKILL_ADMIN_OFF = SKILL_ADMIN_ONLY + " Comandi disattivati: imposta ADMIN_USER_IDS in .env."
MCP_ADMIN_ONLY = "Solo un amministratore può consultare o ricaricare i server MCP."
MCP_ADMIN_OFF = MCP_ADMIN_ONLY + " Comandi disattivati: imposta ADMIN_USER_IDS in .env."
SKILL_DIR_READONLY = ("Non posso scrivere nella cartella delle skill. Sull'host: sudo chown -R 1000 skills e, "
                      "se serve, togli :ro dal mount di ./skills nel compose.")
_READONLY_ERRNOS = {errno.EACCES, errno.EPERM, errno.EROFS}
_LOG_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_LOG_USERINFO = re.compile(r"(?<=://)[^/?#@\s]+@")
_LOG_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.I)


def _log_safe(text: str) -> str:
    """Per il log: niente credenziali negli URL e caratteri di controllo visibili (niente righe di log false)."""
    return _LOG_CTRL.sub(lambda m: m.group().encode("unicode_escape").decode("ascii"), _LOG_USERINFO.sub("", text))


def _bare_url(url: str) -> str:
    """Di un URL solo schema://host[:porta]/percorso (niente utente, query e frammento)."""
    try:
        p = urlsplit(url)
        return f"{p.scheme}://{p.netloc.rpartition('@')[2]}{p.path}"
    except ValueError:   # URL malformato (es. IPv6 non chiuso): si tagliano comunque query e frammento
        return re.split(r"[?#]", url, maxsplit=1)[0]


def _log_source(source: str) -> str:
    """Sorgente per il log: di un URL solo schema://host[:porta]/percorso (niente utente, query e frammento)."""
    s = source.strip()
    if "://" in s:
        s = _bare_url(s)
    return _log_safe(s)


def _log_outcome(outcome: str) -> str:
    """Esito per il log: gli URL citati (per esempio nello stderr di git) senza utente, query e frammento."""
    return _log_safe(_LOG_URL.sub(lambda m: _bare_url(m.group()), outcome))

HELP = (
    "Scrivimi una richiesta (domande, quotazioni, ricerche web, programmi Python, documenti Word/PowerPoint/Excel).\n"
    "Invia un PDF/DOCX/TXT: lo riassumo, oppure scrivi nella didascalia cosa farne.\n"
    "Invia un messaggio vocale o un file audio: lo trascrivo e lo eseguo come un messaggio scritto.\n\n"
    "/simple <richiesta> - usa direttamente il SimpleTeam (quotazioni, ricerche, script)\n"
    "/complex <richiesta> - usa direttamente il ComplexTeam (documenti, compiti complessi)\n"
    "/riassumi [istruzioni] - riassunto diretto: come didascalia di un documento o in risposta a un documento\n"
    "/riassumi <link> [istruzioni] - riassunto di una pagina web (articoli, blog)\n"
    "/new - nuova conversazione (la memoria a lungo termine resta)\n"
    "/memory - cosa so di te\n"
    "/dream [dry|status|undo] - consolida la memoria (anteprima, stato o annulla ultimo)\n"
    "/forget - cancella la mia memoria su di te (con conferma)\n"
    "/schedule <cron> | <richiesta> [| codice] - task ricorrente, es: /schedule 0 8 * * 1-5 | quotazioni AAPL e MSFT "
    "(con | codice può eseguire codice, approvato una volta alla creazione)\n"
    "/schedules - elenco task schedulati\n"
    "/unschedule <id> - elimina un task\n"
    "/skills - skill installate\n"
    "/skill_add <link> | /skill_remove <nome> - installa o rimuove una skill "
    "(solo amministratori; o allega uno .zip con didascalia /skill_add)\n"
    "/mcp | /mcp_reload - stato dei server MCP o rilettura di mcp_config.json (solo amministratori)\n"
    "/trace - percorso dell'ultima richiesta (se TRACE_ENABLED=true)\n"
    "/selftest - prova codice, bottone di conferma e consegna file (solo amministratori)\n"
    "/help - questo messaggio\n\n"
    "Il codice Python e le azioni MCP che modificano stato o dati vengono eseguiti solo dopo la tua conferma."
)


def parse_schedule_args(arg: str) -> tuple[str, str, bool]:
    """'0 8 * * 1-5 | quotazioni AAPL [| codice]' -> ('0 8 * * 1-5', 'quotazioni AAPL', con_codice)"""
    if "|" not in arg:
        raise ValueError("Formato: /schedule <min ora giorno mese giorno_sett> | <richiesta> [| codice]")
    cron, prompt = arg.split("|", 1)
    head, sep, last = prompt.rpartition("|")
    if sep and last.strip().lower() == "codice":
        return cron.strip(), head.strip(), True
    return cron.strip(), prompt.strip(), False


def trace_text(s: Settings, user_id: str) -> str:
    """Testo di /trace: percorso dell'ultima richiesta dell'utente."""
    if not s.trace_enabled:
        return "Traccia disattivata: imposta TRACE_ENABLED=true nel file .env e riavvia."
    rec = last_trace(s, user_id)
    return format_trace(rec) if rec else "Nessuna richiesta tracciata."


def split_text(text: str, limit: int = 4000) -> list[str]:
    parts, text = [], text.strip()
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return parts or ["(risposta vuota)"]


def format_memory_report(r) -> str:
    """Testo di /memory: memorie, profilo ed entita'."""
    parts = []
    if r.memories:
        parts.append("Memorie:\n" + "\n".join(f"- {m}" for m in r.memories))
    if r.profile:
        parts.append("Profilo:\n" + "\n".join(f"- {k.replace('_', ' ')}: {v}" for k, v in r.profile.items()))
    if r.entities:
        parts.append("Entita':\n" + "\n".join(f"- {n} ({t}): {d}" if d else f"- {n} ({t})" for n, t, d in r.entities))
    archived = getattr(r, "archived_entities", 0)
    if archived:
        parts.append(f"(Entita' archiviate: {archived})")
    return "\n\n".join(parts) if parts else "Non ho memorie su di te."


async def dream_flow(service, arg: str, *, user: str, channel: str) -> str:
    """Gestisce /dream [dry|status|undo] su Telegram e CLI. Ritorna sempre testo."""
    sub = arg.strip().lower()
    if sub not in {"", "dry", "status", "undo"}:
        return "Uso: /dream [dry|status|undo]"
    try:
        if sub == "status":
            st = await service.dream_status(user)
            tz = ZoneInfo(service.s.timezone)
            last = (
                datetime.fromtimestamp(st.last_dream_at, tz).strftime("%d/%m/%Y %H:%M")
                if st.last_dream_at
                else "mai"
            )
            lines = [
                f"Auto Dream: {'attivo' if st.enabled else 'disattivato'}",
                f"Ultimo consolidamento: {last}" + (f" ({st.last_trigger}, {st.last_status})" if st.last_status else ""),
                f"Turni in attesa: {st.pending_runs}",
                f"Undo disponibile: {'sì' if st.can_undo else 'no'}",
            ]
            if st.last_diff:
                lines.append(f"\nUltimo diff:\n{st.last_diff}")
            return "\n".join(lines)
        if sub == "undo":
            return await service.dream_undo(user)
        out = await service.dream_run(user, dry_run=(sub == "dry"))
        return out.diff_summary
    except (DreamCooldownError, DreamUndoError) as e:
        return str(e)
    except Exception:  # noqa: BLE001
        logger.exception("Errore /dream utente=%s canale=%s sub=%s", _log_safe(str(user)), channel, sub)
        return "Errore durante il consolidamento della memoria."


def skill_installed_text(info: SkillInfo, deps: dict[str, list[str]]) -> str:
    """Esito di /skill_add: stesso contenuto di skills_cli._print_info, adattato alla chat."""
    lines = [f"Installata: {info.name}", info.description, f"File: {info.files}"]
    if any(deps.values()):
        lines.append("Dipendenze dichiarate: sull'host aggiungile con `picobot skills deps --write` "
                     "e ricostruisci l'immagine.")
        lines += [f"- {kind}: {', '.join(deps[kind])}" for kind in skills_cli.KINDS if deps[kind]]
    if info.has_scripts:
        lines.append("Attenzione: contiene scripts/. Il bot non li esegue direttamente: l'Analyst puo' usarli "
                     "come riferimento e ogni esecuzione di codice richiede la tua conferma.")
    return "\n".join(lines)


def _skill_error_text(e: Exception, generic: str) -> str:
    # permessi della cartella: diretti o come causa di una SkillInstallError
    if any(isinstance(x, OSError) and x.errno in _READONLY_ERRNOS for x in (e, e.__cause__)):
        return SKILL_DIR_READONLY
    if isinstance(e, skills_cli.SkillInstallError):
        return str(e)
    logger.exception(generic)
    return generic


async def add_skill_flow(service, source: str, *, allow_local: bool, ask: Callable[[str], Awaitable[bool]],
                         user: str, channel: str, label: str | None = None) -> str:
    """Installa una skill da chat (solo admin: lo controlla il canale). Ritorna sempre il testo, non solleva.

    label: nome da mostrare nel log al posto della sorgente (es. il nome originale di uno zip allegato).
    """
    try:
        async with service.fetched_skill(source, allow_local=allow_local) as path:
            try:
                info = await service.install_skill(path, force=False)
            except skills_cli.SkillExistsError as e:
                existing = e.name
                # stessa copia locale per il secondo tentativo: niente doppio download
                ok = await ask(f"La skill '{existing}' è già installata. Sostituirla?")
                info = await service.install_skill(path, force=True) if ok else None
        if info is None:
            text, outcome = f"Skill '{existing}' non sostituita.", f"non sostituita {existing}"
        else:
            deps = await asyncio.to_thread(skills_cli._skill_deps, service.s.skills_dir / info.name)
            text, outcome = skill_installed_text(info, deps), f"installata {info.name}"
    except Exception as e:  # noqa: BLE001  il canale riceve sempre un testo
        text = _skill_error_text(e, "Installazione fallita.")
        outcome = f"errore: {text}"
    logger.info("skill_add utente=%s canale=%s sorgente=%s esito=%s", _log_safe(str(user)), channel,
                _log_safe(label) if label else _log_source(source), _log_outcome(outcome))
    return text


async def remove_skill_flow(service, name: str, *, user: str, channel: str) -> str:
    """Rimuove una skill da chat (solo admin: lo controlla il canale). Ritorna sempre il testo, non solleva."""
    name = name.strip()
    try:
        await service.remove_skill(name)
        text, outcome = f"Rimossa: {name}", "rimossa"
    except Exception as e:  # noqa: BLE001
        text = _skill_error_text(e, "Rimozione fallita.")
        outcome = f"errore: {text}"
    logger.info("skill_remove utente=%s canale=%s nome=%s esito=%s", _log_safe(str(user)), channel,
                _log_safe(name), _log_safe(outcome))
    return text


def code_approval_note(s) -> str:
    """Nota delle conferme di codice (Telegram, CLI): una risposta vale per tutta la richiesta."""
    return (f"La conferma vale per tutte le esecuzioni di questa richiesta (max {s.code_max_runs}); "
            "un rifiuto le blocca tutte.")


def format_mcp_status(items: list[ServerStatus], timezone: str = "Europe/Rome") -> str:
    """Testo di /mcp: stato sintetico dei server MCP (mai URL o segreti)."""
    if not items:
        return "Nessun server MCP configurato."
    tz = ZoneInfo(timezone)
    now = time.time()
    lines: list[str] = []
    for st in items:
        if st.status == "connected":
            conf = f" · conferma {len(st.confirm_tools)} tool" if st.confirm_tools else ""
            lines.append(f"✅ {st.name} — {len(st.tools)} tool · scope {st.scope}{conf}")
        elif st.status == "down":
            if st.down_since is not None:
                mins = max(0, int((now - st.down_since) // 60))
                down = f"giù da {mins} min" if mins >= 1 else "giù da <1 min"
            else:
                down = "giù"
            retry = ""
            if st.next_retry_at is not None:
                dt = datetime.fromtimestamp(st.next_retry_at, tz)
                retry = f" · prossimo tentativo {dt:%H:%M}"
            err = f" · {st.last_error}" if st.last_error else ""
            lines.append(f"❌ {st.name} — {down}{retry}{err}")
        elif st.status == "disabled":
            lines.append(f"⏸ {st.name} — disabilitato")
        elif st.status == "collision":
            lines.append(f"⚠️ {st.name} — {st.last_error or 'collisione di nomi tool'}")
        else:  # invalid
            lines.append(f"⚠️ {st.name} — config non valida: {st.last_error}")
    return "\n".join(lines)


def format_mcp_reload(res: ReloadResult, items: list[ServerStatus], timezone: str = "Europe/Rome") -> str:
    def _fmt(xs: list[str]) -> str:
        return f"{len(xs)} ({', '.join(xs)})" if xs else "0"

    head = (
        f"MCP ricaricati: +{_fmt(res.added)} aggiunti, −{_fmt(res.removed)} rimossi, "
        f"↻{_fmt(res.changed)} cambiati, ={len(res.unchanged)} invariati."
    )
    if res.deferred_closes:
        head += f"\n({res.deferred_closes} chiusura/e rimandata/e a fine richiesta in corso.)"
    return head + "\n\n" + format_mcp_status(items, timezone)


async def mcp_reload_flow(service, *, user: str, channel: str) -> str:
    """Rilegge mcp_config.json da chat (solo admin su Telegram). Ritorna sempre il testo, non solleva."""
    try:
        res = await service.mcp_reload()
        text = format_mcp_reload(res, service.mcp_status(), service.s.timezone)
        outcome = f"+{len(res.added)} -{len(res.removed)} ~{len(res.changed)} ={len(res.unchanged)}"
    except ValueError as e:
        text = str(e)
        outcome = f"errore: {text}"
    except Exception:  # noqa: BLE001
        logger.exception("Ricaricamento MCP fallito")
        text = "Ricaricamento MCP fallito."
        outcome = "errore interno"
    logger.info("mcp_reload utente=%s canale=%s esito=%s", _log_safe(str(user)), channel, _log_outcome(outcome))
    return text
