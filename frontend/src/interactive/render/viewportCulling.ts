/**
 * Pure viewport culling for the render plan (Phase 3B frozen contract, Agent A).
 *
 * World rects never change. Buffers are screen pixels converted to world units
 * with safeScale (never clamped to MIN_SCALE, so view-all keeps working).
 * Enter is wider than exit: a card/group may enter on the enter boundary and is
 * retained through the wider exit boundary when the caller feeds the previous
 * buffered set back as `retained`.
 */
import { safeScale, type WorldRect } from "../viewport";

export const ENTER_BUFFER_PX = 160;
export const EXIT_BUFFER_PX = 260;

export interface CullingRect {
  id: string;
  rect: WorldRect;
}

type Rect = WorldRect;

function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function validRect(rect: Rect | null | undefined): rect is Rect {
  return !!rect && finite(rect.x) && finite(rect.y) && finite(rect.w) && finite(rect.h) && rect.w > 0 && rect.h > 0;
}

/** Inflate a world rectangle by a screen-pixel margin at the given scale. Pure. */
export function inflateWorldRect(rect: WorldRect, screenPx: number, scale: number): WorldRect {
  const margin = finite(screenPx) && screenPx > 0 ? screenPx / safeScale(scale) : 0;
  return {
    x: rect.x - margin,
    y: rect.y - margin,
    w: rect.w + margin * 2,
    h: rect.h + margin * 2,
  };
}

/** Positive-area overlap only; touching edges, zero/negative sizes and non-finite input are false. */
export function worldRectsIntersect(a: WorldRect, b: WorldRect): boolean {
  if (!validRect(a) || !validRect(b)) return false;
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

interface CullOptions {
  pins?: ReadonlySet<string>;
  retained?: ReadonlySet<string>;
  enterBufferPx?: number;
  exitBufferPx?: number;
}

function readRetained(options: CullOptions | undefined): { has(id: string): boolean } {
  return options?.retained && typeof options.retained.has === "function" ? options.retained : EMPTY_SET;
}

const EMPTY_SET: ReadonlySet<string> = new Set<string>();

function computeEnterAndExit(viewWorld: WorldRect, scale: number, options: CullOptions | undefined): {
  enter: WorldRect;
  exit: WorldRect;
} {
  const enterPx = options?.enterBufferPx === undefined ? ENTER_BUFFER_PX : options.enterBufferPx;
  const exitPx = options?.exitBufferPx === undefined ? EXIT_BUFFER_PX : options.exitBufferPx;
  return {
    enter: inflateWorldRect(viewWorld, enterPx, scale),
    exit: inflateWorldRect(viewWorld, Math.max(exitPx, enterPx), scale),
  };
}

function emptyResult(withPins: boolean) {
  return {
    visible: new Set<string>(),
    buffered: new Set<string>(),
    ...(withPins ? { pinned: new Set<string>() } : {}),
  };
}

/**
 * Cards: visible = positive-area intersection with viewport; buffered adds new
 * enter-zone cards plus previously retained cards still in the exit zone plus
 * all pins (even invalid/zero-area ones, so callers can protect them).
 */
export function cullCardsByViewport(
  items: readonly CullingRect[],
  viewWorld: WorldRect,
  scale: number,
  options?: { pins?: ReadonlySet<string>; retained?: ReadonlySet<string>; enterBufferPx?: number; exitBufferPx?: number },
): { visible: ReadonlySet<string>; buffered: ReadonlySet<string>; pinned: ReadonlySet<string> } {
  const visible = new Set<string>();
  let buffered = new Set<string>();
  const pinned = new Set<string>();
  const pins = options?.pins;
  const retained = readRetained(options);
  if (pins && typeof pins.forEach === "function") {
    pins.forEach((id) => {
      if (typeof id === "string") pinned.add(id);
    });
  }
  if (!validRect(viewWorld)) {
    buffered = new Set([...pinned]);
    return { visible, buffered, pinned };
  }
  const { enter, exit } = computeEnterAndExit(viewWorld, scale, options);
  for (const item of items) {
    if (!item || typeof item.id !== "string" || item.id.length === 0) continue;
    if (!validRect(item.rect)) continue;
    if (worldRectsIntersect(item.rect, viewWorld)) {
      visible.add(item.id);
      buffered.add(item.id);
    } else if (retained.has(item.id)) {
      if (worldRectsIntersect(item.rect, exit)) buffered.add(item.id);
    } else if (worldRectsIntersect(item.rect, enter)) {
      buffered.add(item.id);
    }
  }
  // Pins that were not already emitted in input order follow at the end so they
  // never disturb the array-order sequence for ordinary visible/buffered cards.
  pinned.forEach((id) => buffered.add(id));
  return { visible, buffered, pinned };
}

/** Groups: actual viewport intersection is separate from the reserved mount set. */
export function cullGroupsByViewport(
  items: readonly CullingRect[],
  viewWorld: WorldRect,
  scale: number,
  options?: { retained?: ReadonlySet<string>; enterBufferPx?: number; exitBufferPx?: number },
): { visible: ReadonlySet<string>; buffered: ReadonlySet<string> } {
  const visible = new Set<string>();
  const buffered = new Set<string>();
  const retained = readRetained(options);
  if (!validRect(viewWorld)) return { visible, buffered };
  const { enter, exit } = computeEnterAndExit(viewWorld, scale, options);
  for (const item of items) {
    if (!item || typeof item.id !== "string" || item.id.length === 0) continue;
    if (!validRect(item.rect)) continue;
    if (worldRectsIntersect(item.rect, viewWorld)) {
      visible.add(item.id);
      buffered.add(item.id);
    } else if (retained.has(item.id)) {
      if (worldRectsIntersect(item.rect, exit)) buffered.add(item.id);
    } else if (worldRectsIntersect(item.rect, enter)) {
      buffered.add(item.id);
    }
  }
  return { visible, buffered };
}