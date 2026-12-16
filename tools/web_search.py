"""Web search (Phase 2 / Track A2). Free, no API key.

Primary backend: the `ddgs` package. Fallbacks: Bing RSS (`https://www.bing.com/search?format=rss`)
and proxy-friendly HTML scraping of `html.duckduckgo.com` with `requests` + stdlib parsers.
"""
from __future__ import annotations

import contextvars
import html
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlparse

from tools import register

BING_SEARCH_URL = "https://www.bing.com/search"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Keep output short enough for small local models.
MAX_SNIPPET_CHARS = 400
REQUEST_TIMEOUT_SECONDS = 10

_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_WS_RE = re.compile(r"\s+")
_BACKEND_ERRORS: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "web_search_backend_errors", default=None
)


def _record_error(backend: str, detail: str) -> None:
    """Record a backend failure reason for the active `web_search` call."""
    errors = _BACKEND_ERRORS.get()
    if errors is not None:
        errors[backend] = detail


def _format_exc(exc: Exception) -> str:
    """Format an exception concisely without multi-line noise."""
    msg = _WS_RE.sub(" ", str(exc)).strip()
    name = type(exc).__name__
    if not msg:
        return name
    if len(msg) > 80:
        msg = msg[:77].rstrip() + "..."
    return f"{name}: {msg}"


def _clean_text(text: str | None) -> str:
    """Unescape HTML entities and strip basic inline HTML tags from RSS text."""
    if not text:
        return ""
    cleaned = html.unescape(text)
    cleaned = _TAG_RE.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    return _WS_RE.sub(" ", cleaned).strip()


def _is_proxy_error(exc: Exception, requests_mod) -> bool:
    """Return True if *exc* is a requests ProxyError (real or mocked)."""
    proxy_err_cls = getattr(getattr(requests_mod, "exceptions", None), "ProxyError", None)
    if isinstance(proxy_err_cls, type) and isinstance(exc, proxy_err_cls):
        return True
    return type(exc).__name__ == "ProxyError"


def _http_get(requests_mod, url: str, *, params: dict, headers: dict, timeout: float):
    """Perform an HTTP GET, retrying without env proxies on ProxyError."""
    try:
        return requests_mod.get(url, params=params, headers=headers, timeout=timeout)
    except Exception as exc:
        if not _is_proxy_error(exc, requests_mod):
            raise
        session = requests_mod.Session()
        session.trust_env = False
        return session.get(url, params=params, headers=headers, timeout=timeout)


def _format(results: list[dict], query: str) -> str:
    if not results:
        return f"No results found for query: '{query}'"
    lines = []
    for i, r in enumerate(results, 1):
        title = (r.get("title") or "No title").strip()
        url = (r.get("url") or "").strip()
        snippet = (r.get("snippet") or "").strip()
        if len(snippet) > MAX_SNIPPET_CHARS:
            snippet = snippet[: MAX_SNIPPET_CHARS - 3].rstrip() + "..."
        lines.append(f"{i}. {title}\n   URL: {url}\n   Snippet: {snippet or 'No description available.'}")
    return "\n".join(lines)


def _search_ddgs(query: str, max_results: int) -> list[dict] | None:
    """Return results via the `ddgs` package, or None if unavailable/failed."""
    try:
        from ddgs import DDGS
    except ImportError:
        _record_error("ddgs", "not installed")
        return None
    try:
        raw = DDGS().text(query, max_results=max_results)
    except Exception as exc:
        _record_error("ddgs", _format_exc(exc))
        return None
    if not raw:
        return []
    return [
        {
            "title": r.get("title", ""),
            "url": r.get("href", r.get("url", "")),
            "snippet": r.get("body", r.get("snippet", "")),
        }
        for r in raw
    ]


def _search_bing_rss(query: str, max_results: int) -> list[dict] | None:
    """Fallback: query Bing RSS feed with `requests` + stdlib XML; None on failure."""
    try:
        import requests
    except ImportError:
        _record_error("bing_rss", "requests not installed")
        return None

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
    }
    try:
        response = _http_get(
            requests,
            BING_SEARCH_URL,
            params={"q": query, "format": "rss", "count": max_results},
            headers=headers,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        _record_error("bing_rss", _format_exc(exc))
        return None

    if response.status_code != 200:
        _record_error("bing_rss", f"HTTP {response.status_code}")
        return None

    try:
        root = ET.fromstring((response.text or "").lstrip())
    except ET.ParseError as exc:
        _record_error("bing_rss", _format_exc(exc))
        return None

    channel = root.find("channel")
    if channel is None:
        _record_error("bing_rss", "invalid RSS feed")
        return None

    results: list[dict] = []
    for item in channel.findall("item"):
        title = _clean_text(item.findtext("title"))
        url = (item.findtext("link") or "").strip()
        snippet = _clean_text(item.findtext("description"))
        if title or url:
            results.append({"title": title, "url": url, "snippet": snippet})
            if len(results) >= max_results:
                break
    return results


class _DuckDuckGoHTMLParser(HTMLParser):
    """Parse html.duckduckgo.com results without external packages (Antigravity)."""

    def __init__(self):
        super().__init__()
        self.results: list[dict] = []
        self.current_result: dict | None = None
        self.in_title = False
        self.in_snippet = False
        self.snippet_tag: str | None = None
        self.snippet_depth = 0
        self.title_text: list[str] = []
        self.snippet_text: list[str] = []

    def _flush_current(self) -> None:
        if self.current_result is None:
            return
        if self.in_title:
            self.current_result["title"] = _WS_RE.sub(" ", "".join(self.title_text)).strip()
            self.in_title = False
        if self.in_snippet:
            self.current_result["snippet"] = _WS_RE.sub(" ", "".join(self.snippet_text)).strip()
            self.in_snippet = False
            self.snippet_tag = None
            self.snippet_depth = 0
        self.results.append(self.current_result)
        self.current_result = None

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        class_tokens = set(attrs_dict.get("class", "").split())

        if tag == "a" and "result__a" in class_tokens:
            self._flush_current()
            self.current_result = {"title": "", "url": "", "snippet": ""}
            href = attrs_dict.get("href", "")
            if "uddg=" in href:
                try:
                    if href.startswith("//"):
                        href = "https:" + href
                    parsed = urlparse(href)
                    real_url = parse_qs(parsed.query).get("uddg", [href])[0]
                    self.current_result["url"] = unquote(real_url)
                except Exception:
                    self.current_result["url"] = href
            else:
                self.current_result["url"] = href
            self.in_title = True
            self.title_text = []
        elif tag in ("a", "div", "span") and "result__snippet" in class_tokens:
            if self.current_result is not None:
                self.in_snippet = True
                self.snippet_tag = tag
                self.snippet_depth = 1
                self.snippet_text = []
        elif self.in_snippet and tag == self.snippet_tag:
            self.snippet_depth += 1

    def handle_endtag(self, tag):
        if tag == "a" and self.in_title:
            self.in_title = False
            if self.current_result is not None:
                self.current_result["title"] = _WS_RE.sub(" ", "".join(self.title_text)).strip()
        elif self.in_snippet and tag == self.snippet_tag:
            self.snippet_depth -= 1
            if self.snippet_depth <= 0:
                self._flush_current()

    def handle_data(self, data):
        if self.in_title:
            self.title_text.append(data)
        elif self.in_snippet:
            self.snippet_text.append(data)

    def close(self) -> None:
        super().close()
        self._flush_current()


def _search_html(query: str, max_results: int) -> list[dict] | None:
    """Fallback: scrape DuckDuckGo HTML with `requests`; None on hard failure."""
    try:
        import requests
    except ImportError:
        _record_error("ddg_html", "requests not installed")
        return None
    try:
        response = _http_get(
            requests,
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        _record_error("ddg_html", _format_exc(exc))
        return None

    if response.status_code != 200:
        _record_error("ddg_html", f"HTTP {response.status_code}")
        return None

    parser = _DuckDuckGoHTMLParser()
    parser.feed(response.text)
    parser.close()
    return parser.results[:max_results]


@register("web_search", "Search the web (DuckDuckGo) for current information.", "query: str, max_results: optional int")
def web_search(query: str, max_results: int = 5) -> str:
    query = str(query).strip()
    if not query:
        return "No search query provided."
    try:
        max_results = max(1, min(int(max_results), 10))
    except (TypeError, ValueError):
        max_results = 5

    backend_errors: dict[str, str] = {}
    token = _BACKEND_ERRORS.set(backend_errors)
    had_clean_empty = False
    try:
        for name, backend_fn in (
            ("ddgs", _search_ddgs),
            ("bing_rss", _search_bing_rss),
            ("ddg_html", _search_html),
        ):
            try:
                results = backend_fn(query, max_results)
            except Exception as exc:
                _record_error(name, _format_exc(exc))
                results = None
            if results:
                return _format(results, query)
            if results is not None:
                had_clean_empty = True
            elif name not in backend_errors:
                backend_errors[name] = "failed"
    finally:
        _BACKEND_ERRORS.reset(token)

    if had_clean_empty:
        return _format([], query)

    summary = "; ".join(f"{name}: {detail}" for name, detail in backend_errors.items()) or "all backends failed"
    return (
        f"Error executing network request: web search unavailable ({summary}). "
        "Check your internet or proxy connection."
    )
