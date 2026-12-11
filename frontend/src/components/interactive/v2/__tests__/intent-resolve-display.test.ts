/**
 * 意图卡落点解析：QIO 给的坐标撞上板面已占用的矩形时，找最近的空位。
 * 用户口径（2026-12-09）：QIO 提前算的绝对坐标必然会被"用户正在拖卡片"打败，
 * 所以不重叠必须由放置那一刻在实时几何上保证。
 */
import { describe, expect, it } from "vitest";
import { placeIntentDisplayAvoidingOverlap } from "../intentDisplay";

const CARD = { w: 260, h: 150 };
const BOUNDS = { w: 2000, h: 1200 };

describe("placeIntentDisplayAvoidingOverlap：撞了就让开，没撞就不动", () => {
  it("空位：原样返回（只做范围夹取）", () => {
    expect(placeIntentDisplayAvoidingOverlap({ x: 100, y: 100 }, CARD, BOUNDS, [])).toEqual({ x: 100, y: 100 });
  });

  it("压在一张卡片上：挪到最近的不重叠位置", () => {
    const occupied = [{ x: 80, y: 80, w: 300, h: 200 }];
    const spot = placeIntentDisplayAvoidingOverlap({ x: 100, y: 100 }, CARD, BOUNDS, occupied);
    expect(spot).not.toEqual({ x: 100, y: 100 });
    const overlaps =
      spot.x < 80 + 300 && spot.x + CARD.w > 80 && spot.y < 80 + 200 && spot.y + CARD.h > 80;
    expect(overlaps).toBe(false);
  });

  it("两张意图卡坐标完全相同：第二张会错开", () => {
    const first = { x: 80, y: 80 };
    const occupied = [{ ...first, w: CARD.w, h: CARD.h }];
    const second = placeIntentDisplayAvoidingOverlap({ ...first }, CARD, BOUNDS, occupied);
    expect(second).not.toEqual(first);
    expect(Math.abs(second.x - first.x) + Math.abs(second.y - first.y)).toBeGreaterThan(0);
  });

  it("三张叠在同一处：三张互不重叠", () => {
    const occupied: Array<{ x: number; y: number; w: number; h: number }> = [];
    const spots = [];
    for (let i = 0; i < 3; i += 1) {
      const spot = placeIntentDisplayAvoidingOverlap({ x: 80, y: 80 }, CARD, BOUNDS, occupied);
      spots.push(spot);
      occupied.push({ ...spot, w: CARD.w, h: CARD.h });
    }
    for (let i = 0; i < spots.length; i += 1) {
      for (let j = i + 1; j < spots.length; j += 1) {
        const a = spots[i];
        const b = spots[j];
        const overlaps =
          a.x < b.x + CARD.w && a.x + CARD.w > b.x && a.y < b.y + CARD.h && a.y + CARD.h > b.y;
        expect(overlaps, "两张意图卡重叠了").toBe(false);
      }
    }
  });

  it("板面四周都占满：退回夹取后的首选点（不返回 NaN、不跑出板面）", () => {
    const occupied = [
      { x: -2000, y: -2000, w: 6000, h: 6000 },
    ];
    const spot = placeIntentDisplayAvoidingOverlap({ x: 100, y: 100 }, CARD, BOUNDS, occupied, 24, 2);
    expect(Number.isFinite(spot.x) && Number.isFinite(spot.y)).toBe(true);
    expect(spot.x).toBeGreaterThanOrEqual(0);
    expect(spot.y).toBeGreaterThanOrEqual(0);
  });
});
