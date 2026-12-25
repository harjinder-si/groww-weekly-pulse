"""Public review fetch stage for the Groww weekly review pulse."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from google_play_scraper import Sort, reviews as play_reviews

from src.config import PipelineConfig, load_config

EXPORT_FILENAME = "groww_reviews.csv"


class FetchError(ValueError):
    """Raised when public review fetch cannot complete."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class FetchResult:
    """Local export written from a public review pull."""

    export_path: Path
    package_id: str
    review_count: int
    locale: str
    country: str


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _resolve_export_file(config: PipelineConfig) -> Path:
    path = Path(config.export_path)
    if path.suffix.lower() == ".csv":
        return path
    if path.suffix.lower() == ".json":
        # Fetch always writes CSV matching the configured column map.
        return path.with_suffix(".csv")
    return path / EXPORT_FILENAME


def _review_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _normalize_row(
    raw: dict[str, Any],
    columns: dict[str, str],
) -> Optional[dict[str, str]]:
    """Map a public-store review dict into configured export columns."""
    score = raw.get("score")
    content = raw.get("content")
    review_date = _review_date(raw.get("at"))
    title = raw.get("title")

    if score is None or content is None or review_date is None:
        return None
    text = str(content).strip()
    if not text:
        return None

    row: dict[str, str] = {
        columns["rating"]: str(int(score)),
        columns["text"]: text,
        columns["date"]: review_date.isoformat(),
    }
    title_column = columns.get("title")
    if title_column:
        title_text = str(title).strip() if title else ""
        row[title_column] = title_text
    return row


PAGE_SIZE = 200


def _default_pull(
    package_id: str,
    *,
    lang: str,
    country: str,
    count: int,
    since: Optional[date] = None,
) -> list[dict[str, Any]]:
    """Page newest-first until `count` reviews or the oldest pulled predates `since`."""
    collected: list[dict[str, Any]] = []
    token = None
    while len(collected) < count:
        try:
            batch, token = play_reviews(
                package_id,
                lang=lang,
                country=country,
                sort=Sort.NEWEST,
                count=min(PAGE_SIZE, count - len(collected)),
                continuation_token=token,
            )
        except Exception as exc:  # noqa: BLE001 — surface as named fetch failure
            raise FetchError(f"fetch_failed:{type(exc).__name__}:{exc}") from exc
        if not isinstance(batch, list):
            raise FetchError("fetch_failed:invalid_response")
        page = [item for item in batch if isinstance(item, dict)]
        if not page:
            break
        collected.extend(page)
        if since is not None:
            oldest = _review_date(page[-1].get("at"))
            if oldest is not None and oldest < since:
                break
        if token is None or getattr(token, "token", None) is None:
            break
    # A continuation token replays its original page size, so trim the overshoot.
    return collected[:count]


def write_export_csv(
    rows: Sequence[dict[str, str]],
    path: Path,
    columns: dict[str, str],
) -> Path:
    """Write fetch output as CSV using configured header names only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [columns[key] for key in ("rating", "title", "text", "date") if key in columns]
    # Ensure required fields are always present even if title is omitted.
    for required in ("rating", "text", "date"):
        name = columns[required]
        if name not in fieldnames:
            fieldnames.append(name)

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def fetch_reviews(
    config: Optional[PipelineConfig] = None,
    *,
    project_root: Optional[Path] = None,
    pull: Optional[Callable[..., list[dict[str, Any]]]] = None,
    write_output: bool = True,
    run_date: Optional[date] = None,
) -> FetchResult:
    """
    Pull public Groww reviews (no store login) and write a local CSV export.

    The default pull pages back until the configured window (ending on
    `run_date`) is covered or `fetch_count` is reached. `pull` is injectable
    for offline tests and receives only package, lang, country, and count.
    """
    _ = project_root or _project_root()
    cfg = config or load_config()
    columns = dict(cfg.columns)

    pull_kwargs: dict[str, Any] = {
        "lang": cfg.play_lang,
        "country": cfg.country,
        "count": cfg.fetch_count,
    }
    if pull is None:
        pull_fn: Callable[..., list[dict[str, Any]]] = _default_pull
        pull_kwargs["since"] = (run_date or date.today()) - timedelta(weeks=cfg.window_weeks)
    else:
        pull_fn = pull

    try:
        raw_reviews = pull_fn(cfg.package_id, **pull_kwargs)
    except FetchError:
        raise
    except Exception as exc:  # noqa: BLE001 — normalize to named fetch failure
        raise FetchError(f"fetch_failed:{type(exc).__name__}:{exc}") from exc
    if not raw_reviews:
        raise FetchError("fetch_empty:no_reviews_returned")

    rows: list[dict[str, str]] = []
    for item in raw_reviews:
        normalized = _normalize_row(item, columns)
        if normalized is not None:
            rows.append(normalized)

    if not rows:
        raise FetchError("fetch_empty:no_usable_reviews")

    export_path = _resolve_export_file(cfg)
    if write_output:
        write_export_csv(rows, export_path, columns)

    return FetchResult(
        export_path=export_path,
        package_id=cfg.package_id,
        review_count=len(rows),
        locale=cfg.locale,
        country=cfg.country,
    )
