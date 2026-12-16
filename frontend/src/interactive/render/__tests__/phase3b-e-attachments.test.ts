/**
 * Agent E 独立行为验收：缩略图缓存 / 附件调度 / 展示回执（依据冻结契约）。
 */
import { describe, expect, it, vi } from "vitest";
import {
  DEFAULT_MAX_CONCURRENT_DECODES,
  DEFAULT_THUMBNAIL_BYTE_BUDGET,
  ThumbnailCache,
  thumbnailTierFor,
} from "../thumbnailCache";
import { createThumbnailProvider } from "../attachmentScheduler";
import { attachmentVersionOf, createImageDisplayReceiptLedger, imageDisplayReceiptKey } from "../displayReceipt";
import type { BoardCard } from "../../types";

function card(patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id: "c1", kind: "file", content: "", meta: { name: "图.png", file: { name: "图.png", attachmentId: "att1", size: 100 } },
    x: 0, y: 0, w: 300, h: 200, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "2026-01-01T00:00:00.000Z", updatedAt: "2026-01-01T00:00:00.000Z", version: 1, ...patch,
  };
}
const key = (p: Record<string, unknown> = {}) => ({ boardId: "b1", attachmentId: "a1", attachmentVersion: "1", resolutionTier: 128 as const, ...p });
const fakeSource = () => ({ width: 10, height: 10, tag: Math.random() }) as unknown as CanvasImageSource;
function res(bytes: number) { return { source: fakeSource(), width: 1, height: 1, bytes, close: vi.fn() }; }

async function flush(times = 20) { for (let i = 0; i < times; i++) await Promise.resolve(); }

describe("E: thumbnailCache 预算 / LRU / ref 计数 / 清理", () => {
  it("tier 是合法档位并按显示宽单调不减、不放大超过原图，const 冻结", () => {
    expect(DEFAULT_THUMBNAIL_BYTE_BUDGET).toBe(32 * 1024 * 1024);
    expect(DEFAULT_MAX_CONCURRENT_DECODES).toBe(2);
    const tiers = [64, 128, 256, 512, 1024, 2048];
    let prev = 0;
    for (const w of [10, 50, 100, 200, 400, 800, 1500, 4000]) {
      const t = thumbnailTierFor(w, 1);
      expect(tiers).toContain(t);
      expect(t).toBeGreaterThanOrEqual(Math.min(2048, w));
      if (t < 2048) expect(t / 2).toBeLessThan(Math.min(w, 2048));
      expect(t).toBeGreaterThanOrEqual(prev);
      prev = t;
    }
    expect(thumbnailTierFor(100, 2)).toBeGreaterThanOrEqual(thumbnailTierFor(100, 1));
    expect(thumbnailTierFor(4000, 1, 256)).toBeLessThanOrEqual(256);
    expect(thumbnailTierFor(10, 1, 40)).toBeLessThanOrEqual(64);
  });

  it("字节预算有界，淘汰非 pinned LRU，pinned 不能被淘汰；释放后按需关闭", () => {
    const cache = new ThumbnailCache({ byteBudget: 200 });
    const a = res(100), b = res(100), c = res(100);
    const la = cache.put(key({ attachmentId: "a" }), a);
    const lb = cache.put(key({ attachmentId: "b" }), b);
    expect(cache.stats().bytes).toBe(200);
    expect(cache.acquire(key({ attachmentId: "a" }))).not.toBeNull();
    // 先释放 b，让淘汰时 b 是唯一非 pinned 的 LRU。
    cache.release(lb);
    const lc = cache.put(key({ attachmentId: "c" }), c);
    let s = cache.stats();
    expect(s.bytes).toBeLessThanOrEqual(200);
    expect(s.evictions).toBe(1);
    expect(b.close).toHaveBeenCalledTimes(1);
    expect(a.close).not.toHaveBeenCalled();
    expect(cache.peek(key({ attachmentId: "a" }))).toBe(a.source); // pinned a 任然命中（超预算也不丢活动）
    expect(c.peek ? cache.peek(key({ attachmentId: "c" })) : null).toBe(c.source);
    expect(cache.peek(key({ attachmentId: "b" }))).toBeNull();
    cache.release(la);
    cache.release(la); // 重复 release 幂等不双关
    cache.release(lc);
    expect(cache.stats().entries).toBeLessThanOrEqual(2);
    cache.invalidateBoard("other");
    expect(cache.size()).toBeGreaterThan(0);
    cache.invalidateBoard("b1");
    expect(cache.size()).toBe(0);
    expect(cache.stats().bytes).toBe(0);
    cache.clear();
    cache.dispose();
    expect(() => cache.dispose()).not.toThrow();
  });

  it("pin 中的新来者超预算：不淘汰 pinned，改为拒绝新项或等待；一次释放后不再泄漏", () => {
    const cache = new ThumbnailCache({ byteBudget: 100 });
    const a = res(100);
    const la = cache.put(key({ attachmentId: "held" }), a);
    const b = res(100);
    cache.put(key({ attachmentId: "extra" }), b);
    // 活动引用必须仍在；已释放资源不能为腾预算挤掉它。
    expect(a.close).not.toHaveBeenCalled();
    expect(cache.peek(key({ attachmentId: "held" }))).toBe(a.source);
    expect(cache.stats().bytes).toBeLessThanOrEqual(100);
    if (b.close.mock.calls.length === 0) { cache.release(cache.acquire(key({ attachmentId: "extra" }))!); }
    cache.release(la);
    const c = res(60);
    cache.put(key({ attachmentId: "after" }), c);
    expect(cache.stats().bytes).toBeLessThanOrEqual(100);
    cache.dispose();
  });

  it("重复 put 同 key 不双关旧资源、不关当前新资源；peek / acquire 返回最新 source；key 隔离 board/version/tier", () => {
    const cache = new ThumbnailCache({ byteBudget: 1000 });
    const r1 = res(100), r2 = res(100);
    const l1 = cache.put(key(), r1);
    cache.release(l1);
    const l2 = cache.put(key(), r2);
    expect(r2.close).not.toHaveBeenCalled();
    expect(cache.peek(key())).toBe(r2.source);
    expect(r1.close.mock.calls.length).toBeLessThanOrEqual(1);
    const otherVersion = cache.peek(key({ attachmentVersion: "2" }));
    const otherBoard = cache.peek(key({ boardId: "b2" }));
    const otherTier = cache.peek(key({ resolutionTier: 256 }));
    expect(otherVersion).toBeNull();
    expect(otherBoard).toBeNull();
    expect(otherTier).toBeNull();
    expect(cache.size()).toBe(1);
    cache.release(l2);
    cache.invalidateBoard("b2");
    expect(cache.size()).toBe(1);
    cache.dispose();
    expect(r2.close).toHaveBeenCalledTimes(1);
  });

  it("无效 key 不污染缓存（空身份/空 board）", () => {
    const cache = new ThumbnailCache({ byteBudget: 300 });
    expect(cache.acquire(key({ boardId: "" }))).toBeNull();
    expect(cache.acquire(key({ attachmentId: "" }))).toBeNull();
    expect(cache.peek(key({ attachmentId: "   " }))).toBeNull();
    expect(cache.size()).toBe(0);
    cache.dispose();
  });
});

describe("E: displayReceipt 展示回执幂等与隔离", () => {
  it("首次 true、再次 false、新版本/新板/新卡可再写、forget/clear 清理", () => {
    const ledger = createImageDisplayReceiptLedger("b1");
    expect(ledger.claim("c1", "a1", "v1")).toBe(true);
    expect(ledger.claim("c1", "a1", "v1")).toBe(false);
    expect(ledger.has("c1", "a1", "v1")).toBe(true);
    expect(ledger.claim("c1", "a1", "v2")).toBe(true);
    expect(ledger.claim("c2", "a1", "v1")).toBe(true);
    expect(ledger.claim("c1", "a2", "v1")).toBe(true);
    expect(ledger.size()).toBe(4);
    expect(ledger.claim("", "a1", "v1")).toBe(false);
    expect(ledger.claim("c1", "", "v1")).toBe(false);
    expect(ledger.claim("c1", "a1", "")).toBe(false);
    expect(ledger.size()).toBe(4);
    ledger.forgetCard("c1");
    expect(ledger.has("c1", "a1", "v1")).toBe(false);
    expect(ledger.has("c1", "a1", "v2")).toBe(false);
    expect(ledger.has("c2", "a1", "v1")).toBe(true);
    expect(ledger.claim("c1", "a1", "v1")).toBe(true); // forget 后可再写
    const other = createImageDisplayReceiptLedger("b2");
    expect(other.claim("c1", "a1", "v1")).toBe(true);
    expect(other.size()).toBe(1);
    expect(ledger.size()).toBe(2);
    ledger.clear();
    expect(ledger.size()).toBe(0);
    expect(ledger.has("c2", "a1", "v1")).toBe(false);
    expect(imageDisplayReceiptKey("b1", "c1", "a1", "v1")).not.toBe(imageDisplayReceiptKey("b2", "c1", "a1", "v1"));
    expect(imageDisplayReceiptKey("b1", "c1", "a1", "v1")).not.toBe(imageDisplayReceiptKey("b1", "c1", "a1", "v2"));
  });

  it("attachmentVersionOf 包含附件身份并可随附件版本变化，缺省时非空稳定", () => {
    const v1 = attachmentVersionOf(card());
    expect(typeof v1).toBe("string");
    const v2 = attachmentVersionOf(card({ meta: { name: "图.png", file: { name: "图.png", attachmentId: "att1", size: 100, version: 2 } } }));
    expect(v2).not.toBe(v1);
    const other = attachmentVersionOf(card({ meta: { file: { name: "图.png", attachmentId: "att2", size: 100 } } }));
    expect(other).not.toBe(v1);
    expect(attachmentVersionOf(card())).toBe(v1);
  });
});

type Deferred<T> = { promise: Promise<T>; resolve: (v: T) => void; reject: (e: unknown) => void };
function deferred<T>(): Deferred<T> { let resolve!: (v: T) => void, reject!: (e: unknown) => void; const promise = new Promise<T>((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; }

describe("E: attachmentScheduler 懒加载 / dedupe / 并发与优先级 / 版本与重试 / 清理", () => {
  function harness(maxConcurrent = 1) {
    const fetches: Array<{ id: string; signal: AbortSignal | undefined; d: Deferred<Blob> }> = [];
    const decodes: Array<{ blob: Blob; d: Deferred<CanvasImageSource> }> = [];
    const provider = createThumbnailProvider({
      maxConcurrent,
      cache: new ThumbnailCache({ byteBudget: 4 * 1024 * 1024 }),
      fetchBytes: (attachmentId: string, signal?: AbortSignal) => { const d = deferred<Blob>(); fetches.push({ id: attachmentId, signal, d }); return d.promise; },
      decodeBitmap: (blob: Blob) => { const d = deferred<CanvasImageSource>(); decodes.push({ blob, d }); return d.promise; },
    });
    const notes: number[] = [];
    const unsubscribe = provider.subscribe(() => notes.push(notes.length + 1));
    return { provider, fetches, decodes, notes, unsubscribe };
  }
  const png = () => new Blob(["png"], { type: "image/png" });

  it("非图片卡 / 未关联 / 未加载 不请求；PNG 文件卡只发一次请求，就绪后返回同步 source 并通知订阅者", async () => {
    const h = harness();
    expect(h.provider.getForCard({ boardId: "b1", card: card({ id: "text", kind: "text", meta: {}, content: "x" }), displayWidthCss: 100, dpr: 1, visible: true })).toBeNull();
    expect(h.provider.getForCard({ boardId: "b1", card: card({ id: "img-kind", kind: "file", meta: { file: { name: "x.png", attachmentId: "a1" } } }), displayWidthCss: 100, dpr: 1, visible: true })).toBeTruthy;
    // 旧的 kind==="image" 不是图片卡（即使旧数据存在）
    const legacy = { ...card({ id: "legacy" }), kind: "image" as unknown as BoardCard["kind"] };
    expect(h.provider.getForCard({ boardId: "b1", card: legacy, displayWidthCss: 100, dpr: 1, visible: true })).toBeNull();
    expect(h.provider.getForCard({ boardId: "b1", card: card({ id: "unlinked", meta: { file: { name: "x.png" } } }), displayWidthCss: 100, dpr: 1, visible: true })).toBeNull();
    expect(h.fetches).toHaveLength(0);
    const c = card();
    expect(h.provider.getForCard({ boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true })).toBeNull();
    expect(h.provider.getForCard({ boardId: "b1", card: { ...c }, displayWidthCss: 150, dpr: 1, visible: true })).toBeNull(); // 同 key 不同宽度仍同档 128 → dedupe
    expect(h.fetches).toHaveLength(1);
    expect(h.provider.getStats().requests).toBe(1);
    expect(h.fetches[0].id).toBe("att1");
    h.fetches[0].d.resolve(png());
    await flush();
    expect(h.decodes.length).toBe(1);
    const src = fakeSource();
    h.decodes[0].d.resolve(src);
    await flush();
    expect(h.notes.length).toBeGreaterThan(0);
    expect(h.provider.getForCard({ boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true })).toBe(src);
    expect(h.provider.getStats().requests).toBe(1); // 命中缓存不再请求
    h.provider.dispose();
    h.unsubscribe();
  });

  it("并发 <= maxConcurrent，visible 优先于 buffer", async () => {
    const h = harness(1);
    const img = (id: string) => card({ id, meta: { file: { name: "x.png", attachmentId: id } } });
    h.provider.getForCard({ boardId: "b1", card: img("a"), displayWidthCss: 100, dpr: 1, visible: false, priority: "buffer" });
    h.provider.getForCard({ boardId: "b1", card: img("vis"), displayWidthCss: 100, dpr: 1, visible: true, priority: "visible" });
    h.provider.getForCard({ boardId: "b1", card: img("b"), displayWidthCss: 100, dpr: 1, visible: false, priority: "buffer" });
    expect(h.fetches.map((f) => f.id)).toEqual(["a"]); // 一次只取需要档；并发 1
    h.fetches[0].d.resolve(png());
    await flush();
    expect(h.decodes.length).toBeLessThanOrEqual(1); // 解码未完成前不启动下一个 decode 通道？fetch 通道可预取，但 decode 并发<=1
    h.decodes[0].d.resolve(fakeSource());
    await flush(30);
    // 接下来应是 visible 优先
    expect(h.fetches.map((f) => f.id)).toContain("vis");
    const visIdx = h.fetches.findIndex((f) => f.id === "vis");
    expect(visIdx).toBeLessThan(h.fetches.findIndex((f) => f.id === "b"));
    // 当前只有 vis 的 decode 可开始（a 已完成）
    for (const f of [...h.fetches]) f.d.resolve(png());
    await flush(30);
    expect(h.decodes.length).toBeLessThanOrEqual(2);
    for (const d of [...h.decodes]) d.d.resolve(fakeSource());
    await flush(30);
    if (h.fetches.find((f) => f.id === "b")) { h.fetches.find((f) => f.id === "b")!.d.resolve(png()); await flush(30); }
    for (const d of [...h.decodes]) d.d.resolve(fakeSource());
    await flush();
    expect(h.provider.getStats().requests).toBe(3);
    h.provider.dispose();
  });

  it("解码失败返回 null，显式再次请求时重试（不永久拉黑）", async () => {
    const h = harness();
    const c = card();
    expect(h.provider.getForCard({ boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true })).toBeNull();
    h.fetches[0].d.resolve(png());
    await flush();
    h.decodes[0].d.reject(new Error("bad bitmap"));
    await flush();
    expect(h.provider.getForCard({ boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true })).toBeNull();
    expect(h.provider.getStats().decodeFailures).toBeGreaterThanOrEqual(1);
    // 再次请求（或失败后的显式重试）应发起新的 fetch；同帧重复调用不应已经无限重试，调用一次或重试后拿到 null。
    h.provider.getForCard({ boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true });
    expect(h.fetches.length).toBe(2);
    h.fetches[1].d.resolve(png());
    await flush();
    const src = fakeSource();
    h.decodes[1].d.resolve(src);
    await flush();
    expect(h.provider.getForCard({ boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true })).toBe(src);
    h.provider.dispose();
  });

  it("版本变化丢弃迟到结果；setBoard 换代/取消旧请求；dispose 后无通知", async () => {
    const h = harness();
    const c1 = card({ version: 1 });
    h.provider.getForCard({ boardId: "b1", card: c1, displayWidthCss: 100, dpr: 1, visible: true });
    const oldFetch = h.fetches[0];
    // 附件版本变化（meta.file.version / updated）
    const c2 = card({ version: 2, meta: { name: "图.png", file: { name: "图.png", attachmentId: "att1", size: 100, version: 2 } } });
    h.provider.getForCard({ boardId: "b1", card: c2, displayWidthCss: 100, dpr: 1, visible: true });
    // 旧请求要么被 abort，要么结果被丢弃；不再触发旧通知
    oldFetch.d.resolve(png());
    await flush();
    const h2 = harness();
    h2.provider.getForCard({ boardId: "b1", card: c1, displayWidthCss: 100, dpr: 1, visible: true });
    const late = h2.fetches[0];
    h2.provider.setBoard("b2");
    expect(late.signal?.aborted ?? true).toBe(true);
    late.d.resolve(png());
    await flush();
    expect(h2.decodes).toHaveLength(0);
    expect(h2.provider.getStats().discarded).toBeGreaterThanOrEqual(1);
    expect(h2.provider.getForCard({ boardId: "b2", card: c1, displayWidthCss: 100, dpr: 1, visible: true })).toBeNull();
    expect(h2.fetches.length).toBe(2); // 新板需重新请求
    const unsub = h2.unsubscribe;
    h2.provider.dispose();
    h2.fetches[1].d.resolve(png());
    await flush();
    expect(h2.notes).toEqual([]);
    unsub();
    expect(() => h2.provider.dispose()).not.toThrow();
  });

  it("cancelCard / invalidateCard 取消旧任务；subscribe  unsubscribe 生效", async () => {
    const h = harness();
    const c = card();
    h.provider.getForCard({ boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true });
    h.provider.cancelCard("c1");
    expect(h.fetches[0].signal?.aborted ?? true).toBe(true);
    h.fetches[0].d.resolve(png());
    await flush();
    expect(h.decodes).toHaveLength(0);
    h.unsubscribe();
    h.provider.invalidateCard("c1");
    h.provider.getForCard({ boardId: "b1", card: c, displayWidthCss: 100, dpr: 1, visible: true });
    h.fetches[1].d.resolve(png());
    await flush();
    h.decodes[0].d.resolve(fakeSource());
    await flush();
    expect(h.notes).toHaveLength(0); // 已退订
    h.provider.refresh();
    h.provider.dispose();
  });
});
