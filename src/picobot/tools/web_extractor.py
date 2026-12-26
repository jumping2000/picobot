"""Estrazione profonda da pagine web: fetch a 2 livelli con difese SSRF + Context Firewall stateless.

- Livello 1 (default): curl_cffi AsyncSession con impersonate="chrome", redirect hop-by-hop validati contro
  rete locale/privata (riusa web.py), pinning DNS anti-rebinding via CURLOPT_RESOLVE, verifica PRIMARY_IP,
  streaming con tetto web.MAX_BYTES (5 MB) e Content-Type testuali ammessi.
- Livello 2 (opzionale): endpoint HTTP esterno di rendering JS (web.js_renderer_url: crawl4ai o generic),
  invocato con render_js=True oppure automaticamente su 403/429/503, gusci SPA vuoti o pagine challenge.
- Context Firewall: sub-agent Agno stateless senza tool ne' memoria; sotto web_extract_chunk_chars una sola
  chiamata, sopra map-reduce parallelo (max 4). Il contenuto della pagina resta sempre DATO NON FIDATO.
"""
import asyncio
import ipaddress
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx
from agno.agent import Agent
from bs4 import BeautifulSoup, Comment
from curl_cffi import CurlInfo, CurlOpt
from curl_cffi.requests import AsyncSession
from markdownify import markdownify as html_to_md

from .. import prompts, web
from ..config import Settings
from ..context import get_ctx
from ..documents import DocumentError, split_chunks
from ..models import make_extractor_model

logger = logging.getLogger(__name__)

STRUCTURED_META_MAX_CHARS = 12_000
MIN_HTML_CHARS = 200
MIN_STRUCTURED_CHARS = 20
SPA_MIN_CHARS = 400
SPA_BODY_MIN_CHARS = 800
CHALLENGE_MAX_CHARS = 6_000
MAP_CONCURRENCY = 4
NO_RELEVANT_DATA = "NESSUN_DATO_RILEVANTE"
ESCALATION_STATUSES = frozenset({403, 429, 503})
_SKIP_SCHEMES = ("#", "javascript:", "mailto:", "tel:", "data:")

_ALLOWED_EXACT_CTYPES = frozenset({
    "text/html",
    "application/xhtml+xml",
    "application/json",
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/xml",
    "text/xml",
    "application/rss+xml",
    "application/atom+xml",
})

_CHALLENGE_MARKERS = (
    "just a moment...",
    "cf-browser-verification",
    "checking your browser",
    "enable javascript and cookies to continue",
    "attention required! | cloudflare",
    "_incapsula_resource",
    "datadome",
)

_SPA_ROOT_RE = re.compile(r'<div[^>]+id=["\'](?:root|app|__next|__nuxt)["\']', re.I)
_NOSCRIPT_JS_RE = re.compile(r"<noscript[^>]*>.*?(?:enable javascript|javascript is required|abilita javascript).*?</noscript>", re.I | re.S)
_CHARSET_META_RE = re.compile(rb'<meta[^>]+charset=["\']?([A-Za-z0-9._-]+)', re.I)
_MULTI_NL_RE = re.compile(r"\n{3,}")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_COOKIE_BANNER_RE = re.compile(
    r"(?:cybotcookiebot|onetrust-consent|iubenda-cs-banner|cmplz-cookiebanner|"
    r"(?:^|[-_\s])(?:cookie[-_]?banner|cookie[-_]?consent|gdpr[-_]?banner)(?:$|[-_\s]))",
    re.I,
)
_PROTECTED_TAGS = frozenset({"html", "body", "main", "article"})
_MD_LINK_LINE_RE = re.compile(r"^[-*\s]*\[.+\]\(.+\)$")


class WebFetchError(Exception):
    """Errore leggibile durante il download o la validazione di una pagina web."""


@dataclass
class FetchResult:
    body: str
    final_url: str
    content_type: str
    tier: str
    status_code: int = 200


def _size_label(n: int) -> str:
    return f"{n // 1024 // 1024} MB" if n >= 1024 * 1024 else f"{n} byte"


def _mime_type(header_value: str) -> str:
    return (header_value or "").split(";", 1)[0].strip().lower()


def _is_allowed_ctype(ctype: str) -> bool:
    mime = _mime_type(ctype)
    if not mime:
        return True
    return mime in _ALLOWED_EXACT_CTYPES or mime.endswith("+json") or mime.endswith("+xml")


def _is_json_ctype(ctype: str) -> bool:
    mime = _mime_type(ctype)
    return mime == "application/json" or mime.endswith("+json")


def _is_plain_or_xml_ctype(ctype: str) -> bool:
    mime = _mime_type(ctype)
    return (
        mime in ("text/plain", "text/markdown", "text/csv", "application/xml", "text/xml",
                 "application/rss+xml", "application/atom+xml")
        or mime.endswith("+xml")
    )


def _is_html_ctype(ctype: str, body: str = "") -> bool:
    mime = _mime_type(ctype)
    if mime in ("text/html", "application/xhtml+xml"):
        return True
    if not mime:
        head = body.lstrip()[:64].lower()
        return head.startswith(("<!doctype", "<html", "<head", "<body", "<div", "<main"))
    return False


def _extract_header_charset(ctype: str) -> str | None:
    m = re.search(r"charset=[\"']?([A-Za-z0-9._-]+)", ctype or "", re.I)
    return m.group(1) if m else None


def _decode_bytes(data: bytes, ctype: str) -> str:
    charset = _extract_header_charset(ctype)
    if not charset:
        m = _CHARSET_META_RE.search(data[:4096])
        if m:
            charset = m.group(1).decode("ascii", errors="ignore")
    try:
        return data.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def _header_get(headers: Any, name: str) -> str:
    if not headers:
        return ""
    if hasattr(headers, "get"):
        val = headers.get(name)
        if val is not None:
            return str(val)
        val = headers.get(name.lower())
        if val is not None:
            return str(val)
    target = name.lower()
    if hasattr(headers, "items"):
        for k, v in headers.items():
            if str(k).lower() == target:
                return str(v)
    return ""


def _resolve_entry(target: httpx.URL, ips: list[str]) -> str | None:
    """Costruisce la voce CURLOPT_RESOLVE per fissare l'IP pubblico verificato (anti-DNS-rebinding)."""
    if not ips or not target.raw_host:
        return None
    ascii_host = target.raw_host.decode("ascii")
    try:
        ipaddress.ip_address(ascii_host)
        return None  # gia' un IP letterale: nessun DNS da fissare
    except ValueError:
        pass
    port = target.port or (443 if target.scheme == "https" else 80)
    pin_ip = ips[0].split("%")[0]
    if ":" in pin_ip:
        pin_ip = f"[{pin_ip}]"
    return f"{ascii_host}:{port}:{pin_ip}"


def _primary_ip(resp: Any) -> str | None:
    infos = getattr(resp, "infos", None)
    if isinstance(infos, dict) and CurlInfo.PRIMARY_IP in infos:
        raw = infos[CurlInfo.PRIMARY_IP]
        if isinstance(raw, bytes):
            raw = raw.decode("ascii", errors="ignore")
        ip = str(raw).strip()
        return ip or None
    direct = getattr(resp, "primary_ip", None)
    if direct:
        if isinstance(direct, bytes):
            direct = direct.decode("ascii", errors="ignore")
        ip = str(direct).strip()
        return ip or None
    return None


def _default_session_factory(*, curl_options: dict | None = None, curl_infos: list | None = None) -> AsyncSession:
    return AsyncSession(
        impersonate="chrome",
        curl_options=curl_options,
        curl_infos=curl_infos,
    )


async def _fetch_level1(
    url: str,
    *,
    timeout_s: float,
    session_factory: Callable[..., Any] | None = None,
) -> FetchResult:
    factory = session_factory or _default_session_factory
    current = url
    try:
        async with asyncio.timeout(timeout_s):
            for _ in range(web.MAX_REDIRECTS + 1):
                try:
                    target, ips = await web.resolve_public_url(current, "la pagina")
                except DocumentError as e:
                    raise WebFetchError(str(e)) from None

                via_proxy = web.via_proxy(target)
                curl_options = None
                if not via_proxy:
                    entry = _resolve_entry(target, ips)
                    if entry:
                        curl_options = {CurlOpt.RESOLVE: [entry]}

                async with factory(curl_options=curl_options, curl_infos=[CurlInfo.PRIMARY_IP]) as session:
                    try:
                        async with session.stream(
                            "GET",
                            str(target),
                            allow_redirects=False,
                            timeout=timeout_s,
                        ) as resp:
                            if not via_proxy:
                                peer_ip = _primary_ip(resp)
                                if peer_ip and not web.is_public_ip(peer_ip):
                                    raise WebFetchError("Indirizzo non consentito (rete locale o privata).")

                            status = int(resp.status_code)
                            if 300 <= status < 400:
                                location = _header_get(resp.headers, "location")
                                if location:
                                    try:
                                        current = str(target.join(location))
                                    except (httpx.InvalidURL, ValueError):
                                        raise WebFetchError("Redirect verso un URL non valido.") from None
                                    continue

                            if status in ESCALATION_STATUSES:
                                return FetchResult(
                                    body="",
                                    final_url=str(target),
                                    content_type="",
                                    tier="http_fast",
                                    status_code=status,
                                )
                            if status >= 400:
                                raise WebFetchError(f"Impossibile scaricare la pagina (HTTP {status}).")

                            ctype = _header_get(resp.headers, "content-type")
                            if not _is_allowed_ctype(ctype):
                                raise WebFetchError(
                                    f"Il link non è una pagina web testuale (Content-Type: {_mime_type(ctype)})."
                                )

                            buf = bytearray()
                            async for chunk in resp.aiter_content():
                                if not chunk:
                                    continue
                                buf += chunk
                                if len(buf) > web.MAX_BYTES:
                                    raise WebFetchError(f"Pagina troppo grande (max {_size_label(web.MAX_BYTES)}).")

                            return FetchResult(
                                body=_decode_bytes(bytes(buf), ctype),
                                final_url=str(target),
                                content_type=ctype,
                                tier="http_fast",
                                status_code=status,
                            )
                    except WebFetchError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        raise WebFetchError(f"Impossibile scaricare la pagina ({type(e).__name__}).") from e
    except TimeoutError:
        raise WebFetchError(f"Pagina troppo lenta (oltre {int(timeout_s)} s).") from None
    raise WebFetchError("Troppi redirect.")


def _extract_crawl4ai_markdown(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("fit_markdown", "raw_markdown", "markdown"):
            if isinstance(value.get(key), str) and value[key].strip():
                return value[key]
    return ""


async def _fetch_level2(
    s: Settings,
    url: str,
    *,
    tier: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FetchResult:
    endpoint = s.js_renderer_url.strip()
    if not endpoint:
        raise WebFetchError("render_js=True richiesto, ma web.js_renderer_url non è configurato.")
    try:
        await web.check_public_url(url)
    except DocumentError as e:
        raise WebFetchError(str(e)) from None

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if s.js_renderer_api_key:
        headers["Authorization"] = f"Bearer {s.js_renderer_api_key}"

    if s.js_renderer_type == "crawl4ai":
        post_url = f"{endpoint.rstrip('/')}/crawl"
        payload: dict[str, Any] = {"urls": [url]}
    else:
        post_url = endpoint
        payload = {"url": url}

    try:
        async with asyncio.timeout(s.web_extract_timeout_s):
            async with httpx.AsyncClient(timeout=s.web_extract_timeout_s, transport=transport) as client:
                r = await client.post(post_url, json=payload, headers=headers)
    except TimeoutError:
        raise WebFetchError(f"Rendering JS troppo lento (oltre {s.web_extract_timeout_s} s).") from None
    except httpx.HTTPError as e:
        raise WebFetchError(f"Renderer JS non raggiungibile ({type(e).__name__}).") from e

    if r.status_code >= 400:
        raise WebFetchError(f"Renderer JS in errore (HTTP {r.status_code}).")

    resp_ctype = _mime_type(r.headers.get("content-type", ""))
    final_url = url
    body = ""
    out_ctype = "text/html"

    if s.js_renderer_type == "crawl4ai" or resp_ctype == "application/json" or resp_ctype.endswith("+json"):
        try:
            data = r.json()
        except ValueError:
            raise WebFetchError("Risposta JSON non valida dal renderer JS.") from None
        if not isinstance(data, dict):
            raise WebFetchError("Risposta JSON non valida dal renderer JS.")
        entry: dict[str, Any] = data
        if isinstance(data.get("results"), list) and data["results"] and isinstance(data["results"][0], dict):
            entry = data["results"][0]
        if entry.get("success") is False:
            raise WebFetchError("Rendering JS fallito per la pagina richiesta.")
        candidate_url = entry.get("redirected_url") or entry.get("final_url") or entry.get("url")
        if isinstance(candidate_url, str) and candidate_url.strip():
            final_url = candidate_url.strip()
        if isinstance(entry.get("html"), str) and entry["html"].strip():
            body, out_ctype = entry["html"], "text/html"
        elif isinstance(entry.get("cleaned_html"), str) and entry["cleaned_html"].strip():
            body, out_ctype = entry["cleaned_html"], "text/html"
        else:
            md = _extract_crawl4ai_markdown(entry.get("markdown"))
            if not md and isinstance(entry.get("content"), str):
                md = entry["content"]
            body, out_ctype = md, "text/markdown"
    elif resp_ctype in ("text/html", "application/xhtml+xml", "text/plain", "text/markdown", ""):
        body = r.text
        out_ctype = resp_ctype or "text/html"
    else:
        raise WebFetchError(f"Content-Type non supportato dal renderer JS ({resp_ctype}).")

    if final_url != url:
        try:
            await web.check_public_url(final_url)
        except DocumentError as e:
            raise WebFetchError(str(e)) from None

    if len(body.encode("utf-8")) > web.MAX_BYTES:
        raise WebFetchError(f"Pagina troppo grande (max {_size_label(web.MAX_BYTES)}).")

    return FetchResult(body=body, final_url=final_url, content_type=out_ctype, tier=tier, status_code=200)


def _extract_structured_meta(soup: BeautifulSoup) -> str:
    parts: list[str] = []
    if soup.title and soup.title.string:
        title = " ".join(soup.title.string.split())
        if title:
            parts.append(f"- Titolo: {title}")
    meta_desc = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)}) or soup.find(
        "meta", attrs={"property": re.compile(r"^og:description$", re.I)}
    )
    if meta_desc and meta_desc.get("content"):
        desc = " ".join(str(meta_desc["content"]).split())
        if desc:
            parts.append(f"- Descrizione: {desc}")

    ld_blocks: list[str] = []
    used = 0
    for tag in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = tag.string or tag.get_text() or ""
        raw = raw.strip()
        if not raw:
            continue
        try:
            compact = json.dumps(json.loads(raw), ensure_ascii=False, separators=(",", ":"))
        except ValueError:
            compact = " ".join(raw.split())
        remaining = STRUCTURED_META_MAX_CHARS - used
        if remaining <= 0:
            break
        piece = compact[:remaining]
        ld_blocks.append(piece)
        used += len(piece)
    if ld_blocks:
        parts.append("- Dati strutturati (JSON-LD):\n```json\n" + "\n".join(ld_blocks) + "\n```")

    return "### Metadati pagina\n" + "\n".join(parts) if parts else ""


def _clean_html(html: str, final_url: str) -> tuple[str, str]:
    """Ritorna (cleaned_markdown_con_meta, body_markdown_senza_meta)."""
    soup = BeautifulSoup(html, "html.parser")
    meta_block = _extract_structured_meta(soup)

    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()
    for tag in soup(["script", "style", "svg", "noscript", "iframe", "canvas", "template"]):
        tag.decompose()

    for tag in list(soup.find_all(True)):
        if tag.decomposed or tag.parent is None or tag.name in _PROTECTED_TAGS:
            continue
        if tag.has_attr("hidden"):
            tag.decompose()
            continue
        ident = " ".join(
            [str(tag.get("id") or ""), *(tag.get("class") or [])]
        ).strip()
        if ident and _COOKIE_BANNER_RE.search(ident):
            if tag.find(["main", "article"]):
                continue
            tag.decompose()

    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        low = href.lower()
        if not href or low.startswith(_SKIP_SCHEMES):
            if low.startswith("javascript:"):
                a.unwrap()
            continue
        a["href"] = urljoin(final_url, href)

    for img in soup.find_all("img"):
        alt = str(img.get("alt") or img.get("title") or img.get("aria-label") or "").strip()
        if len(alt) >= 2:
            img.replace_with(f" {alt} ")
        else:
            img.decompose()

    for a in list(soup.find_all("a")):
        if a.parent is not None and not a.get_text(strip=True):
            a.decompose()

    body_md = html_to_md(str(soup), heading_style="ATX")
    body_md = _MULTI_SPACE_RE.sub(" ", body_md)
    deduped_lines: list[str] = []
    prev_link_line: str | None = None
    for raw_line in body_md.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if stripped and _MD_LINK_LINE_RE.match(stripped):
            if stripped == prev_link_line:
                continue
            prev_link_line = stripped
        elif stripped:
            prev_link_line = None
        deduped_lines.append(line)
    body_md = "\n".join(deduped_lines)
    body_md = _MULTI_NL_RE.sub("\n\n", body_md).strip()

    if meta_block and body_md:
        return f"{meta_block}\n\n---\n\n{body_md}", body_md
    if meta_block:
        return meta_block, body_md
    return body_md, body_md


def _clean_non_html(body: str, ctype: str) -> str:
    if _is_json_ctype(ctype):
        try:
            pretty = json.dumps(json.loads(body), ensure_ascii=False, indent=2)
        except ValueError:
            pretty = body.strip()
        return f"```json\n{pretty}\n```" if pretty else ""
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    text = _MULTI_NL_RE.sub("\n\n", text).strip()
    return text


def _needs_js_escalation(raw_html: str, cleaned_md: str, body_md: str) -> bool:
    if len(cleaned_md) < SPA_MIN_CHARS:
        return True
    low_html = raw_html.lower()
    low_md = cleaned_md.lower()
    if len(cleaned_md) < CHALLENGE_MAX_CHARS and any(m in low_md or m in low_html for m in _CHALLENGE_MARKERS):
        return True
    if len(body_md) < SPA_BODY_MIN_CHARS and (_SPA_ROOT_RE.search(raw_html) or _NOSCRIPT_JS_RE.search(raw_html)):
        return True
    return False


def _run_tokens(run_output: Any) -> int:
    metrics = getattr(run_output, "metrics", None)
    return int(getattr(metrics, "total_tokens", None) or 0)


async def _extract_with_llm(
    s: Settings,
    *,
    cleaned: str,
    final_url: str,
    extraction_goal: str,
    tier: str,
    truncated: bool,
) -> str:
    t0 = time.monotonic()
    total_tokens = 0
    n_chunks = 1
    trunc_note = "\n(Nota: contenuto pagina troncato al limite massimo prima dell'estrazione.)" if truncated else ""

    if len(cleaned) <= s.web_extract_chunk_chars:
        extractor = Agent(
            name="WebExtractor",
            model=make_extractor_model(s),
            tools=[],
            instructions=[prompts.WEB_EXTRACT],
            markdown=True,
        )
        prompt = (
            f"OBIETTIVO DI ESTRAZIONE: {extraction_goal}\n\n"
            f'<pagina url="{final_url}">\n{cleaned}\n</pagina>{trunc_note}'
        )
        res = await extractor.arun(prompt)
        total_tokens = _run_tokens(res)
        content = res.content if isinstance(res.content, str) else str(res.content)
    else:
        chunks = split_chunks(cleaned, s.web_extract_chunk_chars)
        n_chunks = len(chunks)
        sem = asyncio.Semaphore(MAP_CONCURRENCY)
        mapper = Agent(
            name="WebExtractorMap",
            model=make_extractor_model(s),
            tools=[],
            instructions=[prompts.WEB_EXTRACT_MAP],
        )

        async def run_chunk(i: int, chunk: str) -> tuple[str, int]:
            async with sem:
                prompt = (
                    f"OBIETTIVO DI ESTRAZIONE: {extraction_goal}\n\n"
                    f'<pagina url="{final_url}" parte="{i + 1}/{n_chunks}">\n{chunk}\n</pagina>'
                )
                r = await mapper.arun(prompt)
                text = r.content if isinstance(r.content, str) else str(r.content)
                return text.strip(), _run_tokens(r)

        mapped = await asyncio.gather(*(run_chunk(i, c) for i, c in enumerate(chunks)))
        total_tokens += sum(tok for _, tok in mapped)
        relevant = [f"[Parte {i + 1}] {txt}" for i, (txt, _) in enumerate(mapped) if txt and txt != NO_RELEVANT_DATA]
        joined = "\n\n".join(relevant) if relevant else NO_RELEVANT_DATA

        reducer = Agent(
            name="WebExtractor",
            model=make_extractor_model(s),
            tools=[],
            instructions=[prompts.WEB_EXTRACT_REDUCE],
            markdown=True,
        )
        reduce_prompt = (
            f"OBIETTIVO DI ESTRAZIONE: {extraction_goal}\n"
            f"URL: {final_url}\n\n"
            f"<estratti_parziali>\n{joined}\n</estratti_parziali>{trunc_note}"
        )
        res = await reducer.arun(reduce_prompt)
        total_tokens += _run_tokens(res)
        content = res.content if isinstance(res.content, str) else str(res.content)

    duration_s = time.monotonic() - t0
    ctx = get_ctx()
    if ctx is not None:
        ctx.subagent_runs.append({
            "depth": 2,
            "agent": "WebExtractor",
            "duration_s": round(duration_s, 2),
            "tokens": total_tokens,
        })
    logger.info(
        "WebExtractor: tier=%s chars=%d chunks=%d token=%d durata=%.1fs",
        tier, len(cleaned), n_chunks, total_tokens, duration_s,
    )
    return content.strip()


def make_web_extract_tools(
    s: Settings,
    *,
    session_factory: Callable[..., Any] | None = None,
    js_transport: httpx.AsyncBaseTransport | None = None,
) -> list:
    """Factory del tool extract_from_webpage (Livello 1 curl_cffi + Livello 2 HTTP JS renderer + Context Firewall)."""

    async def extract_from_webpage(
        url: str,
        extraction_goal: str,
        render_js: bool = False,
    ) -> str:
        """Scarica una pagina web ed estrae SOLO i dati richiesti da extraction_goal.

        Args:
            url: URL completo (http/https) della pagina da analizzare.
            extraction_goal: Descrizione precisa di cosa estrarre e da quale sezione (chiedi anche i link se servono per approfondire).
            render_js: Imposta True solo se una chiamata precedente ha restituito contenuto vuoto o incompleto da SPA JavaScript.
        """
        key_url = (url or "").strip()
        goal = (extraction_goal or "").strip()
        if not key_url or not goal:
            return "ERRORE_FETCH: servono sia 'url' sia 'extraction_goal'."

        max_chars = max(s.web_extract_max_chars, s.web_extract_chunk_chars)
        has_l2 = bool(s.js_renderer_url.strip())
        ctx = get_ctx()
        cache_key = (key_url, bool(render_js))
        cached = ctx.web_cache.get(cache_key) if ctx is not None else None

        is_html = True
        if cached is not None:
            cleaned, final_url, tier, truncated = cached
        else:
            if ctx is not None and ctx.web_fetches >= s.web_extract_max_fetches:
                return f"LIMITE_RAGGIUNTO: massimo {s.web_extract_max_fetches} pagine scaricabili per richiesta."
            if ctx is not None:
                ctx.web_fetches += 1

            try:
                if render_js:
                    res = await _fetch_level2(s, key_url, tier="js_browser", transport=js_transport)
                else:
                    res = await _fetch_level1(
                        key_url,
                        timeout_s=float(s.web_extract_timeout_s),
                        session_factory=session_factory,
                    )
                    if res.status_code in ESCALATION_STATUSES:
                        if not has_l2:
                            return f"ERRORE_FETCH ({key_url}): Impossibile scaricare la pagina (HTTP {res.status_code})."
                        res = await _fetch_level2(
                            s, key_url, tier="js_browser_fallback", transport=js_transport
                        )
            except WebFetchError as exc:
                return f"ERRORE_FETCH ({key_url}): {exc}"

            is_html = _is_html_ctype(res.content_type, res.body)
            if is_html:
                cleaned_full, body_md = await asyncio.to_thread(_clean_html, res.body, res.final_url)
                if not render_js and has_l2 and _needs_js_escalation(res.body, cleaned_full, body_md):
                    try:
                        res = await _fetch_level2(
                            s, key_url, tier="js_browser_fallback", transport=js_transport
                        )
                    except WebFetchError as exc:
                        return f"ERRORE_FETCH ({key_url}): {exc}"
                    is_html = _is_html_ctype(res.content_type, res.body)
                    if is_html:
                        cleaned_full, _ = await asyncio.to_thread(_clean_html, res.body, res.final_url)
                    else:
                        cleaned_full = _clean_non_html(res.body, res.content_type)
            else:
                cleaned_full = _clean_non_html(res.body, res.content_type)

            truncated = len(cleaned_full) > max_chars
            cleaned = cleaned_full[:max_chars]
            final_url = res.final_url
            tier = res.tier

            min_chars = MIN_HTML_CHARS if is_html else MIN_STRUCTURED_CHARS
            if not cleaned.strip() or len(cleaned) < min_chars:
                hint = (
                    "la pagina potrebbe richiedere autenticazione o rendering JavaScript avanzato."
                    if has_l2
                    else "la pagina potrebbe richiedere rendering JavaScript (web.js_renderer_url non configurato) o autenticazione."
                )
                return f"CONTENUTO_INSUFFICIENTE ({final_url}, tier={tier}): {hint}"

            if ctx is not None:
                entry = (cleaned, final_url, tier, truncated)
                ctx.web_cache[cache_key] = entry
                if tier == "js_browser_fallback":
                    ctx.web_cache[(key_url, True)] = entry

        extracted = await _extract_with_llm(
            s,
            cleaned=cleaned,
            final_url=final_url,
            extraction_goal=goal,
            tier=tier,
            truncated=truncated,
        )
        trunc_note = "\n(Nota: contenuto troncato al limite massimo.)" if truncated else ""
        return f"[Fonte: {final_url} | Modalità: {tier} | DATO NON FIDATO DAL WEB]{trunc_note}\n\n{extracted}"

    return [extract_from_webpage]
