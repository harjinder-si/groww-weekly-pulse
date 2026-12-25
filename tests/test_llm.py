"""LLM client token usage from the OpenAI-compatible response."""

from __future__ import annotations

import json
from datetime import date

from src.config import LlmConfig
from src.llm import ChatCompleter, usage_from_payload
from src.narrative import write_narrative
from src.records import Cluster, Review


def test_usage_from_payload_reads_token_counts() -> None:
    usage = usage_from_payload(
        {"usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}}
    )
    assert usage == {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}


def test_usage_from_payload_fills_total_when_missing() -> None:
    usage = usage_from_payload({"usage": {"prompt_tokens": 4, "completion_tokens": 6}})
    assert usage["total_tokens"] == 10


def test_chat_completer_keeps_last_usage(monkeypatch) -> None:
    class FakeResponse:
        def read(self) -> bytes:
            return json.dumps(
                {
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {
                        "prompt_tokens": 20,
                        "completion_tokens": 5,
                        "total_tokens": 25,
                    },
                }
            ).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("src.llm.urllib.request.urlopen", lambda *args, **kwargs: FakeResponse())
    completer = ChatCompleter(
        LlmConfig(enabled=True, api_key_env="GROQ_API_KEY"),
        "test-key",
    )
    assert completer([{"role": "user", "content": "hi"}]) == "ok"
    assert completer.last_usage["total_tokens"] == 25


def test_narrative_copies_completer_token_usage() -> None:
    class Completer:
        last_usage = {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}

        def __call__(self, _messages):
            return json.dumps(
                {
                    "summary": "Withdrawals dominate this window.",
                    "theme_insights": [],
                    "actions": [],
                }
            )

    clusters = [
        Cluster(theme="Withdrawals", count=4, average_rating=2.0, low_rating_count=3),
        Cluster(theme="Payments", count=3, average_rating=2.3, low_rating_count=2),
        Cluster(theme="KYC", count=2, average_rating=1.5, low_rating_count=2),
    ]
    reviews = [
        Review(
            id="w1",
            rating=1,
            text="Withdrawal stays pending for more than a day after I request it.",
            date=date(2026, 12, 1),
            theme="Withdrawals",
        )
    ]
    result = write_narrative(
        clusters,
        reviews,
        review_count=12,
        matched_count=9,
        window_start=date(2026, 9, 30),
        window_end=date(2026, 12, 22),
        config=LlmConfig(enabled=True),
        complete=Completer(),
    )
    assert result.token_usage["total_tokens"] == 12
