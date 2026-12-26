"""Test Auto Dream: gate, blind spot, consolidamento, archiviazione, guardia anti-wipe, undo, /forget, API."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import fake_llm
import pytest
from agno.db.schemas.memory import UserMemory
from fastapi.testclient import TestClient

from picobot.channels.api import create_app
from picobot.channels.common import dream_flow, format_memory_report
from picobot.config import Settings
from picobot.context import RunCtx, reset_ctx, set_ctx
from picobot.dream import DreamCooldownError, DreamUndoError
from picobot.service import MemoryReport, PicoBotService
from picobot.storage import make_entity_lookup_tools


def _make_svc(tmp_path, **overrides) -> PicoBotService:
    overrides.setdefault("dream_cooldown_s", 0)
    s = Settings(
        data_dir=tmp_path / "d",
        workspace_dir=tmp_path / "w",
        skills_dir=tmp_path / "skills",
        api_tokens="tok-a:user-a,tok-b:user-b",
        **overrides,
    )
    svc = PicoBotService(s)
    asyncio.run(svc.start())
    return svc


def _insert_run(svc: PicoBotService, user_id: str, session_id: str, user_text: str, asst_text: str,
                created_at: int, *, parent_run_id: str | None = None, status: str = "COMPLETED") -> None:
    rd = {
        "input": user_text,
        "content": asst_text,
        "messages": [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": asst_text},
        ],
    }
    svc.team.db._get_table(table_type="runs", create_table_if_not_found=True)
    con = sqlite3.connect(svc.s.database_file)
    with con:
        con.execute(
            """INSERT INTO agno_runs(run_id, session_id, run_type, team_id, user_id, parent_run_id,
                                     status, run_index, run_data, created_at, updated_at)
               VALUES(?, ?, 'team', 'picobot', ?, ?, ?, 0, ?, ?, ?)""",
            (f"r-{user_id}-{created_at}-{session_id}-{parent_run_id or 'top'}", session_id, user_id,
             parent_run_id, status, json.dumps(rd), created_at, created_at),
        )
    con.close()


def test_dream_consolidates_blind_spots_and_archives_entity(tmp_path):
    svc = _make_svc(tmp_path)
    # Seed memoria, entita' da archiviare e turni diretti (/simple, /complex)
    asyncio.run(svc.ask("ricorda che mi chiamo Gianpi", user_id="u1", session_id="s1", ctx=RunCtx("u1", "t")))
    now = int(time.time())
    _insert_run(svc, "u1", "s1:simple", "seguo NVDA adesso", "ok NVDA", now - 3600)
    _insert_run(svc, "u1", "s1:complex", "archivia il progetto Legacy", "ok archiviato", now - 3500)
    # Seed entita' Legacy
    asyncio.run(
        svc.team.learning.entity_memory_store.aremember_about(
            entity="Legacy", entity_type="project", description="vecchio progetto",
            user_id="u1", namespace="user",
        )
    )

    out = asyncio.run(svc.dream_run("u1"))
    assert out.status == "ok" and out.applied is True and out.changed is True
    assert out.runs_scanned >= 2

    rep = asyncio.run(svc.memory_report("u1"))
    assert any("Gianpi" in m for m in rep.memories)
    assert any("NVDA" in v for k, v in rep.profile.items() if k == "titoli_seguiti")
    assert any(n == "Harbor" and "Budget approvato" in d for n, _, d in rep.entities)
    assert all(n != "Legacy" for n, _, _ in rep.entities)
    assert rep.archived_entities == 1

    # search_entities read-only trova anche l'entita' archiviata Legacy
    tools = make_entity_lookup_tools(svc.s, svc.team.db)
    search_fn = tools[0]
    tok = set_ctx(RunCtx("u1", "t"))
    try:
        res = asyncio.run(search_fn(query="Legacy"))
    finally:
        reset_ctx(tok)
    assert "Legacy" in res

    # Altro utente isolato
    assert asyncio.run(svc.memory_report("u2")) == MemoryReport([], {}, [], archived_entities=0)


def test_dream_dry_run_and_undo(tmp_path):
    svc = _make_svc(tmp_path)
    asyncio.run(svc.ask("ricorda che mi chiamo Gianpi", user_id="u1", session_id="s1", ctx=RunCtx("u1", "t")))
    before = asyncio.run(svc.memory_report("u1"))
    st_before = asyncio.run(svc.dream_status("u1"))

    dry = asyncio.run(svc.dream_run("u1", dry_run=True))
    assert dry.status == "dry_run" and dry.applied is False and "Anteprima" in dry.diff_summary
    assert asyncio.run(svc.memory_report("u1")) == before
    assert asyncio.run(svc.dream_status("u1")).pending_runs == st_before.pending_runs

    # Ora applica davvero e poi fai undo
    applied = asyncio.run(svc.dream_run("u1"))
    assert applied.status == "ok" and applied.applied is True
    assert asyncio.run(svc.dream_status("u1")).can_undo is True
    assert asyncio.run(svc.memory_report("u1")) != before

    msg = asyncio.run(svc.dream_undo("u1"))
    assert "ripristinata" in msg.lower()
    after_undo = asyncio.run(svc.memory_report("u1"))
    assert after_undo == before
    assert asyncio.run(svc.dream_status("u1")).can_undo is False
    with pytest.raises(DreamUndoError):
        asyncio.run(svc.dream_undo("u1"))


def test_dream_anti_wipe_guard(tmp_path):
    svc = _make_svc(tmp_path)
    for i in range(4):
        svc.team.db.upsert_user_memory(UserMemory(memory=f"Fatto duraturo {i}", user_id="gw"))
    _insert_run(svc, "gw", "s-gw", "WIPE-TEST", "ok", int(time.time()) - 100)

    out = asyncio.run(svc.dream_run("gw"))
    assert out.status == "aborted_guard" and out.applied is False
    assert len(asyncio.run(svc.memories("gw"))) == 4


def test_dream_gates_and_schedule_exclusion(tmp_path):
    svc = _make_svc(tmp_path, dream_min_hours=20, dream_min_runs=2, dream_idle_min=30)
    now = int(time.time())
    # Solo run schedulato e sub-run: non devono contare
    _insert_run(svc, "g1", "sched-1-100", "auto", "ok", now - 7200)
    _insert_run(svc, "g1", "s1", "child", "ok", now - 7200, parent_run_id="p1")
    # 1 solo turno valido -> sotto dream_min_runs=2
    _insert_run(svc, "g1", "s1", "ciao", "ok", now - 7200)
    assert asyncio.run(svc.dream_cron_tick()) == []

    # 2° turno valido ma troppo recente -> bloccato da dream_idle_min=30
    _insert_run(svc, "g1", "s1", "recente", "ok", now - 60)
    assert asyncio.run(svc.dream_cron_tick()) == []

    # Invecchia i turni -> passa tutti i gate
    con = sqlite3.connect(svc.s.database_file)
    with con:
        con.execute("UPDATE agno_runs SET created_at=? WHERE user_id='g1'", (now - 3600,))
    con.close()
    res = asyncio.run(svc.dream_cron_tick())
    assert len(res) == 1 and res[0][0] == "g1"

    # Subito dopo: nuovi turni ma bloccato da dream_min_hours=20
    _insert_run(svc, "g1", "s2", "nuovo 1", "ok", now - 3500)
    _insert_run(svc, "g1", "s2", "nuovo 2", "ok", now - 3400)
    # Mettiamo last_dream_at adesso: non deve scattare di nuovo
    assert asyncio.run(svc.dream_cron_tick()) == []


def test_dream_cooldown_history_keep_and_forget(tmp_path):
    svc = _make_svc(tmp_path, dream_cooldown_s=120, dream_history_keep=2)
    now = int(time.time())
    _insert_run(svc, "cd", "s1", "primo turno", "ok", now - 300)
    asyncio.run(svc.dream_run("cd"))
    with pytest.raises(DreamCooldownError):
        asyncio.run(svc.dream_run("cd"))
    with pytest.raises(DreamCooldownError):
        asyncio.run(svc.dream_run("cd", dry_run=True))

    # Pruning history_keep=2
    svc2 = _make_svc(tmp_path / "keep", dream_cooldown_s=0, dream_history_keep=2)
    for i in range(4):
        _insert_run(svc2, "kp", f"s{i}", f"turno {i}", "ok", now - 1000 + i * 10)
        asyncio.run(svc2.dream_run("kp"))
    con = sqlite3.connect(svc2.s.database_file)
    cnt = con.execute("SELECT COUNT(*) FROM picobot_dream_runs WHERE user_id='kp'").fetchone()[0]
    assert cnt == 2
    # /forget elimina anche picobot_dream_state e picobot_dream_runs
    asyncio.run(svc2.forget("kp"))
    assert con.execute("SELECT COUNT(*) FROM picobot_dream_runs WHERE user_id='kp'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM picobot_dream_state WHERE user_id='kp'").fetchone()[0] == 0
    con.close()


def test_dream_api_and_cli_flow(tmp_path):
    svc = _make_svc(tmp_path, dream_cooldown_s=60)
    _insert_run(svc, "user-a", "s1", "seguo NVDA", "ok", int(time.time()) - 100)
    client = TestClient(create_app(svc.s, svc))
    h_a = {"Authorization": "Bearer tok-a"}
    h_b = {"Authorization": "Bearer tok-b"}

    st = client.get("/v1/dream", headers=h_a)
    assert st.status_code == 200 and st.json()["pending_runs"] == 1
    assert client.post("/v1/dream/undo", headers=h_a).status_code == 404

    run_a = client.post("/v1/dream", headers=h_a, json={"dry_run": False})
    assert run_a.status_code == 200 and run_a.json()["status"] == "ok"

    # Cooldown attivo per user-a -> 429
    assert client.post("/v1/dream", headers=h_a, json={"dry_run": True}).status_code == 429
    # user-b non ha turni -> noop (200), isolato
    assert client.post("/v1/dream", headers=h_b).json()["status"] == "noop"
    # Undo di user-a
    assert client.post("/v1/dream/undo", headers=h_a).status_code == 200

    # format_memory_report include archived_entities solo quando > 0
    assert "archiviate" not in format_memory_report(MemoryReport(["m"], {}, []))
    assert "archiviate: 2" in format_memory_report(MemoryReport(["m"], {}, [], archived_entities=2))

    # dream_flow status/uso
    assert "Auto Dream" in asyncio.run(dream_flow(svc, "status", user="user-a", channel="cli"))
    assert "Uso: /dream" in asyncio.run(dream_flow(svc, "pippo", user="user-a", channel="cli"))
