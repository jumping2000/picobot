"""Persistenza: DB unico (sessioni, runs, memorie, learning) + Memory + Learning."""
from agno.db.sqlite import SqliteDb
import dataclasses
from typing import Optional

from agno.learn import EntityMemoryConfig, LearningMachine, LearningMode, UserProfile, UserProfileConfig
from agno.memory import MemoryManager
from agno.session import SessionSummaryManager

from .config import Settings
from .context import get_ctx
from .models import make_model
from .prompts import MEMORY_CAPTURE


def make_db(s: Settings) -> SqliteDb:
    s.data_dir.mkdir(parents=True, exist_ok=True)
    return SqliteDb(db_file=str(s.database_file))


def make_memory_manager(s: Settings, db: SqliteDb) -> MemoryManager:
    return MemoryManager(db=db, model=make_model(s), memory_capture_instructions=MEMORY_CAPTURE)


def _f(desc: str):
    return dataclasses.field(default=None, metadata={"description": desc})


@dataclasses.dataclass
class PicoProfile(UserProfile):
    """Profilo strutturato dell'utente (oltre a name e preferred_name)."""
    lingua: Optional[str] = _f("Lingua preferita per le risposte, es. italiano")
    fuso_orario: Optional[str] = _f("Fuso orario IANA dell'utente, es. Europe/Rome")
    formato_risposta: Optional[str] = _f("Formato preferito delle risposte, es. 'breve a punti'")
    titoli_seguiti: Optional[str] = _f("Ticker che l'utente segue, separati da virgola, es. 'AAPL, ENI.MI'")


def _learning(s: Settings, db: SqliteDb, write: bool) -> LearningMachine:
    ro = {} if write else {"enable_agent_tools": False}
    return LearningMachine(
        db=db, model=make_model(s),
        user_profile=UserProfileConfig(mode=LearningMode.AGENTIC, schema=PicoProfile,
                                       **(ro | ({} if write else {"agent_can_update_profile": False}))),
        entity_memory=EntityMemoryConfig(mode=LearningMode.AGENTIC, namespace="user", **ro),   # privata per utente
    )


def make_learning(s: Settings, db: SqliteDb) -> LearningMachine:
    """Profilo + entita' IN SCRITTURA (solo router). AGENTIC: nessuna chiamata LLM in piu'."""
    return _learning(s, db, write=True)


def make_learning_view(s: Settings, db: SqliteDb) -> LearningMachine:
    """Stessi dati in SOLA LETTURA (leader dei team, Finance). Chi la usa deve avere anche `db`."""
    return _learning(s, db, write=False)


def make_leader_context_kw(s: Settings, db: SqliteDb | None) -> dict:
    """Contesto memoria/profilo/entita' in SOLA LETTURA per i leader di SimpleTeam e ComplexTeam."""
    if db is None or (not s.enable_memory and not s.enable_learning):
        return {}
    kw: dict = {"db": db}
    if s.enable_memory:
        kw.update(
            memory_manager=make_memory_manager(s, db),
            add_memories_to_context=True,
            enable_agentic_memory=False,
            update_memory_on_run=False,
        )
    if s.enable_learning:
        kw.update(
            learning=make_learning_view(s, db),
            add_learnings_to_context=True,
        )
    return kw


def make_entity_lookup_tools(s: Settings, db: SqliteDb | None) -> list:
    """Tool read-only `search_entities` per i leader dei team (cerca anche entita' archiviate se `query` e' data)."""
    if db is None or not s.enable_learning:
        return []
    store = make_learning_view(s, db).entity_memory_store

    async def search_entities(query: str = "", entity_type: str = "") -> str:
        """Cerca in sola lettura tra le entita' dell'utente (progetti, persone, temi), incluse quelle archiviate
        quando `query` e' valorizzata.

        Args:
            query: testo da cercare nel nome, alias, descrizione o fatti dell'entita' (vuoto = elenco attive).
            entity_type: filtro opzionale sul tipo (es. project, person, company, topic).
        """
        ctx = get_ctx()
        if ctx is None or not ctx.user_id:
            return "Nessun contesto utente attivo."
        return await store.asearch_entities(
            query=query,
            entity_type=entity_type,
            user_id=ctx.user_id,
            namespace="user",
            limit=10,
        )

    return [search_entities]


def make_summary_manager(s: Settings) -> SessionSummaryManager:
    return SessionSummaryManager(model=make_model(s))
