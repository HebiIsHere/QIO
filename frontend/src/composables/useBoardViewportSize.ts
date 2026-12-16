/**
 * 画布视口尺寸缓存：集中读取 clientWidth/clientHeight 与 getBoundingClientRect 一次，
 * 滚动缩放热路径只读 shallowRef 缓存，不再触发布局。尺寸/位置变化由
 * ResizeObserver、window / visualViewport resize、DPR matchMedia change、
 * visibilitychange(visible) 和 element ref 变化触发，并经 rAF 合并。
 */
import { getCurrentInstance, getCurrentScope, onBeforeUnmount, onScopeDispose, shallowRef, watch, type Ref, type ShallowRef } from "vue";
import type { ViewSize } from "../interactive/viewport";

export interface ViewportRectCache {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface UseBoardViewportSizeOptions {
  window?: Window;
  document?: Document;
  ResizeObserver?: typeof ResizeObserver;
  requestAnimationFrame?: typeof requestAnimationFrame;
  cancelAnimationFrame?: typeof cancelAnimationFrame;
}

export interface BoardViewportSize {
  size: Readonly<ShallowRef<ViewSize>>;
  rect: Readonly<ShallowRef<ViewportRectCache>>;
  refresh(): void;
  scheduleMeasure(): void;
  dispose(): void;
}

const ZERO_RECT: ViewportRectCache = { left: 0, top: 0, width: 0, height: 0 };

function finite(value: unknown, fallback = 0): number {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : fallback;
}

function hasOwn(object: object | undefined, key: string): boolean {
  return !!object && Object.prototype.hasOwnProperty.call(object, key);
}

interface PendingFrame {
  id: number | null;
  done: boolean;
}

interface ListenerRecord {
  target: EventTarget;
  type: string;
  handler: EventListener;
}

export function useBoardViewportSize(
  element: Readonly<Ref<HTMLElement | null>>,
  options: UseBoardViewportSizeOptions = {},
): BoardViewportSize {
  const win: Window | undefined =
    options.window ?? (typeof window !== "undefined" ? window : undefined);
  const doc: Document | undefined =
    options.document ?? win?.document ?? (typeof document !== "undefined" ? document : undefined);

  // 真实 window 的 rAF 依赖 this，不能摘成裸函数调用；注入值原样使用。
  const requestFrame: typeof requestAnimationFrame | undefined = hasOwn(options, "requestAnimationFrame")
    ? options.requestAnimationFrame
    : typeof win?.requestAnimationFrame === "function"
      ? (callback: FrameRequestCallback): number => win!.requestAnimationFrame(callback)
      : typeof requestAnimationFrame !== "undefined" ? requestAnimationFrame : undefined;
  const cancelFrame: typeof cancelAnimationFrame | undefined = hasOwn(options, "cancelAnimationFrame")
    ? options.cancelAnimationFrame
    : typeof win?.cancelAnimationFrame === "function"
      ? (id: number): void => win!.cancelAnimationFrame(id)
      : typeof cancelAnimationFrame !== "undefined" ? cancelAnimationFrame : undefined;
  const ResizeObserverCtor: typeof ResizeObserver | undefined = hasOwn(options, "ResizeObserver")
    ? options.ResizeObserver
    : (win as unknown as { ResizeObserver?: typeof ResizeObserver } | undefined)?.ResizeObserver ?? (typeof ResizeObserver !== "undefined" ? ResizeObserver : undefined);

  const size = shallowRef<ViewSize>({ w: 0, h: 0 });
  const rect = shallowRef<ViewportRectCache>({ ...ZERO_RECT });

  let disposed = false;
  let pendingFrame: PendingFrame | null = null;
  let observer: ResizeObserver | null = null;
  let observedElement: HTMLElement | null = null;
  const listeners: ListenerRecord[] = [];
  let watchHandle: { stop(): void } | null = null;
  let dprQuery: MediaQueryList | null = null;
  let dprListener: (() => void) | null = null;

  function setCached(nextSize: ViewSize, nextRect: ViewportRectCache): void {
    const prevSize = size.value;
    if (prevSize.w !== nextSize.w || prevSize.h !== nextSize.h) {
      size.value = { w: nextSize.w, h: nextSize.h };
    }
    const prevRect = rect.value;
    if (
      prevRect.left !== nextRect.left || prevRect.top !== nextRect.top ||
      prevRect.width !== nextRect.width || prevRect.height !== nextRect.height
    ) {
      rect.value = { left: nextRect.left, top: nextRect.top, width: nextRect.width, height: nextRect.height };
    }
  }

  function clearPendingFrame(): void {
    const frame = pendingFrame;
    pendingFrame = null;
    if (frame) frame.done = true;
    if (frame && frame.id !== null && cancelFrame) {
      try { cancelFrame(frame.id); } catch { /* 取消失败不影响缓存刷新 */ }
    }
  }

  /** 只在这里读取 DOM：每项各一次；量不到（未挂载）就返回 0 缓存。 */
  function measureNow(): void {
    if (disposed) return;
    const el = element.value;
    if (!el) {
      setCached({ w: 0, h: 0 }, ZERO_RECT);
      return;
    }
    const w = Math.max(0, finite(el.clientWidth, 0));
    const h = Math.max(0, finite(el.clientHeight, 0));
    let bounds: DOMRect | { left?: number; top?: number; width?: number; height?: number } | null = null;
    try { bounds = el.getBoundingClientRect(); } catch { bounds = null; }
    setCached(
      { w, h },
      {
        left: finite(bounds?.left, 0),
        top: finite(bounds?.top, 0),
        width: finite(bounds?.width, 0),
        height: finite(bounds?.height, 0),
      },
    );
  }

  /** 同步测量并丢弃已排队的帧（手动刷新不产生重复量测）。 */
  function refresh(): void {
    if (disposed) return;
    clearPendingFrame();
    measureNow();
  }

  /** rAF 合并：多个通知只产生一次 DOM 读取。 */
  function scheduleMeasure(): void {
    if (disposed || pendingFrame) return;
    const frame: PendingFrame = { id: null, done: false };
    pendingFrame = frame;
    const run = (): void => {
      if (disposed || frame.done || pendingFrame !== frame) return; // 迟到 / 已取消 / 已 dispose
      frame.done = true;
      pendingFrame = null;
      measureNow();
    };
    if (!requestFrame) {
      run();
      return;
    }
    try {
      const id = requestFrame(run);
      if (!frame.done) frame.id = id;
    } catch {
      run();
    }
  }

  const onWindowResize = (): void => scheduleMeasure();
  const onVisualViewportResize = (): void => scheduleMeasure();
  const onVisibilityChange = (): void => {
    // 切到后台期间不耗测量；只有重新可见才安排一帧。
    if (disposed) return;
    const state = doc?.visibilityState;
    if (state === "visible" || (state === undefined && doc?.hidden === false)) scheduleMeasure();
  };

  function removeListener(record: ListenerRecord): void {
    try { record.target.removeEventListener(record.type, record.handler); } catch { /* ignore */ }
  }

  function addListener(target: EventTarget | null | undefined, type: string, handler: EventListener): void {
    if (!target || typeof target.addEventListener !== "function") return;
    target.addEventListener(type, handler);
    listeners.push({ target, type, handler });
  }

  function detachDpr(): void {
    if (dprQuery && dprListener) {
      if (typeof dprQuery.removeEventListener === "function") {
        try { dprQuery.removeEventListener("change", dprListener); } catch { /* ignore */ }
      } else if (typeof dprQuery.removeListener === "function") {
        try { dprQuery.removeListener(dprListener); } catch { /* ignore */ }
      }
    }
    dprQuery = null;
    dprListener = null;
  }

  function attachDpr(): void {
    detachDpr();
    if (disposed || typeof win?.matchMedia !== "function") return;
    let query: MediaQueryList | null = null;
    try {
      const rawDpr = Number(win.devicePixelRatio);
      const dpr = Number.isFinite(rawDpr) && rawDpr > 0 ? rawDpr : 1;
      query = win.matchMedia(`(resolution: ${dpr}dppx)`);
    } catch {
      query = null;
    }
    if (!query) return;
    const listener = (): void => {
      if (disposed) return;
      scheduleMeasure();
      // 旧 DPR 的 resolution query 通常不会再次 change；按当前 DPR 重新挂监听。
      attachDpr();
    };
    if (typeof query.addEventListener === "function") query.addEventListener("change", listener);
    else if (typeof query.addListener === "function") query.addListener(listener);
    else return;
    dprQuery = query;
    dprListener = listener;
  }

  function attachGlobalListeners(): void {
    if (disposed) return;
    addListener(win, "resize", onWindowResize);
    addListener(win?.visualViewport ?? null, "resize", onVisualViewportResize);
    addListener(doc, "visibilitychange", onVisibilityChange);
    attachDpr();
  }

  function detachGlobalListeners(): void {
    for (const record of listeners.splice(0)) removeListener(record);
    detachDpr();
  }

  function disconnectObserver(): void {
    const current = observer;
    observer = null;
    if (current) {
      try { current.disconnect(); } catch { /* ignore */ }
    }
  }

  function connectObserver(el: HTMLElement | null): void {
    if (observedElement === el) return;
    disconnectObserver();
    observedElement = el;
    if (!el || !ResizeObserverCtor) return;
    try {
      const next = new ResizeObserverCtor(() => scheduleMeasure());
      observer = next;
      next.observe(el);
    } catch {
      disconnectObserver();
    }
  }

  attachGlobalListeners();

  // 监听必须在 attachGlobalListeners 之后、watch 返回的真实 stop 保存下来供 dispose 调用。
  const stopElementWatch = watch(
    element,
    (el) => {
      if (disposed) return;
      const previous = observedElement;
      connectObserver(el ?? null);
      if (!el) {
        // 元素离开：缓存回到 0，不让下一位读者拿到旧尺寸。
        refresh();
      } else if (previous === null) {
        // 初次挂载 / 元素重新可用：立即量一次，首帧即可直接使用。
        refresh();
      } else if (previous !== el) {
        // 在已有元素之间换 ref：用 rAF 合并，避免换牌期间重复测量。
        scheduleMeasure();
      }
    },
    { immediate: true, flush: "sync" },
  );

  function stopElementWatchSafe(): void {
    try { stopElementWatch(); } catch { /* ignore */ }
  }

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    clearPendingFrame();
    stopElementWatchSafe();
    disconnectObserver();
    observedElement = null;
    detachGlobalListeners();
  }

  if (getCurrentScope()) onScopeDispose(dispose);
  if (getCurrentInstance()) onBeforeUnmount(dispose);

  return {
    size: size as Readonly<ShallowRef<ViewSize>>,
    rect: rect as Readonly<ShallowRef<ViewportRectCache>>,
    refresh,
    scheduleMeasure,
    dispose,
  };
}