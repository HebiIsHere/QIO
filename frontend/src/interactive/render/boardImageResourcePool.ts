/**
 * [Phase 4A1] 板级图片原图资源共享池（纯内存；不 import vue，不静态 import 服务层）。
 *
 * 与 thumbnailCache 的职责分开：
 *   - 本模块只管理完整原始图片 Blob：获取、同附件并发合并、短期复用、引用计数、内存预算、失效；
 *   - thumbnailCache 继续只管理已解码缩略位图（32 MiB，可 close 的 Canvas/ImageBitmap）。
 *
 * 身份与边界：
 *   - 资源键 = boardId + accessScope（不透明连接/权限范围标识，禁止放认证令牌）+ attachmentId；
 *   - 不包含 cardId、位置、尺寸、缩放、选中、card.version、meta.file.version（无关编辑不触发重读）；
 *   - 资源池实例由当前互动板 BoardCanvas 持有，不跨板面 / 不跨会话 / 不跨后端连接身份共享；
 *   - 完成后的复用必须确认内容版本与权限（verify）；仅最近一次成功读取/校验后的 reuseFreshMs 内
 *     可直接短期复用。显式详情（purpose='detail' 或 revalidate）始终 verify；
 *   - 401/403、404、409（等待批准 / 源不可用）等终态写入 blocked，不再触碰网络，直到显式重试；
 *   - 超出预算先淘汰无可复用消费者的 LRU 条目；仍在使用的资源绝不提前释放，真实记录超预算；
 *   - 单个消费者取消只移除该消费者；全部消费者离开后保留 handoffGraceMs 交接窗口，再中止底层读取；
 *   - 请求、校验、旧代次返回都按 generation / inflight 身份核对，旧结果绝不写回（R08/R13）。
 *   - [最终修复 R6] 请求绑定创建时的连接代次与访问范围；范围重置后只有「本次请求自身触发的
 *     401/403 权限拒绝」（服务层在错误上标注了连接代次/不透明范围/自身重置代次）才可记 blocked
 *     并广播；其它原因导致的连接重置会使旧请求的迟到终态按失效丢弃（不 reset、不阻塞、不撤销新租约）。
 *
 * 共享的是同一个 Blob 引用：不为分发复制 arrayBuffer / Uint8Array / new Blob。
 * 每个显示组件各自创建、各自撤销自己的 Object URL。
 *
 * [Phase 4A2] 按需多清晰度预览表示：
 *   - 原图键/预览键严格分离：预览键 = boardId|accessScope|attachmentId|preview|tier（编码后），同键并发合并，
 *     不同档位不同条目；purpose='detail' 永远原图路径，不命中预览缓存；
 *   - purpose='cover'|'lite' 且 allowPreview !== false：优先按 preferredTier 或 computeImageResolution 选档；
 *     useOriginalFallback / 非法输入 / allowPreview=false → A1 原图路径（lease 形状保持 A1 兼容）；
 *   - 预览 202（pending/deferred/unavailable）与普通非终态失败/200 元数据无效：记录该预览键 pending 冷却
 *     （默认 3s），本次合法回退原图一次（复用 A1 并发合并/预算/阻塞），冷却期间直接回退原图；
 *   - 401/403/404/409 终态拒绝绝不回退原图：按 A1 语义阻塞整个附件，失效原图+全部预览+在途；
 *   - 预算共享 64 MiB / 128 条 LRU；活跃租约保护；预览与原图共用同一 entries 表与淘汰逻辑；
 *   - invalidateAttachment 清该附件所有表示（原图+预览+在途+pending 冷却）；普通 LRU 只淘汰被选中的条目；
 *   - R1–R7 连接代次 / scope / 请求代次 / 取消 / 迟到成功与失败隔离全部继承（预览读取与校验同样检查）。
 */

import type { AttachmentImagePreview } from "../../services/attachments";
import type { ThumbnailTier } from "./thumbnailCache";
import { computeImageResolution, IMAGE_RESOLUTION_TIERS } from "./imageResolution";

export const BOARD_IMAGE_SOURCE_BUDGET = 64 * 1024 * 1024;
export const BOARD_IMAGE_SOURCE_MAX_ENTRIES = 128;
export const BOARD_IMAGE_MAX_CONCURRENT_READS = 2;
export const BOARD_IMAGE_HANDOFF_GRACE_MS = 150;
export const BOARD_IMAGE_REUSE_FRESH_MS = 300;
export const BOARD_IMAGE_MAX_CONCURRENT_VERIFICATIONS = 2;

/** [Phase 4A2] 预览 202（pending/deferred/unavailable）后的默认 pending 冷却时长（毫秒）；冷却期间直接回退原图。 */
export const BOARD_IMAGE_PREVIEW_PENDING_COOLDOWN_MS = 3000;

export type BoardImagePurpose = "cover" | "lite" | "detail";
export type BoardImagePriority = "interactive" | "visible" | "buffer";
export type BoardImageInvalidationReason =
  | "deleted"
  | "auth"
  | "missing"
  | "approval"
  | "changed"
  | "relocated"
  | "scope"
  | "board"
  | "dispose"
  | "revoked"
  | "evicted";

export interface BoardImageIdentity {
  boardId: string;
  attachmentId: string;
  /** 仅作展示/追溯；绝不进入共享键（卡片版本不是可信的附件内容版本）。 */
  attachmentVersion?: string;
  sourceRevision?: string;
  /** 不透明访问范围标识（由服务层提供，禁止放原始认证令牌）。 */
  accessScope?: string;
}

export interface BoardImageFetchedContent {
  blob: Blob;
  /** 服务端在完成授权与来源核对后给出的可信内容版本；缺失则只合并并发读取、不完成后复用。 */
  contentVersion?: string;
}

export interface BoardImageVerification {
  unchanged: boolean;
  contentVersion?: string;
}

export interface AcquireBoardImageOptions {
  identity: BoardImageIdentity;
  purpose: BoardImagePurpose;
  priority: BoardImagePriority;
  signal?: AbortSignal;
  /** 该消费者自己的字节上限（例如普通图片预览 24,000,000）；共享命中不能绕过。 */
  sizeLimitBytes?: number;
  /** 即使仍在 reuseFreshMs 内也先向服务端 verify（详情显式打开）。 */
  revalidate?: boolean;
  /** 显式重试：不复用现有条目，重新读取原始内容（不清 blocked，调用方应先 retryAttachment）。 */
  forceRefresh?: boolean;
  // ---- [Phase 4A2] 可选：按需预览档位选择；全部缺省时完全沿用 A1 原图路径（旧调用不变）。 ----
  /** 卡片显示盒宽度（CSS 像素）。 */
  displayWidthCss?: number;
  /** 卡片显示盒高度（CSS 像素）。 */
  displayHeightCss?: number;
  /** 设备像素比；缺省/非法时按 1 保守计算。 */
  dpr?: number;
  /** 已知原图真实尺寸（正数）；缺省时保守按 max(displayW, displayH) × dpr 估需求。 */
  originalWidth?: number;
  originalHeight?: number;
  /** 默认允许（!== false 时在尺寸提示充足的前提下走预览）；显式 false 永远走原图。 */
  allowPreview?: boolean;
  /** 组件按迟滞/当前档位明确指定的预览档位；给出时优先于 computeImageResolution。 */
  preferredTier?: ThumbnailTier;
}

export type BoardImageRepresentation =
  | { kind: "original" }
  | { kind: "preview"; tier: ThumbnailTier; recipe?: string };

export interface BoardImageLease {
  readonly identity: BoardImageIdentity;
  readonly blob: Blob;
  readonly bytes: number;
  readonly contentVersion: string;
  readonly invalidated: boolean;
  /** [Phase 4A2] 本租约表示：原图（A1 字段与行为不变）或某个预览档位。 */
  readonly representation?: BoardImageRepresentation;
  /** [Phase 4A2] 仅预览租约：原图真实尺寸与字节数（服务端可信头；不代表本租约 Blob）。 */
  readonly originalWidth?: number;
  readonly originalHeight?: number;
  readonly originalBytes?: number;
  /** [Phase 4A2] 仅预览租约：实际预览像素尺寸。 */
  readonly previewWidth?: number;
  readonly previewHeight?: number;
  /** [Phase 4A2] 仅预览租约：服务端预览生成配方版本。 */
  readonly recipe?: string;
  release(): void;
  subscribeInvalidated(cb: (reason: BoardImageInvalidationReason) => void): () => void;
}

export interface BoardImagePoolStats {
  /** 仍保留在缓存表里的可复用条目数。 */
  entries: number;
  /** 可复用条目占用的原始 Blob 字节数（同一 Blob 只计一次，不重复相加）。 */
  bytes: number;
  /** 仍被消费者持有的资源数（缓存条目 + 未保留的瞬时共享资源 + 已脱离缓存但还有租约的旧资源）。 */
  activeEntries: number;
  /** 仍被消费者持有的原始 Blob 字节数（真实值，含超预算的活跃资源）。 */
  activeBytes: number;
  /** 当前全部 lease 引用合计。 */
  references: number;
  /** 正在执行或排队的原始内容读取请求数。 */
  inflight: number;
  /** 其中等待读取并发槽的请求数。 */
  queued: number;
  /** 正在排队/执行的 verify 请求数。 */
  verifying: number;
  /** 被终态错误阻塞、等待 retryAttachment 的附件数。 */
  blocked: number;
  /** 当前/最近是否超出预算或条目上限（活跃资源不可提前释放时保持 true）。 */
  overBudget: boolean;
  overBudgetEvents: number;
  overBudgetPeakActiveBytes: number;
  disposed: boolean;
  hits: number;
  misses: number;
  coalescedJoins: number;
  fullContentReads: number;
  contentBytesRead: number;
  fullFailures: number;
  validations: number;
  validationHits: number;
  validationChanged: number;
  evictions: number;
  invalidations: number;
  handoffCancelled: number;
  released: number;
  staleDiscarded: number;
  cancelledRequests: number;
  // ---- [Phase 4A2] 预览表示独立计数；预算/active/entries 为原图与预览共享合计（见上） ----
  /** 实际启动的预览读取请求数（不含同键并发加入与 pending 冷却期间的回退）。 */
  previewReads: number;
  /** 预览读取实际收到的 Blob 字节合计。 */
  previewBytesRead: number;
  /** 预览条目直接复用（新鲜窗口 / verify 通过）次数。 */
  previewHits: number;
  /** 同键加入已有预览读取 / 校验的消费者数。 */
  previewCoalescedJoins: number;
  /** 本应走预览的 cover/lite 请求最终回退原图路径的次数（pending/deferred/unavailable、冷却期、非终态失败）。 */
  previewFallbacks: number;
  /** 当前仍处于 pending/deferred/unavailable 冷却期的预览键数量。 */
  previewPending: number;
}

export interface CreateBoardImageResourcePoolOptions {
  /** 当前板 id；给出时拒绝其它板面的 acquire，并接受空串（由池自身归属）。 */
  boardId?: string;
  /** 不透明访问范围指纹；默认懒加载服务层的 resolveAttachmentAccessScope。 */
  resolveAccessScope?: () => string | Promise<string>;
  /** 原始内容读取；默认懒加载 fetchAttachmentImageSource。 */
  fetchContent?: (attachmentId: string, options: { signal: AbortSignal }) => Promise<BoardImageFetchedContent | Blob>;
  /** 授权后的内容版本确认；默认懒加载 verifyAttachmentImageSource。 */
  verifyContent?: (attachmentId: string, expectedVersion: string, options: { signal: AbortSignal }) => Promise<BoardImageVerification>;
  /** [Phase 4A2] 按档位读取预览；默认懒加载 fetchAttachmentImagePreview。 */
  fetchPreview?: (attachmentId: string, tier: ThumbnailTier, options: { signal: AbortSignal }) => Promise<AttachmentImagePreview>;
  /** [Phase 4A2] 预览 202 后的 pending 冷却时长（毫秒）；默认 3000。 */
  previewPendingCooldownMs?: number;
  budgetBytes?: number;
  maxEntries?: number;
  maxConcurrentReads?: number;
  maxConcurrentVerifications?: number;
  handoffGraceMs?: number;
  reuseFreshMs?: number;
  now?: () => number;
  scheduleTimer?: (fn: () => void, ms: number) => unknown;
  cancelTimer?: (handle: unknown) => void;
  /** 是否监听 window 的 qio:attachment-resource-invalidated 事件（默认 true）。 */
  listenWindowEvents?: boolean;
}

export interface BoardImagePoolInvalidatedEvent {
  attachmentId: string;
  reason: BoardImageInvalidationReason;
  /** 附件级失效为 attachment；整板/范围失效为单个整资源事件 target=reason、attachmentId=''。 */
  target: "attachment" | "board" | "scope";
}

export interface BoardImagePoolRecoveredEvent {
  attachmentId: string;
}

export interface BoardImageResourcePool {
  readonly boardId: string;
  acquire(options: AcquireBoardImageOptions): Promise<BoardImageLease>;
  invalidateAttachment(attachmentId: string, options?: { reason?: BoardImageInvalidationReason; block?: boolean; error?: Error }): void;
  invalidateBoard(boardId: string): void;
  invalidateAll(reason?: BoardImageInvalidationReason, error?: Error): void;
  retryAttachment(attachmentId: string): void;
  trim(): void;
  stats(): BoardImagePoolStats;
  subscribeInvalidated(cb: (event: BoardImagePoolInvalidatedEvent) => void): () => void;
  /** 仅 retryAttachment(id) 实际移除存在的 blocked 墓碑时同步广播一次 recovered。 */
  subscribeRecovered(cb: (event: BoardImagePoolRecoveredEvent) => void): () => void;
  dispose(): void;
}

export class BoardImagePoolError extends Error {
  readonly code: string;
  readonly status?: number;
  constructor(message: string, code: string, status?: number) {
    super(message);
    this.name = "BoardImagePoolError";
    this.code = code;
    if (status !== undefined) this.status = status;
  }
}

export class BoardImageSizeLimitError extends BoardImagePoolError {
  readonly bytes: number;
  readonly limit: number;
  constructor(bytes: number, limit: number) {
    super("图片原始字节 " + bytes + " 超过当前预览上限 " + limit + " 字节", "size_limit", 413);
    this.name = "BoardImageSizeLimitError";
    this.bytes = bytes;
    this.limit = limit;
  }
}

export class BoardImagePoolClosedError extends BoardImagePoolError {
  constructor(message = "图片资源池已释放") {
    super(message, "disposed");
    this.name = "BoardImagePoolClosedError";
  }
}

/** [Phase 4A2] 单个消费者自己的字节上限；预览租约按真实预览 Blob 字节判限（不拿原图字节冒充）。 */
export class BoardImagePreviewSizeLimitError extends BoardImageSizeLimitError {
  constructor(bytes: number, limit: number) {
    super(bytes, limit);
    this.name = "BoardImagePreviewSizeLimitError";
  }
}

// ---------------------------------------------------------------------------
// 内部类型与纯辅助
// ---------------------------------------------------------------------------

const RANK: Record<BoardImagePriority, number> = { interactive: 0, visible: 1, buffer: 2 };

interface ResourceBase {
  blob: Blob;
  bytes: number;
  contentVersion: string;
  references: number;
  invalidated: boolean;
  // ---- [Phase 4A2] 表示信息：原图条目全部为 null / undefined（形状与 A1 一致）；预览条目携带元数据。 ----
  representation: BoardImageRepresentation | null;
  preview?: {
    tier: ThumbnailTier;
    recipe: string;
    originalWidth: number;
    originalHeight: number;
    originalBytes: number;
    previewWidth: number;
    previewHeight: number;
  };
}

interface Entry extends ResourceBase {
  transient: false;
  key: string;
  boardId: string;
  attachmentId: string;
  accessScope: string;
  generation: number;
  createdAt: number;
  verifiedAt: number;
  lastUsedAt: number;
  touchSeq: number;
  verification: VerifyOp | null;
}

interface TransientResource extends ResourceBase {
  transient: true;
  boardId: string;
  attachmentId: string;
  accessScope: string;
  generation: number;
}

type Resource = Entry | TransientResource;

/** [Phase 4A2] 预览读取产出：与普通 fetch 结果同形，附加服务端预览元数据与档位。 */
interface PreviewFetchedContent {
  blob: Blob;
  contentVersion: string;
  recipe: string;
  tier: ThumbnailTier;
  originalWidth: number;
  originalHeight: number;
  originalBytes: number;
  previewWidth: number;
  previewHeight: number;
}

interface Waiter {
  readonly id: symbol;
  readonly priority: BoardImagePriority;
  readonly sizeLimitBytes: number | null;
  readonly signal: AbortSignal | null;
  readonly promise: Promise<BoardImageLease>;
  readonly resolve: (lease: BoardImageLease) => void;
  readonly reject: (error: unknown) => void;
  settled: boolean;
  op: RequestOp | VerifyOp | PreviewRequestOp | null;
  abortListener: (() => void) | null;
}

type RequestState = "queued" | "reading" | "done" | "failed" | "cancelled";

interface RequestOp {
  readonly kind: "request";
  readonly seq: number;
  readonly key: string;
  readonly boardId: string;
  readonly attachmentId: string;
  readonly accessScope: string;
  readonly generation: number;
  readonly controller: AbortController;
  readonly waiters: Map<symbol, Waiter>;
  state: RequestState;
  priority: BoardImagePriority;
  graceTimer: unknown;
  hasGraceTimer: boolean;
  /** 因范围切换被取消：后续若收到可归类的终态拒绝，仍需对新范围保守记录 blocked。 */
  scopeReset?: boolean;
  /** 本次取消是否由真实连接重置（qio:backend-connection-reset）造成，及其重置纪元；仅自身触发的权限拒绝可沿用。 */
  connectionResetAt?: number;
  /** 范围取消时的回退错误：运行中的底层 Promise 结算后，对仍未结算等待者用它收尾。 */
  scopeError?: unknown;
}

/** [Phase 4A2] 预览读取操作：独立于原图 inflight Map（键空间严格分离），同键并发合并。 */
interface PreviewRequestOp {
  readonly kind: "preview";
  readonly seq: number;
  readonly key: string;
  readonly boardId: string;
  readonly attachmentId: string;
  readonly accessScope: string;
  readonly generation: number;
  readonly tier: ThumbnailTier;
  readonly controller: AbortController;
  readonly waiters: Map<symbol, Waiter>;
  state: RequestState;
  priority: BoardImagePriority;
  graceTimer: unknown;
  hasGraceTimer: boolean;
  scopeReset?: boolean;
  connectionResetAt?: number;
  scopeError?: unknown;
}

type VerifyState = "queued" | "running" | "done" | "cancelled";

interface VerifyOp {
  readonly kind: "verify";
  readonly key: string;
  readonly boardId: string;
  readonly attachmentId: string;
  readonly generation: number;
  readonly entry: Entry;
  /** [Phase 4A2] 复用校验总是对原条目 contentVersion 走 /content?verify=1；原图/预览同规则，仅用于计数区分。 */
  readonly isPreview: boolean;
  readonly controller: AbortController;
  readonly waiters: Map<symbol, Waiter>;
  state: VerifyState;
  hasSlot: boolean;
  /** 因范围切换被取消的校验：迟到的可归类终态拒绝仍按新范围保守阻塞。 */
  scopeReset?: boolean;
  /** 同 RequestOp：只有真实连接重置纪元匹配、且错误标注为本次校验自身触发的权限拒绝才可阻塞。 */
  connectionResetAt?: number;
  /** 范围取消时的回退错误：运行中的 verify Promise 结算后，对仍未结算等待者用它收尾。 */
  scopeError?: unknown;
}

interface BlockedRecord {
  reason: BoardImageInvalidationReason;
  error: unknown;
}

/** [Phase 4A2] 内部回退信号：预览读取遇到非终态失败 / 202 pending 时，让顶层 acquire 改走一次 A1 原图路径。 */
const PREVIEW_FALLBACK = Symbol("boardImagePreviewFallback");
const ORIGINAL_REPRESENTATION: BoardImageRepresentation = Object.freeze({ kind: "original" });

function positiveInt(value: unknown, fallback: number): number {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) && n >= 1 ? Math.floor(n) : fallback;
}

function nonNegative(value: unknown, fallback: number): number {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) && n >= 0 ? n : fallback;
}

function abortError(): Error {
  try {
    if (typeof DOMException === "function") return new DOMException("图片请求已取消", "AbortError");
  } catch {
    /* fall through */
  }
  const err = new Error("图片请求已取消");
  err.name = "AbortError";
  return err;
}

function isAbortName(err: unknown): boolean {
  return Boolean(err) && typeof err === "object" && (err as { name?: unknown }).name === "AbortError";
}

function errorStatus(err: unknown): number | undefined {
  if (!err || typeof err !== "object") return undefined;
  const raw = (err as { status?: unknown }).status;
  const n = typeof raw === "number" ? raw : Number(raw);
  return Number.isFinite(n) && n > 0 ? n : undefined;
}

function errorText(err: unknown): string {
  if (!err) return "";
  if (typeof err === "string") return err;
  if (typeof err !== "object") return String(err);
  const bag = err as Record<string, unknown>;
  return [bag.message, bag.detail, bag.body, bag.code, bag.reason]
    .filter((item) => typeof item === "string")
    .join(" ");
}

function classifyTerminalError(err: unknown): { terminal: boolean; reason?: BoardImageInvalidationReason } {
  if (isAbortName(err)) return { terminal: false };
  const status = errorStatus(err);
  const text = errorText(err);
  const code = String((err && typeof err === "object" ? (err as { code?: unknown }).code : "") ?? "").toLowerCase();
  if (status === 401 || status === 403) return { terminal: true, reason: "auth" };
  if (status === 404) return { terminal: true, reason: "missing" };
  if (status === 409) {
    const pending = code === "pending_approval" || text.toLowerCase().includes("pending_approval") || text.includes("需要用户批准") || text.includes("需要你批准");
    return { terminal: true, reason: pending ? "approval" : "missing" };
  }
  if (code === "pending_approval") return { terminal: true, reason: "approval" };
  return { terminal: false };
}

/**
 * R6：错误是否来自「本次请求自身触发的权限拒绝」。
 *
 * 真实服务只在请求绑定的连接代次仍等于当前代次、且该请求自己调用 resetBackend() 之后才这样标注；
 * 其它原因导致的连接重置后迟到的 401/403/404/409（或取消带来的 AbortError）不带此证据，必须按失效丢弃。
 * 不信任任意 status 字段：要求 AttachmentRequestError 的绑定事实完整，且访问范围与创建该操作时一致。
 * 409（等待批准）只有在带完整「本次自身重置」绑定时才通过（真实服务 409 不重置、resetGeneration=null）。
 */
function isOwnTerminalDenial(error: unknown, opAccessScope: string): boolean {
  if (!error || typeof error !== "object") return false;
  const bag = error as {
    name?: unknown;
    connectionGeneration?: unknown;
    resetGeneration?: unknown;
    accessScope?: unknown;
  };
  if (bag.name !== "AttachmentRequestError") return false;
  const status = errorStatus(error);
  if (status !== 401 && status !== 403 && status !== 409) return false;
  if (typeof bag.connectionGeneration !== "number" || typeof bag.resetGeneration !== "number") return false;
  if (!Number.isFinite(bag.connectionGeneration) || !Number.isFinite(bag.resetGeneration)) return false;
  if (bag.resetGeneration <= bag.connectionGeneration) return false;
  return typeof bag.accessScope === "string" && bag.accessScope.length > 0 && bag.accessScope === opAccessScope;
}

function invalidationError(reason: BoardImageInvalidationReason, attachmentId?: string): BoardImagePoolError {
  const tag = attachmentId ? "（附件 " + attachmentId + "）" : "";
  switch (reason) {
    case "deleted":
      return new BoardImagePoolError("附件已删除或无法访问" + tag + "（可以重新关联或重试）", "attachment_deleted", 404);
    case "auth":
      return new BoardImagePoolError("附件无法访问：授权已失效或权限不足" + tag + "（可以重试）", "auth", 403);
    case "missing":
      return new BoardImagePoolError("附件源文件不可用或已变更" + tag + "（可以重新定位或重试）", "attachment_missing", 409);
    case "approval":
      return new BoardImagePoolError("打开附件需要你批准后才能继续" + tag, "pending_approval", 409);
    case "revoked":
      return new BoardImagePoolError("附件访问已被撤销" + tag + "（可以重试）", "revoked", 403);
    case "relocated":
      return new BoardImagePoolError("附件位置已变化" + tag + "，请重试", "relocated");
    case "scope":
      return new BoardImagePoolError("访问会话已变化，图片资源需要重新获取", "scope");
    case "board":
      return new BoardImagePoolError("板面已切换，图片资源已释放", "board");
    case "dispose":
      return new BoardImagePoolClosedError();
    case "evicted":
      return new BoardImagePoolError("图片资源已按预算释放，请重试", "evicted");
    default:
      return new BoardImagePoolError("图片内容已变化，请重试", "content_changed");
  }
}

function encodeKey(boardId: string, accessScope: string, attachmentId: string): string {
  const enc = (value: string) => value.replace(/\\/g, "\\\\").replace(/\u001f/g, "\\u001f");
  return enc(boardId) + "\u001f" + enc(accessScope) + "\u001f" + enc(attachmentId);
}

/** [Phase 4A2] 预览键：与 A1 原图键在同一编码空间但固定多两段（preview|tier），绝不与原图键碰撞。 */
function encodePreviewKey(boardId: string, accessScope: string, attachmentId: string, tier: ThumbnailTier): string {
  return encodeKey(boardId, accessScope, attachmentId) + "\u001fpreview\u001f" + String(tier);
}

/** 预览键末尾的档位；原图键返回 null（键空间严格分离，不靠条目字段猜测）。 */
function previewKeyTierOf(key: string): ThumbnailTier | null {
  const at = key.lastIndexOf("\u001fpreview\u001f");
  if (at < 0) return null;
  const value = Number(key.slice(at + 9));
  return (IMAGE_RESOLUTION_TIERS as readonly number[]).includes(value) ? (value as ThumbnailTier) : null;
}

function blobLike(value: unknown): value is Blob {
  if (!value || typeof value !== "object") return false;
  const b = value as { size?: unknown; slice?: unknown; type?: unknown };
  return typeof b.size === "number" && Number.isFinite(b.size) && b.size >= 0 && typeof b.slice === "function";
}

// ---------------------------------------------------------------------------
// 默认服务适配（懒加载：纯单测与注入 fetchContent 时不加载服务模块）
// ---------------------------------------------------------------------------

async function defaultFetchContent(attachmentId: string, options: { signal: AbortSignal }): Promise<BoardImageFetchedContent> {
  const mod = (await import("../../services/attachments")) as unknown as Record<string, unknown>;
  const fn = mod.fetchAttachmentImageSource;
  if (typeof fn !== "function") throw new BoardImagePoolError("当前环境缺少图片内容读取入口", "unavailable");
  const out: unknown = await (fn as (id: string, o: { signal?: AbortSignal }) => Promise<unknown>)(attachmentId, { signal: options.signal });
  if (out && typeof out === "object" && "blob" in (out as Record<string, unknown>)) {
    const bag = out as { blob?: unknown; contentVersion?: unknown };
    return { blob: bag.blob as Blob, contentVersion: typeof bag.contentVersion === "string" ? bag.contentVersion : "" };
  }
  return { blob: out as Blob, contentVersion: "" };
}

async function defaultVerifyContent(
  attachmentId: string,
  expectedVersion: string,
  options: { signal: AbortSignal },
): Promise<BoardImageVerification> {
  const mod = (await import("../../services/attachments")) as unknown as Record<string, unknown>;
  const fn = mod.verifyAttachmentImageSource;
  if (typeof fn !== "function") return { unchanged: false, contentVersion: "" };
  const out: unknown = await (fn as (id: string, expected: string, o: { signal?: AbortSignal }) => Promise<unknown>)(attachmentId, expectedVersion, {
    signal: options.signal,
  });
  if (out && typeof out === "object") {
    const bag = out as { unchanged?: unknown; contentVersion?: unknown };
    return { unchanged: bag.unchanged === true, contentVersion: typeof bag.contentVersion === "string" ? bag.contentVersion : "" };
  }
  return { unchanged: false };
}

async function defaultResolveAccessScope(): Promise<string> {
  try {
    const mod = (await import("../../services/backend")) as unknown as Record<string, unknown>;
    if (typeof mod.resolveAttachmentAccessScope === "function") {
      const value: unknown = await (mod.resolveAttachmentAccessScope as () => unknown)();
      if (typeof value === "string" && value.trim()) return value.trim();
    }
  } catch {
    /* 回退：不暴露任何令牌，只用一个不透明默认范围 */
  }
  return "default";
}

/** [Phase 4A2] 默认预览读取：懒加载 fetchAttachmentImagePreview，并复核连接代次与请求 signal。 */
async function defaultFetchPreview(
  attachmentId: string,
  tier: ThumbnailTier,
  options: { signal: AbortSignal },
): Promise<AttachmentImagePreview> {
  const mod = (await import("../../services/attachments")) as unknown as Record<string, unknown>;
  const fn = mod.fetchAttachmentImagePreview;
  if (typeof fn !== "function") throw new BoardImagePoolError("当前环境缺少图片预览读取入口", "unavailable");
  const out: unknown = await (fn as (id: string, t: number, o: { signal?: AbortSignal }) => Promise<unknown>)(attachmentId, tier, {
    signal: options.signal,
  });
  return out as AttachmentImagePreview;
}

// ---------------------------------------------------------------------------
// 工厂
// ---------------------------------------------------------------------------

export function createBoardImageResourcePool(options: CreateBoardImageResourcePoolOptions = {}): BoardImageResourcePool {
  const opts = options && typeof options === "object" ? options : {};
  const configuredBoardId = typeof opts.boardId === "string" ? opts.boardId.trim() : "";
  const budgetBytes = nonNegative(opts.budgetBytes, BOARD_IMAGE_SOURCE_BUDGET);
  const maxEntries = nonNegative(opts.maxEntries, BOARD_IMAGE_SOURCE_MAX_ENTRIES);
  const maxConcurrentReads = positiveInt(opts.maxConcurrentReads, BOARD_IMAGE_MAX_CONCURRENT_READS);
  const maxConcurrentVerifications = positiveInt(opts.maxConcurrentVerifications, BOARD_IMAGE_MAX_CONCURRENT_VERIFICATIONS);
  const handoffGraceMs = nonNegative(opts.handoffGraceMs, BOARD_IMAGE_HANDOFF_GRACE_MS);
  const reuseFreshMs = nonNegative(opts.reuseFreshMs, BOARD_IMAGE_REUSE_FRESH_MS);
  const now = typeof opts.now === "function" ? opts.now : () => Date.now();
  const scheduleTimer = typeof opts.scheduleTimer === "function" ? opts.scheduleTimer : (fn: () => void, ms: number) => setTimeout(fn, ms);
  const cancelTimer = typeof opts.cancelTimer === "function" ? opts.cancelTimer : (handle: unknown) => { try { clearTimeout(handle as ReturnType<typeof setTimeout>); } catch { /* ignore */ } };
  const fetchContent = typeof opts.fetchContent === "function" ? opts.fetchContent : defaultFetchContent;
  const verifyContent = typeof opts.verifyContent === "function" ? opts.verifyContent : defaultVerifyContent;
  const resolveAccessScope = typeof opts.resolveAccessScope === "function" ? opts.resolveAccessScope : defaultResolveAccessScope;
  const fetchPreview = typeof opts.fetchPreview === "function" ? opts.fetchPreview : defaultFetchPreview;
  const previewPendingCooldownMs = nonNegative(opts.previewPendingCooldownMs, BOARD_IMAGE_PREVIEW_PENDING_COOLDOWN_MS);

  const entries = new Map<string, Entry>();
  const detached = new Set<Entry>();
  const transientResources = new Set<TransientResource>();
  const inflight = new Map<string, RequestOp>();
  /** [Phase 4A2] 预览在途读取（键空间含 preview|tier，与原图 inflight 分离）。 */
  const previewInflight = new Map<string, PreviewRequestOp>();
  /** [Phase 4A2] 预览键 → pending/deferred/unavailable 冷却到期时间（原始毫秒时间戳）；不进入 blocked 终态。 */
  const previewPendingUntil = new Map<string, number>();
  /** [Phase 4A2] 预览冷却键 → 所属附件 id（用于精确按附件清除，不误伤其它附件）。 */
  const previewPendingOwners = new Map<string, string>();
  const verifyQueue: VerifyOp[] = [];
  const blocked = new Map<string, BlockedRecord>();
  const liveLeases = new Set<LeaseImpl>();
  const poolListeners = new Set<(event: BoardImagePoolInvalidatedEvent) => void>();
  const recoveredListeners = new Set<(event: BoardImagePoolRecoveredEvent) => void>();
  const keyChains = new Map<string, Promise<void>>();
  const activeVerifyOps = new Set<VerifyOp>();

  let disposed = false;
  let generation = 0;
  /** 仅真实连接重置递增：取消请求时记下纪元，迟到错误只有在纪元未再前进时才可能是自身触发的拒绝。 */
  let connectionResetEpoch = 0;
  let activeScope: string | null = null;
  let activeReads = 0;
  /** [Phase 4A2] 预览读取独立并发槽（不与原图读取槽互相占用；共享内存预算与条目上限）。 */
  let activePreviewReads = 0;
  let activeVerifications = 0;
  let requestSeq = 0;
  let touchSeq = 0;
  let pumpScheduled = false;
  let previewPumpScheduled = false;
  let verifyPumpScheduled = false;

  let hits = 0;
  let misses = 0;
  let coalescedJoins = 0;
  let fullContentReads = 0;
  let contentBytesRead = 0;
  let fullFailures = 0;
  let validations = 0;
  let validationHits = 0;
  let validationChanged = 0;
  let evictions = 0;
  let invalidations = 0;
  let handoffCancelled = 0;
  let released = 0;
  let staleDiscarded = 0;
  let cancelledRequests = 0;
  let previewReads = 0;
  let previewBytesRead = 0;
  let previewHits = 0;
  let previewCoalescedJoins = 0;
  let previewFallbacks = 0;
  /** [Phase 4A2] 预览读取底层失败（202 / 网络 / 5xx / 200 元数据无效）次数；回退原图另计 previewFallbacks。 */
  let previewFailuresTotal = 0;
  let overBudgetEvents = 0;
  let overBudgetPeakActiveBytes = 0;
  let overBudgetState = false;

  function assertActive(): void {
    if (disposed) throw new BoardImagePoolClosedError();
  }

  // -------------------------------------------------------------------------
  // [Phase 4A2] 预览纯辅助：档位/提示收敛、元数据校验、pending 冷却
  // -------------------------------------------------------------------------

  function prunePreviewPending(): void {
    if (previewPendingUntil.size === 0) return;
    const t = now();
    for (const [key, until] of previewPendingUntil) {
      if (!(t < until)) {
        previewPendingUntil.delete(key);
        previewPendingOwners.delete(key);
      }
    }
  }

  function isPreviewPending(key: string): boolean {
    prunePreviewPending();
    return previewPendingUntil.has(key);
  }

  function markPreviewPending(key: string, attachmentId: string): void {
    prunePreviewPending();
    if (previewPendingCooldownMs > 0) {
      previewPendingUntil.set(key, now() + previewPendingCooldownMs);
      previewPendingOwners.set(key, attachmentId);
    } else {
      previewPendingUntil.delete(key);
      previewPendingOwners.delete(key);
    }
  }

  function previewPendingCount(): number {
    prunePreviewPending();
    return previewPendingUntil.size;
  }

  function clearPreviewPending(key?: string): void {
    if (key === undefined) {
      previewPendingUntil.clear();
      previewPendingOwners.clear();
    } else {
      previewPendingUntil.delete(key);
      previewPendingOwners.delete(key);
    }
  }

  /** [Phase 4A2] 只清目标附件的 pending 冷却（按 owner 精确匹配；不清其它附件）。 */
  function clearPreviewPendingForAttachment(attachmentId: string): boolean {
    let changed = false;
    for (const [key, owner] of [...previewPendingOwners]) {
      if (owner !== attachmentId) continue;
      previewPendingOwners.delete(key);
      previewPendingUntil.delete(key);
      changed = true;
    }
    // 兜底：冷却到期清理后 owner 表已无记录，但键仍可能残留（正常 prune 会成对清理）。
    return changed;
  }

  function normalizeTier(value: unknown): ThumbnailTier | null {
    return typeof value === "number" && (IMAGE_RESOLUTION_TIERS as readonly number[]).includes(value) ? (value as ThumbnailTier) : null;
  }

  /**
   * 解析本次 cover/lite 请求是否走预览、目标档位。
   * - purpose='detail'、allowPreview=false、无任何尺寸提示的旧调用 → null（A1 原图路径，lease 形状不变）；
   * - preferredTier 合法且 allowPreview 未禁止：直接采用该档（迟滞/当前档位由组件决定）；
   * - 否则 computeImageResolution({purpose:'cover'|'lite', ...})：useOriginalFallback 或非法 → null；
   * - preferredTier 显式给出但非法、且无有效尺寸提示 → null（非法输入不产生预览请求）。
   */
  function resolvePreviewTarget(options: AcquireBoardImageOptions): { tier: ThumbnailTier; recipeHint: string } | null {
    if (options.purpose !== "cover" && options.purpose !== "lite") return null;
    if (options.allowPreview === false) return null;
    const preferred = options.preferredTier === undefined ? null : normalizeTier(options.preferredTier);
    if (options.preferredTier !== undefined && preferred === null) return null;
    const hasWidth = typeof options.displayWidthCss === "number" && Number.isFinite(options.displayWidthCss) && options.displayWidthCss > 0;
    const hasHeight = typeof options.displayHeightCss === "number" && Number.isFinite(options.displayHeightCss) && options.displayHeightCss > 0;
    // 契约：requiredPixels > 2048（或 purpose=detail）走原图回退；preferredTier 是组件的迟滞建议，
    // 但仍不能绕过「需求超过最大档 / 显式 NaN / 非有限显示需求」的保守回退。
    if (preferred !== null) {
      const origW = options.originalWidth;
      const origH = options.originalHeight;
      const origKnown = typeof origW === "number" && Number.isFinite(origW) && origW > 0 && typeof origH === "number" && Number.isFinite(origH) && origH > 0;
      // 原图本身最大边 <= 指定档位：后端不会生成冗余预览，直接走原图回退（不发起注定 202 unavailable 的请求）。
      if (origKnown && Math.max(origW as number, origH as number) <= preferred) return null;
      if (hasWidth || hasHeight) {
        // 用与契约相同的像素需求公式：需求 > 2048（或溢出 / 非法）→ 原图回退，preferredTier 不能绕过该保护。
        const probe = computeImageResolution({
          purpose: options.purpose,
          displayWidthCss: Number(options.displayWidthCss),
          displayHeightCss: Number(options.displayHeightCss),
          dpr: Number(options.dpr),
          originalWidth: origKnown ? origW : undefined,
          originalHeight: origKnown ? origH : undefined,
          currentTier: preferred,
        });
        if (!(probe.requiredPixels <= 2048)) return null;
      }
      return { tier: preferred, recipeHint: "" };
    }
    const hasOriginal =
      typeof options.originalWidth === "number" && Number.isFinite(options.originalWidth) && options.originalWidth > 0 &&
      typeof options.originalHeight === "number" && Number.isFinite(options.originalHeight) && options.originalHeight > 0;
    if (!hasWidth && !hasHeight && !hasOriginal) return null;
    const decision = computeImageResolution({
      purpose: options.purpose,
      displayWidthCss: Number(options.displayWidthCss),
      displayHeightCss: Number(options.displayHeightCss),
      dpr: Number(options.dpr),
      originalWidth: options.originalWidth,
      originalHeight: options.originalHeight,
      ...(options.preferredTier !== undefined ? { currentTier: options.preferredTier } : {}),
    });
    if (decision.useOriginalFallback) return null;
    const tier = normalizeTier(decision.tier);
    if (tier === null) return null;
    return { tier, recipeHint: "" };
  }

  function previewMetaOf(preview: unknown, requestedTier: ThumbnailTier): PreviewFetchedContent | null {
    if (!preview || typeof preview !== "object") return null;
    const p = preview as Partial<AttachmentImagePreview> & { blob?: unknown; bytes?: unknown };
    if (!blobLike(p.blob)) return null;
    const blob = p.blob;
    if (!(blob.size > 0)) return null;
    const contentVersion = typeof p.contentVersion === "string" ? p.contentVersion.trim() : "";
    const recipe = typeof p.recipe === "string" ? p.recipe.trim() : "";
    const posInt = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v > 0 ? Math.floor(v) : null);
    const tier = normalizeTier(p.tier);
    const originalWidth = posInt(p.originalWidth);
    const originalHeight = posInt(p.originalHeight);
    const originalBytes = posInt(p.originalBytes);
    const previewWidth = posInt(p.previewWidth);
    const previewHeight = posInt(p.previewHeight);
    if (!contentVersion || !recipe || tier === null || tier !== requestedTier) return null;
    if (originalWidth === null || originalHeight === null || originalBytes === null || previewWidth === null || previewHeight === null) return null;
    return { blob, contentVersion, recipe, tier, originalWidth, originalHeight, originalBytes, previewWidth, previewHeight };
  }

  function previewPendingError(err: unknown): { status: string; tier: number } | null {
    if (!err || typeof err !== "object") return null;
    const bag = err as { name?: unknown; status?: unknown; tier?: unknown };
    if (bag.name !== "AttachmentImagePreviewPendingError") return null;
    return { status: String(bag.status ?? ""), tier: typeof bag.tier === "number" ? bag.tier : Number.NaN };
  }

  // -------------------------------------------------------------------------
  // lease
  // -------------------------------------------------------------------------

  class LeaseImpl implements BoardImageLease {
    readonly identity: BoardImageIdentity;
    readonly component: Resource;
    released = false;
    invalidated = false;
    reason: BoardImageInvalidationReason | undefined;
    subscribers: Set<(reason: BoardImageInvalidationReason) => void> | undefined;
    constructor(
      private readonly resource: Resource,
      identity: BoardImageIdentity,
      private readonly attachmentId: string,
    ) {
      this.identity = Object.freeze(identity);
      this.component = resource;
    }
    get blob(): Blob {
      return this.resource.blob;
    }
    get bytes(): number {
      return this.resource.bytes;
    }
    get contentVersion(): string {
      return this.resource.contentVersion;
    }
    get representation(): BoardImageRepresentation {
      // 原图（含 A1 旧路径与 detail）始终 kind='original'；预览租约携带 tier 与 recipe。
      return this.resource.representation ?? ORIGINAL_REPRESENTATION;
    }
    get originalWidth(): number | undefined {
      return this.resource.preview?.originalWidth;
    }
    get originalHeight(): number | undefined {
      return this.resource.preview?.originalHeight;
    }
    get originalBytes(): number | undefined {
      return this.resource.preview?.originalBytes;
    }
    get previewWidth(): number | undefined {
      return this.resource.preview?.previewWidth;
    }
    get previewHeight(): number | undefined {
      return this.resource.preview?.previewHeight;
    }
    get recipe(): string | undefined {
      return this.resource.preview?.recipe;
    }
    release(): void {
      releaseLease(this);
    }
    subscribeInvalidated(cb: (reason: BoardImageInvalidationReason) => void): () => void {
      if (typeof cb !== "function") return () => undefined;
      if (this.invalidated) {
        try {
          cb(this.reason ?? "revoked");
        } catch {
          /* 回调异常不影响调用方 */
        }
        return () => undefined;
      }
      if (!this.subscribers) this.subscribers = new Set();
      const set = this.subscribers;
      set.add(cb);
      return () => {
        set.delete(cb);
      };
    }
    markInvalidated(reason: BoardImageInvalidationReason): void {
      if (this.invalidated) return;
      this.invalidated = true;
      this.reason = reason;
      const callbacks = this.subscribers ? [...this.subscribers] : [];
      if (this.subscribers) this.subscribers.clear();
      for (const cb of callbacks) {
        try {
          cb(reason);
        } catch {
          /* 订阅方异常不影响其它订阅方 / 清理 */
        }
      }
    }
  }

  function createLease(resource: Resource, requested: BoardImageIdentity): LeaseImpl {
    resource.references += 1;
    if (!resource.transient) {
      resource.lastUsedAt = now();
      resource.touchSeq = ++touchSeq;
    }
    const identity: BoardImageIdentity = { boardId: requested.boardId, attachmentId: requested.attachmentId };
    if (typeof requested.attachmentVersion === "string" && requested.attachmentVersion) identity.attachmentVersion = requested.attachmentVersion;
    if (typeof requested.sourceRevision === "string" && requested.sourceRevision) identity.sourceRevision = requested.sourceRevision;
    void identity;
    const lease = new LeaseImpl(resource, identity, requested.attachmentId);
    liveLeases.add(lease);
    return lease;
  }

  function releaseLease(lease: LeaseImpl): void {
    if (lease.released) return;
    lease.released = true;
    liveLeases.delete(lease);
    const resource = lease.component;
    resource.references = Math.max(0, resource.references - 1);
    released += 1;
    lease.subscribers = undefined;
    if (!resource.transient) {
      if (entries.get(resource.key) === resource) {
        resource.lastUsedAt = now();
        resource.touchSeq = ++touchSeq;
      } else {
        detached.delete(resource);
      }
    } else if (resource.references <= 0) {
      transientResources.delete(resource);
    }
    trimInternal();
  }

  function notifyLeases(attachmentId: string, reason: BoardImageInvalidationReason): void {
    for (const lease of [...liveLeases]) {
      if (lease.released || lease.invalidated) continue;
      if (lease.identity.attachmentId !== attachmentId) continue;
      lease.markInvalidated(reason);
    }
  }

  // -------------------------------------------------------------------------
  // waiter
  // -------------------------------------------------------------------------

  function createWaiter(options: AcquireBoardImageOptions): Waiter {
    let resolveFn!: (lease: BoardImageLease) => void;
    let rejectFn!: (error: unknown) => void;
    const promise = new Promise<BoardImageLease>((resolve, reject) => {
      resolveFn = resolve;
      rejectFn = reject;
    });
    const limit = options.sizeLimitBytes;
    const waiter: Waiter = {
      id: Symbol("boardImageConsumer"),
      priority: options.priority,
      sizeLimitBytes: typeof limit === "number" && Number.isFinite(limit) && limit >= 0 ? limit : null,
      signal: options.signal ?? null,
      promise,
      resolve: resolveFn,
      reject: rejectFn,
      settled: false,
      op: null,
      abortListener: null,
    };
    return waiter;
  }

  function bindAbort(waiter: Waiter): void {
    const signal = waiter.signal;
    if (!signal) return;
    const onAbort = (): void => {
      if (waiter.settled) return;
      const op = waiter.op;
      waiter.settled = true;
      cleanupAbort(waiter);
      if (op) {
        op.waiters.delete(waiter.id);
        waiter.op = null;
      }
      waiter.reject(abortError());
      if (op) onWaiterLeft(op);
    };
    waiter.abortListener = onAbort;
    signal.addEventListener("abort", onAbort, { once: true });
  }

  function cleanupAbort(waiter: Waiter): void {
    const signal = waiter.signal;
    const listener = waiter.abortListener;
    if (signal && listener) {
      try {
        signal.removeEventListener("abort", listener);
      } catch {
        /* ignore */
      }
    }
    waiter.abortListener = null;
  }

  function settleResolve(waiter: Waiter, lease: BoardImageLease): void {
    if (waiter.settled) {
      try {
        lease.release();
      } catch {
        /* ignore */
      }
      return;
    }
    waiter.settled = true;
    cleanupAbort(waiter);
    waiter.op = null;
    waiter.resolve(lease);
  }

  function settleReject(waiter: Waiter, error: unknown): void {
    if (waiter.settled) return;
    waiter.settled = true;
    cleanupAbort(waiter);
    waiter.op = null;
    waiter.reject(error);
  }

  function rejectAll(op: RequestOp | VerifyOp | PreviewRequestOp, error: unknown): void {
    const list = [...op.waiters.values()];
    op.waiters.clear();
    for (const waiter of list) settleReject(waiter, error);
  }

  function grantWaiters(waiters: Waiter[], resource: Resource, requestedIdentity: (w: Waiter) => BoardImageIdentity): void {
    for (const waiter of waiters) {
      if (waiter.settled) continue;
      if (waiter.sizeLimitBytes !== null && resource.bytes > waiter.sizeLimitBytes) {
        // [Phase 4A2] 预览租约超限时用预览超限类型（仍是 BoardImageSizeLimitError 子类，bytes/limit 为真实预览 Blob 值）。
        settleReject(
          waiter,
          resource.preview
            ? new BoardImagePreviewSizeLimitError(resource.bytes, waiter.sizeLimitBytes)
            : new BoardImageSizeLimitError(resource.bytes, waiter.sizeLimitBytes),
        );
        continue;
      }
      const lease = createLease(resource, requestedIdentity(waiter));
      settleResolve(waiter, lease);
    }
  }

  // -------------------------------------------------------------------------
  // 预算 / 淘汰
  // -------------------------------------------------------------------------

  function currentUsage(): { bytes: number; activeBytes: number; activeEntries: number; references: number } {
    let bytes = 0;
    let activeBytes = 0;
    let activeEntries = 0;
    let references = 0;
    for (const entry of entries.values()) {
      bytes += entry.bytes;
      references += entry.references;
      if (entry.references > 0 && !entry.invalidated) {
        activeEntries += 1;
        activeBytes += entry.bytes;
      }
    }
    // 已脱离缓存（forceRefresh 退役、range 失效、淘汰等）的资源：缓存层 invalidated 只表示「不再可复用」；
    // 仍被消费者持有的有效 live lease 必须如实计入 references/activeEntries/activeBytes，不能隐藏隐藏用户仍看得到的合法详情。
    // 已失效被标记的旧 lease 不再计 active；transient 同理。
    const detachedSeen = new Set<Resource>();
    for (const lease of liveLeases) {
      if (lease.released || lease.invalidated) continue;
      const res = (lease as unknown as { component?: Resource }).component;
      if (!res) continue;
      if (res.transient) {
        if (!transientResources.has(res as TransientResource)) continue;
        if (!detachedSeen.has(res)) {
          detachedSeen.add(res);
          if (res.references > 0) { activeEntries += 1; activeBytes += res.bytes; }
        }
        references += 1;
        continue;
      }
      const entry = res as Entry;
      if (entries.get(entry.key) === entry) continue; // 现役表条目已在上面统计
      if (!detached.has(entry)) continue;
      if (!detachedSeen.has(entry)) {
        detachedSeen.add(entry);
        activeEntries += 1;
        activeBytes += entry.bytes;
      }
      references += 1;
    }
    return { bytes, activeBytes, activeEntries, references };
  }

  function trimInternal(): void {
    if (disposed) return;
    // 兜底清理无效 / 旧代次条目（正常路径已即时删除）
    for (const entry of [...entries.values()]) {
      if (entry.invalidated || entry.generation !== generation) {
        if (entries.get(entry.key) === entry) entries.delete(entry.key);
        if (entry.references > 0) detached.add(entry);
      }
    }
    // 超预算 / 超条目上限：只淘汰无消费者且无等待校验的 LRU 条目；使用中的绝不提前释放
    while (true) {
      let bytes = 0;
      for (const entry of entries.values()) bytes += entry.bytes;
      if (bytes <= budgetBytes && entries.size <= maxEntries) break;
      // 先淘汰已失效的（若还有残留）
      const candidates: Entry[] = [];
      for (const entry of entries.values()) {
        if (entry.references > 0) continue;
        if (entry.verification && entry.verification.waiters.size > 0) continue;
        candidates.push(entry);
      }
      if (candidates.length === 0) break;
      candidates.sort((a, b) => a.lastUsedAt - b.lastUsedAt || a.touchSeq - b.touchSeq || b.bytes - a.bytes);
      const victim = candidates[0];
      entries.delete(victim.key);
      victim.invalidated = true;
      if (victim.verification) {
        cancelVerification(victim.verification, invalidationError("evicted", victim.attachmentId));
      }
      evictions += 1;
      invalidations += 1;
    }
    const usage = currentUsage();
    const over = usage.bytes > budgetBytes || usage.activeBytes > budgetBytes || entries.size > maxEntries;
    if (over) {
      if (usage.activeBytes > overBudgetPeakActiveBytes) overBudgetPeakActiveBytes = usage.activeBytes;
      if (!overBudgetState) {
        overBudgetState = true;
        overBudgetEvents += 1;
      }
    } else {
      overBudgetState = false;
    }
  }

  // -------------------------------------------------------------------------
  // 原始内容读取
  // -------------------------------------------------------------------------

  function schedulePumpReads(): void {
    if (disposed || pumpScheduled) return;
    pumpScheduled = true;
    void Promise.resolve().then(() => {
      pumpScheduled = false;
      pumpReads();
    });
  }

  function pumpReads(): void {
    if (disposed) return;
    while (activeReads < maxConcurrentReads) {
      const queued: RequestOp[] = [];
      for (const req of inflight.values()) {
        if (req.state === "queued" && req.generation === generation && req.waiters.size > 0) queued.push(req);
      }
      if (queued.length === 0) break;
      queued.sort((a, b) => RANK[a.priority] - RANK[b.priority] || a.seq - b.seq);
      beginRequest(queued[0]);
    }
  }

  function isStaleRequest(req: RequestOp): boolean {
    return disposed || req.generation !== generation || req.state === "cancelled" || inflight.get(req.key) !== req;
  }

  function beginRequest(req: RequestOp): void {
    req.state = "reading";
    activeReads += 1;
    fullContentReads += 1;
    const controller = req.controller;
    void (async () => {
      try {
        const out: unknown = await fetchContent(req.attachmentId, { signal: controller.signal });
        let rawBlob: unknown;
        let version = "";
        if (out && typeof out === "object" && "blob" in (out as Record<string, unknown>)) {
          const bag = out as { blob?: unknown; contentVersion?: unknown };
          rawBlob = bag.blob;
          if (typeof bag.contentVersion === "string") version = bag.contentVersion.trim();
        } else {
          rawBlob = out;
        }
        if (!blobLike(rawBlob)) throw new Error("取到的图片字节无效");
        if (isStaleRequest(req)) {
          staleDiscarded += 1;
          // 旧 scope / 已取消仍持有等待者：明确以 scope 取消错误结算，绝不发布旧 bytes 或留给 Promise 悬挂。
          if (req.waiters.size > 0) rejectAll(req, invalidationError("scope", req.attachmentId));
          return;
        }
        completeRequest(req, rawBlob, version);
      } catch (error) {
        // R6：真实服务只在「请求自身仍有效 → resetBackend() → 带绑定标注抛 AttachmentRequestError(401/403)」时
        // 才提供自身拒绝的证据。其它原因导致的连接重置、范围切换或取消后迟到的终态错误不是有效授权拒绝：
        // 按失效丢弃，不执行 resetBackend、不写 blocked、不广播，不撤销新范围里的任何条目/租约。
        const ownDenial =
          req.scopeReset === true &&
          req.connectionResetAt !== undefined &&
          req.connectionResetAt === connectionResetEpoch &&
          !disposed &&
          isOwnTerminalDenial(error, req.accessScope);
        if (ownDenial) {
          const classified = classifyTerminalError(error);
          if (classified.terminal && classified.reason) {
            // 等待者拿到真实终态拒绝（保留 status / 原始 message 供 UI 可读展示）。
            rejectAll(req, error);
            invalidateAttachmentInternal(req.attachmentId, { reason: classified.reason, block: true, error, emit: true });
          }
          staleDiscarded += 1;
          return;
        }
        if (isStaleRequest(req)) {
          staleDiscarded += 1;
          // 迟到的失效结果：等待者由 finally 的 scopeError 回退（或在取消时已结算），不会悬挂。
          return;
        }
        failRequest(req, error);
      } finally {
        // 运行中旧 scope 请求落定后，仍未结算的等待者回退到 scope 取消错误（成功旧字节已丢弃/非终态）。
        if (req.scopeError !== undefined && req.waiters.size > 0) rejectAll(req, req.scopeError);
        activeReads = Math.max(0, activeReads - 1);
        if (!disposed) pumpReads();
      }
    })();
  }

  function clearGrace(req: RequestOp): void {
    if (!req.hasGraceTimer) return;
    req.hasGraceTimer = false;
    const handle = req.graceTimer;
    req.graceTimer = null;
    try {
      cancelTimer(handle);
    } catch {
      /* ignore */
    }
  }

  function scheduleGrace(req: RequestOp): void {
    if (disposed || req.hasGraceTimer) return;
    if (req.state !== "queued" && req.state !== "reading") return;
    req.hasGraceTimer = true;
    const handle = scheduleTimer(() => {
      if (!req.hasGraceTimer) return;
      req.hasGraceTimer = false;
      req.graceTimer = null;
      if (disposed || (req.state !== "queued" && req.state !== "reading")) return;
      if (req.waiters.size > 0) return;
      if (req.generation !== generation || inflight.get(req.key) !== req) return;
      req.state = "cancelled";
      inflight.delete(req.key);
      handoffCancelled += 1;
      cancelledRequests += 1;
      try {
        req.controller.abort();
      } catch {
        /* ignore */
      }
      pumpReads();
    }, handoffGraceMs);
    req.graceTimer = handle;
  }

  function onWaiterLeft(op: RequestOp | VerifyOp | PreviewRequestOp): void {
    if (op.kind === "verify") {
      if (op.waiters.size === 0) cancelVerification(op, abortError());
      return;
    }
    if (op.kind === "preview") {
      if (op.waiters.size === 0) schedulePreviewGrace(op);
      return;
    }
    if (op.waiters.size === 0) scheduleGrace(op);
  }

  function cancelRequest(req: RequestOp, error: unknown, options: { holdForTerminal?: boolean } = {}): void {
    if (req.state === "cancelled" || req.state === "done" || req.state === "failed") return;
    req.state = "cancelled";
    clearGrace(req);
    if (inflight.get(req.key) === req) inflight.delete(req.key);
    try {
      req.controller.abort();
    } catch {
      /* ignore */
    }
    if (options.holdForTerminal) {
      // 运行中的真实底层 Promise 尚未结算：保留 waiter 到它结算，以免抢先用 scope 错误结算而吞掉原始 401/403。
      // 请求已从 inflight 移除/代次已变，旧字节不会被发布；结算后的终态由 beginRequest catch 归因（finally 回退 scope）。
      // 有界安全网：真实终态 throw 的 Promise 拒绝微任务先于 timer；若底层忽略 abort 永不 settle，下一 macrotask 明确以 scope 错误收尾（只影响本旧 req 的 waiters，不碰新任务）。
      setTimeout(() => {
        if (req.waiters.size > 0) rejectAll(req, invalidationError("scope", req.attachmentId));
      }, 0);
    } else {
      // 未启动/排队请求没有底层 Promise，直接以范围错误结算。
      rejectAll(req, error);
    }
    if (!disposed) pumpReads();
  }

  function failRequest(req: RequestOp, error: unknown): void {
    req.state = "failed";
    clearGrace(req);
    if (inflight.get(req.key) === req) inflight.delete(req.key);
    fullFailures += 1;
    const classified = classifyTerminalError(error);
    rejectAll(req, error);
    if (classified.terminal && classified.reason) {
      invalidateAttachmentInternal(req.attachmentId, { reason: classified.reason, block: true, error, emit: true });
    }
    if (!disposed) pumpReads();
  }

  function completeRequest(req: RequestOp, blob: Blob, contentVersion: string): void {
    req.state = "done";
    clearGrace(req);
    if (inflight.get(req.key) === req) inflight.delete(req.key);
    const actualBytes = blob.size;
    contentBytesRead += actualBytes;
    const waiters = [...req.waiters.values()];
    req.waiters.clear();
    for (const waiter of waiters) waiter.op = null;

    const accepted = waiters.filter((waiter) => {
      if (waiter.settled) return false;
      if (waiter.sizeLimitBytes !== null && actualBytes > waiter.sizeLimitBytes) {
        settleReject(waiter, new BoardImageSizeLimitError(actualBytes, waiter.sizeLimitBytes));
        return false;
      }
      return true;
    });
    const retainable =
      contentVersion.length > 0 &&
      actualBytes <= budgetBytes &&
      maxEntries > 0 &&
      req.generation === generation &&
      !disposed &&
      accepted.length > 0;
    let resource: Resource | null = null;
    if (retainable) {
      const entry: Entry = {
        transient: false,
        blob,
        bytes: actualBytes,
        contentVersion,
        references: 0,
        invalidated: false,
        key: req.key,
        boardId: req.boardId,
        attachmentId: req.attachmentId,
        accessScope: req.accessScope,
        generation: req.generation,
        createdAt: now(),
        verifiedAt: now(),
        lastUsedAt: now(),
        touchSeq: ++touchSeq,
        verification: null,
        representation: null,
      };
      const old = entries.get(req.key);
      if (old && old !== entry) {
        if (old.verification) {
          cancelVerification(old.verification, invalidationError("changed", old.attachmentId));
          old.verification = null;
        }
        entries.delete(old.key);
        old.invalidated = true;
        if (old.references > 0) detached.add(old);
        invalidations += 1;
      }
      entries.set(req.key, entry);
      resource = entry;
    } else if (accepted.length > 0) {
      const transient: TransientResource = {
        transient: true,
        blob,
        bytes: actualBytes,
        contentVersion,
        references: 0,
        invalidated: false,
        boardId: req.boardId,
        attachmentId: req.attachmentId,
        accessScope: req.accessScope,
        generation: req.generation,
        representation: null,
      };
      transientResources.add(transient);
      resource = transient;
    }
    if (resource) {
      const res = resource;
      grantWaiters(accepted, res, () => ({ boardId: req.boardId, attachmentId: req.attachmentId }));
      if (res.transient && res.references <= 0) transientResources.delete(res as TransientResource);
    }
    trimInternal();
    if (!disposed) pumpReads();
  }

  function routeWaitersToFetch(
    key: string,
    boardId: string,
    attachmentId: string,
    accessScope: string,
    requestGeneration: number,
    waiters: Waiter[],
  ): RequestOp | null {
    // 等待者在同步广播（changed）期间已被取消/退订时不得创建无人读取的孤儿请求（否则下一次 acquire 可能加入一个无消费者的在途）。
    const liveWaiters = waiters.filter((waiter) => !waiter.settled);
    if (liveWaiters.length === 0) return null;
    waiters = liveWaiters;
    const existing = inflight.get(key);
    if (existing && (existing.state === "queued" || existing.state === "reading") && existing.generation === requestGeneration && existing.boardId === boardId) {
      for (const waiter of waiters) {
        if (waiter.settled) continue;
        const join = existing.waiters.size > 0;
        existing.waiters.set(waiter.id, waiter);
        waiter.op = existing;
        if (join) coalescedJoins += 1;
        if (RANK[waiter.priority] < RANK[existing.priority]) existing.priority = waiter.priority;
      }
      clearGrace(existing);
      if (existing.state === "queued") schedulePumpReads();
      return existing;
    }
    if (existing) {
      existing.state = "cancelled";
      clearGrace(existing);
      inflight.delete(key);
    }
    const req: RequestOp = {
      kind: "request",
      seq: ++requestSeq,
      key,
      boardId,
      attachmentId,
      accessScope,
      generation: requestGeneration,
      controller: new AbortController(),
      waiters: new Map(),
      state: "queued",
      priority: "buffer",
      graceTimer: null,
      hasGraceTimer: false,
    };
    inflight.set(key, req);
    misses += 1;
    for (const waiter of waiters) {
      if (waiter.settled) continue;
      const join = req.waiters.size > 0;
      req.waiters.set(waiter.id, waiter);
      waiter.op = req;
      if (join) coalescedJoins += 1;
      if (RANK[waiter.priority] < RANK[req.priority]) req.priority = waiter.priority;
    }
    schedulePumpReads();
    return req;
  }

  // -------------------------------------------------------------------------
  // 校验（verify）
  // -------------------------------------------------------------------------
  // -------------------------------------------------------------------------
  // [Phase 4A2] 预览读取（独立 inflight 通道，继承 R1–R7 与 A1 读取规则）
  // -------------------------------------------------------------------------

  function clearPreviewGrace(op: PreviewRequestOp): void {
    if (!op.hasGraceTimer) return;
    op.hasGraceTimer = false;
    const handle = op.graceTimer;
    op.graceTimer = null;
    try {
      cancelTimer(handle);
    } catch {
      /* ignore */
    }
  }

  function schedulePreviewGrace(op: PreviewRequestOp): void {
    if (disposed || op.hasGraceTimer) return;
    if (op.state !== "queued" && op.state !== "reading") return;
    op.hasGraceTimer = true;
    const handle = scheduleTimer(() => {
      if (!op.hasGraceTimer) return;
      op.hasGraceTimer = false;
      op.graceTimer = null;
      if (disposed || (op.state !== "queued" && op.state !== "reading")) return;
      if (op.waiters.size > 0) return;
      if (op.generation !== generation || previewInflight.get(op.key) !== op) return;
      op.state = "cancelled";
      previewInflight.delete(op.key);
      handoffCancelled += 1;
      cancelledRequests += 1;
      try {
        op.controller.abort();
      } catch {
        /* ignore */
      }
      pumpPreviewReads();
    }, handoffGraceMs);
    op.graceTimer = handle;
  }

  function schedulePumpPreviewReads(): void {
    if (disposed || previewPumpScheduled) return;
    previewPumpScheduled = true;
    void Promise.resolve().then(() => {
      previewPumpScheduled = false;
      pumpPreviewReads();
    });
  }

  function pumpPreviewReads(): void {
    if (disposed) return;
    while (activePreviewReads < maxConcurrentReads) {
      const queued: PreviewRequestOp[] = [];
      for (const req of previewInflight.values()) {
        if (req.state === "queued" && req.generation === generation && req.waiters.size > 0) queued.push(req);
      }
      if (queued.length === 0) break;
      queued.sort((a, b) => RANK[a.priority] - RANK[b.priority] || a.seq - b.seq);
      beginPreviewRequest(queued[0]);
    }
  }

  function isStalePreviewRequest(req: PreviewRequestOp): boolean {
    return disposed || req.generation !== generation || req.state === "cancelled" || previewInflight.get(req.key) !== req;
  }

  function cancelPreviewRequest(req: PreviewRequestOp, error: unknown, options: { holdForTerminal?: boolean } = {}): void {
    if (req.state === "cancelled" || req.state === "done" || req.state === "failed") return;
    req.state = "cancelled";
    clearPreviewGrace(req);
    if (previewInflight.get(req.key) === req) previewInflight.delete(req.key);
    try {
      req.controller.abort();
    } catch {
      /* ignore */
    }
    if (options.holdForTerminal) {
      // 同 A1：运行中的真实底层 Promise 尚未结算 → 保留 waiter 至结算；下一 macrotask 安全网以 scope 错误收尾。
      setTimeout(() => {
        if (req.waiters.size > 0) rejectAll(req, invalidationError("scope", req.attachmentId));
      }, 0);
    } else {
      rejectAll(req, error);
    }
    if (!disposed) pumpPreviewReads();
  }

  function beginPreviewRequest(req: PreviewRequestOp): void {
    req.state = "reading";
    activePreviewReads += 1;
    previewReads += 1;
    const controller = req.controller;
    void (async () => {
      try {
        const out: unknown = await fetchPreview(req.attachmentId, req.tier, { signal: controller.signal });
        if (isStalePreviewRequest(req)) {
          staleDiscarded += 1;
          // 旧 scope / 取消 / 迟到成功：绝不发布预览字节；仍有等待者时以 scope 错误收尾。
          if (req.waiters.size > 0) rejectAll(req, invalidationError("scope", req.attachmentId));
          return;
        }
        const meta = previewMetaOf(out, req.tier);
        if (!meta) {
          // 200 但元数据/正文无效：不是权限终态；按非终态失败处理 → 等待者回退原图一次。
          failPreviewNonTerminal(req, new BoardImagePoolError("图片预览响应无效", "preview_invalid"));
          return;
        }
        completePreviewRequest(req, meta);
      } catch (error) {
        // R6：只有「此请求自身触发的真实 401/403/409 拒绝」才可阻塞；迟到/其它连接重置造成的一律按失效丢弃。
        const ownDenial =
          req.scopeReset === true &&
          req.connectionResetAt !== undefined &&
          req.connectionResetAt === connectionResetEpoch &&
          !disposed &&
          isOwnTerminalDenial(error, req.accessScope);
        if (ownDenial) {
          const classified = classifyTerminalError(error);
          if (classified.terminal && classified.reason) {
            rejectAll(req, error);
            invalidateAttachmentInternal(req.attachmentId, { reason: classified.reason, block: true, error, emit: true });
          }
          staleDiscarded += 1;
          return;
        }
        if (isStalePreviewRequest(req)) {
          staleDiscarded += 1;
          return;
        }
        const pending = previewPendingError(error);
        if (pending) {
          // 202 pending/deferred/unavailable：不是终态错误；记录该键冷却（即使此刻无等待者也不阻塞）。
          markPreviewPending(req.key, req.attachmentId);
          previewFailuresTotal += 1;
          failPreviewFallback(req);
          return;
        }
        const classified = classifyTerminalError(error);
        if (classified.terminal && classified.reason) {
          // 401/403/404/409 明确拒绝：绝无回退原图，按 A1 终态阻塞整个附件并失效所有表示。
          previewFailuresTotal += 1;
          rejectAll(req, error);
          invalidateAttachmentInternal(req.attachmentId, { reason: classified.reason, block: true, error, emit: true });
          return;
        }
        if (isAbortName(error)) {
          // 调用方取消 / 超时：由等待者各自的 abort/timeout 语义处理；取消不是失败、不回退。
          failPreviewAbort(req, error);
          return;
        }
        // 网络 / 5xx / 200 元数据无效等非终态失败：保守回退原图一次。
        previewFailuresTotal += 1;
        failPreviewNonTerminal(req, error);
      } finally {
        // 运行中旧 scope 请求落定后，仍未结算的等待者回退到 scope 取消错误（成功旧字节已在 isStale 丢弃）。
        if (req.scopeError !== undefined && req.waiters.size > 0) rejectAll(req, req.scopeError);
        activePreviewReads = Math.max(0, activePreviewReads - 1);
        if (!disposed) pumpPreviewReads();
      }
    })();
  }

  function failPreviewAbort(req: PreviewRequestOp, error: unknown): void {
    req.state = "failed";
    clearPreviewGrace(req);
    if (previewInflight.get(req.key) === req) previewInflight.delete(req.key);
    rejectAll(req, error);
    if (!disposed) pumpPreviewReads();
  }

  /** 非终态失败：当前键进入短暂 pending 冷却，以免每次重试都重复发起注定失败的预览请求；等待者合法回退原图。 */
  function failPreviewNonTerminal(req: PreviewRequestOp, _error: unknown): void {
    req.state = "failed";
    clearPreviewGrace(req);
    if (previewInflight.get(req.key) === req) previewInflight.delete(req.key);
    markPreviewPending(req.key, req.attachmentId);
    rejectAll(req, PREVIEW_FALLBACK);
    if (!disposed) pumpPreviewReads();
  }

  /** 202：记录 pending 冷却，等待者回退原图一次（不把 pending 当终态阻塞）。 */
  function failPreviewFallback(req: PreviewRequestOp): void {
    req.state = "failed";
    clearPreviewGrace(req);
    if (previewInflight.get(req.key) === req) previewInflight.delete(req.key);
    rejectAll(req, PREVIEW_FALLBACK);
    if (!disposed) pumpPreviewReads();
  }

  function completePreviewRequest(req: PreviewRequestOp, meta: PreviewFetchedContent): void {
    req.state = "done";
    clearPreviewGrace(req);
    if (previewInflight.get(req.key) === req) previewInflight.delete(req.key);
    const actualBytes = meta.blob.size;
    previewBytesRead += actualBytes;
    const waiters = [...req.waiters.values()];
    req.waiters.clear();
    for (const waiter of waiters) waiter.op = null;
    const accepted = waiters.filter((waiter) => {
      if (waiter.settled) return false;
      if (waiter.sizeLimitBytes !== null && actualBytes > waiter.sizeLimitBytes) {
        settleReject(waiter, new BoardImagePreviewSizeLimitError(actualBytes, waiter.sizeLimitBytes));
        return false;
      }
      return true;
    });
    const retainable =
      meta.contentVersion.length > 0 &&
      actualBytes <= budgetBytes &&
      maxEntries > 0 &&
      req.generation === generation &&
      !disposed &&
      accepted.length > 0;
    const previewInfo = {
      tier: meta.tier,
      recipe: meta.recipe,
      originalWidth: meta.originalWidth,
      originalHeight: meta.originalHeight,
      originalBytes: meta.originalBytes,
      previewWidth: meta.previewWidth,
      previewHeight: meta.previewHeight,
    };
    const representation: BoardImageRepresentation = { kind: "preview", tier: meta.tier, recipe: meta.recipe };
    let resource: Resource | null = null;
    if (retainable) {
      const entry: Entry = {
        transient: false,
        blob: meta.blob,
        bytes: actualBytes,
        contentVersion: meta.contentVersion,
        references: 0,
        invalidated: false,
        key: req.key,
        boardId: req.boardId,
        attachmentId: req.attachmentId,
        accessScope: req.accessScope,
        generation: req.generation,
        createdAt: now(),
        verifiedAt: now(),
        lastUsedAt: now(),
        touchSeq: ++touchSeq,
        verification: null,
        representation,
        preview: previewInfo,
      };
      const old = entries.get(req.key);
      if (old && old !== entry) {
        if (old.verification) {
          cancelVerification(old.verification, invalidationError("changed", old.attachmentId));
          old.verification = null;
        }
        entries.delete(old.key);
        old.invalidated = true;
        if (old.references > 0) detached.add(old);
        invalidations += 1;
      }
      entries.set(req.key, entry);
      resource = entry;
    } else if (accepted.length > 0) {
      const transient: TransientResource = {
        transient: true,
        blob: meta.blob,
        bytes: actualBytes,
        contentVersion: meta.contentVersion,
        references: 0,
        invalidated: false,
        boardId: req.boardId,
        attachmentId: req.attachmentId,
        accessScope: req.accessScope,
        generation: req.generation,
        representation,
        preview: previewInfo,
      };
      transientResources.add(transient);
      resource = transient;
    }
    if (resource) {
      const res = resource;
      grantWaiters(accepted, res, () => ({ boardId: req.boardId, attachmentId: req.attachmentId }));
      if (res.transient && res.references <= 0) transientResources.delete(res as TransientResource);
    }
    trimInternal();
    if (!disposed) pumpPreviewReads();
  }

  function routeWaitersToPreviewFetch(
    key: string,
    boardId: string,
    attachmentId: string,
    accessScope: string,
    requestGeneration: number,
    tier: ThumbnailTier,
    waiters: Waiter[],
  ): PreviewRequestOp | null {
    // 等待者在同步广播期间已被取消/退订时不得创建无人读取的孤儿请求（同 A1）。
    const liveWaiters = waiters.filter((waiter) => !waiter.settled);
    if (liveWaiters.length === 0) return null;
    waiters = liveWaiters;
    const existing = previewInflight.get(key);
    if (existing && (existing.state === "queued" || existing.state === "reading") && existing.generation === requestGeneration && existing.boardId === boardId && existing.tier === tier) {
      for (const waiter of waiters) {
        if (waiter.settled) continue;
        const join = existing.waiters.size > 0;
        existing.waiters.set(waiter.id, waiter);
        waiter.op = existing;
        if (join) {
          coalescedJoins += 1;
          previewCoalescedJoins += 1;
        }
        if (RANK[waiter.priority] < RANK[existing.priority]) existing.priority = waiter.priority;
      }
      clearPreviewGrace(existing);
      if (existing.state === "queued") schedulePumpPreviewReads();
      return existing;
    }
    if (existing) {
      existing.state = "cancelled";
      clearPreviewGrace(existing);
      previewInflight.delete(key);
    }
    const req: PreviewRequestOp = {
      kind: "preview",
      seq: ++requestSeq,
      key,
      boardId,
      attachmentId,
      accessScope,
      generation: requestGeneration,
      tier,
      controller: new AbortController(),
      waiters: new Map(),
      state: "queued",
      priority: "buffer",
      graceTimer: null,
      hasGraceTimer: false,
    };
    previewInflight.set(key, req);
    misses += 1;
    for (const waiter of waiters) {
      if (waiter.settled) continue;
      const join = req.waiters.size > 0;
      req.waiters.set(waiter.id, waiter);
      waiter.op = req;
      if (join) {
        coalescedJoins += 1;
        previewCoalescedJoins += 1;
      }
      if (RANK[waiter.priority] < RANK[req.priority]) req.priority = waiter.priority;
    }
    schedulePumpPreviewReads();
    return req;
  }



  function schedulePumpVerify(): void {
    if (disposed || verifyPumpScheduled) return;
    verifyPumpScheduled = true;
    void Promise.resolve().then(() => {
      verifyPumpScheduled = false;
      pumpVerifications();
    });
  }

  function pumpVerifications(): void {
    if (disposed) return;
    // 清掉已取消 / 无消费者的排队 op
    for (let i = verifyQueue.length - 1; i >= 0; i -= 1) {
      const op = verifyQueue[i];
      if (op.state !== "queued") {
        verifyQueue.splice(i, 1);
        continue;
      }
      if (op.waiters.size === 0 || op.generation !== generation || op.entry.generation !== generation) {
        verifyQueue.splice(i, 1);
        cancelVerification(op, abortError());
      }
    }
    while (activeVerifications < maxConcurrentVerifications) {
      const index = verifyQueue.findIndex((op) => op.state === "queued" && op.waiters.size > 0 && op.generation === generation && entries.get(op.key) === op.entry);
      if (index < 0) break;
      const op = verifyQueue.splice(index, 1)[0];
      beginVerification(op);
    }
  }

  function isStaleVerify(op: VerifyOp): boolean {
    const entry = op.entry;
    return (
      disposed ||
      op.generation !== generation ||
      op.state === "cancelled" ||
      entry.invalidated ||
      entries.get(entry.key) !== entry ||
      entry.verification !== op
    );
  }

  function beginVerification(op: VerifyOp): void {
    op.state = "running";
    op.hasSlot = true;
    activeVerifyOps.add(op);
    activeVerifications += 1;
    void (async () => {
      const entry = op.entry;
      try {
        const result = await verifyContent(op.attachmentId, entry.contentVersion, { signal: op.controller.signal });
        if (isStaleVerify(op)) {
          staleDiscarded += 1;
          if (op.waiters.size > 0) rejectAll(op, invalidationError("scope", op.attachmentId));
          return;
        }
        validations += 1;
        const returnedVersion = typeof result?.contentVersion === "string" ? result.contentVersion.trim() : "";
        const unchanged = result?.unchanged === true && (returnedVersion === "" || returnedVersion === entry.contentVersion);
        if (unchanged) {
          entry.verifiedAt = now();
          entry.verification = null;
          op.state = "done";
          validationHits += 1;
          const waiters = [...op.waiters.values()];
          op.waiters.clear();
          for (const waiter of waiters) waiter.op = null;
          const eligible = waiters.filter((waiter) => {
            if (waiter.settled) return false;
            if (waiter.sizeLimitBytes !== null && entry.bytes > waiter.sizeLimitBytes) {
              settleReject(
                waiter,
                op.isPreview || entry.representation?.kind === "preview"
                  ? new BoardImagePreviewSizeLimitError(entry.bytes, waiter.sizeLimitBytes)
                  : new BoardImageSizeLimitError(entry.bytes, waiter.sizeLimitBytes),
              );
              return false;
            }
            return true;
          });
          hits += eligible.length;
          if (op.isPreview) previewHits += eligible.length;
          grantWaiters(eligible, entry, () => ({ boardId: entry.boardId, attachmentId: entry.attachmentId }));
          trimInternal();
          return;
        }
        // 内容已变化：旧条目立即失效并通知既有消费者（不阻塞）；本次等待者转去重新读取
        validationChanged += 1;
        entry.verification = null;
        op.state = "done";
        retireEntry(entry, "changed", true);
        // 内容已变化（非终态、不阻塞）：通知订阅方（如 BoardCanvas 的缩略图调度器）同步清掉旧的解码资源。
        if (!disposed && op.generation === generation) emitInvalidated(op.attachmentId, "changed", "attachment");
        const waiters = [...op.waiters.values()];
        op.waiters.clear();
        for (const waiter of waiters) waiter.op = null;
        if (disposed || op.generation !== generation) {
          const error = disposed ? new BoardImagePoolClosedError() : invalidationError("scope");
          for (const waiter of waiters) settleReject(waiter, error);
          return;
        }
        // [Phase 4A2] 预览条目经 verify 发现内容变化：旧预览条目已退役并广播 changed，等待者转去按同一档位重取预览
        // （版本变化淘汰重取）；若该档位新内容不可生成预览，重取会走 202 → 合法回退原图。原图条目保持 A1 重读原图。
        const rerouted = (op.isPreview || entry.representation?.kind === "preview") && previewKeyTierOf(op.key) !== null
          ? routeWaitersToPreviewFetch(op.key, op.boardId, op.attachmentId, entry.accessScope, op.generation, previewKeyTierOf(op.key) as ThumbnailTier, waiters)
          : routeWaitersToFetch(op.key, op.boardId, op.attachmentId, entry.accessScope, op.generation, waiters);
        if (!rerouted) {
          // 广播期间所有等待者被取消（例如同步 changed → 调度器取消旧 job）：同步收尾它们，不留悬挂 Promise。
          for (const waiter of waiters) settleReject(waiter, invalidationError("scope"));
        }
      } catch (error) {
        // R6：同 fetch —— 只有本校验自身触发、且其后没有再次重置的 401/403 才是真实有效的授权拒绝。
        const ownDenial =
          op.scopeReset === true &&
          op.connectionResetAt !== undefined &&
          op.connectionResetAt === connectionResetEpoch &&
          !disposed &&
          isOwnTerminalDenial(error, entry.accessScope);
        if (ownDenial) {
          const classifiedTerminal = classifyTerminalError(error);
          if (classifiedTerminal.terminal && classifiedTerminal.reason) {
            rejectAll(op, error);
            invalidateAttachmentInternal(op.attachmentId, { reason: classifiedTerminal.reason, block: true, error, emit: true });
          }
          staleDiscarded += 1;
          return;
        }
        if (isStaleVerify(op)) {
          staleDiscarded += 1;
          if (op.waiters.size > 0) rejectAll(op, invalidationError("scope", op.attachmentId));
          return;
        }
        validations += 1;
        const classified = classifyTerminalError(error);
        entry.verification = null;
        op.state = "done";
        rejectAll(op, error);
        if (classified.terminal && classified.reason) {
          invalidateAttachmentInternal(op.attachmentId, { reason: classified.reason, block: true, error, emit: true });
        }
      } finally {
        // 运行中旧 scope verify 落定后仍未结算的等待者，回退到 scope 取消错误。
        if (op.scopeError !== undefined && op.waiters.size > 0) rejectAll(op, op.scopeError);
        if (op.hasSlot) {
          op.hasSlot = false;
          activeVerifyOps.delete(op);
          activeVerifications = Math.max(0, activeVerifications - 1);
        }
        if (!disposed) pumpVerifications();
      }
    })();
  }

  function cancelVerification(op: VerifyOp, error: unknown, options: { holdForTerminal?: boolean } = {}): void {
    if (op.state === "cancelled" || op.state === "done") return;
    op.state = "cancelled";
    if (op.entry.verification === op) op.entry.verification = null;
    const index = verifyQueue.indexOf(op);
    if (index >= 0) verifyQueue.splice(index, 1);
    try {
      op.controller.abort();
    } catch {
      /* ignore */
    }
    if (options.holdForTerminal && op.hasSlot) {
      // 运行中的 verify 尚未结算：保留 waiter 到它落定；原始终态由 beginVerification catch 归因，finally 回退 scope。
      // 有界安全网同 fetch：native 终态拒绝微任务优先，下一 macrotask 才回退 scope（底层忽略 abort 时不会永久悬挂）。
      setTimeout(() => {
        if (op.waiters.size > 0) rejectAll(op, invalidationError("scope", op.attachmentId));
      }, 0);
      return;
    }
    if (op.waiters.size > 0) rejectAll(op, error);
  }

  function joinOrCreateVerification(entry: Entry, waiter: Waiter, isPreview = false): void {
    const existing = entry.verification;
    if (existing && existing.state !== "cancelled" && existing.state !== "done") {
      const join = existing.waiters.size > 0;
      existing.waiters.set(waiter.id, waiter);
      waiter.op = existing;
      if (join) {
        coalescedJoins += 1;
        if (existing.isPreview || entry.representation?.kind === "preview") previewCoalescedJoins += 1;
      }
      if (existing.state === "queued") schedulePumpVerify();
      return;
    }
    const op: VerifyOp = {
      kind: "verify",
      key: entry.key,
      boardId: entry.boardId,
      attachmentId: entry.attachmentId,
      generation: entry.generation,
      entry,
      isPreview: isPreview || entry.representation?.kind === "preview",
      controller: new AbortController(),
      waiters: new Map([[waiter.id, waiter]]),
      state: "queued",
      hasSlot: false,
    };
    waiter.op = op;
    entry.verification = op;
    misses += 1;
    verifyQueue.push(op);
    schedulePumpVerify();
  }

  // -------------------------------------------------------------------------
  // 失效 / 阻塞
  // -------------------------------------------------------------------------

  function retireEntry(entry: Entry, reason: BoardImageInvalidationReason, notify: boolean, options: { invalidate?: boolean } = {}): void {
    if (entries.get(entry.key) === entry) entries.delete(entry.key);
    if (entry.references > 0) detached.add(entry);
    if (options.invalidate !== false && !entry.invalidated) {
      entry.invalidated = true;
      invalidations += 1;
    }
    if (notify) notifyLeases(entry.attachmentId, reason);
  }

  function invalidateAttachmentInternal(
    attachmentId: string,
    inv: { reason: BoardImageInvalidationReason; block: boolean; error: unknown; emit: boolean },
  ): void {
    let changed = false;
    if (inv.block) {
      blocked.set(attachmentId, { reason: inv.reason, error: inv.error });
      changed = true;
    } else {
      if (blocked.delete(attachmentId)) changed = true;
    }
    // [Phase 4A2] 同时清除本附件全部预览键的 pending 冷却（不影响其它附件）。
    if (clearPreviewPendingForAttachment(attachmentId)) changed = true;
    // 取消该附件的校验（按 op 去重，含排队中的；原图与预览条目一视同仁）
    const ops = new Set<VerifyOp>();
    for (const entry of entries.values()) {
      if (entry.attachmentId === attachmentId && entry.verification) ops.add(entry.verification);
    }
    for (const entry of detached) {
      if (entry.attachmentId === attachmentId && entry.verification) ops.add(entry.verification);
    }
    for (const op of verifyQueue) if (op.attachmentId === attachmentId) ops.add(op);
    for (const op of [...ops]) {
      cancelVerification(op, inv.error);
      changed = true;
    }
    // 移除缓存条目（活跃租约保留到各自释放，但先标记失效并通知）
    for (const entry of [...entries.values()]) {
      if (entry.attachmentId !== attachmentId) continue;
      retireEntry(entry, inv.reason, false);
      changed = true;
    }
    // 取消在途读取（原图 + 本附件全部预览档位）
    for (const req of [...inflight.values()]) {
      if (req.attachmentId !== attachmentId) continue;
      cancelRequest(req, inv.error);
      changed = true;
    }
    for (const req of [...previewInflight.values()]) {
      if (req.attachmentId !== attachmentId) continue;
      cancelPreviewRequest(req, inv.error);
      changed = true;
    }
    // 通知所有活跃租约（含已脱离缓存但仍显示的旧资源 / 瞬时共享；原图与预览一视同仁）
    notifyLeases(attachmentId, inv.reason);
    // 显式失效 / 终态 / window 事件无论池内是否还有条目、墓碑、在途、租约都向外发一次。
    if (inv.emit) emitInvalidated(attachmentId, inv.reason, "attachment");
    trimInternal();
    if (!disposed) {
      pumpReads();
      pumpPreviewReads();
    }
  }

  function invalidateAllInternal(
    reason: BoardImageInvalidationReason,
    error: unknown,
    emit: boolean,
    options: { preserveBlocked?: boolean; connectionReset?: boolean } = {},
  ): void {
    generation += 1;
    // 范围切换 / 连接重置引发的取消：迟到字节一律丢弃；终态拒绝只有在「真实连接重置纪元匹配 +
    // 错误由该请求自身重置标注」时才会被 beginRequest / beginVerification 接受。
    const scopeReset = reason === "scope";
    const connectionReset = scopeReset && options.connectionReset === true;
    if (connectionReset) connectionResetEpoch += 1;
    // [修复轮 R1×R4] 后端连接重建（401/403 的 resetBackend 或纯重连）不是用户显式 retry：
    // 保留当前认证域已确认的终态墓碑，避免另一个附件的拒绝触发 reset 把先前 A 的 auth/missing/approval 抹掉。
    // 真正的 accessScope 变更（ensureScope）、显式 invalidateAll、board/dispose 仍清空全部墓碑。
    if (!options.preserveBlocked) blocked.clear();
    // [Phase 4A2] 整板/范围/连接重置：预览 pending 冷却全部清除（pending 从不是终态墓碑）。
    clearPreviewPending();
    const ops = new Set<VerifyOp>();
    for (const entry of entries.values()) if (entry.verification) ops.add(entry.verification);
    for (const entry of detached) if (entry.verification) ops.add(entry.verification);
    for (const op of verifyQueue) ops.add(op);
    for (const op of [...ops]) {
      if (scopeReset) {
        op.scopeReset = true;
        if (connectionReset) op.connectionResetAt = connectionResetEpoch;
        if (op.hasSlot && op.state === "running") op.scopeError = error;
      }
      cancelVerification(op, error, { holdForTerminal: scopeReset && op.state === "running" && op.hasSlot });
      op.entry.verification = null;
    }
    verifyQueue.length = 0;
    for (const entry of [...entries.values()]) {
      entries.delete(entry.key);
      if (entry.references > 0) detached.add(entry);
      if (!entry.invalidated) {
        entry.invalidated = true;
        invalidations += 1;
      }
    }
    for (const req of [...inflight.values()]) {
      if (scopeReset) {
        req.scopeReset = true;
        if (connectionReset) req.connectionResetAt = connectionResetEpoch;
        // 只有正在执行且有真实底层 Promise 的请求才 hold；QUEUED（未开始）直接 scope 拒绝。
        if (req.state === "reading") req.scopeError = error;
      }
      cancelRequest(req, error, { holdForTerminal: scopeReset && req.state === "reading" });
    }
    // [Phase 4A2] 预览在途读取与 R1–R7 完全同规则：scope/连接重置标注后 hold，迟到终态由 beginPreviewRequest 归因。
    for (const req of [...previewInflight.values()]) {
      if (scopeReset) {
        req.scopeReset = true;
        if (connectionReset) req.connectionResetAt = connectionResetEpoch;
        if (req.state === "reading") req.scopeError = error;
      }
      cancelPreviewRequest(req, error, { holdForTerminal: scopeReset && req.state === "reading" });
    }
    transientResources.clear();
    for (const lease of [...liveLeases]) {
      if (!lease.released) lease.markInvalidated(reason);
    }
    overBudgetState = false;
    if (emit) {
      // 整板 / 范围失效：只发一个整资源事件，不逐已知附件广播；空池同样发。
      const target: "board" | "scope" = reason === "board" ? "board" : "scope";
      emitInvalidated("", reason, target);
    }
  }

  function emitRecovered(attachmentId: string): void {
    for (const listener of [...recoveredListeners]) {
      try {
        listener({ attachmentId });
      } catch {
        /* 订阅方异常不影响其它监听者 / 清理 */
      }
    }
  }

  function emitInvalidated(attachmentId: string, reason: BoardImageInvalidationReason, target: "attachment" | "board" | "scope"): void {
    const event: BoardImagePoolInvalidatedEvent = { attachmentId, reason, target };
    for (const listener of [...poolListeners]) {
      try {
        listener(event);
      } catch {
        /* 订阅方异常不影响其它监听者 / 清理 */
      }
    }
  }

  // -------------------------------------------------------------------------
  // scope / board / 串行锁
  // -------------------------------------------------------------------------

  function ensureScope(scope: string): void {
    if (activeScope === scope) return;
    if (activeScope !== null) {
      invalidateAllInternal("scope", invalidationError("scope"), true);
      activeScope = null;
    }
    activeScope = scope;
  }

  function resolveBoardId(requested: unknown): string {
    const wanted = typeof requested === "string" ? requested.trim() : "";
    if (configuredBoardId) {
      if (wanted && wanted !== configuredBoardId) {
        throw new BoardImagePoolError("不能跨板面复用图片资源（当前板 " + configuredBoardId + "）", "board_mismatch");
      }
      return configuredBoardId;
    }
    if (!wanted) throw new BoardImagePoolError("图片资源缺少所属板面身份", "invalid_identity");
    return wanted;
  }

  function withKeyLock<T>(key: string, fn: () => T): Promise<T> {
    const prev = keyChains.get(key) ?? Promise.resolve();
    let unlock!: () => void;
    const gate = new Promise<void>((resolve) => {
      unlock = resolve;
    });
    const tail = prev.then(() => gate);
    keyChains.set(key, tail);
    return prev.then(() => {
      try {
        return fn();
      } finally {
        unlock();
        if (keyChains.get(key) === tail) keyChains.delete(key);
      }
    });
  }

  // -------------------------------------------------------------------------
  // acquire（锁内同步决策）
  // -------------------------------------------------------------------------

  function acquireLocked(
    key: string,
    boardId: string,
    scope: string,
    attachmentId: string,
    requested: BoardImageIdentity,
    options: AcquireBoardImageOptions,
  ): BoardImageLease | Promise<BoardImageLease> {
    assertActive();
    if (activeScope !== scope) throw invalidationError("scope");
    if (options.signal?.aborted) throw abortError();
    const blockedRecord = blocked.get(attachmentId);
    if (blockedRecord) throw blockedRecord.error;
    const myGeneration = generation;
    let entry = entries.get(key);
    if (entry && (entry.invalidated || entry.generation !== myGeneration)) {
      entries.delete(entry.key);
      if (entry.references > 0) detached.add(entry);
      entry = undefined;
    }
    if (entry && options.forceRefresh === true) {
      // 显式重试：旧条目脱离缓存（旧租约仍有效直到释放，不打断其它卡片），重新读取新内容。
      // 不得一并把其它卡片合法 detail 的 live lease 标 invalidated：只退役缓存条目，统计继续按有效 lease 计。
      if (entry.verification) cancelVerification(entry.verification, invalidationError("changed", attachmentId));
      retireEntry(entry, "changed", false, { invalidate: false });
      entry = undefined;
    }
    if (entry) {
      const limit = typeof options.sizeLimitBytes === "number" && Number.isFinite(options.sizeLimitBytes) && options.sizeLimitBytes >= 0 ? options.sizeLimitBytes : null;
      if (limit !== null && entry.bytes > limit) throw new BoardImageSizeLimitError(entry.bytes, limit);
      const forceRevalidate = options.revalidate === true || options.purpose === "detail";
      if (!forceRevalidate && now() - entry.verifiedAt <= reuseFreshMs) {
        hits += 1;
        if (entry.representation?.kind === "preview") previewHits += 1;
        return createLease(entry, { ...requested, boardId, attachmentId });
      }
      const waiter = createWaiter(options);
      bindAbort(waiter);
      joinOrCreateVerification(entry, waiter);
      return waiter.promise;
    }
    const waiter = createWaiter(options);
    bindAbort(waiter);
    if (options.signal?.aborted) {
      settleReject(waiter, abortError());
      return waiter.promise;
    }
    const tracked = routeWaitersToFetch(key, boardId, attachmentId, scope, myGeneration, [waiter]);
    if (!tracked && !waiter.settled) settleReject(waiter, new BoardImagePoolError("图片请求已取消", "cancelled"));
    return waiter.promise;
  }

  // -------------------------------------------------------------------------
  // acquire（预览通道，锁内同步决策）：预览键与原图键严格分离、各自串行锁。
  // 返回 PREVIEW_FALLBACK 表示本次应合法回退 A1 原图路径一次。
  // -------------------------------------------------------------------------

  function acquirePreviewLocked(
    previewKey: string,
    boardId: string,
    scope: string,
    attachmentId: string,
    requested: BoardImageIdentity,
    options: AcquireBoardImageOptions,
    tier: ThumbnailTier,
  ): BoardImageLease | typeof PREVIEW_FALLBACK | Promise<BoardImageLease | typeof PREVIEW_FALLBACK> {
    assertActive();
    if (activeScope !== scope) throw invalidationError("scope");
    if (options.signal?.aborted) throw abortError();
    const blockedRecord = blocked.get(attachmentId);
    // 附件已被终态阻塞（auth/missing/approval）：预览请求同样不得触网，按 A1 语义直接抛出墓碑错误。
    if (blockedRecord) throw blockedRecord.error;
    // pending 冷却期间直接回退原图；不写墓碑、不阻塞后续显式重试或冷却到期后的新预览请求。
    if (isPreviewPending(previewKey)) return PREVIEW_FALLBACK;
    const myGeneration = generation;
    let entry = entries.get(previewKey);
    if (entry && (entry.invalidated || entry.generation !== myGeneration)) {
      entries.delete(entry.key);
      if (entry.references > 0) detached.add(entry);
      entry = undefined;
    }
    if (entry && options.forceRefresh === true) {
      if (entry.verification) {
        cancelVerification(entry.verification, invalidationError("changed", attachmentId));
        entry.verification = null;
      }
      retireEntry(entry, "changed", false, { invalidate: false });
      entry = undefined;
    }
    if (entry) {
      const limit = typeof options.sizeLimitBytes === "number" && Number.isFinite(options.sizeLimitBytes) && options.sizeLimitBytes >= 0 ? options.sizeLimitBytes : null;
      if (limit !== null && entry.bytes > limit) throw new BoardImagePreviewSizeLimitError(entry.bytes, limit);
      // 显式 revalidate 或超过新鲜窗口：走 A1 同一 verifyContent（/content?verify=1）；成功则更新 verifiedAt 复用。
      if (options.revalidate !== true && now() - entry.verifiedAt <= reuseFreshMs) {
        hits += 1;
        previewHits += 1;
        return createLease(entry, { ...requested, boardId, attachmentId });
      }
      const waiter = createWaiter(options);
      bindAbort(waiter);
      joinOrCreateVerification(entry, waiter, true);
      return waiter.promise;
    }
    const waiter = createWaiter(options);
    bindAbort(waiter);
    if (options.signal?.aborted) {
      settleReject(waiter, abortError());
      return waiter.promise;
    }
    const tracked = routeWaitersToPreviewFetch(previewKey, boardId, attachmentId, scope, myGeneration, tier, [waiter]);
    if (!tracked && !waiter.settled) settleReject(waiter, new BoardImagePoolError("图片预览请求已取消", "cancelled"));
    return waiter.promise;
  }
  async function acquire(options: AcquireBoardImageOptions): Promise<BoardImageLease> {
    assertActive();
    if (!options || typeof options !== "object") throw new BoardImagePoolError("图片请求参数无效", "invalid_options");
    const identity = options.identity;
    if (!identity || typeof identity !== "object") throw new BoardImagePoolError("图片资源缺少身份", "invalid_identity");
    const attachmentId = typeof identity.attachmentId === "string" ? identity.attachmentId.trim() : "";
    if (!attachmentId) throw new BoardImagePoolError("图片资源缺少附件 id", "invalid_identity");
    if (options.signal?.aborted) throw abortError();
    // 终态 blocked 检查在 ensureScope / acquireLocked 锁内进行：真正的新 accessScope 必须先触发范围失效清墓碑，
    // 不能让旧 scope 的 earlyBlocked 在 ensureScope 之前提前拒绝、导致新范围无法重置旧授权拒绝。
    const boardId = resolveBoardId(identity.boardId);
    const requestedScope = typeof identity.accessScope === "string" ? identity.accessScope.trim() : "";
    let effectiveScope: string;
    if (requestedScope) {
      effectiveScope = requestedScope;
    } else {
      const resolved: unknown = await resolveAccessScope();
      if (disposed) throw new BoardImagePoolClosedError();
      if (options.signal?.aborted) throw abortError();
      effectiveScope = typeof resolved === "string" && resolved.trim() ? resolved.trim() : "default";
    }
    assertActive();
    ensureScope(effectiveScope);
    const key = encodeKey(boardId, effectiveScope, attachmentId);
    // [Phase 4A2] purpose=detail 永远原图（A1 路径 + revalidate），不命中预览缓存。
    const previewTarget = resolvePreviewTarget(options);
    if (previewTarget) {
      const tier = previewTarget.tier;
      const previewKey = encodePreviewKey(boardId, effectiveScope, attachmentId, tier);
      // 预览键使用独立锁命名空间（避免与同附件原图 acquire 互相串行/重入）；回退原图时再走 A1 原图锁。
      let attempt: BoardImageLease | typeof PREVIEW_FALLBACK | Promise<BoardImageLease | typeof PREVIEW_FALLBACK>;
      try {
        attempt = await withKeyLock("preview\u001f" + previewKey, () =>
          acquirePreviewLocked(previewKey, boardId, effectiveScope, attachmentId, identity, options, tier),
        );
      } catch (error) {
        if (error !== PREVIEW_FALLBACK) throw error;
        attempt = PREVIEW_FALLBACK;
      }
      if (attempt !== PREVIEW_FALLBACK) return attempt as BoardImageLease;
      // 预览 202 pending/deferred/unavailable、冷却期、非终态失败 / 200 元数据无效：本次调用合法回退原图一次。
      previewFallbacks += 1;
      if (options.signal?.aborted) throw abortError();
      // 回退原图前再次核对连接代次：预览异步期间若连接已重置，不得拿旧 range 继续请求原图。
      if (disposed) throw new BoardImagePoolClosedError();
      assertActive();
      if (activeScope !== effectiveScope) { activeScope = effectiveScope; ensureScope(effectiveScope); }
      return await withKeyLock(key, () => acquireLocked(key, boardId, effectiveScope, attachmentId, identity, options));
    }
    return await withKeyLock(key, () => acquireLocked(key, boardId, effectiveScope, attachmentId, identity, options));
  }

  // -------------------------------------------------------------------------
  // window 失效事件
  // -------------------------------------------------------------------------

  const onWindowInvalidated = (event: Event): void => {
    if (disposed) return;
    const detail = (event as CustomEvent).detail as { attachmentId?: unknown; reason?: unknown } | null | undefined;
    const attachmentId = detail && typeof detail.attachmentId === "string" ? detail.attachmentId.trim() : "";
    if (!attachmentId) return;
    const reason = String(detail?.reason ?? "");
    if (reason === "deleted") {
      invalidateAttachmentInternal(attachmentId, { reason: "deleted", block: true, error: invalidationError("deleted", attachmentId), emit: true });
    } else if (reason === "relocated") {
      // relocated/refreshed 等统一经 invalidateAttachmentInternal(..., block:false)：
      // 由内部清 blocked、失效条目/在途/租约并始终发附件级事件；禁止在内部统计变化前提前清墓碑。
      invalidateAttachmentInternal(attachmentId, { reason: "relocated", block: false, error: invalidationError("relocated", attachmentId), emit: true });
    } else {
      invalidateAttachmentInternal(attachmentId, { reason: "changed", block: false, error: invalidationError("changed", attachmentId), emit: true });
    }
  };
  const onBackendConnectionReset = (): void => {
    if (disposed) return;
    // 后端 resetBackend() 同步派发：同一轮内清旧 scope 的缓存/在途/租约；资源立即失效、等下一次原图重建。
    // 已确认的终态墓碑保留（直到显式 retryAttachment(id) 或真正的 scope 变更），不自动绕过安全拒绝。
    // R6：明确标记为「真实连接重置」，供 beginRequest / beginVerification 区分自身触发的权限拒绝。
    invalidateAllInternal("scope", invalidationError("scope"), true, { preserveBlocked: true, connectionReset: true });
    activeScope = null;
  };
  const listenWindow = opts.listenWindowEvents !== false;
  if (listenWindow && typeof window !== "undefined" && typeof window.addEventListener === "function") {
    try {
      window.addEventListener("qio:attachment-resource-invalidated", onWindowInvalidated as EventListener);
      window.addEventListener("qio:backend-connection-reset", onBackendConnectionReset as EventListener);
    } catch {
      /* 非浏览器环境 */
    }
  }

  // -------------------------------------------------------------------------
  // 对外对象
  // -------------------------------------------------------------------------

  const pool: BoardImageResourcePool = {
    get boardId(): string {
      return configuredBoardId;
    },

    acquire,

    invalidateAttachment(attachmentId, invOptions = {}): void {
      if (disposed) return;
      const id = typeof attachmentId === "string" ? attachmentId.trim() : "";
      if (!id) return;
      const reason = invOptions.reason ?? "changed";
      const block = invOptions.block === true;
      const error = invOptions.error ?? invalidationError(reason, id);
      invalidateAttachmentInternal(id, { reason, block, error, emit: true });
    },

    invalidateBoard(boardId): void {
      if (disposed) return;
      const target = typeof boardId === "string" ? boardId.trim() : "";
      if (target && configuredBoardId && target !== configuredBoardId) return;
      invalidateAllInternal("board", invalidationError("board"), true);
      activeScope = null;
    },

    invalidateAll(reason = "board", error): void {
      if (disposed) return;
      invalidateAllInternal(reason, error ?? invalidationError(reason), true);
      activeScope = null;
    },

    retryAttachment(attachmentId): void {
      if (disposed) return;
      const id = typeof attachmentId === "string" ? attachmentId.trim() : "";
      if (!id) return;
      // 仅清存在的 blocked 墓碑与 pending 冷却；不改 generation、不失效条目/租约、不取消在途正确新请求。
      // [Phase 4A2] 重试同时清该附件全部预览键的 pending 冷却，下一次 cover/lite 请求才会再次尝试预览。
      clearPreviewPendingForAttachment(id);
      if (blocked.delete(id)) emitRecovered(id);
    },

    trim(): void {
      if (disposed) return;
      trimInternal();
    },

    stats(): BoardImagePoolStats {
      const usage = currentUsage();
      let queued = 0;
      for (const req of inflight.values()) if (req.state === "queued") queued += 1;
      let queuedVerifies = 0;
      for (const op of verifyQueue) if (op.state === "queued" && op.waiters.size > 0) queuedVerifies += 1;
      // 已被范围取消的校验不再计入对外暴露的“正在排队/执行”数（真实在途槽位仍在 finally 归还）。
    let cancelledSlots = 0;
    for (const op of activeVerifyOps) if (op.state === "cancelled") cancelledSlots += 1;
    const verifying = Math.max(0, activeVerifications - cancelledSlots) + queuedVerifies;
      const over = usage.bytes > budgetBytes || usage.activeBytes > budgetBytes || entries.size > maxEntries;
      return {
        entries: entries.size,
        bytes: usage.bytes,
        activeEntries: usage.activeEntries,
        activeBytes: usage.activeBytes,
        references: usage.references,
        inflight: inflight.size,
        queued,
        verifying,
        blocked: blocked.size,
        overBudget: over || overBudgetState,
        overBudgetEvents,
        overBudgetPeakActiveBytes,
        disposed,
        hits,
        misses,
        coalescedJoins,
        fullContentReads,
        contentBytesRead,
        fullFailures,
        validations,
        validationHits,
        validationChanged,
        evictions,
        invalidations,
        handoffCancelled,
        released,
        staleDiscarded,
        cancelledRequests,
        previewReads,
        previewBytesRead,
        previewHits,
        previewCoalescedJoins,
        previewFallbacks,
        previewPending: previewPendingCount(),
      };
    },

    subscribeInvalidated(cb): () => void {
      if (typeof cb !== "function" || disposed) return () => undefined;
      poolListeners.add(cb);
      return () => {
        poolListeners.delete(cb);
      };
    },

    subscribeRecovered(cb): () => void {
      if (typeof cb !== "function" || disposed) return () => undefined;
      recoveredListeners.add(cb);
      return () => {
        recoveredListeners.delete(cb);
      };
    },

    dispose(): void {
      if (disposed) return;
      const error = new BoardImagePoolClosedError();
      disposed = true;
      generation += 1;
      const ops = new Set<VerifyOp>();
      for (const entry of entries.values()) if (entry.verification) ops.add(entry.verification);
      for (const entry of detached) if (entry.verification) ops.add(entry.verification);
      for (const op of verifyQueue) ops.add(op);
      for (const op of [...ops]) cancelVerification(op, error);
      verifyQueue.length = 0;
      for (const req of [...inflight.values()]) cancelRequest(req, error);
      for (const req of inflight.values()) {
        clearGrace(req);
        req.state = "cancelled";
      }
      inflight.clear();
      // [Phase 4A2] 预览在途与 pending 冷却一并释放；已挂起的等待者由 cancelPreviewRequest 收尾。
      for (const req of [...previewInflight.values()]) cancelPreviewRequest(req, error);
      for (const req of previewInflight.values()) {
        clearPreviewGrace(req);
        req.state = "cancelled";
      }
      previewInflight.clear();
      clearPreviewPending();
      for (const entry of entries.values()) {
        entry.invalidated = true;
        if (entry.verification) entry.verification = null;
      }
      entries.clear();
      for (const entry of detached) {
        entry.invalidated = true;
        entry.verification = null;
      }
      for (const res of transientResources) res.invalidated = true;
      transientResources.clear();
      for (const lease of [...liveLeases]) {
        if (!lease.released) lease.markInvalidated("dispose");
      }
      blocked.clear();
      overBudgetState = false;
      poolListeners.clear();
      recoveredListeners.clear();
      keyChains.clear();
      activeScope = null;
      if (listenWindow && typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        try {
          window.removeEventListener("qio:attachment-resource-invalidated", onWindowInvalidated as EventListener);
          window.removeEventListener("qio:backend-connection-reset", onBackendConnectionReset as EventListener);
        } catch {
          /* ignore */
        }
      }
    },
  };

  return pool;
}
