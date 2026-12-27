"""Phase 3C: logical answer / delivered segment identities (pure, no I/O).

A turn may deliver several formal text segments (one per model call that produced
declared or settled formal text) while continuing to execute tools.  Segments
belong to ONE logical answer unless a controlled boundary (approved topic switch
continuation) opens a new delivery epoch.  Segment identity is the per-call
`delta_id`; it is stable and never derived from text comparison.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

STATUS_STREAMING = "streaming"
STATUS_SEALED = "sealed"
STATUS_COMPLETE = "complete"
STATUS_STOPPED = "stopped"
STATUS_INTERRUPTED = "interrupted"
STATUS_FAILED = "failed"

FINAL_STATUSES = frozenset({STATUS_COMPLETE, STATUS_STOPPED, STATUS_INTERRUPTED, STATUS_FAILED})


def primary_answer_id(short_turn: str) -> str:
    return f"ans_{short_turn}"


def continuation_answer_id(short_turn: str, epoch: int) -> str:
    return f"ans_{short_turn}_e{int(epoch)}"


@dataclass
class AnswerSegment:
    segment_id: str
    answer_id: str
    sequence: int
    topic_id: str | None
    delta_id: str
    content: str
    status: str
    delivery_epoch: int = 1
    created_at: str = ""
    tool_call_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "answer_id": self.answer_id,
            "sequence": int(self.sequence),
            "topic_id": self.topic_id,
            "delta_id": self.delta_id,
            "content": self.content,
            "status": self.status,
            "delivery_epoch": int(self.delivery_epoch),
            "created_at": self.created_at,
            "tool_call_ids": list(self.tool_call_ids),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AnswerSegment":
        return cls(
            segment_id=str(data.get("segment_id") or data.get("delta_id") or ""),
            answer_id=str(data.get("answer_id") or ""),
            sequence=int(data.get("sequence") or 1),
            topic_id=data.get("topic_id"),
            delta_id=str(data.get("delta_id") or data.get("segment_id") or ""),
            content=str(data.get("content") or ""),
            status=str(data.get("status") or STATUS_SEALED),
            delivery_epoch=int(data.get("delivery_epoch") or 1),
            created_at=str(data.get("created_at") or ""),
            tool_call_ids=[str(x) for x in (data.get("tool_call_ids") or [])],
        )


def join_answer_segments(parts: Iterable[str]) -> str:
    """Join delivered segments into the logical answer text.

    Segments are the model's own text: never trimmed, rewritten or deduplicated.
    Between two non-empty segments there is always exactly one blank line
    (two newlines); markdown lists / code fences / tables / quotes therefore
    start on their own block.  Leading empty parts are skipped; a single part
    is returned verbatim.
    """
    out = ""
    for raw in parts:
        part = str(raw or "")
        if not part.strip():
            continue
        if not out:
            out = part
            continue
        trailing_newlines = len(out) - len(out.rstrip("\n"))
        need = max(0, 2 - trailing_newlines)
        out = out + ("\n" * need) + part
    return out


def logical_answer(
    *, answer_id: str, topic_id: str | None, delivery_epoch: int,
    segments: list[AnswerSegment], status: str,
) -> dict[str, Any]:
    """Serialize one logical answer (segments in delivery order)."""
    ordered = sorted(segments, key=lambda s: int(s.sequence))
    return {
        "answer_id": answer_id,
        "topic_id": topic_id,
        "delivery_epoch": int(delivery_epoch),
        "status": status,
        "content": join_answer_segments(s.content for s in ordered),
        "segments": [s.as_dict() for s in ordered],
    }


def answer_identity_fields(
    *, turn_id: str | None, delta_id: str,
    answer_id: str | None = None, topic_id: str | None = None,
    delivery_epoch: int = 1, segment_id: str | None = None,
    sequence: int = 0, protocol_version: int = 2,
) -> dict[str, Any]:
    """Additive identity fields carried by every ASSISTANT payload."""
    payload: dict[str, Any] = {
        "protocol_version": int(protocol_version),
        "segment_id": segment_id,
        "segment_seq": int(sequence),
        "answer_id": answer_id,
        "topic_id": topic_id,
        "delivery_epoch": int(delivery_epoch),
        "mode": "snapshot",
        "append": "",
    }
    if turn_id:
        payload["turn_id"] = turn_id
    return payload


def is_strict_prefix(prev: str, cur: str) -> bool:
    return len(cur) > len(prev) and cur.startswith(prev)


def incremental_append(prev: str | None, cur: str) -> str | None:
    """Return the strictly-new suffix when `prev` is a strict prefix of `cur`."""
    if prev is None or not is_strict_prefix(prev, cur):
        return None
    return cur[len(prev):]
