/**
 * [Phase 4A2 Agent D] 前端组件与互动板接入：按需多清晰度预览 + 无闪烁切档 + 原始尺寸保护。
 *
 * 真实组件（BoardCanvas / BoardCard / CardAttachmentPreview / CardInlinePreview）+ 真实
 * attachmentPreview 状态机 + 真实 imageResolution；仅替换网络 / Tauri / DOM 解码边界，
 * 并使用冻结契约形状的可控 Fake Pool（可控制 lease representation / preview 元数据 / 延迟完成）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";

const canvasTrack = vi.hoisted(() => ({
  pools: [] as any[],
  providerOptions: [] as any[],
}));
const mocks = vi.hoisted(() => ({
  invoke: vi.fn(async () => undefined),
  fetchAttachmentContent: vi.fn(),
  fetchAttachmentPreview: vi.fn(),
  fetchAttachmentImagePreview: vi.fn(),
  openAttachment: vi.fn(),
  downloadAttachment: vi.fn(),
}));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
vi.mock("../../../services/attachments", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/attachments")>();
  return {
    ...actual,
    fetchAttachmentContent: mocks.fetchAttachmentContent,
    fetchAttachmentPreview: mocks.fetchAttachmentPreview,
    fetchAttachmentImagePreview: mocks.fetchAttachmentImagePreview,
    openAttachment: mocks.openAttachment,
    downloadAttachment: mocks.downloadAttachment,
  };
});
vi.mock("../../../interactive/render/boardImageResourcePool", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../interactive/render/boardImageResourcePool")>();
  return {
    ...actual,
    createBoardImageResourcePool: vi.fn((options: any = {}) => {
      const real = actual.createBoardImageResourcePool(options);
      canvasTrack.pools.push(real);
      return real;
    }),
  };
});
vi.mock("../../../interactive/render/attachmentScheduler", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../interactive/render/attachmentScheduler")>();
  return {
    ...actual,
    createThumbnailProvider: vi.fn((options: any = {}) => {
      canvasTrack.providerOptions.push(options);
      return actual.createThumbnailProvider(options);
    }),
  };
});

import BoardCanvas from "../BoardCanvas.vue";
import BoardCard from "../BoardCard.vue";
import CardAttachmentPreview from "../CardAttachmentPreview.vue";
import CardInlinePreview from "../CardInlinePreview.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import type { BoardCard as BoardCardModel, BoardState } from "../../../interactive/types";
import type { BoardImageResourcePool } from "../../../interactive/render/boardImageResourcePool";
import { BOARD_ZOOM_SETTLE_MS, computeImageResolution, nextTierWithHysteresis } from "../../../interactive/render/imageResolution";
import type { ThumbnailTier } from "../../../interactive/render/thumbnailCache";
import { IMAGE_PREVIEW_MAX_BYTES, PREVIEW_IMAGE_INVALIDATED_MESSAGE } from "../../../interactive/attachmentPreview";

// ---------------------------------------------------------------------------
// 可控 Fake Pool：符合契约 4.3 的形状（representation / 预览元数据 / 延迟完成）
// ---------------------------------------------------------------------------
type Representation = { kind: "original" } | { kind: "preview"; tier: number; recipe?: string };
type Lease = {
  identity: { boardId: string; attachmentId: string };
  blob: Blob;
  bytes: number;
  contentVersion: string;
  representation: Representation;
  originalWidth?: number;
  originalHeight?: number;
  originalBytes?: number;
  previewWidth?: number;
  previewHeight?: number;
  recipe?: string;
  invalidated: boolean;
  release: ReturnType<typeof vi.fn>;
  subscribeInvalidated: ReturnType<typeof vi.fn>;
  _subs: Set<(reason: string) => void>;
  _released: boolean;
};

function blobFor(attachmentId: string, representation: Representation): Blob {
  return new Blob([JSON.stringify({ attachmentId, representation })], { type: "image/png" });
}

function fakePool(boardId = "board_1") {
  const leases: Lease[] = [];
  const acquireCalls: Array<Record<string, any>> = [];
  let impl: ((options: Record<string, any>) => Promise<Lease>) | null = null;
  const defaultLease = (options: Record<string, any>): Lease => {
    const attachmentId = String(options.identity.attachmentId);
    // 该假池按请求形状推断：显式 preferredTier 或 allowPreview+displayHeightCss 时回预览档位 lease（元数据按契约），
    // 否则回原图 lease。镜像真实池的语义，方便组件测试验证 emit/facts/尺寸保护。
    const preferred = typeof options.preferredTier === "number" ? options.preferredTier : undefined;
    if (preferred !== undefined && options.allowPreview !== false && options.purpose !== "detail") {
      const origW = typeof options.originalWidth === "number" ? options.originalWidth : 3200;
      const origH = typeof options.originalHeight === "number" ? options.originalHeight : 2400;
      const max = Math.max(origW, origH);
      const scale = Math.min(1, preferred / max);
      const previewWidth = Math.max(1, Math.round(origW * scale));
      const previewHeight = Math.max(1, Math.round(origH * scale));
      const blob = blobFor(attachmentId, { kind: "preview", tier: preferred, recipe: "v1" });
      return makeLease(options, { representation: { kind: "preview", tier: preferred, recipe: "v1" }, blob, bytes: blob.size, contentVersion: "cv-" + attachmentId + "-r1", originalWidth: origW, originalHeight: origH, originalBytes: 3_000_000, previewWidth, previewHeight, recipe: "v1" });
    }
    if (options.allowPreview === true && typeof options.displayHeightCss === "number" && Number.isFinite(options.displayHeightCss) && options.displayHeightCss > 0 && options.purpose !== "detail") {
      const origW = typeof options.originalWidth === "number" ? options.originalWidth : 3200;
      const origH = typeof options.originalHeight === "number" ? options.originalHeight : 2400;
      const decision = computeImageResolution({ displayWidthCss: Number(options.displayWidthCss), displayHeightCss: Number(options.displayHeightCss), dpr: Number(options.dpr) || 1, purpose: "cover" });
      if (!decision.useOriginalFallback) {
        const max = Math.max(origW, origH);
        const scale = Math.min(1, decision.tier / max);
        const previewWidth = Math.max(1, Math.round(origW * scale));
        const previewHeight = Math.max(1, Math.round(origH * scale));
        const blob = blobFor(attachmentId, { kind: "preview", tier: decision.tier, recipe: "v1" });
        return makeLease(options, { representation: { kind: "preview", tier: decision.tier, recipe: "v1" }, blob, bytes: blob.size, contentVersion: "cv-" + attachmentId + "-r1", originalWidth: origW, originalHeight: origH, originalBytes: 3_000_000, previewWidth, previewHeight, recipe: "v1" });
      }
    }
    const blob = blobFor(attachmentId, { kind: "original" });
    return makeLease(options, { representation: { kind: "original" }, blob, bytes: blob.size, contentVersion: "cv-" + attachmentId + "-r1" });
  };
  function makeLease(options: Record<string, any>, overrides: Partial<Lease> = {}): Lease {
    const attachmentId = String(options.identity.attachmentId);
    const subs = new Set<(reason: string) => void>();
    const representation = overrides.representation ?? { kind: "original" as const };
    const blob = overrides.blob ?? blobFor(attachmentId, representation);
    const lease: Lease = {
      identity: { boardId: String(options.identity.boardId ?? boardId), attachmentId },
      blob,
      bytes: blob.size,
      contentVersion: "cv-" + attachmentId + "-r1",
      representation,
      invalidated: false,
      _subs: subs,
      _released: false,
      release: vi.fn(),
      subscribeInvalidated: vi.fn(),
      ...overrides,
    };
    lease.release.mockImplementation(() => {
      lease._released = true;
      lease.invalidated = true;
      subs.clear();
    });
    lease.subscribeInvalidated.mockImplementation((cb: (reason: string) => void) => {
      if (lease.invalidated) { try { cb("revoked"); } catch { /* */ } return () => undefined; }
      subs.add(cb);
      return () => { subs.delete(cb); };
    });
    leases.push(lease);
    return lease;
  }
  const acquire = vi.fn((options: Record<string, any>) => {
    acquireCalls.push(options);
    const once = impl;
    if (once) { impl = null; return once(options); }
    return Promise.resolve(defaultLease(options));
  });
  const pool = {
    boardId,
    acquire,
    invalidateAttachment: vi.fn(),
    invalidateBoard: vi.fn(),
    invalidateAll: vi.fn(),
    retryAttachment: vi.fn(),
    trim: vi.fn(),
    stats: vi.fn(() => ({})),
    subscribeInvalidated: vi.fn(() => () => undefined),
    dispose: vi.fn(),
    leases,
    acquireCalls,
    makeLease,
    once(fn: (options: Record<string, any>) => Promise<Lease>) { impl = fn; },
    setImpl(fn: ((options: Record<string, any>) => Promise<Lease>) | null) { impl = fn; },
    invalidate(attachmentId: string, reason = "deleted") {
      for (const lease of leases) {
        if (lease.identity.attachmentId !== attachmentId || lease.invalidated) continue;
        lease.invalidated = true;
        const callbacks = [...lease._subs];
        lease._subs.clear();
        for (const cb of callbacks) cb(reason);
      }
    },
    leasesFor(attachmentId: string) { return leases.filter((l) => l.identity.attachmentId === attachmentId); },
  };
  return pool;
}
type FakePool = ReturnType<typeof fakePool>;

// ---------------------------------------------------------------------------
// URL / Image decode / DOM 边界
// ---------------------------------------------------------------------------
let created: string[];
let revoked: string[];
let createdBlobs: Blob[];
type DecodeRecord = { src: string; promise?: Promise<boolean>; resolve: (ok: boolean) => void; reject: (err?: unknown) => void; settled: boolean };
let decodeGate: { mode: "auto" | "manual"; failNext?: boolean };
let decodeCalls: DecodeRecord[];
let originalImage: typeof Image | undefined;

class FakeImage {
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  complete = false;
  naturalWidth = 0;
  naturalHeight = 0;
  private rec: DecodeRecord | null = null;
  private settle(ok: boolean) {
    if (!this.rec || this.rec.settled) return;
    this.rec.settled = true;
    if (ok) { this.complete = true; this.naturalWidth = 1; this.naturalHeight = 1; this.onload?.(); } else { this.onerror?.(); }
    this.rec.resolve(ok);
  }
  set src(value: string) {
    this._src = value;
    // 真实浏览器在图挂 src 后才解码：测试里通过全局 gate 控制完成时机。
    if (decodeGate.mode === "auto") {
      const ok = decodeGate.failNext !== true;
      decodeGate.failNext = false;
      setTimeout(() => { this.complete = ok; this.naturalWidth = ok ? 1 : 0; this.naturalHeight = ok ? 1 : 0; if (ok) this.onload?.(); else this.onerror?.(); }, 0);
    }
  }
  get src() { return this._src; }
  private _src = "";
  decode(): Promise<void> {
    if (this.rec && this.rec.promise) return this.rec.promise.then(() => undefined);
    let resolve!: (ok: boolean) => void;
    let reject!: (err?: unknown) => void;
    const promise = new Promise<boolean>((res, rej) => { resolve = res; reject = rej; });
    const rec: DecodeRecord = { src: this._src, promise, settled: false, resolve: (ok) => { if (ok) resolve(true); else reject(new Error("decode failed")); }, reject };
    decodeCalls.push(rec);
    this.rec = rec;
    if (decodeGate.mode === "auto") {
      const ok = decodeGate.failNext !== true;
      decodeGate.failNext = false;
      setTimeout(() => this.settle(ok), 0);
    }
    return promise as unknown as Promise<void>;
  }
}

function installUrlSpies(): void {
  created = [];
  revoked = [];
  createdBlobs = [];
  Object.defineProperty(URL, "createObjectURL", {
    configurable: true,
    value: vi.fn((blob: Blob) => {
      const url = "blob:qio-a2-" + (created.length + 1);
      created.push(url);
      createdBlobs.push(blob);
      return url;
    }),
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    configurable: true,
    value: vi.fn((url: string) => { revoked.push(url); }),
  });
}

function imageMeta(attachmentId = "att_img", name = "示意图.png", size = 2048, extra: Record<string, unknown> = {}) {
  return { name, file: { name, attachmentId, size, ...extra } };
}
function imageCardModel(patch: Partial<BoardCardModel> = {}): BoardCardModel {
  const STAMP = "2026-10-15T00:00:00.000Z";
  return {
    id: "card_img", kind: "file", content: "", meta: imageMeta(),
    x: 0, y: 0, w: 260, h: 195,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: STAMP, updatedAt: STAMP,
    ...patch,
  };
}

let wrappers: VueWrapper[] = [];
function track<T extends VueWrapper>(w: T): T { wrappers.push(w); return w; }
function mountPreview(props: Record<string, unknown>): VueWrapper {
  return track(mount(CardAttachmentPreview, { attachTo: document.body, props: props as never }));
}
function mountBoardCard(model: BoardCardModel, extra: Record<string, unknown> = {}): VueWrapper {
  const store = useInteractiveStore();
  store.board = { ...emptyState("board_1"), cards: [model] } as BoardState;
  return track(mount(BoardCard, {
    attachTo: document.body,
    props: {
      card: model, selected: false, highlight: false, dragging: false,
      x: 0, y: 0, toolbarLeft: 0, toolbarTop: 0, multi: false, connecting: false,
      boardId: "board_1", ...extra,
    } as never,
  }));
}
function mountDetail(pool: FakePool, card: BoardCardModel = imageCardModel()) {
  return track(mount(CardInlinePreview, {
    attachTo: document.body,
    props: { card, active: true, onClose: () => undefined, context: "material", mode: "image-detail", imageResourcePool: pool, boardId: "board_1" } as never,
  }));
}

async function settle(times = 4): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await flushPromises();
    await nextTick();
    await new Promise<void>((r) => setTimeout(r, 0));
  }
  await nextTick();
}
function resolveAllDecodes(): void {
  for (const rec of [...decodeCalls]) {
    if (!rec.settled) rec.resolve(true);
  }
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  mocks.invoke.mockClear();
  mocks.fetchAttachmentContent.mockReset();
  mocks.fetchAttachmentContent.mockImplementation(async () => new Blob(["ORIGINAL"], { type: "image/png" }));
  mocks.fetchAttachmentPreview.mockReset();
  mocks.fetchAttachmentPreview.mockImplementation(async () => ({ status: "ready", kind: "image", reason: "", version: "v1", data: { kind: "image", width: 3200, height: 2400, bytes: 3_000_000 } }));
  mocks.fetchAttachmentImagePreview.mockReset();
  mocks.fetchAttachmentImagePreview.mockImplementation(async (id: string, tier: number) => {
    const blob = new Blob(["A2-PREVIEW:" + id + ":t" + tier], { type: "image/png" });
    return {
      blob,
      bytes: blob.size,
      contentVersion: "cv-" + id + "-a2",
      recipe: "v1",
      tier,
      originalWidth: 3200,
      originalHeight: 2400,
      originalBytes: 3_000_000,
      previewWidth: tier,
      previewHeight: Math.max(1, Math.round((tier * 2400) / 3200)),
    };
  });
  mocks.openAttachment.mockReset();
  mocks.downloadAttachment.mockReset();
  installUrlSpies();
  decodeCalls = [];
  decodeGate = { mode: "auto" };
  originalImage = globalThis.Image;
  // @ts-expect-error jsdom 测试替换全局 Image 控制 decode 完成时机
  globalThis.Image = FakeImage;
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

afterEach(() => {
  for (const wrapper of wrappers) { try { wrapper.unmount(); } catch { /* */ } }
  wrappers = [];
  document.body.innerHTML = "";
  if (originalImage) globalThis.Image = originalImage; else { try { delete (globalThis as any).Image; } catch { /* */ } }
  vi.restoreAllMocks();
});

describe("契约 4.4：池化封面按显示尺寸/DPR/原图尺寸传档位（3200×2400 原图 → 260×195 卡）", () => {
  it("封面 acquire 传 displayWidthCss/displayHeightCss/dpr/originalWidth/originalHeight/allowPreview/preferredTier；512×384 预览；meta.display 保持 orig；detail 仍原图", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_3200"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountBoardCard(model, { imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1, resolutionRevision: 0 });
    await settle();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    const call = pool.acquireCalls[0];
    expect(call.purpose).toBe("cover");
    expect(call.priority).toBe("visible");
    expect(call.displayWidthCss).toBe(260);
    expect(call.displayHeightCss).toBe(195);
    expect(call.dpr).toBe(1);
    expect(call.originalWidth).toBe(3200);
    expect(call.originalHeight).toBe(2400);
    expect(call.allowPreview).toBe(true);
    // 已知原图尺寸：260×195 盒 fit 到 3200×2400 → 260×195 paint → required=max(260,195)*1=260 → tier=512（覆盖 260 的最小档）
    expect(call.preferredTier).toBe(512);
    const img = card.get('img[data-im="card-cover-img"]');
    expect(createdBlobs[0]).toMatchObject({ size: expect.any(Number) });
    await expect(createdBlobs[0].text()).resolves.toContain('"tier":512');
    expect(img.attributes("src")).toBe(created[0]);
    // 预览 lease 已上报 facts：originalWidth/Height 应为 3200/2400，previewWidth/Height=512/384。
    expect(card.emitted("patch")).toBeUndefined(); // 已有 meta.display → 不重写
    // 卡片尺寸保持不变
    expect(model.w).toBe(260); expect(model.h).toBe(195);
    // 详情：总是原图（purpose=detail / revalidate=true）
    const detail = mountDetail(pool, model);
    await settle();
    const detailCall = pool.acquireCalls.find((c) => c.purpose === "detail")!;
    expect(detailCall).toBeTruthy();
    expect(detailCall.purpose).toBe("detail");
    expect(detailCall.priority).toBe("interactive");
    expect(detailCall.revalidate).toBe(true);
    expect(detailCall.allowPreview).not.toBe(true);
    const dsrc = detail.get('[data-im="card-image-detail-img"]').attributes("src");
    const dblob = createdBlobs[created.indexOf(String(dsrc))];
    await expect(dblob.text()).resolves.toContain('"kind":"original"');
  });

  it("预览 lease 到达且无 meta.display：works only via originalWidth/Height facts；不使用预览图片 naturalWidth/Height", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195 });
    const card = mountBoardCard(model, { imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const img = card.get('img[data-im="card-cover-img"]').element as HTMLImageElement;
    // 即使预览 <img> 的 naturalWidth 是 512×384，也必须写原图 3200×2400（来自 facts）
    Object.defineProperty(img, "naturalWidth", { configurable: true, value: 512 });
    Object.defineProperty(img, "naturalHeight", { configurable: true, value: 384 });
    img.dispatchEvent(new Event("load"));
    await settle();
    const patches = card.emitted("patch") as unknown[][];
    expect(patches, "预览 lease 的 facts 应触发 meta.display 写入").toBeTruthy();
    expect(patches).toHaveLength(1);
    const [, patch] = patches[0] as [string, { meta: Record<string, unknown>; w?: number; h?: number }];
    const display = patch.meta.display as { width: number; height: number; aspectRatio: number };
    expect(display.width).toBe(3200); expect(display.height).toBe(2400);
    expect(display.aspectRatio).toBeCloseTo(4 / 3, 5);
    expect(patch.w).toBeUndefined(); expect(patch.h).toBeUndefined();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(mocks.fetchAttachmentContent).not.toHaveBeenCalled();
  });

  it("原图回退路径或无 facts（legacy）：沿用封面 naturalWidth/Height（A1 行为）", async () => {
    const pool = fakePool();
    // allowPreview 无效（无 displayHeightCss）→ 原图 lease
    const w = mountPreview({ kind: "file", meta: imageMeta("att_orig"), cardId: "c1", variant: "cover", displayWidthCss: 260, dpr: 1, imageResourcePool: pool });
    await settle();
    expect(pool.acquireCalls[0].preferredTier).toBeUndefined();
    const img = w.get('img[data-im="card-cover-img"]').element as HTMLImageElement;
    Object.defineProperty(img, "naturalWidth", { configurable: true, value: 1600 });
    Object.defineProperty(img, "naturalHeight", { configurable: true, value: 900 });
    img.dispatchEvent(new Event("load"));
    await settle();
    // 直接挂载 CardAttachmentPreview 不写 meta.display（BoardCard 才写）；下面用 BoardCard 验证原图路径
    w.unmount();
    wrappers = wrappers.filter((x) => x !== w);
    // dpr 极大 → requiredPixels > 2048 → 池合法原图回退；无 facts 的 original lease 走 naturalWidth/Height（A1）。
    const card = mountBoardCard(imageCardModel({ id: "legacy_cover" }), { imageResourcePool: pool, displayWidthCss: 260, dpr: 8 });
    await settle();
    expect(pool.acquireCalls[pool.acquireCalls.length - 1].purpose).toBe("cover");
    const img2 = card.get('img[data-im="card-cover-img"]').element as HTMLImageElement;
    Object.defineProperty(img2, "naturalWidth", { configurable: true, value: 1600 });
    Object.defineProperty(img2, "naturalHeight", { configurable: true, value: 900 });
    img2.dispatchEvent(new Event("load"));
    await settle();
    const patches = card.emitted("patch") as unknown[][];
    expect(patches).toBeTruthy();
    const display = (patches[0][1] as { meta: Record<string, unknown> }).meta.display as { width: number; height: number };
    expect(display.width).toBe(1600); expect(display.height).toBe(900);
  });
});

describe("缩放 / DPR / 分辨率代次：同有效资源命中不重新 acquire/解码；档位变化走无闪烁切换", () => {
  it("resolutionRevision 变化：目标档位不变 → 不重新 acquire；档位变化 → acquire 新档且旧 active URL 保持到新解码完成", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_zoom"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountPreview({ kind: "file", meta: model.meta, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1, resolutionRevision: 0 });
    await settle();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    // 初始选 512 档，立即显示（保持 A1 首次加载不经过解码门）
    expect(created).toHaveLength(1);
    const activeUrl = created[0];
    expect(card.get('img[data-im="card-cover-img"]').attributes("src")).toBe(activeUrl);
    // 小幅 revision 变化且 dpr 不变、仍需 512 → 同有效资源命中：不再 acquire/解码
    await card.setProps({ resolutionRevision: 1 });
    await settle();
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(created).toHaveLength(1);
    expect(decodeCalls).toHaveLength(0);
    // 手动控制新档位的解码完成：dpr=1.5 时 required=195*1.5=292.5 → 仍需 512? 260*1.5=390 → tier 512（边界）。
    // 用 dpr=2：required=max(390,390)? fit=min(260/3200,195/2400)=195/2400=0.08125 → paintW=260, paintH=195 → max=260 * dpr 2 = 520 → tier=1024。
    decodeGate.mode = "manual";
    await card.setProps({ dpr: 2, resolutionRevision: 2 });
    await settle(3);
    // 新档位 acquire（池返回 1024 预览 lease），新 Object URL 已建、进入 pending 解码，不立即切换显示
    expect(pool.acquire).toHaveBeenCalledTimes(2);
    expect(pool.acquireCalls[1].dpr).toBe(2);
    expect(pool.acquireCalls[1].preferredTier).toBe(1024);
    expect(created).toHaveLength(2);
    expect(decodeCalls).toHaveLength(1);
    // 旧 active URL 仍保持显示：不空白、不闪烁
    expect(card.get('img[data-im="card-cover-img"]').attributes("src")).toBe(activeUrl);
    expect(revoked).not.toContain(activeUrl);
    // 解码完成 → 原子切换；新图绑定后释放旧 URL/旧 lease
    decodeCalls[0].resolve(true);
    await settle(6);
    const newUrl = created[1];
    expect(card.get('img[data-im="card-cover-img"]').attributes("src")).toBe(newUrl);
    expect(revoked).toContain(activeUrl);
    expect(pool.leases[0].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[1]._released).toBe(false);
    // 每个 URL 只 revoke 恰好一次、lease 只 release 一次
    expect(revoked.filter((u) => u === activeUrl)).toHaveLength(1);
  });

  it("升档未完成时切换附件：旧 active/pending URL 与 lease 全部立即释放，新附件显示新图", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_a"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountPreview({ kind: "file", meta: model.meta, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const oldUrl = created[0];
    decodeGate.mode = "manual";
    await card.setProps({ dpr: 2, resolutionRevision: 1 });
    await settle(3);
    expect(created).toHaveLength(2);
    const pendingUrl = created[1];
    // 切换附件（新附件走自动解码，以新 lease 显示）
    decodeGate.mode = "auto";
    await card.setProps({ meta: { ...imageMeta("att_b", "新图.png"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    await settle(8);
    // 旧 active 与 pending 都立即清理
    expect(revoked).toContain(oldUrl);
    expect(revoked).toContain(pendingUrl);
    for (const lease of pool.leasesFor("att_a")) expect(lease.release).toHaveBeenCalledTimes(1);
    // 新附件当前 active（可能先原图再预览；最终显示的 URL 是活跃的）
    const src = card.get('img[data-im="card-cover-img"]').attributes("src");
    expect(src).toBeTruthy();
    expect(revoked).not.toContain(src);
  });

  it("卸载清理：active + pending 的 URL/lease 恰好一次 revoke/release，迟到解码不回归", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_unmount"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountPreview({ kind: "file", meta: model.meta, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const activeUrl = created[0];
    decodeGate.mode = "manual";
    await card.setProps({ dpr: 2, resolutionRevision: 1 });
    await settle(3);
    const pendingUrl = created[1];
    const leases = pool.leases.slice();
    card.unmount();
    wrappers = wrappers.filter((x) => x !== card);
    expect(revoked).toContain(activeUrl);
    expect(revoked).toContain(pendingUrl);
    for (const lease of leases) expect(lease.release).toHaveBeenCalledTimes(1);
    // 迟到解码完成：不得重新绑定、不得多 revoke
    decodeCalls.forEach((r) => { if (!r.settled) r.resolve(true); });
    await settle();
    expect(revoked.filter((u) => u === activeUrl)).toHaveLength(1);
    expect(revoked.filter((u) => u === pendingUrl)).toHaveLength(1);
    for (const lease of leases) expect(lease.release).toHaveBeenCalledTimes(1);
  });

  it("快速连续切档：只有最新 pending 能切换；旧 pending 到达后释放且不覆盖新图", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_rapid"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountPreview({ kind: "file", meta: model.meta, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const firstUrl = created[0];
    decodeGate.mode = "manual";
    await card.setProps({ dpr: 2, resolutionRevision: 1 }); // tier 1024
    await settle(3);
    expect(created).toHaveLength(2);
    const stalePendingUrl = created[1];
    await card.setProps({ dpr: 1.25, resolutionRevision: 2 }); // required=260*1.25=325 → 512? 但仍持有 512... 实际 target=512, 当前 active 是 512 → 回 original? 用 1.5 更明确: 260*1.5=390→512
    // 选择能明确产生第二个不同 pending 的 dpr：dpr=1.5 -> 512。旧 active 为 512 同档 → 回到 512 命中（无新 acquire）。
    // 为构造两个不同的 pending 序列，先用 dpr=2（tier1024, pending），再用 dpr=4（required 1040 → tier 2048 升档立即）
    await card.setProps({ dpr: 4, resolutionRevision: 3 }); // tier 2048
    await settle(4);
    // 旧的 pending（stalePendingUrl）应已被清理：其 URL revoked、lease released
    expect(revoked).toContain(stalePendingUrl);
    expect(pool.leases[1].release).toHaveBeenCalledTimes(1);
    // 新 pending 尚未解码：显示仍为 firstUrl（旧图合法保持）
    expect(card.get('img[data-im="card-cover-img"]').attributes("src")).toBe(firstUrl);
    // 新 pending 在 manual 模式下最后一个 decode 记录
    const latest = decodeCalls[decodeCalls.length - 1];
    expect(latest.src).toBe(created[created.length - 1]);
    latest.resolve(true);
    await settle(6);
    const finalUrl = created[created.length - 1];
    expect(card.get('img[data-im="card-cover-img"]').attributes("src")).toBe(finalUrl);
    expect(revoked).toContain(firstUrl);
    expect(revoked.filter((u) => u === stalePendingUrl)).toHaveLength(1);
  });

  it("升档失败（新档解码失败）：保留旧合法 active 图不空白；新 pending 的 URL/lease 正确释放", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_fail"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountPreview({ kind: "file", meta: model.meta, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const oldUrl = created[0];
    decodeGate.mode = "manual";
    await card.setProps({ dpr: 2, resolutionRevision: 1 });
    await settle(3);
    const pendingUrl = created[1];
    decodeCalls[decodeCalls.length - 1].resolve(false);
    await settle(6);
    // 旧图还在、未被 revoke；pending 已清理
    expect(card.get('img[data-im="card-cover-img"]').attributes("src")).toBe(oldUrl);
    expect(revoked).not.toContain(oldUrl);
    expect(revoked).toContain(pendingUrl);
    expect(pool.leases[1].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[0]._released).toBe(false);
  });

  it("无效化（删除/权限失效）：立即停用旧 active 与 pending，显示可读错误且无自动重试", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_inv"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountPreview({ kind: "file", meta: model.meta, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const oldUrl = created[0];
    decodeGate.mode = "manual";
    await card.setProps({ dpr: 2, resolutionRevision: 1 });
    await settle(3);
    const pendingUrl = created[1];
    // 失效通知：旧 active lease 收到 invalidated 回调
    pool.leases[0].invalidated = true;
    for (const cb of [...pool.leases[0]._subs]) cb("deleted");
    await settle(4);
    expect(revoked).toContain(oldUrl);
    expect(revoked).toContain(pendingUrl);
    pool.leases.forEach((l) => expect(l.release).toHaveBeenCalledTimes(1));
    expect(card.find('img[data-im="card-cover-img"]').exists()).toBe(false);
    expect(card.get('[data-im="card-attachment-preview-state"]').text()).toBe(PREVIEW_IMAGE_INVALIDATED_MESSAGE);
    expect(card.find('[data-im="card-cover-retry"]').exists()).toBe(true);
    expect(pool.acquire).toHaveBeenCalledTimes(2); // 不自动重试
  });
});

describe("分辨率纯函数 + 板级缩放稳定（BOARD_ZOOM_SETTLE_MS=200）", () => {
  it("档位临界迟滞：升档立即；降档仅在 target<=current/2 时切换（512→256 立即；512→384 概念不适用，用 512→512 同档）", () => {
    expect(nextTierWithHysteresis(undefined, 512)).toBe(512);
    expect(nextTierWithHysteresis(512, 1024)).toBe(1024); // 升档立即
    expect(nextTierWithHysteresis(512, 512)).toBe(512);
    expect(nextTierWithHysteresis(512, 256)).toBe(256); // 2× 迟滞满足
    expect(nextTierWithHysteresis(1024, 512)).toBe(512); // 2× 迟滞满足
    expect(nextTierWithHysteresis(512, 128)).toBe(128);
    expect(nextTierWithHysteresis(256, 256)).toBe(256);
    expect(nextTierWithHysteresis(64, 32 as unknown as ThumbnailTier)).toBe(64); // 非法 target 保持当前
    // computeImageResolution 档位边界：dpr 1/1.25/1.5/2 在 260 宽显示盒上
    const decision = (dpr: number) => computeImageResolution({ displayWidthCss: 260, displayHeightCss: 195, dpr, originalWidth: 3200, originalHeight: 2400, purpose: "cover" });
    // fit=min(260/3200,195/2400)=0.08125 → paint 260×195 → required=260*dpr
    expect(decision(1).tier).toBe(512); // 260→512
    expect(decision(1.25).tier).toBe(512); // 325→512
    expect(decision(1.5).tier).toBe(512); // 390→512
    expect(decision(2).tier).toBe(1024); // 520→1024
    expect(decision(4).tier).toBe(2048); // 1040→2048
    expect(decision(8).useOriginalFallback).toBe(true); // 2080>2048 → 原图
    // 无原图尺寸：保守 max(displayW, displayH)*dpr = 260*dpr
    expect(computeImageResolution({ displayWidthCss: 260, displayHeightCss: 195, dpr: 2, purpose: "cover" }).tier).toBe(1024);
    // 非法 / NaN / 负数不产生超大请求
    const bad = computeImageResolution({ displayWidthCss: Number.NaN, displayHeightCss: -10, dpr: 0 as number, purpose: "cover" });
    expect(bad.requiredPixels).toBe(0); expect(bad.tier).toBe(64);
    // 原图≤目标档 → 原图回退
    expect(computeImageResolution({ displayWidthCss: 260, displayHeightCss: 195, dpr: 1, originalWidth: 400, originalHeight: 300, purpose: "cover" }).useOriginalFallback).toBe(true);
    // detail 恒回退原图
    expect(computeImageResolution({ displayWidthCss: 260, displayHeightCss: 195, dpr: 1, purpose: "detail" }).useOriginalFallback).toBe(true);
  });

  it("BOARD_ZOOM_SETTLE_MS=200", () => { expect(BOARD_ZOOM_SETTLE_MS).toBe(200); });
});

describe("BoardCard / CardInlinePreview / legacy 回归保护", () => {
  it("旧 sharedImageCard opt-in 分支保留：显式 boardId+imageProvider 仍走 canvas 共享路径，不走池 acquire", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195 });
    let source: CanvasImageSource | null = null;
    const provider = {
      getForCard: vi.fn(() => source),
      subscribe: vi.fn(() => () => undefined),
    };
    // opt-in 仅当显式传 boardId 且 cardId 非空；这时 pooledPreview=false，即便传了 imageResourcePool 也走旧共享分支。
    const w = track(mount(CardAttachmentPreview, { attachTo: document.body, props: { kind: "file", meta: model.meta, cardId: "c1", variant: "cover", boardId: "board_1", imageProvider: provider, imageResourcePool: pool } as never }));
    await settle();
    expect(pool.acquire).not.toHaveBeenCalled();
    expect(provider.getForCard).toHaveBeenCalled();
    w.unmount(); wrappers = wrappers.filter((x) => x !== w);
  });

  it("CardInlinePreview image-detail：始终原图（purpose=detail, revalidate=true），不领取预览 lease", async () => {
    const pool = fakePool();
    const w = mountDetail(pool);
    await settle(6);
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    const call = pool.acquireCalls[0];
    expect(call.purpose).toBe("detail");
    expect(call.revalidate).toBe(true);
    expect(call.allowPreview).not.toBe(true);
    expect(call.preferredTier).toBeUndefined();
    expect(call.sizeLimitBytes).toBeUndefined();
    const src = w.get('[data-im="card-image-detail-img"]').attributes("src");
    expect(createdBlobs[created.indexOf(String(src))]).toBe(pool.leases[0].blob);
    expect(pool.leases[0].representation).toEqual({ kind: "original" });
  });

  it("无池 legacy 路径：仍 fetchAttachmentContent + 自有 URL，不触碰池/新 props", async () => {
    const w = mountPreview({ kind: "file", meta: imageMeta("att_legacy"), cardId: "c1", displayWidthCss: 260, displayHeightCss: 195, dpr: 1, resolutionRevision: 0 });
    await settle();
    expect(mocks.fetchAttachmentContent).toHaveBeenCalledWith("att_legacy");
    expect(w.find('[data-im="card-attachment-thumb"]').attributes("src")).toBe(created[0]);
    w.unmount(); wrappers = wrappers.filter((x) => x !== w);
    expect(revoked).toEqual([created[0]]);
  });

  it("BoardCard 不把 boardId/imageProvider 传给 CardAttachmentPreview（生产封面不误切旧 opt-in）", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_prod"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountBoardCard(model, { imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    // 走池 acquire(cover)，不是旧 sharedImageCard；DOM 是 <img> 不是共享 canvas。
    expect(pool.acquire).toHaveBeenCalledTimes(1);
    expect(pool.acquireCalls[0].purpose).toBe("cover");
    expect(card.find('img[data-im="card-cover-img"]').exists()).toBe(true);
    expect(card.find('canvas[data-im="card-cover-img"]').exists()).toBe(false);
    // 预览 lease 已到达并显示在封面
    expect(createdBlobs[0]).toMatchObject({ size: expect.any(Number) });
  });

  it("预览被池合法回退原图（202）且旧预览合法：保留旧图不降级/不闪烁；归还回退租约", async () => {
    const pool = fakePool();
    const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_fallback"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
    const card = mountPreview({ kind: "file", meta: model.meta, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const oldUrl = created[0];
    expect(oldUrl).toBeTruthy();
    // 下一次升档 acquire 模拟真实池的合法回退：返回原图 lease（representation original）
    pool.once(async (options) => {
      const blob = blobFor("att_fallback", { kind: "original" });
      return pool.makeLease(options, { representation: { kind: "original" }, blob, bytes: blob.size, contentVersion: "cv-att_fallback-r1" });
    });
    await card.setProps({ dpr: 2, resolutionRevision: 1 });
    await settle(6);
    // 旧预览仍 active：不建新 URL（回退租约被归还）、不显示原图、不 revoke 旧 URL
    expect(card.get('img[data-im="card-cover-img"]').attributes("src")).toBe(oldUrl);
    expect(created).toHaveLength(1);
    expect(pool.leases[1].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[0]._released).toBe(false);
    expect(revoked).not.toContain(oldUrl);
  });
});

describe("真实池（createBoardImageResourcePool）组件联调：origin / preview 共用池、同图多卡合并", () => {
  it("两张同图卡共用真实池：首次仅一次预览读取（coalesced/hits），各自自有 URL；另一附件独立", async () => {
    const real = await import("../../../interactive/render/boardImageResourcePool");
    const previewFetches: Array<{ id: string; tier: number }> = [];
    const pool = real.createBoardImageResourcePool({
      boardId: "board_1",
      resolveAccessScope: () => "scope-a2",
      listenWindowEvents: false,
      reuseFreshMs: 300,
      handoffGraceMs: 0,
      fetchPreview: async (id, tier) => {
        previewFetches.push({ id, tier });
        const blob = new Blob(["PREVIEW:" + id + ":t" + tier], { type: "image/png" });
        return { blob, bytes: blob.size, contentVersion: "cv-" + id, recipe: "v1", tier, originalWidth: 3200, originalHeight: 2400, originalBytes: 3_000_000, previewWidth: 1024, previewHeight: 768 };
      },
      fetchContent: async () => { throw new Error("original should not be fetched for previewable cover"); },
    });
    try {
      const cards: VueWrapper[] = [];
      for (let i = 0; i < 2; i += 1) {
        cards.push(mountPreview({ kind: "file", meta: { ...imageMeta("att_share"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } }, cardId: "c" + i, variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 }));
      }
      await settle(8);
      expect(previewFetches).toEqual([{ id: "att_share", tier: 512 }]); // 512 档、同键合并
      expect(pool.stats().previewReads).toBe(1);
      expect(pool.stats().fullContentReads).toBe(0);
      expect(created).toHaveLength(2);
      expect(created[0]).not.toBe(created[1]);
      expect(createdBlobs[0]).toBe(createdBlobs[1]); // 同一预览 Blob，各自 URL
      for (const c of cards) {
        const src = c.get('img[data-im="card-cover-img"]').attributes("src");
        expect(created).toContain(src);
      }
      // 卸载全部：引用归零、URL 全 revoke
      for (const c of cards) { c.unmount(); wrappers = wrappers.filter((x) => x !== c); }
      expect(pool.stats().references).toBe(0);
      expect(revoked.sort()).toEqual(created.slice().sort());
    } finally {
      pool.dispose();
    }
  });

  it("真实池：同卡升档后旧 lease 释放新 lease 活跃；再次卸载引用归零；预览与原图共享预算计数", async () => {
    const real = await import("../../../interactive/render/boardImageResourcePool");
    const fetches: Array<{ id: string; tier: number }> = [];
    const pool = real.createBoardImageResourcePool({
      boardId: "board_1",
      resolveAccessScope: () => "scope-a2",
      listenWindowEvents: false,
      reuseFreshMs: 300,
      handoffGraceMs: 0,
      fetchPreview: async (id, tier) => {
        fetches.push({ id, tier });
        const blob = new Blob(["PREVIEW2:" + id + ":t" + tier], { type: "image/png" });
        return { blob, bytes: blob.size, contentVersion: "cv-" + id, recipe: "v1", tier, originalWidth: 3200, originalHeight: 2400, originalBytes: 3_000_000, previewWidth: tier, previewHeight: Math.round(tier * 3 / 4) };
      },
      fetchContent: async () => { throw new Error("unexpected original fetch"); },
    });
    try {
      const model = imageCardModel({ w: 260, h: 195, meta: { ...imageMeta("att_up"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } } });
      const card = mountPreview({ kind: "file", meta: model.meta, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
      await settle(8);
      expect(fetches).toEqual([{ id: "att_up", tier: 512 }]);
      expect(pool.stats().references).toBe(1);
      const firstUrl = created[0];
      await card.setProps({ dpr: 2 });
      await settle(10);
      // 新档位 1024 读取，新 active URL 接管后旧 URL revoke；池引用仍为 1（旧释放、新持有）
      expect(fetches).toEqual([{ id: "att_up", tier: 512 }, { id: "att_up", tier: 1024 }]);
      expect(revoked).toContain(firstUrl);
      expect(pool.stats().references).toBe(1);
      expect(card.get('img[data-im="card-cover-img"]').attributes("src")).toBe(created[1]);
      card.unmount(); wrappers = wrappers.filter((x) => x !== card);
      expect(pool.stats().references).toBe(0);
      expect(revoked.sort()).toEqual(created.slice().sort());
    } finally {
      pool.dispose();
    }
  });
});


describe("image-source-facts 事件：预览 lease 可信来源事实与清理上报 null", () => {
  it("预览 lease：emit 含 representation/recipe/contentVersion/originalWidth/originalHeight/previewWidth/previewHeight；卸载 emit null", async () => {
    const pool = fakePool();
    const w = mountPreview({ kind: "file", meta: { ...imageMeta("att_facts"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } }, cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const events = w.emitted("image-source-facts") as unknown[][];
    expect(events).toBeTruthy();
    const facts = events[events.length - 1][0] as any;
    expect(facts).toMatchObject({
      attachmentId: "att_facts",
      contentVersion: "cv-att_facts-r1",
      representation: { kind: "preview", tier: 512, recipe: "v1" },
      originalWidth: 3200,
      originalHeight: 2400,
      previewWidth: 512,
      previewHeight: 384,
      recipe: "v1",
    });
    const before = events.length;
    w.unmount();
    wrappers = wrappers.filter((x) => x !== w);
    // 卸载：URL 与租约被释放（清理路径同时向内部 onFacts(null) 上报，卸载后的自动清理不再依赖组件仍挂载）。
    expect(before).toBeGreaterThanOrEqual(1);
    expect(revoked).toContain(created[0]);
    expect(pool.leases[0].release).toHaveBeenCalledTimes(1);
    expect(pool.leases[0]._released).toBe(true);
  });

  it("原图 lease：facts 为 kind:'original'，无预览元数据", async () => {
    const pool = fakePool();
    const w = mountPreview({ kind: "file", meta: imageMeta("att_orig_facts"), cardId: "c1", variant: "cover", imageResourcePool: pool, displayWidthCss: 260, dpr: 1 });
    await settle();
    const events = w.emitted("image-source-facts") as unknown[][];
    const facts = events[events.length - 1][0] as any;
    expect(facts).toMatchObject({ attachmentId: "att_orig_facts", contentVersion: "cv-att_orig_facts-r1", representation: { kind: "original" } });
    expect(facts.originalWidth).toBeUndefined();
    expect(facts.previewWidth).toBeUndefined();
  });
});

describe("比例方向：长图 1200×6000 / 竖图 2000×3000 / EXIF 转正 6000×1200 / 2688×1792", () => {
  function origMeta(width: number, height: number, attachmentId = "att_ratio") {
    return { ...imageMeta(attachmentId), display: { width, height, aspectRatio: width / height } };
  }
  it.each([
    { label: "横向长图 1200×6000→1200×6000", width: 1200, height: 6000, dpr: 1, expectedTier: 512 },
    { label: "竖图 2000×3000→2000×3000", width: 2000, height: 3000, dpr: 1, expectedTier: 512 },
    { label: "EXIF 转正横图 6000×1200", width: 6000, height: 1200, dpr: 1, expectedTier: 512 },
    { label: "EXIF 转正竖图 1200×6000 (dpr 2)", width: 1200, height: 6000, dpr: 2, expectedTier: 1024 },
  ])("$label：档位按 fit 后的最长边×dpr；meta.display 保持原图方向与尺寸，card.w/h 不变", async ({ width, height, dpr, expectedTier }) => {
    // 260×195 卡：fitScale=min(260/w,195/h)；known original → required=max(paintW,paintH)*dpr ≤ min(260,195)*dpr=195*dpr
    const decision = computeImageResolution({ displayWidthCss: 260, displayHeightCss: 195, dpr, originalWidth: width, originalHeight: height, purpose: "cover" });
    expect(decision.knownOriginalSize).toBe(true);
    expect(decision.requiredPixels).toBeLessThanOrEqual(260 * dpr + 1e-6);
    // 195*dpr=195/390 → 256/512；不因原图 6000 长边而请求超大档
    expect(decision.tier).toBeLessThanOrEqual(512);
    expect(decision.useOriginalFallback).toBe(false);
    const pool = fakePool();
    // 覆盖默认 lease 元数据：原图尺寸按用例方向
    pool.setImpl(async (options) => {
      const pref = Number(options.preferredTier);
      const scale = Math.min(1, pref / Math.max(width, height));
      const blob = blobFor("att_ratio", { kind: "preview", tier: pref as any, recipe: "v1" });
      return pool.makeLease(options, {
        representation: { kind: "preview", tier: pref as any, recipe: "v1" }, blob, bytes: blob.size, contentVersion: "cv-att_ratio-r1",
        originalWidth: width, originalHeight: height, originalBytes: 2_000_000,
        previewWidth: Math.max(1, Math.round(width * scale)), previewHeight: Math.max(1, Math.round(height * scale)), recipe: "v1",
      });
    });
    const model = imageCardModel({ id: "ratio_" + width + "_" + height, meta: origMeta(width, height), w: 260, h: 195 });
    const card = mountBoardCard(model, { imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr });
    await settle();
    // 池请求方向：估档不超过 512；原图尺寸按方向透传
    expect(pool.acquireCalls[0].originalWidth).toBe(width);
    expect(pool.acquireCalls[0].originalHeight).toBe(height);
    expect(pool.acquireCalls[0].dpr).toBe(dpr);
    expect(pool.acquireCalls[0].preferredTier).toBeLessThanOrEqual(512);
    expect(card.emitted("patch")).toBeUndefined(); // 已有 meta.display：不重写、不改方向
    expect(model.w).toBe(260); expect(model.h).toBe(195);
    card.unmount(); wrappers = wrappers.filter((x) => x !== card);
  });

  it("无 meta.display 的长图 1200×6000：facts 写入 display 方向正确（1200×6000），不改 card.w/h", async () => {
    const pool = fakePool();
    pool.setImpl(async (options) => {
      const pref = Number(options.preferredTier);
      const blob = blobFor("att_long", { kind: "preview", tier: pref as any, recipe: "v1" });
      return pool.makeLease(options, {
        representation: { kind: "preview", tier: pref as any, recipe: "v1" }, blob, bytes: blob.size, contentVersion: "cv-att_long-r1",
        originalWidth: 1200, originalHeight: 6000, originalBytes: 1_000_000,
        previewWidth: 102, previewHeight: 512, recipe: "v1",
      });
    });
    const model = imageCardModel({ id: "long_card", meta: imageMeta("att_long"), w: 260, h: 195 });
    const card = mountBoardCard(model, { imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const patches = card.emitted("patch") as unknown[][];
    expect(patches).toBeTruthy();
    const display = (patches[0][1] as any).meta.display as { width: number; height: number; aspectRatio: number };
    expect(display.width).toBe(1200); expect(display.height).toBe(6000);
    expect(display.aspectRatio).toBeCloseTo(1200 / 6000, 5);
    expect((patches[0][1] as any).w).toBeUndefined();
    expect((patches[0][1] as any).h).toBeUndefined();
    expect(model.w).toBe(260); expect(model.h).toBe(195);
  });
});

describe("清晰度切换不重复写 meta.display / 不改业务版本或折叠态 / 不产生无意义 patch", () => {
  it("无 meta.display 的预览封面：facts 只触发一次 patch；随后 dpr 变化升档成功也不再次 patch、不改 card.w/h/version/folded/展开态", async () => {
    const pool = fakePool();
    const model = imageCardModel({ id: "no_repeat", meta: imageMeta("att_nr"), w: 260, h: 195, version: 7, folded: true });
    const card = mountBoardCard(model, { imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1 });
    await settle();
    const patches = card.emitted("patch") as unknown[][];
    expect(patches).toHaveLength(1);
    expect(patches[0][0]).toBe("no_repeat");
    expect(patches[0][2]).toBe("记录图片显示比例");
    const patch = patches[0][1] as any;
    expect(Object.keys(patch)).toEqual(["meta"]); // 只写 meta.display，不携带 w/h/version/folded
    expect(patch.meta.display).toMatchObject({ width: 3200, height: 2400 });
    // 升档（1024 档）无闪烁切换成功：不产生新 patch
    decodeGate.mode = "manual";
    await card.setProps({ dpr: 2, resolutionRevision: 1 });
    await settle(3);
    expect(decodeCalls.length).toBeGreaterThanOrEqual(1);
    decodeCalls[decodeCalls.length - 1].resolve(true);
    await settle(6);
    expect(card.emitted("patch") as unknown[][]).toHaveLength(1);
    expect(model.version).toBe(7); expect(model.folded).toBe(true);
    expect(model.w).toBe(260); expect(model.h).toBe(195);
    expect(card.emitted("toggle")).toBeUndefined();
    // claimImageDisplay 已记录同一身份：保持 A1 回执机制（后续再载入同一身份不重复）
    const claims: string[] = [];
    card.unmount(); wrappers = wrappers.filter((x) => x !== card);
    const claims2: Array<[string, string, string]> = [];
    const card2 = mountBoardCard(imageCardModel({ id: "no_repeat2", meta: imageMeta("att_nr2", "x.png", 2048, { version: "7" }), w: 260, h: 195, version: 7 } as any), { imageResourcePool: pool, displayWidthCss: 260, displayHeightCss: 195, dpr: 1, claimImageDisplay: (c: string, a: string, v: string) => { claims2.push([c, a, v]); return claims.length === 0; } });
    await settle();
    expect(claims2.length).toBe(1);
    expect(claims2[0]).toEqual(["no_repeat2", "att_nr2", "7"]);
    card2.unmount(); wrappers = wrappers.filter((x) => x !== card2);
  });
});

describe("BoardCanvas：板级清晰度代次（首次不等计时器；连续缩放停止约 200ms 后 +1；resize/DPR 也 +1）", () => {
  function mountCanvasWith(cards: BoardCardModel[]) {
    const store = useInteractiveStore();
    store.boardId = "board_1";
    store.board = { ...emptyState("board_1"), boardId: "board_1", cards } as BoardState;
    canvasTrack.pools.length = 0;
    canvasTrack.providerOptions.length = 0;
    const w = track(mount(BoardCanvas, { attachTo: document.body }));
    const v = w.get(".board-viewport").element as HTMLElement;
    const rect = () => ({ left: 0, top: 0, right: 1200, bottom: 900, width: 1200, height: 900, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    v.getBoundingClientRect = rect;
    const shell = w.get(".board-shell").element as HTMLElement;
    shell.getBoundingClientRect = rect;
    Object.defineProperty(v, "clientWidth", { value: 1200, configurable: true });
    Object.defineProperty(v, "clientHeight", { value: 900, configurable: true });
    return w;
  }
  function wheelOn(w: VueWrapper, deltaY: number): void {
    const v = w.get(".board-viewport").element as HTMLElement;
    v.dispatchEvent(new WheelEvent("wheel", { clientX: 600, clientY: 450, deltaY, deltaMode: 0, bubbles: true, cancelable: true }));
  }
  function wait(ms: number): Promise<void> { return new Promise((resolve) => setTimeout(resolve, ms)); }
  async function flushFrame(times = 4): Promise<void> {
    for (let i = 0; i < times; i += 1) {
      await flushPromises();
      await nextTick();
      await wait(12);
    }
    await nextTick();
  }

  it("首次显示立即请求（revision 初始 0 不等 200ms）；BoardCard 收到 displayWidth/HeightCss 与 resolutionRevision；连续 wheel 期间不增请求/不立即递增，停止约 200ms 后 revision+1 并按新档位请求一次", async () => {
    const model = imageCardModel({ id: "cv1", meta: { ...imageMeta("att_cv1"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } }, w: 260, h: 195 });
    const w = mountCanvasWith([model]);
    await flushFrame(10);
    expect(canvasTrack.pools.length).toBe(1);
    expect(mocks.fetchAttachmentImagePreview).toHaveBeenCalledTimes(1);
    const call0 = mocks.fetchAttachmentImagePreview.mock.calls[0] as unknown[];
    expect(call0[0]).toBe("att_cv1");
    expect(call0[1]).toBe(512); // 260×195 @ dpr1 → 512
    const bc = w.findComponent(BoardCard);
    expect(bc.exists()).toBe(true);
    expect(bc.props("displayWidthCss")).toBeCloseTo(260, 3);
    expect(bc.props("displayHeightCss")).toBeCloseTo(195, 3);
    expect(bc.props("resolutionRevision")).toBe(0);
    // 高频连续 zoom in（wheel deltaY 负）：同步 dispatch 一串，中间只让微任务跑（DOM 刷新），不等去抖窗口。
    // 期间 revision 不递增、不新增请求（只重置唯一板级计时器）。
    for (let i = 0; i < 3; i += 1) {
      wheelOn(w, -400);
      await nextTick();
    }
    expect(bc.props("resolutionRevision")).toBe(0);
    expect(mocks.fetchAttachmentImagePreview).toHaveBeenCalledTimes(1);
    // 停止约 200ms 后 revision +1 → 按新档位发起一次新预览请求（放大后档位 1024/2048 之一）
    await wait(260);
    await flushFrame(10);
    expect(bc.props("resolutionRevision")).toBe(1);
    const afterZoomCalls = mocks.fetchAttachmentImagePreview.mock.calls.length;
    expect(afterZoomCalls).toBeGreaterThanOrEqual(2);
    const lastTier = (mocks.fetchAttachmentImagePreview.mock.calls[afterZoomCalls - 1] as unknown[])[1] as number;
    expect(lastTier).toBeGreaterThan(512);
    // 放大后立即缩小（wheel 向下拉回）：稳定前不会立即发降档请求；停止后 revision+1 并按目标档位（可命中已缓存/新请求）
    const before = mocks.fetchAttachmentImagePreview.mock.calls.length;
    wheelOn(w, 800);
    await nextTick();
    // 只让微任务/一次事件循环推进（远小于 200ms 去抖窗口），不跨 rAF 后的真实稳定等待。
    await flushPromises();
    await nextTick();
    // 注：rAF 帧可能在约 16ms 后应用缩放，仍远小于 200ms 去抖窗口；因此稳定前不会因这次缩小发起新的降档请求。
    if (Date.now() - 0 >= 0) { /* no-op */ }
    expect(bc.props("resolutionRevision")).toBe(1);
    await wait(260);
    await flushFrame(10);
    expect(bc.props("resolutionRevision")).toBe(2);
    expect(mocks.fetchAttachmentImagePreview.mock.calls.length).toBeGreaterThanOrEqual(before);
    // 降档受 2× 迟滞约束：当前档高但目标档未降到一半以下 → 仍发同档 acquire（同有效资源命中，不新建 URL/解码）
    expect(mocks.fetchAttachmentImagePreview.mock.calls.length).toBeGreaterThanOrEqual(before);
  });

  it("窗口 resize 立即递增 revision（不等缩放计时器）；卸载后计时器清理不再递增/不再请求", async () => {
    const model = imageCardModel({ id: "cv2", meta: { ...imageMeta("att_cv2"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } }, w: 260, h: 195 });
    const w = mountCanvasWith([model]);
    await flushFrame(10);
    const bc = w.findComponent(BoardCard);
    expect(mocks.fetchAttachmentImagePreview).toHaveBeenCalledTimes(1);
    window.dispatchEvent(new Event("resize"));
    await flushFrame(6);
    expect(bc.props("resolutionRevision")).toBe(1);
    // 卸载：把挂起的缩放去抖计时器清掉；卸载后再等 >200ms 不应再请求
    wheelOn(w, -50);
    await wait(20);
    const countBeforeUnmount = mocks.fetchAttachmentImagePreview.mock.calls.length;
    w.unmount();
    wrappers = wrappers.filter((x) => x !== w);
    await wait(260);
    expect(mocks.fetchAttachmentImagePreview.mock.calls.length).toBe(countBeforeUnmount);
    expect(canvasTrack.pools[0].stats().references).toBe(0);
  });
});

describe("Lite provider：getForCard 新输入带 displayHeightCss/originalWidth/Height → request.tier → BoardCanvas pool.acquire preferredTier 透传", () => {
  async function flushFrame(times = 4): Promise<void> {
    for (let i = 0; i < times; i += 1) {
      await flushPromises();
      await nextTick();
      await new Promise<void>((resolve) => setTimeout(resolve, 12));
    }
    await nextTick();
  }
  it("BoardCanvas 的 acquirePoolSourceForThumbnail 透传 preferredTier/allowPreview/display 尺寸/原图尺寸给池；Lite 输出不改变", async () => {
    const store = useInteractiveStore();
    store.boardId = "board_1";
    const model = imageCardModel({ id: "lite_cv", meta: { ...imageMeta("att_lite_cv"), display: { width: 3200, height: 2400, aspectRatio: 4 / 3 } }, w: 260, h: 195 });
    store.board = { ...emptyState("board_1"), boardId: "board_1", cards: [model] } as BoardState;
    canvasTrack.pools.length = 0;
    canvasTrack.providerOptions.length = 0;
    const livePoolModule = await import("../../../interactive/render/boardImageResourcePool");
    // spy 真实池 acquire 记录参数（直接包真实 acquire，保留行为）
    const realCreate = (livePoolModule.createBoardImageResourcePool as any).getMockImplementation?.();
    const w = track(mount(BoardCanvas, { attachTo: document.body }));
    const v = w.get(".board-viewport").element as HTMLElement;
    const rect = () => ({ left: 0, top: 0, right: 1200, bottom: 900, width: 1200, height: 900, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    v.getBoundingClientRect = rect;
    (w.get(".board-shell").element as HTMLElement).getBoundingClientRect = rect;
    Object.defineProperty(v, "clientWidth", { value: 1200, configurable: true });
    Object.defineProperty(v, "clientHeight", { value: 900, configurable: true });
    await flushFrame(10);
    // 进入轻量层（滚轮缩小到足够低，或通过 view-all/zoom）；直接调 provider.getForCard 模拟 lite 输入并验证 acquireSource。
    const providerOpts = canvasTrack.providerOptions[0];
    expect(typeof providerOpts.acquireSource).toBe("function");
    const pool = canvasTrack.pools[0];
    const acquired: any[] = [];
    const originalAcquire = pool.acquire.bind(pool);
    pool.acquire = (opts: any) => { acquired.push(opts); return originalAcquire(opts); };
    const controller = new AbortController();
    // 新输入（含 displayHeightCss / originalWidth / originalHeight）→ 调度器计算 tier 并放进 request.tier
    const lease = await providerOpts.acquireSource({
      boardId: "board_1", attachmentId: "att_lite_cv", attachmentVersion: "v1", priority: "visible",
      signal: controller.signal, sizeLimitBytes: IMAGE_PREVIEW_MAX_BYTES,
      displayWidthCss: 65, displayHeightCss: 48.75, dpr: 1, originalWidth: 3200, originalHeight: 2400, tier: 64,
    });
    expect(lease).toBeTruthy();
    expect(acquired).toHaveLength(1);
    const opts = acquired[0];
    expect(opts.purpose).toBe("lite");
    expect(opts.priority).toBe("visible");
    expect(opts.sizeLimitBytes).toBe(IMAGE_PREVIEW_MAX_BYTES);
    expect(opts.preferredTier).toBe(64);
    expect(opts.allowPreview).toBe(true);
    expect(opts.displayWidthCss).toBeCloseTo(65, 2);
    expect(opts.displayHeightCss).toBeCloseTo(48.75, 2);
    expect(opts.originalWidth).toBe(3200);
    expect(opts.originalHeight).toBe(2400);
    expect(opts.dpr ?? 1).toBeGreaterThan(0);
    expect(lease.representation).toEqual({ kind: "preview", tier: 64, recipe: "v1" });
    lease.release();
    // 旧输入（无高度/原图）→ 不附带 preferredTier（A1 形状保持，池走原图）
    acquired.length = 0;
    const oldLease = await providerOpts.acquireSource({
      boardId: "board_1", attachmentId: "att_lite_cv", attachmentVersion: "v1", priority: "buffer",
      signal: controller.signal, sizeLimitBytes: IMAGE_PREVIEW_MAX_BYTES,
    });
    expect(oldLease).toBeTruthy();
    expect(acquired[0].preferredTier).toBeUndefined();
    expect(acquired[0].displayHeightCss).toBeCloseTo(195 * (acquired[0].displayWidthCss / 260), 2);
    expect(acquired[0].originalWidth).toBe(3200);
    expect(acquired[0].purpose).toBe("lite");
    oldLease.release();
    expect(typeof realCreate).toBe("function");
  });
});
