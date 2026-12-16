/**
 * 滚轮缩放输入队列：把一帧内的多个 wheel 事件串行累积到同一 view 上，
 * 本帧只调用一次 setView；每个事件仍用自己在那一点的锚点与 minScale 走 zoomAt。
 * 不读 DOM / window，rAF 与配置可注入。
 */
import { zoomAt, wheelZoomFactor, type DOMRectLike, type Viewport } from "../viewport";

export interface WheelZoomQueueOptions {
  getView: () => Viewport;
  setView: (next: Viewport) => void;
  getRect: () => DOMRectLike;
  getMinScale: () => number;
  sensitivity?: number;
  schedule?: (run: () => void) => number;
  cancel?: (id: number) => void;
}

export interface WheelZoomQueue {
  enqueue(deltaY: number, client: { x: number; y: number }): void;
  flush(): boolean;
  cancel(): void;
  dispose(): void;
  pending(): number;
}

interface QueuedWheelInput {
  deltaY: number;
  client: { x: number; y: number };
}

function defaultSchedule(run: () => void): number {
  if (typeof requestAnimationFrame === "function") return requestAnimationFrame(run);
  return setTimeout(run, 16) as unknown as number;
}

function defaultCancel(id: number): void {
  if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(id);
  else clearTimeout(id as unknown as ReturnType<typeof setTimeout>);
}

function finite(value: unknown, fallback: number): number {
  const n = typeof value === "number" ? value : Number(value);
  if (Number.isFinite(n)) return n;
  return fallback;
}

/** 由滚轮增量算缩放倍率（与 viewport.wheelZoomFactor 完全一致）。 */
export function wheelZoomQueueFactor(deltaY: number, sensitivity?: number): number {
  return wheelZoomFactor(finite(deltaY, 0), sensitivity);
}

interface ScheduledFrame {
  token: number;
  id: number | null;
}

export function createWheelZoomQueue(options: WheelZoomQueueOptions): WheelZoomQueue {
  const schedule = options.schedule ?? defaultSchedule;
  const cancel = options.cancel ?? defaultCancel;
  /** 当前已排队的帧身份；回调里持有自己的 token，迟到 / 已取消的帧对不上就忽略。 */
  let activeFrame: ScheduledFrame | null = null;
  let frameToken = 0;
  let disposed = false;
  let queued: QueuedWheelInput[] = [];

  function cancelFrame(): void {
    const frame = activeFrame;
    activeFrame = null;
    if (frame && frame.id !== null) {
      try { cancel(frame.id); } catch { /* 取消回调失败不影响队列清空 */ }
    }
  }

  /** 同步应用全部排队输入：每个输入基于上一步的 view 继续 zoomAt，最终只 setView 一次。 */
  function applyQueued(): boolean {
    if (queued.length === 0) return false;
    const inputs = queued;
    queued = [];
    let view = options.getView();
    // 同一帧内使用同一 rect / minScale；不透传任何 DOM。
    const rect = options.getRect();
    const minScale = options.getMinScale();
    for (const input of inputs) {
      const factor = wheelZoomFactor(input.deltaY, options.sensitivity);
      view = zoomAt(view, factor, input.client, rect, minScale);
    }
    options.setView(view);
    return true;
  }

  function makeFrame(): ScheduledFrame {
    const frame: ScheduledFrame = { token: ++frameToken, id: null };
    activeFrame = frame;
    const id = schedule(() => {
      if (disposed || activeFrame !== frame) return; // 迟到 / 已取消 / 已 dispose 的 rAF
      activeFrame = null;
      applyQueued();
    });
    // 注入的 schedule 可能同步调用回调：此时帧已经跑完，不再登记返回的 id。
    if (activeFrame === frame) frame.id = id;
    return frame;
  }

  return {
    enqueue(deltaY: number, client: { x: number; y: number }): void {
      if (disposed) return;
      queued.push({ deltaY: finite(deltaY, 0), client: { x: finite(client?.x, 0), y: finite(client?.y, 0) } });
      if (activeFrame === null) makeFrame();
    },
    flush(): boolean {
      if (disposed) return false;
      cancelFrame();
      return applyQueued();
    },
    cancel(): void {
      queued = [];
      cancelFrame();
    },
    dispose(): void {
      if (disposed) return;
      disposed = true;
      queued = [];
      cancelFrame();
    },
    pending(): number {
      return queued.length;
    },
  };
}
