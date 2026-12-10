/**
 * 意图叠层的纯几何数学底座（「意图卡真实位置 + 屏外水滴箭头 + 平滑平移」）。
 *
 * 为什么单独拆成纯函数模块：
 * - 意图卡的「真实位置」以板面坐标持久化，屏幕坐标只是板面视图的投影；
 *   两块坐标必须能无损互转，否则拖动/缩放后卡会漂移，落点避让也会拿到错矩形。
 * - 屏外卡不画卡本身，只在视口边缘画一个「水滴箭头」指向它的方位；方向按扇区合并，
 *   同一方向的多张卡只出一个水滴（big），否则视口四边会被箭头挤满。
 * - 视野平移/缩放用 cubic-bezier 缓动（非线性），求值器也在这里，和几何一起单测。
 *
 * 约束：只做算术与数组推导；不读 DOM、不读 store、不发请求。
 * 所有入口先清洗输入（NaN / Infinity / 负尺寸），任何边界输入都返回有限数字，绝不产生 NaN。
 */

/** 轴对齐矩形：x / y 是左上角，w / h 是宽高（px）。板面坐标与屏幕坐标共用。 */
export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/**
 * 板面视图（board → screen）：sx = view.x + x * view.scale。
 * 屏幕坐标相对板面视口左上角；scale 是缩放倍率（1 = 原始大小）。
 */
export interface OverlayView {
  x: number;
  y: number;
  scale: number;
}

/** 意图卡相对锚点卡放在哪一侧。 */
export type AnchorSide = "right" | "left" | "below" | "above";

/** 意图锚点：相对哪张卡、放哪一侧、间距多少（gap 缺省 = ANCHOR_GAP）。 */
export interface IntentAnchor {
  card_id: string;
  side: AnchorSide;
  gap?: number;
}

export interface Point {
  x: number;
  y: number;
}

export interface Size {
  w: number;
  h: number;
}

/** 一个扇区合并后的屏外水滴：指向的中心角、边缘落点，以及是否代表多张卡。 */
export interface OffscreenGroup {
  ids: string[];
  angle: number;
  point: Point;
  big: boolean;
}

/** 意图卡贴着锚点卡时的默认间距（px）：D-10 实测落位口径是「卡片右边 + 12」。 */
export const ANCHOR_GAP = 12;

/**
 * 水滴贴边的默认内缩（px）：水滴图形自身有宽度，贴边会被视口裁掉一半，
 * 所以射线落点从视口四边各内缩这么多再相交。
 */
export const BEARING_INSET = 12;

/** 屏外卡默认按 45° 扇区合并方位。 */
export const DEFAULT_SECTOR_DEG = 45;

const TAU = Math.PI * 2;
const EPS = 1e-9;

/* ------------------------------------------------------------------ */
/* 输入清洗：所有对外函数的算术只使用下面这些清洗过的有限数字           */
/* ------------------------------------------------------------------ */

/** 有限数兜底：NaN / Infinity / 非 number 一律取 fallback（默认 0）。 */
function fin(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

/** 尺寸清洗：负数、NaN、Infinity 一律按 0 处理。 */
function size(value: unknown): number {
  return Math.max(0, fin(value, 0));
}

/** 视图缩放清洗：非法或 <= 0 时按 1 处理，保证正投影可逆（screenToBoard 不会除出 Infinity/NaN）。 */
function scaleOf(view: OverlayView | null | undefined): number {
  const scale = fin(view?.scale, 1);
  return scale > 0 ? scale : 1;
}

function originOf(view: OverlayView | null | undefined): Point {
  return { x: fin(view?.x, 0), y: fin(view?.y, 0) };
}

/** 矩形清洗：坐标兜底 0，宽高兜底为非负。 */
function rectOf(rect: Rect | null | undefined): Rect {
  return {
    x: fin(rect?.x, 0),
    y: fin(rect?.y, 0),
    w: size(rect?.w),
    h: size(rect?.h),
  };
}

function pointOf(point: Point | null | undefined): Point {
  return { x: fin(point?.x, 0), y: fin(point?.y, 0) };
}

/** 普通夹取；下界大于上界（目标比范围还大）时取起点，避免 NaN 与负区间。 */
function clampNumber(value: number, min: number, max: number): number {
  return max < min ? min : Math.min(Math.max(value, min), max);
}

/**
 * 把点（卡左上角）与尺寸按「整卡」夹进矩形范围。
 * 卡比 bounds 还大时按起点对齐（与 layout.ts 的 clamp 口径一致），不做居中，
 * 以保证同一条规则在整页布局里可预测。
 */
export function clampCardToBounds(
  point: Point,
  cardSize: Size,
  bounds: Rect,
): Point {
  const p = pointOf(point);
  const card = { w: size(cardSize?.w), h: size(cardSize?.h) };
  const box = rectOf(bounds);
  return {
    x: clampNumber(p.x, box.x, box.x + box.w - card.w),
    y: clampNumber(p.y, box.y, box.y + box.h - card.h),
  };
}

/* ------------------------------------------------------------------ */
/* 1) 锚点落位                                                         */
/* ------------------------------------------------------------------ */

const OPPOSITE_SIDE: Record<AnchorSide, AnchorSide> = {
  right: "left",
  left: "right",
  below: "above",
  above: "below",
};

function normalizeSide(side: unknown): AnchorSide {
  return side === "right" || side === "left" || side === "below" || side === "above"
    ? side
    : "right";
}

/** 按 side 把「左上角坐标」排到锚点卡旁边；只负责期望方位，不做越界处理。 */
function placeBeside(
  side: AnchorSide,
  anchorRect: Rect,
  card: Size,
  gap: number,
): Point {
  const centeredX = anchorRect.x + (anchorRect.w - card.w) / 2;
  const centeredY = anchorRect.y + (anchorRect.h - card.h) / 2;
  switch (side) {
    case "left":
      return { x: anchorRect.x - gap - card.w, y: centeredY };
    case "below":
      return { x: centeredX, y: anchorRect.y + anchorRect.h + gap };
    case "above":
      return { x: centeredX, y: anchorRect.y - gap - card.h };
    case "right":
    default:
      return { x: anchorRect.x + anchorRect.w + gap, y: centeredY };
  }
}

/** 整卡是否完整落在 bounds 内（允许 1e-9 的浮点误差）。 */
function fitsInside(point: Point, card: Size, bounds: Rect): boolean {
  return (
    point.x >= bounds.x - EPS &&
    point.y >= bounds.y - EPS &&
    point.x + card.w <= bounds.x + bounds.w + EPS &&
    point.y + card.h <= bounds.y + bounds.h + EPS
  );
}

/**
 * 把意图卡放到锚点卡的一侧，返回卡的**左上角**板面坐标。
 *
 * 规则（保证整卡可读、不被板面边缘裁掉）：
 * 1. 先按 anchor.side 排：右侧/左侧竖向居中，下方/上方横向居中，间距取 gap；
 * 2. 该侧放不下整卡就翻到对面一侧再试（例如贴右边缘时「右侧」翻成「左侧」）；
 * 3. 两侧都放不下（板面太窄/卡比板面还大）就夹进 bounds —— 宁可贴边，也不让卡跑出板面。
 *
 * anchorCardRect 为 null 表示锚点卡还没量到几何（首帧 / jsdom），返回 null 交给调用方
 * 使用 QIO 的首选点，不在这里编造位置。
 */
export function resolveAnchorPoint(
  anchor: IntentAnchor,
  anchorCardRect: Rect | null,
  cardSize: Size,
  bounds: Rect,
): Point | null {
  if (!anchorCardRect) return null;
  const anchorRect = rectOf(anchorCardRect);
  const card: Size = { w: size(cardSize?.w), h: size(cardSize?.h) };
  const box = rectOf(bounds);
  const side = normalizeSide(anchor?.side);
  // gap：缺省 / 非法（NaN、undefined）用默认值；负数按 0（贴在卡边上）处理。
  const rawGap = anchor?.gap;
  const gap = rawGap === undefined || !Number.isFinite(rawGap)
    ? ANCHOR_GAP
    : Math.max(0, rawGap);

  const requested = placeBeside(side, anchorRect, card, gap);
  if (fitsInside(requested, card, box)) return requested;

  const flipped = placeBeside(OPPOSITE_SIDE[side], anchorRect, card, gap);
  if (fitsInside(flipped, card, box)) return flipped;

  return clampCardToBounds(requested, card, box);
}

/* ------------------------------------------------------------------ */
/* 2) 板面坐标 <-> 屏幕坐标                                            */
/* ------------------------------------------------------------------ */

/** 板面坐标 → 屏幕坐标（相对板面视口左上角）。 */
export function boardToScreen(point: Point, view: OverlayView): Point {
  const scale = scaleOf(view);
  const origin = originOf(view);
  const p = pointOf(point);
  return { x: origin.x + p.x * scale, y: origin.y + p.y * scale };
}

/** 屏幕坐标 → 板面坐标（boardToScreen 的逆运算）。 */
export function screenToBoard(point: Point, view: OverlayView): Point {
  const scale = scaleOf(view);
  const origin = originOf(view);
  const p = pointOf(point);
  return { x: (p.x - origin.x) / scale, y: (p.y - origin.y) / scale };
}

/** 矩形投影：板面矩形 → 屏幕矩形（屏幕矩形不做取整，保持浮点精度）。 */
export function rectToScreen(rect: Rect, view: OverlayView): Rect {
  const scale = scaleOf(view);
  const origin = originOf(view);
  const r = rectOf(rect);
  return {
    x: origin.x + r.x * scale,
    y: origin.y + r.y * scale,
    w: r.w * scale,
    h: r.h * scale,
  };
}

/* ------------------------------------------------------------------ */
/* 3) 相交 / 可见性                                                    */
/* ------------------------------------------------------------------ */

/**
 * 两个矩形是否有**面积**交集：只碰边（甚至只碰角）不算，空矩形（宽或高为 0）也不算。
 * 用 EPS 容忍浮点误差，避免「相邻卡片的边差 1e-16」被误判为重叠。
 */
export function intersects(a: Rect, b: Rect): boolean {
  const ra = rectOf(a);
  const rb = rectOf(b);
  if (ra.w <= 0 || ra.h <= 0 || rb.w <= 0 || rb.h <= 0) return false;
  return (
    ra.x + EPS < rb.x + rb.w &&
    rb.x + EPS < ra.x + ra.w &&
    ra.y + EPS < rb.y + rb.h &&
    rb.y + EPS < ra.y + ra.h
  );
}

/** 卡片的屏幕矩形是否与视口有面积交集（完全在屏幕外 → false）。 */
export function isCardVisible(cardRect: Rect, viewport: Rect, view: OverlayView): boolean {
  return intersects(rectToScreen(cardRect, view), viewport);
}

/* ------------------------------------------------------------------ */
/* 4) 方位角与视口边缘落点                                             */
/* ------------------------------------------------------------------ */

/**
 * 从视口中心指向矩形中心的方向（弧度，atan2(dy, dx)，屏幕 y 向下）。
 * 返回值里的 point 是这条射线与「四边各内缩 inset」后的视口边框的交点：
 * 屏外水滴就画在那里，指向卡所在的方位。
 *
 * 矩形中心与视口中心重合（零向量）时按 +x 处理，保证角度与落点都是确定的有限值。
 */
export function bearingTo(
  rectScreen: Rect,
  viewport: Rect,
  inset: number = BEARING_INSET,
): { angle: number; point: Point } {
  const rect = rectOf(rectScreen);
  const view = rectOf(viewport);
  const centerX = view.x + view.w / 2;
  const centerY = view.y + view.h / 2;
  const targetX = rect.x + rect.w / 2;
  const targetY = rect.y + rect.h / 2;

  // 视口退化（还没量到 / 宽高为 0）时没有可交的边：把落点放回中心，角度仍按 +x。
  if (view.w <= 0 || view.h <= 0) {
    return { angle: 0, point: { x: centerX, y: centerY } };
  }

  const dx = targetX - centerX;
  const dy = targetY - centerY;
  const isZeroRay = dx === 0 && dy === 0;
  const angle = isZeroRay ? 0 : Math.atan2(dy, dx);

  return { angle, point: edgePointForAngle(angle, view, inset) };
}

/**
 * 从视口中心沿 angle 出发，与内缩后的视口边框求交。
 * 只按方向算，不做可见性判断；供 bearingTo 与扇区合并（平均角反算落点）共用。
 */
function edgePointForAngle(angle: number, viewport: Rect, inset: number): Point {
  const view = rectOf(viewport);
  if (view.w <= 0 || view.h <= 0) {
    return { x: view.x + view.w / 2, y: view.y + view.h / 2 };
  }
  const centerX = view.x + view.w / 2;
  const centerY = view.y + view.h / 2;

  // inset 不能大到让内缩矩形反向（贴边图形会画到视口外）；最多缩到半宽的机器误差以内。
  const limit = Math.max(0, Math.min(view.w, view.h) / 2 - 1e-6);
  const pad = clampNumber(Math.max(0, fin(inset, BEARING_INSET)), 0, limit);
  const left = view.x + pad;
  const right = view.x + view.w - pad;
  const top = view.y + pad;
  const bottom = view.y + view.h - pad;

  const dirX = Math.cos(angle);
  const dirY = Math.sin(angle);

  // 近似水平/垂直的射线直接贴到对应边，避免 sin(π)≈1e-16 之类的浮点噪声把交点算歪。
  if (Math.abs(dirY) < 1e-12) {
    return { x: dirX >= 0 ? right : left, y: centerY };
  }
  if (Math.abs(dirX) < 1e-12) {
    return { x: centerX, y: dirY >= 0 ? bottom : top };
  }

  const tRight = (right - centerX) / dirX;
  const tLeft = (left - centerX) / dirX;
  const tBottom = (bottom - centerY) / dirY;
  const tTop = (top - centerY) / dirY;
  // 每条边只取「沿该方向真的在前面」的正距离；最近的一条就是射线命中的边。
  const candidates: number[] = [];
  if (dirX > 0) candidates.push(tRight);
  if (dirX < 0) candidates.push(tLeft);
  if (dirY > 0) candidates.push(tBottom);
  if (dirY < 0) candidates.push(tTop);
  let t = Number.POSITIVE_INFINITY;
  for (const candidate of candidates) {
    if (candidate > 0 && candidate < t) t = candidate;
  }
  if (!Number.isFinite(t)) {
    // 理论上到不了这里（中心在矩形内，任一方向必有一边在前）；兜底仍保证有限值。
    return { x: centerX, y: centerY };
  }
  return { x: centerX + dirX * t, y: centerY + dirY * t };
}

/** 角度归一化到 [0, 2π)，供扇区索引与角度平均使用。 */
function normalizeAngle(angle: number): number {
  const value = fin(angle, 0) % TAU;
  return value < 0 ? value + TAU : value;
}

/* ------------------------------------------------------------------ */
/* 5) 屏外卡扇区合并                                                   */
/* ------------------------------------------------------------------ */

/**
 * 把屏外卡按方位角扇区分组，用于在视口边缘画水滴箭头。
 *
 * - 先过滤掉屏上有面积交集的卡（isCardVisible 为 true）；
 * - 每张屏外卡取 bearingTo 的角度，归一化后按 sectorDeg 扇区归并
 *   （默认 45°，同一扇区 = 大致同一方向）；
 * - 每组 angle 取成员角度平均，point 用平均角重新与视口边框求交（不是取点的平均，
 *   否则水滴会落到视口内部）；big = 该方向不止一张卡；
 * - 组与组、组内 ids 都按输入顺序稳定输出，渲染不会因排序抖动。
 */
export function groupOffscreen(
  cards: Array<{ id: string; rect: Rect }>,
  viewport: Rect,
  view: OverlayView,
  sectorDeg: number = DEFAULT_SECTOR_DEG,
): OffscreenGroup[] {
  const viewRect = rectOf(viewport);
  const rawSector = sectorDeg === undefined ? DEFAULT_SECTOR_DEG : fin(sectorDeg, DEFAULT_SECTOR_DEG);
  const sector = rawSector > 0 ? rawSector : DEFAULT_SECTOR_DEG;
  const sectorRad = (sector * Math.PI) / 180;

  interface Accumulator {
    ids: string[];
    angleSum: number;
    count: number;
  }
  // Map 的插入顺序就是「首次出现顺序」，正好满足「顺序按第一个成员」的要求。
  const sectors = new Map<number, Accumulator>();

  for (const card of cards ?? []) {
    if (!card || !card.rect) continue;
    const screenRect = rectToScreen(card.rect, view);
    if (intersects(screenRect, viewRect)) continue; // 屏上能看到的卡不需要水滴
    const bearing = bearingTo(screenRect, viewRect);
    const angle = normalizeAngle(bearing.angle);
    // 扇区按「以 0° 为中心」切，并对桶数取模：否则右上方 ±22° 这种「同一方向」会被正负角
    // 分到 0 号桶与 7 号桶（357° 与 3° 明明挨着），同向多张就不会合并。
    const bucketCount = Math.max(1, Math.round((Math.PI * 2) / sectorRad));
    const index = Math.floor(normalizeAngle(angle + sectorRad / 2) / sectorRad) % bucketCount;
    const bucket = sectors.get(index);
    if (bucket) {
      bucket.ids.push(String(card.id));
      bucket.angleSum += angle;
      bucket.count += 1;
    } else {
      sectors.set(index, { ids: [String(card.id)], angleSum: angle, count: 1 });
    }
  }

  const groups: OffscreenGroup[] = [];
  for (const bucket of sectors.values()) {
    const angle = bucket.angleSum / bucket.count;
    groups.push({
      ids: bucket.ids,
      angle,
      point: edgePointForAngle(angle, viewRect, BEARING_INSET),
      big: bucket.count > 1,
    });
  }
  return groups;
}

/* ------------------------------------------------------------------ */
/* 6) 视图平移 / 全览                                                  */
/* ------------------------------------------------------------------ */

/**
 * 让某张卡的**屏幕中心**落在视口中心（复位到卡 / 定位查看用），scale 不变。
 * 只改 view 的平移量：保持当前缩放，用户不会因为一次定位丢失缩放级别。
 */
export function viewToCenterCard(
  cardRect: Rect,
  viewport: { w: number; h: number },
  view: OverlayView,
): OverlayView {
  const card = rectOf(cardRect);
  const scale = scaleOf(view);
  const viewW = size(viewport?.w);
  const viewH = size(viewport?.h);
  const centerX = card.x + card.w / 2;
  const centerY = card.y + card.h / 2;
  return {
    x: viewW / 2 - centerX * scale,
    y: viewH / 2 - centerY * scale,
    scale,
  };
}

/**
 * 缩放 + 平移让所有板面矩形「刚好」落在视口内并居中（全览 / 打开板面时的初始视野）。
 *
 * - padding 是不被内容占用的边距（视口两侧各留 padding）；
 * - scale 先按「内容包围盒必须放进可用区」取 min(可用宽/内容宽, 可用高/内容高)，
 *   再夹进 [minScale, maxScale]：卡太多时允许缩到 minScale（内容可能溢出，但视野稳定），
 *   卡很少时也不放大超过 maxScale（避免把一张小卡撑满屏幕）；
 * - 没有矩形（空板面）时返回视口中心 + maxScale，调用方拿到的是确定的有限值。
 */
export function viewToFitRects(
  rects: Rect[],
  viewport: { w: number; h: number },
  padding = 60,
  minScale = 0.25,
  maxScale = 1,
): OverlayView {
  const viewW = size(viewport?.w);
  const viewH = size(viewport?.h);
  const pad = Math.max(0, fin(padding, 60));
  const lower = Math.max(0, fin(minScale, 0.25));
  const upper = Math.max(lower, fin(maxScale, 1));

  const list = Array.isArray(rects) ? rects.map((rect) => rectOf(rect)) : [];
  if (list.length === 0) {
    return { x: viewW / 2, y: viewH / 2, scale: upper };
  }

  let minX = Number.POSITIVE_INFINITY;
  let minY = Number.POSITIVE_INFINITY;
  let maxX = Number.NEGATIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;
  for (const rect of list) {
    minX = Math.min(minX, rect.x);
    minY = Math.min(minY, rect.y);
    maxX = Math.max(maxX, rect.x + rect.w);
    maxY = Math.max(maxY, rect.y + rect.h);
  }
  const contentW = maxX - minX;
  const contentH = maxY - minY;
  const availableW = Math.max(0, viewW - pad * 2);
  const availableH = Math.max(0, viewH - pad * 2);

  let scale = Number.POSITIVE_INFINITY;
  if (contentW > 0) scale = Math.min(scale, availableW / contentW);
  if (contentH > 0) scale = Math.min(scale, availableH / contentH);
  // 所有矩形退化成同一个点（宽高都是 0）时无从缩放：直接用 maxScale。
  if (!Number.isFinite(scale)) scale = upper;
  scale = clampNumber(scale, lower, upper);

  const centerX = (minX + maxX) / 2;
  const centerY = (minY + maxY) / 2;
  return {
    x: viewW / 2 - centerX * scale,
    y: viewH / 2 - centerY * scale,
    scale,
  };
}

/* ------------------------------------------------------------------ */
/* 7) cubic-bezier 缓动                                                */
/* ------------------------------------------------------------------ */

/** 单轴三次贝塞尔（端点固定 0 与 1，控制点 c1/c2）：B(u) = 3c1·u(1-u)² + 3c2·u²(1-u) + u³。 */
function bezierAxis(c1: number, c2: number, u: number): number {
  const inv = 1 - u;
  return 3 * c1 * u * inv * inv + 3 * c2 * u * u * inv + u * u * u;
}

/** 导数（用于 Newton 迭代）：3[(1-u)²·c1 + 2u(1-u)(c2-c1) + u²(1-c2)]。 */
function bezierAxisSlope(c1: number, c2: number, u: number): number {
  const inv = 1 - u;
  return 3 * (inv * inv * c1 + 2 * u * inv * (c2 - c1) + u * u * (1 - c2));
}

/**
 * 解 x(u) = t：CSS cubic-bezier 的 x 控制点被夹进 [0,1] 后 x(u) 单调不减，
 * 所以先用 Newton 快速逼近（大多数 t 两三次就收敛），导数太小或跑出 [0,1] 时
 * 退回二分法，保证任何输入都能收敛到确定的 u。
 */
function solveBezierParameter(t: number, x1: number, x2: number): number {
  let u = clampNumber(t, 0, 1);
  for (let i = 0; i < 8; i += 1) {
    const error = bezierAxis(x1, x2, u) - t;
    if (Math.abs(error) < 1e-9) return u;
    const slope = bezierAxisSlope(x1, x2, u);
    if (!(Math.abs(slope) > 1e-9)) break;
    u -= error / slope;
    if (!(u >= 0 && u <= 1)) break; // 越界就交给二分法
    u = clampNumber(u, 0, 1);
  }

  let low = 0;
  let high = 1;
  u = clampNumber(u, 0, 1);
  for (let i = 0; i < 48; i += 1) {
    const value = bezierAxis(x1, x2, u);
    if (Math.abs(value - t) < 1e-12) return u;
    if (value < t) low = u;
    else high = u;
    const next = (low + high) / 2;
    if (next === u) return u; // 已到浮点分辨率
    u = next;
  }
  return u;
}

/**
 * 标准 cubic-bezier 缓动求值器，p = [x1, y1, x2, y2]（与 CSS cubic-bezier() 一致）。
 *
 * 用于视野平移/缩放的非线性过渡。返回的函数对 t ∈ [0,1] 给出缓动后的进度；
 * t 越界按端点处理（0 / 1），输入非法也不会产生 NaN。
 * x1/x2 按 CSS 规则夹进 [0,1]（保证是 x 的函数）；y 允许超出 [0,1]（回弹类曲线）。
 */
export function cubicBezierEase(p: [number, number, number, number]): (t: number) => number {
  const values = Array.isArray(p) ? p : [];
  const x1 = clampNumber(fin(values[0], 0), 0, 1);
  const y1 = fin(values[1], 0);
  const x2 = clampNumber(fin(values[2], 1), 0, 1);
  const y2 = fin(values[3], 1);

  return (t: number): number => {
    const raw = fin(t, 0);
    if (raw <= 0) return 0;
    if (raw >= 1) return 1;
    const u = solveBezierParameter(raw, x1, x2);
    return bezierAxis(y1, y2, u);
  };
}