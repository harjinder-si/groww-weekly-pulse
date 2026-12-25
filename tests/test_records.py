"""Phase 1: shared Review, Cluster, Pulse, and RunRecord records."""

from __future__ import annotations

from datetime import date

from src.records import Action, Cluster, Pulse, Quote, Review, RunRecord


def test_review_round_trip() -> None:
    review = Review(
        id="abc123",
        rating=2,
        text="KYC verification failed",
        date=date(2026, 12, 1),
        title="Stuck",
        theme="KYC",
    )
    restored = Review.from_dict(review.to_dict())
    assert restored == review


def test_pulse_keeps_source_id_locally() -> None:
    pulse = Pulse(
        window_start=date(2026, 9, 24),
        window_end=date(2026, 12, 17),
        review_count=15,
        themes=[
            Cluster(theme="KYC", count=4, average_rating=1.5, low_rating_count=4),
        ],
        quotes=[
            Quote(theme="KYC", text="KYC verification failed", source_id="abc123"),
        ],
        actions=[
            Action(theme="KYC", text="Investigate KYC rejects (4)", evidence_count=4),
        ],
        word_count=42,
    )
    payload = pulse.to_dict()
    assert payload["quotes"][0]["source_id"] == "abc123"
    restored = Pulse.from_dict(payload)
    assert restored.quotes[0].source_id == "abc123"
    assert restored.themes[0].theme == "KYC"


def test_run_record_round_trip_local_stub() -> None:
    record = RunRecord(
        week="2026-W51",
        mode="local",
        gate_result="pass",
        window_start=date(2026, 9, 24),
        window_end=date(2026, 12, 17),
        review_count=15,
        started_at="2026-12-18T10:00:00+00:00",
        finished_at="2026-12-18T10:01:00+00:00",
        theme_counts={"KYC": 4, "Payments": 3},
        last_step="validate",
    )
    payload = record.to_dict()
    assert payload["mode"] == "local"
    assert payload["doc_id"] is None
    assert payload["draft_id"] is None
    restored = RunRecord.from_dict(payload)
    assert restored.week == "2026-W51"
    assert restored.theme_counts["KYC"] == 4
    assert restored.window_start == date(2026, 9, 24)
    assert restored.llm_total_tokens is None


def test_run_record_round_trip_llm_tokens() -> None:
    record = RunRecord(
        week="2026-W52",
        mode="local",
        gate_result="pass",
        llm_used=True,
        llm_prompt_tokens=1200,
        llm_completion_tokens=300,
        llm_total_tokens=1500,
    )
    restored = RunRecord.from_dict(record.to_dict())
    assert restored.llm_used is True
    assert restored.llm_prompt_tokens == 1200
    assert restored.llm_completion_tokens == 300
    assert restored.llm_total_tokens == 1500
