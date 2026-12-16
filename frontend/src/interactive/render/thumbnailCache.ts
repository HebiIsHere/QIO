/**
 * [Phase 3B Agent C] 有界缩略图缓存：按 resource.bytes 计费的 LRU + 引用计数 Lease。
 *
 * 纯内存对象：不 import vue / store / DOM；CloseableBitmap 的 close 由调用方提供的资源实现。
 * 约束：
 *  - 超出 byteBudget 时按 LRU 淘汰**非 pinned** 条目；被租约占用的资源绝不 close，
 *    直到最后一个引用释放或 cache.dispose()。
 *  - 同一 key 重复 put 时，新资源替换旧资源；旧资源等旧租约全部释放后恰好 close 一次，
 *    当前资源绝不会被这次替换误关。put 返回的新租约同 acquire 一样计一份引用。
 *  - 所有释放（release / invalidateBoard / clear / dispose）幂等；坏 / 无效 key 隔离。
 *  - 不缓存完整原图字节：只有解码后的缩略位图，且随时按预算淘汰。
 */

export type ThumbnailTier = 64 | 128 | 256 | 512 | 1024 | 2048;

export interface ThumbnailCacheKey {
  boardId: string;
  attachmentId: string;
  attachmentVersion: string;
  resolutionTier: ThumbnailTier;
}

/** 默认缩略图缓存字节预算（32 MiB）。 */
export const DEFAULT_THUMBNAIL_BYTE_BUDGET = 32 * 1024 * 1024;
/** 默认并发解码数。 */
export const DEFAULT_MAX_CONCURRENT_DECODES = 2;

export const THUMBNAIL_TIERS: readonly ThumbnailTier[] = [64, 128, 256, 512, 1024, 2048];
const TIER_SET: ReadonlySet<number> = new Set<number>(THUMBNAIL_TIERS);

function safeNumber(value: unknown): number {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : 0;
}

/**
 * 当前显示宽度（CSS 像素）× DPR，向上找到够用的档位；有原图宽度时最高不超过原图。
 * 非法输入安全收敛（显示宽度 <=0/NaN → 最小档；dpr 非法 → 1；sourceWidth 非法当作未知）。
 */
export function thumbnailTierFor(displayWidthCss: number, dpr = 1, sourceWidth?: number): ThumbnailTier {
  const css = Math.max(0, safeNumber(displayWidthCss));
  const density = safeNumber(dpr) > 0 ? safeNumber(dpr) : 1;
  const source = safeNumber(sourceWidth);
  // 若知道原图宽度：任何档位都不得超过原图（不能放大）；最接近但不大于原图的最大档位。
  let maxTier: ThumbnailTier = 2048;
  if (source > 0) {
    maxTier = 64;
    for (const tier of THUMBNAIL_TIERS) {
      if (tier <= source) maxTier = tier;
    }
  }
  let needed = css * density;
  if (source > 0) needed = Math.min(needed, source);
  for (const tier of THUMBNAIL_TIERS) {
    if (tier >= needed && tier <= maxTier) return tier;
  }
  return maxTier;
}

function validKey(key: ThumbnailCacheKey | null | undefined): key is ThumbnailCacheKey {
  if (!key || typeof key !== "object") return false;
  const b = key.boardId;
  const a = key.attachmentId;
  const v = key.attachmentVersion;
  if (typeof b !== "string" || !b.trim()) return false;
  if (typeof a !== "string" || !a.trim()) return false;
  if (typeof v !== "string" && typeof v !== "number") return false;
  if (String(v).trim() === "") return false;
  if (!TIER_SET.has(key.resolutionTier as number)) return false;
  return true;
}

function part(value: unknown): string {
  return typeof value === "string" || typeof value === "number" ? String(value).trim() : "";
}

function encode(...parts: unknown[]): string {
  return parts.map((value) => part(value).replace(/\\/g, "\\\\").replace(/\u001f/g, "\\u001f")).join("\u001f");
}

function keyFields(key: ThumbnailCacheKey): { boardId: string; attachmentId: string; attachmentVersion: string; resolutionTier: ThumbnailTier } {
  return {
    boardId: key.boardId.trim(),
    attachmentId: String(key.attachmentId ?? "").trim(),
    attachmentVersion: String(key.attachmentVersion ?? "").trim(),
    resolutionTier: key.resolutionTier,
  };
}

/** 稳定键：四段字段分别转义后用 \u001f 分隔，不会因字段里含分隔字符而碰撞。 */
export function thumbnailCacheKey(key: ThumbnailCacheKey): string {
  const k = keyFields(key);
  return encode(k.boardId, k.attachmentId, k.attachmentVersion, k.resolutionTier);
}

export interface ThumbnailResource {
  source: CanvasImageSource;
  width: number;
  height: number;
  bytes: number;
  close?: () => void;
}

export interface ThumbnailStats {
  entries: number;
  bytes: number;
  pinned: number;
  hits: number;
  misses: number;
  evictions: number;
  closed: number;
}

export interface ThumbnailLease {
  readonly key: string;
  readonly source: CanvasImageSource;
  readonly width: number;
  readonly height: number;
  readonly released: boolean;
  release(): void;
}

interface Entry {
  key: string;
  boardId: string;
  resource: ThumbnailResource;
  refs: number;
  /** 是否仍在缓存表里（被替换或 invalidate 后 false，只等租约归零关闭）。 */
  resident: boolean;
  closed: boolean;
  /** 被替换后等待旧租约关闭。 */
  retired: boolean;
  leases: LeaseImpl[];
}

class LeaseImpl implements ThumbnailLease {
  released = false;
  constructor(
    private readonly cache: ThumbnailCache,
    readonly key: string,
    readonly entry: Entry,
  ) {}
  get source(): CanvasImageSource {
    return this.entry.resource.source;
  }
  get width(): number {
    return this.entry.resource.width;
  }
  get height(): number {
    return this.entry.resource.height;
  }
  release(): void {
    this.cache.release(this);
  }
}

function validateResource(res: ThumbnailResource): string | null {
  if (!res || typeof res !== "object") return "resource";
  if (res.source === null || res.source === undefined) return "source";
  if (!(typeof res.width === "number" && Number.isFinite(res.width) && res.width > 0)) return "width";
  if (!(typeof res.height === "number" && Number.isFinite(res.height) && res.height > 0)) return "height";
  if (!(typeof res.bytes === "number" && Number.isFinite(res.bytes) && res.bytes >= 0)) return "bytes";
  if (res.close !== undefined && typeof res.close !== "function") return "close";
  return null;
}

export class ThumbnailCache {
  private readonly entries = new Map<string, Entry>();
  private readonly doors = new WeakSet<LeaseImpl>();
  private readonly byteBudget: number;
  private hits = 0;
  private misses = 0;
  private evictions = 0;
  private closed = 0;
  private disposed = false;

  constructor(options: { byteBudget?: number } = {}) {
    const raw = options?.byteBudget;
    const budget = safeNumber(raw);
    this.byteBudget = raw === undefined ? DEFAULT_THUMBNAIL_BYTE_BUDGET : Math.max(0, budget);
  }

  acquire(key: ThumbnailCacheKey): ThumbnailLease | null {
    if (this.disposed || !validKey(key)) {
      this.misses += 1;
      return null;
    }
    const entryKey = thumbnailCacheKey(key);
    const entry = this.entries.get(entryKey);
    if (!entry) {
      this.misses += 1;
      return null;
    }
    // LRU：Map 插入顺序 = 最近使用顺序；重新插入把命中项移到末尾。
    this.entries.delete(entryKey);
    this.entries.set(entryKey, entry);
    this.hits += 1;
    return this.lease(entry);
  }

  put(key: ThumbnailCacheKey, resource: ThumbnailResource): ThumbnailLease {
    if (this.disposed) throw new Error("ThumbnailCache 已释放");
    if (!validKey(key)) throw new Error("ThumbnailCache: 无效的缓存键");
    const invalid = validateResource(resource);
    if (invalid) throw new Error("ThumbnailCache: 无效的资源（" + invalid + "）");
    const entryKey = thumbnailCacheKey(key);
    const previous = this.entries.get(entryKey);
    if (previous && previous.resource === resource) {
      // 同一个资源重复登记：不替换、不关闭，只新增一份租约。
      this.entries.delete(entryKey);
      this.entries.set(entryKey, previous);
      return this.lease(previous);
    }
    if (previous) this.retire(previous, entryKey);
    const entry: Entry = {
      key: entryKey,
      boardId: keyFields(key).boardId,
      resource,
      refs: 0,
      resident: true,
      closed: false,
      retired: false,
      leases: [],
    };
    this.entries.delete(entryKey);
    this.entries.set(entryKey, entry);
    // 先建立 put 返回的租约再按预算淘汰：新条目是 pinned，不会被自己刚插入的 put 淘汰。
    const lease = this.lease(entry);
    this.evictToBudget();
    return lease;
  }

  private lease(entry: Entry): ThumbnailLease {
    entry.refs += 1;
    const lease = new LeaseImpl(this, entry.key, entry);
    entry.leases.push(lease);
    this.doors.add(lease);
    return lease;
  }

  release(lease: ThumbnailLease): void {
    if (!(lease instanceof LeaseImpl) || !this.doors.has(lease)) return;
    const entry = lease.entry;
    if (lease.released) return;
    lease.released = true;
    entry.refs -= 1;
    if (entry.refs > 0) {
      this.evictToBudget();
      return;
    }
    // 所有租约释放了：若它仍是缓存里的现役条目，留在 LRU 里按预算受淘汰；否则关闭。
    if (entry.resident && this.entries.get(entry.key) === entry && !this.disposed) {
      this.evictToBudget();
      return;
    }
    this.closeEntry(entry);
  }

  /** 从现役表里摘除；由引用计数决定何时真正关闭。 */
  private retire(entry: Entry, entryKey: string): void {
    entry.resident = false;
    entry.retired = true;
    if (this.entries.get(entryKey) === entry) this.entries.delete(entryKey);
    if (entry.refs <= 0) this.closeEntry(entry);
  }

  private evictToBudget(): void {
    if (this.disposed) return;
    let bytes = this.currentBytes();
    if (bytes <= this.byteBudget) return;
    for (const [key, entry] of [...this.entries.entries()]) {
      if (bytes <= this.byteBudget) break;
      if (entry.refs > 0) continue;
      this.entries.delete(key);
      entry.resident = false;
      this.evictions += 1;
      bytes -= entry.resource.bytes;
      this.closeEntry(entry);
    }
  }

  private currentBytes(): number {
    let total = 0;
    for (const entry of this.entries.values()) total += entry.resource.bytes;
    return total;
  }

  private closeEntry(entry: Entry): void {
    if (entry.closed) return;
    entry.closed = true;
    this.closed += 1;
    try {
      entry.resource.close?.();
    } catch {
      /* 关闭失败不影响其余资源释放 */
    }
  }

  peek(key: ThumbnailCacheKey): CanvasImageSource | null {
    if (this.disposed || !validKey(key)) return null;
    const entry = this.entries.get(thumbnailCacheKey(key));
    return entry ? entry.resource.source : null;
  }

  invalidateBoard(boardId: string): void {
    if (typeof boardId !== "string" || !boardId.trim()) return;
    const target = boardId.trim();
    for (const [key, entry] of [...this.entries.entries()]) {
      if (entry.boardId !== target) continue;
      this.retire(entry, key);
    }
  }

  /** 只清目标 board + attachment + version 的全部档位（卡删除 / 版本变化）。 */
  invalidateAttachment(boardId: string, attachmentId: string, attachmentVersion: string): void {
    const b = part(boardId);
    const a = part(attachmentId);
    const v = part(attachmentVersion);
    if (!b || !a || !v) return;
    const prefix = encode(b, a, v) + "\u001f";
    for (const [key, entry] of [...this.entries.entries()]) {
      if (key.startsWith(prefix)) this.retire(entry, key);
    }
  }

  clear(): void {
    for (const [key, entry] of [...this.entries.entries()]) {
      this.retire(entry, key);
    }
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.clear();
  }

  stats(): ThumbnailStats {
    let bytes = 0;
    let pinned = 0;
    for (const entry of this.entries.values()) {
      bytes += entry.resource.bytes;
      if (entry.refs > 0) pinned += 1;
    }
    return { entries: this.entries.size, bytes, pinned, hits: this.hits, misses: this.misses, evictions: this.evictions, closed: this.closed };
  }
}