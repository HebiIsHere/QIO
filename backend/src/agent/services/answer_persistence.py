"""Phase 3C: orchestrator-side planning of logical answers to save (pure).

The loop returns TurnResult.answers (one entry per logical answer, contract §3).
This helper decides, per answer, WHICH authoritative message it becomes:

* primary answer (delivery_epoch 1, no parent): same answer_key as before:
  answer_key_for(turn_id, user_message_id=...) — old behavior unchanged;
* continuation answer (approved topic switch issued a NEW linked identity):
  answer_key_for(turn_id, operation_id=answer_id) with user_message_id=None
  (the old user message belongs to the source topic; attributing the target-topic
  answer to it would be rejected by save_normal_answer's attribution checks).

Only answers with delivered content are saved; content comes from the answer's
segments joined with exactly one blank line between segments (join_answer_segments,
never rewriting text inside a segment).  Answers are saved in creation order.
"""
from __future__ import annotations

from typing import Any

from agent.core.answer_segments import join_answer_segments
from agent.services.topic_recovery import answer_key_for


def _segment_text(seg: Any) -> str:
    if isinstance(seg, dict):
        return str(seg.get("content") or "")
    return str(getattr(seg, "content", "") or "")


def answer_content(answer: dict[str, Any]) -> str:
    """Joined text of one logical answer's delivered segments."""
    segments = answer.get("segments")
    if isinstance(segments, list) and segments:
        ordered = sorted(
            (s for s in segments if isinstance(s, dict)),
            key=lambda s: int(s.get("sequence") or 0),
        )
        joined = join_answer_segments(_segment_text(s) for s in ordered)
        if joined.strip():
            return joined
    return str(answer.get("content") or "")


def delivered_answers(result: Any) -> list[dict[str, Any]]:
    """TurnResult.answers entries that carry deliverable text (creation order)."""
    raw = getattr(result, "answers", None)
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        if not answer_content(item).strip():
            continue
        out.append(item)
    return out


def is_continuation_answer(turn_id: str, answer: dict[str, Any]) -> bool:
    """True when the answer is a NEW linked identity (not the primary answer)."""
    from agent.core.answer_segments import primary_answer_id
    from agent.core.turn import short_turn_id

    answer_id = str(answer.get("answer_id") or "")
    if answer.get("parent_answer_id") or answer.get("source_answer_id"):
        return True
    try:
        epoch = int(answer.get("delivery_epoch") or 1)
    except (TypeError, ValueError):
        epoch = 1
    if epoch > 1:
        return True
    primary = primary_answer_id(short_turn_id(str(turn_id or "")))
    return bool(answer_id) and answer_id != primary


def save_plan_for_answers(
    turn_id: str,
    *,
    user_message_id: str | None,
    answers: list[dict[str, Any]],
    default_topic_id: str | None = None,
) -> list[dict[str, Any]]:
    """Ordered save plan: [{answer, answer_id, answer_key, user_message_id, content}].

    Only PRIMARY answers keep the original user_message_id attribution.  If a
    continuation exists it is saved after the primary (creation order) and uses
    its own topic_id (target topic) with user_message_id=None.
    `default_topic_id` is used only when the loop did not record a topic_id on
    the answer (ordinary single-topic turns: the final bound topic).
    """
    plan: list[dict[str, Any]] = []
    for answer in answers:
        answer_id = str(answer.get("answer_id") or "")
        content = answer_content(answer)
        if not content.strip():
            continue
        continuation = is_continuation_answer(turn_id, answer)
        if continuation:
            key = answer_key_for(turn_id, user_message_id=None, operation_id=answer_id)
            bind_user_message = None
        else:
            key = answer_key_for(turn_id, user_message_id=user_message_id)
            bind_user_message = user_message_id
        plan.append(
            {
                "answer": answer,
                "answer_id": answer_id,
                "continuation": continuation,
                "answer_key": key,
                "user_message_id": bind_user_message,
                "topic_id": str(answer.get("topic_id") or default_topic_id or ""),
                "content": content,
            }
        )
    # Primary first, then continuations in delivery-epoch order (creation order).
    primary = [e for e in plan if not e["continuation"]]
    continuations = sorted(
        (e for e in plan if e["continuation"]),
        key=lambda e: int((e.get("answer") or {}).get("delivery_epoch") or 1),
    )
    return primary + continuations
