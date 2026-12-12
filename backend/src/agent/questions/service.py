"""统一提问的持久化与接口语义（A 实现；签名冻结 2026-12-12）。

本模块是**唯一**读写 \`question_groups\` 的地方；工具（B）与 HTTP 路由（A）都只调用这里。
所有函数都必须：

* 只按库中的真实状态判断（不做「时间接近 / 最近一条」推断）；
* 幂等：同一 request_id 重复到达返回首次结果（\`replayed=True\`），不重复落行、不重复续作；
* 不创建 turn：续作轮由调用方给的 \`start_continuation\` 回调负责（B 的实现）。
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from agent.questions.models import QuestionGroup

#: B 提供的续作启动回调；输入是已经 answered 的组，返回续作事实。
ContinuationStarter = Callable[[QuestionGroup], dict[str, Any]]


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
    raise NotImplementedError("A: create_group")


def get_group(conn: Any, group_id: str) -> QuestionGroup | None:
    """按 id 读整组；没有 / 空 id 返回 None（数据库错误如实抛出）。"""
    raise NotImplementedError("A: get_group")


def pending_group(conn: Any, *, instance_id: str) -> dict[str, Any] | None:
    """实例级待答视图：waiting 优先，否则可重试续作的 answered；都没有返回 None。

    返回 \`{"group": QuestionGroup.public(), "retryable": bool}\`。
    """
    raise NotImplementedError("A: pending_group")


def active_gate(conn: Any, *, instance_id: str) -> dict[str, Any] | None:
    """门禁用只读检查：存在 waiting 组时返回其 public()，否则 None。"""
    raise NotImplementedError("A: active_gate")


def submit_answers(
    conn: Any,
    group_id: str,
    *,
    answers: Any,
    request_id: str,
    start_continuation: ContinuationStarter | None,
) -> dict[str, Any]:
    """校验并保存整组答案，然后（CAS 占用后）触发一次续作。

    返回 \`{"ok": True, "state", "replayed", "continuation": {...}, "group": public}\`；
    非法答案抛 \`QuestionValidationError\`（含 errors）；状态冲突抛 \`QuestionStateError\`。
    """
    raise NotImplementedError("A: submit_answers")


def decline_group(
    conn: Any, group_id: str, *, request_id: str
) -> dict[str, Any]:
    """明确不回答：waiting -> declined（幂等）。返回 {ok, state, replayed, group}。"""
    raise NotImplementedError("A: decline_group")


def retry_continuation(
    conn: Any,
    group_id: str,
    *,
    request_id: str,
    start_continuation: ContinuationStarter | None,
) -> dict[str, Any]:
    """已保存答案后续作失败的重试；不重写答案。返回同 submit_answers 的形状。"""
    raise NotImplementedError("A: retry_continuation")


def recover(conn: Any, *, instance_id: str) -> dict[str, Any]:
    """启动恢复：接管遗留 waiting 组；把遗留 starting 续作改成 failed/interrupted。"""
    raise NotImplementedError("A: recover")


class QuestionStateError(RuntimeError):
    """组状态与请求不相容（已答复 / 已拒答 / 续作已放行等）；带稳定 code。"""

    def __init__(self, code: str, message: str, *, group: QuestionGroup | None = None) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.group = group
