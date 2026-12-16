/** Frozen Phase 3B Agent A contract: 2D grid spatial index. */
import { describe, expect, it } from "vitest";
import {
  createSpatialIndex,
  queryVisibleIds,
  rectsEqual,
  type SpatialIndex,
} from "../spatialIndex";

const CELL = 100;
const card = (id: string, x: number, y: number, w = 20, h = 20) => ({ id, rect: { x, y, w, h } });

function insertAll(index: SpatialIndex, items: ReturnType<typeof card>[]) {
  for (const item of items) index.insert(item.id, item.rect);
}

describe("rectsEqual", () => {
  it("compares all four fields exactly", () => {
    expect(rectsEqual({ x: 1, y: 2, w: 3, h: 4 }, { x: 1, y: 2, w: 3, h: 4 })).toBe(true);
    expect(rectsEqual({ x: 0, y: 0, w: 1, h: 1 }, { x: 0, y: 0, w: 1, h: 1.0001 })).toBe(false);
    expect(rectsEqual({ x: -0, y: 2, w: 3, h: 4 }, { x: 0, y: 2, w: 3, h: 4 })).toBe(true);
    expect(rectsEqual({ x: 1, y: 2, w: 3, h: 4 }, { x: 1, y: 2, w: 3, h: 5 })).toBe(false);
    expect(rectsEqual({ x: 1, y: 2, w: 3, h: 4 }, { x: 2, y: 2, w: 3, h: 4 })).toBe(false);
    expect(rectsEqual({ x: 1, y: 2, w: 3, h: 4 }, { x: 1, y: 3, w: 3, h: 4 })).toBe(false);
    expect(rectsEqual({ x: Number.NaN, y: 0, w: 1, h: 1 }, { x: Number.NaN, y: 0, w: 1, h: 1 })).toBe(false);
  });
});

describe("createSpatialIndex · basic, floor and order", () => {
  it("queries by positive-area overlap and returns insertion order", () => {
    const index = createSpatialIndex({ cellSize: CELL, maxCellsPerObject: 64 });
    insertAll(index, [card("c", 140, 140), card("a", 0, 0), card("b", 20, 20), card("d", 95, 95, 20, 20)]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 20, h: 20 })).toEqual(["a"]);
    expect(queryVisibleIds(index, { x: 90, y: 90, w: 20, h: 20 })).toEqual(["d"]);
    expect(queryVisibleIds(index, { x: 10, y: 10, w: 20, h: 20 })).toEqual(["a", "b"]);
    expect(queryVisibleIds(index, { x: 100, y: 100, w: 100, h: 100 })).toEqual(["c", "d"]);
  });

  it("ignores touching-edge-only objects and zero-area queries", () => {
    const index = createSpatialIndex({ cellSize: CELL });
    insertAll(index, [card("a", 0, 0, 50, 50), card("b", 48, 0, 50, 50)]);
    expect(queryVisibleIds(index, { x: 50, y: 0, w: 30, h: 30 })).toEqual(["b"]);
    expect(queryVisibleIds(index, { x: 98, y: 0, w: 30, h: 30 })).toEqual([]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 0, h: 10 })).toEqual([]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 10, h: -1 })).toEqual([]);
    expect(queryVisibleIds(index, { x: Number.NaN, y: 0, w: 10, h: 10 })).toEqual([]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: Number.POSITIVE_INFINITY, h: 10 })).toEqual([]);
  });

  it("uses floor for negative coordinates so -1 and 0 land in different cells", () => {
    const index = createSpatialIndex({ cellSize: CELL });
    insertAll(index, [
      card("minus", -101, -51, 20, 20),
      card("almost-zero", -1, -1, 2, 2),
      card("zero", 0, 0, 2, 2),
      card("crossing", -10, -10, 30, 30),
    ]);
    expect(queryVisibleIds(index, { x: -150, y: -100, w: 100, h: 100 })).toEqual(["minus"]);
    expect(queryVisibleIds(index, { x: -2, y: -2, w: 2, h: 2 })).toEqual(["almost-zero", "crossing"]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 2, h: 2 })).toEqual(["almost-zero", "zero", "crossing"]);
    expect(queryVisibleIds(index, { x: -5, y: -5, w: 1, h: 1 })).toEqual(["crossing"]);
    // Same cell must still be exact for different rects within it.
    const fine = createSpatialIndex({ cellSize: 1000 });
    fine.insert("far-right", { x: 900, y: 0, w: 50, h: 50 });
    fine.insert("near", { x: 100, y: 0, w: 50, h: 50 });
    expect(queryVisibleIds(fine, { x: 0, y: 0, w: 200, h: 50 })).toEqual(["near"]);
  });

  it("stores one object spanning many cells and finds it from every cell", () => {
    const index = createSpatialIndex({ cellSize: CELL, maxCellsPerObject: 64 });
    index.insert("big", { x: 50, y: 50, w: 350, h: 250 }); // 5 x 4 cells = 20 <= 64
    index.insert("small", { x: 460, y: 260, w: 10, h: 10 });
    for (const rect of [
      { x: 55, y: 55, w: 1, h: 1 },
      { x: 395, y: 55, w: 1, h: 1 },
      { x: 55, y: 295, w: 1, h: 1 },
      { x: 395, y: 295, w: 1, h: 1 },
      { x: 200, y: 150, w: 1, h: 1 },
      { x: 49, y: 49, w: 2, h: 2 },
    ]) {
      expect(queryVisibleIds(index, rect)).toContain("big");
    }
    expect(queryVisibleIds(index, { x: 399, y: 51, w: 50, h: 50 })).toEqual(["big"]);
    expect(queryVisibleIds(index, { x: 400, y: 300, w: 50, h: 50 })).toEqual([]);
    expect(queryVisibleIds(index, { x: 459, y: 250, w: 2, h: 20 })).toEqual(["small"]);
  });

  it("sends objects above maxCellsPerObject into an oversized set with exact intersection", () => {
    const index = createSpatialIndex({ cellSize: 100, maxCellsPerObject: 4 });
    // 6 cells > 4 => oversized path.
    index.insert("wide", { x: 10, y: 10, w: 490, h: 30 });
    // 2x2 = 4 cells exactly => still gridded, not oversized.
    index.insert("border", { x: 200, y: 200, w: 200, h: 200 });
    index.insert("tiny", { x: 550, y: 10, w: 20, h: 20 });
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 600, h: 300 })).toEqual(["wide", "border", "tiny"]);
    // Exact intersection is still applied to oversized objects.
    expect(queryVisibleIds(index, { x: 10, y: 50, w: 400, h: 10 })).toEqual([]);
    expect(queryVisibleIds(index, { x: 11, y: 20, w: 5, h: 20 })).toEqual(["wide"]);
    expect(queryVisibleIds(index, { x: 501, y: 20, w: 5, h: 20 })).toEqual([]);
    expect(queryVisibleIds(index, { x: 500, y: 0, w: 100, h: 50 })).toEqual(["tiny"]);
    expect(queryVisibleIds(index, { x: 499, y: 10, w: 1, h: 10 })).toEqual(["wide"]);
    expect(queryVisibleIds(index, { x: 399, y: 200, w: 1, h: 1 })).toEqual(["border"]);
    // An oversized object whose area truly covers the whole query still matches.
    index.insert("huge", { x: -100000, y: -100000, w: 400000, h: 400000 });
    expect(queryVisibleIds(index, { x: -1000, y: -1000, w: 1, h: 1 })).toEqual(["huge"]);
    expect(queryVisibleIds(index, { x: 300000, y: 0, w: 1, h: 1 })).toEqual([]);
    // Oversized lookup ignores the query size (works even when the query itself is large).
    expect(queryVisibleIds(index, { x: -200000, y: -200000, w: 900000, h: 900000 })).toEqual(["wide", "border", "tiny", "huge"]);
  });

  it("keeps default options usable without configuration", () => {
    const index = createSpatialIndex();
    index.insert("a", { x: -1000, y: -1000, w: 50, h: 50 });
    index.insert("b", { x: 9000, y: 9000, w: 50, h: 50 });
    expect(queryVisibleIds(index, { x: -1050, y: -1050, w: 100, h: 100 })).toEqual(["a"]);
    expect(queryVisibleIds(index, { x: 9000, y: 9000, w: 50, h: 50 })).toEqual(["b"]);
    // Invalid options fall back safely.
    const bad = createSpatialIndex({ cellSize: -5, maxCellsPerObject: Number.NaN });
    bad.insert("x", { x: 0, y: 0, w: 40, h: 40 });
    expect(queryVisibleIds(bad, { x: 0, y: 0, w: 100, h: 100 })).toEqual(["x"]);
  });
});

describe("createSpatialIndex · incremental mutations", () => {
  it("deduplicates repeated insert for the same id and preserves first insertion order", () => {
    const index = createSpatialIndex({ cellSize: CELL });
    index.insert("a", { x: 0, y: 0, w: 20, h: 20 });
    index.insert("b", { x: 10, y: 10, w: 20, h: 20 });
    index.insert("a", { x: 0, y: 0, w: 20, h: 20 });
    index.insert("a", { x: 50, y: 50, w: 10, h: 10 });
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 100, h: 100 })).toEqual(["a", "b"]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 15, h: 15 })).toEqual(["b"]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 30, h: 30 })).toEqual(["b"]);
  });

  it("updates in place without hits at the old location and keeps ordering", () => {
    const index = createSpatialIndex({ cellSize: CELL });
    insertAll(index, [card("a", 0, 0), card("b", 20, 20), card("c", 40, 40)]);
    index.update("b", { x: 500, y: 500, w: 20, h: 20 });
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 30, h: 30 })).toEqual(["a"]);
    expect(queryVisibleIds(index, { x: 500, y: 500, w: 20, h: 20 })).toEqual(["b"]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 700, h: 700 })).toEqual(["a", "b", "c"]);
    // Update an id that was not present behaves like insert.
    index.update("d", { x: -10, y: -10, w: 20, h: 20 });
    expect(queryVisibleIds(index, { x: -10, y: -10, w: 20, h: 20 })).toEqual(["a", "d"]);
    // Updating an unknown id to an invalid rect must not leak a ghost entry.
    index.update("ghost", { x: 0, y: 0, w: 0, h: 0 });
    expect(queryVisibleIds(index, { x: -1000, y: -1000, w: 5000, h: 5000 })).toEqual(["a", "b", "c", "d"]);
  });

  it("removes an object everywhere so old cells do not hit it", () => {
    const index = createSpatialIndex({ cellSize: 100, maxCellsPerObject: 2 });
    insertAll(index, [card("a", 0, 0), card("b", 20, 20), card("wide", -50, -50, 600, 600), card("c", 30, 30)]);
    index.remove("a");
    index.remove("wide");
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 25, h: 25 })).toEqual(["b"]);
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 40, h: 40 })).toEqual(["b", "c"]);
    expect(queryVisibleIds(index, { x: -500, y: -500, w: 1000, h: 1000 })).toEqual(["b", "c"]);
    // Removing unknown ids or twice is harmless.
    index.remove("a");
    index.remove("missing");
    // Reinsert after remove goes to the end of insertion order.
    index.insert("a", { x: 0, y: 0, w: 10, h: 10 });
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 25, h: 25 })).toEqual(["b", "a"]);
  });

  it("updates across oversized and gridded paths in both directions", () => {
    const index = createSpatialIndex({ cellSize: 100, maxCellsPerObject: 4 });
    insertAll(index, [card("a", 10, 10, 30, 30), card("b", 20, 20, 30, 30)]);
    index.update("a", { x: -10, y: -10, w: 600, h: 600 }); // gridded -> oversized
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 30, h: 30 })).toEqual(["a", "b"]);
    expect(queryVisibleIds(index, { x: -5, y: -5, w: 10, h: 10 })).toEqual(["a"]);
    expect(queryVisibleIds(index, { x: 300, y: 300, w: 10, h: 10 })).toEqual(["a"]);
    index.update("a", { x: 80, y: 80, w: 10, h: 10 }); // oversized -> gridded
    expect(queryVisibleIds(index, { x: 0, y: 0, w: 30, h: 30 })).toEqual(["b"]);
    expect(queryVisibleIds(index, { x: 300, y: 300, w: 10, h: 10 })).toEqual([]);
    expect(queryVisibleIds(index, { x: 85, y: 85, w: 1, h: 1 })).toEqual(["a"]);
    // A stale oversized entry must not survive removal or be replaced by an invalid rect.
    index.update("a", { x: Number.NaN, y: 0, w: 50, h: 50 });
    expect(queryVisibleIds(index, { x: -1000, y: -1000, w: 5000, h: 5000 })).toEqual(["b"]);
  });
});

describe("createSpatialIndex · pan/zoom queries and lifecycle", () => {
  it("repeated pan/zoom-sized queries reuse the index without rebuilding or duplicating", () => {
    const index = createSpatialIndex({ cellSize: CELL, maxCellsPerObject: 32 });
    const items: ReturnType<typeof card>[] = [];
    for (let i = 0; i < 500; i += 1) {
      items.push(card(`c-${i}`, (i % 25) * 60 - 500, Math.floor(i / 25) * 60 - 500, 40, 30));
    }
    insertAll(index, items);
    index.insert("oversized", { x: -900, y: -900, w: 3000, h: 3000 });
    const first = queryVisibleIds(index, { x: -600, y: -600, w: 500, h: 500 });
    for (let step = 0; step < 100; step += 1) {
      const x = -600 + step * 37.5;
      const rect = { x, y: -600 + step * 11, w: 500 / (1 + step * 0.01), h: 400 };
      const result = queryVisibleIds(index, rect);
      // Independent exact filter in insertion order must agree with the index.
      const expected = items
        .filter((it) => it.rect.x < rect.x + rect.w && rect.x < it.rect.x + it.rect.w && it.rect.y < rect.y + rect.h && rect.y < it.rect.y + it.rect.h)
        .map((it) => it.id);
      const huge = { x: -900, y: -900, w: 3000, h: 3000 };
      if (huge.x < rect.x + rect.w && rect.x < huge.x + huge.w && huge.y < rect.y + rect.h && rect.y < huge.y + huge.h) {
        expected.push("oversized");
      }
      expect(result).toEqual([...new Set(expected)]);
    }
    // Queries themselves did not change the insertion-order view or add duplicates.
    expect(queryVisibleIds(index, { x: -600, y: -600, w: 500, h: 500 })).toEqual(first);
    expect(queryVisibleIds(index, { x: -5000, y: -5000, w: 10000, h: 10000 })).toHaveLength(501);
  });

  it("clear empties the index and allows reuse with a fresh order", () => {
    const index = createSpatialIndex({ cellSize: CELL });
    insertAll(index, [card("a", 0, 0), card("b", 200, 200), card("big", -50, -50, 500, 500)]);
    index.clear();
    expect(queryVisibleIds(index, { x: -1000, y: -1000, w: 3000, h: 3000 })).toEqual([]);
    index.insert("b", { x: 0, y: 0, w: 10, h: 10 });
    index.insert("a", { x: 5, y: 5, w: 10, h: 10 });
    expect(queryVisibleIds(index, { x: -100, y: -100, w: 1000, h: 1000 })).toEqual(["b", "a"]);
  });

  it("does not mutate caller rectangles and isolates separate index instances", () => {
    const first = createSpatialIndex({ cellSize: CELL });
    const second = createSpatialIndex({ cellSize: CELL });
    const rect = { x: -20, y: 10, w: 80, h: 60 };
    first.insert("only-first", rect);
    const query = { x: -20, y: 10, w: 80, h: 60 };
    expect(queryVisibleIds(first, query)).toEqual(["only-first"]);
    expect(queryVisibleIds(second, query)).toEqual([]);
    // Mutating the argument rectangle after insert does not move what was indexed.
    rect.x = 10000;
    expect(queryVisibleIds(first, { x: -100, y: -100, w: 500, h: 500 })).toEqual(["only-first"]);
  });
});