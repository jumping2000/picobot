"""Traccia del percorso di una richiesta (TRACE_ENABLED): una riga JSON per richiesta in data/trace.jsonl.

Il percorso viene dal risultato del run di Agno: team e agenti coinvolti (member_responses annidati), tool chiamati
con argomenti ed esito, durata e token. Testi troncati a 200 caratteri su una riga.
"""
import json
import os
from datetime import datetime, timezone

from .config import Settings
from .context import RunCtx

CUT = 200
_MIB = 1024 * 1024
_KEYS = {"ts", "user", "channel", "request", "status", "duration_s", "tokens", "path", "files"}
_SOFT_ERROR_PREFIXES = ("ERRORE_FETCH", "CONTENUTO_INSUFFICIENTE", "LIMITE_RAGGIUNTO", "Rifiutato:")


def _is_tool_error(t) -> bool:
    if bool(getattr(t, "tool_call_error", False)):
        return True
    res = str("" if getattr(t, "result", None) is None else t.result).lstrip()
    if res.startswith(_SOFT_ERROR_PREFIXES):
        return True
    return res.startswith("Member with ID ") and " not found in the team" in res


def _metric_int(obj, key: str) -> int:
    val = obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)
    return int(val or 0)


def _cut(x, n: int = CUT) -> str:
    text = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False, default=str)
    return " ".join(text.split())[:n]


def _walk(run, depth: int, path: list[dict]) -> None:
    m = getattr(run, "metrics", None)
    details = (m.get("details") if isinstance(m, dict) else getattr(m, "details", None)) or {}
    summary_raw = details.get("session_summary_model") if isinstance(details, dict) else None
    summary_entries = summary_raw if isinstance(summary_raw, list) else ([summary_raw] if summary_raw else [])
    summary_tok = sum(_metric_int(x, "total_tokens") for x in summary_entries)
    summary_reasoning = sum(_metric_int(x, "reasoning_tokens") for x in summary_entries)

    total_tok = _metric_int(m, "total_tokens") if m is not None else 0
    main_tok = max(0, total_tok - summary_tok)
    total_reasoning = _metric_int(m, "reasoning_tokens") if m is not None else 0
    main_reasoning = max(0, total_reasoning - summary_reasoning)

    node = {
        "depth": depth,
        "agent": getattr(run, "team_name", None) or getattr(run, "agent_name", None) or "?",
        "duration_s": round((m.get("duration") if isinstance(m, dict) else getattr(m, "duration", None)) or 0.0, 2),
        "tokens": main_tok,
    }
    if main_reasoning > 0:
        node["reasoning_tokens"] = main_reasoning
    path.append(node)

    for t in getattr(run, "tools", None) or []:
        path.append({"depth": depth, "tool": t.tool_name, "args": _cut(t.tool_args or {}),
                     "result": _cut("" if t.result is None else t.result), "error": _is_tool_error(t)})
    for member in getattr(run, "member_responses", None) or []:
        _walk(member, depth + 1, path)
    if summary_tok > 0:
        sum_node = {"depth": depth + 1, "agent": "SessionSummary", "duration_s": 0.0, "tokens": summary_tok}
        if summary_reasoning > 0:
            sum_node["reasoning_tokens"] = summary_reasoning
        path.append(sum_node)


def build_trace(out, *, text: str, ctx: RunCtx, session_id: str, target: str, duration_s: float,
                error: BaseException | None = None) -> dict:
    path: list[dict] = []
    if out is not None:
        _walk(out, 0, path)
    if ctx.subagent_runs:
        path.extend(ctx.subagent_runs)
    status = getattr(out, "status", None)
    rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "user": ctx.user_id,
           "channel": ctx.channel, "session": session_id, "target": target, "request": _cut(text),
           "status": "error" if error is not None else str(getattr(status, "value", status)).lower(),
           "duration_s": round(duration_s, 2), "tokens": sum(n["tokens"] for n in path if "agent" in n),
           "path": path, "files": [f.name for f in ctx.outputs]}
    if error is not None:
        rec["error"] = _cut(f"{type(error).__name__}: {error}")
    return rec


def write_trace(s: Settings, rec: dict) -> None:
    f = s.trace_file
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.is_file() and f.stat().st_size > s.trace_max_mb * _MIB:
        os.replace(f, f.with_name(f.name + ".1"))
    with f.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def last_trace(s: Settings, user_id: str) -> dict | None:
    """Ultimo record completo dell'utente: righe troncate (anche a meta' carattere) o incomplete si saltano."""
    try:
        lines = s.trace_file.read_bytes().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("user") == user_id and _KEYS <= rec.keys():
            return rec
    return None


def format_trace(rec: dict) -> str:
    out = [f"{rec['ts'][:16]} {rec['channel']} | {rec['duration_s']:.1f}s | {rec['tokens']} token | {rec['status']}",
           f"Richiesta: {rec['request']}"]
    for n in rec["path"]:
        pad = "  " * n["depth"]
        if "agent" in n:
            extra = f", {n['reasoning_tokens']} reasoning" if n.get("reasoning_tokens") else ""
            out.append(f"{pad}{n['agent']} ({n['duration_s']:.1f}s, {n['tokens']} tok{extra})")
        else:
            out.append(f"{pad}  - {n['tool']}({n['args']}) -> {n['result']}" + (" [ERRORE]" if n["error"] else ""))
    if rec["files"]:
        out.append("File: " + ", ".join(rec["files"]))
    if rec.get("error"):
        out.append(f"Errore: {rec['error']}")
    return "\n".join(out)


def summary_line(rec: dict) -> str:
    """Riga di log a fine richiesta (canale, utente e req li aggiunge il formato del log)."""
    agents = list(dict.fromkeys(n["agent"] for n in rec["path"] if "agent" in n))
    tools = list(dict.fromkeys(n["tool"] for n in rec["path"] if "tool" in n))
    line = (f"Richiesta: target={rec['target']} esito={rec['status']} durata={rec['duration_s']:.1f}s "
            f"token={rec['tokens']} file={len(rec['files'])} percorso={' > '.join(agents) or '-'} "
            f"tool=[{', '.join(tools)}]")
    return line + (f" errore={rec['error']}" if "error" in rec else "")
