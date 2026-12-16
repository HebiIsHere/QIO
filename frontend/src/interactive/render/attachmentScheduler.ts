/**
 * [Phase 3B Agent C] 附件缩略图调度器 createThumbnailProvider。
 * 只通过现有 attachmentPreviewPlan（kind==='file' + meta.file 位图 + 真实 attachmentId）识别图片；
 * 按显示宽度 × DPR / 原图提示选档，按 key 合并 inflight，visible 优先、有界并发；
 * 持有 ThumbnailCache 的引用计数租约，在卡取消 / 版本变化 / 换板 / 释放时中止并清理。
 *
 * 诚实口径：不声称首次原始传输或首次解码已减少——缓存复用只节省后续同 key 的传输、解码与分配。
 * 默认 fetch 懒动态 import services/attachments.fetchAttachmentBytes(id,{signal})。
 */
import type { BoardCard } from "../types";
import { attachmentPreviewPlan, type AttachmentPreviewPlan } from "../attachmentPreview";
import { readImageDisplay } from "../renderers/imageDisplay";
import { attachmentVersionOf } from "./displayReceipt";
import {
  DEFAULT_MAX_CONCURRENT_DECODES,
  ThumbnailCache,
  thumbnailCacheKey,
  thumbnailTierFor,
} from "./thumbnailCache";
import type { ThumbnailCacheKey, ThumbnailLease, ThumbnailResource, ThumbnailStats, ThumbnailTier } from "./thumbnailCache";

export type ThumbnailPriority = "visible" | "buffer";

export interface ThumbnailProviderRequest {
  boardId: string;
  card: BoardCard;
  displayWidthCss: number;
  dpr: number;
  visible: boolean;
  priority?: ThumbnailPriority;
}

export interface LiteImageProvider {
  getForCard(input: { boardId: string; card: BoardCard; displayWidthCss: number; dpr: number; visible: boolean; priority?: ThumbnailPriority }): CanvasImageSource | null;
  subscribe(listener: () => void): () => void;
}

export interface ThumbnailProviderStats extends ThumbnailStats {
  requests: number;
  deduped: number;
  decodeFailures: number;
  discarded: number;
  /** 取字节 / 超限 / 解码失败累计次数（不自动重试；refresh / invalidate 后可重试）。 */
  failures: number;
}

export interface ThumbnailProvider extends LiteImageProvider {
  setBoard(boardId: string): void;
  cancelCard(cardId: string): void;
  invalidateCard(cardId: string): void;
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
}

function keyPrefix(boardId: string, attachmentId: string, attachmentVersion: string): string {
  const probe = thumbnailCacheKey({ boardId, attachmentId, attachmentVersion, resolutionTier: 64 });
  return probe.slice(0, probe.lastIndexOf("\u001f") + 1);
}

export function createThumbnailProvider(options: CreateThumbnailProviderOptions = {}): ThumbnailProvider {
  const opts = options && typeof options === "object" ? options : {};
  const ownsCache = !opts.cache;
  const cache: ThumbnailCache = opts.cache ?? new ThumbnailCache();
  const maxConcurrent = positiveInt(opts.maxConcurrent, DEFAULT_MAX_CONCURRENT_DECODES);
  const fetchBytes: FetchBytesFn = opts.fetchBytes ?? defaultFetchBytes;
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
  const listeners = new Set<() => void>();
  const touched = new Set<string>();
  let requests = 0;
  let deduped = 0;
  let decodeFailures = 0;
  let discarded = 0;
  let failuresTotal = 0;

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

  function startJob(job: Job): void {
    job.active = true;
    job.state = "fetching";
    activeCount += 1;
    const controller = new AbortController();
    job.controller = controller;
    let request: Promise<Blob | ArrayBuffer | ArrayBufferView>;
    try {
      request = Promise.resolve(fetchBytes(job.key.attachmentId, controller.signal));
    } catch (error) {
      request = Promise.reject(error);
    }
    request.then(
      (raw) => {
        if (isStale(job)) {
          if (job.state === "cancelled") discarded += 1;
          return;
        }
        const blob = asBlob(raw);
        if (!blob) throw new Error("取到的附件字节无效");
        if (blob.size > job.sizeLimit) {
          failJob(job, "fetch");
          return;
        }
        job.state = "decoding";
        let decoded: Promise<ThumbnailResource>;
        try {
          decoded = Promise.resolve(decodeBitmap(blob, job.key.resolutionTier, job.key.resolutionTier));
        } catch (error) {
          decoded = Promise.reject(error);
        }
        decoded.then(
          (resource) => {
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
            completeJob(job, lease);
          },
          (error) => {
            if (isStale(job)) return;
            void error;
            failJob(job, "decode");
          },
        );
      },
      () => {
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
    if (!failures.has(key)) failures.set(key, kind);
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
  function invalidateAttachment(targetBoard: string, attachmentId: string, attachmentVersion: string): void {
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
      if (key.startsWith(prefix)) failures.delete(key);
    }
    try { cache.invalidateAttachment(targetBoard, attachmentId, attachmentVersion); } catch { /* cache 已释放 */ }
  }

  /** 新卡 / 重试 / 缓存命中：按当前 CardState 获取或排队。 */
  function obtain(cs: CardState): CanvasImageSource | null {
    if (disposed) return null;
    if (failures.has(cs.keyStr)) return null;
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
    };
    jobs.set(cs.keyStr, job);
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

      const version = identity.attachmentVersion;
      const tier = thumbnailTierFor(Number(input.displayWidthCss), Number(input.dpr), identity.sourceWidth) as ThumbnailTier;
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
            invalidateAttachment(old.boardId, old.key.attachmentId, old.key.attachmentVersion);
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
        cs.dpr = Number(input.dpr);
        cs.visible = input.visible === true;
        cs.priority = input.priority === "visible" || input.visible === true ? "visible" : "buffer";
        if (cs.lease) {
          const held = cs.lease;
          cs.lease = null;
          held.release();
          if (failures.has(cs.keyStr)) return null;
          const next = cache.acquire(cs.key);
          if (next) { cs.lease = next; return next.source; }
          return obtain(cs);
        }
        if (failures.has(cs.keyStr)) return null;
        return obtain(cs);
      }
      const fresh: CardState = {
        id: card.id, boardId, boardGeneration: generation, key, keyStr,
        displayWidthCss: Number(input.displayWidthCss), dpr: Number(input.dpr),
        visible: input.visible === true,
        priority: input.priority === "visible" || input.visible === true ? "visible" : "buffer",
        lease: null, waiting: false, sizeLimit,
      };
      cards.set(card.id, fresh);
      if (failures.has(keyStr)) return null;
      if (identity.plan.sizeBytes !== null && identity.plan.sizeBytes > sizeLimit) {
        failures.set(keyStr, "size");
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
      invalidateAttachment(cs.boardId, cs.key.attachmentId, cs.key.attachmentVersion);
    },

    refresh() {
      if (disposed) return;
      const retry: { id: string; keyStr: string }[] = [];
      for (const cs of cards.values()) {
        if (cs.lease) continue;
        if (!cs.waiting && !failures.has(cs.keyStr)) continue;
        retry.push({ id: cs.id, keyStr: cs.keyStr });
      }
      for (const job of [...jobs.values()]) cancelJob(job);
      failures.clear();
      for (const snapshot of retry) {
        const current = cards.get(snapshot.id);
        if (!current || current.keyStr !== snapshot.keyStr || current.lease) continue;
        current.waiting = false;
        obtain(current);
      }
      schedulePump();
    },

    getStats() {
      const base = cache.stats();
      return { ...base, requests, deduped, decodeFailures, discarded, failures: failuresTotal };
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
      if (ownsCache) { try { cache.dispose(); } catch { /* ignore */ } }
    },
  };
  return provider;
}