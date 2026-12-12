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

    def __init__(self, conn: Any, *, instance_id: str) -> None:
        self.conn = conn
        self.instance_id = str(instance_id or "")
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
        try:
            group = question_service.create_group(
                self.conn,
                instance_id=self.instance_id,
                turn_id=str(turn.turn_id),
                topic_id=str(turn.topic_id or ""),
                mode=mode,
                delivery=delivery,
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
        count = len(payload["questions"])
        return ToolResult(
            ok=True,
            status=ToolStatus.AWAITING_INPUT.value,
            protocol_version=1,
            code=question_models.CODE_QUESTION_PENDING,
            data=payload,
            content=(
                f"已向用户提出 {count} 个问题，等待回答。"
                "本轮先停在这里；用户提交回答后会自动继续原请求，"
                "不要重复提问，也不要替用户作答。"
            ),
        )
