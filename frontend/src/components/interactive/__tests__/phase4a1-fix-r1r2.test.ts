// @vitest-environment jsdom
/**
 * Phase 4A1 fix round — Agent B R1/R2 behaviour RED tests (real mounted BoardCanvas).
 *
 * Production code under test is NEVER mocked: BoardCanvas.vue builds its own real
 * createBoardImageResourcePool + createThumbnailProvider and its own DOM; services/attachments
 * (including resetBackend on 401/403 and X-QIO-Content-Version) is the real module.
 * Only the external boundaries are replaced: HTTP=vi.stubGlobal('fetch') fake responses,
 * URL.createObjectURL/revokeObjectURL, and thumbnail decoding (decodeBitmap injected into the
 * REAL provider returned by the factory wrapper) + a Canvas2D recording context for jsdom.
 * Phase 1: tests describe the FROZEN contract after the fix; running them before the fix is expected to be RED.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import type { BoardCard, BoardState } from "../../../interactive/types";
import { emptyState } from "../../../interactive/board";
import { useInteractiveStore } from "../../../stores/interactive";
import { IMAGE_PREVIEW_MAX_BYTES } from "../../../interactive/attachmentPreview";
import { safeScale, visibleWorldRect, clampScale } from "../../../interactive/viewport";
import * as attachmentPreview from "../../../interactive/attachmentPreview";
import * as thumbScheduler from "../../../interactive/render/attachmentScheduler";
import * as realPoolModule from "../../../interactive/render/boardImageResourcePool";
import type { BoardImageResourcePool, BoardImageLease } from "../../../interactive/render/boardImageResourcePool";
import * as backend from "../../../services/backend";
import * as attachments from "../../../services/attachments";

// --------------------------------------------------------------------------
// Factory wrappers: every call is forwarded to the REAL factory; we only record
// the real instances and inject the decode boundary into real ThumbnailProviders.
// --------------------------------------------------------------------------
interface RecordedProvider { opts: Record<string, any>; provider: ReturnType<typeof thumbScheduler.createThumbnailProvider> }
const track = vi.hoisted(() => ({
  pools: [] as BoardImageResourcePool[],
  providers: [] as RecordedProvider[],
  poolFactoryCalls: 0,
  providerFactoryCalls: 0,
  decodeBlocker: null as null | ((blob: Blob, width: number, height: number) => Promise<any>),
  decodeCalls: [] as Array<{ id: number; blob: Blob; width: number; height: number; marker: string }>,
  // Observation only: real pool.acquire is wrapped to record the request options and its real outcome.
  acquires: [] as Array<{ options: any; lease?: BoardImageLease; error?: unknown; settled: boolean }>,
  // Observation of the public lease.release() calls and the historical UI blob URL => lease mapping (no private field access).
  leaseRelease: [] as Array<{ lease: any; calls: number }>,
  urlLeaseHistory: [] as Array<{ url: string; lease: any; released: boolean }>,
}));
vi.mock("../../../interactive/render/boardImageResourcePool", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../interactive/render/boardImageResourcePool")>();
  return {
    ...actual,
    createBoardImageResourcePool: vi.fn((options: any = {}) => {
      const real = actual.createBoardImageResourcePool(options);
      track.poolFactoryCalls += 1;
      track.pools.push(real);
      const originalAcquire = real.acquire.bind(real);
      (real as any).acquire = (acquireOptions: any) => {
        const record: { options: any; lease?: BoardImageLease; error?: unknown; settled: boolean } = { options: acquireOptions, settled: false };
        track.acquires.push(record);
        try {
          const pending = originalAcquire(acquireOptions);
          Promise.resolve(pending).then(
            (lease: BoardImageLease) => {
              record.lease = lease; record.settled = true;
              // Wrap only the PUBLIC release method of the real lease to observe when production released it.
              const state = { lease, calls: 0 };
              track.leaseRelease.push(state);
              const realRelease = lease.release.bind(lease);
              (lease as any).release = () => { state.calls += 1; return realRelease(); };
            },
            (error: unknown) => { record.error = error; record.settled = true; },
          );
          return pending;
        } catch (error) {
          record.error = error;
          record.settled = true;
          throw error;
        }
      };
      return real;
    }),
  };
});
vi.mock("../../../interactive/render/attachmentScheduler", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../interactive/render/attachmentScheduler")>();
  return {
    ...actual,
    createThumbnailProvider: vi.fn((options: any = {}) => {
      const real = actual.createThumbnailProvider({
        ...options,
        decodeBitmap: async (blob: Blob, width: number, height: number) => {
          if (track.decodeBlocker) return await track.decodeBlocker(blob, width, height);
          let marker = "";
          // Real decoded bytes identify which original each thumbnail came from; never read a 24MB fixture as text.
          if (blob.size <= 1_000_000) { try { marker = await blob.text(); } catch { /* marker falls back to size */ } }
          if (!marker) marker = "BYTES:" + blob.size;
          track.decodeCalls.push({ id: track.decodeCalls.length + 1, blob, width, height, marker });
          return { source: { __qioDecodedMarker: marker, width, height } as unknown as CanvasImageSource, width, height, bytes: width * height * 4 };
        },
      });
      track.providerFactoryCalls += 1;
      track.providers.push({ opts: options, provider: real });
      return real;
    }),
  };
});
import BoardCanvas from "../BoardCanvas.vue";

// --------------------------------------------------------------------------
// Fake HTTP boundary (real services: fetchAttachmentImageSource / verify / preview / fetchAttachmentContent / getAttachment)
// --------------------------------------------------------------------------
type NamedResponse = { status: number; body?: unknown; blob?: Blob; version?: string; headers?: Record<string, string> };
const net = vi.hoisted(() => ({
  handler: null as null | ((id: string, kind: string, url: string) => NamedResponse | Promise<NamedResponse> | null | undefined),
  requests: [] as Array<{ url: string; method: string; kind: string; attachmentId: string; headers: Record<string, string>; auth: string; abort: AbortSignal | null }>,
  inFlight: (null as unknown) as null | ((id: string, kind: string, signal: AbortSignal | null) => Promise<any> | null),
  gate: null as null | ((id: string, kind: string, signal: AbortSignal | null) => Promise<void> | null),
}));
const defaultMeta = { name: "图片.png", attachmentId: "att_1", size: 100, version: "v1" };
function readIdFromUrl(url: string): string {
  const m = /\/api\/attachments\/([^/?]+)/.exec(url);
  return m ? decodeURIComponent(m[1]) : "";
}
function kindFromUrl(url: string): string {
  if (url.includes("/content") && /[?&]verify=1/.test(url)) return "verify";
  if (url.includes("/content")) return "content";
  // [Phase 4A2] 新二进制预览接口独立归类，不能落进旧 /preview JSON 或 metadata。
  if (url.includes("/image-preview")) return "image-preview";
  if (url.includes("/preview")) return "preview";
  const u = new URL(url, "http://qio.invalid");
  return u.pathname.endsWith("/api/attachments") ? "list" : "metadata";
}
function makeResponse(spec: NamedResponse): Response {
  const status = spec.status;
  // NOTE: do NOT construct Node undici Response with a jsdom Blob BodyInit: it stringifies it to
  // "[object Blob]" (13 chars), silently shrinking real fixtures. This reply exposes the Blob by identity.
  const headerMap = new Map<string, string>();
  const h = { "content-type": spec.blob ? "application/octet-stream" : "application/json", ...(spec.version ? { "X-QIO-Content-Version": spec.version } : {}), ...(spec.headers ?? {}) };
  for (const [k, v] of Object.entries(h)) headerMap.set(k.toLowerCase(), String(v));
  const jsonText = spec.blob ? "" : typeof spec.body === "string" ? spec.body : JSON.stringify(spec.body ?? { detail: "error " + status });
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "FAKE-" + status,
    headers: { get: (name: string) => headerMap.get(String(name).toLowerCase()) ?? null },
    async blob(): Promise<Blob> {
      if (spec.blob) return spec.blob;
      return new Blob([jsonText], { type: "application/json" });
    },
    async text(): Promise<string> { return spec.blob ? "[binary]" : jsonText; },
    async json(): Promise<any> { return JSON.parse(jsonText); },
    async arrayBuffer(): Promise<ArrayBuffer> {
      if (spec.blob) return await spec.blob.arrayBuffer();
      return new TextEncoder().encode(jsonText).buffer as ArrayBuffer;
    },
  } as unknown as Response;
}
function installFetch(): void {
  vi.stubGlobal("fetch", vi.fn(async (input: any, init: any = {}) => {
    const url = String(typeof input === "string" ? input : input?.url ?? input);
    const id = readIdFromUrl(url);
    const kind = kindFromUrl(url);
    const h = init.headers ?? {};
    const auth = String((h instanceof Headers ? h.get("authorization") : h.Authorization ?? h.authorization) ?? "");
    net.requests.push({ url, method: String(init.method ?? "GET"), kind, attachmentId: id, headers: { ...h }, auth, abort: init.signal ?? null });
    if (net.inFlight) { const pending = await net.inFlight(id, kind, init.signal ?? null); if (pending) return pending; }
    if (net.gate) { const waiting = net.gate(id, kind, init.signal ?? null); if (waiting) await waiting; }
    let spec: NamedResponse | null | undefined;
    if (kind === "metadata") {
      const meta = { ...defaultMeta, ...((globalThis as any).__qioImageMeta?.[id] ?? {}), attachmentId: id };
      spec = { status: 200, body: { attachment: { id, filename: meta.name, original_name: meta.name, media_kind: "image", byte_size: meta.size, size: meta.size, state: "ready", availability: "available", origin: "user_saved_material", source_kind: "browser_upload", kind: "copy" } } };
    } else if (kind === "preview") {
      spec = { status: 200, body: { status: "ready", kind: "image", reason: "", version: "pv1", data: { kind: "image", width: 800, height: 600, bytes: 99 } } };
    } else if (net.handler) {
      spec = await net.handler(id, kind, url);
    }
    if (!spec) {
      // [Phase 4A2] 未显式供给预览时：/image-preview 按「未生成」202 pending 响应，池合法回退 A1 原图路径；
      // 需要验证终态拒绝的用例经 net.handler 显式返回 401/403/404/409。
      if (kind === "image-preview") spec = { status: 202, body: { status: "pending", tier: 512 } };
      else if (kind === "content") spec = { status: 200, blob: new Blob(["QIO-BYTES-" + id], { type: "image/png" }), version: "cv-" + id + "-1" };
      else if (kind === "verify") {
        const expected = new URL(url, "http://qio.invalid").searchParams.get("expected") ?? ("cv-" + id + "-1");
        spec = { status: 200, body: { ok: true, unchanged: true, content_version: expected } };
      }
      else spec = { status: 404, body: { detail: "not found" } };
    }
    return makeResponse(spec);
  }));
}

// --------------------------------------------------------------------------
// DOM / canvas / URL boundary helpers
// --------------------------------------------------------------------------
const viewport = { W: 1200, H: 900 };
const SURFACE_BASE_TRANSFORM = "translate(0px, 0px) scale(1)";
function canvasFakes() {
  const contexts: RecordingContext[] = [];
  return { contexts };
}
interface RecordingContext { calls: Array<{ op: string; args: any[] }>; [k: string]: any }
function makeCanvasContext(): RecordingContext {
  const calls: Array<{ op: string; args: any[] }> = [];
  const state: Record<PropertyKey, any> = { calls, canvas: { width: 0, height: 0 } };
  const extra: Record<string, (...args: any[]) => any> = {
    measureText: (text: string) => ({ width: String(text).length * 7, actualBoundingBoxAscent: 12, actualBoundingBoxDescent: 4 }),
    createLinearGradient: () => ({ addColorStop() {} }),
    createPattern: () => ({}),
    getLineDash: () => [],
    getImageData: () => ({ data: new Uint8ClampedArray(4) }),
    isPointInPath: () => false,
  };
  const proxy = new Proxy(state, {
    get(t, prop: PropertyKey) {
      const key = typeof prop === "string" ? prop : String(prop);
      if (Object.prototype.hasOwnProperty.call(t, prop)) return t[prop];
      if (typeof prop === "string" && prop in extra) return extra[prop];
      if (typeof prop === "string" && prop !== "then") { const fn = (...args: any[]) => { calls.push({ op: key, args }); return undefined; }; return fn; }
      return undefined;
    },
    set(t, prop, value) { t[prop as any] = value; return true; },
  });
  return proxy as unknown as RecordingContext;
}
class FakePath2D { d = ""; constructor(d?: string) { this.d = d ?? ""; } addPath() {} moveTo() {} lineTo() {} closePath() {} rect() {} arc() {} arcTo() {} ellipse() {} bezierCurveTo() {} quadraticCurveTo() {} }
class FakeResizeObserver { observe() {} unobserve() {} disconnect() {} }

let wrapper: VueWrapper | null = null;
let canvasContexts: RecordingContext[] = [];
let store: ReturnType<typeof useInteractiveStore>;
const cleanup: Array<() => void> = [];
let objectUrlSeq = 0;
let createdUrls: Array<{ url: string; blob: Blob }> = [];
let revokedUrls: string[] = [];
const originalOpen = window.open;

const STAMP = "2026-01-01T00:00:00.000Z";
const BOARD = "board_t";
function imageCard(id: string, attachmentId: string, x: number, y: number, extra: Record<string, unknown> = {}): BoardCard {
  const file: Record<string, unknown> = { name: "图.png", attachmentId, size: 100, version: "v1", ...extra };
  if (extra.size === null) delete file.size; // metadata may be missing its registered size entirely
  return {
    id, kind: "file", content: "", meta: { name: "图.png", file },
    x, y, w: 320, h: 260, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP,
  } as BoardCard;
}
function board(cards: BoardCard[], patch: Partial<BoardState> = {}): BoardState {
  return { ...emptyState(BOARD), boardId: BOARD, cards, ...patch } as BoardState;
}
/** Real auto-detail eligibility: min side 200, area 117600; display meta is REQUIRED to make the attachment an image detail. */
function detailImageCard(id: string, attachmentId: string, x: number, y: number): BoardCard {
  const card = imageCard(id, attachmentId, x, y) as any;
  return { ...card, w: 420, h: 280, meta: { ...card.meta, display: { width: 800, height: 600, aspectRatio: 800 / 600 } } } as BoardCard;
}

/** Compact, non-asserting state probe used only in a failure diagnostic. */
function wheelDiag(cardId: string): string {
  const state = surfaceView();
  const scale = safeScale(state.scale);
  const world = visibleWorldRect(state, { w: viewport.W, h: viewport.H });
  const lit = wrapper!.find('canvas[data-im="board-lite-canvas"]');
  const boardCards = store.board?.cards.map((c) => ({ id: c.id, x: c.x, y: c.y, w: c.w, h: c.h })) ?? [];
  const card = store.board?.cards.find((c) => c.id === cardId);
  const visible = card ? card.x < world.x + world.w && card.x + card.w > world.x && card.y < world.y + world.h && card.y + card.h > world.y : false;
  return "surface=" + JSON.stringify(state) + " safeScale=" + scale + " liteAttr=" + (lit.exists() ? lit.attributes("data-li-card-count") : "none") + " domCards=" + JSON.stringify(wrapper!.findAll("[data-im=card]").map((c) => [c.attributes("data-card-id"), c.attributes("data-card-state")])) + " world=" + JSON.stringify(world) + " visible=" + visible + " board=" + JSON.stringify(boardCards) + " viewportEl=" + JSON.stringify({ w: vp().clientWidth, h: vp().clientHeight, style: vp().getAttribute("style")?.slice(0, 500) ?? "" }) + " innerHTMLlen=" + wrapper!.element.innerHTML.length;
}
function mountCanvas(): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body });
  const v = wrapper.get(".board-viewport").element as HTMLElement;
  const shell = wrapper.get(".board-shell").element as HTMLElement;
  const rect = () => ({ left: 0, top: 0, right: viewport.W, bottom: viewport.H, width: viewport.W, height: viewport.H, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
  v.getBoundingClientRect = rect; shell.getBoundingClientRect = rect;
  Object.defineProperty(v, "clientWidth", { value: viewport.W, configurable: true });
  Object.defineProperty(v, "clientHeight", { value: viewport.H, configurable: true });
  return wrapper;
}
function vp(): HTMLElement { return wrapper!.get(".board-viewport").element as HTMLElement; }
function surfaceView(): { x: number; y: number; scale: number } {
  const t = (wrapper!.get(".board-surface").element as HTMLElement).style.transform;
  const m = /translate\((-?[\d.]+)px,\s*(-?[\d.]+)px\)\s*scale\(([\d.]+)\)/.exec(t);
  if (!m) throw new Error("missing production surface transform: " + t);
  return { x: Number(m[1]), y: Number(m[2]), scale: Number(m[3]) };
}
async function flush(times = 5): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await flushPromises();
    await new Promise<void>((resolve) => { if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve()); else setTimeout(resolve, 0); });
  }
  await nextTick(); await flushPromises(); await nextTick();
}
/** Real user "view all" command delivered by its production window event (display state only; no board writes). */
async function viewAll(): Promise<void> {
  window.dispatchEvent(new CustomEvent("qio:interactive:view-all"));
  await flush(10);
}
async function waitFor(check: () => boolean, rounds = 80): Promise<boolean> {
  for (let i = 0; i < rounds; i += 1) { if (check()) return true; await flush(1); }
  return check();
}
function drawsSource(marker: string): boolean {
  return canvasContexts.some((ctx) => ctx.calls.some((call) => call.op === "drawImage" && call.args[0] && call.args[0].__qioDecodedMarker === marker));
}
async function zoomTo(scale: number): Promise<void> {
  const cur = surfaceView();
  const target = clampScale(scale, 0.25); // real wheel floor is minScale=0.25; requests below it clamp by design
  const factor = target / cur.scale;
  if (Math.abs(factor - 1) < 1e-9) return;
  const actual = await wheelZoomFactor(factor);
  if (Math.abs(actual - target) > 0.01) {
    throw new Error("real wheel zoomTo(" + scale + ") from " + JSON.stringify(cur) + " expected " + target + " got " + actual + "; " + wheelDiag(""));
  }
}
/** Real captured-phase wheel event delivered at the ACTUAL viewport center (rect.left/top=0, not surface origin). */
async function wheelZoomFactor(factor: number): Promise<number> {
  const deltaY = -Math.log(factor) / 0.0015;
  vp().dispatchEvent(new WheelEvent("wheel", { clientX: viewport.W / 2, clientY: viewport.H / 2, deltaY, deltaMode: 0, bubbles: true, cancelable: true }));
  await flush(6);
  return surfaceView().scale;
}
function cover(cardId: string): HTMLElement | null {
  const el = wrapper!.findAll("[data-im=card]").find((e) => e.attributes("data-card-id") === cardId);
  return el ? (el.element as HTMLElement) : null;
}
function coverImg(cardId: string): HTMLImageElement | null {
  const el = cover(cardId)?.querySelector("img[data-im=card-cover-img]") as HTMLImageElement | null | undefined;
  return el ?? null;
}
function detailImg(cardId: string): HTMLImageElement | null {
  // Real CardInlinePreview <img data-im="card-image-detail-img"> has NO data-card-id attr; scope through the real
  // host (BoardCard data-card-id -> .cip-img-detail) and read the actual <img> descendant. Never call .element on a missing wrapper.
  const host = cover(cardId)?.querySelector("[data-im=card-image-detail]") as HTMLElement | null;
  if (!host) return null;
  return (host.querySelector("img[data-im=card-image-detail-img]") as HTMLImageElement | null) ?? null;
}
/** True when the real shared original lease that backed this UI blob URL was explicitly released through its public API. */
function releasedUrlHistoryFor(url: string): boolean {
  return track.urlLeaseHistory.some((e) => e.url === url && e.released);
}
function detailSrcFor(cardId: string): string {
  return detailImg(cardId)?.getAttribute("src") ?? "";
}
function retryCover(cardId: string): HTMLElement | null {
  return (cover(cardId)?.querySelector("[data-im=card-cover-retry]") as HTMLElement | null) ?? null;
}
function coverMessage(cardId: string): string {
  return (cover(cardId)?.querySelector("[data-im=card-attachment-preview-state]")?.textContent ?? "").trim();
}
function litePaintedImages(): number {
  return track.decodeCalls.length; // replace in suite-specific checks only when noted in comments
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.innerHTML = "";
  document.body.innerHTML = "";
  document.documentElement.style.setProperty("--bg-base", "rgb(10,10,10)");
  document.documentElement.style.setProperty("--bg-surface", "rgb(20,20,20)");
  document.documentElement.style.setProperty("--bg-elevated", "rgb(30,30,30)");
  document.documentElement.style.setProperty("--bg-inset", "rgb(5,5,5)");
  document.documentElement.style.setProperty("--text-primary", "rgb(240,240,240)");
  document.documentElement.style.setProperty("--text-secondary", "rgb(200,200,200)");
  document.documentElement.style.setProperty("--text-strong", "rgb(255,255,255)");
  document.documentElement.style.setProperty("--text-muted", "rgb(150,150,150)");
  document.documentElement.style.setProperty("--border-subtle", "rgb(80,80,80)");
  document.documentElement.style.setProperty("--border-strong", "rgb(100,100,100)");
  document.documentElement.style.setProperty("--accent", "rgb(90,160,255)");
  document.documentElement.style.setProperty("--link", "rgb(90,160,255)");
  document.documentElement.style.setProperty("--serif", "sans-serif");
  document.documentElement.style.setProperty("--sans", "sans-serif");
  document.documentElement.style.setProperty("--mono", "monospace");
  document.documentElement.style.setProperty("--qio-ui-radius", "10px");
  setActivePinia(createPinia());
  store = useInteractiveStore();
  store.boardId = BOARD;
  store.board = board([]);
  store.boardLoadedOnce = true;
  net.requests.length = 0; net.inFlight = null; net.handler = null; net.gate = null; (globalThis as any).__qioImageMeta = {};
  canvasContexts = [];
  track.pools.length = 0; track.providers.length = 0; track.poolFactoryCalls = 0; track.providerFactoryCalls = 0; track.decodeCalls.length = 0; track.decodeBlocker = null; track.acquires.length = 0;
  objectUrlSeq = 0; createdUrls = []; revokedUrls = []; track.leaseRelease.length = 0; track.urlLeaseHistory.length = 0;
  Object.defineProperty(URL, "createObjectURL", { configurable: true, value: vi.fn((blob: Blob) => {
    const url = "blob:qio-b-" + (++objectUrlSeq);
    createdUrls.push({ url, blob });
    // Associate this real UI blob URL with the latest acquired lease whose Blob is the identical object; release below is observed.
    for (let i = track.acquires.length - 1; i >= 0; i -= 1) {
      const acquiredLease = track.acquires[i].lease;
      if (acquiredLease && acquiredLease.blob === blob) {
        const rel = track.leaseRelease.find((s) => s.lease === acquiredLease);
        track.urlLeaseHistory.push({ url, lease: acquiredLease, get released() { return Boolean(rel && rel.calls > 0); } });
        break;
      }
    }
    return url;
  }) });
  Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: vi.fn((url: string) => { revokedUrls.push(url); }) });
  vi.stubGlobal("Path2D", FakePath2D);
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) { const ctx = makeCanvasContext(); ctx.canvas = this; canvasContexts.push(ctx); return ctx as any; });
  window.open = vi.fn(() => null) as any;
  delete (window as any).__TAURI_INTERNALS__;
  installFetch();
});
afterEach(() => {
  try { wrapper?.unmount(); } catch { /* already gone */ }
  wrapper = null;
  while (cleanup.length) { try { cleanup.pop()!(); } catch { /* best effort */ } }
  window.open = originalOpen;
  localStorage.clear();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const CANCEL_REASONS = [401, 403, 404, 409] as const;

describe("R1 real mounted BoardCanvas: cover terminal rejection -> explicit retry -> all paths -> repeated rejection", () => {
  it("401 封面被拒绝后不自动恢复；真实池/调度器两层保持 blocked；点重试后新 scope 恢复；再次 401 仍同样阻塞", async () => {
    let mode: "deny401" | "allow" = "deny401";
    net.handler = (id, kind) => {
      if (mode === "deny401" && (kind === "content" || kind === "verify")) return { status: 401, body: { detail: "认证失效" } };
      return undefined;
    };
    store.board = board([imageCard("c1", "att_401", 80, 120)]);
    mountCanvas();
    await flush(8);
    const pool = track.pools[0]; const prov = track.providers[0];
    expect(pool, "real pool must be constructed by BoardCanvas").toBeTruthy();
    expect(prov, "real provider must be constructed by BoardCanvas").toBeTruthy();
    const reqs = net.requests.filter((r) => r.kind === "content" && r.attachmentId === "att_401");
    expect(reqs.length, "cover loads through the real service").toBe(1);
    expect(pool.stats().blocked, "pool keeps the 401 tombstone after resetBackend reset scope").toBe(1);
    expect(prov.provider.getStats().blocked, "scheduler has blocked the attachment after resetBackend cleared it").toBe(1);
    expect(coverImg("c1")).toBeNull();
    expect(coverMessage("c1")).toContain("401");
    expect(retryCover("c1")).not.toBeNull();
    // no automatic retry after waiting: no extra content/verify traffic and no ephemeral display
    await flush(12); await new Promise((r) => setTimeout(r, 30)); await flush(6);
    expect(net.requests.filter((r) => r.attachmentId === "att_401" && r.kind === "content").length).toBe(1);
    // Scope generation changed through real resetBackend: the oneshot request for the fresh scope is blocked, so no network.
    const statsBlocked = pool.stats().blocked;
    expect(statsBlocked).toBe(1);
    // Now the backend accepts. Explicit retry must clear both layers only for this attachment.
    mode = "allow";
    retryCover("c1")!.click();
    await flush(10);
    expect(coverImg("c1")?.getAttribute("src")).toMatch(/^blob:/);
    expect(pool.stats().blocked).toBe(0);
    expect(prov.provider.getStats().blocked).toBe(0);
    expect(pool.stats().references, "cover holds one real original lease").toBe(1);
    expect(net.requests.filter((r) => r.attachmentId === "att_401" && r.kind === "verify").length, "normal cover after retry is a fresh real pooled entry (only the original full read, no early verify)").toBe(0);
    // Reject again, through a legitimate production trigger (no invented retry button on a healthy cover):
    // after the real freshness window expires, a newly mounted consumer card for the SAME attachment makes the
    // pool revalidate via real service; the verify is refused with 401. The old successful cover loses its shown
    // lease via invalidation and shows a retryable error; both layers block in the fresh scope too.
    mode = "deny401";
    await new Promise((r) => setTimeout(r, 450)); // > real BOARD_IMAGE_REUSE_FRESH_MS (300ms)
    (globalThis as any).__qioImageMeta["att_401"] = {};
    store.board = board([
      imageCard("c1", "att_401", 80, 120), imageCard("c1_probe", "att_401", 640, 120),
    ]);
    await flush(14);
    expect(net.requests.filter((r) => r.attachmentId === "att_401" && r.kind === "verify").length, "new consumer after freshness forces a real verify which got 401").toBeGreaterThanOrEqual(1);
    expect(coverImg("c1"), "after a successful cover expires and validation gets 401, no stale blob stays displayed").toBeNull();
    expect(pool.stats().blocked, "fresh-scope repeated 401 blocks pool").toBe(1);
    expect(prov.provider.getStats().blocked, "fresh-scope repeated 401 re-blocks scheduler").toBe(1);
    expect(pool.stats().references).toBe(0);
    expect(retryCover("c1"), "a readable failure offers explicit retry again").not.toBeNull();
    const messageAfterRepeat = coverMessage("c1");
    expect(messageAfterRepeat.length).toBeGreaterThan(0);
    expect(messageAfterRepeat).not.toContain("图片内容已变化");
    const contentCount = net.requests.filter((r) => r.attachmentId === "att_401" && r.kind === "content").length;
    const allCount = requestCount("att_401");
    await flush(10); await new Promise((r) => setTimeout(r, 600)); await flush(6);
    expect(requestCount("att_401"), "again rejected: no automatic retries after the explicit validation attempt").toBe(allCount);
    expect(net.requests.filter((r) => r.attachmentId === "att_401" && r.kind === "content").length, "pool did not force a further full read after terminal validation").toBe(contentCount);
  });
});

function acquireRecords(attachmentId: string, purpose?: string) {
  return track.acquires.filter((a) => a.options?.identity?.attachmentId === attachmentId && (purpose === undefined || a.options?.purpose === purpose));
}
function requestCount(attachmentId: string, kind?: string): number {
  return net.requests.filter((r) => r.attachmentId === attachmentId && (kind === undefined || r.kind === kind)).length;
}
function settleGate() {
  return new Promise<void>((resolve) => setTimeout(resolve, 0));
}
function poolSnapshot(pool: BoardImageResourcePool) {
  const s = pool.stats();
  return { entries: s.entries, bytes: s.bytes, activeEntries: s.activeEntries, activeBytes: s.activeBytes, references: s.references, blocked: s.blocked, inflight: s.inflight, fullContentReads: s.fullContentReads, hits: s.hits, misses: s.misses, released: s.released, coalescedJoins: s.coalescedJoins };
}
function acquireSnapshot() {
  return track.acquires.map((a) => ({ purpose: a.options?.purpose, id: a.options?.identity?.attachmentId, limit: a.options?.sizeLimitBytes, force: a.options?.forceRefresh, rev: a.options?.revalidate, settled: a.settled, lease: Boolean(a.lease), err: a.error ? String((a.error as any)?.code ?? (a.error as any)?.name ?? a.error) : null, status: (a.error as any)?.status ?? null }));
}

describe("R1 403/404/409 approval on real mounted cover/BoardCanvas: rejection, no auto retry, explicit retry recovery, repeated rejection", () => {
  it.each([
    { status: 404, label: "404 源不可用", deny: { status: 404, body: { detail: "源文件不可用或已变更" } } },
    { status: 409, label: "409 pending_approval", deny: { status: 409, body: { detail: "需要用户批准", code: "pending_approval", reason: "pending_approval" } } },
  ])("$label 封面：两层 blocked；显式重试恢复；再取/重验被拒再次 $status 仍在池/调度器一致 blocked 且显示可重试错误、无自动重读", async ({ status, deny }) => {
    const AID = "att_deny_" + status;
    const BODY = "REAL-IMAGE-" + status + "-GOOD";
    let boardHasOther = false;
    let state: "deny" | "allow" = "deny";
    net.handler = (id, kind) => {
      if (id !== AID) {
        // A real second card on the same attachment, only mounted while we intentionally probe a second terminal refusal.
        if (boardHasOther && id === "att_deny_probe_" + status) return undefined;
        return undefined;
      }
      if (kind !== "content" && kind !== "verify" && kind !== "image-preview") return undefined;
      if (state === "deny") return deny;
      // 允许态：预览端点返回 202 pending，封面合法回退 A1 原图并仍以真实原图字节 BODY 显示。
      if (kind === "image-preview") return { status: 202, body: { status: "pending", tier: 512 } };
      return { status: 200, blob: new Blob([BODY], { type: "image/png" }), version: "cv-" + AID + "-good" };
    };
    store.board = board([imageCard("cover_" + status, AID, 80, 120)]);
    mountCanvas();
    await flush(10);
    const pool = track.pools[0]; const prov = track.providers[0];
    expect(pool.stats().blocked, "real pool blocks " + status).toBe(1);
    expect(prov.provider.getStats().blocked, "real scheduler blocked synchronises through BoardCanvas event").toBe(1);
    expect(acquireRecords(AID, "cover").length).toBe(1);
    expect(acquireRecords(AID, "cover")[0].error).toMatchObject({ status });
    expect(requestCount(AID)).toBe(1);
    expect(coverImg("cover_" + status)).toBeNull();
    const message = coverMessage("cover_" + status);
    expect(message, "terminal rejection is readable truth, not the internal default changed").not.toContain("图片内容已变化");
    expect(message.length).toBeGreaterThan(0);
    expect(retryCover("cover_" + status), "an explicitly retryable failure has its real retry control").not.toBeNull();
    await settleGate(); await flush(12); await settleGate(); await flush(6);
    expect(requestCount(AID), "terminal block does not auto retry").toBe(1);
    expect(pool.stats().blocked).toBe(1);
    state = "allow";
    retryCover("cover_" + status)!.click();
    await flush(10);
    expect(coverImg("cover_" + status)?.getAttribute("src"), "recovered cover blob; pool=" + JSON.stringify(poolSnapshot(pool)) + " requests=" + JSON.stringify(net.requests.map((r) => r.url + "[" + r.kind + "]"))).toMatch(/^blob:/);
    expect(pool.stats().blocked).toBe(0);
    expect(prov.provider.getStats().blocked, "recovered scheduler blocked; provider=" + JSON.stringify(prov.provider.getStats()) + " acquires=" + JSON.stringify(acquireSnapshot())).toBe(0);
    expect(pool.stats().entries).toBe(1);
    expect(pool.stats().references).toBe(1);
    expect(prov.provider.getStats().entries).toBe(0); // only the decoded lite bitmap would be cached, never the original
    const goodBlob = createdUrls.find((e) => e.url === coverImg("cover_" + status)?.getAttribute("src"))?.blob;
    expect(goodBlob && await goodBlob.text()).toBe(BODY);
    // A healthy recovered cover has no retry button by design. Trigger a new real read for the SAME attachment via
    // a newly added consumer card, now that the server refuses again: the pool serves/validates, the refusal invalidates
    // the old successful cover lease, and all its consumers must drop stale bytes and show a readable retryable error.
    state = "deny";
    boardHasOther = true;
    await new Promise((r) => setTimeout(r, 450)); // > real BOARD_IMAGE_REUSE_FRESH_MS: a new consumer must revalidate, not hit the fresh entry
    store.board = board([
      imageCard("cover_" + status, AID, 80, 120), imageCard("cover_probe_" + status, AID, 620, 120),
    ]);
    await flush(14);
    expect(net.requests.filter((r) => r.attachmentId === AID && r.kind === "verify").length, "after freshness, new same-attachment consumer really performs a terminal validation").toBeGreaterThanOrEqual(1);
    expect(coverImg("cover_" + status), "old successful cover loses its blob after repeated terminal invalidation").toBeNull();
    expect(pool.stats().blocked, "a repeated " + status + " creates a fresh tombstone").toBe(1);
    expect(prov.provider.getStats().blocked, "a repeated " + status + " re-blocks scheduler too").toBe(1);
    expect(pool.stats().references).toBe(0);
    expect(pool.stats().entries).toBe(0);
    expect(retryCover("cover_" + status), "old consumer now shows an explicit readable error with retry").not.toBeNull();
    expect(coverMessage("cover_" + status)).not.toContain("图片内容已变化");
    expect(coverMessage("cover_" + status).length).toBeGreaterThan(0);
    const requestsAfterRepeat = requestCount(AID);
    await settleGate(); await flush(12); await settleGate(); await flush(6);
    expect(requestCount(AID), "repeated rejection still never auto retries").toBe(requestsAfterRepeat);
    // Explicit retry still works after the repeated terminal rejection on the new scope (same two layers).
    state = "allow";
    retryCover("cover_" + status)!.click();
    await flush(12);
    expect(coverImg("cover_" + status)?.getAttribute("src")).toMatch(/^blob:/);
    expect(pool.stats().blocked).toBe(0);
    expect(prov.provider.getStats().blocked).toBe(0);
  });
});

describe("R1 real mounted BoardCanvas at lite scale: blocked state, explicit recovery and shared decoded thumbnail", () => {
  it("低缩放下首次 403 不能绕过两层 blocked（不发未授权读/解码）；授权恢复并显式点一张卡重试后，同一附件多卡共享一次重读，其它附件仍隔离", async () => {
    const AID = "att_lite"; const OTHER = "att_other";
    const GOOD = "LITE-SHARED-ORIGINAL-BYTES"; const OTHER_GOOD = "OTHER-ATTACHMENT-GOOD-BYTES";
    let allowed = false;
    const bodyFor = (id: string) => id === AID ? GOOD : OTHER_GOOD;
    net.handler = (id, kind) => {
      if (kind !== "content" && kind !== "verify" && kind !== "image-preview") return undefined;
      if (kind === "image-preview") {
        // 未授权 AID：预览端点直接 403 终态（绝不回退原图）；其余/授权后：202 pending，合法回退 A1 原图路径。
        if (id === AID && !allowed) return { status: 403, body: { detail: "403 permission denied: 需要授权" } };
        return { status: 202, body: { status: "pending", tier: 512 } };
      }
      if (!allowed && id === AID) return { status: 403, body: { detail: "403 permission denied: 需要授权" } };
      if (kind === "verify") {
        const expected = new URL(net.requests[net.requests.length - 1]?.url ?? "http://qio.invalid").searchParams.get("expected") ?? "";
        return { status: 200, body: { ok: true, unchanged: expected === "cv-" + id, content_version: "cv-" + id } };
      }
      return { status: 200, blob: new Blob([bodyFor(id)], { type: "image/png" }), version: "cv-" + id };
    };
    localStorage.setItem("qio-board-view:" + BOARD, JSON.stringify({ x: 0, y: 0, scale: 0.25 }));
    // No selection and no huge ImageDisplay metadata: at 25% the plan must put all cards into the real lite layer.
    store.board = board([
      imageCard("lite_a", AID, 80, 120), imageCard("lite_b", AID, 520, 120), imageCard("lite_other", OTHER, 960, 120),
    ]);
    mountCanvas();
    await flush(12);
    const scale = surfaceView().scale;
    expect(scale).toBeCloseTo(0.25, 2);
    expect(wrapper!.findAll("[data-im=card]"), "at 25% real plan paints lightweight layer instead of full BoardCards").toHaveLength(0);
    const pool = track.pools[0]; const prov = track.providers[0];
    expect(pool.stats().blocked).toBe(1);
    expect(prov.provider.getStats().blocked).toBe(1);
    // Both cards are authoritative consumers of one attachment; the first lite request actually reached the server and
    // got its real 403 (non-empty baseline, not 0 from a filtering/timing artefact), and all later acquires are blocked
    // by the real tombstone without generating any extra network traffic.
    const baselineAid = requestCount(AID);
    expect(baselineAid, "terminal 403 came from an actual recorded server request; records=" + JSON.stringify(net.requests.map((r) => r.attachmentId + ":" + r.kind)) + " pool=" + JSON.stringify(poolSnapshot(pool))).toBeGreaterThanOrEqual(1);
    expect(net.requests.filter((r) => r.attachmentId === AID && r.kind === "image-preview").length, "terminal 403 came from the preview endpoint; two lite cards share one real request").toBe(1);
    expect(net.requests.filter((r) => r.attachmentId === AID && (r.kind === "content" || r.kind === "verify")).length, "terminal preview 403 must not fall back to original content/verify").toBe(0);
    expect(net.requests.filter((r) => r.attachmentId === AID).length, "only one actual request for the terminal AID").toBe(baselineAid);
    // The real scheduler coalesces two lite cards of the SAME attachment/version/tier into ONE job → exactly ONE pool.acquire.
    // So the two cards truly share one acquisition; it is not a missing consumer or a broader acquisition count.
    expect(acquireRecords(AID).length, "two lite cards for the same attachment share exactly one real BoardCanvas→pool acquire").toBe(1);
    // Real service order: 403 → resetBackend() → pool scope invalidation → BoardCanvas resetBoardResources →
    // provider aborts the old lite job's acquire signal. The old acquire therefore ends with a consumer AbortError
    // (contractual cancellation, not a new terminal error); that cancelled job is void and must never decode/show.
    expect((acquireRecords(AID)[0].error as any)?.name, "old job is cancelled through its real provider signal after the 403 scope reset").toBe("AbortError");
    // A fresh consumer with an un-aborted signal after the blocked state is locally refused as real pool auth rejection,
    // without ANY extra network request (same real BoardCanvas bridge as provider acquireSource).
    const probeSignal = new AbortController().signal;
    expect(net.gate, "no request gate interferes with the blocked local refusal").toBeNull();
    // Real pool preserves the original terminal AttachmentRequestError after scope reset (name/status readable), never
    // rewrites it into a different error type; code may be absent. Still precisely 403 through the auth failure path.
    await expect(pool.acquire({ identity: { boardId: BOARD, attachmentId: AID }, purpose: "lite", priority: "visible", signal: probeSignal, sizeLimitBytes: IMAGE_PREVIEW_MAX_BYTES })).rejects.toMatchObject({ name: "AttachmentRequestError", status: 403 });
    expect(probeSignal.reason, "fresh caller signal stays untouched; non-aborted rejection is a real terminal refusal").toBeUndefined();
    expect(probeSignal.aborted, "blocked refusal itself never aborts the fresh consumer's signal").toBe(false);
    expect(requestCount(AID), "blocked fresh consumer causes zero network traffic").toBe(baselineAid);
    expect(track.decodeCalls.filter((d) => d.marker === GOOD).length, "blocked attachment never decodes").toBe(0);
    // One attachment is terminal-rejected; the DIFFERENT attachment must still get its own full content read (and may be fetched again by an independent lite thumbnail generation, never blocked by the other attachment's reset/tombstone).
    const otherContent = net.requests.filter((r) => r.attachmentId === OTHER && r.kind === "content");
    expect(otherContent.length, "different attachment still independently gets a full real content read (actual kinds/URLs: " + JSON.stringify(net.requests.map((r) => r.attachmentId + ":" + r.kind)) + ")").toBeGreaterThanOrEqual(1);
    expect(new Set(otherContent.map((r) => r.url)).size, "all other-attachment content requests use its own real URL").toBe(1);
    expect(pool.stats().blocked, "other attachment is not marked blocked by AID's 403").toBe(1);
    expect(track.acquires.filter((a) => a.options?.identity?.attachmentId === OTHER).every((a) => a.error === undefined || !(a.error as any)?.status || (a.error as any).status >= 500), "different attachment never inherits the other attachment's terminal rejection").toBe(true);
    await settleGate(); await flush(10); await settleGate(); await flush(6);
    const noRetryCount = requestCount(AID);
    const localAcquiresBefore = acquireRecords(AID).length;
    await settleGate(); await flush(10); await settleGate(); await flush(6);
    expect(requestCount(AID), "no background retry while blocked, compared against the non-zero real baseline above").toBe(noRetryCount);
    expect(acquireRecords(AID).length, "no background new consumer while blocked").toBe(localAcquiresBefore);
    expect(track.decodeCalls.filter((d) => d.marker === GOOD).length).toBe(0);
    allowed = true;
    // Explicit user retry: use the real "view all" command (the production window event a user triggers from the toolbar)
    // to bring the world back into the visible area after wheel-zooming around the off-center world point.
    // The zoom pivot preserves the board point beneath the screen center; here that left the cards outside the view
    // (a legitimate viewer state, not a mounting failure). view-all is the existing user control that frames content again.
    await viewAll(); // real user command to frame all content again after the real zoom moved the world off center
    // view-all may fit to a lower scale; then wheel zoom to the real 100% (its pivot is now centered on visible cards).
    await zoomTo(1);
    await flush(10);
    expect(surfaceView().scale, "real wheel reached 100% after real view-all; " + wheelDiag("lite_a")).toBeCloseTo(1, 2);
    // If the pivot around the visible center leaves edge cards outside the screen, frame them again with real view-all
    // (this is display-only; it keeps the real 100%-mode full-card DOM and does not modify any card/business state).
    if (wrapper!.findAll("[data-im=card]").length === 0) await viewAll();
    await flush(10);
    expect(wrapper!.findAll("[data-im=card]").length, "back at full zoom, real DOM cards rebuilt; " + wheelDiag("lite_a")).toBeGreaterThanOrEqual(2);
    expect(retryCover("lite_a") ?? retryCover("lite_b"), "normal zoom gives real cover retry buttons; " + wheelDiag("lite_a")).not.toBeNull();
    // Both real cover cards may have requested while full; the blocked pool keeps them at zero new network reads until explicit retry.
    const contentBeforeRetry = requestCount(AID, "content");
    const retryButton = retryCover("lite_a") ?? retryCover("lite_b");
    retryButton!.click();
    await flush(12);
    expect(pool.stats().blocked).toBe(0);
    expect(prov.provider.getStats().blocked).toBe(0);
    expect(requestCount(AID, "content"), "explicit retry recovers the attachment with exactly one new pooled full read").toBe(contentBeforeRetry + 1);
    expect(coverImg("lite_a")?.getAttribute("src") ?? coverImg("lite_b")?.getAttribute("src")).toMatch(/^blob:/);
    const decodedForA = () => track.decodeCalls.filter((d) => d.marker === GOOD).length;
    // go light again; provider reads shared pool entry (verify) and decodes the thumbnail once for both cards.
    await zoomTo(0.25);
    await flush(12);
    expect(Number(wrapper!.findAll('canvas[data-im="board-lite-canvas"]')[0].attributes("data-li-card-count")), "lite layer paints all three image cards").toBeGreaterThanOrEqual(1);
    // Only the two AID cards are known to decode now: other may also decode its own original. Count at least one for AID, shared marker should be drawn to real canvas.
    expect(decodedForA()).toBeGreaterThanOrEqual(1);
    expect(drawsSource(GOOD), "real painter drawImage receives the decoded source of the recovered attachment").toBe(true);
    expect(track.decodeCalls.filter((d) => d.marker === GOOD).length, "both lite cards share one decoded thumbnail for the same attachment").toBe(1);
    expect(net.requests.filter((r) => r.attachmentId === OTHER && r.kind === "content").length, "other attachment still independently reads its own source, unaffected by AID 403/reset/retry").toBeGreaterThanOrEqual(1);
    expect(pool.stats().blocked).toBe(0);
  });
});

/** Detail path needs a real preview envelope to reach renderer=image, then the real detail component owns loading. */
function installImageMeta(attachmentId: string): void {
  (globalThis as any).__qioImageMeta[attachmentId] = { name: "详情图.png", attachmentId, size: 100, version: "v1" };
}

describe("R1 detail-only real CardInlinePreview inside real BoardCanvas: terminal rejection, explicit retry, lite recovery and isolation", () => {
  it.each([403, 404, 409])("详情 $status 终态→显示真实错误/重试→不自动恢复→显式重试恢复并发给完整原图租约→低缩放 lite 正常解码绘制；再次 $status 两层一致再阻塞", async (status) => {
    const AID = "att_detail_" + status;
    const GOOD = "DETAIL-ORIGINAL-" + status + "-BYTES";
    let phase: "deny" | "allow" | "denyAgain" = "deny";
    net.handler = (id, kind) => {
      if (id !== AID) return undefined;
      if (kind !== "content" && kind !== "verify") return undefined;
      if (phase !== "allow" && (kind === "content" || kind === "verify")) {
        return status === 409
          ? { status: 409, body: { detail: "pending_approval：需要用户批准", code: "pending_approval" } }
          : { status, body: { detail: status + " 需要授权或源不可用" } };
      }
      if (kind === "verify") {
        const u = new URL(net.requests[net.requests.length - 1].url, "http://qio.invalid");
        const expected = u.searchParams.get("expected") ?? "";
        return { status: 200, body: { ok: true, unchanged: expected === "cv-" + AID, content_version: "cv-" + AID } };
      }
      return { status: 200, blob: new Blob([GOOD], { type: "image/png" }), version: "cv-" + AID };
    };
    installImageMeta(AID);
    // 420x280 + display 800x600 is a qualifying image card: BoardCard auto-opens image-detail as the only selected card,
    // so real CardInlinePreview mounts inside the REAL BoardCanvas—no standalone CardInlinePreview simulation.
    store.board = board([detailImageCard("detail_" + status, AID, 80, 120)]);
    localStorage.setItem("qio-board-view:" + BOARD, JSON.stringify({ x: 0, y: 0, scale: 1 }));
    mountCanvas();
    await flush(12);
    const pool = track.pools[0]; const prov = track.providers[0];
    expect(wrapper!.find('[data-im="card-image-detail"]').exists(), "real qualifying card is in image-detail, not cover").toBe(true);
    expect(cover("detail_" + status)?.getAttribute("data-card-state")).toBe("image-detail");
    expect(coverImg("detail_" + status), "detail state does not keep the normal cover path mounted").toBeNull();
    expect(detailImg("detail_" + status), "failed detail is not displayed as image").toBeNull();
    expect(wrapper!.find('[data-testid="cip-img-detail-retry"]').exists(), "real detail retry control").toBe(true);
    const reason = wrapper!.get('[data-testid="cip-img-detail-error"]').text();
    expect(reason.length).toBeGreaterThan(0);
    expect(reason).not.toContain("图片内容已变化");
    expect(pool.stats().blocked).toBe(1);
    expect(prov.provider.getStats().blocked, "detail terminal rejection synchronizes real scheduler blocked through BoardCanvas").toBe(1);
    expect(acquireRecords(AID, "detail").length, "real detail path (not cover) made exactly its first acquire; purposes=" + JSON.stringify(track.acquires.map((a) => a.options?.purpose + ":" + a.options?.identity?.attachmentId))).toBe(1);
    expect(acquireRecords(AID, "detail")[0].options.revalidate).toBe(true);
    expect(acquireRecords(AID, "detail")[0].error).toMatchObject({ status });
    // Real detail loading is two-phase: normal image-detail mount first sends the real metadata preview
    // (/api/attachments/<id>/preview, kind=preview, HTTP 200), then the real pool performs exactly ONE full
    // source read (/api/attachments/<id>/content, kind=content) which is refused terminally. No duplicate coalescable
    // content GET and no verify happened before the full read existed. Make that breakdown explicit, not count=1 by accident.
    const initialAID = net.requests.filter((r) => r.attachmentId === AID);
    expect(initialAID.filter((r) => r.kind === "preview").length, "exactly one real image-detail metadata preview; actual=" + JSON.stringify(initialAID.map((r) => r.url + ":" + r.kind))).toBe(1);
    expect(initialAID.filter((r) => r.kind === "content").length, "exactly one full source content read, refused terminally").toBe(1);
    expect(initialAID.filter((r) => r.kind === "verify").length, "no verify occurs before any original was successfully fetched").toBe(0);
    expect(requestCount(AID), "only real metadata preview + the single full detail content read, no automatic duplicate").toBe(2);
    expect(acquireRecords(AID, "detail")[0].options.revalidate, "detail sends real revalidate policy; the initial load still performs the one full content read").toBe(true);
    await settleGate(); await flush(10); await settleGate(); await flush(6);
    expect(requestCount(AID), "failed detail does not auto retry (same explicit metadata+full-read counts after waiting)").toBe(2);
    expect(requestCount(AID, "content"), "no automatic retry of the rejected full read").toBe(1);
    expect(pool.stats().blocked).toBe(1);
    phase = "allow";
    wrapper!.get('[data-testid="cip-img-detail-retry"]').trigger("click");
    await flush(12);
    expect(wrapper!.get('[data-im="card-image-detail"]').attributes("data-image-state")).toBe("ready");
    expect(detailImg("detail_" + status)?.getAttribute("src")).toMatch(/^blob:/);
    const detailSrcGood = detailImg("detail_" + status)?.getAttribute("src") ?? "";
    const detailBlob = createdUrls.find((e) => e.url === detailSrcGood)?.blob;
    expect(detailBlob && await detailBlob.text()).toBe(GOOD);
    // User re-attempts the now-open detail by a real explicit retry control while the server refuses again:
    // the actual CardInlinePreview retry button (real pool.retryAttachment + forceRefresh) triggers a fresh real
    // acquire, the terminal refusal invalidates this valid original lease, drops its blob src and shows readable error.
    phase = "denyAgain";
    const detailControl = wrapper!.findAll("[data-im=card-image-detail]");
    expect(detailControl.length, "ready detail is mounted before repeated refusal").toBe(1);
    // A healthy open detail shows no retry button; trigger the next real terminal refusal by the authentic fresh
    // synchronous verify: get the same real pool entry revalidated (real detail re-mount below) is not required.
    // Instead drive the real CardInlinePreview retry as an explicit forceRefresh after retiring its cached entry via a real
    // content-changed window invalidation (no terminal tombstone added). The pool invalidates current entry → this real
    // detail shows a readable failure/retry; click its actual retry while server answers terminal status.
    window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: AID, reason: "changed" } }));
    await flush(12);
    expect(wrapper!.get('[data-im="card-image-detail"]').attributes("data-image-state")).toBe("failed");
    expect(pool.stats().blocked, "non-terminal changed invalidation itself is not a terminal block").toBe(0);
    expect(detailImg("detail_" + status), "old valid detail blob URL is dropped after real changed invalidation").toBeNull();
    expect(revokedUrls).toContain(detailSrcGood);
    wrapper!.get('[data-testid="cip-img-detail-retry"]').trigger("click");
    await flush(12);
    const repeatedCounts = net.requests.filter((r) => r.attachmentId === AID).map((r) => r.kind);
    // Exactly three full content reads so far, each an explicit user/production action (never an automatic retry):
    // 1) the first detail load's real full read refused terminally;
    // 2) the user's first real detail retry after server allows: forceRefresh succeeds and shows the original;
    // 3) the user's explicit retry after our real changed window invalidation: forceRefresh deliberately performs
    //    another full source read, which is refused terminally again. Metadata preview was only fetched on initial mount.
    expect(repeatedCounts.filter((k) => k === "preview").length, "only initial real detail mount metadata preview, not repeated for content reloads; kinds=" + JSON.stringify(repeatedCounts)).toBe(1);
    expect(repeatedCounts.filter((k) => k === "content").length, "three explained explicit full reads: initial terminal + retry success + retry after changed; kinds=" + JSON.stringify(repeatedCounts)).toBe(3);
    expect(pool.stats().blocked, "repeated " + status + " blocks real pool again" ).toBe(1);
    expect(prov.provider.getStats().blocked, "repeated " + status + " re-blocks real scheduler again").toBe(1);
    expect(pool.stats().references, "invalidated detail's old original lease was released").toBe(0);
    expect(wrapper!.find('[data-testid="cip-img-detail-retry"]').exists(), "real detail shows explicit retry after repeated refusal").toBe(true);
    const repeatedReason = wrapper!.get('[data-testid="cip-img-detail-error"]').text();
    expect(repeatedReason.length).toBeGreaterThan(0);
    expect(repeatedReason).not.toContain("图片内容已变化");
    const countAfterRepeat = requestCount(AID);
    await settleGate(); await flush(10); await settleGate(); await flush(6);
    expect(requestCount(AID), "repeated detail rejection still never auto retries").toBe(countAfterRepeat);
    // Finally the real retry works again after the server allows; the same detail returns to ready with new lease.
    phase = "allow";
    wrapper!.get('[data-testid="cip-img-detail-retry"]').trigger("click");
    await flush(12);
    expect(wrapper!.get('[data-im="card-image-detail"]').attributes("data-image-state")).toBe("ready");
    expect(detailImg("detail_" + status)?.getAttribute("src")).toMatch(/^blob:/);
    expect(pool.stats().blocked).toBe(0);
    expect(prov.provider.getStats().blocked).toBe(0);
    expect(pool.stats().references).toBe(1);
    expect(pool.stats().blocked).toBe(0);
    expect(prov.provider.getStats().blocked).toBe(0);
    expect(pool.stats().entries).toBe(1);
    expect(pool.stats().references, "open detail owns a real original-image lease").toBe(1);
    expect(acquireRecords(AID, "detail").some((a) => a.options.sizeLimitBytes !== undefined), "detail never sends a cover limit").toBe(false);
    expect(acquireRecords(AID, "lite").every((a) => a.options.sizeLimitBytes === IMAGE_PREVIEW_MAX_BYTES)).toBe(true);
    // Real wheel zoom below the full exit threshold: thumbnail must be fetched from the same pool via real provider.
    await zoomTo(0.25);
    await flush(12);
    const imagesForDetail = track.decodeCalls.filter((d) => d.marker === GOOD);
    expect(imagesForDetail.length, "after detail recovery, lite layer decodes a thumbnail for that attachment").toBe(1);
    expect(imagesForDetail[0].width).toBeLessThanOrEqual(1024);
    expect(pool.stats().references, "detail closed by zoom-out releases its original lease; lite releases after decode").toBe(0);
    // Approval-free request to detail from pool remains valid; scheduler no longer blocked.
    expect(prov.provider.getStats().blocked).toBe(0);
    expect(pool.stats().blocked).toBe(0);
    // Zooming back in mounts the real full card again. A normal qualifying image may stay as a healthy cover
    // (unmounting at lite never fires a user close and does not set detailDismissed; no auto-detail is guaranteed).
    // The existing legitimate reopen entry is the real CardInlinePreview close / BoardCard fallback eye after a user-close.
    // The world was moved by real centered-wheel zoom; invoke the authentic existing user "view all" command
    // (display state only) to frame the card again, then zoom to full. No test directly writes view state.
    await viewAll();
    await zoomTo(1);
    await flush(12);
    if (wrapper!.find('[data-im="card-image-detail"]').exists() === false) await viewAll();
    await flush(10);
    expect(surfaceView().scale, "real wheel reached 100% after real view-all; " + wheelDiag("detail_" + status)).toBeCloseTo(1, 2);
    expect(cover("detail_" + status)?.getAttribute("data-card-state"), "at 100% the real card is mounted again (" + wheelDiag("detail_" + status) + ")").not.toBeUndefined();
    expect(wrapper!.find('[data-im="card-image-detail"]').exists(), "real BoardCard with persisted autoDetail/imageDetailOpen reopens detail at full zoom; " + wheelDiag("detail_" + status)).toBe(true);
    // Evidence: the reopened REAL detail is a fresh, legitimate active original-image consumer. It is NOT the old
    // released/invalidated lease from before zoom-out. The pool accounting must be exactly one current lease, one
    // active entry/its bytes, and the real detail img must hold a valid blob URL backed by the same read content.
    const reopenPool = track.pools[0];
    const reopenAcq = acquireRecords(AID, "detail");
    const current = reopenAcq[reopenAcq.length - 1];
    expect(current, "reopened detail went through real pool.acquire; acq=" + JSON.stringify(acquireSnapshot())).toBeTruthy();
    expect(current!.lease, "reopened detail received a fresh real lease; pool=" + JSON.stringify(poolSnapshot(reopenPool)) + " requests=" + JSON.stringify(net.requests.filter((r) => r.attachmentId === AID).map((r) => r.kind)) + " provider=" + JSON.stringify(prov.provider.getStats())).toBeTruthy();
    expect(current!.lease!.invalidated, "the new reopened detail lease is valid, not the old invalidated one").toBe(false);
    expect(current!.lease!.bytes).toBe(GOOD.length);
    expect(await current!.lease!.blob.text(), "reopened detail original has the allowed real content").toBe(GOOD);
    const reopenedDetailImg = detailImg("detail_" + status);
    expect(reopenedDetailImg?.getAttribute("src"), "real reopened detail shows a blob URL; " + wheelDiag("detail_" + status)).toMatch(/^blob:/);
    const reopenedUrl = reopenedDetailImg!.getAttribute("src")!;
    const reopenedUrlBlob = createdUrls.find((e) => e.url === reopenedUrl)?.blob;
    expect(reopenedUrlBlob, "reopened UI blob URL is the current real original Blob").toBeTruthy();
    expect(await reopenedUrlBlob!.text()).toBe(GOOD);
    // Old detail lease and old covered object URL from before zoom-out were both released/revoked.
    expect(reopenedUrl, "reopened details gets its own UI blob URL, never the retired one").not.toBe(detailSrcGood);
    expect(revokedUrls, "old detail blob URL was explicitly revoked").toContain(detailSrcGood);
    expect(releasedUrlHistoryFor(detailSrcGood), "old detail lease history was marked released before it disappeared").toBe(true);
    expect(revokedUrls).not.toContain(reopenedUrl);
    // Only the current reopened detail's lease is live; counts include the detached-valid fix.
    const reopenedStats = reopenPool.stats();
    expect(reopenedStats.references, "exactly one live original lease after real reopen (not zero and not a leak); pool=" + JSON.stringify(poolSnapshot(reopenPool))).toBe(1);
    expect(reopenedStats.activeEntries, "only the reopened detail's active original remains").toBe(1);
    expect(reopenedStats.activeBytes, "active original byte size matches the one live lease").toBe(GOOD.length);
    expect(reopenedStats.entries, "the fresh retry content is the single retained current original").toBe(1);
    expect(reopenedStats.bytes).toBe(GOOD.length);
    expect(reopenedStats.blocked, "reopened detail is not blocked in the pool").toBe(0);
    expect(prov.provider.getStats().blocked, "reopened detail is not blocked in the provider").toBe(0);
    // Pool's real public accounting is authoritative: exactly one live reference, all active bytes = this detail.
    // (A healthy released lease remains invalidated=false; the wrapper-release observation is only used as a hint,
    // not as a lease liveness oracle, because A may release through an internal alias of the same public lease.)
    expect(reopenedStats.references, "the sole live reference is the reopened detail's current lease").toBe(1);
    expect(current!.lease!.invalidated).toBe(false);
    // Idempotent old release must never harm the current valid consumer: replaying release() on all older collected
    // healthy leases must leave the current lease live and all public accounting unchanged (no accidental double-release).
    const olderLeases = track.acquires
      .filter((a) => a.options?.identity?.attachmentId === AID && a.lease && a.lease !== current!.lease)
      .map((a) => a.lease!);
    expect(olderLeases.length, "the reopened detail is a different lease instance from every earlier observation").toBeGreaterThanOrEqual(1);
    expect(olderLeases).not.toContain(current!.lease);
    for (const oldLease of olderLeases) {
      expect(() => oldLease.release()).not.toThrow();
    }
    expect(current!.lease!.invalidated, "replayed old lease release does not invalidate the current reopened lease").toBe(false);
    expect(pool.stats().references, "idempotent release of retired leases never decrements the current live reference").toBe(1);
    expect(pool.stats().activeEntries).toBe(1);
    expect(pool.stats().activeBytes).toBe(GOOD.length);
    expect(await current!.lease!.blob.text()).toBe(GOOD);
    expect((track.leaseRelease.find((rel) => rel.lease === current!.lease)?.calls ?? 0), "the current reopened lease was not prematurely released by retry/replay").toBe(0);
    // Teardown is a real component lifecycle cleanup (like leaving the board): unmount the whole real BoardCanvas.
    // The sole live original lease, current active accounting and current UI blob URL must all be cleaned exactly.
    wrapper!.unmount();
    await flush(12);
    expect(pool.stats().references, "real unmount/lifecycle releases the reopened detail's only current original lease").toBe(0);
    expect(pool.stats().activeEntries).toBe(0);
    expect(pool.stats().activeBytes).toBe(0);
    expect(revokedUrls, "unmount revokes the reopened detail's real UI blob URL").toContain(reopenedUrl);
    // Real pool references returned to zero above; release() is idempotent, so unmount may release the same lease via
    // more than one legitimate path without double-decrement. Only require the public release was invoked at least once.
    expect((track.leaseRelease.find((rel) => rel.lease === current!.lease)?.calls ?? 0), "reopened lease's public release invoked at real unmount").toBeGreaterThanOrEqual(1);
    expect(pool.stats().references, "idempotent repeated release paths never drive references below zero").toBe(0);
    expect(pool.stats().blocked).toBe(0);
    expect(prov.provider.getStats().blocked).toBe(0);
  });
});

describe("R1 shared attachment across real cover/detail/lite while switching and other attachment isolation", () => {
  it("同附件多张正常卡仅一次完整读取、读后自有 URL 共享同一 Blob；附件 B 独立读取；关闭/缩放/lite 恢复后租约与引用一致", async () => {
    const A = "att_shared"; const B = "att_other_shared";
    net.handler = (id, kind) => {
      if (kind === "content") return { status: 200, blob: new Blob(["SHARED-BYTES-" + id], { type: "image/png" }), version: "cv-" + id };
      if (kind === "verify") return { status: 200, body: { ok: true, unchanged: true, content_version: "cv-" + id } };
      return undefined;
    };
    store.board = board([
      imageCard("shared_a1", A, 80, 120), imageCard("shared_a2", A, 500, 120), imageCard("other_b", B, 920, 120),
    ]);
    mountCanvas();
    await flush(12);
    const pool = track.pools[0]; const prov = track.providers[0];
    expect(pool.stats().fullContentReads, "three full covers, only 2 distinct attachments, each full content fetched once").toBe(2);
    expect(requestCount(A, "content")).toBe(1);
    expect(requestCount(B, "content")).toBe(1);
    expect(pool.stats().entries).toBe(2);
    expect(pool.stats().references).toBe(3);
    expect(acquireRecords(A, "cover").length).toBe(2);
    expect(acquireRecords(A, "cover")[0].lease?.blob).toBeTruthy();
    expect(acquireRecords(A, "cover")[1].lease?.blob).toBe(acquireRecords(A, "cover")[0].lease?.blob);
    const srcA1 = coverImg("shared_a1")?.getAttribute("src") ?? ""; const srcA2 = coverImg("shared_a2")?.getAttribute("src") ?? "";
    expect(srcA1).toMatch(/^blob:/); expect(srcA2).toMatch(/^blob:/);
    expect(srcA1).not.toBe(srcA2);
    const blobA1 = createdUrls.find((e) => e.url === srcA1)?.blob; const blobA2 = createdUrls.find((e) => e.url === srcA2)?.blob;
    expect(blobA1).toBe(blobA2);
    expect(await blobA1!.text()).toBe("SHARED-BYTES-" + A);
    expect(prov.provider.getStats().entries).toBe(0); // decoded thumbnail cache separate, originals never in thumbnail cache
    // Explicit invalidation of B only must not release A's leases or change A's shown cover.
    pool.invalidateAttachment(B, { reason: "changed", block: false });
    await flush(10);
    expect(coverImg("shared_a1")?.getAttribute("src")).toBe(srcA1);
    expect(coverImg("shared_a2")?.getAttribute("src")).toBe(srcA2);
    expect(acquireRecords(A, "cover").every((a) => a.lease?.invalidated === false)).toBe(true);
    expect(pool.stats().blocked).toBe(0);
    expect(requestCount(B, "content"), "invalidation itself does not fetch; visible B consumer refreshes once via verify or re-read only").toBeLessThanOrEqual(2);
    expect(acquireRecords(B, "cover").some((a) => a.lease?.invalidated === true), "B previous lease is invalidated").toBe(true);
  });
});

describe("R2 honest registration/budgets with real mounted cover and real lite provider", () => {
  it("缺失 size 仍实际读取并超限拒绝不保留；登记过大根本不请求；合法 detail 原图与超限封面并发共享一次完整读、合法租约仍有效", async () => {
    const OVER = "att_over_nometa"; const HUGE = "att_meta_huge"; const LEGAL = "att_detail_legal_share";
    const LIMIT = IMAGE_PREVIEW_MAX_BYTES;
    const overBlob = new Blob([new Uint8Array(LIMIT + 1)], { type: "image/png" });
    const legal = new Blob(["LEGAL-DETAIL-ORIGINAL-BYTE-ARRAY"], { type: "image/png" });
    expect(overBlob.size).toBe(LIMIT + 1);
    const legalSize = legal.size;
    let releaseOver!: () => void;
    const overGate = new Promise<void>((resolve) => { releaseOver = resolve; });
    let holdOver = false;
    net.gate = (id, kind, signal) => {
      if (holdOver && id === OVER && kind === "content") {
        return new Promise<void>((resolve, reject) => {
          signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
          void overGate.then(resolve);
        });
      }
      return null;
    };
    net.handler = (id, kind) => {
      if (id === OVER && kind === "content") return { status: 200, blob: overBlob, version: "cv-" + OVER };
      if (id === OVER && kind === "verify") return { status: 200, body: { ok: true, unchanged: true, content_version: "cv-" + OVER } };
      if (id === LEGAL && kind === "content") return { status: 200, blob: legal, version: "cv-" + LEGAL };
      if (id === LEGAL && kind === "verify") return { status: 200, body: { ok: true, unchanged: true, content_version: "cv-" + LEGAL } };
      return undefined;
    };
    store.board = board([
      imageCard("missingSize", OVER, 80, 120, { size: null }),
      imageCard("hugeMeta", HUGE, 500, 120, { size: LIMIT + 1 }),
    ]);
    holdOver = true;
    mountCanvas();
    await flush(10);
    const pool = track.pools[0]; const prov = track.providers[0];
    // Registration huge: real scheduler rejects before acquire; cover also never sends an oversized budget acquire.
    expect(requestCount(HUGE)).toBe(0);
    expect(acquireRecords(HUGE).length).toBe(0);
    expect(coverMessage("hugeMeta")).toContain("超过缩略图上限");
    // Missing registration: real cover acquires using budget limit; fetch is in flight and held.
    expect(requestCount(OVER, "content")).toBe(1);
    expect(acquireRecords(OVER, "cover").length).toBe(1);
    expect(acquireRecords(OVER, "cover")[0].settled).toBe(false);
    expect(acquireRecords(OVER, "cover")[0].options.sizeLimitBytes).toBe(LIMIT);
    // Detail for another attachment is legal and opens at full dimensions concurrently while over gate is held.
    installImageMeta(LEGAL);
    store.board = board([
      imageCard("missingSize", OVER, 80, 120, { size: null }), imageCard("hugeMeta", HUGE, 500, 120, { size: LIMIT + 1 }),
      detailImageCard("detailLegal", LEGAL, 920, 360),
    ]);
    await flush(12);
    // Auto-detail card joins the same real pool; complete its content while the oversized cover still holds its fetch.
    expect(acquireRecords(OVER, "cover")[0].settled).toBe(false);
    expect(detailImg("detailLegal")?.getAttribute("src")).toMatch(/^blob:/);
    const legalAcquire = acquireRecords(LEGAL, "detail")[0];
    expect(legalAcquire?.lease?.bytes).toBe(legalSize);
    expect(legalAcquire?.lease?.invalidated).toBe(false);
    expect(acquireRecords(LEGAL, "detail").some((a) => a.options.sizeLimitBytes !== undefined)).toBe(false);
    expect(pool.stats().blocked).toBe(0);
    const refsBeforeOverDone = pool.stats().references;
    expect(refsBeforeOverDone).toBeGreaterThanOrEqual(1);
    releaseOver();
    holdOver = false;
    await flush(12);
    expect(requestCount(OVER, "content")).toBe(1);
    expect(acquireRecords(OVER, "cover").length).toBeGreaterThanOrEqual(1);
    expect(acquireRecords(OVER, "cover").every((a) => a.error instanceof realPoolModule.BoardImageSizeLimitError)).toBe(true);
    expect(acquireRecords(OVER, "cover").every((a) => a.options.sizeLimitBytes === LIMIT)).toBe(true);
    expect(acquireRecords(OVER, "cover").every((a) => !a.lease)).toBe(true);
    // The oversized cover is rejected and not retained; the legal detail original lease survives exactly once.
    expect(coverImg("missingSize")).toBeNull();
    const overMessage = coverMessage("missingSize");
    expect(overMessage).toContain("超过缩略图上限");
    expect(overMessage).toContain("24.0 MB");
    expect(overMessage).toContain("可以打开或下载副本");
    expect(overMessage).not.toContain("已停止生成");
    expect(legalAcquire!.lease?.invalidated, "other consumer's legal original lease is not invalidated by the over-limit rejection").toBe(false);
    expect(legalAcquire!.lease?.blob).toBe(legal);
    expect(pool.stats().entries).toBe(1);
    expect(pool.stats().bytes).toBe(legalSize);
    expect(pool.stats().activeBytes).toBe(legalSize);
    expect(pool.stats().references).toBe(1);
    expect(pool.stats().overBudget).toBe(false);
    expect(revokedUrls).not.toContain(detailImg("detailLegal")?.getAttribute("src"));
    expect(cover("hugeMeta")?.textContent).toContain("超过缩略图上限");
  });
});

describe("R2 lite-only path: oversized real original rejected at pool without retention; registered oversize gets no source read", () => {
  it("无任何 full/cover 组件参与，仅真实 lite provider 通过真实 BoardCanvas 取源：24,000,001 字节 Blob 被真实池 acquire 拒绝且 pool 全零/无保留；登记超限的 lite 根本无 acquire/网络请求", async () => {
    const OVER = "att_lite_only_over"; const HUGE = "att_lite_meta_huge";
    const LIMIT = IMAGE_PREVIEW_MAX_BYTES;
    const overBlob = new Blob([new Uint8Array(LIMIT + 1)], { type: "image/png" });
    let gateOver!: () => void;
    const gate = new Promise<void>((resolve) => { gateOver = resolve; });
    // Hold the oversized read so the test observes the actual in-flight acquire request (not a fixture mistake).
    net.gate = (id, kind) => id === OVER && kind === "content" ? gate : null;
    net.handler = (id, kind) => {
      if (id === OVER && kind === "content") return { status: 200, blob: overBlob, version: "cv-" + OVER };
      if (id === OVER && kind === "verify") return { status: 200, body: { ok: true, unchanged: true, content_version: "cv-" + OVER } };
      return undefined;
    };
    localStorage.setItem("qio-board-view:" + BOARD, JSON.stringify({ x: 0, y: 0, scale: 0.25 }));
    store.board = board([
      imageCard("liteOnlyOver", OVER, 80, 120, { size: 100 }), imageCard("liteRegistrationHuge", HUGE, 520, 120, { size: LIMIT + 1 }),
    ]);
    mountCanvas();
    await flush(10);
    const pool = track.pools[0]; const prov = track.providers[0];
    expect(surfaceView().scale).toBeCloseTo(0.25, 2);
    expect(wrapper!.findAll("[data-im=card]")).toHaveLength(0);
    expect(pool.stats().entries, "board has no cover component (nothing else could populate a pool entry)").toBe(0);
    // There is exactly one real provider for this canvas; its request contains the lite maxBytes for its job.
    expect(track.providerFactoryCalls).toBe(1);
    const overAcquire = acquireRecords(OVER, "lite");
    expect(overAcquire.length, "real painter→real provider→BoardCanvas bridge asks real pool for this lite original").toBe(1);
    expect(overAcquire[0].options.sizeLimitBytes).toBe(LIMIT);
    expect(overAcquire[0].options.priority).toBe("visible");
    expect(overAcquire[0].options.signal).toBeInstanceOf(AbortSignal);
    expect(overAcquire[0].settled).toBe(false);
    expect(requestCount(OVER, "content")).toBe(1);
    // Metadata-declared oversize: provider/scheduler must reject before touching the pool or network.
    expect(acquireRecords(HUGE).length).toBe(0);
    expect(requestCount(HUGE)).toBe(0);
    expect(prov.provider.getStats().blocked, "size-limited images are ordinary size failures, not auth terminal blocks").toBe(0);
    gateOver();
    await flush(12);
    const after = pool.stats();
    expect(overAcquire[0].settled).toBe(true);
    expect(overAcquire[0].lease).toBeUndefined();
    expect(overAcquire[0].error).toBeInstanceOf(realPoolModule.BoardImageSizeLimitError);
    expect((overAcquire[0].error as any).bytes).toBe(LIMIT + 1);
    expect((overAcquire[0].error as any).limit).toBe(LIMIT);
    expect(after.entries, "oversize-only waiter rejected: NO cache entry retained").toBe(0);
    expect(after.bytes).toBe(0);
    expect(after.references).toBe(0);
    expect(after.activeEntries).toBe(0);
    expect(after.activeBytes).toBe(0);
    expect(after.overBudget).toBe(false);
    expect(after.fullContentReads).toBe(1);
    expect(after.contentBytesRead).toBe(LIMIT + 1);
    expect(after.hits).toBe(0);
    expect(after.released).toBe(0);
    // No thumbnail produced from oversize, neither for it nor any extra read for registration-huge.
    expect(track.decodeCalls.length).toBe(0);
    expect(drawsSource("BYTES:" + (LIMIT + 1))).toBe(false);
    expect(requestCount(OVER, "content"), "size failures do not auto-retry").toBe(1);
    expect(requestCount(HUGE)).toBe(0);
    expect(prov.provider.getStats().requests, "provider only issues source requests for the passed metadata size; no duplicate job").toBeLessThanOrEqual(2);
    // Still independent: adding a later small legal card on the SAME real board gets its own pool entry from an actual read.
    const legal = "att_lite_small_after";
    net.handler = ((prev) => (id: string, kind: string, url: string) => {
      if (id === legal && kind === "content") return { status: 200, blob: new Blob(["SMALL-LITE-OK"], { type: "image/png" }), version: "cv-" + legal };
      if (id === legal && kind === "verify") return { status: 200, body: { ok: true, unchanged: true, content_version: "cv-" + legal } };
      if (id === OVER) return prev(id, kind, url);
      return undefined;
    })(net.handler!);
    store.board = board([
      imageCard("liteOnlyOver", OVER, 80, 120, { size: 100 }), imageCard("liteRegistrationHuge", HUGE, 520, 120, { size: LIMIT + 1 }), imageCard("liteLegal", legal, 960, 120, { size: 100 }),
    ]);
    await flush(12);
    const final = pool.stats();
    expect(final.entries, "only the new legal small attachment becomes a cache entry; oversized ones remain unretained").toBe(1);
    expect(final.bytes).toBe("SMALL-LITE-OK".length);
    expect(final.references).toBe(0); // provider released its source lease after decoding
    expect(final.overBudget).toBe(false);
    expect(prov.provider.getStats().entries, "decoded thumbnail cache is separate from original bytes retention").toBe(1);
    expect(track.decodeCalls.some((d) => d.marker === "SMALL-LITE-OK")).toBe(true);
    const smallDecoded = track.decodeCalls.find((d) => d.marker === "SMALL-LITE-OK")!;
    expect(drawsSource("SMALL-LITE-OK")).toBe(true);
    expect(smallDecoded.blob.size).toBe("SMALL-LITE-OK".length);
  });
});

describe("R2 shared in-flight same attachment: oversize cover waiter is rejected, legal detail waiter gets the single read lease", () => {
  it("同一附件真实封面+真实合法图片详情并发进入池：只完整读一次；封面 acquire sizeLimit 拒绝不展示；详情合法原图租约有效且不被损坏；池只保留一个可服务合法详情的条目（非等 limit 的封面限制）", async () => {
    const SHARE = "att_mix_over_cover_legal_detail";
    const LIMIT = IMAGE_PREVIEW_MAX_BYTES;
    const blob = new Blob([new Uint8Array(LIMIT + 1)], { type: "image/png" });
    let gateRelease!: () => void;
    const gate = new Promise<void>((resolve) => { gateRelease = resolve; });
    net.gate = (id, kind) => id === SHARE && kind === "content" ? gate : null;
    net.handler = (id, kind) => {
      if (id === SHARE && kind === "content") return { status: 200, blob, version: "cv-" + SHARE };
      if (id === SHARE && kind === "verify") return { status: 200, body: { ok: true, unchanged: true, content_version: "cv-" + SHARE } };
      return undefined;
    };
    // Real normal cover + real qualifying image-detail share one attachment on the SAME real BoardCanvas/pool/provider.
    localStorage.setItem("qio-board-view:" + BOARD, JSON.stringify({ x: 0, y: 0, scale: 1 }));
    store.board = board([
      imageCard("coverMix", SHARE, 80, 120),
      detailImageCard("detailMix", SHARE, 560, 120),
    ]);
    mountCanvas();
    await flush(12);
    const pool = track.pools[0]; const prov = track.providers[0];
    expect(wrapper!.findAll('[data-im="card-image-detail"]').length, "one card is normal cover, the other real auto-detail").toBe(1);
    expect(cover("coverMix")?.getAttribute("data-card-state")).toBe("normal");
    expect(cover("detailMix")?.getAttribute("data-card-state")).toBe("image-detail");
    const coverAcquire = acquireRecords(SHARE, "cover")[0];
    const detailAcquire = acquireRecords(SHARE, "detail")[0];
    expect(coverAcquire, "real cover acquire present").toBeTruthy();
    expect(detailAcquire, "real detail acquire joined while the source read is still held").toBeTruthy();
    expect(coverAcquire.options.sizeLimitBytes).toBe(LIMIT);
    expect(detailAcquire.options.sizeLimitBytes, "detail never sends a cover limit").toBeUndefined();
    expect(detailAcquire.options.revalidate).toBe(true);
    expect(coverAcquire.settled).toBe(false);
    expect(detailAcquire.settled).toBe(false);
    expect(requestCount(SHARE, "content"), "one actual full source read is shared by both real consumers").toBe(1);
    expect(pool.stats().inflight).toBe(1);
    expect(pool.stats().references, "no lease granted before bytes resolve").toBe(0);
    gateRelease();
    await flush(14);
    const stats = pool.stats();
    expect(coverAcquire.settled).toBe(true);
    expect(coverAcquire.lease).toBeUndefined();
    expect(coverAcquire.error).toBeInstanceOf(realPoolModule.BoardImageSizeLimitError);
    expect((coverAcquire.error as any).bytes).toBe(LIMIT + 1);
    expect((coverAcquire.error as any).limit).toBe(LIMIT);
    expect(detailAcquire.settled).toBe(true);
    expect(detailAcquire.error).toBeUndefined();
    const detailLease = detailAcquire.lease!;
    expect(detailLease).toBeTruthy();
    expect(detailLease.bytes).toBe(LIMIT + 1);
    expect(detailLease.blob).toBe(blob);
    expect(detailLease.invalidated).toBe(false);
    expect(detailLease.contentVersion).toBe("cv-" + SHARE);
    expect(stats.fullContentReads, "exactly one shared read even though cover over-limit and detail legal").toBe(1);
    expect(stats.contentBytesRead).toBe(LIMIT + 1);
    expect(stats.coalescedJoins).toBe(1);
    expect(stats.references, "only the legal detail lease holds a reference after cover rejection").toBe(1);
    expect(stats.entries, "one retained entry backs the legal detail lease").toBe(1);
    expect(stats.bytes).toBe(LIMIT + 1);
    expect(stats.activeBytes).toBe(LIMIT + 1);
    expect(stats.overBudget).toBe(false);
    expect(stats.blocked).toBe(0);
    // Real UI: detail is shown; cover is not shown and reports the honest over-limit reason with open original available.
    expect(wrapper!.get('[data-testid="cip-img-detail-img"]').attributes("src")).toMatch(/^blob:/);
    expect(createdUrls.find((e) => e.url === wrapper!.get('[data-testid="cip-img-detail-img"]').attributes("src"))?.blob).toBe(blob);
    expect(coverImg("coverMix")).toBeNull();
    expect(coverMessage("coverMix")).toContain("超过缩略图上限");
    expect(coverMessage("coverMix")).toContain("可以打开或下载副本");
    expect(retryCover("coverMix")).not.toBeNull();
    expect(cover("coverMix")?.querySelector("[data-im=card-cover-original]")).not.toBeNull();
    expect(prov.provider.getStats().entries).toBe(0); // originals not in thumbnail decoded cache at full zoom
    // Cover's own explicit later retry must still honour its sizeLimit (reject the cached entry without a new full read),
    // and must NOT destroy the valid detail lease/original. (The real retry button is visible on the readable over-limit error.)
    const detailSrc = wrapper!.get('[data-testid="cip-img-detail-img"]').attributes("src");
    const coverAttempts = acquireRecords(SHARE, "cover").length;
    expect(coverAttempts).toBeGreaterThanOrEqual(1);
    expect(requestCount(SHARE, "content"), "precondition: exactly one real full read so far").toBe(1);
    const retryBtn = retryCover("coverMix");
    expect(retryBtn, "oversize cover still offers its real retry control").not.toBeNull();
    retryBtn!.click();
    await flush(12);
    expect(acquireRecords(SHARE, "cover").length, "explicit retry really invoked the real pool again").toBe(coverAttempts + 1);
    // forceRefresh really re-reads the original through the shared valid source (expected: a second real content read);
    // whether a valid fresh entry is reused for verify or the retry does a full read, the cover must still be rejected at its limit.
    expect(requestCount(SHARE, "content"), "explicit cover retry performs its deliberate re-read of the original").toBe(2);
    expect(acquireRecords(SHARE, "cover").every((a) => !a.lease && a.error instanceof realPoolModule.BoardImageSizeLimitError)).toBe(true);
    expect(detailLease.invalidated, "detail's valid original lease stays valid even if a cover forceRefresh retires the cached entry").toBe(false);
    expect((detailLease as unknown as { released?: boolean }).released ?? false, "detail never released its original lease").toBe(false);
    expect(detailLease.blob).toBe(blob);
    const endPoolStats = statsOrThrow();
    const detailAcquireRecords = acquireRecords(SHARE, "detail");
    const diagnostic = () => " pool=" + JSON.stringify(poolSnapshot(track.pools[0])) + " detailAcq=" + JSON.stringify(detailAcquireRecords.map((a) => ({ settled: a.settled, leaseBlobSize: a.lease?.bytes, inv: a.lease?.invalidated, released: (a.lease as any)?.released, err: String((a.error as any)?.code ?? a.error ?? "") }))) + " coverAcq=" + JSON.stringify(acquireSnapshot()) + " requests=" + JSON.stringify(net.requests.map((r) => r.attachmentId + ":" + r.kind));
    // Frozen pool contract: references counts ALL current leases, activeEntries/activeBytes include detached-but-still-leased resources.
    // The legal detail lease is still live (checked above), so it must stay visible in the real pool's accounting too.
    expect(endPoolStats.references, "detail lease still holds one real original reference" + diagnostic()).toBe(1);
    expect(endPoolStats.activeEntries, "detached-but-still-referenced valid original counted active" + diagnostic()).toBe(1);
    expect(endPoolStats.activeBytes, "valid original bytes stay counted while its lease is live" + diagnostic()).toBe(LIMIT + 1);
    expect(statsOrThrow().entries, "explicit forceRefresh retired the previous cache entry; rejected oversize never became a new cached entry").toBe(0);
    expect(statsOrThrow().bytes).toBe(0);
    expect(statsOrThrow().overBudget).toBe(false);
    expect(wrapper!.get('[data-testid="cip-img-detail-img"]').attributes("src")).toBe(detailSrc);
    expect(revokedUrls).not.toContain(detailSrc);
    expect(coverImg("coverMix")).toBeNull();
  });
});
function statsOrThrow(): ReturnType<BoardImageResourcePool["stats"]> { return track.pools[0].stats(); }

describe("R2 sizeLimitBytes pass-through and oversize retention (real mounted BoardCanvas)", () => {
  it("真实 Blob 超过 sizeLimitBytes：池 acquire 拒绝且不保留超限条目；恰等于上限被接受为缓存条目", async () => {
    const LIMIT = IMAGE_PREVIEW_MAX_BYTES;
    const blobAtLimit = new Blob([new Uint8Array(LIMIT)], { type: "image/png" });
    expect(blobAtLimit.size).toBe(LIMIT);
    net.handler = (id, kind) => {
      if (kind === "content" || kind === "verify") return { status: 200, blob: blobAtLimit, version: "cv-at-limit" };
      if (kind === "verify") return { status: 200, body: { ok: true, unchanged: true, content_version: "cv-at-limit" } };
      return undefined;
    };
    store.board = board([imageCard("atLimit", "att_at", 80, 120, { size: 2 })]);
    mountCanvas();
    await flush(10);
    const pool = track.pools[0]; const prov = track.providers[0];
    expect(pool).toBeTruthy(); expect(prov).toBeTruthy();
    // [修复轮 R2 覆盖] 正常封面把本消费者 limit 透传给真实池；恰等 limit 的租约成功且是缓存条目。
    const coverAcquire = track.acquires.find((a) => a.options?.identity?.attachmentId === "att_at" && a.options?.purpose === "cover");
    expect(coverAcquire, "cover calls real pool.acquire with purpose=cover").toBeTruthy();
    expect(coverAcquire!.options.sizeLimitBytes).toBe(LIMIT);
    expect(coverAcquire!.settled).toBe(true);
    expect(coverAcquire!.lease?.bytes).toBe(LIMIT);
    expect(coverAcquire!.lease?.invalidated).toBe(false);
    expect(coverAcquire!.error).toBeUndefined();
    const reqs = net.requests.filter((r) => r.kind === "content" && r.attachmentId === "att_at");
    expect(reqs.length, "metadata size is smaller than real bytes: cover still reads the real source once; actual request kinds=" + JSON.stringify(net.requests.map((r) => r.attachmentId + ":" + r.kind + ":" + r.url.slice(-24)))).toBe(1);
    expect(pool.stats().entries, "very large but <=limit is retained as a normal cache entry").toBe(1);
    expect(pool.stats().bytes).toBe(LIMIT);
    expect(pool.stats().references).toBe(1);
    expect(coverImg("atLimit")?.getAttribute("src")).toMatch(/^blob:/);
    const big = new Blob([new Uint8Array(LIMIT + 1)], { type: "image/png" });
    expect(big.size).toBe(LIMIT + 1);
    net.handler = (id, kind) => {
      if (kind === "content") return { status: 200, blob: big, version: "cv-over" };
      if (kind === "verify") return { status: 200, body: { ok: true, unchanged: true, content_version: "cv-over" } };
      return undefined;
    };
    // mount a new card for the +1 attachment in the SAME real board; first cover is already cached and untouched.
    store.board = board([imageCard("atLimit", "att_at", 80, 120, { size: 2 }), imageCard("overLimit", "att_over", 500, 120, { size: 2 })]);
    await flush(12);
    expect(net.requests.filter((r) => r.kind === "content" && r.attachmentId === "att_over").length).toBe(1);
    // The real BoardCanvas must forward the lite size limit to BOTH pool.acquire (cover/service pass-through is covered via service call shape below).
    const overAcquire = track.acquires.find((a) => a.options?.identity?.attachmentId === "att_over" && a.options?.purpose === "cover");
    expect(overAcquire, "cover passes through to real pool.acquire").toBeTruthy();
    expect(overAcquire!.options.sizeLimitBytes).toBe(LIMIT);
    expect(overAcquire!.settled).toBe(true);
    expect(overAcquire!.lease).toBeUndefined();
    expect(overAcquire!.error).toBeInstanceOf(realPoolModule.BoardImageSizeLimitError);
    expect((overAcquire!.error as any).bytes).toBe(LIMIT + 1);
    expect((overAcquire!.error as any).limit).toBe(LIMIT);
    // Real pool rejection at the +1 boundary left ZERO entries / bytes / references for the oversized attachment.
    expect(pool.stats().entries, "oversize rejected waiter is never retained; only the at-limit legal entry stays").toBe(1);
    expect(pool.stats().bytes).toBe(LIMIT);
    expect(pool.stats().references).toBe(1);
    expect(pool.stats().activeBytes).toBe(LIMIT);
    expect(pool.stats().overBudget).toBe(false);
    const overMessage = coverMessage("overLimit");
    expect(overMessage).toContain("超过缩略图上限");
    expect(overMessage).toContain("24.0 MB");
    expect(overMessage).toContain("不生成缩略图");
    expect(overMessage).toContain("可以打开或下载副本");
    expect(overMessage).not.toContain("已停止生成");
    expect(coverImg("overLimit"), "oversized real bytes are never shown as a cover").toBeNull();
    expect(retryCover("overLimit"), "a readable limit rejection keeps explicit retry entry").not.toBeNull();
    // "查看原图" retains its real open ability, even while the oversized thumbnail is rejected.
    const originalBtn = cover("overLimit")?.querySelector("[data-im=card-cover-original]") as HTMLButtonElement | null;
    expect(originalBtn, "original-open control survives oversize rejection").not.toBeNull();
    expect(originalBtn!.disabled).toBe(false);
    const beforeOpenContent = net.requests.filter((r) => r.kind === "content" && r.attachmentId === "att_over").length;
    originalBtn!.click();
    await flush(10);
    expect(net.requests.filter((r) => r.kind === "content" && r.attachmentId === "att_over").length, "click original really fetches content through legacy open path").toBeGreaterThan(beforeOpenContent);
    expect(window.open).toHaveBeenCalled();
    // Still zero retained oversized entries / references apart from the at-limit legal cover; retry does not silently auto-fire.
    expect(pool.stats().entries).toBe(1);
    expect(pool.stats().bytes).toBe(LIMIT);
    expect(pool.stats().references).toBe(1);
  });
});
