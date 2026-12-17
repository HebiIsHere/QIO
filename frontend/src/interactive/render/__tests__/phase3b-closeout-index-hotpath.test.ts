/**
 * R5 closeout · 稳定空间索引 + transient 手势覆盖（纯模块，无 Vue / DOM）。
 * 覆盖任务书 §10.2–§10.3 的关键口径：
 * - 只有正式几何同步才 insert/update/remove；单卡拖动只在被拖卡的索引位置变化时 update 一次；
 * - 查询用稳定索引 + transient 覆盖：被拖离旧位置的卡片不再用旧几何命中，拖入查询框的新位置会被补上；
 * - 组拖动只用成员覆盖；组缩放槽位 / 单卡尺寸预览 / 图片比例后的槽位覆盖优先级与 S 一致；
 * - 换板清空、撤销重做 / 外部更新 / 提交后重新同步；删除后 detect 移除；结果按正式卡片顺序。
 */
import { describe, expect, it } from "vitest";
import { createStableCardIndex, type StableCardRect } from "../stableCardIndex";
import { EMPTY_TRANSIENT_CARD_RECTS, resolveTransientCardRects, type TransientCardLike } from "../transientGeometry";
import { rectsEqual, createSpatialIndex } from "../spatialIndex";

const rect = (x: number, y: number, w = 240, h = 150) => ({ x, y, w, h });
const cards = (n: number): StableCardRect[] => Array.from({ length: n }, (_, i) => ({ id: "c" + (i + 1), rect: rect(80 + (i % 5) * 264, 100 + Math.floor(i / 5) * 160) }));

describe("R5 stableCardIndex · 稳定正式几何与增量同步", () => {
  it("首次同步逐卡 insert；重复同步同样几何零 insert/update/remove", () => {
    const index = createStableCardIndex();
    const initial = index.sync("b1", cards(100));
    expect(initial.inserted).toBe(100);
    expect(initial.updated).toBe(0);
    expect(initial.removed).toBe(0);
    const again = index.sync("b1", cards(100));
    expect(again.inserted).toBe(0);
    expect(again.updated).toBe(0);
    expect(again.removed).toBe(0);
    expect(again.unchanged).toBe(100);
    expect(index.entries.size).toBe(100);
  });

  it("单卡正式位置变化只 update 该卡一次（2000 卡里仅 1 次 update、0 insert、0 remove）", () => {
    const index = createStableCardIndex();
    const big = cards(2000);
    index.sync("b1", big);
    const moved = big.map((item) => (item.id === "c1500" ? { id: item.id, rect: rect(item.rect.x + 37, item.rect.y + 21) } : item));
    const s = index.sync("b1", moved);
    expect(s.updated).toBe(1);
    expect(s.inserted).toBe(0);
    expect(s.removed).toBe(0);
    expect(s.unchanged).toBe(1999);
    expect(index.entries.get("c1500")).toEqual(rect(big[1499].rect.x + 37, big[1499].rect.y + 21));
    expect(s.scanned).toBe(2000); // 只扫描一遍，不额外跑 [...keys()] 全量删除扫描
  });

  it("删除卡片只在确实少卡时扫描并 remove；新增卡片只 insert 新的；顺序更新", () => {
    const index = createStableCardIndex();
    const base = cards(6);
    index.sync("b1", base);
    const removed = base.filter((item) => item.id !== "c3");
    const s1 = index.sync("b1", removed);
    expect(s1.removed).toBe(1);
    expect(index.entries.has("c3")).toBe(false);
    const added = [...removed, { id: "c9", rect: rect(20, 30) }];
    const s2 = index.sync("b1", added);
    expect(s2.inserted).toBe(1);
    expect(s2.removed).toBe(0);
    // 查询按正式卡片顺序返回
    const ids = index.query(rect(-10000, -10000, 20000, 20000)).map((item) => item.id);
    expect(ids).toEqual(["c1", "c2", "c4", "c5", "c6", "c9"]);
  });

  it("换板清空旧索引与条目；旧板卡片不会在新板被查询命中", () => {
    const index = createStableCardIndex();
    index.sync("b1", cards(5));
    const next = index.sync("b2", [{ id: "z1", rect: rect(10, 10) }]);
    expect(next.inserted).toBe(1);
    expect(index.entries.size).toBe(1);
    expect(index.query(rect(-1000, -1000, 5000, 5000)).map((item) => item.id)).toEqual(["z1"]);
  });

  it("撤销重做 / 外部更新 / 保存失败恢复：正式几何逐字段回到目标值，索引同步同样几何是 no-op", () => {
    const index = createStableCardIndex();
    const original = cards(20);
    index.sync("b1", original);
    const edited = original.map((item) => (item.id === "c4" ? { id: item.id, rect: rect(item.rect.x + 220, item.rect.y + 90, 260, 170) } : item));
    index.sync("b1", edited);
    expect(index.entries.get("c4")).toEqual(rect(original[3].rect.x + 220, original[3].rect.y + 90, 260, 170));
    // 外部更新覆盖回正式值
    const external = original.map((item) => (item.id === "c4" ? { id: item.id, rect: rect(321, 432, 240, 150) } : item));
    const sExt = index.sync("b1", external);
    expect(sExt.updated).toBe(1);
    expect(index.entries.get("c4")).toEqual(rect(321, 432, 240, 150));
    // 撤销回最早状态：若干卡共同变化，只 update 这些卡
    const sUndo = index.sync("b1", original);
    expect(sUndo.updated).toBe(1);
    expect(sUndo.updated + sUndo.inserted + sUndo.removed).toBeLessThanOrEqual(1);
    // 保存失败恢复：板面回滚到 external，索引跟随
    index.sync("b1", external);
    expect(index.entries.get("c4")).toEqual(rect(321, 432, 240, 150));
    // 相同再同步零工作
    const sNoop = index.sync("b1", external);
    expect(sNoop.inserted + sNoop.updated + sNoop.removed).toBe(0);
  });
});

describe("R5 stableCardIndex · 查询 + transient 覆盖（单卡拖动 / 组拖动 / 组缩放 / 尺寸预览）", () => {
  const query = (index: ReturnType<typeof createStableCardIndex>, view: ReturnType<typeof rect>, overrides?: ReadonlyMap<string, ReturnType<typeof rect>>, pinnedIds?: readonly string[]) =>
    index.query(view, { overrides, pinnedIds, fallbackRect: () => null });

  it("单卡拖动：旧位置条目在索引里保持不动，但查询按覆盖后的真实位置判定（旧位置不再命中、新位置命中）", () => {
    const index = createStableCardIndex();
    index.sync("b1", [{ id: "a", rect: rect(100, 100) }, { id: "b", rect: rect(500, 500) }]);
    // 把 a 从 (100,100) 拖到 (900,900)：旧位置附近查询不应出现 a
    const overrides = resolveTransientCardRects({
      drag: { cardId: "a", x: 900, y: 900, moved: true },
      findCard: (id) => (id === "a" ? { id: "a", x: 100, y: 100, w: 240, h: 150 } : undefined),
      membersOfGroup: () => [],
    });
    expect(query(index, rect(120, 120, 100, 100), overrides).map((r) => r.id)).toEqual([]);
    const atNew = query(index, rect(880, 880, 100, 100), overrides);
    expect(atNew.map((r) => r.id)).toEqual(["a"]);
    expect(atNew[0].rect).toEqual({ x: 900, y: 900, w: 240, h: 150 });
    // 索引本身仍是正式几何（稳定空间索引不被拖动改写）
    expect(index.entries.get("a")).toEqual(rect(100, 100));
    expect(query(index, rect(880, 880, 100, 100)).map((r) => r.id)).toEqual([]);
  });

  it("单卡拖动：每帧覆盖表只有 1 项、不依赖全板规模；无拖动时复用同一个空表（零分配）", () => {
    const empty = resolveTransientCardRects({ drag: null, findCard: () => undefined, membersOfGroup: () => [] });
    expect(empty).toBe(EMPTY_TRANSIENT_CARD_RECTS);
    expect(empty).toBe(resolveTransientCardRects({ drag: { cardId: "a", x: 0, y: 0, moved: false }, findCard: () => undefined, membersOfGroup: () => [] }));
    const overrides = resolveTransientCardRects({
      drag: { cardId: "a", x: 42, y: 24, moved: true },
      findCard: (id) => (id === "a" ? { id: "a", x: 0, y: 0, w: 240, h: 150 } : undefined),
      membersOfGroup: () => { throw new Error("单卡拖动不应枚举组员"); },
    });
    expect(overrides.size).toBe(1);
    expect(overrides.get("a")).toEqual({ x: 42, y: 24, w: 240, h: 150 });
  });

  it("整组拖动：只覆盖该组成员；非成员保持正式位置；组外查询不受影响", () => {
    const board: TransientCardLike[] = [
      { id: "a", x: 100, y: 100, w: 240, h: 150 },
      { id: "b", x: 380, y: 100, w: 240, h: 150 },
      { id: "c", x: 100, y: 300, w: 240, h: 150 },
      { id: "loose", x: 700, y: 100, w: 240, h: 150 },
    ];
    const groupOf: Record<string, string> = { a: "g1", b: "g1", c: "g1", loose: "" };
    const overrides = resolveTransientCardRects({
      groupDrag: { groupId: "g1", moved: true, delta: { x: 50, y: 30 } },
      findCard: (id) => board.find((c) => c.id === id),
      membersOfGroup: (gid) => { expect(gid).toBe("g1"); return board.filter((c) => groupOf[c.id] === gid); },
    });
    expect([...overrides.keys()].sort()).toEqual(["a", "b", "c"]);
    expect(overrides.get("a")).toEqual({ x: 150, y: 130, w: 240, h: 150 });
    expect(overrides.get("b")).toEqual({ x: 430, y: 130, w: 240, h: 150 });
    expect(overrides.has("loose")).toBe(false);
    // 覆盖仅在显示态：原卡片未被改写
    expect(board[0]).toEqual({ id: "a", x: 100, y: 100, w: 240, h: 150 });
    // 删除临时覆盖（取消 / 松手后）即回正式几何
    expect(resolveTransientCardRects({ groupDrag: null, findCard: () => undefined, membersOfGroup: () => [] }).size).toBe(0);
  });

  it("组缩放预览槽位（含图片比例约束后的尺寸）覆盖成员显示矩形；结束 / 取消后清空", () => {
    const slots = { a: rect(110, 120, 240, 150), b: rect(380, 120, 240, 150) }; // 图片成员保持原图比例后的槽位（示例）
    const overrides = resolveTransientCardRects({
      groupResize: { groupId: "g1", slots },
      findCard: () => undefined,
      membersOfGroup: () => [],
    });
    expect(overrides.get("a")).toEqual(slots.a);
    expect(overrides.get("b")).toEqual(slots.b);
    expect(resolveTransientCardRects({ groupResize: { groupId: "g1", slots: null }, findCard: () => undefined, membersOfGroup: () => [] }).size).toBe(0);
  });

  it("尺寸预览优先级最高：同一张卡同时有拖动 / 组槽位 / 单卡预览时取单卡预览（与 S displayRect 一致）", () => {
    const card: TransientCardLike = { id: "a", x: 0, y: 0, w: 240, h: 150 };
    const overrides = resolveTransientCardRects({
      drag: { cardId: "a", x: 500, y: 500, moved: true },
      resize: { cardId: "a", box: rect(12, 14, 300, 180) },
      groupResize: { groupId: "g1", slots: { a: rect(30, 30, 250, 160) } },
      findCard: () => card,
      membersOfGroup: () => [card],
    });
    expect(overrides.get("a")).toEqual(rect(12, 14, 300, 180));
  });

  it("图片比例约束：拖动中的覆盖用正式 w/h，落点后业务 constrainImageCardState 更新正式几何再同步索引", () => {
    // 图片卡正式几何 320x180（16:9）；拖动只移动位置不改 w/h；提交后业务把尺寸约束回比例，再同步正式几何。
    const index = createStableCardIndex();
    const official = [{ id: "img", rect: rect(100, 100, 320, 180) }, { id: "txt", rect: rect(600, 100, 240, 150) }];
    index.sync("b1", official);
    const overrides = resolveTransientCardRects({ drag: { cardId: "img", x: 420, y: 260, moved: true }, findCard: () => ({ id: "img", ...official[0].rect }), membersOfGroup: () => [] });
    expect(overrides.get("img")).toEqual({ x: 420, y: 260, w: 320, h: 180 });
    const atDrop = query(index, rect(400, 240, 100, 100), overrides);
    expect(atDrop[0]).toEqual({ id: "img", rect: { x: 420, y: 260, w: 320, h: 180 } });
    // 业务 constrainImageCardState 写回后（尺寸改变）再次同步正式几何
    const committed = official.map((item) => (item.id === "img" ? { id: "img", rect: rect(420, 260, 256, 144) } : item));
    const s = index.sync("b1", committed);
    expect(s.updated).toBe(1);
    expect(index.entries.get("img")).toEqual(rect(420, 260, 256, 144));
    expect(query(index, rect(400, 240, 100, 100)).map((r) => r.id)).toEqual(["img"]);
  });

  it("pinned 对象总在候选里（即使索引与覆盖都没有几何）；结果按正式顺序去重", () => {
    const index = createStableCardIndex();
    index.sync("b1", [{ id: "a", rect: rect(0, 0) }, { id: "b", rect: rect(300, 0) }, { id: "c", rect: rect(600, 0) }]);
    const result = index.query(rect(0, 0, 50, 50), { pinnedIds: ["c", "b"], fallbackRect: (id) => (id === "b" ? rect(300, 0) : null) });
    expect(result.map((r) => r.id)).toEqual(["a", "b", "c"]);
    const sparse = index.query(rect(9000, 9000, 10, 10), { pinnedIds: ["ghost"], fallbackRect: () => null });
    expect(sparse).toEqual([]);
  });
});

describe("R5 spatialIndex · 仅供增量同步依赖的最小接口仍未变化", () => {
  it("相同矩形重复 update 是 no-op；移除后不复活；边界贴边不算相交", () => {
    const idx = createSpatialIndex({ cellSize: 512 });
    idx.insert("a", rect(0, 0, 100, 100));
    idx.update("a", rect(0, 0, 100, 100));
    expect(idx.query(rect(50, 50, 10, 10))).toEqual(["a"]);
    // 贴边（x=100）不算正面积相交
    expect(idx.query(rect(100, 0, 10, 10))).toEqual([]);
    idx.remove("a");
    expect(idx.query(rect(0, 0, 10, 10))).toEqual([]);
    expect(rectsEqual(rect(1, 2, 3, 4), rect(1, 2, 3, 4))).toBe(true);
    expect(rectsEqual(rect(1, 2, 3, 4), rect(1, 2, 3, 5))).toBe(false);
  });
});
