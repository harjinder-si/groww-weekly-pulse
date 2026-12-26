"""Phase 1: config loader exit checks."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.config import ConfigError, load_config, validate_raw_config

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "pipeline.yaml"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _base_raw() -> dict:
    with DEFAULT_CONFIG.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    assert isinstance(raw, dict)
    return raw


def test_default_config_loads() -> None:
    config = load_config()
    assert config.package_id == "com.nextbillion.groww"
    assert config.window_weeks == 12
    assert config.max_themes == 5
    assert config.pulse_theme_count == 3
    assert config.quote_count == 3
    assert config.action_count == 3
    assert config.max_words == 250
    assert config.export_path == (ROOT / "data" / "inbox").resolve()
    assert config.locale == "en_IN"
    assert config.country == "in"
    assert config.fetch_count == 20000
    assert config.play_lang == "en"
    assert config.default_run_mode == "local"
    assert "{week}" in config.doc_title_template
    assert "{week}" in config.email_subject_template
    assert config.columns["rating"] == "Score"
    assert config.columns["text"] == "Review Text"
    assert config.columns["date"] == "Review Date"
    assert "Reviewer Name" in config.identity_columns


def test_unknown_default_run_mode_fails() -> None:
    raw = _base_raw()
    raw["default_run_mode"] = "schedule"
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=ROOT)
    assert exc_info.value.reason.startswith("default_run_mode_unknown:")


def test_omitted_run_mode_defaults_to_local() -> None:
    raw = _base_raw()
    raw.pop("default_run_mode", None)
    config = validate_raw_config(raw, project_root=ROOT)
    assert config.default_run_mode == "local"


def test_template_missing_week_placeholder_fails() -> None:
    raw = _base_raw()
    raw["doc_title_template"] = "Groww weekly pulse"
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=ROOT)
    assert exc_info.value.reason == "doc_title_template_missing_week_placeholder"


def test_fetch_count_out_of_range_fails() -> None:
    raw = _base_raw()
    raw["fetch_count"] = 0
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=ROOT)
    assert exc_info.value.reason.startswith("fetch_count_out_of_range:")


@pytest.mark.parametrize("weeks", [7, 13, 0, 24])
def test_out_of_range_window_weeks_fails_with_named_reason(weeks: int) -> None:
    raw = _base_raw()
    raw["window_weeks"] = weeks
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=ROOT)
    assert exc_info.value.reason.startswith("window_weeks_out_of_range:")
    assert str(weeks) in exc_info.value.reason


@pytest.mark.parametrize("weeks", [8, 12])
def test_boundary_window_weeks_load(weeks: int) -> None:
    raw = _base_raw()
    raw["window_weeks"] = weeks
    config = validate_raw_config(raw, project_root=ROOT)
    assert config.window_weeks == weeks


def test_omitted_window_weeks_defaults_to_twelve() -> None:
    raw = _base_raw()
    del raw["window_weeks"]
    config = validate_raw_config(raw, project_root=ROOT)
    assert config.window_weeks == 12


@pytest.mark.parametrize("themes", [4, 6])
def test_max_themes_other_than_five_fails(themes: int) -> None:
    raw = _base_raw()
    raw["max_themes"] = themes
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=ROOT)
    assert "max_themes_must_be_5" in exc_info.value.reason


def test_missing_column_map_fails() -> None:
    raw = _base_raw()
    del raw["columns"]
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=ROOT)
    assert exc_info.value.reason == "column_map_missing"


def test_missing_required_column_field_fails() -> None:
    raw = _base_raw()
    del raw["columns"]["date"]
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=ROOT)
    assert exc_info.value.reason == "column_map_missing_field:date"


def test_committed_config_keeps_recipient_out_of_git() -> None:
    assert _base_raw()["recipient"] == ""


def test_blank_recipient_reads_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = _base_raw()
    monkeypatch.setenv("PULSE_RECIPIENT", "ops@groww-team.in")
    assert validate_raw_config(raw, project_root=tmp_path).recipient == "ops@groww-team.in"


def test_blank_recipient_reads_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = _base_raw()
    monkeypatch.delenv("PULSE_RECIPIENT", raising=False)
    (tmp_path / ".env").write_text('PULSE_RECIPIENT="desk@groww-team.in"\n', encoding="utf-8")
    assert validate_raw_config(raw, project_root=tmp_path).recipient == "desk@groww-team.in"


def test_yaml_recipient_wins_over_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = _base_raw()
    raw["recipient"] = "yaml@groww-team.in"
    monkeypatch.setenv("PULSE_RECIPIENT", "env@groww-team.in")
    assert validate_raw_config(raw, project_root=tmp_path).recipient == "yaml@groww-team.in"


def test_missing_recipient_everywhere_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = _base_raw()
    monkeypatch.delenv("PULSE_RECIPIENT", raising=False)
    with pytest.raises(ConfigError) as exc_info:
        validate_raw_config(raw, project_root=tmp_path)
    assert exc_info.value.reason == "recipient_missing_or_invalid"


def test_production_export_path_is_not_fixtures() -> None:
    config = load_config()
    export = config.export_path.resolve()
    fixtures = FIXTURES.resolve()
    assert export != fixtures
    assert not str(export).startswith(str(fixtures))
    assert export == (ROOT / "data" / "inbox").resolve()


def test_fixture_file_is_labeled_and_separate_from_inbox() -> None:
    fixture_csv = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    label = FIXTURES / "FIXTURE_DATA"
    assert fixture_csv.is_file()
    assert label.is_file()
    assert "fixture" in fixture_csv.name.lower()
    assert "FIXTURE DATA" in label.read_text(encoding="utf-8")
    inbox = (ROOT / "data" / "inbox").resolve()
    assert fixture_csv.resolve().parent != inbox
