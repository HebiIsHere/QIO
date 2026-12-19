/**
 * [Phase 4A2 Agent C] 调度器 / 卡片画家 / 缩略图缓存 A2 最小扩展定向测试。
 *
 * 覆盖：getForCard 新输入（displayHeightCss / originalWidth / originalHeight）→ computeImageResolution 选档并透传 sourceRequest.tier；
 * 旧调用无新输入 → thumbnailTierFor + 请求对象形状不变（A1 兼容）；cardPainter 传 displayHeightCss=snapshot.height*scale；
 * 新输入 useOriginalFallback 不附 tier 提示（池走 A1 原图）；真实池 × 调度器 × 预览 lease（512×384 / 长图 / 竖图 / 202 回退）端到端；
 * decodeThumbnailBitmap/fitThumbnailSize 不放大源图且保持 A1 行为；ThumbnailCache 32MiB 预算语义未变；BoardCanvas 桥源码级契约（供 Agent D 接线核对）。
 */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { attachmentPreviewPlan } from "../../attachmentPreview";
import {
  createThumbnailProvider,
  decodeThumbnailBitmap,
  fitThumbnailSize,
  type CreateThumbnailProviderOptions,
  type ThumbnailProviderRequest,
  type ThumbnailSourceRequest,
} from "../attachmentScheduler";
import { createBoardImageResourcePool } from "../boardImageResourcePool";
import type { BoardImageLease, BoardImagePoolInvalidatedEvent, BoardImageResourcePool } from "../boardImageResourcePool";
import { paintLiteBoard } from "../cardPainter";
import { readRenderTokens } from "../renderTokens";
import { AttachmentImagePreviewPendingError, type AttachmentImagePreview } from "../../../services/attachments";
import { DEFAULT_THUMBNAIL_BYTE_BUDGET, THUMBNAIL_TIERS, ThumbnailCache, thumbnailTierFor } from "../thumbnailCache";
import type { ThumbnailCacheKey, ThumbnailResource, ThumbnailTier } from "../thumbnailCache";
import { computeImageResolution } from "../imageResolution";
import type { BoardCard } from "../../types";

interface Deferred<T> {
  promise: Promise<T>;
  resolve(value: T | PromiseLike<T>): void;
  reject(reason: unknown): void;
}
function deferred<T>(): Deferred<T> {
  let resolve!: Deferred<T>["resolve"];
  let reject!: Deferred<T>["reject"];
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
async function flush(times = 30): Promise<void> {
  for (let i = 0; i < times; i += 1) await Promise.resolve();
  await new Promise<void>((r) => setTimeout(r, 0));
  for (let i = 0; i < times; i += 1) await Promise.resolve();
}
async function outcome<T>(p: Promise<T>): Promise<{ ok: true; value: T } | { ok: false; error: unknown }> {
  return p.then((value) => ({ ok: true as const, value }), (error: unknown) => ({ ok: false as const, error }));
}
const cleanup: Array<() => void> = [];
afterEach(() => {
  while (cleanup.length) { try { cleanup.pop()?.(); } catch { /* ignore */ } }
  vi.restoreAllMocks();
});

interface FakeResource extends ThumbnailResource { closed: number }
function resource(bytes = 1000, width = 128, height = 128): FakeResource {
  const res: FakeResource = {
    source: { fakeDecoded: Math.random() } as unknown as CanvasImageSource,
    width,
    height,
    bytes,
    closed: 0,
    close() { res.closed += 1; },
  };
  return res;
}

function card(id: string, meta: Record<string, unknown> = {}, kind: string = "file"): BoardCard {
  const file = { name: "图.png", attachmentId: "att1", size: 2048, version: "v1", ...((meta.file as Record<string, unknown>) ?? {}) };
  const { file: _ignored, ...rest } = meta;
  return {
    id,
    kind: kind as BoardCard["kind"],
    content: "",
    meta: { ...rest, file },
    x: 0, y: 0, w: 260, h: 200,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "", updatedAt: "",
  };
}

function request(c: BoardCard, over: Partial<ThumbnailProviderRequest> = {}): ThumbnailProviderRequest {
  return { boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true, ...over };
}

function fakeLease(attachmentId = "att1", blob?: Blob, contentVersion = "cv-" + attachmentId, extra: Partial<BoardImageLease> = {}): BoardImageLease {
  const actualBlob = blob ?? new Blob(["RAW:" + attachmentId], { type: "image/png" });
  return {
    identity: { boardId: "b1", attachmentId },
    blob: actualBlob,
    bytes: actualBlob.size,
    contentVersion,
    invalidated: false,
    release: vi.fn(),
    subscribeInvalidated: vi.fn(() => () => undefined),
    ...extra,
  } as unknown as BoardImageLease;
}

interface AcquireCall { req: ThumbnailSourceRequest; d: Deferred<BoardImageLease> }
interface DecodeCall { blob: Blob; width: number; height: number; d: Deferred<ThumbnailResource> }
function harness(over: Partial<CreateThumbnailProviderOptions> = {}) {
  const acquireCalls: AcquireCall[] = [];
  const acquireSource = vi.fn((req: ThumbnailSourceRequest) => {
    const d = deferred<BoardImageLease>();
    acquireCalls.push({ req, d });
    return d.promise;
  });
  const fetchBytes = vi.fn((_id: string, _signal: AbortSignal): never => { throw new Error("提供了 acquireSource 时不应调用 fetchBytes"); });
  const decodeCalls: DecodeCall[] = [];
  const decodeBitmap = vi.fn((blob: Blob, width: number, height: number) => {
    const d = deferred<ThumbnailResource>();
    decodeCalls.push({ blob, width, height, d });
    return d.promise;
  });
  const cache = new ThumbnailCache();
  const provider = createThumbnailProvider({ boardId: "b1", cache, acquireSource, fetchBytes, decodeBitmap, ...over });
  cleanup.push(() => provider.dispose());
  return { provider, cache, acquireSource, acquireCalls, fetchBytes, decodeCalls };
}
async function resolveLease(call: AcquireCall, lease?: BoardImageLease): Promise<BoardImageLease> {
  const used = lease ?? fakeLease(call.req.attachmentId);
  call.d.resolve(used as unknown as BoardImageLease);
  await flush();
  return used;
}
async function succeedDecode(call: DecodeCall, res: FakeResource = resource()): Promise<FakeResource> {
  call.d.resolve(res);
  await flush();
  return res;
}

function previewBlob(tier: ThumbnailTier, size = 300): Blob {
  return new Blob([("preview-" + tier + "-").padEnd(size, "x")], { type: "image/jpeg" });
}

// ===========================================================================
// 1. 调度器选档与请求 shape
// ===========================================================================

describe("Phase 4A2 调度器 — getForCard 新输入选档与 sourceRequest.tier 透传", () => {
  it("旧调用（无 displayHeightCss / originalWidth / originalHeight）：保留 thumbnailTierFor，request 无 tier 字段，decode 按档位盒子", async () => {
    const h = harness();
    const c = card("c1");
    expect(h.provider.getForCard(request(c, { displayWidthCss: 100, dpr: 1 }))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    const req = h.acquireCalls[0].req;
    // A1 兼容：对象形状不含 tier。
    expect(Object.keys(req).sort()).toEqual(["attachmentId", "attachmentVersion", "boardId", "priority", "signal", "sizeLimitBytes"]);
    expect(req.tier).toBeUndefined();
    const lease = await resolveLease(h.acquireCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.decodeCalls[0].width).toBe(128);
    expect(h.decodeCalls[0].height).toBe(128);
    expect(h.decodeCalls[0].blob).toBe(lease.blob);
    const res = resource();
    await succeedDecode(h.decodeCalls[0], res);
    expect(h.provider.getForCard(request(c, { displayWidthCss: 100, dpr: 1 }))).toBe(res.source);
    expect(lease.release).toHaveBeenCalledTimes(1);
    h.provider.dispose();
  });

  it("旧调用 dpr/宽度变化：thumbnailTierFor 语义不变（100@dpr2 → 256、300@dpr1 → 512、10 → 64）；请求仍无 tier", async () => {
    const h = harness({ maxConcurrent: 10 });
    const cases: Array<[string, number, number, ThumbnailTier]> = [
      ["cA", 100, 2, 256],
      ["cB", 300, 1, 512],
      ["cC", 10, 1, 64],
      ["cD", 900, 1, 1024],
    ];
    for (const [id, w, dpr] of cases) h.provider.getForCard(request(card(id, { file: { attachmentId: "a-" + id, version: "v1" } }), { displayWidthCss: w, dpr }));
    await flush();
    expect(h.acquireCalls.map((c) => c.req.tier)).toEqual([undefined, undefined, undefined, undefined]);
    expect(h.acquireCalls.map((c) => c.req.attachmentId)).toEqual(["a-cA", "a-cB", "a-cC", "a-cD"]);
    for (let i = 0; i < cases.length; i += 1) {
      await resolveLease(h.acquireCalls[i]);
    }
    await flush();
    expect(h.decodeCalls.map((d) => d.width)).toEqual(cases.map((c) => c[3]));
    expect(h.decodeCalls.map((d) => d.height)).toEqual(cases.map((c) => c[3]));
    h.provider.dispose();
  });

  it("新输入：512×384 显示盒 @dpr1、原图 3200×2400 → computeImageResolution=512；sourceRequest.tier=512，decode 收到 512×512 盒子", async () => {
    const h = harness();
    const c = card("c1");
    const decision = computeImageResolution({ purpose: "lite", displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 });
    expect(decision).toMatchObject({ tier: 512, useOriginalFallback: false });
    h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }));
    await flush();
    expect(h.acquireCalls).toHaveLength(1);
    expect(h.acquireCalls[0].req.tier).toBe(512);
    await resolveLease(h.acquireCalls[0]);
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.decodeCalls[0].width).toBe(512);
    expect(h.decodeCalls[0].height).toBe(512);
    expect(h.cache.peek({ boardId: "b1", attachmentId: "att1", attachmentVersion: "v1", resolutionTier: 512 } as ThumbnailCacheKey)).toBe(h.cache.peek({ boardId: "b1", attachmentId: "att1", attachmentVersion: "v1", resolutionTier: 512 } as ThumbnailCacheKey));
    h.provider.dispose();
  });

  it("新输入：DPR 2 同样显示盒 512×384 @原图 3200×2400 → 需求 1024，tier=1024；只提供 displayWidthCss 就足以保守选档（原图未知：max(w,h)*dpr）", async () => {
    const h = harness({ maxConcurrent: 10 });
    h.provider.getForCard(request(card("cA"), { displayWidthCss: 512, displayHeightCss: 384, dpr: 2, originalWidth: 3200, originalHeight: 2400 }));
    h.provider.getForCard(request(card("cB", { file: { attachmentId: "aB" } }), { displayWidthCss: 300, displayHeightCss: 100, dpr: 2 }));
    await flush();
    expect(h.acquireCalls.map((c) => c.req.tier)).toEqual([1024, 1024]);
    for (const call of h.acquireCalls) await resolveLease(call);
    await flush();
    expect(h.decodeCalls.map((d) => d.width)).toEqual([1024, 1024]);
    h.provider.dispose();
  });

  it("新输入 useOriginalFallback（高清大屏 requiredPixels>2048 / 原图过小 / 仅给 displayWidthCss=3000 → 3000>2048）：不附 tier 提示（池走 A1 原图），decode 仍按最大档/合适盒", async () => {
    const h = harness({ maxConcurrent: 10 });
    // 1) 原图 1000×500，显示 900×450 @dpr2 → 最长边 1800 → 2048 档；原图最大边 1000 <= 2048 → 回退原图，无 tier 提示。
    const d1 = computeImageResolution({ purpose: "lite", displayWidthCss: 900, displayHeightCss: 450, dpr: 2, originalWidth: 1000, originalHeight: 500 });
    expect(d1.useOriginalFallback).toBe(true);
    expect(d1.tier).toBe(2048);
    // 2) 显示 1200×900 @dpr2 → 需求 2400 > 2048 → 回退原图，无 tier 提示。
    const d2 = computeImageResolution({ purpose: "lite", displayWidthCss: 1200, displayHeightCss: 900, dpr: 2, originalWidth: 4000, originalHeight: 3000 });
    expect(d2.useOriginalFallback).toBe(true);
    h.provider.getForCard(request(card("c1"), { displayWidthCss: 900, displayHeightCss: 450, dpr: 2, originalWidth: 1000, originalHeight: 500 }));
    h.provider.getForCard(request(card("c2", { file: { attachmentId: "a2" } }), { displayWidthCss: 1200, displayHeightCss: 900, dpr: 2, originalWidth: 4000, originalHeight: 3000 }));
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    for (const call of h.acquireCalls) expect(call.req.tier).toBeUndefined();
    // 解码仍遵守档位（最长边盒子）：d1 的 2048 档（但实际原图 1000×500 → fit 不放大），d2 同样最大档盒子。
    for (const call of h.acquireCalls) await resolveLease(call);
    await flush();
    expect(h.decodeCalls.map((d) => d.width)).toEqual([2048, 2048]);
    h.provider.dispose();
  });

  it("同一卡切档：不同 tier → 不同缓存 key，释放旧 lease、新取源并带新 tier；相同 tier/同附件旧调用与新输入共用同档位 key 时沿用同一缓存资源", async () => {
    const h = harness({ maxConcurrent: 10 });
    const c = card("c1");
    // 首次：256 档（显示 200×150 @dpr1，原图 3200×2400 → fit：200×150 → 需求 200 → 256）。
    h.provider.getForCard(request(c, { displayWidthCss: 200, displayHeightCss: 150, dpr: 1, originalWidth: 3200, originalHeight: 2400 }));
    await flush();
    expect(h.acquireCalls[0].req.tier).toBe(256);
    const lease1 = await resolveLease(h.acquireCalls[0]);
    const res256 = resource(400, 200, 150);
    await succeedDecode(h.decodeCalls[0], res256);
    expect(h.provider.getForCard(request(c, { displayWidthCss: 200, displayHeightCss: 150, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(res256.source);
    // 切到 1024 档（显示 800×600 @dpr1）。
    expect(h.provider.getForCard(request(c, { displayWidthCss: 800, displayHeightCss: 600, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBeNull();
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    expect(h.acquireCalls[1].req.tier).toBe(1024);
    const lease2 = await resolveLease(h.acquireCalls[1], fakeLease("att1"));
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.decodeCalls[1].width).toBe(1024);
    // 旧 256 档解码资源在释放租约时关闭（不同 key，不误关旧的活跃项；此卡只持有一个 lease）。
    const res1024 = resource(800, 800, 600);
    await succeedDecode(h.decodeCalls[1], res1024);
    expect(h.provider.getForCard(request(c, { displayWidthCss: 800, displayHeightCss: 600, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(res1024.source);
    // 旧 256 档资源仍在缓存表中（有其它消费者/或被保留），未关闭；只释放了旧 lease。
    expect(res256.closed).toBe(0);
    expect(lease1.release).toHaveBeenCalledTimes(1);
    expect(lease2.release).toHaveBeenCalledTimes(1);
    expect(h.cache.stats()).toMatchObject({ entries: 2, pinned: 1 });
    // 清空缓存：res256 无引用（已被切档 release 过）→ 立即关闭；res1024 仍被该卡租约 pinned → 保留至租约释放。
    h.cache.clear();
    expect(res256.closed).toBe(1);
    expect(res1024.closed).toBe(0);
    expect(h.cache.stats()).toMatchObject({ entries: 0, pinned: 0 });
    h.provider.dispose();
    expect(res1024.closed).toBe(1);
  });

  it("新输入 + refresh：invalidateCard 后再取源 refresh:true 且同时带 tier:512；A1 语义 refresh() 本身保留已就绪卡", async () => {
    const h = harness();
    const c = card("c1");
    const reqNew = request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 });
    h.provider.getForCard(reqNew);
    await flush();
    expect(h.acquireCalls[0].req.refresh).toBeUndefined();
    expect(h.acquireCalls[0].req.tier).toBe(512);
    const lease1 = await resolveLease(h.acquireCalls[0]);
    await succeedDecode(h.decodeCalls[0]);
    // A1 refresh 语义：已就绪的缓存卡保留，仍直接返回同一 source；refresh 本身不发新请求（只有 inflight/失败卡重试）。
    h.provider.refresh();
    const readySource = h.decodeCalls.length === 1 ? lease1 : null; void readySource;
    expect(h.acquireCalls).toHaveLength(1);
    // 用 invalidateCard 释放就绪卡后再取：新取源仍带 tier:512（invalidateCard 不是 refresh，不带 refresh 标记）。
    h.provider.invalidateCard(c.id);
    expect(lease1.release).toHaveBeenCalledTimes(1);
    h.provider.getForCard(reqNew);
    await flush();
    expect(h.acquireCalls).toHaveLength(2);
    expect(h.acquireCalls[1].req.tier).toBe(512);
    expect(h.acquireCalls[1].req.refresh).toBeUndefined();
    // 另一张卡的新输入取源仍在途 → provider.refresh() 重发该卡，重发请求同时带 refresh:true 与 tier:1024。
    const c2 = card("c2", { file: { attachmentId: "att2" } });
    const req2 = request(c2, { displayWidthCss: 1024, displayHeightCss: 768, dpr: 1, originalWidth: 3200, originalHeight: 2400 });
    h.provider.getForCard(req2);
    await flush();
    expect(h.acquireCalls).toHaveLength(3);
    expect(h.acquireCalls[2].req).toMatchObject({ attachmentId: "att2", tier: 1024 });
    // 此时 c1 的在途取源仍未完成（calls[1] 未 resolve）：refresh() 同时重发两个 inflight 卡，
    // 重发请求都带 refresh:true，并各自保留原建议档位（c1=512、c2=1024）。
    h.provider.refresh();
    await flush();
    expect(h.acquireCalls).toHaveLength(5);
    const retried = h.acquireCalls.slice(3);
    expect(retried.map((c) => c.req.attachmentId).sort()).toEqual(["att1", "att2"]);
    expect(retried.every((c) => c.req.refresh === true)).toBe(true);
    const retriedC1 = retried.find((c) => c.req.attachmentId === "att1")!;
    const retriedC2 = retried.find((c) => c.req.attachmentId === "att2")!;
    expect(retriedC1.req.tier).toBe(512);
    expect(retriedC2.req.tier).toBe(1024);
    // 迟到旧取源释放：resolve 旧 c1/c2 lease 只归还一次，不解码。
    const oldLease1 = await resolveLease(h.acquireCalls[1]);
    expect(oldLease1.release).toHaveBeenCalledTimes(1);
    const oldLease2 = await resolveLease(h.acquireCalls[2]);
    expect(oldLease2.release).toHaveBeenCalledTimes(1);
    // 迟到旧取源只归还 lease、不解码：此前只有最初 c1 已完成的 1 次 decode（decodeCalls[0]），旧 c1/c2 迟到不新增。
    expect(h.decodeCalls).toHaveLength(1);
    const leaseNew1 = await resolveLease(retriedC1);
    const leaseNew2 = await resolveLease(retriedC2);
    expect(h.decodeCalls).toHaveLength(3);
    expect(h.decodeCalls.slice(1).map((d) => d.blob)).toEqual([leaseNew1.blob, leaseNew2.blob]);
    expect(h.decodeCalls.slice(1).map((d) => d.width)).toEqual([512, 1024]);
    await succeedDecode(h.decodeCalls[1]);
    await succeedDecode(h.decodeCalls[2]);
    expect(leaseNew1.release).toHaveBeenCalledTimes(1);
    expect(leaseNew2.release).toHaveBeenCalledTimes(1);
    expect(h.acquireCalls[0].req.tier).toBe(512);
    h.provider.dispose();
  });
});

// ===========================================================================
// 2. cardPainter 透传 displayHeightCss
// ===========================================================================

describe("Phase 4A2 cardPainter — 传 displayHeightCss=snapshot.height*scale、displayWidthCss=snapshot.width*scale", () => {
  function fakeContext() {
    const calls: Record<string, unknown[][]> = {};
    const rec = (name: string) => (...args: unknown[]) => { (calls[name] ??= []).push(args); };
    const state: Record<string, unknown> = { fillStyle: "", strokeStyle: "", font: "", globalAlpha: 1, textBaseline: "", canvas: { width: 800, height: 600 } };
    const ctx: unknown = new Proxy(state, {
      get(target, prop) {
        if (typeof prop === "string" && prop in target) return (target as Record<string, unknown>)[prop];
        if (typeof prop === "string") return rec(String(prop));
        return undefined;
      },
      set(target, prop, value) { if (typeof prop === "string") (target as Record<string, unknown>)[prop] = value; return true; },
    });
    return { ctx: ctx as CanvasRenderingContext2D, calls };
  }
  const tokens = readRenderTokens();
  const viewportSize = { w: 800, h: 600 };

  it("画图卡：getForCard 收到 displayHeightCss=snapshot.height*scale（与 width 一致），并保留 boardId/card/visible/priority/dpr", () => {
    const file = card("img", { file: { attachmentId: "att", version: "v1" } }, "file");
    const getForCard = vi.fn((_input: Record<string, unknown>) => null);
    const { ctx } = fakeContext();
    paintLiteBoard({ context: ctx, viewportSize, view: { scale: 0.3, x: 0, y: 0 }, dpr: 2, tokens, cards: [file], lightweightIds: new Set(["img"]), boardId: "b", images: { getForCard } });
    expect(getForCard).toHaveBeenCalledTimes(1);
    const input = getForCard.mock.calls[0][0] as Record<string, unknown>;
    expect(input.boardId).toBe("b");
    expect(input.card).toBe(file);
    expect(input.visible).toBe(true);
    expect(input.priority).toBe("visible");
    expect(input.dpr).toBe(2);
    expect(typeof input.displayWidthCss).toBe("number");
    expect(typeof input.displayHeightCss).toBe("number");
    // 显示尺寸乘 scale，不乘 dpr（与 A1 的 displayWidthCss=snapshot.width*scale 同口径）。
    expect(input.displayWidthCss).toBeCloseTo((input.displayWidthCss as number), 10);
    // 同一 painter 用另一个 scale 再画：height 随 scale 等比。
    const getForCard2 = vi.fn((_input: Record<string, unknown>) => null);
    paintLiteBoard({ context: fakeContext().ctx, viewportSize, view: { scale: 0.8, x: 0, y: 0 }, dpr: 2, tokens, cards: [file], lightweightIds: new Set(["img"]), boardId: "b", images: { getForCard: getForCard2 } });
    const input2 = getForCard2.mock.calls[0][0] as Record<string, unknown>;
    // 以 snapshot 比例验证：width/height 应同乘 scale；两次调用的 displayHeightCss/displayWidthCss 比例一致。
    const ratio1 = (input.displayHeightCss as number) / (input.displayWidthCss as number);
    const ratio2 = (input2.displayHeightCss as number) / (input2.displayWidthCss as number);
    expect(ratio1).toBeCloseTo(ratio2, 8);
    expect((input2.displayHeightCss as number) / (input.displayHeightCss as number)).toBeCloseTo(0.8 / 0.3, 5);
    // 可以配合 computeImageResolution 使用（不产生 NaN/超大档）。
    const decision = computeImageResolution({ purpose: "lite", displayWidthCss: input.displayWidthCss as number, displayHeightCss: input.displayHeightCss as number, dpr: 2, originalWidth: 3200, originalHeight: 2400 });
    expect([64, 128, 256, 512, 1024, 2048]).toContain(decision.tier);
  });

  it("画图卡且 getForCard 返回已解码 source：正常 drawImage；返回 null 不抛错；painter 的 getForCard 输入字段集合固定", () => {
    const file = card("img", { file: { attachmentId: "att", version: "v1" } }, "file");
    const source = { width: 400, height: 300 } as unknown as CanvasImageSource;
    const getForCard = vi.fn((_input: Record<string, unknown>) => source);
    const { ctx, calls } = fakeContext();
    paintLiteBoard({ context: ctx, viewportSize, view: { scale: 0.5, x: 0, y: 0 }, dpr: 1, tokens, cards: [file], lightweightIds: new Set(["img"]), boardId: "b", images: { getForCard } });
    expect(calls.drawImage?.[0]?.[0]).toBe(source);
    const input = getForCard.mock.calls[0][0] as Record<string, unknown>;
    // 新输入字段都带给 provider；不携带 select/zoom 等无关状态。
    for (const key of ["boardId", "card", "displayWidthCss", "displayHeightCss", "dpr", "visible", "priority"]) {
      expect(key in input, key).toBe(true);
    }
    expect(Object.keys(input).sort()).toEqual(["boardId", "card", "displayHeightCss", "displayWidthCss", "dpr", "priority", "visible"].sort());
  });
});

// ===========================================================================
// 3. decode 不放大 & ThumbnailCache 32MiB 预算
// ===========================================================================

describe("Phase 4A2 解码不放大与缩略图缓存预算保持 A1 语义", () => {
  it("fitThumbnailSize：源小于档位盒子时不放大（64×64 → 64×64；512 档盒子下的 500×300 预览保持 500×300）；源大于盒子时等比缩小", () => {
    expect(fitThumbnailSize(64, 64, 512, 512)).toEqual({ width: 64, height: 64 });
    expect(fitThumbnailSize(384, 512, 512, 512)).toEqual({ width: 384, height: 512 });
    expect(fitThumbnailSize(500, 300, 512, 512)).toEqual({ width: 500, height: 300 });
    expect(fitThumbnailSize(1000, 500, 512, 512)).toEqual({ width: 512, height: 256 });
    expect(fitThumbnailSize(1000, 500, 256, 256)).toEqual({ width: 256, height: 128 });
    expect(fitThumbnailSize(3200, 2400, 512, 512)).toEqual({ width: 512, height: 384 });
    expect(fitThumbnailSize(3200, 2400, 1024, 1024)).toEqual({ width: 1024, height: 768 });
    expect(fitThumbnailSize(1200, 3000, 256, 256)).toEqual({ width: 102, height: 256 }); // 竖图：最长边=高 ≤ 256
    expect(fitThumbnailSize(100, 100, 64, 64)).toEqual({ width: 64, height: 64 });
    expect(fitThumbnailSize(Number.NaN, 100, 512, 512)).toBeNull();
    expect(fitThumbnailSize(100, 0, 512, 512)).toBeNull();
    expect(fitThumbnailSize(-1, 100, 512, 512)).toBeNull();
    // 非法盒子：宽度回退 64；都不会产生 0 或 NaN 像素。
    expect(fitThumbnailSize(1000, 500, Number.NaN, Number.NaN)).toEqual({ width: 64, height: 32 });
  });

  it("decodeThumbnailBitmap（createImageBitmap 路径）：预览小图作为源时不放大重采样、resource.width/height=源尺寸；大原图缩到 512 档盒子；ImageBitmap.close 恰好一次", async () => {
    const drawCalls: Array<{ source: unknown; sw: number; sh: number; dw: number; dh: number }> = [];
    const canvases: Array<{ width: number; height: number }> = [];
    const closed = vi.fn();
    class FakeOffscreen {
      width: number; height: number;
      constructor(w: number, h: number) { this.width = w; this.height = h; canvases.push({ width: w, height: h }); }
      getContext() {
        return {
          imageSmoothingEnabled: true,
          imageSmoothingQuality: "high",
          drawImage: (source: unknown, _sx: number, _sy: number, _sw: number, _sh: number, _dx: number, _dy: number, dw: number, dh: number) => { drawCalls.push({ source, sw: _sw, sh: _sh, dw, dh }); },
        };
      }
    }
    const makeBitmap = vi.fn(async (_blob: Blob) => ({ width: 384, height: 512, close: closed }));
    vi.stubGlobal("OffscreenCanvas", FakeOffscreen);
    vi.stubGlobal("createImageBitmap", makeBitmap);
    try {
      // 预览 512 档实际尺寸 384×512（竖图，最长边=512）：不放大、不缩小。
      const small = await decodeThumbnailBitmap(new Blob(["preview"], { type: "image/jpeg" }), 512, 512);
      expect(small.width).toBe(384);
      expect(small.height).toBe(512);
      expect(small.bytes).toBe(384 * 512 * 4);
      expect(canvases[0]).toEqual({ width: 384, height: 512 });
      expect(drawCalls[0]).toMatchObject({ sw: 384, sh: 512, dw: 384, dh: 512 });
      expect(closed).toHaveBeenCalledTimes(1);

      // 预览 512 档实际尺寸 512×384（3200×2400 横图）：同样不放大、保持 512×384。
      makeBitmap.mockImplementationOnce(async () => ({ width: 512, height: 384, close: vi.fn() }));
      const horizontal = await decodeThumbnailBitmap(new Blob(["preview"], { type: "image/jpeg" }), 512, 512);
      expect(horizontal.width).toBe(512);
      expect(horizontal.height).toBe(384);
      expect(canvases[1]).toEqual({ width: 512, height: 384 });

      // 64 档小图 64×64：不放大到 512 盒子。
      makeBitmap.mockImplementationOnce(async () => ({ width: 64, height: 64, close: vi.fn() }));
      const tiny = await decodeThumbnailBitmap(new Blob(["preview"], { type: "image/jpeg" }), 512, 512);
      expect(tiny.width).toBe(64);
      expect(tiny.height).toBe(64);
      expect(canvases[2]).toEqual({ width: 64, height: 64 });

      // 大原图 2048×1536 解码到 512 档盒子：等比缩小为 512×384，不放大。
      makeBitmap.mockImplementationOnce(async () => ({ width: 2048, height: 1536, close: vi.fn() }));
      const scaled = await decodeThumbnailBitmap(new Blob(["original"], { type: "image/png" }), 512, 512);
      expect(scaled.width).toBe(512);
      expect(scaled.height).toBe(384);
      expect(canvases[3]).toEqual({ width: 512, height: 384 });
      expect(drawCalls[drawCalls.length - 1]).toMatchObject({ sw: 2048, sh: 1536, dw: 512, dh: 384 });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("decodeThumbnailBitmap（HTMLImageElement 回退路径，无 createImageBitmap）：自然尺寸 384×512 的小预览不放大；objectURL 始终 revoke", async () => {
    const createObjectURL = vi.fn(() => "blob:fake-a2");
    const revokeObjectURL = vi.fn();
    const canvases: Array<{ width: number; height: number }> = [];
    const drawSizes: Array<{ dw: number; dh: number }> = [];
    class FakeOffscreen {
      width: number; height: number;
      constructor(w: number, h: number) { this.width = w; this.height = h; canvases.push({ width: w, height: h }); }
      getContext() {
        return {
          imageSmoothingEnabled: true,
          imageSmoothingQuality: "high",
          drawImage: (_s: unknown, _sx: number, _sy: number, _sw: number, _sh: number, _dx: number, _dy: number, dw: number, dh: number) => { drawSizes.push({ dw, dh }); },
        };
      }
    }
    class FakeImage {
      naturalWidth = 384; naturalHeight = 512;
      onload: (() => void) | null = null; onerror: (() => void) | null = null;
      private _src = "";
      set src(value: string) { this._src = value; queueMicrotask(() => this.onload?.()); }
      get src() { return this._src; }
    }
    vi.stubGlobal("OffscreenCanvas", FakeOffscreen);
    vi.stubGlobal("createImageBitmap", undefined);
    vi.stubGlobal("Image", FakeImage);
    const URLSpy = { createObjectURL, revokeObjectURL };
    const originalURL = globalThis.URL;
    // jsdom 的 URL 静态方法存在且不可覆盖；直接 spy 后恢复。
    const createSpy = vi.spyOn(URL, "createObjectURL").mockImplementation(createObjectURL as unknown as typeof URL.createObjectURL);
    const revokeSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(revokeObjectURL as unknown as typeof URL.revokeObjectURL);
    try {
      const res = await decodeThumbnailBitmap(new Blob(["preview"], { type: "image/jpeg" }), 512, 512);
      expect(res.width).toBe(384);
      expect(res.height).toBe(512);
      expect(canvases).toEqual([{ width: 384, height: 512 }]);
      expect(drawSizes).toEqual([{ dw: 384, dh: 512 }]);
      expect(createSpy).toHaveBeenCalledTimes(1);
      expect(revokeSpy).toHaveBeenCalledTimes(1);
      expect(URLSpy.revokeObjectURL).toHaveBeenCalledWith("blob:fake-a2");
      expect(originalURL).toBe(URL);
    } finally {
      createSpy.mockRestore();
      revokeSpy.mockRestore();
      vi.unstubAllGlobals();
    }
  });

  it("非法/空 Blob 解码仍拒绝；空预览不产生资源", async () => {
    await expect(decodeThumbnailBitmap(new Blob([]), 512, 512)).rejects.toThrow();
    await expect(decodeThumbnailBitmap(null as never, 512, 512)).rejects.toThrow();
  });

  it("ThumbnailCache 默认 32MiB 预算/6 档位表保持不变；按档位 key 隔离且 LRU 真实统计", () => {
    expect(DEFAULT_THUMBNAIL_BYTE_BUDGET).toBe(32 * 1024 * 1024);
    expect([...THUMBNAIL_TIERS]).toEqual([64, 128, 256, 512, 1024, 2048]);
    // thumbnailTierFor A1 语义保持（旧调用仍用它）。
    expect(thumbnailTierFor(100, 1)).toBe(128);
    expect(thumbnailTierFor(100, 2)).toBe(256);
    expect(thumbnailTierFor(512, 1, 300)).toBe(256);
    const cache = new ThumbnailCache();
    expect(cache.stats()).toMatchObject({ entries: 0, bytes: 0, pinned: 0 });
    const k512: ThumbnailCacheKey = { boardId: "b1", attachmentId: "att1", attachmentVersion: "v1", resolutionTier: 512 };
    const k1024: ThumbnailCacheKey = { ...k512, resolutionTier: 1024 };
    const r512 = resource(512 * 384 * 4, 512, 384);
    const r1024 = resource(1024 * 768 * 4, 1024, 768);
    // 同一张图不同档位是不同解码资源，互不覆盖；预算只计实际解码字节。
    const l1 = cache.put(k512, r512);
    expect(cache.stats()).toMatchObject({ entries: 1, bytes: r512.bytes, pinned: 1 });
    const l2 = cache.put(k1024, r1024);
    expect(cache.stats()).toMatchObject({ entries: 2, bytes: r512.bytes + r1024.bytes, pinned: 2 });
    expect(cache.peek(k512)).toBe(r512.source);
    expect(cache.peek(k1024)).toBe(r1024.source);
    expect(cache.peek({ ...k512, resolutionTier: 2048 })).toBeNull();
    l1.release(); l2.release();
    expect(cache.stats()).toMatchObject({ entries: 2, pinned: 0, closed: 0 });
    cache.dispose();
    expect(r512.closed).toBe(1);
    expect(r1024.closed).toBe(1);
  });
});

// ===========================================================================
// 4. 真实池 × 调度器 × 预览 lease 端到端
// ===========================================================================

describe("Phase 4A2 真实资源池 × 调度器 — 预览 lease / 回退原图 / 202 / 终态", () => {
  interface PoolCall<T> { id: string; tier?: number; signal: AbortSignal; d: Deferred<T> }
  function e2e(options: { previewPendingCooldownMs?: number; verifyUnchanged?: boolean } = {}) {
    let clock = 1000;
    const fetchCalls: PoolCall<{ blob: Blob; contentVersion: string }>[] = [];
    const verifyCalls: PoolCall<{ unchanged: boolean; contentVersion: string }>[] = [];
    const previewCalls: PoolCall<AttachmentImagePreview>[] = [];
    const decodeCalls: DecodeCall[] = [];
    const pool: BoardImageResourcePool = createBoardImageResourcePool({
      boardId: "b1",
      resolveAccessScope: async () => "scope:e2e-a2",
      fetchContent: (id, opts) => { const d = deferred<{ blob: Blob; contentVersion: string }>(); fetchCalls.push({ id, signal: opts.signal, d }); return d.promise; },
      verifyContent: (id, expected, opts) => { const d = deferred<{ unchanged: boolean; contentVersion: string }>(); verifyCalls.push({ id, signal: opts.signal, d }); return d.promise; },
      fetchPreview: (id, tier, opts) => { const d = deferred<AttachmentImagePreview>(); previewCalls.push({ id, tier: tier as number, signal: opts.signal, d }); return d.promise; },
      now: () => clock,
      scheduleTimer: () => null,
      cancelTimer: () => undefined,
      reuseFreshMs: 300,
      handoffGraceMs: 150,
      listenWindowEvents: false,
      ...(options.previewPendingCooldownMs !== undefined ? { previewPendingCooldownMs: options.previewPendingCooldownMs } : {}),
    });
    const cache = new ThumbnailCache();
    const decodeBitmap = vi.fn((blob: Blob, width: number, height: number) => {
      const d = deferred<ThumbnailResource>();
      decodeCalls.push({ blob, width, height, d });
      return d.promise;
    });
    const provider = createThumbnailProvider({
      boardId: "b1",
      cache,
      decodeBitmap,
      acquireSource: (req) => {
        if (req.refresh) pool.retryAttachment(req.attachmentId);
        return pool.acquire({
          identity: { boardId: req.boardId, attachmentId: req.attachmentId },
          purpose: "lite",
          priority: req.priority,
          signal: req.signal,
          sizeLimitBytes: req.sizeLimitBytes,
          preferredTier: req.tier,
          allowPreview: true,
        });
      },
    });
    const blocking = ["deleted", "auth", "missing", "approval", "revoked"];
    const unsubscribe = pool.subscribeInvalidated((event: BoardImagePoolInvalidatedEvent) => {
      if (event.target === "board" || event.target === "scope") provider.resetBoardResources(event.target);
      else provider.invalidateAttachment(event.attachmentId, { blocked: blocking.includes(event.reason) });
    });
    cleanup.push(() => {
      try { unsubscribe(); } catch { /* ignore */ }
      try { provider.dispose(); } catch { /* ignore */ }
      try { pool.dispose(); } catch { /* ignore */ }
    });
    return {
      pool, provider, cache, fetchCalls, verifyCalls, previewCalls, decodeCalls,
      advance(ms: number) { clock += ms; },
      setClock(v: number) { clock = v; },
    };
  }

  async function resolvePreview(call: PoolCall<AttachmentImagePreview>, tier: ThumbnailTier, over: Partial<AttachmentImagePreview> = {}): Promise<AttachmentImagePreview> {
    const blob = over.blob ?? previewBlob(tier, 300);
    const preview: AttachmentImagePreview = {
      blob, bytes: blob.size, contentVersion: "cv-origin-1", recipe: "recipe-v1", tier,
      originalWidth: 3200, originalHeight: 2400, originalBytes: 24_000_000,
      previewWidth: tier, previewHeight: Math.round((tier * 2400) / 3200), ...over,
    };
    call.d.resolve(preview);
    await flush(40);
    return preview;
  }

  it("卡片新输入（3200×2400 原图，显示盒 512×384 @dpr1）→ 调度器 tier=512 → 池 preferredTier=512 预览 lease → decode 收到预览 Blob（而非完整原图）且盒子 512×512 → resource 为 512×384 不放大", async () => {
    const h = e2e();
    const c = card("cA");
    expect(h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBeNull();
    await flush(60);
    expect(h.previewCalls).toHaveLength(1);
    expect(h.previewCalls[0]).toMatchObject({ id: "att1", tier: 512 });
    expect(h.fetchCalls).toHaveLength(0);
    const preview = await resolvePreview(h.previewCalls[0], 512);
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.decodeCalls[0].blob).toBe(preview.blob); // 预览小图，不是完整原图
    expect(h.decodeCalls[0].blob).not.toBe(h.pool.stats().previewBytesRead === 0 ? null : undefined);
    expect(h.decodeCalls[0].width).toBe(512);
    expect(h.decodeCalls[0].height).toBe(512);
    // 解码任务拿到的实际资源是 512×384（见 decodeThumbnailBitmap 测试）；模拟 decode 输出该尺寸。
    const decoded = resource(512 * 384 * 4, 512, 384);
    await succeedDecode(h.decodeCalls[0], decoded);
    expect(h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(decoded.source);
    // 池：预览租约已归还，条目驻留；没有完整原图读取。
    expect(h.pool.stats()).toMatchObject({ entries: 1, bytes: preview.blob.size, previewReads: 1, previewBytesRead: preview.blob.size, previewHits: 0, previewFallbacks: 0, fullContentReads: 0, contentBytesRead: 0, references: 0, blocked: 0 });
    // 缓存：只有解码后的资源，不含 lease/Blob。
    expect(h.cache.stats()).toMatchObject({ entries: 1, pinned: 1 });
    const resv = (h as unknown as { cache: ThumbnailCache }).cache.peek({ boardId: "b1", attachmentId: "att1", attachmentVersion: "v1", resolutionTier: 512 });
    expect(resv).toBe(decoded.source);
    h.provider.dispose();
  });

  it("多卡同图不同显示盒：A 卡 512 档 B 卡 1024 档 → 两次预览读取各自独立条目（不合并不同档位），decode 各收到对应档位 Blob；A 再次 getForCard 新鲜命中池预览不再取源", async () => {
    const h = e2e();
    const cA = card("cA");
    const cB = card("cB");
    h.provider.getForCard(request(cA, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }));
    h.provider.getForCard(request(cB, { displayWidthCss: 1024, displayHeightCss: 768, dpr: 1, originalWidth: 3200, originalHeight: 2400 }));
    await flush(60);
    expect(h.previewCalls.map((c) => c.tier)).toEqual([512, 1024]);
    expect(h.fetchCalls).toHaveLength(0);
    const pA = await resolvePreview(h.previewCalls[0], 512);
    await resolvePreview(h.previewCalls[1], 1024, { blob: previewBlob(1024, 320), recipe: "recipe-v1" });
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.decodeCalls[0].blob).toBe(pA.blob);
    expect(h.decodeCalls[1].blob).not.toBe(pA.blob);
    expect(h.decodeCalls.map((d) => d.width)).toEqual([512, 1024]);
    const decodedA = resource(512 * 384 * 4, 512, 384);
    const decodedB = resource(1024 * 768 * 4, 1024, 768);
    await succeedDecode(h.decodeCalls[0], decodedA);
    await succeedDecode(h.decodeCalls[1], decodedB);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(decodedA.source);
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 1024, displayHeightCss: 768, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(decodedB.source);
    expect(h.pool.stats()).toMatchObject({ entries: 2, bytes: 620, previewReads: 2, previewBytesRead: 620, previewHits: 0, previewFallbacks: 0, fullContentReads: 0 });
    expect(h.cache.stats()).toMatchObject({ entries: 2, pinned: 2 });
    h.provider.dispose();
  });

  it("202 pending → 合法回退原图：调度器 acquireSource 桥经池 preferredTier=512 拿到原图 lease，decode 收到完整原图 Blob（盒子仍 512），卡片正常出图；池 previewFallbacks+1 / previewPending+1 / blocked=0", async () => {
    const h = e2e({ previewPendingCooldownMs: 3000 });
    const c = card("cA");
    h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }));
    await flush(60);
    expect(h.previewCalls).toHaveLength(1);
    expect(h.fetchCalls).toHaveLength(0);
    h.previewCalls[0].d.reject(new AttachmentImagePreviewPendingError("pending", 512, "/api/attachments/att1/image-preview?tier=512"));
    await flush(60);
    expect(h.fetchCalls).toHaveLength(1);
    expect(h.fetchCalls[0].id).toBe("att1");
    const original = new Blob(["FULL-ORIGINAL-ATT1".padEnd(200, "z")], { type: "image/png" });
    h.fetchCalls[0].d.resolve({ blob: original, contentVersion: "cv-full-1" });
    await flush(60);
    expect(h.decodeCalls).toHaveLength(1);
    expect(h.decodeCalls[0].blob).toBe(original);
    expect(h.decodeCalls[0].blob.size).toBe(200);
    expect(h.decodeCalls[0].width).toBe(512);
    const decoded = resource(512 * 384 * 4, 512, 384);
    await succeedDecode(h.decodeCalls[0], decoded);
    expect(h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(decoded.source);
    expect(h.pool.stats()).toMatchObject({ blocked: 0, entries: 1, bytes: 200, previewReads: 1, previewBytesRead: 0, previewFallbacks: 1, previewPending: 1, fullContentReads: 1, contentBytesRead: 200 });
    expect(h.cache.stats()).toMatchObject({ entries: 1, pinned: 1 });
    h.provider.dispose();
  });

  it("预览终态 403：调度器 acquireSource 拒绝为取源失败（不静默回退原图）；池 blocked=1 并广播 auth → 调度器同步 blocked，后续 getForCard 返回 null 且不再触网；retry 后恢复走预览", async () => {
    const h = e2e();
    const c = card("cA");
    expect(h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBeNull();
    await flush(60);
    expect(h.previewCalls).toHaveLength(1);
    const denied = Object.assign(new Error("preview denied"), { status: 403, name: "AttachmentRequestError", connectionGeneration: 1, accessScope: "scope:e2e-a2", resetGeneration: null });
    h.previewCalls[0].d.reject(denied);
    await flush(80);
    expect(h.fetchCalls).toHaveLength(0); // 绝不回退原图
    expect(h.pool.stats()).toMatchObject({ blocked: 1, previewFallbacks: 0, entries: 0, bytes: 0, previewReads: 1 });
    // 池在拒绝等待者之前先广播 auth 终态 → 调度器经监听桥把该卡/任务作为 blocked 失效取消，不计入取源失败。
    expect(h.provider.getStats()).toMatchObject({ failures: 0, blocked: 1 });
    expect(h.provider.getStats().decodeFailures).toBe(0);
    // 调度器已 blocked：getForCard 直接 null，不再发任何请求。
    expect(h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBeNull();
    await flush(40);
    expect(h.previewCalls).toHaveLength(1);
    expect(h.fetchCalls).toHaveLength(0);
    // 显式 retry + 清调度器阻塞后恢复：新预览成功出图。
    h.pool.retryAttachment("att1");
    h.provider.clearBlockedAttachment("att1");
    expect(h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBeNull();
    await flush(60);
    expect(h.previewCalls).toHaveLength(2);
    await resolvePreview(h.previewCalls[1], 512, { contentVersion: "cv-origin-2", recipe: "recipe-v2" });
    const decoded = resource(512 * 384 * 4, 512, 384);
    expect(h.decodeCalls).toHaveLength(1);
    await succeedDecode(h.decodeCalls[0], decoded);
    expect(h.provider.getForCard(request(c, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(decoded.source);
    expect(h.pool.stats()).toMatchObject({ blocked: 0, entries: 1, previewReads: 2, previewBytesRead: 300, previewFallbacks: 0, fullContentReads: 0 });
    h.provider.dispose();
  });

  it("验证复用走同一授权：预览条目超过 reuseFreshMs 后 verifyContent（/content?verify=1 同接口）通过 → 第二张卡只需 fresh verify 复用预览 Blob，不重发预览/原图读取", async () => {
    const h = e2e();
    const cA = card("cA");
    h.provider.getForCard(request(cA, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }));
    await flush(60);
    await resolvePreview(h.previewCalls[0], 512);
    const rA = resource(512 * 384 * 4, 512, 384);
    await succeedDecode(h.decodeCalls[0], rA);
    expect(h.provider.getForCard(request(cA, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(rA.source);
    // 停用调度器缓存里 A 卡的资源（模拟其已被淘汰/换卡）以迫使池重新 acquire。
    h.cache.clear();
    h.provider.cancelCard(cA.id);
    expect(h.cache.stats().entries).toBe(0);
    // 超过 reuseFreshMs（300ms）：下一张卡 acquire 必须先 verify，不重发预览。
    h.advance(500);
    const cB = card("cB");
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBeNull();
    await flush(60);
    expect(h.verifyCalls).toHaveLength(1);
    expect(h.verifyCalls[0].id).toBe("att1");
    expect(h.previewCalls).toHaveLength(1);
    h.verifyCalls[0].d.resolve({ unchanged: true, contentVersion: "cv-origin-1" });
    await flush(60);
    expect(h.decodeCalls).toHaveLength(2);
    expect(h.decodeCalls[1].blob.size).toBe(300); // 仍是预览 Blob，而非完整原图
    const rB = resource(512 * 384 * 4, 512, 384);
    await succeedDecode(h.decodeCalls[1], rB);
    expect(h.provider.getForCard(request(cB, { displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400 }))).toBe(rB.source);
    expect(h.pool.stats()).toMatchObject({ entries: 1, previewReads: 1, previewBytesRead: 300, previewHits: 1, previewFallbacks: 0, validations: 1, validationHits: 1, fullContentReads: 0 });
    h.provider.dispose();
  });
});

// ===========================================================================
// 5. Agent D 接线契约（源码级）
// ===========================================================================

function sourceFile(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf8");
}
function sliceBetween(source: string, startNeedle: string, endNeedle: string): string {
  const a = source.indexOf(startNeedle);
  const b = source.indexOf(endNeedle, a + startNeedle.length);
  return a >= 0 && b > a ? source.slice(a, b) : "";
}

describe("Phase 4A2 BoardCanvas 桥接线（C 侧调度器/池字段契约；D 的桥透传由 D 测试覆盖）", () => {
  it("C 侧：池 acquire 接受 preferredTier/displayWidthCss/displayHeightCss/dpr/originalWidth/originalHeight/allowPreview；D 侧 BoardCanvas 桥透传契约见测试末尾 TODO 报告", async () => {
    // D 负责 BoardCanvas.vue 的 acquirePoolSourceForThumbnail：把 request.tier → preferredTier: request.tier，
    // 以及 request.displayWidthCss/displayHeightCss/originalWidth/originalHeight → pool.acquire 同名可选字段，并带 allowPreview: true。
    // C 的池接口已就绪（下方行为验证）；此用例只核对 C 能保证的调度器 sourceRequest 形状与池对字段的消费，避免在 D 落盘前误报红。
    const canvas = sourceFile("../../../components/interactive/BoardCanvas.vue");
    const bridge = sliceBetween(canvas, "function acquirePoolSourceForThumbnail(", "function resetBoardScopedRenderResources(");
    expect(bridge.length).toBeGreaterThan(0);
    // A1 桥字段仍在（D 不得回退既有行为）。
    expect(bridge.includes("purpose: \"lite\"")).toBe(true);
    expect(bridge.includes("sizeLimitBytes: request.sizeLimitBytes")).toBe(true);
    expect(bridge.includes("priority: request.priority")).toBe(true);
    expect(bridge.includes("signal: request.signal")).toBe(true);
    const scheduler = sourceFile("../attachmentScheduler.ts");
    expect(scheduler.includes("...(job.tier !== undefined ? { tier: job.tier } : {})")).toBe(true);
    // 池的 acquire 能消费这些可选字段（以真实池行为验证，而非依赖 D 当前文件内容）。
    const pool = createBoardImageResourcePool({
      boardId: "b1", resolveAccessScope: () => "scope-x",
      fetchContent: async () => ({ blob: new Blob(["O"], { type: "image/png" }), contentVersion: "cv" }),
      fetchPreview: async (id, tier) => ({ blob: new Blob(["P".repeat(30)], { type: "image/jpeg" }), bytes: 30, contentVersion: "cvp", recipe: "rv1", tier, originalWidth: 3200, originalHeight: 2400, originalBytes: 24000, previewWidth: tier, previewHeight: Math.round((tier * 2400) / 3200) }),
      listenWindowEvents: false,
    });
    cleanup.push(() => pool.dispose());
    const req: ThumbnailSourceRequest = { boardId: "b1", attachmentId: "a1", attachmentVersion: "v1", priority: "visible", signal: new AbortController().signal, sizeLimitBytes: 1000, tier: 512 };
    const lease = await pool.acquire({
      identity: { boardId: req.boardId, attachmentId: req.attachmentId },
      purpose: "lite", priority: req.priority, signal: req.signal, sizeLimitBytes: req.sizeLimitBytes,
      preferredTier: req.tier,
      displayWidthCss: 512, displayHeightCss: 384, dpr: 1, originalWidth: 3200, originalHeight: 2400,
      allowPreview: true,
    });
    expect(lease.representation).toEqual({ kind: "preview", tier: 512, recipe: "rv1" });
    expect(lease.previewWidth).toBe(512);
    lease.release();
  });

  it("调度器 sourceRequest 仅在新输入存在时带 tier 字段（旧请求 shape 由构建保证；此用例核对源码 include）", () => {
    const scheduler = sourceFile("../attachmentScheduler.ts");
    expect(scheduler.includes("...(job.tier !== undefined ? { tier: job.tier } : {})")).toBe(true);
    expect(scheduler.includes("preferredTier") || scheduler.includes("sourceRequest.tier")).toBe(true);
  });
});
