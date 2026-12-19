/**
 * [Phase 4A2 Agent C] 资源池按需多清晰度预览表示定向测试（纯对象 / 假时钟 / 注入 fetchPreview；无网络）。
 *
 * 覆盖契约 4.3：档位选择与原图回退、预览键与原图键分离、同键合并与不同档位独立、新鲜窗口/verify 复用、
 * verify 变化重取、202 pending/deferred/unavailable 冷却与回退、终态绝不回退且阻塞整附件、
 * retry 清墓碑+冷却、共享预算/LRU/活跃保护/真实超预算、sizeLimit、失效隔离、R1–R7 连接代次/scope/取消/迟到隔离。
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  BOARD_IMAGE_PREVIEW_PENDING_COOLDOWN_MS,
  BOARD_IMAGE_SOURCE_BUDGET,
  BOARD_IMAGE_SOURCE_MAX_ENTRIES,
  BoardImagePoolClosedError,
  BoardImagePoolError,
  BoardImagePreviewSizeLimitError,
  BoardImageSizeLimitError,
  createBoardImageResourcePool,
  type AcquireBoardImageOptions,
  type BoardImageLease,
  type BoardImagePoolInvalidatedEvent,
  type BoardImageResourcePool,
  type BoardImageVerification,
  type CreateBoardImageResourcePoolOptions,
} from "../boardImageResourcePool";
import { AttachmentImagePreviewPendingError, AttachmentRequestError, type AttachmentImagePreview } from "../../../services/attachments";
import { backendConnectionGeneration, resetBackend } from "../../../services/backend";
import type { ThumbnailTier } from "../thumbnailCache";
import { computeImageResolution } from "../imageResolution";

type Deferred<T> = { promise: Promise<T>; resolve: (v: T) => void; reject: (e: unknown) => void };
function deferred<T>(): Deferred<T> {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
const flush = async (turns = 30): Promise<void> => {
  for (let i = 0; i < turns; i += 1) await Promise.resolve();
  await new Promise<void>((r) => setTimeout(r, 0));
  for (let i = 0; i < turns; i += 1) await Promise.resolve();
};
const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));
async function outcome<T>(p: Promise<T>): Promise<{ ok: true; value: T } | { ok: false; error: unknown }> {
  return p.then((value) => ({ ok: true as const, value }), (error: unknown) => ({ ok: false as const, error }));
}

function makeBlob(size: number, tag = "x"): Blob {
  const text = tag.length >= size ? tag.slice(0, size) : tag.padEnd(size, ".");
  return new Blob([text], { type: "image/jpeg" });
}

function previewResult(tier: ThumbnailTier, over: Partial<AttachmentImagePreview> = {}): AttachmentImagePreview {
  const blob = over.blob ?? makeBlob(300, "preview-" + tier);
  return {
    blob,
    bytes: blob.size,
    contentVersion: "cv-prev-1",
    recipe: "recipe-v1",
    tier,
    originalWidth: 3200,
    originalHeight: 2400,
    originalBytes: 24_000_000,
    previewWidth: tier,
    previewHeight: Math.round((tier * 2400) / 3200),
    ...over,
  };
}

function pendingErr(status: "pending" | "deferred" | "unavailable", tier: number = 512): AttachmentImagePreviewPendingError {
  return new AttachmentImagePreviewPendingError(status, tier, "/api/attachments/a1/image-preview?tier=" + tier);
}

function terminalErr(status: number, extra: Record<string, unknown> = {}): Error {
  return Object.assign(new Error("preview http " + status), { status, ...extra });
}

function previewAcquire(over: Partial<AcquireBoardImageOptions> = {}, identity: Record<string, string> = {}): AcquireBoardImageOptions {
  return {
    identity: { boardId: "b1", attachmentId: "a1", ...identity },
    purpose: "cover",
    priority: "visible",
    displayWidthCss: 512,
    displayHeightCss: 384,
    dpr: 1,
    originalWidth: 3200,
    originalHeight: 2400,
    allowPreview: true,
    ...over,
  };
}

function originalAcquire(over: Partial<AcquireBoardImageOptions> = {}, identity: Record<string, string> = {}): AcquireBoardImageOptions {
  return { identity: { boardId: "b1", attachmentId: "a1", ...identity }, purpose: "cover", priority: "visible", ...over };
}

const pools: BoardImageResourcePool[] = [];
afterEach(() => {
  while (pools.length) { try { pools.pop()!.dispose(); } catch { /* ignore */ } }
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function makePool(options: Partial<CreateBoardImageResourcePoolOptions> = {}) {
  let t = 1000;
  const fetchCalls: Array<{ attachmentId: string; signal: AbortSignal; d?: Deferred<{ blob: Blob; contentVersion: string }> }> = [];
  const verifyCalls: Array<{ attachmentId: string; expected: string; signal: AbortSignal; d?: Deferred<BoardImageVerification> }> = [];
  const previewCalls: Array<{ attachmentId: string; tier: ThumbnailTier; signal: AbortSignal; d?: Deferred<AttachmentImagePreview> }> = [];
  let origSeq = 0;
  let prevSeq = 0;
  const fetchImpl = vi.fn(async (attachmentId: string, opts: { signal: AbortSignal }) => {
    fetchCalls.push({ attachmentId, signal: opts.signal });
    origSeq += 1;
    return { blob: makeBlob(100, "orig:" + attachmentId + ":" + origSeq), contentVersion: "cv-orig-" + attachmentId + "-" + origSeq };
  });
  const verifyImpl = vi.fn(async (attachmentId: string, expected: string, opts: { signal: AbortSignal }): Promise<BoardImageVerification> => {
    verifyCalls.push({ attachmentId, expected, signal: opts.signal });
    return { unchanged: true, contentVersion: expected };
  });
  const previewImpl = vi.fn(async (attachmentId: string, tier: ThumbnailTier, opts: { signal: AbortSignal }): Promise<AttachmentImagePreview> => {
    previewCalls.push({ attachmentId, tier, signal: opts.signal });
    prevSeq += 1;
    return previewResult(tier, { contentVersion: "cv-prev-" + attachmentId + "-" + prevSeq, recipe: "recipe-v" + prevSeq + "-t" + tier });
  });
  const pool = createBoardImageResourcePool({
    boardId: "b1",
    fetchContent: fetchImpl,
    verifyContent: verifyImpl,
    fetchPreview: previewImpl,
    resolveAccessScope: () => "scope-1",
    listenWindowEvents: false,
    reuseFreshMs: 0,
    handoffGraceMs: 0,
    now: () => t,
    ...options,
  });
  pools.push(pool);
  return {
    pool, fetchImpl, verifyImpl, previewImpl, fetchCalls, verifyCalls, previewCalls,
    now: () => t,
    advance(ms: number) { t += ms; },
  };
}

/** 可控 fetchPreview：每次调用记录并等待测试 resolve/reject。 */
function scriptedPreview() {
  const calls: Array<{ attachmentId: string; tier: ThumbnailTier; signal: AbortSignal; d: Deferred<AttachmentImagePreview> }> = [];
  const fn = vi.fn((attachmentId: string, tier: ThumbnailTier, options: { signal: AbortSignal }) => {
    const d = deferred<AttachmentImagePreview>();
    calls.push({ attachmentId, tier, signal: options.signal, d });
    return d.promise;
  });
  return { fn, calls };
}

function collectEvents(pool: BoardImageResourcePool): BoardImagePoolInvalidatedEvent[] {
  const events: BoardImagePoolInvalidatedEvent[] = [];
  pool.subscribeInvalidated((e) => events.push(e));
  return events;
}

const baseKeyCount = (pool: BoardImageResourcePool) => {
  const s = pool.stats();
  return { entries: s.entries, bytes: s.bytes, hits: s.hits, misses: s.misses, evictions: s.evictions };
};
void baseKeyCount;

// ===========================================================================
// 1. 档位选择 / 原图回退 / 预览 lease 形状
// ===========================================================================

describe("Phase 4A2 资源池 — 档位选择、原图回退与 lease 形状", () => {
  it("旧调用（无任何新尺寸提示）保持 A1 原图路径与 lease 形状：fetchPreview 不调用；representation=original，无 preview 元数据", async () => {
    const h = makePool();
    const lease = await h.pool.acquire(originalAcquire());
    expect(h.previewImpl).not.toHaveBeenCalled();
    expect(h.fetchImpl).toHaveBeenCalledTimes(1);
    expect(h.verifyImpl).not.toHaveBeenCalled();
    expect(lease.blob).toBeInstanceOf(Blob);
    expect(lease.bytes).toBe(100);
    expect(lease.contentVersion).toBe("cv-orig-a1-1");
    expect(lease.invalidated).toBe(false);
    expect(lease.representation).toEqual({ kind: "original" });
    expect(lease.originalWidth).toBeUndefined();
    expect(lease.originalHeight).toBeUndefined();
    expect(lease.originalBytes).toBeUndefined();
    expect(lease.previewWidth).toBeUndefined();
    expect(lease.previewHeight).toBeUndefined();
    expect(lease.recipe).toBeUndefined();
    expect(lease.identity).toEqual({ boardId: "b1", attachmentId: "a1" });
    const s = h.pool.stats();
    expect(s).toMatchObject({ entries: 1, bytes: 100, previewReads: 0, previewBytesRead: 0, previewHits: 0, previewCoalescedJoins: 0, previewFallbacks: 0, previewPending: 0, fullContentReads: 1, contentBytesRead: 100 });
    lease.release();
    expect(h.pool.stats().references).toBe(0);
    h.pool.dispose();
  });

  it("cover 提供 3200×2400 原图与 512×384 显示盒：按 computeImageResolution 选 512 档；预览 lease 带 representation/preview 元数据，预算按真实预览 Blob 计", async () => {
    const h = makePool();
    const expected = computeImageResolution({ purpose: "cover", displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 });
    expect(expected).toMatchObject({ tier: 512, useOriginalFallback: false });
    const lease = await h.pool.acquire(previewAcquire());
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(h.previewCalls[0].attachmentId).toBe("a1");
    expect(h.previewCalls[0].tier).toBe(512);
    expect(h.previewCalls[0].signal).toBeInstanceOf(AbortSignal);
    expect(h.fetchImpl).not.toHaveBeenCalled();
    expect(h.verifyImpl).not.toHaveBeenCalled();
    expect(lease.blob.size).toBe(300);
    expect(lease.bytes).toBe(300);
    expect(lease.blob.size).not.toBe(lease.originalBytes);
    expect(lease.contentVersion).toBe("cv-prev-a1-1");
    expect(lease.recipe).toBe("recipe-v1-t512");
    expect(lease.representation).toEqual({ kind: "preview", tier: 512, recipe: "recipe-v1-t512" });
    expect(lease.originalWidth).toBe(3200);
    expect(lease.originalHeight).toBe(2400);
    expect(lease.originalBytes).toBe(24_000_000);
    expect(lease.previewWidth).toBe(512);
    expect(lease.previewHeight).toBe(384);
    expect(lease.identity).toEqual({ boardId: "b1", attachmentId: "a1" });
    const s = h.pool.stats();
    expect(s).toMatchObject({ entries: 1, bytes: 300, activeEntries: 1, activeBytes: 300, references: 1, previewReads: 1, previewBytesRead: 300, previewHits: 0, previewFallbacks: 0, previewPending: 0, fullContentReads: 0, contentBytesRead: 0 });
    expect(s.bytes).not.toBe(24_000_000); // 不拿 originalBytes 元数据冒充预算占用
    lease.release();
    expect(h.pool.stats()).toMatchObject({ references: 0, entries: 1, bytes: 300, previewReads: 1, previewBytesRead: 300 });
    h.pool.dispose();
  });

  it("lite 原图未知：保守用 max(displayW, displayH) × dpr（300×100 @dpr2 → 600 → 1024 档）；preferredTier 给出时优先于尺寸计算", async () => {
    const h = makePool();
    const first = await h.pool.acquire(previewAcquire({ purpose: "lite", displayWidthCss: 300, displayHeightCss: 100, dpr: 2, originalWidth: undefined, originalHeight: undefined }));
    expect(h.previewCalls.map((c) => c.tier)).toEqual([1024]);
    expect(first.representation).toMatchObject({ kind: "preview", tier: 1024 });
    first.release();
    const second = await h.pool.acquire(previewAcquire({ purpose: "lite", displayWidthCss: 300, displayHeightCss: 100, dpr: 2, originalWidth: undefined, originalHeight: undefined, preferredTier: 256 }));
    expect(h.previewCalls.map((c) => c.tier)).toEqual([1024, 256]);
    expect(second.representation).toMatchObject({ kind: "preview", tier: 256 });
    expect(h.pool.stats()).toMatchObject({ entries: 2, bytes: 600, previewReads: 2, previewBytesRead: 600, previewFallbacks: 0 });
    second.release();
    h.pool.dispose();
  });

  it("不同档位是不同条目与不同请求：64/128/512 三档各自取源；相同档位新鲜窗口复用不再取源", async () => {
    const h = makePool({ reuseFreshMs: 300 });
    const base = { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 };
    const l64 = await h.pool.acquire(previewAcquire({ ...base, preferredTier: 64 }));
    const l128 = await h.pool.acquire(previewAcquire({ ...base, preferredTier: 128 }));
    const l512 = await h.pool.acquire(previewAcquire({ ...base, preferredTier: 512 }));
    expect(h.previewCalls.map((c) => c.tier)).toEqual([64, 128, 512]);
    expect(new Set(h.previewCalls.map((c) => c.signal)).size).toBe(3); // 独立请求
    expect(l64.blob).not.toBe(l128.blob);
    expect(l128.blob).not.toBe(l512.blob);
    expect(h.pool.stats()).toMatchObject({ entries: 3, bytes: 900, references: 3, previewReads: 3, previewBytesRead: 900, previewHits: 0, fullContentReads: 0 });
    l64.release(); l128.release(); l512.release();
    // 同档位在新鲜窗口内直接复用：不同消费者拿到同一预览 Blob。
    const again = await h.pool.acquire(previewAcquire({ ...base, preferredTier: 128 }));
    expect(h.previewImpl).toHaveBeenCalledTimes(3);
    expect(again.blob).toBe(l128.blob);
    expect(h.pool.stats()).toMatchObject({ hits: 1, previewHits: 1, previewReads: 3, references: 1 });
    again.release();
    h.pool.dispose();
  });

  it("purpose=detail 即使带尺寸/preferredTier 也永远走原图：不命中已缓存的预览条目，不调用 fetchPreview；原图路径按 A1 校验", async () => {
    const h = makePool({ reuseFreshMs: 300 });
    const previewLease = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(previewLease.representation).toMatchObject({ kind: "preview", tier: 512 });
    previewLease.release();
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    const detailLease = await h.pool.acquire(previewAcquire({ purpose: "detail", preferredTier: 512 }));
    expect(detailLease.representation).toEqual({ kind: "original" });
    expect(detailLease.recipe).toBeUndefined();
    expect(detailLease.originalWidth).toBeUndefined();
    expect(detailLease.blob.size).toBe(100);
    expect(h.fetchImpl).toHaveBeenCalledTimes(1);
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(h.previewCalls.map((c) => c.tier)).toEqual([512]);
    expect(h.pool.stats()).toMatchObject({ entries: 2, bytes: 400, previewReads: 1, previewBytesRead: 300, previewHits: 0, hits: 0, fullContentReads: 1, contentBytesRead: 100 });
    // 详情显式打开：即使原图条目仍在新鲜窗口也先 verify（A1 revalidate 语义），不命中预览。
    const verifyLease = await h.pool.acquire(previewAcquire({ purpose: "detail", preferredTier: 512 }));
    expect(h.verifyImpl).toHaveBeenCalledTimes(1);
    expect(h.verifyCalls[0]).toMatchObject({ attachmentId: "a1", expected: "cv-orig-a1-1" });
    expect(verifyLease.blob).toBe(detailLease.blob);
    expect(verifyLease.representation).toEqual({ kind: "original" });
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ validations: 1, validationHits: 1, previewHits: 0 });
    detailLease.release(); verifyLease.release();
    h.pool.dispose();
  });

  it("原图回退决策：allowPreview=false / requiredPixels>2048 / 已知原图最大边<=目标档 / NaN 尺寸 / 非法 preferredTier → 全部走 A1 原图，零预览请求", async () => {
    const h = makePool();
    const cases: Array<{ label: string; opts: Partial<AcquireBoardImageOptions> }> = [
      { label: "allowPreview=false", opts: { preferredTier: 512, allowPreview: false } },
      { label: "requiredPixels>2048", opts: { displayWidthCss: 2049, displayHeightCss: 2000, dpr: 1 } },
      { label: "原图最大边<=目标档", opts: { displayWidthCss: 300, displayHeightCss: 200, dpr: 1, originalWidth: 300, originalHeight: 200 } },
      { label: "NaN 显示尺寸", opts: { displayWidthCss: Number.NaN, displayHeightCss: Number.NaN, dpr: Number.NaN, originalWidth: undefined, originalHeight: undefined } },
      { label: "preferredTier 非法(300)", opts: { preferredTier: 300 as ThumbnailTier } },
      { label: "preferredTier 非法(0)", opts: { preferredTier: 0 as ThumbnailTier } },
      { label: "requiredPixels>2048 且带 preferredTier", opts: { preferredTier: 512, displayWidthCss: 3000, displayHeightCss: 2000, dpr: 1 } },
      { label: "原图最大边<=preferredTier", opts: { preferredTier: 512, displayWidthCss: 300, displayHeightCss: 200, dpr: 1, originalWidth: 512, originalHeight: 300 } },
    ];
    for (const c of cases) {
      const lease = await h.pool.acquire(previewAcquire(c.opts));
      expect(lease.representation, c.label).toEqual({ kind: "original" });
      expect(lease.originalWidth, c.label).toBeUndefined();
      lease.release();
    }
    expect(h.previewImpl).not.toHaveBeenCalled();
    // 首个原图在 reuseFreshMs=0 同一时刻被复用；其余因同一时刻 0ms 也命中新鲜窗口 → 只读一次原图。
    expect(h.fetchImpl).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 100, previewReads: 0, previewBytesRead: 0, previewFallbacks: 0, previewPending: 0, fullContentReads: 1 });
    h.pool.dispose();
  });

  it("requiredPixels 恰好 2048 且原图更大 → 仍可走 2048 档预览；未知原图尺寸下显示 2048 @dpr1 → 2048 档", async () => {
    const h = makePool({ reuseFreshMs: 0 });
    const a = await h.pool.acquire(previewAcquire({ displayWidthCss: 1024, displayHeightCss: 900, dpr: 2, originalWidth: 4000, originalHeight: 3000 }));
    expect(a.representation).toMatchObject({ kind: "preview", tier: 2048 });
    a.release();
    // 同一附件同一档位 2048 再次 acquire（forceRefresh 跳过新鲜/过期复用）：验证「未知原图尺寸、显示 2048@dpr1」也落到 2048 档。
    const b = await h.pool.acquire(previewAcquire({ displayWidthCss: 2048, displayHeightCss: 1000, dpr: 1, originalWidth: undefined, originalHeight: undefined, forceRefresh: true }));
    expect(b.representation).toMatchObject({ kind: "preview", tier: 2048 });
    b.release();
    expect(h.previewCalls.map((c) => c.tier)).toEqual([2048, 2048]);
    expect(h.pool.stats()).toMatchObject({ entries: 1, previewReads: 2, previewBytesRead: 600, previewFallbacks: 0, fullContentReads: 0 });
    h.pool.dispose();
  });
});

// ===========================================================================
// 2. 同键并发合并 / 复用 / verify
// ===========================================================================

describe("Phase 4A2 资源池 — 并发合并、新鲜复用与 verify 规则", () => {
  it("同预览键 5 个并发消费者：仅 1 次 fetchPreview，previewCoalescedJoins=4、coalescedJoins=4、previewReads=1；共享同一预览 Blob 与 5 个独立租约", async () => {
    const sp = scriptedPreview();
    const h = makePool({ fetchPreview: sp.fn });
    const waiters = Array.from({ length: 5 }, () => h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    await flush();
    expect(sp.fn).toHaveBeenCalledTimes(1);
    expect(sp.calls[0].tier).toBe(512);
    expect(sp.calls[0].signal.aborted).toBe(false);
    expect(h.pool.stats()).toMatchObject({ previewReads: 1, previewCoalescedJoins: 4, coalescedJoins: 4, misses: 1, inflight: 0, entries: 0 });
    const blob = makeBlob(300, "shared-preview");
    sp.calls[0].d.resolve(previewResult(512, { blob, contentVersion: "cv-shared" }));
    const leases = await Promise.all(waiters);
    expect(new Set(leases.map((l) => l.blob)).size).toBe(1);
    expect(leases[0].blob).toBe(blob);
    for (const l of leases) {
      expect(l.representation).toEqual({ kind: "preview", tier: 512, recipe: "recipe-v1" });
      expect(l.contentVersion).toBe("cv-shared");
      expect(l.previewWidth).toBe(512);
    }
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 300, references: 5, activeEntries: 1, activeBytes: 300, previewReads: 1, previewCoalescedJoins: 4, previewBytesRead: 300, previewHits: 0, previewFallbacks: 0 });
    for (const l of leases) l.release();
    expect(h.pool.stats()).toMatchObject({ references: 0, entries: 1, bytes: 300 });
    h.pool.dispose();
  });

  it("预览新鲜窗口复用：窗口内直接命中（previewHits+1、hits+1、无 verify/无 fetch）；过期后先 verifyContent（仍走 /content?verify=1），通过则复用且刷新计时", async () => {
    const h = makePool({ reuseFreshMs: 300 });
    const a = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(h.fetchImpl).not.toHaveBeenCalled();
    a.release();
    h.advance(100);
    const b = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(b.blob).toBe(a.blob);
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(h.verifyImpl).not.toHaveBeenCalled();
    expect(h.pool.stats()).toMatchObject({ hits: 1, previewHits: 1, validations: 0, previewReads: 1 });
    b.release();
    // 超过 reuseFreshMs（+500ms，总计 600 > 300）：verify。
    h.advance(500);
    const c = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(h.verifyImpl).toHaveBeenCalledTimes(1);
    expect(h.verifyCalls[0]).toMatchObject({ attachmentId: "a1", expected: "cv-prev-a1-1" });
    expect(h.verifyCalls[0].signal).toBeInstanceOf(AbortSignal);
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(c.blob).toBe(a.blob);
    expect(c.representation).toMatchObject({ kind: "preview", tier: 512 });
    expect(h.pool.stats()).toMatchObject({ hits: 2, previewHits: 2, validations: 1, validationHits: 1, validationChanged: 0, previewReads: 1, entries: 1 });
    c.release();
    // verify 通过后刷新 verifiedAt：再过 100ms（<=300）直接新鲜命中，不再 verify。
    h.advance(100);
    const d = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(h.verifyImpl).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ hits: 3, previewHits: 3 });
    d.release();
    h.pool.dispose();
  });

  it("预览过期后并发 verify 合并：两个等待者共享同一次校验；previewCoalescedJoins+1、coalescedJoins+1，校验通过两者各得同 Blob 租约", async () => {
    const h = makePool({ reuseFreshMs: 0 });
    const first = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    first.release();
    h.advance(1);
    const gate = deferred<BoardImageVerification>();
    h.verifyImpl.mockImplementationOnce(() => gate.promise);
    const p1 = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    const p2 = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    await flush();
    expect(h.verifyImpl).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ verifying: 1, previewCoalescedJoins: 1, coalescedJoins: 1, previewReads: 1, validations: 0 });
    gate.resolve({ unchanged: true, contentVersion: "cv-prev-a1-1" });
    const [l1, l2] = await Promise.all([p1, p2]);
    expect(l1.blob).toBe(first.blob);
    expect(l2.blob).toBe(first.blob);
    expect(h.pool.stats()).toMatchObject({ validations: 1, validationHits: 1, hits: 2, previewHits: 2, previewReads: 1 });
    l1.release(); l2.release();
    h.pool.dispose();
  });

  it("verify unchanged=false：旧预览条目淘汰（旧租约 changed）、广播一次 changed，等待者按同档位重取预览新内容；不触网原图", async () => {
    const h = makePool({ reuseFreshMs: 0 });
    const oldLease = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    const oldBlob = oldLease.blob;
    const leaseReasons: string[] = [];
    oldLease.subscribeInvalidated((r) => leaseReasons.push(r));
    const events = collectEvents(h.pool);
    h.advance(10);
    // 旧租约仍活跃（未释放）时 verify 发现内容变化：旧租约必须被标记 changed 并收到回调。
    // 等待者按同档位重取预览；旧租约在 fresh 建立后仍可读旧 Blob 直到自己释放。
    h.verifyImpl.mockImplementationOnce(async () => ({ unchanged: false, contentVersion: "cv-orig-changed" }));
    const pending = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    await flush();
    expect(h.verifyImpl).toHaveBeenCalledTimes(1);
    expect(h.previewImpl).toHaveBeenCalledTimes(2); // 旧内容淘汰后同档位重取
    expect(h.previewCalls.map((c) => c.tier)).toEqual([512, 512]);
    expect(h.fetchImpl).not.toHaveBeenCalled();
    expect(events).toEqual([{ attachmentId: "a1", reason: "changed", target: "attachment" }]);
    expect(oldLease.invalidated).toBe(true);
    expect(leaseReasons).toEqual(["changed"]);
    const fresh = await pending;
    expect(fresh.blob).not.toBe(oldBlob);
    expect(fresh.contentVersion).toBe("cv-prev-a1-2");
    expect(fresh.recipe).toBe("recipe-v2-t512");
    expect(fresh.representation).toEqual({ kind: "preview", tier: 512, recipe: "recipe-v2-t512" });
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 300, blocked: 0, validationChanged: 1, validations: 1, validationHits: 0, previewReads: 2, previewFallbacks: 0 });
    expect(h.pool.stats().references).toBe(1); // 旧租约已失效不计 active；仅新租约被引用
    expect(oldLease.blob).toBe(oldBlob);
    fresh.release();
    oldLease.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, references: 0, released: 2 });
    // 旧租约已脱离；新条目仍在且新鲜 → 直接命中新内容。
    const again = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(again.blob).toBe(fresh.blob);
    expect(h.previewImpl).toHaveBeenCalledTimes(2);
    again.release();
    h.pool.dispose();
  });

  it("verify 通过但返回的 contentVersion 与条目不同 → 视为内容变化（淘汰重取）", async () => {
    const h = makePool({ reuseFreshMs: 0 });
    const first = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    first.release();
    h.advance(5);
    h.verifyImpl.mockImplementationOnce(async () => ({ unchanged: true, contentVersion: "cv-some-other" }));
    const pending = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    await flush();
    expect(h.previewImpl).toHaveBeenCalledTimes(2);
    const fresh = await pending;
    expect(fresh.blob).not.toBe(first.blob);
    expect(h.pool.stats()).toMatchObject({ validationChanged: 1, validationHits: 0, previewReads: 2 });
    fresh.release();
    h.pool.dispose();
  });

  it("verify 瞬时失败：拒绝等待者、保留旧预览条目且不阻塞；下一次 acquire 重新校验并成功复用旧预览 Blob", async () => {
    const h = makePool({ reuseFreshMs: 0 });
    const first = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    first.release();
    h.advance(5);
    h.verifyImpl.mockImplementationOnce(async () => { throw new Error("network verify failed"); });
    const res = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    expect(res.ok).toBe(false);
    expect((res as { ok: false; error: unknown }).error).toBeInstanceOf(Error);
    expect(h.pool.stats()).toMatchObject({ entries: 1, blocked: 0, previewFallbacks: 0, previewReads: 1 });
    const second = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(second.blob).toBe(first.blob);
    expect(h.verifyImpl).toHaveBeenCalledTimes(2);
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ validationHits: 1, previewHits: 1 });
    second.release();
    h.pool.dispose();
  });

  it("forceRefresh：预览键重新取源（即使新鲜）；旧租约保持有效可读且不标 invalidated；新条目替换缓存，旧租约释放不误删新条目", async () => {
    const h = makePool({ reuseFreshMs: 60_000 });
    const oldLease = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    const oldBlob = oldLease.blob;
    // 旧租约保持活跃时 forceRefresh：旧租约只退役缓存，不标 invalidated。
    const fresh = await h.pool.acquire(previewAcquire({ preferredTier: 512, forceRefresh: true }));
    expect(h.previewImpl).toHaveBeenCalledTimes(2);
    expect(fresh.blob).not.toBe(oldBlob);
    expect(fresh.recipe).toBe("recipe-v2-t512");
    expect(oldLease.invalidated).toBe(false);
    expect(oldLease.blob).toBe(oldBlob);
    // 同 A1 forceRefresh 语义：脱离缓存的旧预览仍被消费者有效持有 → 如实计为 active（2 条 / 600 字节）；缓存表仍只有新条目。
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 300, references: 2, activeEntries: 2, activeBytes: 600, previewReads: 2, previewHits: 0, invalidations: 0, evictions: 0 });
    // 旧租约再次获取（订阅/读取）仍合法；释放旧租约不得移除新条目。
    oldLease.release();
    expect(oldLease.invalidated).toBe(false);
    expect(h.pool.stats()).toMatchObject({ entries: 2 - 1, references: 1, released: 1, activeEntries: 1, activeBytes: 300 });
    fresh.release();
    const again = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(again.blob).toBe(fresh.blob);
    expect(h.pool.stats()).toMatchObject({ previewHits: 1 });
    again.release();
    h.pool.dispose();
  });
});

// ===========================================================================
// 3. 202 pending/deferred/unavailable、冷却与回退原图
// ===========================================================================

describe("Phase 4A2 资源池 — 预览 202（pending/deferred/unavailable）冷却与合法回退原图", () => {
  it("默认 pending 冷却常量 3000ms；未指定 previewPendingCooldownMs 时使用默认值", async () => {
    expect(BOARD_IMAGE_PREVIEW_PENDING_COOLDOWN_MS).toBe(3000);
    const sp = scriptedPreview();
    const h = makePool({ fetchPreview: sp.fn, reuseFreshMs: 0 });
    const p = outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    await flush();
    expect(sp.calls).toHaveLength(1);
    sp.calls[0].d.reject(pendingErr("pending", 512));
    const res = await p;
    expect(res.ok).toBe(true);
    const lease = (res as { ok: true; value: BoardImageLease }).value;
    expect(lease.representation).toEqual({ kind: "original" });
    lease.release();
    h.advance(2999); // 仍处冷却
    const during = h.pool.stats();
    expect(during).toMatchObject({ previewPending: 1, previewFallbacks: 1, previewReads: 1, previewBytesRead: 0, blocked: 0 });
    // 冷却内直接回退原图，不发起预览请求。
    const l2 = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(l2.representation).toEqual({ kind: "original" });
    expect(sp.fn).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ previewFallbacks: 2, previewPending: 1 });
    l2.release();
    // 恰好到期（3000ms）：下一次请求重新尝试预览。
    h.advance(1);
    const l3p = outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    await flush();
    expect(sp.fn).toHaveBeenCalledTimes(2);
    expect(h.pool.stats().previewPending).toBe(0);
    sp.calls[1].d.resolve(previewResult(512));
    const l3 = ((await l3p) as { ok: true; value: BoardImageLease }).value;
    expect(l3.representation).toMatchObject({ kind: "preview", tier: 512 });
    expect(h.pool.stats()).toMatchObject({ previewFallbacks: 2, previewPending: 0, previewReads: 2, previewBytesRead: 300, previewHits: 0 });
    l3.release();
    h.pool.dispose();
  });

  for (const status of ["pending", "deferred", "unavailable"] as const) {
    it("202 " + status + " → 本次合法回退原图一次（A1 原图读取正常完成、不阻塞、不写墓碑、不 reset），并记录该档位键 pending 冷却；其它档位不受影响", async () => {
      const h = makePool({ previewPendingCooldownMs: 500, reuseFreshMs: 0 });
      const which = status === "unavailable" ? 512 : 256;
      h.previewImpl.mockImplementationOnce(async () => { throw pendingErr(status, which); });
      const lease = await h.pool.acquire(previewAcquire({ preferredTier: which }));
      expect(h.previewImpl).toHaveBeenCalledTimes(1);
      expect(h.previewImpl.mock.calls[0][1]).toBe(which); // 请求档位正确（该次由一次性 mock 抛出 202）
      expect(h.fetchImpl).toHaveBeenCalledTimes(1); // 合法回退 A1 原图一次
      expect(h.previewImpl.mock.calls.length).toBe(1);
      expect(lease.representation).toEqual({ kind: "original" });
      expect(lease.blob.size).toBe(100);
      expect(lease.recipe).toBeUndefined();
      expect(h.pool.stats()).toMatchObject({
        blocked: 0, previewFallbacks: 1, previewPending: 1, previewReads: 1, previewBytesRead: 0,
        fullContentReads: 1, contentBytesRead: 100, fullFailures: 0, entries: 1, bytes: 100,
      });
      lease.release();
      // 冷却期间：同档位直接回退原图（不再发预览请求，不再重复计数 previewReads）。
      const l2 = await h.pool.acquire(previewAcquire({ preferredTier: which, forceRefresh: true }));
      expect(l2.representation).toEqual({ kind: "original" });
      expect(h.previewImpl).toHaveBeenCalledTimes(1);
      expect(h.fetchImpl).toHaveBeenCalledTimes(2);
      expect(h.pool.stats()).toMatchObject({ previewFallbacks: 2, previewPending: 1 });
      l2.release();
      // 不同档位是不同预览键：不被该档位的 pending 冷却连带（其自身也返回 202 则独立记录冷却）。
      h.previewImpl.mockImplementationOnce(async () => { throw pendingErr("pending", 1024); });
      const other = await h.pool.acquire(previewAcquire({ preferredTier: 1024 }));
      expect(other.representation).toEqual({ kind: "original" });
      expect(h.previewImpl).toHaveBeenCalledTimes(2);
      expect(h.previewImpl.mock.calls[1][1]).toBe(1024);
      expect(h.pool.stats()).toMatchObject({ previewFallbacks: 3, previewPending: 2, blocked: 0 });
      other.release();
      // 冷却到期后原档位重新发起预览请求。
      h.advance(500);
      // 原图条目仍在缓存中但过期（reuseFreshMs=0）；回退原图会先 verify（A1 规则）再复用。
      h.previewImpl.mockImplementationOnce(async (id, tier) => previewResult(tier as ThumbnailTier, { recipe: "recipe-now", contentVersion: "cv-now" }));
      const ok = await h.pool.acquire(previewAcquire({ preferredTier: which }));
      expect(h.previewImpl).toHaveBeenCalledTimes(3);
      expect(ok.representation).toEqual({ kind: "preview", tier: which, recipe: "recipe-now" });
      // 冷却同时到期（同一时刻设置、同一 500ms）：两个档位键都已不在 pending 统计中。
      expect(h.pool.stats()).toMatchObject({ blocked: 0, previewPending: 0, previewFallbacks: 3, previewReads: 3, previewBytesRead: 300 });
      ok.release();
      h.pool.dispose();
    });
  }

  it("同预览键并发 4 消费者都收到 202 pending：合并为 1 次 fetchPreview，4 个等待者各自合法回退原图；原图读取按 A1 并发合并为 1 次、各自独立租约", async () => {
    const sp = scriptedPreview();
    const origGate = deferred<{ blob: Blob; contentVersion: string }>();
    let origCalls = 0;
    const h = makePool({ fetchPreview: sp.fn, fetchContent: () => { origCalls += 1; return origGate.promise; }, previewPendingCooldownMs: 3000 });
    const waiters = Array.from({ length: 4 }, () => outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 }))));
    await flush();
    expect(sp.fn).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ previewReads: 1, previewCoalescedJoins: 3, inflight: 0, entries: 0 });
    sp.calls[0].d.reject(pendingErr("pending", 512));
    await flush();
    expect(origCalls).toBe(1);
    // coalescedJoins 含两层：预览同键合并 3 次 + 回退后 A1 原图同键合并 3 次（previewCoalescedJoins 只计预览层）。
    expect(h.pool.stats()).toMatchObject({ previewPending: 1, previewFallbacks: 4, blocked: 0, fullContentReads: 1, inflight: 1, coalescedJoins: 6, previewCoalescedJoins: 3 });
    origGate.resolve({ blob: makeBlob(100, "orig-shared"), contentVersion: "cv-orig-shared" });
    const results = await Promise.all(waiters);
    for (const res of results) {
      expect(res.ok).toBe(true);
      const lease = (res as { ok: true; value: BoardImageLease }).value;
      expect(lease.representation).toEqual({ kind: "original" });
      expect(lease.blob.size).toBe(100);
      lease.release();
    }
    expect(new Set(results.map((r) => (r as { ok: true; value: BoardImageLease }).value.blob)).size).toBe(1);
    expect(h.pool.stats()).toMatchObject({ blocked: 0, entries: 1, bytes: 100, references: 0, previewReads: 1, previewCoalescedJoins: 3, previewFallbacks: 4, previewPending: 1, fullContentReads: 1, contentBytesRead: 100, released: 4 });
    h.pool.dispose();
  });

  it("回退原图复用 A1 阻塞：若原图本身已被终态阻塞（例如先发生原图 403），预览路径不触网、直接抛墓碑错误，也不调用 fetchPreview", async () => {
    const sp = scriptedPreview();
    const denied = terminalErr(403, { name: "AttachmentRequestError" });
    let contentCalls = 0;
    const h = makePool({
      fetchPreview: sp.fn,
      fetchContent: async () => { contentCalls += 1; throw denied; },
    });
    // 先让原图路径触发 403 终态阻塞整个附件。
    const first = await outcome(h.pool.acquire(originalAcquire()));
    expect(first.ok).toBe(false);
    expect((first as { ok: false; error: unknown }).error).toBe(denied);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, fullContentReads: 1, fullFailures: 1 });
    const blockedErr = (first as { ok: false; error: unknown }).error;
    // 附件已 blocked：预览请求也不得触网（fetchPreview 与 fetchContent 都不调用）。
    const second = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    expect(second.ok).toBe(false);
    expect((second as { ok: false; error: unknown }).error).toBe(blockedErr);
    expect(sp.fn).not.toHaveBeenCalled();
    expect(contentCalls).toBe(1);
    // 原图路径同样不触网。
    const third = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 256 })));
    expect(third.ok).toBe(false);
    expect(sp.fn).not.toHaveBeenCalled();
    // retryAttachment 清墓碑后预览才可触网；此时若预览返回 202 unavailable → 回退原图一次 →
    // 原图 fetch 仍 403 → 回退结果沿用 A1 终态阻塞语义（整个附件重新 blocked、不重复预览）。
    h.pool.retryAttachment("a1");
    const fourthP = outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    await flush();
    expect(sp.fn).toHaveBeenCalledTimes(1);
    expect(contentCalls).toBe(1); // 预览阶段未触网原图
    sp.calls[0].d.reject(pendingErr("unavailable", 512));
    const fourth = await fourthP;
    expect(fourth.ok).toBe(false);
    expect((fourth as { ok: false; error: unknown }).error).toBe(denied);
    expect(contentCalls).toBe(2);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, previewFallbacks: 1, previewPending: 0, previewReads: 1, fullContentReads: 2, fullFailures: 2 });
    // 再次阻塞后任何预览都不触网。
    const fifth = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    expect(fifth.ok).toBe(false);
    expect(sp.fn).toHaveBeenCalledTimes(1);
    h.pool.dispose();
  });

  it("retryAttachment 清除 pending 冷却（即使无 blocked 墓碑）：冷却期内重试可立即重新尝试预览；不影响其它附件的 pending 冷却", async () => {
    const sp = scriptedPreview();
    const h = makePool({ fetchPreview: sp.fn, reuseFreshMs: 60_000, previewPendingCooldownMs: 3000 });
    // 附件 a1 与 a2 都进入 pending 冷却。
    const p1 = outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a1" })));
    const p2 = outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a2" })));
    await flush();
    expect(sp.calls).toHaveLength(2);
    sp.calls[0].d.reject(pendingErr("pending", 512));
    sp.calls[1].d.reject(pendingErr("deferred", 512));
    await Promise.all([p1, p2]);
    expect(h.pool.stats()).toMatchObject({ previewPending: 2, previewFallbacks: 2, blocked: 0 });
    const recovered: string[] = [];
    h.pool.subscribeRecovered((e) => recovered.push(e.attachmentId));
    const events = collectEvents(h.pool);
    // 仅 retryAttachment 有墓碑时才广播 recovered；这里只清 pending 冷却。
    h.pool.retryAttachment("a1");
    expect(recovered).toEqual([]);
    expect(events).toEqual([]);
    expect(h.pool.stats()).toMatchObject({ previewPending: 1, blocked: 0 });
    // a1 下一次请求立即重新尝试预览（不等待冷却）；a2 仍在冷却直接回退原图不触网。
    const a1P = h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a1" }));
    await flush();
    expect(sp.fn).toHaveBeenCalledTimes(3);
    expect(sp.calls[2].attachmentId).toBe("a1");
    expect(sp.calls[2].tier).toBe(512);
    sp.calls[2].d.resolve(previewResult(512, { recipe: "recipe-after-retry", contentVersion: "cv-after-retry" }));
    const a1 = await a1P;
    expect(a1.representation).toEqual({ kind: "preview", tier: 512, recipe: "recipe-after-retry" });
    expect(a1.previewWidth).toBe(512);
    a1.release();
    const a2 = await h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a2" }));
    expect(a2.representation).toEqual({ kind: "original" });
    expect(sp.fn).toHaveBeenCalledTimes(3);
    a2.release();
    h.pool.dispose();
  });

  it("网络错误 / 5xx / 200 元数据无效（缺元数据、空 Blob、档位不符）等非终态失败：保守回退原图一次 + 记录 pending 冷却，不写 blocked 墓碑", async () => {
    const variants: Array<{ label: string; fail: () => Promise<AttachmentImagePreview> }> = [
      { label: "网络错误", fail: async () => { throw new TypeError("Failed to fetch"); } },
      { label: "503", fail: async () => { throw terminalErr(503, { name: "AttachmentRequestError" }); } },
      { label: "500", fail: async () => { throw terminalErr(500, { name: "AttachmentRequestError" }); } },
      { label: "200 返回非对象", fail: async () => null as unknown as AttachmentImagePreview },
      { label: "200 空 Blob", fail: async () => previewResult(512, { blob: makeBlob(0) }) },
      { label: "200 contentVersion 缺失", fail: async () => previewResult(512, { contentVersion: "" }) },
      { label: "200 recipe 缺失", fail: async () => previewResult(512, { recipe: "" }) },
      { label: "200 tier 与请求不一致", fail: async () => previewResult(1024) },
      { label: "200 非法 tier(300)", fail: async () => previewResult(512, { tier: 300 }) },
      { label: "200 originalWidth 非正", fail: async () => previewResult(512, { originalWidth: 0 }) },
      { label: "200 previewHeight NaN", fail: async () => previewResult(512, { previewHeight: Number.NaN }) },
      { label: "200 blob 非 Blob", fail: async () => previewResult(512, { blob: { size: 10 } as unknown as Blob }) },
    ];
    for (const v of variants) {
      const h = makePool({ previewPendingCooldownMs: 3000, reuseFreshMs: 0 });
      h.previewImpl.mockImplementationOnce(v.fail);
      const lease = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
      expect(lease.representation, v.label).toEqual({ kind: "original" });
      expect(lease.blob.size, v.label).toBe(100);
      expect(h.pool.stats(), v.label).toMatchObject({ blocked: 0, previewFallbacks: 1, previewPending: 1, previewReads: 1, previewBytesRead: 0, fullContentReads: 1, fullFailures: 0 });
      lease.release();
      // 冷却内再请求：不重复撞预览失败，直接原图。
      const again = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
      expect(again.representation, v.label).toEqual({ kind: "original" });
      expect(h.previewImpl, v.label).toHaveBeenCalledTimes(1);
      again.release();
      h.pool.dispose();
    }
  });

  it("previewPendingCooldownMs=0：不保留 pending 冷却（stats.previewPending 恒 0），但本次仍合法回退原图", async () => {
    const h = makePool({ previewPendingCooldownMs: 0 });
    h.previewImpl.mockImplementationOnce(async () => { throw pendingErr("pending", 512); });
    const first = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(first.representation).toEqual({ kind: "original" });
    expect(h.pool.stats()).toMatchObject({ previewPending: 0, previewFallbacks: 1, previewReads: 1 });
    first.release();
    // 无冷却 → 下次立即再试预览，这次成功。
    const second = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(h.previewImpl).toHaveBeenCalledTimes(2);
    expect(second.representation).toMatchObject({ kind: "preview", tier: 512 });
    expect(h.pool.stats()).toMatchObject({ previewPending: 0, previewFallbacks: 1, previewReads: 2, previewBytesRead: 300 });
    second.release();
    h.pool.dispose();
  });
});

// ===========================================================================
// 4. 终态拒绝：绝不回退原图、阻塞整个附件
// ===========================================================================

describe("Phase 4A2 资源池 — 预览终态 401/403/404/409 绝不回退原图、阻塞整附件", () => {
  for (const [status, reason] of [[401, "auth"], [403, "auth"], [404, "missing"], [409, "missing"]] as Array<[number, string]>) {
    it("预览 " + status + " → 原错误拒绝等待者、不回退原图（零 fetchContent）、blocked+1、失效既有原图与全部预览租约/条目、只广播一次附件级事件 reason=" + reason + "；后续 acquire 与预览全部不触网", async () => {
      const h = makePool({ reuseFreshMs: 60_000 });
      // 先建立原图与两个预览档位的合法条目并持有活跃租约。
      const orig = await h.pool.acquire(originalAcquire());
      const p256 = await h.pool.acquire(previewAcquire({ preferredTier: 256 }));
      const p1024 = await h.pool.acquire(previewAcquire({ preferredTier: 1024 }));
      expect(h.pool.stats()).toMatchObject({ entries: 3, references: 3, bytes: 700 });
      const reasons: Record<string, string[]> = { orig: [], p256: [], p1024: [] };
      orig.subscribeInvalidated((r) => reasons.orig.push(r));
      p256.subscribeInvalidated((r) => reasons.p256.push(r));
      p1024.subscribeInvalidated((r) => reasons.p1024.push(r));
      const events = collectEvents(h.pool);
      // 新档位 512 的预览请求收到终态拒绝。
      const err = terminalErr(status, { name: "AttachmentRequestError", message: "preview denied " + status });
      h.previewImpl.mockImplementationOnce(async () => { throw err; });
      const res = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
      expect(res.ok).toBe(false);
      expect((res as { ok: false; error: unknown }).error).toBe(err); // 原错误透传，不包装成原图回退/成功
      expect(h.fetchImpl).toHaveBeenCalledTimes(1); // 仅此前 orig 的读取；本次绝不回退原图
      expect(h.previewImpl).toHaveBeenCalledTimes(3); // 256 / 1024 / 512 各一次，无重试
      expect(h.pool.stats()).toMatchObject({ blocked: 1, entries: 0, bytes: 0, previewFallbacks: 0, previewPending: 0, previewReads: 3, previewBytesRead: 600, fullContentReads: 1 });
      // 活跃租约全部失效，旧 Blob 仍可读直到释放。
      for (const l of [orig, p256, p1024]) expect(l.invalidated).toBe(true);
      expect(reasons).toEqual({ orig: [reason], p256: [reason], p1024: [reason] });
      expect(events).toEqual([{ attachmentId: "a1", reason, target: "attachment" }]);
      expect(orig.blob.size).toBe(100);
      expect(p256.representation).toMatchObject({ kind: "preview", tier: 256 });
      // 已 blocked：任何档位/原图/详情请求都不再触网，直接抛同一墓碑错误。
      const blockedErr = (res as { ok: false; error: unknown }).error;
      const before = { f: h.fetchImpl.mock.calls.length, p: h.previewImpl.mock.calls.length };
      for (const opts of [previewAcquire({ preferredTier: 512 }), previewAcquire({ preferredTier: 64 }), originalAcquire(), previewAcquire({ purpose: "detail", preferredTier: 512 })]) {
        const r = await outcome(h.pool.acquire(opts));
        expect(r.ok).toBe(false);
        expect((r as { ok: false; error: unknown }).error).toBe(blockedErr);
      }
      expect(h.fetchImpl.mock.calls.length).toBe(before.f);
      expect(h.previewImpl.mock.calls.length).toBe(before.p);
      // 显式重试清墓碑后恢复：原图与预览可重新获取（预览先成功，走后不再回退）。
      orig.release(); p256.release(); p1024.release();
      h.pool.retryAttachment("a1");
      expect(h.pool.stats()).toMatchObject({ blocked: 0 });
      const recoveredLease = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
      expect(recoveredLease.representation).toMatchObject({ kind: "preview", tier: 512 });
      expect(h.fetchImpl).toHaveBeenCalledTimes(1); // 重试成功后走预览，无需再读原图
      recoveredLease.release();
      expect(h.pool.stats()).toMatchObject({ blocked: 0, entries: 1, bytes: 300, previewFallbacks: 0 });
      h.pool.dispose();
    });
  }

  it("预览 409 pending_approval：不回退原图、不重复请求审批（fetchPreview 仅 1 次）、阻塞 reason=approval", async () => {
    const h = makePool();
    const events = collectEvents(h.pool);
    const err = Object.assign(new Error("打开附件需要你批准后才能继续"), { status: 409, code: "pending_approval", name: "AttachmentRequestError" });
    h.previewImpl.mockImplementationOnce(async () => { throw err; });
    const res = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    expect(res.ok).toBe(false);
    expect((res as { ok: false; error: unknown }).error).toBe(err);
    expect(h.fetchImpl).not.toHaveBeenCalled();
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, previewFallbacks: 0 });
    expect(events).toEqual([{ attachmentId: "a1", reason: "approval", target: "attachment" }]);
    const again = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 })));
    expect(again.ok).toBe(false);
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    h.pool.dispose();
  });

  it("预览终态只影响目标附件：另一附件的原图与预览条目、租约与后续请求不受影响", async () => {
    const h = makePool({ reuseFreshMs: 60_000 });
    const otherPreview = await h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a2" }));
    const otherOrig = await h.pool.acquire(originalAcquire({}, { attachmentId: "a2" }));
    h.previewImpl.mockImplementationOnce(async () => { throw terminalErr(403, { name: "AttachmentRequestError" }); });
    const res = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a1" })));
    expect(res.ok).toBe(false);
    expect(otherPreview.invalidated).toBe(false);
    expect(otherOrig.invalidated).toBe(false);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, entries: 2, bytes: 400, references: 2 });
    otherOrig.release();
    otherPreview.release();
    const again = await h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a2" }));
    expect(again.representation).toMatchObject({ kind: "preview", tier: 512 });
    again.release();
    expect(h.previewImpl).toHaveBeenCalledTimes(2);
    h.pool.dispose();
  });
});

// ===========================================================================
// 5. 预算共享、LRU、活跃保护、sizeLimit 与真实统计
// ===========================================================================

describe("Phase 4A2 资源池 — 预览与原图共享预算 / LRU / 活跃保护 / 真实统计", () => {
  it("默认预算 64 MiB / 128 条与原图共享；预算字段不含 preview 单独预算", async () => {
    expect(BOARD_IMAGE_SOURCE_BUDGET).toBe(64 * 1024 * 1024);
    expect(BOARD_IMAGE_SOURCE_MAX_ENTRIES).toBe(128);
    const h = makePool({ reuseFreshMs: 60_000 });
    const orig = await h.pool.acquire(originalAcquire());
    const prev = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    orig.release(); prev.release();
    expect(h.pool.stats()).toMatchObject({
      entries: 2, bytes: 400, previewReads: 1, previewBytesRead: 300, fullContentReads: 1, contentBytesRead: 100,
      previewHits: 0, previewCoalescedJoins: 0, previewFallbacks: 0, previewPending: 0,
    });
    h.pool.dispose();
  });

  it("共享 64MiB 预算：200 字节原图 + 300 字节预览，budgetBytes=500 时两者共存；再加入 350 字节预览超预算 → 淘汰最久未用的原图（LRU），预览条目保留", async () => {
    let t = 1000;
    const h = makePool({ budgetBytes: 500, maxEntries: 128, now: () => t, reuseFreshMs: 60_000 });
    // 原图 200 字节（覆盖默认 fetch 的 100 字节）
    h.fetchImpl.mockImplementationOnce(async () => ({ blob: makeBlob(200, "orig-200"), contentVersion: "cv-orig-200" }));
    const orig = await h.pool.acquire(originalAcquire());
    orig.release();
    t += 10;
    // 预览 300 字节
    h.previewImpl.mockImplementationOnce(async () => previewResult(512, { blob: makeBlob(300, "prev-300"), contentVersion: "cv-prev-300" }));
    const p512 = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    p512.release();
    expect(h.pool.stats()).toMatchObject({ entries: 2, bytes: 500, evictions: 0, overBudget: false, previewReads: 1, previewBytesRead: 300, fullContentReads: 1, contentBytesRead: 200 });
    t += 10;
    // 预览 128 档 350 字节 → 总 850 > 500 → 按 LRU 淘汰未持有的旧条目（原图、再 512 预览），活跃的新条目保留。
    h.previewImpl.mockImplementationOnce(async () => previewResult(128, { blob: makeBlob(350, "prev-350"), contentVersion: "cv-prev-350" }));
    // 进入 p128 读取：原图 200 与 512 预览 300 均无消费者（按 LRU 先淘汰原图，仍 650 > 500，再淘汰 512 预览），
    // 新来的 350 字节 128 预览被活跃租约保护而保留 → 最终 1 条 350 字节，不超预算。
    const p128 = await h.pool.acquire(previewAcquire({ preferredTier: 128 }));
    p128.release();
    const s = h.pool.stats();
    expect(s).toMatchObject({ entries: 1, bytes: 350, evictions: 2, invalidations: 2, overBudget: false, overBudgetEvents: 0, previewReads: 2, previewBytesRead: 650, fullContentReads: 1, contentBytesRead: 200 });
    expect(s.activeBytes).toBe(0);
    expect(p128.invalidated).toBe(false);
    // 被淘汰的原图与 512 预览都不会再复用（不返回旧字节）：重新请求触发真读取；128 条目仍在且新鲜命中。
    const hit128 = await h.pool.acquire(previewAcquire({ preferredTier: 128 }));
    expect(hit128.representation).toMatchObject({ kind: "preview", tier: 128 });
    expect(h.previewImpl).toHaveBeenCalledTimes(2);
    hit128.release();
    // 512 预览已被 LRU 淘汰 → 重新取预览（350 + 300 = 650 > 500；先淘汰 128 的 350 → 300 剩余，符合预算）。
    const miss512 = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(miss512.representation).toMatchObject({ kind: "preview", tier: 512 });
    expect(h.previewImpl).toHaveBeenCalledTimes(3);
    miss512.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 300, evictions: 3, previewReads: 3, previewBytesRead: 950, previewHits: 1, hits: 1 });
    // 原图条目已被淘汰 → 再要原图需重新读取（A1 fetch），默认 fetch 返回 100 字节；加入后 300+100=400 <= 500，
    // 与被 LRU 保留的 512 预览（300）共存；新原图条目被活跃租约保护不淘汰。
    const orig2 = await h.pool.acquire(originalAcquire());
    expect(h.fetchImpl).toHaveBeenCalledTimes(2);
    expect(orig2.representation).toEqual({ kind: "original" });
    expect(orig2.blob.size).toBe(100);
    expect(orig2.blob).not.toBe(orig.blob);
    orig2.release();
    expect(h.pool.stats()).toMatchObject({ entries: 2, bytes: 400, evictions: 3, overBudget: false, fullContentReads: 2, contentBytesRead: 300, previewReads: 3, previewHits: 1, hits: 1 });
    // 512 预览条目仍可新鲜命中（未被后续原图读取误删）。
    const hit512Again = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(hit512Again.blob).toBe(miss512.blob);
    expect(h.previewImpl).toHaveBeenCalledTimes(3);
    expect(h.pool.stats()).toMatchObject({ previewHits: 2 });
    hit512Again.release();
    h.pool.dispose();
  });

  it("活跃保护：超出预算时正在使用的原图与预览既不提前释放也保持合法可读；真实记录 activeBytes/activeEntries/overBudgetPeakActiveBytes；释放后 trim 才淘汰", async () => {
    let t = 1000;
    const h = makePool({ budgetBytes: 500, maxEntries: 128, now: () => t, reuseFreshMs: 60_000 });
    h.fetchImpl.mockImplementationOnce(async () => ({ blob: makeBlob(200, "orig-active"), contentVersion: "cv-orig-active" }));
    h.previewImpl.mockImplementationOnce(async () => previewResult(512, { blob: makeBlob(300, "prev-active"), contentVersion: "cv-prev-active" }));
    const orig = await h.pool.acquire(originalAcquire());
    t += 10;
    const prev = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    t += 10;
    // 第三个预览 350 字节：总 850 > 500，但原图与 512 预览都活跃，唯一未持有的候选只有新条目本身（带租约）→ 无法淘汰。
    h.previewImpl.mockImplementationOnce(async () => previewResult(128, { blob: makeBlob(350, "prev-128"), contentVersion: "cv-prev-128" }));
    const p128 = await h.pool.acquire(previewAcquire({ preferredTier: 128 }));
    expect(orig.invalidated).toBe(false);
    expect(prev.invalidated).toBe(false);
    expect(p128.invalidated).toBe(false);
    const s1 = h.pool.stats();
    expect(s1).toMatchObject({ entries: 3, bytes: 850, references: 3, activeEntries: 3, activeBytes: 850, evictions: 0, overBudget: true, overBudgetEvents: 1, overBudgetPeakActiveBytes: 850, previewReads: 2, previewBytesRead: 650 });
    expect(orig.blob.size).toBe(200);
    expect(prev.blob.size).toBe(300);
    expect(p128.blob.size).toBe(350);
    // 释放最早的原图：总占用 650 仍 > 500，可淘汰已无消费者的原图（200）→ 650 <= 500 仍超，但 512 预览与 128 预览都仍被消费者持有，不得提前释放。
    orig.release();
    expect(h.pool.stats()).toMatchObject({ entries: 2, bytes: 650, evictions: 1, activeEntries: 2, activeBytes: 650, overBudget: true, previewReads: 2 });
    expect(prev.invalidated).toBe(false);
    expect(p128.invalidated).toBe(false);
    expect(prev.blob.size).toBe(300);
    // 释放 512 预览后：只剩 128 预览 350 活跃 → 不再超预算。
    prev.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 350, evictions: 2, activeEntries: 1, activeBytes: 350, overBudget: false });
    expect(p128.invalidated).toBe(false);
    expect(p128.blob.size).toBe(350);
    p128.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 350, references: 0, activeEntries: 0, activeBytes: 0, overBudget: false, evictions: 2, released: 3 });
    h.pool.dispose();
  });

  it("maxEntries 与原图共享：maxEntries=3 时原图+预览合计超条数 → 淘汰最久未用的未持有条目，不按表示类型误删", async () => {
    let t = 1000;
    const h = makePool({ maxEntries: 3, now: () => t, reuseFreshMs: 60_000 });
    const orig = await h.pool.acquire(originalAcquire());
    orig.release();
    t += 1;
    const l64 = await h.pool.acquire(previewAcquire({ preferredTier: 64 })); l64.release(); t += 1;
    const l128 = await h.pool.acquire(previewAcquire({ preferredTier: 128 })); l128.release(); t += 1;
    expect(h.pool.stats()).toMatchObject({ entries: 3, evictions: 0, overBudget: false });
    // 第 4 条 → 淘汰最久未用（原图）。
    const l256 = await h.pool.acquire(previewAcquire({ preferredTier: 256 })); l256.release();
    expect(h.pool.stats()).toMatchObject({ entries: 3, evictions: 1, overBudget: false, previewHits: 0 });
    // 64 / 128 / 256 三档预览项仍可新鲜命中，原图需要重新读取。
    for (const tier of [64, 128, 256] as ThumbnailTier[]) {
      const l = await h.pool.acquire(previewAcquire({ preferredTier: tier }));
      expect(l.representation).toMatchObject({ kind: "preview", tier });
      l.release();
      t += 1;
    }
    expect(h.previewImpl).toHaveBeenCalledTimes(3);
    expect(h.pool.stats()).toMatchObject({ entries: 3, previewHits: 3, hits: 3, evictions: 1 });
    const origAgain = await h.pool.acquire(originalAcquire());
    expect(h.fetchImpl).toHaveBeenCalledTimes(2);
    origAgain.release();
    h.pool.dispose();
  });

  it("maxEntries=0：不保留任何条目（shared blobs 仍被并发等待者共享）；预算以真实 Blob 统计；后续每次重新取预览", async () => {
    const sp = scriptedPreview();
    const h = makePool({ maxEntries: 0, fetchPreview: sp.fn, reuseFreshMs: 60_000 });
    const p1 = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    const p2 = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    await flush();
    expect(sp.fn).toHaveBeenCalledTimes(1);
    expect(sp.calls[0].tier).toBe(512);
    expect(h.pool.stats()).toMatchObject({ previewReads: 1, previewCoalescedJoins: 1, coalescedJoins: 1 });
    const blob = makeBlob(300, "transient-prev");
    sp.calls[0].d.resolve(previewResult(512, { blob, recipe: "recipe-v1-t512", contentVersion: "cv-prev-transient" }));
    const [l1, l2] = await Promise.all([p1, p2]);
    expect(l1.blob).toBe(blob);
    expect(l1.blob).toBe(l2.blob);
    expect(l1.representation).toEqual({ kind: "preview", tier: 512, recipe: "recipe-v1-t512" });
    expect(l1.previewWidth).toBe(512);
    expect(l1.originalBytes).toBe(24_000_000);
    expect(l1.blob.size).toBe(300);
    // 不驻留缓存（entries=0/bytes=0），但仍被消费者持有的瞬时资源如实计入 active/预算。
    expect(h.pool.stats()).toMatchObject({ entries: 0, bytes: 0, references: 2, activeEntries: 1, activeBytes: 300, previewReads: 1, previewBytesRead: 300, previewCoalescedJoins: 1, previewFallbacks: 0, overBudget: false });
    l1.release();
    expect(h.pool.stats()).toMatchObject({ entries: 0, bytes: 0, references: 1, activeEntries: 1, activeBytes: 300 });
    l2.release();
    expect(h.pool.stats()).toMatchObject({ entries: 0, bytes: 0, references: 0, activeEntries: 0, activeBytes: 0, released: 2 });
    // 不保留 → 下次重新取预览（新内容版本/新 recipe）。
    const l3P = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    await flush();
    expect(sp.fn).toHaveBeenCalledTimes(2);
    const blob3 = makeBlob(300, "transient-prev-2");
    sp.calls[1].d.resolve(previewResult(512, { blob: blob3, recipe: "recipe-v2-t512", contentVersion: "cv-prev-transient-2" }));
    const l3 = await l3P;
    expect(l3.blob).toBe(blob3);
    expect(l3.blob).not.toBe(l1.blob);
    expect(l3.recipe).toBe("recipe-v2-t512");
    expect(l3.representation).toEqual({ kind: "preview", tier: 512, recipe: "recipe-v2-t512" });
    l3.release();
    expect(h.pool.stats()).toMatchObject({ entries: 0, bytes: 0, references: 0, activeEntries: 0, activeBytes: 0, previewReads: 2, previewBytesRead: 600 });
    h.pool.dispose();
  });

  it("无 contentVersion 的预览 200 响应：是非法/不完整元数据（非终态失败，不 reset、不阻塞），本次保守回退原图一次并记该键 pending 冷却", async () => {
    const h = makePool({ reuseFreshMs: 60_000 });
    h.previewImpl.mockImplementationOnce(async () => previewResult(512, { contentVersion: "", recipe: "recipe-v1" }));
    const lease = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(lease.representation).toEqual({ kind: "original" });
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    expect(h.fetchImpl).toHaveBeenCalledTimes(1);
    // 回退原图本身合法并正常驻留（100 字节）；预览未驻留、不计预览字节。
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 100, references: 1, activeEntries: 1, activeBytes: 100, previewReads: 1, previewBytesRead: 0, previewFallbacks: 1, previewPending: 1, blocked: 0, fullContentReads: 1, contentBytesRead: 100 });
    lease.release();
    // 冷却期间再请求不触网（直接回退原图）。
    const during = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(during.representation).toEqual({ kind: "original" });
    expect(h.previewImpl).toHaveBeenCalledTimes(1);
    during.release();
    // 冷却后预览成功可正常复用（仅 contentVersion 非空才驻留）。
    h.advance(3000);
    const prev = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(prev.representation).toMatchObject({ kind: "preview", tier: 512 });
    expect(h.previewImpl).toHaveBeenCalledTimes(2);
    expect(h.pool.stats()).toMatchObject({ entries: 2, bytes: 400, previewReads: 2, previewBytesRead: 300, previewPending: 0, previewFallbacks: 2 });
    prev.release();
    h.pool.dispose();
  });

  it("预览等待者与同键并发加入者 sequential 释放：后加入者共享同一预览条目；active/bytes 真实反映", async () => {
    const sp = scriptedPreview();
    const h = makePool({ fetchPreview: sp.fn, reuseFreshMs: 60_000 });
    const p1 = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    await flush();
    const p2 = h.pool.acquire(previewAcquire({ preferredTier: 512 })); // 加入在途预览
    await flush();
    const p3 = h.pool.acquire(previewAcquire({ preferredTier: 512 })); // 仍加入在途预览
    await flush();
    expect(sp.fn).toHaveBeenCalledTimes(1);
    expect(h.pool.stats()).toMatchObject({ previewCoalescedJoins: 2, coalescedJoins: 2, previewReads: 1 });
    sp.calls[0].d.resolve(previewResult(512, { blob: makeBlob(300, "joined"), contentVersion: "cv-joined" }));
    const [a, b, c] = await Promise.all([p1, p2, p3]);
    expect(a.blob).toBe(b.blob);
    expect(b.blob).toBe(c.blob);
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 300, references: 3, activeEntries: 1, activeBytes: 300 });
    c.release(); b.release(); a.release();
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 300, references: 0, activeEntries: 0, activeBytes: 0, released: 3 });
    h.pool.dispose();
  });

  it("单消费者 sizeLimitBytes：预览租约按真实预览 Blob 字节判限（即使 originalBytes 更大也不误拒），超限抛 BoardImagePreviewSizeLimitError（BoardImageSizeLimitError 子类）且不驻留", async () => {
    // 预览 Blob 300 字节，但 originalBytes=24,000,000：sizeLimit=1000 应允许预览租约。
    const h = makePool({ reuseFreshMs: 0 });
    const ok = await h.pool.acquire(previewAcquire({ preferredTier: 512, sizeLimitBytes: 1000 }));
    expect(ok.representation).toMatchObject({ kind: "preview", tier: 512 });
    expect(ok.originalBytes).toBe(24_000_000);
    ok.release();
    // sizeLimit=299：预览 300 字节超限 → 拒绝且不保留。
    h.advance(10);
    const res = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 256, sizeLimitBytes: 299 })));
    expect(res.ok).toBe(false);
    const err = (res as { ok: false; error: unknown }).error;
    expect(err).toBeInstanceOf(BoardImageSizeLimitError);
    expect(err).toBeInstanceOf(BoardImagePreviewSizeLimitError);
    expect((err as BoardImageSizeLimitError).bytes).toBe(300);
    expect((err as BoardImageSizeLimitError).limit).toBe(299);
    expect((err as BoardImageSizeLimitError).code).toBe("size_limit");
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 300, previewReads: 2, previewBytesRead: 600, fullContentReads: 0 });
    h.pool.dispose();
  });

  it("缓存命中同样遵守消费者 sizeLimitBytes：超限的预览命中被拒绝、不发租约、不删除条目；恰好等于允许", async () => {
    const h = makePool({ reuseFreshMs: 60_000 });
    const first = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    first.release();
    const rejected = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512, sizeLimitBytes: 299 })));
    expect(rejected.ok).toBe(false);
    const err = (rejected as { ok: false; error: unknown }).error;
    expect(err).toBeInstanceOf(BoardImagePreviewSizeLimitError);
    expect((err as BoardImageSizeLimitError).bytes).toBe(300);
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: 300, references: 0, previewHits: 0, previewReads: 1 });
    // 恰好等于 300：允许命中。
    const exact = await h.pool.acquire(previewAcquire({ preferredTier: 512, sizeLimitBytes: 300 }));
    expect(exact.bytes).toBe(300);
    expect(h.pool.stats()).toMatchObject({ previewHits: 1, hits: 1, references: 1 });
    exact.release();
    // 原图路径 sizeLimit 仍按原图 Blob 字节（100）判限，并保持 A1 超限类型（非预览子类）。
    const origRes = await outcome(h.pool.acquire(originalAcquire({ sizeLimitBytes: 50 })));
    expect(origRes.ok).toBe(false);
    expect((origRes as { ok: false; error: unknown }).error).toBeInstanceOf(BoardImageSizeLimitError);
    expect((origRes as { ok: false; error: unknown }).error).not.toBeInstanceOf(BoardImagePreviewSizeLimitError);
    const orig = await h.pool.acquire(originalAcquire({ sizeLimitBytes: 200 }));
    expect(orig.representation).toEqual({ kind: "original" });
    expect(orig.bytes).toBe(100);
    expect(orig.recipe).toBeUndefined();
    orig.release();
    h.pool.dispose();
  });
});

// ===========================================================================
// 6. 失效隔离：invalidateAttachment / invalidateBoard / retry
// ===========================================================================

describe("Phase 4A2 资源池 — invalidateAttachment 清全部表示、普通 LRU 不误删、整板/范围失效", () => {
  it("invalidateAttachment('changed', block:false)：清目标附件的原图+全部预览档位+在途+pending 冷却；所有活跃租约标记 changed；广播一次 attachment 事件；其它附件的原图与预览不受影响", async () => {
    const h = makePool({ reuseFreshMs: 60_000 });
    const events = collectEvents(h.pool);
    // 目标附件 a1：原图 + 两个预览档位（活跃租约）；另一附件 a2：原图 + 预览（活跃租约）。
    const orig = await h.pool.acquire(originalAcquire());
    const p64 = await h.pool.acquire(previewAcquire({ preferredTier: 64 }));
    const p512 = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    const otherOrig = await h.pool.acquire(originalAcquire({}, { attachmentId: "a2" }));
    const otherPrev = await h.pool.acquire(previewAcquire({ preferredTier: 256 }, { attachmentId: "a2" }));
    // 字节：原图 a1 100 + 预览 a1 (64:300, 512:300) + 原图 a2 100 + 预览 a2 256:300 = 1100（均为真实 Blob.size，非 originalBytes）。
    expect(h.pool.stats()).toMatchObject({ entries: 5, bytes: 1100, references: 5, activeEntries: 5, activeBytes: 1100, previewReads: 3, previewBytesRead: 900, fullContentReads: 2, contentBytesRead: 200 });
    const reasons: Record<string, string[]> = { orig: [], p64: [], p512: [], otherOrig: [], otherPrev: [] };
    orig.subscribeInvalidated((r) => reasons.orig.push(r));
    p64.subscribeInvalidated((r) => reasons.p64.push(r));
    p512.subscribeInvalidated((r) => reasons.p512.push(r));
    otherOrig.subscribeInvalidated((r) => reasons.otherOrig.push(r));
    otherPrev.subscribeInvalidated((r) => reasons.otherPrev.push(r));
    // 让 a1 的另一个档位（1024）处于读取中（候选验证在途被取消）。
    const sp = scriptedPreview();
    // 用现有 pool 无法替换 fetchPreview，因此新建独立 harness 验证在途取消（见下一用例）；这里先验证已驻留与 pending。
    // 注入一条 a1 的 pending 冷却（用新池不必要；此测试用 a2 与 a1 的冷却对照见专门测试）。
    h.pool.invalidateAttachment("a1", { reason: "changed", block: false });
    expect(events).toEqual([{ attachmentId: "a1", reason: "changed", target: "attachment" }]);
    for (const l of [orig, p64, p512]) expect(l.invalidated).toBe(true);
    for (const l of [otherOrig, otherPrev]) expect(l.invalidated).toBe(false);
    expect(reasons).toEqual({ orig: ["changed"], p64: ["changed"], p512: ["changed"], otherOrig: [], otherPrev: [] });
    expect(h.pool.stats()).toMatchObject({ blocked: 0, entries: 2, bytes: 400, references: 2, invalidations: 3, previewPending: 0, previewFallbacks: 0 });
    // 旧租约仍可读旧内容直到释放，但不再计 active。
    expect(orig.blob.size).toBe(100);
    expect(p512.representation).toMatchObject({ kind: "preview", tier: 512 });
    orig.release(); p64.release(); p512.release();
    expect(h.pool.stats()).toMatchObject({ entries: 2, references: 2, released: 3, activeEntries: 2, activeBytes: 400 });
    // 目标附件重新 acquire 不返回旧内容：原图触发真实读取，预览也重新取源。
    h.advance(10);
    // 原有 2 次原图读取（a1、a2）+ 本次 a1 重取 = 3。
    const newOrig = await h.pool.acquire(originalAcquire());
    expect(newOrig.invalidated).toBe(false);
    expect(newOrig.blob).not.toBe(orig.blob);
    expect(h.fetchImpl).toHaveBeenCalledTimes(3);
    newOrig.release();
    h.advance(10);
    const newPrev = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(newPrev.invalidated).toBe(false);
    expect(newPrev.blob).not.toBe(p512.blob);
    // a2 的 256 + a1 的 64/512（初始 3 次）+ invalidate 后 a1 重取 1 次 = 4。
    expect(h.previewImpl).toHaveBeenCalledTimes(4);
    newPrev.release();
    // 另一附件仍可新鲜复用（无额外读取/取源）。
    const otherAgain = await h.pool.acquire(previewAcquire({ preferredTier: 256 }, { attachmentId: "a2" }));
    expect(otherAgain.blob).toBe(otherPrev.blob);
    expect(h.previewImpl.mock.calls.length).toBe(4);
    otherAgain.release();
    otherOrig.release(); otherPrev.release();
    // a1 新原图 + a1 新预览 + a2 原图 + a2 预览 = 4 条；a2 仍可新鲜复用，不额外触发取源。
    expect(h.pool.stats()).toMatchObject({ entries: 4, blocked: 0, previewFallbacks: 0, previewReads: 4 });
    h.pool.dispose();
  });

  it("invalidateAttachment 取消该附件的预览在途读取（abort signal、等待者 scope 错误、不写回迟到结果）；其它附件的在途预览继续并成功；同附件的原图在途亦取消", async () => {
    const sp = scriptedPreview();
    const origGates: Array<{ id: string; signal: AbortSignal; d: Deferred<{ blob: Blob; contentVersion: string }> }> = [];
    const h = makePool({
      fetchPreview: sp.fn,
      fetchContent: (id, opts) => { const d = deferred<{ blob: Blob; contentVersion: string }>(); origGates.push({ id, signal: opts.signal, d }); return d.promise; },
      reuseFreshMs: 0,
    });
    const a1OrigP = outcome(h.pool.acquire(originalAcquire({}, { attachmentId: "a1" })));
    const a1PrevP = outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a1" })));
    const a2PrevP = outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a2" })));
    const a2OrigP = outcome(h.pool.acquire(originalAcquire({}, { attachmentId: "a2" })));
    await flush();
    expect(sp.calls).toHaveLength(2);
    expect(origGates).toHaveLength(2);
    const a1PrevCall = sp.calls.find((c) => c.attachmentId === "a1")!;
    const a2PrevCall = sp.calls.find((c) => c.attachmentId === "a2")!;
    const a1OrigGate = origGates.find((c) => c.id === "a1")!;
    const a2OrigGate = origGates.find((c) => c.id === "a2")!;
    h.pool.invalidateAttachment("a1", { reason: "changed" });
    expect(a1PrevCall.signal.aborted).toBe(true);
    expect(a1OrigGate.signal.aborted).toBe(true);
    expect(a2PrevCall.signal.aborted).toBe(false);
    expect(a2OrigGate.signal.aborted).toBe(false);
    const [r1p, r1o] = await Promise.all([a1PrevP, a1OrigP]);
    expect(r1p.ok).toBe(false);
    expect(r1o.ok).toBe(false);
    expect((r1p as { ok: false; error: unknown }).error).toBeInstanceOf(BoardImagePoolError);
    // 迟到成功：a1 的预览/原图底层 Promise 随后才 resolve → 必须丢弃（不发布条目、不发放租约给已结算等待者）。
    a1PrevCall.d.resolve(previewResult(512, { contentVersion: "cv-late-a1" }));
    a1OrigGate.d.resolve({ blob: makeBlob(100, "late-a1"), contentVersion: "cv-late-a1" });
    await flush();
    expect(h.pool.stats()).toMatchObject({ staleDiscarded: 2, previewReads: 2, entries: 0, bytes: 0, blocked: 0, previewPending: 0 });
    // a2 正常完成并驻留。
    a2PrevCall.d.resolve(previewResult(512, { contentVersion: "cv-a2-prev", recipe: "r-a2" }));
    a2OrigGate.d.resolve({ blob: makeBlob(100, "orig-a2"), contentVersion: "cv-a2-orig" });
    const r2p = await a2PrevP; const r2o = await a2OrigP;
    expect(r2p.ok).toBe(true); expect(r2o.ok).toBe(true);
    const lease2p = (r2p as { ok: true; value: BoardImageLease }).value;
    const lease2o = (r2o as { ok: true; value: BoardImageLease }).value;
    expect(lease2p.representation).toMatchObject({ kind: "preview", tier: 512 });
    expect(lease2o.representation).toEqual({ kind: "original" });
    expect(h.pool.stats()).toMatchObject({ entries: 2, bytes: 400, references: 2, blocked: 0 });
    lease2p.release(); lease2o.release();
    h.pool.dispose();
  });

  it("invalidateAttachment(block:true, reason:'deleted')：清目标附件全部表示并写墓碑；另一附件不受影响；后续目标附件的原图/预览/详情/旧档位都不触网并抛墓碑错误", async () => {
    const h = makePool({ reuseFreshMs: 60_000 });
    const events = collectEvents(h.pool);
    const a1prev = await h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a1" }));
    const a2prev = await h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a2" }));
    const a2orig = await h.pool.acquire(originalAcquire({}, { attachmentId: "a2" }));
    h.pool.invalidateAttachment("a1", { reason: "deleted", block: true });
    expect(a1prev.invalidated).toBe(true);
    expect(a2prev.invalidated).toBe(false);
    expect(events).toEqual([{ attachmentId: "a1", reason: "deleted", target: "attachment" }]);
    expect(h.pool.stats()).toMatchObject({ blocked: 1, entries: 2, bytes: 400, references: 2, previewFallbacks: 0 }); // a2 预览 300 + 原图 100
    const counts = { f: h.fetchImpl.mock.calls.length, p: h.previewImpl.mock.calls.length };
    const err = await outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a1" })));
    expect(err.ok).toBe(false);
    expect((err as { ok: false; error: unknown }).error).toBeInstanceOf(BoardImagePoolError);
    expect(((err as { ok: false; error: unknown }).error as BoardImagePoolError).code).toBe("attachment_deleted");
    const err2 = await outcome(h.pool.acquire(originalAcquire({}, { attachmentId: "a1" })));
    expect((err2 as { ok: false; error: unknown }).error).toBe((err as { ok: false; error: unknown }).error);
    expect(h.fetchImpl.mock.calls.length).toBe(counts.f);
    expect(h.previewImpl.mock.calls.length).toBe(counts.p);
    // 另一附件正常。
    const a1prevReleased = a2prev; void a1prevReleased;
    h.pool.retryAttachment("a1");
    const recovered = await h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a1" }));
    expect(recovered.representation).toMatchObject({ kind: "preview", tier: 512 });
    expect(h.previewImpl.mock.calls.length).toBe(counts.p + 1);
    recovered.release();
    a2prev.release(); a2orig.release();
    h.pool.dispose();
  });

  it("invalidateAttachment 清除本附件全部预览档位的 pending 冷却（含不同档位），其它附件的 pending 冷却保留", async () => {
    const sp = scriptedPreview();
    const h = makePool({ fetchPreview: sp.fn, previewPendingCooldownMs: 3000 });
    const pA1x = outcome(h.pool.acquire(previewAcquire({ preferredTier: 128 }, { attachmentId: "a1" })));
    const pA1y = outcome(h.pool.acquire(previewAcquire({ preferredTier: 512 }, { attachmentId: "a1" })));
    const pA2 = outcome(h.pool.acquire(previewAcquire({ preferredTier: 256 }, { attachmentId: "a2" })));
    await flush();
    // 默认并发槽 2：a1 的 128/512 先启动，a2 的 256 排队；按优先级/顺序启动。
    expect(sp.calls).toHaveLength(2);
    sp.calls[0].d.reject(pendingErr("pending", sp.calls[0].tier));
    await flush();
    // 释放槽位后 a2 的 256 才启动。
    expect(sp.calls).toHaveLength(3);
    sp.calls[1].d.reject(pendingErr("pending", sp.calls[1].tier));
    sp.calls[2].d.reject(pendingErr("pending", 256));
    await Promise.all([pA1x, pA1y, pA2]);
    expect(h.pool.stats()).toMatchObject({ previewPending: 3, previewFallbacks: 3, blocked: 0, entries: 2 }); // a1 原图 + a2 原图（回退各取原图一次）
    h.pool.invalidateAttachment("a1", { reason: "changed", block: false });
    expect(h.pool.stats()).toMatchObject({ previewPending: 1, blocked: 0 }); // 仅 a2 的 256 冷却保留
    // a1 立即重新尝试两个档位预览（冷却已清）；a2 仍在冷却不触网。
    const before = sp.fn.mock.calls.length;
    const q1 = h.pool.acquire(previewAcquire({ preferredTier: 128 }, { attachmentId: "a1" }));
    await flush();
    expect(sp.fn.mock.calls.length).toBe(before + 1);
    expect(sp.calls[sp.calls.length - 1]).toMatchObject({ attachmentId: "a1", tier: 128 });
    sp.calls[sp.calls.length - 1].d.resolve(previewResult(128, { contentVersion: "cv-128-new" }));
    const l1 = await q1;
    expect(l1.representation).toMatchObject({ kind: "preview", tier: 128 });
    l1.release();
    const l2 = await h.pool.acquire(previewAcquire({ preferredTier: 256 }, { attachmentId: "a2" }));
    expect(l2.representation).toEqual({ kind: "original" });
    expect(sp.fn.mock.calls.length).toBe(before + 1);
    l2.release();
    h.pool.dispose();
  });

  it("普通 LRU 淘汰只删被选中的单个表示：淘汰某预览档位不删原图或其它预览；淘汰原图不删预览；仅被淘汰者可重新取源", async () => {
    let t = 1000;
    // 预算 1000：原图 100 + 预览 300 + 预览 300 = 700；再取第 4 条 350 → 1050 > 1000，淘汰最久未用的原图。
    const h = makePool({ budgetBytes: 1000, now: () => t, reuseFreshMs: 60_000 });
    const orig = await h.pool.acquire(originalAcquire()); orig.release(); t += 1;
    const p64 = await h.pool.acquire(previewAcquire({ preferredTier: 64 })); p64.release(); t += 1;
    const p128 = await h.pool.acquire(previewAcquire({ preferredTier: 128 })); p128.release(); t += 1;
    h.previewImpl.mockImplementationOnce(async (id, tier) => previewResult(tier as ThumbnailTier, { blob: makeBlob(350, "prev-256"), recipe: "r256" }));
    const p256 = await h.pool.acquire(previewAcquire({ preferredTier: 256 })); p256.release();
    // 原图淘汰后：300+300+350=950 <= 1000，3 条驻留。
    expect(h.pool.stats()).toMatchObject({ entries: 3, bytes: 950, evictions: 1, invalidations: 1, previewHits: 0, previewFallbacks: 0 });
    // 原图被淘汰；两预览仍在 → 新鲜命中，不触发任何读取。
    const hit64 = await h.pool.acquire(previewAcquire({ preferredTier: 64 })); hit64.release(); t += 1;
    const hit128 = await h.pool.acquire(previewAcquire({ preferredTier: 128 })); hit128.release(); t += 1;
    expect(p64.invalidated).toBe(false);
    expect(p128.invalidated).toBe(false);
    expect(h.pool.stats()).toMatchObject({ entries: 3, bytes: 950, previewHits: 2, hits: 2, previewReads: 3, fullContentReads: 1 });
    // 原图重新读取（100）→ 1050 > 1000：新原图被活跃租约保护不淘汰自身，改为淘汰最久未用的预览（256 档 350，因 64/128 刚命中更新了 LRU）→ 700 <= 1000；
    // 说明普通 LRU 可以淘汰任意最近最少使用的表示，不按类型保护。
    const orig2 = await h.pool.acquire(originalAcquire());
    expect(orig2.blob).not.toBe(orig.blob);
    expect(orig2.invalidated).toBe(false);
    expect(h.fetchImpl).toHaveBeenCalledTimes(2);
    expect(h.pool.stats()).toMatchObject({ entries: 3, bytes: 700, evictions: 2, invalidations: 2, activeEntries: 1, activeBytes: 100, previewFallbacks: 0 });
    orig2.release();
    expect(h.pool.stats()).toMatchObject({ entries: 3, bytes: 700, evictions: 2, invalidations: 2, references: 0, previewFallbacks: 0 });
    // 被 LRU 淘汰的是 256 档条目：再次请求 256 档必须重新取预览（不会被误复用）；64/128 仍新鲜命中。
    const p256Again = await h.pool.acquire(previewAcquire({ preferredTier: 256 }));
    expect(p256Again.representation).toMatchObject({ kind: "preview", tier: 256 });
    expect(h.previewImpl).toHaveBeenCalledTimes(4);
    expect(p256Again.blob).not.toBe(p256.blob);
    p256Again.release();
    const hit64Again = await h.pool.acquire(previewAcquire({ preferredTier: 64 }));
    hit64Again.release();
    const hit128Again = await h.pool.acquire(previewAcquire({ preferredTier: 128 }));
    hit128Again.release();
    expect(h.previewImpl).toHaveBeenCalledTimes(4);
    expect(h.pool.stats()).toMatchObject({ previewHits: 4, previewReads: 4, fullContentReads: 2 });
    h.pool.dispose();
  });

  it("invalidateBoard：清空原图+全部预览条目/在途/租约/pending 冷却，广播单个整资源事件 target=board；invalidateAll('scope') 同理 target=scope", async () => {
    for (const kind of ["board", "scope"] as const) {
      const sp = scriptedPreview();
      const h = makePool({ fetchPreview: sp.fn, previewPendingCooldownMs: 3000 });
      const events = collectEvents(h.pool);
      // 先用新附件 a9 的 64 档触发 202 → pending 冷却（在把预览并发槽占满之前启动）。
      const pendingP = outcome(h.pool.acquire(previewAcquire({ preferredTier: 64 }, { attachmentId: "a9" })));
      await flush();
      expect(sp.calls).toHaveLength(1);
      expect(sp.calls[0].attachmentId).toBe("a9");
      sp.calls[0].d.reject(pendingErr("pending", 64));
      const pendingRes = await pendingP;
      expect(pendingRes.ok).toBe(true);
      expect((pendingRes as { ok: true; value: BoardImageLease }).value.representation).toEqual({ kind: "original" });
      expect(h.pool.stats()).toMatchObject({ previewPending: 1, previewFallbacks: 1, entries: 1 });
      // 原图 + 已驻留 512 预览 + 新档位 256 在途预览（占住一个槽；a9 原图已驻留）。
      const orig = await h.pool.acquire(originalAcquire());
      const prevP = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
      await flush();
      expect(sp.calls).toHaveLength(2);
      const prevCall = sp.calls.find((c) => c.tier === 512)!;
      expect(prevCall.attachmentId).toBe("a1");
      prevCall.d.resolve(previewResult(512, { contentVersion: "cv-prev-512" }));
      const prev = await prevP;
      expect(prev.representation).toMatchObject({ kind: "preview", tier: 512 });
      const inFlight = outcome(h.pool.acquire(previewAcquire({ preferredTier: 256 })));
      await flush();
      expect(sp.calls).toHaveLength(3);
      const inflightCall = sp.calls.find((c) => c.tier === 256)!;
      expect(inflightCall.attachmentId).toBe("a1");
      expect(h.pool.stats()).toMatchObject({ previewPending: 1, previewFallbacks: 1, entries: 3 });
      if (kind === "board") h.pool.invalidateBoard("b1");
      else h.pool.invalidateAll("scope");
      expect(orig.invalidated).toBe(true);
      expect(prev.invalidated).toBe(true);
      expect(inflightCall.signal.aborted).toBe(true);
      const inflightRes = await inFlight;
      expect(inflightRes.ok).toBe(false);
      expect(events).toEqual([{ attachmentId: "", reason: kind, target: kind }]);
      expect(h.pool.stats()).toMatchObject({ entries: 0, bytes: 0, references: 0, activeEntries: 0, activeBytes: 0, blocked: 0, previewPending: 0, previewFallbacks: 1, previewReads: 3 });
      expect(h.pool.stats().bytes).toBe(0);
      // 旧在途迟到成功：丢弃。
      inflightCall.d.resolve(previewResult(256, { contentVersion: "cv-late" }));
      await flush();
      expect(h.pool.stats()).toMatchObject({ entries: 0, bytes: 0, previewPending: 0 });
      orig.release(); prev.release();
      // 失效后重新获取：不走旧缓存/旧冷却，重取原图与预览。
      const spBefore = sp.fn.mock.calls.length;
      const fresh = await h.pool.acquire(originalAcquire());
      expect(fresh.invalidated).toBe(false);
      expect(fresh.blob).not.toBe(orig.blob);
      fresh.release();
      const freshPrevP = h.pool.acquire(previewAcquire({ preferredTier: 512 }));
      await flush();
      expect(sp.fn.mock.calls.length).toBe(spBefore + 1);
      sp.calls[sp.calls.length - 1].d.resolve(previewResult(512, { contentVersion: "cv-fresh", recipe: "rfresh" }));
      const freshPrev = await freshPrevP;
      expect(freshPrev.representation).toMatchObject({ kind: "preview", tier: 512, recipe: "rfresh" });
      freshPrev.release();
      h.pool.dispose();
    }
  });

  it("共享预算下 preview 与原图条目以 lastUsedAt/touchSeq 共同参与 LRU：先释放的最久未用者先淘汰，不按类型偏向", async () => {
    let t = 1000;
    const h = makePool({ maxEntries: 2, now: () => t, reuseFreshMs: 60_000 });
    const p = await h.pool.acquire(previewAcquire({ preferredTier: 512 })); p.release(); t += 10;
    const o = await h.pool.acquire(originalAcquire()); o.release(); t += 10;
    // 重新命中预览（更新 LRU）→ 原图成为最久未用。
    const pHit = await h.pool.acquire(previewAcquire({ preferredTier: 512 })); pHit.release(); t += 10;
    expect(h.pool.stats()).toMatchObject({ entries: 2, previewHits: 1, hits: 1, evictions: 0 });
    const l128 = await h.pool.acquire(previewAcquire({ preferredTier: 128 })); l128.release();
    // 超 maxEntries → 淘汰原图（最久未用），两个预览条目保留。
    expect(h.pool.stats()).toMatchObject({ entries: 2, evictions: 1, invalidations: 1 });
    const againPrev = await h.pool.acquire(previewAcquire({ preferredTier: 512 }));
    expect(againPrev.blob).toBe(p.blob);
    expect(h.previewImpl).toHaveBeenCalledTimes(2);
    againPrev.release();
    const againOrig = await h.pool.acquire(originalAcquire());
    expect(h.fetchImpl).toHaveBeenCalledTimes(2); // 原图被淘汰 → 重取
    againOrig.release();
    expect(h.pool.stats()).toMatchObject({ entries: 2, evictions: 2, fullContentReads: 2, previewReads: 2, previewHits: 2, hits: 2 });
    h.pool.dispose();
  });
});
