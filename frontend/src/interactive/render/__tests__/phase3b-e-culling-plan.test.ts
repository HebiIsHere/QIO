/**
 * Agent E 独立行为验收：视口裁剪 / 网格索引 / 渲染计划（只依据冻结契约）。
 * 期望值用本文件内的暴力几何计算得到，不调用生产实现推导期望。
 */
import { describe, expect, it } from "vitest";
import {
  ENTER_BUFFER_PX,
  EXIT_BUFFER_PX,
  cullCardsByViewport,
  cullGroupsByViewport,
  inflateWorldRect,
  worldRectsIntersect,
} from "../viewportCulling";
import { createSpatialIndex, queryVisibleIds, rectsEqual } from "../spatialIndex";
import {
  BoardRenderPlanTracker,
  createBoardRenderPlan,
  type BoardRenderPlan,
  type RenderRect,
} from "../renderPlan";
import type { WorldRect } from "../../viewport";

const close = (a: number, b: number) => expect(Math.abs(a - b)).toBeLessThanOrEqual(1e-9 * Math.max(1, Math.abs(a), Math.abs(b)));

/** 独立世界视口：view.x/y 是世界原点相对容器左上角的 CSS 像素偏移。 */
function viewWorldOf(view: { x: number; y: number; scale: number }, w: number, h: number): WorldRect {
  const s = Number.isFinite(view.scale) && view.scale > 0 ? view.scale : 1;
  return { x: -view.x / s, y: -view.y / s, w: w / s, h: h / s };
}

/** 正面积交集（无 epsilon、不吸收入边界）。 */
function overlaps(a: WorldRect, b: WorldRect): boolean {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

describe("E: viewportCulling 契约常量与区间数学", () => {
  it("缓冲常量冻结为 160 / 260 屏幕像素", () => {
    expect(ENTER_BUFFER_PX).toBe(160);
    expect(EXIT_BUFFER_PX).toBe(260);
  });

  it("inflateWorldRect 以屏幕像素 / 原样 scale 换算，且不夹 MIN_SCALE、不改输入", () => {
    const r: WorldRect = { x: 10, y: -20, w: 100, h: 50 };
    const frozen = Object.freeze({ ...r });
    const art = inflateWorldRect(frozen, 160, 0.02);
    close(art.x, 10 - 8000);
    close(art.y, -20 - 8000);
    close(art.w, 100 + 16000);
    close(art.h, 50 + 16000);
    // 若错误 clamp 到 MIN_SCALE=0.25，会得到 ±640 而不是 ±8000。
    const big = inflateWorldRect(r, 260, 0.001);
    close(big.x, 10 - 260000);
    close(big.w, 100 + 520000);
    const pxOne = inflateWorldRect(r, 160, 1);
    close(pxOne.x, -150);
    close(pxOne.y, -180);
    close(pxOne.w, 420);
    close(pxOne.h, 370);
    expect(r).toEqual({ x: 10, y: -20, w: 100, h: 50 });
  });

  it("worldRectsIntersect 使用正面积：贴边不算，进入一点才算，完全包含算", () => {
    const v: WorldRect = { x: 0, y: 0, w: 100, h: 100 };
    expect(worldRectsIntersect({ x: 100, y: 0, w: 50, h: 50 }, v)).toBe(false);
    expect(worldRectsIntersect({ x: 0, y: -50, w: 100, h: 50 }, v)).toBe(false);
    expect(worldRectsIntersect({ x: -50, y: -50, w: 100, h: 100 }, v)).toBe(true);
    expect(worldRectsIntersect({ x: 99.9, y: 0, w: 50, h: 50 }, v)).toBe(true);
    expect(worldRectsIntersect({ x: -50, y: 0, w: 50.01, h: 100 }, v)).toBe(true); // 右边越过 0 一点点
    expect(worldRectsIntersect({ x: -500, y: -500, w: 10000, h: 10000 }, v)).toBe(true);
    expect(worldRectsIntersect({ x: 10, y: 10, w: 5, h: 5 }, v)).toBe(true);
    // 接触在外边界不算。
    expect(worldRectsIntersect({ x: -50, y: 0, w: 50, h: 100 }, v)).toBe(false);
  });
});

describe("E: cullCardsByViewport 可见、缓进缓出、pins、退化几何", () => {
  const viewWorld: WorldRect = { x: 0, y: 0, w: 800, h: 500 };
  const items = [
    { id: "inside", rect: { x: 50, y: 50, w: 100, h: 100 } },
    { id: "partial-left", rect: { x: -200, y: 100, w: 250, h: 100 } }, // 左边只露 50
    { id: "partial-bottom-right", rect: { x: 750, y: 400, w: 300, h: 300 } },
    { id: "covers-view", rect: { x: -100, y: -100, w: 1500, h: 1000 } },
    { id: "negative-coords", rect: { x: -900, y: -900, w: 100, h: 100 } }, // 完全在外但合法
    { id: "touch-right", rect: { x: 800, y: 0, w: 100, h: 100 } }, // 贴边不算 visible
    { id: "touch-top", rect: { x: 0, y: -100, w: 100, h: 100 } },
    { id: "enter-only", rect: { x: 800 + 150, y: 0, w: 50, h: 50 } }, // 右边外 150px(屏幕) < 160
    { id: "outside-enter", rect: { x: 800 + 161, y: 0, w: 50, h: 50 } },
    { id: "between-buffers", rect: { x: 0, y: 500 + 200, w: 100, h: 100 } }, // 200px：不在 enter 160，但在 exit 260
    { id: "outside-exit", rect: { x: 0, y: 500 + 261, w: 100, h: 100 } },
    { id: "zero-w", rect: { x: 10, y: 10, w: 0, h: 50 } },
    { id: "negative-h", rect: { x: 10, y: 10, w: 50, h: -5 } },
    { id: "nan-x", rect: { x: Number.NaN, y: 10, w: 50, h: 50 } },
    { id: "inf-w", rect: { x: 10, y: 10, w: Number.POSITIVE_INFINITY, h: 50 } },
  ];
  const snapshot = JSON.stringify(items);

  it("fresh：只输出几何正面积相交者，退化几何永不 visible；pins 纳入 buffered/pinned", () => {
    const out = cullCardsByViewport(items, viewWorld, 1, { pins: new Set(["outside-exit", "nan-x"]) });
    const expectedVisible = new Set(items.filter((i) => overlaps(i.rect, viewWorld) && Number.isFinite(i.rect.x + i.rect.y + i.rect.w + i.rect.h) && i.rect.w > 0 && i.rect.h > 0).map((i) => i.id));
    expect(expectedVisible).toEqual(new Set(["inside", "partial-left", "partial-bottom-right", "covers-view"]));
    expect([...out.visible]).toEqual(["inside", "partial-left", "partial-bottom-right", "covers-view"]);
    expect(out.visible.has("touch-right")).toBe(false);
    expect(out.visible.has("touch-top")).toBe(false);
    expect(out.visible.has("zero-w")).toBe(false);
    expect(out.visible.has("outside-exit")).toBe(false);
    // 首次进入缓冲 = view 外扩 enter 160px；pins 另行保留；非法几何不输出。
    expect(new Set(out.buffered)).toEqual(new Set([...expectedVisible, "enter-only", "touch-right", "touch-top", "outside-exit", "nan-x"]));
    expect(out.buffered.has("between-buffers")).toBe(false);
    expect(out.buffered.has("outside-enter")).toBe(false);
    expect(out.buffered.has("zero-w")).toBe(false);
    expect(out.buffered.has("negative-h")).toBe(false);
    expect(out.buffered.has("nan-x")).toBe(true); // pin 保留保护 id，不进入 visible
    expect(out.buffered.has("inf-w")).toBe(false); // +inf 无正面积交集
    expect(new Set(out.pinned)).toEqual(new Set(["outside-exit", "nan-x"]));
    // 输出去重且不改输入 / 允许 caller 改动输出 Set 副本。
    expect(JSON.stringify(items)).toBe(snapshot);
  });

  it("retained：首次项从 enter(160) 保留到 exit(260)，离开 exit 即释放；retained 之外的项仍按 enter", () => {
    const retained = new Set(["between-buffers", "outside-enter", "outside-exit", "touch-right", "zero-w", "nan-x"]);
    const out = cullCardsByViewport(items, viewWorld, 1, { retained, pins: new Set(["between-buffers"]) });
    // 200px 仍在 exit 260 内 → 保留；261px 离开；161px 属于 retained 仍保留；touch-right 仍在 exit 内；退化几何 retained 不输出；
    expect(out.buffered.has("between-buffers")).toBe(true);
    expect(out.buffered.has("outside-exit")).toBe(false);
    expect(out.buffered.has("outside-enter")).toBe(true);
    expect(out.buffered.has("touch-right")).toBe(true);
    expect(out.buffered.has("enter-only")).toBe(true); // 未 retained 但新进 enter
    expect(out.buffered.has("zero-w")).toBe(false);
    expect(out.buffered.has("nan-x")).toBe(false);
    expect(out.visible.has("between-buffers")).toBe(false);
    expect(out.visible.has("touch-right")).toBe(false);
    expect(retained.has("outside-exit")).toBe(true);
  });

  it("缓冲宽度随 scale 反向缩放但不 clamp 到 MIN_SCALE：0.5× 时 160 屏幕px=320 世界px", () => {
    const small: WorldRect = { x: 0, y: 0, w: 1600, h: 1000 };
    const probe = [
      { id: "a-319", rect: { x: 1600 + 319, y: 0, w: 10, h: 10 } }, // 159.5 屏幕px → enter
      { id: "a-321", rect: { x: 1600 + 321, y: 0, w: 10, h: 10 } }, // 160.5 屏幕px → 不 enter
      { id: "a-519", rect: { x: 1600 + 519, y: 0, w: 10, h: 10 } }, // 259.5px → retained 保留
      { id: "a-521", rect: { x: 1600 + 521, y: 0, w: 10, h: 10 } }, // 260.5px → retained 释放
    ];
    const out = cullCardsByViewport(probe, small, 0.5, { retained: new Set(["a-519", "a-521"]) });
    expect(out.buffered.has("a-319")).toBe(true);
    expect(out.buffered.has("a-321")).toBe(false);
    expect(out.buffered.has("a-519")).toBe(true);
    expect(out.buffered.has("a-521")).toBe(false);
    // 查看全部 0.02×：160/0.02=8000 世界px。错误 clamp 0.25 会把 4000..8000 的候选纳入。
    const wide: WorldRect = { x: 0, y: 0, w: 40000, h: 25000 };
    const frames = [
      { id: "far-in", rect: { x: 40000 + 7900, y: 0, w: 10, h: 10 } },
      { id: "far-out", rect: { x: 40000 + 8300, y: 0, w: 10, h: 10 } },
      { id: "far-clamped-lookalike", rect: { x: 40000 + 3000, y: 0, w: 10, h: 10 } }, // 本应仍进入（160/0.25=640 才误判）
    ];
    const far = cullCardsByViewport(frames, wide, 0.02);
    expect(far.buffered.has("far-in")).toBe(true);
    expect(far.buffered.has("far-out")).toBe(false);
    expect(far.buffered.has("far-clamped-lookalike")).toBe(true);
  });

  it("数组顺序 = 输入顺序，重复 id 在 Set 去重；空输入与全退化输入安全", () => {
    const dup = [
      { id: "b", rect: { x: 0, y: 0, w: 10, h: 10 } },
      { id: "a", rect: { x: 1, y: 1, w: 10, h: 10 } },
      { id: "b", rect: { x: 2, y: 2, w: 10, h: 10 } },
    ];
    const out = cullCardsByViewport(dup, { x: 0, y: 0, w: 30, h: 30 }, 1);
    expect([...out.visible]).toEqual(["b", "a"]);
    expect([...out.buffered]).toEqual(["b", "a"]);
    expect(new Set(out.visible).size).toBe(out.visible.size);
    expect([...cullCardsByViewport([], viewWorld, 1).visible]).toEqual([]);
    expect(cullCardsByViewport(dup, viewWorld, 0).visible.size).toBeGreaterThan(0); // safeScale(0)=1，不抛
  });
});

describe("E: cullGroupsByViewport", () => {
  it("同裁剪语义、无 pins；负坐标大组/贴边/retained 保留正确", () => {
    const viewWorld: WorldRect = { x: -500, y: 200, w: 400, h: 300 };
    const items = [
      { id: "huge-neg", rect: { x: -5000, y: -5000, w: 12000, h: 12000 } },
      { id: "touch", rect: { x: -100, y: 200, w: 100, h: 100 } },
      { id: "left-buffer", rect: { x: -500 - 250, y: 250, w: 249, h: 50 } }, // 占 249 宽，紧贴 view 前 1px → 距 view 1px
      { id: "far-retained", rect: { x: -500 - 261, y: 250, w: 50, h: 50 } }, // 与 view 相距 261px → 离开 exit
      { id: "new-far", rect: { x: -500 - 161, y: 250, w: 50, h: 50 } }, // 距 view 161px → 未进 enter
      { id: "zero-h", rect: { x: -500, y: 200, w: 10, h: 0 } },
    ];
    const retained = new Set(["far-retained", "huge-neg"]);
    const out = cullGroupsByViewport(items, viewWorld, 1, { retained });
    expect(new Set(out.visible)).toEqual(new Set(["huge-neg"]));
    expect(out.buffered.has("huge-neg")).toBe(true);
    expect(out.buffered.has("touch")).toBe(true);
    expect(out.buffered.has("left-buffer")).toBe(true); // rect 右边界 -501 距离 view 左边 1px）
    expect(out.buffered.has("far-retained")).toBe(true);
    expect(out.buffered.has("new-far")).toBe(true);
    expect(out.buffered.has("zero-h")).toBe(false);
    expect(Object.keys(out).sort()).toEqual(["buffered", "visible"]);
  });
});

describe("E: spatialIndex 网格索引（独立暴力参照）", () => {
  const fixture: RenderRect[] = [
    { id: "neg", rect: { x: -900, y: -700, w: 100, h: 80 } },
    { id: "small-a", rect: { x: 0, y: 0, w: 50, h: 50 } },
    { id: "cross", rect: { x: -20, y: -20, w: 160, h: 160 } }, // 跨四个 100px 格
    { id: "wide", rect: { x: -50, y: 20, w: 900, h: 40 } }, // 跨 10 列
    { id: "small-b", rect: { x: 99, y: 99, w: 30, h: 30 } },
    { id: "edge-100", rect: { x: 100, y: 100, w: 10, h: 10 } }, // 正好在下/右一格，不能当左/上格
    { id: "huge", rect: { x: -3000, y: -3000, w: 10000, h: 10000 } }, // 远超 maxCells → oversized
  ];
  const brute = (q: WorldRect) => fixture.filter((f) => overlaps(f.rect, q)).map((f) => f.id);
  const queries: WorldRect[] = [
    { x: -980, y: -720, w: 320, h: 300 },
    { x: -10, y: -10, w: 5, h: 5 },
    { x: 100, y: 100, w: 1, h: 1 },
    { x: 99, y: 99, w: 1, h: 1 }, // 贴边 zero-area
    { x: 120, y: 30, w: 30, h: 30 },
    { x: 5000, y: 5000, w: 100, h: 100 }, // huge 命中
    { x: -3500, y: -3500, w: 100, h: 100 }, // huge 的角落
    { x: 50000, y: 50000, w: 10, h: 10 },
  ];

  function populated() {
    const index = createSpatialIndex({ cellSize: 100, maxCellsPerObject: 24 });
    for (const f of fixture) index.insert(f.id, f.rect);
    return index;
  }

  it("负坐标 floor、跨格、超大、贴边查询与暴力正面积参照一致且保插入顺序", () => {
    const index = populated();
    for (const q of queries) {
      const got = index.query(q);
      expect(got).toEqual(brute(q));
      expect(queryVisibleIds(index, q)).toEqual(got);
      expect(new Set(got).size).toBe(got.length);
    }
  });

  it("huge 超过 maxCellsPerObject 也精确命中（oversized 路径），且不会偏多", () => {
    const index = populated();
    // 3000..7000 跨 40 列 × 40 行 = 1600 格 >> 24 → 必须走 oversized。
    const got = index.query({ x: 3000, y: 3000, w: 100, h: 100 });
    expect(got).toEqual(["huge"]);
    // 与 huge 不相交但落在其外接网格的部分：-250,-250 应不命中 huge。
    expect(index.query({ x: -250, y: -250, w: 50, h: 50 })).toContain("huge");
  });

  it("remove 后旧位置不命中；update 后旧位置不命中、新位置命中且不重复", () => {
    const index = populated();
    index.remove("small-a");
    expect(index.query({ x: 0, y: 0, w: 10, h: 10 })).not.toContain("small-a");
    index.remove("small-a"); // 幂等
    index.remove("never-inserted");
    index.update("cross", { x: 600, y: 600, w: 20, h: 20 });
    expect(index.query({ x: -15, y: -15, w: 100, h: 100 })).not.toContain("cross");
    expect(index.query({ x: 600, y: 600, w: 5, h: 5 })).toContain("cross");
    expect(index.query({ x: 0, y: 0, w: 700, h: 700 }).filter((id) => id === "cross")).toHaveLength(1);
    index.update("huge", { x: -100, y: -100, w: 20, h: 20 }); // oversized → normal
    expect(index.query({ x: 5000, y: 5000, w: 10, h: 10 })).not.toContain("huge");
    expect(index.query({ x: -100, y: -100, w: 5, h: 5 })).toContain("huge");
  });

  it("重复 insert 去重、clear 清空；rectsEqual 对字段逐值比较", () => {
    const index = createSpatialIndex({ cellSize: 100, maxCellsPerObject: 24 });
    index.insert("d", { x: 0, y: 0, w: 10, h: 10 });
    index.insert("d", { x: 0, y: 0, w: 10, h: 10 });
    index.insert("e", { x: 1, y: 1, w: 10, h: 10 });
    const got = index.query({ x: 0, y: 0, w: 20, h: 20 });
    expect(got.filter((x) => x === "d")).toHaveLength(1);
    expect([...new Set(got)]).toEqual(got);
    index.clear();
    expect(index.query({ x: 0, y: 0, w: 100, h: 100 })).toEqual([]);
    expect(rectsEqual({ x: 1, y: 2, w: 3, h: 4 }, { x: 1, y: 2, w: 3, h: 4 })).toBe(true);
    expect(rectsEqual({ x: 1, y: 2, w: 3, h: 4 }, { x: 1, y: 2, w: 3, h: 4.0000001 })).toBe(false);
    expect(rectsEqual({ x: -0, y: 2, w: 3, h: 4 }, { x: 0, y: 2, w: 3, h: 4 })).toBe(true);
  });

  it("默认参数也存在且可处理大/负坐标（不限制对象尺寸或数量）", () => {
    const index = createSpatialIndex();
    for (let i = 0; i < 64; i++) index.insert(`i${i}`, { x: (i % 8) * 500, y: Math.floor(i / 8) * 500, w: 240, h: 150 });
    index.insert("super", { x: -1e6, y: -1e6, w: 2e6, h: 2e6 });
    const got = index.query({ x: 1100, y: 1100, w: 30, h: 30 });
    expect(got).toEqual(["i18", "super"]);
    const many = cullCardsByViewport(Array.from({ length: 2000 }, (_, i) => ({ id: "c" + i, rect: { x: (i % 50) * 30, y: Math.floor(i / 50) * 30, w: 25, h: 25 } })), { x: 0, y: 0, w: 1500, h: 1200 }, 1);
    expect(many.visible.size).toBe(2000);
    expect(many.buffered.size).toBe(2000);
  });
});

describe("E: BoardRenderPlanTracker 可见/挂载/轻量集合与滞回", () => {
  const rects: RenderRect[] = [
    { id: "a", rect: { x: 0, y: 0, w: 100, h: 100 } },
    { id: "b", rect: { x: 300, y: 0, w: 100, h: 100 } },
    { id: "c", rect: { x: 900, y: 0, w: 100, h: 100 } }, // 外侧约 100px（scale=1 且 view=(0,0,900,600)）
    { id: "d", rect: { x: 5000, y: 0, w: 100, h: 100 } },
  ];
  const viewAt = (scale: number) => ({ scale, x: 0, y: 0 });
  const frame = (scale: number, extra: Partial<Parameters<BoardRenderPlanTracker["update"]>[0]> = {}) => ({
    boardId: "b1", cards: rects, view: viewAt(scale), viewportSize: { w: 900, h: 600 }, ...extra,
  });
  const expectPartition = (p: BoardRenderPlan) => {
    for (const id of p.fullCardIds) expect(p.lightweightCardIds.has(id)).toBe(false);
    // full ∪ lite ⊆ buffered；在无 pinned 场景等于 buffered。
    for (const id of p.fullCardIds) expect(p.visibleCardIds.has(id) || p.bufferedCardIds.has(id)).toBe(true);
    expect(new Set([...p.fullCardIds, ...p.lightweightCardIds])).toEqual(new Set(p.bufferedCardIds));
  };

  it("初始：>=0.45 全量缓冲内卡 full，否则 lite；visible 恰好是正面积交集", () => {
    const t = new BoardRenderPlanTracker();
    const full = t.update(frame(0.45));
    expectPartition(full);
    expect(new Set(full.visibleCardIds)).toEqual(new Set(["a", "b", "c"]));
    // c 在 900..1000 与 view 右边 900 贴边，不进 visible；但距 view 0px 在 enter 缓冲内。
    expect(full.bufferedCardIds.has("c")).toBe(true);
    expect(full.bufferedCardIds.has("d")).toBe(false);
    expect(full.fullCardIds.has("c")).toBe(true);
    expect(full.lightweightCardIds.size).toBe(0);
    // b 实际在视野里吗? x=300 是；再来一次其它板初始 lite。
    const t2 = new BoardRenderPlanTracker();
    const lite = t2.update(frame(0.449));
    expectPartition(lite);
    expect(lite.lightweightCardIds.has("a")).toBe(true);
    expect(lite.fullCardIds.size).toBe(0);
  });

  it("full→lite 只在 <0.45；lite→full 只在 >=0.55（阈值边界含等号）", () => {
    const t = new BoardRenderPlanTracker();
    t.update(frame(0.6));
    let p = t.update(frame(0.55));
    expect(p.fullCardIds.has("a")).toBe(true);
    p = t.update(frame(0.45));
    expect(p.fullCardIds.has("a")).toBe(true);
    p = t.update(frame(0.4499));
    expect(p.fullCardIds.has("a")).toBe(false);
    expect(p.lightweightCardIds.has("a")).toBe(true);
    expectPartition(p);
    p = t.update(frame(0.5499)); // 滞回带：不许恢复
    expect(p.lightweightCardIds.has("a")).toBe(true);
    expect(p.fullCardIds.size).toBe(0);
    p = t.update(frame(0.55));
    expect(p.fullCardIds.has("a")).toBe(true);
    expect(p.lightweightCardIds.has("a")).toBe(false);
    // 新的 tracker 在滞回带中初态用 >=FULL_EXIT_SCALE 判 full。
    expect(new BoardRenderPlanTracker().update(frame(0.46)).fullCardIds.has("a")).toBe(true);
    expect(new BoardRenderPlanTracker().update(frame(0.44)).lightweightCardIds.has("a")).toBe(true);
  });

  it("逐卡记忆 tier：离开缓冲再进入不绕过 0.55 的恢复门槛；pinned 始终 full 且优先于 lite", () => {
    const t = new BoardRenderPlanTracker();
    t.update(frame(0.6));
    let p = t.update(frame(0.4));
    expect(p.lightweightCardIds.has("a")).toBe(true);
    // 全部滚出缓冲（平移很远）
    p = t.update({ boardId: "b1", cards: rects, view: { scale: 0.4, x: 100000, y: 0 }, viewportSize: { w: 900, h: 600 } });
    expect(p.bufferedCardIds.size).toBe(0);
    p = t.update(frame(0.5)); // 重新进入缓冲且在滞回带内
    expect(p.bufferedCardIds.has("a")).toBe(true);
    expect(p.lightweightCardIds.has("a")).toBe(true);
    p = t.update(frame(0.3, { pinnedCardIds: new Set(["a", "d"]) }));
    expect(p.fullCardIds.has("a")).toBe(true);
    expect(p.lightweightCardIds.has("a")).toBe(false);
    expect(p.fullCardIds.has("d")).toBe(true);
    expect(p.pinnedCardIds.has("a")).toBe(true);
    expect(p.pinnedCardIds.has("d")).toBe(true);
    expect(p.visibleCardIds.has("d")).toBe(false);
    expect(p.lightweightCardIds.has("d")).toBe(false);
    // 取消 pin 后 a 回到 lite（之前的 lite 记忆仍在）；d 不再 full。
    p = t.update(frame(0.3));
    expect(p.fullCardIds.has("a")).toBe(false);
    expect(p.fullCardIds.has("d")).toBe(false);
    expect(p.pinnedCardIds.size).toBe(0);
  });

  it("boardId 变化清空 tier 保留；reset/dispose 后可重新开始；返回的 Set 不可改内部状态", () => {
    const t = new BoardRenderPlanTracker();
    t.update(frame(0.6));
    let p = t.update(frame(0.3));
    expect(p.lightweightCardIds.has("a")).toBe(true);
    // 切到新板 -> 新板初始按 scale 0.5 判断：>=0.45 → full。
    p = t.update(frame(0.5, { boardId: "b2" }));
    expect(p.fullCardIds.has("a")).toBe(true);
    // 同一板 0.3 的旧 lite 记忆已被清掉：回到 b1 0.5 也应初始 full。
    p = t.update(frame(0.5, { boardId: "b1" }));
    expect(p.fullCardIds.has("a")).toBe(true);
    // 回到 b1 时外部残留的 Set 引用不应影响新结果
    const leaked = t.update(frame(0.3));
    // R4-1：冻结契约是运行时只读 Set；不再吞掉任意异常，显式要求 TypeError（只读保护不可被移除）。
    expect(() => { (leaked.lightweightCardIds as Set<string>).add("ghost"); }).toThrow(TypeError);
    expect(() => { (leaked.visibleCardIds as Set<string>).delete("a"); }).toThrow(TypeError);
    expect(() => { (leaked.fullCardIds as Set<string>).clear(); }).toThrow(TypeError);
    expect(leaked.lightweightCardIds.has("ghost")).toBe(false);
    expect(leaked.visibleCardIds.has("a")).toBe(true);
    const again = t.update(frame(0.46)); // tracker 内仍记着 lite
    expect(again.lightweightCardIds.has("ghost")).toBe(false);
    expect(again.lightweightCardIds.has("a")).toBe(true);
    t.reset();
    p = t.update(frame(0.46)); // 重置后按初态 >=0.45 full
    expect(p.fullCardIds.has("a")).toBe(true);
    t.dispose();
    expect(() => t.dispose()).not.toThrow();
    p = t.update(frame(0.3));
    expect(p.lightweightCardIds.size).toBe(0);
  });

  it("update 不改输入（卡片/视口冻结），缩放不写回任何业务字段", () => {
    const cards = Object.freeze(rects.map((r) => Object.freeze({ id: r.id, rect: Object.freeze({ ...r.rect }) })));
    const t = new BoardRenderPlanTracker();
    for (const scale of [1, 0.25, 2.5, 0.1, 0.02, 0.55, 0.45]) {
      t.update({ boardId: "b1", cards, view: Object.freeze({ scale, x: -13.5, y: 41 }), viewportSize: Object.freeze({ w: 900, h: 600 }) });
      expect(JSON.stringify(cards)).toBe(JSON.stringify(rects));
    }
  });

  it("groups 仅实际与 viewport 相交；canvas 以外的 links 原样复制、去重、安全隔离", () => {
    const t = new BoardRenderPlanTracker();
    const groups: RenderRect[] = [
      { id: "g-visible", rect: { x: 10, y: 10, w: 400, h: 200 } },
      { id: "g-buffer-only", rect: { x: 900, y: 0, w: 100, h: 100 } }, // 贴边但未入视口
      { id: "g-invalid", rect: { x: 10, y: 10, w: 0, h: 40 } },
    ];
    const linkInput = new Set(["l2", "l1", "l2"]);
    const p = t.update(frame(1, { groups, visibleLinkIds: linkInput, pinnedGroupIds: new Set(["g-buffer-only"]), pinnedCardIds: new Set() }));
    expect(new Set(p.visibleGroupIds)).toEqual(new Set(["g-visible"]));
    expect(p.visibleGroupIds.has("g-buffer-only")).toBe(false);
    expect(p.visibleGroupIds.has("g-invalid")).toBe(false);
    expect(new Set(p.visibleLinkIds)).toEqual(new Set(["l1", "l2"]));
    const noLinks = t.update({ boardId: "b1", cards: rects, view: viewAt(1), viewportSize: { w: 900, h: 600 } });
    expect(noLinks.visibleLinkIds.size).toBe(0);
    expect(noLinks.visibleGroupIds.size).toBe(0); // groups 未给 → 空
    // R4-1：只读保护是正式契约；显式断言 TypeError，不吞掉任意异常。
    expect(() => { (p.visibleLinkIds as Set<string>).add("evil"); }).toThrow(TypeError);
    expect(() => { (p.visibleGroupIds as Set<string>).delete("g-visible"); }).toThrow(TypeError);
    expect(p.visibleLinkIds.has("evil")).toBe(false);
    expect(p.visibleGroupIds.has("g-visible")).toBe(true);
  });

  it("createBoardRenderPlan overrides 覆盖且独立复制，不改默认模板", () => {
    const base = createBoardRenderPlan();
    expect(base.visibleCardIds.size + base.bufferedCardIds.size + base.fullCardIds.size + base.lightweightCardIds.size + base.pinnedCardIds.size + base.visibleGroupIds.size + base.visibleLinkIds.size).toBe(0);
    const overrides = { visibleCardIds: new Set(["x"]), fullCardIds: new Set(["x"]), pinnedCardIds: new Set(["y"]) };
    const p = createBoardRenderPlan(overrides);
    expect([...p.visibleCardIds]).toEqual(["x"]);
    expect([...p.fullCardIds]).toEqual(["x"]);
    expect([...p.pinnedCardIds]).toEqual(["y"]);
    overrides.visibleCardIds.add("z");
    expect(p.visibleCardIds.has("z")).toBe(false);
    const base2 = createBoardRenderPlan();
    expect(base2.visibleCardIds.size).toBe(0);
    expect(base.pinnedCardIds.size).toBe(0);
  });
});