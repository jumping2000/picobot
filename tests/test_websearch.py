"""Ricerca web a cascata: un motore alla volta, il successivo solo se il precedente non trova nulla."""

import json
import sqlite3
import time
from contextlib import closing

import httpx
import pytest
from ddgs.exceptions import DDGSException, TimeoutException

from picobot.config import Settings
from picobot.tools import websearch


class FakeDDGS:
    calls: list = []
    answers: dict = {}   # motore -> lista di risultati o eccezione

    def __init__(self, **kw):
        pass

    def text(self, query, *, backend, **kw):
        return self._go("text", backend)

    def news(self, query, *, backend, **kw):
        return self._go("news", backend)

    @classmethod
    def _go(cls, category, backend):
        cls.calls.append((category, backend))
        answer = cls.answers.get(backend, [])
        if isinstance(answer, Exception):
            raise answer
        if not answer:
            raise DDGSException("No results found.")   # come ddgs quando un motore non trova nulla
        return answer


class FakeKeenable:
    """KeenableTools: gli errori sono stringhe, non eccezioni."""

    def __init__(self, **kw):
        pass

    def web_search(self, query):
        FakeDDGS.calls.append(("text", "keenable"))
        answer = FakeDDGS.answers.get("keenable", "No results found.")
        return answer if isinstance(answer, str) else json.dumps({"query": query, "results": answer})


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, brave_api_key="")   # "" anche con una chiave vera nel .env dello sviluppatore


@pytest.fixture
def tools(monkeypatch, settings):
    FakeDDGS.calls, FakeDDGS.answers = [], {}
    monkeypatch.setattr(websearch, "DDGS", FakeDDGS)
    monkeypatch.setattr(websearch, "KeenableTools", FakeKeenable)
    return {f.__name__: f for f in websearch.make_web_tools(settings)}


def test_stops_at_first_engine_with_results(tools):
    FakeDDGS.answers = {"duckduckgo": [{"title": "a"}], "yahoo": [{"title": "b"}]}
    assert json.loads(tools["web_search"]("borsa")) == [{"title": "a"}]
    assert FakeDDGS.calls == [("text", "duckduckgo")]


def test_falls_through_engines_in_order(tools):
    FakeDDGS.answers = {"duckduckgo": TimeoutException("timed out"), "startpage": [{"title": "c"}]}
    assert json.loads(tools["web_search"]("borsa")) == [{"title": "c"}]
    assert FakeDDGS.calls == [("text", e) for e in ("duckduckgo", "keenable", "yahoo", "startpage")]


@pytest.mark.parametrize("answer", ["No results found.", "Keenable rate limit exceeded (429)",
                                    "Error performing search: timed out"])
def test_keenable_error_string_moves_to_next_engine(tools, answer):
    FakeDDGS.answers = {"duckduckgo": TimeoutException("x"), "keenable": answer, "yahoo": [{"title": "y"}]}
    assert json.loads(tools["web_search"]("borsa")) == [{"title": "y"}]
    assert [e for _, e in FakeDDGS.calls] == ["duckduckgo", "keenable", "yahoo"]


def test_keenable_results_stop_the_cascade(tools):
    FakeDDGS.answers = {"duckduckgo": TimeoutException("x"), "keenable": [{"title": "k"}], "yahoo": [{"title": "y"}]}
    assert json.loads(tools["web_search"]("borsa")) == [{"title": "k"}]
    assert [e for _, e in FakeDDGS.calls] == ["duckduckgo", "keenable"]


@pytest.fixture
def brave(monkeypatch, tmp_path):
    """Tool con chiave Brave; httpx.get registra le chiamate e risponde con `answer` (risposta o eccezione)."""
    FakeDDGS.calls, FakeDDGS.answers = [], {}
    monkeypatch.setattr(websearch, "DDGS", FakeDDGS)
    monkeypatch.setattr(websearch, "KeenableTools", FakeKeenable)
    seen = {"answer": httpx.Response(200, json={"grounding": {"generic": [
        {"title": "b", "url": "https://b.it", "snippets": ["s1", "s2"]}]}}, request=httpx.Request("GET", "x"))}

    def get(url, **kw):
        seen["kw"] = kw
        FakeDDGS.calls.append(("text", "brave"))
        if isinstance(seen["answer"], Exception):
            raise seen["answer"]
        return seen["answer"]

    monkeypatch.setattr(websearch.httpx, "get", get)
    seen["tool"] = {f.__name__: f for f in websearch.make_web_tools(Settings(data_dir=tmp_path, brave_api_key="k"))}["web_search"]
    return seen


def test_brave_is_first_and_stops_the_cascade(brave):
    out = json.loads(brave["tool"]("borsa"))
    assert out == [{"title": "b", "url": "https://b.it", "description": "s1 s2"}]   # snippet uniti in description
    assert FakeDDGS.calls == [("text", "brave")]
    assert brave["kw"]["headers"] == {"X-Subscription-Token": "k"}
    assert brave["kw"]["params"] == {"q": "borsa", "maximum_number_of_urls": 5, "maximum_number_of_tokens": 2048,
                                     "country": "IT", "search_lang": "it"}


@pytest.mark.parametrize("answer", [
    httpx.Response(429, request=httpx.Request("GET", "x")),
    httpx.ConnectTimeout("x"),
    httpx.Response(200, json={"grounding": {"generic": []}}, request=httpx.Request("GET", "x")),
])
def test_brave_failure_moves_to_duckduckgo(brave, answer):
    brave["answer"] = answer
    FakeDDGS.answers = {"duckduckgo": [{"title": "a"}]}
    assert json.loads(brave["tool"]("borsa")) == [{"title": "a"}]
    assert [e for _, e in FakeDDGS.calls] == ["brave", "duckduckgo"]


def test_brave_is_skipped_without_key(tools):
    FakeDDGS.answers = {"duckduckgo": [{"title": "a"}]}
    tools["web_search"]("borsa")
    assert FakeDDGS.calls == [("text", "duckduckgo")]


def _log(settings, engine, ok, age_s=0, n=1):
    with closing(sqlite3.connect(settings.database_file)) as c, c:
        c.execute("CREATE TABLE IF NOT EXISTS picobot_search_log(category TEXT, engine TEXT, ts REAL, ok INTEGER)")
        c.executemany("INSERT INTO picobot_search_log VALUES('text',?,?,?)", [(engine, time.time() - age_s, ok)] * n)


def test_engine_failing_recently_is_tried_last(tools, settings):
    _log(settings, "duckduckgo", 0, n=3)
    FakeDDGS.answers = {"duckduckgo": [{"title": "a"}], "keenable": [{"title": "k"}]}
    assert json.loads(tools["web_search"]("borsa")) == [{"title": "k"}]
    assert [e for _, e in FakeDDGS.calls] == ["keenable"]


def test_old_failures_do_not_count(tools, settings):
    _log(settings, "duckduckgo", 0, age_s=25 * 3600, n=3)
    FakeDDGS.answers = {"duckduckgo": [{"title": "a"}]}
    assert json.loads(tools["web_search"]("borsa")) == [{"title": "a"}]
    assert [e for _, e in FakeDDGS.calls] == ["duckduckgo"]


def test_attempts_are_logged(tools, settings):
    FakeDDGS.answers = {"duckduckgo": TimeoutException("x"), "keenable": [{"title": "k"}]}
    tools["web_search"]("borsa")
    with closing(sqlite3.connect(settings.database_file)) as c:
        assert dict(c.execute("SELECT engine, ok FROM picobot_search_log")) == {"duckduckgo": 0, "keenable": 1}


def test_news_has_its_own_engines(tools):
    FakeDDGS.answers = {"bing": [{"title": "n"}]}
    assert json.loads(tools["search_news"]("borsa")) == [{"title": "n"}]
    assert FakeDDGS.calls == [("news", "duckduckgo"), ("news", "bing")]


def test_no_results_anywhere_is_a_message_not_an_error(tools):
    out = tools["web_search"]("borsa")
    assert "Nessun risultato" in out
    assert [e for _, e in FakeDDGS.calls] == [e for e in websearch.TEXT_ENGINES if e != "brave"]   # fixture senza chiave


# ---------------- Brave: news, locale, taglio query, 200 vuoto, metadati, log ----------------
def test_brave_locale_mappings_and_malformed_safe():
    assert websearch._brave_locale("it-it") == {"country": "IT", "search_lang": "it"}
    assert websearch._brave_locale("uk-en") == {"country": "GB", "search_lang": "en"}
    assert websearch._brave_locale("wt-wt") == {"country": "ALL"}
    assert websearch._brave_locale("tw-tzh") == {"country": "TW", "search_lang": "zh-hant"}
    assert websearch._brave_locale("cn-zh") == {"country": "CN", "search_lang": "zh-hans"}
    assert websearch._brave_locale("jp-jp") == {"country": "JP", "search_lang": "jp"}
    assert websearch._brave_locale("br-pt") == {"country": "BR", "search_lang": "pt-br"}
    for odd in ("", "it", "zh-hans-cn", "12-34"):
        assert websearch._brave_locale(odd) == {}


def test_brave_422_with_locale_retries_once_without_locale(monkeypatch, tmp_path):
    FakeDDGS.calls, FakeDDGS.answers = [], {}
    monkeypatch.setattr(websearch, "DDGS", FakeDDGS)
    monkeypatch.setattr(websearch, "KeenableTools", FakeKeenable)
    seen_params: list[dict] = []

    def get(url, **kw):
        seen_params.append(kw["params"])
        if len(seen_params) == 1:
            return httpx.Response(422, json={"error": {"code": "VALIDATION"}}, request=httpx.Request("GET", url))
        return httpx.Response(200, json={"grounding": {"generic": [
            {"title": "ok", "url": "https://ok.it", "snippets": ["s"]}]}}, request=httpx.Request("GET", url))

    monkeypatch.setattr(websearch.httpx, "get", get)
    t = {f.__name__: f for f in websearch.make_web_tools(Settings(data_dir=tmp_path, brave_api_key="k", region="zz-zz"))}
    out = json.loads(t["web_search"]("test"))
    assert out[0]["title"] == "ok" and len(seen_params) == 2
    assert "country" in seen_params[0] and "country" not in seen_params[1]


def test_brave_query_trimmed_to_word_and_char_limits(brave):
    # Limite di 400 caratteri sul confine di parola (44 parole da 8 car. + 43 spazi = 395 car.)
    long_chars = " ".join(f"parola{i:02d}" for i in range(70))
    brave["tool"](long_chars)
    sent_chars = brave["kw"]["params"]["q"]
    assert len(sent_chars) == 395 <= 400 and sent_chars.endswith("parola43")

    # Limite di 50 parole corte
    long_words = " ".join(f"w{i}" for i in range(70))
    brave["tool"](long_words)
    sent_words = brave["kw"]["params"]["q"]
    assert len(sent_words.split()) == 50 and sent_words.endswith("w49")


def test_brave_empty_200_falls_through_without_penalizing_24h_score(monkeypatch, tmp_path):
    FakeDDGS.calls, FakeDDGS.answers = [], {"duckduckgo": [{"title": "ddg"}]}
    monkeypatch.setattr(websearch, "DDGS", FakeDDGS)
    monkeypatch.setattr(websearch, "KeenableTools", FakeKeenable)
    responses = iter([
        httpx.Response(200, json={"grounding": {"generic": []}}, request=httpx.Request("GET", "x")),
        httpx.Response(200, json={"grounding": {"generic": [
            {"title": "brave2", "url": "https://b.it", "snippets": ["ok"]}]}}, request=httpx.Request("GET", "x")),
    ])

    def get(url, **kw):
        FakeDDGS.calls.append(("text", "brave"))
        return next(responses)

    monkeypatch.setattr(websearch.httpx, "get", get)
    s = Settings(data_dir=tmp_path, brave_api_key="k")
    t = {f.__name__: f for f in websearch.make_web_tools(s)}["web_search"]

    # Prima ricerca: Brave risponde 200 vuoto -> ripiega su DuckDuckGo
    assert json.loads(t("codice_inesistente_xyz")) == [{"title": "ddg"}]
    assert [e for _, e in FakeDDGS.calls] == ["brave", "duckduckgo"]

    # Seconda ricerca: Brave NON e' stato penalizzato in picobot_search_log, quindi resta il PRIMO motore!
    FakeDDGS.calls.clear()
    assert json.loads(t("seconda query"))[0]["title"] == "brave2"
    assert [e for _, e in FakeDDGS.calls] == ["brave"]


def test_brave_extracts_date_from_sources_and_respects_brave_max_tokens(monkeypatch, tmp_path):
    monkeypatch.setattr(websearch, "DDGS", FakeDDGS)
    monkeypatch.setattr(websearch, "KeenableTools", FakeKeenable)
    captured = {}

    def get(url, **kw):
        captured["params"] = kw["params"]
        return httpx.Response(200, json={
            "grounding": {"generic": [{"title": "Art", "url": "https://e.it/a", "snippets": ["testo"]}]},
            "sources": {"https://e.it/a": {"age": ["15 Dec 2026", "2026-12-15", "6 days ago", "2026-12-15T00:00:00Z"]}},
        }, request=httpx.Request("GET", url))

    monkeypatch.setattr(websearch.httpx, "get", get)
    s = Settings(data_dir=tmp_path, brave_api_key="k", brave_max_tokens=4096)
    out = json.loads({f.__name__: f for f in websearch.make_web_tools(s)}["web_search"]("energia"))
    assert captured["params"]["maximum_number_of_tokens"] == 4096
    assert out == [{"title": "Art", "url": "https://e.it/a", "description": "testo", "date": "2026-12-15"}]


def test_brave_news_first_and_plan_error_isolates_news_from_web(monkeypatch, tmp_path, caplog):
    import logging

    FakeDDGS.calls, FakeDDGS.answers = [], {"duckduckgo": [{"title": "ddg-news"}]}
    monkeypatch.setattr(websearch, "DDGS", FakeDDGS)
    monkeypatch.setattr(websearch, "KeenableTools", FakeKeenable)
    mode = {"news": "ok"}

    def get(url, **kw):
        cat = "news" if "/news/" in url else "text"
        FakeDDGS.calls.append((cat, "brave"))
        if cat == "news" and mode["news"] == "ok":
            return httpx.Response(200, json={"results": [{
                "title": "Notizia", "url": "https://ansa.it/1", "description": "Dettaglio",
                "page_age": "2026-12-21T10:00:00", "meta_url": {"hostname": "ansa.it"},
            }]}, request=httpx.Request("GET", f"{url}?q=querySegreta123"))
        if cat == "news":
            return httpx.Response(400, json={"error": {"code": "OPTION_NOT_IN_PLAN"}},
                                  request=httpx.Request("GET", f"{url}?q=querySegreta123"))
        return httpx.Response(200, json={"grounding": {"generic": [
            {"title": "web-ok", "url": "https://w.it", "snippets": ["w"]}]}},
            request=httpx.Request("GET", f"{url}?q=querySegreta123"))

    monkeypatch.setattr(websearch.httpx, "get", get)
    s = Settings(data_dir=tmp_path, brave_api_key="k")
    t = {f.__name__: f for f in websearch.make_web_tools(s)}

    # 1. News con Brave funzionante: data e fonte estratti
    n1 = json.loads(t["search_news"]("piazza affari"))
    assert n1 == [{"title": "Notizia", "url": "https://ansa.it/1", "description": "Dettaglio",
                   "date": "2026-12-21T10:00:00", "source": "ansa.it"}]

    # 2. Se il piano non include News (400 OPTION_NOT_IN_PLAN): fallback a DuckDuckGo, log SENZA querySegreta123,
    #    e Brave resta comunque il PRIMO motore per web_search!
    s2 = Settings(data_dir=tmp_path / "d2", brave_api_key="k")
    t2 = {f.__name__: f for f in websearch.make_web_tools(s2)}
    mode["news"] = "no_plan"
    FakeDDGS.calls.clear()
    with caplog.at_level(logging.INFO, logger="picobot.tools.websearch"):
        n2 = json.loads(t2["search_news"]("querySegreta123"))
    assert n2 == [{"title": "ddg-news"}]
    assert "HTTP 400 (OPTION_NOT_IN_PLAN)" in caplog.text
    assert "querySegreta123" not in caplog.text

    FakeDDGS.calls.clear()
    assert json.loads(t2["web_search"]("querySegreta123"))[0]["title"] == "web-ok"
    assert FakeDDGS.calls == [("text", "brave")]


def test_unexpected_engine_exception_isolated_in_cascade(monkeypatch, tmp_path):
    FakeDDGS.calls, FakeDDGS.answers = [], {"duckduckgo": [{"title": "salvato"}]}
    monkeypatch.setattr(websearch, "DDGS", FakeDDGS)
    monkeypatch.setattr(websearch, "KeenableTools", FakeKeenable)

    def boom(*a, **kw):
        raise RuntimeError("schema inatteso")

    monkeypatch.setattr(websearch, "_ask_brave", boom)
    t = {f.__name__: f for f in websearch.make_web_tools(Settings(data_dir=tmp_path, brave_api_key="k"))}
    assert json.loads(t["web_search"]("test")) == [{"title": "salvato"}]
