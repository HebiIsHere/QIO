/**
 * C 组 #9：双击空白处建卡的落点必须落在**可用区域**里（回归用例）。
 *
 * 现象（856×656 窗口，约 (777,483) 双击）：260px 的卡片只在视口露出约 51px，
 * 还压在底部操作区上。根因：双击直接把指针的板面坐标当左上角，卡片右下角越界。
 *
 * 规则（本轮实现）：
 * - 卡片放得下：首选左上角夹进 [left, right - w] / [top, bottom - h]（板面坐标）；
 * - 首选落点被已有卡片占用：复用 planNewCardSlot 的空位搜索，不覆盖已有卡片；
 * - 搜索只能向可视区外延伸：如实标记 needsReveal（由画布只调视野，不改坐标）；
 * - 卡片比可用区还大：保留真实尺寸与有符号坐标，**不缩小卡片**；
 * - 可用区域量不到（0 / NaN）：回落到双击坐标，不伪造一个可见落点。
 */
import { describe, expect, it } from "vitest";
import { NEW_CARD_SIZE, planNewCardAtPoint, rectsOverlap } from "../cardLayout";

const SIZE = { w: NEW_CARD_SIZE.w, h: NEW_CARD_SIZE.h };
const AREA = { x: -1000, y: -500, w: 900, h: 600 };

describe("双击建卡落点：夹进可用区（#9）", () => {
  it("右下角双击：左上角被拉回可用区，整张卡（含右下角）都在区内", () => {
    const result = planNewCardAtPoint({ size: SIZE, point: { x: 2000, y: 1500 }, area: AREA });
    expect(result.rect).toEqual({ x: -1000 + 900 - 260, y: -500 + 600 - 170, w: 260, h: 170 });
    expect(result.rect.x + result.rect.w).toBe(AREA.x + AREA.w);
    expect(result.rect.y + result.rect.h).toBe(AREA.y + AREA.h);
    expect(result.relocated).toBe(false);
    expect(result.needsReveal).toBe(false);
  });

  it("左上角双击：同样不越界（负坐标可用区）", () => {
    const result = planNewCardAtPoint({ size: SIZE, point: { x: -3000, y: -2000 }, area: AREA });
    expect(result.rect).toEqual({ x: AREA.x, y: AREA.y, w: 260, h: 170 });
    expect(result.needsReveal).toBe(false);
  });

  it("区内双击不动：首选左上角就是指针位置", () => {
    const result = planNewCardAtPoint({ size: SIZE, point: { x: -800, y: -400 }, area: AREA });
    expect(result.rect).toEqual({ x: -800, y: -400, w: 260, h: 170 });
  });

  it("四边中点：只夹越界的那一条轴，另一轴保持指针位置", () => {
    const cases: Array<{ point: { x: number; y: number }; expected: { x: number; y: number } }> = [
      // 上边：y 被拉到顶，x 不变
      { point: { x: -700, y: -900 }, expected: { x: -700, y: AREA.y } },
      // 下边：y 拉到底
      { point: { x: -700, y: 900 }, expected: { x: -700, y: AREA.y + AREA.h - 170 } },
      // 左边：x 拉到左
      { point: { x: -2000, y: -300 }, expected: { x: AREA.x, y: -300 } },
      // 右边：x 拉到右
      { point: { x: 2000, y: -300 }, expected: { x: AREA.x + AREA.w - 260, y: -300 } },
    ];
    for (const item of cases) {
      const result = planNewCardAtPoint({ size: SIZE, point: item.point, area: AREA });
      expect(result.rect, JSON.stringify(item.point)).toEqual({ ...item.expected, w: 260, h: 170 });
    }
  });

  it("只有一个方向放得下：放得下的一轴仍然夹进可用区，另一轴保留指针坐标", () => {
    const shortArea = { x: 100, y: 100, w: 2000, h: 120 };
    const result = planNewCardAtPoint({ size: SIZE, point: { x: 900, y: 60 }, area: shortArea });
    expect(result.rect.x).toBe(900);
    expect(result.rect.y).toBe(60);
    expect({ w: result.rect.w, h: result.rect.h }).toEqual(SIZE);
    expect(result.needsReveal).toBe(true);
  });

  it("卡片比可用区还大：保留真实尺寸与坐标，不缩小卡片，只标记需要调整视野", () => {
    const small = { x: 10, y: 20, w: 200, h: 120 };
    const result = planNewCardAtPoint({ size: SIZE, point: { x: 50, y: 60 }, area: small });
    expect({ w: result.rect.w, h: result.rect.h }).toEqual(SIZE);
    expect({ x: result.rect.x, y: result.rect.y }).toEqual({ x: 50, y: 60 });
    expect(result.needsReveal).toBe(true);
  });

  it("首选落点压着已有卡片：走空位搜索，不覆盖已有卡片", () => {
    const existing = { x: 100, y: 100, w: 260, h: 170 };
    const result = planNewCardAtPoint({
      size: SIZE,
      point: { x: 150, y: 150 },
      area: { x: 0, y: 0, w: 900, h: 600 },
      cards: [existing],
    });
    expect(result.relocated).toBe(true);
    expect(rectsOverlap(result.rect, existing)).toBe(false);
    expect({ w: result.rect.w, h: result.rect.h }).toEqual(SIZE);
    // 空位搜索先看可用区内部：落点仍在可用区里，不需要挪视野
    expect(result.rect.x).toBeGreaterThanOrEqual(0);
    expect(result.rect.x + result.rect.w).toBeLessThanOrEqual(900);
    expect(result.rect.y).toBeGreaterThanOrEqual(0);
    expect(result.rect.y + result.rect.h).toBeLessThanOrEqual(600);
    expect(result.needsReveal).toBe(false);
  });

  it("空位搜索只能向可视区外延伸：如实标记 needsReveal，尺寸不变", () => {
    const covered = { x: 0, y: 0, w: 300, h: 200 };
    const result = planNewCardAtPoint({
      size: SIZE,
      point: { x: 10, y: 10 },
      area: covered,
      cards: [covered],
    });
    expect(result.relocated).toBe(true);
    expect(result.needsReveal).toBe(true);
    expect({ w: result.rect.w, h: result.rect.h }).toEqual(SIZE);
    expect(rectsOverlap(result.rect, covered)).toBe(false);
  });

  it("可用区域量不到（0 宽高）：回落到双击坐标，不伪造落点", () => {
    const result = planNewCardAtPoint({
      size: SIZE,
      point: { x: 42, y: -7 },
      area: { x: 0, y: 0, w: 0, h: 0 },
    });
    expect(result.rect).toEqual({ x: 42, y: -7, w: 260, h: 170 });
    expect(result.needsReveal).toBe(false);
  });

  it("指针坐标不是有限数：退回可用区左上角，绝不写 NaN / Infinity 进板面", () => {
    const result = planNewCardAtPoint({ size: SIZE, point: { x: Number.NaN, y: Number.POSITIVE_INFINITY }, area: AREA });
    expect(result.rect).toEqual({ x: AREA.x, y: AREA.y, w: 260, h: 170 });
  });

  it("同样的输入永远得到同样的落点（确定性）", () => {
    const input = { size: SIZE, point: { x: 150, y: 150 }, area: { x: 0, y: 0, w: 900, h: 600 }, cards: [{ x: 100, y: 100, w: 260, h: 170 }] };
    expect(planNewCardAtPoint(input)).toEqual(planNewCardAtPoint(input));
  });
});
