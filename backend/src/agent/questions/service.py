"""统一提问的持久化与接口语义（A 实现；签名冻结 2026-12-12）。

本模块是**唯一**读写 question_groups 的地方；工具（B）与 HTTP 路由（A）都只调用这里。
所有函数都必须：

* 只按库中的真实状态判断（不做「时间接近 / 最近一条」推断）；
* 幂等：同一 request_id 重复到达返回首次结果（replayed=True），不重复落行、不重复续作；
* 不创建 turn：续作轮由调用方给的 start_continuation 回调负责（B 的实现）。

状态机（契约 §2）：waiting --submit--> answered --start--> started/failed；waiting --decline--> declined。
一次回答 / 拒答是否成功由**条件更新**决定（见 store），本模块只解释结果。
"""

from __future__ import annotations

import inspect
import logging
import sqlite3
from typing import Any, Callable, Sequence

from agent.interactive.models import now_iso
from agent.questions import models, store
from agent.questions.models import QuestionGroup
from agent.storage.db import transaction
from agent.trace.redact import redact_text

logger = logging.getLogger(__name__)

#: B 提供的续作启动回调；输入是已经 answered 的组，返回续作事实。
#: 必须是**同步**函数（返回 dict）：服务层是同步的，运行在路由的同一线程里。
ContinuationStarter = Callable[[QuestionGroup], dict[str, Any]]

#: 答案不合法的错误码（HTTP 400）；逐题原因在 QuestionValidationError.errors 里。
CODE_ANSWER_INVALID = "answer_invalid"
#: 续作回调抛异常 / 返回不可用时的稳定错误码。
CODE_CONTINUATION_FAILED = "continuation_failed"
CODE_TURN_UNAVAILABLE = "turn_unavailable"
#: 启动恢复把 starting 改成 failed 时写的原因。
REASON_INTERRUPTED = "interrupted"

_GATE_REASON = "有一组问题等待回答：提交回答或明确不回答后才能继续。"


class QuestionStateError(RuntimeError):
    """组状态与请求不相容（已答复 / 已拒答 / 续作已放行等）；带稳定 code。"""

    def __init__(self, code: str, message: str, *, group: QuestionGroup | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.group = group


# ---------------------------------------------------------------------------
# 内部小工具
# ---------------------------------------------------------------------------


def _request_id(value: Any) -> str:
    return str(value or "").strip()


def _require_group(conn: Any, group_id: str) -> QuestionGroup:
    group = store.get(conn, group_id)
    if group is None:
        raise QuestionStateError(
            models.CODE_QUESTION_NOT_FOUND,
            "没有这组问题（可能已被清理，或 id 不对）。",
        )
    return group


def _conflict(conn: Any, group_id: str, request_id: str) -> QuestionStateError:
    """条件更新输了之后：按库里**实际**状态给出稳定错误（绝不覆盖已存事实）。"""
    current = store.get(conn, group_id)
    if current is None:
        return QuestionStateError(
            models.CODE_QUESTION_NOT_FOUND, "没有这组问题（可能已被清理，或 id 不对）。"
        )
    if current.state == models.GROUP_DECLINED:
        return QuestionStateError(
            models.CODE_QUESTION_DECLINED,
            "这组问题已经明确不回答，迟到的答案不会改变状态。",
            group=current,
        )
    return QuestionStateError(
        models.CODE_QUESTION_ALREADY_ANSWERED,
        "这组问题已经回答过了：答案以第一次保存的为准。",
        group=current,
    )


def change_fact(group: QuestionGroup | dict[str, Any]) -> dict[str, Any]:
    """一条 QUESTIONS_CHANGED 事件的事实（契约 §8；路由与 B 的工具共用一份）。

    接受 QuestionGroup 或它的 public() 形状（create_group 返回的就是 public）。
    只带前端据此重新读取所需的四个事实；权威状态永远来自 GET /api/questions/pending。
    """
    if isinstance(group, QuestionGroup):
        return {
            "questionGroupId": group.group_id,
            "state": group.state,
            "mode": group.mode,
            "delivery": group.delivery,
        }
    public = dict(group or {})
    return {
        "questionGroupId": str(public.get("questionGroupId") or ""),
        "state": str(public.get("state") or ""),
        "mode": str(public.get("mode") or ""),
        "delivery": str(public.get("delivery") or ""),
    }


def _continuation_payload(group: QuestionGroup) -> dict[str, Any]:
    """从库里的事实还原续作段（重放 / 已放行时用；不重新调用回调）。"""
    return {
        "ok": group.continuation_state == models.CONTINUATION_STARTED,
        "state": group.continuation_state,
        "turnId": group.continuation_turn_id,
        "code": "",
        "reason": group.continuation_error,
        "retryable": group.can_retry_continuation(),
    }


def _close_awaitable(value: Any) -> None:
    close = getattr(value, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - 只是收尾，不能掩盖真正的失败
            pass


def _failed_continuation(
    conn: Any, group_id: str, *, code: str, reason: str
) -> dict[str, Any]:
    """落 failed 并返回续作段；**已保存的答案一行不动**（契约 §2）。"""
    message = redact_text(str(reason or code))[:500]
    with transaction(conn):
        store.finish_continuation(
            conn,
            group_id,
            state=models.CONTINUATION_FAILED,
            turn_id="",
            error=message,
            now=now_iso(),
        )
        store.bump_revision(conn)
    return {
        "ok": False,
        "state": models.CONTINUATION_FAILED,
        "turnId": "",
        "code": str(code),
        "reason": message,
        "retryable": True,
    }


def _apply_continuation_result(
    conn: Any, group_id: str, result: Any
) -> dict[str, Any]:
    """把回调结果落成 started / failed（只有本次 CAS 的持有者会走到这里）。"""
    payload = result if isinstance(result, dict) else {}
    ok = bool(payload.get("ok"))
    state = str(payload.get("state") or (models.CONTINUATION_STARTED if ok else models.CONTINUATION_FAILED))
    turn_id = str(payload.get("turnId") or "")
    code = str(payload.get("code") or "")
    reason = str(payload.get("reason") or "")
    if ok and state == models.CONTINUATION_STARTED:
        with transaction(conn):
            store.finish_continuation(
                conn,
                group_id,
                state=models.CONTINUATION_STARTED,
                turn_id=turn_id,
                error="",
                now=now_iso(),
            )
            store.bump_revision(conn)
        return {
            "ok": True,
            "state": models.CONTINUATION_STARTED,
            "turnId": turn_id,
            "code": code,
            "reason": reason,
            "retryable": False,
        }
    # 回调自己说没成，或者 ok=True 但状态不是 started：一律按失败落库（答案保留、可重试）。
    return _failed_continuation(
        conn,
        group_id,
        code=code or CODE_CONTINUATION_FAILED,
        reason=reason or code or "续作没有启动",
    )


def _run_continuation(
    conn: Any,
    group_id: str,
    starter: ContinuationStarter | None,
    *,
    request_id: str,
) -> dict[str, Any]:
    """抢占 starting 并触发一次续作；抢不到时返回库里已有的续作事实。"""
    if not store.claim_continuation(conn, group_id, now=now_iso()):
        current = store.get(conn, group_id)
        if current is None:
            raise QuestionStateError(
                models.CODE_QUESTION_NOT_FOUND, "没有这组问题（可能已被清理，或 id 不对）。"
            )
        # 另一个请求已经放行 / 正在启动：同一次事实，原样返回，绝不重复启动。
        return _continuation_payload(current)
    with transaction(conn):
        store.bump_revision(conn)
    if starter is None:
        return _failed_continuation(
            conn,
            group_id,
            code=CODE_TURN_UNAVAILABLE,
            reason="续作没有启动：主循环续作接口不可用（服务未就绪），答案已保存，可重试。",
        )
    group = store.get(conn, group_id)
    if group is None:  # pragma: no cover - 刚刚还在，只可能是外力删除
        return _failed_continuation(
            conn, group_id, code=CODE_TURN_UNAVAILABLE, reason="续作没有启动：问题组已不存在。"
        )
    try:
        result = starter(group)
        if inspect.isawaitable(result):
            # 契约冻结的是同步回调（返回 dict）。异步实现会在这里被明确拒绝，
            # 而不是留下一个永远不执行的协程 / 静默把答案丢掉。
            _close_awaitable(result)
            raise TypeError("start_continuation 必须是同步函数（返回 dict）")
    except Exception as exc:  # noqa: BLE001 - 回调失败只落 failed，不回滚答案
        logger.warning("续作启动失败（答案已保存，可重试）：%s", redact_text(str(exc)))
        return _failed_continuation(
            conn, group_id, code=CODE_CONTINUATION_FAILED, reason=str(exc)
        )
    return _apply_continuation_result(conn, group_id, result)


# ---------------------------------------------------------------------------
# 公开接口（签名冻结）
# ---------------------------------------------------------------------------


def create_group(
    conn: Any,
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
    questions: Sequence[Any],
) -> dict[str, Any]:
    """新建一组 waiting 问题，返回 QuestionGroup.public()。"""
    if mode not in models.MODES:
        raise models.QuestionValidationError(
            models.CODE_QUESTION_INVALID, "mode 只能是 normal 或 interactive"
        )
    if delivery not in (models.DELIVERY_CHAT, models.DELIVERY_PLAN):
        raise models.QuestionValidationError(
            models.CODE_QUESTION_INVALID, "delivery 只能是 chat 或 plan"
        )
    parsed = models.parse_questions(questions)
    intro_text = str(intro or "").strip()
    if len(intro_text) > models.MAX_INTRO_CHARS:
        raise models.QuestionValidationError(
            models.CODE_QUESTION_INVALID,
            f"总说明过长（最多 {models.MAX_INTRO_CHARS} 字）",
        )
    with transaction(conn):
        group = store.insert(
            conn,
            instance_id=instance_id,
            turn_id=turn_id,
            topic_id=topic_id,
            mode=mode,
            delivery=delivery,
            board_id=board_id,
            submission_id=submission_id,
            origin_message=origin_message,
            intro=intro_text,
            questions=parsed,
        )
        store.bump_revision(conn)
    return group.public()


def get_group(conn: Any, group_id: str) -> QuestionGroup | None:
    """按 id 读整组；没有 / 空 id 返回 None（数据库错误如实抛出）。"""
    return store.get(conn, group_id)


def pending_group(conn: Any, *, instance_id: str) -> dict[str, Any] | None:
    """实例级待答视图：waiting 优先，否则可重试续作的 answered；都没有返回 None。

    返回 {"group": QuestionGroup.public(), "retryable": bool}。
    """
    try:
        waiting = store.latest_waiting(conn, instance_id=instance_id)
        if waiting is not None:
            return {"group": waiting.public(), "retryable": False}
        retryable = store.latest_retryable(conn, instance_id=instance_id)
        if retryable is not None:
            return {"group": retryable.public(), "retryable": True}
        return None
    except sqlite3.OperationalError as exc:
        if not store.is_missing_table(exc):
            raise
        logger.warning("question_groups 表不存在（迁移 89 未执行），待答视图按空处理")
        return None


def retryable_group(conn: Any, *, instance_id: str) -> dict[str, Any] | None:
    """最近一个可重试续作的已答组（GET pending 的 retryable 段；只读）。"""
    try:
        group = store.latest_retryable(conn, instance_id=instance_id)
    except sqlite3.OperationalError as exc:
        if not store.is_missing_table(exc):
            raise
        logger.warning("question_groups 表不存在（迁移 89 未执行），重试入口按空处理")
        return None
    return group.public() if group is not None else None


def revision(conn: Any) -> int:
    """持久化的变更代次（只读；GET pending 用它告诉前端“事实变过没有”）。"""
    try:
        return store.revision(conn)
    except sqlite3.OperationalError as exc:
        if not store.is_missing_table(exc):
            raise
        return 0


def gate_payload(group: QuestionGroup | dict[str, Any]) -> dict[str, Any]:
    """待答门禁的 409 detail（契约 §5；/api/turns、resend、板面提交共用一份形状）。

    接受 QuestionGroup 或它的 public() 形状：active_gate 给的是 public，工具侧拿到的是对象。
    """
    public = group.public() if isinstance(group, QuestionGroup) else dict(group or {})
    return {
        "error": models.CODE_QUESTION_PENDING,
        "questionGroupId": str(public.get("questionGroupId") or ""),
        "pending": True,
        "questions": list(public.get("questions") or []),
        "reason": _GATE_REASON,
    }


def active_gate(conn: Any, *, instance_id: str) -> dict[str, Any] | None:
    """门禁用只读检查：存在 waiting 组时返回其 public()，否则 None。"""
    try:
        group = store.latest_waiting(conn, instance_id=instance_id)
    except sqlite3.OperationalError as exc:
        if not store.is_missing_table(exc):
            raise
        logger.warning("question_groups 表不存在（迁移 89 未执行），门禁按无待答处理")
        return None
    return group.public() if group is not None else None


def submit_answers(
    conn: Any,
    group_id: str,
    *,
    answers: Any,
    request_id: str,
    start_continuation: ContinuationStarter | None,
) -> dict[str, Any]:
    """校验并保存整组答案，然后（CAS 占用后）触发一次续作。

    返回 {"ok": True, "state", "replayed", "continuation": {...}, "group": public}；
    非法答案抛 QuestionValidationError（含 errors）；状态冲突抛 QuestionStateError。
    """
    wanted = _request_id(request_id)
    group = _require_group(conn, group_id)
    # 同一 requestId 的重放：返回首次保存的结果，**不重新校验、不重复续作**。
    if wanted and group.state == models.GROUP_ANSWERED and group.answer_request_id == wanted:
        return {
            "ok": True,
            "questionGroupId": group.group_id,
            "state": group.state,
            "replayed": True,
            "continuation": _continuation_payload(group),
            "group": group.public(),
            "change": change_fact(group),
            "revision": store.revision(conn),
        }
    if group.state == models.GROUP_DECLINED:
        raise QuestionStateError(
            models.CODE_QUESTION_DECLINED,
            "这组问题已经明确不回答，迟到的答案不会改变状态。",
            group=group,
        )
    if group.state == models.GROUP_ANSWERED:
        raise QuestionStateError(
            models.CODE_QUESTION_ALREADY_ANSWERED,
            "这组问题已经回答过了：答案以第一次保存的为准。",
            group=group,
        )
    normalized, errors = models.validate_answers(group.questions, answers)
    if errors:
        # 零写入：校验失败不落任何行、不推进任何状态。
        raise models.QuestionValidationError(
            CODE_ANSWER_INVALID, "答案不合法：请按题目补齐后再提交。", errors
        )
    moment = now_iso()
    with transaction(conn):
        saved = store.mark_answered(
            conn, group.group_id, answers=normalized, request_id=wanted, now=moment
        )
        if saved:
            store.bump_revision(conn)
    if not saved:
        # 与拒答 / 另一次回答并发：库里只会有一个真实状态，按它回答（不覆盖已存答案）。
        current = store.get(conn, group_id)
        if (
            current is not None
            and wanted
            and current.state == models.GROUP_ANSWERED
            and current.answer_request_id == wanted
        ):
            return {
                "ok": True,
                "questionGroupId": current.group_id,
                "state": current.state,
                "replayed": True,
                "continuation": _continuation_payload(current),
                "group": current.public(),
                "change": change_fact(current),
                "revision": store.revision(conn),
            }
        raise _conflict(conn, group_id, wanted)
    continuation = _run_continuation(
        conn, group.group_id, start_continuation, request_id=wanted
    )
    current = store.get(conn, group_id) or group
    return {
        "ok": True,
        "questionGroupId": current.group_id,
        "state": current.state,
        "replayed": False,
        "continuation": continuation,
        "group": current.public(),
        "change": change_fact(current),
        "revision": store.revision(conn),
    }


def decline_group(
    conn: Any, group_id: str, *, request_id: str
) -> dict[str, Any]:
    """明确不回答：waiting -> declined（幂等）。返回 {ok, state, replayed, group}。"""
    wanted = _request_id(request_id)
    group = _require_group(conn, group_id)
    if group.state == models.GROUP_DECLINED:
        # 终态幂等：这一次调用没有改变任何状态，带请求身份的重复拒答都按重放返回
        # （换一个 requestId 也一样 —— 否则前端重发同一次「不回答」会看到 false）。
        return {
            "ok": True,
            "questionGroupId": group.group_id,
            "state": group.state,
            "replayed": bool(wanted),
            "group": group.public(),
            "change": change_fact(group),
            "revision": store.revision(conn),
        }
    if group.state == models.GROUP_ANSWERED:
        raise QuestionStateError(
            models.CODE_QUESTION_ALREADY_ANSWERED,
            "这组问题已经回答过了，不能改成「不回答」。",
            group=group,
        )
    moment = now_iso()
    with transaction(conn):
        declined = store.mark_declined(conn, group.group_id, request_id=wanted, now=moment)
        if declined:
            store.bump_revision(conn)
    if not declined:
        current = store.get(conn, group_id)
        if current is not None and current.state == models.GROUP_DECLINED:
            # 与另一次拒答并发：两边都是「不回答」，同一终态，按重放返回。
            return {
                "ok": True,
                "questionGroupId": current.group_id,
                "state": current.state,
                "replayed": bool(wanted),
                "group": current.public(),
                "change": change_fact(current),
                "revision": store.revision(conn),
            }
        raise _conflict(conn, group_id, wanted)
    current = store.get(conn, group_id) or group
    return {
        "ok": True,
        "questionGroupId": current.group_id,
        "state": current.state,
        "replayed": False,
        "group": current.public(),
        "change": change_fact(current),
        "revision": store.revision(conn),
    }


def retry_continuation(
    conn: Any,
    group_id: str,
    *,
    request_id: str,
    start_continuation: ContinuationStarter | None,
) -> dict[str, Any]:
    """已保存答案后续作失败的重试；不重写答案。返回同 submit_answers 的形状。"""
    wanted = _request_id(request_id)
    group = _require_group(conn, group_id)
    if group.state == models.GROUP_DECLINED:
        raise QuestionStateError(
            models.CODE_QUESTION_DECLINED,
            "这组问题已经明确不回答，没有需要重试的续作。",
            group=group,
        )
    if group.state == models.GROUP_WAITING:
        raise QuestionStateError(
            models.CODE_CONTINUATION_NOT_READY,
            "这组问题还没有回答：先提交回答，才有续作可以重试。",
            group=group,
        )
    if group.continuation_turn_id or group.continuation_state in (
        models.CONTINUATION_STARTED,
        models.CONTINUATION_STARTING,
    ):
        # 已经放行过续作（或正在放行）：同一事实原样返回，绝不重复创建一轮。
        return {
            "ok": True,
            "questionGroupId": group.group_id,
            "state": group.state,
            "replayed": True,
            "continuation": _continuation_payload(group),
            "group": group.public(),
            "change": change_fact(group),
            "revision": store.revision(conn),
        }
    continuation = _run_continuation(
        conn, group.group_id, start_continuation, request_id=wanted
    )
    current = store.get(conn, group_id) or group
    return {
        "ok": True,
        "questionGroupId": current.group_id,
        "state": current.state,
        "replayed": False,
        "continuation": continuation,
        "group": current.public(),
        "change": change_fact(current),
        "revision": store.revision(conn),
    }


def mark_continuation_turn(
    conn: Any, group_id: str, turn_id: str
) -> bool:
    """落「这一组已经放行到哪一轮」的事实（B 在 activate 之前可以调用）。

    只写 continuation_turn_id；是否 started 仍由回调结果决定（service 自己也会写一次）。
    """
    with transaction(conn):
        changed = store.mark_continuation_turn(conn, group_id, turn_id, now=now_iso())
        if changed:
            store.bump_revision(conn)
    return changed


def recover(conn: Any, *, instance_id: str) -> dict[str, Any]:
    """启动恢复：接管遗留 waiting 组；把遗留 starting 续作改成 failed/interrupted。"""
    wanted = str(instance_id or "").strip()
    if not wanted:
        raise ValueError("recover 需要本实例的 instance_id")
    moment = now_iso()
    try:
        with transaction(conn):
            # 顺序：先把卡在 starting 的续作落成 failed（答案保留、可重试），
            # 再接管 waiting 与「可重试续作」两类遗留组 —— 后者必须在 failed 之后，
            # 否则刚被恢复的 starting 组还不满足可重试条件，重试入口会丢。
            interrupted = store.fail_starting(conn, error=REASON_INTERRUPTED, now=moment)
            taken_over = store.takeover_waiting(conn, instance_id=wanted, now=moment)
            taken_over += store.takeover_retryable(conn, instance_id=wanted, now=moment)
            if taken_over or interrupted:
                store.bump_revision(conn)
            revision_now = store.revision(conn)
    except sqlite3.OperationalError as exc:
        if not store.is_missing_table(exc):
            raise
        logger.warning("question_groups 表不存在（迁移 89 未执行），跳过待答恢复")
        return {
            "ok": False,
            "instanceId": wanted,
            "takenOver": 0,
            "interrupted": 0,
            "revision": 0,
            "skipped": "question_groups_missing",
        }
    if taken_over or interrupted:
        logger.info(
            "统一提问启动恢复：接管 %s 组待答、%s 组续作改为失败", taken_over, interrupted
        )
    return {
        "ok": True,
        "instanceId": wanted,
        "takenOver": taken_over,
        "interrupted": interrupted,
        "revision": revision_now,
    }
