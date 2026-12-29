/**
 * 互动模式的 Pinia store（Lead 维护，A/B/C 只消费）。
 *
 * 契约：docs/interactive-mode-contract.md §4.3。
 *
 * 三条不许绕过的规则在这里落地：
 * 1. `commit` / `saveNow` 只保存，**不调用 QIO**；
 * 2. 只有 `submit()` 会让 QIO 拿到未提交的有效表达；
 * 3. 提交失败保留改动与本次注释选择，不提前更新「上次成功提交」基准。
 */
import { defineStore } from "pinia";
import { computed, ref, watch } from "vue";
import { useSessionStore } from "./session";
import { useQuestionsStore } from "./questions";
import * as api from "../services/interactive";
import type { TopicBoard } from "../services/interactive";
// 阅读位置的读写属于**预览服务**（不是板面状态）：位置按「附件 + 文件版本」归属，
// 写它不产生表达、不改板面版本（契约 §3.3）。
import {
  putBoardPreviewPosition,
  registerSourceAttachment,
  stateText,
  uploadAttachment,
  waitUntilSettled,
} from "../services/attachments";
import type { AttachmentRef, PreviewPosition } from "../services/attachments";
import {
  batchesWithList,
  executionIsLive,
  groupIntentsByBatch,
  recordIntentBatch,
  understandingSettled,
  understandingStatusLabel,
} from "../interactive/approval";
import {
  CHECKABLE_KINDS,
  addCard,
  applyParticipation,
  clampBoardBounds,
  defaultCardSeed,
  participationOf,
  participationVisibleRange,
  syncLegacyParticipation,
  updateCard,
} from "../interactive/board";
import { NEW_CARD_SIZE, planNewCardSlot } from "../interactive/cardLayout";
import { mergeAttachmentIntoMeta } from "../interactive/fileCardRef";
import { cardAttachmentId, cardAttachmentIsImage } from "../interactive/materials";
import {
  cardDraftKey,
  cardIdFromDraftKey,
  cardLocalDraftFingerprint,
  isDraftRecord,
  localRecordFingerprint,
  isStaleReceipt,
  listLocalCardDraftIds,
  readCardLocalDraft,
  removeCardLocalDraft,
  removeCardLocalDraftIfUnchanged,
  writeCardLocalDraft,
  ensureCardLocalClear,
  hasCardLocalClear,
  writeCardLocalClear,
  writeCardDraftInput,
  type CardDraftInput,
  type DraftRecord,
} from "../interactive/drafts";
import {
  cloneState,
  emptyBoardState,
  type AcceptanceLookup,
  type BoardState,
  type BoardStateResponse,
  type DecideResult,
  type Execution,
  type ExecutionControlResult,
  type ExecutionStatus,
  type ImpactConfirmOutcome,
  type ImpactConfirmResult,
  type Intent,
  type IntentPreview,
  type IntentStatus,
  type Participation,
  type PendingSubmissionChanges,
  type Snapshot,
  type SubmissionRecord,
  type SubmissionResult,
  type Understanding,
  type UnderstandingResponse,
  type UnderstandingStatus,
  type VisibleRange,
} from "../interactive/types";
import {
  mergeServerInto,
  type BoardContentConflict,
  type RemovalConflict,
} from "../interactive/serverFacts";
import {
  acceptanceLookupText,
  acceptanceMatchesIdentity,
  canLookupAcceptance,
  identityConflictText,
  isRequestIdentityConflict,
  parseStoredSubmissionIdentity,
  serializeSubmissionIdentity,
  submissionIdentityFor,
  submissionIdentityStorageKey,
  frozenViewPayload,
  readBoardScale,
  hasEffectiveSubmissionContent,
  cardHasEffectiveContent,
  effectiveSubmissionChanges,
  type SubmissionIdentity,
} from "../interactive/submission";
import { readBoardArea } from "../interactive/viewport";
import {
  readPendingBoard,
  removePendingBoardIfUnchanged,
  writePendingBoard,
} from "../interactive/boardRecovery";
import { canRecover, type IntentView } from "../interactive/intentWorkbench";
// 纯逻辑放在 v2/（A 组自有）：任务行合并 / 恢复事项摊平都不读全局、不发请求，
// 由 store 传入真实服务端事实，界面也复用同一份，避免第二套判定。
import {
  buildTaskRows,
  taskCounts,
  type TaskRow,
} from "../components/interactive/v2/taskCenter";
import { buildRecoveryItems, type RecoveryItem } from "../components/interactive/v2/recoverySummary";

const DEFAULT_BOARD_ID = "board_default";
const UNDO_LIMIT = 100;
/**
 * #46 第九轮：**已删除**的「跨标签页草稿同步标记」的存储键。
 *
 * 第八轮把「服务端已确认的逐键版本 + 正文」写进这个共享 localStorage 键，清理旧草稿前再读它。
 * 该机制在第九轮整体移除（只写不清理、旧值里还带草稿正文）；这里保留键名仅用于初始化时
 * 幂等清掉旧版遗留数据，新代码不再读 / 写它。
 */
const LEGACY_DRAFT_SYNC_MARKER_STORAGE_KEY = "qio.draft.sync-marker.v1";

export type SaveStatus = "idle" | "saving" | "saved" | "error";
/** 卡片草稿的保存状态（契约 §9.5）：失败必须能被看见并可重试，不许静默 */
export type DraftSaveState = "idle" | "saving" | "saved" | "error";

/** 草稿防抖：停下输入多久后写回服务端 */
const DRAFT_SAVE_DEBOUNCE_MS = 600;
/** 一次 flush 最多连存几轮（连续输入时避免把它变成停不下来的循环） */
const DRAFT_FLUSH_MAX_ROUNDS = 8;
/**
 * 等旧请求结束之后最多重新检查几次（契约 §10.3）。
 * 串行保存必须保留，但「等旧请求」不能拿到结果就返回、把后来的版本遗忘；
 * 重新检查是有界的：失败会明确停在 error 等用户重试，不做无界自动重试。
 */
const DRAFT_FLUSH_MAX_PASSES = 4;
/** 退出准备：板面保存最多连续尝试轮数（保存期间候选更新会按现有机制再存一轮）。 */
const QUIT_BOARD_SAVE_MAX_ROUNDS = 6;
/** 退出准备：等待在途板面保存真实落定的上限（避免无响应保存无限冻结退出）。 */
const QUIT_BOARD_SAVE_WAIT_MS = 15_000;
/*
 * 卡片草稿的键一律走 `interactive/drafts.ts` 的构造函数（§11.1：两种记录身份都要能被识别与枚举）：
 * - `cardDraftKey(cardId)`      与服务器同步的草稿（内存与服务端草稿接口里的键）
 * - `cardLocalDraftKey(cardId)` 本机恢复副本的身份；实际存储键由 drafts.ts 内部统一拼
 * 这里不再出现手写的字符串前缀，也不再需要「清除哨兵序号」——
 * 「已被用户清除、还没同步」现在是一条真正的本机记录（kind: "cleared"，§11.2）。
 */
export type SubmitStatus =
  | "idle"
  | "submitting"
  | "succeeded"
  | "failed"
  | "empty"
  | "duplicate"
  /** F10：POST 没有拿到回执（超时/断线）—— 提交结果**未知**，不能假定成功或失败 */
  | "unknown";

/**
 * 界面上必须分开的四种状态（契约 §14.1）：
 * 提交已可靠受理 → 模型开始理解 → 理解完成（三态）→ 任务执行结束。
 *
 * `submitStatus` 只说这次**提交记录本身**的结果，它不再兼代表「模型理解完成」；
 * 理解过程看 understanding / understandingStatus，任务是否完成看 executions。
 */
export type SubmissionStage =
  | "idle"
  | "submitting"
  /** F10 + 契约 §1.3：没有拿到回执、且按请求身份也还没查证到受理事实 */
  | "unknown"
  | "accepted"
  | "understanding"
  | "understood"
  | "needs_clarification"
  | "no_action"
  | "understanding_failed"
  | "submit_failed"
  | "empty"
  | "duplicate";

/**
 * 服务端对一次「剩余撤回」决定的逐项结果（N4）：界面按它说明处理了几项、
 * 哪些因为之后又有变化需要重新决定、还剩几项 —— 不按 decisionIds 的条数猜结果。
 */
export interface RevertDecisionSummary {
  requested: string[];
  processed: string[];
  reconfirmed: string[];
  skipped: string[];
  remaining: string[];
  gone: string[];
}

/**
 * #80：本机记住的「上次成功受理后的快照」（按板面；刷新后仍能精确判断是否重复提交）。
 * 只存回执里服务端给出的 after 快照事实，不存任何推断。
 */
interface AcceptedBaselineRecord {
  boardId: string;
  submissionId: string;
  seq: number;
  savedAt: string;
  after: Snapshot;
}

const ACCEPTED_BASELINE_STORAGE_PREFIX = "qio.interactive.accepted-baseline.";

/** #03：提交区唯一主状态（真实轮次状态）。 */
export type RoundStatus =
  | "idle"
  | "submitting"
  | "unknown"
  | "queued"
  | "processing"
  | "replied"
  | "awaiting_confirm"
  | "failed"
  | "settled";

/**
 * #44/#45/#46：批次导入中单个文件的状态。
 *
 * #46（第七轮）：新增 `awaiting_save` —— **关联已写入板面、正式保存回执还没到**。
 * 它既不是成功也不是失败：界面必须显示「关联待保存」，只有原板保存回执确认了这次关联
 * 才变成 succeeded；保存失败则变成 failed（保留附件 ID 与重试入口）。
 */
export type ImportItemStatus =
  | "pending"
  | "uploading"
  | "awaiting_save"
  | "succeeded"
  | "failed"
  | "unreceived";

export interface ImportBatchItem {
  key: string;
  name: string;
  status: ImportItemStatus;
  error: string | null;
  attachmentId: string | null;
  /** 这次上传绑定/落到哪张文件卡（无则为 null） */
  cardId: string | null;
  /** 上传发起时所属板面（迟到回执按它核对） */
  boardId: string;
  /** 绑定到哪条任务（如任务产物回传）；没有就是 null */
  taskId: string | null;
}

export interface ImportBatch {
  id: string;
  boardId: string;
  createdAt: string;
  limit: number;
  items: ImportBatchItem[];
}

/** #44-46：批次导入的汇总计数（UI 直接显示「已接收 / 未接收」明细，不自己重算）。 */
export interface ImportBatchCounts {
  total: number;
  /** 成功接收并已落成卡片的文件数 */
  received: number;
  failed: number;
  /** 超过单批上限 / 未开始接收的文件数（可重新导入） */
  unreceived: number;
  pending: number;
  uploading: number;
}

/** #44-46：汇总一批导入的逐项状态。 */
export function importBatchCounts(batch: ImportBatch | null | undefined): ImportBatchCounts {
  const counts: ImportBatchCounts = {
    total: batch?.items?.length ?? 0,
    received: 0,
    failed: 0,
    unreceived: 0,
    pending: 0,
    uploading: 0,
  };
  for (const item of batch?.items ?? []) {
    if (item.status === "succeeded") counts.received += 1;
    else if (item.status === "failed") counts.failed += 1;
    else if (item.status === "unreceived") counts.unreceived += 1;
    else if (item.status === "uploading") counts.uploading += 1;
    // #46（第七轮）：关联待保存 = 还在进行中，绝不算「已接收」
    else counts.pending += 1;
  }
  return counts;
}

/**
 * #46：导入任务的源（浏览器字节 / 桌面真实路径）。
 *
 * 只存在内存：页面刷新（不是路由切换）后文件句柄会丢，此时重试必须由用户重新提供文件；
 * 路由切换 / 关闭提示 / 重新进入互动页都不会丢。
 */
export type ImportSourceToken =
  | { file: File }
  | { path: string; sourceKind: "desktop_path" | "dropped_path" };

/** #46：一次导入尝试的最终结果（写回批次项 / 单卡关联的真实事实）。 */
export interface ImportJobResult {
  attemptId: number;
  boardId: string;
  cardId: string | null;
  attachment: AttachmentRef | null;
  ok: boolean;
  error: string | null;
  /** 内存里的源已经丢了：只有用户重新提供文件才能继续 */
  needsReselect: boolean;
  /** 回执迟到：被同一批次项 / 同一张卡上更新的尝试取代，没有写进板面 */
  superseded: boolean;
  supersededBy: "item" | "card" | null;
}

/** #46：导入尝试的阶段（上传 → 等附件可用 → 终态）。 */
export type ImportJobPhase = "uploading" | "processing" | "succeeded" | "failed";

/**
 * #46：单卡附件关联的真实进度 / 结果。
 *
 * 生命周期长于页面组件（存在 store）：离开互动页后回执仍会完成关联；返回时按这里显示
 * 真实进度、已完成或具体失败原因，而不是「结果未知」。
 */
export interface CardImportJobSnapshot {
  attemptId: number;
  boardId: string;
  cardId: string;
  fileName: string;
  sourceKind: "browser_upload" | "desktop_path" | "dropped_path" | null;
  phase: ImportJobPhase;
  error: string | null;
  attachment: AttachmentRef | null;
  /** 终态是否已经被界面展示过（展示过就不在下次返回时重复弹出） */
  acknowledged: boolean;
  /** #46：关联已写入板面，但正式保存回执还没确认 —— 还不能显示「已关联附件」。 */
  awaitingSave?: boolean;
  /** #46：关联成功保存后要保留的附件事实（保存失败重试时复用同一份）。 */
  pendingAttachment?: AttachmentRef | null;
}

/** #46：单卡导入的进度 / 终态事件（组件只负责显示，执行始终在 store）。 */
export interface ImportJobEvent {
  attemptId: number;
  boardId: string;
  cardId: string | null;
  fileName: string;
  sourceKind: "browser_upload" | "desktop_path" | "dropped_path" | null;
  phase: ImportJobPhase;
  result: ImportJobResult | null;
}

/**
 * #44-46：批次导入的一行进度文案（**唯一入口**：批次面板只显示这一句 + 逐项明细，
 * 不再另造一个常驻通知条）。
 */
export function importBatchSummaryText(batch: ImportBatch | null | undefined): string {
  if (!batch) return "";
  const counts = importBatchCounts(batch);
  const unreceived = counts.failed + counts.unreceived;
  const inFlight = counts.pending + counts.uploading;
  return (
    "本批已接收 " +
    counts.received +
    " 份 / 未接收 " +
    unreceived +
    " 份" +
    (inFlight > 0 ? " / 进行中 " + inFlight + " 份" : "") +
    "（单批上限 " +
    batch.limit +
    " 份）"
  );
}

/** #26：后端 INTERACTIVE_INTENTS_CHANGED 事件的负载（字段新旧两种命名都接受）。 */
export interface InteractiveIntentsChangedPayload {
  board_id?: string;
  boardId?: string;
  submission_id?: string | null;
  submissionId?: string | null;
  intent_ids?: string[];
  intentIds?: string[];
  statuses?: Record<string, string>;
  reason?: string;
  /**
   * #2（QIO 0.38）：板面写入提交成功后的**持久化版本**（后端 board_states.seq）。
   * 没有可靠版本时不出现 —— 前端按「可能变了」处理，不据此判断新旧。
   */
  board_version?: number;
  boardVersion?: number;
  /** #2：这次事件是否可能改了板面卡片（成果卡 / 卡片编辑 / 分组 / 连线）。 */
  cards_changed?: boolean;
  cardsChanged?: boolean;
}

/** #2：板面内容可能变了的信号（事件带版本；TURN_END 兜底补读不带版本）。 */
export interface InteractiveBoardChangedPayload {
  board_id?: string;
  boardId?: string;
  board_version?: number;
  boardVersion?: number;
  cards_changed?: boolean;
  cardsChanged?: boolean;
  /** 事件来源，只用于排查（不进任何判断） */
  reason?: string;
}

/**
 * 建卡后的聚焦交接身份（SHARED_CONTRACT §2.1）。
 *
 * 身份是 **boardId + cardId**：BoardState.boardId 才是板面身份，
 * 只按 cardId 匹配会让「切板后同 id 的卡片」抢走焦点。
 */
export interface PendingCardFocus {
  boardId: string;
  cardId: string;
}

export const useInteractiveStore = defineStore("interactive", () => {
  /**
   * 初始化草稿存储（第九轮）：跨标签页草稿同步标记已整体删除，这里幂等清掉旧版遗留的键。
   *
   * - 只处理 `qio.draft.sync-marker.v1` 这一个键：真实未同步草稿、聊天草稿等其它本地键一个都不动；
   * - 不读取、不解析、不记录键值内容（旧值里带过草稿正文，诊断日志不得输出正文）；
   * - 幂等：本来没有这个键时什么也不发生，每次初始化重复执行没有副作用；
   * - 存储不可用 / removeItem 抛错时静默继续（沿用草稿存储既有容错口径，不阻断启动）。
   */
  try {
    globalThis.localStorage?.removeItem(LEGACY_DRAFT_SYNC_MARKER_STORAGE_KEY);
  } catch {
    // 旧标记不参与任何新逻辑：删不掉（隐私模式 / 配额 / 被禁用）不影响启动与草稿保存
  }
  /**
   * 统一提问门禁（契约 §8）：互动板提交与普通发送读**同一个** sendBlockedReason。
   * 待答期间只拦「提交 / 发送」；板面查看、编辑、保存草稿不受影响（本 store 不拦）。
   */
  const questions = useQuestionsStore();
  const boardId = ref(DEFAULT_BOARD_ID);
  /**
   * R29（契约 docs/multi-board-20261207-contract.md §2.4）：当前板面所属的**真实话题**。
   *
   * - 非空 = 当前板面已按真实 topic_id 解析；保存 / 提交把它一并带上，服务端据此核对归属；
   * - 空串 = 还不知道 / 这块板未绑定（旧默认板、从结果入口直接打开的板面）：这时**不带**
   *   topicId，服务端按「板未绑定 / 未带话题」放行，绝不猜测归属。
   */
  const topicId = ref("");
  /** 话题—板面绑定解析的独立状态：失败只改这里，绝不覆盖当前板面与内容。 */
  const topicBindState = ref<"idle" | "binding" | "bound" | "error">("idle");
  const topicBindError = ref<string | null>(null);
  const board = ref<BoardState | null>(null);
  const loading = ref(false);
  const loadError = ref<string | null>(null);
  /**
   * #20：整板读取失败后的只读门禁（数据层兜底，UI 再禁按钮）。
   *
   * - `boardLoadedOnce`：本会话是否**成功**读到过板面。首次失败时为 false
   *   （界面据此给「重试 / 返回对话」）；true 且 loadError 非空 = 有上次成功数据可只读展示。
   * - `boardReadOnly`：有上次成功数据、但整板读取失败 → 只读展示。
   * - `boardEditBlockedReason`：非空时 commit/saveNow/submit 全部拒绝 —— 读取失败期间
   *   不得对旧板面发起编辑或提交（门禁在 store，不依赖界面记得禁）。
   * - `retryBoardLoad()`：重试整板读取（只读路径，不重建板面）。
   */
  const boardLoadedOnce = ref(false);
  const boardReadOnly = computed(
    () => loadError.value !== null && boardLoadedOnce.value && board.value !== null,
  );
  const boardEditBlockedReason = computed<string | null>(() => {
    if (loadError.value === null) return null;
    return boardLoadedOnce.value
      ? `板面读取失败：${loadError.value}。当前显示的是上次读取成功的内容，只能查看；保存与提交已暂停，请先重试读取。`
      : `板面读取失败：${loadError.value}。请重试读取或返回对话。`;
  });
  /* ------------------------------------------------------------------
   * 建卡后的聚焦握手（SHARED_CONTRACT §2.1；AddMenu / BoardCanvas 是调用方）
   *
   * 新建卡片要等这一轮渲染才挂载，所以不能在建卡那一刻直接 focus：
   * 调用方只登记「板面身份 + 卡片 id」，等卡片实例挂载后按同一身份消费一次。
   * 这里的 setTimeout **不是**用来猜挂载时机（那是被禁止的）：它只让登记过期作废，
   * 免得切走再回来之后突然把焦点塞给一张旧卡片。
   * 身份必须 boardId + cardId 同时匹配：禁止跨板消费。
   * ------------------------------------------------------------------ */
  const PENDING_CARD_FOCUS_EXPIRY_MS = 2000;
  const pendingCardFocus = ref<PendingCardFocus | null>(null);
  let pendingCardFocusTimer: ReturnType<typeof setTimeout> | null = null;

  /** 作废这次交接（不产生任何板面 / 卡片副作用）。 */
  function clearPendingCardFocus(): void {
    pendingCardFocus.value = null;
    if (pendingCardFocusTimer) {
      clearTimeout(pendingCardFocusTimer);
      pendingCardFocusTimer = null;
    }
  }

  /** 请求「等这张卡挂载后聚焦正文」；同一时刻只保留一个目标，空身份直接忽略。 */
  function requestCardFocus(targetBoardId: string, targetCardId: string): void {
    const focusBoardId = String(targetBoardId ?? "").trim();
    const focusCardId = String(targetCardId ?? "").trim();
    if (!focusBoardId || !focusCardId) return;
    clearPendingCardFocus();
    pendingCardFocus.value = { boardId: focusBoardId, cardId: focusCardId };
    pendingCardFocusTimer = setTimeout(() => {
      // 过期没等到目标实例：作废，绝不在很久之后再突然抢焦点
      if (pendingCardFocus.value?.cardId === focusCardId) clearPendingCardFocus();
    }, PENDING_CARD_FOCUS_EXPIRY_MS);
  }

  /**
   * 目标卡片挂载后消费这次交接：**只有 boardId + cardId 同时匹配**才消费并返回 true。
   * 返回 false 时请求原样保留（留给真正的那张卡 / 那块板）。
   */
  function consumePendingCardFocus(targetBoardId: string, targetCardId: string): boolean {
    const pending = pendingCardFocus.value;
    if (!pending) return false;
    if (pending.boardId !== String(targetBoardId ?? "")) return false;
    if (pending.cardId !== String(targetCardId ?? "")) return false;
    clearPendingCardFocus();
    return true;
  }

  // 切板：上一块板还没挂载的交接立即作废（绝不抢到新板的任何卡片上）
  watch(boardId, () => {
    if (pendingCardFocus.value) clearPendingCardFocus();
  });

  const drafts = ref<Record<string, string>>({});
  /**
   * 每个草稿键的保存状态（契约 §9.5）。按 key 分别记录：
   * 提示要贴近**当前编辑的那张卡**，不能用一个全局状态糊过去。
   */
  const draftStates = ref<Record<string, { status: DraftSaveState; error: string | null }>>({});
  /** 最近编辑过的草稿键（提示组件没拿到 cardId 时的兜底） */
  const lastDraftKey = ref("");
  /**
   * 本机草稿记录（存在记录 / 恢复副本）的写入结果（§10.5 / §11.3）。
   * 本机存储写不进去时必须能提示并重试，不能只在内存里假装存过了。
   *
   * 与 `draftStates`（**服务器**保存结果）分开：服务器已经成功时，
   * 绝不能因为本机这一路失败就把它显示成服务器保存失败（§11.3）。
   */
  const draftLocalStates = ref<Record<string, { ok: boolean; error: string | null }>>({});
  /**
   * 每个草稿键上「待确认的清除」状态（§11.2）：
   * 删除是一项待同步的真实变化，服务器确认前**不能**算已同步；失败要有准确状态与重试。
   */
  const draftRemovalStates = ref<Record<string, { status: "idle" | "pending" | "error"; error: string | null }>>({});
  /**
   * 按记录自己的版本无法判定新旧时留下的冲突（§11.3）：两份内容都保留，等用户明确选择。
   * key 是草稿键，值是「本机那份」与「服务器那份」的正文。
   */
  const draftConflicts = ref<Record<string, { local: string; server: string }>>({});
  /**
   * 每个未决冲突登记时的**本机记录版本**（不进 draftConflicts 的公开形状）。
   * 「清理只作用于已经确认处理的对应版本」（§12.1/§12.4）：用户做出选择时，
   * 只有仍是这一版的记录才允许被清掉；已被更晚写入替换的记录不动。
   */
  const conflictVersions = new Map<string, number>();
  /**
   * F2：冲突登记那一刻本机记录的**内容身份依据**（无版本 / version 0 记录的唯一证明）。
   * 用户点「用服务器上的」时用它守卫删除：只有当前记录仍是当时那一条才允许删。
   */
  const conflictFingerprints = new Map<string, string | null>();

  const saveStatus = ref<SaveStatus>("idle");
  const lastSavedAt = ref<string | null>(null);
  const saveError = ref<string | null>(null);
  const dirty = ref(false);
  const lastOpLabel = ref("");

  const submissions = ref<SubmissionRecord[]>([]);
  const lastSubmission = ref<SubmissionResult | null>(null);
  /**
   * #80：上次成功提交的基准摘要（GET /state 的服务端事实；null = 从未成功提交）。
   * 与服务端 pending.baselineSeq 一起判断「服务端算出的未提交改动是否仍相对当前基准」。
   */
  const submissionBaseline = ref<{ seq: number; submittedAt: string } | null>(null);
  /**
   * 服务端重算的「未提交的有效改动」（GET /state 与 PUT /state 回执；服务端求差，不进 QIO）。
   * baselineSeq 与当前基准一致时才可信 —— 提交成功后服务端不会立刻重算，旧表达式可能已过期。
   */
  const pendingSubmissionChanges = ref<PendingSubmissionChanges | null>(null);
  /**
   * 本机记住的「上次成功受理后的快照」（按板面存本机，#80）：
   * 刷新后没有 lastSubmission 也能精确判断「再提交是否有新改动」，不靠时间 / 近似。
   */
  const acceptedBaseline = ref<AcceptedBaselineRecord | null>(null);
  /**
   * 阶段三（契约 §13.3）：聊天发送的互动绑定。
   *
   * 互动模式的每条聊天消息都带 mode=interactive + boardId；有当前提交（等待回答 /
   * 续作）时带 submissionId，服务端据此把这一轮绑定为**原提交的续作**，并从 waiting
   * 恢复原话题与已等待问题；普通聊天不经过这个 store，因此不带板面身份。
   */
  const chatBinding = computed(() => ({
    mode: "interactive" as const,
    boardId: boardId.value,
    submissionId: lastSubmission.value?.submission?.id ?? undefined,
  }));

  const submitStatus = ref<SubmitStatus>("idle");
  const submitError = ref<string | null>(null);
  /**
   * F10：提交请求的结果与**提交之后的读取**结果必须分开记录。
   *
   * - `submitResultUnknown`：POST 没有拿到回执（超时 / 断线 / 无响应）——
   *   这是「提交结果未知」，既不能说成功也不能说失败；
   * - `submitRefreshState/Error`：POST 已经明确成功、随后刷新板面 / 可见范围 / 任务清单失败。
   *   提交成功是既成事实，界面必须说「提交成功，页面刷新失败」，并只提供**重试刷新**
   *   （重试只触发读取，绝不自动重复提交）。
   */
  const submitResultUnknown = ref(false);
  const submitRefreshState = ref<"idle" | "pending" | "error">("idle");
  const submitRefreshError = ref<string | null>(null);
  /**
   * 契约 §1.3：这一次**未决**提交的稳定请求身份。
   *
   * 它在发出提交**之前**生成，并先落到本机台账（localStorage，按板面一条）：
   * 同一次未决提交重启后仍是**同一个身份**，服务端据此返回原事实（不重复创建
   * 提交与理解请求），同身份但内容不同则按冲突拒绝。
   */
  const pendingSubmission = ref<SubmissionIdentity | null>(null);
  /**
   * 第四轮返修 1：这次未决提交**发起时**的话题归属（回复自动展开按发起归属判断）。
   *
   * 与提交身份一起按板面记账：提交期间切走再切回，仍然知道当时是在哪个话题发起的；
   * 回执 / 查证到达时绝不再读「此刻的当前话题」。
   */
  const submissionOwnerTopicId = ref<string | null>(null);
  /**
   * 这次发起话题是否**可信已知**。
   *
   * 新台账与提交入口写 true（空串也是「当时没有话题」这一确定事实）；
   * 旧台账没有话题 = false —— 恢复时只允许可信的服务端绑定补足，补不齐就不猜。
   */
  const submissionOwnerTopicKnown = ref(false);
  /** 这次「已受理」是**按请求身份精确查证**确认的：本机没有完整回执，界面不得编造改动条数 */
  const submitAcceptedByLookup = ref(false);
  /** 查证结论的如实说明（没查到 / 查询失败时也写清「结果仍然未知」） */
  const acceptanceLookupNote = ref<string | null>(null);
  /** 正在按请求身份查证（按钮据此禁用，避免连点） */
  const acceptanceLookupPending = ref(false);
  /** 最近一次**精确查证**命中的受理事实（服务端事实；查不到时为 null） */
  const lastAcceptance = ref<AcceptanceLookup | null>(null);
  /**
   * 本次提交自己的**受理记录**（直接回执与查证命中共同更新）。
   *
   * 只记这一轮服务端确认的提交身份与真实 turnId：进度单调守卫（roundKey）与本轮回复
   * 认领（roundReplyTurnId / roundReplySeen / roundReplyEnded）都只从这里取，
   * 绝不回落到上一次 lastSubmission —— 否则第二笔查证命中会被第一笔的轮次抢占。
   */
  interface RoundAcceptanceRecord {
    submissionId: string;
    turnId: string;
    clientRequestId: string | null;
    boardId: string;
  }
  const roundAcceptance = ref<RoundAcceptanceRecord | null>(null);
  /**
   * 第三轮返修 3：同一笔逻辑提交的**连续失败次数**（按板面 + 稳定原因标识）。
   *
   * - 只有服务端明确拒绝 / 明确未受理才计数；未知回执、正在查证、成功重放都不计；
   * - 同一内容（逻辑提交）重试沿用计数；内容变了 = 新提交，从 1 重新开始；
   * - 同一失败回执只记一次（attemptSeq 去重），不按请求 id 或展示文案判断同因；
   * - 前两次只给简短原因与重试；第三次起才在原处附上失败码。
   */
  interface SubmissionFailureEntry {
    logicalKey: string;
    reasonKey: string;
    code: string;
    count: number;
    attemptSeq: number;
    clientRequestId: string | null;
  }
  const submissionFailures = ref<Record<string, SubmissionFailureEntry>>({});
  let submissionAttemptSeq = 0;
  function clearSubmissionFailureFor(ownerBoardId: string): void {
    if (!submissionFailures.value[ownerBoardId]) return;
    const next = { ...submissionFailures.value };
    delete next[ownerBoardId];
    submissionFailures.value = next;
  }
  function recordSubmissionFailureFor(
    ownerBoardId: string,
    logicalKey: string,
    reasonKey: string,
    code: string,
    attemptSeq: number,
    clientRequestId: string | null,
  ): void {
    const previous = submissionFailures.value[ownerBoardId];
    // 同一次失败的重复通知（同一尝试代次）不再累加
    if (previous && previous.attemptSeq === attemptSeq && previous.logicalKey === logicalKey) return;
    const sameReason = Boolean(
      previous && previous.logicalKey === logicalKey && previous.reasonKey === reasonKey,
    );
    submissionFailures.value = {
      ...submissionFailures.value,
      [ownerBoardId]: {
        logicalKey,
        reasonKey,
        code,
        count: sameReason ? previous!.count + 1 : 1,
        attemptSeq,
        clientRequestId,
      },
    };
  }
  /** 这一次提交的失败计数（只读给界面；换板面后读的是当前板面自己的）。 */
  const submitFailureState = computed<SubmissionFailureEntry | null>(
    () => submissionFailures.value[boardId.value] ?? null,
  );
  const submitFailureCount = computed(() => submitFailureState.value?.count ?? 0);
  /** 连续第三次因同一原因失败才显示失败码；原因变化时旧码立即收起。 */
  const submitFailureCode = computed(() =>
    submitFailureState.value && submitFailureState.value.count >= 3
      ? submitFailureState.value.code
      : null,
  );
  /** 稳定原因标识（不是展示文案；用于核对与测试）。 */
  const submitFailureReasonKey = computed(() => submitFailureState.value?.reasonKey ?? null);

  const visibleRange = ref<VisibleRange | null>(null);
  /**
   * 本地「本次作为互动材料的范围」（Phase 2 §5.1 唯一规则；R9 口径：不是文件访问权限）：与 participation 同源，
   * 供提交前预览 / 范围说明使用；权威结果仍以服务端 visible_range 为准。
   */
  const participationRange = computed<VisibleRange>(() => participationVisibleRange(board.value));

  const intents = ref<Intent[]>([]);
  const conflicts = ref<string[][]>([]);
  const batchAvailable = ref(false);
  const recoverNotice = ref<string[]>([]);
  /**
   * F11：任务清单的读取状态。读取失败**不是**「任务消失」：
   * 最后一次成功读到的任务、冲突与批次依据原样保留，界面明确说「刷新失败」并给重试入口。
   * `intentsLoadedOnce` 用来区分「成功返回空集合」与「从未成功读到过」。
   */
  const intentsLoadState = ref<"idle" | "loading" | "ok" | "error">("idle");
  const intentsLoadError = ref<string | null>(null);
  const intentsLoadedOnce = ref(false);

  /* ------------------------------------------------------------------
   * F02：新链意图视图（服务端事实）在本 store 里**唯一维护**
   *
   * 基线里这份数据由页面本地 ref 持有，只在 lastSubmission.submission.id 变化时刷新：
   * 理解延迟返回时新意图永远不会出现（必须重进页面）；刷新失败直接清空列表；
   * 两次读取乱序时旧结果会盖掉新结果。现在：
   * - 页面 / 虚拟意图层 / 任务面板 / 恢复事项都只读这一份（没有第二份列表驱动资格）；
   * - 读取带板面身份与代次：迟到的旧响应不落地；失败保留最后一次成功内容（F06）；
   * - 刷新复用既有 understanding / execution 定时器与事件，不新增第四套轮询。
   * ------------------------------------------------------------------ */
  /** 新链意图视图（display / turn 是 Phase 3 追加字段；缺省即没有，不猜）。 */
  type IntentViewFact = IntentView & {
    display?: { x?: unknown; y?: unknown } | null;
    turn_id?: string | null;
    turnId?: string | null;
  };
  const intentViews = ref<IntentViewFact[]>([]);
  const intentViewsLoadState = ref<"idle" | "loading" | "ok" | "error">("idle");
  const intentViewsLoadError = ref<string | null>(null);
  /** 是否**成功**读到过：用来区分「成功返回空集合」与「从来没读到过」 */
  const intentViewsLoadedOnce = ref(false);
  /** 服务端来源（service / legacy）：界面据此如实标注，不冒充新链能力 */
  const intentViewsSource = ref("");
  let intentViewsSeq = 0;
  let intentViewsAppliedSeq = 0;
  let intentViewsInFlight: Promise<boolean> | null = null;
  /** 在飞读取属于哪个板面：板面切走后旧读取不能挡住新板面的读取 */
  let intentViewsInFlightBoardId = "";
  /** 最近一次真正发起读取的时间（节流用：轮询路径不会把请求打成风暴） */
  let intentViewsLastStartedAt = 0;
  /** 任务面板入口（真实界面承接；不再只有内部开关） */
  const taskCenterFocus = ref<"tasks" | "pending">("tasks");

  /* ------------------------------------------------------------------
   * 真实理解与真实执行（契约 §14.1 / §14.6）
   *
   * 受理与理解分开：`submitStatus` 只说这次提交记录本身的结果；
   * 理解过程由 understanding / understandingStatus 表达，任务是否完成看 executions。
   * ------------------------------------------------------------------ */

  /** 最近一次理解过程（服务端事实；只有受理回执时可能还是 null） */
  const understanding = ref<Understanding | null>(null);
  /** 本板面的理解过程历史（含最近一次，最近排在最前） */
  const understandings = ref<Understanding[]>([]);
  /** 最近一次理解的状态：accepted / understanding / 三态结果 / failed */
  const understandingStatus = ref<UnderstandingStatus | null>(null);
  const understandingError = ref<string | null>(null);
  /**
   * #41：提交详情的「读取失败 / 上次结果 / 有效空态」三态需要知道**理解过程这一次读取**本身的结果，
   * 而不是只看理解状态。与 `understandingError`（查询失败原因）分开：
   * - error + understandingLoadedOnce=false → 读取失败（可重试）
   * - error + understandingLoadedOnce=true  → 上次结果（旧内容保留）
   * - ok + 空记录 → 成功读取为空（这才是「本次没有改动 / 没有理解过程」）
   * 读取动作：`refreshUnderstanding()` / `loadUnderstanding()`（失败可重试）。
   */
  const understandingLoadState = ref<"idle" | "loading" | "ok" | "error">("idle");
  const understandingLoadError = ref<string | null>(null);
  const understandingLoadedOnce = ref(false);
  /** 正在查询理解状态（间隔 1s；页面不可见时停止） */
  const understandingPolling = ref(false);
  /** 自动查询停下但结果还没回来时的如实说明（不是错误） */
  const understandingNote = ref<string | null>(null);
  /** 受理回执给出的理解请求身份：还没拿到理解记录时也能据此查询 / 重试 */
  const acceptedUnderstandingId = ref<string | null>(null);
  /** 提交回执丢失但已查询确认受理时的如实说明 */
  const submitNote = ref<string | null>(null);

  /**
   * 上面两条说明是否仍属于**当前**阶段（任务书 §5.2 / §5.3）。
   *
   * 为什么要有这两个判据：说明是**写下它的那个阶段**的事实。受理说明说的是「正在理解」，
   * 理解一旦有结论（理解完成 / 本次无需任务 / 需要补充 / 理解失败），它就只是历史 ——
   * 继续与当前状态并列显示，就会出现「本次无需开展任务」下面还压着一句「正在理解」。
   * 判据只取服务端事实（本次理解是否结束），不引入第二套时钟；两个 ref 本身的值与既有
   * 语义保持不变，只是给消费者一条「这条说明是当前事实还是历史」的明确归属。
   */
  const submitNoteOwnsCurrentStage = computed(() => !understandingSettled(understandingStatus.value));
  const understandingNoteOwnsCurrentStage = computed(
    () => !understandingSettled(understandingStatus.value),
  );

  /** 本板面的真实执行记录（服务端事实，前端不自己拼进度） */
  const executions = ref<Execution[]>([]);
  const executionError = ref<string | null>(null);
  const executionPolling = ref(false);
  /**
   * #07：执行记录读取是**独立的一次读取**，失败状态必须与任务清单 / 意图视图分开记：
   * - error + executionsLoadedOnce=false → 首次失败（界面说「读取失败」）
   * - error + executionsLoadedOnce=true  → 已有上次结果（界面说「上次结果」+ 重试）
   * 失败不清空 executions（旧记录原样保留）。
   */
  const executionsLoadState = ref<"idle" | "loading" | "ok" | "error">("idle");
  const executionsLoadError = ref<string | null>(null);
  const executionsLoadedOnce = ref(false);

  /** 除了最近一次之外的历史理解过程（可展开查看） */
  const understandingHistory = computed(() =>
    understandings.value.filter((item) => item.id !== understanding.value?.id),
  );

  /** 这次理解产出的意图（服务端事实；前端不自己建任务） */
  const understandingIntents = computed(() => {
    const id = understanding.value?.id ?? acceptedUnderstandingId.value;
    if (!id) return [];
    return intents.value.filter((item) => item.understandingId === id);
  });

  /** 每个意图的执行记录（按 attempt 排序，最后一次在末尾） */
  const executionsByIntent = computed<Record<string, Execution[]>>(() => {
    const map: Record<string, Execution[]> = {};
    for (const item of executions.value) {
      if (!item?.intentId) continue;
      if (!map[item.intentId]) map[item.intentId] = [];
      map[item.intentId].push(item);
    }
    for (const list of Object.values(map)) {
      list.sort(
        (a, b) =>
          (a.attempt ?? 0) - (b.attempt ?? 0) ||
          String(a.createdAt ?? "").localeCompare(String(b.createdAt ?? "")),
      );
    }
    return map;
  });

  /** 每个意图的最近一次执行状态（queued|running|paused|done|failed|cancelled） */
  const executionStatus = computed<Record<string, ExecutionStatus>>(() => {
    const map: Record<string, ExecutionStatus> = {};
    for (const [intentId, list] of Object.entries(executionsByIntent.value)) {
      const latest = list[list.length - 1];
      if (latest) map[intentId] = latest.status;
    }
    // 意图列表里带的最近执行记录也是服务端事实（列表刷新后仍然有效）
    for (const intent of intents.value) {
      if (!map[intent.id] && intent.execution) map[intent.id] = intent.execution.status;
    }
    return map;
  });

  /** 还在推进的执行（排队 / 运行）：决定要不要继续查询执行记录 */
  const liveExecutions = computed(() => executions.value.filter((item) => executionIsLive(item)));

  /** 四种状态分开的合成视图：受理 / 理解中 / 理解完成三态 / 提交本身失败 */
  const submissionStage = computed<SubmissionStage>(() => {
    if (submitStatus.value === "submitting") return "submitting";
    const state = understandingStatus.value;
    if (state === "accepted") return "accepted";
    if (state === "understanding") return "understanding";
    if (state === "understood") return "understood";
    if (state === "needs_clarification") return "needs_clarification";
    if (state === "no_action") return "no_action";
    if (state === "failed") return "understanding_failed";
    if (submitStatus.value === "succeeded") return "accepted";
    // F10：没有回执 = 结果未知，必须与 submitStatus 的取值一一对应（不许落回 idle）
    if (submitStatus.value === "unknown") return "unknown";
    if (submitStatus.value === "failed") return "submit_failed";
    if (submitStatus.value === "empty") return "empty";
    if (submitStatus.value === "duplicate") return "duplicate";
    return "idle";
  });

  /**
   * #13 与 P1 的交界：未点「完成编辑」的草稿会在提交时被提升为正文（既有语义）。
   * 只看 board 当前内容会把「只有待提升草稿、正文还空」的合法提交误判成空提交，
   * 所以空提交门把「本次会被提升的草稿」也算作有效内容；冲突未决的草稿不算
   * （那种情况提交时会由 promoteDraftsBeforeSubmit 明确拦下并说明）。
   */
  /**
   * #13 的「有效内容」只看板面上有没有真实内容（非空白卡 / 有效关系 / 非空组），
   * 不是「相对上次保存有没有 diff」：板面上已有真实内容时再提交一次是合法动作
   * （服务端仍按 submission.diff_states 判定是否空提交），不能在这里误禁。
   */
  function boardHasAnyEffectiveContent(): boolean {
    const state = board.value;
    if (!state) return false;
    if (state.cards.some((card) => !card.deleted && cardHasEffectiveContent(card))) return true;
    if (state.links.some((link) => !link.deleted)) return true;
    if (state.groups.some((group) => !group.deleted && (group.members?.length ?? 0) > 0)) return true;
    return false;
  }

  function hasPromotableDraftContent(): boolean {
    if (!board.value) return false;
    for (const card of board.value.cards) {
      if (!cardSubmittedFor(card)) continue;
      if (!hasCardDraft(card.id)) continue;
      if (draftConflicts.value[cardDraftKey(card.id)]) continue;
      if (boardContentConflictFor(card.id)) continue;
      if (!draftDiffersFromContent(card.id, card.content)) continue;
      if (!cardDraftText(card.id).trim()) continue;
      return true;
    }
    return false;
  }

  /**
   * #13：提交门（数据层）—— 按钮禁用与 submit() 用同一口径，不许两套判定。
   * `submitBlockedReason` 为 null 才能提交；它只说明前端能确定的情况，
   * 服务端回执仍是空提交 / 重复提交的权威。
   */
  const submitBlockedReason = computed<string | null>(() => {
    // 统一提问优先于其它可提交判断：实例级全局门禁，收起 / 切页 / 切板都不解除。
    const askBlocked = questions.sendBlockedReason;
    if (askBlocked) return askBlocked;
    if (boardEditBlockedReason.value !== null) return boardEditBlockedReason.value;
    if (submitStatus.value === "submitting") return "正在提交，请等这次返回。";
    // 上一次提交明确失败 / 结果未知：允许用户立即重试（服务端仍按同一身份与真实内容判定），
    // 不能因为「当前候选看起来没有新改动」把重试入口也禁掉。
    if (submitStatus.value === "failed" || submitStatus.value === "unknown" || submitResultUnknown.value) {
      return null;
    }
    if (pendingImpact.value) return "这次改动还有待确认的影响说明，请先确认或取消。";
    // 板面还没读到但也没有读取失败（例如只挂提交区的隔离渲染）：不臆断为空，交给服务端权威。
    // 真正的读取失败由 boardEditBlockedReason 统一拦截（#20）。
    if (!board.value) return null;
    if (
      !hasEffectiveSubmissionContent(board.value, cleanState) &&
      !boardHasAnyEffectiveContent() &&
      !hasPromotableDraftContent()
    ) {
      return "没有可提交的有效改动：空白卡片本身不算内容。请先填写文字卡、勾选要参与的注释，或建立关系 / 删除卡片。";
    }
    return null;
  });
  const canSubmit = computed(() => submitBlockedReason.value === null);
  /**
   * 统一提问门禁是否生效（契约 §8）：提交按钮即使处于「上次失败可重试」态也必须禁用，
   * 不能因为 failed 态放宽成可点。它与 submitBlockedReason 同源，只做布尔收窄。
   */
  const questionSubmitBlocked = computed(() => Boolean(questions.sendBlockedReason));

  /* ------------------------------------------------------------------
   * #80：重复提交识别（数据层）
   *
   * 缺陷（E2E）：第一次提交落定后，不改内容再点提交，会 POST 新请求、submissions 多一条
   * 新受理，界面也没有「已提交过 / 没有新的改动」。
   *
   * 正确口径：已成功受理，且当前候选相对「上次成功提交的基准」没有有效改动时，
   * **不发 POST**（服务端按 clientRequestId 的幂等是最后一道保险，前端不拿它当唯一防线），
   * 状态落 duplicate，原受理记录 / 原进度入口保留。
   * 判据必须是精确事实（不能用时间 / 近似）：
   *  1) 本次会话上次成功回执的 after 快照（服务端给出的真实基准快照）；
   *  2) 刷新后本机记住的、与服务器最新成功提交同 id 的 after 快照；
   *  3) 服务端刚按当前基准算出的 pending（baselineSeq 必须与当前基准 seq 相等）。
   * 三项都证明不了就正常提交（服务端仍会按 diff_states 判 empty / duplicate）。
   * ------------------------------------------------------------------ */
  function acceptedBaselineStorageKey(forBoardId: string): string {
    return ACCEPTED_BASELINE_STORAGE_PREFIX + forBoardId;
  }
  function readAcceptedBaseline(forBoardId: string): AcceptedBaselineRecord | null {
    try {
      const raw = globalThis.localStorage?.getItem(acceptedBaselineStorageKey(forBoardId));
      if (!raw) return null;
      const parsed = JSON.parse(raw) as AcceptedBaselineRecord;
      if (!parsed || parsed.boardId !== forBoardId || !parsed.after) return null;
      return parsed;
    } catch {
      // 存储不可用 / 内容损坏：只影响刷新后的重复识别，不影响提交正确性
      return null;
    }
  }
  function rememberAcceptedBaseline(result: SubmissionResult, forBoardId: string = boardId.value): void {
    const submission = result.submission;
    if (!submission?.id || !result.after) return;
    const record: AcceptedBaselineRecord = {
      boardId: forBoardId,
      submissionId: String(submission.id),
      seq: Number(submission.seq ?? 0),
      savedAt: String(submission.createdAt ?? ""),
      after: result.after,
    };
    if (boardId.value === forBoardId) acceptedBaseline.value = record;
    try {
      globalThis.localStorage?.setItem(
        acceptedBaselineStorageKey(forBoardId),
        JSON.stringify(record),
      );
    } catch {
      // 存不进本机：本会话的重复识别仍然可用（lastSubmission 快照）
    }
  }
  /**
   * 保存回执里的 pending 是服务端**刚重算**的（相对当前成功提交基准）。
   *
   * #46（第三轮）：它属于**发起这次保存的板面**。回执迟到时当前显示的可能是另一块板面，
   * 这时只更新那块板面自己的会话，绝不把当前板面的待提交改动换成别人的。
   */
  function capturePendingFromSave(
    result: { pending?: PendingSubmissionChanges },
    ownerBoardId: string = boardId.value,
  ): void {
    if (!result?.pending) return;
    if (ownerBoardId !== boardId.value) {
      writeSaveResultToStashedSession(ownerBoardId, { pendingSubmissionChanges: result.pending });
      return;
    }
    pendingSubmissionChanges.value = result.pending;
  }
  /** 回执 / 本机快照是「投影到可见范围的快照」，还原成可求差的板面形状（只用于求差）。 */
  function snapshotAsBoardState(snapshot: Snapshot | null | undefined): BoardState | null {
    if (!snapshot) return null;
    return {
      boardId: boardId.value,
      seq: 0,
      updatedAt: "",
      cards: snapshot.cards ?? [],
      groups: snapshot.groups ?? [],
      links: snapshot.links ?? [],
      selection: snapshot.selection ?? [],
    };
  }
  /** 用来比较「有没有新改动」的基准快照：只能是能证明是**最新一次成功受理**的那份。 */
  function duplicateCompareBaseline(): { after: Snapshot; submissionId: string; seq: number } | null {
    const newest = submissions.value.find((item) => item.status === "succeeded") ?? null;
    const last = lastSubmission.value;
    if (last && last.status === "succeeded" && last.delivery?.delivered !== false && last.after) {
      const lastSeq = Number(last.submission?.seq ?? 0);
      if (!newest || newest.id === last.submission?.id || lastSeq >= Number(newest.seq ?? 0)) {
        return { after: last.after, submissionId: String(last.submission?.id ?? ""), seq: lastSeq };
      }
    }
    const remembered = acceptedBaseline.value;
    if (remembered && succeededSubmissionStillNewest(remembered, newest)) {
      return { after: remembered.after, submissionId: remembered.submissionId, seq: remembered.seq };
    }
    return null;
  }
  function succeededSubmissionStillNewest(
    remembered: AcceptedBaselineRecord,
    newest: SubmissionRecord | null,
  ): boolean {
    if (!newest) return true;
    if (newest.id === remembered.submissionId) return true;
    return Number(remembered.seq ?? 0) >= Number(newest.seq ?? 0);
  }
  /** true = 有有效改动；false = 精确证明没有；null = 证明不了（走正常提交）。 */
  function effectiveChangesSinceAccepted(): boolean | null {
    const baseline = duplicateCompareBaseline();
    if (baseline) {
      const baselineState = snapshotAsBoardState(baseline.after);
      if (!baselineState || !board.value) return null;
      return effectiveSubmissionChanges(board.value, baselineState).length > 0;
    }
    const pending = pendingSubmissionChanges.value;
    const currentBaseline = submissionBaseline.value;
    if (
      pending &&
      !pending.error &&
      currentBaseline &&
      pending.baselineSeq !== null &&
      pending.baselineSeq === currentBaseline.seq
    ) {
      return (pending.expressions ?? []).some((item) => item.kind !== "layout_only");
    }
    return null;
  }
  /** 原受理记录（没有新受理时也指向真正被受理的那一次；「查看原进度」用它）。 */
  const latestAcceptedSubmission = computed<SubmissionRecord | null>(() => {
    const last = lastSubmission.value;
    if (last && last.status === "succeeded" && last.delivery?.delivered !== false) {
      return last.submission ?? null;
    }
    return submissions.value.find((item) => item.status === "succeeded") ?? null;
  });
  const hasAcceptedSubmission = computed(
    () => latestAcceptedSubmission.value !== null || submissionBaseline.value !== null,
  );
  function shouldShortCircuitAsDuplicate(): boolean {
    if (!board.value) return false;
    const status = submitStatus.value;
    // 上一次明确失败 / 结果未知：必须允许重试（#80 语义，不能误判成重复）
    if (status === "failed" || status === "unknown" || submitResultUnknown.value) return false;
    if (status === "submitting") return false;
    if (!hasAcceptedSubmission.value) return false;
    if (pendingImpact.value || impactCheckError.value) return false;
    if (
      Object.keys(boardContentConflicts.value).length > 0 ||
      Object.keys(boardRemovalConflicts.value).length > 0
    ) {
      return false;
    }
    // 未点「完成编辑」的草稿会在提交时被提升为正文：那是真实改动，不是重复
    if (hasPromotableDraftContent()) return false;
    return effectiveChangesSinceAccepted() === false;
  }
  function markDuplicateSubmit(): void {
    submitStatus.value = "duplicate";
    submitError.value = null;
    submitNote.value =
      "已提交过：这次内容与上次成功提交相同，没有新的改动；保留了原来的受理记录，没有再次提交。";
  }

  /**
   * 只读派生（界面用，SHARED_CONTRACT §2.4）：界面**不许**另写字符串比较或自造基准。
   *
   * - `changesSinceAccepted`：相对「上次成功受理」有没有新的有效改动。
   *   true = 有；false = 精确证明没有；null = 证明不了（第一次提交 / 基准不可信）。
   * - `wouldShortCircuitAsDuplicate`：现在点提交会不会被 submit() 直接判重复（不发 POST）。
   *   与 submit() 内部走的是**同一个** shouldShortCircuitAsDuplicate()，不是第二套判定。
   */
  const changesSinceAccepted = computed<boolean | null>(() => effectiveChangesSinceAccepted());
  const wouldShortCircuitAsDuplicate = computed<boolean>(() => shouldShortCircuitAsDuplicate());

  /**
   * #03：提交区**唯一主状态**（真实轮次状态）。
   *
   * 取值与语义（详情按需展开时用 roundStatusDetail）：
   * - idle 无提交 / submitting 请求在飞 / unknown 回执未知（按原请求查证）
   * - queued 已受理、排队等理解 / processing 理解中 / replied QIO 已回复
   * - awaiting_confirm 待确认任务（需要用户确认） / failed 明确失败 / settled 终态
   *
   * 单调守卫：同一 submission+attempt 一旦到达终态，迟到的理解事实不许把它倒退成
   * 「处理中」；每次新提交 / 重试是新 attempt，可以重新推进。
   */
  /** 每轮（submission:attempt）已经到达过的最高阶段：迟到的低阶段事实不许倒退主状态。 */
  const roundPeak = new Map<string, RoundStatus>();
  /**
   * 这一轮的唯一身份：**本次受理记录**优先；还没有受理事实时用本次未决请求身份。
   *
   * 不再把 lastSubmission 排在最前：第二笔提交的查证命中不能被第一笔的受理记录顶替
   * （否则单调守卫会把第一笔的终态当成第二笔的峰值，进度永远不前进）。
   * 只有既没有本次受理、也没有未决请求时才回退到既有回执（兼容只写 lastSubmission 的调用方）。
   */
  function roundKey(): string {
    const submissionId =
      roundAcceptance.value?.submissionId ||
      pendingSubmission.value?.clientRequestId ||
      lastSubmission.value?.submission?.id ||
      "";
    const attempt = understanding.value?.attempt ?? 0;
    return submissionId + ":" + String(attempt);
  }
  function roundRank(status: RoundStatus): number {
    if (status === "idle") return 0;
    if (status === "submitting") return 1;
    if (status === "unknown") return 2;
    if (status === "queued") return 3;
    if (status === "processing") return 4;
    if (status === "replied") return 5;
    if (status === "awaiting_confirm") return 6;
    if (status === "failed") return 7;
    return 8; // settled
  }
  const roundStatusBase = computed<RoundStatus>(() => {
    if (submitStatus.value === "submitting") return "submitting";
    if (submitStatus.value === "unknown" || submitResultUnknown.value) return "unknown";
    if (submitStatus.value === "failed") return "failed";
    if (understandingStatus.value === "failed") return "failed";
    if (submitStatus.value === "duplicate" || submitStatus.value === "empty") return "settled";
    const understanding = understandingStatus.value;
    if (understanding === "accepted") return "queued";
    if (understanding === "understanding") return "processing";
    if (understanding === "needs_clarification") return "replied";
    if (understanding === "no_action") return "settled";
    if (understanding === "understood") {
      const counts = taskCountsValue.value;
      if (counts.waiting > 0 || counts.needsUser > 0) return "awaiting_confirm";
      if (counts.live > 0) return "processing";
      if (counts.finished > 0) return "settled";
      return "replied";
    }
    if (submitStatus.value === "succeeded") return "queued";
    return "idle";
  });
  const roundStatus = computed<RoundStatus>(() => {
    const base = roundStatusBase.value;
    const key = roundKey();
    if (key === ":") return base;
    const remembered = roundPeak.get(key);
    // 同一轮只升不降：刷新 / 迟到事件带来的低阶段事实不覆盖已经到达过的高阶段
    if (remembered === undefined || roundRank(base) >= roundRank(remembered)) {
      roundPeak.set(key, base);
      return base;
    }
    return remembered;
  });
  const ROUND_STATUS_LABELS: Record<RoundStatus, string> = {
    idle: "未提交",
    submitting: "提交中",
    unknown: "提交结果待确认",
    queued: "已提交，排队中",
    processing: "处理中",
    replied: "已回复",
    awaiting_confirm: "待确认",
    failed: "失败",
    settled: "已结束",
  };
  const roundStatusLabel = computed(() => {
    // #80：服务端 / 前端判定的「没有新受理」必须在主状态上直接说清楚，
    // 不能只显示笼统的「已结束」。
    if (submitStatus.value === "duplicate") return "已提交过";
    if (submitStatus.value === "empty") return "没有新的改动";
    return ROUND_STATUS_LABELS[roundStatus.value];
  });
  const roundSettled = computed(
    () => roundStatus.value === "settled" || roundStatus.value === "failed",
  );
  const roundStatusDetail = computed<string | null>(() => {
    if (submitError.value) return submitError.value;
    if (understandingError.value) return understandingError.value;
    if (submitRefreshState.value === "error" && submitRefreshError.value) {
      return `提交成功，但页面刷新失败：${submitRefreshError.value}`;
    }
    if (submitNote.value) return submitNote.value;
    if (understandingNote.value) return understandingNote.value;
    return null;
  });

  /**
   * 第四轮返修 2：本轮回复与整轮结束都按**受理回执 / 精确查证给出的真实 turnId** 认领。
   *
   * 直接回执与查证是同一份事实；没有 turnId 时保持空串，界面回退到既有理解状态判定
   * （不猜、不按时间近似）。
   */
  const roundReplyTurnId = computed<string>(() => {
    /**
     * 只认**本次受理记录**：直接回执与查证命中都写它，历史 lastSubmission 不参与。
     * 兼容：没有任何本次受理记录、也没有更晚的未决请求时，既有回执仍是这一轮的受理事实
     * （只设置 lastSubmission 的调用方不因此失效）。
     */
    const current = roundAcceptance.value;
    if (current) return String(current.turnId ?? "").trim();
    if (!pendingSubmission.value) {
      return String(lastSubmission.value?.delivery?.turnId ?? "").trim();
    }
    return "";
  });
  /**
   * 这一轮的第一段**可见且正文非空**的助手回复是否已经出现。
   *
   * true = 已经收到回复：提交区不再停在「已提交，处理中…」（首段出现不是整轮完成）。
   */
  const roundReplySeen = computed<boolean>(() => {
    const turnId = roundReplyTurnId.value;
    if (!turnId) return false;
    const session = useSessionStore();
    return (session.messages ?? []).some(
      (message) =>
        String(message?.role ?? "") === "assistant" &&
        String(message?.turnId ?? "").trim() === turnId &&
        String(message?.content ?? "").trim().length > 0,
    );
  });
  /**
   * 这一轮是否已经收到**真实结束事件**（TURN_END 的权威事实 / endTurn）。
   *
   * 整轮完成只以它为准：首段回复出现 ≠ 本轮结束。
   */
  const roundReplyEnded = computed<boolean>(() => {
    const turnId = roundReplyTurnId.value;
    if (!turnId) return false;
    const session = useSessionStore();
    if (session.turnFacts && session.turnFacts[turnId]) return true;
    return (session.endedTurnIds ?? []).includes(turnId);
  });

  /**
   * 浮层开合状态（本轮前端改版）。
   *
   * `auxOpen` 是上一版常驻右侧栏的开关，改版后不再有右侧栏，保留字段只为兼容旧引用，
   * 新代码不要再用它。
   */
  const auxOpen = ref(true);
  /** 右下悬浮聊天是否展开（收起不清消息、不删草稿、不打断对话） */
  const chatOpen = ref(false);
  /**
   * 第三轮返修 2 / 第四轮返修 1：这一次提交的回复到达时自动展开一次对话。
   *
   * - 只在受理回执（或按同一身份的精确查证）给出**真实 turnId** 后布防；
   *   板面与话题取**发起这次提交时**的归属（不再读回执到达那一刻的当前话题），
   *   轮次取服务端返回的 turnId（服务端回显板面与发起板面不一致时不布防）；
   * - 第一段「可见且正文非空」的助手回复到达即展开，之后只标记已消费一次；
   * - 用户手动收起、后续流式片段、同身份回执重放、历史回填都不会再打开；
   *   在别的板面 / 别的话题里也不抢当前画面，回到发起话题后仍只展开一次；
   * - 回复先于回执到达：布防时立刻用当前消息核对一次。
   */
  interface ReplyAutoExpandTarget {
    turnId: string;
    boardId: string;
    topicId: string;
    expanded: boolean;
  }
  const replyAutoExpandTarget = ref<ReplyAutoExpandTarget | null>(null);
  /** 已经消费过的轮次（板面 + turnId）：同身份回执重放不许把用户已经收起的对话再打开。 */
  const replyAutoExpandConsumed = new Set<string>();
  const REPLY_AUTO_EXPAND_CONSUMED_LIMIT = 50;
  function replyAutoExpandKey(ownerBoardId: string, turnId: string): string {
    return ownerBoardId + "\u0000" + turnId;
  }
  function consumeReplyAutoExpand(target: ReplyAutoExpandTarget): void {
    replyAutoExpandTarget.value = { ...target, expanded: true };
    replyAutoExpandConsumed.add(replyAutoExpandKey(target.boardId, target.turnId));
    if (replyAutoExpandConsumed.size > REPLY_AUTO_EXPAND_CONSUMED_LIMIT) {
      const oldest = replyAutoExpandConsumed.values().next().value;
      if (typeof oldest === "string") replyAutoExpandConsumed.delete(oldest);
    }
  }
  /**
   * 布防「本轮首段可见回复自动展开」。
   *
   * `ownerBoardId` / `ownerTopicId` 是**发起这次提交时**的板面与话题（服务端回执只补充轮次，
   * 不能改写归属）；同一轮已经展开过时直接忽略（同身份回执重放不再打开）。
   */
  function armReplyAutoExpand(
    turnId: string | null | undefined,
    ownerBoardId: string,
    ownerTopicId: string | null | undefined,
  ): void {
    const id = String(turnId ?? "").trim();
    const boardKey = String(ownerBoardId ?? "").trim();
    if (!id || !boardKey) return;
    if (replyAutoExpandConsumed.has(replyAutoExpandKey(boardKey, id))) return;
    const target: ReplyAutoExpandTarget = {
      turnId: id,
      boardId: boardKey,
      topicId: String(ownerTopicId ?? "").trim(),
      expanded: false,
    };
    replyAutoExpandTarget.value = target;
    // 兼容「回复先于回执」：布防时该轮回复已经在会话里，直接按同一规则展开一次。
    const session = useSessionStore();
    noteConversationMessages(session.messages, session.currentTopicId);
  }
  /**
   * 受理事实 → 回复布防（第四轮返修 1）：**直接回执与查证成功共用这一条路径**。
   *
   * 只认服务端明确给出的 turnId；服务端回显的板面必须与发起板面一致
   * （不一致 = 不是这次提交的轮次，不猜）。板面 / 话题用发起时的归属。
   */
  function armReplyAutoExpandFromDelivery(
    delivery: { turnId?: string | null; boardId?: string | null } | null | undefined,
    ownerBoardId: string,
    ownerTopicId: string | null | undefined,
  ): void {
    const turnId = String(delivery?.turnId ?? "").trim();
    if (!turnId) return;
    const claimedBoard = String(delivery?.boardId ?? "").trim();
    if (claimedBoard && claimedBoard !== String(ownerBoardId ?? "").trim()) return;
    armReplyAutoExpand(turnId, ownerBoardId, ownerTopicId);
  }
  /** 话题归属的解析结果：known=false 表示没有任何可信依据，绝不能拿当前话题猜。 */
  interface ResolvedOwnerTopic {
    known: boolean;
    topicId: string;
  }
  /**
   * 可信的服务端绑定（delivery 形态）：板面 / 提交都必须是**这一次**的，且服务端明确给出
   * 话题字段（空串也是明确事实），才允许补足旧台账缺失的话题归属。
   */
  function trustedTopicFromDelivery(
    delivery:
      | { boardId?: string | null; submissionId?: string | null; topicId?: string | null }
      | null
      | undefined,
    ownerBoardId: string,
    expectedSubmissionId?: string | null,
  ): ResolvedOwnerTopic | null {
    if (!delivery) return null;
    const claimedBoard = String(delivery.boardId ?? "").trim();
    if (!claimedBoard || claimedBoard !== String(ownerBoardId ?? "").trim()) return null;
    const claimedSubmission = String(delivery.submissionId ?? "").trim();
    const expected = String(expectedSubmissionId ?? "").trim();
    if (claimedSubmission && expected && claimedSubmission !== expected) return null;
    if (typeof delivery.topicId !== "string") return null;
    return { known: true, topicId: delivery.topicId.trim() };
  }
  /** 可信的服务端绑定（提交—turn binding 形态）：旧记录可由它补回原话题。 */
  function trustedTopicFromTurnBinding(
    binding:
      | {
          boardId?: string | null;
          submissionId?: string | null;
          resumeState?: { topicId?: unknown } | null;
        }
      | null
      | undefined,
    ownerBoardId: string,
    expectedSubmissionId?: string | null,
  ): ResolvedOwnerTopic | null {
    if (!binding) return null;
    const claimedBoard = String(binding.boardId ?? "").trim();
    if (!claimedBoard || claimedBoard !== String(ownerBoardId ?? "").trim()) return null;
    const claimedSubmission = String(binding.submissionId ?? "").trim();
    const expected = String(expectedSubmissionId ?? "").trim();
    if (claimedSubmission && expected && claimedSubmission !== expected) return null;
    const topic = binding.resumeState?.topicId;
    if (typeof topic !== "string" || !topic.trim()) return null;
    return { known: true, topicId: topic.trim() };
  }
  /**
   * 本轮回复自动展开的发起话题：本机台账记下的可信话题优先；旧台账没有话题时，
   * 只接受服务端明确绑定的话题；两者都没有就**跳过自动展开**（保留查证结果，不猜）。
   */
  function resolveOwnerTopicForRound(
    ownerBoardId: string,
    expectedSubmissionId?: string | null,
    delivery?: { boardId?: string | null; submissionId?: string | null; topicId?: string | null } | null,
    turnBinding?: {
      boardId?: string | null;
      submissionId?: string | null;
      resumeState?: { topicId?: unknown } | null;
    } | null,
  ): ResolvedOwnerTopic {
    const owner = readSubmissionFor(ownerBoardId);
    if (owner.ownerTopicKnown) {
      return { known: true, topicId: String(owner.ownerTopicId ?? "") };
    }
    return (
      trustedTopicFromDelivery(delivery, ownerBoardId, expectedSubmissionId) ??
      trustedTopicFromTurnBinding(turnBinding, ownerBoardId, expectedSubmissionId) ?? {
        known: false,
        topicId: "",
      }
    );
  }
  /** 服务端补足的话题归属写回原板面会话（只影响后续展开判定，不改提交事实）。 */
  function rememberOwnerTopic(ownerBoardId: string, topic: ResolvedOwnerTopic): void {
    if (!topic.known) return;
    const owner = readSubmissionFor(ownerBoardId);
    if (owner.ownerTopicKnown && String(owner.ownerTopicId ?? "") === topic.topicId) return;
    patchSubmissionFor(ownerBoardId, {
      ownerTopicId: topic.topicId,
      ownerTopicKnown: true,
    });
  }
  /**
   * 会话消息变化入口（页面只负责把当前消息与话题传进来，判定只在这里）。
   * 返回 true = 这次真的自动展开了（调用方可据此做滚动等后续处理）。
   */
  function noteConversationMessages(
    messages: { role?: string; content?: string; turnId?: string | null }[],
    currentTopicId?: string | null,
  ): boolean {
    const target = replyAutoExpandTarget.value;
    if (!target || target.expanded) return false;
    if (boardId.value !== target.boardId) {
      // 用户已经切到别的板面：这次异步结果留在原板面，不再抢当前画面。
      consumeReplyAutoExpand(target);
      return false;
    }
    const topicId = String(currentTopicId ?? "");
    if (target.topicId && topicId !== target.topicId) {
      // 不在发起话题里：不抢另一个话题的画面，也不消费这次机会（回到发起话题仍可展开一次）。
      return false;
    }
    const hit = (messages ?? []).some(
      (message) =>
        String(message?.role ?? "") === "assistant" &&
        String(message?.turnId ?? "").trim() === target.turnId &&
        String(message?.content ?? "").trim().length > 0,
    );
    if (!hit) return false;
    consumeReplyAutoExpand(target);
    chatOpen.value = true;
    return true;
  }
  /** 顶部「任务」浮层是否展开（批量入口也落到这同一个面板） */
  const tasksOpen = ref(false);
  /**
   * 展开预览的卡片 id（契约 2026-10-12 §3.5 / §3.6）：**只在前端内存**的查看状态。
   *
   * 展开、让位、收起都只是「这张卡这一帧画多大」：
   * 不写板面状态（board.cards 的 x/y/w/h 不动）、不产生表达（连 layout_only 都没有）、
   * 不触发模型理解 / 任务暂停、不排保存、不发请求。让位几何由
   * `interactive/cardLayout.ts` 的纯函数算，这里只保存「哪几张卡在展开」。
   */
  const expandedCards = ref<Set<string>>(new Set());

  /**
   * 这张卡是不是「附件是图片的文件卡」——判定只有一份口径：
   * materials.cardAttachmentIsImage（内部复用 isPreviewableImageName），不按 kind 判
   * （类型里已经没有 kind="image"）。
   *
   * 卡片不在板面上时返回 false：既有行为不变（不认识的 id 仍由调用方自己决定）。
   */
  function cardIsImageMaterial(cardId: string): boolean {
    const card = board.value?.cards.find((item) => item.id === cardId);
    if (!card) return false;
    return cardAttachmentIsImage(card.meta, card.kind);
  }

  /** 展开列表里真正可阅读的 id（图片一律不算，BoardCanvas 的临时布局也读这个出口）。 */
  function readableExpandedIds(): string[] {
    return [...expandedCards.value].filter((id) => !cardIsImageMaterial(id));
  }

  /**
   * 展开 / 收起这张卡的预览主体；返回切换后的状态（true = 现在展开着）。
   *
   * 图片卡没有卡片内阅读态：**不加入**展开列表，也如实返回 false（不假成功）。
   */
  function toggleCardPreview(cardId: string): boolean {
    if (!cardId) return false;
    if (cardIsImageMaterial(cardId)) {
      if (expandedCards.value.has(cardId)) {
        const cleaned = new Set(expandedCards.value);
        cleaned.delete(cardId);
        expandedCards.value = cleaned;
      }
      return false;
    }
    const next = new Set(expandedCards.value);
    const opened = !next.has(cardId);
    if (opened) next.add(cardId);
    else next.delete(cardId);
    expandedCards.value = next;
    return opened;
  }

  /** 收起所有展开的预览；返回这一次真的收起了几张（图片不算数）。 */
  function collapseAllPreviews(): number {
    const readable = readableExpandedIds().length;
    if (expandedCards.value.size) expandedCards.value = new Set();
    return readable;
  }

  /** 这张卡现在是否展开着预览（模板里读它才会跟着 Set 变化重渲染）；图片永远为 false。 */
  function isCardPreviewExpanded(cardId: string): boolean {
    if (!expandedCards.value.has(cardId)) return false;
    return !cardIsImageMaterial(cardId);
  }

  /**
   * 保存一张卡片的**阅读位置**（页码 / 幻灯片 / 工作表 / 行 / 缩放）。
   *
   * 三条边界：
   * 1. 位置按「附件 + 文件版本」归属，服务端在 attachmentId 与卡片不一致时回 409；
   * 2. 写它**不是**板面改动：不产生表达、不改板面版本、不排队保存、不触发模型（契约 §3.5 / §3.6）；
   * 3. 失败不打断阅读：只把原因写进 previewPositionError，界面据此如实显示（没有假成功）。
   */
  const previewPositionError = ref<string | null>(null);

  async function savePreviewPosition(
    cardId: string,
    item: { attachmentId: string; version: string; position: PreviewPosition },
  ): Promise<boolean> {
    if (!cardId || !item?.attachmentId || !item.version) return false;
    try {
      await putBoardPreviewPosition(boardId.value, cardId, item);
      previewPositionError.value = null;
      return true;
    } catch (err) {
      previewPositionError.value = err instanceof Error ? err.message : String(err);
      return false;
    }
  }

  /** 展开顺序 = 让位处理顺序：直接喂给 planExpandedLayout 的 expanded（图片不算）。 */
  const expandedCardIds = computed<string[]>(() => readableExpandedIds());
  /** 展开中的预览数量（界面据此显示「收起全部预览」；图片不算）。 */
  const previewExpandedCount = computed<number>(() => readableExpandedIds().length);

  /**
   * 板面变化后重新判定类型：**只移除**「已经变成图片卡」的 id，
   * 不关闭其它文件正在进行的阅读（PDF 换成图片必须退出原有展开态；
   * 图片换成 PDF 之后可以重新展开并恢复阅读）。
   *
   * flush: "sync" —— 与板面写入同步完成，界面不会有一帧把图片画成阅读态。
   */
  watch(
    board,
    () => {
      if (!expandedCards.value.size) return;
      const next = new Set<string>();
      let changed = false;
      for (const id of expandedCards.value) {
        if (cardIsImageMaterial(id)) {
          changed = true;
          continue;
        }
        next.add(id);
      }
      if (changed) expandedCards.value = next;
    },
    { flush: "sync" },
  );
  /**
   * 板面当前的指针模式：工具栏是控制面、画布是执行面，两边共用同一份状态。
   * 这是**查看状态**：切换模式不形成表达、不调用 QIO、不触发保存。
   */


  /** 保存前的影响确认：这次改动会影响这些执行中的任务，等用户决定 */
  const pendingImpact = ref<{
    /**
     * #46（第四轮）：这份确认属于**哪块板面**、哪一次候选。
     * 消费确认（confirmImpact）时必须仍是当前板面，别的板面暂存的确认不能被当前板面消费。
     */
    boardId: string;
    affected: { intentId: string; title: string; materials: string[]; consequence: string }[];
    /** 这次预判针对的候选内容（确认消费时按内容核对，切板/合并后版本号会被重新赋值）。 */
    candidateKey?: string;
    /** 这次预判针对的候选版本（M4/08 路径2）：确认只对这一版有效 */
    previewRev: number;
    /** 这次预判针对的已保存板面版本 */
    stateVersion: number;
    /** 服务端预判句柄（C 的 M4 协议）：有就带上，服务端据此拒绝过期确认 */
    checkId?: string;
    /**
     * R5：兜底/重新说明时给用户看的一句补充（例如「重新核对后范围与刚才不同」）。
     * 正常的保存前预判不带它，界面按原样展示受影响任务。
     */
    note?: string;
  } | null>(null);
  /** 保存后服务端回报「因为这些改动被暂停的任务」 */
  const materialPaused = ref<Intent[]>([]);
  /** 最近一次**真的落库**的保存所暂停的任务（N2：只有它能支撑「任务已暂停」的表述） */
  const lastSavePaused = ref<Intent[]>([]);
  let impactConfirmed = false;
  /**
   * 影响预判失败的真实原因（08）：预判失败时保存暂停，候选保留，等用户重试。
   * 这里不与 saveError 混用：一个是「保存」，一个是「保存前的预判」。
   */
  const impactCheckError = ref<string | null>(null);
  /**
   * 板面候选的版本记账（M1，收尾轮契约）：
   * - `boardLocalRev`：每产生一个新候选（commit/undo/redo/load）就 +1；
   * - `boardCleanRev`：当前板面与服务器一致的那一版的 localRev（刚读过 / 保存刚被确认）。
   * `boardLocalRev > boardCleanRev` ⟺ 有未保存的本地候选（与 dirty 同步维护）。
   * 任何旧回执、旧读取落地前都要用这对计数器判断「它读的版本是不是还是当前事实」。
   */
  let boardLocalRev = 0;
  let boardCleanRev = 0;
  /**
   * R2：正式板面读取的代次记账。
   * - `boardReadSeq`：每发起一次 GET 就 +1（请求发出时刻的读取代次）；
   * - `boardReadAppliedSeq`：已经真正落地过的最大读取代次。
   * 两次 GET 乱序返回时，只有代次更新（且期间板面没有被推进）的那次算数。
   */
  let boardReadSeq = 0;
  let boardReadAppliedSeq = 0;
  /**
   * #46（第九轮，第 4 项）：每块板面**最近一次实际采纳的服务器读取事实** {readSeq, seq}。
   *
   * 只有真正落到板面事实的读取才记录（被取代的旧读取 / 只合并草稿的读取不记录）——
   * 撤回重试据此证明「本次回读确实被采纳，并且服务器版本已经到达撤回基线」，
   * 而不是拿界面缓存里的 knownServerSeq 冒充本次回读依据。
   */
  const boardReadAdoption = new Map<string, { readSeq: number; seq: number }>();
  function recordBoardReadAdoption(forBoardId: string, readSeq: number, seq: number): void {
    const known = boardReadAdoption.get(forBoardId);
    // 读取代次只增不减：迟到的旧读取不许把采纳事实退回去
    if (known && known.readSeq > readSeq) return;
    boardReadAdoption.set(forBoardId, { readSeq, seq });
  }
  function adoptedReadFor(forBoardId: string): { readSeq: number; seq: number } | null {
    return boardReadAdoption.get(forBoardId) ?? null;
  }
  /**
   * #46：内存里的板面内容是在**哪块板面**下建立的（读取落地 / 保存回执 / 撤回恢复 / 提交）。
   *
   * 这是「已加载板面的真实身份」：`selectBoard()` 只改 boardId，不改它 ——
   * 切回 A 但 A 还没读到时，boardId 已是 A、内容身份仍是上一块板面，回执据此判定「未加载」。
   * 不用 `board.value.boardId` 单独判定：界面夹具会直接摆一块板面内容，
   * 那种内容同样属于当前板面，不该被误判成「未加载」。
   */
  let boardContentBoardId = boardId.value;
  /**
   * #46：内存里的板面内容是不是「读取失败时补的空占位」。
   *
   * 空占位的 boardId 就是当前板面 id，但它不是读到过的内容：回执不许写进去。
   */
  let boardContentIsPlaceholder = false;
  /**
   * #46：正在读取的板面（按板面计数）。
   *
   * 回执到达时原板面还在读 → 等这次读取落定再决定写不写板面；
   * 绝不把回执写进内存里碰巧还留着的另一块板面内容。
   */
  const boardReadsInFlight = new Map<string, number>();
  /** #46：等原板面加载完成的回执（按板面分组；读取落定 / 板面身份变化时唤醒并重新判定）。 */
  const boardReadyWaiters = new Map<string, Set<() => void>>();
  /**
   * #46（第二轮）：**每块板面自己的待保存状态**。
   *
   * 缺陷：上一轮只修好了「回执写进哪块板面」，但待保存候选仍是一份全局状态
   * （board.value / dirty / boardLocalRev / cleanState / knownServerSeq / 冲突 / 影响确认）。
   * 于是「A 上传 → 切到 B 新增卡（B 的候选还没保存）→ 切回 A 并延迟 A 的读取」时，
   * A 的读取落地会把 **B 的候选**合并进 A 的服务端结果，再把合并结果标记成 A ——
   * 发往 A 的保存请求里就带上了 B 的卡片。
   *
   * 正确口径：待保存内容属于**它被编辑时的那块板面**。切换板面时把当前板面的候选
   * 整体存进这里（连同版本记账、冲突、影响确认与保存状态），切回来时再取回；
   * 保存请求的目标板面永远来自「这份候选的归属」，不是「此刻的 boardId」。
   */
  interface BoardSaveSession {
    /** 这份候选属于哪块板面（保存请求的目标板面就是它）。 */
    boardId: string;
    /** 候选内容（含未保存改动）。 */
    board: BoardState;
    /** 与服务器一致的那一版（撤回 / 冲突合并的基线）。 */
    cleanState: BoardState | null;
    boardLocalRev: number;
    boardCleanRev: number;
    knownServerSeq: number;
    boardReadAppliedSeq: number;
    dirty: boolean;
    saveStatus: SaveStatus;
    saveError: string | null;
    /** 这块板面自己的「保存前预判失败」原因（别的板面的预判失败不许显示在这里）。 */
    impactCheckError: string | null;
    lastSavedAt: string | null;
    lastOpLabel: string;
    undoStack: string[];
    redoStack: string[];
    boardContentConflicts: Record<string, { local: string; server: string }>;
    boardRemovalConflicts: Record<string, { kind: "group" | "link"; id: string; server: Record<string, unknown> }>;
    pendingImpact: {
      boardId: string;
      affected: { intentId: string; title: string; materials: string[]; consequence: string }[];
      candidateKey?: string;
      previewRev: number;
      stateVersion: number;
      checkId?: string;
      note?: string;
    } | null;
    impactConfirmed: boolean;
    pendingConfirm: { checkId: string; stateVersion?: number } | null;
    confirmedCheck: { checkId: string; savedSeq: number } | null;
    localCheckedChoices: Map<string, boolean>;
    localParticipationChoices: Map<string, Participation>;
    /** 这块板面自己的保存防抖计时器（切走时清掉，切回来按需重排）。 */
    saveTimer: ReturnType<typeof setTimeout> | null;
    /**
     * #46（第三轮）：这块板面的「未提交的有效改动」（服务端在保存回执里重算）。
     *
     * 它属于板面：B 的保存回执迟到时只更新 B，不许把 A 的待提交改动换成 B 的。
     */
    pendingSubmissionChanges: PendingSubmissionChanges | null;
    /** 这块板面的「上次成功提交基准」—— 与上面的 pending 必须配对使用（同一板面）。 */
    submissionBaseline: { seq: number; submittedAt: string } | null;
    /** #46（第七轮）：这块板面上一次保存回执真实暂停的任务（确认结果按它如实说明）。 */
    lastSavePaused: Intent[];
    /** #46（第八轮，第 1 项）：这次保存失败时失败版本是否仍是当前候选（是才保留停止自动重发）。 */
    failureHoldsForCurrentCandidate: boolean;
  }
  /** 按板面 id 存起来的待保存会话（只有「切走时还有未保存内容」的板面才会在这里）。 */
  const boardSaveSessions = new Map<string, BoardSaveSession>();
  /**
   * R29：已知的「板面 → 真实话题」绑定（按板面记，不随当前板面切换丢失）。
   *
   * 保存 / 提交按**这份候选的归属板面**取话题 id：切走后发出的保存也带着它自己那个话题，
   * 绝不用新板面的话题（那会被服务端按 board_topic_mismatch 正确拒绝）。
   */
  const boardTopicById = new Map<string, string>();

  /** 某块板面已知的真实话题；当前板面用内存里的权威值，切走的板面用记下的绑定。 */
  function topicIdForBoard(targetBoardId: string): string {
    if (!targetBoardId) return "";
    if (targetBoardId === boardId.value) return topicId.value;
    return boardTopicById.get(targetBoardId) ?? "";
  }

  /** 记住某块板面属于哪个话题；只写绑定关系，不改板面内容、版本与保存状态。 */
  function rememberBoardTopic(targetBoardId: string, value: string): void {
    if (!targetBoardId) return;
    const clean = String(value ?? "").trim();
    if (clean) boardTopicById.set(targetBoardId, clean);
    else boardTopicById.delete(targetBoardId);
    if (targetBoardId === boardId.value) topicId.value = clean;
  }

  /**
   * 这个真实话题是不是**已经属于别的板面**。
   *
   * 只用于提交入口最后一道保守判断：一个话题在服务端只绑一块板（一话题一板），
   * 所以它已经被另一块板面认领时，绝不是当前这块板面的归属 —— 宁可如实「不知道」，
   * 也不能拿别的板面的话题去提交（那会被服务端按 board_topic_mismatch 正确拒绝）。
   */
  function topicBoundToOtherBoard(candidateTopicId: string, targetBoardId: string): boolean {
    const wanted = String(candidateTopicId ?? "").trim();
    if (!wanted) return false;
    for (const [boundBoardId, boundTopicId] of boardTopicById) {
      if (boundBoardId !== targetBoardId && boundTopicId === wanted) return true;
    }
    return false;
  }
  /**
   * 用户已确认的影响检查句柄（M4）：
   * - `pendingConfirm` 在用户点「确认」后设置，随这一次保存的 PUT 一起提交；
   * - `confirmedCheck` 记录「哪一次确认授权了哪个已保存版本」，只有板面自那以后没有新改动时
   *   才允许在提交时把它作为 confirmedCheckId 带上（避免拿过期授权去提交）。
   */
  let pendingConfirm: { checkId: string; stateVersion?: number } | null = null;
  let confirmedCheck: { checkId: string; savedSeq: number } | null = null;

  /**
   * 本轮（F1/F3/N5）的**版本事实基线**：最近一次「与服务器一致」的正式板面快照。
   *
   * 为什么需要它：取消撤回、跨页面合并、以及「用户到底改过哪些字段」的判定，
   * 都要有一个「用户改动之前是什么样」的参照。没有它就只能整块覆盖或整块拒绝，
   * 也就是本轮的 F1（取消后新操作仍带着被取消的正文）与 F3（候选永远带旧 seq）。
   */
  let cleanState: BoardState | null = null;

  /**
   * 保存生命周期的代次（N1）：一次保存 = 影响检查 → 写入 → 回执。
   * 任何 await 之后只要发现已经有更新的保存开始（或候选已经不是当初那一版），
   * 这一次就**不许再发出旧候选**。
   *
   * #46（第三轮）：代次按**板面**记账 —— A 发起一次保存不许把 B 正在飞的请求判成「被取代」。
   */
  const saveTokenByBoard = new Map<string, number>();
  function nextSaveTokenFor(targetBoardId: string): number {
    const next = (saveTokenByBoard.get(targetBoardId) ?? 0) + 1;
    saveTokenByBoard.set(targetBoardId, next);
    return next;
  }
  function saveTokenFor(targetBoardId: string): number {
    return saveTokenByBoard.get(targetBoardId) ?? 0;
  }

  /**
   * 已知的服务器已保存版本（只增不减）：判据是「这次读到的比已知的新吗」。
   * 迟到的读取（比已知版本旧）绝不许用来回退板面事实（F3/R2 共用）。
   */
  let knownServerSeq = 0;

  /**
   * F01/C1：草稿通道的服务端存簿版本（rev）与逐键版本。
   *
   * 客户端据此在保存时证明「这次更新 / 删除基于哪一版」；
   * 服务端回执里的 rev 是**只增不减**的存簿事实，迟到的回执不许把它退回去。
   */
  let serverDraftRev: number | null = null;
  const serverDraftKeyVersions = new Map<string, number>();

  /**
   * 「勾选」是按对象记录的修改代次（N5）：提交成功回报 checkedCleared 时，
   * 只有**用户没有在等待期间自己重新勾选**的那一条才能被这次清理取消。
   */
  let checkedMutationSeq = 0;
  const cardCheckedSeq = new Map<string, number>();
  /**
   * N5：用户自己做出的、**还没被服务器事实确认**的勾选选择。
   * 服务器上的旧回执/迟到的读取不许取消它；只有当服务器事实与它一致
   * （保存成功、或提交回执与读取都能证明服务器已经这么记）时才清掉这条记录。
   */
  const localCheckedChoices = new Map<string, boolean>();
  /**
   * Phase 2 §5.1：参与状态是唯一事实源。用户做过的参与选择（还没被服务器事实确认）在这里留一份：
   * 旧后端的「提交成功清勾选」只回 checked=false，不能因此把参与状态也清掉
   * —— 界面显示的范围与服务端后续保存必须仍是用户选的那一份。
   */
  const localParticipationChoices = new Map<string, Participation>();
  /**
   * 本页**自己**最后成功写下的本机记录版本（每个草稿键）。
   * 用于在重试补写本机副本时判断「磁盘上的是不是另一个页面写下的更新记录」——
   * 能证明是别人的更新版本就保留它，绝不覆盖（F2 的同类保护，针对写入而不是删除）。
   */
  const draftLocalWrittenVersion = new Map<string, number>();

  /**
   * 正式的**内容冲突**（F3）：本页候选与服务器上同一张卡片的正文都被改过。
   * 必须由用户明确选择保留哪一份，绝不静默覆盖（界面入口见 resolveBoardContentConflict）。
   */
  const boardContentConflicts = ref<Record<string, { local: string; server: string }>>({});

  /**
   * F07：本地删除（解散组 / 删除关联）与服务器对**同一对象**的实质修改相撞。
   *
   * 键是对象 id；值里保留服务器上那一份的完整依据。未解决之前不许保存
   * （保存会把删除写上去 = 丢掉对方的修改；直接复活 = 静默撤销用户的删除），
   * 由用户明确选择「保持删除」或「恢复服务器版」。
   */
  const boardRemovalConflicts = ref<
    Record<string, { kind: "group" | "link"; id: string; server: Record<string, unknown> }>
  >({});

  /**
   * 取消撤回的恢复状态（F1）：active=true 表示「服务器事实还没落地确认这次撤回」。
   * 界面据此**不许**宣称「已撤回」；reason 是回读失败的真实原因，可重试。
   */
  /**
   * #46（第六轮）：撤回的恢复状态**按板面**记：B 的撤回读取在飞时切到 A 再撤回，
   * A 的结果只属于 A；B 的迟到失败也只写回 B，不覆盖 A 的撤回结果。
   */
  /**
   * #46（第七轮）：撤回状态必须是**响应式**的。
   *
   * 缺陷：这里原来是普通 Map，computed 只依赖 boardId —— 撤回读取成功、状态被改写后
   * computed 不会重算，界面一直读到 active=true（f1-cancel-recovery 在 6b1bbd9 通过、
   * 在 0dbc387 失败的那条回归）。改成 ref 记录后，settle 一次就触发重算。
   *
   * opSeq：这次撤回操作的代次。迟到回执只结算**它自己那一次**撤回，
   * 不会把同板后来开始的新撤回判成已完成。
   */
  interface CancelRecoveryState {
    boardId: string;
    active: boolean;
    reason: string | null;
    opSeq: number;
    /**
     * #46（第八轮，第 8 项）：这次撤回退回的「与服务器一致」版本（cleanState 的 seq）。
     * 通用读取 / 保存要确认这次撤回，必须证明服务器事实已经到达这个版本 ——
     * 只看到「读取成功 / 保存成功」不能证明是这次撤回对应的板面状态。
     * 0 = 当时没有可用的版本依据（不按版本拦，仍按操作代次核对）。
     */
    expectSeq: number;
  }
  const cancelRecoveryByBoard = ref<Record<string, CancelRecoveryState>>({});
  let cancelRecoveryOpSeq = 0;
  const cancelRecovery = computed<CancelRecoveryState | null>(
    () => cancelRecoveryByBoard.value[boardId.value] ?? null,
  );

  /**
   * 被用户关闭（取消/再次查看之前的暂缓）的「剩余撤回决定」提示（N3）。
   * 键是 intentId：同一会话内不因任务列表更新反复打断；页面刷新后 store 重建，
   * 服务端若仍有 pendingDecision 会重新提醒（那时它仍然是真实未处理的决定）。
   */
  const revertDecisionDismissed = ref<Record<string, true>>({});
  const revertDecisionStates = ref<Record<string, { status: "idle" | "pending" | "error"; error: string | null }>>(
    {},
  );

  const undoStack = ref<string[]>([]);
  const redoStack = ref<string[]>([]);
  const canUndo = computed(() => undoStack.value.length > 0);
  const canRedo = computed(() => redoStack.value.length > 0);

  const pendingIntents = computed(() =>
    intents.value.filter((item) =>
      ["pending", "needs_update", "waiting_dependency", "waiting_confirm"].includes(item.status),
    ),
  );
  const activeIntents = computed(() =>
    intents.value.filter((item) => ["running", "paused"].includes(item.status)),
  );
  const settledIntents = computed(() =>
    intents.value.filter((item) => ["done", "rejected", "failed", "cancelled"].includes(item.status)),
  );
  /** 需要处理的任务（执行中 / 已暂停），顶部「任务」入口显示它们的数量 */
  const runningIntents = computed(() => activeIntents.value);
  /** 已结束的任务（已完成 / 已拒绝 / 失败 / 已取消） */
  const finishedIntents = computed(() => settledIntents.value);
  /** 按批分组后的全部批次（契约 §8.5：不同批次不累加） */
  const batches = computed(() => groupIntentsByBatch(intents.value));
  /** 只有「同一批等待审批 ≥4」才需要批量列表 */
  const listBatches = computed(() => batchesWithList(intents.value));
  /** 顶部「任务」入口的数量：等待审批之外的、用户还需要关注的任务 */
  const taskCount = computed(() => activeIntents.value.length + settledIntents.value.length);

  /* ------------------------------------------------------------------
   * F03：任务行 / 批量对象 = 唯一一份（由新链视图 + 旧链清单 + 执行记录合成）
   *
   * 界面显示、数量、暂停 / 继续 / 取消 / 批准 / 拒绝的资格都读这一份，
   * 不会出现「两份互不更新的列表分别驱动界面和操作资格」。
   * ------------------------------------------------------------------ */
  const taskRows = computed<TaskRow[]>(() =>
    buildTaskRows({
      views: intentViews.value.map((view) => ({
        intentId: String(view.intent_id ?? ""),
        title: String(view.title ?? ""),
        status: String(view.status ?? ""),
        version: Number(view.version ?? 0),
        legacyStatus:
          typeof view.raw_legacy_status === "string" && view.raw_legacy_status
            ? view.raw_legacy_status
            : null,
        authorizationValid:
          typeof view.authorization_valid === "boolean" ? view.authorization_valid : null,
      })),
      legacy: intents.value.map((intent) => ({
        intentId: String(intent.id ?? ""),
        title: String(intent.title ?? ""),
        status: String(intent.status ?? ""),
        version: Number((intent as { version?: number }).version ?? 0),
      })),
      executionStatus: executionStatus.value,
    }),
  );
  const taskCountsValue = computed(() => taskCounts(taskRows.value));
  const runningTaskCount = computed(() => taskCountsValue.value.live);
  const pendingTaskCount = computed(() => taskCountsValue.value.waiting);
  const recoverableIntentCount = computed(
    () => taskRows.value.filter((row) => row.recoverable).length,
  );
  /** 还有需要跟踪的任务（执行中 / 已暂停）：页面据此提示「任务仍在推进」。 */
  const hasActiveTasks = computed(() =>
    taskRows.value.some((row) => row.bucket === "live" || row.bucket === "paused"),
  );
  const exhaustedRetryIntentCount = computed(
    () =>
      intentViews.value.filter((view) => {
        const retry = (view as { retry?: { status?: string } | null }).retry;
        return retry?.status === "exhausted";
      }).length,
  );

  /**
   * F05：恢复事项的**唯一摘要**（页面入口与面板内容同源）。
   *
   * 覆盖：影响确认等待、板面保存失败、草稿保存失败、提交后刷新失败、提交结果未知、
   * 正文 / 删除冲突、草稿冲突、可恢复意图、自动重试用尽。
   * 同一事项按稳定身份去重；读取失败 / 尚未读取由 recoveryEntry 单独表达，
   * 绝不用空数组冒充「没有事项」（那是「没读到」）。
   */
  const recoveryItems = computed<RecoveryItem[]>(() =>
    buildRecoveryItems({
      impactPending: Boolean(pendingImpact.value),
      saveFailed: saveStatus.value === "error",
      saveError: saveError.value,
      draftSaveFailed: draftSaveStatus.value === "error",
      draftError: draftSaveError.value,
      submitRefreshFailed: submitRefreshState.value === "error",
      submitRefreshError: submitRefreshError.value,
      submitUnknown: Boolean(submitResultUnknown.value),
      submitNote: submitNote.value,
      contentConflictCardIds: Object.keys(boardContentConflicts.value),
      removalConflictIds: Object.keys(boardRemovalConflicts.value),
      draftConflictKeys: Object.keys(draftConflicts.value),
      recoverableIntents: intentViews.value
        .filter((view) => canRecover(view as IntentView))
        .map((view) => ({ intentId: String(view.intent_id ?? ""), title: String(view.title ?? "") })),
      exhaustedRetryIntentIds: intentViews.value
        .filter((view) => (view as { retry?: { status?: string } | null }).retry?.status === "exhausted")
        .map((view) => String(view.intent_id ?? "")),
    }),
  );
  /**
   * 恢复入口状态：数量 + 读取状态。
   *
   * - error：意图读取失败 —— 入口仍要出现并说明「可能还有未列出的事项」，不能显示成「没有事项」；
   * - pending：还没成功读到过 —— 同样不能说没有；
   * - count：真实事项数（处理后立刻减少，不保留历史最大数量）。
   */
  const recoveryEntry = computed(() => {
    const readFailed = intentViewsLoadState.value === "error";
    return {
      count: recoveryItems.value.length,
      readFailed,
      readError: readFailed ? intentViewsLoadError.value ?? "原因未知" : null,
      pending: !intentViewsLoadedOnce.value && intentViewsLoadState.value !== "error",
      visible:
        recoveryItems.value.length > 0 ||
        readFailed ||
        (!intentViewsLoadedOnce.value && intentViewsLoadState.value === "loading"),
    };
  });
  /** 可恢复意图数量（入口 / 面板共用；读取失败时如实为「未知」而不是 0） */
  const recoveryReadState = computed<"ok" | "loading" | "error" | "idle">(() => {
    if (intentViewsLoadState.value === "error") return "error";
    if (intentViewsLoadState.value === "loading") return "loading";
    if (intentViewsLoadState.value === "ok") return "ok";
    return "idle";
  });

  let saveTimer: ReturnType<typeof setTimeout> | null = null;
  let draftTimer: ReturnType<typeof setTimeout> | null = null;

  /** 草稿的写入代次（单调递增）：每个键记最后一次修改的序号，旧请求的返回据此丢弃 */
  let draftSeq = 0;
  /**
   * #46（第六轮）：草稿键的**归属板面**。
   *
   * 缺陷：草稿保存只按「此刻的 boardId」发请求；在 B 输入后自动保存前切到 A，
   * flushDrafts 就把 B 的草稿写给了 A。归属必须在**发起编辑时**固定，之后经过
   * 防抖 / 切板 / 重读 / 重试都写回原板面。
   */
  const draftBoardByKey = new Map<string, string>();
  function draftBoardOf(key: string): string {
    return draftBoardByKey.get(key) ?? boardId.value;
  }
  function rememberDraftBoard(key: string, targetBoardId: string = boardId.value): void {
    draftBoardByKey.set(key, targetBoardId);
  }
  const draftKeySeq = new Map<string, number>();
  const draftSavedKeySeq = new Map<string, number>();
  /**
   * 草稿保存队列的 runner（#46 第八轮，第 6 项）。
   *
   * 旧实现的「在飞引用」在重复进入时用 `while (draftInFlight) await draftInFlight` 等 —
   * 一次 flush 失败 / 提前退出后引用没被正确清掉时，后来者会反复等待一份早已完成的 Promise；
   * 而多块板面只剩「等用户选择的冲突」时，排队逻辑又会把同一块板面反复选出来空转
   * （浏览器一度无法响应）。现在只有一个统一 runner：重复进入只登记「结束后再来一轮」，
   * 所有退出路径都在 finally 清引用。
   */
  let draftInFlight: Promise<void> | null = null;
  let draftFlushAgain = false;
  /**
   * #46（第七轮）：**每块板面自己的草稿请求在飞标记**。
   *
   * 一次 flush 会把多块板面的未保存草稿依次发出（每块一个请求）；已经有一份请求在飞的
   * 板面必须跳过 —— 否则同一块板面会对同一份候选重复 PUT（A 的请求还没回来又发一次）。
   */
  const draftRequestInFlightBoards = new Set<string>();
  /**
   * #46（第八轮，第 5 项）：**同一失败版本**不自动重发。
   *
   * 反例（真实浏览器）：A 的草稿 PUT 返回 503 后，B / C 的输入又触发新的 flush；
   * 每次 flush 都是新的队列，于是 A 的同一份失败草稿被自动重试（用户还没点重试）。
   * 这里按板面记住「失败时的写入代次」：版本没变就不再自动发送（失败态与重试入口可见），
   * 用户输入新版（代次前进）或明确点重试才重新处理。
   */
  const failedDraftVersionsByBoard = new Map<string, Map<string, number>>();
  /**
   * 用户已清除、但服务端还没确认的草稿键（§11.2）。
   *
   * 键是**草稿键**（`card:<id>`），值是这次清除针对的本机版本号：
   * - 服务端草稿是整份替换保存的，所以「提交剩余集合」本身就完成了删除；
   * - 只要这份依据还在，`flushDrafts` 就必须真的发一次请求（清空最后一份也要发）；
   * - 版本号用来保证「旧版本的清除不许删掉后来新建的版本」。
   */
  const pendingRemovals = new Map<string, { cardId: string; version: number; boardId?: string }>();
  /**
   * 本机副本删除**真的失败**、还没处理完的键（13）：值是当时要删的记录版本（null = 按对象删）。
   * 只有 storage-failure 才登记；version-guard 是「另一份更新的记录还在」的有意保留，不是失败。
   * 重试入口（retryDraftSave）会连同它一起重试，界面不会停在「看起来删掉了、其实还在」。
   */
  /**
   * R4（本轮修复）：待处理的本机记录操作必须保留**用户决定的真实目的**，不能只留版本。
   * - `remove-local-copy`：本机冗余副本删除（用户选了「用服务器上的」，或服务器已保存成功后的本机清理）；
   *   重试只删这份记录，**绝不写 cleared 依据**；
   * - `clear-draft`：整份草稿清除（用户要清掉这份草稿）；重试先幂等补写 cleared 依据（12 的既有保护）。
   *
   * 基线把两者混为一谈：选「用服务器上的」删除失败后重试写下 cleared，重开后用户选择保留的
   * 服务器稿被当成本次要清除的旧稿删掉 —— 这正是 R4。
   */
  type LocalRemovalPurpose = "remove-local-copy" | "clear-draft";
  /**
   * 重试时的版本守卫口径（A 的 drafts.ts 同口径）：
   * - `version`：只删那个确切版本；
   * - `absent`：登记时本来就没有记录 → 现在仍然没有才算无事可做（flushDrafts 成功清理那一条）；
   * - `object`：旧格式记录没有版本可校验，按对象删。
   * 没有它，null 期望版本会被当成「按对象删」，可能误删请求期间别的页面新建的记录。
   */
  type LocalRemovalGuard = "version" | "absent" | "fingerprint" | "object";
  const pendingLocalRemovals = new Map<
    string,
    {
      purpose: LocalRemovalPurpose;
      expectVersion: number | null;
      guard: LocalRemovalGuard;
      /**
       * F2：无版本（旧格式 / version 0）记录的**可验证身份依据**。
       * 重试时只有当前记录仍与它一致才允许删除；不一致 → 保留新稿（version-guard）。
       */
      expectFingerprint?: string | null;
    }
  >();
  /**
   * 07：组件登记「这次板面变更成功后要清哪个键的草稿」。
   *
   * 组件只**登记**，不在这里删候选、不写 cleared 依据、不排草稿请求 ——
   * 正式变更（板面保存）真实成功之前，取消/失败/等待确认都必须保留候选与恢复来源。
   * version = 登记时 draftKeySeq 的那一版；登记后用户又输入更新版本 → 该次登记作废。
   */
  /**
   * #46（第八轮）：待清除登记绑定到**具体的正式编辑结果**，而不只是「一次保存成功了」。
   *
   * 反例（本轮第 3 项）：完成编辑后立刻撤销 —— 卡片正文回到旧值，但清除登记还在；
   * 下一次任何无关的板面保存成功都会把这份草稿清掉。正确口径是：登记时记下这次正式编辑
   * 期望落库的卡片形态（正文 + 适用附加字段，或「已删除」），成功回执必须证明回执里的
   * 板面确实保存了**这一形态**；撤销 / 替换后就对不上，草稿保留，重做后再对上才允许清。
   *
   * 同时记下登记那一刻本机恢复记录的版本与内容身份（本轮第 2 项）：同浏览器的另一个标签页
   * 可能在正式保存回执到达前写入了更新的一版本机草稿 —— 清理前必须重新读实际存储，
   * 证明仍是这次正式编辑用过的同一份，否则保留新记录（连同它自己的同步机会）。
   */
  type DraftClearExpectation =
    | { kind: "edited"; signature: string }
    | { kind: "deleted" }
    | { kind: "unknown" };
  interface PendingDraftClearEntry {
    /** 登记时该草稿键在**本页**的写入代次（登记后用户又输入新版本则本登记作废）。 */
    version: number;
    /** 这次清除属于哪块板面（只有该板面的正式保存成功才允许消费）。 */
    boardId: string;
    cardId: string | null;
    /** 这次正式编辑期望落库的卡片形态（用于核对保存回执真的保存了它）。 */
    expectation: DraftClearExpectation;
    /** 登记那一刻本机恢复记录的版本（null = 当时没有记录 / 旧格式没有版本）。 */
    localVersion: number | null;
    /** 登记那一刻本机恢复记录的内容身份指纹（null = 当时没有记录）。 */
    localFingerprint: string | null;
    /**
     * 登记之后正式内容被撤销 / 替换 / 覆盖过（与期望形态对不上）—— 这次登记失效。
     * 用户重做后形态再次对上时清除 stale（按重做后实际落库的内容重新判断）。
     */
    stale?: boolean;
    /**
     * 登记发生在正式提交**之前**（组件先 emit patch、父级稍后才 commit 的既有接线）：
     * 紧跟这次登记的那一次提交才是这次登记的正式结果，采用它的形态作为期望。
     */
    adoptNextCommit?: boolean;
  }
  /**
   * 刚刚登记、还没有经过一次正式提交的清除。组件真实顺序是「commit 之后立刻
   * requestDraftClear」，但既有用例 / 调用方也可能先登记再提交（同一同步任务内）：
   * 这种紧跟着的那一次提交就是这次登记要清的那次编辑，期望形态应该以它为准。
   * 微任务结束仍未等到提交的，期望就以登记时看到的正式内容为准。
   */
  const recentlyRegisteredDraftClears = new Set<string>();
  function markDraftClearRegistered(key: string): void {
    recentlyRegisteredDraftClears.add(key);
    if (typeof queueMicrotask === "function") {
      queueMicrotask(() => recentlyRegisteredDraftClears.delete(key));
    }
  }
  /**
   * 板面正式内容变化后核对所有待清除登记：
   * - 刚登记、紧跟一次提交 → 采用这次提交的形态（覆盖旧调用顺序）；
   * - 其它登记：形态对不上 = 这次编辑被撤销 / 替换 → 标记 stale（不许清）；
   *   形态重新对上（重做）→ 解除 stale，按重做后落库的内容重新判断。
   */
  function reconcileDraftClearRegistrations(state: BoardState | null): void {
    if (!pendingDraftClears.size) return;
    const currentBoardId = boardId.value;
    for (const [key, entry] of [...pendingDraftClears]) {
      if (entry.boardId !== currentBoardId || !entry.cardId) continue;
      const card = (state?.cards ?? []).find((item) => item.id === entry.cardId && !item.deleted) ?? null;
      const actual: DraftClearExpectation = card
        ? { kind: "edited", signature: formalCardSignature(card) }
        : { kind: "deleted" };
      if (recentlyRegisteredDraftClears.has(key) || entry.adoptNextCommit) {
        pendingDraftClears.set(key, {
          ...entry,
          expectation: actual,
          stale: false,
          adoptNextCommit: false,
        });
        recentlyRegisteredDraftClears.delete(key);
        continue;
      }
      if (entry.expectation.kind === "unknown") continue;
      const matches =
        entry.expectation.kind === "deleted"
          ? actual.kind === "deleted"
          : actual.kind === "edited" && actual.signature === entry.expectation.signature;
      if (matches && entry.stale) pendingDraftClears.set(key, { ...entry, stale: false });
      else if (!matches && !entry.stale) pendingDraftClears.set(key, { ...entry, stale: true });
    }
    syncPendingDraftClearKeys();
  }
  const pendingDraftClears = new Map<string, PendingDraftClearEntry>();
  /**
   * 正式卡片形态的指纹（只取用户可见的正式字段，不含时间戳 / 版本 / 选择）：
   * 用来核对「这份保存回执真的保存了这次编辑 / 删除」。
   */
  function formalCardSignature(card: BoardState["cards"][number] | null | undefined): string {
    if (!card) return "";
    const meta = (card.meta ?? {}) as Record<string, unknown>;
    const picked = {
      kind: card.kind,
      content: card.content ?? "",
      name: typeof meta.name === "string" ? meta.name : null,
      language: typeof meta.language === "string" ? meta.language : null,
      href: typeof meta.href === "string" ? meta.href : null,
      title: typeof meta.title === "string" ? meta.title : null,
      doc: meta.doc ?? null,
      docText: typeof meta.docText === "string" ? meta.docText : null,
    };
    return JSON.stringify(picked);
  }
  /** 登记时这台机器上的本机恢复记录身份（版本 + 内容指纹）；没有记录时都为 null。 */
  function localDraftIdentityOf(cardId: string): { version: number | null; fingerprint: string | null } {
    const record = readCardLocalDraft(cardId);
    if (!record) return { version: null, fingerprint: null };
    return {
      version: typeof record.version === "number" && record.version > 0 ? record.version : null,
      fingerprint: localRecordFingerprint(record),
    };
  }
  /**
   * 这次登记对应的正式编辑结果：从**当前板面候选**里取这张卡的形态。
   * 组件在 commit 之后同步调用 requestDraftClear，所以这里读到的就是刚提交的正式内容。
   */
  function draftClearExpectationFor(cardId: string | null, ownerBoardId: string): DraftClearExpectation {
    if (!cardId || boardId.value !== ownerBoardId || !board.value) return { kind: "unknown" };
    const card = (board.value.cards ?? []).find((item) => item.id === cardId);
    if (!card || card.deleted) return { kind: "deleted" };
    return { kind: "edited", signature: formalCardSignature(card) };
  }
  /**
   * 登记表的**响应式镜像**（给界面/测试观察用）。
   *
   * 不能直接 computed 一个普通 Map：Map 的变化不会触发 computed 重算，
   * 首次读到的数组会被永久缓存，于是「已经消化完的登记」看起来还在（假失败）。
   * 每次改动登记表都调用 syncPendingDraftClearKeys() 同步这一份。
   */
  const pendingDraftClearKeys = ref<string[]>([]);
  function syncPendingDraftClearKeys(): void {
    pendingDraftClearKeys.value = [...pendingDraftClears.keys()];
  }

  /* ------------------------------------------------------------------
   * #46（第七轮）：草稿的**服务端版本事实按板面记账**
   *
   * 缺陷（真实后端复现）：serverDraftRev 与逐键版本是全局的。
   *   1) 当前窗口读到 A 的草稿第 1 版；
   *   2) 切到 B，读到 B 的第 2 版（全局 rev 变成 2）；
   *   3) 切回 A，当前窗口仍只知道 A 的第 1 版；另一窗口把 A 的同一草稿更新到第 2 版；
   *   4) 当前窗口编辑并保存 A，误带 baseRev: 2 —— 服务端把它当成「基于 A 第 2 版」的编辑，
   *      即使逐键版本仍是 1，另一窗口的内容也被静默覆盖。
   *
   * 正确口径：每块板面各自维护「服务端草稿版本 / 逐键版本 / 草稿内容 / 保存与冲突状态」；
   * 发请求前把板面、涉及的键、对应版本与待删除记录**冻结成一份请求自己的数据**，
   * 排队 / 切板 / 等在途请求时都用这份数据；回执只推进对应板面、对应草稿的版本。
   * ------------------------------------------------------------------ */
  interface DraftBoardBook {
    boardId: string;
    /** 这块板面读到的服务端草稿存簿版本（只增不减）。 */
    serverRev: number | null;
    /** 这块板面的逐键服务端版本。 */
    keyVersions: Map<string, number>;
    /** 这块板面自己的草稿正文（切走时存、切回来取回）。 */
    drafts: Record<string, string>;
    /** 这块板面自己的逐键保存状态 / 冲突 / 清除状态 / 本机写入结果。 */
    states: Record<string, { status: DraftSaveState; error: string | null }>;
    conflicts: Record<string, { local: string; server: string }>;
    removalStates: Record<string, { status: "idle" | "pending" | "error"; error: string | null }>;
    localStates: Record<string, { ok: boolean; error: string | null }>;
    /** 这块板面自己的写入代次与已保存代次（键 → 序号）。 */
    keySeq: Map<string, number>;
    savedKeySeq: Map<string, number>;
    /** 这块板面自己的待同步清除（键 → 清除依据）。 */
    removals: Map<string, { cardId: string; version: number; boardId?: string }>;
    /** 这块板面自己的本机副本删除待处理项。 */
    localRemovals: Map<
      string,
      { purpose: LocalRemovalPurpose; expectVersion: number | null; guard: LocalRemovalGuard; expectFingerprint?: string | null }
    >;
  }
  const draftBooks = new Map<string, DraftBoardBook>();
  function draftBookFor(targetBoardId: string): DraftBoardBook {
    const existing = draftBooks.get(targetBoardId);
    if (existing) return existing;
    const created: DraftBoardBook = {
      boardId: targetBoardId,
      serverRev: null,
      keyVersions: new Map(),
      drafts: {},
      states: {},
      conflicts: {},
      removalStates: {},
      localStates: {},
      keySeq: new Map(),
      savedKeySeq: new Map(),
      removals: new Map(),
      localRemovals: new Map(),
    };
    draftBooks.set(targetBoardId, created);
    return created;
  }
  /** 当前板面的草稿簿（所有草稿读写都经过它，绝不落到「碰巧显示的另一块板面」）。 */
  function currentDraftBook(): DraftBoardBook {
    return draftBookFor(boardId.value);
  }
  /**
   * 把当前板面的草稿事实存进它自己的簿子（切板前调用）。
   *
   * 存的是**当前板面**的：正文、逐键状态、冲突、清除登记、版本代次与服务端版本。
   * 切回来时原样取回 —— 于是「A 的草稿第 1 版」不会被 B 读到的第 2 版顶掉。
   */
  function stashCurrentDraftBook(): void {
    const owner = boardId.value;
    if (!owner) return;
    const book = draftBookFor(owner);
    book.drafts = { ...drafts.value };
    book.states = { ...draftStates.value };
    book.conflicts = { ...draftConflicts.value };
    book.removalStates = { ...draftRemovalStates.value };
    book.localStates = { ...draftLocalStates.value };
    book.keySeq = new Map(draftKeySeq);
    book.savedKeySeq = new Map(draftSavedKeySeq);
    book.removals = new Map(pendingRemovals);
    book.localRemovals = new Map(pendingLocalRemovals);
    book.serverRev = serverDraftRev;
    book.keyVersions = new Map(serverDraftKeyVersions);
  }
  /** 取回目标板面的草稿事实（切板后调用）；没有簿子 = 这块板面还没读过草稿。 */
  function restoreDraftBook(targetBoardId: string): void {
    const book = draftBookFor(targetBoardId);
    drafts.value = { ...book.drafts };
    draftStates.value = { ...book.states };
    draftConflicts.value = { ...book.conflicts };
    draftRemovalStates.value = { ...book.removalStates };
    draftLocalStates.value = { ...book.localStates };
    draftKeySeq.clear();
    for (const [key, value] of book.keySeq) draftKeySeq.set(key, value);
    draftSavedKeySeq.clear();
    for (const [key, value] of book.savedKeySeq) draftSavedKeySeq.set(key, value);
    pendingRemovals.clear();
    for (const [key, value] of book.removals) pendingRemovals.set(key, value);
    pendingLocalRemovals.clear();
    for (const [key, value] of book.localRemovals) pendingLocalRemovals.set(key, value);
    /**
     * 待清除登记（pendingDraftClears）**不按板面存**：它由「这次正式保存」在成功回执里
     * 按 ownerBoardId 过滤后消费，登记本身带 boardId，切板不影响它的归属判断。
     */
    serverDraftRev = book.serverRev;
    serverDraftKeyVersions.clear();
    for (const [key, value] of book.keyVersions) serverDraftKeyVersions.set(key, value);
    syncPendingDraftClearKeys();
  }
  /** 回执只推进**对应板面**的版本事实（当前板面写内存，别的板面写它自己的簿子）。 */
  function absorbDraftReceiptVersions(
    targetBoardId: string,
    rev: number | null,
    keyVersions: Record<string, number> | undefined,
  ): void {
    const book = draftBookFor(targetBoardId);
    const isCurrent = boardId.value === targetBoardId;
    if (rev !== null && Number.isFinite(rev)) {
      if (book.serverRev === null || rev > book.serverRev) book.serverRev = rev;
      if (isCurrent && (serverDraftRev === null || rev > serverDraftRev)) serverDraftRev = rev;
    }
    for (const [key, version] of Object.entries(keyVersions ?? {})) {
      if (typeof version !== "number" || !Number.isFinite(version)) continue;
      book.keyVersions.set(key, Math.max(book.keyVersions.get(key) ?? 0, version));
      if (isCurrent) {
        serverDraftKeyVersions.set(key, Math.max(serverDraftKeyVersions.get(key) ?? 0, version));
      }
    }
  }

  function pushUndo(previous: BoardState) {
    undoStack.value.push(JSON.stringify(previous));
    if (undoStack.value.length > UNDO_LIMIT) undoStack.value.shift();
    redoStack.value = [];
  }

  /**
   * 提交一次板面操作：算好的新状态交到这里，由 store 负责撤销栈与自动保存。
   * **这里不调用 QIO**：保存与「交给 QIO」是两件事。
   */
  /** N5：记录「哪些卡片的勾选被用户自己动过」——提交成功的清理只作用于没被重新选择的对象。 */
  function trackCheckedChanges(previous: BoardState | null, next: BoardState): void {
    if (!previous) return;
    const before = new Map(previous.cards.map((card) => [card.id, card.checked]));
    for (const card of next.cards) {
      if (!before.has(card.id)) continue;
      if (before.get(card.id) !== card.checked) {
        cardCheckedSeq.set(card.id, ++checkedMutationSeq);
        localCheckedChoices.set(card.id, card.checked);
      }
    }
  }

  /** 服务器事实已经包含某个勾选选择时，就不再算「本地未被确认的选择」。 */
  function reconcileCheckedChoices(server: BoardState): void {
    for (const [cardId, choice] of [...localCheckedChoices]) {
      const card = (server.cards ?? []).find((item) => item.id === cardId);
      if (card && card.checked === choice) localCheckedChoices.delete(cardId);
    }
  }

  /**
   * Phase 2 §5.1：参与选择的三件套（与勾选同一套「用户选择优先、服务器确认后释放」口径）。
   * - track：用户这一版改了参与 → 记下来；
   * - force：把还没被服务器确认的选择重新贴回候选（迟到的旧事实不许把它改回去）；
   * - reconcile：服务器事实与选择一致 → 这条本地选择已经落地，可以释放。
   */
  function trackParticipationChanges(previous: BoardState | null, next: BoardState): void {
    if (!previous) return;
    const before = new Map(previous.cards.map((card) => [card.id, participationOf(card)]));
    for (const card of next.cards) {
      const was = before.get(card.id);
      if (was === undefined) continue;
      const now = participationOf(card);
      if (was !== now) localParticipationChoices.set(card.id, now);
    }
  }

  function forceParticipationChoices(state: BoardState): BoardState {
    if (!localParticipationChoices.size) return state;
    let changed = false;
    const cards = state.cards.map((card) => {
      const choice = localParticipationChoices.get(card.id);
      if (!choice || participationOf(card) === choice) return card;
      /*
        hidden / 遗留不可交付卡在参与判定里优先级更高（与后端一致）：
        本地选择不能把明确隐藏的内容拉回范围。
      */
      if (card.hidden) return card;
      const kind = card.kind;
      if (kind === "code" || kind === "url") return card;
      if (kind === "text" && card.meta && (typeof card.meta.language === "string" || (card.meta.url && typeof card.meta.url === "object"))) {
        return card;
      }
      changed = true;
      const next: typeof card = { ...card, participation: choice };
      if (choice === "included") next.hidden = false;
      syncLegacyParticipation(next);
      return next;
    });
    return changed ? { ...state, cards } : state;
  }

  function reconcileParticipationChoices(server: BoardState): void {
    for (const [cardId, choice] of [...localParticipationChoices]) {
      const card = (server.cards ?? []).find((item) => item.id === cardId);
      if (card && participationOf(card) === choice) localParticipationChoices.delete(cardId);
    }
  }

  /**
   * Phase 2 §5.4：服务器接受的这一版带着权威 version（后端权威自增）。
   * 被更新候选接手的保存**仍要吸收**这些版本号 —— 否则候选下次保存会拿 1 去覆盖
   * 服务端已经推进的版本（CAS 退化），这正是本轮要修的问题之一。
   */
  function absorbAuthoritativeVersions(candidate: BoardState, server: BoardState): BoardState {
    const mergeList = <T extends { id: string; version?: number }>(
      local: T[] | undefined,
      remote: T[] | undefined,
    ): T[] => {
      const byId = new Map((remote ?? []).map((item) => [item.id, item]));
      return (local ?? []).map((item) => {
        const source = byId.get(item.id);
        if (!source || typeof source.version !== "number" || !Number.isFinite(source.version)) {
          return item;
        }
        if (item.version === source.version) return item;
        return { ...item, version: source.version };
      });
    };
    const cards = mergeList(candidate.cards, server.cards);
    const groups = mergeList(candidate.groups, server.groups);
    const links = mergeList(candidate.links, server.links);
    const serverParticipationVersion = Number(server.participationVersion);
    const participationVersion =
      Number.isFinite(serverParticipationVersion) && serverParticipationVersion > 0
        ? Math.max(serverParticipationVersion, Number(candidate.participationVersion) || 0)
        : candidate.participationVersion;
    return { ...candidate, cards, groups, links, participationVersion };
  }

  /**
   * N6：这条本机记录里是否带着**只在本机存在的**附加字段快照。
   *
   * 附加字段（网址/标题/文件名/图片名/代码语言）不进服务器草稿通道（那份只放正文），
   * 所以「服务器已经有这份正文」**不能**证明这条记录是冗余副本 ——
   * 删掉它，刷新/关闭重开后这些字段就没有任何来源，只能悄悄回退成正式卡片的旧值。
   * 带附加字段的记录一律保留，等用户「完成编辑」（清除登记）或明确选「用服务器上的」时再清理。
   */
  function recordCarriesLocalMeta(record: DraftRecord | null): boolean {
    return Boolean(record && record.meta && Object.keys(record.meta).length > 0);
  }

  /**
   * 丢弃「与这份事实不一致」的本地勾选选择记录：
   * 候选已经被整体撤回/被服务器整块替换时，那些选择不再是当前板面的一部分，
   * 留着只会在下一次合并时把早已作废的勾选又「强制」回来。
   */
  function dropCheckedChoicesNotIn(state: BoardState): void {
    for (const [cardId, choice] of [...localCheckedChoices]) {
      const card = (state.cards ?? []).find((item) => item.id === cardId);
      if (!card || card.checked !== choice) localCheckedChoices.delete(cardId);
    }
  }

  /** 用户重新编辑了正文：这张卡片的内容冲突由这次编辑解决（不再拦住保存）。 */
  function settleContentConflicts(previous: BoardState | null, next: BoardState): void {
    if (!previous || !Object.keys(boardContentConflicts.value).length) return;
    const before = new Map(previous.cards.map((card) => [card.id, card.content]));
    const edited = (next.cards ?? []).filter((card) => before.has(card.id) && before.get(card.id) !== card.content);
    if (!edited.length) return;
    const remaining = { ...boardContentConflicts.value };
    for (const card of edited) delete remaining[card.id];
    boardContentConflicts.value = remaining;
  }

  /**
   * 板面**正式内容**的指纹（不含 seq / 时间戳 / 选择）：判断「这次提交是不是真的有改动」。
   *
   * #46（第七轮）：选择变化是**视图状态**，不是正式改动 —— 它可以让本地板面刷新，
   * 但不推进保存版本、不排保存、也不结束整轮自动恢复（否则「选卡片」就会重置 4 次上限）。
   */
  function contentFingerprint(state: BoardState): string {
    /**
     * 只投影**用户可见的正式字段**：normalizeState / applyParticipation 可能补充默认值，
     * 那些值不是用户改动（选择卡片时也不该因此被当成一次内容变更）。
     */
    const card = (item: Record<string, unknown>) => ({
      id: item.id,
      kind: item.kind,
      content: item.content,
      meta: item.meta ?? {},
      x: item.x,
      y: item.y,
      w: item.w,
      h: item.h,
      checked: item.checked,
      hidden: item.hidden,
      folded: item.folded,
      bookmarked: item.bookmarked,
      deleted: item.deleted,
      participation: item.participation ?? null,
    });
    const strip = (items: Record<string, unknown>[]) =>
      items.map((item) => {
        const { updatedAt: _u, createdAt: _c, ...rest } = item;
        return rest;
      });
    return JSON.stringify({
      boardId: state.boardId ?? "",
      cards: ((state.cards ?? []) as unknown as Record<string, unknown>[]).map(card),
      groups: strip((state.groups ?? []) as unknown as Record<string, unknown>[]),
      links: strip((state.links ?? []) as unknown as Record<string, unknown>[]),
    });
  }

  /**
   * 待保存板面候选的本机恢复记录（第三轮返修 1）。
   *
   * 写入口只有一个：所有会让板面进入「待保存」的路径最终都会 scheduleSave()，
   * 这里在排保存**同步**写一版（不等防抖、不等网络）—— 页面立即刷新也有可验证依据。
   * 存储失败不阻塞保存，只留下真实原因（不假装已恢复）。
   */
  const boardRecoveryWriteError = ref<string | null>(null);
  function persistPendingBoardCandidate(): void {
    const current = board.value;
    const owner = boardId.value;
    if (!current || !owner || !dirty.value) return;
    const base = cleanState ?? current;
    const result = writePendingBoard(owner, base, current);
    boardRecoveryWriteError.value = result.ok ? null : result.error ?? "板面恢复记录写入失败";
  }

  /** 整块候选被取消 / 撤回：这条恢复记录不再代表任何待保存改动，直接作废。 */
  function discardPendingBoardRecovery(targetBoardId: string = boardId.value): void {
    if (!targetBoardId) return;
    const record = readPendingBoard(targetBoardId);
    if (!record) return;
    removePendingBoardIfUnchanged(targetBoardId, record.version);
  }

  /**
   * 正式保存成功后只清掉这次保存**真正覆盖**的那一版恢复记录。
   * 保存期间又产生了新编辑时版本已经前进，记录保留（那是新的待保存候选）。
   */
  function clearPendingBoardRecoveryForSave(attempt: SaveAttempt): void {
    if (attempt.pendingBoardVersion === null) return;
    const result = removePendingBoardIfUnchanged(attempt.boardId, attempt.pendingBoardVersion);
    if (!result.ok && result.reason === "storage-failure") {
      boardRecoveryWriteError.value = result.error ?? "板面恢复记录删除失败";
    }
  }

  /**
   * 刷新 / 重开后按本机记录恢复「还没写进服务器的板面候选」。
   *
   * - 只认同一块板面的记录；服务器已经包含同一份候选时直接清掉记录；
   * - 恢复的是候选（cards / groups / links 原样，含卡片 ID 与删除标记），
   *   基线一起带进候选，随后仍走既有 adoptServerFacts 三路合并；
   * - 服务器读取比记录基线还旧时不动，等下一次更新的读取；
   * - 已有内存候选时不覆盖（本次会话的编辑优先于刷新前的记录）。
   */
  function restorePendingBoardCandidate(
    serverState: BoardState,
    targetBoardId: string,
    serverSeq: number,
  ): boolean {
    if (board.value && boardLocalRev > boardCleanRev) return false;
    const record = readPendingBoard(targetBoardId);
    if (!record) return false;
    if (record.baseSeq > serverSeq) return false;
    if (contentFingerprint(record.candidate) === contentFingerprint(serverState)) {
      const removed = removePendingBoardIfUnchanged(targetBoardId, record.version);
      if (!removed.ok && removed.reason === "storage-failure") {
        boardRecoveryWriteError.value = removed.error ?? "板面恢复记录删除失败";
      }
      return false;
    }
    board.value = record.candidate;
    cleanState = record.base;
    boardLocalRev += 1;
    dirty.value = true;
    saveStatus.value = "saving";
    saveError.value = null;
    lastOpLabel.value = "恢复未保存的板面改动";
    return true;
  }

  function commit(next: BoardState, label: string): void {
    /**
     * #20：整板读取失败期间，store 自己拒绝编辑（返回 false、不动 board / 不排保存）。
     * 界面可能还没来得及禁用按钮，数据层也必须守住「失败期间不得对旧板面发起编辑」。
     */
    if (boardEditBlockedReason.value !== null) return;
    const current = board.value;
    // Phase 2 §5.1：参与的旧兼容字段（checked / hidden）与 participation 同口径；
    // 对齐不补时间戳（否则等于凭空造出一次改动）。
    const aligned = applyParticipation({ ...next, boardId: boardId.value });
    const alignedCurrent = current ? applyParticipation(current) : null;
    /**
     * #46（第七轮）：**没有正式内容变化的提交不是「新的正式改动」**。
     *
     * 缺陷：选中卡片（BoardCanvas.onSelect）与编辑器关闭 / 焦点变化等路径都会再 commit 一次，
     * 而 commit 无条件结束整轮自动恢复 —— 于是「4 次冲突后停住」的计数被重置、继续发出新写入
     * （真实浏览器实测后台冲突场景共 7 次 PUT）。正确口径：
     * - 内容（卡片 / 组 / 关联）没变：只允许**本地**选择变化，不推进版本、不置脏、不排保存、
     *   不结束自动恢复轮次；
     * - 内容变了才是用户真实的新编辑（开始新一轮有限恢复）。
     */
    const contentUnchanged =
      Boolean(alignedCurrent) && contentFingerprint(aligned) === contentFingerprint(alignedCurrent as BoardState);
    if (alignedCurrent && contentUnchanged) {
      const selectionChanged =
        JSON.stringify(aligned.selection ?? []) !== JSON.stringify(alignedCurrent.selection ?? []);
      if (selectionChanged) board.value = aligned;
      return;
    }
    /**
     * #46（第五轮）：这是用户**真实的新编辑**（不是重读推进版本）——
     * 上一轮自动恢复的次数到此结束，下一次冲突属于新一轮（不会把旧轮次数算到新改动上）。
     */
    endSaveRecoveryRoundForEdit(boardId.value);
    // 用户的新正式改动 = 新一轮保存：解除「失败版本保留」
    saveFailureHeldByBoard.delete(boardId.value);
    trackCheckedChanges(alignedCurrent, aligned);
    trackParticipationChanges(alignedCurrent, aligned);
    settleContentConflicts(alignedCurrent, aligned);
    if (current) pushUndo(current);
    board.value = aligned;
    // 正式内容变了：核对待清除登记是否仍然对应这次编辑（撤销 / 替换后登记失效）
    reconcileDraftClearRegistrations(aligned);
    // 附件关联被替换 / 删除时结束已失效的等待（第 12 项）
    reconcileCardImportAssociations(aligned);
    lastOpLabel.value = label;
    // 新的改动让既有影响确认授权失效：它只授权它当时那一版（08 路径2）
    confirmedCheck = null;
    pendingConfirm = null;
    boardLocalRev += 1;
    dirty.value = true;
    saveStatus.value = "saving";
    scheduleSave();
  }

  /**
   * 影响检查的统一入口（M4）：优先用服务端定稿的 impact-check；测试替身只提供旧预判时
   * 回退到旧接口，保证既有测试的 mock 仍能用（生产路径走新接口）。
   */
  async function runImpactCheck(
    targetBoardId: string,
    stateVersion: number,
    state: BoardState,
  ): Promise<import("../services/interactive").ImpactCheckResult> {
    const mod = api as unknown as {
      checkMaterialImpact?: (
        boardId: string,
        version: number,
        candidate: BoardState,
      ) => Promise<import("../services/interactive").ImpactCheckResult>;
    };
    // 注意：测试替身（vi.mock 工厂）访问未声明的导出会抛错，这里必须就地兜住，
    // 不能让「替身没实现新接口」表现成「预判失败」。
    let checker: typeof mod.checkMaterialImpact;
    try {
      checker = mod.checkMaterialImpact;
    } catch {
      checker = undefined;
    }
    if (typeof checker === "function") {
      return checker(targetBoardId, stateVersion, state);
    }
    const legacy = await api.previewMaterialImpact(targetBoardId, state);
    return {
      ok: true,
      affected: legacy.affected,
      impactConfirmationRequired: (legacy.affected ?? []).length > 0,
    };
  }

  /** 受影响任务集合的身份（R5/R6）：用来判断「补取预判后的范围与刚才的说明是否不同」。 */
  function affectedSignature(
    items: { intentId?: string }[] | undefined,
  ): string {
    return (items ?? [])
      .map((item) => String(item?.intentId ?? ""))
      .filter((id) => id.length > 0)
      .sort()
      .join("|");
  }

  /** 影响预判里的一条受影响任务（服务端事实，只用于展示与范围核对）。 */
  interface ImpactTaskRef {
    intentId: string;
    title: string;
    materials: string[];
    consequence: string;
  }
  type PendingImpactState = NonNullable<typeof pendingImpact.value>;
  /**
   * 把一次影响预判整理成「等用户决定」的说明（R5 兜底分支与确认过期后的重新说明共用）。
   *
   * 只有拿到服务端 checkId 才算一次**有效**的说明：没有 checkId 的说明，用户确认后必然
   * 被服务端再拒一次（基线的真实缺陷：兜底分支拿不到 checkId，确认后重复弹同一说明）。
   * 返回 null 表示这次没拿到有效说明，调用方要如实说明原因并保留候选。
   *
   * #46（第四轮）：说明里带上**归属板面**（boardId）与候选版本（previewRev）——
   * 消费确认时要核对它们，别的板面不能消费这份说明。
   *
   * 传了 previousAffected 时，如果新范围与刚才展示的不同，必须**先展示变化**、
   * 由用户按新范围重新确认，不能在用户只确认旧说明时就自动批准新增后果（R5/R6）。
   */
  function buildImpactConfirmState(
    targetBoardId: string,
    check: import("../services/interactive").ImpactCheckResult,
    putRev: number,
    fallbackStateVersion: number,
    candidate: BoardState,
    previousAffected?: ImpactTaskRef[],
    /** 明确要写给用户看的说明（例如服务端说「真实范围变了」） */
    forceNote?: string,
  ): PendingImpactState | null {
    if (check.ok === false || !check.checkId) return null;
    const affected: ImpactTaskRef[] = (check.affected ?? check.affectedTasks ?? []).map((item) => ({
      intentId: String(item.intentId),
      title: String(item.title ?? ""),
      materials: (item.materials ?? []).map((name) => String(name)),
      consequence: String(item.consequence ?? ""),
    }));
    /**
     * 服务端门与补取的影响预判都是服务端自己算出来的；两者若不一致，
     * 显示它们的并集（至少有一份服务端判断说有影响，就不能少报给用户看）。
     */
    for (const item of previousAffected ?? []) {
      if (!affected.some((entry) => entry.intentId === item.intentId)) affected.push({ ...item });
    }
    const scopeChanged = previousAffected
      ? affectedSignature(previousAffected) !== affectedSignature(affected)
      : false;
    return {
      boardId: targetBoardId,
      affected,
      candidateKey: JSON.stringify(candidateComparable(candidate)),
      previewRev: putRev,
      stateVersion: check.stateVersion ?? fallbackStateVersion,
      checkId: check.checkId,
      note:
        forceNote ??
        (previousAffected
          ? scopeChanged
            ? "重新核对后发现受影响的任务与刚才的说明不同：下面是当前候选的真实影响范围，请按它重新确认。"
            : "影响范围已经重新核对：下面是当前候选的真实影响，确认后才会保存生效。"
          : undefined),
    };
  }
  /**
   * 把一份待确认说明落到**它所属的板面**：
   * 当前就是原板 → 直接显示；已经切走 → 存进原板自己的会话，切回来再显示。
   * 绝不把别的板面的检查结果写进当前板面的待确认状态（这是串板的直接原因）。
   */
  function showImpactConfirmFor(targetBoardId: string, pending: PendingImpactState): void {
    if (boardId.value === targetBoardId) {
      pendingImpact.value = pending;
      // N2：一次**有效**的说明已经拿到，上一次「预判没做成」的原因不再是当前事实
      impactCheckError.value = null;
      saveStatus.value = "idle";
      return;
    }
    const stashed = boardSaveSessions.get(targetBoardId);
    if (!stashed) return;
    stashed.pendingImpact = pending;
    stashed.impactCheckError = null;
    stashed.saveStatus = "idle";
  }

  /**
   * F3 的可恢复流程第一步：读取最新服务器事实并安全合并进候选。
   *
   * 返回 null 表示成功（版本事实已接收）；否则返回一句给用户看的真实原因。
   * 注意这里**保留用户自己的候选**（合并口径见 serverFacts.ts），只协调服务器上的独立变化。
   */
  async function recoverCandidateFromServer(
    targetBoardId: string,
    reason: string,
  ): Promise<{ status: "ok" | "failed" | "away"; reason?: string }> {
    try {
      const applied = await refreshBoardFromServer(targetBoardId);
      /**
       * #46（第四轮）：读取的归属由**发起时的板面**决定。切走了就不再往当前板面写任何东西；
       * 已经发出的读取按原归属结算 —— 回原板时重新读一次（那才是「基于该板最新状态继续」）。
       */
      if (boardId.value !== targetBoardId || !applied) return { status: "away" };
      return { status: "ok" };
    } catch (err) {
      /**
       * 失败按**原板的这次请求**归属：即使此刻已经切走，这也是原板那次重读的真实失败，
       * 由调用方写回原板面自己的会话（当前板面不受影响）。
       */
      return {
        status: "failed",
        reason: `${reason}；读取最新板面事实也失败了（${(err as Error).message || "原因未知"}）`,
      };
    }
  }

  /** 一次保存冲突的种类（服务端 409 的三种可恢复情况）。 */
  type SaveConflictKind = "stale_state" | "impact_confirmation_required" | "stale_check";

  /**
   * F3 的可恢复流程第二步：用**原板面当前候选的最新版本**重新做一次影响预判。
   *
   * #46（第四/五轮）：板面身份是显式参数，请求发往 targetBoardId；任何 await 之后都先核对
   * 「还是不是原板 / 恢复计划与步骤还是不是这一份 / 候选与服务端依据还是不是这一版」，再写状态。
   * 返回：
   * - "confirm"：已经拿到有效说明并落到原板（等用户决定）；
   * - "ok"：这次改动不需要影响确认，可以继续保存；
   * - "blocked"：预判没做成（原因已写入原板面自己的 impactCheckError），候选保留；
   * - "away"：预判期间已经切走，或计划 / 步骤已被更新的操作接手 —— 结果按原归属结束；
   * - "stale"：候选或服务端依据在等待期间变了 —— 这次结果不能放行，调用方按最新事实重新核对。
   */
  async function recheckImpactForCurrentCandidate(
    targetBoardId: string,
    previousAffected?: ImpactTaskRef[],
    forceNote?: string,
    stillValid?: () => boolean,
  ): Promise<"confirm" | "ok" | "blocked" | "away" | "stale"> {
    if (boardId.value !== targetBoardId) return "away";
    if (!board.value) return "blocked";
    if (Object.keys(boardContentConflicts.value).length > 0) {
      const ids = Object.keys(boardContentConflicts.value).join("、");
      impactCheckError.value = null;
      saveStatus.value = "error";
      saveError.value = `本页候选与服务器上同一张卡片的正文都有改动（${ids}），请选择保留哪一份后再保存`;
      return "blocked";
    }
    // F07：本地删除与服务器修改相撞时先等用户明确选择（与 saveNow 的门同一口径）
    if (Object.keys(boardRemovalConflicts.value).length > 0) {
      const ids = Object.keys(boardRemovalConflicts.value).join("、");
      impactCheckError.value = null;
      saveStatus.value = "error";
      saveError.value = `本地删除了这些对象，但服务器上它们被改过（${ids}）：请选择保持删除还是恢复服务器版后再保存`;
      return "blocked";
    }
    const requested = cloneState(board.value);
    const requestedKey = boardCandidateKey(requested);
    const requestedSeq = Number(requested.seq ?? 0);
    try {
      const check = await runImpactCheck(targetBoardId, requestedSeq, requested);
      /** 旧响应：原板已切走、计划 / 步骤已被更新的操作接手 → 当前状态一个字段都不写。 */
      if (stillValid && !stillValid()) return "away";
      if (boardId.value !== targetBoardId) return "away";
      if (!board.value) return "away";
      /**
       * 预判在飞期间候选或服务端依据变了：这次说明只覆盖它请求的那一版，
       * 不能放行未说明的改动；调用方按最新事实重新核对（同板、同计划、候选不同 → 新步骤）。
       */
      if (boardCandidateKey(board.value) !== requestedKey) return "stale";
      if (Number(board.value.seq ?? 0) !== requestedSeq) return "stale";
      const pending = buildImpactConfirmState(
        targetBoardId,
        check,
        boardLocalRev,
        requestedSeq,
        board.value,
        previousAffected,
        forceNote,
      );
      if (pending) {
        showImpactConfirmFor(targetBoardId, pending);
        return "confirm";
      }
      if (check.ok === false) {
        impactCheckError.value = `这次保存前的影响预判没有完成，保存已暂停（${check.reason || "服务端没有给出可用的影响确认记录"}）`;
        return "blocked";
      }
      impactCheckError.value = null;
      return "ok";
    } catch (err) {
      if (stillValid && !stillValid()) return "away";
      if (boardId.value !== targetBoardId) return "away";
      impactCheckError.value = `这次保存前的影响预判没有完成，保存已暂停（${(err as Error).message || "原因未知"}）`;
      return "blocked";
    }
  }

  /**
   * 防抖安排一次保存。
   *
   * #46（第四轮）：**在安排时记录所属板面** —— 定时器触发时如果已经切到别的板面，
   * 这次保存不许按新板面的身份发出（候选已经随板面存进会话，切回来再由那块板面重排）。
   */
  let scheduledSaveBoardId = "";
  function scheduleSave(): void {
    const ownerBoardId = boardId.value;
    if (!ownerBoardId) return;
    /**
     * 排保存的同时同步写下本机恢复记录（第三轮返修 1）：
     * 防抖 / 影响确认 / 失败重试期间刷新，卡片本身与正文都还能按同一卡片 ID 恢复。
     */
    persistPendingBoardCandidate();
    scheduledSaveBoardId = ownerBoardId;
    /**
     * #46（第五轮）：自动重排的保存是否属于**同一轮自动恢复**。
     * 这一轮记录还在（重读 / 合并 / 切板往返都没结束它）就继续用它计数；
     * 用户真实编辑会先结束记录，于是这里的 false 就是合法的新一轮。
     */
    const isRecoveryContinuation = Boolean(recoveryRoundFor(ownerBoardId));
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      saveTimer = null;
      const targetBoardId = scheduledSaveBoardId;
      scheduledSaveBoardId = "";
      /**
       * 防抖期间这次候选已经保存成功（没有未保存内容）：不再多发一次相同的 PUT。
       * 真正的失败重试（saveStatus === "error"）仍然照常进入 saveNow。
       */
      if (targetBoardId === boardId.value && !dirty.value && saveStatus.value !== "error") return;
      void saveNow(targetBoardId || undefined, { recoveryContinuation: isRecoveryContinuation });
    }, 450);
  }

  /** 取消某块板面已排上的防抖保存（达到自动恢复上限时用：不许再有自动请求）。 */
  function cancelScheduledSaveFor(ownerBoardId: string): void {
    if (!saveTimer) return;
    if (scheduledSaveBoardId !== ownerBoardId) return;
    clearTimeout(saveTimer);
    saveTimer = null;
    scheduledSaveBoardId = "";
  }

  /**
   * #46（第三/四轮）：一次保存的**归属**。
   *
   * 缺陷：保存从防抖、影响预判、发送 PUT 到处理回执，用的都是「此刻的 boardId / 全局版本记账」。
   * 于是 B 的保存回执迟到时，它把 B 的 pending / 服务端版本 / 保存状态写进了正在显示的 A；
   * 而 B 的请求还在飞时切回 B，restoreBoardSession() 又把在飞记录清成 null，前端对同一份候选
   * 再发一次 PUT。
   *
   * 正确口径：一次保存从防抖发起（**含首次网络请求之前**）就登记归属 —— 板面 id、操作身份、
   * 候选快照与服务端版本；在途记录覆盖预判、写入与冲突恢复；任何 await 之后先确认这次操作
   * 仍归谁，再写状态或发下一次请求。回执只落在请求所属板面。
   */
  interface SaveAttempt {
    /** 这次保存属于哪块板面（PUT / 预判 / 恢复读取的目标板面都是它）。 */
    boardId: string;
    /** 发起时的候选版本（boardLocalRev）与「与服务器一致」版本（boardCleanRev）。 */
    putRev: number;
    putCleanRev: number;
    /** 这次保存的生命周期代次（同一块板面内判断「是否已被更新的保存接手」）。 */
    token: number;
    /** 发起时的候选快照（PUT 的正文、预判的候选）。 */
    snapshot: BoardState;
    /** 发起时的操作身份（操作标签 / 影响确认句柄）：任何 await 之后都不再读全局值。 */
    opLabel: string;
    confirmPayload?: { checkId: string; stateVersion?: number };
    /** 发起时的服务器版本（PUT 正文的 seq）：冲突恢复与重新预判都以它为基准核对。 */
    serverSeq: number;
    /** 这次保存现在走到哪一步：预判 / 写入 / 冲突恢复。 */
    stage: "impact" | "put" | "recovery";
    /**
     * #46（第七轮）：**发起时冻结的待清除草稿登记**（键 → 版本）。
     *
     * 只有「这次正式保存真的保存了对应的正式改动」才允许清掉这些旧草稿；
     * 认领的是**发起这次保存时**已经登记的条目 —— 之后才登记的（例如回执前又完成编辑）
     * 属于下一次保存，绝不能被这份较早的回执顺手清掉。
     */
    pendingDraftClears: Map<string, PendingDraftClearEntry>;
    /** 发起保存时本机待保存板面记录的版本；null = 发起时没有可对应的记录。 */
    pendingBoardVersion: number | null;
  }
  interface SaveFlight {
    attempt: SaveAttempt;
    done: Promise<void>;
  }

  /** 这块板面当前在飞的保存（按板面记录：切走时不清，切回来要接回原请求）。 */
  const saveInFlightByBoard = new Map<string, SaveFlight>();

  function saveInFlightFor(targetBoardId: string): SaveFlight | null {
    return saveInFlightByBoard.get(targetBoardId) ?? null;
  }

  /**
   * #46（第四轮）：一次保存冲突恢复的归属与进度。
   *
   * 它属于发起保存的板面：离开原板时把「接下来要做什么」留在这里，
   * 切回来后基于该板最新状态继续（重读 → 重新预判 → 等待用户确认）。
   */
  interface SaveRecoveryPlan {
    boardId: string;
    /**
     * #46（第五轮）：这一份恢复计划的身份。重新进入 load / 切回原板 / 触发保存时，
     * 用它核对「还是不是同一份恢复」；旧响应不许覆盖较新的计划。
     */
    planId: number;
    kind: SaveConflictKind;
    reason: string;
    scopeChanged: boolean;
    /** 服务端在 409 里给出的受影响任务（重新核对时作为「刚才的说明」参与范围比较）。 */
    affectedTasks: ImpactTaskRef[] | null;
    /** 服务端最新事实是否还需要重新读取（离开时读取未落定 / 失败）。 */
    needsRead: boolean;
    /** 发起这次恢复的保存代次与候选版本（用于核对「还是不是同一次操作」）。 */
    attemptToken: number;
    attemptRev: number;
    snapshotSeq: number;
    /** 候选在预判期间反复变化时，按最新事实重新核对的有界次数（最多 3 次）。 */
    staleRounds?: number;
  }
  let recoveryPlanSeq = 0;
  /**
   * 按板面 id 记的恢复计划 —— 它就是那块板面的「保存会话里接下来的恢复步骤」，
   * 用板面 id 直接索引，切板时不必把计划再复制一份（也就不会出现两份不一致的计划）。
   */
  const saveRecoveryByBoard = new Map<string, SaveRecoveryPlan>();
  /**
   * #46（第五轮）：**整轮自动恢复**的重试记录（按板面、按本轮保存身份）。
   *
   * 缺陷：上一轮把重试次数和「当前恢复步骤」绑在一起（按 putRev 计数、每次
   * clearSaveRecoveryPlan() 一起清掉），而重读 + 合并会推进本地版本、每个恢复步骤结束又会清计划，
   * 于是持续冲突时每次都从 1 重新计数：自动 PUT 无限循环、界面一直停在「保存中」。
   *
   * 正确口径：一轮自动恢复（首次 PUT 失败开始）只记一次次数；同一轮里的重读、服务端 seq 推进、
   * 合并服务端事实、防抖重排与切板往返都继续使用这一轮；只有保存成功、用户取消、
   * 用户发起新一轮保存 / 重试（真实新编辑结束本轮）时才结束记录。
   */
  interface SaveRecoveryRound {
    boardId: string;
    /** 这一轮已经用掉的自动恢复次数：每收到一次 409 计一次（首次 PUT 失败即 1）。 */
    attempts: number;
  }
  /** 首次 PUT + 最多 3 次自动重试：达到 4 次 PUT 仍未成功就停下来。 */
  const SAVE_RECOVERY_MAX_PUTS = 4;
  const saveRecoveryRoundByBoard = new Map<string, SaveRecoveryRound>();
  /**
   * #46（第六轮）：达到自动恢复上限后，这块板面**停止自动保存**。
   * 单纯切板 / 重读 / 迟到回执都不许把它重新启动；只有用户明确点「重试保存」
   * （直接调用 saveNow()）才清掉这个停止标记、开始新一轮有限恢复。
   */
  const saveHaltedByLimitByBoard = new Set<string>();
  /**
   * #46（第八轮，第 1 项）：**保存失败后切走再回来，失败态与原因要保留**。
   * 旧行为在回原板时 adoptServerFacts 直接进入「保存中」并自动重排保存，失败原因随之消失。
   * 任务书要求 B 保存失败时在 B 保留状态与下一步入口：失败版本不自动重发，
   * 只有用户点重试或产生新的正式改动才重新开始。
   */
  const saveFailureHeldByBoard = new Set<string>();
  /**
   * #46（第五轮）：在途的恢复步骤（重新预判）。
   *
   * 同一板、同一恢复计划、同一候选只发一次；切回原板 / 重复进入 load / 触发保存时接回它。
   * 候选变了才会按最新候选开启新的步骤（旧响应只处理自己的记录）。
   */
  interface RecoveryStepFlight {
    boardId: string;
    planId: number;
    candidateKey: string;
    done: Promise<void>;
  }
  const recoveryStepInFlightByBoard = new Map<string, RecoveryStepFlight>();

  function recoveryPlanFor(targetBoardId: string): SaveRecoveryPlan | null {
    return saveRecoveryByBoard.get(targetBoardId) ?? null;
  }
  function setSaveRecoveryPlan(plan: SaveRecoveryPlan): void {
    saveRecoveryByBoard.set(plan.boardId, plan);
  }
  /** 只结束当前恢复步骤（计划）；**不动**整轮自动恢复的次数记录。 */
  function clearSaveRecoveryPlan(targetBoardId: string): void {
    saveRecoveryByBoard.delete(targetBoardId);
  }
  function endSaveRecoveryRound(targetBoardId: string): void {
    saveRecoveryRoundByBoard.delete(targetBoardId);
  }
  /**
   * #46（第七轮）：**用户真实编辑**结束上一轮自动恢复。
   *
   * 与 endSaveRecoveryRound 的区别：达到上限后的停止标记（saveHaltedByLimitByBoard）
   * 也必须一起解除 —— 否则用户改了内容、保存却永远不再发出（界面停在失败态）。
   * 任务书口径：「用户明确重试**或产生新的正式改动**时才开始新一轮」。
   */
  function endSaveRecoveryRoundForEdit(targetBoardId: string): void {
    endSaveRecoveryRound(targetBoardId);
    saveHaltedByLimitByBoard.delete(targetBoardId);
  }
  /** 保存成功 / 取消：这一轮自动恢复整体收尾（计划与次数一起结束）。 */
  function finishSaveRecovery(targetBoardId: string): void {
    clearSaveRecoveryPlan(targetBoardId);
    endSaveRecoveryRound(targetBoardId);
    saveHaltedByLimitByBoard.delete(targetBoardId);
  }
  function recoveryRoundFor(targetBoardId: string): SaveRecoveryRound | null {
    return saveRecoveryRoundByBoard.get(targetBoardId) ?? null;
  }
  /**
   * 记一次冲突（首次 PUT 失败也算一次）。有本轮记录就沿用；没有才开新一轮。
   * 重读 / 合并 / 切板都不调用它 —— 所以服务端推进版本不会重置次数。
   */
  function noteRecoveryConflict(targetBoardId: string): number {
    const round = saveRecoveryRoundByBoard.get(targetBoardId);
    if (!round) {
      saveRecoveryRoundByBoard.set(targetBoardId, { boardId: targetBoardId, attempts: 1 });
      return 1;
    }
    round.attempts += 1;
    return round.attempts;
  }
  /** 候选内容指纹：判断「这次重新预判针对的候选还是不是当前候选」。 */
  function boardCandidateKey(state: BoardState | null): string {
    return state ? JSON.stringify(candidateComparable(state)) : "";
  }

  /**
   * 这次保存是否已经被**同一块板面**上更新的保存接手。
   *
   * 只看同一块板面的代次与**候选内容**：别的板面的保存与它无关（切走再切回来不许把它判成被取代）；
   * 版本号会在切板 / 恢复会话 / 服务器事实合并时被重新赋值，拿它判断会把正常结果误判成「有更新候选」。
   */
  function saveAttemptSuperseded(attempt: SaveAttempt): boolean {
    if (boardId.value !== attempt.boardId) return false;
    if (attempt.token !== saveTokenFor(attempt.boardId)) return true;
    return boardCandidateMovedSince(attempt);
  }

  /**
   * 这次保存的候选相对**它自己发出的正文**有没有变化。
   *
   * 用内容比较而不是版本号：版本号会在切板面 / 恢复会话时被重新赋值，
   * 拿它判断「回执期间有没有新编辑」会把正常的成功回执误判成「有更新候选」。
   */
  function boardCandidateMovedSince(attempt: SaveAttempt): boolean {
    if (!board.value) return false;
    return !sameBoardCandidate(board.value, attempt.snapshot);
  }

  /** 两份候选是不是同一份（只比会进 PUT 正文的字段）。 */
  function sameBoardCandidate(a: BoardState, b: BoardState): boolean {
    return (
      JSON.stringify(candidateComparable(a)) === JSON.stringify(candidateComparable(b))
    );
  }

  function candidateComparable(state: BoardState): unknown {
    return {
      boardId: state.boardId ?? "",
      seq: state.seq ?? 0,
      cards: state.cards ?? [],
      groups: state.groups ?? [],
      links: state.links ?? [],
      selection: state.selection ?? [],
    };
  }

  async function saveNow(
    ownerOverride?: string,
    options: { recoveryContinuation?: boolean } = {},
  ): Promise<void> {
    const ownerBoardId = ownerOverride ?? boardId.value;
    /**
     * #46（第四轮）：这次保存只对**发起它的那块板面**有效。
     * 定时器 / 手动重试在板面切换后才触发时，候选已经随板面存进会话；
     * 切回来由那块板面自己重排，绝不按新板面的身份把旧候选发出去。
     */
    if (boardId.value !== ownerBoardId) return;
    if (!board.value) return;
    /**
     * #20：整板读取失败期间不许把「旧板面候选」写回服务器 —— 它可能已经过期。
     */
    if (boardEditBlockedReason.value !== null) {
      saveError.value = boardEditBlockedReason.value;
      saveStatus.value = "error";
      return;
    }
    /**
     * #46（第五轮）：不是自动恢复的续存（用户新编辑 / 用户点重试 / 新一轮提交前的保存），
     * 就结束上一轮的自动恢复次数记录 —— 下一次冲突从 0 开始、整轮重新有限。
     */
    /**
     * 达到上限后的停止状态：自动重排 / 切回原板 / 重读都不许重新发请求；
     * 用户明确点「重试保存」（直接调用 saveNow()，没有板面/续存参数）才解除。
     */
    if (saveHaltedByLimitByBoard.has(ownerBoardId)) {
      if (ownerOverride !== undefined || options.recoveryContinuation) {
        return;
      }
      saveHaltedByLimitByBoard.delete(ownerBoardId);
    }
    /**
     * #46（第八轮，第 1 项）：用户明确点「重试保存」（无板面 / 续存参数的 saveNow）时
     * 解除「失败版本保留」；自动重排不会走到这里，所以不会偷偷重发失败版本。
     */
    if (ownerOverride === undefined && !options.recoveryContinuation) {
      saveFailureHeldByBoard.delete(ownerBoardId);
    }
    if (!options.recoveryContinuation) {
      endSaveRecoveryRound(ownerBoardId);
    }
    /**
     * 这块板面正在做一次冲突恢复（已经读/预判，或等用户确认）：恢复流程自己会继续。
     * 触发保存时接回这次恢复：同一候选交给在途的重新预判；候选变了按最新事实重新核对。
     * 绝不对同一份候选并排再发一次保存 / 预判。
     */
    if (recoveryPlanFor(ownerBoardId)) {
      resumeBoardRecoveryIfNeeded(ownerBoardId);
      return;
    }
    /** 影响确认已经在等用户决定：这里不重复预判、也不保存（点「继续」走 confirmImpact）。 */
    if (pendingImpact.value && !impactConfirmed) return;
    /**
     * #46（第三/四轮）：这块板面已经有保存在飞 —— **接回原操作**，不再发第二份相同的候选。
     * - 候选没有变化：继续等同一份预判 / 保存；
     * - 旧请求已经进入写入或恢复阶段：等它结算，再基于服务端确认的版本处理新候选；
     * - 旧请求还停在预判阶段且候选已经更新：这次按最新候选接手（旧结果会因代次过期被丢弃）。
     */
    const inFlight = saveInFlightFor(ownerBoardId);
    if (inFlight) {
      const candidateMoved = boardCandidateMovedSince(inFlight.attempt);
      if (!candidateMoved || inFlight.attempt.stage !== "impact") {
        await inFlight.done;
        if (
          boardId.value === ownerBoardId &&
          dirty.value &&
          !pendingImpact.value &&
          !recoveryPlanFor(ownerBoardId) &&
          saveStatus.value !== "error"
        ) {
          scheduleSave();
        }
        return;
      }
    }
    if (saveTimer) {
      clearTimeout(saveTimer);
      saveTimer = null;
    }
    const snapshot = cloneState(board.value);
    /**
     * 这次保存对应的本机恢复记录版本：只有它真正覆盖的那一版成功后才可以删除。
     * 记录候选与这次 PUT 正文不一致（保存前又改了）→ 不认领，记录留给下一版。
     */
    const pendingBoardRecord = readPendingBoard(ownerBoardId);
    const pendingBoardVersion =
      pendingBoardRecord &&
      contentFingerprint(pendingBoardRecord.candidate) === contentFingerprint(snapshot)
        ? pendingBoardRecord.version
        : null;
    /**
     * 本次 PUT 对应的候选版本与「上次与服务器一致」版本（M1）：回执落地时用来判断
     * 「回执期间有没有出现更新的候选 / 更新的读取」。旧回执不许覆盖新候选（06 反例 A）。
     */
    const putRev = boardLocalRev;
    const putCleanRev = boardCleanRev;
    /**
     * N1：这次保存的生命周期代次。影响检查、写入、回执**整段**都要用它判断
     * 「是不是已经有更新的保存接手了」。
     */
    const token = nextSaveTokenFor(ownerBoardId);
    /**
     * #46（第八轮，第 8 项）：这次保存发起时该板面的撤回操作代次。
     * 保存回执只能结算它自己这一次撤回（并用回执的服务器版本核对撤回基线），
     * 旧保存成功不许把后来开始的新撤回判成已完成。
     */
    const cancelOpAtSaveStart = cancelRecoveryByBoard.value[ownerBoardId]?.opSeq;
    /**
     * #46（第四轮）：**发起时固定请求身份** —— 操作标签与影响确认句柄都属于「这次保存」：
     * 影响预判 / 网络请求期间用户可能切走，那时全局值已经是另一块板面的。
     */
    const opLabel = lastOpLabel.value || "op";
    const confirmPayload = impactConfirmed && pendingConfirm ? { ...pendingConfirm } : undefined;
    /**
     * R29（契约 §2.4）：这次写入按**候选的归属板面**带上它自己那个真实话题。
     * 切走后发出的保存不许用新板面的话题（服务端据此做 board_topic_mismatch 归属核对）。
     */
    const topicPayload = topicIdForBoard(ownerBoardId) || undefined;
    const attempt: SaveAttempt = {
      boardId: ownerBoardId,
      putRev,
      putCleanRev,
      token,
      snapshot,
      opLabel,
      confirmPayload,
      serverSeq: Number(snapshot.seq ?? 0),
      stage: "impact",
      pendingDraftClears: new Map(
        [...pendingDraftClears].filter(([, entry]) => entry.boardId === ownerBoardId),
      ),
      pendingBoardVersion,
    };
    /** 这次保存的归属板面此刻是不是当前板面（任何 await 之后写状态前先问一句）。 */
    const ownerIsCurrent = () => boardId.value === ownerBoardId;
    /** 回执之后是否还要再存一次（服务端要求用最新版本重来）。 */
    let resumeSave = false;
    /**
     * F3：正文内容冲突必须先由用户决定（本页候选与服务器同一张卡片都被改过），
     * 不许静默覆盖服务器上的那一份，也不许把本页候选悄悄丢掉。
     */
    if (Object.keys(boardContentConflicts.value).length > 0) {
      const ids = Object.keys(boardContentConflicts.value).join("、");
      saveStatus.value = "error";
      saveError.value = "本页候选与服务器上同一张卡片的正文都有改动（" + ids + "），请选择保留哪一份后再保存";
      dirty.value = true;
      return;
    }
    /**
     * F07：本地删除的对象在服务器上被改过 —— 必须先由用户明确选择
     * （保持删除 / 恢复服务器版），否则保存会把对方的修改丢掉、或者本地删除被静默复活。
     */
    if (Object.keys(boardRemovalConflicts.value).length > 0) {
      const ids = Object.keys(boardRemovalConflicts.value).join("、");
      saveStatus.value = "error";
      saveError.value = "本地删除了这些对象，但服务器上它们被改过（" + ids + "）：请选择保持删除还是恢复服务器版后再保存";
      dirty.value = true;
      return;
    }
    /**
     * #46（第四轮）：**在首次网络请求前**登记这次保存 —— 预判、写入与冲突恢复共用同一条
     * 在途记录（切走时不清、切回接回；旧操作的 finally 只清理自己的记录）。
     */
    let releaseFlight!: () => void;
    const flightGate = new Promise<void>((resolve) => {
      releaseFlight = resolve;
    });
    const flight: SaveFlight = { attempt, done: flightGate };
    saveInFlightByBoard.set(ownerBoardId, flight);
    const run = (async () => {
      try {
        // 保存前先问服务端一句：这次改动会不会碰到正在执行任务依赖的材料？
        // 会 → 不保存，把影响说明交给用户决定（继续=保存并暂停相关任务；取消=不改动，任务继续）。
        if (!impactConfirmed && activeIntents.value.length > 0) {
          attempt.stage = "impact";
          try {
            const check = await runImpactCheck(ownerBoardId, snapshot.seq, snapshot);
            // N1：预判在飞期间用户完成了更新的一版 —— 这一次的旧候选**不许再发出去**，
            // 否则旧写入会把已保存的新版覆盖掉。
            if (saveAttemptSuperseded(attempt)) {
              if (ownerIsCurrent() && dirty.value && !pendingImpact.value) scheduleSave();
              return;
            }
            // 只有**执行中**的任务才需要「先说明影响再让用户决定」。
            // 已经暂停的任务不该拦住保存：它的依据已经失效是历史事实。
            const running = new Set(
              intents.value.filter((item) => item.status === "running").map((item) => item.id),
            );
            const affected = (check.affected ?? check.affectedTasks ?? []) as ImpactTaskRef[];
            if (check.ok === false) {
              /**
               * #46（第四轮）：预判失败同样归原板面。已经切走时不写当前板面，
               * 把「回原板要重新核对」的事实留在原板面的会话里。
               */
              if (!ownerIsCurrent()) {
                setSaveRecoveryPlan({
                  boardId: ownerBoardId,
                  planId: ++recoveryPlanSeq,
                  kind: "impact_confirmation_required",
                  reason: check.reason ?? "预判没有完成",
                  scopeChanged: false,
                  affectedTasks: null,
                  needsRead: false,
                  attemptToken: token,
                  attemptRev: putRev,
                  snapshotSeq: attempt.serverSeq,
                });
                writeSaveResultToStashedSession(ownerBoardId, {
                  saveStatus: "idle",
                  impactCheckError: "这次保存前的影响预判没有完成，保存已暂停（" + (check.reason || "原因未知") + "）",
                  dirty: true,
                });
                return;
              }
              impactCheckError.value = "这次保存前的影响预判没有完成，保存已暂停（" + (check.reason || "原因未知") + "）";
              saveStatus.value = "idle";
              return;
            }
            const blocking = affected.filter((item) => running.has(item.intentId));
            const needsConfirm =
              check.impactConfirmationRequired === true ? affected.length > 0 : blocking.length > 0;
            if (needsConfirm) {
              /**
               * 确认必须绑定这次预判的候选版本与范围（M4/08 路径2），
               * 并且**只落到发起保存的板面**（切走后写进它自己的会话，切回来再显示）。
               */
              const pending = buildImpactConfirmState(ownerBoardId, check, putRev, snapshot.seq, snapshot);
              if (!pending) {
                if (!ownerIsCurrent()) return;
                impactCheckError.value =
                  "这次保存前的影响预判没有完成，保存已暂停（服务端没有给出可用的影响确认记录）";
                saveStatus.value = "idle";
                return;
              }
              showImpactConfirmFor(ownerBoardId, pending);
              return;
            }
            // 预判在离开期间才回来：结果仍属原板面，切回来再按它的最新状态继续（不在这里发 PUT）
            if (!ownerIsCurrent()) return;
            impactCheckError.value = null;
          } catch (err) {
            // N1：这次预判已经被更新的保存接手：它的失败不属于当前候选，不许据此报错/停住
            if (saveAttemptSuperseded(attempt)) {
              if (ownerIsCurrent() && dirty.value && !pendingImpact.value) scheduleSave();
              return;
            }
            if (!ownerIsCurrent()) {
              writeSaveResultToStashedSession(ownerBoardId, {
                saveStatus: "idle",
                impactCheckError: "这次保存前的影响预判没有完成，保存已暂停（" + ((err as Error).message || "原因未知") + "）",
                dirty: true,
              });
              return;
            }
            // 影响预判失败（08 路径1）：保存暂停、候选保留、真实原因可见，不阻塞在无解释的等待里。
            impactCheckError.value = "这次保存前的影响预判没有完成，保存已暂停（" + ((err as Error).message || "原因未知") + "）";
            saveStatus.value = "idle";
            return;
          }
        }
        if (ownerIsCurrent()) impactCheckError.value = null;
        /**
         * #46（第二轮）：PUT 的目标板面 = 这份候选的归属（ownerBoardId），
         * 不是「请求发出这一刻的 boardId」—— 影响预判期间用户可能已经切走。
         */
        attempt.stage = "put";
        /**
         * #46（第八轮，第 1/12 项）：真正发出写入时，这块板面的保存状态必须是「保存中」。
         * 切板 / 撤销重做等操作可能在排上这次保存之后、请求发出之前把状态写成「已保存」——
         * 那会让界面在写入还在飞时宣称已保存（附件提示也会被误判为终态）。
         */
        if (boardId.value === ownerBoardId) saveStatus.value = "saving";

        const result = await api.saveBoardState(
          ownerBoardId,
          snapshot,
          opLabel,
          confirmPayload,
          topicPayload,
        );
        /**
         * #46（第三轮）：**处理回执前先定位归属**。
         *
         * 保存期间用户可能已经切走：这时当前 board.value 是另一块板面的内容，
         * 把这次回执的 pending / 服务端版本 / 保存状态写上去就是串数据。
         */
        const stillOwner = boardId.value === ownerBoardId;
        if (!stillOwner) {
          const stashed = boardSaveSessions.get(ownerBoardId);
          if (stashed) {
            const acceptedSeq = Number(result.seq);
            if (result.pending) stashed.pendingSubmissionChanges = result.pending;
            if (Number.isFinite(acceptedSeq)) {
              stashed.knownServerSeq = Math.max(stashed.knownServerSeq, acceptedSeq);
            }
            stashed.lastSavedAt = result.savedAt;
            stashed.saveError = null;
            stashed.impactCheckError = null;
            const stashedCandidateMoved = !sameBoardCandidate(stashed.board, attempt.snapshot);
            if (stashedCandidateMoved) {
              // 候选更新过：只吸收版本事实（seq / updatedAt / 权威 version），不覆盖正文
              stashed.board = result.state
                ? absorbAuthoritativeVersions(
                    applyParticipation({
                      ...stashed.board,
                      seq: Number.isFinite(acceptedSeq) ? acceptedSeq : stashed.board.seq,
                      updatedAt: result.savedAt ?? stashed.board.updatedAt,
                    }),
                    applyParticipation(result.state),
                  )
                : {
                    ...stashed.board,
                    seq: Number.isFinite(acceptedSeq) ? acceptedSeq : stashed.board.seq,
                    updatedAt: result.savedAt ?? stashed.board.updatedAt,
                  };
              stashed.dirty = true;
              stashed.saveStatus = "saving";
            } else {
              const savedState = applyParticipation(clampBoardBounds(result.state));
              const nextBoard = forceParticipationChoices(savedState);
              stashed.board = nextBoard;
              stashed.cleanState = cloneState(nextBoard);
              stashed.boardCleanRev = attempt.putRev;
              stashed.dirty = false;
              stashed.saveStatus = "saved";
              stashed.impactConfirmed = false;
              stashed.pendingConfirm = null;
              if (confirmPayload) {
                stashed.confirmedCheck = {
                  checkId: confirmPayload.checkId,
                  savedSeq: result.seq ?? attempt.putRev,
                };
              } else {
                stashed.confirmedCheck = null;
              }
            }
          }
          /**
           * #46（第七轮）：**后台成功回执同样要清对应旧草稿**。
           *
           * 缺陷：用户切到 A 后 B 的正式保存成功，正式内容保住了，B 的旧草稿却没被清掉
           * （清除逻辑只在「回执到达时正在原板」的分支里执行）。这里与前台成功走同一套判断：
           * 只清这次保存发起时冻结的登记，登记后有更新版本则保留新草稿。
           * 第八轮：用这次回执里的板面状态核对「正式编辑真的落库」，撤销后的登记不许清草稿。
           */
          applyDraftClearsForSave(attempt, result.state ? applyParticipation(result.state) : null);
          // 后台成功同样只清掉这次保存覆盖的那一版本机板面记录（候选已更新则保留）
          const stashedForClear = boardSaveSessions.get(ownerBoardId);
          if (
            !stashedForClear ||
            contentFingerprint(stashedForClear.board) === contentFingerprint(attempt.snapshot)
          ) {
            clearPendingBoardRecoveryForSave(attempt);
          }
          /**
           * #46（第七轮）：受影响任务以**本次保存回执**为准 —— 记到原板自己的会话里，
           * 切回原板看确认结果时如实说明这次真实暂停了哪些任务。
           */
          {
            const impact = (result as { materialImpact?: { paused?: Intent[] } }).materialImpact;
            const stashedSession = boardSaveSessions.get(ownerBoardId);
            if (stashedSession) stashedSession.lastSavePaused = impact?.paused ?? [];
          }
          // 服务端接受了这次写入：整轮自动恢复到此收尾（计划与次数一起结束）
          saveFailureHeldByBoard.delete(ownerBoardId);
          finishSaveRecovery(ownerBoardId);
          /**
           * #46（第八轮，第 8 项）：后台保存成功同样只能结算**发起这次保存时**的那一次撤回，
           * 且回执里的服务器版本必须已到达撤回基线 —— 旧保存成功不许关掉后来开始的新撤回。
           */
          settleCancelRecovery(true, null, ownerBoardId, cancelOpAtSaveStart, {
            seq: Number.isFinite(Number(result.seq)) ? Number(result.seq) : undefined,
          });
          /**
           * #46（第七轮）：附件关联的结算必须核对**这次保存回执里的板面状态** ——
           * 快照里还没有这次关联时继续显示待保存（旧回执不冒充成功）。
           */
          settleCardImportSaveForBoard(
            ownerBoardId,
            true,
            null,
            result.state ? applyParticipation(result.state) : null,
            attempt.snapshot,
          );
          return;
        }
        // #80：保存回执里的 pending 是服务端刚重算的「相对上次成功提交还剩下的改动」
        capturePendingFromSave(result, ownerBoardId);
        finishSaveRecovery(ownerBoardId);
        /**
         * #46（第三轮）：回执是否覆盖了「更新的候选」必须按**这次请求自己的候选**判断
         * （内容比较），不能用全局版本号 —— 切走再切回来会重新赋值它。
         */
        const newerCandidate = boardCandidateMovedSince(attempt);
        const boardReadAdvanced = boardCleanRev !== putCleanRev;
        /**
         * F08：服务器**已经确认**的这一版是独立的版本事实，与「用户正在编辑哪个候选」无关，
         * 必须一直单调推进。
         */
        const acceptedServerSeq = Number(result.seq);
        if (Number.isFinite(acceptedServerSeq)) {
          knownServerSeq = Math.max(knownServerSeq, acceptedServerSeq);
        }
        if (newerCandidate || boardReadAdvanced) {
          /**
           * R3：必须把两件事**分开接收** ——「服务器已经接受了这一版」是已经发生的版本事实；
           * 「用户正在编辑的是更新的候选」是另一件事。这里只吸收版本事实（seq / updatedAt），
           * 绝不整块替换用户正在写的候选正文。
           */
          const cleanUnchanged = boardCleanRev === putCleanRev;
          if (newerCandidate && cleanUnchanged && board.value) {
            boardCleanRev = putRev;
            if (Number.isFinite(acceptedServerSeq)) {
              const aligned = applyParticipation({
                ...board.value,
                seq: acceptedServerSeq,
                updatedAt: result.savedAt ?? board.value.updatedAt,
              });
              board.value = result.state
                ? absorbAuthoritativeVersions(aligned, applyParticipation(result.state))
                : aligned;
            } else if (result.state) {
              board.value = absorbAuthoritativeVersions(
                board.value,
                applyParticipation(result.state),
              );
            }
            // 被接受的这一版就是新的「与服务器一致」事实（F1 的撤回基线随之前进）
            if (result.state) cleanState = cloneState(applyParticipation(result.state));
          }
          dirty.value = newerCandidate;
          if (newerCandidate) {
            confirmedCheck = null;
            pendingConfirm = null;
          }
          saveStatus.value = newerCandidate ? "saving" : "saved";
          lastSavedAt.value = result.savedAt;
          impactConfirmed = false;
          if (newerCandidate) scheduleSave();
          return;
        }
        // 服务器接受了这次写入：这是**已保存事实**（F1 的撤回也由它确认）
        saveFailureHeldByBoard.delete(ownerBoardId);
        settleCancelRecovery(true, null, ownerBoardId, cancelOpAtSaveStart, {
          seq: Number.isFinite(acceptedServerSeq) ? acceptedServerSeq : undefined,
        });
        /*
          Phase 2：保存回执同样是服务器事实 —— 对齐参与口径，并把还没被服务器确认的
          用户参与选择保留下来（旧后端的回执里没有 participation 时不能把它抹掉）。
        */
        const savedState = applyParticipation(clampBoardBounds(result.state));
        reconcileParticipationChoices(savedState);
        board.value = forceParticipationChoices(savedState);
        // #46：保存回执给出的就是这块板面的服务端事实（内容可用，不是空占位）
        if (String(board.value.boardId ?? "") === boardId.value) {
          boardContentBoardId = boardId.value;
          boardContentIsPlaceholder = false;
        }
        cleanState = cloneState(board.value);
        reconcileCheckedChoices(board.value);
        boardCleanRev = putRev;
        lastSavedAt.value = result.savedAt;
        saveStatus.value = "saved";
        saveError.value = null;
        dirty.value = false;
        impactConfirmed = false;
        if (confirmPayload) {
          // 这次保存由用户确认授权：记住它授权的已保存版本，供提交时校验
          confirmedCheck = { checkId: confirmPayload.checkId, savedSeq: result.seq ?? putRev };
        }
        pendingConfirm = null;
        /*
         * 07：正式变更真的落地了，才执行登记的草稿清除。
         * #46（第七轮）：这里只清**这次保存发起时冻结的**登记（前台 / 后台成功回执走同一套判断）；
         * 版本守卫：登记之后用户又输入了更新版本（draftKeySeq 前进）→ 该次登记作废，
         * 新草稿原样保留。
         * 第八轮：用这份回执的板面状态核对「这次正式编辑真的落库」，撤销后的登记不许清草稿。
         */
        applyDraftClearsForSave(attempt, savedState);
        // 这次保存真的覆盖了当前候选：清掉同一版本的板面恢复记录（更新过的版本保留）
        clearPendingBoardRecoveryForSave(attempt);
        // #46（第七轮）：本轮保存回执的板面状态就是这次附件关联的落库证明。
        settleCardImportSaveForBoard(ownerBoardId, true, null, savedState, attempt.snapshot);
        const impact = (result as { materialImpact?: { paused?: Intent[] } }).materialImpact;
        // N2：这一次保存真实撤回/暂停了哪些任务，以服务端回执为准（客户端不猜）
        lastSavePaused.value = impact?.paused ?? [];
        if (impact?.paused?.length) {
          materialPaused.value = impact.paused;
          void loadIntents();
        }
        // 保存只落到本机板面；顺手刷新「本次互动材料的范围」让提交前预览是新的。
        void refreshVisibleRange();
      } catch (err) {
        const status = (err as { status?: number }).status;
        const failure = (err as { payload?: SaveFailurePayload }).payload;
        const conflictKind = conflictKindOf(status, failure?.error);
        /**
         * #46（第四轮）：失败同样**先定位归属**。
         *
         * - 已经切走、普通失败：写进原板自己的会话（当前板面一个字段都不动）；
         * - 已经切走、可恢复冲突：把恢复计划留给原板（回原板再「重读 → 重新预判 → 等确认」）。
         */
        if (boardId.value !== ownerBoardId) {
          if (attempt.token !== saveTokenFor(ownerBoardId)) return;
          if (conflictKind) {
            /**
             * #46（第七轮）：**后台收到的冲突同样计入整轮上限**。
             *
             * 缺陷：可恢复 409 只有在「回执到达时正在原板」的分支里才调用
             * noteRecoveryConflict；切走之后的每一次冲突都不计数，于是「每次发出 B 的保存
             * 就切到 A、再让后端返回冲突」能发出远超 4 次的写入（实测同一轮第 6 次）。
             * 正确口径：前台与后台的可恢复 409 走同一套计数；同一失败回执只结算一次。
             */
            const attempts = noteRecoveryConflict(ownerBoardId);
            if (attempts >= SAVE_RECOVERY_MAX_PUTS) {
              finishSaveRecovery(ownerBoardId);
              cancelScheduledSaveFor(ownerBoardId);
              saveHaltedByLimitByBoard.add(ownerBoardId);
              saveFailureHeldByBoard.add(ownerBoardId);
              const limitReason =
                "服务端上这个板面的版本一直在变化，这次保存没有完成（已自动重来 3 次）。" +
                "请确认是否有其他窗口或页面正在同时编辑，然后点重试";
writeSaveResultToStashedSession(ownerBoardId, {
                saveStatus: "error",
                saveError: limitReason,
                dirty: true,
              });
              settleCardImportSaveForBoard(ownerBoardId, false, limitReason, null, attempt.snapshot);
              return;
            }
            setSaveRecoveryPlan({
              boardId: ownerBoardId,
              planId: ++recoveryPlanSeq,
              kind: conflictKind,
              reason: failure?.reason ?? "",
              scopeChanged: failure?.scopeChanged === true,
              affectedTasks: failure?.affectedTasks ?? null,
              needsRead: true,
              attemptToken: token,
              attemptRev: putRev,
              snapshotSeq: attempt.serverSeq,
            });
            writeSaveResultToStashedSession(ownerBoardId, {
              saveStatus: "idle",
              saveError: null,
              dirty: true,
              impactConfirmed: false,
              pendingConfirm: null,
            });
          } else {
            /**
             * 原板面自己的保存失败：保留失败态，回到它时不自动重发（第 1 项）。
             * 但如果失败之后原板面又产生了新的正式改动（例如刚关联了新附件），
             * 那不是「同一个失败版本」—— 新候选仍要能自动保存，所以不保留停止标记。
             */
            const stashedForFailure = boardSaveSessions.get(ownerBoardId);
            const candidateMovedAtFailure = stashedForFailure
              ? !sameBoardCandidate(stashedForFailure.board, attempt.snapshot)
              : false;
            if (!candidateMovedAtFailure) saveFailureHeldByBoard.add(ownerBoardId);
            else saveFailureHeldByBoard.delete(ownerBoardId);
            writeSaveResultToStashedSession(ownerBoardId, {
              saveStatus: "error",
              saveError: (err as Error).message,
              dirty: true,
              failureHoldsForCurrentCandidate: !candidateMovedAtFailure,
            });
            settleCardImportSaveForBoard(ownerBoardId, false, (err as Error).message, null, attempt.snapshot);
          }
          return;
        }
        // N1：已经有更新的保存接手 —— 这次的结果不属于当前候选，不许据此改写状态或报错
        if (saveAttemptSuperseded(attempt)) return;
        /**
         * N1 服务端保护：旧版本的整板写入被拒。先读最新事实合并进候选，再用最新版本重走
         * 保存（含影响预判与影响确认），即 F3 的可恢复流程。
         */
        if (conflictKind) {
          attempt.stage = "recovery";
          const outcome = await handleSaveConflict(attempt, conflictKind, failure);
          if (outcome === "resume") resumeSave = true;
          return;
        }
        saveStatus.value = "error";
        saveError.value = (err as Error).message;
        dirty.value = true;
        // 前台失败同样保留，等用户重试 / 新编辑（第 1 项）；候选已更新的不算同一失败版本
        if (!boardCandidateMovedSince(attempt)) saveFailureHeldByBoard.add(ownerBoardId);
        else saveFailureHeldByBoard.delete(ownerBoardId);
        settleCardImportSaveForBoard(ownerBoardId, false, saveError.value, null, attempt.snapshot);
      } finally {
        /**
         * #46（第三/四轮）：旧请求的 finally **只清理它自己的在途记录**。
         */
        if (saveInFlightByBoard.get(ownerBoardId) === flight) {
          saveInFlightByBoard.delete(ownerBoardId);
        }
        releaseFlight();
      }
    })();
    await run;
    // N1/F3：服务端要求「用最新版本重来」时，这里必须真的再发一次；
    // 收敛由代次 + 恢复状态保证（不会无界重试：要么保存成功，要么停在明确失败上）。
    if (
      resumeSave &&
      boardId.value === ownerBoardId &&
      dirty.value &&
      !pendingImpact.value &&
      !recoveryPlanFor(ownerBoardId) &&
      saveStatus.value !== "error"
    ) {
      scheduleSave();
    }
  }

  /** 服务端 409 失败体的形状（与 services/interactive 解出的 payload 一致）。 */
  interface SaveFailurePayload {
    error?: string;
    reason?: string;
    scopeChanged?: boolean;
    affectedTasks?: ImpactTaskRef[];
    currentSeq?: number;
  }

  /** 服务端 409 的三种可恢复冲突（其它错误不走恢复流程）。 */
  function conflictKindOf(status: number | undefined, error: unknown): SaveConflictKind | null {
    if (status !== 409) return null;
    if (error === "stale_state" || error === "impact_confirmation_required" || error === "stale_check") {
      return error;
    }
    return null;
  }

  function conflictReasonText(kind: SaveConflictKind, reason: string): string {
    if (kind === "stale_state") return "服务端已有更新的已保存版本（" + reason + "）";
    if (kind === "impact_confirmation_required") return "这次保存需要先做影响确认，但板面版本已经变化";
    return "这次改动的影响确认已经过期（" + reason + "）";
  }

  /**
   * #46（第四轮）：409 之后按**原板面**继续恢复：重读 → 重新预判 → 等待用户确认。
   *
   * 每个 await 之后都先核对原板与操作身份：
   * - 仍是当前：照既有规则写状态、继续下一步；
   * - 已经切走：把恢复所需的事实存进原板会话（恢复计划），当前板面一个字段都不动，
   *   切回原板后再基于它的最新状态继续（保留既有的重试上限与失败重试入口）。
   */
  async function handleSaveConflict(
    attempt: SaveAttempt,
    kind: SaveConflictKind,
    failure: SaveFailurePayload | undefined,
  ): Promise<"resume" | "stopped"> {
    const owner = attempt.boardId;
    const isCurrent = () => boardId.value === owner;
    const reason = failure?.reason ?? "板面版本已经变化";
    const affectedTasks = failure?.affectedTasks?.length ? failure.affectedTasks : null;
    const planBase = {
      boardId: owner,
      planId: ++recoveryPlanSeq,
      kind,
      reason,
      scopeChanged: failure?.scopeChanged === true,
      affectedTasks,
      attemptToken: attempt.token,
      attemptRev: attempt.putRev,
      snapshotSeq: attempt.serverSeq,
    };
    // 用户上一次的影响确认已经作废：这次保存要重新走门
    if (isCurrent()) {
      impactConfirmed = false;
      pendingConfirm = null;
    } else {
      writeSaveResultToStashedSession(owner, { impactConfirmed: false, pendingConfirm: null });
    }
    /**
     * #46（第五轮）：整轮自动恢复的次数**只在这里累计**。
     * 重读 / 合并 / 防抖重排 / 切板往返都不再调用它，所以服务端推进版本不会把次数清零；
     * 首次 PUT 失败算 1 次，达到上限（首次 + 最多 3 次自动重试）就停下来。
     */
    const attempts = noteRecoveryConflict(owner);
    if (attempts >= SAVE_RECOVERY_MAX_PUTS) {
      finishSaveRecovery(owner);
      cancelScheduledSaveFor(owner);
      const limitReason =
        "服务端上这个板面的版本一直在变化，这次保存没有完成（已自动重来 3 次）。" +
        "请确认是否有其他窗口或页面正在同时编辑，然后点重试";
      saveHaltedByLimitByBoard.add(owner);
      if (!isCurrent()) {
        writeSaveResultToStashedSession(owner, { saveStatus: "error", saveError: limitReason, dirty: true });
        return "stopped";
      }
      saveStatus.value = "error";
      saveError.value = limitReason;
      dirty.value = true;
      settleCardImportSaveForBoard(owner, false, limitReason, null, attempt.snapshot);
      saveHaltedByLimitByBoard.add(owner);
      return "stopped";
    }
    /**
     * 恢复的后续步骤属于**原板面**：已经离开时先把计划存进原板会话，
     * 切回来后基于该板最新状态继续。
     */
    if (!isCurrent()) {
      setSaveRecoveryPlan({ ...planBase, needsRead: true });
      writeSaveResultToStashedSession(owner, {
        saveStatus: "idle",
        saveError: null,
        dirty: true,
      });
      return "stopped";
    }
    saveStatus.value = "idle";
    saveError.value = null;
    attempt.stage = "recovery";
    const read = await recoverCandidateFromServer(owner, conflictReasonText(kind, reason));
    if (!isCurrent()) {
      setSaveRecoveryPlan({
        ...planBase,
        needsRead: true,
        ...(read.status === "failed" ? { reason: read.reason ?? reason } : {}),
      });
      writeSaveResultToStashedSession(
        owner,
        read.status === "failed"
          ? { saveStatus: "error", saveError: read.reason ?? "读取最新板面事实失败", dirty: true }
          : { saveStatus: "idle", saveError: null, dirty: true },
      );
      return "stopped";
    }
    if (read.status === "failed") {
      /**
       * 读取失败时如实停在失败上（候选保留、可重试）；读取成功也绝不是「保存成功」——
       * 这里只把状态收回 idle，真正的保存结果只能由 PUT 回执决定。
       */
      if (kind === "stale_state") {
        saveStatus.value = "error";
        saveError.value = read.reason ?? "读取最新板面事实失败";
        dirty.value = true;
        return "stopped";
      }
    } else {
      saveStatus.value = "idle";
    }
    if (kind === "stale_state") {
      if (read.status === "failed") return "stopped";
      clearSaveRecoveryPlan(owner);
      return "resume";
    }
    /**
     * R5/F3：需要重新取得有效确认。读取失败**不能**让用户连确认说明都看不到：
     * 仍按原板当前候选重新预判，把「最新事实没取到」如实写进说明里。
     */
    const note =
      read.status === "failed"
        ? "板面最新事实没有取到：" +
          (read.reason ?? "原因未知") +
          "。下面是按当前候选重新预判的范围；若版本已经变化，保存时会再要求你确认。"
        : kind === "stale_check" && failure?.scopeChanged === true
          ? "重新核对后发现受影响的运行中任务与刚才的说明不同：下面是当前的完整范围，" +
            "这次改动还没有保存、任务也都还没被暂停，请按它重新确认。"
          : undefined;
    /**
     * 预判在飞期间用户可能继续编辑：候选变了按最新候选重新核对（有界 3 次）；
     * 每次结果返回都先核对原板与操作身份，旧结果不写任何状态。
     */
    let outcome: "confirm" | "ok" | "blocked" | "away" | "stale" = "stale";
    for (let round = 0; round < 3 && outcome === "stale"; round += 1) {
      outcome = await recheckImpactForCurrentCandidate(owner, affectedTasks ?? undefined, note);
      if (!isCurrent()) {
        setSaveRecoveryPlan({ ...planBase, needsRead: false });
        writeSaveResultToStashedSession(owner, {
          saveStatus: "idle",
          saveError: null,
          dirty: true,
        });
        return "stopped";
      }
    }
    if (outcome === "stale") {
      impactCheckError.value =
        "这次保存前的影响预判没有完成，保存已暂停（等待期间候选一直在变化，已按最新候选重新核对 3 次）";
      return "stopped";
    }
    clearSaveRecoveryPlan(owner);
    if (outcome === "blocked") {
      if (read.status === "failed" && impactCheckError.value) {
        impactCheckError.value =
          (read.reason ?? "") + "；重新预判也没有完成（" + impactCheckError.value + "）";
      }
      return "stopped";
    }
    if (outcome === "ok") return "resume";
    return "stopped";
  }

  /**
   * #46（第四/五轮）：回到原板面后继续它自己的冲突恢复。
   * 只有「整板读取已经落定」（load() 成功）或「触发保存」时才会调用 —— 读取本身就是恢复的第一步。
   *
   * 同一板、同一恢复计划、同一候选只发一次重新预判：已经在途就接回它，
   * 重复进入 load() / 切回原板 / 触发保存都不会再发第二份。
   */
  function resumeBoardRecoveryIfNeeded(targetBoardId: string): void {
    const plan = recoveryPlanFor(targetBoardId);
    if (!plan) return;
    if (boardId.value !== targetBoardId) return;
    if (saveInFlightFor(targetBoardId)) return;
    const candidateKey = boardCandidateKey(board.value);
    const running = recoveryStepInFlightByBoard.get(targetBoardId);
    if (running && running.planId === plan.planId && running.candidateKey === candidateKey) return;
    void continueBoardRecovery(plan);
  }

  async function continueBoardRecovery(plan: SaveRecoveryPlan): Promise<void> {
    const owner = plan.boardId;
    if (boardId.value !== owner) return;
    if (saveInFlightFor(owner)) return;
    const candidateKey = boardCandidateKey(board.value);
    /**
     * 接回同一份在途重新预判：不重复发请求；等它结算后由它自己收尾。
     */
    const running = recoveryStepInFlightByBoard.get(owner);
    if (running && running.planId === plan.planId && running.candidateKey === candidateKey) {
      await running.done;
      return;
    }
    /** 回到原板时已经没有待保存候选（例如这次冲突之前已由更新的保存收尾）：计划作废。 */
    if (!dirty.value && !pendingImpact.value) {
      clearSaveRecoveryPlan(owner);
      return;
    }
    if (plan.kind === "stale_state") {
      // 回到原板时的整板读取已经把最新事实合并进候选：直接继续这次保存（整轮恢复次数继续生效）
      clearSaveRecoveryPlan(owner);
      scheduleSave();
      return;
    }
    /**
     * 候选可能在离开期间被改过：不信任离开前的预判结果，
     * 先按原板**当前**候选与任务范围重新核对，再决定是否显示可操作的确认。
     * 候选每变一次最多再核对 3 次；仍在对变就如实停在「预判没有完成」，不无界重发。
     */
    plan.staleRounds = (plan.staleRounds ?? 0) + 1;
    if (plan.staleRounds > 3) {
      clearSaveRecoveryPlan(owner);
      impactCheckError.value =
        "这次保存前的影响预判没有完成，保存已暂停（等待期间候选一直在变化，已按最新候选重新核对 3 次）";
      return;
    }
    const note =
      plan.kind === "stale_check" && plan.scopeChanged
        ? "重新核对后发现受影响的运行中任务与刚才的说明不同：下面是当前的完整范围，" +
          "这次改动还没有保存、任务也都还没被暂停，请按它重新确认。"
        : undefined;
    /**
     * #46（第五轮）：**在首次 await 之前登记在途步骤** —— 切回原板 / 重复 load / 触发保存时接回它。
     * 旧步骤的 finally 只删自己的记录，绝不覆盖较新的计划 / 确认。
     */
    let releaseStep!: () => void;
    const stepDone = new Promise<void>((resolve) => {
      releaseStep = resolve;
    });
    const step: RecoveryStepFlight = {
      boardId: owner,
      planId: plan.planId,
      candidateKey,
      done: stepDone,
    };
    recoveryStepInFlightByBoard.set(owner, step);
    let outcome: "confirm" | "ok" | "blocked" | "away" | "stale" = "away";
    try {
      outcome = await recheckImpactForCurrentCandidate(
        owner,
        plan.affectedTasks ?? undefined,
        note,
        () =>
          boardId.value === owner &&
          recoveryPlanFor(owner)?.planId === plan.planId &&
          recoveryStepInFlightByBoard.get(owner) === step,
      );
    } finally {
      if (recoveryStepInFlightByBoard.get(owner) === step) recoveryStepInFlightByBoard.delete(owner);
      releaseStep();
    }
    if (boardId.value !== owner) return;
    /**
     * #46（第七轮）：**处理权核对** —— 这次步骤结束时，处理权可能已经交给更新的步骤。
     *
     * 缺陷：旧预判结束时仍会走到下面的 clearSaveRecoveryPlan()，把两者共用的恢复计划清掉；
     * 新预判随后返回时已经没有计划可继续，保存就此停住（新确认也显示不出来）。
     * 正确口径：只有**仍然拥有处理权**的步骤才允许清理计划 / 展示确认 / 安排下一次保存；
     * 较早的步骤只清理自己的记录。
     */
    const newerStep = recoveryStepInFlightByBoard.get(owner);
    if (newerStep && newerStep !== step) return;
    /** 旧响应：计划已经换了（更新的冲突 / 已显示新确认）→ 不覆盖、也不清理新记录。 */
    const currentPlan = recoveryPlanFor(owner);
    if (!currentPlan || currentPlan.planId !== plan.planId) return;
    if (outcome === "stale") {
      // 候选 / 依据在预判期间变了：按最新候选重新核对（同一轮恢复，次数不变）
      resumeBoardRecoveryIfNeeded(owner);
      return;
    }
    clearSaveRecoveryPlan(owner);
    if (outcome === "blocked") return;
    if (outcome === "ok") scheduleSave();
  }

  function undo() {
    if (!canUndo.value || !board.value) return;
    endSaveRecoveryRoundForEdit(boardId.value);
    saveFailureHeldByBoard.delete(boardId.value);
    const previous = undoStack.value.pop() as string;
    redoStack.value.push(JSON.stringify(board.value));
    const reverted = JSON.parse(previous) as BoardState;
    // 撤销也是一次板面变化：勾选/正文冲突的记账要跟着走（N5 保护不能拿旧值覆盖）
    trackCheckedChanges(board.value, reverted);
    settleContentConflicts(board.value, reverted);
    board.value = reverted;
    // 撤销让这次正式编辑不再成立：对应的待清除登记随之失效（草稿保留）
    reconcileDraftClearRegistrations(reverted);
    // 撤销附件关联：立刻结束对应的「关联待保存」等待（第 12 项）
    reconcileCardImportAssociations(reverted);
    boardLocalRev += 1;
    dirty.value = true;
    lastOpLabel.value = "撤销";
    scheduleSave();
  }

  function redo() {
    if (!canRedo.value || !board.value) return;
    endSaveRecoveryRoundForEdit(boardId.value);
    saveFailureHeldByBoard.delete(boardId.value);
    const next = redoStack.value.pop() as string;
    undoStack.value.push(JSON.stringify(board.value));
    const reapplied = JSON.parse(next) as BoardState;
    trackCheckedChanges(board.value, reapplied);
    settleContentConflicts(board.value, reapplied);
    board.value = reapplied;
    // 重做后正式内容再次对上：按重做后实际落库的内容重新判断（stale 解除）
    reconcileDraftClearRegistrations(reapplied);
    // 重做恢复关联：重新进入「关联待保存」，等包含它的保存回执（第 12 项）
    reconcileCardImportAssociations(reapplied);
    boardLocalRev += 1;
    dirty.value = true;
    lastOpLabel.value = "重做";
    scheduleSave();
  }

  /** 这一版内存内容是不是比 `before` 时更新（含请求在飞期间的新输入，§11.1） */
  function memoryIsNewer(key: string, before: Map<string, number>): boolean {
    const seq = draftKeySeq.get(key) ?? 0;
    const saved = draftSavedKeySeq.get(key) ?? 0;
    return seq > (before.get(key) ?? 0) || seq > saved;
  }

  /** 这个板面上还有这张卡（已删除的对象不恢复草稿，§11.1） */
  function boardHasCard(cardId: string): boolean {
    return (board.value?.cards ?? []).some((card) => card.id === cardId && !card.deleted);
  }

  /**
   * 恢复本机记录（§11.1）：**枚举本机记录**，不看服务器有没有这份草稿。
   *
   * 这是「第一次编辑、防抖还没到就刷新」能恢复的关键：那时服务器上没有这份草稿，
   * 只按服务器/内存里已有的键去遍历永远发现不了它。
   *
   * 恢复的边界（逐条都按记录自己的信息判断，不用整个草稿集合的更新时间，§11.3）：
   * - 记录属于别的板面 → 不恢复（也不删，那是别的板面的恢复数据）；
   * - 记录属于已删除/不存在的卡片 → 不恢复；
   * - 记录是「待确认的清除」→ 不是草稿：不许复活，登记一条待同步的清除；
   * - 请求期间用户又输入了新文字 → 以新输入为准，绝不用服务器返回值覆盖；
   * - 恢复结果只回到**编辑草稿**（内存里的 drafts），不写进正式卡片内容。
   */
  function restoreLocalCardDrafts(merged: Record<string, string>): void {
    for (const cardId of listLocalCardDraftIds()) {
      const key = cardDraftKey(cardId);
      const local = readCardLocalDraft(cardId);
      if (!local) continue;

      // —— 恢复顺序（§12.2）第一步：先确认**归属** ——
      // 记录自己写了归属、和当前板面对不上就跳过：别的板面的编辑副本**与清除依据**
      // 都不许作用于本板（§12.2：别板面的 cleared 不作用于本板）。
      if (local.boardId && local.boardId !== boardId.value) continue;
      // 已删除或不存在的对象不恢复草稿
      if (!boardHasCard(cardId)) {
        // 这份本机记录已经没有可归属的对象了；留着只会在别的对象上误恢复（§10.4）
        // F2：即便如此也按「登记时那一条」的身份清理，不用裸对象删除
        applyIdentityRemoval(key, cardId, local);
        continue;
      }

      // —— 第二步：看它是否已被**更晚的编辑**取代 ——
      // 内存里已经持有这个键（本次会话写下的内容，无论已同步还是未同步）时，内存内容更晚：
      // 旧的 cleared 依据不许作用于它之后的新输入（本机那次写入失败时，磁盘上留下的
      // 还是旧依据，内存里的新文字才是当前事实）；本机编辑副本也不许盖掉它。这一步
      // 必须在「cleared 生效」**之前**（§12.2）。
      if (Object.prototype.hasOwnProperty.call(drafts.value, key)) continue;

      // —— 第三步：记录仍有效，才轮到 cleared / 恢复生效 ——
      if (local.kind === "cleared") {
        /**
         * 删除是一项**待确认的变化**（§11.2）：刷新后仍然知道这份旧草稿要清掉。
         * 服务器上那份旧记录不许再出现在编辑器里（否则就是「清除后又复活」）。
         */
        pendingRemovals.set(key, { cardId, version: local.version ?? 0 });
        setDraftRemovalState(key, "pending", null);
        if (Object.prototype.hasOwnProperty.call(merged, key)) delete merged[key];
        continue;
      }

      const serverText = Object.prototype.hasOwnProperty.call(merged, key) ? merged[key] : null;
      if (serverText !== null && serverText === local.text && !recordCarriesLocalMeta(local)) {
        // 服务器上已经有同样一份（且这条记录不带只在本机存在的附加字段）：按它的身份清理掉
        applyIdentityRemoval(key, cardId, local);
        continue;
      }
      if (serverText !== null) {
        /**
         * 服务器上另有一份：只有一个本地版本号（正数也一样）不足以证明比服务器新 ——
         * 服务器的草稿不带本机版本号，新旧**无法判定**（§12.1：旧格式与当前格式都按此检查）。
         * 两份都保留：内存草稿先显示本机候选（编辑框是它），冲突记录里留服务器事实，
         * flushDrafts 按服务器事实回写该键 —— 交给用户明确选择，不静默丢弃也不静默覆盖。
         */
        conflictVersions.set(key, typeof local.version === "number" && local.version > 0 ? local.version : 0);
        conflictFingerprints.set(key, localRecordFingerprint(local));
        merged[key] = local.text;
        setDraftConflict(key, { local: local.text, server: serverText });
        continue;
      }

      // 本机独有的记录：服务器没有这份草稿也要恢复（这正是「第一次输入」的形态）
      merged[key] = local.text;
      draftKeySeq.set(key, ++draftSeq);
      setDraftLocalState(key, { ok: true, error: null });
      setDraftState(key, "saving");
      scheduleDraftSave();
    }
  }

  /**
   * F1：取消撤回的恢复状态收敛。
   * `ok=true` 只表示**服务器事实已经落地**（回读成功采纳 / 后续保存被接受），
   * 不是「我们相信撤回成功了」；失败时保留真实原因与可重试状态。
   */
  function settleCancelRecovery(
    ok: boolean,
    reason: string | null,
    forBoardId: string = boardId.value,
    /** 这次结算属于哪一次撤回操作；给了就必须与当前记录一致（迟到回执不结算新操作）。 */
    opSeq?: number,
    /**
     * 这次结算依据的服务器事实版本。成功时只有它已经到达这次撤回的 expectSeq 才算
     * 「服务器事实落地」；更旧的读取 / 保存回执不许提前关闭等待。
     */
    facts?: { seq?: number } | null,
  ): void {
    const state = cancelRecoveryByBoard.value[forBoardId];
    if (!state || !state.active || state.boardId !== forBoardId) return;
    if (typeof opSeq === "number" && state.opSeq !== opSeq) return;
    if (ok) {
      /**
       * #46（第九轮，第 4 项）：成功必须由「这次操作、且版本已经到达撤回基线」的服务器事实
       * 证明。缺版本（undefined / NaN）、0、更旧的版本一律不结算成功 —— 旧实现在 facts 缺失
       * 或 seq=NaN 时直接跳过校验，把「还没被服务器确认」说成已确认（保存回执里
       * `Number(result.seq)` 恰好可能是 NaN）。
       */
      const factsSeq = facts?.seq;
      if (typeof factsSeq !== "number" || !Number.isFinite(factsSeq) || factsSeq <= 0) return;
      if (state.expectSeq > 0 && factsSeq < state.expectSeq) return;
    }
    cancelRecoveryByBoard.value = {
      ...cancelRecoveryByBoard.value,
      [forBoardId]: ok
        ? { ...state, active: false, reason: null }
        : { ...state, active: true, reason: reason ?? "撤回还没被服务器事实确认" },
    };
  }

  /**
   * F3/N5 的唯一版本事实入口：把最新服务器事实**安全合并**进当前候选。
   *
   * - 吸收版本事实（seq / updatedAt / 已知服务器版本）；
   * - 服务器上的独立变化（另一页面的移动、勾选、提交清理）协调进候选；
   * - 本页用户自己的编辑一律保留；同一张卡片正文两边都改 → 登记内容冲突，交用户决定；
   * - **绝不整块替换候选**，也绝不因为「有候选」就拒绝接收服务器事实。
   *
   * 返回合并结果（含冲突清单），调用方据此提示用户或继续保存。
   */
  function adoptServerFacts(
    server: BoardState,
  ): { conflicts: BoardContentConflict[]; removalConflicts: RemovalConflict[] } {
    /*
      Phase 2：服务器事实与候选都先对齐**参与口径**再进入三路合并。
      这里用 applyParticipation（只补 participation / 旧镜像 / 迁移标记），
      **不用 normalizeState** —— 后者会给缺 updatedAt 的卡片补当前时间，
      等于凭空造出一次「无关改动」，让 F07 的删除合并误判成冲突（全量测试抓到过）。
    */
    const serverState = applyParticipation(server);
    const candidate = board.value ? applyParticipation(board.value) : null;
    // 基线同样对齐参与口径：三路比较必须在同一套字段上做，否则会把「迁移补齐的字段」当成改动。
    const base = cleanState ? applyParticipation(cleanState) : null;
    const serverSeq = Number(serverState?.seq ?? server?.seq ?? 0);
    if (Number.isFinite(serverSeq)) knownServerSeq = Math.max(knownServerSeq, serverSeq);
    if (!candidate) {
      cleanState = cloneState(serverState);
      board.value = forceParticipationChoices(serverState);
      // #46：这块内容来自服务端事实（读取 / 保存回执），属于当前板面
      if (String(board.value.boardId ?? "") === boardId.value) {
        boardContentBoardId = boardId.value;
        boardContentIsPlaceholder = false;
      }
      reconcileParticipationChoices(serverState);
      boardLocalRev += 1;
      boardCleanRev = boardLocalRev;
      dirty.value = false;
      saveStatus.value = serverSeq > 0 ? "saved" : "idle";
      return { conflicts: [], removalConflicts: [] };
    }
    const hadCandidate = boardLocalRev > boardCleanRev;
    const outcome = mergeServerInto(candidate, serverState, base);
    reconcileCheckedChoices(serverState);
    reconcileParticipationChoices(serverState);
    /*
      §5.1：用户自己重新选过的参与状态以用户为准 —— 服务器上的迟到事实
      （旧后端的勾选清理 / 旧回执）不许把它改回去，直到服务器事实与它一致。
    */
    outcome.state = forceParticipationChoices(outcome.state);
    /**
     * N5：用户在基线之后自己动过的勾选，以**用户当前这一版**为准 ——
     * 服务器上的迟到事实（例如提交清理、旧回执）不许把用户重新做的选择取消掉。
     */
    if (localCheckedChoices.size > 0) {
      const localById = new Map(candidate.cards.map((card) => [card.id, card]));
      let forced = false;
      const cards = outcome.state.cards.map((card) => {
        if (!localCheckedChoices.has(card.id)) return card;
        const choice = localCheckedChoices.get(card.id) as boolean;
        const localCard = localById.get(card.id);
        if (!localCard || localCard.checked === card.checked) return card;
        forced = true;
        return { ...card, checked: choice };
      });
      if (forced) outcome.state = { ...outcome.state, cards };
    }
    cleanState = cloneState(serverState);
    board.value = outcome.state;
    boardLocalRev += 1;
    if (hadCandidate) {
      // 候选仍在（用户自己的改动没被丢掉），但它现在基于服务器的最新版本
      dirty.value = true;
      if (pendingImpact.value) {
        // 还在等用户决定影响确认：不要自作主张再排一次保存，等用户确认
        saveStatus.value = "idle";
      } else if (saveHaltedByLimitByBoard.has(boardId.value)) {
        /**
         * 自动恢复已达上限：单纯重读不重启保存，必须由用户明确重试。
         * 失败原因可能已经从会话取回；没有时给一句可读的原因（不让界面只显示一个空错误）。
         */
        saveStatus.value = "error";
        if (!saveError.value) {
          saveError.value =
            "服务端上这个板面的版本一直在变化，这次保存没有完成（已自动重来 3 次）。" +
            "请确认是否有其他窗口或页面正在同时编辑，然后点重试";
        }
      } else if (saveFailureHeldByBoard.has(boardId.value)) {
        /**
         * #46（第八轮，第 1 项）：失败版本保留 —— 切走再回来不自动重发、不把失败说成保存中；
         * 失败原因与重试入口原样留着，等用户重试或产生新的正式改动。
         */
        saveStatus.value = "error";
      } else if (recoveryPlanFor(boardId.value)) {
        // 这块板面自己的冲突恢复还没做完：由恢复流程继续，不能插进去重复发请求
        saveStatus.value = "idle";
      } else {
        saveStatus.value = "saving";
        scheduleSave();
      }
    } else {
      boardCleanRev = boardLocalRev;
      dirty.value = false;
    }
    if (outcome.conflicts.length) {
      const next = { ...boardContentConflicts.value };
      for (const item of outcome.conflicts) {
        next[item.cardId] = { local: item.local, server: item.server };
      }
      boardContentConflicts.value = next;
    }
    /**
     * F07：本地删除与服务器对同一对象的修改相撞 —— 把服务器那一份作为**依据**留下，
     * 在用户明确选择之前保存会被挡住（见 saveNow 的门），既不静默复活也不丢对方修改。
     */
    if (outcome.removalConflicts.length) {
      const next = { ...boardRemovalConflicts.value };
      for (const item of outcome.removalConflicts) {
        next[item.id] = { kind: item.kind, id: item.id, server: item.server };
      }
      boardRemovalConflicts.value = next;
    }
    // 合并服务器事实后候选的基线变了：恢复记录按最新基线重新记一版（保存成功才按版本清）
    if (dirty.value && board.value) persistPendingBoardCandidate();
    return outcome;
  }

  /** 还没被用户决定的内容冲突（F3）：有它就不许保存，避免静默覆盖服务器正文。 */
  function unresolvedContentConflicts(): { cardId: string; local: string; server: string }[] {
    return Object.entries(boardContentConflicts.value).map(([cardId, value]) => ({ cardId, ...value }));
  }

  /* ------------------------------------------------------------------
   * #46：板面「已加载」的真实身份
   *
   * 缺陷：`selectBoard()` 先改 boardId 再异步 load()。切回 A 但 A 还没读到时，
   * boardId 已经是 A、内存里的 board 仍是 B —— 只比 boardId 的回执校验会放行，
   * 把含 B 卡片的对象交给 commit()。
   *
   * 正确口径：回执只写进**真正读到过的原板面内容**。原板面还在读时，回执等它落定
   * （已上传的附件与本次操作身份都保留，不需要重新选文件 / 重新上传）。
   * ------------------------------------------------------------------ */
  function beginBoardRead(targetBoardId: string): void {
    boardReadsInFlight.set(targetBoardId, (boardReadsInFlight.get(targetBoardId) ?? 0) + 1);
  }
  function endBoardRead(targetBoardId: string): void {
    const left = (boardReadsInFlight.get(targetBoardId) ?? 0) - 1;
    if (left > 0) {
      boardReadsInFlight.set(targetBoardId, left);
      return;
    }
    boardReadsInFlight.delete(targetBoardId);
    wakeBoardReadyWaiters(targetBoardId);
    /**
     * QIO 0.38 并发读取：这块板面的读取全部落定。
     *
     * 自动刷新可能正等着「别的读取」补上它没覆盖的更新（版本通知 / TURN_END）：这时才重新
     * 结算一次。只处理**已经有待处理刷新**的板面，绝不在这里新建状态、也绝不凭空发请求。
     * 结算失败不许把一次已经落地的读取变成调用方的失败，因此整体隔离异常。
     */
    try {
      const refreshState = boardRefreshStates.get(targetBoardId);
      if (refreshState?.waitingForReads) reconcilePendingBoardRefresh(targetBoardId);
    } catch {
      // 补读调度失败留给下一次有效事件 / 正常加载恢复，读取本身照常返回
    }
  }
  /** 板面身份变化 / 读取落定：唤醒等这块板面的回执，让它们按最新事实重新判定。 */
  function wakeBoardReadyWaiters(targetBoardId: string): void {
    const waiters = boardReadyWaiters.get(targetBoardId);
    if (!waiters || !waiters.size) return;
    boardReadyWaiters.delete(targetBoardId);
    for (const wake of [...waiters]) {
      try {
        wake();
      } catch {
        // 等待方的异常不许打断板面读取本身
      }
    }
  }
  function boardReadInFlight(targetBoardId: string): boolean {
    return (boardReadsInFlight.get(targetBoardId) ?? 0) > 0;
  }
  /**
   * 内存里的板面内容是否**确实是**这块板面的内容。
   *
   * 三个条件同时成立才算：
   * 1. 当前板面身份就是它（boardId）；
   * 2. 内存里的内容是在这块板面下建立的（boardContentBoardId，不是「boardId 恰好等于它」）；
   * 3. 这块内容不是读取失败时补的空占位。
   *
   * 第 2 条正是缺陷的根治点：切回 A 但 A 还没读到时，boardId 已是 A、内容仍是 B，
   * 内容身份对不上 → 回执不许写板面。
   */
  function boardContentIsLoaded(targetBoardId: string): boolean {
    if (!targetBoardId) return false;
    if (boardId.value !== targetBoardId) return false;
    if (boardContentIsPlaceholder) return false;
    return boardContentBoardId === targetBoardId;
  }
  /**
   * 等原板面可用：读取落定 / 板面身份变化 / 超时都会重新判定一次。
   *
   * 返回 true = 现在可以按真实板面内容判定；false = 仍然不可用（调用方如实结束这次回执）。
   */
  function waitForBoardReady(targetBoardId: string, timeoutMs = 15000): Promise<boolean> {
    if (boardContentIsLoaded(targetBoardId)) return Promise.resolve(true);
    if (boardId.value !== targetBoardId) return Promise.resolve(false);
    /**
     * 没有正在进行的读取：内存里的内容就是当前事实（读取失败留下的空占位 / 别的板面内容）。
     * 不再等 —— 等下去只会让回执悬着，界面也拿不到真实结论。
     */
    if (!boardReadInFlight(targetBoardId)) return Promise.resolve(false);
    return new Promise<boolean>((resolve) => {
      let settled = false;
      const finish = (ready: boolean) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        const waiters = boardReadyWaiters.get(targetBoardId);
        if (waiters) {
          waiters.delete(onWake);
          if (!waiters.size) boardReadyWaiters.delete(targetBoardId);
        }
        resolve(ready);
      };
      const onWake = () => finish(boardContentIsLoaded(targetBoardId));
      const timer = setTimeout(() => finish(boardContentIsLoaded(targetBoardId)), timeoutMs);
      const waiters = boardReadyWaiters.get(targetBoardId) ?? new Set<() => void>();
      waiters.add(onWake);
      boardReadyWaiters.set(targetBoardId, waiters);
    });
  }

  /* ------------------------------------------------------------------
   * #46（第二轮）：板面切换时把「待保存内容」整体存起来 / 取回来
   *
   * 为什么必须按板面隔离：待保存候选不只是一份 board.value —— 它还包括
   * 版本记账（boardLocalRev / boardCleanRev / knownServerSeq）、与服务器一致的基线
   * （cleanState）、冲突、影响确认、勾选/参与选择、撤销栈与保存状态。
   * 只切 boardId 而把这些留在全局，切回 A 时 A 的读取就会把 B 的候选合并进 A 的结果。
   * ------------------------------------------------------------------ */

  /** 把当前板面的待保存会话存进 map（切换板面前调用）。 */
  function stashCurrentBoardSession(): void {
    const owner = boardId.value;
    if (!owner) return;
    // R29：板面—话题绑定随候选一起按板面记住（切回来仍按它自己那个话题保存 / 提交）
    if (topicId.value) boardTopicById.set(owner, topicId.value);
    // 这块板面自己的防抖保存：切走后不许再按新板面的身份发出
    if (saveTimer) {
      clearTimeout(saveTimer);
      saveTimer = null;
    }
    if (!board.value) {
      boardSaveSessions.delete(owner);
      return;
    }
    boardSaveSessions.set(owner, {
      boardId: owner,
      board: cloneState(board.value),
      cleanState: cleanState ? cloneState(cleanState) : null,
      boardLocalRev,
      boardCleanRev,
      knownServerSeq,
      boardReadAppliedSeq,
      dirty: dirty.value,
      saveStatus: saveStatus.value,
      saveError: saveError.value,
      impactCheckError: impactCheckError.value,
      lastSavedAt: lastSavedAt.value,
      lastOpLabel: lastOpLabel.value,
      undoStack: [...undoStack.value],
      redoStack: [...redoStack.value],
      boardContentConflicts: { ...boardContentConflicts.value },
      boardRemovalConflicts: { ...boardRemovalConflicts.value },
      pendingImpact: pendingImpact.value ? { ...pendingImpact.value } : null,
      impactConfirmed,
      pendingConfirm: pendingConfirm ? { ...pendingConfirm } : null,
      confirmedCheck: confirmedCheck ? { ...confirmedCheck } : null,
      localCheckedChoices: new Map(localCheckedChoices),
      localParticipationChoices: new Map(localParticipationChoices),
      saveTimer: null,
      // #46（第三轮）：在飞请求按板面记在 saveInFlightByBoard 里 —— 切走时**不清**，
      // 切回来要接回原请求（同一份候选只发一次）。
      pendingSubmissionChanges: pendingSubmissionChanges.value,
      submissionBaseline: submissionBaseline.value,
      lastSavePaused: [...lastSavePaused.value],
      failureHoldsForCurrentCandidate: saveFailureHeldByBoard.has(owner),
    });
  }

  /** 把目标板面的待保存会话取回来（切换板面后调用）；没有会话 = 这块板面还没有候选。 */
  function restoreBoardSession(targetBoardId: string): void {
    // R29：取回这块板面自己的话题绑定（没有记录 = 还不知道，保存时不带 topicId，不猜归属）
    topicId.value = boardTopicById.get(targetBoardId) ?? "";
    const session = boardSaveSessions.get(targetBoardId);
    if (!session) {
      // 新板面：清掉上一块板面的候选与记账，等它的读取落地
      board.value = null;
      cleanState = null;
      boardLocalRev = 0;
      boardCleanRev = 0;
      knownServerSeq = 0;
      boardReadAppliedSeq = 0;
      dirty.value = false;
      saveStatus.value = "idle";
      saveError.value = null;
      impactCheckError.value = null;
      lastSavedAt.value = null;
      lastOpLabel.value = "";
      undoStack.value = [];
      redoStack.value = [];
      boardContentConflicts.value = {};
      boardRemovalConflicts.value = {};
      pendingImpact.value = null;
      impactConfirmed = false;
      pendingConfirm = null;
      confirmedCheck = null;
      localCheckedChoices.clear();
      localParticipationChoices.clear();
      saveTimer = null;
      pendingSubmissionChanges.value = null;
      submissionBaseline.value = null;
      lastSavePaused.value = [];
      return;
    }
    board.value = cloneState(session.board);
    cleanState = session.cleanState ? cloneState(session.cleanState) : null;
    boardLocalRev = session.boardLocalRev;
    boardCleanRev = session.boardCleanRev;
    knownServerSeq = session.knownServerSeq;
    boardReadAppliedSeq = session.boardReadAppliedSeq;
    dirty.value = session.dirty;
    saveStatus.value = session.saveStatus;
    saveError.value = session.saveError;
    impactCheckError.value = session.impactCheckError;
    lastSavedAt.value = session.lastSavedAt;
    lastOpLabel.value = session.lastOpLabel;
    undoStack.value = [...session.undoStack];
    redoStack.value = [...session.redoStack];
    boardContentConflicts.value = { ...session.boardContentConflicts };
    boardRemovalConflicts.value = { ...session.boardRemovalConflicts };
    pendingImpact.value = session.pendingImpact ? { ...session.pendingImpact } : null;
    impactConfirmed = session.impactConfirmed;
    pendingConfirm = session.pendingConfirm ? { ...session.pendingConfirm } : null;
    confirmedCheck = session.confirmedCheck ? { ...session.confirmedCheck } : null;
    localCheckedChoices.clear();
    for (const [key, value] of session.localCheckedChoices) localCheckedChoices.set(key, value);
    localParticipationChoices.clear();
    for (const [key, value] of session.localParticipationChoices) {
      localParticipationChoices.set(key, value);
    }
    // 待提交改动与提交基准必须成对：只取回同一板面的那一份（否则重复提交判断会串板）
    pendingSubmissionChanges.value = session.pendingSubmissionChanges;
    submissionBaseline.value = session.submissionBaseline;
    lastSavePaused.value = [...(session.lastSavePaused ?? [])];
    saveTimer = null;
    /**
     * #46（第三轮）：切回时**接回原请求**。
     *
     * 缺陷：这里把在飞记录清成 null，于是「B 保存 → A → B」会对同一份候选再发一次 PUT。
     * 正确口径：在飞请求按板面记在 saveInFlightByBoard 里，切回来沿用它的保存状态；
     * 候选版本相同就继续等（saveNow 会 await 原请求），候选已更新则保留新改动、
     * 等原请求结算后再安排保存。
     */
    /**
     * #46（第八轮，第 1 项）：这块板面自己的保存刚失败过（会话里仍是 error）→ 保留失败态，
     * 回原板不自动重发；用户点重试或产生新改动再开始。
     */
    if (session.saveStatus === "error" && session.failureHoldsForCurrentCandidate) {
      saveFailureHeldByBoard.add(targetBoardId);
    } else {
      saveFailureHeldByBoard.delete(targetBoardId);
    }
    const inFlight = saveInFlightFor(targetBoardId);
    if (inFlight) {
      // 原请求还在飞：沿用这块板面自己的保存状态，等它自己结算（不重排、不重发）
      return;
    }
    /**
     * #46（第四轮）：有冲突恢复计划的板面不在这里重排 —— 回到原板后先由 load() 落定最新事实，
     * 再继续它的恢复（重读 / 重新预判 / 等待确认），避免对同一份候选重复发请求。
     */
    if (
      session.dirty &&
      !session.pendingImpact &&
      !recoveryPlanFor(targetBoardId) &&
      !saveHaltedByLimitByBoard.has(targetBoardId) &&
      !saveFailureHeldByBoard.has(targetBoardId)
    ) {
      scheduleSave();
    }
  }

  /** 板面已经切走时，把保存结果写回**它自己的**会话（绝不写进当前板面）。 */
  function writeSaveResultToStashedSession(
    ownerBoardId: string,
    patch: Partial<BoardSaveSession>,
  ): void {
    const session = boardSaveSessions.get(ownerBoardId);
    if (!session) return;
    Object.assign(session, patch);
  }

  async function refreshBoardFromServer(targetBoardId: string = boardId.value) {
    /**
     * #46（第四轮）：读取的归属由**调用方显式给出**（冲突恢复读的是原板面，不是此刻显示的那块）。
     * 已经不在那块板面时不再发请求，也不往当前板面写任何东西。
     */
    if (boardId.value !== targetBoardId) return false;
    const requestedBoardId = targetBoardId;
    // 请求发出前的内存版本：迟到返回时用它判断「用户是不是已经又输入了」（§11.1）
    const before = new Map(draftKeySeq);
    // 各键「已保存版本」的读取基线（M1/01）：GET 在飞期间一次 PUT 先成功到达，
    // saved 越过读取基线——这次 GET 返回的正文对那个已确认保存的新版本是迟到的，
    // 不予应用（新输入由 memoryIsNewer 覆盖；两者合起来才完整）。
    const readSaved = new Map(draftSavedKeySeq);
    /**
     * R2（本轮修复）：正式板面的读取同样要按**请求发出时刻的基线**落地，不能只看 dirty。
     * - `requestedBoardId`：这次读取属于哪个板面（迟到的别板面回执不许落到当前板面）；
     * - `readLocalRev` / `readCleanRev`：读取开始时「本地候选版本」与「与服务器一致的版本」。
     *   期间任何一次保存被确认（boardCleanRev 前进）都说明这次 GET 读到的正文已经迟到 ——
     *   用户刚保存成功的新版本不许被旧读取回退；
     * - `readSeq`：读取代次，两次 GET 乱序时只有更新的那次算数。
     */
    const readLocalRev = boardLocalRev;
    const readCleanRev = boardCleanRev;
    const readSeq = ++boardReadSeq;
    /**
     * #46（第八轮，第 4 项反向顺序）：读取代次只增不减。响应回来时如果已经有**更新的一次读取**
     * 发出（readSeq < boardReadSeq），这次响应的正文与版本都已是旧事实 —— 直接丢弃，
     * 绝不先按它把界面回退成旧稿、再等新读取纠正。
     */
    const readSuperseded = () => readSeq < boardReadSeq;
    /**
     * #46（第八轮，第 8 项）：这次读取发起时**已存在的**撤回操作代次。
     * 读取落地只允许结算这一次操作 —— 读取期间同板又开始了新的撤回时，
     * 旧操作的成功 / 失败都不能把更新的撤回判成已完成。
     */
    const cancelOpAtReadStart = cancelRecoveryByBoard.value[requestedBoardId]?.opSeq;
    /**
     * 板面身份一变，上一个板面的提交 / 理解事实就不属于这里（任务书 §5.7）：
     * 不整块归零的话，切过来还会看到上一个板面的「已提交 / 待审批」，
     * 而迟到的理解回执也可能落到新板面上。
     */
    if (requestedBoardId !== statusBoardId) resetSubmissionStatusForBoard(requestedBoardId);
    // #46：这次读取在飞期间，原板面的上传回执要等它落定再决定写不写板面
    beginBoardRead(requestedBoardId);
    let payload: BoardStateResponse;
    try {
      payload = await api.fetchBoardState(requestedBoardId);
    } catch (err) {
      endBoardRead(requestedBoardId);
      throw err;
    }
    // 板面已经切走：这次回执不属于当前板面，按板面身份保护丢弃（不能串用别板面的版本）
    if (boardId.value !== requestedBoardId) {
      endBoardRead(requestedBoardId);
      return false;
    }
    /**
     * #46（第八轮，第 7 项）：回执必须属于**被读取的那块板面**。
     * 服务端（或替身）返回另一块板面的内容时绝不据此切换当前板面 —— 静默切板正是
     * 「较早的响应把页面抢回去」的另一种形态。丢弃这次读取，让调用方按失败如实处理。
     */
    const payloadBoardId = String(payload.board?.id ?? "");
    /**
     * #46（第八轮，第 7 项）：拒绝「请求 A 却拿回另一块**本页见过的**板面 B」的响应。
     * 只对已经加载过的另一块板面生效：默认板面 / 首次加载允许服务端返回规范化 id
     * （既有行为以服务端给出的板面身份为准），不误伤首屏。
     */
    const payloadIsKnownOtherBoard =
      Boolean(payloadBoardId) &&
      payloadBoardId !== requestedBoardId &&
      requestedBoardId !== DEFAULT_BOARD_ID &&
      (boardContentBoardId === payloadBoardId ||
        boardId.value === payloadBoardId ||
        boardSaveSessions.has(payloadBoardId) ||
        draftBooks.has(payloadBoardId) ||
        submissionSessions.has(payloadBoardId));
    if (payloadIsKnownOtherBoard) {
      endBoardRead(requestedBoardId);
      throw new Error("服务器返回了另一块板面（" + payloadBoardId + "），这次读取没有落地");
    }
    if (readSuperseded()) {
      // 已经有更新的读取在飞 / 已应用：这次旧响应不落地（既不回退板面也不回退草稿）
      endBoardRead(requestedBoardId);
      return false;
    }
    boardId.value = payload.board.id;
    // 服务端可能给出规范化的板面 id：以它为准，下一次读取（同一个板面）才不会误判成切换
    statusBoardId = payload.board.id;
    submissions.value = payload.submissions ?? [];
    /*
     * #80：接收服务端「上次成功提交基准」与「未提交改动」事实（均只用于判断重复提交，
     * 不影响板面内容）。旧读取（比已知服务器版本旧）不覆盖它们，避免用过期基准误判重复。
     */
    const incomingServerSeq = Number(payload.state?.seq ?? payload.seq ?? 0);
    if (incomingServerSeq >= knownServerSeq) {
      submissionBaseline.value = payload.baseline ?? null;
      pendingSubmissionChanges.value = payload.pending ?? null;
    }
    acceptedBaseline.value = readAcceptedBaseline(requestedBoardId);
    /*
     * 板面候选的落地决定（M1/06）必须排在草稿合并**之前**：
     * `restoreLocalCardDrafts` 要按「这个板面上还有没有这张卡」判断本机记录的归属，
     * 所以它必须看到本次读取之后的板面；把整块落地放到合并后面会让首屏加载
     * 把有效本机记录当成无主记录清掉（回归过）。
     *
     * - 没有未保存候选：服务器状态就是当前事实，整块落地（撤销栈、dirty、状态一起收敛）；
     * - 有未保存候选（审批收尾保存失败后回读、旧回执在飞期间的新编辑）：
     *   整块板面**不覆盖**候选，候选保持未保存，服务器新结果等下一次保存成功后再采纳。
     */
    /**
     * F3：这次读取是不是比我们已知的服务器版本**更新**？只有更新的读取才允许改动板面事实。
     * - 有未保存候选 / 读取期间板面被推进：不能整块覆盖，但**必须接收服务器事实** ——
     *   合并进候选并吸收新 seq（基线正是在这里连事实都不接收，候选永远带旧 seq，保存一直被拒）。
     * - 已有更新的读取落地（readSeq 更小）或这次读到的比已知版本旧：只合并草稿，不动板面事实。
     */
    const payloadSeq = Number(payload.state?.seq ?? payload.seq ?? 0);
    const payloadIsNewer = payloadSeq >= knownServerSeq;
    if (payloadIsNewer) knownServerSeq = payloadSeq;
    /**
     * 第三轮返修 1：刷新 / 重开后先按本机记录恢复「还没写进服务器的板面候选」。
     * 必须在 hasCandidate 判定与草稿恢复**之前**：新卡此时只在候选里，
     * 草稿恢复要靠这张卡存在才不会被当成无主记录清掉。
     */
    let restoredPendingBoard = false;
    if (payloadIsNewer) {
      restoredPendingBoard = restorePendingBoardCandidate(
        applyParticipation(payload.state),
        requestedBoardId,
        payloadSeq,
      );
      if (restoredPendingBoard) {
        boardContentBoardId = requestedBoardId;
        boardContentIsPlaceholder = false;
      }
    }
    const hasCandidate = boardLocalRev > boardCleanRev;
    const boardMovedDuringRead =
      boardLocalRev !== readLocalRev || boardCleanRev !== readCleanRev;
    const readIsStale = readSeq < boardReadAppliedSeq;
    if (hasCandidate || boardMovedDuringRead || readIsStale) {
      if (payloadIsNewer && !readIsStale) {
        // 接收服务器事实：吸收新版本，服务器上的独立变化被协调进候选，用户自己的编辑保留
        adoptServerFacts(payload.state);
        boardReadAppliedSeq = Math.max(boardReadAppliedSeq, readSeq);
        // #46：候选已经按这块板面的服务器事实合并过 —— 内容属于当前板面
        boardContentBoardId = requestedBoardId;
        boardContentIsPlaceholder = false;
        // 恢复出来的板面候选此时才拿到本次服务器事实；草稿合并也必须补上，
        // 否则新会话会把「只在内存里恢复的板面候选」当成已有草稿来源，漏掉本机草稿。
        if (restoredPendingBoard) mergeDraftsFromPayload(payload, before, readSaved, requestedBoardId);
        // #46（第九轮，第 4 项）：这是真正采纳了服务器事实的读取之一 —— 记录采纳事实
        recordBoardReadAdoption(requestedBoardId, readSeq, payloadSeq);
        /**
         * 只有真正采纳了这次服务器事实（且读到时服务器已到这次撤回的版本）才结算；
         * 结算绑定读取发起时的撤回代次，旧操作的读取不许关掉更新的撤回（第 8 项）。
         */
        settleCancelRecovery(true, null, requestedBoardId, cancelOpAtReadStart, { seq: payloadSeq });
      } else {
        // 迟到的读取：只合并草稿，不用它回退任何板面事实
        mergeDraftsFromPayload(payload, before, readSaved, requestedBoardId);
      }
      if (pendingRemovals.size > 0) scheduleDraftSave();
      // 恢复出来的候选按服务器最新基线重新记一版：保存成功后能按这一版清掉记录
      if (dirty.value && board.value) persistPendingBoardCandidate();
      // #46：这次读取落定（内容已按服务器事实合并进候选），等它的回执可以继续判定
      endBoardRead(requestedBoardId);
      return true;
    }
    /**
     * F08：即使当前没有未保存候选，也**不能**用一个比已确认事实更旧的读取回退板面版本
     * 与清洁基线（那会直接把保存已确认的新版本退回去，还会让后续合并把旧正文当成
     * 「服务器改动」而造出假冲突）。旧读取只允许合并草稿，不动任何板面事实。
     */
    if (!payloadIsNewer) {
      mergeDraftsFromPayload(payload, before, readSaved, requestedBoardId);
      if (pendingRemovals.size > 0) scheduleDraftSave();
      // 更旧的读取不验证任何撤回：只合并草稿，不改「撤回是否被服务器确认」的结论
      endBoardRead(requestedBoardId);
      return true;
    }
    /*
      服务器事实入口统一归一化（2026-10-14 第七个问题）：画布范围是**状态不变量** ——
      已存成负坐标的卡片（实测 y = −63.84）顶部永远看不见，加载时就夹回画布内。
    */
    /*
      Phase 2 §5.1：整块采用服务器事实之前先对齐参与口径（补 participation / 同步旧镜像 /
      补迁移标记），再把用户还没被服务器确认的参与选择贴回去 —— 旧后端的勾选清理
      不能把参与状态一起清掉。
    */
    const serverState = applyParticipation(payload.state);
    reconcileParticipationChoices(serverState);
    /*
      整块采用**刷新读到的服务器事实**：不贴回本地参与选择 —— 这是一次权威读取，
      服务端明确给出的 participation / checked 就是当前事实（既有「以服务端事实为准」不变量）。
      本地参与选择只在「有未保存候选、合并服务器事实」时生效（adoptServerFacts）。
    */
    board.value = applyParticipation(clampBoardBounds(serverState));
    // #46：读到的是这块板面的真实内容（不是读取失败补的空占位）
    boardContentBoardId = requestedBoardId;
    boardContentIsPlaceholder = false;
    cleanState = cloneState(board.value);
    reconcileCheckedChoices(board.value);
    // 整块采用服务器事实：与它不一致的本地勾选选择记录一并作废（不能留到下次合并又冒出来）
    dropCheckedChoicesNotIn(board.value);
    boardCleanRev = boardLocalRev;
    boardReadAppliedSeq = Math.max(boardReadAppliedSeq, readSeq);
    // #46（第九轮，第 4 项）：整块采用服务器事实（第二个真正采纳的分支）—— 记录采纳事实
    recordBoardReadAdoption(requestedBoardId, readSeq, payloadSeq);
    undoStack.value = [];
    redoStack.value = [];
    dirty.value = false;
    // 重新打开时板面上已经有保存过的东西：状态要说「已保存」，不能说「尚未保存过」。
    if (payload.seq > 0) {
      saveStatus.value = "saved";
      lastSavedAt.value = payload.state?.updatedAt ?? null;
    } else {
      saveStatus.value = "idle";
    }
    mergeDraftsFromPayload(payload, before, readSaved, requestedBoardId);
    // 刷新后发现的「待同步清除」要真的发出去：清空最后一份也要发（§11.2）
    if (pendingRemovals.size > 0) scheduleDraftSave();
    settleCancelRecovery(true, null, requestedBoardId, cancelOpAtReadStart, { seq: payloadSeq });
    // #46：读取落定，等这块板面的上传回执可以继续判定
    endBoardRead(requestedBoardId);
    return true;
  }

  /**
   * 草稿合并（M1/01）：服务器正文、本机未保存的新输入、以及「GET 在飞期间保存成功的新版本」
   * 三者按版本关系落地，任何一条都不被迟到的读取回退。
   */
  function mergeDraftsFromPayload(
    payload: BoardStateResponse,
    before: Map<string, number>,
    readSaved: Map<string, number>,
    targetBoardId: string = boardId.value,
  ): void {
    // 服务端是已保存内容的事实来源，但**本地还没保存成功的编辑内容**优先：
    // 失败/在飞的草稿不能被服务端旧值覆盖（§9.5「失败时保留编辑内容」），
    // 请求期间用户新输入的文字同样优先（§11.1），
    // GET 在飞期间已保存成功的新版本同样不被迟到的旧正文回退（M1/01）。
    const serverDrafts = payload.drafts?.drafts ?? {};
    /**
     * C1：服务端存簿版本（rev / 逐键版本）只增不减的事实入口。
     * 迟到的读取不许把已经确认的更高版本退回去，否则客户端会拿旧版本去覆盖别人的新内容。
     */
    /**
     * #46（第七轮）：读取回执里的 rev / 逐键版本只推进**这次读取所属板面**的版本事实。
     * 切到 B 读到 rev 2 不许把 A 的 rev 1 顶成 2 —— 否则回 A 保存时会误带 baseRev: 2，
     * 把另一窗口写进 A 的新内容静默覆盖。
     */
    const payloadRev = Number(payload.drafts?.rev);
    const payloadKeyVersions = (payload.drafts?.keyVersions ?? {}) as Record<string, number>;
    /**
     * #46（第八轮，第 4 项）：**读取回执的草稿版本必须与正文成对应用**。
     *
     * 反例：扣住 B 草稿第 1 版的响应 → 切 A → 另一窗口把 B 更新到第 2 版 → 切回 B 读到第 2 版
     * → 放回旧响应。旧实现只按「用户有没有新输入」判断，正文被第 1 版覆盖回去，
     * 版本表却仍是第 2 版 —— 界面显示旧稿、继续保存却拿着新版本。
     *
     * 正确口径：这次读取的存簿版本比这块板面已知版本旧时，服务器草稿**整体不可采信**，
     * 只保留本页（属于这块板面的）当前正文；逐键版本同理，旧版本的键不许覆盖已知更新的键。
     * 板面版本（seq）与草稿版本分别判断，互不代替。
     */
    const targetBook = draftBookFor(targetBoardId);
    const payloadRevValue = Number.isFinite(payloadRev) ? payloadRev : null;
    const serverDraftsAreStale =
      payloadRevValue !== null && targetBook.serverRev !== null && payloadRevValue < targetBook.serverRev;
    absorbDraftReceiptVersions(
      targetBoardId,
      Number.isFinite(payloadRev) ? payloadRev : null,
      payload.drafts?.keyVersions as Record<string, number> | undefined,
    );
    const mergedDrafts: Record<string, string> = serverDraftsAreStale ? { ...drafts.value } : { ...serverDrafts };
    for (const key of Object.keys(drafts.value)) {
      const savedNow = draftSavedKeySeq.get(key) ?? 0;
      const keepLocal =
        memoryIsNewer(key, before) ||
        savedNow > (readSaved.get(key) ?? 0) ||
        !Object.prototype.hasOwnProperty.call(serverDrafts, key);
      if (keepLocal) mergedDrafts[key] = drafts.value[key] ?? "";
    }
    /**
     * 逐键版本守卫：这次读取里某个键的版本比这块板面已知的版本旧 → 那个键的正文迟到，
     * 不许覆盖当前（更新的）正文；版本信息由 absorbDraftReceiptVersions 只增不减地维护。
     */
    if (!serverDraftsAreStale) {
      for (const [key, rawVersion] of Object.entries(payloadKeyVersions)) {
        const payloadVersion = Number(rawVersion);
        if (!Number.isFinite(payloadVersion)) continue;
        const knownVersion = targetBook.keyVersions.get(key) ?? 0;
        if (knownVersion > payloadVersion && drafts.value[key] !== undefined) {
          mergedDrafts[key] = drafts.value[key] ?? "";
        }
      }
    }
    // #46：这次读取属于哪块板面，这里合并出来的草稿键就归哪块板面（发起编辑时的归属以更早的记忆为准）
    for (const key of Object.keys(mergedDrafts)) {
      if (!draftBoardByKey.has(key)) rememberDraftBoard(key, targetBoardId);
    }
    restoreLocalCardDrafts(mergedDrafts);
    drafts.value = mergedDrafts;
    // 未保存/失败的键保留自己的状态；GET 在飞期间保存成功（越过读取基线）的键
    // 仍然是「已保存」——迟到的读取不许把它说成没有状态（M1/01）。
    const keptStates: Record<string, { status: DraftSaveState; error: string | null }> = {};
    for (const key of Object.keys(mergedDrafts)) {
      const keySeq = draftKeySeq.get(key) ?? 0;
      const savedNow = draftSavedKeySeq.get(key) ?? 0;
      const state = draftStateFor(key);
      if (keySeq > savedNow || state.status === "error") {
        keptStates[key] = state;
      } else if (savedNow > (readSaved.get(key) ?? 0)) {
        keptStates[key] = { status: "saved", error: null };
      }
    }
    draftStates.value = keptStates;
  }

  /** #46：读取按「板面 + 本次请求代次」落地；迟到的响应既不覆盖当前板面，也不写当前板面的错误。 */
  let visibleRangeReadSeq = 0;
  let intentsReadSeq = 0;
  let executionsReadSeq = 0;
  let boardLoadSeq = 0;
  /**
   * #46（第八轮，第 7 项）：**切板选择的代次**。
   *
   * 反例：从任务结果入口先打开 B（板面清单请求挂起），随后打开 A 并完成加载，
   * 再放行 B 的旧请求 —— 旧实现把当前板面改回 B。选择一旦被更新的一次取代，
   * 它后面的清单 / 整板读取 / 路由跳转 / 失败提示 / 加载结束都只属于旧操作，不许落地。
   */
  let boardSelectSeq = 0;

  /**
   * 读取本板面的可见范围。
   *
   * #46（第九轮，第 3 项）：返回**这次读取是否真的被采纳** —— 提交后的刷新要按它的
   * 返回值判断「本次读取有没有完成」，不能只看有没有抛错（失败 / 被更新读取取代 /
   * 已经切走都不会抛错，但都不算完成）。
   */
  async function refreshVisibleRange(targetBoardId: string = boardId.value): Promise<boolean> {
    const seq = ++visibleRangeReadSeq;
    try {
      const payload = await api.fetchVisibleRange(targetBoardId);
      if (boardId.value !== targetBoardId || seq !== visibleRangeReadSeq) return false;
      visibleRange.value = payload.visibleRange;
      return true;
    } catch (err) {
      if (boardId.value !== targetBoardId || seq !== visibleRangeReadSeq) return false;
      visibleRange.value = null;
      saveError.value = (err as Error).message;
      return false;
    }
  }

  /**
   * 记录「这一次创建动作产生的意图」，供批次判定使用（契约 §8.5 的来源①）。
   *
   * 放在 store 而不是组件里：意图只有两个来源 —— 演示入口与提交后的 QIO 回复，
   * 两条路径都经过这里，记录一次就够，不需要任何组件知道这件事。
   */
  function recordNewIntents(
    before: Set<string>,
    batchKey: string,
    submissionId?: string | null,
  ) {
    const ownerSubmissionId = typeof submissionId === "string" ? submissionId.trim() : "";
    /** 基线非空 = 可信增量（发起提交时冻结的任务清单），空基线不拿来猜归属。 */
    const hasTrustedBaseline = before.size > 0;
    const fresh = intents.value
      .filter((item) => {
        // 没有服务端归属（走原增量口径）：演示入口、理解同步等既有调用方不变
        if (!ownerSubmissionId) return !before.has(item.id);
        const itemSubmissionId =
          typeof item.submissionId === "string" ? item.submissionId.trim() : "";
        // #46（第十轮）：服务端明确归属优先 —— 只有本次提交产生的任务进本次批次
        if (itemSubmissionId) return itemSubmissionId === ownerSubmissionId;
        // 没有归属字段的意图：只在可信增量基线时按原增量逻辑保留
        return hasTrustedBaseline && !before.has(item.id);
      })
      .map((item) => item.id);
    if (fresh.length) recordIntentBatch(batchKey, fresh);
  }

  const intentIdSet = () => new Set(intents.value.map((item) => item.id));

  /**
   * F11：读取任务清单。
   *
   * - 成功：整体替换清单 / 冲突 / 批次依据，并清掉上一次的读取错误（不累积无意义提示）；
   * - 失败：**保留**最后一次成功读到的任务、冲突与批次依据，只标明「刷新失败」与真实原因。
   *   读取失败绝不是「任务消失」；只有成功返回的空集合才是真的空。
   */
  async function loadIntents(targetBoardId: string = boardId.value): Promise<boolean> {
    const seq = ++intentsReadSeq;
    intentsLoadState.value = "loading";
    try {
      const payload = await api.fetchIntents(targetBoardId);
      // #46：B 的任务清单迟到不许写进 A（板面或代次对不上就不落地）
      if (boardId.value !== targetBoardId || seq !== intentsReadSeq) return false;
      intents.value = payload.intents ?? [];
      conflicts.value = payload.conflicts ?? [];
      batchAvailable.value = Boolean(payload.batchAvailable);
      recoverNotice.value = payload.recovery?.paused ?? [];
      intentsLoadedOnce.value = true;
      intentsLoadState.value = "ok";
      intentsLoadError.value = null;
      // 意图列表里带的执行记录也是服务端事实（与 executions 接口去重合并）
      if (payload.executions?.length) mergeExecutions(payload.executions);
      return true;
    } catch (err) {
      if (boardId.value !== targetBoardId || seq !== intentsReadSeq) return false;
      // 只记这次读取失败：旧清单、旧冲突、旧批次依据原样保留（不清空、不假装任务消失）
      intentsLoadState.value = "error";
      intentsLoadError.value = (err as Error).message || "原因未知";
      return false;
    }
  }

  /** 意图视图读取失败时给用户看的原因（不暴露传输层外壳之外的内部代码）。 */
  function intentViewsErrorMessage(err: unknown): string {
    const message = (err as Error)?.message ?? String(err ?? "");
    return message || "原因未知";
  }

  /**
   * F02：读取新链意图视图（**唯一入口**）。
   *
   * 关键性质：
   * - 同一时刻只允许一份在中国（in-flight 复用）：连点 / 多条路径同时刷新不会打出重复请求；
   * - 按**板面身份 + 读取代次**落地：切走板面或已经有更新的读取落地时，旧响应直接丢弃（F02.8）；
   * - 失败**保留**最后一次成功内容，只记错误（F06）；只有成功返回的空集合才是真的空；
   * - 可传 throttleMs：轮询路径用节流，避免把 1s 轮询变成请求风暴（F02.7）。
   *
   * 返回 true = 这次真的拿到了服务端事实（含空集合）；false = 没拿到（复用/失败/被取代）。
   */
  async function loadIntentViews(options: { throttleMs?: number } = {}): Promise<boolean> {
    if (!apiSupports("fetchIntentViews")) return false;
    // 同一时刻只允许一份在飞读取（连点 / 多路径刷新不重复请求）；
    // 但板面已经切换时，旧板面的在飞读取不许挡住新板面的读取。
    if (intentViewsInFlight && intentViewsInFlightBoardId === boardId.value) {
      return intentViewsInFlight;
    }
    const throttle = Number(options.throttleMs ?? 0);
    if (throttle > 0 && Date.now() - intentViewsLastStartedAt < throttle) return false;
    const requestedBoardId = boardId.value;
    const seq = ++intentViewsSeq;
    intentViewsLastStartedAt = Date.now();
    intentViewsLoadState.value = "loading";
    let run: Promise<boolean> | null = null;
    run = (async () => {
      try {
        const payload = await api.fetchIntentViews(requestedBoardId);
        if (boardId.value !== requestedBoardId) {
          settleDiscardedIntentRead(seq);
          return false;
        }
        if (seq < intentViewsAppliedSeq) {
          settleDiscardedIntentRead(seq);
          return false;
        }
        intentViewsAppliedSeq = seq;
        if (payload?.available === false) {
          // 服务端明确说「这份能力现在不可用」：不是空集合，也不是读取成功
          intentViewsLoadState.value = "error";
          intentViewsLoadError.value =
            (payload as { reason?: string }).reason || "服务端的意图视图能力当前不可用";
          return false;
        }
        const list = Array.isArray(payload?.intents) ? payload.intents : [];
        intentViews.value = list as IntentViewFact[];
        intentViewsSource.value = String((payload as { source?: string }).source ?? "");
        intentViewsLoadedOnce.value = true;
        intentViewsLoadState.value = "ok";
        intentViewsLoadError.value = null;
        return true;
      } catch (err) {
        if (boardId.value !== requestedBoardId || seq < intentViewsAppliedSeq) {
          settleDiscardedIntentRead(seq);
          return false;
        }
        // 读取失败不是「意图消失」：旧清单原样保留，只标明更新失败与真实原因
        intentViewsLoadState.value = "error";
        intentViewsLoadError.value = intentViewsErrorMessage(err);
        return false;
      } finally {
        if (run !== null && intentViewsInFlight === run) {
          intentViewsInFlight = null;
          intentViewsInFlightBoardId = "";
        }
      }
    })();
    intentViewsInFlight = run;
    intentViewsInFlightBoardId = requestedBoardId;
    return run;
  }

  /**
   * 被丢弃的读取（板面切走 / 已经有更新的读取落地）：
   * 只有它确实是最后一次发起、且状态还停在本次读取时，才把「正在读取」收回去，
   * 免得界面永远停在加载中；更新的读取正在飞时什么都不做。
   */
  function settleDiscardedIntentRead(seq: number): void {
    if (seq !== intentViewsSeq) return;
    if (intentViewsLoadState.value !== "loading") return;
    intentViewsLoadState.value = intentViewsLoadedOnce.value ? "ok" : "idle";
  }

  /**
   * F11 + F06：依赖最新意图事实的动作（确认 / 恢复 / 任务控制之外的读取）先核实。
   *
   * 上一次读取失败意味着本页看到的是旧快照 —— 不能拿它当「当前权威」直接放行。
   * 先按服务端事实重新读一次；仍然读不到就返回可读原因，由调用方**暂停**这个动作。
   */
  async function ensureFreshIntentViews(): Promise<string | null> {
    if (intentViewsLoadState.value !== "error") return null;
    const ok = await loadIntentViews();
    if (ok) return null;
    return (
      "意图清单读取失败，无法确认这次操作依据的是最新事实，已暂停这次操作（" +
      (intentViewsLoadError.value ?? "原因未知") +
      "）。请先重试读取意图清单"
    );
  }

  /** 意图事实的完整刷新（清单 + 视图 + 执行记录）：同一处实现，所有入口都走它。 */
  async function refreshIntentFacts(): Promise<{ ok: boolean; intentError?: string }> {
    const [, viewsOk] = await Promise.all([loadIntents(), loadIntentViews()]);
    return viewsOk
      ? { ok: true }
      : { ok: false, intentError: intentViewsLoadError.value ?? "原因未知" };
  }

  /**
   * 确认 / 恢复 / 任务控制之后：意图状态、正式板面、可见范围、执行记录一起刷新。
   *
   * 只读：不重复创建意图、不重复执行任务；板面刷新走既有合并规则
   * （有未保存候选时保留用户候选，只接收服务器事实）。
   */
  async function refreshAfterIntentAction(): Promise<void> {
    await refreshIntentFacts();
    try {
      await refreshBoardFromServer();
      await refreshVisibleRange();
    } catch {
      // 板面刷新失败只影响「页面事实是否最新」，执行与意图读取照常进行
    }
    await loadExecutions();
    /**
     * 意图执行记录（R2 返修二）：确认 / 恢复 / 拒绝 / 任务控制之后，当前显示的对话话题
     * 必须**无需手动刷新**就出现这条记录（记录是服务端写进话题历史的消息）。
     *
     * 只调用既有历史读取（session.loadHistory），不轮询、不伪造记录；
     * 读取失败由 session.history 的既有错误口径显示（不弹窗），并留下「可能过期」提示位，
     * 下一次相关 Turn 结束 / 页面重新激活时再读一次。
     */
    const session = useSessionStore();
    session.markIntentRecordsStale();
    await session.refreshIntentExecutionRecords("intent-action");
  }

  /** 打开任务面板（f焦点区分「任务」与「批量待确认」两条入口，界面是同一个）。 */
  function openTaskCenter(focus: "tasks" | "pending" = "tasks"): void {
    taskCenterFocus.value = focus;
    tasksOpen.value = true;
  }

  function closeTaskCenter(): void {
    tasksOpen.value = false;
    taskCenterFocus.value = "tasks";
  }

  /**
   * F02.6：回到前台 / 断线恢复时**重新核实**一次事实。
   *
   * 只读：绝不重复创建意图、不重复提交、不自动执行任务；
   * 失败只记在对应的读取状态里（界面照旧显示上次事实并说明更新失败）。
   */
  let lastReverifyAt = 0;
  async function reverifyAfterResume(): Promise<void> {
    const now = Date.now();
    // 1s 内的重复触发（可见性 + online 双事件）合并成一次
    if (now - lastReverifyAt < 1000) return;
    lastReverifyAt = now;
    if (submitStatus.value === "submitting") return;
    await refreshIntentFacts();
    await loadExecutions();
    if (understandingStatus.value && !understandingSettled(understandingStatus.value)) {
      void refreshUnderstanding();
    }
  }

  /**
   * 页面卸载 / 离开互动页：停掉本页的轮询与可见性监听。
   *
   * 只清计时器与监听，不清任何服务端事实 —— 重新进入时 load() 会重新核实。
   */
  function disposePageRuntime(): void {
    stopUnderstandingPolling();
    stopExecutionPolling();
    if (understandingVisibilityHooked) {
      understandingVisibilityHooked = false;
    }
    if (executionVisibilityHooked) {
      executionVisibilityHooked = false;
    }
    intentViewsInFlight = null;
  }

  /**
   * F11：依赖最新事实的动作（审批 / 拒绝 / 批量决定）在事实可疑时先做一次服务端核验。
   *
   * 上一次读取失败意味着本页看到的是旧快照 —— 不能拿它当「当前权威」直接放行。
   * 先按服务端事实重新读一次；仍然读不到就**暂停**这个动作并给出可重试原因
   * （绝不用旧快照批准，也不假装它仍然有效）。
   */
  async function ensureFreshIntents(): Promise<string | null> {
    if (intentsLoadState.value !== "error") return null;
    const ok = await loadIntents();
    if (ok) return null;
    return `任务清单读取失败，无法确认这条任务的最新状态，已暂停这次操作（${intentsLoadError.value ?? "原因未知"}）。请先重试刷新任务清单`;
  }

  async function load() {
    /**
     * #46：一次 load 只有**自己的读取上下文**：板面 + 代次 + 后续步骤。
     * 切走板面后，这块板面的后续读取与失败都不许写进新板面（B → A、B → A → B 同口径）。
     *
     * 例外（v0.3.3 CI 回归修复）：**首次加载**的默认板面允许服务端给出规范化 id。
     * 板面读取落定后如果 `board_default` 被服务端改成真实 id，后续读取必须用这个
     * 有效 id —— 否则 `contextIsValid()` 会把「服务端规范化」误判成切板，
     * intents / 意图视图全部被丢弃（首屏任务、恢复入口、批量入口都不出现）。
     */
    let contextBoardId = boardId.value;
    const contextSeq = ++boardLoadSeq;
    const contextIsValid = () => boardId.value === contextBoardId && contextSeq === boardLoadSeq;
    loading.value = true;
    loadError.value = null;
    try {
      const applied = await refreshBoardFromServer(contextBoardId);
      if (
        applied &&
        contextBoardId === DEFAULT_BOARD_ID &&
        boardId.value !== contextBoardId
      ) {
        contextBoardId = boardId.value;
      }
      if (!applied || !contextIsValid()) return;
      boardLoadedOnce.value = true;
      await refreshVisibleRange(contextBoardId);
      if (!contextIsValid()) return;
      await loadIntents(contextBoardId);
      if (!contextIsValid()) return;
      // F02/F06：意图视图与任务清单同一处维护；读取失败保留上次内容并标「更新失败」
      await loadIntentViews();
      if (!contextIsValid()) return;
      // 刷新后如实恢复真实的理解与执行状态（页面刷新不重复创建、不重复执行）
      await refreshUnderstanding();
      if (!contextIsValid()) return;
      await loadExecutions(contextBoardId);
      if (!contextIsValid()) return;
      /**
       * 契约 §1.3：重启 / 刷新后仍未确认的同一次提交沿用**同一个**请求身份，
       * 并立刻按这个身份做一次精确查证：查到就恢复受理事实，查不到就继续「结果未知」。
       */
      await restorePendingSubmission();
      if (!contextIsValid()) return;
      /**
       * #46（第八轮，第 1 项）：提交期间切走导致提交后刷新被延后 —— 回到原板面后在这里收尾。
       * 刷新的是**这块板面自己**的板面 / 可见范围 / 任务清单，不碰别的板面。
       */
      const deferredSubmission = submissionSessions.get(boardId.value);
      if (deferredSubmission?.deferredRefreshAfterSubmit) {
        const deferred = deferredSubmission.deferredRefreshAfterSubmit;
        deferredSubmission.deferredRefreshAfterSubmit = null;
        // #46（第九轮，第 3 项）：延后的提交后刷新也走**同一入口**（按原板面冻结上下文收尾，
        // 不先写全局 pending 再调「无主」刷新）。
        await refreshAfterSubmit(boardId.value, deferred.intentsBefore, deferred.batchKey, {
          submissionId: deferred.submissionId ?? null,
        });
        if (!contextIsValid()) return;
      }
      /**
       * #46（第四轮）：整板读取落定 = 回到原板面后恢复的第一步已经完成；
       * 如果这块板面还有冲突恢复计划，按它的最新状态继续（重读已由这次 load 完成）。
       */
      resumeBoardRecoveryIfNeeded(boardId.value);
      if (understandingStatus.value && !understandingSettled(understandingStatus.value)) {
        void startUnderstandingPolling();
      }
    } catch (err) {
      // 已切走 / 已被更新的 load 接手：这次失败属于原板面，不写当前板面
      if (!contextIsValid()) return;
      if (!board.value) {
        // #46：读取失败时补的空占位不是「已加载的原板面」：等它的上传回执按真实情况结束
        board.value = emptyBoardState(boardId.value);
        boardContentBoardId = boardId.value;
        boardContentIsPlaceholder = true;
      }
      loadError.value = (err as Error).message;
      wakeBoardReadyWaiters(boardId.value);
    } finally {
      if (contextIsValid()) loading.value = false;
    }
  }

  /**
   * #20：重试整板读取（只读路径）：不新建板面、不重建提交身份，只重新读服务端事实。
   * 返回 true = 这次真的读到了；false = 仍然失败（loadError 保留真实原因）。
   */
  async function retryBoardLoad(): Promise<boolean> {
    await load();
    return loadError.value === null;
  }

  /**
   * 选中一块**已经存在**的板面（意图执行记录的「结果入口」定位）。
   *
   * 步骤与边界：
   * 1) 先按既有 `GET /api/interactive/boards`（只读清单）确认目标板面真实存在 ——
   *    板面加载接口对未知 id 会建一块空板面（避免白屏），不能拿它当存在性判断；
   * 2) 存在才切换当前板面身份并走既有 `load()`（不新建板面、不改执行政策）；
   * 3) 失败如实返回原因（不存在 / 清单读不到 / 加载失败），由界面显示一句实话。
   */
  async function selectBoard(
    targetId: string,
  ): Promise<{ ok: boolean; reason: string; superseded?: boolean; selectionSeq?: number }> {
    const id = String(targetId ?? "").trim();
    if (!id) return { ok: false, reason: "这条结果没有给出板面编号" };
    if (!apiSupports("fetchBoards")) {
      return { ok: false, reason: "当前后端没有板面清单能力，无法确认这块板面是否存在" };
    }
    /**
     * 这次选择的代次：在**第一个 await 之前**登记。清单返回、整板读取、失败提示、
     * 加载结束都必须核对它 —— 被更新的一次选择取代后，旧操作不再改当前板面，
     * 它的失败也只属于它自己（不覆盖新选择的页面）。
     */
    const selectSeq = ++boardSelectSeq;
    const supersededResult = { ok: false, superseded: true, reason: "这次打开已被更新的选择取代", selectionSeq: selectSeq };
    const stillCurrentSelection = () => selectSeq === boardSelectSeq;
    try {
      const payload = await api.fetchBoards();
      if (!stillCurrentSelection()) return supersededResult;
      const boards = Array.isArray(payload?.boards) ? payload.boards : [];
      if (!boards.some((item) => String(item?.id ?? "") === id)) {
        return { ok: false, reason: "没有找到这块板面（可能已被删除）", selectionSeq: selectSeq };
      }
    } catch (err) {
      if (!stillCurrentSelection()) return supersededResult;
      return {
        ok: false,
        reason: "读取板面清单失败：" + ((err as Error)?.message || "原因未知"),
        selectionSeq: selectSeq,
      };
    }
    if (!stillCurrentSelection()) return supersededResult;
    if (boardId.value !== id) {
      /**
       * #2（QIO 0.38 专项返修）：切走时清掉**原板面**的自动刷新状态（待执行定时器 /
       * 待读取版本 / 延迟重试）。它们属于原板面，不能阻塞新板面的事件；已经发出的旧读取
       * 仍由 refreshBoardFromServer 的板面身份与读取代次保护丢弃。回到原板面时沿用既有
       * load() 读取最新事实，所以这里不需要保留原板面的待处理版本。
       */
      dropBoardRefreshState(boardId.value);
      /**
       * #46（第二轮）：切换板面前先把**当前板面的待保存内容**整体存起来 ——
       * 候选、版本记账、与服务器一致的基线、冲突、影响确认、勾选/参与选择、撤销栈与保存状态。
       * 不存的话，切回 A 时 A 的读取会把 B 的候选合并进 A 的服务端结果（发往 A 的保存请求
       * 于是带上 B 的卡片）。
       */
      stashCurrentBoardSession();
      /**
       * #46（第七轮）：草稿事实同样按板面存 / 取 —— 正文、逐键状态、冲突、清除登记、
       * 服务端草稿版本与逐键版本。切回 A 时取回 A 自己读到过的那一版，
       * 绝不沿用 B 的 rev（那正是「另一窗口的草稿被静默覆盖」的根因）。
       */
      stashCurrentDraftBook();
      boardId.value = id;
      /**
       * #46：板面身份一变，内存里的内容就不再属于当前板面（它还是上一块板面的内容）。
       * 在 load() 真正读到之前，回执不许把它当成「已加载的原板面」写进去。
       */
      boardContentBoardId = "";
      // 取回目标板面自己的候选（没有 = 这块板面还没有候选，等读取落地）
      restoreBoardSession(id);
      // 取回目标板面自己的草稿事实（正文 / 状态 / 冲突 / 清除登记 / 服务端版本）
      restoreDraftBook(id);
      // 等原板面的上传回执立刻按新事实重新判定（切走 = 不再写板面；切回来 = 等读取落定后再写）
      wakeBoardReadyWaiters(id);
    }
    await load();
    /**
     * 整板读取期间可能有更新的一次选择开始：这次的结果（成功或失败）都不属于当前页面。
     * 「最新目标读取失败，错误只归该次选择」—— 旧响应不能随后抢回页面。
     */
    if (!stillCurrentSelection()) return supersededResult;
    if (loadError.value) return { ok: false, reason: loadError.value, selectionSeq: selectSeq };
    return { ok: true, reason: "", selectionSeq: selectSeq };
  }

  /** 这次选择是否仍是当前有效的一次（组件据此决定要不要为它跳转路由）。 */
  function isBoardSelectionCurrent(selectionSeq: number | undefined | null): boolean {
    return typeof selectionSeq === "number" && selectionSeq === boardSelectSeq;
  }

  /** 一次「话题 → 板面」解析 / 切换的结果（失败时当前板面与内容都不动）。 */
  interface TopicBindResult {
    ok: boolean;
    reason: string;
    boardId?: string;
    topicId?: string;
    created?: boolean;
    selectionSeq?: number;
    superseded?: boolean;
  }

  /**
   * R29（契约 docs/multi-board-20261207-contract.md §2.4）：按**真实话题**打开它的板面。
   *
   * 步骤与边界：
   * 1) 先 `resolveTopicBoard`（服务端只解析 / 按需建立绑定，不返回整板内容）；
   * 2) 成功才走既有 `selectBoard(boardId)` —— 不新建第二套切板逻辑，
   *    所以「板面清单确认存在 / 整板读取 / 切板时的候选与草稿 stash 恢复」全部沿用既有保护；
   * 3) 解析失败只改**自己的**绑定状态（topicBindState / topicBindError），
   *    当前板面、内容、保存状态一概不动；
   * 4) 被更新的一次话题选择取代后，旧响应既不切换板面也不写错误（与 selectBoard 同口径）。
   *
   * A→B→A 的正确性由既有机制承担：切走时 `stashCurrentBoardSession` 存下候选与版本记账，
   * `boardLoadSeq` / `boardSelectSeq` 丢弃迟到的旧读取与旧选择；本函数只额外记住
   * 「这块板面属于哪个话题」，不碰内容。
   */
  let topicSelectSeq = 0;

  async function selectTopicBoard(targetTopicId: string): Promise<TopicBindResult> {
    const id = String(targetTopicId ?? "").trim();
    if (!id) return { ok: false, reason: "没有给出要打开的话题编号" };
    if (!apiSupports("resolveTopicBoard")) {
      return { ok: false, reason: "当前版本没有话题—板面解析能力，无法按话题打开板面" };
    }
    const seq = ++topicSelectSeq;
    const supersededResult: TopicBindResult = {
      ok: false,
      superseded: true,
      reason: "这次话题板面解析已被更新的选择取代",
    };
    const stillCurrent = () => seq === topicSelectSeq;
    topicBindState.value = "binding";
    topicBindError.value = null;
    let resolved: TopicBoard;
    try {
      resolved = await api.resolveTopicBoard(id);
    } catch (err) {
      if (!stillCurrent()) return supersededResult;
      const reason = `话题—板面解析失败：${(err as Error)?.message || "原因未知"}`;
      topicBindState.value = "error";
      topicBindError.value = reason;
      return { ok: false, reason };
    }
    if (!stillCurrent()) return supersededResult;
    const board = String(resolved?.boardId ?? "").trim();
    if (!board) {
      const reason = "服务端没有给出这个话题的板面：本次没有切换板面（原板面与内容保留）";
      topicBindState.value = "error";
      topicBindError.value = reason;
      return { ok: false, reason };
    }
    const realTopic = String(resolved?.topicId ?? "").trim() || id;
    // 先记住服务端事实（即使这次选中被更新的一次取代，绑定关系本身仍然成立）
    boardTopicById.set(board, realTopic);
    const selected = await selectBoard(board);
    if (!stillCurrent()) return { ...supersededResult, selectionSeq: selected.selectionSeq };
    if (!selected.ok) {
      const reason = selected.reason || "打开话题板面失败";
      topicBindState.value = "error";
      topicBindError.value = reason;
      return { ok: false, reason, boardId: board, selectionSeq: selected.selectionSeq };
    }
    // 选中成功：当前板面的真实话题以服务端解析为准（服务端可能规范化 id）
    rememberBoardTopic(boardId.value, realTopic);
    topicBindState.value = "bound";
    topicBindError.value = null;
    return {
      ok: true,
      reason: "",
      boardId: boardId.value,
      topicId: realTopic,
      created: Boolean(resolved?.created),
      selectionSeq: selected.selectionSeq,
    };
  }

  /**
   * 契约 §2.4 / §4.3：话题变化时的绑定入口 = `resolveTopicBoard` → `selectBoard(boardId)`。
   *
   * 与 selectTopicBoard 共用**同一条**路径（不写第二套切板逻辑，避免两条路径各自失步）；
   * 失败只改绑定状态，当前板面、内容与保存状态一概不动。
   */
  async function bindToTopic(targetTopicId: string): Promise<TopicBindResult> {
    return selectTopicBoard(targetTopicId);
  }

  /** 某个草稿键当前的保存状态（没有记录就是 idle）。 */
  function draftStateFor(key: string): { status: DraftSaveState; error: string | null } {
    return draftStates.value[key] ?? { status: "idle", error: null };
  }

  function setDraftState(key: string, status: DraftSaveState, error: string | null = null): void {
    draftStates.value = { ...draftStates.value, [key]: { status, error } };
  }

  /**
   * 本机恢复记录（不是服务器草稿）的写入结果。
   * 默认 ok：没有要保护的内容时不算失败，界面不该平白冒出提示。
   */
  function draftLocalStateFor(key: string): { ok: boolean; error: string | null } {
    return draftLocalStates.value[key] ?? { ok: true, error: null };
  }

  function setDraftLocalState(key: string, result: { ok: boolean; error?: string | null }): void {
    draftLocalStates.value = { ...draftLocalStates.value, [key]: { ok: result.ok, error: result.error ?? null } };
  }

  /** 某个草稿键「待同步的清除」状态（§11.2）：没登记过就是 idle */
  function draftRemovalStateFor(key: string): { status: "idle" | "pending" | "error"; error: string | null } {
    return draftRemovalStates.value[key] ?? { status: "idle", error: null };
  }

  function setDraftRemovalState(key: string, status: "idle" | "pending" | "error", error: string | null = null): void {
    draftRemovalStates.value = { ...draftRemovalStates.value, [key]: { status, error } };
  }

  function draftConflictFor(cardIdOrKey: string): { local: string; server: string } | null {
    const key = cardIdFromDraftKey(cardIdOrKey) ? cardIdOrKey : cardDraftKey(cardIdOrKey);
    return draftConflicts.value[key] ?? null;
  }

  function setDraftConflict(key: string, conflict: { local: string; server: string } | null): void {
    const next = { ...draftConflicts.value };
    if (conflict) next[key] = conflict;
    else {
      delete next[key];
      conflictVersions.delete(key);
      conflictFingerprints.delete(key);
    }
    draftConflicts.value = next;
  }

  /**
   * 服务器草稿保存结果与本机恢复记录保存结果的**合并口径**（§11.3）。
   *
   * 一份提示只能有一个「主要原因」，但两个结果必须分别可见：
   * - 服务器失败 → 原因是服务器的；
   * - 服务器成功、本机失败 → 绝不显示成服务器保存失败（原因取本机那一路）；
   * - 清除没同步 → 说清除，不说改写成功。
   */
  function draftProtectionStatus(cardId: string): {
    local: "ok" | "failed";
    server: DraftSaveState;
    error: string | null;
  } {
    const key = cardDraftKey(cardId);
    const local = draftLocalStateFor(key);
    const server = draftStateFor(key);
    const removal = draftRemovalStateFor(key);
    const error =
      removal.status === "error"
        ? removal.error
        : server.status === "error"
          ? server.error
          : !local.ok
            ? local.error
            : null;
    return { local: local.ok ? "ok" : "failed", server: server.status, error };
  }

  /**
   * 本机副本「真的没删掉」（storage-failure）时的真实原因；没有待处理失败时 null（13）。
   *
   * version-guard（另一份更新的记录仍在，有意的保留）与 missing-record（本来就没有）
   * 都不算失败，返回 null —— 界面不许把它们显示成删除失败。
   */
  function draftLocalRemovalErrorFor(cardIdOrKey: string): string | null {
    const key = cardIdFromDraftKey(cardIdOrKey) ? cardIdOrKey : cardDraftKey(cardIdOrKey);
    if (!pendingLocalRemovals.has(key)) return null;
    const state = draftLocalStateFor(key);
    return state.ok ? null : (state.error ?? "这份本机副本没能删掉，重开后可能又出现");
  }

  /**
   * 有内容还没保存成功的草稿键。
   * 失败也算「没保存成功」：内容留在内存里，用户点重试时还要再存一次。
   */
  function unsavedDraftKeys(): string[] {
    return Object.keys(drafts.value).filter(
      (key) => (draftKeySeq.get(key) ?? 0) > (draftSavedKeySeq.get(key) ?? 0),
    );
  }

  function hasUnsavedDrafts(): boolean {
    return unsavedDraftKeys().length > 0;
  }

  /**
   * 有没有「在 `atSeq` 之后又改过、且还没保存成功」的更新版本。
   *
   * 只给串行保存用：一次请求失败后，**只有更新版本**才值得自动再试一次（契约 §10.3）；
   * 同一个版本失败就停下来，明确显示原因与重试入口 —— 不做无界的自动重试。
   */
  function hasNewerUnsaved(atSeq: number): boolean {
    return Object.keys(drafts.value).some((key) => {
      const seq = draftKeySeq.get(key) ?? 0;
      return seq > atSeq && seq > (draftSavedKeySeq.get(key) ?? 0);
    });
  }

  /**
   * 空草稿也算「有草稿」：区分「没有草稿」与「存在但正文为空」（契约 §10.4）。
   *
   * 两个来源都要看，而且**都要按记录是否存在**判断（§11.1，不看字符串是否非空）：
   * - 内存里的 `drafts`（本次会话刚编辑过：哪怕正文是空串，它也是一条**存在**的草稿）；
   * - 本机记录（刷新/重开之后的恢复来源；「只存在于本机」的记录在这里被发现）。
   * 只看其中一个都会把「空草稿」判成「没有草稿」，于是旧正文又冒出来盖掉它。
   *
   * 待同步的清除依据（kind: "cleared"）**不是草稿**：用户已经清掉了它，
   * 不能在编辑器里把它当草稿显示出来（§11.2）。
   */
  /**
   * 本机记录里属于**当前板面**的那份编辑草稿（没有/不是草稿/属于别的板面都返回 null）。
   * 记录自己写了归属就按归属判断，绝不给别的板面恢复内容（§11.1）。
   */
  function localDraftFor(cardId: string): DraftRecord | null {
    const local = readCardLocalDraft(cardId);
    // 待同步的清除依据不是草稿：它只说明「这份旧草稿要清掉」，不能恢复成文字（§11.2）
    if (!isDraftRecord(local)) return null;
    if (local && local.boardId && local.boardId !== boardId.value) return null;
    return local;
  }

  function hasCardDraft(cardId: string): boolean {
    const key = cardDraftKey(cardId);
    if (Object.prototype.hasOwnProperty.call(drafts.value, key)) return true;
    return localDraftFor(cardId) !== null;
  }

  /**
   * P1：本次提交**真的把哪些未确认草稿提升成了正文**（键：卡片 id；值：提升后的正文字样）。
   *
   * 为什么需要它：提升是「用户没点完成编辑，但字确实随提交生效了」这件事的唯一可核对依据。
   * 提交成功之后界面要能如实说明「N 条未点完成编辑的文字已随提交生效」，
   * 否则用户会以为自己的输入凭空消失了（契约 4）。
   *
   * 只有**回执证明这份正文真的进了本次快照**（服务端回读的板面 / 提交载荷里的 before）
   * 才写进来：绝不在还没提交成功时就宣布「已生效」。
   */
  const promotedDrafts = ref<{ cardId: string; text: string }[]>([]);
  const promotedDraftsCount = computed(() => promotedDrafts.value.length);
  /**
   * P1：这次提交**没有**提升的卡片草稿及原因（未决冲突）。
   * 界面据此给出可读说明；草稿与正文都原样留着，等用户明确选择（契约 2）。
   */
  const draftsNotPromoted = ref<{ cardId: string; reason: string }[]>([]);

  /** 卡片草稿正文：存在则为草稿内容（可以是空串）；不存在时返回空串。 */
  function cardDraftText(cardId: string): string {
    const key = cardDraftKey(cardId);
    if (Object.prototype.hasOwnProperty.call(drafts.value, key)) return drafts.value[key];
    return localDraftFor(cardId)?.text ?? "";
  }

  /**
   * 清掉一条草稿（用户确认编辑 / 删除卡片时用）。
   *
   * **不能只是写一个空串**：那会留下一条「存在且正文为空」的草稿，
   * 下次打开编辑器会把用户刚确认的正式内容盖成空（契约 §10.4）。
   *
   * 删除本身是一项**待确认的真实变化**（§11.2）：
   * - 本机留下「待同步清除」的依据（kind: "cleared"），刷新后仍然知道这份旧草稿要清掉；
   * - 登记待同步删除，`flushDrafts` 必须真的发一次请求（清空最后一份也要发）；
   * - 服务器确认之前状态**不是**已同步：清除失败要能看到原因并重试；
   * - 版本往前推，让还在飞的旧保存回执不再算数（不许把已清除的草稿复活）。
   */
  function clearDraft(
    key: string,
    ownerBoardId: string = draftBoardOf(key),
    options: {
      /**
       * 登记这次清除时看到的**本机恢复记录身份**（版本 + 内容指纹；都 null = 当时没有记录）。
       * 给了它就必须重新读实际存储核对：同浏览器另一个标签页可能已经写入了更新的一版，
       * 那份新记录与它自己的同步机会必须保留（本轮第 2 项）。
       */
      expectLocal?: { version: number | null; fingerprint: string | null } | null;
    } = {},
  ): void {
    const clearBoardId = ownerBoardId;
    /**
     * #46（第七轮）：清除同样**按板面**记账。
     *
     * 缺陷：正式保存的后台成功回执（用户已经切到 A）执行清除时，写的是**当前板面**的
     * drafts / 状态 / 待清除登记 —— B 的旧草稿没被清掉，A 的草稿反而被动了。
     * 正确口径：原板就是当前板面才写内存；否则写进原板自己的草稿簿子。
     */
    const isOwnerCurrent = boardId.value === clearBoardId;
    const ownerBook = draftBookFor(clearBoardId);
    if (isOwnerCurrent) {
      if (Object.prototype.hasOwnProperty.call(drafts.value, key)) {
        const next = { ...drafts.value };
        delete next[key];
        drafts.value = next;
      }
      draftKeySeq.set(key, ++draftSeq);
      draftSavedKeySeq.delete(key);
      setDraftState(key, "idle");
      setDraftConflict(key, null);
    } else {
      if (Object.prototype.hasOwnProperty.call(ownerBook.drafts, key)) {
        const next = { ...ownerBook.drafts };
        delete next[key];
        ownerBook.drafts = next;
      }
      ownerBook.keySeq.set(key, ++draftSeq);
      ownerBook.savedKeySeq.delete(key);
      ownerBook.states = { ...ownerBook.states, [key]: { status: "idle", error: null } };
      ownerBook.conflicts = { ...ownerBook.conflicts };
      delete ownerBook.conflicts[key];
    }
    const cardId = cardIdFromDraftKey(key);
    if (!cardId) return;
    /**
     * #46（第八轮，第 2 项）：清理本机恢复副本前重新读**实际存储**，核对记录仍是
     * 这次正式编辑用过的同一份（版本 + 内容指纹）。
     *
     * 反例：两个标签页打开同一块板。标签页 1 完成编辑并发出正式保存；标签页 2 输入新草稿
     * （还没同步到后端）。标签页 1 的成功回执到达时，旧实现无条件写 cleared 记录，
     * 把标签页 2 的新文字在本机的唯一恢复副本覆盖掉。现在只有身份仍然一致才清理；
     * 身份对不上 = 已被另一标签页更新 —— 保留新记录（它仍然会被它自己的通道上传），
     * 网络侧的旧草稿清除照常发出（服务端版本守卫会按它的真实版本处理）。
     *
     * 第九轮评估（删除跨标签页同步标记后）：这段重读核对**保留、不简化** ——
     * 它保护的是「本机恢复记录本身」，不是共享标记：旧正式保存回执到达时，同一浏览器的
     * 另一个页面 / 标签页可能已经写下更新的一版（版本或内容身份对不上），这时无条件写 cleared
     * 会覆盖那份唯一的恢复副本（2A 用例）。删掉它没有任何其它机制能兜住这条路径。
     */
    const expectLocal = options.expectLocal ?? null;
    let preservedLocal = false;
    if (expectLocal) {
      const currentRecord = readCardLocalDraft(cardId);
      const currentVersion =
        currentRecord && typeof currentRecord.version === "number" && currentRecord.version > 0
          ? currentRecord.version
          : null;
      const currentFingerprint = currentRecord ? localRecordFingerprint(currentRecord) : null;
      const sameRecord =
        expectLocal.version === null
          ? currentRecord === null
          : currentVersion === expectLocal.version && currentFingerprint === expectLocal.fingerprint;
      preservedLocal = !sameRecord;
    }
    const cleared = preservedLocal
      ? {
          // 保留更新的一版：不写 cleared、不删记录。ok=true 表示「这次没有误删」，
          // 版本号回填登记时看到的那一版（网络删除的本地守卫据此拒绝误删新记录）。
          ok: true,
          version: expectLocal?.version ?? 0,
          committedVersion: expectLocal?.version ?? undefined,
        }
      : writeCardLocalClear(cardId, {
          boardId: clearBoardId,
          seq: (isOwnerCurrent ? draftKeySeq.get(key) : ownerBook.keySeq.get(key)) ?? 0,
        });
    if (isOwnerCurrent) setDraftLocalState(key, cleared);
    else ownerBook.localStates = { ...ownerBook.localStates, [key]: { ok: cleared.ok, error: cleared.error ?? null } };
    /**
     * 12：只登记**真实写进存储**的版本（committedVersion）。
     * 写失败时磁盘上仍是旧记录，拿「计划版本」去登记会让后面的清理版本守卫对不上：
     * 服务器清除成功了，却删不掉磁盘上那份旧稿，重开就复活。
     */
    const committed = cleared.ok ? cleared.committedVersion ?? cleared.version : undefined;
    const ownerRemovals = isOwnerCurrent ? pendingRemovals : ownerBook.removals;
    const ownerLocalRemovals = isOwnerCurrent ? pendingLocalRemovals : ownerBook.localRemovals;
    if (preservedLocal) {
      /**
       * #46（第八轮，第 2 项后半）：本机恢复副本已被**另一标签页更新**（版本 / 内容身份对不上）——
       * 那份新稿可能已经同步到服务端（服务端逐键版本也已推进）。这时绝不能再发一次
       * 基于旧版本的 removed：要么与服务端更新版本冲突，要么把对方的新稿删掉。
       * 正确口径：保留更新版本及其同步机会，走既有冲突 / 保留语义；这次旧清除不落地。
       */
      ownerRemovals.delete(key);
      ownerLocalRemovals.delete(key);
    } else if (committed !== undefined) {
      ownerRemovals.set(key, { cardId, version: committed, boardId: clearBoardId });
      ownerLocalRemovals.delete(key);
    } else {
      /**
       * 本机那份 cleared 依据**没写成功**（12 的第二个反例）：
       * 磁盘上留下的还是旧的 kind=draft 副本，它仍然有「恢复并重新上传」的权限。
       * 两件事都要登记：
       * - `pendingLocalRemovals`：本地清除保护待补写（重试时先补写，而不是只删记录）；
       * - `pendingRemovals`：网络那一路的清除仍要真的发出去，版本取**磁盘上那份旧副本的真实版本**
       *   （它才是要被清掉的对象；拿计划版本会与版本守卫对不上）。
       */
      const onDisk = readCardLocalDraft(cardId);
      const onDiskVersion =
        onDisk && typeof onDisk.version === "number"
          ? onDisk.version
          : ((isOwnerCurrent ? draftKeySeq.get(key) : ownerBook.keySeq.get(key)) ?? 0);
      /**
       * 预期版本 = 磁盘上那份要被清除的旧副本的版本（版本守卫的依据）：
       * 补写 cleared 时若磁盘上已经是**更晚**的一版（同一浏览器另一个页面写的），
       * 必须保留它、不许覆盖，也不许随后把它删掉。
       */
      ownerLocalRemovals.set(key, { purpose: "clear-draft", expectVersion: onDiskVersion, guard: "version" });
      ownerRemovals.set(key, { cardId, version: onDiskVersion, boardId: clearBoardId });
    }
    const removalState = {
      status: (preservedLocal ? "idle" : cleared.ok ? "pending" : "error") as "pending" | "error" | "idle",
      error: preservedLocal
        ? null
        : cleared.ok
          ? null
          : cleared.error ?? "本机没能记下这次清除，刷新后这份旧草稿可能重新出现",
    };
    if (isOwnerCurrent) setDraftRemovalState(key, removalState.status, removalState.error);
    else ownerBook.removalStates = { ...ownerBook.removalStates, [key]: removalState };
    if (cleared.ok && !preservedLocal) scheduleDraftSave();
  }

  /**
   * 07：登记「这次板面变更成功后要清这个键的草稿」。
   *
   * 触发方（完成编辑 / 删除卡片 / 删除所选）在这里只登记：
   * 不删内存候选、不写 cleared 依据、不排草稿请求 —— 板面变更还在影响确认里、
   * 保存还没成功的时候，草稿候选与恢复来源必须原样留着。
   * 真正的清除由 `saveNow` 在「回执对应当前候选且没有任何更新候选」时按登记版本执行。
   */
  function requestDraftClear(key: string): void {
    const ownerBoardId = draftBoardOf(key);
    const cardId = cardIdFromDraftKey(key);
    /**
     * #46（第八轮，第 2/3 项）：登记同时冻结三份事实 ——
     * 1) 本页写入代次（登记后用户又输入新版本 → 本登记作废，既有守卫）；
     * 2) 这次正式编辑期望落库的卡片形态（撤销 / 替换后对不上 → 不许清）；
     * 3) 本机恢复记录的身份（版本 + 内容指纹；另一标签页已更新 → 保留新记录）。
     */
    pendingDraftClears.set(key, {
      version: draftKeySeq.get(key) ?? 0,
      boardId: ownerBoardId,
      cardId,
      expectation: draftClearExpectationFor(cardId, ownerBoardId),
      localVersion: cardId ? localDraftIdentityOf(cardId).version : null,
      localFingerprint: cardId ? localDraftIdentityOf(cardId).fingerprint : null,
      stale: false,
      /**
       * 登记时板面仍与服务器一致（没有未保存候选）= 组件的 patch 还没有被 commit：
       * 紧跟这次登记的那次提交才是它对应的正式结果。真实接线里 commit 先于
       * requestDraftClear（登记时已有未保存候选），不会误判。
       */
      adoptNextCommit: boardLocalRev === boardCleanRev,
    });
    markDraftClearRegistered(key);
    syncPendingDraftClearKeys();
  }

  /**
   * #46（第七轮）：正式保存成功后执行**这次保存自己认领的**待清除登记。
   *
   * 缺陷：清除只在「保存回执到达时当前板面就是原板」的分支里执行；B 的正式保存还在等待时
   * 用户切到 A，B 的成功回执带着正式内容回来了，B 的旧草稿却没被清掉。
   * 正确口径：前台与后台成功回执都走这一套判断 ——
   * - 只处理**这次保存发起时冻结的**登记（之后才登记的属于下一次保存）；
   * - 只处理原板面的草稿（entry.boardId === attempt.boardId）；
   * - 版本守卫：登记之后又输入了更新版本 → 这次登记作废，保留新草稿；
   * - 清除本身按原板面记账（不在当前板面的会写进原板自己的草稿簿子）。
   */
  function applyDraftClearsForSave(attempt: SaveAttempt, savedState?: BoardState | null): void {
    const owner = attempt.boardId;
    if (attempt.pendingDraftClears.size === 0) return;
    const ownerBook = draftBookFor(owner);
    const isOwnerCurrent = boardId.value === owner;
    /**
     * 回执里的板面形态是「这次正式编辑真的落库」的唯一证明。
     * 回执没有带 state 时退回到这次请求自己的候选快照（服务端接受了这次写入这一事实
     * 仍然成立，但撤销后的候选与登记期望对不上，所以同样不会误清）。
     */
    const formalState = savedState ?? attempt.snapshot ?? null;
    const expectationMatches = (entry: PendingDraftClearEntry): boolean => {
      if (!entry.cardId) return true;
      // 撤销 / 替换过的登记已失效：等用户重做让形态再次对上才会解除 stale
      if (entry.stale) return false;
      if (entry.expectation.kind === "unknown") return true;
      if (!formalState) return false;
      const card =
        (formalState.cards ?? []).find((item) => item.id === entry.cardId && !item.deleted) ?? null;
      if (entry.expectation.kind === "deleted") return card === null;
      if (!card) return false;
      return formalCardSignature(card) === entry.expectation.signature;
    };
    for (const [key, entry] of attempt.pendingDraftClears) {
      if (entry.boardId !== owner) continue;
      // 这次登记是否仍然有效：当前登记的版本 / 期望必须与冻结时一致
      const registered = pendingDraftClears.get(key);
      if (!registered || registered.version !== entry.version || registered.boardId !== owner) {
        continue;
      }
      const keySeq = isOwnerCurrent ? draftKeySeq.get(key) ?? 0 : ownerBook.keySeq.get(key) ?? 0;
      const hasContent = isOwnerCurrent
        ? Object.prototype.hasOwnProperty.call(drafts.value, key)
        : Object.prototype.hasOwnProperty.call(ownerBook.drafts, key);
      /**
       * 用户在这份回执到达前又输入了更新版本：旧草稿已经变成新草稿的来源，
       * 这次清除作废（保留新草稿），只撤掉登记。
       */
      if (hasContent && keySeq !== entry.version) {
        pendingDraftClears.delete(key);
        continue;
      }
      /**
       * #46（第八轮，第 3 项）：回执必须证明这次编辑 / 删除真的落库。
       * 只有「保存成功」这件事本身不能证明这张卡的编辑已生效 —— 完成编辑后立刻撤销，
       * 随后一次无关保存成功时，这里的期望形态对不上，草稿必须原样保留。
       */
      if (!expectationMatches(entry)) {
        continue;
      }
      pendingDraftClears.delete(key);
      clearDraft(key, entry.boardId, {
        expectLocal: { version: entry.localVersion, fingerprint: entry.localFingerprint },
      });
    }
    syncPendingDraftClearKeys();
  }

  /** 文字草稿：输入过程中保存，**不调用 QIO**，也不等于提交内容。 */
  function setDraft(key: string, text: string) {
    const conflict = draftConflicts.value[key];
    if (conflict && text === conflict.local) {
      // 打开编辑器/原样写入本机候选**不等于**做出选择（§12.1）：冲突保持可见，
      // 不清冲突、不排保存 —— 否则用户还没选，本机候选就被写上服务器了。
      lastDraftKey.value = key;
      return;
    }
    // #46：编辑发生在哪块板面，这份草稿就只属于哪块板面
    rememberDraftBoard(key);
    drafts.value = { ...drafts.value, [key]: text };
    lastDraftKey.value = key;
    draftKeySeq.set(key, ++draftSeq);
    /**
     * 这一版取代了这个键上任何还没确认的清除（§11.2）：
     * 旧版本的清除不许删掉后来新建的版本，所以先撤掉待同步删除，再写下新版记录。
     */
    if (pendingRemovals.delete(key)) setDraftRemovalState(key, "idle");
    // 这一版取代了「还没删成功的本机副本」：目标变了，不再重试那次删除
    pendingLocalRemovals.delete(key);
    /**
     * 未决冲突（收尾轮 05）：改一个字**不**清冲突 —— 服务器那份候选继续保留，
     * 这份新输入只是「本机候选」的新版本；用户仍然必须明确选择才落地。
     * （只有本来就没有冲突时才走清空，保持既有语义。）
     */
    if (!conflict) setDraftConflict(key, null);
    /**
     * 本机恢复副本：**同步**写（不等防抖、不等网络）。
     * 正常刷新/关闭时来不及等防抖也能把最后输入恢复出来（契约 §10.5）；
     * 只用于编辑恢复 —— 不提交、不发送、不扩大 QIO 可见范围。
     * 写入结果**必须留下来**（§11.3）：本机写失败时不能只在内存里假装存过了。
     */
    const cardId = cardIdFromDraftKey(key);
    if (cardId) {
      const written = writeCardLocalDraft(cardId, text, { boardId: boardId.value, seq: draftKeySeq.get(key) ?? 0 });
      setDraftLocalState(key, written);
      if (written.ok && typeof written.version === "number") draftLocalWrittenVersion.set(key, written.version);
      if (conflict) {
        // 冲突里的「本机候选」已经换成这份新输入：两份来源都还在，选择入口继续可操作
        setDraftConflict(key, { local: text, server: conflict.server });
      }
      if (conflict && written.ok) {
        // 清理守卫跟着记录的新版本走（版本号与内容身份依据一起更新）
        conflictVersions.set(key, written.version);
        conflictFingerprints.set(key, cardLocalDraftFingerprint(cardId));
      }
    }
    // 一有输入就进「保存中」：失败时才会被改成 error（绝不停在「已保存」）
    setDraftState(key, "saving");
    scheduleDraftSave();
  }

  /**
   * N6：卡片编辑的**完整未完成输入**（正文 + 适用附加字段，含空值）一次写入本机记录。
   *
   * 与 `setDraft` 走**同一套规则**（冲突保持、清除登记回收、代次推进、排一次保存），
   * 唯一差别是本机记录一次写下 text + meta —— 不新增第二写者。
   * 服务器草稿通道仍然只放正文（Record<string,string>），附加字段只落在本机恢复来源里。
   */
  function setCardDraftInput(cardId: string, input: CardDraftInput): void {
    const key = cardDraftKey(cardId);
    const text = input.text ?? "";
    const conflict = draftConflicts.value[key];
    if (conflict && text === conflict.local) {
      lastDraftKey.value = key;
      return;
    }
    rememberDraftBoard(key);
    drafts.value = { ...drafts.value, [key]: text };
    lastDraftKey.value = key;
    draftKeySeq.set(key, ++draftSeq);
    if (pendingRemovals.delete(key)) setDraftRemovalState(key, "idle");
    pendingLocalRemovals.delete(key);
    if (!conflict) setDraftConflict(key, null);
    const written = writeCardDraftInput(cardId, { text, ...(input.meta ? { meta: input.meta } : {}) }, {
      boardId: boardId.value,
      seq: draftKeySeq.get(key) ?? 0,
    });
    setDraftLocalState(key, written);
    if (written.ok && typeof written.version === "number") draftLocalWrittenVersion.set(key, written.version);
    if (conflict) {
      setDraftConflict(key, { local: text, server: conflict.server });
      if (written.ok) {
        conflictVersions.set(key, written.version);
        conflictFingerprints.set(key, cardLocalDraftFingerprint(cardId));
      }
    }
    setDraftState(key, "saving");
    scheduleDraftSave();
  }

  /**
   * 用户对「无法判定新旧」的冲突做出选择（§11.3）：两份都保留过，选了才继续。
   * - 用本机的：这份内容继续作为草稿，重新排一次保存；
   * - 用服务器上的：把它作为当前草稿内容，本机那份冲突记录清掉（服务器上已经有它）。
   * 两种选择都不提交板面、不调用 QIO。
   */
  function resolveDraftConflict(cardIdOrKey: string, choice: "local" | "server"): void {
    const cardId = cardIdFromDraftKey(cardIdOrKey) ?? cardIdOrKey;
    const key = cardDraftKey(cardId);
    const conflict = draftConflicts.value[key];
    if (!conflict) return;
    // 冲突登记时记下的本机记录版本：清理只作用于「已确认的对应版本」（§12.1/§12.4）
    const confirmedVersion = conflictVersions.get(key);
    setDraftConflict(key, null);
    if (choice === "local") {
      // 明确选本机：本机候选就是当前草稿，按用户的选择重新排一次保存
      drafts.value = { ...drafts.value, [key]: conflict.local };
      draftKeySeq.set(key, ++draftSeq);
      draftSavedKeySeq.delete(key);
      setDraftState(key, "saving");
      scheduleDraftSave();
      return;
    }
    // 明确选服务器：编辑内容跟随服务器那份；本机那份候选按已确认的版本清理
    drafts.value = { ...drafts.value, [key]: conflict.server };
    draftKeySeq.set(key, ++draftSeq);
    draftSavedKeySeq.set(key, draftKeySeq.get(key) ?? 0);
    setDraftState(key, "saved");
    /**
     * F2：用户的明确选择只证明「**登记冲突那一刻**那条记录」该删，
     * 不能证明现在磁盘上还是同一条 —— 所以清理必须带上当时的身份依据。
     * 正版本号用版本守卫；旧格式（无版本 / version 0）只能用内容指纹守卫，
     * 对不上（另一页面已经写了新稿）就保留新稿，绝不退化成按对象 id 裸删。
     */
    const identity = conflictFingerprints.has(key) ? conflictFingerprints.get(key) ?? null : cardLocalDraftFingerprint(cardId);
    if (typeof confirmedVersion === "number" && confirmedVersion > 0) {
      // 版本守卫：记录已被更晚的写入替换（如同浏览器的另一个页面）时不能删
      applyLocalRemovalResult(
        key,
        removeCardLocalDraftIfUnchanged(cardId, confirmedVersion, identity),
        confirmedVersion,
        "remove-local-copy",
        "version",
        identity,
      );
    } else {
      applyLocalRemovalResult(
        key,
        removeCardLocalDraftIfUnchanged(cardId, null, identity),
        null,
        "remove-local-copy",
        "fingerprint",
        identity,
      );
    }
  }

  /**
   * 消费「本机副本删除」的真实结果（13）：
   * - 删掉/本来就没有（ok）：清掉待处理决定；
   * - version-guard（另一份更新的记录仍在）：有意的保留，静默、不报错、不重试；
   * - storage-failure：真失败 —— 保留待处理决定 + 真实原因，等重试入口。
   */
  function applyLocalRemovalResult(
    key: string,
    result: ReturnType<typeof removeCardLocalDraft>,
    expectVersion: number | null,
    purpose: LocalRemovalPurpose = "remove-local-copy",
    guard?: LocalRemovalGuard,
    /**
     * F2：无版本（旧格式 / version 0）记录的**可验证身份依据**（登记删除决定时算出的那一条）。
     * 重试时只有当前记录仍与它一致才允许删除；对不上就保留新稿（version-guard，不算失败）。
     */
    expectFingerprint: string | null = null,
  ): void {
    const resolvedGuard: LocalRemovalGuard =
      guard ?? (typeof expectVersion === "number" && expectVersion > 0 ? "version" : expectFingerprint ? "fingerprint" : "object");
    if (result.ok || result.reason === "version-guard") {
      pendingLocalRemovals.delete(key);
      setDraftLocalState(key, { ok: true, error: null });
      return;
    }
    pendingLocalRemovals.set(key, { purpose, expectVersion, guard: resolvedGuard, expectFingerprint });
    setDraftLocalState(key, {
      ok: false,
      error: result.error ?? "这份本机副本没能删掉，暂时还留在本机",
    });
  }

  /**
   * 按登记的真实目的与守卫口径重试一次本机记录处理（R4）：
   * - remove-local-copy + absent：登记时本来就没有记录 → 现在仍然没有才算无事可做
   *   （与 removeCardLocalDraftIfUnchanged 同口径，绝不误删请求期间别的页面新建的记录）；
   * - remove-local-copy + version：只删那个确切版本；
   * - remove-local-copy + object：按对象删（旧格式记录没有版本可校验）；
   * - clear-draft 不走这里：整份草稿清除必须先幂等补写 cleared 依据（12 的既有保护）。
   */
  function retryLocalRemoval(
    cardId: string,
    entry: { expectVersion: number | null; guard: LocalRemovalGuard; expectFingerprint?: string | null },
  ): ReturnType<typeof removeCardLocalDraft> {
    if (entry.guard === "absent") return removeCardLocalDraftIfUnchanged(cardId, entry.expectVersion);
    /**
     * F2：**没有正版本号**的记录（旧格式 / version 0）一律走指纹守卫 ——
     * 只有当前记录仍与登记决定时那条一致才允许删除；证明不了就保留新稿。
     * 绝不允许退化成「按对象 id 裸删」（那正是重试误删另一页面新稿的根因）。
     */
    if (entry.guard === "fingerprint" || (entry.guard === "object" && entry.expectFingerprint)) {
      return removeCardLocalDraftIfUnchanged(cardId, entry.expectVersion, entry.expectFingerprint ?? null);
    }
    if (entry.guard === "object") {
      // 没有指纹、也没有正版本：登记时本来就没有可校验的依据 → 只允许「仍然没有记录」这一种情况
      return removeCardLocalDraftIfUnchanged(cardId, entry.expectVersion, null);
    }
    if (entry.guard === "version" && entry.expectVersion !== null) {
      return removeCardLocalDraftIfUnchanged(cardId, entry.expectVersion, entry.expectFingerprint ?? undefined);
    }
    return removeCardLocalDraftIfUnchanged(cardId, entry.expectVersion, null);
  }

  /**
   * F2：按「当前记录仍是登记时那一条」清理本机记录（正版本号 + 内容身份依据双守卫）。
   * 无版本 / version 0 的旧格式记录只靠指纹证明身份；证明不了就保留（不误删新稿）。
   */
  function applyIdentityRemoval(
    key: string,
    cardId: string,
    record: DraftRecord | null,
    purpose: LocalRemovalPurpose = "remove-local-copy",
  ): void {
    const fingerprint = localRecordFingerprint(record);
    const version = record && typeof record.version === "number" && record.version > 0 ? record.version : null;
    applyLocalRemovalResult(
      key,
      removeCardLocalDraftIfUnchanged(cardId, version, fingerprint),
      version,
      purpose,
      "fingerprint",
      fingerprint,
    );
  }

  function draftFor(key: string): string {
    return drafts.value[key] ?? "";
  }

  function scheduleDraftSave(): void {
    if (draftTimer) clearTimeout(draftTimer);
    draftTimer = setTimeout(() => {
      draftTimer = null;
      void flushDrafts();
    }, DRAFT_SAVE_DEBOUNCE_MS);
  }

  /**
   * 还有「没做完的草稿工作」：未保存的内容，或还没被服务器确认的清除（§11.2）。
   *
   * #46（第七轮）：**每块板面自己的**未保存内容都算 —— 切到 A 之后 B 的草稿还在
   * B 自己的簿子里等发送，不能因为「当前板面没有未保存内容」就把它永远留在队列里。
   */
  function hasDraftWork(): boolean {
    /**
     * C1：未决冲突键在等用户明确选择，不算「还有没做完的保存工作」——
     * 否则每 600ms 都会重发一次同样的冲突，界面永远停在「保存中」。
     */
    const unsavedWaitingForChoice = unsavedDraftKeys().every((key) => Boolean(draftConflicts.value[key]));
    if ((hasUnsavedDrafts() && !unsavedWaitingForChoice) || pendingRemovals.size > 0) return true;
    for (const [bookBoardId, book] of draftBooks) {
      if (bookBoardId === boardId.value) continue;
      const unsaved = Object.keys(book.drafts).filter(
        (key) => (book.keySeq.get(key) ?? 0) > (book.savedKeySeq.get(key) ?? 0),
      );
      const waitingForChoice = unsaved.every((key) => Boolean(book.conflicts[key]));
      if ((unsaved.length > 0 && !waitingForChoice) || book.removals.size > 0) return true;
    }
    return false;
  }

  /**
   * 某块板面此刻**可发送**的草稿工作（本轮第 5/6 项的唯一判据）。
   *
   * 关键：未决冲突键在等用户明确选择，不发送也不删除；只剩这种键的板面**没有可发送项**，
   * 队列必须跳过它继续处理后面的板面（而不是在同一块板面上反复空转）。
   */
  function draftWorkForBoard(ownerBoardId: string): {
    isCurrent: boolean;
    conflictKeys: Set<string>;
    keys: string[];
    removalEntries: [string, { cardId: string; version: number; boardId?: string }][];
  } {
    const isCurrent = boardId.value === ownerBoardId;
    const book = draftBookFor(ownerBoardId);
    const conflicts = isCurrent ? draftConflicts.value : book.conflicts;
    const conflictKeys = new Set<string>();
    for (const [key, value] of Object.entries(conflicts)) {
      if (value) conflictKeys.add(key);
    }
    const unsaved = isCurrent
      ? unsavedDraftKeys()
      : Object.keys(book.drafts).filter(
          (key) => (book.keySeq.get(key) ?? 0) > (book.savedKeySeq.get(key) ?? 0),
        );
    const failed = failedDraftVersionsByBoard.get(ownerBoardId);
    const seqOf = (key: string): number =>
      isCurrent ? draftKeySeq.get(key) ?? 0 : book.keySeq.get(key) ?? 0;
    if (failed) {
      // 有更新输入（代次前进）的键恢复可发送；失败的同一版本继续停住
      for (const [key, version] of [...failed]) {
        if (seqOf(key) !== version) failed.delete(key);
      }
      if (!failed.size) failedDraftVersionsByBoard.delete(ownerBoardId);
    }
    const keys = unsaved.filter(
      (key) =>
        !conflictKeys.has(key) &&
        !(failed && failed.has(key) && failed.get(key) === seqOf(key)),
    );
    const entries = isCurrent ? [...pendingRemovals] : [...book.removals];
    const removalEntries = entries.filter(([key]) => !conflictKeys.has(key));
    return { isCurrent, conflictKeys, keys, removalEntries };
  }
  function boardHasSendableDraftWork(ownerBoardId: string): boolean {
    const work = draftWorkForBoard(ownerBoardId);
    return work.keys.length > 0 || work.removalEntries.length > 0;
  }

  /**
   * 把未保存的草稿写回服务端（**只保存草稿**：不建卡、不提交板面、不调用 QIO）。
   *
   * 同一时刻只允许一个请求在飞：两个并发 PUT 会按返回顺序落库，先发出、后返回的
   * 旧内容会把新内容盖掉。一个请求结束后如果又有了新输入，就再存一轮（有上限）。
   * 失败**不自动重试**：内存内容与错误原因都留着，等用户点重试或下一次输入。
   *
   * 清除草稿同样是这里发出的（§11.2）：服务端草稿是**整份替换**保存的，
   * 所以「提交剩余集合」本身就完成了删除 —— 清空最后一份也要发出请求（此时 payload 是 `{}`）。
   * 服务器确认之前这份删除都留在 `pendingRemovals` 里，绝不算已同步。
   */
  async function flushDrafts(): Promise<void> {
    if (draftTimer) {
      clearTimeout(draftTimer);
      draftTimer = null;
    }
    /**
     * #46（第八轮，第 6 项）：同一时刻只有一个队列 runner。
     *
     * 重复进入只登记「这一轮结束后再来一次」（期间新输入 / 新清除不会丢），
     * 绝不在 `while (inFlight)` 里反复等待一份早已完成的 Promise；runner 的所有退出路径
     * 都在 finally 里清引用 —— 没有可发送项、同步退出、接口异常、部分成功都一样。
     */
    if (draftInFlight) {
      draftFlushAgain = true;
      try {
        await draftInFlight;
      } catch {
        // 上一轮的异常已经按板面 / 版本写进各自状态；这里只保证后来者能继续排队
      }
      return;
    }
    do {
      draftFlushAgain = false;
      const loop = drainDraftQueue();
      draftInFlight = loop;
      try {
        await loop;
      } catch {
        // 兜底：异常不吞掉真实状态（各板面的失败已在 drain 内部逐项记录）
      } finally {
        if (draftInFlight === loop) draftInFlight = null;
      }
    } while (draftFlushAgain);
  }

  /**
   * 真正排空草稿队列：每轮选一块**还有可发送项**的板面（当前板面优先），
   * 一块板面的失败 / 冲突只停住它自己，继续处理后面的板面（本轮第 5/6 项）。
   */
  async function drainDraftQueue(): Promise<void> {
    /**
     * #46（第七轮）：请求期间用户可能已经切板 —— 先把当前板面的草稿事实存回它自己的簿子，
     * 再按「每块板面自己的未保存内容」判断要不要发请求。
     */
    stashCurrentDraftBook();
    if (!hasDraftWork()) return;
    let lastError: string | null = null;
    let lastErrorBoardId: string | null = null;
    /**
     * 这一轮里**已经明确失败**的板面（同版本不再自动重发，等用户重试或输入新版）。
     */
    const stoppedBoards = new Set<string>();
    /**
     * C1：这一轮有没有停在「必须由用户决定」的状态上（同键冲突 / 删除没被确认）。
     * 有就不再做无意义的重发 —— 那只会反复产生同样的冲突，不会让事情往前一步。
     */
    let conflictStopped = false;
    {
      try {
        for (let round = 0; round < DRAFT_FLUSH_MAX_ROUNDS; round += 1) {
          if (!hasDraftWork()) return;
          /**
           * C1（F01 的根治点）：只上传**本次确实有未保存改动**的键 —— 逐键更新。
           *
           * 基线把内存里的整份草稿集合发上去当整集合替换：另一个页面的旧快照会把本页
           * 刚保存的新草稿删掉，也会把对方更新过的同一个键按「最后到达」静默覆盖。
           * 现在未出现在请求里的键 = **未修改**，服务端绝不因此删除它们。
           */
          /**
           * #46（第八轮，第 6 项）：**先判定「可发送」再选板面**。
           *
           * 旧实现把「还有未保存键」（包括等用户选择的冲突键）当成有待处理内容：
           * 一块只剩冲突的板面会被反复选出来、又因为冲突键被过滤而一项都发不出去 ——
           * 队列在同一块板面上无限空转（浏览器一度无法响应），后面的板面永远轮不到。
           * 现在只剩冲突的板面直接跳过，继续处理后面的板面。
           */
          const candidates: string[] = [];
          const currentBoard = boardId.value;
          if (
            !stoppedBoards.has(currentBoard) &&
            !draftRequestInFlightBoards.has(currentBoard) &&
            boardHasSendableDraftWork(currentBoard)
          ) {
            candidates.push(currentBoard);
          }
          for (const bookBoardId of draftBooks.keys()) {
            if (bookBoardId === currentBoard) continue;
            if (stoppedBoards.has(bookBoardId)) continue;
            if (draftRequestInFlightBoards.has(bookBoardId)) continue;
            if (boardHasSendableDraftWork(bookBoardId)) candidates.push(bookBoardId);
          }
          if (candidates.length === 0) break;
          const ownerBoardId = candidates[0];
          const isOwnerCurrent = ownerBoardId === boardId.value;
          const ownerBook = draftBookFor(ownerBoardId);
          const ownerWork = draftWorkForBoard(ownerBoardId);
          /**
           * 这块板面自己的未保存键 / 待清除键：当前板面读内存，别的板面读它自己的簿子。
           * 冲突键（等用户选择）两边都不上传。
           */
          const ownerConflictKeys = ownerWork.conflictKeys;
          const keys = ownerWork.keys;
          const ownerRemovalEntries = ownerWork.removalEntries;
          /**
           * #46（第七轮）：**发请求前冻结这次请求自己的数据** —— 板面、涉及的草稿键、
           * 对应版本与待删除记录。排队 / 切板 / 等在途请求期间，一律用这份快照，
           * 不再读「此刻的全局状态」（那可能已经是另一块板面的）。
           */
          const patchDrafts: Record<string, string> = {};
          for (const key of keys) {
            patchDrafts[key] = isOwnerCurrent
              ? drafts.value[key] ?? ""
              : ownerBook.drafts[key] ?? "";
          }
          const atSeq = draftSeq;
          // 这次请求**明确删除**的键（每条带自己登记的身份版本）
          const removalsAtRequest = new Map(
            ownerRemovalEntries.filter(([key]) => !ownerConflictKeys.has(key)),
          );
          const removedKeys = [...removalsAtRequest.keys()];
          /**
           * 逐键版本（C1）：没有安全基线（baseRev 与服务端当前 rev 一致）时，
           * 服务端只凭它判断「这次覆盖 / 删除是不是基于当前那一版」。
           *
           * #46（第七轮）：版本必须取**这块板面自己读到过的那一版**（ownerBook），
           * 不是全局表 —— 全局表可能刚被另一块板面的读取推进过。
           */
          const keyVersionsAtRequest: Record<string, number> = {};
          for (const key of [...keys, ...removedKeys]) {
            const version = ownerBook.keyVersions.get(key) ?? serverDraftKeyVersions.get(key);
            if (typeof version === "number" && version > 0) keyVersionsAtRequest[key] = version;
          }

          /**
           * 安全基线同样取这块板面自己的 rev：切到 B 读到 rev 2 之后回 A 保存，
           * 绝不能带 baseRev: 2（那会让服务端把这次写入当成「基于 A 第 2 版」，
           * 静默覆盖另一窗口刚写进 A 的内容）。
           */
          const baseRevAtRequest = ownerBook.serverRev;
          /** 这次请求的服务端回执（只有它才能证明「哪些键真的保存 / 删除成功」） */
          let receiptsAtRequest: Awaited<ReturnType<typeof api.saveDrafts>> | null = null;
          // 各键此刻本机记录的版本：在飞回执清理本地副本必须按记录版本校验（§12.2）。
          // 记账口径与 removeCardLocalDraftIfUnchanged 一致：有记录取 version（旧格式记 0），没有记录为 null。
          const localVersionsAtRequest = new Map<string, number | null>();
          /**
           * 请求发出时本机记录的**完整快照**（版本 + 内容身份指纹 + 正文）。
           *
           * F2（独立复核发现的真实缺口）：只记版本不够 —— 如果本机记录里的内容
           * **不是**这次上传给服务器的内容（冲突里选了服务器版、或记录已被同一浏览器
           * 另一个页面换成新稿），服务器并没有收到这条记录，按「服务器已经有这一版」删它
           * 就会把另一页面还没上传的新稿删掉。正文 + 指纹一起才是「这条记录真的上去了」的证明。
           */
          const localSnapshotsAtRequest = new Map<
            string,
            { version: number | null; fingerprint: string | null; text: string; hasMeta: boolean } | null
          >();
          for (const key of keys) {
            /**
             * #46（第七轮）：状态只写**这次请求所属板面** —— 原板不是当前板面时写它自己的簿子，
             * 绝不把「保存中」状态加到正在显示的另一块板面上。
             */
            const seqForState = isOwnerCurrent ? draftKeySeq.get(key) ?? 0 : ownerBook.keySeq.get(key) ?? 0;
            if (seqForState <= atSeq) {
              if (isOwnerCurrent) setDraftState(key, "saving");
              else ownerBook.states = { ...ownerBook.states, [key]: { status: "saving", error: null } };
            }
            const cardId = cardIdFromDraftKey(key);
            if (cardId) {
              const record = readCardLocalDraft(cardId);
              const version = record ? (typeof record.version === "number" ? record.version : 0) : null;
              localVersionsAtRequest.set(key, version);
              localSnapshotsAtRequest.set(
                key,
                record
                  ? {
                      version,
                      fingerprint: localRecordFingerprint(record),
                      text: record.text ?? "",
                      // N6：带附加字段快照的记录不是冗余副本，成功回执不许删它（见 recordCarriesLocalMeta）
                      hasMeta: recordCarriesLocalMeta(record),
                    }
                  : null,
              );
            }
          }
          for (const key of removalsAtRequest.keys()) {
            if (isOwnerCurrent) setDraftRemovalState(key, "pending");
            else {
              ownerBook.removalStates = {
                ...ownerBook.removalStates,
                [key]: { status: "pending", error: null },
              };
            }
          }
          draftRequestInFlightBoards.add(ownerBoardId);

          try {
            receiptsAtRequest = await api.saveDrafts(ownerBoardId, patchDrafts, {
              removed: removedKeys,
              baseRev: baseRevAtRequest,
              keyVersions: keyVersionsAtRequest,
            });
            lastError = null;
          } catch (err) {
            lastError = (err as Error).message || "原因未知";
            const ownerNowForError = boardId.value === ownerBoardId;
            for (const key of keys) {
              const keySeq = ownerNowForError ? draftKeySeq.get(key) ?? 0 : ownerBook.keySeq.get(key) ?? 0;
              // 期间又改了内容：它属于下一轮，不要标成这次的失败（状态留给下一轮）
              if (ownerNowForError && isStaleReceipt(atSeq, keySeq)) continue;
              if (ownerNowForError) setDraftState(key, "error", lastError);
              else ownerBook.states = { ...ownerBook.states, [key]: { status: "error", error: lastError } };
              // 记住失败时的版本：同一版本不再自动重发（等用户重试 / 输入新版）
              {
                const failedMap =
                  failedDraftVersionsByBoard.get(ownerBoardId) ?? new Map<string, number>();
                failedMap.set(key, keySeq);
                failedDraftVersionsByBoard.set(ownerBoardId, failedMap);
              }
            }
            for (const [key, entry] of removalsAtRequest) {
              // 已经被新版本取代的清除不属于这次请求
              const registeredRemoval = ownerNowForError
                ? pendingRemovals.get(key)
                : ownerBook.removals.get(key);
              if (registeredRemoval?.version !== entry.version) continue;
              if (ownerNowForError) setDraftRemovalState(key, "error", lastError);
              else {
                ownerBook.removalStates = {
                  ...ownerBook.removalStates,
                  [key]: { status: "error", error: lastError },
                };
              }
            }
            /**
             * 只有「这次请求期间又改过」的更新版本才自动再试一次（有界）；
             * 同一个版本失败就**停下来**：明确显示原因与重试入口，等用户点重试或下一次输入。
             * 这样既不会把新版本一起吞掉，也不会无界重试、更不会假装成功。
             */
            /**
             * 只有「这次请求期间又改过」的更新版本才自动再试一次（有界）。
             * #46（第七轮）：原板不是当前板面时按**它自己的**版本记账判断，
             * 不能拿当前板面的草稿（另一块板的）来决定要不要重试。
             */
            const ownerIsCurrentNow = boardId.value === ownerBoardId;
            const ownerHasNewerUnsaved = ownerIsCurrentNow
              ? hasNewerUnsaved(atSeq)
              : Object.keys(ownerBook.drafts).some((key) => {
                  const seq = ownerBook.keySeq.get(key) ?? 0;
                  return seq > atSeq && seq > (ownerBook.savedKeySeq.get(key) ?? 0);
                });
            lastErrorBoardId = ownerBoardId;
            /**
             * #46（第八轮，第 5 项）：一次请求失败只停住**这块板面这个版本**。
             * 继续处理队列里其它板面可发送的草稿 —— 旧实现直接 break，后面板面的草稿
             * 会被永远留在「保存中」，直到用户再次输入（真实复现：A 503、B 一直保存中）。
             */
            if (!ownerHasNewerUnsaved) stoppedBoards.add(ownerBoardId);
            continue;
          } finally {
            draftRequestInFlightBoards.delete(ownerBoardId);
          }
          /**
           * C1：回执是**版本与确认**的唯一来源。
           * - rev / keyVersions 只增不减地吸收，供下一轮证明「这次写入基于哪一版」；
           * - conflicts 里的键服务器**没有**接受这次更新（它保留了自己那份）：两份文字都留下；
           * - cleared 只列出服务器**真的**清掉的键（本机副本能不能清理只依据它）。
           */
          /**
           * #46（第七轮）：回执只推进**这次请求所属板面**的版本事实。
           * 请求在飞期间用户可能已经切走：那时写进原板自己的簿子，当前板面一个字段都不动。
           */
          const receiptRev = Number(receiptsAtRequest?.rev);
          absorbDraftReceiptVersions(
            ownerBoardId,
            Number.isFinite(receiptRev) ? receiptRev : null,
            receiptsAtRequest?.keyVersions as Record<string, number> | undefined,
          );
          const conflictByKey = new Map<string, { key: string; local: string; server: string }>();
          for (const item of receiptsAtRequest?.conflicts ?? []) {
            if (item && typeof item.key === "string") {
              conflictByKey.set(item.key, { key: item.key, local: item.local ?? "", server: item.server ?? "" });
            }
          }
          const blockedRemovals = new Set(receiptsAtRequest?.blockedRemovals ?? []);
          const clearedSet = Array.isArray(receiptsAtRequest?.cleared)
            ? new Set(receiptsAtRequest?.cleared ?? [])
            : null;
          /**
           * #46（第七轮）：**回执处理前重新判定当前板面**。
           *
           * ownerNow 是请求发出时的快照；请求在飞期间用户可能已经切走 ——
           * 继续用它就会把原板的回执写进当前板面（或把原板的保存状态判错）。
           * 这里用回执到达这一刻的真实值。
           */
          const ownerNow = boardId.value === ownerBoardId;
          for (const key of keys) {
            /**
             * #46（第七轮）：回执只结算**这次请求所属板面**的键。
             * 请求在飞期间用户可能已经切走：那时内存里的 drafts / 状态是另一块板面的，
             * 写进去就是串板。切走了就写进原板自己的簿子。
             */
            const keySeq = ownerNow
              ? draftKeySeq.get(key) ?? 0
              : ownerBook.keySeq.get(key) ?? 0;
            /**
             * 请求在飞时用户又改了：这次返回不算数，留给下一轮。
             *
             * #46（第七轮）：**只对当前板面**用全局写入代次判断。别的板面的键在
             * 全局 draftKeySeq 里没有记录（0），拿它比会把正常回执误判成「已被更新」，
             * 于是那块板面的草稿永远停在未保存、被反复重发。
             */
            if (ownerNow && isStaleReceipt(atSeq, keySeq)) continue;
            const conflict = conflictByKey.get(key);
            if (conflict) {
              /**
               * C1 同键冲突：服务端**没有**覆盖它那份，本机这份也原样保留 ——
               * 两份都留下等用户明确选择（绝不静默挑一个，也绝不假装这次保存成功）。
               */
              const localText = conflict.local || (ownerNow ? drafts.value[key] ?? "" : ownerBook.drafts[key] ?? "");
              if (ownerNow) {
                setDraftConflict(key, { local: localText, server: conflict.server });
                setDraftState(key, "error", "服务器上这个键已经有另一份文字：两份都已保留，请选择保留哪一份");
              } else {
                ownerBook.conflicts = { ...ownerBook.conflicts, [key]: { local: localText, server: conflict.server } };
                ownerBook.states = {
                  ...ownerBook.states,
                  [key]: { status: "error", error: "服务器上这个键已经有另一份文字：两份都已保留，请选择保留哪一份" },
                };
              }
              conflictStopped = true;
              continue;
            }
            if (ownerNow) {
              draftSavedKeySeq.set(key, keySeq);
              setDraftState(key, "saved");
            } else {
              ownerBook.savedKeySeq.set(key, keySeq);
              ownerBook.states = { ...ownerBook.states, [key]: { status: "saved", error: null } };
            }
            failedDraftVersionsByBoard.get(ownerBoardId)?.delete(key);
            // 服务端已经拿到这一版：本机恢复副本按「当时那一版」清理（契约 §10.5 / §12.2）。
            // 版本校验（§12.2）：请求在飞期间被同一浏览器的**另一个页面**换成新版本的记录不许被这次回执删掉。
            const cardId = cardIdFromDraftKey(key);
            if (cardId) {
              const expectVersion = localVersionsAtRequest.get(key) ?? null;
              const snapshot = localSnapshotsAtRequest.get(key) ?? null;
              const uploaded = patchDrafts[key] ?? "";
              if (!snapshot || snapshot.hasMeta || snapshot.text !== uploaded) {
                /**
                 * F2：本机记录的内容**不是**这次上传的内容 —— 服务器并没有收到这条记录，
                 * 绝不能按「服务器已经有这一版」把它删掉（那会删掉另一页面刚写下的新稿）。
                 * 之前登记的删除决定也已经不作用于当前这条记录：保留记录、静默解除登记。
                 */
                if (pendingLocalRemovals.has(key)) {
                  pendingLocalRemovals.delete(key);
                  setDraftLocalState(key, { ok: true, error: null });
                }
              } else {
                applyLocalRemovalResult(
                  key,
                  removeCardLocalDraftIfUnchanged(cardId, snapshot.version, snapshot.fingerprint),
                  snapshot.version,
                  "remove-local-copy",
                  // 有正版本号按版本守卫；旧格式（0/null）只认内容指纹；都不可能退化成按对象裸删
                  snapshot.version !== null && snapshot.version > 0 ? "version" : "fingerprint",
                  snapshot.fingerprint,
                );
              }
            }
          }
          /**
           * 服务器确认了这次一并清掉的删除依据：
           * 只有**同一版本**才算确认 —— 用户在清除之后又编辑的新版本不能被旧清除删掉（§11.2）。
           */
          for (const [key, entry] of removalsAtRequest) {
            // 版本守卫：带计划版本时，服务器确认的版本可能与 pendingRemovals 里登记的不同，
            // 这时按「这次请求实际要清的版本」核对，避免把后来重建的记录误删。
            const registered = ownerNow ? pendingRemovals.get(key) : ownerBook.removals.get(key);
            if (registered && registered.version !== entry.version) continue;
            /**
             * C1：只有服务端**确认**清掉的键才允许往下走（清理本机副本、解除登记）。
             * 明确回执以 cleared 为准；没有 cleared 字段时退回「回执里的剩余集合已不含这个键」
             * 这一可核对证据 —— 绝不靠「请求发出去了」推断删除成功。
             */
            const blocked = blockedRemovals.has(key);
            const stillStored = Object.prototype.hasOwnProperty.call(receiptsAtRequest?.drafts ?? {}, key);
            /**
             * 第三轮返修 1：删除是幂等的 —— 服务端**本来就没有**这个键也是「已经清除」。
             * 旧实现只在回执没有 cleared 字段时才回退到「剩余集合不含该键」，于是新卡草稿
             * 从未上传过（立即刷新）时，removed 回执 cleared: [] 会被当成「服务器没确认删除」，
             * 三张卡都错误显示「草稿清除还没同步成功」。
             * 仍保有同一键（drafts 里还有它）或明确 blocked → 继续按失败 / 冲突流程处理。
             */
            const confirmed = !blocked && (Boolean(clearedSet?.has(key)) || !stillStored);
            if (blocked || !confirmed) {
              const serverText = (receiptsAtRequest?.drafts ?? {})[key] ?? "";
              const removalError =
                "服务器没有确认这次删除（它上面这份草稿可能已被另一处改过，或无法证明版本）：已保留服务器上的文字，请处理后再试";
              if (ownerNow) {
                if (blocked || serverText) setDraftConflict(key, { local: "", server: serverText });
                setDraftRemovalState(key, "error", removalError);
                setDraftState(key, "error", "这份草稿的删除还没有被服务器确认");
              } else {
                if (blocked || serverText) {
                  ownerBook.conflicts = { ...ownerBook.conflicts, [key]: { local: "", server: serverText } };
                }
                ownerBook.removalStates = {
                  ...ownerBook.removalStates,
                  [key]: { status: "error", error: removalError },
                };
                ownerBook.states = {
                  ...ownerBook.states,
                  [key]: { status: "error", error: "这份草稿的删除还没有被服务器确认" },
                };
              }
              conflictStopped = true;
              continue;
            }
            if (ownerNow) pendingRemovals.delete(key);
            else ownerBook.removals.delete(key);
            const pendingLocal = ownerNow
              ? pendingLocalRemovals.get(key)
              : ownerBook.localRemovals.get(key);
            if (pendingLocal && pendingLocal.purpose === "remove-local-copy") {
              /**
               * R4：这条待处理决定的目的是**删本机冗余副本**，不是整份草稿清除 ——
               * 绝不能在这里补写 cleared 依据，否则就等于替用户决定清掉整份草稿。
               * 只按版本删这份记录；version-guard（更新的那一版仍在）照样是「有意保留」。
               */
              applyLocalRemovalResult(
                key,
                retryLocalRemoval(entry.cardId, pendingLocal),
                pendingLocal.expectVersion,
                "remove-local-copy",
                pendingLocal.guard,
                pendingLocal.expectFingerprint ?? null,
              );
            } else if (pendingLocal) {
              /**
               * 12：本机清除保护还没写成 —— 先把 cleared 依据补写成功（幂等），
               * 而不是直接删记录：删除再失败一次，磁盘上仍是 kind=draft，重开就复活。
               */
              const protection = ensureCardLocalClear(entry.cardId, {
                boardId: ownerBoardId,
                seq: draftKeySeq.get(key) ?? 0,
                expectVersion: pendingLocal.expectVersion,
              });
              if (protection.reason === "version-guard") {
                // 12b：更晚的一版草稿（别的页面写的）优先，这次清除不再作用于它
                pendingLocalRemovals.delete(key);
                setDraftLocalState(key, { ok: true, error: null });
              } else if (protection.ok) {
                pendingLocalRemovals.delete(key);
                setDraftLocalState(key, { ok: true, error: null });
              } else {
                setDraftLocalState(key, {
                  ok: false,
                  error: protection.error ?? "本机没能记下这次清除，重开后这份旧稿可能重新出现",
                });
              }
            } else {
              applyLocalRemovalResult(key, removeCardLocalDraft(entry.cardId, entry.version), entry.version);
            }
            if (ownerNow) {
              setDraftRemovalState(key, "idle");
              setDraftState(key, "idle");
            } else {
              ownerBook.removalStates = { ...ownerBook.removalStates, [key]: { status: "idle", error: null } };
              ownerBook.states = { ...ownerBook.states, [key]: { status: "idle", error: null } };
            }
          }
          /**
           * C1：同键冲突 / 删除没被确认时停在明确状态上等用户决定，不再重发同样的请求 ——
           * 但只停**这个键**：冲突键已登记，下一轮的可发送判定会跳过它，
           * 同一块板面的其它键、以及后面的板面继续处理（本轮第 6 项）。
           */
          continue;
        }
      } finally {
        // runner 引用由 flushDrafts 的 finally 统一清理（这里不再直接置 null）
      }
    }
    /**
     * 请求结束后再看一眼：还有没保存的内容就必须**说清楚**（契约 §10.3）——
     * 要么继续安排下一次保存（真的会发出请求），要么明确显示未保存原因与重试入口。
     * 绝不留下「没有请求、没有计时、没有后续工作，却一直显示保存中」。
     *
     * #46（第八轮，第 5/6 项）：只给**刚失败的那块板面**补错误状态（别的板面的失败
     * 在各自请求的 catch 里已经写进它自己的簿子）；只剩冲突 / 已失败版本的板面不再
     * 自动重排，等用户重试或输入新版。还有真正可发送的工作时（例如轮次上限用尽）才续排。
     */
    const currentRemaining = draftWorkForBoard(boardId.value);
    if (lastError && lastErrorBoardId === boardId.value) {
      for (const key of currentRemaining.keys) setDraftState(key, "error", lastError);
      for (const [key] of currentRemaining.removalEntries) {
        if (draftRemovalStateFor(key).status === "pending") setDraftRemovalState(key, "error", lastError);
      }
    }
    const sendableLeft = [boardId.value, ...draftBooks.keys()].some(
      (id) => !stoppedBoards.has(id) && boardHasSendableDraftWork(id),
    );
    if (sendableLeft) {
      // 内容还在更新 / 轮次上限用尽：交给下一次防抖，不在这里空转
      scheduleDraftSave();
    }
  }

  /**
   * 用户点「重试」：只重写草稿，**不建卡、不提交板面、不调用 QIO**。
   * 不传 key 就重试所有还没保存成功的草稿与还没确认的清除。
   *
   * 重试要覆盖三件可能失败过的事（§11.2 / §11.3）：
   * 1. 服务器草稿保存；
   * 2. **本机恢复记录**的写入（之前只重发网络请求，本机那一路永远没被补上）；
   * 3. 待确认的清除（包括「内容已经清空、只剩清除」的情况）。
   */
  async function retryDraftSave(key?: string): Promise<void> {
    const keys = key ? [key] : unsavedDraftKeys();
    if (!key) {
      for (const item of pendingRemovals.keys()) if (!keys.includes(item)) keys.push(item);
    }
    /**
     * #46（第八轮，第 5 项）：用户明确点重试 = 解除「同一失败版本不自动重发」的停住标记，
     * 这些键（以及它们所属板面）立即重新进入可发送队列。
     */
    for (const item of [...keys, ...pendingLocalRemovals.keys()]) {
      const boardOfKey = draftBoardOf(item);
      const failedMap = failedDraftVersionsByBoard.get(boardOfKey);
      if (failedMap) failedMap.delete(item);
    }
    if (key) failedDraftVersionsByBoard.get(boardId.value)?.delete(key);
    /**
     * 本机副本删除失败过：这次先真的把它删掉（13）。
     * 删成功的键在本轮**不再**被下面的「本机写入」补写回去 —— 用户已经明确放弃这份副本，
     * 重建它等于把刚处理完的决定又撤销了。
     */
    const localRemovalRetries = key ? [key] : [...pendingLocalRemovals.keys()];
    const removedLocalNow = new Set<string>();
    for (const item of localRemovalRetries) {
      const pendingLocal = pendingLocalRemovals.get(item);
      if (!pendingLocal) continue;
      const retryCardId = cardIdFromDraftKey(item);
      if (!retryCardId) continue;
      /**
       * R4：按**用户决定的真实目的**分派重试，绝不把「删本机冗余副本」做成「整份草稿清除」。
       * - remove-local-copy：只按版本删掉这份本机记录（成功或 version-guard 都算处理完），
       *   不写 cleared 依据 —— 写下去就等于替用户决定清掉整份草稿，重开后服务器稿会被删掉；
       * - clear-draft：整份草稿清除，重试必须先幂等补写 cleared 依据（12 的既有保护）。
       */
      if (pendingLocal.purpose === "remove-local-copy") {
        // F2：重试必须按登记时的**身份依据**（版本 + 内容指纹）复核，不能裸按对象 id 删
        const removal = retryLocalRemoval(retryCardId, pendingLocal);
        applyLocalRemovalResult(
          item,
          removal,
          pendingLocal.expectVersion,
          "remove-local-copy",
          pendingLocal.guard,
          pendingLocal.expectFingerprint ?? null,
        );
        // 删成功、或被版本守卫有意保留：本轮都不再把本机副本写回去
        if (removal.ok || removal.reason === "version-guard") removedLocalNow.add(item);
        continue;
      }
      /**
       * 12（独立复核发现的反例）：本机清除保护写失败、而服务器清除已经确认时，
       * 重试**必须先把本机那份 cleared 依据补写成功**（幂等），而不是只尝试删记录 ——
       * 删除再失败一次，磁盘上留着的仍是 kind=draft 的旧稿，重开后它会重新取得
       * 恢复与上传权限（旧稿复活）。补写成功后保留这份依据（它就是「已确认清除」的事实），
       * 由后续正常的服务器清除流程按版本清理。
       */
      const expectVersion = pendingLocal.expectVersion;
      const protection = ensureCardLocalClear(retryCardId, {
        boardId: boardId.value,
        seq: draftKeySeq.get(item) ?? 0,
        expectVersion,
      });
      if (protection.reason === "version-guard") {
        /**
         * 12b（独立复核）：磁盘上已经是另一个页面写下的**更新**一版草稿 ——
         * 这次清除的目的（清掉自己那一版旧稿）已经不存在，也不该动更新的那一份。
         * 静默解除登记，不写、不删，界面不报失败。
         */
        pendingLocalRemovals.delete(item);
        pendingRemovals.delete(item);
        setDraftLocalState(item, { ok: true, error: null });
        setDraftRemovalState(item, "idle");
        continue;
      }
      if (!protection.ok) {
        setDraftLocalState(item, {
          ok: false,
          error: protection.error ?? "本机没能记下这次清除，重开后这份旧稿可能重新出现",
        });
        continue;
      }
      const committed = protection.committedVersion ?? protection.version;
      pendingLocalRemovals.delete(item);
      removedLocalNow.add(item);
      setDraftLocalState(item, { ok: true, error: null });
      if (pendingRemovals.has(item)) {
        // 网络那一路还没确认：把待同步清除的版本对齐到真实落盘的这一版
        pendingRemovals.set(item, { cardId: retryCardId, version: committed });
      }
    }
    for (const item of keys) {
      if (draftStateFor(item).status === "error") setDraftState(item, "saving");
      const cardId = cardIdFromDraftKey(item);
      if (!cardId) continue;
      // 本机那一路之前失败过：这次连本机一起重写
      if (
        !removedLocalNow.has(item) &&
        !draftLocalStateFor(item).ok &&
        Object.prototype.hasOwnProperty.call(drafts.value, item)
      ) {
        /**
         * F2 同类保护（写入方向）：磁盘上已经是**另一个页面写下的更新记录**时，
         * 这次补写会把它覆盖掉 —— 只在我们能证明「它比本页最后写下的版本更新」时保留它。
         */
        const currentRecord = readCardLocalDraft(cardId);
        const currentVersion =
          currentRecord && typeof currentRecord.version === "number" ? currentRecord.version : null;
        const ourVersion = draftLocalWrittenVersion.get(item);
        const foreignNewer =
          currentVersion !== null && ourVersion !== undefined && currentVersion > ourVersion;
        if (foreignNewer) {
          setDraftLocalState(item, { ok: true, error: null });
          continue;
        }
        const written = writeCardLocalDraft(cardId, drafts.value[item] ?? "", {
          boardId: boardId.value,
          seq: draftKeySeq.get(item) ?? 0,
        });
        setDraftLocalState(item, written);
        if (written.ok && typeof written.version === "number") draftLocalWrittenVersion.set(item, written.version);
      }
      /**
       * 清除失败过（12）：重试必须**先重建本机清除保护**，再发网络清除。
       * 只重发网络的话，本机那条 cleared 依据始终没写进去 —— 网络请求在飞期间重开，
       * 磁盘上的旧稿会再次取得恢复与上传权限。
       * ensureCardLocalClear 幂等：磁盘上已经是 cleared 时不新写、不推进版本
       * （否则登记的确认版本会被换掉，清理反而删不掉）。
       */
      if (pendingRemovals.has(item) && draftRemovalStateFor(item).status === "error") {
        const retryCardId = cardIdFromDraftKey(item);
        if (retryCardId && !hasCardLocalClear(retryCardId)) {
          const protection = ensureCardLocalClear(retryCardId, {
            boardId: boardId.value,
            seq: draftKeySeq.get(item) ?? 0,
          });
          if (protection.ok) {
            const committed = protection.committedVersion ?? protection.version;
            pendingRemovals.set(item, { cardId: retryCardId, version: committed });
            setDraftLocalState(item, { ok: true, error: null });
            setDraftRemovalState(item, "pending");
          } else {
            setDraftLocalState(item, { ok: false, error: protection.error ?? "本机没能记下这次清除" });
            setDraftRemovalState(item, "error", protection.error ?? "本机没能记下这次清除，刷新后这份旧草稿可能重新出现");
          }
        } else if (retryCardId) {
          setDraftRemovalState(item, "pending");
        }
      }
    }
    await flushDrafts();
  }

  /** 暂存板面（切走后留在簿子里）是否还有阻止安全退出的草稿工作；返回可读原因。 */
  function stashedDraftQuitBlock(ownerBoardId: string, book: DraftBoardBook): string | null {
    const conflictKey = Object.keys(book.conflicts).find((key) => Boolean(book.conflicts[key]));
    if (conflictKey) {
      return `互动板（${ownerBoardId}）还有等待你选择的草稿冲突，处理后才安全退出`;
    }
    for (const state of Object.values(book.states)) {
      if (state.status === "error") {
        return `互动板（${ownerBoardId}）草稿没有保存成功：${state.error ?? "原因未知"}`;
      }
    }
    for (const state of Object.values(book.removalStates)) {
      if (state.status === "error") {
        return `互动板（${ownerBoardId}）草稿删除还没有同步成功：${state.error ?? "原因未知"}`;
      }
    }
    const unsaved = Object.keys(book.drafts).filter(
      (key) => (book.keySeq.get(key) ?? 0) > (book.savedKeySeq.get(key) ?? 0),
    );
    if (unsaved.length > 0) {
      return `互动板（${ownerBoardId}）还有未保存的草稿（${unsaved[0]}）`;
    }
    if (book.removals.size > 0) {
      const key = [...book.removals.keys()][0] ?? "";
      return `互动板（${ownerBoardId}）还有未确认的草稿删除（${key}）`;
    }
    if (book.localRemovals.size > 0) {
      const key = [...book.localRemovals.keys()][0] ?? "";
      return book.localStates[key]?.error ?? `互动板（${ownerBoardId}）还有本机草稿删除没有完成`;
    }
    return null;
  }

  /** 当前板面是否还有阻止安全退出的草稿工作；返回可读原因。 */
  function currentDraftQuitBlock(): string | null {
    const conflictKey = Object.keys(draftConflicts.value).find((key) => Boolean(draftConflicts.value[key]));
    if (conflictKey) return "互动板还有等待你选择的草稿冲突，处理后才安全退出";
    for (const state of Object.values(draftStates.value)) {
      if (state.status === "error") {
        return `互动板草稿没有保存成功：${state.error ?? "原因未知"}`;
      }
    }
    for (const state of Object.values(draftRemovalStates.value)) {
      if (state.status === "error") {
        return `互动板草稿删除还没有同步成功：${state.error ?? "原因未知"}`;
      }
    }
    const unsaved = unsavedDraftKeys();
    if (unsaved.length > 0) return `互动板还有未保存的草稿（${unsaved[0]}）`;
    if (pendingRemovals.size > 0) {
      const key = [...pendingRemovals.keys()][0] ?? "";
      return draftRemovalStates.value[key]?.error ?? "互动板还有未确认的草稿删除";
    }
    if (pendingLocalRemovals.size > 0) {
      const key = [...pendingLocalRemovals.keys()][0] ?? "";
      return draftLocalStates.value[key]?.error ?? "互动板还有本机草稿删除没有完成";
    }
    return null;
  }

  /** 退出准备时检查所有板面（含切走后暂存的板面）是否还有未保存的草稿工作。 */
  function draftQuitBlockReason(): string | null {
    stashCurrentDraftBook();
    const current = currentDraftQuitBlock();
    if (current) return current;
    for (const [ownerBoardId, book] of draftBooks) {
      if (ownerBoardId === boardId.value) continue;
      const block = stashedDraftQuitBlock(ownerBoardId, book);
      if (block) return block;
    }
    return null;
  }

  /** 等待当前草稿 runner 真正结束（不是只等某一份 Promise 就假设队列已清空）。 */
  async function waitForDraftRunner(): Promise<void> {
    while (draftInFlight) {
      try {
        await draftInFlight;
      } catch {
        // 各板面的失败已由 drain 写入状态；这里只负责等它结束
      }
    }
  }

  /**
   * 退出前的互动板草稿准备：立即排空防抖、等待在途保存，并核对**实际保存结果**。
   *
   * - 防抖中的最后输入与草稿删除都通过既有 flushDrafts 立刻发出；
   * - 在途保存会被等待（包括重复进入队列的 runner），不靠 Promise 完成就假定成功；
   * - 任何失败 / 未决冲突 / 未确认删除 / 未完成本机删除都返回可读原因，阻止退出；
   * - `retry: true` 只在用户明确「重试退出」时使用：解除同一失败版本的停住标记，
   *   真正重发失败草稿 / 删除，而不是空转一次就再次失败。
   */
  async function prepareDraftsForQuit(
    options: { retry?: boolean } = {},
  ): Promise<{ ok: boolean; detail?: string }> {
    if (options.retry) {
      // retryDraftSave 本身会重写本机副本、解除失败标记并等待一次 flushDrafts。
      await retryDraftSave();
    }
    for (let round = 0; round < 4; round += 1) {
      await waitForDraftRunner();
      await flushDrafts();
      await waitForDraftRunner();
      const blocked = draftQuitBlockReason();
      if (blocked) return { ok: false, detail: blocked };
      if (!hasDraftWork()) return { ok: true };
    }
    return { ok: false, detail: draftQuitBlockReason() ?? "互动板草稿还没有全部保存成功" };
  }

  /** 退出准备时等待所有在途板面保存（当前/暂存板面）真正落定；返回是否在时限内结束。 */
  async function waitForBoardSavesForQuit(
    timeoutMs: number = QUIT_BOARD_SAVE_WAIT_MS,
  ): Promise<boolean> {
    const deadline = Date.now() + timeoutMs;
    while (saveInFlightByBoard.size > 0) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) return false;
      const pending = [...saveInFlightByBoard.values()].map((flight) =>
        flight.done.catch(() => undefined),
      );
      let timer: ReturnType<typeof setTimeout> | null = null;
      const finished = await Promise.race([
        Promise.all(pending).then(() => true),
        new Promise<boolean>((resolve) => {
          timer = setTimeout(() => resolve(false), remaining);
        }),
      ]);
      if (timer) clearTimeout(timer);
      if (!finished) return false;
    }
    return true;
  }

  function cancelCurrentBoardSaveTimer(): void {
    if (!saveTimer) return;
    clearTimeout(saveTimer);
    saveTimer = null;
    scheduledSaveBoardId = "";
  }

  /** 不能靠现有 saveNow 自动完成的阻断（读取失败 / 正文冲突 / 删除冲突 / 影响确认未决）。 */
  function currentBoardQuitBlocker(): string | null {
    if (boardEditBlockedReason.value !== null) return boardEditBlockedReason.value;
    if (Object.keys(boardContentConflicts.value).length > 0) {
      return (
        saveError.value || "互动板正文还有等待你选择的冲突，请选择保留哪一份后再退出"
      );
    }
    if (Object.keys(boardRemovalConflicts.value).length > 0) {
      return saveError.value || "互动板删除还有等待你选择的冲突，请选择后再退出";
    }
    if (pendingImpact.value) {
      return (
        pendingImpact.value.note ||
        "互动板这次改动需要先确认影响范围（可能暂停正在执行的任务），暂不能退出"
      );
    }
    return null;
  }

  /** 一次保存尝试后仍不能算「已保存」的明确失败原因（不含只剩 dirty 的下一轮候选）。 */
  function currentBoardQuitFailure(): string | null {
    const blocker = currentBoardQuitBlocker();
    if (blocker) return blocker;
    if (impactCheckError.value) return impactCheckError.value;
    const plan = recoveryPlanFor(boardId.value);
    if (plan) {
      return plan.reason
        ? `互动板保存遇到冲突，正在等待恢复：${plan.reason}`
        : "互动板保存遇到冲突，还在等待恢复完成，暂不能退出";
    }
    if (saveStatus.value === "error") {
      return saveError.value || "互动板改动没有保存成功，暂不能退出";
    }
    if (dirty.value && !board.value) {
      return "互动板还没有加载完成，未保存的改动暂时不能落盘";
    }
    return null;
  }

  /**
   * 暂存板面（切走后留在 boardSaveSessions 里的其它板面）：
   * 不静默丢弃、不偷切当前板面；不能安全在后台保存就明确拒绝并提示先切回。
   */
  function stashedBoardQuitFailure(): string | null {
    for (const [ownerBoardId, session] of boardSaveSessions) {
      if (ownerBoardId === boardId.value) continue;
      if (session.pendingImpact) {
        return `另一块板面（${ownerBoardId}）还有待确认的影响说明，请先切回该板面完成保存后再退出`;
      }
      if (session.impactCheckError) {
        return `另一块板面（${ownerBoardId}）保存前检查失败：${session.impactCheckError}；请先切回处理后再退出`;
      }
      if (Object.keys(session.boardContentConflicts).length > 0) {
        return `另一块板面（${ownerBoardId}）还有等待选择的正文冲突，请先切回处理后再退出`;
      }
      if (Object.keys(session.boardRemovalConflicts).length > 0) {
        return `另一块板面（${ownerBoardId}）还有等待选择的删除冲突，请先切回处理后再退出`;
      }
      if (recoveryPlanFor(ownerBoardId)) {
        return `另一块板面（${ownerBoardId}）的保存还在等待恢复，请先切回处理后再退出`;
      }
      if (session.saveStatus === "error") {
        return `另一块板面（${ownerBoardId}）保存失败：${session.saveError ?? "原因未知"}；请先切回该板面完成保存后再退出`;
      }
      if (session.dirty) {
        return `另一块板面（${ownerBoardId}）还有未保存的改动，请先切回该板面完成保存后再退出`;
      }
    }
    return null;
  }

  /**
   * 退出前的互动板正文/结构保存准备：复用现有 saveNow（影响确认 / 冲突处理 / 版本校验 /
   * 暂存会话 / 在途记录），不新建第二套保存。
   *
   * - 先清掉当前板面的防抖 saveTimer；dirty 或上次失败时调用 saveNow()；
   * - 等待所有在途保存真正落定；保存期间候选更新导致 dirty 仍为 true 时，
   *   清掉重排的防抖再存一轮（有界），直到 dirty=false 或明确失败；
   * - 失败不吞：dirty 仍为 true / saveStatus error / 冲突未选 / 影响确认未决 / 恢复未完成
   *   都返回可读原因；
   * - 暂存的其他板面不切板偷存：有未保存工作时拒绝退出并保留其本机候选记录。
   */
  async function prepareBoardForQuit(): Promise<{ ok: boolean; detail?: string }> {
    cancelCurrentBoardSaveTimer();
    for (let round = 0; round < QUIT_BOARD_SAVE_MAX_ROUNDS; round += 1) {
      if (!(await waitForBoardSavesForQuit())) {
        return { ok: false, detail: "等待互动板在途保存完成超时，暂时不能退出" };
      }
      const blocker = currentBoardQuitBlocker();
      if (blocker) return { ok: false, detail: blocker };
      cancelCurrentBoardSaveTimer();
      if (dirty.value || saveStatus.value === "error") {
        if (!board.value) {
          return {
            ok: false,
            detail: currentBoardQuitFailure() ?? "互动板还没有加载完成，暂时不能退出",
          };
        }
        try {
          let saveFailure: unknown = null;
          // 不直接 await saveNow：保存请求本身卡住时也要受等待上限约束，不能无限冻结退出。
          const savePromise = saveNow().catch((err) => {
            saveFailure = err;
          });
          if (!(await waitForBoardSavesForQuit())) {
            return { ok: false, detail: "等待互动板保存完成超时，暂时不能退出" };
          }
          await savePromise;
          if (saveFailure) {
            return {
              ok: false,
              detail: "互动板保存请求异常：" + ((saveFailure as Error)?.message || "原因未知"),
            };
          }
        } catch (err) {
          return {
            ok: false,
            detail: "互动板保存请求异常：" + ((err as Error)?.message || "原因未知"),
          };
        }
      }
      if (!(await waitForBoardSavesForQuit())) {
        return { ok: false, detail: "等待互动板保存完成超时，暂时不能退出" };
      }
      const failure = currentBoardQuitFailure();
      if (failure) return { ok: false, detail: failure };
      if (dirty.value || saveTimer || saveInFlightFor(boardId.value)) {
        // 保存期间候选又更新（或现有机制已排下一轮）：清掉防抖，立刻再存最新一轮。
        continue;
      }
      const stashed = stashedBoardQuitFailure();
      if (stashed) return { ok: false, detail: stashed };
      return { ok: true };
    }
    const failed = currentBoardQuitFailure();
    if (failed) return { ok: false, detail: failed };
    const stashed = stashedBoardQuitFailure();
    if (stashed) return { ok: false, detail: stashed };
    return { ok: false, detail: "互动板改动保存没有收敛，暂时不能退出" };
  }

  /** 草稿保存的整体状态（错误 > 保存中 > 已保存 > 空闲），给整体性提示用 */
  const draftSaveStatus = computed<DraftSaveState>(() => {
    const states = Object.values(draftStates.value).map((item) => item.status);
    if (states.includes("error")) return "error";
    if (states.includes("saving")) return "saving";
    if (states.includes("saved")) return "saved";
    return "idle";
  });
  /** 最近一次草稿保存失败的原因（没有失败时为 null） */
  const draftSaveError = computed<string | null>(() => {
    const failed = Object.values(draftStates.value).find((item) => item.status === "error");
    return failed?.error ?? null;
  });

  if (typeof window !== "undefined") {
    // 离开编辑器/页面时防抖可能还没到点：这里再推一次（尽力而为 —— 浏览器可能来不及完成
    // 这次请求；那部分内容仍留在内存里，下一次编辑会再存，状态不会假装「已保存」）。
    window.addEventListener("pagehide", () => void flushDrafts());
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") void flushDrafts();
    });
  }

  /* ------------------------------------------------------------------
   * #46（第八轮，第 1 项）：提交事实按**发起板面**记账
   *
   * 反例：在 B 点「提交给 QIO」→ 挂起 B 的保存 → 切到已经加载好的 A → 放行 B 的保存。
   * 旧实现用「此刻的 boardId / board.seq」组装提交，真实后端把 A 记成受理方（A +1、B +0）。
   *
   * 正确口径：submit() 入口固定发起板面、本次提交身份与视口；保存回执回来后从**原板面**的
   * 操作结果决定下一步；提交回执 / 受理查证 / 重试身份 / 提交后的草稿恢复 / 任务刷新全部
   * 落回原板面自己的会话。A 的状态、视口和已加载内容只由 A 自己的操作更新。
   * ------------------------------------------------------------------ */
  /**
   * #46（第九轮，第 3 项）：提交后刷新冻结的上下文。
   * 入口确定后整段刷新只按它执行：原板面 / 刷新代次 / 本次提交的批次身份 / 任务清单基线。
   */
  interface SubmitRefreshContext {
    boardId: string;
    gen: number;
    intentsBefore: string[];
    batchKey: string;
    /** #46（第十轮）：查证恢复的本次提交 id —— 刷新后只按它归组本次提交产生的意图。 */
    submissionId?: string | null;
  }
  interface BoardSubmissionSession {
    boardId: string;
    submitStatus: SubmitStatus;
    submitError: string | null;
    submitResultUnknown: boolean;
    submitNote: string | null;
    submitRefreshState: "idle" | "pending" | "error";
    submitRefreshError: string | null;
    submitAcceptedByLookup: boolean;
    acceptanceLookupNote: string | null;
    lastAcceptance: AcceptanceLookup | null;
    /** 本次提交自己的受理记录（直接回执 / 查证命中共同更新）。 */
    roundAcceptance: RoundAcceptanceRecord | null;
    lastSubmission: SubmissionResult | null;
    pendingSubmission: SubmissionIdentity | null;
    /** 第四轮返修 1：这次提交发起时的话题（按板面记账；没有就是 null）。 */
    ownerTopicId: string | null;
    /** 发起话题是否可信已知（旧台账没有话题 = false；恢复时不许拿当前话题补）。 */
    ownerTopicKnown: boolean;
    understanding: Understanding | null;
    understandings: Understanding[];
    understandingStatus: UnderstandingStatus | null;
    understandingError: string | null;
    understandingLoadState: "idle" | "loading" | "ok" | "error";
    understandingLoadError: string | null;
    understandingLoadedOnce: boolean;
    understandingNote: string | null;
    acceptedUnderstandingId: string | null;
    understandingBoundSubmissionId: string | null;
    promotedDrafts: { cardId: string; text: string }[];
    draftsNotPromoted: { cardId: string; reason: string }[];
    /** 提交期间切走时，提交成功要清掉的勾选（结算推后到回到原板面）。 */
    deferredCheckedClear: { cleared: string[]; atSeq: Map<string, number> } | null;
    /**
     * 提交期间切走时的提交后任务刷新（回到原板面后按原板面执行）。
     *
     * #46（第十轮）：同时保存**发起提交时冻结的任务基线**与**服务端提交 id** ——
     * 不能再写死空基线，否则回到原板面后旧任务会被当成「本次新任务」记进本次批次。
     */
    deferredRefreshAfterSubmit: {
      intentsBefore: string[];
      batchKey: string;
      submissionId?: string | null;
    } | null;
    /**
     * #46（第九轮，第 3 项）：最近一次提交后刷新的冻结上下文（发起板面 / 代次 / 批次 / 任务基线）。
     * retrySubmitRefresh() 复用它 —— 点击后立刻切板也仍然按原板面与原批次收尾。
     */
    lastRefreshContext: SubmitRefreshContext | null;
    /** 提交期间切走时的理解轮询（回到原板面后启动）。 */
    deferredUnderstandingPolling: boolean;
  }
  const submissionSessions = new Map<string, BoardSubmissionSession>();
  /**
   * #46（第九轮，第 3 项）：**按板面**的提交后刷新代次。
   *
   * 反例：全局一次刷新状态 — 在 B 提交、切到 A 后，B 的回读要么读 A / 把失败写进 A，
   * 要么 B→A→B 之后旧代次的迟到结果覆盖新一次刷新。代次只增不减，只有最新一代能写
   * 这块板面的刷新状态（提交后读取归发起板，旧代次一律不落状态）。
   */
  const submitRefreshGenByBoard = new Map<string, number>();
  /**
   * 第四轮返修 1：**按板面**的提交代次。
   *
   * 受理查证的「迟到」只由**这块板面自己**是否又开始了新的一次提交决定：
   * 用户切到别的板面、别的板面又提交，都不该把这块板面还在飞的查证判成迟到并丢掉 ——
   * 那样 A 的迟到回执就永远补不回 A 的状态（而 B 也绝不能被 A 的结果改写）。
   * 代次只增不减；同一代内到达的查证结果按原板面会话落地。
   */
  const submitGenByBoard = new Map<string, number>();
  function submitGenFor(ownerBoardId: string): number {
    return submitGenByBoard.get(ownerBoardId) ?? 0;
  }
  function nextSubmitGenFor(ownerBoardId: string): number {
    const next = submitGenFor(ownerBoardId) + 1;
    submitGenByBoard.set(ownerBoardId, next);
    return next;
  }
  function blankSubmissionSession(ownerBoardId: string): BoardSubmissionSession {
    return {
      boardId: ownerBoardId,
      submitStatus: "idle",
      submitError: null,
      submitResultUnknown: false,
      submitNote: null,
      submitRefreshState: "idle",
      submitRefreshError: null,
      submitAcceptedByLookup: false,
      acceptanceLookupNote: null,
      lastAcceptance: null,
      roundAcceptance: null,
      lastSubmission: null,
      pendingSubmission: null,
      ownerTopicId: null,
      ownerTopicKnown: false,
      understanding: null,
      understandings: [],
      understandingStatus: null,
      understandingError: null,
      understandingLoadState: "idle",
      understandingLoadError: null,
      understandingLoadedOnce: false,
      understandingNote: null,
      acceptedUnderstandingId: null,
      understandingBoundSubmissionId: null,
      promotedDrafts: [],
      draftsNotPromoted: [],
      deferredCheckedClear: null,
      deferredRefreshAfterSubmit: null,
      lastRefreshContext: null,
      deferredUnderstandingPolling: false,
    };
  }
  /** 把当前全局提交事实快照成某块板面的会话（调用方保证这块板面就是 statusBoardId）。 */
  function captureSubmissionSession(ownerBoardId: string): BoardSubmissionSession {
    /**
     * #46（第九轮，第 3 项）：会话里那些**不属于界面显示**的延后 / 刷新上下文必须原样带走 ——
     * 否则「离开原板面 → 切回 → load 还没消费完又离开」会把延后刷新丢掉。
     */
    const existing = submissionSessions.get(ownerBoardId);
    return {
      boardId: ownerBoardId,
      submitStatus: submitStatus.value,
      submitError: submitError.value,
      submitResultUnknown: submitResultUnknown.value,
      submitNote: submitNote.value,
      submitRefreshState: submitRefreshState.value,
      submitRefreshError: submitRefreshError.value,
      submitAcceptedByLookup: submitAcceptedByLookup.value,
      acceptanceLookupNote: acceptanceLookupNote.value,
      lastAcceptance: lastAcceptance.value,
      roundAcceptance: roundAcceptance.value,
      lastSubmission: lastSubmission.value,
      pendingSubmission: pendingSubmission.value,
      ownerTopicId: submissionOwnerTopicId.value,
      ownerTopicKnown: submissionOwnerTopicKnown.value,
      understanding: understanding.value,
      understandings: [...understandings.value],
      understandingStatus: understandingStatus.value,
      understandingError: understandingError.value,
      understandingLoadState: understandingLoadState.value,
      understandingLoadError: understandingLoadError.value,
      understandingLoadedOnce: understandingLoadedOnce.value,
      understandingNote: understandingNote.value,
      acceptedUnderstandingId: acceptedUnderstandingId.value,
      understandingBoundSubmissionId,
      promotedDrafts: [...promotedDrafts.value],
      draftsNotPromoted: [...draftsNotPromoted.value],
      deferredCheckedClear: existing?.deferredCheckedClear ?? null,
      deferredRefreshAfterSubmit: existing?.deferredRefreshAfterSubmit ?? null,
      lastRefreshContext: existing?.lastRefreshContext ?? null,
      deferredUnderstandingPolling: existing?.deferredUnderstandingPolling ?? false,
    };
  }
  /** 把一块板面的提交事实恢复到全局（切到它 / 回到它时调用）。 */
  function applySubmissionSession(session: BoardSubmissionSession): void {
    submitStatus.value = session.submitStatus;
    submitError.value = session.submitError;
    submitResultUnknown.value = session.submitResultUnknown;
    submitNote.value = session.submitNote;
    submitRefreshState.value = session.submitRefreshState;
    submitRefreshError.value = session.submitRefreshError;
    submitAcceptedByLookup.value = session.submitAcceptedByLookup;
    acceptanceLookupNote.value = session.acceptanceLookupNote;
    lastAcceptance.value = session.lastAcceptance;
    roundAcceptance.value = session.roundAcceptance;
    lastSubmission.value = session.lastSubmission;
    pendingSubmission.value = session.pendingSubmission;
    submissionOwnerTopicId.value = session.ownerTopicId;
    submissionOwnerTopicKnown.value = session.ownerTopicKnown;
    understanding.value = session.understanding;
    understandings.value = [...session.understandings];
    understandingStatus.value = session.understandingStatus;
    understandingError.value = session.understandingError;
    understandingLoadState.value = session.understandingLoadState;
    understandingLoadError.value = session.understandingLoadError;
    understandingLoadedOnce.value = session.understandingLoadedOnce;
    understandingNote.value = session.understandingNote;
    acceptedUnderstandingId.value = session.acceptedUnderstandingId;
    understandingBoundSubmissionId = session.understandingBoundSubmissionId;
    promotedDrafts.value = [...session.promotedDrafts];
    draftsNotPromoted.value = [...session.draftsNotPromoted];
  }
  function ensureSubmissionSession(ownerBoardId: string): BoardSubmissionSession {
    const existing = submissionSessions.get(ownerBoardId);
    if (existing) return existing;
    const created = blankSubmissionSession(ownerBoardId);
    submissionSessions.set(ownerBoardId, created);
    return created;
  }
  function submissionIsCurrent(ownerBoardId: string): boolean {
    return boardId.value === ownerBoardId && statusBoardId === ownerBoardId;
  }
  /** 这块板面冻结的提交后刷新上下文（retrySubmitRefresh 复用，不按此刻显示板面重建）。 */
  function submitRefreshContextFor(ownerBoardId: string): SubmitRefreshContext | null {
    return submissionSessions.get(ownerBoardId)?.lastRefreshContext ?? null;
  }
  /** 记下这块板面冻结的提交后刷新上下文（只记进它自己的会话，不碰显示状态）。 */
  function rememberSubmitRefreshContext(ownerBoardId: string, context: SubmitRefreshContext): void {
    ensureSubmissionSession(ownerBoardId).lastRefreshContext = context;
  }
  function readSubmissionFor(ownerBoardId: string): BoardSubmissionSession {
    if (submissionIsCurrent(ownerBoardId)) return captureSubmissionSession(ownerBoardId);
    return ensureSubmissionSession(ownerBoardId);
  }
  function patchSubmissionFor(ownerBoardId: string, patch: Partial<BoardSubmissionSession>): void {
    if (submissionIsCurrent(ownerBoardId)) {
      applySubmissionPatch(patch);
      return;
    }
    Object.assign(ensureSubmissionSession(ownerBoardId), patch);
  }
  function applySubmissionPatch(patch: Partial<BoardSubmissionSession>): void {
    if ("submitStatus" in patch && patch.submitStatus !== undefined) submitStatus.value = patch.submitStatus;
    if ("submitError" in patch) submitError.value = patch.submitError ?? null;
    if ("submitResultUnknown" in patch && patch.submitResultUnknown !== undefined) {
      submitResultUnknown.value = patch.submitResultUnknown;
    }
    if ("submitNote" in patch) submitNote.value = patch.submitNote ?? null;
    if ("submitRefreshState" in patch && patch.submitRefreshState !== undefined) {
      submitRefreshState.value = patch.submitRefreshState;
    }
    if ("submitRefreshError" in patch) submitRefreshError.value = patch.submitRefreshError ?? null;
    if ("submitAcceptedByLookup" in patch && patch.submitAcceptedByLookup !== undefined) {
      submitAcceptedByLookup.value = patch.submitAcceptedByLookup;
    }
    if ("acceptanceLookupNote" in patch) acceptanceLookupNote.value = patch.acceptanceLookupNote ?? null;
    if ("lastAcceptance" in patch) lastAcceptance.value = patch.lastAcceptance ?? null;
    if ("roundAcceptance" in patch) {
      roundAcceptance.value = patch.roundAcceptance ?? null;
    }
    if ("lastSubmission" in patch) lastSubmission.value = patch.lastSubmission ?? null;
    if ("pendingSubmission" in patch) pendingSubmission.value = patch.pendingSubmission ?? null;
    if ("ownerTopicId" in patch) submissionOwnerTopicId.value = patch.ownerTopicId ?? null;
    if ("ownerTopicKnown" in patch && patch.ownerTopicKnown !== undefined) {
      submissionOwnerTopicKnown.value = patch.ownerTopicKnown;
    }
    if ("understanding" in patch) understanding.value = patch.understanding ?? null;
    if ("understandings" in patch && patch.understandings) understandings.value = [...patch.understandings];
    if ("understandingStatus" in patch) understandingStatus.value = patch.understandingStatus ?? null;
    if ("understandingError" in patch) understandingError.value = patch.understandingError ?? null;
    if ("understandingLoadState" in patch && patch.understandingLoadState !== undefined) {
      understandingLoadState.value = patch.understandingLoadState;
    }
    if ("understandingLoadError" in patch) understandingLoadError.value = patch.understandingLoadError ?? null;
    if ("understandingLoadedOnce" in patch && patch.understandingLoadedOnce !== undefined) {
      understandingLoadedOnce.value = patch.understandingLoadedOnce;
    }
    if ("understandingNote" in patch) understandingNote.value = patch.understandingNote ?? null;
    if ("acceptedUnderstandingId" in patch) acceptedUnderstandingId.value = patch.acceptedUnderstandingId ?? null;
    if ("understandingBoundSubmissionId" in patch) {
      understandingBoundSubmissionId = patch.understandingBoundSubmissionId ?? null;
    }
    if ("promotedDrafts" in patch && patch.promotedDrafts) promotedDrafts.value = [...patch.promotedDrafts];
    if ("draftsNotPromoted" in patch && patch.draftsNotPromoted) {
      draftsNotPromoted.value = [...patch.draftsNotPromoted];
    }
  }
  /**
   * 发起板面此刻的保存事实（当前板面读全局；已经切走读它自己的保存会话）。
   * submit() 的下一步只能由**发起板面**的保存结果决定。
   */
  function saveFactsForBoard(ownerBoardId: string): {
    saveStatus: SaveStatus;
    saveError: string | null;
    dirty: boolean;
    pendingImpact: boolean;
    impactCheckError: string | null;
    seq: number;
    confirmedCheckId: string | undefined;
  } {
    if (boardId.value === ownerBoardId) {
      const confirmed =
        confirmedCheck && board.value && confirmedCheck.savedSeq === board.value.seq
          ? confirmedCheck.checkId
          : undefined;
      return {
        saveStatus: saveStatus.value,
        saveError: saveError.value,
        dirty: dirty.value,
        pendingImpact: Boolean(pendingImpact.value),
        impactCheckError: impactCheckError.value,
        seq: Number(board.value?.seq ?? 0),
        confirmedCheckId: confirmed,
      };
    }
    const session = boardSaveSessions.get(ownerBoardId);
    return {
      saveStatus: session?.saveStatus ?? "idle",
      saveError: session?.saveError ?? null,
      dirty: session?.dirty ?? false,
      pendingImpact: Boolean(session?.pendingImpact),
      impactCheckError: session?.impactCheckError ?? null,
      seq: Number(session?.board?.seq ?? 0),
      confirmedCheckId:
        session?.confirmedCheck && session.board && session.confirmedCheck.savedSeq === session.board.seq
          ? session.confirmedCheck.checkId
          : undefined,
    };
  }

  /**
   * F10：这次提交失败是不是「没有拿到回执」？
   *
   * 与发送通道同一口径（Lead 裁决）：带 status 的 4xx 是服务端**明确**的结论（明确失败）；
   * 没有响应、超时、5xx 等一律属于「提交结果未知」—— 服务端可能已经产生副作用，
   * 既不能假定成功，也不能假定失败。
   */
  function submitReceiptUnknown(err: unknown): boolean {
    const status = (err as { status?: unknown } | null)?.status;
    if (typeof status !== "number") return true;
    return !(status >= 400 && status < 500);
  }

  /** 能累计的失败原因：必须是明确、稳定、能区分实际原因的标识。 */
  interface SubmissionFailureReason {
    reasonKey: string;
    code: string;
  }

  /**
   * 第三轮返修 3 / 第四轮返修 3：从**现有错误类型 / 稳定原因标识**取「同因」判据。
   *
   * 不用展示文案、不用请求 id、不用笼统状态码单独判定：
   * - 服务端结构化错误体里的 code / error（stale_state / request_identity_conflict 等）优先；
   * - 同一请求身份冲突走既有 isRequestIdentityConflict；
   * - **识别不了原因就返回 null**：不累计，并中断同因连续计数
   *   （旧实现统一归成 submission_rejected，把「不同的拒绝」说成同一原因，导致失败码误报）。
   */
  function submissionFailureCode(err: unknown): SubmissionFailureReason | null {
    if (isRequestIdentityConflict(err)) {
      return { reasonKey: "request_identity_conflict", code: "request_identity_conflict" };
    }
    const payload = (err as { payload?: { code?: unknown; error?: unknown } | null } | null)?.payload;
    const code = typeof payload?.code === "string" ? payload.code.trim() : "";
    if (code) return { reasonKey: code, code };
    const error = typeof payload?.error === "string" ? payload.error.trim() : "";
    if (error) return { reasonKey: error, code: error };
    return null;
  }

  /**
   * 200 响应但明确未受理 / 提交失败（第四轮返修 3）。
   *
   * 这类回执里的 status / delivered 只是笼统分类，reason / detail 是展示文案 ——
   * 都不能区分实际原因。**没有**稳定、可区分的标识时不累计（返回 null）；
   * 以后服务端若在回执里给出错误码（code / errorCode / reasonCode），按它计数。
   */
  function submissionFailureFromResult(result: SubmissionResult): SubmissionFailureReason | null {
    const box = result as SubmissionResult & {
      code?: unknown;
      errorCode?: unknown;
      reasonCode?: unknown;
    };
    for (const value of [box.code, box.errorCode, box.reasonCode]) {
      const code = typeof value === "string" ? value.trim() : "";
      if (code) return { reasonKey: code, code };
    }
    return null;
  }

  /**
   * 记一次「明确失败」：识别不了原因 = 不累计，并中断同因连续计数
   * （界面只给简短原因与「重试」，不再附一个编出来的失败码）。
   */
  function noteSubmissionFailureFor(
    ownerBoardId: string,
    logicalKey: string,
    failure: SubmissionFailureReason | null,
    attemptSeq: number,
    clientRequestId: string | null,
  ): void {
    if (!failure) {
      clearSubmissionFailureFor(ownerBoardId);
      return;
    }
    recordSubmissionFailureFor(
      ownerBoardId,
      logicalKey,
      failure.reasonKey,
      failure.code,
      attemptSeq,
      clientRequestId,
    );
  }

  /**
   * 提交：QIO 取得未提交有效表达的唯一入口。
   * 先保存（保证服务端看到的是最新板面），再提交；失败时保留改动与勾选。
   *
   * F10：**提交请求**与**提交之后的读取**必须分开记录：
   * - POST 明确成功后刷新失败 → 提交成功是既成事实，只说「提交成功，页面刷新失败」，
   *   保留成功事实与基线依据，并给只触发读取的重试入口（绝不自动重复提交）；
   * - POST 没有拿到回执 → 「提交结果未知」，不假定成功也不假定失败。
   */
  async function submit(): Promise<SubmissionResult | null> {
    if (!board.value || submitStatus.value === "submitting") return null;
    const attemptSeq = ++submissionAttemptSeq;
    /**
     * #46（第八轮，第 1 项）：入口固定**发起板面**与本次提交自己的事实。
     * 之后无论用户切到哪块板面，提交都回原板面；A 的状态 / 视口 / 内容只由 A 自己的操作更新。
     */
    const ownerBoardId = boardId.value;
    const ownerIsCurrent = () => boardId.value === ownerBoardId && statusBoardId === ownerBoardId;
    const owned = () => readSubmissionFor(ownerBoardId);
    const setOwned = (patch: Partial<BoardSubmissionSession>) => patchSubmissionFor(ownerBoardId, patch);
    /**
     * 统一提问门禁（契约 §8）：按钮禁用之外，任何直接调用 submit()（含重试路径）
     * 在真正 POST 之前也读同一状态，不给自己留绕过的口子。
     */
    if (questions.sendBlockedReason) {
      setOwned({ submitStatus: "failed", submitError: questions.sendBlockedReason });
      return null;
    }
    /**
     * 第四轮返修 1 + R29（契约 §2.4）：**发起这次提交时**原板所属话题在入口一次冻结。
     *
     * 归属只有两个可信来源，先后固定：
     * 1) 「板—话题绑定」`topicIdForBoard(ownerBoardId)` —— 权威来源。切走之后发出的提交、
     *    以及任何不是当前显示板的提交，都只认它（拿别的话题提交会被服务端按
     *    board_topic_mismatch 正确拒绝；这里绝不绕过）；
     * 2) 只有「这次提交的就是当前显示、且提交状态也归它的那块板面」而绑定还没建立时
     *    （页面级 bindToTopic 尚未到达 / 独立入口直接打开板面），才把**会话当前话题**
     *    当作**这块板面**的归属 —— 它就是这块板面此刻显示的话题，不是别的板面的猜测；
     *    该话题已经被别的板面认领时一律不用（一话题一板）。
     *
     * 旧台账没有话题（ownerTopicKnown=false）时不走这里补：重试一律沿用台账里那份未知，
     * 只等可信服务端绑定（见恢复 / 查证路径）。
     */
    const boundOwnerTopic = topicIdForBoard(ownerBoardId);
    const sessionTopic = String(useSessionStore().currentTopicId ?? "").trim();
    const ownerTopicId =
      boundOwnerTopic ||
      (ownerIsCurrent() && sessionTopic && !topicBoundToOtherBoard(sessionTopic, ownerBoardId)
        ? sessionTopic
        : "");
    /** F6：提交载荷里的视口属于发起板面 B —— 在入口冻结，绝不读切换后的板面。 */
    const ownerViewPayload = frozenViewPayload(readBoardArea(), readBoardScale());
    setOwned({
      submitError: null,
      submitResultUnknown: false,
      submitRefreshState: "idle",
      submitRefreshError: null,
      submitNote: null,
      acceptanceLookupNote: null,
      submitAcceptedByLookup: false,
      promotedDrafts: [],
      draftsNotPromoted: [],
    });
    /** #20：整板读取失败期间不得提交（旧板面不能当成这次的依据）。 */
    if (boardEditBlockedReason.value !== null) {
      setOwned({ submitStatus: "failed", submitError: boardEditBlockedReason.value });
      return null;
    }
    /**
     * #80：已受理且相对上次成功提交没有有效改动 → 不发 POST。
     * 保存没落定（影响确认 / 失败）时继续正常路径，让既有门禁把真实原因说清楚。
     */
    if (shouldShortCircuitAsDuplicate()) {
      if (dirty.value) await saveNow(ownerBoardId);
      if (!ownerIsCurrent()) {
        setOwned({
          submitStatus: "failed",
          submitError: "提交过程中板面已经切换，本次没有发出提交；请回到原板面重新提交",
        });
        return null;
      }
      const duplicateFacts = saveFactsForBoard(ownerBoardId);
      if (
        !duplicateFacts.dirty &&
        duplicateFacts.saveStatus !== "error" &&
        !duplicateFacts.pendingImpact &&
        !duplicateFacts.impactCheckError
      ) {
        markDuplicateSubmit();
        return null;
      }
    }
    if (!ownerIsCurrent()) {
      setOwned({
        submitStatus: "failed",
        submitError: "提交过程中板面已经切换，本次没有发出提交；请回到原板面重新提交",
      });
      return null;
    }
    submitStatus.value = "submitting";
    /** P1：把未确认草稿提升为正文，**必须在 saveNow() 之前**（只改原板面候选）。 */
    const promotion = promoteDraftsBeforeSubmit();
    /** 契约 2：有卡片的草稿处于未决冲突时**不提也不提交**。 */
    if (promotion.blocked.length) {
      setOwned({
        draftsNotPromoted: promotion.blocked,
        promotedDrafts: [],
        submitStatus: "failed",
        submitError:
          "这次没有提交：以下卡片还有未决定的冲突（草稿或正文哪一份更新无法判定，两份都保留着、不会静默丢掉任何一份）——" +
          promotion.blocked.map((item) => `${item.cardId}：${item.reason}`).join("；") +
          "。请先在卡片上选择保留哪一份，然后重新提交",
      });
      return null;
    }
    const promotedCandidates = promotion.promoted;
    /**
     * 这一笔**逻辑提交**的身份：只看会进提交的板面内容（不含选择 / 时间戳 / 请求 id）。
     * 用户改了内容再发起 = 新提交，连续失败次数从 1 开始、旧码收起；
     * 同一内容重试 = 同一笔提交，沿用连续失败计数。
     */
    const logicalKey = board.value ? contentFingerprint(board.value) : "";
    const previousFailure = submissionFailures.value[ownerBoardId];
    if (previousFailure && previousFailure.logicalKey !== logicalKey) {
      clearSubmissionFailureFor(ownerBoardId);
    }
    /** 提交前的任务清单基线与勾选代次属于**发起板面**（提交后的任务归属 / 勾选清理按它核对）。 */
    const intentsBefore = intentIdSet();
    const checkedAtSubmit = new Map(cardCheckedSeq);
    await saveNow(ownerBoardId);
    /**
     * #46（第八轮，第 1 项）：等保存回来后，只从**原板面**的保存结果决定下一步。
     * B 正常保存 → 继续提交 B（版本用 B 这次确认可用的保存版本）；
     * B 等待影响确认 / 保存失败 / 候选已变更 → 在 B 保留状态与下一步入口，不提交。
     */
    const saveFacts = saveFactsForBoard(ownerBoardId);
    const blocked = saveFacts.pendingImpact
      ? "这次板面还有待确认的影响说明，请先选择确认或取消，本次未提交"
      : saveFacts.impactCheckError
        ? `保存前的影响预判没有完成，本次未提交（${saveFacts.impactCheckError}）`
        : saveFacts.saveStatus === "error" || saveFacts.dirty || (ownerIsCurrent() && !board.value)
          ? `板面没有保存成功，本次未提交（${saveFacts.saveError ?? "原因未知"}）`
          : null;
    if (blocked) {
      setOwned({ submitStatus: "failed", submitError: blocked });
      return null;
    }
    const ownerBaseVersion = saveFacts.seq;
    /** 契约 §1.3：请求身份在发出提交之前生成，并先落到**原板面**的本机台账。 */
    const previousOwner = owned();
    const existingIdentity = previousOwner.pendingSubmission;
    const identity = submissionIdentityFor({
      boardId: ownerBoardId,
      baseStateVersion: ownerBaseVersion,
      note: "",
      existing: existingIdentity && existingIdentity.boardId === ownerBoardId ? existingIdentity : null,
    });
    /**
     * 第四轮返修 1：话题归属跟**这一次请求身份**走 ——
     * 新身份用这次发起时的话题；复用旧身份重试时沿用当时记下的话题
     * （服务端按同一身份重放的就是当时受理的那一轮）。
     *
     * 旧台账没有话题（ownerTopicKnown=false）时不拿当前话题补：否则刷新后停在 B
     * 会把自己的话题当成发起归属。只等查证 / 回执里的可信服务端绑定补足。
     */
    const reusingIdentity = Boolean(
      existingIdentity && existingIdentity.clientRequestId === identity.clientRequestId,
    );
    const nextOwnerTopicId = reusingIdentity
      ? previousOwner.ownerTopicKnown
        ? String(previousOwner.ownerTopicId ?? "").trim()
        : null
      : ownerTopicId;
    const nextOwnerTopicKnown = reusingIdentity ? previousOwner.ownerTopicKnown : true;
    setOwned({
      ownerTopicId: nextOwnerTopicId,
      ownerTopicKnown: nextOwnerTopicKnown,
      roundAcceptance: null,
    });
    if (nextOwnerTopicKnown) {
      identity.ownerBoardId = ownerBoardId;
      identity.ownerTopicId = nextOwnerTopicId ?? "";
    }
    /**
     * R29（契约 §2.4）：请求里带的是**这一次请求身份自己的**话题归属，不是「此刻的当前话题」。
     *
     * - 新请求：入口冻结的这块板面的当前归属；
     * - 同一 clientRequestId 重试：该请求当时受理的那一轮所属话题 —— 用户后来切到别的话题 /
     *   别的板面也沿用原话题（服务端按同一身份重放原记录，归属必须与首次一致）；
     * - 归属未知（旧台账缺话题）：**不带** topicId，也不拿此刻的当前话题补 ——
     *   服务端对已绑定板「没带话题」按旧客户端兼容放行，绝不因此写错板 / 猜归属。
     */
    const requestTopicId =
      nextOwnerTopicKnown && nextOwnerTopicId ? nextOwnerTopicId : undefined;
    writePendingIdentity(identity, ownerBoardId);
    /**
     * 理解状态归属于**本次**提交：换一次提交就换一代查询请求。
     * 已经切走时不碰当前板面的理解事实，只把原板面的那份重置。
     */
    understandingEpoch += 1;
    /**
     * 第四轮返修 1：**按板面**记一代提交。受理查证的迟到判定只认这一代 ——
     * 切到别的板面 / 别的板面又提交，都不该把这块板面还在飞的查证判成迟到并丢掉。
     */
    nextSubmitGenFor(ownerBoardId);
    if (ownerIsCurrent()) {
      beginUnderstandingForNewSubmission();
    } else {
      setOwned({
        understanding: null,
        understandings: [],
        understandingStatus: null,
        understandingError: null,
        understandingLoadState: "idle",
        understandingLoadError: null,
        understandingLoadedOnce: false,
        understandingNote: null,
        acceptedUnderstandingId: null,
        understandingBoundSubmissionId: null,
        deferredUnderstandingPolling: false,
      });
    }
    /** 第一段：提交请求本身。**只有这一段能决定「已提交 / 未提交 / 未知」的事实**。 */
    let result: SubmissionResult;
    try {
      result = await api.submitBoard(
        ownerBoardId,
        undefined,
        "",
        ownerBaseVersion,
        saveFacts.confirmedCheckId,
        identity.clientRequestId,
        ownerViewPayload,
        requestTopicId,
      );
    } catch (err) {
      const status = (err as { status?: number }).status;
      const failure = (err as { payload?: { error?: string; reason?: string } }).payload;
      if (isRequestIdentityConflict(err)) {
        writePendingIdentity(null, ownerBoardId);
        noteSubmissionFailureFor(
          ownerBoardId,
          logicalKey,
          submissionFailureCode(err),
          attemptSeq,
          identity.clientRequestId,
        );
        setOwned({ submitStatus: "failed", submitError: identityConflictText() });
        return null;
      }
      if (submitReceiptUnknown(err)) {
        setOwned({
          submitStatus: "unknown",
          submitResultUnknown: true,
          submitError: `提交结果未知：没有拿到服务端回执（${(err as Error).message || "原因未知"}）。这次提交可能已经受理，请先确认结果，不要直接重复提交`,
        });
        /**
         * 查证使用**同一板面、同一请求身份**（identity.boardId / clientRequestId），
         * 查到就恢复受理事实，查不到继续「结果未知」；绝不重复 POST。
         */
        // #46（第十轮）：带上发起提交时冻结的任务基线 —— 查证成功后的刷新按它 + 服务端归属归组
        /**
         * 话题归属由这次请求身份在发出前记下的那份决定（同一身份重试沿用原归属），
         * 这里不另传「此刻」的话题。
         */
        await confirmAcceptanceAfterUnclear(ownerBoardId, intentsBefore);
        restorePromotedDraftsForOwner(ownerBoardId, promotedCandidates);
        return null;
      }
      writePendingIdentity(null, ownerBoardId);
      noteSubmissionFailureFor(
        ownerBoardId,
        logicalKey,
        submissionFailureCode(err),
        attemptSeq,
        identity.clientRequestId,
      );
      setOwned({
        submitStatus: "failed",
        submitError:
          status === 409 && failure?.error === "stale_state"
            ? `板面版本已经变化，本次未提交（${failure.reason ?? "服务端已有更新的已保存版本"}）。请确认当前板面后再提交`
            : (err as Error).message,
      });
      return null;
    }
    /**
     * POST 已经明确返回：提交请求的事实到此确定，后面无论读取成败都不再改变它。
     * 下面的回执结算全部写回**原板面**（切走了就写进它自己的提交会话）。
     */
    const previousAccepted =
      owned().lastSubmission &&
      owned().lastSubmission!.status === "succeeded" &&
      owned().lastSubmission!.delivery?.delivered !== false
        ? owned().lastSubmission
        : null;
    const noNewWork = result.status === "empty" || result.status === "duplicate";
    setOwned({ lastSubmission: noNewWork && previousAccepted ? previousAccepted : result });
    const delivery = result.delivery;
    /**
     * 本次受理记录：直接回执达到成功就写它，roundKey / roundReplyTurnId 只认它。
     * 空提交 / 重复提交 / 明确失败没有新的受理事实，不写记录（也就不会改写上一轮）。
     */
    if (
      result.status === "succeeded" &&
      result.submission?.id &&
      delivery?.delivered !== false
    ) {
      setOwned({
        roundAcceptance: {
          submissionId: String(result.submission.id),
          turnId: String(delivery?.turnId ?? "").trim(),
          clientRequestId: identity.clientRequestId,
          boardId: ownerBoardId,
        },
      });
    }
    const acceptedByReceipt = result.status === "succeeded" && delivery?.status === "accepted";
    if (acceptedByReceipt && delivery?.delivered === false) {
      writePendingIdentity(null, ownerBoardId);
      noteSubmissionFailureFor(
        ownerBoardId,
        logicalKey,
        submissionFailureFromResult(result),
        attemptSeq,
        identity.clientRequestId,
      );
      setOwned({
        submitStatus: "failed",
        submitError:
          delivery.detail || delivery.reason || "这次提交没有被可靠受理；改动与勾选都保留，可以重试。",
      });
      return null;
    }
    setOwned({ submitStatus: result.status });
    writePendingIdentity(null, ownerBoardId);
    /**
     * 明确定局：成功 / 空提交 / 重复提交都清空连续失败；只有明确的失败
     * （result.status === "failed"）继续累计同一笔逻辑提交的失败次数。
     */
    if (result.status === "succeeded" || result.status === "empty" || result.status === "duplicate") {
      clearSubmissionFailureFor(ownerBoardId);
    } else if (result.status === "failed") {
      noteSubmissionFailureFor(
        ownerBoardId,
        logicalKey,
        submissionFailureFromResult(result),
        attemptSeq,
        identity.clientRequestId,
      );
    }
    /** P1：这一次有哪几条未点完成编辑的文字真的随提交生效了（按回执里的本次快照核对）。 */
    recordPromotedDraftsForOwner(
      ownerBoardId,
      promotedCandidates,
      result.before as { cards?: { id: string; content: string }[] } | null,
    );
    /**
     * N5：提交成功会让服务端清掉本次提交范围内的勾选 —— 必须作用于**原板面**候选。
     * 提交期间已经切走时，把它记进原板面会话，回到原板面时再按同一套规则应用。
     */
    if (ownerIsCurrent()) {
      applyCheckedCleared(result.checkedCleared, checkedAtSubmit);
    } else {
      setOwned({
        deferredCheckedClear: { cleared: [...(result.checkedCleared ?? [])], atSeq: new Map(checkedAtSubmit) },
      });
    }
    if (result.status === "succeeded") {
      /**
       * 受理回执里的真实 turnId：只对**发起时**的板面 / 话题布防（与查证成功同一条路径）。
       * 旧台账没有话题时，只接受服务端明确绑定的话题；补不齐就跳过自动展开（不猜当前话题）。
       */
      const receiptTopic = resolveOwnerTopicForRound(
        ownerBoardId,
        result.submission?.id ?? null,
        delivery,
        result.turnBinding,
      );
      if (receiptTopic.known) {
        rememberOwnerTopic(ownerBoardId, receiptTopic);
        armReplyAutoExpandFromDelivery(delivery, ownerBoardId, receiptTopic.topicId);
      }
      if (!result.replayed && result.after) rememberAcceptedBaseline(result, ownerBoardId);
      const submissionId = result.submission?.id ?? null;
      const understandingId = delivery?.understandingId ?? null;
      /**
       * 回执可能迟到到「用户已经切到别的板面」：这一轮有没有已经在理解，只能读**原板面**
       * 自己的会话，不能读此刻显示板面的理解状态（否则 A 的回执会被 B 的理解状态顶掉）。
       */
      const alreadyUnderstand = Boolean(owned().understandingStatus);
      if (result.replayed) {
        setOwned({
          acceptedUnderstandingId: understandingId,
          understandingBoundSubmissionId: submissionId,
          submitNote:
            "已提交过：服务端按原请求身份返回了原受理记录（没有新建提交，也没有重复调用模型）。",
        });
        if (!alreadyUnderstand) {
          setOwned({ understandingStatus: delivery?.status ?? "accepted" });
        }
      } else if (acceptedByReceipt) {
        setOwned({
          acceptedUnderstandingId: understandingId,
          understandingBoundSubmissionId: submissionId,
          understandingStatus: "accepted",
          understanding: null,
          submitNote:
            "已受理：QIO 已经可靠收下这次提交，正在理解。受理不等于理解完成，也不等于批准执行。",
        });
      }
      setOwned({ understandingNote: null, understandingError: null });
      if (ownerIsCurrent()) {
        void startUnderstandingPolling();
      } else {
        setOwned({ deferredUnderstandingPolling: true });
      }
    } else {
      setOwned({ submitNote: null });
    }
    /**
     * 第二段：提交之后的读取 —— 唯一路径，且必须回原板面。
     * 提交期间已经切走：记进原板面会话，回到原板面由它的 load() 按原板面事实收尾，
     * 绝不对当前板面（A）发起 B 的提交后读取。
     */
    const batchKey = "session:submission:" + (result.submission?.id ?? Date.now());
    if (ownerIsCurrent()) {
      await refreshAfterSubmit(ownerBoardId, intentsBefore, batchKey);
    } else {
      setOwned({
        deferredRefreshAfterSubmit: { intentsBefore: [...intentsBefore], batchKey },
        submitRefreshState: "pending",
      });
    }
    return result;
  }
  /**
   * 契约 §1.3：未决提交身份的本机台账（按板面一条）。
   *
   * 写台账**先于**发出请求：进程被杀 / 页面重启之后仍然知道「上一次提交用的是哪个身份」，
   * 于是同一次未决提交能沿用同一身份重试（服务端返回原事实，不重复创建）。
   * 本机存储写不进去也不能阻止提交 —— 身份仍在内存里，只是重启后无法复用。
   */
  function writePendingIdentity(identity: SubmissionIdentity | null, forBoardId: string = boardId.value): void {
    /**
     * #46（第八轮，第 1 项）：台账按**发起板面**写。提交期间切到 A 后再写全局，
     * 会把 B 的未决身份记到 A 的键上（重试 / 查证就查错了板面）。
     */
    if (submissionIsCurrent(forBoardId)) {
      pendingSubmission.value = identity;
    } else {
      ensureSubmissionSession(forBoardId).pendingSubmission = identity;
    }
    try {
      const key = submissionIdentityStorageKey(forBoardId);
      if (identity) globalThis.localStorage?.setItem(key, serializeSubmissionIdentity(identity));
      else globalThis.localStorage?.removeItem(key);
    } catch {
      // 存储不可用：只影响「重启后复用同一身份」，不影响这次提交的事实表达
    }
  }

  function readPendingIdentity(forBoardId: string): SubmissionIdentity | null {
    try {
      const remembered = parseStoredSubmissionIdentity(
        globalThis.localStorage?.getItem(submissionIdentityStorageKey(forBoardId)),
      );
      return remembered && remembered.boardId === forBoardId ? remembered : null;
    } catch {
      return null;
    }
  }

  /**
   * 重启 / 刷新后恢复未决提交：沿用同一个身份，并立刻按它做一次**精确查证**。
   * 查不到就继续「结果未知」（保留台账，等用户查证或同身份重试），绝不改判失败。
   */
  async function restorePendingSubmission(): Promise<void> {
    const remembered = readPendingIdentity(boardId.value);
    /**
     * #46（第八轮，第 1 项）：同一个会话里已经处于「结果未知」的这次提交（身份相同）时，
     * 保留本页已经写下的状态与说明 —— 不能把它改写成「上一次提交」的提醒，
     * 否则同一块板面上「切回来」的说明与刚发生的事实对不上。
     */
    if (
      remembered &&
      submitStatus.value === "unknown" &&
      submitResultUnknown.value &&
      pendingSubmission.value?.clientRequestId === remembered.clientRequestId
    ) {
      return;
    }
    pendingSubmission.value = remembered;
    if (!remembered) return;
    /**
     * 恢复**原发起话题**：只有台账里属于同一请求的归属才可信 ——
     * ownerBoardId 必须等于身份 boardId（也就是这条台账的板面），且话题字段确实存在。
     * 旧台账没有这两项 = 归属未知（ownerTopicKnown=false），绝不拿恢复时的当前话题猜。
     */
    const rememberedTopicKnown =
      remembered.ownerBoardId === remembered.boardId &&
      typeof remembered.ownerTopicId === "string";
    submissionOwnerTopicId.value = rememberedTopicKnown
      ? remembered.ownerTopicId ?? null
      : null;
    submissionOwnerTopicKnown.value = rememberedTopicKnown;
    roundAcceptance.value = null;
    submitStatus.value = "unknown";
    submitResultUnknown.value = true;
    submitNote.value = null;
    acceptanceLookupNote.value = null;
    submitError.value =
      "上一次提交没有拿到回执：本机保留了同一个请求身份，结果仍然未知。请先查证结果，不要直接重复提交。";
    await confirmAcceptanceAfterUnclear();
  }

  /**
   * F10：提交成功之后的读取（板面 / 可见范围 / 任务清单）。
   *
   * 失败**不改变**提交结果：`submitStatus` 保持成功、`lastSubmission` 与基准依据都不动，
   * 只记录 `submitRefreshError`，让界面说「提交成功，页面刷新失败」。
   *
   * #46（第九轮，第 3 项）：**这次任务只归发起板**。
   * - 入口冻结「发起板面 + 刷新代次 + 批次身份 + 任务基线」，所有读取显式带上原板面 id；
   * - 每个 await 之后核对「代次仍最新 + 板面仍原板」：不是最新代次就直接退出（旧结果不落地），
   *   已经离开原板面则把**尚未开始**的步骤记进原板面会话 deferredRefreshAfterSubmit，
   *   回到原板面由 load() 用同一入口收尾；
   * - 已经返回的真实失败（读取抛错 / 未采纳 / 子读取返回失败）经 patchSubmissionFor 归原板面，
   *   绝不写当前板面的状态；
   * - 只有实际采纳的刷新才置 idle；refreshBoardFromServer 返回 false（未采纳 / 已切走）
   *   与可见范围 / 任务清单的失败都算本次未完成。
   */
  async function refreshAfterSubmit(
    ownerBoardId: string,
    intentsBeforeInput: Iterable<string>,
    batchKey: string,
    /** #46（第十轮）：本次提交在服务端的 id（查证恢复时给出），按它归组本次批次。 */
    options: { submissionId?: string | null } = {},
  ): Promise<boolean> {
    const intentsBefore = [...intentsBeforeInput];
    const submissionId = options.submissionId ?? null;
    const gen = (submitRefreshGenByBoard.get(ownerBoardId) ?? 0) + 1;
    submitRefreshGenByBoard.set(ownerBoardId, gen);
    /**
     * 冻结上下文：retrySubmitRefresh 复用它（点击后立刻切板也不换板面 / 不换批次），
     * load() 消费 pending 的延后刷新时也按它收尾。
     */
    rememberSubmitRefreshContext(ownerBoardId, {
      boardId: ownerBoardId,
      gen,
      intentsBefore: [...intentsBefore],
      batchKey,
      submissionId,
    });
    const isLatestGen = () => (submitRefreshGenByBoard.get(ownerBoardId) ?? 0) === gen;
    const ownerIsCurrent = () => boardId.value === ownerBoardId && statusBoardId === ownerBoardId;
    const patchOwner = (patch: Partial<BoardSubmissionSession>) =>
      patchSubmissionFor(ownerBoardId, patch);
    /** 真实失败只归原板面（当前板面已经在别处时写进原板自己的会话，绝不给 A 写状态）。 */
    const fail = (message: string): false => {
      // 已经有更新的一次刷新接手：旧代次不写任何状态（不能覆盖新结果）
      if (!isLatestGen()) return false;
      patchOwner({ submitRefreshState: "error", submitRefreshError: message });
      return false;
    };
    /** 已经离开原板面：尚未开始的步骤延后，回原板面由 load() 走同一入口收尾。 */
    const deferRemaining = (): false => {
      if (!isLatestGen()) return false;
      patchOwner({
        deferredRefreshAfterSubmit: { intentsBefore: [...intentsBefore], batchKey, submissionId },
        submitRefreshState: "pending",
      });
      return false;
    };
    patchOwner({ submitRefreshState: "pending", submitRefreshError: null });
    /**
     * 整板读取：只有**本次刷新实际采纳了板面事实**才算完成。
     *
     * `refreshBoardFromServer` 的返回值只覆盖一部分情况：比已知服务器版本更旧的读取会返回
     * true，但它只合并草稿、没有采纳板面事实（既有语义被 load() 等调用方依赖，不改）。
     * 这里用 boardReadAdoption 的读取代次前进判断「确实采纳」：并发 load() 在本次刷新开始后
     * 采纳了同一块板面的事实，同样算「板面确实被刷新」。
     */
    const readSeqBefore = boardReadSeq;
    let boardApplied = false;
    try {
      boardApplied = await refreshBoardFromServer(ownerBoardId);
    } catch (err) {
      return fail((err as Error).message || "原因未知");
    }
    if (!isLatestGen()) return false;
    if (!ownerIsCurrent()) return deferRemaining();
    if (!boardApplied) {
      return fail("这次提交后的板面读取没有被采纳，页面没有刷新；请点「重试刷新」");
    }
    const adoptedAfterRefresh = adoptedReadFor(ownerBoardId);
    if (adoptedAfterRefresh === null || adoptedAfterRefresh.readSeq <= readSeqBefore) {
      return fail(
        "这次提交后的板面读取没有被采纳（只合并了草稿），页面没有刷新；请点「重试刷新」",
      );
    }
    /** 可见范围：显式归原板面；未采纳 / 失败同样算本次未完成。 */
    let rangeApplied = false;
    try {
      rangeApplied = await refreshVisibleRange(ownerBoardId);
    } catch (err) {
      return fail((err as Error).message || "原因未知");
    }
    if (!isLatestGen()) return false;
    if (!ownerIsCurrent()) return deferRemaining();
    if (!rangeApplied) {
      return fail("提交后的可见范围读取没有完成；请点「重试刷新」");
    }
    /** 任务清单：读取失败（false）算本次未完成；只有服务端事实被采纳才继续。 */
    const intentsApplied = await loadIntents(ownerBoardId);
    if (!isLatestGen()) return false;
    if (!ownerIsCurrent()) return deferRemaining();
    if (!intentsApplied) {
      return fail(intentsLoadError.value || "提交后的任务清单读取没有完成；请点「重试刷新」");
    }
    /** 意图视图与任务清单同一处维护（既有口径：视图读取失败不阻塞提交后刷新）。 */
    await loadIntentViews();
    if (!isLatestGen()) return false;
    if (!ownerIsCurrent()) return deferRemaining();
    // 这次提交之后新出现的意图属于同一批（QIO 对同一次提交给出的多个工作项）
    recordNewIntents(new Set(intentsBefore), batchKey, submissionId);
    patchOwner({
      submitRefreshState: "idle",
      submitRefreshError: null,
      deferredRefreshAfterSubmit: null,
    });
    return true;
  }

  /**
   * F10：只重试**读取**（板面 / 可见范围 / 任务清单），绝不重新提交，
   * 也绝不动「已提交」这个已经成立的事实与基线依据。
   *
   * #46（第九轮，第 3 项）：重试复用**原板面冻结的刷新上下文**（发起板面 / 批次身份不变）；
   * 点击后立刻切到 A 时，未开始的读取延后回原板面收尾 —— 不在 A 写状态、也不对 A 发读取。
   */
  async function retrySubmitRefresh(): Promise<{ ok: boolean; error?: string }> {
    const owner = boardId.value;
    if (!submissionIsCurrent(owner)) {
      return { ok: false, error: "当前板面不是这次提交的发起板面，请回到原板面再重试刷新" };
    }
    const frozen = submitRefreshContextFor(owner);
    const intentsBefore = frozen ? [...frozen.intentsBefore] : [...intentIdSet()];
    const batchKey = frozen ? frozen.batchKey : "session:submission:retry:" + Date.now();
    const ok = await refreshAfterSubmit(owner, intentsBefore, batchKey, {
      submissionId: frozen?.submissionId ?? null,
    });
    if (ok) return { ok: true };
    const ownerState = readSubmissionFor(owner);
    if (ownerState.deferredRefreshAfterSubmit) {
      return {
        ok: false,
        error: "板面已经切换，这次刷新已经延后到原板面；回到原板面会自动收尾",
      };
    }
    return { ok: false, error: ownerState.submitRefreshError ?? "读取服务器状态失败" };
  }

  /**
   * N5：按对象与选择版本应用「提交成功清掉的勾选」。
   *
   * - 用户在这次提交等待期间**自己重新勾选**了同一条（代次前进）→ 以用户为准，不动；
   * - 其余被清掉的条目：本页候选与已保存基线一起更新，避免下一次保存把旧勾选写回；
   * - 只清勾选：不提交、不调用 QIO、不自动再提交。
   */
  function applyCheckedCleared(cleared: string[] | undefined, atSeq: Map<string, number>): void {
    const ids = (cleared ?? []).filter((id) => typeof id === "string" && id.length > 0);
    if (!ids.length || !board.value) return;
    let changed = false;
    const cards = board.value.cards.map((card) => {
      if (!ids.includes(card.id)) return card;
      if ((cardCheckedSeq.get(card.id) ?? 0) !== (atSeq.get(card.id) ?? 0)) return card;
      /*
        Phase 2 §5.1：**提交后不清除参与**。旧服务端回执里的 checkedCleared 只是旧兼容字段，
        这里保留参与与 checked 镜像，并记成本地参与选择 —— 后续迟到的读取不能把它改回 excluded。
      */
      if (participationOf(card) === "included") {
        if (card.checked) return card;
        changed = true;
        const next: typeof card = { ...card, checked: true };
        syncLegacyParticipation(next);
        return next;
      }
      if (!card.checked && card.participation === "excluded") return card;
      changed = true;
      cardCheckedSeq.set(card.id, ++checkedMutationSeq);
      localCheckedChoices.delete(card.id);
      const excluded: typeof card = { ...card, checked: false, participation: "excluded" };
      return excluded;
    });
    if (!changed) return;
    const wasClean = boardLocalRev === boardCleanRev;
    board.value = { ...board.value, cards };
    if (wasClean) {
      // 本地与服务器本来就一致：这是服务器已经生效的事实，把干净基线一起前移
      cleanState = cloneState(board.value);
    } else {
      // 仍有未保存候选（例如等待期间只移动了卡片）：候选内容变了，交给既有保存流程送上去
      boardLocalRev += 1;
      confirmedCheck = null;
      pendingConfirm = null;
      if (!pendingImpact.value) scheduleSave();
    }
  }
  async function settleAfterIntentChange() {
    if (dirty.value) await saveNow();
    await refreshBoardFromServer();
    await refreshVisibleRange();
    await refreshIntentFacts();
    await loadExecutions();
  }

  /** 同一意图同一时间只允许一次批准 / 拒绝：重复点击不重复创建、不重复执行。 */
  const decideInFlight = new Set<string>();
  let batchDecideInFlight = false;

  async function approve(intentId: string, confirmDependency = false): Promise<DecideResult> {
    if (decideInFlight.has(intentId)) {
      return { ok: false, reason: "这项批准正在处理中，请等它返回。" };
    }
    /**
     * 防重复操作在**核验之前**取得：失败的核验也要在 finally 里把锁放掉，
     * 否则一次失败会把这一项永久钉死。核验没做成就不放行（不用旧快照批准）。
     */
    decideInFlight.add(intentId);
    try {
      const stale = await ensureFreshIntents();
      if (stale) return { ok: false, reason: stale, detail: stale };
      const result = await api.approveIntent(intentId, confirmDependency);
      // 批准后服务端同步返回真实执行：立刻显示 running，而不是等下一次查询
      adoptExecution(result?.execution ?? null);
      await settleAfterIntentChange();
      return result;
    } finally {
      decideInFlight.delete(intentId);
    }
  }

  async function reject(intentId: string): Promise<DecideResult> {
    if (decideInFlight.has(intentId)) {
      return { ok: false, reason: "这项决定正在处理中，请等它返回。" };
    }
    /** 与 approve 同一口径：锁先取、核验不过就不放行、finally 里释放。 */
    decideInFlight.add(intentId);
    try {
      const stale = await ensureFreshIntents();
      if (stale) return { ok: false, reason: stale, detail: stale };
      const result = await api.rejectIntent(intentId);
      adoptExecution(result?.execution ?? null);
      await settleAfterIntentChange();
      return result;
    } finally {
      decideInFlight.delete(intentId);
    }
  }

  async function decideBatch(approveIds: string[], rejectIds: string[]) {
    if (batchDecideInFlight) {
      throw new Error("批量审批正在处理中，请等它返回再提交下一次。");
    }
    /** 批量同样：锁在核验之前取得，核验失败也不放行，finally 里释放。 */
    batchDecideInFlight = true;
    try {
      const stale = await ensureFreshIntents();
      if (stale) {
        // 旧快照不许放行批量决定：服务端核验没做成 → 暂停，并把真实原因交回界面
        return { results: [], conflicts: [], approved: [], rejected: [], error: stale };
      }
      const result = await api.batchDecide(approveIds, rejectIds);
      for (const item of result?.results ?? []) adoptExecution(item?.execution ?? null);
      await settleAfterIntentChange();
      return result;
    } finally {
      batchDecideInFlight = false;
    }
  }

  async function updatePreview(intentId: string, preview: IntentPreview) {
    const result = await api.updateIntentPreview(intentId, preview);
    await refreshIntentFacts();
    return result;
  }

  /* ------------------------------------------------------------------
   * N3/N4：剩余撤回决定（intent.revert.pendingDecision）的真正执行与关闭
   * ------------------------------------------------------------------ */

  function revertDecisionStateFor(intentId: string): { status: "idle" | "pending" | "error"; error: string | null } {
    return revertDecisionStates.value[intentId] ?? { status: "idle", error: null };
  }

  function setRevertDecisionState(
    intentId: string,
    status: "idle" | "pending" | "error",
    error: string | null = null,
  ): void {
    revertDecisionStates.value = { ...revertDecisionStates.value, [intentId]: { status, error } };
  }

  /** 用户关闭这次提示：保留板面、结束本次打断，**不**执行任何撤回。 */
  function dismissRevertDecision(intentId: string): void {
    if (!intentId) return;
    revertDecisionDismissed.value = { ...revertDecisionDismissed.value, [intentId]: true };
  }

  /** 用户主动「再次查看」：把提示重新放出来（服务端仍是真实未处理的决定）。 */
  function reopenRevertDecision(intentId: string): void {
    if (!intentId) return;
    if (!revertDecisionDismissed.value[intentId]) return;
    const next = { ...revertDecisionDismissed.value };
    delete next[intentId];
    revertDecisionDismissed.value = next;
  }

  /**
   * N3：继续处理明确选择的剩余撤回项。
   *
   * - 只传这次界面上**明确展示**的 decisionIds（N4 的服务端保护会按当前内容重核）；
   * - 只有服务端真的执行了（ok===true）才算成功；失败原样返回真实原因，界面给重试入口；
   * - 仍有剩余待决定项时保留提示；处理完则收起这次提示；
   * - 成功时带回服务端的逐项结果（processed / reconfirmed / remaining），
   *   界面据此说「处理了几项、还剩几项」，不拿展示条数冒充处理条数。
   * - 不重复执行：上一次请求还在飞时直接返回，不叠加请求。
   */
  async function continueRevertDecision(
    intentId: string,
    decisionIds?: string[],
  ): Promise<{
    ok: boolean;
    reason?: string;
    detail?: string;
    intent?: Intent;
    decision?: RevertDecisionSummary;
  }> {
    if (!intentId) return { ok: false, reason: "没有指定要处理的任务" };
    if (revertDecisionStateFor(intentId).status === "pending") {
      return { ok: false, reason: "这次撤回决定正在执行，请等它返回" };
    }
    setRevertDecisionState(intentId, "pending");
    try {
      const result = await api.advanceIntent(intentId, "revert_rest", decisionIds);
      // 后端 advance_intent（revert_rest）额外返回 decision 逐项摘要；服务层类型没列全，
      // 这里按真实协议读取，缺失时如实当作「没有逐项摘要」处理（界面不猜条数）。
      const decision = (result as { decision?: RevertDecisionSummary }).decision;
      await loadIntents();
      await refreshBoardFromServer();
      await refreshVisibleRange();
      const intent = result.intent ?? intents.value.find((item) => item.id === intentId);
      const remaining = intent?.revert?.pendingDecision?.length ?? 0;
      if (result.ok === false) {
        const reason = result.detail || result.reason || "这次撤回没有执行";
        setRevertDecisionState(intentId, "error", reason);
        return { ok: false, reason, detail: result.detail, intent, decision };
      }
      setRevertDecisionState(intentId, "idle");
      if (remaining > 0) reopenRevertDecision(intentId);
      else dismissRevertDecision(intentId);
      return { ok: true, intent, decision };
    } catch (err) {
      const failure = (err as { payload?: { error?: string; reason?: string; detail?: string } }).payload;
      const reason =
        failure?.detail || failure?.reason || (err as Error).message || "这次撤回没有执行";
      setRevertDecisionState(intentId, "error", reason);
      return { ok: false, reason, detail: failure?.detail };
    }
  }

  /* ------------------------------------------------------------------
   * F3：正式正文的内容冲突（本页候选与服务器同一张卡片都被改过）
   * ------------------------------------------------------------------ */

  /* ------------------------------------------------------------------
   * P1：提交时把「未点完成编辑」的草稿提升为正式正文
   *
   * 根因：草稿只存在草稿通道（board_drafts / 内存 drafts），后端只读 card.content
   * （selectable_cards 与 materials._inline_entry），所以「勾了注释、写了字、没点完成编辑」
   * 的用户在提交快照里是一条**空正文**的卡片，模型什么都看不到。
   *
   * 这里只做一件事：在 **saveNow() 之前**把该卡的 content 改成它当前未确认的草稿正文，
   * 然后照旧走「既有保存 → 版本门 → 影响确认 → 提交」链路；不新增协议、不改载荷形状。
   * ------------------------------------------------------------------ */

  /**
   * 一张卡片当前未确认的草稿正文是不是**新的、值得提升的**内容。
   *
   * 两个条件都要看（与既有草稿口径一致 §10.4 / §11.1）：
   * - 这个键上确实存在一条草稿（内存里有记录，或本机有恢复副本）：空串也是有效草稿；
   * - 它的正文与当前正式正文不同 —— 相同时提升是空操作，不该被算成「随提交生效」。
   */
  function draftDiffersFromContent(cardId: string, content: string): boolean {
    if (!hasCardDraft(cardId)) return false;
    const key = cardDraftKey(cardId);
    const memory = Object.prototype.hasOwnProperty.call(drafts.value, key);
    // 内存里已有这一版（含本机写失败的情况）时以内存为准；否则退回本机恢复副本
    return (memory ? drafts.value[key] : cardDraftText(cardId)) !== content;
  }

  /**
   * 这张卡片这次**会不会**连同它的正文进提交快照。
   *
   * 与后端的可见范围同一口径（agent/interactive/models.visible_except_deleted）：
   * 已删除 / 明确隐藏都进不去；可勾选的**文字注释与结果卡**（CHECKABLE_KINDS）未勾选 = QIO 看不到；
   * 材料（file）默认在范围内。
   *
   * F4：结果卡与文字卡同一套许可语义（默认未勾选，勾选后持续有效）；
   * 为什么不给未勾选的注释提升：那会越过「勾选才作为互动材料」的边界，
   * 而且用户根本没打算把这段草稿交出去 —— 草稿原样留着，等他勾选或自己点完成编辑。
   */
  function cardSubmittedFor(card: { kind: string; checked: boolean; hidden: boolean; deleted: boolean }): boolean {
    if (card.deleted || card.hidden) return false;
    if (CHECKABLE_KINDS.includes(card.kind as (typeof CHECKABLE_KINDS)[number])) return card.checked;
    return true;
  }

  /**
   * 提交前的提升：把每张将进快照的卡片上「未点完成编辑」的草稿正文写进该卡 content，
   * 形成**候选板面**，并登记一次既有语义的草稿清除。
   *
   * 逐条契约：
   * 1) 返回 false 表示「这次不许提交」（有卡片的草稿处于未决冲突），调用方据此停在可读原因上；
   * 2) 未决冲突（draftConflicts：两份来源无法判定新旧 / boardContentConflictFor：正文两边都改过）
   *    的卡片**不提**，草稿与正文都原样保留，留给用户明确选择；
   * 3) 提升成功才 requestDraftClear（与「完成编辑」同一个入口）：真正的清除仍由 saveNow
   *    在「回执对应当前候选且没有更新候选」时按登记版本执行，不新造第二套清理；
   * 4) 有提升才产生新候选（boardLocalRev 前进、dirty、状态：saving、清掉旧的影响确认授权），
   *    于是保存、版本门与影响确认全部沿用既有逻辑。
   */
  function promoteDraftsBeforeSubmit(): {
    blocked: { cardId: string; reason: string }[];
    promoted: { cardId: string; text: string }[];
  } {
    const blocked: { cardId: string; reason: string }[] = [];
    const promoted: { cardId: string; text: string }[] = [];
    if (!board.value) return { blocked, promoted };
    const currentBoard = board.value;
    const nextCards = currentBoard.cards.map((card) => {
      if (!cardSubmittedFor(card)) return card;
      if (!hasCardDraft(card.id)) return card;
      const conflict = draftConflicts.value[cardDraftKey(card.id)];
      if (conflict) {
        blocked.push({
          cardId: card.id,
          reason: "这份草稿与服务器上的草稿哪个更新无法判定（冲突未决），还没有选择保留哪一份",
        });
        return card;
      }
      if (boardContentConflictFor(card.id)) {
        blocked.push({
          cardId: card.id,
          reason: "这张卡的正文在本页与服务器上都被改过（正文冲突未决），还没有选择保留哪一份",
        });
        return card;
      }
      if (!draftDiffersFromContent(card.id, card.content)) return card;
      promoted.push({ cardId: card.id, text: cardDraftText(card.id) });
      return { ...card, content: cardDraftText(card.id) };
    });
    if (blocked.length) return { blocked, promoted: [] };
    if (!promoted.length) return { blocked, promoted: [] };
    // 提交前的草稿提升是用户的新改动：上一轮自动恢复到此结束
    endSaveRecoveryRoundForEdit(boardId.value);
    board.value = { ...currentBoard, cards: nextCards };
    // 与 commit 同一口径：这是**新的候选**（版本代次前进、待保存、旧的影响确认授权作废）
    boardLocalRev += 1;
    dirty.value = true;
    confirmedCheck = null;
    pendingConfirm = null;
    saveStatus.value = "saving";
    /**
     * 登记清除（既有入口）：saveNow 保存成功后按登记的版本执行 —— 提升后的旧草稿不再复活。
     * 登记版本由 requestDraftClear 自己取当前 draftKeySeq；保存期间用户又输入了更新版本时，
     * saveNow 的版本守卫会作废这次登记（绝不为了清旧稿误删后来的输入）。
     */
    for (const item of promoted) requestDraftClear(cardDraftKey(item.cardId));
    // 提升也是正式候选的一部分：同步更新本机恢复记录，提交期间刷新不会拿旧候选盖掉它。
    persistPendingBoardCandidate();
    return { blocked, promoted };
  }

  /**
   * P1：提交结果**未知**（没有拿到回执）时，把提升后的草稿放回草稿候选。
   *
   * 为什么：这次提升已经把正文写进候选并保存（保存成功才有清除登记），所以内容没有丢；
   * 但「提交到底受没受理」还不知道，这时如果草稿也没了，用户会看到一次说不清的消失。
   * 恢复走既有 setDraft（版本推进、清除登记回收、本机记录重写都由它按规则处理），
   * 不新造第二套恢复逻辑。下一次提交时这份草稿与正文一致 → 不再重复提升，语义稳定。
   */
  function restorePromotedDraftsAfterUnknown(candidates: { cardId: string; text: string }[]): void {
    promotedDrafts.value = [];
    for (const item of candidates) {
      if (draftFor(cardDraftKey(item.cardId)) === item.text) continue;
      setDraft(cardDraftKey(item.cardId), item.text);
    }
  }

  /**
   * P1：把「回执证明真的进了本次快照」的卡片记成 promotedDrafts。
   *
   * 只有提升过的卡片才可能有条目；正文（含空串）必须与提升时写进候选的那一份**逐字一致**，
   * 所以提交期间板面被别的写入取代时这里会如实不记（不谎报「已生效」）。
   */
  function recordPromotedDrafts(
    candidates: { cardId: string; text: string }[],
    snapshot: { cards?: { id: string; content: string }[] } | null | undefined,
  ): void {
    const cards = snapshot?.cards;
    if (!candidates.length || !Array.isArray(cards)) {
      promotedDrafts.value = [];
      return;
    }
    promotedDrafts.value = candidates
      .filter((item) => cards.some((card) => card.id === item.cardId && card.content === item.text))
      .map((item) => ({ cardId: item.cardId, text: item.text }));
  }

  /** 提交事实归属原板面时的 promotedDrafts / 草稿恢复（切走了就写原板面自己的会话）。 */
  function recordPromotedDraftsForOwner(
    ownerBoardId: string,
    candidates: { cardId: string; text: string }[],
    snapshot: { cards?: { id: string; content: string }[] } | null | undefined,
  ): void {
    if (submissionIsCurrent(ownerBoardId)) {
      recordPromotedDrafts(candidates, snapshot);
      return;
    }
    const cards = snapshot?.cards;
    const promoted =
      !candidates.length || !Array.isArray(cards)
        ? []
        : candidates
            .filter((item) => cards.some((card) => card.id === item.cardId && card.content === item.text))
            .map((item) => ({ cardId: item.cardId, text: item.text }));
    patchSubmissionFor(ownerBoardId, { promotedDrafts: promoted });
  }

  /** 提交结果未知时把提升过的草稿放回**原板面**的草稿候选（切走了写它自己的簿子）。 */
  function restorePromotedDraftsForOwner(
    ownerBoardId: string,
    candidates: { cardId: string; text: string }[],
  ): void {
    if (submissionIsCurrent(ownerBoardId)) {
      restorePromotedDraftsAfterUnknown(candidates);
      return;
    }
    patchSubmissionFor(ownerBoardId, { promotedDrafts: [] });
    const book = draftBookFor(ownerBoardId);
    const drafts = { ...book.drafts };
    for (const item of candidates) {
      const key = cardDraftKey(item.cardId);
      if (drafts[key] === item.text) continue;
      drafts[key] = item.text;
      const seq = ++draftSeq;
      book.keySeq.set(key, seq);
      book.savedKeySeq.delete(key);
      book.states = { ...book.states, [key]: { status: "saving" as DraftSaveState, error: null } };
      rememberDraftBoard(key, ownerBoardId);
      const written = writeCardDraftInput(
        item.cardId,
        { text: item.text },
        { boardId: ownerBoardId, seq },
      );
      book.localStates = { ...book.localStates, [key]: { ok: written.ok, error: written.error ?? null } };
    }
    book.drafts = drafts;
    scheduleDraftSave();
  }

  /** 这张卡片当前的正文冲突（没有则为 null）。界面据此给出「用本页 / 用服务器版」的选择。 */
  function boardContentConflictFor(cardId: string): { local: string; server: string } | null {
    return boardContentConflicts.value[cardId] ?? null;
  }

  /** 用户对内容冲突做出选择：只有明确选择之后才允许继续保存（绝不静默覆盖）。 */
  function resolveBoardContentConflict(cardId: string, choice: "local" | "server"): void {
    const conflict = boardContentConflicts.value[cardId];
    if (!conflict || !board.value) return;
    // 用户对冲突做了新的选择（真实编辑）：上一轮自动恢复到此结束
    endSaveRecoveryRoundForEdit(boardId.value);
    const remaining = { ...boardContentConflicts.value };
    delete remaining[cardId];
    boardContentConflicts.value = remaining;
    const content = choice === "local" ? conflict.local : conflict.server;
    board.value = {
      ...board.value,
      cards: board.value.cards.map((card) => (card.id === cardId ? { ...card, content } : card)),
    };
    if (choice === "server" && JSON.stringify(board.value) === JSON.stringify(cleanState)) {
      // 选服务器版之后候选与服务器事实一致：没有要保存的候选了
      boardLocalRev += 1;
      boardCleanRev = boardLocalRev;
      dirty.value = false;
      saveStatus.value = "saved";
      saveError.value = null;
      return;
    }
    boardLocalRev += 1;
    dirty.value = true;
    confirmedCheck = null;
    pendingConfirm = null;
    saveStatus.value = "saving";
    saveError.value = null;
    scheduleSave();
  }

  /* ------------------------------------------------------------------
   * F07：本地删除（解散组 / 删除关联）与服务器修改相撞
   * ------------------------------------------------------------------ */

  /** 这个对象（组 / 关联）当前的删除冲突依据；没有则为 null。 */
  function boardRemovalConflictFor(id: string): { kind: "group" | "link"; server: Record<string, unknown> } | null {
    const item = boardRemovalConflicts.value[id];
    return item ? { kind: item.kind, server: item.server } : null;
  }

  /**
   * 用户对「删除 vs 对方修改」做出明确选择：
   * - `keep-deleted`：保持删除（用户明确放弃对方这次修改）；
   * - `restore-server`：恢复服务器版（把那一条按服务器事实放回候选）。
   * 两种都只改本页候选并排一次保存，不调用 QIO；未选之前保存一直被挡住。
   */
  function resolveBoardRemovalConflict(id: string, choice: "keep-deleted" | "restore-server"): void {
    const conflict = boardRemovalConflicts.value[id];
    if (!conflict || !board.value) return;
    // 用户对删除冲突做了新的选择（真实编辑）：上一轮自动恢复到此结束
    endSaveRecoveryRoundForEdit(boardId.value);
    const remaining = { ...boardRemovalConflicts.value };
    delete remaining[id];
    boardRemovalConflicts.value = remaining;
    if (choice === "restore-server") {
      const restored = cloneState(conflict.server) as unknown as { id: string };
      if (conflict.kind === "group") {
        const groups = board.value.groups ?? [];
        if (!groups.some((item) => item.id === id)) {
          board.value = { ...board.value, groups: [...groups, restored as never] };
        }
      } else {
        const links = board.value.links ?? [];
        if (!links.some((item) => item.id === id)) {
          board.value = { ...board.value, links: [...links, restored as never] };
        }
      }
    }
    boardLocalRev += 1;
    dirty.value = true;
    confirmedCheck = null;
    pendingConfirm = null;
    saveStatus.value = "saving";
    saveError.value = null;
    if (!pendingImpact.value) scheduleSave();
  }
/**
   * 读取当前的影响确认。
   *
   * 放进函数里是必要的：`confirmImpact` 里先执行了 `pendingImpact.value = null`，
   * 直接再读会命中 TypeScript 的控制流收窄（判成 null/never），
   * 而这里要的正是「await 之后真实的最新值」。
   */
  function peekPendingImpact() {
    return pendingImpact.value;
  }

  /**
   * N2：把这次影响确认的**真实结果**如实说出来（成功 / 仍待确认 / 检查失败 / 保存失败 / 未落库）。
   * 绝不因为 Promise 正常返回就宣称「已保存、任务已暂停」。
   */
  function summarizeImpactConfirm(extraReason?: string): ImpactConfirmResult {
    return summarizeImpactConfirmFor(boardId.value, extraReason);
  }
  /**
   * #46（第六轮）：确认的返回结果必须来自**这次确认对应的板面**，而不是此刻显示的那块。
   *
   * 缺陷：B 点确认后切到已保存的 A，B 的保存失败只写进 B 的会话；旧实现却读全局
   * saveStatus（A 的 saved）→ 把 B 的失败报成「已保存」。这里按操作所属板面读取
   * 当前显示状态或该板面自己的保存会话。
   */
  function summarizeImpactConfirmFor(
    targetBoardId: string,
    extraReason?: string,
  ): ImpactConfirmResult {
    if (boardId.value === targetBoardId) {
      if (pendingImpact.value) {
        return {
          outcome: "needs_confirm",
          reason: pendingImpact.value.note ?? "这次改动还没有保存，正在等你确认影响范围",
        };
      }
      if (impactCheckError.value) return { outcome: "check_failed", reason: impactCheckError.value };
      if (saveStatus.value === "error") {
        return { outcome: "save_failed", reason: saveError.value ?? "保存没有完成，原因未知" };
      }
      if (saveStatus.value === "saved" && !dirty.value) {
        return { outcome: "saved", paused: [...lastSavePaused.value] };
      }
      if (dirty.value) {
        return {
          outcome: "superseded",
          reason: extraReason ?? "板面又有更新的改动接手了这次保存，已按最新版本重新核实",
        };
      }
      return { outcome: "superseded", reason: extraReason ?? "这次确认没有对应的落库结果，已重新核实" };
    }
    const session = boardSaveSessions.get(targetBoardId);
    if (!session) {
      return {
        outcome: "superseded",
        reason: extraReason ?? "这次确认对应的板面已经不可用，已按最新事实重新核实",
      };
    }
    if (session.pendingImpact) {
      return {
        outcome: "needs_confirm",
        reason: session.pendingImpact.note ?? "这次改动还没有保存，正在等你确认影响范围",
      };
    }
    if (session.impactCheckError) {
      return { outcome: "check_failed", reason: session.impactCheckError };
    }
    if (session.saveStatus === "error") {
      return { outcome: "save_failed", reason: session.saveError ?? "保存没有完成，原因未知" };
    }
    if (session.saveStatus === "saved" && !session.dirty) {
      // #46（第七轮）：受影响任务以**本次保存回执**为准（不是空的占位）
      return { outcome: "saved", paused: [...(session.lastSavePaused ?? [])] };
    }
    if (session.dirty) {
      return {
        outcome: "superseded",
        reason: extraReason ?? "板面又有更新的改动接手了这次保存，已按最新版本重新核实",
      };
    }
    return { outcome: "superseded", reason: extraReason ?? "这次确认没有对应的落库结果，已重新核实" };
  }

  /** 用户确认：改动生效，受影响的任务会暂停并保留进度。 */
  async function confirmImpact(): Promise<ImpactConfirmResult> {
    const confirmBoardId = boardId.value;
    const pending = pendingImpact.value;
    /**
     * #46（第四轮）：确认必须属于**当前板面**的这一份候选。
     *
     * 别的板面暂存的确认不能被当前板面消费（否则 A 会把 B 的确认发给自己的保存）；
     * 没有可确认的说明时也不许把 impactConfirmed 打开后直接保存。
     */
    if (!pending) {
      return { outcome: "superseded", reason: "当前板面没有待确认的影响说明" };
    }
    if (pending.boardId && pending.boardId !== boardId.value) {
      return {
        outcome: "superseded",
        reason: "这次影响确认属于另一块板面，已忽略（请回到那块板面确认）",
      };
    }
    pendingImpact.value = null;
    /**
     * 候选是否还是这次说明针对的那一版：优先按**内容**核对（版本号会在切板 / 恢复会话 /
     * 服务器事实合并时被重新赋值，只有内容变了才真的需要重新核实）。
     */
    const currentCandidateKey = board.value
      ? JSON.stringify(candidateComparable(board.value))
      : "";
    const candidateChanged = pending.candidateKey
      ? pending.candidateKey !== currentCandidateKey
      : pending.previewRev !== boardLocalRev;
    if (candidateChanged) {
      /**
       * 等待确认期间板面又出现了新的候选（08 路径2）：这次说明只覆盖当时那一版，
       * 确认不能放行未说明的改动 —— 重新核实影响，再把新的说明交给用户。
       *
       * N2：这条「已重新核实」的事实写在**新的确认说明**里（note），不再挂在
       * impactCheckError 上 —— 否则界面会一边说「未保存未暂停」、一边还留着上一次的预判失败。
       */
      impactConfirmed = false;
      await saveNow(undefined, { recoveryContinuation: true });
      const recheckNote = "等待确认期间板面又有改动，已按最新版重新核实这次改动的影响，请重新确认";
      const rechecked = peekPendingImpact();
      if (rechecked && !rechecked.note) {
        pendingImpact.value = { ...rechecked, note: recheckNote };
      }
      return summarizeImpactConfirmFor(confirmBoardId, recheckNote);
    }
    impactConfirmed = true;
    impactCheckError.value = null;
    /**
     * 这次确认只对**它预判过的那一版候选**有效（previewRev 必须仍等于当前候选版本）。
     * 没有服务端句柄的说明不是有效确认（服务端会再拒一次），不带着它去保存。
     * 服务端仍会按 checkId / stateVersion 再校验一次（客户端不替代服务端校验）。
     */
    if (!pending.checkId) {
      return { outcome: "check_failed", reason: "这次影响确认没有服务端编号，已暂停保存，请重新核实" };
    }
    pendingConfirm = { checkId: pending.checkId, stateVersion: pending.stateVersion };
    await saveNow(undefined, { recoveryContinuation: true });
    return summarizeImpactConfirmFor(confirmBoardId);
  }

  /** 用户取消：这次未确认的候选放弃（07），回到服务器已保存状态；执行中的任务继续。 */
  async function cancelImpact(): Promise<void> {
    impactConfirmed = false;
    pendingImpact.value = null;
    impactCheckError.value = null;
    // #46（第四/五轮）：取消也放弃这块板面自己的冲突恢复计划与整轮自动恢复记录（候选整块退回已保存事实）
    finishSaveRecovery(boardId.value);
    /**
     * 07：取消 = 这次板面变更不生效，那么它带来的草稿清除也不该落地。
     * #46（第七轮）：只撤**当前板面**的登记 —— 别的板面自己的正式保存仍然可能成功，
     * 它的旧草稿仍要被清掉（把整张表清空就是跨板误伤）。
     */
    for (const [key, entry] of [...pendingDraftClears]) {
      if (entry.boardId === boardId.value) pendingDraftClears.delete(key);
    }
    syncPendingDraftClearKeys();
    // F07：候选整块退回已保存事实，本地删除也随之作废 —— 删除冲突不再成立
    boardRemovalConflicts.value = {};
    if (saveTimer) {
      clearTimeout(saveTimer);
      saveTimer = null;
    }
    confirmedCheck = null;
    pendingConfirm = null;
    /**
     * F1：取消必须**同步**把板面候选退回「上一次与服务器一致」的那一版，不能等回读。
     *
     * 基线的真实缺陷：取消只收回了版本记账，板面里还留着被取消的正文；回读在飞期间用户
     * 移动 / 勾选 / 新增，那些独立改动都是从**尚未恢复的板面**复制的 —— 取消的正文于是又进了
     * 新的候选（甚至可能被真的保存回服务器）。回读只是把撤回落到服务器事实上确认，不是撤回本身。
     *
     * 退回用的是 cleanState（上一次保存/读取确认过的事实），不是猜测：
     * - 被取消的正文 / 删除表达立刻消失；
     * - 等待期间的独立改动基于**已恢复**的板面，保留下来；
     * - 回读失败时如实说明「撤回还没被服务器确认」，给出重试入口，不假装撤回成功；
     * - 卡片编辑草稿与恢复来源仍不在这里清理（07：正式变更成功后才清对应版本）。
     */
    if (cleanState) {
      board.value = cloneState(cleanState);
      // #46：撤回后的内容仍是这块板面读到过的那一份（不是空占位）
      if (String(board.value.boardId ?? "") === boardId.value) {
        boardContentBoardId = boardId.value;
        boardContentIsPlaceholder = false;
      }
    }
    // 取消丢弃的是整个候选：这期间用户做的勾选选择也一并作废（以撤回后的板面为准）
    if (board.value) dropCheckedChoicesNotIn(board.value);
    boardLocalRev = boardCleanRev;
    dirty.value = false;
    saveStatus.value = "idle";
    saveError.value = null;
    // 取消 = 候选作废：本机待保存记录也必须一起作废，刷新时不能把被取消的正文带回来。
    discardPendingBoardRecovery(boardId.value);
    const cancelBoardId = boardId.value;
    const cancelOp = ++cancelRecoveryOpSeq;
    cancelRecoveryByBoard.value = {
      ...cancelRecoveryByBoard.value,
      [cancelBoardId]: {
        boardId: cancelBoardId,
        active: true,
        reason: null,
        opSeq: cancelOp,
        // 这次撤回退回的已确认版本：服务器事实至少要到这个版本才算落地（第 8 项）
        expectSeq: Number(cleanState?.seq ?? knownServerSeq ?? 0) || 0,
      },
    };
    try {
      const applied = await refreshBoardFromServer(cancelBoardId);
      if (!applied) {
        settleCancelRecovery(false, "撤回还没有被服务器事实确认（板面已经切换）", cancelBoardId, cancelOp);
      }
    } catch (err) {
      settleCancelRecovery(
        false,
        "撤回还没有被服务器事实确认：" + ((err as Error).message || "读取服务器状态失败"),
        cancelBoardId,
        cancelOp,
      );
    }
  }

  /** F1：撤回还没被服务器事实确认时的重试入口（界面据此提供「重新核对」）。 */
  async function retryCancelRecovery(): Promise<{ ok: boolean; error?: string }> {
    const owner = boardId.value;
    const state = cancelRecoveryByBoard.value[owner];
    if (!state || state.boardId !== owner) {
      return { ok: false, error: "当前板面没有等待服务器事实确认的撤回" };
    }
    if (!state.active) return { ok: true };
    /**
     * #46（第七轮）：重试属于**当前板面这一次**撤回操作 —— 记下它的代次，
     * 读取成功只结算这一次；期间同板又开始了新的撤回时，这次结果不许把它判成已完成。
     *
     * #46（第九轮，第 4 项）：还必须是**本次回读真的被采纳**，且采纳到的服务器版本
     * 已经到达这次撤回的基线才算成功；旧实现只看「读取没抛错」就报成功：
     * 读到比基线更旧的版本 / 版本缺失（seq 缺失或 0）都会被当成已确认。
     */
    const opSeq = state.opSeq;
    const expectSeq = Number(state.expectSeq ?? 0) || 0;
    const readSeqBefore = boardReadSeq;
    /**
     * #46（第十轮，Task 3）：这次重试的请求可能**迟到**于这次撤回的确认。
     * 界面会拿失败结果覆盖已确认结论（把「已确认」说回「等待/失败」），所以先看 store 事实：
     * 同一 owner + opSeq 的撤回已被同板采纳读取确认（active=false）时，本次失败不谎报，
     * 返回 ok:true；只有仍然 active 时才写可重试的失败原因。
     * 另：settleCancelRecovery(false, ...) 自身也只在 active 时生效，不会重开已确认的撤回。
     */
    const confirmedForThisOp = (): boolean => {
      const current = cancelRecoveryByBoard.value[owner];
      return Boolean(current && current.opSeq === opSeq && !current.active);
    };
    const settleUnconfirmed = (reason: string): { ok: boolean; error?: string } => {
      if (confirmedForThisOp()) return { ok: true };
      settleCancelRecovery(false, reason, owner, opSeq);
      return { ok: false, error: reason };
    };
    try {
      const applied = await refreshBoardFromServer(owner);
      // 期间已经有真正采纳的读取把这次撤回确认掉了：settleUnconfirmed 只结算一次，不重复报错
      if (!applied) return settleUnconfirmed("撤回还没有被服务器事实确认（板面已经切换）");
      const adopted = adoptedReadFor(owner);
      const readAdvanced = adopted !== null && adopted.readSeq > readSeqBefore;
      const current = cancelRecoveryByBoard.value[owner];
      const opStillCurrent = Boolean(current && current.opSeq === opSeq);
      const seqReached =
        adopted !== null &&
        Number.isFinite(adopted.seq) &&
        adopted.seq > 0 &&
        adopted.seq >= expectSeq;
      if (!readAdvanced || !opStillCurrent || !seqReached) {
        return settleUnconfirmed(
          adopted === null
            ? "撤回还没有被服务器事实确认：这次回读没有给出可用的服务器版本"
            : "撤回还没有被服务器事实确认：这次回读的服务器版本没有到达撤回基线",
        );
      }
      // 本次读取被真正采纳且版本到达基线：显式结算这次撤回（满足条件只结算一次）
      settleCancelRecovery(true, null, owner, opSeq, { seq: adopted.seq });
      return { ok: true };
    } catch (err) {
      const message = (err as Error).message || "读取服务器状态失败";
      return settleUnconfirmed("撤回还没有被服务器事实确认：" + message);
    }
  }

  function dismissMaterialPaused(): void {
    materialPaused.value = [];
  }

  /** 保存前的只读预判（给组件用；不改任何状态）。走 M4 定稿的 impact-check。 */
  async function checkMaterialImpact(state: BoardState) {
    return runImpactCheck(boardId.value, state.seq, state);
  }

  /* ------------------------------------------------------------------
   * 真实理解（契约 §14.1 / §14.6）
   * ------------------------------------------------------------------ */

  /**
   * 能力探测：服务替身可能只实现了一部分接口。缺少新接口时如实降级为「没有这份数据」，
   * 不抛错、不假装有数据，也不影响保存与提交这些既有路径。
   */
  function apiSupports(name: string): boolean {
    // 服务替身（测试里只实现一部分接口的 mock）对**未声明的导出**会直接抛错，
    // 而不是返回 undefined —— 所以能力探测必须包一层：缺少新接口时如实降级为
    // 「没有这份数据」，绝不能让保存 / 提交这些既有路径炸掉（契约 §14.6）。
    try {
      return typeof (api as unknown as Record<string, unknown>)[name] === "function";
    } catch {
      return false;
    }
  }

  function sortUnderstandings(list: Understanding[]): Understanding[] {
    return [...list].sort((a, b) => {
      const at = Date.parse(String(a?.createdAt ?? "")) || 0;
      const bt = Date.parse(String(b?.createdAt ?? "")) || 0;
      if (at !== bt) return bt - at;
      return String(b?.id ?? "").localeCompare(String(a?.id ?? ""));
    });
  }

  /**
   * 理解状态必须**归属本次提交**（契约 §3 / 任务书 3）：
   *
   * - `understandingEpoch`：每开始一次新提交就 +1。上一代（上一次提交）的查询返回时
   *   代次已经不同 → **不落地**，所以「上一次理解完成」绝不会覆盖本次的失败 / 未知；
   * - `understandingBoundSubmissionId`：本次理解状态绑定的是哪一次提交。查询结果属于
   *   别的提交时不许冒充本次（受理与理解都必须对得上身份）。
   */
  let understandingEpoch = 0;
  let understandingBoundSubmissionId: string | null = null;

  /** 本次理解状态归属的提交 id：本次受理回执 / 精确查证恢复的身份优先，其次最近一次回执。 */
  function understandingSubmissionId(): string | undefined {
    return understandingBoundSubmissionId ?? lastSubmission.value?.submission?.id ?? undefined;
  }

  /**
   * 开始一次新的提交：换一代查询请求，并把上一次提交的理解状态从「本次」上摘下来
   * （understandingStatus / understandingError / acceptedUnderstandingId 归位到本次请求）。
   *
   * 注意：只在**确认要发出这次提交**之后调用 —— 被保存 / 影响确认挡住的提交什么都没发生，
   * 不能把上一次提交的理解状态清掉。
   */
  function beginUnderstandingForNewSubmission(): void {
    understandingEpoch += 1;
    understandingBoundSubmissionId = null;
    stopUnderstandingPolling();
    understanding.value = null;
    understandingStatus.value = null;
    understandingError.value = null;
    understandingNote.value = null;
    acceptedUnderstandingId.value = null;
  }

  /** 当前这份「提交 / 理解事实」属于哪个板面：板面一换，这些事实就不属于当前板面。 */
  let statusBoardId = boardId.value;

  /**
   * 板面切换：把上一个板面的提交 / 理解事实整块归零（任务书 §5.7）。
   *
   * 只清「显示与查询」的状态：理解查询代次前进，因此迟到的理解回执再也落地不了；
   * 板面内容、草稿、勾选、执行记录都不动 —— 它们各自由对应板面的读取负责。
   */
  function resetSubmissionStatusForBoard(nextBoardId: string): void {
    /**
     * #46（第八轮，第 1 项）：提交事实**按板面存 / 取**。
     *
     * 旧实现每次板面身份变化都把提交状态清成 idle —— 于是 B 的提交回执在 A 打开时到达时，
     * 既写进了 A 的全局状态，回到 B 也看不到自己的受理事实。现在离开时先冻结到原板面会话，
     * 回到原板面时取回；新板面才是真正的空状态。
     */
    const previousBoardId = statusBoardId;
    if (previousBoardId && previousBoardId !== nextBoardId) {
      submissionSessions.set(previousBoardId, captureSubmissionSession(previousBoardId));
    }
    statusBoardId = nextBoardId;
    understandingEpoch += 1;
    stopUnderstandingPolling();
    const restoredSession = submissionSessions.get(nextBoardId);
    applySubmissionSession(restoredSession ?? blankSubmissionSession(nextBoardId));
    /**
     * 提交期间切走、回到原板面才做的两件事：清勾选与提交后刷新（都按原板面执行）。
     */
    if (restoredSession?.deferredCheckedClear) {
      const deferred = restoredSession.deferredCheckedClear;
      restoredSession.deferredCheckedClear = null;
      applyCheckedCleared(deferred.cleared, deferred.atSeq);
    }
    /**
     * 提交后刷新代次：只有这块板面自己发起的刷新失败才显示；
     * 提交期间切走时记成 pending，回到原板面由 load() 收尾。
     */
    if (restoredSession?.deferredRefreshAfterSubmit) {
      submitRefreshState.value = "pending";
    }
    if (restoredSession?.deferredUnderstandingPolling) {
      restoredSession.deferredUnderstandingPolling = false;
      if (understandingStatus.value && !understandingSettled(understandingStatus.value)) {
        void startUnderstandingPolling();
      }
    }
    /**
     * #46（第三轮）：待提交改动 / 提交基准属于**板面**。
     *
     * 切到一块有自己待保存会话的板面时，取回它自己的那一对；没有会话才是真正的「新板面」，
     * 清空等读取落地。两者永远成对替换 —— 不许出现「A 的 pending 配 B 的 baseline」。
     */
    const ownSession = boardSaveSessions.get(nextBoardId);
    submissionBaseline.value = ownSession?.submissionBaseline ?? null;
    pendingSubmissionChanges.value = ownSession?.pendingSubmissionChanges ?? null;
    acceptedBaseline.value = null;
    /**
     * 板面身份切换：上一个板面的意图视图不属于这里（F02.8）。
     * 代次前进让还在飞的旧读取落地不了；新板面由随后的读取重新建立事实。
     */
    intentViewsSeq += 1;
    intentViews.value = [];
    intentViewsLoadedOnce.value = false;
    intentViewsLoadState.value = "idle";
    intentViewsLoadError.value = null;
    intentViewsSource.value = "";
    /**
     * #46（第七轮）：**旧链任务清单同样按板面归属**。
     *
     * 缺陷：切到 A 后 A 的首次任务读取失败时，intents 里还留着 B 的运行中任务；
     * 保存前的影响判断据此给 A 触发额外预判，预判失败时 A 连普通改动都存不了。
     * 正确口径：切板时清掉上一块板面的清单与读取状态（新板面由它自己的读取重新建立事实）；
     * 只有**同板刷新失败**才保留同板旧数据（F11 口径不变）。
     */
    intents.value = [];
    conflicts.value = [];
    batchAvailable.value = false;
    recoverNotice.value = [];
    intentsLoadState.value = "idle";
    intentsLoadError.value = null;
    intentsLoadedOnce.value = false;
  }

  /** 把一次查询结果落成界面事实：最近一次 + 历史，不做任何推断。 */
  function adoptUnderstandings(
    payload: UnderstandingResponse | null | undefined,
    submissionId?: string,
  ): Understanding | null {
    const list = sortUnderstandings(payload?.understandings ?? []);
    if (submissionId) {
      /**
       * 归属校验：调用方给了 submissionId，就**只**采纳 submissionId 精确匹配的那条。
       *
       * 旧实现在匹配不到时会退回 `list[0]`（按 createdAt 最新的那条）——那正好让
       * **上一次提交**的理解记录冒充本次理解（Lead 核对点 1）。现在匹配不到就是
       * `understanding = null`（历史仍列出），本次状态保持「已受理、还没查到本次记录」，
       * 绝不改成上一次的终态。
       */
      const direct =
        payload?.understanding && payload.understanding.submissionId === submissionId
          ? payload.understanding
          : null;
      const owned = list.find((item) => item.submissionId === submissionId) ?? null;
      const recent = direct ?? owned;
      understandings.value = list.length ? list : recent ? [recent] : [];
      understanding.value = recent;
      if (recent) {
        understandingStatus.value = recent.status ?? null;
        acceptedUnderstandingId.value = recent.id;
      }
      return recent;
    }
    const recent = payload?.understanding ?? list[0] ?? null;
    understandings.value = list.length ? list : recent ? [recent] : [];
    understanding.value = recent;
    understandingStatus.value = recent?.status ?? null;
    if (recent) acceptedUnderstandingId.value = recent.id;
    return recent;
  }

  /**
   * 读取本板面的理解过程（可按提交过滤）；失败时如实记录原因。
   *
   * `epoch` 是发起这次查询时的请求代次：返回时代次已经前进（说明期间开始了新的提交），
   * 这次结果就是**迟到**的旧查询 —— 不落地，绝不覆盖新请求的理解状态（任务书 3）。
   */
  async function loadUnderstanding(
    submissionId?: string,
    epoch: number = understandingEpoch,
  ): Promise<Understanding | null> {
    if (!apiSupports("fetchUnderstanding")) return null;
    const requestedBoardId = boardId.value;
    const payload = await api.fetchUnderstanding(requestedBoardId, submissionId);
    // #46：迟到的理解读取不许写进另一块板面
    if (requestedBoardId !== boardId.value) return null;
    if (epoch !== understandingEpoch) return null;
    const found = adoptUnderstandings(payload, submissionId);
    understandingError.value = null;
    return found;
  }

  /**
   * 用最近一次提交的身份查询理解状态。受理情况不明时**先查询确认**，
   * 不新建请求身份、不盲目重发提交。
   */
  async function refreshUnderstanding(): Promise<Understanding | null> {
    const submissionId = understandingSubmissionId();
    let found: Understanding | null = null;
    understandingLoadState.value = "loading";
    try {
      found = await loadUnderstanding(submissionId);
      understandingLoadState.value = "ok";
      understandingLoadError.value = null;
      understandingLoadedOnce.value = true;
    } catch (err) {
      understandingError.value = (err as Error).message;
      understandingLoadState.value = "error";
      understandingLoadError.value = understandingError.value;
      return null;
    }
    /**
     * F02.5：刷新理解只更新**理解事实**本身（不重复创建意图，也不在这里额外读取意图清单）。
     * 意图清单的刷新由调用方决定：页面「刷新理解状态」会随后调用 refreshAfterIntentAction()，
     * 重试理解路径在 retryUnderstanding 里显式刷新 —— 同一处维护，不重复请求。
     */
    return found;
  }

  /**
   * 契约 §1.3：受理情况不明时，**只认这一次提交身份在服务端的精确记录**。
   *
   * 唯一查证路径：有本次 `clientRequestId` → `fetchAcceptance`（精确身份）→ 命中才认受理。
   * 这条路径**没有**任何时间推断：按 `createdAt` 接近 + 排除上一次 submissionId 的
   * 「认领」逻辑已经删除（§1.1.4：时间接近 / 最近一条理解记录都不能单独作为受理证据）。
   *
   * - 命中（身份相同、内容依据一致）：恢复 submissionId / delivery / understandingId，
   *   按**这一次**的理解请求开始查询；
   * - 404 / 内容不一致 / 没有可用身份 / 查询失败：返回 null，由调用方继续「结果未知」——
   *   保留原内容与勾选，不盲目重发，也不改判失败（§1.1.5）。
   */
  async function confirmAcceptanceAfterUnclear(
    ownerBoardIdArg?: string,
    /**
     * #46（第十轮）：发起这次提交时**冻结的任务清单基线**（可信增量依据）。
     * submit() 内传入；页面重载恢复（restorePendingSubmission）没有基线时传 null/undefined，
     * 此时只认服务端明确归属（intent.submissionId），不拿空基线当增量。
     */
    intentsBaseline?: Iterable<string> | null,
  ): Promise<AcceptanceLookup | null> {
    /**
     * #46（第八轮，第 1 项）：受理查证属于**发起提交的原板面与同一请求身份**。
     * 提交期间切到 A 后再查，也必须查 B、带 B 的 clientRequestId，结果写回 B 的会话。
     *
     * 不带参数的重试入口（页面上「重新查证」）先看当前板面；当前板面没有未决身份时，
     * 找回那块真正有「结果未知」未决提交的板面 —— 查证永远绑定发起它的板面与身份。
     */
    const startBoardId = boardId.value;
    const explicitOwner = ownerBoardIdArg !== undefined;
    let ownerBoardId = ownerBoardIdArg ?? boardId.value;
    if (!explicitOwner) {
      const currentOwned = readSubmissionFor(ownerBoardId);
      if (!currentOwned.pendingSubmission) {
        const fallback = [...submissionSessions.entries()].find(
          ([, session]) => Boolean(session.pendingSubmission) && session.submitStatus === "unknown",
        );
        if (fallback) ownerBoardId = fallback[0];
      }
    }
    /**
     * 隐式调用（页面上的重试入口）在查证期间板面被切走时，这次查证不落地
     * （迟到的回执不许写到用户正在看的新板面）；跨板找回未决提交的调用例外。
     */
    const allowAwaySettlement = explicitOwner || ownerBoardId !== startBoardId;
    const ownerIsCurrent = () => boardId.value === ownerBoardId && statusBoardId === ownerBoardId;
    const owned = () => readSubmissionFor(ownerBoardId);
    const setOwned = (patch: Partial<BoardSubmissionSession>) => patchSubmissionFor(ownerBoardId, patch);
    const identity = owned().pendingSubmission;
    setOwned({ acceptanceLookupNote: null });
    if (!canLookupAcceptance(identity)) {
      // 没有可用的请求身份就没有精确证据：不许拿时间接近 / 最近一条记录去推断受理
      return null;
    }
    if (!apiSupports("fetchAcceptance")) {
      setOwned({
        acceptanceLookupNote: acceptanceLookupText({
          confirmed: false,
          reason: "当前服务端没有可用的精确查证接口",
        }),
      });
      return null;
    }
    acceptanceLookupPending.value = true;
    /**
     * 这次查证属于**发起时那一次提交**：返回时只要**这块板面**又开始了一次新提交
     * （用户重新提交），这次回执就是迟到的，不落地。
     *
     * 只认原板面自己的提交代次，不认「全局换过板面」：A 的查证在用户切到 B 之后返回时，
     * 结果照样归 A（B 的状态一个字都不动）；反过来，B 的提交也不会让 A 的查证失效。
     */
    const lookupGen = submitGenFor(ownerBoardId);
    let payload: { acceptance: AcceptanceLookup | null; reason?: string };
    try {
      payload = await api.fetchAcceptance(ownerBoardId, identity!.clientRequestId);
    } catch (err) {
      acceptanceLookupPending.value = false;
      setOwned({
        acceptanceLookupNote: acceptanceLookupText({
          confirmed: false,
          reason: `查证没有完成（${(err as Error).message || "原因未知"}）`,
        }),
      });
      return null;
    }
    acceptanceLookupPending.value = false;
    if (
      submitGenFor(ownerBoardId) !== lookupGen ||
      owned().submitStatus === "submitting" ||
      (!allowAwaySettlement && boardId.value !== ownerBoardId)
    ) {
      return null;
    }
    const acceptance = payload?.acceptance ?? null;
    if (!acceptanceMatchesIdentity(identity, acceptance)) {
      setOwned({
        acceptanceLookupNote: acceptanceLookupText({
          confirmed: false,
          reason: acceptance ? "服务端有这条请求身份的记录，但内容与这次请求不一致" : payload?.reason,
        }),
      });
      return null;
    }
    setOwned({ lastAcceptance: acceptance });
    if (acceptance.delivery?.delivered === false) {
      writePendingIdentity(null, ownerBoardId);
      setOwned({
        submitStatus: "failed",
        submitResultUnknown: false,
        submitError:
          acceptance.delivery.detail ||
          acceptance.delivery.reason ||
          "服务端按这次请求身份给出的结论是：没有被可靠受理；改动与勾选都保留，可以重试。",
      });
      return null;
    }
    setOwned({
      submitAcceptedByLookup: true,
      submitStatus: "succeeded",
      submitResultUnknown: false,
      submitError: null,
      /**
       * 本次受理记录同样由查证命中写入：第二笔提交的回执丢了、按身份查证命中时，
       * 后续进度与回复只认这份记录，不再读上一次 lastSubmission。
       */
      roundAcceptance: {
        submissionId: String(acceptance.submissionId),
        turnId: String(acceptance.delivery?.turnId ?? "").trim(),
        clientRequestId: acceptance.clientRequestId ?? identity?.clientRequestId ?? null,
        boardId: ownerBoardId,
      },
      acceptedUnderstandingId:
        acceptance.understandingId ?? acceptance.delivery?.understandingId ?? null,
      understandingBoundSubmissionId: acceptance.submissionId,
      understanding: null,
      understandingStatus: acceptance.understandingStatus ?? acceptance.delivery?.status ?? "accepted",
      understandingError: null,
      understandingNote: null,
      submitNote: acceptanceLookupText({ confirmed: true, replayed: acceptance.replayed }),
    });
    /**
     * 第四轮返修 1：查证成功与直接受理走**同一条**回复展开路径 ——
     * 用服务端返回的真实 turnId，绑定发起时的板面与话题。旧台账缺话题时只接受
     * 服务端明确绑定的话题；补不齐就保留查证结果、跳过自动展开。
     */
    const lookupTopic = resolveOwnerTopicForRound(
      ownerBoardId,
      acceptance.submissionId,
      acceptance.delivery,
      acceptance.turnBinding,
    );
    if (lookupTopic.known) {
      rememberOwnerTopic(ownerBoardId, lookupTopic);
      armReplyAutoExpandFromDelivery(acceptance.delivery, ownerBoardId, lookupTopic.topicId);
    }
    /** 第四轮返修 3：查证确认受理 = 这次提交已经有明确结论，旧的连续失败计数一并清掉。 */
    clearSubmissionFailureFor(ownerBoardId);
    // 这次未决身份已经有明确结论：收掉本机台账（重放由服务端的原记录负责）
    writePendingIdentity(null, ownerBoardId);
    /**
     * 恢复板面 / 可见范围 / 清单事实：只读路径，失败只记「刷新失败」，不影响已受理事实。
     * 已经切走时按原板面会话延后（绝不对当前板面发起原板的提交后读取）。
     */
    const lookupBatchKey = "session:submission:" + acceptance.submissionId;
    /**
     * #46（第十轮）：查证恢复的提交只有一个批次来源 —— 服务端的 submissionId。
     * 刷新上下文同时带上冻结基线（没有就是 null，只信服务端归属），
     * 绝不再写死空基线（否则旧任务会被当成本次新任务记进本次批次）。
     */
    const baseline = intentsBaseline ? [...intentsBaseline] : null;
    const refreshContext = { submissionId: acceptance.submissionId };
    if (ownerIsCurrent()) {
      await refreshAfterSubmit(
        ownerBoardId,
        baseline ?? intentIdSet(),
        lookupBatchKey,
        refreshContext,
      );
      void startUnderstandingPolling();
    } else {
      setOwned({
        deferredRefreshAfterSubmit: {
          intentsBefore: baseline ?? [],
          batchKey: lookupBatchKey,
          submissionId: acceptance.submissionId,
        },
        deferredUnderstandingPolling: true,
        submitRefreshState: "pending",
      });
    }
    return acceptance;
  }
  const UNDERSTANDING_POLL_MS = 1000; // 800~1500ms：够及时，也不在窄窗口里空转
  const UNDERSTANDING_POLL_MAX = 90;
  let understandingTimer: ReturnType<typeof setTimeout> | null = null;
  let understandingPollToken = 0;
  let understandingPollAttempts = 0;
  let understandingVisibilityHooked = false;

  function pageVisible(): boolean {
    if (typeof document === "undefined") return true;
    return document.visibilityState !== "hidden";
  }

  /** 停止自动查询；`note` 是给用户看的如实说明（不是错误）。 */
  function stopUnderstandingPolling(note: string | null = null): void {
    understandingPollToken += 1;
    if (understandingTimer !== null) {
      clearTimeout(understandingTimer);
      understandingTimer = null;
    }
    understandingPolling.value = false;
    if (note) understandingNote.value = note;
  }

  function scheduleUnderstandingPoll(): void {
    if (typeof window === "undefined") return;
    // 与既有保存计时器同一套类型（ReturnType<typeof setTimeout>）：环境里可能是 number
    understandingTimer = setTimeout(() => {
      understandingTimer = null;
      void pollUnderstandingOnce();
    }, UNDERSTANDING_POLL_MS);
  }

  /** 页面不可见时停轮询；重新可见后从当前事实继续（不补跑、不造假进度）。 */
  function resumeUnderstandingWhenVisible(token: number): void {
    if (typeof document === "undefined" || understandingVisibilityHooked) return;
    understandingVisibilityHooked = true;
    const onVisible = () => {
      if (!pageVisible()) return;
      document.removeEventListener("visibilitychange", onVisible);
      understandingVisibilityHooked = false;
      if (token !== understandingPollToken) return;
      if (understandingSettled(understandingStatus.value)) return;
      understandingNote.value = null;
      understandingPolling.value = true;
      scheduleUnderstandingPoll();
    };
    document.addEventListener("visibilitychange", onVisible);
  }

  async function pollUnderstandingOnce(): Promise<void> {
    const token = understandingPollToken;
    const epoch = understandingEpoch;
    if (token !== understandingPollToken) return;
    if (!pageVisible()) {
      understandingPolling.value = false;
      understandingNote.value = "页面不在前台：已暂停自动查询，回到页面会继续。";
      resumeUnderstandingWhenVisible(token);
      return;
    }
    if (understandingPollAttempts >= UNDERSTANDING_POLL_MAX) {
      stopUnderstandingPolling("自动查询已停止：结果还没有回来，可以点「刷新理解状态」继续查询。");
      return;
    }
    understandingPollAttempts += 1;
    try {
      // 本次提交的理解查询按**本次**受理回执的身份查（不是「最近一次 lastSubmission」）
      await loadUnderstanding(understandingSubmissionId(), epoch);
      understandingLoadState.value = "ok";
      understandingLoadError.value = null;
      understandingLoadedOnce.value = true;
    } catch (err) {
      understandingError.value = (err as Error).message;
      understandingLoadState.value = "error";
      understandingLoadError.value = understandingError.value;
    }
    if (token !== understandingPollToken) return;
    if (understandingSettled(understandingStatus.value)) {
      stopUnderstandingPolling();
      if (understandingStatus.value === "understood") await syncIntentsFromUnderstanding();
      return;
    }
    scheduleUnderstandingPoll();
  }

  /** 开始查询理解状态（受理成功后立刻调用；已在查询或已结束时什么都不做）。 */
  async function startUnderstandingPolling(): Promise<void> {
    if (understandingSettled(understandingStatus.value)) return;
    if (understandingPolling.value) return;
    if (!apiSupports("fetchUnderstanding")) return;
    understandingNote.value = null;
    understandingError.value = null;
    understandingPolling.value = true;
    understandingPollAttempts = 0;
    understandingPollToken += 1;
    scheduleUnderstandingPoll();
  }

  /** 同一理解请求只拉一次意图；服务端按 intent_key 也不会复制任务。 */
  const syncedUnderstandings = new Set<string>();
  let intentsSyncInFlight = false;

  async function syncIntentsFromUnderstanding(): Promise<number> {
    const id = understanding.value?.id;
    if (!id || understandingStatus.value !== "understood") return 0;
    if (syncedUnderstandings.has(id) || intentsSyncInFlight) return 0;
    if (!apiSupports("createIntents")) return 0;
    const submissionId = understanding.value?.submissionId ?? lastSubmission.value?.submission?.id;
    intentsSyncInFlight = true;
    const before = intentIdSet();
    try {
      await api.createIntents(boardId.value, submissionId ?? undefined);
      syncedUnderstandings.add(id);
      await loadIntents();
      // F02.2：理解迟到返回时，新意图必须立刻出现在界面上（不要求重新进入页面）
      await loadIntentViews();
      recordNewIntents(before, "session:submission:" + (submissionId ?? id));
      return understandingIntents.value.length;
    } catch (err) {
      understandingError.value = (err as Error).message;
      return 0;
    } finally {
      intentsSyncInFlight = false;
    }
  }

  /**
   * 重试失败的理解：只从该请求保存的快照恢复（服务端负责），
   * 前端先查询确认，不新建请求身份、不盲目重发提交。
   */
  async function retryUnderstanding(
    understandingId?: string,
  ): Promise<{ ok: boolean; reason?: string }> {
    // 一律先查询确认（服务端事实优先）：本地记的是失败，也可能已经被别处重试过
    const found = await refreshUnderstanding();
    let id = found?.id ?? understandingId ?? understanding.value?.id ?? acceptedUnderstandingId.value ?? null;
    if (!found && !id) {
      return { ok: false, reason: "还没有查到这次提交的理解请求：先确认受理情况，再决定是否重试。" };
    }
    if (found && found.status !== "failed") {
      return {
        ok: false,
        reason: "这次理解不在失败状态，不需要重试（当前：" + understandingStatusLabel(found.status) + "）。",
      };
    }
    if (!id) return { ok: false, reason: "还没有可重试的理解请求。" };
    if (!apiSupports("retryUnderstanding")) {
      return { ok: false, reason: "当前没有可用的重试入口，请稍后再试。" };
    }
    const result = await api.retryUnderstanding(id);
    await refreshUnderstanding();
    if (understandingStatus.value && !understandingSettled(understandingStatus.value)) {
      void startUnderstandingPolling();
    }
    // 重试之后意图事实也可能变化：同一处刷新（读取失败保留旧内容）
    await refreshIntentFacts();
    return { ok: result?.ok !== false, reason: result?.reason ?? result?.detail };
  }

  /* ------------------------------------------------------------------
   * 真实执行（契约 §14.1 / §14.6）：状态与操作都取服务端执行记录
   * ------------------------------------------------------------------ */

  const EXECUTION_POLL_MS = 1200;
  /**
   * F02.4：执行轮询顺带刷新意图视图（每 N 次一次）。
   * 复用同一个计时器，不新增第四套轮询；任务全部结束后会停下。
   */
  const INTENT_VIEWS_POLL_EVERY = 3;
  const EXECUTION_POLL_MAX = 150;
  let executionTimer: ReturnType<typeof setTimeout> | null = null;
  let executionPollToken = 0;
  let executionPollAttempts = 0;
  let executionVisibilityHooked = false;

  function stopExecutionPolling(): void {
    executionPollToken += 1;
    if (executionTimer !== null) {
      clearTimeout(executionTimer);
      executionTimer = null;
    }
    executionPolling.value = false;
  }

  function scheduleExecutionPoll(): void {
    if (typeof window === "undefined") return;
    executionTimer = setTimeout(() => {
      executionTimer = null;
      void pollExecutionsOnce();
    }, EXECUTION_POLL_MS);
  }

  function resumeExecutionsWhenVisible(token: number): void {
    if (typeof document === "undefined" || executionVisibilityHooked) return;
    executionVisibilityHooked = true;
    const onVisible = () => {
      if (!pageVisible()) return;
      document.removeEventListener("visibilitychange", onVisible);
      executionVisibilityHooked = false;
      if (token !== executionPollToken) return;
      if (!liveExecutions.value.length) return;
      executionPolling.value = true;
      scheduleExecutionPoll();
    };
    document.addEventListener("visibilitychange", onVisible);
  }

  async function pollExecutionsOnce(): Promise<void> {
    const token = executionPollToken;
    if (token !== executionPollToken) return;
    if (!apiSupports("fetchExecutions")) return;
    if (!pageVisible()) {
      executionPolling.value = false;
      resumeExecutionsWhenVisible(token);
      return;
    }
    if (executionPollAttempts >= EXECUTION_POLL_MAX) {
      stopExecutionPolling();
      executionError.value = "自动查询执行记录已停止：可以重新打开任务浮层查看最新状态。";
      return;
    }
    executionPollAttempts += 1;
    try {
      const payload = await api.fetchExecutions(boardId.value);
      mergeExecutions(payload?.executions ?? []);
      executionError.value = null;
    } catch (err) {
      executionError.value = (err as Error).message;
    }
    if (token !== executionPollToken) return;
    // F02.4：执行中/结束后及时更新意图状态与任务记录（与执行记录同一个轮询节奏）
    void loadIntentViews({ throttleMs: 800 });
    // 成功 / 失败 / 取消都算结束：没有还在推进的记录就停下，不出现「已批准一直运行中」
    if (!liveExecutions.value.length) {
      stopExecutionPolling();
      await refreshIntentFacts();
      return;
    }
    scheduleExecutionPoll();
  }

  function startExecutionPolling(): void {
    if (executionPolling.value) return;
    if (!liveExecutions.value.length) return;
    if (!apiSupports("fetchExecutions")) return;
    executionPolling.value = true;
    executionPollAttempts = 0;
    executionPollToken += 1;
    scheduleExecutionPoll();
  }

  /** 合并意图列表自带的执行记录（按 id 取更新的那份，不覆盖更新的本地事实）。 */
  function mergeExecutions(incoming: Execution[]): void {
    const byId = new Map(executions.value.map((item) => [item.id, item]));
    for (const item of incoming) {
      if (!item?.id) continue;
      const current = byId.get(item.id);
      if (!current) {
        byId.set(item.id, item);
        continue;
      }
      const currentAt = Date.parse(String(current.updatedAt ?? "")) || 0;
      const incomingAt = Date.parse(String(item.updatedAt ?? "")) || 0;
      if (incomingAt >= currentAt) byId.set(item.id, item);
    }
    executions.value = [...byId.values()];
  }

  /** 读取本板面的执行记录；读完之后只在确有排队 / 运行的任务时才继续查询。 */
  async function loadExecutions(targetBoardId: string = boardId.value): Promise<void> {
    if (!apiSupports("fetchExecutions")) return;
    const seq = ++executionsReadSeq;
    executionsLoadState.value = "loading";
    try {
      const payload = await api.fetchExecutions(targetBoardId);
      if (boardId.value !== targetBoardId || seq !== executionsReadSeq) return;
      // 合并而不是整体替换：刚同步拿到的执行记录不该被一次旧/空的列表抹掉（记录只追加）
      mergeExecutions(payload?.executions ?? []);
      executionError.value = null;
      executionsLoadError.value = null;
      executionsLoadedOnce.value = true;
      executionsLoadState.value = "ok";
      startExecutionPolling();
    } catch (err) {
      if (boardId.value !== targetBoardId || seq !== executionsReadSeq) return;
      executionError.value = (err as Error).message;
      executionsLoadError.value = executionError.value;
      executionsLoadState.value = "error";
    }
  }

  /**
   * 采纳服务端**同步返回**的一次执行记录（批准 / 暂停 / 继续 / 取消都会给）。
   * 这样界面立刻显示真实状态（例如批准后就是 running），不必等下一次轮询；
   * execution 为 null / 缺失时什么都不做 —— 绝不自己造一条执行记录。
   */
  function adoptExecution(execution?: Execution | null): void {
    if (!execution?.id) return;
    mergeExecutions([execution]);
    startExecutionPolling();
  }

  /** 这个意图最近一次真实执行（先看执行记录，再看意图列表里带的那份）。 */
  function latestExecution(intentId: string): Execution | null {
    const list = executionsByIntent.value[intentId] ?? [];
    if (list.length) return list[list.length - 1] ?? null;
    return intents.value.find((item) => item.id === intentId)?.execution ?? null;
  }

  const executionControlInFlight = new Set<string>();

  /**
   * 暂停 / 继续 / 取消的真实入口：同一意图同一时间只发一次（重复点击不重复执行），
   * 结果以服务端返回的执行记录为准。
   */
  async function controlExecution(
    intentId: string,
    action: "pause" | "resume" | "cancel",
  ): Promise<ExecutionControlResult> {
    if (executionControlInFlight.has(intentId)) {
      return { ok: false, reason: "这项任务的控制操作正在处理中，请等它返回。" };
    }
    const call =
      action === "pause" ? api.pauseIntent : action === "resume" ? api.resumeIntent : api.cancelIntent;
    if (typeof call !== "function") {
      return { ok: false, reason: "当前没有可用的执行控制入口，请稍后再试。" };
    }
    executionControlInFlight.add(intentId);
    try {
      const result = await call(intentId);
      // 暂停 / 继续 / 取消都会同步返回执行记录：立即采纳，界面不等下一次轮询
      adoptExecution(result?.execution ?? null);
      await settleAfterIntentChange();
      return result;
    } catch (err) {
      executionError.value = (err as Error).message;
      return { ok: false, reason: (err as Error).message };
    } finally {
      executionControlInFlight.delete(intentId);
    }
  }

  const pauseExecution = (intentId: string) => controlExecution(intentId, "pause");
  const resumeExecution = (intentId: string) => controlExecution(intentId, "resume");
  const cancelExecution = (intentId: string) => controlExecution(intentId, "cancel");

  /* ------------------------------------------------------------------
   * #44/#45/#46：批次导入（数据层）
   *
   * 边界：真正的文件上传仍由组件/服务层发起；这里**只维护可核对的批次事实**：
   * - 单批 5 份上限，第 6 份起如实记成「未接收」（保留在 items 里，可重新导入）；
   * - 每个文件自己的状态（pending / uploading / succeeded / failed / unreceived）；
   * - 后续成功不覆盖前面的失败；重试只重置对应文件，不影响同批其它项；
   * - 上传绑定原板面 / 原文件卡 / 任务身份；卡片已被删除或替换时，迟到的成功回执
   *   不关联到任何卡片（记 failed + 原因），绝不错挂到新卡上。
   * 批次状态放在 Pinia store：切换路由（如打开设置再回来）不会销毁，能显示真实进度或恢复入口。
   * ------------------------------------------------------------------ */
  const IMPORT_BATCH_LIMIT = 5;
  const importBatches = ref<Record<string, ImportBatch>>({});
  const latestImportBatchId = ref<string | null>(null);
  /**
   * #46（第八轮，第 11 项）：批次反馈与重试入口**按板面归属**。
   *
   * 旧实现只有一个全局「最近一批」：B 拖入文件、上传期间切到 A，A 仍显示 B 的失败项与
   * 「重试」，点它继续在没有原卡片的 A 上失败。正确口径：每块板面各自记住最近一批；
   * 当前板面没有自己的批次时，公开读取就是 null / 全零 / 不在途（A 不显示 B 的内容）。
   */
  const latestImportBatchByBoard = new Map<string, string>();
  let importBatchSeq = 0;
  function latestBatchIdForBoard(targetBoardId: string): string | null {
    const remembered = latestImportBatchByBoard.get(targetBoardId);
    if (remembered && importBatches.value[remembered]) return remembered;
    // 兜底：按创建顺序找这块板面最后一批（映射丢失 / 恢复场景）
    let found: string | null = null;
    for (const [id, batch] of Object.entries(importBatches.value)) {
      if (batch.boardId === targetBoardId) found = id;
    }
    return found;
  }
  const currentImportBatch = computed<ImportBatch | null>(() => {
    const id = latestBatchIdForBoard(boardId.value);
    return id ? importBatches.value[id] ?? null : null;
  });
  function importFileSupportedLimit(): number {
    return IMPORT_BATCH_LIMIT;
  }
  /** 开始一批导入：超过 5 份的如实标成 unreceived（不是静默丢弃）。 */
  function beginImportBatch(
    targets: { name?: string; cardId?: string | null; taskId?: string | null }[],
    options: { limit?: number; boardId?: string } = {},
  ): ImportBatch {
    const limit =
      typeof options.limit === "number" && options.limit > 0
        ? Math.min(Math.floor(options.limit), IMPORT_BATCH_LIMIT)
        : IMPORT_BATCH_LIMIT;
    const targetBoard = options.boardId ?? boardId.value;
    const id = "imp_" + ++importBatchSeq + "_" + Date.now().toString(36);
    const items: ImportBatchItem[] = (targets ?? []).map((target, index) => ({
      key: "item_" + index,
      name: String(target?.name ?? ""),
      status: index < limit ? "pending" : "unreceived",
      error: null,
      attachmentId: null,
      cardId: target?.cardId ? String(target.cardId) : null,
      boardId: targetBoard,
      taskId: target?.taskId ? String(target.taskId) : null,
    }));
    const batch: ImportBatch = { id, boardId: targetBoard, createdAt: new Date().toISOString(), limit, items };
    importBatches.value = { ...importBatches.value, [id]: batch };
    latestImportBatchId.value = id;
    latestImportBatchByBoard.set(targetBoard, id);
    return batch;
  }
  function importBatchById(batchId: string): ImportBatch | null {
    return importBatches.value[batchId] ?? null;
  }
  /** 当前批次的逐项汇总（「已接收 / 失败 / 未接收 / 进行中」；UI 直接显示）。 */
  const currentImportBatchCounts = computed<ImportBatchCounts>(() =>
    importBatchCounts(currentImportBatch.value),
  );
  /** 当前批次是否还有文件在途（上传中 / 待开始）：跨路由回来后据此显示真实进度或恢复入口。 */
  const hasImportBatchInFlight = computed(() => {
    const counts = currentImportBatchCounts.value;
    return counts.pending + counts.uploading > 0;
  });
  /** 把某一项标记为「上传中」（UI 开始上传时调用；等价于 noteImportItem 的语义子集）。 */
  function markImportItemUploading(batchId: string, itemKey: string): void {
    noteImportItem(batchId, itemKey, { status: "uploading" });
  }
  /**
   * 记录单个文件的结果。终态（succeeded / failed）之后不再被覆盖（后续成功不覆盖前面的失败），
   * 迟到的成功回执若绑定的卡片已经不在了，不许挂到别处，如实记 failed。
   */
  function noteImportItem(
    batchId: string,
    itemKey: string,
    patch: { status: ImportItemStatus; error?: string | null; attachmentId?: string | null; cardId?: string | null },
  ): void {
    const batch = importBatches.value[batchId];
    if (!batch) return;
    const items = batch.items.map((item) => {
      if (item.key !== itemKey) return item;
      if (item.status === "succeeded" || item.status === "failed") return item;
      const nextStatus = patch.status ?? item.status;
      const nextCardId = patch.cardId ?? item.cardId;
      // 迟到绑定守卫：只对「当前板面」的批次生效（别的板面无法在这里核对卡片存在性）
      if (
        nextStatus === "succeeded" &&
        nextCardId &&
        batch.boardId === boardId.value &&
        !(board.value?.cards ?? []).some((card) => card.id === nextCardId && !card.deleted)
      ) {
        return {
          ...item,
          status: "failed" as ImportItemStatus,
          error: "上传回执迟到：原文件卡已被删除或被替换，这次上传没有关联到任何卡片。",
        };
      }
      return {
        ...item,
        status: nextStatus,
        error: nextStatus === "failed" ? patch.error ?? item.error : patch.error ?? null,
        attachmentId: patch.attachmentId ?? item.attachmentId,
        cardId: nextCardId,
      };
    });
    importBatches.value = { ...importBatches.value, [batchId]: { ...batch, items } };
  }
  /** 重试只操作对应文件：把该项退回 pending；同批其它项的状态原样保留。 */
  function retryImportItem(batchId: string, itemKey: string): void {
    const batch = importBatches.value[batchId];
    if (!batch) return;
    const items = batch.items.map((item) =>
      item.key === itemKey && (item.status === "failed" || item.status === "unreceived")
        ? { ...item, status: "pending" as ImportItemStatus, error: null }
        : item,
    );
    importBatches.value = { ...importBatches.value, [batchId]: { ...batch, items } };
  }
  /** 收起/关闭一批的反馈（只影响显示，不改提交范围）。 */
  function dismissImportBatch(batchId?: string): void {
    const id = batchId ?? latestImportBatchId.value;
    if (!id) return;
    // 用户已经放弃这批的恢复入口：内存里的文件句柄一起释放（在飞的回执自带源，不受影响）
    forgetImportItemSources(id);
    const next = { ...importBatches.value };
    delete next[id];
    importBatches.value = next;
    if (latestImportBatchId.value === id) {
      const remaining = Object.keys(next);
      latestImportBatchId.value = remaining.length ? remaining[remaining.length - 1] : null;
    }
    for (const [batchBoardId, batchId] of [...latestImportBatchByBoard]) {
      if (batchId !== id) continue;
      let replacement: string | null = null;
      for (const [candidateId, candidate] of Object.entries(next)) {
        if (candidate.boardId === batchBoardId) replacement = candidateId;
      }
      if (replacement) latestImportBatchByBoard.set(batchBoardId, replacement);
      else latestImportBatchByBoard.delete(batchBoardId);
    }
  }

  /* ------------------------------------------------------------------
   * #46：附件导入的长生命周期执行器（上传 → 等附件可用 → 最终关联）
   *
   * 为什么在 store（Pinia 生命周期 > 页面组件）：用户发起上传后切去设置 / 关闭提示 /
   * 重新进入互动页，页面组件会被卸载。上传、等待与关联如果还留在组件里，成功回执就会丢、
   * 批次项被误标「结果未知」；这里把它们放到与 Pinia 同寿命的执行器，组件只负责选文件与显示。
   *
   * 身份核对（回执到达时逐项核对，任何一项不成立都不写板面）：
   * - 尝试：同一批次项 / 同一张卡上已有更新的尝试 → 旧回执丢弃，不覆盖新关联；
   * - 板面：当前板面不是发起时的原板面 → 不写进「碰巧打开的另一张板」；
   * - 原卡：已被删除 → 不重建；已被另一个操作换了附件 → 不覆盖；
   * - 没有预建卡的导入（拖放批次）只在原板面、回执到达时建卡，每次尝试只建一张。
   * ------------------------------------------------------------------ */
  interface ImportAttemptRecord {
    id: number;
    boardId: string;
    cardId: string | null;
    expectedAttachmentId: string;
    batchId: string | null;
    itemKey: string | null;
    fileName: string;
    sourceKind: "browser_upload" | "desktop_path" | "dropped_path";
    source: ImportSourceToken;
    /** #46：这次尝试复用的已上传附件（重试关联时不再重新上传）。 */
    reuseAttachment?: AttachmentRef | null;
  }

  interface ImportAssociationOutcome {
    ok: boolean;
    cardId: string | null;
    error: string | null;
    superseded: boolean;
    supersededBy: "item" | "card" | null;
  }

  let importAttemptSeq = 0;
  /** 执行中的尝试（回执落定即删除，不长期保留文件句柄）。 */
  const importAttempts = new Map<number, ImportAttemptRecord>();
  /** 每个批次项 / 每张卡当前最新的尝试（迟到回执按它判定是否仍然有效）。 */
  const latestImportAttemptByItem = new Map<string, number>();
  const latestImportAttemptByCard = new Map<string, number>();
  /** 内存里的导入源：关闭提示 / 切路由都不会丢；只有整页刷新才丢。 */
  const importItemSources = new Map<string, ImportSourceToken>();
  const cardImportSources = new Map<string, ImportSourceToken>();
  const runningImportBatches = new Map<string, Promise<void>>();
  /**
   * #46（第六轮）：已经上传成功、但关联 / 保存还没完成的附件事实。
   * 「重试关联」只重试原板关联与保存，复用**第一次取得的附件 ID**，不再重新上传。
   */
  /**
   * #46（第八轮，第 9 项）：可复用的已上传附件必须属于**当前等待恢复的那一次尝试**。
   * 只按「板面 + 卡片 / 批次项」缓存的话，卡片先关联过 old.txt、用户再选 new.txt 上传失败时，
   * 重试会错误复用 old.txt 的附件 ID（根本没有重传用户刚选的文件）；同名不同内容也无法区分。
   * attemptId 就是这次尝试的身份：只有它仍是该卡 / 该项的最新尝试时才允许复用。
   */
  const settledAttachmentByCard = new Map<
    string,
    { attachment: AttachmentRef; fileName: string; attemptId: number }
  >();
  const settledAttachmentByItem = new Map<
    string,
    { attachment: AttachmentRef; fileName: string; attemptId: number }
  >();
  /**
   * #46（第七轮）：**关联已写入板面、等正式保存回执**的批次项。
   *
   * 键是「批次 + 项」；值记下这次关联的归属（原板 / 附件 ID / 卡片），
   * 保存回执到达时按它结算：成功才标「已接收」，失败标失败并保留附件 ID 供重试。
   */
  const awaitingSaveImportItems = new Map<
    string,
    {
      batchId: string;
      itemKey: string;
      boardId: string;
      attachmentId: string | null;
      cardId: string | null;
      /** 这次关联的附件事实：保存回执要用它核对「目标卡上的附件 ID 就是这一份」。 */
      attachment: AttachmentRef | null;
    }
  >();
  const importJobListeners = new Set<(event: ImportJobEvent) => void>();
  /** 单卡关联的真实进度（返回互动页时按这里显示，不再写「结果未知」）。 */
  const cardImportJobs = ref<Record<string, CardImportJobSnapshot>>({});

  function importItemMapKey(batchId: string, itemKey: string): string {
    return batchId + "\u0000" + itemKey;
  }
  function importCardMapKey(targetBoardId: string, cardId: string): string {
    return targetBoardId + "\u0000" + cardId;
  }
  function importNameOfSource(source: ImportSourceToken): string {
    return "file" in source
      ? source.file.name || "未命名材料"
      : source.path.split(/[\\/]/).pop() || "未命名材料";
  }
  function importSourceKindOf(
    source: ImportSourceToken,
  ): "browser_upload" | "desktop_path" | "dropped_path" {
    return "file" in source ? "browser_upload" : source.sourceKind;
  }
  function importErrorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
  }
  /**
   * 导入执行器写板面的唯一入口：走 store 的**公开 commit action**（与界面同一套
   * 撤销栈 / 脏标记 / 保存调度），不另写一条写板面路径。
   */
  let importBoardStore: ReturnType<typeof useInteractiveStore> | null = null;
  function commitImportBoard(next: BoardState, label: string): void {
    const target = importBoardStore ?? (importBoardStore = useInteractiveStore());
    const before = board.value ? contentFingerprint(applyParticipation(board.value)) : "";
    target.commit(next, label);
    const after = board.value ? contentFingerprint(applyParticipation(board.value)) : "";
    /**
     * #46（第七轮）：**关联重试可能内容不变**（同一份附件再次关联，commit 判为重复提交而不排保存），
     * 但这次关联仍需要一次保存回执来结算「关联待保存」。只在 commit 确实没有产生内容变化时
     * 补一次保存调度（新建卡 / 首次关联仍走原路径，不额外多发请求）。
     */
    if (before === after) {
      dirty.value = true;
      if (saveStatus.value !== "saving") saveStatus.value = "saving";
      scheduleSave();
    }
  }
  function cardAttachmentIdOn(targetBoardId: string, cardId: string): string {
    if (targetBoardId !== boardId.value) return "";
    const card = (board.value?.cards ?? []).find((item) => item.id === cardId && !item.deleted);
    return card ? cardAttachmentId(card.meta, "file") : "";
  }

  function emitImportJob(event: ImportJobEvent): void {
    for (const listener of [...importJobListeners]) {
      try {
        listener(event);
      } catch {
        // 显示层的异常不许打断导入本身
      }
    }
  }
  function onImportJob(listener: (event: ImportJobEvent) => void): () => void {
    importJobListeners.add(listener);
    return () => {
      importJobListeners.delete(listener);
    };
  }

  function putCardImportJob(job: CardImportJobSnapshot): void {
    const next = { ...cardImportJobs.value, [String(job.attemptId)]: job };
    const keys = Object.keys(next);
    if (keys.length > 30) {
      // 只保留最近 30 条单卡导入事实（旧的已确认终态没有保留价值）
      const keep = keys
        .map((key) => next[key])
        .sort((a, b) => a.attemptId - b.attemptId)
        .slice(-30);
      const trimmed: Record<string, CardImportJobSnapshot> = {};
      for (const item of keep) trimmed[String(item.attemptId)] = item;
      cardImportJobs.value = trimmed;
      return;
    }
    cardImportJobs.value = next;
  }

  function reportCardJobPhase(attempt: ImportAttemptRecord, phase: ImportJobPhase): void {
    const previous = cardImportJobs.value[String(attempt.id)];
    putCardImportJob({
      attemptId: attempt.id,
      boardId: attempt.boardId,
      cardId: attempt.cardId ?? previous?.cardId ?? "",
      fileName: attempt.fileName,
      sourceKind: attempt.sourceKind,
      phase,
      error: null,
      attachment: previous?.attachment ?? null,
      acknowledged: false,
    });
  }

  function emitCardJobChange(
    attempt: ImportAttemptRecord,
    phase: ImportJobPhase,
    result: ImportJobResult | null,
  ): void {
    emitImportJob({
      attemptId: attempt.id,
      boardId: attempt.boardId,
      cardId: attempt.cardId,
      fileName: attempt.fileName,
      sourceKind: attempt.sourceKind,
      phase,
      result,
    });
  }

  function beginImportAttempt(input: {
    boardId?: string;
    cardId?: string | null;
    expectedAttachmentId?: string | null;
    batchId?: string | null;
    itemKey?: string | null;
    fileName: string;
    source: ImportSourceToken;
    reuseAttachment?: AttachmentRef | null;
  }): ImportAttemptRecord {
    const targetBoard = input.boardId ?? boardId.value;
    const attempt: ImportAttemptRecord = {
      id: ++importAttemptSeq,
      boardId: targetBoard,
      cardId: input.cardId ?? null,
      expectedAttachmentId: input.expectedAttachmentId ?? "",
      batchId: input.batchId ?? null,
      itemKey: input.itemKey ?? null,
      fileName: input.fileName,
      sourceKind: importSourceKindOf(input.source),
      source: input.source,
      reuseAttachment: input.reuseAttachment ?? null,
    };
    importAttempts.set(attempt.id, attempt);
    if (attempt.batchId && attempt.itemKey) {
      latestImportAttemptByItem.set(importItemMapKey(attempt.batchId, attempt.itemKey), attempt.id);
    }
    if (attempt.cardId) {
      latestImportAttemptByCard.set(importCardMapKey(targetBoard, attempt.cardId), attempt.id);
    }
    return attempt;
  }

  /** 这次尝试是否仍是它负责的批次项 / 卡片上最新的尝试。 */
  function attemptValidity(attempt: ImportAttemptRecord): "ok" | "item" | "card" {
    if (attempt.batchId && attempt.itemKey) {
      const latest = latestImportAttemptByItem.get(importItemMapKey(attempt.batchId, attempt.itemKey));
      if (latest !== attempt.id) return "item";
    }
    if (attempt.cardId) {
      const latest = latestImportAttemptByCard.get(importCardMapKey(attempt.boardId, attempt.cardId));
      if (latest !== attempt.id) return "card";
    }
    return "ok";
  }

  /**
   * 在原板面建一张文件卡并把附件关联一次写进去（没有预建卡的导入：回执到达时建，
   * 绝不在别的板面建；只产生一次板面改动 / 一次撤销记录）。
   */
  function createImportFileCard(name: string, settled: AttachmentRef): string | null {
    const current = board.value;
    if (!current) return null;
    const seed = defaultCardSeed("file");
    const area = readBoardArea();
    const slot = area
      ? planNewCardSlot({
          size: NEW_CARD_SIZE,
          area,
          cards: current.cards.filter((card) => !card.deleted),
        })
      : null;
    const before = new Set(current.cards.map((card) => card.id));
    const meta = mergeAttachmentIntoMeta(
      { ...(seed.meta ?? {}), name: name || "未命名材料" },
      settled,
      "file",
    );
    commitImportBoard(
      addCard(current, {
        kind: "file",
        content: seed.content,
        meta,
        ...(slot ? { x: slot.x, y: slot.y, w: slot.w, h: slot.h } : {}),
      }),
      "添加文件：" + (name || "未命名材料"),
    );
    const created = board.value?.cards.find((card) => !before.has(card.id));
    return created?.id ?? null;
  }

  /**
   * 回执核对：尝试 / 板面 / 原卡 / 原关联目标全部仍然有效才写板面。
   *
   * #46：板面这一项核对的是**已加载的原板面内容**，不是「boardId 恰好等于原板面」：
   * - 原板面还在读（切回 A 但 A 还没读到）→ 等它落定再判定，已上传的附件与本次操作身份都保留；
   * - 内存里的内容不是原板面读到过的（例如读取失败留下的空占位）→ 不写板面，如实结束这次回执。
   */
  async function applyImportAssociation(
    attempt: ImportAttemptRecord,
    settled: AttachmentRef,
  ): Promise<ImportAssociationOutcome> {
    const validity = attemptValidity(attempt);
    if (validity === "item") {
      return {
        ok: false,
        cardId: attempt.cardId,
        error: "这次上传已被同一份文件更新的尝试取代，回执没有写入板面。",
        superseded: true,
        supersededBy: "item",
      };
    }
    if (validity === "card") {
      return {
        ok: false,
        cardId: attempt.cardId,
        error: "这张卡上已有更新的关联尝试，这次上传没有覆盖新的关联。",
        superseded: true,
        supersededBy: "card",
      };
    }
    if (settled.state !== "ready") {
      return {
        ok: false,
        cardId: attempt.cardId,
        error:
          "附件「" +
          settled.name +
          "」当前不可用：" +
          stateText(settled) +
          (settled.error ? "（" + settled.error + "）" : ""),
        superseded: false,
        supersededBy: null,
      };
    }
    // #46：回执到达时当前板面不是原板面 —— 绝不写进「碰巧打开的另一张板」
    if (boardId.value !== attempt.boardId) {
      return {
        ok: false,
        cardId: attempt.cardId,
        error:
          "回执到达时当前板面不是发起上传时的原板面（" +
          attempt.boardId +
          "），这次上传没有写进板面；回到原板面后可以重试关联。",
        superseded: false,
        supersededBy: null,
      };
    }
    /**
     * #46：原板面还在读（切回 A 但 A 还没读到）→ 等它落定再判定。
     *
     * 已上传的附件与本次操作身份都保留：原板面可用后继续关联，不需要重新选文件 / 重新上传。
     * 等待期间板面被切走、或读取失败留下空占位 → 按真实情况结束这次回执（不写板面）。
     */
    if (!boardContentIsLoaded(attempt.boardId)) {
      const ready = await waitForBoardReady(attempt.boardId);
      if (!ready) {
        return {
          ok: false,
          cardId: attempt.cardId,
          error:
            boardId.value !== attempt.boardId
              ? "回执到达时当前板面不是发起上传时的原板面（" +
                attempt.boardId +
                "），这次上传没有写进板面；回到原板面后可以重试关联。"
              : "原板面（" +
                attempt.boardId +
                "）还没有读到可用内容，这次上传没有写进板面；原板面读取成功后可以重试关联。",
          superseded: false,
          supersededBy: null,
        };
      }
    }
    // 等待期间可能已经有更新的尝试接手：真正写入前再核对一次（沿用 attemptValidity）
    const validityAfterWait = attemptValidity(attempt);
    if (validityAfterWait !== "ok") {
      return {
        ok: false,
        cardId: attempt.cardId,
        error:
          validityAfterWait === "item"
            ? "这次上传已被同一份文件更新的尝试取代，回执没有写入板面。"
            : "这张卡上已有更新的关联尝试，这次上传没有覆盖新的关联。",
        superseded: true,
        supersededBy: validityAfterWait,
      };
    }
    // 等待期间板面可能又被切走：写入前再核对一次身份
    if (boardId.value !== attempt.boardId || !boardContentIsLoaded(attempt.boardId)) {
      return {
        ok: false,
        cardId: attempt.cardId,
        error:
          "回执到达时当前板面不是发起上传时的原板面（" +
          attempt.boardId +
          "），这次上传没有写进板面；回到原板面后可以重试关联。",
        superseded: false,
        supersededBy: null,
      };
    }
    const existingCard = attempt.cardId
      ? (board.value?.cards ?? []).find((item) => item.id === attempt.cardId && !item.deleted) ?? null
      : null;
    if (attempt.cardId && !existingCard) {
      // 原卡已删除：不许凭一条迟到回执重建用户删掉的卡
      return {
        ok: false,
        cardId: attempt.cardId,
        error: "原文件卡已不存在（可能被删除或替换），这次上传没有关联到任何卡片。",
        superseded: false,
        supersededBy: null,
      };
    }
    const targetBoard = board.value;
    if (!targetBoard) {
      return {
        ok: false,
        cardId: attempt.cardId,
        error: "板面已经不可用，这次上传没有关联到任何卡片。",
        superseded: false,
        supersededBy: null,
      };
    }
    let targetCardId: string | null = null;
    if (existingCard) {
      const currentTarget = cardAttachmentId(existingCard.meta, "file");
      if (currentTarget !== attempt.expectedAttachmentId) {
        // 原关联目标已被别的操作换掉：迟到回执不覆盖新的附件
        return {
          ok: false,
          cardId: existingCard.id,
          error: "卡片上的附件已经被另一次操作替换，这次上传没有覆盖它。",
          superseded: false,
          supersededBy: null,
        };
      }
      const meta = mergeAttachmentIntoMeta(existingCard.meta, settled, "file");
      commitImportBoard(updateCard(targetBoard, existingCard.id, { meta }), "关联附件：" + settled.name);
      targetCardId = existingCard.id;
    } else {
      // 没有预建卡：现在（回执到达时）在原板面建卡，并把关联一次性写进去
      targetCardId = createImportFileCard(settled.name || attempt.fileName, settled);
      if (!targetCardId) {
        return {
          ok: false,
          cardId: null,
          error: "原板面当前不能建卡（板面读取失败或只读），这次上传没有关联到任何卡片。",
          superseded: false,
          supersededBy: null,
        };
      }
    }
    const applied = (board.value?.cards ?? []).find((item) => item.id === targetCardId && !item.deleted);
    if (!applied || cardAttachmentId(applied.meta, "file") !== (settled.attachmentId || settled.id)) {
      return {
        ok: false,
        cardId: targetCardId,
        error:
          "板面当前不能编辑" +
          (boardEditBlockedReason.value ? "：" + boardEditBlockedReason.value : "") +
          "，这次上传没有关联到卡片。",
        superseded: false,
        supersededBy: null,
      };
    }
    return { ok: true, cardId: targetCardId, error: null, superseded: false, supersededBy: null };
  }

  async function executeImportAttempt(
    attempt: ImportAttemptRecord,
    source: ImportSourceToken,
  ): Promise<ImportJobResult> {
    const base: ImportJobResult = {
      attemptId: attempt.id,
      boardId: attempt.boardId,
      cardId: attempt.cardId,
      attachment: null,
      ok: false,
      error: null,
      needsReselect: false,
      superseded: false,
      supersededBy: null,
    };
    let settled: AttachmentRef | null = null;
    try {
      if (attempt.reuseAttachment) {
        settled = attempt.reuseAttachment;
      } else {
        const created =
          "path" in source
            ? await registerSourceAttachment(source.path, source.sourceKind)
            : await uploadAttachment(source.file, { sourceKind: "browser_upload" });
        if (!attempt.batchId) {
          // 单卡关联：上传已完成，正在等附件可用（真实进度，返回页面后也按它显示）
          reportCardJobPhase(attempt, "processing");
          emitCardJobChange(attempt, "processing", null);
        }
        settled = await waitUntilSettled(created);
      }
      /**
       * 上传成功即记住附件事实：后续关联 / 保存失败时重试复用同一份，不再上传第二次。
       *
       * #46（第八轮，第 9 项）：只有**这次尝试仍然有效**（没有被同卡 / 同项更新的尝试取代）
       * 才写缓存 —— 迟到的旧上传回执不许覆盖新尝试的附件事实，也不许成为后续重试的来源。
       */
      if (attemptValidity(attempt) === "ok") {
        if (attempt.batchId && attempt.itemKey) {
          settledAttachmentByItem.set(importItemMapKey(attempt.batchId, attempt.itemKey), {
            attachment: settled,
            fileName: attempt.fileName,
            attemptId: attempt.id,
          });
        } else if (attempt.cardId) {
          settledAttachmentByCard.set(importCardMapKey(attempt.boardId, attempt.cardId), {
            attachment: settled,
            fileName: attempt.fileName,
            attemptId: attempt.id,
          });
        }
      }
      const outcome = await applyImportAssociation(attempt, settled);
      return { ...base, ...outcome, attachment: settled };
    } catch (error) {
      return { ...base, attachment: settled, error: importErrorText(error) };
    }
  }

  function finishImportAttempt(attempt: ImportAttemptRecord, result: ImportJobResult): void {
    importAttempts.delete(attempt.id);
    if (attempt.batchId && attempt.itemKey) {
      const ownsItem =
        latestImportAttemptByItem.get(importItemMapKey(attempt.batchId, attempt.itemKey)) === attempt.id;
      if (!ownsItem) return; // 更新的尝试拥有这一项：旧回执连状态都不写
      if (result.ok) {
        /**
         * #46（第七轮）：**关联写入板面 ≠ 保存成功**。
         *
         * 缺陷：这里无条件标 succeeded，写入（PUT）失败时批次项照样显示「已接收」，
         * 而板面并没有保存成功。正确口径与单卡一致：原板就是当前板面、且这次关联带来的
         * 候选还没被保存确认时，先标「关联待保存」，由原板保存回执结算
         * （settleCardImportSaveForBoard）；保存失败则标 failed 并保留附件 ID。
         */
        const awaitingSave = boardId.value === attempt.boardId && dirty.value && saveStatus.value !== "saved";
        noteImportItem(attempt.batchId, attempt.itemKey, {
          status: awaitingSave ? "awaiting_save" : "succeeded",
          attachmentId: result.attachment?.id ?? null,
          cardId: result.cardId,
        });
        if (awaitingSave) {
          awaitingSaveImportItems.set(importItemMapKey(attempt.batchId, attempt.itemKey), {
            batchId: attempt.batchId,
            itemKey: attempt.itemKey,
            boardId: attempt.boardId,
            attachmentId: result.attachment?.id ?? null,
            cardId: result.cardId,
            attachment: result.attachment ?? null,
          });
        } else {
          importItemSources.delete(importItemMapKey(attempt.batchId, attempt.itemKey));
        }
      } else if (result.supersededBy !== "item") {
        noteImportItem(attempt.batchId, attempt.itemKey, {
          status: "failed",
          error: result.error,
          attachmentId: result.attachment?.id ?? null,
          cardId: result.cardId,
        });
      }
      return;
    }
    // 单卡关联：把真实终态留给界面（返回互动页时显示一次）并通知当前界面
    /**
     * #46（第六轮）：关联写入板面 ≠ 保存成功。原板就是当前板面且有未保存改动时，
     * 先显示「关联待保存」，等这次候选的保存回执再决定成功 / 失败（失败可复用附件重试）。
     */
    /**
     * #46（第七轮）：判定口径与批次项一致 —— **原板就是当前板面、且这次关联带来的候选
     * 还没被保存确认**时才是「关联待保存」。
     *
     * 缺陷：旧实现额外排除了 saveStatus === "error"，于是「上一次保存失败后重试关联」时
     * 关联被直接标成 succeeded（保存回执还没到就发了成功提示）。失败态恰恰是最需要
     * 「待保存」语义的时候：关联写进了板面，但还没有任何一次保存确认它。
     */
    const awaitingSave =
      result.ok &&
      boardId.value === attempt.boardId &&
      dirty.value &&
      saveStatus.value !== "saved";
    putCardImportJob({
      attemptId: attempt.id,
      boardId: attempt.boardId,
      cardId: result.cardId ?? attempt.cardId ?? "",
      fileName: attempt.fileName,
      sourceKind: attempt.sourceKind,
      phase: result.ok ? (awaitingSave ? "processing" : "succeeded") : "failed",
      error: result.error,
      attachment: result.attachment,
      acknowledged: result.superseded,
      awaitingSave,
      pendingAttachment: awaitingSave ? result.attachment : null,
    });
    if (!result.superseded) {
      /**
       * #46（第七轮）：**关联待保存时不许发成功事件**。
       *
       * 缺陷：这里按 result.ok 直接发 succeeded，界面（AddMenu）于是显示「已关联附件」，
       * 而正式保存回执还没到、甚至可能失败。正确口径：待保存发 processing（真实进度），
       * 只有原板保存回执确认后才由 settleCardImportSaveForBoard 结算成成功 / 失败。
       */
      emitCardJobChange(attempt, awaitingSave ? "processing" : result.ok ? "succeeded" : "failed", result);
    }
  }

  /** #46：记下批次项的文件源（关闭面板 / 切路由都不丢，重试不必重新选文件）。 */
  function setImportItemSource(batchId: string, itemKey: string, source: ImportSourceToken): void {
    importItemSources.set(importItemMapKey(batchId, itemKey), source);
  }
  function forgetImportItemSources(batchId: string): void {
    const prefix = importItemMapKey(batchId, "");
    for (const key of [...importItemSources.keys()]) {
      if (key.startsWith(prefix)) importItemSources.delete(key);
    }
  }
  function importItemSourceFor(batchId: string, itemKey: string): ImportSourceToken | null {
    return importItemSources.get(importItemMapKey(batchId, itemKey)) ?? null;
  }

  /**
   * 处理某个批次项：真实上传 → 等附件可用 → 建卡 / 关联 → 把回执写回批次事实。
   * 只操作这一项，同批其它项的状态原样保留；执行不依赖任何组件是否还挂着。
   */
  async function runImportItem(
    batchId: string,
    itemKey: string,
    options: { source?: ImportSourceToken } = {},
  ): Promise<ImportJobResult> {
    const batch = importBatches.value[batchId];
    const item = batch?.items.find((entry) => entry.key === itemKey) ?? null;
    const failed = (error: string, extra: Partial<ImportJobResult> = {}): ImportJobResult => ({
      attemptId: -1,
      boardId: batch?.boardId ?? boardId.value,
      cardId: item?.cardId ?? null,
      attachment: null,
      ok: false,
      error,
      needsReselect: false,
      superseded: false,
      supersededBy: null,
      ...extra,
    });
    if (!batch || !item) return failed("导入批次或文件项已经不在了。");
    if (item.status === "succeeded") return failed("", { ok: true });
    if (item.status === "failed" || item.status === "unreceived") {
      // 重试只重置这一项（失败 / 未接收都允许重新导入），其它项不动
      retryImportItem(batchId, itemKey);
    }
    if (options.source) setImportItemSource(batchId, itemKey, options.source);
    const source = options.source ?? importItemSourceFor(batchId, itemKey);
    if (!source) {
      const error = "内存里已经没有这份文件（页面刷新过），需要重新选择这份文件才能导入。";
      noteImportItem(batchId, itemKey, { status: "failed", error });
      return failed(error, { needsReselect: true });
    }
    const targetBoard = item.boardId || batch.boardId;
    const cardId = item.cardId ?? null;
    const itemMapKey = importItemMapKey(batchId, itemKey);
    const settledBefore = settledAttachmentByItem.get(itemMapKey);
    /**
     * #46（第八轮，第 9 项）：只有这份已上传附件属于**这一项当前最新的一次尝试**才复用。
     * 上传本身失败时最新尝试不是它 —— 重试必须重传当前文件源（同名不同内容也不许混用）。
     */
    const previousLatestAttempt = latestImportAttemptByItem.get(itemMapKey) ?? null;
    const reuseAttachment =
      settledBefore && settledBefore.attemptId === previousLatestAttempt ? settledBefore.attachment : null;
    const attempt = beginImportAttempt({
      boardId: targetBoard,
      cardId,
      expectedAttachmentId: cardId ? cardAttachmentIdOn(targetBoard, cardId) : "",
      batchId,
      itemKey,
      fileName: item.name || importNameOfSource(source),
      source,
      reuseAttachment,
    });
    noteImportItem(batchId, itemKey, { status: "uploading" });
    const result = await executeImportAttempt(attempt, source);
    finishImportAttempt(attempt, result);
    return result;
  }

  /**
   * 顺序处理一批里仍为 pending 的项（单项失败只影响它自己，后面照常继续）。
   * 幂等：同一批重复调用返回同一个在飞的执行，不会把同一份文件上传两次。
   */
  function runImportBatch(batchId: string): Promise<void> {
    const existing = runningImportBatches.get(batchId);
    if (existing) return existing;
    const run = (async () => {
      for (;;) {
        const batch = importBatches.value[batchId];
        if (!batch) return;
        const next = batch.items.find((item) => item.status === "pending");
        if (!next) return;
        await runImportItem(batchId, next.key);
      }
    })();
    const tracked = run
      .catch(() => {
        // 单项异常已在 runImportItem 内部落成失败事实；整批不因此中断
      })
      .finally(() => {
        runningImportBatches.delete(batchId);
      });
    runningImportBatches.set(batchId, tracked);
    return tracked;
  }

  /**
   * 单卡附件关联（已有文件卡的添加 / 替换）：上传、等待与关联都在 store 里执行。
   * 页面组件只负责选文件与显示，卸载不会让成功回执丢失。
   */
  function startCardAttachment(options: {
    cardId: string;
    source: ImportSourceToken;
    reuseAttachment?: AttachmentRef | null;
  }): { attemptId: number; done: Promise<ImportJobResult> } {
    const targetBoard = boardId.value;
    const cardId = options.cardId;
    const source = options.source;
    const attempt = beginImportAttempt({
      boardId: targetBoard,
      cardId,
      expectedAttachmentId: cardAttachmentIdOn(targetBoard, cardId),
      fileName: importNameOfSource(source),
      source,
      reuseAttachment: options.reuseAttachment ?? null,
    });
    cardImportSources.set(importCardMapKey(targetBoard, cardId), source);
    reportCardJobPhase(attempt, "uploading");
    const done = (async () => {
      const result = await executeImportAttempt(attempt, source);
      finishImportAttempt(attempt, result);
      return result;
    })();
    return { attemptId: attempt.id, done };
  }

  /**
   * 返回页面后的「重试关联」：
   * - 已经取得可用附件 ID 时**只重试原板关联与保存**，复用第一次上传的附件，不再上传第二次；
   * - 还没有附件事实时才需要内存里的文件源（整页刷新后才会丢）。
   */
  /**
   * #46（第七轮）：这张卡是否已经**上传成功过附件**（有可复用的附件 ID）。
   * 真实界面上的「失败后重试」用它在两种入口间选择：
   * - 有附件 ID → 「重试关联」（复用首次上传的附件，不重新选文件）；
   * - 上传本身失败（还没有附件 ID）→ 原有「重新选择文件」。
   */
  function reusableSettledForCard(cardId: string): { attachment: AttachmentRef; fileName: string } | null {
    if (!cardId) return null;
    const mapKey = importCardMapKey(boardId.value, cardId);
    const settled = settledAttachmentByCard.get(mapKey);
    if (!settled) return null;
    /**
     * #46（第八轮，第 9 项）：只有这份附件属于**这张卡当前最新的一次尝试**才能复用。
     * 用户刚选的 new.txt 上传失败时，最新尝试已经不是 old.txt 那一次 —— 缓存事实失效，
     * 重试必须重新上传当前文件源，而不是拿 old.txt 的附件 ID 冒充替换成功。
     */
    const latest = latestImportAttemptByCard.get(mapKey);
    return latest === settled.attemptId ? settled : null;
  }

  function hasReusableAttachment(cardId: string): boolean {
    return reusableSettledForCard(cardId) !== null;
  }

  /**
   * 这张卡的「重试关联」现在是否能直接跑起来：已有附件 ID，或内存里还留着这份文件源。
   * 返回页面后的恢复入口用它决定是否还需要用户重新选文件。
   */
  function canRetryCardAttachment(cardId: string): boolean {
    if (!cardId) return false;
    const key = importCardMapKey(boardId.value, cardId);
    // 有属于当前尝试的已上传附件（只重试关联），或内存里还有用户刚选的文件源（重传）
    return reusableSettledForCard(cardId) !== null || cardImportSources.has(key);
  }

  function retryCardAttachment(cardId: string): boolean {
    if (!cardId) return false;
    const card = (board.value?.cards ?? []).find((item) => item.id === cardId && !item.deleted);
    if (!card) return false;
    const key = importCardMapKey(boardId.value, cardId);
    const settled = reusableSettledForCard(cardId);
    const source = cardImportSources.get(key);
    if (!source && !settled) return false;
    /**
     * #46（第八轮，第 9 项）：能复用「当前尝试」的已上传附件就只重试关联；
     * 否则（例如用户刚选的新文件上传失败）必须沿用它仍在内存里的文件源重新上传。
     * 文件源也没有时才要求重新选择文件（返回 false 由界面走选文件入口）。
     */
    if (!source && !settled) return false;
    startCardAttachment({
      cardId,
      source: (source ?? { file: new File([], settled?.fileName ?? "retry") }) as ImportSourceToken,
      reuseAttachment: settled?.attachment ?? null,
    });
    return true;
  }

  /** 当前板面上正在上传 / 等待可用的单卡关联（返回互动页时显示真实进度）。 */
  const activeCardImportForBoard = computed<CardImportJobSnapshot | null>(() => {
    const jobs = Object.values(cardImportJobs.value)
      .filter(
        (job) =>
          job.boardId === boardId.value && (job.phase === "uploading" || job.phase === "processing"),
      )
      .sort((a, b) => b.attemptId - a.attemptId);
    return jobs[0] ?? null;
  });

  /** 离开期间已经落定、还没被界面展示过的单卡关联结果（返回时如实显示一次）。 */
  function unacknowledgedCardImportForBoard(
    targetBoardId: string = boardId.value,
  ): CardImportJobSnapshot | null {
    const jobs = Object.values(cardImportJobs.value)
      .filter(
        (job) =>
          job.boardId === targetBoardId &&
          (job.phase === "succeeded" || job.phase === "failed") &&
          !job.acknowledged,
      )
      .sort((a, b) => b.attemptId - a.attemptId);
    return jobs[0] ?? null;
  }

  /**
   * #46（第六轮）：原板候选的正式保存回执到了 —— 结算「关联待保存」的单卡导入结果。
   * 成功才显示「已关联附件」；失败保留附件事实与可执行的重试入口。
   */
  /** 保存回执里的板面状态是否已经包含「这张卡 + 这个附件 ID」的关联。 */
  function savedStateHasAttachment(
    savedState: BoardState | null | undefined,
    cardId: string | null,
    attachment: AttachmentRef | null,
  ): boolean {
    if (!savedState || !cardId) return false;
    const card = (savedState.cards ?? []).find((item) => item.id === cardId && !item.deleted);
    if (!card) return false;
    const wanted = attachment ? attachment.attachmentId || attachment.id : "";
    if (!wanted) return false;
    return cardAttachmentId(card.meta, "file") === wanted;
  }

  /**
   * 这块板面**当前候选**里这张卡是否仍关联着这个附件（撤销 / 替换后就不再是）。
   * 优先读当前板面内容，其次读它自己的保存会话（切走时）。
   */
  function candidateHasAttachment(
    targetBoardId: string,
    cardId: string | null,
    attachment: AttachmentRef | null,
  ): boolean {
    if (!cardId) return false;
    const wanted = attachment ? attachment.attachmentId || attachment.id : "";
    if (!wanted) return false;
    const state =
      boardId.value === targetBoardId && boardContentIsLoaded(targetBoardId)
        ? board.value
        : boardSaveSessions.get(targetBoardId)?.board ?? null;
    if (!state) return false;
    return savedStateHasAttachment(state, cardId, attachment);
  }

  function settleCardImportSaveForBoard(
    targetBoardId: string,
    ok: boolean,
    error: string | null = null,
    /**
     * #46（第七轮）：后端保存回执里的板面状态。成功结算必须用它核对
     * 「目标卡的附件 ID 是否就是这次关联的附件」——旧保存（快照里还没有这次关联）
     * 返回成功时，继续显示待保存，不冒充成功。
     */
    savedState: BoardState | null = null,
    /**
     * #46（第八轮，第 10 项）：**这次保存请求自己的候选快照**。
     * 失败只能结算「请求里真的包含这张卡 + 这个附件」的关联：一份不含新附件的旧保存失败，
     * 不许把刚关联上、只等后续保存的新附件标成失败。
     */
    candidateState: BoardState | null = null,
  ): void {
    const jobs = { ...cardImportJobs.value };
    let changed = false;
    /** 这次回执结算掉的条目：只给它们发事件（不重复展示早已落定的终态）。 */
    const settledNow: CardImportJobSnapshot[] = [];
    for (const [key, job] of Object.entries(jobs)) {
      if (job.boardId !== targetBoardId || !job.awaitingSave) continue;
      const keptAttachment = job.pendingAttachment ?? job.attachment;
      /**
       * 成功回执必须证明「这张卡与这个附件的关系已经落库」。
       * 快照里还没有这次关联（或附件 ID 对不上、卡片已删除）→ 保持「关联待保存」，
       * 由后续真正包含这次关联的保存回执结算（绝不用旧回执冒充成功）。
       */
      if (ok) {
        // 回执证明这次关联已落库
        if (!savedStateHasAttachment(savedState, job.cardId, keptAttachment)) continue;
        /**
         * #46（第八轮，第 10/12 项）：用户已经撤销 / 替换了这次关联（当前候选里没有了）——
         * 迟到的旧保存成功回执不许把它复活成成功；它已经被撤销流程如实结束。
         * 只有能读到原板面候选时才按它核对（读不到时退回回执核对，不误伤正常成功）。
         */
        const candidateReadable =
          (boardId.value === targetBoardId && boardContentIsLoaded(targetBoardId)) ||
          boardSaveSessions.has(targetBoardId);
        if (candidateReadable && !candidateHasAttachment(targetBoardId, job.cardId, keptAttachment)) {
          continue;
        }
      } else if (candidateState && !savedStateHasAttachment(candidateState, job.cardId, keptAttachment)) {
        // 失败请求本身不含这次关联：继续「关联待保存」，等真正包含它的保存回执
        continue;
      }
      const settled = {
        ...job,
        phase: (ok ? "succeeded" : "failed") as CardImportJobSnapshot["phase"],
        awaitingSave: false,
        error: ok ? null : (error ?? "关联已写入板面，但保存没有完成"),
        pendingAttachment: ok ? null : keptAttachment,
      };
      jobs[key] = settled;
      settledNow.push(settled);
      changed = true;
    }
    if (changed) {
      cardImportJobs.value = jobs;
      /**
       * #46（第七轮）：保存回执就是这次关联的结算 —— **当前板面**正在看这条提示时，
       * 立即从「正在处理 / 关联待保存」更新成成功或可重试失败（不需要切板或重进页面）。
       */
      for (const job of settledNow) {
        emitImportJob({
          attemptId: job.attemptId,
          boardId: job.boardId,
          cardId: job.cardId || null,
          fileName: job.fileName,
          sourceKind: job.sourceKind,
          phase: ok ? "succeeded" : "failed",
          result: {
            attemptId: job.attemptId,
            boardId: job.boardId,
            cardId: job.cardId || null,
            attachment: keptAttachmentOf(job),
            ok,
            error: ok ? null : (error ?? "关联已写入板面，但保存没有完成"),
            needsReselect: false,
            superseded: false,
            supersededBy: null,
          },
        });
      }
    }
    /**
     * #46（第七轮）：**批量导入的批次项**同样以保存回执为准。
     *
     * 缺陷：批次项只看关联结果就标「已接收」，写入失败时界面照样显示成功。
     * 这里按同一份事实结算：成功 → succeeded；失败 → failed（保留附件 ID 与重试入口）。
     */
    for (const [key, entry] of [...awaitingSaveImportItems]) {
      if (entry.boardId !== targetBoardId) continue;
      /**
       * 成功结算同样要用**后端保存回执**核对「这张卡与这个附件 ID 的关系确实落库」；
       * 旧保存（快照里还没有这次关联）返回成功时继续保持「关联待保存」。
       */
      if (ok) {
        if (!savedStateHasAttachment(savedState, entry.cardId, entry.attachment)) continue;
        const candidateReadable =
          (boardId.value === targetBoardId && boardContentIsLoaded(targetBoardId)) ||
          boardSaveSessions.has(targetBoardId);
        if (candidateReadable && !candidateHasAttachment(targetBoardId, entry.cardId, entry.attachment)) {
          continue;
        }
      } else if (candidateState && !savedStateHasAttachment(candidateState, entry.cardId, entry.attachment)) {
        // 失败请求不含这次关联：保持「关联待保存」，等后续包含它的保存
        continue;
      }
      awaitingSaveImportItems.delete(key);
      noteImportItem(entry.batchId, entry.itemKey, {
        status: ok ? "succeeded" : "failed",
        error: ok ? null : (error ?? "关联已写入板面，但保存没有完成"),
        attachmentId: entry.attachmentId,
        cardId: entry.cardId,
      });
      if (ok) importItemSources.delete(key);
    }
  }

  /** 单卡导入快照里这次关联/保存可复用的附件事实。 */
  function keptAttachmentOf(job: CardImportJobSnapshot): AttachmentRef | null {
    return job.pendingAttachment ?? job.attachment;
  }

  /**
   * #46（第八轮，第 12 项）：板面候选变化后核对「附件关联是否还在」。
   *
   * 反例：文件已上传、关联还没保存时用户点「撤销」—— 卡片回到关联前，顶栏随后显示已保存，
   * 但附件提示一直停在「处理中」（awaitingSave 只由保存回执结束）。
   * 正确口径：候选里已经没有「这张卡 + 这个附件」的对应关系（用户撤销 / 取消 / 删除 /
   * 替换）时，立刻结束旧尝试的等待；旧保存回执迟到也不许把它复活成成功。
   * 用户重做 / 重新关联让关系再次出现时，重新进入「关联待保存」，等包含它的保存回执结算。
   */
  function reconcileCardImportAssociations(state: BoardState | null): void {
    const currentBoard = boardId.value;
    if (!state) return;
    const attachmentIdOn = (cardId: string | null): string => {
      if (!cardId) return "";
      const card = (state.cards ?? []).find((item) => item.id === cardId && !item.deleted) ?? null;
      return card ? cardAttachmentId(card.meta, "file") : "";
    };
    const jobs = { ...cardImportJobs.value };
    let changed = false;
    for (const [key, job] of Object.entries(jobs)) {
      if (job.boardId !== currentBoard) continue;
      const kept = keptAttachmentOf(job);
      const keptId = kept ? kept.attachmentId || kept.id : "";
      if (!keptId) continue;
      const currentId = attachmentIdOn(job.cardId);
      const waiting =
        Boolean(job.awaitingSave) || job.phase === "processing" || job.phase === "uploading";
      if (waiting && currentId !== keptId) {
        const ended: CardImportJobSnapshot = {
          ...job,
          phase: "failed",
          awaitingSave: false,
          error: "这次附件关联已经被撤销或替换，不再等待保存",
          pendingAttachment: kept,
          acknowledged: true,
        };
        jobs[key] = ended;
        changed = true;
        emitImportJob({
          attemptId: ended.attemptId,
          boardId: ended.boardId,
          cardId: ended.cardId || null,
          fileName: ended.fileName,
          sourceKind: ended.sourceKind,
          phase: "failed",
          result: {
            attemptId: ended.attemptId,
            boardId: ended.boardId,
            cardId: ended.cardId || null,
            attachment: kept,
            ok: false,
            error: ended.error,
            needsReselect: false,
            superseded: false,
            supersededBy: null,
          },
        });
      } else if (
        !waiting &&
        job.phase === "failed" &&
        currentId === keptId &&
        String(job.error ?? "").includes("不再等待保存")
      ) {
        // 用户重做 / 重新关联：关系回来了 → 重新等待包含它的保存回执
        const rearmed: CardImportJobSnapshot = {
          ...job,
          phase: "processing",
          awaitingSave: true,
          error: null,
          acknowledged: false,
        };
        jobs[key] = rearmed;
        changed = true;
        emitImportJob({
          attemptId: rearmed.attemptId,
          boardId: rearmed.boardId,
          cardId: rearmed.cardId || null,
          fileName: rearmed.fileName,
          sourceKind: rearmed.sourceKind,
          phase: "processing",
          result: null,
        });
      }
    }
    if (changed) cardImportJobs.value = jobs;
    /**
     * 批量项：同样在候选里没有这次关联时结束等待（保留附件 ID 供重试 / 重做复用）。
     */
    for (const [key, entry] of [...awaitingSaveImportItems]) {
      if (entry.boardId !== currentBoard) continue;
      const keptId = entry.attachment ? entry.attachment.attachmentId || entry.attachment.id : "";
      if (!keptId) continue;
      const currentId = attachmentIdOn(entry.cardId);
      if (currentId === keptId) continue;
      awaitingSaveImportItems.delete(key);
      noteImportItem(entry.batchId, entry.itemKey, {
        status: "failed",
        error: "这次附件关联已经被撤销或替换，不再等待保存",
        attachmentId: entry.attachmentId,
        cardId: entry.cardId,
      });
    }
  }

  /** 终态已经展示过：下次返回页面不再重复弹。 */
  function acknowledgeCardImport(attemptId: number): void {
    const key = String(attemptId);
    const job = cardImportJobs.value[key];
    if (!job || job.acknowledged) return;
    cardImportJobs.value = { ...cardImportJobs.value, [key]: { ...job, acknowledged: true } };
  }

  /* ------------------------------------------------------------------
   * #26：待确认任务事件 → 无需刷新即可同步虚线卡与任务数
   *
   * 事件由后端 SSE 发出（i-submit：INTERACTIVE_INTENTS_CHANGED），订阅在页面/事件层；
   * store 这里是**幂等应用**：按 intent_id upsert（同一 intent 后续事件覆盖状态），
   * 不按事件数量累加，重复投递 / 重连补发不会产生重复卡。
   * 未知 intent（还没有视图行）不编造卡片：记下来后合并刷新一次权威快照。
   * 应用它不重置用户视图/焦点：只改数据，不碰画布视口、选择、面板开合。
   * ------------------------------------------------------------------ */
  /* ------------------------------------------------------------------
   * #2（QIO 0.38）：板面内容变了 → 复用既有读取，自动补上成果卡
   *
   * 缺口：执行记录靠 INTERACTIVE_INTENTS_CHANGED / TURN_END 更新，但**板面卡片**
   * 没有任何刷新路径 —— 执行完成后成果卡要手动刷新页面才出现。
   *
   * 口径（本文件是唯一入口）：
   * - 事件带 board_version（board_states.seq）时按**已采用版本**去重：<= 已采用读取的
   *   seq 直接跳过，旧事件绝不把板面回退；读取失败 / 没采纳的事件不算「已处理」，
   *   同一版本再次到达时必须还能重新读取；
   * - 去抖合并：同一批事件只发一次读取，读取本身走 refreshBoardFromServer 里既有的
   *   版本核对 / 草稿合并 / 视口不动逻辑；飞行期间到达的更高版本在本次落定后补读；
   * - 刷新状态按板面归属：旧板面的待执行任务不能阻塞新板面，切板时一并清理；
   * - 非当前板面不写、也不主动读（不把别的板内容放进当前板）；切过去时按既有切换逻辑重新读取；
   * - TURN_END 作为事件丢失时的兜底：没有版本，只对已经读过的板面发一次合并读取。
   * ------------------------------------------------------------------ */
  /**
   * 每块板面**自己的**自动刷新状态。
   *
   * 缺陷（QIO 0.38 专项返修）：旧实现是一个全局单一定时器 + 一张「已经见过的最大事件版本」
   * 表 —— 前者让 A 板待执行的 120ms 去抖吞掉 B 板的刷新请求，后者在读取**成功之前**就把
   * 事件版本记成已处理，读取失败后同一版本的更新通知再也触发不了读取。
   *
   * 现在三个状态严格分开：
   * - 已采用版本：只来自 adoptedReadFor()（真实落到板面的服务器事实，长期去重依据）；
   * - 待读取版本：pendingVersion / pendingUnversioned（临时合并，不表示已处理）；
   * - 正在读取版本：inFlight + taskToken（一次合并读取一个身份）。
   */
  interface BoardRefreshState {
    /** 本板面唯一待执行的定时器（120ms 去抖或 300ms 延迟重试）。 */
    timer: ReturnType<typeof setTimeout> | null;
    /** 待读取的最高事件版本（只合并，不表示已处理）；null = 没有带版本的待读。 */
    pendingVersion: number | null;
    /** 待处理的无版本信号（TURN_END 兜底）。 */
    pendingUnversioned: boolean;
    /** 本板面是否真的有一次自动刷新读取在飞（调度口径，不是网络计数）。 */
    inFlight: boolean;
    /** 当前自动刷新任务身份：旧任务落定时只清自己，绝不清理新任务的状态。 */
    taskToken: number;
    /** 连续失败次数（自动重试上限；新事件接受 / 读取达标时归零）。 */
    retryCount: number;
    /**
     * 无版本信号（TURN_END）的覆盖门槛：**信号之后发起**的读取代次（boardReadSeq + 1）。
     *
     * 只有「代次 >= 这个门槛、且真的被采纳」的读取才可能包含这次 TURN_END 所指的写入；
     * 信号到达时已经在飞的旧读取即使成功返回，也不能仅凭布尔成功清除这条待读。
     */
    pendingUnversionedReadSeq: number;
    /** 正在等同板面的其它读取全部落定，然后再判断要不要补读（读取交错时的收口）。 */
    waitingForReads: boolean;
    /** 本批事件允许的一次「并发补读」；只有读取交错 / 读取期间出现新目标时才置位。 */
    pendingCompensation: boolean;
    /** 本批事件已经主动补读的次数（上限 1；新事件接受时归零）。 */
    compensateCount: number;
  }

  const boardRefreshStates = new Map<string, BoardRefreshState>();
  let boardRefreshTaskSeq = 0;
  /** 同一批事件合并成一次读取的窗口（既有 120ms 去抖语义不变）。 */
  const BOARD_REFRESH_DEBOUNCE_MS = 120;
  /** 自动刷新失败后唯一的一次延迟重试间隔。 */
  const BOARD_REFRESH_RETRY_MS = 300;
  /** 自动刷新最多额外重试一次的硬上限（不引入常驻轮询）。 */
  const BOARD_REFRESH_MAX_RETRY = 1;
  /**
   * 并发读取交错时「补读」的硬上限：同一批事件最多主动补读一次。
   *
   * 为什么需要它：自动读取被普通读取按代次取代时，目标版本会留在 pending 里，
   * 但服务器版本可能暂时还没追上来 —— 无限补读会变成新的过度请求。
   */
  const BOARD_REFRESH_MAX_COMPENSATION = 1;

  function boardRefreshStateFor(targetBoardId: string): BoardRefreshState {
    let state = boardRefreshStates.get(targetBoardId);
    if (!state) {
      state = {
        timer: null,
        pendingVersion: null,
        pendingUnversioned: false,
        inFlight: false,
        taskToken: 0,
        retryCount: 0,
        pendingUnversionedReadSeq: 0,
        waitingForReads: false,
        pendingCompensation: false,
        compensateCount: 0,
      };
      boardRefreshStates.set(targetBoardId, state);
    }
    return state;
  }

  function boardRefreshHasWork(state: BoardRefreshState): boolean {
    return state.pendingVersion !== null || state.pendingUnversioned;
  }

  /**
   * 清掉一块板面的自动刷新状态（切走 / 已不在当前板面时）。
   *
   * `taskToken = 0` 让仍在飞的任务失去归属：它落定时只清自己，既不安排后续读取，
   * 也不会清理新板面（或切回后新任务）的状态。
   */
  function dropBoardRefreshState(targetBoardId: string): void {
    const state = boardRefreshStates.get(targetBoardId);
    if (!state) return;
    if (state.timer !== null) clearTimeout(state.timer);
    state.timer = null;
    state.pendingVersion = null;
    state.pendingUnversioned = false;
    state.inFlight = false;
    state.taskToken = 0;
    state.retryCount = 0;
    state.pendingUnversionedReadSeq = 0;
    state.waitingForReads = false;
    state.pendingCompensation = false;
    state.compensateCount = 0;
    boardRefreshStates.delete(targetBoardId);
  }

  /** 安排一次读取；已有待执行定时器或正在读取时不重复排程（合并进那一次）。 */
  function armBoardRefresh(
    targetBoardId: string,
    state: BoardRefreshState,
    delayMs: number,
  ): void {
    if (state.timer !== null || state.inFlight) return;
    if (!boardRefreshHasWork(state)) return;
    state.timer = setTimeout(() => {
      state.timer = null;
      // 失败在 runBoardRefresh 内部处理：这里绝不留下未处理的 rejection
      void runBoardRefresh(targetBoardId, state);
    }, delayMs);
  }

  /**
   * 收到「板面内容可能变了」：合并目标版本并安排一次合并读取。
   *
   * 返回 true 只表示这次事件被接受（会被一次读取覆盖，或已经合并进在飞 / 待执行的那次），
   * **不表示已经读到**；读取失败过的版本不会因此变成「已处理」。
   */
  function scheduleBoardRefresh(
    targetBoardId: string,
    version: number | null,
    delayMs: number = BOARD_REFRESH_DEBOUNCE_MS,
  ): boolean {
    if (String(boardId.value ?? "").trim() !== targetBoardId) return false;
    const state = boardRefreshStateFor(targetBoardId);
    if (version !== null) {
      state.pendingVersion = Math.max(state.pendingVersion ?? 0, version);
    } else {
      state.pendingUnversioned = true;
      /**
       * 无版本信号（TURN_END）没有目标版本可比，只能按**读取代次**判断覆盖：
       * 记下「下一次 GET 才会拿到」的代次（boardReadSeq + 1）作为门槛。
       * 信号到达时已经在飞的读取代次更小 → 即使成功返回也不算覆盖。
       */
      state.pendingUnversionedReadSeq = Math.max(state.pendingUnversionedReadSeq, boardReadSeq + 1);
    }
    // 新事件是新的外部信号：重试预算与本批「并发补读」预算都重新计算
    state.retryCount = 0;
    state.compensateCount = 0;
    state.pendingCompensation = false;
    armBoardRefresh(targetBoardId, state, delayMs);
    return true;
  }

  /**
   * 执行一次合并读取。
   *
   * 只以「真实采纳事实」判断达标（refreshBoardFromServer 返回 true 也可能是只合并了草稿的
   * 旧读取，不能当依据）；失败不冒泡、不写保存错误状态，最多延迟重试一次。
   */
  async function runBoardRefresh(
    targetBoardId: string,
    state: BoardRefreshState,
  ): Promise<void> {
    // 已经不在那块板面：这块板面的待处理刷新作废（回到它时由既有 load() 读取）
    if (String(boardId.value ?? "").trim() !== targetBoardId) {
      dropBoardRefreshState(targetBoardId);
      return;
    }
    if (state.inFlight) return;
    const requestedVersion = state.pendingVersion;
    const requestedUnversioned = state.pendingUnversioned;
    const requestedUnversionedSeq = state.pendingUnversionedReadSeq;
    if (requestedVersion === null && !requestedUnversioned) return;
    state.pendingVersion = null;
    state.pendingUnversioned = false;
    /**
     * 延迟重试期间别的读取已经把目标读回来了：这一次读取没有必要再发。
     *
     * 无版本信号同样按**真实采纳事实**判断：只有「信号之后发起」的读取被采纳过，
     * 才说明那次 TURN_END 所指的写入已经在板面上。
     */
    const adoptedBefore = adoptedReadFor(targetBoardId);
    const versionAlreadyCovered =
      requestedVersion === null ||
      (adoptedBefore !== null && adoptedBefore.seq >= requestedVersion);
    const unversionedAlreadyCovered =
      !requestedUnversioned ||
      (adoptedBefore !== null && adoptedBefore.readSeq >= requestedUnversionedSeq);
    if (versionAlreadyCovered && unversionedAlreadyCovered) {
      state.retryCount = 0;
      /**
       * 本次不必再发；但读取期间出现的新目标（更高版本 / 之后到达的 TURN_END）仍需要一次读取：
       * 交给统一结算——同板面还有读取在飞时先等它，否则按本批额度补读一次。
       */
      if (boardRefreshHasWork(state)) state.pendingCompensation = true;
      reconcilePendingBoardRefresh(targetBoardId);
      return;
    }
    const token = ++boardRefreshTaskSeq;
    state.inFlight = true;
    state.taskToken = token;
    /**
     * 本次读取的代次基线：refreshBoardFromServer 在同一个同步片段里 ++boardReadSeq 并发起请求，
     * 所以这次读取的代次是 readSeqBefore + 1。读取交错（别的读取代次更靠后 → 本次响应被
     * readSuperseded 丢弃，一次都没有落到板面事实）正是缺陷所在，这里必须留下判断依据。
     */
    const readSeqBefore = boardReadSeq;
    let failed = false;
    try {
      await refreshBoardFromServer(targetBoardId);
    } catch {
      /**
       * 自动刷新失败：不写 saveError / 不弹窗 / 不向外抛。下一次有效事件、每轮 TURN_END
       * 与正常板面加载都是恢复入口，这里只负责本次任务的有界重试。
       */
      failed = true;
    }
    // 任务身份：切板清理 / 新任务接手后，旧任务只退出，绝不清理别人的状态
    const currentState = boardRefreshStates.get(targetBoardId);
    if (currentState !== state || state.taskToken !== token) return;
    state.inFlight = false;
    state.taskToken = 0;
    // 期间切走了：丢弃这块板面的待处理刷新（回到它时由 load() 读取最新事实）
    if (String(boardId.value ?? "").trim() !== targetBoardId) {
      dropBoardRefreshState(targetBoardId);
      return;
    }
    const adopted = adoptedReadFor(targetBoardId);
    /**
     * 目标是否已被**真实采纳的读取**覆盖 —— 绝不拿事件版本、请求版本或布尔返回值冒充：
     * - 有版本目标：采纳到的服务器版本 >= 目标；
     * - 无版本信号：信号之后发起的读取（readSeq >= 门槛）被采纳，才可能包含那次写入。
     */
    const versionCovered =
      requestedVersion === null || (adopted !== null && adopted.seq >= requestedVersion);
    const unversionedCovered =
      !requestedUnversioned ||
      (adopted !== null && adopted.readSeq >= requestedUnversionedSeq);
    /**
     * 本次读取期间**新到达**的目标：此刻 state 里的 pending 只包含读取开始之后累积的需求
     * （本次取走的目标已在上面清空、尚未写回），它们不可能被这一次读取覆盖。
     */
    const versionArrivedDuringRead =
      state.pendingVersion !== null && (adopted === null || adopted.seq < state.pendingVersion);
    const unversionedArrivedDuringRead =
      state.pendingUnversioned &&
      (adopted === null || adopted.readSeq < state.pendingUnversionedReadSeq);
    /**
     * 读取交错：本次读取被别的读取按代次取代（响应直接丢弃），或此刻同板面还有读取在飞。
     * 这是补读唯一的合法理由之一 —— 单独一次读取读到旧版本（服务器暂时落后）不补读，
     * 保持既有「交给下一次有效事件恢复」的口径。
     */
    const overlappingRead =
      boardReadSeq > readSeqBefore + 1 || boardReadInFlight(targetBoardId);
    if (versionCovered && unversionedCovered) state.retryCount = 0;
    // 没被覆盖的目标写回待读（绝不记为已处理），供下一次有效事件 / 并发结算继续恢复
    if (!versionCovered && requestedVersion !== null) {
      state.pendingVersion = Math.max(state.pendingVersion ?? 0, requestedVersion);
    }
    if (!unversionedCovered && requestedUnversioned) {
      state.pendingUnversioned = true;
      state.pendingUnversionedReadSeq = Math.max(
        state.pendingUnversionedReadSeq,
        requestedUnversionedSeq,
      );
    }
    /**
     * 只有请求真的失败、且原目标仍未被其它读取覆盖，才做一次有上限的延迟重试；「读到的版本
     * 比目标旧」是服务器事实暂时落后，不是错误 —— 重试也只会读到同样的版本，交给下一次
     * 有效事件恢复。失败但原目标已被覆盖时不能直接返回：读取期间新到达的目标（更高版本 /
     * 之后的 TURN_END）要交给下面的统一结算（pendingCompensation + reconcilePendingBoardRefresh）。
     */
    if (failed && !(versionCovered && unversionedCovered)) {
      if (state.retryCount >= BOARD_REFRESH_MAX_RETRY) return;
      state.retryCount += 1;
      armBoardRefresh(targetBoardId, state, BOARD_REFRESH_RETRY_MS);
      return;
    }
    /**
     * 补读额度只发给两类「并发」场景：
     * 1) 本次读取期间出现了新目标 → 这次读取本来就覆盖不到（读取期间的更高版本 / TURN_END）；
     * 2) 同板面读取交错、目标仍未被覆盖 → 等其它读取全部落定后再结算一次。
     * 服务器版本暂时落后（既没有新目标、也没有交错）不补读 —— 那是下一次事件的事。
     */
    if (
      boardRefreshHasWork(state) &&
      (versionArrivedDuringRead || unversionedArrivedDuringRead || overlappingRead)
    ) {
      state.pendingCompensation = true;
    }
    reconcilePendingBoardRefresh(targetBoardId);
  }

  /**
   * QIO 0.38 并发读取：结算一块板面的待处理自动刷新。
   *
   * 缺陷（独立验收复现）：自动刷新读取被别的读取按代次取代时，refreshBoardFromServer 是
   * **正常返回 false**（不是异常），runBoardRefresh 于是 failed=false、reached=false ——
   * 目标版本写回 pending 之后直接 return。此后没有任何入口检查这份 pending：
   * 等那次业务读取落地时，读取期间到达的新版本通知（或 TURN_END）已经被吞掉。
   *
   * 结算口径（只认真实采纳事实）：
   * - 已采纳版本覆盖到的目标 → 清掉；
   * - 没有任何待处理目标 → 删掉整份状态（连同待执行定时器）；
   * - 已有待执行读取 → 合并进那一次，不重复排程；
   * - 同板面还有读取在飞 → 登记等待，由 endBoardRead 在全部落定后再结算；
   * - 只有本批事件允许补读（读取交错 / 读取期间出现新目标）、且额度未用尽时补读一次。
   *
   * 这个函数绝不新建刷新状态（只用 get），也不会为没有需求的板面发请求。
   */
  function reconcilePendingBoardRefresh(targetBoardId: string): void {
    const state = boardRefreshStates.get(targetBoardId);
    if (!state) return;
    if (String(boardId.value ?? "").trim() !== targetBoardId) {
      dropBoardRefreshState(targetBoardId);
      return;
    }
    // 本板面自己的自动刷新读取还在飞：它落定时会再结算一次（不重复排程）
    if (state.inFlight) return;
    const adopted = adoptedReadFor(targetBoardId);
    if (state.pendingVersion !== null && adopted !== null && adopted.seq >= state.pendingVersion) {
      state.pendingVersion = null;
    }
    if (
      state.pendingUnversioned &&
      adopted !== null &&
      adopted.readSeq >= state.pendingUnversionedReadSeq
    ) {
      state.pendingUnversioned = false;
    }
    if (!boardRefreshHasWork(state)) {
      dropBoardRefreshState(targetBoardId);
      return;
    }
    // 已经有一次待执行的读取会覆盖这些目标：等它，不重复排程
    if (state.timer !== null) {
      state.waitingForReads = false;
      return;
    }
    if (boardReadInFlight(targetBoardId)) {
      // 同板面的其它读取可能刚好覆盖这些目标：等它们全部落定后再判断
      state.waitingForReads = true;
      return;
    }
    state.waitingForReads = false;
    if (!state.pendingCompensation) return;
    if (state.compensateCount >= BOARD_REFRESH_MAX_COMPENSATION) {
      // 本批补读额度已用尽：保留目标，等下一次有效事件 / TURN_END 重新触发恢复
      state.pendingCompensation = false;
      return;
    }
    state.pendingCompensation = false;
    state.compensateCount += 1;
    armBoardRefresh(targetBoardId, state, 0);
  }

  /**
   * #2：应用「板面内容可能变了」。返回 true = 这次事件已被接受（会由一次合并读取覆盖，
   * 或已经合并进在飞 / 待执行的那次读取）。
   *
   * 只碰数据：不改选择、不改画布视口、不改用户正在编辑的草稿（都由现有读取路径保证）。
   * 长期去重只认「真正采纳过的服务器版本」，读取失败不会被记成已处理。
   */
  function applyInteractiveBoardChanged(
    payload: InteractiveBoardChangedPayload | null | undefined,
  ): boolean {
    if (!payload) return false;
    const current = String(boardId.value ?? "").trim();
    if (!current) return false;
    const eventBoard = String(payload.board_id ?? payload.boardId ?? "").trim();
    // 别的板面的事件不写、也不读当前板面（切过去时由既有 load() 读取）
    if (eventBoard && eventBoard !== current) return false;
    const rawVersion = payload.board_version ?? payload.boardVersion;
    const version =
      typeof rawVersion === "number" && Number.isFinite(rawVersion) && rawVersion > 0
        ? Math.trunc(rawVersion)
        : null;
    const adopted = adoptedReadFor(current);
    if (version === null) {
      /**
       * 没有版本的信号（TURN_END 兜底）只对**已经在本会话里读过**的板面生效。
       *
       * 为什么必须有这一条：对话模式下 boardId 也有默认值，每轮 TURN_END 都去读一块
       * 从没打开过的板面，既无意义（读到也不会显示），又会在没有互动板面的环境里
       * 制造真实网络请求（单测里表现为未处理的连接失败）。
       * 带 board_version 的事件不受这句限制：那是后端**真的**写进了这块板。
       */
      if (!adopted) return false;
      return scheduleBoardRefresh(current, null);
    }
    // 只有真正采纳过的版本才能长期去重：失败过的版本必须还能重新读取
    if (adopted && version <= adopted.seq) return false;
    /**
     * 同版本重复投递 / 更旧事件已经在这块板面的待执行窗口或正在读取的那次里：
     * 合并进既有读取，不重复排程（也不把这条事件当成新的恢复信号）。
     */
    const state = boardRefreshStateFor(current);
    if (
      version <= (state.pendingVersion ?? 0) &&
      (state.timer !== null || state.inFlight)
    ) {
      return false;
    }
    return scheduleBoardRefresh(current, version);
  }

  let intentsEventRefreshTimer: ReturnType<typeof setTimeout> | null = null;
  function scheduleIntentEventRefresh(): void {
    if (intentsEventRefreshTimer !== null) return;
    intentsEventRefreshTimer = setTimeout(() => {
      intentsEventRefreshTimer = null;
      void refreshIntentFacts();
    }, 300);
  }
  /** 收到事件：返回 true = 属于当前板面且已应用（未知字段不编造，交给权威刷新）。 */
  function applyInteractiveIntentsChanged(payload: InteractiveIntentsChangedPayload | null | undefined): boolean {
    if (!payload) return false;
    const eventBoard = String(payload.board_id ?? payload.boardId ?? "");
    if (eventBoard && eventBoard !== boardId.value) return false;
    const ids = (payload.intent_ids ?? payload.intentIds ?? []).map((id) => String(id)).filter(Boolean);
    if (!ids.length) return false;
    const idSet = new Set(ids);
    let touchedKnown = false;
    let hasUnknown = false;
    const next = intentViews.value.map((view) => {
      const id = String((view as { intent_id?: string; intentId?: string }).intent_id ?? (view as { intentId?: string }).intentId ?? "");
      if (!idSet.has(id)) return view;
      touchedKnown = true;
      const status = payload.statuses?.[id];
      if (!status || status === (view as { status?: string }).status) return view;
      return { ...view, status: status as unknown as typeof view.status };
    });
    for (const id of idSet) {
      const known = intentViews.value.some((view) => {
        const viewId = String((view as { intent_id?: string; intentId?: string }).intent_id ?? (view as { intentId?: string }).intentId ?? "");
        return viewId === id;
      });
      if (!known) hasUnknown = true;
    }
    if (touchedKnown) intentViews.value = next;
    // 未知意图 / 任务数：用一次权威快照合并（不按事件条数累加，也不会生成重复卡）
    if (hasUnknown) scheduleIntentEventRefresh();
    else loadIntentViews({ throttleMs: 250 });
    return true;
  }

  function intentById(intentId: string): Intent | undefined {
    return intents.value.find((item) => item.id === intentId);
  }

  function statusLabel(status: IntentStatus): string {
    const labels: Record<IntentStatus, string> = {
      pending: "等待审批",
      needs_update: "需要更新",
      rejected: "已拒绝",
      waiting_dependency: "等待前项",
      waiting_confirm: "等待再次确认",
      running: "执行中",
      paused: "已暂停",
      done: "已完成",
      failed: "失败",
      cancelled: "已取消",
    };
    return labels[status] ?? status;
  }

  return {
    boardId,
    board,
    /** §2.1：建卡后的聚焦握手（A 的 AddMenu / BoardCanvas 消费） */
    pendingCardFocus,
    requestCardFocus,
    consumePendingCardFocus,
    clearPendingCardFocus,
    loading,
    loadError,
    /** #20：首次失败 vs 有上次成功数据（只读）与重试入口 */
    boardLoadedOnce,
    boardReadOnly,
    boardEditBlockedReason,
    retryBoardLoad,
    drafts,
    saveStatus,
    lastSavedAt,
    saveError,
    dirty,
    lastOpLabel,
    submissions,
    lastSubmission,
    /** #80：原受理记录与重复提交判据（「查看原进度」/「已提交过」数据层） */
    latestAcceptedSubmission,
    hasAcceptedSubmission,
    /** §2.4：界面只读派生（不许在组件里另写判据） */
    changesSinceAccepted,
    wouldShortCircuitAsDuplicate,
    submissionBaseline,
    pendingSubmissionChanges,
    /** 阶段三：聊天发送要携带的互动绑定（mode/boardId/submissionId） */
    chatBinding,
    submitStatus,
    submitError,
    submitFailureCount,
    submitFailureCode,
    submitFailureReasonKey,
    /** #13：提交门（与 submit() 同一口径；按钮禁用与原因提示都用它） */
    canSubmit,
    submitBlockedReason,
    /** 统一提问门禁：提交按钮在 failed/unknown 态也不得放宽成可点。 */
    questionSubmitBlocked,
    /** #03：提交区唯一主状态 + 详情（详情按需展开） */
    roundStatus,
    roundStatusLabel,
    roundStatusDetail,
    roundSettled,
    /** 第四轮返修 2：本轮真实 turnId 的会话事实（首段回复 / 真实结束事件；没有就不猜） */
    roundReplyTurnId,
    roundReplySeen,
    roundReplyEnded,
    /** 四种状态分开的合成视图（受理 / 理解中 / 理解完成三态 / 提交失败） */
    submissionStage,
    /** 回执丢失但查询确认受理时的如实说明 */
    submitNote,
    /**
     * 说明的阶段归属（任务书 §5.2 / §5.3）：false = 理解已经有结论，
     * 这条说明只是历史，界面不得再把它与当前状态并列显示。
     */
    submitNoteOwnsCurrentStage,
    understandingNoteOwnsCurrentStage,
    visibleRange,
    /** §5.1：本地按 participation 推导的可见范围（提交前预览用；权威以服务端为准） */
    participationRange,
    intents,
    conflicts,
    batchAvailable,
    recoverNotice,
    intentsLoadState,
    intentsLoadError,
    intentsLoadedOnce,
    ensureFreshIntents,
    /** F02：新链意图视图（页面 / 意图层 / 任务面板 / 恢复入口的唯一数据源） */
    intentViews,
    intentViewsLoadState,
    intentViewsLoadError,
    intentViewsLoadedOnce,
    intentViewsSource,
    loadIntentViews,
    refreshIntentFacts,
    refreshAfterIntentAction,
    ensureFreshIntentViews,
    /** F03：任务行（显示 + 操作资格同源）与任务面板入口 */
    taskRows,
    taskCounts: taskCountsValue,
    runningTaskCount,
    pendingTaskCount,
    hasActiveTasks,
    recoverableIntentCount,
    exhaustedRetryIntentCount,
    taskCenterFocus,
    openTaskCenter,
    closeTaskCenter,
    /** F05：恢复事项摘要（不依赖面板挂载） */
    recoveryItems,
    recoveryEntry,
    recoveryReadState,
    /** F02.6：回前台 / 断线恢复时重新核实；F02.7：离开页面时清理计时器与监听 */
    reverifyAfterResume,
    disposePageRuntime,

    // 真实理解（契约 §14.1 / §14.6）
    understanding,
    understandings,
    understandingStatus,
    understandingError,
    /** #41：理解过程读取的独立三态（读取失败 / 上次结果 / 成功空） */
    understandingLoadState,
    understandingLoadError,
    understandingLoadedOnce,
    understandingPolling,
    understandingNote,
    understandingHistory,
    understandingIntents,
    acceptedUnderstandingId,
    loadUnderstanding,
    refreshUnderstanding,
    retryUnderstanding,
    syncIntentsFromUnderstanding,
    startUnderstandingPolling,
    stopUnderstandingPolling,

    // 真实执行（契约 §14.1 / §14.6）
    executions,
    executionsByIntent,
    executionStatus,
    executionError,
    /** #07：执行记录读取的独立状态（首次失败 / 上次结果 / 可重试） */
    executionsLoadState,
    executionsLoadError,
    executionsLoadedOnce,
    executionPolling,
    liveExecutions,
    loadExecutions,
    latestExecution,
    pauseExecution,
    resumeExecution,
    cancelExecution,

    auxOpen,
    chatOpen,
    /** 第三轮返修 2：会话消息变化时由页面调用；判定（板面 / 话题 / 轮次）只在 store 内。 */
    noteConversationMessages,
    tasksOpen,
    // 卡片内预览的展开状态（只在前端内存；契约 2026-10-12 §3.5 / §3.6）
    expandedCards,
    expandedCardIds,
    previewExpandedCount,
    toggleCardPreview,
    collapseAllPreviews,
    isCardPreviewExpanded,
    savePreviewPosition,
    previewPositionError,

    batches,
    listBatches,
    runningIntents,
    finishedIntents,
    taskCount,
    pendingImpact,
    impactCheckError,
    materialPaused,
    undoStack,
    redoStack,
    canUndo,
    canRedo,
    pendingIntents,
    activeIntents,
    settledIntents,
    commit,
    undo,
    redo,
    saveNow,
    refreshVisibleRange,
    loadIntents,
    load,
    /** R2 返修二：意图执行记录「结果入口」的板面定位（只选中已存在的板面，不新建） */
    selectBoard,
    isBoardSelectionCurrent,
    /** R29：当前板面真实话题、绑定状态与「按话题打开板面」入口（契约 §2.4） */
    topicId,
    topicBindState,
    topicBindError,
    bindToTopic,
    selectTopicBoard,
    refreshBoardFromServer,
    setDraft,
    draftFor,
    hasCardDraft,
    cardDraftText,
    clearDraft,
    draftStates,
    draftLocalStates,
    draftRemovalStates,
    draftConflicts,
    lastDraftKey,
    draftSaveStatus,
    draftSaveError,
    draftStateFor,
    draftLocalStateFor,
    draftRemovalStateFor,
    draftProtectionStatus,
    draftLocalRemovalErrorFor,
    requestDraftClear,
    pendingDraftClearKeys,
    draftConflictFor,
    resolveDraftConflict,
    flushDrafts,
    retryDraftSave,
    prepareDraftsForQuit,
    prepareBoardForQuit,
    submit,
    /** P1：本次提交真的把哪些未确认草稿提升成了正文（含条数与未提升原因） */
    promotedDrafts,
    promotedDraftsCount,
    draftsNotPromoted,
    submitResultUnknown,
    submitRefreshState,
    submitRefreshError,
    retrySubmitRefresh,
    // 契约 §1.3：稳定提交身份与按身份的精确查证
    pendingSubmission,
    submitAcceptedByLookup,
    acceptanceLookupNote,
    acceptanceLookupPending,
    lastAcceptance,
    confirmAcceptanceAfterUnclear,
    approve,
    reject,
    decideBatch,
    updatePreview,
    confirmImpact,
    cancelImpact,
    cancelRecovery,
    retryCancelRecovery,
    boardContentConflictFor,
    resolveBoardContentConflict,
    boardRemovalConflictFor,
    resolveBoardRemovalConflict,
    boardRemovalConflicts,
    continueRevertDecision,
    dismissRevertDecision,
    reopenRevertDecision,
    revertDecisionDismissed,
    revertDecisionStateFor,
    lastSavePaused,
    setCardDraftInput,
    dismissMaterialPaused,
    checkMaterialImpact,
    intentById,
    statusLabel,
    /** #26：幂等应用 INTERACTIVE_INTENTS_CHANGED（按 intent_id upsert，不重复建卡） */
    applyInteractiveIntentsChanged,
    /** #2：板面内容可能变了 → 复用既有读取自动补上成果卡（去抖 + 版本去重） */
    applyInteractiveBoardChanged,
    /** #44/#45/#46：批次导入数据层 */
    importBatches,
    latestImportBatchId,
    currentImportBatch,
    importFileSupportedLimit,
    beginImportBatch,
    importBatchById,
    noteImportItem,
    markImportItemUploading,
    retryImportItem,
    dismissImportBatch,
    currentImportBatchCounts,
    hasImportBatchInFlight,
    // #46：导入执行器（上传 / 等待 / 关联都在 store，不随页面组件卸载）
    setImportItemSource,
    importItemSourceFor,
    runImportItem,
    runImportBatch,
    onImportJob,
    startCardAttachment,
    retryCardAttachment,
    canRetryCardAttachment,
    hasReusableAttachment,
    cardImportJobs,
    activeCardImportForBoard,
    unacknowledgedCardImportForBoard,
    acknowledgeCardImport,
  };
});
