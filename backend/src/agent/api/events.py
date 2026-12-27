"""SSE event protocol (agreed event set).

Envelope: { "type": str, "id": str, "ts": str, "data": object }
Wire format: "event: <TYPE>\\ndata: <json>\\n\\n"
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field


class EventType(str, Enum):
    CAPABILITY = "CAPABILITY"
    FALLBACK = "FALLBACK"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    APPROVAL_RESULT = "APPROVAL_RESULT"
    # 话题阶段（P1-02 输出边界）：{phase, operation_id?, approval_id?, turn_id,
    # target_topic_id?, recovery?}。phase ∈ decision_open / awaiting_confirmation /
    # executing / context_preparing / answerable / recoverable_failure。
    # 只有 answerable 允许发布正式回答正文；其余阶段只表示受控处理状态。
    TOPIC_PHASE = "TOPIC_PHASE"
    CREDENTIAL_STATUS = "CREDENTIAL_STATUS"
    SUBAGENT_STATUS = "SUBAGENT_STATUS"
    # 工具创建是一条流程、一张卡：这些事件让同一张卡原地推进
    # （提案 / 构建 / 测试 / 等待确认 / 注册 / 已创建），phase 见 tools/dev_tools.py
    TOOL_CREATE_STATUS = "TOOL_CREATE_STATUS"
    # 高影响知识候选：回答完成后在对话里自然确认（保存 / 修改 / 忽略）
    KNOWLEDGE_CANDIDATE = "KNOWLEDGE_CANDIDATE"
    USAGE = "USAGE"
    TURN_START = "TURN_START"
    TURN_END = "TURN_END"
    TURN_QUEUE = "TURN_QUEUE"
    # R19-B：普通回答保存失败后，pending 恢复记录已在**已提交事务**里写好 ——
    # 通知前端复用既有收件箱读取刷新。事件只表示「清单可能变了」，权威仍是
    # GET /api/recovery/records。载荷：{record_id, turn_id, topic_id, kind,
    # failed_stage, action}（前两者冻结必填）。
    RECOVERY_INBOX_CHANGED = "RECOVERY_INBOX_CHANGED"
    # #26：互动意图清单（虚线卡 / 任务数）变化通知。后端生成待确认意图、更新意图、
    # 用户确认之后发布：原页面无需刷新即可同步虚线卡与任务数。
    # 载荷：{board_id, submission_id, intent_ids: [str], statuses: {intent_id: status},
    #        reason: proposed|updated|confirmed|changed}。
    # 客户端按 intent_id 幂等应用（upsert）：重复投递 / 重连补发不会生成重复卡；
    # 权威状态仍以 GET intent-views 为准，本事件只表示「清单可能变了」。
    INTERACTIVE_INTENTS_CHANGED = "INTERACTIVE_INTENTS_CHANGED"
    # QIO 0.38（引用实时更新 / 媒体读取回执）：某条**已经存在**的消息上多了真实发生的事实。
    # 载荷：{message_id, topic_id, turn_id, reason, card_refs?: [...], media_facts?: [...]}。
    # card_refs 与 GET 历史页的 message.cardRefs **逐字段同形**（同一份
    # card_references.message_ref_summaries 投影）；media_facts 与历史页的
    # message.media_facts 同形。前端只有一条合并路径（stores/session.ts::applyMessageFacts），
    # 按 refId / 附件 id 幂等合并；消息还没载入时暂存，历史落地时合并。
    # 归类为关键事件：丢帧会让页面永远停在「没有引用 / 没有读取」的旧事实上。
    MESSAGE_FACTS_CHANGED = "MESSAGE_FACTS_CHANGED"
    # 统一提问（契约 §8）：待答组的状态变了（新建 waiting / 回答 / 不回答 / 续作落定）。
    # 载荷只有四个事实：{questionGroupId, state, mode, delivery}；前端只据此重新读取
    # GET /api/questions/pending，权威状态永远来自那次读取（事件重放不会造成假状态）。
    QUESTIONS_CHANGED = "QUESTIONS_CHANGED"
    TOOL_START = "TOOL_START"
    TOOL_END = "TOOL_END"
    # 模型自主决定的过程说明（announce / progress / warning / result）。
    # 它只承载"模型怎么表达"，工具事实仍走 TOOL_START / TOOL_END。
    #
    # 兼容事件（plan §1.3）：协议保留，**主轮不再发**（主轮改发 STAGE）；
    # 前端遇到旧数据 / 旧客户端时仍按「旧版平铺记录」渲染，不伪造阶段。
    NARRATIVE = "NARRATIVE"
    # 阶段（plan §1.1~§1.4）：标识与顺序由系统生成，模型只能给 op / name。
    # 载荷：{turn_id, stage_id, index, status, name, text, kind, op,
    #        narrative_id, call_id, call_ids, created_at}
    # 关键事件：丢了客户端就会与服务器对不上阶段，走既有 RESYNC 恢复路径。
    STAGE = "STAGE"
    # 流式正文（plan §2.1）：content 是**该 delta_id 的累计快照**，
    # 载荷 {content, interim, streaming, delta_id, seq}；
    # 顺序与去重按 (delta_id, seq) 单调，bus 的合并键是
    # (type, turn_id, delta_id) —— 不同 delta 不会互相覆盖。
    # Phase 3C（契约 §4）：生产者始终发布权威累计快照（protocol_version=2 时附加
    # segment_id / answer_id / topic_id / delivery_epoch / mode="snapshot" 等身份字段）。
    # 只有带 `assistant_stream=v2` 的订阅连接才由 bus 在该连接实际发出过的正文之上
    # 编码出 `mode="append", append=<新后缀>, base_seq=<上次 seq>, seq=<本次 seq>`，
    # 并省略 content 以省字节；收尾 / 校准 / interim / 非严格前缀一律仍是 full snapshot。
    # 没有这条连接的 opt-in 时载荷与旧协议完全相同（id / ts 不变）。
    ASSISTANT = "ASSISTANT"
    ANCHOR = "ANCHOR"
    # 推测切换：只表示「可能属于另一个话题，等你确认」，Anchor 没变（见 spec 第 29~30 条）
    TOPIC_SWITCH_SUGGESTED = "TOPIC_SWITCH_SUGGESTED"
    WARNING = "WARNING"
    ERROR = "ERROR"
    # 事件流完整性受损时由总线发出：客户端据此重新拉取权威快照，
    # 而不是继续拿一份可能不完整的事件序列当作最新状态。
    RESYNC = "RESYNC"


class AgentEvent(BaseModel):
    type: EventType
    id: str = Field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:12]}")
    ts: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    data: dict = Field(default_factory=dict)


def make_event(event_type: EventType, data: dict | None = None) -> AgentEvent:
    return AgentEvent(type=event_type, data=data or {})


def sse_format(event: AgentEvent) -> str:
    # `id:` 是标准 SSE 的 replay cursor：断线重连时客户端带上最后一个已处理的
    # event_id，服务端只补发之后的事件（见 api/bus.py::stream）。
    return f"id: {event.id}\nevent: {event.type.value}\ndata: {event.model_dump_json()}\n\n"
