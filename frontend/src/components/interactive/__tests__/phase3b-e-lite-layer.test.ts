/**
 * Agent E 独立行为验收：BoardLiteLayer 单 canvas / 只画 lightweight / rAF 合并 / 清理（依据冻结契约）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import BoardLiteLayer from "../BoardLiteLayer.vue";
import { createBoardRenderPlan } from "../../../interactive/render/renderPlan";
import type { BoardCard } from "../../../interactive/types";

const STAMP = "2026-01-01T00:00:00.000Z";
function card(id: string, content: string, x = 0, y = 0): BoardCard {
  return { id, kind: "text", content, meta: {}, x, y, w: 240, h: 150, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false, createdAt: STAMP, updatedAt: STAMP, version: 1 };
}
const cards = [card("full", "全量卡片正文", 400, 0), card("lite1", "轻量卡片一正文", 10, 10), card("lite2", "轻量卡片二正文", 10, 200)];

function makeCtx() {
  const calls: Array<{ op: string; args: unknown[] }> = [];
  const target: Record<string, unknown> = { calls, canvas: { width: 800, height: 500 } };
  const proxy = new Proxy(target, {
    get(t, prop) {
      const rec = t as Record<PropertyKey, unknown>;
      if (prop in rec) return rec[prop];
      if (prop === "createLinearGradient" || prop === "createPattern") return () => ({ addColorStop() {} });
      if (prop === "getImageData") return () => ({ data: new Uint8ClampedArray(4) });
      if (typeof prop === "string") {
        const fn = (...args: unknown[]) => { calls.push({ op: prop, args }); };
        rec[prop] = fn; return fn;
      }
      return undefined;
    },
    set(t, prop, value) { calls.push({ op: String(prop) + "=", args: [value] }); (t as Record<PropertyKey, unknown>)[prop] = value; return true; },
  });
  return proxy as unknown as CanvasRenderingContext2D & { calls: typeof calls };
}

class FakePath2D { d: string; constructor(d = "") { this.d = d; } addPath() {} moveTo() {} lineTo() {} closePath() {} rect() {} arcTo() {} ellipse() {} quadraticCurveTo() {} bezierCurveTo() {} arc() {} }
class FakeResizeObserver { observe() {} unobserve() {} disconnect() {} }

let rafQueue: Map<number, FrameRequestCallback>;
let nextRaf: number;
let ctx: ReturnType<typeof makeCtx>;
let wrapper: VueWrapper | null = null;
const origPath2D = (globalThis as Record<string, unknown>).Path2D;
const origRO = (globalThis as Record<string, unknown>).ResizeObserver;
const origRaf = globalThis.requestAnimationFrame;
const origCaf = globalThis.cancelAnimationFrame;
const origGetContext = HTMLCanvasElement.prototype.getContext;

async function flushRaf() {
  for (let i = 0; i < 4; i++) {
    const entries = [...rafQueue.entries()]; rafQueue.clear();
    for (const [, cb] of entries) cb(performance.now());
    await nextTick();
  }
}

beforeEach(() => {
  rafQueue = new Map(); nextRaf = 1;
  (globalThis as Record<string, unknown>).Path2D = FakePath2D;
  (globalThis as Record<string, unknown>).ResizeObserver = FakeResizeObserver;
  globalThis.requestAnimationFrame = ((cb: FrameRequestCallback) => { const id = nextRaf++; rafQueue.set(id, cb); return id; }) as typeof requestAnimationFrame;
  globalThis.cancelAnimationFrame = ((id: number) => { rafQueue.delete(id); }) as typeof cancelAnimationFrame;
  ctx = makeCtx();
  HTMLCanvasElement.prototype.getContext = vi.fn(() => ctx) as unknown as typeof HTMLCanvasElement.prototype.getContext;
});
afterEach(() => {
  wrapper?.unmount(); wrapper = null;
  (globalThis as Record<string, unknown>).Path2D = origPath2D;
  (globalThis as Record<string, unknown>).ResizeObserver = origRO;
  globalThis.requestAnimationFrame = origRaf;
  globalThis.cancelAnimationFrame = origCaf;
  HTMLCanvasElement.prototype.getContext = origGetContext;
  document.body.innerHTML = "";
});

function plan() {
  return createBoardRenderPlan({ visibleCardIds: new Set(["full", "lite1", "lite2"]), bufferedCardIds: new Set(["full", "lite1", "lite2"]), fullCardIds: new Set(["full"]), lightweightCardIds: new Set(["lite1", "lite2"]) });
}

function mountLayer(overrides: Record<string, unknown> = {}) {
  const provider = { getForCard: vi.fn(() => null), subscribe: vi.fn(() => vi.fn()) };
  wrapper = mount(BoardLiteLayer, {
    attachTo: document.body,
    props: { boardId: "b1", cards, plan: plan(), view: { scale: 0.35, x: 0, y: 0 }, viewportSize: { w: 800, h: 500 }, selectedIds: [], hoveredId: null, highlightId: null, imageProvider: provider, ...overrides },
  });
  return { wrapper, provider };
}

describe("E: BoardLiteLayer 单 canvas 与绘制范围", () => {
  it("只创建一个 canvas（data-im=board-lite-canvas、aria-hidden、pointer-events:none），不创建每卡 canvas", async () => {
    const { wrapper } = mountLayer();
    await nextTick(); await flushRaf();
    const canvases = wrapper.findAll("canvas");
    expect(canvases).toHaveLength(1);
    const c = wrapper.get('canvas[data-im="board-lite-canvas"]');
    expect(c.attributes("aria-hidden")).toBe("true");
    const style = c.attributes("style") ?? "";
    const cls = c.attributes("class") ?? "";
    expect(style.includes("pointer-events: none") || style.includes("pointer-events:none") || cls.includes("lite")).toBe(true);
    expect(wrapper.findAll('[data-im="card"]')).toHaveLength(0);
  });

  it("只绘制 plan.lightweightCardIds，不绘制 fullCardIds；Canvas 记录含轻量卡真实文字", async () => {
    const { wrapper } = mountLayer();
    await nextTick(); await flushRaf();
    const texts = ctx.calls.filter((c) => c.op === "fillText" || c.op === "strokeText").map((c) => String(c.args[0]));
    const joined = texts.join("|");
    expect(joined).toContain("轻量卡片一正文");
    expect(joined).toContain("轻量卡片二正文");
    expect(joined).not.toContain("全量卡片正文");
    expect(ctx.calls.some((c) => c.op === "clearRect")).toBe(true);
    expect(ctx.calls.some((c) => c.op === "setTransform" || c.op === "scale")).toBe(true);
    expect(wrapper.find('canvas[data-im="board-lite-canvas"]').exists()).toBe(true);
  });

  it("rAF 合并：同一帧多次 props 变化只重绘一次；卸载取消 rAF、退订 provider、之后不再绘制", async () => {
    const mounted = mountLayer();
    const w = mounted.wrapper;
    const provider = mounted.provider;
    await nextTick(); await flushRaf();
    const clearsBefore = ctx.calls.filter((c) => c.op === "clearRect").length;
    await w.setProps({ view: { scale: 0.4, x: 0, y: 0 } });
    await w.setProps({ view: { scale: 0.45, x: 0, y: 0 } });
    await w.setProps({ selectedIds: ["lite1"] });
    await flushRaf();
    const clearsAfter = ctx.calls.filter((c) => c.op === "clearRect").length;
    expect(clearsAfter - clearsBefore).toBe(1);
    expect(provider.subscribe).toHaveBeenCalledTimes(1);
    const unsub = provider.subscribe.mock.results[0].value as ReturnType<typeof vi.fn>;
    w.unmount(); wrapper = null;
    expect(unsub).toHaveBeenCalledTimes(1);
    const clearsAtUnmount = ctx.calls.filter((c) => c.op === "clearRect").length;
    await flushRaf();
    expect(ctx.calls.filter((c) => c.op === "clearRect").length).toBe(clearsAtUnmount);
  });

  it("绘制抛错不崩板（组件仍挂载、不抛异常）", async () => {
    const bad = makeCtx();
    (bad as unknown as { fillText: () => void }).fillText = () => { throw new Error("canvas failure"); };
    HTMLCanvasElement.prototype.getContext = vi.fn(() => bad) as unknown as typeof HTMLCanvasElement.prototype.getContext;
    let w: VueWrapper | null = null;
    expect(() => { w = mountLayer().wrapper; }).not.toThrow();
    await nextTick(); await flushRaf();
    expect(w!.find('canvas[data-im="board-lite-canvas"]').exists()).toBe(true);
  });
});