"""Router: Team coordinate su modello economico. Risponde da solo alle domande semplici
(1 sola chiamata LLM) e delega agli specialisti solo quando serve."""
from agno.team import Team
from agno.team.mode import TeamMode

from . import prompts
from .agents import (
    build_complex_team,
    build_integrations,
    build_simple_team,
    coerce_mcp,
    complex_team_role,
    dated,
    integrations_role,
    simple_team_role,
)
from .config import Settings
from .logs import log_tool_call
from .mcp_registry import McpRegistry
from .models import make_model
from .scheduler import Scheduler
from .skills import SkillRegistry
from .storage import make_db, make_learning, make_memory_manager, make_summary_manager
from .tools.delegation_guard import make_delegation_guard
from .tools.documents import make_summary_tools
from .tools.email import make_email_tools
from .tools.mcp_guard import make_mcp_guard
from .tools.schedule import make_schedule_tools

ROUTER_ALIASES: dict[str, str] = {
    "web": "simpleteam",
    "finance": "simpleteam",
    "coder": "simpleteam",
    "integrations": "simpleteam",
    "simple": "simpleteam",
    "researcher": "complexteam",
    "analyst": "complexteam",
    "writer": "complexteam",
    "critic": "complexteam",
    "complex": "complexteam",
}


def build_router(s: Settings, registry: SkillRegistry | None = None,
                 mcp: McpRegistry | list | None = None,
                 doc_flow=None, scheduler: Scheduler | None = None, mailbox=None, record_mail=None, *,
                 mcp_tools: list | None = None) -> Team:
    reg = coerce_mcp(s, mcp, mcp_tools)
    db = make_db(s)
    team_db = db if (s.enable_memory or s.enable_learning) else None
    kw: dict = {}
    if s.enable_memory:
        # agentic: e' il router a chiamare add_memory quando l'utente dichiara un fatto (nessuna chiamata extra)
        kw.update(memory_manager=make_memory_manager(s, db), enable_agentic_memory=True, add_memories_to_context=True)
    if s.enable_learning:
        kw.update(learning=make_learning(s, db), add_learnings_to_context=True)
    if s.enable_session_summaries:
        kw.update(enable_session_summaries=True, session_summary_manager=make_summary_manager(s),
                  add_session_summary_to_context=True)
    simple_cat = reg.catalog("simple") if reg is not None else []
    complex_cat = reg.catalog("complex") if reg is not None else []
    return Team(
        name="PicoBot",
        mode=TeamMode.coordinate,
        model=make_model(s),
        members=[build_simple_team(s, team_db, mailbox, record_mail, mcp=reg),
                 build_complex_team(s, registry, reg, team_db, mailbox, record_mail)],
        max_iterations=s.team_max_iterations,
        tool_call_limit=max(4, s.team_max_iterations * 2),
        tools=[*(make_summary_tools(s, doc_flow) if doc_flow is not None else []),
               *(make_schedule_tools(s, scheduler) if scheduler is not None else []),
               *(make_email_tools(s, mailbox, record_mail) if mailbox is not None else [])],
        instructions=dated(
            s,
            prompts.router_instructions(
                registry.names() if registry else [],
                s.skills_router_hint_max,
                simple_cat,
                complex_cat,
            ),
        ),
        tool_hooks=[
            make_delegation_guard(lambda: {"simpleteam", "complexteam"}, ROUTER_ALIASES),
            log_tool_call,
        ],
        db=db,
        add_history_to_context=True,
        num_history_runs=s.history_runs,
        max_tool_calls_from_history=s.history_max_tool_calls,
        markdown=True,
        **kw,
    )


def apply_mcp(s: Settings, router: Team, registry: SkillRegistry | None, mcp: McpRegistry | None) -> None:
    """Aggiorna sul posto tool, ruoli e prompt di router, SimpleTeam (Integrations) e ComplexTeam."""
    simple = next(m for m in router.members if m.name == "SimpleTeam")
    complex_t = next(m for m in router.members if m.name == "ComplexTeam")

    simple_cat = mcp.catalog("simple") if mcp is not None else []
    complex_cat = mcp.catalog("complex") if mcp is not None else []

    # 1. SimpleTeam + membro Integrations (creato/rimosso/aggiornato dinamicamente)
    existing = next((m for m in simple.members if m.name == "Integrations"), None)
    if mcp is not None and mcp.has_configured("simple"):
        if existing is None:
            learn_db = router.db if s.enable_learning else None
            simple.members.append(build_integrations(s, mcp, learn_db))
            simple.initialize_team()
        else:
            existing.tools = mcp.tools_for("simple")
            existing.role = integrations_role(simple_cat)
    elif existing is not None:
        simple.members = [m for m in simple.members if m.name != "Integrations"]
        simple.initialize_team()

    simple.role = simple_team_role(simple_cat)
    simple.instructions = dated(s, prompts.simple_leader_instructions(simple_cat))

    # 2. ComplexTeam: solo Researcher e Analyst ricevono i tool MCP
    mcp_complex = mcp.tools_for("complex") if mcp is not None else []
    complex_hooks = [log_tool_call, make_mcp_guard(mcp, scope="complex")] if mcp is not None else [log_tool_call]
    for member in complex_t.members:
        if member.name in ("Researcher", "Analyst"):
            base = getattr(member, "_picobot_base_tools", None) or []
            member.tools = [*base, *mcp_complex]
            member.tool_hooks = complex_hooks

    complex_t.role = complex_team_role(complex_cat)
    complex_t.instructions = dated(
        s,
        prompts.complex_leader_instructions(
            complex_cat, enable_critic=s.enable_critic, max_revisions=s.team_max_iterations
        ),
    )

    # 3. Router
    router.instructions = dated(
        s,
        prompts.router_instructions(
            registry.names() if registry else [],
            s.skills_router_hint_max,
            simple_cat,
            complex_cat,
        ),
    )
