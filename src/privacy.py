"""Identifier redaction stage for the Groww weekly review pulse."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Optional, Sequence

from src.config import PipelineConfig, load_config
from src.ingest import (
    PROCESSED_FILENAME as WINDOWED_FILENAME,
    review_id,
    review_to_processed_dict,
)
from src.records import Review

REDACTED_FILENAME = "redacted_reviews.json"
REDACTION_MARKER = "[REDACTED]"

# Marker used when identifiers are removed; quote selection skips spans that still hold it.
_REDACTION_MARKER_PATTERN = re.compile(re.escape(REDACTION_MARKER))
_MULTI_SPACE = re.compile(r"\s+")

# Order matters: emails before @handles so addresses are not split into handles.
_EMAIL_PATTERN = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)
# Phone candidates: digit runs with common separators; validated by digit count.
# Spaces/tabs only — not newlines — so a note date line cannot join the next count.
_PHONE_CANDIDATE_PATTERN = re.compile(
    r"(?<!\w)(?:\+?\d[\d \t\-().]{7,}\d)(?!\w)"
)
_HANDLE_PATTERN = re.compile(r"(?<!\w)@[A-Za-z0-9_]{2,}\b")
# Long hex (device-like) or long numeric account tokens.
_LONG_HEX_PATTERN = re.compile(r"\b[0-9a-fA-F]{12,}\b")
_LONG_NUMERIC_PATTERN = re.compile(r"\b\d{10,}\b")
_DIGIT_ONLY = re.compile(r"\D+")


def _is_phone_match(match: re.Match[str]) -> bool:
    digits = _DIGIT_ONLY.sub("", match.group(0))
    return 10 <= len(digits) <= 15


def _redact_phones(text: str) -> str:
    return _PHONE_CANDIDATE_PATTERN.sub(
        lambda m: REDACTION_MARKER if _is_phone_match(m) else m.group(0),
        text,
    )


class PrivacyError(ValueError):
    """Raised when the privacy stage cannot complete."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class PrivacyResult:
    """Redacted reviews plus drop counts for the run record."""

    reviews: list[Review]
    dropped_empty: int = 0
    input_count: int = 0
    input_path: Optional[Path] = None
    output_path: Optional[Path] = None
    window_start: Optional[date] = None
    window_end: Optional[date] = None
    window_weeks: Optional[int] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "window_start": self.window_start.isoformat() if self.window_start else None,
            "window_end": self.window_end.isoformat() if self.window_end else None,
            "window_weeks": self.window_weeks,
            "dropped_empty": self.dropped_empty,
            "input_count": self.input_count,
            "input_path": str(self.input_path) if self.input_path else None,
            "reviews": [review_to_processed_dict(review) for review in self.reviews],
        }
        # Preserve non-conflicting window metadata from Phase 2 for later stages.
        for key, value in self.metadata.items():
            if key not in payload:
                payload[key] = value
        return payload


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _processed_dir(root: Optional[Path] = None) -> Path:
    return (root or _project_root()) / "data" / "processed"


def contains_identifier_pattern(value: str) -> bool:
    """True when text still matches a Phase 3 identifier pattern."""
    if not value:
        return False
    if _EMAIL_PATTERN.search(value):
        return True
    if any(_is_phone_match(m) for m in _PHONE_CANDIDATE_PATTERN.finditer(value)):
        return True
    if _HANDLE_PATTERN.search(value):
        return True
    if _LONG_HEX_PATTERN.search(value):
        return True
    if _LONG_NUMERIC_PATTERN.search(value):
        return True
    return False


def contains_redaction_marker(value: str) -> bool:
    """True when text still contains the redaction marker."""
    if not value:
        return False
    return REDACTION_MARKER in value


def _redact_once(text: str) -> str:
    text = _EMAIL_PATTERN.sub(REDACTION_MARKER, text)
    text = _redact_phones(text)
    text = _HANDLE_PATTERN.sub(REDACTION_MARKER, text)
    text = _LONG_HEX_PATTERN.sub(REDACTION_MARKER, text)
    text = _LONG_NUMERIC_PATTERN.sub(REDACTION_MARKER, text)
    return text


def redact_text(value: str) -> str:
    """Remove emails, phones, @handles, and long account-like tokens."""
    # Repeat until stable: a later pass can expose an earlier pattern, e.g.
    # "abcdef123456@grow" only becomes a bare "@grow" handle after the hex pass.
    text = value
    while True:
        redacted = _redact_once(text)
        if redacted == text:
            break
        text = redacted
    return _MULTI_SPACE.sub(" ", text).strip()


def _content_empty(value: Optional[str]) -> bool:
    """True when value is empty after stripping markers and whitespace."""
    if value is None:
        return True
    stripped = _REDACTION_MARKER_PATTERN.sub(" ", value)
    stripped = _MULTI_SPACE.sub(" ", stripped).strip()
    return not stripped


def redact_review(review: Review) -> Optional[Review]:
    """
    Redact title and text, recompute id from date|rating|redacted text.

    Returns None when title and text are empty after redaction.
    """
    redacted_text = redact_text(review.text) if review.text else ""
    redacted_title: Optional[str] = None
    if review.title:
        cleaned_title = redact_text(review.title)
        redacted_title = cleaned_title or None

    if _content_empty(redacted_title) and _content_empty(redacted_text):
        return None

    # Stored id is always the hash of date, rating, and redacted text.
    new_id = review_id(review.date, review.rating, redacted_text)
    return Review(
        id=new_id,
        rating=review.rating,
        text=redacted_text,
        date=review.date,
        title=redacted_title,
        theme=review.theme,
    )


def redact_reviews(reviews: Sequence[Review]) -> tuple[list[Review], int]:
    """Redact a sequence of reviews; return kept reviews and empty-drop count."""
    kept: list[Review] = []
    dropped = 0
    for review in reviews:
        redacted = redact_review(review)
        if redacted is None:
            dropped += 1
            continue
        kept.append(redacted)
    return kept, dropped


def _parse_optional_date(value: Any) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise PrivacyError(f"windowed_payload_invalid_date:{value!r}")


def load_windowed_reviews(path: Path) -> tuple[list[Review], dict[str, Any]]:
    """Load Phase 2 windowed output. Returns reviews and leftover metadata."""
    if not path.exists():
        raise PrivacyError(f"windowed_missing:{path}")
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise PrivacyError("windowed_payload_invalid")
    raw_reviews = payload.get("reviews")
    if not isinstance(raw_reviews, list):
        raise PrivacyError("windowed_reviews_missing")

    reviews = [Review.from_dict(item) for item in raw_reviews]
    metadata = {
        key: value
        for key, value in payload.items()
        if key
        not in {
            "reviews",
            "dropped_empty",
            "input_count",
            "input_path",
        }
    }
    return reviews, metadata


def write_redacted(
    result: PrivacyResult,
    *,
    output_dir: Optional[Path] = None,
) -> Path:
    """Write redacted reviews (id, rating, title, text, date only)."""
    directory = output_dir or _processed_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / REDACTED_FILENAME
    with path.open("w", encoding="utf-8") as handle:
        json.dump(result.to_dict(), handle, indent=2)
        handle.write("\n")
    result.output_path = path
    return path


def redact(
    reviews: Optional[Sequence[Review]] = None,
    *,
    config: Optional[PipelineConfig] = None,
    input_path: Optional[Path] = None,
    project_root: Optional[Path] = None,
    write_output: bool = True,
) -> PrivacyResult:
    """
    Redact windowed reviews and write the redacted processed file.

    Later stages (themes, quotes, models) must read this output, not the
    raw windowed file. Identity columns are already absent from Phase 2 input.
    """
    # Config is reserved for future privacy knobs; load to fail early if broken.
    _ = config or load_config()
    root = project_root or _project_root()
    processed = _processed_dir(root)

    metadata: dict[str, Any] = {}
    source_path: Optional[Path] = None
    if reviews is None:
        source_path = Path(input_path) if input_path else processed / WINDOWED_FILENAME
        reviews, metadata = load_windowed_reviews(source_path)
    else:
        reviews = list(reviews)

    kept, dropped = redact_reviews(reviews)

    window_start = _parse_optional_date(metadata.get("window_start"))
    window_end = _parse_optional_date(metadata.get("window_end"))
    window_weeks = metadata.get("window_weeks")
    if window_weeks is not None and not isinstance(window_weeks, int):
        raise PrivacyError("windowed_payload_invalid_window_weeks")

    # Drop keys we replace explicitly so to_dict stays consistent.
    passthrough = {
        key: value
        for key, value in metadata.items()
        if key
        not in {
            "window_start",
            "window_end",
            "window_weeks",
            "reviews",
        }
    }

    result = PrivacyResult(
        reviews=kept,
        dropped_empty=dropped,
        input_count=len(reviews),
        input_path=source_path,
        window_start=window_start,
        window_end=window_end,
        window_weeks=window_weeks,
        metadata=passthrough,
    )

    if write_output:
        write_redacted(result, output_dir=processed)

    return result
