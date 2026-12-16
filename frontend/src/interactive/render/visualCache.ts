/**
 * 轻量层视觉快照的有界 LRU 缓存（Phase 3B B）。无 DOM / Vue 实例。
 * 键 = boardId + cardId + 版本 + 尺寸；失效按 cardId / board 清理。
 */
import type { CardVisualSnapshot } from "./cardVisualModel";

const DEFAULT_MAX_ENTRIES = 256;

export class CardVisualCache {
  private readonly map = new Map<string, CardVisualSnapshot>();
  private readonly maxEntries: number;
  private disposed = false;
  private hitsCount = 0;
  private missesCount = 0;

  constructor(maxEntries?: number) {
    const requested = typeof maxEntries === "number" && Number.isFinite(maxEntries) ? Math.floor(maxEntries) : DEFAULT_MAX_ENTRIES;
    this.maxEntries = Math.max(1, requested);
  }

  get(key: string): CardVisualSnapshot | undefined {
    if (this.disposed) return undefined;
    const found = this.map.get(key);
    if (!found) { this.missesCount += 1; return undefined; }
    this.hitsCount += 1;
    // LRU：重新插入到末尾
    this.map.delete(key);
    this.map.set(key, found);
    return found;
  }

  set(key: string, snapshot: CardVisualSnapshot): void {
    if (this.disposed || !key) return;
    if (this.map.has(key)) this.map.delete(key);
    this.map.set(key, snapshot);
    while (this.map.size > this.maxEntries) {
      const oldest = this.map.keys().next().value as string | undefined;
      if (oldest === undefined) break;
      this.map.delete(oldest);
    }
  }

  invalidateCard(cardId: string): void {
    if (!cardId) return;
    for (const [key, snapshot] of this.map) {
      if (snapshot.cardId === cardId) this.map.delete(key);
    }
    // 也按 key 结构中的 cardId 匹配（board\x01card\x01...）
    const needle = "\u0001" + cardId + "\u0001";
    for (const key of Array.from(this.map.keys())) {
      if (key.includes(needle)) this.map.delete(key);
    }
  }

  clearBoard(boardId?: string): void {
    if (boardId === undefined) { this.map.clear(); return; }
    for (const [key, snapshot] of this.map) {
      if (snapshot.boardId === boardId || key.startsWith(boardId + "\u0001")) this.map.delete(key);
    }
  }

  size(): number { return this.map.size; }

  dispose(): void {
    this.disposed = true;
    this.map.clear();
  }

  /** 只读调试统计（可选；测试 LRU 命中用）。 */
  stats(): { size: number; maxEntries: number; hits: number; misses: number } {
    return { size: this.map.size, maxEntries: this.maxEntries, hits: this.hitsCount, misses: this.missesCount };
  }
}
