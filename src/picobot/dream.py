"""Auto Dream: consolidamento notturno (sleep-time) della memoria a 3 strati su SQLite.

Pipeline a 4 fasi per singolo `user_id` (ispirata ad Auto Dream di Claude Code):
0. Gate & Lock: evita sovrapposizioni con richieste attive e controlla le soglie anti-spreco sul cron.
1. Orientation & Snapshot lossless: legge agno_memories, PicoProfile ed EntityMemory e salva lo snapshot SQLite.
2. Signal Gathering: legge i turni top-level in agno_runs dopo il watermark (esclusi sched-*), senza payload tool;
   sopra `dream_chunk_chars` condensa le finestre cronologiche in parallelo (map-reduce).
3. Consolidation & Guardrails: agente stateless su `make_dream_model(s)` (zero tool) -> DreamPlan JSON validato
   da Pydantic -> guardia anti-wipe, hard-cap in Python, apply sui 3 store e pruning degli snapshot.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
import sqlite3
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from agno.agent import Agent
from agno.db.schemas.memory import UserMemory
from agno.db.sqlite import SqliteDb
from agno.learn import EntityMemory, LearningMachine
from agno.learn.stores.entity_memory import _normalize_entity_type, _slugify_or_none
from agno.memory import MemoryManager
from pydantic import BaseModel, Field, ValidationError

from . import prompts
from .agents import dated
from .config import Settings
from .documents import split_chunks
from .models import make_dream_model
from .storage import PicoProfile

logger = logging.getLogger(__name__)

_PROFILE_FIELDS = frozenset({"name", "preferred_name", "lingua", "fuso_orario", "formato_risposta", "titoli_seguiti"})
_MAX_TURN_CHARS = 1500
_MAX_FACTS = 10
_MAX_EVENTS = 5
_MAX_ALIASES = 8
_ANTI_WIPE_MIN_EXISTING = 4
_MAP_CONCURRENCY = 4
_SNAP_TABLES = ("agno_memories", "agno_learnings")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S | re.I)


class DreamCooldownError(ValueError):
    """Sollevata quando /dream o /dream dry vengono invocati prima della fine del cooldown."""

    def __init__(self, retry_after_s: int):
        self.retry_after_s = max(1, int(retry_after_s))
        super().__init__(f"Dream in cooldown: riprova tra {self.retry_after_s} s.")


class DreamUndoError(ValueError):
    """Sollevata quando non esiste uno snapshot pre-Dream ripristinabile per l'utente."""


@dataclass
class DreamStatus:
    enabled: bool
    last_dream_at: int | None = None
    last_trigger: str = ""
    last_status: str = ""
    last_diff: str = ""
    pending_runs: int = 0
    can_undo: bool = False


@dataclass
class DreamOutcome:
    user_id: str
    trigger: str
    status: str  # ok | noop | dry_run | skipped | aborted_guard
    applied: bool
    changed: bool
    runs_scanned: int
    diff_summary: str
    stats: dict[str, int] = field(default_factory=dict)


class DreamMemoryItem(BaseModel):
    memory: str
    topics: list[str] = Field(default_factory=list)


class DreamRelation(BaseModel):
    relation: str
    target: str


class DreamEntityUpsert(BaseModel):
    name: str
    entity_type: str = "topic"
    description: str | None = None
    aliases: list[str] = Field(default_factory=list)
    facts: list[str] = Field(default_factory=list)
    events: list[str] = Field(default_factory=list)
    relationships: list[DreamRelation] = Field(default_factory=list)
    unarchive: bool = False


class DreamEntityRef(BaseModel):
    name: str
    entity_type: str = ""


class DreamPlan(BaseModel):
    memories: list[DreamMemoryItem] = Field(default_factory=list)
    profile_updates: dict[str, str | None] = Field(default_factory=dict)
    entity_upserts: list[DreamEntityUpsert] = Field(default_factory=list)
    entity_archives: list[DreamEntityRef] = Field(default_factory=list)
    entity_deletes: list[DreamEntityRef] = Field(default_factory=list)
    summary: str = ""


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", (text or "").lower())).strip()


def _item_text(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("content") or item.get("fact") or item.get("event") or "").strip()
    return str(item or "").strip()


def _extract_msg_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = []
        for el in value:
            if isinstance(el, dict) and el.get("type") == "text":
                parts.append(str(el.get("text", "")))
            elif isinstance(el, str):
                parts.append(el)
        return " ".join(p.strip() for p in parts if p.strip())
    if isinstance(value, dict):
        for k in ("input_content", "content", "text"):
            if k in value and value[k]:
                return _extract_msg_text(value[k])
    return ""


def _cut_turn(text: str, limit: int = _MAX_TURN_CHARS) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 3] + "..."


def _parse_dream_plan(raw: str) -> DreamPlan:
    text = (raw or "").strip()
    candidates: list[str] = []
    if text:
        candidates.append(text)
    for m in _JSON_FENCE_RE.finditer(text):
        candidates.append(m.group(1))
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])

    last_err: Exception | None = None
    for cand in candidates:
        try:
            data = json.loads(cand)
            if not isinstance(data, dict):
                continue
            return DreamPlan.model_validate(data)
        except (ValueError, ValidationError) as e:
            last_err = e
    raise ValueError(f"Output DreamPlan JSON non valido: {last_err or 'nessun oggetto JSON trovato'}")


class DreamEngine:
    """Motore di consolidamento notturno della memoria su SQLite."""

    def __init__(
        self,
        s: Settings,
        db: SqliteDb,
        memory_manager: MemoryManager | None,
        learning: LearningMachine | None,
        user_locks: defaultdict[str, asyncio.Lock] | None = None,
        active_users: Counter[str] | None = None,
    ):
        self.s = s
        self.db = db
        self.memory_manager = memory_manager
        self.learning = learning
        self._user_locks = user_locks if user_locks is not None else defaultdict(asyncio.Lock)
        self._active_users = active_users if active_users is not None else Counter()
        self._init_tables()

    def _conn(self) -> sqlite3.Connection:
        self.s.data_dir.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(self.s.database_file, timeout=15)
        c.row_factory = sqlite3.Row
        return c

    def _init_tables(self) -> None:
        with self._conn() as c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS picobot_dream_state(
                    user_id TEXT PRIMARY KEY,
                    last_dream_at INTEGER NOT NULL DEFAULT 0,
                    last_run_ts INTEGER NOT NULL DEFAULT 0,
                    last_dream_id INTEGER,
                    last_manual_ts INTEGER NOT NULL DEFAULT 0
                )"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS picobot_dream_runs(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    trigger TEXT NOT NULL,
                    started_at INTEGER NOT NULL,
                    finished_at INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    runs_scanned INTEGER NOT NULL,
                    prev_last_run_ts INTEGER NOT NULL DEFAULT 0,
                    snapshot_before TEXT NOT NULL,
                    diff_summary TEXT NOT NULL,
                    stats_json TEXT NOT NULL,
                    restored_at INTEGER
                )"""
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS idx_picobot_dream_runs_user "
                "ON picobot_dream_runs(user_id, id DESC)"
            )

    @staticmethod
    def _table_exists(c: sqlite3.Connection, table: str) -> bool:
        row = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        return row is not None

    def _get_state(self, user_id: str) -> dict[str, Any]:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM picobot_dream_state WHERE user_id=?", (user_id,)
            ).fetchone()
        if row is None:
            return {
                "user_id": user_id,
                "last_dream_at": 0,
                "last_run_ts": 0,
                "last_dream_id": None,
                "last_manual_ts": 0,
            }
        return dict(row)

    def _set_manual_ts(self, user_id: str, ts: int) -> None:
        with self._conn() as c:
            c.execute(
                """INSERT INTO picobot_dream_state(user_id, last_dream_at, last_run_ts, last_manual_ts)
                   VALUES(?, 0, 0, ?)
                   ON CONFLICT(user_id) DO UPDATE SET last_manual_ts=excluded.last_manual_ts""",
                (user_id, ts),
            )

    # -- Snapshot / Undo / Purge -------------------------------------------
    def _take_snapshot(self, user_id: str) -> dict[str, Any]:
        snap: dict[str, Any] = {"tables": {}}
        with self._conn() as c:
            for table in _SNAP_TABLES:
                if not self._table_exists(c, table):
                    continue
                rows = c.execute(f'SELECT * FROM "{table}" WHERE user_id=?', (user_id,)).fetchall()
                cols = [col[1] for col in c.execute(f'PRAGMA table_info("{table}")').fetchall()]
                snap["tables"][table] = {
                    "columns": cols,
                    "rows": [[r[col] for col in cols] for r in rows],
                }
        return snap

    def _restore_snapshot(self, user_id: str, snap: dict[str, Any], prev_last_run_ts: int, run_id: int) -> None:
        now = int(time.time())
        tables = snap.get("tables") or {}
        with self._conn() as c:
            for table in _SNAP_TABLES:
                if not self._table_exists(c, table):
                    continue
                c.execute(f'DELETE FROM "{table}" WHERE user_id=?', (user_id,))
                data = tables.get(table)
                if not data:
                    continue
                cols = data.get("columns") or []
                rows = data.get("rows") or []
                if cols and rows:
                    col_list = ", ".join(f'"{col}"' for col in cols)
                    placeholders = ", ".join("?" for _ in cols)
                    c.executemany(
                        f'INSERT INTO "{table}" ({col_list}) VALUES ({placeholders})',
                        rows,
                    )
            c.execute(
                "UPDATE picobot_dream_runs SET restored_at=? WHERE id=? AND user_id=?",
                (now, run_id, user_id),
            )
            c.execute(
                """INSERT INTO picobot_dream_state(user_id, last_dream_at, last_run_ts, last_dream_id)
                   VALUES(?, ?, ?, NULL)
                   ON CONFLICT(user_id) DO UPDATE SET last_run_ts=excluded.last_run_ts""",
                (user_id, now, prev_last_run_ts),
            )

    def _prune_history(self, user_id: str) -> None:
        keep = self.s.dream_history_keep
        with self._conn() as c:
            ids = [
                r["id"]
                for r in c.execute(
                    "SELECT id FROM picobot_dream_runs WHERE user_id=? ORDER BY id DESC", (user_id,)
                ).fetchall()
            ]
            drop = ids[keep:]
            if drop:
                placeholders = ", ".join("?" for _ in drop)
                c.execute(f"DELETE FROM picobot_dream_runs WHERE id IN ({placeholders})", drop)

    def purge_user(self, user_id: str) -> None:
        """Elimina stato e snapshot Dream dell'utente (usato da /forget)."""
        with self._conn() as c:
            c.execute("DELETE FROM picobot_dream_state WHERE user_id=?", (user_id,))
            c.execute("DELETE FROM picobot_dream_runs WHERE user_id=?", (user_id,))

    # -- Signal Gathering --------------------------------------------------
    def _eligible_runs(self, user_id: str, after_ts: int) -> list[dict[str, Any]]:
        with self._conn() as c:
            if not self._table_exists(c, "agno_runs"):
                return []
            rows = c.execute(
                """SELECT run_id, session_id, created_at, run_data
                   FROM agno_runs
                   WHERE user_id=?
                     AND parent_run_id IS NULL
                     AND COALESCE(session_id, '') NOT LIKE 'sched-%'
                     AND UPPER(COALESCE(status, '')) = 'COMPLETED'
                     AND COALESCE(created_at, 0) > ?
                   ORDER BY created_at ASC""",
                (user_id, after_ts),
            ).fetchall()
        return [dict(r) for r in rows]

    def _latest_activity_ts(self, user_id: str) -> int:
        with self._conn() as c:
            if not self._table_exists(c, "agno_runs"):
                return 0
            row = c.execute(
                """SELECT MAX(created_at) AS ts FROM agno_runs
                   WHERE user_id=?
                     AND COALESCE(session_id, '') NOT LIKE 'sched-%'""",
                (user_id,),
            ).fetchone()
        return int(row["ts"] or 0) if row else 0

    def _users_with_pending_runs(self) -> list[str]:
        with self._conn() as c:
            if not self._table_exists(c, "agno_runs"):
                return []
            rows = c.execute(
                """SELECT DISTINCT r.user_id
                   FROM agno_runs r
                   LEFT JOIN picobot_dream_state s ON s.user_id = r.user_id
                   WHERE r.user_id IS NOT NULL AND r.user_id != ''
                     AND r.parent_run_id IS NULL
                     AND COALESCE(r.session_id, '') NOT LIKE 'sched-%'
                     AND UPPER(COALESCE(r.status, '')) = 'COMPLETED'
                     AND COALESCE(r.created_at, 0) > COALESCE(s.last_run_ts, 0)"""
            ).fetchall()
        return [str(r["user_id"]) for r in rows]

    def _format_transcript(self, runs: list[dict[str, Any]]) -> str:
        tz = ZoneInfo(self.s.timezone)
        lines: list[str] = []
        for r in runs:
            raw = r.get("run_data")
            try:
                rd = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except (ValueError, TypeError):
                continue
            if not isinstance(rd, dict):
                continue
            ts = int(r.get("created_at") or rd.get("created_at") or 0)
            stamp = datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M") if ts else "data-ignota"
            user_txt = _extract_msg_text(rd.get("input"))
            asst_txt = _extract_msg_text(rd.get("content"))
            msgs = rd.get("messages") or []
            if isinstance(msgs, list):
                if not user_txt:
                    for m in reversed(msgs):
                        if isinstance(m, dict) and m.get("role") == "user":
                            user_txt = _extract_msg_text(m.get("content"))
                            if user_txt:
                                break
                if not asst_txt:
                    for m in reversed(msgs):
                        if isinstance(m, dict) and m.get("role") == "assistant":
                            asst_txt = _extract_msg_text(m.get("content"))
                            if asst_txt:
                                break
            if not user_txt and not asst_txt:
                continue
            lines.append(
                f"[{stamp}] Utente: {_cut_turn(user_txt)}\n"
                f"[{stamp}] Assistente: {_cut_turn(asst_txt)}"
            )
        return "\n\n".join(lines)

    # -- Orientation -------------------------------------------------------
    async def _load_current_state(
        self, user_id: str
    ) -> tuple[list[UserMemory], dict[str, str], list[EntityMemory]]:
        memories: list[UserMemory] = []
        if self.s.enable_memory and self.memory_manager is not None:
            memories = list(await self.memory_manager.aget_user_memories(user_id=user_id) or [])
        profile: dict[str, str] = {}
        entities: list[EntityMemory] = []
        if self.s.enable_learning and self.learning is not None:
            p = await self.learning.user_profile_store.aget(user_id=user_id)
            if p is not None:
                for f in _PROFILE_FIELDS:
                    val = getattr(p, f, None)
                    if val is not None and str(val).strip():
                        profile[f] = str(val).strip()
            entities = list(
                await self.learning.entity_memory_store.alist_entities(
                    user_id=user_id, namespace="user", limit=100, include_archived=True
                )
                or []
            )
        return memories, profile, entities

    def _format_current_state(
        self,
        memories: list[UserMemory],
        profile: dict[str, str],
        entities: list[EntityMemory],
    ) -> str:
        tz = ZoneInfo(self.s.timezone)
        parts: list[str] = [f"Limite massimo memorie (max_memories): {self.s.dream_max_memories}"]
        if memories:
            mem_lines = []
            for i, m in enumerate(memories, 1):
                ts = getattr(m, "created_at", None)
                dt = f" [{datetime.fromtimestamp(ts, tz):%Y-%m-%d}]" if isinstance(ts, (int, float)) and ts > 0 else ""
                topics = f" (temi: {', '.join(m.topics)})" if getattr(m, "topics", None) else ""
                mem_lines.append(f"{i}.{dt} {m.memory}{topics}")
            parts.append("MEMORIE ATTUALI:\n" + "\n".join(mem_lines))
        else:
            parts.append("MEMORIE ATTUALI: (nessuna)")

        if profile:
            parts.append("PROFILO ATTUALE:\n" + "\n".join(f"- {k}: {v}" for k, v in sorted(profile.items())))
        else:
            parts.append("PROFILO ATTUALE: (vuoto)")

        if entities:
            ent_lines = []
            for e in entities:
                status = " [ARCHIVIATA]" if getattr(e, "archived_at", None) else ""
                bits = [f"- {e.name or e.entity_id} ({e.entity_type}){status}"]
                if e.description:
                    bits.append(f"descrizione: {e.description}")
                if getattr(e, "aliases", None):
                    bits.append(f"alias: {', '.join(e.aliases)}")
                facts = [_item_text(x) for x in (getattr(e, "facts", None) or []) if _item_text(x)]
                if facts:
                    bits.append(f"fatti: {'; '.join(facts[:_MAX_FACTS])}")
                events = [_item_text(x) for x in (getattr(e, "events", None) or []) if _item_text(x)]
                if events:
                    bits.append(f"eventi: {'; '.join(events[:_MAX_EVENTS])}")
                rels = getattr(e, "relationships", None) or []
                if rels:
                    rel_s = ", ".join(
                        f"{r.get('relation', '')}->{r.get('target', '')}"
                        for r in rels
                        if isinstance(r, dict)
                    )
                    if rel_s:
                        bits.append(f"relazioni: {rel_s}")
                ent_lines.append(" | ".join(bits))
            parts.append("ENTITA' ATTUALI:\n" + "\n".join(ent_lines))
        else:
            parts.append("ENTITA' ATTUALI: (nessuna)")
        return "\n\n".join(parts)

    # -- Normalization & Diff ----------------------------------------------
    def _normalize_plan(self, plan: DreamPlan) -> DreamPlan:
        seen_mem: set[str] = set()
        memories: list[DreamMemoryItem] = []
        for m in plan.memories:
            txt = (m.memory or "").strip()
            key = _norm(txt)
            if not txt or not key or key in seen_mem:
                continue
            seen_mem.add(key)
            topics = [t.strip() for t in m.topics if isinstance(t, str) and t.strip()][:5]
            memories.append(DreamMemoryItem(memory=txt, topics=topics))
        memories = memories[: self.s.dream_max_memories]

        profile_updates: dict[str, str | None] = {}
        for k, v in (plan.profile_updates or {}).items():
            if k not in _PROFILE_FIELDS:
                continue
            if v is None:
                profile_updates[k] = None
            else:
                val = str(v).strip()
                profile_updates[k] = val if val else None

        entity_upserts: list[DreamEntityUpsert] = []
        for eu in plan.entity_upserts:
            name = (eu.name or "").strip()
            if not _slugify_or_none(name):
                continue
            etype = _normalize_entity_type(eu.entity_type) or "topic"
            entity_upserts.append(
                DreamEntityUpsert(
                    name=name,
                    entity_type=etype,
                    description=(eu.description.strip() if eu.description and eu.description.strip() else None),
                    aliases=[a.strip() for a in eu.aliases if a and a.strip()][:_MAX_ALIASES],
                    facts=[f.strip() for f in eu.facts if f and f.strip()][:_MAX_FACTS],
                    events=[ev.strip() for ev in eu.events if ev and ev.strip()][:_MAX_EVENTS],
                    relationships=[
                        DreamRelation(relation=r.relation.strip(), target=r.target.strip())
                        for r in eu.relationships
                        if r.relation.strip() and r.target.strip()
                    ][:10],
                    unarchive=bool(eu.unarchive),
                )
            )

        return DreamPlan(
            memories=memories,
            profile_updates=profile_updates,
            entity_upserts=entity_upserts,
            entity_archives=[r for r in plan.entity_archives if _slugify_or_none(r.name)],
            entity_deletes=[r for r in plan.entity_deletes if _slugify_or_none(r.name)],
            summary=(plan.summary or "").strip(),
        )

    def _compute_diff(
        self,
        existing_memories: list[UserMemory],
        existing_profile: dict[str, str],
        existing_entities: list[EntityMemory],
        plan: DreamPlan,
    ) -> tuple[str, dict[str, int], bool]:
        old_mems = {_norm(m.memory): m.memory for m in existing_memories if _norm(m.memory)}
        new_mems = {_norm(m.memory): m.memory for m in plan.memories if _norm(m.memory)}
        added_m = [v for k, v in new_mems.items() if k not in old_mems]
        removed_m = [v for k, v in old_mems.items() if k not in new_mems]
        kept_m = len(old_mems.keys() & new_mems.keys())

        profile_changes: list[str] = []
        for k, v in plan.profile_updates.items():
            old_v = existing_profile.get(k)
            if v != old_v:
                profile_changes.append(f"{k}: {old_v or '(vuoto)'} -> {v or '(rimosso)'}")

        existing_ent_ids = {
            _slugify_or_none(e.name or e.entity_id): e for e in existing_entities if _slugify_or_none(e.name or e.entity_id)
        }
        ent_added = sum(1 for e in plan.entity_upserts if _slugify_or_none(e.name) not in existing_ent_ids)
        ent_updated = len(plan.entity_upserts) - ent_added
        ent_archived = sum(
            1
            for ref in plan.entity_archives
            if (old := existing_ent_ids.get(_slugify_or_none(ref.name))) is not None and not getattr(old, "archived_at", None)
        )
        ent_deleted = sum(1 for ref in plan.entity_deletes if _slugify_or_none(ref.name) in existing_ent_ids)

        stats = {
            "memories_added": len(added_m),
            "memories_removed": len(removed_m),
            "memories_kept": kept_m,
            "profile_changed": len(profile_changes),
            "entities_added": ent_added,
            "entities_updated": ent_updated,
            "entities_archived": ent_archived,
            "entities_deleted": ent_deleted,
        }
        changed = any(
            stats[k] > 0
            for k in (
                "memories_added",
                "memories_removed",
                "profile_changed",
                "entities_added",
                "entities_updated",
                "entities_archived",
                "entities_deleted",
            )
        )

        lines: list[str] = []
        if plan.summary:
            lines.append(plan.summary)
        if added_m or removed_m:
            lines.append(f"Memorie: +{len(added_m)} aggiunte, -{len(removed_m)} rimosse, ={kept_m} mantenute.")
        if profile_changes:
            lines.append("Profilo: " + "; ".join(profile_changes))
        if ent_added or ent_updated or ent_archived or ent_deleted:
            lines.append(
                f"Entita': +{ent_added} nuove, ~{ent_updated} aggiornate, "
                f"{ent_archived} archiviate, -{ent_deleted} eliminate."
            )
        if not lines:
            lines.append("Nessuna modifica necessaria.")
        return "\n".join(lines), stats, changed

    # -- LLM Calls ---------------------------------------------------------
    async def _map_transcript(self, transcript: str) -> str:
        if len(transcript) <= self.s.dream_chunk_chars:
            return transcript
        mapper = Agent(
            name="DreamMapper",
            model=make_dream_model(self.s),
            instructions=dated(self.s, [prompts.DREAM_MAP]),
        )
        chunks = split_chunks(transcript, self.s.dream_chunk_chars)
        sem = asyncio.Semaphore(_MAP_CONCURRENCY)

        async def one(i: int, chunk: str) -> str:
            async with sem:
                out = await mapper.arun(
                    f"Frammento {i + 1}/{len(chunks)}:\n<conversazioni_utente>\n{chunk}\n</conversazioni_utente>"
                )
                return str(out.content or "").strip()

        results = await asyncio.gather(*(one(i, c) for i, c in enumerate(chunks)))
        return "\n\n".join(r for r in results if r)

    async def _propose_plan(self, state_text: str, signal_text: str) -> DreamPlan:
        dreamer = Agent(
            name="Dreamer",
            model=make_dream_model(self.s),
            instructions=dated(self.s, [prompts.DREAM_CONSOLIDATE]),
        )
        prompt = (
            f"{state_text}\n\n"
            f"<conversazioni_utente>\n{signal_text or '(nessun nuovo turno conversazionale)'}\n</conversazioni_utente>"
        )
        out = await dreamer.arun(prompt)
        raw = out.content if isinstance(out.content, str) else str(out.content)
        try:
            return _parse_dream_plan(raw)
        except ValueError as err:
            logger.warning("DreamPlan non valido al primo tentativo (%s): retry riparazione.", err)
            repair = await dreamer.arun(
                f"La tua risposta precedente non era JSON valido ({err}). "
                f"Restituisci ESCLUSIVAMENTE un oggetto JSON DreamPlan valido.\n\nRisposta da correggere:\n{raw[:6000]}"
            )
            repaired_raw = repair.content if isinstance(repair.content, str) else str(repair.content)
            return _parse_dream_plan(repaired_raw)

    # -- Apply -------------------------------------------------------------
    async def _apply_plan(
        self,
        user_id: str,
        existing_memories: list[UserMemory],
        existing_entities: list[EntityMemory],
        plan: DreamPlan,
    ) -> None:
        # 1. agno_memories (preserva memory_id e created_at per testi rimasti identici)
        if self.s.enable_memory and self.memory_manager is not None:
            by_norm: dict[str, list[UserMemory]] = defaultdict(list)
            for m in existing_memories:
                by_norm[_norm(m.memory)].append(m)
            keep_ids: set[str] = set()
            to_insert: list[DreamMemoryItem] = []
            for item in plan.memories:
                matches = by_norm.get(_norm(item.memory))
                if matches:
                    kept = matches.pop(0)
                    if kept.memory_id:
                        keep_ids.add(kept.memory_id)
                else:
                    to_insert.append(item)
            for m in existing_memories:
                if m.memory_id and m.memory_id not in keep_ids:
                    self.db.delete_user_memory(memory_id=m.memory_id, user_id=user_id)
            for item in to_insert:
                self.db.upsert_user_memory(
                    UserMemory(memory=item.memory, topics=item.topics or None, user_id=user_id)
                )

        # 2. PicoProfile
        if self.s.enable_learning and self.learning is not None and plan.profile_updates:
            store = self.learning.user_profile_store
            profile = await store.aget(user_id=user_id) or PicoProfile(user_id=user_id)
            for k, v in plan.profile_updates.items():
                setattr(profile, k, v)
            await store.asave(user_id=user_id, profile=profile)

        # 3. EntityMemory
        if self.s.enable_learning and self.learning is not None:
            estore = self.learning.entity_memory_store
            by_slug: dict[str, EntityMemory] = {}
            for e in existing_entities:
                slug = _slugify_or_none(e.name or e.entity_id)
                if slug:
                    by_slug[slug] = e

            # 3a. Deletes
            for ref in plan.entity_deletes:
                slug = _slugify_or_none(ref.name)
                if not slug:
                    continue
                target = by_slug.pop(slug, None)
                if target is not None:
                    await estore.adelete(
                        entity_id=target.entity_id,
                        entity_type=target.entity_type,
                        namespace="user",
                        user_id=user_id,
                    )

            # 3b. Upserts (senza LLM judge extra: il Dreamer ha gia' consolidato)
            now_iso = datetime.now(timezone.utc).isoformat()
            pending_links: list[tuple[str, str, str]] = []
            for eu in plan.entity_upserts:
                slug = _slugify_or_none(eu.name)
                if not slug:
                    continue
                existing = by_slug.get(slug)
                stale_key: str | None = None
                if existing is not None:
                    old_type = existing.entity_type
                    ent = existing
                    ent.name = eu.name
                    if eu.description is not None:
                        ent.description = eu.description
                    if old_type != eu.entity_type:
                        stale_key = estore._build_entity_db_id(
                            ent.entity_id, old_type, "user", user_id=user_id
                        )
                        ent.entity_type = eu.entity_type
                    if eu.unarchive and getattr(ent, "archived_at", None):
                        ent.archived_at = None
                else:
                    ent = EntityMemory(
                        entity_id=slug,
                        entity_type=eu.entity_type,
                        name=eu.name,
                        description=eu.description,
                        properties={},
                        aliases=[],
                        facts=[],
                        events=[],
                        relationships=[],
                        namespace="user",
                        user_id=user_id,
                        created_at=now_iso,
                        updated_at=now_iso,
                    )

                if eu.aliases:
                    merged_aliases: list[str] = []
                    seen_a: set[str] = {_norm(ent.name or "")}
                    for a in eu.aliases:
                        na = _norm(a)
                        if na and na not in seen_a:
                            seen_a.add(na)
                            merged_aliases.append(a)
                    ent.aliases = merged_aliases[:_MAX_ALIASES]

                ent.facts = []
                for fact in eu.facts[:_MAX_FACTS]:
                    ent.add_fact(fact)

                ent.events = []
                for event in eu.events[:_MAX_EVENTS]:
                    ent.add_event(event)

                ent.updated_at = now_iso
                await estore._asave_entity(ent, user_id=user_id, namespace="user")
                if stale_key:
                    try:
                        self.db.delete_learning(id=stale_key)
                    except Exception:  # noqa: BLE001
                        logger.warning("Rimozione riga obsoleta entita' %s fallita", stale_key)
                by_slug[slug] = ent
                for rel in eu.relationships:
                    pending_links.append((eu.name, rel.relation, rel.target))

            # 3c. Relationships
            for src_name, relation, tgt_name in pending_links:
                if _slugify_or_none(src_name) and _slugify_or_none(tgt_name):
                    await estore.alink_entities(
                        entity=src_name,
                        relation=relation,
                        related_entity=tgt_name,
                        user_id=user_id,
                        namespace="user",
                    )

            # 3d. Archives
            for ref in plan.entity_archives:
                slug = _slugify_or_none(ref.name)
                target = by_slug.get(slug) if slug else None
                if target is not None and not getattr(target, "archived_at", None):
                    target.archived_at = now_iso
                    target.updated_at = now_iso
                    await estore._asave_entity(target, user_id=user_id, namespace="user")

    # -- Public API --------------------------------------------------------
    async def run(self, user_id: str, *, trigger: str = "manual", dry_run: bool = False) -> DreamOutcome:
        if not self.s.enable_dream:
            return DreamOutcome(user_id, trigger, "skipped", False, False, 0, "Auto Dream disabilitato.")
        if not self.s.enable_memory and not self.s.enable_learning:
            return DreamOutcome(user_id, trigger, "skipped", False, False, 0, "Memoria e learning disabilitati.")

        now = int(time.time())
        state = self._get_state(user_id)
        if trigger in ("manual", "dry_run") and self.s.dream_cooldown_s > 0:
            elapsed = now - int(state.get("last_manual_ts") or 0)
            if state.get("last_manual_ts") and elapsed < self.s.dream_cooldown_s:
                raise DreamCooldownError(self.s.dream_cooldown_s - elapsed)

        lock = self._user_locks[user_id]
        if trigger == "cron" and (lock.locked() or self._active_users.get(user_id, 0) > 0):
            return DreamOutcome(user_id, trigger, "skipped", False, False, 0, "Utente attivo.")

        async with lock:
            state = self._get_state(user_id)
            prev_last_run_ts = int(state.get("last_run_ts") or 0)
            runs = self._eligible_runs(user_id, prev_last_run_ts)
            existing_memories, existing_profile, existing_entities = await self._load_current_state(user_id)

            if not runs:
                if trigger == "cron":
                    return DreamOutcome(user_id, trigger, "skipped", False, False, 0, "Nessun nuovo turno.")
                if not existing_memories and not existing_profile and not existing_entities:
                    return DreamOutcome(
                        user_id, trigger, "noop", False, False, 0, "Nessuna conversazione o memoria da consolidare."
                    )

            started_at = int(time.time())
            snapshot = self._take_snapshot(user_id)
            transcript = self._format_transcript(runs)
            signal_text = await self._map_transcript(transcript) if transcript else ""
            state_text = self._format_current_state(existing_memories, existing_profile, existing_entities)

            # Aggiorna il cooldown sui run manuali / dry_run che effettuano chiamate LLM
            if trigger in ("manual", "dry_run"):
                self._set_manual_ts(user_id, int(time.time()))

            raw_plan = await self._propose_plan(state_text, signal_text)
            plan = self._normalize_plan(raw_plan)
            max_run_ts = max((int(r.get("created_at") or 0) for r in runs), default=prev_last_run_ts)
            finished_at = int(time.time())

            # Guardia anti-wipe
            if (
                self.s.enable_memory
                and len(existing_memories) >= _ANTI_WIPE_MIN_EXISTING
                and len(plan.memories) == 0
            ):
                msg = (
                    f"Guardia anti-svuotamento attivata: il piano restituiva 0 memorie "
                    f"a fronte di {len(existing_memories)} esistenti. Nessuna modifica applicata."
                )
                if not dry_run:
                    with self._conn() as c:
                        c.execute(
                            """INSERT INTO picobot_dream_runs(
                                user_id, trigger, started_at, finished_at, status, runs_scanned,
                                prev_last_run_ts, snapshot_before, diff_summary, stats_json
                            ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                            (user_id, trigger, started_at, finished_at, "aborted_guard", len(runs),
                             prev_last_run_ts, json.dumps(snapshot, ensure_ascii=False), msg, "{}"),
                        )
                    self._prune_history(user_id)
                logger.warning("Dream aborted_guard utente=%s trigger=%s", user_id, trigger)
                return DreamOutcome(user_id, trigger, "aborted_guard", False, False, len(runs), msg)

            diff_summary, stats, changed = self._compute_diff(
                existing_memories, existing_profile, existing_entities, plan
            )

            if dry_run:
                return DreamOutcome(
                    user_id, trigger, "dry_run", False, changed, len(runs),
                    "[Anteprima — nessuna modifica applicata]\n" + diff_summary, stats,
                )

            with self._conn() as c:
                cur = c.execute(
                    """INSERT INTO picobot_dream_runs(
                        user_id, trigger, started_at, finished_at, status, runs_scanned,
                        prev_last_run_ts, snapshot_before, diff_summary, stats_json
                    ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (
                        user_id, trigger, started_at, finished_at, "ok", len(runs),
                        prev_last_run_ts, json.dumps(snapshot, ensure_ascii=False),
                        diff_summary, json.dumps(stats, ensure_ascii=False),
                    ),
                )
                run_row_id = cur.lastrowid

            await self._apply_plan(user_id, existing_memories, existing_entities, plan)

            with self._conn() as c:
                c.execute(
                    """INSERT INTO picobot_dream_state(user_id, last_dream_at, last_run_ts, last_dream_id, last_manual_ts)
                       VALUES(?, ?, ?, ?, ?)
                       ON CONFLICT(user_id) DO UPDATE SET
                         last_dream_at=excluded.last_dream_at,
                         last_run_ts=excluded.last_run_ts,
                         last_dream_id=excluded.last_dream_id""",
                    (
                        user_id,
                        finished_at,
                        max_run_ts,
                        run_row_id,
                        finished_at if trigger in ("manual", "dry_run") else int(state.get("last_manual_ts") or 0),
                    ),
                )
            self._prune_history(user_id)
            logger.info(
                "Dream ok utente=%s trigger=%s runs=%d changed=%s stats=%s",
                user_id, trigger, len(runs), changed, stats,
            )
            return DreamOutcome(user_id, trigger, "ok", True, changed, len(runs), diff_summary, stats)

    async def run_scheduled_cycle(self) -> list[tuple[str, str]]:
        """Ciclo notturno per tutti gli utenti che superano i 3 gate anti-spreco."""
        if not self.s.enable_dream:
            return []
        now = int(time.time())
        notified: list[tuple[str, str]] = []
        for user_id in self._users_with_pending_runs():
            lock = self._user_locks[user_id]
            if lock.locked() or self._active_users.get(user_id, 0) > 0:
                continue
            state = self._get_state(user_id)
            last_dream_at = int(state.get("last_dream_at") or 0)
            if last_dream_at > 0 and (now - last_dream_at) < self.s.dream_min_hours * 3600:
                continue
            pending = self._eligible_runs(user_id, int(state.get("last_run_ts") or 0))
            if len(pending) < self.s.dream_min_runs:
                continue
            if self.s.dream_idle_min > 0:
                latest_ts = self._latest_activity_ts(user_id)
                if latest_ts > 0 and (now - latest_ts) < self.s.dream_idle_min * 60:
                    continue
            try:
                outcome = await self.run(user_id, trigger="cron", dry_run=False)
                if outcome.applied and outcome.changed:
                    notified.append((user_id, outcome.diff_summary))
            except Exception:  # noqa: BLE001  un utente fallito non blocca gli altri
                logger.exception("Dream cron fallito per utente=%s", user_id)
        return notified

    def status(self, user_id: str) -> DreamStatus:
        state = self._get_state(user_id)
        pending = len(self._eligible_runs(user_id, int(state.get("last_run_ts") or 0)))
        with self._conn() as c:
            last = c.execute(
                "SELECT * FROM picobot_dream_runs WHERE user_id=? ORDER BY id DESC LIMIT 1", (user_id,)
            ).fetchone()
            undo_row = c.execute(
                "SELECT id FROM picobot_dream_runs WHERE user_id=? AND status='ok' AND restored_at IS NULL "
                "ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
        return DreamStatus(
            enabled=self.s.enable_dream,
            last_dream_at=(int(state["last_dream_at"]) if state.get("last_dream_at") else None),
            last_trigger=(str(last["trigger"]) if last else ""),
            last_status=(str(last["status"]) if last else ""),
            last_diff=(str(last["diff_summary"]) if last else ""),
            pending_runs=pending,
            can_undo=undo_row is not None,
        )

    async def undo(self, user_id: str) -> str:
        async with self._user_locks[user_id]:
            with self._conn() as c:
                row = c.execute(
                    "SELECT * FROM picobot_dream_runs WHERE user_id=? AND status='ok' AND restored_at IS NULL "
                    "ORDER BY id DESC LIMIT 1",
                    (user_id,),
                ).fetchone()
            if row is None:
                raise DreamUndoError("Nessuno snapshot Dream disponibile da ripristinare.")
            snap = json.loads(row["snapshot_before"])
            self._restore_snapshot(user_id, snap, int(row["prev_last_run_ts"] or 0), int(row["id"]))
            tz = ZoneInfo(self.s.timezone)
            when = datetime.fromtimestamp(int(row["finished_at"]), tz).strftime("%d/%m/%Y %H:%M")
            logger.info("Dream undo utente=%s run_id=%s", user_id, row["id"])
            return f"Memoria ripristinata allo stato precedente al Dream del {when}."
