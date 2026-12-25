"""LLM-worded summary, theme insights, and actions, each checked against the data."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Mapping, Optional, Sequence

from src.actions import (
    OWNER_BY_THEME,
    contains_instruction_leak,
    evidence_from_cluster,
    sample_reviews,
    theme_pattern,
    validate_llm_action,
    write_actions,
)
from src.config import LlmConfig
from src.llm import CompleteFn, LlmError, Message, TokenUsage, empty_token_usage, make_completer
from src.privacy import contains_identifier_pattern, contains_redaction_marker
from src.quotes import word_count
from src.records import Action, Cluster, Review
from src.themes import CODEBOOK

_JSON_OBJECT_PATTERN = re.compile(r"\{.*\}", re.DOTALL)
_NUMBER_PATTERN = re.compile(r"\d+(?:\.\d+)?")
_DIGIT_PATTERN = re.compile(r"\d")
# There is no prior-week data, so trend claims are unsupported; hype erodes trust.
_TREND_OR_HYPE_PATTERN = re.compile(
    r"(?<!\w)(?:surg\w*|spik\w*|skyrocket\w*|soar\w*|plummet\w*|alarming|"
    r"critical|massive|catastroph\w*|churn\w*|increas\w*|decreas\w*|"
    r"ris(?:e|es|ing)|declin\w*|last week|previous week|"
    r"week[- ]over[- ]week|month[- ]over[- ]month)(?!\w)",
    flags=re.IGNORECASE,
)


class NarrativeError(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class NarrativeResult:
    """
    Model-worded pieces that passed their checks.

    summary is None and insights are empty when the model was not used or a
    piece failed; actions always has one entry per theme (LLM or template).
    """

    summary: Optional[str]
    insights: dict[str, str]
    actions: list[Action]
    notes: list[str] = field(default_factory=list)
    token_usage: TokenUsage = field(default_factory=empty_token_usage)


def _format_rating(value: float) -> str:
    return f"{value:.1f}"


def allowed_numbers(
    pulse_clusters: Sequence[Cluster], review_count: int, matched_count: int
) -> set[str]:
    """Number strings the summary may cite: the counts and ratings in the note."""
    allowed = {str(review_count), str(matched_count)}
    for cluster in pulse_clusters:
        allowed.update(
            {
                str(cluster.count),
                str(cluster.low_rating_count),
                _format_rating(cluster.average_rating),
            }
        )
    return allowed


def _common_reason(text: object, pulse_themes: Sequence[str], max_words: int) -> Optional[str]:
    if not isinstance(text, str) or not text.strip():
        return "empty"
    if word_count(text) > max_words:
        return "too_long"
    for other in CODEBOOK:
        if other not in pulse_themes and theme_pattern(other).search(text):
            return f"theme_outside_pulse:{other}"
    if _TREND_OR_HYPE_PATTERN.search(text):
        return "trend_or_hype"
    if contains_identifier_pattern(text) or contains_redaction_marker(text):
        return "identifier"
    if contains_instruction_leak(str(text)):
        return "instruction_leak"
    return None


def validate_summary(
    text: object,
    pulse_themes: Sequence[str],
    allowed: set[str],
    *,
    max_words: int,
) -> Optional[str]:
    """Summary may cite only counts and ratings that appear in the note."""
    reason = _common_reason(text, pulse_themes, max_words)
    if reason:
        return reason
    if set(_NUMBER_PATTERN.findall(str(text))) - allowed:
        return "ungrounded_number"
    return None


def validate_insight(
    text: object,
    pulse_themes: Sequence[str],
    *,
    max_words: int,
) -> Optional[str]:
    """Theme insights carry no numbers; the stats sit beside them on the line."""
    reason = _common_reason(text, pulse_themes, max_words)
    if reason:
        return reason
    if _DIGIT_PATTERN.search(str(text)):
        return "contains_number"
    return None


def build_prompt(
    pulse_clusters: Sequence[Cluster],
    reviews: Sequence[Review],
    *,
    review_count: int,
    matched_count: int,
    window_start: date,
    window_end: date,
    config: LlmConfig,
    quotes: Optional[Mapping[str, str]] = None,
) -> list[Message]:
    """Prompt with only the top clusters' stats, the chosen quotes, and a few redacted samples."""
    quotes = quotes or {}
    themes_payload = []
    for rank, cluster in enumerate(pulse_clusters, start=1):
        evidence_count, evidence_label = evidence_from_cluster(cluster)
        themes_payload.append(
            {
                "rank": rank,
                "theme": cluster.theme,
                "quote_shown_in_note": quotes.get(cluster.theme),
                "review_count": cluster.count,
                "avg_rating": _format_rating(cluster.average_rating),
                "rated_1_2_stars": cluster.low_rating_count,
                "suggested_owner": OWNER_BY_THEME.get(cluster.theme, "Product"),
                "action_evidence_count": evidence_count,
                "action_evidence_label": evidence_label,
                "sample_reviews": sample_reviews(
                    cluster.theme, reviews, config.sample_reviews_per_theme
                ),
            }
        )
    rules = {
        "general": [
            "Readers are Groww management. Be clear, specific, and calm.",
            "Use only the facts in this payload. There is no data on earlier "
            "periods, so make no trend or comparison claims.",
            "No hype words (critical, alarming, massive, surge, spike).",
            "Name only the themes listed here, spelled exactly as given.",
            "Never use these words, even as ordinary words: "
            + ", ".join(t for t in CODEBOOK if t not in {c.theme for c in pulse_clusters})
            + ".",
            "Never include a person, email, phone, handle, or id.",
        ],
        "summary": [
            f"1-2 sentences, aim for {config.max_summary_words * 2 // 3} words, "
            f"never more than {config.max_summary_words}.",
            "Do not restate review_count or matched_count; the note already shows "
            "them on the line above.",
            "Say what matters most this period and why, grounded in the themes.",
            "Any number must be copied exactly from review_count, matched_count, "
            "a theme's review_count, avg_rating, or rated_1_2_stars.",
        ],
        "theme_insights": [
            "One per theme, same order as given.",
            f"Aim for {config.max_insight_words * 2 // 3} words, never more than "
            f"{config.max_insight_words}. No digits or numbers at all, not even "
            "ones in the quote (write 'a day' or 'weeks', not '24 hours').",
            "State the specific recurring problem users describe in sample_reviews.",
            "When quote_shown_in_note is given, the insight must describe the same "
            "problem that quote shows; it is printed right next to it.",
        ],
        "actions": [
            "One per theme, same order as given.",
            "Start with the owner: Product, Support, or Leadership.",
            "Name the theme and cite action_evidence_count as digits with "
            "action_evidence_label, e.g. '(14 low-rated reviews)'. No other numbers: "
            "no targets, SLAs, day counts, deadlines, or percentages.",
            "Name the specific problem and one concrete next step a manager can "
            "assign this week.",
            "Keep each action on the same problem as quote_shown_in_note and "
            "sample_reviews for that theme. Weave natural wording from those reviews "
            "into the sentence itself. Do not quote the reviews, and do not say "
            "referencing, echoing, using phrase, quoting, or Repeat phrase. "
            "Do not copy these instructions, and do not add a trailing label, "
            "citation, or quoted instruction.",
            f"Aim for {config.max_action_words * 2 // 3} words, never more than "
            f"{config.max_action_words}.",
        ],
        "output": 'Return only JSON: {"summary": "...", "theme_insights": '
        '[{"theme": "...", "text": "..."}], "actions": [{"theme": "...", "text": "..."}]}',
    }
    payload = {
        "product": "Groww (stocks, mutual funds, IPO app)",
        "period": f"{window_start.isoformat()} to {window_end.isoformat()}",
        "review_count": review_count,
        "matched_count": matched_count,
        "themes": themes_payload,
        "rules": rules,
    }
    return [
        {
            "role": "system",
            "content": (
                "You write the prose for a weekly app-review pulse email to Groww "
                "management. You only word facts you are given. Return JSON only."
            ),
        },
        {"role": "user", "content": json.dumps(payload, indent=2)},
    ]


def _parse_payload(content: str) -> dict:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        match = _JSON_OBJECT_PATTERN.search(content)
        if not match:
            raise NarrativeError("llm_unparseable")
        try:
            payload = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise NarrativeError("llm_unparseable") from exc
    if not isinstance(payload, dict):
        raise NarrativeError("llm_unparseable")
    return payload


def _items_by_theme(payload: dict, key: str) -> dict[str, dict]:
    items = payload.get(key)
    if not isinstance(items, list):
        return {}
    return {
        str(item.get("theme", "")).strip(): item
        for item in items
        if isinstance(item, dict)
    }


def write_narrative(
    pulse_clusters: Sequence[Cluster],
    reviews: Sequence[Review],
    *,
    review_count: int,
    matched_count: int,
    window_start: date,
    window_end: date,
    config: LlmConfig,
    complete: Optional[CompleteFn] = None,
    quotes: Optional[Mapping[str, str]] = None,
) -> NarrativeResult:
    """
    One LLM call for the summary, theme insights, and actions.

    Every piece is checked on its own; a failing piece is dropped (summary,
    insight) or replaced by its template (action), and the reason recorded.
    """
    templates = write_actions(pulse_clusters, reviews=reviews, quotes=dict(quotes or {}))
    if not config.enabled:
        return NarrativeResult(None, {}, templates, ["llm_disabled"])

    completer: Optional[CompleteFn] = complete
    try:
        completer = complete or make_completer(config)
        content = completer(
            build_prompt(
                pulse_clusters,
                reviews,
                review_count=review_count,
                matched_count=matched_count,
                window_start=window_start,
                window_end=window_end,
                config=config,
                quotes=quotes,
            )
        )
        payload = _parse_payload(content)
    except (LlmError, NarrativeError) as exc:
        usage = getattr(completer, "last_usage", None) if completer is not None else None
        return NarrativeResult(
            None,
            {},
            templates,
            [exc.reason],
            token_usage=dict(usage) if isinstance(usage, dict) else empty_token_usage(),
        )
    usage = getattr(completer, "last_usage", None)
    token_usage = dict(usage) if isinstance(usage, dict) else empty_token_usage()

    pulse_themes = [cluster.theme for cluster in pulse_clusters]
    notes: list[str] = []

    summary_text = payload.get("summary")
    reason = validate_summary(
        summary_text,
        pulse_themes,
        allowed_numbers(pulse_clusters, review_count, matched_count),
        max_words=config.max_summary_words,
    )
    summary = str(summary_text).strip() if reason is None else None
    if reason:
        notes.append(f"summary:{reason}")

    insights: dict[str, str] = {}
    insight_items = _items_by_theme(payload, "theme_insights")
    for theme in pulse_themes:
        item = insight_items.get(theme)
        text = item.get("text") if item else None
        reason = (
            "missing_from_response"
            if item is None
            else validate_insight(text, pulse_themes, max_words=config.max_insight_words)
        )
        if reason is None:
            insights[theme] = str(text).strip()
        else:
            notes.append(f"insight:{theme}:{reason}")

    actions: list[Action] = []
    action_items = _items_by_theme(payload, "actions")
    for cluster, template in zip(pulse_clusters, templates):
        item = action_items.get(cluster.theme)
        text = item.get("text") if item else None
        reason = (
            "missing_from_response"
            if item is None
            else validate_llm_action(
                text,
                cluster,
                pulse_themes,
                max_words=config.max_action_words,
                reviews=reviews,
                quote_text=(quotes or {}).get(cluster.theme),
            )
        )
        if reason is None:
            actions.append(
                Action(
                    theme=cluster.theme,
                    text=str(text).strip(),
                    evidence_count=template.evidence_count,
                    source="llm",
                )
            )
        else:
            notes.append(f"action:{cluster.theme}:{reason}")
            actions.append(template)

    return NarrativeResult(summary, insights, actions, notes, token_usage=token_usage)
