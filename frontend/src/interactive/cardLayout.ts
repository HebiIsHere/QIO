/**
 * cardLayout —— 渲染槽位（**恒等映射**）与新卡落点。
 *
 * 契约：_IML-COMMON.md §1 F1「正式几何是唯一权威」。
 *
 * 这里发生过一次语义收敛：从前 `planExpandedLayout` 会在展开时算出一套**临时位置**
 * （原位放大 + 让位 + 视野夹取），卡片、组框、连线都画那套槽位。结果是缩放 / 平移 /
 * 窗口变化 / 浮层开合都会改变卡片的外框 —— 卡片看起来"自己在动"。
 *
 * 现在只有一套几何：`board.cards[].x/y/w/h`。展开阅读只切**卡内内容**（BoardCard 的
 * reading 态），不改自己或任何别人的外框。因此：
 * - {@link planExpandedLayout} 退化为**恒等映射**：`slots` 逐字段等于正式矩形，
 *   `displaced` 恒为 `[]`（没有"让位"这回事了）；
 * - 让位实现（displaceLegacy / displaceEnhanced / pushAway / candidateMove）与
 *   `expandedRect` 的视野夹取一并删除，不再导出；
 * - {@link EXPANDED_PREVIEW_SIZE} 不再参与任何卡片外框，仅为旧引用保留并标注 deprecated；
 * - 视野（stage / stageOrigin / expandedSize / expandedAvoid / sizedCards）不再参与几何，
 *   这些入参只为兼容旧调用方保留且**被忽略**。
 *
 * 仍是纯函数：不读 DOM、不读 store、不改输入。
 */
import { findFreeSlot, sizeLimits, type SizeLimits } from "./resize";
import { clampCardSize } from "./geometry";

export { CARD_MAX_SIZE, CARD_MIN_SIZE } from "./geometry";

/** 渲染用矩形（板面坐标）。 */
export interface LayoutRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** 输入里的卡片：只需要正式位置（BoardCard 的子集，避免把整个板面状态拖进来）。 */
export interface LayoutCard {
  id: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface LayoutInput {
  /** 板面状态里的**正式位置**（唯一权威，恒等映射的来源） */
  cards: LayoutCard[];
  /** 当前展开的卡片 id（顺序不再有任何几何含义，只用于回传 applied） */
  expanded: string[];
  /**
   * @deprecated F1 之后展开不改外框，本字段被忽略（仅为兼容旧调用方保留）。
   */
  expandedSize?: { w: number; h: number };
  /**
   * @deprecated 视野不再参与卡片几何，本字段被忽略。
   */
  stage?: { w: number; h: number };
  /**
   * @deprecated 视野不再参与卡片几何，本字段被忽略。
   */
  stageOrigin?: { x: number; y: number };
  /**
   * @deprecated 没有让位了，本字段被忽略。
   */
  gap?: number;
  /**
   * @deprecated 没有让位了，本字段被忽略。
   */
  expandedAvoid?: boolean;
  /**
   * @deprecated 展开不再套阅读尺寸，本字段被忽略。
   */
  sizedCards?: readonly string[];
}

export interface LayoutResult {
  /** 每张卡在这一帧画在哪（逐字段等于正式矩形） */
  slots: Record<string, LayoutRect>;
  /** 输入里真实存在的展开卡片 id（不存在的 id 不产生槽位，也不回传） */
  expanded: string[];
  /**
   * 恒为 `[]`：展开不再让位，也不再有"让不开"的卡片。
   * 字段保留是为了让旧调用方 / 旧断言在类型上仍然可读。
   */
  displaced: string[];
}

/** 让位间距（历史契约值；F1 之后不再参与几何，建议新代码用 geometry.DEFAULT_PLACEMENT_GAP）。 */
export const DEFAULT_LAYOUT_GAP = 16;

/**
 * 展开后的默认阅读区尺寸（历史契约值）。
 *
 * @deprecated 展开不再改变卡片外框（F1），本常量**没有任何生产引用**；
 * 仅保留给旧引用，新代码不得再拿它当卡片尺寸。
 */
export const EXPANDED_PREVIEW_SIZE = { w: 560, h: 420 } as const;

/**
 * 新卡片的默认尺寸。
 *
 * 为什么在这里落一份：`board.ts` 的 DEFAULT_CARD_W/H 没有导出，而新卡落点要按
 * 「实际尺寸」算空白（{@link planNewCardSlot}）。`irl-c-new-card.test.ts` 直接对
 * `board.addCard` 的兜底结果断言这两个数字，一旦 board.ts 改动测试就会红 —— 不允许悄悄漂移。
 */
export const NEW_CARD_SIZE = { w: 260, h: 170 } as const;

/**
 * 新建**文字卡**的紧凑初始高度（2026-12 返修：空卡不再一上来占 170px）。
 *
 * 只影响“新建”这一刀：宽度沿用 260；旧卡片、用户手动调过的 w/h 一律按板面状态读取
 * （BoardCard 从不回写尺寸，编辑态也不会自动增高写回卡片）。长内容继续走既有展开 /
 * 拖拽调整入口，不新造“自动增高写入 w/h”的旁路。
 *
 * 136px 是按真实 CSS 常量核出来的：卡片在 h<140 时进 compact 档（padding 2×8、gap 2×4），
 * 头部控件 22px + 页脚状态约 15px + 编辑器一行正文（12.5px × 1.7 ≈ 21px）与内边距都放得下，
 * 第一屏就能看到光标与一行字，而不是一片空白。
 */
export const NEW_TEXT_CARD_SIZE = { w: 260, h: 136 } as const;

function finite(value: unknown, fallback = 0): number {
  const result = typeof value === "number" ? value : Number(value);
  return Number.isFinite(result) ? result : fallback;
}

/** 两个矩形是否有面积重叠（只碰到边不算）。 */
export function rectsOverlap(a: LayoutRect, b: LayoutRect): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

/**
 * 卡片尺寸限制：**只**取合约口径，视野大小**永远不是**卡片上限（F2）。
 *
 * `area` 参数被忽略，仅为兼容旧调用方保留。
 */
export function cardSizeLimits(_area?: { w: number; h: number }): SizeLimits {
  // 口径唯一来自 geometry.clampCardSize：下限 / 上限都是它夹出来的那一对值
  const min = clampCardSize({ w: 0, h: 0 });
  const max = clampCardSize({ w: Number.MAX_SAFE_INTEGER, h: Number.MAX_SAFE_INTEGER });
  return sizeLimits(min.w, min.h, max.w, max.h);
}

/**
 * 计算这一帧的渲染槽位。
 *
 * **恒等映射**（F1）：`slots[card.id]` 逐字段等于 `card.x/y/w/h`，`displaced` 恒为 `[]`。
 * 展开只影响卡内内容的呈现方式，不改变任何卡片的外框、不推开邻卡。
 *
 * 绝不修改 `input.cards` / `input.expanded`，返回的 slots 是新的对象（改它不会写回输入）。
 */
export function planExpandedLayout(input: LayoutInput): LayoutResult {
  const cardList = (input?.cards ?? []).filter(
    (card): card is LayoutCard => Boolean(card) && typeof card?.id === "string" && card.id.length > 0,
  );

  const slots: Record<string, LayoutRect> = {};
  const byId = new Set<string>();
  for (const card of cardList) {
    if (byId.has(card.id)) continue; // 重复 id：第一份为准，绝不产生两个槽位
    byId.add(card.id);
    slots[card.id] = {
      x: finite(card.x, 0),
      y: finite(card.y, 0),
      w: Math.max(0, finite(card.w, 0)),
      h: Math.max(0, finite(card.h, 0)),
    };
  }

  const applied: string[] = [];
  const seen = new Set<string>();
  for (const id of input?.expanded ?? []) {
    if (typeof id !== "string" || !byId.has(id) || seen.has(id)) continue;
    seen.add(id);
    applied.push(id);
  }

  return { slots, expanded: applied, displaced: [] };
}

// --- 新卡落点 ---------------------------------------------------------------

export interface NewCardSlotInput {
  /** 新卡尺寸 */
  size: { w: number; h: number };
  /** 当前**可用**（已扣浮层）的板面区域，含原点 */
  area: LayoutRect;
  /** 已有卡片（板面坐标；一般是未删除的正式位置） */
  cards?: readonly LayoutRect[];
  /** 额外禁区（板面坐标；调用方若已把它们从 area 里扣掉可以不传） */
  overlays?: readonly LayoutRect[];
  gap?: number;
}

/**
 * 双击空白处建卡：首选「指针位置作为左上角」，但必须落在**当前可用区域**里。
 *
 * 为什么不能直接用指针坐标：双击点靠近右下边缘时，卡片右下角会跑到视口外
 * （856×656 窗口约 (777,483) 双击 → 260px 宽的卡只剩约 51px 可见，还压住底部操作区）。
 *
 * 规则（与 AddMenu 的「可用区域 + 空位搜索」同一条口径）：
 * 1. 卡片投影（屏幕尺寸 = 板面尺寸 × 缩放）放得下：把首选左上角夹进
 *    [area.x, area.x + area.w − size.w] / [area.y, area.y + area.h − size.h]；
 * 2. 首选落点压着已有卡片 / 浮层：复用 {@link planNewCardSlot} 的空位搜索，
 *    先用**可见区域内部**的零重叠落点，找不到才向可视区外延伸；
 * 3. 卡片比可用区还大：**不缩小卡片**，保留真实尺寸与有符号坐标，
 *    只标记 needsReveal（调用方接 revealDeltaInArea 调视野，不改坐标）；
 * 4. 可用区域量不到（0 / NaN）：回落到双击坐标（调用方按既有口径处理），不伪造落点。
 *
 * 纯函数：不读 DOM、不读 store、不改输入；相同输入永远得到相同结果。
 */
export interface NewCardAtPointInput {
  /** 新卡尺寸（板面坐标） */
  size: { w: number; h: number };
  /** 双击位置（板面坐标）：首选左上角 */
  point: { x: number; y: number };
  /** 当前可用区域（板面坐标，已扣标题栏 / 工具栏 / 对话窗口等浮层） */
  area: LayoutRect;
  /** 已有卡片（板面坐标；未删除的存活卡片） */
  cards?: readonly LayoutRect[];
  /** 额外禁区（板面坐标） */
  overlays?: readonly LayoutRect[];
  gap?: number;
}

export interface NewCardAtPointResult {
  /** 最终落点（板面坐标） */
  rect: LayoutRect;
  /** 首选落点被已有对象占用，改用了空位搜索 */
  relocated: boolean;
  /** 落点没有完整落在可用区域内（调用方只调视野，不改坐标） */
  needsReveal: boolean;
}

/** 矩形是否完整落在区域内（含边界；EPS 吸收浮点噪声）。 */
function containsRect(area: LayoutRect, rect: LayoutRect): boolean {
  const eps = 0.01;
  return (
    rect.x >= area.x - eps &&
    rect.y >= area.y - eps &&
    rect.x + rect.w <= area.x + area.w + eps &&
    rect.y + rect.h <= area.y + area.h + eps
  );
}

/** 首选左上角：放得下就夹进可用区；比可用区还大就保留指针坐标（不缩小卡片）。 */
function preferredTopLeft(point: { x: number; y: number }, area: LayoutRect, size: { w: number; h: number }): LayoutRect {
  const finite = (value: unknown, fallback: number) => {
    const result = typeof value === "number" ? value : Number(value);
    return Number.isFinite(result) ? result : fallback;
  };
  // 逐轴判断：某一轴放得下就夹进可用区；放不下就保留指针坐标（交给调用方调视野）
  const fitsX = size.w <= area.w;
  const fitsY = size.h <= area.h;
  const x = finite(point?.x, area.x);
  const y = finite(point?.y, area.y);
  return {
    x: fitsX ? Math.max(area.x, Math.min(area.x + area.w - size.w, x)) : x,
    y: fitsY ? Math.max(area.y, Math.min(area.y + area.h - size.h, y)) : y,
    w: size.w,
    h: size.h,
  };
}

export function planNewCardAtPoint(input: NewCardAtPointInput): NewCardAtPointResult {
  const size = {
    w: Math.max(1, finite(input?.size?.w, 1)),
    h: Math.max(1, finite(input?.size?.h, 1)),
  };
  const area: LayoutRect = {
    x: finite(input?.area?.x, 0),
    y: finite(input?.area?.y, 0),
    w: finite(input?.area?.w, 0),
    h: finite(input?.area?.h, 0),
  };
  const point = { x: finite(input?.point?.x, area.x), y: finite(input?.point?.y, area.y) };
  // 量不到可用区域：沿用双击坐标（既有口径），不伪造一个「可见」落点
  if (!(area.w > 0) || !(area.h > 0)) {
    return { rect: { x: point.x, y: point.y, w: size.w, h: size.h }, relocated: false, needsReveal: false };
  }
  const obstacles = [...(input?.cards ?? []), ...(input?.overlays ?? [])].map((rect) => ({
    x: finite(rect?.x, 0),
    y: finite(rect?.y, 0),
    w: Math.max(0, finite(rect?.w, 0)),
    h: Math.max(0, finite(rect?.h, 0)),
  }));
  const preferred = preferredTopLeft(point, area, size);
  if (!obstacles.some((item) => rectsOverlap(preferred, item))) {
    return { rect: preferred, relocated: false, needsReveal: !containsRect(area, preferred) };
  }
  // 卡片比可用区大：空位搜索会把尺寸夹进区域（planNewCardSlot 的口径），
  // 这里不能让它悄悄缩小卡片 —— 保留首选落点，交给调用方用视野处理。
  if (size.w > area.w || size.h > area.h) {
    return { rect: preferred, relocated: false, needsReveal: true };
  }
  const slot = planNewCardSlot({ size, area, cards: obstacles, gap: input?.gap });
  return { rect: slot, relocated: true, needsReveal: !containsRect(area, slot) };
}

/**
 * 新卡片的落点：优先放在**当前可用区域的空白位置**，避开已有卡片与浮层。
 *
 * 走的是 F2 的 free 口径（`resize.findFreeSlot`，确定性顺序）：
 * 先逐字段试过「可用区左上角 + 每个障碍的边缘 ± gap」，再退回均匀网格。
 *
 * **2026-10-15（D2 修复）**：从前只用可见区域搜一次，可见区域里没有零重叠空位时
 * 就直接接受 findFreeSlot 的「重叠面积最小」兜底 —— 用户看到新建的卡压在既有卡上。
 * 现在分两步，**视野大小不是落点搜索范围的上限**：
 * 1. 先在可见区域里找零重叠落点（既有行为不变）；
 * 2. 找不到就**从视野附近向四周各让出一整张卡的空档**再搜一次（坐标可以自由延伸，
 *    负坐标同样可用），直到拿到真正零重叠的落点；
 * 3. 只有连扩大后的范围都放不下（病态输入）才退化为「重叠最小」——
 *    此时调用方（AddMenu）会如实说明，绝不假装放得下。
 *
 * 为什么不再用「固定四列 + 数量取模」：那种排法在平移 / 缩放之后会把新卡放到
 * 视口之外（用户看不到刚落下的卡），并反复落在同一处已有的卡上。
 */
export function planNewCardSlot(input: NewCardSlotInput): LayoutRect {
  const size = { w: Math.max(1, finite(input?.size?.w, 1)), h: Math.max(1, finite(input?.size?.h, 1)) };
  const area: LayoutRect = {
    x: finite(input?.area?.x, 0),
    y: finite(input?.area?.y, 0),
    w: Math.max(1, finite(input?.area?.w, 1)),
    h: Math.max(1, finite(input?.area?.h, 1)),
  };
  const obstacles = [...(input?.cards ?? []), ...(input?.overlays ?? [])].map((rect) => ({
    x: finite(rect?.x, 0),
    y: finite(rect?.y, 0),
    w: Math.max(0, finite(rect?.w, 0)),
    h: Math.max(0, finite(rect?.h, 0)),
  }));
  const gap = input?.gap;

  const inView = rectOf(findFreeSlot({ size, area, obstacles, gap }));
  if (isFreeOf(inView, obstacles)) return inView;

  /*
   * 可见区域里没有零重叠落点：扩大搜索范围（向右 / 向下延伸一整张卡）。
   * 用**请求的卡片尺寸**而不是 inView 的宽高：可见区域比卡片还小时 findFreeSlot 会把
   * 尺寸夹进区域，拿那个被夹小的值去算空档会让新卡悄悄变小。
   */
  const wide = extendedArea(area, obstacles, size.w, size.h, gap);
  const widened = rectOf(findFreeSlot({ size, area: wide, obstacles, gap }));
  if (isFreeOf(widened, obstacles)) return widened;

  // 病态输入（障碍物铺满坐标可及范围）才会到这里：如实退化，由调用方说明
  return widened;
}

function rectOf(slot: { x: number; y: number; w: number; h: number }): LayoutRect {
  return { x: slot.x, y: slot.y, w: slot.w, h: slot.h };
}

/** 落点是否与所有障碍**真正零重叠**（只碰到边不算）。 */
function isFreeOf(rect: LayoutRect, obstacles: readonly LayoutRect[]): boolean {
  return !obstacles.some((item) => rectsOverlap(rect, item));
}

/**
 * 扩大后的搜索范围：**从当前视野附近**向右 / 向下各让出一整张卡的空档。
 *
 * 2026-11-25（无限画布）改法：
 * - 不再把 minX / minY 夹回 0 —— 板面坐标可以为负，用户平移到 (-8000, -6000) 时
 *   新卡必须能落在眼前那块负坐标区域里（起点就是 area.x / area.y，可以是负数）；
 * - 不再把**全部**障碍并进范围：远处一张孤立卡会把搜索范围撑成超大矩形，
 *   新卡于是被带到离用户很远的地方（或形成一次超大范围扫描）。
 *   现在只并进「与可用区相交（含 gap 余量）」的障碍，其余远处对象不参与范围计算
 *   （它们仍然是障碍，只是不会把搜索范围拉走）；
 * - 方向仍是右 / 下：新卡落在视野外侧紧邻的位置，用户一眼能看到它。
 */
function extendedArea(
  area: LayoutRect,
  obstacles: readonly LayoutRect[],
  cardW: number,
  cardH: number,
  gap: number | undefined,
): LayoutRect {
  const spacing = Math.max(0, finite(gap, DEFAULT_LAYOUT_GAP));
  const reach = Math.max(cardW, cardH) + spacing;
  let minX = area.x;
  let minY = area.y;
  let maxX = area.x + area.w;
  let maxY = area.y + area.h;
  for (const item of obstacles) {
    // 只并进「够得着」的障碍：与可用区（外扩 reach）相交的那些
    const nearX = item.x < area.x + area.w + reach && area.x - reach < item.x + item.w;
    const nearY = item.y < area.y + area.h + reach && area.y - reach < item.y + item.h;
    if (!nearX || !nearY) continue;
    minX = Math.min(minX, item.x);
    minY = Math.min(minY, item.y);
    maxX = Math.max(maxX, item.x + item.w);
    maxY = Math.max(maxY, item.y + item.h);
  }
  // 起点就是可用区左上角（**不夹回 0**：负坐标区域同样可以放新卡）
  return {
    x: minX,
    y: minY,
    w: Math.max(1, maxX + cardW + spacing - minX),
    h: Math.max(1, maxY + cardH + spacing - minY),
  };
}
