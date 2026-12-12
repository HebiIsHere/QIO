"""统一提问（ask_user）共享契约 —— 2026-12-12 冻结。

本模块只放**数据结构与纯校验**，不碰数据库、不碰 HTTP、不碰模型：

* A 的 \`agent.questions.store\` / \`service\` 用它们落库与出参；
* B 的 \`agent.questions.tool\` 用它们生成工具参数与工具结果；
* API 的出参形状由 \`QuestionGroup.public()\` 唯一给出（camelCase）。

字段名、状态值、错误码一旦改动，A/B/C/D 与前端会同时失配：只允许追加，
不允许改名（契约见 \`docs/ask-user-contract-20261212.md\`）。
"""

from __future__ import annotations

from typing import Any, Iterable, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

# -- 冻结枚举 ---------------------------------------------------------------

QUESTION_TEXT = "text"
QUESTION_CHOICE = "choice"
QUESTION_KINDS = (QUESTION_TEXT, QUESTION_CHOICE)

MODE_NORMAL = "normal"
MODE_INTERACTIVE = "interactive"
MODES = (MODE_NORMAL, MODE_INTERACTIVE)

DELIVERY_CHAT = "chat"
DELIVERY_PLAN = "plan"
DELIVERY_EXECUTE = "execute"
DELIVERIES = (DELIVERY_CHAT, DELIVERY_PLAN, DELIVERY_EXECUTE)

GROUP_WAITING = "waiting"
GROUP_ANSWERED = "answered"
GROUP_DECLINED = "declined"
GROUP_STATES = (GROUP_WAITING, GROUP_ANSWERED, GROUP_DECLINED)

CONTINUATION_NONE = "none"
CONTINUATION_STARTING = "starting"
CONTINUATION_STARTED = "started"
CONTINUATION_FAILED = "failed"
CONTINUATION_STATES = (
    CONTINUATION_NONE,
    CONTINUATION_STARTING,
    CONTINUATION_STARTED,
    CONTINUATION_FAILED,
)

#: 一组最多几题 / 一个选择题最多几个选项 / 文本答案上限。
MAX_QUESTIONS = 5
MAX_OPTIONS = 8
MAX_PROMPT_CHARS = 1000
MAX_PLACEHOLDER_CHARS = 200
MAX_INTRO_CHARS = 1000
MAX_ANSWER_CHARS = 4000
MAX_REQUEST_ID_CHARS = 128

# -- 错误码（前后端共用；不做中文句子匹配）-----------------------------------

CODE_QUESTION_INVALID = "question_invalid"
CODE_ANSWERS_REQUIRED = "answers_required"
CODE_ANSWER_MISSING = "answer_missing"
CODE_ANSWER_EMPTY = "answer_empty"
CODE_ANSWER_TOO_LONG = "answer_too_long"
CODE_ANSWER_DUPLICATE = "answer_duplicate"
CODE_QUESTION_UNKNOWN = "question_unknown"
CODE_OPTION_REQUIRED = "option_required"
CODE_OPTION_MULTIPLE = "option_multiple"
CODE_OPTION_UNKNOWN = "option_unknown"
CODE_QUESTION_PENDING = "question_pending"
CODE_QUESTION_NOT_FOUND = "question_not_found"
CODE_QUESTION_ALREADY_ANSWERED = "question_already_answered"
CODE_QUESTION_DECLINED = "question_declined"
CODE_CONTINUATION_NOT_READY = "continuation_not_ready"


class QuestionValidationError(ValueError):
    """问题组 / 答案不合法：带稳定 code 与逐题错误，不靠中文匹配。"""

    def __init__(
        self,
        code: str,
        message: str,
        errors: Iterable[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.errors = [dict(item) for item in (errors or [])]


def _raw_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump()
    if isinstance(value, dict):
        return dict(value)
    raise QuestionValidationError(CODE_QUESTION_INVALID, "问题必须是对象")


def _text(value: Any, *, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        raise QuestionValidationError(
            CODE_QUESTION_INVALID, f"文字过长（最多 {limit} 字）"
        )
    return text


class QuestionOption(BaseModel):
    """选择题的一个选项：稳定 id + 展示文字。"""

    model_config = ConfigDict(extra="forbid")

    option_id: str = Field(min_length=1)
    label: str = Field(min_length=1)


class Question(BaseModel):
    """一道题：text（填空）或 choice（单选）。"""

    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1)
    kind: Literal["text", "choice"]
    prompt: str = Field(min_length=1)
    placeholder: str = ""
    options: list[QuestionOption] = Field(default_factory=list)

    def public(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "questionId": self.question_id,
            "kind": self.kind,
            "prompt": self.prompt,
        }
        if self.placeholder:
            payload["placeholder"] = self.placeholder
        if self.kind == QUESTION_CHOICE:
            payload["options"] = [
                {"optionId": option.option_id, "label": option.label}
                for option in self.options
            ]
        return payload


class AnswerItem(BaseModel):
    """一道题的答案：填空给 text，单选给 option_ids（首版恰好一个）。"""

    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1)
    text: str | None = None
    option_ids: list[str] = Field(default_factory=list)

    def public(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"questionId": self.question_id}
        if self.text is not None:
            payload["text"] = self.text
        if self.option_ids:
            payload["optionIds"] = list(self.option_ids)
        return payload


class QuestionGroup(BaseModel):
    """一组问题的完整记录（数据库行的内存形状；服务端内部字段不进 API）。"""

    model_config = ConfigDict(extra="forbid")

    group_id: str
    instance_id: str
    turn_id: str
    topic_id: str = ""
    mode: str = MODE_NORMAL
    delivery: str = DELIVERY_CHAT
    board_id: str = ""
    submission_id: str = ""
    # 原轮用户原文：续作消息与提示词要用。只在服务端使用，不出现在 public()。
    origin_message: str = ""
    intro: str = ""
    questions: list[Question] = Field(default_factory=list)
    answers: list[AnswerItem] = Field(default_factory=list)
    state: str = GROUP_WAITING
    answer_request_id: str = ""
    decline_request_id: str = ""
    continuation_turn_id: str = ""
    continuation_state: str = CONTINUATION_NONE
    continuation_error: str = ""
    continuation_claimed_at: str = ""
    created_at: str = ""
    updated_at: str = ""
    answered_at: str = ""
    declined_at: str = ""

    def can_retry_continuation(self) -> bool:
        return (
            self.state == GROUP_ANSWERED
            and not self.continuation_turn_id
            and self.continuation_state in (CONTINUATION_NONE, CONTINUATION_FAILED)
        )

    def public(self) -> dict[str, Any]:
        """交给前端的唯一形状（camelCase；不含 origin_message / instance_id）。"""
        return {
            "questionGroupId": self.group_id,
            "turnId": self.turn_id,
            "topicId": self.topic_id,
            "mode": self.mode,
            "delivery": self.delivery,
            "boardId": self.board_id,
            "submissionId": self.submission_id,
            "intro": self.intro,
            "questions": [question.public() for question in self.questions],
            "answers": [answer.public() for answer in self.answers],
            "state": self.state,
            "continuation": {
                "state": self.continuation_state,
                "turnId": self.continuation_turn_id,
                "code": "",
                "reason": self.continuation_error,
            },
            "canRetryContinuation": self.can_retry_continuation(),
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "answeredAt": self.answered_at,
            "declinedAt": self.declined_at,
        }


def _parse_options(raw: Any, *, question_index: int) -> list[QuestionOption]:
    if not isinstance(raw, (list, tuple)):
        raise QuestionValidationError(
            CODE_QUESTION_INVALID,
            f"第 {question_index + 1} 题是选择题，必须给出 options 数组",
        )
    options: list[QuestionOption] = []
    for index, item in enumerate(raw):
        data = _raw_dict(item)
        label = str(data.get("label") or data.get("text") or "").strip()
        if not label:
            raise QuestionValidationError(
                CODE_QUESTION_INVALID,
                f"第 {question_index + 1} 题第 {index + 1} 个选项没有文字",
            )
        option_id = str(data.get("optionId") or data.get("option_id") or "").strip()
        options.append(
            QuestionOption(
                option_id=option_id or f"o{index + 1}",
                label=label[:MAX_PROMPT_CHARS],
            )
        )
    if not 2 <= len(options) <= MAX_OPTIONS:
        raise QuestionValidationError(
            CODE_QUESTION_INVALID,
            f"第 {question_index + 1} 题需要 2..{MAX_OPTIONS} 个选项",
        )
    ids = [option.option_id for option in options]
    if len(set(ids)) != len(ids):
        raise QuestionValidationError(
            CODE_QUESTION_INVALID, f"第 {question_index + 1} 题的选项 id 重复"
        )
    return options


def parse_questions(raw: Any) -> list[Question]:
    """把模型给的 questions 规范成带稳定 id 的题目列表（q1, o1 ...）。

    只接受 1..MAX_QUESTIONS 道题；choice 必须有 2..MAX_OPTIONS 个选项且首版单选；
    不接受没见过的字段（由 pydantic extra=forbid 兜住）。不合法抛
    QuestionValidationError（code=question_invalid）。
    """
    if not isinstance(raw, (list, tuple)):
        raise QuestionValidationError(CODE_QUESTION_INVALID, "questions 必须是数组")
    if not 1 <= len(raw) <= MAX_QUESTIONS:
        raise QuestionValidationError(
            CODE_QUESTION_INVALID, f"一次只能问 1..{MAX_QUESTIONS} 道题"
        )
    questions: list[Question] = []
    for index, item in enumerate(raw):
        data = _raw_dict(item)
        kind = str(data.get("kind") or "").strip()
        if kind not in QUESTION_KINDS:
            raise QuestionValidationError(
                CODE_QUESTION_INVALID,
                f"第 {index + 1} 题的 kind 只能是 text 或 choice",
            )
        prompt = _text(data.get("prompt"), limit=MAX_PROMPT_CHARS)
        if not prompt:
            raise QuestionValidationError(
                CODE_QUESTION_INVALID, f"第 {index + 1} 题没有题干"
            )
        placeholder = _text(data.get("placeholder"), limit=MAX_PLACEHOLDER_CHARS)
        options = (
            _parse_options(data.get("options"), question_index=index)
            if kind == QUESTION_CHOICE
            else []
        )
        if kind == QUESTION_TEXT and data.get("options"):
            raise QuestionValidationError(
                CODE_QUESTION_INVALID, f"第 {index + 1} 题是填空题，不能带 options"
            )
        question_id = str(data.get("questionId") or data.get("question_id") or "").strip()
        questions.append(
            Question(
                question_id=question_id or f"q{index + 1}",
                kind=kind,
                prompt=prompt,
                placeholder=placeholder,
                options=options,
            )
        )
    ids = [question.question_id for question in questions]
    if len(set(ids)) != len(ids):
        raise QuestionValidationError(CODE_QUESTION_INVALID, "题目的 questionId 重复")
    return questions


def validate_answers(
    questions: Sequence[Question], raw: Any
) -> tuple[list[AnswerItem], list[dict[str, Any]]]:
    """按原题校验整组答案；返回（规范化答案, 逐题错误）。

    错误形状固定：\`{"questionId": str, "code": str, "message": str}\`（questionId 可能为空串，
    表示整组级错误）。有任何错误时答案列表为空 —— 调用方零写入。
    """
    errors: list[dict[str, Any]] = []

    def fail(question_id: str, code: str, message: str) -> None:
        errors.append(
            {"questionId": str(question_id or ""), "code": code, "message": message}
        )

    if not isinstance(raw, (list, tuple)):
        fail("", CODE_ANSWERS_REQUIRED, "answers 必须是数组")
        return [], errors
    by_id: dict[str, dict[str, Any]] = {}
    ordered = [question for question in questions]
    known = {question.question_id for question in ordered}
    for item in raw:
        try:
            data = _raw_dict(item)
        except QuestionValidationError:
            fail("", CODE_ANSWERS_REQUIRED, "答案必须是对象")
            continue
        question_id = str(
            data.get("questionId") or data.get("question_id") or ""
        ).strip()
        if not question_id or question_id not in known:
            fail(question_id, CODE_QUESTION_UNKNOWN, "答案对应不到原题")
            continue
        if question_id in by_id:
            fail(question_id, CODE_ANSWER_DUPLICATE, "同一道题只能给一个答案")
            continue
        by_id[question_id] = data
    normalized: list[AnswerItem] = []
    for question in ordered:
        data = by_id.get(question.question_id)
        if data is None:
            fail(question.question_id, CODE_ANSWER_MISSING, "这道题还没有回答")
            continue
        if question.kind == QUESTION_TEXT:
            text = data.get("text")
            if text is None:
                fail(question.question_id, CODE_ANSWER_EMPTY, "请填写这道题")
                continue
            value = str(text).strip()
            if not value:
                fail(question.question_id, CODE_ANSWER_EMPTY, "请填写这道题")
                continue
            if len(value) > MAX_ANSWER_CHARS:
                fail(
                    question.question_id,
                    CODE_ANSWER_TOO_LONG,
                    f"答案过长（最多 {MAX_ANSWER_CHARS} 字）",
                )
                continue
            normalized.append(AnswerItem(question_id=question.question_id, text=value))
            continue
        raw_options = data.get("optionIds")
        if raw_options is None:
            raw_options = data.get("option_ids")
        if raw_options is None and data.get("optionId"):
            raw_options = [data.get("optionId")]
        if not isinstance(raw_options, (list, tuple)) or not raw_options:
            fail(question.question_id, CODE_OPTION_REQUIRED, "请选择一个选项")
            continue
        option_ids = [str(item).strip() for item in raw_options if str(item).strip()]
        if len(option_ids) != 1:
            fail(question.question_id, CODE_OPTION_MULTIPLE, "首版选择题只能选一个选项")
            continue
        allowed = {option.option_id for option in question.options}
        if option_ids[0] not in allowed:
            fail(question.question_id, CODE_OPTION_UNKNOWN, "选项不属于这道题")
            continue
        normalized.append(
            AnswerItem(question_id=question.question_id, option_ids=option_ids)
        )
    if errors:
        return [], errors
    return normalized, []


def answer_display(
    questions: Sequence[Question], answers: Sequence[AnswerItem]
) -> list[dict[str, str]]:
    """续作消息用：把答案渲染成「题干 → 回答文字」的稳定事实（不做自然语言推断）。"""
    sections: list[dict[str, str]] = []
    labels: dict[tuple[str, str], str] = {}
    for question in questions:
        for option in question.options:
            labels[(question.question_id, option.option_id)] = option.label
    answer_map = {answer.question_id: answer for answer in answers}
    for question in questions:
        answer = answer_map.get(question.question_id)
        if answer is None:
            continue
        if question.kind == QUESTION_TEXT:
            text = str(answer.text or "").strip()
        else:
            text = "、".join(
                labels.get((question.question_id, option_id), option_id)
                for option_id in answer.option_ids
            )
        sections.append({"prompt": question.prompt, "answer": text})
    return sections
