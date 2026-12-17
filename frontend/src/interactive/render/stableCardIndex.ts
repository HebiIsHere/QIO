/**
 * 稳定卡片索引 + 手势 transient 覆盖（R5 §10.3，纯数据结构，无 Vue / DOM）。
 *
 * - 稳定索引保存最近一次有效「正式板面几何」（renderedCards × cardRect），只在板面状态变化时同步；
 * - 拖动 / 尺寸预览 / 组缩放只写 transientFrames（受影响对象），查询时覆盖到候选结果上：
 *   被拖离旧位置的 id 不会用旧几何误判可见，被拖入查询框的新位置也会补进候选；
 * - 同步是增量的：相同矩形零更新；只有新增 / 少卡时才做一次删除扫描，不为整板分配 keys 数组；
 * - 查询保持正式顺序（renderedCards 下标），返回普通数组，不改输入、不暴露内部可变状态。
 */
import type { WorldRect } from "../viewport";
import { createSpatialIndex, rectsEqual, type SpatialIndex } from "./spatialIndex";
import { worldRectsIntersect } from "./viewportCulling";

export interface StableCardRect {
  id: string;
  rect: WorldRect;
}

export interface StableCardIndexSyncStats {
  inserted: number;
  updated: number;
  removed: number;
  unchanged: number;
  scanned: number;
  entries: number;
}

export interface StableCardQueryOptions {
  /** 手势临时几何（id → 显示矩形）；只应包含真正受影响的卡片。 */
  overrides?: ReadonlyMap<string, WorldRect>;
  /** 必须保留的对象（交互 pin），即使不在查询框内。 */
  pinnedIds?: Iterable<string>;
  /** pinned 但不在稳定索引 / 覆盖表里时的显示几何回退（例如收起的成员）。 */
  fallbackRect?: (id: string) => WorldRect | null;
}

export interface StableCardIndexQueryStats {
  indexCandidates: number;
  overrideCandidates: number;
  pinnedFallbacks: number;
  result: number;
}

export interface StableCardIndex {
  readonly entries: ReadonlyMap<string, WorldRect>;
  readonly boardId: string;
  sync(boardId: string, rects: readonly StableCardRect[]): StableCardIndexSyncStats;
  query(rect: WorldRect, options?: StableCardQueryOptions): StableCardRect[];
  clear(): void;
  stats(): StableCardIndexSyncStats & StableCardIndexQueryStats & { queries: number };
}

export function createStableCardIndex(options?: { cellSize?: number; maxCellsPerObject?: number; spatialIndex?: SpatialIndex }): StableCardIndex {
  const index = options?.spatialIndex ?? createSpatialIndex({ cellSize: options?.cellSize ?? 512, maxCellsPerObject: options?.maxCellsPerObject ?? 64 });
  const rects = new Map<string, WorldRect>();
  const order = new Map<string, number>();
  const seen = new Set<string>();
  const removed: string[] = [];
  let boardId = "";
  let lastSync: StableCardIndexSyncStats = { inserted: 0, updated: 0, removed: 0, unchanged: 0, scanned: 0, entries: 0 };
  let queryStats: StableCardIndexQueryStats = { indexCandidates: 0, overrideCandidates: 0, pinnedFallbacks: 0, result: 0 };
  let queries = 0;

  function reset(): void {
    index.clear();
    rects.clear();
    order.clear();
    lastSync = { inserted: 0, updated: 0, removed: 0, unchanged: 0, scanned: 0, entries: 0 };
  }

  function sync(nextBoardId: string, nextRects: readonly StableCardRect[]): StableCardIndexSyncStats {
    if (boardId !== nextBoardId) {
      reset();
      boardId = nextBoardId;
    }
    const beforeSize = rects.size;
    let inserted = 0;
    let updated = 0;
    let unchanged = 0;
    let scanned = 0;
    seen.clear();
    for (let pos = 0; pos < nextRects.length; pos += 1) {
      const item = nextRects[pos];
      seen.add(item.id);
      scanned += 1;
      if (order.get(item.id) !== pos) order.set(item.id, pos);
      const previous = rects.get(item.id);
      if (previous) {
        if (rectsEqual(previous, item.rect)) { unchanged += 1; continue; }
        index.update(item.id, item.rect);
        previous.x = item.rect.x; previous.y = item.rect.y; previous.w = item.rect.w; previous.h = item.rect.h;
        updated += 1;
        continue;
      }
      index.insert(item.id, item.rect);
      rects.set(item.id, { x: item.rect.x, y: item.rect.y, w: item.rect.w, h: item.rect.h });
      inserted += 1;
    }
    let removedCount = 0;
    // 只有新增或总数变少时，才可能存在需要移除的 id；删除扫描不计入正常逐帧路径。
    if (inserted > 0 || nextRects.length < beforeSize) {
      removed.length = 0;
      rects.forEach((_rect, id) => { if (!seen.has(id)) removed.push(id); });
      for (const id of removed) {
        index.remove(id);
        rects.delete(id);
        order.delete(id);
        scanned += 1;
      }
      removedCount = removed.length;
      removed.length = 0;
    }
    seen.clear();
    lastSync = { inserted, updated, removed: removedCount, unchanged, scanned, entries: rects.size };
    return lastSync;
  }

  function query(rect: WorldRect, queryOptions?: StableCardQueryOptions): StableCardRect[] {
    queries += 1;
    const overrides = queryOptions?.overrides;
    const out: StableCardRect[] = [];
    const included = new Set<string>();
    const indexHits = index.query(rect);
    let overrideCandidates = 0;
    let pinnedFallbacks = 0;
    for (const id of indexHits) {
      const display = overrides?.get(id) ?? rects.get(id);
      if (!display || !worldRectsIntersect(display, rect)) continue;
      included.add(id);
      out.push({ id, rect: display });
    }
    if (overrides && overrides.size) {
      for (const [id, display] of overrides) {
        if (included.has(id)) continue;
        if (!display || !worldRectsIntersect(display, rect)) continue;
        included.add(id);
        overrideCandidates += 1;
        out.push({ id, rect: display });
      }
    }
    const pinned = queryOptions?.pinnedIds;
    if (pinned) {
      for (const id of pinned) {
        if (included.has(id)) continue;
        included.add(id);
        const display = overrides?.get(id) ?? rects.get(id);
        if (display) { out.push({ id, rect: display }); continue; }
        const fallback = queryOptions?.fallbackRect ? queryOptions.fallbackRect(id) : null;
        if (fallback) { pinnedFallbacks += 1; out.push({ id, rect: fallback }); }
      }
    }
    out.sort((a, b) => (order.get(a.id) ?? 0) - (order.get(b.id) ?? 0));
    queryStats = { indexCandidates: indexHits.length, overrideCandidates, pinnedFallbacks, result: out.length };
    return out;
  }

  return {
    get entries() { return rects; },
    get boardId() { return boardId; },
    sync,
    query,
    clear() {
      reset();
      boardId = "";
      queries = 0;
      queryStats = { indexCandidates: 0, overrideCandidates: 0, pinnedFallbacks: 0, result: 0 };
    },
    stats() { return { ...lastSync, ...queryStats, queries }; },
  };
}
