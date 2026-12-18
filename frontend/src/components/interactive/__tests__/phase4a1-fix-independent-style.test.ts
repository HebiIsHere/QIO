/**
 * [Phase 4A1 修复轮 · Agent D 独立验收] 真实组件（CardAttachmentPreview / CardInlinePreview / BoardCard）+ 真实池 + 真实调度器 + 真实 BoardCanvas。
 * 仅网络边界 globalThis.fetch、Tauri 外壳 invoke、Canvas2D 与解码结果受控；services/attachments.ts、services/backend.ts、池、调度器、Pinia/BoardCanvas 与 painter 全为真实执行。
 * 无源码字符串匹配、无直接调用内部函数；断言基于真实 DOM、真实网络观察和真实池 stats。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";

const mocks = vi.hoisted(() => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
vi.mock("../../../services/interactive", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/interactive")>();
  const names = ["fetchBoardState", "fetchVisibleRange", "fetchIntents", "fetchIntentViews", "fetchUnderstanding", "fetchExecutions", "saveBoardState", "saveDrafts", "previewMaterialImpact", "checkMaterialImpact", "submitBoard", "approveIntent", "rejectIntent", "batchDecide", "advanceIntent", "updateIntentPreview"];
  const mocked: Record<string, unknown> = { ...actual };
  for (const name of names) mocked[name] = vi.fn();
  return mocked;
});

import * as imApi from "../../../services/interactive";
import { resetBackend } from "../../../services/backend";
import CardAttachmentPreview from "../CardAttachmentPreview.vue";
import CardInlinePreview from "../CardInlinePreview.vue";
import { WHEEL_ZOOM_SENSITIVITY } from "../../../interactive/viewport";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import type { BoardCard as BoardCardModel, BoardState } from "../../../interactive/types";
import { IMAGE_PREVIEW_MAX_BYTES } from "../../../interactive/attachmentPreview";

const BOARD = "board_independent";
const STAMP = "2026-01-01T00:00:00.000Z";
const W = 1200;
const H = 900;
const originalFetch = globalThis.fetch;
const originalTauri = (globalThis as Record<string, unknown>).__TAURI_INTERNALS__;
const originalCreate = Object.getOwnPropertyDescriptor(URL, "createObjectURL");
const originalRevoke = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
const originalCreateBitmap = (globalThis as Record<string, unknown>).createImageBitmap;
let created: string[] = [];
let revoked: string[] = [];
let createdBlobs: Blob[] = [];
let wrappers: VueWrapper[] = [];
function track<T extends VueWrapper>(w: T): T { wrappers.push(w); return w; }

interface NetEntry { url: string; id: string; verify: boolean; expected: string; auth: string | null; started: number; outcome?: string; }
const net: NetEntry[] = [];
interface NetResult { status: number; headers?: Record<string, string>; body?: string | Blob; }
type NetHandler = (req: NetEntry) => Promise<NetResult> | NetResult;
let handler: NetHandler = () => ({ status: 500, body: JSON.stringify({ detail: "独立测试未配置的网络行为" }) });
interface NetReply { ok: boolean; status: number; statusText: string; headers: { get(name: string): string | null }; text(): Promise<string>; blob(): Promise<Blob>; json(): Promise<unknown>; }
function toReply(r: NetResult): NetReply {
  const h: Record<string, string> = {};
  for (const [k, v] of Object.entries(r.headers ?? {})) h[k.toLowerCase()] = v;
  const body = r.body ?? (r.status >= 200 && r.status < 300 ? "" : JSON.stringify({ detail: "独立测试 HTTP " + r.status }));
  return {
    ok: r.status >= 200 && r.status < 300, status: r.status, statusText: "TEST_" + String(r.status),
    headers: { get: (name: string) => h[String(name).toLowerCase()] ?? null },
    async text() { return typeof body === "string" ? body : ""; },
    async blob() { return body instanceof Blob ? body : new Blob([String(body)], { type: "image/png" }); },
    async json() { return JSON.parse(typeof body === "string" ? body : "{}"); },
  };
}
function replyOk(text: string, version: string): NetResult {
  return { status: 200, headers: { "content-type": "image/png", "x-qio-content-version": version, "cache-control": "no-store" }, body: new Blob([text], { type: "image/png" }) };
}
function replyVerify(body: Record<string, unknown>): NetResult {
  return { status: 200, headers: { "content-type": "application/json", "cache-control": "no-store" }, body: JSON.stringify(body) };
}
/** 真实详情加载先 GET /api/attachments/{id}/preview 取预览 envelope，再交给原图池读取 /content。 */
function replyPreview(name = "独立详情.png"): NetResult {
  return {
    status: 200,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
    body: JSON.stringify({ status: "ready", kind: "image", reason: "", version: "pv-independent", data: { kind: "image", width: 800, height: 600, bytes: 100, name } }),
  };
}
function isPreviewRequest(req: NetEntry): boolean {
  return new URL(req.url).pathname.endsWith("/preview");
}
function isContentRequest(req: NetEntry): boolean {
  return !isPreviewRequest(req) && new URL(req.url).pathname.endsWith("/content");
}
function installFetch(): void {
  (globalThis as Record<string, unknown>).fetch = vi.fn((url: string, init: RequestInit = {}) => {
    const u = new URL(url);
    const id = decodeURIComponent(u.pathname.split("/")[3] ?? "");
    const entry: NetEntry = { url, id, verify: u.searchParams.get("verify") === "1", expected: u.searchParams.get("expected") ?? "", auth: new Headers(init.headers as HeadersInit | undefined).get("authorization"), started: Date.now() };
    net.push(entry);
    return new Promise<NetReply>((resolve, reject) => {
      const signal = init.signal;
      if (signal?.aborted) { entry.outcome = "aborted-before-start"; reject(new DOMException("Aborted", "AbortError")); return; }
      let done = false;
      const onAbort = () => { if (done) return; done = true; entry.outcome = "aborted"; reject(new DOMException("Aborted", "AbortError")); };
      signal?.addEventListener("abort", onAbort, { once: true });
      Promise.resolve(handler(entry)).then((res) => {
        if (done) return; done = true; signal?.removeEventListener("abort", onAbort); entry.outcome = "resolved:" + res.status; resolve(toReply(res));
      }, (err) => { if (done) return; done = true; signal?.removeEventListener("abort", onAbort); entry.outcome = "rejected"; reject(err); });
    });
  });
}
function installUrl(): void {
  created = []; revoked = []; createdBlobs = [];
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn((blob: Blob) => { const url = "blob:qio-independent-" + (created.length + 1); created.push(url); createdBlobs.push(blob); return url; }) });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn((url: string) => { revoked.push(url); }) });
}
function enableTauri(): void { (globalThis as Record<string, unknown>).__TAURI_INTERNALS__ = { mocked: true }; }
function cardModel(aid: string, name = "独立图.png", size: number | null = 1024, patch: Partial<BoardCardModel> = {}): BoardCardModel {
  const file: Record<string, unknown> = { name, attachmentId: aid, version: "v1" };
  if (size !== null) file.size = size;
  return { id: "card_" + aid, kind: "file", content: "", meta: { name, file }, x: 0, y: 0, w: 360, h: 260, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP, version: 1, ...patch } as BoardCardModel;
}
function coverProps(aid: string, pool: unknown, size: number | null = 1024): Record<string, unknown> {
  const model = cardModel(aid, "封面独立图.png", size);
  return { kind: "file", meta: model.meta, cardId: model.id, variant: "cover", imageResourcePool: pool };
}
function detailProps(model: BoardCardModel, pool: unknown) {
  return { card: model, active: true, onClose: () => undefined, context: "material", mode: "image-detail", imageResourcePool: pool, boardId: BOARD } as Record<string, unknown>;
}
async function flush(times = 4): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await flushPromises();
    await new Promise<void>((resolve) => { if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve()); else setTimeout(resolve, 0); });
  }
  await nextTick();
}
async function waitFor(check: () => boolean, rounds = 90): Promise<boolean> {
  for (let i = 0; i < rounds; i += 1) {
    if (check()) return true;
    await flush(1);
  }
  return check();
}

const draws: unknown[] = [];
let decodes: Array<{ decodedFrom: string }> = [];
const decodedCanvasText = new WeakMap<HTMLCanvasElement, string>();
/** 真实的默认解码会先 createImageBitmap → drawScaledThumbnail 创建 canvas；记录该 canvas 对应的真实解码字节标记。 */
function paintedDecoded(marker: string): boolean {
  return draws.some((source) => {
    const anySource = source as { decodedFrom?: unknown } | null;
    return (source instanceof HTMLCanvasElement && (decodedCanvasText.get(source) ?? "").includes(marker)) || String(anySource?.decodedFrom ?? "").includes(marker);
  });
}
function makeCanvasContext(owner: HTMLCanvasElement): CanvasRenderingContext2D {
  const state: Record<string, unknown> = { fillStyle: "", strokeStyle: "", font: "", globalAlpha: 1, textBaseline: "top", lineWidth: 1, miterLimit: 10 };
  const noop = () => undefined;
  const methods: Record<string, unknown> = {
    measureText: (text: string) => ({ width: String(text).length * 7, actualBoundingBoxAscent: 12, actualBoundingBoxDescent: 4, actualBoundingBoxLeft: 0, actualBoundingBoxRight: String(text).length * 7 }),
    getLineDash: () => [], getTransform: () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }), isPointInPath: () => false,
    setTransform: noop, drawImage: (source: unknown) => { draws.push(source); const from = (source as { decodedFrom?: unknown } | null)?.decodedFrom; if (typeof from === "string") decodedCanvasText.set(owner, from); },
  };
  return new Proxy(state, {
    get(t, prop) { if (prop === "canvas") return owner; if (typeof prop === "string" && prop in methods) return methods[prop]; if (typeof prop === "string" && prop in t) return t[prop]; if (typeof prop === "string") return noop; return undefined; },
    set(t, prop, value) { if (typeof prop === "string") t[prop] = value; return true; },
  }) as unknown as CanvasRenderingContext2D;
}

interface CanvasHarness { w: VueWrapper; store: ReturnType<typeof useInteractiveStore>; vp: HTMLElement; }
async function createBoardCanvasHarness(model: BoardCardModel): Promise<CanvasHarness> {
  const { default: BoardCanvas } = await import("../BoardCanvas.vue");
  const store = useInteractiveStore();
  store.boardId = BOARD;
  store.board = { ...emptyState(BOARD), boardId: BOARD, cards: [model] } as BoardState;
  store.boardLoadedOnce = true;
  localStorage.setItem("qio-board-view:" + BOARD, JSON.stringify({ x: 0, y: 0, scale: 1 }));
  localStorage.setItem("qio-board-hint-seen", "1");
  vi.spyOn(store, "commit").mockImplementation((next: BoardState, _label: string) => { store.board = { ...next, boardId: store.boardId }; });
  const w = mount(BoardCanvas, { attachTo: document.body });
  track(w);
  const vp = w.get(".board-viewport").element as HTMLElement;
  const shell = w.get(".board-shell").element as HTMLElement;
  const rect = () => ({ left: 0, top: 0, right: W, bottom: H, width: W, height: H, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
  vp.getBoundingClientRect = rect; shell.getBoundingClientRect = rect;
  Object.defineProperty(vp, "clientWidth", { value: W, configurable: true });
  Object.defineProperty(vp, "clientHeight", { value: H, configurable: true });
  const canvasEl = w.find('canvas[data-im="board-lite-canvas"]').element as HTMLCanvasElement;
  const parent = canvasEl.parentElement as HTMLElement | null;
  if (parent) { Object.defineProperty(parent, "clientWidth", { value: W, configurable: true }); Object.defineProperty(parent, "clientHeight", { value: H, configurable: true }); parent.getBoundingClientRect = rect; }
  window.dispatchEvent(new Event("resize"));
  await flush(6);
  return { w, store, vp };
}
async function zoomBy(vp: HTMLElement, factor: number): Promise<void> {
  const deltaY = -Math.log(factor) / WHEEL_ZOOM_SENSITIVITY;
  vp.dispatchEvent(new WheelEvent("wheel", { clientX: W / 2, clientY: H / 2, deltaY, deltaMode: 0, bubbles: true, cancelable: true }));
  await flush(8);
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  resetBackend();
  enableTauri();
  mocks.invoke.mockReset();
  mocks.invoke.mockResolvedValue({ port: 9234, token: "independent-token-not-real" });
  net.length = 0;
  draws.length = 0;
  decodes = [];
  handler = () => ({ status: 500, body: JSON.stringify({ detail: "未配置网络行为" }) });
  installUrl();
  installFetch();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) { return makeCanvasContext(this); } as never);
  (globalThis as Record<string, unknown>).createImageBitmap = vi.fn(async (blob: Blob) => {
    const marker = { width: 800, height: 600, decodedFrom: await blob.text(), close: vi.fn() };
    decodes.push(marker);
    return marker;
  });
  const store = useInteractiveStore();
  store.boardId = BOARD;
  store.board = { ...emptyState(BOARD), boardId: BOARD, cards: [] };
  store.boardLoadedOnce = true;
  vi.mocked(imApi.fetchBoardState).mockResolvedValue({ board: { id: BOARD, title: "独立验收板" }, state: store.board!, seq: 1, baseline: null, submissions: [], drafts: { drafts: {}, updatedAt: STAMP } } as never);
  vi.mocked(imApi.saveBoardState).mockResolvedValue({ ok: true, seq: 2, savedAt: STAMP, state: store.board! } as never);
  vi.mocked(imApi.saveDrafts).mockResolvedValue({ drafts: {}, updatedAt: STAMP } as never);
  vi.mocked(imApi.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
  vi.mocked(imApi.fetchIntents).mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false } as never);
  vi.mocked(imApi.fetchIntentViews).mockResolvedValue({ views: [] } as never);
  vi.mocked(imApi.fetchUnderstanding).mockResolvedValue({ status: "idle", summary: null } as never);
  vi.mocked(imApi.fetchExecutions).mockResolvedValue({ executions: [], records: [], total: 0 } as never);
});
afterEach(async () => {
  for (const w of wrappers) { try { w.unmount(); } catch { /* already */ } }
  wrappers = [];
  await flushPromises();
  document.body.innerHTML = "";
  localStorage.clear();
  if (originalFetch === undefined) delete (globalThis as Record<string, unknown>).fetch; else (globalThis as Record<string, unknown>).fetch = originalFetch;
  if (originalTauri === undefined) delete (globalThis as Record<string, unknown>).__TAURI_INTERNALS__; else (globalThis as Record<string, unknown>).__TAURI_INTERNALS__ = originalTauri;
  if (originalCreate) Object.defineProperty(URL, "createObjectURL", originalCreate); else delete (URL as unknown as Record<string, unknown>).createObjectURL;
  if (originalRevoke) Object.defineProperty(URL, "revokeObjectURL", originalRevoke); else delete (URL as unknown as Record<string, unknown>).revokeObjectURL;
  if (originalCreateBitmap === undefined) delete (globalThis as Record<string, unknown>).createImageBitmap; else (globalThis as Record<string, unknown>).createImageBitmap = originalCreateBitmap;
  resetBackend();
  vi.restoreAllMocks();
});

// ---------------------------------------------------------------------------
// R2 真实封面消费者：实际字节超过上限且 meta.size 缺失 → 池拒绝，不得保留到可复用条目。
// ---------------------------------------------------------------------------
describe("R2 封面组件透传 sizeLimitBytes：真实字节超限、合法 detail 不受损", () => {
  it("R2 封面缺 meta.size 的真实大 Blob：拒绝并给可读上限/重试/打开原图入口；池不保留超限 Blob，合法 detail 仍成功", async () => {
    const overLimit = IMAGE_PREVIEW_MAX_BYTES + 1;
    const big = new Uint8Array(overLimit);
    big.set([0x89, 0x50, 0x4e, 0x47]);
    const bigBlob = new Blob([big], { type: "image/png" });
    const legalText = "LEGAL-DETAIL-BYTES";
    handler = (req) => {
      if (req.id === "att_over") return { status: 200, headers: { "x-qio-content-version": "cv-over", "content-type": "image/png" }, body: bigBlob };
      if (req.id === "att_detail_legal") {
        return isPreviewRequest(req) ? replyPreview("合法详情.png") : replyOk(legalText, "cv-legal-detail");
      }
      return { status: 500, body: JSON.stringify({ detail: "unexpected" }) };
    };
    const { createBoardImageResourcePool } = await import("../../../interactive/render/boardImageResourcePool");
    const pool = createBoardImageResourcePool({ boardId: BOARD });
    try {
      const cover = track(mount(CardAttachmentPreview, { props: coverProps("att_over", pool, null) as never }));
      const legalModel = cardModel("att_detail_legal", "合法详情.png", 1000);
      const detail = track(mount(CardInlinePreview, { props: detailProps(legalModel, pool) as never }));
      const settled = await waitFor(() => net.filter((r) => r.id === "att_over" && r.outcome === "resolved:200").length === 1 && detail.find('[data-im="card-image-detail-img"]').exists(), 100);
      expect(settled, "真实封面与合法详情应分别发出读取并取得结果").toBe(true);
      await flush(12);
      expect(net.filter((r) => r.id === "att_detail_legal" && isPreviewRequest(r) && r.outcome === "resolved:200")).toHaveLength(1);
      expect(net.filter((r) => r.id === "att_detail_legal" && isContentRequest(r)).map((r) => r.outcome)).toEqual(["resolved:200"]);
      const detailSrc = String(detail.get('[data-im="card-image-detail-img"]').attributes("src") ?? "");
      expect(detailSrc).toBeTruthy();
      const detailBlob = createdBlobs[created.indexOf(detailSrc)];
      expect(await detailBlob.text()).toBe(legalText);
      // 封面不得显示超限图；只请求一次、不自动重试；给可读上限提示、重试与打开原图入口。
      expect(cover.find('img[data-im="card-cover-img"]').exists()).toBe(false);
      const stateText = cover.get('[data-im="card-attachment-preview-state"]').text();
      expect(stateText).toContain("超过缩略图上限");
      expect(stateText).not.toContain("已停止生成缩略图并释放已读入的字节");
      expect(cover.find('[data-im="card-cover-retry"]').exists()).toBe(true);
      expect(cover.find('[data-im="card-cover-original"]').exists()).toBe(true);
      expect(net.filter((r) => r.id === "att_over").length).toBe(1);
      // R2 验收：当前消费上限必须传入池；超限大 Blob 不得保留/计入预算，唯一缓存条目应属于合法详情。
      const stats = pool.stats();
      expect(stats.entries).toBe(1);
      expect(stats.bytes).toBe(legalText.length);
      expect(stats.activeBytes).toBe(legalText.length);
      expect(stats.overBudget).toBe(false);
      expect(revoked).not.toContain(detailSrc);
    } finally {
      for (const w of wrappers) { try { w.unmount(); } catch { /* */ } }
      wrappers = [];
      try { pool.dispose(); } catch { /* */ }
      await flushPromises();
    }
  });
});

// ---------------------------------------------------------------------------
// R1 真实 BoardCanvas 接线：403 → 池终态/调度器阻塞 → 显式重试该附件 → 仅该附件恢复 → 缩放 Lite 重新解码绘制。
// ---------------------------------------------------------------------------
describe("R1 真 BoardCanvas + 真池 + 真调度器：终态阻塞→显式重试→Lite 恢复", () => {
  it("R1 封面 403→重试成功：恢复事件只解除该附件阻塞，25% 轻量 p 实际 drawImage 新缩略图；无自动重复请求", async () => {
    const AID = "att_canvas_cover";
    const GOOD = "CANVAS-COVER-GOOD-BYTES";
    const VERSION = "cv-canvas-cover-good";
    let allowed = false;
    handler = (req) => {
      if (req.id !== AID) return { status: 500, body: JSON.stringify({ detail: "unexpected " + req.id }) };
      if (!allowed) return { status: 403, body: JSON.stringify({ detail: "独立测试封面拒绝 403" }) };
      if (req.verify) return replyVerify({ ok: true, unchanged: req.expected === VERSION, content_version: VERSION });
      return replyOk(GOOD, VERSION);
    };
    const model = cardModel(AID, "封面独立图.png", 1000, { id: "card_canvas_cover", x: 350, y: 280 });
    const { w, vp } = await createBoardCanvasHarness(model);
    const failed = await waitFor(() => w.find('[data-im="card-cover-retry"]').exists() && net.some((r) => r.id === AID && r.outcome === "resolved:403"), 100);
    expect(failed, "真实 BoardCanvas 的封面应挂载并由真实池/服务收到 403 终态").toBe(true);
    await flush(12);
    expect(net.filter((r) => r.id === AID).length).toBe(1);
    expect(net[0].auth).toBe("Bearer independent-token-not-real");
    expect(w.find('img[data-im="card-cover-img"]').exists()).toBe(false);
    expect(decodes.length).toBe(0);
    // 用户允许后仅显式点击该封面的重试，不自动重试。
    allowed = true;
    await w.get('[data-im="card-cover-retry"]').trigger("click");
    const recoveredCover = await waitFor(() => { const img = w.find('img[data-im="card-cover-img"]'); return img.exists() && Boolean(img.attributes("src")); }, 100);
    expect(recoveredCover, "显式重试后封面应恢复显示").toBe(true);
    const coverSrc = String(w.get('img[data-im="card-cover-img"]').attributes("src"));
    expect(await createdBlobs[created.indexOf(coverSrc)].text()).toBe(GOOD);
    expect(decodes.length).toBe(0); // 仍为 100%，轻量层尚未开始解码
    // 真实滚轮缩放到轻量阈值（0.25）：若调度器仍 blocked，则不会重新取源/解码/绘制。
    await zoomBy(vp, 0.25);
    const lite = await waitFor(() => w.find('canvas[data-im="board-lite-canvas"]').attributes("data-li-card-count") === "1", 100);
    expect(lite, "缩放后应有 1 张真实轻量绘制卡").toBe(true);
    const decoded = await waitFor(() => decodes.some((d) => d.decodedFrom === GOOD) && paintedDecoded(GOOD), 80);
    expect(decoded, "R1 RED：封面显式重试成功后 Lite 仍被调度器 blocked，未重新解码并 drawImage 新缩略图").toBe(true);
    const marker = decodes.find((d) => d.decodedFrom.includes(GOOD));
    expect(marker?.decodedFrom).toBe(GOOD);
    expect(paintedDecoded(GOOD)).toBe(true);
    // 只允许用户显式触发的第二次 full read；Lite 复用或 verify，不得重新完整读取（/preview 元数据另计，不混内容 GET）。
    expect(net.filter((r) => r.id === AID && isContentRequest(r) && !r.verify).length).toBe(2);
    expect(net.filter((r) => r.id === AID && isContentRequest(r) && !r.verify && r.outcome === "resolved:403").length).toBe(1);
  });

  it("R1 详情审批 409→重试成功：恢复事件只解除该附件阻塞，25% 轻量层实际解码并 drawImage 新缩略图", async () => {
    const AID = "att_canvas_detail";
    const GOOD = "CANVAS-DETAIL-GOOD-BYTES";
    const VERSION = "cv-canvas-detail-good";
    let allowed = false;
    handler = (req) => {
      if (req.id !== AID) return { status: 500, body: JSON.stringify({ detail: "unexpected " + req.id }) };
      // 只有真实原图 /content（含 verify）被拒绝；元数据预览接口 /preview 正常返回，才进入详情态原图读取。
      if (isPreviewRequest(req)) return replyPreview("详情独立图.png");
      if (!allowed) return { status: 409, body: JSON.stringify({ detail: { code: "pending_approval", message: "需要用户批准", approval_id: "a1", reason: "独立测试审批" } }) };
      if (req.verify) return replyVerify({ ok: true, unchanged: req.expected === VERSION, content_version: VERSION });
      return replyOk(GOOD, VERSION);
    };
    const base = cardModel(AID, "详情独立图.png", 1000, { id: "card_canvas_detail", x: 350, y: 280, w: 600, h: 450 });
    const model = { ...base, meta: { ...(base.meta as Record<string, unknown>), display: { width: 800, height: 600, aspectRatio: 4 / 3 } } } as BoardCardModel;
    const { w, vp } = await createBoardCanvasHarness(model);
    const failed = await waitFor(() => w.find('[data-testid="cip-img-detail-retry"]').exists() && net.some((r) => r.id === AID && r.outcome === "resolved:409"), 100);
    expect(failed, "真实 BoardCanvas 应处于图片详情态，并由真实池/服务收到 409 审批终态").toBe(true);
    await flush(12);
    expect(w.find('[data-im="card-image-detail"]').attributes("data-image-state")).toBe("failed");
    expect(net.filter((r) => r.id === AID && isPreviewRequest(r)).map((r) => r.outcome)).toEqual(["resolved:200"]);
    expect(net.filter((r) => r.id === AID && isContentRequest(r)).map((r) => r.outcome)).toEqual(["resolved:409"]);
    expect(decodes.length).toBe(0);
    allowed = true;
    await w.get('[data-testid="cip-img-detail-retry"]').trigger("click");
    const recoveredDetail = await waitFor(() => { const img = w.find('[data-im="card-image-detail-img"]'); return img.exists() && Boolean(img.attributes("src")); }, 100);
    expect(recoveredDetail, "显式详情重试后应恢复显示原图").toBe(true);
    expect(w.get('[data-im="card-image-detail"]').attributes("data-image-state")).toBe("ready");
    const detailSrc = String(w.get('[data-im="card-image-detail-img"]').attributes("src"));
    expect(await createdBlobs[created.indexOf(detailSrc)].text()).toBe(GOOD);
    expect(decodes.length).toBe(0);
    await zoomBy(vp, 0.25);
    const lite = await waitFor(() => w.find('canvas[data-im="board-lite-canvas"]').attributes("data-li-card-count") === "1", 100);
    expect(lite, "缩放后应有 1 张真实轻量绘制卡").toBe(true);
    const decoded = await waitFor(() => decodes.some((d) => d.decodedFrom === GOOD) && paintedDecoded(GOOD), 80);
    expect(decoded, "R1 RED：详情显式重试成功后 Lite 仍被调度器 blocked，未重新解码并 drawImage 新缩略图").toBe(true);
    expect(paintedDecoded(GOOD)).toBe(true);
    // 详情初始 409 + 重试成功一次 full；Lite 只复用/verify。元数据 /preview 单独计数，不冒充原图 GET。
    expect(net.filter((r) => r.id === AID && isContentRequest(r) && !r.verify).length).toBe(2);
    expect(net.filter((r) => r.id === AID && isPreviewRequest(r)).map((r) => r.outcome)).toEqual(["resolved:200"]);
  });
});

// ---------------------------------------------------------------------------
// Lead 补充交叉：真实 services/attachments.ts 401/403 会先 resetBackend 再抛错，池必须在两 scope 保留终态阻塞；显式 retry 单附件。
// ---------------------------------------------------------------------------
describe("R4 真实封面服务 resetBackend 顺序 × 真池终态", () => {
  it("R4 两个 scope 连续 403 都在池保留阻塞；显式 retry A 只解除 A，B 仍 blocked 不发请求", async () => {
    const AID = "att_scope_auth_a";
    const BID = "att_scope_auth_b";
    const A_GOOD = "AUTH-SCOPE-A-GOOD";
    const B_GOOD = "AUTH-SCOPE-B-GOOD";
    let allowA = false;
    let allowB = false;
    const reads: Array<{ req: NetEntry }> = [];
    handler = (req) => {
      reads.push({ req });
      if (req.id === AID) {
        if (!allowA) return { status: 403, body: JSON.stringify({ detail: "独立测试 A 拒绝" }) };
        if (req.verify) return replyVerify({ ok: true, unchanged: req.expected === "cv-a", content_version: "cv-a" });
        return replyOk(A_GOOD, "cv-a");
      }
      if (req.id === BID) {
        if (!allowB) return { status: 403, body: JSON.stringify({ detail: "独立测试 B 拒绝" }) };
        if (req.verify) return replyVerify({ ok: true, unchanged: req.expected === "cv-b", content_version: "cv-b" });
        return replyOk(B_GOOD, "cv-b");
      }
      return { status: 500, body: JSON.stringify({ detail: "unexpected" }) };
    };
    const { createBoardImageResourcePool } = await import("../../../interactive/render/boardImageResourcePool");
    const pool = createBoardImageResourcePool({ boardId: BOARD });
    try {
      const a = track(mount(CardAttachmentPreview, { props: coverProps(AID, pool) as never }));
      const aFailed = await waitFor(() => a.find('[data-im="card-cover-retry"]').exists() && net.filter((r) => r.id === AID && r.outcome === "resolved:403").length === 1, 100);
      expect(aFailed, "A 真实 403 应显示可重试错误").toBe(true);
      await flush(10);
      expect(a.get('[data-im="card-attachment-preview-state"]').text()).toContain("403");
      expect(mocks.invoke).toHaveBeenCalled();
      expect(reads[0].req.auth).toBe("Bearer independent-token-not-real");
      // 403 先触发真实 resetBackend()；错误后新 scope 也必须仍为 blocked。
      expect(pool.stats().blocked).toBe(1);
      expect(net.filter((r) => r.id === AID).length).toBe(1);
      // 同 scope 内再次 acquire 必须本地终态拒绝、不重新发网络（不会出现 403→reset→blocked丢失→无限重试）。
      await expect(pool.acquire({ identity: { boardId: BOARD, attachmentId: AID }, purpose: "cover", priority: "visible" })).rejects.toBeTruthy();
      expect(net.filter((r) => r.id === AID).length).toBe(1);
      // B 再 403：同样终态阻塞，两个附件同时存在。
      const b = track(mount(CardAttachmentPreview, { props: coverProps(BID, pool) as never }));
      const bFailed = await waitFor(() => b.find('[data-im="card-cover-retry"]').exists() && net.filter((r) => r.id === BID && r.outcome === "resolved:403").length === 1, 100);
      expect(bFailed, "B 真实 403 应显示可重试错误").toBe(true);
      await flush(10);
      expect(pool.stats().blocked).toBe(2);
      expect(net.filter((r) => r.id === BID).length).toBe(1);
      // 只允许 A 并点 A 重试：只有 A 恢复；B 的 block 保留，没有 B 的自动新读。
      allowA = true;
      await a.get('[data-im="card-cover-retry"]').trigger("click");
      const aRecovered = await waitFor(() => { const img = a.find('img[data-im="card-cover-img"]'); return img.exists() && Boolean(img.attributes("src")); }, 100);
      expect(aRecovered, "显式重试 A 应恢复显示且保留已授权字节").toBe(true);
      const aSrc = String(a.get('img[data-im="card-cover-img"]').attributes("src"));
      expect(await createdBlobs[created.indexOf(aSrc)].text()).toBe(A_GOOD);
      await flush(8);
      expect(pool.stats().blocked).toBe(1);
      expect(net.filter((r) => r.id === BID).length).toBe(1);
      expect(b.find('img[data-im="card-cover-img"]').exists()).toBe(false);
      expect(b.find('[data-im="card-cover-retry"]').exists()).toBe(true);
      expect(net.filter((r) => r.id === AID).length).toBe(2);
      // B 显式重试才恢复；A 的内容 id 与 B 的独立请求各自显示自己的字节。
      allowB = true;
      await b.get('[data-im="card-cover-retry"]').trigger("click");
      const bRecovered = await waitFor(() => { const img = b.find('img[data-im="card-cover-img"]'); return img.exists() && Boolean(img.attributes("src")); }, 100);
      expect(bRecovered, "显式重试 B 应恢复显示").toBe(true);
      const bSrc = String(b.get('img[data-im="card-cover-img"]').attributes("src"));
      expect(await createdBlobs[created.indexOf(bSrc)].text()).toBe(B_GOOD);
      expect(pool.stats().blocked).toBe(0);
      expect(revoked).not.toContain(aSrc);
    } finally {
      for (const w of wrappers) { try { w.unmount(); } catch { /* */ } }
      wrappers = [];
      try { pool.dispose(); } catch { /* */ }
      await flushPromises();
    }
  });
});
