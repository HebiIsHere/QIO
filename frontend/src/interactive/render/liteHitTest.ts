/**
 * 轻量层卡片命中测试（Phase 3B 收尾 R1，Agent A）。
 *
 * 纯函数模块：不读 DOM / store、不绘制、不遍历整板。BoardCanvas 只把
 * 「屏幕指针位置 + 当前视口 + 空间索引查询 + displayRect 解析器」传进来；
 * 候选只来自 cardSpatialIndex 在指针附近的一小块世界矩形查询结果，随后复用
 * cardPainter.pickLiteCard 的「选中卡优先、后绘制（输入靠后）在最上」层级规则。
 *
 * 坐标：point 传 clientX/clientY（与 PointerEvent/MouseEvent 同口径），配 view +
 * viewportRect 时内部走 viewport.toBoardPoint（与 BoardCanvas.boardPointOf 同一换算）；
 * 未给 view/viewportRect 时把 point 视作板面坐标（便于纯函数单测）。
 *
 * 区域（region）只描述命中点在轻量画布里的位置，不改变命中卡片的身份：
 *   - image：文件卡（已关联附件）且附件是可直接渲染的位图扩展名（与材料面板同一口径）；
 *   - title：画在卡片顶部标题带的文字（折叠卡 / 文件 / 网址 / 代码的标题）；
 *   - body：正文；
 *   - control：调用方显式给出的控件热区（轻量层自身不绘制假按钮，默认不会出现）。
 */
import { safeScale, toBoardPoint, type DOMRectLike, type Viewport, type WorldRect } from "../viewport";
import { pickLiteCard } from "./cardPainter";
import { cardAttachmentIsImage } from "../materials";

export type LiteCardRegion = "body" | "title" | "image" | "control";

export interface LiteCardHit {
  cardId: string;
  region: LiteCardRegion;
  /** 相对卡片显示矩形左上角的世界像素坐标。 */
  localX: number;
  localY: number;
}

/** 命中解析所需的卡片显示事实（由调用方从当前渲染帧 / displayRect 提供）。 */
export interface LiteHitCard {
  id: string;
  x: number;
  y: number;
  w: number;
  h: number;
  kind?: string;
  folded?: boolean;
  meta?: Record<string, unknown> | null;
  /** 可选覆盖：调用方已判定这是图片卡时为 true（缺省按 kind/meta 判定）。 */
  image?: boolean;
}

export interface LiteHitTestInput {
  /** 屏幕坐标（clientX/clientY），或在省略 view/viewportRect 时直接是板面坐标。 */
  point: { x: number; y: number };
  lightweightIds: ReadonlySet<string>;
  selectedIds: ReadonlySet<string>;
  /** 当前视口；与 viewportRect 同时给出时按屏幕坐标处理。 */
  view?: Viewport;
  /** .board-viewport 的 client rect（left/top）；与 view 同时给出时按屏幕坐标处理。 */
  viewportRect?: DOMRectLike;
  /** 空间索引查询（cardSpatialIndex.query）：只查询指针附近的少量候选。 */
  queryCandidates?: (worldRect: WorldRect) => readonly string[];
  /** 候选 id → 当前显示事实（displayRect + kind/folded/meta）；不存在/隐藏返回 null。 */
  cardAt?: (cardId: string) => LiteHitCard | null;
  /** 无索引 / 纯函数单测时的候选池；有 queryCandidates 时仍以索引结果为准。 */
  cards?: readonly LiteHitCard[];
  /** 实际绘制顺序（升序；越大越靠上）。缺省保持候选查询的插入顺序。 */
  orderOf?: (cardId: string) => number;
  /** 可选：控件热区卡片（如工具栏当前卡）命中时 region 报 control。 */
  controlIds?: ReadonlySet<string>;
}

/** 与 cardVisualModel 的顶部标题带同一几何：CARD_PAD + TITLE_FONT*TITLE_LINE_HEIGHT + CARD_GAP。 */
export const LITE_TITLE_BAND_BOTTOM = 12 + 16 * 1.35 + 8;

function finite(value: unknown): number | null {
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

/** 文件卡、图片卡、折叠卡与遗留卡片的双击语义由 BoardCanvas 按 kind/folded 决定；这里只判位图区域。 */
function isImageCard(card: LiteHitCard): boolean {
  if (typeof card.image === "boolean") return card.image;
  return cardAttachmentIsImage(card.meta ?? {}, card.kind ?? "text");
}

/** 屏幕坐标 → 板面坐标；与 BoardCanvas.boardPointOf / viewport.toBoardPoint 严格同一换算。 */
export function boardPointOf(point: { x: number; y: number }, view: Viewport, viewportRect: DOMRectLike): { x: number; y: number } {
  return toBoardPoint(view, point, viewportRect);
}

/** 轻量卡片命中：只查索引候选，再按真实绘制顺序 / 选中层级精确判定。 */
export function hitTestLiteCard(input: LiteHitTestInput): LiteCardHit | null {
  if (!input || !input.point) return null;
  const lightweightIds = input.lightweightIds;
  if (!lightweightIds || lightweightIds.size === 0) return null;
  const view = input.view;
  const viewportRect = input.viewportRect;
  const world = view && viewportRect
    ? boardPointOf(input.point, view, viewportRect)
    : { x: finite(input.point.x) ?? Number.NaN, y: finite(input.point.y) ?? Number.NaN };
  if (!Number.isFinite(world.x) || !Number.isFinite(world.y)) return null;
  const scale = view ? safeScale(view.scale) : 1;
  // 以指针为中心的小世界矩形：只吸收浮点 / 边界误差（约 0.75 屏幕像素），不是全板或视口。
  const epsilon = Math.max(0.01, 0.75 / scale);
  const queryRect: WorldRect = { x: world.x - epsilon, y: world.y - epsilon, w: epsilon * 2, h: epsilon * 2 };
  let candidateIds: readonly string[];
  if (typeof input.queryCandidates === "function") {
    try { candidateIds = input.queryCandidates(queryRect) ?? []; } catch { candidateIds = []; }
  } else if (input.cards) {
    candidateIds = input.cards.map((card) => card.id);
  } else {
    return null;
  }
  const pool = input.cards ? new Map(input.cards.map((card) => [card.id, card])) : null;
  const seen = new Set<string>();
  const entries: { card: LiteHitCard; index: number; order: number }[] = [];
  for (let index = 0; index < candidateIds.length; index += 1) {
    const id = candidateIds[index];
    if (typeof id !== "string" || !id || seen.has(id) || !lightweightIds.has(id)) continue;
    seen.add(id);
    let card: LiteHitCard | null | undefined;
    if (typeof input.cardAt === "function") {
      try { card = input.cardAt(id); } catch { card = null; }
    } else if (pool) {
      card = pool.get(id) ?? null;
    }
    if (!card || card.id !== id) continue;
    const x = finite(card.x); const y = finite(card.y); const w = finite(card.w); const h = finite(card.h);
    if (x === null || y === null || w === null || h === null || !(w > 0) || !(h > 0)) continue;
    if (!(world.x >= x && world.x <= x + w && world.y >= y && world.y <= y + h)) continue;
    const order = typeof input.orderOf === "function" ? finite(input.orderOf(id)) : null;
    entries.push({ card: { ...card, x, y, w, h }, index, order: order === null ? index : order });
  }
  if (!entries.length) return null;
  // 按实际绘制顺序升序排好，再交给 pickLiteCard（它逆序遍历 → 最后绘制者优先；选中卡优先）。
  entries.sort((a, b) => (a.order !== b.order ? a.order - b.order : a.index - b.index));
  const cards = entries.map((entry) => entry.card);
  const picked = pickLiteCard(cards, world, lightweightIds, input.selectedIds);
  if (!picked) return null;
  const card = cards.find((item) => item.id === picked);
  if (!card) return null;
  const localX = world.x - card.x;
  const localY = world.y - card.y;
  const kind = String(card.kind ?? "text");
  const textLike = kind === "text" || kind === "reply";
  let region: LiteCardRegion;
  if (input.controlIds && input.controlIds.has(card.id)) region = "control";
  else if (isImageCard(card)) region = "image";
  else if ((!textLike || Boolean(card.folded)) && localY <= LITE_TITLE_BAND_BOTTOM) region = "title";
  else region = "body";
  return { cardId: picked, region, localX, localY };
}
