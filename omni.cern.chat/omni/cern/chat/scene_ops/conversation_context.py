from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any

@dataclass
class PendingResolution:
    classification: str
    query: str
    affected_paths: list[str]
    candidate_groups: list[dict[str, Any]] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)
    clarification_text: str | None = None
    narrowing_hints: list[str] = field(default_factory=list)
    requested_action: str | None = None

@dataclass
class ConversationContext:
    pending_resolution: PendingResolution | None = None
    last_selection_paths: list[str] = field(default_factory=list)
    last_action: str | None = None

_CONTEXT = ConversationContext()

def get_conversation_context() -> ConversationContext:
    return _CONTEXT
