import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import BoardLiteLayer from "../../../components/interactive/BoardLiteLayer.vue";
import type { BoardCard } from "../../types";

function card(id: string, patch: Partial<BoardCard> = {}): BoardCard {
  return { id, kind: "text", content: "文字 " + id, meta: {}, x: 10, y: 20, w: 320, h: 260,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-02T00:00:00Z", ...patch };
}

interface FakeCtx { calls: Record<string, any[]>; ctx: any; }
function makeFakeContext(): FakeCtx {
  const calls: Record<string, any[]> = {};
  const rec = (name: string) => (...args: any[]) => { (calls[name] ??= []).push(args); };
  const state: Record<string, any> = { fillStyle: "", strokeStyle: "", font: "", globalAlpha: 1, textBaseline: "", lineWidth: 1 };
  const ctx: any = new Proxy(state, {
    get(target, prop) {
      if (prop in target) return (target as any)[prop];
      if (prop === "measureText") return (txt: string) => ({ width: String(txt).length * 7 });
      if (typeof prop === "string") return rec(String(prop));
      return undefined;
    },
    set(target, prop, value) { (target as any)[prop] = value; return true; },
  });
  return { calls, ctx };
}

let fakes: FakeCtx[] = [];
let rafQueue: Map<number, FrameRequestCallback>;
let rafSeq = 0;
let resizeInstances: any[] = [];
let getContextSpy: any;
let resizeObserveSpy: any;
let disconnectSpy: any;
let cancelSpy: any;

function flushRaf(): void {
  const entries = Array.from(rafQueue.entries());
  rafQueue.clear();
  for (const [, cb] of entries) cb(16);
}

beforeEach(() => {
  fakes = [];
  rafQueue = new Map();
  rafSeq = 0;
  resizeInstances = [];
  getContextSpy = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
    const fake = makeFakeContext();
    fakes.push(fake);
    return fake.ctx;
  } as any);
  cancelSpy = vi.fn((id: number) => { rafQueue.delete(id); });
  vi.stubGlobal("requestAnimationFrame", vi.fn((cb: FrameRequestCallback) => { rafSeq += 1; rafQueue.set(rafSeq, cb); return rafSeq; }));
  vi.stubGlobal("cancelAnimationFrame", cancelSpy);
  resizeObserveSpy = vi.fn();
  disconnectSpy = vi.fn();
  vi.stubGlobal("ResizeObserver", class {
    constructor(public cb: any) { resizeInstances.push(this); }
    observe = resizeObserveSpy;
    disconnect = disconnectSpy;
    unobserve = vi.fn();
  });
  // 给 mount 的宿主 div 注入真实令牌值（由 getComputedStyle 的 style 源读取）。
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const view = { scale: 1, x: 0, y: 0 };
const viewportSize = { w: 800, h: 600 };
const basePlan = (ids: string[]) => ({ visibleCardIds: new Set(ids) as ReadonlySet<string>, bufferedCardIds: new Set(ids) as ReadonlySet<string>, fullCardIds: new Set<string>() as ReadonlySet<string>, lightweightCardIds: new Set(ids) as ReadonlySet<string>, pinnedCardIds: new Set<string>() as ReadonlySet<string>, visibleGroupIds: new Set<string>() as ReadonlySet<string>, visibleLinkIds: new Set<string>() as ReadonlySet<string> });

function mountLayer(props: Record<string, any> = {}) {
  return mount(BoardLiteLayer, {
    attachTo: document.body,
    props: {
      boardId: "board-1", cards: [card("lite")], plan: basePlan(["lite"]), view, viewportSize, ...props,
    },
  });
}

describe("phase3b-b BoardLiteLayer", () => {
  it("renders exactly one aria-hidden transparent canvas for 100 cards, no per-card DOM", async () => {
    const cards = Array.from({ length: 100 }, (_, i) => card("c" + i));
    const wrapper = mountLayer({ cards, plan: basePlan(cards.map((c) => c.id)) });
    const canvases = wrapper.findAll("canvas");
    expect(canvases).toHaveLength(1);
    expect(canvases[0].attributes("data-im")).toBe("board-lite-canvas");
    expect(canvases[0].attributes("aria-hidden")).toBe("true");
    expect(wrapper.element.tagName).toBe("CANVAS");
    expect(wrapper.findAll("[data-im=card]")).toHaveLength(0);
    expect(wrapper.findAll("div")).toHaveLength(0);
    // all 100 lightweight cards really painted text
    expect(fakes[0].calls.fillText?.length).toBeGreaterThanOrEqual(100);
    await nextTick();
    expect(wrapper.attributes("data-li-card-count")).toBe("100");
    wrapper.unmount();
  });

  it("creates context once, one ResizeObserver, sizes backing = CSS viewport × dpr", async () => {
    const wrapper = mountLayer();
    expect(getContextSpy).toHaveBeenCalledTimes(1);
    expect(resizeInstances).toHaveLength(1);
    const canvas = wrapper.element as HTMLCanvasElement;
    expect(canvas.width).toBe(800);
    expect(canvas.height).toBe(600);
    expect(canvas.style.width).toBe("800px");
    expect(canvas.style.height).toBe("600px");
    // dpr changes -> repaint and backing doubles, same ctx still used
    (globalThis as any).window.devicePixelRatio = 2;
    // simulate media query change if watcher subscribed, else setProps size path is also checked:
    await wrapper.setProps({ viewportSize: { w: 1024, h: 768 } });
    expect(rafQueue.size).toBe(1);
    flushRaf();
    expect(canvas.width).toBe(2048);
    expect(canvas.height).toBe(1536);
    expect(canvas.style.width).toBe("1024px");
    expect(getContextSpy).toHaveBeenCalledTimes(1);
    expect(resizeInstances).toHaveLength(1);
    wrapper.unmount();
  });

  it("coalesces cards/plan/view/selection updates into one rAF and paints only lightweight cards", async () => {
    const cards = [card("full"), card("lite"), card("other")];
    const wrapper = mountLayer({ cards, plan: { lightweightCardIds: new Set(["lite", "other"]) } as any });
    const ctx = fakes[0];
    const initialFills = ctx.calls.fillText?.length ?? 0;
    expect(initialFills).toBeGreaterThan(0);
    expect(ctx.calls.fillText.some((a) => String(a[0]).includes("other"))).toBe(true); // initial lite includes other
    const initialClears = ctx.calls.clearRect.length;
    // full card is not drawn by the layer
    expect((ctx.calls.fillText ?? []).some((a) => String(a[0]).includes("full"))).toBe(false);
    await wrapper.setProps({ view: { scale: 0.3, x: 10, y: 20 } });
    await wrapper.setProps({ selectedIds: ["lite"], hoveredId: "lite" });
    await wrapper.setProps({ plan: { lightweightCardIds: new Set(["lite"]) } as any });
    expect(rafQueue.size).toBe(1);
    expect(ctx.calls.fillText.length).toBe(initialFills);
    flushRaf();
    expect(ctx.calls.clearRect.length).toBeGreaterThanOrEqual(2);
    expect(ctx.calls.clearRect.length).toBe(initialClears + 1);
    const afterClears = ctx.calls.fillText.filter((_, i) => i >= initialFills);
    expect(afterClears.length).toBeGreaterThan(0);
    expect(afterClears.some((a) => String(a[0]).includes("other"))).toBe(false);
    expect(afterClears.some((a) => String(a[0]).includes("lite"))).toBe(true);
    await nextTick();
    wrapper.unmount();
  });

  it("a draw failure is isolated and clears painted count without crashing the board", async () => {
    const wrapper = mountLayer();
    const ctx = fakes[0];
    ctx.calls.clearRect = [];
    // sabotage fillText to throw (per-card isolation must continue and count only successfully drawn)
    const savedFillText = ctx.ctx.fillText;
    ctx.ctx.fillText = () => { throw new Error("boom"); };
    await wrapper.setProps({ view: { scale: 0.3, x: 0, y: 0 } });
    flushRaf();
    await nextTick();
    expect(wrapper.exists()).toBe(true);
    expect(wrapper.attributes("data-li-card-count")).toBe("0");
    // recover on next rAF: restore fillText and trigger
    ctx.ctx.fillText = savedFillText;
    await wrapper.setProps({ view: { scale: 0.4, x: 0, y: 0 } });
    flushRaf();
    await nextTick();
    expect(Number(wrapper.attributes("data-li-card-count"))).toBeGreaterThan(0);
    wrapper.unmount();
  });

  it("subscribes provider, redraws on notification, unsubscribes + cancels rAF + clears cache on unmount", async () => {
    const listeners: Array<() => void> = [];
    const unsubscribe = vi.fn();
    const subscribe = vi.fn((listener: () => void) => { listeners.push(listener); return unsubscribe; });
    const imageCard = card("img", { kind: "file", content: "", meta: { name: "p.png", file: { attachmentId: "att", version: "v1" } } });
    const getForCard = vi.fn(() => null);
    const wrapper = mountLayer({ cards: [imageCard], plan: basePlan(["img"]), imageProvider: { getForCard, subscribe } });
    expect(subscribe).toHaveBeenCalledTimes(1);
    expect(getForCard).toHaveBeenCalledWith(expect.objectContaining({ boardId: "board-1", visible: true }));
    const fillCountBefore = fakes[0].calls.fillText?.length ?? 0;
    listeners[0]();
    expect(rafQueue.size).toBe(1);
    flushRaf();
    expect(fakes[0].calls.fillText.length).toBeGreaterThan(fillCountBefore);
    await wrapper.setProps({ view: { scale: 0.4, x: 5, y: 5 } });
    expect(rafQueue.size).toBe(1);
    wrapper.unmount();
    expect(unsubscribe).toHaveBeenCalledTimes(1);
    expect(cancelSpy).toHaveBeenCalled();
    expect(rafQueue.size).toBe(0);
    expect(disconnectSpy).toHaveBeenCalledTimes(1);
    // no late draw after unmount even if stale callback gets invoked manually
    const countAfterUnmount = fakes[0].calls.fillText?.length ?? 0;
    expect(countAfterUnmount).toBeGreaterThanOrEqual(fillCountBefore);
    listeners[0]();
    expect(rafQueue.size).toBe(0);
  });

  it("board switch clears the board snapshots and draws new board cards", async () => {
    const wrapper = mountLayer();
    expect(fakes[0].calls.fillText?.length).toBeGreaterThan(0);
    await wrapper.setProps({ boardId: "board-2", cards: [card("lite", { content: "第二板文字" })], view: { scale: 0.5, x: 0, y: 0 } });
    flushRaf();
    expect(fakes[0].calls.fillText.some((a) => String(a[0]).includes("第二板文字"))).toBe(true);
    expect(wrapper.exists()).toBe(true);
    wrapper.unmount();
  });

  it("safe when getContext returns null", () => {
    getContextSpy.mockImplementation(() => null);
    const wrapper = mountLayer();
    expect(wrapper.exists()).toBe(true);
    expect(wrapper.attributes("data-li-card-count")).toBe("0");
    wrapper.unmount();
  });
});
