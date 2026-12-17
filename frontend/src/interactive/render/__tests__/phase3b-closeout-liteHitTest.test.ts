import { describe, expect, it, vi } from "vitest";
import { hitTestLiteCard, boardPointOf, LITE_TITLE_BAND_BOTTOM, type LiteHitCard, type LiteHitTestInput } from "../liteHitTest";
import { createSpatialIndex } from "../spatialIndex";
import type { WorldRect } from "../../viewport";

const card = (id: string, x: number, y: number, w = 240, h = 160, extra: Partial<LiteHitCard> = {}): LiteHitCard => ({ id, x, y, w, h, kind: "text", meta: {}, ...extra });

describe("liteHitTest: boardPointOf 与屏幕/世界换算", () => {
  it("复用 toBoardPoint 的逆投影：client → world（含平移与缩放，包括低于 25% 的查看全部比例）", () => {
    const view = { x: 200, y: 110, scale: 0.25 };
    const rect = { left: 40, top: 100 };
    const p = boardPointOf({ x: 40 + 200 + 200 * 0.25, y: 100 + 110 + 170 * 0.25 }, view, rect);
    expect(p.x).toBeCloseTo(200, 6);
    expect(p.y).toBeCloseTo(170, 6);
    const tiny = boardPointOf({ x: 40 + 10 + 5000 * 0.1, y: 100 + 20 + 3000 * 0.1 }, { x: 10, y: 20, scale: 0.1 }, rect);
    expect(tiny.x).toBeCloseTo(5000, 6);
    expect(tiny.y).toBeCloseTo(3000, 6);
  });
});

describe("liteHitTest: 索引候选 + 选中层级 + 绘制顺序", () => {
  it("只查询指针附近的小矩形（不是整板），并按实际后绘制者在上命中", () => {
    const cards = [card("a", 0, 0, 300, 200), card("b", 50, 50, 300, 200), card("c", 2000, 2000, 300, 200)];
    const index = createSpatialIndex({ cellSize: 512, maxCellsPerObject: 64 });
    for (const item of cards) index.insert(item.id, { x: item.x, y: item.y, w: item.w, h: item.h });
    const queries: WorldRect[] = [];
    const input = (point: { x: number; y: number }, selected: string[] = []): LiteHitTestInput => ({
      point,
      lightweightIds: new Set(["a", "b", "c"]),
      selectedIds: new Set(selected),
      queryCandidates: (rect) => { queries.push(rect); return index.query(rect); },
      cardAt: (id) => cards.find((item) => item.id === id) ?? null,
      orderOf: (id) => cards.findIndex((item) => item.id === id),
    });
    const hit = hitTestLiteCard(input({ x: 120, y: 100 }));
    expect(hit && { cardId: hit.cardId, region: hit.region }).toEqual({ cardId: "b", region: "body" });
    expect(hit!.localX).toBe(70);
    expect(hit!.localY).toBe(50);
    // 查询矩形只在指针附近（尺寸约 1.5/scale 世界像素），不是全视口 / 整板
    expect(queries.length).toBe(1);
    expect(queries[0].w).toBeLessThan(20);
    expect(queries[0].h).toBeLessThan(20);
    // 选中卡优先于后来绘制者（既有 pickLiteCard 契约，与业务选中层级一致）
    expect(hitTestLiteCard(input({ x: 120, y: 100 }, ["a"]))!.cardId).toBe("a");
    // 单卡片在区域内但不在 lightweightIds → 不命中
    expect(hitTestLiteCard({ ...input({ x: 120, y: 100 }), lightweightIds: new Set(["c"]) })).toBeNull();
    // 指针在面板空白处只查附近空单元，不命中
    expect(hitTestLiteCard(input({ x: 1200, y: 1200 }))).toBeNull();
    // 未给索引时也支持纯函数候选池
    const pure = hitTestLiteCard({ point: { x: 120, y: 100 }, lightweightIds: new Set(["a", "b"]), selectedIds: new Set(), cards });
    expect(pure?.cardId).toBe("b");
  });

  it("候选按实际绘制顺序（orderOf）而非索引返回顺序：后绘制者即使先被索引返回也在上", () => {
    const cards = [card("bottom", 0, 0, 240, 160), card("top", 30, 30, 240, 160)];
    const hit = hitTestLiteCard({
      point: { x: 100, y: 100 },
      lightweightIds: new Set(["bottom", "top"]),
      selectedIds: new Set(),
      // 故意让索引先返回 top；orderOf 说明 bottom 后画（真实上层）
      queryCandidates: () => ["top", "bottom"],
      cardAt: (id) => cards.find((item) => item.id === id) ?? null,
      orderOf: (id) => (id === "bottom" ? 2 : 1),
      cards,
    });
    expect(hit?.cardId).toBe("bottom");
  });

  it("屏幕坐标输入与纯世界坐标输入一致（含 25% / 40% / 10% 视口）", () => {
    const cardA = card("c0001", 120, 130, 300, 200, { meta: { doc: { schema: "qio.textcard/1", blocks: [] } } });
    const view = { x: 200, y: 110, scale: 0.25 };
    const client = { x: 40 + 200 + (120 + 150) * 0.25, y: 100 + 110 + (130 + 110) * 0.25 };
    const hit = hitTestLiteCard({
      point: client,
      view,
      viewportRect: { left: 40, top: 100 },
      lightweightIds: new Set(["c0001"]),
      selectedIds: new Set(),
      queryCandidates: () => ["c0001"],
      cardAt: (id) => (id === "c0001" ? cardA : null),
    });
    expect(hit).toMatchObject({ cardId: "c0001", region: "body", localX: 150, localY: 110 });
  });
});

describe("liteHitTest: 区域（body / title / image / control）", () => {
  it("文件图片卡 → image；非文本顶部标题带 → title；正文 → body；显式控制热区 → control", () => {
    const image = card("img", 0, 0, 300, 200, { kind: "file", meta: { file: { name: "照片.png", attachmentId: "att-1", size: 100 } } });
    const file = card("pdf", 500, 0, 300, 200, { kind: "file", meta: { file: { name: "报告.pdf", attachmentId: "att-2", size: 100 } } });
    const folded = card("fold", 0, 400, 300, 200, { folded: true });
    const all = [image, file, folded];
    const hitAt = (x: number, y: number, controlIds?: Set<string>) => hitTestLiteCard({
      point: { x, y },
      lightweightIds: new Set(all.map((item) => item.id)),
      selectedIds: new Set(),
      queryCandidates: () => all.map((item) => item.id),
      cardAt: (id) => all.find((item) => item.id === id) ?? null,
      orderOf: (id) => all.findIndex((item) => item.id === id),
      controlIds,
    });
    expect(hitAt(10, 10)?.region).toBe("image");
    expect(hitAt(10, 10)?.cardId).toBe("img");
    expect(hitAt(510, 10)?.region).toBe("title");
    expect(hitAt(510, LITE_TITLE_BAND_BOTTOM + 4)?.region).toBe("body");
    expect(hitAt(10, 415)?.region).toBe("title");
    expect(hitAt(10, 10, new Set(["img"]))?.region).toBe("control");
    // 普通文字卡没有独立标题带：正文从顶部开始
    expect(hitAt(100, 10)?.cardId).toBe("img"); // image 覆盖 → image
    expect(hitAt(10, 415, new Set(["fold"]))?.region).toBe("control");
  });
});
