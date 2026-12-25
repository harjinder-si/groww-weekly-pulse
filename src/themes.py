"""Theme classifier and ranker for the Groww weekly review pulse."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Optional, Sequence

from src.config import PipelineConfig, load_config
from src.privacy import REDACTED_FILENAME
from src.records import Cluster, Review

THEMED_FILENAME = "themed_reviews.json"
CLUSTERS_FILENAME = "clusters.json"

# Closed codebook in architecture order. Length equals max_themes (5).
CODEBOOK: tuple[str, ...] = (
    "Onboarding",
    "KYC",
    "Payments",
    "Statements",
    "Withdrawals",
)
UNTHEMED = "unthemed"
LOW_RATING_MAX = 2

# Lexicon phrases a Groww review would use. KYC seeds match the architecture.
THEME_LEXICONS: dict[str, tuple[str, ...]] = {
    "Onboarding": (
        "onboarding",
        "sign up",
        "signup",
        "sign-up",
        "signed up",
        "account opening",
        "open account",
        "opening account",
        "opened account",
        "create account",
        "creating account",
        "account creation",
        "open an account",
        "open a demat",
        "open demat",
        "opening demat",
        "demat account opening",
        "account not opened",
        "account not activated",
        "account activation",
        "signing up",
        "get started",
        "registration",
        "otp step",
        "phone otp",
        "new account",
        "first login",
        "account setup",
        "setup account",
    ),
    "KYC": (
        "kyc",
        "pan",
        "verification",
        "rejected documents",
        "aadhaar",
        "aadhar",
        "pan card",
        "kyc status",
        "ekyc",
        "e-kyc",
        "e kyc",
        "rekyc",
        "re-kyc",
        "re kyc",
        "ckyc",
        "video kyc",
        "kyc pending",
        "kyc failed",
        "kyc rejected",
        "complete kyc",
        "kyc update",
        "document upload",
        "upload documents",
        "documents upload",
        "identity verification",
        "aadhaar card",
        "aadhar card",
        "digilocker",
    ),
    "Payments": (
        "payment",
        "payments",
        "upi",
        "payment gateway",
        "failed payment",
        "payment failed",
        "buying stocks",
        "purchase",
        "add money",
        "adding money",
        "add funds",
        "adding funds",
        "autopay",
        "auto pay",
        "auto-pay",
        "mandate",
        "net banking",
        "netbanking",
        "neft",
        "imps",
        "rtgs",
        "transaction failed",
        "failed transaction",
        "sip failed",
        "sip payment",
        "sip debit",
        "sip not deducted",
        "sip installment",
        "money debited",
        "amount debited",
        "debited twice",
        "double debit",
        "payment pending",
        "refund",
        "bank transfer",
        "debit card",
        "credit card",
    ),
    "Statements": (
        "statement",
        "statements",
        "account statement",
        "trade details",
        "balances",
        "monthly statements",
        "statement pdf",
        "contract note",
        "contract notes",
        "trade history",
        "order history",
        "transaction history",
        "holding statement",
        "holdings statement",
        "capital gains",
        "profit and loss",
        "p&l",
        "pnl",
        "xirr",
        "tax report",
        "ledger",
        "portfolio report",
    ),
    "Withdrawals": (
        "withdrawal",
        "withdrawals",
        "withdraw",
        "withdrawing",
        "money withdrawal",
        "withdraw money",
        "pending for days",
        "sell shares",
        "redeem",
        "redemption",
        "redemptions",
        "payout",
        "payouts",
        "withdrawal pending",
        "withdrawal failed",
        "withdrawal request",
        "not credited",
        "money not received",
        "amount not received",
        "funds not received",
        "credited to bank",
        "transfer to bank",
        "cash out",
        "cashout",
        "settlement",
    ),
}

# Generic phrases that only support a theme already named by a stronger hit.
# Alone they leave the review unthemed, so "purchase", "payout", or "order history"
# cannot pull an off-theme complaint into the cluster.
THEME_WEAK_PHRASES: dict[str, frozenset[str]] = {
    "Onboarding": frozenset(),
    "KYC": frozenset(),
    "Payments": frozenset({"purchase", "refund", "buying stocks"}),
    "Statements": frozenset({"order history", "trade history", "trade details", "balances"}),
    "Withdrawals": frozenset(
        {"payout", "payouts", "settlement", "sell shares", "redeem", "redemption", "redemptions"}
    ),
}


class ThemesError(ValueError):
    """Raised when the theme stage cannot complete."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _processed_dir(root: Optional[Path] = None) -> Path:
    return (root or _project_root()) / "data" / "processed"


def validate_theme_label(label: str) -> str:
    """
    Accept a codebook name or unthemed.

    Refuses a sixth name (including Other). EC-THM-05 / EV-GATE-07.
    """
    if label == UNTHEMED:
        return label
    if label not in CODEBOOK:
        raise ThemesError(f"theme_not_in_codebook:{label}")
    return label


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    """Word-boundary pattern for a lexicon phrase (case-insensitive)."""
    parts = [re.escape(part) for part in phrase.split()]
    body = r"\s+".join(parts)
    return re.compile(rf"(?<!\w){body}(?!\w)", flags=re.IGNORECASE)


# Precompile lexicon patterns once.
_LEXICON_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    theme: tuple(_phrase_pattern(phrase) for phrase in phrases)
    for theme, phrases in THEME_LEXICONS.items()
}


def _classification_text(review: Review) -> str:
    parts: list[str] = []
    if review.title:
        parts.append(review.title)
    if review.text:
        parts.append(review.text)
    return " ".join(parts)


def lexicon_hits(text: str, theme: str) -> int:
    """Count lexicon phrase matches for one theme in text."""
    if theme not in _LEXICON_PATTERNS:
        raise ThemesError(f"theme_not_in_codebook:{theme}")
    if not text:
        return 0
    total = 0
    for pattern in _LEXICON_PATTERNS[theme]:
        total += len(pattern.findall(text))
    return total


def phrase_in_text(text: str, phrase: str) -> bool:
    """True when a lexicon phrase appears as a whole-word match."""
    if not text or not phrase:
        return False
    return _phrase_pattern(phrase).search(text) is not None


def strong_lexicon_hits(text: str, theme: str) -> int:
    """Lexicon hits that are specific enough to assign the theme on their own."""
    if theme not in THEME_LEXICONS:
        raise ThemesError(f"theme_not_in_codebook:{theme}")
    if not text:
        return 0
    weak = THEME_WEAK_PHRASES.get(theme, frozenset())
    total = 0
    for phrase, pattern in zip(THEME_LEXICONS[theme], _LEXICON_PATTERNS[theme]):
        if phrase in weak:
            continue
        total += len(pattern.findall(text))
    return total


def classify_review(review: Review) -> str:
    """
    Assign the theme with the most lexicon hits.

    A theme is eligible only when it has at least one strong phrase. Weak
    phrases add hits for ranking but cannot assign a theme alone. Ties break
    by codebook order. Zero eligible hits stay unthemed.
    """
    text = _classification_text(review)
    best_theme: Optional[str] = None
    best_hits = 0
    for theme in CODEBOOK:
        if strong_lexicon_hits(text, theme) == 0:
            continue
        hits = lexicon_hits(text, theme)
        # Strict > keeps the earlier codebook theme on a tie.
        if hits > best_hits:
            best_hits = hits
            best_theme = theme
    if best_hits == 0 or best_theme is None:
        return UNTHEMED
    return best_theme


def assign_themes(reviews: Sequence[Review]) -> list[Review]:
    """Return reviews with theme set from the lexicon classifier."""
    assigned: list[Review] = []
    for review in reviews:
        theme = validate_theme_label(classify_review(review))
        assigned.append(
            Review(
                id=review.id,
                rating=review.rating,
                text=review.text,
                date=review.date,
                title=review.title,
                theme=theme,
            )
        )
    return assigned


def build_clusters(reviews: Sequence[Review]) -> list[Cluster]:
    """
    Build one cluster per assigned codebook theme that has reviews.

    Unthemed reviews are excluded. Empty themes are not invented.
    """
    by_theme: dict[str, list[Review]] = {theme: [] for theme in CODEBOOK}
    for review in reviews:
        theme = review.theme
        if theme is None or theme == UNTHEMED:
            continue
        validate_theme_label(theme)
        by_theme[theme].append(review)

    clusters: list[Cluster] = []
    for theme in CODEBOOK:
        members = by_theme[theme]
        if not members:
            continue
        count = len(members)
        average = sum(member.rating for member in members) / count
        low_rating_count = sum(
            1 for member in members if member.rating <= LOW_RATING_MAX
        )
        clusters.append(
            Cluster(
                theme=theme,
                count=count,
                average_rating=average,
                low_rating_count=low_rating_count,
            )
        )
    return clusters


def rank_clusters(
    clusters: Sequence[Cluster],
    *,
    pulse_theme_count: int,
) -> tuple[list[Cluster], list[Cluster], bool]:
    """
    Sort by count descending, then lower average rating.

    Returns (all ranked clusters, pulse selection, short_corpus flag).
    Does not pad to pulse_theme_count with empty themes.
    """
    ranked = sorted(
        clusters,
        key=lambda cluster: (-cluster.count, cluster.average_rating, CODEBOOK.index(cluster.theme)),
    )
    short_corpus = len(ranked) < pulse_theme_count
    selected = list(ranked[:pulse_theme_count])
    return ranked, selected, short_corpus


def themed_review_to_dict(review: Review) -> dict[str, Any]:
    """Serialize a themed review including the theme label."""
    theme = review.theme if review.theme is not None else UNTHEMED
    validate_theme_label(theme)
    return {
        "id": review.id,
        "rating": review.rating,
        "title": review.title,
        "text": review.text,
        "date": review.date.isoformat(),
        "theme": theme,
    }


@dataclass
class ThemesResult:
    """Themed reviews, ranked clusters, and short-corpus flag."""

    reviews: list[Review]
    clusters: list[Cluster]
    pulse_clusters: list[Cluster]
    short_corpus: bool = False
    input_count: int = 0
    themed_count: int = 0
    unthemed_count: int = 0
    input_path: Optional[Path] = None
    output_path: Optional[Path] = None
    clusters_path: Optional[Path] = None
    window_start: Optional[date] = None
    window_end: Optional[date] = None
    window_weeks: Optional[int] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "window_start": self.window_start.isoformat() if self.window_start else None,
            "window_end": self.window_end.isoformat() if self.window_end else None,
            "window_weeks": self.window_weeks,
            "input_count": self.input_count,
            "themed_count": self.themed_count,
            "unthemed_count": self.unthemed_count,
            "short_corpus": self.short_corpus,
            "input_path": str(self.input_path) if self.input_path else None,
            "clusters": [cluster.to_dict() for cluster in self.clusters],
            "pulse_clusters": [cluster.to_dict() for cluster in self.pulse_clusters],
            "reviews": [themed_review_to_dict(review) for review in self.reviews],
        }
        for key, value in self.metadata.items():
            if key not in payload:
                payload[key] = value
        return payload


def _parse_optional_date(value: Any) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise ThemesError(f"redacted_payload_invalid_date:{value!r}")


def load_redacted_reviews(path: Path) -> tuple[list[Review], dict[str, Any]]:
    """Load Phase 3 redacted output. Returns reviews and leftover metadata."""
    if not path.exists():
        raise ThemesError(f"redacted_missing:{path}")
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ThemesError("redacted_payload_invalid")
    raw_reviews = payload.get("reviews")
    if not isinstance(raw_reviews, list):
        raise ThemesError("redacted_reviews_missing")

    reviews = [Review.from_dict(item) for item in raw_reviews]
    metadata = {
        key: value
        for key, value in payload.items()
        if key
        not in {
            "reviews",
            "dropped_empty",
            "input_count",
            "input_path",
            "clusters",
            "pulse_clusters",
            "themed_count",
            "unthemed_count",
            "short_corpus",
        }
    }
    return reviews, metadata


def write_themed(
    result: ThemesResult,
    *,
    output_dir: Optional[Path] = None,
) -> tuple[Path, Path]:
    """Write themed reviews and a clusters companion file under processed/."""
    directory = output_dir or _processed_dir()
    directory.mkdir(parents=True, exist_ok=True)

    themed_path = directory / THEMED_FILENAME
    with themed_path.open("w", encoding="utf-8") as handle:
        json.dump(result.to_dict(), handle, indent=2)
        handle.write("\n")
    result.output_path = themed_path

    clusters_payload = {
        "short_corpus": result.short_corpus,
        "clusters": [cluster.to_dict() for cluster in result.clusters],
        "pulse_clusters": [cluster.to_dict() for cluster in result.pulse_clusters],
    }
    clusters_path = directory / CLUSTERS_FILENAME
    with clusters_path.open("w", encoding="utf-8") as handle:
        json.dump(clusters_payload, handle, indent=2)
        handle.write("\n")
    result.clusters_path = clusters_path
    return themed_path, clusters_path


def classify_and_rank(
    reviews: Optional[Sequence[Review]] = None,
    *,
    config: Optional[PipelineConfig] = None,
    input_path: Optional[Path] = None,
    project_root: Optional[Path] = None,
    write_output: bool = True,
) -> ThemesResult:
    """
    Classify redacted reviews, build clusters, rank for the pulse.

    Reads Phase 3 redacted output by default. Unthemed reviews stay in the
    processed set and stay out of ranking. Fewer than pulse_theme_count
    populated themes sets short_corpus and does not invent empty themes.
    """
    cfg = config or load_config()
    if len(CODEBOOK) != cfg.max_themes:
        raise ThemesError(
            f"codebook_length_mismatch:{len(CODEBOOK)}_vs_max_themes_{cfg.max_themes}"
        )

    root = project_root or _project_root()
    processed = _processed_dir(root)

    metadata: dict[str, Any] = {}
    source_path: Optional[Path] = None
    if reviews is None:
        source_path = Path(input_path) if input_path else processed / REDACTED_FILENAME
        reviews, metadata = load_redacted_reviews(source_path)
    else:
        reviews = list(reviews)

    assigned = assign_themes(reviews)
    clusters = build_clusters(assigned)
    ranked, pulse_clusters, short_corpus = rank_clusters(
        clusters,
        pulse_theme_count=cfg.pulse_theme_count,
    )

    themed_count = sum(1 for review in assigned if review.theme != UNTHEMED)
    unthemed_count = len(assigned) - themed_count

    window_start = _parse_optional_date(metadata.get("window_start"))
    window_end = _parse_optional_date(metadata.get("window_end"))
    window_weeks = metadata.get("window_weeks")
    if window_weeks is not None and not isinstance(window_weeks, int):
        raise ThemesError("redacted_payload_invalid_window_weeks")

    passthrough = {
        key: value
        for key, value in metadata.items()
        if key
        not in {
            "window_start",
            "window_end",
            "window_weeks",
            "reviews",
        }
    }

    result = ThemesResult(
        reviews=assigned,
        clusters=ranked,
        pulse_clusters=pulse_clusters,
        short_corpus=short_corpus,
        input_count=len(assigned),
        themed_count=themed_count,
        unthemed_count=unthemed_count,
        input_path=source_path,
        window_start=window_start,
        window_end=window_end,
        window_weeks=window_weeks,
        metadata=passthrough,
    )

    if write_output:
        write_themed(result, output_dir=processed)

    return result


# Alias matching the architecture stage name.
themes = classify_and_rank
