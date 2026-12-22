"""Registry e supervisore dei server MCP (config/mcp_config.json).

Formato Claude Desktop + blocco opzionale `picobot` per ogni server (descrizione, istruzioni, filtri,
prefisso, policy di conferma basata sulle annotazioni MCP e scope `simple` | `complex` | `all`).
Tutte le connessioni (`connect`) e chiusure (`close`) avvengono in un unico task supervisore asyncio,
evitando errori sui cancel scope di anyio e permettendo health check, retry con backoff e `/mcp_reload`.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from agno.tools.mcp import MCPTools
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .config import Settings, expand_vars

logger = logging.getLogger(__name__)

Scope = Literal["simple", "complex", "all"]
StatusKind = Literal["connected", "down", "disabled", "collision", "invalid"]

_TRANSPORT_MAP: dict[str, Literal["stdio", "sse", "streamable-http"]] = {
    "streamable-http": "streamable-http",
    "streamablehttp": "streamable-http",
    "streamable_http": "streamable-http",
    "http": "streamable-http",
    "sse": "sse",
    "stdio": "stdio",
}
_URL_RE = re.compile(r"https?://[^\s'\"<>)\]]+", re.I)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\r?\n")
_LEADING_TAG = re.compile(r"^(?:IMPORTANT|NOTE|WARNING|TIP)\s*:\s*", re.I)


def _scopes_overlap(a: str, b: str) -> bool:
    return a == "all" or b == "all" or a == b


def _scope_matches(server_scope: str, target: str | None) -> bool:
    if target is None or target == "all":
        return True
    return server_scope == "all" or server_scope == target


def _field(obj: Any, snake: str, camel: str) -> Any:
    """Legge un attributo MCP SDK v2 (snake_case) o v1 (camelCase) senza attivare warning di deprecazione."""
    if obj is None:
        return None
    fields = getattr(type(obj), "model_fields", None)
    if fields is not None:
        if snake in fields:
            return getattr(obj, snake, None)
        if camel in fields:
            return getattr(obj, camel, None)
    return getattr(obj, snake, getattr(obj, camel, None))


def _safe_url_host(url: str) -> str:
    """Schema://host[:porta] senza userinfo, percorso, query o frammento (i path MCP possono contenere segreti)."""
    try:
        p = urlsplit(url)
        host = p.netloc.rpartition("@")[2]
        return f"{p.scheme}://{host}" + ("/..." if p.path and p.path != "/" else "")
    except ValueError:
        return "url-redatto"


def sanitize_error(text: str, secrets: list[str] | None = None) -> str:
    """Rimuove URL completi (path segreti, query, userinfo) e valori espansi da ${VAR}."""
    out = _URL_RE.sub(lambda m: _safe_url_host(m.group(0)), text)
    for sec in secrets or ():
        if sec and len(sec) >= 4:
            out = out.replace(sec, "***")
    out = " ".join(out.split())
    return out[:240]


def _first_sentence(text: str, limit: int = 120) -> str:
    cleaned = _LEADING_TAG.sub("", (text or "").strip())
    if not cleaned:
        return ""
    first = _SENTENCE_SPLIT.split(cleaned, maxsplit=1)[0].strip()
    if len(first) <= limit:
        return first
    return first[: limit - 1].rstrip() + "…"


def _truncate_instructions(text: str, limit: int) -> str:
    text = (text or "").strip()
    if not text or limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _collect_expanded_secrets(raw: Any, env: dict[str, str]) -> list[str]:
    """Raccoglie i valori delle ${VAR} referenziate in un blocco server, per oscurarli nei messaggi di errore."""
    var_re = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
    found: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            for m in var_re.finditer(v):
                val = env.get(m.group(1))
                if val:
                    found.append(val)
        elif isinstance(v, list):
            for item in v:
                walk(item)
        elif isinstance(v, dict):
            for item in v.values():
                walk(item)

    walk(raw)
    return found


class PicobotOpts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = ""
    instructions: str | None = None
    max_instructions_chars: int = Field(default=2000, ge=0)
    include_tools: list[str] | None = None
    exclude_tools: list[str] | None = None
    tool_prefix: str | None = None
    confirm: Literal["auto", "all", "none"] | list[str] = "auto"
    unannotated: Literal["trust", "confirm"] = "trust"
    scope: Scope = "all"

    @field_validator("tool_prefix")
    @classmethod
    def _clean_prefix(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip().rstrip("_")
        return cleaned or None


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = True
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    transport: str | None = None
    type: str | None = None
    timeout_seconds: int = Field(default=30, ge=1, le=600)
    picobot: PicobotOpts = Field(default_factory=PicobotOpts)

    @model_validator(mode="after")
    def _check_endpoint(self) -> "ServerConfig":
        if not self.enabled:
            return self
        has_url = bool(self.url and self.url.strip())
        has_cmd = bool(self.command and self.command.strip())
        if has_url == has_cmd:
            raise ValueError("serve 'url' (server remoto) oppure 'command' (server stdio), non entrambi")
        if has_url and not self.url.strip().lower().startswith(("http://", "https://")):
            raise ValueError("url deve iniziare con http:// o https://")
        tr = self.transport_resolved()
        if has_url and tr == "stdio":
            raise ValueError("con 'url' il transport deve essere 'streamable-http' o 'sse'")
        if has_cmd and tr != "stdio":
            raise ValueError("con 'command' il transport deve essere 'stdio'")
        return self

    def transport_resolved(self) -> Literal["stdio", "sse", "streamable-http"]:
        raw = self.transport if self.transport is not None else self.type
        if raw is not None:
            norm = _TRANSPORT_MAP.get(raw.strip().lower())
            if norm is None:
                raise ValueError(f"transport non valido: {raw!r} (ammessi: streamable-http, sse, stdio)")
            return norm
        return "streamable-http" if (self.url and self.url.strip()) else "stdio"

    def fingerprint(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class ServerStatus:
    """Fotografia pubblica di un server (sicura per /mcp e GET /v1/mcp: mai URL o segreti)."""

    name: str
    status: StatusKind
    scope: str
    tools: list[str]
    confirm_tools: list[str]
    description: str
    schema_chars: int = 0
    instructions_chars: int = 0
    raw_instructions_chars: int = 0
    last_error: str = ""
    down_since: float | None = None
    next_retry_at: float | None = None


@dataclass
class ReloadResult:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    deferred_closes: int = 0


@dataclass
class _ServerState:
    name: str
    cfg: ServerConfig
    fingerprint: str
    secrets: list[str] = field(default_factory=list)
    status: StatusKind = "down"
    tool: Any = None
    tools: list[str] = field(default_factory=list)
    confirm_map: dict[str, str] = field(default_factory=dict)  # tool_name -> titolo umano
    description: str = ""
    schema_chars: int = 0
    instructions_chars: int = 0
    raw_instructions_chars: int = 0
    last_error: str = ""
    fails: int = 0
    next_retry_mono: float = 0.0
    down_since: float | None = None


def _current_env() -> dict[str, str]:
    return {**{k: v for k, v in dotenv_values(".env").items() if v is not None}, **os.environ}


def _format_validation_error(e: ValidationError) -> str:
    err = e.errors()[0]
    loc = ".".join(str(x) for x in err.get("loc", ()))
    msg = err.get("msg", str(e))
    return f"{loc}: {msg}" if loc else msg


def _build_mcp_tool(name: str, cfg: ServerConfig, mcp_cls: Any) -> Any:
    opts = cfg.picobot
    kw: dict[str, Any] = {"name": name, "timeout_seconds": cfg.timeout_seconds}
    if opts.include_tools is not None:
        kw["include_tools"] = opts.include_tools
    if opts.exclude_tools is not None:
        kw["exclude_tools"] = opts.exclude_tools
    if opts.tool_prefix is not None:
        kw["tool_name_prefix"] = opts.tool_prefix
    if cfg.url:
        return mcp_cls(url=cfg.url, transport=cfg.transport_resolved(), headers=cfg.headers, **kw)
    command = shlex.join([cfg.command or "", *cfg.args])
    return mcp_cls(command=command, env=cfg.env, **kw)


async def _connect_tool(tool: Any) -> None:
    """Connette un MCPTools propagando l'eccezione reale (MCPTools.connect la cattura e logga l'URL in chiaro)."""
    if hasattr(tool, "_connect") and hasattr(tool, "_safe_cleanup"):
        try:
            await tool._connect()
        except Exception:
            await tool._safe_cleanup()
            raise
    else:
        await tool.connect()


async def _close_tool(tool: Any) -> None:
    if tool is None:
        return
    try:
        await tool.close()
    except Exception as e:  # noqa: BLE001
        logger.debug("MCP close: %s", e)


def _compute_schema_chars(tool: Any) -> int:
    total = 0
    for fn in (getattr(tool, "functions", None) or {}).values():
        if fn is None:
            continue
        payload = {
            "n": getattr(fn, "name", ""),
            "d": getattr(fn, "description", "") or "",
            "p": getattr(fn, "parameters", None) or {},
        }
        try:
            total += len(json.dumps(payload, ensure_ascii=False))
        except TypeError:
            total += len(str(payload))
    return total


async def _inspect_server(name: str, cfg: ServerConfig, tool: Any) -> tuple[str, str, int, int, dict[str, str]]:
    """Legge istruzioni, descrizione e annotazioni MCP dal server connesso e calcola i tool da confermare."""
    opts = cfg.picobot
    sess = getattr(tool, "session", None)
    handshake_instr = (getattr(sess, "instructions", None) or "") if sess is not None else ""
    source_instr = opts.instructions if opts.instructions is not None else handshake_instr
    raw_len = len(source_instr.strip())
    final_instr = _truncate_instructions(source_instr, opts.max_instructions_chars)
    if final_instr:
        tool.instructions = f"[MCP '{name}']\n{final_instr}"
        tool.add_instructions = True

    desc = opts.description.strip()[:160] or _first_sentence(source_instr) or name

    # Annotazioni MCP per calcolare confirm_map sui soli tool effettivamente esposti
    exposed = list((getattr(tool, "functions", None) or {}).keys())
    prefix = f"{opts.tool_prefix}_" if opts.tool_prefix else ""
    raw_by_exposed: dict[str, Any] = {}
    if sess is not None and hasattr(sess, "list_tools"):
        try:
            listed = await sess.list_tools()
            items = listed if isinstance(listed, list) else getattr(listed, "tools", [])
            for item in items:
                raw_name = getattr(item, "name", "")
                raw_by_exposed[prefix + raw_name] = item
        except Exception as e:  # noqa: BLE001
            logger.debug("MCP list_tools per annotazioni su '%s' fallito: %s", name, e)

    confirm_map: dict[str, str] = {}
    policy = opts.confirm
    for fn_name in exposed:
        raw_item = raw_by_exposed.get(fn_name)
        raw_name = fn_name[len(prefix):] if prefix and fn_name.startswith(prefix) else fn_name
        annot = getattr(raw_item, "annotations", None) if raw_item is not None else None
        title = (_field(annot, "title", "title") or "") if annot is not None else ""
        if policy == "none":
            need = False
        elif policy == "all":
            need = True
        elif isinstance(policy, list):
            need = fn_name in policy or raw_name in policy
        else:  # "auto"
            ro = _field(annot, "read_only_hint", "readOnlyHint")
            destr = _field(annot, "destructive_hint", "destructiveHint")
            if destr is True or ro is False:
                need = True
            elif ro is True:
                need = False
            elif ro is None and destr is None:
                need = opts.unannotated == "confirm"
            else:
                need = False
        if need:
            confirm_map[fn_name] = str(title).strip()

    return desc, final_instr, len(final_instr), raw_len, confirm_map


def _is_connection_error(exc: BaseException) -> bool:
    """Riconosce errori di trasporto/sessione MCP (distinti da errori applicativi dei singoli tool)."""
    if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError, EOFError, OSError)):
        return True
    cls_names = {c.__name__ for c in type(exc).__mro__}
    if cls_names & {"TransportError", "ConnectError", "NetworkError", "RemoteProtocolError",
                    "ClosedResourceError", "BrokenResourceError", "McpError"}:
        return True
    msg = str(exc).lower()
    return any(k in msg for k in ("session is not initialized", "connection closed", "all connection attempts failed",
                                  "server disconnected", "broken pipe", "stream closed"))


class McpRegistry:
    """Stato e supervisore dei server MCP. Sicuro da interrogare dagli agenti; connect/close in un solo task."""

    def __init__(self, s: Settings, *, mcp_cls: Any = MCPTools, idle_wait_s: float = 5.0):
        self.s = s
        self._mcp_cls = mcp_cls
        self._idle_wait_s = idle_wait_s
        self._states: dict[str, _ServerState] = {}
        self._static_tools: list[Any] | None = None   # usato solo da McpRegistry.from_tools nei test
        self._retired: list[Any] = []
        self._active_requests = 0
        self._idle_event = asyncio.Event()
        self._idle_event.set()
        self._cmd_q: asyncio.Queue[tuple[str, Any]] | None = None
        self._task: asyncio.Task | None = None
        self.version: int = 0

    @classmethod
    def from_tools(cls, s: Settings, tools: list[Any]) -> "McpRegistry":
        """Costruisce un registry statico da una lista di tool/MCPTools (retrocompatibilita' per i test)."""
        reg = cls(s)
        reg._static_tools = list(tools)
        if reg._static_tools:
            reg.version = 1
        return reg

    # -- ciclo di vita e richieste in corso -------------------------------------------
    async def start(self) -> None:
        if self._static_tools is not None or self._task is not None:
            return
        self._cmd_q = asyncio.Queue()
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(self._supervisor_loop(ready), name="picobot-mcp-supervisor")
        await ready

    async def stop(self) -> None:
        if self._task is None or self._cmd_q is None:
            return
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        await self._cmd_q.put(("stop", done))
        try:
            await done
        finally:
            await self._task
            self._task = None
            self._cmd_q = None

    async def reload(self) -> ReloadResult:
        if self._task is None or self._cmd_q is None:
            raise RuntimeError("McpRegistry non avviato")
        fut: asyncio.Future[ReloadResult] = asyncio.get_running_loop().create_future()
        await self._cmd_q.put(("reload", fut))
        return await fut

    async def check_now(self) -> None:
        """Forza subito un giro di health-check / retry nel supervisore (utile anche nei test)."""
        if self._task is None or self._cmd_q is None:
            return
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        await self._cmd_q.put(("check_all", fut))
        await fut

    def request_started(self) -> None:
        self._active_requests += 1
        self._idle_event.clear()

    def request_finished(self) -> None:
        if self._active_requests > 0:
            self._active_requests -= 1
        if self._active_requests == 0:
            self._idle_event.set()
            if self._retired and self._cmd_q is not None:
                self._cmd_q.put_nowait(("drain_retired", None))

    # -- query per agenti, prompt, guard e canali -------------------------------------
    def has_configured(self, scope: Scope | None = None) -> bool:
        """True se almeno un server abilitato e valido copre `scope` (anche se ora e' giu')."""
        if self._static_tools is not None:
            return bool(self._static_tools)
        return any(
            st.status not in ("disabled", "invalid") and _scope_matches(st.cfg.picobot.scope, scope)
            for st in self._states.values()
        )

    def configured_count(self) -> int:
        if self._static_tools is not None:
            return len(self._static_tools)
        return sum(1 for st in self._states.values() if st.status != "disabled")

    def connected_count(self) -> int:
        if self._static_tools is not None:
            return len(self._static_tools)
        return sum(1 for st in self._states.values() if st.status == "connected")

    def tools_for(self, scope: Literal["simple", "complex"]) -> list[Any]:
        if self._static_tools is not None:
            return list(self._static_tools)
        return [
            st.tool
            for st in self._states.values()
            if st.status == "connected" and st.tool is not None and _scope_matches(st.cfg.picobot.scope, scope)
        ]

    def catalog(self, scope: Literal["simple", "complex"] | None = None) -> list[tuple[str, str]]:
        """Elenco `(nome, descrizione)` dei soli server connessi che coprono `scope`."""
        if self._static_tools is not None:
            out = []
            for t in self._static_tools:
                n = getattr(t, "name", getattr(t, "__name__", "mcp"))
                out.append((n, n))
            return out
        return [
            (st.name, st.description or st.name)
            for st in self._states.values()
            if st.status == "connected" and _scope_matches(st.cfg.picobot.scope, scope)
        ]

    def needs_confirm(self, tool_name: str, scope: str | None = None) -> tuple[str, str] | None:
        """`(server_name, titolo)` se `tool_name` richiede conferma umana, altrimenti `None`."""
        if self._static_tools is not None:
            return None
        for st in self._states.values():
            if st.status == "connected" and _scope_matches(st.cfg.picobot.scope, scope):
                if tool_name in st.confirm_map:
                    return st.name, st.confirm_map[tool_name]
        return None

    def is_mcp_tool(self, tool_name: str, scope: str | None = None) -> str | None:
        if self._static_tools is not None:
            return None
        for st in self._states.values():
            if st.status == "connected" and _scope_matches(st.cfg.picobot.scope, scope):
                if tool_name in st.tools:
                    return st.name
        return None

    def report_failure(self, tool_name: str, exc: BaseException, scope: str | None = None) -> None:
        if not _is_connection_error(exc) or self._cmd_q is None:
            return
        srv = self.is_mcp_tool(tool_name, scope=scope)
        if srv is not None:
            self._cmd_q.put_nowait(("check_one", srv))

    def status(self) -> list[ServerStatus]:
        now_wall = time.time()
        now_mono = time.monotonic()
        out: list[ServerStatus] = []
        for st in self._states.values():
            retry_at = None
            if st.status == "down" and st.next_retry_mono > 0:
                retry_at = now_wall + max(0.0, st.next_retry_mono - now_mono)
            out.append(ServerStatus(
                name=st.name,
                status=st.status,
                scope=st.cfg.picobot.scope,
                tools=list(st.tools),
                confirm_tools=sorted(st.confirm_map),
                description=st.description or st.cfg.picobot.description or st.name,
                schema_chars=st.schema_chars,
                instructions_chars=st.instructions_chars,
                raw_instructions_chars=st.raw_instructions_chars,
                last_error=st.last_error,
                down_since=st.down_since,
                next_retry_at=retry_at,
            ))
        return out

    # -- lettura config e gestione stato (eseguiti SOLO nel task supervisore) ---------
    def _parse_config_file(self) -> dict[str, _ServerState] | None:
        """Legge mcp_config.json. Ritorna `None` se il JSON stesso e' illeggibile/malformato, `{}` se assente."""
        path = self.s.mcp_config_path
        if not path.exists():
            logger.info("MCP: nessun file %s, salto.", path)
            return {}
        try:
            raw_root = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            logger.error("MCP: config non valida (%s): %s", path, e)
            return None
        if not isinstance(raw_root, dict):
            logger.error("MCP: config non valida (%s): la radice deve essere un oggetto JSON", path)
            return None
        servers = raw_root.get("mcpServers", {})
        if not isinstance(servers, dict):
            logger.error("MCP: config non valida (%s): 'mcpServers' deve essere un oggetto", path)
            return None

        env = _current_env()
        parsed: dict[str, _ServerState] = {}
        for name, raw_cfg in servers.items():
            if not isinstance(raw_cfg, dict):
                msg = "la configurazione del server deve essere un oggetto"
                logger.warning("MCP: server '%s' config non valida, salto: %s", name, msg)
                parsed[name] = _ServerState(name=name, cfg=ServerConfig(enabled=False), fingerprint="invalid",
                                            status="invalid", last_error=msg)
                continue
            if raw_cfg.get("enabled", True) is False:
                logger.info("MCP: server '%s' disabilitato (enabled=false), salto.", name)
                cfg = ServerConfig(enabled=False)
                parsed[name] = _ServerState(name=name, cfg=cfg, fingerprint="disabled", status="disabled")
                continue
            secrets = _collect_expanded_secrets(raw_cfg, env)
            try:
                expanded = expand_vars(raw_cfg, env)
            except ValueError as e:
                msg = sanitize_error(str(e), secrets)
                logger.warning("MCP: server '%s' non disponibile, salto: %s", name, msg)
                parsed[name] = _ServerState(name=name, cfg=ServerConfig(enabled=False), fingerprint=f"invalid:{msg}",
                                            secrets=secrets, status="invalid", last_error=msg)
                continue
            try:
                cfg = ServerConfig.model_validate(expanded)
            except ValidationError as e:
                msg = sanitize_error(_format_validation_error(e), secrets)
                logger.warning("MCP: server '%s' config non valida, salto: %s", name, msg)
                parsed[name] = _ServerState(name=name, cfg=ServerConfig(enabled=False), fingerprint=f"invalid:{msg}",
                                            secrets=secrets, status="invalid", last_error=msg)
                continue
            parsed[name] = _ServerState(name=name, cfg=cfg, fingerprint=cfg.fingerprint(), secrets=secrets)
        return parsed

    def _find_collision(self, candidate: _ServerState, exposed: list[str]) -> tuple[str, list[str]] | None:
        cand_set = set(exposed)
        for other in self._states.values():
            if other.name == candidate.name or other.status != "connected":
                continue
            if not _scopes_overlap(candidate.cfg.picobot.scope, other.cfg.picobot.scope):
                continue
            shared = sorted(cand_set & set(other.tools))
            if shared:
                return other.name, shared
        return None

    def _mark_down(self, st: _ServerState, err: str) -> None:
        st.status = "down"
        st.tool = None
        st.tools = []
        st.confirm_map = {}
        st.schema_chars = 0
        st.instructions_chars = 0
        st.raw_instructions_chars = 0
        st.fails += 1
        base = float(self.s.mcp_health_interval_s)
        delay = min(base * (2 ** (st.fails - 1)), float(self.s.mcp_retry_max_s))
        st.next_retry_mono = time.monotonic() + delay
        if st.down_since is None:
            st.down_since = time.time()
        st.last_error = sanitize_error(err, st.secrets)

    async def _retire_or_close(self, tool: Any) -> bool:
        """Chiude subito `tool` se non ci sono richieste attive (attendendo fino a idle_wait_s), altrimenti rimanda."""
        if tool is None:
            return False
        if not self._idle_event.is_set():
            try:
                await asyncio.wait_for(self._idle_event.wait(), timeout=self._idle_wait_s)
            except asyncio.TimeoutError:
                self._retired.append(tool)
                return True
        await _close_tool(tool)
        return False

    async def _drain_retired(self) -> None:
        if not self._idle_event.is_set() or not self._retired:
            return
        pending, self._retired = self._retired, []
        for t in pending:
            await _close_tool(t)

    async def _connect_state(self, st: _ServerState, *, is_reconnect: bool = False) -> bool:
        """Prova a connettere `st`. Ritorna True se lo stato visibile agli agenti e' cambiato."""
        was_connected = st.status == "connected"
        if st.tool is not None:
            await self._retire_or_close(st.tool)
            st.tool = None
        tool = None
        try:
            tool = _build_mcp_tool(st.name, st.cfg, self._mcp_cls)
            await _connect_tool(tool)
            exposed = list((getattr(tool, "functions", None) or {}).keys())
            if not exposed:
                raise RuntimeError("nessun tool esposto (connessione fallita?)")
            collision = self._find_collision(st, exposed)
            if collision is not None:
                other_name, shared = collision
                await _close_tool(tool)
                st.status = "collision"
                st.tools = []
                st.confirm_map = {}
                st.last_error = f"collisione tool {shared} con '{other_name}'"
                logger.warning("MCP: server '%s' saltato per collisione sui tool %s col server '%s' "
                               "(usa picobot.tool_prefix o exclude_tools).", st.name, shared, other_name)
                return was_connected
            desc, _, instr_len, raw_len, confirm_map = await _inspect_server(st.name, st.cfg, tool)
            st.tool = tool
            st.tools = exposed
            st.confirm_map = confirm_map
            st.description = desc
            st.schema_chars = _compute_schema_chars(tool)
            st.instructions_chars = instr_len
            st.raw_instructions_chars = raw_len
            st.status = "connected"
            st.fails = 0
            st.next_retry_mono = 0.0
            st.down_since = None
            st.last_error = ""
            verb = "riconnesso" if is_reconnect else "connesso"
            logger.info(
                "MCP: server '%s' %s (%d tool, schema ~%.1fk car., istruzioni %d/%d car., scope=%s, conferma=%d tool).",
                st.name, verb, len(exposed), st.schema_chars / 1000.0, instr_len, raw_len,
                st.cfg.picobot.scope, len(confirm_map),
            )
            return True
        except Exception as e:  # noqa: BLE001
            if tool is not None:
                await _close_tool(tool)
            err = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            self._mark_down(st, err)
            logger.warning("MCP: server '%s' non disponibile, salto: %s", st.name, st.last_error)
            return was_connected

    async def _initial_load(self) -> None:
        parsed = self._parse_config_file()
        if not parsed:
            self._states = {}
            return
        self._states = parsed
        changed = False
        for st in self._states.values():
            if st.status in ("disabled", "invalid"):
                continue
            if await self._connect_state(st):
                changed = True
        if changed or self.has_configured():
            self.version += 1

    async def _health_pass(self, only_server: str | None = None) -> None:
        await self._drain_retired()
        now = time.monotonic()
        bumped = False
        for st in list(self._states.values()):
            if only_server is not None and st.name != only_server:
                continue
            if st.status == "connected" and st.tool is not None:
                is_alive_fn = getattr(st.tool, "is_alive", None)
                alive = True
                if callable(is_alive_fn):
                    try:
                        alive = bool(await asyncio.wait_for(
                            is_alive_fn(), timeout=min(float(st.cfg.timeout_seconds), 10.0)
                        ))
                    except Exception:  # noqa: BLE001
                        alive = False
                if not alive:
                    logger.warning("MCP: server '%s' non risponde al ping, riconnessione...", st.name)
                    await self._connect_state(st, is_reconnect=True)
                    bumped = True
            elif st.status == "down" and (only_server is not None or now >= st.next_retry_mono):
                if await self._connect_state(st, is_reconnect=True):
                    bumped = True
        if bumped:
            self.version += 1

    async def _do_reload(self) -> ReloadResult:
        await self._drain_retired()
        parsed = self._parse_config_file()
        if parsed is None:
            raise ValueError(f"File {self.s.mcp_config_path} non valido: configurazione MCP precedente mantenuta.")
        res = ReloadResult()
        old_states = self._states
        new_states: dict[str, _ServerState] = {}

        # 1. Chiudi i server rimossi o modificati
        for old_name, old_st in old_states.items():
            if old_name not in parsed:
                res.removed.append(old_name)
                if old_st.tool is not None:
                    if await self._retire_or_close(old_st.tool):
                        res.deferred_closes += 1
                    old_st.tool = None
            else:
                new_st = parsed[old_name]
                if new_st.fingerprint != old_st.fingerprint:
                    res.changed.append(old_name)
                    if old_st.tool is not None:
                        if await self._retire_or_close(old_st.tool):
                            res.deferred_closes += 1
                        old_st.tool = None
                else:
                    res.unchanged.append(old_name)

        # 2. Costruisci la nuova mappa mantenendo le connessioni gia' vive e invariate
        for name, new_st in parsed.items():
            old_st = old_states.get(name)
            if old_st is None:
                res.added.append(name)
                new_states[name] = new_st
            elif new_st.fingerprint == old_st.fingerprint and old_st.status == "connected":
                new_states[name] = old_st
            else:
                new_states[name] = new_st

        self._states = new_states

        # 3. Connetti aggiunti, cambiati e quelli invariati ma precedentemente down/collision
        for name, st in self._states.items():
            if st.status in ("connected", "disabled", "invalid"):
                continue
            await self._connect_state(st, is_reconnect=name in res.unchanged or name in res.changed)

        self.version += 1
        return res

    async def _close_all(self) -> None:
        for st in self._states.values():
            if st.tool is not None:
                await _close_tool(st.tool)
                st.tool = None
        pending, self._retired = self._retired, []
        for t in pending:
            await _close_tool(t)

    async def _supervisor_loop(self, ready: asyncio.Future[None]) -> None:
        assert self._cmd_q is not None
        try:
            await self._initial_load()
        except Exception as e:  # noqa: BLE001
            logger.exception("MCP: errore inatteso nel caricamento iniziale: %s", e)
        if not ready.done():
            ready.set_result(None)

        while True:
            try:
                cmd, arg = await asyncio.wait_for(self._cmd_q.get(), timeout=float(self.s.mcp_health_interval_s))
            except asyncio.TimeoutError:
                await self._health_pass()
                continue

            if cmd == "stop":
                await self._close_all()
                if arg is not None and not arg.done():
                    arg.set_result(None)
                return
            elif cmd == "drain_retired":
                await self._drain_retired()
            elif cmd == "check_one":
                await self._health_pass(only_server=str(arg))
            elif cmd == "check_all":
                try:
                    await self._health_pass()
                finally:
                    if arg is not None and not arg.done():
                        arg.set_result(None)
            elif cmd == "reload":
                fut: asyncio.Future[ReloadResult] = arg
                try:
                    res = await self._do_reload()
                    if not fut.done():
                        fut.set_result(res)
                except Exception as e:  # noqa: BLE001
                    if not fut.done():
                        fut.set_exception(e)


async def connect_once(path: Path, *, mcp_cls: Any = MCPTools) -> list[Any]:
    """Caricamento one-shot senza supervisore (usato dal wrapper retrocompatibile `load_mcp_tools`)."""
    s = Settings(mcp_config_path=path)
    reg = McpRegistry(s, mcp_cls=mcp_cls)
    parsed = reg._parse_config_file()
    if not parsed:
        return []
    reg._states = parsed
    connected: list[Any] = []
    for st in reg._states.values():
        if st.status in ("disabled", "invalid"):
            continue
        await reg._connect_state(st)
        if st.status == "connected" and st.tool is not None:
            connected.append(st.tool)
    return connected
