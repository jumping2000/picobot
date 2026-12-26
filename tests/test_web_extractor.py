"""Test offline del tool extract_from_webpage: SSRF, pulizia HTML/JSON/XML, Livello 2, map-reduce, cache e trace."""
import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import fake_llm
import httpx
import pytest
from curl_cffi import CurlInfo, CurlOpt

from picobot import web
from picobot.config import Settings
from picobot.context import RunCtx, reset_ctx, set_ctx
from picobot.tools import web_extractor
from picobot.trace import build_trace, format_trace, summary_line

RICH_HTML = """<!doctype html>
<html>
<head>
  <title>Catalogo Orologi - Store Test</title>
  <meta name="description" content="Orologi da collezione certificati.">
  <script type="application/ld+json">
    {"@context": "https://schema.org", "@type": "Product", "name": "Speedmaster Pro", "price": "6500"}
  </script>
  <script>alert("noise script");</script>
  <style>.hidden { display: none; }</style>
</head>
<body>
  <!-- commento da rimuovere -->
  <svg><path d="M0 0h10v10z"/></svg>
  <main>
    <h2>NUOVI ARRIVI</h2>
    <p>Selezionati dal catalogo questa settimana con verifica di originalità e garanzia 24 mesi.</p>
    <div class="card">
      <a href="/orologi/lotto-42">
        <img src="/img/42.jpg" alt="Rolex Explorer - Venduto">
      </a>
      <img src="/img/dot.png" alt="">
      <a href="lotto-43">Omega Seamaster - Disponibile € 4.900</a>
      <a href="javascript:void(0)">Azione JS</a>
    </div>
    <p>Tutti i prezzi sono IVA inclusa. Spedizione assicurata in tutta Italia entro 48 ore lavorative.</p>
  </main>
</body>
</html>"""


class FakeResponse:
    def __init__(self, body=b"", *, status_code=200, headers=None, primary_ip=None, chunk_size=None):
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self.status_code = status_code
        self.headers = headers or {"content-type": "text/html; charset=utf-8"}
        self.infos = {CurlInfo.PRIMARY_IP: primary_ip.encode("ascii")} if primary_ip else {}
        self._chunk_size = chunk_size

    async def aiter_content(self):
        if not self._body:
            return
        if self._chunk_size:
            for i in range(0, len(self._body), self._chunk_size):
                yield self._body[i:i + self._chunk_size]
        else:
            yield self._body


class FakeSession:
    def __init__(self, handler, seen, *, curl_options=None, curl_infos=None):
        self._handler = handler
        self._seen = seen
        self._curl_options = curl_options
        self._curl_infos = curl_infos

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @asynccontextmanager
    async def stream(self, method, url, **kwargs):
        self._seen.append({
            "method": method,
            "url": url,
            "curl_options": self._curl_options,
            "curl_infos": self._curl_infos,
            "allow_redirects": kwargs.get("allow_redirects"),
        })
        resp = self._handler(url, kwargs)
        if asyncio.iscoroutine(resp):
            resp = await resp
        yield resp


def _make_factory(handler, seen):
    def factory(*, curl_options=None, curl_infos=None):
        return FakeSession(handler, seen, curl_options=curl_options, curl_infos=curl_infos)
    return factory


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    async def resolve(host):
        return {
            "localhost": ["127.0.0.1"],
            "intranet.local": ["192.168.1.214"],
            "rebind.example": ["93.184.215.14"],
        }.get(host, ["93.184.215.14"])

    monkeypatch.setattr(web, "_resolve", resolve)
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(var, raising=False)


def _run_tool(s, url, goal="estrai nuovi arrivi", *, render_js=False, handler=None, js_transport=None, ctx=None):
    seen = []
    if handler is None:
        handler = lambda u, kw: FakeResponse(RICH_HTML, primary_ip="93.184.215.14")
    tool = web_extractor.make_web_extract_tools(
        s,
        session_factory=_make_factory(handler, seen),
        js_transport=js_transport,
    )[0]

    async def go():
        tok = set_ctx(ctx) if ctx is not None else None
        try:
            return await tool(url, goal, render_js=render_js)
        finally:
            if tok is not None:
                reset_ctx(tok)

    return asyncio.run(go()), seen


def _settings(tmp_path, **kw):
    return Settings(data_dir=tmp_path, **kw)


# ---------------- SSRF & Sicurezza Livello 1 ----------------

@pytest.mark.parametrize("bad_url", [
    "http://127.0.0.1/",
    "http://10.0.0.1/admin",
    "http://192.168.1.214:5555/mcp/",
    "http://[::1]/",
    "http://169.254.169.254/latest/meta-data/",
    "http://0.0.0.0/",
    "http://intranet.local/segreto",
])
def test_private_urls_refused_before_any_request(tmp_path, bad_url):
    out, seen = _run_tool(_settings(tmp_path), bad_url)
    assert "ERRORE_FETCH" in out and "non consentito" in out
    assert seen == []


def test_redirect_to_private_host_refused_hop_by_hop(tmp_path):
    def h(url, kw):
        return FakeResponse(status_code=302, headers={"location": "http://intranet.local:5555/mcp/"})

    out, seen = _run_tool(_settings(tmp_path), "https://pubblico.example/start", handler=h)
    assert "ERRORE_FETCH" in out and "non consentito" in out
    assert len(seen) == 1 and seen[0]["allow_redirects"] is False


def test_public_redirect_followed_and_resolves_links_against_final_url(tmp_path):
    def h(url, kw):
        if url.endswith("/old"):
            return FakeResponse(status_code=301, headers={"location": "https://shop.example/nuovo/catalogo.html"})
        return FakeResponse(RICH_HTML, primary_ip="93.184.215.14")

    out, seen = _run_tool(_settings(tmp_path), "https://pubblico.example/old", handler=h)
    assert "https://shop.example/nuovo/catalogo.html" in out
    assert len(seen) == 2
    prompt = str(fake_llm.LOG[-1]["messages"])
    assert "https://shop.example/orologi/lotto-42" in prompt
    assert "https://shop.example/nuovo/lotto-43" in prompt


def test_too_many_redirects(tmp_path):
    def h(url, kw):
        return FakeResponse(status_code=302, headers={"location": "/loop"})

    out, seen = _run_tool(_settings(tmp_path), "https://pubblico.example/loop", handler=h)
    assert "ERRORE_FETCH" in out and "Troppi redirect" in out
    assert len(seen) == web.MAX_REDIRECTS + 1


def test_dns_pinning_via_curl_resolve_and_skipped_with_proxy(tmp_path, monkeypatch):
    _, seen = _run_tool(_settings(tmp_path), "https://rebind.example/items")
    assert seen[0]["curl_options"] == {CurlOpt.RESOLVE: ["rebind.example:443:93.184.215.14"]}
    assert seen[0]["curl_infos"] == [CurlInfo.PRIMARY_IP]

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:3128")
    _, seen_proxy = _run_tool(_settings(tmp_path), "https://rebind.example/items")
    assert seen_proxy[0]["curl_options"] is None


def test_primary_ip_rebinding_refused_before_reading_body(tmp_path):
    def h(url, kw):
        return FakeResponse(RICH_HTML, primary_ip="10.0.0.5")

    out, _ = _run_tool(_settings(tmp_path), "https://rebind.example/items", handler=h)
    assert "ERRORE_FETCH" in out and "non consentito" in out
    assert fake_llm.LOG == []


def test_oversized_streaming_response_rejected(tmp_path):
    big = b"a" * (web.MAX_BYTES + 1024)

    def h(url, kw):
        return FakeResponse(big, chunk_size=1024 * 1024)

    out, _ = _run_tool(_settings(tmp_path), "https://shop.example/huge", handler=h)
    assert "ERRORE_FETCH" in out and "troppo grande" in out
    assert fake_llm.LOG == []


def test_timeout_returns_clear_error(tmp_path):
    async def slow(url, kw):
        await asyncio.sleep(5)
        return FakeResponse(RICH_HTML)

    s = _settings(tmp_path, web_extract_timeout_s=5)
    # forza un timeout molto corto sul chiamante diretto di _fetch_level1
    with pytest.raises(web_extractor.WebFetchError, match="troppo lenta"):
        asyncio.run(web_extractor._fetch_level1(
            "https://shop.example/slow",
            timeout_s=0.1,
            session_factory=_make_factory(slow, []),
        ))
    assert s.web_extract_timeout_s == 5


@pytest.mark.parametrize("ctype", ["application/pdf", "image/png", "application/zip", "application/octet-stream"])
def test_binary_content_types_rejected(tmp_path, ctype):
    def h(url, kw):
        return FakeResponse(b"%BINARY%", headers={"content-type": ctype})

    out, _ = _run_tool(_settings(tmp_path), "https://shop.example/file", handler=h)
    assert "ERRORE_FETCH" in out and "non è una pagina web testuale" in out


# ---------------- Pulizia HTML & Formati ----------------

def test_clean_html_preserves_jsonld_links_and_img_alt():
    cleaned, body = web_extractor._clean_html(RICH_HTML, "https://www.chlw.it/shop/index.html")
    assert "Catalogo Orologi - Store Test" in cleaned
    assert "Orologi da collezione certificati." in cleaned
    assert '"name":"Speedmaster Pro"' in cleaned
    assert "noise script" not in cleaned
    assert ".hidden" not in cleaned
    assert "commento da rimuovere" not in cleaned
    assert "https://www.chlw.it/orologi/lotto-42" in cleaned
    assert "Rolex Explorer - Venduto" in cleaned
    assert "https://www.chlw.it/shop/lotto-43" in cleaned
    assert "javascript:" not in cleaned
    assert "NUOVI ARRIVI" in body


@pytest.mark.parametrize("ctype,payload,expected", [
    ("application/json", '{"items":[{"id":1,"name":"Test Watch","price":1200}]}', '"name": "Test Watch"'),
    ("text/plain", "Listino aggiornato\n\n\nModello A: 100 EUR\nModello B: 200 EUR", "Modello A: 100 EUR"),
    ("application/xml", "<rss><channel><item><title>Novità orologio</title></item></channel></rss>", "Novità orologio"),
])
def test_non_html_content_types_supported(tmp_path, ctype, payload, expected):
    def h(url, kw):
        return FakeResponse(payload, headers={"content-type": ctype})

    out, _ = _run_tool(_settings(tmp_path), "https://api.example/data", "estrai elementi", handler=h)
    assert "RISPOSTA-FINTA" in out
    assert expected in str(fake_llm.LOG[-1]["messages"])


# ---------------- Livello 2 (Crawl4AI & generic) ----------------

def test_explicit_render_js_without_endpoint_errors(tmp_path):
    out, seen = _run_tool(_settings(tmp_path, js_renderer_url=""), "https://spa.example/", render_js=True)
    assert "ERRORE_FETCH" in out and "web.js_renderer_url" in out
    assert seen == []


@pytest.mark.parametrize("status", [403, 429, 503])
def test_auto_escalation_on_block_statuses_crawl4ai(tmp_path, status):
    captured = {}

    def js_handler(req):
        captured["url"] = str(req.url)
        captured["auth"] = req.headers.get("authorization")
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, json={
            "results": [{
                "success": True,
                "redirected_url": "https://blocked.example/final",
                "html": RICH_HTML,
            }]
        })

    s = _settings(tmp_path, js_renderer_url="http://crawl4ai:11235", js_renderer_type="crawl4ai",
                  js_renderer_api_key="segreto-xyz")
    out, _ = _run_tool(
        s,
        "https://blocked.example/",
        handler=lambda u, kw: FakeResponse("", status_code=status),
        js_transport=httpx.MockTransport(js_handler),
    )
    assert "Modalità: js_browser_fallback" in out
    assert "https://blocked.example/final" in out
    assert captured == {
        "url": "http://crawl4ai:11235/crawl",
        "auth": "Bearer segreto-xyz",
        "body": {"urls": ["https://blocked.example/"]},
    }


@pytest.mark.parametrize("spa_body", [
    '<html><body><div id="root"></div><script src="/bundle.js"></script></body></html>',
    '<html><head><title>Just a moment...</title></head><body><div>' + ("x" * 500) + ' Checking your browser before accessing.</div></body></html>',
])
def test_auto_escalation_on_spa_shell_and_challenge(tmp_path, spa_body):
    def js_handler(req):
        return httpx.Response(200, json={"html": RICH_HTML, "final_url": "https://spa.example/rendered"})

    s = _settings(tmp_path, js_renderer_url="http://renderer:9000/render", js_renderer_type="generic")
    out, _ = _run_tool(
        s,
        "https://spa.example/",
        handler=lambda u, kw: FakeResponse(spa_body),
        js_transport=httpx.MockTransport(js_handler),
    )
    assert "Modalità: js_browser_fallback" in out
    assert "https://spa.example/rendered" in out


def test_generic_renderer_raw_html_and_private_final_url_refused(tmp_path):
    def raw_ok(req):
        return httpx.Response(200, content=RICH_HTML.encode(), headers={"content-type": "text/html"})

    s = _settings(tmp_path, js_renderer_url="http://renderer:9000/render", js_renderer_type="generic")
    out, _ = _run_tool(s, "https://spa.example/", render_js=True, js_transport=httpx.MockTransport(raw_ok))
    assert "Modalità: js_browser" in out

    # Se il target e' privato, il renderer NON viene nemmeno chiamato
    called = []
    out_priv, _ = _run_tool(
        s, "http://127.0.0.1/secret", render_js=True,
        js_transport=httpx.MockTransport(lambda r: called.append(r) or httpx.Response(200, text="x")),
    )
    assert "ERRORE_FETCH" in out_priv and "non consentito" in out_priv and called == []

    # Se il renderer dichiara un redirected_url privato, viene rifiutato
    def bad_redirect(req):
        return httpx.Response(200, json={"html": RICH_HTML, "final_url": "http://192.168.1.214:5555/mcp/"})

    out_redir, _ = _run_tool(s, "https://spa.example/", render_js=True, js_transport=httpx.MockTransport(bad_redirect))
    assert "ERRORE_FETCH" in out_redir and "non consentito" in out_redir


# ---------------- Context Firewall, Map-Reduce, Guardrail & Trace ----------------

def test_single_call_uses_extractor_model_and_marks_untrusted(tmp_path):
    s = _settings(tmp_path, llm_model_id="cheap/model", llm_extractor_model_id="fast/extractor")
    ctx = RunCtx("1", "cli")
    out, _ = _run_tool(s, "https://shop.example/", "estrai orologi nuovi arrivi", ctx=ctx)
    assert "DATO NON FIDATO DAL WEB" in out and "RISPOSTA-FINTA" in out
    assert len(fake_llm.LOG) == 1
    call = fake_llm.LOG[0]
    assert call["model"] == "fast/extractor"
    payload = str(call["messages"])
    assert "<pagina" in payload and "DATO NON FIDATO" in payload and "estrai orologi nuovi arrivi" in payload
    assert len(ctx.subagent_runs) == 1
    assert ctx.subagent_runs[0]["agent"] == "WebExtractor" and ctx.subagent_runs[0]["tokens"] == 2


def test_long_page_uses_map_reduce_and_notes_truncation(tmp_path):
    long_para = " ".join(f"Lotto numero {i} prezzo {1000 + i} euro disponibile." for i in range(600))
    long_html = f"<html><body><main><h1>Catalogo</h1><p>{long_para}</p></main></body></html>"
    s = _settings(tmp_path, web_extract_chunk_chars=10_000, web_extract_max_chars=20_000)
    ctx = RunCtx("1", "cli")
    out, _ = _run_tool(
        s,
        "https://shop.example/big",
        "estrai lotti 10-20",
        handler=lambda u, kw: FakeResponse(long_html),
        ctx=ctx,
    )
    assert "troncato al limite massimo" in out
    # almeno 2 map + 1 reduce
    assert len(fake_llm.LOG) >= 3
    assert ctx.subagent_runs[0]["tokens"] == 2 * len(fake_llm.LOG)


def test_url_cache_and_fetch_cap(tmp_path):
    s = _settings(tmp_path, web_extract_max_fetches=2)
    ctx = RunCtx("1", "cli")
    seen_all = []

    def make_h():
        return lambda u, kw: FakeResponse(RICH_HTML)

    tool = web_extractor.make_web_extract_tools(s, session_factory=_make_factory(make_h(), seen_all))[0]

    async def go():
        tok = set_ctx(ctx)
        try:
            r1 = await tool("https://shop.example/p1", "goal 1")
            r2 = await tool("https://shop.example/p1", "goal 2")   # cache hit!
            r3 = await tool("https://shop.example/p2", "goal 3")   # 2o fetch OK
            r4 = await tool("https://shop.example/p3", "goal 4")   # oltre il limite
            return r1, r2, r3, r4
        finally:
            reset_ctx(tok)

    r1, r2, r3, r4 = asyncio.run(go())
    assert "RISPOSTA-FINTA" in r1 and "RISPOSTA-FINTA" in r2 and "RISPOSTA-FINTA" in r3
    assert "LIMITE_RAGGIUNTO" in r4
    assert ctx.web_fetches == 2 and len(seen_all) == 2
    assert len(fake_llm.LOG) == 3   # 3 estrazioni LLM per 2 fetch di rete


def test_trace_includes_subagent_tokens():
    ctx = RunCtx("1", "cli")
    ctx.subagent_runs.append({"depth": 2, "agent": "WebExtractor", "duration_s": 0.8, "tokens": 1200})
    out = NS(team_name="PicoBot", agent_name=None, status=NS(value="completed"),
             metrics=NS(total_tokens=10, duration=0.5), tools=[], member_responses=[])
    rec = build_trace(out, text="estrai pagina", ctx=ctx, session_id="s", target="auto", duration_s=1.3)
    assert rec["tokens"] == 1210
    assert "WebExtractor" in format_trace(rec)
    assert "WebExtractor" in summary_line(rec)


def test_clean_html_strips_cookie_banners_hidden_empty_links_and_dup_nav():
    html = """<!doctype html>
    <html>
    <head>
      <title>Store</title>
      <script type="application/ld+json">{"@type":"Product","name":"Watch X","price":"1200"}</script>
    </head>
    <body class="has-cookie-banner">
      <div id="CybotCookiebotDialog">Accetta tutti i cookie necessari e marketing</div>
      <div id="onetrust-consent-sdk">Gestisci preferenze privacy</div>
      <div class="iubenda-cs-banner">Informativa cookie iubenda</div>
      <div hidden>Contenuto nascosto tecnico</div>
      <nav>
        <ul>
          <li><a href="/orologi">Orologi</a></li>
          <li><a href="/orologi">Orologi</a></li>
          <li><a href="/empty"><img src="/dot.png" alt=""></a></li>
        </ul>
      </nav>
      <main>
        <h2>NUOVI ARRIVI</h2>
        <a href="/p/1"><img src="/1.jpg" alt="Grand Seiko - 3900 EUR"></a>
        <p>Disponibile in pronta consegna.</p>
      </main>
    </body>
    </html>"""
    cleaned, _ = web_extractor._clean_html(html, "https://www.chlw.it/")
    assert "CybotCookiebot" not in cleaned and "Accetta tutti i cookie" not in cleaned
    assert "Gestisci preferenze privacy" not in cleaned
    assert "Informativa cookie iubenda" not in cleaned
    assert "Contenuto nascosto tecnico" not in cleaned
    assert "/empty" not in cleaned
    assert cleaned.count("[Orologi](https://www.chlw.it/orologi)") == 1
    assert "NUOVI ARRIVI" in cleaned and "Grand Seiko - 3900 EUR" in cleaned
    assert "Disponibile in pronta consegna." in cleaned
    assert "Watch X" in cleaned
