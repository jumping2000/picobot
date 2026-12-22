"""Ricerca web e notizie a cascata: un motore alla volta, nell'ordine dato; il successivo solo se il precedente
non trova nulla.

Con backend="auto" ddgs interroga piu' motori in parallelo, Wikipedia e Grokipedia sempre per prime e gli altri in
ordine casuale: molte richieste a vuoto e, se DuckDuckGo non capita in tempo, nessun risultato.

L'ordine scritto qui e' quello di partenza: prima di ogni ricerca i motori si riordinano per tasso di successo nelle
ultime 24 ore (tabella picobot_search_log nel DB, separata tra 'text' e 'news'). Chi non ha dati vale 1.0, quindi dopo
24 ore senza tentativi un motore caduto viene riprovato. Statistiche:
SELECT category, engine, COUNT(*), AVG(ok) FROM picobot_search_log GROUP BY category, engine.
"""
import json
import logging
import sqlite3
import time
from contextlib import closing
from typing import Any

import httpx
from agno.tools.keenable import KeenableTools
from ddgs import DDGS
from ddgs.exceptions import DDGSException

from ..config import Settings

logger = logging.getLogger(__name__)

# Brave non usa lo scraping di ddgs (429), ma l'API REST ufficiale con BRAVE_API_KEY (senza chiave viene saltato):
# - web_search -> endpoint LLM Context (/res/v1/llm/context): estratti di pagina pronti per l'LLM + data da sources;
# - search_news -> endpoint News Search (/res/v1/news/search): se il piano non include News (400/403), la cascata
#   passa a DuckDuckGo e penalizza Brave solo nella categoria 'news'.
# Chiamata diretta via httpx invece di Agno BraveSearchTools (il pacchetto brave-search fissa httpx<0.26).
BRAVE_URL = "https://api.search.brave.com/res/v1/llm/context"
BRAVE_NEWS_URL = "https://api.search.brave.com/res/v1/news/search"
BRAVE_TOKENS = 2048
BRAVE_MAX_CHARS, BRAVE_MAX_WORDS = 400, 50
TEXT_ENGINES = ("brave", "duckduckgo", "keenable", "yahoo", "startpage", "mojeek")
NEWS_ENGINES = ("brave", "duckduckgo", "bing", "yahoo")
NO_RESULTS = "Nessun risultato da nessun motore di ricerca: riprova con una query piu' breve o con parole diverse."
WINDOW_S, KEEP_S = 24 * 3600, 7 * 24 * 3600
SQL_CREATE = "CREATE TABLE IF NOT EXISTS picobot_search_log(category TEXT, engine TEXT, ts REAL, ok INTEGER)"
SQL_RATES = "SELECT engine, AVG(ok) FROM picobot_search_log WHERE category=? AND ts>? GROUP BY engine"
SQL_PURGE = "DELETE FROM picobot_search_log WHERE ts<?"
SQL_INSERT = "INSERT INTO picobot_search_log VALUES(?,?,?,?)"

_COUNTRY_MAP = {"uk": "GB", "wt": "ALL"}
_LANG_MAP = {"tzh": "zh-hant", "zh": "zh-hans", "ja": "jp", "kr": "ko", "no": "nb"}


def _brave_locale(region: str) -> dict[str, str]:
    """Traduce `web.region` (formato DDGS, es. `it-it`, `uk-en`, `wt-wt`) nei parametri ISO di Brave Search API."""
    parts = (region or "").strip().lower().split("-")
    if len(parts) != 2 or not all(p.isalpha() for p in parts):
        return {}
    raw_c, raw_l = parts
    country = _COUNTRY_MAP.get(raw_c, raw_c.upper())
    if country == "ALL":
        return {"country": "ALL"}
    if len(country) != 2:
        return {}
    lang = _LANG_MAP.get(raw_l, raw_l)
    if (country, lang) == ("BR", "pt"):
        lang = "pt-br"
    elif (country, lang) == ("PT", "pt"):
        lang = "pt-pt"
    return {"country": country, "search_lang": lang}


def _trim_brave_query(query: str) -> str:
    """Rispetta i limiti di Brave Search API (max 50 parole e 400 caratteri) tagliando sul confine di parola."""
    words = (query or "").split()[:BRAVE_MAX_WORDS]
    out = " ".join(words)
    if len(out) <= BRAVE_MAX_CHARS:
        return out
    cut = out.rfind(" ", 0, BRAVE_MAX_CHARS + 1)
    return out[:cut] if cut > 0 else out[:BRAVE_MAX_CHARS]


def _brave_error_summary(exc: BaseException) -> str:
    """Sintesi diagnostica dell'errore Brave per il log (mai l'URL con `?q=<query>` ne' la chiave)."""
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        code = ""
        try:
            err_obj = exc.response.json().get("error")
            if isinstance(err_obj, dict) and err_obj.get("code"):
                code = f" ({err_obj['code']})"
        except Exception:  # noqa: BLE001
            pass
        return f"HTTP {exc.response.status_code}{code}"
    return type(exc).__name__


def _parse_brave_text(data: dict[str, Any]) -> list[dict[str, Any]]:
    grounding = data.get("grounding")
    found = grounding.get("generic") if isinstance(grounding, dict) else None
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    out: list[dict[str, Any]] = []
    for x in found or ():
        if not isinstance(x, dict):
            continue
        url = x.get("url")
        item: dict[str, Any] = {
            "title": x.get("title"),
            "url": url,
            "description": " ".join(str(s) for s in (x.get("snippets") or ()) if s),
        }
        src_meta = sources.get(url) if url else None
        age = src_meta.get("age") if isinstance(src_meta, dict) else None
        if isinstance(age, list) and len(age) > 1 and age[1]:
            item["date"] = age[1]
        out.append(item)
    return out


def _parse_brave_news(data: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for x in data.get("results") or ():
        if not isinstance(x, dict):
            continue
        item: dict[str, Any] = {
            "title": x.get("title"),
            "url": x.get("url"),
            "description": x.get("description") or "",
        }
        if date := (x.get("page_age") or x.get("age")):
            item["date"] = date
        meta = x.get("meta_url")
        if isinstance(meta, dict) and meta.get("hostname"):
            item["source"] = meta["hostname"]
        out.append(item)
    return out


def _ask_brave(s: Settings, category: str, query: str, max_results: int) -> tuple[list[dict[str, Any]], bool | None]:
    """Interroga Brave Search API.

    Ritorna `(risultati, health)`:
    - `health = True`: HTTP 200 con risultati;
    - `health = None`: HTTP 200 senza match per questa query (passa al motore successivo senza penalizzare Brave);
    - `health = False`: errore HTTP, quota, piano o rete (registra `ok=0` in picobot_search_log).
    """
    q = _trim_brave_query(query)
    if not q:
        return [], None
    locale = _brave_locale(s.region)
    headers = {"X-Subscription-Token": s.brave_api_key}
    if category == "news":
        url = BRAVE_NEWS_URL
        base_params: dict[str, Any] = {"q": q, "count": max(1, min(max_results, 50))}
    else:
        url = BRAVE_URL
        base_params = {
            "q": q,
            "maximum_number_of_urls": max_results,
            "maximum_number_of_tokens": s.brave_max_tokens,
        }
    try:
        r = httpx.get(url, headers=headers, timeout=10, params={**base_params, **locale})
        if r.status_code == 422 and locale:
            r = httpx.get(url, headers=headers, timeout=10, params=base_params)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            raise ValueError("JSON root non valida")
    except (httpx.HTTPError, ValueError) as e:
        logger.info("%s brave: %s", category, _brave_error_summary(e))
        return [], False
    items = _parse_brave_news(data) if category == "news" else _parse_brave_text(data)
    return items, (True if items else None)


def make_web_tools(s: Settings) -> list:
    def db() -> sqlite3.Connection:
        s.data_dir.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(s.database_file, timeout=10)
        c.execute(SQL_CREATE)
        return c

    def ranked(category: str, engines: tuple[str, ...]) -> list[str]:
        # shortcut: un motore a intermittenza resta a meta' classifica; va bene finche' i motori sono pochi
        try:
            with closing(db()) as c:
                rate = dict(c.execute(SQL_RATES, (category, time.time() - WINDOW_S)))
        except sqlite3.Error as e:   # le statistiche non devono bloccare la ricerca
            logger.warning("statistiche ricerca non leggibili: %s", e)
            rate = {}
        return sorted(engines, key=lambda e: -rate.get(e, 1.0))   # sorted e' stabile: a parita' vale l'ordine scritto

    def record(category: str, engine: str, ok: bool) -> None:
        try:
            with closing(db()) as c, c:
                c.execute(SQL_PURGE, (time.time() - KEEP_S,))
                c.execute(SQL_INSERT, (category, engine, time.time(), int(ok)))
        except sqlite3.Error as e:
            logger.warning("statistiche ricerca non scrivibili: %s", e)

    def ask(engine: str, category: str, query: str, max_results: int) -> tuple[list, bool | None]:
        if engine == "brave":
            return _ask_brave(s, category, query, max_results)
        if engine == "keenable":
            out = KeenableTools(format="json", max_results=max_results, timeout=10).web_search(query)
            try:
                res = json.loads(out)["results"]
                return res, bool(res)
            except (ValueError, KeyError, TypeError):   # Keenable segnala gli errori con una stringa, non con un'eccezione
                logger.info("%s keenable: nessun risultato valido", category)
                return [], False
        res = getattr(DDGS(timeout=10), category)(query, backend=engine, region=s.region, max_results=max_results)
        return res, bool(res)

    def cascade(category: str, engines: tuple[str, ...], query: str, max_results: int) -> str:
        for engine in ranked(category, engines):
            try:
                results, health = ask(engine, category, query, max_results)
            except DDGSException as e:
                logger.info("%s %s: %s, provo il motore successivo", category, engine, type(e).__name__)
                results, health = [], False
            except Exception as e:  # noqa: BLE001
                logger.warning("%s %s: errore imprevisto (%s), provo il motore successivo",
                               category, engine, type(e).__name__)
                results, health = [], False
            if health is not None:
                record(category, engine, health)
            if results:
                return json.dumps(results, indent=2, ensure_ascii=False)
        return NO_RESULTS

    def web_search(query: str, max_results: int = 5) -> str:
        """Cerca sul web.

        Args:
            query: cosa cercare
            max_results: numero massimo di risultati (default 5)
        """
        engines = tuple(e for e in TEXT_ENGINES if e != "brave" or s.brave_api_key)
        return cascade("text", engines, query, max_results)

    def search_news(query: str, max_results: int = 5) -> str:
        """Cerca le notizie piu' recenti.

        Args:
            query: cosa cercare
            max_results: numero massimo di risultati (default 5)
        """
        engines = tuple(e for e in NEWS_ENGINES if e != "brave" or s.brave_api_key)
        return cascade("news", engines, query, max_results)

    return [web_search, search_news]
