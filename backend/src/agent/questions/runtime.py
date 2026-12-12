# -*- coding: utf-8 -*-
"""统一提问（ask_user）当前轮的可信运行上下文（程序绑定，模型不可覆盖）。

契约：docs/ask-user-contract-20261212.md §4 / §6。

主循环在**每一轮**执行期由 `turn_orchestrator.execute_loop` 设置本上下文、轮末恢复；
`ask_user` 工具只从这里取 turn_id / topic / mode / delivery / board_id / submission_id /
origin_message，**绝不接受模型自报**的板面、话题或轮次身份。

本模块不读数据库、不调用模型：只保存本轮程序已经验证过的绑定事实。
普通对话没有板面绑定 → `board_id` / `submission_id` 为空、`mode="normal"`。
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

MODE_NORMAL = "normal"
MODE_INTERACTIVE = "interactive"
MODES = (MODE_NORMAL, MODE_INTERACTIVE)

DELIVERY_CHAT = "chat"
DELIVERY_PLAN = "plan"
DELIVERY_EXECUTE = "execute"
DELIVERIES = (DELIVERY_CHAT, DELIVERY_PLAN, DELIVERY_EXECUTE)


@dataclass(frozen=True)
class QuestionTurnContext:
    """一轮提问的可信绑定（全部由程序在受理 / 续作时验证后写入）。"""

    turn_id: str
    mode: str = MODE_NORMAL
    topic_id: str = ""
    delivery: str = DELIVERY_CHAT
    board_id: str = ""
    submission_id: str = ""
    #: 本轮用户原文（普通轮）或原请求（续作轮）：写进问题组，续作消息要用。
    origin_message: str = ""

    @property
    def interactive(self) -> bool:
        return self.mode == MODE_INTERACTIVE and bool(self.board_id)


class QuestionTurnUnavailable(RuntimeError):
    """当前轮没有可信提问绑定（子任务 / 旧调用方 / 绑定缺失）。"""

    def __init__(self, message: str, *, code: str = "question_unavailable") -> None:
        super().__init__(message)
        self.code = str(code)


_current: ContextVar[QuestionTurnContext | None] = ContextVar(
    "qio_question_turn_context", default=None
)


def set_question_turn(context: QuestionTurnContext) -> Token:
    """设置本轮提问绑定；返回的 token 交给 reset_question_turn 恢复。"""
    return _current.set(context)


def reset_question_turn(token: Any) -> None:
    """恢复 set_question_turn 之前的上下文（轮末清理也用它兜底）。"""
    if token is None:
        _current.set(None)
        return
    try:
        _current.reset(token)
    except (ValueError, LookupError):  # pragma: no cover - 跨 context 复用的兜底
        _current.set(None)


def current_question_turn() -> QuestionTurnContext | None:
    return _current.get()


def require_question_turn() -> QuestionTurnContext:
    """工具入口用：没有可信绑定就拒绝，绝不接受模型自报的轮次 / 板面身份。"""
    context = _current.get()
    if context is None:
        raise QuestionTurnUnavailable(
            "当前轮没有可信的提问上下文（子任务或旧调用方），本次提问没有提交。"
        )
    if not str(context.turn_id or "").strip():
        raise QuestionTurnUnavailable(
            "当前轮缺少轮次身份，本次提问没有提交。"
        )
    return context


def normalize_delivery(value: Any) -> str:
    """交付方式只接受冻结枚举；缺失 / 非法一律按 chat（普通对话）。"""
    text = str(value or "").strip()
    return text if text in DELIVERIES else DELIVERY_CHAT


def normalize_mode(value: Any) -> str:
    text = str(value or "").strip()
    return text if text in MODES else MODE_NORMAL
