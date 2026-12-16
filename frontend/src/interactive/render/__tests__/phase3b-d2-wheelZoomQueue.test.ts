import { describe, expect, it, vi } from "vitest";
import { createWheelZoomQueue, wheelZoomQueueFactor } from "../wheelZoomQueue";
import { zoomAt, wheelZoomFactor, type DOMRectLike, type Viewport } from "../../viewport";

interface Frame { id: number; run: () => void; cancelled: boolean }

function setup(initial: Viewport = { scale: 1, x: 30, y: -20 }) {
  let view = initial;
  const rect: DOMRectLike = { left: 100, top: 50 };
  let minScale = 0.25;
  let nextId = 0;
  const frames: Frame[] = [];
  const scheduled: number[] = [];
  const cancelled: number[] = [];
  const setView = vi.fn((next: Viewport) => { view = next; });
  const schedule = vi.fn((run: () => void) => {
    const id = ++nextId * 10;
    frames.push({ id, run, cancelled: false });
    scheduled.push(id);
    return id;
  });
  const cancel = vi.fn((id: number) => {
    cancelled.push(id);
    const frame = frames.find((f) => f.id === id);
    if (frame) frame.cancelled = true;
  });
  const queue = createWheelZoomQueue({
    getView: () => view,
    setView,
    getRect: vi.fn(() => rect),
    getMinScale: () => minScale,
    sensitivity: 0.002,
    schedule,
    cancel,
  });
  const runNext = () => {
    let frame: Frame | undefined;
    while ((frame = frames.shift())) {
      if (!frame.cancelled) {
        frame.run();
        return;
      }
    }
    expect(frame).toBeDefined();
  };
  return { queue, getView: () => view, setView, schedule, cancel, scheduled, cancelled, frames, rect, runNext, setMinScale: (v: number) => { minScale = v; } };
}

describe("wheelZoomQueue", () => {
  it("enqueue never calls setView immediately, schedules exactly one frame and reports pending count", () => {
    const h = setup();
    h.queue.enqueue(120, { x: 140, y: 90 });
    expect(h.setView).not.toHaveBeenCalled();
    expect(h.schedule).toHaveBeenCalledTimes(1);
    expect(h.queue.pending()).toBe(1);
    h.queue.enqueue(-40, { x: 180, y: 110 });
    h.queue.enqueue(30, { x: 200, y: 60 });
    expect(h.setView).not.toHaveBeenCalled();
    expect(h.schedule).toHaveBeenCalledTimes(1);
    expect(h.queue.pending()).toBe(3);
  });

  it("applies each delta with exp(-delta*sensitivity), its own client anchor and minScale, then setView once", () => {
    const initial = { scale: 0.5, x: 12, y: -40 };
    const h = setup({ ...initial });
    const events = [
      { deltaY: 120, client: { x: 140, y: 90 } },
      { deltaY: -220, client: { x: 320, y: 260 } },
      { deltaY: 0, client: { x: 180, y: 130 } },
    ];
    for (const e of events) h.queue.enqueue(e.deltaY, e.client);
    let expected = { scale: 0.5, x: 12, y: -40 };
    for (const e of events) {
      const factor = Math.exp(-e.deltaY * 0.002);
      expect(factor).toBeCloseTo(wheelZoomFactor(e.deltaY, 0.002));
      expect(factor).toBeCloseTo(wheelZoomQueueFactor(e.deltaY, 0.002));
      expected = zoomAt(expected, factor, e.client, h.rect, 0.25);
    }
    h.runNext();
    expect(h.setView).toHaveBeenCalledTimes(1);
    expect(h.setView.mock.calls[0][0]).toEqual(expected);
    expect(h.getView()).not.toEqual({ scale: 0.5, x: 12, y: -40 });
    expect(h.queue.pending()).toBe(0);
    // 单笔输入的既定锚点语义：anchor 的板面点缩前后落在同一 client 坐标。
    const anchor = events[0].client;
    const beforeWorld = { x: (anchor.x - h.rect.left - initial.x) / initial.scale, y: (anchor.y - h.rect.top - initial.y) / initial.scale };
    const one = zoomAt(initial, Math.exp(-120 * 0.002), anchor, h.rect, 0.25);
    expect(one.x + beforeWorld.x * one.scale + h.rect.left).toBeCloseTo(anchor.x);
    expect(one.y + beforeWorld.y * one.scale + h.rect.top).toBeCloseTo(anchor.y);
    expect(h.queue.pending()).toBe(0);
  });

  it("respects getMinScale at the current view-all floor instead of hardcoding 0.25", () => {
    const h = setup({ scale: 0.05, x: 0, y: 0 });
    h.setMinScale(0.04);
    h.queue.enqueue(5000, { x: 110, y: 50 });
    h.queue.enqueue(5000, { x: 110, y: 50 });
    h.runNext();
    expect(h.setView).toHaveBeenCalledTimes(1);
    expect(h.getView().scale).toBeGreaterThanOrEqual(0.04);
    const manual = zoomAt(zoomAt({ scale: 0.05, x: 0, y: 0 }, Math.exp(-10), { x: 110, y: 50 }, h.rect, 0.04), Math.exp(-10), { x: 110, y: 50 }, h.rect, 0.04);
    expect(h.getView().scale).toBeCloseTo(manual.scale);
    expect(h.getView()).toEqual(manual);
  });

  it("flush synchronously applies accumulated inputs once and cancels the pending frame", () => {
    const h = setup();
    h.queue.enqueue(40, { x: 110, y: 70 });
    h.queue.enqueue(80, { x: 150, y: 90 });
    const scheduledId = h.scheduled[0];
    expect(h.queue.flush()).toBe(true);
    expect(h.setView).toHaveBeenCalledTimes(1);
    expect(h.cancel).toHaveBeenCalledTimes(1);
    expect(h.cancel).toHaveBeenCalledWith(scheduledId);
    expect(h.queue.pending()).toBe(0);
    // 已 flush：空 flush 不再写，迟到的原 rAF 也不写。
    expect(h.queue.flush()).toBe(false);
    expect(h.setView).toHaveBeenCalledTimes(1);
    for (const frame of h.frames) frame.run();
    expect(h.setView).toHaveBeenCalledTimes(1);
  });

  it("cancel drops queued inputs, cancels its rAF, and a stale frame callback does nothing", () => {
    const h = setup();
    h.queue.enqueue(100, { x: 110, y: 70 });
    const frame = h.frames[0];
    h.queue.cancel();
    expect(h.queue.pending()).toBe(0);
    expect(h.cancel).toHaveBeenCalledWith(frame.id);
    // 即使宿主仍调用已取消的 callback。
    frame.run();
    expect(h.setView).not.toHaveBeenCalled();
    expect(h.getView()).toEqual({ scale: 1, x: 30, y: -20 });
    // cancel 之后可以重新排下一帧，且旧帧再次迟到不会吞掉新输入。
    h.queue.enqueue(50, { x: 110, y: 70 });
    expect(h.schedule).toHaveBeenCalledTimes(2);
    expect(h.queue.pending()).toBe(1);
    frame.run();
    expect(h.setView).not.toHaveBeenCalled();
    h.runNext();
    expect(h.setView).toHaveBeenCalledTimes(1);
  });

  it("dispose is idempotent, drops pending inputs and cancels the scheduled frame", () => {
    const h = setup();
    h.queue.enqueue(100, { x: 110, y: 70 });
    const frame = h.frames[0];
    h.queue.dispose();
    h.queue.dispose();
    expect(h.cancel).toHaveBeenCalledTimes(1);
    expect(h.queue.pending()).toBe(0);
    frame.run();
    h.queue.enqueue(10, { x: 1, y: 1 });
    expect(h.schedule).toHaveBeenCalledTimes(1);
    expect(h.queue.flush()).toBe(false);
    h.queue.cancel();
    h.queue.dispose();
    expect(h.setView).not.toHaveBeenCalled();
    expect(h.cancel).toHaveBeenCalledTimes(1);
  });

  it("supports a schedule that invokes run synchronously", () => {
    let view = { scale: 1, x: 0, y: 0 };
    const setView = vi.fn((next: Viewport) => { view = next; });
    const cancel = vi.fn();
    const queue = createWheelZoomQueue({
      getView: () => view, setView, getRect: () => ({ left: 0, top: 0 }), getMinScale: () => 0.25,
      schedule: (run) => { run(); return 7; }, cancel,
    });
    queue.enqueue(10, { x: 5, y: 6 });
    expect(setView).toHaveBeenCalledTimes(1);
    expect(queue.pending()).toBe(0);
    queue.cancel();
    expect(cancel).not.toHaveBeenCalled();
    queue.enqueue(10, { x: 5, y: 6 });
    expect(setView).toHaveBeenCalledTimes(2);
  });

  it("uses default requestAnimationFrame/cancelAnimationFrame when not injected", () => {
    const rafSpy = vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((run) => {
      lastRun = run; return 4242;
    });
    const cafSpy = vi.spyOn(globalThis, "cancelAnimationFrame").mockImplementation(() => {});
    let lastRun: FrameRequestCallback | null = null;
    let view = { scale: 1, x: 0, y: 0 };
    const setView = vi.fn((next: Viewport) => { view = next; });
    const queue = createWheelZoomQueue({ getView: () => view, setView, getRect: () => ({ left: 0, top: 0 }), getMinScale: () => 0.25 });
    try {
      queue.enqueue(100, { x: 50, y: 50 });
      expect(rafSpy).toHaveBeenCalledTimes(1);
      expect(setView).not.toHaveBeenCalled();
      expect(lastRun).not.toBeNull();
      lastRun!(123);
      expect(setView).toHaveBeenCalledTimes(1);
      expect(setView.mock.calls[0][0].scale).toBeCloseTo(Math.exp(-100 * 0.0015));
      queue.enqueue(100, { x: 50, y: 50 });
      queue.cancel();
      expect(cafSpy).toHaveBeenCalledWith(4242);
    } finally {
      queue.dispose();
      rafSpy.mockRestore();
      cafSpy.mockRestore();
    }
  });
});