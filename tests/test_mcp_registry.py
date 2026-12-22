"""Test completi per McpRegistry, topologia Integrations, catalogo, istruzioni, mcp_guard, reload, canali e API."""
import asyncio
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import fake_llm
import httpx
import pytest

import picobot.config
from picobot.channels.api import create_app
from picobot.channels.common import MCP_ADMIN_OFF, MCP_ADMIN_ONLY, format_mcp_reload, format_mcp_status
from picobot.channels.telegram import TelegramGateway
from picobot.config import ConfigError, Settings
from picobot.context import RunCtx, reset_ctx, set_ctx
from picobot.mcp_registry import McpRegistry, sanitize_error
from picobot.service import PicoBotService
from picobot.skills import SkillRegistry
from picobot.team import apply_mcp, build_router
from picobot.tools.mcp_guard import make_mcp_guard

pytest.importorskip("fastmcp")
PROBE = str(Path(__file__).with_name("mcp_probe_server.py"))


def _write_cfg(path: Path, servers: dict) -> Path:
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return path


def _settings(tmp_path: Path, cfg_path: Path | None = None, **kw) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws",
        skills_dir=tmp_path / "skills",
        mcp_config_path=cfg_path or (tmp_path / "mcp.json"),
        **kw,
    )


def _system_prompt(body: dict) -> str:
    return next(m["content"] for m in body["messages"] if m["role"] in ("system", "developer"))


def _tool_names(body: dict) -> set[str]:
    return {t["function"]["name"] for t in body.get("tools") or []}


class StubTool:
    """Finto MCPTools programmabile per test rapidi su config, collisioni, health-check e reload."""

    instances: list["StubTool"] = []

    def __init__(self, *, tools: dict[str, tuple[bool | None, bool | None, str]] | None = None,
                 instructions: str = "", fail_connect: Exception | None = None, alive: bool = True, **kw):
        self.kw = kw
        self.name = kw["name"]
        self._fail = fail_connect
        self.alive = alive
        self.closed = False
        self.instructions = kw.get("instructions")
        self.add_instructions = kw.get("add_instructions", False)
        spec = tools or {"ping_tool": (True, False, "Ping")}
        pfx = f"{kw['tool_name_prefix']}_" if kw.get("tool_name_prefix") else ""
        inc, exc = kw.get("include_tools"), kw.get("exclude_tools") or []
        self._raw_items = []
        self.functions = {}
        for raw_name, (ro, destr, title) in spec.items():
            annot = None if (ro is None and destr is None and not title) else SimpleNamespace(
                read_only_hint=ro, destructive_hint=destr, title=title
            )
            self._raw_items.append(SimpleNamespace(name=raw_name, annotations=annot))
            if raw_name in exc or (inc is not None and raw_name not in inc):
                continue
            self.functions[pfx + raw_name] = SimpleNamespace(
                name=pfx + raw_name, description=f"Desc {raw_name}", parameters={"type": "object"}
            )
        self._handshake_instructions = instructions
        self.session = None
        StubTool.instances.append(self)

    async def connect(self):
        if self._fail is not None:
            raise self._fail
        items, instr = self._raw_items, self._handshake_instructions

        async def list_tools():
            return items

        self.session = SimpleNamespace(instructions=instr, list_tools=list_tools)

    async def is_alive(self) -> bool:
        return self.alive

    async def close(self):
        self.closed = True


# ---------------- 1. Configurazione, validazione e sanificazione ----------------
def test_config_validation_skips_only_bad_server(tmp_path, caplog):
    cfg = _write_cfg(tmp_path / "mcp.json", {
        "bad_opt": {"url": "http://h/mcp", "picobot": {"campo_ignoto": 1}},
        "bad_scope": {"url": "http://h/mcp", "picobot": {"scope": "ovunque"}},
        "bad_url": {"url": "192.168.1.101:9583/mcp"},
        "good": {"url": "http://h2/mcp", "type": "sse", "timeout_seconds": 45,
                 "picobot": {"description": "Server buono", "scope": "simple"}},
    })
    s = _settings(tmp_path, cfg)

    async def go():
        reg = McpRegistry(s, mcp_cls=StubTool)
        with caplog.at_level(logging.WARNING, logger="picobot.mcp_registry"):
            await reg.start()
        try:
            st = {x.name: x for x in reg.status()}
            assert st["bad_opt"].status == "invalid" and "picobot.campo_ignoto" in st["bad_opt"].last_error
            assert st["bad_scope"].status == "invalid" and "picobot.scope" in st["bad_scope"].last_error
            assert st["bad_url"].status == "invalid" and "http://" in st["bad_url"].last_error
            assert st["good"].status == "connected" and st["good"].scope == "simple"
            good_inst = next(i for i in StubTool.instances if i.name == "good")
            assert good_inst.kw["transport"] == "sse" and good_inst.kw["timeout_seconds"] == 45
        finally:
            await reg.stop()

    StubTool.instances.clear()
    asyncio.run(go())
    assert "bad_opt" in caplog.text and "picobot.campo_ignoto" in caplog.text


def test_type_aliases_and_filters_forwarded(tmp_path):
    cfg = _write_cfg(tmp_path / "mcp.json", {
        "a": {"url": "http://h1/mcp", "type": "streamableHttp",
              "picobot": {"include_tools": ["t1"], "tool_prefix": "srv_"}},
        "b": {"url": "http://h2/mcp", "type": "http",
              "picobot": {"exclude_tools": ["t2"]}},
    })
    s = _settings(tmp_path, cfg)

    def factory(**kw):
        return StubTool(tools={"t1": (True, False, ""), "t2": (True, False, "")}, **kw)

    async def go():
        reg = McpRegistry(s, mcp_cls=factory)
        await reg.start()
        try:
            by_name = {i.name: i for i in StubTool.instances}
            assert by_name["a"].kw["transport"] == "streamable-http"
            assert by_name["a"].kw["tool_name_prefix"] == "srv"   # underscore finale rimosso
            assert by_name["a"].kw["include_tools"] == ["t1"]
            assert list(by_name["a"].functions) == ["srv_t1"]
            assert by_name["b"].kw["transport"] == "streamable-http"
            assert list(by_name["b"].functions) == ["t1"]
        finally:
            await reg.stop()

    StubTool.instances.clear()
    asyncio.run(go())


def test_secret_and_url_sanitization(monkeypatch, tmp_path):
    secret = "private__SUPERSECRET999"
    monkeypatch.setenv("HA_URL", f"http://192.168.1.101:9583/{secret}")
    cfg = _write_cfg(tmp_path / "mcp.json", {"ha": {"url": "${HA_URL}"}})
    s = _settings(tmp_path, cfg)

    def failing(**kw):
        return StubTool(fail_connect=RuntimeError(f"405 for url '{kw['url']}'"), **kw)

    async def go():
        reg = McpRegistry(s, mcp_cls=failing)
        await reg.start()
        try:
            st = reg.status()[0]
            assert st.status == "down"
            assert secret not in st.last_error
            assert "192.168.1.101:9583" in st.last_error
            formatted = format_mcp_status(reg.status())
            assert secret not in formatted and "❌ ha" in formatted
        finally:
            await reg.stop()

    asyncio.run(go())
    assert secret not in sanitize_error(f"failed on http://host:1234/{secret}?tok={secret}", [secret])


def test_yaml_mcp_block_validated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    f = tmp_path / "config.yaml"
    monkeypatch.setattr(picobot.config, "CONFIG_FILE", f)
    f.write_text("mcp:\n  mcp_health_interval_s: 30\n  mcp_retry_max_s: 120\n", encoding="utf-8")
    s = Settings()
    assert (s.mcp_health_interval_s, s.mcp_retry_max_s) == (30, 120)
    f.write_text("mcp:\n  mcp_health_interval_s: 3\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="mcp.mcp_health_interval_s"):
        Settings()


# ---------------- 2. Collisioni tra server ----------------
def test_tool_collision_skips_second_only_when_scopes_overlap(tmp_path):
    cfg = _write_cfg(tmp_path / "mcp.json", {
        "s1": {"url": "http://h1/mcp", "picobot": {"scope": "simple"}},
        "s2_clash": {"url": "http://h2/mcp", "picobot": {"scope": "all"}},      # collide con s1 su simple
        "s3_disjoint": {"url": "http://h3/mcp", "picobot": {"scope": "complex"}},  # scope disgiunto da s1: ok!
    })
    s = _settings(tmp_path, cfg)

    async def go():
        reg = McpRegistry(s, mcp_cls=StubTool)
        await reg.start()
        try:
            st = {x.name: x for x in reg.status()}
            assert st["s1"].status == "connected"
            assert st["s2_clash"].status == "collision" and "ping_tool" in st["s2_clash"].last_error
            assert st["s3_disjoint"].status == "connected"
        finally:
            await reg.stop()

    StubTool.instances.clear()
    asyncio.run(go())


# ---------------- 3. Istruzioni, catalogo, topologia e routing E2E ----------------
def test_zero_mcp_servers_adds_no_integrations_and_no_prompt_noise(tmp_path):
    s = _settings(tmp_path, tmp_path / "non_esiste.json")

    async def go():
        svc = PicoBotService(s)
        await svc.start()
        try:
            simple = next(m for m in svc.team.members if m.name == "SimpleTeam")
            assert [m.name for m in simple.members] == ["Web", "Finance", "Coder"]
            assert "MCP" not in " ".join(svc.team.instructions())
            assert "Integrations" not in " ".join(simple.instructions())
        finally:
            await svc.stop()

    asyncio.run(go())


def test_real_stdio_server_instructions_truncation_catalog_and_e2e_routing(tmp_path):
    cfg = _write_cfg(tmp_path / "mcp.json", {
        "domotica": {
            "command": sys.executable,
            "args": [PROBE, "--full"],
            "picobot": {"max_instructions_chars": 160, "scope": "all"},
        }
    })
    s = _settings(tmp_path, cfg)

    async def go():
        svc = PicoBotService(s)
        await svc.start()
        try:
            st = svc.mcp_status()[0]
            assert st.status == "connected"
            assert set(st.tools) == {"add", "get_temp", "delete_all"}
            assert st.confirm_tools == ["delete_all"]   # solo il tool destructiveHint=True!
            assert st.instructions_chars <= 160 < st.raw_instructions_chars
            # fallback descrizione dalla prima frase (senza il prefisso IMPORTANT:)
            assert st.description.startswith("Server di prova per la domotica")

            # Verifica topologia: Integrations in SimpleTeam; Researcher e Analyst in ComplexTeam; NON Writer/Critic
            simple = next(m for m in svc.team.members if m.name == "SimpleTeam")
            complex_t = next(m for m in svc.team.members if m.name == "ComplexTeam")
            assert "Integrations" in [m.name for m in simple.members]
            cm = {m.name: m for m in complex_t.members}
            assert any(getattr(t, "name", "") == "domotica" for t in cm["Researcher"].tools)
            assert any(getattr(t, "name", "") == "domotica" for t in cm["Analyst"].tools)
            assert not any(getattr(t, "name", "") == "domotica" for t in cm["Writer"].tools)
            assert not any(getattr(t, "name", "") == "domotica" for t in cm["Critic"].tools)

            # E2E: Router -> SimpleTeam -> Integrations -> get_temp (sola lettura: nessuna conferma chiesta)
            asked = []

            async def ask_fn(q: str) -> bool:
                asked.append(q)
                return True

            fake_llm.LOG.clear()
            reply = await svc.ask(
                "che temperatura c'è in salotto?",
                user_id="u1",
                session_id="s1",
                ctx=RunCtx(user_id="u1", channel="telegram", ask=ask_fn),
            )
            assert "21.5°C" in reply.text and asked == []
            # Il router vedeva il catalogo MCP e Integrations vedeva le istruzioni troncate del server
            router_sp = _system_prompt(fake_llm.LOG[0])
            assert "Servizi esterni collegati (MCP): domotica" in router_sp
            integ_calls = [b for b in fake_llm.LOG if "get_temp" in _tool_names(b)]
            assert integ_calls and "[MCP 'domotica']" in _system_prompt(integ_calls[0])

            # E2E distruttivo approvato -> chiede conferma 1 volta e restituisce l'esito del tool
            reply_ok = await svc.ask(
                "cancella configurazione luci",
                user_id="u1",
                session_id="s2",
                ctx=RunCtx(user_id="u1", channel="telegram", ask=ask_fn),
            )
            assert len(asked) == 1 and "«Cancella tutto»" in asked[0] and "ELIMINATO:luci" in reply_ok.text

            # E2E distruttivo rifiutato -> tool bloccato e avviso fisso aggiunto alla risposta
            async def deny_fn(q: str) -> bool:
                return False

            reply_no = await svc.ask(
                "cancella configurazione luci",
                user_id="u1",
                session_id="s3",
                ctx=RunCtx(user_id="u1", channel="telegram", ask=deny_fn),
            )
            assert "ELIMINATO" not in reply_no.text
            assert "⚠️ Azione MCP non eseguita: conferma negata o scaduta." in reply_no.text
        finally:
            await svc.stop()

    asyncio.run(go())


def test_scope_simple_vs_complex_isolation(tmp_path):
    cfg = _write_cfg(tmp_path / "mcp.json", {
        "only_simple": {"url": "http://h1/mcp", "picobot": {"scope": "simple", "tool_prefix": "s"}},
        "only_complex": {"url": "http://h2/mcp", "picobot": {"scope": "complex", "tool_prefix": "c"}},
    })
    s = _settings(tmp_path, cfg)

    async def go():
        reg = McpRegistry(s, mcp_cls=StubTool)
        await reg.start()
        try:
            router = build_router(s, SkillRegistry(s), mcp=reg)
            simple = next(m for m in router.members if m.name == "SimpleTeam")
            integ = next(m for m in simple.members if m.name == "Integrations")
            complex_t = next(m for m in router.members if m.name == "ComplexTeam")
            analyst = next(m for m in complex_t.members if m.name == "Analyst")
            assert [t.name for t in integ.tools] == ["only_simple"]
            assert [t.name for t in analyst.tools if isinstance(t, StubTool)] == ["only_complex"]
        finally:
            await reg.stop()

    StubTool.instances.clear()
    asyncio.run(go())


# ---------------- 4. Conferma (mcp_guard) e regole per canale ----------------
def test_mcp_guard_annotations_caching_refusal_and_channels(tmp_path):
    cfg = _write_cfg(tmp_path / "mcp.json", {
        "ha": {"url": "http://h/mcp"},
        "unann": {"url": "http://h2/mcp", "picobot": {"unannotated": "confirm", "tool_prefix": "u"}},
    })
    s = _settings(tmp_path, cfg)

    def factory(**kw):
        if kw["name"] == "ha":
            return StubTool(tools={
                "read_sensor": (True, False, "Leggi sensore"),
                "turn_off": (False, True, "Spegni dispositivo"),
            }, **kw)
        return StubTool(tools={"raw_op": (None, None, "")}, **kw)

    async def go():
        reg = McpRegistry(s, mcp_cls=factory)
        await reg.start()
        guard = make_mcp_guard(reg, scope="simple")
        calls: list[str] = []

        async def fake_entry(**kw):
            calls.append("executed")
            return "FATTO"

        try:
            # 1. Read-only: passa senza conferme anche su canali non interattivi (es. schedule)
            tok = set_ctx(RunCtx(user_id="u", channel="schedule"))
            try:
                res = guard("read_sensor", fake_entry, {"entity": "temp"})
                out = await res if asyncio.iscoroutine(res) else res
                assert out == "FATTO" and len(calls) == 1
            finally:
                reset_ctx(tok)

            # 2. Distruttivo su Telegram: chiede 1 volta per richiesta, con server, titolo e argomenti
            prompts_seen: list[str] = []

            async def approve_yes(q: str) -> bool:
                prompts_seen.append(q)
                return True

            ctx_yes = RunCtx(user_id="u", channel="telegram", ask=approve_yes)
            tok = set_ctx(ctx_yes)
            try:
                assert await guard("turn_off", fake_entry, {"light": "cucina"}) == "FATTO"
                assert await guard("turn_off", fake_entry, {"light": "salotto"}) == "FATTO"  # cache!
                assert len(prompts_seen) == 1
                assert "ha" in prompts_seen[0] and "«Spegni dispositivo»" in prompts_seen[0] and "cucina" in prompts_seen[0]
                # Tool non annotato con unannotated="confirm": chiede conferma a parte
                assert await guard("u_raw_op", fake_entry, {}) == "FATTO"
                assert len(prompts_seen) == 2
            finally:
                reset_ctx(tok)

            # 3. Rifiuto utente -> tool NON chiamato, avviso fisso in ctx.notices, secondo tentativo bloccato senza richiedere
            calls.clear()
            refusal_prompts: list[str] = []

            async def approve_no(q: str) -> bool:
                refusal_prompts.append(q)
                return False

            ctx_no = RunCtx(user_id="u", channel="telegram", ask=approve_no)
            tok = set_ctx(ctx_no)
            try:
                r1 = await guard("turn_off", fake_entry, {"light": "cucina"})
                r2 = await guard("turn_off", fake_entry, {"light": "cucina"})
                assert "rifiutata" in r1.lower() and "rifiutata" in r2.lower()
                assert calls == [] and len(refusal_prompts) == 1
                assert any("Azione MCP non eseguita" in n for n in ctx_no.notices)
            finally:
                reset_ctx(tok)

            # 4. Regole per canale: email (anche con pre_approved=True!), schedule e API senza approve_code RIFIUTANO
            for bad_ctx in (
                RunCtx(user_id="u", channel="email", pre_approved=True),
                RunCtx(user_id="u", channel="schedule", pre_approved=True),
                RunCtx(user_id="u", channel="api", pre_approved=False),
            ):
                calls.clear()
                tok = set_ctx(bad_ctx)
                try:
                    r = await guard("turn_off", fake_entry, {})
                    assert "rifiutata" in r.lower() and calls == []
                    assert any("questo canale non può approvarla" in n for n in bad_ctx.notices)
                finally:
                    reset_ctx(tok)

            # 5. API con approve_code=True (pre_approved=True): AMMESSA
            calls.clear()
            tok = set_ctx(RunCtx(user_id="u", channel="api", pre_approved=True))
            try:
                assert await guard("turn_off", fake_entry, {}) == "FATTO" and len(calls) == 1
            finally:
                reset_ctx(tok)
        finally:
            await reg.stop()

    StubTool.instances.clear()
    asyncio.run(go())


# ---------------- 5. Disponibilita' variabile, health-check e reload ----------------
def test_down_at_startup_recovers_and_updates_agents(tmp_path):
    cfg = _write_cfg(tmp_path / "mcp.json", {"flaky": {"url": "http://h/mcp", "picobot": {"description": "Wiki"}}})
    s = _settings(tmp_path, cfg, mcp_health_interval_s=10, mcp_retry_max_s=60)
    should_fail = True

    def factory(**kw):
        return StubTool(
            tools={"get_temp": (True, False, "Temp")},
            fail_connect=ConnectionError("refused") if should_fail else None,
            **kw,
        )

    async def go():
        nonlocal should_fail
        reg = McpRegistry(s, mcp_cls=factory)
        await reg.start()
        try:
            assert reg.status()[0].status == "down"
            # Integrations viene comunque creato (senza tool) perche' il server e' configurato e abilitato
            router = build_router(s, SkillRegistry(s), mcp=reg)
            simple = next(m for m in router.members if m.name == "SimpleTeam")
            integ = next(m for m in simple.members if m.name == "Integrations")
            assert integ.tools == []
            assert "Servizi esterni collegati" not in " ".join(router.instructions())

            # Il server torna raggiungibile e scade il backoff
            should_fail = False
            reg._states["flaky"].next_retry_mono = 0.0
            v_before = reg.version
            await reg.check_now()
            assert reg.version > v_before and reg.status()[0].status == "connected"

            apply_mcp(s, router, SkillRegistry(s), reg)
            assert len(integ.tools) == 1
            assert "flaky (Wiki)" in " ".join(router.instructions())

            # Ora la connessione cade -> il ping fallisce -> riconnessione o down
            integ.tools[0].alive = False
            should_fail = True
            await reg.check_now()
            assert reg.status()[0].status == "down"
            apply_mcp(s, router, SkillRegistry(s), reg)
            assert integ.tools == []
        finally:
            await reg.stop()

    StubTool.instances.clear()
    asyncio.run(go())


def test_reload_diff_preserves_unchanged_and_defers_close_during_active_request(tmp_path):
    cfg_file = tmp_path / "mcp.json"
    _write_cfg(cfg_file, {
        "keep": {"url": "http://h1/mcp"},
        "change_me": {"url": "http://h2/mcp", "timeout_seconds": 20},
        "remove_me": {"url": "http://h3/mcp"},
    })
    s = _settings(tmp_path, cfg_file)

    def factory(**kw):
        return StubTool(tools={f"t_{kw['name']}": (True, False, "")}, **kw)

    async def go():
        reg = McpRegistry(s, mcp_cls=factory, idle_wait_s=0.05)
        await reg.start()
        try:
            initial = {i.name: i for i in StubTool.instances}
            # Simula una richiesta in corso durante il reload
            reg.request_started()
            _write_cfg(cfg_file, {
                "keep": {"url": "http://h1/mcp"},
                "change_me": {"url": "http://h2/mcp", "timeout_seconds": 45},
                "brand_new": {"url": "http://h4/mcp"},
            })
            res = await reg.reload()
            assert (res.added, res.removed, res.changed, res.unchanged) == (
                ["brand_new"], ["remove_me"], ["change_me"], ["keep"]
            )
            assert res.deferred_closes == 2
            # La connessione invariata NON e' stata chiusa ne' ricreata
            assert initial["keep"].closed is False
            assert reg._states["keep"].tool is initial["keep"]
            # Le connessioni sostituite/rimosse NON sono ancora chiuse mentre la richiesta e' in corso!
            assert initial["change_me"].closed is False and initial["remove_me"].closed is False

            # Fine richiesta -> il supervisore drena e chiude subito i vecchi tool ritirati
            reg.request_finished()
            await asyncio.sleep(0.05)
            assert initial["change_me"].closed is True and initial["remove_me"].closed is True

            # Un JSON corrotto durante reload fallisce senza buttare giu' i server gia' connessi
            cfg_file.write_text("{json rotto", encoding="utf-8")
            with pytest.raises(ValueError, match="mantenuta"):
                await reg.reload()
            assert reg.connected_count() == 3
        finally:
            await reg.stop()

    StubTool.instances.clear()
    asyncio.run(go())


# ---------------- 6. Canali (Telegram admin gate) e API (/health, GET /v1/mcp) ----------------
def test_telegram_mcp_commands_admin_only_and_api_endpoints(tmp_path):
    cfg = _write_cfg(tmp_path / "mcp.json", {
        "probe": {"command": sys.executable, "args": [PROBE, "--full"], "picobot": {"description": "Casa"}},
        "spento": {"url": "http://h/mcp", "enabled": False},
    })
    s = _settings(
        tmp_path,
        cfg,
        telegram_allowed_user_ids="1,2",
        admin_user_ids="1",
        api_tokens="tok-a:alice",
    )

    class FakeMsg:
        def __init__(self):
            self.replies: list[str] = []

        async def reply_text(self, text: str, **kw):
            self.replies.append(text)

    def make_upd(uid: int):
        msg = FakeMsg()
        upd = SimpleNamespace(
            effective_user=SimpleNamespace(id=uid),
            effective_chat=SimpleNamespace(id=uid),
            message=msg,
        )
        return upd, msg

    class FakeBot:
        async def send_chat_action(self, **kw):
            pass

    ctx = SimpleNamespace(bot=FakeBot(), args=[])

    async def go():
        svc = PicoBotService(s)
        await svc.start()
        try:
            gw = TelegramGateway(s, svc)
            # Utente autorizzato ma NON admin (id=2): bloccato sia su /mcp sia su /mcp_reload
            u2, m2 = make_upd(2)
            await gw.on_mcp(u2, ctx)
            await gw.on_mcp_reload(u2, ctx)
            assert m2.replies == [MCP_ADMIN_ONLY, MCP_ADMIN_ONLY]

            # Senza admin configurati: messaggio MCP_ADMIN_OFF
            gw_no_adm = TelegramGateway(_settings(tmp_path, cfg, telegram_allowed_user_ids="2", admin_user_ids=""), svc)
            u2b, m2b = make_upd(2)
            await gw_no_adm.on_mcp(u2b, ctx)
            assert m2b.replies == [MCP_ADMIN_OFF]

            # Admin (id=1): vede /mcp e puo' eseguire /mcp_reload
            u1, m1 = make_upd(1)
            await gw.on_mcp(u1, ctx)
            assert "✅ probe — 3 tool · scope all · conferma 1 tool" in m1.replies[0]
            assert "⏸ spento — disabilitato" in m1.replies[0]

            await gw.on_mcp_reload(u1, ctx)
            assert "MCP ricaricati:" in m1.replies[1]

            # API REST: /health pubblico (solo numeri), GET /v1/mcp protetto da bearer token
            app = create_app(s, svc)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                h = await c.get("/health")
                assert h.status_code == 200
                assert h.json()["mcp"] == {"configured": 1, "connected": 1}
                assert "servers" not in h.json()

                assert (await c.get("/v1/mcp")).status_code == 401
                r = await c.get("/v1/mcp", headers={"Authorization": "Bearer tok-a"})
                assert r.status_code == 200
                data = r.json()
                assert data["mcp"] == {"configured": 1, "connected": 1}
                by_name = {x["name"]: x for x in data["servers"]}
                assert by_name["probe"]["status"] == "connected"
                assert by_name["probe"]["confirm_tools"] == ["delete_all"]
                assert "url" not in by_name["probe"] and "command" not in by_name["probe"]
                assert by_name["spento"]["status"] == "disabled"
        finally:
            await svc.stop()

    asyncio.run(go())
