"""Canale CLI: REPL interattivo. Conferme codice via prompt y/N."""
import asyncio
import uuid
from pathlib import Path

from ..config import Settings
from ..context import RunCtx
from ..documents import DocumentError
from ..scheduler import ScheduleError, code_approval_prompt
from ..service import PicoBotService
from ..web import is_url
from .common import (
    HELP, add_skill_flow, code_approval_note, dream_flow, format_mcp_status, format_memory_report, format_schedules,
    mcp_reload_flow, parse_schedule_args, remove_skill_flow, trace_text,
)

CLI_HELP = (HELP
            .replace("Invia un messaggio vocale o un file audio: lo trascrivo e lo eseguo come un messaggio scritto.\n", "")
            .replace("Invia un PDF/DOCX/TXT: lo riassumo, oppure scrivi nella didascalia cosa farne.",
                     "/file <percorso> [richiesta] - usa un documento (decide il router: riassunto o altro)")
            .replace("/riassumi [istruzioni] - riassunto diretto: come didascalia di un documento o in risposta a un documento",
                     "/riassumi <percorso> [istruzioni] - riassunto diretto di un documento")
            .replace("/skill_add <link> | /skill_remove <nome> - installa o rimuove una skill "
                     "(solo amministratori; o allega uno .zip con didascalia /skill_add)",
                     "/skill_add <percorso o link> | /skill_remove <nome> - installa o rimuove una skill")
            .replace("/mcp | /mcp_reload - stato dei server MCP o rilettura di mcp_config.json (solo amministratori)",
                     "/mcp | /mcp_reload - stato dei server MCP o rilettura di mcp_config.json")
            + "\n/quit - esci")


async def _ainput(prompt: str) -> str:
    return await asyncio.to_thread(input, prompt)


def _print_reply(reply) -> None:
    print("\n" + reply.text + "\n")
    for f in reply.files:
        print(f"File: {f.path}")


async def run_cli(s: Settings, service: PicoBotService) -> None:
    uid = s.cli_user_id
    session = f"cli-{uuid.uuid4().hex[:8]}"

    async def ask_yes_no(question: str) -> bool:   # timeout o EOF = no
        try:
            ans = await asyncio.wait_for(_ainput(f"{question} [y/N] "), timeout=s.confirm_timeout_s)
        except (asyncio.TimeoutError, EOFError):
            return False
        return ans.strip().lower() in {"y", "yes", "s", "si"}

    async def confirm(code: str, language: str) -> bool:
        print(f"\n--- Codice da eseguire ({language}) ---\n{code}\n--------------------------")
        print(code_approval_note(s))
        return await ask_yes_no("Eseguire?")

    def new_ctx(**kw) -> RunCtx:   # uno per richiesta: conferma, conteggio e file non passano alla successiva
        return RunCtx(user_id=uid, channel="cli", confirm=confirm, ask=ask_yes_no, **kw)

    print(f"PicoBot CLI (utente '{uid}'). /help per i comandi.")
    while True:
        try:
            line = (await _ainput("> ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not line:
            continue
        cmd, _, arg = line.partition(" ")
        try:
            if cmd in {"/quit", "/exit"}:
                return
            elif cmd in {"/help", "/start"}:
                print(CLI_HELP)
            elif cmd == "/new":
                session = f"cli-{uuid.uuid4().hex[:8]}"
                print("Nuova conversazione.")
            elif cmd == "/skills":
                info = service.skill_info()
                print("\n".join(f"{i.name}: {i.description[:120]}" for i in info) if info else "Nessuna skill installata.")
            elif cmd == "/skill_add":
                if not arg.strip():
                    print("Uso: /skill_add <cartella, .zip o link https://>")
                    continue
                print(await add_skill_flow(service, arg.strip(), allow_local=True, ask=ask_yes_no, user=uid,
                                           channel="cli"))
            elif cmd == "/skill_remove":
                if not arg.strip():
                    print("Uso: /skill_remove <nome>")
                    continue
                print(await remove_skill_flow(service, arg.strip(), user=uid, channel="cli"))
            elif cmd == "/mcp":
                print(format_mcp_status(service.mcp_status(), s.timezone))
            elif cmd == "/mcp_reload":
                print(await mcp_reload_flow(service, user=uid, channel="cli"))
            elif cmd == "/memory":
                print(format_memory_report(await service.memory_report(uid)))
            elif cmd == "/dream":
                print(await dream_flow(service, arg, user=uid, channel="cli"))
            elif cmd == "/forget":
                if (await _ainput("Cancellare TUTTA la memoria? [y/N] ")).strip().lower() in {"y", "s", "si", "yes"}:
                    await service.forget(uid)
                    print("Memoria, profilo ed entita' cancellati.")
                else:
                    print("Annullato.")
            elif cmd in {"/simple", "/complex"}:
                if not arg.strip():
                    print(f"Uso: {cmd} <richiesta>")
                    continue
                reply = await service.ask(arg.strip(), user_id=uid, session_id=session, ctx=new_ctx(), target=cmd[1:])
                _print_reply(reply)
            elif cmd in {"/file", "/riassumi"}:
                path_s, _, instr = arg.strip().partition(" ")
                if cmd == "/riassumi" and is_url(path_s):   # pagina web
                    print(await service.summarize_url(path_s, instr, user_id=uid, session_id=session))
                    continue
                p = Path(path_s).expanduser()
                if not p.is_file():
                    print("File non trovato.")
                    continue
                if cmd == "/riassumi":   # workflow diretto
                    print(await service.summarize(p, instr, user_id=uid, session_id=session))
                else:                    # decide il router (il file dell'utente non viene mai cancellato)
                    doc_ctx = RunCtx(user_id=uid, channel="cli", confirm=confirm, ask=ask_yes_no, document=p,
                                     document_name=p.name)
                    reply = await service.ask(f"[Documento caricato: {p.name}] {instr}".strip(), user_id=uid,
                                              session_id=session, ctx=doc_ctx)
                    _print_reply(reply)
            elif cmd == "/schedule":
                cron, prompt, with_code = parse_schedule_args(arg)
                service.scheduler.validate(cron)   # cron invalido: errore subito, senza chiedere conferma
                ok = with_code and await ask_yes_no(code_approval_prompt(cron, prompt))
                sid = service.scheduler.add(uid, "cli", uid, cron, prompt, approve_code=ok)
                note = " Con codice approvato." if ok else (" Creato senza codice." if with_code else "")
                print(f"Task #{sid} creato.{note} Lo esegue `picobot serve`; l'esito arriva su Telegram se CLI_USER_ID "
                      "e' il tuo id Telegram, altrimenti lo leggi con /schedules.")
            elif cmd == "/schedules":
                rows = service.scheduler.list(uid)
                print(format_schedules(rows))
                for r in rows:
                    if r["last_result"]:
                        print(f"\n#{r['id']} ultimo risultato:\n{r['last_result'][:1500]}")
            elif cmd == "/trace":
                print(trace_text(s, uid))
            elif cmd == "/unschedule":
                print("Eliminato." if service.scheduler.remove(uid, int(arg)) else "Task non trovato.")
            else:
                _print_reply(await service.ask(line, user_id=uid, session_id=session, ctx=new_ctx()))
        except (ValueError, ScheduleError, DocumentError) as e:
            print(e)
        except Exception as e:  # noqa: BLE001
            print(f"Errore: {type(e).__name__}: {e}")
