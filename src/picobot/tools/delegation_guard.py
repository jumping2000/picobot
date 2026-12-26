"""Hook deterministico che corregge gli ID errati in `delegate_task_to_member` prima che Agno fallisca.

Motivo: in Agno 3.1.10 `_find_member_by_id` e' case-sensitive ed esatto, mentre il prompt `<team_members>`
del Router mostra anche i sotto-membri annidati per `name` (es. `Web`, `Researcher`). Un modello economico
passa facilmente `"Web"`, `"SimpleTeam"` o piccoli refusi (`"simpletam"`), sprecando interi giri LLM.
"""
from __future__ import annotations

import difflib
import logging
import re
from collections.abc import Callable

logger = logging.getLogger("picobot.tools")

_SPLIT_RE = re.compile(r"[./:]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")


def _clean(value: str) -> str:
    return _NON_ALNUM_RE.sub("", value.lower())


def resolve_member_id(
    raw: str,
    valid_ids: set[str],
    aliases: dict[str, str] | None = None,
) -> str:
    """Risolve `raw` su uno degli ID in `valid_ids` (alias, case-insensitive, prefissi, refusi)."""
    if not isinstance(raw, str) or not raw.strip() or raw in valid_ids or not valid_ids:
        return raw

    lookup: dict[str, str] = {}
    for k, target in (aliases or {}).items():
        if target in valid_ids:
            lookup[_clean(k)] = target
    for vid in valid_ids:
        lookup[_clean(vid)] = vid

    norm = _clean(raw)
    if norm in lookup:
        return lookup[norm]

    if _SPLIT_RE.search(raw):
        parts = [_clean(p) for p in _SPLIT_RE.split(raw) if _clean(p)]
        if parts:
            # Sul Router "simpleteam.web" -> primo segmento ("simpleteam");
            # su SimpleTeam "SimpleTeam.Web" -> ultimo segmento ("web").
            if parts[0] in lookup:
                return lookup[parts[0]]
            if parts[-1] in lookup:
                return lookup[parts[-1]]

    matches = difflib.get_close_matches(norm, list(lookup.keys()), n=1, cutoff=0.75)
    if matches:
        return lookup[matches[0]]
    return raw


def make_delegation_guard(
    valid_ids_fn: Callable[[], set[str]],
    aliases: dict[str, str] | None = None,
):
    """Hook Agno per `Team.tool_hooks`: normalizza `arguments['member_id']` in modo trasparente.

    NON avvolgere `function_call(**arguments)` in `async def`: in Agno 3.1.10 `adelegate_task_to_member`
    e' un generatore asincrono, quindi il valore va restituito invariato.
    Va tenuto per PRIMO in `tool_hooks`: `execute_entrypoint_async` di Agno rilegge `self.arguments`
    (il riferimento ricevuto solo dall'hook piu' esterno) ignorando eventuali copie `**kwargs`.
    """
    def delegation_guard(function_name: str, function_call, arguments: dict):
        if function_name == "delegate_task_to_member" and isinstance(arguments, dict) and "member_id" in arguments:
            raw = arguments.get("member_id")
            resolved = resolve_member_id(raw, valid_ids_fn(), aliases)
            if resolved != raw:
                logger.info("Delega corretta: member_id %r -> %r", raw, resolved)
                arguments["member_id"] = resolved
        return function_call(**arguments)

    return delegation_guard
