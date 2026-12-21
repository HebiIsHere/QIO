# -*- coding: utf-8 -*-
"""统一提问工具 `ask_user`：模型提出一组问题，界面用弹窗整组收集。

契约：docs/ask-user-contract-20261212.md §4 / §6。

* 参数（`AskUserArgs`）只描述「问什么」：1..5 道题，填空 `text` 或单选 `choice`，
  可按任意顺序混排；题目 id / 选项 id 由 `agent.questions.models.parse_questions`
  统一规范（q1 / o1 ...），模型不能自报。
* 身份（轮次 / 话题 / 模式 / 交付方式 / 板面 / 提交 / 原请求）只从
  `agent.questions.runtime` 的当前轮上下文取，**绝不接受模型自报**。
* 成功结果的 status 固定为 `awaiting_input`、code 固定为 `question_pending`：
  主循环只认「工具名 ask_user + 成功 + awaiting_input」这一组事实来暂停本轮；
  其它工具的 awaiting_input 语义保持不变。
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent import prompts
from agent.questions import models as question_models
from agent.questions import runtime as question_runtime
from agent.questions import service as question_service
from agent.tools.base import Tool, ToolResult, ToolStatus
from agent.tools.contracts import json_schema_for, validate_model

logger = logging.getLogger(__name__)

#: 工具名（主循环的暂停判据只认它，唯一来源）。
TOOL_NAME = "ask_user"

#: 工具级失败码（问题协议本身的错误码仍只来自 models.py）。
CODE_QUESTION_UNAVAILABLE = "question_unavailable"


class AskUserOption(BaseModel):
    """选择题的一个选项：只给展示文字，选项 id 由程序分配。"""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(
        min_length=1,
        description="选项文字（面向用户，简短明确）",
    )


class AskUserQuestion(BaseModel):
    """一道题：填空（text）或单选（choice）。"""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["text", "choice"] = Field(
        description="题型：text 填空，choice 单选"
    )
    prompt: str = Field(min_length=1, description="题干：必须能独立读懂")
    placeholder: str = Field(
        default="", description="填空题的输入提示（可选，不代替题干）"
    )
    options: list[AskUserOption] = Field(
        default_factory=list,
        description="选择题的 2..8 个选项；填空题不要给",
    )


class AskUserArgs(BaseModel):
    """ask_user 的参数：一组 1..5 道题，整组一次提交。"""

    model_config = ConfigDict(extra="forbid")

    intro: str = Field(
        default="", description="可选的一句总说明（不重复题干）"
    )
    questions: list[AskUserQuestion] = Field(
        min_length=1,
        max_length=question_models.MAX_QUESTIONS,
        description="本次要一次问清的 1..5 道题",
    )


def _questions_changed_event(payload: dict[str, Any]) -> Any | None:
    """构造 QUESTIONS_CHANGED 事件（事件枚举由 A 在 api/events.py 定义）。

    枚举还没就位时返回 None（**不伪造**一个第二套事件名）：调用方只跳过广播，
    问题组已经真实落库，用户刷新 / 重连仍能从 GET /api/questions/pending 恢复。
    """
    from agent.api import events as api_events

    event_type = getattr(api_events.EventType, "QUESTIONS_CHANGED", None)
    if event_type is None:
        return None
    return api_events.make_event(event_type, payload)


def _change_fact(group: dict[str, Any]) -> dict[str, Any]:
    """QUESTIONS_CHANGED 的载荷（契约 §8：{questionGroupId, state, mode, delivery}）。

    优先用 A 的 service.change_fact(public)（唯一来源）；A 的实现还没合入时按契约
    同一组四个键兜底，绝不另写一套字段名。
    """
    maker = getattr(question_service, "change_fact", None)
    if callable(maker):
        try:
            fact = maker(group)
            if isinstance(fact, dict) and fact:
                return dict(fact)
        except Exception:  # noqa: BLE001 - 载荷构造失败退回同一组契约字段
            logger.warning("question_service.change_fact failed", exc_info=True)
    return {
        "questionGroupId": str(group.get("questionGroupId") or ""),
        "state": str(group.get("state") or ""),
        "mode": str(group.get("mode") or ""),
        "delivery": str(group.get("delivery") or ""),
    }


def _failure(
    code: str,
    message: str,
    *,
    errors: list[dict[str, Any]] | None = None,
) -> ToolResult:
    """工具级失败：ok=False、status=failed，绝不带 awaiting_input（不触发暂停）。"""
    data: dict[str, Any] = {"ok": False}
    if errors:
        data["errors"] = list(errors)
    return ToolResult(
        ok=False,
        status=ToolStatus.FAILED.value,
        protocol_version=1,
        code=code,
        error=message,
        content=message,
        data=data,
        recoverable=True,
    )


class AskUserTool(Tool):
    """把一组问题写进 question_groups，并让界面弹窗整组收集答案。"""

    name = TOOL_NAME
    description = prompts.PROMPTS["ASK_USER_TOOL_DESCRIPTION"]
    # 提问会写库并改变本轮的交付方式：不与其它工具并行执行。
    is_concurrency_safe = False

    def __init__(self, conn: Any, *, instance_id: str, bus: Any = None) -> None:
        self.conn = conn
        self.instance_id = str(instance_id or "")
        # 事件总线（可选）：提问落库成功后广播 QUESTIONS_CHANGED，前端据此 refresh；
        # 没有总线（子任务 / 单测）时只是不广播，问题组仍然真实落库。
        self.bus = bus
        self.arg_model = AskUserArgs
        self.parameters = json_schema_for(AskUserArgs)

    async def run(self, **kwargs: Any) -> ToolResult:
        args, errors = validate_model(AskUserArgs, kwargs)
        if args is None:
            return _failure(
                question_models.CODE_QUESTION_INVALID,
                "提问参数不合法，请修正后重试：" + "；".join(errors[:5]),
                errors=[
                    {"questionId": "", "code": question_models.CODE_QUESTION_INVALID,
                     "message": item}
                    for item in errors[:10]
                ],
            )
        try:
            turn = question_runtime.require_question_turn()
        except question_runtime.QuestionTurnUnavailable as exc:
            return _failure(exc.code, str(exc))
        try:
            questions = question_models.parse_questions(
                [item.model_dump() for item in args.questions]
            )
        except question_models.QuestionValidationError as exc:
            return _failure(
                exc.code,
                "问题不合法，请修正后重试：" + str(exc.message or exc),
                errors=list(exc.errors),
            )
        mode = question_runtime.normalize_mode(turn.mode)
        delivery = question_runtime.normalize_delivery(turn.delivery)
        # question_groups.delivery 的 CHECK 只有 chat|plan（契约 §3）：执行轮（execute）
        # 的问题组按 plan 记录，续作入口再按「是否有活跃意图认领」还原成执行轮
        # （见 AppContext.start_question_continuation）—— 不另造非法枚举值。
        group_delivery = (
            question_models.DELIVERY_CHAT
            if delivery == question_models.DELIVERY_CHAT
            else question_models.DELIVERY_PLAN
        )
        try:
            group = question_service.create_group(
                self.conn,
                instance_id=self.instance_id,
                turn_id=str(turn.turn_id),
                topic_id=str(turn.topic_id or ""),
                mode=mode,
                delivery=group_delivery,
                board_id=str(turn.board_id or ""),
                submission_id=str(turn.submission_id or ""),
                origin_message=str(turn.origin_message or ""),
                intro=str(args.intro or "").strip(),
                questions=questions,
            )
        except question_models.QuestionValidationError as exc:
            return _failure(
                exc.code,
                "问题没有提交成功：" + str(exc.message or exc),
                errors=list(exc.errors),
            )
        except Exception as exc:  # noqa: BLE001 - 单次提问失败不能打崩主循环
            from agent.trace.redact import sanitize_error_text

            reason = sanitize_error_text(str(exc))
            logger.warning("ask_user create_group failed: %s", reason)
            return _failure(
                CODE_QUESTION_UNAVAILABLE,
                "提问没有提交成功（服务端保存失败），请稍后重试："
                + reason[:160],
            )
        payload = {
            "questionGroupId": str(group.get("questionGroupId") or ""),
            "state": str(group.get("state") or question_models.GROUP_WAITING),
            "questions": list(group.get("questions") or []),
        }
        await self._publish_change(group)
        count = len(payload["questions"])
        return ToolResult(
            ok=True,
            status=ToolStatus.AWAITING_INPUT.value,
            protocol_version=1,
            code=question_models.CODE_QUESTION_PENDING,
            data=payload,
            content=(
                f"已向用户提出 {count} 个问题，等待回答。"
                "本轮停在这里；收起弹窗或稍后回答仍是等待，明确不回答是拒答，均不是正式提交。"
                "只有用户正式提交整组回答后才由程序按真实续作状态继续原请求，答案已保存不等于续作成功。"
                "不要重复提问，也不要替用户作答。"
            ),
        )

    async def _publish_change(self, group: dict[str, Any]) -> None:
        """广播 QUESTIONS_CHANGED（契约 §8）：失败只记日志，不改工具结果。"""
        if self.bus is None:
            return
        event = _questions_changed_event(_change_fact(group))
        if event is None:
            logger.info("QUESTIONS_CHANGED 事件枚举不可用：本次跳过广播")
            return
        try:
            await self.bus.publish(event)
        except Exception:  # noqa: BLE001 - 广播失败不影响已经落库的提问
            logger.warning("QUESTIONS_CHANGED 广播失败", exc_info=True)
