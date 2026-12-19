/**
 * 轻量层 Canvas2D 画家（Phase 3B B）。纯函数，使用单共享 Canvas2D。
 * 颜色只由 renderTokens 解析的 CSS 令牌值提供；几何使用 cardFrameGeometry 同一算法。
 * 纹理条只来自卡片真实内容快照的真实排版行；文字透明跨淡（detail）与纹理条（1-detail）同位置。
 */
import type { BoardCard } from "../types";
import type { ViewSize, Viewport } from "../viewport";
import type { RenderTokens } from "./renderTokens";
import { colorForToken, fontFamilyFor } from "./renderTokens";
import { CardVisualCache } from "./visualCache";
import { buildCardVisualSnapshot, cardVisualVersion, snapshotKey, type CardVisualSnapshot, type CardVisualRegions, type VisualBuildOptions } from "./cardVisualModel";
import { cardFramePath } from "./cardFrameGeometry";
import { textDetail, textureHeight, type CardRenderTier } from "./cardLod";
import type { CardVisualRegion, TextTextureLine } from "./textTexture";

export interface LiteImageProvider {
  getForCard(input: { boardId: string; card: BoardCard; displayWidthCss: number; displayHeightCss?: number; dpr: number; visible: boolean; originalWidth?: number; originalHeight?: number; priority?: "visible" | "buffer" }): CanvasImageSource | null;
  subscribe(listener: () => void): () => void;
}

export interface PaintLiteOptions {
  context: CanvasRenderingContext2D;
  viewportSize: ViewSize;
  view: Viewport;
  dpr: number;
  tokens: RenderTokens;
  cards: readonly BoardCard[];
  lightweightIds: ReadonlySet<string>;
  selectedIds?: ReadonlySet<string>;
  hoveredId?: string | null;
  highlightId?: string | null;
  boardId: string;
  cache?: CardVisualCache;
  images?: Pick<LiteImageProvider, "getForCard">;
  measure?: VisualBuildOptions["measure"];
  /** 可选：缩放到 overview 以下时的层级记录（由 Layer 维持滞回）；缺省用 view.scale 推导。 */
  tier?: CardRenderTier;
}

export interface PaintLiteResult {
  paintedCardIds: string[];
  snapshotCount: number;
}

/** 单板帧几何 Path2D 缓存（约两位小数尺寸 key LRU）；无 Path2D 时回退缓存的 path2d 字符串。 */
class FrameGeometryCache {
  private readonly entries = new Map<string, Path2D | string>();
  constructor(private readonly limit = 128) {}
  key(width: number, height: number): string {
    const w = Math.round(Number(width) * 100) / 100;
    const h = Math.round(Number(height) * 100) / 100;
    return w + "x" + h;
  }
  get(width: number, height: number): Path2D | string {
    const key = this.key(width, height);
    const cached = this.entries.get(key);
    if (cached !== undefined) {
      this.entries.delete(key);
      this.entries.set(key, cached);
      return cached;
    }
    const d = cardFramePath(width, height);
    let value: Path2D | string = d;
    if (typeof Path2D !== "undefined") {
      try { value = new Path2D(d); } catch { value = d; }
    }
    this.entries.set(key, value);
    while (this.entries.size > this.limit) {
      const oldest = this.entries.keys().next().value as string | undefined;
      if (oldest === undefined) break;
      this.entries.delete(oldest);
    }
    return value;
  }
  clear(): void { this.entries.clear(); }
  size(): number { return this.entries.size; }
}

const frameCache = new FrameGeometryCache();

/** 兼容导出：清理几何缓存（Layer unmount 时调用）。 */
export function clearCardPainterCaches(): void { frameCache.clear(); }

function finiteOr(value: number, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

function hexToRgba(color: string, alpha: number): string {
  // 不回退硬编码色值：非 rgb/hex 的令牌原样返回（如 Canvas 支持的颜色名 / 函数），用 globalAlpha 控制透明度。
  return color;
}

/** 在 0..1 alpha 上下文中设置绝对文字 / 纹理条的不透明度（Canvas 不叠加调试用前值）。 */
function withAlpha(ctx: CanvasRenderingContext2D, alpha: number): void {
  const clamped = Math.max(0, Math.min(1, Number.isFinite(alpha) ? alpha : 0));
  ctx.globalAlpha = clamped;
}

/** 使用 tokens 的 salting：从令牌值读取真实字体族 / 字号，读不到时使用安全族名。 */
function fontString(tokens: RenderTokens, fontSize: number, fontWeight: number, family: string): string {
  return String(fontWeight) + " " + Math.max(1, fontSize) + "px " + fontFamilyFor(tokens, family);
}

/** Canvas 文字测量函数：空 tokens 字体时返回 null（由模型保守估字）；不创建 DOM 元素。 */
export function createCardTextMeasurer(tokens: RenderTokens): ((text: string, fontSize: number, fontWeight: number, family: "sans" | "serif" | "mono") => number) | null {
  if (typeof document === "undefined") return null;
  try {
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d") as CanvasRenderingContext2D | null;
    return createCardTextMeasurerFromContext(ctx, tokens);
  } catch {
    return null;
  }
}

/** 用已有的轻量层共享 context 测量（Layer 不额外创建临时 canvas）。 */
export function createCardTextMeasurerFromContext(
  ctx: CanvasRenderingContext2D | null | undefined,
  tokens: RenderTokens,
): ((text: string, fontSize: number, fontWeight: number, family: "sans" | "serif" | "mono") => number) | null {
  if (!ctx || typeof ctx.measureText !== "function" || typeof ctx.font !== "string") return null;
  try {
    // 用新对象测量，避免在未初始化 canvas 时触碰属性 setter。
    return (text, fontSize, fontWeight, family) => {
      ctx.font = fontString(tokens, fontSize, fontWeight, family);
      const metrics = ctx.measureText(String(text ?? ""));
      const width = Number(metrics?.width);
      return Number.isFinite(width) && width >= 0 ? width : 0;
    };
  } catch {
    return null;
  }
}

function applyWorldTransform(ctx: CanvasRenderingContext2D, view: Viewport, dpr: number, viewportSize: ViewSize): void {
  // 调用者转义后画布坐标已由 CSS 视口 × DPR 表示；setTransform 先重置。
  if (typeof ctx.setTransform !== "function") return;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  const scale = finiteOr(view.scale, 1);
  ctx.setTransform(dpr * scale, 0, 0, dpr * scale, finiteOr(view.x, 0) * dpr, finiteOr(view.y, 0) * dpr);
  void viewportSize;
}

function roundedRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  const radius = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.beginPath();
  if (typeof ctx.roundRect === "function") { ctx.roundRect(x, y, w, h, radius); return; }
  ctx.moveTo(x + radius, y);
  ctx.lineTo(x + w - radius, y);
  if (radius > 0) ctx.arcTo(x + w, y, x + w, y + radius, radius);
  ctx.lineTo(x + w, y + h - radius);
  if (radius > 0) ctx.arcTo(x + w, y + h, x + w - radius, y + h, radius);
  ctx.lineTo(x + radius, y + h);
  if (radius > 0) ctx.arcTo(x, y + h, x, y + h - radius, radius);
  ctx.lineTo(x, y + radius);
  if (radius > 0) ctx.arcTo(x, y, x + radius, y, radius);
  ctx.closePath();
}

function fillStrokePath(ctx: CanvasRenderingContext2D, width: number, height: number, color: string): void {
  // 既有一条 evenodd 环带路径：Path2D 可用用缓存对象，否则传给 fill(path2d, "evenodd")。不再叠加第二道 stroke。
  const path = frameCache.get(width, height);
  if (ctx.fillStyle !== undefined) ctx.fillStyle = color;
  if (typeof path === "string") {
    if (typeof ctx.fill === "function") (ctx as any).fill(path, "evenodd");
  } else if (typeof ctx.fill === "function") {
    ctx.fill(path, "evenodd");
  }
}
function snapshotFor(card: BoardCard, options: PaintLiteOptions, cache: CardVisualCache): { snapshot: CardVisualSnapshot; key: string; reused: boolean } {
  const version = cardVisualVersion(card);
  const key = snapshotKey(options.boardId, card.id, version, card.w, card.h);
  const existing = cache.get(key);
  if (existing) return { snapshot: existing, key, reused: true };
  const snapshot = buildCardVisualSnapshot(card, { boardId: options.boardId, measure: options.measure });
  cache.set(key, snapshot);
  return { snapshot, key, reused: false };
}

/**
 * 绘制一帧轻量层。只画 lightweightIds 中且仍存在的已合并卡；input 顺序保持（组/连线由 Lead 层负责）。
 * context null / 空卡片安全返回。
 */
export function paintLiteBoard(options: PaintLiteOptions): PaintLiteResult {
  const paintedCardIds: string[] = [];
  const ctx = options.context as CanvasRenderingContext2D | null | undefined;
  if (!ctx) return { paintedCardIds, snapshotCount: 0 };
  const tokens = options.tokens;
  if (!tokens) return { paintedCardIds, snapshotCount: 0 };
  const cache = options.cache ?? new CardVisualCache();
  const dpr = Math.max(0.01, finiteOr(options.dpr, 1));
  const viewportSize = options.viewportSize ?? { w: 0, h: 0 };
  const width = Math.max(0, finiteOr(viewportSize.w, 0));
  const height = Math.max(0, finiteOr(viewportSize.h, 0));
  // 透明背景：clean full redraw（清掉上一帧残留）。
  try {
    if (typeof ctx.setTransform === "function") ctx.setTransform(1, 0, 0, 1, 0, 0);
    if (typeof ctx.clearRect === "function") ctx.clearRect(0, 0, Math.max(0, width * dpr), Math.max(0, height * dpr));
  } catch {
    return { paintedCardIds, snapshotCount: 0 };
  }
  if (!(width > 0) || !(height > 0)) return { paintedCardIds, snapshotCount: 0 };
  if (typeof ctx.save === "function") ctx.save();
  // 关键：世界变换 = dpr*scale 加 view 平移（view.x/y 是 CSS 像素偏移，乘 dpr 回到 backing store）。
  applyWorldTransform(ctx, options.view, dpr, viewportSize);
  let snapshotCount = 0;
  const selected = options.selectedIds;
  const lightweightIds = options.lightweightIds;
  const scale = Math.max(0, finiteOr(options.view?.scale, 1));
  const tier: CardRenderTier = options.tier ?? (scale >= 0.45 ? "full" : scale <= 0.15 ? "overview" : "texture");
  try {
    for (const card of options.cards ?? []) {
      if (!card || !lightweightIds.has(card.id)) continue;
      const x = finiteOr(card.x, 0);
      const y = finiteOr(card.y, 0);
      const w = Math.max(1, finiteOr(card.w, 0));
      const h = Math.max(1, finiteOr(card.h, 0));
      if (!Number.isFinite(x) || !Number.isFinite(y) || !(w > 0) || !(h > 0)) continue;
      // 视图外仍然绘制（由调用方 lightweightIds 裁剪决定）；不按数量截断。
      try {
        const { snapshot, reused } = snapshotFor(card, options, cache);
        if (!reused) snapshotCount += 1;
        drawCard(ctx, card, snapshot, options, tokens, dpr, scale, tier);
        paintedCardIds.push(card.id);
      } catch {
        // 单张绘制失败隔离，继续画其他卡；绝不崩板。
      }
    }
  } finally {
    if (typeof ctx.restore === "function") ctx.restore();
    if (typeof ctx.setTransform === "function") ctx.setTransform(1, 0, 0, 1, 0, 0);
  }
  return { paintedCardIds, snapshotCount };
}

/** Save/restore helpers: every clip layer below is strictly paired, even on a partial ctx. */
function saveCtx(ctx: CanvasRenderingContext2D): boolean {
  if (typeof ctx.save === "function") { ctx.save(); return true; }
  return false;
}
function restoreCtx(ctx: CanvasRenderingContext2D, saved: boolean): void {
  if (saved && typeof ctx.restore === "function") { try { ctx.restore(); } catch { /* already popped */ } }
}

/**
 * Regions for a snapshot. Built snapshots always carry explicit `regions`; hand-written
 * legacy snapshots fall back to bodyTop / footer geometry without relying on role alone.
 */
export function resolveVisualRegions(snapshot: CardVisualSnapshot): CardVisualRegions {
  if (snapshot.regions) return snapshot.regions;
  const w = Math.max(1, finiteOr(snapshot.width, 1));
  const h = Math.max(1, finiteOr(snapshot.height, 1));
  const bodyTop = Math.max(0, Math.min(h, finiteOr(snapshot.bodyTop ?? 0, 0)));
  const footerY = Math.max(bodyTop, Math.min(h, (snapshot.footer?.y ?? h) - 2));
  return {
    card: { x: 0, y: 0, w, h, radius: finiteOr(snapshot.radius ?? 14, 14) },
    header: { y: 0, h: bodyTop, bottom: bodyTop },
    body: { y: bodyTop, h: Math.max(0, footerY - bodyTop), bottom: footerY },
    footer: { y: footerY, h: Math.max(0, h - footerY), bottom: h },
    padding: 12,
  };
}

/** Explicit region of a line: prefer the model field, fall back to position, never role alone. */
function regionOfLine(line: TextTextureLine, regions: CardVisualRegions): CardVisualRegion {
  if (line.region === "header" || line.region === "body" || line.region === "footer") return line.region;
  if (line.source === "card-title" || line.source === "file-name") return "header";
  if (line.source === "footer-status") return "footer";
  if (line.source) return "body";
  // Legacy hand-authored line without region/source: place by its real y geometry.
  if (line.y < regions.header.bottom - 0.5) return "header";
  if (line.y >= regions.footer.y) return "footer";
  return "body";
}

/**
 * R3 layered paint order: background → image (contain) → header → save/clipBody → body →
 * restore → footer → frame. Header titles are no longer clipped away by the body clip,
 * body content can neither hide the header nor cover the footer, and the frame is last.
 */
function drawCard(
  ctx: CanvasRenderingContext2D, card: BoardCard, snapshot: CardVisualSnapshot,
  options: PaintLiteOptions, tokens: RenderTokens, dpr: number, scale: number, tier: CardRenderTier,
): void {
  const w = snapshot.width;
  const h = snapshot.height;
  const x = finiteOr(card.x, 0);
  const y = finiteOr(card.y, 0);
  const radius = typeof snapshot.radius === "number" ? snapshot.radius : 14;
  const selectedCard = Boolean(options.selectedIds?.has(card.id));
  const hovered = options.hoveredId === card.id;
  const highlighted = options.highlightId === card.id;
  const hidden = Boolean(snapshot.hidden || card.hidden);
  const image = options.images && snapshot.image
    ? safeImageFor(options.images, { boardId: options.boardId, card, displayWidthCss: w * scale, displayHeightCss: h * scale, dpr, visible: true })
    : null;
  const regions = resolveVisualRegions(snapshot);
  const lines = snapshot.lines ?? [];
  const headerLines: TextTextureLine[] = [];
  const bodyLines: TextTextureLine[] = [];
  const footerLines: TextTextureLine[] = [];
  for (const line of lines) {
    const region = regionOfLine(line, regions);
    if (region === "header") headerLines.push(line);
    else if (region === "footer") footerLines.push(line);
    else bodyLines.push(line);
  }
  if (snapshot.footer && !footerLines.includes(snapshot.footer) && regionOfLine(snapshot.footer, regions) === "footer") {
    footerLines.push(snapshot.footer);
  }
  const outer = saveCtx(ctx);
  try {
    // 世界变换：先 translate 到卡片原点；所有几何 / 文字以世界像素画。
    if (typeof ctx.translate === "function") ctx.translate(x, y);
    // One rounded outline clip for everything inside the card (outer frame is drawn last, on top).
    roundedRect(ctx, 0, 0, w, h, radius);
    if (typeof ctx.clip === "function") ctx.clip();
    // 1) background — surface token; transparent canvas never paints a page backdrop.
    roundedRect(ctx, 0, 0, w, h, radius);
    if (typeof ctx.fill === "function") {
      ctx.fillStyle = colorForToken(tokens, snapshot.surfaceToken ?? "surface");
      ctx.fill();
    }
    // 2) image — real provider source only, contain (whole picture, equal ratio, centred).
    //    Text is always painted AFTER the image, so the picture can never cover the title/body.
    if (image) {
      const imgSaved = saveCtx(ctx);
      try {
        roundedRect(ctx, 0, 0, w, h, radius);
        if (typeof ctx.clip === "function") ctx.clip();
        const iw = finiteOr((image as any).width, w);
        const ih = finiteOr((image as any).height, h);
        const rawW = iw > 0 ? iw : w; const rawH = ih > 0 ? ih : h;
        const fit = Math.min(w / rawW, h / rawH);
        const dw = rawW * fit; const dh = rawH * fit;
        const dx = (w - dw) / 2; const dy = (h - dh) / 2;
        if (typeof ctx.drawImage === "function" && rawW > 0 && rawH > 0) ctx.drawImage(image as CanvasImageSource, dx, dy, dw, dh);
      } finally { restoreCtx(ctx, imgSaved); }
    }
    // 3) header — clipped to the header band only; the title is never cut by the body clip.
    if (headerLines.length) {
      const hSaved = saveCtx(ctx);
      try {
        if (typeof ctx.beginPath === "function" && typeof ctx.rect === "function") {
          ctx.beginPath();
          ctx.rect(0, Math.max(0, regions.header.y), w, Math.max(0, Math.min(h, regions.header.bottom) - Math.max(0, regions.header.y)));
          if (typeof ctx.clip === "function") ctx.clip();
        }
        for (const line of headerLines) drawLine(ctx, line, tokens, scale, tier);
      } finally { restoreCtx(ctx, hSaved); }
    }
    // 4) body — its own save → clipBody → drawBody → restore pair.
    if (bodyLines.length && !snapshot.folded) {
      const bSaved = saveCtx(ctx);
      try {
        const bodyY = Math.max(0, Math.min(h, regions.body.y));
        const bodyBottom = Math.max(bodyY, Math.min(h, regions.body.bottom));
        if (typeof ctx.beginPath === "function" && typeof ctx.rect === "function") {
          ctx.beginPath();
          ctx.rect(0, bodyY, w, Math.max(0, bodyBottom - bodyY));
          if (typeof ctx.clip === "function") ctx.clip();
        }
        for (const line of bodyLines) drawLine(ctx, line, tokens, scale, tier);
      } finally { restoreCtx(ctx, bSaved); }
    }
    // 5) footer — outside the body clip, inside the rounded card outline; body can never paint over it.
    if (footerLines.length) {
      const fSaved = saveCtx(ctx);
      try {
        if (typeof ctx.beginPath === "function" && typeof ctx.rect === "function") {
          ctx.beginPath();
          ctx.rect(0, Math.max(0, regions.footer.y), w, Math.max(0, h - Math.max(0, regions.footer.y)));
          if (typeof ctx.clip === "function") ctx.clip();
        }
        for (const line of footerLines) drawLine(ctx, line, tokens, scale, tier);
      } finally { restoreCtx(ctx, fSaved); }
    }
    // 6) frame — right-bottom progressively thicker evenodd ring; accent when selected, border token otherwise;
    //    reply cards use the link token; hidden cards fade the frame (same as the Vue card).
    const borderColor = selectedCard || highlighted || hovered
      ? colorForToken(tokens, highlighted ? "accent" : hovered ? "borderStrong" : "accent")
      : colorForToken(tokens, snapshot.borderToken ?? "borderSubtle");
    const fSaved = saveCtx(ctx);
    try {
      if (hidden) withAlpha(ctx, 0.55);
      else withAlpha(ctx, 1);
      fillStrokePath(ctx, w, h, borderColor);
    } finally {
      restoreCtx(ctx, fSaved);
      // Never leak the hidden-card frame alpha to the next card / layer.
      withAlpha(ctx, 1);
    }
    // 高亮 / 选中以外不画任何假按钮 / 操作控件。
  } finally {
    restoreCtx(ctx, outer);
  }
}

function drawLine(ctx: CanvasRenderingContext2D, line: TextTextureLine, tokens: RenderTokens, scale: number, tier: CardRenderTier): void {
  const fontSize = finiteOr(line.fontSize ?? 14, 14);
  const color = colorForToken(tokens, line.colorToken);
  const role = line.role;
  // Detail tiers keep their original direction (title 3.4–6.6, body 3.6–7.6, meta 4.0–7.8).
  // Header titles are always treated as the title voice, even when their role is not "title"
  // (e.g. a future header kind label); markdown headings in the body stay title-styled.
  const isHeaderTitle = line.region === "header" || line.source === "card-title" || line.source === "file-name";
  const isTitleVoice = role === "title" || isHeaderTitle;
  const detailRole = isTitleVoice ? "title" : role === "meta" ? "meta" : "body";
  let detail = textDetail(fontSize, scale, detailRole);
  // overview 时正文 / 元信息退成纹理条，但标题（含 Markdown 正文标题）仍保留可辨认的真实文字（晚于正文、维持标题层级）。
  if (tier === "overview" && role !== "title" && !isHeaderTitle) detail = 0;
  if (tier === "overview" && (role === "title" || isHeaderTitle)) detail = Math.max(detail, 0.42);
  const barAlpha = 1 - detail;
  const lineHeight = Math.max(line.height, fontSize * 1.2);
  // 代码底 / 引用强调线先画（真实结构，无文字也保留）。
  if (line.backgroundToken) {
    const bg = colorForToken(tokens, line.backgroundToken);
    if (typeof ctx.save === "function") ctx.save();
    try {
      withAlpha(ctx, 1);
      ctx.fillStyle = bg;
      if (typeof ctx.fillRect === "function") ctx.fillRect(Math.max(0, line.x - 8), Math.min(line.y, line.y + lineHeight) - Math.max(0, barAlpha > 0 ? 0 : 0), line.width + 16, line.height);
    } finally { if (typeof ctx.restore === "function") ctx.restore(); }
  }
  if (line.role === "quote") {
    const accent = colorForToken(tokens, line.accentToken ?? "borderStrong");
    if (typeof ctx.save === "function") ctx.save();
    try {
      withAlpha(ctx, 1);
      ctx.fillStyle = accent;
      if (typeof ctx.fillRect === "function") ctx.fillRect(Math.max(0, line.x - 10), line.y, Math.max(1.5, 3 / Math.max(scale, 0.2)), lineHeight);
    } finally { if (typeof ctx.restore === "function") ctx.restore(); }
  }
  const text = line.text ?? "";
  if (detail > 0.001 && typeof ctx.fillText === "function") {
    if (typeof ctx.save === "function") ctx.save();
    try {
      withAlpha(ctx, detail);
      ctx.fillStyle = color;
      if (typeof ctx.font === "string") ctx.font = fontString(tokens, fontSize, finiteOr(line.fontWeight ?? 400, 400), line.fontFamily ?? "sans");
      if (typeof ctx.textBaseline === "string") ctx.textBaseline = "top";
      const yTop = line.y + Math.max(0, (Math.max(line.height, textureHeight(fontSize, role)) - fontSize * (line.fontWeight && line.fontWeight >= 600 ? 1.2 : 1.15)) / 2);
      // 世界坐标：由调用方世界变换保证 DPR / scale；clip 在卡内。
      ctx.fillText(text, line.x, yTop, Math.max(1, line.width));
    } finally { if (typeof ctx.restore === "function") ctx.restore(); }
  }
  if (barAlpha > 0.001) {
    if (typeof ctx.save === "function") ctx.save();
    try {
      withAlpha(ctx, barAlpha);
      ctx.fillStyle = color;
      const barH = Math.max(1, Math.min(line.height, textureHeight(fontSize, role)));
      if (typeof ctx.fillRect === "function") {
        if (role === "list") {
          // 列表 marker 竖圆点 + 文本宽度条，不固定三条灰线。
          ctx.fillRect(Math.max(0, line.x - 8), line.y + (fontSize * 1.2 - barH) / 2, Math.max(1, fontSize * 0.14), barH);
          ctx.fillRect(line.x + fontSize * 0.9, line.y + (fontSize * 1.2 - barH) / 2, Math.max(0, line.width - fontSize * 0.9), barH);
        } else {
          ctx.fillRect(line.x, line.y + (fontSize * 1.2 - barH) / 2, Math.max(0, line.width), barH);
        }
      }
    } finally { if (typeof ctx.restore === "function") ctx.restore(); }
  }
}

function safeImageFor(
  images: Pick<LiteImageProvider, "getForCard">,
  input: { boardId: string; card: BoardCard; displayWidthCss: number; displayHeightCss?: number; dpr: number; visible: boolean; originalWidth?: number; originalHeight?: number },
): CanvasImageSource | null {
  try {
    const source = images.getForCard({ ...input, priority: "visible" });
    return source ?? null;
  } catch {
    return null;
  }
}

/** 命中：轻量卡最上层（输入逆序，即后绘制者在最上）；选中卡优先命中（与业务选择一致）。 */
export function pickLiteCard(
  cards: readonly { id: string; x: number; y: number; w: number; h: number; folded?: boolean }[],
  point: { x: number; y: number },
  lightweightIds: ReadonlySet<string>,
  selectedIds?: ReadonlySet<string>,
): string | null {
  const list = cards ?? [];
  const hit = (card: typeof list[number]) => {
    const x = finiteOr(card.x, 0); const y = finiteOr(card.y, 0);
    const w = finiteOr(card.w, 0); const h = finiteOr(card.h, 0);
    return finiteOr(point.x, Number.NaN) >= x && finiteOr(point.x, Number.NaN) <= x + w && finiteOr(point.y, Number.NaN) >= y && finiteOr(point.y, Number.NaN) <= y + h;
  };
  if (selectedIds && selectedIds.size) {
    for (let i = list.length - 1; i >= 0; i -= 1) {
      const card = list[i];
      if (lightweightIds.has(card.id) && selectedIds.has(card.id) && hit(card)) return card.id;
    }
  }
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const card = list[i];
    if (lightweightIds.has(card.id) && hit(card)) return card.id;
  }
  return null;
}
