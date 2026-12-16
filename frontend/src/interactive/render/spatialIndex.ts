/**
 * Uniform 2D grid spatial index for board world rectangles (Phase 3B, Agent A).
 *
 * Cards live in world space; panning and zooming only change the query rect,
 * never the index. Negative coordinates use Math.floor. Very large objects are
 * kept in a compact oversized set and still checked with exact rectangle tests.
 * Cleared/removed cells never resurrect stale ids. Results are in insertion order.
 */
import type { WorldRect } from "../viewport";
import { worldRectsIntersect } from "./viewportCulling";

export interface SpatialIndex {
  insert(id: string, rect: WorldRect): void;
  update(id: string, rect: WorldRect): void;
  remove(id: string): void;
  query(rect: WorldRect): string[];
  clear(): void;
}

const DEFAULT_CELL_SIZE = 512;
const DEFAULT_MAX_CELLS_PER_OBJECT = 64;

interface IndexedEntry {
  rect: WorldRect;
  id: string;
  order: number;
  /** Cell keys, or null when stored in the oversized set. */
  cells: string[] | null;
}

function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isValidRect(rect: WorldRect | null | undefined): rect is WorldRect {
  return !!rect && finite(rect.x) && finite(rect.y) && finite(rect.w) && finite(rect.h) && rect.w > 0 && rect.h > 0;
}

function positiveOption(value: unknown, fallback: number): number {
  return finite(value) && value > 0 ? value : fallback;
}

function cloneRect(rect: WorldRect): WorldRect {
  return { x: rect.x, y: rect.y, w: rect.w, h: rect.h };
}

/** Exact field equality for world rects; NaN is never equal (including to itself). */
export function rectsEqual(a: WorldRect, b: WorldRect): boolean {
  return a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h;
}

export function createSpatialIndex(options?: { cellSize?: number; maxCellsPerObject?: number }): SpatialIndex {
  const cellSize = positiveOption(options?.cellSize, DEFAULT_CELL_SIZE);
  const maxCells = Math.max(
    1,
    Math.floor(positiveOption(options?.maxCellsPerObject, DEFAULT_MAX_CELLS_PER_OBJECT)),
  );
  const grid = new Map<string, Set<string>>();
  const oversized = new Set<string>();
  const entries = new Map<string, IndexedEntry>();
  let nextOrder = 0;
  let version = 0;

  function cellKey(col: number, row: number): string {
    return `${col}:${row}`;
  }

  function detach(id: string): void {
    const entry = entries.get(id);
    if (!entry) return;
    if (entry.cells === null) {
      oversized.delete(id);
    } else {
      for (const key of entry.cells) {
        const bucket = grid.get(key);
        if (!bucket) continue;
        bucket.delete(id);
        if (bucket.size === 0) grid.delete(key);
      }
    }
    entries.delete(id);
  }

  function cellsFor(rect: WorldRect): string[] | null {
    const minCol = Math.floor(rect.x / cellSize);
    const minRow = Math.floor(rect.y / cellSize);
    // Half-open [x, x + w) positive-area cells; an edge on a boundary belongs to the previous cell.
    const maxCol = Math.ceil((rect.x + rect.w) / cellSize) - 1;
    const maxRow = Math.ceil((rect.y + rect.h) / cellSize) - 1;
    if (!Number.isFinite(minCol) || !Number.isFinite(minRow) || !Number.isFinite(maxCol) || !Number.isFinite(maxRow)) {
      return null;
    }
    const cols = maxCol - minCol + 1;
    const rows = maxRow - minRow + 1;
    if (!(cols > 0) || !(rows > 0) || cols > maxCells || rows > maxCells || cols * rows > maxCells) return null;
    const keys: string[] = [];
    for (let col = minCol; col <= maxCol; col += 1) {
      for (let row = minRow; row <= maxRow; row += 1) keys.push(cellKey(col, row));
    }
    return keys;
  }

  function upsert(id: string, rect: WorldRect): void {
    if (typeof id !== "string" || id.length === 0) return;
    version += 1;
    if (!isValidRect(rect)) {
      detach(id);
      return;
    }
    const previous = entries.get(id);
    const order = previous ? previous.order : nextOrder++;
    // Re-inserting the same geometry is a no-op apart from bumping nothing.
    if (previous && rectsEqual(previous.rect, rect)) return;
    detach(id);
    const rectCopy = cloneRect(rect);
    const cells = cellsFor(rectCopy);
    const entry: IndexedEntry = { id, rect: rectCopy, order, cells };
    entries.set(id, entry);
    if (cells === null) {
      oversized.add(id);
      return;
    }
    for (const key of cells) {
      let bucket = grid.get(key);
      if (!bucket) {
        bucket = new Set<string>();
        grid.set(key, bucket);
      }
      bucket.add(id);
    }
  }

  function remove(id: string): void {
    if (entries.has(id)) version += 1;
    detach(id);
  }

  function query(rect: WorldRect): string[] {
    if (!isValidRect(rect)) return [];
    if (entries.size === 0) return [];
    const minCol = Math.floor(rect.x / cellSize);
    const minRow = Math.floor(rect.y / cellSize);
    const maxCol = Math.ceil((rect.x + rect.w) / cellSize) - 1;
    const maxRow = Math.ceil((rect.y + rect.h) / cellSize) - 1;
    const cols = maxCol - minCol + 1;
    const rows = maxRow - minRow + 1;
    const cellCount = cols > 0 && rows > 0 ? cols * rows : 0;
    const candidates = new Set<string>();
    if (cellCount > 0 && cellCount <= entries.size) {
      for (let col = minCol; col <= maxCol; col += 1) {
        for (let row = minRow; row <= maxRow; row += 1) {
          const bucket = grid.get(cellKey(col, row));
          if (!bucket) continue;
          bucket.forEach((id) => candidates.add(id));
        }
      }
      oversized.forEach((id) => candidates.add(id));
    } else {
      // Very wide queries (or a sparse grid) are cheaper by scanning stored entries.
      entries.forEach((_entry, id) => candidates.add(id));
    }
    const matches: IndexedEntry[] = [];
    candidates.forEach((id) => {
      const entry = entries.get(id);
      if (entry && worldRectsIntersect(entry.rect, rect)) matches.push(entry);
    });
    matches.sort((a, b) => a.order - b.order);
    return matches.map((entry) => entry.id);
  }

  return {
    insert: upsert,
    update: upsert,
    remove,
    query,
    clear(): void {
      grid.clear();
      oversized.clear();
      entries.clear();
      nextOrder = 0;
      version += 1;
    },
  };
}

export function queryVisibleIds(index: SpatialIndex, rect: WorldRect): string[] {
  return index.query(rect);
}
