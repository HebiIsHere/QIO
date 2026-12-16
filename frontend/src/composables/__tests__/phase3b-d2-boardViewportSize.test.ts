import { afterEach, describe, expect, it, vi } from "vitest";
import { effectScope, nextTick, ref, type EffectScope } from "vue";
import { useBoardViewportSize, type UseBoardViewportSizeOptions, type ViewportRectCache } from "../useBoardViewportSize";
import type { ViewSize } from "../../interactive/viewport";

class FakeTarget {
  listeners = new Map<string, Set<EventListener>>();
  addEventListener = vi.fn((type: string, handler: EventListener) => {
    let set = this.listeners.get(type);
    if (!set) this.listeners.set(type, (set = new Set()));
    set.add(handler);
  });
  removeEventListener = vi.fn((type: string, handler: EventListener) => {
    this.listeners.get(type)?.delete(handler);
  });
  emit(type: string) {
    for (const handler of [...(this.listeners.get(type) ?? [])]) handler({ type } as Event);
  }
  count(type?: string): number {
    if (type) return this.listeners.get(type)?.size ?? 0;
    let total = 0;
    for (const set of this.listeners.values()) total += set.size;
    return total;
  }
}

class FakeMediaQuery {
  listeners = new Set<EventListener>();
  addEventListener = vi.fn((type: string, handler: EventListener) => { if (type === "change") this.listeners.add(handler); });
  removeEventListener = vi.fn((type: string, handler: EventListener) => { if (type === "change") this.listeners.delete(handler); });
  emitChange() { for (const handler of [...this.listeners]) handler({ type: "change" } as Event); }
}

interface FakeFrame { id: number; callback: FrameRequestCallback; cancelled: boolean }

function createHarness() {
  const windowTarget = new FakeTarget();
  const visualTarget = new FakeTarget();
  const docTarget = new FakeTarget();
  const doc = Object.assign(docTarget, { visibilityState: "visible", hidden: false });
  const visualViewport = Object.assign(visualTarget, { width: 800, height: 600, scale: 1 });
  const frames: FakeFrame[] = [];
  let nextId = 1;
  const observers: FakeResizeObserver[] = [];
  class FakeResizeObserver {
    observe = vi.fn((element: Element) => { void element; });
    unobserve = vi.fn();
    disconnect = vi.fn();
    constructor(public callback: ResizeObserverCallback) { observers.push(this); }
  }
  const queries: FakeMediaQuery[] = [];
  const mediaSpy = vi.fn((query: string) => {
    const mq = new FakeMediaQuery();
    (mq as unknown as { query: string }).query = query;
    queries.push(mq);
    return mq as unknown as MediaQueryList;
  });
  let dpr = 1;
  const win = Object.assign(windowTarget, {
    document: doc as unknown as Document,
    visualViewport: visualViewport as unknown as VisualViewport,
    matchMedia: mediaSpy,
    ResizeObserver: FakeResizeObserver as unknown as typeof ResizeObserver,
  });
  Object.defineProperty(win, "devicePixelRatio", { get: () => dpr, configurable: true });
  const requestAnimationFrame = vi.fn((callback: FrameRequestCallback) => {
    const frame = { id: nextId++, callback, cancelled: false };
    frames.push(frame);
    return frame.id;
  });
  const cancelAnimationFrame = vi.fn((id: number) => {
    const frame = frames.find((f) => f.id === id);
    if (frame) frame.cancelled = true;
  });
  const options: UseBoardViewportSizeOptions = {
    window: win as unknown as Window,
    document: doc as unknown as Document,
    ResizeObserver: FakeResizeObserver as unknown as typeof ResizeObserver,
    requestAnimationFrame,
    cancelAnimationFrame,
  };
  const setDpr = (value: number) => { dpr = value; };
  const runNextFrame = () => {
    let frame: FakeFrame | undefined;
    while ((frame = frames.shift())) {
      if (!frame.cancelled) { frame.callback(16); return frame; }
    }
    throw new Error("no pending frame");
  };
  return { win, windowTarget, visualTarget, visualViewport, doc, docTarget, frames, observers, queries, mediaSpy, requestAnimationFrame, cancelAnimationFrame, options, setDpr, runNextFrame };
}

function createFakeElement(initial: { clientWidth: number; clientHeight: number; left: number; top: number; width: number; height: number }) {
  let widthCss = initial.clientWidth;
  let heightCss = initial.clientHeight;
  let bounds = { left: initial.left, top: initial.top, width: initial.width, height: initial.height };
  const reads = { clientWidth: 0, clientHeight: 0, rect: 0 };
  const el = {
    get clientWidth() { reads.clientWidth++; return widthCss; },
    get clientHeight() { reads.clientHeight++; return heightCss; },
    getBoundingClientRect: vi.fn(() => { reads.rect++; return { ...bounds } as DOMRect; }),
  };
  return {
    el: el as unknown as HTMLElement,
    reads,
    setSize(w: number, h: number) { widthCss = w; heightCss = h; },
    setBounds(next: typeof bounds) { bounds = next; },
    resetReads() { reads.clientWidth = 0; reads.clientHeight = 0; reads.rect = 0; },
  };
}

const scopes: EffectScope[] = [];
function inScope<T>(fn: () => T): { value: T; scope: EffectScope } {
  const scope = effectScope();
  scopes.push(scope);
  const value = scope.run(fn)!;
  expect(value).toBeDefined();
  return { value: value as T, scope };
}

afterEach(() => {
  for (const scope of scopes.splice(0)) scope.stop();
});

describe("useBoardViewportSize", () => {
  it("measures immediately when the element is available and caches size and rect separately", () => {
    const h = createHarness();
    const fake = createFakeElement({ clientWidth: 800, clientHeight: 600, left: 120, top: 48, width: 800, height: 600 });
    const element = ref<HTMLElement | null>(fake.el);
    const { value: api } = inScope(() => useBoardViewportSize(element, h.options));
    expect(api.size.value).toEqual({ w: 800, h: 600 });
    expect(api.rect.value).toEqual({ left: 120, top: 48, width: 800, height: 600 });
    expect(fake.reads).toEqual({ clientWidth: 1, clientHeight: 1, rect: 1 });
    expect(h.requestAnimationFrame).not.toHaveBeenCalled();
    expect(h.observers).toHaveLength(1);
    expect(h.observers[0].observe).toHaveBeenCalledWith(fake.el);
  });

  it("starts at zero when the ref is null then refreshes immediately once the element appears", () => {
    const h = createHarness();
    const fake = createFakeElement({ clientWidth: 640, clientHeight: 480, left: 10, top: 20, width: 650, height: 500 });
    const element = ref<HTMLElement | null>(null);
    const { value: api } = inScope(() => useBoardViewportSize(element, h.options));
    expect(api.size.value).toEqual({ w: 0, h: 0 });
    expect(api.rect.value).toEqual({ left: 0, top: 0, width: 0, height: 0 });
    expect(h.observers).toHaveLength(0);
    element.value = fake.el;
    expect(api.size.value).toEqual({ w: 640, h: 480 });
    expect(api.rect.value).toEqual({ left: 10, top: 20, width: 650, height: 500 });
    expect(fake.reads).toEqual({ clientWidth: 1, clientHeight: 1, rect: 1 });
    expect(h.observers).toHaveLength(1);
    element.value = null;
    expect(api.size.value).toEqual({ w: 0, h: 0 });
    expect(h.observers[0].disconnect).toHaveBeenCalledTimes(1);
  });

  it("coalesces RO, window resize, visualViewport resize and visibility-visible into one rAF measurement", () => {
    const h = createHarness();
    const fake = createFakeElement({ clientWidth: 800, clientHeight: 600, left: 0, top: 0, width: 800, height: 600 });
    const element = ref<HTMLElement | null>(fake.el);
    const { value: api } = inScope(() => useBoardViewportSize(element, h.options));
    fake.resetReads();
    const ro = h.observers[0];
    ro.callback([], ro as unknown as ResizeObserver);
    h.windowTarget.emit("resize");
    h.visualTarget.emit("resize");
    h.windowTarget.emit("resize");
    expect(h.requestAnimationFrame).toHaveBeenCalledTimes(1);
    expect(fake.reads).toEqual({ clientWidth: 0, clientHeight: 0, rect: 0 });
    expect(api.size.value).toEqual({ w: 800, h: 600 });
    fake.setSize(900, 500);
    fake.setBounds({ left: 30, top: 40, width: 900, height: 500 });
    h.runNextFrame();
    expect(fake.reads).toEqual({ clientWidth: 1, clientHeight: 1, rect: 1 });
    expect(api.size.value).toEqual({ w: 900, h: 500 });
    expect(api.rect.value).toEqual({ left: 30, top: 40, width: 900, height: 500 });
  });

  it("does not reschedule on hidden visibility, schedules on visible, and keeps cached refs unread during hot path", () => {
    const h = createHarness();
    const fake = createFakeElement({ clientWidth: 100, clientHeight: 80, left: 3, top: 4, width: 100, height: 80 });
    const element = ref<HTMLElement | null>(fake.el);
    const { value: api } = inScope(() => useBoardViewportSize(element, h.options));
    fake.resetReads();
    h.doc.visibilityState = "hidden"; h.doc.hidden = true;
    h.docTarget.emit("visibilitychange");
    expect(h.requestAnimationFrame).not.toHaveBeenCalled();
    // 模拟滚轮视为只读缓存：没有 DOM 读、也没有新的测量任务。
    const sizeSnap = api.size.value; const rectSnap = api.rect.value;
    for (let i = 0; i < 100; i++) { void api.size.value.w; void api.rect.value.left; }
    expect(sizeSnap).toBe(api.size.value);
    expect(rectSnap).toBe(api.rect.value);
    expect(fake.reads).toEqual({ clientWidth: 0, clientHeight: 0, rect: 0 });
    expect(h.requestAnimationFrame).not.toHaveBeenCalled();
    h.doc.visibilityState = "visible"; h.doc.hidden = false;
    h.docTarget.emit("visibilitychange");
    expect(h.requestAnimationFrame).toHaveBeenCalledTimes(1);
    fake.setSize(222, 111);
    h.runNextFrame();
    expect(api.size.value).toEqual({ w: 222, h: 111 });
    expect(fake.reads).toEqual({ clientWidth: 1, clientHeight: 1, rect: 1 });
  });

  it("re-subscribes DPR matchMedia on change and measures with the new query", () => {
    const h = createHarness();
    const fake = createFakeElement({ clientWidth: 10, clientHeight: 10, left: 0, top: 0, width: 10, height: 10 });
    const element = ref<HTMLElement | null>(fake.el);
    const { value: api } = inScope(() => useBoardViewportSize(element, h.options));
    expect(h.mediaSpy).toHaveBeenCalledWith("(resolution: 1dppx)");
    expect(h.queries).toHaveLength(1);
    fake.resetReads();
    h.setDpr(1.5);
    fake.setSize(20, 30);
    h.queries[0].emitChange();
    expect(h.queries[0].listeners.size).toBe(0);
    expect(h.mediaSpy).toHaveBeenLastCalledWith("(resolution: 1.5dppx)");
    expect(h.queries).toHaveLength(2);
    expect(h.requestAnimationFrame).toHaveBeenCalledTimes(1);
    h.runNextFrame();
    expect(api.size.value).toEqual({ w: 20, h: 30 });
    expect(fake.reads).toEqual({ clientWidth: 1, clientHeight: 1, rect: 1 });
  });

  it("flush: refresh reads once and discards a queued frame so it cannot apply late", () => {
    const h = createHarness();
    const fake = createFakeElement({ clientWidth: 1, clientHeight: 2, left: 0, top: 0, width: 1, height: 2 });
    const element = ref<HTMLElement | null>(fake.el);
    const { value: api } = inScope(() => useBoardViewportSize(element, h.options));
    fake.resetReads();
    h.windowTarget.emit("resize");
    const frame = h.frames[0];
    fake.setSize(50, 60);
    api.refresh();
    expect(fake.reads).toEqual({ clientWidth: 1, clientHeight: 1, rect: 1 });
    expect(api.size.value).toEqual({ w: 50, h: 60 });
    expect(h.cancelAnimationFrame).toHaveBeenCalledWith(frame.id);
    fake.setSize(999, 999);
    frame.callback(32); // 即便宿主仍然调用已取消的回调
    expect(api.size.value).toEqual({ w: 50, h: 60 });
    expect(fake.reads).toEqual({ clientWidth: 1, clientHeight: 1, rect: 1 });
  });

  it("dispose is idempotent and removes every listener, observer, rAF and scope watch", () => {
    const h = createHarness();
    const fake = createFakeElement({ clientWidth: 100, clientHeight: 100, left: 5, top: 6, width: 100, height: 100 });
    const element = ref<HTMLElement | null>(fake.el);
    const { value: api, scope } = inScope(() => useBoardViewportSize(element, h.options));
    h.windowTarget.emit("resize");
    const pending = h.frames[0];
    const ro = h.observers[0];
    fake.resetReads();
    api.dispose();
    api.dispose();
    scope.stop(); // onScopeDispose 的清理必须与手动 dispose 幂等。
    expect(h.cancelAnimationFrame).toHaveBeenCalledTimes(1);
    expect(ro.disconnect).toHaveBeenCalledTimes(1);
    expect(h.windowTarget.count()).toBe(0);
    expect(h.visualTarget.count()).toBe(0);
    expect(h.docTarget.count()).toBe(0);
    expect(h.queries.every((q) => q.listeners.size === 0)).toBe(true);
    // 迟到通知、元素变化、迟到 rAF 都不再测量。
    h.windowTarget.emit("resize");
    h.docTarget.emit("visibilitychange");
    element.value = null; element.value = fake.el;
    pending.callback(100);
    api.scheduleMeasure();
    api.refresh();
    expect(fake.reads).toEqual({ clientWidth: 0, clientHeight: 0, rect: 0 });
    expect(h.requestAnimationFrame).toHaveBeenCalledTimes(1);
    expect(h.observers).toHaveLength(1);
  });

  it("works without ResizeObserver: immediate measure plus window and visibility events", () => {
    const h = createHarness();
    const fake = createFakeElement({ clientWidth: 333, clientHeight: 222, left: "left", top: 0, width: 333, height: 222 } as never);
    // (重新构造数值正常的 left，上一条测试只关注可注入性。)
    fake.setBounds({ left: 11, top: 22, width: 333, height: 222 });
    const element = ref<HTMLElement | null>(fake.el);
    const options = { ...h.options, ResizeObserver: undefined };
    const { value: api, scope } = inScope(() => useBoardViewportSize(element, options));
    expect(api.size.value).toEqual({ w: 333, h: 222 });
    expect(h.observers).toHaveLength(0);
    fake.resetReads();
    h.windowTarget.emit("resize");
    fake.setSize(444, 111);
    h.runNextFrame();
    expect(api.size.value).toEqual({ w: 444, h: 111 });
    expect(fake.reads).toEqual({ clientWidth: 1, clientHeight: 1, rect: 1 });
    scope.stop();
    expect(h.windowTarget.count()).toBe(0);
    expect(h.visualTarget.count()).toBe(0);
    expect(h.docTarget.count()).toBe(0);
  });

  it("uses defaults when no options injected and returns 0 when never mounted", async () => {
    const scope = effectScope();
    scopes.push(scope);
    const element = ref<HTMLElement | null>(null);
    const api = scope.run(() => useBoardViewportSize(element))!;
    expect(api.size.value).toEqual({ w: 0, h: 0 });
    expect(api.rect.value).toEqual({ left: 0, top: 0, width: 0, height: 0 });
    const el = document.createElement("div");
    document.body.appendChild(el);
    Object.defineProperty(el, "clientWidth", { configurable: true, value: 321 });
    Object.defineProperty(el, "clientHeight", { configurable: true, value: 123 });
    el.getBoundingClientRect = () => ({ left: 7, top: 8, width: 321, height: 123 } as DOMRect);
    element.value = el;
    await nextTick();
    expect(api.size.value).toEqual({ w: 321, h: 123 });
    expect(api.rect.value).toEqual({ left: 7, top: 8, width: 321, height: 123 });
    scope.stop();
    el.remove();
    void (0 as unknown as ViewportRectCache); void (0 as unknown as ViewSize);
  });
});
