/**
 * 关系线的视口裁剪（纯函数，只决定挂载哪些关系层元素）。
 *
 * 判定顺序不变：先看控制点包围盒，必要时用 de Casteljau 子分证明曲线本身
 * 是否进入视口；「包围盒撞上但曲线没经过」不会让线被错误保留，反过来曲线
 * 穿过视口时即使包围盒只在角落相碰也一定保留。标签有独立可见集合：线被
 * 选中/固定时不代表标签也自动可见，但 active/pinned 的标签按契约必须显示。
 */
import type { DisplayLink } from "../linkEndpoints";
import type { WorldRect } from "../viewport";
import { curveGeometry } from "../linkCurve";

export interface LinkCullingOptions {
  pinnedLinkIds?: ReadonlySet<string>;
  activeLinkId?: string | null;
  labelHeight?: number;
  labelPad?: number;
}

export interface LinkCullingResult {
  visibleLinkIds: ReadonlySet<string>;
  labelVisibleLinkIds: ReadonlySet<string>;
  boundsById: ReadonlyMap<string, WorldRect>;
}

export const DEFAULT_LINK_LABEL_HEIGHT = 24;
export const DEFAULT_LINK_LABEL_PAD = 4;

function finiteNumber(value: unknown, fallback: number): number {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : fallback;
}

function hasArea(rect: WorldRect | null | undefined): rect is WorldRect {
  return !!rect && Number.isFinite(rect.x) && Number.isFinite(rect.y) && Number.isFinite(rect.w) && Number.isFinite(rect.h) && rect.w > 0 && rect.h > 0;
}

function closedBoxIntersectsRect(minX: number, minY: number, maxX: number, maxY: number, rect: WorldRect): boolean {
  return minX <= rect.x + rect.w && maxX >= rect.x && minY <= rect.y + rect.h && maxY >= rect.y;
}

/** 曲线控制点凸包的保守包围盒（含两个端点）。 */
export function linkCurveBounds(link: Pick<DisplayLink, "x1" | "y1" | "x2" | "y2" | "curve">): WorldRect {
  const g = curveGeometry(link);
  const xs = [link.x1, link.x2, g.c1x, g.c2x];
  const ys = [link.y1, link.y2, g.c1y, g.c2y];
  // curveGeometry 已把非有限值收敛为 0，端点仍按原值进入包围盒保护。
  const x1 = finiteNumber(link.x1, 0);
  const y1 = finiteNumber(link.y1, 0);
  const x2 = finiteNumber(link.x2, 0);
  const y2 = finiteNumber(link.y2, 0);
  xs[0] = x1; ys[0] = y1; xs[1] = x2; ys[1] = y2;
  const minX = Math.min(...xs);
  const minY = Math.min(...ys);
  const maxX = Math.max(...xs);
  const maxY = Math.max(...ys);
  return { x: minX, y: minY, w: maxX - minX, h: maxY - minY };
}

function pointInRect(x: number, y: number, rect: WorldRect): boolean {
  return x >= rect.x && x <= rect.x + rect.w && y >= rect.y && y <= rect.y + rect.h;
}

/** 线段与闭矩形相交（Liang–Barsky 剪裁；用于递归末端的保守近似）。 */
function segmentIntersectsRect(x0: number, y0: number, x1: number, y1: number, rect: WorldRect): boolean {
  const dx = x1 - x0;
  const dy = y1 - y0;
  let t0 = 0;
  let t1 = 1;
  const clip = (p: number, q: number): boolean => {
    if (p === 0) return q >= 0;
    const r = q / p;
    if (p < 0) { if (r > t1) return false; if (r > t0) t0 = r; }
    else { if (r < t0) return false; if (r < t1) t1 = r; }
    return true;
  };
  return clip(-dx, x0 - rect.x) && clip(dx, rect.x + rect.w - x0) && clip(-dy, y0 - rect.y) && clip(dy, rect.y + rect.h - y0);
}

const CURVE_INTERSECTION_MAX_DEPTH = 28;

/**
 * 三次贝塞尔曲线是否与矩形相交（含边界接触）。
 *
 * 1. 控制点包围盒快速排除（凸包性质，绝不会漏掉真实相交）；
 * 2. 端点 / 全部控制点在矩形内直接成立；
 * 3. 否则 de Casteljau 在 t=0.5 子分，递归两侧；
 * 4. 深度上限处退化到子分后的线段剪裁（误差 < 2^-28 曲线尺度，仍保守）。
 */
export function cubicBezierIntersectsRect(
  p0x: number, p0y: number, p1x: number, p1y: number, p2x: number, p2y: number, p3x: number, p3y: number,
  rect: WorldRect,
): boolean {
  if (!hasArea(rect)) return false;
  if (![p0x, p0y, p1x, p1y, p2x, p2y, p3x, p3y].every(Number.isFinite)) return false;
  function visit(a0x: number, a0y: number, a1x: number, a1y: number, a2x: number, a2y: number, a3x: number, a3y: number, depth: number): boolean {
    const minX = Math.min(a0x, a1x, a2x, a3x);
    const maxX = Math.max(a0x, a1x, a2x, a3x);
    const minY = Math.min(a0y, a1y, a2y, a3y);
    const maxY = Math.max(a0y, a1y, a2y, a3y);
    if (!closedBoxIntersectsRect(minX, minY, maxX, maxY, rect)) return false;
    if (pointInRect(a0x, a0y, rect) || pointInRect(a3x, a3y, rect)) return true;
    if (minX >= rect.x && maxX <= rect.x + rect.w && minY >= rect.y && maxY <= rect.y + rect.h) return true;
    if (depth >= CURVE_INTERSECTION_MAX_DEPTH) {
      return segmentIntersectsRect(a0x, a0y, a3x, a3y, rect);
    }
    // de Casteljau：分割成两段等参数子曲线，控制点一起携带。
    const a01x = (a0x + a1x) / 2, a01y = (a0y + a1y) / 2;
    const a12x = (a1x + a2x) / 2, a12y = (a1y + a2y) / 2;
    const a23x = (a2x + a3x) / 2, a23y = (a2y + a3y) / 2;
    const a012x = (a01x + a12x) / 2, a012y = (a01y + a12y) / 2;
    const a123x = (a12x + a23x) / 2, a123y = (a12y + a23y) / 2;
    const mx = (a012x + a123x) / 2, my = (a012y + a123y) / 2;
    return (
      visit(a0x, a0y, a01x, a01y, a012x, a012y, mx, my, depth + 1) ||
      visit(mx, my, a123x, a123y, a23x, a23y, a3x, a3y, depth + 1)
    );
  }
  return visit(p0x, p0y, p1x, p1y, p2x, p2y, p3x, p3y, 0);
}

/** 说明标签的保守世界盒（宽按 labelW，高默认 24，四周再加 pad）。 */
export function linkLabelBounds(
  link: Pick<DisplayLink, "labelX" | "labelY" | "labelW">,
  options?: { labelHeight?: number; labelPad?: number },
): WorldRect {
  const height = Math.max(0, finiteNumber(options?.labelHeight, DEFAULT_LINK_LABEL_HEIGHT));
  const pad = Math.max(0, finiteNumber(options?.labelPad, DEFAULT_LINK_LABEL_PAD));
  const labelW = Math.max(0, finiteNumber(link.labelW, 0));
  const labelX = finiteNumber(link.labelX, 0);
  const labelY = finiteNumber(link.labelY, 0);
  const width = labelW + pad * 2;
  const totalHeight = height + pad * 2;
  return { x: labelX - width / 2, y: labelY - totalHeight / 2, w: width, h: totalHeight };
}

function rectsOverlapPositive(a: WorldRect, b: WorldRect): boolean {
  return hasArea(a) && hasArea(b) && a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

function curveIntersectsView(link: DisplayLink, viewWorld: WorldRect): boolean {
  if (!hasArea(viewWorld)) return false;
  const bounds = linkCurveBounds(link);
  if (bounds.w === 0 && bounds.h === 0) return pointInRect(bounds.x, bounds.y, viewWorld);
  // 控制点凸包盒已完全在视口内：曲线必在视口内，无需递归。
  if (bounds.x >= viewWorld.x && bounds.y >= viewWorld.y && bounds.x + bounds.w <= viewWorld.x + viewWorld.w && bounds.y + bounds.h <= viewWorld.y + viewWorld.h) return true;
  if (!closedBoxIntersectsRect(bounds.x, bounds.y, bounds.x + bounds.w, bounds.y + bounds.h, viewWorld)) return false;
  const g = curveGeometry(link);
  return cubicBezierIntersectsRect(link.x1, link.y1, g.c1x, g.c1y, g.c2x, g.c2y, link.x2, link.y2, viewWorld);
}

/**
 * 计算当前视口应挂载的关系线与标签。
 * - visible = 曲线进入视口 OR 标签进入视口 OR active OR pinned；
 * - labelVisible = 标签实际进入视口 OR active OR pinned；
 * - active 以显式 activeLinkId 为准，同时兼容传入 DisplayLink.active=true；
 * - 输入顺序去重，返回全新的 Set / Map，绝不修改输入集合。
 */
export function cullLinksByViewport(links: readonly DisplayLink[], viewWorld: WorldRect, options?: LinkCullingOptions): LinkCullingResult {
  const pinned = options?.pinnedLinkIds;
  const activeId = typeof options?.activeLinkId === "string" && options.activeLinkId.length > 0 ? options.activeLinkId : null;
  // 未显式给出 activeLinkId 时才信任投影结果自带的 active；显式 null 表示当前没有选中。
  const trustLinkActive = options?.activeLinkId === undefined;
  const visible = new Set<string>();
  const labelVisible = new Set<string>();
  const boundsById = new Map<string, WorldRect>();
  const viewValid = hasArea(viewWorld);
  for (const link of links ?? []) {
    if (!link || typeof link.id !== "string" || link.id.length === 0) continue;
    const id = link.id;
    if (boundsById.has(id)) continue;
    const bounds = linkCurveBounds(link);
    boundsById.set(id, bounds);
    const isActive = activeId === id || (trustLinkActive && link.active === true);
    const isPinned = !!pinned && pinned.has(id);
    const label = linkLabelBounds(link, options);
    const labelInView = viewValid && rectsOverlapPositive(label, viewWorld);
    if (isActive || isPinned) {
      visible.add(id);
      labelVisible.add(id);
      continue;
    }
    if (labelInView) {
      visible.add(id);
      labelVisible.add(id);
      continue;
    }
    if (viewValid && curveIntersectsView(link, viewWorld)) visible.add(id);
  }
  return { visibleLinkIds: visible, labelVisibleLinkIds: labelVisible, boundsById };
}
