"""Phase 3C: lightweight, bounded staging of delivered logical answers.

Contract: docs/performance/phase3c-contract.md §6 (Lead-frozen).

A formal answer is delivered to the user the moment its segment is published, while
the turn may keep working (more tools, more segments, a confirmed topic switch, a
question pause).  The authoritative history is still plain `messages`:

* one assistant row per LOGICAL answer (old messages: exactly one row, one segment);
* `content` = join_answer_segments(segments); `answer_key` partial unique index is
  untouched (primary: answer_key_for(turn_id, user_message_id=...); continuation:
  answer_key_for(turn_id, operation_id=answer_id));
* the final write is done by the orchestrator via topic_recovery.save_normal_answer
  (which also ingests the final message into memory exactly once, and on failure
  writes the shared stash + a pending recovery record).  This module never writes
  `messages` and never calls a model.

What this store adds: a recoverable snapshot per logical answer (table
`answer_segments`, migration 95) so a process crash loses at most the last ~1.2 s of
streamed text (the LOOP throttles non-forced stages to >= 1.2 s and only on content
change; this store never sees per-character writes).  Rows are bounded (one row per
answer_key, `segments_json` only - no transcript / tool log / attachments / history),
idempotent (identical snapshot or a same-status terminal snapshot never issues a DB
write; stale snapshots never regress a newer row), and cheap (single-row UPSERT).

Design notes / honest boundaries
--------------------------------
* Store failure is never fatal to the turn: `stage` logs a warning, records the
  failure on the context (for trace / tests) and returns False.  The caller (loop)
  must not retry tools or call the model again because staging failed.  Final save
  failure recovery is unchanged (save_normal_answer stash + pending record).
* On a successful final save, `mark_answered` (called by topic_recovery in the SAME
  transaction as the message insert) marks the row `answered` and clears the staged
  content.  A crash during the final save leaves the staged row intact so the
  recovery path can still save it.
* Legacy messages without a snapshot read as a single segment (see
  `read_answer_segments`): `[one segment with delta_id/segment_id=None, sequence=1]`.
* The snapshot is NOT an authoritative final message and is never exposed as
  history; normal history reading is unchanged (one merged assistant message).
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Any

from agent.core.answer_segments import join_answer_segments
from agent.storage.db import transaction
from agent.services.topic_recovery import answer_key_for

logger = logging.getLogger(__name__)

#: Table written by migration 95 (Phase 3C).
ANSWER_SEGMENTS_TABLE = "answer_segments"
#: Terminal snapshot statuses (row is final; staged text may be cleared on save).
TERMINAL_STATUSES = frozenset({"complete", "stopped", "interrupted", "failed", "answered"})
#: All statuses accepted in a snapshot (rows the loop sends).
SNAPSHOT_STATUSES = frozenset(
    {"streaming", "sealed", "complete", "stopped", "interrupted", "failed"}
)
#: Column list read back into snapshot dicts.
_COLUMNS = (
    "answer_key, turn_id, user_message_id, topic_id, fragment_id, answer_id, "
    "delivery_epoch, parent_answer_id, from_topic_id, status, sequence, content, "
    "segments_json, first_staged_at, staged_at, updated_at, completed_at, "
    "completed_message_id"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _table_available(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (ANSWER_SEGMENTS_TABLE,),
        ).fetchone()
    except sqlite3.Error:  # noqa: BLE001 - unreadable schema is "not available"
        return False
    return row is not None


def _compact_segment(seg: dict[str, Any]) -> dict[str, Any]:
    """Keep only the small, JSON-safe identity / text fields of one segment.

    No media parts, no tool outputs, no source attachments: a segment is text plus
    its stable identity (segment_id == delta_id, sequence, answer_id, topic_id,
    delivery_epoch, status, tool_call_ids).  Unknown extra keys are dropped so the
    stored row stays small and predictable.
    """
    out: dict[str, Any] = {}
    for key in (
        "segment_id",
        "delta_id",
        "answer_id",
        "sequence",
        "topic_id",
        "delivery_epoch",
        "status",
        "created_at",
        "tool_call_ids",
        "evidence",
    ):
        if key in seg and seg[key] is not None:
            value = seg[key]
            if key == "tool_call_ids":
                out[key] = [str(x) for x in (value or [])][:64]
            elif key == "sequence":
                try:
                    out[key] = int(value)
                except (TypeError, ValueError):
                    out[key] = 0
            elif key == "delivery_epoch":
                try:
                    out[key] = int(value)
                except (TypeError, ValueError):
                    out[key] = 1
            else:
                out[key] = str(value)
    # Text last so map/JSON consumers see identity first; never altered.
    out["content"] = str(seg.get("content") or "")
    return out


#: Business delivery statuses of a saved formal answer (NOT the staging status).
DELIVERY_STATUSES = ("complete", "stopped", "failed", "interrupted", "paused")
#: Key inside messages.raw carrying the compact saved-answer segment metadata.
ANSWER_METADATA_KEY = "answer_segments"


def _range_segments_on_final_content(
    content: str, segments: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], int, int]]:
    """Exact Python str ranges (half-open) of delivered segments on the final content.

    Mirrors join_answer_segments byte-for-character (CJK / emoji are single Python
    characters; consecutive newlines / blank lines inside a segment are untouched).
    Returns [] when the segment texts do not reproduce the saved content exactly.
    """
    ordered = sorted(
        (s for s in segments if isinstance(s, dict)),
        key=lambda s: int(s.get("sequence") or 0),
    )
    out = ""
    ranges: list[tuple[dict[str, Any], int, int]] = []
    for seg in ordered:
        part = str(seg.get("content") or "")
        if not part.strip():
            continue
        if not out:
            out = part
            start = 0
        else:
            trailing_newlines = len(out) - len(out.rstrip("\n"))
            out = out + ("\n" * max(0, 2 - trailing_newlines)) + part
            start = len(out) - len(part)
        ranges.append((seg, start, len(out)))
    if out != str(content or ""):
        return []
    return ranges


def _compact_saved_segment(
    seg: dict[str, Any],
    *,
    start_offset: int,
    end_offset: int,
    defaults: dict[str, Any] | None = None,
    default_status: str = "complete",
    delivery_status: str = "complete",
) -> dict[str, Any]:
    """Compact, content-free metadata of one formally saved segment."""
    defaults = defaults or {}
    out: dict[str, Any] = {}
    segment_id = seg.get("segment_id") or seg.get("delta_id")
    delta_id = seg.get("delta_id") or seg.get("segment_id")
    if segment_id:
        out["segment_id"] = str(segment_id)
    if delta_id:
        out["delta_id"] = str(delta_id)
    answer_id = seg.get("answer_id") or defaults.get("answer_id") or ""
    if answer_id:
        out["answer_id"] = str(answer_id)
    try:
        out["sequence"] = int(seg.get("sequence") or 0)
    except (TypeError, ValueError):
        out["sequence"] = 0
    topic_id = seg.get("topic_id")
    if topic_id is None:
        topic_id = defaults.get("topic_id")
    if topic_id is not None:
        out["topic_id"] = str(topic_id)
    try:
        out["delivery_epoch"] = int(
            seg.get("delivery_epoch") or defaults.get("delivery_epoch") or 1
        )
    except (TypeError, ValueError):
        out["delivery_epoch"] = 1
    business = str(delivery_status or "complete")
    seg_status = str(seg.get("status") or default_status or "complete")
    if business == "paused" and seg_status in ("streaming", "sealed", "paused", "complete", ""):
        # Loop keeps the unfinished segment lifecycle fact `sealed`; the business
        # fact paused lives in delivery_status (top-level metadata + per segment).
        seg_status = "sealed"
    elif business in ("stopped", "failed", "interrupted") and seg_status in (
        "streaming",
        "sealed",
        "complete",
        "",
    ):
        # Never advertise a segment as complete when the final delivery fact is
        # not complete (stopped / failed / interrupted / not-proven-complete).
        seg_status = business
    out["status"] = seg_status
    out["tool_call_ids"] = [
        str(x) for x in (seg.get("tool_call_ids") or [])
    ][:64]
    out["delivery_status"] = business
    out["start_offset"] = int(start_offset)
    out["end_offset"] = int(end_offset)
    return out


def _effective_delivery_status(
    delivery_status: str | None,
    answer_status: str | None,
    segments: list[dict[str, Any]],
) -> str:
    explicit = str(delivery_status or "").strip().lower()
    answer = str(answer_status or "").strip().lower()
    segment_statuses = {
        str(seg.get("status") or "").strip().lower()
        for seg in segments
        if isinstance(seg, dict)
    }
    if explicit == "paused":
        return "paused"
    if explicit in ("failed", "interrupted", "stopped"):
        # The caller's real terminal fact wins over an earlier sealed segment.
        return explicit
    if explicit == "complete":
        return "complete"
    all_statuses = segment_statuses | ({answer} if answer else set())
    for status in ("failed", "interrupted", "stopped"):
        if status in all_statuses:
            return status
    if "paused" in all_statuses:
        # Only an explicit paused delivery fact (caller / stage status paused) is
        # preserved; a lifecycle `sealed` alone never proves the turn was paused.
        return "paused"
    if "complete" in all_statuses and not segment_statuses <= {"complete"}:
        # mixed / conflicting statuses: report the non-complete part.
        return "interrupted"
    if "complete" in all_statuses:
        return "complete"
    # streaming / sealed / unknown: never claim a completed delivery for text
    # that was only staged, never formally saved as complete.
    return "interrupted"


def build_saved_answer_metadata(
    logical_answer: dict[str, Any] | None,
    *,
    content: str,
    delivery_status: str | None = None,
    default_topic_id: str = "",
    default_answer_id: str = "",
    default_delivery_epoch: int = 1,
) -> dict[str, Any] | None:
    """Build compact saved-answer metadata for messages.raw['answer_segments'].

    NO body copy: each segment stores only identity/range/order/status/topic/
    tool_call_ids. Ranges are exact half-open Python str indices on `content`,
    the actual final merged message body. Returns None for old callers without
    logical-answer metadata and when segment texts do not reproduce `content`.
    """
    if not isinstance(logical_answer, dict):
        return None
    raw_segments = logical_answer.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        return None
    ranges = _range_segments_on_final_content(str(content or ""), raw_segments)
    if not ranges:
        return None
    answer_id = str(logical_answer.get("answer_id") or default_answer_id or "")
    topic_id = logical_answer.get("topic_id")
    if topic_id is None:
        topic_id = default_topic_id
    topic_id = str(topic_id or "")
    try:
        epoch = int(logical_answer.get("delivery_epoch") or default_delivery_epoch or 1)
    except (TypeError, ValueError):
        epoch = 1
    answer_status = str(logical_answer.get("status") or "")
    effective = _effective_delivery_status(
        delivery_status, answer_status, [seg for seg, _s, _e in ranges]
    )
    defaults = {"answer_id": answer_id, "topic_id": topic_id, "delivery_epoch": epoch}
    metadata_segments: list[dict[str, Any]] = []
    for seg, start, end in ranges:
        default_seg_status = effective
        if effective == "paused":
            # Keep the loop's own segment status (normally `sealed`); the business
            # delivery status `paused` is carried separately in delivery_status.
            default_seg_status = "sealed"
        metadata_segments.append(
            _compact_saved_segment(
                seg,
                start_offset=start,
                end_offset=end,
                defaults=defaults,
                default_status=default_seg_status,
                delivery_status=effective,
            )
        )
    return {
        "protocol_version": 2,
        "answer_id": answer_id,
        "topic_id": topic_id,
        "delivery_epoch": epoch,
        "delivery_status": effective,
        "segments": metadata_segments,
    }


def merge_raw_answer_metadata(
    raw: dict[str, Any] | None, metadata: dict[str, Any] | None
) -> dict[str, Any]:
    """Return a new messages.raw dict preserving verification facts + metadata."""
    payload: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    if metadata:
        payload[ANSWER_METADATA_KEY] = metadata
    return payload


def metadata_only_from_staged(
    staged: dict[str, Any],
    *,
    final_content: str,
    delivery_status: str | None = None,
) -> list[dict[str, Any]] | None:
    """Metadata-only list for an answered staging row (no body copy)."""
    raw_segments = None
    if isinstance(staged.get("segments_json"), str):
        try:
            raw_segments = json.loads(staged.get("segments_json") or "[]")
        except (TypeError, ValueError):
            raw_segments = None
    if raw_segments is None and isinstance(staged.get("segments"), list):
        raw_segments = staged.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        return None
    logical = {
        "answer_id": staged.get("answer_id") or "",
        "topic_id": staged.get("topic_id") or "",
        "delivery_epoch": staged.get("delivery_epoch") or 1,
        "status": staged.get("status") or "",
        "segments": [s for s in raw_segments if isinstance(s, dict)],
    }
    meta = build_saved_answer_metadata(
        logical,
        content=str(final_content or ""),
        delivery_status=delivery_status,
        default_topic_id=str(staged.get("topic_id") or ""),
        default_answer_id=str(staged.get("answer_id") or ""),
        default_delivery_epoch=int(staged.get("delivery_epoch") or 1),
    )
    if meta is None:
        return None
    return list(meta.get("segments") or [])


def saved_answer_metadata_from_staged_row(
    staged: dict[str, Any], *, final_content: str, delivery_status: str | None = None
) -> dict[str, Any] | None:
    """Build saved-answer metadata from a staged snapshot row (no body kept).

    Used when a direct save has no explicit logical-answer argument but a
    staging row exists: metadata still survives into the saved message.  Returns
    None if staged segment texts do not reproduce `final_content` exactly.
    """
    meta_segments = metadata_only_from_staged(
        staged, final_content=str(final_content or ""), delivery_status=delivery_status
    )
    if not meta_segments:
        return None
    status = str((meta_segments[0] or {}).get("delivery_status") or "interrupted")
    return {
        "protocol_version": 2,
        "answer_id": str(staged.get("answer_id") or ""),
        "topic_id": str(staged.get("topic_id") or ""),
        "delivery_epoch": int(staged.get("delivery_epoch") or 1),
        "delivery_status": status,
        "segments": list(meta_segments),
    }


def saved_metadata_segments(raw: Any) -> dict[str, Any] | None:
    """Parse messages.raw -> answer_segments dict (dict or bare segment list)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, dict):
        return None
    meta = raw.get(ANSWER_METADATA_KEY)
    if isinstance(meta, dict) and isinstance(meta.get("segments"), list):
        return meta
    if isinstance(meta, list) and meta:
        return {"segments": meta}
    return None


def _normalize_segments(
    answer: dict[str, Any], *, answer_id: str, topic_id: str | None, epoch: int, status: str
) -> list[dict[str, Any]]:
    segments = answer.get("segments")
    if isinstance(segments, list):
        cleaned = [_compact_segment(s) for s in segments if isinstance(s, dict)]
        cleaned = [s for s in cleaned if str(s.get("content") or "").strip()]
        if cleaned:
            for index, seg in enumerate(cleaned, start=1):
                seg.setdefault("answer_id", answer_id)
                seg.setdefault("topic_id", topic_id)
                seg.setdefault("delivery_epoch", epoch)
                seg.setdefault("sequence", index)
                if not seg.get("segment_id") and seg.get("delta_id"):
                    seg["segment_id"] = seg["delta_id"]
                if not seg.get("delta_id") and seg.get("segment_id"):
                    seg["delta_id"] = seg["segment_id"]
                if not seg.get("status"):
                    seg["status"] = status
            cleaned.sort(key=lambda s: int(s.get("sequence") or 0))
            return cleaned
    # Fallback: a logical answer with only merged content (no segment list).
    text = str(answer.get("content") or "")
    if not text.strip():
        return []
    return [
        {
            "segment_id": None,
            "delta_id": None,
            "answer_id": answer_id,
            "sequence": 1,
            "topic_id": topic_id,
            "content": text,
            "status": status,
            "delivery_epoch": epoch,
            "created_at": "",
            "tool_call_ids": [],
        }
    ]


def _row_to_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    try:
        segments = json.loads(row["segments_json"] or "[]")
    except (TypeError, ValueError):
        segments = []
    return {
        "answer_key": str(row["answer_key"] or ""),
        "turn_id": str(row["turn_id"] or ""),
        "user_message_id": row["user_message_id"],
        "topic_id": str(row["topic_id"] or ""),
        "fragment_id": row["fragment_id"],
        "answer_id": str(row["answer_id"] or ""),
        "delivery_epoch": int(row["delivery_epoch"] or 1),
        "parent_answer_id": str(row["parent_answer_id"] or ""),
        "from_topic_id": str(row["from_topic_id"] or ""),
        "status": str(row["status"] or "streaming"),
        "sequence": int(row["sequence"] or 0),
        "content": str(row["content"] or ""),
        "segments": segments if isinstance(segments, list) else [],
        "first_staged_at": str(row["first_staged_at"] or ""),
        "staged_at": str(row["staged_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
        "completed_at": row["completed_at"],
        "completed_message_id": row["completed_message_id"],
    }


def _status_rank(status: str) -> int:
    """Terminal snapshots must never be regressed to streaming by a late stage."""
    status = str(status or "")
    if status in TERMINAL_STATUSES:
        return 2
    if status == "sealed":
        return 1
    return 0


class AnswerSegmentStore:
    """Per-answer staging snapshots + read helpers (Phase 3C contract §6)."""

    def __init__(self, app: Any, ctx: Any = None) -> None:
        self.app = app
        self.ctx = ctx
        # Most recent store failure recorded on this instance (observability/tests).
        self.last_error: str | None = None
        # Number of actual DB write statements issued by this instance (tests / perf).
        self.writes = 0

    # -- plumbing -----------------------------------------------------------

    def _conn(self) -> sqlite3.Connection | None:
        for candidate in (self.app, getattr(self.app, "app", None), getattr(self.ctx, "app", None)):
            if candidate is None:
                continue
            conn = getattr(candidate, "conn", None)
            if isinstance(conn, sqlite3.Connection):
                return conn
        return None

    def _record_failure(self, action: str, exc: BaseException) -> None:
        try:
            from agent.trace.redact import sanitize_error_text
        except Exception:  # noqa: BLE001 - redactor unavailable: never log raw error
            sanitize_error_text = lambda s: ""  # noqa: E731

        detail = sanitize_error_text(str(exc)) or type(exc).__name__
        self.last_error = f"{action}: {detail}"[:400]
        logger.warning(
            "answer segment store %s failed (turn=%s): %s",
            action,
            getattr(self.ctx, "turn_id", "") or "",
            self.last_error,
        )
        ctx = self.ctx
        try:
            if ctx is not None:
                setattr(ctx, "answer_store_last_error", self.last_error)
                stages = []
                write = getattr(getattr(ctx, "trace", None), "write", None)
                if callable(write):
                    write("answer_store_failed", self.last_error[:200])
        except Exception:  # noqa: BLE001 - recording a failure must never raise to loop
            pass

    # -- write path: idempotent, bounded, one row per logical answer ----------

    async def stage(
        self,
        *,
        turn_id: str,
        user_message_id: str | None = None,
        answers: list[dict],
        status: str = "streaming",
        force: bool = False,
    ) -> bool:
        """Persist a compact snapshot per logical answer.

        Returns True when the call completed successfully (rows written or already
        equal / terminal); False when the store failed or the table is unavailable.
        Never raises for storage failures (loop must not crash or re-run tools).

        `force` is accepted for interface parity with the loop throttle (the loop
        decides when to call); it does not change semantics here except that a
        forced terminal status is written even when content is unchanged.
        """
        del force  # throttling / forcing is the loop's job (contract §6)
        status = str(status or "streaming")
        turn = str(turn_id or "")
        try:
            conn = self._conn()
            if conn is None:
                raise RuntimeError("没有可用的数据库连接")
            if not _table_available(conn):
                raise RuntimeError("answer_segments 表不可用")
            if not isinstance(answers, (list, tuple)) or not answers:
                return True
            now = _now_iso()
            for raw in answers:
                if not isinstance(raw, dict):
                    continue
                answer_id = str(raw.get("answer_id") or "")
                if not answer_id:
                    # Old-style single answer without logical identity: derive the
                    # primary identity from the turn (never the content).
                    from agent.core.turn import short_turn_id

                    answer_id = f"ans_{short_turn_id(turn)}"
                epoch = int(raw.get("delivery_epoch") or 1)
                topic_id = raw.get("topic_id")
                topic_id = str(topic_id) if topic_id else ""
                # Answer status: per-answer status from the loop; the ACTIVE answer's
                # status is the stage `status` argument (contract §6 / A's message).
                answer_status = str(raw.get("status") or status or "streaming")
                if (
                    str(status or "").strip().lower() == "paused"
                    and answer_status.strip().lower() in ("sealed", "complete", "paused", "")
                ):
                    # A caller that preserves the business fact `paused` at stage time
                    # (including paused-for-questions) must not lose it to `sealed`.
                    answer_status = "paused"
                segments = _normalize_segments(
                    raw,
                    answer_id=answer_id,
                    topic_id=topic_id,
                    epoch=epoch,
                    status=answer_status,
                )
                # Phase 3C R3: preserve the loop's real business delivery fact on the
                # staging snapshot. `status` above stays the snapshot lifecycle value
                # (streaming / sealed / complete / stopped / interrupted / failed);
                # a paused delivery is `sealed` on the wire -> normalized to `paused`
                # here so a crash preserves that it was paused, not completed.
                for _seg in segments:
                    _seg_status = str(_seg.get("status") or "").strip().lower()
                    if answer_status == "paused" or _seg_status == "paused":
                        # Segment lifecycle stays what the loop delivered (`sealed`
                        # for a paused turn); paused is the business delivery fact.
                        if _seg_status in ("sealed", "complete", "paused", ""):
                            _seg["status"] = "sealed"
                        _seg["delivery_status"] = "paused"
                    else:
                        _seg["delivery_status"] = answer_status
                # Save key: primary uses the original user message; continuation
                # answers use their stable answer_id as operation_id (distinct keys).
                # Primary (epoch 1, no parent): same key as save_normal_answer's
                # user_message_id branch; continuation (epoch > 1 / parent): the
                # stable answer_id as operation_id (distinct, never moving the
                # primary key of the old answer).
                parent_answer = str(
                    raw.get("parent_answer_id") or raw.get("source_answer_id") or ""
                )
                own_key = answer_key_for(turn, operation_id=answer_id)
                primary_key = answer_key_for(turn, user_message_id=user_message_id)
                key = own_key if (epoch > 1 or parent_answer) else primary_key
                content = join_answer_segments(s.get("content") or "" for s in segments)
                if not content.strip() and answer_status not in TERMINAL_STATUSES:
                    # Nothing delivered yet: do not create empty streaming rows.
                    continue
                parent = str(raw.get("parent_answer_id") or raw.get("source_answer_id") or "")
                from_topic = str(raw.get("from_topic_id") or "")
                # Continuation answers are a NEW logical answer: they never claim the
                # original user message (their key uses operation_id=answer_id).
                row_user_message = None if (epoch > 1 or parent_answer) else user_message_id
                self._upsert_row(
                    conn,
                    answer_key=key,
                    turn_id=turn,
                    user_message_id=row_user_message,
                    topic_id=topic_id,
                    answer_id=answer_id,
                    epoch=epoch,
                    parent_answer_id=parent,
                    from_topic_id=from_topic,
                    status=answer_status,
                    content=content,
                    segments=segments,
                    now=now,
                )
            return True
        except Exception as exc:  # noqa: BLE001 - store failure must not crash the loop
            self._record_failure("stage", exc)
            return False

    def _upsert_row(
        self,
        conn: sqlite3.Connection,
        *,
        answer_key: str,
        turn_id: str,
        user_message_id: str | None,
        topic_id: str,
        answer_id: str,
        epoch: int,
        parent_answer_id: str,
        from_topic_id: str,
        status: str,
        content: str,
        segments: list[dict],
        now: str,
    ) -> bool:
        segments_json = json.dumps(segments, ensure_ascii=False, separators=(",", ":"))
        max_seq = max((int(s.get("sequence") or 0) for s in segments), default=0)
        sequence = max_seq + (1 if status in TERMINAL_STATUSES else 0)
        with transaction(conn):
            existing = conn.execute(
                f"SELECT {_COLUMNS} FROM {ANSWER_SEGMENTS_TABLE} WHERE answer_key = ?",
                (str(answer_key),),
            ).fetchone()
            if existing is not None:
                current = _row_to_snapshot(existing)
                # Completed (answered) rows are immutable audit facts: never re-stage.
                if str(current.get("status") or "") == "answered" or current.get(
                    "completed_at"
                ):
                    return False
                # Idempotent retry: identical snapshot -> no DB write at all.
                if (
                    current["status"] == status
                    and int(current.get("sequence") or 0) == sequence
                    and int(current.get("delivery_epoch") or 1) == int(epoch)
                    and str(current.get("answer_id") or "") == answer_id
                    and str(current.get("topic_id") or "") == str(topic_id or "")
                    and str(current.get("parent_answer_id") or "") == parent_answer_id
                    and current.get("segments") == segments
                    and str(current.get("user_message_id") or "")
                    == str(user_message_id or "")
                ):
                    return False
                # A same-status terminal snapshot is final: late duplicates no-op.
                if (
                    current["status"] in TERMINAL_STATUSES
                    and current["status"] == status
                    and str(current.get("content") or "") == content
                    and int(current.get("delivery_epoch") or 1) == int(epoch)
                    and str(current.get("answer_id") or "") == answer_id
                ):
                    return False
                # Never regress a terminal row to non-terminal (late old-epoch write).
                if current["status"] in TERMINAL_STATUSES and status not in TERMINAL_STATUSES:
                    # An answer intentionally progressing to a NEW delivery epoch
                    # (approved topic-switch continuation) is not a late old write.
                    if not (
                        current["answer_id"] != answer_id
                        and int(epoch) > int(current.get("delivery_epoch") or 1)
                    ):
                        return False
                # Optimistic concurrency: an older epoch/snapshot never overwrites a
                # newer one (e.g. late old-topic stage after continuation).
                if int(current.get("delivery_epoch") or 1) > int(epoch):
                    return False
                if (
                    int(current.get("delivery_epoch") or 1) == int(epoch)
                    and int(current.get("sequence") or 0) > sequence
                ):
                    return False
                cursor = conn.execute(
                    f"UPDATE {ANSWER_SEGMENTS_TABLE} SET turn_id = ?, user_message_id = ?, "
                    "topic_id = ?, answer_id = ?, delivery_epoch = ?, parent_answer_id = ?, "
                    "from_topic_id = ?, status = ?, sequence = ?, content = ?, segments_json = ?, "
                    "staged_at = ?, updated_at = ? WHERE answer_key = ?",
                    (
                        turn_id,
                        user_message_id,
                        str(topic_id or ""),
                        answer_id,
                        int(epoch),
                        parent_answer_id,
                        from_topic_id,
                        status,
                        sequence,
                        content,
                        segments_json,
                        now,
                        now,
                        str(answer_key),
                    ),
                )
                self.writes += 1 if cursor.rowcount else 0
                return bool(cursor.rowcount)
            conn.execute(
                f"INSERT INTO {ANSWER_SEGMENTS_TABLE} (answer_key, turn_id, user_message_id, "
                "topic_id, fragment_id, answer_id, delivery_epoch, parent_answer_id, "
                "from_topic_id, status, sequence, content, segments_json, first_staged_at, "
                "staged_at, updated_at) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(answer_key),
                    turn_id,
                    user_message_id,
                    str(topic_id or ""),
                    answer_id,
                    int(epoch),
                    parent_answer_id,
                    from_topic_id,
                    status,
                    sequence,
                    content,
                    segments_json,
                    now,
                    now,
                    now,
                ),
            )
            self.writes += 1
            return True

    async def seal(self, *, answers: list[dict], status: str = "sealed", **ids: Any) -> bool:
        """Alias of a forced stage (contract §6: seal == forced stage)."""
        kwargs: dict[str, Any] = {"answers": answers, "status": status, "force": True}
        kwargs.update(ids)
        kwargs.setdefault("turn_id", ids.get("turn_id") or getattr(self.ctx, "turn_id", "") or "")
        return await self.stage(**kwargs)

    async def mark_continuation(
        self,
        *,
        turn_id: str,
        target_answer_id: str,
        target_topic_id: str,
        source_answer_id: str,
        epoch: int,
        from_topic_id: str = "",
    ) -> bool:
        """Record parent/continuation metadata on the new linked answer row.

        The old answer row stays under its original answer_key / topic / epoch; the
        new continuation row carries parent_answer_id + from_topic_id for restart
        recovery.  Never copies history, media or memories.
        """
        try:
            conn = self._conn()
            if conn is None or not _table_available(conn):
                return False
            now = _now_iso()
            key = answer_key_for(str(turn_id or ""), operation_id=str(target_answer_id or ""))
            with transaction(conn):
                existing = conn.execute(
                    f"SELECT answer_key FROM {ANSWER_SEGMENTS_TABLE} WHERE answer_key = ?",
                    (key,),
                ).fetchone()
                if existing is not None:
                    return True  # idempotent
                conn.execute(
                    f"INSERT INTO {ANSWER_SEGMENTS_TABLE} (answer_key, turn_id, topic_id, "
                    "answer_id, delivery_epoch, parent_answer_id, from_topic_id, status, "
                    "sequence, content, segments_json, first_staged_at, staged_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'streaming', 0, '', '[]', '', '', ?)",
                    (
                        key,
                        str(turn_id or ""),
                        str(target_topic_id or ""),
                        str(target_answer_id or ""),
                        int(epoch),
                        str(source_answer_id or ""),
                        str(from_topic_id or ""),
                        now,
                    ),
                )
            self.writes += 1
            return True
        except Exception as exc:  # noqa: BLE001
            self._record_failure("mark_continuation", exc)
            return False

    # -- final-save handshake (called inside save_normal_answer's transaction) --

    def mark_answered_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        answer_key: str,
        message_id: str,
    ) -> bool:
        """Mark the staged row answered and clear staged text (same transaction).

        Delegates to the module-level helper (topic_recovery calls that directly
        inside its save transaction; see mark_answer_segments_answered).
        """
        return mark_answer_segments_answered(
            conn, answer_key=answer_key, message_id=message_id
        )

    # -- read helpers (tests / recovery) ------------------------------------

    def get(self, *, turn_id: str, answer_id: str | None = None, user_message_id: str | None = None, answer_key: str | None = None) -> dict[str, Any] | None:
        """Read one staged snapshot by explicit key or identity (None if absent)."""
        try:
            conn = self._conn()
            if conn is None or not _table_available(conn):
                return None
            if answer_key:
                key = str(answer_key)
            elif answer_id:
                answer_id = str(answer_id)
                if answer_id == f"ans_{short_id(turn_id)}":
                    key = answer_key_for(str(turn_id or ""), user_message_id=user_message_id)
                else:
                    key = answer_key_for(str(turn_id or ""), operation_id=answer_id)
            elif user_message_id:
                key = answer_key_for(str(turn_id or ""), user_message_id=str(user_message_id))
            else:
                key = answer_key_for(str(turn_id or ""), user_message_id=None)
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM {ANSWER_SEGMENTS_TABLE} WHERE answer_key = ?",
                (key,),
            ).fetchone()
            return _row_to_snapshot(row) if row is not None else None
        except Exception:  # noqa: BLE001
            logger.warning("answer_segments: read failed", exc_info=True)
            return None

    def list_for_turn(self, turn_id: str) -> list[dict[str, Any]]:
        """All snapshots of a turn in delivery order (epoch, first staged at)."""
        try:
            conn = self._conn()
            if conn is None or not _table_available(conn):
                return []
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM {ANSWER_SEGMENTS_TABLE} WHERE turn_id = ? "
                "ORDER BY delivery_epoch ASC, first_staged_at ASC, answer_key ASC",
                (str(turn_id or ""),),
            ).fetchall()
            return [_row_to_snapshot(r) for r in rows]
        except Exception:  # noqa: BLE001
            logger.warning("answer_segments: list failed", exc_info=True)
            return []


# Re-exported module-level helpers (usable by tests / recovery without an app).
def _saved_segments_from_metadata(
    metadata: dict[str, Any] | None,
    *,
    content: str,
    message_id: str,
    created_at: str = "",
) -> list[dict[str, Any]]:
    """Slice saved segments out of the final message content using stored ranges.

    Only identity/range metadata is stored; the authoritative body is the formal
    `messages.content` row.  If the ranges do not reconstruct that exact body,
    fall back to the legacy single segment (never fabricate / duplicate text).
    """
    if not isinstance(metadata, dict):
        return []
    raw_segments = [s for s in (metadata.get("segments") or []) if isinstance(s, dict)]
    if not raw_segments:
        return []
    raw_segments.sort(key=lambda s: int(s.get("sequence") or 0))
    text = str(content or "")
    pieces: list[str] = []
    out: list[dict[str, Any]] = []
    delivery_status = str(metadata.get("delivery_status") or "")
    for seg in raw_segments:
        try:
            start = int(seg.get("start_offset"))
            end = int(seg.get("end_offset"))
        except (TypeError, ValueError):
            return []
        if start < 0 or end < start or end > len(text):
            return []
        part = text[start:end]
        if not part.strip():
            return []
        pieces.append(part)
        status = str(seg.get("status") or delivery_status or "complete")
        out.append(
            {
                "segment_id": seg.get("segment_id"),
                "delta_id": seg.get("delta_id") or seg.get("segment_id"),
                "answer_id": metadata.get("answer_id") or seg.get("answer_id"),
                "sequence": int(seg.get("sequence") or 0),
                "topic_id": seg.get("topic_id", metadata.get("topic_id")),
                "content": part,
                "status": status,
                "delivery_epoch": int(
                    seg.get("delivery_epoch") or metadata.get("delivery_epoch") or 1
                ),
                "tool_call_ids": [str(x) for x in (seg.get("tool_call_ids") or [])],
                "message_id": str(message_id),
                "created_at": str(created_at or ""),
                "legacy": False,
                "delivery_status": delivery_status or None,
                "start_offset": start,
                "end_offset": end,
            }
        )
    if join_answer_segments(pieces) != text:
        return []
    return out


def read_answer_segments(
    conn: sqlite3.Connection,
    *,
    message_id: str | None = None,
    turn_id: str | None = None,
    answer_id: str | None = None,
    user_message_id: str | None = None,
) -> list[dict[str, Any]]:
    """Read segments for one logical answer, preferring saved metadata.

    * A delivered formal `messages` row whose `raw['answer_segments']` carries
      compact saved metadata returns its segments (identity / order / status /
      topic / tool_call_ids) with content sliced from that row's own `content`
      at the stored exact Python str ranges.  The body is never duplicated in
      metadata.
    * A delivered formal row without metadata preceded by an `answered`
      staging row (bound by `completed_message_id`) uses that row's metadata-only
      `segments_json` the same way.
    * A not-yet-saved staging snapshot (`answer_segments.status != 'answered'`)
      returns the staged delivered segments as before (recovery reads it).
    * Old messages without any segment metadata fall back to ONE legacy segment
      with delta_id/segment_id None and sequence 1 (whole body untouched).
    * Unknown / absent -> [].
    """
    metadata: dict[str, Any] | None = None
    snapshot = None
    message_row = None
    try:
        if message_id:
            message_row = conn.execute(
                "SELECT id, content, raw, turn_id, answer_key, created_at FROM messages WHERE id = ?",
                (str(message_id),),
            ).fetchone()
        if message_row is None and turn_id and user_message_id:
            message_row = conn.execute(
                "SELECT id, content, raw, turn_id, answer_key, created_at FROM messages "
                "WHERE answer_key = ? LIMIT 1",
                (answer_key_for(str(turn_id), user_message_id=str(user_message_id)),),
            ).fetchone()
        elif message_row is None and turn_id and answer_id:
            message_row = conn.execute(
                "SELECT id, content, raw, turn_id, answer_key, created_at FROM messages "
                "WHERE answer_key = ? LIMIT 1",
                (answer_key_for(str(turn_id), operation_id=str(answer_id)),),
            ).fetchone()
        if message_row is not None:
            metadata = saved_metadata_segments(message_row["raw"])
            if metadata is not None:
                saved = _saved_segments_from_metadata(
                    metadata,
                    content=str(message_row["content"] or ""),
                    message_id=str(message_row["id"]),
                    created_at=str(message_row["created_at"] or ""),
                )
                if saved:
                    return saved
    except Exception:  # noqa: BLE001 - read helper tolerates half-migrated DBs
        logger.warning("answer_segments: saved metadata read failed", exc_info=True)
    try:
        if _table_available(conn):
            if message_row is not None and message_row["answer_key"]:
                snapshot = conn.execute(
                    f"SELECT {_COLUMNS} FROM {ANSWER_SEGMENTS_TABLE} WHERE answer_key = ?",
                    (str(message_row["answer_key"]),),
                ).fetchone()
            if snapshot is None and turn_id and answer_id:
                snapshot = conn.execute(
                    f"SELECT {_COLUMNS} FROM {ANSWER_SEGMENTS_TABLE} WHERE answer_key = ?",
                    (answer_key_for(str(turn_id), operation_id=str(answer_id)),),
                ).fetchone()
            if snapshot is None and turn_id and user_message_id:
                snapshot = conn.execute(
                    f"SELECT {_COLUMNS} FROM {ANSWER_SEGMENTS_TABLE} WHERE answer_key = ?",
                    (answer_key_for(str(turn_id), user_message_id=str(user_message_id)),),
                ).fetchone()
            if snapshot is not None:
                snap = _row_to_snapshot(snapshot)
                if snap.get("status") != "answered" and snap.get("segments"):
                    return snap["segments"]
                if (
                    snap.get("status") == "answered"
                    and message_row is not None
                    and str(snap.get("completed_message_id") or "")
                    == str(message_row["id"])
                    and snap.get("segments")
                ):
                    saved = _saved_segments_from_metadata(
                        {"segments": snap["segments"]},
                        content=str(message_row["content"] or ""),
                        message_id=str(message_row["id"]),
                        created_at=str(message_row["created_at"] or ""),
                    )
                    if saved:
                        return saved
        if snapshot is not None and message_row is None:
            snap = _row_to_snapshot(snapshot)
            if snap.get("status") != "answered" and snap.get("segments"):
                return snap["segments"]
    except Exception:  # noqa: BLE001 - read helper tolerates half-migrated DBs
        logger.warning("answer_segments: snapshot read failed", exc_info=True)
    # Legacy old message without metadata: one assistant message, merged content.
    if message_row is not None and not str(message_row["content"] or "").strip():
        message_row = None
    out: list[dict[str, Any]] = []
    if message_row is not None:
        out.append(
            {
                "segment_id": None,
                "delta_id": None,
                "answer_id": None,
                "sequence": 1,
                "topic_id": None,
                "content": str(message_row["content"] or ""),
                "status": "complete",
                "delivery_epoch": 1,
                "tool_call_ids": [],
                "message_id": str(message_row["id"]),
                "created_at": str(message_row["created_at"] or ""),
                "legacy": True,
            }
        )
    return out


def mark_answer_segments_answered(
    conn: sqlite3.Connection,
    *,
    answer_key: str,
    message_id: str,
    delivery_status: str | None = None,
    content: str | None = None,
) -> bool:
    """Inside the caller's transaction: mark the staged row answered + clear text.

    The answered row keeps only compact metadata (identity / range / order /
    status / topic / tool_call_ids) in `segments_json`; `content` is always
    cleared.  An already-answered row is immutable (idempotent retry).  Never
    raises to the caller: no staged row / missing table is a no-op, the saved
    formal message stays authoritative.
    """
    try:
        if not _table_available(conn):
            return False
        existing = conn.execute(
            f"SELECT {_COLUMNS} FROM {ANSWER_SEGMENTS_TABLE} WHERE answer_key = ?",
            (str(answer_key),),
        ).fetchone()
        if existing is None:
            return False
        current = _row_to_snapshot(existing)
        if current.get("status") == "answered" or current.get("completed_at"):
            return bool(current.get("completed_at"))
        if delivery_status is None:
            # Preserve a surviving non-complete snapshot fact (stopped/failed/
            # interrupted/paused) when the caller has no explicit business status.
            delivery_status = str(current.get("status") or "")
        final_content = content
        if final_content is None:
            row = conn.execute(
                "SELECT content FROM messages WHERE id = ?", (str(message_id or ""),)
            ).fetchone()
            final_content = str(row["content"] or "") if row is not None else ""
        meta_segments = metadata_only_from_staged(
            current, final_content=str(final_content or ""), delivery_status=delivery_status
        )
        now = _now_iso()
        cursor = conn.execute(
            f"UPDATE {ANSWER_SEGMENTS_TABLE} SET status = 'answered', content = '', "
            "segments_json = ?, completed_at = COALESCE(completed_at, ?), "
            "completed_message_id = ?, updated_at = ? WHERE answer_key = ? "
            "AND status != 'answered' AND completed_at IS NULL",
            (
                json.dumps(meta_segments or [], ensure_ascii=False, separators=(",", ":")),
                now,
                str(message_id or ""),
                now,
                str(answer_key),
            ),
        )
        return bool(cursor.rowcount)
    except Exception:  # noqa: BLE001 - best-effort cleanup side effect inside save tx
        logger.warning("answer_segments: mark answered failed", exc_info=True)
        return False


def short_id(turn_id: Any) -> str:
    """Short turn identity used for the primary answer id (core.turn.short_turn_id)."""
    from agent.core.turn import short_turn_id

    return short_turn_id(str(turn_id or ""))
