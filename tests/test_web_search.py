"""Offline unit tests for tools/web_search.py (Track A2)."""
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import web_search  # noqa: E402


class ProxyError(Exception):
    """Fake requests.exceptions.ProxyError for offline tests."""


def _make_response(status_code: int = 200, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    return resp


def _make_fake_ddgs(text_side_effect=None, text_return_value=None) -> types.ModuleType:
    mod = types.ModuleType("ddgs")
    instance = MagicMock()
    if text_side_effect is not None:
        instance.text.side_effect = text_side_effect
    else:
        instance.text.return_value = text_return_value
    mod.DDGS = MagicMock(return_value=instance)
    return mod


def _make_fake_requests(get_side_effect=None, session_obj=None) -> types.ModuleType:
    mod = types.ModuleType("requests")
    exc_mod = types.ModuleType("requests.exceptions")
    exc_mod.ProxyError = ProxyError
    mod.exceptions = exc_mod
    mod.get = MagicMock(side_effect=get_side_effect)
    mod.Session = MagicMock(return_value=session_obj if session_obj is not None else MagicMock())
    return mod


SAMPLE_BING_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
  <channel>
    <title>Bing Search</title>
    <item>
      <title>Bing &amp; &lt;b&gt;RSS&lt;/b&gt;</title>
      <link>https://example.com/bing</link>
      <description>Hello &lt;strong&gt;world&lt;/strong&gt;</description>
    </item>
  </channel>
</rss>
"""


class WebSearchTests(unittest.TestCase):
    def test_empty_query(self):
        self.assertEqual(web_search.web_search("   "), "No search query provided.")

    def test_ddgs_empty_falls_back_to_bing_rss(self):
        fake_ddgs = _make_fake_ddgs(text_return_value=[])
        fake_requests = _make_fake_requests(
            get_side_effect=[_make_response(200, SAMPLE_BING_RSS)]
        )
        with patch.dict(
            sys.modules,
            {
                "ddgs": fake_ddgs,
                "requests": fake_requests,
                "requests.exceptions": fake_requests.exceptions,
            },
        ):
            out = web_search.web_search("python", max_results=3)

        self.assertIn("Bing & RSS", out)
        self.assertIn("https://example.com/bing", out)
        self.assertIn("Hello world", out)
        fake_requests.get.assert_called_once()
        args, kwargs = fake_requests.get.call_args
        self.assertEqual(args[0], "https://www.bing.com/search")
        self.assertEqual(kwargs["params"], {"q": "python", "format": "rss", "count": 3})

    def test_ddgs_exception_falls_back_to_bing_rss(self):
        fake_ddgs = _make_fake_ddgs(text_side_effect=RuntimeError("ddgs down"))
        fake_requests = _make_fake_requests(
            get_side_effect=[_make_response(200, SAMPLE_BING_RSS)]
        )
        with patch.dict(
            sys.modules,
            {
                "ddgs": fake_ddgs,
                "requests": fake_requests,
                "requests.exceptions": fake_requests.exceptions,
            },
        ):
            out = web_search.web_search("python")

        self.assertIn("Bing & RSS", out)
        self.assertIn("https://example.com/bing", out)

    def test_bing_rss_proxy_error_retries_with_trust_env_false(self):
        fake_ddgs = _make_fake_ddgs(text_return_value=[])
        fake_session = MagicMock()
        fake_session.trust_env = True
        fake_session.get.return_value = _make_response(200, SAMPLE_BING_RSS)
        fake_requests = _make_fake_requests(
            get_side_effect=ProxyError("proxy tunnel failed"),
            session_obj=fake_session,
        )
        with patch.dict(
            sys.modules,
            {
                "ddgs": fake_ddgs,
                "requests": fake_requests,
                "requests.exceptions": fake_requests.exceptions,
            },
        ):
            out = web_search.web_search("proxy test")

        self.assertIn("Bing & RSS", out)
        self.assertFalse(fake_session.trust_env)
        fake_session.get.assert_called_once()
        args, kwargs = fake_session.get.call_args
        self.assertEqual(args[0], "https://www.bing.com/search")
        self.assertEqual(kwargs["params"], {"q": "proxy test", "format": "rss", "count": 5})

    def test_bing_rss_failure_falls_back_to_html_ddg(self):
        fake_ddgs = _make_fake_ddgs(text_side_effect=RuntimeError("ddgs failed"))
        ddg_html = (
            '<div class="result">'
            '<a class="result__a" href="/l/?uddg=https%3A%2F%2Fdocs.python.org%2F">Python Docs</a>'
            '<div class="result__snippet">Official documentation</div>'
            "</div>"
        )
        fake_requests = _make_fake_requests(
            get_side_effect=[
                _make_response(407, "Proxy Auth Required"),
                _make_response(200, ddg_html),
            ]
        )
        with patch.dict(
            sys.modules,
            {
                "ddgs": fake_ddgs,
                "requests": fake_requests,
                "requests.exceptions": fake_requests.exceptions,
            },
        ):
            out = web_search.web_search("python docs")

        self.assertIn("Python Docs", out)
        self.assertIn("https://docs.python.org/", out)
        self.assertIn("Official documentation", out)

    def test_all_backends_fail_returns_network_error_with_summary(self):
        fake_ddgs = _make_fake_ddgs(text_side_effect=RuntimeError("ddgs boom"))
        fake_requests = _make_fake_requests(
            get_side_effect=[
                _make_response(407, ""),
                _make_response(202, ""),
            ]
        )
        with patch.dict(
            sys.modules,
            {
                "ddgs": fake_ddgs,
                "requests": fake_requests,
                "requests.exceptions": fake_requests.exceptions,
            },
        ):
            out = web_search.web_search("outage")

        self.assertTrue(out.startswith("Error executing network request: web search unavailable ("))
        self.assertIn("ddgs: RuntimeError: ddgs boom", out)
        self.assertIn("bing_rss: HTTP 407", out)
        self.assertIn("ddg_html: HTTP 202", out)
        self.assertTrue(out.endswith("Check your internet or proxy connection."))

    def test_clean_empty_with_other_backend_errors_returns_no_results(self):
        fake_ddgs = _make_fake_ddgs(text_return_value=[])
        fake_requests = _make_fake_requests(
            get_side_effect=[
                _make_response(503, ""),
                _make_response(202, ""),
            ]
        )
        with patch.dict(
            sys.modules,
            {
                "ddgs": fake_ddgs,
                "requests": fake_requests,
                "requests.exceptions": fake_requests.exceptions,
            },
        ):
            out = web_search.web_search("nothing here")

        self.assertEqual(out, "No results found for query: 'nothing here'")

    def test_ddg_html_parser_snippet_variants_and_flush(self):
        html_doc = (
            '<a class="result__a" href="https://one.example">One</a>'
            '<a class="result__a" href="https://two.example">Two</a>'
            '<div class="result__snippet">Div <b>snippet</b></div>'
            '<a class="result__a" href="https://three.example">Three</a>'
            '<span class="result__snippet">Span <span>nested</span> snippet</span>'
            '<a class="result__a" href="https://four.example">Four</a>'
            '<a class="result__snippet">Anchor snippet</a>'
            '<a class="result__a" href="https://five.example">Five</a>'
        )
        parser = web_search._DuckDuckGoHTMLParser()
        parser.feed(html_doc)
        parser.close()

        self.assertEqual(
            parser.results,
            [
                {"title": "One", "url": "https://one.example", "snippet": ""},
                {"title": "Two", "url": "https://two.example", "snippet": "Div snippet"},
                {"title": "Three", "url": "https://three.example", "snippet": "Span nested snippet"},
                {"title": "Four", "url": "https://four.example", "snippet": "Anchor snippet"},
                {"title": "Five", "url": "https://five.example", "snippet": ""},
            ],
        )


if __name__ == "__main__":
    unittest.main()
