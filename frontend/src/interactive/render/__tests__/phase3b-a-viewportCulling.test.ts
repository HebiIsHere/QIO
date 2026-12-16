/** Frozen Phase 3B Agent A contract: pure viewport culling. */
import { describe, expect, it } from "vitest";
import type { WorldRect } from "../../viewport";
import {
  ENTER_BUFFER_PX,
  EXIT_BUFFER_PX,
  cullCardsByViewport,
  cullGroupsByViewport,
  inflateWorldRect,
  worldRectsIntersect,
  type CullingRect,
} from "../viewportCulling";

function item(id: string, x: number, y: number, w: number, h: number): CullingRect {
  return { id, rect: { x, y, w, h } };
}
const VIEW = { x: 0, y: 0, w: 400, h: 300 };

describe("viewportCulling · constants and rect primitives", () => {
  it("uses the frozen default screen buffers", () => {
    expect(ENTER_BUFFER_PX).toBe(160);
    expect(EXIT_BUFFER_PX).toBe(260);
  });

  it("inflates in world units by screen px / safeScale without clamping to MIN_SCALE", () => {
    const rect: WorldRect = { x: 100, y: 200, w: 300, h: 120 };
    expect(inflateWorldRect(rect, 160, 0.5)).toEqual({ x: -220, y: -120, w: 940, h: 760 });
    expect(inflateWorldRect(rect, 160, 0.05)).toEqual({ x: -3100, y: -3000, w: 6700, h: 6520 });
    expect(inflateWorldRect(rect, 160, 0.05).w).toBeCloseTo(300 + (2 * 160) / 0.05, 8);
    expect(rect).toEqual({ x: 100, y: 200, w: 300, h: 120 });
  });

  it("sanitizes bad scale/px input and never returns NaN", () => {
    expect(inflateWorldRect({ x: 0, y: 0, w: 100, h: 50 }, 160, 0)).toEqual({ x: -160, y: -160, w: 420, h: 370 });
    expect(inflateWorldRect({ x: 0, y: 0, w: 100, h: 50 }, -10, 1)).toEqual({ x: 0, y: 0, w: 100, h: 50 });
    expect(inflateWorldRect({ x: 0, y: 0, w: 100, h: 50 }, Number.NaN, 1)).toEqual({ x: 0, y: 0, w: 100, h: 50 });
    expect(inflateWorldRect({ x: 0, y: 0, w: 100, h: 50 }, 160, Number.NaN)).toEqual({ x: -160, y: -160, w: 420, h: 370 });
  });

  it("intersects only with positive overlapping area and handles negative coords / oversized rects", () => {
    const a = { x: -100, y: -80, w: 60, h: 50 };
    expect(worldRectsIntersect(a, { x: -90, y: -70, w: 10, h: 10 })).toBe(true);
    expect(worldRectsIntersect(a, { x: -40, y: -80, w: 60, h: 50 })).toBe(false); // touching edge
    expect(worldRectsIntersect(a, { x: -100, y: -30, w: 60, h: 50 })).toBe(false); // touching edge
    expect(worldRectsIntersect(a, { x: 0, y: 0, w: 10, h: 10 })).toBe(false);
    expect(worldRectsIntersect(a, { x: -1e9, y: -1e9, w: 2e9, h: 2e9 })).toBe(true);
    expect(worldRectsIntersect(a, { x: 0, y: 0, w: 0, h: 10 })).toBe(false);
    expect(worldRectsIntersect({ x: 0, y: 0, w: -1, h: 10 }, { x: -5, y: 0, w: 10, h: 10 })).toBe(false);
    expect(worldRectsIntersect({ x: Number.NaN, y: 0, w: 10, h: 10 }, { x: -5, y: 0, w: 20, h: 20 })).toBe(false);
    expect(worldRectsIntersect({ x: 0, y: 0, w: 10, h: 10 }, { x: 0, y: Number.POSITIVE_INFINITY, w: 20, h: 20 })).toBe(false);
  });
});

describe("cullCardsByViewport · visibility, buffers, pins", () => {
  it("computes visible strictly from positive-area intersection including negative coordinates", () => {
    const view = { x: -200, y: -150, w: 400, h: 300 };
    const items = [
      item("left", -250, -100, 60, 100),
      item("touch-left", -300, -100, 100, 100),
      item("touch-top", -10, -250, 20, 100),
      item("inside", -10, -10, 20, 20),
      item("far", 2000, 2000, 50, 50),
    ];
    const result = cullCardsByViewport(items, view, 1);
    expect([...result.visible]).toEqual(["left", "inside"]);
    expect(result.visible.has("touch-left")).toBe(false);
    expect(result.visible.has("far")).toBe(false);
  });

  it("adds enter-buffer items to buffered without falsely marking them visible", () => {
    const items = [
      item("visible", 10, 20, 40, 30),
      item("enter", 500, 100, 100, 40),
      item("at-enter-edge", 560, 100, 40, 40),
      item("far", 900, 100, 40, 40),
    ];
    const result = cullCardsByViewport(items, VIEW, 1);
    expect([...result.visible]).toEqual(["visible"]);
    expect([...result.buffered]).toEqual(["visible", "enter"]);
    expect(result.visible.has("enter")).toBe(false);
  });
  it("converts enter buffer through the actual view scale (including very small view-all scales)", () => {
    // scale .5 => enter buffer 320 world: enter right edge is 820.
    const items = [item("near", 740, 100, 40, 20), item("edge", 820, 100, 20, 20)];
    const half = cullCardsByViewport(items, { x: 0, y: 0, w: 500, h: 600 }, 0.5);
    expect(half.visible.size).toBe(0);
    expect([...half.buffered]).toEqual(["near"]);
    // At scale 1 the enter right edge is 660, so neither card is admitted.
    const unit = cullCardsByViewport(items, { x: 0, y: 0, w: 500, h: 600 }, 1);
    expect(unit.visible.size).toBe(0);
    expect(unit.buffered.size).toBe(0);
    // scale .001 is a legal view-all scale and must not be clamped to MIN_SCALE.
    const wide = { x: -100000, y: -100000, w: 200000, h: 200000 };
    const overview = cullCardsByViewport([item("card", 40000, 0, 100, 100)], wide, 0.001);
    expect(overview.visible.has("card")).toBe(true);
    const far = cullCardsByViewport([item("card", 900000, 0, 100, 100)], wide, 0.001);
    expect(far.visible.has("card")).toBe(false);
    expect(far.buffered.has("card")).toBe(false);
  });
  it("honours custom enter/exit buffers and zero-sized custom buffers", () => {
    const view = { x: 0, y: 0, w: 100, h: 100 };
    const items = [item("near", 108, 10, 10, 10), item("too-far", 112, 10, 10, 10)];
    const small = cullCardsByViewport(items, view, 1, { enterBufferPx: 10, exitBufferPx: 30 });
    expect([...small.buffered]).toEqual(["near"]);
    const zero = cullCardsByViewport(items, view, 1, { enterBufferPx: 0, exitBufferPx: 0 });
    expect(zero.buffered.size).toBe(0);
  });

  it("keeps retained cards buffered only inside the exit buffer, across repeated pans", () => {
    // Card occupies world x [380,440]. It is visible only at the first view.
    const card = [item("card", 380, 100, 60, 40)];
    const first = cullCardsByViewport(card, { x: 0, y: 0, w: 400, h: 300 }, 1);
    expect(first.visible.has("card")).toBe(true);
    expect(first.buffered.has("card")).toBe(true);
    // View starts at 620: enter zone starts at 460 (missed), exit zone starts at 360 (hit).
    const exitOnly = { x: 620, y: 0, w: 400, h: 300 };
    const fresh = cullCardsByViewport(card, exitOnly, 1, { retained: first.buffered });
    expect(fresh.visible.has("card")).toBe(false);
    expect(fresh.buffered.has("card")).toBe(true);
    // Without retained it is not newly admitted because it is outside the enter zone.
    expect(cullCardsByViewport(card, exitOnly, 1).buffered.has("card")).toBe(false);
    // Repeated panning continues to retain until the exit boundary is actually crossed.
    const still = cullCardsByViewport(card, { x: 660, y: 0, w: 400, h: 300 }, 1, { retained: fresh.buffered });
    expect(still.buffered.has("card")).toBe(true);
    const last = cullCardsByViewport(card, { x: 699, y: 0, w: 400, h: 300 }, 1, { retained: still.buffered });
    expect(last.buffered.has("card")).toBe(true);
    const outside = cullCardsByViewport(card, { x: 700, y: 0, w: 400, h: 300 }, 1, { retained: last.buffered });
    expect(outside.buffered.has("card")).toBe(false);
    // A stale retained id that is no longer in the items is never resurrected.
    const removed = cullCardsByViewport([], { x: 0, y: 0, w: 400, h: 300 }, 1, { retained: last.buffered });
    expect(removed.buffered.size).toBe(0);
  });

  it("allows an item to newly enter through the exit buffer when enter is larger than exit", () => {
    const card = [item("card", 110, 0, 10, 10)];
    const result = cullCardsByViewport(card, { x: 0, y: 0, w: 100, h: 100 }, 1, { retained: new Set(["card"]) });
    expect(result.buffered.has("card")).toBe(true);
    expect(result.visible.has("card")).toBe(false);
    const outside = cullCardsByViewport([item("card", 400, 0, 10, 10)], { x: 0, y: 0, w: 100, h: 100 }, 1, {
      retained: new Set(["card"]),
      enterBufferPx: 300,
      exitBufferPx: 20,
    });
    expect(outside.buffered.has("card")).toBe(false);
  });

  it("keeps every pinned id protected even when offscreen, invalid, zero-sized or absent", () => {
    const pins = new Set(["offscreen", "nan-x", "inf-y", "negative-w", "zero-h", "zero-w", "absent"]);
    const items = [
      item("normal", 10, 10, 40, 40),
      item("offscreen", 5000, 0, 40, 40),
      { id: "nan-x", rect: { x: Number.NaN, y: 0, w: 10, h: 10 } },
      { id: "inf-y", rect: { x: 0, y: Number.POSITIVE_INFINITY, w: 10, h: 10 } },
      item("negative-w", 0, 0, -10, 10),
      item("zero-h", 0, 0, 10, 0),
      item("zero-w", 0, 0, 0, 10),
      { id: "inf-w", rect: { x: 0, y: 0, w: Number.POSITIVE_INFINITY, h: 10 } },
    ];
    const result = cullCardsByViewport(items, VIEW, 1, { pins });
    expect([...result.visible]).toEqual(["normal"]);
    expect(result.visible.has("offscreen")).toBe(false);
    expect(result.visible.has("inf-w")).toBe(false);
    expect([...result.pinned]).toEqual([...pins]);
    expect([...result.buffered]).toEqual(["normal", ...pins]);
    for (const id of pins) expect(result.buffered.has(id)).toBe(true);
    expect(result.buffered.has("inf-w")).toBe(false);
    expect(result.buffered.has("normal")).toBe(true);
    // Result sets are copies: mutating them never edits the caller's options.
    (result.pinned as Set<string>).clear();
    (result.buffered as Set<string>).clear();
    expect([...pins]).toEqual(["offscreen", "nan-x", "inf-y", "negative-w", "zero-h", "zero-w", "absent"]);
  });

  it("deduplicates repeated ids, keeps first-qualifying input order, and never mutates input", () => {
    const items = [
      item("b", 10, 10, 20, 20),
      item("a", 2000, 0, 20, 20),
      item("b", 30, 30, 20, 20),
      item("c", 500, 10, 20, 20),
      item("a", 50, 50, 20, 20),
      item("d", 0, 0, 10, 10),
      item("d", 0, 0, 10, 10),
    ];
    const snapshot = JSON.stringify(items);
    const result = cullCardsByViewport(items, VIEW, 1);
    expect([...result.visible]).toEqual(["b", "a", "d"]);
    expect([...result.buffered]).toEqual(["b", "c", "a", "d"]);
    for (const set of [result.visible, result.buffered, result.pinned]) {
      expect(new Set(set).size).toBe(set.size);
    }
    expect(JSON.stringify(items)).toBe(snapshot);
    expect(result).not.toBe(cullCardsByViewport(items, VIEW, 1));
  });

  it("handles oversized rects (both enclosing the viewport and huge negative extents)", () => {
    const items = [item("huge", -1e9, -1e9, 2e9, 2e9), item("negative-huge", -100000, 0, 99999, 100), item("tiny", 1, 1, 1, 1)];
    const result = cullCardsByViewport(items, VIEW, 1);
    expect([...result.visible]).toEqual(["huge", "tiny"]);
    expect([...result.buffered]).toEqual(["huge", "negative-huge", "tiny"]);
  });

  it("returns no invalid entries on an invalid view, keeps pins buffered, and works on an empty array", () => {
    const pins = new Set(["p"]);
    const result = cullCardsByViewport([item("c", 0, 0, 10, 10), item("p", 0, 0, 10, 10)], { x: 0, y: 0, w: 10, h: 10 }, Number.NaN, { pins });
    // NaN scale is coerced by safeScale to 1, so this is a normal valid frame.
    expect(result.visible.size).toBe(2);
    const noView = cullCardsByViewport([item("c", 0, 0, 10, 10), item("p", 0, 0, 10, 10)], { x: Number.NaN, y: 0, w: 10, h: 10 }, 1, { pins });
    expect(noView.visible.has("c")).toBe(false);
    expect(noView.visible.has("p")).toBe(false);
    expect(noView.buffered.has("c")).toBe(false);
    expect(noView.buffered.has("p")).toBe(true);
    const empty = cullCardsByViewport([], VIEW, 1);
    expect(empty.visible.size).toBe(0);
    expect(empty.buffered.size).toBe(0);
    expect(empty.pinned.size).toBe(0);
  });
});

describe("cullCardsByViewport · no fixed count cap", () => {
  it("returns all 2000 visible cards at a tiny overview scale without dropping or truncating", () => {
    const items: CullingRect[] = [];
    for (let i = 0; i < 2000; i += 1) {
      const col = i % 50;
      const row = Math.floor(i / 50);
      items.push({ id: `card-${i}`, rect: { x: col * 1800 - 25000, y: row * 2200 - 25000, w: 320, h: 160 } });
    }
    const view = { x: -25000, y: -25000, w: 90000, h: 90000 };
    const result = cullCardsByViewport(items, view, 0.01);
    expect(result.visible.size).toBe(2000);
    expect(result.buffered.size).toBe(2000);
    expect(result.visible.has("card-0")).toBe(true);
    expect(result.visible.has("card-1999")).toBe(true);
    // No global count limit: an overview with all items beyond the view uses only buffers.
    const outside = cullCardsByViewport(
      [item("near", 620, 0, 40, 40), item("far", 2000, 0, 40, 40)],
      { x: 0, y: 0, w: 500, h: 500 },
      1,
    );
    expect(outside.visible.size).toBe(0);
    expect([...outside.buffered]).toEqual(["near"]);
  });
});

describe("cullGroupsByViewport", () => {
  it("uses the same visible/enter/exit semantics without pins and deduplicates ids", () => {
    const items = [
      item("g-visible", 10, 10, 80, 80),
      item("g-touch", 400, 0, 60, 60),
      item("g-enter", 500, 10, 60, 60),
      item("g-visible", 20, 20, 50, 50),
      item("g-invalid", 0, 0, Number.NaN, 10),
      item("g-negative", -50, -40, 60, 50),
    ];
    const view = { x: -20, y: -20, w: 420, h: 320 };
    const result = cullGroupsByViewport(items, view, 1);
    expect([...result.visible]).toEqual(["g-visible", "g-negative"]);
    expect([...result.buffered]).toEqual(["g-visible", "g-touch", "g-enter", "g-negative"]);
  });

  it("retains only previously buffered groups still inside the exit zone across pans", () => {
    const group = [item("g", 380, 100, 560, 400)];
    const initial = cullGroupsByViewport(group, { x: 0, y: 0, w: 1000, h: 700 }, 1);
    expect(initial.visible.has("g")).toBe(true);
    const exit = cullGroupsByViewport(group, { x: 1100, y: 0, w: 1000, h: 700 }, 1, { retained: initial.buffered });
    expect(exit.visible.has("g")).toBe(false);
    expect(exit.buffered.has("g")).toBe(true);
    expect(cullGroupsByViewport(group, { x: 1100, y: 0, w: 1000, h: 700 }, 1).buffered.has("g")).toBe(false);
    const gone = cullGroupsByViewport(group, { x: 1200, y: 0, w: 1000, h: 700 }, 1, { retained: exit.buffered });
    expect(gone.buffered.has("g")).toBe(false);
    const small = cullGroupsByViewport([item("g", 106, 0, 50, 50)], { x: 0, y: 0, w: 100, h: 100 }, 1, { enterBufferPx: 5, exitBufferPx: 8 });
    expect(small.buffered.size).toBe(0);
    const kept = cullGroupsByViewport([item("g", 106, 0, 50, 50)], { x: 0, y: 0, w: 100, h: 100 }, 1, {
      retained: new Set(["g"]),
      enterBufferPx: 5,
      exitBufferPx: 8,
    });
    expect(kept.buffered.has("g")).toBe(true);
  });
});