import { describe, expect, it } from "vitest";
import type { DisplayLink } from "../../linkEndpoints";
import { curveGeometry } from "../../linkCurve";
import { cubicBezierIntersectsRect, cullLinksByViewport, linkCurveBounds, linkLabelBounds } from "../linkCulling";

function makeLink(overrides: Partial<DisplayLink> = {}): DisplayLink {
  const base = {
    id: "l1",
    src: "a", dst: "b", srcKind: "card", dstKind: "card",
    displaySrcId: "a", displayDstId: "b", aggregatedSrc: false, aggregatedDst: false,
    x1: 0, y1: 100, x2: 200, y2: 100,
    labelX: 100, labelY: 100, labelW: 64,
    curve: { x: 0, y: 0 }, direction: false, meaning: "关联", meaningEmpty: false, active: false, rangeVisible: true, ariaLabel: "关联",
  } as DisplayLink;
  return { ...base, ...overrides };
}

function cubicAt(p0: number, p1: number, p2: number, p3: number, t: number): number {
  const m = 1 - t;
  return m * m * m * p0 + 3 * m * m * t * p1 + 3 * m * t * t * p2 + t * t * t * p3;
}

describe("linkCurveBounds / cubicBezierIntersectsRect", () => {
  it("uses the control hull, including dragged curve offsets", () => {
    const link = makeLink({ curve: { x: 20, y: -200 } });
    const g = curveGeometry(link);
    const bounds = linkCurveBounds(link);
    expect(bounds.x).toBe(Math.min(0, 200, g.c1x, g.c2x));
    expect(bounds.y).toBe(-100);
    expect(bounds.y + bounds.h).toBe(100);
    expect(bounds.x + bounds.w).toBe(Math.max(0, 200, g.c1x, g.c2x));
    // 用户拖动偏移真的抬升包围盒，而不是端点盒。
    expect(linkCurveBounds(makeLink({ curve: { x: 0, y: 0 } })).y).toBe(100);
  });

  it("rejects rects that hit the control bbox but not the curve", () => {
    // 默认水平出线曲线凸包覆盖整段 x/y 盒，曲线最高只到 y=100。
    const link = makeLink();
    const g = curveGeometry(link);
    expect(linkCurveBounds(link)).toEqual({ x: 0, y: 100, w: 200, h: 0 });
    expect(cubicBezierIntersectsRect(link.x1, link.y1, g.c1x, g.c1y, g.c2x, g.c2y, link.x2, link.y2, { x: 20, y: 130, w: 20, h: 20 })).toBe(false);
    // 反向证明 bbox 的确撞上了这个 rect 之外的地方；换真实曲线的弧形。
    expect(cubicBezierIntersectsRect(0, 0, 200, 0, 200, 200, 0, 200, { x: 2, y: 2, w: 5, h: 5 })).toBe(false);
    // t≈0.2 时的曲线点是 (96, 20.8)：包围盒大，但该块确实有曲线经过。
    expect(cubicAt(0, 200, 200, 0, 0.2)).toBeCloseTo(96);
    expect(cubicAt(0, 0, 200, 200, 0.2)).toBeCloseTo(20.8);
    expect(cubicBezierIntersectsRect(0, 0, 200, 0, 200, 200, 0, 200, { x: 94, y: 18, w: 8, h: 8 })).toBe(true);
  });

  it("detects a curve crossing a viewport that only sits on a bbox corner", () => {
    const view = { x: 73, y: 86, w: 10, h: 5 };
    const p = [0, 0, 100, 100, 100, 100, 0, 100];
    // 曲线中点 t=0.5 = (75, 87.5)，落在视口里；包围盒在该处只露出右上角。
    expect(cubicAt(0, p[2], p[4], p[6], 0.5)).toBe(75);
    expect(cubicAt(0, p[3], p[5], p[7], 0.5)).toBe(87.5);
    expect(cubicBezierIntersectsRect(p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7], view)).toBe(true);
    // 端点盒子碰不到视口，只有曲线本身靠过来。
    expect(cubicBezierIntersectsRect(p[0], p[1], p[0], p[1], p[6], p[7], p[6], p[7], view)).toBe(false);
    expect(cubicBezierIntersectsRect(0, 0, 100, 100, 100, 100, 0, 100, { x: 0, y: 86, w: 5, h: 5 })).toBe(false);
  });

  it("handles endpoint containment, boundaries, zero-size inputs and non-finite values", () => {
    const view = { x: 10, y: 10, w: 20, h: 20 };
    expect(cubicBezierIntersectsRect(15, 15, 1000, 1000, -1000, -1000, -1000, 1000, view)).toBe(true);
    expect(cubicBezierIntersectsRect(0, 0, 100, 0, 100, 0, 0, 0, view)).toBe(false);
    expect(cubicBezierIntersectsRect(0, 0, 100, 0, 100, 0, 0, 0, { x: 40, y: 0, w: 20, h: 1 })).toBe(true);
    expect(cubicBezierIntersectsRect(0, 0, 100, 0, 100, 0, 0, 0, { x: 40, y: 0, w: 20, h: 0 })).toBe(false);
    expect(cubicBezierIntersectsRect(NaN, 0, 100, 0, 100, 0, 0, 0, view)).toBe(false);
  });
});

describe("cullLinksByViewport", () => {
  const curveLink = makeLink({ id: "curve", curve: { x: 0, y: -200 }, labelY: 100 });
  const topView = { x: 95, y: -55, w: 10, h: 10 };

  it("keeps a curve whose endpoints and default hull are outside but bends through view", () => {
    const g = curveGeometry(curveLink);
    expect(g.c1y).toBe(-100);
    expect(cubicAt(100, g.c1y, g.c2y, 100, 0.5)).toBe(-50);
    const result = cullLinksByViewport([curveLink], topView);
    expect([...result.visibleLinkIds]).toEqual(["curve"]);
    // 标签实际仍在 y=100 的远端点；只保留线，不显示标签。
    expect([...result.labelVisibleLinkIds]).toEqual([]);
    expect(result.boundsById.get("curve")?.y).toBe(-100);
  });

  it("hides a link when only its control bbox overlaps the view", () => {
    const link = makeLink({ x1: 0, y1: 0, x2: 200, y2: 200, labelX: 100, labelY: 100, labelW: 20 });
    const g = curveGeometry(link);
    const view = { x: 190, y: 10, w: 30, h: 30 };
    expect(Math.max(g.c1x, g.c2x, link.x1, link.x2)).toBeGreaterThanOrEqual(190);
    expect(cullLinksByViewport([link], view).visibleLinkIds.size).toBe(0);
    expect(cullLinksByViewport([link], { x: 45, y: 16, w: 10, h: 10 }).visibleLinkIds.has(link.id)).toBe(true);
    // 近角只落在控制点包围盒里，曲线离这里还很远。
    expect(cullLinksByViewport([link], { x: 1, y: 8, w: 4, h: 4 }).visibleLinkIds.size).toBe(0);
  });

  it("shows a label whose box enters the view even when the curve is outside", () => {
    const link = makeLink({ labelX: 500, labelY: 500, labelW: 80 });
    const view = { x: 530, y: 490, w: 10, h: 12 };
    const result = cullLinksByViewport([link], view);
    expect([...result.visibleLinkIds]).toEqual(["l1"]);
    expect([...result.labelVisibleLinkIds]).toEqual(["l1"]);
    // label 高 24 + pad 4：y 从 500-16=484 到 500+16=516。
    expect(linkLabelBounds(link)).toEqual({ x: 500 - 44, y: 484, w: 88, h: 32 });
    expect(cullLinksByViewport([link], { x: 500, y: 517, w: 10, h: 1 }).visibleLinkIds.has("l1")).toBe(false);
    expect(cullLinksByViewport([link], { x: 500, y: 515, w: 10, h: 1 }, { labelHeight: 40 }).labelVisibleLinkIds.has("l1")).toBe(true);
    expect(cullLinksByViewport([link], { x: 500 - 50, y: 490, w: 20, h: 10 }, { labelPad: 12 }).labelVisibleLinkIds.has("l1")).toBe(true);
  });

  it("activeLinkId and pinned links stay visible and force their label visible even if DisplayLink.active is false", () => {
    const idle = makeLink({ id: "idle", labelX: 5000, labelY: 5000 });
    const picked = makeLink({ id: "picked", labelX: 5000, labelY: 5000, active: false });
    const pinned = makeLink({ id: "pinned", labelX: 5000, labelY: 5000, active: false });
    const farView = { x: 0, y: 0, w: 10, h: 10 };
    const plain = cullLinksByViewport([idle, picked, pinned], farView, { activeLinkId: "picked", pinnedLinkIds: new Set(["pinned"]) });
    expect([...plain.visibleLinkIds]).toEqual(["picked", "pinned"]);
    expect([...plain.labelVisibleLinkIds]).toEqual(["picked", "pinned"]);
    // 投影自带 active=true 但当前 activeLinkId 为空：不额外保留。
    expect(cullLinksByViewport([makeLink({ id: "stale", labelX: 5000, labelY: 5000, active: true })], farView, { activeLinkId: null }).visibleLinkIds.size).toBe(0);
    // 不传 activeLinkId 时兼容投影 active。
    expect(cullLinksByViewport([makeLink({ id: "proj", labelX: 5000, labelY: 5000, active: true })], farView).labelVisibleLinkIds.has("proj")).toBe(true);
  });

  it("preserves input order, deduplicates ids, returns fresh collections and never mutates inputs", () => {
    const a = makeLink({ id: "b", labelX: 5000, labelY: 5000, labelW: 5 });
    const b = makeLink({ id: "a", labelX: 5000, labelY: 5000, labelW: 50 });
    const duplicate = makeLink({ id: "b", labelX: 5000, labelY: 5000, labelW: 999 });
    const input = Object.freeze([a, b, duplicate]);
    const pinnedInput = new Set(["b"]);
    const options = { pinnedLinkIds: pinnedInput, activeLinkId: "a" as string | null };
    const result = cullLinksByViewport(input, { x: 0, y: 0, w: 10, h: 10 }, options);
    expect([...result.visibleLinkIds]).toEqual(["b", "a"]);
    expect([...result.labelVisibleLinkIds]).toEqual(["b", "a"]);
    expect([...result.boundsById.keys()]).toEqual(["b", "a"]);
    expect(result.boundsById.get("b")).toEqual(linkCurveBounds(a));
    expect([...pinnedInput]).toEqual(["b"]);
    expect(a.labelW).toBe(5);
    // 调用方刻意强改只读 Set：内部/下一次输出不受影响。
    (result.visibleLinkIds as unknown as Set<string>).add("zz");
    (result.labelVisibleLinkIds as unknown as Set<string>).add("zz");
    const again = cullLinksByViewport(input, { x: 0, y: 0, w: 10, h: 10 }, options);
    expect(again.visibleLinkIds.has("zz")).toBe(false);
    expect(again.labelVisibleLinkIds.has("zz")).toBe(false);
  });

  it("returns nothing when the view is empty or degenerate unless active/pinned", () => {
    const link = makeLink();
    for (const view of [{ x: 0, y: 0, w: 0, h: 100 }, { x: NaN, y: 0, w: 10, h: 10 }]) {
      const result = cullLinksByViewport([link], view);
      expect(result.visibleLinkIds.size).toBe(0);
      expect(result.labelVisibleLinkIds.size).toBe(0);
      expect(result.boundsById.size).toBe(1);
    }
    const pinned = cullLinksByViewport([link], { x: 0, y: 0, w: 0, h: 0 }, { pinnedLinkIds: new Set(["l1"]) });
    expect(pinned.visibleLinkIds.has("l1")).toBe(true);
  });
});
