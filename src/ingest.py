"""Export ingest and date-window stage for the Groww weekly review pulse."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from dateutil import parser as date_parser
from langdetect import DetectorFactory, LangDetectException, detect

from src.config import MIN_WINDOW_WEEKS, PipelineConfig, load_config
from src.records import Review

# Stable language detection across runs.
DetectorFactory.seed = 0

PROCESSED_FILENAME = "windowed_reviews.json"
ALLOWED_EXPORT_SUFFIXES = {".csv", ".json"}
REVIEW_OUTPUT_FIELDS = ("id", "rating", "title", "text", "date")
MIN_REVIEW_WORDS = 8

# Broad emoji / pictograph ranges (strip before word count, language, and id hash).
_EMOJI_PATTERN = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"  # flags
    "\U0001F300-\U0001F5FF"  # symbols & pictographs
    "\U0001F600-\U0001F64F"  # emoticons
    "\U0001F680-\U0001F6FF"  # transport
    "\U0001F700-\U0001F77F"  # alchemical
    "\U0001F780-\U0001F7FF"  # geometric
    "\U0001F800-\U0001F8FF"  # arrows
    "\U0001F900-\U0001F9FF"  # supplemental
    "\U0001FA00-\U0001FA6F"  # chess
    "\U0001FA70-\U0001FAFF"  # symbols extended
    "\U00002702-\U000027B0"  # dingbats
    "\U0000FE00-\U0000FE0F"  # variation selectors
    "\U0000200D"  # ZWJ
    "\U000024C2-\U0001F251"
    "]+",
    flags=re.UNICODE,
)
_MULTI_SPACE = re.compile(r"\s+")


class IngestError(ValueError):
    """Raised when ingest or the date window cannot complete."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class IngestResult:
    """Windowed reviews plus counts for the run record."""

    reviews: list[Review]
    window_start: Optional[date]
    window_end: date
    window_weeks: int
    skipped_rows: int = 0
    outside_window_count: int = 0
    duplicate_count: int = 0
    export_path: Optional[Path] = None
    output_path: Optional[Path] = None
    short_export: bool = False
    earliest_kept: Optional[date] = None
    latest_kept: Optional[date] = None
    skip_reasons: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_start": self.window_start.isoformat() if self.window_start else None,
            "window_end": self.window_end.isoformat(),
            "window_weeks": self.window_weeks,
            "skipped_rows": self.skipped_rows,
            "outside_window_count": self.outside_window_count,
            "duplicate_count": self.duplicate_count,
            "export_path": str(self.export_path) if self.export_path else None,
            "short_export": self.short_export,
            "earliest_kept": self.earliest_kept.isoformat() if self.earliest_kept else None,
            "latest_kept": self.latest_kept.isoformat() if self.latest_kept else None,
            "skip_reasons": dict(self.skip_reasons),
            "reviews": [review_to_processed_dict(review) for review in self.reviews],
        }


def review_to_processed_dict(review: Review) -> dict[str, Any]:
    """Serialize only the Phase 2 processed fields."""
    return {
        "id": review.id,
        "rating": review.rating,
        "title": review.title,
        "text": review.text,
        "date": review.date.isoformat(),
    }


def review_id(review_date: date, rating: int, text: str) -> str:
    """Stable hash of date, rating, and text (pre-redaction at this stage)."""
    payload = f"{review_date.isoformat()}|{rating}|{text}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _processed_dir(root: Optional[Path] = None) -> Path:
    return (root or _project_root()) / "data" / "processed"


def _out_dir(root: Optional[Path] = None) -> Path:
    return (root or _project_root()) / "data" / "out"


def resolve_export_file(export_path: Path) -> Path:
    """Resolve a single CSV/JSON export under the configured path."""
    if export_path.is_file():
        if export_path.suffix.lower() not in ALLOWED_EXPORT_SUFFIXES:
            raise IngestError(f"export_unsupported_type:{export_path.suffix}")
        return export_path

    if not export_path.exists():
        raise IngestError(f"export_missing:{export_path}")

    if not export_path.is_dir():
        raise IngestError(f"export_missing:{export_path}")

    candidates = sorted(
        path
        for path in export_path.iterdir()
        if path.is_file() and path.suffix.lower() in ALLOWED_EXPORT_SUFFIXES
    )
    if not candidates:
        raise IngestError(f"export_missing:{export_path}")
    if len(candidates) > 1:
        raise IngestError(f"export_ambiguous:{export_path}")
    return candidates[0]


def _load_rows(path: Path) -> list[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None:
                raise IngestError("export_headers_missing")
            return [dict(row) for row in reader]

    if suffix == ".json":
        with path.open(encoding="utf-8") as handle:
            payload = json.load(handle)
        if isinstance(payload, list):
            rows = payload
        elif isinstance(payload, dict):
            if isinstance(payload.get("reviews"), list):
                rows = payload["reviews"]
            else:
                rows = [payload]
        else:
            raise IngestError("export_json_invalid")
        if not all(isinstance(row, dict) for row in rows):
            raise IngestError("export_json_invalid")
        return rows

    raise IngestError(f"export_unsupported_type:{suffix}")


def _cell(row: Mapping[str, Any], column: str) -> Any:
    if column in row:
        return row[column]
    # Tolerate minor header whitespace differences without guessing names.
    stripped = {str(key).strip(): value for key, value in row.items()}
    return stripped.get(column)


def _validate_headers(rows: Sequence[Mapping[str, Any]], config: PipelineConfig) -> None:
    if not rows:
        # Empty file still needs headers; CSV path raises earlier. JSON empty list
        # has no headers to check — treat as no usable reviews later.
        return

    headers = {str(key).strip() for key in rows[0].keys()}
    for logical in ("rating", "text", "date"):
        export_name = config.columns[logical]
        if export_name not in headers:
            raise IngestError(f"columns_unmapped:{logical}:{export_name}")


def _parse_rating(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 5 else None
    text = str(value).strip()
    if not text:
        return None
    try:
        rating = int(float(text))
    except ValueError:
        return None
    if rating < 1 or rating > 5:
        return None
    return rating


def _parse_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        parsed = date_parser.parse(text)
    except (ValueError, OverflowError, TypeError):
        return None
    return parsed.date()


def _parse_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_title(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def strip_emojis(value: str) -> str:
    """Remove emoji / pictographs and collapse leftover whitespace."""
    cleaned = _EMOJI_PATTERN.sub(" ", value)
    return _MULTI_SPACE.sub(" ", cleaned).strip()


def word_count(value: str) -> int:
    """Count whitespace-separated words in cleaned text."""
    if not value or not value.strip():
        return 0
    return len(value.split())


def is_english(value: str) -> bool:
    """Return True when langdetect labels the text as English."""
    try:
        return detect(value) == "en"
    except LangDetectException:
        return False


def _mapped_rows(
    rows: Iterable[Mapping[str, Any]],
    config: PipelineConfig,
) -> tuple[list[Review], int, dict[str, int], int]:
    """Map rows through config only. Identity columns are never read into records.

    After mapping: strip emojis, then skip short (<8 words) and non-English text,
    then hash/dedupe. Filters run before the date window.
    """
    title_column = config.columns.get("title")
    rating_column = config.columns["rating"]
    text_column = config.columns["text"]
    date_column = config.columns["date"]

    reviews: list[Review] = []
    seen_ids: set[str] = set()
    skipped = 0
    duplicates = 0
    skip_reasons: dict[str, int] = {
        "blank_rating": 0,
        "blank_text": 0,
        "bad_date": 0,
        "short_text": 0,
        "non_english": 0,
    }

    for row in rows:
        rating = _parse_rating(_cell(row, rating_column))
        text = _parse_text(_cell(row, text_column))
        review_date = _parse_date(_cell(row, date_column))
        title = _parse_title(_cell(row, title_column)) if title_column else None

        if rating is None:
            skipped += 1
            skip_reasons["blank_rating"] += 1
            continue
        if text is None:
            skipped += 1
            skip_reasons["blank_text"] += 1
            continue
        if review_date is None:
            skipped += 1
            skip_reasons["bad_date"] += 1
            continue

        # 1) Strip emojis from title and text before word/language/id work.
        text = strip_emojis(text)
        if title is not None:
            title = strip_emojis(title) or None

        if not text:
            skipped += 1
            skip_reasons["blank_text"] += 1
            continue

        # 2) Discard reviews with fewer than 8 words in remaining text.
        if word_count(text) < MIN_REVIEW_WORDS:
            skipped += 1
            skip_reasons["short_text"] += 1
            continue

        # 3) Discard non-English reviews.
        if not is_english(text):
            skipped += 1
            skip_reasons["non_english"] += 1
            continue

        rid = review_id(review_date, rating, text)
        if rid in seen_ids:
            duplicates += 1
            continue
        seen_ids.add(rid)
        reviews.append(
            Review(
                id=rid,
                rating=rating,
                text=text,
                date=review_date,
                title=title,
                theme=None,
            )
        )

    return reviews, skipped, skip_reasons, duplicates


def _window_bounds(run_date: date, window_weeks: int) -> tuple[date, date]:
    window_end = run_date
    window_start = run_date - timedelta(weeks=window_weeks)
    return window_start, window_end


def _export_span_weeks(reviews: Sequence[Review]) -> float:
    if not reviews:
        return 0.0
    earliest = min(review.date for review in reviews)
    latest = max(review.date for review in reviews)
    return (latest - earliest).days / 7.0


def apply_window(
    reviews: Sequence[Review],
    *,
    window_weeks: int,
    run_date: date,
    allow_short_export: bool,
) -> tuple[list[Review], int, bool]:
    """Keep reviews inside the window; enforce the short-export rule on export span."""
    window_start, window_end = _window_bounds(run_date, window_weeks)
    kept: list[Review] = []
    outside = 0
    for review in reviews:
        if window_start <= review.date <= window_end:
            kept.append(review)
        else:
            outside += 1

    # Empty kept set stops first (EC-WIN-04), before the short-span rule.
    if not kept:
        raise IngestError("empty_window:no_reviews_in_date_window")

    export_span_weeks = _export_span_weeks(reviews)
    short_export = export_span_weeks < float(MIN_WINDOW_WEEKS)
    if short_export and not allow_short_export:
        raise IngestError(
            f"export_span_below_minimum:{export_span_weeks:.2f}_weeks"
            f"_require_allow_short_export"
        )

    return kept, outside, short_export


def write_processed(
    result: IngestResult,
    *,
    output_dir: Optional[Path] = None,
) -> Path:
    """Write windowed reviews (id, rating, title, text, date only)."""
    directory = output_dir or _processed_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / PROCESSED_FILENAME
    with path.open("w", encoding="utf-8") as handle:
        json.dump(result.to_dict(), handle, indent=2)
        handle.write("\n")
    result.output_path = path
    return path


def ingest(
    config: Optional[PipelineConfig] = None,
    *,
    export_file: Optional[Path] = None,
    run_date: Optional[date] = None,
    project_root: Optional[Path] = None,
    write_output: bool = True,
) -> IngestResult:
    """
    Ingest one CSV/JSON export, drop identity columns, window, and write processed.

    Expects the local export written by fetch (or a fixture path in tests).
    Does not write pulse.txt.
    """
    root = project_root or _project_root()
    cfg = config or load_config()
    today = run_date or date.today()
    path = resolve_export_file(Path(export_file) if export_file else cfg.export_path)

    rows = _load_rows(path)
    _validate_headers(rows, cfg)
    parsed, skipped, skip_reasons, duplicates = _mapped_rows(rows, cfg)

    if not parsed:
        raise IngestError("no_usable_reviews:all_rows_skipped_or_empty")

    kept, outside, short_export = apply_window(
        parsed,
        window_weeks=cfg.window_weeks,
        run_date=today,
        allow_short_export=cfg.allow_short_export,
    )

    earliest = min(review.date for review in kept)
    latest = max(review.date for review in kept)

    # Architecture: window_start/end are the actual dates used (for the note header).
    result = IngestResult(
        reviews=kept,
        window_start=earliest,
        window_end=latest,
        window_weeks=cfg.window_weeks,
        skipped_rows=skipped,
        outside_window_count=outside,
        duplicate_count=duplicates,
        export_path=path,
        short_export=short_export,
        earliest_kept=earliest,
        latest_kept=latest,
        skip_reasons=skip_reasons,
    )

    if write_output:
        write_processed(result, output_dir=_processed_dir(root))

    return result

