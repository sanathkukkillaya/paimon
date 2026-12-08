"""LLM compatibility tests for reasoning-capable OpenAI-style backends."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.llm import LLMManager  # noqa: E402


def completion(content=None, *, reasoning=None, thinking=None, finish_reason="stop"):
    message = SimpleNamespace(content=content, reasoning=reasoning, thinking=thinking)
    choice = SimpleNamespace(message=message, finish_reason=finish_reason)
    return SimpleNamespace(choices=[choice])


def chunk(content=None, *, reasoning=None):
    delta = SimpleNamespace(content=content, reasoning=reasoning)
    choice = SimpleNamespace(delta=delta)
    return SimpleNamespace(choices=[choice])


class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeClient:
    def __init__(self, replies):
        self.chat = SimpleNamespace(completions=FakeCompletions(replies))


def make_manager(replies):
    manager = LLMManager.__new__(LLMManager)
    manager.api_key = "test"
    manager.base_url = "http://localhost:11434/v1"
    manager.model = "reasoning-model"
    manager.temperature = 0.3
    manager.max_tokens = None
    manager.reasoning_effort = "medium"
    manager.client = FakeClient(replies)
    return manager


class LLMManagerTests(unittest.TestCase):
    def test_empty_reasoning_only_response_retries_with_thinking_disabled(self):
        manager = make_manager(
            [
                completion("", reasoning="hidden chain", finish_reason="length"),
                completion("visible answer"),
            ]
        )

        result = manager.get_response([{"role": "user", "content": "hello"}])

        self.assertEqual(result, "visible answer")
        calls = manager.client.chat.completions.calls
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["reasoning_effort"], "medium")
        self.assertNotIn("extra_body", calls[0])
        self.assertEqual(calls[1]["reasoning_effort"], "none")
        self.assertEqual(calls[1]["extra_body"], {"think": False})

    def test_empty_after_compatibility_retry_returns_visible_error(self):
        manager = make_manager(
            [
                completion("", reasoning="hidden chain", finish_reason="length"),
                completion("", thinking="still hidden", finish_reason="stop"),
            ]
        )

        result = manager.get_response([{"role": "user", "content": "hello"}])

        self.assertTrue(result.startswith("Error: Empty final response"))
        self.assertIn("reasoning_only=true", result)

    def test_empty_stream_falls_back_to_non_stream_compatibility_retry(self):
        manager = make_manager(
            [
                [chunk(None, reasoning="hidden chain")],
                completion("fallback answer"),
            ]
        )

        result = "".join(manager.stream_response([{"role": "user", "content": "hello"}]))

        self.assertEqual(result, "fallback answer")
        calls = manager.client.chat.completions.calls
        self.assertTrue(calls[0]["stream"])
        self.assertFalse(calls[1]["stream"])
        self.assertEqual(calls[1]["reasoning_effort"], "none")
        self.assertEqual(calls[1]["extra_body"], {"think": False})


if __name__ == "__main__":
    unittest.main()
