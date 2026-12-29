/**
 * SSE 事件协议客户端。
 *
 * 认证：EventSource 不能自定义 header，所以先换一张一次性、短 TTL、
 * scope=events 的 ticket（POST /api/events/ticket）；主会话令牌不进 URL。
 *
 * 重放：重连时带上最后一个已处理的 event_id（标准 Last-Event-ID），服务端只补发
 * 之后的事件；客户端另有一张有界去重表（防重复消费历史事件）。
 */
import { authHeaders, resolveBackend } from "./backend";
import { isQuitFinal } from "./quitGuard";

export interface AgentEvent {
  type: string;
  id: string;
  ts: string;
  data: Record<string, unknown>;
}

export const EVENT_TYPES = [
  "CAPABILITY",
  "FALLBACK",
  "APPROVAL_REQUIRED",
  "APPROVAL_RESULT",
  // 本轮话题处理阶段（契约 §3；phase ∈ topic_operation.TopicPhase 的小写值）
  "TOPIC_PHASE",
  "CREDENTIAL_STATUS",
  "SUBAGENT_STATUS",
  "TOOL_CREATE_STATUS",
  "KNOWLEDGE_CANDIDATE",
  "USAGE",
  "TURN_START",
  "TURN_END",
  "TURN_QUEUE",
  // 恢复清单可能变了（R19-B）：普通回答保存失败已提交 pending 记录，前端据此
  // 复用既有 loadRecoveryInbox 刷新；事件不是清单权威。
  "RECOVERY_INBOX_CHANGED",
  // PM-QIO032 #26：互动待确认 / 已确认任务的真实状态变化（board_id + intent_ids + statuses）。
  // 事件不是清单权威：前端按 intent_id 幂等应用，未知 id / 任务数走 intent-views 权威快照兜底。
  "INTERACTIVE_INTENTS_CHANGED",
  // QIO 0.38：消息事实（卡片引用 / 媒体读取回执）—— 某条已存在消息上多了真实发生的事实。
  // 载荷 {message_id, topic_id, turn_id, card_refs?, media_facts?}；形状与历史页
  // message.cardRefs / message.media_facts 逐字段相同，客户端幂等合并（不新增第二套解析）。
  "MESSAGE_FACTS_CHANGED",
  // 统一提问（契约 §8）：{questionGroupId, state, mode, delivery}。
  // 事件只是「去重读」的信号，待答状态永远以 GET /api/questions/pending 为准。
  "QUESTIONS_CHANGED",
  "TOOL_START",
  "TOOL_END",
  // 模型自主决定的过程说明（announce / progress / warning / result）
  "NARRATIVE",
  // 系统生成的过程阶段（顺序 / 阶段内说明 / 状态；契约 §1.3）
  "STAGE",
  "ASSISTANT",
  "ANCHOR",
  "TOPIC_SWITCH_SUGGESTED",
  "WARNING",
  "ERROR",
  // 服务端告知「这条事件流可能不完整」：客户端据此重新拉取权威快照
  "RESYNC",
] as const;

export type EventType = (typeof EVENT_TYPES)[number];

/** 去重表长度：只保留最近的事件 id（够覆盖任何合理的重连窗口）。 */
export const DEDUP_LIMIT = 1000;

/**
 * Phase 3C SSE 增量正文协议（契约 §4）：
 * 连接显式带 `assistant_stream=v2` 时，服务端才允许把严格前缀增长的正式正文
 * 编码成 `mode="append"`（省略 content）；不收该参数 / 其它值的连接仍收到旧载荷。
 */
export const ASSISTANT_STREAM_PARAM = "assistant_stream";
export const ASSISTANT_STREAM_V2 = "v2";

/** 构造 `/api/events` 的查询参数（ticket 一次性 / Last-Event-ID 续传 / v2 增量声明各自独立）。 */
export function eventsStreamQuery(input: {
  ticket?: string | null;
  lastEventId?: string | null;
}): URLSearchParams {
  const params = new URLSearchParams();
  if (input.ticket) params.set("ticket", input.ticket);
  if (input.lastEventId) params.set("last_event_id", input.lastEventId);
  // 始终声明本客户端理解增量编码；旧服务端会忽略这个未知查询参数。
  params.set(ASSISTANT_STREAM_PARAM, ASSISTANT_STREAM_V2);
  return params;
}

/**
 * 事件票据请求的超时。
 *
 * 票据只是换一张一次性凭证，正常几十毫秒；它卡住时不能让 `open()` 永远悬着
 * （那样既连不上事件流、也不会走重连），断开时还要能立刻取消。
 */
export const EVENTS_TICKET_TIMEOUT_MS = 10_000;

export interface EventStreamHandle {
  onopen: (() => void) | null;
  onerror: ((detail?: unknown) => void) | null;
  close(): void;
}

async function fetchEventsTicket(
  base: string,
  token: string,
  signal: AbortSignal,
): Promise<string> {
  const resp = await fetch(`${base}/api/events/ticket`, {
    method: "POST",
    headers: authHeaders(token),
    signal,
  });
  if (!resp.ok) throw new Error(`events ticket -> ${resp.status}`);
  const data = (await resp.json()) as { ticket?: string };
  return String(data.ticket ?? "");
}

export function connectEvents(onEvent: (event: AgentEvent) => void): EventStreamHandle {
  // 最终退出守卫生效后不再建立任何新的 SSE 连接（退出时由壳/WindowChrome 断流，
  // 后台恢复流程若再调用 connect 也不允许把长连接重新拉起来）。
  if (isQuitFinal()) {
    return { onopen: null, onerror: null, close() {} };
  }
  const seen = new Set<string>();
  const order: string[] = [];
  let lastEventId: string | null = null;
  let source: EventSource | null = null;
  let closed = false;
  let attempt = 0;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;
  /** 当前这次 open 的票据请求：断开时要能立刻取消，不能留在后台 */
  let ticketAbort: AbortController | null = null;

  const handle: EventStreamHandle = {
    onopen: null,
    onerror: null,
    close() {
      closed = true;
      if (retryTimer) clearTimeout(retryTimer);
      retryTimer = null;
      ticketAbort?.abort();
      ticketAbort = null;
      source?.close();
      source = null;
    },
  };

  function remember(id: string) {
    if (!id) return;
    seen.add(id);
    order.push(id);
    while (order.length > DEDUP_LIMIT) {
      const old = order.shift();
      if (old) seen.delete(old);
    }
  }

  function scheduleReconnect() {
    if (closed || retryTimer || isQuitFinal()) return;
    source?.close();
    source = null;
    // ticket 是一次性的 → 必须自己重连（EventSource 自带的自动重连会复用已消费的 URL）
    const delay = Math.min(15000, 1000 * 2 ** attempt) + Math.floor(Math.random() * 250);
    attempt += 1;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      void open();
    }, delay);
  }

  async function open(): Promise<void> {
    if (closed || isQuitFinal()) return;
    let url: string;
    ticketAbort?.abort();
    ticketAbort = new AbortController();
    const abort = ticketAbort;
    const ticketTimer = setTimeout(() => abort.abort(), EVENTS_TICKET_TIMEOUT_MS);
    try {
      const { base, token } = await resolveBackend();
      const ticket = token ? await fetchEventsTicket(base, token, abort.signal) : "";
      const params = eventsStreamQuery({ ticket, lastEventId });
      const qs = params.toString();
      url = `${base}/api/events${qs ? `?${qs}` : ""}`;
    } catch (err) {
      // 断开 / 关闭之后的失败不再上报，也不再排重连（no-op：closed 时 schedule 会直接返回）
      if (!closed) {
        handle.onerror?.(err);
        scheduleReconnect();
      }
      return;
    } finally {
      clearTimeout(ticketTimer);
    }
    if (closed) return;
    source = new EventSource(url);
    source.onopen = () => {
      attempt = 0;
      handle.onopen?.();
    };
    source.onerror = (err) => {
      handle.onerror?.(err);
      scheduleReconnect();
    };
    for (const type of EVENT_TYPES) {
      source.addEventListener(type, (raw) => {
        const msg = raw as MessageEvent;
        try {
          const parsed = JSON.parse(msg.data) as AgentEvent;
          const id = msg.lastEventId || parsed.id || "";
          if (id && seen.has(id)) return; // 已处理过：重连重放不重复消费
          remember(id);
          if (id) lastEventId = id;
          onEvent(parsed);
        } catch {
          // ignore malformed frames
        }
      });
    }
  }

  void open();
  return handle;
}

export async function publishTestEvent(type: EventType, data?: unknown): Promise<void> {
  const { base, token } = await resolveBackend();
  await fetch(`${base}/api/events/test?event_type=${type}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders(token) },
    body: JSON.stringify(data ?? {}),
  });
}
