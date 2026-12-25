"""Note composer for the Groww weekly review pulse."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from src.actions import write_actions
from src.config import PipelineConfig, load_config
from src.llm import CompleteFn
from src.narrative import write_narrative
from src.note_markdown import plain_text
from src.quotes import (
    DEFAULT_MAX_QUOTE_WORDS,
    DEFAULT_MIN_QUOTE_WORDS,
    QuotesError,
    select_quotes,
    word_count,
)
from src.records import Action, Cluster, Pulse, Quote, Review
from src.themes import CODEBOOK, THEMED_FILENAME

PRODUCT_NAME = "Groww"
PULSE_JSON_FILENAME = "pulse.json"
PULSE_TXT_FILENAME = "pulse.txt"
PULSE_MD_FILENAME = "pulse.md"

# Lower max snippet lengths tried after action shortening (EC-LEN-02).
_SHORTER_QUOTE_CAPS: tuple[int, ...] = (20, 16, 12)


class ComposeError(ValueError):
    """Raised when the note cannot be composed within pulse rules."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class ComposeResult:
    """Composed pulse plus the stakeholder-facing note text."""

    pulse: Pulse
    note_text: str
    note_markdown: str = ""
    json_path: Optional[Path] = None
    txt_path: Optional[Path] = None
    md_path: Optional[Path] = None
    actions_status: str = "template"
    summary_source: str = "template"
    insights_source: str = "none"
    llm_notes: list[str] = field(default_factory=list)
    token_usage: dict[str, Optional[int]] = field(
        default_factory=lambda: {
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }
    )


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _out_dir(root: Optional[Path] = None) -> Path:
    return (root or _project_root()) / "data" / "out"


def _processed_dir(root: Optional[Path] = None) -> Path:
    return (root or _project_root()) / "data" / "processed"


def count_note_words(note_text: str) -> int:
    """Word count for the note only (header included; subject/title excluded)."""
    return word_count(note_text)


def _theme_block(cluster: Cluster, insight: Optional[str] = None) -> list[str]:
    noun = "review" if cluster.count == 1 else "reviews"
    stats = f"{cluster.count} {noun} · avg rating {cluster.average_rating:.1f}"
    if cluster.low_rating_count:
        stats += f" · {cluster.low_rating_count} rated 1-2 stars"
    return [f"### {cluster.theme}", stats, *([insight] if insight else [])]


def default_summary(themes: Sequence[Cluster]) -> str:
    """Code-built summary used when no grounded LLM summary is available."""
    return f"Biggest theme this period: {themes[0].theme}." if themes else ""


def format_note_markdown(
    *,
    window_start: date,
    window_end: date,
    review_count: int,
    themes: Sequence[Cluster],
    quotes: Sequence[Quote],
    actions: Sequence[Action],
    matched_count: Optional[int] = None,
    summary: Optional[str] = None,
    insights: Optional[Mapping[str, str]] = None,
) -> str:
    """
    Build the pulse shape (EC-LEN-04) in the Docs connector's Markdown subset.

    Title heading and a subtitle with the date span and counts, then "Summary",
    "Top themes" (one sub-heading per theme with its stats and insight),
    "What users said" (bullets, theme in bold), and "Recommended actions"
    (numbered). The Doc renders these as real headings, bold, and lists.
    """
    subtitle = (
        f"{window_start.isoformat()} to {window_end.isoformat()}"
        f" · {review_count} Play Store reviews"
    )
    if matched_count is not None:
        subtitle += f" · {matched_count} matched a theme"
    insights = insights or {}

    lines: list[str] = [
        f"# {PRODUCT_NAME} weekly review pulse",
        subtitle,
        "",
        "## Summary",
        summary or default_summary(themes),
        "",
        "## Top themes",
    ]
    for cluster in themes:
        lines.extend(_theme_block(cluster, insights.get(cluster.theme)))
    lines += [
        "",
        "## What users said",
        *(f'- **{quote.theme}:** "{quote.text}"' for quote in quotes),
        "",
        "## Recommended actions",
        *(f"{index}. {action.text}" for index, action in enumerate(actions, start=1)),
    ]
    return "\n".join(lines) + "\n"


def format_note(**kwargs: Any) -> str:
    """The note as plain text: exactly what the Doc reads back (pulse.txt).

    Every line counts toward the word cap.
    """
    return plain_text(format_note_markdown(**kwargs))


def _parse_date(value: Any, *, label: str) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        return date.fromisoformat(value.strip()[:10])
    raise ComposeError(f"compose_missing_{label}")


def _actual_date_span(
    reviews: Sequence[Review],
    metadata: dict[str, Any],
) -> tuple[date, date]:
    """Prefer earliest/latest kept, then window bounds, then review dates."""
    earliest = metadata.get("earliest_kept") or metadata.get("window_start")
    latest = metadata.get("latest_kept") or metadata.get("window_end")
    if earliest and latest:
        return _parse_date(earliest, label="window_start"), _parse_date(
            latest, label="window_end"
        )
    if not reviews:
        raise ComposeError("compose_empty:no_reviews")
    dates = [review.date for review in reviews]
    return min(dates), max(dates)


def load_themed_payload(path: Path) -> tuple[list[Review], list[Cluster], dict[str, Any]]:
    """Load Phase 4 themed output: reviews, pulse clusters, metadata."""
    if not path.exists():
        raise ComposeError(f"themed_missing:{path}")
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ComposeError("themed_payload_invalid")

    raw_reviews = payload.get("reviews")
    if not isinstance(raw_reviews, list):
        raise ComposeError("themed_reviews_missing")
    reviews = [Review.from_dict(item) for item in raw_reviews]

    raw_pulse = payload.get("pulse_clusters")
    if not isinstance(raw_pulse, list) or not raw_pulse:
        # Fall back to ranked clusters when pulse_clusters absent.
        raw_pulse = payload.get("clusters")
    if not isinstance(raw_pulse, list) or not raw_pulse:
        raise ComposeError("pulse_clusters_missing")

    pulse_clusters = [Cluster.from_dict(item) for item in raw_pulse]
    metadata = {
        key: value
        for key, value in payload.items()
        if key not in {"reviews", "clusters", "pulse_clusters"}
    }
    return reviews, pulse_clusters, metadata


def write_pulse_artifacts(
    pulse: Pulse,
    note_text: str,
    *,
    note_markdown: str,
    output_dir: Optional[Path] = None,
) -> tuple[Path, Path, Path]:
    """Write pulse.json (with source_id), pulse.txt and pulse.md (without source_id)."""
    if plain_text(note_markdown) != note_text:
        raise ComposeError("pulse_md_does_not_match_txt")
    # Stakeholder note must not include source_id (plan exit check).
    if "source_id" in note_markdown:
        raise ComposeError("pulse_txt_contains_source_id")
    directory = output_dir or _out_dir()
    directory.mkdir(parents=True, exist_ok=True)

    json_path = directory / PULSE_JSON_FILENAME
    with json_path.open("w", encoding="utf-8") as handle:
        json.dump(pulse.to_dict(), handle, indent=2)
        handle.write("\n")

    txt_path = directory / PULSE_TXT_FILENAME
    txt_path.write_text(note_text, encoding="utf-8")
    md_path = directory / PULSE_MD_FILENAME
    md_path.write_text(note_markdown, encoding="utf-8")
    return json_path, txt_path, md_path


def _build_note(
    *,
    window_start: date,
    window_end: date,
    review_count: int,
    matched_count: int,
    pulse_clusters: Sequence[Cluster],
    quotes: Sequence[Quote],
    actions: Sequence[Action],
    summary: Optional[str],
    insights: Mapping[str, str],
) -> tuple[str, str, int]:
    markdown = format_note_markdown(
        window_start=window_start,
        window_end=window_end,
        review_count=review_count,
        themes=pulse_clusters,
        quotes=quotes,
        actions=actions,
        matched_count=matched_count,
        summary=summary,
        insights=insights,
    )
    note = plain_text(markdown)
    for quote in quotes:
        if f'"{quote.text}"' not in note:
            raise ComposeError(f"compose_quote_altered_by_markdown:{quote.theme}")
    return markdown, note, count_note_words(note)


def _prose_variants(
    narrative_summary: Optional[str],
    narrative_insights: dict[str, str],
    narrative_actions: list[Action],
    pulse_clusters: Sequence[Cluster],
    reviews: Sequence[Review],
    quotes: Mapping[str, str],
) -> list[tuple[Optional[str], dict[str, str], list[Action]]]:
    """
    Longest to shortest prose for the length budget, quotes untouched.

    Drop LLM insights, then the LLM summary, then use template actions, then
    short template actions.
    """
    candidates = [
        (narrative_summary, narrative_insights, narrative_actions),
        (narrative_summary, {}, narrative_actions),
        (None, {}, narrative_actions),
        (None, {}, write_actions(pulse_clusters, short=False, reviews=reviews, quotes=dict(quotes))),
        (None, {}, write_actions(pulse_clusters, short=True, reviews=reviews, quotes=dict(quotes))),
    ]
    variants: list[tuple[Optional[str], dict[str, str], list[Action]]] = []
    seen: list[tuple] = []
    for summary, insights, actions in candidates:
        key = (summary, tuple(sorted(insights.items())), tuple(actions))
        if key not in seen:
            seen.append(key)
            variants.append((summary, insights, actions))
    return variants


def compose(
    reviews: Optional[Sequence[Review]] = None,
    pulse_clusters: Optional[Sequence[Cluster]] = None,
    *,
    config: Optional[PipelineConfig] = None,
    input_path: Optional[Path] = None,
    project_root: Optional[Path] = None,
    write_output: bool = True,
    window_start: Optional[date] = None,
    window_end: Optional[date] = None,
    review_count: Optional[int] = None,
    metadata: Optional[dict[str, Any]] = None,
    use_llm: Optional[bool] = None,
    llm_complete: Optional[CompleteFn] = None,
) -> ComposeResult:
    """
    Select quotes, word the prose, and compose the ≤250-word note.

    Summary, theme insights, and actions are LLM-worded when enabled and
    grounded, else code-built. Over budget: shed LLM prose step by step down to
    short template actions (quotes untouched), then reselect quotes at a lower
    max snippet length. Still over budget → stop with a named reason.
    Artifacts are written only when compose finishes successfully.
    """
    cfg = config or load_config()
    root = project_root or _project_root()
    meta = dict(metadata or {})

    if reviews is None or pulse_clusters is None:
        source = Path(input_path) if input_path else _processed_dir(root) / THEMED_FILENAME
        loaded_reviews, loaded_clusters, loaded_meta = load_themed_payload(source)
        if reviews is None:
            reviews = loaded_reviews
        if pulse_clusters is None:
            pulse_clusters = loaded_clusters
        for key, value in loaded_meta.items():
            meta.setdefault(key, value)

    reviews = list(reviews)
    pulse_clusters = list(pulse_clusters)

    if not reviews:
        raise ComposeError("compose_empty:no_reviews")
    if len(pulse_clusters) < cfg.pulse_theme_count and not cfg.allow_short_corpus:
        raise ComposeError(
            f"compose_short_corpus:{len(pulse_clusters)}_themes"
            f"_need_{cfg.pulse_theme_count}"
        )
    if len(pulse_clusters) > cfg.pulse_theme_count:
        pulse_clusters = pulse_clusters[: cfg.pulse_theme_count]

    if window_start is None or window_end is None:
        span_start, span_end = _actual_date_span(reviews, meta)
        window_start = window_start or span_start
        window_end = window_end or span_end
    assert window_start is not None and window_end is not None

    in_window_count = review_count if review_count is not None else len(reviews)
    matched_count = sum(1 for review in reviews if review.theme in CODEBOOK)

    # Expected quote/action counts track pulse themes (full corpus → 3).
    expected = len(pulse_clusters)
    if expected != cfg.quote_count and not cfg.allow_short_corpus:
        raise ComposeError(
            f"compose_theme_count_mismatch:{expected}_vs_quote_count_{cfg.quote_count}"
        )

    max_words = cfg.max_words
    min_quote_words = DEFAULT_MIN_QUOTE_WORDS
    quote_caps = (DEFAULT_MAX_QUOTE_WORDS, *_SHORTER_QUOTE_CAPS)

    llm_cfg = cfg.llm
    if use_llm is not None:
        llm_cfg = replace(llm_cfg, enabled=use_llm)
    # Quotes first, so each LLM insight describes the problem its quote shows.
    try:
        first_quotes = select_quotes(
            pulse_clusters, reviews, min_words=min_quote_words, max_words=quote_caps[0]
        )
    except QuotesError as exc:
        raise ComposeError(exc.reason) from exc

    # One LLM call per compose; length retries reuse its result.
    narrative = write_narrative(
        pulse_clusters,
        reviews,
        review_count=in_window_count,
        matched_count=matched_count,
        window_start=window_start,
        window_end=window_end,
        config=llm_cfg,
        complete=llm_complete,
        quotes={quote.theme: quote.text for quote in first_quotes},
    )
    variants = _prose_variants(
        narrative.summary,
        narrative.insights,
        narrative.actions,
        pulse_clusters,
        reviews,
        {quote.theme: quote.text for quote in first_quotes},
    )

    last_error: Optional[str] = None
    for pass_index, max_quote_words in enumerate(quote_caps):
        try:
            quotes = select_quotes(
                pulse_clusters,
                reviews,
                min_words=min_quote_words,
                max_words=max_quote_words,
            )
        except QuotesError as exc:
            last_error = exc.reason
            # No stand-in quotes; surface the named reason.
            raise ComposeError(exc.reason) from exc

        if len(quotes) != expected:
            raise ComposeError(f"compose_quote_count:{len(quotes)}_need_{expected}")

        # Within each quote cap, shed LLM prose step by step until the note fits.
        for variant_index, (summary, insights, actions) in enumerate(variants):
            if len(actions) != expected:
                raise ComposeError(
                    f"compose_action_count:{len(actions)}_need_{expected}"
                )

            note_markdown, note_text, words = _build_note(
                window_start=window_start,
                window_end=window_end,
                review_count=in_window_count,
                matched_count=matched_count,
                pulse_clusters=pulse_clusters,
                quotes=quotes,
                actions=actions,
                summary=summary,
                insights=insights,
            )

            if words <= max_words:
                pulse = Pulse(
                    window_start=window_start,
                    window_end=window_end,
                    review_count=in_window_count,
                    themes=list(pulse_clusters),
                    quotes=list(quotes),
                    actions=list(actions),
                    word_count=words,
                    summary=summary or default_summary(pulse_clusters),
                    summary_source="llm" if summary else "template",
                    theme_insights=dict(insights),
                )
                notes = list(narrative.notes)
                llm_contributed = bool(
                    narrative.summary
                    or narrative.insights
                    or any(action.source == "llm" for action in narrative.actions)
                )
                if variant_index > 0 and llm_contributed:
                    notes.append("llm_prose_trimmed_for_length")
                llm_used = sum(1 for action in actions if action.source == "llm")
                status = (
                    "llm" if llm_used == len(actions)
                    else "template" if llm_used == 0
                    else "partial"
                )
                result = ComposeResult(
                    pulse=pulse,
                    note_text=note_text,
                    note_markdown=note_markdown,
                    actions_status=status,
                    summary_source="llm" if summary else "template",
                    insights_source="llm" if insights else "none",
                    llm_notes=notes,
                    token_usage=dict(narrative.token_usage),
                )
                if write_output:
                    json_path, txt_path, md_path = write_pulse_artifacts(
                        pulse,
                        note_text,
                        note_markdown=note_markdown,
                        output_dir=_out_dir(root),
                    )
                    result.json_path = json_path
                    result.txt_path = txt_path
                    result.md_path = md_path
                return result

        # Every action variant still over: try a lower quote cap (EC-LEN-02).
        last_error = f"note_over_max_words:{words}_max_{max_words}_quote_cap_{max_quote_words}"
        _ = pass_index  # length-retry index for clarity in debugging

    raise ComposeError(last_error or f"note_over_max_words:max_{max_words}")
