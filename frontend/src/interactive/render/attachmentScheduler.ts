/**
 * [Phase 3B Agent C] 附件缩略图调度器 createThumbnailProvider。
 * 只通过现有 attachmentPreviewPlan（kind==='file' + meta.file 位图 + 真实 attachmentId）识别图片；
 * 按显示宽度 × DPR / 原图提示选档，按 key 合并 inflight，visible 优先、有界并发；
 * 持有 ThumbnailCache 的引用计数租约，在卡取消 / 版本变化 / 换板 / 释放时中止并清理。
 *
 * 诚实口径：不声称首次原始传输或首次解码已减少——缓存复用只节省后续同 key 的传输、解码与分配。
 * 默认 fetch 懒动态 import services/attachments.fetchAttachmentBytes(id,{signal})。
 */
/*
 * [Phase 4A1 Agent C] 共享原图资源池接入：
 * - 可选 acquireSource：缩略图调度器不再直接取字节，而是从 BoardImageResourcePool 借一份
 *   BoardImageLease（完整原图 Blob 的短租约）；解码完成后立刻 lease.release()，绝不把租约/原图
 *   Blob 放进 ThumbnailCache（缓存仍然只拥有解码后的缩略位图）。
 * - acquireSource 拒绝 AbortError 视为取消（不记失败）；其它终态/瞬时错误按既有失败路径处理。
 * - invalidateAttachment / clearBlockedAttachment：按附件（跨版本）失效租约/任务/缓存，并可选
 *   标记 blocked（getForCard 直接返回 null，不再发起新任务）；refresh 清 blocked 与失败态。
 */
import type { BoardCard } from "../types";
import { attachmentPreviewPlan, type AttachmentPreviewPlan } from "../attachmentPreview";
import { readImageDisplay } from "../renderers/imageDisplay";
import { attachmentVersionOf } from "./displayReceipt";
import type { BoardImageLease } from "./boardImageResourcePool";
import {
  DEFAULT_MAX_CONCURRENT_DECODES,
  ThumbnailCache,
  thumbnailCacheKey,
  thumbnailTierFor,
} from "./thumbnailCache";
import type { ThumbnailCacheKey, ThumbnailLease, ThumbnailResource, ThumbnailStats, ThumbnailTier } from "./thumbnailCache";
import { computeImageResolution } from "./imageResolution";

export type ThumbnailPriority = "visible" | "buffer";

/** [Phase 4A1] 交给 acquireSource 的缩略图取源请求：只含展示身份，不含权限令牌/卡 id/缩放。 */
export interface ThumbnailSourceRequest {
  boardId: string;
  attachmentId: string;
  /** 仅用于显示身份（与 ThumbnailCache key 的 attachmentVersion 同口径），不是可信内容版本。 */
  attachmentVersion: string;
  priority: ThumbnailPriority;
  signal: AbortSignal;
  /** R2：该缩略图任务实际字节上限（job.sizeLimit）；acquireSource 必须透传给 pool.acquire。 */
  sizeLimitBytes: number;
  /** provider.refresh() 触发的重试：允许 BoardCanvas 先 pool.retryAttachment(attachmentId) 再 acquire。 */
  refresh?: boolean;
  /** [Phase 4A2] 本次 lite 取源的建议预览档位（仅当调用方提供新高度/原图尺寸输入时出现）；
   *  BoardCanvas 将其作为 preferredTier 透传给 pool.acquire；旧调用不带此字段，保持 A1 请求形状。 */
  tier?: ThumbnailTier;
}

export type AcquireThumbnailSourceFn = (request: ThumbnailSourceRequest) => Promise<BoardImageLease>;

export interface ThumbnailProviderRequest {
  boardId: string;
  card: BoardCard;
  displayWidthCss: number;
  /** [Phase 4A2] 可选：卡片显示盒高度（CSS 像素）；提供时按 computeImageResolution 选档。 */
  displayHeightCss?: number;
  dpr: number;
  visible: boolean;
  priority?: ThumbnailPriority;
  /** [Phase 4A2] 可选：已知原图真实尺寸；提供时按 computeImageResolution 选档。 */
  originalWidth?: number;
  originalHeight?: number;
}

export interface LiteImageProvider {
  getForCard(input: { boardId: string; card: BoardCard; displayWidthCss: number; displayHeightCss?: number; dpr: number; visible: boolean; originalWidth?: number; originalHeight?: number; priority?: ThumbnailPriority }): CanvasImageSource | null;
  subscribe(listener: () => void): () => void;
}

export interface ThumbnailProviderStats extends ThumbnailStats {
  requests: number;
  deduped: number;
  decodeFailures: number;
  discarded: number;
  /** 取字节 / 超限 / 解码失败累计次数（不自动重试；refresh / invalidate 后可重试）。 */
  failures: number;
  /** [Phase 4A1] acquireSource 以 AbortError 取消的次数（视为取消，不算失败）。 */
  cancelled: number;
  /** [Phase 4A1] invalidateAttachment(attachmentId) 实际失效调用次数。 */
  invalidations: number;
  /** [Phase 4A1] 当前被标记 blocked 的附件数量。 */
  blocked: number;
}

export interface ThumbnailProvider extends LiteImageProvider {
  setBoard(boardId: string): void;
  cancelCard(cardId: string): void;
  invalidateCard(cardId: string): void;
  /** [Phase 4A1] 释放当前板该附件全部版本的租约/取消任务/清缓存；blocked=true 时后续 getForCard 返回 null 不发新任务。 */
  invalidateAttachment(attachmentId: string, options?: { blocked?: boolean }): void;
  /** [Phase 4A1] 解除 blocked 标记（不自动创建任务；由组件重新调用 getForCard 或 refresh 重试）。 */
  clearBlockedAttachment(attachmentId: string): void;
  /** [修复轮 R1/R4] 完整重置当前范围（同 boardId 也不变）：取消任务、释放卡片租约、清解码缓存与失败/阻塞状态；generation++。 */
  resetBoardResources(reason?: "board" | "scope"): void;
  getStats(): ThumbnailProviderStats;
  refresh(): void;
  dispose(): void;
}

export type FetchBytesFn = (attachmentId: string, signal: AbortSignal) => Promise<Blob | ArrayBuffer | ArrayBufferView> | Blob | ArrayBuffer | ArrayBufferView;
export type DecodeBitmapFn = (blob: Blob, width: number, height: number) => Promise<ThumbnailResource>;

export interface CreateThumbnailProviderOptions {
  /** 当前板 id；未给时首个请求的 boardId 被采用，之后输入换板会触发切板；显式给出时忽略其它板请求。 */
  boardId?: string;
  /** 共享缓存；不给则 provider 自建并在 dispose 释放（外部注入的 cache 不会被 dispose）。 */
  cache?: ThumbnailCache;
  /** 有界并发（fetch→decode 任务槽），默认 2。 */
  maxConcurrent?: number;
  /** 取原始字节；默认懒 import services/attachments.fetchAttachmentBytes。 */
  fetchBytes?: FetchBytesFn;
  /** [Phase 4A1] 提供时优先于 fetchBytes：从 BoardImageResourcePool 借完整原图 Blob 短租约；解码后立即归还。 */
  acquireSource?: AcquireThumbnailSourceFn;
  /** 解码并缩到档位；默认 createImageBitmap/OffscreenCanvas 兜底 HTMLImageElement+objectURL。 */
  decodeBitmap?: DecodeBitmapFn;
  /** 真实字节上限覆盖（默认 attachmentPreviewPlan.imageSizeLimitBytes）。 */
  maxBytes?: number;
}

/** 在不超过 maxWidth/maxHeight 的盒子内等比缩小；绝不放大。非法自然尺寸返回 null。 */
export function fitThumbnailSize(naturalWidth: number, naturalHeight: number, maxWidth: number, maxHeight: number): { width: number; height: number } | null {
  if (!(Number.isFinite(naturalWidth) && Number.isFinite(naturalHeight) && naturalWidth > 0 && naturalHeight > 0)) return null;
  const maxW = Number.isFinite(maxWidth) && maxWidth > 0 ? Math.floor(maxWidth) : 64;
  const maxH = Number.isFinite(maxHeight) && maxHeight > 0 ? Math.floor(maxHeight) : maxW;
  const scale = Math.min(1, maxW / naturalWidth, maxH / naturalHeight);
  return { width: Math.max(1, Math.round(naturalWidth * scale)), height: Math.max(1, Math.round(naturalHeight * scale)) };
}

interface Loose2DContext {
  drawImage(image: CanvasImageSource, sx: number, sy: number, sw: number, sh: number, dx: number, dy: number, dw: number, dh: number): void;
  imageSmoothingEnabled?: boolean;
  imageSmoothingQuality?: string;
}

function drawScaledThumbnail(source: CanvasImageSource, naturalWidth: number, naturalHeight: number, maxWidth: number, maxHeight: number): ThumbnailResource | null {
  const size = fitThumbnailSize(naturalWidth, naturalHeight, maxWidth, maxHeight);
  if (!size) return null;
  let canvas: OffscreenCanvas | HTMLCanvasElement | null = null;
  let context: Loose2DContext | null = null;
  const Offscreen = (globalThis as { OffscreenCanvas?: typeof OffscreenCanvas }).OffscreenCanvas;
  if (typeof Offscreen === "function") {
    try {
      const off = new Offscreen(size.width, size.height);
      const ctx = off.getContext("2d") as unknown as Loose2DContext | null;
      if (ctx) { canvas = off; context = ctx; }
    } catch { /* 降到 HTMLCanvasElement */ }
  }
  if (!context) {
    const doc = (globalThis as { document?: Document }).document;
    if (!doc) return null;
    const el = doc.createElement("canvas");
    el.width = size.width;
    el.height = size.height;
    const ctx = el.getContext("2d") as unknown as Loose2DContext | null;
    if (!ctx) return null;
    canvas = el;
    context = ctx;
  }
  try {
    context.imageSmoothingEnabled = true;
    context.imageSmoothingQuality = "high";
  } catch { /* 可选平滑设置 */ }
  context.drawImage(source, 0, 0, naturalWidth, naturalHeight, 0, 0, size.width, size.height);
  return { source: canvas as unknown as CanvasImageSource, width: size.width, height: size.height, bytes: size.width * size.height * 4 };
}

function loadHtmlImage(url: string): Promise<HTMLImageElement> {
  const Ctor = (globalThis as { Image?: typeof Image }).Image;
  if (typeof Ctor !== "function") return Promise.reject(new Error("当前环境不支持图片解码"));
  return new Promise<HTMLImageElement>((resolve, reject) => {
    const img = new Ctor();
    let settled = false;
    const finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      img.onload = null;
      img.onerror = null;
      if (ok) resolve(img);
      else reject(new Error("图片解码失败：文件可能损坏或不是位图"));
    };
    img.onload = () => finish(true);
    img.onerror = () => finish(false);
    img.src = url;
  });
}

/** 默认解码：createImageBitmap → OffscreenCanvas/HTMLCanvasElement 缩放 → 关闭原始 ImageBitmap；回退 HTMLImageElement+objectURL+canvas draw，URL 始终 revoke。 */
export async function decodeThumbnailBitmap(blob: Blob, width: number, height: number): Promise<ThumbnailResource> {
  if (!(blob instanceof Blob) || blob.size <= 0) throw new Error("没有可解码的图片字节");
  const createBitmap = (globalThis as { createImageBitmap?: typeof createImageBitmap }).createImageBitmap;
  if (typeof createBitmap === "function") {
    let bitmap: ImageBitmap | null = null;
    try {
      bitmap = await createBitmap(blob);
      const naturalW = Number((bitmap as { width?: unknown })?.width);
      const naturalH = Number((bitmap as { height?: unknown })?.height);
      if (!(naturalW > 0 && naturalH > 0)) throw new Error("图片解码失败：没有有效像素");
      const resource = drawScaledThumbnail(bitmap, naturalW, naturalH, width, height);
      if (!resource) throw new Error("当前环境没有可用的缩略图画布");
      return resource;
    } finally {
      if (bitmap && typeof (bitmap as { close?: unknown }).close === "function") {
        try { (bitmap as ImageBitmap).close(); } catch { /* 已释放 */ }
      }
    }
  }
  const urlApi = (globalThis as { URL?: typeof URL }).URL;
  if (!urlApi || typeof urlApi.createObjectURL !== "function") throw new Error("当前环境不支持 Blob 图片解码");
  const objectUrl = urlApi.createObjectURL(blob);
  try {
    const img = await loadHtmlImage(objectUrl);
    const naturalW = Number(img.naturalWidth);
    const naturalH = Number(img.naturalHeight);
    if (!(naturalW > 0 && naturalH > 0)) throw new Error("图片解码失败：没有有效像素");
    const resource = drawScaledThumbnail(img, naturalW, naturalH, width, height);
    if (!resource) throw new Error("当前环境没有可用的缩略图画布");
    img.onload = null;
    img.onerror = null;
    return resource;
  } finally {
    try { urlApi.revokeObjectURL(objectUrl); } catch { /* 已释放 */ }
  }
}

async function defaultFetchBytes(attachmentId: string, signal: AbortSignal): Promise<ArrayBuffer> {
  const mod = await import("../../services/attachments");
  return mod.fetchAttachmentBytes(attachmentId, { signal });
}

function asBlob(raw: Blob | ArrayBuffer | ArrayBufferView | null | undefined): Blob | null {
  if (!raw || typeof raw !== "object") return null;
  // 跨 realm 安全：jsdom / Node 的 ArrayBuffer 不一定是本 realm 的 instanceof。
  if (typeof Blob !== "undefined" && raw instanceof Blob) return raw;
  if (typeof (raw as Blob).size === "number" && typeof (raw as Blob).type === "string" && typeof (raw as Blob).slice === "function") return raw as Blob;
  const tag = Object.prototype.toString.call(raw);
  if (tag === "[object ArrayBuffer]" || raw instanceof ArrayBuffer) return new Blob([raw as ArrayBuffer]);
  if (ArrayBuffer.isView(raw)) return new Blob([raw as unknown as BlobPart]);
  const view = (raw as { buffer?: ArrayBuffer }).buffer;
  if (view && Object.prototype.toString.call(view) === "[object ArrayBuffer]") return new Blob([view]);
  return null;
}

function safeCloseResource(resource: unknown): void {
  if (!resource || typeof resource !== "object") return;
  const close = (resource as { close?: unknown }).close;
  if (typeof close !== "function") return;
  try { (close as () => void).call(resource); } catch { /* 关闭失败不阻断清理 */ }
}

function positiveInt(value: unknown, fallback: number): number {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) && n >= 1 ? Math.floor(n) : fallback;
}

interface ImageIdentity {
  attachmentId: string;
  attachmentVersion: string;
  sourceWidth?: number;
  plan: AttachmentPreviewPlan;
}

/** 图片身份唯一口径：kind==='file' + attachmentPreviewPlan（内部用 attachmentCardState / meta.file）。 */
export function thumbnailIdentityOf(card: Pick<BoardCard, "kind" | "meta" | "version"> | null | undefined): ImageIdentity | null {
  if (!card || typeof card !== "object" || card.kind !== "file") return null;
  const meta = card.meta && typeof card.meta === "object" ? (card.meta as Record<string, unknown>) : null;
  let plan: AttachmentPreviewPlan;
  try { plan = attachmentPreviewPlan(card.kind, meta, { desktop: false }); } catch { return null; }
  if (plan.state !== "linked" || !plan.imagePreviewable || !plan.attachmentId) return null;
  const attachmentId = String(plan.attachmentId).trim();
  if (!attachmentId) return null;
  const attachmentVersion = attachmentVersionOf(card as Pick<BoardCard, "meta" | "version">) || "unversioned";
  const display = readImageDisplay(meta);
  return { attachmentId, attachmentVersion, plan, ...(display ? { sourceWidth: display.width } : {}) };
}

interface CardState {
  id: string;
  boardId: string;
  boardGeneration: number;
  key: ThumbnailCacheKey;
  keyStr: string;
  displayWidthCss: number;
  /** [Phase 4A2] 本卡当前选中的档位（新输入用 computeImageResolution，旧输入用 thumbnailTierFor）。 */
  tier: ThumbnailTier;
  /** [Phase 4A2] 仅当 getForCard 使用新输入选档时记录建议档位；旧输入为 undefined（保持 A1 请求 shape）。 */
  tierHint?: ThumbnailTier;
  dpr: number;
  visible: boolean;
  priority: ThumbnailPriority;
  lease: ThumbnailLease | null;
  waiting: boolean;
  sizeLimit: number;
}

type JobState = "queued" | "fetching" | "decoding" | "done" | "failed" | "cancelled";
interface Job {
  key: ThumbnailCacheKey;
  keyStr: string;
  boardId: string;
  boardGeneration: number;
  state: JobState;
  controller: AbortController | null;
  active: boolean;
  waiters: Set<string>;
  sizeLimit: number;
  /** [修复轮 R4/R1] 当前任务持有的池源租约：范围重置时立即 one-shot 归还；普通取消保持旧语义。 */
  sourceLease: BoardImageLease | null;
  /** reset 已提前归还该任务的 lease（迟到取源/解码不得二次归还）。 */
  sourceLeasePreReleased?: boolean;
  /** [Phase 4A1] 由 refresh() 触发的重试任务：acquireSource 收到 refresh:true。 */
  refresh?: boolean;
  /** [Phase 4A2] 仅新输入选档的任务：sourceRequest.tier 建议档位（旧任务无此字段以保持旧请求 shape）。 */
  tier?: ThumbnailTier;
}

function keyPrefix(boardId: string, attachmentId: string, attachmentVersion: string): string {
  const probe = thumbnailCacheKey({ boardId, attachmentId, attachmentVersion, resolutionTier: 64 });
  return probe.slice(0, probe.lastIndexOf("\u001f") + 1);
}

function isAbortError(error: unknown): boolean {
  if (!error || typeof error !== "object") return false;
  const e = error as { name?: unknown; code?: unknown };
  return e.name === "AbortError" || e.code === 20;
}

function releaseSourceLease(lease: BoardImageLease | null | undefined): boolean {
  if (!lease || typeof lease.release !== "function") return false;
  try { lease.release(); return true; } catch { return false; /* 幂等释放失败不阻断调度器 */ }
}

/** [修复轮] 任务的源租约 one-shot 持有：范围重置立即归还一次后，迟到 decode/拒绝不再二次 release。 */
function releaseJobSourceLease(job: Job): boolean {
  const lease = job.sourceLease;
  if (!lease) return false;
  job.sourceLease = null;
  return releaseSourceLease(lease);
}

export function createThumbnailProvider(options: CreateThumbnailProviderOptions = {}): ThumbnailProvider {
  const opts = options && typeof options === "object" ? options : {};
  const ownsCache = !opts.cache;
  const cache: ThumbnailCache = opts.cache ?? new ThumbnailCache();
  const maxConcurrent = positiveInt(opts.maxConcurrent, DEFAULT_MAX_CONCURRENT_DECODES);
  const fetchBytes: FetchBytesFn = opts.fetchBytes ?? defaultFetchBytes;
  const acquireSource: AcquireThumbnailSourceFn | null = typeof opts.acquireSource === "function" ? opts.acquireSource : null;
  const decodeBitmap: DecodeBitmapFn = opts.decodeBitmap ?? decodeThumbnailBitmap;
  const maxBytesOption = typeof opts.maxBytes === "number" && Number.isFinite(opts.maxBytes) ? Math.max(0, opts.maxBytes) : null;

  let mode: "adopted" | "explicit" = typeof opts.boardId === "string" && opts.boardId.trim() ? "explicit" : "adopted";
  let boardId: string = typeof opts.boardId === "string" ? opts.boardId.trim() : "";
  let generation = 0;
  let activeCount = 0;
  let disposed = false;
  let pumpScheduled = false;
  const cards = new Map<string, CardState>();
  const jobs = new Map<string, Job>();
  const failures = new Map<string, "fetch" | "decode" | "size">();
  /** [Phase 4A1] 失败条目所属的板/附件/版本，用于跨版本 invalidateAttachment 清理。 */
  const failureOwners = new Map<string, { boardId: string; attachmentId: string; attachmentVersion: string }>();
  /** [Phase 4A1] 曾为本 provider 建立任务的附件版本集合（按当前板/附件分组）——缓存失效逐版本精确清理。 */
  const attachmentVersions = new Map<string, Set<string>>();
  /** [Phase 4A1] 被标记 blocked 的附件 id（当前板）：getForCard 直接 null，不发新任务。 */
  const blockedAttachments = new Set<string>();
  /** [Phase 4A1] clearBlockedAttachment 解除阻塞后，下一次真正取源应按 refresh 重试（通知池清终态 tombstone）。 */
  const retryAfterUnblock = new Set<string>();
  const listeners = new Set<() => void>();
  const touched = new Set<string>();
  let requests = 0;
  let deduped = 0;
  let decodeFailures = 0;
  let discarded = 0;
  let failuresTotal = 0;
  let cancelledCount = 0;
  let invalidationsCount = 0;

  function attachmentGroupKey(targetBoard: string, attachmentId: string): string {
    return encodeURIComponent(targetBoard) + "\u0000" + encodeURIComponent(attachmentId);
  }

  function rememberAttachmentVersion(targetBoard: string, attachmentId: string, attachmentVersion: string): void {
    const group = attachmentGroupKey(targetBoard, attachmentId);
    let versions = attachmentVersions.get(group);
    if (!versions) { versions = new Set<string>(); attachmentVersions.set(group, versions); }
    versions.add(attachmentVersion);
  }

  function notify(): void {
    for (const listener of [...listeners]) {
      try { listener(); } catch { /* 订阅方异常不影响其它监听者 */ }
    }
  }

  function schedulePump(): void {
    if (pumpScheduled || disposed) return;
    pumpScheduled = true;
    queueMicrotask(() => {
      pumpScheduled = false;
      pump();
    });
  }

  function isVisibleJob(job: Job): boolean {
    for (const cardId of job.waiters) {
      const cs = cards.get(cardId);
      if (cs && (cs.visible || cs.priority === "visible")) return true;
    }
    return false;
  }

  function pickNextJob(): Job | null {
    let firstBuffer: Job | null = null;
    for (const job of jobs.values()) {
      if (job.state !== "queued") continue;
      if (isVisibleJob(job)) return job;
      if (!firstBuffer) firstBuffer = job;
    }
    return firstBuffer;
  }

  function pump(): void {
    if (disposed) return;
    while (activeCount < maxConcurrent) {
      const job = pickNextJob();
      if (!job) break;
      startJob(job);
    }
  }

  function isStale(job: Job): boolean {
    return (
      disposed ||
      job.state === "cancelled" ||
      job.boardGeneration !== generation ||
      job.boardId !== boardId ||
      jobs.get(job.keyStr) !== job
    );
  }

  function finishJob(job: Job): void {
    if (jobs.get(job.keyStr) === job) jobs.delete(job.keyStr);
    if (job.active) {
      job.active = false;
      activeCount = Math.max(0, activeCount - 1);
    }
    job.controller = null;
  }

  function cancelJob(job: Job): void {
    if (job.state === "cancelled" || job.state === "done" || job.state === "failed") return;
    job.state = "cancelled";
    const controller = job.controller;
    finishJob(job);
    if (controller) {
      try { controller.abort(); } catch { /* ignore */ }
    }
    schedulePump();
  }

  /** 取得任务来源：acquireSource（共享资源池租约）或既有 fetchBytes（原始字节）。 */
  function requestJobSource(job: Job, controller: AbortController): Promise<{ blob: Blob | null; lease: BoardImageLease | null; viaPool: boolean }> {
    if (acquireSource) {
      let request: Promise<BoardImageLease>;
      try {
        const priority: ThumbnailPriority = isVisibleJob(job) ? "visible" : "buffer";
        const sourceRequest: ThumbnailSourceRequest = {
          boardId: job.boardId,
          attachmentId: job.key.attachmentId,
          attachmentVersion: job.key.attachmentVersion,
          priority,
          signal: controller.signal,
          sizeLimitBytes: job.sizeLimit,
          ...(job.refresh ? { refresh: true } : {}),
          // [Phase 4A2] 仅当任务来自带高度/原图尺寸的新输入时附带 tier，旧调用请求对象形状不变。
          ...(job.tier !== undefined ? { tier: job.tier } : {}),
        };
        request = Promise.resolve(acquireSource(sourceRequest));
      } catch (error) {
        request = Promise.reject(error);
      }
      return request.then(
        (lease) => {
          if (!lease || typeof lease !== "object") return { blob: null, lease: null, viaPool: true };
          const rawBlob = (lease as { blob?: unknown }).blob;
          return { blob: asBlob(rawBlob as Blob | ArrayBuffer | ArrayBufferView | null | undefined), lease, viaPool: true };
        },
      );
    }
    let request: Promise<Blob | ArrayBuffer | ArrayBufferView>;
    try {
      request = Promise.resolve(fetchBytes(job.key.attachmentId, controller.signal));
    } catch (error) {
      request = Promise.reject(error);
    }
    return request.then((raw) => ({ blob: asBlob(raw), lease: null, viaPool: false }));
  }

  function startJob(job: Job): void {
    job.active = true;
    job.state = "fetching";
    activeCount += 1;
    const controller = new AbortController();
    job.controller = controller;
    let request: Promise<{ blob: Blob | null; lease: BoardImageLease | null; viaPool: boolean }>;
    try {
      request = requestJobSource(job, controller);
    } catch (error) {
      request = Promise.reject(error);
    }
    request.then(
      (source) => {
        const blob = source.blob;
        // 取源迟到时若 reset 已提前归还 job.sourceLease，这里不得再释放同一份 lease。
        if (isStale(job)) {
          if (source.lease) {
            if (job.sourceLease === source.lease || !job.sourceLeasePreReleased) {
              job.sourceLease = null;
              releaseSourceLease(source.lease);
            }
          }
          if (job.state === "cancelled") discarded += 1;
          return;
        }
        // 迟到但非 stale 的取源：仅当未被 reset 提前归还时接手源租约。
        if (source.lease && job.sourceLeasePreReleased) {
          releaseSourceLease(source.lease);
        } else {
          job.sourceLease = source.lease;
        }
        if (!blob) {
          releaseJobSourceLease(job);
          failJob(job, "fetch");
          return;
        }
        if (blob.size > job.sizeLimit) {
          releaseJobSourceLease(job);
          failJob(job, "fetch");
          return;
        }
        job.state = "decoding";
        // 用解码 job 的 controller.signal 作为以下语义的稳定判据：reset/cancel 会 abort 它，
        // 即使 job.state 被取消改写，解码回调仍应识别为旧代次。
        let decoded: Promise<ThumbnailResource>;
        try {
          decoded = Promise.resolve(decodeBitmap(blob, job.key.resolutionTier, job.key.resolutionTier));
        } catch (error) {
          decoded = Promise.reject(error);
        }
        decoded.then(
          (resource) => {
            releaseJobSourceLease(job); // one-shot：reset 已归还则不再二次 release
            if (isStale(job)) {
              safeCloseResource(resource);
              if (job.state === "cancelled") discarded += 1;
              return;
            }
            let lease: ThumbnailLease;
            try {
              lease = cache.put(job.key, resource);
            } catch (error) {
              safeCloseResource(resource);
              failJob(job, "decode", error);
              return;
            }
            if (isStale(job) || disposed) {
              // cache.put 可能触发淘汰/旧缓存回收回调导致当前代次失效：绝不让旧代次资源进入新缓存。
              lease.release();
              safeCloseResource(resource);
              return;
            }
            completeJob(job, lease);
          },
          (error) => {
            releaseJobSourceLease(job);
            if (isStale(job)) return;
            void error;
            failJob(job, "decode");
          },
        );
      },
      (error) => {
        if (isAbortError(error)) {
          cancelledCount += 1;
          if (isStale(job)) {
            if (job.state === "cancelled") discarded += 1;
            return;
          }
          // 非 stale 的取消（例如 acquireSource 自身被中止）：按取消处理，不写失败态、不拉黑。
          finishJob(job);
          job.state = "cancelled";
          for (const cardId of job.waiters) {
            const cs = cards.get(cardId);
            if (cs && cs.keyStr === job.keyStr) cs.waiting = false;
          }
          schedulePump();
          return;
        }
        if (isStale(job)) {
          if (job.state === "cancelled") discarded += 1;
          return;
        }
        failJob(job, "fetch");
      },
    ).catch((error) => {
      if (isStale(job)) return;
      void error;
      failJob(job, "fetch");
    });
  }

  function completeJob(job: Job, lease: ThumbnailLease): void {
    finishJob(job);
    job.state = "done";
    for (const cardId of job.waiters) {
      const cs = cards.get(cardId);
      if (!cs || cs.keyStr !== job.keyStr || cs.boardId !== job.boardId || cs.boardGeneration !== job.boardGeneration) continue;
      if (!cs.waiting) continue;
      cs.waiting = false;
      if (cs.lease) { cs.lease.release(); cs.lease = null; }
      const next = cache.acquire(job.key);
      if (next) cs.lease = next;
    }
    lease.release();
    if (!disposed && listeners.size > 0) notify();
    schedulePump();
  }

  function failJob(job: Job, kind: "fetch" | "decode", error?: unknown): void {
    void error;
    finishJob(job);
    job.state = "failed";
    const key = job.keyStr;
    if (!failures.has(key)) {
      failures.set(key, kind);
      failureOwners.set(key, { boardId: job.boardId, attachmentId: job.key.attachmentId, attachmentVersion: job.key.attachmentVersion });
    }
    failuresTotal += 1;
    if (kind === "decode") decodeFailures += 1;
    for (const cardId of job.waiters) {
      const cs = cards.get(cardId);
      if (cs && cs.keyStr === job.keyStr) cs.waiting = false;
    }
    schedulePump();
  }

  /** 取消仍在本 key 上排队的 waiter；没有 waiter 时取消任务。 */
  function detachWaiter(cs: CardState): void {
    if (!cs.waiting) return;
    cs.waiting = false;
    const job = jobs.get(cs.keyStr);
    if (!job) return;
    job.waiters.delete(cs.id);
    if (job.state === "queued" || job.state === "fetching" || job.state === "decoding") {
      if (job.waiters.size === 0) cancelJob(job);
    }
  }

  function releaseLease(cs: CardState): void {
    if (!cs.lease) return;
    const lease = cs.lease;
    cs.lease = null;
    lease.release();
  }

  /** 彻底失效某板某附件的指定版本全部档位：释放租约、取消任务、清失败态、清缓存。 */
  function invalidateAttachmentVersion(targetBoard: string, attachmentId: string, attachmentVersion: string): void {
    const prefix = keyPrefix(targetBoard, attachmentId, attachmentVersion);
    for (const cs of [...cards.values()]) {
      if (cs.boardId !== targetBoard || cs.key.attachmentId !== attachmentId || cs.key.attachmentVersion !== attachmentVersion) continue;
      releaseLease(cs);
      if (cs.waiting) {
        cs.waiting = false;
        const job = jobs.get(cs.keyStr);
        if (job) job.waiters.delete(cs.id);
      }
      cards.delete(cs.id);
    }
    for (const job of [...jobs.values()]) {
      if (job.keyStr.startsWith(prefix)) cancelJob(job);
    }
    for (const key of [...failures.keys()]) {
      if (key.startsWith(prefix)) { failures.delete(key); failureOwners.delete(key); }
    }
    try { cache.invalidateAttachment(targetBoard, attachmentId, attachmentVersion); } catch { /* cache 已释放 */ }
  }

  /** [Phase 4A1] 当前板内跨全部版本失效某附件：释放租约、取消任务、清失败态、清缓存；可选 blocked。 */
  function invalidateAttachmentEveryVersion(attachmentIdInput: string, options?: { blocked?: boolean }): void {
    const attachmentId = typeof attachmentIdInput === "string" ? attachmentIdInput.trim() : "";
    if (!attachmentId) return;
    const targetBoard = boardId;
    const setBlocked = options && typeof options === "object" && typeof options.blocked === "boolean" ? options.blocked : null;
    const versions = new Set<string>();
    // [修复轮] 非阻塞失效（relocated/changed）：记下原本在 waiting 的卡；取消旧 job 后只续排这些卡，
    // 以便池 verify changed / window refreshed 同步清掉旧解码后，新读取不被刚取消的 job 饿死。
    // blocked=true 不自动重试；ready 卡（有 lease）保持原语义不自动刷新。
    const resumeWaiting: string[] = [];
    for (const cs of [...cards.values()]) {
      if (cs.boardId !== targetBoard || cs.key.attachmentId !== attachmentId) continue;
      versions.add(cs.key.attachmentVersion);
      releaseLease(cs);
      if (cs.waiting) {
        cs.waiting = false;
        if (setBlocked !== true) resumeWaiting.push(cs.id);
        const job = jobs.get(cs.keyStr);
        if (job) job.waiters.delete(cs.id);
      }
      // 保留 CardState（无租约、不再等待）：blocked 期间 getForCard 直接返回 null；解除阻塞或 refresh 后可复用同一状态重试。
    }
    for (const job of [...jobs.values()]) {
      if (job.boardId !== targetBoard || job.key.attachmentId !== attachmentId) continue;
      versions.add(job.key.attachmentVersion);
      cancelJob(job);
    }
    for (const key of [...failures.keys()]) {
      const owner = failureOwners.get(key);
      if (!owner || owner.boardId !== targetBoard || owner.attachmentId !== attachmentId) continue;
      versions.add(owner.attachmentVersion);
      failures.delete(key);
      failureOwners.delete(key);
    }
    const known = targetBoard ? attachmentVersions.get(attachmentGroupKey(targetBoard, attachmentId)) : undefined;
    if (known) for (const version of known) versions.add(version);
    for (const version of versions) {
      try { cache.invalidateAttachment(targetBoard, attachmentId, version); } catch { /* cache 已释放 */ }
    }
    if (setBlocked === true) blockedAttachments.add(attachmentId);
    else if (setBlocked === false) {
      if (blockedAttachments.delete(attachmentId)) retryAfterUnblock.add(attachmentId);
    }
    if (setBlocked === true) retryAfterUnblock.delete(attachmentId);
    invalidationsCount += 1;
    if (resumeWaiting.length > 0) {
      for (const cardId of resumeWaiting) {
        if (disposed) break;
        const cs = cards.get(cardId);
        if (!cs || cs.waiting || cs.lease) continue;
        if (cs.boardId !== targetBoard || cs.key.attachmentId !== attachmentId) continue;
        if (blockedAttachments.has(attachmentId) || failures.has(cs.keyStr)) continue;
        // 仅续排原本正在等待的卡（非 ready）：新 job/新 acquireSource；再次失败走正常失败路径，不会无限递归。
        obtain(cs);
      }
    }
    schedulePump();
    if (!disposed && listeners.size > 0) notify();
  }

  /** 新卡 / 重试 / 缓存命中：按当前 CardState 获取或排队。 */
  function obtain(cs: CardState, refresh = false): CanvasImageSource | null {
    if (disposed) return null;
    if (blockedAttachments.has(cs.key.attachmentId)) return null;
    if (failures.has(cs.keyStr)) return null;
    const refreshNow = refresh || retryAfterUnblock.has(cs.key.attachmentId);
    if (retryAfterUnblock.has(cs.key.attachmentId)) retryAfterUnblock.delete(cs.key.attachmentId);
    const existingJob = jobs.get(cs.keyStr);
    if (existingJob && existingJob.boardId === cs.boardId && existingJob.boardGeneration === cs.boardGeneration && (existingJob.state === "queued" || existingJob.state === "fetching" || existingJob.state === "decoding")) {
      existingJob.waiters.add(cs.id);
      cs.waiting = true;
      deduped += 1;
      return null;
    }
    const lease = cache.acquire(cs.key);
    if (lease) {
      cs.lease = lease;
      cs.waiting = false;
      return lease.source;
    }
    requests += 1;
    const job: Job = {
      key: cs.key,
      keyStr: cs.keyStr,
      boardId: cs.boardId,
      boardGeneration: cs.boardGeneration,
      state: "queued",
      controller: null,
      active: false,
      waiters: new Set([cs.id]),
      sizeLimit: cs.sizeLimit,
      sourceLease: null,
      ...(refreshNow ? { refresh: true } : {}),
      ...(cs.tierHint !== undefined ? { tier: cs.tierHint } : {}),
    };
    jobs.set(cs.keyStr, job);
    rememberAttachmentVersion(cs.boardId, cs.key.attachmentId, cs.key.attachmentVersion);
    touched.add(encodeURIComponent(cs.boardId) + "\u0000" + encodeURIComponent(cs.key.attachmentId) + "\u0000" + encodeURIComponent(cs.key.attachmentVersion) + "\u0000" + cs.boardId + "\u0000" + cs.key.attachmentId + "\u0000" + cs.key.attachmentVersion);
    cs.waiting = true;
    schedulePump();
    return null;
  }

  function switchBoard(next: string, nextMode: "adopted" | "explicit"): void {
    const normalized = next.trim();
    if (normalized === boardId) {
      if (nextMode === "explicit") mode = "explicit";
      return;
    }
    const previous = boardId;
    mode = nextMode;
    boardId = normalized;
    generation += 1;
    for (const job of [...jobs.values()]) {
      const controller = job.controller;
      job.state = "cancelled";
      finishJob(job);
      if (controller) { try { controller.abort(); } catch { /* ignore */ } }
    }
    activeCount = 0;
    failures.clear();
    failureOwners.clear();
    blockedAttachments.clear();
    retryAfterUnblock.clear();
    for (const cs of cards.values()) releaseLease(cs);
    cards.clear();
    if (previous) {
      try { cache.invalidateBoard(previous); } catch { /* cache 已释放 */ }
    }
  }

  const provider: ThumbnailProvider = {
    getForCard(input) {
      if (disposed || !input || typeof input !== "object") return null;
      const card = input.card;
      if (!card || typeof card !== "object" || typeof card.id !== "string" || !card.id) return null;
      const requestedBoard = typeof input.boardId === "string" ? input.boardId.trim() : "";
      const identity = thumbnailIdentityOf(card);
      if (mode === "explicit") {
        if (!boardId || requestedBoard !== boardId) return null;
      } else {
        if (!requestedBoard) return null;
        if (!boardId) { boardId = requestedBoard; }
        else if (boardId !== requestedBoard) { switchBoard(requestedBoard, "adopted"); }
      }
      if (!identity) {
        provider.cancelCard(card.id);
        return null;
      }
      if (blockedAttachments.has(identity.attachmentId)) {
        return null;
      }

      const version = identity.attachmentVersion;
      // [Phase 4A2] 新输入（displayHeightCss / originalWidth / originalHeight 任一为有限数）→ computeImageResolution；
      // 旧调用无新输入 → 完全保留 thumbnailTierFor 语义与请求形状。
      const hasNewResolutionInput =
        (typeof input.displayHeightCss === "number" && Number.isFinite(input.displayHeightCss)) ||
        (typeof input.originalWidth === "number" && Number.isFinite(input.originalWidth)) ||
        (typeof input.originalHeight === "number" && Number.isFinite(input.originalHeight));
      const decision = hasNewResolutionInput
        ? computeImageResolution({
            purpose: "lite",
            displayWidthCss: Number(input.displayWidthCss),
            displayHeightCss: Number(input.displayHeightCss),
            dpr: Number(input.dpr),
            originalWidth: typeof input.originalWidth === "number" ? input.originalWidth : undefined,
            originalHeight: typeof input.originalHeight === "number" ? input.originalHeight : undefined,
          })
        : null;
      const tier = (decision ? decision.tier : thumbnailTierFor(Number(input.displayWidthCss), Number(input.dpr), identity.sourceWidth)) as ThumbnailTier;
      // [Phase 4A2] 仅当新输入决策为「可走预览」时才附带 preferredTier 建议；useOriginalFallback 时不带 tier 提示，
      // 由池按 A1 原图路径处理（避免把 max 档 2048 误当成强制预览档）。解码仍用到档位作为最长边盒子。
      const tierHint = decision && !decision.useOriginalFallback ? decision.tier : undefined;
      const key: ThumbnailCacheKey = { boardId, attachmentId: identity.attachmentId, attachmentVersion: version, resolutionTier: tier };
      const keyStr = thumbnailCacheKey(key);
      const sizeLimit = maxBytesOption !== null ? Math.min(maxBytesOption, identity.plan.imageSizeLimitBytes) : identity.plan.imageSizeLimitBytes;
      let cs = cards.get(card.id);
      if (cs) {
        if (cs.boardId !== boardId || cs.boardGeneration !== generation) {
          provider.cancelCard(card.id);
          cs = undefined;
        } else if (cs.keyStr !== keyStr) {
          const old = cs;
          const identityChanged = old.key.attachmentId !== identity.attachmentId || old.key.attachmentVersion !== version;
          if (identityChanged) {
            invalidateAttachmentVersion(old.boardId, old.key.attachmentId, old.key.attachmentVersion);
            cs = undefined;
          } else {
            releaseLease(old);
            detachWaiter(old);
            cards.delete(old.id);
            cs = undefined;
          }
        }
      }
      if (cs) {
        cs.displayWidthCss = Number(input.displayWidthCss);
        cs.tier = tier;
        cs.tierHint = tierHint;
        cs.dpr = Number(input.dpr);
        cs.visible = input.visible === true;
        cs.priority = input.priority === "visible" || input.visible === true ? "visible" : "buffer";
        if (cs.lease) {
          const held = cs.lease;
          cs.lease = null;
          held.release();
          if (failures.has(cs.keyStr)) return null;
          if (blockedAttachments.has(cs.key.attachmentId)) return null;
          const next = cache.acquire(cs.key);
          if (next) { cs.lease = next; return next.source; }
          return obtain(cs);
        }
        if (failures.has(cs.keyStr)) return null;
        if (blockedAttachments.has(cs.key.attachmentId)) return null;
        return obtain(cs);
      }
      const fresh: CardState = {
        id: card.id, boardId, boardGeneration: generation, key, keyStr,
        displayWidthCss: Number(input.displayWidthCss), tier,
        ...(tierHint !== undefined ? { tierHint } : {}),
        dpr: Number(input.dpr),
        visible: input.visible === true,
        priority: input.priority === "visible" || input.visible === true ? "visible" : "buffer",
        lease: null, waiting: false, sizeLimit,
      };
      cards.set(card.id, fresh);
      if (failures.has(keyStr)) return null;
      if (blockedAttachments.has(identity.attachmentId)) return null;
      if (identity.plan.sizeBytes !== null && identity.plan.sizeBytes > sizeLimit) {
        failures.set(keyStr, "size");
        failureOwners.set(keyStr, { boardId, attachmentId: identity.attachmentId, attachmentVersion: version });
        failuresTotal += 1;
        return null;
      }
      return obtain(fresh);
    },

    subscribe(listener) {
      if (disposed || typeof listener !== "function") return () => undefined;
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },

    setBoard(next) {
      if (disposed) return;
      if (typeof next !== "string") return;
      switchBoard(next, "explicit");
    },

    cancelCard(cardId) {
      if (disposed || typeof cardId !== "string" || !cardId) return;
      const cs = cards.get(cardId);
      if (!cs) return;
      cards.delete(cardId);
      releaseLease(cs);
      detachWaiter(cs);
    },

    invalidateCard(cardId) {
      if (disposed || typeof cardId !== "string" || !cardId) return;
      const cs = cards.get(cardId);
      if (!cs) return;
      invalidateAttachmentVersion(cs.boardId, cs.key.attachmentId, cs.key.attachmentVersion);
    },

    /** [Phase 4A1] 失效当前板内该附件的全部版本；blocked=true 时同时标记阻塞（getForCard 返回 null）。 */
    invalidateAttachment(attachmentId, options) {
      if (disposed) return;
      invalidateAttachmentEveryVersion(attachmentId, options);
    },

    clearBlockedAttachment(attachmentId) {
      if (disposed || typeof attachmentId !== "string") return;
      const id = attachmentId.trim();
      if (!id) return;
      const hadBlocked = blockedAttachments.delete(id);
      // 池中 blocked 拒绝也可表现为调度器 job 的 failures（例如 scope reset 后再次普通载入触发本地终态）。
      // recovered 是显式重试信号：同时清该附件当前板失败态并标记下一次取源带 refresh:true，不触其它附件。
      let clearedFailure = false;
      for (const key of [...failures.keys()]) {
        const owner = failureOwners.get(key);
        if (!owner || owner.boardId !== boardId || owner.attachmentId !== id) continue;
        failures.delete(key);
        failureOwners.delete(key);
        clearedFailure = true;
      }
      const had = hadBlocked || clearedFailure;
      if (had) retryAfterUnblock.add(id);
      if (had && !disposed && listeners.size > 0) notify();
    },

    refresh() {
      if (disposed) return;
      const retry: { id: string; keyStr: string }[] = [];
      for (const cs of cards.values()) {
        if (cs.lease) continue;
        if (!cs.waiting && !failures.has(cs.keyStr) && !blockedAttachments.has(cs.key.attachmentId)) continue;
        retry.push({ id: cs.id, keyStr: cs.keyStr });
      }
      for (const job of [...jobs.values()]) cancelJob(job);
      failures.clear();
      failureOwners.clear();
      // 被阻塞的卡也要重试：先记住再清 blocked，并让随后的 acquireSource 带 refresh:true（BoardCanvas 据此先 retryAttachment）。
      const previouslyBlocked = new Set(blockedAttachments);
      blockedAttachments.clear();
      retryAfterUnblock.clear();
      for (const id of previouslyBlocked) retryAfterUnblock.add(id);
      for (const snapshot of retry) {
        const current = cards.get(snapshot.id);
        if (!current || current.keyStr !== snapshot.keyStr || current.lease) continue;
        current.waiting = false;
        obtain(current, true);
      }
      schedulePump();
    },

    /** [修复轮 R1/R4] 完整重置当前范围：boardId 可以不变；取消所有任务并 abort、释放全部卡片租约、清解码缓存/失败/阻塞状态与代次。 */
    resetBoardResources(_reason?: "board" | "scope") {
      if (disposed) return;
      generation += 1;
      for (const job of [...jobs.values()]) {
        job.state = "cancelled";
        // reset 立即归还每个任务仍持有的源租约（one-shot）；迟到取源/解码只 close、不二次 release。
        if (job.sourceLease) {
          job.sourceLeasePreReleased = true;
          releaseJobSourceLease(job);
        }
        const controller = job.controller;
        finishJob(job);
        if (controller) { try { controller.abort(); } catch { /* ignore */ } }
      }
      jobs.clear();
      activeCount = 0;
      pumpScheduled = false;
      for (const cs of [...cards.values()]) {
        releaseLease(cs);
        cs.waiting = false;
      }
      cards.clear();
      failures.clear();
      failureOwners.clear();
      blockedAttachments.clear();
      retryAfterUnblock.clear();
      attachmentVersions.clear();
      touched.clear();
      // 清掉当前 provider 自有缓存 / 注入缓存的全部已解码位图（含其它历史板范围）。
      try { cache.clear(); } catch { /* ignore */ }
      schedulePump();
      if (!disposed && listeners.size > 0) notify();
    },

    getStats() {
      const base = cache.stats();
      return { ...base, requests, deduped, decodeFailures, discarded, failures: failuresTotal, cancelled: cancelledCount, invalidations: invalidationsCount, blocked: blockedAttachments.size };
    },

    dispose() {
      if (disposed) return;
      disposed = true;
      generation += 1;
      listeners.clear();
      for (const job of [...jobs.values()]) {
        job.state = "cancelled";
        const controller = job.controller;
        finishJob(job);
        if (controller) { try { controller.abort(); } catch { /* ignore */ } }
      }
      activeCount = 0;
      failures.clear();
      failureOwners.clear();
      blockedAttachments.clear();
      retryAfterUnblock.clear();
      for (const cs of [...cards.values()]) {
        releaseLease(cs);
        cs.waiting = false;
        const job = jobs.get(cs.keyStr);
        if (job) job.waiters.delete(cs.id);
      }
      cards.clear();
      for (const entry of [...touched]) {
        const [b, a, v] = entry.split("\u0000");
        try { cache.invalidateAttachment(b, a, v); } catch { /* ignore */ }
      }
      touched.clear();
      for (const [group, versions] of [...attachmentVersions.entries()]) {
        const [encBoard, encAttachment] = group.split("\u0000");
        if (!encBoard || !encAttachment) continue;
        let decodedBoard = "";
        let decodedAttachment = "";
        try { decodedBoard = decodeURIComponent(encBoard); decodedAttachment = decodeURIComponent(encAttachment); } catch { continue; }
        for (const version of versions) {
          try { cache.invalidateAttachment(decodedBoard, decodedAttachment, version); } catch { /* ignore */ }
        }
      }
      attachmentVersions.clear();
      if (ownsCache) { try { cache.dispose(); } catch { /* ignore */ } }
    },
  };
  return provider;
}
