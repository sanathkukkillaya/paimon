"""Backend swap layer. Change .env to switch between Ollama, LM Studio, vLLM,
Google AI Studio, Groq, OpenRouter - nothing else in the project changes.

Uses only the OpenAI-compatible chat-completions API:
  POST {LLM_BASE_URL}/chat/completions
"""
from __future__ import annotations

import os

import httpx
import openai

from . import config

# Corporate-proxy bypass for local servers (Ollama / LM Studio / vLLM on this PC).
os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")
os.environ.setdefault("no_proxy", "localhost,127.0.0.1,::1")


def _is_local_host(base_url: str) -> bool:
    url = base_url.lower()
    return "localhost" in url or "127.0.0.1" in url or "::1" in url


class LLMManager:
    """Handles communication with any OpenAI-compatible API backend.

    All provider details come from .env (see core/config.py); no key ever
    lives in code. Fully swappable without touching any other module.
    """

    SYSTEM_PROMPT = (
        "You are PAIMON (Personal Autonomous Intelligence for Memory & Operations Network), "
        "a highly sophisticated personal assistant inspired by Jarvis. "
        "Your personality is sharp, witty, capable, and concise, with a touch of dry humor. "
        "You answer only to your creator. "
        "Keep your responses direct and to the point. Do not use unnecessary fluff, "
        "but feel free to offer a clever retort or dry sarcastic remark when appropriate."
    )

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
    ):
        self.api_key = api_key if api_key is not None else config.LLM_API_KEY or "ollama"
        self.base_url = base_url if base_url is not None else config.LLM_BASE_URL
        self.model = model if model is not None else config.LLM_MODEL
        self.temperature = temperature if temperature is not None else config.LLM_TEMPERATURE
        self.max_tokens = config.LLM_MAX_TOKENS
        self.reasoning_effort = config.LLM_REASONING_EFFORT

        is_local = _is_local_host(self.base_url)
        # trust_env=False: don't let corporate proxies (McAfee, VPNs) intercept localhost.
        http_client = (
            httpx.Client(trust_env=False, timeout=httpx.Timeout(300.0, connect=10.0))
            if is_local
            else None
        )

        self.client = openai.OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            http_client=http_client,
            timeout=300.0,
        )

    # ---------- message plumbing ----------
    def _prepare_messages(self, conversation_history: list[dict]) -> list[dict]:
        """Ensure the system prompt is present at the start."""
        messages = list(conversation_history)
        if not any(msg.get("role") == "system" for msg in messages):
            messages.insert(0, {"role": "system", "content": self.SYSTEM_PROMPT})
        return messages

    def _format_error(self, error: Exception) -> str:
        if isinstance(error, openai.APIConnectionError):
            return (
                "Error: Connection to LLM backend failed.\n"
                f"PAIMON: I'm having trouble connecting to my brain at {self.base_url}. "
                "Is the server running, or is my hardware unplugged?"
            )
        if isinstance(error, openai.APIError):
            return (
                "Error: API error from LLM backend.\n"
                f"PAIMON: My brain returned an error: {error}. "
                f"Perhaps the model '{self.model}' isn't loaded or supported."
            )
        return f"Error: Unexpected error.\nPAIMON: Something went wrong internally: {error}."

    def _completion_kwargs(self, messages: list[dict], stream: bool, compatibility: bool = False) -> dict:
        kwargs: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "stream": stream,
        }
        if self.max_tokens:
            kwargs["max_tokens"] = int(self.max_tokens)

        if compatibility:
            # OpenAI-compatible servers disagree on how to disable hidden reasoning.
            # These hints are harmless when supported, and are dropped on BadRequest.
            kwargs["reasoning_effort"] = "none"
            kwargs["extra_body"] = {"think": False}
        elif self.reasoning_effort:
            kwargs["reasoning_effort"] = self.reasoning_effort
        return kwargs

    def _create_completion(self, messages: list[dict], stream: bool, compatibility: bool = False):
        """Create a chat completion, retrying without extras the backend rejects."""
        kwargs = self._completion_kwargs(messages, stream, compatibility=compatibility)
        optional_fields = ("reasoning_effort", "extra_body", "max_tokens")
        while True:
            try:
                return self.client.chat.completions.create(**kwargs)
            except openai.BadRequestError:
                dropped = False
                for field in optional_fields:
                    if field in kwargs:
                        kwargs.pop(field)
                        if field == "reasoning_effort" and not compatibility:
                            self.reasoning_effort = None
                        dropped = True
                        break
                if not dropped:
                    raise

    def _message_content(self, response) -> str:
        if not getattr(response, "choices", None):
            return ""
        message = getattr(response.choices[0], "message", None)
        return (getattr(message, "content", None) or "").strip()

    def _has_reasoning_payload(self, response) -> bool:
        if not getattr(response, "choices", None):
            return False
        message = getattr(response.choices[0], "message", None)
        for field in ("reasoning", "reasoning_content", "thinking"):
            if getattr(message, field, None):
                return True
        return False

    def _finish_reason(self, response) -> str:
        if not getattr(response, "choices", None):
            return "no_choices"
        return str(getattr(response.choices[0], "finish_reason", "") or "")

    def _empty_response_error(self, response) -> str:
        details = []
        finish_reason = self._finish_reason(response)
        if finish_reason:
            details.append(f"finish_reason={finish_reason}")
        if self._has_reasoning_payload(response):
            details.append("reasoning_only=true")
        suffix = f" ({', '.join(details)})" if details else ""
        return (
            "Error: Empty final response from LLM backend.\n"
            "PAIMON: The model returned no user-visible answer after a compatibility retry"
            f"{suffix}. Try a non-reasoning model, set LLM_REASONING_EFFORT=none, "
            "or check whether this backend supports disabling hidden thinking."
        )

    def _retry_empty_response(self, messages: list[dict]) -> str:
        response = self._create_completion(messages, stream=False, compatibility=True)
        content = self._message_content(response)
        if content:
            return content
        return self._empty_response_error(response)

    # ---------- public API ----------
    def get_response(self, conversation_history: list[dict]) -> str:
        """Send conversation history, return the full text reply (never raises)."""
        messages = self._prepare_messages(conversation_history)
        try:
            response = self._create_completion(messages, stream=False)
            content = self._message_content(response)
            if content:
                return content
            return self._retry_empty_response(messages)
        except Exception as e:  # noqa: BLE001 - surface as PAIMON-style error text
            return self._format_error(e)

    def stream_response(self, conversation_history: list[dict]):
        """Yield text chunks as they arrive; yields a formatted error on failure."""
        messages = self._prepare_messages(conversation_history)
        yielded_any = False
        try:
            stream = self._create_completion(messages, stream=True)
            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = getattr(chunk.choices[0], "delta", None)
                content = getattr(delta, "content", None)
                if content:
                    yielded_any = True
                    yield content
            if not yielded_any:
                yield self._retry_empty_response(messages)
        except Exception as e:  # noqa: BLE001
            err_msg = self._format_error(e)
            yield f"\n{err_msg}" if yielded_any else err_msg

    def chat(self, conversation_history: list[dict]) -> str:
        """Alias for get_response; raises on backend failure (module-style API parity)."""
        return self.get_response(conversation_history)


# Convenience alias matching provider-agnostic naming used across PAIMON.
LLMClient = LLMManager
DEFAULT_SYSTEM_PROMPT = LLMManager.SYSTEM_PROMPT
