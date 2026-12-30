// @vitest-environment node
/**
 * [Phase 3B Agent C] ThumbnailCache：按字节预算、引用计数 Lease、LRU 淘汰与幂等释放。
 * 纯假资源（{ source, width, height, bytes, close }），不触网、不触 DOM。
 */
import { describe, expect, it } from "vitest";
import {
  DEFAULT_MAX_CONCURRENT_DECODES,
  DEFAULT_THUMBNAIL_BYTE_BUDGET,
  ThumbnailCache,
  thumbnailCacheKey,
  thumbnailTierFor,
} from "../thumbnailCache";
import type { ThumbnailCacheKey, ThumbnailResource } from "../thumbnailCache";

function key(over: Partial<ThumbnailCacheKey> = {}): ThumbnailCacheKey {
  return { boardId: "b1", attachmentId: "a1", attachmentVersion: "v1", resolutionTier: 128, ...over };
}

interface FakeResource extends ThumbnailResource {
  closed: number;
}
function resource(bytes = 100, options: { width?: number; height?: number; closeThrows?: boolean } = {}): FakeResource {
  const res: FakeResource = {
    source: { fake: Math.random() } as unknown as CanvasImageSource,
    width: options.width ?? 64,
    height: options.height ?? 64,
    bytes,
    closed: 0,
    close() {
      res.closed += 1;
      if (options.closeThrows) throw new Error("close boom");
    },
  };
  return res;
}

describe("thumbnailTierFor", () => {
  it("按 CSS 显示宽度与 DPR 取最小够用的档位", () => {
    expect(thumbnailTierFor(0.1)).toBe(64);
    expect(thumbnailTierFor(64)).toBe(64);
    expect(thumbnailTierFor(64.01)).toBe(128);
    expect(thumbnailTierFor(100)).toBe(128);
    expect(thumbnailTierFor(100, 2)).toBe(256);
    expect(thumbnailTierFor(300, 1)).toBe(512);
    expect(thumbnailTierFor(1025)).toBe(2048);
    expect(thumbnailTierFor(10_000)).toBe(2048);
    expect(thumbnailTierFor(10_000, 1, 2048)).toBe(2048);
  });

  it("有原图宽度时不超过原图：最高档不大于原图宽度", () => {
    expect(thumbnailTierFor(900, 1, 1024)).toBe(1024);
    expect(thumbnailTierFor(900, 1, 1000)).toBe(512);
    expect(thumbnailTierFor(900, 1, 800)).toBe(512);
    expect(thumbnailTierFor(900, 1, 300)).toBe(256);
    expect(thumbnailTierFor(100, 2, 150)).toBe(128);
    expect(thumbnailTierFor(100, 2, 40)).toBe(64);
  });

  it("非法 / 缺失输入安全收敛", () => {
    expect(thumbnailTierFor(Number.NaN)).toBe(64);
    expect(thumbnailTierFor(-100)).toBe(64);
    expect(thumbnailTierFor(100, 0)).toBe(128);
    expect(thumbnailTierFor(100, Number.NaN)).toBe(128);
    expect(thumbnailTierFor(300, 1, -5)).toBe(512);
    expect(thumbnailTierFor(300, 1, Number.NaN)).toBe(512);
  });
});

describe("thumbnailCacheKey", () => {
  it("含 boardId + attachmentId + attachmentVersion + tier，且能区分每一项", () => {
    const base = thumbnailCacheKey(key());
    expect(base).toContain("b1");
    expect(base).toContain("a1");
    expect(base).toContain("v1");
    expect(base).toContain("128");
    expect(thumbnailCacheKey(key({ boardId: "b2" }))).not.toBe(base);
    expect(thumbnailCacheKey(key({ attachmentId: "a2" }))).not.toBe(base);
    expect(thumbnailCacheKey(key({ attachmentVersion: "v2" }))).not.toBe(base);
    expect(thumbnailCacheKey(key({ resolutionTier: 256 }))).not.toBe(base);
  });

  it("分隔符 / 引号 / 空格不会制造键碰撞", () => {
    expect(thumbnailCacheKey(key({ boardId: "a|b", attachmentId: "c" })))
      .not.toBe(thumbnailCacheKey(key({ boardId: "a", attachmentId: "b|c" })));
    expect(thumbnailCacheKey(key({ attachmentVersion: "1\"2" })))
      .not.toBe(thumbnailCacheKey(key({ attachmentVersion: "1\\\"2" })));
  });
});

describe("ThumbnailCache：有界 LRU + 引用计数 Lease", () => {
  it("默认预算与默认并发常量符合契约", () => {
    expect(DEFAULT_THUMBNAIL_BYTE_BUDGET).toBe(32 * 1024 * 1024);
    expect(DEFAULT_MAX_CONCURRENT_DECODES).toBe(2);
  });

  it("未命中返回 null，put 后 acquire 命中同一个 source", () => {
    const cache = new ThumbnailCache();
    expect(cache.acquire(key())).toBeNull();
    const res = resource();
    const lease = cache.put(key(), res);
    expect(lease.source).toBe(res.source);
    expect(lease.width).toBe(64);
    expect(lease.height).toBe(64);
    expect(lease.released).toBe(false);
    const again = cache.acquire(key())!;
    expect(again.source).toBe(res.source);
    expect(cache.peek(key())).toBe(res.source);
    expect(cache.stats()).toMatchObject({ entries: 1, bytes: 100, pinned: 1, hits: 1, misses: 1 });
    lease.release();
    again.release();
    expect(res.closed).toBe(0);
    cache.dispose();
  });

  it("peek 不计数、不改变 LRU 顺序，也不占用租约", () => {
    const cache = new ThumbnailCache({ byteBudget: 200 });
    const a = resource(100);
    const b = resource(100);
    const c = resource(100);
    const la = cache.put(key({ attachmentId: "a" }), a);
    const lb = cache.put(key({ attachmentId: "b" }), b);
    la.release();
    lb.release();
    expect(cache.peek(key({ attachmentId: "a" }))).toBe(a.source);
    expect(cache.peek(key({ attachmentId: "a" }))).toBe(a.source);
    const before = cache.stats();
    expect(cache.peek(key({ attachmentId: "a" }))).toBe(a.source);
    expect(cache.stats()).toEqual(before);
    // 未被 peek 改龄：a 仍是最老，再 put c 应淘汰 a
    cache.put(key({ attachmentId: "c" }), c);
    expect(cache.peek(key({ attachmentId: "a" }))).toBeNull();
    expect(a.closed).toBe(1);
    expect(cache.peek(key({ attachmentId: "b" }))).toBe(b.source);
    cache.dispose();
  });

  it("acquire 刷新 LRU 近用度：最近命名的旧项保留，最久未用者先淘汰", () => {
    const cache = new ThumbnailCache({ byteBudget: 300 });
    const a = resource(100);
    const b = resource(100);
    const c = resource(100);
    const ka = key({ attachmentId: "a" });
    const kb = key({ attachmentId: "b" });
    const kc = key({ attachmentId: "c" });
    cache.put(ka, a).release();
    cache.put(kb, b).release();
    cache.put(kc, c).release();
    const hit = cache.acquire(ka)!;
    hit.release();
    const next = resource(100);
    cache.put(key({ attachmentId: "d" }), next).release();
    expect(cache.peek(ka)).toBe(a.source);
    expect(cache.peek(kc)).toBe(c.source);
    expect(cache.peek(kb)).toBeNull();
    expect(b.closed).toBe(1);
    expect(a.closed).toBe(0);
    expect(c.closed).toBe(0);
    expect(cache.stats()).toMatchObject({ entries: 3, bytes: 300 });
    cache.dispose();
    expect(a.closed + b.closed + c.closed + next.closed).toBe(4);
  });

  it("仍被引用的条目不能被淘汰或关闭；最后一个 release 后才淘汰关闭并回收", () => {
    const cache = new ThumbnailCache({ byteBudget: 200 });
    const a = resource(100);
    const b = resource(100);
    const c = resource(100);
    const l1 = cache.put(key({ attachmentId: "a" }), a);
    const l2 = cache.acquire(key({ attachmentId: "a" }))!;
    expect(l1.released).toBe(false);
    expect(l2.released).toBe(false);
    const lb = cache.put(key({ attachmentId: "b" }), b);
    const lc = cache.put(key({ attachmentId: "c" }), c);
    // 三个条目都还被租约引用：即使超预算也不能淘汰 / 关闭。
    expect(cache.stats()).toMatchObject({ entries: 3, bytes: 300, pinned: 3 });
    expect([a.closed, b.closed, c.closed]).toEqual([0, 0, 0]);
    // b 解除引用后立刻按预算淘汰它（a 仍 pinned 不能被淘汰），c 仍 pinned 保留。
    lb.release();
    expect(b.closed).toBe(1);
    expect(cache.stats()).toMatchObject({ entries: 2, bytes: 200, pinned: 2 });
    expect(cache.peek(key({ attachmentId: "a" }))).toBe(a.source);
    expect(cache.peek(key({ attachmentId: "b" }))).toBeNull();
    expect(cache.peek(key({ attachmentId: "c" }))).toBe(c.source);
    lb.release(); // 重复 release 幂等
    expect(b.closed).toBe(1);
    lc.release();
    expect(c.closed).toBe(0); // 仍在预算内，resident，等待淘汰或 dispose
    l1.release();
    expect(a.closed).toBe(0); // 还有 l2
    expect(cache.peek(key({ attachmentId: "a" }))).toBe(a.source);
    l2.release();
    expect(l2.released).toBe(true);
    expect(a.closed).toBe(0); // 预算内：resident 但不 pinned
    expect(cache.stats().pinned).toBe(0);
    // 下一次 put 才把它挤出预算：最久未用的 a 先淘汰关闭。
    const d = resource(100);
    const ld = cache.put(key({ attachmentId: "d" }), d);
    expect(a.closed).toBe(1);
    expect(c.closed).toBe(0);
    expect(cache.stats()).toMatchObject({ entries: 2, bytes: 200, pinned: 1 });
    expect(cache.peek(key({ attachmentId: "a" }))).toBeNull();
    l2.release();
    expect(a.closed).toBe(1);
    ld.release();
    cache.dispose();
    expect(c.closed).toBe(1);
    expect(d.closed).toBe(1);
    expect(a.closed).toBe(1);
  });

  it("release 使引用归零后按预算继续淘汰到有界", () => {
    const cache = new ThumbnailCache({ byteBudget: 150 });
    const a = resource(100);
    const b = resource(100);
    const la = cache.put(key({ attachmentId: "a" }), a);
    const lb = cache.put(key({ attachmentId: "b" }), b);
    expect(cache.stats().bytes).toBe(200); // 两项都 pinned 暂时超预算
    la.release();
    // a 解除引用后：淘汰最老的 a，留下 b（pinned）
    expect(a.closed).toBe(1);
    expect(cache.peek(key({ attachmentId: "a" }))).toBeNull();
    expect(cache.stats().bytes).toBe(100);
    lb.release();
    expect(b.closed).toBe(0);
    expect(cache.stats().bytes).toBe(100);
    cache.dispose();
  });

  it("同一 key 重复 put 替换旧资源：旧资源等旧租约释放后才关闭，当前资源不被误关", () => {
    const cache = new ThumbnailCache();
    const oldRes = resource(100);
    const newRes = resource(120);
    const oldLease = cache.put(key(), oldRes);
    const oldLease2 = cache.acquire(key())!;
    const newLease = cache.put(key(), newRes);
    expect(oldRes.closed).toBe(0);
    expect(cache.peek(key())).toBe(newRes.source);
    expect(cache.stats().entries).toBe(1);
    expect(cache.stats().bytes).toBe(120);
    oldLease.release();
    expect(oldRes.closed).toBe(0); // 还有 oldLease2
    expect(newRes.closed).toBe(0);
    oldLease2.release();
    expect(oldRes.closed).toBe(1); // 恰好一次
    expect(newRes.closed).toBe(0);
    expect(cache.peek(key())).toBe(newRes.source);
    newLease.release();
    expect(newRes.closed).toBe(0);
    cache.dispose();
    expect(newRes.closed).toBe(1);
    expect(oldRes.closed).toBe(1);
  });

  it("同一 key 对同一个 resource 再 put 不把当前资源关掉，也不双 close", () => {
    const cache = new ThumbnailCache();
    const res = resource(100);
    const l1 = cache.put(key(), res);
    const l2 = cache.put(key(), res);
    l1.release();
    expect(res.closed).toBe(0);
    expect(cache.peek(key())).toBe(res.source);
    l2.release();
    cache.dispose();
    expect(res.closed).toBe(1);
  });

  it("close 抛错不会打断缓存释放 / 清理流程", () => {
    const cache = new ThumbnailCache();
    const res = resource(100, { closeThrows: true });
    const lease = cache.put(key(), res);
    expect(() => lease.release()).not.toThrow();
    expect(() => cache.dispose()).not.toThrow();
    expect(() => cache.dispose()).not.toThrow();
    expect(res.closed).toBe(1);
  });

  it("坏 / 无效 key 与非法 resource 不污染缓存", () => {
    const cache = new ThumbnailCache();
    const badKeys: ThumbnailCacheKey[] = [
      key({ boardId: "" }),
      key({ boardId: "   " }),
      key({ attachmentId: "" }),
      key({ resolutionTier: 77 as never }),
      key({ attachmentVersion: undefined as never }),
    ];
    for (const bad of badKeys) {
      expect(cache.acquire(bad)).toBeNull();
      expect(cache.peek(bad)).toBeNull();
      expect(() => cache.put(bad, resource())).toThrow();
    }
    expect(() => cache.put(key(), { source: null as never, width: 10, height: 10, bytes: 10 })).toThrow();
    expect(() => cache.put(key(), { source: {} as never, width: 0, height: 10, bytes: 10 })).toThrow();
    expect(() => cache.put(key(), { source: {} as never, width: 10, height: 10, bytes: -1 })).toThrow();
    expect(() => cache.put(key(), { source: {} as never, width: 10, height: 10, bytes: Number.NaN })).toThrow();
    expect(cache.stats()).toMatchObject({ entries: 0, bytes: 0, pinned: 0, hits: 0 });
    cache.dispose();
  });

  it("invalidateBoard 只清目标板：pinned 延迟关闭，重复调用幂等", () => {
    const cache = new ThumbnailCache();
    const a1 = resource(100);
    const a2 = resource(100);
    const b1 = resource(100);
    const la1 = cache.put(key({ boardId: "b1", attachmentId: "a1" }), a1);
    const la2 = cache.put(key({ boardId: "b1", attachmentId: "a1" }), a2); // 替换旧资源
    lo2: {
      // 只用来保持原租约对象不被 lint 误判；替换后旧资源待释放
    }
    cache.put(key({ boardId: "b2", attachmentId: "a1" }), b1).release();
    expect(cache.stats().entries).toBe(2);
    cache.invalidateBoard("b1");
    expect(cache.stats().entries).toBe(1);
    expect(cache.peek(key({ boardId: "b2", attachmentId: "a1" }))).toBe(b1.source);
    expect(b1.closed).toBe(0);
    expect(a2.closed).toBe(0);
    cache.invalidateBoard("b1");
    cache.invalidateBoard("unknown");
    la1.release();
    la2.release();
    expect(a2.closed).toBe(1);
    expect(cache.stats().entries).toBe(1);
    cache.dispose();
    expect(b1.closed).toBe(1);
  });

  it("invalidateAttachment 只按 board+attachment+version 清掉全部档位，其它板和版本保留", () => {
    const cache = new ThumbnailCache();
    const v1lo = resource(100);
    const v1hi = resource(100);
    const v1other = resource(100);
    const v2 = resource(100);
    const otherBoard = resource(100);
    const l1 = cache.put(key({ resolutionTier: 128, attachmentId: "a1", attachmentVersion: "v1" }), v1lo);
    cache.put(key({ resolutionTier: 256, attachmentId: "a1", attachmentVersion: "v1" }), v1hi).release();
    cache.put(key({ resolutionTier: 128, attachmentId: "a9", attachmentVersion: "v1" }), v1other).release();
    cache.put(key({ resolutionTier: 128, attachmentId: "a1", attachmentVersion: "v2" }), v2).release();
    cache.put(key({ boardId: "b2", resolutionTier: 128, attachmentId: "a1", attachmentVersion: "v1" }), otherBoard).release();
    cache.invalidateAttachment("b1", "a1", "v1");
    expect(cache.peek(key({ resolutionTier: 128 }))).toBeNull();
    expect(cache.peek(key({ resolutionTier: 256 }))).toBeNull();
    expect(v1lo.closed).toBe(0); // 仍被 l1 租约引用
    expect(v1hi.closed).toBe(1);
    l1.release();
    expect(v1lo.closed).toBe(1); // 最后一个引用释放后恰好关闭一次
    expect(cache.peek(key({ attachmentId: "a9" }))).toBe(v1other.source);
    expect(cache.peek(key({ attachmentVersion: "v2" }))).toBe(v2.source);
    expect(cache.peek(key({ boardId: "b2" }))).toBe(otherBoard.source);
    expect(cache.stats().entries).toBe(3);
    cache.invalidateAttachment("b1", "a1", "v1");
    cache.invalidateAttachment("", "a1", "v1");
    cache.invalidateAttachment("b1", "", "v1");
    cache.invalidateAttachment("b1", "a1", "");
    expect(cache.stats().entries).toBe(3);
    l1.release();
    expect(v1lo.closed).toBe(1);
    cache.dispose();
    expect(v1other.closed).toBe(1);
    expect(v2.closed).toBe(1);
    expect(otherBoard.closed).toBe(1);
  });

  it("clear / dispose 幂等释放全部；dispose 后 acquire 为 null", () => {
    const cache = new ThumbnailCache();
    const a = resource(100);
    const b = resource(100);
    const la = cache.put(key({ attachmentId: "a" }), a);
    cache.put(key({ attachmentId: "b" }), b).release();
    expect(cache.stats().entries).toBe(2);
    cache.clear();
    expect(b.closed).toBe(1);
    expect(a.closed).toBe(0);
    expect(cache.stats().entries).toBe(0);
    expect(cache.stats().bytes).toBe(0);
    cache.clear();
    cache.dispose();
    expect(a.closed).toBe(0); // 仍有租约
    la.release();
    expect(a.closed).toBe(1);
    cache.dispose();
    expect(cache.acquire(key())).toBeNull();
    expect(cache.peek(key())).toBeNull();
    cache.invalidateBoard("b1");
    expect(cache.stats().entries).toBe(0);
  });

  it("cache.release 只接受本 cache 发出的租约，别的 cache 租约不受影响", () => {
    const c1 = new ThumbnailCache();
    const c2 = new ThumbnailCache();
    const r1 = resource(100);
    const r2 = resource(100);
    const l1 = c1.put(key(), r1);
    const l2 = c2.put(key(), r2);
    c1.release(l2);
    expect(r2.closed).toBe(0);
    c2.release(l2);
    expect(r2.closed).toBe(0); // 仍 resident，只是不再 pinned
    c2.release(l1);
    expect(r1.closed).toBe(0);
    c1.dispose();
    c2.dispose();
    // dispose 不关闭仍被引用的资源；租约释放后才关闭。
    expect(r1.closed).toBe(0);
    expect(r2.closed).toBe(1);
    l1.release();
    expect(r1.closed).toBe(1);
    l1.release();
    expect(r1.closed).toBe(1);
  });
});
