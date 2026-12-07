/**
 * R29-D 三段话题转场（旧板收束 → 同一球体短弧转向 → 目标点展开）。
 *
 * 这一层只负责**几何与阶段调度**：
 * - 三段时长、缓动、透明度交叉、圆角/缩放都由纯函数 `switchFrame` 给出，可断言；
 * - 真实星球通过可注入端口（ready / project / rotateTo / setReveal / dispose）参与，
 *   本文件不 import three、不碰 DOM，因此测试可以用 fake 端口把时间线走完；
 * - 时间戳一律走单调时钟：外部时钟倒退时进度只停不退；
 * - 取消令牌 = operationId + navVersion。任何迟到的 ready/rotate 回调只要令牌
 *   对不上就丢弃，不会把已经切走的转场重新点亮。
 *
 * 降级口径（权威结果已经发生，动效只负责好看）：
 * - 减少动态 → 即时切板；
 * - 无 WebGL / 投影失败 / 星球准备超时 → 同位置短淡入淡出，不假装有球。
 */
import { ref, type Ref } from "vue";

export const BOARD_SWITCH_DURATIONS = { compressing: 800, rotating: 920, expanding: 800 } as const;

/** 与 boardSwitch/types.ts 的 BoardSwitchPhase 同一集合（本文件不 import 该模块，避免双向依赖）。 */
export type BoardSwitchPhase = "idle" | "awaiting-authority" | "compressing" | "rotating" | "expanding";
/** 契约 §5 的旧名字，保留为别名。 */
export type Phase = BoardSwitchPhase;

export interface RectLike {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface Point {
  x: number;
  y: number;
}

export interface SwitchGeometry {
  /** 当前板面视觉矩形（视口坐标） */
  rect: RectLike;
  /** 当前缩放原点（源点 → 目标点） */
  origin: Point;
  boardOpacity: number;
  planetOpacity: number;
  planetScale: number;
  radius: number;
}

/** 收束后的圆点直径（CSS 像素）与板面圆角，公开给覆盖层做同一套几何。 */
export const COLLAPSED_DOT_PX = 24;
export const BOARD_CORNER_RADIUS = 20;

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return value <= 0 ? 0 : value >= 1 ? 1 : value;
}

/** 与星球场景同一族的三次缓动：起步慢、收束柔，主轨迹明确不是 linear。 */
export function easeInOutCubic(t: number): number {
  const x = clamp01(t);
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
}

function mix(a: number, b: number, e: number): number {
  return a + (b - a) * e;
}

function segment(t: number, from: number, to: number): number {
  const span = to - from;
  if (!Number.isFinite(span) || span <= 0) return t >= to ? 1 : 0;
  return clamp01((t - from) / span);
}

function centerOf(rect: RectLike): Point {
  return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
}

function mixRect(a: RectLike, b: RectLike, e: number): RectLike {
  return {
    left: mix(a.left, b.left, e),
    top: mix(a.top, b.top, e),
    width: mix(a.width, b.width, e),
    height: mix(a.height, b.height, e),
  };
}

function rectAt(center: Point, width: number, height: number): RectLike {
  return { left: center.x - width / 2, top: center.y - height / 2, width, height };
}

/**
 * 给定阶段、归一进度与两端几何，返回可断言的中间帧。
 *
 * 关键约束（验收会直接看这些数）：
 * - 尺寸/中心/原点全部走 easeInOutCubic，不允许线性主轨迹；
 * - 压缩段：源板中心 → 源话题点，旧板淡出与星球淡入**分段重叠**；
 * - 旋转段：板面透明度为 0，原点从源点移到目标点（点本身由实时投影推动）；
 * - 展开段：目标话题点 → 目标舞台中心，星球淡出与目标板淡入分段重叠。
 */
export function switchFrame(
  phase: Exclude<BoardSwitchPhase, "idle" | "awaiting-authority">,
  t: number,
  sourceRect: RectLike,
  targetRect: RectLike,
  sourcePoint: Point,
  targetPoint: Point,
): SwitchGeometry {
  const p = clamp01(t);

  if (phase === "compressing") {
    const e = easeInOutCubic(p);
    const from = centerOf(sourceRect);
    const center = { x: mix(from.x, sourcePoint.x, e), y: mix(from.y, sourcePoint.y, e) };
    const width = mix(Math.max(1, sourceRect.width), COLLAPSED_DOT_PX, e);
    const height = mix(Math.max(1, sourceRect.height), COLLAPSED_DOT_PX, e);
    return {
      rect: rectAt(center, width, height),
      origin: center,
      // 旧板先退、星球后进；两个窗口在 0.22–0.72 之间重叠，不是硬切
      boardOpacity: 1 - easeInOutCubic(segment(p, 0, 0.72)),
      planetOpacity: easeInOutCubic(segment(p, 0.22, 1)),
      planetScale: mix(0.72, 1, easeInOutCubic(segment(p, 0, 0.85))),
      radius: mix(BOARD_CORNER_RADIUS, COLLAPSED_DOT_PX / 2, e),
    };
  }

  if (phase === "rotating") {
    const e = easeInOutCubic(p);
    const center = { x: mix(sourcePoint.x, targetPoint.x, e), y: mix(sourcePoint.y, targetPoint.y, e) };
    return {
      rect: rectAt(center, COLLAPSED_DOT_PX, COLLAPSED_DOT_PX),
      origin: center,
      boardOpacity: 0,
      planetOpacity: 1,
      // 连续镜头收束时轻微贴近，不改变既有聚焦距离常量
      planetScale: mix(1, 1.02, e),
      radius: COLLAPSED_DOT_PX / 2,
    };
  }

  // expanding
  const e = easeInOutCubic(p);
  const to = centerOf(targetRect);
  const center = { x: mix(targetPoint.x, to.x, e), y: mix(targetPoint.y, to.y, e) };
  const width = mix(COLLAPSED_DOT_PX, Math.max(1, targetRect.width), e);
  const height = mix(COLLAPSED_DOT_PX, Math.max(1, targetRect.height), e);
  return {
    rect: rectAt(center, width, height),
    origin: center,
    // 目标板后进、星球先退；窗口在 0.28–0.70 之间重叠
    boardOpacity: easeInOutCubic(segment(p, 0.28, 1)),
    planetOpacity: 1 - easeInOutCubic(segment(p, 0, 0.7)),
    planetScale: mix(1.02, 0.9, e),
    radius: mix(COLLAPSED_DOT_PX / 2, BOARD_CORNER_RADIUS, e),
  };
}

// ---------------------------------------------------------------------------
// 可注入端口与调度
// ---------------------------------------------------------------------------

/** 与 boardSwitch/types.ts 的 ApprovedBoardSwitch 结构一致（该模块由 C 提供，D 只读）。 */
export interface BoardSwitchRunLike {
  operationId: string;
  paramVersion?: number;
  turnId?: string;
  fromTopicId: string;
  fromBoardId?: string;
  toTopicId: string;
  navVersion: number;
}

/** 真实星球端口：覆盖层可以用 usePlanetScene 实现，测试可以用 fake 实现。 */
export interface BoardTransitionPlanet {
  ready(): Promise<boolean>;
  project(topicId: string): { x: number; y: number; z: number } | null;
  rotateTo(topicId: string, durationMs: number, onFrame?: (progress: number) => void): Promise<void>;
  setReveal(t: number): void;
  dispose(): void;
}

export interface BoardSwitchLayout {
  sourceRect: RectLike;
  targetRect: RectLike;
}

export type BoardTransitionOutcome =
  | { status: "complete" }
  | { status: "cancelled"; reason: string };

export interface BoardTopicTransitionOptions {
  /** 真实星球（或 fake）：唯一允许的场景入口 */
  planet: BoardTransitionPlanet;
  /** 覆盖默认三段时长（毫秒）；负数/非有限值一律忽略 */
  durations?: Partial<Record<"compressing" | "rotating" | "expanding", number>>;
  /** 减少动态偏好：不注入时读 html[data-motion] / prefers-reduced-motion */
  reducedMotion?: () => boolean;
  /** 单调时间源（测试注入） */
  now?: () => number;
  /** RAF（测试注入） */
  raf?: (cb: (time: number) => void) => number;
  cancelRaf?: (handle: number) => void;
  /** 目标板预加载完成才展开；返回 false 会在下一帧继续问，Promise 会被等待 */
  targetReady?: () => boolean | Promise<boolean>;
  /** 布局来源（组件注入）；start 的第二参数优先 */
  measure?: () => BoardSwitchLayout | null;
  /** 等星球场景就绪的上限；超时按无 WebGL 降级 */
  readyTimeoutMs?: number;
  /** 降级交叉淡化时长 */
  crossfadeMs?: number;
  onPhase?: (phase: BoardSwitchPhase) => void;
  onFrame?: (frame: SwitchGeometry, phase: BoardSwitchPhase) => void;
  /** 旋转期间实时投影的目标点（覆盖层用它推动圆点和短标题） */
  onPoint?: (point: Point | null) => void;
}

function prefersReducedMotion(): boolean {
  if (typeof document !== "undefined") {
    const attr = document.documentElement.getAttribute("data-motion");
    if (attr === "reduced") return true;
    if (attr === "standard") return false;
  }
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

function fallbackLayout(): BoardSwitchLayout {
  const width = typeof window !== "undefined" && window.innerWidth > 0 ? window.innerWidth : 1024;
  const height = typeof window !== "undefined" && window.innerHeight > 0 ? window.innerHeight : 768;
  const rect: RectLike = { left: 0, top: 0, width, height };
  return { sourceRect: rect, targetRect: { ...rect } };
}

function isFinitePoint(point: { x: number; y: number } | null | undefined): point is { x: number; y: number } {
  return Boolean(point) && Number.isFinite(point!.x) && Number.isFinite(point!.y);
}

function safeDuration(value: number | undefined, fallback: number): number {
  return Number.isFinite(value) && (value as number) > 0 ? (value as number) : fallback;
}

export function useBoardTopicTransition(options: BoardTopicTransitionOptions) {
  const phase = ref<BoardSwitchPhase>("idle");
  const frame = ref<SwitchGeometry | null>(null);
  /** 旋转期间实时投影出来的目标点（视口坐标） */
  const point = ref<Point | null>(null);
  const progress = ref(0);
  const running = ref(false);
  const degraded = ref<"none" | "crossfade" | "instant">("none");
  const failure = ref<string | null>(null);

  const duration = {
    compressing: safeDuration(options.durations?.compressing, BOARD_SWITCH_DURATIONS.compressing),
    rotating: safeDuration(options.durations?.rotating, BOARD_SWITCH_DURATIONS.rotating),
    expanding: safeDuration(options.durations?.expanding, BOARD_SWITCH_DURATIONS.expanding),
  };
  const readyTimeoutMs = safeDuration(options.readyTimeoutMs, 1500);
  const crossfadeMs = safeDuration(options.crossfadeMs, 280);

  let active = false;
  let terminal = false;
  let token = 0;
  let rafId = 0;
  let lastNow = -Infinity;
  let current: BoardSwitchRunLike | null = null;
  let layout: BoardSwitchLayout = fallbackLayout();
  let sourcePoint: Point = { x: 0, y: 0 };
  let targetPoint: Point = { x: 0, y: 0 };
  let readySettled = false;
  let attemptStartedAt = 0;
  let startedAt = 0;
  let rotationStarted = false;
  let rotationStartedAt = 0;
  let rotationDone = false;
  let targetWaitBusy = false;
  let targetReadyDone = false;
  let expandingStartedAt = 0;
  let degradeMode: "none" | "crossfade" = "none";
  let degradeStartedAt = 0;
  let lastReveal = Number.NaN;
  let outcomeResolve: ((outcome: BoardTransitionOutcome) => void) | null = null;

  function monotonicNow(): number {
    const raw = options.now ? options.now() : typeof performance !== "undefined" ? performance.now() : Date.now();
    if (!Number.isFinite(raw)) return lastNow === -Infinity ? 0 : lastNow;
    const value = raw as number;
    if (value < lastNow) return lastNow;
    lastNow = value;
    return value;
  }

  function publishPhase(next: BoardSwitchPhase): void {
    if (phase.value === next) return;
    phase.value = next;
    options.onPhase?.(next);
  }

  function setReveal(value: number): void {
    const next = clamp01(value);
    if (Number.isFinite(lastReveal) && Math.abs(next - lastReveal) < 1e-4) return;
    lastReveal = next;
    options.planet.setReveal(next);
  }

  function isCurrent(operationId: string, navVersion: number): boolean {
    return (
      active &&
      !terminal &&
      current !== null &&
      current.operationId === operationId &&
      current.navVersion === navVersion
    );
  }

  function tokenIsCurrent(value: number): boolean {
    return active && !terminal && value === token;
  }

  function schedule(): void {
    if (!active || terminal || rafId) return;
    const raf =
      options.raf ??
      ((cb: (time: number) => void) => {
        if (typeof requestAnimationFrame === "function") return requestAnimationFrame(cb);
        return setTimeout(() => cb(monotonicNow()), 16) as unknown as number;
      });
    rafId = raf(() => tick());
    if (!Number.isFinite(rafId)) rafId = 0;
  }

  function unschedule(): void {
    if (!rafId) return;
    const cancel =
      options.cancelRaf ??
      ((handle: number) => {
        if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(handle);
        else clearTimeout(handle as unknown as ReturnType<typeof setTimeout>);
      });
    try {
      cancel(rafId);
    } catch {
      /* 取消一个已经跑完的句柄不影响后续 */
    }
    rafId = 0;
  }

  function publish(framesPhase: "compressing" | "rotating" | "expanding", t: number): number {
    const normalized = clamp01(t);
    const target = framesPhase === "compressing" ? targetPoint : point.value ?? targetPoint;
    const geometry = switchFrame(framesPhase, normalized, layout.sourceRect, layout.targetRect, sourcePoint, target);
    frame.value = geometry;
    const overall =
      framesPhase === "compressing"
        ? normalized / 3
        : framesPhase === "rotating"
          ? (1 + normalized) / 3
          : (2 + normalized) / 3;
    progress.value = Math.max(progress.value, overall);
    setReveal(geometry.planetOpacity);
    options.onFrame?.(geometry, phase.value);
    return normalized;
  }

  function refreshPoint(): Point {
    if (!current) return targetPoint;
    const projected = options.planet.project(current.toTopicId);
    if (isFinitePoint(projected)) {
      targetPoint = { x: projected.x, y: projected.y };
      point.value = targetPoint;
      options.onPoint?.(targetPoint);
    }
    return targetPoint;
  }

  function enterCrossfade(now: number, reason: string): void {
    if (terminal || !active) return;
    degradeMode = "crossfade";
    degraded.value = "crossfade";
    failure.value = reason;
    readySettled = false;
    degradeStartedAt = now;
    attemptStartedAt = now;
    point.value = null;
    setReveal(0);
    publishPhase("compressing");
  }

  function crossfadeGeometry(t: number): SwitchGeometry {
    const normalized = clamp01(t);
    const e = easeInOutCubic(normalized);
    const from = centerOf(layout.sourceRect);
    const to = centerOf(layout.targetRect);
    return {
      rect: mixRect(layout.sourceRect, layout.targetRect, e),
      origin: { x: mix(from.x, to.x, e), y: mix(from.y, to.y, e) },
      // 前半段旧板退，后半段目标舞台进；同位置时读起来就是一次短交叉淡化
      boardOpacity:
        normalized < 0.5
          ? 1 - easeInOutCubic(segment(normalized, 0, 0.5))
          : easeInOutCubic(segment(normalized, 0.5, 1)),
      planetOpacity: 0,
      planetScale: 1,
      radius: Math.min(BOARD_CORNER_RADIUS, Math.max(COLLAPSED_DOT_PX / 2, layout.sourceRect.height / 20)),
    };
  }

  function stepCrossfade(now: number): boolean {
    const t = clamp01((now - degradeStartedAt) / crossfadeMs);
    if (t < 0.5) publishPhase("compressing");
    else publishPhase("expanding");
    const geometry = crossfadeGeometry(t);
    frame.value = geometry;
    progress.value = Math.max(progress.value, t);
    options.onFrame?.(geometry, phase.value);
    if (t >= 1) {
      finishWith("complete");
      return false;
    }
    return true;
  }

  function finishWith(status: "complete" | "cancelled", reason = "cancelled"): void {
    if (terminal) return;
    terminal = true;
    active = false;
    running.value = false;
    unschedule();
    point.value = null;
    current = null;
    publishPhase("idle");
    const resolve = outcomeResolve;
    outcomeResolve = null;
    try {
      options.planet.dispose();
    } catch {
      /* 清理失败不改变权威结果 */
    }
    resolve?.(status === "complete" ? { status: "complete" } : { status: "cancelled", reason });
  }

  function beginRotation(now: number): void {
    if (!current || rotationStarted) return;
    rotationStarted = true;
    rotationStartedAt = now;
    rotationDone = false;
    targetReadyDone = false;
    targetWaitBusy = false;
    const runRef = current;
    const activeToken = token;
    const tickToken = activeToken;
    let result: Promise<void>;
    try {
      result = options.planet.rotateTo(runRef.toTopicId, duration.rotating, (value) => {
        if (!tokenIsCurrent(tickToken)) return;
        if (!rotationStarted) return;
        refreshPoint();
        void value;
      });
    } catch {
      rotationDone = true;
      return;
    }
    Promise.resolve(result)
      .then(() => {
        if (tokenIsCurrent(tickToken)) rotationDone = true;
      })
      .catch(() => {
        if (tokenIsCurrent(tickToken)) rotationDone = true;
      });
  }

  function requestTargetReady(): void {
    if (targetWaitBusy || targetReadyDone) return;
    const checker = options.targetReady;
    if (!checker) {
      targetReadyDone = true;
      return;
    }
    targetWaitBusy = true;
    let result: boolean | Promise<boolean>;
    try {
      result = checker();
    } catch {
      targetReadyDone = true;
      targetWaitBusy = false;
      return;
    }
    if (typeof result === "boolean") {
      targetWaitBusy = false;
      targetReadyDone = result;
      return;
    }
    Promise.resolve(result)
      .then((ready) => {
        targetWaitBusy = false;
        if (tokenIsCurrent(token)) targetReadyDone = ready === true;
      })
      .catch(() => {
        targetWaitBusy = false;
        if (tokenIsCurrent(token)) {
          // 预加载检查失败不能把权威结果卡死：按已就绪继续，由调用方自己回读状态
          targetReadyDone = true;
        }
      });
  }

  function step(): boolean {
    if (!active || terminal) return false;
    const now = monotonicNow();

    if (degradeMode === "crossfade") return stepCrossfade(now);

    if (!readySettled) {
      // 星球还没准备好：旧板保持原样，给场景一个明确的等待上限
      if (!frame.value) publish("compressing", 0);
      if (now - attemptStartedAt >= readyTimeoutMs) {
        enterCrossfade(now, "planet-not-ready");
        return stepCrossfade(now);
      }
      return true;
    }

    if (!rotationStarted) {
      const t = clamp01((now - startedAt) / duration.compressing);
      publishPhase("compressing");
      publish("compressing", t);
      if (t >= 1) {
        beginRotation(now);
        publishPhase("rotating");
        publish("rotating", 0);
      }
      return true;
    }

    if (phase.value === "expanding") {
      const t = clamp01((now - expandingStartedAt) / duration.expanding);
      publish("expanding", t);
      if (t >= 1) {
        finishWith("complete");
        return false;
      }
      return true;
    }

    // rotating：时长 + 星球转向完成 + 目标板就绪，三者都满足才展开
    publishPhase("rotating");
    refreshPoint();
    const t = clamp01((now - rotationStartedAt) / duration.rotating);
    publish("rotating", t);
    if (t >= 1 && rotationDone) {
      requestTargetReady();
      if (targetReadyDone) {
        expandingStartedAt = now;
        publishPhase("expanding");
        publish("expanding", 0);
      }
    }
    return true;
  }

  function tick(): void {
    rafId = 0;
    if (!active || terminal) return;
    let keep = false;
    try {
      keep = step();
    } catch (error) {
      // 投影/回调异常不能让覆盖层卡死：降级到同位置交叉淡化
      enterCrossfade(monotonicNow(), error instanceof Error ? error.message : "transition-error");
      keep = true;
    }
    if (keep && active && !terminal) schedule();
  }

  function resetState(): void {
    phase.value = "idle";
    frame.value = null;
    point.value = null;
    progress.value = 0;
    running.value = false;
    degraded.value = "none";
    failure.value = null;
    readySettled = false;
    rotationStarted = false;
    rotationStartedAt = 0;
    rotationDone = false;
    targetWaitBusy = false;
    targetReadyDone = false;
    expandingStartedAt = 0;
    degradeMode = "none";
    degradeStartedAt = 0;
    lastReveal = Number.NaN;
    lastNow = -Infinity;
    rafId = 0;
    active = false;
    terminal = true;
    current = null;
    outcomeResolve = null;
  }

  function start(run: BoardSwitchRunLike, override?: BoardSwitchLayout): Promise<BoardTransitionOutcome> {
    if (active) finishWith("cancelled", "superseded");
    resetState();
    terminal = false;
    active = true;
    running.value = true;
    token += 1;
    current = { ...run };
    layout = override ?? options.measure?.() ?? fallbackLayout();
    sourcePoint = centerOf(layout.sourceRect);
    targetPoint = centerOf(layout.targetRect);
    attemptStartedAt = monotonicNow();
    startedAt = attemptStartedAt;

    const outcome = new Promise<BoardTransitionOutcome>((resolve) => {
      outcomeResolve = resolve;
    });

    publishPhase("compressing");
    publish("compressing", 0);

    const reduced = options.reducedMotion ? options.reducedMotion() : prefersReducedMotion();
    if (reduced) {
      // 即时切板：不启动任何三段动画，只把权威结果交回调用方
      degraded.value = "instant";
      setReveal(1);
      finishWith("complete");
      return outcome;
    }

    const activeToken = token;
    Promise.resolve()
      .then(() => options.planet.ready())
      .then((ready) => {
        if (!tokenIsCurrent(activeToken)) return;
        if (!ready) {
          enterCrossfade(monotonicNow(), "webgl-unavailable");
          return;
        }
        const fromProjection = options.planet.project(current!.fromTopicId);
        const toProjection = options.planet.project(current!.toTopicId);
        if (!isFinitePoint(fromProjection) || !isFinitePoint(toProjection)) {
          enterCrossfade(monotonicNow(), "projection-unavailable");
          return;
        }
        sourcePoint = { x: fromProjection.x, y: fromProjection.y };
        targetPoint = { x: toProjection.x, y: toProjection.y };
        point.value = targetPoint;
        readySettled = true;
        startedAt = monotonicNow();
        lastReveal = 0;
        options.planet.setReveal(0);
        publish("compressing", 0);
        schedule();
      })
      .catch(() => {
        if (tokenIsCurrent(activeToken)) enterCrossfade(monotonicNow(), "planet-ready-failed");
      });

    schedule();
    return outcome;
  }

  function cancel(reason = "cancelled"): void {
    finishWith("cancelled", reason);
  }

  function finish(): void {
    finishWith("complete");
  }

  return {
    phase: phase as Ref<BoardSwitchPhase>,
    frame: frame as Ref<SwitchGeometry | null>,
    point: point as Ref<Point | null>,
    progress: progress as Ref<number>,
    running: running as Ref<boolean>,
    degraded: degraded as Ref<"none" | "crossfade" | "instant">,
    failure: failure as Ref<string | null>,
    currentRun: (): BoardSwitchRunLike | null => current,
    start,
    cancel,
    finish,
    isCurrent,
  };
}