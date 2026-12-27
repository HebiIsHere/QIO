"""SSE event bus: fan-out with bounded replay.

重连不能重新消费历史事件：每个事件都有实例内唯一的 `event_id`，
`stream(last_event_id)` 只补发该 id 之后的事件（标准 `Last-Event-ID`）。
客户端另有有限长度的自己去重表，双保险。

每个订阅者另有**有界缓冲**：慢订阅者（卡住的 SSE 连接）不能把服务端内存拖爆。
事件按语义分三类（见下面的常量，并有守卫测试保证分类完备）：

* **可合并**（`ASSISTANT` / `USAGE`）：同一 turn 的累计状态，只保留最新一条即等价，
  缓冲紧张时优先淘汰它们，且**不需要**惊动客户端；
* **关键**（状态转换：turn / tool / approval 生命周期、错误、快照、凭据、锚点等）：
  不能像流式更新那样被静默删除；
* **控制**（`RESYNC`）：由总线在事件流完整性受损时产生，不进入缓冲、不参与淘汰。

缓冲满了且里面**全是关键事件**时，无论丢哪一条，这条事件流都不再完整。
此时我们做两件事，而不是假装无事发生：

1. 仍然保持**有界内存**：丢弃最旧的那条，保留最新的（最新状态更有用）；
2. 标记该订阅者需要 resync，并在下一次取事件时**先**发一条 `RESYNC`，
   让客户端去重新拉取权威快照（`GET /api/turns/queue`）——
   禁止出现「关键事件被删除，但客户端完全不知道状态流已经不完整」。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import AsyncIterator

from agent.api.events import AgentEvent, EventType, make_event, sse_format



def _sanitized(event: AgentEvent) -> AgentEvent:
    """返回 data 已打码的同一事件（id/ts/type 原样保留）；打码器异常不能吞掉真实状态。"""
    try:
        from agent.trace.redact import redact_any
 
        cleaned = redact_any(event.data)
    except Exception:
        return event
    if cleaned is event.data:
        return event
    return AgentEvent(type=event.type, id=event.id, ts=event.ts, data=cleaned)


DEFAULT_QUEUE_LIMIT = 256

# Phase 3C（契约 §4）：只有显式 `assistant_stream=v2` 的连接才启用逐连接增量编码。
# 不带参数 / 任何其它值都走旧协议：载荷逐字节不变，旧客户端不受影响。
ASSISTANT_STREAM_V2 = "v2"

# 编码器只保留「还在流式增长的正式段」的记录（按身份）；这是独立于订阅者缓冲的
# 第二道内存上限。正常路径上一个身份在 final / TURN_END 时即被删除，到顶时淘汰最旧。
ASSISTANT_ENCODER_ACTIVE_LIMIT = 64

# A. 可合并 / 可覆盖的累计状态事件：新值已含旧值，积压时可以合并或淘汰。
MERGEABLE_EVENTS: frozenset[EventType] = frozenset(
    {
        EventType.ASSISTANT,
        EventType.USAGE,
        # 已退役的事件类型：本轮起不再发布（换题统一为「模型调用原工具 + 程序建申请」）。
        # 保留分类只是为了让「每个事件类型都必须显式归类」的不变量继续成立；
        # 旧客户端即使收到历史重放也不会据此执行任何操作（前端已改为无副作用兼容）。
        EventType.TOPIC_SWITCH_SUGGESTED,
    }
)

# B. 状态转换事件：不得静默丢失（丢了客户端会停在错误状态）。
CRITICAL_EVENTS: frozenset[EventType] = frozenset(
    {
        EventType.TURN_START,
        EventType.TURN_END,
        EventType.TURN_QUEUE,
        EventType.TOOL_START,
        EventType.TOOL_END,
        # 过程说明：丢了就少一句模型文案，但客户端会因此无法与服务器对齐，
        # 所以按关键事件处理（走既有 RESYNC 恢复路径）。
        EventType.NARRATIVE,
        # 阶段（plan §1.3）：阶段边界丢了，过程区就会停在错误的名字/序号上，
        # 与整轮状态不再对应 —— 按关键事件处理。
        EventType.STAGE,
        EventType.TOOL_CREATE_STATUS,
        EventType.APPROVAL_REQUIRED,
        EventType.APPROVAL_RESULT,
        # 话题阶段（P1-02）：丢了客户端会把「还在判断/等待/准备上下文」当成可回答，
        # 按关键事件处理（走既有 RESYNC 恢复路径）。
        EventType.TOPIC_PHASE,
        EventType.SUBAGENT_STATUS,
        EventType.KNOWLEDGE_CANDIDATE,
        EventType.CREDENTIAL_STATUS,
        EventType.ANCHOR,
        # TOPIC_SWITCH_SUGGESTED 已退役（本轮统一判断：换题由模型调用原工具、程序建申请），
        # 不再作为关键事件重放；旧客户端收到历史数据也不会据此执行任何操作。
        # R19-B：恢复清单变化通知是一次性的幂等「清单可能变了」，背压时静默丢掉会让
        # 页面一直看不到「重试回答」入口；即使溢出触发 RESYNC，前端也会走
        # restore → loadRecoveryInbox，同样保证最终可见。
        EventType.RECOVERY_INBOX_CHANGED,
        # #26：互动意图清单变化是一次性「清单可能变了」通知；背压时静默丢掉会让页面
        # 一直看不到新虚线卡 / 任务数，即使溢出触发 RESYNC，前端也会拉 intent-views 兜底，
        # 但按关键事件处理才能保证「生成待确认任务 → 页面立即同步」这条路径不丢。
        EventType.INTERACTIVE_INTENTS_CHANGED,
        # QIO 0.38：消息事实（卡片引用 / 媒体读取回执）是一次性的「这条消息多了事实」通知；
        # 丢帧会让页面一直显示「没有引用」「这一轮没有媒体读取事实」，即使历史页其实有。
        # 按关键事件处理（溢出仍走 RESYNC → 重新读历史兜底）。
        EventType.MESSAGE_FACTS_CHANGED,
        # 统一提问：待答组状态变化丢了，前端会一直显示「可以发送」或一直卡着门禁；
        # 按关键事件处理（重连后仍有 RESYNC → GET /api/questions/pending 兜底）。
        EventType.QUESTIONS_CHANGED,
        EventType.CAPABILITY,
        EventType.FALLBACK,
        EventType.WARNING,
        EventType.ERROR,
    }
)

# C. 控制事件：由总线自己产生（不进缓冲），用于告知客户端「这一路事件流不完整」。
RESYNC_CONTROL_EVENTS: frozenset[EventType] = frozenset({EventType.RESYNC})


class _Subscriber:
    """单个订阅者的有界缓冲 + 唤醒信号。"""

    def __init__(self, limit: int) -> None:
        self._limit = max(1, limit)
        self._items: deque[AgentEvent] = deque()
        self._wake = asyncio.Event()
        # 事件流完整性受损（关键事件被迫丢弃）→ 需要让客户端重新同步
        self._resync_pending = False

    def __len__(self) -> int:
        return len(self._items)

    def offer(self, event: AgentEvent) -> None:
        """入队；满时按优先级让位，绝不无界增长。"""
        mergeable = event.type in MERGEABLE_EVENTS
        if mergeable:
            index = self._merge_target(event)
            if index is not None:
                del self._items[index]
                self._push(event)
                return
        if len(self._items) < self._limit:
            self._push(event)
            return

        victim = self._oldest_mergeable()
        if victim is not None:
            # 先牺牲累计型事件：它的信息被更新的同类型事件覆盖，淘汰是安全的
            del self._items[victim]
            self._push(event)
            return

        if mergeable:
            # 缓冲里全是关键事件：这条累计型事件本身可以被丢弃，不会丢状态
            return

        # 关键事件过载：这一路事件流从此刻起**无法再保证完整**。
        # 于是这里建立硬边界 —— 丢掉失真区间里的全部缓冲（包括触发本次溢出的这条），
        # 只标记「需要 resync」。客户端会据此拉取权威快照，
        # 而快照已经覆盖了被丢掉的这些事件所表达的状态。
        #
        # 关键点：边界之后不得再送出任何属于失真区间的旧事件，
        # 否则客户端刚按快照对齐，又会被旧事件改回错误状态。
        self._items.clear()
        self._mark_resync()

    async def get(self) -> AgentEvent | None:
        """取下一个事件；返回 `None` 表示「这一路事件流已不完整，需要 resync」。"""
        while True:
            if self._resync_pending:
                self._resync_pending = False
                return None
            if self._items:
                return self._items.popleft()
            self._wake.clear()
            if self._resync_pending:  # pragma: no cover - 竞态兜底
                continue
            await self._wake.wait()

    # -- internals --------------------------------------------------------

    def _push(self, event: AgentEvent) -> None:
        self._items.append(event)
        self._wake.set()

    def _mark_resync(self) -> None:
        self._resync_pending = True
        self._wake.set()

    def _merge_target(self, event: AgentEvent) -> int | None:
        """同一 (类型, turn_id, delta_id) 已有条目 → 合并到最新。

        合并键在 plan §2.1 第 5 条里被细化为三元组：一次模型调用 = 一个 delta_id，
        同一 turn 里不同 delta（例如工具轮的 interim 与之后那一轮）的累计快照
        互不覆盖。没有 delta_id 的累计事件（例如 USAGE）键里的 delta_id 为 None，
        行为与以前完全一致。
        """
        for index in range(len(self._items) - 1, -1, -1):
            other = self._items[index]
            if (
                other.type == event.type
                and other.data.get("turn_id") == event.data.get("turn_id")
                and other.data.get("delta_id") == event.data.get("delta_id")
            ):
                return index
        return None

    def _oldest_mergeable(self) -> int | None:
        """最旧的可合并条目（没有则 None）。"""
        for index, item in enumerate(self._items):
            if item.type in MERGEABLE_EVENTS:
                return index
        return None


@dataclass(frozen=True)
class _AssistantIdentity:
    """一个正式段在连接上的完整身份；任何一项变了都不得做增量拼接。"""

    turn_id: str | None
    delta_id: str | None
    answer_id: str | None
    topic_id: str | None
    delivery_epoch: int | None
    role: str | None
    role_evidence: str | None
    interim: bool


@dataclass
class _SentAssistant:
    """该连接上**实际发出去过**的累计正文与对应 seq（不是总线里的最新历史）。"""

    content: str
    seq: int


def _assistant_identity(data: dict) -> _AssistantIdentity:
    return _AssistantIdentity(
        turn_id=data.get("turn_id"),
        delta_id=data.get("delta_id"),
        answer_id=data.get("answer_id"),
        topic_id=data.get("topic_id"),
        delivery_epoch=data.get("delivery_epoch"),
        role=data.get("role"),
        role_evidence=data.get("role_evidence"),
        interim=data.get("interim") is True,
    )


class _AssistantStreamEncoder:
    """单条 SSE 连接的 ASSISTANT 增量编码器（Phase 3C 契约 §4）。

    总线保存/合并的始终是权威累计快照；这里只在 `subscriber.get()` 之后、
    `sse_format` 之前，按**这条连接实际发过什么**把严格前缀增长换成 append。
    绝不改动传入的事件或总线历史：只构造新的 data 字典与新 AgentEvent
    （id / ts / type 原样保留）。

    只有同时满足以下条件才发 append，否则一律 snapshot（带完整 content）：
    * 事件 protocol_version == 2、interim is False、mode 是快照、content 是字符串；
    * 同一 (turn_id, delta_id, answer_id, topic_id, delivery_epoch, role/interim)
      的上一次发送状态存在；
    * 这一次 streaming is True（收尾校准 / final 永远快照）；
    * seq 是整数且严格大于上次发出的 seq；
    * 上次实际发出的正文是新正文的**严格前缀**（脱敏 / 扣留尾部被撤回后不再是前缀，
      自动回退成快照）。
    """

    def __init__(self, limit: int = ASSISTANT_ENCODER_ACTIVE_LIMIT) -> None:
        self._limit = max(1, limit)
        self._sent: OrderedDict[_AssistantIdentity, _SentAssistant] = OrderedDict()

    def __len__(self) -> int:
        return len(self._sent)

    def reset(self) -> None:
        """RESYNC / 溢出 / 订阅者重同步：下一条 ASSISTANT 必须从权威快照重新对齐。"""
        self._sent.clear()

    def encode(self, event: AgentEvent) -> AgentEvent:
        if event.type is EventType.TURN_END:
            self._drop_turn(event.data.get("turn_id"))
            return event
        if event.type is not EventType.ASSISTANT:
            return event
        data = event.data
        if data.get("protocol_version") != 2:
            # 旧协议事件（没有身份字段）：原样透传，不参与也不污染 v2 状态。
            return event

        identity = _assistant_identity(data)
        content = data.get("content")
        seq = data.get("seq")
        seq_ok = isinstance(seq, int) and not isinstance(seq, bool)
        streaming = data.get("streaming") is True
        interim = data.get("interim") is True
        if not isinstance(content, str) or data.get("mode") not in (None, "snapshot"):
            # 生产者只发快照；出现非快照 / 缺正文的 v2 帧时不猜测、不拼接：
            # 原样透传并清掉该段状态，避免下一次 append 基于未知的客户端文本。
            self._forget_identity(identity)
            return event

        # 身份（含角色 / interim）变化：同一段的旧状态作废，绝不让新角色继承旧前缀。
        self._drop_other_identities_for_delta(identity)
        prev = self._sent.get(identity)
        if (
            prev is not None
            and not interim
            and streaming
            and seq_ok
            and seq > prev.seq
            and len(content) > len(prev.content)
            and content.startswith(prev.content)
        ):
            out = {
                **data,
                "mode": "append",
                "append": content[len(prev.content):],
                "base_seq": prev.seq,
                "seq": seq,
                "streaming": True,
            }
            # 真正省下字节：append 帧不带 content，客户端按 append 拼接。
            out.pop("content", None)
            self._record(identity, _SentAssistant(content=content, seq=seq))
            return AgentEvent(type=event.type, id=event.id, ts=event.ts, data=out)

        # 其它一切情况：快照（带权威累计全文）。final / 被替换 / 校准 / interim 都走这里。
        out = {**data, "mode": "snapshot", "append": ""}
        if not interim and streaming and seq_ok:
            if prev is None or seq > prev.seq:
                self._record(identity, _SentAssistant(content=content, seq=seq))
            # seq 不大于已发状态：是重复 / 迟到帧（客户端按单调规则忽略），保留原状态。
        else:
            # final、interim、缺 streaming / seq：此身份不再作为 append 的基准。
            self._drop_identity(identity)
        return AgentEvent(type=event.type, id=event.id, ts=event.ts, data=out)

    # -- internals --------------------------------------------------------

    def _record(self, identity: _AssistantIdentity, state: _SentAssistant) -> None:
        if identity in self._sent:
            del self._sent[identity]
        self._sent[identity] = state
        while len(self._sent) > self._limit:
            self._sent.popitem(last=False)

    def _drop_identity(self, identity: _AssistantIdentity) -> None:
        self._sent.pop(identity, None)

    def _forget_identity(self, identity: _AssistantIdentity) -> None:
        self._sent.pop(identity, None)

    def _drop_other_identities_for_delta(self, identity: _AssistantIdentity) -> None:
        stale = [
            key
            for key in self._sent
            if key.turn_id == identity.turn_id
            and key.delta_id == identity.delta_id
            and key != identity
        ]
        for key in stale:
            del self._sent[key]

    def _drop_turn(self, turn_id: object) -> None:
        if turn_id is None:
            return
        stale = [key for key in self._sent if key.turn_id == turn_id]
        for key in stale:
            del self._sent[key]


class EventBus:
    def __init__(self, replay_limit: int = 50, queue_limit: int = DEFAULT_QUEUE_LIMIT) -> None:
        self._subscribers: set[_Subscriber] = set()
        self._history: deque[AgentEvent] = deque(maxlen=replay_limit)
        self._queue_limit = max(1, queue_limit)

    async def publish(self, event: AgentEvent) -> None:
        # 契约 3（打码总闸）：事件进入重放缓冲 / 扇出给订阅者之前先打码。
        # redact_any 只替换注册过的密钥值与敏感字段名的值；事件 id、turn_id、
        # 用量计量、业务 ID 原样保留。于是 ERROR / WARNING / TOOL_END 的报错
        # 文本、TOOL_START arguments 里的敏感值在实时与重连重放两条路径都不外泄。
        event = _sanitized(event)
        self._history.append(event)
        for subscriber in list(self._subscribers):
            subscriber.offer(event)

    async def stream(
        self,
        last_event_id: str | None = None,
        assistant_stream: str | None = None,
    ) -> AsyncIterator[str]:
        """SSE 字节流。`assistant_stream="v2"` 才启用逐连接增量编码（Phase 3C §4）。"""
        subscriber = _Subscriber(self._queue_limit)
        self._subscribers.add(subscriber)
        # 每条连接各自一份编码状态：新连接 / 重连的编码状态为空 → 第一条必是快照。
        encoder = (
            _AssistantStreamEncoder() if assistant_stream == ASSISTANT_STREAM_V2 else None
        )
        try:
            replay, continuity_lost = self._replay(last_event_id)
            if continuity_lost:
                # 客户端的游标已经超出 replay 缓冲（或来自另一个实例）：
                # 我们已经无法补发它漏掉的那一段。此时**不能**只补发最近几条
                # 然后假装事件是连续的 —— 直接建立边界，让客户端拉权威快照。
                #
                # 与过载路径用同一个 `_record_control`：两条 RESYNC 来源必须给出
                # 一致的恢复身份（这个 id 必须能被服务器再次识别），
                # 否则客户端把它当 Last-Event-ID 带回来时会再触发一次无意义的同步。
                subscriber.offer(
                    self._record_control(
                        {
                            "reason": "replay_cursor_expired",
                            "message": "断线期间的事件已超出服务端缓冲，请重新同步状态",
                        }
                    )
                )
            for event in replay:
                subscriber.offer(event)
            while True:
                event = await subscriber.get()
                if event is None:
                    # 关键事件在背压中无法保序送达：不再假装事件流是完整的，
                    # 明确要求客户端重新获取权威快照。
                    if encoder is not None:
                        # 溢出 = 这条连接可能漏过帧：增量基准作废，恢复后首帧重新快照。
                        encoder.reset()
                    yield sse_format(
                        self._record_control(
                            {
                                "reason": "subscriber_backlog_overflow",
                                "message": "事件流可能不完整，请重新同步状态",
                            }
                        )
                    )
                    continue
                if event.type is EventType.RESYNC:
                    if encoder is not None:
                        encoder.reset()
                    yield sse_format(event)
                    continue
                yield sse_format(encoder.encode(event) if encoder is not None else event)
        finally:
            self._subscribers.discard(subscriber)

    # -- control events ---------------------------------------------------

    @staticmethod
    def _control_event(payload: dict) -> AgentEvent:
        return make_event(EventType.RESYNC, payload)

    def _record_control(self, payload: dict) -> AgentEvent:
        """生成一条控制事件并**写进 history**。

        RESYNC 会被客户端存成 Last-Event-ID：如果它不在 history 里，
        下一次重连就会变成「未知游标」→ 再 RESYNC → 永远在 resync。
        所以它必须是可被识别的合法游标。
        """
        event = self._control_event(payload)
        self._history.append(event)
        return event

    def _replay(self, last_event_id: str | None) -> tuple[list[AgentEvent], bool]:
        """(补发的事件, 是否已经无法保证连续性)。

        三种游标状态必须区分：

        * 游标在 history 里 → 从下一条开始补发；
        * 游标正好是最新一条 → 什么都不补发，安静等新事件；
        * 游标不存在 / 已被缓冲挤出 / 来自另一个实例 → **连续性已丢失**，
          必须走 RESYNC，而不是补发最近几条假装连续。
        """
        history = list(self._history)
        if last_event_id is None:
            # **新连接不重放历史。**
            #
            # 旧行为是把最近一批事件重放给每一个新订阅者（只过滤掉审批），
            # 于是新打开/刷新页面会看到上一次留下的错误提示、排队条、候选卡 ——
            # 那些都不是这一次发生的事（实测复现：新页面不做任何操作，
            # 也会出现「上一条执行失败」与「1 运行中 · 2 排队中」）。
            #
            # 新页面需要的「当前状态」改为客户端自己拉权威快照
            # （前端连接建立后问一次队列状态），事件流只负责「变化」。
            return [], False
        ids = [e.id for e in history]
        if last_event_id in ids:
            history = history[ids.index(last_event_id) + 1 :]
        else:
            return [], True
        return [
            event
            for event in history
            # interactive events must not be replayed: a stale approval
            # would resurrect a modal on reconnect
            if event.type != EventType.APPROVAL_REQUIRED
        ], False
