<!--
  Phase 3B B：单板轻量画布层（BoardLiteLayer.vue）。
  - 每板只有一个真实 canvas（data-im="board-lite-canvas"）：透明度画布、pointer-events:none、aria-hidden；
  - 单共享 Canvas2D context / 单 ResizeObserver；不 per-card DOM / Observer / canvas；
  - 仅绘制 plan.lightweightCardIds（不画 full 卡；full 卡仍由 BoardCard 挂载）；
  - rAF 合并 cards / plan / view / size / selection / provider 通知后的重绘；
  - 颜色全部读 tokens.css 的 CSS 值，DPR 仅影响清晰度；
  - unmount：取消 rAF、取消 provider 订阅、清 cache、释放 ctx 引用。
-->
<template>
  <canvas
    ref="canvasEl"
    class="board-lite-layer"
    data-im="board-lite-canvas"
    aria-hidden="true"
    :data-li-card-count="paintedCount"
  ></canvas>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch, type PropType } from "vue";
import type { BoardCard } from "../../interactive/types";
/** 结构上兼容 Agent A 的 BoardRenderPlan（只读取 lightweightCardIds；不产生对未集成模块的硬依赖）。 */
interface BoardLitePlan {
  lightweightCardIds: ReadonlySet<string>;
  fullCardIds?: ReadonlySet<string>;
  visibleCardIds?: ReadonlySet<string>;
  bufferedCardIds?: ReadonlySet<string>;
}
import type { ViewSize, Viewport } from "../../interactive/viewport";
import type { LiteImageProvider } from "../../interactive/render/cardPainter";
import {
  clearCardPainterCaches,
  createCardTextMeasurerFromContext,
  paintLiteBoard,
} from "../../interactive/render/cardPainter";
import { readRenderTokens, type RenderTokens } from "../../interactive/render/renderTokens";
import { CardVisualCache } from "../../interactive/render/visualCache";
import { resolveCardTier, type CardRenderTier } from "../../interactive/render/cardLod";

const props = defineProps<{
  boardId: string;
  cards: readonly BoardCard[];
  plan: BoardLitePlan;
  view: Viewport;
  viewportSize: ViewSize;
  selectedIds?: readonly string[];
  hoveredId?: string | null;
  highlightId?: string | null;
  imageProvider?: Pick<LiteImageProvider, "getForCard" | "subscribe">;
}>();

const canvasEl = ref<HTMLCanvasElement | null>(null);
const paintedCount = ref(0);
let ctx: CanvasRenderingContext2D | null = null;
let tokens: RenderTokens | null = null;
let cache: CardVisualCache | null = new CardVisualCache();
let currentBoardId = "";
let rafId: number | null = null;
let disposed = false;
let unsubscribeImages: (() => void) | null = null;
let resizeObserver: ResizeObserver | null = null;
let dprWatcher: MediaQueryList | null = null;
let dprListener: (() => void) | null = null;
let measuredSize: ViewSize = { w: 0, h: 0 };
let observedDpr = 1;
let lastPaintedKey = "";
let paintFailed = false;
let previousTier: CardRenderTier | undefined;
let previousTierBoard = "";

function requestRedraw(): void {
  if (disposed || typeof requestAnimationFrame !== "function") {
    if (!disposed) drawNow();
    return;
  }
  if (rafId !== null) return;
  rafId = requestAnimationFrame(() => {
    rafId = null;
    drawNow();
  });
}

function releaseImageSubscription(): void {
  if (!unsubscribeImages) return;
  try { unsubscribeImages(); } catch { /* provider dispose failures must not crash layer */ }
  unsubscribeImages = null;
}

function bindImageSubscription(): void {
  releaseImageSubscription();
  if (disposed || !props.imageProvider || typeof props.imageProvider.subscribe !== "function") return;
  try {
    const unsubscribe = props.imageProvider.subscribe(() => requestRedraw());
    if (typeof unsubscribe === "function") unsubscribeImages = unsubscribe;
  } catch {
    unsubscribeImages = null;
  }
}

function resizeBackingStore(): void {
  const canvas = canvasEl.value;
  if (!canvas) return;
  const size = effectiveViewportSize();
  const dpr = effectiveDpr();
  const cssW = Math.max(0, Math.round(size.w));
  const cssH = Math.max(0, Math.round(size.h));
  const possibleW = Math.max(0, Math.floor(cssW * dpr));
  const possibleH = Math.max(0, Math.floor(cssH * dpr));
  if (canvas.width !== possibleW) canvas.width = possibleW;
  if (canvas.height !== possibleH) canvas.height = possibleH;
  const style = canvas.style;
  if (style) {
    style.width = cssW > 0 ? cssW + "px" : "100%";
    style.height = cssH > 0 ? cssH + "px" : "100%";
  }
}

function effectiveDpr(): number {
  try {
    const raw = typeof window !== "undefined" && typeof window.devicePixelRatio === "number" ? window.devicePixelRatio : 1;
    return Number.isFinite(raw) && raw > 0 ? raw : 1;
  } catch { return 1; }
}

function effectiveViewportSize(): ViewSize {
  const propW = Number(props.viewportSize?.w);
  const propH = Number(props.viewportSize?.h);
  if (Number.isFinite(propW) && propW > 0 && Number.isFinite(propH) && propH > 0) return { w: propW, h: propH };
  if (measuredSize.w > 0 && measuredSize.h > 0) return measuredSize;
  return { w: 0, h: 0 };
}

function measureViewport(): void {
  const canvas = canvasEl.value;
  const parent = canvas?.parentElement ?? canvas;
  if (!parent) return;
  const w = Number((parent as HTMLElement).clientWidth);
  const h = Number((parent as HTMLElement).clientHeight);
  if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) measuredSize = { w, h };
}

function syncDpr(): void {
  const next = effectiveDpr();
  if (next !== observedDpr) {
    observedDpr = next;
    requestRedraw();
  }
}

function initDprWatcher(): void {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
  try {
    const list = window.matchMedia("(resolution: " + observedDpr + "dppx)");
    if (!list || typeof list.addEventListener !== "function") return;
    dprListener = () => { syncDpr(); rebindDprQuery(); };
    list.addEventListener("change", dprListener);
    dprWatcher = list;
  } catch {
    dprWatcher = null; dprListener = null;
  }
}

function unbindDprWatcher(): void {
  if (dprWatcher && dprListener) {
    try { dprWatcher.removeEventListener("change", dprListener); } catch { /* ignore */ }
  }
  dprWatcher = null; dprListener = null;
}

function rebindDprQuery(): void {
  unbindDprWatcher();
  initDprWatcher();
}

function connectResizeObserver(): void {
  const canvas = canvasEl.value;
  const parent = canvas?.parentElement ?? canvas;
  if (!parent || typeof ResizeObserver === "undefined") return;
  try {
    resizeObserver = new ResizeObserver(() => { measureViewport(); requestRedraw(); });
    resizeObserver.observe(parent);
  } catch {
    resizeObserver = null;
  }
}

function disconnectAll(): void {
  if (resizeObserver) {
    try { resizeObserver.disconnect(); } catch { /* ignore */ }
    resizeObserver = null;
  }
  unbindDprWatcher();
  releaseImageSubscription();
}

function drawNow(): void {
  if (disposed) return;
  const canvas = canvasEl.value;
  if (!canvas) return;
  if (!ctx) return;
  if (!tokens) tokens = readRenderTokens(canvas.parentElement ?? document.documentElement);
  if (!tokens) return;
  if (!cache) cache = new CardVisualCache();
  if (currentBoardId !== props.boardId) {
    currentBoardId = props.boardId;
    previousTier = undefined;
    previousTierBoard = props.boardId;
    cache.clearBoard();
    paintedCount.value = 0;
  }
  const size = effectiveViewportSize();
  const dpr = effectiveDpr();
  // 确保 backing store 对齐 CSS 视口 × DPR（只在变化时写 width/height，避免清空）。
  const targetW = Math.max(0, Math.floor(Math.max(0, size.w) * dpr));
  const targetH = Math.max(0, Math.floor(Math.max(0, size.h) * dpr));
  if (canvas.width !== targetW) canvas.width = targetW;
  if (canvas.height !== targetH) canvas.height = targetH;
  if (canvas.style) {
    canvas.style.width = size.w > 0 ? Math.round(size.w) + "px" : "100%";
    canvas.style.height = size.h > 0 ? Math.round(size.h) + "px" : "100%";
  }
  if (!(size.w > 0) || !(size.h > 0)) {
    try { if (typeof ctx.clearRect === "function") ctx.clearRect(0, 0, canvas.width, canvas.height); } catch { /* ignore */ }
    paintedCount.value = 0;
    lastPaintedKey = "";
    return;
  }
  if (!Number.isFinite(props.view?.scale) || props.view.scale <= 0) {
    try { if (typeof ctx.clearRect === "function") ctx.clearRect(0, 0, canvas.width, canvas.height); } catch { /* ignore */ }
    paintedCount.value = 0;
    return;
  }
  try {
    const tier = resolveCardTier(props.view.scale, previousTierBoard === props.boardId ? previousTier : undefined);
    previousTier = tier;
    previousTierBoard = props.boardId;
    const lightweightIds = props.plan?.lightweightCardIds ?? new Set<string>();
    if (!lightweightIds || lightweightIds.size === 0) {
      try { if (typeof ctx.clearRect === "function") ctx.clearRect(0, 0, canvas.width, canvas.height); } catch { /* ignore */ }
      paintedCount.value = 0;
      return;
    }
    const measurer = createCardTextMeasurerFromContext(ctx, tokens);
    const highlightId = props.highlightId ?? null;
    const selectedIds = props.selectedIds ? new Set(props.selectedIds) : undefined;
    // R5 §10.6：本帧轻量卡数量决定快照缓存的工作集上限（有界：ensureCapacity 内部封顶张数与成本预算）。
    // 不这样做时 1,000–2,000 张全可见会在 256 容量上每帧循环淘汰、每帧重解析全部 Markdown。
    cache.ensureCapacity(lightweightIds.size);
    const result = paintLiteBoard({
      context: ctx,
      viewportSize: size,
      view: props.view,
      dpr,
      tokens,
      cards: props.cards,
      lightweightIds,
      selectedIds,
      hoveredId: props.hoveredId ?? null,
      highlightId,
      boardId: props.boardId,
      cache,
      images: props.imageProvider,
      measure: measurer ?? undefined,
      tier,
    });
    paintedCount.value = result.paintedCardIds.length;
    paintFailed = false;
    lastPaintedKey = [props.boardId, props.view.scale, props.view.x, props.view.y, size.w, size.h, dpr, result.paintedCardIds.length].join("|");
  } catch {
    // 绘制失败绝不崩板：try 清空但不覆盖业务；下次重绘可恢复。
    paintFailed = true;
    paintedCount.value = 0;
    try { if (typeof ctx.clearRect === "function") ctx.clearRect(0, 0, canvas.width, canvas.height); } catch { /* ignore */ }
  }
}

function onComponentMounted(): void {
  disposed = false;
  currentBoardId = props.boardId;
  tokens = null;
  observedDpr = effectiveDpr();
  const canvas = canvasEl.value;
  if (!canvas) return;
  try {
    // context 只创建一次（后续 resize 仅改 width/height 属性）。
    ctx = canvas.getContext("2d", { alpha: true }) as CanvasRenderingContext2D | null;
    if (!ctx) return;
    tokens = readRenderTokens(canvas.parentElement ?? document.documentElement);
    cache = new CardVisualCache();
    measureViewport();
    resizeBackingStore();
    connectResizeObserver();
    initDprWatcher();
    bindImageSubscription();
    drawNow();
  } catch {
    ctx = null;
  }
}

function teardown(): void {
  disposed = true;
  if (rafId !== null && typeof cancelAnimationFrame === "function") {
    try { cancelAnimationFrame(rafId); } catch { /* ignore */ }
  }
  rafId = null;
  disconnectAll();
  if (cache) { try { cache.clearBoard(); cache.dispose(); } catch { /* ignore */ } }
  cache = null;
  clearCardPainterCaches();
  tokens = null;
  ctx = null;
  measuredSize = { w: 0, h: 0 };
  paintedCount.value = 0;
  previousTier = undefined;
  previousTierBoard = "";
  lastPaintedKey = "";
}

onMounted(onComponentMounted);
onBeforeUnmount(teardown);

watch(() => props.boardId, () => {
  if (currentBoardId === props.boardId) return;
  currentBoardId = props.boardId;
  previousTier = undefined;
  previousTierBoard = props.boardId;
  if (cache) cache.clearBoard();
  requestRedraw();
});
watch(
  () => [props.cards, props.plan, props.view, props.viewportSize, props.selectedIds, props.hoveredId, props.highlightId],
  () => { requestRedraw(); },
  { deep: false },
);
watch(() => props.imageProvider, () => {
  if (!ctx) return;
  bindImageSubscription();
  requestRedraw();
});

defineExpose({ canvasEl, requestRedraw, flush: drawNow });
</script>

<style scoped>
.board-lite-layer {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  padding: 0;
  margin: 0;
  border: 0;
  display: block;
  background: transparent;
  pointer-events: none;
  user-select: none;
  z-index: 0;
}
</style>
