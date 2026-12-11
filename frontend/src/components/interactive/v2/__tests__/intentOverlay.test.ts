/**
 * 意图叠层纯几何模块（intentOverlay.ts）单测。
 *
 * 覆盖「意图卡真实位置 + 屏外水滴箭头 + 平滑平移」的数学底座：
 * - 锚点四方向落位、越界翻面、夹进板面；
 * - 板面坐标 <-> 屏幕坐标互转（含非法缩放的有限值兜底）；
 * - 相交 / 可见性（只碰边不算）；
 * - 方位角与视口四边落点（四边各一例 + 斜向 + 零向量）；
 * - 屏外卡扇区合并（同向合并 big、异向分开、屏外过滤、稳定顺序）；
 * - 居中 / 全览视野的数学结果；
 * - cubic-bezier 缓动（端点、已知值、恒等、单调性）。
 *
 * 这些函数是纯函数，不碰 DOM / store，所以测试不需要挂组件。
 */
import { describe, expect, it } from "vitest";
import {
  ANCHOR_GAP,
  BEARING_INSET,
  DEFAULT_SECTOR_DEG,
  boardToScreen,
  bearingTo,
  clampCardToBounds,
  cubicBezierEase,
  groupOffscreen,
  intersects,
  isCardVisible,
  rectToScreen,
  resolveAnchorPoint,
  screenToBoard,
  viewToCenterCard,
  viewToFitRects,
} from "../intentOverlay";
import type { AnchorSide, IntentAnchor, OverlayView, Rect } from "../intentOverlay";

const BOUNDS: Rect = { x: 0, y: 0, w: 1000, h: 600 };
const identityView: OverlayView = { x: 0, y: 0, scale: 1 };

function viewport(): Rect {
  return { x: 0, y: 0, w: 1000, h: 600 };
}

function anchor(side: AnchorSide, gap?: number): IntentAnchor {
  return gap === undefined ? { card_id: "base", side } : { card_id: "base", side, gap };
}

describe("坐标互转：板面 <-> 屏幕", () => {
  it("boardToScreen 按 view 正投影，screenToBoard 是它的逆运算（往返无损）", () => {
    const view: OverlayView = { x: 100, y: 50, scale: 2 };
    expect(boardToScreen({ x: 10, y: 20 }, view)).toEqual({ x: 120, y: 90 });
    expect(screenToBoard({ x: 120, y: 90 }, view)).toEqual({ x: 10, y: 20 });

    const boardPoint = { x: 37.5, y: -12.25 };
    const round = screenToBoard(boardToScreen(boardPoint, view), view);
    expect(round.x).toBeCloseTo(boardPoint.x, 10);
    expect(round.y).toBeCloseTo(boardPoint.y, 10);
  });

  it("rectToScreen 同时投影左上角与宽高", () => {
    const view: OverlayView = { x: 100, y: 50, scale: 2 };
    expect(rectToScreen({ x: 10, y: 20, w: 5, h: 7 }, view)).toEqual({
      x: 120,
      y: 90,
      w: 10,
      h: 14,
    });
  });

  it("非法缩放 / 非有限原点兜底为确定值，绝不产生 NaN 或 Infinity", () => {
    // 首帧 / jsdom 可能还没有真实几何：scale 0 / NaN 统一按 1 处理，保证逆运算可做。
    const bad = { x: Number.NaN, y: Number.POSITIVE_INFINITY, scale: 0 } as OverlayView;
    expect(boardToScreen({ x: Number.NaN, y: 2 }, bad)).toEqual({ x: 0, y: 2 });
    expect(screenToBoard({ x: 10, y: 20 }, bad)).toEqual({ x: 10, y: 20 });
    expect(rectToScreen({ x: 0, y: 0, w: 10, h: 10 }, bad)).toEqual({
      x: 0,
      y: 0,
      w: 10,
      h: 10,
    });
    const badView = { x: 0, y: 0, scale: Number.NaN } as OverlayView;
    const projected = boardToScreen({ x: 5, y: 6 }, badView);
    expect(Number.isFinite(projected.x)).toBe(true);
    expect(Number.isFinite(projected.y)).toBe(true);
  });
});

describe("intersects：只碰边 / 碰角不算相交", () => {
  it("重叠与包含为 true，分离、碰边、空矩形为 false", () => {
    const base: Rect = { x: 0, y: 0, w: 10, h: 10 };
    expect(intersects(base, { x: 5, y: 5, w: 10, h: 10 })).toBe(true);
    expect(intersects(base, { x: 10, y: 0, w: 10, h: 10 })).toBe(false); // 只碰右边
    expect(intersects(base, { x: 10, y: 10, w: 10, h: 10 })).toBe(false); // 只碰角
    expect(intersects(base, { x: 100, y: 0, w: 10, h: 10 })).toBe(false);
    expect(intersects(base, { x: 0, y: 10, w: 10, h: 10 })).toBe(false); // 只碰底边
    expect(intersects({ x: 0, y: 0, w: 0, h: 10 }, base)).toBe(false); // 空矩形
    expect(intersects(base, { x: 20, y: 0, w: Number.NaN, h: 10 })).toBe(false);
    expect(intersects({ x: 0, y: 0, w: 100, h: 100 }, { x: 10, y: 10, w: 5, h: 5 })).toBe(true);
  });
});

describe("isCardVisible：卡的屏幕矩形与视口有面积交集", () => {
  it("部分在屏内 → true；完全屏外 / 只在边缘相切 → false", () => {
    const vp = viewport();
    expect(isCardVisible({ x: 900, y: 550, w: 200, h: 100 }, vp, identityView)).toBe(true);
    expect(isCardVisible({ x: 1000, y: 0, w: 100, h: 100 }, vp, identityView)).toBe(false);
    expect(isCardVisible({ x: -100, y: 0, w: 100, h: 100 }, vp, identityView)).toBe(false); // 恰好贴左边
    expect(isCardVisible({ x: 0, y: 0, w: 10, h: 10 }, vp, identityView)).toBe(true);
  });

  it("按 view 投影后再判断（板面远处的小卡缩放后可能进屏）", () => {
    const zoomed: OverlayView = { x: 100, y: 50, scale: 2 };
    // 板面 (400,200,100,100) -> 屏幕 (900,450,200,200)：部分进屏。
    expect(isCardVisible({ x: 400, y: 200, w: 100, h: 100 }, viewport(), zoomed)).toBe(true);
    // 板面 (430,260,10,10) -> y 屏幕 570..590：仍在屏内。
    expect(isCardVisible({ x: 430, y: 260, w: 10, h: 10 }, viewport(), zoomed)).toBe(true);
    // 板面 (800,200,100,100) -> 屏幕 x 1700 起飞出屏。
    expect(isCardVisible({ x: 800, y: 200, w: 100, h: 100 }, viewport(), zoomed)).toBe(false);
  });
});

describe("bearingTo：从视口中心指向矩形中心，落点在视口边框", () => {
  it("右侧：angle = 0，落点在右边缘内缩处", () => {
    const result = bearingTo({ x: 700, y: 280, w: 100, h: 40 }, viewport());
    expect(result.angle).toBe(0);
    expect(result.point.x).toBe(1000 - BEARING_INSET);
    expect(result.point.y).toBe(300);
  });

  it("左侧：angle = π，落点在左边缘内缩处", () => {
    const result = bearingTo({ x: 100, y: 280, w: 100, h: 40 }, viewport());
    expect(result.angle).toBeCloseTo(Math.PI, 12);
    expect(result.point).toEqual({ x: BEARING_INSET, y: 300 });
  });

  it("下方（屏幕 y 向下）：angle = π/2，落点在下边缘内缩处", () => {
    const result = bearingTo({ x: 450, y: 500, w: 100, h: 40 }, viewport());
    expect(result.angle).toBeCloseTo(Math.PI / 2, 12);
    expect(result.point).toEqual({ x: 500, y: 600 - BEARING_INSET });
  });

  it("上方：angle = -π/2，落点在上边缘内缩处", () => {
    const result = bearingTo({ x: 450, y: 50, w: 100, h: 40 }, viewport());
    expect(result.angle).toBeCloseTo(-Math.PI / 2, 12);
    expect(result.point).toEqual({ x: 500, y: BEARING_INSET });
  });

  it("斜向：先命中的边决定落点（右下方向先撞下边）", () => {
    // 中心 (800,500)：dx=300、dy=200；到右边缘 488/300≈1.63，到上/下边缘 288/200=1.44。
    const result = bearingTo({ x: 750, y: 480, w: 100, h: 40 }, viewport());
    expect(result.angle).toBeCloseTo(Math.atan2(200, 300), 12);
    expect(result.point.y).toBeCloseTo(600 - BEARING_INSET, 6);
    expect(result.point.x).toBeCloseTo(500 + (300 / 200) * (600 - BEARING_INSET - 300), 4);
  });

  it("矩形中心与视口中心重合（零向量）按 +x 处理", () => {
    const result = bearingTo({ x: 490, y: 290, w: 20, h: 20 }, viewport());
    expect(result.angle).toBe(0);
    expect(result.point).toEqual({ x: 1000 - BEARING_INSET, y: 300 });
  });

  it("inset 可配置；视口不从 (0,0) 开始时按视口自身边界计算", () => {
    const custom = bearingTo({ x: 700, y: 280, w: 100, h: 40 }, viewport(), 30);
    expect(custom.point).toEqual({ x: 970, y: 300 });

    const offsetViewport: Rect = { x: 100, y: 50, w: 1000, h: 600 };
    const offset = bearingTo({ x: 800, y: 330, w: 100, h: 40 }, offsetViewport);
    // 视口中心 (600,350)，矩形中心 (850,350)：纯 +x。
    expect(offset.angle).toBe(0);
    expect(offset.point).toEqual({ x: 100 + 1000 - BEARING_INSET, y: 350 });
  });

  it("inset 大到超过半宽时仍保证落点有限且落在视口内", () => {
    const result = bearingTo({ x: 700, y: 280, w: 100, h: 40 }, viewport(), 9999);
    expect(Number.isFinite(result.point.x)).toBe(true);
    expect(Number.isFinite(result.point.y)).toBe(true);
    expect(result.point.x).toBeGreaterThanOrEqual(0);
    expect(result.point.x).toBeLessThanOrEqual(1000);
  });

  it("退化视口（宽 0）不产生 NaN", () => {
    const result = bearingTo({ x: 10, y: 10, w: 10, h: 10 }, { x: 0, y: 0, w: 0, h: 600 });
    expect(Number.isFinite(result.angle)).toBe(true);
    expect(Number.isFinite(result.point.x)).toBe(true);
    expect(Number.isFinite(result.point.y)).toBe(true);
  });
});

describe("groupOffscreen：屏外卡按扇区合并", () => {
  // 视口 1000x600，中心 (500,300)。
  const a = { id: "a", rect: { x: 1100, y: 280, w: 100, h: 40 } }; // 中心 (1150,300)：angle 0
  const b = { id: "b", rect: { x: 1100, y: 290, w: 100, h: 40 } }; // 中心 (1150,310)：angle≈0.0154（同扇区）
  const c = { id: "c", rect: { x: 400, y: 700, w: 200, h: 100 } }; // 中心 (500,750)：angle π/2
  const d = { id: "d", rect: { x: 100, y: 100, w: 100, h: 50 } }; // 屏内：必须被过滤
  const e = { id: "e", rect: { x: -200, y: 280, w: 100, h: 40 } }; // 中心 (-150,300)：angle π

  it("同扇区合并（big=true）、异向分开、屏外过滤、顺序按首成员且稳定", () => {
    const groups = groupOffscreen([a, c, b, d, e], viewport(), identityView);
    expect(groups.map((group) => group.ids)).toEqual([["a", "b"], ["c"], ["e"]]);
    expect(groups.map((group) => group.big)).toEqual([true, false, false]);

    // 同扇区角度取成员平均，落点用平均角反算到右边缘（不是成员落点的平均）。
    const mean = Math.atan2(10, 650) / 2;
    expect(groups[0].angle).toBeCloseTo(mean, 12);
    expect(groups[0].point.x).toBeCloseTo(1000 - BEARING_INSET, 6);
    expect(groups[0].point.y).toBeCloseTo(300 + Math.tan(mean) * (1000 - BEARING_INSET - 500), 6);

    expect(groups[1].angle).toBeCloseTo(Math.PI / 2, 12);
    expect(groups[1].point).toEqual({ x: 500, y: 600 - BEARING_INSET });
    expect(groups[2].angle).toBeCloseTo(Math.PI, 12);
    expect(groups[2].point).toEqual({ x: BEARING_INSET, y: 300 });
  });

  it("扇区角宽可配置（180°：扇区以 0° 为中心，右侧一组、左侧一组）", () => {
    // 2026-12-10：扇区改为「以 0° 为中心」切（否则右侧 357°/3° 会被拆成两个桶，同向不合并）。
    // 180° 时右半平面（-90°..90°）一组、左半平面（90°..270°）一组。
    const groups = groupOffscreen([a, c, b, d, e], viewport(), identityView, 180);
    expect(groups.map((group) => group.ids)).toEqual([["a", "b"], ["c", "e"]]);
    expect(groups.map((group) => group.big)).toEqual([true, true]);
    const meanRight = Math.atan2(10, 650) / 2;
    expect(groups[0].angle).toBeCloseTo(meanRight, 12);
    expect(groups[0].point.x).toBeCloseTo(1000 - BEARING_INSET, 6);
    expect(groups[1].angle).toBeCloseTo(((Math.PI / 2 + Math.PI) / 2), 12);
  });

  it("没有屏外卡时返回空数组", () => {
    expect(groupOffscreen([], viewport(), identityView)).toEqual([]);
    expect(groupOffscreen([d], viewport(), identityView)).toEqual([]);
  });

  it("sectorDeg 非法（0 / 负数 / NaN）退回默认 45°", () => {
    expect(DEFAULT_SECTOR_DEG).toBe(45);
    for (const sectorDeg of [0, -90, Number.NaN]) {
      const groups = groupOffscreen([a, e], viewport(), identityView, sectorDeg);
      expect(groups.map((group) => group.ids)).toEqual([["a"], ["e"]]);
    }
  });

  it("缩放视图下先投影再判断屏外", () => {
    // 板面 (1000,0,100,40)：identity 下完全屏外；视图 scale 0.5 + 平移后进屏。
    const card = { id: "far", rect: { x: 1000, y: 0, w: 100, h: 40 } };
    expect(groupOffscreen([card], viewport(), identityView)).toHaveLength(1);
    const zoomed: OverlayView = { x: 0, y: 0, scale: 0.5 };
    // 投影后 x 500..550，y 0..20：在屏内。
    expect(groupOffscreen([card], viewport(), zoomed)).toEqual([]);
  });
});

describe("resolveAnchorPoint：卡贴在锚点卡的一侧", () => {
  const anchorRect: Rect = { x: 400, y: 200, w: 100, h: 60 };
  const card = { w: 120, h: 50 };

  it("四个方向：右/左竖向居中，下/上横向居中，默认间距", () => {
    expect(ANCHOR_GAP).toBe(12);
    expect(resolveAnchorPoint(anchor("right"), anchorRect, card, BOUNDS)).toEqual({ x: 512, y: 205 });
    expect(resolveAnchorPoint(anchor("left"), anchorRect, card, BOUNDS)).toEqual({ x: 268, y: 205 });
    expect(resolveAnchorPoint(anchor("below"), anchorRect, card, BOUNDS)).toEqual({ x: 390, y: 272 });
    expect(resolveAnchorPoint(anchor("above"), anchorRect, card, BOUNDS)).toEqual({ x: 390, y: 138 });
  });

  it("gap 可配置；非法 gap 退回默认值", () => {
    expect(resolveAnchorPoint(anchor("right", 24), anchorRect, card, BOUNDS)).toEqual({
      x: 524,
      y: 205,
    });
    expect(resolveAnchorPoint(anchor("right", 0), anchorRect, card, BOUNDS)).toEqual({
      x: 500,
      y: 205,
    });
    expect(resolveAnchorPoint(anchor("right", Number.NaN), anchorRect, card, BOUNDS)).toEqual({
      x: 512,
      y: 205,
    });
  });

  it("锚点卡几何还没量到（null）→ null，不编造位置", () => {
    expect(resolveAnchorPoint(anchor("right"), null, card, BOUNDS)).toBeNull();
  });

  it("贴边放不下时翻到对面：右->左、左->右、下->上、上->下", () => {
    expect(
      resolveAnchorPoint(anchor("right"), { x: 900, y: 200, w: 80, h: 60 }, card, BOUNDS),
    ).toEqual({ x: 768, y: 205 });
    expect(
      resolveAnchorPoint(anchor("left"), { x: 10, y: 200, w: 100, h: 60 }, card, BOUNDS),
    ).toEqual({ x: 122, y: 205 });
    expect(
      resolveAnchorPoint(anchor("below"), { x: 400, y: 540, w: 100, h: 60 }, card, BOUNDS),
    ).toEqual({ x: 390, y: 478 });
    expect(
      resolveAnchorPoint(anchor("above"), { x: 400, y: 10, w: 100, h: 60 }, card, BOUNDS),
    ).toEqual({ x: 390, y: 82 });
  });

  it("两侧都放不下时把整卡夹进 bounds", () => {
    const narrow: Rect = { x: 0, y: 0, w: 300, h: 200 };
    expect(
      resolveAnchorPoint(anchor("right"), { x: 0, y: 0, w: 250, h: 60 }, card, narrow),
    ).toEqual({ x: 180, y: 5 });
  });

  it("卡比板面还大时夹到起点，不产生负数或 NaN", () => {
    expect(
      resolveAnchorPoint(
        anchor("right"),
        { x: 0, y: 0, w: 10, h: 10 },
        { w: 150, h: 60 },
        { x: 0, y: 0, w: 100, h: 100 },
      ),
    ).toEqual({ x: 0, y: 0 });
    const bad = resolveAnchorPoint(
      anchor("right"),
      { x: Number.NaN, y: Number.NaN, w: Number.NaN, h: Number.NaN },
      { w: Number.NaN, h: Number.NaN },
      BOUNDS,
    );
    expect(bad).not.toBeNull();
    expect(Number.isFinite(bad?.x)).toBe(true);
    expect(Number.isFinite(bad?.y)).toBe(true);
  });
});

describe("clampCardToBounds：整卡夹进板面范围", () => {
  it("左上越界夹到 0，右下越界夹到 bounds 减卡尺寸", () => {
    expect(clampCardToBounds({ x: -50, y: -20 }, { w: 100, h: 50 }, BOUNDS)).toEqual({ x: 0, y: 0 });
    expect(clampCardToBounds({ x: 980, y: 590 }, { w: 100, h: 50 }, BOUNDS)).toEqual({
      x: 900,
      y: 550,
    });
    expect(clampCardToBounds({ x: 200, y: 200 }, { w: 100, h: 50 }, BOUNDS)).toEqual({
      x: 200,
      y: 200,
    });
  });

  it("卡比 bounds 大 / 输入非法时也给有限值", () => {
    expect(
      clampCardToBounds({ x: 10, y: 10 }, { w: 200, h: 200 }, { x: 0, y: 0, w: 100, h: 100 }),
    ).toEqual({ x: 0, y: 0 });
    const clamped = clampCardToBounds(
      { x: Number.NaN, y: Number.POSITIVE_INFINITY },
      { w: Number.NaN, h: -5 },
      BOUNDS,
    );
    expect(clamped).toEqual({ x: 0, y: 0 });
  });
});

describe("viewToCenterCard：把卡居中到视口（scale 不变）", () => {
  it("卡的屏幕中心落在视口中心", () => {
    const view: OverlayView = { x: 10, y: 20, scale: 2 };
    const card: Rect = { x: 100, y: 50, w: 40, h: 20 };
    const centered = viewToCenterCard(card, { w: 1000, h: 600 }, view);
    expect(centered).toEqual({ x: 260, y: 180, scale: 2 });

    const center = boardToScreen({ x: card.x + card.w / 2, y: card.y + card.h / 2 }, centered);
    expect(center.x).toBeCloseTo(500, 10);
    expect(center.y).toBeCloseTo(300, 10);
  });

  it("非法 viewport / view 也不产生 NaN", () => {
    const centered = viewToCenterCard(
      { x: 0, y: 0, w: 10, h: 10 },
      { w: Number.NaN, h: Number.POSITIVE_INFINITY },
      { x: Number.NaN, y: 0, scale: Number.NaN },
    );
    expect(Number.isFinite(centered.x)).toBe(true);
    expect(Number.isFinite(centered.y)).toBe(true);
    expect(Number.isFinite(centered.scale)).toBe(true);
  });
});

describe("viewToFitRects：缩放 + 平移让所有矩形刚好进视口并居中", () => {
  it("单张大卡：上下贴 padding，水平居中", () => {
    const rects: Rect[] = [{ x: 100, y: 100, w: 1000, h: 1000 }];
    const fit = viewToFitRects(rects, { w: 1000, h: 600 });
    expect(fit.scale).toBeCloseTo(0.48, 10);
    expect(fit.x).toBeCloseTo(212, 10);
    expect(fit.y).toBeCloseTo(12, 10);

    const screen = rectToScreen(rects[0], fit);
    expect(screen.y).toBeCloseTo(60, 10); // 上边 = padding
    expect(screen.y + screen.h).toBeCloseTo(540, 10); // 下边 = 600 - padding
    expect(screen.x).toBeGreaterThanOrEqual(60);
    expect(screen.x + screen.w).toBeLessThanOrEqual(940);
  });

  it("多矩形按包围盒居中；小内容不超过 maxScale", () => {
    const rects: Rect[] = [
      { x: 0, y: 0, w: 100, h: 100 },
      { x: 300, y: 200, w: 100, h: 50 },
    ];
    const fit = viewToFitRects(rects, { w: 1000, h: 600 });
    expect(fit).toEqual({ x: 300, y: 175, scale: 1 });
  });

  it("内容过大时缩到 minScale 兜底", () => {
    const fit = viewToFitRects([{ x: 0, y: 0, w: 10000, h: 10000 }], { w: 1000, h: 600 });
    expect(fit.scale).toBe(0.25);
    expect(fit.x).toBe(-750);
    expect(fit.y).toBe(-950);
  });

  it("padding / minScale / maxScale 可配置", () => {
    const fit = viewToFitRects(
      [{ x: 0, y: 0, w: 100, h: 100 }],
      { w: 1000, h: 600 },
      100,
      0.1,
      0.5,
    );
    expect(fit).toEqual({ x: 475, y: 275, scale: 0.5 });
  });

  it("没有矩形时返回安全的初始视野", () => {
    expect(viewToFitRects([], { w: 1000, h: 600 })).toEqual({ x: 500, y: 300, scale: 1 });
  });

  it("非法输入不产生 NaN", () => {
    const fit = viewToFitRects(
      [{ x: Number.NaN, y: 0, w: Number.NaN, h: 10 }],
      { w: Number.NaN, h: Number.NaN },
    );
    expect(Number.isFinite(fit.x)).toBe(true);
    expect(Number.isFinite(fit.y)).toBe(true);
    expect(Number.isFinite(fit.scale)).toBe(true);
  });
});

describe("cubicBezierEase：非线性平移缓动", () => {
  it("端点精确：t <= 0 → 0，t >= 1 → 1（含 NaN / 越界）", () => {
    const ease = cubicBezierEase([0.25, 0.1, 0.25, 1]);
    expect(ease(0)).toBe(0);
    expect(ease(1)).toBe(1);
    expect(ease(-0.5)).toBe(0);
    expect(ease(1.5)).toBe(1);
    expect(ease(Number.NaN)).toBe(0);
  });

  it("与 CSS cubic-bezier 已知值一致", () => {
    expect(cubicBezierEase([0.25, 0.1, 0.25, 1])(0.5)).toBeCloseTo(0.8024, 3); // cubic-bezier ease
    expect(cubicBezierEase([0.42, 0, 0.58, 1])(0.5)).toBeCloseTo(0.5, 9); // ease-in-out 对称
  });

  it("直线曲线等价于恒等映射", () => {
    const identity = cubicBezierEase([0, 0, 1, 1]);
    for (const t of [0.1, 0.25, 0.5, 0.75, 0.9]) {
      expect(identity(t)).toBeCloseTo(t, 9);
    }
  });

  it("标准 ease 单调不减，且落在 [0,1] 内", () => {
    const ease = cubicBezierEase([0.25, 0.1, 0.25, 1]);
    let previous = Number.NEGATIVE_INFINITY;
    for (let i = 0; i <= 100; i += 1) {
      const value = ease(i / 100);
      expect(Number.isFinite(value)).toBe(true);
      expect(value).toBeGreaterThanOrEqual(previous - 1e-7);
      expect(value).toBeGreaterThanOrEqual(-1e-7);
      expect(value).toBeLessThanOrEqual(1 + 1e-7);
      previous = value;
    }
  });

  it("非法控制点也返回可用的求值器，不产生 NaN", () => {
    const ease = cubicBezierEase([
      Number.NaN,
      Number.POSITIVE_INFINITY,
      Number.NEGATIVE_INFINITY,
      Number.NaN,
    ]);
    for (const t of [0, 0.25, 0.5, 0.75, 1]) {
      expect(Number.isFinite(ease(t))).toBe(true);
    }
  });
});