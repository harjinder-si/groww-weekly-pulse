"""Validation gate for the Groww weekly review pulse (architecture stage 11)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from src.actions import (
    action_cites_theme_evidence,
    contains_action_citation_leak,
    contains_instruction_leak,
    evidence_from_cluster,
    theme_pattern,
)
from src.compose import count_note_words
from src.config import PipelineConfig, load_config
from src.privacy import contains_identifier_pattern
from src.records import Cluster, Pulse, Review
from src.themes import CODEBOOK, UNTHEMED, build_clusters, lexicon_hits, rank_clusters


class ValidateError(ValueError):
    """Raised when the gate cannot run (e.g. missing inputs)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class GateResult:
    """Outcome of the validation gate."""

    passed: bool
    failed_rules: list[str] = field(default_factory=list)
    short_corpus: bool = False
    ranked_clusters: list[Cluster] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "failed_rules": list(self.failed_rules),
            "short_corpus": self.short_corpus,
            "ranked_clusters": [cluster.to_dict() for cluster in self.ranked_clusters],
        }


def _quote_in_theme_reviews(quote_text: str, theme: str, reviews: Sequence[Review]) -> bool:
    """True when quote_text is an exact contiguous substring of a matching-theme review."""
    for review in reviews:
        if review.theme != theme:
            continue
        if quote_text and (quote_text in (review.title or "") or quote_text in review.text):
            return True
    return False


def _cluster_by_theme(clusters: Sequence[Cluster]) -> dict[str, Cluster]:
    return {cluster.theme: cluster for cluster in clusters}


def _action_count_matches(action_count: int, cluster: Cluster) -> bool:
    """Cited count must equal the cluster evidence stat (count or low_rating_count)."""
    expected, _label = evidence_from_cluster(cluster)
    if action_count == expected:
        return True
    # Also accept the other cluster stat when both are present (tightened actions).
    return action_count in {cluster.count, cluster.low_rating_count}


def validate(
    note_text: str,
    pulse: Pulse,
    reviews: Sequence[Review],
    *,
    config: Optional[PipelineConfig] = None,
    delivery_payload: Optional[Mapping[str, Any]] = None,
) -> GateResult:
    """
    Pass only when every pulse rule holds.

    Receives the composed note, the pulse record, and the redacted source reviews.
    Does not write artifacts or call Docs/Gmail.
    """
    cfg = config or load_config()
    failed: list[str] = []
    review_list = list(reviews)

    # --- Empty input (EC-GATE-01) ---
    if not review_list or pulse.review_count == 0:
        failed.append("empty_input:zero_in_window_reviews")
        return GateResult(passed=False, failed_rules=failed)

    # --- Themes clustered: distinct assigned themes ≤ max_themes ---
    assigned = {
        review.theme
        for review in review_list
        if review.theme and review.theme != UNTHEMED
    }
    if len(assigned) > cfg.max_themes:
        failed.append(
            f"themes_clustered:distinct_{len(assigned)}_gt_{cfg.max_themes}"
        )
    for theme in sorted(assigned):
        if theme not in CODEBOOK:
            failed.append(f"themes_clustered:unknown_theme:{theme}")

    # Rebuild ranker order from the redacted, themed reviews.
    codebook_reviews = [
        review
        for review in review_list
        if review.theme in CODEBOOK
    ]
    clusters = build_clusters(codebook_reviews) if codebook_reviews else []
    ranked, expected_pulse, short_corpus = rank_clusters(
        clusters,
        pulse_theme_count=cfg.pulse_theme_count,
    )
    expected_names = [cluster.theme for cluster in expected_pulse]
    pulse_names = [cluster.theme for cluster in pulse.themes]

    # --- Pulse themes: exactly 3 in ranker order (unless short-corpus allowed) ---
    if short_corpus and not cfg.allow_short_corpus:
        reported = ",".join(expected_names) if expected_names else "none"
        failed.append(
            f"pulse_themes:short_corpus:{reported}"
            f"_need_{cfg.pulse_theme_count}"
        )
    elif short_corpus and cfg.allow_short_corpus:
        # Theme-count rule waived; order must still match the ranker prefix.
        if pulse_names != expected_names:
            failed.append(
                f"pulse_themes:order_mismatch:"
                f"got_{','.join(pulse_names) or 'none'}"
                f"_expected_{','.join(expected_names) or 'none'}"
            )
    else:
        if len(pulse.themes) != cfg.pulse_theme_count:
            failed.append(
                f"pulse_themes:count_{len(pulse.themes)}"
                f"_need_{cfg.pulse_theme_count}"
            )
        if pulse_names != expected_names:
            failed.append(
                f"pulse_themes:order_mismatch:"
                f"got_{','.join(pulse_names) or 'none'}"
                f"_expected_{','.join(expected_names) or 'none'}"
            )
        for name in pulse_names:
            if name not in {cluster.theme for cluster in ranked}:
                failed.append(f"pulse_themes:not_in_clusters:{name}")

    top_theme_set = set(pulse_names)

    # --- Quotes: exactly quote_count, each an exact substring (EC-QA-08) ---
    if len(pulse.quotes) != cfg.quote_count:
        failed.append(
            f"quotes:count_{len(pulse.quotes)}_need_{cfg.quote_count}"
        )
    for quote in pulse.quotes:
        if quote.theme not in top_theme_set:
            failed.append(f"quotes:theme_outside_pulse:{quote.theme}")
            continue
        # Prefer source_id when present; containment is still the proof.
        source = next(
            (review for review in review_list if review.id == quote.source_id),
            None,
        )
        if source is not None:
            if source.theme != quote.theme:
                failed.append(f"quotes:source_theme_mismatch:{quote.theme}")
            elif quote.text not in (source.title or "") and quote.text not in source.text:
                failed.append(f"quotes:not_substring:{quote.theme}")
        elif not _quote_in_theme_reviews(quote.text, quote.theme, review_list):
            failed.append(f"quotes:not_substring:{quote.theme}")
        if f'"{quote.text}"' not in note_text:
            failed.append(f"quotes:not_in_note:{quote.theme}")
        if lexicon_hits(quote.text, quote.theme) == 0:
            failed.append(f"quotes:theme_phrase_missing:{quote.theme}")

    # --- Actions: exactly action_count, theme named, count matches cluster ---
    if len(pulse.actions) != cfg.action_count:
        failed.append(
            f"actions:count_{len(pulse.actions)}_need_{cfg.action_count}"
        )
    pulse_cluster_map = _cluster_by_theme(pulse.themes)
    for action in pulse.actions:
        if action.theme not in top_theme_set:
            failed.append(f"actions:theme_outside_pulse:{action.theme}")
            continue
        cluster = pulse_cluster_map.get(action.theme)
        if cluster is None:
            failed.append(f"actions:missing_cluster:{action.theme}")
            continue
        if not theme_pattern(action.theme).search(action.text):
            failed.append(f"actions:missing_theme_name:{action.theme}")
        for other in CODEBOOK:
            if other not in top_theme_set and theme_pattern(other).search(action.text):
                failed.append(f"actions:theme_outside_pulse:{other}")
        if not _action_count_matches(action.evidence_count, cluster):
            expected, _ = evidence_from_cluster(cluster)
            failed.append(
                f"actions:count_mismatch:{action.theme}"
                f"_got_{action.evidence_count}_expected_{expected}"
            )
        elif str(action.evidence_count) not in action.text:
            failed.append(f"actions:count_not_in_text:{action.theme}")
        quote_text = next((quote.text for quote in pulse.quotes if quote.theme == action.theme), None)
        if not action_cites_theme_evidence(action.text, action.theme, review_list, quote_text):
            failed.append(f"actions:theme_evidence_missing:{action.theme}")
        if contains_action_citation_leak(action.text):
            failed.append(f"actions:instruction_leak:{action.theme}")
    if pulse.summary and contains_instruction_leak(pulse.summary):
        failed.append("summary:instruction_leak")
    for theme, insight in (pulse.theme_insights or {}).items():
        if contains_instruction_leak(insight):
            failed.append(f"insight:instruction_leak:{theme}")

    # --- Length ≤ max_words ---
    words = count_note_words(note_text)
    if words > cfg.max_words:
        failed.append(f"length:words_{words}_gt_{cfg.max_words}")

    # --- Privacy: no Phase 3 identifier patterns in the note ---
    if contains_identifier_pattern(note_text):
        failed.append("privacy:identifier_pattern_in_note")

    # --- Delivery scope: local payload has no send flag ---
    payload: Mapping[str, Any]
    if delivery_payload is not None:
        payload = delivery_payload
    else:
        payload = pulse.to_dict()
    if payload.get("send") is True or payload.get("send_email") is True:
        failed.append("delivery_scope:send_flag_present")

    # Deduplicate while preserving order.
    seen: set[str] = set()
    unique_failed: list[str] = []
    for rule in failed:
        if rule not in seen:
            seen.add(rule)
            unique_failed.append(rule)

    return GateResult(
        passed=not unique_failed,
        failed_rules=unique_failed,
        short_corpus=short_corpus,
        ranked_clusters=ranked,
    )
