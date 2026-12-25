"""
The pulse note in the Markdown subset the Docs MCP tools accept (format="markdown").

Supported, and nothing else: "# ", "## ", "### " headings; "- " / "• " bullets;
"N. " numbered items; **bold** pairs. `plain_text` mirrors the connector's
get_google_doc read-back rule, so pulse.txt equals what the Doc reads back.
`render_html` builds the Gmail draft's HTML part from the same blocks.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

_HEADING = re.compile(r"^(#{1,3}) +(?=\S)")
_BULLET = re.compile(r"^[-•] +(?=\S)")
_NUMBERED = re.compile(r"^\d+\. +(?=\S)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")

_FONT = "font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5;color:#202124"
_STYLES = {
    "h1": "font-size:20px;margin:0 0 2px",
    "h2": "font-size:16px;margin:18px 0 6px;padding-bottom:3px;border-bottom:1px solid #dadce0",
    "h3": "font-size:14px;margin:12px 0 2px",
    "p": "margin:0 0 6px",
    "subtitle": "margin:0 0 12px;color:#5f6368",
    "list": "margin:0 0 6px;padding-left:22px",
    "li": "margin:0 0 4px",
}


@dataclass(frozen=True)
class Block:
    """One line of the note: kind is h1/h2/h3, bullet, numbered, text, or blank."""

    kind: str
    text: str


def parse(markdown: str) -> list[Block]:
    blocks: list[Block] = []
    for line in markdown.replace("\r\n", "\n").rstrip("\n").split("\n"):
        if match := _HEADING.match(line):
            blocks.append(Block(f"h{len(match.group(1))}", line[match.end():]))
        elif match := _BULLET.match(line):
            blocks.append(Block("bullet", line[match.end():]))
        elif match := _NUMBERED.match(line):
            blocks.append(Block("numbered", line[match.end():]))
        elif line.strip():
            blocks.append(Block("text", line))
        else:
            blocks.append(Block("blank", ""))
    return blocks


def strip_bold(text: str) -> str:
    return _BOLD.sub(r"\1", text)


def plain_text(markdown: str) -> str:
    """The body get_google_doc returns for a Doc written from this Markdown."""
    return "\n".join(strip_bold(block.text) for block in parse(markdown)) + "\n"


def _inline_html(text: str) -> str:
    parts: list[str] = []
    last = 0
    for match in _BOLD.finditer(text):
        parts.append(html.escape(text[last:match.start()], quote=False))
        parts.append(f"<strong>{html.escape(match.group(1), quote=False)}</strong>")
        last = match.end()
    parts.append(html.escape(text[last:], quote=False))
    return "".join(parts)


def render_html(markdown: str, doc_url: str) -> str:
    """Email-safe HTML (inline styles) of the note, ending with a link to the Doc."""
    out: list[str] = [f'<div style="{_FONT}">']
    open_list: str | None = None
    previous = ""
    for block in parse(markdown):
        list_tag = {"bullet": "ul", "numbered": "ol"}.get(block.kind)
        if open_list and list_tag != open_list and block.kind != "blank":
            out.append(f"</{open_list}>")
            open_list = None
        if block.kind == "blank":
            continue
        inner = _inline_html(block.text)
        if list_tag:
            if open_list is None:
                out.append(f'<{list_tag} style="{_STYLES["list"]}">')
                open_list = list_tag
            out.append(f'<li style="{_STYLES["li"]}">{inner}</li>')
        elif block.kind in ("h1", "h2", "h3"):
            out.append(f'<{block.kind} style="{_STYLES[block.kind]}">{inner}</{block.kind}>')
        else:
            style = _STYLES["subtitle"] if previous == "h1" else _STYLES["p"]
            out.append(f'<p style="{style}">{inner}</p>')
        previous = block.kind
    if open_list:
        out.append(f"</{open_list}>")
    url = html.escape(doc_url, quote=True)
    out.append(f'<p style="{_STYLES["subtitle"]};margin-top:18px">Google Doc: <a href="{url}">{url}</a></p>')
    out.append("</div>")
    return "\n".join(out) + "\n"


def html_visible_text(markup: str) -> str:
    """Text a reader sees in the HTML part (tags dropped, entities decoded)."""
    return html.unescape(re.sub(r"<[^>]+>", " ", markup))
