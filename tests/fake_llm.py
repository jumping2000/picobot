"""Finto server OpenAI-compatibile (porta 8765) per test senza API key. Registra ogni chiamata in LOG."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

LOG: list[dict] = []
ROUTES = {"quotazione": "finance", "programma": "coder", "cerca": "web", "complesso": "complexteam"}


def _tool_call(name, args, cid="c1"):
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        LOG.append(body)
        msgs, names = body["messages"], [t["function"]["name"] for t in body.get("tools") or []]
        sys_txt = " ".join(str(m.get("content", "")) for m in msgs if m["role"] in ("system", "developer")).lower()
        last = msgs[-1]
        user = next((m["content"] for m in reversed(msgs) if m["role"] == "user" and isinstance(m["content"], str)), "").lower()
        msg = {"role": "assistant", "content": "RISPOSTA-FINTA"}
        tool_out = [str(m.get("content")) for m in msgs if m["role"] == "tool"]
        doc_task = "documento word" in user or "relazione" in user   # NON "documento": c'e' in "[Documento caricato"
        if "estrattore di segnali per il consolidamento notturno" in sys_txt:   # DreamMapper
            msg = {"role": "assistant", "content": "- Segnale estratto: preferisce sintesi e segue NVDA."}
        elif "consolidatore notturno (auto dream)" in sys_txt:                  # Dreamer
            if "wipe-test" in user:
                plan = {"memories": [], "summary": "wipe"}
            else:
                plan = {
                    "memories": [
                        {"memory": "Si chiama Gianpi", "topics": ["identita"]},
                        {"memory": "Preferisce report sintetici con fonti (consolidato)", "topics": ["stile"]},
                    ],
                    "profile_updates": {"titoli_seguiti": "NVDA, AAPL", "formato_risposta": "a punti"},
                    "entity_upserts": [
                        {
                            "name": "Harbor",
                            "entity_type": "project",
                            "description": "migrazione rete core",
                            "aliases": ["Progetto Harbor"],
                            "facts": ["Budget approvato 2026-12-20"],
                            "events": ["2026-12-25: Kickoff tecnico"],
                            "relationships": [{"relation": "involves", "target": "Sara"}],
                        }
                    ],
                    "entity_archives": (
                        [{"name": "Legacy", "entity_type": "project"}] if "archivia" in user else []
                    ),
                    "entity_deletes": [],
                    "summary": "Consolidate memorie, profilo ed entita' Harbor.",
                }
            msg = {"role": "assistant", "content": json.dumps(plan, ensure_ascii=False)}
        elif "revisione critic" in user and "list_skills" in names and "delegate_task_to_member" in names:
            critic_ok = any(o.strip() == "OK" for o in tool_out)
            if any("CONSEGNATO-CRITIC" in o for o in tool_out) or len(tool_out) >= 6:
                msg = {"role": "assistant", "content": "Completato dopo revisione Critic."}
            elif critic_ok:
                msg = _tool_call("delegate_task_to_member", {"member_id": "writer", "task": "revisione critic - consegna"}, "cw")
            elif any("ANALISI-RIVISTA" in o for o in tool_out):
                msg = _tool_call("delegate_task_to_member", {"member_id": "critic", "task": "revisione critic - ricontrolla ANALISI-RIVISTA"}, "cc2")
            elif any("[DATI/ANALISI]" in o for o in tool_out):
                msg = _tool_call("delegate_task_to_member", {"member_id": "analyst", "task": "revisione critic - aggiungi fonte"}, "ca2")
            elif any("BOZZA-ANALYST" in o for o in tool_out):
                msg = _tool_call("delegate_task_to_member", {"member_id": "critic", "task": "revisione critic - controlla BOZZA-ANALYST"}, "cc1")
            else:
                msg = _tool_call("delegate_task_to_member", {"member_id": "analyst", "task": user}, "ca1")
        elif "revisione critic" in user and "run_node" in names and "deliver_file" not in names:  # Analyst
            msg = {"role": "assistant", "content": "ANALISI-RIVISTA" if "aggiungi fonte" in user else "BOZZA-ANALYST"}
        elif "revisione critic" in user and "revisioni la bozza" in sys_txt:                      # Critic
            msg = {"role": "assistant", "content": "OK" if "analisi-rivista" in user else "[DATI/ANALISI] Manca la fonte."}
        elif "revisione critic" in user and "deliver_file" in names and "run_node" in names:      # Writer
            msg = {"role": "assistant", "content": "CONSEGNATO-CRITIC"}
        elif "mandamelo" in user and "deliver_file" in names and "run_node" not in names:     # Coder: script come file
            if any("Consegnato" in o or "Rifiutato" in o for o in tool_out):   # mai in loop
                msg = {"role": "assistant", "content": "Script consegnato."}
            elif any("Salvato" in o for o in tool_out):
                msg = _tool_call("deliver_file", {"path": "outputs/rata.py"}, "k2")
            else:
                msg = _tool_call("save_text_file", {"filename": "rata.py", "content": "print('rata')"}, "k1")
        elif doc_task and "list_skills" in names and "delegate_task_to_member" in names:   # leader ComplexTeam
            if any("consegnato" in o.lower() for o in tool_out) or len(tool_out) >= 4:  # limite: mai in loop
                msg = {"role": "assistant", "content": "Fatto: file consegnato."}
            elif any("CONTENUTO-ANALYST" in o for o in tool_out):
                msg = _tool_call("delegate_task_to_member",
                                 {"member_id": "writer", "task": f"{user} -- materiale: CONTENUTO-ANALYST"}, "dw")
            else:
                msg = _tool_call("delegate_task_to_member", {"member_id": "analyst", "task": user}, "da")
        elif doc_task and "run_node" in names and "deliver_file" not in names:          # Analyst: solo contenuto
            msg = {"role": "assistant", "content": "CONTENUTO-ANALYST"}
        elif "relazione" in user and "save_text_file" in names and "run_node" in names:  # Writer: testo
            if any("Consegnato" in o for o in tool_out):
                msg = {"role": "assistant", "content": "Relazione consegnata."}
            elif any("Salvato" in o for o in tool_out):
                msg = _tool_call("deliver_file", {"path": "outputs/relazione.md"}, "t2")
            else:
                msg = _tool_call("save_text_file", {"filename": "relazione.md", "content": "# Relazione"}, "t1")
        elif last["role"] != "tool" and "relazione" in user and "summarize_document" in names:   # router
            msg = _tool_call("delegate_task_to_member", {"member_id": "complexteam", "task": user}, "rc")
        elif "documento word" in user and "deliver_file" in names:      # Writer: crea il file, poi lo consegna
            if any("Consegnato" in o for o in tool_out) or len(tool_out) >= 4:  # mai in loop
                msg = {"role": "assistant", "content": "File creato e consegnato."}
            elif any("exit=0" in o for o in tool_out):
                msg = _tool_call("deliver_file", {"path": "outputs/e2e città.docx"}, "c3")
            else:
                msg = _tool_call("run_node", {"code": "require('fs').writeFileSync('outputs/e2e città.docx','PK')"}, "c2")
        elif last["role"] != "tool" and "documento word" in user and "delegate_task_to_member" in names:
            member = "analyst" if "list_skills" in names else "complexteam"   # leader del ComplexTeam vs router
            msg = _tool_call("delegate_task_to_member", {"member_id": member, "task": user})
        elif last["role"] != "tool" and "update_profile" in names and "seguo" in user:     # profilo (router)
            msg = _tool_call("update_profile", {"titoli_seguiti": "AAPL, ENI", "lingua": "italiano"}, "p1")
        elif last["role"] != "tool" and "remember_about" in names and "progetto" in user:  # entita' (router)
            msg = _tool_call("remember_about", {"entity": "Harbor", "entity_type": "project",
                                                "description": "migrazione rete"}, "e1")
        elif last["role"] != "tool" and "schedule_task" in names and "ogni mattina" in user:   # router: schedula
            msg = _tool_call("schedule_task", {"cron": "0 8 * * *", "richiesta": "dimmi il meteo"}, "st")
        elif "temperatura" in user and any(n.endswith("get_temp") for n in names):   # Integrations / MCP lettura
            if tool_out:
                msg = {"role": "assistant", "content": f"Temperatura: {tool_out[-1]}"}
            else:
                tname = next(n for n in names if n.endswith("get_temp"))
                msg = _tool_call(tname, {"room": "salotto"}, "gt1")
        elif "cancella configurazione" in user and any(n.endswith("delete_all") for n in names):   # MCP distruttivo
            if tool_out:
                msg = {"role": "assistant", "content": f"Esito: {tool_out[-1]}"}
            else:
                tname = next(n for n in names if n.endswith("delete_all"))
                msg = _tool_call(tname, {"target": "luci"}, "da1")
        elif ("temperatura" in user or "cancella configurazione" in user) and "delegate_task_to_member" in names:
            if last["role"] == "tool" and tool_out:
                msg = {"role": "assistant", "content": tool_out[-1]}
            else:
                member = "simpleteam" if "summarize_document" in names else "integrations"
                msg = _tool_call("delegate_task_to_member", {"member_id": member, "task": user}, "dm1")
        elif last["role"] != "tool" and "forza web errato" in user and "summarize_document" in names:
            msg = _tool_call("delegate_task_to_member", {"member_id": "Web", "task": "quotazione AAPL"}, "fw")
        elif last["role"] != "tool":
            if "summarize_document" in names and "[documento caricato" in user and (
                    "riassum" in user or user.rstrip().endswith("]")):
                msg = _tool_call("summarize_document", {"istruzioni": user.split("]", 1)[1].strip()}, "sd")
            elif "delegate_task_to_member" in names and any(k in user for k in ROUTES):
                key = next(k for k in ROUTES if k in user)
                if "summarize_document" in names:                     # router: sceglie il team
                    member = "complexteam" if key == "complesso" else "simpleteam"
                elif "list_skills" in names:                          # leader del ComplexTeam
                    member = "researcher"
                else:                                                 # leader del SimpleTeam
                    member = ROUTES[key]
                msg = _tool_call("delegate_task_to_member", {"member_id": member, "task": user})
            elif "add" in names and "somma" in user:          # tool MCP del server di prova
                msg = _tool_call("add", {"a": 2, "b": 3})
            elif "run_node" in names and "esegui node" in user:
                msg = _tool_call("run_node", {"code": "console.log(42)"})
            elif "run_python" in names and "programma" in user:
                msg = _tool_call("run_python", {"code": "print(6*7)"})
            elif "add_memory" in names:     # chiamata interna del MemoryManager
                msg = _tool_call("add_memory", {"memory": "Si chiama Gianpi", "topics": ["identita"]})
            elif "update_user_memory" in names and "ricorda" in user:   # il router decide di salvare
                msg = _tool_call("update_user_memory", {"task": "Ricorda: l'utente si chiama Gianpi"})
        out = {"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
               "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
               "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        data = json.dumps(out).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


def start(port=8765):
    srv = HTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
