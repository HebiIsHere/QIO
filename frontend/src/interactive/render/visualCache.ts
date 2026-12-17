/**
 * 轻量层视觉快照的有界 LRU 缓存（Phase 3B B；R5 §10.6 有界按成本管理）。无 DOM / Vue 实例。
 * 键 = boardId + cardId + 版本 + 尺寸；失效按 cardId / board 清理。
 *
 * R5 观察到的问题：默认容量 256 时，1,000–2,000 张卡全部轻量可见会在每帧循环淘汰
 *（每帧 1,000 次 miss、重新 Markdown 解析 / 换行），所以容量必须能覆盖「一屏轻量卡」；
 * 但不能改成无限缓存：
 *   - 张数上限：base（默认 256，测试可注入）→ 按本帧轻量卡数量 ensureCapacity 增长，
 *     封顶 HARD_MAX_ENTRIES（8192）；
 *   - 成本上限：每份快照按「行数 × 24 + 文本字符数」估算内存成本（字节），总成本超过
 *     maxCost（默认 24 MiB）时优先淘汰最久未用（LRU）的条目，便宜 / 常用的自然留到最后；
 *   - 切板 clearBoard / 卸载 dispose 全清，缓存键含 boardId，绝不跨板复用。
 */
import type { CardVisualSnapshot } from "./cardVisualModel";

const DEFAULT_MAX_ENTRIES = 256;
const DEFAULT_HARD_MAX_ENTRIES = 8192;
const DEFAULT_MAX_COST = 24 * 1024 * 1024;
const MIN_ENTRY_COST = 96;

/** 估算一份快照的常驻成本（字节）：结构固定开销 + 每行 + 文本字符（UTF-16 两字节）。 */
export function visualSnapshotCost(snapshot: CardVisualSnapshot | null | undefined): number {
  let cost = MIN_ENTRY_COST;
  const lines = snapshot?.lines;
  if (!Array.isArray(lines)) return cost;
  cost += lines.length * 24;
  for (const line of lines) {
    const text = line?.text;
    if (typeof text === "string") cost += text.length * 2;
  }
  return cost;
}

export interface CardVisualCacheOptions {
  /** 容量硬上限（张数）；ensureCapacity 最多长到这里。 */
  hardMaxEntries?: number;
  /** 总估算成本上限（字节）；超出后按 LRU 淘汰。 */
  maxCost?: number;
}

export class CardVisualCache {
  private readonly map = new Map<string, CardVisualSnapshot>();
  private readonly costs = new Map<string, number>();
  private readonly baseMaxEntries: number;
  private maxEntries: number;
  private readonly hardMaxEntries: number;
  private readonly maxCost: number;
  private totalCost = 0;
  private disposed = false;
  private hitsCount = 0;
  private missesCount = 0;
  private evictionsCount = 0;

  constructor(maxEntries?: number, options?: CardVisualCacheOptions) {
    const requested = typeof maxEntries === "number" && Number.isFinite(maxEntries) ? Math.floor(maxEntries) : DEFAULT_MAX_ENTRIES;
    this.baseMaxEntries = Math.max(1, requested);
    this.maxEntries = this.baseMaxEntries;
    const hard = options?.hardMaxEntries;
    this.hardMaxEntries = Math.max(this.baseMaxEntries, typeof hard === "number" && Number.isFinite(hard) ? Math.floor(hard) : DEFAULT_HARD_MAX_ENTRIES);
    const cost = options?.maxCost;
    this.maxCost = typeof cost === "number" && Number.isFinite(cost) && cost > 0 ? cost : DEFAULT_MAX_COST;
  }

  /** 按本帧真正需要的条目数扩容（有界）：一屏 1,000–2,000 张轻量卡不必循环淘汰，但不会无限增长。 */
  ensureCapacity(requiredEntries: number): void {
    if (this.disposed) return;
    const required = Number.isFinite(requiredEntries) ? Math.ceil(requiredEntries) : 0;
    if (required <= this.maxEntries) return;
    const withHeadroom = Math.ceil(required * 1.25) + 16;
    this.maxEntries = Math.min(this.hardMaxEntries, Math.max(this.maxEntries, withHeadroom));
    this.evictOverflow();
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
    if (this.map.has(key)) {
      this.removeKey(key);
      this.map.delete(key);
    }
    this.map.set(key, snapshot);
    const cost = visualSnapshotCost(snapshot);
    this.costs.set(key, cost);
    this.totalCost += cost;
    this.evictOverflow();
  }

  private removeKey(key: string): void {
    const cost = this.costs.get(key);
    if (cost !== undefined) {
      this.totalCost = Math.max(0, this.totalCost - cost);
      this.costs.delete(key);
    }
  }

  private deleteKey(key: string): void {
    this.removeKey(key);
    this.map.delete(key);
  }

  private evictOverflow(): void {
    while (this.map.size > this.maxEntries || (this.totalCost > this.maxCost && this.map.size > 1)) {
      const oldest = this.map.keys().next().value as string | undefined;
      if (oldest === undefined) break;
      this.deleteKey(oldest);
      this.evictionsCount += 1;
    }
  }

  invalidateCard(cardId: string): void {
    if (!cardId) return;
    for (const [key, snapshot] of this.map) {
      if (snapshot.cardId === cardId) this.deleteKey(key);
    }
    // 也按 key 结构中的 cardId 匹配（board\x01card\x01...）
    const needle = "\u0001" + cardId + "\u0001";
    for (const key of Array.from(this.map.keys())) {
      if (key.includes(needle)) this.deleteKey(key);
    }
  }

  clearBoard(boardId?: string): void {
    if (boardId === undefined) { this.map.clear(); this.costs.clear(); this.totalCost = 0; return; }
    for (const [key, snapshot] of this.map) {
      if (snapshot.boardId === boardId || key.startsWith(boardId + "\u0001")) this.deleteKey(key);
    }
  }

  size(): number { return this.map.size; }

  dispose(): void {
    this.disposed = true;
    this.map.clear();
    this.costs.clear();
    this.totalCost = 0;
  }

  /** 只读调试统计（可选；测试 LRU 命中用）。 */
  stats(): { size: number; maxEntries: number; hardMaxEntries: number; hits: number; misses: number; evictions: number; cost: number; maxCost: number } {
    return {
      size: this.map.size,
      maxEntries: this.maxEntries,
      hardMaxEntries: this.hardMaxEntries,
      hits: this.hitsCount,
      misses: this.missesCount,
      evictions: this.evictionsCount,
      cost: this.totalCost,
      maxCost: this.maxCost,
    };
  }
}
