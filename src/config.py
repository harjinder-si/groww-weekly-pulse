"""Load and validate pipeline.yaml for the Groww weekly review pulse."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

REQUIRED_COLUMN_FIELDS = ("rating", "text", "date")
OPTIONAL_COLUMN_FIELDS = ("title",)
ALLOWED_COLUMN_FIELDS = REQUIRED_COLUMN_FIELDS + OPTIONAL_COLUMN_FIELDS

MIN_WINDOW_WEEKS = 8
MAX_WINDOW_WEEKS = 12
REQUIRED_MAX_THEMES = 5

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "pipeline.yaml"

# Used when pipeline.yaml leaves `recipient` blank, so the mailbox stays out of git.
RECIPIENT_ENV = "PULSE_RECIPIENT"


class ConfigError(ValueError):
    """Raised when pipeline config is missing or out of bounds."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


DEFAULT_LOCALE = "en_IN"
DEFAULT_COUNTRY = "in"
DEFAULT_FETCH_COUNT = 200
MIN_FETCH_COUNT = 1
MAX_FETCH_COUNT = 20000

ALLOWED_RUN_MODES = frozenset({"local", "deliver"})
DEFAULT_RUN_MODE = "local"
DEFAULT_DOC_TITLE_TEMPLATE = "Groww weekly pulse — {week}"
DEFAULT_EMAIL_SUBJECT_TEMPLATE = "Groww weekly pulse — {week}"


ALLOWED_REASONING_EFFORTS = frozenset({"low", "medium", "high"})


@dataclass(frozen=True)
class LlmConfig:
    """
    Optional LLM wording for the summary, theme insights, and actions.

    Quotes, counts, theme names, and ranking never come from the model.
    """

    enabled: bool = False
    base_url: str = "https://api.groq.com/openai/v1"
    model: str = "openai/gpt-oss-120b"
    api_key_env: str = "GROQ_API_KEY"
    reasoning_effort: Optional[str] = "low"
    sample_reviews_per_theme: int = 5
    max_summary_words: int = 45
    max_insight_words: int = 15
    max_action_words: int = 30
    timeout_seconds: int = 60


@dataclass(frozen=True)
class PipelineConfig:
    package_id: str
    window_weeks: int
    max_themes: int
    pulse_theme_count: int
    quote_count: int
    action_count: int
    max_words: int
    recipient: str
    export_path: Path
    columns: Mapping[str, str]
    identity_columns: tuple[str, ...]
    locale: str = DEFAULT_LOCALE
    country: str = DEFAULT_COUNTRY
    fetch_count: int = DEFAULT_FETCH_COUNT
    allow_short_export: bool = False
    allow_short_corpus: bool = False
    default_run_mode: str = DEFAULT_RUN_MODE
    doc_title_template: str = DEFAULT_DOC_TITLE_TEMPLATE
    email_subject_template: str = DEFAULT_EMAIL_SUBJECT_TEMPLATE
    llm: LlmConfig = LlmConfig()

    @property
    def column_map(self) -> Mapping[str, str]:
        """Logical field → export column name."""
        return self.columns

    @property
    def play_lang(self) -> str:
        """Language code for the public Play client (e.g. en_IN → en)."""
        if "_" in self.locale:
            return self.locale.split("_", 1)[0].lower()
        return self.locale.lower()


def _require_mapping(raw: Any, label: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError(f"{label}_missing_or_invalid")
    return raw


def _require_str(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key}_missing_or_invalid")
    return value.strip()


def _dotenv_value(name: str, path: Path) -> str:
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip().removeprefix("export ").strip() == name:
            return value.strip().strip("'\"")
    return ""


def _resolve_recipient(raw: Mapping[str, Any], root: Path) -> str:
    """Yaml value wins; a blank yaml value falls back to PULSE_RECIPIENT (env, then .env)."""
    value = raw.get("recipient")
    if value is not None and not isinstance(value, str):
        raise ConfigError("recipient_missing_or_invalid")
    if value and value.strip():
        return value.strip()
    fallback = os.environ.get(RECIPIENT_ENV, "").strip() or _dotenv_value(RECIPIENT_ENV, root / ".env")
    if not fallback:
        raise ConfigError("recipient_missing_or_invalid")
    return fallback


def _require_int(raw: Mapping[str, Any], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{key}_missing_or_invalid")
    return value


def _parse_columns(raw: Mapping[str, Any]) -> dict[str, str]:
    columns_raw = raw.get("columns")
    if columns_raw is None:
        raise ConfigError("column_map_missing")
    if not isinstance(columns_raw, dict) or not columns_raw:
        raise ConfigError("column_map_missing")

    columns: dict[str, str] = {}
    for logical, export_name in columns_raw.items():
        if logical not in ALLOWED_COLUMN_FIELDS:
            raise ConfigError(f"column_map_unknown_field:{logical}")
        if not isinstance(export_name, str) or not export_name.strip():
            raise ConfigError(f"column_map_invalid:{logical}")
        columns[logical] = export_name.strip()

    for required in REQUIRED_COLUMN_FIELDS:
        if required not in columns:
            raise ConfigError(f"column_map_missing_field:{required}")

    return columns


def _parse_identity_columns(raw: Mapping[str, Any]) -> tuple[str, ...]:
    value = raw.get("identity_columns", [])
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError("identity_columns_invalid")
    names: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError("identity_columns_invalid")
        names.append(item.strip())
    return tuple(names)


def _parse_bool(raw: Mapping[str, Any], key: str, default: bool = False) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{key}_missing_or_invalid")
    return value


def _parse_run_mode(raw: Mapping[str, Any]) -> str:
    if "default_run_mode" not in raw or raw.get("default_run_mode") is None:
        return DEFAULT_RUN_MODE
    value = raw.get("default_run_mode")
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("default_run_mode_missing_or_invalid")
    mode = value.strip().lower()
    if mode not in ALLOWED_RUN_MODES:
        raise ConfigError(f"default_run_mode_unknown:{mode}")
    return mode


def _parse_template(raw: Mapping[str, Any], key: str, default: str) -> str:
    if key not in raw or raw.get(key) is None:
        return default
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key}_missing_or_invalid")
    template = value.strip()
    if "{week}" not in template:
        raise ConfigError(f"{key}_missing_week_placeholder")
    return template


def _bounded_int(
    raw: Mapping[str, Any], key: str, default: int, low: int, high: int, label: str
) -> int:
    if key not in raw or raw.get(key) is None:
        return default
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{label}.{key}_missing_or_invalid")
    if value < low or value > high:
        raise ConfigError(f"{label}.{key}_out_of_range:{value}_allowed_{low}_to_{high}")
    return value


def _parse_llm(raw: Mapping[str, Any]) -> LlmConfig:
    section = raw.get("llm")
    if section is None:
        return LlmConfig()
    if not isinstance(section, dict):
        raise ConfigError("llm_invalid")
    defaults = LlmConfig()
    label = "llm"

    def _str(key: str, default: str) -> str:
        value = section.get(key, default)
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{label}.{key}_missing_or_invalid")
        return value.strip()

    effort = section.get("reasoning_effort", defaults.reasoning_effort)
    if effort is not None:
        if not isinstance(effort, str) or effort.strip().lower() not in ALLOWED_REASONING_EFFORTS:
            raise ConfigError(f"{label}.reasoning_effort_unknown:{effort}")
        effort = effort.strip().lower()

    return LlmConfig(
        enabled=_parse_bool(section, "enabled", defaults.enabled),
        base_url=_str("base_url", defaults.base_url),
        model=_str("model", defaults.model),
        api_key_env=_str("api_key_env", defaults.api_key_env),
        reasoning_effort=effort,
        sample_reviews_per_theme=_bounded_int(
            section, "sample_reviews_per_theme", defaults.sample_reviews_per_theme, 1, 10, label
        ),
        max_summary_words=_bounded_int(
            section, "max_summary_words", defaults.max_summary_words, 15, 80, label
        ),
        max_insight_words=_bounded_int(
            section, "max_insight_words", defaults.max_insight_words, 5, 30, label
        ),
        max_action_words=_bounded_int(
            section, "max_action_words", defaults.max_action_words, 10, 60, label
        ),
        timeout_seconds=_bounded_int(
            section, "timeout_seconds", defaults.timeout_seconds, 5, 120, label
        ),
    )


def validate_raw_config(raw: Mapping[str, Any], *, project_root: Optional[Path] = None) -> PipelineConfig:
    """Validate a raw config mapping and return a PipelineConfig."""
    root = project_root or DEFAULT_CONFIG_PATH.parent.parent

    # EC-WIN-02 / EV-GATE-01: omitted window_weeks defaults to 12.
    if "window_weeks" not in raw or raw.get("window_weeks") is None:
        window_weeks = MAX_WINDOW_WEEKS
    else:
        window_weeks = _require_int(raw, "window_weeks")
    if window_weeks < MIN_WINDOW_WEEKS or window_weeks > MAX_WINDOW_WEEKS:
        raise ConfigError(
            f"window_weeks_out_of_range:{window_weeks}"
            f"_allowed_{MIN_WINDOW_WEEKS}_to_{MAX_WINDOW_WEEKS}"
        )

    max_themes = _require_int(raw, "max_themes")
    if max_themes != REQUIRED_MAX_THEMES:
        raise ConfigError(f"max_themes_must_be_{REQUIRED_MAX_THEMES}:got_{max_themes}")

    export_raw = _require_str(raw, "export_path")
    export_path = Path(export_raw)
    if not export_path.is_absolute():
        export_path = (root / export_path).resolve()

    locale = raw.get("locale", DEFAULT_LOCALE)
    if not isinstance(locale, str) or not locale.strip():
        raise ConfigError("locale_missing_or_invalid")
    country = raw.get("country", DEFAULT_COUNTRY)
    if not isinstance(country, str) or not country.strip():
        raise ConfigError("country_missing_or_invalid")

    if "fetch_count" not in raw or raw.get("fetch_count") is None:
        fetch_count = DEFAULT_FETCH_COUNT
    else:
        fetch_count = _require_int(raw, "fetch_count")
    if fetch_count < MIN_FETCH_COUNT or fetch_count > MAX_FETCH_COUNT:
        raise ConfigError(
            f"fetch_count_out_of_range:{fetch_count}"
            f"_allowed_{MIN_FETCH_COUNT}_to_{MAX_FETCH_COUNT}"
        )

    return PipelineConfig(
        package_id=_require_str(raw, "package_id"),
        window_weeks=window_weeks,
        max_themes=max_themes,
        pulse_theme_count=_require_int(raw, "pulse_theme_count"),
        quote_count=_require_int(raw, "quote_count"),
        action_count=_require_int(raw, "action_count"),
        max_words=_require_int(raw, "max_words"),
        recipient=_resolve_recipient(raw, root),
        export_path=export_path,
        columns=_parse_columns(raw),
        identity_columns=_parse_identity_columns(raw),
        locale=locale.strip(),
        country=country.strip().lower(),
        fetch_count=fetch_count,
        allow_short_export=_parse_bool(raw, "allow_short_export", False),
        allow_short_corpus=_parse_bool(raw, "allow_short_corpus", False),
        default_run_mode=_parse_run_mode(raw),
        doc_title_template=_parse_template(
            raw, "doc_title_template", DEFAULT_DOC_TITLE_TEMPLATE
        ),
        email_subject_template=_parse_template(
            raw, "email_subject_template", DEFAULT_EMAIL_SUBJECT_TEMPLATE
        ),
        llm=_parse_llm(raw),
    )


def load_config(path: Optional[Path] = None) -> PipelineConfig:
    """Load pipeline.yaml and reject invalid window, theme cap, or column map."""
    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not config_path.is_file():
        raise ConfigError(f"config_file_missing:{config_path}")

    with config_path.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)

    mapping = _require_mapping(raw, "config")
    project_root = config_path.resolve().parent.parent
    return validate_raw_config(mapping, project_root=project_root)
