/**
 * R5 closeout · 首次进入板面的过渡状态（§10.7）与轻量缓存有界按成本管理（§10.6）。
 * 纯模块测试：layoutViewport 决策、visualCache 工作集 / 成本淘汰 / 切板隔离。
 */
import { describe, expect, it } from "vitest";
import { EMPTY_LAYOUT_VIEWPORT, LEGACY_FALLBACK_VIEWPORT, resolveLayoutViewportSize } from "../layoutViewport";
import { CardVisualCache, visualSnapshotCost } from "../visualCache";
import type { CardVisualSnapshot } from "../cardVisualModel";

describe("R5 layoutViewport · 首次有效视口测量前不按 1e6 全量挂载", () => {
  it("真实浏览器（可测量）首帧无尺寸时给 0×0 有效空视口，等同步测量后再建计划", () => {
    const d = resolveLayoutViewportSize({ measured: { w: 0, h: 0 }, clientWidth: 0, clientHeight: 0, canMeasure: true, fallbackReady: false, lastValid: null });
    expect(d.phase).toBe("pending");
    expect(d.size).toEqual(EMPTY_LAYOUT_VIEWPORT);
    expect(d.size).not.toEqual(LEGACY_FALLBACK_VIEWPORT);
    expect(d.lastValid).toBeNull();
  });

  it("元素 ref 挂载后量到真实尺寸即用真实尺寸作为第一个计划；不经过 1e6", () => {
    const pending = resolveLayoutViewportSize({ measured: { w: 0, h: 0 }, clientWidth: 0, clientHeight: 0, canMeasure: true, fallbackReady: false, lastValid: null });
    const measured = resolveLayoutViewportSize({ measured: { w: 1600, h: 900 }, clientWidth: 0, clientHeight: 0, canMeasure: true, fallbackReady: pending.phase === "legacy-fallback", lastValid: pending.lastValid });
    expect(measured.phase).toBe("measured");
    expect(measured.size).toEqual({ w: 1600, h: 900 });
    expect(measured.lastValid).toEqual({ w: 1600, h: 900 });
    // 只拿到 clientWidth/clientHeight（缓存还没更新）也能立即建计划
    const element = resolveLayoutViewportSize({ measured: { w: 0, h: 0 }, clientWidth: 1656, clientHeight: 1026, canMeasure: true, fallbackReady: false, lastValid: null });
    expect(element.phase).toBe("element");
    expect(element.size).toEqual({ w: 1656, h: 1026 });
  });

  it("恢复低倍视野 / 查看全部 / 切板回来：真实尺寸就绪后不触发全量兜底", () => {
    const ready = resolveLayoutViewportSize({ measured: { w: 1600, h: 900 }, canMeasure: true, fallbackReady: false, lastValid: null });
    expect(ready.size).toEqual({ w: 1600, h: 900 });
    expect(ready.phase).toBe("measured");
  });

  it("窗口最小化 / 隐藏导致瞬时量到 0：沿用上一次有效尺寸，不退回 1e6 全量", () => {
    const lastValid = { w: 1600, h: 900 };
    const d = resolveLayoutViewportSize({ measured: { w: 0, h: 0 }, clientWidth: 0, clientHeight: 0, canMeasure: true, fallbackReady: true, lastValid });
    expect(d.phase).toBe("lastValid");
    expect(d.size).toEqual(lastValid);
    expect(d.lastValid).toEqual(lastValid);
    // 恢复后继续用新实测值
    const restored = resolveLayoutViewportSize({ measured: { w: 1640, h: 920 }, canMeasure: true, fallbackReady: true, lastValid });
    expect(restored.size).toEqual({ w: 1640, h: 920 });
  });

  it("jsdom 等无布局测试环境（canMeasure=false）：立即旧 1e6 兜底，保持既有测试挂载行为", () => {
    const d = resolveLayoutViewportSize({ measured: { w: 0, h: 0 }, clientWidth: 0, clientHeight: 0, canMeasure: false, fallbackReady: false, lastValid: null });
    expect(d.phase).toBe("legacy-fallback");
    expect(d.size).toEqual(LEGACY_FALLBACK_VIEWPORT);
  });

  it("真实零尺寸容器（从未量到有效值）：两帧 fallbackReady 后仍退回旧 1e6，避免白屏", () => {
    const first = resolveLayoutViewportSize({ measured: { w: 0, h: 0 }, canMeasure: true, fallbackReady: false, lastValid: null });
    expect(first.phase).toBe("pending");
    const later = resolveLayoutViewportSize({ measured: { w: 0, h: 0 }, canMeasure: true, fallbackReady: true, lastValid: null });
    expect(later.phase).toBe("legacy-fallback");
    expect(later.size).toEqual(LEGACY_FALLBACK_VIEWPORT);
  });
});

const snap = (id: string, boardId: string, textLength: number, lines = 8): CardVisualSnapshot => ({
  boardId, cardId: id, version: "v", width: 240, height: 150,
  lines: Array.from({ length: lines }, () => ({ x: 0, y: 0, width: 100, height: 12, role: "paragraph", colorToken: "text-primary", text: "x".repeat(Math.ceil(textLength / lines)) })) as CardVisualSnapshot["lines"],
});

describe("R5 CardVisualCache · 1000–2000 全可见不循环淘汰，有界按成本淘汰", () => {
  it("默认 256 容量对 1000 张全可见的工作集会循环淘汰；ensureCapacity(1000) 后同帧全命中、下一帧零重建", () => {
    const small = new CardVisualCache();
    const ids = Array.from({ length: 1000 }, (_, i) => "c" + i);
    let smallEvictions = 0;
    for (let frame = 0; frame < 2; frame += 1) {
      for (const id of ids) { const k = "b1:\u0001" + id; if (!small.get(k)) { small.set(k, snap(id, "b1", 200)); } }
    }
    smallEvictions = small.stats().evictions;
    expect(smallEvictions).toBeGreaterThanOrEqual(1000);
    expect(small.stats().size).toBe(256);

    const cache = new CardVisualCache();
    cache.ensureCapacity(1000);
    expect(cache.stats().maxEntries).toBeGreaterThanOrEqual(1000);
    for (const id of ids) { const k = "b1:\u0001" + id; if (!cache.get(k)) cache.set(k, snap(id, "b1", 200)); }
    const afterFirst = cache.stats();
    expect(afterFirst.size).toBe(1000);
    expect(afterFirst.evictions).toBe(0);
    const beforeSecond = cache.stats();
    let missesOnSecond = 0;
    for (const id of ids) { const k = "b1:\u0001" + id; if (!cache.get(k)) missesOnSecond += 1; }
    expect(missesOnSecond).toBe(0);
    // 第二帧 1000 张全部命中、零 miss、零新淘汰：热帧没有重建
    const afterSecond = cache.stats();
    expect(afterSecond.hits - beforeSecond.hits).toBe(1000);
    expect(afterSecond.misses - beforeSecond.misses).toBe(0);
    expect(afterSecond.evictions - beforeSecond.evictions).toBe(0);
  });

  it("保证有界：ensureCapacity 有硬上限，不会无限增长；超过上限仍按 LRU 淘汰", () => {
    const cache = new CardVisualCache(4, { hardMaxEntries: 300, maxCost: 1024 * 1024 * 1024 });
    cache.ensureCapacity(10_000);
    expect(cache.stats().maxEntries).toBe(300);
    for (let i = 0; i < 600; i += 1) cache.set("b1:\u0001c" + i, snap("c" + i, "b1", 80));
    expect(cache.size()).toBe(300);
    expect(cache.stats().maxEntries).toBe(300);
    expect(cache.stats().evictions).toBeGreaterThanOrEqual(300);
    // 最近写入的仍在，最早写入的已被淘汰（LRU）
    expect(cache.get("b1:\u0001c599")).toBeDefined();
    expect(cache.get("b1:\u0001c0")).toBeUndefined();
  });

  it("按成本管理：总估算成本超上限时先淘汰最久未用条目，便宜的 / 刚用过的尽量保留", () => {
    const cache = new CardVisualCache(8);
    cache.ensureCapacity(8); // soft 上限 26 项但硬上限 8192；用成本上限约束
    const heavy = snap("heavy", "b1", 60_000, 40);
    const cheap = snap("cheap", "b1", 20, 2);
    const heavyCost = visualSnapshotCost(heavy);
    expect(heavyCost).toBeGreaterThan(visualSnapshotCost(cheap) * 100);
    // 用独立小成本预算验证：预算只够放 2 张重卡
    const tight = new CardVisualCache(8, { maxCost: heavyCost * 2 + 300 });
    tight.ensureCapacity(8);
    tight.set("k-heavy-1", heavy);
    tight.set("k-heavy-2", heavy);
    tight.set("k-cheap", cheap);
    expect(tight.get("k-heavy-1")).toBeDefined(); // 刷新 k-heavy-1 为最近使用
    tight.set("k-heavy-3", heavy);
    expect(tight.size()).toBeLessThanOrEqual(3);
    // 最久未用（k-heavy-2 或 k-cheap）被淘汰；刚读过的 k-heavy-1 仍在
    expect(tight.get("k-heavy-1")).toBeDefined();
    expect(tight.stats().cost).toBeLessThanOrEqual(tight.stats().maxCost);
    expect(tight.stats().evictions).toBeGreaterThan(0);
    // 新缓存本身未被污染
    expect(cache.size()).toBe(0);
  });

  it("切板 / 卸载隔离：缓存键含 boardId，clearBoard 只清本板，dispose 后不再写入 / 读取", () => {
    const cache = new CardVisualCache();
    cache.ensureCapacity(3000);
    cache.set("b1\u0001c1\u0001v\u0001240x150", snap("c1", "b1", 40));
    cache.set("b2\u0001c1\u0001v\u0001240x150", snap("c1", "b2", 40));
    cache.clearBoard("b1");
    expect(cache.size()).toBe(1);
    expect(cache.get("b1\u0001c1\u0001v\u0001240x150")).toBeUndefined();
    expect(cache.get("b2\u0001c1\u0001v\u0001240x150")?.boardId).toBe("b2");
    cache.invalidateCard("c1");
    expect(cache.size()).toBe(0);
    cache.set("k", snap("c9", "b2", 40));
    cache.dispose();
    expect(cache.get("k")).toBeUndefined();
    cache.set("k2", snap("c10", "b2", 40));
    expect(cache.size()).toBe(0);
  });

  it("选择 / 悬停不清空快照：快照键只含 board+card+version+尺寸，重新 set 同键不产生重复项", () => {
    const cache = new CardVisualCache();
    cache.ensureCapacity(2000);
    const key = "b1\u0001c1\u0001v1\u0001240x150";
    cache.set(key, snap("c1", "b1", 100));
    // 同一帧重复命中不再写；再次 set 相同键替换旧值而不是累加
    expect(cache.get(key)).toBeDefined();
    expect(cache.get(key)).toBeDefined();
    cache.set(key, snap("c1", "b1", 100));
    expect(cache.size()).toBe(1);
    expect(cache.stats().evictions).toBe(0);
    expect(cache.stats().maxEntries).toBeGreaterThanOrEqual(2000);
  });
});
