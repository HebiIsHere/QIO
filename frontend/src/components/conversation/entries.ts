/**
 * 输入区上方五个图标入口的**纯逻辑**（B 负责）。
 *
 * 组件只负责渲染；「哪些入口该出现、徽标数字是多少、排队消息怎么合并」都在这里，
 * 这样状态映射与去重可以单独测试，不依赖挂载与样式。
 *
 * 三条事实边界：
 * 1. **有事项才显示**：数量来自真实 store（failedSends / pendingSends / turnQueue /
 *    审批队列 / 草稿与恢复状态），没有就返回不可见 —— 不显示常驻空入口。
 * 2. **按身份去重**：同一条失败原文、同一条未执行消息、同一份被让位草稿只计一次；
 *    徽标数字不是「DOM 行数」。
 * 3. **已受理 ≠ 投递不明 ≠ 失败**：排队行要区分「服务端已接受」与「本机已提交但
 *    后端还没确认」；受理未确认的发送不混进排队数量（它属于入口①）。
 */
import type {
  DisplacedChatDraft,
  FailedSend,
  PendingSendRecord,
  TurnQueueState,
} from "../../stores/session";

/* ------------------------------------------------------------------ */
/* 入口模型                                                            */
/* ------------------------------------------------------------------ */

export type ComposerEntryId =
  | "sendIssues"
  | "continuation"
  | "topicSwitch"
  | "queue"
  | "approvals";

/** 入口的状态色：warn 需要处理 / info 有进行中的事项 / plain 只说明。 */
export type ComposerEntryTone = "warn" | "info" | "plain";

export interface ComposerEntryBadge {
  id: ComposerEntryId;
  visible: boolean;
  /** 需要用户处理的事项数量；0 表示「有入口但没有计数」（此时用状态点表达）。 */
  count: number;
  tone: ComposerEntryTone;
}

export const COMPOSER_ENTRIES: readonly ComposerEntryId[] = [
  "sendIssues",
  "continuation",
  "topicSwitch",
  "queue",
  "approvals",
];

/** 入口的悬停/读屏说明：图标本身不能自证用途，必须有文字。 */
export const COMPOSER_ENTRY_TEXT: Record<
  ComposerEntryId,
  { label: string; title: string; hint: string }
> = {
  sendIssues: {
    label: "发送异常与草稿",
    title: "发送异常与草稿恢复",
    hint: "查看发送失败、受理未确认、上次没有执行的消息与被让位的草稿",
  },
  continuation: {
    label: "从历史继续",
    title: "从历史继续",
    hint: "说明下一条消息从哪段历史继续；收起不会取消已选位置",
  },
  topicSwitch: {
    label: "话题申请",
    title: "话题申请",
    hint: "QIO 申请切换或新建话题；打开同一申请处理，不会自行切换",
  },
  queue: {
    // 文案 11：队列常态用「待发送消息」
    label: "待发送消息",
    title: "待发送消息",
    hint: "查看还没发送的消息，可逐条取消",
  },
  approvals: {
    label: "待审批",
    title: "待审批申请",
    hint: "打开统一审批弹窗处理等待你授权的申请",
  },
};

/* ------------------------------------------------------------------ */
/* 入口①：发送异常与草稿恢复                                            */
/* ------------------------------------------------------------------ */

export interface SendIssueFacts {
  /** 当前话题下可恢复的失败原文（store.failedSendsForTopic） */
  failedSends: ReadonlyArray<Pick<FailedSend, "id" | "draftId" | "topicId">>;
  /** 当前话题下受理情况未知的发送（store.unresolvedSendsForTopic） */
  pendingSends: ReadonlyArray<Pick<PendingSendRecord, "id" | "topicId" | "state">>;
  /** 当前话题下被让位的旧草稿（store.displacedDraftsForTopic） */
  displacedDrafts: ReadonlyArray<Pick<DisplacedChatDraft, "id">>;
  /** 上次退出时没有执行的消息 id（session.interruptedTurns） */
  interruptedTurnIds: readonly string[];
  /** 最近一次恢复动作的结果（session.interruptedNotice）：处理完列表清空后仍要说清楚 */
  interruptedNotice?: string;
  /** 聊天草稿保存失败（session.draftSaveStatus === "error"） */
  draftSaveFailed: boolean;
  /** 失败原文**写入**本机失败（session.failedSendPersistError） */
  storageWriteError?: string | null;
  /** 失败原文**读取**失败（session.failedSendReadError） */
  storageReadError?: string | null;
}

/** 一条失败原文的稳定身份：优先记录 id，缺省退回发送身份，再退回文本。 */
export function failedSendKey(record: Pick<FailedSend, "id" | "draftId">, index = 0): string {
  return record.id ? `id:${record.id}` : record.draftId ? `draft:${record.draftId}` : `row:${index}`;
}

/**
 * 入口①的计数（按身份去重后的「需要处理的事项」数量）。
 *
 * 存储读写失败不是「额外一条事项」，而是失败原文本身的状态 —— 只在计数为 0 时
 * 单独算一条（否则入口会因为同一批原文被重复计数）。
 */
export function sendIssueCount(facts: SendIssueFacts): number {
  const seen = new Set<string>();
  let count = 0;
  facts.pendingSends.forEach((record) => {
    const key = `pending:${record.id}`;
    if (seen.has(key)) return;
    seen.add(key);
    count += 1;
  });
  facts.failedSends.forEach((record, index) => {
    const key = `failed:${failedSendKey(record, index)}`;
    if (seen.has(key)) return;
    seen.add(key);
    count += 1;
  });
  facts.interruptedTurnIds.forEach((id) => {
    const key = `interrupted:${id}`;
    if (!id || seen.has(key)) return;
    seen.add(key);
    count += 1;
  });
  facts.displacedDrafts.forEach((record) => {
    const key = `draft:${record.id}`;
    if (seen.has(key)) return;
    seen.add(key);
    count += 1;
  });
  const storageIssue = Boolean(facts.storageWriteError || facts.storageReadError);
  if (facts.draftSaveFailed) count += 1;
  if (storageIssue && count === 0) count += 1;
  return count;
}

/** 入口①是否该出现：任何一类真实事项都算。 */
export function hasSendIssues(facts: SendIssueFacts): boolean {
  return sendIssueCount(facts) > 0 || Boolean(facts.interruptedNotice);
}

/* ------------------------------------------------------------------ */
/* 入口②③：从历史继续 / 话题切换建议                                    */
/* ------------------------------------------------------------------ */

export interface ContinuationFacts {
  /** 已登记、尚未落实的接续选择（session.pendingContinuation） */
  hasPendingIntent: boolean;
  /** 当前位置停在历史片段上（session.anchorHistoric） */
  anchorHistoric: boolean;
}

/** 入口②是否该出现：已登记接续，或当前位置本身就在历史上。 */
export function hasContinuation(facts: ContinuationFacts): boolean {
  return facts.hasPendingIntent || facts.anchorHistoric;
}

/** 接续说明：说清「哪一步生效」，不暴露 intent_id 这类内部术语。 */
export function continuationText(pending: { sourceTitle: string | null } | null): string {
  if (!pending) return "下一条消息将从所选历史继续";
  return pending.sourceTitle
    ? `下一条消息将从「${pending.sourceTitle}」继续`
    : "下一条消息将从所选历史继续";
}

/* ------------------------------------------------------------------ */
/* 入口④：还没开始执行的排队消息（待发送）                              */
/* ------------------------------------------------------------------ */

/**
 * 队列行的消息种类。
 *
 * * `text`：用户自己发出的消息（正常展示原文）；
 * * `intent_execution`：互动意图的程序续作（内部提示原文绝不当用户消息展示）；
 * * `board_submission`：板面提交轮的程序消息（同样只给可读摘要）。
 *
 * 来源：后端队列快照的 `kind` 字段（新）；旧后端没有该字段时按消息前缀兜底 ——
 * 只认服务端真实写下的固定前缀，不按关键词猜普通消息。
 */
export type QueueRowKind = "text" | "intent_execution" | "board_submission";

export type QueueRowState = "running" | "queued" | "cancelled" | "local";

export interface QueueRow {
  /** 稳定渲染键：服务端 turn_id，或本地消息 id */
  key: string;
  turnId: string | null;
  message: string;
  state: QueueRowState;
  /** 排队位次（1 起）；运行中 / 已取消 / 仅本机为 null。 */
  position: number | null;
  /** 这条消息是不是程序生成（续作 / 板面提交）：是则只显示固定标签 + 可读说明 */
  kind: QueueRowKind;
  /** 程序消息的固定展示标签；kind === "text" 时为空串 */
  label: string;
  /** 程序消息的可读说明；kind === "text" 时为空串（原文走 message） */
  displayText: string;
}

export interface LocalQueuedMessage {
  id: string;
  content: string;
}

/**
 * 程序消息的固定标签（对外统一口径，不暴露任何内部编号）。
 * 新后端会随队列快照下发 label（与这里同口径）；旧后端没有时按 kind 用这份兜底。
 */
export const INTERNAL_QUEUE_LABELS: Record<Exclude<QueueRowKind, "text">, string> = {
  intent_execution: "提交成果 · 程序续作",
  board_submission: "互动提交 · 程序发起",
};

/** 程序消息的可读摘要：不来自内部提示原文，也不含任何 id / attempt / 授权版本。 */
export const INTERNAL_QUEUE_SUMMARY = "这条消息由程序生成，正在按你确认的内容继续处理；不需要你回复或操作。";

/** 服务端真实写下的内部提示前缀（旧后端没有 kind 时的兜底识别；只认前缀）。 */
const INTERNAL_INTENT_PREFIXES = ["【互动意图续作】", "【互动意图执行】"];
const INTERNAL_SUBMISSION_PREFIXES = ["【互动板面提交】"];

function startsWithAny(text: string, prefixes: readonly string[]): boolean {
  return prefixes.some((prefix) => text.startsWith(prefix));
}

/**
 * 判断一条队列消息的种类。
 *
 * 优先用服务端 `kind`（新字段）；缺失时按内部提示的固定前缀兜底。
 * 普通消息（没有 kind、也没有内部前缀）一律返回 `text` —— 行为不变。
 */
export function queueRowKindOf(item: { kind?: unknown; message?: unknown; content?: unknown }): QueueRowKind {
  const kind = typeof item.kind === "string" ? item.kind.trim() : "";
  if (kind === "intent_execution") return "intent_execution";
  if (kind === "board_submission" || kind === "submission") return "board_submission";
  const raw = typeof item.message === "string" ? item.message : typeof item.content === "string" ? item.content : "";
  const text = raw.trimStart();
  if (startsWithAny(text, INTERNAL_INTENT_PREFIXES)) return "intent_execution";
  if (startsWithAny(text, INTERNAL_SUBMISSION_PREFIXES)) return "board_submission";
  return "text";
}

/**
 * 程序消息的固定标签：服务端 label 优先（新后端给），缺失时按 kind 用本地兜底。
 * 普通消息返回空串。
 */
export function queueLabelOf(
  item: { kind?: unknown; label?: unknown; message?: unknown; content?: unknown },
  kind: QueueRowKind = queueRowKindOf(item),
): string {
  if (kind === "text") return "";
  const label = typeof item.label === "string" ? item.label.trim() : "";
  return label || INTERNAL_QUEUE_LABELS[kind];
}

/**
 * 程序消息的可读说明：服务端给了展示就绪的 display 文本就用它（只接受一句短文本），
 * 否则用固定说明 —— 绝不回退到内部提示原文。
 */
export function queueDisplayTextOf(item: { display?: unknown }): string {
  const display = item.display;
  if (typeof display === "string" && display.trim()) return display.trim();
  if (display && typeof display === "object" && !Array.isArray(display)) {
    const record = display as Record<string, unknown>;
    for (const key of ["summary", "text", "label", "title"]) {
      const value = record[key];
      if (typeof value === "string" && value.trim()) return value.trim();
    }
  }
  return INTERNAL_QUEUE_SUMMARY;
}

/** 本机乐观排队消息（已提交、后端尚未确认）：从消息流投影，供入口④与状态文案共用。 */
export function localQueuedOf(
  messages: readonly { id: string; content: string; queued?: boolean; turnId?: string | null }[] | null | undefined,
): LocalQueuedMessage[] {
  return (messages ?? [])
    .filter((message) => message.queued === true && !message.turnId)
    .map((message) => ({ id: message.id, content: message.content }));
}

export function normalizeQueuedText(text: string): string {
  return String(text ?? "").replace(/\s+/g, " ").trim();
}

function rowKindOfItem(item: {
  kind?: unknown;
  label?: unknown;
  message?: unknown;
  content?: unknown;
  display?: unknown;
}): { kind: QueueRowKind; label: string; displayText: string } {
  const kind = queueRowKindOf(item);
  return {
    kind,
    label: queueLabelOf(item, kind),
    displayText: kind === "text" ? "" : queueDisplayTextOf(item),
  };
}

/**
 * 排队行（服务端权威 + 本机已提交但后端尚未确认的乐观消息）。
 *
 * 合并规则：本机乐观消息与服务端队列里的某一条**文本相同**时只保留服务端那一条
 * （服务端有 turn_id，能精确取消）；没有服务端对应的本机消息单独成行，状态是
 * 「仅本机已提交」，界面必须说它还没被后端确认，而不是当成已经在排队。
 */
export function queueRows(
  queue: Pick<TurnQueueState, "running" | "queued" | "cancelled">,
  localQueued: readonly LocalQueuedMessage[] = [],
): QueueRow[] {
  const rows: QueueRow[] = [];
  if (queue.running) {
    rows.push({
      key: `run:${queue.running.turn_id}`,
      turnId: queue.running.turn_id,
      message: typeof queue.running.message === "string" ? queue.running.message : "",
      state: "running",
      position: null,
      ...rowKindOfItem(queue.running),
    });
  }
  const queued = Array.isArray(queue.queued) ? queue.queued : [];
  queued.forEach((item, index) => {
    rows.push({
      key: `queued:${item.turn_id}`,
      turnId: item.turn_id,
      message: typeof item.message === "string" ? item.message : "",
      state: "queued",
      position: index + 1,
      ...rowKindOfItem(item),
    });
  });
  const cancelled = Array.isArray(queue.cancelled) ? queue.cancelled : [];
  cancelled.forEach((item) => {
    rows.push({
      key: `cancelled:${item.turn_id}`,
      turnId: item.turn_id,
      message: typeof item.message === "string" ? item.message : "",
      state: "cancelled",
      position: null,
      ...rowKindOfItem(item),
    });
  });
  // 本机乐观排队：与服务端已有的同文本行一一抵消（多重集匹配，避免同文两条被吞掉一条）
  const available = new Map<string, number>();
  for (const row of rows) {
    const key = normalizeQueuedText(row.message);
    available.set(key, (available.get(key) ?? 0) + 1);
  }
  for (const message of localQueued) {
    const text = normalizeQueuedText(message.content);
    const left = available.get(text) ?? 0;
    if (left > 0) {
      available.set(text, left - 1);
      continue;
    }
    rows.push({
      key: `local:${message.id}`,
      turnId: null,
      message: message.content,
      state: "local",
      position: null,
      ...rowKindOfItem({ message: message.content }),
    });
  }
  return rows;
}

/**
 * 入口④的计数：只数**还没开始执行**的排队项。
 *
 * * 运行中（正在处理）不算「待发送」—— 它的「停止」属于输入区已有能力；
 * * 已取消不算待办；
 * * 程序续作 / 板面提交轮不算（不是用户待发送的消息）。
 */
export function queueEntryCount(rows: readonly QueueRow[]): number {
  return rows.filter((row) => (row.state === "queued" || row.state === "local") && row.kind === "text").length;
}

/** 「待发送消息」面板要显示的行：排队中 + 本机已提交（不含运行中 / 已取消）。 */
export function pendingQueueRows(rows: readonly QueueRow[]): QueueRow[] {
  return rows.filter((row) => row.state === "queued" || row.state === "local");
}

/** 用户可见的「已排队 N 条」：与入口④同一口径（不含运行中 / 已取消 / 程序消息）。 */
export function pendingSendCount(
  queue: Pick<TurnQueueState, "running" | "queued" | "cancelled">,
  localQueued: readonly LocalQueuedMessage[] = [],
): number {
  return queueEntryCount(queueRows(queue, localQueued));
}

/* ------------------------------------------------------------------ */
/* 汇总                                                                 */
/* ------------------------------------------------------------------ */

export interface ComposerEntryInput {
  sendIssues: SendIssueFacts;
  continuation: ContinuationFacts;
  /** 本对话有等待选择话题的申请（session.topicApprovalPending，只读派生自统一审批队列） */
  topicSwitch: boolean;
  queue: Pick<TurnQueueState, "running" | "queued" | "cancelled">;
  localQueued?: readonly LocalQueuedMessage[];
  /** 去重后的待审批数量（approvals.pendingCount） */
  approvals: number;
}

/**
 * 五个入口的完整状态。
 *
 * 顺序固定（发送异常 → 历史继续 → 话题申请 → 排队 → 审批），组件按顺序渲染；
 * 不可见的入口不渲染 —— 有事项才显示，没有就不占位置。
 */
export function deriveComposerEntries(input: ComposerEntryInput): ComposerEntryBadge[] {
  const rows = queueRows(input.queue, input.localQueued ?? []);
  const queueCount = queueEntryCount(rows);
  const sendCount = sendIssueCount(input.sendIssues);
  const badges: Record<ComposerEntryId, ComposerEntryBadge> = {
    sendIssues: {
      id: "sendIssues",
      visible: hasSendIssues(input.sendIssues),
      count: sendCount,
      tone: "warn",
    },
    continuation: {
      id: "continuation",
      visible: hasContinuation(input.continuation),
      count: 0,
      tone: input.continuation.hasPendingIntent ? "info" : "plain",
    },
    topicSwitch: {
      id: "topicSwitch",
      visible: input.topicSwitch,
      count: 0,
      tone: "info",
    },
    queue: {
      id: "queue",
      // 只有「还没开始执行」的排队项才出现：运行中 / 已取消 / 程序续作轮都不算，
      // 因此运行中的回合（含程序续作轮）不会让「待发送消息」入口冒出来。
      visible: queueCount > 0,
      count: queueCount,
      tone: "info",
    },
    approvals: {
      id: "approvals",
      visible: input.approvals > 0,
      count: Math.max(0, input.approvals),
      tone: "warn",
    },
  };
  return COMPOSER_ENTRIES.map((id) => badges[id]);
}

/* ------------------------------------------------------------------ */
/* 文案小工具                                                          */
/* ------------------------------------------------------------------ */

/** 单行摘要：换行压成空格，长文本截断并保留省略号（只用于列表预览）。 */
export function snippetOf(text: string, limit = 42): string {
  const oneLine = String(text ?? "").replace(/\s+/g, " ").trim();
  if (!oneLine) return "（空内容）";
  return oneLine.length > limit ? `${oneLine.slice(0, limit)}…` : oneLine;
}

/**
 * 「这件事是什么时候的」：台账时间都是 UTC ISO，用户的判断依据是本地时间。
 * 同一天只说时分；跨天补日期；解析不了就说「时间未知」，不猜。
 */
export function whenText(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return "时间未知";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "时间未知";
  const p = (n: number) => String(n).padStart(2, "0");
  const clock = `${p(d.getHours())}:${p(d.getMinutes())}`;
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  return sameDay ? `今天 ${clock}` : `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${clock}`;
}

/** 受理未确认条目的状态说明（入口①）：不把「未知」说成「失败/未发送」。 */
export function pendingSendStateText(state: PendingSendRecord["state"]): string {
  return state === "needs-confirm"
    ? "发送未确认：后端还没有该请求的记录"
    : "已发出，正在等后端回执";
}
