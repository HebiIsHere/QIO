/**
 * Agent E 独立行为验收：useBoardRenderPlan / useBoardViewportSize（依据冻结契约）。
 */
import { describe, expect, it, vi } from "vitest";
import { effectScope, nextTick, ref } from "vue";
import { markRaw } from "vue";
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
const cardA = (id: string, x: number, y: number, w = 100, h = 100): RenderRect => ({ id, rect: { x, y, w, h } });
const groups: RenderRect[] = [
  { id: "gv", rect: { x: 0, y: 0, w: 400, h: 200 } },
  { id: "gb", rect: { x: 900, y: 0, w: 100, h: 100 } },
  { id: "gfar", rect: { x: 5000, y: 0, w: 100, h: 100 } },
];

describe("E: useBoardRenderPlan 响应式、板切换、清理", () => {
  it("依赖变化同步反映；boardId 变化清空 tier 记忆；bufferedGroupIds 用独立 cull 语义", () => {
    const boardId = ref("b1");
    const view = ref<Viewport>({ scale: 0.6, x: 0, y: 0 });
    // R4-2：原用例 gb(x=900) 意图与「宽度 900 的可见世界」仅贴边接触。但 view.scale=0.6 时
    // visibleWorldRect 宽度 = CSS 宽/scale = 900/0.6 = 1500，gb 位于 [900,1000] 完全在可见世界内，
    // 原期望 visible=false 是把 CSS 宽当世界宽的测试契约设置错误（生产正面积语义正确）。
    // 改为 size.w=540 → 世界可见宽 540/0.6=900，恢复原用例「gb 贴边不算 visible、但进入 enter 预留」的本意。
    const size = ref({ w: 540, h: 360 });
    const pinned = ref<ReadonlySet<string>>(new Set());
    const links = ref<ReadonlySet<string>>(new Set(["l1"]));
    const scope = effectScope();
    let api!: ReturnType<typeof useBoardRenderPlan>;
    scope.run(() => { api = useBoardRenderPlan({ boardId: () => boardId.value, cards: () => cards, groups: () => groups, view: () => view.value, viewportSize: () => size.value, pinnedCardIds: () => pinned.value, visibleLinkIds: () => links.value }); });
    const firstPlan = api.plan.value;
    expect(api.plan.value.visibleCardIds.has("a")).toBe(true);
    expect(api.plan.value.fullCardIds.has("a")).toBe(true);
    expect(api.plan.value.visibleLinkIds.has("l1")).toBe(true);
    expect(api.plan.value.visibleGroupIds.has("gv")).toBe(true);
    // R4-2：世界可见范围 [0,900]（size.w 540 / scale 0.6），gb [900,1000] 仅贴边接触 → 正面积交集为 false，
    // 不属于 actual visible；但它在 enter 160px 预留区（世界 160/0.6=266.7）内 → bufferedGroupIds 保留。
    // 边界语义：visible 只看正面积交集；buffered 是预留/保留的挂载集合。
    expect(api.plan.value.visibleGroupIds.has("gb")).toBe(false);
    expect(api.plan.value.visibleGroupIds.has("gfar")).toBe(false);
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
    // 手动 dispose 幂等；R4-3 生命周期：释放后清空计划与缓冲组，重复 dispose 幂等，后续依赖变化不再产生新计划。
    api.dispose();
    expect(() => api.dispose()).not.toThrow();
    const disposedPlan = api.plan.value;
    for (const set of [disposedPlan.visibleCardIds, disposedPlan.bufferedCardIds, disposedPlan.fullCardIds, disposedPlan.lightweightCardIds, disposedPlan.pinnedCardIds, disposedPlan.visibleGroupIds, disposedPlan.visibleLinkIds]) {
      expect(set.size).toBe(0);
    }
    expect(api.bufferedGroupIds.value.size).toBe(0);
    expect(api.plan.value).not.toBe(firstPlan);
    view.value = { scale: 2, x: 0, y: 0 };
    expect(api.plan.value).toBe(disposedPlan); // 不重新产生计划
    expect(api.plan.value.fullCardIds.has("a")).toBe(false); // 不保留旧卡引用
    expect(api.plan.value.visibleCardIds.size).toBe(0);
    expect(api.bufferedGroupIds.value.size).toBe(0);
    expect(() => api.dispose()).not.toThrow();
    scope.stop();
  });

  it("R4-3：手动 dispose 与 scope.stop 一致清空全部计划集合/缓冲组、不保留旧卡引用、重复释放不报错且后续不重建", () => {
    const viewA = ref<Viewport>({ scale: 1, x: 0, y: 0 });
    const cardsA = ref<RenderRect[]>([cardA("a", 0, 0), cardA("b", 900, 0)]);
    const groupsA = ref<RenderRect[]>([{ id: "g", rect: { x: 0, y: 0, w: 400, h: 200 } }]);
    const pins = ref<ReadonlySet<string>>(new Set(["b"]));
    const links = ref<ReadonlySet<string>>(new Set(["l1"]));
    const make = () => useBoardRenderPlan({ boardId: () => "life", cards: () => cardsA.value, groups: () => groupsA.value, view: () => viewA.value, viewportSize: () => ({ w: 900, h: 600 }), pinnedCardIds: () => pins.value, visibleLinkIds: () => links.value });
    const manualScope = effectScope(); let manual!: ReturnType<typeof useBoardRenderPlan>;
    manualScope.run(() => { manual = make(); });
    const scope = effectScope(); let automatic!: ReturnType<typeof useBoardRenderPlan>;
    scope.run(() => { automatic = make(); });
    const live = manual.plan.value;
    expect(live.visibleCardIds.has("a")).toBe(true);
    expect(live.pinnedCardIds.has("b")).toBe(true);
    expect(live.visibleLinkIds.has("l1")).toBe(true);
    expect(live.visibleGroupIds.has("g")).toBe(true);
    const autoLive = automatic.plan.value;
    manual.dispose(); manual.dispose(); manual.dispose();
    scope.stop();
    scope.stop(); // 重复停止与手动 dispose 后再次 scope.stop 都不得报错
    for (const api of [manual, automatic]) {
      expect(api.plan.value).not.toBe(live);
      const cleared = api.plan.value;
      for (const key of ["visibleCardIds", "bufferedCardIds", "fullCardIds", "lightweightCardIds", "pinnedCardIds", "visibleGroupIds", "visibleLinkIds"] as const) {
        expect(cleared[key].size).toBe(0);
        expect(cleared[key].has("a")).toBe(false);
        expect(cleared[key].has("b")).toBe(false);
      }
      expect(api.bufferedGroupIds.value.size).toBe(0);
    }
    // 旧快照是不可变历史，不被清空改写；新依赖变化不再产生计划、不恢复旧卡引用。
    expect(live.fullCardIds.has("a")).toBe(true);
    expect(live.pinnedCardIds.has("b")).toBe(true);
    cardsA.value = [cardA("a", 10, 10), cardA("b", 20, 20)];
    viewA.value = { scale: 0.1, x: 0, y: 0 };
    groupsA.value = [{ id: "g", rect: { x: 10, y: 10, w: 40, h: 40 } }];
    pins.value = new Set(["a"]);
    links.value = new Set(["l2"]);
    expect(manual.plan.value.visibleCardIds.size).toBe(0);
    expect(manual.plan.value.pinnedCardIds.size).toBe(0);
    expect(manual.plan.value.visibleLinkIds.size).toBe(0);
    expect(manual.bufferedGroupIds.value.size).toBe(0);
    expect(automatic.plan.value.fullCardIds.size).toBe(0);
    expect(automatic.bufferedGroupIds.value.size).toBe(0);
    expect(() => manual.dispose()).not.toThrow();
    manualScope.stop();
  });
  it("scope 自动清理：scope.stop 与手动 dispose 一致地清空计划，后续依赖变化不再触发更新", () => {
    const view = ref<Viewport>({ scale: 0.6, x: 0, y: 0 });
    const scope = effectScope();
    let api!: ReturnType<typeof useBoardRenderPlan>;
    scope.run(() => { api = useBoardRenderPlan({ boardId: () => "b1", cards: () => cards, view: () => view.value, viewportSize: () => ({ w: 900, h: 600 }) }); });
    const before = api.plan.value;
    expect(before.visibleCardIds.has("a")).toBe(true);
    scope.stop();
    expect(api.plan.value).not.toBe(before);
    expect(api.plan.value.visibleCardIds.size).toBe(0);
    expect(api.plan.value.bufferedCardIds.size).toBe(0);
    expect(api.plan.value.fullCardIds.size).toBe(0);
    expect(api.bufferedGroupIds.value.size).toBe(0);
    // 旧快照不被清空动作回写；它只是调用方已持有的不可变历史。
    expect(before.visibleCardIds.has("a")).toBe(true);
    view.value = { scale: 0.1, x: 0, y: 0 };
    expect(api.plan.value.visibleCardIds.size).toBe(0);
    expect(api.plan.value.lightweightCardIds.size).toBe(0);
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

type FakeHandler = (...a: unknown[]) => void;

function fakeWindow() {
  const listeners = new Map<string, Set<FakeHandler>>();
  const add = (type: string, fn: FakeHandler) => { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type)!.add(fn); };
  const remove = (type: string, fn: FakeHandler) => { listeners.get(type)?.delete(fn); };
  // R4-5：真实 EventTarget 在分发开始时对监听器取快照；模拟事件也必须快照分发。
  // 旧夹具用 live Set.forEach 直接遍历，回调里移除旧监听并新增监听会让遍历无限扩张，最终耗尽 worker 堆。
  const emit = (type: string) => { for (const fn of Array.from(listeners.get(type) ?? [])) fn(); };
  // R4-5：DPR 变化时生产代码 detach 旧查询并 attach 新 DPR 查询；真实 MediaQueryList 的监听器属于各自查询对象，
  // 不同查询不共享 Set。旧夹具让所有查询共用同一个 mqListeners Set，不符合真实对象身份。
  let mqDispatches = 0;
  interface FakeMediaQuery {
    query: string;
    matches: boolean;
    listeners: Set<FakeHandler>;
    addEventListener: (_t: string, fn: FakeHandler) => void;
    removeEventListener: (_t: string, fn: FakeHandler) => void;
    addListener: (fn: FakeHandler) => void;
    removeListener: (fn: FakeHandler) => void;
    emit: () => void;
  }
  const queries: FakeMediaQuery[] = [];
  const createQuery = (query: string): FakeMediaQuery => {
    const q: FakeMediaQuery = {
      query,
      matches: false,
      listeners: new Set<FakeHandler>(),
      addEventListener: (_t, fn) => { q.listeners.add(fn); },
      removeEventListener: (_t, fn) => { q.listeners.delete(fn); },
      addListener: (fn) => { q.listeners.add(fn); },
      removeListener: (fn) => { q.listeners.delete(fn); },
      emit: () => { mqDispatches += 1; for (const fn of Array.from(q.listeners)) fn(); },
    };
    queries.push(q);
    return q;
  };
  const win: Record<string, unknown> = {
    addEventListener: add,
    removeEventListener: remove,
    matchMedia: vi.fn((query: string) => createQuery(query)),
    visualViewport: { addEventListener: add, removeEventListener: remove },
    innerWidth: 1280, innerHeight: 720, devicePixelRatio: 1,
  };
  return { win: win as unknown as Window, listeners, add, remove, emit, queries, get mqDispatches() { return mqDispatches; } };
}

function fakeDocument() {
  const listeners = new Map<string, Set<FakeHandler>>();
  const add = (type: string, fn: FakeHandler) => { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type)!.add(fn); };
  const remove = (type: string, fn: FakeHandler) => { listeners.get(type)?.delete(fn); };
  const doc: Record<string, unknown> = { addEventListener: add, removeEventListener: remove, visibilityState: "visible", hidden: false };
  const emit = (type: string) => { for (const fn of Array.from(listeners.get(type) ?? [])) fn(); };
  return { doc: doc as unknown as Document, listeners, add, remove, emit };
}

function fakeRaf() {
  let next = 1; const tasks = new Map<number, FrameRequestCallback>();
  const raf = vi.fn((cb: FrameRequestCallback) => { const id = next++; tasks.set(id, cb); return id; });
  const caf = vi.fn((id: number) => { tasks.delete(id); });
  return { raf, caf, tasks, get pending() { return tasks.size; }, flush(ts = 16) { const entries = [...tasks.entries()]; tasks.clear(); for (const [, cb] of entries) cb(ts); } };
}

/** R4-4：用真实 div + 属性定义模拟尺寸，替代普通对象被 Vue 响应式代理后身份变化。 */
function makeRealBoardElement() {
  const el = document.createElement("div");
  let width = 800;
  let height = 500;
  let bounds = { left: 12, top: 34, width: 800, height: 500 };
  const rectSpy = vi.fn(() => ({ ...bounds } as DOMRect));
  Object.defineProperty(el, "clientWidth", { configurable: true, get: () => width });
  Object.defineProperty(el, "clientHeight", { configurable: true, get: () => height });
  el.getBoundingClientRect = rectSpy;
  document.body.appendChild(el);
  return {
    el,
    get rectSpy() { return rectSpy; },
    setWidth(w: number, h: number) { width = w; height = h; },
    setBounds(next: { left: number; top: number; width: number; height: number }) { bounds = next; },
    cleanup() { el.remove(); },
  };
}

describe("E: useBoardViewportSize 缓存、rAF 合并、清理", () => {
  function setup() {
    const fake = makeRealBoardElement();
    const el = fake.el;
    // 保持 ref 自动解包（ref），但元素是真实 DOM 节点，因此不需要 shallowRef 也不会变成普通对象代理。
    const elRef = ref<HTMLElement | null>(el);
    const w = fakeWindow(); const d = fakeDocument(); const r = fakeRaf();
    FakeResizeObserver.instances = [];
    const scope = effectScope();
    let api!: ReturnType<typeof useBoardViewportSize>;
    scope.run(() => { api = useBoardViewportSize(elRef, { window: w.win, document: d.doc, ResizeObserver: FakeResizeObserver as unknown as typeof ResizeObserver, requestAnimationFrame: r.raf as unknown as typeof requestAnimationFrame, cancelAnimationFrame: r.caf as unknown as typeof cancelAnimationFrame }); });
    return { el, elRef, w, d, r, scope, api, fake, get api2() { return api; } };
  }

  it("初次挂载量一次并缓存 size/rect；ResizeObserver 与 window resize 走 rAF 合并，只量一次", () => {
    const h = setup();
    h.r.flush();
    expect(h.api.size.value).toEqual({ w: 800, h: 500 });
    expect(h.api.rect.value).toEqual({ left: 12, top: 34, width: 800, height: 500 });
    expect(h.fake.rectSpy).toHaveBeenCalledTimes(1);
    expect(h.el instanceof HTMLElement).toBe(true);
    const ro = FakeResizeObserver.instances[0];
    // 真实目标元素被观察，且就是被 ref 持有的那个 DOM 节点（不是响应式代理）。
    expect(ro.observed).toContain(h.el);
    expect(ro.observed[0]).toBe(h.el);
    // 改变尺寸并触发多个事件：同一帧只量一次
    h.fake.setWidth(900, 600);
    h.fake.setBounds({ left: 20, top: 40, width: 900, height: 600 });
    h.fake.rectSpy.mockClear();
    ro.trigger();
    // 快照分发：同一个事件被重复派发不会重入或重复排队。
    h.w.emit("resize");
    h.w.emit("resize");
    expect(h.r.raf).toHaveBeenCalledTimes(1);
    h.r.flush();
    expect(h.api.size.value).toEqual({ w: 900, h: 600 });
    expect(h.api.rect.value).toEqual({ left: 20, top: 40, width: 900, height: 600 });
    expect(h.fake.rectSpy).toHaveBeenCalledTimes(1);
    h.scope.stop();
    h.fake.cleanup();
  });

  it("visibilitychange 仅 visible 才排；DPR matchMedia change 排；element ref 变化排；滚轮事件不触发测量", async () => {
    const h = setup();
    h.r.flush();
    const before = h.fake.rectSpy.mock.calls.length;
    // wheel/scroll 事件不监听、不测量
    h.w.emit("wheel");
    h.w.emit("scroll");
    h.r.flush();
    expect(h.fake.rectSpy.mock.calls.length).toBe(before);
    // hidden 不排
    (h.d.doc as unknown as { visibilityState: string }).visibilityState = "hidden";
    h.d.emit("visibilitychange");
    expect(h.r.raf).toHaveBeenCalledTimes(0);
    (h.d.doc as unknown as { visibilityState: string }).visibilityState = "visible";
    h.d.emit("visibilitychange");
    expect(h.r.raf).toHaveBeenCalledTimes(1);
    h.r.flush();
    // DPR matchMedia change：旧查询的唯一监听触发后 detach 旧查询并 attach 新 DPR 查询，不无限重入。
    expect(h.w.queries).toHaveLength(1);
    expect(h.w.queries[0].query).toBe("(resolution: 1dppx)");
    expect(h.w.queries[0].listeners.size).toBe(1);
    (h.w.win as unknown as { devicePixelRatio: number }).devicePixelRatio = 1.5;
    h.w.queries[0].emit();
    expect(h.r.raf).toHaveBeenCalledTimes(2);
    h.r.flush();
    // 旧查询监听器清零，新查询只有 1 个监听；分发次数有限，不无限重复触发同一事件。
    expect(h.w.queries[0].listeners.size).toBe(0);
    expect(h.w.queries).toHaveLength(2);
    expect(h.w.queries[1].query).toBe("(resolution: 1.5dppx)");
    expect(h.w.queries[1].listeners.size).toBe(1);
    expect(h.w.mqDispatches).toBe(1);
    // element ref 变化：换成另一个真实 DOM 节点，观察目标一并切换且旧节点解除。
    const fake2 = makeRealBoardElement();
    fake2.setWidth(300, 200);
    fake2.setBounds({ left: 1, top: 2, width: 300, height: 200 });
    const ro = FakeResizeObserver.instances[0];
    h.elRef.value = fake2.el;
    await nextTick();
    h.r.flush();
    expect(h.api.size.value).toEqual({ w: 300, h: 200 });
    expect(h.api.rect.value).toEqual({ left: 1, top: 2, width: 300, height: 200 });
    expect(FakeResizeObserver.instances).toHaveLength(2);
    expect(FakeResizeObserver.instances[1].observed).toContain(fake2.el);
    expect(ro.disconnected).toBe(1);
    h.scope.stop();
    fake2.cleanup();
    h.fake.cleanup();
  });

  it("refresh 同步重测；scheduleMeasure 合并；dispose 幂等并清理 listeners/Observer/rAF", () => {
    const h = setup();
    h.r.flush();
    h.fake.setWidth(777, 500);
    h.api.refresh();
    expect(h.api.size.value.w).toBe(777);
    const calls = h.fake.rectSpy.mock.calls.length;
    h.api.scheduleMeasure(); h.api.scheduleMeasure();
    expect(h.r.raf).toHaveBeenCalledTimes(1);
    h.r.flush();
    expect(h.fake.rectSpy.mock.calls.length).toBe(calls + 1);
    const ro = FakeResizeObserver.instances[0];
    h.api.dispose();
    expect(() => h.api.dispose()).not.toThrow();
    expect(ro.disconnected).toBe(1);
    expect(h.w.listeners.get("resize")?.size ?? 0).toBe(0);
    expect(h.d.listeners.get("visibilitychange")?.size ?? 0).toBe(0);
    expect(h.w.queries.every((q) => q.listeners.size === 0)).toBe(true);
    // dispose 后事件不再排 rAF，且不存在的待执行帧：dispose 前无未取消 rAF。
    expect(h.r.pending).toBe(0);
    const n = h.r.raf.mock.calls.length;
    h.api.scheduleMeasure();
    h.w.emit("resize");
    h.d.emit("visibilitychange");
    h.w.queries[0].emit();
    expect(h.r.raf.mock.calls.length).toBe(n);
    h.scope.stop();
    h.fake.cleanup();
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

  it("R4-5：连续 DPR 变化只保留一个有效 listener，不累积，dispose 后清零且没有未取消 rAF", () => {
    const h = setup();
    const win = h.w.win as unknown as { devicePixelRatio: number };
    h.r.flush();
    expect(h.w.queries).toHaveLength(1);
    expect(h.w.queries[0].listeners.size).toBe(1);
    // 连续 6 次 DPR 变化，每次都触发旧查询的唯一监听：每步只新增 1 个查询，旧查询被打断清理。
    for (const dpr of [1.25, 1.5, 1.75, 2, 1.25, 1]) {
      win.devicePixelRatio = dpr;
      const current = h.w.queries[h.w.queries.length - 1];
      expect(current.listeners.size).toBe(1);
      const beforeRaf = h.r.raf.mock.calls.length;
      current.emit();
      expect(current.listeners.size).toBe(0);
      expect(h.r.raf.mock.calls.length).toBe(beforeRaf + 1);
      // 排队的 rAF 在同一帧只执行一次；重复通知不会叠加未执行帧。
      expect(h.r.pending).toBe(1);
      h.r.flush();
      // 新查询仍只有一个监听器，累计查询数 = 1 + 变化次数，无监听累积。
      expect(h.w.queries).toHaveLength(h.w.queries.length);
    }
    expect(h.w.queries).toHaveLength(7);
    expect(h.w.queries.filter((q) => q.listeners.size > 0)).toHaveLength(1);
    expect(h.w.queries[h.w.queries.length - 1].listeners.size).toBe(1);
    expect(h.w.mqDispatches).toBe(6);
    // 现在留一个未执行的 rAF（模拟一次 window resize），dispose 必须取消它并清理所有查询。
    h.w.emit("resize");
    expect(h.r.pending).toBe(1);
    h.api.dispose();
    expect(h.r.pending).toBe(0);
    expect(h.r.caf).toHaveBeenCalledTimes(1);
    expect(h.w.queries.every((q) => q.listeners.size === 0)).toBe(true);
    expect(h.w.listeners.get("resize")?.size ?? 0).toBe(0);
    // 取消后的迟到帧/迟到事件不触发测量、不产生新 rAF。
    const rafCalls = h.r.raf.mock.calls.length;
    h.w.emit("resize");
    h.w.queries[0].emit();
    expect(h.r.raf.mock.calls.length).toBe(rafCalls);
    h.scope.stop();
    h.fake.cleanup();
  });
});
