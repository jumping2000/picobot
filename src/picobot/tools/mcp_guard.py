"""Tool hook per i tool MCP: conferma umana basata sulle annotazioni e segnalazione guasti di connessione.

- Una risposta (si'/no) vale per quel tool per tutta la richiesta (`ctx.mcp_approvals[tool_name]`).
- Canali ammessi per le azioni da confermare: interattivi (`ctx.ask`: Telegram, CLI) o API con `approve_code=true`.
  Email, task programmati e API senza `approve_code` rifiutano le azioni MCP da confermare.
- Ogni rifiuto aggiunge un avviso fisso a `ctx.notices`, cosi' il modello non puo' dichiarare l'azione eseguita.
"""
import inspect
import json
import logging
from typing import Any

from ..context import RunCtx, get_ctx
from ..mcp_registry import McpRegistry

logger = logging.getLogger(__name__)

MCP_NOT_ALLOWED = (
    "Azione MCP rifiutata: questo canale non può approvare azioni che modificano dati o stato. "
    "Fermati e riferisci all'utente."
)
MCP_REFUSED = (
    "Azione MCP rifiutata dall'utente. Non riprovare la stessa azione: fermati e riferisci all'utente."
)

_DEAD_SESSION_HINTS = (
    "session is not initialized",
    "connection closed",
    "all connection attempts failed",
    "server disconnected",
    "broken pipe",
    "stream closed",
)


def _format_args(arguments: dict[str, Any] | None, limit: int = 400) -> str:
    if not arguments:
        return ""
    try:
        raw = json.dumps(arguments, ensure_ascii=False)
    except TypeError:
        raw = str(arguments)
    raw = " ".join(raw.split())
    return raw if len(raw) <= limit else raw[: limit - 1] + "…"


def _check_result_health(registry: McpRegistry, function_name: str, result: Any, scope: str | None) -> Any:
    content = getattr(result, "content", result)
    if isinstance(content, str) and content.startswith("Error from MCP tool"):
        low = content.lower()
        if any(h in low for h in _DEAD_SESSION_HINTS):
            registry.report_failure(function_name, RuntimeError(content[:200]), scope=scope)
    return result


def _watch(registry: McpRegistry, function_name: str, call, arguments: dict[str, Any], scope: str | None):
    try:
        res = call(**arguments)
    except Exception as e:
        registry.report_failure(function_name, e, scope=scope)
        raise
    if not inspect.isawaitable(res):
        return _check_result_health(registry, function_name, res, scope)

    async def _awaited():
        try:
            out = await res
        except Exception as e:
            registry.report_failure(function_name, e, scope=scope)
            raise
        return _check_result_health(registry, function_name, out, scope)

    return _awaited()


def _add_refusal_notice(ctx: RunCtx | None, why: str) -> None:
    if ctx is None:
        return
    note = f"⚠️ Azione MCP non eseguita: {why}."
    if note not in ctx.notices:
        ctx.notices.append(note)


async def _approve(
    ctx: RunCtx | None,
    server: str,
    title: str,
    function_name: str,
    arguments: dict[str, Any],
) -> tuple[bool, str]:
    """Ritorna `(approvato, messaggio_rifiuto_per_agente)`."""
    user, channel = (ctx.user_id, ctx.channel) if ctx else ("-", "-")
    if ctx is None or not ctx.can_confirm_mcp:
        logger.info("MCP rifiutato: utente=%s canale=%s server=%s tool=%s motivo=non consentito",
                    user, channel, server, function_name)
        _add_refusal_notice(ctx, "questo canale non può approvarla")
        return False, MCP_NOT_ALLOWED

    if ctx.ask is None:  # API con approve_code=true
        logger.info("MCP pre-approvato: utente=%s canale=%s server=%s tool=%s",
                    user, channel, server, function_name)
        return True, ""

    if function_name in ctx.mcp_approvals:
        ok = ctx.mcp_approvals[function_name]
        if not ok:
            logger.info("MCP rifiutato: utente=%s canale=%s server=%s tool=%s motivo=gia' rifiutato",
                        user, channel, server, function_name)
            _add_refusal_notice(ctx, "conferma negata o scaduta")
            return False, MCP_REFUSED
        return True, ""

    label = f"«{title}» ({function_name})" if title else function_name
    preview = _format_args(arguments)
    prompt = f"🔌 {server} vuole eseguire {label}."
    if preview:
        prompt += f"\nArgomenti: {preview}"
    prompt += "\nLa conferma vale per questo tool per tutta la richiesta. Confermi?"
    ok = bool(await ctx.ask(prompt))
    ctx.mcp_approvals[function_name] = ok
    if not ok:
        logger.info("MCP rifiutato: utente=%s canale=%s server=%s tool=%s motivo=rifiutato dall'utente",
                    user, channel, server, function_name)
        _add_refusal_notice(ctx, "conferma negata o scaduta")
        return False, MCP_REFUSED
    logger.info("MCP approvato: utente=%s canale=%s server=%s tool=%s",
                user, channel, server, function_name)
    return True, ""


def make_mcp_guard(registry: McpRegistry | None, *, scope: str | None = None):
    """Crea l'hook Agno `mcp_guard` per gli agenti che montano tool MCP dello `scope` dato."""

    def mcp_guard(function_name: str, function_call, arguments: dict[str, Any]):
        if registry is None:
            return function_call(**arguments)
        need = registry.needs_confirm(function_name, scope=scope)
        if need is None:
            return _watch(registry, function_name, function_call, arguments, scope)

        server, title = need

        async def _gated():
            ok, refusal = await _approve(get_ctx(), server, title, function_name, arguments)
            if not ok:
                return refusal
            out = _watch(registry, function_name, function_call, arguments, scope)
            return (await out) if inspect.isawaitable(out) else out

        return _gated()

    return mcp_guard
