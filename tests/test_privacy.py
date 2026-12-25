"""Phase 3: privacy / redaction tests (EV-GATE-05)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from src.config import load_config, validate_raw_config
from src.ingest import ingest, review_id, review_to_processed_dict
from src.privacy import (
    REDACTED_FILENAME,
    REDACTION_MARKER,
    PrivacyError,
    contains_identifier_pattern,
    redact,
    redact_review,
    redact_text,
)
from src.records import Review

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DEFAULT_CONFIG = ROOT / "config" / "pipeline.yaml"
RUN_DATE = date(2026, 12, 17)

IDENTITY_COLUMNS = (
    "Reviewer Name",
    "Profile Name",
    "Device Id",
    "User Id",
    "Author Id",
)


def _base_raw() -> dict:
    with DEFAULT_CONFIG.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    assert isinstance(raw, dict)
    return raw


def _config_for(export_path: Path, *, allow_short_export: bool = True):
    raw = _base_raw()
    raw["export_path"] = str(export_path)
    raw["allow_short_export"] = allow_short_export
    return validate_raw_config(raw, project_root=ROOT)


def _review(
    text: str,
    *,
    title: str | None = None,
    rating: int = 2,
    review_date: date = date(2026, 12, 1),
) -> Review:
    return Review(
        id=review_id(review_date, rating, text),
        rating=rating,
        text=text,
        date=review_date,
        title=title,
    )


def _write_windowed(path: Path, reviews: list[Review]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "window_start": "2026-09-25",
        "window_end": "2026-12-10",
        "window_weeks": 12,
        "reviews": [review_to_processed_dict(review) for review in reviews],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


# --- Pattern redaction (EC-PRI-01..04) ---


def test_email_removed_sentence_kept() -> None:
    text = "Please fix KYC. Contact me at reviewer.leak@example.com if needed soon."
    redacted = redact_text(text)
    assert "reviewer.leak@example.com" not in redacted
    assert "Please fix KYC." in redacted
    assert "if needed soon." in redacted
    assert REDACTION_MARKER in redacted
    assert not contains_identifier_pattern(redacted)


def test_phone_number_removed() -> None:
    text = "Support never called back at +91 98765 43210 after my complaint today."
    redacted = redact_text(text)
    assert "98765" not in redacted
    assert "+91" not in redacted
    assert "Support never called back at" in redacted
    assert "after my complaint today." in redacted
    assert not contains_identifier_pattern(redacted)


def test_handle_removed() -> None:
    text = "Message me at @groww_user_99 about the failed withdrawal status."
    redacted = redact_text(text)
    assert "@groww_user_99" not in redacted
    assert "Message me at" in redacted
    assert "about the failed withdrawal status." in redacted
    assert not contains_identifier_pattern(redacted)


def test_long_account_like_token_removed() -> None:
    hex_token = "a1b2c3d4e5f6071890abcdef"
    numeric_token = "12345678901234"
    text = (
        f"Device token {hex_token} and account {numeric_token} "
        "keep blocking my KYC upload."
    )
    redacted = redact_text(text)
    assert hex_token not in redacted
    assert numeric_token not in redacted
    assert "keep blocking my KYC upload." in redacted
    assert not contains_identifier_pattern(redacted)


@pytest.mark.parametrize("token", ["abcdef123456@grow", "1234567890123456@grow"])
def test_token_hiding_a_handle_is_fully_redacted(token: str) -> None:
    # Seen in a real export: an account-like token glued to a truncated email.
    text = f"Still no resolution even from {token}"
    redacted = redact_text(text)
    assert "@grow" not in redacted
    assert "Still no resolution even from" in redacted
    assert not contains_identifier_pattern(redacted)


def test_mixed_email_fixture_row_keeps_sentence() -> None:
    """Exit check: sentence + email keeps the sentence and loses the email."""
    review = _review(
        "Please fix KYC. Contact me at reviewer.leak@example.com if needed soon.",
        title="KYC email leak",
    )
    redacted = redact_review(review)
    assert redacted is not None
    assert "reviewer.leak@example.com" not in redacted.text
    assert "Please fix KYC." in redacted.text
    assert "if needed soon." in redacted.text


# --- Drop empty / identifier-only (EC-PRI-05) ---


def test_email_only_review_is_dropped() -> None:
    review = _review("reviewer.only@example.com", title=None)
    assert redact_review(review) is None


def test_empty_after_redaction_is_dropped() -> None:
    review = _review(
        "only@example.com",
        title="@only_handle",
    )
    # After redaction both fields are marker-only / empty.
    result = redact([review], write_output=False)
    assert result.dropped_empty == 1
    assert result.reviews == []


# --- Stable id (EC-PRI-06) ---


def test_redact_twice_yields_same_id() -> None:
    review = _review(
        "Please email help at leak@example.com about my rejected documents soon.",
        title="Need help",
    )
    first = redact_review(review)
    assert first is not None
    second = redact_review(first)
    assert second is not None
    assert first.id == second.id
    assert first.id == review_id(first.date, first.rating, first.text)
    assert "leak@example.com" not in first.text


# --- Identity columns absent (EC-PRI-07) ---


def test_redaction_output_has_no_identity_columns(tmp_path: Path) -> None:
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export, allow_short_export=False)
    ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    result = redact(project_root=tmp_path, write_output=True)

    assert result.output_path is not None
    payload = json.loads(result.output_path.read_text(encoding="utf-8"))
    assert "reviews" in payload

    for row in payload["reviews"]:
        assert set(row.keys()) == {"id", "rating", "title", "text", "date"}
        for column in IDENTITY_COLUMNS:
            assert column not in row

    serialized = json.dumps(payload)
    for column in IDENTITY_COLUMNS:
        assert column not in serialized

    # Theme-stage input must not contain the fixture email or reviewer names.
    assert "reviewer.leak@example.com" not in serialized
    assert "Asha K" not in serialized
    assert "asha_k" not in serialized


def test_downstream_file_has_no_identifier_patterns(tmp_path: Path) -> None:
    """Exit check: processed files used downstream have no identifier patterns."""
    reviews = [
        _review(
            "Please fix KYC. Contact me at reviewer.leak@example.com if needed soon.",
            title="KYC email leak",
        ),
        _review(
            "Call me at 9876543210 about withdrawals still pending for days now.",
            title="Phone in text",
        ),
        _review(
            "Ping @support_desk when the payment gateway times out again today.",
            title="Handle case",
        ),
        _review(
            "My device id deadbeefcafebabe00112233 keeps failing verification again.",
            title="Device token",
        ),
    ]
    windowed = tmp_path / "data" / "processed" / "windowed_reviews.json"
    _write_windowed(windowed, reviews)

    result = redact(project_root=tmp_path, write_output=True)
    assert result.output_path == tmp_path / "data" / "processed" / REDACTED_FILENAME

    for review in result.reviews:
        assert not contains_identifier_pattern(review.text)
        if review.title:
            assert not contains_identifier_pattern(review.title)


def test_missing_windowed_input_fails_with_named_reason(tmp_path: Path) -> None:
    with pytest.raises(PrivacyError) as exc_info:
        redact(project_root=tmp_path, write_output=True)
    assert exc_info.value.reason.startswith("windowed_missing:")


def test_fixture_pipeline_redacts_email_row(tmp_path: Path) -> None:
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export, allow_short_export=False)
    ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    result = redact(project_root=tmp_path)

    leak_rows = [
        review
        for review in result.reviews
        if review.title == "KYC email leak"
    ]
    assert len(leak_rows) == 1
    assert "example.com" not in leak_rows[0].text
    assert "Please fix KYC." in leak_rows[0].text
    assert load_config().identity_columns  # config still names dropped columns
