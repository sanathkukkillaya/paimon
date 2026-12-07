"""DuckDuckGo web search (Phase 2). Free, no API key.

Primary backend: the `ddgs` package. Fallback: proxy-friendly HTML scraping of
html.duckduckgo.com with `requests` + the stdlib HTMLParser (no extra deps).
"""
from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlparse

from tools import register

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Keep output short enough for small local models.
MAX_SNIPPET_CHARS = 400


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
        return None
    try:
        raw = DDGS().text(query, max_results=max_results)
    except Exception:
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


class _DuckDuckGoHTMLParser(HTMLParser):
    """Parse html.duckduckgo.com results without external packages (Antigravity)."""

    def __init__(self):
        super().__init__()
        self.results: list[dict] = []
        self.current_result: dict | None = None
        self.in_title = False
        self.in_snippet = False
        self.title_text: list[str] = []
        self.snippet_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        class_name = attrs_dict.get("class", "")

        if tag == "a" and "result__a" in class_name:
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
        elif tag == "a" and "result__snippet" in class_name:
            self.in_snippet = True
            self.snippet_text = []

    def handle_endtag(self, tag):
        if tag == "a" and self.in_title:
            self.in_title = False
            if self.current_result is not None:
                self.current_result["title"] = "".join(self.title_text).strip()
        elif tag == "a" and self.in_snippet:
            self.in_snippet = False
            if self.current_result is not None:
                self.current_result["snippet"] = "".join(self.snippet_text).strip()
                self.results.append(self.current_result)
                self.current_result = None

    def handle_data(self, data):
        if self.in_title:
            self.title_text.append(data)
        elif self.in_snippet:
            self.snippet_text.append(data)


def _search_html(query: str, max_results: int) -> list[dict] | None:
    """Fallback: scrape DuckDuckGo HTML with `requests`; None on hard failure."""
    try:
        import requests
    except ImportError:
        return None
    try:
        response = requests.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
        if response.status_code != 200:
            return None
        parser = _DuckDuckGoHTMLParser()
        parser.feed(response.text)
        return parser.results[:max_results]
    except Exception:
        return None


@register("web_search", "Search the web (DuckDuckGo) for current information.", "query: str, max_results: optional int")
def web_search(query: str, max_results: int = 5) -> str:
    query = str(query).strip()
    if not query:
        return "No search query provided."
    try:
        max_results = max(1, min(int(max_results), 10))
    except (TypeError, ValueError):
        max_results = 5

    results = _search_ddgs(query, max_results)
    if results is None:
        results = _search_html(query, max_results)
    if results is None:
        return "Error executing network request: web search unavailable. Check your internet connection."
    return _format(results, query)
