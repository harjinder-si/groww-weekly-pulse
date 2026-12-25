"""Phase 5: sentence-bounded quotes and gated LLM prose (EC-QA-10..15)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

from src.actions import validate_llm_action
from src.compose import compose
from src.config import LlmConfig, load_config
from src.ingest import review_id
from src.llm import LlmError
from src.narrative import (
    allowed_numbers,
    validate_insight,
    validate_summary,
    write_narrative,
)
from src.quotes import select_quote_for_theme
from src.records import Cluster, Review

LLM_ON = LlmConfig(enabled=True)
PULSE = ["Payments", "Onboarding", "Withdrawals"]
START = date(2026, 11, 5)
END = date(2026, 12, 17)


def _review(text: str, *, theme: str, rating: int = 2, title: str | None = None) -> Review:
    day = date(2026, 12, 1)
    return Review(
        id=review_id(day, rating, text),
        rating=rating,
        text=text,
        date=day,
        title=title,
        theme=theme,
    )


def _clusters() -> list[Cluster]:
    return [
        Cluster(theme="Payments", count=25, average_rating=3.0, low_rating_count=11),
        Cluster(theme="Onboarding", count=23, average_rating=2.4, low_rating_count=14),
        Cluster(theme="Withdrawals", count=21, average_rating=2.1, low_rating_count=13),
    ]


def _reviews() -> list[Review]:
    return [
        _review(
            "SIP autopay mandate failed again this month and money was debited twice.",
            theme="Payments",
        ),
        _review(
            "Sign up keeps asking for the same OTP and then the app logs me out.",
            theme="Onboarding",
        ),
        _review(
            "Withdrawal has been pending for five days and support never replies.",
            theme="Withdrawals",
        ),
    ]


def _fake(payload: dict):
    def complete(_messages):
        return json.dumps(payload)

    return complete


def _narrative(complete, config: LlmConfig = LLM_ON):
    return write_narrative(
        _clusters(),
        _reviews(),
        review_count=709,
        matched_count=88,
        window_start=START,
        window_end=END,
        config=config,
        complete=complete,
    )


GOOD_RESPONSE = {
    "summary": "Withdrawals draw the harshest ratings at 2.1, while Payments is the "
    "largest theme with 25 reviews, mostly SIP requests.",
    "theme_insights": [
        {"theme": "Payments", "text": "Users want more SIP flexibility and fewer autopay failures."},
        {"theme": "Onboarding", "text": "Repeated OTP prompts and forced logouts block sign up."},
        {"theme": "Withdrawals", "text": "Withdrawals promised same day arrive late without updates."},
    ],
    "actions": [
        {
            "theme": "Payments",
            "text": "Product: fix SIP autopay mandate failures and duplicate debits "
            "in Payments (11 low-rated reviews); add a retry status screen.",
        },
        {
            "theme": "Onboarding",
            "text": "Product: stop repeated OTP prompts during Onboarding sign up "
            "(14 low-rated reviews).",
        },
        {
            "theme": "Withdrawals",
            "text": "Support: publish a Withdrawals status SLA and reply to pending "
            "requests the same day (13 low-rated reviews).",
        },
    ],
}


def _with(**changes) -> dict:
    payload = json.loads(json.dumps(GOOD_RESPONSE))
    payload.update(changes)
    return payload


# --- Sentence-bounded quotes ---


def test_quote_is_a_whole_sentence_not_a_fragment() -> None:
    text = (
        "Love the app overall. "
        "It would be great if daily SIP payment is supported for all mutual funds here. "
        "Thanks."
    )
    quote = select_quote_for_theme("Payments", [_review(text, theme="Payments")])
    assert quote.text == (
        "It would be great if daily SIP payment is supported for all mutual funds here."
    )


def test_quote_prefers_sentence_that_mentions_the_theme() -> None:
    text = (
        "I have been using this app for about two years now without issues. "
        "My UPI payment failed twice while buying stocks this morning."
    )
    quote = select_quote_for_theme("Payments", [_review(text, theme="Payments")])
    assert quote.text == "My UPI payment failed twice while buying stocks this morning."


def test_quote_prefers_lower_rated_source() -> None:
    happy = _review(
        "Payment through UPI works smoothly and quickly for me every time.",
        theme="Payments",
        rating=5,
    )
    angry = _review(
        "Payment failed and the amount was debited from my bank account.",
        theme="Payments",
        rating=1,
    )
    quote = select_quote_for_theme("Payments", [happy, angry])
    assert quote.source_id == angry.id


# --- Grounded LLM prose ---


def test_grounded_response_is_used_in_full() -> None:
    result = _narrative(_fake(GOOD_RESPONSE))
    assert result.summary == GOOD_RESPONSE["summary"]
    assert set(result.insights) == set(PULSE)
    assert all(action.source == "llm" for action in result.actions)
    assert [a.evidence_count for a in result.actions] == [11, 14, 13]
    assert result.notes == []


def test_summary_with_number_not_in_data_is_dropped() -> None:
    result = _narrative(_fake(_with(summary="Withdrawals complaints hit 40 this period.")))
    assert result.summary is None
    assert "summary:ungrounded_number" in result.notes
    assert all(action.source == "llm" for action in result.actions)


def test_summary_with_trend_claim_or_hype_is_dropped() -> None:
    allowed = allowed_numbers(_clusters(), 709, 88)
    assert validate_summary(
        "Withdrawals complaints are rising sharply.", PULSE, allowed, max_words=45
    ) == "trend_or_hype"
    assert validate_summary(
        "Payments is a critical problem.", PULSE, allowed, max_words=45
    ) == "trend_or_hype"


def test_summary_may_cite_counts_and_ratings_from_the_note() -> None:
    allowed = allowed_numbers(_clusters(), 709, 88)
    assert validate_summary(
        "Of 709 reviews, 88 matched a theme; Withdrawals rated lowest at 2.1.",
        PULSE,
        allowed,
        max_words=45,
    ) is None


def test_insight_with_number_or_outside_theme_is_dropped() -> None:
    assert validate_insight(
        "Payouts arrive 24 hours late.", PULSE, max_words=15
    ) == "contains_number"
    assert validate_insight(
        "KYC checks delay every payout.", PULSE, max_words=15
    ) == "theme_outside_pulse:KYC"
    bad = _with(
        theme_insights=[
            {"theme": "Payments", "text": "Users want more SIP flexibility."},
            {"theme": "Onboarding", "text": "OTP loops take 3 tries."},
        ]
    )
    result = _narrative(_fake(bad))
    assert set(result.insights) == {"Payments"}
    assert "insight:Onboarding:contains_number" in result.notes
    assert "insight:Withdrawals:missing_from_response" in result.notes


def test_action_with_leaked_repeat_phrase_falls_back_to_template() -> None:
    bad = json.loads(json.dumps(GOOD_RESPONSE))
    bad["actions"][0]["text"] = (
        "Product: fix SIP autopay mandate failures in Payments "
        "(11 low-rated reviews). Repeat phrase: “SIP autopay mandate failed”."
    )
    result = _narrative(_fake(bad))
    assert result.actions[0].source == "template"
    assert "Repeat phrase" not in result.actions[0].text
    assert "action:Payments:instruction_leak" in result.notes
    assert result.actions[1].source == "llm"
    assert result.actions[2].source == "llm"


def test_action_with_citation_style_wording_falls_back_to_template() -> None:
    """referencing / echoing / using phrase must not survive into the note."""
    leaks = [
        (
            0,
            "Product: fix SIP autopay mandate failures in Payments "
            '(11 low-rated reviews), referencing "SIP autopay mandate failed".',
            "referencing",
        ),
        (
            1,
            "Product: stop repeated OTP prompts during Onboarding sign up "
            '(14 low-rated reviews), echoing "OTP" issue.',
            "echoing",
        ),
        (
            2,
            "Support: publish a Withdrawals status SLA "
            '(13 low-rated reviews), using phrase "pending for five days".',
            "using phrase",
        ),
    ]
    for index, text, marker in leaks:
        bad = json.loads(json.dumps(GOOD_RESPONSE))
        bad["actions"][index]["text"] = text
        result = _narrative(_fake(bad))
        theme = result.actions[index].theme
        assert result.actions[index].source == "template"
        assert marker not in result.actions[index].text.lower()
        assert '"' not in result.actions[index].text
        assert f"action:{theme}:instruction_leak" in result.notes


def test_prompt_keeps_actions_as_manager_sentences() -> None:
    seen = {}

    def capture(messages):
        seen["messages"] = messages
        return json.dumps(GOOD_RESPONSE)

    _narrative(capture)
    user = json.loads(seen["messages"][1]["content"])
    action_rules = " ".join(user["rules"]["actions"])
    assert "Repeat a phrase" not in action_rules
    assert "Do not copy these instructions" in action_rules
    assert "referencing" in action_rules
    assert "echoing" in action_rules
    assert "using phrase" in action_rules


def test_action_with_wrong_count_falls_back_to_template() -> None:
    bad = json.loads(json.dumps(GOOD_RESPONSE))
    bad["actions"][0]["text"] = bad["actions"][0]["text"].replace("11", "40")
    result = _narrative(_fake(bad))
    assert result.actions[0].source == "template"
    assert "11" in result.actions[0].text
    assert any(note.startswith("action:Payments:") for note in result.notes)


def test_action_checks_reject_extra_number_owner_and_theme() -> None:
    payments, _, withdrawals = _clusters()
    assert validate_llm_action(
        "Support: reply to Withdrawals tickets within 24 hours (13 low-rated reviews).",
        withdrawals, PULSE, max_words=30,
    ) == "ungrounded_number"
    assert validate_llm_action(
        "Product: fix Payments and KYC failures (11 low-rated reviews).",
        payments, PULSE, max_words=30,
    ) == "theme_outside_pulse:KYC"
    assert validate_llm_action(
        "Fix Payments now (11 low-rated reviews).", payments, PULSE, max_words=30
    ) == "missing_owner"
    assert validate_llm_action(
        "Product: fix the gateway (11 low-rated reviews).", payments, PULSE, max_words=30
    ) == "missing_theme"
    assert validate_llm_action(
        "Product: fix SIP autopay mandate failures in Payments (11 low-rated reviews). "
        "Repeat phrase: “SIP autopay mandate failed”.",
        payments,
        PULSE,
        max_words=40,
    ) == "instruction_leak"
    assert validate_llm_action(
        "Product: fix SIP autopay mandate failures in Payments (11 low-rated reviews), "
        'referencing "SIP autopay mandate failed".',
        payments,
        PULSE,
        max_words=40,
    ) == "instruction_leak"
    assert validate_llm_action(
        "Product: fix SIP autopay mandate failures in Payments (11 low-rated reviews), "
        'echoing "processing" issue.',
        payments,
        PULSE,
        max_words=40,
    ) == "instruction_leak"
    assert validate_llm_action(
        "Product: fix SIP autopay mandate failures in Payments (11 low-rated reviews), "
        'using phrase "not allowed to enter the app".',
        payments,
        PULSE,
        max_words=40,
    ) == "instruction_leak"


def test_llm_unavailable_or_unparseable_uses_code_text() -> None:
    def broken(_messages):
        raise LlmError("llm_unreachable")

    result = _narrative(broken)
    assert result.summary is None and result.insights == {}
    assert all(action.source == "template" for action in result.actions)
    assert result.notes == ["llm_unreachable"]

    garbled = _narrative(lambda _messages: "sorry, cannot help")
    assert garbled.notes == ["llm_unparseable"]


def test_missing_api_key_uses_code_text() -> None:
    result = _narrative(None)
    assert result.notes[0] == "llm_no_api_key:GROQ_API_KEY"


def test_llm_disabled_never_calls_model() -> None:
    def must_not_run(_messages):
        raise AssertionError("LLM called while disabled")

    result = _narrative(must_not_run, LlmConfig(enabled=False))
    assert result.notes == ["llm_disabled"]


def test_prompt_contains_only_cluster_stats_and_trimmed_samples() -> None:
    seen = {}

    def capture(messages):
        seen["messages"] = messages
        return json.dumps(GOOD_RESPONSE)

    _narrative(capture)
    user = json.loads(seen["messages"][1]["content"])
    assert user["review_count"] == 709 and user["matched_count"] == 88
    assert [t["theme"] for t in user["themes"]] == PULSE
    assert user["themes"][0]["action_evidence_count"] == 11
    assert len(user["themes"][0]["sample_reviews"]) <= LLM_ON.sample_reviews_per_theme


def test_compose_gives_the_llm_each_theme_quote(tmp_path: Path) -> None:
    seen = {}

    def capture(messages):
        seen["messages"] = messages
        return json.dumps(GOOD_RESPONSE)

    result = compose(
        _reviews(),
        _clusters(),
        config=load_config(),
        project_root=tmp_path,
        write_output=False,
        review_count=709,
        window_start=START,
        window_end=END,
        use_llm=True,
        llm_complete=capture,
    )
    user = json.loads(seen["messages"][1]["content"])
    shown = {t["theme"]: t["quote_shown_in_note"] for t in user["themes"]}
    assert shown == {quote.theme: quote.text for quote in result.pulse.quotes}


def test_groq_is_the_configured_provider() -> None:
    llm = load_config().llm
    assert llm.base_url == "https://api.groq.com/openai/v1"
    assert llm.model == "openai/gpt-oss-120b"
    assert llm.api_key_env == "GROQ_API_KEY"


def test_api_key_falls_back_to_dotenv(tmp_path: Path) -> None:
    from src import llm

    env = tmp_path / ".env"
    env.write_text('# local only\nOTHER=x\nexport GROQ_API_KEY="gsk_test_value"\n', encoding="utf-8")
    assert llm._dotenv_value("GROQ_API_KEY", env) == "gsk_test_value"
    assert llm._dotenv_value("MISSING", env) == ""
    assert llm._dotenv_value("GROQ_API_KEY", tmp_path / "absent.env") == ""


# --- Compose with LLM prose ---


def _compose(tmp_path: Path, config=None, write_output: bool = True):
    return compose(
        _reviews(),
        _clusters(),
        config=config or load_config(),
        project_root=tmp_path,
        write_output=write_output,
        review_count=709,
        window_start=START,
        window_end=END,
        use_llm=True,
        llm_complete=_fake(GOOD_RESPONSE),
    )


def test_compose_uses_llm_prose_and_keeps_quotes_verbatim(tmp_path: Path) -> None:
    result = _compose(tmp_path)
    note = result.note_text
    assert result.summary_source == "llm"
    assert result.insights_source == "llm"
    assert result.actions_status == "llm"
    assert result.pulse.word_count <= 250
    assert GOOD_RESPONSE["summary"] in note
    assert "Repeated OTP prompts and forced logouts block sign up." in note
    sources = {r.id: r for r in _reviews()}
    for quote in result.pulse.quotes:
        assert quote.text in sources[quote.source_id].text
    payload = json.loads(result.json_path.read_text(encoding="utf-8"))
    assert payload["summary_source"] == "llm"
    assert set(payload["theme_insights"]) == set(PULSE)
    assert all(action["source"] == "llm" for action in payload["actions"])


def test_compose_sheds_llm_prose_to_fit_word_cap(tmp_path: Path) -> None:
    full = _compose(tmp_path, write_output=False).pulse.word_count
    cfg = replace(load_config(), max_words=full - 1)
    result = _compose(tmp_path, config=cfg, write_output=False)
    assert result.insights_source == "none"
    assert "llm_prose_trimmed_for_length" in result.llm_notes
    assert result.pulse.word_count <= full - 1
