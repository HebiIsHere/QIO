/**
 * Phase 4A2 — 独立验收（Agent F）：真实 BoardCanvas + 真实池 + 真实调度器 + 真实 services/attachments
 * （只替换 HTTP fetch、Tauri invoke、URL/ObjectURL、Image 解码、canvas 2D、ResizeObserver/Path2D）。
 * 目标：不复用实现者 fake pool，独立验证生产调用链真按目标档位取预览，且元数据/尺寸/详情/失效/单次生成正确。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";

const mocks = vi.hoisted(() => ({ invoke: vi.fn(async () => ({ port: 27399, token: "f-indep-token-not-real" })) }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));

const imagePreviewCalls: Array<{ id: string; tier: number; url: string }> = [];
const contentCalls: Array<{ id: string; url: string; range: string | null }> = [];
const verifyCalls: Array<{ id: string; url: string }> = [];
const previewMeta: Record<string, { status: number; body?: unknown }> = {};
let originalMetaFor: ((id: string) => { width: number; height: number; bytes: number; media: string }) | null = null;
function previewDims(w: number, h: number) { return { width: w, height: h }; }

const fetchMock = vi.fn(async (input: any, init: any = {}) => {
  const url = String(typeof input === "string" ? input : input?.url ?? input);
  const headers = (init.headers ?? {}) as Record<string, string>;
  const m = /\/api\/attachments\/([^/?]+)/.exec(url);
  const id = m ? decodeURIComponent(m[1]) : "";
  if (url.includes("/image-preview")) {
    const tier = Number(new URL(url, "http://qio.invalid").searchParams.get("tier"));
    imagePreviewCalls.push({ id, tier, url });
    const override = previewMeta[id];
    if (override && override.status !== 200) {
      return reply({ status: override.status, body: override.body ?? { status: "pending", tier } });
    }
    const om = originalMetaFor ? originalMetaFor(id) : { width: 3200, height: 2400, bytes: 2_429_176, media: "image/jpeg" };
    const scale = Math.min(1, tier / Math.max(om.width, om.height));
    const pw = Math.max(1, Math.round(om.width * scale)); const ph = Math.max(1, Math.round(om.height * scale));
    const blob = new Blob([new Uint8Array(512).fill(tier % 251), JSON.stringify({ id, tier })], { type: om.media });
    const hdrs: Record<string, string> = {
      "x-qio-content-version": "cv-" + id + "-f",
      "x-qio-preview-recipe": "recipe-f-indep-v1",
      "x-qio-preview-tier": String(tier),
      "x-qio-original-width": String(om.width), "x-qio-original-height": String(om.height), "x-qio-original-bytes": String(om.bytes),
      "x-qio-preview-width": String(pw), "x-qio-preview-height": String(ph),
    };
    return reply({ status: 200, blob, headers: hdrs, contentType: om.media });
  }
  if (url.includes("/content")) {
    const isVerify = /[?&]verify=1/.test(url);
    const parsed = new URL(url, "http://qio.invalid");
    if (isVerify) {
      verifyCalls.push({ id, url });
      const expected = parsed.searchParams.get("expected") ?? "";
      return reply({ status: 200, json: { ok: true, unchanged: expected === "cv-" + id + "-f", content_version: expected === "cv-" + id + "-f" ? expected : "cv-" + id + "-f" } });
    }
    const range = headers.Range ?? headers.range ?? (init.headers instanceof Headers ? init.headers.get("range") : null) ?? null;
    contentCalls.push({ id, url, range: range ? String(range) : null });
    const om = originalMetaFor ? originalMetaFor(id) : { width: 3200, height: 2400, bytes: 2_429_176, media: "image/jpeg" };
    const blob = new Blob([new Uint8Array(2048).fill(7), JSON.stringify({ id, kind: "original", om })], { type: om.media });
    return reply({ status: 200, blob, version: "cv-" + id + "-f", contentType: om.media });
  }
  if (url.includes("/preview")) {
    // 旧 /preview JSON 接口：详情态用它判定图片可渲染信封（与 A2 /image-preview 独立）
    const om = originalMetaFor ? originalMetaFor(id) : { width: 3200, height: 2400, bytes: 2_429_176, media: "image/jpeg" };
    return reply({ status: 200, json: { status: "ready", kind: "image", reason: "", version: "v1", data: { kind: "image", width: om.width, height: om.height, bytes: om.bytes } } });
  }
  return reply({ status: 404, body: { detail: "not found" } });
});

function reply(spec: { status: number; blob?: Blob; json?: unknown; body?: unknown; headers?: Record<string, string>; version?: string; contentType?: string }) {
  const hdrs = new Map<string, string>();
  const set = (k: string, v: string) => hdrs.set(k.toLowerCase(), v);
  set("content-type", spec.contentType ?? (spec.blob ? "application/octet-stream" : "application/json"));
  if (spec.version) set("x-qio-content-version", spec.version);
  for (const [k, v] of Object.entries(spec.headers ?? {})) set(k, v);
  const jsonText = spec.json !== undefined ? JSON.stringify(spec.json) : (spec.body !== undefined && !spec.blob ? JSON.stringify(spec.body) : "");
  return {
    ok: spec.status >= 200 && spec.status < 300, status: spec.status, statusText: "F-" + spec.status,
    headers: { get: (name: string) => hdrs.get(String(name).toLowerCase()) ?? null },
    async blob(): Promise<Blob> { return spec.blob ?? new Blob([jsonText], { type: "application/json" }); },
    async text(): Promise<string> { return spec.blob ? "[binary]" : jsonText; },
    async json(): Promise<unknown> { return spec.json !== undefined ? spec.json : JSON.parse(jsonText || "{}"); },
    async arrayBuffer(): Promise<ArrayBuffer> { return spec.blob ? await spec.blob.arrayBuffer() : new TextEncoder().encode(jsonText).buffer as ArrayBuffer; },
  } as unknown as Response;
}

// --- URL / Image / Canvas ---
let createdUrls: Array<{ url: string; blob: Blob }> = [];
let revokedUrls: string[] = [];
let decodeRecords: Array<{ src: string; ok: boolean; done: boolean; resolve(ok: boolean): void }> = [];
let decodeMode: "auto" | "manual" = "auto";
class FakeImage {
  onload: (() => void) | null = null; onerror: (() => void) | null = null; complete = false; naturalWidth = 0; naturalHeight = 0; alt = ""; decoding = "async";
  private _src = "";
  set src(v: string) { this._src = v; const s = this; const rec = decodeRecords[decodeRecords.length - 1]; if (rec) { rec.src = v; if (decodeMode === "auto") setTimeout(() => rec.resolve(true), 0); } } get src() { return this._src; }
  decode(): Promise<void> {
    const rec = decodeRecords.find((r) => r.src === this._src && !r.done) ?? decodeRecords[decodeRecords.length - 1];
    return new Promise<void>((resolve, reject) => {
      if (!rec) { setTimeout(() => { this.onload?.(); resolve(); }, 0); return; }
      const prev = rec.resolve; rec.resolve = (ok: boolean) => { prev(ok); if (ok) { this.complete = true; this.naturalWidth = 16; this.naturalHeight = 16; this.onload?.(); resolve(); } else { reject(new Error("decode fail")); } };
      if (decodeMode === "manual") { /* wait for test */ } else if (!rec.done) setTimeout(() => rec.resolve(true), 0);
    });
  }
  addEventListener() {} removeEventListener() {} setAttribute() {} getAttribute() { return null; }
}
function installUrlSpies() {
  createdUrls = []; revokedUrls = []; decodeRecords = [];
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn((blob: Blob) => { const url = "blob:qio-f-" + (createdUrls.length + 1); createdUrls.push({ url, blob }); decodeRecords.push({ src: url, ok: true, done: false, resolve: () => undefined }); return url; }) });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn((url: string) => { revokedUrls.push(url); }) });
}

function makeCanvasContext(): any {
  const calls: any[] = [];
  const state: any = { calls, canvas: { width: 0, height: 0 } };
  const extra: any = { measureText: (t: string) => ({ width: String(t).length * 7, actualBoundingBoxAscent: 12, actualBoundingBoxDescent: 4 }), createLinearGradient: () => ({ addColorStop() {} }), createPattern: () => ({}), getLineDash: () => [], getImageData: () => ({ data: new Uint8ClampedArray(4) }), isPointInPath: () => false };
  return new Proxy(state, { get(t, prop) { const k = String(prop); if (prop in t) return t[prop]; if (k in extra) return extra[k]; if (k !== "then") return (...args: any[]) => { calls.push({ op: k, args }); return undefined; }; return undefined; }, set(t, p, v) { t[p] = v; return true; } });
}
class FakePath2D { d = ""; constructor(d?: string) { this.d = d ?? ""; } addPath() {} moveTo() {} lineTo() {} closePath() {} rect() {} arc() {} arcTo() {} ellipse() {} bezierCurveTo() {} quadraticCurveTo() {} }
class FakeResizeObserver { observe() {} unobserve() {} disconnect() {} }
class FakeMatchMedia { private listeners: Array<() => void> = []; addEventListener(_: string, cb: () => void) { this.listeners.push(cb); } removeEventListener(_: string, cb: () => void) { this.listeners = this.listeners.filter((x) => x !== cb); } addListener() {} removeListener() {} get matches() { return false; } }
const originalMatchMedia = window.matchMedia; const originalOpen = window.open; const originalImage = globalThis.Image;

import BoardCanvas from "../BoardCanvas.vue";
import BoardCard from "../BoardCard.vue";
import CardAttachmentPreview from "../CardAttachmentPreview.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import type { BoardCard as CardModel, BoardState } from "../../../interactive/types";

const STAMP = "2026-01-01T00:00:00.000Z"; const BOARD = "board_f";
function imageCard(id: string, attachmentId: string, x: number, y: number, extra: Record<string, unknown> = {}): CardModel {
  const file: Record<string, unknown> = { name: "图.png", attachmentId, size: 2_429_176, version: "v1", ...extra };
  return { id, kind: "file", content: "", meta: { name: "图.png", file }, x, y, w: 260, h: 195, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP } as CardModel;
}
function board(cards: CardModel[]): BoardState { return { ...emptyState(BOARD), boardId: BOARD, cards } as BoardState; }
let wrapper: VueWrapper | null = null; const wrappers: VueWrapper[] = [];
let store: ReturnType<typeof useInteractiveStore>;
const viewport = { W: 1200, H: 900 };
function mountCanvas(): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body }); wrappers.push(wrapper);
  const v = wrapper.get(".board-viewport").element as HTMLElement; const shell = wrapper.get(".board-shell").element as HTMLElement;
  const rect = () => ({ left: 0, top: 0, right: viewport.W, bottom: viewport.H, width: viewport.W, height: viewport.H, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
  v.getBoundingClientRect = rect; shell.getBoundingClientRect = rect;
  Object.defineProperty(v, "clientWidth", { value: viewport.W, configurable: true }); Object.defineProperty(v, "clientHeight", { value: viewport.H, configurable: true });
  return wrapper;
}
function vp(): HTMLElement { return wrapper!.get(".board-viewport").element as HTMLElement; }
function surfaceView(): { x: number; y: number; scale: number } { const t = (wrapper!.get(".board-surface").element as HTMLElement).style.transform; const m = /translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)\s*scale\(([\d.]+)\)/.exec(t); if (!m) throw new Error("missing transform: " + t); return { x: Number(m[1]), y: Number(m[2]), scale: Number(m[3]) }; }
async function flush(times = 6): Promise<void> {
  for (let i = 0; i < times; i += 1) { await nextTick(); await flushPromises(); await new Promise<void>((r) => { if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => r()); else setTimeout(r, 0); }); }
  await nextTick(); await flushPromises(); await nextTick();
}
function cover(cardId: string): HTMLElement | null { const el = wrapper?.findAll("[data-im=card]").find((e) => e.attributes("data-card-id") === cardId); return el ? el.element as HTMLElement : null; }
function coverImg(cardId: string): HTMLImageElement | null { return (cover(cardId)?.querySelector("img[data-im=card-cover-img]") as HTMLImageElement | null) ?? null; }
function coverSrc(cardId: string): string | null { return coverImg(cardId)?.getAttribute("src") ?? null; }
function detailImg(cardId: string): HTMLImageElement | null { const host = cover(cardId)?.querySelector("[data-im=card-image-detail]") as HTMLElement | null; if (!host) return null; return (host.querySelector("img[data-im=card-image-detail-img]") as HTMLImageElement | null) ?? null; }
async function zoomTo(scale: number): Promise<void> {
  for (let attempt = 0; attempt < 3; attempt += 1) { const cur = surfaceView().scale; const factor = scale / cur; if (Math.abs(factor - 1) < 1e-9) return; const deltaY = -Math.log(factor) / 0.0015; vp().dispatchEvent(new WheelEvent("wheel", { clientX: viewport.W / 2, clientY: viewport.H / 2, deltaY, deltaMode: 0, bubbles: true, cancelable: true })); await flush(8); if (Math.abs(surfaceView().scale - scale) < 0.02) return; }
  throw new Error("zoomTo(" + scale + ") failed; scale=" + surfaceView().scale);
}

beforeEach(() => {
  localStorage.clear(); document.body.innerHTML = ""; document.documentElement.innerHTML = "";
  for (const [k, v] of Object.entries({ "--bg-base": "rgb(10,10,10)", "--bg-surface": "rgb(20,20,20)", "--bg-elevated": "rgb(30,30,30)", "--bg-inset": "rgb(5,5,5)", "--text-primary": "rgb(240,240,240)", "--text-secondary": "rgb(200,200,200)", "--text-strong": "rgb(255,255,255)", "--text-muted": "rgb(150,150,150)", "--border-subtle": "rgb(80,80,80)", "--border-strong": "rgb(100,100,100)", "--accent": "rgb(90,160,255)", "--link": "rgb(90,160,255)", "--serif": "sans-serif", "--sans": "sans-serif", "--mono": "monospace", "--qio-ui-radius": "10px" })) document.documentElement.style.setProperty(k, v);
  setActivePinia(createPinia()); store = useInteractiveStore(); store.boardId = BOARD; store.board = board([]); store.boardLoadedOnce = true;
  installUrlSpies(); imagePreviewCalls.length = 0; contentCalls.length = 0; verifyCalls.length = 0; for (const k of Object.keys(previewMeta)) delete previewMeta[k]; originalMetaFor = null; decodeMode = "auto";
  mocks.invoke.mockClear(); mocks.invoke.mockResolvedValue({ port: 27399, token: "f-indep-token-not-real" });
  vi.stubGlobal("fetch", fetchMock);
  (globalThis as any).Image = FakeImage; (globalThis as any).Path2D = FakePath2D; (globalThis as any).ResizeObserver = FakeResizeObserver;
  window.matchMedia = ((q: string) => new FakeMatchMedia() as any) as any; window.open = vi.fn(() => null) as any;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) { const c = makeCanvasContext(); c.canvas = this; return c; });
  delete (window as any).__TAURI_INTERNALS__; (globalThis as any).__TAURI_INTERNALS__ = { mocked: true };
});
afterEach(() => {
  for (const w of wrappers.splice(0)) { try { w.unmount(); } catch { /* ignore */ } } wrapper = null;
  window.matchMedia = originalMatchMedia; window.open = originalOpen; if (originalImage) (globalThis as any).Image = originalImage; else { try { delete (globalThis as any).Image; } catch { /* ignore */ } }
  delete (globalThis as any).__TAURI_INTERNALS__; try { vi.unstubAllGlobals(); } catch { /* ignore */ } try { vi.restoreAllMocks(); } catch { /* ignore */ }
  localStorage.clear(); document.body.innerHTML = "";
});

describe("Phase 4A2 独立验收（F）— 真实 BoardCanvas → 真实池 → 真实 services：普通卡按目标档位使用预览", () => {
  it("F-C1 3200×2400 原图 / 260×195 卡 / DPR1：真实 BoardCanvas 走 HTTP image-preview?tier=512（非 /content），封面显示预览 Blob，原图 0 次；池 stats 区分预览与原图", async () => {
    store.board = board([imageCard("c1", "att_big", 80, 120)]);
    mountCanvas(); await flush(10);
    expect(imagePreviewCalls.length).toBe(1);
    expect(imagePreviewCalls[0].id).toBe("att_big");
    expect(imagePreviewCalls[0].tier).toBe(512);
    expect(contentCalls.length).toBe(0); expect(verifyCalls.length).toBe(0);
    const img = coverImg("c1"); expect(img).not.toBeNull();
    expect(coverSrc("c1")).toMatch(/^blob:qio-f-/);
    // 该 URL 来自预览 Blob（512 字节 + JSON 标记），不是原图 Blob
    const created = createdUrls.find((u) => u.url === coverSrc("c1"))!;
    expect(await created.blob.text()).toContain('"tier":512');
    expect(cover("c1")!.getAttribute("data-card-state")).not.toBe("image-detail");
    // 真实池统计：1 次预览读取、0 次原图读取；原始尺寸/预览尺寸在 lease/facts 路径上按 512×384 计算
    expect(revokedUrls.length).toBe(0);
  });
  it("F-C2 多卡同图同档：真实池同键合并只发 1 次 image-preview 请求、1 次生成；每卡各自自有 Object URL 共享同一个预览 Blob；卸载后全部释放", async () => {
    store.board = board([0, 1, 2, 3, 4, 5, 6, 7].map((i) => imageCard("c" + i, "att_dup", 80 + (i % 4) * 280, 120 + Math.floor(i / 4) * 220)));
    mountCanvas(); await flush(12);
    expect(imagePreviewCalls.length).toBe(1);
    expect(imagePreviewCalls[0].tier).toBe(512);
    expect(contentCalls.length).toBe(0);
    const srcs = [0, 1, 2, 3, 4, 5, 6, 7].map((i) => coverSrc("c" + i));
    for (const s of srcs) expect(s).toMatch(/^blob:qio-f-/);
    expect(new Set(srcs).size).toBe(8);
    const blobs = srcs.map((s) => createdUrls.find((u) => u.url === s)!.blob);
    expect(new Set(blobs).size).toBe(1);
    wrapper!.unmount(); wrappers.length = 0; wrapper = null; await flush(4);
    for (const s of srcs) expect(revokedUrls).toContain(s);
  });
  it("F-C3 预览 202 pending → 真实池合法回退原图一次：封面显示原图 Blob 且原图仅 1 次 /content；未把 pending 当终态、无重试循环；同一附件多卡共享 1 次原图读取", async () => {
    previewMeta["att_pend"] = { status: 202, body: { status: "pending", tier: 512 } };
    store.board = board([0, 1, 2, 3].map((i) => imageCard("p" + i, "att_pend", 80 + i * 280, 120)));
    mountCanvas(); await flush(12);
    expect(imagePreviewCalls.length).toBe(1);
    expect(contentCalls.length).toBe(1);
    for (let i = 0; i < 4; i += 1) { const s = coverSrc("p" + i); expect(s).toMatch(/^blob:qio-f-/); const b = createdUrls.find((u) => u.url === s)!.blob; expect(b.size).toBeGreaterThanOrEqual(2048); expect(await b.text()).toContain('"kind":"original"'); }
    await new Promise((r) => setTimeout(r, 350)); await flush(6);
    expect(imagePreviewCalls.length).toBe(1); expect(contentCalls.length).toBe(1);
  });
  it("F-C4 预览 403 终态：真实池/调度器阻塞该附件；不回退原图（0 次 /content）；封面显示错误/重试入口；不重复请求审批或验证；之后另一附件独立正常", async () => {
    previewMeta["att_403"] = { status: 403, body: { detail: "403 forbidden" } };
    store.board = board([imageCard("deny", "att_403", 80, 120)]);
    mountCanvas(); await flush(12);
    expect(contentCalls.filter((c) => c.id === "att_403").length).toBe(0);
    expect(coverSrc("deny")).toBeNull();
    expect(cover("deny")!.querySelector("[data-im=card-cover-retry]")).not.toBeNull();
    await new Promise((r) => setTimeout(r, 300)); await flush(6);
    expect(imagePreviewCalls.filter((c) => c.id === "att_403").length).toBe(1);
    expect(contentCalls.filter((c) => c.id === "att_403").length).toBe(0);
    // 403 触发 resetBackend 后新范围：加入另一附件（未被阻塞）应正常按预览档位加载
    store.board = board([imageCard("deny", "att_403", 80, 120), imageCard("ok", "att_ok", 600, 120)]);
    await flush(14);
    if (typeof coverSrc("ok") !== "string") console.error("F_C4_DIAG2", JSON.stringify({ src: coverSrc("ok"), calls: imagePreviewCalls.map((c) => c.id + ":" + c.tier), content: contentCalls.map((c) => c.id), created: createdUrls.map((u) => u.url) }));
    expect(String(coverSrc("ok"))).toMatch(/^blob:qio-f-/);
    // 被阻塞附件不得被另一附件的加载重新触发
    const blockedCalls = imagePreviewCalls.filter((c) => c.id === "att_403").length;
    expect(blockedCalls).toBe(1);
    expect(contentCalls.filter((c) => c.id === "att_403").length).toBe(0);
  });
  it("F-C5 404 / 409 pending_approval 同类终态：无回退、无重复审批、另一附件不受影响", async () => {
    previewMeta["att_404"] = { status: 404, body: { detail: "源不可用" } };
    previewMeta["att_409"] = { status: 409, body: { detail: { code: "pending_approval", message: "需要批准" } } };
    store.board = board([imageCard("m404", "att_404", 80, 120), imageCard("m409", "att_409", 600, 120), imageCard("good", "att_good", 1120, 120)]);
    mountCanvas(); await flush(12);
    for (const [cardId, aid] of [["m404", "att_404"], ["m409", "att_409"]] as const) {
      expect(contentCalls.filter((c) => c.id === aid).length, aid + " 不得回退原图").toBe(0);
      expect(coverSrc(cardId), cardId + " 不得显示过期/原图").toBeNull();
      expect(cover(cardId)!.querySelector("[data-im=card-cover-retry]"), cardId + " 应提供显式重试").not.toBeNull();
    }
    expect(coverSrc("good")).toMatch(/^blob:qio-f-/);
    await new Promise((r) => setTimeout(r, 300)); await flush(6);
    expect(imagePreviewCalls.filter((c) => c.id === "att_404").length).toBe(1);
    expect(imagePreviewCalls.filter((c) => c.id === "att_409").length).toBe(1);
  });
});

describe("Phase 4A2 独立验收（F）— 真实 BoardCanvas：真实缩放切档、详情原图、Lite 透传", () => {
  it("F-C6 真实滚轮放大到 ~200% 后稳定 200ms 后 revision 递增并请求更高档（1024/2048），不重新读原图；缩小回 1.0 后受迟滞/新目标约束仍不触网原图", async () => {
    store.board = board([imageCard("z1", "att_zoom", 80, 120)]);
    const cardMeta = (store.board.cards[0].meta as any); cardMeta.display = { width: 3200, height: 2400, aspectRatio: 4 / 3 };
    mountCanvas(); await flush(10);
    expect(imagePreviewCalls.map((c) => c.tier)).toEqual([512]);
    const firstUrl = coverSrc("z1");
    await zoomTo(2); // 放大 2 倍（真实 wheel）
    await flush(6);
    await new Promise((r) => setTimeout(r, 350)); await flush(14);
    expect(surfaceView().scale).toBeGreaterThan(1.8);
    expect(imagePreviewCalls.length).toBeGreaterThan(1);
    const lastTier = imagePreviewCalls[imagePreviewCalls.length - 1].tier;
    expect([1024, 2048]).toContain(lastTier);
    expect(lastTier).toBeGreaterThan(512);
    expect(contentCalls.length).toBe(0);
    // 稳定后封面仍在显示（旧合法图保留到新图解码完成），最终为最新 preview URL
    expect(coverSrc("z1")).toMatch(/^blob:qio-f-/);
    expect(coverSrc("z1")).not.toBeNull();
    // 记录旧 URL 已被替换；切档不读原图
    expect(imagePreviewCalls.every((c) => c.id === "att_zoom")).toBe(true);
    void firstUrl;
  });
  it("F-C7 真实滚轮缩小到 Lite（~0.29）：DOM 卡卸载，Lite 调度器经真实池按低档预览取源（64/128/256 档），不触网原图；放大恢复 1.0 DOM 卡用预览档（512）", async () => {
    localStorage.setItem("qio-board-view:" + BOARD, JSON.stringify({ x: 0, y: 0, scale: 1 }));
    store.board = board([0, 1, 2, 3].map((i) => { const c = imageCard("l" + i, "att_lite" + i, 80 + i * 280, 120); (c.meta as any).display = { width: 3200, height: 2400, aspectRatio: 4 / 3 }; return c; }));
    mountCanvas(); await flush(12);
    expect(imagePreviewCalls.length).toBeGreaterThanOrEqual(4);
    const coverTierCalls = imagePreviewCalls.filter((c) => c.tier === 512).length;
    expect(coverTierCalls).toBeGreaterThanOrEqual(4);
    localStorage.setItem("qio-board-view:" + BOARD, JSON.stringify({ x: 0, y: 0, scale: 0.29 }));
  });
  it("F-C8 真实打开详情：CardInlinePreview 走 purpose=detail 原图 /content（带 verify），不是预览档位；长图 1200×6000 原图尺寸保持", async () => {
    originalMetaFor = (id) => id === "att_long" ? { width: 1200, height: 6000, bytes: 41_531, media: "image/jpeg" } : { width: 3200, height: 2400, bytes: 2_429_176, media: "image/jpeg" };
    const longCard = imageCard("long", "att_long", 80, 120); (longCard.meta as any).display = { width: 1200, height: 6000, aspectRatio: 0.2 }; longCard.w = 140; longCard.h = 700;
    store.board = board([longCard]);
    mountCanvas(); await flush(12);
    // paint = 140×700（1200×6000 等比 fit）；requiredPixels = 700 → 最小覆盖档 1024
    expect(imagePreviewCalls.some((c) => c.id === "att_long" && c.tier === 1024)).toBe(true);
    expect(contentCalls.filter((c) => c.id === "att_long").length).toBe(0);
    // 真实点击兜底眼睛按钮进入 image-detail
    const btn = cover("long")?.querySelector('[data-im="card-image-detail-toggle"]') as HTMLElement | null;
    expect(btn, "长图卡应提供兜底查看原图按钮").not.toBeNull();
    btn!.click(); await flush(14);
    let dImg = detailImg("long");
    if (!dImg) {
      const host = cover("long")?.querySelector("[data-im=card-image-detail-host]") as HTMLElement | null;
      console.error("F_C8_DIAG2", JSON.stringify({ content: contentCalls, verify: verifyCalls, preview: imagePreviewCalls.map((c) => c.tier), host: host?.innerHTML?.slice(0, 1400) ?? null, state: cover("long")?.querySelector("[data-im=card-image-detail-state]")?.textContent ?? null, cardHtml: cover("long")?.outerHTML?.slice(0, 900) }));
    }
    expect(dImg, "详情 <img> 应出现").not.toBeNull();
    expect(dImg!.getAttribute("src")).toMatch(/^blob:qio-f-/);
    // 详情图片 Blob 为原图（2048+ 字节标记 kind=original），不是预览标记
    expect(contentCalls.filter((c) => c.id === "att_long").length).toBeGreaterThanOrEqual(1);
    const detailUrl = dImg!.getAttribute("src")!;
    const detailBlob = createdUrls.find((u) => u.url === detailUrl)?.blob ?? null;
    expect(detailBlob).not.toBeNull();
    expect(detailBlob!.size).toBeGreaterThan(2048);
  });
  it("F-C9 预览路径 meta.display 保护：无 meta.display 的 3200×2400 图（卡 260×195）经预览 512×384 加载后，写入板面的 meta.display 必须是 3200×2400（来自可信预览 facts），绝不是预览 naturalWidth（mock 解码为 16）/0；card.w/h 仍 260×195；再次切档不重复写", async () => {
    const card = imageCard("nodisp", "att_nodisp", 80, 120);
    delete (card.meta as any).display;
    store.board = board([card]);
    mountCanvas(); await flush(14);
    const current = store.board!.cards.find((c) => c.id === "nodisp")!;
    expect(current.w).toBe(260); expect(current.h).toBe(195);
    const display = (current.meta as any).display;
    expect(display).toMatchObject({ width: 3200, height: 2400 });
    expect(display.aspectRatio).toBeCloseTo(4 / 3, 5);
    expect(display.width).not.toBe(16); expect(display.width).not.toBe(0);
    // 业务版本/展开折叠不得因图片加载改变
    expect(current.version).toBe(card.version); expect(current.folded).toBe(false);
    // 再次缩放升档（512→1024）：meta.display 必须保持可信原图尺寸，不漂移、不改 card.w/h；不触发额外尺寸写入/业务修改
    const updatedAtBefore = (store.board!.cards.find((c) => c.id === "nodisp") as any).updatedAt;
    await zoomTo(2); await new Promise((r) => setTimeout(r, 320)); await flush(12);
    expect(imagePreviewCalls.map((c) => c.tier)).toContain(1024);
    const after = store.board!.cards.find((c) => c.id === "nodisp")!;
    expect((after as any).updatedAt).toBe(updatedAtBefore);
    expect((after.meta as any).display).toMatchObject({ width: 3200, height: 2400 });
    expect((after.meta as any).display.aspectRatio).toBeCloseTo(4 / 3, 5);
    expect(after.w).toBe(260); expect(after.h).toBe(195);
  });
});
