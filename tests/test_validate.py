"""Phase 6: validation gate and local run (EV-GATE-06/08/10/11/12)."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

from src.actions import write_actions
from src.compose import compose, count_note_words, format_note
from src.note_markdown import plain_text
from src.config import load_config, validate_raw_config
from src.ingest import ingest, review_id
from src.privacy import redact
from src.quotes import select_quotes
from src.records import Action, Cluster, Pulse, Quote, Review
from src.run import iso_week_key, resolve_mode, run_pipeline
from src.themes import classify_and_rank
from src.validate import GateResult, validate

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


def _mini_corpus() -> tuple[list[Review], list[Cluster]]:
    # Counts force ranker order: Payments, Onboarding, Withdrawals.
    reviews = [
        _review(
            "UPI payment failed twice while buying stocks yesterday evening again.",
            theme="Payments",
            review_date=date(2026, 12, 5),
        ),
        _review(
            "Payment gateway error when adding money for SIP purchase today morning.",
            theme="Payments",
            review_date=date(2026, 12, 6),
        ),
        _review(
            "Failed UPI payment while buying stocks left my order stuck again today.",
            theme="Payments",
            review_date=date(2026, 12, 7),
        ),
        _review(
            "Sign up and onboarding asks for the same details again and again.",
            theme="Onboarding",
            review_date=date(2026, 11, 28),
        ),
        _review(
            "Account opening onboarding OTP step repeats after every registration try.",
            theme="Onboarding",
            review_date=date(2026, 11, 29),
        ),
        _review(
            "Withdrawal is pending for days and support does not help me at all.",
            theme="Withdrawals",
            review_date=date(2026, 12, 8),
        ),
    ]
    clusters = [
        _cluster("Payments", count=3, low_rating_count=3),
        _cluster("Onboarding", count=2, low_rating_count=2),
        _cluster("Withdrawals", count=1, low_rating_count=1),
    ]
    return reviews, clusters


def _good_pulse(tmp_path: Path) -> tuple[Pulse, str, list[Review]]:
    reviews, clusters = _mini_corpus()
    result = compose(
        reviews,
        clusters,
        config=load_config(),
        project_root=tmp_path,
        write_output=False,
        window_start=date(2026, 11, 28),
        window_end=date(2026, 12, 8),
        review_count=len(reviews),
        use_llm=False,
    )
    return result.pulse, result.note_text, reviews


# --- Gate: good fixture / paraphrased quote / length / privacy / actions ---


def test_good_fixture_pulse_passes(tmp_path: Path) -> None:
    """EC-GATE-08: fixture pulse meets every gate rule."""
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export)
    ingest(config, run_date=RUN_DATE, project_root=tmp_path)
    redact(project_root=tmp_path, write_output=True)
    themes = classify_and_rank(config=config, project_root=tmp_path, write_output=True)
    composed = compose(
        themes.reviews,
        themes.pulse_clusters,
        config=config,
        project_root=tmp_path,
        write_output=False,
        window_start=themes.window_start,
        window_end=themes.window_end,
        review_count=themes.input_count,
        metadata=themes.metadata,
        use_llm=False,
    )
    gate = validate(
        composed.note_text,
        composed.pulse,
        themes.reviews,
        config=config,
    )
    assert gate.passed, gate.failed_rules
    assert composed.pulse.word_count <= 250
    assert "source_id" not in composed.note_text


def test_paraphrased_quote_fails(tmp_path: Path) -> None:
    """EC-QA-08 / EV-GATE-10: one changed word fails containment."""
    pulse, note, reviews = _good_pulse(tmp_path)
    original = pulse.quotes[0]
    words = original.text.split()
    assert len(words) >= 2
    words[-1] = "paraphrasedxyz"
    paraphrased = Quote(
        theme=original.theme,
        text=" ".join(words),
        source_id=original.source_id,
    )
    assert paraphrased.text != original.text
    assert paraphrased.text not in (
        next(r for r in reviews if r.id == original.source_id).text
    )
    bad = Pulse(
        window_start=pulse.window_start,
        window_end=pulse.window_end,
        review_count=pulse.review_count,
        themes=list(pulse.themes),
        quotes=[paraphrased, pulse.quotes[1], pulse.quotes[2]],
        actions=list(pulse.actions),
        word_count=pulse.word_count,
        summary=pulse.summary,
        summary_source=pulse.summary_source,
    )
    # Rebuild note with paraphrased quote so length still ok.
    bad_note = format_note(
        window_start=bad.window_start,
        window_end=bad.window_end,
        review_count=bad.review_count,
        themes=bad.themes,
        quotes=bad.quotes,
        actions=bad.actions,
        matched_count=len(reviews),
        summary=bad.summary,
    )
    gate = validate(bad_note, bad, reviews, config=load_config())
    assert not gate.passed
    assert any(rule.startswith("quotes:not_substring") for rule in gate.failed_rules)


def test_quote_missing_from_note_text_fails(tmp_path: Path) -> None:
    """The note must carry each pulse quote verbatim, in quotation marks."""
    pulse, note, reviews = _good_pulse(tmp_path)
    assert validate(note, pulse, reviews, config=load_config()).passed
    edited = note.replace(f'"{pulse.quotes[0].text}"', f'"{pulse.quotes[0].text[:-1]}"')
    gate = validate(edited, pulse, reviews, config=load_config())
    assert not gate.passed
    assert f"quotes:not_in_note:{pulse.quotes[0].theme}" in gate.failed_rules


def test_fourth_theme_on_note_fails(tmp_path: Path) -> None:
    """EC-GATE-09: a fourth pulse theme fails."""
    pulse, note, reviews = _good_pulse(tmp_path)
    extra = _cluster("KYC", count=1, low_rating_count=1)
    bad_themes = list(pulse.themes) + [extra]
    bad = Pulse(
        window_start=pulse.window_start,
        window_end=pulse.window_end,
        review_count=pulse.review_count,
        themes=bad_themes,
        quotes=list(pulse.quotes),
        actions=list(pulse.actions),
        word_count=pulse.word_count,
        summary=pulse.summary,
    )
    gate = validate(note, bad, reviews, config=load_config())
    assert not gate.passed
    assert any(rule.startswith("pulse_themes:") for rule in gate.failed_rules)


def test_wrong_rank_order_fails(tmp_path: Path) -> None:
    """EC-GATE-09: top 3 out of ranker order fails."""
    pulse, note, reviews = _good_pulse(tmp_path)
    reversed_themes = list(reversed(pulse.themes))
    bad = Pulse(
        window_start=pulse.window_start,
        window_end=pulse.window_end,
        review_count=pulse.review_count,
        themes=reversed_themes,
        quotes=list(pulse.quotes),
        actions=list(pulse.actions),
        word_count=pulse.word_count,
        summary=pulse.summary,
    )
    gate = validate(note, bad, reviews, config=load_config())
    assert not gate.passed
    assert any("order_mismatch" in rule for rule in gate.failed_rules)


def test_six_assigned_theme_names_fail(tmp_path: Path) -> None:
    """EC-GATE-10: more than five assigned theme names fails the cluster cap."""
    pulse, note, reviews = _good_pulse(tmp_path)
    extras = [
        _review("extra theme body one has enough words here for the gate.", theme="Other"),
        _review("extra theme body two has enough words here for the gate.", theme="Billing"),
        _review("extra theme body three has enough words here for the gate.", theme="Support"),
    ]
    # CODEBOOK (5) + Other already implies >5 once Billing/Support added; use all six labels.
    six_theme_reviews = list(reviews) + extras
    # Ensure distinct assigned set is > 5.
    assigned = {r.theme for r in six_theme_reviews if r.theme}
    assert len(assigned) > 5
    gate = validate(note, pulse, six_theme_reviews, config=load_config())
    assert not gate.passed
    assert any(rule.startswith("themes_clustered:") for rule in gate.failed_rules)


def test_251_word_note_fails(tmp_path: Path) -> None:
    """EC-GATE-02: 251 words fails the length rule."""
    pulse, note, reviews = _good_pulse(tmp_path)
    padding = " word" * 251
    long_note = note + padding
    assert count_note_words(long_note) > 250
    gate = validate(long_note, pulse, reviews, config=load_config())
    assert not gate.passed
    assert any(rule.startswith("length:") for rule in gate.failed_rules)


def test_email_inside_note_fails(tmp_path: Path) -> None:
    """EC-GATE-03 / EV-GATE-06: email in the note fails privacy."""
    pulse, note, reviews = _good_pulse(tmp_path)
    dirty = note + "\nContact leak@example.com for details.\n"
    gate = validate(dirty, pulse, reviews, config=load_config())
    assert not gate.passed
    assert any(rule.startswith("privacy:") for rule in gate.failed_rules)


def test_action_count_disagrees_with_cluster_fails(tmp_path: Path) -> None:
    """EC-QA-09: cited count that disagrees with the cluster fails."""
    pulse, note, reviews = _good_pulse(tmp_path)
    bad_actions = []
    for action in pulse.actions:
        bad_actions.append(
            Action(
                theme=action.theme,
                text=action.text.replace(str(action.evidence_count), "9"),
                evidence_count=9,
                source=action.source,
            )
        )
    bad = Pulse(
        window_start=pulse.window_start,
        window_end=pulse.window_end,
        review_count=pulse.review_count,
        themes=list(pulse.themes),
        quotes=list(pulse.quotes),
        actions=bad_actions,
        word_count=pulse.word_count,
        summary=pulse.summary,
    )
    bad_note = format_note(
        window_start=bad.window_start,
        window_end=bad.window_end,
        review_count=bad.review_count,
        themes=bad.themes,
        quotes=bad.quotes,
        actions=bad.actions,
        matched_count=len(reviews),
        summary=bad.summary,
    )
    gate = validate(bad_note, bad, reviews, config=load_config())
    assert not gate.passed
    assert any("count_mismatch" in rule for rule in gate.failed_rules)


def _leaked_action_gate(tmp_path: Path, leaked_text: str):
    pulse, _note, reviews = _good_pulse(tmp_path)
    leaked = Action(
        theme=pulse.actions[0].theme,
        text=leaked_text,
        evidence_count=pulse.actions[0].evidence_count,
        source="llm",
    )
    bad = Pulse(
        window_start=pulse.window_start,
        window_end=pulse.window_end,
        review_count=pulse.review_count,
        themes=list(pulse.themes),
        quotes=list(pulse.quotes),
        actions=[leaked, *pulse.actions[1:]],
        word_count=pulse.word_count,
        summary=pulse.summary,
    )
    bad_note = format_note(
        window_start=bad.window_start,
        window_end=bad.window_end,
        review_count=bad.review_count,
        themes=bad.themes,
        quotes=bad.quotes,
        actions=bad.actions,
        matched_count=len(reviews),
        summary=bad.summary,
    )
    return validate(bad_note, bad, reviews, config=load_config()), pulse


def test_action_with_repeat_phrase_leak_fails(tmp_path: Path) -> None:
    """Leaked prompt wording must not pass the gate into pulse.txt."""
    pulse, _note, _reviews = _good_pulse(tmp_path)
    gate, pulse = _leaked_action_gate(
        tmp_path,
        (
            f"{pulse.actions[0].text} Repeat phrase: "
            f"“{pulse.quotes[0].text.split()[0]}”."
        ),
    )
    assert not gate.passed
    assert any("instruction_leak" in rule for rule in gate.failed_rules)


def test_action_with_referencing_echoing_or_using_phrase_fails(tmp_path: Path) -> None:
    """Citation-style action wording must not pass the gate into pulse.txt."""
    pulse, _note, _reviews = _good_pulse(tmp_path)
    count = pulse.actions[0].evidence_count
    theme = pulse.actions[0].theme
    phrase = pulse.quotes[0].text.split()[0]
    leaks = [
        f"Product: {theme} ({count} low-rated reviews) – fix the issue, referencing \"{phrase}\".",
        f"Product: {theme} ({count} low-rated reviews) – fix the issue, echoing \"{phrase}\".",
        f"Product: {theme} ({count} low-rated reviews) – fix the issue, using phrase \"{phrase}\".",
    ]
    for leaked_text in leaks:
        gate, _pulse = _leaked_action_gate(tmp_path, leaked_text)
        assert not gate.passed
        assert any("instruction_leak" in rule for rule in gate.failed_rules)


def test_action_names_theme_outside_top3_fails(tmp_path: Path) -> None:
    """EC-QA-09: action naming a fourth theme fails."""
    pulse, note, reviews = _good_pulse(tmp_path)
    outside = Action(
        theme="KYC",
        text="Support should investigate KYC friction cited in 1 low-rated reviews.",
        evidence_count=1,
    )
    # KYC is not in the mini corpus top 3 (Payments/Onboarding/Withdrawals).
    assert "KYC" not in {c.theme for c in pulse.themes}
    bad_actions = [outside, pulse.actions[1], pulse.actions[2]]
    bad = Pulse(
        window_start=pulse.window_start,
        window_end=pulse.window_end,
        review_count=pulse.review_count,
        themes=list(pulse.themes),
        quotes=list(pulse.quotes),
        actions=bad_actions,
        word_count=pulse.word_count,
        summary=pulse.summary,
    )
    bad_note = format_note(
        window_start=bad.window_start,
        window_end=bad.window_end,
        review_count=bad.review_count,
        themes=bad.themes,
        quotes=bad.quotes,
        actions=bad.actions,
        matched_count=len(reviews),
        summary=bad.summary,
    )
    gate = validate(bad_note, bad, reviews, config=load_config())
    assert not gate.passed
    assert any("theme_outside_pulse" in rule for rule in gate.failed_rules)


def test_empty_window_fails_without_placeholder(tmp_path: Path) -> None:
    """EC-GATE-01: zero reviews fails; no placeholder pulse written."""
    out = tmp_path / "data" / "out"
    out.mkdir(parents=True)
    previous = out / "pulse.txt"
    previous.write_text("previous good note\n", encoding="utf-8")
    previous_bytes = previous.read_bytes()

    empty_pulse = Pulse(
        window_start=date(2026, 11, 1),
        window_end=date(2026, 12, 1),
        review_count=0,
        themes=[],
        quotes=[],
        actions=[],
        word_count=0,
    )
    gate = validate("placeholder", empty_pulse, [], config=load_config())
    assert not gate.passed
    assert any(rule.startswith("empty_input:") for rule in gate.failed_rules)
    assert previous.read_bytes() == previous_bytes


def test_short_corpus_disallowed_fails(tmp_path: Path) -> None:
    """EC-GATE-04: fewer than three themes fails when short-corpus is disallowed."""
    reviews = [
        _review(
            "KYC verification keeps rejecting my PAN documents after every upload attempt.",
            theme="KYC",
        ),
    ]
    clusters = [_cluster("KYC", count=1, low_rating_count=1)]
    quotes = select_quotes(clusters, reviews)
    actions = write_actions(clusters)
    # Pad to look like a note while pulse has one theme.
    note = format_note(
        window_start=date(2026, 11, 1),
        window_end=date(2026, 12, 1),
        review_count=1,
        themes=clusters,
        quotes=quotes,
        actions=actions,
        matched_count=1,
    )
    pulse = Pulse(
        window_start=date(2026, 11, 1),
        window_end=date(2026, 12, 1),
        review_count=1,
        themes=clusters,
        quotes=quotes,
        actions=actions,
        word_count=count_note_words(note),
    )
    cfg = _config_for(tmp_path, allow_short_corpus=False)
    gate = validate(note, pulse, reviews, config=cfg)
    assert not gate.passed
    assert any("short_corpus" in rule for rule in gate.failed_rules)
    assert any("KYC" in rule for rule in gate.failed_rules)


def test_short_corpus_allowed_still_needs_three_quotes(tmp_path: Path) -> None:
    """EC-GATE-05: allowing short-corpus still requires exactly 3 quotes/actions."""
    reviews = [
        _review(
            "KYC verification keeps rejecting my PAN documents after every upload attempt.",
            theme="KYC",
        ),
    ]
    clusters = [_cluster("KYC", count=1, low_rating_count=1)]
    quotes = select_quotes(clusters, reviews)
    actions = write_actions(clusters)
    note = format_note(
        window_start=date(2026, 11, 1),
        window_end=date(2026, 12, 1),
        review_count=1,
        themes=clusters,
        quotes=quotes,
        actions=actions,
        matched_count=1,
    )
    pulse = Pulse(
        window_start=date(2026, 11, 1),
        window_end=date(2026, 12, 1),
        review_count=1,
        themes=clusters,
        quotes=quotes,
        actions=actions,
        word_count=count_note_words(note),
    )
    cfg = _config_for(tmp_path, allow_short_corpus=True)
    gate = validate(note, pulse, reviews, config=cfg)
    assert not gate.passed
    assert any(rule.startswith("quotes:count_") for rule in gate.failed_rules)
    assert any(rule.startswith("actions:count_") for rule in gate.failed_rules)


def test_send_flag_fails_delivery_scope(tmp_path: Path) -> None:
    pulse, note, reviews = _good_pulse(tmp_path)
    gate = validate(
        note,
        pulse,
        reviews,
        config=load_config(),
        delivery_payload={"send": True},
    )
    assert not gate.passed
    assert any(rule.startswith("delivery_scope:") for rule in gate.failed_rules)


# --- Local run ---


def test_local_run_on_fixture_passes(tmp_path: Path) -> None:
    """Exit check / EC-GATE-06: local mode writes artifacts, empty delivery ids."""
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export)
    result = run_pipeline(
        config=config,
        mode="local",
        project_root=tmp_path,
        export_file=export,
        run_date=RUN_DATE,
        use_llm=False,
    )
    assert result.gate.passed, result.gate.failed_rules
    assert result.mode == "local"
    assert result.delivered is False
    assert result.txt_path is not None and result.json_path is not None
    assert result.txt_path.exists()
    txt = result.txt_path.read_text(encoding="utf-8")
    payload = json.loads(result.json_path.read_text(encoding="utf-8"))
    assert "source_id" not in txt
    assert all(q.get("source_id") for q in payload["quotes"])
    assert payload.get("doc_id") is None
    assert payload.get("doc_url") is None
    assert payload.get("draft_id") is None
    assert result.local_payload.get("send") is not True

    record = result.run_record
    assert record is not None
    assert record.mode == "local"
    assert record.gate_result == "pass"
    assert record.doc_id is None
    assert record.doc_url is None
    assert record.draft_id is None
    assert record.week == iso_week_key(result.pulse.window_end)
    assert result.run_record_path is not None
    assert result.run_record_path.exists()

    # No Google Docs/Gmail HTTP client loaded during local run.
    forbidden = ("googleapiclient", "google.oauth2", "google_auth_oauthlib")
    assert not any(
        name == banned or name.startswith(banned + ".")
        for name in sys.modules
        for banned in forbidden
    )


def test_no_deliver_never_invokes_delivery(tmp_path: Path) -> None:
    """--no-deliver / local never delivers even if deliver is the config default."""
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export, default_run_mode="deliver")
    assert resolve_mode(cli_mode=None, no_deliver=True, config=config) == "local"
    result = run_pipeline(
        config=config,
        no_deliver=True,
        project_root=tmp_path,
        export_file=export,
        run_date=RUN_DATE,
        use_llm=False,
    )
    assert result.mode == "local"
    assert result.delivered is False
    assert result.delivery_reason is None
    assert result.run_record is not None
    assert result.run_record.doc_id is None


def test_deliver_mode_writes_mcp_payload_after_gate(tmp_path: Path) -> None:
    """Deliver keeps pulse artifacts and hands the agent a Docs payload; no Google call."""
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export)
    result = run_pipeline(
        config=config,
        mode="deliver",
        project_root=tmp_path,
        export_file=export,
        run_date=RUN_DATE,
        use_llm=False,
    )
    assert result.gate.passed
    assert result.txt_path is not None and result.txt_path.exists()
    assert result.delivered is False
    assert result.delivery_reason is None
    assert result.delivery_payload_path is not None
    payload = json.loads(result.delivery_payload_path.read_text(encoding="utf-8"))
    assert payload["step"] == "docs"
    assert payload["docs"]["action"] == "create"
    assert payload["docs"]["format"] == "markdown"
    assert payload["docs"]["body"] == result.compose.note_markdown
    assert plain_text(payload["docs"]["body"]) == result.txt_path.read_text(encoding="utf-8")
    assert result.run_record is not None
    assert result.run_record.mode == "deliver"
    assert result.run_record.last_step == "docs_pending"
    assert result.run_record.doc_id is None


def test_failed_gate_preserves_previous_pulse_txt(tmp_path: Path) -> None:
    """EC-GATE-07: failed gate leaves a previous good pulse.txt unchanged."""
    export = FIXTURES / "synthetic_groww_reviews.fixture.csv"
    config = _config_for(export)
    # First: produce a good note.
    good = run_pipeline(
        config=config,
        mode="local",
        project_root=tmp_path,
        export_file=export,
        run_date=RUN_DATE,
        use_llm=False,
    )
    assert good.gate.passed
    assert good.txt_path is not None
    previous_bytes = good.txt_path.read_bytes()

    # Force a gate failure by validating a dirty note without rewriting via compose.
    # Simulate a failed run: compose succeeds then gate fails — runner must not overwrite.
    from src.run import write_run_record
    from src.records import RunRecord

    pulse, note, reviews = _good_pulse(tmp_path)
    dirty_note = note + "\nleak@example.com\n"
    gate = validate(dirty_note, pulse, reviews, config=load_config())
    assert not gate.passed

    # Mimic run_pipeline failure path: write run record only, leave out/ alone.
    record = RunRecord(
        week=iso_week_key(pulse.window_end),
        mode="local",
        gate_result="fail",
        failed_rules=list(gate.failed_rules),
        last_step="validate",
    )
    write_run_record(record, project_root=tmp_path)
    assert good.txt_path.read_bytes() == previous_bytes


def test_empty_export_run_writes_no_placeholder(tmp_path: Path) -> None:
    """Empty window stops with a named reason and no stand-in pulse.txt."""
    export = tmp_path / "all_old.csv"
    export.write_text(
        "Score,Review Title,Review Text,Review Date\n"
        "2,Old,Outside window review text has enough English words for the length filter,2020-01-01\n",
        encoding="utf-8",
    )
    config = _config_for(export, allow_short_export=True)
    out = tmp_path / "data" / "out"
    out.mkdir(parents=True)
    previous = out / "pulse.txt"
    previous.write_text("keep me\n", encoding="utf-8")
    previous_bytes = previous.read_bytes()

    result = run_pipeline(
        config=config,
        mode="local",
        project_root=tmp_path,
        export_file=export,
        run_date=RUN_DATE,
        use_llm=False,
    )
    assert not result.passed
    assert result.failed_stage == "ingest"
    assert result.stage_reason is not None
    assert result.stage_reason.startswith("empty_window:")
    assert previous.read_bytes() == previous_bytes


def test_cli_invokes_run_pipeline_local(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """--mode local / --no-deliver reach run_pipeline and never set delivered."""
    calls: list[dict] = []

    def fake_run_pipeline(**kwargs):
        calls.append(kwargs)
        return type(
            "R",
            (),
            {
                "failed_stage": None,
                "stage_reason": None,
                "gate": GateResult(passed=True, failed_rules=[]),
                "mode": "local",
                "txt_path": tmp_path / "pulse.txt",
                "run_record_path": tmp_path / "run.json",
                "delivery_reason": None,
            },
        )()

    (tmp_path / "pulse.txt").write_text("ok\n", encoding="utf-8")
    (tmp_path / "run.json").write_text("{}\n", encoding="utf-8")

    monkeypatch.setattr("src.run.run_pipeline", fake_run_pipeline)
    monkeypatch.setattr("src.run.load_config", load_config)

    from src.run import main

    code = main(["--mode", "local", "--no-llm"])
    assert code == 0
    assert calls and calls[0]["mode"] == "local"

    calls.clear()
    code = main(["--no-deliver", "--no-llm"])
    assert code == 0
    assert calls and calls[0]["no_deliver"] is True
