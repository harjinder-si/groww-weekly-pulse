"""Phase 2: public review fetch tests (EV-GATE-02 / EC-EXP-10)."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from src.config import validate_raw_config
from src.fetch import EXPORT_FILENAME, FetchError, fetch_reviews
from src.ingest import ingest
from src.privacy import redact

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "pipeline.yaml"
RUN_DATE = __import__("datetime").date(2026, 12, 17)


def _base_raw() -> dict:
    with DEFAULT_CONFIG.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    assert isinstance(raw, dict)
    return raw


def _config_for(tmp_path: Path, **overrides):
    raw = _base_raw()
    raw["export_path"] = str(tmp_path / "data" / "inbox")
    raw.update(overrides)
    return validate_raw_config(raw, project_root=ROOT)


def _mock_reviews(*_args, **_kwargs):
    return [
        {
            "score": 2,
            "content": "KYC verification keeps rejecting my PAN documents after every upload",
            "at": datetime(2026, 12, 10, 12, 0, 0),
            "title": "KYC stuck",
            "userName": "should-not-appear",
        },
        {
            "score": 1,
            "content": "Withdrawal is pending for days and customer support does not help me",
            "at": datetime(2026, 12, 8, 9, 0, 0),
            "userName": "also-hidden",
        },
    ]


def test_fetch_writes_inbox_csv_with_configured_columns(tmp_path: Path) -> None:
    config = _config_for(tmp_path, fetch_count=50)
    seen: dict[str, object] = {}

    def pull(package_id: str, *, lang: str, country: str, count: int):
        seen["package_id"] = package_id
        seen["lang"] = lang
        seen["country"] = country
        seen["count"] = count
        return _mock_reviews()

    result = fetch_reviews(config, project_root=tmp_path, pull=pull)
    assert result.package_id == "com.nextbillion.groww"
    assert result.review_count == 2
    assert seen["package_id"] == "com.nextbillion.groww"
    assert seen["lang"] == "en"
    assert seen["country"] == "in"
    assert seen["count"] == 50
    assert result.export_path.name == EXPORT_FILENAME
    assert result.export_path.exists()

    with result.export_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0].keys() == {"Score", "Review Title", "Review Text", "Review Date"}
    assert "Reviewer Name" not in rows[0]
    assert "userName" not in rows[0]
    assert rows[0]["Score"] == "2"
    assert "KYC verification" in rows[0]["Review Text"]
    assert rows[0]["Review Date"] == "2026-12-10"
    assert rows[1]["Review Title"] == ""


def test_fetch_empty_raises_named_reason(tmp_path: Path) -> None:
    config = _config_for(tmp_path)

    def pull(*_args, **_kwargs):
        return []

    with pytest.raises(FetchError) as exc_info:
        fetch_reviews(config, project_root=tmp_path, pull=pull)
    assert exc_info.value.reason.startswith("fetch_empty:")


def test_fetch_failure_raises_named_reason(tmp_path: Path) -> None:
    config = _config_for(tmp_path)

    def pull(*_args, **_kwargs):
        raise RuntimeError("network down")

    with pytest.raises(FetchError) as exc_info:
        fetch_reviews(config, project_root=tmp_path, pull=pull)
    assert exc_info.value.reason.startswith("fetch_failed:")


def test_mocked_fetch_then_ingest_then_privacy(tmp_path: Path) -> None:
    config = _config_for(tmp_path, allow_short_export=True, fetch_count=10)
    fetch_result = fetch_reviews(config, project_root=tmp_path, pull=_mock_reviews)
    ingest_result = ingest(
        config,
        export_file=fetch_result.export_path,
        run_date=RUN_DATE,
        project_root=tmp_path,
    )
    assert len(ingest_result.reviews) == 2
    privacy_result = redact(project_root=tmp_path)
    assert len(privacy_result.reviews) == 2
    serialized = privacy_result.output_path.read_text(encoding="utf-8")
    assert "should-not-appear" not in serialized
    assert "also-hidden" not in serialized
