"""Phase 5: quotes, actions, and compose tests (EV-GATE-09 / EV-GATE-11)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from src.actions import write_action, write_actions
from src.compose import (
    ComposeError,
    compose,
    count_note_words,
    format_note,
)
from src.config import load_config, validate_raw_config
from src.ingest import ingest, review_id
from src.note_markdown import plain_text
from src.privacy import REDACTION_MARKER, redact
from src.quotes import QuotesError, select_quote_for_theme, select_quotes, word_count
from src.records import Cluster, Review
from src.themes import classify_and_rank

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DEFAULT_CONFIG = ROOT / "config" / "pipeline.yaml"
RUN_DATE = date(2026, 12, 17)


def _base_raw() -> dict:
    with DEFAULT_CONFIG.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    assert isinstance(raw, dict)
    return raw


def _config_for(export_path: Path, **overrides):
    raw = _base_raw()
    raw["export_path"] = str(export_path)
    raw["allow_short_export"] = True
    raw.update(overrides)
    return validate_raw_config(raw, project_root=ROOT)


def _review(
    text: str,
    *,
    title: str | None = None,
    rating: int = 2,
    review_date: date = date(2026, 12, 1),
    theme: str = "KYC",
) -> Review:
    return Review(
        id=review_id(review_date, rating, text),
        rating=rating,
        text=text,
        date=review_date,
        title=title,
        theme=theme,
    )


def _cluster(
    theme: str,
    *,
    count: int,
    average_rating: float = 2.0,
    low_rating_count: int = 0,
) -> Cluster:
    return Cluster(
        theme=theme,
        count=count,
        average_rating=average_rating,
        low_rating_count=low_rating_count,
    )


# --- Quotes (EC-QA-01..05, EC-PRI-08) ---


def test_chosen_quote_is_exact_substring() -> None:
    text = (
        "KYC verification keeps rejecting my PAN documents after every upload attempt."
    )
    review = _review(text, theme="KYC")
    quote = select_quote_for_theme("KYC", [review])
    assert quote.text in text
    assert quote.source_id == review.id
    assert quote.theme == "KYC"
    assert 8 <= word_count(quote.text) <= 30


def test_complaint_outranks_feature_request() -> None:
    request = _review(
        "Groww should provide a UPI payment option for weekly SIP top ups please.",
        rating=1,
        theme="Payments",
    )
    complaint = _review(
        "UPI payment failed twice and the money was debited from my bank account.",
        rating=2,
        theme="Payments",
    )
    quote = select_quote_for_theme("Payments", [request, complaint])
    assert quote.source_id == complaint.id


def test_single_theme_quote_outranks_mixed_theme_quote() -> None:
    mixed = _review(
        "Money debited from my account and the withdrawal settlement is still pending today.",
        rating=1,
        theme="Payments",
    )
    clean = _review(
        "UPI payment failed again and the refund has not reached my bank yet.",
        rating=2,
        theme="Payments",
    )
    quote = select_quote_for_theme("Payments", [mixed, clean])
    assert quote.source_id == clean.id


def test_quote_shows_the_most_common_problem_in_the_theme() -> None:
    common = [
        _review(f"UPI autopay mandate failed again for my SIP this month, attempt {n}.", theme="Payments")
        for n in ("one", "two", "three")
    ]
    rare = _review(
        "I dislike that UPI payments are restricted to my registered bank only.",
        rating=1,
        theme="Payments",
    )
    other = _review("KYC verification is stuck for weeks with rejected documents again.", theme="KYC")
    quote = select_quote_for_theme("Payments", [rare, *common, other])
    assert "autopay" in quote.text
    assert quote.source_id in {review.id for review in common}


def test_quote_naming_a_competitor_ranks_last() -> None:
    competitor = _review(
        "UPI payment failed again so I moved my money to Zerodha for good.",
        rating=1,
        theme="Payments",
    )
    clean = _review(
        "UPI payment failed again and support never explained why it happened.",
        rating=2,
        theme="Payments",
    )
    quote = select_quote_for_theme("Payments", [competitor, clean])
    assert quote.source_id == clean.id


def test_tidy_sentence_outranks_run_on() -> None:
    messy = _review(
        "giving 1 star, upi payment failed, money gone, no reply, worst ever....",
        rating=1,
        theme="Payments",
    )
    tidy = _review(
        "My UPI payment failed twice and the amount has not come back yet.",
        rating=2,
        theme="Payments",
    )
    quote = select_quote_for_theme("Payments", [messy, tidy])
    assert quote.source_id == tidy.id


def test_skips_too_short_and_too_long_spans() -> None:
    """7-word bodies fail; selected spans stay within 8–30 words (EC-QA-01)."""
    short = "one two three four five six seven"
    long = "KYC " + " ".join(f"w{i}" for i in range(30))
    good = "KYC bravo charlie delta echo foxtrot golf hotel india juliet kilo lima"
    assert word_count(short) == 7
    assert word_count(long) == 31
    assert word_count(good) == 12

    with pytest.raises(QuotesError, match="no_safe_quote:KYC"):
        select_quote_for_theme("KYC", [_review(short, theme="KYC")])

    # A 31-word review yields an 8–30 word contiguous slice, never the full 31.
    long_quote = select_quote_for_theme("KYC", [_review(long, theme="KYC")])
    assert long_quote.text != long
    assert 8 <= word_count(long_quote.text) <= 30
    assert long_quote.text in long

    # Shortest-first: a 12-word review yields an 8–12 word contiguous slice.
    good_quote = select_quote_for_theme("KYC", [_review(good, theme="KYC")])
    assert good_quote.text in good
    assert 8 <= word_count(good_quote.text) <= 12

    exact_eight = "KYC bravo charlie delta echo foxtrot golf hotel"
    assert word_count(exact_eight) == 8
    eight_quote = select_quote_for_theme("KYC", [_review(exact_eight, theme="KYC")])
    assert eight_quote.text == exact_eight


def test_email_shaped_token_span_is_skipped() -> None:
    dirty = (
        "Please fix KYC and email reviewer.leak@example.com if needed right away today."
    )
    clean = (
        "KYC verification keeps rejecting my PAN documents after every upload attempt."
    )
    review = _review(f"{dirty} {clean}", theme="KYC")
    quote = select_quote_for_theme("KYC", [review])
    assert "example.com" not in quote.text
    assert "@" not in quote.text
    assert quote.text in review.text


def test_redaction_marker_span_is_skipped() -> None:
    dirty = (
        f"Please fix KYC. Contact me at {REDACTION_MARKER} if needed soon enough today."
    )
    clean = (
        "Pan verification failed and KYC status shows rejected documents every time."
    )
    review = _review(f"{dirty} {clean}", theme="KYC")
    quote = select_quote_for_theme("KYC", [review])
    assert REDACTION_MARKER not in quote.text
    assert quote.text in clean or quote.text in review.text


def test_theme_with_no_eligible_span_fails() -> None:
    review = _review("too short kyc pan", theme="KYC")  # fewer than 8 words
    with pytest.raises(QuotesError, match="no_safe_quote:KYC"):
        select_quote_for_theme("KYC", [review])


def test_title_span_can_be_the_quote() -> None:
    """Eligible title used when body has no safe span (EC-QA-04)."""
    title = "KYC pan verification failed with rejected documents again today"
    review = _review("bad", title=title, theme="KYC")
    quote = select_quote_for_theme("KYC", [review])
    assert quote.text in title
    assert quote.source_id == review.id


def test_duplicate_quote_text_is_skipped_for_later_theme() -> None:
    shared = (
        "UPI payment failed during this shared money movement and bank credit today."
    )
    assert word_count(shared) == 12
    payments = _review(shared, theme="Payments")
    withdrawals = _review(
        f"{shared} Withdrawal is pending for days and support does not help me now.",
        theme="Withdrawals",
    )
    quotes = select_quotes(
        [_cluster("Payments", count=1), _cluster("Withdrawals", count=1)],
        [payments, withdrawals],
    )
    assert quotes[0].text != quotes[1].text
    assert quotes[0].text in payments.text
    assert quotes[1].text in withdrawals.text


def test_full_corpus_one_quote_per_top_theme() -> None:
    reviews = [
        _review(
            "UPI payment failed twice while buying stocks yesterday evening again.",
            theme="Payments",
        ),
        _review(
            "Sign up and onboarding asks for the same details again and again.",
            theme="Onboarding",
        ),
        _review(
            "Withdrawal is pending for days and support does not help me at all.",
            theme="Withdrawals",
        ),
    ]
    clusters = [
        _cluster("Payments", count=1),
        _cluster("Onboarding", count=1),
        _cluster("Withdrawals", count=1),
    ]
    quotes = select_quotes(clusters, reviews)
    assert len(quotes) == 3
    for quote, cluster, review in zip(quotes, clusters, reviews):
        assert quote.theme == cluster.theme
        assert quote.text in (review.title or "") + review.text
        assert review.theme == quote.theme


# --- Actions (EC-QA-06) ---


def test_quote_must_name_its_theme() -> None:
    review = _review(
        "The charts look messy and the exit price feels off every morning.",
        theme="Payments",
    )
    with pytest.raises(QuotesError, match="no_safe_quote:Payments"):
        select_quote_for_theme("Payments", [review])


def test_action_cites_phrase_from_theme_reviews() -> None:
    cluster = _cluster("Payments", count=3, low_rating_count=2)
    review = _review(
        "UPI payment failed twice while buying stocks yesterday evening again.",
        theme="Payments",
    )
    action = write_action(cluster, reviews=[review], quote_text=review.text)
    assert "upi" in action.text.lower() or "payment" in action.text.lower()
    assert "Payments" in action.text
    assert "2" in action.text


def test_action_number_matches_cluster_and_names_theme() -> None:
    cluster = _cluster("KYC", count=9, low_rating_count=4)
    action = write_action(cluster)
    assert action.theme == "KYC"
    assert action.evidence_count == 4
    assert "KYC" in action.text
    assert "4" in action.text
    assert "Payments" not in action.text


def test_action_uses_count_when_no_low_ratings() -> None:
    cluster = _cluster("Payments", count=7, low_rating_count=0)
    action = write_action(cluster)
    assert action.evidence_count == 7
    assert "7" in action.text
    assert "Payments" in action.text


def test_actions_follow_pulse_order() -> None:
    clusters = [
        _cluster("Payments", count=5, low_rating_count=2),
        _cluster("Onboarding", count=4, low_rating_count=1),
        _cluster("Withdrawals", count=3, low_rating_count=3),
    ]
    actions = write_actions(clusters)
    assert [a.theme for a in actions] == ["Payments", "Onboarding", "Withdrawals"]


# --- Compose (EC-LEN-01..04) ---


def test_compose_shape_three_themes_quotes_actions(tmp_path: Path) -> None:
    reviews = [
        _review(
            "UPI payment failed twice while buying stocks yesterday evening again.",
            theme="Payments",
            review_date=date(2026, 12, 5),
        ),
        _review(
            "Sign up and onboarding asks for the same details again and again.",
            theme="Onboarding",
            review_date=date(2026, 11, 28),
        ),
        _review(
            "Withdrawal is pending for days and support does not help me at all.",
            theme="Withdrawals",
            review_date=date(2026, 12, 8),
        ),
    ]
    clusters = [
        _cluster("Payments", count=1, low_rating_count=0),
        _cluster("Onboarding", count=1, low_rating_count=1),
        _cluster("Withdrawals", count=1, low_rating_count=1),
    ]
    result = compose(
        reviews,
        clusters,
        config=load_config(),
        project_root=tmp_path,
        write_output=True,
        window_start=date(2026, 11, 28),
        window_end=date(2026, 12, 8),
        review_count=3,
    )
    markdown = result.note_markdown
    assert markdown.startswith(
        "# Groww weekly review pulse\n"
        "2026-11-28 to 2026-12-08 · 3 Play Store reviews · 3 matched a theme\n"
    )
    assert "\n## Summary\nBiggest theme this period: Payments.\n" in markdown
    for heading in ("Top themes", "What users said", "Recommended actions"):
        assert f"\n## {heading}\n" in markdown
    assert "\n### Payments\n1 review · avg rating 2.0\n" in markdown
    assert "\n### Onboarding\n1 review · avg rating 2.0 · 1 rated 1-2 stars\n" in markdown
    assert markdown.count('\n- **') == 3
    assert "\n1. " in markdown and "\n2. " in markdown and "\n3. " in markdown

    note = result.note_text
    assert note == plain_text(markdown)
    assert note.startswith("Groww weekly review pulse\n2026-11-28 to 2026-12-08")
    assert "#" not in note and "**" not in note
    assert '\nPayments: "' in note
    assert result.pulse.word_count == count_note_words(note)
    assert result.pulse.word_count <= 250
    assert len(result.pulse.quotes) == 3
    assert len(result.pulse.actions) == 3

    assert result.json_path is not None and result.txt_path is not None
    assert result.md_path is not None
    assert result.md_path.read_text(encoding="utf-8") == markdown
    payload = json.loads(result.json_path.read_text(encoding="utf-8"))
    txt = result.txt_path.read_text(encoding="utf-8")
    assert all("source_id" in q for q in payload["quotes"])
    assert "source_id" not in txt
    for quote in result.pulse.quotes:
        assert quote.text in txt


def test_over_cap_shortens_actions_before_quote_edits() -> None:
    """Action shortening leaves quote strings byte-for-byte unchanged (EC-LEN-01)."""
    reviews = [
        _review(
            "UPI payment failed twice while buying stocks yesterday evening again.",
            theme="Payments",
        ),
        _review(
            "Sign up and onboarding asks for the same details again and again.",
            theme="Onboarding",
        ),
        _review(
            "Withdrawal is pending for days and support does not help me at all.",
            theme="Withdrawals",
        ),
    ]
    clusters = [
        _cluster("Payments", count=1),
        _cluster("Onboarding", count=1),
        _cluster("Withdrawals", count=1),
    ]
    quotes = select_quotes(clusters, reviews)
    long_actions = write_actions(clusters, short=False)
    short_actions = write_actions(clusters, short=True)

    long_note = format_note(
        window_start=date(2026, 11, 1),
        window_end=date(2026, 12, 1),
        review_count=3,
        themes=clusters,
        quotes=quotes,
        actions=long_actions,
    )
    short_note = format_note(
        window_start=date(2026, 11, 1),
        window_end=date(2026, 12, 1),
        review_count=3,
        themes=clusters,
        quotes=quotes,
        actions=short_actions,
    )
    assert count_note_words(short_note) < count_note_words(long_note)
    for quote in quotes:
        assert quote.text in long_note
        assert quote.text in short_note


def test_compose_still_over_budget_stops(tmp_path: Path) -> None:
    """Still over 250 after shorter quotes → named failure (EC-LEN-03)."""
    # Build three themes with only long-ish safe spans and force a tiny max_words.
    reviews = [
        _review(
            "UPI payment failed twice while buying stocks yesterday evening again.",
            theme="Payments",
        ),
        _review(
            "Sign up and onboarding asks for the same details again and again.",
            theme="Onboarding",
        ),
        _review(
            "Withdrawal is pending for days and support does not help me at all.",
            theme="Withdrawals",
        ),
    ]
    clusters = [
        _cluster("Payments", count=1),
        _cluster("Onboarding", count=1),
        _cluster("Withdrawals", count=1),
    ]
    raw = _base_raw()
    raw["export_path"] = str(tmp_path)
    raw["max_words"] = 20
    cfg = validate_raw_config(raw, project_root=ROOT)
    with pytest.raises(ComposeError) as exc_info:
        compose(
            reviews,
            clusters,
            config=cfg,
            project_root=tmp_path,
            write_output=True,
            review_count=3,
        )
    assert "note_over_max_words" in exc_info.value.reason or "no_safe_quote" in (
        exc_info.value.reason
    )
    assert not (tmp_path / "data" / "out" / "pulse.txt").exists()


def test_theme_without_quote_does_not_invent_stand_in(tmp_path: Path) -> None:
    reviews = [
        _review("short kyc", theme="KYC"),
        _review(
            "UPI payment failed twice while buying stocks yesterday evening again.",
            theme="Payments",
        ),
        _review(
            "Withdrawal is pending for days and support does not help me at all.",
            theme="Withdrawals",
        ),
    ]
    clusters = [
        _cluster("KYC", count=1),
        _cluster("Payments", count=1),
        _cluster("Withdrawals", count=1),
    ]
    with pytest.raises(ComposeError, match="no_safe_quote:KYC"):
        compose(
            reviews,
            clusters,
            config=load_config(),
            project_root=tmp_path,
            write_output=False,
        )


def test_fixture_pipeline_writes_pulse_artifacts(tmp_path: Path) -> None:
    """Exit check: fixture note ≤250 words, copied quotes, source_id only in json."""
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export)
    ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    redact(project_root=tmp_path, write_output=True)
    themes = classify_and_rank(config=config, project_root=tmp_path, write_output=True)

    result = compose(
        themes.reviews,
        themes.pulse_clusters,
        config=config,
        project_root=tmp_path,
        write_output=True,
        window_start=themes.window_start or date(2026, 9, 25),
        window_end=themes.window_end or date(2026, 12, 10),
        review_count=themes.input_count,
        metadata=themes.metadata,
    )

    assert result.pulse.word_count <= 250
    assert len(result.pulse.themes) == 3
    assert len(result.pulse.quotes) == 3
    assert len(result.pulse.actions) == 3

    txt = result.txt_path.read_text(encoding="utf-8")
    payload = json.loads(result.json_path.read_text(encoding="utf-8"))
    assert "source_id" not in txt
    assert all(q.get("source_id") for q in payload["quotes"])

    by_id = {review.id: review for review in themes.reviews}
    for quote in result.pulse.quotes:
        source = by_id[quote.source_id]
        assert source.theme == quote.theme
        assert quote.text in (source.title or "") or quote.text in source.text
        assert quote.text in txt
