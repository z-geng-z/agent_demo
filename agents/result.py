from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Citation:
    kind: str
    doc_id: str
    title: str
    source: str
    score: float = 0.0
    snippet: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "doc_id": self.doc_id,
            "title": self.title,
            "source": self.source,
            "score": self.score,
            "snippet": self.snippet,
        }


@dataclass
class AgentReply:
    reply: str
    intent: str
    need_human: bool = False
    tools: list[str] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    confidence: str = "high"
    slots: dict[str, Any] = field(default_factory=dict)
    queue_position: int | None = None
    summary: str | None = None
    ticket_id: int | None = None
    compliance_blocked: bool = False
    suggestions: list[dict[str, Any]] = field(default_factory=list)

    def citations_dict(self) -> list[dict[str, Any]]:
        return [citation.as_dict() for citation in self.citations]
