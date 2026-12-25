"""Grounded action writer for the Groww weekly review pulse."""

from __future__ import annotations

import re
from typing import Optional, Sequence

from src.privacy import contains_identifier_pattern, contains_redaction_marker
from src.quotes import word_count
from src.records import Action, Cluster, Review
from src.themes import CODEBOOK, THEME_LEXICONS, phrase_in_text

# Audience ownership per codebook theme (Product / Support / Leadership).
OWNER_BY_THEME: dict[str, str] = {
    "Onboarding": "Product",
    "KYC": "Support",
    "Payments": "Product",
    "Statements": "Leadership",
    "Withdrawals": "Support",
}
OWNERS: tuple[str, ...] = ("Product", "Support", "Leadership")

# Sample reviews sent to the LLM are trimmed to keep the prompt small.
_SAMPLE_MAX_WORDS = 60
_INT_PATTERN = re.compile(r"\d+")
# Prompt wording the model sometimes copies into stakeholder action lines.
# Includes citation-style labels such as referencing/echoing/using phrase.
_INSTRUCTION_LEAK_PATTERN = re.compile(
    r"(?:"
    r"repeat\s+(?:the\s+)?phrase|"
    r"using\s+(?:the\s+)?phrase|"
    r"use\s+(?:the\s+)?phrase|"
    r"with\s+(?:the\s+)?phrase|"
    r"quote_shown_in_note|"
    r"sample_reviews|"
    r"action_evidence_count|"
    r"action_evidence_label|"
    r"as instructed|"
    r"writing instructions|"
    r"do not copy|"
    r"trailing label|"
    r"quoted instruction|"
    r"referenc(?:e|es|ed|ing)|"
    r"(?<!\w)echo(?:es|ed|ing)?(?!\w)|"
    r"quot(?:e|es|ed|ing)|"
    r"as quoted|"
    r"from the quote|"
    r"in the quote"
    r")",
    flags=re.IGNORECASE,
)
# Action lines must stay manager sentences; quoted review snippets are citations.
# Double quotes only: apostrophes in words like "don't" are not citations.
_ACTION_QUOTED_SPAN_PATTERN = re.compile(r"""["“”].+?["“”]""")


class ActionsError(ValueError):
    """Raised when action writing cannot complete."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def evidence_from_cluster(cluster: Cluster) -> tuple[int, str]:
    """
    Copy count or low_rating_count from the cluster record (EC-QA-06).

    Prefer low_rating_count when any 1–2 star reviews exist; otherwise count.
    """
    if cluster.low_rating_count > 0:
        return cluster.low_rating_count, "low-rated reviews"
    return cluster.count, "reviews"


def theme_evidence_phrases(
    theme: str,
    reviews: Sequence[Review],
    quote_text: Optional[str] = None,
) -> list[str]:
    """Lexicon phrases that actually appear in this theme's quote or reviews."""
    blobs: list[str] = []
    if quote_text:
        blobs.append(quote_text)
    for review in reviews:
        if review.theme != theme:
            continue
        blobs.append(f"{review.title or ''} {review.text}".strip())
    found: list[str] = []
    for phrase in THEME_LEXICONS.get(theme, ()):
        if any(phrase_in_text(blob, phrase) for blob in blobs):
            found.append(phrase)
    return found


def primary_evidence_phrase(
    theme: str,
    reviews: Sequence[Review],
    quote_text: Optional[str] = None,
) -> Optional[str]:
    """Most common theme phrase in the quote and reviews, longer phrase on a tie."""
    phrases = theme_evidence_phrases(theme, reviews, quote_text)
    if not phrases:
        return None
    blobs: list[str] = []
    if quote_text:
        blobs.append(quote_text)
    for review in reviews:
        if review.theme == theme:
            blobs.append(f"{review.title or ''} {review.text}".strip())

    def score(phrase: str) -> tuple[int, int]:
        hits = sum(1 for blob in blobs if phrase_in_text(blob, phrase))
        return (hits, len(phrase))

    return max(phrases, key=score)


def _evidence_phrase_in_action(text: str, phrase: str) -> bool:
    """Match a review phrase, allowing the theme's singular or plural form."""
    if phrase_in_text(text, phrase):
        return True
    if phrase.endswith("s") and phrase_in_text(text, phrase[:-1]):
        return True
    if not phrase.endswith("s") and phrase_in_text(text, phrase + "s"):
        return True
    return False


def action_cites_theme_evidence(
    text: str,
    theme: str,
    reviews: Sequence[Review],
    quote_text: Optional[str] = None,
) -> bool:
    """True when the action repeats a theme phrase from the quote or reviews."""
    phrases = theme_evidence_phrases(theme, reviews, quote_text)
    if not phrases:
        return theme_pattern(theme).search(text) is not None
    return any(_evidence_phrase_in_action(text, phrase) for phrase in phrases)


def write_action(
    cluster: Cluster,
    *,
    short: bool = False,
    reviews: Optional[Sequence[Review]] = None,
    quote_text: Optional[str] = None,
) -> Action:
    """
    Write one template action naming the theme and a next step.

    The cited number is always copied from the cluster. No theme outside the
    provided cluster is named. When reviews or a quote are given, the action
    also names the theme phrase those reviews actually use.
    """
    owner = OWNER_BY_THEME.get(cluster.theme)
    if owner is None:
        raise ActionsError(f"action_theme_unknown:{cluster.theme}")

    evidence_count, evidence_label = evidence_from_cluster(cluster)
    phrase = (
        primary_evidence_phrase(cluster.theme, reviews or (), quote_text)
        if reviews or quote_text
        else None
    )
    if phrase:
        if short:
            text = (
                f"{owner}: {cluster.theme} ({evidence_count} {evidence_label}) "
                f"– review {phrase}."
            )
        else:
            text = (
                f"{owner}: {cluster.theme} ({evidence_count} {evidence_label}) "
                f"– fix the {phrase} issue cited in these reviews this week."
            )
    elif short:
        text = (
            f"{owner}: review {cluster.theme} using {evidence_count} "
            f"{evidence_label}."
        )
    else:
        text = (
            f"{owner} should investigate {cluster.theme} friction cited in "
            f"{evidence_count} {evidence_label} and set a concrete next fix "
            f"this week."
        )
    return Action(theme=cluster.theme, text=text, evidence_count=evidence_count)


def write_actions(
    pulse_clusters: Sequence[Cluster],
    *,
    short: bool = False,
    reviews: Optional[Sequence[Review]] = None,
    quotes: Optional[dict[str, str]] = None,
) -> list[Action]:
    """Write one action per top theme, in ranker order."""
    if not pulse_clusters:
        raise ActionsError("actions_empty:no_pulse_clusters")
    quote_map = quotes or {}
    return [
        write_action(
            cluster,
            short=short,
            reviews=reviews,
            quote_text=quote_map.get(cluster.theme),
        )
        for cluster in pulse_clusters
    ]


def sample_reviews(
    theme: str,
    reviews: Sequence[Review],
    limit: int,
) -> list[str]:
    """Lowest-rated, most detailed redacted reviews for one theme, trimmed."""
    pool = [review for review in reviews if review.theme == theme]
    pool.sort(key=lambda review: (review.rating, -word_count(review.text), review.id))
    samples: list[str] = []
    for review in pool[:limit]:
        body = f"{review.title}. {review.text}" if review.title else review.text
        words = body.split()
        if len(words) > _SAMPLE_MAX_WORDS:
            body = " ".join(words[:_SAMPLE_MAX_WORDS]) + " ..."
        samples.append(f"(rating {review.rating}) {body}")
    return samples


def theme_pattern(theme: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(theme)}(?!\w)", flags=re.IGNORECASE)


def contains_instruction_leak(text: str) -> bool:
    """True when model-facing prompt wording leaked into stakeholder text."""
    return bool(text) and _INSTRUCTION_LEAK_PATTERN.search(text) is not None


def contains_action_citation_leak(text: str) -> bool:
    """True when an action cites a review snippet instead of stating the next step."""
    if not text:
        return False
    if contains_instruction_leak(text):
        return True
    return _ACTION_QUOTED_SPAN_PATTERN.search(text) is not None


def validate_llm_action(
    text: object,
    cluster: Cluster,
    pulse_themes: Sequence[str],
    *,
    max_words: int,
    reviews: Optional[Sequence[Review]] = None,
    quote_text: Optional[str] = None,
) -> Optional[str]:
    """
    Return a rejection reason, or None when the LLM action is grounded.

    Grounded means: owner first, own theme named, evidence count cited, no
    other number, no theme outside the pulse, within the word budget, and no
    identifier or redaction marker.
    """
    if not isinstance(text, str) or not text.strip():
        return "empty"
    text = text.strip()
    if word_count(text) > max_words:
        return "too_long"
    if not text.startswith(OWNERS):
        return "missing_owner"
    if not theme_pattern(cluster.theme).search(text):
        return "missing_theme"
    for other in CODEBOOK:
        if other not in pulse_themes and theme_pattern(other).search(text):
            return f"theme_outside_pulse:{other}"
    evidence_count, _label = evidence_from_cluster(cluster)
    numbers = {int(token) for token in _INT_PATTERN.findall(text)}
    if evidence_count not in numbers:
        return "missing_count"
    if numbers - {evidence_count, cluster.count}:
        return "ungrounded_number"
    if contains_identifier_pattern(text) or contains_redaction_marker(text):
        return "identifier"
    if contains_action_citation_leak(text):
        return "instruction_leak"
    if reviews is not None or quote_text:
        if not action_cites_theme_evidence(text, cluster.theme, reviews or (), quote_text):
            return "theme_evidence_missing"
    return None
