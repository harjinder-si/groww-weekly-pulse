"""Shared data records for the Groww weekly review pulse pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, Optional


def _optional_token_count(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


@dataclass(frozen=True)
class Review:
    """One review after ingest / redaction / classification."""

    id: str
    rating: int
    text: str
    date: date
    title: Optional[str] = None
    theme: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["date"] = self.date.isoformat()
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Review:
        raw_date = data["date"]
        parsed = date.fromisoformat(raw_date) if isinstance(raw_date, str) else raw_date
        return cls(
            id=data["id"],
            rating=int(data["rating"]),
            text=data["text"],
            date=parsed,
            title=data.get("title"),
            theme=data.get("theme"),
        )


@dataclass(frozen=True)
class Cluster:
    """Aggregated stats for one codebook theme."""

    theme: str
    count: int
    average_rating: float
    low_rating_count: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Cluster:
        return cls(
            theme=data["theme"],
            count=int(data["count"]),
            average_rating=float(data["average_rating"]),
            low_rating_count=int(data["low_rating_count"]),
        )


@dataclass(frozen=True)
class Quote:
    """Verbatim quote selected for the pulse. source_id is local-only."""

    theme: str
    text: str
    source_id: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Quote:
        return cls(
            theme=data["theme"],
            text=data["text"],
            source_id=data["source_id"],
        )


@dataclass(frozen=True)
class Action:
    """Grounded action line for one top theme. source is "template" or "llm"."""

    theme: str
    text: str
    evidence_count: int
    source: str = "template"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Action:
        return cls(
            theme=data["theme"],
            text=data["text"],
            evidence_count=int(data["evidence_count"]),
            source=data.get("source", "template"),
        )


@dataclass
class Pulse:
    """Local pulse artifact. source_id on quotes stays out of Docs/Gmail text."""

    window_start: date
    window_end: date
    review_count: int
    themes: list[Cluster] = field(default_factory=list)
    quotes: list[Quote] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    word_count: int = 0
    doc_id: Optional[str] = None
    doc_url: Optional[str] = None
    draft_id: Optional[str] = None
    summary: Optional[str] = None
    summary_source: str = "template"
    theme_insights: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_start": self.window_start.isoformat(),
            "window_end": self.window_end.isoformat(),
            "review_count": self.review_count,
            "summary": self.summary,
            "summary_source": self.summary_source,
            "themes": [theme.to_dict() for theme in self.themes],
            "theme_insights": dict(self.theme_insights),
            "quotes": [quote.to_dict() for quote in self.quotes],
            "actions": [action.to_dict() for action in self.actions],
            "word_count": self.word_count,
            "doc_id": self.doc_id,
            "doc_url": self.doc_url,
            "draft_id": self.draft_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Pulse:
        start = data["window_start"]
        end = data["window_end"]
        return cls(
            window_start=date.fromisoformat(start) if isinstance(start, str) else start,
            window_end=date.fromisoformat(end) if isinstance(end, str) else end,
            review_count=int(data["review_count"]),
            themes=[Cluster.from_dict(item) for item in data.get("themes", [])],
            quotes=[Quote.from_dict(item) for item in data.get("quotes", [])],
            actions=[Action.from_dict(item) for item in data.get("actions", [])],
            word_count=int(data.get("word_count", 0)),
            doc_id=data.get("doc_id"),
            doc_url=data.get("doc_url"),
            draft_id=data.get("draft_id"),
            summary=data.get("summary"),
            summary_source=data.get("summary_source", "template"),
            theme_insights=dict(data.get("theme_insights") or {}),
        )


@dataclass
class RunRecord:
    """Audit trail for a weekly local or deliver run (data/runs/{week}.json)."""

    week: str
    mode: str
    gate_result: str
    window_start: Optional[date] = None
    window_end: Optional[date] = None
    review_count: int = 0
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    theme_counts: dict[str, int] = field(default_factory=dict)
    doc_id: Optional[str] = None
    doc_url: Optional[str] = None
    draft_id: Optional[str] = None
    last_step: Optional[str] = None
    failed_rules: list[str] = field(default_factory=list)
    note_sha256: Optional[str] = None
    note_md_sha256: Optional[str] = None
    llm_used: Optional[bool] = None
    llm_prompt_tokens: Optional[int] = None
    llm_completion_tokens: Optional[int] = None
    llm_total_tokens: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "week": self.week,
            "mode": self.mode,
            "gate_result": self.gate_result,
            "window_start": self.window_start.isoformat() if self.window_start else None,
            "window_end": self.window_end.isoformat() if self.window_end else None,
            "review_count": self.review_count,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "theme_counts": dict(self.theme_counts),
            "doc_id": self.doc_id,
            "doc_url": self.doc_url,
            "draft_id": self.draft_id,
            "last_step": self.last_step,
            "failed_rules": list(self.failed_rules),
            "note_sha256": self.note_sha256,
            "note_md_sha256": self.note_md_sha256,
            "llm_used": self.llm_used,
            "llm_prompt_tokens": self.llm_prompt_tokens,
            "llm_completion_tokens": self.llm_completion_tokens,
            "llm_total_tokens": self.llm_total_tokens,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunRecord:
        start = data.get("window_start")
        end = data.get("window_end")
        theme_counts_raw = data.get("theme_counts") or {}
        if not isinstance(theme_counts_raw, dict):
            theme_counts_raw = {}
        failed = data.get("failed_rules") or []
        if not isinstance(failed, list):
            failed = []
        return cls(
            week=str(data["week"]),
            mode=str(data["mode"]),
            gate_result=str(data["gate_result"]),
            window_start=(
                date.fromisoformat(start) if isinstance(start, str) and start else None
            ),
            window_end=(
                date.fromisoformat(end) if isinstance(end, str) and end else None
            ),
            review_count=int(data.get("review_count", 0)),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            theme_counts={str(k): int(v) for k, v in theme_counts_raw.items()},
            doc_id=data.get("doc_id"),
            doc_url=data.get("doc_url"),
            draft_id=data.get("draft_id"),
            last_step=data.get("last_step"),
            failed_rules=[str(item) for item in failed],
            note_sha256=data.get("note_sha256"),
            note_md_sha256=data.get("note_md_sha256"),
            llm_used=data.get("llm_used") if isinstance(data.get("llm_used"), bool) else None,
            llm_prompt_tokens=_optional_token_count(data.get("llm_prompt_tokens")),
            llm_completion_tokens=_optional_token_count(data.get("llm_completion_tokens")),
            llm_total_tokens=_optional_token_count(data.get("llm_total_tokens")),
        )
