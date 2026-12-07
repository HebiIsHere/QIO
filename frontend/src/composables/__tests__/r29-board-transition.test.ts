/**
 * R29-D 话题转场（三段几何 + 阶段调度 + 降级）。
 *
 * 只测纯几何与可注入端口的时间线：模型/WebGL 一律 fake。
 * 这里断言的是**数值中间态**（尺寸、中心、透明度、原点、圆角、缩放），
 * 不是 class 名；任何把主轨迹改回 linear 的改动都会在这里变红。
 */
import { describe, expect, it, vi } from "vitest";
import {
  BOARD_SWITCH_DURATIONS,
  easeInOutCubic,
  switchFrame,
  useBoardTopicTransition,
  type BoardSwitchLayout,
  type BoardSwitchRunLike,
  type BoardTransitionPlanet,
  type RectLike,
  type Point,
} from "../useBoardTopicTransition";

const SOURCE_RECT: RectLike = { left: 100, top: 100, width: 800, height: 600 };
const TARGET_RECT: RectLike = { left: 40, top: 80, width: 1120, height: 720 };
const SOURCE_POINT: Point = { x: 220, y: 260 };
const TARGET_POINT: Point = { x: 900, y: 420 };
const LAYOUT: BoardSwitchLayout = { sourceRect: SOURCE_RECT, targetRect: TARGET_RECT };

function run(operationId = "op-1", navVersion = 3): BoardSwitchRunLike {
  return {
    operationId,
    paramVersion: 2,
    turnId: "turn-1",
    fromTopicId: "topic-a",
    fromBoardId: "board-a",
    toTopicId: "topic-b",
    navVersion,
  };
}

interface Clock {
  readonly now: number;
  raf: (cb: (time: number) => void) => number;
  cancel: (handle: number) => void;
  step: (ms?: number) => void;
  setNow: (ms: number) => void;
  pending: () => number;
}

function makeClock(): Clock {
  let now = 0;
  let next = 0;
  const pending = new Map<number, (time: number) => void>();
  return {
    get now() {
      return now;
    },
    raf: (cb) => {
      const id = ++next;
      pending.set(id, cb);
      return id;
    },
    cancel: (id) => {
      pending.delete(id);
    },
    step: (ms = 16) => {
      now += ms;
      const batch = [...pending.values()];
      pending.clear();
      for (const cb of batch) cb(now);
    },
    setNow: (ms) => {
      now = ms;
    },
    pending: () => pending.size,
  };
}

async function advance(clock: Clock, ms: number, step = 16): Promise<void> {
  const target = clock.now + ms;
  while (clock.now < target) {
    clock.step(Math.min(step, target - clock.now));
    await flushMicrotasks(2);
  }
}

async function flushMicrotasks(times = 10): Promise<void> {
  for (let i = 0; i < times; i += 1) await Promise.resolve();
}

function makePort(overrides: Partial<BoardTransitionPlanet> = {}) {
  const points = new Map<string, { x: number; y: number; z: number }>([
    ["topic-a", { x: SOURCE_POINT.x, y: SOURCE_POINT.y, z: 0 }],
    ["topic-b", { x: TARGET_POINT.x, y: TARGET_POINT.y, z: 0 }],
  ]);
  const reveal: number[] = [];
  const port: BoardTransitionPlanet = {
    ready: vi.fn(async () => true),
    project: vi.fn((topicId: string) => points.get(topicId) ?? null),
    rotateTo: vi.fn(async (_topicId: string, _ms: number, onFrame?: (progress: number) => void) => {
      onFrame?.(0);
    }),
    setReveal: vi.fn((t: number) => {
      reveal.push(t);
    }),
    dispose: vi.fn(),
    ...overrides,
  };
  return { port, reveal };
}

function makeTransition(
  port: BoardTransitionPlanet,
  clock: Clock,
  extra: Partial<Parameters<typeof useBoardTopicTransition>[0]> = {},
) {
  return useBoardTopicTransition({
    planet: port,
    now: () => clock.now,
    raf: clock.raf,
    cancelRaf: clock.cancel,
    measure: () => LAYOUT,
    ...extra,
  });
}

describe("switchFrame 三段几何（纯函数）", () => {
  it("压缩段：尺寸/中心/easeInOutCubic 原点都是非线性中间值", () => {
    const frame = switchFrame("compressing", 0.25, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    const e = easeInOutCubic(0.25);
    expect(e).toBeCloseTo(0.0625, 6);
    // 中心：源板中心 (500,400) → 源话题点 (220,260)，按缓动走
    expect(frame.rect.left + frame.rect.width / 2).toBeCloseTo(500 + (220 - 500) * e, 5);
    expect(frame.rect.top + frame.rect.height / 2).toBeCloseTo(400 + (260 - 400) * e, 5);
    // 尺寸：源板 → 24px 收束点；线性中点会得到 606，缓动应是 751.5
    expect(frame.rect.width).toBeCloseTo(800 + (24 - 800) * e, 5);
    expect(frame.rect.width).not.toBeCloseTo(800 + (24 - 800) * 0.25, 3);
    expect(frame.rect.height).toBeCloseTo(600 + (24 - 600) * e, 5);
    // 原点从源板中心 → 源话题点（与当前中心同一缓动）
    expect(frame.origin.x).toBeCloseTo(500 + (220 - 500) * e, 5);
    expect(frame.origin.y).toBeCloseTo(400 + (260 - 400) * e, 5);
    // 圆角随进度、星球缩放随进度
    expect(frame.radius).toBeCloseTo(20 + (12 - 20) * e, 5);
    expect(frame.planetScale).toBeGreaterThan(0.72);
    expect(frame.planetScale).toBeLessThan(1);
    // 透明度：相互重叠分段（中点两边都可见，不是一边 0 一边 1）
    const mid = switchFrame("compressing", 0.5, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect(mid.boardOpacity).toBeGreaterThan(0.05);
    expect(mid.boardOpacity).toBeLessThan(0.95);
    expect(mid.planetOpacity).toBeGreaterThan(0.05);
    expect(mid.planetOpacity).toBeLessThan(0.95);
    // 端点
    const start = switchFrame("compressing", 0, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect(start.rect.left).toBeCloseTo(SOURCE_RECT.left, 5);
    expect(start.rect.top).toBeCloseTo(SOURCE_RECT.top, 5);
    expect(start.rect.width).toBeCloseTo(SOURCE_RECT.width, 5);
    expect(start.boardOpacity).toBeCloseTo(1, 6);
    expect(start.planetOpacity).toBeCloseTo(0, 6);
    const end = switchFrame("compressing", 1, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect(end.rect.width).toBeCloseTo(24, 5);
    expect(end.rect.left + end.rect.width / 2).toBeCloseTo(SOURCE_POINT.x, 5);
    expect(end.origin).toEqual(SOURCE_POINT);
    expect(end.boardOpacity).toBeCloseTo(0, 6);
    expect(end.planetOpacity).toBeCloseTo(1, 6);
    expect(end.radius).toBeCloseTo(12, 5);
  });

  it("旋转段：板面消失，原点沿源点→目标点按短弧缓动推进", () => {
    const mid = switchFrame("rotating", 0.5, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect(mid.boardOpacity).toBe(0);
    expect(mid.planetOpacity).toBe(1);
    expect(mid.origin.x).toBeCloseTo((SOURCE_POINT.x + TARGET_POINT.x) / 2, 5);
    expect(mid.origin.y).toBeCloseTo((SOURCE_POINT.y + TARGET_POINT.y) / 2, 5);
    expect(mid.rect.left + mid.rect.width / 2).toBeCloseTo(mid.origin.x, 5);
    expect(mid.rect.width).toBeCloseTo(24, 5);
    expect(mid.radius).toBeCloseTo(12, 5);
    expect(mid.planetScale).toBeGreaterThan(1);
    expect(mid.planetScale).toBeLessThanOrEqual(1.02);
  });

  it("展开段：从目标话题点长成目标舞台矩形，星球渐隐", () => {
    const mid = switchFrame("expanding", 0.5, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    const e = easeInOutCubic(0.5);
    const targetCenter = { x: TARGET_RECT.left + TARGET_RECT.width / 2, y: TARGET_RECT.top + TARGET_RECT.height / 2 };
    expect(mid.rect.left + mid.rect.width / 2).toBeCloseTo(TARGET_POINT.x + (targetCenter.x - TARGET_POINT.x) * e, 5);
    expect(mid.rect.width).toBeCloseTo(24 + (TARGET_RECT.width - 24) * e, 5);
    expect(mid.origin.x).toBeCloseTo(TARGET_POINT.x + (targetCenter.x - TARGET_POINT.x) * e, 5);
    expect(mid.boardOpacity).toBeGreaterThan(0.05);
    expect(mid.boardOpacity).toBeLessThan(0.95);
    expect(mid.planetOpacity).toBeGreaterThan(0.05);
    expect(mid.planetOpacity).toBeLessThan(0.95);
    expect(mid.radius).toBeGreaterThan(6);
    expect(mid.radius).toBeLessThan(20);
    const start = switchFrame("expanding", 0, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect(start.rect.width).toBeCloseTo(24, 5);
    expect(start.rect.left + start.rect.width / 2).toBeCloseTo(TARGET_POINT.x, 5);
    expect(start.origin).toEqual(TARGET_POINT);
    expect(start.boardOpacity).toBe(0);
    expect(start.planetOpacity).toBe(1);
    const end = switchFrame("expanding", 1, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect(end.rect.left).toBeCloseTo(TARGET_RECT.left, 5);
    expect(end.rect.top).toBeCloseTo(TARGET_RECT.top, 5);
    expect(end.rect.width).toBeCloseTo(TARGET_RECT.width, 5);
    expect(end.rect.height).toBeCloseTo(TARGET_RECT.height, 5);
    expect(end.origin.x).toBeCloseTo(targetCenter.x, 5);
    expect(end.origin.y).toBeCloseTo(targetCenter.y, 5);
    expect(end.boardOpacity).toBeCloseTo(1, 6);
    expect(end.planetOpacity).toBeCloseTo(0, 6);
  });

  it("三段边界连续：压缩末帧 = 旋转首帧，旋转末帧 = 展开首帧", () => {
    const c1 = switchFrame("compressing", 1, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    const r0 = switchFrame("rotating", 0, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect([r0.rect.left, r0.rect.top, r0.rect.width, r0.rect.height]).toEqual([
      c1.rect.left,
      c1.rect.top,
      c1.rect.width,
      c1.rect.height,
    ]);
    expect(r0.origin).toEqual(c1.origin);
    expect(r0.boardOpacity).toBe(c1.boardOpacity);
    expect(r0.planetOpacity).toBe(c1.planetOpacity);
    expect(r0.radius).toBeCloseTo(c1.radius, 6);
    const r1 = switchFrame("rotating", 1, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    const e0 = switchFrame("expanding", 0, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect([e0.rect.left, e0.rect.top, e0.rect.width, e0.rect.height]).toEqual([
      r1.rect.left,
      r1.rect.top,
      r1.rect.width,
      r1.rect.height,
    ]);
    expect(e0.origin).toEqual(r1.origin);
    expect(e0.boardOpacity).toBe(r1.boardOpacity);
    expect(e0.planetOpacity).toBe(r1.planetOpacity);
  });

  it("进度越界被夹紧，不会出现倒放或超界", () => {
    const below = switchFrame("compressing", -2, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    const zero = switchFrame("compressing", 0, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect(below).toEqual(zero);
    const above = switchFrame("expanding", 3, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    const one = switchFrame("expanding", 1, SOURCE_RECT, TARGET_RECT, SOURCE_POINT, TARGET_POINT);
    expect(above).toEqual(one);
  });

  it("easeInOutCubic 中点 = .5，且 1/4 处明显慢于线性", () => {
    expect(easeInOutCubic(0)).toBe(0);
    expect(easeInOutCubic(0.5)).toBeCloseTo(0.5, 6);
    expect(easeInOutCubic(1)).toBe(1);
    expect(easeInOutCubic(0.25)).toBeCloseTo(0.0625, 6);
    expect(easeInOutCubic(0.25)).not.toBeCloseTo(0.25, 3);
    expect(easeInOutCubic(-1)).toBe(0);
    expect(easeInOutCubic(2)).toBe(1);
  });
});

describe("useBoardTopicTransition 阶段调度", () => {
  it("三段时间点精确：800 / 920 / 800，结束后回到 idle", async () => {
    expect(BOARD_SWITCH_DURATIONS).toEqual({ compressing: 800, rotating: 920, expanding: 800 });
    const clock = makeClock();
    const { port } = makePort();
    const transition = makeTransition(port, clock);
    const outcome = transition.start(run());
    await flushMicrotasks();
    expect(transition.phase.value).toBe("compressing");
    await advance(clock, 799);
    expect(transition.phase.value).toBe("compressing");
    await advance(clock, 1);
    expect(transition.phase.value).toBe("rotating");
    expect(port.rotateTo).toHaveBeenCalledTimes(1);
    expect(vi.mocked(port.rotateTo).mock.calls[0][0]).toBe("topic-b");
    expect(vi.mocked(port.rotateTo).mock.calls[0][1]).toBe(BOARD_SWITCH_DURATIONS.rotating);
    await advance(clock, 919);
    expect(transition.phase.value).toBe("rotating");
    await advance(clock, 1);
    expect(transition.phase.value).toBe("expanding");
    await advance(clock, 799);
    expect(transition.phase.value).toBe("expanding");
    await advance(clock, 1);
    await flushMicrotasks();
    expect(transition.phase.value).toBe("idle");
    await expect(outcome).resolves.toEqual({ status: "complete" });
    expect(port.dispose).toHaveBeenCalledTimes(1);
    expect(clock.pending()).toBe(0);
  });

  it("阶段只前进不倒退；重复 tick 不会重复调用旋转端口", async () => {
    const clock = makeClock();
    const { port } = makePort();
    const transition = makeTransition(port, clock);
    const seen: string[] = [];
    const outcome = transition.start(run());
    await flushMicrotasks();
    await advance(clock, 2600);
    seen.push(transition.phase.value);
    expect(seen).toEqual(["idle"]);
    expect(port.rotateTo).toHaveBeenCalledTimes(1);
    await expect(outcome).resolves.toEqual({ status: "complete" });
  });

  it("旋转在途时取消：令牌失效，迟到的 rotate 完成不会 emit complete", async () => {
    const clock = makeClock();
    const rotateGate: { release: (() => void) | null } = { release: null };
    const { port } = makePort({
      rotateTo: vi.fn(
        (_topicId: string, _ms: number, onFrame?: (progress: number) => void) =>
          new Promise<void>((resolve) => {
            onFrame?.(0);
            rotateGate.release = resolve;
          }),
      ),
    });
    const transition = makeTransition(port, clock);
    const first = transition.start(run("op-1", 3));
    await flushMicrotasks();
    await advance(clock, 800);
    expect(transition.phase.value).toBe("rotating");
    transition.cancel("用户离开");
    await expect(first).resolves.toEqual({ status: "cancelled", reason: "用户离开" });
    expect(transition.isCurrent("op-1", 3)).toBe(false);
    rotateGate.release?.();
    await flushMicrotasks();
    await advance(clock, 2000);
    expect(transition.phase.value).toBe("idle");
    expect(port.dispose).toHaveBeenCalledTimes(1);
    expect(clock.pending()).toBe(0);
  });

  it("新 run 的 operationId/navVersion 让旧令牌失效（旧 run 不会完成）", async () => {
    const clock = makeClock();
    const rotateGate: { release: (() => void) | null } = { release: null };
    const { port } = makePort({
      rotateTo: vi.fn(
        (_topicId: string, _ms: number, onFrame?: (progress: number) => void) =>
          new Promise<void>((resolve) => {
            onFrame?.(0);
            rotateGate.release = resolve;
          }),
      ),
    });
    const transition = makeTransition(port, clock);
    const first = transition.start(run("op-1", 3));
    await flushMicrotasks();
    await advance(clock, 800);
    // 同一个 operationId，但 navVersion 不同 = 新的权威版本，旧转场不得再写帧
    const second = transition.start(run("op-1", 4));
    await expect(first).resolves.toEqual({ status: "cancelled", reason: "superseded" });
    await flushMicrotasks();
    expect(transition.isCurrent("op-1", 4)).toBe(true);
    expect(transition.isCurrent("op-1", 3)).toBe(false);
    // 第二个 run 的旋转从它自己的压缩段结束后才开始；释放它自己的 rotate
    await advance(clock, 800);
    rotateGate.release?.();
    await flushMicrotasks();
    // 第二个 run 从 800ms 起算，旋转在 2520ms 结束；多给一帧余量到展开末尾
    await advance(clock, 1800);
    await expect(second).resolves.toEqual({ status: "complete" });
  });

  it("单调时间戳：时钟倒退时进度不倒退", async () => {
    const clock = makeClock();
    const { port } = makePort();
    const transition = makeTransition(port, clock);
    const outcome = transition.start(run());
    await flushMicrotasks();
    await advance(clock, 300);
    const before = transition.frame.value;
    expect(before).not.toBeNull();
    expect(before!.rect.width).toBeGreaterThan(24);
    clock.setNow(120); // 时间源倒退
    clock.step(0);
    const after = transition.frame.value;
    expect(after!.rect.width).toBeCloseTo(before!.rect.width, 6);
    expect(transition.phase.value).toBe("compressing");
    transition.cancel("结束");
    await outcome;
  });

  it("减少动态：即时切板，不启动旋转、只清理一次", async () => {
    const clock = makeClock();
    const { port } = makePort();
    const transition = makeTransition(port, clock, { reducedMotion: () => true });
    const outcome = transition.start(run());
    await expect(outcome).resolves.toEqual({ status: "complete" });
    expect(port.rotateTo).not.toHaveBeenCalled();
    expect(port.dispose).toHaveBeenCalledTimes(1);
    expect(transition.phase.value).toBe("idle");
    expect(clock.pending()).toBe(0);
  });

  it("无 WebGL：退回同位置短淡入淡出，不投影不旋转", async () => {
    const clock = makeClock();
    const { port, reveal } = makePort({ ready: vi.fn(async () => false) });
    const transition = makeTransition(port, clock);
    const outcome = transition.start(run());
    await flushMicrotasks();
    await advance(clock, 320);
    await expect(outcome).resolves.toEqual({ status: "complete" });
    expect(transition.degraded.value).toBe("crossfade");
    expect(port.rotateTo).not.toHaveBeenCalled();
    expect(port.project).not.toHaveBeenCalled();
    expect(reveal.every((v) => v === 0)).toBe(true);
    expect(port.dispose).toHaveBeenCalledTimes(1);
  });

  it("投影失败：同样降级为交叉淡化，绝不硬放旋转", async () => {
    const clock = makeClock();
    const { port } = makePort({ project: vi.fn(() => null) });
    const transition = makeTransition(port, clock);
    const outcome = transition.start(run());
    await flushMicrotasks();
    await advance(clock, 320);
    await expect(outcome).resolves.toEqual({ status: "complete" });
    expect(transition.degraded.value).toBe("crossfade");
    expect(port.rotateTo).not.toHaveBeenCalled();
  });

  it("目标板未预加载完成：停在旋转末帧等待，就绪后才展开", async () => {
    const clock = makeClock();
    const targetGate: { release: ((ready: boolean) => void) | null } = { release: null };
    const targetReady = vi.fn(
      () =>
        new Promise<boolean>((resolve) => {
          targetGate.release = resolve;
        }),
    );
    const { port } = makePort();
    const transition = makeTransition(port, clock, { targetReady });
    const outcome = transition.start(run());
    await flushMicrotasks();
    await advance(clock, 1720);
    expect(transition.phase.value).toBe("rotating");
    expect(transition.frame.value!.planetOpacity).toBe(1);
    targetGate.release?.(true);
    await flushMicrotasks();
    await advance(clock, 16);
    expect(transition.phase.value).toBe("expanding");
    await advance(clock, 800);
    await expect(outcome).resolves.toEqual({ status: "complete" });
    expect(targetReady).toHaveBeenCalledTimes(1);
  });

  it("finish 幂等：立即完成并只清理一次，后续 tick 不再改状态", async () => {
    const clock = makeClock();
    const { port } = makePort();
    const transition = makeTransition(port, clock);
    const outcome = transition.start(run());
    await flushMicrotasks();
    await advance(clock, 200);
    transition.finish();
    await expect(outcome).resolves.toEqual({ status: "complete" });
    transition.finish();
    await flushMicrotasks();
    expect(port.dispose).toHaveBeenCalledTimes(1);
    expect(clock.pending()).toBe(0);
    expect(transition.phase.value).toBe("idle");
  });

  it("取消令牌以 operationId + navVersion 判定", async () => {
    const clock = makeClock();
    const { port } = makePort();
    const transition = makeTransition(port, clock);
    const outcome = transition.start(run("op-9", 5));
    await flushMicrotasks();
    expect(transition.isCurrent("op-9", 5)).toBe(true);
    expect(transition.isCurrent("op-9", 4)).toBe(false);
    expect(transition.isCurrent("other", 5)).toBe(false);
    transition.cancel("测试取消");
    await expect(outcome).resolves.toEqual({ status: "cancelled", reason: "测试取消" });
    expect(transition.isCurrent("op-9", 5)).toBe(false);
  });
});