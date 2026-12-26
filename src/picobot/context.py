"""Contesto del run corrente (chi chiede, su che canale, come confermare azioni rischiose).

Viaggia in un ContextVar: i tool (es. run_python) lo leggono senza dipendere da Agno.
"""
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

# (codice completo, linguaggio "python" | "node") -> l'utente conferma?
ConfirmFn = Callable[[str, str], Awaitable[bool]]
# domanda sì/no libera -> l'utente conferma?
AskFn = Callable[[str], Awaitable[bool]]


@dataclass
class OutputFile:
    path: Path
    name: str
    size: int


@dataclass
class Reply:
    text: str
    files: list[OutputFile] = field(default_factory=list)


@dataclass
class RunCtx:
    user_id: str
    channel: str                       # telegram | cli | api | email | schedule
    confirm: ConfirmFn | None = None   # human-in-the-loop interattivo (telegram, cli): una volta per richiesta
    ask: AskFn | None = None           # domanda sì/no all'utente (telegram, cli); None = nessuno a cui chiedere
    pre_approved: bool = False         # approvazione esplicita a monte (api: approve_code=true)
    outputs: list[OutputFile] = field(default_factory=list)   # file consegnati da deliver_file
    runs: int = 0                      # esecuzioni di codice approvate in questa richiesta
    code_approval: bool | None = None  # risposta a confirm (None = non ancora chiesta): vale per tutta la richiesta
    mcp_approvals: dict[str, bool] = field(default_factory=dict)   # conferma per singolo tool MCP nella richiesta
    document: Path | None = None       # documento caricato in questa richiesta (Telegram, CLI)
    document_name: str = ""
    target: str = ""                   # dove consegnare gli esiti degli schedule (chat Telegram); vuoto = user_id
    notices: list[str] = field(default_factory=list)   # avvisi fissi per l'utente (es. codice non eseguito), aggiunti alla risposta
    web_fetches: int = 0               # pagine scaricate da extract_from_webpage in questa richiesta
    web_cache: dict[tuple[str, bool], tuple[str, str, str, bool]] = field(default_factory=dict)
    subagent_runs: list[dict] = field(default_factory=list)   # run di sub-agent interni ai tool (es. WebExtractor)
    req_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])   # nei log: raggruppa le righe di una richiesta

    @property
    def can_run_code(self) -> bool:
        return self.confirm is not None or self.pre_approved

    @property
    def can_confirm_mcp(self) -> bool:
        """Azioni MCP da confermare: solo canali interattivi (ctx.ask) o API con approve_code=true (mai email/schedule)."""
        return self.ask is not None or (self.channel == "api" and self.pre_approved)


_current: ContextVar[RunCtx | None] = ContextVar("picobot_run_ctx", default=None)


def set_ctx(ctx: RunCtx | None):
    return _current.set(ctx)


def reset_ctx(token) -> None:
    _current.reset(token)


def get_ctx() -> RunCtx | None:
    return _current.get()
