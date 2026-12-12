"""question_groups 的读写原语（统一提问 · A）。

分工：本模块只有 SQL 与行↔对象的转换；service.py 负责状态机、事务边界与副作用
（续作回调、恢复统计）。这样路由 / 工具都只面对 service，SQL 只有一处。

纪律（契约 §2/§3）：

* **状态迁移一律用条件更新**（WHERE state = 'waiting' 等）：回答与拒答并发时
  数据库保证只有一方 rowcount == 1，输的一方按库里真实状态回 409，绝不覆盖已存答案；
* 每次状态变化同步推进一个持久化 revision（settings 表里的 questions.revision），
  进程重启 / 多实例共享同一个库时仍然单调递增，前端据此判断「服务端事实变了」；
* 旧库若尚未跑到迁移 89（表不存在），只读视图按「没有问题」处理并记一条 warning：
  门禁不能因为一个可诊断的结构缺失把所有发送都打成 500。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Sequence

from agent.interactive.models import new_id, now_iso
from agent.questions import models

logger = logging.getLogger(__name__)

TABLE = "question_groups"
REVISION_KEY = "questions.revision"

#: 表里全部列（显式列出：行→对象时不依赖 SELECT * 的列顺序）。
COLUMNS: tuple[str, ...] = (
    "id",
    "instance_id",
    "turn_id",
    "topic_id",
    "mode",
    "delivery",
    "board_id",
    "submission_id",
    "origin_message",
    "intro",
    "questions",
    "answers",
    "state",
    "answer_request_id",
    "decline_request_id",
    "continuation_turn_id",
    "continuation_state",
    "continuation_error",
    "continuation_claimed_at",
    "created_at",
    "updated_at",
    "answered_at",
    "declined_at",
)

_SELECT = "SELECT " + ", ".join(COLUMNS) + " FROM " + TABLE


def new_group_id() -> str:
    """问题组 id：qgrp_<12 位十六进制>（与仓库其它实体的 id 形状一致）。"""
    return new_id("qgrp")


def is_missing_table(exc: BaseException) -> bool:
    """这条异常是不是「表还没建出来」（= 迁移 89 还没跑）。"""
    return isinstance(exc, sqlite3.OperationalError) and "no such table" in str(exc).lower()


# ---------------------------------------------------------------------------
# 行 ↔ 对象
# ---------------------------------------------------------------------------


def _decode_questions(raw: Any) -> list[models.Question]:
    try:
        payload = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        logger.warning("question_groups.questions 不是合法 JSON，按空组读取")
        return []
    if not isinstance(payload, list):
        return []
    questions: list[models.Question] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            questions.append(models.Question.model_validate(item))
        except Exception:  # noqa: BLE001 - 单题损坏不拖垮整组的可读性
            logger.warning("question_groups.questions 里有无法解析的题目，已跳过")
    return questions


def _decode_answers(raw: Any) -> list[models.AnswerItem]:
    try:
        payload = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        logger.warning("question_groups.answers 不是合法 JSON，按未回答读取")
        return []
    if not isinstance(payload, list):
        return []
    answers: list[models.AnswerItem] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            answers.append(models.AnswerItem.model_validate(item))
        except Exception:  # noqa: BLE001 - 同上
            logger.warning("question_groups.answers 里有无法解析的答案，已跳过")
    return answers


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def encode_questions(questions: Sequence[models.Question]) -> str:
    return _dumps([question.model_dump() for question in questions])


def encode_answers(answers: Sequence[models.AnswerItem]) -> str:
    return _dumps([answer.model_dump() for answer in answers])


def row_to_group(row: sqlite3.Row) -> models.QuestionGroup:
    """数据库行 → 内存对象（字段一一对应；不做任何状态推断）。"""
    return models.QuestionGroup(
        group_id=str(row["id"]),
        instance_id=str(row["instance_id"]),
        turn_id=str(row["turn_id"]),
        topic_id=str(row["topic_id"] or ""),
        mode=str(row["mode"]),
        delivery=str(row["delivery"]),
        board_id=str(row["board_id"] or ""),
        submission_id=str(row["submission_id"] or ""),
        origin_message=str(row["origin_message"] or ""),
        intro=str(row["intro"] or ""),
        questions=_decode_questions(row["questions"]),
        answers=_decode_answers(row["answers"]),
        state=str(row["state"]),
        answer_request_id=str(row["answer_request_id"] or ""),
        decline_request_id=str(row["decline_request_id"] or ""),
        continuation_turn_id=str(row["continuation_turn_id"] or ""),
        continuation_state=str(row["continuation_state"] or models.CONTINUATION_NONE),
        continuation_error=str(row["continuation_error"] or ""),
        continuation_claimed_at=str(row["continuation_claimed_at"] or ""),
        created_at=str(row["created_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
        answered_at=str(row["answered_at"] or ""),
        declined_at=str(row["declined_at"] or ""),
    )


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------


def get(conn: sqlite3.Connection, group_id: str) -> models.QuestionGroup | None:
    wanted = str(group_id or "").strip()
    if not wanted:
        return None
    row = conn.execute(_SELECT + " WHERE id = ?", (wanted,)).fetchone()
    return row_to_group(row) if row is not None else None


def latest_waiting(
    conn: sqlite3.Connection, *, instance_id: str
) -> models.QuestionGroup | None:
    """本实例唯一/最新的 waiting 组（门禁只认它）。"""
    row = conn.execute(
        _SELECT + " WHERE instance_id = ? AND state = ? ORDER BY created_at DESC, id DESC LIMIT 1",
        (str(instance_id or ""), models.GROUP_WAITING),
    ).fetchone()
    return row_to_group(row) if row is not None else None


def latest_retryable(
    conn: sqlite3.Connection, *, instance_id: str
) -> models.QuestionGroup | None:
    """最近一个「答案已保存、续作还没放行」的组（刷新后仍给「重试」入口）。

    判据与 QuestionGroup.can_retry_continuation() 完全一致，避免两套口径。
    """
    row = conn.execute(
        _SELECT
        + " WHERE instance_id = ? AND state = ? AND continuation_turn_id = ''"
        + " AND continuation_state IN (?, ?)"
        + " ORDER BY updated_at DESC, id DESC LIMIT 1",
        (
            str(instance_id or ""),
            models.GROUP_ANSWERED,
            models.CONTINUATION_NONE,
            models.CONTINUATION_FAILED,
        ),
    ).fetchone()
    return row_to_group(row) if row is not None else None


def revision(conn: sqlite3.Connection) -> int:
    """持久化的变更代次（单调递增；读不到按 0）。"""
    row = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (REVISION_KEY,)
    ).fetchone()
    if row is None:
        return 0
    try:
        return int(str(row["value"]))
    except (TypeError, ValueError):
        return 0


def bump_revision(conn: sqlite3.Connection) -> int:
    """推进变更代次（与状态变化同一个事务里调用）。"""
    conn.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, '1', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT), "
        "updated_at = excluded.updated_at",
        (REVISION_KEY, now_iso()),
    )
    return revision(conn)


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------


def insert(
    conn: sqlite3.Connection,
    *,
    instance_id: str,
    turn_id: str,
    topic_id: str,
    mode: str,
    delivery: str,
    board_id: str = "",
    submission_id: str = "",
    origin_message: str = "",
    intro: str = "",
    questions: Sequence[models.Question],
    now: str | None = None,
) -> models.QuestionGroup:
    """写一条 waiting 行并回读（调用方负责先用 parse_questions 校验）。"""
    moment = now or now_iso()
    group_id = new_group_id()
    conn.execute(
        "INSERT INTO "
        + TABLE
        + " (id, instance_id, turn_id, topic_id, mode, delivery, board_id, submission_id,"
        " origin_message, intro, questions, answers, state, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)",
        (
            group_id,
            str(instance_id or ""),
            str(turn_id or ""),
            str(topic_id or ""),
            str(mode),
            str(delivery),
            str(board_id or ""),
            str(submission_id or ""),
            str(origin_message or ""),
            str(intro or ""),
            encode_questions(questions),
            models.GROUP_WAITING,
            moment,
            moment,
        ),
    )
    group = get(conn, group_id)
    if group is None:  # pragma: no cover - 插入后立刻读不到只可能是库被外力删了
        raise RuntimeError("问题组写入后读不回来（数据库异常）")
    return group


def mark_answered(
    conn: sqlite3.Connection,
    group_id: str,
    *,
    answers: Sequence[models.AnswerItem],
    request_id: str,
    now: str,
) -> bool:
    """waiting → answered（条件更新；返回是否真的迁移成功）。"""
    cursor = conn.execute(
        "UPDATE " + TABLE + " SET state = ?, answers = ?, answer_request_id = ?,"
        " answered_at = ?, updated_at = ? WHERE id = ? AND state = ?",
        (
            models.GROUP_ANSWERED,
            encode_answers(answers),
            str(request_id or ""),
            now,
            now,
            group_id,
            models.GROUP_WAITING,
        ),
    )
    return int(cursor.rowcount or 0) == 1


def mark_declined(conn: sqlite3.Connection, group_id: str, *, request_id: str, now: str) -> bool:
    """waiting → declined（条件更新；返回是否真的迁移成功）。"""
    cursor = conn.execute(
        "UPDATE " + TABLE + " SET state = ?, decline_request_id = ?, declined_at = ?,"
        " updated_at = ? WHERE id = ? AND state = ?",
        (
            models.GROUP_DECLINED,
            str(request_id or ""),
            now,
            now,
            group_id,
            models.GROUP_WAITING,
        ),
    )
    return int(cursor.rowcount or 0) == 1


def claim_continuation(conn: sqlite3.Connection, group_id: str, *, now: str) -> bool:
    """续作放行权的 CAS：none/failed → starting。

    只有拿到这次 CAS 的调用方可以去 reserve/activate 一轮；同一组因此最多放行一次续作。
    continuation_turn_id 非空的行不再参与（已经放行过）。
    """
    cursor = conn.execute(
        "UPDATE " + TABLE + " SET continuation_state = ?, continuation_error = '',"
        " continuation_claimed_at = ?, updated_at = ?"
        " WHERE id = ? AND state = ? AND continuation_turn_id = ''"
        " AND continuation_state IN (?, ?)",
        (
            models.CONTINUATION_STARTING,
            now,
            now,
            group_id,
            models.GROUP_ANSWERED,
            models.CONTINUATION_NONE,
            models.CONTINUATION_FAILED,
        ),
    )
    return int(cursor.rowcount or 0) == 1


def finish_continuation(
    conn: sqlite3.Connection,
    group_id: str,
    *,
    state: str,
    turn_id: str,
    error: str,
    now: str,
) -> bool:
    """starting → started / failed（只有这次 CAS 的持有者能落终态）。"""
    cursor = conn.execute(
        "UPDATE " + TABLE + " SET continuation_state = ?, continuation_turn_id = ?,"
        " continuation_error = ?, updated_at = ? WHERE id = ? AND continuation_state = ?",
        (
            str(state),
            str(turn_id or ""),
            str(error or ""),
            now,
            group_id,
            models.CONTINUATION_STARTING,
        ),
    )
    return int(cursor.rowcount or 0) == 1


def mark_continuation_turn(
    conn: sqlite3.Connection, group_id: str, turn_id: str, *, now: str | None = None
) -> bool:
    """把续作轮 id 写进组（B 可以在 activate 之前就落「已放行」的事实，见契约 §2）。

    只写 continuation_turn_id，不动 continuation_state：调用方可能仍在 starting
    （还没激活成功），是否 started 由回调结果决定。
    """
    wanted = str(turn_id or "").strip()
    if not wanted:
        return False
    cursor = conn.execute(
        "UPDATE " + TABLE + " SET continuation_turn_id = ?, updated_at = ?"
        " WHERE id = ? AND continuation_turn_id = ''",
        (wanted, now or now_iso(), group_id),
    )
    return int(cursor.rowcount or 0) == 1


def takeover_waiting(conn: sqlite3.Connection, *, instance_id: str, now: str) -> int:
    """把其它实例遗留的 waiting 组归属到本实例（门禁/读取继续有效）。"""
    cursor = conn.execute(
        "UPDATE " + TABLE + " SET instance_id = ?, updated_at = ?"
        " WHERE state = ? AND instance_id <> ?",
        (str(instance_id or ""), now, models.GROUP_WAITING, str(instance_id or "")),
    )
    return int(cursor.rowcount or 0)


def takeover_retryable(conn: sqlite3.Connection, *, instance_id: str, now: str) -> int:
    """把其它实例遗留的「可重试续作」组也接管过来。

    为什么必须接管：契约要求「刷新 / 重启后仍能给重试入口」。答案已保存但续作没
    放行的组不阻塞任何东西，却只按 instance_id 读取 —— 不接管的话，进程重启后
    用户就再也看不到那个「重试」按钮（库里明明还有可重试的事实）。
    """
    cursor = conn.execute(
        "UPDATE " + TABLE + " SET instance_id = ?, updated_at = ?"
        " WHERE state = ? AND continuation_turn_id = ''"
        " AND continuation_state IN (?, ?) AND instance_id <> ?",
        (
            str(instance_id or ""),
            now,
            models.GROUP_ANSWERED,
            models.CONTINUATION_NONE,
            models.CONTINUATION_FAILED,
            str(instance_id or ""),
        ),
    )
    return int(cursor.rowcount or 0)


def fail_starting(conn: sqlite3.Connection, *, error: str, now: str) -> int:
    """把进程退出时卡在 starting 的续作改成 failed（答案保留、可重试）。"""
    cursor = conn.execute(
        "UPDATE " + TABLE + " SET continuation_state = ?, continuation_error = ?,"
        " continuation_claimed_at = '', updated_at = ? WHERE continuation_state = ?",
        (
            models.CONTINUATION_FAILED,
            str(error or "interrupted"),
            now,
            models.CONTINUATION_STARTING,
        ),
    )
    return int(cursor.rowcount or 0)
