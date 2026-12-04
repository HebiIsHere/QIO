/**
 * 顶栏浮层几何（Phase 1-B，纯函数）。
 *
 * 互动页的搜索/保存控件挂在全局栏 #qio-interactive-chrome-extra 里；
 * 全局栏自身 overflow: hidden（契约 §2.1），所以搜索结果浮层必须
 * **Teleport 到 body + position: fixed**，再由这里把矩形钳进视口：
 * 先右对齐触发按钮，装不下就向左收；高度用 max-height 收到视口下沿以内，
 * 内容区自己滚动 —— 浮层永远不被顶栏裁切，也不会被推出屏幕。
 */

export interface AnchorRectLike {
  left: number;
  top: number;
  right?: number;
  bottom?: number;
  width?: number;
  height?: number;
}

export interface ViewportSize {
  width: number;
  height: number;
  /** 视口矩形左上角在 fixed 坐标系中的位置；透明留白窗里 = 可见内容区 inset（默认 0 = 旧行为）。 */
  left?: number;
  top?: number;
}

export interface ChromePopoverOptions {
  /** 与视口边缘的安全距离。 */
  margin?: number;
  /** 与触发按钮之间的间距。 */
  gap?: number;
  /** 期望宽度。 */
  width?: number;
  /** 最大宽度。 */
  maxWidth?: number;
}

export interface ChromePopoverPlacement {
  left: number;
  top: number;
  width: number;
  maxHeight: number;
}

export const CHROME_POPOVER_MARGIN = 8;
export const CHROME_POPOVER_GAP = 6;
export const CHROME_SEARCH_WIDTH = 360;
export const CHROME_SEARCH_MAX_WIDTH = 420;

/**
 * 顶栏中区（#qio-interactive-chrome-extra 的实际可用宽度）低于这个值时，
 * 内联搜索不再硬塞：先让输入适度缩短，再缩成放大镜入口（PDF 05 窄窗）。
 *
 * 定值依据（按 800/760/640/600/560 的真实几何反推）：保存状态最窄要留
 * 圆点 + 失败重试，搜索输入最窄约 72px；低于 150px 连「点得到的输入」都放不下，
 * 所以 150 是切换点。宽度未知（0 / NaN，例如 jsdom 无排版）时**不**紧凑，
 * 避免单测里凭空出现入口。
 */
export const CHROME_SEARCH_COMPACT_BELOW = 150;

export interface ChromeSearchLayout {
  /** true = 中区太窄，搜索缩成放大镜入口（打开后仍用同一份输入）。 */
  compact: boolean;
}

/**
 * 中区实际宽度 → 搜索控件呈现方式（纯函数，便于按真实几何单测）。
 *
 * 「未知」用 null / undefined / NaN 表示（宿主还没出现、jsdom 没有排版）：
 * 这时按完整输入处理，不凭空出现入口。真实量到的 0px 是「真的没有宽度」，
 * 要按紧凑处理 —— 两者的区别由调用方保证（ResizeObserver 量到的 0 是有效值）。
 */
export function chromeSearchLayout(availableWidth: number | null | undefined): ChromeSearchLayout {
  const width =
    typeof availableWidth === "number" && Number.isFinite(availableWidth) ? availableWidth : null;
  if (width === null) return { compact: false };
  return { compact: width < CHROME_SEARCH_COMPACT_BELOW };
}

function finite(value: number | undefined): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return 0;
  return value;
}

function nonNegative(value: number | undefined, fallback: number): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.max(0, value);
}

/**
 * 把浮层矩形钳进视口：右对齐触发按钮，宽度先被视口宽度限制，高度用 max-height 落到视口下沿。
 * 返回 left/top/width/maxHeight，调用方直接写 fixed 定位与 max-height 即可。
 */
export function placeChromePopover(
  anchor: AnchorRectLike,
  viewport: ViewportSize,
  options: ChromePopoverOptions = {},
): ChromePopoverPlacement {
  const margin = nonNegative(options.margin, CHROME_POPOVER_MARGIN);
  const gap = nonNegative(options.gap, CHROME_POPOVER_GAP);
  const desiredWidth = nonNegative(options.width, CHROME_SEARCH_WIDTH);
  const maxWidth = nonNegative(options.maxWidth, CHROME_SEARCH_MAX_WIDTH);
  const viewportWidth = Math.max(0, finite(viewport.width));
  const viewportHeight = Math.max(0, finite(viewport.height));
  /* 可见内容区原点：全部钳制都相对它，右/下边界也用它换算（0 = 普通视口，行为不变）。 */
  const originLeft = Math.max(0, finite(viewport.left));
  const originTop = Math.max(0, finite(viewport.top));

  const width = Math.max(0, Math.min(desiredWidth, maxWidth, viewportWidth - margin * 2));
  const anchorRight = finite(anchor.right) || finite(anchor.left) + finite(anchor.width);
  const anchorBottom = finite(anchor.bottom) || finite(anchor.top) + finite(anchor.height);

  const minLeft = originLeft + margin;
  const maxLeft = Math.max(minLeft, originLeft + viewportWidth - margin - width);
  const left = Math.min(Math.max(anchorRight - width, minLeft), maxLeft);
  const minTop = originTop + margin;
  const top = Math.min(
    Math.max(anchorBottom + gap, minTop),
    Math.max(minTop, originTop + viewportHeight - margin),
  );
  const maxHeight = Math.max(0, originTop + viewportHeight - margin - top);

  return { left, top, width, maxHeight };
}
