"""Agent loop state machine.

States: PLANNING -> (TOOL_EXEC -> OBSERVING -> PLANNING) | DONE
Termination: no tool calls requested, or budget exhausted (STOPPED unless
force_continue). Tool failures are isolated per call (WARNING events).
Memory hooks are placeholders until M6/M7.

工具执行走 ToolRegistry 的执行管线（tool/start → pre/execute/post → tool/result
→ tool/end）：本循环在构造时把内部事件转发为 SSE 的 TOOL_START/TOOL_END，
并在 tool/result 监听器里执行 tool_trace 审计；turn 结束时卸载监听器。

本循环**不**发 TURN_START / TURN_END：turn 的生命周期由 core/turn.py 的
TurnManager 单独负责（子 agent、维护任务也复用本循环，它们不是 turn，
以前会把主 turn 的界面状态提前结束掉）。

取消语义：`is_cancelled` 在每个模型调用 / 工具调用 / 迭代边界被检查；
一旦取消，本循环立刻停止，不再发起任何新的模型或工具调用。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

from agent.adapters.errors import UnsupportedCapability
from agent.adapters.base import (
    STREAM_DONE,
    STREAM_TEXT,
    STREAM_TOOL_CALL,
    AdapterMode,
    AudioPart,
    BaseAdapter,
    ChatMessage,
    Completion,
    ImagePart,
    StreamDelta,
    ToolSpec,
    VideoPart,
)
from agent.api.events import EventType, make_event
from agent.api.bus import EventBus
from agent.core.budget import IterationBudget, default_iterations
from agent.core.guard import GuardVerdict, RunawayGuard
from agent.core.narrative import parse_narrative
from agent.core.turn import short_turn_id
from agent.core import tool_feedback
from agent.core.tool_state import CANCELLED, FAILED, SUCCESS, ToolExecutionState
from agent.core.turn_facts import TurnFacts
from agent.core.answer_buffer import AnswerBuffer
from agent.core.answer_segments import (
    STATUS_COMPLETE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_SEALED,
    STATUS_STOPPED,
    STATUS_STREAMING,
    AnswerSegment,
    answer_identity_fields,
    continuation_answer_id,
    logical_answer,
    primary_answer_id,
)
from agent.core.progress import ProgressTracker
from agent.trace.redact import sanitize_error_text
from agent.services.topic_operation import (
    TOPIC_TOOL_KINDS,
    TopicPhase,
    TopicStages,
    publishes_formal_answer,
)
from agent import prompts
from agent.prompts import ANSWER_MARKER
from agent.tools.registry import ToolRegistry
from agent.tools.base import ToolResult, ToolStatus
from agent.questions.tool import TOOL_NAME as ASK_USER_TOOL_NAME

logger = logging.getLogger(__name__)


def _terminal_tool_status(data: dict) -> str:
    """管线结束事件 → 工具终态语义。

    取消是独立语义（`cancelled`），不能因为 `ok=False` 就并进 `failed`。
    """
    if data.get("cancelled"):
        return CANCELLED
    return SUCCESS if data.get("ok") else FAILED


def _usage_accounting():
    """惰性取记账模块：core/ 不在导入期依赖凭据库（既有导入顺序约束）。"""
    from agent.credentials import usage

    return usage


# 发布节奏（plan §2.1）：累计快照最多攒这么久 / 这么多字符就发一次（先到者为准）。
# 这里**没有**分类窗口：正文一到达就进过程区，角色只在「这次调用结束」这个
# 系统事实上定论（见 _AssistantStream 与 plan §1.1，2026-10-06 审计修复）。
PUBLISH_MS = 40
PUBLISH_CHARS = 24
# Phase 3C（R1）：正式正文流式交付期间的周期暂存节流（秒）；强制暂存不受它限制。
STAGE_INTERVAL_S = 1.2

# 内容角色协议（第五轮契约 §1.1）：**角色只由模型在正文开头的声明决定**
# （prompts.ANSWER_MARKER），不由调用类型、延迟、字数、是否含代码块猜。
# 说明文字集中在 agent/prompts.py，由这一个常量注入三档（text 档进 system prompt，
# native / anthropic 由 _call_hint() 每次调用作为最后一条 system 消息发出）。
#
# 控制前缀（判定声明所需的全部字符）：声明本身 + 其后可能的 LF / CRLF。
# **只有这些字符参与角色判定**，任何超出部分都是正文（契约 §1.2）—— 旧实现把
# 「累计收到的正文长度」当成「声明是否有效」的证据（len(probe) > 32 → 未声明），
# 于是「合法声明 + 长正文同一大分块」被整段判成未声明，连声明一起泄漏。
PROBE_LIMIT = len(ANSWER_MARKER) + 2


def _split_declared_answer(text: str) -> tuple[bool, str]:
    """整段正文按内容角色协议解析：返回 (是否声明了回答, 去掉声明后的正文)。

    契约 §1.1 第 1、5 条：声明必须**在开头**（大小写不敏感，其后可跟一个换行）；
    不在开头 / 被拆坏 / 重复出现 → 非法，按「未声明」处理（原文照实保留，
    不猜测、不改写、不丢字）。
    """
    if not text:
        return False, text
    marker = ANSWER_MARKER.lower()
    if text[: len(ANSWER_MARKER)].lower() != marker:
        return False, text
    rest = text[len(ANSWER_MARKER):]
    if rest.startswith("\r\n"):
        rest = rest[2:]
    elif rest.startswith("\n") or rest.startswith("\r"):
        rest = rest[1:]
    if rest[: len(ANSWER_MARKER)].lower() == marker:
        return False, text  # 重复声明 = 非法
    return True, rest


def _redact_published(text: str, *, holdback: bool) -> str:
    """对外发布的正文统一脱敏（冻结契约 C3）。

    holdback=True（流式增量）时，先扣留「可能是某个已登记敏感值开头」的最长
    尾部，再走 redact_text；等后续分块打破对齐（或收尾）再放行。没有登记敏感值
    时扣留长度为 0 —— 正常流式完全不受影响，不退化为整段生成后显示。
    """
    if not text:
        return text
    from agent.trace.redact import redact_text, undecided_tail_length

    if holdback:
        tail = undecided_tail_length(text)
        if tail:
            text = text[: len(text) - tail]
    return redact_text(text)


# 结束语义（冻结契约 C2）里由模型调用本身产生的 reason_code：只有最后一次调用
# 的结束事实才算数，一次后续的正常结束（例如兜底回答）会把它们清掉。
_TERMINATION_CODES = frozenset({"incomplete_stream", "length_limit", "content_filter"})


class _StreamEnd:
    """流结束哨兵（消费侧据此收口）。"""

    __slots__ = ()


class _StreamError:
    """adapter 在流中抛出的异常（原样交给消费侧，不在这里吞掉）。"""

    __slots__ = ("error",)

    def __init__(self, error: Exception) -> None:
        self.error = error


class _UnsupportedStream:
    """adapter 声明支持流式、实际抛了 NotImplementedError（走整段降级）。"""

    __slots__ = ("error",)

    def __init__(self, error: Exception) -> None:
        self.error = error


_STREAM_END = _StreamEnd()


class _AssistantStream:
    """一条模型调用（一个 delta_id）对应的流式发布器（第四轮契约 §1.1）。

    角色规则：**只看这次调用带不带工具** —— 发起之前就知道，不含任何启发式：

    角色**只由模型在正文开头的声明决定**（第五轮契约 §1.1），按最长可能前缀
    流式判定（最多 MARKER_PROBE_CHARS 字节即可判定）：

    * 缓冲与声明**完全匹配** → role = "answer"：声明之后的正文**实时**进正式回答区
      （``interim=false, streaming=true``）；调用结束时同一 delta_id 再发一条
      ``streaming=false`` 的累计快照做**收尾校准**（校准不是首次展示来源）。
    * 缓冲与声明**前缀不再匹配** → **按「未声明」处理**（契约 §1.2：不得因为前缀
      不匹配就立刻把正文放进过程区）：role = "undeclared"，正文进有界缓冲
      （内存 ≤ UNDECLARED_MEMORY_LIMIT 个 UTF-8 字节，超出部分落临时暂存 ——
      上限**只管理资源、不决定角色**，超限不改判、也不构成「有工具调用」的证据）。
      只有**出现工具调用**才会让缓冲中的正文提前按工作调用实时放行到过程区；
      这一批工具的阶段就位后由 flush_interim 用同一个 delta_id 补上
      ``stage_id`` / ``call_ids``（同一份文字，不产生第二个气泡）。
    * 未声明正文在调用结束时：有工具调用 → 过程说明，放行到过程区（不丢字）；
      无工具调用 → 正式回答，**一次性**交付到正式回答区（``interim=false,
      streaming=false``、``role_evidence="undeclared_answer"``，协议未遵守的
      降级路径，不冒充流式、不重新生成、过程区不留副本）。
    * 非法（不在开头 / 被拆坏 / 重复）→ 按「未声明」处理。
    * 取消 / 断流 / 失败（completion=None）→ 已收到的文字放行到过程区（不丢字、
      不猜角色）。

    判据里没有：经过多少时间、文案像不像答案、暂未收到工具增量、某 kind 变化，
    也**没有**「这次调用带不带工具」——带工具同样可以给出正式回答。
    已经进入正式回答区的文字**永不**移动。

    发布节奏：按 ≥PUBLISH_MS 或 ≥PUBLISH_CHARS 合并一次，不逐字符发。
    """

    def __init__(
        self,
        emit: Callable[[dict], Any],
        *,
        delta_id: str,
        publish_ms: int = PUBLISH_MS,
        publish_chars: int = PUBLISH_CHARS,
        clock: Callable[[], float] = time.monotonic,
        answer_expected: bool = False,
        # 阶段门（P1-02）：DECISION_OPEN 期间**整段缓冲、不发布任何正文**。
        # 响应结束后上层才知道这条响应是否请求了话题工具，先发后改判不允许
        # （也不能把正文改名成过程说明再发出去）。
        gate: bool = False,
        # Phase 3C: 阶段门内的「按段授权」——声明回答的正文在**本段**获得授权后
        # 可实时进正式回答区；授权只针对这一条模型调用（delta_id），不回写整轮。
        allow_declared_formal: bool = False,
        authorize_delivery: Callable[[], Any] | None = None,
        spill_dir: Path | str | None = None,
        memory_limit: int | None = None,
        spill_limit: int | None = None,
    ) -> None:
        self._emit = emit
        self.delta_id = delta_id
        self._allow_declared_formal = bool(gate and allow_declared_formal)
        self._authorize_delivery = authorize_delivery
        # 阶段门内已经拿到本段正式回答授权（gate 取消、后续走正式流式）。
        self._delivery_authorized = False
        # 首次工具调用信号后冻结正文范围：之后同一调用的文字一律不再进正式回答。
        self._formal_frozen = False
        # Phase 3C（R2）：本调用第一次出现工具调用信号（只针对这一条流 / 模型调用）。
        # 工具信号之后再补完的回答声明不再有资格获得逐段正式交付授权。
        self._tool_signal_seen = False
        self._publish_ms = publish_ms
        self._publish_chars = publish_chars
        self._clock = clock
        # 未声明正文的退路（契约 §1.3）：有界内存 + 溢出暂存。上限只管理资源，
        # 不决定角色；暂存目录缺省时按 <data_dir>/tmp 惰性解析。
        self._spill_dir = spill_dir
        self._memory_limit = memory_limit
        self._spill_limit = spill_limit
        # 这次调用**是否被要求给出回答**（tools=[]：兜底调用）。它不决定角色
        # （角色只看正文声明），只决定「未声明正文」在调用结束时去哪：被要求回答的
        # 调用不可能产出过程说明，未声明也按正式回答一次性交付。
        self._answer_expected = answer_expected
        # 阶段门缓冲：原始正文（含可能的回答声明），不解析、不发布；由 AgentLoop
        # 在确认这条响应有没有话题工具调用之后决定丢弃 / 一次性交付。
        self._gate = bool(gate)
        self._gate_text = ""
        # None（还没判定）/ "interim"（过程区）/ "answer"（正式回答）/
        # "undeclared"（未声明：有界缓冲，调用结束时再决定去哪）
        self.role: str | None = None
        # 控制前缀缓冲（≤ PROBE_LIMIT 个字符；只用于判定声明，不承载正文）
        self._probe = ""
        # 未声明正文的缓冲（有界内存 + 溢出暂存；上限不改角色）
        self._undeclared: AnswerBuffer | None = None
        # 取走缓冲时的结构化结果（含 limit / spill_* 故障事实）——**collect 之后、
        # 清理之前**记在这里，之后由 AgentLoop 写成可见事件 + 轮次警告（契约 §1.4）。
        self._buffer_outcome: BufferOutcome | None = None
        # 这条流交付到正式回答区的正文（声明本身已经去掉）；循环用它做 final_content
        self.answer_text = ""
        # 是否走了「未声明 → 一次性交付」的降级路径（如实记录，不冒充流式）
        self.undeclared_answer_used = False
        # 角色判据的**证据**：只用于取证与测试断言，不参与任何判定。
        self.role_evidence: str | None = None
        self._pending = ""
        self._pending_since: float | None = None
        self._confirmed = ""
        self._seq = 0
        # 是否已经向前端发过任何 ASSISTANT 事件（决定是否需要一次性降级）。
        self.published = False
        # 工具轮的 stage_id / call_ids：阶段就位后由 flush_interim 补上。
        self._stage_id: str | None = None
        self._call_ids: list[str] = []
        # 有没有收到过**正文**增量（整段返回 vs 真流式的判据）。
        self._saw_text = False
        # 这条流有没有真的收到过增量。整段返回（供应商忽略 stream）时为 False ——
        # 上层据此如实提示「该模型路径不支持实时生成」。
        self.saw_delta = False

    # -- 输入 -------------------------------------------------------------

    async def note_text(self, text: str) -> None:
        """一段正文增量：先按内容角色协议判定角色，再按发布节奏实时发出去。

        角色由**模型在正文开头的声明**决定（第五轮契约 §1.1）：声明匹配 → 回答
        调用（正式回答区）；前缀不再匹配 → 工作调用（过程区）；还判不出来（缓冲
        仍是声明的可能前缀）→ 先不展示。未声明的正文先有界缓冲，调用结束时再决定
        去过程区还是回答区。
        """
        if not text:
            return
        self.saw_delta = True
        self._saw_text = True
        if self._formal_frozen:
            # Phase 3C：首次工具调用信号之后本调用的正式正文范围已冻结；之后到达的
            # 文字（工具参数之外的尾巴）不再进入正式回答区。
            return
        if self._gate:
            # 阶段门：默认真整段缓冲（集合未知时不得发布正文）。Phase 3C 增加按段授权：
            # 只有携带 authorize_delivery 回调的 DECISION_OPEN 普通聊天轮，才在合法
            # 声明完整出现后询问上层「这一段此刻能否交付」；允许才对该 delta 实时发布。
            self._gate_text += text
            if not self._allow_declared_formal or self._authorize_delivery is None:
                return
            if self._tool_signal_seen and not self._delivery_authorized:
                # Phase 3C（R2）：工具信号已出现 → 本次调用已经是工具轮；之后到达的
                # 声明（包括跨碎片才补完的）不再尝试逐段授权。保持整段缓冲，由收尾
                # 按工具轮结算（过程说明 / 话题工具丢弃），绝不提前升级为正式回答。
                if self.role == "undeclared":
                    self.role = "gate_held"
                    self._probe = ""
                return
            if self.role == "answer":
                feed = text
            elif self.role in (None,):
                feed = self._consume_prefix(text)
            else:  # 已判为未声明 / gate 保持：继续保守整段缓冲
                return
            if self.role != "answer":
                # 还没有出现合法声明（仍是前缀 / 未声明）：保守缓冲，收尾按旧路径结算。
                if self.role == "undeclared":
                    self.role = "gate_held"
                    self._probe = ""
                return
            allowed = False
            if self._tool_signal_seen and not self._delivery_authorized:
                allowed = False
            else:
                try:
                    verdict = self._authorize_delivery()
                    if hasattr(verdict, "__await__"):
                        verdict = await verdict
                    allowed = bool(verdict)
                except Exception:  # noqa: BLE001 - 授权失败绝不能变成先发布再改判
                    logger.warning("per-segment delivery authorization failed", exc_info=True)
                    allowed = False
            if not allowed:
                # 未获授权：本调用仍是阶段门缓冲（后续收尾按真实工具事实决定去向），
                # 绝不因为声明已出现就提前交付；工具信号之后同样冻结为工具轮缓冲。
                self._probe = ""
                if self._tool_signal_seen and self.role == "answer":
                    self._formal_frozen = True
                    await self._feed(text)
                    return
                self.role = "gate_held"
                return
            # 仅本 delta / 本段允许交付：退出本 stream 实例的缓冲，不清除任何上层门状态。
            self._delivery_authorized = True
            self._gate = False
            self._gate_text = ""
            if feed:
                await self._feed(feed)
            return
        if self.role is None:
            await self._feed(self._consume_prefix(text))
            return
        await self._feed(text)

    def _consume_prefix(self, text: str) -> str:
        """只把**控制前缀**放进 _probe；返回这一块里要交付的正文（可能为空串）。

        契约 §1.2：判定只依赖控制前缀（≤ PROBE_LIMIT 个字符），任何超出部分都是
        正文；匹配成功后**同一分块里剩下的正文立即交给回答流**（实时发布）。
        """
        need = PROBE_LIMIT - len(self._probe)
        head, tail = text[:need], text[need:]
        self._probe += head
        feed = self._resolve_probe()
        if feed is None:
            # 还没判定 ⟺ 这一块整体没超出控制前缀（判定所需长度是 PROBE_LIMIT，
            # 吃满就一定有结论）→ 没有正文被丢掉。
            if tail:  # pragma: no cover - 防御：真到了这里也绝不丢字、绝不提前展示
                pending = self._probe
                self._start_undeclared()
                return pending + tail
            return ""
        return feed + tail

    async def note_tool_call(self) -> None:
        """出现工具调用增量：未声明的正文按工作调用**实时放行**。

        角色只由正文声明决定，但工具调用是「这条响应是工具轮」的直接证据：还在
        缓冲的正文（未声明）此刻按进度说明实时进过程区（不丢字、不猜角色）。
        声明之后的迟到工具调用不改任何已发布文字的角色 —— 由 AgentLoop 发可见
        警告并按已声明回答收尾（绝不隐藏真实工具调用、绝不把回答移回过程区）。
        """
        self.saw_delta = True
        self._tool_signal_seen = True
        if self.role == "answer" or self._delivery_authorized:
            # Phase 3C：首次工具调用信号 → 冻结本调用已可发布的正文范围；工具参数 /
            # 后续文字不属于已经交付的正文，参数未完整解析前绝不执行。
            # 冻结的是工具信号之后的文字；信号之前已合法进入本正式段的待发布增量
            # 仍会在 finish 先以 streaming=true 正式交付，再发最终校准快照。
            # 尚未发布的 pending 在 finish 时会先冲刷，之后立即封存；迟到的 note_text
            # 已被 _formal_frozen 丢弃，不会混入正式段。
            self._formal_frozen = True
            return
        if self._gate:
            # 阶段门：工具增量只说明「这条响应带工具」，正文仍整段缓冲。
            return
        if self.role in (None, "undeclared"):
            self.role = "interim"
            self.role_evidence = None
            # 工具调用是「这条响应是工具轮」的直接证据：缓冲正文按过程规则
            # **按序完整**放行到过程区（内存 + 暂存一起），不丢字。
            text = self._probe + await self._take_buffered()
            self._probe = ""
            self._pending += text
            if self._pending_since is None:
                self._pending_since = self._clock()
            await self._flush(force=True)

    # -- 角色判定（内容角色协议）------------------------------------------

    def _resolve_probe(self) -> str | None:
        """判定内容角色：None = 还不能判定（继续等）；否则返回要交付的正文。

        契约 §1.2 规则：完全匹配声明 → "answer"（声明本身吃掉，剩下的正文立刻交付）；
        前缀不匹配 / 重复声明 → "undeclared"（进缓冲，**不是**立刻当工作调用）；
        仍是声明的可能前缀 → None（不展示、不丢字）。
        """
        probe = self._probe
        marker = ANSWER_MARKER.lower()
        lowered = probe.lower()
        if len(probe) < len(ANSWER_MARKER):
            if marker.startswith(lowered):
                return None  # 还可能是声明：等更多字符
            self._start_undeclared()
            return probe
        if not lowered.startswith(marker):
            self._start_undeclared()
            return probe
        rest = probe[len(ANSWER_MARKER):]
        if rest == "" or rest == "\r":
            # 声明后可能跟一个换行：再等一个字符（收尾时按「没有换行」处理）
            return None
        if rest.startswith("\r\n"):
            rest = rest[2:]
        elif rest.startswith("\n") or rest.startswith("\r"):
            rest = rest[1:]
        if rest[: len(ANSWER_MARKER)].lower() == marker:
            # 重复声明 = 非法：按未声明处理（原文照实保留，不猜测、不改写）
            self._start_undeclared()
            return probe
        self.role = "answer"
        self.role_evidence = "declared_answer"
        self._probe = ""
        return rest

    def _start_undeclared(self) -> None:
        """未声明（无标记 / 非法）：正文进有界缓冲，调用结束时再决定去哪。"""
        self.role = "undeclared"
        self.role_evidence = None
        self._probe = ""

    def _probe_is_complete_declaration(self) -> bool:
        """_probe 是否已经是一个完整合法声明（只是还没等到正文）。

        只有两种「未判定」形态可能是完整声明：声明本身、或声明后跟一个孤立的
        CR（LF / CRLF 在 _resolve_probe 里已经判成 answer）。完整声明必须被吃掉，
        绝不能当正文发出去（审计 F19）。
        """
        marker = ANSWER_MARKER.lower()
        lowered = self._probe.lower()
        return lowered == marker or lowered == marker + "\r"

    async def _flush_unresolved_probe(self) -> None:
        """收尾时处理还没走完判定的控制前缀（审计 F19）。

        完整声明 → 按回答调用收尾（正文为空）；否则 → 按「未声明」处理，并把
        已收到的前缀字符原样喂进缓冲。旧实现先清空 _probe 再喂它，等于把这段
        已收到的文字静默丢掉。
        """
        if self.role is not None:
            return
        if self._probe_is_complete_declaration():
            self.role = "answer"
            self.role_evidence = "declared_answer"
            self._probe = ""
            return
        pending = self._probe
        self._start_undeclared()
        await self._feed(pending)

    async def _feed(self, text: str) -> None:
        """按已判定的角色分发正文：实时发布 / 有界缓冲（内存 + 暂存）。"""
        if not text:
            return
        if self.role == "undeclared":
            # 上限只管理资源（内存 + 溢出暂存），**不决定角色**（契约 §1.3）。
            await self._buffer().append(text)
            return
        self._pending += text
        if self._pending_since is None:
            self._pending_since = self._clock()
        if len(self._pending) >= self._publish_chars:
            await self._flush(force=True)

    def _buffer(self) -> AnswerBuffer:
        """未声明正文的缓冲（惰性创建：只走未声明路径时才分配）。"""
        if self._undeclared is None:
            self._undeclared = AnswerBuffer(
                self.delta_id,
                self._spill_dir,
                memory_limit=self._memory_limit,
                spill_limit=self._spill_limit,
            )
        return self._undeclared

    async def _take_buffered(self) -> str:
        """取走缓冲里的全部正文（内存 + 暂存），并清理暂存文件。"""
        buffer = self._undeclared
        if buffer is None:
            return ""
        # 事实传递（契约 §1.4）：**collect() 之后、discard()/清理之前**先把结果记在
        # 流上 —— 之后由 AgentLoop 写成可见事件 + 轮次警告。只写日志不算交付，
        # 所以这里绝不把故障事实丢掉。
        outcome = await buffer.collect()
        if not outcome.complete:
            self._buffer_outcome = outcome
        await buffer.discard()
        self._undeclared = None
        return outcome.text

    @property
    def buffer_outcome(self) -> BufferOutcome | None:
        """这条流取缓冲的结构化结果（complete / limit / spill_*）；正常时为 None。"""
        return self._buffer_outcome

    async def _absorb_whole_text(self, text: str) -> None:
        """整段正文（一个增量都没收到）也走同一套内容角色判定。"""
        if self.role is not None:
            await self._feed(text)
            return
        feed = self._consume_prefix(text)
        if self.role is None:
            # 整段就到这里：仍是声明的可能前缀（如「[[QIO」）→ 未声明。
            # 先取出 _probe 再清空，绝不吞掉已收到的字符（审计 F19）。
            await self._flush_unresolved_probe()
            return
        await self._feed(feed)

    async def _settle_undeclared(self, *, tool_calls: bool, interrupted: bool) -> None:
        """未声明的缓冲正文在调用结束时去哪（契约 §1.3）。

        * 取消 / 断流 / 失败 → 已收到的文字放行到过程区（不猜角色、不丢字）；
        * 有工具调用（且不是被要求回答的调用）→ 按过程规则**按序完整**放行到过程区；
        * 其余（无工具调用 / 被要求回答的调用）→ 该正文是正式回答：**一次性**
          交付到正式回答区（降级路径，如实记录，不冒充流式、不重新生成）。
        """
        text = await self._take_buffered()
        if interrupted or (tool_calls and not self._answer_expected):
            self.role = "interim"
            self.role_evidence = None
            self._pending += text
            return
        self.role = "answer"
        self.role_evidence = "undeclared_answer"
        self.undeclared_answer_used = True
        self._pending += text

    # -- 时间 -------------------------------------------------------------

    def next_deadline(self) -> float | None:
        """下一个必须处理的发布时刻；None = 可以一直等下一段增量。"""
        if self._pending and self._pending_since is not None:
            return self._pending_since + self._publish_ms / 1000.0
        return None

    async def on_deadline(self) -> None:
        """到发布节奏：把攒下的文字按节奏发出去。"""
        await self._flush(force=False)

    @property
    def emitted(self) -> bool:
        """这次调用的正文是否**已经有人负责发**。

        三种情况都算：已经实时发过（published）、正等 flush_interim 交付（工具轮）、
        或者收尾会一次性交付（_pending 里的文字）。上层据此决定要不要走一次性补发 ——
        只要有正文，就绝不能补发第二次（同一段字会出现两次）。
        """
        buffered = self._undeclared.total_bytes if self._undeclared is not None else 0
        return (
            bool(self._confirmed)
            or bool(self._pending)
            or buffered > 0
            or self.published
        )

    # -- 收尾 -------------------------------------------------------------

    def _finish_gate(self, completion: Completion | None) -> None:
        """阶段门收尾：只把整段结果收进缓冲，绝不发布任何正文。"""
        if completion is not None and not self._saw_text:
            text = completion.message.content or ""
            if text:
                self._gate_text += text
                self._saw_text = True

    @property
    def gate_text(self) -> str:
        """阶段门缓冲的原始正文（含可能的回答声明；未脱敏、未发布）。"""
        return self._gate_text

    async def finish(self, completion: Completion | None) -> None:
        """流结束 / 中断：收尾，并把没到节奏的文字补齐。

        角色由正文声明在流式过程中判定（见 note_text），这里只做收尾：

        * 已声明回答 → 正文是正式回答：先保证它已经以 streaming=true 的增量出现过
          （没到发布阈值的真实增量在这里补发一次），再补一条 interim=false、
          streaming=false 的累计快照做**收尾校准** —— 首次展示永远不是校准快照。
        * 已判为工作调用 / 有工具调用 → 正文是进度说明：留在过程区；这一批带工具时
          等 flush_interim 补 stage_id / call_ids，其余情况直接收尾。
        * 未判定（未声明）→ 按契约 §1.3：有工具调用 → 按序完整放行到过程区；
          无工具调用 → 内存 + 暂存里的正文**一次性**交付到正式回答区（降级路径）。
        * completion=None（取消 / 失败 / 断流）→ 已收到的文字放行到过程区，只收尾
          （streaming=false：不再增长）。

        没有任何正文时什么都不发（空气泡是无意义噪声）。
        """
        if self.role == "gate_held" and self._tool_signal_seen and not self._delivery_authorized:
            # R2：声明碎片 → 工具信号 → 剩余声明：不得在收尾补完声明取得迟到授权，
            # 也不得把该调用当作普通无工具回答 / 送进阶段门重新打开 ANSWERABLE。
            # 已有正式段不受影响；AgentLoop 按真实工具批次决定（native 进度文字
            # 仍可走显式过程区；text 档 JSON 协议块绝不展示）。本 stream 到此冻结。
            self._finish_gate(completion)
            self.role = "interim"
            self.role_evidence = None
            self.undeclared_answer_used = False
            return
        if self._gate or self.role == "gate_held":
            # 阶段门：整段缓冲、收尾也不发布 —— 角色与去向由 AgentLoop 在确认
            # 「这条响应有没有话题工具调用」之后决定（P1-02）。
            self._finish_gate(completion)
            return
        if not self._saw_text and completion is not None:
            # 一段正文增量都没收到、但整段结果里有正文（供应商一次性给出）：
            # 走同一套内容角色判定，不假装是一帧一帧来的。
            text = completion.message.content or ""
            if text:
                await self._absorb_whole_text(text)
        tool_calls = bool(completion.tool_calls) if completion is not None else False
        # Phase 3C（R2）：工具调用增量本身就是工具轮的证据；即使完整结果里的
        # tool_calls 为空 / 解析不完整，也不能在收尾时把同一调用的残余文本升级为回答。
        tool_evidence = tool_calls or self._tool_signal_seen
        if self.role is None:
            # 判定没走完（缓冲仍是声明的可能前缀）：完整声明按回答收尾（正文为空），
            # 否则按「未声明」处理；前缀字符原样保留（审计 F19）。
            await self._flush_unresolved_probe()
        if self.role == "undeclared":
            await self._settle_undeclared(tool_calls=tool_evidence, interrupted=completion is None)
            if self.role == "interim" and tool_evidence:
                return  # 工具轮：等 flush_interim 补阶段信息
            await self._settle()
            if self.role == "answer":
                # 最终交付正文同样脱敏（契约 C3：最终校准 / 历史输出）
                self.answer_text = _redact_published(self._confirmed, holdback=False)
            return
        if self._tool_signal_seen and not self._delivery_authorized and self.role == "answer":
            # R2：正式正文先交付、后到工具信号：先补发尚未到发布节奏的前置增量
            # (streaming=true)，再发最终权威校准快照(streaming=false)。工具后的残留
            # 文字已被 _formal_frozen 丢弃，不混入已交付范围；已交付正文不撤回。
            self._formal_frozen = True
            await self._flush(force=True)
            held = _redact_published(self._confirmed, holdback=False)
            self.answer_text = held
            if self.published or held.strip():
                self._pending = held
                self._pending_since = None
                self._confirmed = ""
                await self._settle()
            return
        if self.role == "interim" and self._tool_signal_seen and not self._delivery_authorized:
            # R2：工具信号先到 / 声明碎片补全后已转为过程区：冻结，不再改判正式回答。
            return
        if self.role == "interim" and tool_evidence:
            return  # 工具轮：文字已经实时发过，等 flush_interim 补阶段信息
        if (
            self.role == "answer"
            and self._pending
            and self._saw_text
            and not self.undeclared_answer_used
        ):
            # 声明回答收尾前还有**没到发布阈值**的真实增量：先按累计快照发一条
            # streaming=true，再发 streaming=false 的收尾校准 —— 保证「首次展示
            # 永远不是校准快照」（契约 §1.1）。未声明的降级路径不在此列：
            # 那是一次性交付，不冒充流式。
            await self._flush(force=True)
        await self._settle()
        if self.role == "answer":
            # 这条流交付到正式回答区的正文（声明本身已经去掉），脱敏后交付
            self.answer_text = _redact_published(self._confirmed, holdback=False)

    async def _settle(self) -> None:
        """一次性交出全部已确认文字（同一 delta_id 的累计快照，streaming=false）。"""
        if not self._pending and not self.published:
            return
        self._confirmed += self._pending
        self._pending = ""
        self._pending_since = None
        self._seq += 1
        self.published = True
        await self._emit(self._payload(streaming=False))

    # -- 内部 -------------------------------------------------------------

    async def _flush(self, *, force: bool) -> None:
        if not self._pending:
            return
        if not force:
            elapsed = (
                (self._clock() - self._pending_since) if self._pending_since is not None else 0.0
            )
            if len(self._pending) < self._publish_chars and elapsed * 1000 < self._publish_ms:
                return
        self._confirmed += self._pending
        self._pending = ""
        self._pending_since = None
        self._seq += 1
        self.published = True
        await self._emit(self._payload(streaming=True))

    async def flush_interim(self, *, stage_id: str | None, call_ids: list[str]) -> None:
        """工具轮的已确认正文 → 过程区（**阶段就位之后**才调用）。

        这段文字可能已经随增量实时发过：这里用**同一个 delta_id** 再交一条累计
        快照，把 stage_id / call_ids 补上 —— 前端就地更新成「该阶段的历次说明」，
        而不是两个并列的过程气泡（Lead 裁决 2026-10-06）。
        没有任何正文时不发（空气泡是无意义噪声）。
        """
        if self.role != "interim":
            return
        if not self._pending and not self.published:
            return
        self._stage_id = stage_id
        self._call_ids = list(call_ids or [])
        self._confirmed += self._pending
        self._pending = ""
        self._pending_since = None
        self._seq += 1
        self.published = True
        await self._emit(self._payload(streaming=False))

    def _payload(self, *, streaming: bool) -> dict:
        """累计快照（与既有 ASSISTANT 语义一致）：content = 该 delta_id 全部已确认文字。

        工具轮的增量额外带 stage_id / call_ids：过程区据此把它归到**同一个阶段**
        （plan §1.1「工具归属只看 stage_id」的同一条口径）。正式回答的增量两者为空。
        role_evidence 只在角色有**可靠判据**时有值（见类文档），仅用于取证与断言。
        Phase 3C（契约 §4）：权威 payload 始终是快照（mode=snapshot, append=""），附加
        protocol_version=2 与分段身份字段（身份由 AgentLoop 的 _emit_assistant 统一补齐）。
        """
        interim = self.role == "interim"
        return {
            # 先脱敏再发布：累计快照里的完整敏感值在这里被替换；流式增量额外扣留
            # 可能是敏感值开头的尾部（契约 C3），收尾快照不再扣留（不会有后续分块）。
            "content": _redact_published(self._confirmed, holdback=streaming),
            "interim": interim,
            "streaming": streaming,
            "delta_id": self.delta_id,
            "seq": self._seq,
            "stage_id": self._stage_id if interim else None,
            "call_ids": list(self._call_ids) if interim else [],
            "role_evidence": self.role_evidence,
            "protocol_version": 2,
            "mode": "snapshot",
            "append": "",
            "segment_id": None if interim else self.delta_id,
            "segment_seq": 0 if interim else 1,
        }


class _FailedTurn(Exception):
    """内部：已交付正文段的失败轮携带 TurnResult 回到 run()（异常事实仍向调用方如实保留）。"""

    _delivered_failed_turn = True

    def __init__(self, result: "TurnResult") -> None:
        super().__init__("turn failed after delivered segments")
        self.result = result


class LoopPhase(str, Enum):
    PLANNING = "planning"
    TOOL_EXEC = "tool_exec"
    OBSERVING = "observing"
    DONE = "done"
    STOPPED = "stopped"


@dataclass
class TurnResult:
    final_content: str | None
    phase: LoopPhase
    iterations_used: int
    tokens_used: int
    tool_calls_made: int
    warnings: list[str] = field(default_factory=list)
    cancelled: bool = False
    # 没来得及读的系统通知（见 AgentLoop.push_notice）：宣布的时候还有下一轮
    # planning 可读，等这一轮结束时却已经没有了。它们必须由上层变成自己的一轮，
    # 否则子任务结果会无声消失。
    unread_notices: list[str] = field(default_factory=list)
    # 本轮被后端核对通过的完成结论（见 core/turn_facts.py）：落进 assistant 消息的
    # raw，并随 TURN_END 发给前端渲染「后端已核对」那一行；没有就是 None。
    verification: dict | None = None
    # 本轮**为什么停下来**的系统事实（plan §1.2）：TURN_END 的
    # reason_code / reason / stopped_by 直接取这里，前端据此显示原因与可用操作。
    # 正常跑完 = "none"；护栏 / 预算 / 无进展 / 用户停止由循环如实记录。
    stop_reason_code: str = "none"
    stop_reason: str | None = None
    stopped_by: str | None = None
    # 系统核对注释（后端事实，见 core/turn_facts.py）：独立字段，绝不拼进
    # final_content（审计 F11：正文与注释分层，前端不会因「全文不等」重复整段回答）。
    final_annotation: str | None = None
    # 回答身份（冻结契约 K2）：本次最终内容所校准的那条**正式回答**的 delta_id。
    # 没有正式回答段（例如整轮空输出、只留下停止说明）时为 None —— 前端据此区分
    # 「校准哪一条」与「没有可校准回答」，不再靠全文相等/前缀相似度猜。
    final_answer_id: str | None = None
    # 本轮是否应当落一条正式回答消息（P1-02/P1-03）：阶段门未打开（可恢复失败 /
    # 决策未定）时为 False —— 上层不得写空助手消息，也不得用旧上下文凑一句。
    formal_answer: bool = True
    # 统一提问（ask_user，契约 §6）：本轮因为一组问题暂停，等用户整组回答后
    # 由续作轮继续原请求。暂停轮不发布正文、不落正式回答、不触发兜底回答。
    paused_for_questions: bool = False
    question_group_id: str = ""
    # 规划交付（board_delivery == "plan"，契约 §7）：本轮的正文被交付限制**丢弃**
    # （成功提问 / 成功 board_propose_intents）。上层据此不发布、不落库这段正文。
    delivery_body_suppressed: bool = False
    # Phase 3C（契约 §3）：同一逻辑回答的已交付正文段（按创建顺序扁平化）与
    # 逻辑回答列表（每项含 answer_id / topic_id / delivery_epoch / status / content /
    # segments）。旧调用方不读时保持默认 []，既有字段语义不变。
    segments: list[dict] = field(default_factory=list)
    answers: list[dict] = field(default_factory=list)
    # complete | stopped | interrupted | failed | paused（正文交付状态，不是执行状态）。
    final_delivery_status: str = "complete"


class AgentLoop:
    def __init__(
        self,
        adapter: BaseAdapter,
        registry: ToolRegistry,
        bus: EventBus,
        *,
        max_iterations: int | None = None,
        token_budget: int | None = None,
        force_continue: bool = False,
        approvals=None,
        # 话题申请桥（见 services/topic_application.py）：在 registry.execute 之前
        # 拦截 switch_topic / create_topic，批准后才执行原工具并衔接上下文。
        # None = 不启用（子任务 / 旧调用方行为完全不变）。
        topic_application=None,
        guard: RunawayGuard | None = None,
        continue_batch_iterations: int = 32,
        continue_batch_tokens: int = 12800,
        turn_id: str | None = None,
        trace=None,
        tool_trace=None,
        tool_selector=None,
        max_parallel_tools: int = 4,
        is_cancelled: Callable[[], bool] | None = None,
        tool_state: ToolExecutionState | None = None,
        narrative_sink: Callable[..., Any] | None = None,
        narrative_settler: Callable[..., Any] | None = None,
        stage_id_provider: Callable[[], str | None] | None = None,
        usage_sink: Callable[..., Any] | None = None,
        # 未声明长正文的退路（第六轮契约 §1.3）：暂存目录缺省 = <data_dir>/tmp
        # （惰性解析，正常轮次不碰磁盘）；两个上限只管理资源，不决定角色。
        spill_dir: Path | str | None = None,
        undeclared_memory_limit: int | None = None,
        undeclared_spill_limit: int | None = None,
        # 本轮真正交付的媒体内容块（契约 §4）：挂在**首条 user 消息**上，因此
        # 「需要再次调用模型的后续步骤」里仍然带着同一份材料依据。没有媒体时
        # 是 None —— 既有调用方一字不用改，消息形状逐字不变。
        media_parts: list[Any] | None = None,
        # 阶段三：允许「已保存意图 / 已记录等待」的互动轮次不产生聊天回答。
        # True 时不启动强制最终回答补救，也不把空回答补成停止说明；上层决定呈现方式。
        allow_no_answer: bool = False,
        # 本轮交付方式（契约 §7，TurnContext.board_delivery 的透传）：
        # "chat" 普通对话；"plan" 互动规划轮（正文整段缓冲，成功提问 / 提案后丢弃）；
        # "execute" 已确认意图执行轮。缺省 chat = 既有行为完全不变。
        board_delivery: str = "chat",
        # Phase 3C（契约 §1/§3/§6）：分段正文的轻量暂存 + 逻辑回答身份。
        answer_store: Any = None,
        topic_id: str | None = None,
        answer_id: str | None = None,
        user_message_id: str | None = None,
        delivery_epoch: int = 1,
    ) -> None:
        self.adapter = adapter
        self.registry = registry
        self.bus = bus
        mode = AdapterMode(adapter.mode)
        # token_budget 缺省 = 0 = 不限（见 core/budget.py 的产品决定）。
        # 迭代上限 / guard / provider 自身的上限仍然生效 —— 那是防异常循环，
        # 不是用来控制正常回答长度的。
        self.budget = IterationBudget(
            max_iterations=max_iterations or default_iterations(mode),
            token_budget=token_budget or 0,
        )
        self.force_continue = force_continue
        self.approvals = approvals
        self.guard = guard
        self.topic_application = topic_application
        # 正式回答发布边界（P1-02，唯一枚举见 services/topic_operation.py）：
        # None = 没有话题申请桥的普通轮 / 子任务，publishes_formal_answer(None)
        # 为 True，行为与以前完全一致；有桥的轮在第一次模型调用前置 DECISION_OPEN。
        self.topic_phase: TopicPhase | None = None
        self._topic_operation_id: str | None = None
        self._topic_approval_id: str | None = None
        self._topic_target_topic_id: str | None = None
        self._topic_recovery: dict | None = None
        self._topic_stages: TopicStages | None = None
        # 阶段事件的异步发布任务（sync 回调里只能调度，不能 await）。
        self._topic_phase_tasks: set[asyncio.Task] = set()
        self._topic_phase_unsent: dict | None = None
        # 话题操作是否尚未终结（查重冲突待确认 / 同版本等待合法重试）：
        # 由 bridge.after_tool 的 directive.keep_decision_open 提供事实，决定批次后
        # 是否保持 DECISION_OPEN（不发布正式正文，允许同 operation 合法重试）。
        self._topic_keep_decision_open = False
        # 本次模型调用是否整段缓冲正文（阶段门）；由 _run 在调用前决定。
        self._gate_active = False
        # F01：本次 gated 调用已经把「准备发布正式答案」判出来，但发布前提未满足
        # （未完成话题操作 / 归属与上下文分步事实未齐）。有值时本轮不发布正文、
        # 不执行声明之后的工具，直接按真实原因收口。
        self._topic_publication_blocked: str = ""
        # F06：话题工具 / 导航已经成功，但归属搬迁或话题后置处理失败 —— 这是
        # 「本轮归属事实不可信」的可恢复失败，不是普通工具失败。置位后本轮
        # **零正式答案**、不再发起模型调用、不再重跑已成功工具。
        self._topic_fatal_failure = False
        # F05：成功 directive 缺分步事实字段时每个批次只报一次可观察 WARNING
        # （防止将来桥改字段导致因果更新静默失效）。
        self._causal_update_warned = False
        # 阶段门缓冲的正文（流式路径由 _AssistantStream 收上来）。
        self._call_gate_text = ""
        # 阶段门工具轮的正文：等工具批次的阶段（stage_id/call_ids）就位后一次性
        # 进过程区（同一份文字只发一次，不先发再补）。
        self._pending_gated_interim: dict | None = None
        # 被话题申请拦截的 call（工具没有执行：不记 tool 事实、不参与无进展判定）。
        self._topic_blocked_calls: set[str] = set()
        # 批准并真实换题后待重建的目标话题（工具结果回填之后由 _run 消费）。
        self._pending_topic_rebuilds: list[str] = []
        self.continue_batch_iterations = continue_batch_iterations
        self.continue_batch_tokens = continue_batch_tokens
        self.turn_id = turn_id
        self.trace = trace
        # 本轮媒体内容块（图片 / 音频 / 视频）：只属于**这一轮**，run() 会把它挂在
        # 首条 user 消息上；复用同一个 loop 跑下一轮时不会把上一轮的材料带过去。
        self.media_parts = list(media_parts or [])
        self._model_seq = 0
        self._halted = False
        # 无进展暂停的原因（同样的调用拿到同样的结果）：由 ProgressTracker 给出，
        # 在下一轮开始时结束本轮 —— 不靠「失败次数」，也不靠「可重试」标签。
        self._no_progress: str | None = None
        # 为什么停下来的人话说明：护栏终止 / 预算停止时记下来，收尾时若一个字
        # 都没产生就把它当回答写出去（空回答等于静默失败）。
        self._stop_note: str | None = None
        # 停下来的**原因代码 / 谁停的**（plan §1.2）：随 TurnResult 交给上层，
        # 由 TURN_END 如实带给前端；没有停下来就保持 None（对外是 "none"）。
        self._stop_code: str | None = None
        self._stop_reason: str | None = None
        self._stop_by: str | None = None
        # 当前这次调用是不是**被要求给出回答**（tools=[]：兜底调用）。它**不是**
        # 角色判据（第五轮契约 §1.1：角色只看正文声明），只决定「未声明的正文」
        # 在调用结束时去哪 —— 被要求回答的调用不可能产出过程说明。
        self._answer_expected = False
        # 当前这次调用的**内容角色**（由 _AssistantStream / _emit_one_shot_assistant
        # 按正文声明判定）："answer" / "interim" / None。
        self._call_role: str | None = None
        # 这次调用交付到正式回答区的正文（声明本身已去掉）；循环用它做 final_content。
        self._call_answer_text = ""
        # 这次调用是否走了「未声明 → 一次性交付」的降级路径（如实记录）。
        self._call_undeclared = False
        # 这次调用「交付不完整」的结构化事实（limit / spill_create / spill_write /
        # spill_read）；有值时如实报告：可见 WARNING + 事实写进交付内容（契约 §1.4）。
        self._call_buffer_outcome: BufferOutcome | None = None
        self.allow_no_answer = bool(allow_no_answer)
        # 交付方式（契约 §7）：规划轮把每条响应正文整段缓冲，等本批工具结果确定后
        # 再决定「丢弃」还是「按原有语义交付」——绝不先发出去再改判。
        self.board_delivery = str(board_delivery or "chat")
        self._delivery_plan = self.board_delivery == "plan"
        # 本轮提问暂停 / 正文字交付限制（run 开头重置）。
        self._paused_for_questions = False
        self._question_group_id = ""
        self._delivery_suppressed = False
        self._delivery_deferred = False
        self._delivery_deferred_gated = False
        self._delivery_deferred_topic_calls = False
        self._spill_dir = spill_dir
        self._undeclared_memory_limit = undeclared_memory_limit
        self._undeclared_spill_limit = undeclared_spill_limit
        # 每轮最多一次兜底调用；可见警告每轮最多一条。
        self._fallback_used = False
        self._late_tool_warned = False
        self._undeclared_warned = False
        self._truncation_warned = False
        self._warnings: list[str] = []
        self._notices: list[str] = []
        # 统一用量累计（输入 / 输出 / 总量）：供应商差异已经在 Adapter 层消掉
        self._usage_input = 0
        self._usage_output = 0
        self._usage_total = 0
        # 本 loop 派发的工具调用 id；用于过滤 registry 上的跨 loop 事件
        self._dispatched_call_ids: set[str] = set()
        # 每次工具调用的开始时刻：TOOL_END 用它给出耗时（前端卡片显示「1.2s」）。
        # 放在 loop 上而不是 registry 上：registry 是跨 loop 共享的，计时必须按调用归属。
        self._tool_started_at: dict[str, float] = {}
        # 每次工具调用的**系统事实**（终态 + 耗时）：工具卡与叙事摘要共用同一份，
        # 批次结束交给 narrative_settler 写进叙事记录。
        self._tool_facts: dict[str, dict] = {}
        # 工具调用历史：本轮内第几次调用（历史卡片按它排序）+ 待结算的调用/结果
        self._call_seq: dict[str, int] = {}
        self._call_seq_next = 0
        self._pending_tool_io: dict[str, dict] = {}
        # 本轮的「后端事实」台账（见 core/turn_facts.py）：工具终态 + 开发任务状态。
        # 每轮在 `_run` 里新建，收尾时用它决定要不要给最终答复补事实说明。
        self.turn_facts = TurnFacts()
        # 进展判断：每轮一份新的（上一轮的重复不该算到这一轮头上）。
        self.progress = ProgressTracker()
        # 工具执行的**权威事实**（active + recent terminal）。主 Turn 由 AppContext 注入
        # 进程级实例（这样「刚结束的 Turn」的工具结果在重连后仍查得到）；
        # 单独构造 loop（子任务 / 测试）时自建一份私有的，行为一致但不外泄。
        self.tool_state = tool_state or ToolExecutionState()
        self.tool_trace = tool_trace
        self.tool_selector = tool_selector
        # 叙事出口（可选）：主 turn 由 AppContext 注入落库 + 广播；子 agent / 维护
        # 循环不注入，因此不会往主对话里写过程说明。
        self.narrative_sink = narrative_sink
        self.narrative_settler = narrative_settler
        # 当前阶段 id（plan §1.3）：TOOL_START / TOOL_END 带上它；工具归属只看 stage_id，
        # 不靠消息相邻位置。没有阶段（子任务 / 无叙事的主轮）时如实为 None。
        self.stage_id_provider = stage_id_provider
        # 本次模型调用的稳定流式标识，以及「这一次调用的正文是否已经**有人负责发**」：
        # 真流式已发，或工具轮的正文正在等阶段就位（延后发）都算 —— 两种情况都
        # 不能再走一次性的整段补发，否则同一段文字会出现两次（见 _run）。
        self._call_delta_id: str | None = None
        # 最近一条**正式回答**（interim=false）的 delta_id：TURN_END 的 answer_id 取它。
        # 只记录真正发布过的正式回答身份 —— 过程区说明（interim=true）绝不进这里。
        self._last_answer_delta_id: str | None = None
        self._stream_emitted = False
        # 「这条路径不支持实时生成」每轮只广播一次，避免降级后每次调用都刷屏。
        self._stream_degraded_warned = False
        # 结束语义警告（incomplete_stream / length_limit / content_filter）每轮一次。
        self._termination_warned = False
        # 当前这条流式响应的发布器：工具轮的文字要等阶段确定后再由它发出。
        self._active_stream: _AssistantStream | None = None
        # 用量归因：每次模型调用把 (进, 出) 报给调用方（由它记到对应凭据上）。
        # 放在每次调用之后而不是整轮结束 —— 中途失败/取消的那部分也已经计费。
        self.usage_sink = usage_sink
        self.max_parallel_tools = max(1, max_parallel_tools)
        self.is_cancelled = is_cancelled or (lambda: False)
        self._active_tool_tasks: set[asyncio.Task] = set()
        # 「停止」要能掐掉正在等待的模型请求，而不是等它自然返回（见 cancel/_await_completion）。
        self._cancel_event = asyncio.Event()
        self._request_aborted = False
        # 在途的模型请求与它的竞速 waiter：取消（含外层 Task.cancel / 关闭）时必须把
        # **两者**都取消并等它们真的结束，否则会留下悬挂的请求/等待者（见 _await_completion）。
        self._in_flight_requests: set[asyncio.Future] = set()
        self._in_flight_waiters: set[asyncio.Future] = set()
        # 凭据累计用量耗尽（BudgetExhausted）：这是「停下来」而不是「这一轮坏了」，
        # 收尾时要给一句简短真实原因（见 _plan / _run）。
        self._budget_exhausted_reason: str | None = None
        self._disposers: list[Callable[[], None]] = []
        # Phase 3C：分段正文状态（每轮在 _run 开头重置为初始身份）。
        self.answer_store = answer_store
        self.user_message_id = user_message_id
        self.topic_id = topic_id
        self._initial_answer_id = answer_id or primary_answer_id(short_turn_id(turn_id))
        self._initial_delivery_epoch = max(1, int(delivery_epoch or 1))
        self.answer_id: str = self._initial_answer_id
        self._delivery_epoch: int = self._initial_delivery_epoch
        self._segments: list[AnswerSegment] = []
        self._archived_answers: list[dict] = []
        self._last_stage_sig: str = ""
        self._last_stage_at: float = 0.0
        # Phase 3C（R1）：已交付正式正文的周期暂存（单飞延迟任务 + dirty 标记）。
        self._stage_dirty: bool = False
        self._stage_task: asyncio.Task | None = None
        self._stage_lock = asyncio.Lock()
        self._stage_revision: int = 0
        self._stage_failures: int = 0
        self._last_stage_error: str | None = None
        # 测试缝：时钟 / 节流间隔都由实例持有（生产值 = time.monotonic / 1.2s）。
        self._stage_clock: Callable[[], float] = time.monotonic
        self._stage_interval: float = STAGE_INTERVAL_S
        self._pending_continuation: dict | None = None
        self._continuation_started_topic: str | None = None
        self._original_request_text: str = ""
        self._segment_awaiting_tools: str | None = None
        self._call_may_publish_segment = False
        self._call_published_segment = False
        # R2：本次模型调用的流工具信号 / 逐段授权资格只在本次调用内有效。
        self._call_tool_signal_seen = False
        self._call_authorized_formal = False
        # Phase 3C：已获逐段交付授权的 delta_id（DECISION_OPEN 下仍可正式发布这一段）。
        self._released_segments: set[str] = set()
        self._failure_answers: list[dict] | None = None
        self._failure_final_content: str = ""
        self._bind_pipeline()

    def _release_segment(self, delta_id: str) -> None:
        """逐段交付授权：只给这一段（稳定 delta_id）放行，绝不把整轮设成 ANSWERABLE。"""
        if delta_id:
            self._released_segments.add(delta_id)

    # -- pipeline wiring ---------------------------------------------------

    def _bind_pipeline(self) -> None:
        """把内部工具事件转发到 SSE，并在 tool/result 上做审计。"""
        register = getattr(self.registry, "register_policy", None)
        if register is None:
            return
        self._disposers.append(register("tool/start", self._on_pipeline_start))
        self._disposers.append(register("tool/end", self._on_pipeline_end))
        if self.tool_trace is not None:
            self._disposers.append(register("tool/result", self._on_pipeline_result))

    def dispose(self) -> None:
        """卸载本轮注册的管线监听器。"""
        for disposer in self._disposers:
            try:
                disposer()
            except Exception:  # noqa: BLE001 - cleanup must never break the turn
                logger.warning("pipeline disposer failed", exc_info=True)
        self._disposers.clear()

    async def _on_pipeline_start(self, data: dict) -> None:
        call_id = data.get("call_id")
        if call_id not in self._dispatched_call_ids:
            return  # 非本 loop 的调用，忽略（跨 loop 隔离）
        import time as _time

        if call_id:
            self._tool_started_at[call_id] = _time.perf_counter()
        # 先写权威状态，再发实时事件：通知丢了也不影响最终状态可恢复。
        self.tool_state.start(self.turn_id, str(call_id or ""), str(data.get("tool") or ""))
        # 呈现（present_call）在这里也给：工具「开始执行」的卡片要有中文标题，
        # 而不是等结束才补上（否则运行中的卡显示的是原始工具名）。
        presentation = None
        tool = self.registry.get(str(data.get("tool") or ""))
        if tool is not None:
            try:
                call_present = tool.present_call(dict(data.get("arguments") or {}))
                if call_present:
                    from agent.tools.display import tool_label

                    presentation = {"title": tool_label(tool.name), "tool": tool.name}
                    presentation.update(call_present)
            except Exception:  # noqa: BLE001 - 呈现失败不能影响执行
                presentation = None
        await self._emit(
            EventType.TOOL_START,
            {
                "tool": data.get("tool"),
                # call_id 是前端「原地更新同一张卡」的匹配键：缺了就会被当成两次调用
                "call_id": call_id,
                "arguments": data.get("arguments", {}),
                "presentation": presentation,
                # 工具归属只看阶段标识（plan §1.1）；没有阶段时如实为 null，
                # 前端归入「整轮」，而不是就近猜一个阶段。
                "stage_id": self._current_stage_id(),
            },
        )

    async def _on_pipeline_end(self, data: dict) -> None:
        call_id = data.get("call_id")
        if call_id not in self._dispatched_call_ids:
            return
        duration_ms = None
        tool_name = str(data.get("tool") or "")
        status = _terminal_tool_status(data)
        # 事件出口脱敏（契约 C3 / 审计 F25）：工具错误与输出预览同样是可观测输出，
        # 必须在**发布之前**过 redact_text；同源落库（tool_state / 工具事实 / 工具历史）
        # 用同一份已脱敏值，避免出现「事件干净、台账带原文」的两套事实。
        from agent.trace.redact import redact_text

        raw_error = data.get("error")
        safe_error = None if raw_error is None else redact_text(str(raw_error))
        raw_preview = data.get("content_preview")
        safe_preview = redact_text(str(raw_preview)) if raw_preview else ""
        if call_id:
            import time as _time

            started = self._tool_started_at.pop(call_id, None)
            if started is not None:
                duration_ms = int((_time.perf_counter() - started) * 1000)
        self.tool_state.finish(
            self.turn_id,
            str(call_id or ""),
            status,
            tool_name=tool_name,
            error=safe_error,
        )
        pending = self._pending_tool_io.pop(str(call_id or ""), None)
        # 结果事实（类别 / 可重试）随 TOOL_END 一起给：界面不必从 ok 反推失败类型。
        result_facts = (
            tool_feedback.facts(pending["result"]) if pending and pending.get("result") else {}
        )
        record_id = self._record_tool_call(
            tool_name,
            {**data, "error": safe_error, "content_preview": safe_preview},
            status,
            duration_ms,
            pending,
        )
        if call_id:
            # 合并写入：`record_id` 由上面刚写下的历史记录给出，整条覆盖会把它丢掉
            self._tool_facts[str(call_id)] = {
                **(self._tool_facts.get(str(call_id)) or {}),
                "status": status,
                "duration_ms": duration_ms,
                "error": safe_error,
                "record_id": record_id,
            }
        await self._emit(
            EventType.TOOL_END,
            {
                "tool": data.get("tool"),
                "call_id": call_id,
                "ok": data.get("ok"),
                # 结局的语义（success / failed / cancelled）随事件一起给，
                # 前端不必从 ok 反推「取消」还是「失败」。
                "status": status,
                "error": safe_error,
                "category": result_facts.get("category"),
                "category_label": result_facts.get("category_label"),
                "recoverable": result_facts.get("recoverable"),
                # 稳定机器代码与真实结果状态（§四 消费）：缺字段时如实为 None，
                # 旧前端只读 status / category 也不受影响。
                "code": result_facts.get("code"),
                "result_status": result_facts.get("result_status"),
                # 知识提交的稳定身份（见 tools/knowledge_propose.py 的 fingerprint）：
                # 界面据此区分「同一条知识重试成功」与「另一条独立提交」。
                "knowledge_key": result_facts.get("knowledge_key"),
                # 文件实际读取失败的用户可读事实（#12，见 tools/attachment_tools.py）：
                # 界面在受影响的文件旁就地显示一次；缺失如实为 None，不把其它
                # 工具错误归成文件读取（判定只看结构化字段）。
                "file_read": result_facts.get("file_read"),
                "content_preview": safe_preview,
                "duration_ms": duration_ms,
                "presentation": data.get("presentation"),
                # 工具调用历史的记录 id：实时卡片靠它取全文（与历史卡片同一条路径）
                "record_id": record_id,
                "stage_id": self._current_stage_id(),
            },
        )

    async def _on_pipeline_result(self, data: dict) -> None:
        result = data.get("result")
        if result is None:
            return
        call = data.get("call")
        if call is None or getattr(call, "id", None) not in self._dispatched_call_ids:
            return
        # 终态（含「取消」）在 tool/end 才权威，而完整输出只有这里拿得到 → 先暂存
        self._pending_tool_io[str(call.id)] = {"call": call, "result": result}

    def _record_tool_call(self, tool_name: str, data: dict, status: str,
                          duration_ms: int | None, pending: dict | None) -> str | None:
        """把这次调用交给审计 / 历史回调；返回记录 id（没有回调或失败则 None）。

        审计与历史都不得影响工具结果，也不得让这一轮失败。
        """
        if self.tool_trace is None or pending is None:
            return None
        call = pending["call"]
        result = pending["result"]
        # 结构化事实（code / category / recoverable / result_status）与事件同源：
        # 工具历史据此判断失败是否值得进任务栏，不走错误文本关键词匹配。
        result_facts = tool_feedback.facts(result)
        try:
            record_id = self.tool_trace({
                "tool_name": tool_name,
                "arguments": getattr(call, "arguments", {}),
                "ok": result.ok,
                "result": result.content,
                # 失败原因也要进轨迹：只落输出正文时，失败的调用落下来是空白
                "error": result.error,
                "call_id": str(data.get("call_id") or ""),
                "turn_id": self.turn_id,
                "seq": self._call_seq.get(str(data.get("call_id") or ""), 0),
                "duration_ms": duration_ms,
                "status": status,
                "code": result_facts.get("code"),
                "category": result_facts.get("category"),
                "recoverable": result_facts.get("recoverable"),
                "result_status": result_facts.get("result_status"),
            })
            return str(record_id) if record_id else None
        except Exception:  # noqa: BLE001 - tracing must not break the loop
            logger.warning("tool trace failed for %s", tool_name, exc_info=True)
            return None

    def _record_turn_facts(self, call, result: ToolResult) -> None:
        """把一次调用的终态与工具上报的事实记进本轮台账（只记账，不改执行）。

        见 core/turn_facts.py：台账是「最终答复事实校正」的唯一依据，
        它只认后端已经知道的事实（工具终态 + 开发工具上报的任务状态）。
        """
        self.turn_facts.record_tool(
            call_id=str(getattr(call, "id", "") or ""),
            tool_name=str(getattr(call, "name", "") or ""),
            ok=bool(result.ok),
            status=tool_feedback.status_of(result),
            category=result.category,
            error=result.error,
        )
        self.turn_facts.record_facts(result.facts)

    # -- parallel dispatch & cancellation -----------------------------------

    async def _emit_batch_narrative(self, calls) -> str | None:
        """一次工具批次最多输出一条叙事（批内第一条有效叙事胜出）。

        叙事只描述"这一批要做什么"：连续的低价值读取要么不写，要么合并成一句 ——
        这正是"不要求每次工具调用都提示"的落点。
        """
        if self.narrative_sink is None:
            return None
        for call in calls:
            narrative = parse_narrative(getattr(call, "narrative", None))
            if narrative is None:
                continue
            try:
                return await self.narrative_sink(
                    self.turn_id, narrative, call, [c.id for c in calls]
                )
            except Exception:  # noqa: BLE001 - 表达失败不得影响工具执行
                logger.warning("narrative emission failed", exc_info=True)
                return None
        return None

    async def _flush_active_stream(self, calls=None) -> None:
        """把这条流延后的过程区文字交出去（阶段就位之后，或不再有后续批次时）。

        ``calls`` 给出这一批工具时，带上它们的 id；没有后续批次（取消）时两者都为空。
        失败只记日志：过程区文字不该影响工具执行。
        """
        pending = self._pending_gated_interim
        if pending is not None:
            self._pending_gated_interim = None
            try:
                await self._emit_assistant(
                    self._one_shot_payload(
                        pending["content"],
                        interim=True,
                        evidence=None,
                        calls=list(calls or pending["calls"]),
                    )
                )
            except Exception:  # noqa: BLE001 - 过程区失败不得影响工具执行
                logger.warning("gated interim flush failed", exc_info=True)
        stream = self._active_stream
        if stream is None:
            return
        self._active_stream = None
        try:
            await stream.flush_interim(
                stage_id=self._current_stage_id() if calls else None,
                call_ids=[c.id for c in calls] if calls else [],
            )
        except Exception:  # noqa: BLE001 - 过程区失败不得影响执行
            logger.warning("interim flush failed", exc_info=True)

    async def _dispatch_tool_calls(self, calls, *, publish: bool = True) -> dict[str, Any]:
        """并发安全工具并行（受 max_parallel_tools 限制），其余串行。

        返回 {call.id: ToolResult}，顺序无关（调用方按原始顺序回填）。

        publish=False（统一提问契约 §7 的规划交付提问批次）：这一批的工具结果会
        决定正文是否丢弃，所以**先不发布**叙事与过程区正文；收口时由调用方决定
        交付或丢弃 —— 不先发出去再改判。
        """
        for c in calls:
            self._dispatched_call_ids.add(c.id)
            self._call_seq_next += 1
            self._call_seq[c.id] = self._call_seq_next
        narrative_id: str | None = None
        if publish:
            # 先说明、再执行：叙事事件必须排在本次工具事件之前。
            with self._phase("narrative"):
                narrative_id = await self._emit_batch_narrative(calls)
            # 流式工具轮的正文在**阶段就位之后**才交给过程区：它与刚才这条 STAGE 说明
            # 带同一个 stage_id / call_ids，表现为「同一阶段的历次说明」，
            # 而不是两个并列的过程气泡（Lead 裁决 2026-10-06）。
            await self._flush_active_stream(calls)
        from agent.tools.policy import Concurrency, effective_concurrency

        safe_calls = []
        for c in calls:
            tool = self.registry.get(c.name)
            if tool is not None and effective_concurrency(tool) == Concurrency.PARALLEL:
                safe_calls.append(c)
        safe_ids = {c.id for c in safe_calls}
        unsafe_calls = [c for c in calls if c.id not in safe_ids]
        results: dict[str, Any] = {}

        # 工具等待是一个批次一条顶层细分：并行的多次调用只记批次墙钟，
        # 每次调用自己的耗时仍然在 tool_runs 里（不重复计入合计）。
        with self._phase("tool_wait", f"calls={len(calls)}"):
            # 非安全：严格串行（保持顺序）
            for call in unsafe_calls:
                results[call.id] = await self._guarded_execute(call)

            if safe_calls:
                semaphore = asyncio.Semaphore(self.max_parallel_tools)

                async def _run_safe(call):
                    async with semaphore:
                        return call.id, await self._guarded_execute(call)

                gathered = await asyncio.gather(*(_run_safe(c) for c in safe_calls))
                for call_id, result in gathered:
                    results[call_id] = result
        # 批次结束：把系统知道的真实调用结果补写进叙事记录（失败只记日志）。
        if narrative_id and self.narrative_settler is not None:
            try:
                facts = {c.id: dict(self._tool_facts.get(c.id) or {}) for c in calls}
                await self.narrative_settler(narrative_id, results, calls, facts)
            except Exception:  # noqa: BLE001 - 结算失败不影响工具结果
                logger.warning("narrative settle failed", exc_info=True)
        # 进展判断：按调用顺序看这一批有没有产生新信息（同样的调用 + 同样的结果）。
        # 顺序固定，避免并发批次让判定随调度而变。
        for call in calls:
            result = results.get(call.id)
            if result is None:
                continue
            if str(call.id) in self._topic_blocked_calls:
                # 申请被拒绝 / 失效不是「工具重复失败」：用户选择本身不该触发
                # 「无进展」的继续/停止询问（同一段讨论不再重复打扰）。
                continue
            reason = self.progress.observe(
                tool=call.name,
                arguments=dict(call.arguments or {}),
                ok=bool(getattr(result, "ok", False)),
                result_text=(
                    getattr(result, "content", None) or getattr(result, "error", None) or ""
                ),
            )
            if reason and self._no_progress is None:
                self._no_progress = reason
        return results

    def _has_topic_tool_calls(self, completion: Completion | None) -> bool:
        """这次响应是否请求了话题工具（只有申请桥生效时才算）。"""
        if self.topic_application is None or completion is None:
            return False
        return any(
            str(getattr(call, "name", "")) in TOPIC_TOOL_KINDS
            for call in (completion.tool_calls or [])
        )

    def _topic_answer_preconditions(self) -> tuple[bool, str]:
        """发布正式答案的前提（契约 §3.3）：返回 (可以发布, 未满足的人话原因)。

        这里只读**程序事实**（阶段分步事实 / 未完成操作 / 待重建记录），
        不做任何自然语言判断：

        * 没有话题申请桥的普通轮 / 子任务：全部放行（既有行为不变）；
        * 有未完成话题操作（查重冲突待确认 / 同参数版本等待合法重试 / 审批进行中）
          → 不得发布；
        * 有未消费的待重建目标上下文 → 不得发布；
        * 发生过真实话题操作时：navigation_applied / turn_ownership / context_ready
          三步必须全部完成，任何一步成功都不能替代其它步骤。
        """
        if self.topic_application is None:
            return True, ""
        # 「有没有未完成话题操作」以桥的**当前终态**为准（F07/F10 接缝）：批次里
        # 遗留的 keep_decision_open 不能跨 param_version 泄漏 —— v1 查重冲突留下的
        # 旧标志不得拦住 v2 申请被拒绝后的正式回答。旧替身没有该接口时退回标志。
        progress_getter = getattr(
            self.topic_application, "has_incomplete_operation", None
        )
        if callable(progress_getter):
            try:
                incomplete = bool(progress_getter())
            except Exception:  # noqa: BLE001 - 读不到时退回批次事实
                logger.warning("failed to read topic operation progress", exc_info=True)
                incomplete = bool(self._topic_keep_decision_open)
            if incomplete:
                return False, "话题操作尚未完成（等待冲突确认或同参数版本重试）"
        elif self._topic_keep_decision_open:
            return False, "话题操作尚未完成（等待冲突确认或同参数版本重试）"
        if self._pending_topic_rebuilds:
            return False, "目标话题上下文尚未装配完成"
        stages = self._topic_stages
        if stages is not None:
            touched = (
                stages.tool_success
                or stages.navigation_applied
                or stages.turn_ownership
                or stages.context_ready
            )
            if touched and not (
                stages.navigation_applied
                and stages.turn_ownership
                and stages.context_ready
            ):
                return False, "话题操作的分步事实尚未全部完成"
        # 进行中的操作（审批 / 执行 / 冲突待确认）不算完成：只认程序状态值。
        getter = getattr(self.topic_application, "current_operation", None)
        operation = None
        if callable(getter):
            try:
                operation = getter()
            except Exception:  # noqa: BLE001 - 读不到操作身份不改变前提（按其它事实判断）
                logger.warning("failed to read current topic operation", exc_info=True)
                operation = None
        if operation is not None:
            status = getattr(getattr(operation, "status", None), "value", None)
            conflict = getattr(getattr(operation, "conflict", None), "value", None)
            if status in ("pending", "awaiting_confirmation", "approved", "executing"):
                return False, "话题操作尚未执行完成"
            if conflict == "conflict_pending":
                return False, "查重冲突尚未处理"
        return True, ""

    async def _settle_gated_call(
        self, completion: Completion, *, has_topic_calls: bool
    ) -> None:
        """阶段门收口：先确认这条响应有没有话题工具调用，再决定正文去向（P1-02/F01）。

        缓冲发生在响应过程中（_AssistantStream 的 gate 模式），所以这里**没有**
        「先发后改判」：已实时进过回答区的正文不存在，也不需要改名成过程说明。

        * 含话题工具调用 → 正文一律丢弃（既不能当回答，也不改名成过程说明发出）；
        * 只有普通工具调用（尚未声明回答）→ **保持 DECISION_OPEN**：正文按既有
          过程区口径交付，本轮不开 ANSWERABLE（普通检索不等于话题决策完成）；
        * 准备发布正式答案（无工具调用 / 已声明回答）→ 先检查发布前提，满足才
          ANSWERABLE 并一次性交付正文；不满足则本轮零正式正文、按真实原因收口。
        """
        if self._call_published_segment:
            # Phase 3C：这一段已在阶段门内按本段授权实时交付（声明合法 + 前提满足）。
            # 收尾只认已经发布的正文，绝不把整段 completion 再一次性补发一遍。
            self._call_gate_text = ""
            self._topic_publication_blocked = ""
            return
        # R2：流中已经出现工具调用信号，但本段并未获得逐段正式交付资格。完整
        # completion 的声明 / 无工具文本不得在收尾重新放行。普通工具轮的未声明
        # 进度说明（calls 且无声明）继续走下面的既有过程区路径。规划交付的
        # 显式延后结算是另一条既有语义，不在这里改动。
        if self._call_tool_signal_seen and not self._delivery_plan:
            declared_signal, _signal_body = _split_declared_answer(
                self._call_gate_text or (completion.message.content or "")
            )
            if declared_signal or not completion.tool_calls:
                raw_signal = self._call_gate_text or (completion.message.content or "")
                self._call_gate_text = ""
                self._topic_publication_blocked = ""
                self._call_role = "interim"
                self._call_answer_text = ""
                self._call_undeclared = False
                # 原生档带真实普通工具时，过程文字仍按既有「阶段就位后」通道显式交付；
                # 不带工具 / text 兼容档不展示任何未授权正文或协议块。
                if (
                    not declared_signal
                    and completion.tool_calls
                    and raw_signal.strip()
                    and self.adapter.mode == AdapterMode.NATIVE
                ):
                    redacted_signal = _redact_published(
                        _signal_body if declared_signal else raw_signal, holdback=False
                    )
                    if not any(
                        parse_narrative(getattr(c, "narrative", None)) is not None
                        for c in completion.tool_calls
                    ):
                        self._pending_gated_interim = {
                            "content": redacted_signal,
                            "calls": list(completion.tool_calls),
                        }
                return
        raw = self._call_gate_text or (completion.message.content or "")
        self._call_gate_text = ""
        self._topic_publication_blocked = ""
        calls = list(completion.tool_calls or [])
        if has_topic_calls:
            # 决策未定：这段文字不能当回答，也不能作为过程说明发出去（契约 §3）。
            self._call_role = "interim"
            self._call_answer_text = ""
            self._call_undeclared = False
            return
        declared, body = _split_declared_answer(raw or "")
        # F01：普通工具调用 + 未声明回答 = 工作轮，不是「准备发布正式答案」。
        # 正文只进过程区（native 模式暂存、批次阶段就位后一次性交付），
        # 阶段保持 DECISION_OPEN，后续合理的话题工具调用仍会被正常处理。
        if calls and not declared:
            self._call_role = "interim"
            if body.strip() and self.adapter.mode == AdapterMode.NATIVE:
                self._pending_gated_interim = {
                    "content": _redact_published(body, holdback=False),
                    "calls": calls,
                }
            return
        # 这里是「准备发布正式答案」：无工具调用 / 已声明回答。
        # 发布前提不满足时绝不打开 ANSWERABLE（零正式正文），由主循环如实收口。
        allowed, why = self._topic_answer_preconditions()
        if not allowed:
            self._call_role = "interim"
            self._call_answer_text = ""
            self._call_undeclared = False
            self._topic_publication_blocked = why
            return
        # 前提满足：本轮不需要话题操作，正式回答边界打开。
        # **必须先把 ANSWERABLE 事件真的发出去，再交付正文**（契约 §3 / §8.4：
        # 前端只在可回答阶段展示正式回答；先正文后阶段会让这段唯一的回答被丢弃）。
        await self._open_answerable()
        if declared:
            body = _redact_published(body, holdback=False)
            self._call_role = "answer"
            self._call_answer_text = body
            if body.strip():
                await self._emit_assistant(
                    self._one_shot_payload(
                        body, interim=False, evidence="declared_answer"
                    )
                )
            return
        # 没有声明、也没有工具调用：未声明的正文按正式回答一次性交付（降级路径）。
        body = _redact_published(body, holdback=False)
        self._call_role = "answer"
        self._call_answer_text = body
        self._call_undeclared = bool(body.strip())
        if body.strip():
            await self._emit_assistant(
                self._one_shot_payload(
                    body, interim=False, evidence="undeclared_answer"
                )
            )
        if self._call_undeclared:
            self._note_undeclared_answer()

    async def _note_blocked_publication(self) -> None:
        """发布前提不满足：零正式正文，按真实原因收口（F01 的唯一口径）。"""
        message = (
            "话题决策尚未完成，本轮不发布正式回答：" + self._topic_publication_blocked
        )
        self._warn(message)
        self._stop_code = "topic_operation_incomplete"
        self._stop_reason = message
        self._stop_by = "system"

    # -- 统一提问 / 规划交付（契约 §6 / §7）--------------------------------

    def _drop_call_body(self) -> None:
        """丢弃本次调用的正文与延后的过程区正文（不发布、不交付、不落库）。

        统一提问契约 §6 / §7 的唯一「丢弃」入口：暂停轮与规划交付限制轮都走它，
        保证「不先发出去、也不留到下一轮」。
        """
        self._call_gate_text = ""
        self._call_answer_text = ""
        self._call_role = None
        self._call_undeclared = False
        self._pending_gated_interim = None
        # Phase 3C：先前已经交付并封存的正文段与其回答身份保留（只丢弃本次未交付正文）。

    async def _run_ask_user_batch(self, messages, completion, ask_calls) -> str:
        """执行一个提问批次：只执行 ask_user，成功即暂停本轮。

        契约 §6：同批其它调用**一次都不执行**，也不给它们写 tool 消息。
        返回 "paused"（已暂停，本轮到此结束）或 "continued"（提问失败，模型重新规划）。
        暂停轮不交付正文：整段缓冲的流式正文在这里丢弃；chat 档已经实时发出去的
        过程说明无法撤回，但绝不会被当成正式回答，也不落历史。
        """
        messages.append(completion.message)
        # 规划交付轮：这批工具结果决定正文是否丢弃，所以先不发布叙事 / 过程区正文。
        results = await self._dispatch_tool_calls(
            ask_calls, publish=not self._delivery_plan
        )
        call = ask_calls[0]
        result = results.get(call.id)
        paused = (
            result is not None
            and bool(getattr(result, "ok", False))
            and str(getattr(result, "status", "") or "") == ToolStatus.AWAITING_INPUT.value
        )
        if paused:
            data = getattr(result, "data", None)
            data = data if isinstance(data, dict) else {}
            self._paused_for_questions = True
            self._question_group_id = str(data.get("questionGroupId") or "")
            self._drop_call_body()
            self._delivery_suppressed = self._delivery_plan
            return "paused"
        if result is None:  # pragma: no cover - 管线总会给出结果
            return "continued"
        self._record_turn_facts(call, result)
        if not result.ok:
            self._warn(f"tool {call.name} failed: {result.error}")
        messages.append(
            ChatMessage(
                role="tool",
                tool_call_id=call.id,
                content=tool_feedback.message(
                    result, tool_name=call.name, call_id=call.id
                ),
            )
        )
        return "continued"

    @staticmethod
    def _delivery_batch_suppresses(results: dict[str, Any], calls) -> bool:
        """本批是否出现「成功提问 / 成功 board_propose_intents」。

        契约 §7：规划交付轮的正文在这两种成功结果下必须整段丢弃（只呈现弹窗 /
        只呈现意图卡）。只看工具终态，不按正文措辞推断。
        """
        for call in calls or []:
            name = str(getattr(call, "name", "") or "")
            if name not in (ASK_USER_TOOL_NAME, "board_propose_intents"):
                continue
            result = results.get(getattr(call, "id", ""))
            if result is not None and bool(getattr(result, "ok", False)):
                return True
        return False

    async def _release_deferred_delivery(self, completion, results) -> bool:
        """规划交付轮：工具结果确定后再决定正文去向。

        返回 True = 本批成功提问 / 提案，正文已丢弃（不发布、不落库）；
        False = 按原有语义交付（阶段门一次性交付 / 过程区），绝不先发后改判。
        """
        self._delivery_deferred = False
        if self._delivery_suppressed or self._delivery_batch_suppresses(
            results, completion.tool_calls or []
        ):
            self._delivery_suppressed = True
            self._drop_call_body()
            return True
        if self._delivery_deferred_gated:
            await self._settle_gated_call(
                completion, has_topic_calls=self._delivery_deferred_topic_calls
            )
        else:
            await self._emit_one_shot_assistant(completion)
        # 与既有顺序一致：延后的过程区正文在这一批的阶段就位后再交付。
        await self._flush_active_stream(completion.tool_calls or [])
        return False

    async def _settle_late_topic_calls(self, completion: Completion) -> None:
        """ANSWERABLE 之后迟到的导航请求：不执行、可见警告、不改本轮归属（P1-02）。

        按既有 _warn_late_tool_calls 的口径变成可观察警告；本轮按已有正文收尾，
        迟到的工具一次都不执行。已实时发布过的正式回答保持原样（永不移动）。
        """
        await self._warn_late_tool_calls(completion.tool_calls)
        if self._stream_emitted and self._call_role == "answer":
            return  # 正式回答已经实时发布：归属不变，正文不再重复交付
        if self._stream_emitted:
            # 过程区文字已经发出：不能当正式回答；按「本轮没有回答」走兜底。
            self._call_answer_text = ""
            return
        # R2：流中已有工具信号却未交付正式正文：不得从完整 completion 重新提升。
        if self._call_tool_signal_seen and not self._delivery_plan:
            self._call_answer_text = ""
            if self._call_role != "answer":
                self._call_role = "interim"
            return
        content = completion.message.content or ""
        body = _redact_published(content, holdback=False)
        if not body.strip():
            self._call_answer_text = ""
            return
        self._call_role = "answer"
        self._call_answer_text = body
        self._call_undeclared = True
        await self._emit_assistant(
            self._one_shot_payload(body, interim=False, evidence="undeclared_answer")
        )
        self._note_undeclared_answer()

    async def _apply_topic_rebuilds(self, messages: list[ChatMessage]) -> bool:
        """工具结果回填之后：把本轮 system 换成目标话题的上下文（P1-03）。

        成功 → 消费待重建记录、只替换/插入第一条 system 消息（user 消息、真实
        媒体内容块与工具消息一律不动，也**不**把原话题的历史复制过来），置
        stages.context_ready / topic_phase=ANSWERABLE，返回 True。

        失败（异常 / 空 / 不完整）→ **不清空待重建记录、不继续用旧 system 回答**：
        置 RECOVERABLE_FAILURE、发可观察错误事件、写恢复记录、结束本轮，返回 False。
        """
        topic_ids = list(dict.fromkeys(self._pending_topic_rebuilds))
        if not topic_ids:
            return True
        # 同一轮归属只固定一次：目标取最近一次真实导航的目标。
        topic_id = topic_ids[-1]
        builder = getattr(self.topic_application, "build_system", None)
        self.set_topic_phase(TopicPhase.CONTEXT_PREPARING, target_topic_id=topic_id)
        await self.flush_topic_phase_events()
        new_system: str | None = None
        failure: Exception | None = None
        try:
            if callable(builder):
                new_system = await builder(topic_id)
        except Exception as exc:  # noqa: BLE001 - 装配失败是「可恢复失败」，不是回答
            failure = exc
        if failure is not None:
            await self._topic_context_prepare_failed(
                topic_id, exc=failure, detail=sanitize_error_text(str(failure))
            )
            return False
        if not isinstance(new_system, str) or not new_system.strip():
            await self._topic_context_prepare_failed(
                topic_id, exc=None, detail="目标话题上下文为空"
            )
            return False
        # 只有准备成功才消费待重建记录（失败保留，恢复入口只重做未完成步骤）。
        self._pending_topic_rebuilds.clear()
        # 失败已返回：保留下来的既有正式段不受影响（不再从旧上下文生成任何新正文）。
        system_message = ChatMessage(role="system", content=new_system)
        marker = self._continuation_marker()
        if marker is not None and str(marker.get("target_topic") or "") == topic_id:
            # Phase 3C 契约 §7：已交付正文后的批准换题 = 新话题的关联续作，而不是搬迁。
            # 只把「目标话题 system + 原请求原文」交给模型：原话题的已交付正文、工具
            # 参数 / 结果、历史消息、旧附件材料都不跨话题复制；调用方把目标片段 /
            # 父答案身份（marker）留在 ctx 供落库使用。
            original = self._original_request_text or ""
            self.media_parts = []
            messages.clear()
            messages.append(system_message)
            resume_note = self._continuation_resume_note()
            if resume_note:
                messages.append(ChatMessage(role="system", content=resume_note))
            messages.append(ChatMessage(role="user", content=original))
            self._pending_continuation = None
        else:
            # 尚未交付正式正文（case A）：沿用既有已验证的切换机制 —— 只替换/插入
            # 第一条 system，原用户消息、媒体材料与既有工具消息保持原样。
            if messages and messages[0].role == "system":
                messages[0] = system_message
            else:
                messages.insert(0, system_message)
        stages = self._topic_stages or TopicStages()
        stages.context_ready = True
        stages.failed_stage = ""
        stages.failure = ""
        self._topic_stages = stages
        # Case A：本轮尚未交付正式正文，整轮（同一逻辑回答）归属到目标话题；
        # 后续 TurnResult.answers 的 topic_id 与保存片段必须指向目标话题。
        self.topic_id = topic_id
        self.set_topic_phase(TopicPhase.ANSWERABLE, target_topic_id=topic_id)
        await self.flush_topic_phase_events()
        return True

    def _continuation_marker(self) -> dict | None:
        """已批准换题的续作事实（orchestrator 同步在 ctx / bridge 随 directive 回传）。"""
        if self._pending_continuation is not None:
            return dict(self._pending_continuation)
        bridge = self.topic_application
        ctx = getattr(bridge, "ctx", None) if bridge is not None else None
        marker = getattr(ctx, "topic_application_continuation", None) if ctx is not None else None
        if isinstance(marker, dict) and marker.get("target_topic"):
            return dict(marker)
        return None

    def _current_recovery_navigation_version(self) -> int | None:
        """失败时刻的真实导航版本（恢复基线）；读不到就如实 None（不猜数字）。"""
        try:
            from agent.services.navigation_version import current as _current
        except Exception:  # noqa: BLE001 - 迁移/模块未就绪：恢复时按「无法校验」处理
            return None
        app = getattr(self.topic_application, "app", None)
        conn = getattr(app, "conn", None)
        if conn is None:
            getter = getattr(self.topic_application, "_conn", None)
            if callable(getter):
                try:
                    conn = getter()
                except Exception:  # noqa: BLE001
                    conn = None
        if conn is None:
            return None
        try:
            return int(_current(conn))
        except Exception:  # noqa: BLE001 - 读版本失败不阻断失败记录
            logger.warning("failed to read navigation version for recovery", exc_info=True)
            return None

    def _topic_recovery_identity(self) -> dict:
        """恢复记录需要的操作身份 / 用户消息（事实只从桥回传，不按文本猜）。"""
        operation = None
        operation_getter = getattr(self.topic_application, "current_operation", None)
        if callable(operation_getter):
            try:
                operation = operation_getter()
            except Exception:  # noqa: BLE001 - 拿不到操作身份不影响失败事实
                operation = None
        bridge_ctx = getattr(self.topic_application, "ctx", None)
        return {
            "operation_id": (
                getattr(operation, "operation_id", None) or self._topic_operation_id
            ),
            "param_version": getattr(operation, "param_version", None),
            "base_nav_version": getattr(operation, "base_nav_version", None),
            "recovery_nav_version": self._current_recovery_navigation_version(),
            "from_topic_id": (
                getattr(operation, "from_topic", None)
                or getattr(bridge_ctx, "bound_topic", None)
            ),
            "user_message_id": (
                getattr(bridge_ctx, "user_message_id", None)
                or getattr(operation, "user_message_id", None)
            ),
        }

    async def _topic_context_prepare_failed(
        self, topic_id: str, *, exc: Exception | None, detail: str
    ) -> None:
        """上下文准备失败：可恢复失败 + 可观察错误 + 恢复记录（P1-03）。"""
        from agent.services.topic_recovery import record_topic_failure
        from agent.services.topic_operation import stage_failure_message

        stages = self._topic_stages or TopicStages()
        stages.failed_stage = "context_prepare"
        stages.failure = _redact_published(str(detail or ""), holdback=False)
        stages.context_ready = False
        self._topic_stages = stages
        message = f"{stage_failure_message(stages)}：{stages.failure}"
        scope = getattr(self.topic_application, "app", None) or self.topic_application
        identity = self._topic_recovery_identity()
        record = record_topic_failure(
            scope,
            turn_id=str(self.turn_id or ""),
            topic_id=topic_id,
            failed_stage="context_prepare",
            message=message,
            stages=stages,
            **identity,
        )
        self._topic_recovery = {
            "record_id": record["record_id"],
            "kind": record["kind"],
            "failed_stage": "context_prepare",
            "message": message,
            "retryable": True,
        }
        # 阶段事件必须**一次**带上恢复事实（先发一个没有 recovery 的同阶段事件
        # 会因阶段未变化而被后续调用吞掉，前端就拿不到 record_id）。
        self.set_topic_phase(
            TopicPhase.RECOVERABLE_FAILURE,
            target_topic_id=topic_id,
            recovery=self._topic_recovery,
        )
        self._warn(message)
        await self._emit(
            EventType.ERROR,
            {
                "code": "topic_context_prepare_failed",
                "message": message,
                "recoverable": True,
                "operation_id": self._topic_operation_id,
                "topic_id": topic_id,
                "failed_stage": "context_prepare",
                "recovery": dict(self._topic_recovery),
            },
        )
        self._stop_code = "topic_context_prepare_failed"
        self._stop_reason = message
        self._stop_by = "system"
        await self.flush_topic_phase_events()

    def _active_topic_id(self) -> str | None:
        """真实 Anchor 的当前话题（只读；读不到为 None，不猜）。"""
        navigation = getattr(getattr(self.topic_application, "app", None), "navigation", None)
        anchors = getattr(navigation, "anchors", None)
        getter = getattr(anchors, "get_active", None)
        if not callable(getter):
            return None
        try:
            active = getter()
        except Exception:  # noqa: BLE001 - 只读事实，读不到按未知处理
            logger.warning("failed to read active anchor", exc_info=True)
            return None
        value = getattr(active, "topic_id", None) if active is not None else None
        if value:
            return str(value)
        # 桥自己也有只读 Anchor 读取面（不同装配形状下取同一个真实事实）。
        bridge_getter = getattr(self.topic_application, "_active_topic", None)
        if callable(bridge_getter):
            try:
                found = bridge_getter()
            except Exception:  # noqa: BLE001 - 只读事实，读不到按未知处理
                logger.warning("failed to read bridge active topic", exc_info=True)
                found = None
            return str(found) if found else None
        return None

    @staticmethod
    def _directive_ownership_failed(directive: dict | None) -> bool:
        """directive 是否报告「话题已成功、但归属搬迁 / 后置处理失败」（F06）。

        只认程序事实：结构化的 ownership_failed 标记、分步事实里的
        failed_stage="ownership"，或桥用诚实失败结果替换时的结构化错误码。
        **不**按错误文本猜。
        """
        if not isinstance(directive, dict):
            return False
        if bool(directive.get("ownership_failed")):
            return True
        stages = directive.get("stages")
        if isinstance(stages, dict) and str(stages.get("failed_stage") or "") == "ownership":
            return True
        replacement = directive.get("result")
        code = str(getattr(replacement, "code", "") or "") if replacement is not None else ""
        return code in {"rebind_failed", "rebind_unavailable", "topic_target_missing"}

    async def _note_causal_navigation(self, directive: dict | None) -> None:
        """F05：同轮操作**真实导航成功**后，用 C 的明确方法更新本轮决策快照。

        只在本轮自己的合法收尾里调用（不算外来手动导航、不推进导航版本）：
        后续同轮操作以新快照为起点。快照事实只从桥回传的权威字段读
        （topic_id / fragment_id / nav_version），不在这里二次读当前版本或猜值。

        可观察性：directive 自称工具成功、却缺少 navigation_applied /
        turn_ownership 分步事实时**不静默**跳过 —— 记一条 WARNING（每批一次），
        防止将来桥改字段后因果更新悄悄失效。
        """
        if not isinstance(directive, dict):
            return
        stages = directive.get("stages")
        if not isinstance(stages, dict):
            return
        if not (stages.get("navigation_applied") and stages.get("turn_ownership")):
            if bool(stages.get("tool_success")):
                message = (
                    "话题操作报告成功，但 directive 缺少 navigation_applied / "
                    "turn_ownership 分步事实：本轮决策快照不做因果更新（不猜值）。"
                )
                self._warn(message)
                if not self._causal_update_warned:
                    self._causal_update_warned = True
                    await self._emit(
                        EventType.WARNING,
                        {
                            "code": "topic_causal_update_missing",
                            "message": message,
                            "recoverable": True,
                        },
                    )
            return
        note = getattr(self.topic_application, "note_decision_navigation", None)
        if not callable(note):
            return
        try:
            note(
                topic_id=directive.get("topic_id") or directive.get("target_topic_id"),
                fragment_id=directive.get("fragment_id"),
                nav_version=directive.get("nav_version"),
            )
        except Exception:  # noqa: BLE001 - 快照更新失败不改变已发生的真实导航
            logger.warning("failed to update decision snapshot after navigation", exc_info=True)

    async def _topic_ownership_failed(
        self,
        *,
        topic_id: str | None,
        detail: str,
        operation_id: str | None = None,
        tool_success: bool = False,
    ) -> None:
        """归属失败收口（F06）：RECOVERABLE_FAILURE + 恢复记录 + ERROR + 零正式答案。

        只在「话题工具 / 导航已经成功」之后调用：已成功的事实不回滚，失败阶段
        如实记 failed_stage="ownership"；恢复入口按该阶段先修归属再装配上下文
        再回答（不重跑工具、不复制用户消息）。
        """
        if self._topic_fatal_failure:
            return  # 一个批次里只收口一次（同一事实不重复写记录 / 发事件）
        from agent.services.topic_recovery import record_topic_failure
        from agent.services.topic_operation import stage_failure_message

        stages = self._topic_stages or TopicStages()
        if tool_success:
            # 事实：话题工具确实执行成功了（后置回调异常时由调用方按真实结果告知）。
            stages.tool_success = True
        stages.failed_stage = "ownership"
        stages.turn_ownership = False
        stages.context_ready = False
        stages.answer_complete = False
        stages.failure = _redact_published(str(detail or ""), holdback=False)
        self._topic_stages = stages
        target_topic = (
            str(topic_id or "").strip()
            or str(self._topic_target_topic_id or "").strip()
            or str(self._active_topic_id() or "")
        )
        message = f"{stage_failure_message(stages)}：{stages.failure}".strip()
        scope = getattr(self.topic_application, "app", None) or self.topic_application
        identity = self._topic_recovery_identity()
        effective_operation_id = operation_id or identity.get("operation_id")
        if effective_operation_id:
            identity["operation_id"] = str(effective_operation_id)
            # 后置回调异常路径没有 directive，操作身份只能来自桥的权威事实；
            # 写回 loop 自己的字段，ERROR / 阶段事件才能带上同一个 operation_id。
            self._topic_operation_id = str(effective_operation_id)
        record = record_topic_failure(
            scope,
            turn_id=str(self.turn_id or ""),
            topic_id=target_topic or None,
            failed_stage="ownership",
            message=message,
            stages=stages,
            **identity,
        )
        self._topic_recovery = {
            "record_id": record["record_id"],
            "kind": record["kind"],
            "failed_stage": "ownership",
            "message": message,
            "retryable": True,
        }
        # 阶段事件一次带上恢复事实（先发同阶段无 recovery 的事件会被吞掉）。
        self.set_topic_phase(
            TopicPhase.RECOVERABLE_FAILURE,
            target_topic_id=target_topic or None,
            recovery=self._topic_recovery,
        )
        self._warn(message)
        await self._emit(
            EventType.ERROR,
            {
                "code": "topic_ownership_failed",
                "message": message,
                "recoverable": True,
                "operation_id": self._topic_operation_id,
                "topic_id": target_topic or None,
                "failed_stage": "ownership",
                "recovery": dict(self._topic_recovery),
            },
        )
        self._stop_code = "topic_ownership_failed"
        self._stop_reason = message
        self._stop_by = "system"
        self._topic_fatal_failure = True
        await self.flush_topic_phase_events()

    async def _guarded_execute(self, call) -> Any:
        """在独立 task 中执行，登记到 _active_tool_tasks 以便 cancel()。"""
        import time as _time

        # 取消检查点：已取消就不再启动这次工具调用
        if self.is_cancelled():
            return ToolResult(ok=False, error="turn cancelled")
        task = asyncio.current_task()
        if task is not None:
            self._active_tool_tasks.add(task)
        _t0 = _time.perf_counter()
        policy: str | None = None
        try:
            # 话题申请：在工具执行之前拦截。非 None 表示这次调用已经被申请流程
            # 处理完（用户拒绝 / 失效 / 同轮重复等）——**工具一定没有执行**，
            # 这里只写 trace 与状态，不发 TOOL_START/TOOL_END（不伪造执行卡片）。
            blocked = None
            if self.topic_application is not None:
                blocked = await self.topic_application.before_tool(call)
            if blocked is not None:
                policy = "topic_application"
                self._topic_blocked_calls.add(str(call.id))
                _blocked_result = blocked
                # F07/F10 接缝：被拦截调用不经过 after_tool，但桥现在把**当前终态**
                # 写进 facts。旧批次的 keep_decision_open 必须在这里被新事实覆盖，
                # 否则「v1 冲突 → v2 改名 → 用户拒绝 v2」会永久拦住发布前提。
                facts = getattr(_blocked_result, "facts", None)
                if isinstance(facts, dict) and "keep_decision_open" in facts:
                    self._topic_keep_decision_open = bool(
                        facts.get("keep_decision_open")
                    )
                if self.trace is not None:
                    self.trace.tool_run(
                        call_id=call.id,
                        tool=call.name,
                        arguments=dict(call.arguments or {}),
                        ok=False,
                        error=_blocked_result.error,
                        duration_ms=int((_time.perf_counter() - _t0) * 1000),
                        policy=policy,
                        result=_blocked_result.content,
                    )
                return _blocked_result
            result = await self.registry.execute(call)
            # 工具真实执行之后：批准过的话题申请在这里完成归属搬迁，并告诉
            # _run 用目标话题重建 system。工具失败 / 后置失败都返回诚实结果。
            if self.topic_application is not None:
                try:
                    directive = await self.topic_application.after_tool(call, result)
                except Exception as exc:  # noqa: BLE001 - 后置失败不得吞掉/伪造工具结果
                    directive = None
                    detail = sanitize_error_text(str(exc))
                    is_topic_tool = str(getattr(call, "name", "")) in TOPIC_TOOL_KINDS
                    if is_topic_tool and bool(getattr(result, "ok", False)):
                        # F06：话题工具本身已经成功，归属搬迁 / 后置处理却抛异常 ——
                        # 本轮归属事实不可信：进入可恢复失败、零正式答案，不再
                        # 继续用旧 system 回答（恢复入口先修归属再装配上下文）。
                        await self._topic_ownership_failed(
                            topic_id=self._active_topic_id(),
                            detail=detail,
                            tool_success=bool(getattr(result, "ok", False)),
                        )
                    else:
                        # 非话题工具（或工具本身失败）的普通后置异常保持既有容错。
                        self._warn("话题申请后置处理失败：" + detail)
                if directive:
                    replacement = directive.get("result")
                    if isinstance(replacement, ToolResult):
                        result = replacement
                    # 权威事实（operation_id / target_topic_id / stages）只从桥回传
                    # 的数据里读，不按错误文本猜（P1-03 / P1-05）。
                    self._absorb_topic_directive(directive)
                    if self._directive_ownership_failed(directive):
                        # F06：工具/导航成功、归属搬迁失败：可恢复失败 + 恢复记录，
                        # 本轮零正式答案；不再重建上下文、不再发起模型调用。
                        await self._topic_ownership_failed(
                            topic_id=(
                                directive.get("topic_id")
                                or directive.get("target_topic_id")
                            ),
                            detail=str(
                                getattr(replacement, "error", "")
                                or getattr(result, "error", "")
                                or "话题归属搬迁失败"
                            ),
                            operation_id=directive.get("operation_id"),
                        )
                    else:
                        # F05 因果更新：真实导航 + 归属搬迁都成功时，本轮快照跟着
                        # 更新到操作结果的权威位置（同轮自己的合法收尾）。
                        await self._note_causal_navigation(directive)
                        rebind_topic = directive.get("rebind_topic_id")
                        if rebind_topic:
                            self._pending_topic_rebuilds.append(str(rebind_topic))
            if self.guard is not None:
                verdict = self.guard.observe(call.name, dict(call.arguments), result.ok)
                if verdict == GuardVerdict.BLOCK:
                    policy = "block"
                    result = ToolResult(ok=False, error="guard: 重复失败已被拦截")
                elif verdict == GuardVerdict.HALT:
                    # 阈值到了不再直接终止本轮：先问用户要不要继续（2026-09-22 起）。
                    policy = "halt"
                    failures = self.guard.failures_for(call.name)
                    if self.approvals is None:
                        # 没有审批通道（子任务 / 单元测试）：退回旧的终止行为，不静默继续
                        self._halted = True
                        self._stop_note = self._halt_stop_note(call.name, failures, result.error)
                        self._stop_code = "guard_halt"
                        self._stop_by = "system"
                        self._stop_reason = f"工具 {call.name} 连续失败 {failures} 次"
                        self._warn(
                            f"guard: {call.name} 累计失败 {failures} 次，已终止本轮（无审批通道）"
                        )
                    else:
                        with self._phase("approval_wait", "tool_failures"):
                            decision = await self.approvals.request(
                                "continue",
                                {
                                    "reason": "tool_failures",
                                    "tool": call.name,
                                    "failures": failures,
                                    # 复用预算那条「继续/停止」的通道：把当前预算一并给出，
                                    # 界面不必为"为什么问"单独做一套 UI。
                                    "used_iterations": self.budget.used_iterations,
                                    "max_iterations": self.budget.max_iterations,
                                    "used_tokens": self.budget.used_tokens,
                                    "token_budget": self.budget.token_budget,
                                },
                            )
                        if decision.decision == "approved":
                            self.guard.reset_tool(call.name)
                            self._warn(
                                f"guard: {call.name} 累计失败 {failures} 次，用户选择继续（计数已清零）"
                            )
                        else:
                            self._halted = True
                            self._stop_note = self._halt_stop_note(call.name, failures, result.error)
                            self._stop_code = "guard_halt"
                            self._stop_by = "user"
                            self._stop_reason = f"工具 {call.name} 连续失败 {failures} 次"
                            self._warn(
                                f"guard: {call.name} 累计失败 {failures} 次，用户选择停止本轮"
                            )
                        await self._record_continue_choice(
                            decision,
                            approved=decision.decision == "approved",
                            what="工具连续失败",
                        )
                elif verdict == GuardVerdict.WARN:
                    policy = "warn"
                    self._warn(
                        f"guard: {call.name} 已累计失败 {self.guard.failures_for(call.name)} 次，建议换方法"
                    )
            if self.trace is not None:
                self.trace.tool_run(
                    call_id=call.id,
                    tool=call.name,
                    arguments=dict(call.arguments),
                    ok=result.ok,
                    error=result.error,
                    duration_ms=int((_time.perf_counter() - _t0) * 1000),
                    policy=policy,
                    result=result.content,
                )
            return result
        finally:
            if task is not None:
                self._active_tool_tasks.discard(task)

    async def _record_continue_choice(
        self, decision, *, approved: bool, what: str
    ) -> None:
        """旧「继续/停止」审批是**决定**而不是可执行操作：只把用户选择写清。

        Lead 裁决：不得为它写 executed/failed（那会把「用户点了继续」伪造成
        「操作执行成功」）。历史 outcome 保持 approved/rejected，summary 说明
        「用户选择继续/开始下一轮」或「用户选择停止本轮」。
        """
        recorder = getattr(self.approvals, "record_legacy_choice", None)
        approval_id = getattr(decision, "approval_id", None)
        if not callable(recorder) or not approval_id:
            return
        summary = (
            "用户选择继续（" + what + "）：开始下一轮"
            if approved
            else "用户选择停止本轮（" + what + "）"
        )
        try:
            recorder(str(approval_id), approved=bool(approved), summary=summary)
        except Exception:  # noqa: BLE001 - 收尾失败不影响本轮继续/停止
            logger.warning("failed to record continue approval choice", exc_info=True)

    def cancel(self) -> None:
        """取消本轮：在途工具调用 + 正在等待的模型请求。

        工具那条走 registry（它会把 CancelledError 转成 aborted）；
        模型请求那条由 `_await_completion` 的竞速负责 —— 只设标志位的话，
        请求还是会跑完，用户按了停止却要一直等。
        """
        self._cancel_event.set()
        self._cancel_stage_timer()
        for task in list(self._active_tool_tasks):
            task.cancel()

    def push_notice(self, text: str) -> None:
        """Queue a system notice; injected before the next PLANNING step."""
        self._notices.append(text)

    def active_tools(self) -> list[dict]:
        """此刻真正在执行中的工具（TOOL_START 到了、TOOL_END 还没到）。

        runtime snapshot 用它回答「现在在跑哪些工具」：客户端在 RESYNC 之后
        把不在这个列表里的「运行中」卡片收口，避免 TOOL_END 丢失后永久转圈。
        """
        return [
            record
            for record in self.tool_state.snapshot(
                active_turn_id=self.turn_id, turn_id=self.turn_id
            )
            if record["status"] == "running"
        ]

    # -- 正式回答发布边界（P1-02） -----------------------------------------

    @staticmethod
    def _coerce_topic_phase(phase: Any) -> TopicPhase | None:
        """外部阶段值 → TopicPhase；拿不准的一律按「不可发布」的安全侧处理。"""
        if phase is None:
            return None
        if isinstance(phase, TopicPhase):
            return phase
        try:
            return TopicPhase(str(phase).strip().lower())
        except ValueError:
            return TopicPhase.RECOVERABLE_FAILURE

    def set_topic_phase(
        self,
        phase: TopicPhase | str | None,
        *,
        operation_id: str | None = None,
        approval_id: str | None = None,
        target_topic_id: str | None = None,
        recovery: dict | None = None,
    ) -> None:
        """设置本轮正式回答的发布阶段（唯一阶段入口，sync，供话题申请桥回调）。

        只有 publishes_formal_answer(topic_phase) 为真的阶段允许发布正式正文。
        阶段变化会发可观察的 TOPIC_PHASE 事件；本方法是 sync 的（桥在工具执行
        路径里回调），事件发布以任务方式调度，await flush_topic_phase_events()
        可确保它已经发出去（循环自己的检查点与测试用它）。
        """
        parsed = self._coerce_topic_phase(phase)
        previous = self.topic_phase
        self.topic_phase = parsed
        if parsed is TopicPhase.ANSWERABLE:
            # AUTHORITATIVE：已到可发布阶段 = 决策已经解决；批次遗留的
            # keep_decision_open 不得越权继续拦住正式回答（F07/F10 接缝）。
            self._topic_keep_decision_open = False
        if operation_id is not None:
            self._topic_operation_id = str(operation_id)
        if approval_id is not None:
            self._topic_approval_id = str(approval_id)
        if target_topic_id is not None:
            self._topic_target_topic_id = str(target_topic_id)
        if recovery is not None:
            self._topic_recovery = dict(recovery)
        if parsed is previous or parsed is None:
            return
        payload = {
            "phase": parsed.value,
            "operation_id": self._topic_operation_id,
            "approval_id": self._topic_approval_id,
            "target_topic_id": self._topic_target_topic_id,
            "recovery": dict(self._topic_recovery) if self._topic_recovery else None,
        }
        self._topic_phase_unsent = payload
        self._schedule_topic_phase_emit()

    def _schedule_topic_phase_emit(self) -> None:
        """把待发阶段事件调度出去（sync 上下文里只能 create_task）。"""
        if self._topic_phase_unsent is None:
            return
        event_type = getattr(EventType, "TOPIC_PHASE", None)
        if event_type is None:  # pragma: no cover - 旧事件定义：不伪造事件类型
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - 同步上下文：等下一个检查点补发
            return
        payload = self._topic_phase_unsent
        self._topic_phase_unsent = None
        task = loop.create_task(self._emit(event_type, payload))
        self._topic_phase_tasks.add(task)
        task.add_done_callback(self._topic_phase_tasks.discard)

    async def flush_topic_phase_events(self) -> None:
        """确保已设置的阶段事件真的发出去了（检查点 / 收尾 / 测试用）。"""
        if self._topic_phase_unsent is not None:
            payload = self._topic_phase_unsent
            self._topic_phase_unsent = None
            event_type = getattr(EventType, "TOPIC_PHASE", None)
            if event_type is not None:
                await self._emit(event_type, payload)
        pending = [task for task in self._topic_phase_tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _open_answerable(self) -> None:
        """本轮决策已解决且没有待准备的话题上下文 → 允许发布正式回答。"""
        if not publishes_formal_answer(self.topic_phase):
            self.set_topic_phase(TopicPhase.ANSWERABLE)
            await self.flush_topic_phase_events()

    @property
    def topic_stages(self) -> TopicStages | None:
        """本轮话题操作的分步事实（没有话题操作时为 None）。"""
        return self._topic_stages

    def _absorb_topic_directive(self, directive: dict | None) -> None:
        """消费话题申请桥 after_tool 回传的权威事实（不按错误文本猜阶段）。"""
        if not isinstance(directive, dict):
            return
        operation_id = directive.get("operation_id")
        target_topic_id = directive.get("target_topic_id")
        stages = directive.get("stages")
        if operation_id is not None:
            self._topic_operation_id = str(operation_id)
        if target_topic_id is not None:
            self._topic_target_topic_id = str(target_topic_id)
        if isinstance(stages, dict):
            current = self._topic_stages or TopicStages()
            for name in TopicStages.__dataclass_fields__:  # type: ignore[attr-defined]
                if name in stages:
                    setattr(current, name, stages[name])
            self._topic_stages = current
        # 操作尚未终结（查重冲突待确认 / 同参数版本等待合法重试）：保持决策开放，
        # 不得在本批工具之后强制 ANSWERABLE。只在有 directive 时更新（不泄漏旧值）。
        self._topic_keep_decision_open = bool(directive.get("keep_decision_open"))
        continuation = directive.get("topic_application_continuation")
        if isinstance(continuation, dict) and continuation.get("target_topic"):
            self._pending_continuation = dict(continuation)


    def _topic_answer_failure_recoverable(self) -> bool:
        """回答失败是否属于「话题已切换、上下文已就绪，但回答没完成」（P1-03）。"""
        if self.topic_application is None or self._topic_stages is None:
            return False
        stages = self._topic_stages
        if stages.answer_complete:
            return False
        if not (stages.context_ready or stages.navigation_applied or stages.tool_success):
            return False
        return self.topic_phase is not TopicPhase.RECOVERABLE_FAILURE

    async def _record_topic_answer_failure(self, exc: Exception) -> None:
        """回答阶段失败：单独记 failed_stage=answer，单独恢复（不冒充工具失败）。"""
        from agent.services.topic_recovery import record_topic_failure
        from agent.services.topic_operation import stage_failure_message

        stages = self._topic_stages or TopicStages()
        stages.failed_stage = "answer"
        stages.answer_complete = False
        stages.failure = _redact_published(sanitize_error_text(str(exc)), holdback=False)
        self._topic_stages = stages
        topic_id = self._topic_target_topic_id or ""
        message = f"{stage_failure_message(stages)}：{stages.failure}"
        scope = getattr(self.topic_application, "app", None) or self.topic_application
        identity = self._topic_recovery_identity()
        record = record_topic_failure(
            scope,
            turn_id=str(self.turn_id or ""),
            topic_id=topic_id,
            failed_stage="answer",
            message=message,
            stages=stages,
            **identity,
        )
        self._topic_recovery = {
            "record_id": record["record_id"],
            "kind": record["kind"],
            "failed_stage": "answer",
            "message": message,
            "retryable": True,
        }
        self.set_topic_phase(TopicPhase.RECOVERABLE_FAILURE, recovery=self._topic_recovery)
        self._warn(message)
        await self._emit(
            EventType.ERROR,
            {
                "code": "topic_answer_failed",
                "message": message,
                "recoverable": True,
                "operation_id": self._topic_operation_id,
                "topic_id": topic_id,
                "failed_stage": "answer",
                "recovery": dict(self._topic_recovery),
            },
        )
        self._stop_code = "topic_answer_failed"
        self._stop_reason = message
        self._stop_by = "system"
        await self.flush_topic_phase_events()

    # -- event helpers ----------------------------------------------------

    async def _emit(self, event_type: EventType, data: dict) -> None:
        if self.turn_id:
            data = {**data, "turn_id": self.turn_id}
        await self.bus.publish(make_event(event_type, data))

    def _phase(self, name: str, detail: str | None = None):
        """阶段计时上下文（见 trace/phases.py）；没有 trace 时是空上下文。

        「这一轮的时间去哪了」必须由阶段账本回答，而不是只看模型/工具耗时：
        真实事故是 51.5 秒的一轮只有 1.7 秒模型调用被记录，其余全是 unknown。
        """
        tracer = self.trace
        phase = getattr(tracer, "phase", None)
        if phase is None:
            return nullcontext()
        return phase(name, detail)

    def _warn(self, message: str) -> None:
        from agent.trace.redact import redact_text

        # 警告文本可能引用工具 / 厂商回显：新增可见输出路径必须过脱敏（契约 C3）。
        message = redact_text(str(message))
        self._warnings.append(message)
        logger.warning(message)
        if self.trace is not None:
            self.trace.warning("loop", message)

    def _scratch_notice(self) -> str | None:
        """本轮临时目录里有未保存的文件时，把清单交给模型（下一次回答之前）。

        这是「b 方案」的保存机会：模型看到清单后可以用 save_turn_outputs 保存到
        工作区；不保存的话，这一轮结束时临时目录直接删除（走 AgentLoop.run 的收尾）。
        同一批文件只提醒一次（保存后不再出现在 unsaved 里）。
        """
        from agent.services import turn_scratch

        scratch = turn_scratch.current()
        if scratch is None:
            return None
        unsaved = [
            item
            for item in scratch.unsaved()
            if str(item.get("path") or "") not in self._scratch_notified
        ]
        if not unsaved:
            return None
        shown = unsaved[:20]
        lines = ["【本轮临时文件】以下文件在本轮临时目录里，还没有保存："]
        lines.extend("- " + str(item.get("path") or "") for item in shown)
        if len(unsaved) > len(shown):
            lines.append(f"- 另有 {len(unsaved) - len(shown)} 个文件")
        lines.append(
            "这个临时目录在本轮结束时删除。要保留就用 save_turn_outputs 保存到工作区；"
            "不保存就直接删除。"
        )
        for item in unsaved:
            self._scratch_notified.add(str(item.get("path") or ""))
        return "\n".join(lines)

    @staticmethod
    def _halt_stop_note(tool: str, failures: int, error: str | None) -> str:
        """护栏终止时的收尾文本：哪个工具、失败几次、最后一次为什么失败。"""
        return (
            f"本轮没有产生回答：工具 {tool} 连续失败 {failures} 次后已停止。"
            f"最后一次失败原因：{error or '（没有更多说明）'}。"
        )

    # -- main entry -------------------------------------------------------

    async def run(
        self,
        user_message: str,
        *,
        initial_messages: list[ChatMessage] | None = None,
    ) -> TurnResult:
        """跑一轮。

        initial_messages 是统一消息组装（core/message_assembly）给出的初始消息：
        唯一一条 system 消息 + 承载用户原文与真实媒体内容块的 user 消息。
        旧调用（只给 user_message）行为不变。
        """
        # R9（契约 §2.4）：每轮用户指令建立独立的 InstructionContext，指令结束即
        # 关闭全部 grant。真实 turn 由 AppContext 先建立（带 topic），这里只是
        # 独立使用 AgentLoop 时的兜底；后台通知轮（approval_origin=background）
        # 不是用户指令，不产生授权。
        instruction = None
        instruction_token = None
        # 本轮命令的临时目录（services/turn_scratch.py）：同一轮内共享，本轮结束删除。
        # 删除前由主循环把未保存的文件清单交给模型（_scratch_notice），给它一次保存机会。
        from agent.services import turn_scratch

        scratch, scratch_token = turn_scratch.begin()
        result = None
        try:
            from agent.security.context import approval_origin, current_instruction
            from agent.security.instructions import InstructionRegistry

            if (
                current_instruction.get() is None
                and str(user_message or "").strip()
                and str(approval_origin.get() or "user") == "user"
            ):
                registry = getattr(self, "_instruction_registry", None)
                if registry is None:
                    registry = InstructionRegistry()
                    self._instruction_registry = registry
                instruction = registry.begin(
                    turn_id=str(self.turn_id or ""), text=str(user_message)
                )
                instruction_token = current_instruction.set(instruction)
            try:
                result = await self._run(user_message, initial_messages=initial_messages)
            except BaseException as exc:
                # Phase 3C（契约 §2 / §3）：模型 / 工具异常中断本轮时，此前已经正式
                # 交付给用户的正文段绝不丢失：如实标 failed，强制暂存，并把 answers
                # 交回上层（落库 / TURN_END 校准）。CancelledError 继续原样传播。
                if not isinstance(exc, asyncio.CancelledError) and self._has_delivered_segments():
                    await self._finalize_failed_delivery()
                    try:
                        # 随原异常带回「已交付正文段」的失败结果（异常类 / 原异常原样
                        # 上抛，旧失败分类与状态语义不变；orchestrator 读取并保存）。
                        setattr(exc, "_qio_delivered_result", self._failed_result(str(exc) or type(exc).__name__))
                    except Exception:  # noqa: BLE001 - 异常对象可能不可写属性；暂存仍可恢复
                        logger.warning("cannot attach delivered failure facts", exc_info=True)
                raise
        finally:
            # Phase 3C（R1）：轮次结束（正常 / 异常 / 取消）不得遗留周期暂存任务。
            self._cancel_stage_timer()
            self._stage_dirty = False
            if instruction is not None and instruction_token is not None:
                try:
                    current_instruction.reset(instruction_token)
                finally:
                    self._instruction_registry.end(instruction)
            # 媒体材料只属于**这一轮**：设备复用同一个 loop 跑下一轮时，上一轮的
            # 附件依据不许继续跟着（否则下一轮会带着用户已经换掉的材料回答）。
            self.media_parts = []
            unsaved = []
            try:
                unsaved = scratch.unsaved()
            except Exception:  # noqa: BLE001 - 清单读不到不影响清理
                unsaved = []
            try:
                turn_scratch.end(scratch, scratch_token)
            except Exception:  # noqa: BLE001 - 清理失败不改变这一轮的结果
                logging.getLogger(__name__).warning("turn scratch cleanup failed", exc_info=True)
            self.dispose()
            if unsaved:
                names = "、".join(str(item.get("path") or "") for item in unsaved[:10])
                more = f" 等 {len(unsaved)} 个文件" if len(unsaved) > 10 else ""
                message = (
                    f"本轮临时目录里的 {len(unsaved)} 个文件没有保存，已按约定删除："
                    f"{names}{more}"
                )
                self._warn(message)
                if result is not None:
                    result.warnings.append(message)
        return result

    async def _run(
        self,
        user_message: str,
        *,
        initial_messages: list[ChatMessage] | None = None,
    ) -> TurnResult:
        # 初始消息由统一消息组装给出时（system + 当前用户原文 + 媒体），直接用；
        # 旧调用只给 user_message 时，仍按原行为把本轮媒体材料挂在首条 user 消息上
        # （后续每一次模型调用都基于同一个 messages 列表累积，依据不会在第二步丢掉）。
        if initial_messages is not None:
            messages: list[ChatMessage] = list(initial_messages)
        else:
            images = [part for part in self.media_parts if isinstance(part, ImagePart)]
            audios = [part for part in self.media_parts if isinstance(part, AudioPart)]
            videos = [part for part in self.media_parts if isinstance(part, VideoPart)]
            messages = [
                ChatMessage(
                    role="user",
                    content=user_message,
                    images=images or None,
                    audios=audios or None,
                    videos=videos or None,
                )
            ]
        self._warnings = []
        self._stream_degraded_warned = False
        self._termination_warned = False
        # 阶段门（P1-02）：每轮从「没有话题阶段」开始（同一个 loop 复用跑下一轮时，
        # 上一轮的 ANSWERABLE / 恢复记录绝不能带过来）。
        self.topic_phase = None
        self._topic_operation_id = None
        self._topic_approval_id = None
        self._topic_target_topic_id = None
        self._topic_recovery = None
        self._topic_stages = None
        self._topic_keep_decision_open = False
        self._gate_active = False
        self._topic_publication_blocked = ""
        self._topic_fatal_failure = False
        self._causal_update_warned = False
        self._call_gate_text = ""
        self._pending_gated_interim = None
        # 统一提问 / 规划交付：每轮从「没有暂停、没有丢弃」开始（同一个 loop 复用时
        # 上一轮的暂停状态绝不能带进下一轮）。
        self._paused_for_questions = False
        self._question_group_id = ""
        self._delivery_suppressed = False
        self._delivery_deferred = False
        self._delivery_deferred_gated = False
        self._delivery_deferred_topic_calls = False
        self._last_answer_delta_id = None
        # Phase 3C：每轮从干净的分段状态 / 初始逻辑回答身份开始（同一个 loop 复用时
        # 上一轮已交付的段与续作代次绝不能带过来）。
        self.answer_id = self._initial_answer_id
        self._delivery_epoch = self._initial_delivery_epoch
        self._segments = []
        self._archived_answers = []
        self._last_stage_sig = ""
        self._last_stage_at = 0.0
        self._cancel_stage_timer()
        self._stage_dirty = False
        self._pending_continuation = None
        self._continuation_started_topic = None
        self._original_request_text = str(user_message or "")
        self._segment_awaiting_tools = None
        self._call_may_publish_segment = False
        self._call_published_segment = False
        if initial_messages is not None:
            for _m in reversed(list(initial_messages)):
                if getattr(_m, "role", "") == "user":
                    self._original_request_text = str(getattr(_m, "content", "") or "")
                    break
        # 每轮一份：上一轮的拦截 / 待重建不能泄漏到下一轮。
        self._topic_blocked_calls = set()
        self._pending_topic_rebuilds = []
        self._released_segments = set()
        self._failure_answers = None
        self._failure_final_content = ""
        # 每轮一份新台账：上一轮的失败不能算到这一轮头上。
        self.turn_facts = TurnFacts()
        # 结束事实是**每轮**的量（同一个 loop 实例可以被复用）。
        self._stop_code = None
        self._stop_reason = None
        self._stop_by = None
        # 本轮临时目录里「已经提醒过模型」的文件：同一批文件只提醒一次。
        self._scratch_notified: set[str] = set()

        phase = LoopPhase.PLANNING
        tool_calls_made = 0
        final_content: str | None = None

        while True:
            # 取消检查点：下一次模型调用之前
            if self.is_cancelled():
                phase = LoopPhase.STOPPED
                break

            if self._halted:
                phase = LoopPhase.STOPPED
                self._warn("护栏终止：同一工具反复失败，已终止本轮")
                await self._emit(
                    EventType.WARNING,
                    {"code": "guard_halt", "message": "同一工具反复失败，已终止本轮", "recoverable": True},
                )
                break

            if self._no_progress:
                # 有证据的暂停：这几次调用拿到的东西完全一样，继续只会重复。
                reason = self._no_progress
                self._no_progress = None
                self._warn(f"本轮提前暂停：{reason}")
                await self._emit(
                    EventType.WARNING,
                    {
                        "code": "no_progress",
                        "message": reason,
                        "recoverable": True,
                    },
                )
                if self.approvals is None:
                    phase = LoopPhase.STOPPED
                    self._stop_note = (
                        f"本轮暂停：{reason}。"
                        "继续下去只会重复同样的事情，需要换一个做法或给一个新的方向。"
                    )
                    self._stop_code = "no_progress"
                    self._stop_reason = reason
                    self._stop_by = "system"
                    break
                # 有审批通道就交给用户决定（与预算 / 护栏走同一条「继续/停止」通道）。
                # 这段时间以前完全不可见：模型只跑了 1.7 秒、turn 却 51.5 秒，
                # 差的那 50 秒就可能是「等人点确认」。
                with self._phase("approval_wait", "no_progress"):
                    decision = await self.approvals.request(
                        "continue",
                        {
                            "reason": "no_progress",
                            "message": reason,
                            "used_iterations": self.budget.used_iterations,
                            "max_iterations": self.budget.max_iterations,
                            "used_tokens": self.budget.used_tokens,
                            "token_budget": self.budget.token_budget,
                        },
                    )
                await self._record_continue_choice(
                    decision,
                    approved=decision.decision == "approved",
                    what="无进展暂停",
                )
                if decision.decision == "approved":
                    # 用户让继续：重新开始计数，否则下一次同样的重复立刻又触发。
                    self.progress.reset()
                    self._warn(f"无进展暂停：用户选择继续（{reason}）")
                    continue
                phase = LoopPhase.STOPPED
                self._stop_note = (
                    f"本轮暂停：{reason}，按你的选择停下来了。"
                    "需要换一个做法或给一个新的方向再继续。"
                )
                self._stop_code = "no_progress"
                self._stop_reason = reason
                self._stop_by = "user"
                break

            if self.budget.exhausted and not self.force_continue:
                reason = (
                    f"迭代次数达到上限（{self.budget.used_iterations}/{self.budget.max_iterations}）"
                    if self.budget.used_iterations >= self.budget.max_iterations
                    else f"输出 token 预算耗尽（{self.budget.used_tokens}/{self.budget.token_budget}）"
                )
                if self.approvals is None:
                    # 无审批服务：旧的静默停止行为
                    phase = LoopPhase.STOPPED
                    self._stop_note = f"本轮没有产生回答：{reason}，已停止。"
                    self._stop_code = "budget"
                    self._stop_reason = reason
                    self._stop_by = "system"
                    self._warn(f"本轮提前结束：{reason}")
                    await self._emit(
                        EventType.WARNING,
                        {"code": "budget_exhausted", "message": reason, "recoverable": True},
                    )
                    break
                # 有审批服务：挂起等用户决定「继续/停止」
                # 「继续/停止」这条通道服务两种暂停（无进展 / 预算耗尽）。
                # 只给 used/max 时界面只能说「已达迭代上限」，而 token 预算耗尽会因此显示一句
                # 与事实不符的话 —— 用户拿它做决定。这里把**准确原因**一起交出去，
                # 界面不再替后端猜（对应 core/loop.py 上面 no_progress 分支的同一口径）。
                budget_kind = (
                    "iterations"
                    if self.budget.used_iterations >= self.budget.max_iterations
                    else "tokens"
                )
                with self._phase("approval_wait", "budget"):
                    decision = await self.approvals.request(
                        "continue",
                        {
                            "reason": "budget",
                            "budget_kind": budget_kind,
                            "message": reason,
                            "used_iterations": self.budget.used_iterations,
                            "max_iterations": self.budget.max_iterations,
                            "used_tokens": self.budget.used_tokens,
                            "token_budget": self.budget.token_budget,
                        },
                    )
                await self._record_continue_choice(
                    decision,
                    approved=decision.decision == "approved",
                    what="预算耗尽",
                )
                if decision.decision == "approved":
                    self.budget.raise_limits(
                        self.continue_batch_iterations, self.continue_batch_tokens
                    )
                    continue
                phase = LoopPhase.STOPPED
                self._stop_note = f"本轮没有产生回答：{reason}，按你的选择停下来了。"
                self._stop_code = "budget"
                self._stop_reason = reason
                self._stop_by = "user"
                self._warn("预算耗尽，用户选择停止")
                break

            if self._notices:
                messages.append(
                    ChatMessage(role="system", content="\n".join(self._notices))
                )
                self._notices.clear()

            # 阶段门（P1-02）：有话题申请桥时，本次调用前若本轮尚未 ANSWERABLE，
            # 先置 DECISION_OPEN；这次调用的正文整段缓冲，确认有没有话题工具调用
            # 之后再决定丢弃 / 一次性交付（绝不先发布、再改判）。
            self._gate_active = False
            if (
                self.topic_application is not None
                and self.topic_phase is not TopicPhase.RECOVERABLE_FAILURE
            ):
                if self.topic_phase is None:
                    # 有话题申请桥的轮：决策未定时不得发布正式正文（P1-02）。
                    self.set_topic_phase(TopicPhase.DECISION_OPEN)
                    await self.flush_topic_phase_events()
                    self._gate_active = True
                elif not publishes_formal_answer(self.topic_phase):
                    self._gate_active = True
            if self._delivery_plan:
                # 规划交付轮（契约 §7）：正文整段缓冲，等本批工具结果确定后再决定，
                # 绝不先流式发出去、再改判丢弃。
                self._gate_active = True
            # Phase 3C：本调用是否允许在阶段门内按「当前这一段」授权发布（仅普通聊天
            # 轮、仅本轮尚未固定归属的 DECISION_OPEN；规划交付 / 已固定 ANSWERABLE /
            # 失败阶段一律不授权；绝不修改 _gate_active 或把整轮设成 ANSWERABLE）。
            call_may_publish_segment = (
                self._gate_active
                and not self._delivery_plan
                and self.topic_application is not None
                and self.board_delivery == "chat"
                and self.topic_phase is TopicPhase.DECISION_OPEN
                and not self._pending_topic_rebuilds
            )
            self._call_may_publish_segment = call_may_publish_segment
            self._call_published_segment = False

            async def _authorize_segment_delivery() -> bool:
                """本段此刻能否交付（程序事实，不看措辞 / 时间）。"""
                if not self._call_may_publish_segment:
                    return False
                # R2：本调用已出现工具信号：任何真正的首次正式授权都不成立。
                # 已授权段内后续增量仍走本段既有授权，不撤回已交付正文。
                if self._call_tool_signal_seen or self._call_authorized_formal:
                    return False
                if self._paused_for_questions or self._delivery_suppressed or self._delivery_plan:
                    return False
                if not self.topic_id:
                    return False
                if self.is_cancelled():
                    return False
                # R5 后端侧同口径：只有当前仍为 DECISION_OPEN、本调用身份未变才允许；
                # awaiting_confirmation / executing / context_preparing / recoverable_failure
                # 或其它话题 / 代次的旧授权不能创建 / 延展新正文。
                if self.topic_phase is not TopicPhase.DECISION_OPEN:
                    return False
                if str(self._call_delta_id or "") not in self._released_segments:
                    allowed, _why = self._topic_answer_preconditions()
                    if not allowed:
                        return False
                # Phase 3C（逐段交付授权）：不改写整轮 topic_phase / ANSWERABLE ——
                # 决策仍开放（DECISION_OPEN），后续模型调用里的普通工具、话题申请照常
                # 走门与桥；只是「当前这一段」的正文获准作为正式正文交付。发布身份
                # 由 ASSISTANT 载荷的 delivery_authorized=true + 稳定段身份表达，
                # 前端只对这一段的累计快照/增量放行（不是整轮 ANSWERABLE）。
                self._call_authorized_formal = True
                self._call_published_segment = True
                self._release_segment(str(self._call_delta_id or ""))
                return True

            # 供 _await_stream 在阶段门内询问「本段此刻能否交付」（本调用内有效，下一次
            # 调用的闭包被新闭包替换；授权只作用于当前这一段）。
            self._authorize_segment_delivery: Any = _authorize_segment_delivery

            # ── 模型调用（带全套工具）：角色由**正文开头的声明**决定（第五轮契约 §1.1）
            # —— 带工具同样可以给出正式回答；不再「工作调用正文一律进过程区 + 结束
            # 无 tool_calls 就再发一次 tools=[] 重写一遍」（那会让同一段答案出现两份）。
            with self._phase("tool_routing"):
                work_tools = await self._routed_tools(messages)
            try:
                completion = await self._plan(
                    messages, tools=work_tools, hint=self._call_hint()
                )
            except Exception as exc:  # noqa: BLE001 - 回答失败单独恢复（P1-03）
                if self._topic_answer_failure_recoverable():
                    await self._record_topic_answer_failure(exc)
                    phase = LoopPhase.STOPPED
                    break
                raise
            if completion is None:
                if self._budget_exhausted_reason:
                    # 凭据累计用量上限耗尽：这是「按上限停下来」，不是「这一轮坏了」。
                    # 给一句简短真实原因，绝不静默换配置或绕过用户上限。
                    phase = LoopPhase.STOPPED
                    self._stop_note = (
                        f"本轮没有产生回答：{self._budget_exhausted_reason}，已停止。"
                    )
                    self._warn(f"用量上限耗尽：{self._budget_exhausted_reason}")
                    await self._emit(
                        EventType.WARNING,
                        {
                            "code": "usage_budget_exhausted",
                            "message": self._budget_exhausted_reason,
                            "recoverable": True,
                        },
                    )
                else:
                    # 这一轮在等待模型时被用户停掉：请求已经中断，没有结果可用。
                    phase = LoopPhase.STOPPED
                break
            self._account_usage(completion)
            self.budget.consume_iteration()

            # 取消检查点：模型调用之后（无法物理中断已发出的 HTTP 请求，
            # 但返回结果必须被丢弃，绝不重新激活本 turn）
            if self.is_cancelled():
                # 已经不打算执行工具：工作阶段的已确认文字立刻交出去（没有阶段可归），
                # 宁可把它放在「整轮」里，也不能丢掉用户已经看到的模型说明。
                await self._flush_active_stream(None)
                phase = LoopPhase.STOPPED
                break

            # 阶段门（P1-02）：这次调用开始前就确定要不要整段缓冲正文。
            gated_call = self._gate_active
            self._gate_active = False
            has_topic_calls = self._has_topic_tool_calls(completion)
            ask_calls = [
                call
                for call in (completion.tool_calls or [])
                if str(getattr(call, "name", "") or "") == ASK_USER_TOOL_NAME
            ]
            if ask_calls:
                # 统一提问（契约 §6）：这一批**只执行 ask_user**，同批其它调用不执行、
                # 也不给它们写 tool 消息。成功（ok + awaiting_input）→ 暂停本轮；
                # 失败 → 只回填真实失败，让模型重新规划（仍然不执行同批其它调用）。
                tool_calls_made += len(ask_calls)
                verdict = await self._run_ask_user_batch(messages, completion, ask_calls)
                if verdict == "paused":
                    phase = LoopPhase.DONE
                    final_content = ""
                    break
                phase = LoopPhase.OBSERVING
                continue
            if self._delivery_suppressed:
                # 本轮的正文已经因为成功提问 / 成功提案被丢弃：后续轮次的正文同样
                # 不发布、不交付（契约 §7「只呈现弹窗 / 只呈现意图卡」）。没有工具
                # 调用就到此收尾，绝不补一段低价值的聊天正文或兜底回答。
                self._drop_call_body()
                if not completion.tool_calls:
                    phase = LoopPhase.DONE
                    final_content = ""
                    break
            elif self._delivery_plan and completion.tool_calls:
                # 规划交付（契约 §7）：正文整段缓冲，等本批工具结果确定后再决定
                # 丢弃 / 按原有语义交付 —— 不存在「先发出去、再改判」的路径。
                self._delivery_deferred = True
                self._delivery_deferred_gated = gated_call
                self._delivery_deferred_topic_calls = has_topic_calls
            elif gated_call:
                # 决策未定：正文整段缓冲，响应结束后才按「有没有话题工具调用」
                # 决定丢弃 / 一次性交付 —— 不存在先发布再改判的路径。
                await self._settle_gated_call(completion, has_topic_calls=has_topic_calls)
                if self._topic_publication_blocked:
                    # F01：模型已经准备发布正式答案，但前提不满足（话题操作未完成 /
                    # 归属与上下文分步事实未齐）。零正式正文，按真实原因收口；
                    # 不执行本次响应里的工具（声明回答后的调用本来也不执行）。
                    await self._note_blocked_publication()
                    phase = LoopPhase.STOPPED
                    break
            elif has_topic_calls and publishes_formal_answer(self.topic_phase):
                # ANSWERABLE 之后本轮归属已固定：迟到的导航请求不执行、不改归属
                # （可观察警告），本轮按已有正文收尾。
                await self._settle_late_topic_calls(completion)
                answer_text = self._deliverable_answer_text()
                phase = LoopPhase.DONE
                if answer_text.strip():
                    final_content = answer_text
                    break
                if self.allow_no_answer:
                    final_content = ""
                    break
                final_content = await self._maybe_fallback(messages, completion)
                break
            else:
                # 真流式路径已经在收到增量时边收边发。这里只处理「这一次调用的正文
                # 还没有任何人负责发」的情况（text 兼容档 / 未实现的降级），一次性
                # 给出 {streaming: false} —— 不假装流式。
                if not self._stream_emitted:
                    await self._emit_one_shot_assistant(completion)
                if self._call_undeclared:
                    # 协议未遵守（模型没有声明回答角色）：未声明的正文按一次性回答
                    # 交付，如实记录这条降级路径，不冒充流式（契约 §1.2/§1.3）。
                    self._note_undeclared_answer()
                if self._call_buffer_outcome is not None:
                    # 交付不完整（硬上限截断 / 暂存创建·写入·读取故障）：如实报告
                    await self._note_incomplete_answer(self._call_buffer_outcome)

            answer_text = self._deliverable_answer_text()
            # Phase 3C：模型声明正式回答不再结束执行循环。先把已经真实发布的这一段
            # 收口成逻辑回答中的正文段（稳定身份 = 本调用的 delta_id），再按是否带
            # 授权工具决定：有工具 → 走原权限 / 审批 / 管线继续；无工具 → 本轮完成。
            await self._finalize_call_segment(completion)
            call_has_formal = self._call_segment_delivered(completion)
            declared_answer = (not has_topic_calls) and self._call_role == "answer"
            if declared_answer and completion.tool_calls:
                # 声明之后仍可调用实际提供的工具（工作仍在进行，声明不代表任务结束）。
                call_has_formal = call_has_formal or bool(answer_text.strip())

            if not completion.tool_calls:
                # 没有请求工具 → 本段正文（已交付段）就是最终答复；本轮结束。
                if call_has_formal or self._has_delivered_segments():
                    phase = LoopPhase.DONE
                    break
                # 整轮**完全没有回答内容** → 唯一允许的额外调用：兜底要一次最终回答。
                # 阶段三：互动轮允许不回复时跳过补救（已保存意图 / 已记录等待）。
                phase = LoopPhase.DONE
                if self.allow_no_answer:
                    final_content = ""
                    break
                final_content = await self._maybe_fallback(messages, completion)
                break

            # TOOL_EXEC + OBSERVING（执行走 registry 管线，事件由监听器转发；
            # 并发安全工具分组并行，其余串行，结果按原始顺序回填）
            phase = LoopPhase.TOOL_EXEC
            # Phase 3C：把刚交付的段标记为 sealed，并在工具执行前强制轻量暂存一次。
            await self._seal_for_tool_execution(messages, completion)
            messages.append(completion.message)
            # 取消检查点：不启动新的工具
            if self.is_cancelled():
                # 已经不打算执行工具：延后的过程区文字立刻交出去（没有阶段可归），
                # 宁可把它放在「整轮」里，也不能丢掉用户已经看到的模型说明。
                await self._flush_active_stream(None)
                phase = LoopPhase.STOPPED
                break
            results = await self._dispatch_tool_calls(completion.tool_calls)
            # 取消检查点：工具返回之后不再进入推理循环
            if self.is_cancelled():
                phase = LoopPhase.STOPPED
                break
            if self._delivery_plan and self._delivery_deferred:
                # 规划交付（契约 §7）：这批工具的真实结果已经确定，现在才决定正文去向。
                dropped = await self._release_deferred_delivery(completion, results)
                if self._topic_publication_blocked:
                    # 延后结算也可能发现发布前提不满足（话题操作未完成）：零正式正文。
                    await self._note_blocked_publication()
                    phase = LoopPhase.STOPPED
                    break
                if dropped:
                    # 本批成功提出了待确认意图：本轮到此收尾（只呈现意图卡）。
                    # 不再发起模型调用，避免同一提交再提第二批卡片或补一段正文。
                    phase = LoopPhase.DONE
                    final_content = ""
                    break
                # Phase 3C：规划交付轮即使正文被声明，也只在工具结果确定后按既有
                # 语义交付；不因模型声明「最终回答」而跳过继续执行循环的边界。
            # F06：归属失败已经收口（可恢复失败 + 恢复记录 + ERROR）：本轮到此
            # 为止，不再重建上下文、不再发起模型调用，也绝不发布正式答案。
            if self._topic_fatal_failure:
                phase = LoopPhase.STOPPED
                break
            for call in completion.tool_calls:
                tool_calls_made += 1
                result = results[call.id]
                blocked = str(call.id) in self._topic_blocked_calls
                if not result.ok and not blocked:
                    self._warn(f"tool {call.name} failed: {result.error}")
                # 台账记的是**权威事实**：这一次调用最终是成功还是失败，以及工具
                # 上报的「操作之后」的开发任务状态（见 core/turn_facts.py）。
                # 被话题申请拦下的调用没有执行，不能记成工具失败。
                if not blocked:
                    self._record_turn_facts(call, result)
                messages.append(
                    # 统一反馈：失败也要把类别/原因/是否可重试交给模型，
                    # 不能只回 content —— 失败且 content 为空时模型会收到空正文。
                    ChatMessage(
                        role="tool",
                        tool_call_id=call.id,
                        content=tool_feedback.message(
                            result, tool_name=call.name, call_id=call.id
                        ),
                    )
                )
            # 本轮临时目录里有未保存的命令产物：在下一次模型调用前把清单交给它，
            # 让它有机会用 save_turn_outputs 保存（不保存则本轮结束时直接删除）。
            scratch_notice = self._scratch_notice()
            if scratch_notice:
                messages.append(ChatMessage(role="system", content=scratch_notice))
            # Phase 3C：记录本段完成的工具调用（仅执行了、未被话题申请拦下的调用）。
            self._note_segment_tool_calls(completion, results)
            if self._has_delivered_segments():
                # 同轮继续时提醒模型：已交付正文仍然有效、不要重复；并强制暂存一次。
                note = self._continuation_note()
                if note and not any(
                    m.role == "system" and m.content == note for m in messages
                ):
                    messages.append(ChatMessage(role="system", content=note))
                await self._stage_answers(force=True)
            # 批准并真实换题之后：用目标话题的上下文重建 system（保留本轮的
            # 用户消息与媒体，不复制原话题历史），再继续循环生成正式回答。
            if self._pending_topic_rebuilds:
                context_ready = await self._apply_topic_rebuilds(messages)
                if not context_ready:
                    # 上下文准备失败：不发布正式回答，进入可恢复失败（P1-03）。
                    phase = LoopPhase.STOPPED
                    break
            elif (
                self.topic_application is not None
                and not self._topic_keep_decision_open
                and not publishes_formal_answer(self.topic_phase)
                and self.topic_phase is not TopicPhase.RECOVERABLE_FAILURE
                and any(
                    str(call.name) in TOPIC_TOOL_KINDS
                    and str(call.id) in self._topic_blocked_calls
                    for call in completion.tool_calls
                )
            ):
                # 申请被拒绝 / 失效（工具没有执行）：决策已经解决，本轮在原话题
                # 回答 —— 打开正式回答边界。工具真实失败不在这里收口：模型可以
                # 在同一决策阶段内合法重试（查重冲突二次审批，P1-05）。
                self.set_topic_phase(TopicPhase.ANSWERABLE)
            await self.flush_topic_phase_events()
            phase = LoopPhase.OBSERVING

        cancelled = self.is_cancelled()
        if self._request_aborted:
            # 请求被用户中断：这一轮的语义就是「被取消」，不能落成「模型没说话」。
            cancelled = True
        if cancelled:
            phase = LoopPhase.STOPPED
        # 结束事实（plan §1.2）：取消是本轮已知的系统事实；其它情况用循环记下的
        # 停止原因（护栏 / 预算 / 无进展）。正常跑完就是 "none"。
        if cancelled:
            stop_code, stop_reason, stop_by = "user_stopped", None, "user"
        else:
            stop_code = self._stop_code or "none"
            stop_reason = self._stop_reason
            stop_by = self._stop_by
        # ---- Phase 3C（契约 §2/§3）：分段正文收口（已交付段永不撤回 / 不重排）----
        delivered = self._has_delivered_segments()
        paused = bool(self._paused_for_questions)
        suppressed = bool(self._delivery_suppressed)
        terminal_segment_status = STATUS_COMPLETE
        if cancelled:
            terminal_segment_status = STATUS_STOPPED
        elif paused:
            terminal_segment_status = STATUS_SEALED
        elif self._stop_code not in (None, "none"):
            terminal_segment_status = STATUS_STOPPED
        final_delivery_status = "complete"
        if cancelled:
            final_delivery_status = "stopped"
        elif paused:
            final_delivery_status = "paused"
        elif self._stop_code not in (None, "none"):
            final_delivery_status = "stopped"
        for seg in self._segments:
            if suppressed or not seg.content.strip():
                continue
            if seg.status in (STATUS_STREAMING, STATUS_SEALED):
                seg.status = terminal_segment_status
        answers_snapshot = self.delivered_answers() if (delivered and not suppressed) else []
        flattened_segments: list[dict] = []
        for ans in answers_snapshot:
            for item in ans.get("segments") or []:
                if isinstance(item, dict) and str(item.get("content") or "").strip():
                    flattened_segments.append(dict(item))
        if answers_snapshot:
            final_answer_id = str(flattened_segments[-1].get("segment_id") or "") or None
            last_answer_text = str(answers_snapshot[-1].get("content") or "")
        else:
            final_answer_id = self._last_answer_delta_id
            last_answer_text = ""
        # 最终强制暂存 + 统一收口（暂停已交付正文保留：orchestrator 仍按 answers 落库）。
        # 暂停轮 / 只出卡片轮没有已交付正文时绝不补「本轮没有产生回答」。
        if delivered and not suppressed:
            try:
                self._cancel_stage_timer()
                await self._stage_answers(force=True)
            except Exception:  # noqa: BLE001 - 暂存失败绝不改变本轮结果
                logger.warning("final answer staging failed", exc_info=True)
            if paused or cancelled or final_delivery_status != "complete":
                pass
        # 统一提问暂停 / 规划交付限制（契约 §6 / §7）：没有已交付正文时本轮没有正式回答。
        # 已有交付段（如正文 A 之后发起提问 / 用户停止）保留并如实落库，不补任何文字。
        if (paused or suppressed) and not answers_snapshot:
            final_content = ""
        formal_answer = bool(answers_snapshot) or (
            publishes_formal_answer(self.topic_phase)
            and not self._paused_for_questions
            and not self._delivery_suppressed
        )
        if answers_snapshot:
            final_content = last_answer_text
        if (
            not cancelled
            and not answers_snapshot
            and formal_answer
            and not (final_content or "").strip()
            and not self.allow_no_answer
        ):
            # 静默失败收口：护栏终止 / 预算停止 / 模型什么都没说，都必须留下人话。
            # 注意：可恢复失败 / 决策未定时 formal_answer 为 False，这里绝不补一句
            # 「本轮没有产生回答」当成正式回答（P1-02 / P1-03）。
            # 取消是用户自己的动作，界面已有「已停止」状态行，这里不补文本。
            # 停止说明可能引用工具 / 厂商回显，过一遍脱敏（契约 C3：错误与最终输出）。
            final_content = _redact_published(
                self._stop_note, holdback=False
            ) or "本轮没有产生回答，也没有给出原因。"
        final_annotation: str | None = None
        if not cancelled and not paused and not suppressed:
            # 后端事实校正（审计 F11）：系统核对注释走独立字段，绝不拼进 final_content。
            # final_content 保持纯正文；前端按 annotation 渲染「系统核对」那一行，
            # 不会因为「全文不等」再补一条包含完整正文的重复回答。
            final_annotation = self.turn_facts.annotation()
        usage = {
            "iterations": self.budget.used_iterations,
            # 向后兼容字段：`tokens` 一直是「输出 token」（而不是总量）
            "tokens": self.budget.used_tokens,
            "tool_calls": tool_calls_made,
            "input_tokens": self._usage_input,
            "output_tokens": self._usage_output,
            "total_tokens": self._usage_total,
        }
        # 归因计数随 USAGE 一起给：展示统计「漏没漏记、重没重记」看得到。
        accounting = self._accounting_snapshot()
        if accounting is not None:
            usage["accounting"] = accounting
        await self._emit(EventType.USAGE, usage)
        # 迟到的系统通知：这一轮已经不会再 planning 了，留在手上的必须交还给上层
        # （否则「子任务完成了」这句话会被静默丢掉，用户永远等不到结果）。
        unread_notices = list(self._notices)
        self._notices.clear()
        # 阶段事件必须真的发出去（sync 回调只调度了发布任务）。
        await self.flush_topic_phase_events()
        return TurnResult(
            final_content=final_content,
            phase=phase,
            iterations_used=self.budget.used_iterations,
            tokens_used=self.budget.used_tokens,
            tool_calls_made=tool_calls_made,
            warnings=list(self._warnings),
            cancelled=cancelled,
            unread_notices=unread_notices,
            verification=self.turn_facts.declaration,
            stop_reason_code=stop_code,
            stop_reason=stop_reason,
            stopped_by=stop_by,
            final_annotation=final_annotation,
            final_answer_id=final_answer_id,
            formal_answer=formal_answer,
            paused_for_questions=self._paused_for_questions,
            question_group_id=self._question_group_id,
            delivery_body_suppressed=self._delivery_suppressed,
            segments=flattened_segments,
            answers=answers_snapshot,
            final_delivery_status=final_delivery_status,
        )

    # -- steps ------------------------------------------------------------

    async def _routed_tools(self, messages: list[ChatMessage]) -> list[ToolSpec]:
        """按当前查询上下文路由工具集（原 _plan 的前半段，行为不变）。"""
        tools = self.registry.specs()
        if self.tool_selector is None:
            return tools
        # route tools by the current query context (last user + tool message)
        query_parts: list[str] = []
        for m in reversed(messages):
            if m.role == "user" and m.content:
                query_parts.append(m.content)
                break
        for m in reversed(messages):
            if m.role == "tool" and m.content:
                query_parts.append(m.content[:200])
                break
        query = "\n".join(reversed(query_parts))[:500]
        try:
            picked = self.tool_selector(query)
            if inspect.isawaitable(picked):
                picked = await picked
            return picked
        except Exception:  # noqa: BLE001 - routing must never break planning
            logger.warning("tool routing failed; falling back to full set", exc_info=True)
            return tools

    # -- 流式（plan §2.1）--------------------------------------------------

    def _current_stage_id(self) -> str | None:
        """当前阶段 id（服务层注入）；拿不到就 None，绝不猜一个。"""
        provider = self.stage_id_provider
        if provider is None:
            return None
        try:
            return provider()
        except Exception:  # noqa: BLE001 - 阶段标识失败不能影响工具执行
            return None

    # -- Phase 3C：分段正文身份 / 交付 / 暂存 -------------------------------

    def _is_interim_delta(self, payload: dict) -> bool:
        return payload.get("interim") is True

    def _segment_by_id(self, delta_id: str) -> AnswerSegment | None:
        if not delta_id:
            return None
        for seg in self._segments:
            if seg.delta_id == delta_id or seg.segment_id == delta_id:
                return seg
        for ans in self._archived_answers:
            for item in ans.get("segments") or []:
                if str(item.get("segment_id") or item.get("delta_id") or "") == delta_id:
                    return AnswerSegment.from_dict(item)
        return None

    def _register_segment(
        self,
        delta_id: str,
        content: str,
        *,
        streaming: bool = False,
    ) -> AnswerSegment | None:
        """登记一个正式正文段（身份 = 本调用的稳定 delta_id；绝不按文本猜）。"""
        if not delta_id:
            return None
        existing = None
        for seg in self._segments:
            if seg.delta_id == delta_id:
                existing = seg
                break
        if existing is not None:
            return existing
        seg = AnswerSegment(
            segment_id=delta_id,
            answer_id=self.answer_id,
            sequence=len(self._segments) + 1,
            topic_id=self.topic_id,
            delta_id=delta_id,
            content=content,
            status=STATUS_STREAMING if streaming else STATUS_SEALED,
            delivery_epoch=self._delivery_epoch,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self._segments.append(seg)
        return seg

    def _has_delivered_segments(self) -> bool:
        return any(seg.content.strip() for seg in self._segments)

    def has_live_delivery(self) -> bool:
        """当前逻辑回答是否已有正式交付的正文段（供话题桥 / orchestrator 只读判断）。"""
        return self._has_delivered_segments()

    def _active_answer_dict(self, status: str | None = None) -> dict:
        return logical_answer(
            answer_id=self.answer_id,
            topic_id=self.topic_id,
            delivery_epoch=self._delivery_epoch,
            segments=list(self._segments),
            status=status or self._active_answer_status(),
        )

    def _active_answer_status(self) -> str:
        if not self._segments:
            return STATUS_STREAMING
        if any(seg.status == STATUS_STREAMING for seg in self._segments):
            return STATUS_STREAMING
        if self._paused_for_questions:
            return STATUS_SEALED
        return self._segments[-1].status

    def delivered_answers(self) -> list[dict]:
        """本逻辑回答的归档答案 + 当前活跃答案（按创建顺序；不含未交付的草稿）。"""
        out: list[dict] = []
        for ans in self._archived_answers:
            out.append({**ans, "segments": [dict(s) for s in ans.get("segments") or []],
                        "content": str(ans.get("content") or "")})
        if self._segments:
            out.append(self._active_answer_dict())
        return out

    def _archive_active(self, status: str) -> None:
        if not self._segments:
            return
        self._archived_answers.append(
            self._active_answer_dict(status=status)
        )
        self._segments = []

    def _call_segment_delivered(self, completion: Completion | None) -> bool:
        delta = str(self._call_delta_id or "")
        for seg in self._segments:
            if seg.delta_id == delta and seg.content.strip():
                return True
        return False

    async def _finalize_call_segment(self, completion: Completion | None) -> None:
        """把本次模型调用的正式正文收口为本逻辑回答中的一个正文段。

        只在真实已经交付（声明 / 已授权 / 未声明降级一次性交付）时登记；声明被
        阶段门挡住（gate_held）或话题工具调用丢弃的正文绝不成为正式段。
        """
        delta = str(self._call_delta_id or "")
        if not delta:
            return
        # R2：工具信号后的未交付调用不能凭完整 completion 的角色重新登记正式段。
        if (
            self._call_tool_signal_seen
            and not self._delivery_plan
            and self._call_role == "answer"
            and not self._call_segment_delivered(completion)
        ):
            return
        if self._call_role != "answer" and not self._call_segment_delivered(completion):
            return
        text = self._call_answer_text or ""
        redacted = _redact_published(text, holdback=False) if text else ""
        seg = None
        for item in self._segments:
            if item.delta_id == delta:
                seg = item
                break
        if seg is None:
            if not redacted.strip():
                return
            seg = self._register_segment(delta, redacted, streaming=False)
        else:
            if redacted.strip():
                seg.content = redacted
            if seg.status == STATUS_STREAMING:
                seg.status = STATUS_SEALED
        if seg is not None and seg.content.strip() and completion is not None:
            if seg.status == STATUS_STREAMING:
                seg.status = STATUS_SEALED
            # R1：收口时的正文 / 状态变化同样进入 dirty；普通暂存沿用节流，未到点
            # 由唯一延迟任务补齐，强制暂存（工具前 / 终态）不受它限制。
            self._mark_answer_dirty()
            await self._stage_answers(force=False)

    async def _seal_for_tool_execution(self, messages: list[ChatMessage], completion: Completion) -> None:
        """即将执行工具：封存当前已交付正文（身份 / 正文不再变）+ 强制轻量暂存。"""
        delta = str(self._call_delta_id or "")
        seg = next((s for s in self._segments if s.delta_id == delta), None)
        if seg is None or not seg.content.strip():
            return
        seg.status = STATUS_SEALED
        self._cancel_stage_timer()
        await self._stage_answers(force=True)

    def _note_segment_tool_calls(self, completion: Completion, results: dict) -> None:
        """工具真实执行结果回来之后：把已执行（未被话题申请拦下）的 call_id 记到段上。"""
        delta = str(self._call_delta_id or "")
        seg = next((s for s in self._segments if s.delta_id == delta), None)
        archived = None
        if seg is None:
            for ans in self._archived_answers:
                for item in ans.get("segments") or []:
                    if str(item.get("delta_id") or item.get("segment_id") or "") == delta:
                        archived = item
                        break
                if archived is not None:
                    break
        if seg is None and archived is None:
            return
        executed = []
        for call in completion.tool_calls or []:
            cid = str(getattr(call, "id", "") or "")
            if not cid:
                continue
            if results.get(call.id) is None:
                continue
            if cid in self._topic_blocked_calls:
                continue
            executed.append(cid)
        if seg is not None:
            seg.tool_call_ids = list(dict.fromkeys(executed))
        elif archived is not None:
            archived["tool_call_ids"] = list(dict.fromkeys(executed))
            archived["status"] = STATUS_COMPLETE if archived.get("status") == STATUS_SEALED else archived.get("status")

    def _continuation_note(self) -> str | None:
        try:
            from agent import prompts as _prompts

            getter = getattr(_prompts, "segmented_continuation_note", None)
            if callable(getter):
                return str(getter() or "").strip() or None
        except Exception:  # noqa: BLE001 - 固定提示取不到不影响回答
            logger.warning("segmented continuation note unavailable", exc_info=True)
        return None

    def _continuation_resume_note(self) -> str | None:
        try:
            from agent import prompts as _prompts

            getter = getattr(_prompts, "segmented_continuation_resume_note", None)
            if callable(getter):
                return str(getter() or "").strip() or None
        except Exception:  # noqa: BLE001
            logger.warning("segmented continuation resume note unavailable", exc_info=True)
        return None

    def _cancel_stage_timer(self) -> None:
        """取消尚未触发的周期暂存任务（至多一个；当前任务自己触发时不取消自己）。"""
        task = getattr(self, "_stage_task", None)
        self._stage_task = None
        if task is None or task.done():
            return
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if task is not current:
            task.cancel()

    def _mark_answer_dirty(self) -> None:
        """正式正文有新的已交付内容：只记 dirty + 调度至多一个延迟任务（不做序列化）。"""
        self._stage_dirty = True
        self._stage_revision += 1
        self._schedule_stage_timer()

    def _schedule_stage_timer(self) -> None:
        """按 1.2s 节流安排下一次暂存；已有在途任务就复用（不会每 token 建任务）。"""
        if self.answer_store is None or not self._stage_dirty:
            return
        if self.is_cancelled():
            return
        existing = self._stage_task
        if existing is not None and not existing.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        elapsed = (
            self._stage_clock() - self._last_stage_at
            if self._last_stage_at
            else self._stage_interval
        )
        delay = max(0.0, min(self._stage_interval, self._stage_interval - elapsed))
        task = loop.create_task(self._run_stage_tick(delay))
        self._stage_task = task
        task.add_done_callback(self._stage_task_done)

    def _stage_task_done(self, task: asyncio.Task) -> None:
        if self._stage_task is task:
            self._stage_task = None
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:  # 暂存任务失败只记日志，绝不影响轮次 / 工具
            logger.warning("periodic answer staging task failed", exc_info=exc)

    async def _run_stage_tick(self, delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            while self._stage_dirty and not self.is_cancelled():
                await self._stage_answers(force=False)
                if not self._stage_dirty or self.is_cancelled():
                    return
                # 失败 / 并发有新内容：下个节流窗口再试（失败不重试工具或模型）
                wait = self._stage_interval
                if self._last_stage_at:
                    remaining = self._stage_interval - (
                        self._stage_clock() - self._last_stage_at
                    )
                    if remaining > 0:
                        wait = remaining
                if wait > 0:
                    await asyncio.sleep(wait)
        except asyncio.CancelledError:
            raise

    async def _stage_answers(self, *, force: bool = False) -> bool:
        """轻量暂存已交付段落：内容变化才写，非强制调用至少间隔 1.2s；失败绝不上抛。

        串行（_stage_lock）：延迟任务与强制暂存不会并发覆盖；force 绕过节流且取消
        在途延迟任务。失败保留 dirty + 失败计数，后续节流窗口 / 强制暂存可再试。"""
        store = self.answer_store
        if store is None:
            self._stage_dirty = False
            return True
        async with self._stage_lock:
            # 空交付先清 dirty（与 delivered_answers() 为空同义），再检查节流：
            # 窗口内不构造完整答案快照、不查询/序列化，保留 dirty 交给唯一延迟任务。
            if not self._segments and not self._archived_answers:
                self._stage_dirty = False
                return True
            now = self._stage_clock()
            if not force and self._last_stage_at and (now - self._last_stage_at) < self._stage_interval:
                # 先检查节流再序列化 / 查询 / 写库：窗口内不触碰 store，也不为每个
                # token 序列化完整回答；保留 dirty，由唯一延迟任务在到点时补存。
                self._stage_dirty = True
                if self._stage_task is None or self._stage_task.done():
                    self._schedule_stage_timer()
                return True
            answers = self.delivered_answers()
            import json as _json

            status = self._active_answer_status()
            if not self._segments and self._archived_answers:
                status = str(self._archived_answers[-1].get("status") or STATUS_COMPLETE)
            # R3 衔接：paused 是业务交付事实（停顿等待用户）；段的生命周期仍是
            # sealed，store 会分别保留两者。被取消时 stopped 优先，不标 paused。
            if self._paused_for_questions and not self.is_cancelled():
                status = "paused"
            revision = self._stage_revision
            sig = _json.dumps([answers, status], ensure_ascii=False, sort_keys=True)
            if not force and sig == self._last_stage_sig:
                if revision == self._stage_revision:
                    self._stage_dirty = False
                return True
            try:
                call = store.stage
                try:
                    result = call(
                        turn_id=str(self.turn_id or ""),
                        user_message_id=self.user_message_id,
                        answers=answers,
                        status=status,
                        force=force,
                    )
                except TypeError:
                    result = call(
                        turn_id=str(self.turn_id or ""),
                        user_message_id=self.user_message_id,
                        answers=answers,
                        status=status,
                    )
                if hasattr(result, "__await__"):
                    result = await result
                ok = bool(result)
            except Exception as exc:  # noqa: BLE001 - 暂存失败不能让轮次崩 / 不能重放工具
                self._stage_failures += 1
                self._stage_dirty = True
                self._last_stage_error = sanitize_error_text(f"{type(exc).__name__}: {exc}")[:400]
                logger.warning("answer segment staging failed (turn=%s): %s", self.turn_id, self._last_stage_error, exc_info=True)
                return False
            if not ok:
                self._stage_failures += 1
                self._stage_dirty = True
                self._last_stage_error = str(getattr(store, "last_error", "") or "stage returned False")[:400]
                logger.warning("answer segment staging returned False (turn=%s): %s", self.turn_id, self._last_stage_error)
                return False
            self._last_stage_sig = sig
            self._last_stage_at = self._stage_clock()
            self._last_stage_error = None
            if revision == self._stage_revision:
                self._stage_dirty = False
                task = self._stage_task
                if task is not None and not task.done() and task is not asyncio.current_task():
                    self._stage_task = None
                    task.cancel()
            else:
                self._stage_dirty = True
                self._schedule_stage_timer()
            return True

    def begin_topic_continuation(
        self, topic_id: str, *, answer_id: str | None = None, epoch: int | None = None
    ) -> str:
        """经用户确认的换题续作：归档旧逻辑回答（保留旧话题身份），开始新代次。

        - 旧回答的 answer_id / topic_id / delivery_epoch 永久保留（不再追加）；
        - 新回答身份稳定：ans_<short>_e<epoch>，默认 epoch = 旧 epoch + 1；
        - 幂等：同一目标话题重复调用不再递增代次。
        """
        target = str(topic_id or "").strip()
        existing = self._pending_continuation
        if existing is not None and str(existing.get("target_topic") or "") == target:
            return self.answer_id
        self._archive_active(STATUS_COMPLETE)
        self._cancel_stage_timer()
        new_epoch = int(epoch or (self._delivery_epoch + 1))
        new_answer = str(answer_id or continuation_answer_id(short_turn_id(self.turn_id), new_epoch))
        self._delivery_epoch = new_epoch
        self.answer_id = new_answer
        self.topic_id = target or self.topic_id
        self._segments = []
        self._pending_continuation = {"target_topic": target, "answer_id": new_answer, "delivery_epoch": new_epoch}
        self._continuation_started_topic = target
        return self.answer_id

    async def _finalize_aborted(self, status: str) -> None:
        """中断 / 失败：已交付段保留并如实标未完成；强制暂存后绝不再撤回正文。"""
        for seg in self._segments:
            if seg.status in (STATUS_STREAMING, STATUS_SEALED):
                seg.status = status
        self._cancel_stage_timer()
        await self._stage_answers(force=True)
        if self._paused_for_questions or self._delivery_suppressed:
            pass

    async def _finalize_failed_delivery(self) -> None:
        """异常中断：已交付段标 failed，halt 状态记录，强制暂存（不撤回、不重写）。"""
        for seg in self._segments:
            if seg.status in (STATUS_STREAMING, STATUS_SEALED):
                seg.status = STATUS_FAILED
        if not self._stop_code:
            self._stop_code = "interrupted"
            self._stop_reason = "本轮执行中断，已交付的正文保留为未完成状态。"
            self._stop_by = "system"
        try:
            self._cancel_stage_timer()
            await self._stage_answers(force=True)
        except Exception:  # noqa: BLE001 - 暂存失败不改变失败事实
            logger.warning("failed-delivery staging failed", exc_info=True)
        answers = self.delivered_answers() if not self._delivery_suppressed else []
        self._failure_answers = answers
        self._failure_final_content = str(answers[-1].get("content") or "") if answers else ""

    def _failed_result(self, reason: str) -> TurnResult:
        answers = list(self._failure_answers or [])
        segs = [dict(s) for a in answers for s in (a.get("segments") or [])]
        return TurnResult(
            final_content=self._failure_final_content or None,
            phase=LoopPhase.STOPPED,
            iterations_used=self.budget.used_iterations,
            tokens_used=self.budget.used_tokens,
            tool_calls_made=0,
            warnings=list(self._warnings),
            verification=self.turn_facts.declaration,
            stop_reason_code=self._stop_code or "interrupted",
            stop_reason=self._stop_reason or reason,
            stopped_by=self._stop_by or "system",
            final_answer_id=(str(segs[-1].get("segment_id") or "") or None) if segs else None,
            formal_answer=bool(answers),
            paused_for_questions=self._paused_for_questions,
            question_group_id=self._question_group_id,
            delivery_body_suppressed=self._delivery_suppressed,
            segments=segs,
            answers=answers,
            final_delivery_status="failed",
        )

    async def _emit_assistant(self, payload: dict) -> None:
        # 回答身份（契约 K2）：只有「非 interim 且确实有正文」的发布才算正式回答段。
        # Phase 3C（契约 §4）：每个 ASSISTANT 载荷都补齐身份字段；interim（过程区）
        # 不属于正式正文段：answer_id/topic 仍带上下文，但 segment_id 为空、段序号 0。
        payload = dict(payload)
        interim = payload.get("interim") is True
        delta_id = str(payload.get("delta_id") or "")
        stored = self._segment_by_id(delta_id) if not interim else None
        identity = answer_identity_fields(
            turn_id=self.turn_id,
            delta_id=delta_id,
            answer_id=(stored.answer_id if stored is not None else (None if interim else self.answer_id)),
            topic_id=(stored.topic_id if stored is not None else (None if interim else self.topic_id)),
            delivery_epoch=(stored.delivery_epoch if stored is not None else self._delivery_epoch),
            segment_id=None if interim else (stored.segment_id if stored is not None else (delta_id or None)),
            sequence=(stored.sequence if stored is not None else (0 if interim else len(self._segments) + 1)),
        )
        identity["mode"] = "snapshot"
        identity["append"] = ""
        for _k, _v in identity.items():
            payload.setdefault(_k, _v)
        released = bool(
            not interim and delta_id and delta_id in getattr(self, "_released_segments", set())
        )
        if released:
            # 本段已获逐段交付授权（DECISION_OPEN 下仍允许这一段正式正文）：
            # 前端按这个服务端事实放行该段，不是整轮 ANSWERABLE。
            payload["delivery_authorized"] = True
        else:
            payload.pop("delivery_authorized", None)
        formal_content_changed = False
        formal_content = str(payload.get("content") or "")
        if payload.get("interim") is False and formal_content.strip():
            if isinstance(payload.get("delta_id"), str) and payload.get("delta_id"):
                self._last_answer_delta_id = payload["delta_id"]
            previous_content = stored.content if stored is not None else ""
            if stored is not None and stored.status == STATUS_STREAMING:
                stored.content = formal_content
            elif stored is None and not self._is_interim_delta(payload):
                # 第一次对正式段发布（可能只是收尾快照 / 一次性交付）：登记成一个正式段。
                stored = self._register_segment(str(payload.get("delta_id") or ""), formal_content, streaming=bool(payload.get("streaming")))
            formal_content_changed = stored is not None and formal_content != previous_content
        await self._emit(EventType.ASSISTANT, payload)
        # R1：只有已经通过正常路径正式发布（interim=false，已登记 / 更新到正式段）
        # 且内容真的变化时，才进入轻量周期暂存。interim / 工具参数 / 未授权缓冲从不
        # 到这里登记正式段，也不产生 dirty；每个 token 不序列化、不查询、不写库。
        if formal_content_changed and payload.get("interim") is False:
            self._mark_answer_dirty()
            await self._stage_answers(force=False)

    def _absorb_stream_role(self, stream: _AssistantStream) -> None:
        """把这条流的内容角色与交付正文收进本次调用的状态（_run 据此收口）。"""
        self._call_role = stream.role
        self._call_answer_text = stream.answer_text
        self._call_undeclared = stream.undeclared_answer_used
        self._call_buffer_outcome = stream.buffer_outcome
        # 阶段门缓冲的正文（gate 模式下，流式内容一个字都没有发布）。
        self._call_gate_text = stream.gate_text
        # R2：真实出现过的工具信号 / 实际授权（只属当前 stream，不能从完整文本反推）。
        self._call_tool_signal_seen = bool(
            getattr(stream, "_tool_signal_seen", False)
        )
        if getattr(stream, "_delivery_authorized", False):
            self._call_authorized_formal = True

    async def _note_model_termination(self, completion: Completion) -> None:
        """把这次模型调用的结束事实记成本轮的停止原因（冻结契约 C2）。

        * stream_incomplete（adapter 按协议判定：无 finish_reason / 无 message_stop）
          → incomplete_stream；
        * finish_reason = length / max_tokens → length_limit；
        * content_filter / refusal → content_filter；
        * 其余（stop / tool_calls / end_turn / tool_use / 旧路径的 None）不设停止原因；
          一次后续的正常结束会把**先前**的临时结束码清掉（兜底回答成功 = 已恢复）。
        """
        reason = (completion.finish_reason or "").strip().lower()
        if getattr(completion, "stream_incomplete", False):
            code = "incomplete_stream"
            text = "模型流在给出结束标记之前就结束了，回答可能不完整。"
        elif reason in ("length", "max_tokens"):
            code = "length_limit"
            text = "模型因长度上限提前结束，回答可能被截断。"
        elif reason in ("content_filter", "refusal"):
            code = "content_filter"
            text = "模型因内容策略中断了这次生成。"
        else:
            if self._stop_code in _TERMINATION_CODES:
                self._stop_code = None
                self._stop_reason = None
                self._stop_by = None
            return
        self._stop_code = code
        self._stop_reason = text
        self._stop_by = "system"
        if self._termination_warned:
            return
        self._termination_warned = True
        self._warn(text)
        await self._emit(
            EventType.WARNING,
            {"code": code, "message": text, "recoverable": True},
        )

    def _call_hint(self) -> str | None:
        """每次调用附带的系统提示：内容角色协议（第五轮契约 §1.1）。

        text 兼容档已经把它拼进自己的 system prompt（adapter.protocol_in_prompt），
        这里就不再重复一遍；native / anthropic 本来不自己拼 system prompt，由这里
        作为**最后一条 system 消息**发出去 —— 三档看到的是同一份措辞（同一个常量）。
        """
        if getattr(self.adapter, "protocol_in_prompt", False):
            return None
        return prompts.answer_protocol()

    def _fallback_hint(self) -> str:
        """补救调用（每轮最多一次）的附加要求。

        契约：补救调用**保留通用规则**，再追加 answer_fallback_hint()；
        回答协议正文不得重复注入。text 档的回答协议已经在它自己的 system prompt 里，
        所以这里只追加兜底要求；native / anthropic 的协议是每次调用注入的，
        这里必须先保留协议、再追加兜底要求。
        """
        if getattr(self.adapter, "protocol_in_prompt", False):
            return prompts.answer_fallback_hint()
        return prompts.answer_protocol() + "\n\n" + prompts.answer_fallback_hint()

    async def _emit_one_shot_assistant(self, completion: Completion) -> None:
        """一次性正文事件（不支持流式的路径**不假装流式**）。

        角色同样只由**正文开头的声明**决定（第五轮契约 §1.1），这里对整段解析：

        * 声明在开头 → 正式回答：interim=false、streaming=false（声明不展示）；
        * 没有声明、但有工具调用 → 工作轮：正文是进度说明（interim=true，带阶段归属）；
          这一批工具带了 `_qio` 叙事时不再推 interim（同一阶段只保留一种过程表达）；
        * 没有声明、也没有工具调用 → **未声明的正式回答**：一次性交付到正式回答区
          （interim=false、streaming=false，降级路径，如实记录）；
        * text 兼容档的 content 是 JSON 协议块，任何情况下都不当作正文展示。
        """
        content = completion.message.content or ""
        calls = completion.tool_calls or []
        declared, body = _split_declared_answer(content)
        if declared and self._call_tool_signal_seen and not self._delivery_plan:
            # R2：整段降级 / 兼容档同样以本调用的工具信号为准。信号之后的声明不得
            # 重新把同一调用的正文作为正式回答发布；真正带工具按既有过程区规则处理。
            self._call_role = "interim"
            self._call_answer_text = ""
            if calls and content.strip() and self.adapter.mode == AdapterMode.NATIVE:
                if not any(parse_narrative(getattr(c, "narrative", None)) is not None for c in calls):
                    await self._emit_assistant(
                        self._one_shot_payload(
                            _redact_published(body, holdback=False),
                            interim=True,
                            evidence=None,
                            calls=calls,
                        )
                    )
            return
        if declared:
            self._call_role = "answer"
            # 对外发布与最终交付的正文统一脱敏（契约 C3）；整段已知，无需扣留尾部。
            body = _redact_published(body, holdback=False)
            self._call_answer_text = body
            if not body.strip():
                return
            await self._emit_assistant(
                self._one_shot_payload(body, interim=False, evidence="declared_answer")
            )
            return
        if calls:
            self._call_role = "interim"
            if not content.strip() or self.adapter.mode != AdapterMode.NATIVE:
                return  # text 档的 content 是 JSON 协议块：不当作正文展示
            batch_has_narrative = any(
                parse_narrative(getattr(c, "narrative", None)) is not None for c in calls
            )
            if batch_has_narrative:
                return
            await self._emit_assistant(
                self._one_shot_payload(
                    _redact_published(content, holdback=False),
                    interim=True,
                    evidence=None,
                    calls=calls,
                )
            )
            return
        # R2：流中出现工具信号但完整结果无声明 / 无 calls：正文仍属过程说明，绝不
        # 因完整文本看似“期望回答”而一次性送入正式回答区（不丢字、不改判为回答）。
        if self._call_tool_signal_seen and not self._delivery_plan:
            self._call_role = "interim"
            self._call_answer_text = ""
            if content.strip() and self.adapter.mode == AdapterMode.NATIVE:
                await self._emit_assistant(
                    self._one_shot_payload(
                        _redact_published(content, holdback=False),
                        interim=True,
                        evidence=None,
                    )
                )
            return
        # 没有声明、也没有工具调用：未声明的正文就是正式回答（降级路径，一次性交付）
        self._call_role = "answer"
        self._call_answer_text = _redact_published(content, holdback=False)
        self._call_undeclared = bool(content.strip())
        if not content.strip():
            return
        await self._emit_assistant(
            self._one_shot_payload(
                self._call_answer_text, interim=False, evidence="undeclared_answer"
            )
        )

    def _one_shot_payload(
        self,
        content: str,
        *,
        interim: bool,
        evidence: str | None,
        calls: list | None = None,
    ) -> dict:
        """整段交付的 ASSISTANT 载荷（与流式路径同一套字段语义）。"""
        calls = calls or []
        return {
            "content": content,
            "interim": interim,
            "streaming": False,
            "delta_id": self._call_delta_id or "",
            "seq": 1,
            # 工作调用的正文与这一批工具同属一个阶段（plan §1.1）；没有工具调用
            # 的工作说明归入「整轮」，正式回答不属于任何阶段。
            "stage_id": self._current_stage_id() if interim and calls else None,
            "call_ids": [c.id for c in calls] if interim and calls else [],
            "role_evidence": evidence,
        }

    async def _maybe_fallback(
        self, messages: list[ChatMessage], completion: Completion
    ) -> str | None:
        """整轮完全没有回答内容 → 最多补一次 tools=[] 的调用要求最终回答。

        触发条件（契约 §1.1 第 6 条，唯一允许的额外回答调用，每轮最多一次）：
        走到这里时本轮既没有声明过的回答、也没有可交付的正文 —— 模型只调用过工具、
        或者一个字都没说。合规模型下直接问答只需 1 次调用；这里只补一次。
        """
        if self._fallback_used or self.is_cancelled():
            return None
        if self._has_delivered_segments():
            # Phase 3C：本轮已经有正式交付正文段 —— 不再是「整轮没有回答内容」，
            # 不得为补空而额外调用模型（兜底仍然只服务零交付的空回答）。
            return None
        if self._call_tool_signal_seen:
            # R2：本调用已有工具信号但不具正式回答资格 = 工具 / 过程用途；不得把
            # 拒发的声明或工具参数尾文当空回答再追加模型纠错 / 重写请求。
            return None
        if self._call_buffer_outcome is not None and not self._call_buffer_outcome.complete:
            # 已经生成过内容（只是没能完整保存/读取）：**不得**再让模型重写一遍
            # 来「找回原文」（契约 §1.4：不重新调用模型伪造找回原文）。
            return None
        self._fallback_used = True
        # 把模型已经说过的话交给它自己（空内容不追加空消息），否则兜底调用会
        # 看不到自己刚写过什么。
        if (completion.message.content or "").strip():
            messages.append(completion.message)
        return await self._fallback_answer_call(messages)

    async def _warn_late_tool_calls(self, calls: list) -> None:
        """声明回答之后仍请求工具：不执行 + 可见警告（契约 §1.1 第 4 条）。

        绝不静默忽略真实工具调用：警告是**可见事件**（WARNING），本轮按已声明的
        回答收尾，工具一次都不执行。
        """
        names = ", ".join(str(getattr(c, "name", "?")) for c in calls)
        message = (
            f"模型在声明最终回答之后仍请求了工具（{names}）：本轮不执行这些调用，"
            "按已声明的回答收尾。"
        )
        self._warn(message)
        if self._late_tool_warned:
            return
        self._late_tool_warned = True
        await self._emit(
            EventType.WARNING,
            {"code": "answer_declared_with_tool_calls", "message": message, "recoverable": True},
        )

    def _note_undeclared_answer(self) -> None:
        """协议未遵守：未声明的正文按一次性回答交付（降级路径，不冒充流式）。

        如实记录的方式是**事件本身的字段**（`role_evidence="undeclared_answer"` +
        `streaming=false`），外加一条服务端日志。**不**发 WARNING 事件、也不进
        TurnResult.warnings：契约 §1.1 只对「声明之后的迟到工具调用」要求可见警告；
        未声明是模型侧尚未遵守新协议，每轮一条可见警告会变成噪声，而
        「干净的一轮没有警告」是这个项目已有的不变量（trace 用它判断异常）。
        """
        if self._undeclared_warned:
            return
        self._undeclared_warned = True
        logger.info(
            "answer role undeclared (turn=%s): 正文按一次性回答交付，未实时生成",
            self.turn_id,
        )

    # 交付不完整时给用户看的一句话（按 kind 区分：读取故障**绝不**说成「超过上限」）
    _INCOMPLETE_TITLES = {
        "limit": "这段正文太长，已按保存上限如实截断",
        "spill_create": "暂存文件创建失败，这段回答没能完整保存",
        "spill_write": "暂存写入失败，这段回答没能完整保存",
        "spill_read": "暂存读取失败，这段回答没能完整读取",
    }

    def _incomplete_title(self, outcome: BufferOutcome) -> str:
        return self._INCOMPLETE_TITLES.get(outcome.kind, "这段回答没能完整保存")

    def _incomplete_detail(self, outcome: BufferOutcome) -> str:
        """用户可见说明里的**三个字节事实**（名称必须真实，不得混用）。

        契约 §1.4：原生成字节数 / 成功保存字节数 / 实际交付字节数分开报 ——
        绝不把「成功保存量」说成「完整生成量」（硬上限 / 写失败时两者本来就不同）。
        """
        return (
            f"；原生成 {outcome.generated_bytes} 字节，"
            f"成功保存 {outcome.saved_bytes} 字节，"
            f"实际交付 {outcome.delivered_bytes} 字节"
        )

    def _deliverable_answer_text(self) -> str:
        """本次调用交付到正式回答区的正文 = **模型已生成、且已确认可交付**的那部分。

        交付内容**原样**返回：不追加说明文字、不改写模型的字（交付字节数因此如实可核）。
        交付不完整这个事实按契约 §1.4 的两条通道传递：①可见 WARNING 事件
        ②轮次结果/警告（见 _note_incomplete_answer），**不靠改正文来表达**。
        """
        return self._call_answer_text or ""

    async def _note_incomplete_answer(self, outcome: BufferOutcome) -> None:
        """交付不完整：发**可见** WARNING + 轮次警告（只写日志不算交付，契约 §1.4）。"""
        if self._truncation_warned:
            return
        self._truncation_warned = True
        title = self._incomplete_title(outcome)
        message = f"{title}：{outcome.reason}" if outcome.reason else title
        message = f"{message}{self._incomplete_detail(outcome)}。"
        message = _redact_published(message, holdback=False)
        self._warn(message)
        await self._emit(
            EventType.WARNING,
            {
                # limit（资源上限）与 spill_*（存储故障）用不同的 code：
                # 读取故障不得被描述成「正文超过上限」。
                "code": "answer_truncated" if outcome.kind == "limit" else "answer_incomplete",
                "kind": outcome.kind,
                "message": message,
                "recoverable": False,
                # 三个字节事实可机读（与 message 里报的数一致，名称不混用）
                "generated_bytes": outcome.generated_bytes,
                "saved_bytes": outcome.saved_bytes,
                "delivered_bytes": outcome.delivered_bytes,
            },
        )

    async def _fallback_answer_call(self, messages: list[ChatMessage]) -> str | None:
        """兜底调用（第五轮契约 §1.1 第 6 条）：tools=[]，**每轮最多一次**。

        触发条件见 _maybe_fallback：整轮结束时完全没有回答内容（没有声明、也没有
        可交付的正文）。这是唯一允许的额外回答调用 —— 合规模型下直接问答只需
        1 次调用，不再「每轮固定 +1」。这次调用的正文仍按同一套内容角色协议解析：
        声明 → 实时进回答区；未声明 → 一次性交付（降级路径，不冒充流式）。
        每次调用都计入迭代与用量，不隐藏。
        """
        completion = await self._plan(messages, tools=[], hint=self._fallback_hint())
        if completion is None:
            return None  # 被取消：这次调用没有结果
        self._account_usage(completion)
        self.budget.consume_iteration()
        if not self._stream_emitted:
            await self._emit_one_shot_assistant(completion)
        if self._call_undeclared:
            self._note_undeclared_answer()
        if self._call_buffer_outcome is not None:
            await self._note_incomplete_answer(self._call_buffer_outcome)
        if completion.tool_calls:
            # 这次调用没有提供任何工具定义：即使模型仍返回工具调用也不执行
            # （它没有被授予这些工具），只把正文当正式回答，并如实记一条可见警告。
            await self._warn_late_tool_calls(completion.tool_calls)
        return self._deliverable_answer_text() or None

    async def _plan(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec] | None = None,
        *,
        hint: str | None = None,
    ) -> Completion | None:
        # tools=None 时才做工具路由（含 query 嵌入）：它发生在模型计时**之前**，
        # 既不算模型耗时，也没有任何分区 —— 慢的路由曾经是完全不可见的等待。
        # 回答调用传 tools=[]：这次调用**不带工具**，不做路由。
        if tools is None:
            with self._phase("tool_routing"):
                tools = await self._routed_tools(messages)
        # 这次调用**是不是被要求给出回答**（tools=[] 的兜底调用）。角色判据不在这里
        # —— 第五轮契约 §1.1：角色只由正文开头的声明决定（_AssistantStream 判定）。
        self._answer_expected = not tools
        # 每次调用都重置内容角色状态：上一次调用的角色绝不泄漏到这一次。
        self._call_role = None
        self._call_answer_text = ""
        self._call_undeclared = False
        self._call_buffer_outcome = None
        self._call_gate_text = ""
        self._call_published_segment = False
        # R2：工具信号与授权资格属于本次模型调用；下一次调用重新评估，绝不继承。
        self._call_tool_signal_seen = False
        self._call_authorized_formal = False
        # 系统提示只发给这一次调用（不写回对话记录）：内容角色协议 / 兜底要求。
        request_messages = messages
        if hint:
            request_messages = [*messages, ChatMessage(role="system", content=hint)]
        import time as _time

        self._model_seq += 1
        # 一次模型调用 = 一条流式消息：稳定标识 dl_<turn8>_<call_seq>（plan §2.1）。
        self._call_delta_id = f"dl_{short_turn_id(self.turn_id)}_{self._model_seq}"
        self._stream_emitted = False
        _t0 = _time.perf_counter()
        try:
            with self._phase("model_wait", f"call#{self._model_seq}"):
                completion = await self._completion_step(request_messages, tools)
            if completion is None:
                # 被用户取消：这次调用没有结果，也不再记一条「假成功」的 trace
                return None
            if self.trace is not None:
                usage = completion.usage or {}
                self.trace.model_call(
                    seq=self._model_seq,
                    adapter_mode=str(getattr(self.adapter, "mode", "")),
                    model=getattr(self.adapter, "model", None),
                    input_tokens=self._input_tokens_of(completion),
                    output_tokens=self._output_tokens_of(completion),
                    latency_ms=int((_time.perf_counter() - _t0) * 1000),
                    tool_calls=len(completion.tool_calls or []),
                )
            # 这次调用的结束事实（冻结契约 C2）：记成本轮停止原因，供 TURN_END 用。
            await self._note_model_termination(completion)
            return completion
        except Exception as exc:  # adapter-level failure ends the turn
            from agent.credentials.policy import BudgetExhausted

            if isinstance(exc, BudgetExhausted):
                # 累计用量上限已耗尽：不再发新请求，用一句简短真实原因收口
                # （不重试、不换凭据、不绕过上限）。
                self._budget_exhausted_reason = str(exc)
                if self.trace is not None:
                    self.trace.model_call(
                        seq=self._model_seq,
                        adapter_mode=str(getattr(self.adapter, "mode", "")),
                        model=getattr(self.adapter, "model", None),
                        latency_ms=int((_time.perf_counter() - _t0) * 1000),
                        error=f"BudgetExhausted: {exc}"[:200],
                    )
                return None
            if self.trace is not None:
                self.trace.model_call(
                    seq=self._model_seq,
                    adapter_mode=str(getattr(self.adapter, "mode", "")),
                    model=getattr(self.adapter, "model", None),
                    latency_ms=int((_time.perf_counter() - _t0) * 1000),
                    error=sanitize_error_text(f"{type(exc).__name__}: {exc}"),
                )
            self._warn("planning failed: " + sanitize_error_text(str(exc)))
            await self._emit(
                EventType.ERROR,
                {"code": "planning_failed", "message": sanitize_error_text(str(exc), limit=200), "recoverable": False},
            )
            # **原样上抛**（Lead 裁决 2026-10-06）：适配器归一化过的异常自己带着
            # 「这是厂商/传输路径失败」的事实；没有归一化的异常就是 QIO 内部的意外
            # 故障，绝不能包装成 ProviderError —— provider_error 的含义是「厂商故障」，
            # 把内部 bug 报成厂商故障是对用户撒谎。
            # 上层（core/turn.py::_failure_facts）按类名如实分类：
            # ProviderError 家族 → provider_error；其它 → internal_error（reason 带类名）。
            raise

    async def _await_completion(
        self, messages: list[ChatMessage], tools: list[ToolSpec]
    ) -> Completion | None:
        """跑一次模型调用；被取消时**中断这次请求**并返回 None。

        以前取消只是一个检查点：请求已经发出去，就只能等它回来再把结果丢掉 ——
        provider 慢的时候要白白等几十秒，而 turn 队列是单飞的，排在后面的消息
        也跟着一起等。这里把请求放进自己的 task，与取消事件竞速；取消时立刻
        取消它，底层 HTTP 连接随之中断。

        生命周期（M07）—— 三种出口都必须把 request 与 waiter 处理干净：

        * 自然完成：请求先结束 → 取消并等 waiter 收尾 → 返回结果；
        * 普通停止（用户按停止 / 上层 `cancel()`）：取消事件先到 → 取消并**等待**
          请求清理 → 标记 `_request_aborted` → 返回 None（结果绝不进入已结束的 turn）；
        * 外层 `Task.cancel`（关闭 / 上层任务被取消）：先把内层请求与 waiter 都取消
          **并等它们真的结束**，再把 CancelledError 继续往上抛 —— 不吞取消、也不留
          一个还在跑的请求。

        诚实边界：断开的是**客户端的等待**，服务端是否立刻停止生成由供应商决定；
        这条改动保证的是「不再占用等待时间、不再堵住下一条消息」。
        """
        if self._cancel_event.is_set():
            self._request_aborted = True
            return None
        request = asyncio.ensure_future(self.adapter.complete(messages, tools))
        waiter = asyncio.ensure_future(self._cancel_event.wait())
        self._in_flight_requests.add(request)
        self._in_flight_waiters.add(waiter)
        try:
            try:
                await asyncio.wait({request, waiter}, return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                # 外层取消：先取消并等内层清理完，再把取消继续传播（不广泛吞取消）。
                self._request_aborted = True
                await self._cancel_and_drain(request, waiter)
                raise
            if request.done() and not request.cancelled():
                # 正常返回（异常由 _plan 的 except 分支如实处理）
                await self._drain_waiter(waiter)
                return request.result()
            # 取消事件先到（或请求在竞速窗口里已被取消）：中断请求并等它结束。
            self._request_aborted = True
            await self._cancel_and_drain(request, waiter)
            return None
        finally:
            self._in_flight_requests.discard(request)
            self._in_flight_waiters.discard(waiter)

    @staticmethod
    async def _cancel_and_drain(*tasks: asyncio.Future) -> None:
        """取消这些 task 并**等它们真的结束**（结果/异常都被丢弃）。

        清理期间不再向等待者交付任何结果 —— 迟到的响应不许进入已经结束的任务。
        """
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - 结果已被丢弃
                pass

    async def _drain_waiter(self, waiter: asyncio.Future) -> None:
        """请求先结束时收掉竞速 waiter：不留悬挂的等待任务。"""
        if not waiter.done():
            waiter.cancel()
        try:
            await waiter
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 - 竞速任务的结果没有意义
            pass

    def in_flight_requests(self) -> list[asyncio.Future]:
        """此刻还没结束的模型请求（测试/诊断用：取消后必须为空）。"""
        return [t for t in self._in_flight_requests if not t.done()]

    def in_flight_waiters(self) -> list[asyncio.Future]:
        """此刻还没结束的竞速 waiter（测试/诊断用：取消后必须为空）。"""
        return [t for t in self._in_flight_waiters if not t.done()]

    async def _completion_step(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec],
    ) -> Completion | None:
        """一次模型调用：能真流式就真流式，否则整段降级（plan §2.2）。

        降级发生在「声明支持流式、实际用不了」的两种证据上：adapter 抛
        NotImplementedError（没实现），或抛 UnsupportedCapability（端点不接受
        stream / 客户端不返回异步流）。前提是**还没有任何正文被发出去** ——
        否则整段重来会重复展示，只能如实失败。降级后由 _run 发一条
        {streaming:false}，前端如实提示「该模型路径不支持实时生成」。
        """
        if not getattr(self.adapter, "supports_stream", False):
            return await self._await_completion(messages, tools)
        try:
            return await self._await_stream(messages, tools)
        except (NotImplementedError, UnsupportedCapability) as exc:
            if self._stream_emitted:
                # 已经透出正文就不能整段重来：那会重复展示同一段文字。
                # 归类成「能力不可用」而不是普通运行时错误：这是**供应商路径**的
                # 事实（声明支持流式、实际用不了），TURN_END 的原因代码据此归到
                # provider_error，前端不会把它显示成内部故障。
                raise UnsupportedCapability(
                    "模型路径不支持实时生成，但已经显示了部分正文"
                ) from exc
            # 声明支持流式、实际用不了（未实现 / 端点不接受 stream / 端点忽略
            # stream=true 回了整段 JSON）：整段降级，由 _run 发一条
            # {streaming:false}，**不假装流式**。
            await self._note_stream_unsupported()
            return await self._await_completion(messages, tools)

    async def _note_stream_unsupported(self) -> None:
        """如实告知：这条模型路径这次没有真流式（整段返回）。一轮只广播一次。

        TurnResult.warnings 不外发，所以按既有 WARNING 事件口径广播 —— 前端据此
        显示「该模型路径不支持实时生成」，而不是让用户以为字是慢慢打出来的。
        """
        if self._stream_degraded_warned:
            return
        self._stream_degraded_warned = True
        self._warn("这条模型路径不支持实时生成，本次整段返回")
        await self._emit(
            EventType.WARNING,
            {
                "code": "streaming_unsupported",
                "message": "这条模型路径不支持实时生成，本次整段返回",
                "recoverable": True,
            },
        )

    async def _await_stream(
        self,
        messages: list[ChatMessage],
        tools: list[ToolSpec],
    ) -> Completion | None:
        """真流式模型调用：边收边发（plan §2.1）。

        返回 None = 被用户取消（已确认文本保留在界面上，状态由 TURN_END 给出）。
        adapter 抛的异常原样上抛给 _plan 的错误路径 —— 取消/失败/断线都不吞。

        与 complete() 的差异（有意为之）：这里**没有**「工具参数 JSON 解析失败 →
        把错误喂回模型重试」这条恢复路径 —— 流可能已经展示了正文，整段重来会
        重复展示。碎片攒不成合法 JSON 时这一轮如实失败（不执行任何未完成的调用），
        见 plan §2.1 第 4 条；complete() 路径的重试逻辑保持不变。
        """
        if self._cancel_event.is_set():
            return None  # 还没发出请求就被取消：不产生任何新的模型调用
        delta_id = self._call_delta_id or f"dl_{short_turn_id(self.turn_id)}_1"
        stream = _AssistantStream(
            self._emit_assistant,
            delta_id=delta_id,
            answer_expected=self._answer_expected,
            # 规划交付轮同样整段缓冲正文（不流式发）：等本批工具结果确定再说。
            gate=self._gate_active or self._delivery_plan,
            allow_declared_formal=bool(getattr(self, "_call_may_publish_segment", False)),
            authorize_delivery=(
                getattr(self, "_authorize_segment_delivery", None)
                if getattr(self, "_call_may_publish_segment", False)
                else None
            ),
            spill_dir=self._spill_dir,
            memory_limit=self._undeclared_memory_limit,
            spill_limit=self._undeclared_spill_limit,
        )
        # 工具轮的正文要等阶段就位后再补 stage_id / call_ids（见 _dispatch_tool_calls）。
        self._active_stream = stream
        queue: asyncio.Queue = asyncio.Queue()

        async def _pump() -> None:
            try:
                async for delta in self.adapter.stream(messages, tools):
                    await queue.put(delta)
            except asyncio.CancelledError:
                raise
            except NotImplementedError as exc:
                await queue.put(_UnsupportedStream(exc))
            except Exception as exc:  # noqa: BLE001 - 交给消费侧如实处理
                await queue.put(_StreamError(exc))
            finally:
                await queue.put(_STREAM_END)

        pump = asyncio.ensure_future(_pump())
        cancel_waiter = asyncio.ensure_future(self._cancel_event.wait())
        getter: asyncio.Future | None = None
        completion: Completion | None = None
        failure: Exception | None = None
        unsupported: Exception | None = None
        aborted = False
        try:
            while True:
                if getter is None:
                    # 取事件用同一个 future 反复等：超时（守卫/节奏）不会丢掉已经
                    # 到达的那一段 —— asyncio.Queue.get 被取消时可能吞掉一条增量。
                    getter = asyncio.ensure_future(queue.get())
                deadline = stream.next_deadline()
                timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
                done, _ = await asyncio.wait(
                    {getter, cancel_waiter},
                    timeout=timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if getter in done:
                    item = getter.result()
                    getter = None
                    if item is _STREAM_END:
                        break
                    if isinstance(item, _StreamError):
                        failure = item.error
                        break
                    if isinstance(item, _UnsupportedStream):
                        unsupported = item.error
                        break
                    if item.kind == STREAM_TEXT:
                        await stream.note_text(item.text)
                    elif item.kind == STREAM_TOOL_CALL:
                        # 工具参数碎片不在这里处理：只有 adapter 组装完成的合法
                        # JSON 才允许执行（见 StreamDelta 的契约）。
                        await stream.note_tool_call()
                    elif item.kind == STREAM_DONE:
                        completion = item.completion
                    continue
                if cancel_waiter in done:
                    aborted = True
                    break
                await stream.on_deadline()
        finally:
            cancel_waiter.cancel()
            if getter is not None:
                getter.cancel()
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 中断后不再需要它
                pass

        if aborted:
            self._request_aborted = True
            await stream.finish(None)
            self._stream_emitted = stream.emitted
            self._absorb_stream_role(stream)
            return None
        if unsupported is not None:
            await stream.finish(None)
            self._stream_emitted = stream.emitted
            self._absorb_stream_role(stream)
            # 交给 _completion_step 定夺：没透出正文就整段降级，透出了就如实失败。
            raise unsupported
        if failure is not None:
            await stream.finish(None)
            self._stream_emitted = stream.emitted
            self._absorb_stream_role(stream)
            raise failure
        if completion is None:
            await stream.finish(None)
            self._stream_emitted = stream.emitted
            self._absorb_stream_role(stream)
            raise RuntimeError("模型流在给出完整结果之前就结束了")
        # 收尾：角色由正文声明在流式过程中判定（契约 §1.1）；有工具调用时过程区
        # 文字留在原地，等 flush_interim 补 stage_id / call_ids。
        await stream.finish(completion)
        # 收尾之后才算：finish 可能刚刚把正文一次性交付（整段返回 / 未声明的路径），
        # 这时上层**不能**再补发第二条（同一段字会出现两次）。
        self._stream_emitted = stream.emitted
        self._absorb_stream_role(stream)
        if not stream.saw_delta and (completion.message.content or completion.tool_calls):
            # 一个增量都没收到、却拿到了完整结果：这条服务是整段回的
            # （忽略 stream=true，application/json）。如实告知，不假装流式；
            # _run 会因此走一次性 {streaming:false} 交付。
            await self._note_stream_unsupported()
        return completion

    def _tokens_of(self, completion: Completion) -> int:
        """该次模型调用的**输出** token 数。

        只认统一语义里的 output_tokens：以前回退到 total_tokens 会把输入也算进去，
        导致 Anthropic（只给 input/output）被过早限流。
        """
        return self._output_tokens_of(completion)

    @staticmethod
    def _input_tokens_of(completion: Completion) -> int:
        usage = completion.usage
        return int(usage.input_tokens) if usage is not None else 0

    @staticmethod
    def _output_tokens_of(completion: Completion) -> int:
        usage = completion.usage
        return int(usage.output_tokens) if usage is not None else 0

    def _sink_already_covers_requests(self) -> bool:
        """这个 usage_sink 是否已经由**请求层**记账覆盖（再记一次就是双记）。

        判定只看身份：sink 必须是为**这条 adapter** 建的、并且这条 adapter 确实
        在每次实际请求上自己记账（真实 adapter 带 ``accounts_requests``）。
        自定义 sink / 鸭子类型替身 adapter 永远照老路径被调用。
        """
        sink = self.usage_sink
        if sink is None:
            return False
        if getattr(sink, "adapter", None) is not self.adapter:
            return False
        try:
            return bool(getattr(sink, "covers_requests", False))
        except Exception:  # noqa: BLE001 - 判定失败退回「上层记账」，不静默丢账
            return False

    def _accounting_snapshot(self) -> dict | None:
        """这条 adapter 的记账计数（请求数 / 入账数 / 不完整数）；没有绑定就是 None。"""
        try:
            return _usage_accounting().accounting_snapshot(self.adapter)
        except Exception:  # noqa: BLE001 - 诊断字段拿不到不影响收尾
            return None

    def _account_usage(self, completion: Completion) -> None:
        """累计本轮用量：输出闸与 UI/Trace 统计共用同一份归一化数据。"""
        usage = completion.usage
        if usage is not None:
            self._usage_input += int(usage.input_tokens)
            self._usage_output += int(usage.output_tokens)
            self._usage_total += int(usage.total_tokens)
        self.budget.consume_output_tokens(self._tokens_of(completion))
        if self.usage_sink is not None and not self._sink_already_covers_requests():
            # 归因给「这把钥匙」：进 / 出分开报，由调用方决定记到哪条凭据上。
            # 生产接线（credential_usage_sink）下真实 adapter 已在请求层记过
            # （含重试的每次响应），这里跳过正是「消除双记」。
            input_tokens = self._input_tokens_of(completion)
            output_tokens = self._output_tokens_of(completion)
            if input_tokens or output_tokens:
                try:
                    self.usage_sink(input_tokens, output_tokens)
                except Exception:  # noqa: BLE001 - 记账失败不得打断回答
                    logger.warning("usage sink failed", exc_info=True)
