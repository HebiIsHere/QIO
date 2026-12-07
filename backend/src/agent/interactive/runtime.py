# -*- coding: utf-8 -*-
"""阶段三冻结：互动模式的可信运行上下文（程序绑定，模型不可覆盖）。

契约：docs/qio-refactor-contract.md §13.2 / §13.4。

主循环在每一轮开始/结束时由 Lead 的接线设置本上下文；板面工具只从这里取
当前板面、提交、意图与授权范围，**不接受模型自报 board_id / 模式 / 权限**。
普通模式没有本上下文 → 板面工具一律拒绝（normal_mode 不可用）。

本模块不读数据库、不调用模型；只保存本轮程序已经验证过的绑定事实。
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

MODE_NORMAL = "normal"
MODE_INTERACTIVE = "interactive"

# --- 本轮卡片读取事实（R29 修复轮 B：引用锁定 QIO 实际读到的版本）--------------
#
# board_read_cards 把「本轮**实际返回给模型**、且在可见范围内的卡片」记到这里；
# 引用工具只从这份程序记账里取候选，不再重新读当前板面。记录按 turn 隔离：
# set_board_turn 时新建账本，reset_board_turn 时清空；账本对象在子任务间共享
# （工具里追加的是同一个列表），因此并发只读工具不会互相覆盖。
#
# 只记账、不判定：权限与可见范围仍由 board_read_cards 的读取路径负责，
# 本模块不读数据库、不调用模型。

#: 一轮最多记录多少条读取事实（超过上限只丢弃新事实，不改写已有事实）。
MAX_CARD_READ_FACTS = 512

#: 读取版本的事实来源：卡片对象自带的 version（board_read_cards 返回的版本）。
CARD_READ_VERSION_OBJECT = "card_object"
#: 读取版本的事实来源：真实归档记录的 content_version（历史版阅读路径）。
CARD_READ_VERSION_ARCHIVE = "archive"
CARD_READ_VERSION_SOURCES = (CARD_READ_VERSION_OBJECT, CARD_READ_VERSION_ARCHIVE)


@dataclass(frozen=True)
class BoardTurnContext:
    """一轮互动请求的可信绑定（全部由程序在受理 / 续作时验证后写入）。"""

    turn_id: str
    mode: str
    board_id: str = ""
    submission_id: str = ""
    #: 原提交的话题 / 续作身份（由程序从提交记录与 turn 绑定恢复）。
    topic_id: str = ""
    #: 本轮真实用户消息（卡片引用必须挂到这条消息；由程序在装配后写入）。
    user_message_id: str = ""
    attempt: int = 1
    #: 本次续作要执行的已确认意图；空表示本轮是提案 / 澄清轮。
    intent_ids: tuple[str, ...] = ()
    #: 已确认意图的授权范围快照（intent_id -> scope 字典），仅供程序核对展示，
    #: 工具不得据此放宽服务层自己的授权检查。
    authorized_scopes: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def interactive(self) -> bool:
        return self.mode == MODE_INTERACTIVE and bool(self.board_id)


class BoardToolUnavailable(RuntimeError):
    """当前轮没有可信互动绑定（普通模式 / 绑定缺失 / 板面不可用）。"""

    def __init__(self, message: str, *, code: str = "interactive_unavailable") -> None:
        super().__init__(message)
        self.code = code


_current: ContextVar[BoardTurnContext | None] = ContextVar(
    "qio_board_turn_context", default=None
)

#: 本轮已通过 board_wait_for_input 交付给用户的问题（Lead 的接线在轮末统一
#: 作为正常对话呈现一次；模型不需要再次生成同一问题）。
_delivered_questions: ContextVar[list[dict[str, Any]]] = ContextVar(
    "qio_board_delivered_questions", default=[]
)


@dataclass(frozen=True)
class BoardTurnToken:
    """set_board_turn 返回的恢复令牌（可信绑定与读取账本各自独立恢复）。"""

    turn: Token
    reads: Token


def set_board_turn(context: BoardTurnContext) -> BoardTurnToken:
    """设置本轮绑定；返回的 token 交给 reset_board_turn 恢复。

    同时为本轮新建一份空的「卡片读取账本」：上一轮的读取事实绝不继承到下一轮。
    """
    reads_token = _card_reads.set(
        _CardReadLedger(turn_id=str(getattr(context, "turn_id", "") or ""))
    )
    turn_token = _current.set(context)
    return BoardTurnToken(turn=turn_token, reads=reads_token)


def reset_board_turn(token: Any) -> None:
    """恢复 set_board_turn 之前的上下文（兼容旧调用方直接传 ContextVar token）。"""
    if isinstance(token, BoardTurnToken):
        _current.reset(token.turn)
        _card_reads.reset(token.reads)
        return
    _current.reset(token)
    _card_reads.set(None)


def current_board_turn() -> BoardTurnContext | None:
    return _current.get()


def require_board_turn() -> BoardTurnContext:
    """工具入口用：没有可信绑定就拒绝，绝不接受模型自报的板面身份。"""
    context = _current.get()
    if context is None:
        raise BoardToolUnavailable(
            "当前轮没有可信的互动板面绑定：普通对话模式或绑定缺失，本次板面操作未执行。"
        )
    if not context.interactive:
        raise BoardToolUnavailable(
            "当前轮不是互动模式或缺少板面身份，本次板面操作未执行。"
        )
    return context


def record_delivered_question(question: str, *, missing_fields: list[str] | None = None) -> None:
    """记录一条已交付的问题（由 board_wait_for_input 调用）。"""
    items = list(_delivered_questions.get() or [])
    items.append(
        {
            "question": str(question or "").strip(),
            "missing_fields": list(missing_fields or []),
        }
    )
    _delivered_questions.set(items)


def take_delivered_questions() -> list[dict[str, Any]]:
    """轮末取出并清空已交付问题（Lead 接线的持久化 / 呈现路径使用）。"""
    items = list(_delivered_questions.get() or [])
    _delivered_questions.set([])
    return items


def clear_delivered_questions() -> None:
    _delivered_questions.set([])


# --- 本轮卡片读取账本 -------------------------------------------------------


@dataclass(frozen=True)
class CardReadFact:
    """board_read_cards 本轮**实际返回给模型**的一版卡片（不可变事实）。

    字段含义：

    - board_id / card_id / source / basis / submission_id / topic_id：读取发生在哪一轮、
      从哪个板面与来源（请求 latest / submission）以及本轮真实的读取依据
      （current = 当前已保存板面，submission = 提交冻结快照）；
    - card_version + version_source：模型在读取结果里**看到的版本**以及它的来源
      （card_object = 卡片对象 version）；归档 content_version 只在历史版阅读路径
      出现（version_source=archive + archive_version）；
    - content_identity：冻结快照的内容身份（不读文件字节，只用于去重与判断
      「同卡多版本是不是真的不同内容」）；
    - card / file_facts：可归档的冻结快照（卡片 dict 与已校验的附件身份事实），
      引用时只从这里取内容，不再读当前板面；
    - read_index / read_at：本轮读取顺序与时间。
    """

    board_id: str
    card_id: str
    card_version: int
    version_source: str
    content_identity: str
    source: str
    basis: str
    submission_id: str
    topic_id: str
    card: dict[str, Any]
    file_facts: dict[str, Any]
    archive_id: str
    archive_version: int | None
    read_index: int
    read_at: str

    def public(self) -> dict[str, Any]:
        """给工具结果 / 诊断用的轻量读取事实（不含卡片正文）。"""
        return {
            "card_id": self.card_id,
            "card_version": self.card_version,
            "version_source": self.version_source,
            "source": self.source,
            "basis": self.basis,
            "submission_id": self.submission_id,
            "read_index": self.read_index,
            "read_at": self.read_at,
            "archive_id": self.archive_id,
            "archive_version": self.archive_version,
        }


@dataclass
class _CardReadLedger:
    """一轮的读取账本（对象在子任务间共享；记录的是追加，不改写旧事实）。"""

    turn_id: str
    facts: list[CardReadFact] = field(default_factory=list)
    seq: int = 0


_card_reads: ContextVar[_CardReadLedger | None] = ContextVar(
    "qio_card_read_ledger", default=None
)


def _current_read_ledger() -> _CardReadLedger | None:
    """当前上下文里的账本；与当前可信 turn 不一致时返回 None（不跨轮复用）。"""
    ledger = _card_reads.get()
    if ledger is None:
        return None
    context = _current.get()
    turn_id = str(getattr(context, "turn_id", "") or "")
    if turn_id and ledger.turn_id and ledger.turn_id != turn_id:
        return None
    return ledger


def clear_card_reads() -> None:
    """清空本轮读取事实（测试 / 轮末清理用；不影响可信绑定）。"""
    context = _current.get()
    _card_reads.set(
        _CardReadLedger(turn_id=str(getattr(context, "turn_id", "") or ""))
        if context is not None
        else None
    )


def current_card_reads() -> list[CardReadFact]:
    """本轮**实际读到**的卡片事实（按读取顺序；没有绑定 / 别的轮 → 空）。"""
    ledger = _current_read_ledger()
    return list(ledger.facts) if ledger is not None else []


def card_read_candidates(card_id: str) -> list[CardReadFact]:
    """本轮读到某张卡的全部事实（按读取顺序）。"""
    target = str(card_id or "")
    return [fact for fact in current_card_reads() if fact.card_id == target]


def _fact_from_entry(entry: Mapping[str, Any], *, read_index: int) -> CardReadFact | None:
    """把工具层给的读取条目收敛成不可变事实；缺关键字段就不记账（不猜）。"""
    if not isinstance(entry, Mapping):
        return None
    board_id = str(entry.get("board_id") or "")
    card_id = str(entry.get("card_id") or "")
    snapshot = entry.get("card")
    if not board_id or not card_id or not isinstance(snapshot, Mapping):
        return None
    try:
        card_version = int(entry.get("card_version") or 0)
    except (TypeError, ValueError):
        return None
    version_source = str(entry.get("version_source") or CARD_READ_VERSION_OBJECT)
    archive_id = str(entry.get("archive_id") or "")
    raw_archive_version = entry.get("archive_version")
    try:
        archive_version = int(raw_archive_version) if raw_archive_version is not None else None
    except (TypeError, ValueError):
        archive_version = None
    file_facts = entry.get("file_facts")
    return CardReadFact(
        board_id=board_id,
        card_id=card_id,
        card_version=card_version,
        version_source=version_source,
        content_identity=str(entry.get("content_identity") or ""),
        source=str(entry.get("source") or "latest"),
        basis=str(entry.get("basis") or ""),
        submission_id=str(entry.get("submission_id") or ""),
        topic_id=str(entry.get("topic_id") or ""),
        card=dict(snapshot),
        file_facts=dict(file_facts) if isinstance(file_facts, Mapping) else {},
        archive_id=archive_id,
        archive_version=archive_version,
        read_index=read_index,
        read_at=str(entry.get("read_at") or "") or datetime.now(timezone.utc).isoformat(),
    )


def record_card_reads(entries: Iterable[Mapping[str, Any]]) -> list[CardReadFact]:
    """记录 board_read_cards **实际返回给模型**的卡片读取事实。

    - 没有可信互动绑定 / 非互动模式 → 不记录（返回空列表）；
    - 同一张卡、同一版本、同一内容身份、同一归档的重复读取只记一次；
    - 超过 MAX_CARD_READ_FACTS 后丢弃新事实，绝不覆盖已有事实。
    """
    context = _current.get()
    if context is None or not context.interactive:
        return []
    ledger = _current_read_ledger()
    if ledger is None:
        ledger = _CardReadLedger(turn_id=str(context.turn_id or ""))
        _card_reads.set(ledger)
    written: list[CardReadFact] = []
    for raw in entries or []:
        if len(ledger.facts) >= MAX_CARD_READ_FACTS:
            break
        if not isinstance(raw, Mapping):
            continue
        probe = _fact_from_entry(raw, read_index=ledger.seq + 1)
        if probe is None:
            continue
        key = (
            probe.board_id,
            probe.card_id,
            probe.card_version,
            probe.content_identity,
            probe.archive_id,
        )
        if any(
            (fact.board_id, fact.card_id, fact.card_version, fact.content_identity, fact.archive_id)
            == key
            for fact in ledger.facts
        ):
            continue
        ledger.seq += 1
        fact = _fact_from_entry(raw, read_index=ledger.seq)
        if fact is None:  # pragma: no cover - probe 已通过，这里不会失败
            continue
        ledger.facts.append(fact)
        written.append(fact)
    return written
