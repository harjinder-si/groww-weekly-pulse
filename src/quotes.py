"""Verbatim quote selector for the Groww weekly review pulse."""

from __future__ import annotations

import re
from typing import Optional, Sequence

from src.privacy import contains_identifier_pattern, contains_redaction_marker
from src.records import Cluster, Quote, Review
from src.themes import CODEBOOK, LOW_RATING_MAX, lexicon_hits

DEFAULT_MIN_QUOTE_WORDS = 8
DEFAULT_MAX_QUOTE_WORDS = 30
# Sentence quotes closest to this length read best in a one-page note.
_PREFERRED_QUOTE_WORDS = 18

# Tokens that contain at least one alphanumeric (bare punctuation is not a word).
_WORD_PATTERN = re.compile(r"\S*[A-Za-z0-9]\S*")
# Wish-list phrasing ("should provide", "please add") ranks below complaint phrasing.
_REQUEST_PATTERN = re.compile(
    r"\b(?:should (?:provide|add|introduce|give|allow|have|bring)|please (?:add|provide|introduce|bring|give)"
    r"|would be (?:great|nice|good|better)|it would be|i wish|kindly (?:add|provide|introduce)"
    r"|feature request|add (?:an? )?option)\b",
    flags=re.IGNORECASE,
)
# A sentence runs to . ! ? or a newline; a dot between digits (2.5) does not end it.
_SENTENCE_PATTERN = re.compile(r"(?:[^.!?\n]|(?<=\d)\.(?=\d))+[.!?]*")


class QuotesError(ValueError):
    """Raised when quote selection cannot complete safely."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def word_count(text: str) -> int:
    """Count alphanumeric-bearing tokens (note + quote length)."""
    if not text or not text.strip():
        return 0
    return len(_WORD_PATTERN.findall(text))


def _candidate_spans(
    text: str,
    *,
    min_words: int,
    max_words: int,
) -> list[tuple[int, str]]:
    """
    Contiguous word spans of text, shortest first within this string.

    Each span is an exact slice of the original string (EC-QA-01, EC-QA-04).
    """
    if not text or not text.strip():
        return []
    tokens = list(_WORD_PATTERN.finditer(text))
    if len(tokens) < min_words:
        return []

    spans: list[tuple[int, str]] = []
    upper = min(max_words, len(tokens))
    for length in range(min_words, upper + 1):
        for start_idx in range(0, len(tokens) - length + 1):
            start = tokens[start_idx].start()
            end = tokens[start_idx + length - 1].end()
            span = text[start:end]
            spans.append((length, span))
    return spans


def _sentence_bounds(text: str) -> list[tuple[int, int]]:
    """Start/end offsets of each sentence, trimmed of surrounding whitespace."""
    bounds: list[tuple[int, int]] = []
    for match in _SENTENCE_PATTERN.finditer(text):
        segment = match.group(0)
        start = match.start() + (len(segment) - len(segment.lstrip()))
        end = match.end() - (len(segment) - len(segment.rstrip()))
        if start < end and _WORD_PATTERN.search(text[start:end]):
            bounds.append((start, end))
    return bounds


def _sentence_spans(
    text: str,
    *,
    min_words: int,
    max_words: int,
) -> list[tuple[int, int, str]]:
    """
    One sentence or a run of consecutive sentences, as exact slices of text.

    Returns (word_count, sentence_count, span) for spans inside the word window.
    """
    if not text or not text.strip():
        return []
    bounds = _sentence_bounds(text)
    spans: list[tuple[int, int, str]] = []
    for first in range(len(bounds)):
        for last in range(first, len(bounds)):
            span = text[bounds[first][0] : bounds[last][1]]
            words = word_count(span)
            if words > max_words:
                break
            if words >= min_words:
                spans.append((words, last - first + 1, span))
    return spans


# Other brokers named in a quote read as an ad for them in a management note.
_COMPETITOR_PATTERN = re.compile(
    r"\b(?:zerodha|kite|upstox|dhan|angel\s*one|angel\s*broking|paytm\s*money|indmoney|"
    r"5paisa|fyers|sharekhan|icici\s*direct|hdfc\s*sky|kotak\s*neo|motilal|coin\s*dcx|"
    r"wazirx|smallcase|kuvera|et\s*money)\b",
    flags=re.IGNORECASE,
)
# Run-ons, trailing dots, and star-rating chatter read poorly to management.
_RATING_CHATTER = re.compile(r"\b(?:giving|give|gave)\s+\d\s*stars?\b|\b\d\s*stars?\b", re.IGNORECASE)


def _is_messy(span: str) -> bool:
    stripped = span.strip()
    return (
        not stripped[:1].isupper()
        or stripped.count(",") >= 3
        or "..." in stripped
        or "\u2026" in stripped
        or bool(_RATING_CHATTER.search(stripped))
    )


_CONTENT_WORD = re.compile(r"[a-z]{3,}")
_STOPWORDS = frozenset(
    """the and for that this with have has had was were are not but you your our they them their
    its from been very just all any can will would could should app apps groww grow also than then
    there what when which who why how get got even only more most much some such into out over about
    after before again because being both does did doing done each few here once other same own too
    under until while yes now one dont don want need give please""".split()
)


def _content_words(text: str) -> set[str]:
    return {w for w in _CONTENT_WORD.findall(text.lower()) if w not in _STOPWORDS}


def _theme_lift(theme_reviews: Sequence[Review], all_reviews: Sequence[Review]) -> dict[str, float]:
    """How much more often each word appears in this theme's reviews than in the corpus."""

    def doc_share(pool: Sequence[Review]) -> dict[str, float]:
        counts: dict[str, int] = {}
        for review in pool:
            for word in _content_words(f"{review.title or ''} {review.text}"):
                counts[word] = counts.get(word, 0) + 1
        return {word: count / len(pool) for word, count in counts.items()}

    in_theme = doc_share(theme_reviews)
    overall = doc_share(all_reviews)
    return {word: share - overall.get(word, 0.0) for word, share in in_theme.items() if share > overall.get(word, 0.0)}


def _typicality(span: str, lift: dict[str, float], sentences: int) -> float:
    """Higher when each sentence uses the words that set this theme's reviews apart."""
    words = _content_words(span)
    if not words:
        return 0.0
    return round(sum(lift.get(word, 0.0) for word in words) / max(sentences, 1), 3)


def _mentions_other_theme(span: str, theme: str) -> bool:
    return any(lexicon_hits(span, other) > 0 for other in CODEBOOK if other != theme)


def _is_safe_span(span: str) -> bool:
    """Reject spans with redaction markers or leftover identifier patterns."""
    if not span or not span.strip():
        return False
    # Prefer spans that start on a word character (skip leading punctuation slices).
    if not re.match(r"[A-Za-z0-9]", span.lstrip()):
        return False
    if contains_redaction_marker(span):
        return False
    if contains_identifier_pattern(span):
        return False
    return True


def select_quote_for_theme(
    theme: str,
    reviews: Sequence[Review],
    *,
    used_texts: Optional[set[str]] = None,
    min_words: int = DEFAULT_MIN_QUOTE_WORDS,
    max_words: int = DEFAULT_MAX_QUOTE_WORDS,
) -> Quote:
    """
    Pick the most readable safe verbatim span for one theme.

    First pass: whole sentences (or runs of consecutive sentences) of 8–30 words.
    They rank by: names no competitor app, mentions the theme's lexicon, no
    other theme's lexicon, tidy (capitalised, not a comma run-on, no trailing
    dots or star-rating chatter), complaint over wish-list phrasing, a 1–2
    star source, typicality per sentence (uses the words that set this theme's
    reviews apart, i.e. its most common problem), lower source rating, fewer sentences, length closest to ~18 words. Second pass, only when no sentence
    qualifies: contiguous word windows, shortest first. Fails with a named
    reason when neither pass finds a safe span.
    """
    if max_words < min_words:
        raise QuotesError(f"quote_window_invalid:{min_words}_{max_words}")

    theme_reviews = [review for review in reviews if review.theme == theme]
    if not theme_reviews:
        raise QuotesError(f"no_safe_quote:{theme}:no_reviews")

    already_used = used_texts if used_texts is not None else set()
    lift = _theme_lift(theme_reviews, reviews)

    def sentence_pool() -> list[tuple[tuple, str, str]]:
        pool: list[tuple[tuple, str, str]] = []
        for source_order, review in enumerate(theme_reviews):
            for field_order, field in ((0, review.title), (1, review.text)):
                if not field:
                    continue
                for words, sentences, span in _sentence_spans(
                    field, min_words=min_words, max_words=max_words
                ):
                    key = (
                        1 if _COMPETITOR_PATTERN.search(span) else 0,
                        0 if lexicon_hits(span, theme) > 0 else 1,
                        1 if _mentions_other_theme(span, theme) else 0,
                        1 if _is_messy(span) else 0,
                        1 if _REQUEST_PATTERN.search(span) else 0,
                        0 if review.rating <= LOW_RATING_MAX else 1,
                        -_typicality(span, lift, sentences),
                        review.rating,
                        sentences,
                        abs(words - _PREFERRED_QUOTE_WORDS),
                        source_order,
                        field_order,
                        span,
                    )
                    pool.append((key, review.id, span))
        return pool

    def window_pool() -> list[tuple[tuple, str, str]]:
        pool: list[tuple[tuple, str, str]] = []
        for source_order, review in enumerate(theme_reviews):
            for field_order, field in ((0, review.title), (1, review.text)):
                if not field:
                    continue
                for words, span in _candidate_spans(
                    field, min_words=min_words, max_words=max_words
                ):
                    pool.append(((words, source_order, field_order, review.id, span), review.id, span))
        return pool

    by_id = {review.id: review for review in theme_reviews}
    for build in (sentence_pool, window_pool):
        pool = build()
        pool.sort(key=lambda item: item[0])
        for _key, source_id, span in pool:
            if span in already_used or not _is_safe_span(span):
                continue
            # Contiguous slice proof: span must appear in title or text of source.
            source = by_id[source_id]
            if not any(span in value for value in (source.title, source.text) if value):
                continue
            # The published quote itself must name the theme, not only the review.
            if lexicon_hits(span, theme) == 0:
                continue
            return Quote(theme=theme, text=span, source_id=source_id)

    raise QuotesError(f"no_safe_quote:{theme}")


def select_quotes(
    pulse_clusters: Sequence[Cluster],
    reviews: Sequence[Review],
    *,
    min_words: int = DEFAULT_MIN_QUOTE_WORDS,
    max_words: int = DEFAULT_MAX_QUOTE_WORDS,
) -> list[Quote]:
    """
    Select one verbatim quote per top theme, in ranker order.

    Duplicate quote text is skipped for later themes (EC-QA-03).
    """
    quotes: list[Quote] = []
    used: set[str] = set()
    for cluster in pulse_clusters:
        quote = select_quote_for_theme(
            cluster.theme,
            reviews,
            used_texts=used,
            min_words=min_words,
            max_words=max_words,
        )
        quotes.append(quote)
        used.add(quote.text)
    return quotes
