"""Markdown subset for the Docs connector: read-back text and Gmail HTML."""

from __future__ import annotations

from src.note_markdown import html_visible_text, parse, plain_text, render_html

NOTE = (
    "# Groww weekly review pulse\n"
    "2026-09-30 to 2026-12-22 · 1444 Play Store reviews · 158 matched a theme\n"
    "\n"
    "## Top themes\n"
    "### Withdrawals\n"
    "46 reviews · avg rating 2.4 · 26 rated 1-2 stars\n"
    "\n"
    "## What users said\n"
    '- **Withdrawals:** "Payout <late> & stuck"\n'
    "\n"
    "## Recommended actions\n"
    "1. Support: Withdrawals – fix it\n"
    "2. Product: KYC – shorten re‑verification\n"
)
DOC_URL = "https://docs.google.com/document/d/abc123/edit?usp=a&b=c"


def test_plain_text_matches_connector_read_back() -> None:
    assert plain_text(NOTE) == (
        "Groww weekly review pulse\n"
        "2026-09-30 to 2026-12-22 · 1444 Play Store reviews · 158 matched a theme\n"
        "\n"
        "Top themes\n"
        "Withdrawals\n"
        "46 reviews · avg rating 2.4 · 26 rated 1-2 stars\n"
        "\n"
        "What users said\n"
        'Withdrawals: "Payout <late> & stuck"\n'
        "\n"
        "Recommended actions\n"
        "Support: Withdrawals – fix it\n"
        "Product: KYC – shorten re‑verification\n"
    )


def test_unmatched_asterisks_and_bare_markers_stay_plain() -> None:
    text = "rated 5* by **some\n#\n-\n1.\n#no space\n**a** and **b** done\n"
    assert plain_text(text) == "rated 5* by **some\n#\n-\n1.\n#no space\na and b done\n"
    assert [block.kind for block in parse(text)] == ["text"] * 6


def test_crlf_and_extra_spaces_after_marker() -> None:
    assert plain_text("##   Title\r\n-  item\r\n") == "Title\nitem\n"


def test_html_has_headings_bold_lists_and_escaped_text() -> None:
    markup = render_html(NOTE, DOC_URL)
    assert '<h1 style="' in markup and '<h2 style="' in markup and '<h3 style="' in markup
    assert "<strong>Withdrawals:</strong>" in markup
    assert "&lt;late&gt; &amp; stuck" in markup
    assert markup.count("<ul") == 1 and markup.count("<ol") == 1
    assert markup.count("<li") == 3
    assert 'href="https://docs.google.com/document/d/abc123/edit?usp=a&amp;b=c"' in markup


def test_html_visible_text_carries_every_note_line() -> None:
    visible = " ".join(html_visible_text(render_html(NOTE, DOC_URL)).split())
    for line in plain_text(NOTE).splitlines():
        assert " ".join(line.split()) in visible
    assert DOC_URL in visible
