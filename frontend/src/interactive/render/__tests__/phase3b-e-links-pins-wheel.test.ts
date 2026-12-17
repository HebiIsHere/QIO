/**
 * Agent E 独立行为验收：链接裁剪 / 交互 pins / 滚轮队列（依据冻结契约）。
 * 三次曲线控制点按既有 linkCurve.curveGeometry 语义在本文件独立重写；不调用生产 culling。
 */
import { describe, expect, it, vi } from "vitest";
import { cullLinksByViewport, linkCurveBounds, cubicBezierIntersectsRect } from "../linkCulling";
import type { DisplayLink } from "../../linkEndpoints";
import type { WorldRect } from "../../viewport";
import {
  clearInteractionPins,
  createInteractionPins,
  pinCardIds,
  removeInteractionPinCard,
  setInteractionPin,
} from "../interactionPins";
import { createWheelZoomQueue } from "../wheelZoomQueue";
import { WHEEL_ZOOM_SENSITIVITY, zoomAt, type Viewport } from "../../viewport";

const close = (a: number, b: number) => expect(Math.abs(a - b)).toBeLessThanOrEqual(1e-7 * Math.max(1, Math.abs(a), Math.abs(b)));

function link(patch: Partial<DisplayLink> = {}): DisplayLink {
  return {
    id: "l0", src: "a", dst: "b", srcKind: "card", dstKind: "card", displaySrcId: "a", displayDstId: "b",
    aggregatedSrc: false, aggregatedDst: false,
    x1: 100, y1: 100, x2: 200, y2: 100, labelX: 150, labelY: 100, labelW: 40,
    curve: { x: 0, y: 0 }, direction: false, meaning: "", meaningEmpty: true, active: false, rangeVisible: true, ariaLabel: "",
    ...patch,
  };
}

/** 与现有 linkCurve.curveGeometry 相同语义（冻结前的原生产几何；非新模块）：按主方向出线，偏移同时作用于两控制点。 */
function controlPoints(l: DisplayLink): number[][] {
  const dist = Math.min(150, Math.max(48, Math.hypot(l.x2 - l.x1, l.y2 - l.y1) * 0.36));
  let c1x: number, c1y: number, c2x: number, c2y: number;
  if (Math.abs(l.x2 - l.x1) >= Math.abs(l.y2 - l.y1)) {
    const dir = l.x2 - l.x1 >= 0 ? 1 : -1;
    c1x = l.x1 + dir * dist; c1y = l.y1; c2x = l.x2 - dir * dist; c2y = l.y2;
  } else {
    const dir = l.y2 - l.y1 >= 0 ? 1 : -1;
    c1x = l.x1; c1y = l.y1 + dir * dist; c2x = l.x2; c2y = l.y2 - dir * dist;
  }
  return [[l.x1, l.y1], [c1x + l.curve.x, c1y + l.curve.y], [c2x + l.curve.x, c2y + l.curve.y], [l.x2, l.y2]];
}
function bez(p: number[][], t: number): [number, number] {
  const u = 1 - t;
  return [0, 1].map((k) => u * u * u * p[0][k] + 3 * u * u * t * p[1][k] + 3 * u * t * t * p[2][k] + t * t * t * p[3][k]) as [number, number];
}
/** 独立采样：是否有曲线点落在矩形内部（选用的测例若穿过必在内部深度 > 10px，不受采样误差影响）。 */
function sampleHits(patch: Partial<DisplayLink>, r: WorldRect): boolean {
  const p = controlPoints(link(patch));
  for (let i = 0; i <= 10000; i++) {
    const [x, y] = bez(p, i / 10000);
    if (x > r.x && x < r.x + r.w && y > r.y && y < r.y + r.h) return true;
  }
  return false;
}

describe("E: linkCulling 保守包围与精确求交", () => {
  const view: WorldRect = { x: 0, y: 0, w: 800, h: 600 };

  it("linkCurveBounds 保守覆盖曲线首末与极值", () => {
    const l = link({ x1: -100, y1: 50, x2: 50, y2: 50, curve: { x: 0, y: 400 } });
    const b = linkCurveBounds(l);
    expect(b.x).toBeLessThanOrEqual(-100);
    expect(b.x + b.w).toBeGreaterThanOrEqual(50);
    // 对称曲线极值在 t=0.5：y = (y1+y2)/8*... 直接采样求极值
    const p = controlPoints(l);
    let minY = Infinity, maxY = -Infinity, minX = Infinity, maxX = -Infinity;
    for (let i = 0; i <= 1000; i++) { const [x, y] = bez(p, i / 1000); minY = Math.min(minY, y); maxY = Math.max(maxY, y); minX = Math.min(minX, x); maxX = Math.max(maxX, x); }
    expect(b.y).toBeLessThanOrEqual(minY + 1e-9);
    expect(b.y + b.h).toBeGreaterThanOrEqual(maxY - 1e-9);
    expect(b.x).toBeLessThanOrEqual(minX + 1e-9);
    expect(b.x + b.w).toBeGreaterThanOrEqual(maxX - 1e-9);
  });

  it("端点在视口但 body 在外也必须 visible", () => {
    const l = link({ x1: 700, y1: 500, x2: 5000, y2: 5000 });
    const out = cullLinksByViewport([l], view);
    expect(out.visibleLinkIds.has("l0")).toBe(true);
  });

  it("两端在外：竖直穿过视口必须可见；向上弯完全在视口上方不得误报（不能只查包围盒）", () => {
    // 水平间距 1200 → dist=150，控制点 y 均在 [-100, -100]；整条曲线 y=-100 < 0 → 不在视口。
    const arc: Partial<DisplayLink> = { id: "arc", x1: 300, y1: -100, x2: 1500, y2: -100, curve: { x: 0, y: 0 }, labelX: 900, labelY: -1000 };
    expect(sampleHits({ ...arc, x1: -300, x2: 1100, curve: { x: 0, y: 500 } }, view)).toBe(true); // 下沉曲线穿视口
    expect(sampleHits(arc, view)).toBe(false);
    const straight = link({ id: "straight", x1: -400, y1: 300, x2: 1200, y2: 300 });
    expect(sampleHits(straight, view)).toBe(true);
    const down = link({ id: "down", x1: -300, y1: -100, x2: 1100, y2: -100, curve: { x: 0, y: 500 } });
    expect(sampleHits(down, view)).toBe(true);
    const downNoLabelInside = { ...down, labelX: -1000, labelY: -1000 }; // 标签不在视口
    const arcNoLabelInside = { ...link(arc), labelX: -1000, labelY: -1000 };
    const out = cullLinksByViewport([straight, arcNoLabelInside, downNoLabelInside], view);
    expect(out.visibleLinkIds.has("straight")).toBe(true);
    expect(out.visibleLinkIds.has("arc")).toBe(false);
    expect(out.visibleLinkIds.has("down")).toBe(true);
  });

  it("cubicBezierIntersectsRect：穿越、整条外、仅包围盒重叠、贴边、退化点", () => {
    // x 单调从 -50→900，y 从 -100 弯到 700，穿过 (300..500, 0..600)
    expect(cubicBezierIntersectsRect(-50, -100, 200, -100, 400, 900, 900, 700, { x: 300, y: 0, w: 200, h: 600 })).toBe(true);
    // 整条曲线在矩形上方 (y=-300..-200)
    expect(cubicBezierIntersectsRect(-50, -300, 200, -280, 400, -220, 900, -200, { x: 300, y: 0, w: 200, h: 600 })).toBe(false);
    // 控制点会让包围盒覆盖视口，但实际曲线从上方绕过：y 最低点约 -240 < 0
    expect(cubicBezierIntersectsRect(-100, 300, 50, -700, 350, -700, 500, -100, { x: 150, y: 0, w: 200, h: 600 })).toBe(false);
    // 曲线从视口内部出发再离开
    expect(cubicBezierIntersectsRect(400, 300, 500, 280, 700, -100, 900, -100, { x: 0, y: 0, w: 800, h: 600 })).toBe(true);
    // 曲线完全在外右侧：包围盒相交? x 从 801 开始不进入
    expect(cubicBezierIntersectsRect(801, -100, 850, 100, 850, 400, 801, 700, { x: 0, y: 0, w: 800, h: 600 })).toBe(false);
    // 退化点曲线
    expect(cubicBezierIntersectsRect(50, 50, 50, 50, 50, 50, 50, 50, { x: 0, y: 0, w: 100, h: 100 })).toBe(true);
    expect(cubicBezierIntersectsRect(150, 150, 150, 150, 150, 150, 150, 150, { x: 0, y: 0, w: 100, h: 100 })).toBe(false);
    // 水平/垂直直线段穿过视口内部（长度 10000 的退化三次）
    expect(cubicBezierIntersectsRect(-5000, 300, -1600, 300, 1600, 300, 5000, 300, view)).toBe(true);
    expect(cubicBezierIntersectsRect(400, -5000, 400, -1600, 400, 1600, 400, 5000, view)).toBe(true);
  });

  it("label 框：label 入视口即整体可见；label 是否可见单独输出；默认高与覆写生效", () => {
    // 曲线离视口远，label 中心在视口内。
    const l = link({ id: "label-in", x1: -900, y1: -800, x2: -700, y2: -800, labelX: 200, labelY: 200, labelW: 80 });
    const out = cullLinksByViewport([l], view);
    expect(out.visibleLinkIds.has("label-in")).toBe(true);
    expect(out.labelVisibleLinkIds.has("label-in")).toBe(true);
    // label 中心在视口右侧很远处（830），默认宽 50+pad 都碰不到。
    const out2 = link({ id: "label-out", x1: -900, y1: -800, x2: -700, y2: -800, labelX: 830, labelY: 200, labelW: 50 });
    const r = cullLinksByViewport([out2], view);
    expect(r.visibleLinkIds.has("label-out")).toBe(false);
    expect(r.labelVisibleLinkIds.has("label-out")).toBe(false);
    // label 中心 y=650（距上边 50），默认 labelHeight 24 + pad 都在外；labelHeight=200 时上边进入视口。
    const l3 = link({ id: "label-low", x1: -900, y1: -800, x2: -700, y2: -800, labelX: 200, labelY: 650, labelW: 50 });
    const d = cullLinksByViewport([l3], view);
    expect(d.visibleLinkIds.has("label-low")).toBe(false);
    expect(d.labelVisibleLinkIds.has("label-low")).toBe(false);
    const h = cullLinksByViewport([l3], view, { labelHeight: 200 });
    expect(h.labelVisibleLinkIds.has("label-low")).toBe(true);
    expect(h.visibleLinkIds.has("label-low")).toBe(true);
    // labelPad 必须影响边界：中心 y=600+12+1=613 → 默认盒上边=601 在外；pad=4 把上边扩到 597 → 入内。
    const l4 = link({ id: "label-pad", x1: -900, y1: -800, x2: -700, y2: -800, labelX: 200, labelY: 613, labelW: 50 });
    // 只要求 pad>=2 时入内；若实现的 labelHeight 已是含 pad 的总高（不额外扩），会把上边判为 601 在外。这里对照两种合法读法：
    const pad = cullLinksByViewport([l4], view);
    const padOverride = cullLinksByViewport([l4], view, { labelHeight: 24, labelPad: 0 });
    // pad=0 时肯定在外；默认 pad=4 应入（契约：labelPad 默认 4 参与 label 框尺寸）。
    expect(padOverride.labelVisibleLinkIds.has("label-pad")).toBe(false);
    expect(pad.labelVisibleLinkIds.has("label-pad")).toBe(true);
  });

  it("active / pinned 必须在，包括 label；普通仅曲线可见的 label 不强制", () => {
    const outside = link({ id: "outside", x1: -900, y1: -800, x2: -700, y2: -800, labelX: -800, labelY: -800, labelW: 80 });
    const r = cullLinksByViewport([outside], view, { activeLinkId: "outside" });
    expect(r.visibleLinkIds.has("outside")).toBe(true);
    expect(r.labelVisibleLinkIds.has("outside")).toBe(true);
    const pin = link({ id: "pin", x1: -900, y1: -800, x2: -700, y2: -800, labelX: -800, labelY: -800, labelW: 80 });
    const p = cullLinksByViewport([pin], view, { pinnedLinkIds: new Set(["pin"]) });
    expect(p.visibleLinkIds.has("pin")).toBe(true);
    expect(p.labelVisibleLinkIds.has("pin")).toBe(true);
    // 主体可见但 label 在视口外 → visible 有，labelVisible 没有
    const bodyIn = link({ id: "body-in", x1: 100, y1: 100, x2: 300, y2: 100, labelX: -1000, labelY: -1000, labelW: 60 });
    const b = cullLinksByViewport([bodyIn], view);
    expect(b.visibleLinkIds.has("body-in")).toBe(true);
    expect(b.labelVisibleLinkIds.has("body-in")).toBe(false);
    // 含 active 字段但未传 activeLinkId：以显式 options 为准（契约签名只有 activeLinkId）。
    const flagged = link({ ...outside, id: "flagged", active: true });
    expect(cullLinksByViewport([flagged], view, { activeLinkId: null }).visibleLinkIds.has("flagged")).toBe(false);
  });

  it("结果按输入顺序、按 id 去重、不改输入，boundsById 覆盖可见项", () => {
    const a = link({ id: "zeta", x1: 10, y1: 10, x2: 50, y2: 50 });
    const b = link({ id: "alpha", x1: -900, y1: -800, x2: -700, y2: -800, labelX: -800, labelY: -800, labelW: 80 });
    const dup = link({ id: "zeta", x1: -900, y1: -800, x2: -700, y2: -800, labelX: -800, labelY: -800 });
    const input = Object.freeze([a, b, dup]);
    const snapshot = JSON.stringify(input);
    const r = cullLinksByViewport(input, view, { activeLinkId: "alpha" });
    expect([...r.visibleLinkIds]).toEqual(["zeta", "alpha"]);
    expect([...r.labelVisibleLinkIds]).toEqual(["zeta", "alpha"]);
    expect(r.boundsById.has("zeta")).toBe(true);
    expect(r.boundsById.has("alpha")).toBe(true);
    expect(r.boundsById.get("zeta")!.x).toBeLessThanOrEqual(10);
    expect(r.boundsById.get("zeta")!.x + r.boundsById.get("zeta")!.w).toBeGreaterThanOrEqual(50);
    // 重复 id 的 bounds 取首次出现项（x=10..50，而非第二条 -900..-700）。
    expect(r.boundsById.get("zeta")!.x).toBeLessThanOrEqual(10);
    expect(r.boundsById.size).toBe(2);
    expect(JSON.stringify(input)).toBe(snapshot);
    expect(cullLinksByViewport([], view).visibleLinkIds.size).toBe(0);
    expect(linkCurveBounds).toBeTypeOf("function");
  });
});

describe("E: interactionPins", () => {
  it("10 类 pin、空/非法 id 忽略、pinCardIds 为去重并集、clear/remove 干净、改 Set 不串类", () => {
    const pins = createInteractionPins();
    const kinds = ["activation", "editing", "dragging", "resizing", "composing", "menuOwners", "pendingFocus", "activePreview", "connecting", "conflict"] as const;
    for (const k of kinds) {
      setInteractionPin(pins, k, "c-" + k, true);
      setInteractionPin(pins, k, "", true);
      setInteractionPin(pins, k, "   ", true);
    }
    setInteractionPin(pins, "editing", "c-editing", true); // 重复不膨胀
    const ids = pinCardIds(pins);
    expect(ids.size).toBe(10);
    for (const k of kinds) expect(ids.has("c-" + k)).toBe(true);
    expect(ids.has("")).toBe(false);
    setInteractionPin(pins, "editing", "c-editing", false);
    expect(pinCardIds(pins).has("c-editing")).toBe(false);
    expect(pinCardIds(pins).size).toBe(9);
    removeInteractionPinCard(pins, "c-dragging");
    expect(pinCardIds(pins).has("c-dragging")).toBe(false);
    expect(pins.dragging.size).toBe(0);
    clearInteractionPins(pins);
    expect(pinCardIds(pins).size).toBe(0);
    for (const k of kinds) expect(pins[k].size).toBe(0);
    setInteractionPin(pins, "conflict", "x", true);
    expect(pins.conflict.has("x")).toBe(true);
    clearInteractionPins(pins);
    expect(pins.conflict.size).toBe(0);
  });
});

class FakeScheduler {
  tasks = new Map<number, () => void>();
  next = 1;
  cancelled: number[] = [];
  schedule = vi.fn((run: () => void) => { const id = this.next++; this.tasks.set(id, run); return id; });
  cancel = vi.fn((id: number) => { this.cancelled.push(id); this.tasks.delete(id); });
  runAll() { const entries = [...this.tasks.entries()]; this.tasks.clear(); for (const [, fn] of entries) fn(); }
}

describe("E: wheelZoomQueue 单帧合并、锚点、下限、取消与迟到回调", () => {
  const rect = { left: 100, top: 50 };
  function setup(initial: Viewport, minScale = 0.25) {
    let view = { ...initial };
    const sets: Viewport[] = [];
    const sched = new FakeScheduler();
    const queue = createWheelZoomQueue({ getView: () => view, setView: (n) => { sets.push(n); view = { ...n }; }, getRect: () => rect, getMinScale: () => minScale, schedule: sched.schedule, cancel: sched.cancel });
    return { queue, sched, sets, get view() { return view; } };
  }

  it("enqueue 不 setView；同一帧按输入顺序用同一 view 累积、每次锚点保留、只 setView 一次", () => {
    const h = setup({ scale: 1, x: 0, y: 0 });
    h.queue.enqueue(-120, { x: 350, y: 250 });
    h.queue.enqueue(120, { x: 600, y: 400 });
    h.queue.enqueue(-120, { x: 150, y: 100 });
    expect(h.sets).toEqual([]);
    expect(h.queue.pending()).toBe(3);
    expect(h.sched.schedule).toHaveBeenCalledTimes(1);
    h.sched.runAll();
    expect(h.sets).toHaveLength(1);
    expect(h.queue.pending()).toBe(0);
    let expected = { scale: 1, x: 0, y: 0 };
    for (const [d, pt] of [[-120, { x: 350, y: 250 }], [120, { x: 600, y: 400 }], [-120, { x: 150, y: 100 }]] as const) {
      expected = zoomAt(expected, Math.exp(-d * WHEEL_ZOOM_SENSITIVITY), pt, rect, 0.25);
    }
    expect(h.sets[0]).toEqual(expected);
    expect(h.view).toEqual(expected);
  });

  it("minScale 低于 MIN_SCALE（查看全部 0.02）时保持；累计触底后不反弹", () => {
    const h = setup({ scale: 0.25, x: 20, y: 30 }, 0.02);
    h.queue.enqueue(240, { x: 200, y: 200 });
    h.sched.runAll();
    const expected = zoomAt({ scale: 0.25, x: 20, y: 30 }, Math.exp(-240 * WHEEL_ZOOM_SENSITIVITY), { x: 200, y: 200 }, rect, 0.02);
    expect(h.sets[0].scale).toBeLessThan(0.25);
    expect(h.sets[0]).toEqual(expected);
    for (let i = 0; i < 20; i++) h.queue.enqueue(5000, { x: 400, y: 300 });
    h.sched.runAll();
    expect(h.view.scale).toBe(0.02);
    expect(h.queue.pending()).toBe(0);
  });

  it("flush 同步应用并只一次 setView；空队列 flush 不 setView 返回 false；迟到 rAF 不重放", () => {
    const h = setup({ scale: 1, x: 0, y: 0 });
    expect(h.queue.flush()).toBe(false);
    expect(h.sets).toEqual([]);
    h.queue.enqueue(-120, { x: 200, y: 200 });
    expect(h.queue.flush()).toBe(true);
    expect(h.sets).toHaveLength(1);
    h.sched.runAll();
    expect(h.sets).toHaveLength(1);
    expect(h.queue.flush()).toBe(false);
    h.queue.enqueue(-120, { x: 200, y: 200 });
    expect(h.sched.schedule).toHaveBeenCalledTimes(2);
  });

  it("cancel 丢未 flush 输入并取消已排 rAF，迟到回调不执行；dispose 幂等", () => {
    const h = setup({ scale: 1, x: 0, y: 0 });
    h.queue.enqueue(-120, { x: 200, y: 200 });
    const scheduledId = h.sched.next - 1;
    h.queue.cancel();
    expect(h.sched.cancel).toHaveBeenCalledWith(scheduledId);
    expect(h.queue.pending()).toBe(0);
    // 捕获回调后仍强行调用=迟到回调
    h.sched.runAll();
    expect(h.sets).toEqual([]);
    expect(h.queue.flush()).toBe(false);
    h.queue.enqueue(-120, { x: 200, y: 200 });
    expect(h.queue.pending()).toBe(1);
    h.queue.dispose();
    expect(h.queue.pending()).toBe(0);
    expect(() => h.queue.dispose()).not.toThrow();
    h.sched.runAll();
    expect(h.sets).toEqual([]);
    h.queue.enqueue(-120, { x: 200, y: 200 });
    h.sched.runAll();
    expect(h.sets).toEqual([]);
    expect(h.queue.flush()).toBe(false);
  });
});
