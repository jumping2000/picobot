"""Specialisti economici + ComplexTeam (costoso, solo per task complessi)."""
from datetime import datetime
from zoneinfo import ZoneInfo

from agno.agent import Agent
from agno.compression.manager import CompressionManager
from agno.team import Team
from agno.team._messages import get_member_id
from agno.team.mode import TeamMode
from agno.tools.yfinance import YFinanceTools

from . import prompts
from .config import Settings
from .logs import log_tool_call
from .mcp_registry import McpRegistry
from .models import make_model
from .skills import SkillRegistry
from .storage import make_entity_lookup_tools, make_leader_context_kw, make_learning_view
from .tools.delegation_guard import make_delegation_guard
from .tools.documents import make_read_tools
from .tools.email import make_email_tools
from .tools.files import make_file_tools, make_text_tools
from .tools.mcp_guard import make_mcp_guard
from .tools.sandbox import make_code_tools, make_node_tools, make_skill_script_tools
from .tools.web_extractor import make_web_extract_tools
from .tools.websearch import make_web_tools

SIMPLE_BASE_ROLE = (
    "Compiti rapidi ed economici: quotazioni e dati di mercato, ricerche web, piccoli programmi Python, file di testo."
)
COMPLEX_BASE_ROLE = (
    "Task complessi multi-step (ricerca approfondita + analisi + report) e creazione di documenti "
    "Word/PowerPoint/Excel con le skill installate. Costoso: usalo solo se necessario."
)


def _yf() -> YFinanceTools:
    return YFinanceTools(
        enable_stock_price=True,
        enable_company_info=True,
        enable_historical_prices=True,
        enable_analyst_recommendations=True,
        enable_company_news=True,
    )


GIORNI = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")
MESI = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre",
        "novembre", "dicembre")


def dated(s: Settings, instructions: list[str]):
    """Istruzioni con data e ora correnti (nel fuso TIMEZONE) in testa: senza, il modello usa la data del suo
    addestramento e, per sapere che giorno e', esegue codice (con richiesta di conferma all'utente).
    Agno richiama la funzione a ogni richiesta; add_datetime_to_context la metterebbe in fondo al prompt dei team,
    dopo membri, memorie e riassunto, in inglese e senza giorno della settimana."""
    def build() -> list[str]:
        now = datetime.now(ZoneInfo(s.timezone))
        return [f"Oggi è {GIORNI[now.weekday()]} {now.day} {MESI[now.month - 1]} {now.year}, ore {now:%H:%M} "
                f"({s.timezone}). Usa questa data per 'oggi', 'ieri', 'domani' e nelle ricerche.", *instructions]
    return build


def _view(s: Settings, db) -> dict:
    """Profilo ed entita' in sola lettura: Agno inizializza il learning solo se l'agente ha anche `db`."""
    if db is None or not s.enable_learning:
        return {}
    return {"db": db, "learning": make_learning_view(s, db), "add_learnings_to_context": True}


def _compression_kw(s: Settings) -> dict:
    if not s.compress_tool_results:
        return {}
    return {"compress_tool_results": True, "compression_manager": CompressionManager(model=make_model(s))}


def coerce_mcp(s: Settings, mcp: McpRegistry | list | None = None, mcp_tools: list | None = None) -> McpRegistry | None:
    """Accetta sia un `McpRegistry` sia una lista di tool (`mcp_tools`, usata nei test)."""
    source = mcp if mcp is not None else mcp_tools
    if source is None:
        return None
    if isinstance(source, McpRegistry):
        return source
    return McpRegistry.from_tools(s, list(source))


def integrations_role(catalog: list[tuple[str, str]]) -> str:
    if not catalog:
        return "Servizi esterni MCP (nessun servizio connesso al momento)."
    return "Usa i servizi esterni collegati (MCP): " + prompts.format_mcp_catalog(catalog) + "."


def simple_team_role(catalog: list[tuple[str, str]]) -> str:
    if not catalog:
        return SIMPLE_BASE_ROLE
    names = ", ".join(n for n, _ in catalog)
    return f"{SIMPLE_BASE_ROLE[:-1]}, servizi esterni MCP ({names})."


def complex_team_role(catalog: list[tuple[str, str]]) -> str:
    if not catalog:
        return COMPLEX_BASE_ROLE
    names = ", ".join(n for n, _ in catalog)
    return f"{COMPLEX_BASE_ROLE} Dispone anche dei servizi MCP ({names})."


def build_finance(s: Settings, db=None) -> Agent:
    return Agent(
        name="Finance",
        role="Quotazioni, storico prezzi, fondamentali e news di titoli/ETF/crypto via yfinance.",
        model=make_model(s), tools=[_yf()], instructions=dated(s, [prompts.FINANCE]), **_view(s, db),
        tool_call_limit=s.agent_max_tool_calls,
        tool_hooks=[log_tool_call],
    )


def build_web(s: Settings) -> Agent:
    return Agent(
        name="Web",
        role="Cerca informazioni e notizie aggiornate sul web ed estrae dati mirati dalle pagine.",
        model=make_model(s), tools=[*make_web_tools(s), *make_web_extract_tools(s)],
        instructions=dated(s, [prompts.WEB]), tool_call_limit=s.agent_max_tool_calls,
        tool_hooks=[log_tool_call],
    )


def _mail(s: Settings, mailbox, record_mail) -> list:
    return make_email_tools(s, mailbox, record_mail) if mailbox is not None else []


def build_coder(s: Settings, mailbox=None, record_mail=None) -> Agent:
    return Agent(
        name="Coder",
        role="Scrive piccoli programmi Python (eseguiti solo con conferma umana) e file di testo; consegna i file.",
        model=make_model(s),
        tools=[*make_code_tools(s), *make_text_tools(s), *make_file_tools(s), *_mail(s, mailbox, record_mail)],
        instructions=dated(s, [prompts.CODER]), tool_call_limit=s.agent_max_tool_calls,
        tool_hooks=[log_tool_call],
    )


def build_integrations(s: Settings, reg: McpRegistry, db=None) -> Agent:
    cat = reg.catalog("simple")
    return Agent(
        name="Integrations",
        role=integrations_role(cat),
        model=make_model(s),
        tools=reg.tools_for("simple"),
        instructions=dated(s, [prompts.INTEGRATIONS]),
        tool_call_limit=s.agent_max_tool_calls,
        tool_hooks=[log_tool_call, make_mcp_guard(reg, scope="simple")],
        **_view(s, db),
    )


def build_simple_team(s: Settings, db=None, mailbox=None, record_mail=None,
                      mcp: McpRegistry | list | None = None, *, mcp_tools: list | None = None) -> Team:
    """Compiti rapidi sul modello economico: ricerche, quotazioni, piccoli programmi, file di testo e servizi MCP."""
    reg = coerce_mcp(s, mcp, mcp_tools)
    learn_db = db if s.enable_learning else None
    members = [build_web(s), build_finance(s, learn_db), build_coder(s, mailbox, record_mail)]
    cat = reg.catalog("simple") if reg is not None else []
    if reg is not None and reg.has_configured("simple"):
        members.append(build_integrations(s, reg, learn_db))
    team = Team(
        name="SimpleTeam",
        role=simple_team_role(cat),
        mode=TeamMode.coordinate, model=make_model(s),
        members=members,
        tools=make_entity_lookup_tools(s, db),
        max_iterations=s.team_max_iterations,
        tool_call_limit=max(4, s.team_max_iterations + 2),
        instructions=dated(s, prompts.simple_leader_instructions(cat)),
        tool_hooks=[log_tool_call], **make_leader_context_kw(s, db), **_compression_kw(s),
    )
    team.tool_hooks = [
        make_delegation_guard(lambda t=team: {mid for m in t.members if (mid := get_member_id(m))}),
        log_tool_call,
    ]
    return team


def build_complex_team(s: Settings, registry: SkillRegistry | None = None,
                       mcp: McpRegistry | list | None = None,
                       db=None, mailbox=None, record_mail=None, *,
                       mcp_tools: list | None = None) -> Team:
    """Leader + Researcher, Analyst, Writer, (Critic), tutti sul modello forte, con skill.
    I tool MCP (scope `complex` o `all`) vanno solo a Researcher e Analyst, mai a Writer o Critic."""
    strong = lambda: make_model(s, strong=True)  # noqa: E731
    reg = coerce_mcp(s, mcp, mcp_tools)
    # `is not None`, mai un test di verita': un catalogo vuoto va collegato comunque (skill aggiunte dopo l'avvio)
    skills = registry.skills if registry is not None and registry.skills is not None else None
    mcp_list = reg.tools_for("complex") if reg is not None else []
    cat = reg.catalog("complex") if reg is not None else []
    mcp_hooks = [log_tool_call, make_mcp_guard(reg, scope="complex")] if reg is not None else [log_tool_call]
    read = make_read_tools(s)
    scripts = make_skill_script_tools(s, registry) if skills is not None else []   # script delle skill nel sandbox

    researcher_base = [*make_web_tools(s), *make_web_extract_tools(s)]
    analyst_base = [_yf(), *make_code_tools(s), *make_node_tools(s), *scripts, *read]

    researcher = Agent(
        name="Researcher", role="Ricerca web approfondita con fonti.", model=strong(),
        tools=[*researcher_base, *mcp_list], skills=skills,
        instructions=dated(s, [prompts.RESEARCHER]), tool_call_limit=s.agent_max_tool_calls,
        tool_hooks=mcp_hooks,
    )
    researcher._picobot_base_tools = researcher_base  # type: ignore[attr-defined]

    analyst = Agent(
        name="Analyst", role="Ragiona, analizza e calcola (dati di mercato, codice, grafici); passa il materiale al Writer.",
        model=strong(), tools=[*analyst_base, *mcp_list],
        skills=skills, instructions=dated(s, [prompts.ANALYST]), tool_call_limit=s.agent_max_tool_calls,
        tool_hooks=mcp_hooks,
    )
    analyst._picobot_base_tools = analyst_base  # type: ignore[attr-defined]

    writer = Agent(
        name="Writer", role="Scrive, formatta e produce il risultato finale (testo, Word, PowerPoint, Excel) e lo consegna.",
        model=strong(),
        tools=[*make_text_tools(s), *make_code_tools(s), *make_node_tools(s), *scripts, *make_file_tools(s),
               *_mail(s, mailbox, record_mail), *read],
        skills=skills, instructions=dated(s, [prompts.WRITER]), tool_call_limit=s.agent_max_tool_calls,
        tool_hooks=[log_tool_call],
    )
    members = [researcher, analyst, writer]
    if s.enable_critic:
        members.append(Agent(name="Critic", role="Revisiona la bozza: allucinazioni e dati senza fonte.",
                             model=strong(), tools=[], skills=skills, instructions=dated(s, [prompts.CRITIC]),
                             tool_call_limit=min(4, s.agent_max_tool_calls),
                             tool_hooks=[log_tool_call]))
    team = Team(
        name="ComplexTeam",
        role=complex_team_role(cat),
        mode=TeamMode.coordinate, model=strong(), members=members, skills=skills,
        tools=make_entity_lookup_tools(s, db),
        share_member_interactions=True,
        max_iterations=s.team_max_iterations,
        tool_call_limit=5 + 2 * s.team_max_iterations,
        instructions=dated(
            s,
            prompts.complex_leader_instructions(
                cat, enable_critic=s.enable_critic, max_revisions=s.team_max_iterations
            ),
        ),
        tool_hooks=[log_tool_call], **make_leader_context_kw(s, db), **_compression_kw(s),
    )
    team.tool_hooks = [
        make_delegation_guard(lambda t=team: {mid for m in t.members if (mid := get_member_id(m))}),
        log_tool_call,
    ]
    return team
