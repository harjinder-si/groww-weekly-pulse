"""Phase 4: theme classifier and ranker tests (EV-GATE-07, EV-GATE-08 partial)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from src.config import load_config, validate_raw_config
from src.ingest import ingest, review_id
from src.privacy import redact
from src.records import Review
from src.themes import (
    CODEBOOK,
    THEMED_FILENAME,
    UNTHEMED,
    ThemesError,
    assign_themes,
    build_clusters,
    classify_and_rank,
    classify_review,
    rank_clusters,
    validate_theme_label,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DEFAULT_CONFIG = ROOT / "config" / "pipeline.yaml"
RUN_DATE = date(2026, 12, 17)


def _base_raw() -> dict:
    with DEFAULT_CONFIG.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    assert isinstance(raw, dict)
    return raw


def _config_for(export_path: Path, *, allow_short_export: bool = True):
    raw = _base_raw()
    raw["export_path"] = str(export_path)
    raw["allow_short_export"] = allow_short_export
    return validate_raw_config(raw, project_root=ROOT)


def _review(
    text: str,
    *,
    title: str | None = None,
    rating: int = 2,
    review_date: date = date(2026, 12, 1),
    theme: str | None = None,
) -> Review:
    return Review(
        id=review_id(review_date, rating, text),
        rating=rating,
        text=text,
        date=review_date,
        title=title,
        theme=theme,
    )


# --- Classification (EC-THM-01, EC-THM-02, EC-THM-05, EC-THM-07) ---


def test_kyc_only_phrases_assign_kyc() -> None:
    """A review with only KYC phrases is KYC (plan + EC-THM-07)."""
    for phrase in ("kyc", "pan", "verification", "rejected documents"):
        review = _review(
            f"Please help with {phrase} before I can trade stocks again today."
        )
        assert classify_review(review) == "KYC", phrase


def test_weak_phrase_alone_stays_unthemed() -> None:
    """Generic words such as purchase or payout do not assign a theme alone."""
    assert classify_review(_review("The purchase price on this bond looks wrong today.")) == UNTHEMED
    assert classify_review(_review("The monthly payout figure is not showing correctly.")) == UNTHEMED
    assert classify_review(_review("Order history is confusing after the OFS bid closed.")) == UNTHEMED


def test_zero_hits_is_unthemed_and_absent_from_clusters() -> None:
    """No lexicon hits → unthemed; stays out of ranking (EC-THM-01)."""
    review = _review(
        "The app looks nice and the charts are colorful every single morning."
    )
    assert classify_review(review) == UNTHEMED

    assigned = assign_themes([review])
    assert assigned[0].theme == UNTHEMED
    clusters = build_clusters(assigned)
    assert clusters == []
    assert all(cluster.count == 0 or cluster.theme != UNTHEMED for cluster in clusters)


def test_tie_follows_codebook_order() -> None:
    """Equal KYC and Payments hits assign KYC (EC-THM-02)."""
    # One KYC hit ("kyc") and one Payments hit ("upi") → KYC wins by order.
    review = _review(
        "After kyc I still cannot complete the upi transfer for my order."
    )
    assert classify_review(review) == "KYC"


def test_codebook_refuses_sixth_name() -> None:
    """Six distinct labels cannot appear; codebook refuses Other (EC-THM-05)."""
    assert len(CODEBOOK) == 5
    with pytest.raises(ThemesError, match="theme_not_in_codebook"):
        validate_theme_label("Other")
    with pytest.raises(ThemesError, match="theme_not_in_codebook"):
        validate_theme_label("Support")
    for name in CODEBOOK:
        assert validate_theme_label(name) == name
    assert validate_theme_label(UNTHEMED) == UNTHEMED


# --- Ranking (EC-THM-03, EC-THM-04, EC-THM-08) ---


def test_equal_counts_rank_lower_average_first() -> None:
    """Equal counts: lower average rating ranks first (EC-THM-03)."""
    reviews = [
        _review("kyc pan verification failed again this week please fix.", rating=1),
        _review("kyc pan card upload fails every single time today.", rating=3),
        _review("upi payment failed twice while buying stocks yesterday.", rating=4),
        _review("payments and upi worked fine for my last purchase.", rating=4),
    ]
    assigned = assign_themes(reviews)
    clusters = build_clusters(assigned)
    ranked, pulse, short = rank_clusters(clusters, pulse_theme_count=3)
    assert short is True  # only two themes
    assert [c.theme for c in ranked] == ["KYC", "Payments"]
    kyc = next(c for c in ranked if c.theme == "KYC")
    payments = next(c for c in ranked if c.theme == "Payments")
    assert kyc.count == payments.count == 2
    assert kyc.average_rating < payments.average_rating


def test_short_corpus_flag_does_not_pad() -> None:
    """One or two populated themes set short-corpus and do not pad (EC-THM-04)."""
    reviews = [
        _review("kyc verification keeps rejecting my pan documents after upload."),
        _review("pan verification failed and kyc status shows rejected documents."),
    ]
    result = classify_and_rank(reviews, config=load_config(), write_output=False)
    assert result.short_corpus is True
    assert len(result.clusters) == 1
    assert len(result.pulse_clusters) == 1
    assert result.clusters[0].theme == "KYC"
    assert result.unthemed_count == 0


def test_cluster_stats_match_hand_count() -> None:
    """count, average_rating, low_rating_count match reviews (EC-THM-08)."""
    reviews = [
        _review("kyc pan verification failed again this morning please help.", rating=1),
        _review("kyc status shows rejected documents after my pan upload.", rating=2),
        _review("another kyc pan verification issue after the weekend update.", rating=4),
    ]
    assigned = assign_themes(reviews)
    clusters = build_clusters(assigned)
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster.theme == "KYC"
    assert cluster.count == 3
    assert cluster.average_rating == pytest.approx((1 + 2 + 4) / 3)
    assert cluster.low_rating_count == 2  # ratings 1 and 2 only


# --- Integration / exit checks ---


def test_fixture_run_distinct_themes_at_most_five(tmp_path: Path) -> None:
    """Distinct assigned themes on a fixture run are ≤ 5."""
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export, allow_short_export=False)
    ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    redact(project_root=tmp_path, write_output=True)
    result = classify_and_rank(config=config, project_root=tmp_path, write_output=True)

    assigned = {
        review.theme
        for review in result.reviews
        if review.theme and review.theme != UNTHEMED
    }
    assert len(assigned) <= 5
    assert assigned.issubset(set(CODEBOOK))
    assert result.output_path is not None
    assert result.output_path.name == THEMED_FILENAME
    assert result.output_path.exists()


def test_cluster_counts_equal_tagged_reviews() -> None:
    """Cluster counts equal the number of reviews tagged with that theme."""
    reviews = [
        _review("onboarding asks for the same details again and again today."),
        _review("sign up and onboarding crash right after the phone otp step."),
        _review("kyc pan verification failed with rejected documents status."),
        _review("upi payment failed twice while buying stocks yesterday night."),
        _review("the charts look fine and the colors are bright every morning."),
    ]
    result = classify_and_rank(reviews, config=load_config(), write_output=False)

    for cluster in result.clusters:
        tagged = [r for r in result.reviews if r.theme == cluster.theme]
        assert cluster.count == len(tagged)

    unthemed = [r for r in result.reviews if r.theme == UNTHEMED]
    assert len(unthemed) == 1
    assert sum(c.count for c in result.clusters) == result.themed_count
    assert result.themed_count + result.unthemed_count == result.input_count


def test_writes_themed_and_clusters_files(tmp_path: Path) -> None:
    reviews = [
        _review("kyc pan verification keeps failing after document upload today."),
        _review("withdrawal is pending for days and support does not help me."),
        _review("upi payment failed twice while buying stocks yesterday evening."),
    ]
    config = load_config()
    result = classify_and_rank(
        reviews,
        config=config,
        project_root=tmp_path,
        write_output=True,
    )
    themed_path = tmp_path / "data" / "processed" / THEMED_FILENAME
    clusters_path = tmp_path / "data" / "processed" / "clusters.json"
    assert themed_path.exists()
    assert clusters_path.exists()
    assert result.short_corpus is False

    payload = json.loads(themed_path.read_text(encoding="utf-8"))
    assert "reviews" in payload
    assert "clusters" in payload
    assert all("theme" in item for item in payload["reviews"])
    assert {item["theme"] for item in payload["reviews"]}.issubset(
        set(CODEBOOK) | {UNTHEMED}
    )

    clusters_payload = json.loads(clusters_path.read_text(encoding="utf-8"))
    assert clusters_payload["short_corpus"] is False
    assert len(clusters_payload["pulse_clusters"]) == 3


def test_three_themes_not_short_corpus() -> None:
    reviews = [
        _review("onboarding asks for the same details again and again please."),
        _review("kyc pan verification failed with rejected documents again."),
        _review("upi payment failed twice while buying stocks yesterday night."),
    ]
    result = classify_and_rank(reviews, config=load_config(), write_output=False)
    assert result.short_corpus is False
    assert len(result.pulse_clusters) == 3
    assert [c.theme for c in result.pulse_clusters] == [
        "Onboarding",
        "KYC",
        "Payments",
    ]
