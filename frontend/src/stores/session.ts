import { defineStore } from "pinia";
import {
  api,
  type DevAbandonResult,
  type DevAuthorizationRow,
  type DevTaskRow,
  type IntentExecutionAttempt,
  type IntentExecutionIntent,
  type IntentExecutionRecord,
  type IntentExecutionResultRef,
  type InterruptedTurn,
  type ToolRecordPreview,
} from "../services/api";
import {
  confirmStopped as confirmStoppedCall,
  continueRecovery as continueRecoveryCall,
  fetchRecoveryRecords,
  ignoreRecovery as ignoreRecoveryCall,
  isRecoveryConflict,
  repairOrphan as repairOrphanCall,
  requeueDerived as requeueDerivedCall,
  type RecoveryActionView,
  type RecoveryRecordView,
} from "../services/recoveryApi";
import { restoreRuntimeState } from "./restore";
import {
  retryTopicAnswer as retryTopicAnswerRequest,
  type TopicAnswerRetryResult,
} from "../services/approvalLifecycle";
import { useUnifiedApprovalsStore } from "./unifiedApprovals";
import {
  MAX_CARD_REF_FACTS,
  applyCardRefFacts,
  withRebasedCardRef,
  withRemovedCardRef,
} from "../planet/cardRefFacts";
import { newClientRequestId, setNextSendRequestId } from "../services/sendIdentity";
import { toAttachmentRef, type AttachmentRef } from "../services/attachments";

/**
 * 历史消息里的附件（契约 §1.6）：后端 payload 已带 id / name / size_bytes / kind / state / error，
 * 用 C 的 `toAttachmentRef` 收敛成冻结形状 —— 历史与输入区不再各写一套解析。
 * 形状不对的整条跳过：宁可没有这一条，也不编造文件名或状态。
 */
function historyAttachmentRefs(raw: unknown): MessageAttachment[] {
  if (!Array.isArray(raw)) return [];
  const out: MessageAttachment[] = [];
  for (const row of raw) {
    if (!row || typeof row !== "object") continue;
    const payload = row as Record<string, unknown>;
    if (!String(payload.id ?? "").trim()) continue;
    out.push(toAttachmentRef(payload));
  }
  return out;
}

/**
 * R29：历史 / 实时消息里的卡片引用摘要（服务端 cardRefs 或 card_refs）。
 * 只接受真实引用 ID 与非空标题；版本号必须是有限数字 —— 形状不对整条跳过，
 * 绝不编造一条「第 1 版」。
 */
function historyCardRefs(raw: unknown): MessageCardRef[] {
  const source = Array.isArray(raw) ? raw : [];
  const out: MessageCardRef[] = [];
  const seen = new Set<string>();
  for (const row of source) {
    if (!row || typeof row !== "object") continue;
    const item = row as Record<string, unknown>;
    const refId = String(item.refId ?? item.ref_id ?? "").trim();
    const archiveId = String(item.archiveId ?? item.archive_id ?? "").trim();
    const cardId = String(item.cardId ?? item.card_id ?? "").trim();
    const versionRaw = item.version ?? item.contentVersion ?? item.content_version;
    const version = typeof versionRaw === "number" && Number.isFinite(versionRaw)
      ? Math.trunc(versionRaw)
      : null;
    if (!refId || !cardId || version === null) continue;
    if (seen.has(refId)) continue;
    seen.add(refId);
    const availabilityRaw = String(item.availability ?? "").trim();
    const availability =
      availabilityRaw === "readable" || availabilityRaw === "retryable" || availabilityRaw === "cleaned"
        ? availabilityRaw
        : "retryable";
    out.push({
      refId,
      archiveId,
      cardId,
      version,
      title: String(item.title ?? "").trim(),
      kind: String(item.kind ?? "text").trim() || "text",
      availability,
    });
  }
  return out;
}

/**
 * QIO 0.38（契约：引用实时更新 / 媒体读取回执）：MESSAGE_FACTS_CHANGED 的载荷。
 *
 * 形状由 backend/src/agent/interactive/message_facts.py 固定：`card_refs` 与历史页
 * `message.cardRefs` 逐字段相同，`media_facts` 与历史页 `message.media_facts` 相同。
 * 两种命名（snake_case 事件 / camelCase 历史）都接受，但只走**同一条**归一化。
 */
export interface MessageFactsPayload {
  message_id?: string;
  messageId?: string;
  topic_id?: string;
  turn_id?: string;
  turnId?: string;
  card_refs?: unknown;
  cardRefs?: unknown;
  media_facts?: unknown;
  mediaFacts?: unknown;
}

/** 一条**还没载入界面**的消息事实（事件先到 / 乐观消息尚未换成库 id）。 */
export interface PendingMessageFacts {
  messageId: string;
  turnId: string;
  cardRefs: MessageCardRef[];
  mediaFacts: MessageMediaFact[];
}

/** 未载入消息的暂存事实条数上限（有界；历史落地时仍以服务端事实为准）。 */
const MAX_PENDING_MESSAGE_FACTS = 32;
/** 一条消息最多合并的引用 / 媒体事实条数（有界，重连重放不会把列表撑大）。 */
const MAX_MESSAGE_CARD_REFS = 32;
const MAX_MESSAGE_MEDIA_FACTS = 64;

/**
 * 按 refId 合并引用摘要：**后到的服务端摘要覆盖**同 refId 的旧摘要，其余顺序不变。
 *
 * 幂等：同一条事件重放多少次，结果都一样（不会出现两个相同 refId 的标记）。
 */
function mergeCardRefList(
  existing: MessageCardRef[] | undefined,
  incoming: MessageCardRef[],
): MessageCardRef[] {
  const out = Array.isArray(existing) ? existing.slice() : [];
  const index = new Map<string, number>();
  out.forEach((ref, i) => index.set(ref.refId, i));
  for (const ref of incoming) {
    const at = index.get(ref.refId);
    if (at === undefined) {
      index.set(ref.refId, out.length);
      out.push(ref);
    } else {
      out[at] = ref;
    }
  }
  return out.slice(0, MAX_MESSAGE_CARD_REFS);
}

/**
 * 按**附件 id** 合并媒体事实：同一附件的后到事实覆盖先到的（这次的真实结果），
 * 没有 id 的事实按 (source,label) 去重追加。幂等。
 */
function mergeMediaFactList(
  existing: MessageMediaFact[] | undefined,
  incoming: MessageMediaFact[],
): MessageMediaFact[] {
  const out = Array.isArray(existing) ? existing.slice() : [];
  const index = new Map<string, number>();
  out.forEach((fact, i) => {
    if (fact?.id) index.set(String(fact.id), i);
  });
  for (const fact of incoming) {
    const id = fact?.id ? String(fact.id) : "";
    if (id) {
      const at = index.get(id);
      if (at === undefined) {
        index.set(id, out.length);
        out.push(fact);
      } else {
        out[at] = fact;
      }
      continue;
    }
    if (out.some((item) => item?.source === fact?.source && item?.label === fact?.label)) continue;
    out.push(fact);
  }
  return out.slice(0, MAX_MESSAGE_MEDIA_FACTS);
}

/** 媒体事实允许出现的字段（契约 §4.4；其它字段不读、不展示）。 */
const MEDIA_FACT_FIELDS = [
  "id",
  "label",
  "source",
  "read",
  "reason",
  "transcript",
  "range",
  "frames",
  "engine",
  "bytes",
  "at",
  "notes",
] as const;

/**
 * QIO 0.38：历史页 `message.media_facts` 与事件 `media_facts` 共用同一归一化。
 *
 * 逐字段白名单读取；**没有 source 的行不成事实**（界面据此只会说「这次没有交付事实」，
 * 而不是凭空显示一条「已交付」）。形状不对的行整条跳过。
 */
function historyMediaFacts(raw: unknown): MessageMediaFact[] {
  const source = Array.isArray(raw) ? raw : [];
  const out: MessageMediaFact[] = [];
  for (const row of source) {
    if (!row || typeof row !== "object" || Array.isArray(row)) continue;
    const item = row as Record<string, unknown>;
    const fact: Record<string, unknown> = {};
    for (const field of MEDIA_FACT_FIELDS) {
      const value = item[field];
      if (value !== undefined && value !== null) fact[field] = value;
    }
    const factSource = String(fact.source ?? "").trim();
    if (!factSource) continue;
    fact.source = factSource;
    if (fact.id !== undefined) fact.id = String(fact.id ?? "").trim();
    out.push(fact as MessageMediaFact);
  }
  return out;
}

/* R29：本机已确认的引用移除 / 改绑事实（上限 / 校正规则）唯一实现在
 * `planet/cardRefFacts.ts` —— 星球页的分页合并与这里共用同一套「迟到响应按 refId
 * 校正」的规则，不再各维护一份。事实只在内存里：刷新后服务端已经是新事实。 */

// ── 互动线（并入 main）：共享草稿 / 话题归属 / 失败原文恢复 ──────────────
import { effectScope, watch } from "vue";
import type { Pinia } from "pinia";
import {
  draftStorageAvailable,
  draftStorageKey,
  isStaleReceipt,
  readDraft,
  removeDraft,
  UNBOUND_DRAFT_ID,
  writeDraft,
} from "../interactive/drafts";
import { isBlankText, normalizeSendText } from "../interactive/chat";

export interface ToolPresentation {
  title?: string;
  status?: string;
  summary?: string;
  /** 原始工具名（后端附带）：只在悬停提示 / 开发者排查时使用 */
  tool?: string;
}

export interface QueueItem {
  turn_id: string;
  /**
   * 用户消息正文（前 120 字）。
   * **程序轮次不输出它**（新后端只给 kind / label / display，见下）—— 内部指令原文
   * 绝不进「待发送消息」面板；旧后端没有脱敏时才由前端按固定前缀兜底。
   */
  message?: string;
  /**
   * 消息种类（新后端）：`intent_execution` = 程序续作轮、`board_submission` = 板面提交轮。
   * 缺省 = 普通用户消息（旧后端没有这个字段）；展示层按它把内部提示换成可读摘要。
   */
  kind?: string | null;
  /** 程序消息的固定展示标签（新后端给；旧后端缺失时前端按 kind 兜底）。 */
  label?: string | null;
  /** 程序消息的展示就绪摘要（新后端给；前端只读，不按原文猜）。 */
  display?: unknown;
}

export interface TurnQueueState {
  running: QueueItem | null;
  queued: QueueItem[];
  cancelled: QueueItem[];
}

/** 服务端发来的一份权威 Turn 队列快照（TURN_QUEUE 事件 / runtime state 里的同一形状）。 */
export interface TurnQueueSnapshot {
  instance_id?: string | null;
  revision?: number | null;
  running?: QueueItem | null;
  queued?: QueueItem[];
  cancelled?: QueueItem[];
}

/**
 * 工具卡的真实语义。
 *
 * `unknown` **不是**「没收到通知」的同义词：只有服务器自己也拿不出这次调用的
 * 结果（记录已被回收 / 后端重启过）时才允许用它。
 *
 * `awaiting_approval` 是「调用成功但仍在等用户确认」：知识提交这类操作完成后
 * 只是进入待审批，界面不能说「已完成 / 已保存」。旧记录不会有这个值。
 */
export type ToolStatus =
  | "running"
  | "success"
  | "failed"
  | "cancelled"
  | "unknown"
  | "awaiting_approval";

/** 执行叙事（Execution Narrative）的四种形态，见 spec 2026-09-22。 */
export type NarrativeKind = "announce" | "progress" | "warning" | "result";

/** 历史里抽屉内容：**系统生成**的调用摘要（不是模型文案）。 */
export interface NarrativeCallRecord {
  callId: string;
  tool: string;
  title?: string;
  status: "success" | "failed" | "cancelled";
  error?: string | null;
  durationMs?: number | null;
}

/**
 * 消息上的附件展示形状（契约 §4.2）：**逐字复用** C 的 `AttachmentRef`。
 *
 * 不再自己声明一份：两份形状一旦漂移，历史附件与输入区附件就会各说一套。
 */
export type MessageAttachment = AttachmentRef;

/**
 * 一条多媒体材料的**读取事实**（契约 §4.4）：形状与后端 `materials._media_entry` 一致，
 * 逐字段读、缺字段就当没有这条事实。界面只用它显示**已经发生的事**，
 * 绝不据此推断「模型理解正确」。
 */
export interface MessageMediaFact {
  /** 对应哪条附件（可能是卡片 id）；对不上附件时单独列出 */
  id?: string;
  label?: string;
  /** 八个 source 之一（image/audio/video 的 delivered / unsupported、audio_transcribed、video_sampled） */
  source?: string;
  read?: boolean;
  reason?: string;
  transcript?: string | null;
  range?: { start?: number | null; end?: number | null } | null;
  frames?: { at?: number }[] | null;
  engine?: { provider?: string; model?: string } | null;
  bytes?: number;
  /** 这条事实发生的时间位置（后端给就给，没有就不显示时间） */
  at?: string;
  notes?: string[];
}

/** 阶段自身状态（契约 §1.3）：只表达这个阶段，不代表整轮。 */
export type StageStatus = "running" | "done";

/**
 * 阶段内的一次说明。
 *
 * 两个来源共用同一个列表（契约 §1.3 最终版）：
 * * `STAGE.text`：narrativeId 是后端落库的消息 id；
 * * 工具轮的**中间话**（`ASSISTANT{interim:true, stage_id}`）：narrativeId 是这条本地消息 id。
 *   中间话是**该阶段的历次说明之一**，不再是一个并列的过程气泡。
 */
export interface StageNote {
  narrativeId: string;
  text: string;
  kind: NarrativeKind;
  at: string;
}

/** 一轮里的一个过程阶段：顺序、名称、状态、历次说明、关联工具（契约 §1.1/§1.3）。 */
export interface TurnStage {
  stageId: string;
  /** 从 1 开始、单调（后端给；缺失时按到达顺序补） */
  index: number;
  name: string;
  status: StageStatus;
  notes: StageNote[];
  /** 归属只看 stage_id 的 call_id（工具归属不靠消息相邻位置） */
  callIds: string[];
}

/**
 * 一轮结束后**确实可用**的操作（契约 §1.2）。
 *
 * 白名单由后端给的动作名冻结在这里：未知动作一律丢弃 —— 界面上不能出现
 * 一个点了没有反应的按钮。
 */
export type TurnAction = "retry" | "resend" | "continue";
export const TURN_ACTIONS: readonly TurnAction[] = ["retry", "resend", "continue"];

/** 后端 actions 数组 → 去重、过白名单的动作列表（顺序保留）。 */
function normalizeTurnActions(raw: unknown): TurnAction[] {
  if (!Array.isArray(raw)) return [];
  const out: TurnAction[] = [];
  for (const item of raw) {
    if (typeof item !== "string") continue;
    const action = item.trim() as TurnAction;
    if (!TURN_ACTIONS.includes(action)) continue;
    if (!out.includes(action)) out.push(action);
  }
  return out;
}

/**
 * 终态动作归一（契约 K3.1 / K3.4）：`cancelled` / `stopped` 且**不是真正的中断**时，
 * `resend` 是一个点不通的死按钮 —— 后端 `/api/turns/{id}/resend` 只接受台账里
 * `interrupted` 的行，对已取消的轮必然 409。于是把它归一成 `retry`
 * （前端用既有发送接口新建一轮）；真正 interrupted（reasonCode === "interrupted"）
 * 保留 resend。实时事件、历史 turn_facts、本机留痕与渲染层共用这一条规则。
 */
export function normalizeTurnActionsForStatus(
  status: unknown,
  reasonCode: unknown,
  actions: TurnAction[],
): TurnAction[] {
  const st = String(status ?? "");
  const code = String(reasonCode ?? "");
  if ((st !== "cancelled" && st !== "stopped") || code === "interrupted") return actions;
  if (!actions.includes("resend")) return actions;
  const out: TurnAction[] = [];
  for (const action of actions) {
    const next: TurnAction = action === "resend" ? "retry" : action;
    if (!out.includes(next)) out.push(next);
  }
  return out;
}

/**
 * TURN_END 的权威事实（契约 §3 / §1.2）：总耗时与结束原因都只在轮次结束后才存在。
 *
 * 结束原因/可用操作全部来自后端（已脱敏）：
 * * 旧记录没有这些字段 → reason/reasonCode 为 null、actions 为空，
 *   界面**不伪造**原因，也不给一个点不动的按钮；
 * * 单次可恢复的工具错误不等于整轮失败（status 语义不变）。
 */
export interface TurnFacts {
  turnId: string;
  /**
   * 后端给的终态词（契约 §七 C2）：completed / failed / cancelled / unavailable /
   * **incomplete**（流在结束标记前 EOF —— 已经确认的正文保留，但**不是完成**）。
   * 保持 string 是为了兼容旧记录里可能的未知词：界面不认识的词不当成完成。
   */
  status: string;
  durationMs: number | null;
  queueMs: number | null;
  startedAt: string | null;
  endedAt: string | null;
  /** 一句话人话原因（后端 redact 过）；没有就是 null */
  reason: string | null;
  /** 机器可读原因码（provider_error / tool_failed / budget / no_progress / guard_halt / user_stopped / interrupted / none） */
  reasonCode: string | null;
  /** 谁停的：user / system；没有就是 null */
  stoppedBy: "user" | "system" | null;
  /** 后端明确「当前确实可用」的操作（只渲染这些） */
  actions: TurnAction[];
  /** 失败/停止的完整错误文本：只进默认折叠的「详情」 */
  errorText: string | null;
}

/**
 * 按 turn 记录的过程数据（阶段 / 事实）保留上限。
 *
 * 长会话 + 历史分页会带来很多 turn：不能因为「过程区要能回看」就让这两张表无界增长。
 * 保留最近的一批（正在跑的那一轮永远在最后，不会被裁掉）。
 */
const TURN_PROCESS_LIMIT = 200;

/**
 * 每轮结束事实的**本机留痕**（刷新兜底）。
 *
 * 为什么需要：TURN_END 的 reason / actions 原本只活在内存里 —— 用户看到一轮失败、
 * 刷新页面之后「重试」入口就没了，只能重写整段需求（D 实机 S6 复现）。
 * 这里把**后端真实给过的**事实按 turn_id 留一份（有界、超长文本截断），
 * 只用于本机恢复兜底；后端历史 / RESYNC 一旦给了同一条，以它为准。
 *
 * 三条底线：不猜、不造（没收到过 TURN_END 事实的轮次这里什么都没有）、
 * 读不到/写不进都不影响会话本身。
 */
const TURN_FACTS_STORAGE_KEY = "qio.turnFacts";
const TURN_FACTS_CACHE_LIMIT = 100;
const TURN_FACTS_TEXT_LIMIT = 500;

function loadTurnFactsCache(): Record<string, TurnFacts> {
  try {
    if (typeof localStorage === "undefined") return {};
    const raw = localStorage.getItem(TURN_FACTS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== "object") return {};
    const out: Record<string, TurnFacts> = {};
    for (const [key, value] of Object.entries(parsed)) {
      const row = value as TurnFacts | null;
      if (!row || typeof row !== "object" || typeof row.turnId !== "string") continue;
      // 读取路径归一（K3.4）：旧留痕里的 cancelled + resend 也不能变成死按钮
      out[key] = Array.isArray(row.actions)
        ? {
            ...row,
            actions: normalizeTurnActionsForStatus(
              row.status,
              row.reasonCode,
              normalizeTurnActions(row.actions),
            ),
          }
        : row;
    }
    return out;
  } catch {
    return {}; // 存储不可用 / 内容坏了：当作没有留痕
  }
}

function persistTurnFactsCache(map: Record<string, TurnFacts>): void {
  try {
    if (typeof localStorage === "undefined") return;
    const keep = Object.keys(map).slice(-TURN_FACTS_CACHE_LIMIT);
    const out: Record<string, TurnFacts> = {};
    for (const key of keep) {
      const facts = map[key];
      if (!facts) continue;
      out[key] = {
        ...facts,
        reason: facts.reason ? facts.reason.slice(0, TURN_FACTS_TEXT_LIMIT) : facts.reason,
        errorText: facts.errorText ? facts.errorText.slice(0, TURN_FACTS_TEXT_LIMIT) : facts.errorText,
      };
    }
    localStorage.setItem(TURN_FACTS_STORAGE_KEY, JSON.stringify(out));
  } catch {
    // 写不进去（隐私模式 / 配额）：留痕只是兜底，不是功能本身
  }
}
function trimTurnMap<T>(map: Record<string, T>): Record<string, T> {
  const keys = Object.keys(map);
  if (keys.length <= TURN_PROCESS_LIMIT) return map;
  const out: Record<string, T> = {};
  for (const key of keys.slice(keys.length - TURN_PROCESS_LIMIT)) out[key] = map[key] as T;
  return out;
}

/** 当前阶段：还在跑的最后一个是「当前」；都结束了就是最后一个。 */
export function currentStageOf(stages: TurnStage[]): TurnStage | null {
  if (!stages.length) return null;
  for (let i = stages.length - 1; i >= 0; i -= 1) {
    if (stages[i].status === "running") return stages[i];
  }
  return stages[stages.length - 1] ?? null;
}

/** 消息流里的一个渲染分组：叙事行 + 它收纳的调用卡。 */
export type TurnItemGroup =
  | { kind: "stage"; narrative: StreamMessage; calls: StreamMessage[] }
  | { kind: "loose"; items: StreamMessage[] };

/** 被叙事抽屉收纳的卡片类型（普通工具 / 独立任务 / 工具创建）。 */
const CALL_CARD_ROLES = new Set<StreamMessage["role"]>(["tool", "subagent", "tool_creation"]);

/**
 * 把一轮里的消息分成「叙事抽屉」与「散装消息」。
 *
 * 归属规则：一行叙事收纳**它之后、下一行叙事之前**的调用卡；轮次开头（还没有任何叙事）
 * 的调用卡保持散装 —— 那正是模型选择静默的那一批，不该被硬塞进某一行叙事里。
 */
export function groupTurnItems(items: StreamMessage[]): TurnItemGroup[] {
  const groups: TurnItemGroup[] = [];
  let stage: { kind: "stage"; narrative: StreamMessage; calls: StreamMessage[] } | null = null;
  let loose: StreamMessage[] = [];
  const flush = () => {
    if (loose.length) {
      groups.push({ kind: "loose", items: loose });
      loose = [];
    }
  };
  for (const item of items) {
    if (item.role === "narrative") {
      flush();
      stage = { kind: "stage", narrative: item, calls: [] };
      groups.push(stage);
      continue;
    }
    if (CALL_CARD_ROLES.has(item.role) && stage) {
      stage.calls.push(item);
      continue;
    }
    stage = null;
    loose.push(item);
  }
  flush();
  return groups;
}

/** 一轮里的条目分别进哪一块（过程区 / 正文区）—— 组件与测试共用这一份规则。 */
export interface TurnItemsView {
  /** 用户消息（轮首） */
  user: StreamMessage[];
  /** 过程区：中间话 + 工具卡 + legacy 叙事行（按到达顺序） */
  process: StreamMessage[];
  /** 正文区：正式回答（interim 不为 true 的助手消息） */
  answers: StreamMessage[];
  /** 其余卡片（独立任务 / 工具创建 / system）：它们有自己的生命周期，不进过程区 */
  other: StreamMessage[];
}

/**
 * 把一轮的消息分成「过程」与「正文」。
 *
 * * 中间话（interim）**不再单独成气泡**，统一进过程区（契约 §1.5）；
 * * 工具卡进过程区（同一内容只出现一次，不再散落在一轮里）；
 * * 独立任务 / 工具创建卡留在过程区外：它们的生命周期比一轮的过程说明长，
 *   被过程区收起会看不见（它们各自已有明确的卡与状态）。
 */
export function splitTurnItems(items: StreamMessage[]): TurnItemsView {
  const view: TurnItemsView = { user: [], process: [], answers: [], other: [] };
  for (const m of items) {
    if (m.role === "user") view.user.push(m);
    else if (m.role === "assistant") (m.interim ? view.process : view.answers).push(m);
    else if (m.role === "tool" || m.role === "narrative") view.process.push(m);
    else view.other.push(m);
  }
  return view;
}

/** 消息流里的一轮（契约 §1.5：一轮 = 一个过程区）。 */
export interface StreamTurn {
  id: string;
  index: number;
  startedAt: string;
  items: StreamMessage[];
  parts: TurnItemsView;
  /** 这一轮的 turn_id（旧历史没有 turn_id 时为空串） */
  turnId: string;
  firstAssistantId: string | null;
  running: boolean;
  queued: boolean;
  stages: TurnStage[];
  facts: TurnFacts | null;
  showProcess: boolean;
}

export interface GroupTurnsOptions {
  turnRunning: boolean;
  activeTurnId: string | null;
  stagesFor: (turnId?: string | null) => TurnStage[];
  factsFor: (turnId?: string | null) => TurnFacts | null;
}

/**
 * 按 **turn 身份**组织消息流（F05 修复的核心规则）。
 *
 * 为什么不能用「遇 user 消息才开新一轮」的数组位置分组：排队消息会插进数组中间，
 * 正在运行那一轮随后的说明 / 工具 / 回答就落在排队轮之后，被错误吸收到排队轮里，
 * 同时「最后一轮才 running」会让正在运行的过程区误显示成已停止。
 *
 * 规则：
 * 1. 有 turn_id 的消息按 turn_id 归属；属于同一 turn 的内容即使晚于排队消息到达，
 *    也回到它自己的那一轮；
 * 2. 用户消息**永远**开新一轮（保留用户消息顺序）；turn_id 已被别的轮占用时
 *    （乐观发送到受理回执之间）先不登记，等回执纠正后再归位；
 * 3. 无 turn_id 的旧历史整体按位置分组（user/system 开新轮，其余挂在当前轮）；
 *    无 turn_id 的实时事件优先挂到 active turn，**绝不挂到数组最后一轮**
 *    （最后一轮可能是排队轮）；
 * 4. 只有 active turn（有 turn_id 时）或最后一轮（无 turn_id 的旧后端）可能是 running，
 *    排队轮永远不是 running。
 */
export function groupTurns(messages: StreamMessage[], opts: GroupTurnsOptions): StreamTurn[] {
  const out: StreamTurn[] = [];
  const byTurnId = new Map<string, StreamTurn>();
  let cur: StreamTurn | null = null;
  let n = 0;

  const startTurn = (startedAt: string): StreamTurn => {
    n += 1;
    const turn: StreamTurn = {
      id: `turn_${n}`,
      index: n,
      startedAt,
      items: [],
      parts: { user: [], process: [], answers: [], other: [] },
      turnId: "",
      firstAssistantId: null,
      running: false,
      queued: false,
      stages: [],
      facts: null,
      showProcess: false,
    };
    out.push(turn);
    return turn;
  };

  for (const m of messages) {
    const tid = String(m.turnId ?? "").trim();
    let target: StreamTurn;
    if (m.role === "user" || m.role === "system") {
      target = startTurn(m.createdAt);
      const owner = tid ? byTurnId.get(tid) : undefined;
      if (tid && !owner) {
        byTurnId.set(tid, target);
        target.turnId = tid;
      } else if (tid && owner === target) {
        target.turnId = tid;
      }
      // owner 存在且不是自己 = 乐观消息的临时归属：不登记，回执纠正后自然归位
      target.startedAt = m.createdAt;
      cur = target;
    } else if (tid && byTurnId.has(tid)) {
      target = byTurnId.get(tid) as StreamTurn;
    } else if (tid) {
      // 没有对应 user 消息的 turn（历史 / 系统轮 / 起点丢失）：按 turn_id 自成一节
      target = startTurn(m.createdAt);
      target.turnId = tid;
      byTurnId.set(tid, target);
      cur = target;
    } else if (opts.activeTurnId && byTurnId.has(opts.activeTurnId)) {
      // 旧后端无 turn_id 的实时事件：优先回到 active turn，绝不挂到排队轮
      target = byTurnId.get(opts.activeTurnId) as StreamTurn;
    } else if (cur) {
      target = cur;
    } else {
      target = startTurn(m.createdAt);
      cur = target;
    }
    target.items.push(m);
    if (target.firstAssistantId === null && m.role === "assistant" && !m.interim) {
      target.firstAssistantId = m.id;
    }
  }

  const last = out[out.length - 1];
  for (const turn of out) {
    turn.parts = splitTurnItems(turn.items);
    turn.queued = turn.items.some((m) => m.role === "user" && m.queued === true);
    turn.running =
      opts.turnRunning &&
      !turn.queued &&
      (turn.turnId ? turn.turnId === opts.activeTurnId : turn === last);
    turn.stages = opts.stagesFor(turn.turnId);
    turn.facts = opts.factsFor(turn.turnId);
    turn.showProcess =
      turn.parts.process.length > 0 ||
      turn.running ||
      turn.queued ||
      Boolean(turn.turnId && turn.facts);
  }
  return out;
}

function normalizeNarrativeKind(raw: unknown): NarrativeKind {
  return raw === "announce" || raw === "warning" || raw === "result" ? raw : "progress";
}

function narrativeCallRecords(raw: unknown): NarrativeCallRecord[] {
  if (!Array.isArray(raw)) return [];
  const out: NarrativeCallRecord[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const row = item as Record<string, unknown>;
    const status = String(row.status ?? "");
    out.push({
      callId: String(row.call_id ?? ""),
      tool: String(row.tool ?? ""),
      title: row.title === undefined ? undefined : String(row.title),
      status: status === "failed" || status === "cancelled" ? status : "success",
      error: row.error === undefined || row.error === null ? null : String(row.error),
      durationMs: typeof row.duration_ms === "number" ? row.duration_ms : null,
    });
  }
  return out;
}

/** 历史行 raw 里的阶段元数据（契约 §1.4：阶段沿用 messages，raw.stage 记录顺序与状态）。 */
interface RawStageMeta {
  stageId: string;
  index: number | null;
  name: string;
  status: string;
}

/** 历史行的 `raw`（JSON 字符串）→ 叙事元数据；解析失败一律当作"没有"。 */
function parseNarrativeRaw(raw?: string | null): {
  kind?: NarrativeKind;
  calls?: NarrativeCallRecord[];
  stage?: RawStageMeta;
} {
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const meta = (parsed.narrative ?? {}) as Record<string, unknown>;
    const calls = narrativeCallRecords(parsed.calls);
    const rawStage = (parsed.stage ?? null) as Record<string, unknown> | null;
    const stageId = rawStage ? String(rawStage.stage_id ?? "").trim() : "";
    const index = rawStage?.index;
    return {
      ...(meta.kind === undefined ? {} : { kind: normalizeNarrativeKind(meta.kind) }),
      ...(calls.length ? { calls } : {}),
      ...(stageId
        ? {
            stage: {
              stageId,
              index: typeof index === "number" && Number.isFinite(index) ? Math.trunc(index) : null,
              name: String(rawStage?.name ?? ""),
              status: String(rawStage?.status ?? ""),
            },
          }
        : {}),
    };
  } catch {
    return {};
  }
}

/**
 * 后端核对通过的完成结论（见 backend core/turn_facts.py）。
 *
 * 只有模型调 declare_completion 且后端逐条核对通过时才有：它证明「测试通过 /
 * 已注册 / 可以使用」是后端记录里的结论，而不是模型自己说的。没有它就不显示
 * 任何标记 —— 普通回答一个字都不加。
 */
export interface VerifiedFact {
  /** 核对的依据（版本摘要、测试摘要、注册情况），直接给用户看 */
  basis: string;
  /** 通过核对的那几条结论（test_passed / registered / usable） */
  claims: string[];
}

/** 把「核对结论」这个形状的值归一化；形状不对一律当作「没有」。 */
function normalizeVerification(value: unknown): VerifiedFact | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  if (raw.accepted !== true) return null;
  const basis = typeof raw.basis === "string" ? raw.basis : "";
  const claims = Array.isArray(raw.claims) ? raw.claims.map((c) => String(c)) : [];
  return { basis, claims };
}

/**
 * 历史 assistant 行的 `raw`（JSON 字符串）→ 核对结论 + 系统核对注记。
 *
 * 契约 K2.3：raw.annotation 是注记的**权威字段**（后端 turn_orchestrator.verification_raw
 * 与 verified 一起落库）；legacy 旧记录可能把注记内联在正文末尾。解析失败 / 字段缺失
 * 一律当作「没有」—— 正常恢复正文，绝不制造失败或「未验证」提醒。
 */
function parseAssistantRaw(raw?: string | null): {
  annotation: string | null;
  verified: VerifiedFact | null;
} {
  if (!raw) return { annotation: null, verified: null };
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown> | null;
    if (!parsed || typeof parsed !== "object") return { annotation: null, verified: null };
    const note = parsed.annotation;
    const annotation = typeof note === "string" && note.trim() ? note.trim() : null;
    return { annotation, verified: normalizeVerification(parsed.verified) };
  } catch {
    return { annotation: null, verified: null };
  }
}

/**
 * 后端「系统核对」事实注记的起始标记（backend core/turn_facts.py::ANNOTATION_HEADER）。
 *
 * 旧形态里这段注记被拼进 `TURN_END.final_content` 的末尾；新形态会走独立字段。
 * 两种形态前端都认：独立字段优先，内嵌的按这个标记切出来，**只保留一份**。
 */
export const SYSTEM_ANNOTATION_HEADER = "—— 系统核对（后端事实，不是模型的说法）：";

/**
 * 把 final_content 切成「模型正文」与「系统核对注记」；没有注记时原样返回。
 *
 * 渲染层（MessageItem）也用它：注记要在**独立「系统事实」区域**显示，
 * 不能混进正文的 Markdown（契约 §七 C1：正文只出现一次、不重启打字动画）。
 */
export function splitSystemAnnotation(text: string): { body: string; annotation: string | null } {
  const raw = String(text ?? "");
  const idx = raw.indexOf(SYSTEM_ANNOTATION_HEADER);
  if (idx < 0) return { body: raw, annotation: null };
  const body = raw.slice(0, idx).replace(/\s+$/, "");
  const annotation = raw.slice(idx).trim();
  return { body, annotation: annotation || null };
}

/** 注记统一带上标记（独立字段没带时补上），保证它在界面上明确是「系统事实」。 */
function labelSystemAnnotation(note: string): string {
  const trimmed = String(note ?? "").trim();
  if (!trimmed) return "";
  return trimmed.startsWith(SYSTEM_ANNOTATION_HEADER)
    ? trimmed
    : `${SYSTEM_ANNOTATION_HEADER}\n${trimmed}`;
}

/** 把注记并入已有回答（同一条消息，正文不复制）；已经包含同一段注记时不重复追加。 */
function appendSystemAnnotation(content: string, note: string): string {
  const labeled = labelSystemAnnotation(note);
  if (!labeled) return content;
  const current = String(content ?? "");
  if (current.includes(labeled)) return current;
  const base = current.replace(/\s+$/, "");
  return base ? `${base}\n\n${labeled}` : labeled;
}


/**
 * 一份工具执行事实（`/api/runtime/state.tools`：活工具 + 最近结束的工具）。
 *
 * 身份是 `tool_call_id`（同一个工具名可能在一轮里被调用多次），
 * `turn_id` 用于跨轮一致性校验 —— 别的 Turn 的调用不得改到本轮的卡片上。
 */
export interface ToolExecutionSnapshot {
  turn_id?: string | null;
  tool_call_id: string;
  tool_name?: string;
  status: ToolStatus;
  started_at?: string | null;
  ended_at?: string | null;
  error_summary?: string | null;
}

/**
 * 内部循环（子任务等）的 turn_id 前缀：它们的工具明细不属于主对话。
 * 产品上 Subagent 的最小显示单位是「独立任务」，本轮不扩大这个范围。
 */
function isInternalToolTurn(turnId: unknown): boolean {
  return typeof turnId === "string" && turnId.startsWith("subagent:");
}

/**
 * 工具参数 → 可读文本。
 *
 * 取全文接口给的是原样 JSON（已打码）；对象就缩进格式化，字符串直接显示，
 * 空值不编造内容。
 */
function formatToolArguments(args: unknown): string {
  if (args === null || args === undefined) return "";
  if (typeof args === "string") return args;
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return String(args);
  }
}

/**
 * 从发送失败里取出「附件没附上」的结构化信息（契约 §1.2）。
 *
 * 后端在 rejected 非空时返回结构化失败（detail 对象里带 rejected 数组）。
 * 拿不到这个形状就返回 null —— 普通失败绝不伪造成附件原因。
 */
function attachmentRejectionFrom(err: unknown): {
  message: string;
  rejected: { id: string; reason: string }[];
} | null {
  const body = (err as { body?: unknown } | null)?.body;
  if (!body || typeof body !== "object") return null;
  const detail = (body as { detail?: unknown }).detail;
  const source =
    detail && typeof detail === "object"
      ? (detail as Record<string, unknown>)
      : (body as Record<string, unknown>);
  const raw = source.rejected;
  if (!Array.isArray(raw) || !raw.length) return null;
  const rejected: { id: string; reason: string }[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const row = item as Record<string, unknown>;
    const id = String(row.id ?? "").trim();
    if (!id) continue;
    rejected.push({ id, reason: String(row.reason ?? "没有附上") });
  }
  if (!rejected.length) return null;
  const text =
    typeof source.message === "string" && source.message.trim()
      ? source.message.trim()
      : `有 ${rejected.length} 个附件没有附上`;
  return { message: text, rejected };
}

/** 高影响知识候选（对话内确认卡）。 */
export interface KnowledgeCandidate {
  knowledgeId: string;
  category: string;
  content: string;
  reason?: string;
}

/** 候选卡自己的状态：保存 / 修改 / 忽略都要有进行中、成功、失败。 */
export type CandidateState = "idle" | "busy" | "ok" | "failed";

/**
 * 全局状态只表达「整体情况」，不暴露内部事件名（spec 第 36~38 条）：
 * 正在处理 / 正在使用工具 / 等待确认 / 正在处理独立任务 / 正在整理独立任务的结果。
 */
export type Activity =
  | "idle"
  | "waiting"
  | "generating"
  | "tool"
  | "approval"
  | "subagent"
  | "notify";

/**
 * 本对话 pending 话题申请的最小只读视图。
 *
 * 只借统一队列的稳定身份（key），不复制 payload、不缓存申请正文 ——
 * 等待状态与入口都由 unifiedApprovals 的真身决定，处理完自然消失。
 */
export interface TopicApplicationPendingView {
  key: string;
  /** 这条申请的 approval_id（后端身份，失效/提交都按它定位）。 */
  approvalId: string;
  /** 稳定操作身份（P1-05：payload.operation_id；旧后端为空串）。 */
  operationId: string;
  /** 这条申请属于哪一轮（TOPIC_PHASE 按它归属）。 */
  turnId: string | null;
}

/**
 * 本轮话题处理阶段（唯一来源：后端 TOPIC_PHASE 事件，值等于
 * `topic_operation.TopicPhase` 的小写字符串）。
 *
 * 前端只消费、不自行推进；没有阶段事件（旧后端 / 本轮无话题动作）时保持 null，
 * 界面不渲染阶段行、也不隐藏既有的流式正文。
 */
export type TopicPhase =
  | "decision_open"
  | "awaiting_confirmation"
  | "executing"
  | "context_preparing"
  | "answerable"
  | "recoverable_failure";

const TOPIC_PHASES: ReadonlySet<string> = new Set<string>([
  "decision_open",
  "awaiting_confirmation",
  "executing",
  "context_preparing",
  "answerable",
  "recoverable_failure",
]);

/**
 * 阶段序：只前进不后退（旧 / 乱序事件的阶段序更小 → 丢弃）。
 * recoverable_failure 与 context_preparing 同级：失败发生在准备之后，恢复重试可以再前进。
 */
const TOPIC_PHASE_RANK: Record<TopicPhase, number> = {
  decision_open: 0,
  awaiting_confirmation: 1,
  executing: 2,
  context_preparing: 3,
  recoverable_failure: 3,
  answerable: 4,
};

/** 本轮上下文准备失败后的恢复事实（TOPIC_PHASE.recovery；界面只呈现，不伪造）。 */
export interface TopicAnswerRecovery {
  /** 后端恢复记录 id（retry-answer 的路径参数）。 */
  recordId: string;
  /** 后端给的真实原因（缺失时界面不编造细节）。 */
  message: string;
  /** 是否值得重试：有 record_id 且后端没有明确说不可重试。 */
  retryable: boolean;
}

/** TOPIC_PHASE.phase → 认识的阶段；未知值返回 null（不改状态、不猜）。 */
export function normalizeTopicPhase(value: unknown): TopicPhase | null {
  const phase = typeof value === "string" ? value.trim().toLowerCase() : "";
  return TOPIC_PHASES.has(phase) ? (phase as TopicPhase) : null;
}

/** TOPIC_PHASE.recovery → 恢复事实；没有 record_id 时 retryable=false（没有可重试的凭据）。 */
export function normalizeTopicRecovery(raw: unknown): TopicAnswerRecovery | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const recordId = String(record.record_id ?? record.recordId ?? "").trim();
  const message = String(record.message ?? "").trim();
  return {
    recordId,
    message,
    retryable: record.retryable !== false && Boolean(recordId),
  };
}

/**
 * 话题申请批准后的一次性草稿跟随（F12）。
 *
 * 身份绑定：`operation_id + param_version + turn_id + 原话题/片段 + 草稿版本`。
 * 只有本次话题操作的**权威成功结果**（ANCHOR.origin=topic_operation 且 operation_id
 * 与武装时一致）才允许迁移一次；目标未知（create）时 expectedTargetTopicId 为 null ——
 * 这是「待关联」而不是通配：任何手动导航都不得据此搬草稿。
 */
export interface TopicDraftFollow {
  /** 稳定操作身份（权威 ANCHOR 必须带同一个 operation_id）。 */
  operationId: string;
  /**
   * 这条跟随来自哪一次审批确认（F12：用户弹窗里改名后确认，param_version 会推进，
   * 但 approval_id 不变 —— 同一次确认仍应迁移草稿）。缺失 null（旧后端/旧事件）。
   */
  approvalId: string | null;
  /** 参数版本（非审批路径的匹配依据；approval_id 双方一致时不再要求它相等）。 */
  paramVersion: number | null;
  /** 这条操作属于哪一轮。 */
  turnId: string;
  kind: "topic_switch" | "topic_create";
  /** switch 的预期目标（只用于核对展示；create 未知为 null，绝不当作通配）。 */
  expectedTargetTopicId: string | null;
  /** 原话题 / 原片段（操作起点身份）。 */
  fromTopicId: string | null;
  fromFragmentId: string | null;
  /** 武装时的草稿版本（草稿保存器的单调序号）。 */
  draftSeq: number;
  /** 武装时的草稿正文（迁移前复核「仍是同一份待迁移草稿」）。 */
  draftText: string;
  /** 已收到过本次操作的权威结果（无论是否迁移成功都只处理一次）。 */
  consumed: boolean;
  /** 已见的最新权威事件 seq（旧 / 重复事件不迁移、不提前消费）。 */
  lastSeq: number | null;
}

/**
 * R2：当前位置事实（前端只消费后端权威位置，不另造位置权威）。
 *
 * `navVersion` 是主序（后端 navigation_version 单调版本）；只有读不到版本时
 * （旧后端 / 快照缺字段）才退回 `instanceId + seq` 兜底 —— seq 是进程内序号，
 * 跨重启会归零，所以只在同一实例内比较。
 */
export interface TopicPositionFacts {
  topicId: string;
  fragmentId: string | null;
  historic: boolean;
  /** 导航**决定**版本（只用于兼容旧后端；新后端的独立排序键是 positionVersion）。 */
  navVersion: number | null;
  /** R16：完整位置状态版本（契约 §3.2；旧后端没有为 null）。 */
  positionVersion: number | null;
  /** R16：数据库身份（契约 §3.1；旧后端没有为 null）。 */
  positionIdentity: string | null;
  /** R16：待接续意图（与位置同源，禁止分别读取后拼接）。 */
  pendingIntentId: string | null;
  pendingIntentVersion: number | null;
  pendingSourceFragmentId: string | null;
  pendingSourceTitle: string | null;
  /** 采用这条事实时的后端实例身份（null = 旧后端没有实例字段）。 */
  instanceId: string | null;
  /** 进程内事件序号（仅同实例可比；旧后端没有为 null）。 */
  seq: number | null;
  /** 最近一次写入来源：权威快照 / 实时位置事件 / 导航命令结果。 */
  source: PositionAcceptSource;
}

/** R16：完整位置状态的接受来源（契约 §7.1 / §14.3）。 */
export type PositionAcceptSource = "anchor" | "snapshot" | "command";

/** R16：acceptPositionState 的冻结返回（契约 §14.3；adopted 是布尔字段，不是 reason）。 */
export interface PositionStateAcceptance {
  accepted: boolean;
  /** 冻结 reason 码：baseline / new_position_state / new_position_identity / idempotent /
   * stale_position_state / stale_position_identity / same_version_conflict / no_input /
   * no_topic / legacy_nav_order（旧后端兼容路径）。 */
  reason: string;
  idempotent: boolean;
  conflicted: boolean;
  adopted: boolean;
}

/** R16：同版本内容冲突的可观察事实（契约 §7.2；只记录，不猜测、不合并）。 */
export interface PositionStateConflict {
  at: number;
  source: PositionAcceptSource;
  local: Record<string, unknown>;
  incoming: Record<string, unknown>;
}

/** R16：手动导航输入（显式身份与依据在 store 内生成，见 services/api.ts）。 */
export interface ManualNavigationInput {
  kind: "enter_topic" | "continue_from_history";
  topicId: string;
  fragmentId?: string | null;
  historic?: boolean;
}

/**
 * R17-C（契约 §2.3）：本地「已登记、尚未落实」的接续选择。
 *
 * `intentVersion` 是取消命令的目标版本（后端 pending_intent_version）；
 * 类型上保持可选只是为兼容旧测试里的直接赋值（运行时内部写入点一律显式给出
 * `number | null`，读取方用 `?? null` 归一）。
 */
export interface PendingContinuation {
  intentId: string;
  sourceTitle: string | null;
  intentVersion?: number | null;
}

/**
 * R17-C（契约 §2.3）：取消接续命令的冻结结果。
 *
 * * `ok` = `commandSucceeded && stateAdopted`（兼容旧调用方的布尔语义）；
 * * `commandSucceeded` = 服务端命令是否成功（含重放）；
 * * `stateAdopted` = 响应所带 position 是否被 acceptPositionState 整份接受；
 * * `code` / `error` = 结构化拒绝码 / 可读原因（成功为 null）。
 */
export interface CancelContinuationResult {
  ok: boolean;
  commandSucceeded: boolean;
  stateAdopted: boolean;
  code: string | null;
  error: string | null;
}

/** R16：手动导航的冻结结果（不伪造成功；失败带结构化 code 与可读原因）。 */
export interface ManualNavigationResult {
  ok: boolean;
  accepted: boolean;
  code: string | null;
  error: string | null;
}

/** R2：位置事件接受结果（E/F 独立断言 accepted / reason / migrated）。 */
export interface TopicPositionAcceptResult {
  accepted: boolean;
  /** 接受 / 拒绝原因（契约 §4.3 冻结字符串）。 */
  reason: string;
  /** 本次接受是否真的迁移了一次草稿（只有权威话题操作成功结果可能为 true）。 */
  migrated: boolean;
}

/**
 * R2：位置事件输入（契约 §4.3）。
 *
 * 同时接受 camelCase（契约冻结的字段名）与 ANCHOR 事件的 snake_case 原文：
 * 事件层可以直接把事件 data 传进来，独立验证者也可以按冻结接口直接调用。
 */
export interface TopicPositionEventInput {
  topicId?: string | null;
  topic_id?: string | null;
  fragmentId?: string | null;
  fragment_id?: string | null;
  fragmentTitle?: string | null;
  fragment_title?: string | null;
  topicName?: string | null;
  topic_name?: string | null;
  historic?: boolean | null;
  navVersion?: number | null;
  nav_version?: number | null;
  instanceId?: string | null;
  instance_id?: string | null;
  seq?: number | null;
  origin?: string | null;
  operationId?: string | null;
  operation_id?: string | null;
  approvalId?: string | null;
  approval_id?: string | null;
  paramVersion?: number | null;
  param_version?: number | null;
  turnId?: string | null;
  turn_id?: string | null;
  pendingIntentId?: string | null;
  pending_intent_id?: string | null;
  pendingIntentVersion?: number | null;
  pending_intent_version?: number | null;
  pendingSourceFragmentId?: string | null;
  pending_source_fragment_id?: string | null;
  pendingSourceTitle?: string | null;
  pending_source_title?: string | null;
}

/** `/api/runtime/state` 的权威 anchor 快照（契约 §4.2(b)；旧后端可能没有该字段）。 */
export interface RuntimeAnchorSnapshot {
  topic_id?: string | null;
  topic_name?: string | null;
  fragment_id?: string | null;
  fragment_title?: string | null;
  historic?: boolean | null;
  nav_version?: number | null;
  /** R16：完整位置状态版本（新后端的 anchor = §3.1 position wire）。 */
  position_version?: number | null;
  /** R16：数据库身份（新后端 anchor 携带；旧后端没有）。 */
  position_identity?: string | null;
  pending_intent_id?: string | null;
  pending_intent_version?: number | null;
  pending_source_fragment_id?: string | null;
  pending_source_title?: string | null;
}

/** R2：读取位置事件字段（camelCase 优先，兼容 ANCHOR 事件原文的 snake_case）。 */
function readTopicPositionField(
  input: Record<string, unknown>,
  camel: string,
  snake: string,
): unknown {
  const camelValue = input[camel];
  return camelValue !== undefined ? camelValue : input[snake];
}

/** R2：整数归一（非数字 / 非有限值如实 null，不猜）。 */
function normalizePositionInt(raw: unknown): number | null {
  return typeof raw === "number" && Number.isFinite(raw) ? Math.trunc(raw) : null;
}

/** R2：id 归一（去空白；空串如实 null）。 */
function normalizePositionId(raw: unknown): string | null {
  const id = String(raw ?? "").trim();
  return id || null;
}

/**
 * R16：一次完整位置状态的规范化读取（契约 §3.1 / §14.3）。
 *
 * 输入可以是 §3.1 position wire 本身，也可以是带着嵌套 `position` 的宿主对象
 * （ANCHOR 事件 / 导航 HTTP 结果）：**优先用嵌套的整份 position**（I02 同源），
 * 宿主对象只补充命令身份等因果字段。
 */
interface NormalizedPositionState {
  topicId: string | null;
  topicName: string | null;
  fragmentId: string | null;
  fragmentTitle: string | null;
  historic: boolean;
  pendingIntentId: string | null;
  pendingIntentVersion: number | null;
  pendingSourceFragmentId: string | null;
  pendingSourceTitle: string | null;
  navVersion: number | null;
  positionVersion: number | null;
  positionIdentity: string | null;
  instanceId: string | null;
  seq: number | null;
  origin: string;
  operationId: string | null;
  approvalId: string | null;
  paramVersion: number | null;
  turnId: string | null;
  commandId: string | null;
  changed: boolean | null;
  replay: boolean | null;
  conflict: boolean | null;
}

function readWholePositionState(input: Record<string, unknown>): NormalizedPositionState {
  const nestedRaw = input.position;
  const nested =
    nestedRaw && typeof nestedRaw === "object" && !Array.isArray(nestedRaw)
      ? (nestedRaw as Record<string, unknown>)
      : null;
  /** 位置事实只从「整份状态」读：有嵌套就用嵌套，否则宿主对象本身就是整份状态。 */
  const stateField = (camel: string, snake: string): unknown =>
    nested ? readTopicPositionField(nested, camel, snake) : readTopicPositionField(input, camel, snake);
  /** 因果 / 命令身份字段优先取宿主对象（事件 / HTTP 结果把它们放在外层）。 */
  const metaField = (camel: string, snake: string): unknown => {
    const outer = readTopicPositionField(input, camel, snake);
    if (outer !== undefined) return outer;
    if (nested) return readTopicPositionField(nested, camel, snake);
    return undefined;
  };
  const optionalText = (raw: unknown): string | null =>
    raw === undefined || raw === null ? null : String(raw);
  const optionalBool = (raw: unknown): boolean | null =>
    typeof raw === "boolean" ? raw : null;
  return {
    topicId: normalizePositionId(stateField("topicId", "topic_id")),
    topicName: optionalText(stateField("topicName", "topic_name")),
    fragmentId: normalizePositionId(stateField("fragmentId", "fragment_id")),
    fragmentTitle: optionalText(stateField("fragmentTitle", "fragment_title")),
    historic: Boolean(stateField("historic", "historic")),
    pendingIntentId: normalizePositionId(stateField("pendingIntentId", "pending_intent_id")),
    pendingIntentVersion: normalizePositionInt(
      stateField("pendingIntentVersion", "pending_intent_version"),
    ),
    pendingSourceFragmentId: normalizePositionId(
      stateField("pendingSourceFragmentId", "pending_source_fragment_id"),
    ),
    pendingSourceTitle: optionalText(stateField("pendingSourceTitle", "pending_source_title")),
    navVersion: normalizePositionInt(stateField("navVersion", "nav_version")),
    positionVersion: normalizePositionInt(stateField("positionVersion", "position_version")),
    positionIdentity: normalizePositionId(stateField("positionIdentity", "position_identity")),
    instanceId: normalizePositionId(metaField("instanceId", "instance_id")),
    seq: normalizePositionInt(metaField("seq", "seq")),
    origin: String(metaField("origin", "origin") ?? "").trim(),
    operationId: normalizePositionId(metaField("operationId", "operation_id")),
    approvalId: normalizePositionId(metaField("approvalId", "approval_id")),
    paramVersion: normalizePositionInt(metaField("paramVersion", "param_version")),
    turnId: normalizePositionId(metaField("turnId", "turn_id")),
    commandId: normalizePositionId(metaField("commandId", "command_id")),
    changed: optionalBool(metaField("changed", "changed")),
    replay: optionalBool(metaField("replay", "replay")),
    conflict: optionalBool(metaField("conflict", "conflict")),
  };
}

/**
 * R16：同版本是否「同内容」的精确比较（契约 §14.3）。
 *
 * 只比较位置/历史/pending/导航版本；**排除**派生展示标题、instance_id、seq 与两类版本号本身。
 */
function positionContentSignature(state: {
  topicId: string | null;
  fragmentId: string | null;
  historic: boolean;
  pendingIntentId: string | null;
  pendingIntentVersion: number | null;
  pendingSourceFragmentId: string | null;
  navVersion: number | null;
}): string {
  return JSON.stringify([
    state.topicId ?? null,
    state.fragmentId ?? null,
    Boolean(state.historic),
    state.pendingIntentId ?? null,
    state.pendingIntentVersion ?? null,
    state.pendingSourceFragmentId ?? null,
    state.navVersion ?? null,
  ]);
}

/** R16：冲突事实的可观察视图（包含两版内容与来源；不用于任何判定）。 */
function positionStateDebugView(state: {
  topicId: string | null;
  fragmentId: string | null;
  historic: boolean;
  pendingIntentId: string | null;
  pendingIntentVersion: number | null;
  pendingSourceFragmentId: string | null;
  pendingSourceTitle: string | null;
  navVersion: number | null;
  positionVersion: number | null;
  positionIdentity: string | null;
}): Record<string, unknown> {
  return {
    topicId: state.topicId,
    fragmentId: state.fragmentId,
    historic: state.historic,
    pendingIntentId: state.pendingIntentId,
    pendingIntentVersion: state.pendingIntentVersion,
    pendingSourceFragmentId: state.pendingSourceFragmentId,
    pendingSourceTitle: state.pendingSourceTitle,
    navVersion: state.navVersion,
    positionVersion: state.positionVersion,
    positionIdentity: state.positionIdentity,
  };
}

/** R16：草稿跟随的独立幂等消费身份 `follow:<operation_id>:<param_version|approval_id>`。 */
function draftFollowConsumptionKey(
  operationId: string,
  paramVersion: number | null,
  approvalId: string | null,
): string {
  const suffix = paramVersion !== null ? String(paramVersion) : (approvalId ?? "");
  return `follow:${operationId}:${suffix}`;
}

/** R16：从 command_id（== identity_key）推导工具操作身份（`operation:<opID>:<pv>`）。 */
function operationIdFromCommandId(commandId: string | null): string | null {
  if (!commandId || !commandId.startsWith("operation:")) return null;
  const rest = commandId.slice("operation:".length);
  const lastColon = rest.lastIndexOf(":");
  const operationId = lastColon > 0 ? rest.slice(0, lastColon) : rest;
  return operationId || null;
}

/** R16：一次真实导航动作的请求身份（UUID；契约 §5 / §14.2）。 */
function newNavigationRequestId(): string {
  const cryptoApi = globalThis.crypto as { randomUUID?: () => string } | undefined;
  if (cryptoApi && typeof cryptoApi.randomUUID === "function") return cryptoApi.randomUUID();
  return `nav-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/**
 * R17-C（契约 §2.3）：从取消命令的响应/失败体里取整份 position wire。
 *
 * 只有响应真的带了 position 才进入唯一接受入口；没有 position 只允许旧后端
 * （兼容路径见 session.cancelPendingContinuation 内注释）。
 */
function cancelResponsePosition(source: unknown): Record<string, unknown> | null {
  if (!source || typeof source !== "object" || Array.isArray(source)) return null;
  const raw = (source as Record<string, unknown>).position;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  return raw as Record<string, unknown>;
}

/**
 * 一条**持久**话题回答恢复事项（F04：独立于活动轮次）。
 *
 * 来源：`GET /api/recovery/records`（kind=topic_answer_recovery，权威清单）与
 * `TOPIC_PHASE.recoverable_failure` 事件种子（清单到达前也能看到入口）。
 * 活动轮次阶段（topicStage）与它分开：轮结束只收口活动阶段，不删除这里的未完成事项。
 */
export interface TopicRecoveryItem {
  recordId: string;
  /** 后端给的真实失败说明（不编造）。 */
  message: string;
  retryable: boolean;
  /** 后端持久状态原文（pending / …）。 */
  status: string;
  /** 后端状态分类（answer_pending / answer_in_progress / …）。 */
  stateClass: string;
  failedStage: string;
  turnId: string | null;
  topicId: string | null;
  operationId: string | null;
  createdAt: string | null;
  updatedAt: string | null;
  attemptCount: number | null;
  lastError: string | null;
  source: "listing" | "event";
  /** 事件种子的本地登记序号（只用于「权威清单里没有它」的竞态判定，不展示）。 */
  seededSeq?: number;
}

/**
 * 工具创建流程用到的工具名。
 *
 * 这些调用**不再各出一张普通工具卡**：它们的进度由 `TOOL_CREATE_STATUS` 汇总成
 * 同一张创建卡（spec 第 24 条：不要「创建卡 → 测试卡 → 审批卡 → 成功卡」一串卡）。
 * 失败时会把「创建没有完成：<原因>」写回创建卡，信息不会丢。
 */
const TOOL_CREATION_TOOLS = new Set([
  "create_tool",
  "dev_list_files",
  "dev_read_file",
  "dev_write_file",
  "dev_run_tests",
  "dev_submit_tool",
]);

/**
 * 历史读取状态。
 * 「没有历史」和「读不到历史」是完全不同的产品状态，不能都表现为空列表。
 */
export interface HistoryState {
  status: "idle" | "loading" | "ready" | "error";
  error: string | null;
}

/**
 * 首屏加载的历史条数。
 *
 * 进入 Topic 不再一次读全部历史：消息体积（尤其是长回答）会随使用时间增长，
 * 后端读取、JSON 大小、前端解析与内存都会线性恶化。最近一页足以支撑继续对话。
 */
export const HISTORY_PAGE_SIZE = 200;

// -- 可恢复记录收件箱（A01 + A03）-----------------------------------------

/** 一次收件箱动作的结果：界面据此就地说明「成功了」还是「为什么没成功」。 */
export interface RecoveryOutcome {
  ok: boolean;
  message: string;
}

/** 后端 `RecoveryRecord.status` 的中文说法；认不出的照原样显示，不编。 */
const STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  running: "执行中",
  interrupted: "上次没有执行完",
  pending: "等待执行",
  claimed: "已被接手",
  done: "已完成",
  failed: "已失败",
  cancelled: "已取消",
};

/**
 * 服务端没给 `actions` 时的兜底（例如接的是旧后端）。
 *
 * 兜底**只允许**对唯一一种精确状态生成可点动作：`ready`（已确认可恢复）。
 * 其余状态一律给出禁用按钮 + 一句「为什么现在动不了」—— 界面上绝不能出现
 * 一个点了没效果的按钮，也不能凭 `owner_state === 'unknown'` 就当成「已死」。
 */
function fallbackActions(stateClass: string): RecoveryActionView[] {
  if (stateClass === "ready") {
    return [
      { id: "continue", label: "继续发送这条", enabled: true, reason: "" },
      { id: "ignore", label: "忽略", enabled: true, reason: "" },
    ];
  }
  const reason = stateClass === "orphaned_claim"
    ? "这条记录的重发关系没有写成，先要修好才能继续"
    : stateClass === "derived_stale" || stateClass === "derived_legacy"
      ? "后台任务的归属已经不可用，需要重新排队"
      : stateClass === "legacy_unowned"
        ? "这是升级前留下的记录，没有任何归属信息"
        : "无法确认上次的写入者是否已停止，暂时不能直接动它";
  return [{ id: "continue", label: "暂时不能继续", enabled: false, reason }];
}

/** 记录自己带来的原因原文；为空时不编造，只说状态本身。 */
function statusLabelOf(record: RecoveryRecordView): string {
  const status = (record.status || "").trim();
  if (!status) return "状态未知";
  return STATUS_LABELS[status] ?? status;
}

/**
 * 「为什么现在动不了」的一句话。
 *
 * 优先用服务端给的 `owner_note`（它知道真实归属），其次用记录里的 reason 原文，
 * 再退回状态本身 —— 三层都不含猜测：`unknown` 永远不说成「已停止」。
 */
export function recoveryReasonOf(record: RecoveryRecordView): string {
  const note = (record.owner_note || "").trim();
  if (note) return note;
  const reason = (record.reason || "").trim();
  if (reason) return reason;
  return `这条记录停留在「${statusLabelOf(record)}」`;
}

/** 服务端给的动作按钮文案；缺 label 时用一句能看懂的中文兜底。 */
export function recoveryActionLabel(actionId: string, label?: string): string {
  const text = (label || "").trim();
  if (text) return text;
  if (actionId === "continue") return "继续发送这条";
  if (actionId === "repair") return "修好这条记录";
  if (actionId === "ignore") return "忽略";
  if (actionId === "requeue") return "重新排队";
  if (actionId === "confirm_stopped") return "确认旧执行者已停止";
  if (actionId === "retry_answer" || actionId === "retry_topic_answer") return "重试回答";
  return "处理";
}

/**
 * 「修好」之后本地就地得到的形状（不靠刷新）。
 *
 * 修复的语义是「回到可继续 / 可忽略」：状态原文回到 `interrupted`，
 * 归属变成「本实例」，动作换成继续 / 忽略。它仍然需要用户明确点一下 ——
 * 修复本身绝不自动重发。
 */
function repairedRecord(record: RecoveryRecordView): RecoveryRecordView {
  return {
    ...record,
    kind: record.kind === "derived_task" ? "derived_task" : "user_turn",
    state_class: "ready",
    status: record.kind === "derived_task" ? "pending" : "interrupted",
    owner_state: "alive",
    owner_note: "",
    actions: [
      { id: "continue", label: "继续发送这条", enabled: true, reason: "" },
      { id: "ignore", label: "忽略", enabled: true, reason: "" },
    ],
  };
}

/**
 * 首屏那行汇总：只说数量，**不替用户点**任何东西。
 *
 * 「继续」是用户明确决定的动作（进程退出可能正是他的意思），所以这里
 * 只报告「有几条需要你决定」，绝不自动重发。
 */
function recoveryInboxSummary(records: RecoveryRecordView[]): string {
  if (!records.length) return "";
  return records.length === 1
    ? "上次有一条记录需要你决定：继续还是忽略"
    : `上次有 ${records.length} 条记录需要你决定：继续还是忽略`;
}

/* ── F04：持久话题回答恢复事项（独立于活动轮次）────────────────────── */

/** 这些状态说明这条恢复事项已经有权威结局：不再算未完成。 */
const TOPIC_RECOVERY_DONE_STATUSES: ReadonlySet<string> = new Set([
  "answered",
  "done",
  "completed",
  "cancelled",
  "canceled",
  "ignored",
  "dismissed",
  "expired",
]);

function isTopicRecoveryDoneStatus(status: string): boolean {
  return TOPIC_RECOVERY_DONE_STATUSES.has(String(status ?? "").trim().toLowerCase());
}

/** 版本比较用的时间戳（后端 ISO；解析不了按 0，不猜）。 */
function topicRecoveryTimeOf(item: TopicRecoveryItem): number {
  const raw = item.updatedAt || item.createdAt || "";
  const at = raw ? Date.parse(raw) : NaN;
  return Number.isFinite(at) ? at : 0;
}

/**
 * 两条同 record_id 的恢复事实谁更新。
 *
 * 返回 >0 表示 a 更新。规则：权威清单优先于事件种子；同源比较 updated_at，
 * 再比较 attempt_count（后端每次重试都会推进），最后保留现有（返回 0）。
 */
function compareTopicRecoveryItem(a: TopicRecoveryItem, b: TopicRecoveryItem): number {
  const sourceRank = (item: TopicRecoveryItem): number => (item.source === "listing" ? 1 : 0);
  if (sourceRank(a) !== sourceRank(b)) return sourceRank(a) - sourceRank(b);
  const timeA = topicRecoveryTimeOf(a);
  const timeB = topicRecoveryTimeOf(b);
  if (timeA !== timeB) return timeA - timeB;
  const attemptsA = a.attemptCount ?? 0;
  const attemptsB = b.attemptCount ?? 0;
  if (attemptsA !== attemptsB) return attemptsA - attemptsB;
  return 0;
}

/** 持久清单里的一条记录 → 话题恢复事项（不是 topic_answer_recovery 时返回 null）。 */
function topicRecoveryItemFromRecord(record: RecoveryRecordView): TopicRecoveryItem | null {
  const recordId = String(record?.record_id ?? "").trim();
  if (!recordId) return null;
  if (String(record.kind ?? "") !== "topic_answer_recovery") return null;
  const actions = Array.isArray(record.actions) ? record.actions : [];
  const retryAction = actions.find((action) => action.id === "retry_answer") ?? null;
  const status = String(record.status ?? "").trim();
  const stateClass = String(record.state_class ?? "").trim();
  const retryable =
    record.retryable === true
      ? true
      : record.retryable === false
        ? false
        : retryAction
          ? retryAction.enabled !== false
          : stateClass === "answer_pending";
  return {
    recordId,
    message: String(record.message ?? "").trim(),
    retryable,
    status,
    stateClass,
    failedStage: String(record.failed_stage ?? record.reason ?? "").trim(),
    turnId: String(record.turn_id ?? "").trim() || null,
    topicId: String(record.topic_id ?? "").trim() || null,
    operationId: String(record.operation_id ?? "").trim() || null,
    createdAt: String(record.created_at ?? "").trim() || null,
    updatedAt: String(record.updated_at ?? "").trim() || null,
    attemptCount: typeof record.attempt_count === "number" ? record.attempt_count : null,
    lastError: String(record.last_error ?? "").trim() || null,
    source: "listing",
  };
}

/**
 * `/api/runtime/state` 里的 `orphaned_turns`（与 `interrupted_turns` 同形状）
 * → 收件箱里的一条记录。
 *
 * 这类记录的精确状态是「抢占过、但没有写成任何后继」：唯一有意义的动作是
 * **修好它**（修好之后才谈得上继续 / 忽略）。这里不生成可点的「继续」，
 * 否则用户会点到一个注定 409 的按钮。
 */
function orphanedTurnToRecord(turn: InterruptedTurn): RecoveryRecordView {
  const updatedAt = String(turn.ended_at || turn.updated_at || "");
  return {
    record_id: String(turn.turn_id ?? ""),
    kind: "user_turn",
    state_class: "orphaned_claim",
    status: String(turn.status ?? "interrupted"),
    message: turn.message ?? null,
    topic_id: turn.topic_id ?? null,
    reason: turn.reason ?? null,
    created_at: String(turn.created_at ?? ""),
    updated_at: updatedAt || null,
    owner_instance_id: null,
    owner_state: "unknown",
    owner_note: (turn.reason_text || "").trim() || "这条记录的重发关系没有写成，需要先修好",
    claim_generation: null,
    attempts: null,
    last_error: null,
    actions: [
      {
        id: "repair",
        label: "修好这条记录",
        enabled: true,
        reason: "",
      },
      {
        id: "continue",
        label: "继续发送这条",
        enabled: false,
        reason: "需要先修好这条记录的重发关系",
      },
    ],
  };
}


/**
 * 一次附件读取失败时的**用户安全事实**（后端 TOOL_END 的 file_read 字段）。
 *
 * 只放可以直接展示给用户的内容：哪个附件、为什么没读到、下一步可以怎么做、
 * 以及按需展开的诊断。模型内部指令不进这里，也绝不作为默认文案。
 * 旧事件 / 旧记录没有这个对象（undefined），界面按 code/category 回退。
 */
export interface ToolFileReadFact {
  attachmentId: string;
  name: string;
  reason: string;
  nextStep: string;
  diagnostic: string;
}

/** 一条消息携带的卡片引用摘要（R29 契约 §3.3；只带显示所需字段，不带正文/路径）。 */
export interface MessageCardRef {
  refId: string;
  archiveId: string;
  cardId: string;
  version: number;
  title: string;
  kind: string;
  availability: "readable" | "retryable" | "cleaned";
}

export interface StreamMessage {
  id: string;
  /**
   * 消息角色。`tool` / `subagent` / `tool_creation` 都是「对话流里的卡片」，
   * 但它们是三种不同的东西：一次工具调用、一个独立任务、一条工具创建流程。
   * 用户必须能分辨（spec 第 61~65、20~31 条）。
   */
  role: "user" | "assistant" | "tool" | "subagent" | "tool_creation" | "system" | "narrative";
  content: string;
  contentType: string;
  /**
   * 意图执行记录（R2 契约 §三）：服务端对 content_type === "intent_execution" 的消息
   * 附带**展示就绪**的对象。缺省 = 普通消息；前端只依据它渲染，不按文本猜。
   */
  intentExecution?: IntentExecutionRecord;
  createdAt: string;
  toolName?: string;
  toolOk?: boolean;
  toolError?: string | null;
  /** 工具卡呈现（present_call/present_result 合并结果，缺省回退默认模板） */
  presentation?: ToolPresentation | null;
  /** 工具调用标识：TOOL_START / TOOL_END 按它更新同一张卡，不再产生第二张 */
  callId?: string;
  /** 叙事形态（role === "narrative" 时使用） */
  narrativeKind?: NarrativeKind;
  /** 这一行叙事覆盖的调用（系统给的 call_ids，用于抽屉归属） */
  narrativeCallIds?: string[];
  /** 历史抽屉内容：系统生成的调用摘要（实时轮次里为空，用工具卡） */
  narrativeCalls?: NarrativeCallRecord[];
  /** 工具正在执行（卡片显示「运行中」，而不是假装已完成） */
  toolRunning?: boolean;
  /**
   * 工具的真实状态（内部数据模型必须区分五种语义；
   * 视觉上仍复用最接近的既有状态，见 spec 第 27 条）。
   */
  toolStatus?: ToolStatus;
  /** 工具耗时（毫秒）；没有意义时（太快/未知）不显示 */
  toolDurationMs?: number;
  /**
   * TOOL_END 的稳定机器代码（例如 evidence_not_found / awaiting_user_approval）。
   * 界面用 code + category_label 生成可读结论，不从 toolError 的中文文本猜。
   * 旧数据没有这个字段（undefined = 没有结构化事实，不编造）。
   */
  toolCode?: string | null;
  /** 统一的失败类别（后端 tool_feedback.ErrorCategory 值，例如 timeout / permission） */
  toolCategory?: string | null;
  /** 类别的中文标签（后端给；只用于展示，不做逻辑判断） */
  toolCategoryLabel?: string | null;
  /** 这次失败是否值得重试（后端结构化事实；旧数据没有） */
  toolRecoverable?: boolean | null;
  /**
   * ToolResult.status 原值（completed / awaiting_approval / conflict / failed…）。
   * 与 toolStatus（成功/失败/取消的展示语义）分开：awaiting_approval 是成功调用
   * 但尚未生效，不能被 ok=true 吞掉。
   */
  toolResultStatus?: string | null;
  /**
   * TOOL_END 的 file_read 事实（真实读取失败时后端才给）：
   * 界面据此渲染「这次没读到文件内容」以及真实原因 / 下一步，不用 toolError 猜。
   * 旧事件 / 历史预览没有这个对象（null/undefined = 没有结构化事实，按 code/category 回退）。
   */
  toolFileRead?: ToolFileReadFact | null;
  /**
   * 知识提交的稳定身份（后端 fingerprint / knowledge_id，见 tools/knowledge_propose.py）。
   * 只有同一条知识的明确重试才共用这个 key；旧数据没有（undefined = 不做重试归并）。
   */
  toolKnowledgeKey?: string | null;
  /** 独立任务标识：同一 task_id 只有一张卡 */
  taskId?: string;
  /** 独立任务状态（用户可见语义：开始 / 进行中 / 已完成 / 失败） */
  taskStatus?: "queued" | "running" | "done" | "failed";
  /** 独立任务的目标（来自工具参数，拿不到就不显示，不编造） */
  taskGoal?: string;
  /** 工具创建流程标识：同一个开发工作区 = 同一张卡 */
  groupId?: string;
  /** 工具创建阶段（TOOL_CREATE_STATUS.phase） */
  createPhase?: string;
  /** 这条创建流程在造哪个工具（拿不到就先不显示） */
  createdToolName?: string;
  /**
   * 工具调用历史的记录 id（实时与历史两种卡片都有）：
   * 展开卡片时按它取参数与输出全文 —— 实时与历史走的是同一条路径。
   */
  toolRecordId?: string;
  /** 已取到全文（避免重复请求） */
  toolRecordLoaded?: boolean;
  toolRecordLoading?: boolean;
  /** 取全文失败的原因（可重试） */
  toolRecordError?: string | null;
  /** 参数（格式化后的 JSON 文本） */
  toolArgs?: string;
  /** 输出被截断（单条上限 4 万字） */
  toolTruncated?: boolean;
  /** 库里没有输出正文 */
  toolOutputMissing?: boolean;
  /** 为什么没有：'setting'（关闭了保存全文） / 'retention'（按保留期清掉） */
  toolMissingReason?: string;
  /** 工具归属的阶段（契约 §1.1：只看 stage_id；缺省 = 归入「整轮」） */
  stageId?: string | null;
  /** 这条流式正文属于哪一次模型调用（delta_id）：同一轮的多个 delta 绝不互相覆盖 */
  assistantDeltaId?: string;
  /** 已收到的最大 seq：(delta_id, seq) 单调，用它丢弃重复 / 迟到的事件 */
  assistantSeq?: number;
  /** Phase 3C（契约 §5）：流式段的不可变身份（同一段内的累积 seq 只与同身份比较）。 */
  answerId?: string | null;
  topicId?: string | null;
  deliveryEpoch?: number | null;
  /** == assistantDeltaId；仅当旧生产端只给 segment_id 时兜底使用。 */
  segmentId?: string | null;
  /** 该段来自 v2 协议时的版本标记；旧协议 / 历史消息没有。 */
  protocolVersion?: number | null;
  /** v2 段状态（streaming / sealed / complete / stopped / interrupted / failed / paused…）。 */
  segmentStatus?: string | null;
  /** 收到过身份 / base_seq 不匹配的 append：在权威快照到来前不得拼接、不得视为完成。 */
  assistantStreamGap?: boolean;
  /**
   * 这条消息是否**已经被后续增量更新过**（同一 delta_id 又来了一条累计快照）。
   *
   * 用途：打字机只用于「一次整段到达」的文本；真正的增量流式里节奏由增量本身给出，
   * DOM 必须立刻跟上 —— 否则「边生成边显示」会退化成「整段到达后还要再等一拍」。
   */
  assistantGrew?: boolean;
  /** 用户消息携带的附件 id（发送时登记的事实） */
  attachmentIds?: string[];
  /** 附件展示元数据（与 C 的 AttachmentRef 同形；拿不到就不编造名称与状态） */
  attachments?: MessageAttachment[];
  /**
   * R29：这条消息引用过的卡片历史版本（服务端 cardRefs → 内部 camelCase）。
   * 只用于渲染「卡名 · 第 N 版」胶囊；缺省 = 没有引用。
   */
  cardRefs?: MessageCardRef[];
  /**
   * 这条消息携带的多媒体读取事实（契约 §4.4）：已交付 / 抽样 / 转写 / 未支持各带原因与时间位置。
   * 缺省 = 这次没有任何媒体事实（界面什么都不显示，不编造）。
   */
  mediaFacts?: MessageMediaFact[];
  /**
   * 受理回执与界面不一致时的**事实**说明（例如「有 1 个附件没有附上：…」）。
   * 只在后端明确说「没绑上」时写：绝不出现「界面有附件、模型实际没有」。
   */
  attachmentNotice?: string;
  /** 中间助手消息（工具调用前的可见评论，区别于最终答复） */
  interim?: boolean;
  /** 后端核对通过的完成结论（有就显示「后端已核对」，没有就不显示） */
  verified?: VerifiedFact;
  /** 正在流式输出（打字机逐字）的消息；落定后为 undefined */
  streaming?: boolean;
  /** 最近一次增量到达的时间戳（毫秒）：用来按真实到达节奏驱动逐字显示 */
  deltaAt?: number;
  /** 观测到的相邻两次增量间隔（毫秒，40–400ms）：逐字显示按这个节奏走，而不是按固定字/秒估算 */
  paceMs?: number;
  /** 消息产生时所属话题名（快照，避免切换话题后显示串） */
  topicName?: string | null;
  /** 该消息所属 turn_id（SSE 事件归属） */
  turnId?: string | null;
    /** 本次会话中新产生（用于「最多一次很短的入场」；历史消息不带这个标记） */
    fresh?: boolean;
  /** 主 turn 运行中提交、等待执行的消息（TURN_START 时按 FIFO 清除） */
  queued?: boolean;
  /**
   * 提交这条消息时**捕获下来的起点身份**（M01）。
   *
   * 起点身份必须在「受理那一刻」定死：之后用户再去星球里浏览、改选片段、
   * 明确进入别的话题，都不能追溯改向这条已经提交（可能正在排队）的消息。
   * 它同时是「受理结果与提交时是否一致」的核对依据。
   */
  startIdentity?: StartIdentity;
}

/** Phase 3C（契约 §5）：同一流式段的稳定身份（可空字段按「未知 / 不提供」比较）。 */
interface AssistantStreamIdentity {
  answerId: string | null;
  topicId: string | null;
  deliveryEpoch: number | null;
  segmentId: string | null;
}

/** Phase 3C R4/R5: one legal logical-answer delivery scope (never guessed from text). */
interface FormalDeliveryScope {
  turnId: string;
  answerId: string;
  topicId: string;
  deliveryEpoch: number;
}

/** The target of an approved continuation before its new identity is observed. */
interface FormalDeliveryPending {
  turnId: string;
  topicId: string | null;
  answerId: string | null;
  deliveryEpoch: number | null;
}

type FormalDeliveryDecision = "deliver" | "calibrate" | "defer" | "reject";

function nullableText(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function nullableInt(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? Math.trunc(value) : null;
}

/** 只把「确实提供」的身份字段写进消息（null = 未提供，不冒充值）。 */
function identityFieldsOf(identity: AssistantStreamIdentity): Partial<StreamMessage> {
  return {
    segmentId: identity.segmentId,
    answerId: identity.answerId,
    topicId: identity.topicId,
    deliveryEpoch: identity.deliveryEpoch,
  };
}

/** append 只认同一个 (deltaId, answer_id, topic_id, delivery_epoch)；未知两边都为 null 视为相同。 */
function sameAssistantIdentity(
  message: Pick<StreamMessage, "assistantDeltaId" | "answerId" | "topicId" | "deliveryEpoch">,
  identity: AssistantStreamIdentity,
): boolean {
  return (
    nullableText(message.answerId) === identity.answerId &&
    nullableText(message.topicId) === identity.topicId &&
    nullableInt(message.deliveryEpoch) === identity.deliveryEpoch
  );
}

/**
 * Phase 3C R5-2：v2 收尾快照 / 最终校准共用的序号接受规则。
 * 旧 / 缺省 seq、尚无已收 seq 不参与判定；低 seq 拒绝；同 seq 只在最终校准（final）时接受；高 seq 接受。
 */
export function assistantSnapshotSeqAccepted(
  existing: Pick<StreamMessage, "assistantSeq">,
  seq: number | null,
  final: boolean,
): boolean {
  if (seq === null || existing.assistantSeq === undefined) return true;
  return seq > existing.assistantSeq || (final && seq === existing.assistantSeq);
}


/**
 * Phase 3C：活跃正文的 deltaId → 消息 索引（每个 messages 数组代理一份，由数组身份 / 长度失效）。
 * 只加速查找；返回的始终是该数组当前真实持有的消息对象引用 —— 分页 / 换话题 / 清空 / 删除
 * 都会替换数组（WeakMap 自动失配）或改变长度（下次重建），绝不把更新写到错的消息上。
 */
const assistantDeltaIndex = new WeakMap<
  object,
  { length: number; byDelta: Map<string, StreamMessage[]> }
>();

/** 非数组对象才收；服务端字段缺失/形状不对时按「没有这个对象」处理。 */
function recordOf(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

/** 字符串数组（只收字符串项；其它类型不猜测）。 */
function stringListOf(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  return value.filter((item): item is string => typeof item === "string");
}

function resultRefOf(value: unknown): IntentExecutionResultRef | null {
  const raw = recordOf(value);
  if (!raw) return null;
  const ref: IntentExecutionResultRef = {};
  if (typeof raw.kind === "string") ref.kind = raw.kind;
  if (typeof raw.label === "string") ref.label = raw.label;
  if (typeof raw.target === "string") ref.target = raw.target;
  return ref;
}

/**
 * 解析服务端附带的 `intent_execution` 对象（R2 契约 §三）。
 *
 * 只做形状收敛：字符串/布尔/数组按原样收下，缺字段不补、不推状态、不从正文猜。
 * 返回 null = 没有可用的服务端对象 → 调用方按普通消息降级（契约 §四最后一条）。
 */
export function parseIntentExecution(raw: unknown): IntentExecutionRecord | null {
  const source = recordOf(raw);
  if (!source) return null;
  const record: IntentExecutionRecord = {};
  if (typeof source.record_key === "string") record.record_key = source.record_key;
  if (typeof source.record_head === "boolean") record.record_head = source.record_head;
  if (typeof source.title === "string") record.title = source.title;
  if (typeof source.status === "string") record.status = source.status;
  if (typeof source.status_label === "string") record.status_label = source.status_label;
  const scope = recordOf(source.scope);
  if (scope) {
    record.scope = {
      ...(typeof scope.board_name === "string" || scope.board_name === null
        ? { board_name: scope.board_name as string | null }
        : {}),
      ...(stringListOf(scope.intent_titles) ? { intent_titles: stringListOf(scope.intent_titles) } : {}),
      ...(typeof scope.source === "string" ? { source: scope.source } : {}),
    };
  }
  if (Array.isArray(source.intents)) {
    record.intents = source.intents
      .map((item) => recordOf(item))
      .filter((item): item is Record<string, unknown> => item !== null)
      .map((item) => {
        const intent: IntentExecutionIntent = {};
        if (typeof item.id === "string") intent.id = item.id;
        if (typeof item.title === "string") intent.title = item.title;
        if (typeof item.status === "string") intent.status = item.status;
        if (typeof item.status_label === "string") intent.status_label = item.status_label;
        if (typeof item.attempts === "number" && Number.isFinite(item.attempts)) {
          intent.attempts = item.attempts;
        }
        if (typeof item.failure_reason === "string") intent.failure_reason = item.failure_reason;
        const resultRef = resultRefOf(item.result_ref);
        if (resultRef) intent.result_ref = resultRef;
        return intent;
      });
  }
  if (Array.isArray(source.attempts)) {
    record.attempts = source.attempts
      .map((item) => recordOf(item))
      .filter((item): item is Record<string, unknown> => item !== null)
      .map((item) => {
        const attempt: IntentExecutionAttempt = {};
        if (typeof item.attempt === "number" && Number.isFinite(item.attempt)) {
          attempt.attempt = item.attempt;
        }
        if (typeof item.source === "string") attempt.source = item.source;
        if (typeof item.turn_id === "string") attempt.turn_id = item.turn_id;
        if (typeof item.status === "string") attempt.status = item.status;
        if (typeof item.reason === "string") attempt.reason = item.reason;
        if (typeof item.started_at === "string") attempt.started_at = item.started_at;
        return attempt;
      });
  }
  const resultEntry = resultRefOf(source.result_entry);
  if (resultEntry) record.result_entry = resultEntry;
  const authorization = recordOf(source.authorization_versions);
  if (authorization) {
    const versions: Record<string, number> = {};
    for (const [key, value] of Object.entries(authorization)) {
      if (typeof value === "number" && Number.isFinite(value)) versions[key] = value;
    }
    record.authorization_versions = versions;
  }
  const diagnostics = recordOf(source.diagnostics);
  if (diagnostics) {
    record.diagnostics = {
      ...(typeof diagnostics.board_id === "string" ? { board_id: diagnostics.board_id } : {}),
      ...(typeof diagnostics.submission_id === "string"
        ? { submission_id: diagnostics.submission_id }
        : {}),
      ...(stringListOf(diagnostics.intent_ids) ? { intent_ids: stringListOf(diagnostics.intent_ids) } : {}),
      ...(stringListOf(diagnostics.turn_ids) ? { turn_ids: stringListOf(diagnostics.turn_ids) } : {}),
      ...(typeof diagnostics.record_key === "string"
        ? { record_key: diagnostics.record_key }
        : {}),
    };
  }
  if (typeof source.verified === "boolean") record.verified = source.verified;
  if (typeof source.verified_note === "string") record.verified_note = source.verified_note;
  return Object.keys(record).length ? record : null;
}

/**
 * 同一 record_key 只渲染一次（R2 契约 §四）：服务端把最早那条标 record_head=true，
 * 其余是自动重试/再次执行的重复尝试。它们不渲染，避免同一次确认刷屏；每次 attempt
 * 仍然在头部记录的详情里可见。
 */
export function isHiddenIntentExecution(
  message: Pick<StreamMessage, "contentType" | "intentExecution">,
): boolean {
  return (
    message.contentType === "intent_execution" &&
    Boolean(message.intentExecution) &&
    message.intentExecution?.record_head !== true
  );
}

/**
 * 消息流里真正可渲染的意图执行记录（R2 契约 §四 / 返修二）。
 *
 * 服务端的 head 口径是「**本页里**属于该 record 的最早一条」：分页之后，同一条记录可能在
 * 不同页各带一个 `record_head=true`。界面只能渲染一次 —— 按消息顺序保留最早的那条
 * （消息数组本身就是时间顺序），后续重复的 head 隐藏，避免滚动一下出现两张一样的卡片。
 *
 * 没有 record_head 字段的旧记录照旧隐藏；没有 record_key 的记录无法判断是否同一条，
 * 仍按 head 渲染（服务端已经说过它是这一页的头部）。
 */
export function visibleIntentExecutionMessages(messages: StreamMessage[]): StreamMessage[] {
  const heads = new Set<string>();
  return messages.filter((message) => {
    if (isHiddenIntentExecution(message)) return false;
    if (message.contentType !== "intent_execution" || !message.intentExecution) return true;
    const key = String(message.intentExecution.record_key ?? "").trim();
    if (!key) return true;
    if (heads.has(key)) return false;
    heads.add(key);
    return true;
  });
}

/** 一次发送在受理时捕获的起点身份（稳定身份，不随后续导航变化）。 */
export interface StartIdentity {
  /** 提交时的话题（后端 `/api/turns` 收到的 topic_id） */
  topicId: string | null;
  /** 提交时锚定的片段（null = 话题的最新位置） */
  fragmentId: string | null;
  /** 提交时待落实的接续选择（null = 没有登记「从某段历史继续」） */
  intentId: string | null;
  /** 提交时的话题名（只用于界面文案，不参与判定） */
  topicName: string | null;
  /** 捕获时刻（毫秒），用于诊断与「先后关系」判断 */
  capturedAt: number;
}

/**
 * 这个失败是否意味着「没有拿到发送回执」？
 *
 * * ApiTimeoutError（name === "ApiTimeoutError"）：等不到响应，结果未知；
 * * TypeError：fetch 的网络层失败，结果未知；
 * * 带 status 的错误（ApiError）是后端**明确**的拒绝（后端已给出结论），不算；
 * * 其它错误按明确失败处理（保持既有行为）。
 *
 * 按名字/形状判断而不 import 具体错误类：api 模块在多处既有测试里被整体 mock
 * （工厂只提供 api 对象），import 具体类会让那些 mock 变成 undefined 而炸掉。
 */
function isSendReceiptUnknown(e: unknown): boolean {
  // Lead 裁决（契约 5）：没有响应就没有结论 —— 判定口径是 sendErrorStatus，
  // 而不是错误类型：ApiTimeoutError / TypeError / 任何没有 status 的失败
  // 都属于「没拿到发送回执，受理情况未知」（契约：只有明确 4xx 才撤回为未
  // 发送草稿）。带 status 的错误（ApiError）是后端明确给出的结论，不算。
  const status = sendErrorStatus(e);
  return !(status !== null && status >= 400 && status < 500);
}

/** 错误携带的 HTTP 状态码（ApiError）；不携带（普通 Error / TypeError）→ null。 */
function sendErrorStatus(e: unknown): number | null {
  const status = (e as { status?: unknown } | null)?.status;
  return typeof status === "number" ? status : null;
}

/**
 * 后端受理事实（契约 C3）的**统一读法**。
 *
 * 为什么不能只看 turn_id：去重命中的回执以前无条件回 200，于是一条「准备期就被放弃、
 * 从未放行执行」的轮次会被前端当成「已受理」—— 用户看到「已发送」，实际什么都没跑。
 * 现在后端在回执里给出 accepted / cancelled / receipt.state，前端按它判定，
 * 并且**区分**两件事：
 * * `not_accepted`      —— 从未放行执行（准备期 abandon / 附件准备失败）：确定没受理；
 * * `cancelled_after_accept` —— 曾经放行执行、随后被取消：这次发送**确实被受理过**。
 */
export interface SendReceiptVerdict {
  /** 显式受理事实；null = 这份回执没说（旧后端）→ 退化为「有 turn_id 即受理」 */
  accepted: boolean | null;
  cancelled: boolean;
  /** receipt.state（accepted / not_accepted / cancelled_after_accept / preparing / null） */
  state: string | null;
  /** 仍处于准备期（预留未放行）：既不算受理，也不算未受理 */
  preparing: boolean;
  /** 后端给的原因（preparation_abandoned / cancelled_during_prepare / ...） */
  reason: string | null;
  /** 去重命中：这是同一个请求身份的回执，不是新的一轮 */
  deduped: boolean;
  /** 后端实际绑定到的附件（以它为准，绝不用界面上的选择去猜） */
  attachmentIds: string[] | null;
}

/** 从回执里读出受理事实（兼容旧形状：没有 receipt 时按顶层字段与 turn_id 判断）。 */
export function readSendReceiptVerdict(
  res: Record<string, unknown> | null | undefined,
): SendReceiptVerdict {
  const source = res ?? {};
  const receipt =
    source.receipt && typeof source.receipt === "object" && !Array.isArray(source.receipt)
      ? (source.receipt as Record<string, unknown>)
      : null;
  const pickBoolean = (key: string): boolean | null => {
    const top = source[key];
    if (typeof top === "boolean") return top;
    const nested = receipt ? receipt[key] : undefined;
    return typeof nested === "boolean" ? nested : null;
  };
  const state = typeof receipt?.state === "string" ? receipt.state : null;
  const accepted = pickBoolean("accepted");
  const cancelled = pickBoolean("cancelled") ?? false;
  const pending = pickBoolean("pending") ?? false;
  const reason =
    typeof receipt?.reason === "string"
      ? receipt.reason
      : typeof source.reason === "string"
        ? source.reason
        : null;
  const deduped = pickBoolean("deduplicated") ?? false;
  const attachmentIds = readExplicitAttachmentIds(
    receipt?.attachment_ids ?? source.bound_attachment_ids,
  );
  const preparing = state === "preparing" || (pending && accepted === false && !cancelled);
  return { accepted, cancelled, state, preparing, reason, deduped, attachmentIds };
}

/**
 * 一次发送动作的生命周期状态（契约 5）。
 *
 * 四个尝试态：
 * * `pending` —— 已发出、还没拿到任何回执；
 * * `accepted` —— 后端明确受理（HTTP 200 回执或查证命中；幂等命中也算）；
 * * `confirmed-rejected` —— 后端**明确**拒绝（有响应、无副作用）；
 * * `needs-confirm` —— 没拿到回执（超时 / 网络失败）：结果未知，正在确认。
 *
 * 「accepted」是终点：成功回执只能 pending → accepted **单向前进**，
 * 绝不因一张迟到的回执把已经推进的运行态拉回去。
 */
export type SendAttemptState = "pending" | "accepted" | "confirmed-rejected" | "needs-confirm";

/**
 * 一次发送动作的**不可变提交快照**（契约 C2 / F02）。
 *
 * 为什么必须整份存下来：重试是一次「原请求语义」的幂等重放，不是一次新的发送。
 * 只要有任何一项在重试时**重新计算**（读当前输入框、当前话题、后来加入的附件），
 * 同一次发送就会在后端变成两个不同的请求 —— 幂等保护失效、附件被错绑或漏绑。
 * 所以这里在提交那一刻整体冻结，重试只消费它，一个字都不重算。
 */
export interface SendSnapshot {
  /** 提交那一刻的原文（不 trim 之外不改写、不拼接） */
  text: string;
  /** 提交那一刻的话题（null = 尚未绑定，重试仍按 null 发，不看当前话题） */
  topicId: string | null;
  /**
   * 提交那一刻的**显式**附件列表。
   *
   * 空数组是「这条消息没有附件」的显式语义，必须原样发出去；
   * 序列化成字段缺失会让后端走旧客户端兜底，把该话题下遗留的未绑定附件绑上来。
   */
  attachmentIds: string[];
  /** 永远为 true：字段存在且是数组（断言「显式」这件事本身，不靠字段名猜） */
  attachmentsExplicit: true;
  /** 请求身份（幂等键）：同一次发送的所有重试复用同一个 */
  clientRequestId: string;
  /** 重试来源：后端据此允许克隆复用原来那一轮的附件 */
  retryOfTurnId: string | null;
  /**
   * 这次发送的归属身份（attribution.draftId）。
   *
   * 只用于判断「这条未决记录是不是本次会话这台机器发出来的」：话题首次绑定时
   * 由它决定要不要跟着迁移到真实话题（与失败原文同一套规则）。
   * 它**不参与请求语义** —— 重试仍然只用上面的 topicId/text/attachmentIds。
   */
  draftId?: string;
  /** 需要延续的起点信息（提交时捕获，跟着这次发送走） */
  continuation: {
    topicId: string | null;
    fragmentId: string | null;
    intentId: string | null;
    topicName: string | null;
    capturedAt: number;
  } | null;
  /** 提交时是否已在排队 */
  queued: boolean;
  /** 快照冻结时刻（毫秒） */
  capturedAt: number;
}

/** 一次发送动作（乐观消息 + 请求身份 + 状态）。重试复用同一个 clientRequestId。 */
export interface SendAttempt {
  /** 乐观消息 id：撤回与采纳都定位到它 */
  messageId: string;
  /** 请求身份（幂等键）：同一发送动作（含所有重试）永远复用同一个 */
  clientRequestId: string;
  state: SendAttemptState;
  /** 受理回执 / 查证命中拿到的 turn_id */
  turnId?: string;
  /** 原文：重试按原样重发，不取当前草稿 */
  message: string;
  /** 发送时的话题：重试回到原话题，不跟当前选中走 */
  topicId: string | null;
  /** 发送时是否已在排队（turnRunning 已为 true） */
  queued: boolean;
  /** 确认查询进行中（防重入） */
  confirmBusy?: boolean;
  /** 重发进行中（防重入） */
  retryBusy?: boolean;
  /**
   * 提交那一刻的完整不可变快照（F02）。
   *
   * 可选只为了兼容从本机旧格式装回来的记录（那时没有快照，按 message/topicId 退化）；
   * 本机新写入的每条 attempt 一律带它。
   */
  snapshot?: SendSnapshot;
}

/**
 * 未决发送的会话层记录（F03）：完整提交快照 + 请求身份 + 当前已知程度。
 *
 * 只在「没拿到可靠受理结论」时存在（pending / needs-confirm）；一旦有了明确结论
 * （受理成功或明确拒绝），这条记录从 pendingSends 移除并写进本机 —— 受理成功
 * 对应的可恢复原文由 `_clearFailedSendsAccepted` 精确解除，明确拒绝留下的原文
 * 归 failedSends（可恢复原文）而不是这里。
 */
export interface PendingSendRecord {
  /** 本机记录 id：就是原来那条乐观消息 id（同一个发送动作只有一条） */
  id: string;
  /** 请求身份（幂等键）：重试与查证都复用它 */
  clientRequestId: string;
  /**
   * **归属话题**：界面按它把这条未决发送归到哪个话题（与 FailedSend.topicId 同义）。
   *
   * 与 `snapshot.topicId` 是两件事：后者是**请求语义**（原请求发的 topic_id，重试必须
   * 原样复用，绝不因为后来绑定了话题就改），前者只是「回哪个话题能找到它」。
   */
  topicId: string | null;
  /** 提交那一刻的完整不可变快照 */
  snapshot: SendSnapshot;
  /** 当前已知程度：pending（刚发出）/ needs-confirm（没有回执，结果未知） */
  state: "pending" | "needs-confirm";
  /** 最近一次失败的真实原因（null = 只是还没回执，谈不上失败） */
  lastError: string | null;
  /** 最近一次查证的结果说明（null = 还没查过） */
  lastCheck: string | null;
  /** 第一次登记时刻（毫秒） */
  createdAt: number;
  /** 最近更新时刻（毫秒） */
  updatedAt: number;
}

/** 未决发送列表的一页（F03：展示可翻页，数据不淘汰） */
export interface PendingSendPage {
  items: PendingSendRecord[];
  /** 总条数（保留数量，不是展示数量） */
  total: number;
  page: number;
  pageSize: number;
  pageCount: number;
}

/**
 * 「正在确认」的界面状态。
 *
 * 文案必须区分两件事（契约 5 第 6 条）：
 * * 正在确认是否已发送（本状态）；
 * * 明确失败：被拒绝（进 lastError）。
 */
export interface SendConfirmState {
  messageId: string;
  clientRequestId: string;
  /** 当前文案（界面原样显示，不自己推断） */
  notice: string;
  /** true = 查到 404：后端无记录 → 提供【重试 / 放弃】 */
  unknown: boolean;
  /** true = 查到命中：已受理 → 不提供放弃，只提供取消 */
  accepted: boolean;
  /** 查询进行中 */
  busy: boolean;
}

export const SEND_CONFIRM_QUERYING_NOTICE = "正在确认这条消息是否已经发出…";
export const SEND_CONFIRM_RETRY_NOTICE =
  "正在确认这条消息是否已经发出…（刚才的确认查询没有成功，可以再查一次）";
/** 404 的呈现：进程重启也会变成 404，所以是「未确认」，绝不是「未发送」。 */
export const SEND_CONFIRM_UNKNOWN_NOTICE = "发送未确认：后端没有该请求记录（可能未送达）";
export const SEND_REJECTED_NOTICE = "发送失败：被拒绝";
/** 超时 / 网络失败后等多久才去查证（数百毫秒：给回执一点「在路上」的时间）。 */
export const SEND_CONFIRM_QUERY_DELAY_MS = 600;

/**
 * 已经落定的发送动作（受理 / 明确拒绝）在本机台账里保留多少条。
 *
 * 只裁剪**已落定**的：它们不承载用户数据（原文与未决事实另有独立、不裁剪的存储）。
 * **未决**（pending / needs-confirm）一条都不裁 —— 用户还没处理过的事实不许被静默淘汰。
 */
export const MAX_SETTLED_SEND_ATTEMPTS = 50;

/**
 * 未决发送在界面上的**统一视图**（F12）。
 *
 * 普通对话页与悬浮聊天读同一份规则：不各写一套「什么算正在确认、什么算受理未知、
 * 什么时候能重试」，也就不会出现两个入口对同一条发送说法不一致。
 *
 * 四个状态里这里只表达两个 —— 「正在确认」与「受理未知」；明确未受理（`rejected`）
 * 与已受理分别由 failedSends 与 attempt.state 表达：
 * * `confirming`：还没拿到回执 / 查证还没结论；
 * * `unknown`：查证过、后端确实没有这条请求记录（进程重启也会 404，所以它绝不等于「未发送」）。
 */
export interface PendingSendView {
  id: string;
  clientRequestId: string;
  text: string;
  topicId: string | null;
  state: "confirming" | "unknown";
  /** 查证 / 重试进行中 */
  busy: boolean;
  /** 原样显示的状态文案（界面不自己推断） */
  notice: string;
  /** 这次失败/未知的真实原因（可能为空） */
  reason: string;
  /** 提交快照里的**显式**附件列表（空数组 = 这次确实没有附件） */
  attachmentIds: string[];
  createdAt: number;
}

export function pendingSendView(
  record: PendingSendRecord,
  confirm: SendConfirmState | null,
): PendingSendView {
  const isCurrent = confirm?.messageId === record.id;
  const unknown = Boolean(isCurrent && confirm?.unknown);
  const notice = isCurrent
    ? (confirm?.notice ?? SEND_CONFIRM_QUERYING_NOTICE)
    : (record.lastCheck ?? SEND_CONFIRM_QUERYING_NOTICE);
  return {
    id: record.id,
    clientRequestId: record.clientRequestId,
    text: record.snapshot.text,
    topicId: record.topicId,
    state: unknown ? "unknown" : "confirming",
    busy: Boolean(isCurrent && confirm?.busy),
    notice,
    reason: record.lastError ?? "",
    attachmentIds: [...record.snapshot.attachmentIds],
    createdAt: record.createdAt,
  };
}


/**
 * 一次「没有发出去」的发送（契约 §10.1）。
 *
 * 原文只属于它当时的话题：切到别的话题时，这份记录不许改那边的输入、草稿或发送状态，
 * 也不许把原话题的错误显示成那边的失败。
 */
export interface FailedSend {
  /**
   * 这条失败事实自己的稳定 id（契约 §11.4）。
   *
   * 没有它就只能用一个内存槽记住「上一次失败」，连续两次失败时前一份原文会被
   * 静默覆盖。有它之后多条失败可以并存、逐条找回或放弃。
   *
   * 声明为可选只为了兼容两类既有输入：既有调用方直接写入的旧形状，以及本机里
   * 可能残留的旧记录；**会话层自己写入时一定会带上它**，读到缺失时会补一个。
   */
  id?: string;
  /**
   * 这次发送的归属身份（契约 §11.5）：随话题迁移保持不变。
   * 受理成功后按它定位「被发送的那一个版本」，不依赖旧存储位置。
   */
  draftId?: string;
  /** 点击发送那一刻的话题（null = 话题还没确定，用的是占位草稿） */
  topicId: string | null;
  /** 原始文字（用户当时输入的内容，不自动拼接、不改写） */
  text: string;
  /** 点击发送那一刻的草稿版本（历史事实；界面与既有用例仍在读它） */
  draftSeq?: number;
  /**
   * 这份正文的**内容版本**（契约 M3）：身份 ≠ 内容版本。
   *
   * 互换（swapFailedSendText）会改写记录的正文，这时版本 +1；旧发送的成功回执
   * 只许处理它实际接受的版本，不许凭复用的 draftId 把已经换成新正文的记录删掉。
   * 缺省（旧格式/旧本机记录）按 1 处理。
   */
  contentVersion?: number;
  /**
   * 这次发送的**请求身份**（client_request_id）。
   *
   * 同一次发送动作（含所有重试）只有一个身份：受理成功/查证命中时按它精确解除
   * 这条失败记录 —— 既不看当前话题、也不按「文字相同」猜。
   */
  clientRequestId?: string;
  /**
   * 这次失败是哪一类（F03：两类必须分开）。
   *
   * * `rejected` —— 后端给了明确结论（结构化 4xx/5xx / accepted=false）：确定没受理；
   * * `unknown`  —— 超时 / 断线 / 没有任何回执：受理情况**未知**，
   *   不能当成「明确未受理」，更不许自动换新身份重发。
   *
   * 旧格式（没有这个字段）按 `rejected` 对待：界面只说「失败」，不替它宣称未知。
   */
  failure?: "rejected" | "unknown";
  /** 提交那一刻的**显式**附件列表（空数组也是显式：绝不能退化成「缺字段」） */
  attachmentIds?: string[];
  /** 失败发生的时间（毫秒） */
  at: number;
}

/**
 * 首次话题迁移时**被让位**的既有聊天草稿（契约 M3 / 反例 11a）。
 *
 * 未绑定位置的新输入要进入真实话题时，如果那个话题里已经有一份存好的草稿，
 * 两份都必须保留：新输入继续作为**当前编辑**的一份，既有那份原样登记在这里
 * （不拼接、不自动发送、也不静默覆盖），用户明确取回或放弃前一直保留。
 */
export interface DisplacedChatDraft {
  /** 稳定 id（取回 / 放弃时用它指定这一份） */
  id: string;
  /** 这份草稿属于的话题 */
  topicId: string | null;
  /** 它原来所在的存储键 */
  key: string;
  /** 原样保存的正文（不拼接、不改写） */
  text: string;
  /** 它在本机的草稿版本 */
  seq: number;
  /** 登记时间（毫秒） */
  at: number;
}

/**
 * 点击「发送」那一刻定下的归属（契约 §10.1）。
 *
 * 请求本身必须用它：清空输入框、等待回执期间切换话题，都不许改变这条消息的去向。
 */
export interface SendAttribution {
  /**
   * 这次发送的**稳定身份**（契约 §11.5）。
   *
   * 点击那一刻生成，跟着这次发送走：草稿从「未绑定占位键」迁移到真实话题键时，
   * 身份不变、位置改指向新键，受理成功时才能准确清理被发送的那一个版本 ——
   * 既不依赖已经失效的旧存储位置，也不靠「文字相同」这种不牢靠的判断。
   */
  draftId: string;
  /** 点击那一刻的话题 */
  topicId: string | null;
  /** 点击那一刻输入框里的原始文字 */
  text: string;
  /** 点击那一刻的草稿版本 */
  draftSeq: number;
  /** 点击那一刻的草稿存储键（清理旧草稿只按它 + 版本） */
  key: string;
  /** 记录时间（毫秒） */
  at: number;
  /**
   * 这次发送的**正文内容版本**（契约 M3）。
   * 普通发送从 1 开始；「找回失败原文后的显式重发」沿用被重发记录当时的版本，
   * 成功时据此只清「实际被接受的那一版」。
   */
  contentVersion?: number;
  /**
   * 这次发送是不是「找回失败原文后的显式重发」，值为那条失败记录的 recordId。
   * 手动输入相同文字不发置位 —— 成功清理不许按文字或身份猜测别的话题的记录。
   */
  resendOf?: string | null;
  /** 是否确实在点击那一刻记录过（false = 兜底捕获，不做存档保护） */
  recorded: boolean;
}

const sessionStoreDefinition = defineStore("session", {
  state: () => ({
    currentTopicId: null as string | null,
    /**
     * 上一次进程结束时仍没人回答的审批（后端 `/api/runtime/state` 的
     * `interrupted_approvals`）。它们**不会**恢复等待 —— 那次工具调用随进程
     * 一起没了；界面只负责说清「那一次操作没有执行」。
     */
    interruptedOperations: [] as {
      approval_id: string;
      kind: string;
      what: string;
      createdAt: string;
    }[],
    /**
     * 上一次进程结束时「已经被接受、但没有执行完」的**用户消息**
     * （后端 `/api/runtime/state` 的 `interrupted_turns`）。
     *
     * 与 interrupted_approvals 是两件事：审批那次是「工具没执行」，这里是
     * 「你说的话没人接」。两条都**不会自动重放** —— 是否继续由用户明确决定。
     * 这里只持有后端给的形状，不本地缓存、不自己判断哪条算没做完。
     */
    interruptedTurns: [] as InterruptedTurn[],
    /**
     * 权威快照给的那份「未执行消息」**原始集合**（未过滤）。
     *
     * `interruptedTurns` 现在是从它派生出来的：收件箱（recoveryRecords）已经覆盖的记录
     * 不再由旧入口重复提供操作；本地已确认处理的、以及被收件箱覆盖的都在派生时过滤掉。
     * 快照失败时保留旧值 —— 「拉不到」不能说成「没有」。
     */
    _rawInterruptedTurns: [] as InterruptedTurn[],
    /**
     * 正在提交中的那条（turn_id）；「全部忽略」用 `ALL`。
     *
     * 放在 store 而不是组件里：同一条记录的「继续」只能有一个请求在飞，
     * 否则双击就会变成两次重发（后端虽然会用一次性 claim 挡住第二次，
     * 但界面上不该出现"点了两下、弹两条错"这种事）。
     */
    interruptedBusyId: "" as string,
    /** 上一次恢复操作的结果（成功或失败都说清楚，不静默） */
    interruptedNotice: "" as string,
    /**
     * 工具开发任务（后端 `GET /api/dev/tasks` 的权威列表）。
     *
     * 以前任务只活在工具调用里：模型不提，界面就再也找不到它，用户也不知道还有
     * 一件事没做完。这里只持有后端给的形状，不缓存到本地存储、不自己推断状态。
     */
    devTasks: [] as DevTaskRow[],
    /**
     * 执行授权的**范围**（后端 `GET /api/dev/authorizations`）。
     *
     * 用户需要能看清「我同意过什么、在哪儿跑、用哪个凭据」，并且在想收回时
     * 能真的收回 —— 所以这份列表是可查、可撤销的，而不是一次点击后永久生效。
     */
    devAuthorizations: [] as DevAuthorizationRow[],
    topicName: null as string | null,
    anchorFragmentId: null as string | null,
    anchorFragment: null as { id: string; title: string | null } | null,
    /**
     * 当前位置是否是「历史位置」（用户从这里继续 / Agent 显式 continue 选中的历史片段）。
     * 成功一轮后后端把位置推进到当前片段 → historic=false，UI 的「从…继续」提示随之消失。
     */
    anchorHistoric: false,
    /**
     * 已登记、尚未落实的接续选择（后端 continuation_intents 的 registered 态）。
     * 有它时输入区要说明「下一条消息将从这段历史继续」；发出去（或取消）之后消失。
     */
    pendingContinuation: null as PendingContinuation | null,
    /**
     * 输入草稿。放在 store 而不是 Composer 局部状态：
     * 打开设置/星球会让对话页组件卸载重建，局部状态会随之丢失。
     */
    draft: "",
    /**
     * 聊天草稿的保存状态（契约 §9.4）：
     * saving = 有内容还没落盘；saved = 已经保存进本机存储；
     * error = 保存失败，必须显示真实原因并允许重试 —— 这时绝不能显示「已保存」。
     */
    draftSaveStatus: "idle" as "idle" | "saving" | "saved" | "error",
    /** 最近一次草稿保存失败的真实原因（保存成功或没有草稿时为空） */
    draftSaveError: null as string | null,
    /**
     * 最近一次发送失败的原文（契约 §10.1）。
     *
     * 会话层统一持有这份事实：普通对话页的输入区与悬浮聊天都读它，
     * 不各写一套「失败了要不要把字放回去」的判断。它**不自动写回输入框**，
     * 只提供明确的取回入口；不属于当前话题时界面什么都不做。
     */
    failedSend: null as FailedSend | null,
    /** 这次发送失败的真实原因（与 failedSend 同生共死，界面直接显示，不改写成别的意思） */
    failedSendError: null as string | null,
    /**
     * 所有还没处理完的失败原文（契约 §11.4），按失败时间从新到旧。
     *
     * 为什么是列表而不是单个槽：连续两次失败、排队发送期间又失败、A→B 切话题后
     * 又回到 A 再失败 —— 用单个槽记「上一次」都会让更早的那份原文消失。
     * 清理只依据受理成功或用户明确操作（找回/互换不算丢弃，记录仍在）。
     */
    failedSends: [] as FailedSend[],
    /** 每条失败记录自己的真实原因（键是记录 id）；界面按记录显示，不串用别人的原因 */
    failedSendErrors: {} as Record<string, string>,
    /**
     * 失败原文写进本机存储的结果（null = 最近一次写入成功）。
     * 存储不可用/写满时必须如实说，不能显示成「已经可以恢复」。
     */
    failedSendPersistError: null as string | null,
    /**
     * 读本机失败原文的结果（契约 M7）：读取 / 解析失败时给出真实原因。
     *
     * 与 failedSendPersistError（这一次**写入**没成功）分开：界面据此区分
     * 「从来没有失败记录」（读成功、零条）与「读取失败」（读失败、零条不许说成没有）。
     */
    failedSendReadError: null as string | null,
    /**
     * 首次话题迁移时被让位的既有聊天草稿（契约 M3 / 反例 11a）。
     * 它同样写进本机存储：关闭重开之后两份都还在，用户仍能取回或放弃。
     */
    chatDraftDisplaced: [] as DisplacedChatDraft[],
    /**
     * 本机发起的发送序号。只有本机发送才允许把消息流强制拉回底部；
     * 后台/排队任务开始时用户可能正在往上读，不能被拽走。
     */
    localSendSeq: 0,
    /**
     * 最近一次发送因附件被拒（结构化失败）：保留文本与可恢复信息，
     * 由输入区显示逐条原因并提供「移除这些附件后发送」。
     * 下一次发送开始时清空（不把上一次的原因挂在新的尝试上）。
     */
    lastSendRejection: null as {
      message: string;
      rejected: { id: string; reason: string }[];
    } | null,
    /** 本机发送被后端拒绝的次数：消息流据此把阅读位置放回发送前 */
    sendRejectedSeq: 0,
    /**
     * 消息流阅读位置（内存态，同一会话内保留）。
     * 打开设置/星球会让对话页组件卸载重建，不记住位置就会把用户甩回最新处。
     */
    streamScrollTop: 0,
    /** 离开时是否处于「跟随底部」状态；恢复时据此决定要不要贴底 */
    streamFollowing: true,
    messages: [] as StreamMessage[],
    /**
     * R29：本机已成功的引用移除 / 改绑事实（按 refId）。
     * 迟到的历史读取（loadHistory / loadOlderHistory）在落地时按它过滤或替换：
     * 已移除的标签不许被旧分页带回来，改绑过的标签也不许退回旧版本。
     */
    removedCardRefIds: [] as string[],
    rebasedCardRefs: {} as Record<string, MessageCardRef>,
    /**
     * QIO 0.38：**还没载入界面**的消息事实（事件先到、历史后到；或乐观消息只有 turn_id）。
     * 有界、按 messageId/turnId 合并；历史落地时由 _historyMessage 取走合并。
     */
    pendingMessageFacts: [] as PendingMessageFacts[],
    turnRunning: false,
    lastError: null as string | null,
    /** 非致命警告（WARNING 事件）；不代表 turn 结束，TURN_START 清空 */
    warning: null as string | null,
    /** 正在「取消中」的 turn_id（停止按钮反馈，避免假装已停止） */
    cancelling: null as string | null,
    /**
     * 已经结束的 turn（有界，只用于本地竞态判断）。
     *
     * 受理 ≠ 开始执行：`POST /api/turns` 的回执可能**晚于** `TURN_END` 到达
     * （没有可用凭据时一轮十几毫秒就结束了）。那种情况下绝不能再把运行态点亮，
     * 否则界面会永远停在「运行中」：停止按钮一直在、发送一直被禁用。
     */
    endedTurnIds: [] as string[],
    /** 历史读取状态（失败时保留已有消息，只标记失败） */
    history: { status: "idle", error: null } as HistoryState,
    /** 是否还有更早的历史可以加载 */
    historyHasMore: false,
    /** 上一页的游标（后端给的复合游标） */
    historyCursor: null as string | null,
    /** 正在加载更早的历史（滚动会连续触发，需要防重入） */
    historyOlderLoading: false,
    /**
     * 历史加载的请求代次：每一次**完整加载**都领一个新号。
     *
     * 提交结果前必须同时校验「自己还是最新一次请求」与「发起时的话题没被换掉」——
     * 慢的旧响应（成功、错误、finally 三处）都要整段丢弃，不能把新话题改回去。
     */
    _historyRequestSeq: 0,
    /**
     * 向前分页的票据号。
     *
     * 只有**还持有当前票据**的那次请求才允许解锁 `historyOlderLoading`：
     * 旧分页的 finally 不能把新分页的锁打开（否则新分页还在飞时又会被放进来一次）。
     */
    _historyOlderToken: 0,
    /** 开发任务列表的刷新代次：连接后可能并发刷新，只认最后发起的那次。 */
    _devTasksSeq: 0,
    /** 执行授权列表的刷新代次（同上）。 */
    _devAuthSeq: 0,
    /**
     * 「取消未落实的接续选择」是否正在提交（M01）。
     *
     * 明确改变起点时（进入某话题最新位置 / 选中的就是当前开放片段 / 确认话题切换）
     * 必须先把这个选择取消掉，否则下一条消息会被旧登记接续带偏。单飞避免连点两次。
     */
    _cancelContinuationBusy: false,
    /**
     * 本地已经确认结束的「未执行消息」（M12）。
     *
     * 恢复快照可能是这些事项结束**之前**取的：稍旧的快照不能让它们复活成
     * 一个点不动的假待办。这里记下确认结束的 turn_id（有界），应用快照时过滤。
     */
    _resolvedInterruptedTurnIds: [] as string[],
    /**
     * 可恢复记录收件箱（A01 + A03）。
     *
     * 一台规则同时覆盖：确认中断的用户消息、孤立重发、升级前无归属的历史行、
     * 归属判不出来的行、以及归属已死的派生任务。界面**只**在这里呈现它们 ——
     * 「有的记录永远看不见」正是这两个缺陷的共同根因。
     */
    recoveryRecords: [] as RecoveryRecordView[],
    /**
     * 服务端说的匹配总数（不受 limit 影响）。
     * 它比已显示的条数多时，界面必须说出「还有 N 条未显示」——
     * 剩下的记录不能因为没被返回就看起来不存在。
     */
    recoveryTotal: 0,
    /** 正在拉收件箱（单飞；**同一实例**同一时间只有一个请求） */
    recoveryLoading: false,
    /**
     * 收件箱读取的请求代次 + 这次在飞请求所属的后端实例。
     *
     * 复用 `_devTasksSeq` 的既有模式：提交结果前同时校验「仍是最新一次请求」与
     * 「发起时的实例没被换掉」。后端换实例时旧实例的响应必须整段丢弃 ——
     * 它会把旧实例的记录写进新实例的清单；而新实例的读取也不能被旧请求的单飞锁
     * 挡住、更不能被旧请求的 finally 提前解锁。
     */
    _recoverySeq: 0,
    _recoveryLoadingInstance: null as string | null,
    /**
     * 保存失败通知（RECOVERY_INBOX_CHANGED）登记的一次「完成后补拉」（R19-B）。
     *
     * 事件到达时若同实例已有清单请求在途，**不并发第二个快照请求**：只置这个标记，
     * 由那次请求的 finally 在成功取得结果并解锁后再补拉一轮。补拉只由通知入口
     * 登记 —— 普通并发 loadRecoveryInbox() 的既有单飞语义不受影响。
     */
    _recoveryRefreshQueued: false,
    /**
     * 收件箱的最近一次结果说明。
     *
     * 失败时**保留清单**（可重试），成功时也写一句 —— 「点了没反应」和
     * 「悄悄成功」都是任务书禁止的静默状态。
     */
    recoveryError: "",
    /** 正在提交的那条（record_id）：同一条只能有一个请求在飞，重复点击不重发 */
    recoveryBusyId: "" as string,
    /**
     * 已经处理掉的记录 id（有界）。
     *
     * `/api/runtime/state` 的快照可能是处理**之前**取的，而它是另一个请求
     * （专用接口失败时也照样要显示）。没有这份集合，旧快照就会把用户刚处理完的
     * 记录复活成一个点不动的假待办。
     */
    _recoveredResolvedIds: [] as string[],
    /** 最近一次 `/api/runtime/state` 里的孤儿记录：并入同一份清单用 */
    _pendingOrphanedTurns: [] as InterruptedTurn[],
    /**
     * RESYNC 状态机：`normal` 正常实时；`resyncing` 正在拉权威快照
     * （期间实时事件先缓存，快照应用后再按顺序补放）；`failed` 同步失败，
     * 界面要如实说「可能不是最新的」，不能假装已经同步完成。
     */
    resyncState: "normal" as "normal" | "resyncing" | "failed",
    /** 本地排队中的用户消息 id（FIFO；TURN_START 到来时清除最早的一条） */
    queuedMessageIds: [] as string[],
    /**
     * 当前**真正在运行**的主 turn id。
     *
     * 只有真实的 `TURN_START`（或后端 `TURN_QUEUE` 快照里明确的 running）
     * 才能写这个字段。SEND 返回的 turn_id 只代表「后端已经受理」，
     * 受理 ≠ 正在运行 —— 它绝不能把排队的 turn 变成 active。
     */
    activeTurnId: null as string | null,
    /** 已被后端受理、但还没有开始执行的 turn（accepted / queued） */
    queuedTurnIds: [] as string[],
    /**
     * 最近一次生效的队列快照版本（服务端单调递增）。
     * 快照是权威的，但**旧的**权威快照不能覆盖更新的状态 —— 用它做判断。
     */
    queueRevision: 0,
    /**
     * 后端实例标识。进程重启后 revision 会从 0 重新计数，
     * 所以「版本比较」必须建立在同一个实例的前提上。
     */
    instanceId: null as string | null,
    /**
     * 最近一轮的结局。界面用它安静地表达「已停止」这类状态：
     * 成功由回答本身表达，失败进 lastError，无凭据进 warning。
     */
    lastTurnOutcome: null as { turnId: string; status: string } | null,
    /**
     * 本轮话题申请（topic_switch / topic_create）的本地登记（有界）。
     *
     * 旧 `TOPIC_SWITCH_SUGGESTED` 的可执行确认路径已经退役：这里**不保存**
     * 任何可执行建议，只记「哪个 approval_id 是话题申请」，让 APPROVAL_RESULT
     * （legacy 事件不带 kind / payload）也能认出结局并驱动草稿跟随。
     * 真正的申请正文与决定入口在统一审批队列（unifiedApprovals）里，本 store 不复制。
     */
    _topicApplications: [] as {
      approvalId: string;
      kind: "topic_switch" | "topic_create";
      turnId: string | null;
      /** switch 的目标话题（create 由随后的 ANCHOR 决定，为 null） */
      targetTopicId: string | null;
      /** P1-05 稳定操作身份（payload.operation_id；旧后端为空串）。 */
      operationId: string;
      /** 参数版本 / 导航版本快照（payload.param_version / base_nav_version；缺失 null）。 */
      paramVersion: number | null;
      baseNavVersion: number | null;
      /** 申请起点的话题 / 片段（F12 草稿跟随的身份绑定；旧后端缺失 null）。 */
      fromTopicId: string | null;
      fromFragmentId: string | null;
    }[],
    /**
     * 话题申请批准后、ANCHOR 真正切换话题前的一次性草稿跟随标记。
     *
     * 只由 events.ts 处理话题申请的 APPROVAL_RESULT 时武装、由草稿保存器在
     * 话题变化时消费；没有这个标记时，普通导航的草稿规则一字不变。
     */
    _topicDraftFollow: null as TopicDraftFollow | null,
    /**
     * R2：当前位置事实（位置接受判定的唯一本地依据）。
     *
     * 只由权威快照（applyAuthoritativePositionSnapshot）或接受的位置事件
     * （acceptTopicPositionEvent）写入。位置接受**不依赖** `_topicDraftFollow`
     * 是否存在 / 是否已消费 / 草稿是否非空 —— 草稿跟随是另一件事。
     */
    _positionFacts: null as TopicPositionFacts | null,
    /**
     * R16：同版本内容冲突的可观察事实（契约 §7.2 / I06）。
     *
     * 只记录，不猜测、不部分合并；同时触发一次权威恢复取回真实状态。
     */
    _positionStateConflict: null as PositionStateConflict | null,
    /**
     * R16：草稿跟随的独立幂等消费身份（有界 200，契约 §7.1 / §7.3）。
     *
     * 位置版本的新旧与草稿迁移是两件事：即使位置同版本幂等接受，匹配本次操作
     * 身份的权威结果仍可迁移草稿一次；重复结果命中这里 → 零副作用。
     */
    _draftFollowConsumed: [] as string[],
    /** R16：正在触发的权威恢复（single-flight：已在飞时合并丢弃，不并发风暴）。 */
    _positionRestoreInFlight: false,
    /** R16：手动导航单飞串行（同一时刻只有一个手动作业在飞）。 */
    _manualNavBusy: false,
    _manualNavQueue: [] as (() => void)[],
    /** R16：失败后尚未成功的同一次手动动作（重试复用同一 request_id 与 base）。 */
    _manualNavRetry: null as {
      key: string;
      requestId: string;
      baseNavVersion: number;
    } | null,
    /**
     * R16/R17：取消接续选择的网络重试身份（失败后重试复用同一 request_id 与 base）。
     * `targetKey` 记录这次命令的目标意图（id + 版本）：目标在飞行期间被替换时必须换新身份，
     * 否则重试会把新目标套在旧 request_id 上（同身份不同参数 = 服务端 409 冲突）。
     */
    _cancelContinuationRetry: null as {
      requestId: string;
      baseNavVersion: number;
      targetKey: string;
    } | null,
    /**
     * R2：已知被拒绝 / 失效 / 被新导航替代的话题操作 id（有界，幂等登记）。
     *
     * 操作进入终态（APPROVAL_RESULT 非 executed、TOPIC_PHASE recoverable_failure）
     * 时登记；它们迟到的位置事件整条拒绝，不得重新导航、不得迁移草稿。
     */
    _invalidTopicOperationIds: [] as string[],
    /**
     * 本轮话题处理阶段（TOPIC_PHASE 唯一来源；只消费、不自行推进）。
     * null = 这一轮没有话题动作 / 旧后端没有该事件 —— 界面不伪造阶段。
     */
    topicStage: null as TopicPhase | null,
    /** 阶段事件的归属身份：只接受同一 active turn + 同一 operation 的推进。 */
    topicStageTurnId: null as string | null,
    topicStageOperationId: null as string | null,
    topicStageApprovalId: null as string | null,
    /** Phase 3C R4/R5: authoritative delivery scope for the current turn. */
    _formalDeliveryTurnId: null as string | null,
    _formalDeliveryScope: null as FormalDeliveryScope | null,
    _formalDeliveryPending: null as FormalDeliveryPending | null,
    /** 上下文准备失败后的恢复事实（retryAnswer 的入口凭据；非失败阶段为 null）。 */
    topicRecovery: null as TopicAnswerRecovery | null,
    /**
     * 持久话题回答恢复事项（F04：独立于活动轮次）。
     *
     * 活动轮次结束 / 刷新 / 重启都不删除这里；只有权威成功结果（retry-answer
     * answered=true / TOPIC_PHASE answerable）或用户主动忽略才关闭。
     */
    topicRecoveryItems: [] as TopicRecoveryItem[],
    /** TOPIC_PHASE 事件种子（清单到达前的待关联事实；清单到达后以清单为准）。 */
    _topicRecoverySeeds: {} as Record<string, TopicRecoveryItem>,
    /**
     * 最近一次恢复清单是否是一份**完整、权威**的未完成清单。
     * 只有它成立时，「清单里没有某条记录」才等于「这条已经有结局」；
     * 读取失败 / 截断时保留既有入口（拉不到 ≠ 没有）。
     */
    _recoveryListingComplete: false,
    /** 事件种子的本地单调登记序号 / 发起清单读取时的水位（防「读取期间新到的种子」被误删）。 */
    _topicRecoverySeedSeq: 0,
    _recoveryListingSeedSeq: 0,
    /** 正在重试的恢复记录（按 record_id 单飞；不同记录互不全局串行）。 */
    _topicRetryingRecords: [] as string[],
    /** 后端若给 seq：同一轮只接受更大的 seq（重放 / 乱序不改状态）。 */
    _topicPhaseSeq: null as number | null,
    /**
     * 本轮从 recoverable_failure 重试时对应的恢复记录 id（F04）。
     * 重试推进到 answerable = 权威成功 → 关闭这条记录；轮次收口时不清（事项是持久的）。
     */
    _topicPhaseRecoveryRecordId: "" as string,
    /**
     * 阶段门内暂存的**正式正文**（顺序无关兼容；契约 §3 原文顺序是
     * 「先交付缓冲正文，随后进入 ANSWERABLE」，而 F 观察到另一种顺序也可能出现）。
     *
     * 只按原事件暂存、不进回答流、不改写；answerable 到达后原样回放。
     * 有界（同一轮最多保留最近几条累计快照），轮结束即清空。
     */
    _deferredFormalAnswers: [] as {
      turnId: string;
      content: string;
      streaming: boolean;
      meta: {
        deltaId?: string | null;
        seq?: number | null;
        stageId?: string | null;
        callIds?: string[];
        answerId?: string | null;
        topicId?: string | null;
        deliveryEpoch?: number | null;
        segmentId?: string | null;
        mode?: string | null;
        append?: string | null;
        baseSeq?: number | null;
        status?: string | null;
        protocolVersion?: number | null;
      };
    }[],
  /**
   * 一轮的可观察阶段（不猜测后台在干什么）：
   * idle 未在跑 / waiting 已提交但还没有任何助手内容 / generating 已有增量内容到达
   */
  turnPhase: "idle" as "idle" | "waiting" | "generating",
    /**
     * 全局整体状态（只表达整体，不堆内部事件名）。
     * 局部状态（工具卡 / 独立任务卡 / 审批卡）各自表达自己的位置。
     */
    activity: "idle" as Activity,
    /**
     * 高影响知识候选（spec 第 14~19 条）。
     * 收到事件先缓冲，TURN_END 之后才显示 —— 顺序必须是「回答完成 → 候选出现」，
     * 绝不打断正在生成的回答。
     */
    knowledgeCandidates: [] as KnowledgeCandidate[],
    /** 缓冲：回答还没完成时先放这里 */
    _queuedCandidates: [] as KnowledgeCandidate[],
    /** 每个候选自己的操作状态（进行中 / 成功 / 失败） */
    candidateState: {} as Record<string, CandidateState>,
    candidateError: {} as Record<string, string>,
    /** 主 turn 队列快照（TURN_QUEUE 事件更新）：运行中 + 排队中 */
    turnQueue: { running: null, queued: [], cancelled: [] } as TurnQueueState,
    /**
     * 等待用户决定是否继续的那次暂停。
     *
     * 不只是预算耗尽：无进展暂停（连续几次调用拿到完全一样的结果）走的是同一条
     * 「继续/停止」通道。所以这里必须原样保留后端给的原因与说明 —— 界面自己猜原因
     * 会把无进展暂停说成「已达迭代上限」。
     */
    pendingContinue: null as {
      id: string;
      used: number;
      max: number;
      /** 后端给的机器可读原因：no_progress / budget（旧后端可能为空） */
      reason: string;
      /** 预算耗尽时进一步区分：iterations / tokens；其它情况为空 */
      budgetKind: string;
      /** 后端给的人话说明；为空时由界面兜底 */
      message: string;
    } | null,
    _msgSeq: 0,
    /** 被折叠进创建卡的调用：call_id → 开发工作区 id（失败时回写创建卡用） */
    _creationGroupByCall: {} as Record<string, string>,
    /** 已折叠的 call_id（这些调用不再单独出工具卡） */
    _suppressedToolCalls: [] as string[],
    /**
     * 正在播入场的消息 id。放在状态里（而不是给消息对象打标记）：
     * 直接改对象属性不会经过响应式代理，界面不会更新。
     */
    freshIds: [] as string[],
    /**
     * 本机发送动作的生命周期台账（契约 5）。
     * 每一次 send 领一个请求身份；受理回执只能把条目 pending → accepted 单向推进，
     * 回执丢失时条目停在 needs-confirm，由查证（by-request 端点）收尾。
     * 有界：只保留最近 50 条。
     */
    sendAttempts: [] as SendAttempt[],
    /**
     * 未决发送（契约 C2/C3、F03）：还没拿到**可靠**受理结论的发送动作，
     * 连同完整提交快照与请求身份一起独立保存。
     *
     * 为什么与 failedSends 分开：failedSends 是「可恢复的失败原文」（要重发或放弃），
     * 未决发送是「这次请求到底有没有被受理还不知道」（要先查证再决定）—— 两者语义不同。
     * 混在一起最危险的后果就是：网络超时被当成「明确未受理」，用户按提示换一个新身份
     * 重发，后端于是真的执行了两次。
     *
     * 这份列表**不做数量裁剪**：用户还没处理过的事实不许因为「超过 50 条」被静默淘汰；
     * 展示按页取（pendingSendsPage），数据一条都不删。
     */
    pendingSends: [] as PendingSendRecord[],
    /** 未决发送写本机存储的结果（null = 最近一次写入成功） */
    pendingSendPersistError: null as string | null,
    /** 读本机未决发送的结果（null = 最近一次读取成功） */
    pendingSendReadError: null as string | null,
    /**
     * 当前「正在确认是否已发送」的界面状态（文案区分「正在确认」与
     * 「发送未确认：后端没有该请求记录」；明确失败走 lastError）。
     */
    sendConfirm: null as SendConfirmState | null,
    /** 各 attempt 的查证定时器（messageId → timer id；非业务状态） */
    _confirmTimers: {} as Record<string, ReturnType<typeof setTimeout>>,
    /**
     * TURN_START 已关联的 request_id（有界）。
     * 「这一轮已经开始」是事件带来的事实：受理回执/查证不得再改运行态，
     * 「后端无记录」的收敛也不得误伤一条真实开始过的轮次。
     */
    startedRequestIds: [] as string[],
    /** 按 turn_id 组织的阶段（契约 §1.3：系统生成，前端只消费，不能自己造） */
    stagesByTurn: {} as Record<string, TurnStage[]>,
    /**
     * 每轮 TURN_END 的权威事实（总耗时 / 状态 / 结束原因）：折叠态不展开也要显示。
     * 初值来自本机留痕（刷新后失败轮的「重试」入口不能消失）。
     */
    turnFacts: loadTurnFactsCache(),
    /** 问题 7 的可用操作失败反馈：按 turn_id 留在那一轮上（不静默、可重试） */
    turnActionFeedback: {} as Record<string, string>,
    /** 正在提交的操作（`turnId:action`）：防重复提交 */
    turnActionBusy: null as string | null,
    /**
     * 意图执行记录（R2 返修二）：确认 / 恢复 / 重试之后，当前话题的历史可能已经过期。
     *
     * 这只是**提示位**，不是数据源：只用来决定「什么时候再走一次既有历史读取」，
     * 不参与任何展示，也不代表本地已经有一条记录。
     */
    intentRecordsStale: false,
    /** 一次历史重读正在进行（多条触发合并成一次，不并发打同一个接口） */
    _intentRecordRefreshBusy: false,
    /**
     * 服务端发起的续作轮（确认 / 恢复 / 重试 / 自动重试）：本机没有「发送动作」，
     * 只能靠 TURN_START 认领。登记后，这一轮首个「消息已落库」的事件 / TURN_END
     * 会用既有历史读取刷新真实记录。
     */
    _intentRecordTurns: [] as string[],
    /** 已经为这些轮做过一次「过程刷新」（STAGE / ASSISTANT 每轮可能很多条，只兑现一次） */
    _intentRecordTurnProgress: [] as string[],
    /**
     * 过程刷新还没返回时又收到了「该刷新」的通知（例如 TURN_END）：不能丢掉这次要求，
     * 当前读取结束后补读一次最新状态（本轮返修）。
     */
    _intentRecordRefreshPending: false,
    /** 上面那次补读要求发起时的话题：话题变了就丢弃，避免旧响应把新话题覆盖 */
    _intentRecordRefreshPendingTopic: null as string | null,
  }),
  getters: {
    /**
     * 有任务在跑就可以停。
     *
     * 不要求 `activeTurnId` 已就位：还没收到 TURN_START 的那一小段时间里，
     * 停止动作会退化为「取消后端当前的 active turn」，同样不会打到排队项。
     */
    canStopTurn: (state): boolean => state.turnRunning,
    /**
     * 本对话当前 pending 的话题申请（等待用户选择话题）。
     *
     * 只读引用统一审批队列（unifiedApprovals.topicPendingForTurn，契约 §2.4）：
     * 本 store 不建立第二套申请状态，处理完 / 队列变化后它自然消失。
     */
    topicPendingApproval(): TopicApplicationPendingView | null {
      const turnId = this.activeTurnId || this.turnQueue.running?.turn_id || "";
      if (!turnId) return null;
      const pending = useUnifiedApprovalsStore().topicPendingForTurn(turnId) ?? null;
      // 只借稳定身份（key + operation/turn），申请正文与决定入口仍只在统一审批队列里
      return pending
        ? {
            key: pending.key,
            approvalId: pending.approvalId,
            operationId: pending.operationId ?? "",
            turnId: pending.turnId || turnId || null,
          }
        : null;
    },
    /** 本对话是否存在等待选择话题的申请（发送限制与等待状态只读这一个派生值）。 */
    topicApprovalPending(): boolean {
      return Boolean(this.topicPendingApproval);
    },
    /** 等待中的话题申请在统一队列里的稳定 key（旧入口用它打开同一申请）。 */
    topicApprovalKey(): string | null {
      return this.topicPendingApproval?.key ?? null;
    },
    /**
     * 本轮话题阶段（D 的弹窗 / 等待行读取；null = 不渲染阶段行，不伪造）。
     *
     * 唯一来源是 TOPIC_PHASE 事件（见 applyTopicPhase）；这里不做任何推断。
     */
    stage(): TopicPhase | null {
      return this.topicStage;
    },
    /**
     * 恢复入口事实（F04）。
     *
     * 优先返回**本轮**的 recoverable_failure 事实；本轮已经结束/没有活动阶段时，
     * 回退到最近一条**持久**未完成恢复事项 —— 恢复入口不随轮次结束消失。
     * 两者都没有时返回 null（界面不渲染、不伪造）。
     */
    recovery(): TopicAnswerRecovery | null {
      if (this.topicRecovery) return this.topicRecovery;
      const pending = this.pendingTopicRecovery;
      if (!pending) return null;
      return {
        recordId: pending.recordId,
        message: pending.message,
        retryable: pending.retryable,
      };
    },
    /** 全部持久未完成话题恢复事项（新的在前；只读派生，不复制给别的 store）。 */
    recoveryItems(): TopicRecoveryItem[] {
      return this.topicRecoveryItems;
    },
    /** 最近一条持久未完成恢复事项（界面「还有一条可重试」的唯一来源）。 */
    pendingTopicRecovery(): TopicRecoveryItem | null {
      return this.topicRecoveryItems[0] ?? null;
    },
    /** 按 record_id 找一条持久恢复事项（没有就是 null，不拿别的凑数）。 */
    topicRecoveryItemFor(): (recordId: string) => TopicRecoveryItem | null {
      return (recordId: string): TopicRecoveryItem | null => {
        const id = String(recordId ?? "").trim();
        if (!id) return null;
        return this.topicRecoveryItems.find((item) => item.recordId === id) ?? null;
      };
    },
    /** 这条恢复是否正在重试（单飞；界面据此禁用重复点击）。 */
    topicRecoveryRetrying(): (recordId: string) => boolean {
      return (recordId: string): boolean => {
        const id = String(recordId ?? "").trim();
        return Boolean(id) && this._topicRetryingRecords.includes(id);
      };
    },
    /**
     * 「本轮等待话题选择」造成的发送限制（**只**针对这条对话的发送动作）。
     *
     * 与既有的运行 / 排队规则（turnRunning、turnQueue）分开表达：
     * 这里只说明限制的来源是本申请，不锁死整个应用、不改草稿内容、不影响其它对话。
     */
    topicSendLock(): {
      active: boolean;
      approvalId: string;
      operationId: string;
      turnId: string;
      reason: string;
      source: "topic_application";
    } | null {
      const pending = this.topicPendingApproval;
      if (!pending) return null;
      return {
        active: true,
        approvalId: pending.approvalId,
        operationId: pending.operationId,
        turnId: pending.turnId ?? this.activeTurnId ?? "",
        reason: "正在等待你选择话题：这条对话的发送暂时不可用，选择之后会自动恢复。",
        source: "topic_application",
      };
    },

    /**
     * 没做完的开发任务 = 还没提交、也还没被放弃的。
     *
     * 「提交」是唯一能证明这件事做完了的机器可读事实：任务一旦提交成功，
     * 工具已经注册进后端，界面就不该再把它列成待办。
     * 「放弃」是另一个终态：结束了、不再执行，同样不属于「没做完」。
     * 列表接口会把已放弃的行也带回来（事实清单），所以这里必须两个条件一起判。
     */
    unfinishedDevTasks: (state): DevTaskRow[] =>
      state.devTasks.filter((task) => !task.submitted && !task.abandoned),
    /** 按乐观消息 id 找发送动作（界面把「重试/放弃/取消」挂回这条消息用）。 */
    sendAttemptForMessage: (state) => (messageId: string): SendAttempt | undefined =>
      state.sendAttempts.find((a) => a.messageId === messageId),
    /** 当前是否处于「正在确认是否已发送」（界面据此区分两种失败文案）。 */
    pendingSendConfirm: (state): SendConfirmState | null => state.sendConfirm,
    /**
     * 未决发送自己的真实原因（F03/F12）：界面直接显示，不自己推断。
     * 不传 id 时取最新的一条；没有未决记录时返回 null。
     */
    unresolvedSendReason:
      (state) =>
      (messageId?: string | null): string | null => {
        const target = messageId
          ? state.pendingSends.find((record) => record.id === messageId)
          : state.pendingSends[state.pendingSends.length - 1];
        return target?.lastError ?? null;
      },
    /**
     * 原话题下还没定论的发送（F03/F12）。
     *
     * 只按**提交快照里的话题**取：切到别的话题不插入、不显示，回到原话题还能看到
     * 并处理（查证 / 同身份重试 / 查看原文 / 明确放弃）。话题为 null 的记录只在
     * 未绑定位置显示 —— 与 failedSendsForTopic 同一套隔离规则。
     */
    unresolvedSendsForTopic:
      (state) =>
      (topicId: string | null): PendingSendRecord[] =>
        state.pendingSends.filter((record) => record.topicId === topicId),
    /**
     * 未决发送的分页视图（F03）：`page` 从 0 开始。
     * 列表本身不做数量裁剪，翻页只改变**展示**哪一段，没有任何一条被删掉。
     */
    pendingSendsPage:
      (state) =>
      (page = 0, pageSize = 20): PendingSendPage => {
        const size = Math.max(1, Math.floor(pageSize));
        const total = state.pendingSends.length;
        const pageCount = Math.max(1, Math.ceil(total / size));
        const safePage = Math.min(Math.max(0, Math.floor(page)), pageCount - 1);
        return {
          items: state.pendingSends.slice(safePage * size, safePage * size + size),
          total,
          page: safePage,
          pageSize: size,
          pageCount,
        };
      },
    /** 某一轮的阶段（按 index 顺序；没有就是空数组 = legacy 平铺） */
    stagesFor: (state) => (turnId?: string | null): TurnStage[] =>
      turnId ? (state.stagesByTurn[turnId] ?? []) : [],
    /** 某一轮 TURN_END 的权威事实（没有 = 还在跑 / 旧记录） */
    factsFor: (state) => (turnId?: string | null): TurnFacts | null =>
      turnId ? (state.turnFacts[turnId] ?? null) : null,
    /**
     * 某一轮的**用户消息**：问题 7 的「重试」要重发的就是它。
     * 旧记录没有 turn_id / 已经不在消息流里 → null（界面据此不显示重试按钮）。
     */
    userMessageFor: (state) => (turnId?: string | null): StreamMessage | null =>
      turnId
        ? (state.messages.find((m) => m.role === "user" && m.turnId === turnId) ?? null)
        : null,
    /**
     * 某个话题下待恢复的失败原文（新的在前）。
     *
     * 只按话题取：失败原文始终属于原话题，切到别的话题不插入、不显示，
     * 回到原话题还能找到（契约 §11.4）。
     * 兼容直接写入 failedSend 的调用方（既有组件/用例会这样造失败事实）：
     * 它没进列表时也一并返回，界面不会因此看不到。
     */
    failedSendsForTopic:
      (state) =>
      (topicId: string | null): FailedSend[] => {
        const list = state.failedSends.filter((record) => record.topicId === topicId);
        const legacy = state.failedSend;
        const known = Boolean(
          legacy &&
            (list.includes(legacy) || (legacy.id && list.some((record) => record.id === legacy.id))),
        );
        if (legacy && legacy.topicId === topicId && !known) return [legacy, ...list];
        return list;
      },
    /** 某个话题下被让位的既有草稿（新的在前）；界面据此提供「取回 / 放弃」入口 */
    displacedDraftsForTopic:
      (state) =>
      (topicId: string | null): DisplacedChatDraft[] =>
        state.chatDraftDisplaced.filter((record) => record.topicId === topicId),
  },
  actions: {
    _nextId() {
      this._msgSeq += 1;
      return `local_${Date.now()}_${this._msgSeq}`;
    },
    /**
     * 立即把内存里的聊天草稿写进本机存储（不等防抖）。
     * 用于离开编辑器 / 页面隐藏这类「可能来不及等 400ms」的时刻。
     */
    flushDraft() {
      chatDraftKeeperFor(this as object)?.flushNow();
    },
    /**
     * 草稿保存失败后的重试：只重写本机存储，
     * **不发送消息、不碰板面、不提交、不调用 QIO**。
     */
    retryDraftSave() {
      chatDraftKeeperFor(this as object)?.retry();
    },
    /**
     * 点击「发送」那一刻定下归属（契约 §10.1）：原话题、原始文字、当时的草稿版本。
     *
     * 组件必须在**清空输入框之前**调用它；send() 会用这次记录发起请求。
     * 所以「等待回执期间切了话题」不会把消息发到别的话题上，
     * 失败原文也不会被放进别的话题的输入框。
     */
    sendAttribution(): SendAttribution {
      const keeper = chatDraftKeeperFor(this as object);
      // 必须**记下来**（recordAttribution 会把归属存进 pendingAttribution），
      // 只 capture 不记录的话 send() 取不到它，就会退化成「按当时的话题」发 —— 那正是要修的竞态。
      if (keeper) return keeper.recordAttribution();
      return {
        draftId: mintSendIdentity(),
        contentVersion: 1,
        resendOf: null,
        topicId: this.currentTopicId,
        text: this.draft,
        draftSeq: 0,
        key: "",
        at: Date.now(),
        recorded: true,
      };
    },
    /**
     * 找到一条待恢复的失败原文。
     *
     * 不传 id 时取当前话题最新的一条（兼容既有调用方）；界面按记录逐条传 id，
     * 所以多条失败可以分别找回、分别放弃，不会互相顶掉。
     */
    _resolveFailedSend(id?: string): FailedSend | null {
      if (id) {
        const listed = this.failedSends.find((record) => record.id === id || record.draftId === id);
        if (listed) return listed;
        /**
         * 兼容记录（既有调用方直接写入 failedSend 的旧形状）：它可能完全没有身份。
         * 有身份但与本次不符时不算命中 —— 否则会取回到别的一次发送的原文。
         */
        const legacy = this.failedSend;
        if (legacy && (!legacy.draftId || legacy.draftId === id || legacy.id === id)) return legacy;
        return null;
      }
      return this.failedSendsForTopic(this.currentTopicId)[0] ?? null;
    },
    /**
     * 把刚放进输入框的原文立刻写进本机存储，并如实回报结果。
     *
     * 为什么要立刻写：找回原文不是发送，之后用户可能马上刷新/关闭；
     * 只等 400ms 防抖的话这一步会丢。写不进本机时必须说清（不许假装能恢复）。
     */
    _flushDraftForRecovery(): { ok: boolean; error?: string } {
      const keeper = chatDraftKeeperFor(this as object);
      if (!keeper) return { ok: false, error: "草稿保护没有装上，刷新后可能取不回这段文字" };
      keeper.flushNow();
      const key = keeper.currentKey;
      if (!key) return { ok: false, error: "本机存储不可用，刷新后可能取不回这段文字" };
      const stored = readDraft(key);
      if (stored && stored.text === this.draft) return { ok: true };
      return {
        ok: false,
        error: this.draftSaveError
          ? `文字没有保存在本机（${this.draftSaveError}）`
          : "文字没有保存在本机，刷新后可能取不回这段文字",
      };
    },
    /**
     * 退出前的聊天草稿准备：立即落盘，并用**实际读回**确认最后输入 / 清空已经生效。
     *
     * `_flushDraftForRecovery` 的校验口径是「存储里必须是同一段非空文字」；
     * 用户把草稿清空时记录会被删掉（读回为 null），这同样是已安全保存的状态。
     * 除这两种情况外一律返回可读失败原因，由退出流程阻止退出并提示重试 / 取消。
     */
    prepareDraftForQuit(): { ok: boolean; detail?: string } {
      const saved = this._flushDraftForRecovery();
      if (saved.ok) return { ok: true };
      const keeper = chatDraftKeeperFor(this as object);
      const key = keeper?.currentKey;
      const clearedSafely =
        typeof key === "string" && key.length > 0 && isBlankText(this.draft) && !readDraft(key);
      if (clearedSafely) return { ok: true };
      return {
        ok: false,
        detail: saved.error
          ? `聊天草稿没有保存到本机：${saved.error}`
          : "聊天草稿没有保存到本机，暂时不能退出",
      };
    },
    /**
     * §12.4 / M3：建立「这一次发送 = 那条失败记录的重发」的**显式关联**。
     *
     * 关联同时带上话题、记录 id、发送身份与**内容版本**：切话题、互换或记录被改写之后，
     * 旧的成功回执只能处理它实际接受的那一版，不许套用到别的记录（反例 02 / 03）。
     */
    _armResendOf(failed: FailedSend): void {
      const keeper = chatDraftKeeperFor(this as object);
      if (!keeper) return;
      keeper.armResendOf({
        recordId: failed.id ?? null,
        draftId: failed.draftId ?? null,
        topicId: failed.topicId,
        contentVersion: failed.contentVersion ?? 1,
        text: failed.text,
      });
    },
    /**
     * 取回某一条失败原文（契约 §10.1 / §11.4）。**不自动发送**。
     *
     * 三条边界：
     * - 只在原话题可用：当前在别的话题时一个字都不改，只回报原因；
     * - 输入框为空就放回，但记录**仍然保留**：它还没成功发出去，只能靠受理成功或
     *   用户明确点「不再保留」清理（合并成「放回即清除」会在刷新后丢掉恢复入口）；
     * - 输入框里已有更新文字时**不覆盖**：两份都保留，取回失败那份走 swapFailedSendText()。
     */
    retryFailedSend(id?: string): { ok: boolean; restored: boolean; reason?: string } {
      const failed = this._resolveFailedSend(id);
      if (!failed) return { ok: false, restored: false, reason: "没有需要取回的失败原文" };
      if (failed.topicId !== this.currentTopicId) {
        return { ok: false, restored: false, reason: "需要回到原话题才能取回这段文字" };
      }
      if (isBlankText(this.draft)) {
        this.draft = failed.text;
        /**
         * §12.4：**显式关联**被取回的失败记录。
         * 用户把原文放回输入框、原样再发一次时，那次新发送的归属沿用**记录里已有的 draftId**
         * （这正是「找回失败原文后主动重发」的语义关联）；受理成功只清这一条。
         * 手动敲同样的一段字不会命中这条路径（没有显式关联）。
         */
        this._armResendOf(failed);
        const saved = this._flushDraftForRecovery();
        return saved.ok
          ? { ok: true, restored: true }
          : { ok: true, restored: true, reason: "原文已放回输入框，但" + (saved.error ?? "没有保存在本机") };
      }
      if (normalizeSendText(this.draft) === normalizeSendText(failed.text)) {
        // 原文已经在输入框里（例如失败后自动放回、或回来时草稿被恢复）：不必再放一次。
        // 失败事实仍保留 —— 它还没有成功发出去，不能假装已经解决。
        this._armResendOf(failed);
        return { ok: true, restored: false, reason: "原文已经在输入框里" };
      }
      return {
        ok: false,
        restored: false,
        reason: "输入框里已有更新文字，没有覆盖（两份都保留，可以互换取回原文）",
      };
    },
    /**
     * 把失败原文与当前输入**互换**：两份文字都保留，谁都不被丢掉。
     *
     * 只在用户明确点「互换」时调用（不是失败后的自动行为），也不拼接、不改写、不发送。
     * 互换之后这条记录里放的是刚才输入框里的那份文字 —— 它同样还没有成功发出去，
     * 所以记录继续保留，直到真正发送成功或用户明确放弃。
     */
    swapFailedSendText(id?: string): { ok: boolean; swapped: boolean; reason?: string } {
      const failed = this._resolveFailedSend(id);
      if (!failed) return { ok: false, swapped: false, reason: "没有需要取回的失败原文" };
      if (failed.topicId !== this.currentTopicId) {
        return { ok: false, swapped: false, reason: "需要回到原话题才能取回这段文字" };
      }
      const current = this.draft;
      if (isBlankText(current)) {
        // 输入框本来就是空的：直接放回，不需要互换（等价于「找回原文」，同样建立显式关联）
        this.draft = failed.text;
        this._armResendOf(failed);
        const saved = this._flushDraftForRecovery();
        return saved.ok
          ? { ok: true, swapped: false }
          : { ok: true, swapped: false, reason: "原文已放回输入框，但" + (saved.error ?? "没有保存在本机") };
      }
      const keeper = chatDraftKeeperFor(this as object);
      const next: FailedSend = {
        ...failed,
        text: current,
        draftSeq: keeper?.currentSeq ?? failed.draftSeq ?? 0,
        /**
         * M3：这条记录的正文被换成另一份了 —— **内容版本 +1**。
         * 还在飞的旧重发只持有旧版本，回执回来时不许删掉这条记录（反例 02）。
         */
        contentVersion: (failed.contentVersion ?? 1) + 1,
      };
      if (failed.id && this.failedSends.some((record) => record.id === failed.id)) {
        this.failedSends = this.failedSends.map((record) => (record.id === failed.id ? next : record));
      } else {
        // 兼容直接写入 failedSend 的调用方：镜像跟着换过来的那份文字走
        this.failedSend = next;
      }
      /**
       * M3：正文与版本都变了，指向这条记录的旧显式关联随之失效
       * （它记的是互换前那一版的正文，不能再用它来清这条记录）。
       */
      chatDraftKeeperFor(this as object)?.disarmResend(failed.id ?? null);
      this.draft = failed.text;
      this._flushDraftForRecovery();
      this._persistFailedSends();
      return { ok: true, swapped: true };
    },
    /**
     * 不再保留某一条失败原文（用户明确操作）：只清掉这条失败事实与原因，
     * **不删草稿、不清输入框、不发送、不碰板面**。
     */
    discardFailedSend(id?: string) {
      const target = this._resolveFailedSend(id);
      if (!target) return;
      const listed = Boolean(target.id && this.failedSends.some((record) => record.id === target.id));
      const wasMirror =
        this.failedSend === target || (Boolean(target.id) && this.failedSend?.id === target.id);
      if (listed) {
        this.failedSends = this.failedSends.filter((record) => record.id !== target.id);
      }
      // M3：这条记录被用户明确放弃，指向它的显式重发关联一并失效
      chatDraftKeeperFor(this as object)?.disarmResend(target.id ?? null);
      // 被放弃的正是镜像时先清掉它：它已经不在列表里，同步逻辑不能继续把它当外部事实保留
      if (wasMirror) {
        this.failedSend = null;
        this.failedSendError = null;
      }
      this._persistFailedSends();
    },
    /**
     * 把失败原文写进本机存储（契约 §11.4：必须经得起刷新与关闭重开）。
     *
     * 写失败时保留内存记录并如实回报错误（界面会说「刷新后可能取不回」），
     * 绝不显示成已经保存好。
     */
    _persistFailedSends() {
      const ids = new Set<string>();
      for (const record of this.failedSends) if (record.id) ids.add(record.id);
      const errors: Record<string, string> = {};
      for (const [key, value] of Object.entries(this.failedSendErrors)) {
        if (ids.has(key)) errors[key] = value;
      }
      this.failedSendErrors = errors;
      const legacy = this.failedSend;
      /**
       * 兼容：直接写入 failedSend 的调用方（既有组件/用例）给的记录不在列表里 ——
       * 保留它，不用列表去覆盖别人给的事实。除此之外镜像就是列表里最新的一条；
       * 被移除/被替换的记录不能继续留在镜像里（否则界面会把已经放弃的原文又显示出来）。
       */
      const legacyUnknown = Boolean(
        legacy &&
          !this.failedSends.includes(legacy) &&
          !(legacy.id && this.failedSends.some((record) => record.id === legacy.id)),
      );
      const result = writeFailedSendStateToStorage(this.failedSends, errors);
      this.failedSendPersistError = result.error;
      if (legacyUnknown) return;
      const newest = this.failedSends[0] ?? null;
      this.failedSend = newest;
      this.failedSendError = newest?.id ? this.failedSendErrors[newest.id] ?? null : null;
    },
    /**
     * 重新读一次本机保存的失败原文（契约 M7）：**只读** —— 不发送、不重试、不提交、不动板面。
     *
     * 与 retryDraftSave（重写本机聊天草稿）是两件事：这里处理的是「读不出来」。
     * 读出来的记录与内存里已有的记录**按 id 合并**：内存里更新 / 更多的记录不被覆盖，
     * 只补进内存里没有的那些。读失败时 failedSendReadError 给出真实原因 ——
     * 零条 + 读取失败必须能被界面说成「读取失败」，而不是「原文已丢失」或「已经恢复」。
     */
    retryFailedSendRestore(): { ok: boolean; restored: number; error: string | null } {
      const persisted = readFailedSendStateFromStorage();
      this.failedSendReadError = persisted.error;
      if (persisted.error) return { ok: false, restored: 0, error: persisted.error };
      const known = new Set<string>();
      for (const record of this.failedSends) if (record.id) known.add(record.id);
      const added: FailedSend[] = [];
      const errors: Record<string, string> = { ...this.failedSendErrors };
      for (const item of persisted.records) {
        if (item.id && known.has(item.id)) continue;
        const record = asFailedSend(item);
        added.push(record);
        if (record.id && item.error) errors[record.id] = item.error;
      }
      if (added.length) {
        this.failedSends = trimFailedSendsPerTopic([...this.failedSends, ...added]);
        this.failedSendErrors = errors;
        if (!this.failedSend) {
          const newest = this.failedSends[0] ?? null;
          this.failedSend = newest;
          this.failedSendError = newest?.id ? errors[newest.id] ?? null : null;
        }
      }
      return { ok: true, restored: added.length, error: null };
    },
    /**
     * 登记一份「被让位」的既有草稿（反例 11a）：只登记、只写本机，不改输入框、不发送。
     * 由草稿保存器在首次话题迁移发现两份同时存在时调用。
     */
    _registerDisplacedChatDraft(entry: {
      topicId: string | null;
      key: string;
      text: string;
      seq: number;
    }): void {
      if (isBlankText(entry.text)) return;
      const record: DisplacedChatDraft = {
        id: mintDisplacedDraftId(),
        topicId: entry.topicId,
        key: entry.key,
        text: entry.text,
        seq: entry.seq,
        at: Date.now(),
      };
      this.chatDraftDisplaced = [record, ...this.chatDraftDisplaced];
      const result = writeDisplacedDrafts(this.chatDraftDisplaced);
      if (result.error) {
        this.draftSaveStatus = "error";
        this.draftSaveError = result.error;
      }
    },
    /**
     * 取回一份被让位的既有草稿（反例 11a）：**只取回，不发送、不重试、不提交**。
     *
     * 与失败原文的「互换」同一套语义：输入框里已经有字时两份**互换**（谁都不丢），
     * 输入框本来就空时直接放回，这份登记随之消失。只在它所属的话题可用。
     */
    restoreDisplacedDraft(id?: string): { ok: boolean; swapped: boolean; reason?: string } {
      const target = id
        ? this.chatDraftDisplaced.find((record) => record.id === id) ?? null
        : this.displacedDraftsForTopic(this.currentTopicId)[0] ?? null;
      if (!target) return { ok: false, swapped: false, reason: "没有被让位的既有草稿" };
      if (target.topicId !== this.currentTopicId) {
        return { ok: false, swapped: false, reason: "需要回到原话题才能取回这份草稿" };
      }
      const keeper = chatDraftKeeperFor(this as object);
      const current = this.draft;
      if (isBlankText(current)) {
        this.chatDraftDisplaced = this.chatDraftDisplaced.filter((record) => record.id !== target.id);
        this.draft = target.text;
      } else {
        const swappedRecord: DisplacedChatDraft = {
          ...target,
          text: current,
          seq: keeper?.currentSeq ?? target.seq,
          at: Date.now(),
        };
        this.chatDraftDisplaced = this.chatDraftDisplaced.map((record) =>
          record.id === target.id ? swappedRecord : record,
        );
        this.draft = target.text;
      }
      // 取回的那份立刻落盘（不等防抖）：刷新/关闭也不丢
      keeper?.flushNow();
      const result = writeDisplacedDrafts(this.chatDraftDisplaced);
      if (result.error) {
        this.draftSaveStatus = "error";
        this.draftSaveError = result.error;
      }
      return { ok: true, swapped: !isBlankText(current) };
    },
    /**
     * 用户明确放弃一份被让位的既有草稿：只清这条登记，**不动输入框、不发送**。
     * 删除结果如实回报：删不掉时保留登记并显示真实原因。
     */
    discardDisplacedDraft(id?: string): void {
      const target = id
        ? this.chatDraftDisplaced.find((record) => record.id === id) ?? null
        : this.displacedDraftsForTopic(this.currentTopicId)[0] ?? null;
      if (!target) return;
      const next = this.chatDraftDisplaced.filter((record) => record.id !== target.id);
      const result = writeDisplacedDrafts(next);
      if (result.error) {
        this.draftSaveStatus = "error";
        this.draftSaveError = result.error;
        return;
      }
      this.chatDraftDisplaced = next;
    },
    /**
     * 恢复 / 关闭重开之后，按记录**重建**「恢复原文后发送」的显式关联（反例 14）。
     *
     * 只在两件事同时成立时重建：输入框里的内容确实是**从本机存储装回来的**（不是用户手打），
     * 并且它在当前话题下**只对得上一条**失败记录 —— 多条同正文时无法判定，宁可不动，
     * 也不按文字猜测该清哪一条。
     */
    _rearmResendForRestoredDraft(): void {
      const keeper = chatDraftKeeperFor(this as object);
      if (!keeper || !keeper.loadedFromStorage) return;
      if (isBlankText(this.draft)) return;
      const matches = this.failedSendsForTopic(this.currentTopicId).filter(
        (record) => normalizeSendText(record.text) === normalizeSendText(this.draft),
      );
      if (matches.length !== 1) return;
      this._armResendOf(matches[0]);
    },
    /**
     * 这次发送属于哪个话题（契约 §11.5 / §12.3）。
     *
     * 归属**只由发送自己携带**（attribution.topicId），在迁移（bind）那一刻就更新为真实话题：
     * - 失败发生在用户切到别的话题、或页面状态是什么，都不能改变它；
     * - **不许把「用户此刻正在看的话题」当兜底**（§12.3 反例：未绑定→A→切 B→失败，归属必须仍是 A）；
     * - 之后才在 keeper 的存储位置上补一次确认（迁移后的键属于哪个话题）。
     */
    _failedSendTopicFor(attribution: SendAttribution): string | null {
      if (attribution.topicId !== null) return attribution.topicId;
      const keeper = chatDraftKeeperFor(this as object);
      const location = keeper?.locationOf(attribution.draftId);
      if (location) {
        const topic = keeper?.topicForKey(location.key);
        if (topic !== undefined && topic !== null) return topic;
      }
      return null;
    },
    /**
     * 记下一次失败事实（原文 + 原因 + 归属身份 + 请求身份），并立刻写进本机存储。
     *
     * 同一次发送动作（同一个 clientRequestId）只留**一条**记录：原请求失败、随后用
     * 同一个身份重试又失败时，更新这一条而不是再堆一条 —— 否则「一份原文」会在恢复
     * 入口里出现两次，用户还得在两条里挑。
     */
    _recordFailedSend(
      attribution: SendAttribution,
      reason: string,
      options: { attempt?: SendAttempt; failure?: "rejected" | "unknown" } = {},
    ): FailedSend {
      const clientRequestId = options.attempt?.clientRequestId;
      const existing = clientRequestId
        ? this.failedSends.find((item) => item.clientRequestId === clientRequestId)
        : undefined;
      if (existing) {
        const next: FailedSend = {
          ...existing,
          // 原文与归属都用这次（重试）实际提交的那一份：它们是同一次发送的事实
          topicId: this._failedSendTopicFor(attribution),
          text: attribution.text,
          draftSeq: attribution.draftSeq,
          contentVersion: attribution.contentVersion ?? existing.contentVersion ?? 1,
          failure: options.failure ?? existing.failure ?? "rejected",
          attachmentIds: options.attempt?.snapshot?.attachmentIds ?? existing.attachmentIds,
          at: existing.at,
        };
        this.failedSends = this.failedSends.map((item) =>
          item.id === existing.id ? next : item,
        );
        if (next.id) this.failedSendErrors = { ...this.failedSendErrors, [next.id]: reason };
        this.failedSend = next;
        this.failedSendError = reason;
        this._persistFailedSends();
        return next;
      }
      const record: FailedSend = {
        id: mintFailedSendId(),
        draftId: attribution.draftId,
        topicId: this._failedSendTopicFor(attribution),
        text: attribution.text,
        draftSeq: attribution.draftSeq,
        /** M3：失败记录也带内容版本，成功清理时按 (身份|记录, 版本, 话题) 精确匹配 */
        contentVersion: attribution.contentVersion ?? 1,
        clientRequestId,
        failure: options.failure ?? "rejected",
        attachmentIds: options.attempt?.snapshot?.attachmentIds,
        at: Date.now(),
      };
      this.failedSends = trimFailedSendsPerTopic([record, ...this.failedSends]);
      if (record.id) {
        this.failedSendErrors = { ...this.failedSendErrors, [record.id]: reason };
      }
      this.failedSend = record;
      this.failedSendError = reason;
      this._persistFailedSends();
      return record;
    },
    /**
     * 受理成功：只清理**实际被这次发送接受**的失败原文（契约 §11.4 / §12.4）。
     *
     * **不做「文字相同」匹配**（§12.4 反例：同话题两次发送同一段话，
     * 后一次先失败、前一次随后成功 —— 前一次的成功不能按文字把后一次的失败记录删掉）。
     *
     * M3：匹配是**三重**的 —— 记录（resendOf）或身份（draftId）一致，**且**内容版本一致，
     * **且**话题一致（话题取迁移后的归属）。互换改写记录、切话题后手打相同文字都不会命中。
     * 旧格式没有身份、没有版本的记录**保留**，不按文字猜测批量删。
     *
     * 找回失败原文后**主动重发**是一条新的发送（新归属）；它的成功处理只清它自己。
     */
    _clearFailedSendsAccepted(attribution: SendAttribution, message: string): void {
      void message;
      const version = attribution.contentVersion ?? 1;
      const cleared: string[] = [];
      const kept: FailedSend[] = [];
      for (const record of this.failedSends) {
        /**
         * M3：成功只许处理它**实际接受**的那一版：
         * (recordId | draftId) + contentVersion + topicId 三者同时成立才算这条记录被发出去。
         *
         * - 身份（draftId）对得上但内容版本已经往前走（用户在此期间互换过）→ **保留**（反例 02）；
         * - 记录属于别的话题（切话题后手动输入相同文字）→ **保留**（反例 03，不许按文字匹配）；
         * - 显式重发关联（resendOf）指向的记录同样要过版本与话题两道关。
         * - 老格式没有身份、没有版本的记录一律**保留**（不按文字猜测批量删）。
         */
        const sameVersion = (record.contentVersion ?? 1) === version;
        const sameTopic = record.topicId === attribution.topicId;
        const sameAttempt = Boolean(
          record.draftId && attribution.draftId && record.draftId === attribution.draftId,
        );
        const linked = Boolean(
          attribution.resendOf && record.id && record.id === attribution.resendOf,
        );
        if ((linked || sameAttempt) && sameVersion && sameTopic) {
          if (record.id) cleared.push(record.id);
          continue;
        }
        kept.push(record);
      }
      if (!cleared.length) return;
      this.failedSends = kept;
      const keeper = chatDraftKeeperFor(this as object);
      if (keeper) for (const id of cleared) keeper.disarmResend(id);
      const first = this.failedSend;
      if (
        first &&
        kept.every((record) => record.id !== first?.id) &&
        first.draftId === attribution.draftId &&
        (first.contentVersion ?? 1) === version &&
        first.topicId === attribution.topicId
      ) {
        this.failedSend = null;
        this.failedSendError = null;
      }
      this._persistFailedSends();
    },
    /**
     * 话题从「还没确定」变成真实话题：属于这次发送的失败原文跟着迁移（契约 §11.5）。
     * 与草稿迁移同一条规则 —— 用户在那次发送里说的话属于这个话题，
     * 不该因为记录写在占位位置就找不回来。
     */
    adoptUnboundFailedSends(topicId: string) {
      if (!topicId) return;
      const keeper = chatDraftKeeperFor(this as object);
      /**
       * 未决发送与失败原文同一套迁移规则（F03）：只有**本次会话确实由本机这次未绑定
       * 发送产生**的记录才跟着进真实话题。从本机恢复出来、与本次发送无关的历史记录
       * 留在未绑定位置，等用户自己处理 —— 不许被无条件吸收进任意新话题。
       *
       * 注意只改**归属话题**（界面回哪个话题能找到它），不动提交快照里的请求话题：
       * 重试必须原样复用原请求语义（topic_id=null），不能因为绑定就改向。
       */
      if (this.pendingSends.some((record) => record.topicId === null)) {
        let moved = false;
        this.pendingSends = this.pendingSends.map((record) => {
          if (record.topicId !== null) return record;
          if (!keeper?.knowsSendIdentity(record.snapshot.draftId)) return record;
          moved = true;
          return { ...record, topicId, updatedAt: Date.now() };
        });
        if (moved) this._flushPendingSends();
      }
      if (!this.failedSends.some((record) => record.topicId === null)) return;
      /**
       * 反例 11(c)：**不把所有历史未绑定失败无条件搬到任意新话题**。
       * 只搬「本次会话确实由本机这次未绑定发送产生」的记录（有本机发送身份映射）；
       * 从本机恢复出来、与本次发送无关的历史记录留在原处，等用户自己处理。
       */
      this.failedSends = this.failedSends.map((record) =>
        record.topicId === null && keeper?.knowsSendIdentity(record.draftId)
          ? { ...record, topicId }
          : record,
      );
      // M3：话题变了，记着旧话题的显式关联不能再套用（重发关联必须约束话题）
      chatDraftKeeperFor(this as object)?.disarmResend();
      this._persistFailedSends();
    },
    /**
     * 设置锚点话题。name/fragment 可选：传入则刷新话题名与锚点片段，
     * 未传则保留现有值（向后兼容）。
     */
    setAnchor(
      topicId: string,
      fragmentId?: string | null,
      name?: string | null,
      fragment?: { id: string; title: string | null } | null,
      historic?: boolean,
    ) {
      this.currentTopicId = topicId;
      this.topicName = name !== undefined ? name : this.topicName;
      this.anchorFragmentId = fragmentId ?? null;
      this.anchorFragment = fragment !== undefined ? fragment : this.anchorFragment;
      if (historic !== undefined) this.anchorHistoric = historic;
    },
    /**
     * 切换起点并同步可见消息。
     *
     * 「从这里继续」成功只更新锚点是不够的：消息列表还是上一个话题的对话，
     * 界面显示的内容与真实起点不一致（实测：切到空话题后后端 0 条消息，
     * 界面仍显示上一个话题的 16 条，刷新才对）。所以锚点真的变了就重新拉一次。
     */
    async setAnchorAndSync(
      topicId: string,
      fragmentId?: string | null,
      name?: string | null,
      fragment?: { id: string; title: string | null } | null,
      historic?: boolean,
    ) {
      const before = `${this.currentTopicId ?? ""}|${this.anchorFragmentId ?? ""}|${this.anchorHistoric}`;
      this.setAnchor(topicId, fragmentId, name, fragment, historic);
      const after = `${this.currentTopicId ?? ""}|${this.anchorFragmentId ?? ""}|${this.anchorHistoric}`;
      if (before !== after) await this.loadHistory();
    },
    /**
     * 登记一个话题申请（来自 APPROVAL_REQUIRED / RESYNC 恢复）。
     *
     * 只记身份、动作与目标，供 APPROVAL_RESULT（legacy 事件不带 kind / payload）
     * 认结局并驱动一次性草稿跟随；**不产生任何可执行建议** ——
     * 申请正文与决定入口都在统一审批队列（unifiedApprovals）里。
     */
    registerTopicApplication(entry: {
      approvalId: string;
      kind: "topic_switch" | "topic_create";
      turnId?: string | null;
      targetTopicId?: string | null;
      /** P1-05 稳定操作身份（payload.operation_id；旧后端为空串）。 */
      operationId?: string | null;
      paramVersion?: number | null;
      baseNavVersion?: number | null;
      /** F12：申请起点的话题 / 片段（草稿跟随身份绑定；缺失 null）。 */
      fromTopicId?: string | null;
      fromFragmentId?: string | null;
    }) {
      const id = String(entry?.approvalId ?? "");
      if (!id) return;
      const record = {
        approvalId: id,
        kind: entry.kind,
        turnId: entry.turnId ?? null,
        targetTopicId: entry.targetTopicId ?? null,
        operationId: String(entry.operationId ?? "").trim(),
        paramVersion:
          typeof entry.paramVersion === "number" && Number.isFinite(entry.paramVersion)
            ? entry.paramVersion
            : null,
        baseNavVersion:
          typeof entry.baseNavVersion === "number" && Number.isFinite(entry.baseNavVersion)
            ? entry.baseNavVersion
            : null,
        fromTopicId: String(entry.fromTopicId ?? "").trim() || null,
        fromFragmentId: String(entry.fromFragmentId ?? "").trim() || null,
      };
      this._topicApplications = [
        ...this._topicApplications.filter((item) => item.approvalId !== id),
        record,
      ].slice(-20);
    },
    /** 查（不消费）某个审批 id 的话题申请登记；不是话题申请时返回 null。 */
    topicApplicationFor(approvalId: string) {
      const id = String(approvalId ?? "");
      if (!id) return null;
      return this._topicApplications.find((item) => item.approvalId === id) ?? null;
    },
    /**
     * 按稳定操作身份查本地话题申请登记（F12：TOPIC_PHASE 迟到时补武装草稿跟随）。
     * 只认**唯一**一条：同一 operation 出现多条时返回最新登记，不合并、不猜。
     */
    topicApplicationForOperation(operationId: string) {
      const id = String(operationId ?? "").trim();
      if (!id) return null;
      for (let i = this._topicApplications.length - 1; i >= 0; i -= 1) {
        if (this._topicApplications[i].operationId === id) return this._topicApplications[i];
      }
      return null;
    },
    /** 某个审批 id 已经有结局：本地登记不再需要（幂等）。 */
    dropTopicApplication(approvalId: string) {
      const id = String(approvalId ?? "");
      if (!id) return;
      this._topicApplications = this._topicApplications.filter((item) => item.approvalId !== id);
    },
    /** 一轮结束 / 重置：清掉这一轮的话题申请登记与未消费的草稿跟随。 */
    clearTopicApplicationsForTurn(turnId?: string | null) {
      const tid = String(turnId ?? "").trim();
      if (!tid) {
        this._topicApplications = [];
        this._topicDraftFollow = null;
        this._releaseFollowBindHold();
        this.resetTopicPhase();
        this.clearDeferredFormalAnswers();
        return;
      }
      this.clearDeferredFormalAnswers(tid);
      this._topicApplications = this._topicApplications.filter((item) => item.turnId !== tid);
      const follow = this._topicDraftFollow;
      if (follow && (!follow.turnId || follow.turnId === tid)) {
        this._topicDraftFollow = null;
        this._releaseFollowBindHold();
      }
      // 阶段只属于这一轮：轮结束 / 权威队列已空闲时收口，避免下一轮读到上一轮的阶段。
      if (!this.topicStageTurnId || this.topicStageTurnId === tid) this.resetTopicPhase();
    },
    /** 当前草稿版本（草稿保存器的单调写入序号；武装/迁移复核用）。 */
    _draftVersion(): number {
      return chatDraftKeeperFor(this as object)?.currentSeq ?? 0;
    },
    /**
     * 话题申请已获批准（或正在执行）：武装**一次性**草稿跟随（F12）。
     *
     * 只记录身份与「武装时草稿仍是哪一版」，不移动任何文字、不改归属。
     * 没有稳定 operation_id（旧后端 / 旧事件）时**不武装**：草稿留在原话题，
     * 绝不用「目标未知」去通配下一次任意导航。
     */
    armTopicDraftFollow(input: {
      operationId?: string | null;
      approvalId?: string | null;
      paramVersion?: number | null;
      turnId?: string | null;
      kind?: "topic_switch" | "topic_create";
      expectedTargetTopicId?: string | null;
      fromTopicId?: string | null;
      fromFragmentId?: string | null;
    } = {}) {
      const operationId = String(input.operationId ?? "").trim();
      this._releaseFollowBindHold();
      if (!operationId) {
        // 没有操作身份：无法与权威结果对应 → 不武装（安全侧：草稿留原话题）
        this._topicDraftFollow = null;
        return;
      }
      this._topicDraftFollow = {
        operationId,
        approvalId: String(input.approvalId ?? "").trim() || null,
        paramVersion:
          typeof input.paramVersion === "number" && Number.isFinite(input.paramVersion)
            ? input.paramVersion
            : null,
        turnId: String(input.turnId ?? "").trim(),
        kind: input.kind === "topic_create" ? "topic_create" : "topic_switch",
        expectedTargetTopicId: String(input.expectedTargetTopicId ?? "").trim() || null,
        fromTopicId: String(input.fromTopicId ?? "").trim() || null,
        fromFragmentId: String(input.fromFragmentId ?? "").trim() || null,
        draftSeq: this._draftVersion(),
        draftText: String(this.draft ?? ""),
        consumed: false,
        lastSeq: null,
      };
    },
    /** 清除草稿跟随（拒绝 / 失效 / 失败 / 取消 / 一轮结束）：草稿归属不再改变。 */
    clearTopicDraftFollow() {
      this._topicDraftFollow = null;
      this._releaseFollowBindHold();
    },
    /**
     * 按「本次操作失败/失效」收口跟随：只清与这条操作（或这一轮）对应的标记。
     *
     * 别的操作/别的轮的跟随不受影响（不误解锁、不误清）。
     */
    clearTopicDraftFollowForOperation(input: {
      operationId?: string | null;
      turnId?: string | null;
    } = {}) {
      const follow = this._topicDraftFollow;
      if (!follow) return;
      const operationId = String(input.operationId ?? "").trim();
      const turnId = String(input.turnId ?? "").trim();
      if (operationId && follow.operationId && follow.operationId !== operationId) return;
      if (!operationId && turnId && follow.turnId && follow.turnId !== turnId) return;
      this._topicDraftFollow = null;
      this._releaseFollowBindHold();
    },
    /**
     * 权威话题操作成功结果（ANCHOR origin=topic_operation）→ 迁移一次草稿。
     *
     * 判定顺序（契约 §3.6 + Lead 冻结的 ANCHOR 字段）：
     * 1. 有已武装的跟随，且尚未消费；
     * 2. 事件来自真实话题操作（origin=topic_operation），operation_id 与武装时一致
     *    （手动导航不伪造 operation_id，因此永远不会命中）；
     * 3. 事件 seq 不旧于已见值（重复 / 乱序不迁移）；
     * 4. 迁移前复核：草稿仍非空、版本未被用户新编辑覆盖、正文仍是武装时那一份；
     * 5. 目标以事件给出的**真实目标**为准（create 的目标未知由此补全）。
     *
     * 无论迁移是否发生，权威结果只处理一次（consumed）；返回迁移结果供事件层记录。
     */
    applyAuthoritativeTopicAnchor(input: {
      origin?: unknown;
      operationId?: unknown;
      approvalId?: unknown;
      paramVersion?: unknown;
      turnId?: unknown;
      topicId?: unknown;
      fragmentId?: unknown;
      navVersion?: unknown;
      seq?: unknown;
    }): { applied: boolean; migrated: boolean; reason: string } {
      const follow = this._topicDraftFollow;
      if (!follow || follow.consumed) return { applied: false, migrated: false, reason: "no_follow" };
      const origin = String(input.origin ?? "").trim();
      if (origin !== "topic_operation") {
        return { applied: false, migrated: false, reason: "not_authoritative" };
      }
      const operationId = String(input.operationId ?? "").trim();
      if (!operationId || !follow.operationId || operationId !== follow.operationId) {
        return { applied: false, migrated: false, reason: "operation_mismatch" };
      }
      /**
       * 审批确认身份（Lead 裁决 F12）：
       * * 双方都有 approval_id 且相等 → 同一次确认（即使用户在弹窗里改名让
       *   param_version 从 v1 推进到 v2，也照常迁移一次）；
       * * 双方都有 approval_id 但不等 → 不是这次确认，不迁移、不消费；
       * * 有一方缺失（旧后端 / 直接执行）→ 退回 operation_id + param_version 匹配。
       */
      const approvalRaw = input.approvalId;
      const approvalId = String(approvalRaw ?? "").trim();
      const armedApprovalId = String(follow.approvalId ?? "").trim();
      let approvalMatched = false;
      if (armedApprovalId && approvalId) {
        if (approvalId !== armedApprovalId) {
          return { applied: false, migrated: false, reason: "approval_mismatch" };
        }
        approvalMatched = true;
      }
      /**
       * 参数版本是批准身份的一部分：同一 operation 的**另一个参数版本**成功
       * （改名 / 改目标后的新批准）不是本次武装的那一份，不迁移、不消费。
       * 两边都有版本号才比较（旧后端缺失时不猜）；审批确认已匹配时不比较。
       */
      const paramRaw = input.paramVersion;
      const paramVersion =
        typeof paramRaw === "number" && Number.isFinite(paramRaw) ? Math.trunc(paramRaw) : null;
      if (
        !approvalMatched &&
        paramVersion !== null &&
        follow.paramVersion !== null &&
        paramVersion !== follow.paramVersion
      ) {
        return { applied: false, migrated: false, reason: "param_version_mismatch" };
      }
      const seqRaw = input.seq;
      const seq = typeof seqRaw === "number" && Number.isFinite(seqRaw) ? Math.trunc(seqRaw) : null;
      if (seq !== null && follow.lastSeq !== null && seq <= follow.lastSeq) {
        return { applied: false, migrated: false, reason: "stale_seq" };
      }
      const topicId = String(input.topicId ?? "").trim();
      if (!topicId) return { applied: false, migrated: false, reason: "no_target" };
      // 权威结果只处理一次：迟到的重复事件不再迁移
      follow.consumed = true;
      if (seq !== null) follow.lastSeq = seq;
      this._topicDraftFollow = null;
      // 迁移前复核：仍是同一份「待迁移」草稿，且版本没有被用户新编辑覆盖
      const draftText = String(this.draft ?? "");
      if (!draftText.trim()) return { applied: true, migrated: false, reason: "draft_blank" };
      if (this._draftVersion() !== follow.draftSeq) {
        return { applied: true, migrated: false, reason: "draft_version_changed" };
      }
      if (draftText !== follow.draftText) {
        return { applied: true, migrated: false, reason: "draft_text_changed" };
      }
      const keeper = chatDraftKeeperFor(this as object);
      if (!keeper) return { applied: true, migrated: false, reason: "no_keeper" };
      const moved = keeper.migrateFollowedDraft({
        topicId,
        expectedText: follow.draftText,
        expectedSeq: follow.draftSeq,
      });
      return { applied: true, migrated: moved.moved, reason: moved.reason };
    },

    /** R2：登记一个已知失效 / 被拒绝 / 被新导航替代的话题操作 id（有界，幂等）。 */
    rememberInvalidTopicOperation(operationId?: unknown) {
      const id = normalizePositionId(operationId);
      if (!id) return;
      if (this._invalidTopicOperationIds.includes(id)) return;
      // 有界：只保留最近 200 条；1 条已失效操作迟到的成功事件同样不得生效。
      this._invalidTopicOperationIds = [...this._invalidTopicOperationIds.slice(-199), id];
    },
    /** R2：该操作是否已被判定失效 / 被新导航替代（迟到的成功事件整条拒绝）。 */
    isTopicOperationInvalid(operationId?: unknown): boolean {
      const id = normalizePositionId(operationId);
      return Boolean(id) && this._invalidTopicOperationIds.includes(id as string);
    },

    /**
     * R2/R16：采用一份服务器权威位置快照（/api/runtime/state 的 anchor）。
     *
     * 新后端快照是一整份 §3.1 position wire（含 position_version / position_identity）：
     * 必须走唯一入口 acceptPositionState("snapshot")；旧后端没有这两类字段时保留 R2 的
     * nav_version 兼容规则（legacy 路径，reason=legacy_nav_order）。
     */
    applyAuthoritativePositionSnapshot(
      anchor?: RuntimeAnchorSnapshot | Record<string, unknown> | null,
      instanceId?: string | null,
    ): { applied: boolean; reason: string; keptNewerLocal: boolean } {
      if (!anchor || typeof anchor !== "object") {
        return { applied: false, reason: "no_snapshot", keptNewerLocal: false };
      }
      const record = anchor as Record<string, unknown>;
      const nestedRaw = record.position;
      const nested =
        nestedRaw && typeof nestedRaw === "object" && !Array.isArray(nestedRaw)
          ? (nestedRaw as Record<string, unknown>)
          : null;
      const version = normalizePositionInt(
        readTopicPositionField(nested ?? record, "positionVersion", "position_version"),
      );
      const identity = normalizePositionId(
        readTopicPositionField(nested ?? record, "positionIdentity", "position_identity"),
      );
      if (version !== null || identity !== null) {
        const result = this.acceptPositionState(
          { ...record, ...(instanceId ? { instance_id: instanceId } : {}) },
          "snapshot",
        );
        return { applied: result.adopted, reason: result.reason, keptNewerLocal: false };
      }
      return this._applyLegacyPositionSnapshot(record, instanceId);
    },

    /**
     * R2 旧后端兼容：快照没有 position_version / position_identity 时的 nav_version 规则。
     *
     * 快照是权威的 position / pending 来源；但若本地已经有**更新**的实时位置
     * （navVersion 更大），不倒退 —— 只按快照更新待接续提示并补齐缺失字段。
     * 旧实例的本地 seq 不复用：快照没有 seq，采用快照后 seq 如实置 null。
     */
    _applyLegacyPositionSnapshot(
      record: Record<string, unknown>,
      instanceId?: string | null,
    ): { applied: boolean; reason: string; keptNewerLocal: boolean } {
      const topicId = normalizePositionId(readTopicPositionField(record, "topicId", "topic_id"));
      if (!topicId) return { applied: false, reason: "no_topic", keptNewerLocal: false };
      const instance = normalizePositionId(instanceId) ?? this.instanceId;
      if (instance) this.adoptInstance(instance);
      const snapshotVersion = normalizePositionInt(
        readTopicPositionField(record, "navVersion", "nav_version"),
      );
      const fragmentId = normalizePositionId(
        readTopicPositionField(record, "fragmentId", "fragment_id"),
      );
      const fragmentTitleRaw = readTopicPositionField(record, "fragmentTitle", "fragment_title");
      const fragmentTitle =
        fragmentTitleRaw === undefined ? null : ((fragmentTitleRaw as string | null) ?? null);
      const topicNameRaw = readTopicPositionField(record, "topicName", "topic_name");
      const historicRaw = readTopicPositionField(record, "historic", "historic");
      const historic = Boolean(historicRaw);
      const pendingIntentId = normalizePositionId(
        readTopicPositionField(record, "pendingIntentId", "pending_intent_id"),
      );
      const pendingSourceTitleRaw = readTopicPositionField(
        record,
        "pendingSourceTitle",
        "pending_source_title",
      );
      const pendingSourceTitle =
        pendingSourceTitleRaw === undefined
          ? null
          : ((pendingSourceTitleRaw as string | null) ?? null);
      const pendingIntentVersion = normalizePositionInt(
        readTopicPositionField(record, "pendingIntentVersion", "pending_intent_version"),
      );
      const pendingSourceFragmentId = normalizePositionId(
        readTopicPositionField(record, "pendingSourceFragmentId", "pending_source_fragment_id"),
      );
      const facts = this._positionFacts;
      /**
       * 契约 §4.3(5)：快照是权威 pending / position 来源，但本地已有更新的实时事实时
       * 保留更**新**者（不倒退）；快照仍用于补齐缺失字段（pending 始终以服务器为准）。
       */
      const localNewer = Boolean(
        facts &&
          facts.navVersion !== null &&
          snapshotVersion !== null &&
          facts.navVersion > snapshotVersion,
      );
      this.setPendingContinuation(
        pendingIntentId
          ? {
              intentId: pendingIntentId,
              sourceTitle: pendingSourceTitle,
              intentVersion: pendingIntentVersion,
            }
          : null,
      );
      if (localNewer && facts) {
        if (instance && facts.instanceId !== instance) {
          // 新的权威实例：旧实例的 seq 基线一并作废（不跨实例比较）。
          this._positionFacts = { ...facts, instanceId: instance, seq: null };
        }
        return { applied: false, reason: "kept_newer_local", keptNewerLocal: true };
      }
      this._positionFacts = {
        topicId,
        fragmentId,
        historic,
        navVersion: snapshotVersion,
        positionVersion: facts?.positionVersion ?? null,
        positionIdentity: facts?.positionIdentity ?? null,
        pendingIntentId,
        pendingIntentVersion,
        pendingSourceFragmentId,
        pendingSourceTitle,
        instanceId: instance ?? null,
        seq: null,
        source: "snapshot",
      };
      this.setAnchor(
        topicId,
        fragmentId,
        topicNameRaw === undefined ? undefined : ((topicNameRaw as string | null) ?? null),
        fragmentId ? { id: fragmentId, title: fragmentTitle } : null,
        historic,
      );
      return { applied: true, reason: "snapshot", keptNewerLocal: false };
    },

    /**
     * R2 兼容入口：接受 / 拒绝一条位置事件（旧后端 nav_version 规则）。
     *
     * R16 新代码只通过 acceptPositionState 调用；这个公开方法保留给既有测试/调用方。
     */
    acceptTopicPositionEvent(
      input?: TopicPositionEventInput | Record<string, unknown> | null,
    ): TopicPositionAcceptResult {
      return this._acceptLegacyNavOrder(input);
    },

    /**
     * R2 旧后端兼容规则：nav_version 主序 + 实例身份/seq 兜底。
     *
     * 只允许旧后端（无 position_version）的 ANCHOR 事件走这里（reason=legacy_nav_order）。
     * R16 新后端的事件/快照/HTTP 结果一律走 acceptPositionState 的整份接受规则。
     */
    _acceptLegacyNavOrder(
      input?: TopicPositionEventInput | Record<string, unknown> | null,
    ): TopicPositionAcceptResult {
      const reject = (reason: string): TopicPositionAcceptResult => ({
        accepted: false,
        reason,
        migrated: false,
      });
      if (!input || typeof input !== "object") return reject("no_input");
      const record = input as Record<string, unknown>;
      const topicId = normalizePositionId(readTopicPositionField(record, "topicId", "topic_id"));
      if (!topicId) return reject("no_topic");
      const fragmentId = normalizePositionId(
        readTopicPositionField(record, "fragmentId", "fragment_id"),
      );
      const historicRaw = readTopicPositionField(record, "historic", "historic");
      const historic = Boolean(historicRaw);
      const navVersion = normalizePositionInt(
        readTopicPositionField(record, "navVersion", "nav_version"),
      );
      const instanceId = normalizePositionId(
        readTopicPositionField(record, "instanceId", "instance_id"),
      );
      const seq = normalizePositionInt(readTopicPositionField(record, "seq", "seq"));
      const origin = String(record.origin ?? "").trim();
      const operationId = normalizePositionId(
        readTopicPositionField(record, "operationId", "operation_id"),
      );
      const turnId = normalizePositionId(readTopicPositionField(record, "turnId", "turn_id"));
      /**
       * 第一步：操作 / 轮次关联拒绝（契约 §4.3）。与位置顺序无关，先做 ——
       * 被拒绝 / 失效 / 被新导航替代的操作，以及旧轮迟到的结果，不得重新导航或迁移草稿。
       */
      if (origin === "topic_operation" && operationId && this.isTopicOperationInvalid(operationId)) {
        return reject("invalidated_operation");
      }
      if (origin === "topic_operation" && turnId && this.activeTurnId && turnId !== this.activeTurnId) {
        return reject("stale_turn");
      }
      /**
       * 第二步：位置顺序判定。nav_version 是主序；读不到版本时退回「实例身份 + 进程内
       * seq」兜底（契约 §4.3(2)）：seq 只在同一实例内可比，新实例事件重置本地 seq 基线。
       */
      const facts = this._positionFacts;
      const factsVersion = facts?.navVersion ?? null;
      const factsFragmentId = facts?.fragmentId ?? null;
      const sameTopic = Boolean(facts && facts.topicId === topicId);
      let reason = "baseline";
      if (facts) {
        if (navVersion !== null && factsVersion !== null) {
          if (navVersion < factsVersion) return reject("stale_nav_version");
          if (navVersion > factsVersion) {
            reason = "new_nav_version";
          } else if (!sameTopic) {
            return reject("topic_conflict_same_version");
          } else if (factsFragmentId === null && fragmentId !== null) {
            reason = "fragment_refinement";
          } else if (factsFragmentId === fragmentId) {
            // 同话题、同片段：幂等；仅 historic 标记变化也不挪位置（只更新提示）。
            reason = facts.historic === historic ? "idempotent" : "historic_update";
          } else if (fragmentId === null) {
            // 缺字段事件不得抹掉已知真实片段（旧 / 不完整事件）。
            return reject("ambiguous_same_version");
          } else {
            // 同版本却换成另一个非空片段 = 没有版本推进的位置变化，拒绝。
            return reject("fragment_conflict_same_version");
          }
        } else if (instanceId !== null && facts.instanceId !== null && instanceId !== facts.instanceId) {
          // 两边实例都已知且不同：只有「当前已采用的权威实例」的事件算新实例基线。
          if (instanceId !== this.instanceId) return reject("stale_instance");
          reason = "new_instance";
        } else if (seq !== null && facts.seq !== null) {
          if (seq <= facts.seq) return reject("stale_seq");
          reason = "new_seq";
        } else {
          reason = "no_order_facts";
        }
      }
      /**
       * 第三步：接受 → 统一更新。位置事实先写（它只描述后端权威位置）；
       * 再把待接续提示更新为事件值；最后迁移草稿跟随。
       *
       * 顺序说明：草稿迁移必须留在 setAnchor **之前** —— 草稿保存器同步监听
       * currentTopicId，先落位置会按普通切话题规则重绑输入框、清掉等待期间的草稿，
       * 迁移前复核会因此失败。位置事实与 pending 先于迁移更新，所以对调用方而言
       * 「位置 / 待接续 / 草稿」仍然是接受后统一可见的新值，rejected 时三者都不动。
       */
      const nextInstanceId = instanceId ?? facts?.instanceId ?? this.instanceId ?? null;
      const instanceChanged = Boolean(
        facts && facts.instanceId !== null && nextInstanceId !== null && facts.instanceId !== nextInstanceId,
      );
      const nextSeq = seq !== null ? seq : instanceChanged ? null : facts?.seq ?? null;
      const nextVersion =
        navVersion !== null ? navVersion : instanceChanged ? null : facts?.navVersion ?? null;
      const pendingIntentId = normalizePositionId(
        readTopicPositionField(record, "pendingIntentId", "pending_intent_id"),
      );
      const pendingIntentVersion = normalizePositionInt(
        readTopicPositionField(record, "pendingIntentVersion", "pending_intent_version"),
      );
      const pendingSourceFragmentId = normalizePositionId(
        readTopicPositionField(record, "pendingSourceFragmentId", "pending_source_fragment_id"),
      );
      const pendingSourceTitle =
        (readTopicPositionField(record, "pendingSourceTitle", "pending_source_title") as
          | string
          | null
          | undefined) ?? null;
      this._positionFacts = {
        topicId,
        fragmentId,
        historic,
        navVersion: nextVersion,
        // 旧后端兼容路径没有位置状态版本/身份：保留已有值，绝不由旧事件抹掉新基线。
        positionVersion: instanceChanged ? null : facts?.positionVersion ?? null,
        positionIdentity: instanceChanged ? null : facts?.positionIdentity ?? null,
        pendingIntentId,
        pendingIntentVersion,
        pendingSourceFragmentId,
        pendingSourceTitle,
        instanceId: nextInstanceId,
        seq: nextSeq,
        source: "anchor",
      };
      this.setPendingContinuation(
        pendingIntentId
          ? {
              intentId: pendingIntentId,
              sourceTitle: pendingSourceTitle,
              intentVersion: pendingIntentVersion,
            }
          : null,
      );
      const migrated = this.applyAuthoritativeTopicAnchor({
        origin: record.origin,
        operationId,
        approvalId: record.approvalId ?? record.approval_id,
        paramVersion: record.paramVersion ?? record.param_version,
        turnId,
        topicId,
        fragmentId,
        navVersion,
        seq,
      }).migrated;
      const topicNameRaw = readTopicPositionField(record, "topicName", "topic_name");
      this.setAnchor(
        topicId,
        fragmentId,
        topicNameRaw === undefined ? undefined : ((topicNameRaw as string | null) ?? null),
        fragmentId
          ? {
              id: fragmentId,
              title:
                (readTopicPositionField(record, "fragmentTitle", "fragment_title") as
                  | string
                  | null
                  | undefined) ?? null,
            }
          : undefined,
        historic,
      );
      return { accepted: true, reason, migrated };
    },

    /* ── R16：完整位置状态唯一接受入口（契约 §7 / §14.3）─────────────── */

    /**
     * R16：接受一份**完整位置状态**（唯一入口）。
     *
     * 排序键 = position_identity + position_version（契约 §14.3；instance/seq 只作旧后端
     * 兼容兜底，nav_version 不用于新事件排序）。位置 facts / Anchor 视图 / pending /
     * 草稿跟随全部由这里整份处理：任何调用方（事件层 ANCHOR、runtime 快照、导航 HTTP 结果）
     * 都不得在成功后自己再 setAnchor/setAnchorAndSync。
     */
    acceptPositionState(
      input?: TopicPositionEventInput | Record<string, unknown> | null,
      source: PositionAcceptSource = "anchor",
    ): PositionStateAcceptance {
      const reject = (reason: string, conflicted = false): PositionStateAcceptance => ({
        accepted: false,
        reason,
        idempotent: false,
        conflicted,
        adopted: false,
      });
      if (!input || typeof input !== "object") return reject("no_input");
      const record = input as Record<string, unknown>;
      const state = readWholePositionState(record);
      if (!state.topicId) return reject("no_topic");
      /**
       * 旧后端兼容：没有 position_version 的输入只允许走旧 nav_version 规则
       * （契约 §14.3 冻结 reason=legacy_nav_order；新测试只测新入口）。
       */
      if (state.positionVersion === null) {
        return this._acceptLegacyPositionState(record, source);
      }
      const keeper = chatDraftKeeperFor(this as object);
      const followArmed = Boolean(this._topicDraftFollow && !this._topicDraftFollow.consumed);
      // 跟随武装期间：抑制 draft keeper 的普通 bind 切换（等待正文不从输入框消失）。
      if (followArmed && keeper) keeper.holdFollowBind();
      const commandOperationId =
        state.operationId ?? operationIdFromCommandId(state.commandId);
      const authoritativeOperation =
        state.origin === "topic_operation" ||
        (source === "command" && Boolean(commandOperationId));
      /** I01：被拒绝 / 失效 / 被新导航替代的操作，以及旧轮迟到的成功结果，整条拒绝。 */
      if (authoritativeOperation && commandOperationId && this.isTopicOperationInvalid(commandOperationId)) {
        this._releaseFollowBindHold();
        return reject("stale_position_state");
      }
      if (
        authoritativeOperation &&
        state.turnId &&
        this.activeTurnId &&
        state.turnId !== this.activeTurnId
      ) {
        this._releaseFollowBindHold();
        return reject("stale_position_state");
      }
      const facts = this._positionFacts;
      const localIdentity = facts?.positionIdentity ?? null;
      /**
       * 身份比较（契约 §7.2(2)）：只有权威快照可以以新身份重建基线；实时事件/旧命令
       * 携带旧身份 → 整份拒绝并触发一次权威恢复，绝不让旧身份事件改状态。
       */
      if (facts && localIdentity && state.positionIdentity && state.positionIdentity !== localIdentity) {
        if (source === "snapshot") {
          return this._adoptWholePositionState(state, facts, "new_position_identity", source);
        }
        this._noteSupersededDraftFollow(state);
        this._requestPositionStateRestore();
        this._releaseFollowBindHold();
        return reject("stale_position_identity");
      }
      /**
       * I07：本地已有数据库身份，但这条**实时事件**没有身份字段 —— 无法核对身份就整份
       * 拒绝（旧实例事件不得仅因带版本号绕过身份检查）；触发一次权威恢复。
       * 权威快照 / HTTP 命令结果缺身份时退回 position_version 排序（其来源可信，
       * 且新后端的冻结 wire 实际总是带 position_identity）。
       */
      if (facts && localIdentity && !state.positionIdentity && source === "anchor") {
        this._noteSupersededDraftFollow(state);
        this._requestPositionStateRestore();
        this._releaseFollowBindHold();
        return reject("stale_position_identity");
      }
      // 本地基线来自旧后端（没有身份）：新整份状态带身份 → 以新身份重建基线。
      if (facts && !localIdentity && state.positionIdentity) {
        return this._adoptWholePositionState(state, facts, "new_position_identity", source);
      }
      if (!facts || facts.positionVersion === null) {
        return this._adoptWholePositionState(state, facts, "baseline", source);
      }
      const localVersion = facts.positionVersion;
      if (state.positionVersion < localVersion) {
        // I01/I06：较旧的整份状态不得部分覆盖；匹配本次操作的旧结果不搬草稿并清除跟随。
        this._noteSupersededDraftFollow(state);
        this._releaseFollowBindHold();
        return reject("stale_position_state");
      }
      if (state.positionVersion === localVersion) {
        if (positionContentSignature(state) !== positionContentSignature(facts)) {
          // I06：同版本内容冲突 → 不猜测、不部分合并；记录事实并触发一次权威恢复。
          this._positionStateConflict = {
            at: Date.now(),
            source,
            local: positionStateDebugView(facts),
            incoming: positionStateDebugView(state),
          };
          this._requestPositionStateRestore();
          return reject("same_version_conflict", true);
        }
        /**
         * 同版本同内容 = 幂等接受：位置/视图/pending 零变化。
         * 但草稿迁移身份与位置版本新旧是两件事（契约 §14.8）：匹配本次操作身份的
         * 权威结果仍可迁移草稿一次（快照先到、结果后到的场景依赖这一点）。
         */
        this._consumeDraftFollowForPositionState(state, source);
        this._releaseFollowBindHold();
        return {
          accepted: true,
          reason: "idempotent",
          idempotent: true,
          conflicted: false,
          adopted: false,
        };
      }
      return this._adoptWholePositionState(state, facts, "new_position_state", source);
    },

    /** R16 旧后端兼容分支（reason=legacy_nav_order）：只允许旧 ANCHOR / 旧快照走这里。 */
    _acceptLegacyPositionState(
      input: Record<string, unknown>,
      source: PositionAcceptSource,
    ): PositionStateAcceptance {
      if (source === "snapshot") {
        const instanceId = normalizePositionId(input.instanceId ?? input.instance_id);
        const applied = this._applyLegacyPositionSnapshot(input, instanceId);
        return {
          accepted: applied.applied,
          reason: "legacy_nav_order",
          idempotent: false,
          conflicted: false,
          adopted: applied.applied,
        };
      }
      const beforeKey = `${this.currentTopicId ?? ""}|${this.anchorFragmentId ?? ""}|${this.anchorHistoric}`;
      const legacy = this._acceptLegacyNavOrder(input);
      if (legacy.accepted) {
        const afterKey = `${this.currentTopicId ?? ""}|${this.anchorFragmentId ?? ""}|${this.anchorHistoric}`;
        if (beforeKey !== afterKey && !this.turnRunning) void this.loadHistory();
      }
      return {
        accepted: legacy.accepted,
        reason: "legacy_nav_order",
        idempotent: legacy.reason === "idempotent",
        conflicted: false,
        adopted: legacy.accepted,
      };
    },

    /**
     * R16：整份采用（facts → Anchor 视图 / pending → 草稿跟随，契约 §7.2(5)）。
     *
     * 跟随武装时 draft keeper 的 bind 被抑制：快照先到时等待正文不离开输入框，
     * 等本次操作的权威结果到达后按操作身份迁移一次。
     */
    _adoptWholePositionState(
      state: NormalizedPositionState,
      facts: TopicPositionFacts | null,
      reason: string,
      source: PositionAcceptSource,
    ): PositionStateAcceptance {
      if (source === "snapshot" && state.instanceId) this.adoptInstance(state.instanceId);
      const previousView = {
        topicId: this.currentTopicId,
        fragmentId: this.anchorFragmentId,
        historic: this.anchorHistoric,
      };
      this._positionFacts = {
        topicId: state.topicId as string,
        fragmentId: state.fragmentId,
        historic: state.historic,
        navVersion: state.navVersion,
        positionVersion: state.positionVersion,
        positionIdentity: state.positionIdentity ?? facts?.positionIdentity ?? null,
        pendingIntentId: state.pendingIntentId,
        pendingIntentVersion: state.pendingIntentVersion,
        pendingSourceFragmentId: state.pendingSourceFragmentId,
        pendingSourceTitle: state.pendingSourceTitle,
        instanceId: state.instanceId ?? facts?.instanceId ?? this.instanceId ?? null,
        seq:
          state.seq ??
          (state.instanceId && facts?.instanceId && state.instanceId !== facts.instanceId
            ? null
            : facts?.seq ?? null),
        source,
      };
      this._positionStateConflict = null;
      this.setAnchor(
        state.topicId as string,
        state.fragmentId,
        state.topicName,
        state.fragmentId ? { id: state.fragmentId, title: state.fragmentTitle } : null,
        state.historic,
      );
      this.setPendingContinuation(
        state.pendingIntentId
          ? {
              intentId: state.pendingIntentId,
              sourceTitle: state.pendingSourceTitle,
              intentVersion: state.pendingIntentVersion,
            }
          : null,
      );
      this._consumeDraftFollowForPositionState(state, source);
      const changedView =
        previousView.topicId !== this.currentTopicId ||
        previousView.fragmentId !== this.anchorFragmentId ||
        previousView.historic !== this.anchorHistoric;
      if (changedView && !this.turnRunning) void this.loadHistory();
      return {
        accepted: true,
        reason,
        idempotent: false,
        conflicted: false,
        adopted: true,
      };
    },

    /**
     * R16：本次操作的权威结果到达时，按独立消费身份迁移草稿一次（契约 §7.3）。
     *
     * 只有操作身份匹配（operation + param_version / approval_id，或 command_id 推导出的
     * operation 身份）才消费；无关手动导航不消费、不搬草稿。
     */
    _consumeDraftFollowForPositionState(
      state: NormalizedPositionState,
      source: PositionAcceptSource,
    ): void {
      const follow = this._topicDraftFollow;
      if (!follow) return;
      const key = draftFollowConsumptionKey(
        follow.operationId,
        follow.paramVersion,
        follow.approvalId,
      );
      if (this._draftFollowConsumed.includes(key)) {
        this._topicDraftFollow = null;
        this._releaseFollowBindHold();
        return;
      }
      const commandOperationId =
        state.operationId ?? operationIdFromCommandId(state.commandId);
      const authoritative =
        state.origin === "topic_operation" ||
        (source === "command" && Boolean(commandOperationId));
      if (!authoritative) return;
      if (!commandOperationId || commandOperationId !== follow.operationId) return;
      const approvalId = state.approvalId ?? "";
      if (follow.approvalId && approvalId && follow.approvalId !== approvalId) return;
      const approvalMatched = Boolean(
        follow.approvalId && approvalId && follow.approvalId === approvalId,
      );
      if (
        !approvalMatched &&
        state.paramVersion !== null &&
        follow.paramVersion !== null &&
        state.paramVersion !== follow.paramVersion
      ) {
        return;
      }
      this._markDraftFollowConsumed(key);
      this._topicDraftFollow = null;
      this._migrateFollowedDraftForAcceptance(state.topicId, follow);
      this._releaseFollowBindHold();
    },

    /** R16：把等待期间的草稿迁移到本次操作的真实目标（只此一次，不自动发送）。 */
    _migrateFollowedDraftForAcceptance(
      targetTopicId: string | null,
      follow: TopicDraftFollow,
    ): void {
      const topicId = String(targetTopicId ?? "").trim();
      if (!topicId) return;
      const keeper = chatDraftKeeperFor(this as object);
      if (!keeper) return;
      const liveText = String(this.draft ?? "");
      if (liveText !== "" && liveText === follow.draftText && keeper.currentSeq === follow.draftSeq) {
        keeper.migrateFollowedDraft({
          topicId,
          expectedText: follow.draftText,
          expectedSeq: follow.draftSeq,
        });
        return;
      }
      /**
       * 输入框里已不是武装时那一份（用户等待期间改过 / 视图曾被普通绑定刷新）：
       * 退到原话题的已落盘副本核对，仍是同一份才迁移；否则草稿留在原话题。
       */
      if (!follow.fromTopicId) return;
      const sourceKey = chatDraftKeyFor(follow.fromTopicId);
      const stored = readDraft(sourceKey);
      if (!stored || !stored.text) return;
      if (stored.text !== follow.draftText) return;
      keeper.migrateFollowedDraftFromStored({
        fromTopicId: follow.fromTopicId,
        targetTopicId: topicId,
        expectedText: follow.draftText,
        expectedSeq: stored.seq,
      });
    },

    /** R16：匹配本次操作的旧结果已被更新的选择替代 → 不搬草稿并清除跟随。 */
    _noteSupersededDraftFollow(state: NormalizedPositionState): void {
      const follow = this._topicDraftFollow;
      if (!follow) return;
      const commandOperationId =
        state.operationId ?? operationIdFromCommandId(state.commandId);
      if (!commandOperationId || commandOperationId !== follow.operationId) return;
      this._markDraftFollowConsumed(
        draftFollowConsumptionKey(follow.operationId, follow.paramVersion, follow.approvalId),
      );
      this._topicDraftFollow = null;
      this._releaseFollowBindHold();
    },

    /** R16：登记已消费的草稿跟随身份（有界 200，幂等）。 */
    _markDraftFollowConsumed(key: string): void {
      if (!key || this._draftFollowConsumed.includes(key)) return;
      this._draftFollowConsumed = [...this._draftFollowConsumed.slice(-199), key];
    },

    /** R16：解除「跟随武装期间抑制 bind」的保护，并把输入框重新绑定到当前话题。 */
    _releaseFollowBindHold(): void {
      chatDraftKeeperFor(this as object)?.releaseFollowBindHold();
    },

    /**
     * R16：冲突 / 身份不一致 → 触发**一次**权威恢复（契约 §14.3 single-flight）。
     *
     * 已在飞时合并丢弃（不并发、不风暴）；本轮其余位置状态按现有 resync 缓冲补放。
     */
    _requestPositionStateRestore(): void {
      if (this._positionRestoreInFlight) return;
      this._positionRestoreInFlight = true;
      void restoreRuntimeState("position-state-conflict").finally(() => {
        this._positionRestoreInFlight = false;
      });
    },

    /* ── R16：手动导航（显式身份 + base_nav_version + 单飞串行，§14.2）──── */

    /**
     * R16：用户手动导航（进入话题 / 从历史继续）的唯一动作入口。
     *
     * * 单飞串行：同一时刻只有一个手动作业在飞，后点排队，真正发出时才取**新** base；
     * * 每次真实用户动作生成新 request_id；网络失败重试同一动作复用同一 id + base；
     * * 成功响应里的 `position` 走 acceptPositionState（业务代码不再自己 setAnchor）；
     * * 400/409 结构化失败如实返回（不伪造成功），409 触发权威恢复。
     *
     * R17-C（契约 §2.4）：一次点击只发**一个** /api/anchor。「进入话题最新位置 /
     * 返回当前开放片段」不再先发独立的取消命令 —— 清理不再适用的 registered 接续
     * 由后端在同一个事务里完成；失败整份回滚，原位置与原接续一起保留。
     */
    manualNavigation(input: ManualNavigationInput): Promise<ManualNavigationResult> {
      return this._enqueueManualNavigation(() => this._runManualNavigation(input));
    },

    /** R16：手动导航的单飞队列（先入先出；后点拿前一次接受后的新 base）。 */
    _enqueueManualNavigation<T>(task: () => Promise<T>): Promise<T> {
      return new Promise<T>((resolve, reject) => {
        const execute = () => {
          this._manualNavBusy = true;
          void task()
            .then((value) => resolve(value))
            .catch((error) => reject(error))
            .finally(() => {
              this._manualNavBusy = false;
              const next = this._manualNavQueue.shift();
              if (next) next();
            });
        };
        if (this._manualNavBusy) this._manualNavQueue = [...this._manualNavQueue, execute];
        else execute();
      });
    },

    async _runManualNavigation(input: ManualNavigationInput): Promise<ManualNavigationResult> {
      const topicId = String(input.topicId ?? "").trim();
      if (!topicId) {
        return { ok: false, accepted: false, code: "invalid_target", error: "没有指定要进入的话题" };
      }
      const kind: "enter_topic" | "continue_from_history" =
        input.kind === "continue_from_history" ? "continue_from_history" : "enter_topic";
      const fragmentId = String(input.fragmentId ?? "").trim() || null;
      if (kind === "continue_from_history" && !fragmentId) {
        return { ok: false, accepted: false, code: "invalid_fragment", error: "续接历史需要指定片段" };
      }
      // R17-C（契约 §2.4）：不再有「先取消旧接续」的独立步骤 —— 一次点击一个导航命令，
      // 后端在同一事务内清理不兼容的 registered 接续；失败整份回滚（见本函数末尾处理）。
      const actionKey = `${kind}:${topicId}:${fragmentId ?? ""}`;
      if (this._manualNavRetry && this._manualNavRetry.key !== actionKey) {
        this._manualNavRetry = null;
      }
      const request = this._manualNavRetry ?? {
        key: actionKey,
        requestId: newNavigationRequestId(),
        baseNavVersion: this._positionFacts?.navVersion ?? 0,
      };
      const options = {
        requestId: request.requestId,
        baseNavVersion: request.baseNavVersion,
      };
      let response: Record<string, unknown>;
      try {
        response = (
          kind === "continue_from_history"
            ? await api.continueFromHistory(topicId, String(fragmentId), options)
            : await api.setAnchor(topicId, null, options)
        ) as unknown as Record<string, unknown>;
      } catch (error) {
        const status = (error as { status?: unknown }).status;
        const body = (error as { body?: unknown }).body as Record<string, unknown> | null;
        const structuredCode = String((body && (body.code ?? body.error)) ?? "").trim();
        if (typeof status === "number" && status >= 400 && status < 500) {
          this._manualNavRetry = null;
          if (status === 409) this._requestPositionStateRestore();
          const message =
            status === 409
              ? "起点没有改变：这次导航依据已经过期，已按最新状态恢复（可以重试）"
              : `起点没有改变：${(error as Error)?.message || "导航请求被拒绝"}`;
          this.lastError = message;
          return {
            ok: false,
            accepted: false,
            code:
              structuredCode ||
              (status === 409 ? "navigation_command_stale" : "navigation_request_rejected"),
            error: message,
          };
        }
        // 网络 / 5xx：保留同一动作身份，用户重试同一动作时复用同一 request_id 与 base。
        this._manualNavRetry = request;
        const message = "没能改变起点：" + ((error as Error)?.message || "网络请求失败") + "（可以重试）";
        this.lastError = message;
        return { ok: false, accepted: false, code: "network", error: message };
      }
      this._manualNavRetry = null;
      const rawPosition = response.position;
      const acceptanceInput =
        rawPosition && typeof rawPosition === "object" && !Array.isArray(rawPosition)
          ? {
              ...(rawPosition as Record<string, unknown>),
              origin: "manual",
              operation_id: response.operation_id ?? undefined,
              approval_id: response.approval_id ?? undefined,
              param_version: response.param_version ?? undefined,
              command_id: response.command_id ?? undefined,
              changed: response.changed,
              replay: response.replay,
            }
          : response;
      const acceptance = this.acceptPositionState(acceptanceInput, "command");
      if (!acceptance.accepted && acceptance.reason !== "stale_position_state") {
        const message = "起点没有改变：服务器返回的位置状态没有被接受（已请求权威恢复）";
        this.lastError = message;
        return { ok: false, accepted: false, code: acceptance.reason, error: message };
      }
      return { ok: true, accepted: acceptance.accepted, code: null, error: null };
    },

    /* ── 话题阶段（TOPIC_PHASE 唯一消费入口）────────────────────────── */

    /**
     * 新一轮开始 / 本轮收口：只清**活动轮次**的阶段与失败提示。
     *
     * F04：持久恢复事项（topicRecoveryItems / 恢复清单）不在这里删除 ——
     * 关闭、断连、TURN_END、刷新、重启都不能让未完成事项消失；
     * 它们只由权威成功结果或用户主动忽略关闭。
     */
    _resetFormalDelivery() {
      this._formalDeliveryTurnId = null;
      this._formalDeliveryScope = null;
      this._formalDeliveryPending = null;
    },

    resetTopicPhase() {
      this.topicStage = null;
      this.topicStageTurnId = null;
      this.topicStageOperationId = null;
      this.topicStageApprovalId = null;
      this.topicRecovery = null;
      this._topicPhaseSeq = null;
      this._topicPhaseRecoveryRecordId = "";
      this._resetFormalDelivery();
    },

    /**
     * 把一条 recoverable_failure 事件登记成**持久**恢复事项种子（F04）。
     *
     * 清单查询到达前，恢复入口也必须已经存在；清单到达后以清单记录为准
     * （见 _mergeTopicRecoveryItems）。同 record 的重复/乱序事件幂等。
     */
    _seedTopicRecoveryFromPhase(
      input: Record<string, unknown>,
      turnId: string,
      operationId: string,
    ): void {
      const recovery = normalizeTopicRecovery(input.recovery);
      if (!recovery || !recovery.recordId) return;
      if (this._recoveredResolvedIds.includes(recovery.recordId)) return;
      const existing = this._topicRecoverySeeds[recovery.recordId];
      if (existing && existing.source === "listing") return;
      this._topicRecoverySeedSeq += 1;
      const next: TopicRecoveryItem = {
        recordId: recovery.recordId,
        message: recovery.message || existing?.message || "",
        retryable: recovery.retryable,
        status: existing?.status || "pending",
        stateClass: existing?.stateClass || "answer_pending",
        failedStage: String(input.failed_stage ?? existing?.failedStage ?? "").trim(),
        turnId: turnId || existing?.turnId || null,
        topicId: String(input.topic_id ?? existing?.topicId ?? "").trim() || null,
        operationId: operationId || existing?.operationId || null,
        createdAt: existing?.createdAt ?? null,
        updatedAt: existing?.updatedAt ?? null,
        attemptCount: existing?.attemptCount ?? null,
        lastError: existing?.lastError ?? null,
        source: "event",
        seededSeq: existing?.seededSeq ?? this._topicRecoverySeedSeq,
      };
      this._topicRecoverySeeds = { ...this._topicRecoverySeeds, [recovery.recordId]: next };
      this._mergeTopicRecoveryItems();
    },

    /**
     * 消费一条 TOPIC_PHASE；返回是否真的推进了阶段。
     *
     * 丢弃规则（旧事件不改当前位置）：
     * * 不是当前 active turn（别的轮 / 子任务 / 轮结束后迟到）；
     * * 同一轮里另一个 operation_id（稳定身份只认第一个）；
     * * seq 不大于已应用值；
     * * 阶段回退（answerable / context_preparing 之后迟到的 executing …），
     *   唯一例外是 recoverable_failure 之后的恢复重试推进。
     */
    applyTopicPhase(input: Record<string, unknown>): boolean {
      const phase = normalizeTopicPhase(input?.phase);
      if (!phase) return false;
      /**
       * F04：这条恢复记录已经由权威结果关闭（answered）→ 迟到/重放的失败事件
       * 不得把它复活成「还在失败」，也不改活动阶段。
       */
      const incomingRecovery = phase === "recoverable_failure" ? normalizeTopicRecovery(input.recovery) : null;
      if (incomingRecovery?.recordId && this._recoveredResolvedIds.includes(incomingRecovery.recordId)) {
        return false;
      }
      const turnId = String(input.turn_id ?? "").trim();
      const operationId = String(input.operation_id ?? "").trim();
      const approvalId = String(input.approval_id ?? "").trim();
      // 阶段只属于当前进行中的那一轮：别的轮 / 轮已结束 / 子任务内部 → 丢弃
      if (!turnId || !this.activeTurnId || turnId !== this.activeTurnId) return false;
      // 同一轮只认第一个 operation（operation_id 是稳定身份；别的事件属于旧操作）
      if (operationId && this.topicStageOperationId && operationId !== this.topicStageOperationId) {
        return false;
      }
      const seqRaw = input.seq;
      const seq =
        typeof seqRaw === "number" && Number.isFinite(seqRaw) ? Math.trunc(seqRaw) : null;
      if (seq !== null && this._topicPhaseSeq !== null && seq <= this._topicPhaseSeq) return false;
      const current = this.topicStage;
      if (current) {
        // ANSWERABLE 之后本轮归属固定：迟到的阶段不改变当前位置
        if (current === "answerable") return false;
        if (current === "recoverable_failure") {
          // 恢复重试：只接受重新进入执行/准备/回答（或再次失败）
          if (
            phase !== "recoverable_failure" &&
            TOPIC_PHASE_RANK[phase] < TOPIC_PHASE_RANK.executing
          ) {
            return false;
          }
        } else if (
          phase !== "recoverable_failure" &&
          TOPIC_PHASE_RANK[phase] < TOPIC_PHASE_RANK[current]
        ) {
          // 阶段回退 = 旧 / 乱序事件
          return false;
        }
      }
      /** 恢复重试成功（推进到 answerable）时要关闭的旧恢复记录（F04）。 */
      const previousRecovery = current === "recoverable_failure" ? this.topicRecovery : null;
      const pendingRecoveryId =
        this._topicPhaseRecoveryRecordId || previousRecovery?.recordId || "";
      if (current === phase && this.topicStageTurnId === turnId) {
        // 同一阶段重复：幂等；恢复信息缺失时补齐，不产生其它状态变化
        if (phase === "recoverable_failure" && !this.topicRecovery) {
          this.topicRecovery = incomingRecovery;
        }
        if (phase === "recoverable_failure") {
          this._seedTopicRecoveryFromPhase(input, turnId, operationId);
        }
        return false;
      }
      this.topicStage = phase;
      this.topicStageTurnId = turnId;
      if (operationId) this.topicStageOperationId = operationId;
      if (approvalId) this.topicStageApprovalId = approvalId;
      if (seq !== null) this._topicPhaseSeq = seq;
      if (phase === "recoverable_failure") {
        const recovery = incomingRecovery;
        this.topicRecovery =
          recovery ??
          ({
            recordId: "",
            message: "上下文准备失败，正式回答没有生成；可以在恢复入口重试。",
            retryable: false,
          } satisfies TopicAnswerRecovery);
        this._seedTopicRecoveryFromPhase(input, turnId, operationId);
        if (this.topicRecovery?.recordId) {
          this._topicPhaseRecoveryRecordId = this.topicRecovery.recordId;
        }
      } else {
        // 已经推进（含恢复重试成功）→ 旧的失败说明不再成立
        this.topicRecovery = null;
        /**
         * F04：权威事件推进到 answerable = 这次恢复已经成功 → 关闭对应持久记录
         * （移除旧失败提示与恢复入口；迟到的旧快照/重放不得把它复活）。
         * 中间经过 context_preparing 也照样收口（同一次恢复重试）。
         */
        if (phase === "answerable" && pendingRecoveryId) {
          this.resolveTopicRecovery(pendingRecoveryId);
          this._topicPhaseRecoveryRecordId = "";
        }
      }
      /**
       * R5：只有权威阶段事实能预告「换题续作」的新代次。context_preparing
       * 只出现在已批准换题的目标上下文重建中；被拒绝的申请直接回到 answerable，
       * 不建立新身份。目标的 topic_id 也在这里冻结，绝不从正文 / delta 推测。
       */
      if (phase === "context_preparing") {
        const targetTopic = normalizePositionId(input.target_topic_id);
        const previous = this._formalDeliveryPending;
        this._formalDeliveryPending = {
          turnId,
          topicId: targetTopic ?? previous?.topicId ?? null,
          answerId: null,
          deliveryEpoch: null,
        };
      } else if (phase === "answerable") {
        // 后端 answerable 带目标话题（新代次）；旧 / 拒绝路径不带新身份。
        const targetTopic =
          normalizePositionId(input.target_topic_id) ?? normalizePositionId(input.topic_id);
        const hintedAnswer = nullableText(input.answer_id);
        const hintedEpoch = nullableInt(input.delivery_epoch);
        const currentScope = this._formalDeliveryScope;
        const pending = this._formalDeliveryPending?.turnId === turnId ? this._formalDeliveryPending : null;
        if (pending) {
          if (targetTopic) pending.topicId = targetTopic;
          if (hintedAnswer) pending.answerId = hintedAnswer;
          if (hintedEpoch !== null) pending.deliveryEpoch = hintedEpoch;
        } else if (
          (targetTopic && (!currentScope || targetTopic !== currentScope.topicId)) ||
          (hintedAnswer && (!currentScope || hintedAnswer !== currentScope.answerId)) ||
          (hintedEpoch !== null && (!currentScope || hintedEpoch !== currentScope.deliveryEpoch))
        ) {
          this._formalDeliveryPending = {
            turnId,
            topicId: targetTopic,
            answerId: hintedAnswer,
            deliveryEpoch: hintedEpoch,
          };
        }
      }
      return true;
    },

    _scopeOfIdentity(identity: AssistantStreamIdentity, turnId: string): FormalDeliveryScope | null {
      if (!identity.answerId || !identity.topicId || identity.deliveryEpoch === null || !turnId) return null;
      return {
        turnId,
        answerId: identity.answerId,
        topicId: identity.topicId,
        deliveryEpoch: identity.deliveryEpoch,
      };
    },

    _sameFormalScope(
      scope: FormalDeliveryScope | null,
      identity: Pick<AssistantStreamIdentity, "answerId" | "topicId" | "deliveryEpoch">,
    ): boolean {
      return Boolean(
        scope &&
          scope.answerId === identity.answerId &&
          scope.topicId === identity.topicId &&
          scope.deliveryEpoch === identity.deliveryEpoch,
      );
    },

    /** 找到**同一个正式段身份**（turn + segment + answer/topic/epoch）；中间话 / 别的轮绝不算。 */
    _formalSegmentByIdentity(
      turnId: string,
      identity: AssistantStreamIdentity,
    ): StreamMessage | null {
      if (!identity.segmentId) return null;
      for (const m of this.messages) {
        if (!m || m.role !== "assistant" || m.interim === true) continue;
        if (String(m.turnId ?? "") !== turnId) continue;
        if (String(m.assistantDeltaId ?? m.segmentId ?? "") !== identity.segmentId) continue;
        if (sameAssistantIdentity(m, identity)) return m;
      }
      return null;
    },

    _adoptFormalDeliveryScope(scope: FormalDeliveryScope): void {
      const current = this._formalDeliveryScope;
      if (this._formalDeliveryTurnId !== scope.turnId) {
        this._formalDeliveryTurnId = scope.turnId;
        this._formalDeliveryScope = scope;
        return;
      }
      if (!current) {
        this._formalDeliveryScope = scope;
        return;
      }
      if (this._sameFormalScope(current, scope)) return;
      if (scope.deliveryEpoch > current.deliveryEpoch) {
        this._formalDeliveryScope = scope;
      }
    },

    /**
     * Phase 3C R5：统一判定一条 v2 正式 ASSISTANT 帧能否交付 / 只能校准既有段 / 必须拒绝。
     * 合法身份只看服务端字段与权威 TOPIC_PHASE；不从正文、也不从孤立 delta 推代次。
     */
    resolveFormalSegmentDelivery(data: Record<string, unknown>): FormalDeliveryDecision {
      const turnId = nullableText(data.turn_id) ?? "";
      const segmentId = nullableText(data.segment_id) ?? nullableText(data.delta_id);
      const identity: AssistantStreamIdentity = {
        answerId: nullableText(data.answer_id),
        topicId: nullableText(data.topic_id),
        deliveryEpoch: nullableInt(data.delivery_epoch),
        segmentId,
      };
      const mode = nullableText(data.mode);
      const isAppend = mode === "append";
      const finalCalibration = data.streaming === false && !isAppend;
      const phase = this.topicStage;
      const scope = this._formalDeliveryScope;
      if (turnId !== this.activeTurnId) return "reject";
      const fullScope = this._scopeOfIdentity(identity, turnId);

      // 旧生产端 / 无阶段事实的 v2 路径：保持 pushAssistant 既有合并与断档判定语义。
      if (phase === null) {
        // 旧协议不进入这里（只有 v2 + segment_id 的正式帧才会路由到此）。
        // append 的断档 / 不跨身份拼接由 pushAssistant 继续判定；这里绝不能把
        // 缺身份 / 旧代次 / 别的 topic 或 answer 的孤立快照放行成新正文。
        if (isAppend) return "deliver";
        if (!fullScope) return "reject";
        if (this._formalDeliveryTurnId !== turnId) {
          this._adoptFormalDeliveryScope(fullScope);
          return "deliver";
        }
        const sameTurnScope = scope?.turnId === turnId ? scope : null;
        if (sameTurnScope && this._sameFormalScope(sameTurnScope, identity)) return "deliver";
        const existing = this._formalSegmentByIdentity(turnId, identity);
        // 已建立交付身份后，已存在的旧话题 / 旧代次段仍可原位收尾校准。
        if (existing && finalCalibration) return "calibrate";
        // 更旧 / 其它 topic / answer 的孤立正文不得在当前身份下新建，也不推进代次或建 pending。
        return "reject";
      }
      if (!fullScope || !segmentId) return "reject";
      const sameTurnScope = scope?.turnId === turnId ? scope : null;
      const exactScope = Boolean(sameTurnScope && this._sameFormalScope(sameTurnScope, identity));
      const existing = this._formalSegmentByIdentity(turnId, identity);
      const pending = this._formalDeliveryPending?.turnId === turnId ? this._formalDeliveryPending : null;

      if (phase === "decision_open") {
        // 只放行服务端逐段授权的那一段；仍在 decision_open 是整轮事实，不是整轮 ANSWERABLE。
        if (data.delivery_authorized !== true) return "defer";
        if (!sameTurnScope) {
          if (pending) return "reject";
          this._adoptFormalDeliveryScope(fullScope);
          return "deliver";
        }
        if (exactScope) return "deliver";
        return existing && finalCalibration ? "calibrate" : "reject";
      }

      if (phase === "answerable") {
        if (!sameTurnScope) {
          // 没有旧身份可对照时，answerable 阶段的正式 v2 段声明自己的合法身份；
          // 若已有权威的换题预告，目标话题 / 提示身份必须一致。
          if (pending?.topicId && pending.topicId !== fullScope.topicId) return "reject";
          if (pending?.answerId && pending.answerId !== fullScope.answerId) return "reject";
          if (pending?.deliveryEpoch && pending.deliveryEpoch !== fullScope.deliveryEpoch) return "reject";
          this._adoptFormalDeliveryScope(fullScope);
          if (pending && pending.topicId === fullScope.topicId) this._formalDeliveryPending = null;
          return "deliver";
        }
        if (exactScope) {
          if (pending) {
            // 批准换题的目标上下文已就绪，旧代次不能再增长；原段收尾快照仍可校准。
            return existing && finalCalibration ? "calibrate" : "reject";
          }
          return "deliver";
        }
        const promoted =
          pending &&
          pending.topicId !== null &&
          fullScope.deliveryEpoch > sameTurnScope.deliveryEpoch &&
          pending.topicId === fullScope.topicId &&
          (!pending.answerId || pending.answerId === fullScope.answerId) &&
          (!pending.deliveryEpoch || pending.deliveryEpoch === fullScope.deliveryEpoch) &&
          fullScope.answerId !== sameTurnScope.answerId &&
          fullScope.topicId !== sameTurnScope.topicId;
        if (promoted) {
          this._adoptFormalDeliveryScope(fullScope);
          this._formalDeliveryPending = null;
          return "deliver";
        }
        // 其它旧代次 / 别的逻辑回答：只允许校准**已经存在**的原话题段。
        return existing && finalCalibration ? "calibrate" : "reject";
      }
      // awaiting_confirmation / executing / context_preparing / recoverable_failure：
      // 旧 delivery_authorized 也不能新建 / 追加；只接受既有原段（含原话题）的权威收尾快照。
      if (existing && finalCalibration) return "calibrate";
      if (data.delivery_authorized === true) return "reject";
      // 未授权帧仍按旧顺序容错暂存；到 answerable 回放时会再次按现行身份校验。
      return "defer";
    },

    /**
     * 正式正文是否可以展示（「可回答」判据，只做最后一道保护）。
     *
     * 后端已按阶段门发布正文；这里不靠隐藏已经泄露的事件充数 ——
     * 只有存在阶段事实且还没到 answerable 时才不把正式正文写进回答流。
     * 没有阶段事实（旧后端 / 本轮无话题动作）→ true，既有行为一字不变。
     */
    acceptsTopicFormalAnswer(turnId?: string | null): boolean {
      const stage = this.topicStage;
      if (!stage) return true;
      const tid = String(turnId ?? "").trim();
      if (tid && this.topicStageTurnId && tid !== this.topicStageTurnId) return true;
      return stage === "answerable";
    },

    /** 阶段未到 answerable 的正式正文：按原事件暂存（有界，不进回答流）。 */
    holdDeferredFormalAnswer(entry: {
      turnId?: string | null;
      content: string;
      streaming?: boolean;
      meta?: {
        deltaId?: string | null;
        seq?: number | null;
        stageId?: string | null;
        callIds?: string[];
        answerId?: string | null;
        topicId?: string | null;
        deliveryEpoch?: number | null;
        segmentId?: string | null;
        mode?: string | null;
        append?: string | null;
        baseSeq?: number | null;
        status?: string | null;
        protocolVersion?: number | null;
      };
    }): void {
      const turnId = String(entry?.turnId ?? this.activeTurnId ?? "").trim();
      const content = String(entry?.content ?? "");
      if (!turnId || !content) return;
      const meta = entry.meta ?? {};
      const deltaId = String(meta.deltaId ?? "");
      const seq = typeof meta.seq === "number" && Number.isFinite(meta.seq) ? meta.seq : null;
      const previousIndex = this._deferredFormalAnswers.findIndex(
        (item) =>
          item.turnId === turnId &&
          ((deltaId && String(item.meta.deltaId ?? "") === deltaId) ||
            (seq !== null && item.meta.seq === seq && Boolean(deltaId))),
      );
      const record = {
        turnId,
        content,
        streaming: entry.streaming !== false,
        meta: {
          deltaId: meta.deltaId ?? null,
          seq,
          stageId: meta.stageId ?? null,
          callIds: Array.isArray(meta.callIds) ? meta.callIds.map(String) : [],
          // Phase 3C：协议 v2 元数据随正式正文原样暂存 / 回放（旧后端没有这些键时保持缺省）。
          ...(meta.answerId !== undefined ? { answerId: meta.answerId } : {}),
          ...(meta.topicId !== undefined ? { topicId: meta.topicId } : {}),
          ...(meta.deliveryEpoch !== undefined ? { deliveryEpoch: meta.deliveryEpoch } : {}),
          ...(meta.segmentId !== undefined ? { segmentId: meta.segmentId } : {}),
          ...(meta.mode !== undefined ? { mode: meta.mode } : {}),
          ...(meta.append !== undefined ? { append: meta.append } : {}),
          ...(meta.baseSeq !== undefined ? { baseSeq: meta.baseSeq } : {}),
          ...(meta.status !== undefined ? { status: meta.status } : {}),
          ...(meta.protocolVersion !== undefined ? { protocolVersion: meta.protocolVersion } : {}),
        },
      };
      if (previousIndex >= 0) {
        // 同一 delta 的累计快照：就地替换，不排第二条（与 pushAssistant 的语义一致）
        const next = [...this._deferredFormalAnswers];
        next[previousIndex] = record;
        this._deferredFormalAnswers = next;
        return;
      }
      // 有界：只保留最近的累计快照，避免病态事件流无限增长
      this._deferredFormalAnswers = [...this._deferredFormalAnswers.slice(-3), record];
    },

    /** answerable 到达：把本轮暂存的正式正文按原事件顺序原样回放。 */
    releaseDeferredFormalAnswers(turnId?: string | null): void {
      const tid = String(turnId ?? this.activeTurnId ?? "").trim();
      if (!tid) return;
      const release = this._deferredFormalAnswers.filter((entry) => entry.turnId === tid);
      if (!release.length) return;
      // Phase 3C：回放是一串同步 pushAssistant（正常只有一个答案段）。先让暂存列表
      // 保持不动，把「何时清掉」留给最后统一收口 —— 期间失败也不会凭空丢掉暂存原文。
      for (const entry of release) {
        // 回放时再过一次现行交付范围：暂存期间的换题 / 拒绝不能把旧代次洗成新话题正文。
        const meta = entry.meta ?? {};
        const verdict = this.resolveFormalSegmentDelivery({
          turn_id: entry.turnId,
          delta_id: meta.deltaId,
          segment_id: meta.segmentId,
          answer_id: meta.answerId,
          topic_id: meta.topicId,
          delivery_epoch: meta.deliveryEpoch,
          mode: meta.mode,
          append: meta.append,
          base_seq: meta.baseSeq,
          streaming: entry.streaming,
          interim: false,
          protocol_version: meta.protocolVersion,
          status: meta.status,
        });
        if (meta.protocolVersion === 2) {
          if (verdict === "reject" || verdict === "defer") continue;
        }
        this.pushAssistant(entry.content, false, entry.streaming, meta);
      }
      this._deferredFormalAnswers = this._deferredFormalAnswers.filter(
        (entry) => entry.turnId !== tid,
      );
    },

    /** 清空暂存的正式正文（轮结束 / 新一轮 / 重置）。 */
    clearDeferredFormalAnswers(turnId?: string | null): void {
      const tid = String(turnId ?? "").trim();
      this._deferredFormalAnswers = tid
        ? this._deferredFormalAnswers.filter((entry) => entry.turnId !== tid)
        : [];
    },

    /**
     * 恢复入口：只重做还没完成的那一步（不重发用户消息、不重新执行话题操作）。
     *
     * F04：入口来自**持久恢复事项**（清单 / 事件种子），不依赖活动轮次是否还在；
     * 成功由权威结果（answered=true）收口：关闭对应记录、移除旧失败提示、
     * 用既有历史读取把唯一真实答案补回对话。失败/处理中原样返回，不假装成功。
     * 不激活旧轮次、不重挂当前轮、不跳导航、不动别的申请。
     */
    async retryTopicAnswer(recordId: string): Promise<TopicAnswerRetryResult> {
      const id = String(recordId ?? "").trim();
      if (!id) {
        return { ok: false, code: "missing_record", message: "没有可重试的恢复记录。" };
      }
      const item = this._findTopicRecoveryItem(id);
      const active = this.topicRecovery;
      const activeMatches = Boolean(active && active.recordId === id);
      if (!item && !activeMatches) {
        return {
          ok: false,
          code: "not_found",
          message: "没有这条恢复事项（可能已经处理或已刷新）；没有重发任何消息。",
        };
      }
      const retryable = item ? item.retryable : Boolean(active?.retryable);
      if (!retryable) {
        return {
          ok: false,
          code: "not_retryable",
          message:
            item?.message ||
            active?.message ||
            "这次失败没有可重试的恢复记录（正在生成或没有可重试的凭据）。",
        };
      }
      if (this._topicRetryingRecords.includes(id)) {
        return {
          ok: false,
          code: "recovery_in_progress",
          message: "这条恢复正在处理中；不会重复生成，也不会重复发送你的消息。",
          inProgress: true,
        };
      }
      this._topicRetryingRecords = [...this._topicRetryingRecords, id];
      try {
        const result = await retryTopicAnswerRequest(id);
        if (!result.ok) {
          // 处理中不是成功：记录保留，不关闭、不重复生成
          if (result.inProgress) return result;
          if (activeMatches && this.topicRecovery) {
            this.topicRecovery = { ...this.topicRecovery, message: result.message };
          }
          return result;
        }
        /**
         * 权威成功：关闭这条恢复事项（旧失败提示随之消失），
         * 并用既有「当前话题历史可能过期 → 一次性补读」入口把后端已持久化的
         * **唯一真实答案**读回对话。不轮询、不伪造本地消息；补读失败不把成功改写失败。
         */
        this.resolveTopicRecovery(id);
        this.markIntentRecordsStale();
        try {
          await this.reloadHistoryIfStale();
        } catch {
          // 补读是补充信息：失败不把「重试成功」改写成失败
        }
        return result;
      } catch (error) {
        const message = "没能重新开始回答：" + ((error as Error)?.message || "未知原因");
        if (activeMatches && this.topicRecovery) {
          this.topicRecovery = { ...this.topicRecovery, message };
        }
        return { ok: false, code: "network", message };
      } finally {
        this._topicRetryingRecords = this._topicRetryingRecords.filter((entry) => entry !== id);
      }
    },

    /**
     * 「已登记、还没落实」的接续选择（阶段 1 的后端语义）。
     *
     * 与 anchorHistoric 的区别很重要：
     * - anchorHistoric 表示「当前位置就在一段历史上」；
     * - pendingContinuation 表示「你选了从这段历史继续，下一条消息才会落实」。
     * 界面必须说清是哪一种：选了但还没发送时，不能显示成「已经创建了新片段」。
     *
     * R17-C（契约 §2.3）：本地载荷同时保存后端意图版本（取消命令的目标身份）；
     * 该字段与位置状态同源 —— 所有位置写入点（整份接受 / 旧后端兼容）都会显式带上。
     */
    setPendingContinuation(payload: PendingContinuation | null) {
      this.pendingContinuation = payload
        ? {
            intentId: payload.intentId,
            sourceTitle: payload.sourceTitle ?? null,
            intentVersion: payload.intentVersion ?? null,
          }
        : null;
    },

    /**
     * M01/R17-C：取消「下一条消息从这段历史继续」的登记（契约 §2.2 / §2.3）。
     *
     * 只在**用户单独点击取消接续**时调用；明确改变起点（进入话题最新位置 /
     * 返回当前开放片段 / 选择历史片段）已经是一个原子导航命令，不再先调这里。
     *
     * 语义（冻结）：
     * * 没有登记时是 no-op（不发请求、不产生任何状态变化）；
     * * 请求携带目标意图身份（pending_intent_id / pending_intent_version），
     *   服务端因此不会把「取消 A 的请求」用在后来的 B 上；
     * * **所有**带 position 的响应（成功 / 重放 / 冲突）先经过唯一接受入口
     *   acceptPositionState("command")：只有整份接受后才更新位置 / 历史标记 /
     *   接续提示（由接受入口统一写，绝不在校验前清空 pendingContinuation）；
     * * 接受被拒（stale / identity / 同版本冲突）→ 零部分修改 + 触发一次权威恢复，
     *   返回 commandSucceeded=true / stateAdopted=false / ok=false，本地提示保留；
     * * 4xx 命令失败 → commandSucceeded=false；网络 / 5xx 保留同一 request 身份可重试；
     * * 旧后端没有 position 的兼容路径：只允许旧后端，按命令结果撤下**同一目标**的
     *   本地提示（见下方分支注释）。
     */
    async cancelPendingContinuation(): Promise<CancelContinuationResult> {
      const target = this.pendingContinuation;
      if (!target) {
        return { ok: true, commandSucceeded: true, stateAdopted: true, code: null, error: null };
      }
      if (this._cancelContinuationBusy) {
        // 已有一次取消在飞：不并发、不新建命令身份（界面按钮也会禁用）。
        return {
          ok: false,
          commandSucceeded: false,
          stateAdopted: false,
          code: "cancel_in_progress",
          error: "上一次取消还没有结束；等它返回后再试",
        };
      }
      this._cancelContinuationBusy = true;
      try {
        const targetKey = `${target.intentId}:${target.intentVersion ?? ""}`;
        if (this._cancelContinuationRetry && this._cancelContinuationRetry.targetKey !== targetKey) {
          // 目标在飞行期间被替换：新动作必须用新的命令身份（旧 request_id 不能套新参数）。
          this._cancelContinuationRetry = null;
        }
        const request = this._cancelContinuationRetry ?? {
          requestId: newNavigationRequestId(),
          baseNavVersion: this._positionFacts?.navVersion ?? 0,
          targetKey,
        };
        let res: Awaited<ReturnType<typeof api.cancelContinuation>> | null = null;
        let failure: { status?: unknown; body?: unknown; message?: unknown } | null = null;
        try {
          res = await api.cancelContinuation({
            requestId: request.requestId,
            baseNavVersion: request.baseNavVersion,
            pendingIntentId: target.intentId,
            pendingIntentVersion: target.intentVersion ?? null,
          });
        } catch (error) {
          failure = error as { status?: unknown; body?: unknown; message?: unknown };
          const status = failure.status;
          // 网络 / 5xx：命令可能没有被处理，保留同一身份与依据供重试；4xx 是明确拒绝。
          if (typeof status !== "number" || status >= 500) this._cancelContinuationRetry = request;
          else this._cancelContinuationRetry = null;
        }
        const failureBody =
          failure && failure.body && typeof failure.body === "object" && !Array.isArray(failure.body)
            ? (failure.body as Record<string, unknown>)
            : null;
        // 契约 §2.3：取消响应（含冲突响应体）里的 position 一律先走唯一接受入口。
        const rawPosition = cancelResponsePosition(res) ?? cancelResponsePosition(failureBody);
        const acceptance = rawPosition ? this.acceptPositionState(rawPosition, "command") : null;
        if (acceptance && !acceptance.accepted) this._requestPositionStateRestore();
        const status = typeof failure?.status === "number" ? (failure.status as number) : null;
        const commandSucceeded = !failure && res?.ok !== false;
        if (!commandSucceeded) {
          const structuredCode = String(failureBody?.code ?? failureBody?.error ?? "").trim();
          const retryable = status === null || status >= 500;
          const code =
            structuredCode ||
            (retryable
              ? "network"
              : status === 409
                ? "continuation_cancel_target_mismatch"
                : "continuation_cancel_rejected");
          if (status === 409) this._requestPositionStateRestore();
          const detail = String(
            (failure?.message as string | undefined) ??
              (res ? "服务器没有确认取消" : "网络请求失败"),
          );
          const reason = retryable
            ? `${detail}（可以重试）`
            : status === 409
              ? "服务端拒绝了这次取消（起点未改变，已按最新状态恢复）"
              : "服务器拒绝了这次取消（起点未改变）";
          const message = `没能取消「从所选历史继续」：${reason}`;
          this.lastError = message;
          return {
            ok: false,
            commandSucceeded: false,
            stateAdopted: Boolean(acceptance?.accepted),
            code,
            error: message,
          };
        }
        this._cancelContinuationRetry = null;
        if (!acceptance) {
          /**
           * 旧后端兼容分支（只允许旧后端）：旧后端没有整份 position，无法走接受入口。
           * 此时以命令结果为准撤下本地提示 —— 但仅当本地待取消目标没有被飞行期间
           * 新登记的接续选择替换（否则会误清较新的选择）。
           */
          if (this.pendingContinuation && this.pendingContinuation.intentId !== target.intentId) {
            const message =
              "没能取消「从所选历史继续」：期间已登记了更新的接续选择，旧提示保留最新的那条";
            this.lastError = message;
            return {
              ok: false,
              commandSucceeded: true,
              stateAdopted: false,
              code: "continuation_target_superseded",
              error: message,
            };
          }
          this.pendingContinuation = null;
          return { ok: true, commandSucceeded: true, stateAdopted: true, code: null, error: null };
        }
        if (!acceptance.accepted) {
          const message = `没能取消「从所选历史继续」：服务器返回的位置状态没有被接受（${acceptance.reason}；起点未改变，已请求权威恢复）`;
          this.lastError = message;
          return {
            ok: false,
            commandSucceeded: true,
            stateAdopted: false,
            code: acceptance.reason,
            error: message,
          };
        }
        // 整份接受：位置 / 历史标记 / pending 已由接受入口统一写，不在这里再清空。
        return { ok: true, commandSucceeded: true, stateAdopted: true, code: null, error: null };
      } finally {
        this._cancelContinuationBusy = false;
      }
    },

    /**
     * M01：捕获「这一次发送的起点身份」。
     *
     * 三个字段都在提交那一刻从本地状态取值，之后不再重新计算 —— 已受理
     * （可能还在排队）的消息因此不会被后续导航追溯改向。
     */
    captureStartIdentity(): StartIdentity {
      return {
        topicId: this.currentTopicId,
        fragmentId: this.anchorFragmentId,
        intentId: this.pendingContinuation?.intentId ?? null,
        topicName: this.topicName,
        capturedAt: Date.now(),
      };
    },
    /**
     * 旧话题切换确认路径（confirmPendingSwitch / rejectPendingSwitch）本轮**退役**：
     * 话题申请只走统一审批弹窗（unifiedApprovals.decideTopic），
     * 不再存在任何独立的切换/保留提交入口，也不再调用 /api/topic-switch/*。
     */
    /**
     * 一轮开始。
     * `notify=true` 是系统驱动的轮（例如独立任务完成后的收尾），
     * 它**不是**用户发起的消息轮：不能清掉排队消息的「等待中」标记。
     */
    turnStarted(notify = false) {
      this.turnRunning = true;
      this.turnPhase = notify ? "generating" : "waiting";
      this.activity = notify ? "notify" : "waiting";
      this.lastError = null;
      this.warning = null;
      this.cancelling = null;
      if (notify) return;
      // 队列中的最早一条开始执行：清除「等待中」标记（后端 TURN_QUEUE 事件负责其余展示）
      const nextQueued = this.queuedMessageIds.shift();
      if (nextQueued) {
        const msg = this.messages.find((m) => m.id === nextQueued);
        if (msg) msg.queued = false;
      }
    },
    /** 真实 TURN_START：唯一允许把某个 turn 设为 active 的入口。 */
    activateTurn(turnId: string, revision?: number | null, instanceId?: string | null): boolean {
      if (!turnId) return false;
      this.adoptInstance(instanceId);
      // 陈旧事件：整条事件不产生**任何**状态变化（不能只跳过 revision 比较）
      if (!this.noteQueueRevision(revision)) return false;
      this.forgetQueuedTurn(turnId);
      this.activeTurnId = turnId;
      this.turnQueue = {
        ...this.turnQueue,
        running: { turn_id: turnId, message: this.turnQueue.running?.message ?? "" },
      };
      this.turnRunning = true;
      if (this.turnPhase === "idle") this.turnPhase = "waiting";
      return true;
    },
    /**
     * TURN_START 携带 request_id 时的精确关联（契约 5）。
     *
     * 事件层在分发 TURN_START 时调用：把「这次发送对应的轮次已经开始」记下来。
     * 之后发生的一切都据此判断：
     * * 受理回执/查证命中不得改写该轮运行态（它们本来就只单向落定 attempt）；
     * * 查证 404（后端重启 = 记录丢失）时**不**收敛运行态 —— 轮次可能真的在跑；
     * * 该 attempt 的 turn_id 在这里就能关联上，不必等回执。
     */
    noteTurnStartedForRequest(requestId: string, turnId?: string) {
      if (!requestId) return;
      if (!this.startedRequestIds.includes(requestId)) {
        this.startedRequestIds = [...this.startedRequestIds.slice(-199), requestId];
      }
      if (turnId) {
        const attempt = this._attemptByRequestId(requestId);
        if (attempt && !attempt.turnId) attempt.turnId = turnId;
      }
    },
    
    /**
     * 后端实例变化（进程重启）→ revision 基准作废。
     *
     * 重启后新实例的 revision 会从 1 开始；如果不重置基准，
     * 新实例的一切都会被当成「比 135 旧」而丢弃，界面就永远不再更新。
     */
    adoptInstance(instanceId?: string | null): boolean {
      if (!instanceId) return false;
      if (this.instanceId === instanceId) return false;
      this.instanceId = instanceId;
      this.queueRevision = 0;
      // 实例切换：在飞的收件箱请求属于旧实例，整个作废（代次 +1）。
      // 旧请求的 finally 因此不会再解锁 loading；新实例的读取可以立刻发起。
      this._recoverySeq += 1;
      this._recoveryLoadingInstance = null;
      this.recoveryLoading = false;
      return true;
    },
    /**
     * 记录快照版本。
     * 返回 false 表示这份快照比已知状态更旧，调用方应当丢弃它。
     * 没有版本号（旧事件 / 测试）时一律接受，保持向后兼容。
     */
    noteQueueRevision(revision?: number | null): boolean {
      if (typeof revision !== "number" || !Number.isFinite(revision)) return true;
      if (revision < this.queueRevision) return false;
      this.queueRevision = revision;
      return true;
    },
    /** SEND 只表示「后端受理了」：登记为排队，不改变 active。 */
    markTurnQueued(turnId: string) {
      if (!turnId) return;
      if (!this.queuedTurnIds.includes(turnId)) {
        this.queuedTurnIds = [...this.queuedTurnIds, turnId];
      }
    },
    forgetQueuedTurn(turnId: string) {
      if (!turnId) return;
      this.queuedTurnIds = this.queuedTurnIds.filter((id) => id !== turnId);
      if (this.turnQueue.queued.some((q) => q.turn_id === turnId)) {
        this.turnQueue = {
          ...this.turnQueue,
          queued: this.turnQueue.queued.filter((q) => q.turn_id !== turnId),
        };
      }
    },
    isQueuedTurn(turnId: string) {
      return Boolean(turnId) && this.queuedTurnIds.includes(turnId);
    },
    /**
     * 这一轮的用户消息是否还标着「等待中」（已受理、还没开始）。
     *
     * 与 isQueuedTurn 的区别：队列快照可能已经把它摘出 queued 列表，但消息上的
     * 「等待中」标记（以及它「从未开始」这个事实）还在 —— 迟到 / 竞争到达的
     * 结束事件要靠它判断「这确实是一个排队轮的结局」（§七 C1/C5）。
     */
    hasQueuedMessage(turnId: string): boolean {
      const id = String(turnId ?? "");
      if (!id) return false;
      return this.messages.some((m) => m.role === "user" && m.turnId === id && m.queued === true);
    },
    /**
     * 排队中的 turn 已经有结局（取消 / 准备失败）。
     *
     * 结束事实由 recordTurnFacts **先**落地，这里只负责清理排队标记：
     * * 清掉这条用户消息的「等待中」；
     * * 把它登记为「已取消」（对话页入口④「排队」可查看）；
     * * 绝不触碰 active / turnRunning —— 正在跑的可能是另一轮。
     */
    concludeQueuedTurn(turnId: string) {
      const id = String(turnId ?? "");
      if (!id) return;
      const message = this.messages.find((m) => m.role === "user" && m.turnId === id);
      for (const m of this.messages) {
        if (m.role === "user" && m.turnId === id && m.queued) m.queued = false;
      }
      if (message) {
        this.queuedMessageIds = this.queuedMessageIds.filter((mid) => mid !== message.id);
      }
      if (!this.turnQueue.cancelled.some((c) => c.turn_id === id)) {
        this.turnQueue = {
          ...this.turnQueue,
          cancelled: [
            ...this.turnQueue.cancelled,
            { turn_id: id, message: message?.content ?? "" },
          ],
        };
      }
      this.forgetQueuedTurn(id);
    },
    /**
     * 应用一份**权威队列快照**（TURN_QUEUE 事件，或 RESYNC 后重新拉取的快照）。
     *
     * 快照必须能同时做两件相反的事：
     * - 恢复：running=A → active=A（重连 / 丢帧后本地不知道谁在跑）；
     * - 清除：running=null → active=null（服务器早就跑完了，本地不能还停在「正在运行」）。
     *
     * 同时用 revision 挡住**旧快照覆盖新状态**（TURN_START 之后晚到的 running=null）。
     */
    applyTurnQueue(snapshot: TurnQueueSnapshot): boolean {
      this.adoptInstance(snapshot.instance_id);
      // 先校验、再落地：旧快照必须**整条**丢弃，
      // 否则会出现「active 用新数据、QueueChip 用旧数据」这种半应用状态。
      if (!this.noteQueueRevision(snapshot.revision)) return false;

      const running = snapshot.running ?? null;
      const queued = snapshot.queued ?? [];
      this.turnQueue = {
        running,
        queued,
        cancelled: snapshot.cancelled ?? this.turnQueue.cancelled,
      };
      this.queuedTurnIds = queued.map((q) => q.turn_id);
      this.activeTurnId = running?.turn_id ?? null;
      if (this.activeTurnId) this.forgetQueuedTurn(this.activeTurnId);
      // 「有活要干」= 正在跑，或还有排队在等。排队中时停止按钮仍可用
      // （后端只会取消真正在跑的那一轮，不会误伤排队项）。
      const busy = Boolean(this.activeTurnId) || this.queuedTurnIds.length > 0;
      this.turnRunning = busy;
      if (!busy) {
        this.turnPhase = "idle";
        this.cancelling = null;
      } else if (this.turnPhase === "idle") {
        this.turnPhase = "waiting";
      }
      return true;
    },
    /** 一轮结束：清掉 running 指针（同样只由这一处写，保持单一真相）。 */
    endTurn(turnId: string, revision?: number | null) {
      if (revision !== undefined && revision !== null) this.noteQueueRevision(revision);
      if (this.turnQueue.running && this.turnQueue.running.turn_id === turnId) {
        this.turnQueue = { ...this.turnQueue, running: null };
      }
      if (this.activeTurnId === turnId) this.activeTurnId = null;
      // 记下「这一轮已经结束」：发送回执迟到时不能把它重新点亮（见 endedTurnIds）
      if (turnId) {
        this.endedTurnIds.push(turnId);
        if (this.endedTurnIds.length > 50) this.endedTurnIds.shift();
      }
    },
    /**
     * 一轮结束时收敛工具卡。
     *
     * 服务器保证「TURN_END 之前所有工具都已经结束」，所以此刻还显示
     * 「运行中」的卡片一定是 TOOL_END 丢在失真区间里了 —— 收口，
     * 而不是让用户一直看一个转圈的卡片。
     *
     * 这不是最终结论：如果服务器其实知道结果，下一次快照（`reconcileTools`）
     * 会把这张卡改回真实的 success / failed / cancelled。
     */
    convergeRunningTools(turnId?: string | null) {
      for (const m of this.messages) {
        if (m.role !== "tool" || !m.toolRunning) continue;
        if (turnId && m.turnId && m.turnId !== turnId) continue;
        this._markToolUnknown(m);
      }
    },
    /**
     * 用快照里的**工具执行事实**核对工具卡。
     *
     * 优先级（spec 第 20 条）：
     *
     * * 服务器给出的终态 > 本地过期的「运行中」（服务器知道就不能降级成 unknown）；
     * * 快照之后到达的实时事件 > 快照 —— 由调用方的顺序保证：
     *   快照先应用，同步期间缓存的事件随后按到达顺序补放；
     * * 服务器说「还在跑」时只点亮还没结论的卡片，绝不把已有终态降级回运行中；
     * * 两边都没有结果时才是 `unknown`。
     */
    reconcileTools(records: ToolExecutionSnapshot[]) {
      const byCall = new Map<string, ToolExecutionSnapshot>();
      for (const record of records ?? []) {
        const callId = String(record?.tool_call_id ?? "");
        if (!callId) continue;
        // 子任务内部工具不属于主对话
        if (isInternalToolTurn(record.turn_id)) continue;
        byCall.set(callId, record);
      }
      for (const m of this.messages) {
        if (m.role !== "tool" || !m.callId) continue;
        const record = byCall.get(m.callId);
        // 跨 Turn 不得串状态：别的 Turn 的同名 call_id 不是这次调用的事实，
        // 与「服务器没有这条记录」等价 —— 同样只能收口成 unknown。
        const mismatch = Boolean(record?.turn_id && m.turnId && record.turn_id !== m.turnId);
        if (!record || mismatch) {
          // 服务器也没有这次调用的记录（已按 retention 回收 / 后端重启过）：
          // 这是服务器真的不知道，不是「通知没收到」。
          if (m.toolStatus === "running" || m.toolRunning) this._markToolUnknown(m);
          continue;
        }
        if (record.status === "running") {
          if (!m.toolStatus || m.toolStatus === "unknown") {
            m.toolStatus = "running";
            m.toolRunning = true;
            m.toolOk = undefined;
            m.toolError = null;
          }
          continue;
        }
        if (record.status === "unknown") {
          if (m.toolStatus === "running") this._markToolUnknown(m);
          continue;
        }
        this._applyToolTerminal(m, record.status, record.error_summary ?? null);
      }
    },
    /** 服务器确认不了结果：如实收口成 unknown，绝不伪造 success / failed。 */
    _markToolUnknown(m: StreamMessage) {
      m.toolStatus = "unknown";
      m.toolRunning = false;
      m.toolOk = false;
      m.toolError = m.toolError ?? "结果未收到";
    },
    /** 把服务器知道的终态写进卡片（同一次调用，原位更新）。 */
    _applyToolTerminal(m: StreamMessage, status: ToolStatus, errorSummary: string | null) {
      m.toolStatus = status;
      m.toolRunning = false;
      m.toolOk = status === "success";
      if (status === "success") {
        m.toolError = null;
        return;
      }
      const known = (errorSummary ?? "").trim() || (m.toolError ?? "").trim();
      m.toolError = known || (status === "cancelled" ? "已取消" : null);
    },
    /**
     * 用快照里的活动任务集合核对独立任务卡：不在其中却还显示
     * running / queued 的，说明它的结局事件丢了 —— 按「结果未收到」收口。
     */
    reconcileSubagents(activeTaskIds: string[]) {
      const active = new Set(activeTaskIds.filter(Boolean));
      for (const m of this.messages) {
        if (m.role !== "subagent" || !m.taskId) continue;
        if (m.taskStatus !== "running" && m.taskStatus !== "queued") continue;
        if (active.has(m.taskId)) continue;
        m.taskStatus = "failed";
        m.toolOk = false;
        m.toolError = m.toolError ?? "连接中断，未收到最终结果";
      }
    },
    /** 旧签名（只给 running/queued）：等价于带快照的权威应用，保持向后兼容。 */
    syncTurnQueue(
      runningTurnId: string | null,
      queuedTurnIds: string[],
      revision?: number | null,
      instanceId?: string | null,
    ) {
      this.applyTurnQueue({
        instance_id: instanceId,
        running: runningTurnId ? { turn_id: runningTurnId, message: "" } : null,
        queued: queuedTurnIds.map((turn_id) => ({ turn_id, message: "" })),
        revision,
      });
    },
    /**
     * 继续发送一条「上次没执行」的消息。
     *
     * 只做用户点的那一次：**不自动重发**是产品语义（进程退出可能正是用户的意思，
     * 自动重放会重复花钱、重复产生回答）。
     *
     * 结果必须说清楚，不静默：
     * * 成功 → 该条从入口消失（后端台账已把它标成已处理）；
     * * **409** → 它已经不在「未执行」状态（别处处理过 / 已完成）—— 这时**不猜**，
     *   重新向服务端要一份权威状态，并把这句话原样告诉用户；
     * * 其它失败 → 保留入口，给出可重试的说明。
     */
    async resumeInterruptedTurn(turnId: string): Promise<{ ok: boolean; message: string }> {
      if (this.interruptedBusyId) {
        return { ok: false, message: "上一次操作还在提交中，请稍候" };
      }
      this.interruptedBusyId = turnId;
      this.interruptedNotice = "";
      try {
        const res = await api.resendInterruptedTurn(turnId);
        // 两个入口共用同一份「已处理」真相：收件箱里同一条也不再残留/复活
        this._syncRecoveryHandled(turnId);
        // R6：成功重发之后这一轮的本机留痕与「未完成」入口都不再给死按钮
        this.markTurnResendConsumed(turnId);
        // 不把内部 turn_id 抛给用户：他要的是"这条重新发出去了"，不是一串标识
        void res;
        this.interruptedNotice = "已经按原话题重新排队，这一轮马上开始";
        return { ok: true, message: this.interruptedNotice };
      } catch (e) {
        const status = (e as { status?: number }).status;
        if (status === 409) {
          await this.resyncTurnState();
          this.interruptedNotice =
            "这条已经被处理过了（可能已在别处继续、或已被忽略），入口已按后端最新状态刷新";
          return { ok: false, message: this.interruptedNotice };
        }
        this.interruptedNotice = `提交没有成功：${(e as Error).message}（可以重试）`;
        return { ok: false, message: this.interruptedNotice };
      } finally {
        this.interruptedBusyId = "";
      }
    },
    /**
     * 忽略一条：不再提示，但台账记录与消息原文都保留（后端不删用户数据）。
     * 同样只有真正成功才从入口移除；409 时向后端要真相。
     */
    async dismissInterruptedTurn(turnId: string): Promise<{ ok: boolean; message: string }> {
      if (this.interruptedBusyId) {
        return { ok: false, message: "上一次操作还在提交中，请稍候" };
      }
      this.interruptedBusyId = turnId;
      this.interruptedNotice = "";
      try {
        await api.dismissInterruptedTurn(turnId);
        // 两个入口共用同一份「已处理」真相：收件箱里同一条也不再残留/复活
        this._syncRecoveryHandled(turnId);
        this.interruptedNotice = "已忽略这一条（原文仍然保留在记录里）";
        return { ok: true, message: this.interruptedNotice };
      } catch (e) {
        const status = (e as { status?: number }).status;
        if (status === 409) {
          await this.resyncTurnState();
          this.interruptedNotice = "这条已经被处理过了，入口已按后端最新状态刷新";
          return { ok: false, message: this.interruptedNotice };
        }
        this.interruptedNotice = `忽略没有成功：${(e as Error).message}（可以重试）`;
        return { ok: false, message: this.interruptedNotice };
      } finally {
        this.interruptedBusyId = "";
      }
    },
    /**
     * 全部忽略：逐条提交，失败的保留在入口里并如实报数（不假装全成功）。
     */
    async dismissAllInterruptedTurns(): Promise<{ ok: boolean; message: string }> {
      if (this.interruptedBusyId) {
        return { ok: false, message: "上一次操作还在提交中，请稍候" };
      }
      const ids = this.interruptedTurns.map((t) => t.turn_id);
      if (!ids.length) return { ok: true, message: "没有需要忽略的记录" };
      this.interruptedBusyId = "ALL";
      this.interruptedNotice = "";
      let failed = 0;
      let already = 0;
      for (const id of ids) {
        try {
          await api.dismissInterruptedTurn(id);
          this._syncRecoveryHandled(id);
        } catch (e) {
          if ((e as { status?: number }).status === 409) already += 1;
          else failed += 1;
        }
      }
      this.interruptedBusyId = "";
      if (failed) {
        this.interruptedNotice = `有 ${failed} 条没有忽略成功（可以重试）；其余已忽略`;
        return { ok: false, message: this.interruptedNotice };
      }
      if (already) {
        // 已经被别处处理过的那些：不猜，直接以后端为准重新对齐
        await this.resyncTurnState();
        this.interruptedNotice = `有 ${already} 条已经被处理过，入口已按后端最新状态刷新`;
        return { ok: true, message: this.interruptedNotice };
      }
      this.interruptedNotice = "已忽略全部未完成的消息（原文仍然保留在记录里）";
      return { ok: true, message: this.interruptedNotice };
    },
    /**
     * 事件流可能已经不完整（收到 RESYNC / 重连 / 实例变化）：
     * 不再假装状态是最新的，交给**唯一恢复入口** `stores/restore.ts`。
     *
     * 保留这个方法名是因为它已经被既有调用点与用例使用；实现只有一份。
     */
    async resyncTurnState(): Promise<void> {
      await restoreRuntimeState("resync");
    },

    // -- 可恢复记录收件箱（A01 + A03）------------------------------------

    /**
     * 收下 `/api/runtime/state` 里的孤儿记录（快照里的那一份）。
     *
     * 为什么必须单独收：`orphaned_turns` 与 `interrupted_turns` 是两个出口，
     * 专用收件箱接口失败时前者仍然看得到 —— 孤儿记录一旦不可见，那条消息就
     * 永久消失（点都点不到）。它们先与**本次快照时刻**的已处理集合过滤一次，
     * 再与收件箱合并；下一次快照到达时会重新合并，所以旧快照不会复活已处理的记录。
     */
    adoptOrphanedTurns(turns: InterruptedTurn[] | undefined) {
      this._pendingOrphanedTurns = (turns ?? []).map((t) => ({ ...t }));
      this.mergeRecoveryInbox();
    },
    /**
     * 把「运行时快照里的孤儿」与「收件箱接口的记录」并成同一份清单。
     *
     * 去重规则：同一条 id 只出现一次；两边都有时**以收件箱记录为准**（它带
     * `actions` 与归属说明，能真的操作）。
     */
    mergeRecoveryInbox() {
      const resolved = new Set(this._recoveredResolvedIds);
      const merged: RecoveryRecordView[] = [];
      const seen = new Set<string>();
      for (const record of this.recoveryRecords) {
        if (!record?.record_id || resolved.has(record.record_id) || seen.has(record.record_id)) {
          continue;
        }
        seen.add(record.record_id);
        merged.push(record);
      }
      for (const turn of this._pendingOrphanedTurns) {
        const id = String((turn as { turn_id?: string }).turn_id ?? "");
        if (!id || resolved.has(id) || seen.has(id)) continue;
        seen.add(id);
        merged.push(orphanedTurnToRecord(turn));
      }
      // 服务端说「还有没返回的」时，总数不能被本地合并改小 —— 截断提示必须真实
      this.recoveryTotal = Math.max(this.recoveryTotal, merged.length);
      this.recoveryRecords = merged;
      // 收件箱清单变了：入口①「发送异常」与恢复收件箱共用的那份派生清单也要跟着收敛
      this._syncInterruptedTurns();
      // F04：持久话题恢复事项是同一批事实的另一个出口（独立于活动轮次）
      this._mergeTopicRecoveryItems();
    },
    /**
     * F04：把「持久清单（权威）」与「TOPIC_PHASE 事件种子」合并成待恢复入口。
     *
     * 纪律：
     * * 已完成 / 已 resolved 的 record_id 一律不进入入口（迟到快照与事件重放不得复活）；
     * * 同 record_id 按版本合并：清单优先于事件种子，同源比较 updated_at / attempt_count，
     *   更旧的迟到数据不覆盖较新事实；
     * * 活动轮次的旧失败提示（topicRecovery）对应的记录已不存在时一并收口。
     */
    _mergeTopicRecoveryItems() {
      const resolved = new Set(this._recoveredResolvedIds);
      const byId = new Map<string, TopicRecoveryItem>();
      for (const record of this.recoveryRecords) {
        const item = topicRecoveryItemFromRecord(record);
        if (!item) continue;
        if (resolved.has(item.recordId)) continue;
        if (isTopicRecoveryDoneStatus(item.status)) {
          this.noteRecoveryResolved(item.recordId);
          continue;
        }
        byId.set(item.recordId, item);
      }
      for (const seed of Object.values(this._topicRecoverySeeds)) {
        if (!seed?.recordId || resolved.has(seed.recordId) || byId.has(seed.recordId)) continue;
        if (isTopicRecoveryDoneStatus(seed.status)) {
          this.noteRecoveryResolved(seed.recordId);
          continue;
        }
        /**
         * 权威完整清单里没有它 = 这条已经有结局；只对**读取开始前**登记的种子生效，
         * 读取期间新到的失败事件不能被旧清单误删（拉不到/截断时同样保留）。
         */
        if (
          this._recoveryListingComplete &&
          (seed.seededSeq ?? 0) <= this._recoveryListingSeedSeq
        ) {
          this.noteRecoveryResolved(seed.recordId);
          continue;
        }
        byId.set(seed.recordId, seed);
      }
      // 与本地较新事实合并：更旧的迟到数据不覆盖
      for (const existing of this.topicRecoveryItems) {
        if (resolved.has(existing.recordId)) continue;
        const incoming = byId.get(existing.recordId);
        if (!incoming) {
          /**
           * 一份完整权威清单里没有它 = 这条已经有结局（answered / 已被处理）。
           * 本地记入 resolved，旧事件/旧快照不得把它复活；读取失败/截断时保留入口。
           */
          if (this._recoveryListingComplete) {
            this.noteRecoveryResolved(existing.recordId);
            continue;
          }
          byId.set(existing.recordId, existing);
          continue;
        }
        if (compareTopicRecoveryItem(incoming, existing) < 0) {
          byId.set(existing.recordId, existing);
        }
      }

      this.topicRecoveryItems = [...byId.values()].sort((a, b) => {
        const timeDiff = topicRecoveryTimeOf(b) - topicRecoveryTimeOf(a);
        if (timeDiff !== 0) return timeDiff;
        return String(b.recordId).localeCompare(String(a.recordId));
      });
      // 活动轮次的失败提示若对应的记录已经有结局（成功 / 不存在），旧提示不再成立
      const active = this.topicRecovery;
      if (active?.recordId) {
        const stillPending = this.topicRecoveryItems.some(
          (item) => item.recordId === active.recordId,
        );
        if (!stillPending) this.topicRecovery = null;
      }
    },
    /** 按 record_id 找一条持久恢复事项（内部用；没有就是 null）。 */
    _findTopicRecoveryItem(recordId: string): TopicRecoveryItem | null {
      const id = String(recordId ?? "").trim();
      if (!id) return null;
      return this.topicRecoveryItems.find((item) => item.recordId === id) ?? null;
    },
    /**
     * 关闭一条话题恢复事项（F04：权威成功 / 用户主动处理）。
     *
     * 本地记入已 resolved（迟到的清单快照与事件重放不得复活）、从两个入口移除、
     * 清掉对应的旧失败提示；不触碰别的记录、不改活动轮次、不动导航与审批队列。
     */
    resolveTopicRecovery(recordId: string) {
      const id = String(recordId ?? "").trim();
      if (!id) return;
      this._syncRecoveryHandled(id);
      if (this._topicRecoverySeeds[id]) {
        const next = { ...this._topicRecoverySeeds };
        delete next[id];
        this._topicRecoverySeeds = next;
      }
      this.topicRecoveryItems = this.topicRecoveryItems.filter((item) => item.recordId !== id);
      if (this.topicRecovery?.recordId === id) this.topicRecovery = null;
    },
    /**
     * 从 `_rawInterruptedTurns` 派生出界面渲染的 `interruptedTurns`。
     *
     * 两个入口（SendIssuesPanel 入口①「发送异常」与 RecoveryInbox）覆盖的是**同一批**事项，
     * 同一条记录绝不能同时出现在两边（那会让用户对同一条重复操作，且状态各说各话）。
     * 收件箱已经覆盖的 id 由新入口独家提供操作；收件箱拉不到时旧入口仍然兜底显示
     * （覆盖不会因此丢失）。已确认处理的 id 两边都过滤：稍旧的快照不许复活它们。
     */
    _syncInterruptedTurns() {
      const resolved = new Set(this._resolvedInterruptedTurnIds);
      const covered = new Set(this.recoveryRecords.map((r) => r.record_id));
      this.interruptedTurns = this._rawInterruptedTurns.filter(
        (t) => !resolved.has(t.turn_id) && !covered.has(t.turn_id),
      );
    },
    /**
     * 一条记录已经被处理掉（继续 / 忽略）：两个入口共用这一份「已处理」真相。
     *
     * * 从收件箱清单移除，并记入两个「已处理」集合（新旧快照都不许复活）；
     * * 总数**有依据地**减一：这条本来就属于服务端匹配集合（列表里拿到的，或
     *   合并进总数的那份孤儿）—— 不重读清单（既有契约要求就地更新），
     *   也不把未知数量猜成 0；
     * * 重新派生旧入口的清单，让另一处入口不再残留。
     */
    _syncRecoveryHandled(recordId: string) {
      if (!recordId) return;
      const had = this.recoveryRecords.some((r) => r.record_id === recordId);
      this.recoveryRecords = this.recoveryRecords.filter((r) => r.record_id !== recordId);
      this.noteRecoveryResolved(recordId);
      this.noteInterruptedTurnResolved(recordId);
      if (had) {
        this.recoveryTotal = Math.max(this.recoveryRecords.length, this.recoveryTotal - 1);
      }
      this._syncInterruptedTurns();
    },
    /** 本地确认一条可恢复记录已经处理掉：旧快照不许把它复活。 */
    noteRecoveryResolved(recordId: string) {
      if (!recordId || this._recoveredResolvedIds.includes(recordId)) return;
      this._recoveredResolvedIds.push(recordId);
      if (this._recoveredResolvedIds.length > 200) this._recoveredResolvedIds.shift();
    },
    /**
     * R19-B：收到「恢复清单可能变了」通知时请求刷新（在途合并，不并发第二个快照请求）。
     *
     * * 空闲：直接复用既有 loadRecoveryInbox()；
     * * 同实例已有清单请求在途：只登记「完成后补拉一轮」，由那次请求的 finally 兑现；
     * * 在途请求属于旧实例（实例已切换）：新实例必须能立刻读，不受旧单飞锁阻挡。
     * 普通并发 loadRecoveryInbox() 的既有单飞语义不受影响（补拉只由本入口登记）。
     */
    requestRecoveryInboxRefresh(): void {
      const inFlightSameInstance =
        this.recoveryLoading && this._recoveryLoadingInstance === this.instanceId;
      if (inFlightSameInstance) {
        this._recoveryRefreshQueued = true;
        return;
      }
      void this.loadRecoveryInbox();
    },
    /**
     * 拉一次收件箱（**单飞**）。
     *
     * 单飞的理由与发布闸门一样：恢复入口（连接建立 / 重连 / RESYNC / 实例变化）
     * 可能几乎同时触发好几次，没必要发同样四五个请求。失败时**保留上一次的清单**
     * 并写下可重试说明 —— 绝不把「拉不到」擦成「没有未完成的事」。
     */
    async loadRecoveryInbox(): Promise<void> {
      const instanceAtStart = this.instanceId;
      // 单飞只约束**同一实例**：已经在飞的请求若是旧实例的，新实例必须能继续读，
      // 不能被旧请求的锁挡在门外。
      if (this.recoveryLoading && this._recoveryLoadingInstance === instanceAtStart) return;
      const seq = ++this._recoverySeq;
      this._recoveryLoadingInstance = instanceAtStart;
      this.recoveryLoading = true;
      this.recoveryError = "";
      // 读取在飞期间不把「清单里没有」当成「已经有结局」（拉不到 ≠ 没有）
      this._recoveryListingComplete = false;
      this._recoveryListingSeedSeq = this._topicRecoverySeedSeq;
      try {
        const listing = await fetchRecoveryRecords();
        // 迟到响应（实例已切换 / 已有更新的请求）：整段丢弃，一个字段都不许写
        if (!this._recoveryResultBelongs(seq, instanceAtStart)) return;
        this.recoveryRecords = listing.records ?? [];
        // 完整且未截断的清单才是权威：缺席的记录 = 已经有结局
        this._recoveryListingComplete = listing.truncated !== true;
        this.recoveryTotal =
          typeof listing.total === "number" && Number.isFinite(listing.total)
            ? listing.total
            : this.recoveryRecords.length;
      } catch (e) {
        // 失败也必须属于当前实例：旧实例的错误不能写到新实例的清单上
        if (!this._recoveryResultBelongs(seq, instanceAtStart)) return;
        // 拉不到 ≠ 没有：保留既有清单（含快照里的孤儿），说明这一份可能不完整
        this.recoveryError =
          `没能读取「未完成事项」清单：${(e as Error).message}` +
          "（已显示的记录仍然可以处理，可以重试）";
      } finally {
        // 只有仍属于当前实例、且自己还是最新一次请求的那次加载才允许合并与解锁 ——
        // 旧请求不得把新请求的 loading 提前关掉。
        const ownsLoading = this._recoveryResultBelongs(seq, instanceAtStart);
        if (ownsLoading) {
          // 合并放在 finally：无论成功失败，快照里的孤儿都必须在这一份清单里看得见
          this.mergeRecoveryInbox();
          this._recoveryLoadingInstance = null;
          this.recoveryLoading = false;
        }
        /**
         * R19-B：事件在飞期间登记的「完成后补拉一轮」。只在本次请求成功取得结果并
         * 解锁时兑现（ownsLoading），并先清标记 —— 同一批通知只补拉一次；补拉本身
         * 再到达通知时可以登记下一轮。旧实例 / 已被更新请求取代的加载不代为补拉。
         */
        if (ownsLoading && this._recoveryRefreshQueued) {
          this._recoveryRefreshQueued = false;
          await this.loadRecoveryInbox();
        }
      }
    },
    /** 这次收件箱读取是否仍属于「当前实例 + 最新一次请求」。 */
    _recoveryResultBelongs(seq: number, instanceAtStart: string | null): boolean {
      return seq === this._recoverySeq && this.instanceId === instanceAtStart;
    },
    /** 找到一条记录；找不到时给出可读原因（不抛半截状态）。 */
    _recoveryRecord(recordId: string): RecoveryRecordView | null {
      return this.recoveryRecords.find((r) => r.record_id === recordId) ?? null;
    },
    /** 单飞闸门：同一条记录只允许一个请求在飞。 */
    _beginRecoveryAction(recordId: string): RecoveryOutcome | null {
      if (this.recoveryBusyId) {
        return { ok: false, message: "上一次操作还在提交中，请稍候" };
      }
      if (!recordId) {
        return { ok: false, message: "这条记录没有标识，无法处理（请重试）" };
      }
      this.recoveryBusyId = recordId;
      this.recoveryError = "";
      return null;
    },
    /**
     * 失败：保留这条记录（可重试），把可读原因就地写出来。
     *
     * **409 不等于「已经被处理过」**：后端在好几种情况下都回 409 —— 记录状态已经变化、
     * 原写入者还在运行不能接管、孤立记录要先修复再继续。这些情况下这条记录**仍然在
     * 权威清单里**，所以绝不能凭本地猜测把它标成「已解决」再遮掉（那正是「以不确定为
     * 由永久隐藏记录」）。只做一件事：重新拉一次权威清单，由后端决定它还在不在；
     * 原因用后端给的那句话，不自己编。
     */
    _failRecovery(_recordId: string, prefix: string, e: unknown): RecoveryOutcome {
      const conflict = isRecoveryConflict(e);
      const serverReason = String((e as Error)?.message ?? "").trim();
      const message = conflict
        ? `${prefix}没有完成：${serverReason || "这条记录的状态已经变化"}（清单已按后端最新状态刷新，可重试）`
        : `${prefix}没有成功：${serverReason || "未知原因"}（可以重试）`;
      this.recoveryError = message;
      if (conflict) {
        // 不猜本地状态：只重新要一份真相（不再本地标记 resolved，避免遮掉仍然可操作的记录）
        void this.loadRecoveryInbox();
      }
      return { ok: false, message };
    },
    /**
     * 「继续这一条」。
     *
     * 只有后端确认成功才从入口移除（**不做乐观移除**）；失败就地保留 + 原因 + 重试。
     * 不在这里自动重发：进程退出可能正是用户的意思。
     */
    async continueRecovery(recordId: string): Promise<RecoveryOutcome> {
      const gate = this._beginRecoveryAction(recordId);
      if (gate) return gate;
      const record = this._recoveryRecord(recordId);
      try {
        const res = await continueRecoveryCall(recordId, {
          expected_class: String(record?.state_class ?? ""),
          expected_status: String(record?.status ?? ""),
        });
        if (!res?.ok) {
          throw new Error("后端没有确认这条记录可以继续");
        }
        // 两个入口共用同一份「已处理」真相（列表 / total / 旧入口一起收敛）
        this._syncRecoveryHandled(recordId);
        this.recoveryError = "已经按原话题重新排队，这一轮马上开始";
        return { ok: true, message: this.recoveryError };
      } catch (e) {
        return this._failRecovery(recordId, "继续这条记录", e);
      } finally {
        this.recoveryBusyId = "";
      }
    },
    /**
     * 「修好这一条」（孤立重发）。
     *
     * 修复本身不改消息原文、不新建 turn：成功之后这条回到「可继续 / 可忽略」，
     * 仍然要用户明确点一下才会重发。
     */
    async repairOrphan(recordId: string): Promise<RecoveryOutcome> {
      const gate = this._beginRecoveryAction(recordId);
      if (gate) return gate;
      const record = this._recoveryRecord(recordId);
      try {
        const res = await repairOrphanCall(recordId, String(record?.state_class ?? "orphaned_claim"));
        if (res && res.ok === false && res.repaired !== true) {
          // 后端明确说「这条不在孤儿状态 / 已经真正重发过」：不假装修好了
          const why = (res.reason || "").trim();
          this.recoveryError = why
            ? `这条记录没有需要修复的地方：${why}`
            : "这条记录已经不在可修复状态（可能已经真正重发过）";
          return { ok: false, message: this.recoveryError };
        }
        if (record) {
          const fixed = repairedRecord(record);
          this.recoveryRecords = this.recoveryRecords.map((r) =>
            r.record_id === recordId ? fixed : r,
          );
          // 让快照里的孤儿也被替换成修好后的形状
          this._pendingOrphanedTurns = this._pendingOrphanedTurns.filter(
            (t) => String((t as { turn_id?: string }).turn_id ?? "") !== recordId,
          );
        }
        this.recoveryError = "已经修好这条记录：现在可以继续发送，或忽略它";
        return { ok: true, message: this.recoveryError };
      } catch (e) {
        return this._failRecovery(recordId, "修复这条记录", e);
      } finally {
        this.recoveryBusyId = "";
      }
    },
    /**
     * F01：「确认写下这条无归属记录的旧执行者已经停止」。
     *
     * 旧版本不写实例 / 心跳 / 归属 —— 库里没有证据说明它停了，所以 continue /
     * ignore / repair / requeue 默认全被挡住。这是**唯一**的解锁入口：由用户显式
     * 承担「旧进程已经退出」这个判断，服务端把它持久化下来。
     *
     * 确认本身不执行任何东西，也不改消息原文；确认之后重读清单，让按钮的真实可用性
     * 仍由服务端判定（前端不自己猜哪一条变成可点了）。
     */
    async confirmStopped(recordId: string): Promise<RecoveryOutcome> {
      const gate = this._beginRecoveryAction(recordId);
      if (gate) return gate;
      const record = this._recoveryRecord(recordId);
      try {
        const res = await confirmStoppedCall(recordId, String(record?.state_class ?? ""));
        if (!res || res.ok !== true || res.confirmed !== true) {
          throw new Error("后端没有确认这条记录");
        }
        this.recoveryRecords = this.recoveryRecords.map((r) =>
          r.record_id === recordId ? { ...r, confirmed_stopped: true } : r,
        );
        // 真实可用性由服务端重新判定（动作列表是服务端给的，前端不重算）
        await this.loadRecoveryInbox();
        this.recoveryError = "已确认旧执行者已停止：现在可以继续或忽略了";
        return { ok: true, message: this.recoveryError };
      } catch (e) {
        return this._failRecovery(recordId, "确认旧执行者已停止", e);
      } finally {
        this.recoveryBusyId = "";
      }
    },
    /**
     * 「忽略这一条」：不再提示，但原文与记录都由后端保留（前端不删数据）。
     * 只有真正成功才从入口移除；409 时向后端要真相。
     */
    async ignoreRecovery(recordId: string): Promise<RecoveryOutcome> {
      const gate = this._beginRecoveryAction(recordId);
      if (gate) return gate;
      const record = this._recoveryRecord(recordId);
      try {
        await ignoreRecoveryCall(recordId, String(record?.state_class ?? ""));
        // 两个入口共用同一份「已处理」真相（列表 / total / 旧入口一起收敛）
        this._syncRecoveryHandled(recordId);
        this.recoveryError = "已忽略这一条（原文仍然保留在记录里）";
        return { ok: true, message: this.recoveryError };
      } catch (e) {
        return this._failRecovery(recordId, "忽略这条记录", e);
      } finally {
        this.recoveryBusyId = "";
      }
    },
    /**
     * 「重新排队」（归属已死的派生任务）。
     *
     * `attempts` / `last_error` 由后端原样保留；这里只就地把它标成等待执行，
     * 不重置任何计数（重置会让用户以为失败从没发生过）。
     */
    async requeueDerived(recordId: string): Promise<RecoveryOutcome> {
      const gate = this._beginRecoveryAction(recordId);
      if (gate) return gate;
      const record = this._recoveryRecord(recordId);
      try {
        const res = await requeueDerivedCall(recordId, {
          expected_state: String(record?.status ?? ""),
          expected_generation: record?.claim_generation ?? null,
        });
        if (res && res.ok === false) {
          throw new Error("后端没有确认这条任务可以重新排队");
        }
        this.recoveryRecords = this.recoveryRecords.map((r) =>
          r.record_id === recordId
            ? {
                ...r,
                status: String(res?.state ?? "pending"),
                state_class: "ready",
                owner_note: "",
              }
            : r,
        );
        this.recoveryError = "已经重新排队，这一项马上会被再次执行";
        return { ok: true, message: this.recoveryError };
      } catch (e) {
        return this._failRecovery(recordId, "重新排队", e);
      } finally {
        this.recoveryBusyId = "";
      }
    },
    /** 首屏那一行汇总（不入全局提示、不自动重发）。 */
    recoveryInboxSummary(): string {
      return recoveryInboxSummary(this.recoveryRecords);
    },
    /**
     * M12：把权威快照里的「未完成事项」一次性收下。
     *
     * * `interrupted_approvals`：上一次进程结束时没执行的工具操作（只说明事实）；
     * * `interrupted_turns`：已经被接受、但没执行完的用户消息。
     *
     * 快照是权威，但它可能是在某个事项**刚刚结束之前**取的 —— 本地已经确认
     * 结束（用户点了继续 / 忽略，或别处处理过）的那些不能被它复活成一个
     * 点不动的假待办，所以这里按「本地已确认结束」的 id 过滤。
     */
    applyInterruptedState(
      approvals: {
        approval_id: string;
        kind: string;
        what: string;
        created_at: string;
      }[],
      turns: InterruptedTurn[],
      orphanedTurns?: InterruptedTurn[],
    ) {
      this.interruptedOperations = (approvals ?? []).map((item) => ({
        approval_id: item.approval_id,
        kind: item.kind,
        what: item.what,
        createdAt: item.created_at,
      }));
      this._rawInterruptedTurns = (turns ?? []).map((t) => ({ ...t }));
      /**
       * 孤儿记录（抢占过、没有后继）走**同一份收件箱**：它们不在
       * `interrupted_turns` 里，所以必须有这个出口，否则那条消息永久消失。
       * 收进来时按「本地已处理 id」过滤 —— 旧快照不许复活已处理记录。
       * 这一步会顺带把旧入口的派生清单收敛（收件箱覆盖的记录不重复出现在两边）。
       */
      this.adoptOrphanedTurns(orphanedTurns);
      this._syncInterruptedTurns();
    },
    /** 本地确认一条「未执行消息」已经结束（继续 / 忽略成功）：不允许快照把它复活。 */
    noteInterruptedTurnResolved(turnId: string) {
      if (!turnId || this._resolvedInterruptedTurnIds.includes(turnId)) return;
      this._resolvedInterruptedTurnIds.push(turnId);
      if (this._resolvedInterruptedTurnIds.length > 200) this._resolvedInterruptedTurnIds.shift();
    },
    /**
     * 拉一次开发任务列表（连接建立 / RESYNC / 一轮结束之后调用）。
     *
     * 失败时**保留上一次的结果**：这是补充信息，不值得为它弹错误；但也不能把
     * 「拉不到」擦成空列表 —— 那会让用户以为任务没了，或以为事情已经做完。
     */
    async refreshDevTasks(): Promise<void> {
      const seq = ++this._devTasksSeq;
      const instanceAtStart = this.instanceId;
      try {
        const res = await api.getDevTasks();
        // 归属校验：有更新的刷新已经发起 → 这份是旧列表，别覆盖新的
        if (seq !== this._devTasksSeq) return;
        // 归属校验：期间后端换了实例 → 旧实例的任务列表不是当前状态
        if (this.instanceId !== instanceAtStart) return;
        this.devTasks = res.tasks ?? [];
      } catch {
        // 安静地保留旧值（noticeable 的失败由主流程的 lastError 负责，这里不抢戏）
      }
      await this.refreshDevAuthorizations();
    },
    /** 拉一次执行授权范围（展开任务清单、每轮结束时用）。 */
    async refreshDevAuthorizations(): Promise<void> {
      const seq = ++this._devAuthSeq;
      const instanceAtStart = this.instanceId;
      try {
        const res = await api.listDevAuthorizations();
        if (seq !== this._devAuthSeq) return;
        if (this.instanceId !== instanceAtStart) return;
        this.devAuthorizations = res.authorizations ?? [];
      } catch {
        // 同上：这是补充信息，失败保留旧值
      }
    },
    /**
     * 收回一个任务的执行授权。返回是否真的收回 —— 失败时**不能**假装已经收回。
     */
    async revokeDevAuthorization(taskId: string): Promise<boolean> {
      try {
        const res = await api.revokeDevAuthorization(taskId);
        if (!res.revoked) return false;
        this.devAuthorizations = this.devAuthorizations.filter(
          (item) => item.task_id !== taskId,
        );
        const task = this.devTasks.find((item) => item.id === taskId);
        if (task) task.authorized = false;
        return true;
      } catch {
        return false;
      }
    },
    /**
     * 放弃一项没做完的开发任务。返回后端是否确认（`ok`）、状态词与一句人话。
     *
     * **不做乐观移除**：只有 `ok === true` 才把这一条从本地列表去掉。后端说
     * 「正在执行」「已经做完」时，列表一行都不动，原因原样交回界面显示。
     *
     * 网络异常也返回（`status: "network_error"`）而不是抛出：调用方要能如实说
     * 「这次没有放弃」并允许重试，不能把请求失败装成已放弃。
     */
    async abandonDevTask(
      taskId: string,
    ): Promise<{ ok: boolean; status: string; message: string }> {
      let res: DevAbandonResult;
      try {
        res = await api.abandonDevTask(taskId);
      } catch (e) {
        return {
          ok: false,
          status: "network_error",
          message:
            `没能放弃这项开发（请求没有得到后端确认）：${(e as Error).message}。` +
            "这项任务还在列表里，可以再试一次。",
        };
      }
      if (!res.ok) {
        // 后端明确拒绝（正在执行 / 已经做完）：什么都不改，原因原样交给界面
        return { ok: false, status: res.status, message: res.message };
      }
      // 后端已确认放弃：先让界面与「已放弃」对齐，再按权威列表拉一次
      this.devTasks = this.devTasks.filter((item) => item.id !== taskId);
      this.devAuthorizations = this.devAuthorizations.filter(
        (item) => item.task_id !== taskId,
      );
      await this.refreshDevTasks();
      return { ok: true, status: res.status, message: res.message };
    },
    /**
     * 中止「正在准备附件」的那一次发送：**以服务端确认为准**（契约 §1.1）。
     *
     * 客户端 abort 不是证据 —— 只有后端的 cancelled / already_started 才算事实。
     * 返回 null 表示**拿不到确认**（请求失败）：调用方要保留原因与可用操作，
     * 不得提前宣称「已中止」。
     */
    async cancelPreparing(
      prepareId: string,
    ): Promise<{ state: "cancelled" | "already_started" | "unknown"; turnId: string | null } | null> {
      try {
        const res = await api.cancelPreparing(prepareId);
        if (res?.already_started) {
          return { state: "already_started", turnId: res.turn_id ?? null };
        }
        if (res?.cancelled) {
          return { state: "cancelled", turnId: res.turn_id ?? null };
        }
        return { state: "unknown", turnId: null };
      } catch (e) {
        this.lastError = `中止失败：${(e as Error).message}`;
        return null;
      }
    },
    /**
     * 按**取消确认返回的 turn_id** 停止（契约 §1.2）。
     *
     * 与 stopActiveTurn 的区别：目标来自后端确认，而不是「当前 active 轮」——
     * 另一轮在跑时用 activeTurnId 会**停错对象**。
     * 返回后端事实：cancelled=false 表示这一轮已经没有可取消的目标（例如已经结束）。
     * 返回 null 表示请求失败（拿不到事实）。
     */
    async stopTurnById(turnId: string): Promise<{ ok: boolean; cancelled: boolean } | null> {
      try {
        const res = await api.cancelTurn(turnId);
        return { ok: !!res?.ok, cancelled: !!res?.cancelled };
      } catch (e) {
        this.lastError = `停止失败：${(e as Error).message}`;
        return null;
      }
    },
    /**
     * 停止「真正在运行的主 turn」。
     *
     * 已知 active → 精确取消它；还不知道 turn_id → 让后端取消 active，
     * 绝不因为用户又发了一条排队消息就取消错对象。
     */
    async stopActiveTurn(): Promise<boolean> {
      const target = this.activeTurnId;
      try {
        if (target) await api.cancelTurn(target);
        else await api.cancelActiveTurn();
        return true;
      } catch (e) {
        this.lastError = `停止失败：${(e as Error).message}`;
        return false;
      }
    },
    pushMessage(
      msg: Omit<StreamMessage, "id" | "createdAt"> & { id?: string; createdAt?: string },
    ) {
      const item: StreamMessage = {
        id: this._nextId(),
        createdAt: new Date().toISOString(),
        topicName: this.topicName,
        turnId: this.activeTurnId,
        // 流式消息一出现就记下到达时间：下一段增量就能算出真实间隔
        ...(msg.streaming ? { deltaAt: Date.now() } : {}),
        ...msg,
      };
      this.messages.push(item);
      // 只有「本次会话里新产生的」消息才有入场动画；历史消息 loadHistory 不走这里
      if (msg.fresh !== false) {
        this.freshIds.push(item.id);
        const id = item.id;
        setTimeout(() => {
          this.freshIds = this.freshIds.filter((x) => x !== id);
        }, 600);
      }
    },
    pushUser(
      text: string,
      attachmentIds: string[] = [],
      attachments: MessageAttachment[] = [],
      /**
       * 乐观消息的 content_type（缺省 text）。
       *
       * 重试程序轮（板面提交 / 意图续作）时沿用原消息的类型：用户点「重试」看到的
       * 仍是「提交成果」，不会先冒出一条内部指令气泡。服务端仍按原轮已落库事实为准。
       */
      contentType: string | null = null,
    ) {
      const ids = attachmentIds.map((x) => String(x)).filter(Boolean);
      const refs = attachments.filter((a) => a && a.id && (!ids.length || ids.includes(a.id)));
      this.pushMessage({
        role: "user",
        content: text,
        contentType: contentType || "text",
        ...(ids.length ? { attachmentIds: ids } : {}),
        ...(refs.length ? { attachments: refs } : {}),
      });
    },
    /**
     * 一条助手正文到达（ASSISTANT 事件）。
     *
     * 契约 §1.1 / §2.1（Lead 追加契约 task-6）：
     * * `content` 是**累计全文**（同一个 delta_id 每次替换，不做增量拼接）；
     * * `delta_id` 标识一次模型调用，`seq` 单调，(delta_id, seq) 用来丢弃重复 / 迟到事件；
     * * 同一轮里**不同 delta 绝不互相覆盖**：换 delta 之前先把上一条落定，
     *   否则第二次 interim 会把第一段过程说明吃掉；
     * * 唯一允许的角色改判是 **interim → 正式回答**（提升）：该次调用结束且没有工具调用时，
     *   后端对同一个 delta_id 再发一条 `{interim:false, content:累计全文}`，这段文字
     *   原样升到正文区（同一条消息、不重打、不重复）；**正式回答 → 过程区永远不允许**；
     * * 显式 `stage_id=null` 表示「未归属」，不按「到达时的当前阶段」猜；缺字段才是旧后端。
     */
    pushAssistant(
      text: string,
      interim = false,
      streaming = false,
      meta: {
        deltaId?: string | null;
        seq?: number | null;
        /** 契约最终版：interim 时后端给同批 STAGE 的 stage_id；正式回答为 null */
        stageId?: string | null;
        /** 这一批的工具调用 id（系统事实：用于把工具补到该阶段） */
        callIds?: string[];
        /** Phase 3C（契约 §5）：正文增量帧（append / snapshot）以及流式段身份。 */
        mode?: string | null;
        append?: string | null;
        baseSeq?: number | null;
        /** 段状态（complete / sealed / stopped / interrupted / failed / streaming）。 */
        status?: string | null;
        answerId?: string | null;
        topicId?: string | null;
        deliveryEpoch?: number | null;
        segmentId?: string | null;
        protocolVersion?: number | null;
      } = {},
    ) {
      // Phase 3C：delta_id 与 segment_id 是同一个稳定身份；旧生产端可能只给其一。
      const deltaId = String(meta.deltaId ?? meta.segmentId ?? "");
      const seq =
        typeof meta.seq === "number" && Number.isFinite(meta.seq) ? Math.trunc(meta.seq) : null;
      const identity: AssistantStreamIdentity = {
        answerId: nullableText(meta.answerId),
        topicId: nullableText(meta.topicId),
        deliveryEpoch: nullableInt(meta.deliveryEpoch),
        segmentId: nullableText(meta.segmentId) ?? (deltaId || null),
      };
      // Phase 3C（契约 §4）：只有连接显式 opt-in 的 v2 编码器才会发 append。
      const isAppend = meta.mode === "append";
      const v2Snapshot =
        !isAppend && (meta.mode === "snapshot" || meta.protocolVersion === 2);
      /**
       * 中间话归属：显式给的 stage_id 优先；**只有缺字段**（旧后端）才回落到
       * 「到达时的当前阶段」。归属只看 stage_id，不靠消息相邻位置。
       *
       * 显式 `null` 是「这段文字暂时未归属」：后端随后会用同一 delta_id 补发带
       * stage_id 的累计快照，那时就地归位（见下面 existing 分支）。若在这里按
       * 「当前阶段」猜归属，同一段字会在两个阶段各留一条说明（Lead 追加契约 task-6）。
       */
      const explicitStage = meta.stageId === null ? null : String(meta.stageId ?? "").trim();
      const stageId = interim
        ? explicitStage === null
          ? null
          : explicitStage || this._currentStageIdFor(this.activeTurnId)
        : null;
      /**
       * 这一批的工具调用 id：系统事实，登记到阶段上（TOOL_START 没给 stage_id 时补归属）。
       * 先 ensureStage：ASSISTANT 的 stage_id 可能早于 STAGE 到达，占位要在这里就建好，
       * 否则 call_ids 会因为「阶段还不存在」而丢掉（STAGE 到达后就地补齐，不新建阶段）。
       */
      if (stageId) {
        const turnId = this.activeTurnId ?? "";
        if (interim) this.ensureStage(stageId, turnId);
        for (const callId of meta.callIds ?? []) {
          this.attachCallToStage(turnId, stageId, String(callId));
        }
      }

      // 1) 同一个 delta_id：累计快照**就地更新**，绝不新建第二条。
      // Phase 3C：先按 delta_id 找到该段当前消息（append 要在**身份不匹配**时也能
      // 在它上面标 assistantStreamGap）；身份是否兼容由下面的分支判断。
      /**
       * R5：v2 正式快照只认同一个正式段身份（turn + delta + answer/topic/epoch）；
       * 同一 delta_id 换了逻辑回答 / 话题 / 代次时是新段，绝不能覆盖旧话题的原文。
       * 旧协议 / 无身份快照保持原查找，append 仍在原段上标记断档（由路由先拒旧帧）。
       */
      const identifiedV2 =
        v2Snapshot &&
        interim === false &&
        (identity.answerId !== null || identity.topicId !== null || identity.deliveryEpoch !== null);
      const existing = deltaId
        ? identifiedV2
          ? this._formalSegmentByIdentity(this.activeTurnId ?? "", identity)
          : this._assistantByDeltaId(deltaId, null, null)
        : null;
      if (!existing && isAppend) {
        // append 只是某个已存在段的增量：目标不存在（乱序 / 被分页替换 / 丢帧）时
        // 绝不凭半截后缀新建一条错误正文；等权威快照（段收尾必发）来重建。
        return;
      }
      if (existing && isAppend) {
        // Phase 3C（契约 §5）：只在同一身份、同一段、未被判定断档、基 seq 恰好等于
        // 已拼到的 seq、且不是重复 / 倒序时追加。任何一项不满足 → 标记断档，
        // 保留最后一份正确正文（绝不把错误拼接给用户），不把这段当作已完成。
        const sameIdentity = sameAssistantIdentity(existing, identity);
        // 断档中忽略后续 append；interim 永远只走快照，不接受拼接。
        if (existing.assistantStreamGap === true || existing.interim === true) return;
        const baseSeq = nullableInt(meta.baseSeq);
        const appendText = typeof meta.append === "string" ? meta.append : null;
        if (
          sameIdentity &&
          appendText !== null &&
          seq !== null &&
          baseSeq !== null &&
          existing.assistantSeq !== undefined &&
          baseSeq === existing.assistantSeq &&
          seq > existing.assistantSeq
        ) {
          this._touchAssistantDelta(existing, true);
          existing.content = String(existing.content ?? "") + appendText;
          existing.assistantSeq = seq;
          if (meta.status === "streaming" || !meta.status) existing.segmentStatus = "streaming";
          return;
        }
        // 重复 / 倒序的旧 append（seq 不大于已拼到的 seq）：幂等忽略，不扰动、不标断档。
        // 身份不同时这个「旧 seq」只属于别的身份，不算重复。
        if (
          seq !== null &&
          existing.assistantSeq !== undefined &&
          seq <= existing.assistantSeq &&
          (sameIdentity || existing.answerId != null || identity.answerId != null)
        ) {
          return;
        }
        // 身份 / 基 seq 不匹配：绝不拼接，保留正确正文、标记断档；不算完成。
        existing.assistantStreamGap = true;
        return;
      }
      // 快照帧（v2 或旧累计快照）：同一 delta_id 就地替换为权威累计全文（契约 §5：
      // 身份 / base_seq 不匹配只在 append 时拒绝并标断档；快照总是权威重置）。
      const updating = existing;
      if (updating) {
        const existing = updating;
        if (v2Snapshot && interim === false && streaming === false && existing.interim !== true) {
          // v2 收尾快照（streaming=false 的正式段）：权威累计全文在 seq >= 已收值时
          // **总是**应用。即使此前本地用了 legacy 的 assistantSeq 去重口径（比如把
          // interim→formal 提升过快导致当前 seq 偏大），或处于断档状态，也必须
          // 以最终快照为准。规则是「seq >= 现有 seq」，更旧的迟到重复快照仍丢弃。
          if (!assistantSnapshotSeqAccepted(existing, seq, true)) return;
          const clearsGap = existing.assistantStreamGap === true;
          if (clearsGap) delete existing.assistantStreamGap;
          this._touchAssistantDelta(existing, false);
          existing.content = text;
          if (seq !== null) existing.assistantSeq = seq;
          this._rememberAssistantIdentity(existing, identity);
          existing.protocolVersion = 2;
          existing.interim = false;
          const status = nullableText(meta.status);
          existing.segmentStatus = status || "complete";
          return;
        }
        /**
         * 唯一允许的角色改判：**interim → 正式回答**（提升）。
         *
         * 该次调用结束且没有工具调用时，后端对同一个 delta_id 再发一条
         * `{interim:false, streaming:false, content:累计全文}`：这段文字原样升到正文区，
         * 同一条消息、不重打、不重复。反向（正式回答 → 过程区）**永远不允许**。
         */
        const promoting = interim === false && existing.interim === true;
        // v2 收尾快照（streaming=false、非 interim）在 seq >= 已收到值时总是生效：
        // 它是权威累计全文，也是断档（assistantStreamGap）之后唯一的校准来源。
        const v2Final = v2Snapshot && interim === false && streaming === false;
        // 去重：seq 不大于已收最大值的一律丢弃（重连重放 / 重复事件不回退）。
        // 提升是角色变化而不是重复：后端补发的累计快照可能带同一个 seq，必须放行；
        // 收尾快照允许 seq == 当前值（同一最后状态再确认一次）。
        if (!promoting && !assistantSnapshotSeqAccepted(existing, seq, v2Final)) return;
        // 权威 v2 快照最先落地：断档标记在 touch 之前清除（否则 final 快照会被
        // 「断档中不标完成」的守卫挡住）。身份归位、内容整体替换；旧协议不写身份字段。
        const clearingGap = v2Snapshot && !interim && existing.assistantStreamGap === true;
        if (clearingGap) delete existing.assistantStreamGap;
        this._touchAssistantDelta(existing, streaming);
        existing.content = text;
        if (seq !== null) {
          existing.assistantSeq = Math.max(seq, existing.assistantSeq ?? seq);
        }
        if (v2Snapshot && !interim) {
          this._rememberAssistantIdentity(existing, identity);
          existing.protocolVersion = 2;
          const status = nullableText(meta.status);
          if (status) existing.segmentStatus = status;
          else if (!streaming) existing.segmentStatus = "complete";
        }
        if (promoting) {
          existing.interim = false;
          // 正式回答永远不挂阶段，而且这段文字不能再作为阶段说明出现（否则出现两次）
          const before = String(existing.stageId ?? "");
          delete existing.stageId;
          if (before) this._detachInterimNote(existing, before);
          return;
        }
        // 提升之后不再接受任何往过程区的改判（interim === false 是明确的正式回答）
        if (interim && existing.interim !== false) {
          existing.interim = true;
          const before = String(existing.stageId ?? "");
          if (stageId) {
            if (before && before !== stageId) this._detachInterimNote(existing, before);
            existing.stageId = stageId;
            // 说明挂到该阶段（累计快照：同一条说明原地更新，不新增）
            this._attachInterimNote(existing, stageId);
          } else if (explicitStage === null && before) {
            // 显式未归属：先摘掉旧阶段的说明，等带 stage_id 的快照归位
            delete existing.stageId;
            this._detachInterimNote(existing, before);
          }
        }
        return;
      }

      // 2) 没有 delta_id（旧后端整段推送）：沿用「最后一条流式消息就地更新」的既有行为
      const last = this.messages[this.messages.length - 1];
      if (!deltaId && streaming && last && last.role === "assistant" && last.streaming) {
        this._touchAssistantDelta(last, true);
        last.content = text;
        if (interim) {
          last.interim = true;
          if (stageId) {
            last.stageId = stageId;
            this._attachInterimNote(last, stageId);
          }
        }
        return;
      }

      // 3) 新的一次模型调用：先落定上一条，再另起一条 —— 两段过程说明各自保留
      // Phase 3C：多段正式回答可在同一轮里并存（declare 后工具 → 下一段），
      // 新段到来时只落定**上一条**（流式不再增长），绝不能把所有还在工具间流转的
      // 正式段 / 过程说明一并改成完成态。收尾由各自的 final 快照 / TURN_END 负责。
      if (deltaId) this._settlePreviousAssistant(updating ?? existing ?? undefined);
      const formal = !interim && (meta.protocolVersion === 2 || meta.mode === "snapshot" || v2Snapshot || isAppend);
      // 流式段的状态：final 快照 / stopped / failed / interrupted / complete 都不再算 streaming；
      // 断档（尚未收到权威快照）期间不算完成 —— 保留流式态，等 final snapshot 校准。
      const segmentStatus = nullableText(meta.status);
      const keepStreaming =
        formal ? streaming : Boolean(streaming);
      this.pushMessage({
        role: "assistant",
        content: text,
        contentType: "text",
        // interim 显式写成布尔：缺省的 undefined 无法区分「正式回答」与「还没定角色」
        interim: interim === true,
        ...(keepStreaming ? { streaming: true } : {}),
        ...(deltaId ? { assistantDeltaId: deltaId } : {}),
        ...(seq !== null ? { assistantSeq: seq } : {}),
        ...(stageId ? { stageId } : {}),
        ...(formal ? { protocolVersion: meta.protocolVersion ?? null } : {}),
        ...(formal ? { segmentStatus } : {}),
        ...(formal ? identityFieldsOf(identity) : {}),
      });
      if (interim && stageId) {
        const added = this.messages[this.messages.length - 1];
        if (added) this._attachInterimNote(added, stageId);
      }
    },
    /** 把（非 temporal）正文身份写进消息；可空字段按「未提供」保留 null，不做猜测。 */
    _rememberAssistantIdentity(message: StreamMessage, identity: AssistantStreamIdentity): void {
      message.segmentId = identity.segmentId ?? message.assistantDeltaId ?? null;
      message.answerId = identity.answerId;
      message.topicId = identity.topicId;
      message.deliveryEpoch = identity.deliveryEpoch;
    },
    /**
     * 落定「上一条」还在流式输出的助手消息（新段到来 / 切换 delta 时调用）。
     * 这是旧的 finalizeAssistant() 逐条版本：只处理传入的 existing（有 deltaId）或
     * 最近一条助手消息；TURN_END 的整轮收口用 finalizeAssistantForTurn。
     */
    _settlePreviousAssistant(previous?: StreamMessage): void {
      let target = previous;
      if (!target) {
        for (let i = this.messages.length - 1; i >= 0; i -= 1) {
          const message = this.messages[i];
          if (message && message.role === "assistant") {
            target = message;
            break;
          }
        }
      }
      if (!target) return;
      // 已经发布的正式段文字不撤回、不改角色；只是不再标成仍在流式。
      // 断档未消的正式段保留流式态，等权威快照校准。
      if (target.assistantStreamGap === true && target.interim !== true) return;
      if (target.streaming) delete target.streaming;
    },
    /**
     * 把一条中间话挂到它的阶段上（作为该阶段的历次说明之一）。
     *
     * * 阶段还没建立（ASSISTANT 先于 STAGE 到达）→ 先建**占位阶段**，
     *   STAGE 到达后由 upsertStage 就地把名字 / 顺序补齐（同一 stage_id，不新建）；
     * * 同一个 delta 的累计快照**原地更新同一条说明**（按消息 id 认），
     *   绝不每来一个增量就多出一条说明；
     * * 空文本不产生说明（不占位置）。
     */
    _attachInterimNote(message: StreamMessage, stageId: string) {
      const turnId = message.turnId ?? this.activeTurnId ?? "";
      if (!turnId) return;
      this.ensureStage(stageId, turnId);
      const list = this.stagesByTurn[turnId];
      const stage = list?.find((s) => s.stageId === stageId);
      if (!stage) return;
      const text = String(message.content ?? "").trim();
      if (!text) return;
      const existing = stage.notes.find((n) => n.narrativeId === message.id);
      if (existing) {
        existing.text = text;
        return;
      }
      stage.notes.push({
        narrativeId: message.id,
        text,
        kind: "progress",
        at: message.createdAt,
      });
      // 重新赋值一次：让嵌套改动也走一遍响应式更新（与 upsertStage 保持一致）
      this.stagesByTurn = { ...this.stagesByTurn, [turnId]: [...(list ?? [])] };
    },
    /**
     * 把一条中间话从它的阶段说明里摘掉（按消息 id 认）。
     *
     * 用到它的两种情形都属于**归属变化**，不是「丢掉内容」：
     * * interim → 正式回答提升：这段文字改由正文区承担，过程区不能再留一份；
     * * 同一 delta 的累计快照换了 stage_id（或变成显式未归属）：旧阶段不该留旧文字。
     */
    _detachInterimNote(message: StreamMessage, stageId: string) {
      const turnId = message.turnId ?? this.activeTurnId ?? "";
      const list = this.stagesByTurn[turnId];
      const stage = list?.find((s) => s.stageId === stageId);
      if (!stage) return;
      const before = stage.notes.length;
      stage.notes = stage.notes.filter((n) => n.narrativeId !== message.id);
      if (stage.notes.length === before) return;
      this.stagesByTurn = { ...this.stagesByTurn, [turnId]: [...(list ?? [])] };
    },
    /**
     * 确保某个 stage_id 的阶段存在（占位）。
     *
     * ASSISTANT 的 stage_id 可能先于 STAGE 到达：先建一个没有名字的占位，
     * STAGE 到达后 upsertStage 找到同一 stage_id 就地补齐 —— 不新建第二个阶段。
     */
    ensureStage(stageId: string, turnId: string) {
      const id = String(stageId ?? "").trim();
      const turn = String(turnId ?? "");
      if (!id || !turn) return;
      const list = this.stagesByTurn[turn] ?? [];
      if (list.some((s) => s.stageId === id)) return;
      const next = [
        ...list,
        {
          stageId: id,
          index: list.length + 1,
          name: "",
          status: "running" as const,
          notes: [],
          callIds: [],
        },
      ];
      this.stagesByTurn = trimTurnMap({ ...this.stagesByTurn, [turn]: next });
    },
    /**
     * 记一次增量到达的真实节奏（相邻两次增量的间隔），并同步 streaming 标记。
     * 明确说「这条路径不支持实时生成」（streaming=false）时不假装在逐字输出。
     */
    _touchAssistantDelta(message: StreamMessage, streaming: boolean) {
      const now = Date.now();
      if (message.deltaAt) {
        message.paceMs = Math.min(400, Math.max(40, now - message.deltaAt));
      }
      message.deltaAt = now;
      // 这条文字已经**被增量更新过**：DOM 不再对它做逐字点亮（见 MessageItem 的 reveal）
      message.assistantGrew = true;
      if (streaming) {
        // Phase 3C：断档（收到不匹配的 append）期间保留流式态，绝不把可能不完整的
        // 内容当成已落定；直到权威快照（final 必为快照）到达清除断档。
        if (message.assistantStreamGap === true) return;
        message.streaming = true;
        if (message.protocolVersion === 2 && message.segmentStatus && message.segmentStatus !== "streaming" && message.segmentStatus !== "sealed") {
          // 已是终态的段不再被迟到的「流式」快照重新点亮。
          return;
        }
        return;
      }
      if (message.assistantStreamGap === true && message.interim !== true) {
        // 断档未消：不标完成、不停止流式态。
        message.streaming = true;
        return;
      }
      delete message.streaming;
    },
    /**
     * 落定**最近一条还在流式输出**的助手消息（停止逐字；interim 标记保留 ——
     * 中间话不是最终答案）。
     *
     * 为什么不能只看最后一条：工具卡会插在正文之后（正文 → 工具 → 下一段正文），
     * 只看最后一条就会漏掉那条还在 streaming 的正文 —— 它会一直显示成「正在生成」，
     * 而且换 delta 时也不会被落定（task-2 的覆盖缺陷就是从这里开始的）。
     */
    finalizeAssistant(turnId?: string | null) {
      // Phase 3C（契约 §5 / 回修）：TURN_END 收口该轮**所有**仍在流式的助手消息
      // （多段正式回答 + 过程说明都可能还在 streaming），而不是只看最后一条助手消息
      // （最后一条可能是工具卡 / 新段别的轮）。给定 turnId 时只动该轮；未给定时保持
      // 旧行为范围（最后一条助手消息）供旧调用点兼容。
      const tid = String(turnId ?? "");
      if (!tid) {
        for (let i = this.messages.length - 1; i >= 0; i -= 1) {
          const message = this.messages[i];
          if (!message || message.role !== "assistant") continue;
          if (message.assistantStreamGap === true && message.interim !== true) continue;
          if (message.streaming) delete message.streaming;
          return;
        }
        return;
      }
      let matched = 0;
      for (const message of this.messages) {
        if (!message || message.role !== "assistant") continue;
        if (String(message.turnId ?? "") !== tid) continue;
        matched += 1;
        // 断档未消的正式段不在这里假装落定（等 final 快照来清除断档）。
        if (message.assistantStreamGap === true && message.interim !== true) continue;
        if (message.streaming) delete message.streaming;
      }
      if (matched > 0) return;
      // 兼容：本地消息没有 turnId（旧调用 / 旧本地消息）时保持旧口径 —— 只收口最近一条
      // 助手消息（不跨轮猜测别的消息）。
      for (let i = this.messages.length - 1; i >= 0; i -= 1) {
        const message = this.messages[i];
        if (!message || message.role !== "assistant") continue;
        if (message.assistantStreamGap === true && message.interim !== true) continue;
        if (message.streaming) delete message.streaming;
        return;
      }
    },
    /**
     * 按**回答身份**取校准目标（契约 K2.2）：身份就是流式 delta_id。
     *
     * 有 answer_id 时只认这一条；找不到就是「缺失」——调用方据此什么都不做
     * （不猜、不新建）。turnId 为空（旧后端）时不按轮过滤。
     */
    _answerByDeltaId(turnId: string, deltaId: string): StreamMessage | null {
      const id = String(deltaId ?? "").trim();
      if (!id) return null;
      return this._assistantByDeltaId(id, turnId || null, null);
    },
    /**
     * Phase 3C（契约 §5）：按 deltaId（必要时再按 turnId / 身份）定位**当前**真实存在的消息。
     * 索引只是加速：条目命中的对象必须仍由 this.messages 持有且仍匹配，否则回退线性查找。
     * `this.messages.find` 的每次更新语义不变（同 deltaId 只更新那一条），这里只是避免
     * 每次流式增量都全表扫描；数组被替换 / 长度变化后索引自动重建。
     */
    _assistantByDeltaId(
      deltaId: string,
      turnId: string | null,
      identity: AssistantStreamIdentity | null,
    ): StreamMessage | null {
      const id = String(deltaId ?? "");
      if (!id) return null;
      const matches = (m: StreamMessage | undefined): m is StreamMessage => {
        if (!m || m.role !== "assistant") return false;
        if (String(m.assistantDeltaId ?? m.segmentId ?? "") !== id) return false;
        if (turnId && m.turnId !== turnId) return false;
        if (!identity) return true;
        return sameAssistantIdentity(m, identity);
      };
      const list = this.messages;
      const cached = assistantDeltaIndex.get(list);
      if (!cached || cached.length !== list.length) {
        const byDelta = new Map<string, StreamMessage[]>();
        for (const m of list) {
          if (!m || m.role !== "assistant") continue;
          const key = String(m.assistantDeltaId ?? m.segmentId ?? "");
          if (!key) continue;
          const bucket = byDelta.get(key);
          if (bucket) bucket.push(m);
          else byDelta.set(key, [m]);
        }
        assistantDeltaIndex.set(list, { length: list.length, byDelta });
      }
      const holder = assistantDeltaIndex.get(list);
      const bucket = holder?.byDelta.get(id);
      if (bucket) {
        for (let i = bucket.length - 1; i >= 0; i -= 1) {
          const m = bucket[i];
          // 条目仍被当前数组真实持有才算命中（防止同长度替换 / splice 后错配）。
          if (list.includes(m) && matches(m)) return m;
        }
      }
      const found = list.find((m) => matches(m)) ?? null;
      if (found && holder) {
        // 索引里没有（新 push / 旧条目已被替换）：补登记，仍以当前数组为准。
        const slot = holder.byDelta.get(id);
        if (slot) {
          if (!slot.includes(found)) slot.push(found);
        } else {
          holder.byDelta.set(id, [found]);
        }
      }
      return found;
    },
    /**
     * 该轮**最后一条「已作为正式回答发布」**的消息（interim === false）。
     *
     * 这是旧事件（没有 answer_id）的校准目标；**不再无条件回落到中间话** ——
     * 中间话不是回答（旧实现把最后一条中间话提升成正式回答，等于把过程说明当结论）。
     * 唯一例外：旧协议（没有 delta_id）里本轮只有一条助手消息时可就地提升，
     * 见 _legacySoleAssistant。
     */
    _lastFormalAnswer(turnId: string): StreamMessage | null {
      for (let i = this.messages.length - 1; i >= 0; i -= 1) {
        const m = this.messages[i];
        if (!m || m.role !== "assistant") continue;
        if (turnId && m.turnId !== turnId) continue;
        if (m.interim !== true) return m;
      }
      return null;
    },
    /**
     * 旧协议（没有 delta_id）里「这一轮只有一条助手消息」的那一条：
     * 它是这次回答的唯一候选，TURN_END 可就地把它提升为正式回答（§2.1 的既有语义）。
     * 有任何 delta_id / 有多条助手消息时返回 null —— 不在无法确定身份时猜。
     */
    _legacySoleAssistant(turnId: string): StreamMessage | null {
      let found: StreamMessage | null = null;
      let count = 0;
      for (const m of this.messages) {
        if (!m || m.role !== "assistant") continue;
        if (turnId && m.turnId !== turnId) continue;
        count += 1;
        if (count > 1) return null;
        found = m;
      }
      if (!found || found.assistantDeltaId) return null;
      return found.interim === true ? found : null;
    },
    /** 就地校准一条回答：正文（null = 不动）、注记、核对结论；绝不重启动画 / 改身份 */
    _applyAnswerCalibration(
      message: StreamMessage,
      body: string | null,
      note: string,
      verification: unknown,
    ) {
      if (body !== null) message.content = body;
      message.interim = false;
      this._attachVerification(message, verification);
      if (note) message.content = appendSystemAnnotation(message.content, note);
    },
    /**
     * TURN_END 的最终正文校准（契约 K2.2，**禁止文字相似度 / 前缀判定**）。
     *
     * 目标身份：
     * * 有 `answer_id`（= 目标回答的 delta_id）→ 只更新该 turn 内这一条；
     *   找不到该身份 = 按缺失处理（不猜、不新建、不动任何正文）；
     * * 没有 `answer_id`（旧事件）→ 该 turn 内**最后一条**正式回答（interim === false）；
     *   该 turn 没有正式回答时：旧协议单条消息就地提升（_legacySoleAssistant），
     *   否则在 final_content 非空时新建一条。
     *
     * 正文语义：
     * * `undefined` / `null`（字段缺省）= **不校准**正文（注记 / 核对结论仍可挂到目标上）；
     * * 显式空串 = 清空目标正文（消息与注记保留）；
     * * 其它一律**覆盖**为目标正文（长 -> 短不再被忽略，「12 -> 13」不会多出一条）。
     *
     * 校准只改目标那一条：不新建第二条正式回答、不重启动画、不改变身份、
     * 不把正式回答移进过程区；重复 TURN_END / 重复 delta 幂等。
     */
    applyFinalAnswer(
      text?: string | null,
      verification?: unknown,
      opts: {
        turnId?: string | null;
        annotation?: string | null;
        /** 目标回答的 delta_id（TURN_END.answer_id；旧生产端没有这个字段） */
        answerId?: string | null;
      } = {},
    ) {
      const turnId = String(opts.turnId ?? this.activeTurnId ?? "");
      const hasFinal = text !== undefined && text !== null;
      const raw = hasFinal ? String(text) : "";
      const split = splitSystemAnnotation(raw);
      const separateNote = typeof opts.annotation === "string" ? opts.annotation.trim() : "";
      const note = separateNote || split.annotation || "";
      const body = split.annotation ? split.body : raw;
      const wantedId = String(opts.answerId ?? "").trim();

      // 1) 有身份：只认这一条；缺失 = 什么都不做（不猜）
      if (wantedId) {
        const target = this._answerByDeltaId(turnId, wantedId);
        if (!target) return;
        this._applyAnswerCalibration(target, hasFinal ? body : null, note, verification);
        return;
      }

      // 2) 旧事件：该 turn 最后一条正式回答
      const lastFormal = this._lastFormalAnswer(turnId);
      if (lastFormal) {
        this._applyAnswerCalibration(lastFormal, hasFinal ? body : null, note, verification);
        return;
      }

      /**
       * 3) 该 turn 没有正式回答。
       *
       * 旧协议（没有 delta_id 的整段推送）里「这一轮的整个回答只有一条助手消息」时，
       * TURN_END 的最终正文**就地更新那一条**（interim -> 正式回答的提升，
       * 契约 §2.1）；否则按 K2 新建 —— 多条 / 有身份时无法确定身份，绝不猜。
       */
      const legacySole = hasFinal ? this._legacySoleAssistant(turnId) : null;
      if (legacySole) {
        this._applyAnswerCalibration(legacySole, body, note, verification);
        return;
      }
      // 4) 新建：只有确实给了非空 final_content 才新建（显式空串没有可清空的目标）
      if (!hasFinal || !body.trim()) return;
      this.pushMessage({
        role: "assistant",
        content: body,
        contentType: "text",
        interim: false,
        ...(turnId ? { turnId } : {}),
      });
      const added = this.messages[this.messages.length - 1];
      if (added) this._applyAnswerCalibration(added, null, note, verification);
    },
    /** R4：经既有 pushMessage 建正式段，再把它挪到逻辑插入点；保留 push 的本地 id / fresh 语义。 */
    _insertFormalAssistantLogical(
      msg: Omit<StreamMessage, "id" | "createdAt"> & { id?: string; createdAt?: string },
      beforeIndex: number,
    ): StreamMessage | null {
      const lengthBefore = this.messages.length;
      this.pushMessage(msg);
      const added = this.messages[lengthBefore];
      if (!added) return null;
      const from = this.messages.indexOf(added);
      if (from < 0) return null;
      const at = Math.max(0, Math.min(beforeIndex, this.messages.length - 1));
      if (from !== at) {
        this.messages.splice(from, 1);
        this.messages.splice(at, 0, added);
      }
      return added;
    },
    /**
     * R4：TURN_END.answers 是当前轮已交付正式段的权威事实。缺失段按答案 / 段身份
     * 恢复为新的正式段，插入逻辑位置（不重排既有用户消息 / 工具记录），并标成 v2；
     * 既有段只校准同一身份，绝不重复。answers 的合并 answer.content / final_content
     * 永远不写入单段。旧话题段保留自己的 topic/answer/epoch，不冒充当前话题。
     */
    applyFinalAnswers(
      answers: unknown,
      verification?: unknown,
      opts: { turnId?: string | null; annotation?: string | null; status?: string | null } = {},
    ): void {
      if (!Array.isArray(answers)) return;
      const turnId = String(opts.turnId ?? this.activeTurnId ?? "");
      const note = typeof opts.annotation === "string" ? opts.annotation.trim() : "";
      const validAnswers = answers.filter(
        (answer): answer is Record<string, unknown> =>
          Boolean(answer) && typeof answer === "object" && !Array.isArray(answer),
      );
      if (!validAnswers.length) return;
      const currentScope =
        this._formalDeliveryScope?.turnId === turnId ? this._formalDeliveryScope : null;
      const pending = this._formalDeliveryPending?.turnId === turnId ? this._formalDeliveryPending : null;
      const sameScope = (a: FormalDeliveryScope, b: FormalDeliveryScope): boolean =>
        a.answerId === b.answerId && a.topicId === b.topicId && a.deliveryEpoch === b.deliveryEpoch;
      /** 当前轮合法交付身份：当前 / 已归档代次，或权威预告的新代次；更早的旧话题答案允许留在旧身份。 */
      const identityBelongs = (scope: FormalDeliveryScope): boolean => {
        if (!scope.answerId || !scope.topicId || !turnId) return false;
        if (currentScope) {
          if (sameScope(scope, currentScope)) return true;
           if (
            pending &&
            scope.deliveryEpoch > currentScope.deliveryEpoch &&
            scope.answerId !== currentScope.answerId &&
            scope.topicId !== currentScope.topicId &&
            pending.topicId !== null &&
            pending.topicId === scope.topicId &&
            (!pending.answerId || pending.answerId === scope.answerId) &&
            (!pending.deliveryEpoch || pending.deliveryEpoch === scope.deliveryEpoch)
          ) {
            this._adoptFormalDeliveryScope(scope);
            this._formalDeliveryPending = null;
            return true;
          }
          // 权威 TURN_END 新代次可提升当前范围；旧话题的段只能原地校准已经存在的段
          //（targetBelongs 精确检查），绝不把缺失旧段补造进当前话题。
          if (
            scope.deliveryEpoch > currentScope.deliveryEpoch &&
            scope.answerId !== currentScope.answerId &&
            scope.topicId !== currentScope.topicId &&
            (!pending || pending.topicId === null || pending.topicId === scope.topicId)
          ) {
            this._adoptFormalDeliveryScope(scope);
            this._formalDeliveryPending = null;
            return true;
          }
          return false;
        }
        if (pending) {
          return (
            pending.topicId !== null &&
            pending.topicId === scope.topicId &&
            (!pending.answerId || pending.answerId === scope.answerId) &&
            (!pending.deliveryEpoch || pending.deliveryEpoch === scope.deliveryEpoch)
          );
        }
        return (
          scope.deliveryEpoch > 0 &&
          (!this._formalDeliveryTurnId || this._formalDeliveryTurnId === turnId) &&
          (!this.currentTopicId || scope.topicId === this.currentTopicId)
        );
      };
      interface CalibrationEntry {
        answerIndex: number;
        segmentIndex: number;
        segmentId: string;
        identity: AssistantStreamIdentity;
        scope: FormalDeliveryScope | null;
        segment: Record<string, unknown>;
        restorable: boolean;
        tools: string[];
        target: StreamMessage | null;
      }
      const entries: CalibrationEntry[] = [];
      for (let answerIndex = 0; answerIndex < validAnswers.length; answerIndex += 1) {
        const answer = validAnswers[answerIndex];
        const segments = Array.isArray(answer.segments) ? answer.segments : [];
        const answerId = nullableText(answer.answer_id);
        const answerTopic = nullableText(answer.topic_id);
        const answerEpoch = nullableInt(answer.delivery_epoch);
        for (let segmentIndex = 0; segmentIndex < segments.length; segmentIndex += 1) {
          const rawSegment = segments[segmentIndex];
          if (!rawSegment || typeof rawSegment !== "object" || Array.isArray(rawSegment)) continue;
          const segment = rawSegment as Record<string, unknown>;
          const segmentId = nullableText(segment.segment_id ?? segment.delta_id);
          if (!segmentId) continue;
          // 段自己的 identity 若显式存在必须与所属逻辑回答一致；缺失才继承回答层。
          const explicitAnswer = nullableText(segment.answer_id);
          const explicitTopic = nullableText(segment.topic_id);
          const explicitEpoch = nullableInt(segment.delivery_epoch);
          if (explicitAnswer !== null && answerId !== null && explicitAnswer !== answerId) continue;
          if (explicitTopic !== null && answerTopic !== null && explicitTopic !== answerTopic) continue;
          if (explicitEpoch !== null && answerEpoch !== null && explicitEpoch !== answerEpoch) continue;
          const identity: AssistantStreamIdentity = {
            answerId: answerId ?? explicitAnswer,
            topicId: answerTopic ?? explicitTopic,
            deliveryEpoch: answerEpoch ?? explicitEpoch,
            segmentId,
          };
          let target = this._formalSegmentByIdentity(turnId, identity);
          if (!target) {
            // 旧路径实时消息可能没有 turnId / 身份字段：只有同轮唯一且仍为正式的候选才接受。
            const untagged = this.messages.filter(
              (m) =>
                m.role === "assistant" &&
                m.interim !== true &&
                !m.turnId &&
                String(m.assistantDeltaId ?? m.segmentId ?? "") === segmentId,
            );
            if (untagged.length === 1) target = untagged[0];
          }
          if (!target) {
            // 旧协议本地消息没有身份字段：只在同轮唯一、且仍是正式的候选中接受。
            const legacy = this.messages.filter(
              (m) =>
                m.role === "assistant" &&
                m.interim !== true &&
                String(m.turnId ?? "") === turnId &&
                String(m.assistantDeltaId ?? m.segmentId ?? "") === segmentId &&
                nullableText(m.answerId) === null &&
                nullableText(m.topicId) === null &&
                nullableInt(m.deliveryEpoch) === null,
            );
            if (legacy.length === 1) target = legacy[0];
          }
          // 同 delta 的中间话不是正式段：不校准成正式，也不在它旁边再造一条同名段。
          const interimClash = this.messages.some(
            (m) =>
              m.role === "assistant" &&
              m.interim === true &&
              String(m.turnId ?? "") === turnId &&
              String(m.assistantDeltaId ?? m.segmentId ?? "") === segmentId,
          );
          const scope =
            identity.answerId && identity.topicId && identity.deliveryEpoch !== null
              ? this._scopeOfIdentity(identity, turnId)
              : null;
          const targetPolymorphic = target ?? null;
          const targetScope = targetPolymorphic
            ? this._scopeOfIdentity(
                {
                  answerId: nullableText(targetPolymorphic.answerId),
                  topicId: nullableText(targetPolymorphic.topicId),
                  deliveryEpoch: nullableInt(targetPolymorphic.deliveryEpoch),
                  segmentId: nullableText(targetPolymorphic.segmentId) ?? nullableText(targetPolymorphic.assistantDeltaId),
                },
                turnId,
              )
            : null;
          // 旧协议的目标没有身份字段：仍按轮 + segment 唯一命中校准，但绝不据此恢复新身份。
          const legacyTarget = Boolean(targetPolymorphic && !targetScope && scope === null);
          const targetBelongs =
            !targetPolymorphic
              ? false
              : legacyTarget || Boolean(targetScope && scope && sameScope(targetScope, scope));
          const legal = Boolean(scope && identityBelongs(scope));
          if (!legal && !targetBelongs) continue;
          if (interimClash && !targetBelongs) continue;
          entries.push({
            answerIndex,
            segmentIndex,
            segmentId,
            identity,
            scope,
            segment,
            restorable: !target && !interimClash && Boolean(scope),
            tools: Array.isArray(segment.tool_call_ids)
              ? segment.tool_call_ids.filter((id): id is string => typeof id === "string" && Boolean(id))
              : [],
            target,
          });
        }
      }
      if (!entries.length) return;
      // entries 按 answers / segments 的交付顺序排列，只包含合法身份的可校准 / 可恢复段。
      const lastValid = entries[entries.length - 1];
      const ordinalOf = new Map<string, number>();
      const messageOrdinal = (key: string): number => ordinalOf.get(key) ?? Number.POSITIVE_INFINITY;
      for (const e of entries) {
        if (e.target) ordinalOf.set(e.target.id, e.answerIndex * 100000 + e.segmentIndex);
      }
      const segmentStatusOf = (e: CalibrationEntry): string | null => {
        const answer = validAnswers[e.answerIndex];
        const segmentStatus = nullableText(e.segment.status);
        const answerStatus = nullableText(answer?.status);
        const deliveryStatus = nullableText(opts.status);
        return segmentStatus ?? answerStatus ?? deliveryStatus ?? null;
      };
      const calibrate = (target: StreamMessage, e: CalibrationEntry): void => {
        if (typeof e.segment.content === "string") target.content = e.segment.content;
        target.interim = false;
        target.segmentStatus = segmentStatusOf(e);
        target.protocolVersion = 2;
        target.segmentId = e.segmentId;
        if (e.identity.answerId !== null) target.answerId = e.identity.answerId;
        if (e.identity.topicId !== null) target.topicId = e.identity.topicId;
        if (e.identity.deliveryEpoch !== null) target.deliveryEpoch = e.identity.deliveryEpoch;
        delete target.streaming;
        if (target.assistantStreamGap === true) delete target.assistantStreamGap;
        if (!target.turnId && turnId) target.turnId = turnId;
      };
      for (const e of entries) {
        if (e.target) {
          calibrate(e.target, e);
          continue;
        }
        if (!e.restorable || !e.scope || !e.identity.answerId || !e.identity.topicId || e.identity.deliveryEpoch === null) continue;
        const ordinal = e.answerIndex * 100000 + e.segmentIndex;
        // 逻辑插入点：晚于自己的第一个已知正式段之前；没有后继就接在已有正式段之后。
        // 用户消息与其它工具记录不参与 ordinal 排序，保持原相对顺序。
        let before = this.messages.length;
        for (let i = 0; i < this.messages.length; i += 1) {
          const m = this.messages[i];
          if (!m || !ordinalOf.has(m.id)) continue;
          const existingOrdinal = messageOrdinal(m.id);
          if (existingOrdinal > ordinal) {
            before = Math.min(before, i);
            break;
          }
        }
        // 本段自己执行过的工具卡属于它之后（tool_call_ids 是系统事实，不靠相邻猜）。
        if (e.tools.length) {
          const ownToolAt = this.messages.findIndex(
            (m) => m && m.role === "tool" && String(m.turnId ?? "") === turnId && Boolean(m.callId) && e.tools.includes(String(m.callId)),
          );
          if (ownToolAt >= 0) before = Math.min(before, ownToolAt);
        }
        // 不把本轮的段插到本轮用户消息之前（用户消息永远保序）；下一条排队用户
        // 消息在数组末尾时也不得把恢复段错误地压到已有正式段前面：只按逻辑后继 /
        // 自己的工具卡定位，用户消息本身的位置永不改动。
        let firstTurnUser = -1;
        for (let i = 0; i < this.messages.length; i += 1) {
          const m = this.messages[i];
          if (m && m.role === "user" && String(m.turnId ?? "") === turnId) {
            firstTurnUser = i;
            break;
          }
        }
        before = Math.max(firstTurnUser >= 0 ? firstTurnUser + 1 : 0, Math.min(before, this.messages.length));
        const restored = this._insertFormalAssistantLogical(
          {
            role: "assistant",
            content: typeof e.segment.content === "string" ? e.segment.content : "",
            contentType: "text",
            interim: false,
            turnId,
            assistantDeltaId: e.segmentId,
            segmentId: e.segmentId,
            answerId: e.identity.answerId,
            topicId: e.identity.topicId,
            deliveryEpoch: e.identity.deliveryEpoch,
            protocolVersion: 2,
            segmentStatus: segmentStatusOf(e),
           },
          before,
        );
        if (!restored) continue;
        ordinalOf.set(restored.id, ordinal);
        // entries 中后续引用用 target；校准只读段内容，无第二次应用。
        e.target = restored;
      }
      const lastTarget = lastValid.target;
      if (lastTarget) {
        this._attachVerification(lastTarget, verification);
        if (note) lastTarget.content = appendSystemAnnotation(lastTarget.content, note);
      }
    },
    /** 把后端核对结论挂到这一条回答上（形状不对就当没有，不留半截状态） */
    _attachVerification(message: StreamMessage, verification: unknown) {
      const fact = normalizeVerification(verification);
      if (fact) message.verified = fact;
    },
    /**
     * 没有最终回答（失败/取消）时，别把**中间话**留在「已落定的最终回答」位置。
     *
     * 但已经以正式回答身份发布出去的文字**永不移动**（契约 §1.1）：回答调用是
     * `interim:false` 的流式正文，断流时用户已经看到了它 —— 把它标回过程区，
     * 等于把用户看到的回答撤走并换个位置重放。
     */
    markLastAssistantInterim() {
      // Phase 3C（回修）：正式回答段一旦以 interim=false 发布，任何失败 / 取消 / 收尾
      // 都不得把它降回过程区；断档中的正式段也不动它的角色 / 完成态。仍然只看
      // 最近的助手消息（最后一条是正式段 / 工具卡时做正确的事，不回溯修改别的段）。
      const last = this.messages[this.messages.length - 1];
      if (!last || last.role !== "assistant" || last.streaming) return;
      if (last.interim === false) return; // 已发布的正式回答：不动
      if (last.assistantStreamGap === true) return;
      last.interim = true;
    },
    pushTool(
      name: string,
      ok: boolean,
      error: string | null,
      preview: string,
      presentation?: ToolPresentation | null,
    ) {
      this.pushMessage({
        role: "tool",
        content: preview,
        contentType: "tool",
        toolName: name,
        toolOk: ok,
        toolStatus: ok ? "success" : "failed",
        toolError: error,
        presentation,
      });
    },
    // -- 执行叙事（Execution Narrative） --------------------------------

    /**
     * 一条叙事到达（实时事件）。
     *
     * 去重是必须的：断线重连会补发、页面恢复可能重放，同一条叙事只能出现一次。
     * 身份用后端落库的消息 id（`narrative_id`）；另外再做一层「同 turn 同 kind 同 text」
     * 的内容级兜底（历史里不同帧可能带来不同的临时 id）。
     */
    applyNarrative(payload: {
      narrative_id?: string;
      turn_id?: string | null;
      kind?: string;
      text?: string;
      call_ids?: string[];
      created_at?: string | null;
    }) {
      const id = String(payload.narrative_id ?? "");
      const text = String(payload.text ?? "").trim();
      const turnId = payload.turn_id ? String(payload.turn_id) : (this.activeTurnId ?? null);
      // 只有 explanation 的叙事不产生过程说明行（它只服务审批窗口）。
      if (!id || !text) return;
      if (this.messages.some((m) => m.id === id)) return;
      const kind = normalizeNarrativeKind(payload.kind);
      const duplicate = this.messages.some(
        (m) =>
          m.role === "narrative" &&
          m.narrativeKind === kind &&
          m.content === text &&
          (m.turnId ?? null) === turnId,
      );
      if (duplicate) return;
      const callIds = Array.isArray(payload.call_ids) ? payload.call_ids.map(String) : [];
      this.pushMessage({
        id,
        createdAt: payload.created_at ?? new Date().toISOString(),
        role: "narrative",
        content: text,
        contentType: "narrative",
        narrativeKind: kind,
        ...(callIds.length ? { narrativeCallIds: callIds } : {}),
        ...(turnId ? { turnId } : {}),
      });
    },

    // -- 过程阶段（STAGE 事件，契约 §1.3） --------------------------------

    /**
     * 应用一个 STAGE 事件：阶段集合、顺序、阶段内说明、阶段状态。
     *
     * 规则：
     * * 阶段由**系统**生成 —— 前端只消费，绝不根据模型文案自己造阶段；
     * * 没有 stage_id 的事件不产生阶段（旧 NARRATIVE 走 legacy 平铺渲染，不伪造阶段）；
     * * 同一 stage_id 原地推进；`done` 是终态（后续 update 不会把它改回 running）；
     * * 说明按 narrative_id 去重（断线重连会重放同一事件）。
     */
    upsertStage(payload: {
      stage_id?: string;
      turn_id?: string | null;
      index?: number | null;
      status?: string;
      name?: string;
      text?: string;
      kind?: string;
      op?: string;
      narrative_id?: string | null;
      call_ids?: string[];
      created_at?: string | null;
    }) {
      const stageId = String(payload.stage_id ?? "").trim();
      if (!stageId) return;
      const turnId = payload.turn_id ? String(payload.turn_id) : (this.activeTurnId ?? "");
      const list = [...(this.stagesByTurn[turnId] ?? [])];
      let stage = list.find((s) => s.stageId === stageId);
      if (!stage) {
        stage = {
          stageId,
          index:
            typeof payload.index === "number" && Number.isFinite(payload.index) && payload.index > 0
              ? Math.trunc(payload.index)
              : list.length + 1,
          name: "",
          status: "running",
          notes: [],
          callIds: [],
        };
        list.push(stage);
      }
      // 顺序以事件为准（占位阶段是先建的，index 要按 STAGE 补齐）
      if (
        typeof payload.index === "number" &&
        Number.isFinite(payload.index) &&
        payload.index > 0
      ) {
        stage.index = Math.trunc(payload.index);
      }
      const name = String(payload.name ?? "").trim();
      if (name) stage.name = name;
      // 状态单调：done 之后不再回到 running（阶段文案不能重开一整轮）
      if (payload.status === "done") stage.status = "done";
      else if (payload.status === "running" && stage.status !== "done") stage.status = "running";

      const text = String(payload.text ?? "").trim();
      if (text) {
        const noteId = String(payload.narrative_id ?? "");
        const duplicate = stage.notes.some((n) =>
          noteId ? n.narrativeId === noteId : n.text === text,
        );
        if (!duplicate) {
          stage.notes.push({
            narrativeId: noteId,
            text,
            kind: normalizeNarrativeKind(payload.kind),
            at: String(payload.created_at ?? new Date().toISOString()),
          });
        }
      }
      const callIds = Array.isArray(payload.call_ids) ? payload.call_ids.map(String) : [];
      for (const callId of callIds) {
        if (callId && !stage.callIds.includes(callId)) stage.callIds.push(callId);
      }
      list.sort((a, b) => a.index - b.index || (a.stageId < b.stageId ? -1 : 1));
      this.stagesByTurn = trimTurnMap({ ...this.stagesByTurn, [turnId]: list });
    },

    /** 当前阶段 id（没有阶段时 null）：中间话归属用它。 */
    _currentStageIdFor(turnId?: string | null): string | null {
      const id = turnId ? String(turnId) : (this.activeTurnId ?? "");
      return currentStageOf(this.stagesByTurn[id] ?? [])?.stageId ?? null;
    },

    /** 工具归属（契约 §1.1：只看 stage_id，不靠消息相邻位置）。 */
    attachCallToStage(turnId: string | null | undefined, stageId: string | null | undefined, callId: string) {
      if (!stageId || !callId) return;
      const id = turnId ? String(turnId) : (this.activeTurnId ?? "");
      const list = this.stagesByTurn[id];
      const stage = list?.find((s) => s.stageId === stageId);
      if (stage && !stage.callIds.includes(callId)) stage.callIds.push(callId);
      /**
       * 批内工具归属：ASSISTANT 的 call_ids 是**系统事实**（这一批调用了哪些工具），
       * 用它把还没归属的工具卡补到该阶段 —— 这不是「靠消息相邻位置猜」，
       * TOOL_START 自己带了 stage_id 时不会被改动。
       */
      const tool = this.messages.find((m) => m.role === "tool" && m.callId === callId && !m.stageId);
      if (tool) tool.stageId = stageId;
    },

    /**
     * 一轮结束：把还挂着的阶段收口。
     *
     * 阶段状态不代表整轮（阶段文案不能结束整轮），但整轮已经结束了，
     * 就不该再有阶段显示「运行中」——那是过期的界面状态。
     */
    endRunningStages(turnId?: string | null) {
      const id = turnId ? String(turnId) : (this.activeTurnId ?? "");
      const list = this.stagesByTurn[id];
      if (!list?.some((s) => s.status === "running")) return;
      this.stagesByTurn = {
        ...this.stagesByTurn,
        [id]: list.map((s) => (s.status === "running" ? { ...s, status: "done" as const } : s)),
      };
    },

    /**
     * TURN_END 的权威事实（契约 §3 / §1.2）：耗时与结束原因只在这里落地，
     * 缺失就是 null（不是 0），**旧记录不伪造原因**。
     */
    recordTurnFacts(turnId: string, d: Record<string, unknown>) {
      if (!turnId) return;
      const num = (value: unknown): number | null =>
        typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
      const text = (value: unknown): string | null => {
        const s = typeof value === "string" ? value.trim() : "";
        return s ? s : null;
      };
      const factsStatus = String(d.status ?? "completed");
      const factsReasonCode = text(d.reason_code);
      const nextFacts: TurnFacts = {
          turnId,
          status: factsStatus,
          durationMs: num(d.duration_ms),
          queueMs: num(d.queue_ms),
          startedAt: typeof d.started_at === "string" ? d.started_at : null,
          endedAt: typeof d.ended_at === "string" ? d.ended_at : null,
          // 结束原因：只写后端真实给过的字段；旧记录没有 → null，界面不编造
          reason: text(d.reason),
          reasonCode: factsReasonCode,
          stoppedBy: d.stopped_by === "user" || d.stopped_by === "system" ? d.stopped_by : null,
          // 只列后端说「当前确实可用」的操作（未知 / 重复 / 非字符串丢弃），
          // 再按终态做防御性归一（K3.4：cancelled + resend -> retry）
          actions: normalizeTurnActionsForStatus(
            factsStatus,
            factsReasonCode,
            normalizeTurnActions(d.actions),
          ),
        errorText: text(d.error ?? d.message),
      };
      this.turnFacts = trimTurnMap({ ...this.turnFacts, [turnId]: nextFacts });
      // 本机留痕：刷新之后失败轮的「重试」入口不能消失（后端历史给了就以它为准）
      persistTurnFactsCache(this.turnFacts);
    },
    /**
     * 历史分页 / RESYNC 快照里的每轮结束事实（契约 §1.2）。
     *
     * 形状不对的整条跳过：宁可没有原因，也不伪造一个原因。
     */
    applyTurnFactsSnapshot(rows: unknown) {
      if (!Array.isArray(rows)) return;
      for (const row of rows) {
        if (!row || typeof row !== "object") continue;
        const r = row as Record<string, unknown>;
        const turnId = typeof r.turn_id === "string" ? r.turn_id.trim() : "";
        if (!turnId) continue;
        this.recordTurnFacts(turnId, r);
      }
    },

    /**
     * RESYNC 恢复：把服务器已经落库的叙事补进消息流。
     *
     * 按 `narrative_id` 去重，并按 `created_at` 插到时间正确的位置 ——
     * 叙事必须排在它说明的那次工具调用之前，不能挂在末尾。
     */
    mergeNarratives(
      list:
        | {
            narrative_id?: string;
            turn_id?: string | null;
            kind?: string;
            text?: string;
            calls?: { call_id?: string; tool?: string; title?: string; status?: string; error?: string | null; duration_ms?: number | null }[];
            created_at?: string | null;
          }[]
        | undefined,
    ) {
      for (const item of list ?? []) {
        const id = String(item?.narrative_id ?? "");
        const text = String(item?.text ?? "").trim();
        if (!id || !text) continue;
        if (this.messages.some((m) => m.id === id)) continue;
        const kind = normalizeNarrativeKind(item.kind);
        const calls = narrativeCallRecords(item.calls);
        const at = Date.parse(String(item.created_at ?? ""));
        const message: StreamMessage = {
          id,
          role: "narrative",
          content: text,
          contentType: "narrative",
          createdAt: String(item.created_at ?? new Date().toISOString()),
          narrativeKind: kind,
          ...(calls.length ? { narrativeCalls: calls } : {}),
          ...(item.turn_id ? { turnId: String(item.turn_id) } : {}),
          fresh: false,
        };
        const index = Number.isFinite(at)
          ? this.messages.findIndex((m) => {
              const other = Date.parse(m.createdAt);
              return Number.isFinite(other) && other > at;
            })
          : -1;
        if (index < 0) this.messages.push(message);
        else this.messages.splice(index, 0, message);
      }
    },

    /**
     * 工具开始执行（TOOL_START）。
     *
     * 第三阶段的缺陷：前端完全没消费 TOOL_START，用户要等工具跑完才看到一张卡。
     * 现在开始执行就出现「运行中」的卡片，并在 TOOL_END 时**原地**变成结果。
     */
    startTool(
      callId: string,
      toolName: string,
      presentation?: ToolPresentation | null,
      turnId?: string | null,
      arguments_?: Record<string, unknown> | null,
      stageId?: string | null,
    ) {
      const key = callId || toolName;
      // 工具创建流程：折叠进创建卡（进度由 TOOL_CREATE_STATUS 提供）
      if (TOOL_CREATION_TOOLS.has(toolName)) {
        const workspace = String((arguments_ ?? {}).workspace ?? "").trim();
        if (key && workspace) this._creationGroupByCall = { ...this._creationGroupByCall, [key]: workspace };
        if (key) this._suppressedToolCalls = [...this._suppressedToolCalls, key];
        return;
      }
      const existing = key ? this.messages.find((m) => m.role === "tool" && m.callId === key) : undefined;
      if (existing) {
        existing.toolRunning = true;
        existing.toolStatus = "running";
        existing.toolOk = undefined;
        existing.toolError = null;
        existing.presentation = presentation ?? existing.presentation;
        if (stageId) existing.stageId = stageId;
        this.attachCallToStage(turnId ?? this.activeTurnId, stageId ?? existing.stageId, key);
        return;
      }
      this.pushMessage({
        role: "tool",
        content: "",
        contentType: "tool",
        toolName,
        presentation: presentation ?? null,
        toolRunning: true,
        toolStatus: "running",
        ...(key ? { callId: key } : {}),
        ...(turnId ? { turnId } : {}),
        ...(stageId ? { stageId } : {}),
      });
      this.attachCallToStage(turnId ?? this.activeTurnId, stageId, key);
    },
    /**
     * 工具结束（TOOL_END）：按 `call_id` 更新**同一张**卡。
     * 找不到对应卡（重连重放 / 丢帧）时补一张 —— 结果不能丢。
     */
    finishTool(
      callId: string,
      toolName: string,
      ok: boolean,
      error: string | null,
      preview: string,
      presentation?: ToolPresentation | null,
      durationMs?: number,
      status?: ToolStatus | null,
      recordId?: string | null,
      stageId?: string | null,
      /**
       * TOOL_END 的结构化事实（用户要求 §四.7：界面只认程序字段，不猜错误文本）。
       * 旧事件没有这个参数 → 不写任何值，历史记录保持原样。
       */
      structured?: {
        code?: string | null;
        category?: string | null;
        categoryLabel?: string | null;
        recoverable?: boolean | null;
        resultStatus?: string | null;
        /** 知识提交的稳定身份（同一条知识重试配对用；缺省不归并）。 */
        knowledgeKey?: string | null;
        /** 真实读取失败时的用户安全事实（file_read）；旧事件没有。 */
        fileRead?: ToolFileReadFact | null;
      } | null,
    ) {
      const key = callId || toolName;
      /** 把结构化事实写到工具卡上（重复事件按最新事实覆盖；缺字段不覆盖旧值）。 */
      const applyStructured = (message: StreamMessage) => {
        if (!structured) return;
        if (structured.code) message.toolCode = structured.code;
        if (structured.category) message.toolCategory = structured.category;
        if (structured.categoryLabel) message.toolCategoryLabel = structured.categoryLabel;
        if (typeof structured.recoverable === "boolean") {
          message.toolRecoverable = structured.recoverable;
        }
        if (structured.resultStatus) message.toolResultStatus = structured.resultStatus;
        if (structured.knowledgeKey) message.toolKnowledgeKey = structured.knowledgeKey;
        if (structured.fileRead) message.toolFileRead = structured.fileRead;
      };
      // 折叠掉的创建流程调用：失败要写回创建卡，不能让用户看不到原因
      if (TOOL_CREATION_TOOLS.has(toolName) || this._suppressedToolCalls.includes(key)) {
        const groupId = this._creationGroupByCall[key];
        if (!ok && groupId) {
          this.upsertToolCreation(groupId, {
            phase: "failed",
            label: "创建失败",
            detail: (error ?? "").trim() || "这一步没有完成",
            ok: false,
          });
        }
        return;
      }
      const existing = key ? this.messages.find((m) => m.role === "tool" && m.callId === key) : undefined;
      const target =
        existing ?? this.messages.find((m) => m.role === "tool" && !m.callId && m.toolName === toolName && m.toolRunning);
      // 后端事件里的 status 是权威语义；老格式（没有 status）才用 ok 兜底 ——
      // 但「取消」不能靠 ok 反推，所以缺 status 时只区分成功 / 失败。
      const terminal: ToolStatus = status ?? (ok ? "success" : "failed");
      if (target) {
        target.toolRunning = false;
        target.toolStatus = terminal;
        target.toolOk = terminal === "success";
        target.toolError = error;
        if (preview) target.content = preview;
        target.presentation = presentation ?? target.presentation;
        if (key && !target.callId) target.callId = key;
        if (typeof durationMs === "number" && Number.isFinite(durationMs) && durationMs >= 0) {
          target.toolDurationMs = durationMs;
        }
        // 工具调用历史的记录 id：卡片展开时靠它取参数与输出全文
        if (recordId) target.toolRecordId = recordId;
        if (stageId) target.stageId = stageId;
        applyStructured(target);
        this.attachCallToStage(null, stageId ?? target.stageId, key);
        return;
      }
      this.pushMessage({
        role: "tool",
        content: preview,
        contentType: "tool",
        toolName,
        toolOk: terminal === "success",
        toolStatus: terminal,
        toolError: error,
        presentation: presentation ?? null,
        toolRunning: false,
        ...(key ? { callId: key } : {}),
        ...(typeof durationMs === "number" ? { toolDurationMs: durationMs } : {}),
        ...(recordId ? { toolRecordId: recordId } : {}),
        ...(stageId ? { stageId } : {}),
        ...(structured?.code ? { toolCode: structured.code } : {}),
        ...(structured?.category ? { toolCategory: structured.category } : {}),
        ...(structured?.categoryLabel ? { toolCategoryLabel: structured.categoryLabel } : {}),
        ...(typeof structured?.recoverable === "boolean"
          ? { toolRecoverable: structured.recoverable }
          : {}),
        ...(structured?.resultStatus ? { toolResultStatus: structured.resultStatus } : {}),
        ...(structured?.knowledgeKey ? { toolKnowledgeKey: structured.knowledgeKey } : {}),
        ...(structured?.fileRead ? { toolFileRead: structured.fileRead } : {}),
      });
      this.attachCallToStage(null, stageId, key);
    },
    /**
     * 独立任务状态（SUBAGENT_STATUS）：同一 `task_id` 只有一张卡。
     * 用户看到的是「独立任务」，不是普通工具，也不是内部智能体进程。
     */
    upsertSubagent(
      taskId: string,
      data: {
        status: "queued" | "running" | "done" | "failed";
        toolName?: string;
        goal?: string;
        ok?: boolean | null;
        preview?: string;
        error?: string | null;
      },
    ) {
      const existing = this.messages.find((m) => m.role === "subagent" && m.taskId === taskId);
      if (existing) {
        existing.taskStatus = data.status;
        if (data.goal) existing.taskGoal = data.goal;
        if (data.toolName) existing.toolName = data.toolName;
        if (typeof data.preview === "string" && data.preview) existing.content = data.preview;
        if (data.status === "done" || data.status === "failed") {
          existing.toolOk = data.status === "done";
          existing.toolError = data.error ?? null;
        }
        return;
      }
      this.pushMessage({
        role: "subagent",
        content: data.preview ?? "",
        contentType: "text",
        toolName: data.toolName ?? "独立任务",
        taskId,
        taskStatus: data.status,
        ...(data.goal ? { taskGoal: data.goal } : {}),
        ...(data.status === "done" || data.status === "failed"
          ? { toolOk: data.status === "done", toolError: data.error ?? null }
          : {}),
      });
    },
    /**
     * 工具创建进度（TOOL_CREATE_STATUS）：同一 `group_id`（开发工作区）一张卡，
     * 逐步变化，而不是「创建工具卡 → 测试卡 → 审批卡 → 成功卡」一串卡。
     */
    upsertToolCreation(
      groupId: string,
      data: {
        phase: string;
        label?: string;
        detail?: string;
        ok?: boolean | null;
        toolName?: string;
        turnId?: string | null;
      },
    ) {
      const existing = this.messages.find(
        (m) => m.role === "tool_creation" && m.groupId === groupId,
      );
      if (existing) {
        existing.createPhase = data.phase;
        if (data.label) existing.content = data.label;
        existing.presentation = {
          ...(existing.presentation ?? {}),
          ...(data.label ? { title: data.label } : {}),
          ...(data.detail ? { summary: data.detail } : {}),
        };
        if (typeof data.ok === "boolean") {
          existing.toolOk = data.ok;
          existing.toolError = data.ok ? null : (data.detail ?? "创建没有完成");
        }
        if (data.toolName) existing.createdToolName = data.toolName;
        return;
      }
      this.pushMessage({
        role: "tool_creation",
        content: data.label ?? "正在准备",
        contentType: "text",
        groupId,
        createPhase: data.phase,
        createdToolName: data.toolName,
        toolOk: data.ok ?? undefined,
        toolError: data.ok === false ? (data.detail ?? "创建没有完成") : null,
        presentation: {
          ...(data.label ? { title: data.label } : {}),
          ...(data.detail ? { summary: data.detail } : {}),
        },
        ...(data.turnId ? { turnId: data.turnId } : {}),
      });
    },
    // -- 高影响知识候选 -------------------------------------------------
    /** 收到候选：先缓冲（回答还没完成时不能弹出来打断） */
    queueKnowledgeCandidate(candidate: KnowledgeCandidate) {
      if (!candidate.knowledgeId) return;
      const known = (list: KnowledgeCandidate[]) =>
        list.some((c) => c.knowledgeId === candidate.knowledgeId);
      if (known(this._queuedCandidates) || known(this.knowledgeCandidates)) return;
      this._queuedCandidates.push(candidate);
    },
    /** 回答完成（TURN_END）：候选现在才出现在对话里 */
    flushKnowledgeCandidates() {
      if (!this._queuedCandidates.length) return;
      this.knowledgeCandidates = [...this.knowledgeCandidates, ...this._queuedCandidates];
      this._queuedCandidates = [];
    },
    _dropCandidate(knowledgeId: string) {
      this.knowledgeCandidates = this.knowledgeCandidates.filter(
        (c) => c.knowledgeId !== knowledgeId,
      );
      this._queuedCandidates = this._queuedCandidates.filter(
        (c) => c.knowledgeId !== knowledgeId,
      );
    },
    /** 保存：批准这条长期知识（让它真正生效） */
    async saveCandidate(knowledgeId: string) {
      const key = knowledgeId;
      if (this.candidateState[key] === "busy") return;
      this.candidateState = { ...this.candidateState, [key]: "busy" };
      this.candidateError = { ...this.candidateError, [key]: "" };
      try {
        await api.verifyKnowledge(knowledgeId);
        this._dropCandidate(knowledgeId);
      } catch (e) {
        this.candidateState = { ...this.candidateState, [key]: "failed" };
        this.candidateError = {
          ...this.candidateError,
          [key]: `没能保存这条长期信息：${(e as Error).message}（可以重试）`,
        };
      }
    },
    /** 修改：进入很轻的内联编辑，保存后生成新版本并生效 */
    async editCandidate(knowledgeId: string, content: string) {
      const text = content.trim();
      if (!text) return;
      const key = knowledgeId;
      if (this.candidateState[key] === "busy") return;
      this.candidateState = { ...this.candidateState, [key]: "busy" };
      this.candidateError = { ...this.candidateError, [key]: "" };
      try {
        await api.reviseKnowledge(knowledgeId, text);
        this._dropCandidate(knowledgeId);
      } catch (e) {
        this.candidateState = { ...this.candidateState, [key]: "failed" };
        this.candidateError = {
          ...this.candidateError,
          [key]: `修改没有保存：${(e as Error).message}（可以重试）`,
        };
      }
    },
    /** 忽略：用户不要这条长期知识 → 记录状态，之后不再重复问 */
    async ignoreCandidate(knowledgeId: string) {
      const key = knowledgeId;
      if (this.candidateState[key] === "busy") return;
      this.candidateState = { ...this.candidateState, [key]: "busy" };
      this.candidateError = { ...this.candidateError, [key]: "" };
      try {
        await api.ignoreKnowledge(knowledgeId);
        this._dropCandidate(knowledgeId);
      } catch (e) {
        this.candidateState = { ...this.candidateState, [key]: "failed" };
        this.candidateError = {
          ...this.candidateError,
          [key]: `没能记下「忽略」：${(e as Error).message}（可以重试）`,
        };
      }
    },
    turnEnded() {
      this.turnRunning = false;
      this.turnPhase = "idle";
      this.activity = "idle";
      this.cancelling = null;
      // 整轮结束 = 阶段不可能还在跑（阶段状态本身不代表整轮，这里只是收口）
      this.endRunningStages(this.activeTurnId);
    },
    async loadHistory() {
      const seq = ++this._historyRequestSeq;
      const topicAtStart = this.currentTopicId;
      // 这次加载开始时就存在的消息 id：用来识别「加载期间新到的」本地消息
      const idsAtStart = new Set(this.messages.map((m) => m.id));
      // 这次完整加载作废所有在飞的旧分页票据：它们的 finally 不许再动 loading 标记
      this._historyOlderToken += 1;
      this.history = { status: "loading", error: null };
      try {
        const ctx = await api.getSessionContext(HISTORY_PAGE_SIZE);
        // 归属校验（成功路径）：期间换了话题 / 又发起了新的加载 → 这一份是旧答案
        if (!this._historyResultBelongs(seq, topicAtStart)) return;
        /**
         * 每轮结束事实（契约 §1.2）：历史分页同样要带回 reason / actions ——
         * 刷新后失败的那一轮仍然说得出为什么。旧记录没有这个字段 → 什么也不写。
         */
        this.applyTurnFactsSnapshot(ctx.turn_facts);
        this.currentTopicId = ctx.topic_id;
        this.topicName = ctx.topic_name ?? null;
        this.anchorFragment = ctx.anchor_fragment ?? null;
        this.anchorFragmentId = ctx.anchor_fragment?.id ?? null;
        this.anchorHistoric = ctx.anchor_fragment?.historic ?? false;
        // 重新进入（或换了 Topic）：分页状态必须一起重置，
        // 否则会拿上一个话题的游标去翻新话题的历史。
        this.historyHasMore = Boolean(ctx.has_more);
        this.historyCursor = ctx.next_before ?? null;
        this.historyOlderLoading = false;
        const snapshot = this._mergeHistory(ctx.messages, ctx.tool_records ?? []);
        /**
         * 快照是「请求发起那一刻」的历史。加载期间新到的本地消息（乐观消息、
         * 实时助手/工具/叙事条目）比它更新，不能被整段替换掉 ——
         * 用户刚发出去的那句话不能因为一次历史刷新凭空消失。
         * 只保留**加载期间新到的**：加载之前就有的本地消息按老规矩让快照接手，
         * 否则后端已经收录的那条会以两个 id 重复出现。
         */
        const arrivedDuring = this.messages.filter(
          (m) => m.id.startsWith("local_") && !idsAtStart.has(m.id),
        );
        this.messages = arrivedDuring.length
          ? [...snapshot, ...arrivedDuring].sort((a, b) =>
              a.createdAt < b.createdAt ? -1 : a.createdAt > b.createdAt ? 1 : 0,
            )
          : snapshot;
        this.history = { status: "ready", error: null };
      } catch (e) {
        // 归属校验（错误路径）：旧请求的失败不能把**新**话题标成 error
        if (!this._historyResultBelongs(seq, topicAtStart)) return;
        // 读不到 ≠ 没有：保留已经加载过的消息，只把失败状态交给界面显示与重试
        this.history = { status: "error", error: (e as Error).message };
      }
    },
    /**
     * 这份历史结果还属于当前页面吗？
     *
     * 两个条件同时满足才算数：它是最新一次请求的结果，且发起时的话题仍是当前话题。
     * 成功、错误、finally 三处都要过这一关 —— 慢响应回来时页面可能已经换了话题、
     * 或者用户已经重新加载过一轮。
     */
    _historyResultBelongs(seq: number, topicAtStart: string | null): boolean {
      return seq === this._historyRequestSeq && this.currentTopicId === topicAtStart;
    },
    /**
     * 把这一页的消息与工具调用记录合成一条时间线。
     *
     * 工具记录按 `created_at` 插进消息之间，所以历史里的顺序与当时一致：
     * 你的话 → 过程说明行 → 工具卡 → 助手回答。跨页边界时同一条记录可能被
     * 两页各带一次，按记录 id 去重后不丢不重。
     */
    _mergeHistory(
      messages: {
        id: string;
        role: string;
        content: string;
        content_type: string;
        created_at: string;
        turn_id?: string | null;
        raw?: string;
        /** 意图执行记录对象（content_type === "intent_execution" 时服务端附带） */
        intent_execution?: unknown;
        /** R29：卡片引用摘要（服务端 cardRefs / card_refs） */
        cardRefs?: unknown;
        card_refs?: unknown;
      }[],
      records: ToolRecordPreview[],
    ): StreamMessage[] {
      // 先重放阶段（契约 §1.4）：工具归属要按 stage_id 找得到阶段，再建工具卡
      this._replayHistoryStages(messages);
      const items: StreamMessage[] = messages.map((m) => this._historyMessage(m));
      const known = new Set(items.map((i) => i.toolRecordId).filter(Boolean) as string[]);
      for (const record of records) {
        if (known.has(record.id)) continue;
        known.add(record.id);
        items.push(this._historyToolRecord(record));
      }
      // 时间升序；同一时刻保持原有先后（V8 的 sort 是稳定的）
      items.sort((a, b) => (a.createdAt < b.createdAt ? -1 : a.createdAt > b.createdAt ? 1 : 0));
      return items;
    },
    /**
     * 历史重放：按时间顺序读 `raw.stage`，恢复阶段顺序 / 历次说明 / 关联工具（契约 §1.4）。
     *
     * 没有 `raw.stage` 的旧数据**不伪造阶段**（继续走 legacy 平铺）；
     * 没有 turn_id 的行无法归属到某一轮，同样跳过（不把不同轮混进一个阶段）。
     */
    _replayHistoryStages(rows: { id: string; content: string; content_type: string; created_at: string; turn_id?: string | null; raw?: string }[]) {
      const ordered = [...rows].sort((a, b) =>
        a.created_at < b.created_at ? -1 : a.created_at > b.created_at ? 1 : 0,
      );
      for (const row of ordered) {
        if (row.content_type !== "narrative" || !row.raw) continue;
        const turnId = row.turn_id ? String(row.turn_id) : "";
        if (!turnId) continue;
        const meta = parseNarrativeRaw(row.raw);
        const stage = meta.stage;
        if (!stage) continue;
        this.upsertStage({
          stage_id: stage.stageId,
          turn_id: turnId,
          index: stage.index,
          status: stage.status,
          name: stage.name,
          text: row.content,
          kind: meta.kind,
          narrative_id: row.id,
          call_ids: (meta.calls ?? []).map((c) => c.callId).filter(Boolean),
          created_at: row.created_at,
        });
      }
    },

    /** 某个 call_id 属于哪一阶段（历史工具卡按它归属；找不到就归「整轮」）。 */
    _stageIdForCall(turnId: string | null | undefined, callId: string | null | undefined): string | null {
      if (!turnId || !callId) return null;
      const stage = (this.stagesByTurn[String(turnId)] ?? []).find((s) => s.callIds.includes(String(callId)));
      return stage?.stageId ?? null;
    },

    /** 一条工具调用记录 → 消息流里的工具卡（预览态；展开时才取全文） */
    _historyToolRecord(r: ToolRecordPreview): StreamMessage {
      const stageId = this._stageIdForCall(r.turn_id, r.call_id);
      return {
        id: `toolrec_${r.id}`,
        role: "tool",
        content: r.preview,
        contentType: "text",
        createdAt: r.created_at,
        topicName: this.topicName,
        fresh: false,
        ...(r.turn_id ? { turnId: r.turn_id } : {}),
        ...(stageId ? { stageId } : {}),
        toolName: r.tool_name,
        callId: r.call_id,
        toolRecordId: r.id,
        toolRecordLoaded: false,
        toolStatus: (r.status as ToolStatus) ?? "success",
        toolOk: r.status === "success",
        toolError: r.error || null,
        toolDurationMs: r.duration_ms ?? undefined,
        toolTruncated: r.truncated,
        toolOutputMissing: r.output_missing,
        toolMissingReason: r.missing_reason,
        // 结构化事实（刷新后仍要能识别「文件没读到」等失败，不靠错误文本猜）。
        // 旧后端 / 旧记录没有这些字段 → 不写，保持「没有结构化事实」。
        ...(r.code ? { toolCode: r.code } : {}),
        ...(r.category ? { toolCategory: r.category } : {}),
        ...(typeof r.recoverable === "boolean" ? { toolRecoverable: r.recoverable } : {}),
        ...(r.result_status ? { toolResultStatus: r.result_status } : {}),
        presentation: { title: r.title, tool: r.tool_name },
      };
    },
    /**
     * 取一次工具调用的全文（参数 + 输出）。
     *
     * 实时与历史两种卡片共用这一条路径：库里只有预览时展开才调，
     * 写回同一条消息（原位更新，不新起一张卡）。输出被清理 / 没保存时
     * 不清空已有的预览内容 —— 预览也是真实内容。
     */
    async loadToolRecord(messageId: string) {
      const m = this.messages.find((x) => x.id === messageId);
      if (!m || !m.toolRecordId || m.toolRecordLoaded || m.toolRecordLoading) return;
      m.toolRecordLoading = true;
      m.toolRecordError = null;
      try {
        const record = await api.getToolRecord(m.toolRecordId);
        m.toolRecordLoaded = true;
        m.toolArgs = formatToolArguments(record.arguments);
        m.toolTruncated = Boolean(record.truncated);
        m.toolOutputMissing = Boolean(record.output_missing);
        m.toolMissingReason = record.missing_reason || "";
        if (!record.output_missing && record.output) {
          m.content = record.output;
        }
      } catch (e) {
        m.toolRecordError = (e as Error).message || "读取失败";
      } finally {
        m.toolRecordLoading = false;
      }
    },
    /**
     * QIO 0.38（契约：引用实时更新 / 媒体读取回执）：把一条 MESSAGE_FACTS_CHANGED
     * 合并到它所属的消息上。
     *
     * 定位顺序（乐观消息的**本地 id 与库 id 不同**，所以不能只认 id）：
     * 1. 本地已有 `id === message_id` 的消息；
     * 2. 该轮的用户消息（`turnId === turn_id && role === "user"`）—— 卡片引用与
     *    媒体读取事实都挂在「用户实际交付的那条消息」上；
     * 3. 都找不到（历史还没载入 / 事件先到）：按 messageId + turnId 暂存，
     *    `_historyMessage` 建条目时合并。绝不新建一条假消息、也绝不丢弃事实。
     *
     * 幂等：按 refId / 附件 id 覆盖合并；同一条事件重放多少次结果都一样。
     * 返回是否真的落到了一条已载入的消息上（false = 暂存）。
     */
    applyMessageFacts(payload: MessageFactsPayload | null | undefined): boolean {
      if (!payload || typeof payload !== "object") return false;
      const messageId = String(payload.message_id ?? payload.messageId ?? "").trim();
      const turnId = String(payload.turn_id ?? payload.turnId ?? "").trim();
      const cardRefs = historyCardRefs(payload.card_refs ?? payload.cardRefs);
      const mediaFacts = historyMediaFacts(payload.media_facts ?? payload.mediaFacts);
      if ((!cardRefs.length && !mediaFacts.length) || (!messageId && !turnId)) return false;
      const merge = (message: StreamMessage) => {
        if (cardRefs.length) {
          message.cardRefs = this._applyCardRefFacts(
            mergeCardRefList(message.cardRefs, cardRefs),
          );
        }
        if (mediaFacts.length) {
          message.mediaFacts = mergeMediaFactList(message.mediaFacts, mediaFacts);
        }
      };
      let target = messageId ? this.messages.find((m) => m.id === messageId) : undefined;
      if (!target && turnId) {
        target = this.messages.find((m) => m.turnId === turnId && m.role === "user");
      }
      if (target) {
        merge(target);
        return true;
      }
      this._rememberPendingMessageFacts({ messageId, turnId, cardRefs, mediaFacts });
      return false;
    },

    /** QIO 0.38：暂存还没载入的消息事实（有界；同一消息的多次事件合并成一条）。 */
    _rememberPendingMessageFacts(entry: PendingMessageFacts) {
      if (!entry.messageId && !entry.turnId) return;
      const list = Array.isArray(this.pendingMessageFacts)
        ? this.pendingMessageFacts.slice()
        : [];
      const existing = list.find((item) =>
        entry.messageId ? item.messageId === entry.messageId : item.turnId === entry.turnId,
      );
      if (existing) {
        existing.cardRefs = mergeCardRefList(existing.cardRefs, entry.cardRefs);
        existing.mediaFacts = mergeMediaFactList(existing.mediaFacts, entry.mediaFacts);
        if (entry.messageId) existing.messageId = entry.messageId;
        if (entry.turnId) existing.turnId = entry.turnId;
        this.pendingMessageFacts = list;
        return;
      }
      list.push(entry);
      while (list.length > MAX_PENDING_MESSAGE_FACTS) list.shift();
      this.pendingMessageFacts = list;
    },

    /**
     * QIO 0.38：取走属于这条历史消息的暂存事实（命中即移除；有界表，不常驻）。
     *
     * 只按 messageId 精确命中；只有当历史消息是**该轮的用户消息**时，才按 turnId
     * 命中 —— 否则同一轮的工具卡 / 助手消息会把用户消息的事实抢走。
     */
    _takePendingMessageFacts(
      messageId: string,
      turnId: string,
      role: string,
    ): PendingMessageFacts | null {
      const list = Array.isArray(this.pendingMessageFacts)
        ? this.pendingMessageFacts
        : [];
      if (!list.length) return null;
      const id = String(messageId || "");
      const tid = String(turnId || "");
      const hit = list.find((item) => {
        if (id && item.messageId && item.messageId === id) return true;
        return role === "user" && Boolean(tid) && item.turnId === tid && !item.messageId;
      });
      if (!hit) return null;
      this.pendingMessageFacts = list.filter((item) => item !== hit);
      return hit;
    },

    /**
     * R29：把本机已成功的移除 / 改绑事实套到历史读取结果上（返回新数组，不改入参）。
     *
     * 这是「迟到读取不回填」的落地闸门：loadHistory / loadOlderHistory 无论谁先返回，
     * 建消息条目时都要过这里 —— 已移除的 refId 丢弃，改绑过的用新摘要替换。
     */
    _applyCardRefFacts(refs: MessageCardRef[]): MessageCardRef[] {
      return applyCardRefFacts(refs, {
        removedCardRefIds: this.removedCardRefIds,
        rebasedCardRefs: this.rebasedCardRefs,
      });
    },

    /**
     * R29：一条引用被服务端 detach 成功后，按**准确的 refId** 从当前已加载消息里移除。
     *
     * 只去掉这一条，同一条消息的其它引用原样保留；同时记下已移除的 refId，
     * 正在渲染 / 迟到返回的历史分页落地时按 refId 丢弃（不把旧标签回填）。
     * 返回是否真的改过已加载消息（面板仍应关闭并做焦点兜底）。
     */
    dropCardReference(refId: string): boolean {
      const id = String(refId || "").trim();
      if (!id) return false;
      const facts = withRemovedCardRef(
        { removedCardRefIds: this.removedCardRefIds, rebasedCardRefs: this.rebasedCardRefs },
        id,
      );
      this.removedCardRefIds = facts.removedCardRefIds;
      this.rebasedCardRefs = facts.rebasedCardRefs;
      let touched = false;
      for (const message of this.messages) {
        const refs = message.cardRefs;
        if (!Array.isArray(refs) || !refs.some((ref) => ref.refId === id)) continue;
        message.cardRefs = refs.filter((ref) => ref.refId !== id);
        touched = true;
      }
      return touched;
    },

    /**
     * R29：一条引用改绑成功后，用**服务端回执**就地替换已加载消息里的标签。
     *
     * 只替换同一 refId 的摘要（版本 / 标题 / 可用性）；其它引用不动。
     * 同时记下替换结果，迟到的历史分页按 refId 用新摘要覆盖旧版本，而不是退回旧版。
     */
    rebaseCardReference(refId: string, reference: MessageCardRef): boolean {
      const id = String(refId || reference?.refId || "").trim();
      if (!id || !reference) return false;
      const stored = withRebasedCardRef(
        { removedCardRefIds: this.removedCardRefIds, rebasedCardRefs: this.rebasedCardRefs },
        id,
        reference,
      );
      // 已移除的 id 是终态：不接受改绑（与回归前的返回值一致）
      if (!stored.reference) return false;
      this.rebasedCardRefs = stored.facts.rebasedCardRefs;
      const normalized: MessageCardRef = stored.reference;
      let touched = false;
      for (const message of this.messages) {
        const refs = message.cardRefs;
        if (!Array.isArray(refs) || !refs.some((ref) => ref.refId === id)) continue;
        message.cardRefs = refs.map((ref) =>
          ref.refId === id ? { ...normalized } : ref,
        );
        touched = true;
      }
      return touched;
    },

    /** 历史消息 → 消息流条目（历史不走入场动画，也不带 queued 之类的临时标记） */
    _historyMessage(m: {
      id: string;
      role: string;
      content: string;
      content_type: string;
      created_at: string;
      turn_id?: string | null;
      raw?: string;
      /** 附件（契约 §1.6）：历史消息同样要能打开副本 / 重新定位 */
      attachments?: unknown;
      /** 意图执行记录对象（content_type === "intent_execution" 时服务端附带） */
      intent_execution?: unknown;
      /** R29：卡片引用摘要（服务端 cardRefs / card_refs） */
      cardRefs?: unknown;
      card_refs?: unknown;
      /** QIO 0.38：媒体读取事实（服务端 media_facts / mediaFacts），与事件同一形状 */
      media_facts?: unknown;
      mediaFacts?: unknown;
    }): StreamMessage {
      const attachments = historyAttachmentRefs(m.attachments);
      // QIO 0.38：事件先到、历史后到时，把暂存事实并进这条消息（命中即取走）。
      const pendingFacts = this._takePendingMessageFacts(
        m.id,
        String(m.turn_id ?? ""),
        m.role,
      );
      // R29：本地已移除 / 已改绑的引用事实优先于这份历史快照（迟到读取不回填）。
      const cardRefs = this._applyCardRefFacts(
        mergeCardRefList(
          historyCardRefs(m.cardRefs ?? m.card_refs),
          pendingFacts?.cardRefs ?? [],
        ),
      );
      // QIO 0.38：媒体读取事实（历史页 message.media_facts）与暂存事实同一套合并规则。
      const mediaFacts = mergeMediaFactList(
        historyMediaFacts(m.media_facts ?? m.mediaFacts),
        pendingFacts?.mediaFacts ?? [],
      );
      // 只认服务端字段：content_type 命中且有对象才当记录；缺对象按普通消息降级
      const intentExecution =
        m.content_type === "intent_execution" ? parseIntentExecution(m.intent_execution) : null;
      if (m.content_type === "narrative") {
        // 历史里的叙事行：模型文案 + 系统生成的调用摘要（工具卡本身不进历史）
        const meta = parseNarrativeRaw(m.raw);
        return {
          id: m.id,
          role: "narrative",
          content: m.content,
          contentType: m.content_type,
          createdAt: m.created_at,
          topicName: this.topicName,
          fresh: false,
          narrativeKind: meta.kind ?? "progress",
          ...(meta.calls ? { narrativeCalls: meta.calls } : {}),
          ...(m.turn_id ? { turnId: String(m.turn_id) } : {}),
        };
      }
      /**
       * 系统核对注记（R5 / K2.3）：**服务端字段优先** ——
       * raw.annotation 存在时用它；只有字段缺失才回落到正文里的旧内联表头。
       * 两者并存时不再渲染第二份（字段优先，正文侧的内联表头按表头切掉）。
       * 统一成与实时一致的内部表示：content = 正文 + 带表头的注记，渲染层再拆成
       * 独立的「系统事实」区域（正文 DOM 一次、注记 DOM 一次）。
       */
      const parsedRaw = m.role === "assistant" ? parseAssistantRaw(m.raw) : null;
      let content = m.content;
      if (parsedRaw?.annotation) {
        const inline = splitSystemAnnotation(m.content);
        content = appendSystemAnnotation(
          inline.annotation ? inline.body : m.content,
          parsedRaw.annotation,
        );
      }
      return {
        id: m.id,
        role: m.role as StreamMessage["role"],
        content,
        contentType: m.content_type,
        ...(intentExecution ? { intentExecution } : {}),
        createdAt: m.created_at,
        topicName: this.topicName,
        fresh: false,
        ...(m.turn_id ? { turnId: String(m.turn_id) } : {}),
        ...(m.role === "tool"
          ? { toolName: "tool", toolOk: true, toolStatus: "success" as const, toolError: null }
          : {}),
        ...(parsedRaw?.verified ? { verified: parsedRaw.verified } : {}),
        // 附件行：名称/大小/保存方式/可用性（打开与重新定位入口在 MessageItem）
        ...(attachments.length ? { attachments } : {}),
        // R29：引用过的卡片历史版本（胶囊入口在 MessageItem）
        ...(cardRefs.length ? { cardRefs } : {}),
        // QIO 0.38：多媒体读取事实（附件行据此显示「已送达 / 抽样 N 帧 / 未送达 + 原因」）
        ...(mediaFacts.length ? { mediaFacts } : {}),
      };
    },
    /**
     * 向上读时加载更早的一页。
     *
     * 按 id 去重：新消息持续产生时，分页边界处后端可能把本地已有的消息再返回一次，
     * 直接 concat 会出现重复条目（虚拟列表按 index 渲染，重复 id 会直接报错或串行）。
     */
    async loadOlderHistory(): Promise<boolean> {
      const cursor = this.historyCursor;
      if (!this.historyHasMore || !cursor || this.historyOlderLoading) return false;
      const token = ++this._historyOlderToken;
      const seq = this._historyRequestSeq;
      const topicAtStart = this.currentTopicId;
      this.historyOlderLoading = true;
      try {
        const page = await api.getSessionMessagesBefore(
          this.currentTopicId,
          cursor,
          HISTORY_PAGE_SIZE,
        );
        // 归属校验：换了话题 / 重新加载过 → 这一页属于旧页面，整段丢弃
        // （不串进新列表、不改新话题的游标与 has_more）
        if (!this._historyResultBelongs(seq, topicAtStart)) return false;
        // 更早的一页同样带回每轮结束事实（翻到的失败轮也要能「重试」）
        this.applyTurnFactsSnapshot(page.turn_facts);
        const known = new Set(this.messages.map((m) => m.id));
        const knownRecords = new Set(
          this.messages.map((m) => m.toolRecordId).filter(Boolean) as string[],
        );
        // 更早的一页同样按 raw.stage 重放阶段（顺序 / 说明 / 关联工具）
        this._replayHistoryStages(page.messages);
        const older = page.messages
          .filter((m) => !known.has(m.id))
          .map((m) => this._historyMessage(m));
        // 工具记录同样按 id 去重：跨页边界时同一轮可能被两页各带一次
        for (const record of page.tool_records ?? []) {
          if (knownRecords.has(record.id)) continue;
          knownRecords.add(record.id);
          older.push(this._historyToolRecord(record));
        }
        older.sort((a, b) => (a.createdAt < b.createdAt ? -1 : a.createdAt > b.createdAt ? 1 : 0));
        this.messages = [...older, ...this.messages];
        this.historyHasMore = Boolean(page.has_more);
        this.historyCursor = page.next_before ?? null;
        return older.length > 0;
      } catch (e) {
        // 归属校验（错误路径）：旧分页的失败不该写进新话题的提示
        if (this._historyResultBelongs(seq, topicAtStart)) {
          this.lastError = `更早的历史没有加载出来：${(e as Error).message}`;
        }
        return false;
      } finally {
        // 只有还持有当前票据时才解锁：旧分页的 finally 不许解锁**新**分页
        if (token === this._historyOlderToken) this.historyOlderLoading = false;
      }
    },
    /** 顶部提示里的「重试」：同一份状态机再跑一次 */
    async retryHistory() {
      if (this.history.status === "loading") return;
      await this.loadHistory();
    },

    /* ------------------------------------------------------------------
     * 意图执行记录：确认 / 恢复 / 重试之后「无需手动刷新」与「Turn 结束后态自己变」
     *
     * 只做两件事：用**既有历史读取**（loadHistory，同一个 /api/session/messages 入口）
     * 重读当前话题；把「该重读了」记成提示位。不轮询、不伪造本地记录、不按文本猜状态，
     * 也不在读取失败时把它说成「已更新」（失败口径沿用既有 history.status / history.error）。
     * ------------------------------------------------------------------ */

    /** 标记「当前话题的历史可能过期」：等下一次相关 Turn 结束 / 页面重新激活时再读一次。 */
    markIntentRecordsStale() {
      this.intentRecordsStale = true;
    },

    /** 当前已加载消息里有没有意图执行记录（只看服务端字段，不猜文本）。 */
    hasIntentExecutionRecord(): boolean {
      return this.messages.some(
        (message) => message.contentType === "intent_execution" && Boolean(message.intentExecution),
      );
    },

    /**
     * 登记本轮是服务端发起的续作轮（确认 / 恢复 / 重试）：它没有本机的发送动作，
     * 但一旦真正开跑就会落一条意图执行记录。
     */
    noteIntentExecutionTurn(turnId: string): void {
      const id = String(turnId ?? "").trim();
      if (!id || this._intentRecordTurns.includes(id)) return;
      this._intentRecordTurns = [...this._intentRecordTurns.slice(-19), id];
    },

    /** 这一轮是不是被登记的续作轮（只影响「要不要重读历史」，不参与展示）。 */
    isIntentExecutionTurn(turnId: string): boolean {
      const id = String(turnId ?? "").trim();
      return Boolean(id) && this._intentRecordTurns.includes(id);
    },

    /**
     * 这一轮结束时值不值得重读历史：
     * * 它是登记过的续作轮；
     * * 并且「记录可能已经出现」（当前页已有记录）或「有动作刚发生还没看到记录」（提示位）。
     *
     * 两者都不成立时（普通聊天轮）什么都不做：不打断用户正在看的对话。
     */
    shouldRefreshIntentRecordsForTurn(turnId: string): boolean {
      if (!this.isIntentExecutionTurn(turnId)) return false;
      return this.intentRecordsStale || this.hasIntentExecutionRecord();
    },

    /**
     * 续作轮的首个「消息已落库之后」的事件到达：过程状态先刷一次（每轮只一次）。
     *
     * 让记录在 Turn 还在跑的时候就出现（通常是「正在处理」），不用等整轮结束。
     */
    async refreshIntentExecutionTurnProgress(turnId: string): Promise<void> {
      const id = String(turnId ?? "").trim();
      if (!id) return;
      if (!this.shouldRefreshIntentRecordsForTurn(id)) return;
      if (this._intentRecordTurnProgress.includes(id)) return;
      this._intentRecordTurnProgress = [...this._intentRecordTurnProgress.slice(-19), id];
      await this.refreshIntentExecutionRecords("turn-progress");
    },

    /**
     * 续作轮结束：把真实终态读出来（确认 / 恢复 / 重试 / 服务端自动重试都走这里）。
     *
     * Turn 结束是**唯一**可信的「状态该变了」的时机；读完就不再重复登记这一轮。
     */
    async refreshIntentExecutionTurnEnd(turnId: string): Promise<void> {
      const id = String(turnId ?? "").trim();
      if (!id) return;
      /**
       * 判定口径（与验收对齐）：
       * * 当前页**已经能看到**意图执行记录 → 这一轮的结束可能与记录状态有关，刷新一次真实状态。
       *   服务端自动重试轮本机无法预知 turnId，只能这样按「话题里确实有记录」认定；
       * * 还没有记录（首次确认刚发生）→ 只有登记过的续作轮 + 「可能过期」提示才刷新。
       * 其余情况（没有记录、也不是续作轮的普通聊天轮）什么都不做，不打扰用户。
       */
      const hasRecord = this.hasIntentExecutionRecord();
      const tracked = this.isIntentExecutionTurn(id);
      this._intentRecordTurns = this._intentRecordTurns.filter((item) => item !== id);
      this._intentRecordTurnProgress = this._intentRecordTurnProgress.filter((item) => item !== id);
      if (!hasRecord && !tracked) return;
      await this.refreshIntentExecutionRecords("turn-end");
    },

    /**
     * 用**既有历史读取**刷新当前话题（确认 / 恢复 / 重试成功、相关 Turn 结束、页面重新激活）。
     *
     * 返回这次是否真的读到了（history.status === "ready"）。读不到时不抛出、不弹窗：
     * 失败原因已经由 loadHistory 按既有口径写进 history.status / history.error，
     * 界面照常显示「历史没有加载出来 + 重试」—— 绝不把没读到说成已更新。
     */
    async refreshIntentExecutionRecords(_reason = "intent-action"): Promise<boolean> {
      if (this._intentRecordRefreshBusy) {
        /**
         * 已经有一次历史读取在跑：**不能直接丢掉这次刷新要求**。
         * 触发顺序（本轮返修）：过程状态读取还没返回时收到 TURN_END —— 旧实现会把结束刷新
         * 丢掉，记录于是停在「正在处理」。这里只记下要求，当前读取结束后补读一次；
         * 不并发打同一个接口，也不轮询。
         */
        this._intentRecordRefreshPending = true;
        this._intentRecordRefreshPendingTopic = this.currentTopicId ?? null;
        return false;
      }
      // 已经在读 / 还没进入任何话题（首屏加载会自然带上最新一页）：不重复打接口
      if (this.history.status === "loading" || this.history.status === "idle") return false;
      /**
       * 正在流式输出的用户聊天轮里整段重读历史会把已经生成的正文擦掉；
       * 等这一轮结束再刷新（记录不会丢，结束后的 TURN_END 刷新会读到终态）。
       */
      if (this.turnRunning && !this.isIntentExecutionTurn(this.activeTurnId ?? "")) return false;
      this._intentRecordRefreshBusy = true;
      try {
        await this.loadHistory();
        const ok = this.history.status === "ready";
        /**
         * 只有**真的读到了记录**才算「可能过期」这一页已经补齐：
         * 动作刚发生时记录可能还没落库（续作轮还在建上下文），这次读不到不能把提示位清掉，
         * 否则后续的进度 / TURN_END 刷新会因为「既没提示、也还没记录」而不再触发。
         */
        if (ok && this.hasIntentExecutionRecord()) this.intentRecordsStale = false;
        return ok;
      } finally {
        this._intentRecordRefreshBusy = false;
        await this._flushIntentRecordRefresh();
      }
    },

    /**
     * 读取结束后兑现「挂起的刷新要求」（本轮返修）。
     *
     * 只补读一次；发起时的话题已经换了就丢弃（旧话题的读取不能覆盖新话题）。
     * 仍受既有条件约束（没有进入话题 / 正在流式输出的普通用户轮不重读）。
     */
    async _flushIntentRecordRefresh(): Promise<void> {
      if (!this._intentRecordRefreshPending) return;
      const topicAtRequest = this._intentRecordRefreshPendingTopic;
      this._intentRecordRefreshPending = false;
      this._intentRecordRefreshPendingTopic = null;
      if (topicAtRequest !== (this.currentTopicId ?? null)) return;
      if (this.history.status === "loading" || this.history.status === "idle") return;
      if (this.turnRunning && !this.isIntentExecutionTurn(this.activeTurnId ?? "")) return;
      await this.refreshIntentExecutionRecords("deferred");
    },

    /** 页面重新激活：把确认 / 重试留下的「可能过期」提示兑现一次（只读）。 */
    async reloadHistoryIfStale(): Promise<boolean> {
      if (!this.intentRecordsStale) return false;
      return this.refreshIntentExecutionRecords("page-activation");
    },
    /** 清掉某一轮的操作反馈（新的尝试开始时旧错误不再显示） */
    clearTurnActionFeedback(turnId: string) {
      if (!turnId || !this.turnActionFeedback[turnId]) return;
      const next = { ...this.turnActionFeedback };
      delete next[turnId];
      this.turnActionFeedback = next;
    },
    /** 记一次可用操作的失败：留在那一轮上，用户能看见，也能再点一次 */
    setTurnActionFeedback(turnId: string, message: string) {
      if (!turnId) return;
      this.turnActionFeedback = { ...this.turnActionFeedback, [turnId]: message };
    },
    /**
     * 问题 7 的「重试」：用现有发送接口重发**这一轮的用户消息**（新开一轮）。
     *
     * 找不到这一轮的用户消息（旧记录没有 turn_id、或它已经不在消息流里）时
     * **不发请求**，如实反馈「找不到」—— 过程区也不会显示这个按钮。
     */
    async retryTurn(turnId: string): Promise<boolean> {
      if (!turnId || this.turnActionBusy === `${turnId}:retry`) return false;
      const source = this.userMessageFor(turnId);
      const text = (source?.content ?? "").trim();
      if (!text) {
        this.setTurnActionFeedback(turnId, "找不到这一轮的用户消息，无法重试");
        return false;
      }
      this.turnActionBusy = `${turnId}:retry`;
      this.clearTurnActionFeedback(turnId);
      try {
        /**
         * 关键：把「这是哪一轮的重试」告诉后端。
         * 原轮的附件已经绑在那一轮上，没有这个参数后端只能拒绝（旧实现正是漏了它，
         * 于是重试轮 0 附件、界面却还显示着标签）。
         */
        /**
         * 程序轮（板面提交 / 意图续作 / 问答续作）的 user 消息原文是内部指令：
         * 重试时乐观消息沿用原类型，界面才不会先把它当用户气泡显示一遍。
         */
        const programKind =
          source?.contentType === "board_submission" ||
          source?.contentType === "intent_execution" ||
          source?.contentType === "question_resume"
            ? source.contentType
            : null;
        const ok = await this.send(text, source?.attachmentIds, source?.attachments, {
          retryOfTurnId: turnId,
          // 普通消息不写这个字段：选项对象保持既有形状（用户体验与回归用例都不受影响）。
          ...(programKind ? { programContentType: programKind } : {}),
        });
        if (!ok) {
          const rejection = this.lastSendRejection;
          this.setTurnActionFeedback(
            turnId,
            rejection
              ? `重试没有发出去：${rejection.message}（可以移除这些附件后再试）`
              : `重试没有发出去：${this.lastError ?? "请求未被受理"}（可以再试一次）`,
          );
        }
        return ok;
      } finally {
        this.turnActionBusy = null;
      }
    },
    /**
     * R6：这一轮已经**成功重发** → 本机留痕不得再暴露 `resend`，并把它从「未完成」入口清掉。
     *
     * 为什么必须做：成功后后端台账已经把这一轮领走（再点 /resend 必然 409），
     * 但过程区渲染读的是**本机留痕**（qio.turnFacts）—— 不清就会留下一个点不通的死按钮。
     * 后端读时投影由 W4 修；这里只收口本机这一份（刷新后一律以后端事实为准）。
     * 只有真正成功才收口：失败（409 / 网络）保留留痕与入口，可重试。
     */
    markTurnResendConsumed(turnId: string): void {
      if (!turnId) return;
      const facts = this.turnFacts[turnId];
      if (facts && facts.actions.includes("resend")) {
        this.turnFacts = {
          ...this.turnFacts,
          [turnId]: { ...facts, actions: facts.actions.filter((action) => action !== "resend") },
        };
        persistTurnFactsCache(this.turnFacts);
      }
      this.interruptedTurns = this.interruptedTurns.filter((t) => t.turn_id !== turnId);
    },
    /**
     * 问题 7 的「重新发送」：走既有的 `POST /api/turns/{id}/resend`（后端一次性 claim）。
     *
     * 409（已经有结局 / 已被抢占）如实说明；失败保留可重试，绝不静默。
     */
    async resendTurn(turnId: string): Promise<boolean> {
      if (!turnId || this.turnActionBusy === `${turnId}:resend`) return false;
      this.turnActionBusy = `${turnId}:resend`;
      this.clearTurnActionFeedback(turnId);
      try {
        await api.resendInterruptedTurn(turnId);
        // R6：成功才收口本机留痕与「未完成」入口（失败路径不动，保留可重试）
        this.markTurnResendConsumed(turnId);
        return true;
      } catch (e) {
        this.setTurnActionFeedback(turnId, `重新发送没有成功：${(e as Error).message}（可以重试）`);
        return false;
      } finally {
        this.turnActionBusy = null;
      }
    },
    /**
     * 发送一轮消息。turnRunning 时后端会排队（TURN_QUEUE 事件回执），
     * 因此仍然允许提交：本地先以「等待中」状态呈现，不阻塞用户写下一条。
     *
     * 生命周期（契约 5）：每次发送领一个请求身份 client_request_id（重试复用）。
     * * 200 回执 → attempt 单向落定 accepted；**绝不**在这里写运行态 ——
     *   回执可能比 SSE 晚到，这轮可能已经开始甚至结束（反例 A）。
     * * 明确 4xx → confirmed-rejected：撤回乐观消息、恢复阅读位置，
     *   文案是「发送失败：被拒绝」。
     * * 超时 / 网络失败 → needs-confirm「正在确认」：不撤消息、不动运行态、
     *   不自动重发；延迟数百毫秒后用同一个 id 查证（by-request 端点）。
     */
    async send(
      text: string,
      attachmentIds?: string[],
      attachments?: MessageAttachment[],
      options: {
        /** 只在重试/重发某一轮时给：后端据此允许克隆复用那一轮的附件 */
        retryOfTurnId?: string | null;
        /** 准备期间中止这次请求（输入区的「正在准备附件…」用它）：真 abort 才会让后端 abandon */
        signal?: AbortSignal;
        /** 准备标识（契约 §1.1）：中止时用它调取消端点，**以后端确认为准** */
        prepareId?: string;
        /**
         * 阶段三契约 §13.3：互动模式的聊天绑定（mode/boardId/submissionId）。
         * 只由互动悬浮聊天（ChatDock）传入；普通聊天不传 → 请求体没有板面身份，
         * 服务端不设板面上下文、不暴露板面工具。
         */
        interactive?: {
          mode: "interactive" | "normal";
          boardId?: string;
          submissionId?: string;
        };
        /**
         * 重试程序轮（板面提交 / 意图续作）时，这次发送的乐观消息沿用原消息的
         * content_type。只影响「回执到达前的本地呈现」；落库类型由服务端按原轮
         * 已落库的事实决定（客户端声明不参与判断）。
         */
        programContentType?: string | null;
      } = {},
    ): Promise<boolean> {
      const message = text.trim();
      if (!message) return false;
      const ids = (attachmentIds ?? []).map((x) => String(x)).filter(Boolean);
      // 新的尝试开始：上一次的附件拒绝原因不再挂到这一次上
      this.lastSendRejection = null;
      const draftKeeper = chatDraftKeeperFor(this as object);
      /**
       * 归属在**点击那一刻**就已经定下（契约 §10.1）：这里只消费那次记录，
       * 不再读「现在的话题」—— 清空输入框之后、等待回执期间切换话题，
       * 都不许改变这条消息的去向。
       */
      const attribution = draftKeeper
        ? draftKeeper.takeAttribution(message)
        : {
            draftId: mintSendIdentity(),
            topicId: this.currentTopicId,
            text: message,
            draftSeq: 0,
            key: "",
            at: Date.now(),
            recorded: false,
          };
      // 原文先受保护：清空输入框引起的「删草稿」写入在拿到受理结果之前被按住
      draftKeeper?.protectForSend(attribution);
      const queued = this.turnRunning;
      /**
       * M01：起点身份在**提交这一刻**定死，跟着这条消息走。
       * 受理之后再发生的导航（浏览星球、改选片段、进入别的话题）都不会
       * 重新计算它 —— 排队中的消息更不会被追溯改向。
       */
      const startIdentity = this.captureStartIdentity();
      this.pushUser(message, ids, attachments ?? [], options.programContentType ?? null);
      const optimistic = this.messages[this.messages.length - 1];
      optimistic.startIdentity = startIdentity;
      if (queued) {
        optimistic.queued = true;
        this.queuedMessageIds.push(optimistic.id);
      } else {
        this.turnStarted();
      }
      // 本机发送：允许把消息流拉回底部跟随（用户刚写完，想看结果）
      this.localSendSeq += 1;
      /**
       * 本次请求的话题在**提交这一刻**定死（归属优先：未绑定话题迁移后的真实话题）。
       * 快照与请求体用同一个值 —— 之后切换话题、甚至已经清空输入框，都不再重算。
       */
      const requestTopicId = attribution.topicId ?? startIdentity.topicId;
      /**
       * F02：提交那一刻冻结**完整不可变快照**。
       *
       * 重试只消费它：原文、话题、请求身份、**显式**附件列表（空数组也必须原样带着 ——
       * 变成字段缺失会让后端走旧客户端兜底，把话题下遗留的未绑定附件绑上来）、
       * 重试来源与需要延续的起点。任何一项在重试时重算，都会让「同一次发送」变成
       * 后端眼里的两个不同请求。
       */
      const snapshot: SendSnapshot = {
        text: message,
        topicId: requestTopicId,
        attachmentIds: [...ids],
        attachmentsExplicit: true,
        clientRequestId: newClientRequestId(),
        retryOfTurnId: options.retryOfTurnId ?? null,
        draftId: attribution.draftId,
        continuation: {
          topicId: startIdentity.topicId,
          fragmentId: startIdentity.fragmentId,
          intentId: startIdentity.intentId,
          topicName: startIdentity.topicName,
          capturedAt: startIdentity.capturedAt,
        },
        queued,
        capturedAt: Date.now(),
      };
      const attempt: SendAttempt = {
        messageId: optimistic.id,
        clientRequestId: snapshot.clientRequestId,
        state: "pending",
        message: snapshot.text,
        topicId: snapshot.topicId,
        queued,
        snapshot,
      };
      /**
       * 登记发送动作：同一动作（含之后的所有重试）只用这一个请求身份。
       * 未决的记录**不做数量裁剪**（F03）—— 只有已经有结论的本地台账条目才保留最近若干条。
       */
      this._indexAttempt(attempt);
      // 刚发出、还没有任何结论：进独立的未决台账并立刻落本机（F03）
      this._trackPendingSend(attempt, {
        state: "pending",
        topicId: this._failedSendTopicFor(attribution),
      });
      // 一轮新的发送开始：上一条「正在确认」的提示让位（旧 attempt 状态保留，
      // 它自己的查证定时器不受影响）
      this.sendConfirm = null;
      try {
        setNextSendRequestId(attempt.clientRequestId);
        /**
         * 附件显式绑定（契约 §1.4）：**无条件**带第三个参数 —— 空数组也是
         * 「这条消息没有附件」的显式语义。不传参数 = 缺字段 = 旧客户端，
         * 后端会走兜底把该话题下遗留的未绑定附件绑上（审计问题 3）。
         */
        // 话题取自提交快照（上面已定死），这里不再看当前话题（F02）
        // 非重试路径保持既有三参形状；只有重试/重发才带第四个参数（retry_of_turn_id）
        // 调用形状按需最小化：没有 signal 时保持既有参数个数，免得把「准备期中止」
        // 的管道塞进所有调用点的既有契约里。
        let res;
        const interactive = options.interactive;
        if (options.prepareId) {
          // 带准备标识：多一个参数（契约 §1.1 的取消端点要靠它定位这次准备）
          res = interactive
            ? await api.sendTurn(
                message,
                requestTopicId,
                ids,
                options.retryOfTurnId,
                options.signal,
                options.prepareId,
                interactive,
              )
            : await api.sendTurn(
                message,
                requestTopicId,
                ids,
                options.retryOfTurnId,
                options.signal,
                options.prepareId,
              );
        } else if (options.retryOfTurnId) {
          res = options.signal
            ? interactive
              ? await api.sendTurn(
                  message,
                  requestTopicId,
                  ids,
                  options.retryOfTurnId,
                  options.signal,
                  undefined,
                  interactive,
                )
              : await api.sendTurn(
                  message,
                  requestTopicId,
                  ids,
                  options.retryOfTurnId,
                  options.signal,
                )
            : interactive
              ? await api.sendTurn(
                  message,
                  requestTopicId,
                  ids,
                  options.retryOfTurnId,
                  undefined,
                  undefined,
                  interactive,
                )
              : await api.sendTurn(
                  message,
                  requestTopicId,
                  ids,
                  options.retryOfTurnId,
                );
        } else {
          res = options.signal
            ? interactive
              ? await api.sendTurn(
                  message,
                  requestTopicId,
                  ids,
                  undefined,
                  options.signal,
                  undefined,
                  interactive,
                )
              : await api.sendTurn(
                  message,
                  requestTopicId,
                  ids,
                  undefined,
                  options.signal,
                )
            : interactive
              ? await api.sendTurn(
                  message,
                  requestTopicId,
                  ids,
                  undefined,
                  undefined,
                  undefined,
                  interactive,
                )
              : await api.sendTurn(message, requestTopicId, ids);
        }
        /**
         * 受理事实（契约 C3）：**绝不能只看 turn_id**。
         *
         * 去重命中以前无条件回 200，于是一条「准备期就被放弃、从未放行执行」的轮次
         * 会被显示成「已发送」——用户以为发出去了，实际什么都没跑。现在按后端给的
         * accepted / cancelled / receipt.state 判定，并把两件事分开：
         * * not_accepted（从未放行执行）→ 撤掉乐观消息、结束错误的运行/等待态、保留原文；
         * * cancelled_after_accept（曾受理后被取消）→ 受理事实成立，绝不显示成「没发出去」。
         */
        const verdict = readSendReceiptVerdict(res as Record<string, unknown> | null | undefined);
        if (verdict.preparing) {
          // 仍在准备期（已预留、尚未放行）：既不算受理，也不算未受理 —— 保持未决
          this._trackPendingSend(attempt, { state: "pending" });
          return false;
        }
        if (verdict.accepted === false || (verdict.cancelled && verdict.accepted !== true)) {
          // 归属取**迁移后版本**：未绑定发送在飞期间话题被绑定时才能归到真实话题
          const notAccepted = draftKeeper?.takeFailedAttributionFor(attribution) ?? attribution;
          draftKeeper?.settleSend(notAccepted, false);
          this._concludeSendNotAccepted(attempt.messageId, verdict, notAccepted);
          return false;
        }
        // 受理 ≠ 开始执行：SEND 只告诉我们「后端收下了这条消息」。
        // 绝不能在这里写 activeTurnId —— 排队中的 turn 被当成 active 会同时造成
        // 两个后果：Stop 打到错的目标，以及真正在跑那一轮的 TURN_END 被丢弃。
        if (res && res.turn_id) {
          optimistic.turnId = res.turn_id;
          if (queued) {
            this.markTurnQueued(res.turn_id);
          } else if (!this.endedTurnIds.includes(res.turn_id)) {
            // 只有「还没结束的」才点亮运行态：快轮次的 TURN_END 可能已经先到，
            // 那时再点亮就永远不会有人来熄灭它（真实缺陷：界面卡在运行中）。
            this.turnRunning = true;
            this.turnPhase = "waiting";
          }
        }
        // 回执只把发送动作单向推进到 accepted（_acceptSendReceipt），
        // 绝不在这里写 turnRunning / turnPhase / activeTurnId —— 那会把已经结束的轮次
        // 拉回「运行中」，也会把真正在跑那一轮的 TURN_END 丢掉。
        this._acceptSendReceipt(attempt.messageId, res);
        if (verdict.cancelled) {
          // 曾经受理、随后被取消：受理事实成立，但必须如实说清它已被取消
          // （与「从未放行执行」是两件事，不能混成一句话）
          this.warning = "这一轮已经受理，随后被取消；原话仍保留在对话流里。";
        }
        /**
         * 核对受理结果与提交时捕获的起点是否一致（M01）。
         * 不一致时**不追改** captured 身份、也不重发：只如实提示 —— 起点错位
         * 属于必须让用户看见的事实，不能被静默吞掉。后端没给 topic_id 时跳过核对。
         */
        const acceptedTopic = res?.topic_id ?? null;
        if (acceptedTopic && startIdentity.topicId && acceptedTopic !== startIdentity.topicId) {
          this.warning =
            `这条消息提交时属于「${startIdentity.topicName || startIdentity.topicId}」，` +
            "后端受理到的起点与提交时不一致；请确认当前起点后再发送下一条。";
        }
        // 以受理回执为准：没绑上的附件不得再显示为已带上（契约 §1.2）
        this._applySendReceipt(optimistic, ids, res);
        // 互动线：受理成功 —— 只清这次发送对应的**旧版本**草稿（身份 + 版本，迁移后按新位置找），
        // 同话题后来写的新草稿、别的话题的草稿一律不动（契约 §10.2 / §11.5）
        const settledAttribution = draftKeeper?.takeFailedAttributionFor(attribution) ?? attribution;
        draftKeeper?.settleSend(attribution, true);
        // 这条失败原文已经成功发出去了：按（记录/身份, 内容版本, 话题）精确解除，别的待恢复原文不受影响（§11.4）
        this._clearFailedSendsAccepted(settledAttribution, message);
        return true;
      } catch (e) {
        // 附件被拒（结构化失败）：留下可恢复信息，输入区据此给出逐条原因与出口
        this.lastSendRejection = attachmentRejectionFrom(e);
        /**
         * 用户自己中止了这次带附件的发送（准备期 abort）：后端要么已确认取消，要么
         * 因客户端断开而 abandon 预留 —— 两种事实都是「这一轮没有被受理执行」。
         * 绝不能滑进「正在确认（可能已经发送）」。
         */
        if (options.signal?.aborted) {
          this._rejectAttempt(attempt.messageId, e);
          const aborted = draftKeeper?.takeFailedAttributionFor(attribution) ?? attribution;
          draftKeeper?.settleSend(aborted, false);
          if (!isBlankText(aborted.text)) {
            this._recordFailedSend(aborted, (e as Error).message || "发送已中止", {
              attempt,
              failure: "rejected",
            });
          }
          this._forgetPendingSend(attempt.messageId);
          return false;
        }
        /**
         * 「受理情况未确认」与「明确未受理」必须分开（契约 5 + F03）：
         *
         * 前者（超时 / 网络失败，没有任何回执）**不能当成「明确未受理」** ——
         * 它要么先查证、要么用**同一个请求身份**重试；换一个新身份重发会让后端
         * 真的执行两次。但它同样是用户的一段原文，必须能找回：所以原文照记，
         * 只是额外落一份**独立的未决台账**（完整快照 + 请求身份），并在记录上标成
         * `unknown`，界面据此先说「受理未知」。
         *
         * §12.3：失败事实的话题取归属的**迁移后版本**（settleSend(false) 之前在
         * inFlightSends 里登记的那份），不看用户此刻在哪个话题。
         */
        const receiptUnknown = isSendReceiptUnknown(e);
        this._onSendFailure(attempt.messageId, e);
        const reason = (e as Error).message;
        const failedAttribution = draftKeeper?.takeFailedAttributionFor(attribution) ?? attribution;
        draftKeeper?.settleSend(failedAttribution, false);
        /**
         * 失败事实由会话层统一记录（契约 §10.1）：这里**不碰任何输入框**。
         * 恢复只发生在原话题、且只由用户点恢复入口触发（不自动重发）。
         */
        if (!isBlankText(failedAttribution.text)) {
          this._recordFailedSend(failedAttribution, reason || "原因未知", {
            attempt,
            failure: receiptUnknown ? "unknown" : "rejected",
          });
        }
        if (receiptUnknown) {
          // 独立未决台账：完整快照 + 请求身份，关闭重开后仍可先查证再重试（F03）
          // 归属取**迁移后**的话题：未绑定发送在飞期间话题被绑定时也能在原话题找到它
          this._trackPendingSend(attempt, {
            state: "needs-confirm",
            lastError: reason || null,
            topicId: this._failedSendTopicFor(failedAttribution),
          });
        } else {
          // 明确拒绝：后端已经给了结论，不属于未决
          this._forgetPendingSend(attempt.messageId);
        }
        return false;
      }
    },
    /**
     * 待确认下重试：复用**同一个** client_request_id 重新 POST（幂等）。
     * 绝不换 id 重发 —— 换了 id，后端就无法识别这是同一次发送动作。
     */
    async retrySendAttempt(messageId: string): Promise<boolean> {
      const attempt = this._attemptOf(messageId);
      if (!attempt || attempt.state !== "needs-confirm" || attempt.retryBusy) return false;
      attempt.retryBusy = true;
      try {
        setNextSendRequestId(attempt.clientRequestId);
        /**
         * F02：重试**只消费提交快照**。
         *
         * 原文、话题、附件列表、重试来源全部来自快照 —— 绝不读当前输入框、当前话题，
         * 也不把「后来加入待发列表的附件」顺带绑上去。附件列表哪怕是空数组也必须
         * **显式**传出去：少传这个参数，后端会走旧客户端兜底，把该话题下遗留的
         * 未绑定附件绑到这条纯文字消息上。
         */
        const snapshot = attempt.snapshot;
        const res = snapshot
          ? await api.sendTurn(
              snapshot.text,
              snapshot.topicId,
              snapshot.attachmentIds,
              snapshot.retryOfTurnId ?? undefined,
            )
          : await api.sendTurn(attempt.message, attempt.topicId);
        const verdict = readSendReceiptVerdict(res);
        if (verdict.preparing) {
          // 仍在准备期：留着未决，稍后再查证（不自动换身份重发）
          attempt.state = "needs-confirm";
          this._trackPendingSend(attempt, { state: "needs-confirm", lastCheck: "仍在准备中" });
          this.sendConfirm = this._confirmingState(attempt.messageId);
          this._scheduleConfirmQuery(attempt.messageId);
          return false;
        }
        if (verdict.accepted === false || (verdict.cancelled && verdict.accepted !== true)) {
          this._concludeSendNotAccepted(attempt.messageId, verdict);
          return false;
        }
        this._acceptSendReceipt(attempt.messageId, res);
        return (attempt.state as SendAttemptState) === "accepted";
      } catch (e) {
        if (isSendReceiptUnknown(e)) {
          // 还是没拿到回执：留在「正在确认」，稍后再查证一次（绝不换新身份重发）
          attempt.state = "needs-confirm";
          this.sendConfirm = this._confirmingState(attempt.messageId);
          this._trackPendingSend(attempt, {
            state: "needs-confirm",
            lastError: (e as Error).message || null,
          });
          this._scheduleConfirmQuery(attempt.messageId);
          return false;
        }
        this._rejectAttempt(attempt.messageId, e);
        this._forgetPendingSend(attempt.messageId);
        return false;
      } finally {
        attempt.retryBusy = false;
      }
    },
    /** 「正在确认」下再查一次（不重发；查询失败也可以反复查）。 */
    async recheckSendAttempt(messageId?: string): Promise<void> {
      const target = messageId
        ? this._attemptOf(messageId)
        : this.sendConfirm
          ? this._attemptOf(this.sendConfirm.messageId)
          : undefined;
      if (!target || target.state !== "needs-confirm") return;
      this._clearConfirmTimer(target.messageId);
      await this._runConfirmQuery(target.messageId);
    },
    /**
     * 「放弃」这条发送：只允许在后端确实没有它的记录时（sendConfirm.unknown）。
     * 查证曾命中已受理的（accepted）拒绝放弃 —— 那条消息已受理，只有「取消」可用。
     */
    abandonSendAttempt(messageId?: string): boolean {
      const target = messageId
        ? this._attemptOf(messageId)
        : this.sendConfirm
          ? this._attemptOf(this.sendConfirm.messageId)
          : undefined;
      if (!target || target.state !== "needs-confirm") return false;
      if (this.sendConfirm?.messageId === target.messageId && this.sendConfirm.accepted) {
        return false;
      }
      this._settleConfirm(target.messageId);
      target.state = "confirmed-rejected";
      // 用户明确放弃：这条发送有结论了，从独立未决台账移除（原文由放弃动作放回输入框）
      this._forgetPendingSend(target.messageId);
      // 撤回乐观消息 + 阅读位置放回发送前（与被拒绝同一通道）
      this.sendRejectedSeq += 1;
      this.messages = this.messages.filter((m) => m.id !== target.messageId);
      this.queuedMessageIds = this.queuedMessageIds.filter((id) => id !== target.messageId);
      // 恢复草稿（输入框为空才放回，不覆盖正在输入的内容）
      if (!this.draft.trim()) this.draft = target.message;
      this.lastError = SEND_CONFIRM_UNKNOWN_NOTICE;
      // 后端无这条记录、这次发送也从未被 TURN_START 认领 →
      // 乐观的「运行中」是站不住的（同 _runConfirmQuery 的收敛条件）
      if (
        !target.queued &&
        this.activeTurnId === null &&
        !this.startedRequestIds.includes(target.clientRequestId)
      ) {
        this.turnRunning = false;
        this.turnPhase = "idle";
      }
      return true;
    },
    /**
     * 「取消」一条已受理的发送（查证命中后不再提供「放弃」）。
     * 与停止按钮同一条通道：有 turn_id 精确取消，否则退化为取消后端 active。
     */
    async cancelConfirmedSend(messageId?: string): Promise<boolean> {
      const target = messageId
        ? this._attemptOf(messageId)
        : this.sendConfirm
          ? this._attemptOf(this.sendConfirm.messageId)
          : undefined;
      if (!target) return false;
      const confirmed =
        target.state === "accepted" ||
        (target.state === "needs-confirm" && this.sendConfirm?.accepted === true);
      if (!confirmed) return false;
      try {
        if (target.turnId) await api.cancelTurn(target.turnId);
        else await api.cancelActiveTurn();
        return true;
      } catch (e) {
        this.lastError = `取消失败：${(e as Error).message}`;
        return false;
      }
    },
    // -- 发送生命周期的内部收口 -----------------------------------------
    /**
     * 把一次发送动作放进本地台账。
     *
     * **未决的记录一律保留**（F03：不许因为「超过 50 条」被静默淘汰）；只有已经落定的
     * （accepted / confirmed-rejected）才作为本机生命周期台账保留最近若干条 ——
     * 那部分不承载用户数据，裁剪不会让任何原文消失。
     */
    _indexAttempt(attempt: SendAttempt): void {
      const settled = (item: SendAttempt) =>
        item.state === "accepted" || item.state === "confirmed-rejected";
      const keptResolved = this.sendAttempts.filter(settled).slice(-MAX_SETTLED_SEND_ATTEMPTS);
      const keptUnresolved = this.sendAttempts.filter(
        (item) => !settled(item) && item.messageId !== attempt.messageId,
      );
      this.sendAttempts = [...keptResolved, ...keptUnresolved, attempt];
    },
    /**
     * 登记/更新一条**未决**发送并立刻落本机（F03）。
     *
     * 完整快照 + 请求身份一起存：关闭重开之后先查证，再提供同身份重试 / 查看原文 /
     * 明确放弃。写失败时保留内存事实并把真实原因记在 pendingSendPersistError，
     * 绝不假装已经保存好。
     */
    _trackPendingSend(
      attempt: SendAttempt,
      options: {
        state: "pending" | "needs-confirm";
        lastError?: string | null;
        lastCheck?: string | null;
        /** 归属话题（迁移后由调用方给真实话题）；缺省沿用已有记录或提交快照里的话题 */
        topicId?: string | null;
      },
    ): void {
      const now = Date.now();
      const existing = this.pendingSends.find((record) => record.id === attempt.messageId);
      const snapshot: SendSnapshot = attempt.snapshot ?? {
        text: attempt.message,
        topicId: attempt.topicId,
        attachmentIds: [],
        attachmentsExplicit: true,
        clientRequestId: attempt.clientRequestId,
        retryOfTurnId: null,
        continuation: null,
        queued: attempt.queued,
        capturedAt: now,
      };
      const next: PendingSendRecord = {
        id: attempt.messageId,
        clientRequestId: attempt.clientRequestId,
        topicId:
          options.topicId !== undefined
            ? options.topicId
            : (existing?.topicId ?? snapshot.topicId),
        snapshot,
        state: options.state,
        lastError: options.lastError ?? existing?.lastError ?? null,
        lastCheck: options.lastCheck ?? existing?.lastCheck ?? null,
        createdAt: existing?.createdAt ?? now,
        updatedAt: now,
      };
      this.pendingSends = existing
        ? this.pendingSends.map((record) => (record.id === attempt.messageId ? next : record))
        : [...this.pendingSends, next];
      this._flushPendingSends();
    },
    /** 这条发送已经有结论了（受理 / 明确拒绝 / 放弃）：从独立未决台账移除并落本机 */
    _forgetPendingSend(messageId: string): void {
      if (!this.pendingSends.some((record) => record.id === messageId)) return;
      this.pendingSends = this.pendingSends.filter((record) => record.id !== messageId);
      this._flushPendingSends();
    },
    _flushPendingSends(): void {
      const result = writePendingSendStateToStorage(this.pendingSends);
      this.pendingSendPersistError = result.error;
    },
    /**
     * 重读本机保存的未决发送（F03）：**只读** —— 不发送、不查证、不提交、不动板面。
     *
     * 与内存里的记录按 id 合并：内存里更新的（更多、更新的）不被磁盘旧版本覆盖，
     * 只补进内存里没有的那些。读失败时 pendingSendReadError 给出真实原因，
     * 零条 + 读取失败绝不能被说成「没有未决发送」。
     */
    retryPendingSendRestore(): { ok: boolean; restored: number; error: string | null } {
      const persisted = readPendingSendStateFromStorage();
      this.pendingSendReadError = persisted.error;
      if (persisted.error) return { ok: false, restored: 0, error: persisted.error };
      const known = new Set(this.pendingSends.map((record) => record.id));
      const added = persisted.records.filter((record) => !known.has(record.id));
      if (added.length) {
        // 先补历史记录，再让内存里的记录留在后面：同 id 不会被补进来，内存事实优先
        this.pendingSends = [...added, ...this.pendingSends].sort(
          (a, b) => a.createdAt - b.createdAt,
        );
        // 不给 sendAttempts 预先塞入历史记录：定位由 _attemptOf 按需装载（见那里的说明）
      }
      return { ok: true, restored: added.length, error: null };
    },
    /**
     * 查证一条**未决**发送（F03：重开后先查证再决定）。
     * 只是 recheckSendAttempt 的显式入口：查证本身不发送、不重放、不改原文。
     */
    async recheckPendingSend(id?: string): Promise<void> {
      const target = id
        ? this.pendingSends.find((record) => record.id === id)
        : this.pendingSends[this.pendingSends.length - 1];
      if (!target) return;
      await this.recheckSendAttempt(target.id);
      const attempt = this._attemptOf(target.id);
      if (attempt && attempt.state === "needs-confirm") {
        this._trackPendingSend(attempt, {
          state: "needs-confirm",
          lastCheck: this.sendConfirm?.notice ?? "查证没有结论：受理情况仍然未知",
        });
      }
    },
    /**
     * 查看未决发送的原文（F03 的「查看原文」）：**只读** ——
     * 不改输入框、不写草稿、不发送、不查证、不删记录。
     */
    viewPendingSendText(id: string): string | null {
      const record = this.pendingSends.find((item) => item.id === id);
      return record ? record.snapshot.text : null;
    },
    /**
     * 服务端确认「这一轮**没有被受理执行**」（契约 C3 / F04）。
     *
     * 与「明确 4xx 拒绝」同一条收口：撤掉乐观消息、结束错误的运行/等待状态、
     * 留下可恢复原文；但文案**必须能区分**两件事：
     * * 从未放行执行（准备期 abandon / 取消）→ 「未被放行执行」；
     * * 曾经受理、随后被取消 → 走 `cancelled_after_accept`，这里不会进来（受理事实成立）。
     */
    _concludeSendNotAccepted(
      messageId: string,
      verdict: SendReceiptVerdict,
      failedAttribution?: SendAttribution | null,
    ): void {
      const attempt = this._attemptOf(messageId);
      const reasonText =
        verdict.reason === "preparation_abandoned"
          ? "未被放行执行：准备阶段就被放弃（原文已保留）"
          : verdict.reason === "cancelled_during_prepare" ||
              verdict.reason === "preparation_cancelled"
            ? "未被放行执行：准备期间被取消（原文已保留）"
            : verdict.reason
              ? `未被放行执行：${verdict.reason}（原文已保留）`
              : "服务端确认这一轮没有被受理执行（原文已保留）";
      this._settleConfirm(messageId);
      // 没有被受理：撤回乐观消息 + 阅读位置放回发送前（与「被拒绝」同一通道）
      this.messages = this.messages.filter((m) => m.id !== messageId);
      this.queuedMessageIds = this.queuedMessageIds.filter((id) => id !== messageId);
      this.sendRejectedSeq += 1;
      this.lastError = reasonText;
      if (attempt) {
        attempt.state = "confirmed-rejected";
        // 这次发送没有被受理：只有「不是排队」的失败才说明当前 active turn 没起来
        if (!attempt.queued) this.turnRunning = false;
        /**
         * 结束**错误的等待状态**：后端明确说没放行、也没有 TURN_START 认领过这次请求，
         * 就不能把界面留在「运行中 / 等待执行」。
         */
        if (this.activeTurnId === null && !this.startedRequestIds.includes(attempt.clientRequestId)) {
          this.turnPhase = "idle";
        }
        this._forgetPendingSend(messageId);
      }
      const topicId = failedAttribution
        ? this._failedSendTopicFor(failedAttribution)
        : attempt?.snapshot?.topicId ?? attempt?.topicId ?? null;
      const text = failedAttribution?.text ?? attempt?.message ?? "";
      if (!isBlankText(text)) {
        const attribution: SendAttribution =
          failedAttribution ?? {
            draftId: attempt?.snapshot?.clientRequestId ?? `not-accepted-${messageId}`,
            topicId,
            text,
            draftSeq: 0,
            key: "",
            at: Date.now(),
            recorded: false,
          };
        this._recordFailedSend(attribution, reasonText, { attempt, failure: "rejected" });
      }
    },
    /**
     * 关闭重开之后，未决发送只在本机台账（pendingSends）里。这里按需把它装成一条
     * attempt —— 查证 / 同身份重试 / 明确放弃都必须能定位到它。
     *
     * 为什么**不**在启动时就把历史记录塞进 sendAttempts：那会让「刚发出的那条」
     * 不在列表首位，界面与既有断言都会指到一条旧的发送上。按需装载既保住定位能力，
     * 也不改变「刚发出的在最新位置」这个既有语义。
     */
    _materializePendingAttempt(messageId: string): SendAttempt | undefined {
      const existing = this.sendAttempts.find((a) => a.messageId === messageId);
      if (existing) return existing;
      const record = this.pendingSends.find((item) => item.id === messageId);
      if (!record) return undefined;
      const attempt: SendAttempt = {
        messageId: record.id,
        clientRequestId: record.clientRequestId,
        state: "needs-confirm",
        message: record.snapshot.text,
        topicId: record.snapshot.topicId,
        queued: record.snapshot.queued,
        snapshot: record.snapshot,
      };
      this.sendAttempts = [...this.sendAttempts, attempt];
      return attempt;
    },
    _attemptOf(messageId: string): SendAttempt | undefined {
      return this._materializePendingAttempt(messageId);
    },
    /** 按请求身份找发送动作（TURN_START 精确关联用）：同样覆盖重开后的未决记录 */
    _attemptByRequestId(requestId: string): SendAttempt | undefined {
      const existing = this.sendAttempts.find((a) => a.clientRequestId === requestId);
      if (existing) return existing;
      const record = this.pendingSends.find((item) => item.clientRequestId === requestId);
      return record ? this._materializePendingAttempt(record.id) : undefined;
    },
    _confirmingState(messageId: string): SendConfirmState {
      const attempt = this._attemptOf(messageId);
      return {
        messageId,
        clientRequestId: attempt?.clientRequestId ?? "",
        notice: SEND_CONFIRM_QUERYING_NOTICE,
        unknown: false,
        accepted: false,
        busy: true,
      };
    },
    /**
     * 发送回执（HTTP 200，含幂等命中）：pending → accepted 的**单向**落定。
     *
     * 关键边界（反例 A）：受理 ≠ 开始执行 —— 这里**绝不**写 turnRunning /
     * turnPhase / activeTurnId。「开始」只认 TURN_START，「结束」只认 TURN_END；
     * 回执晚到时不得把已经结束的轮次拉回「运行中」，也不得把 generating
     * 拉回 waiting。
     */
    _acceptSendReceipt(messageId: string, res: Record<string, unknown> | null | undefined) {
      const attempt = this._attemptOf(messageId);
      if (!attempt) return;
      // 单向：accepted 是终点，confirmed-rejected 是另一个终点
      if (attempt.state === "accepted" || attempt.state === "confirmed-rejected") return;
      const verdict = readSendReceiptVerdict(res);
      /**
       * 契约 C3：**不能只看 turn_id**。
       *
       * 回执明确说这次没有被受理时，绝不许把发送动作推进到 accepted —— 那是把
       * 「什么都没有跑」显示成「已发送」。去重命中同样如此：它必须返回**原请求**的
       * 真实受理事实，而不是无条件成功。
       */
      if (verdict.accepted === false || (verdict.cancelled && verdict.accepted !== true)) {
        this._concludeSendNotAccepted(messageId, verdict);
        return;
      }
      const turnId = res && typeof res.turn_id === "string" ? res.turn_id : "";
      if (turnId) {
        attempt.turnId = turnId;
        const msg = this.messages.find((m) => m.id === attempt.messageId);
        if (msg && !msg.turnId) msg.turnId = turnId;
      }
      attempt.state = "accepted";
      // 排队登记保持原语义：SEND 只把 turn 记为「已受理排队」，不写 active
      if (turnId && attempt.queued) this.markTurnQueued(turnId);
      /**
       * 受理成功：这条发送不再是未决；先前因为「没有回执」留下的可恢复原文按
       * **请求身份**精确解除 —— 不看文字，也不碰别的发送动作留下的记录。
       * 幂等命中（deduplicated）也一样：这只是同一次发送的回执，
       * 不重复执行、不重复展示、不重复排队。
       */
      this._forgetPendingSend(attempt.messageId);
      this._clearFailedSendForRequest(attempt.clientRequestId);
      this._settleConfirm(attempt.messageId);
    },
    /**
     * 按**请求身份**解除一条失败原文（契约 C2/C3）。
     *
     * 为什么用请求身份：同一次发送动作（含所有重试）只有一个 client_request_id，
     * 它就是「这条失败到底属于哪一次发送」的机器可读事实。按文字匹配会误删别的话题、
     * 别的发送留下的记录；按 draftId 匹配在「找回后互换」之后也已经不够（内容版本变了）。
     */
    _clearFailedSendForRequest(clientRequestId: string | null | undefined): void {
      if (!clientRequestId) return;
      const matched = this.failedSends.filter(
        (record) => record.clientRequestId === clientRequestId,
      );
      if (!matched.length) return;
      const ids = new Set(matched.map((record) => record.id).filter(Boolean) as string[]);
      this.failedSends = this.failedSends.filter(
        (record) => record.clientRequestId !== clientRequestId,
      );
      const errors: Record<string, string> = {};
      for (const [key, value] of Object.entries(this.failedSendErrors)) {
        if (!ids.has(key)) errors[key] = value;
      }
      this.failedSendErrors = errors;
      const keeper = chatDraftKeeperFor(this as object);
      if (keeper) for (const id of ids) keeper.disarmResend(id);
      if (this.failedSend && matched.includes(this.failedSend)) {
        const newest = this.failedSends[0] ?? null;
        this.failedSend = newest;
        this.failedSendError = newest?.id ? errors[newest.id] ?? null : null;
      }
      this._persistFailedSends();
    },
    /** 发送失败的分流：没拿到回执 → 「正在确认」；明确拒绝 → 撤回 + 明确失败。 */
    _onSendFailure(messageId: string, e: unknown): boolean {
      const attempt = this._attemptOf(messageId);
      if (!attempt) return false;
      if (isSendReceiptUnknown(e)) {
        attempt.state = "needs-confirm";
        this.sendConfirm = this._confirmingState(attempt.messageId);
        this._scheduleConfirmQuery(attempt.messageId);
        return false;
      }
      this._rejectAttempt(attempt.messageId, e);
      return false;
    },
    /**
     * 明确拒绝（后端给了响应：4xx/5xx；或其它明确失败）：撤回乐观消息、
     * 恢复阅读位置。文案区分「明确失败：被拒绝」与「正在确认是否已发送」。
     */
    _rejectAttempt(messageId: string, e: unknown) {
      const attempt = this._attemptOf(messageId);
      this._settleConfirm(messageId);
      const status = sendErrorStatus(e);
      this.lastError =
        status !== null && status >= 400 && status < 500
          ? SEND_REJECTED_NOTICE
          : (e as Error).message;
      this.sendRejectedSeq += 1;
      this.messages = this.messages.filter((m) => m.id !== messageId);
      this.queuedMessageIds = this.queuedMessageIds.filter((id) => id !== messageId);
      if (attempt) {
        attempt.state = "confirmed-rejected";
        // 这次发送没有被受理：只有「不是排队」的失败才说明当前 active turn 没起来。
        // 排队请求失败不能把仍在运行的其他任务一起标记成已结束。
        if (!attempt.queued) this.turnRunning = false;
      }
    },
    _scheduleConfirmQuery(messageId: string) {
      this._clearConfirmTimer(messageId);
      // 裸 setTimeout（= window.setTimeout）：假定时器测试按 globalThis 补丁走
      const timer = setTimeout(() => {
        void this._runConfirmQuery(messageId);
      }, SEND_CONFIRM_QUERY_DELAY_MS);
      this._confirmTimers = { ...this._confirmTimers, [messageId]: timer };
    },
    _clearConfirmTimer(messageId: string) {
      const timer = this._confirmTimers[messageId];
      if (!timer) return;
      clearTimeout(timer);
      const next = { ...this._confirmTimers };
      delete next[messageId];
      this._confirmTimers = next;
    },
    _settleConfirm(messageId: string) {
      this._clearConfirmTimer(messageId);
      if (this.sendConfirm?.messageId === messageId) this.sendConfirm = null;
    },
    /**
     * 查证一次发送动作（GET /api/turns/by-request/{id}）：
     * 命中 → 采纳 turn 状态；404 → 「发送未确认」（绝不等于「未发送」）；
     * 查询失败 → 保持「正在确认」，可以再查一次。
     */
    async _runConfirmQuery(messageId: string): Promise<void> {
      const attempt = this._attemptOf(messageId);
      if (!attempt || attempt.state !== "needs-confirm" || attempt.confirmBusy) return;
      attempt.confirmBusy = true;
      this.sendConfirm = this._confirmingState(attempt.messageId);
      try {
        const res = await api.lookupTurnByRequest(attempt.clientRequestId);
        if (attempt.state !== "needs-confirm") return; // 期间已被回执/重试落定
        this._adoptConfirmedTurn(attempt.messageId, res);
      } catch (e) {
        if (attempt.state !== "needs-confirm") return;
        if (sendErrorStatus(e) === 404) {
          // 本进程没有这次请求的记录：如实呈现「未确认」；
          // 进程重启也会走到这里，所以它绝不等于「未发送」。
          this.sendConfirm = {
            messageId: attempt.messageId,
            clientRequestId: attempt.clientRequestId,
            notice: SEND_CONFIRM_UNKNOWN_NOTICE,
            unknown: true,
            accepted: false,
            busy: false,
          };
          // 后端明确没有这条记录、这次发送也从未被 TURN_START 认领 →
          // 乐观的「运行中」是站不住的：收敛，但不撤消息（用户还可以重试/放弃）。
          // 注意：后端重启会让记录丢失（404），但 TURN_START 可能已在重启前到过 ——
          // 用「request_id 是否已关联」判断，绝不误伤真实开始过的轮次。
          if (
            !attempt.queued &&
            this.activeTurnId === null &&
            !this.startedRequestIds.includes(attempt.clientRequestId)
          ) {
            this.turnRunning = false;
            this.turnPhase = "idle";
          }
        } else {
          // 查询失败：保持「正在确认」，可以再查一次（不自动重发）
          this.sendConfirm = {
            messageId: attempt.messageId,
            clientRequestId: attempt.clientRequestId,
            notice: SEND_CONFIRM_RETRY_NOTICE,
            unknown: false,
            accepted: false,
            busy: false,
          };
        }
      } finally {
        attempt.confirmBusy = false;
      }
    },
    /** 查证命中：采纳 turn 事实（幂等命中也一样），不重放执行、不写运行态。 */
    _adoptConfirmedTurn(messageId: string, res: Record<string, unknown> | null | undefined) {
      const attempt = this._attemptOf(messageId);
      if (!attempt || attempt.state !== "needs-confirm") return;
      /**
       * 查证回执也带受理事实（契约 C3）：命中不等于受理。
       * 准备期 abandon 的请求即使被查到记录，也可能从未放行执行 —— 那时
       * accepted=false，必须按「未被放行执行」收口，绝不能显示成已发送。
       */
      const verdict = readSendReceiptVerdict(res);
      if (verdict.preparing) {
        this.sendConfirm = {
          messageId: attempt.messageId,
          clientRequestId: attempt.clientRequestId,
          notice: SEND_CONFIRM_RETRY_NOTICE,
          unknown: false,
          accepted: false,
          busy: false,
        };
        this._trackPendingSend(attempt, { state: "needs-confirm", lastCheck: "后端仍在准备这一轮" });
        return;
      }
      if (verdict.accepted === false || (verdict.cancelled && verdict.accepted !== true)) {
        this._concludeSendNotAccepted(messageId, verdict);
        return;
      }
      const turnId = res && typeof res.turn_id === "string" ? res.turn_id : "";
      if (!turnId) {
        // 形状不对：当作这次查询失败处理，保持「正在确认」
        this.sendConfirm = {
          messageId: attempt.messageId,
          clientRequestId: attempt.clientRequestId,
          notice: SEND_CONFIRM_RETRY_NOTICE,
          unknown: false,
          accepted: false,
          busy: false,
        };
        return;
      }
      attempt.turnId = turnId;
      attempt.state = "accepted";
      const msg = this.messages.find((m) => m.id === attempt.messageId);
      if (msg && !msg.turnId) msg.turnId = turnId;
      if (String(res?.status ?? "") === "queued") this.markTurnQueued(turnId);
      /**
       * 查证命中已受理 = 这次发送**确实被后端收下了**：它不再未决，先前因「没有回执」
       * 留下的可恢复原文也按请求身份精确解除（F03/F04：前后端受理事实必须一致）。
       */
      this._forgetPendingSend(attempt.messageId);
      this._clearFailedSendForRequest(attempt.clientRequestId);
      this._settleConfirm(attempt.messageId);
    },
    /**
     * 以**受理回执**为准核对「界面上带的附件」与「后端真的绑上的附件」（契约 §1.2）。
     *
     * * 回执给了 bound_attachment_ids → 只保留真的绑上的；没绑上的从这条消息上摘掉，
     *   并留下事实说明（绝不出现「界面有附件、模型实际没有」）；
     * * 回执缺失（旧后端）→ 保持原样：不凭空判定，也不伪造一个结果。
     */
    _applySendReceipt(
      message: StreamMessage | undefined,
      requestedIds: string[],
      res:
        | {
            bound_attachment_ids?: string[];
            /** 契约 C3 的统一受理事实（去重命中时是**原请求**的真实绑定） */
            receipt?: { attachment_ids?: string[] };
            /** 旧形状的回执：这一轮真实绑定的附件 payload（id 就是事实） */
            attachments?: { id?: string }[];
            rejected?: { id: string; reason: string }[];
          }
        | null
        | undefined,
    ) {
      if (!message) return;
      /**
       * 回执优先用 bound_attachment_ids；契约 C3 的 `receipt.attachment_ids` 是同一事实的
       * 统一位置（去重命中时它返回**原请求**真实绑定的附件，不是重新绑定）；
       * 只有旧形状（attachments 列表）时才退回从 payload 取 id。
       * 三者都缺 = 拿不到回执 → 保持原样，不凭空判定。
       */
      const receiptAttachmentIds = Array.isArray(
        (res as { receipt?: { attachment_ids?: unknown } } | null | undefined)?.receipt
          ?.attachment_ids,
      )
        ? (res as { receipt: { attachment_ids: unknown[] } }).receipt.attachment_ids.map((x) =>
            String(x),
          )
        : null;
      const boundRaw = Array.isArray(res?.bound_attachment_ids)
        ? res?.bound_attachment_ids
        : receiptAttachmentIds
          ? receiptAttachmentIds
          : Array.isArray(res?.attachments)
            ? res.attachments.map((row) => String(row?.id ?? "")).filter(Boolean)
            : null;
      if (!boundRaw) return;
      const bound = new Set(boundRaw.map((x) => String(x)));
      const dropped = requestedIds.filter((id) => !bound.has(id));
      message.attachmentIds = requestedIds.filter((id) => bound.has(id));
      if (message.attachments) {
        message.attachments = message.attachments.filter((a) => bound.has(a.id));
      }
      if (!dropped.length) return;
      const reasons = new Map(
        (res?.rejected ?? []).map((row) => [String(row.id), String(row.reason)]),
      );
      const first = reasons.get(dropped[0]);
      message.attachmentNotice =
        `有 ${dropped.length} 个附件没有附上` + (first ? `：${first}` : "");
      // 全局也留一句：这条消息发出去时附件没带上，用户必须看得见
      this.lastError = message.attachmentNotice;
    },

    /** 取消排队中的消息（只影响该条，不动 active turn） */
    dequeue(messageId: string) {
      this.queuedMessageIds = this.queuedMessageIds.filter((id) => id !== messageId);
      const msg = this.messages.find((m) => m.id === messageId);
      if (msg) msg.queued = false;
    },
    /** 后端队列已空（如排队项被取消）：清除本地所有「等待中」标记，避免状态残留 */
    clearQueuedFlags() {
      this.queuedMessageIds = [];
      for (const m of this.messages) if (m.queued) m.queued = false;
    },
  },
});

/* ============================================================================
 * 聊天草稿的持久化（契约 §9.4）
 *
 * 为什么要包一层 useSessionStore：
 * - 草稿的读写入口是 `session.draft`：Composer.vue（对话页）与 ChatDock.vue（悬浮聊天）
 *   都用 v-model 直接读写它。**不能**把它改成 getter/方法（会打断这两个既有组件），
 *   也**不能**再建一份草稿状态（§9.4 要求单一写者），所以持久化只能挂在 store 上。
 * - 没有任何一个 action 会在「每次击键」时被调用，所以草稿与本机存储的连线由 watch 建立。
 *   这一层只加草稿持久化，**不新建事件订阅、不碰轮次管理、不发消息**。
 *
 * 单一写者：同一 pinia 实例的所有草稿读写都经过同一个保存器（WeakMap 按实例存放，
 * 测试里同时建多个 pinia 也不会互相串）。
 * ========================================================================== */

/** 聊天草稿防抖：停下输入多久后落盘（不阻塞输入，也不至于刷新丢一大段） */
const CHAT_DRAFT_DEBOUNCE_MS = 400;

/** 每次发送的稳定身份序号：同一标签页内单调递增，保证身份不重号 */
let sendIdentitySeq = 0;

/**
 * 生成一次发送的稳定身份（契约 §11.5）。
 *
 * 不依赖加密随机源（Tauri/离线环境也可能拿不到），只要求本机唯一：
 * 时间 + 自增序号 + 一小段随机后缀，足够区分先后到达的多个回执。
 */
function mintSendIdentity(): string {
  sendIdentitySeq += 1;
  return `send_${Date.now().toString(36)}_${sendIdentitySeq.toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
}

/** 一条失败事实自己的 id（多条失败互不覆盖） */
function mintFailedSendId(): string {
  sendIdentitySeq += 1;
  return `fail_${Date.now().toString(36)}_${sendIdentitySeq.toString(36)}`;
}

/**
 * §12.5：**废止静默裁剪**。
 *
 * 基线行为是「每话题最多 8 条、其余静默丢弃」——第九份失败原文会把第一份悄悄挤掉，
 * 用户没有放弃任何一份、也没有成功发送，可第一份就找不回了（复现确认）。
 *
 * 现在的口径：**不自动淘汰用户尚未处理的失败原文**。
 * 本函数保留名字（调用点不变）但实现改为「只去重、不裁剪」：
 * - 展示数量与保留数量分开（展示层默认显示较少 + 「查看其余」，隐藏 ≠ 删除）；
 * - 本机存储有配额限制时**如实告知**（写失败路径已处理），不用删除未处理内容来静默解决；
 * - 记录只在对应发送成功（_clearFailedSendsAccepted）或用户明确放弃后清理。
 */
const FAILED_SEND_TOPIC_LIMIT = 8;

function trimFailedSendsPerTopic(records: FailedSend[]): FailedSend[] {
  const seen = new Set<string>();
  const kept: FailedSend[] = [];
  for (const record of records) {
    // 相同 id 只保留最新的（不该出现；防御性去重，不做每话题数量裁剪）
    if (record.id && seen.has(record.id)) continue;
    if (record.id) seen.add(record.id);
    kept.push(record);
  }
  void FAILED_SEND_TOPIC_LIMIT;
  return kept;
}

/**
 * 失败原文的本机存储（契约 §11.4：必须经得起刷新与关闭重开）。
 *
 * 为什么不用聊天草稿的那套键：一条草稿键只能存一份正文，而失败原文与「用户后来
 * 输入的新文字」必须同时存在；用单个内存槽又会互相覆盖。这里按话题分组存**一组**
 * 失败事实（正文 + 原因 + 归属身份 + 时间），与草稿记录互不干扰。
 */
const FAILED_SEND_STORAGE_KEY = "qio.chat.failedSend.v1";

/** 存进本机的形状：在会话层形状上多带一条真实原因（界面刷新后仍要说清为什么没发出去） */
interface PersistedFailedSend extends FailedSend {
  error?: string | null;
}

interface FailedSendStorageState {
  version: 1;
  topics: Record<string, PersistedFailedSend[]>;
}

function resolveLocalStorage(): {
  storage: { getItem(key: string): string | null; setItem(key: string, value: string): void } | null;
  error?: string;
} {
  try {
    const backend = (globalThis as { localStorage?: { getItem(k: string): string | null; setItem(k: string, v: string): void } | null })
      .localStorage;
    if (!backend) return { storage: null, error: "当前环境没有本地存储，失败原文无法保存在本机" };
    return { storage: backend };
  } catch (err) {
    return { storage: null, error: "浏览器不允许使用本地存储：" + describeLocalError(err) };
  }
}

function describeLocalError(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  const text = String(err ?? "").trim();
  return text || "原因未知";
}

/** 归一化一条从本机读回来的失败记录；形状不对时返回 null（当作没有这条） */
function normalizePersistedFailedSend(raw: unknown): PersistedFailedSend | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  if (typeof record.text !== "string" || !record.text) return null;
  const topicId = typeof record.topicId === "string" && record.topicId ? record.topicId : null;
  return {
    id: typeof record.id === "string" && record.id ? record.id : mintFailedSendId(),
    draftId: typeof record.draftId === "string" && record.draftId ? record.draftId : undefined,
    topicId,
    text: record.text,
    draftSeq: typeof record.draftSeq === "number" && Number.isFinite(record.draftSeq) ? record.draftSeq : 0,
    /** M3：内容版本要一起过夜：刷新/关闭重开之后重发成功仍要按同一版本精确清理 */
    contentVersion:
      typeof record.contentVersion === "number" && Number.isFinite(record.contentVersion)
        ? record.contentVersion
        : 1,
    at: typeof record.at === "number" && Number.isFinite(record.at) ? record.at : 0,
    /** 请求身份要一起过夜：重开之后受理成功/查证命中仍要按它精确解除这条记录 */
    clientRequestId:
      typeof record.clientRequestId === "string" && record.clientRequestId
        ? record.clientRequestId
        : undefined,
    /**
     * 旧记录没有分类字段：按 `rejected` 对待 —— 界面只说「失败」，
     * 绝不替旧数据宣称「受理未知」（那会让用户接到一个不存在的查证入口）。
     */
    failure: record.failure === "unknown" ? "unknown" : "rejected",
    attachmentIds: readExplicitAttachmentIds(record.attachmentIds) ?? undefined,
    error: typeof record.error === "string" && record.error ? record.error : null,
  };
}

/** 会话层形状：本机记录多带一条真实原因，装回会话状态时去掉它（原因单独放 failedSendErrors） */
function asFailedSend(record: PersistedFailedSend): FailedSend {
  const { error, ...rest } = record;
  void error;
  return rest;
}

/**
 * 读回本机保存的全部失败原文。
 *
 * 读不出来（没有存储 / 内容损坏）时如实回报错误，**不假装恢复成功**；
 * 单条形状不对只丢那一条，不因为一条坏记录丢掉整份清单。
 */
function readFailedSendStateFromStorage(): { records: PersistedFailedSend[]; error: string | null } {
  const { storage, error } = resolveLocalStorage();
  if (!storage) return { records: [], error: error ?? null };
  let raw: string | null = null;
  try {
    raw = storage.getItem(FAILED_SEND_STORAGE_KEY);
  } catch (err) {
    return { records: [], error: "读不出本机保存的失败原文：" + describeLocalError(err) };
  }
  if (!raw) return { records: [], error: null };
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("不是对象");
    const topics = (parsed as { topics?: unknown }).topics;
    if (!topics || typeof topics !== "object" || Array.isArray(topics)) throw new Error("没有 topics");
    const records: PersistedFailedSend[] = [];
    for (const list of Object.values(topics as Record<string, unknown>)) {
      if (!Array.isArray(list)) continue;
      for (const item of list) {
        const record = normalizePersistedFailedSend(item);
        if (record) records.push(record);
      }
    }
    records.sort((a, b) => b.at - a.at);
    return { records, error: null };
  } catch (err) {
    return {
      records: [],
      error: "本机保存的失败原文读不出来，已按没有处理：" + describeLocalError(err),
    };
  }
}

/** 把失败原文写进本机；失败返回真实原因（调用方必须显示，不许静默） */
function writeFailedSendStateToStorage(
  records: FailedSend[],
  errors: Record<string, string>,
): { error: string | null } {
  const { storage, error } = resolveLocalStorage();
  if (!storage) return { error: error ?? "本地存储不可用，失败原文无法保存在本机" };
  const topics: Record<string, PersistedFailedSend[]> = {};
  for (const record of records) {
    const key = record.topicId ?? UNBOUND_DRAFT_ID;
    if (!topics[key]) topics[key] = [];
    // 原因跟着记录一起存：刷新后仍然要说清「为什么没发出去」，不能只剩一段文字
    topics[key].push({ ...record, error: record.id ? errors[record.id] ?? null : null });
  }
  // 没有待恢复原文时写入空清单：读回来等价于「从来没有过」，不留半条旧记录
  const payload: FailedSendStorageState = { version: 1, topics };
  try {
    storage.setItem(FAILED_SEND_STORAGE_KEY, JSON.stringify(payload));
    return { error: null };
  } catch (err) {
    return { error: "失败原文没有保存在本机：" + describeLocalError(err) };
  }
}

/**
 * 未决发送的本机存储（契约 C2 / F03）。
 *
 * 单独一个键：它存的是「这次请求到底有没有被受理还不知道」的**完整提交快照 +
 * 请求身份**，与「可恢复的失败原文」（qio.chat.failedSend.v1）语义不同，混存会让
 * 「未知受理」被当成「明确未受理」。关闭重开之后，用户仍然可以先查证、再用**同一个
 * 请求身份**重试，或明确放弃 —— 而不是被诱导换一个新身份重发。
 *
 * 这里**不做任何数量裁剪**：超过 50 条也全部保留（展示层分页）。本机配额不足时
 * 如实回报错误（writePendingSendStateToStorage 的 error），绝不靠丢用户数据解决。
 */
const PENDING_SEND_STORAGE_KEY = "qio.chat.pendingSend.v1";

interface PendingSendStorageState {
  version: 1;
  records: PendingSendRecord[];
}

/** 从任意形状里读出显式附件列表：缺字段 = 旧格式（用 null 表示「不知道」） */
function readExplicitAttachmentIds(raw: unknown): string[] | null {
  if (!Array.isArray(raw)) return null;
  return raw.map((id) => String(id)).filter(Boolean);
}

/**
 * 归一化一条从本机读回来的未决发送。
 *
 * 必须容得下旧格式：字段缺失时尽最大努力还原（原文 + 请求身份 + 话题），
 * 不能因为格式旧就把用户还没处理的未决事实丢掉。
 */
function normalizePendingSend(raw: unknown): PendingSendRecord | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const snapshotRaw =
    record.snapshot && typeof record.snapshot === "object" && !Array.isArray(record.snapshot)
      ? (record.snapshot as Record<string, unknown>)
      : record;
  const text =
    typeof snapshotRaw.text === "string"
      ? snapshotRaw.text
      : typeof record.message === "string"
        ? record.message
        : "";
  if (!text) return null;
  const clientRequestId =
    typeof snapshotRaw.clientRequestId === "string" && snapshotRaw.clientRequestId
      ? snapshotRaw.clientRequestId
      : typeof record.clientRequestId === "string"
        ? record.clientRequestId
        : "";
  if (!clientRequestId) return null;
  /** 请求语义里的话题：`null` 是合法值（未绑定发送），必须与「字段缺失」区分开 */
  const requestTopicId =
    snapshotRaw.topicId === null
      ? null
      : typeof snapshotRaw.topicId === "string"
        ? snapshotRaw.topicId
        : null;
  /** 归属话题（界面按它归到哪个话题）；旧格式没有这个字段时退化为请求话题 */
  const placementTopicId =
    record.topicId === null
      ? null
      : typeof record.topicId === "string"
        ? record.topicId
        : requestTopicId;
  const explicit = readExplicitAttachmentIds(snapshotRaw.attachmentIds ?? record.attachmentIds);
  const capturedAt =
    typeof snapshotRaw.capturedAt === "number" && Number.isFinite(snapshotRaw.capturedAt)
      ? snapshotRaw.capturedAt
      : typeof record.createdAt === "number" && Number.isFinite(record.createdAt)
        ? record.createdAt
        : Date.now();
  const state = record.state === "pending" ? "pending" : "needs-confirm";
  const createdAt =
    typeof record.createdAt === "number" && Number.isFinite(record.createdAt) ? record.createdAt : capturedAt;
  const updatedAt =
    typeof record.updatedAt === "number" && Number.isFinite(record.updatedAt) ? record.updatedAt : createdAt;
  const continuationRaw =
    snapshotRaw.continuation && typeof snapshotRaw.continuation === "object"
      ? (snapshotRaw.continuation as Record<string, unknown>)
      : null;
  return {
    id: typeof record.id === "string" && record.id ? record.id : clientRequestId,
    clientRequestId,
    topicId: placementTopicId,
    snapshot: {
      text,
      topicId: requestTopicId,
      attachmentIds: explicit ?? [],
      attachmentsExplicit: true,
      clientRequestId,
      retryOfTurnId:
        typeof snapshotRaw.retryOfTurnId === "string" ? snapshotRaw.retryOfTurnId : null,
      continuation: continuationRaw
        ? {
            topicId:
              typeof continuationRaw.topicId === "string"
                ? continuationRaw.topicId
                : requestTopicId,
            fragmentId:
              typeof continuationRaw.fragmentId === "string" ? continuationRaw.fragmentId : null,
            intentId: typeof continuationRaw.intentId === "string" ? continuationRaw.intentId : null,
            topicName:
              typeof continuationRaw.topicName === "string" ? continuationRaw.topicName : null,
            capturedAt:
              typeof continuationRaw.capturedAt === "number" &&
              Number.isFinite(continuationRaw.capturedAt)
                ? continuationRaw.capturedAt
                : capturedAt,
          }
        : null,
      queued: record.queued === true,
      capturedAt,
    },
    state,
    lastError: typeof record.lastError === "string" && record.lastError ? record.lastError : null,
    lastCheck: typeof record.lastCheck === "string" && record.lastCheck ? record.lastCheck : null,
    createdAt,
    updatedAt,
  };
}

function readPendingSendStateFromStorage(): { records: PendingSendRecord[]; error: string | null } {
  const { storage, error } = resolveLocalStorage();
  if (!storage) return { records: [], error: error ?? null };
  let raw: string | null = null;
  try {
    raw = storage.getItem(PENDING_SEND_STORAGE_KEY);
  } catch (err) {
    return { records: [], error: "读不出本机保存的未决发送：" + describeLocalError(err) };
  }
  if (!raw) return { records: [], error: null };
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("不是对象");
    const listed = (parsed as { records?: unknown }).records;
    if (!Array.isArray(listed)) throw new Error("没有 records");
    const records: PendingSendRecord[] = [];
    for (const item of listed) {
      const record = normalizePendingSend(item);
      if (record) records.push(record);
    }
    records.sort((a, b) => a.createdAt - b.createdAt);
    return { records, error: null };
  } catch (err) {
    return {
      records: [],
      error: "本机保存的未决发送读不出来，已按没有处理：" + describeLocalError(err),
    };
  }
}

/** 把未决发送写进本机；失败返回真实原因（调用方必须如实显示，不许静默） */
function writePendingSendStateToStorage(records: PendingSendRecord[]): { error: string | null } {
  const { storage, error } = resolveLocalStorage();
  if (!storage) return { error: error ?? "本地存储不可用，未决发送无法保存在本机" };
  const payload: PendingSendStorageState = { version: 1, records };
  try {
    storage.setItem(PENDING_SEND_STORAGE_KEY, JSON.stringify(payload));
    return { error: null };
  } catch (err) {
    return { error: "未决发送没有保存在本机：" + describeLocalError(err) };
  }
}

/**
 * 「被让位的既有草稿」的本机存储（契约 M3 / 反例 11a）。
 *
 * 与聊天草稿的键分开：一条草稿键只能存一份正文，而被让位的那份必须与
 * 「用户当前正在编辑的新输入」同时存在。读不出来时如实回报，不假装没这回事。
 */
const CHAT_DISPLACED_STORAGE_KEY = "qio.chat.draftDisplaced.v1";

interface DisplacedStorageState {
  version: 1;
  records: DisplacedChatDraft[];
}

/** 被让位草稿自己的 id */
function mintDisplacedDraftId(): string {
  sendIdentitySeq += 1;
  return `displaced_${Date.now().toString(36)}_${sendIdentitySeq.toString(36)}`;
}

function normalizeDisplacedDraft(raw: unknown): DisplacedChatDraft | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  if (typeof record.text !== "string" || !record.text) return null;
  return {
    id: typeof record.id === "string" && record.id ? record.id : mintDisplacedDraftId(),
    topicId: typeof record.topicId === "string" && record.topicId ? record.topicId : null,
    key: typeof record.key === "string" ? record.key : "",
    text: record.text,
    seq: typeof record.seq === "number" && Number.isFinite(record.seq) ? record.seq : 0,
    at: typeof record.at === "number" && Number.isFinite(record.at) ? record.at : 0,
  };
}

/** 读回被让位的既有草稿；读不出来（没有存储 / 内容损坏）时如实回报错误 */
function readDisplacedDrafts(): { records: DisplacedChatDraft[]; error: string | null } {
  const { storage, error } = resolveLocalStorage();
  if (!storage) return { records: [], error: error ?? null };
  let raw: string | null = null;
  try {
    raw = storage.getItem(CHAT_DISPLACED_STORAGE_KEY);
  } catch (err) {
    return { records: [], error: "读不出本机保存的既有草稿：" + describeLocalError(err) };
  }
  if (!raw) return { records: [], error: null };
  try {
    const parsed = JSON.parse(raw) as { records?: unknown };
    const list = Array.isArray(parsed?.records) ? parsed.records : [];
    const records: DisplacedChatDraft[] = [];
    for (const item of list) {
      const record = normalizeDisplacedDraft(item);
      if (record) records.push(record);
    }
    records.sort((a, b) => b.at - a.at);
    return { records, error: null };
  } catch (err) {
    return { records: [], error: "本机保存的既有草稿读不出来：" + describeLocalError(err) };
  }
}

/** 把被让位的既有草稿写进本机；失败返回真实原因（调用方必须显示，不许静默） */
function writeDisplacedDrafts(records: DisplacedChatDraft[]): { error: string | null } {
  const { storage, error } = resolveLocalStorage();
  if (!storage) return { error: error ?? "本地存储不可用，被让位的既有草稿无法保存在本机" };
  const payload: DisplacedStorageState = { version: 1, records };
  try {
    storage.setItem(CHAT_DISPLACED_STORAGE_KEY, JSON.stringify(payload));
    return { error: null };
  } catch (err) {
    return { error: "被让位的既有草稿没有保存在本机：" + describeLocalError(err) };
  }
}

/** 保存器需要的最小 store 形状（只管草稿与本机存储状态，不碰会话的网络能力） */
interface SessionDraftHost {
  draft: string;
  currentTopicId: string | null;
  draftSaveStatus: "idle" | "saving" | "saved" | "error";
  draftSaveError: string | null;
  /** 反例 11a：首次话题迁移发现「未绑定新输入 + 目标话题既有草稿」时登记被让位的那份 */
  _registerDisplacedChatDraft?(entry: {
    topicId: string | null;
    key: string;
    text: string;
    seq: number;
  }): void;
  /**
   * 话题申请批准后的一次性草稿跟随标记（session._topicDraftFollow）。
   * F12：只由**权威成功结果**（ANCHOR origin=topic_operation + operation 匹配）驱动；
   * 普通话题变化（bind）不再消费它，也不再有 targetTopicId=null 的通配。
   */
  _topicDraftFollow?: TopicDraftFollow | null;
}

/** 话题 → 存储键；话题还没确定（currentTopicId 为 null）时用占位键，等话题确定后迁移。 */
function chatDraftKeyFor(topicId: string | null): string {
  return draftStorageKey("chat", topicId || UNBOUND_DRAFT_ID);
}

function createChatDraftKeeper(host: SessionDraftHost) {
  const scope = effectScope();
  /** 防抖计时器（null = 没有待写内容） */
  let timer: ReturnType<typeof setTimeout> | null = null;
  /** 当前草稿绑定的存储键（始终有效：话题未知时是占位键） */
  let key = chatDraftKeyFor(host.currentTopicId);
  /** 本保存器上单调递增的写入序号：迟到的写入用它判断自己是否已经过期 */
  let seq = 0;
  /** 当前键上最后一次**成功写进存储**的正文（null = 存储里还没有记录） */
  let savedText: string | null = null;
  /** 正在把存储内容装回输入框：这次赋值不算用户输入，不该再写一次 */
  let loadingStored = false;
  /**
   * 已经发出、还在等受理结果的原文（契约 §10.1）。
   *
   * 每条记的是「身份 + 现在的键 + 版本 + 原文」：在拿到回执之前，清空输入框
   * （或切话题时的落盘）都不许把这条原文删掉。用列表而不是单个位置：
   * 排队发送时确实可能有两条同时在飞。
   * 话题迁移会改这里的 key（契约 §11.5），受理成功时按这里的**新位置**清理。
   */
  const inFlightSends: SendAttribution[] = [];

/**
 * §12.3：发送归属的话题信息，与「草稿保护是否仍有效」**分生命周期**。
 *
 * inFlightSends 登记的是保护本身：用户在发送期间写了新内容时保护解除（splice），那份登记会被清掉；
 * 但「这次发送属于哪个话题」是一份独立事实，随迁移更新，失败时仍要用它。
 */
const sendTopicByDraftId = new Map<string, string | null>();
  /**
   * 存储键 → 话题（契约 §11.5）。
   *
   * 失败事实要记在「被发送的文字现在属于哪个话题」上：未绑定话题时点击发送、
   * 服务器随后绑定真实话题的情况下，只按点击那一刻的 null 记，就会让恢复入口
   * 在真正的话题里找不到。
   */
  const keyTopics = new Map<string, string | null>();
  keyTopics.set(key, host.currentTopicId);
  /** 点击发送那一刻记下的归属；send() 消费它，消费后即失效 */
  let pendingAttribution: SendAttribution | null = null;
  /**
   * R16：跟随武装期间暂时抑制「话题变化 → bind 切换草稿键」。
   *
   * 快照先于操作结果到达时，位置视图可能已经切到目标话题；如果按普通导航规则 bind，
   * 等待期间的正文会从输入框消失（即使落盘还在），违反 §7.3/§14.8 的「不从输入框
   * 消失、不覆盖等待期编辑」。抑制期间只记住待绑定的话题，跟随被消费/清除后再绑定。
   */
  let followBindHeld = false;
  let followBindTarget: string | null | undefined = undefined;
  /**
   * 反例 10：按存储键保留「还没持久化成功」的内存候选。
   *
   * 写入失败时文字只在内存里（host.draft 与失败状态）；一旦切话题，host.draft 会被
   * 新话题的草稿覆盖，磁盘上留下的又是这个键的**旧稿** —— 切回来就看到旧稿，
   * 新输入凭空消失。所以这里按键存住那份候选：回到这个键时以它为准，并恢复真实失败状态。
   * 写入成功（或本机记录被删掉）后清掉它。
   */
  interface MemoryDraftCandidate {
    text: string;
    seq: number;
    status: "saving" | "error";
    error: string | null;
  }
  const memoryCandidates = new Map<string, MemoryDraftCandidate>();
  /**
   * 反例 11(b)：迁移到目标键失败时，源键必须留到**目标确实保存成功之后**再按版本清理。
   * 这里记下源记录的版本；后续任何一次成功写入都会尝试补做这次清理。
   */
  let pendingSourceCleanup: { key: string; text: string; seq: number } | null = null;
  /**
   * 反例 14：当前输入框内容是不是**从本机存储装回来的**（而不是用户手打）。
   * 只有装回来的原文才配称为「恢复原文后发送」，重建重发关联时用它避免把
   * 「手打一串一模一样的话」也当成重发。
   */
  let draftFromStorage = false;

  function setStatus(status: SessionDraftHost["draftSaveStatus"], error: string | null): void {
    host.draftSaveStatus = status;
    host.draftSaveError = error;
  }

  /**
   * M2 / 反例 13：底层删除（drafts.removeDraft）必须返回真实结果，调用方全部消费它。
   *
   * 口径（与 drafts.ts 的新接口一致）：
   * - reason === "storage-failure" 才算**真失败**：要保留待处理状态、显示真实原因、可重试；
   * - "version-guard" 是有意保留（版本更高，不许删），静默；
   * - "missing-record" 本来就什么都没有（ok=true）。
   *
   * 兼容性：本分支上 drafts.removeDraft 还是旧签名（void）时拿不到结果对象，
   * 按「本来就没有这条记录」处理；A2 的新签名合并后同一个调用点直接拿到真实结果。
   */
  interface DraftRemoveOutcome {
    ok: boolean;
    removed: boolean;
    reason?: "missing-record" | "version-guard" | "storage-failure";
    error?: string;
  }
  function draftRemoveOutcome(result: unknown): DraftRemoveOutcome {
    if (result && typeof result === "object") return result as DraftRemoveOutcome;
    return { ok: true, removed: false, reason: "missing-record" };
  }

  function cancelTimer(): void {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
  }

  /**
   * 真正写一次存储。atSeq 对应这次写入的内容：如果期间又有了更新的输入
   * （seq 已经往前走），这次写入整段丢弃 —— 旧内容不许覆盖新内容。
   *
   * 返回「这段内容是否确实已经在存储里」：迁移（bind）据此决定要不要清理源副本
   * （反例 11b），候选登记（反例 10）也在这里维护。
   */
  function commit(atSeq: number, atKey: string, text: string): boolean {
    // 已经有更新的写入在排队：这次整段丢弃，状态由那次写入决定
    if (isStaleReceipt(atSeq, seq)) return false;
    if (atKey !== key) {
      // 防抖期间话题被换掉：这段内容属于旧键，不能写进新键。
      // 但也不能把状态永远停在「保存中」——按当前键重新安排一次保存。
      armTimer();
      return false;
    }
    /**
     * 正在等受理结果的原文：清空输入框（或切话题落盘）不许把它删掉（契约 §10.1）。
     * 用户在发送期间写下了更新的内容时，保护自动结束 —— 那条原文仍在失败记录里，
     * 不会因为这里放手而丢。
     */
    const held = inFlightSends.find((item) => item.key === atKey);
    if (held) {
      if (isBlankText(text)) {
        // 原文还压在存储里：这一小段没有待保存的内容，状态别停在「保存中」
        if (isBlankText(host.draft)) setStatus("idle", null);
        return true;
      }
      if (atSeq > held.draftSeq) {
        for (let i = inFlightSends.length - 1; i >= 0; i -= 1) {
          if (inFlightSends[i].key === atKey && inFlightSends[i].draftSeq < atSeq) {
            /**
             * 保护解除（用户在发送期间写下了更新内容，契约 §10.1）。
             * §12.3：这条发送的**归属话题**不随保护一起消失 —— 单独记在 sendTopicByDraftId 里，
             * 失败的归属解析仍要用它。
             */
            const removed = inFlightSends.splice(i, 1)[0];
            if (removed) sendTopicByDraftId.set(removed.draftId, removed.topicId);
          }
        }
      }
    }
    if (isBlankText(text)) {
      // 空草稿就是「没有草稿」：删掉记录，不留一条看着像有草稿的空记录
      const removal = draftRemoveOutcome(removeDraft(atKey));
      if (removal.reason === "storage-failure") {
        /**
         * 反例 13：本机删除失败必须如实说，**不许**显示 idle / 已完成。
         * 内存里的内容不假装删掉，重试入口是 retryDraftSave（只重写本机，不发送）。
         * 反例 10：清空失败也要按话题留住「用户想清空」这份意图，切回这个话题时别让
         * 磁盘上的旧记录复活成当前草稿。
         */
        setStatus("error", removal.error ?? "这段草稿没有从本机删除（原因未知）");
        memoryCandidates.set(atKey, {
          text: "",
          seq: atSeq,
          status: "error",
          error: removal.error ?? "这段草稿没有从本机删除（原因未知）",
        });
        return false;
      }
      memoryCandidates.delete(atKey);
      /**
       * 反例 14：输入框被清空 —— 那份「恢复原文后发送」的关联随之取消
       * （用户不再是要把这条失败原文发出去）。
       */
      disarmResend();
      savedText = null;
      setStatus("idle", null);
      flushPendingSourceCleanup();
      return true;
    }
    const result = writeDraft(atKey, text, atSeq);
    if (result.ok) {
      memoryCandidates.delete(atKey);
      savedText = text;
      setStatus("saved", null);
      flushPendingSourceCleanup();
      return true;
    }
    // 保存失败：内存里的文字一个字都不动，状态如实说失败（绝不说「已保存」）
    const reason = result.error ?? "草稿没有保存成功（原因未知）";
    memoryCandidates.set(atKey, { text, seq: atSeq, status: "error", error: reason });
    setStatus("error", reason);
    return false;
  }

  /**
   * 反例 11(b)：目标键确实保存成功之后，按版本清理迁移前的源副本。
   *
   * 只清「还是当时那一版」的源记录：源在本机已经被用户或新内容改写时不动它
   * （清理旧稿不许误删后来的输入）。删不掉（本机存储失败）就留着，等下次成功写入再补。
   */
  function flushPendingSourceCleanup(): void {
    const pending = pendingSourceCleanup;
    if (!pending) return;
    const stored = readDraft(pending.key);
    if (!stored) {
      pendingSourceCleanup = null;
      return;
    }
    if (stored.seq !== pending.seq || stored.text !== pending.text) {
      pendingSourceCleanup = null;
      return;
    }
    const removal = draftRemoveOutcome(removeDraft(pending.key));
    if (removal.reason === "storage-failure") return;
    pendingSourceCleanup = null;
  }

  /** 记下「输入变了」，等防抖到点再写 */
  function armTimer(): void {
    seq += 1;
    const atSeq = seq;
    const atKey = key;
    cancelTimer();
    setStatus("saving", null);
    timer = setTimeout(() => {
      timer = null;
      commit(atSeq, atKey, host.draft);
    }, CHAT_DRAFT_DEBOUNCE_MS);
  }

  /**
   * 把存储里的草稿装回输入框（这次赋值不是用户输入，不该触发保存）。
   * `fromStorage` 标记这次内容确实来自本机存储（反例 14：重建重发关联时只看这种输入）。
   */
  function loadInto(text: string, fromStorage = false): void {
    loadingStored = true;
    draftFromStorage = fromStorage && !isBlankText(text);
    try {
      host.draft = text;
    } finally {
      loadingStored = false;
    }
  }

  /**
   * 首次绑定：把当前键上**已经存好**的草稿装回输入框（刷新 / 关闭重开后的恢复）。
   *
   * 为什么单独做这一步：话题没有变化时 bind() 不会被调用（例如整个会话里
   * currentTopicId 一直是 null，草稿存在占位键上），只等 bind 就永远恢复不出来。
   */
  function restore(): void {
    if (!isBlankText(host.draft)) return; // 用户已经在输入了：绝不覆盖
    const stored = readDraft(key);
    if (!stored || !stored.text) return;
    savedText = stored.text;
    seq = stored.seq;
    loadInto(stored.text, true);
    setStatus("saved", null);
  }

  /** 输入变化（由 watch 调用） */
  function onDraftChanged(): void {
    if (loadingStored) return;
    /** 用户自己动了输入框：这段内容不再算「从本机装回来的恢复原文」（反例 14） */
    draftFromStorage = false;
    armTimer();
  }

  /** 立即落盘（不等防抖）：离开编辑器 / 页面隐藏 / 切换话题之前用 */
  function flushNow(): void {
    cancelTimer();
    if (host.draft === savedText) return;
    seq += 1;
    commit(seq, key, host.draft);
  }

  /**
   * 话题变了：先把旧键落盘，再装载新键的草稿。
   *
   * 话题还没确定时（占位键）写的字会跟着用户进入这个话题 —— 既不丢，
   * 也不会被搬到用户后来切换到的**别的**话题。
   */
  function bind(topicId: string | null): void {
    /**
     * R16：跟随武装期间抑制普通 bind 切换（等待正文不从输入框消失）。
     * 记住待绑定话题，跟随被消费/清除后由 releaseFollowBindHold() 补做一次。
     */
    if (followBindHeld) {
      followBindTarget = topicId;
      return;
    }
    const nextKey = chatDraftKeyFor(topicId);
    if (nextKey === key) return;
    const previousKey = key;
    const previousUnbound = previousKey === chatDraftKeyFor(null);
    const buffer = host.draft;
    /**
     * F12：话题申请批准后的草稿跟随**不在 bind 里消费** —— 只有本次操作的权威成功
     * 结果（ANCHOR origin=topic_operation + operation 匹配）才允许迁移一次。
     * 普通话题变化（手动导航 / 重复 / 乱序事件）按既有规则各存各的草稿，不搬文字。
     */
    flushNow();
    /**
     * 反例 03 / 14：话题变了，指向旧话题的显式重发关联一并失效
     * （老关联不许套用到新话题里后来手打的相同文字上）。重开/恢复所需的关联
     * 由会话层在 bind 之后按「从本机装回来的原文」重新建立。
     */
    disarmResend();
    const stored = readDraft(nextKey);
    const candidate = memoryCandidates.get(nextKey);
    const carry = previousUnbound
      ? (isBlankText(buffer) ? (readDraft(previousKey)?.text ?? "") : buffer)
      : "";
    /**
     * 这次迁移搬的是不是「已经点过发送、还在等回执」的那一份原文（契约 §11.5）。
     *
     * 是同一份的话**版本号保持不变**，并把在飞的归属改指向新键：受理成功时按身份
     * 找到新位置清理它。若这里给它换一个新版本号，回执就会以为存储里是「用户后来
     * 写的新内容」而不敢清理，已经发出去的文字会重新回到输入框 —— 那正是要修的缺陷。
     */
    const movedSends =
      previousUnbound && !isBlankText(carry)
        ? inFlightSends.filter(
            (item) =>
              item.key === previousKey && normalizeSendText(item.text) === normalizeSendText(carry),
          )
        : [];
    const movedVersion = movedSends.reduce((max, item) => Math.max(max, item.draftSeq), 0);
    key = nextKey;
    keyTopics.set(nextKey, topicId);
    savedText = stored ? stored.text : null;
    // 序号只增不减：迟到的写入回执必须能被判定为「已过期」
    seq = Math.max(seq, stored?.seq ?? 0, movedVersion, candidate?.seq ?? 0);
    /**
     * 反例 10：这个键上还有「没写成功」的内存候选时以它为准 ——
     * 磁盘上那份正是被它顶掉的旧稿，不能拿旧的盖掉用户后来的输入。
     */
    const useCandidate = Boolean(candidate && (!stored || candidate.seq >= stored.seq));
    // 用户刚打的字比存储里的旧草稿新：以用户输入为准，不拿旧稿盖掉它
    const text = !isBlankText(carry)
      ? carry
      : useCandidate && candidate
        ? candidate.text
        : stored
          ? stored.text
          : "";
    loadInto(text, isBlankText(carry) && !useCandidate && Boolean(stored?.text));
    if (useCandidate && candidate) {
      // 候选还没写成功：它当时的保存状态（含真实失败原因）一起带回来
      setStatus(candidate.status === "error" ? "error" : "saving", candidate.error);
    } else if (stored && stored.text) {
      // 从存储里读回来的草稿：它本来就是保存好的，状态如实说「已保存」
      setStatus("saved", null);
    }
    /**
     * M3 / 反例 04：话题绑定后，**这次发送**（点击时话题还没确定、此刻仍未定论）稳定归属真实话题。
     *
     * 归属与「输入框保护」分生命周期：用户在占位键上打下新稿、保护已经解除之后，
     * 这次发送的归属仍要在绑定时更新 —— 否则它失败时会停在 null，回到真实话题就找不回。
     * 只搬运「仍然没有归属」的这次发送，**不**把历史失败记录无条件搬到任意新话题。
     */
    if (previousUnbound && topicId) {
      for (const item of inFlightSends) {
        if (item.topicId === null) item.topicId = topicId;
      }
      sendTopicByDraftId.forEach((topic, draftId) => {
        if (topic === null) sendTopicByDraftId.set(draftId, topicId);
      });
    }
    /**
     * §12.3：归属话题在**迁移那一刻**就稳定为真实话题 —— 不依赖后续写入是否成功、
     * 也不依赖「迁移的内容恰好和存储里已有的相同」这些巧合。
     * 失败记录的话题从归属自己身上拿，不再看用户此刻在哪个话题。
     */
    if (previousUnbound && !isBlankText(carry)) {
      for (const item of movedSends) {
        item.key = nextKey;
        if (item.topicId === null) item.topicId = topicId;
      }
    }
    /**
     * 反例 11a：未绑定新输入要进入这个话题，而话题里已经有一份**不同**的草稿 ——
     * 两份都保留：既有那份原样登记为「被让位草稿」（并写进本机），当前编辑的仍是
     * 用户刚输入的新稿。不拼接、不自动发送、也不静默覆盖。
     */
    if (
      previousUnbound &&
      !isBlankText(carry) &&
      stored &&
      !isBlankText(stored.text) &&
      normalizeSendText(stored.text) !== normalizeSendText(carry)
    ) {
      host._registerDisplacedChatDraft?.({
        topicId,
        key: nextKey,
        text: stored.text,
        seq: stored.seq,
      });
    }
    /** 这段迁移内容是否**确实**已经落在目标键上（反例 11b 的清理前提） */
    let carrySaved = isBlankText(carry) || carry === savedText;
    if (!isBlankText(carry) && carry !== savedText) {
      if (movedSends.length > 0) {
        // 同一个版本换了话题位置：按原版本写入，并把在飞的归属指向新键
        const result = writeDraft(nextKey, carry, movedVersion);
        if (result.ok) {
          savedText = carry;
          memoryCandidates.delete(nextKey);
          for (const item of movedSends) item.key = nextKey;
          carrySaved = true;
        } else {
          const reason = result.error ?? "草稿没有保存成功（原因未知）";
          memoryCandidates.set(nextKey, {
            text: carry,
            seq: movedVersion,
            status: "error",
            error: reason,
          });
          setStatus("error", reason);
          carrySaved = false;
        }
      } else {
        seq += 1;
        carrySaved = commit(seq, nextKey, carry);
      }
    }
    if (previousUnbound) {
      const source = readDraft(previousKey);
      if (!carrySaved) {
        /**
         * 反例 11(b)：目标还没确实保存成功 —— 源副本必须留着（否则两边都没有了）。
         * 记下它当时的版本：目标补写成功后按版本清理，只清那一版。
         */
        if (source && !isBlankText(source.text)) {
          pendingSourceCleanup = { key: previousKey, text: source.text, seq: source.seq };
        }
      } else {
        /**
         * 反例 13 / M2：源键只在**目标确实写成功之后**清理，且删除结果要消费：
         * 删不掉时未绑定副本还在本机，必须如实说，不许静默当完成。
         */
        const removal = draftRemoveOutcome(removeDraft(previousKey));
        if (removal.reason === "storage-failure") {
          setStatus("error", removal.error ?? "未绑定位置的旧草稿没有从本机删除（原因未知）");
        }
      }
    }
    // 存储不可用要立刻说清，而不是等用户打了字再发现
    const available = draftStorageAvailable();
    if (!available.ok) setStatus("error", available.error ?? "本地存储不可用，草稿无法保存");
  }

  /**
   * F12：把等待期间的草稿迁移到本次话题操作的**真实目标话题**。
   *
   * 只由权威成功结果（ANCHOR origin=topic_operation + operation 匹配）调用；
   * 只搬运输入框里**仍是武装时那一份**的草稿（版本 + 正文复核在调用方与这里各一次）。
   * 目标已有不同草稿时沿用既有保护：登记为「被让位草稿」并写进本机，不静默覆盖；
   * 不发送、不改归属之外的任何状态，迁移失败时原文仍留在原话题。
   */
  function migrateFollowedDraft(input: {
    topicId: string;
    expectedText: string;
    expectedSeq: number;
  }): { moved: boolean; reason: string } {
    const topicId = String(input.topicId ?? "").trim();
    if (!topicId) return { moved: false, reason: "no_target" };
    if (seq !== input.expectedSeq) return { moved: false, reason: "draft_version_changed" };
    const text = String(host.draft ?? "");
    if (isBlankText(text)) return { moved: false, reason: "draft_blank" };
    if (text !== input.expectedText) return { moved: false, reason: "draft_text_changed" };
    const nextKey = chatDraftKeyFor(topicId);
    if (nextKey === key) return { moved: false, reason: "already_there" };
    const previousKey = key;
    cancelTimer();
    // 旧键先落盘：即使迁移失败，原文也还在原话题（不双输）
    flushNow();
    disarmResend();
    const stored = readDraft(nextKey);
    const candidate = memoryCandidates.get(nextKey);
    if (
      stored &&
      !isBlankText(stored.text) &&
      normalizeSendText(stored.text) !== normalizeSendText(text)
    ) {
      host._registerDisplacedChatDraft?.({
        topicId,
        key: nextKey,
        text: stored.text,
        seq: stored.seq,
      });
    }
    key = nextKey;
    keyTopics.set(nextKey, topicId);
    savedText = stored ? stored.text : null;
    seq = Math.max(seq, stored?.seq ?? 0, candidate?.seq ?? 0);
    seq += 1;
    const saved = commit(seq, nextKey, text);
    if (!saved) {
      const source = readDraft(previousKey);
      if (source && !isBlankText(source.text)) {
        pendingSourceCleanup = { key: previousKey, text: source.text, seq: source.seq };
      }
      return { moved: true, reason: "target_save_failed" };
    }
    // 目标确实保存成功：按版本清理原话题的副本（删不掉如实说，不静默当完成）
    const removal = draftRemoveOutcome(removeDraft(previousKey));
    if (removal.reason === "storage-failure") {
      setStatus("error", removal.error ?? "原话题的旧草稿没有从本机删除（原因未知）");
    }
    const available = draftStorageAvailable();
    if (!available.ok) setStatus("error", available.error ?? "本地存储不可用，草稿无法保存");
    return { moved: true, reason: "" };
  }

  /**
   * R16：从**原话题已落盘的副本**迁移一次草稿（视图已被快照切换、输入框由抑制保护）。
   *
   * 只搬运「仍是武装时那一份」的草稿；目标已有不同草稿沿用既有保护（登记为被让位
   * 草稿，不静默覆盖）；成功后删除原话题副本；不发送、不改归属之外的任何状态。
   */
  function migrateFollowedDraftFromStored(input: {
    fromTopicId: string;
    targetTopicId: string;
    expectedText: string;
    expectedSeq: number;
  }): { moved: boolean; reason: string } {
    const sourceKey = chatDraftKeyFor(input.fromTopicId);
    const targetKey = chatDraftKeyFor(input.targetTopicId);
    if (sourceKey === targetKey) return { moved: false, reason: "already_there" };
    const source = readDraft(sourceKey);
    if (!source || isBlankText(source.text)) return { moved: false, reason: "draft_blank" };
    if (source.seq !== input.expectedSeq || source.text !== input.expectedText) {
      return { moved: false, reason: "draft_version_changed" };
    }
    const sourceText = source.text;
    const sourceSeq = source.seq;
    const targetStored = readDraft(targetKey);
    const targetCandidate = memoryCandidates.get(targetKey);
    if (
      targetStored &&
      !isBlankText(targetStored.text) &&
      normalizeSendText(targetStored.text) !== normalizeSendText(sourceText)
    ) {
      host._registerDisplacedChatDraft?.({
        topicId: input.targetTopicId,
        key: targetKey,
        text: targetStored.text,
        seq: targetStored.seq,
      });
    }
    if (targetKey === key) {
      cancelTimer();
      seq = Math.max(seq, targetStored?.seq ?? 0, targetCandidate?.seq ?? 0, sourceSeq);
      seq += 1;
      const saved = commit(seq, key, sourceText);
      if (!saved) return { moved: false, reason: "target_save_failed" };
      loadInto(sourceText);
      const removal = draftRemoveOutcome(removeDraft(sourceKey));
      if (removal.reason === "storage-failure") {
        setStatus("error", removal.error ?? "原话题的旧草稿没有从本机删除（原因未知）");
      }
      return { moved: true, reason: "" };
    }
    const targetSeq = Math.max(seq, targetStored?.seq ?? 0, targetCandidate?.seq ?? 0, sourceSeq) + 1;
    const result = writeDraft(targetKey, sourceText, targetSeq);
    if (!result.ok) {
      return { moved: false, reason: "target_save_failed" };
    }
    memoryCandidates.delete(targetKey);
    const removal = draftRemoveOutcome(removeDraft(sourceKey));
    if (removal.reason === "storage-failure") {
      setStatus("error", removal.error ?? "原话题的旧草稿没有从本机删除（原因未知）");
    }
    return { moved: true, reason: "" };
  }

  /**
   * R16：跟随武装期间抑制普通 bind 切换（可重复调用；只置位）。
   */
  function holdFollowBind(): void {
    followBindHeld = true;
  }

  /** R16：解除抑制并补做一次普通绑定（跟随被消费/清除时调用）。 */
  function releaseFollowBindHold(): boolean {
    if (!followBindHeld) return false;
    followBindHeld = false;
    const target = followBindTarget ?? host.currentTopicId;
    followBindTarget = undefined;
    bind(target);
    return true;
  }

  function isFollowBindHeld(): boolean {
    return followBindHeld;
  }

  /**
   * §12.4 / M3：「找回失败原文后主动重发」的显式关联。
   *
   * 它记的是「哪一条**失败记录**的**哪一版正文**、在**哪个话题**里」被放回了输入框：
   * 光有身份（draftId）不够 —— 切话题、互换都会让旧关联套到别的发送或别的正文上
   * （反例 02 / 03）。命中时那次发送沿用记录的身份与内容版本；用过后一次性失效。
   * 手动敲同样的一段字不会置位，因此不会命中。
   */
  interface ArmedResend {
    /** 失败记录的 recordId（没有 id 的旧格式记录为 null：成功时不做身份匹配） */
    recordId: string | null;
    /** 那条失败记录的发送身份（可复用到这次重发） */
    draftId: string | null;
    /** 关联建立时记录所属的话题 */
    topicId: string | null;
    /** 关联建立时记录正文的内容版本 */
    contentVersion: number;
    /** 关联建立时记录里的正文 */
    text: string;
  }
  let armedResend: ArmedResend | null = null;
  function armResendOf(link: ArmedResend): void {
    armedResend = { ...link };
  }
  /**
   * 解除显式重发关联。
   * 不传 recordId 时解除全部（话题迁移等全局变化）；传了就只解除指向那条记录的关联
   * （记录被互换改写了正文、被用户放弃、或已经成功发出去了）。
   */
  function disarmResend(recordId?: string | null): void {
    if (!armedResend) return;
    if (!recordId || armedResend.recordId === recordId) armedResend = null;
  }

  /** 记下「点击发送」那一刻的归属（身份、话题、原文、草稿版本、存储键） */
  function captureAttribution(): SendAttribution {
    const armed = armedResend;
    armedResend = null;
    /**
     * M3：显式关联必须同时约束**话题、记录与内容版本**，并且这次真的发了字。
     *
     * - 切到别的话题后手动输入相同文字不会命中（反例 03：bind 时关联已解除 + 话题校验）；
     * - 记录被互换改写（版本变了）之后，旧关联的版本对不上，成功时清不掉它（反例 02）；
     * - 用户在**同一话题**里对恢复出来的原文做了编辑仍然算这次重发（「编辑后发送」），
     *   所以这里不按正文逐字比对 —— 手打一串相同文字不会命中，是因为它没有建立过关联。
     */
    const link =
      armed && armed.topicId === host.currentTopicId && !isBlankText(host.draft) ? armed : null;
    return {
      draftId: link?.draftId ?? mintSendIdentity(),
      contentVersion: link ? link.contentVersion : 1,
      resendOf: link ? link.recordId : null,
      topicId: host.currentTopicId,
      text: host.draft,
      draftSeq: seq,
      key,
      at: Date.now(),
      recorded: true,
    };
  }

  /** 点击发送时调用：把归属记住，等 send() 来取（请求必须用它） */
  function recordAttribution(): SendAttribution {
    const at = captureAttribution();
    pendingAttribution = at;
    return at;
  }

  /**
   * send() 取用点击时记下的归属。
   *
   * 只有文字确实对得上才认这份记录（对不上说明它不是这次发送的）。
   * 没有记录时用当前话题兜底捕获，**照样保护原文**（见下面的说明）。
   */
  function takeAttribution(message: string): SendAttribution {
    const pending = pendingAttribution;
    pendingAttribution = null;
    if (pending && normalizeSendText(pending.text) === message) return pending;
    /**
     * 兜底归属：调用方没有在点击那一刻记录过（例如会话层被直接调用、或组件版本较旧）。
     *
     * 这时**仍然要保护原文**（契约 §10.1「发送前文字还没到自动保存时间也必须受保护」）：
     * 用当前话题与当前草稿键建一份可用归属，protectForSend 会把原文落到**这个话题自己的键**上，
     * 受理成功后再按版本清理。key 为空（存储不可用）时才退化成「只保住内存」。
     */
    return {
      draftId: mintSendIdentity(),
      contentVersion: 1,
      resendOf: null,
      topicId: host.currentTopicId,
      text: message,
      draftSeq: seq,
      key,
      at: Date.now(),
      recorded: Boolean(key),
    };
  }

  /**
   * 发送请求在飞：按住「清空输入框 → 删草稿」的防抖写入，并把原文先落盘。
   *
   * 受理成功才清理（settleSend），失败时原文必须原样还在 ——
   * 而且它属于**点击那一刻**的话题，和之后用户切到哪儿无关（契约 §10.1）。
   */
  function protectForSend(at: SendAttribution): void {
    cancelTimer();
    pendingAttribution = null;
    if (!at.recorded || !at.key) {
      // 兜底归属（没有在点击那一刻记录过）：不动存储，只保住状态显示。
      // 仍然登记这次发送：失败时要能说清它现在属于哪个话题（契约 §11.5）。
      inFlightSends.push({ ...at });
      if (at.draftId) sendTopicByDraftId.set(at.draftId, at.topicId ?? null);
      if (at.key === key && isBlankText(host.draft)) setStatus("idle", null);
      return;
    }
    // 输入框已经清空（消息正在飞）：先收起「保存中」，原文本身下面单独落盘
    if (at.key === key && isBlankText(host.draft)) setStatus("idle", null);
    if (isBlankText(at.text)) return;
    const stored = readDraft(at.key);
    if (!stored || stored.seq <= at.draftSeq) {
      const result = writeDraft(at.key, at.text, at.draftSeq);
      if (result.ok) {
        if (at.key === key) savedText = at.text;
      } else {
        // 存不进本机也要如实说：内存里的原文不会丢，但刷新后可能取不回
        setStatus("error", result.error ?? "草稿没有保存成功（原因未知）");
      }
    }
    inFlightSends.push({ ...at });
    if (at.draftId) sendTopicByDraftId.set(at.draftId, at.topicId ?? null);
  }

  /**
   * 这次发送有了结果：受理成功 / 失败。
   *
   * 受理成功只清掉**这一次发送对应的旧版本**（键相同、且存储里的版本没有被更新的草稿取代）；
   * 失败什么都不删 —— 原文留在它自己的键上，回到原话题就能取。
   */
  function settleSend(at: SendAttribution, accepted: boolean): void {
    /**
     * 按**身份**找到这次发送（契约 §11.5），拿它**现在**的位置（迁移会改键）：
     * 不能用点击那一刻的旧键 —— 未绑定话题发送后服务器绑定真实话题时，草稿已经
     * 搬到新键，按旧键找只会找不到，于是已经发出去的文字又留在输入框里。
     * 身份对不上时退回「键 + 版本 + 原文」的兼容匹配。
     */
    const index = inFlightSends.findIndex(
      (item) =>
        (at.draftId && item.draftId === at.draftId) ||
        (item.key === at.key && item.draftSeq === at.draftSeq && item.text === at.text),
    );
    const held = index >= 0 ? inFlightSends[index] : null;
    if (index >= 0) inFlightSends.splice(index, 1);
    if (!accepted) return;
    const targetKey = held?.key ?? at.key;
    const targetSeq = held?.draftSeq ?? at.draftSeq;
    const targetText = held?.text ?? at.text;
    if (!targetKey) return;
    const stored = readDraft(targetKey);
    if (!stored) return;
    /**
     * 存储里是后来写下的新草稿（版本更高）：一个字都不动（契约 §10.2）。
     * 「输入框是不是空的」不能独立证明没有新草稿，所以只看版本，不看输入框。
     */
    if (stored.seq > targetSeq) return;
    const removal = draftRemoveOutcome(removeDraft(targetKey));
    if (removal.reason === "storage-failure") {
      /**
       * 反例 13：这次发送已经受理，但原文没能从本机删掉 —— 如实说，不许显示 idle / 已完成
       * （否则重开后这份已经发出去的原文还会被当成草稿装回输入框）。
       * 只影响当前话题的状态显示；别的话题的草稿与状态一个字都不动。
       */
      if (targetKey === key) setStatus("error", removal.error ?? "已经发出的草稿没有从本机删除（原因未知）");
      return;
    }
    if (targetKey !== key) return; // 发送期间换了话题：当前话题的草稿与状态不受影响
    // 序号往前推一格：还在等防抖、对应这次发送的旧写入不许把草稿又写回来
    if (seq <= targetSeq) seq = targetSeq + 1;
    savedText = "";
    if (timer === null && host.draft === targetText) {
      /**
       * 用户切走又切回来时，输入框会被这条草稿填回来；这次发送已经受理，
       * 原文再留在输入框会被当成「还没发出去」。只在**没有待保存写入**、
       * 且输入框里就是这次发出去的原文时才清掉显示（不当成删除，也不重发）。
       */
      loadInto("");
    }
    if (isBlankText(host.draft)) setStatus("idle", null);
  }

  /** 保存失败后的重试：立刻重写一次，不等防抖 */
  function retry(): void {
    cancelTimer();
    seq += 1;
    commit(seq, key, host.draft);
  }

  return {
    scope,
    get currentKey(): string {
      return key;
    },
    /** 当前键上的草稿版本（点击那一刻记归属、互换取回时都要用它） */
    get currentSeq(): number {
      return seq;
    },
    /** 当前输入框里的内容是不是从本机存储装回来的（反例 14：只有它能重建重发关联） */
    get loadedFromStorage(): boolean {
      return draftFromStorage;
    },
    /**
     * 这次会话里是否见过这个发送身份（反例 11c）：
     * 用它区分「本次会话由本机发送产生、归属还没确定的失败记录」与
     * 「从本机恢复出来、与本次发送无关的历史记录」。
     */
    knowsSendIdentity(draftId: string | null | undefined): boolean {
      return Boolean(draftId && sendTopicByDraftId.has(draftId));
    },
    /**
     * 这次发送**现在**在哪个存储键上（契约 §11.5）：话题迁移会改这里的位置。
     * 找不到（已经被回执处理掉、或从来没登记过）时返回 null。
     */
    locationOf(draftId: string): { key: string; seq: number; text: string } | null {
      const found = inFlightSends.find((item) => item.draftId === draftId);
      return found ? { key: found.key, seq: found.draftSeq, text: found.text } : null;
    },
    /**
     * §12.3：取这次发送的**迁移后归属**（含 bind 更新过的真实话题）。
     * 找不到时返回原归属（调用方仍能拿点击时刻的版本）。
     * 这一次读取**不会**从 inFlightSends 里摘除 —— 摘除交给 settleSend。
     */
    takeFailedAttributionFor(attribution: SendAttribution): SendAttribution {
      const found = inFlightSends.find((item) => item.draftId === attribution.draftId);
      // §12.3：迁移后确认（inFlightSends 上的登记拷贝）；保护解除则从独立映射取话题
      if (found) return { ...found, text: attribution.text };
      if (sendTopicByDraftId.has(attribution.draftId)) {
        return { ...attribution, topicId: sendTopicByDraftId.get(attribution.draftId) ?? null };
      }
      return attribution;
    },
    /** 某个存储键对应哪个话题（不认识这个键时返回 undefined，调用方自己兜底） */
    topicForKey(target: string): string | null | undefined {
      return keyTopics.get(target);
    },
    bind,
    migrateFollowedDraft,
    migrateFollowedDraftFromStored,
    holdFollowBind,
    releaseFollowBindHold,
    isFollowBindHeld,
    restore,
    onDraftChanged,
    flushNow,
    recordAttribution,
    takeAttribution,
    armResendOf,
    disarmResend,
    protectForSend,
    settleSend,
    retry,
  };
}

type ChatDraftKeeper = ReturnType<typeof createChatDraftKeeper>;

/**
 * 保存器挂在 store 实例上的符号键。
 *
 * 为什么不用 WeakMap 按 store 对象取：Pinia 的 store 是 reactive 代理，而 action 里的
 * `this` 在真实浏览器里并不保证与 `useSessionStore()` 返回的那个代理是**同一个对象**
 * （实测：动作里读实例属性正常，WeakMap.get(this) 却是 undefined）。符号属性走的是
 * 对象本身，代理与原始对象都能取到同一个保存器 —— 单一写者不会因此变成两个。
 */
const CHAT_DRAFT_KEEPER: unique symbol = Symbol("qio.chatDraftKeeper");

function chatDraftKeeperFor(store: object): ChatDraftKeeper | undefined {
  return (store as { [CHAT_DRAFT_KEEPER]?: ChatDraftKeeper })[CHAT_DRAFT_KEEPER];
}

/**
 * 会话 store 的取用入口：对外仍是同一个名字、同一份状态、同一套行为，
 * 只在**第一次取用时**给这个实例装上聊天草稿的持久化（watch 草稿与话题、防抖落盘、离开时落盘）。
 */
export function useSessionStore(pinia?: Pinia): ReturnType<typeof sessionStoreDefinition> {
  // 兼容 main 既有调用点：defineStore 的取用函数本来就可以接收 pinia 实例
  // （测试里用 createPinia + useSessionStore(pinia) 隔离实例），合并时不能把这个入口收窄成 0 参。
  const store = sessionStoreDefinition(pinia);
  if (!chatDraftKeeperFor(store)) {
    const keeper = createChatDraftKeeper(store as unknown as SessionDraftHost);
    Object.defineProperty(store, CHAT_DRAFT_KEEPER, {
      value: keeper,
      enumerable: false,
      configurable: true,
      writable: true,
    });

    keeper.scope.run(() => {
      watch(() => (store as unknown as SessionDraftHost).draft, () => keeper.onDraftChanged(), {
        flush: "sync",
      });
      watch(
        () => (store as unknown as SessionDraftHost).currentTopicId,
        (topicId: string | null, previous: string | null) => {
          keeper.bind(topicId);
          // 话题从「还没确定」变为真实话题：这次发送的失败原文跟着迁移（契约 §11.5）
          if (previous === null && topicId) store.adoptUnboundFailedSends(topicId);
          /**
           * 反例 14：装载进来的就是某条失败记录的原文（从本机恢复）时，重建「恢复原文后发送」
           * 的显式关联 —— 用户直接发送成功就能清掉那条记录，不必先点「找回」。
           */
          store._rearmResendForRestoredDraft();
        },
        { flush: "sync" },
      );
    });
    // 刷新 / 关闭重开：先把本机存好的草稿装回输入框（不发送、不动板面）
    keeper.restore();
    /**
     * 刷新 / 关闭重开：把本机保存的失败原文装回会话状态（契约 §11.4）。
     * 只读存储、只恢复事实：不发送、不重试、不动板面。
     */
    const persistedFails = readFailedSendStateFromStorage();
    if (persistedFails.records.length) {
      store.failedSends = trimFailedSendsPerTopic(persistedFails.records);
      const errors: Record<string, string> = {};
      for (const record of persistedFails.records) {
        if (record.id && record.error) errors[record.id] = record.error;
      }
      store.failedSendErrors = errors;
      const newest = store.failedSends[0] ?? null;
      store.failedSend = newest;
      store.failedSendError = newest?.id ? errors[newest.id] ?? null : null;
    }
    /**
     * 契约 M7：启动时的读取 / 解析失败记在 failedSendReadError（界面据此说「读取失败」，
     * 与「从来没有记录」区分开）；failedSendPersistError 只表示**这一次写入**没成功。
     */
    store.failedSendReadError = persistedFails.error;
    /**
     * 关闭重开：把本机保存的**未决发送**（完整提交快照 + 请求身份）装回会话状态（F03）。
     *
     * 只恢复事实：**不自动查证、不自动重试、不自动发送** —— 网络动作一律由用户
     * 明确触发。这里保证「重开之后仍然知道有一次发送还没有结论」，并让
     * 查证 / 同身份重试 / 查看原文 / 明确放弃四个入口都能用。
     * 读失败时如实记在 pendingSendReadError：零条 ≠ 没有未决发送。
     */
    const persistedPending = readPendingSendStateFromStorage();
    store.pendingSendReadError = persistedPending.error;
    if (persistedPending.records.length) {
      store.pendingSends = persistedPending.records;
    }
    /**
     * 关闭重开：把「被让位的既有草稿」也装回来（反例 11a）——
     * 两份都还在，用户仍能取回或放弃。读不出来时不假装没有：如实记在失败原文读取错误上，
     * 由界面统一提示「本机里的记录读不出来」。
     */
    const persistedDisplaced = readDisplacedDrafts();
    if (persistedDisplaced.records.length) {
      store.chatDraftDisplaced = persistedDisplaced.records;
    }
    if (!persistedFails.error && persistedDisplaced.error) {
      store.failedSendReadError = persistedDisplaced.error;
    }
    /**
     * 反例 14：启动时输入框里就是从本机恢复出来的失败原文，也要重建显式关联
     * （话题一直没变化时不会触发 bind，这一步是它唯一的补建时机）。
     */
    store._rearmResendForRestoredDraft();
    // 打开应用时就检查一次存储可用性：不可用要能说清，而不是等用户打完字才发现
    const available = draftStorageAvailable();
    if (!available.ok) {
      store.draftSaveStatus = "error";
      store.draftSaveError = available.error ?? "本地存储不可用，草稿无法保存";
    }
    if (typeof window !== "undefined") {
      // 正常离开 / 关闭页面：本机存储是同步写，来得及把还没到防抖时间的内容落盘
      window.addEventListener("pagehide", () => keeper.flushNow());
      document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "hidden") keeper.flushNow();
      });
    }
  }
  return store;
}
