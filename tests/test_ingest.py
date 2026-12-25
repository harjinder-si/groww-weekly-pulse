"""Phase 2: ingest and date-window tests (EV-GATE-02, EV-GATE-03, EV-GATE-04)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from src.config import ConfigError, load_config, validate_raw_config
from src.ingest import (
    IngestError,
    ingest,
    review_id,
    review_to_processed_dict,
    strip_emojis,
    word_count,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DEFAULT_CONFIG = ROOT / "config" / "pipeline.yaml"
RUN_DATE = date(2026, 12, 17)

# All kept bodies must be English and at least 8 words after emoji strip.
EN_KYC = "KYC verification keeps rejecting my PAN documents after every upload"
EN_PAY = "UPI payment failed twice while I was buying stocks yesterday evening"
EN_WITHDRAW = "Withdrawal is pending for days and customer support does not help me"
EN_ONBOARD = "Sign up and onboarding asks for the same details again and again"
EN_GENERIC = "This Groww review has enough English words to pass the length filter"
EN_DUP = "Same review body text appears twice and must collapse to one id value"
EN_TODAY = "In window review text has enough English words for the length filter today"
EN_EARLY = "Also in window review text has enough English words for the length filter"
EN_OLD = "Outside window review text has enough English words for the length filter"
EN_OLD_ONE = "Very old review text one still has enough English words for filtering"
EN_OLD_TWO = "Very old review text two still has enough English words for filtering"
EN_SHORT_SPAN_A = "Short span review one still has enough English words for filtering today"
EN_SHORT_SPAN_B = "Short span review two still has enough English words for filtering today"
EN_JSON = "PAN verification failed again while I tried to finish my KYC upload"


def _base_raw() -> dict:
    with DEFAULT_CONFIG.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    assert isinstance(raw, dict)
    return raw


def _config_for(
    tmp_path: Path,
    *,
    export_path: Path | str,
    allow_short_export: bool = False,
    window_weeks: int = 12,
):
    raw = _base_raw()
    raw["export_path"] = str(export_path)
    raw["allow_short_export"] = allow_short_export
    raw["window_weeks"] = window_weeks
    return validate_raw_config(raw, project_root=ROOT)


def _write_csv(path: Path, header: list[str], rows: list[list[object]]) -> Path:
    lines = [",".join(header)]
    for row in rows:
        cells = []
        for cell in row:
            text = "" if cell is None else str(cell)
            if any(ch in text for ch in [",", '"', "\n"]):
                text = '"' + text.replace('"', '""') + '"'
            cells.append(text)
        lines.append(",".join(cells))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _processed_payload(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --- EV-GATE-02: missing export / unmapped columns / no store client ---


def test_missing_export_stops_with_named_reason(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    out = tmp_path / "data" / "out"
    out.mkdir(parents=True)
    processed = tmp_path / "data" / "processed"
    processed.mkdir(parents=True)

    config = _config_for(tmp_path, export_path=inbox)
    with pytest.raises(IngestError) as exc_info:
        ingest(
            config,
            run_date=RUN_DATE,
            project_root=tmp_path,
            write_output=True,
        )
    assert exc_info.value.reason.startswith("export_missing:")
    assert not (out / "pulse.txt").exists()
    assert not (processed / "windowed_reviews.json").exists()


def test_unknown_file_shape_fails_and_writes_no_partial(tmp_path: Path) -> None:
    export = tmp_path / "bad.csv"
    _write_csv(
        export,
        ["Foo", "Bar", "Baz"],
        [["1", "hello", "2026-12-01"]],
    )
    processed = tmp_path / "data" / "processed"
    processed.mkdir(parents=True)
    out = tmp_path / "data" / "out"
    out.mkdir(parents=True)

    config = _config_for(tmp_path, export_path=export)
    with pytest.raises(IngestError) as exc_info:
        ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert exc_info.value.reason.startswith("columns_unmapped:")
    assert not (processed / "windowed_reviews.json").exists()
    assert not (out / "pulse.txt").exists()


def test_ingest_reads_local_export_file(tmp_path: Path) -> None:
    """Ingest consumes the local export (from fetch or a fixture path)."""
    export = tmp_path / "reviews.csv"
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [[2, "KYC", EN_KYC, "2026-12-10"]],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert len(result.reviews) == 1
    assert result.export_path == export


# --- EV-GATE-03: skips, title, dedupe, identity drop, default inbox ---


def test_known_columns_map_into_fields(tmp_path: Path) -> None:
    export = tmp_path / "mapped.csv"
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [[3, "Payments failed", EN_PAY, "2026-12-05"]],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    review = result.reviews[0]
    assert review.rating == 3
    assert review.title == "Payments failed"
    assert review.text == EN_PAY
    assert review.date == date(2026, 12, 5)


def test_blank_rating_text_and_bad_date_are_skipped(tmp_path: Path) -> None:
    export = tmp_path / "skips.csv"
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [
            ["", "Blank rating", EN_GENERIC, "2026-12-10"],
            [2, "Blank text", "", "2026-12-10"],
            [2, "Bad date", EN_GENERIC, "not-a-date"],
            [4, "Good", EN_GENERIC, "2026-12-10"],
        ],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert result.skipped_rows == 3
    assert result.skip_reasons["blank_rating"] == 1
    assert result.skip_reasons["blank_text"] == 1
    assert result.skip_reasons["bad_date"] == 1
    assert len(result.reviews) == 1
    assert result.reviews[0].text == EN_GENERIC


def test_missing_title_column_stays_blank(tmp_path: Path) -> None:
    export = tmp_path / "no_title.csv"
    _write_csv(
        export,
        ["Score", "Review Text", "Review Date"],
        [[2, EN_KYC, "2026-12-10"]],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert result.reviews[0].title is None


def test_present_title_is_kept(tmp_path: Path) -> None:
    export = tmp_path / "with_title.csv"
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [[1, "Cannot withdraw", EN_WITHDRAW, "2026-12-08"]],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert result.reviews[0].title == "Cannot withdraw"


def test_duplicate_reviews_collapse_to_one_id(tmp_path: Path) -> None:
    export = tmp_path / "dupes.csv"
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [
            [2, "A", EN_DUP, "2026-12-01"],
            [2, "B", EN_DUP, "2026-12-01"],
        ],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert len(result.reviews) == 1
    assert result.duplicate_count == 1
    expected = review_id(date(2026, 12, 1), 2, EN_DUP)
    assert result.reviews[0].id == expected


def test_identity_columns_absent_from_processed_output(tmp_path: Path) -> None:
    export = tmp_path / "identity.csv"
    _write_csv(
        export,
        [
            "Reviewer Name",
            "Profile Name",
            "Device Id",
            "User Id",
            "Score",
            "Review Title",
            "Review Text",
            "Review Date",
        ],
        [
            [
                "Asha K",
                "asha_k",
                "device-aa11bb22cc33dd44",
                "user-1001",
                2,
                "KYC stuck",
                EN_KYC,
                "2026-12-10",
            ]
        ],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    payload = _processed_payload(result.output_path)
    raw = result.output_path.read_text(encoding="utf-8")

    assert "Asha K" not in raw
    assert "asha_k" not in raw
    assert "device-aa11bb22cc33dd44" not in raw
    assert "user-1001" not in raw

    review = payload["reviews"][0]
    assert set(review.keys()) == {"id", "rating", "title", "text", "date"}
    assert "Reviewer Name" not in review


def test_default_export_path_is_inbox() -> None:
    config = load_config()
    assert config.export_path == (ROOT / "data" / "inbox").resolve()


def test_fixture_export_produces_processed_fields_only(tmp_path: Path) -> None:
    fixture = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(tmp_path, export_path=fixture)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert result.reviews
    payload = _processed_payload(result.output_path)
    for review in payload["reviews"]:
        assert set(review.keys()) == {"id", "rating", "title", "text", "date"}
        assert word_count(review["text"]) >= 8
    assert set(review_to_processed_dict(result.reviews[0]).keys()) == {
        "id",
        "rating",
        "title",
        "text",
        "date",
    }


# --- New Phase 2 filters: emoji, short text, non-English ---


def test_emojis_stripped_but_words_kept(tmp_path: Path) -> None:
    export = tmp_path / "emoji.csv"
    raw_text = "KYC verification 😡 keeps rejecting my PAN documents after upload 👍"
    expected = strip_emojis(raw_text)
    assert "😡" not in expected
    assert "👍" not in expected
    assert word_count(expected) >= 8

    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [[2, "KYC stuck 🔥", raw_text, "2026-12-10"]],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert len(result.reviews) == 1
    assert "😡" not in result.reviews[0].text
    assert "👍" not in result.reviews[0].text
    assert "🔥" not in (result.reviews[0].title or "")
    assert result.reviews[0].text == expected
    assert result.reviews[0].title == "KYC stuck"


def test_short_text_under_eight_words_is_skipped(tmp_path: Path) -> None:
    export = tmp_path / "short_words.csv"
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [
            [2, "Too short", "Bad app very slow", "2026-12-10"],
            [3, "Long enough", EN_GENERIC, "2026-12-10"],
        ],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert result.skip_reasons["short_text"] == 1
    assert len(result.reviews) == 1
    assert result.reviews[0].text == EN_GENERIC


def test_non_english_review_is_skipped(tmp_path: Path) -> None:
    export = tmp_path / "lang.csv"
    hindi = (
        "यह एप्लिकेशन बहुत खराब है और केवाईसी बार बार फेल हो रहा है मेरे खाते में"
    )
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [
            [1, "Hindi", hindi, "2026-12-10"],
            [2, "English", EN_GENERIC, "2026-12-10"],
        ],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert result.skip_reasons["non_english"] == 1
    assert len(result.reviews) == 1
    assert result.reviews[0].text == EN_GENERIC


def test_english_review_is_kept(tmp_path: Path) -> None:
    export = tmp_path / "english.csv"
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [[2, "Onboarding", EN_ONBOARD, "2026-12-10"]],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert len(result.reviews) == 1
    assert result.skip_reasons["non_english"] == 0
    assert result.skip_reasons["short_text"] == 0
    assert result.reviews[0].text == EN_ONBOARD


# --- EV-GATE-04: window, empty window, short export ---


def test_older_than_window_dropped_and_counted(tmp_path: Path) -> None:
    export = tmp_path / "window.csv"
    old = RUN_DATE - timedelta(weeks=13)
    early_kept = RUN_DATE - timedelta(weeks=8)
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [
            [2, "Today", EN_TODAY, RUN_DATE.isoformat()],
            [3, "Early", EN_EARLY, early_kept.isoformat()],
            [1, "Old", EN_OLD, old.isoformat()],
        ],
    )
    config = _config_for(tmp_path, export_path=export)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert len(result.reviews) == 2
    assert result.outside_window_count == 1
    assert result.earliest_kept == early_kept
    assert result.latest_kept == RUN_DATE
    assert all(review.date >= early_kept for review in result.reviews)


def test_all_old_reviews_stop_without_pulse(tmp_path: Path) -> None:
    export = tmp_path / "all_old.csv"
    old = RUN_DATE - timedelta(weeks=20)
    older = RUN_DATE - timedelta(weeks=28)
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [
            [2, "Old", EN_OLD_ONE, old.isoformat()],
            [1, "Older", EN_OLD_TWO, older.isoformat()],
        ],
    )
    out = tmp_path / "data" / "out"
    out.mkdir(parents=True)
    (out / "pulse.txt").write_text("previous good note\n", encoding="utf-8")

    config = _config_for(tmp_path, export_path=export)
    with pytest.raises(IngestError) as exc_info:
        ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert exc_info.value.reason.startswith("empty_window:")
    assert (out / "pulse.txt").read_text(encoding="utf-8") == "previous good note\n"
    assert not (tmp_path / "data" / "processed" / "windowed_reviews.json").exists()


def test_unmarked_short_export_stops(tmp_path: Path) -> None:
    export = tmp_path / "short.csv"
    start = RUN_DATE - timedelta(weeks=5)
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [
            [2, "A", EN_SHORT_SPAN_A, start.isoformat()],
            [3, "B", EN_SHORT_SPAN_B, RUN_DATE.isoformat()],
        ],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=False)
    with pytest.raises(IngestError) as exc_info:
        ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert exc_info.value.reason.startswith("export_span_below_minimum:")


def test_marked_short_export_keeps_actual_dates(tmp_path: Path) -> None:
    export = tmp_path / "short_ok.csv"
    start = RUN_DATE - timedelta(weeks=5)
    _write_csv(
        export,
        ["Score", "Review Title", "Review Text", "Review Date"],
        [
            [2, "A", EN_SHORT_SPAN_A, start.isoformat()],
            [3, "B", EN_SHORT_SPAN_B, RUN_DATE.isoformat()],
        ],
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert result.short_export is True
    assert len(result.reviews) == 2
    assert result.window_start == start
    assert result.window_end == RUN_DATE
    assert result.earliest_kept == start
    assert result.latest_kept == RUN_DATE


def test_out_of_range_window_never_reaches_ingest() -> None:
    raw = _base_raw()
    raw["window_weeks"] = 7
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=ROOT)
    assert "window_weeks_out_of_range" in exc_info.value.reason


def test_json_export_is_accepted(tmp_path: Path) -> None:
    export = tmp_path / "reviews.json"
    export.write_text(
        json.dumps(
            [
                {
                    "Score": 2,
                    "Review Title": "KYC",
                    "Review Text": EN_JSON,
                    "Review Date": "2026-12-01",
                }
            ]
        ),
        encoding="utf-8",
    )
    config = _config_for(tmp_path, export_path=export, allow_short_export=True)
    result = ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    assert len(result.reviews) == 1
    assert result.reviews[0].text == EN_JSON
