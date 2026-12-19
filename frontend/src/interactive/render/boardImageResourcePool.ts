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
 */

export const BOARD_IMAGE_SOURCE_BUDGET = 64 * 1024 * 1024;
export const BOARD_IMAGE_SOURCE_MAX_ENTRIES = 128;
export const BOARD_IMAGE_MAX_CONCURRENT_READS = 2;
export const BOARD_IMAGE_HANDOFF_GRACE_MS = 150;
export const BOARD_IMAGE_REUSE_FRESH_MS = 300;
export const BOARD_IMAGE_MAX_CONCURRENT_VERIFICATIONS = 2;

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
}

export interface BoardImageLease {
  readonly identity: BoardImageIdentity;
  readonly blob: Blob;
  readonly bytes: number;
  readonly contentVersion: string;
  readonly invalidated: boolean;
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

interface Waiter {
  readonly id: symbol;
  readonly priority: BoardImagePriority;
  readonly sizeLimitBytes: number | null;
  readonly signal: AbortSignal | null;
  readonly promise: Promise<BoardImageLease>;
  readonly resolve: (lease: BoardImageLease) => void;
  readonly reject: (error: unknown) => void;
  settled: boolean;
  op: RequestOp | VerifyOp | null;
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

type VerifyState = "queued" | "running" | "done" | "cancelled";

interface VerifyOp {
  readonly kind: "verify";
  readonly key: string;
  readonly boardId: string;
  readonly attachmentId: string;
  readonly generation: number;
  readonly entry: Entry;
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

  const entries = new Map<string, Entry>();
  const detached = new Set<Entry>();
  const transientResources = new Set<TransientResource>();
  const inflight = new Map<string, RequestOp>();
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
  let activeVerifications = 0;
  let requestSeq = 0;
  let touchSeq = 0;
  let pumpScheduled = false;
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
  let overBudgetEvents = 0;
  let overBudgetPeakActiveBytes = 0;
  let overBudgetState = false;

  function assertActive(): void {
    if (disposed) throw new BoardImagePoolClosedError();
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

  function rejectAll(op: RequestOp | VerifyOp, error: unknown): void {
    const list = [...op.waiters.values()];
    op.waiters.clear();
    for (const waiter of list) settleReject(waiter, error);
  }

  function grantWaiters(waiters: Waiter[], resource: Resource, requestedIdentity: (w: Waiter) => BoardImageIdentity): void {
    for (const waiter of waiters) {
      if (waiter.settled) continue;
      if (waiter.sizeLimitBytes !== null && resource.bytes > waiter.sizeLimitBytes) {
        settleReject(waiter, new BoardImageSizeLimitError(resource.bytes, waiter.sizeLimitBytes));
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

  function onWaiterLeft(op: RequestOp | VerifyOp): void {
    if (op.kind === "verify") {
      if (op.waiters.size === 0) cancelVerification(op, abortError());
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
      };
      const old = entries.get(req.key);
      if (old && old !== entry) {
        if (old.verification) cancelVerification(old.verification, invalidationError("changed", old.attachmentId));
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
              settleReject(waiter, new BoardImageSizeLimitError(entry.bytes, waiter.sizeLimitBytes));
              return false;
            }
            return true;
          });
          hits += eligible.length;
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
        const rerouted = routeWaitersToFetch(op.key, op.boardId, op.attachmentId, entry.accessScope, op.generation, waiters);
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

  function joinOrCreateVerification(entry: Entry, waiter: Waiter): void {
    const existing = entry.verification;
    if (existing && existing.state !== "cancelled" && existing.state !== "done") {
      const join = existing.waiters.size > 0;
      existing.waiters.set(waiter.id, waiter);
      waiter.op = existing;
      if (join) coalescedJoins += 1;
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
    // 取消该附件的校验（按 op 去重，含排队中的）
    const ops = new Set<VerifyOp>();
    for (const entry of entries.values()) {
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
    // 取消在途读取
    for (const req of [...inflight.values()]) {
      if (req.attachmentId !== attachmentId) continue;
      cancelRequest(req, inv.error);
      changed = true;
    }
    // 通知所有活跃租约（含已脱离缓存但仍显示的旧资源 / 瞬时共享）
    notifyLeases(attachmentId, inv.reason);
    // 显式失效 / 终态 / window 事件无论池内是否还有条目、墓碑、在途、租约都向外发一次。
    if (inv.emit) emitInvalidated(attachmentId, inv.reason, "attachment");
    trimInternal();
    if (!disposed) pumpReads();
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
      // 仅清存在的 blocked 墓碑；不改 generation、不失效条目/租约、不取消在途正确新请求。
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
