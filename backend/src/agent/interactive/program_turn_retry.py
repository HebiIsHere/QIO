# -*- coding: utf-8 -*-
"""程序轮（板面提交轮 / 意图续作轮）重试时的程序事实继承。

背景：失败轮的「重试」走通用发送接口（POST /api/turns，带 retry_of_turn_id）。
通用接收路径不知道原轮是程序发起的：不继承时，内部指令会被当成普通用户消息落库
（content_type="text"）并原样显示在消息区，同时 turn.mode / board_* 绑定全丢，
重试轮拿不到板面材料与提交快照（模型请求里没有「当前互动板面的可信运行信息」）。

本模块只读服务端已经落库的事实：

* 原轮 user 消息的 content_type / raw / content（messages 表）；
* 原提交 / 原板面 / 原意图记录是否仍在（board_submissions / boards / board_intents）。

不采信客户端声明的类型，不按文本前缀猜，不推断、不补字段。任何一条事实不成立：

* 返回 None —— 不是程序轮，调用方按普通轮处理（与既有行为一致）；
* 或返回 runtime_ok=False 的继承事实 —— 展示类型仍按原消息继承（内部指令不会再被
  当用户气泡展示），但运行时不恢复板面绑定，并给出可直接告知用户的原因。
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, replace
from typing import Any, Mapping

from agent.interactive import models, records, submission as interactive_submission

logger = logging.getLogger(__name__)

#: 可继承的程序消息类型（唯一来源是各自的模块常量）。
PROGRAM_CONTENT_TYPES = (
    records.CONTENT_TYPE,
    interactive_submission.SUBMISSION_CONTENT_TYPE,
    records.KIND_QUESTION_RESUME,
)

#: 原程序轮已经不存在时给用户的固定说明（不伪造「还能按提交重试」）。
MISSING_SUBMISSION_REASON = (
    "这次重试属于一条板面提交，但原提交记录已经不在了，无法按提交重试；"
    "可以回到互动板面重新提交。"
)
MISSING_BOARD_REASON = (
    "这次重试属于一条互动程序轮，但原板面已经不在了，无法按原绑定重试；"
    "可以回到互动板面继续。"
)
MISSING_INTENT_REASON = (
    "这次重试属于一条已确认意图的执行轮，但原意图记录已经不在了，无法按原绑定重试；"
    "可以在互动板面查看意图的最新状态。"
)


@dataclass(frozen=True)
class InheritedProgramFacts:
    """原程序轮里已经落库的程序事实（不带任何推断字段）。"""

    content_type: str
    #: 原消息 raw：{"board_submission": {...}} 或 {"intent_execution": {...}}
    raw: dict[str, Any]
    #: 原消息正文（模型上下文用的那段内部指令；重试按它重放，不用客户端传的文本）
    content: str
    #: 原消息所在话题（fragment → topic；读不到时为空串）
    topic_id: str = ""
    #: 运行时绑定是否仍然成立（板面 / 提交 / 意图记录还在）
    runtime_ok: bool = False
    #: runtime_ok=False 时给用户的原因
    reason: str = ""
    #: 板面绑定
    board_id: str = ""
    submission_id: str = ""
    intent_ids: tuple[str, ...] = ()
    attempt: int = 1
    #: 交付方式（统一提问契约 §7）：plan / chat / execute。重试必须继承它，
    #: 否则规划轮的重试会把正文发出去、执行轮的重试会丢「已确认范围」语义。
    board_delivery: str = "chat"
    #: 问答续作事实（续作轮重试时原样继承；不是续作轮为空）。
    question_group_id: str = ""
    question_answers: tuple[dict[str, Any], ...] = ()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _positive_int(value: Any, fallback: int = 1) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return number if number > 0 else fallback


def _original_message(conn: sqlite3.Connection, turn_id: str):
    try:
        return conn.execute(
            "SELECT id, content, content_type, raw, fragment_id FROM messages"
            " WHERE turn_id = ? AND role = 'user' ORDER BY created_at, rowid LIMIT 1",
            (turn_id,),
        ).fetchone()
    except sqlite3.Error:
        logger.warning("program turn retry: read original user message failed", exc_info=True)
        return None


def _topic_of_fragment(conn: sqlite3.Connection, fragment_id: Any) -> str:
    fragment = _text(fragment_id)
    if not fragment:
        return ""
    try:
        row = conn.execute(
            "SELECT topic_id FROM fragments WHERE id = ?", (fragment,)
        ).fetchone()
    except sqlite3.Error:
        return ""
    return _text(row["topic_id"]) if row is not None else ""


def _board_exists(conn: sqlite3.Connection, board_id: str) -> bool:
    try:
        row = conn.execute("SELECT id FROM boards WHERE id = ?", (board_id,)).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


def _submission_exists(conn: sqlite3.Connection, board_id: str, submission_id: str) -> bool:
    try:
        row = conn.execute(
            "SELECT board_id FROM board_submissions WHERE id = ?", (submission_id,)
        ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None and _text(row["board_id"]) == board_id


def _intents_exist(conn: sqlite3.Connection, board_id: str, intent_ids: tuple[str, ...]) -> bool:
    if not intent_ids:
        return False
    try:
        placeholders = ", ".join("?" for _ in intent_ids)
        rows = conn.execute(
            "SELECT id, board_id FROM board_intents WHERE id IN (" + placeholders + ")",
            tuple(intent_ids),
        ).fetchall()
    except sqlite3.Error:
        return False
    found = {_text(row["id"]): _text(row["board_id"]) for row in rows}
    return all(found.get(intent_id) == board_id for intent_id in intent_ids)


def _submission_facts(
    conn: sqlite3.Connection,
    *,
    raw: dict[str, Any],
    content: str,
    topic_id: str,
) -> InheritedProgramFacts | None:
    facts = raw.get("board_submission")
    if not isinstance(facts, Mapping):
        return None
    board_id = _text(facts.get("board_id"))
    submission_id = _text(facts.get("submission_id"))
    if not board_id or not submission_id:
        return None
    base = InheritedProgramFacts(
        content_type=interactive_submission.SUBMISSION_CONTENT_TYPE,
        raw=dict(raw),
        content=content,
        topic_id=topic_id,
        board_id=board_id,
        submission_id=submission_id,
        # 提交轮的 attempt 在受理入口固定为 1（submission.submit_board 传 attempt=1）；
        # 重试沿用同一事实，不臆造递增。
        attempt=1,
        # 提交受理轮是规划轮：交付方式以提交记录的 delivery_kind 为准（缺失按 plan）。
        board_delivery=interactive_submission.submission_delivery_kind(
            conn, submission_id
        ),
    )
    if not _board_exists(conn, board_id):
        return replace(base, runtime_ok=False, reason=MISSING_BOARD_REASON)
    if not _submission_exists(conn, board_id, submission_id):
        return replace(base, runtime_ok=False, reason=MISSING_SUBMISSION_REASON)
    return replace(base, runtime_ok=True)


def _intent_execution_facts(
    conn: sqlite3.Connection,
    *,
    raw: dict[str, Any],
    content: str,
    topic_id: str,
) -> InheritedProgramFacts | None:
    facts = raw.get(records.RAW_KEY)
    if not isinstance(facts, Mapping):
        return None
    record_key = _text(facts.get("record_key"))
    board_id = _text(facts.get("board_id"))
    submission_id = _text(facts.get("submission_id"))
    intent_ids = tuple(
        _text(item) for item in (facts.get("intent_ids") or []) if _text(item)
    )
    if not record_key or not board_id or not intent_ids:
        return None
    base = InheritedProgramFacts(
        content_type=records.CONTENT_TYPE,
        raw=dict(raw),
        content=content,
        topic_id=_text(facts.get("topic_id")) or topic_id,
        board_id=board_id,
        submission_id=submission_id,
        intent_ids=intent_ids,
        attempt=_positive_int(facts.get("attempt")),
        # 已确认意图的执行轮：重试仍是执行轮（正文正常交付）。
        board_delivery="execute",
    )
    if not _board_exists(conn, board_id):
        return replace(base, runtime_ok=False, reason=MISSING_BOARD_REASON)
    if not _intents_exist(conn, board_id, intent_ids):
        return replace(base, runtime_ok=False, reason=MISSING_INTENT_REASON)
    if submission_id and not _submission_exists(conn, board_id, submission_id):
        return replace(base, runtime_ok=False, reason=MISSING_SUBMISSION_REASON)
    return replace(base, runtime_ok=True)


def _question_resume_facts(
    conn: sqlite3.Connection,
    *,
    raw: dict[str, Any],
    content: str,
    topic_id: str,
) -> InheritedProgramFacts | None:
    """问答续作轮（records.KIND_QUESTION_RESUME）的程序事实继承。

    只读原消息 raw 里已经落库的事实（原请求、问题组、逐题答案、交付方式）；
    不从正文文本推断。板面 / 提交记录不在了就如实标 runtime_ok=False。
    """
    facts = raw.get(records.QUESTION_RESUME_RAW_KEY)
    if not isinstance(facts, Mapping):
        return None
    group_id = _text(facts.get("group_id"))
    if not group_id:
        return None
    board_id = _text(facts.get("board_id"))
    submission_id = _text(facts.get("submission_id"))
    mode = _text(facts.get("mode")) or ("interactive" if board_id else "normal")
    answers = tuple(
        dict(item)
        for item in (facts.get("answers") or [])
        if isinstance(item, Mapping)
    )
    from agent.questions import models as question_models

    delivery = _text(facts.get("delivery"))
    if delivery not in question_models.DELIVERIES:
        delivery = question_models.DELIVERY_CHAT
    base = InheritedProgramFacts(
        content_type=records.KIND_QUESTION_RESUME,
        raw=dict(raw),
        content=content,
        topic_id=_text(facts.get("topic_id")) or topic_id,
        runtime_ok=True,
        board_id=board_id,
        submission_id=submission_id,
        board_delivery=delivery,
        question_group_id=group_id,
        question_answers=answers,
    )
    if mode == "interactive" and board_id:
        if not _board_exists(conn, board_id):
            return replace(base, runtime_ok=False, reason=MISSING_BOARD_REASON)
        if submission_id and not _submission_exists(conn, board_id, submission_id):
            return replace(base, runtime_ok=False, reason=MISSING_SUBMISSION_REASON)
    return base


def load_inherited_facts(
    conn: sqlite3.Connection, original_turn_id: str | None
) -> InheritedProgramFacts | None:
    """读原轮 user 消息，返回可继承的程序事实；不是程序轮时返回 None。

    只认 messages 表里已经落库的 content_type 与 raw：客户端传什么文本、声明什么类型
    都不参与判断。
    """
    turn_id = _text(original_turn_id)
    if not turn_id:
        return None
    row = _original_message(conn, turn_id)
    if row is None:
        return None
    content_type = _text(row["content_type"])
    if content_type not in PROGRAM_CONTENT_TYPES:
        return None
    raw = models.loads(row["raw"], {})
    if not isinstance(raw, dict):
        return None
    content = str(row["content"] or "")
    topic_id = _topic_of_fragment(conn, row["fragment_id"])
    try:
        if content_type == interactive_submission.SUBMISSION_CONTENT_TYPE:
            return _submission_facts(conn, raw=raw, content=content, topic_id=topic_id)
        if content_type == records.KIND_QUESTION_RESUME:
            return _question_resume_facts(
                conn, raw=raw, content=content, topic_id=topic_id
            )
        return _intent_execution_facts(conn, raw=raw, content=content, topic_id=topic_id)
    except sqlite3.Error:
        logger.warning("program turn retry: load inherited facts failed", exc_info=True)
        return None


def _bind(turn: Any, payload: Mapping[str, Any]) -> None:
    """把事实写到 TurnContext（对象属性）或测试替身（dict 键）。"""
    if isinstance(turn, dict):
        turn.update({str(key): value for key, value in payload.items()})
        return
    for key, value in payload.items():
        try:
            setattr(turn, str(key), value)
        except Exception:  # noqa: BLE001 - 只读替身不阻断真实绑定失败
            logger.warning("program turn retry: bind fact failed: %s", key)


def apply_inherited_facts(
    turn: Any,
    facts: InheritedProgramFacts,
    *,
    topic_id: str | None = None,
    only_display: bool = False,
) -> None:
    """把继承事实写到本轮 TurnContext。

    * 展示事实（user 消息 content_type + raw）总是写：内部指令不会再变成用户气泡；
    * 运行时绑定只在 runtime_ok 时写：板面 / 提交 / 意图记录不在了就如实不假装；
    * only_display=True 时只写展示事实（调用方已经用显式请求绑定决定了运行时身份，
      不再用继承的绑定覆盖它）。
    """
    _bind(turn, {"inherited_user_facts": (facts.content_type, dict(facts.raw))})
    if only_display or not facts.runtime_ok:
        return
    resolved_topic = _text(topic_id) or facts.topic_id
    kind = (
        records.KIND_BOARD_SUBMISSION
        if facts.content_type == interactive_submission.SUBMISSION_CONTENT_TYPE
        else (
            records.KIND_QUESTION_RESUME
            if facts.content_type == records.KIND_QUESTION_RESUME
            else records.KIND_INTENT_EXECUTION
        )
    )
    payload: dict[str, Any] = {
        "mode": "interactive",
        "board_id": facts.board_id,
        "board_submission_id": facts.submission_id,
        "board_topic_id": resolved_topic,
        "board_resume": False,
        "board_intent_ids": tuple(facts.intent_ids),
        "board_resolved_question_ids": (),
        "board_attempt": _positive_int(facts.attempt),
        # 交付方式（统一提问契约 §7）：重试不丢 plan / execute / chat。
        "board_delivery": facts.board_delivery,
        # 队列 / 等待中的程序消息标签沿用同一份展示事实（唯一来源）。
        **records.turn_message_facts(kind),
    }
    if facts.question_group_id:
        # 问答续作轮重试：问题组与答案原样继承（不是新问题，也不重新走答复接口）。
        payload["question_resume_facts"] = {
            "group_id": facts.question_group_id,
            "board_id": facts.board_id,
            "submission_id": facts.submission_id,
            "topic_id": resolved_topic,
            "mode": "interactive" if facts.board_id else "normal",
            "delivery": facts.board_delivery,
            "answers": [dict(item) for item in facts.question_answers],
        }
        payload["question_group_id"] = facts.question_group_id
        payload["question_answers"] = [dict(item) for item in facts.question_answers]
    _bind(turn, payload)
