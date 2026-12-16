/**
 * Agent E 独立行为验收：useBoardRenderPlan / useBoardViewportSize（依据冻结契约）。
 */
import { describe, expect, it, vi } from "vitest";
import { effectScope, nextTick, ref } from "vue";
import { useBoardRenderPlan } from "../useBoardRenderPlan";
import { useBoardViewportSize } from "../useBoardViewportSize";
import type { RenderRect } from "../../interactive/render/renderPlan";
import type { Viewport } from "../../interactive/viewport";

const cards: RenderRect[] = [
  { id: "a", rect: { x: 0, y: 0, w: 100, h: 100 } },
  { id: "b", rect: { x: 300, y: 0, w: 100, h: 100 } },
  { id: "c", rect: { x: 900, y: 0, w: 100, h: 100 } },
  { id: "far", rect: { x: 5000, y: 0, w: 100, h: 100 } },
];
const groups: RenderRect[] = [
  { id: "gv", rect: { x: 0, y: 0, w: 400, h: 200 } },
  { id: "gb", rect: { x: 900, y: 0, w: 100, h: 100 } },
  { id: "gfar", rect: { x: 5000, y: 0, w: 100, h: 100 } },
];

describe("E: useBoardRenderPlan 响应式、板切换、清理", () => {
  it("依赖变化同步反映；boardId 变化清空 tier 记忆；bufferedGroupIds 用独立 cull 语义", () => {
    const boardId = ref("b1");
    const view = ref<Viewport>({ scale: 0.6, x: 0, y: 0 });
    const size = ref({ w: 900, h: 600 });
    const pinned = ref<ReadonlySet<string>>(new Set());
    const links = ref<ReadonlySet<string>>(new Set(["l1"]));
    const scope = effectScope();
    let api!: ReturnType<typeof useBoardRenderPlan>;
    scope.run(() => { api = useBoardRenderPlan({ boardId: () => boardId.value, cards: () => cards, groups: () => groups, view: () => view.value, viewportSize: () => size.value, pinnedCardIds: () => pinned.value, visibleLinkIds: () => links.value }); });
    expect(api.plan.value.visibleCardIds.has("a")).toBe(true);
    expect(api.plan.value.fullCardIds.has("a")).toBe(true);
    expect(api.plan.value.visibleLinkIds.has("l1")).toBe(true);
    expect(api.plan.value.visibleGroupIds.has("gv")).toBe(true);
    expect(api.plan.value.visibleGroupIds.has("gb")).toBe(false);
    // bufferedGroupIds 包含 enter 缓冲内的 gb（900 贴边）
    expect(api.bufferedGroupIds.value.has("gb")).toBe(true);
    expect(api.bufferedGroupIds.value.has("gfar")).toBe(false);
    // 同步：改 view 后无需 nextTick 就反映
    view.value = { scale: 0.3, x: 0, y: 0 };
    expect(api.plan.value.fullCardIds.has("a")).toBe(false);
    expect(api.plan.value.lightweightCardIds.has("a")).toBe(true);
    view.value = { scale: 0.5, x: 0, y: 0 };
    expect(api.plan.value.lightweightCardIds.has("a")).toBe(true); // 滞回带不恢复
    // 切板：新板在 .5 初态 full
    boardId.value = "b2";
    expect(api.plan.value.fullCardIds.has("a")).toBe(true);
    expect(api.plan.value.lightweightCardIds.has("a")).toBe(false);
    // 切回 b1 记忆已清 → 初态 full
    boardId.value = "b1";
    expect(api.plan.value.fullCardIds.has("a")).toBe(true);
    // pinned 同步
    pinned.value = new Set(["far"]);
    expect(api.plan.value.fullCardIds.has("far")).toBe(true);
    expect(api.plan.value.visibleCardIds.has("far")).toBe(false);
    // links 同步
    links.value = new Set(["l2"]);
    expect(api.plan.value.visibleLinkIds.has("l2")).toBe(true);
    expect(api.plan.value.visibleLinkIds.has("l1")).toBe(false);
    // 手动 dispose 幂等；之后不再更新
    api.dispose();
    expect(() => api.dispose()).not.toThrow();
    view.value = { scale: 2, x: 0, y: 0 };
    expect(api.plan.value.fullCardIds.has("a")).toBe(true); // 保持最后值，不崩
    scope.stop();
  });

  it("scope 自动清理：scope.stop 后依赖变化不再触发更新", () => {
    const view = ref<Viewport>({ scale: 0.6, x: 0, y: 0 });
    const scope = effectScope();
    let api!: ReturnType<typeof useBoardRenderPlan>;
    scope.run(() => { api = useBoardRenderPlan({ boardId: () => "b1", cards: () => cards, view: () => view.value, viewportSize: () => ({ w: 900, h: 600 }) }); });
    const before = api.plan.value;
    scope.stop();
    view.value = { scale: 0.1, x: 0, y: 0 };
    expect(api.plan.value).toBe(before);
  });
});

class FakeResizeObserver {
  static instances: FakeResizeObserver[] = [];
  callback: ResizeObserverCallback;
  observed: Element[] = [];
  disconnected = 0;
  constructor(cb: ResizeObserverCallback) { this.callback = cb; FakeResizeObserver.instances.push(this); }
  observe(el: Element) { this.observed.push(el); }
  unobserve(el: Element) { this.observed = this.observed.filter((x) => x !== el); }
  disconnect() { this.disconnected++; this.observed = []; }
  trigger() { this.callback([], this as unknown as ResizeObserver); }
}

function fakeWindow() {
  const listeners = new Map<string, Set<(...a: unknown[]) => void>>();
  const add = (type: string, fn: (...a: unknown[]) => void) => { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type)!.add(fn); };
  const remove = (type: string, fn: (...a: unknown[]) => void) => { listeners.get(type)?.delete(fn); };
  const mqListeners = new Set<(...a: unknown[]) => void>();
  const mq = { matches: false, addEventListener: (_t: string, fn: (...a: unknown[]) => void) => mqListeners.add(fn), removeEventListener: (_t: string, fn: (...a: unknown[]) => void) => mqListeners.delete(fn), addListener: (fn: (...a: unknown[]) => void) => mqListeners.add(fn), removeListener: (fn: (...a: unknown[]) => void) => mqListeners.delete(fn) };
  const win: Record<string, unknown> = {
    addEventListener: add, removeEventListener: remove,
    matchMedia: vi.fn(() => mq),
    visualViewport: { addEventListener: add, removeEventListener: remove },
    innerWidth: 1280, innerHeight: 720, devicePixelRatio: 1,
  };
  return { win: win as unknown as Window, listeners, mqListeners, mq, add, remove };
}

function fakeDocument() {
  const listeners = new Map<string, Set<(...a: unknown[]) => void>>();
  const add = (type: string, fn: (...a: unknown[]) => void) => { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type)!.add(fn); };
  const remove = (type: string, fn: (...a: unknown[]) => void) => { listeners.get(type)?.delete(fn); };
  const doc: Record<string, unknown> = { addEventListener: add, removeEventListener: remove, visibilityState: "visible", hidden: false };
  return { doc: doc as unknown as Document, listeners, add, remove };
}

function fakeRaf() {
  let next = 1; const tasks = new Map<number, FrameRequestCallback>();
  const raf = vi.fn((cb: FrameRequestCallback) => { const id = next++; tasks.set(id, cb); return id; });
  const caf = vi.fn((id: number) => { tasks.delete(id); });
  return { raf, caf, tasks, flush(ts = 16) { const entries = [...tasks.entries()]; tasks.clear(); for (const [, cb] of entries) cb(ts); } };
}

describe("E: useBoardViewportSize 缓存、rAF 合并、清理", () => {
  function setup() {
    const el = { clientWidth: 800, clientHeight: 500, getBoundingClientRect: vi.fn(() => ({ left: 12, top: 34, width: 800, height: 500 })) } as unknown as HTMLElement;
    const elRef = ref<HTMLElement | null>(el);
    const w = fakeWindow(); const d = fakeDocument(); const r = fakeRaf();
    FakeResizeObserver.instances = [];
    const scope = effectScope();
    let api!: ReturnType<typeof useBoardViewportSize>;
    scope.run(() => { api = useBoardViewportSize(elRef, { window: w.win, document: d.doc, ResizeObserver: FakeResizeObserver as unknown as typeof ResizeObserver, requestAnimationFrame: r.raf as unknown as typeof requestAnimationFrame, cancelAnimationFrame: r.caf as unknown as typeof cancelAnimationFrame }); });
    return { el, elRef, w, d, r, scope, api, get api2() { return api; } };
  }

  it("初次挂载量一次并缓存 size/rect；ResizeObserver 与 window resize 走 rAF 合并，只量一次", () => {
    const h = setup();
    h.r.flush();
    expect(h.api.size.value).toEqual({ w: 800, h: 500 });
    expect(h.api.rect.value).toEqual({ left: 12, top: 34, width: 800, height: 500 });
    expect(h.el.getBoundingClientRect).toHaveBeenCalledTimes(1);
    const ro = FakeResizeObserver.instances[0];
    expect(ro.observed).toContain(h.el);
    // 改变尺寸并触发多个事件：同一帧只量一次
    (h.el as unknown as { clientWidth: number }).clientWidth = 900;
    (h.el as unknown as { clientHeight: number }).clientHeight = 600;
    h.el.getBoundingClientRect = vi.fn(() => ({ left: 20, top: 40, width: 900, height: 600 })) as unknown as typeof h.el.getBoundingClientRect;
    ro.trigger();
    h.w.listeners.get("resize")!.forEach((fn) => fn());
    h.w.listeners.get("resize")!.forEach((fn) => fn());
    expect(h.r.raf).toHaveBeenCalledTimes(1);
    h.r.flush();
    expect(h.api.size.value).toEqual({ w: 900, h: 600 });
    expect(h.api.rect.value).toEqual({ left: 20, top: 40, width: 900, height: 600 });
    expect(h.el.getBoundingClientRect).toHaveBeenCalledTimes(1);
    h.scope.stop();
  });

  it("visibilitychange 仅 visible 才排；DPR matchMedia change 排；element ref 变化排；滚轮事件不触发测量", async () => {
    const h = setup();
    h.r.flush();
    const before = (h.el.getBoundingClientRect as ReturnType<typeof vi.fn>).mock.calls.length;
    // wheel 事件不监听、不测量
    h.w.listeners.get("wheel")?.forEach((fn) => fn());
    h.w.listeners.get("scroll")?.forEach((fn) => fn());
    h.r.flush();
    expect((h.el.getBoundingClientRect as ReturnType<typeof vi.fn>).mock.calls.length).toBe(before);
    // hidden 不排
    (h.d.doc as unknown as { visibilityState: string }).visibilityState = "hidden";
    h.d.listeners.get("visibilitychange")!.forEach((fn) => fn());
    expect(h.r.raf).toHaveBeenCalledTimes(0);
    (h.d.doc as unknown as { visibilityState: string }).visibilityState = "visible";
    h.d.listeners.get("visibilitychange")!.forEach((fn) => fn());
    expect(h.r.raf).toHaveBeenCalledTimes(1);
    h.r.flush();
    // matchMedia change
    h.w.mqListeners.forEach((fn) => fn());
    expect(h.r.raf).toHaveBeenCalledTimes(2);
    h.r.flush();
    // element ref 变化
    const el2 = { clientWidth: 300, clientHeight: 200, getBoundingClientRect: vi.fn(() => ({ left: 1, top: 2, width: 300, height: 200 })) } as unknown as HTMLElement;
    h.elRef.value = el2;
    await nextTick();
    h.r.flush();
    expect(h.api.size.value).toEqual({ w: 300, h: 200 });
    expect(h.api.rect.value).toEqual({ left: 1, top: 2, width: 300, height: 200 });
    h.scope.stop();
  });

  it("refresh 同步重测；scheduleMeasure 合并；dispose 幂等并清理 listeners/Observer/rAF", () => {
    const h = setup();
    h.r.flush();
    (h.el as unknown as { clientWidth: number }).clientWidth = 777;
    h.api.refresh();
    expect(h.api.size.value.w).toBe(777);
    const calls = (h.el.getBoundingClientRect as ReturnType<typeof vi.fn>).mock.calls.length;
    h.api.scheduleMeasure(); h.api.scheduleMeasure();
    expect(h.r.raf).toHaveBeenCalledTimes(1);
    h.r.flush();
    expect((h.el.getBoundingClientRect as ReturnType<typeof vi.fn>).mock.calls.length).toBe(calls + 1);
    const ro = FakeResizeObserver.instances[0];
    h.api.dispose();
    expect(() => h.api.dispose()).not.toThrow();
    expect(ro.disconnected).toBe(1);
    expect(h.w.listeners.get("resize")?.size ?? 0).toBe(0);
    expect(h.d.listeners.get("visibilitychange")?.size ?? 0).toBe(0);
    expect(h.w.mqListeners.size).toBe(0);
    // dispose 后事件不再排 rAF
    const n = h.r.raf.mock.calls.length;
    h.api.scheduleMeasure();
    expect(h.r.raf.mock.calls.length).toBe(n);
    h.scope.stop();
  });

  it("量不到（null / 0 尺寸）返回 0 不抛", () => {
    const elRef = ref<HTMLElement | null>(null);
    const w = fakeWindow(); const d = fakeDocument(); const r = fakeRaf();
    const scope = effectScope();
    let api!: ReturnType<typeof useBoardViewportSize>;
    scope.run(() => { api = useBoardViewportSize(elRef, { window: w.win, document: d.doc, ResizeObserver: FakeResizeObserver as unknown as typeof ResizeObserver, requestAnimationFrame: r.raf as unknown as typeof requestAnimationFrame, cancelAnimationFrame: r.caf as unknown as typeof cancelAnimationFrame }); });
    r.flush();
    expect(api.size.value).toEqual({ w: 0, h: 0 });
    expect(api.rect.value.width).toBe(0);
    scope.stop();
  });
});