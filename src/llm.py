"""Minimal OpenAI-compatible chat client (Groq by default), stdlib only."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional, Sequence

from src.config import LlmConfig

Message = dict[str, str]
CompleteFn = Callable[[Sequence[Message]], str]
TokenUsage = dict[str, Optional[int]]

# Some API gateways reject the default Python-urllib user agent.
_USER_AGENT = "groww-weekly-review-pulse/0.1"
# Gitignored fallback for the key when the shell does not export it.
DOTENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def _dotenv_value(name: str, path: Optional[Path] = None) -> str:
    path = path or DOTENV_PATH
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip().removeprefix("export ").strip() == name:
            return value.strip().strip("'\"")
    return ""


class LlmError(RuntimeError):
    """Raised when the LLM is unavailable or returns an unusable response."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def empty_token_usage() -> TokenUsage:
    return {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}


def usage_from_payload(payload: object) -> TokenUsage:
    """Read OpenAI-compatible usage counts. Missing fields stay None."""
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return empty_token_usage()

    def _count(key: str) -> Optional[int]:
        value = usage.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value if value >= 0 else None

    prompt = _count("prompt_tokens")
    completion = _count("completion_tokens")
    total = _count("total_tokens")
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


class ChatCompleter:
    """Callable chat client that keeps the last response's token usage."""

    def __init__(self, config: LlmConfig, api_key: str) -> None:
        self.config = config
        self.api_key = api_key
        self.url = config.base_url.rstrip("/") + "/chat/completions"
        self.last_usage: TokenUsage = empty_token_usage()

    def __call__(self, messages: Sequence[Message]) -> str:
        request_body: dict = {
            "model": self.config.model,
            "messages": list(messages),
            "temperature": 0.2,
        }
        if self.config.reasoning_effort:
            request_body["reasoning_effort"] = self.config.reasoning_effort
        request = urllib.request.Request(
            self.url,
            data=json.dumps(request_body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": _USER_AGENT,
            },
            method="POST",
        )
        self.last_usage = empty_token_usage()
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise LlmError(f"llm_http_error:{exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LlmError("llm_unreachable") from exc
        except json.JSONDecodeError as exc:
            raise LlmError("llm_bad_response") from exc
        self.last_usage = usage_from_payload(payload)
        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmError("llm_bad_response") from exc
        if not isinstance(content, str) or not content.strip():
            raise LlmError("llm_empty_response")
        return content


def make_completer(config: LlmConfig) -> ChatCompleter:
    """
    Build a chat-completion callable for the configured endpoint.

    The API key comes from the environment variable named in config, or the
    same name in the project's gitignored .env. It is never written anywhere.
    """
    api_key = os.environ.get(config.api_key_env, "").strip() or _dotenv_value(config.api_key_env)
    if not api_key:
        raise LlmError(f"llm_no_api_key:{config.api_key_env}")
    return ChatCompleter(config, api_key)
