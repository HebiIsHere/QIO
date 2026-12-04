/**
 * C 组 #10：「查看全部」必须使用**真实适配比例**（回归用例，纯函数层）。
 *
 * 现象：约 800px 宽视口里放两张横向相隔 50,000 的卡片，点「查看全部」后两张卡
 * 分别落到视口左右外侧，界面却提示全部内容已进入可用区。
 * 根因：调用方传 FIT_MIN_SCALE=0.02，fitViewToBounds 内部还有 0.01 下限；
 * 真实适配比例约 1.4% 被抬到 2%，包围盒中心平移后两侧都出界。
 *
 * 规则：
 * - exact：按可用宽高 / 留白 / 包围盒算出的真实比例（有限且为正），只保留 maxScale 上限；
 * - 默认（非 exact）：仍按 minScale 下限收敛，手工缩放的默认限制不变；
 * - 包围盒中心对准可用区中心（横竖都居中）。
 */
import { describe, expect, it } from "vitest";
import { fitViewToBounds, toScreenPoint, VIEW_ALL_MIN_LEGIBLE_SCALE } from "../viewport";

const AREA = { left: 0, top: 32, right: 800, bottom: 600 };
const RECT = { left: 0, top: 0 };

function projected(bounds: { x: number; y: number; w: number; h: number }, scale: number, x: number, y: number) {
  const topLeft = toScreenPoint({ scale, x, y }, { x: bounds.x, y: bounds.y }, RECT);
  return {
    left: topLeft.x,
    top: topLeft.y,
    right: topLeft.x + bounds.w * scale,
    bottom: topLeft.y + bounds.h * scale,
  };
}

describe("fitViewToBounds：真实适配比例（#10）", () => {
  it("横向相隔 50,000：给出约 1.4% 的真实比例，两张卡四边都在可用区内", () => {
    const bounds = { x: 0, y: 0, w: 50000 + 260, h: 170 };
    const fitted = fitViewToBounds(bounds, { w: 800, h: 600 }, {
      area: AREA,
      rect: RECT,
      margin: 48,
      maxScale: 1,
      exact: true,
    });
    expect(fitted).not.toBeNull();
    const expected = (800 - 96) / bounds.w;
    expect(fitted!.scale).toBeCloseTo(expected, 10);
    // 真实适配比例低于旧的下限 2%：说明没有被抬回 2%
    expect(fitted!.scale).toBeLessThan(0.02);
    const rect = projected(bounds, fitted!.scale, fitted!.x, fitted!.y);
    expect(rect.left).toBeGreaterThanOrEqual(AREA.left + 48 - 0.01);
    expect(rect.right).toBeLessThanOrEqual(AREA.right - 48 + 0.01);
    expect(rect.top).toBeGreaterThanOrEqual(AREA.top + 48 - 0.01);
    expect(rect.bottom).toBeLessThanOrEqual(AREA.bottom - 48 + 0.01);
    // 包围盒中心对准可用区中心
    expect((rect.left + rect.right) / 2).toBeCloseTo((AREA.left + AREA.right) / 2, 6);
    expect((rect.top + rect.bottom) / 2).toBeCloseTo((AREA.top + AREA.bottom) / 2, 6);
  });

  it("低于 1% 的可用比例同样如实给出（不被 0.01 内部下限抬走）", () => {
    const bounds = { x: 0, y: 0, w: 120000, h: 170 };
    const fitted = fitViewToBounds(bounds, { w: 800, h: 600 }, {
      area: AREA,
      rect: RECT,
      margin: 48,
      maxScale: 1,
      exact: true,
    });
    expect(fitted).not.toBeNull();
    expect(fitted!.scale).toBeLessThan(0.01);
    expect(fitted!.scale).toBeGreaterThan(0);
    const rect = projected(bounds, fitted!.scale, fitted!.x, fitted!.y);
    expect(rect.left).toBeGreaterThanOrEqual(AREA.left + 48 - 0.01);
    expect(rect.right).toBeLessThanOrEqual(AREA.right - 48 + 0.01);
  });

  it("默认（非 exact）仍按 minScale 下限收敛：手工缩放的默认限制不变", () => {
    const bounds = { x: 0, y: 0, w: 50260, h: 170 };
    const fitted = fitViewToBounds(bounds, { w: 800, h: 600 }, {
      area: AREA,
      rect: RECT,
      margin: 48,
      maxScale: 1,
      minScale: 0.02,
    });
    expect(fitted!.scale).toBe(0.02);
  });

  it("exact 仍然尊重 maxScale（单卡不被异常放大）", () => {
    const fitted = fitViewToBounds({ x: 0, y: 0, w: 260, h: 170 }, { w: 800, h: 600 }, {
      area: AREA,
      rect: RECT,
      margin: 48,
      maxScale: 1,
      exact: true,
    });
    expect(fitted!.scale).toBe(1);
  });

  it("exact 对量不到 / 退化的可用区返回 null（调用方不得提交一个坏视野）", () => {
    const fitted = fitViewToBounds({ x: 0, y: 0, w: 50260, h: 170 }, { w: 800, h: 600 }, {
      area: { left: 0, top: 0, right: 0, bottom: 0 },
      rect: RECT,
      margin: 48,
      maxScale: 1,
      exact: true,
    });
    expect(fitted).toBeNull();
    // 非有限字段被净化：宁可得到一个有限视野，也绝不写 NaN / Infinity
    const sanitized = fitViewToBounds({ x: 0, y: 0, w: Number.POSITIVE_INFINITY, h: 170 }, { w: 800, h: 600 }, {
      area: AREA,
      rect: RECT,
      margin: 48,
      maxScale: 1,
      exact: true,
    });
    expect(sanitized).not.toBeNull();
    expect(Number.isFinite(sanitized!.scale)).toBe(true);
    expect(Number.isFinite(sanitized!.x)).toBe(true);
    expect(Number.isFinite(sanitized!.y)).toBe(true);
  });

  it("可辨认下限低于 1%（低于它的适配比例由画布拒绝并如实提示）", () => {
    expect(VIEW_ALL_MIN_LEGIBLE_SCALE).toBeGreaterThan(0);
    expect(VIEW_ALL_MIN_LEGIBLE_SCALE).toBeLessThan(0.01);
  });
});
