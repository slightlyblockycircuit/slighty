"""Slighty V0.1.7 — SSRF-safe parallel web search & full-page fetching."""
from __future__ import annotations

import ipaddress
import re
import socket
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urljoin, urlparse

from core import outcome

_MAX_HTML_BYTES = 6_000_000
_MAX_PDF_BYTES = 20_000_000
_MAX_REDIRECTS = 4
_TIMEOUT = 18
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


class Refused(ValueError):
    pass


class FetchError(RuntimeError):
    pass


def check_url(url: str) -> str:
    url = str(url or "").strip()
    parts = urlparse(url)
    if parts.scheme not in ("http", "https"):
        raise Refused("only http and https URLs are permitted")
    host = parts.hostname
    if not host:
        raise Refused("URL has no hostname")
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80))
    except socket.gaierror:
        raise Refused(f"hostname {host!r} did not resolve") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (
            ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_reserved or ip.is_multicast or ip.is_unspecified
        ):
            raise Refused(f"refused non-public address for {host!r}")
    return url


def _extract_html(raw: bytes, encoding: str | None) -> tuple[str, str]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(raw, "html.parser", from_encoding=encoding)
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:300]
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form", "iframe"]):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    lines = []
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "th", "pre", "blockquote"]):
        txt = el.get_text(" ", strip=True)
        if not txt:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            lines.append(f"\n## {txt}")
        elif el.name == "li":
            lines.append(f"- {txt}")
        else:
            lines.append(txt)
    body = "\n".join(lines).strip()
    if len(body) < 200:
        body = root.get_text("\n", strip=True)
    return title, re.sub(r"\n{3,}", "\n\n", body)


def _extract_pdf(data: bytes) -> str:
    import pdfplumber

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fh:
        fh.write(data)
        tmp = Path(fh.name)
    try:
        pages = []
        with pdfplumber.open(str(tmp)) as pdf:
            for page in pdf.pages[:40]:
                pages.append(page.extract_text() or "")
        return "\n\n".join(pages).strip()
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def fetch_document(url: str) -> dict:
    import requests

    current = check_url(url)
    resp = None
    try:
        for _ in range(_MAX_REDIRECTS + 1):
            resp = requests.get(
                current,
                headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"},
                timeout=_TIMEOUT,
                allow_redirects=False,
                stream=True,
            )
            if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
                nxt = resp.headers.get("Location")
                resp.close()
                if not nxt:
                    break
                current = check_url(urljoin(current, nxt))
                continue
            break
        else:
            raise FetchError("too many redirects")
    except (Refused, FetchError):
        raise
    except Exception as exc:
        raise FetchError(f"network error ({type(exc).__name__})") from None

    if resp.status_code >= 400:
        resp.close()
        raise FetchError(f"HTTP {resp.status_code}")

    ctype = (resp.headers.get("Content-Type") or "").lower()
    limit = _MAX_PDF_BYTES if "pdf" in ctype or current.lower().endswith(".pdf") else _MAX_HTML_BYTES
    chunks, total = [], 0
    try:
        for chunk in resp.iter_content(65536):
            total += len(chunk)
            if total > limit:
                break
            chunks.append(chunk)
    except Exception as exc:
        raise FetchError(f"stream interrupted ({type(exc).__name__})") from None
    finally:
        resp.close()
    raw = b"".join(chunks)

    try:
        if "pdf" in ctype or raw[:5] == b"%PDF-":
            title, body = "", _extract_pdf(raw)
        elif "html" in ctype or b"<html" in raw[:2000].lower():
            title, body = _extract_html(raw, resp.encoding)
        elif ctype.startswith("text/") or "json" in ctype or "xml" in ctype:
            title, body = "", raw.decode(resp.encoding or "utf-8", errors="replace")
        else:
            raise FetchError(f"unsupported content type ({ctype or 'unknown'})")
    except FetchError:
        raise
    except Exception as exc:
        raise FetchError(f"parse error ({type(exc).__name__})") from None

    body = body.strip()
    if not body:
        raise FetchError("empty page text")
    return {"url": current, "title": title, "text": body}


def format_page(doc: dict, max_chars: int = 12_000) -> str:
    cap = max(2_000, min(40_000, int(max_chars or 12_000)))
    body = doc["text"]
    text = f"URL: {doc['url']}\nTITLE: {doc.get('title') or ''}\n\n{body[:cap]}"
    if len(body) > cap:
        text += f"\n\n[truncated at {cap} of {len(body)} chars]"
    return outcome.untrusted("web", text)


def fetch_page(url: str, max_chars: int = 12_000) -> str:
    try:
        return format_page(fetch_document(url), max_chars)
    except (Refused, FetchError) as exc:
        return outcome.failed("fetch_page", str(exc), url=url)


def search_single(query: str, max_results: int = 8, news: bool = False) -> str:
    from actions.web_search import _ddg_news, _ddg_search

    q = " ".join(str(query or "").split())
    if not q:
        return outcome.failed("search_web", "query is empty")
    n = max(3, min(15, int(max_results or 8)))
    rows = _ddg_news(q, max_results=n) if news else _ddg_search(q, max_results=n)
    rows = [r for r in (rows or []) if r.get("url")]
    if not rows:
        return outcome.failed("search_web", "no results found", query=q)
    lines = [f"Results for: {q}"]
    for idx, r in enumerate(rows, 1):
        lines.append(f"{idx}. {r.get('title', '')}\n   {r['url']}\n   {(r.get('snippet') or '')[:300]}")
    return outcome.untrusted("web", "\n".join(lines))


def parallel_search(queries: list[str], max_results: int = 6, news: bool = False) -> str:
    """Execute multiple web searches concurrently via ThreadPoolExecutor."""
    clean_queries = [" ".join(str(q or "").split()) for q in (queries or []) if str(q or "").strip()]
    clean_queries = clean_queries[:8]
    if not clean_queries:
        return outcome.failed("parallel_search", "at least one search query is required")

    results: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(clean_queries)), thread_name_prefix="swarm-search") as pool:
        futs = {pool.submit(search_single, q, max_results, news): q for q in clean_queries}
        for fut in as_completed(futs):
            q = futs[fut]
            try:
                results[q] = outcome.unwrap(fut.result())
            except Exception as exc:
                results[q] = f"Search error: {exc}"

    blocks = []
    for q in clean_queries:
        blocks.append(f"=== QUERY: {q} ===\n{results.get(q, 'No output.')}")
    return outcome.untrusted("web", "\n\n".join(blocks))


def parallel_fetch(urls: list[str], max_chars: int = 9_000, on_page=None) -> str:
    """Fetch and extract multiple web pages concurrently via ThreadPoolExecutor."""
    clean_urls = [str(u or "").strip() for u in (urls or []) if str(u or "").strip()][:6]
    if not clean_urls:
        return outcome.failed("parallel_fetch", "at least one URL is required")

    out_map: dict[str, str] = {}

    def _one(u: str) -> str:
        doc = fetch_document(u)
        if on_page is not None:
            try:
                on_page(u, doc)
            except Exception:
                pass
        return outcome.unwrap(format_page(doc, max_chars))

    with ThreadPoolExecutor(max_workers=min(5, len(clean_urls)), thread_name_prefix="swarm-fetch") as pool:
        futs = {pool.submit(_one, u): u for u in clean_urls}
        for fut in as_completed(futs):
            u = futs[fut]
            try:
                out_map[u] = fut.result()
            except Exception as exc:
                out_map[u] = f"Failed to load {u}: {exc}"

    blocks = [f"=== PAGE: {u} ===\n{out_map.get(u, '')}" for u in clean_urls]
    return outcome.untrusted("web", "\n\n".join(blocks))
