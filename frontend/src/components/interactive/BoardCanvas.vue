<!-- 互动板面画布（子智能体 B 负责）：卡片、组框、关系连线、平移 / 空格框选 / 滚轮缩放 / 连接点拖线。

  契约：docs/interactive-mode-contract.md §1.2 / §1.3 / §4.3 / §8.2。
  这里落地的硬规则：
  1. 拖动期间只预演（previewDrop），松手才 dropCard 并提交；Esc / 指针中断丢弃本地拖动状态即可，
     因为板面状态从头到尾没被改过，卡片自然回到操作前位置；没产生变化的放下不提交（不留下无意义改动）。
  2. 组件绝不直接改 store.board：所有变化都算成 next 之后调 store.commit(next, 中文说明)。
  3. 位置只影响显示，不构成意图依据；链接方向只表示用户写明的方向，不推断因果 / 先后。
  4. 平移 / 缩放只是**查看状态**（不形成表达、不调用 QIO、不触发保存）：
     - 拖动板面空白处 = 平移；空格 + 拖动空白处 = 框选卡片；
     - 滚轮以指针附近为缩放中心；聊天 / 列表 / 代码区等可滚动内容优先滚动自身，不穿透成板面缩放；
     - 所有坐标换算统一走 interactive/viewport.ts，保证缩放平移后卡片拖动 / 框选 / 连线 / 工具栏都准确。
  5. 卡片局部工具栏由 BoardCard 渲染；**连接点与尺寸把手统一由 BoardResizeLayer**（不随画布缩放的
     交互层，同一份 displayRect × scale）渲染：连接点在四边中点、尺寸热区在边 / 角，两者同时可用，
     不需要切换模式（0.2.5 §三 / §四）。重叠成组的提示与判定走 board.ts 的 bestMergeTarget。
  6. 拖线目标判定认**当前显示矩形**（displayRect）：拖动 / 尺寸预览期间卡片 / 连线 /
     高亮画在哪，落点就判在哪；这些临时显示坐标只读，绝不写回板面（0.2.5 §四）。
     展开阅读只切卡内内容，不产生第二套位置（_IML-COMMON.md §1 F1）。
  7. 改版后底部工具栏与板内搜索由页面壳与 v2 的组件渲染：本文件不再引用 <BoardToolbar />，
     板内搜索也不再由独立的旧搜索面板承担（现由 v2/InteractiveChromeTools 的顶栏搜索负责）。
-->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import { useInteractiveStore } from "../../stores/interactive";
import { cardDraftKey } from "../../interactive/drafts";
import {
  clearPendingCardFocus as clearSharedCardFocus,
  consumePendingCardFocus as consumeSharedCardFocus,
  requestCardFocus,
} from "../../interactive/cardFocus";
import {
  addLink,
  bestMergeTarget,
  cardById,
  cardRect,
  rectOverlapRatio,
  CARD_KIND_LABELS,
  createGroup,
  dissolveGroup,
  dropCard,
  duplicateCard,
  groupById,
  groupOfCard,
  joinGroup,
  leaveGroupToFreeSpots,
  linkBetween,
  mergeGroups,
  normalizeState,
  participationOf,
  setParticipation,
  pointInRect,
  previewDrop,
  removeCard,
  removeLink,
  renameGroup,
  selectInRect,
  CARD_VISIBILITY_LABELS,
  setCardVisibilityState,
  setGroupCollapsed,
  setGroupOrdered,
  setSelection,
  type CardVisibilityState,
  updateCard,
  updateLink,
  type DropPreview,
} from "../../interactive/board";
// 局部工具栏的落点决策（纯函数，单测在 interactive/__tests__/overlayPlacement.test.ts）
import {
  placeToolbarRelativeToCard,
  rectsIntersect,
  toolbarButtonLayout,
  type OverlayRect,
} from "../../interactive/overlayPlacement";
import { prefersReducedMotion } from "../../utils/motion";
import {
  addCard,
  defaultCardSeed,
  setSelection as setBoardSelection,
} from "../../interactive/board";
import {
  clampScale,
  dotGridMetrics,
  fitViewToBounds,
  IDENTITY_VIEWPORT,
  MAX_SCALE,
  MIN_SCALE,
  panBy,
  publishBoardArea,
  rectFromDrag,
  safeScale,
  toBoardPoint,
  toScreenPoint,
  VIEW_ALL_MIN_LEGIBLE_SCALE,
  visibleWorldRect,
  wheelDeltaY,
  wheelZoomFactor,
  worldBoundsOf,
  zoomAt,
  type DOMRectLike,
  type Viewport,
  type ViewSize,
  type WorldRect,
} from "../../interactive/viewport";
import {
  cardSizeLimits,
  DEFAULT_LAYOUT_GAP,
  NEW_TEXT_CARD_SIZE,
  planNewCardAtPoint,
  type LayoutRect,
} from "../../interactive/cardLayout";
import { resolvePlacement, type PlacementResult } from "../../interactive/geometry";
// Phase 2 集成（task-14）：统一几何（Phase 2-A）/ 图片比例（Phase 2-C）/ 组端点（Phase 2-B）。
// 显示矩形、组缩放、避让都走同一份纯函数，画布不再自己维护第二套坐标。
import {
  avoidOverlaps,
  groupResizeFrameChanges,
  planGroupResize,
  type V2Rect,
} from "../../interactive/v2/geometry";
import {
  constrainCardSizeForCard,
  imageRatioForCard,
  isAspectSatisfied,
} from "../../interactive/renderers/imageDisplay";
import {
  GROUP_ENDPOINT_PREFIX,
  GROUP_HEADER_HEIGHT,
  GROUP_PAD_BOTTOM,
  GROUP_PAD_X,
  CARD_ANCHOR_GAP,
  buildLinkGeometry,
  endpointCardName,
  parseEndpoint,
  type CardAnchor,
  type GroupAnchor,
} from "../../interactive/linkEndpoints";
import { publishBoardScale } from "../../interactive/submission";
import { useBoardViewportSize } from "../../composables/useBoardViewportSize";
import { createWheelZoomQueue } from "../../interactive/render/wheelZoomQueue";
import { useBoardRenderPlan } from "../../composables/useBoardRenderPlan";
import { createThumbnailProvider, type ThumbnailProvider } from "../../interactive/render/attachmentScheduler";
import type { ThumbnailSourceRequest } from "../../interactive/render/attachmentScheduler";
import { BOARD_ZOOM_SETTLE_MS } from "../../interactive/render/imageResolution";
import { readImageDisplay } from "../../interactive/renderers/imageDisplay";
import { cardAttachmentId } from "../../interactive/materials";
import {
  createBoardImageResourcePool,
  type BoardImageInvalidationReason,
  type BoardImageLease,
  type BoardImagePoolInvalidatedEvent,
  type BoardImagePoolRecoveredEvent,
  type BoardImageResourcePool,
} from "../../interactive/render/boardImageResourcePool";
import { createImageDisplayReceiptLedger, type ImageDisplayReceiptLedger } from "../../interactive/render/displayReceipt";
import { createInteractionPins, pinCardIds, setInteractionPin, removeInteractionPinCard, clearInteractionPins } from "../../interactive/render/interactionPins";
import { cullLinksByViewport } from "../../interactive/render/linkCulling";
import { createStableCardIndex } from "../../interactive/render/stableCardIndex";
import { resolveLayoutViewportSize } from "../../interactive/render/layoutViewport";
import { resolveTransientCardRects } from "../../interactive/render/transientGeometry";
import { inflateWorldRect, EXIT_BUFFER_PX } from "../../interactive/render/viewportCulling";
import { createBoardViewStateStore } from "../../interactive/render/boardViewState";
import { hitTestLiteCard, type LiteCardHit } from "../../interactive/render/liteHitTest";
import { cardById as findBoardCard } from "../../interactive/board";
import BoardLiteLayer from "./BoardLiteLayer.vue";
import { useResizeGesture } from "../../composables/useResizeGesture";
import { vQioScrollbar } from "../../composables/useQioScrollbars";
import { chatObstacleFrame } from "../../interactive/chatFrameState";
import type { ResizeBox, ResizeHandle, SizeLimits } from "../../interactive/resize";
import { titlebarHeight } from "../../utils/titlebar";
import type { BoardCard as BoardCardModel, BoardGroup, BoardLink, BoardState, CardKind, Intent } from "../../interactive/types";
type BoardLinkModel = BoardLink;
import BoardCard from "./BoardCard.vue";
import BoardGroupFrame from "./BoardGroupFrame.vue";
import BoardCardAnchorLayer from "./BoardCardAnchorLayer.vue";
import BoardGroupAnchorLayer from "./BoardGroupAnchorLayer.vue";
import BoardLinkLayer from "./BoardLinkLayer.vue";
import BoardPreviewLayer from "./BoardPreviewLayer.vue";
import BoardResizeLayer from "./BoardResizeLayer.vue";

/*
  无限画布（2026-11-25）：**没有**「画布尺寸」这回事。

  旧模型用 surfaceSize 撑出一块有限内容区，再靠容器滚动查看 —— 空板向左 / 上平移
  会立刻碰到滚动边界（浏览器不接受负滚动量）。现在唯一视图状态是组件内的
  Viewport { x, y, scale }：视口自己裁切，内容层只做一次 translate + scale。
  空板与有内容的板走同一条路径，四个方向都能连续平移。

  因此这里不再有 SURFACE_W / SURFACE_H / SURFACE_PAD，也不再有「按最远卡片分配 DOM」。
*/

/** 工具栏 / 提示与卡片之间的间距（屏幕像素）。 */
const TOOLBAR_GAP = 10;
/** 卡片局部工具栏的估算高度（用于判断放在卡片上方还是下方）。 */
const TOOLBAR_H = 34;
const HINT_GAP = 8;

type GroupOp = "form" | "join" | "leave" | "dissolve" | "ordered" | "unordered" | "merge";

interface DragState {
  cardId: string;
  offsetX: number;
  offsetY: number;
  x: number;
  y: number;
  /** 当前指针在板面坐标系中的位置：组落点看它，不看卡片左上角。 */
  pointer: { x: number; y: number };
  preview: DropPreview;
  fromGroupId: string | null;
  /** 是否真的移动过（超过 3px）：纯单击只是选中，松手时不许判落点、不许成组、不许保存 */
  moved: boolean;
  /** 按下时的客户端坐标，用来判断有没有真的移动 */
  startClient: { x: number; y: number };
}

interface PanState {
  startClient: { x: number; y: number };
  /** 按下那一刻的视图快照：平移量从它算起，不累加（避免逐帧误差累积） */
  startView: Viewport;
  moved: boolean;
}

interface RectDrag {
  startClient: { x: number; y: number };
  currentClient: { x: number; y: number };
  additive: boolean;
  moved: boolean;
}

interface LinkDraft {
  fromId: string;
  point: { x: number; y: number } | null;
  targetId: string | null;
}

/**
 * 对页面的事件（契约 §2.3）：卡面文件行的「预览」交给页面挂的独立材料预览宿主。
 * 画布只负责把**当前板面身份**补全（boardId 只有画布知道），不打开任何浮层；
 * 这样聊天侧 previewBridge / store 与互动侧材料预览完全不共享状态。
 */
const emit = defineEmits<{
  (e: "material-preview", payload: { boardId: string; cardId: string; attachmentId: string | null }): void;
}>();

const store = useInteractiveStore();
const boardState = computed<BoardState | null>(() => store.board);

const surface = ref<HTMLElement | null>(null);
const viewportEl = ref<HTMLElement | null>(null);
const shell = ref<HTMLElement | null>(null);
const boardViewport = useBoardViewportSize(viewportEl);
const viewportSize = boardViewport.size;
const cachedViewportRect = boardViewport.rect;

/**
 * 查看状态：**唯一**的视图事实来源。
 *
 * `x / y` = 世界原点在视口内的 CSS 像素偏移，`scale` = 缩放。
 * 内容层按 `translate(x, y) scale(scale)` 渲染（transform-origin: 0 0），视口自己裁切；
 * 不再有容器滚动量，也不再有「内容撑多大」这回事 —— 空板同样能向四个方向连续平移。
 *
 * 平移 / 缩放只改这里：不 commit、不排保存、不进卡片撤销栈。
 */
const view = ref<Viewport>({ ...IDENTITY_VIEWPORT });
/**
 * 缩放下限：正常是 MIN_SCALE（0.25）。
 * 「查看全部」需要比 25% 更小的适配比例时，把那个比例记在这里作为**后续缩放的下限**，
 * 否则下一次 clampScale 就会把画面跳回 0.25。
 */
const minScale = ref(MIN_SCALE);

/*
  视野缓存（**显示态**，与板面内容的保存状态完全分开）。

  为什么需要：重开远坐标板面时，卡片坐标可能是 (-12000, -9000) —— 按初始视野打开
  就是一片空白，用户会以为内容丢了。这里按 boardId 记住上次的视野，重开时恢复；
  没有有效缓存时用「查看全部」初始化。

  边界：
  - 只存查看状态（x / y / scale），不进板面状态、不产生表达、不排保存；
  - 按 boardId 隔离：切板不会把 A 的视野带到 B；
  - 存本机（localStorage），读写失败一律退回「没有缓存」，绝不因此报错。
*/
const BOARD_VIEW_KEY_PREFIX = "qio-board-view:";

interface CachedBoardView {
  x: number;
  y: number;
  scale: number;
}

function boardViewKey(boardId: string): string {
  return BOARD_VIEW_KEY_PREFIX + boardId;
}

function readCachedView(boardId: string): CachedBoardView | null {
  if (!boardId) return null;
  try {
    const raw = (globalThis as { localStorage?: Storage | null }).localStorage?.getItem(boardViewKey(boardId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CachedBoardView>;
    const x = Number(parsed?.x);
    const y = Number(parsed?.y);
    const scale = Number(parsed?.scale);
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(scale) || scale <= 0) return null;
    return { x, y, scale };
  } catch {
    return null;
  }
}

function writeCachedView(boardId: string, next: Viewport): void {
  if (!boardId) return;
  try {
    (globalThis as { localStorage?: Storage | null }).localStorage?.setItem(
      boardViewKey(boardId),
      JSON.stringify({ x: next.x, y: next.y, scale: next.scale }),
    );
  } catch {
    // 存不进去也不影响本次会话：视野已经在内存里
  }
}

/** 当前板面 id（视野缓存按它隔离）。 */
const currentBoardId = computed(() => String(store.boardId ?? ""));
/** Ephemeral display state & caches are board-scoped and released on unmount. */
const boardViewState = createBoardViewStateStore(currentBoardId.value);
const pins = createInteractionPins();
const pinnedCardIdSet = shallowRef<ReadonlySet<string>>(new Set());
/**
 * R5 §10.3 稳定正式几何索引 + 手势 transient 覆盖：纯数据结构在 render/stableCardIndex.ts。
 * 正式几何只在板面状态变化时同步；拖动 / 尺寸预览 / 组缩放不触发整板同步，查询时按覆盖表校正。
 */
const stableCardIndex = createStableCardIndex({ cellSize: 512, maxCellsPerObject: 64 });
const indexedCardRects = stableCardIndex.entries;
/** 当前显示真实工具栏的卡片（选中列表最后一项）：允许保持完整交互组件，随所有者变化释放。 */
const toolbarMountIds = shallowRef<ReadonlySet<string>>(new Set());
/** R1：最近一次有效卡片按下记录，用于处理轻量卡升级后浏览器双击目标变化。 */
interface RecentCardActivation {
  boardId: string;
  cardId: string;
  pointerId: number;
  clientX: number;
  clientY: number;
  timestamp: number;
  /** 本次按下之后是否发生过真实拖动（超过移动阈值即不再承认双击）。 */
  moved: boolean;
}
const RECENT_CARD_ACTIVATION_MS = 800;
const RECENT_CARD_ACTIVATION_DISTANCE_PX = 6;
const ACTIVATION_POINTER_SAFETY_MS = 1200;
const ACTIVATION_EDIT_HANDOFF_MS = 1600;
let recentActivation: RecentCardActivation | null = null;
let activationTimer: ReturnType<typeof setTimeout> | null = null;
/** 双击升级后正在通过既有焦点握手等待组件挂载的真正编辑目标（不是编辑态本身）。 */
let activationPendingEdit: string | null = null;
const spatialIndexEpoch = ref(0);
function refreshPins(): void {
  const next = new Set(pinCardIds(pins));
  for (const id of toolbarMountIds.value) next.add(id);
  pinnedCardIdSet.value = next;
}
let imageReceipts = createImageDisplayReceiptLedger(currentBoardId.value);
const thumbnailProvider = shallowRef<ThumbnailProvider | null>(null);
/** [Phase 4A1] 与缩略图调度器同生命周期的共享原图资源池（每板一个；先建池，再建 provider）。 */
const imageResourcePool = shallowRef<BoardImageResourcePool | null>(null);
/**
 * [Phase 4A2] 板级图片清晰度代次：只在「连续缩放停止约 200ms / 窗口与 DPR 变化 / 板面重建」时递增。
 * 首次显示保持 0，不等计时器；所有卡片共享同一个板级去抖计时器与 DPR 监听，不每卡建计时器。
 */
const imageResolutionRevision = ref(0);
let imageResolutionTimer: ReturnType<typeof setTimeout> | null = null;
let dprMediaQuery: MediaQueryList | null = null;
let dprChangeListener: (() => void) | null = null;
/** 首次挂载后的板面重建 / 切板才递增 revision；首次显示保持初始 0、立即请求，不等去抖计时器。 */
let boardRenderStarted = false;
function clearImageResolutionTimer(): void {
  if (imageResolutionTimer !== null) {
    clearTimeout(imageResolutionTimer);
    imageResolutionTimer = null;
  }
}
/** 立即让所有卡片按新的显示需求重选档位（窗口 resize / DPR 变化 / 板面重建）。 */
function bumpImageResolutionRevision(): void {
  clearImageResolutionTimer();
  imageResolutionRevision.value += 1;
}
/** 板级唯一的 DPR 监听：分辨率变化 → 立即让卡片重选档位；无 matchMedia 的环境由 resize 兜底。 */
function detachDprWatcher(): void {
  const query = dprMediaQuery;
  const listener = dprChangeListener;
  dprMediaQuery = null;
  dprChangeListener = null;
  if (!query || !listener) return;
  try {
    if (typeof query.removeEventListener === "function") query.removeEventListener("change", listener);
    else if (typeof (query as unknown as { removeListener?: (cb: () => void) => void }).removeListener === "function") {
      (query as unknown as { removeListener: (cb: () => void) => void }).removeListener(listener);
    }
  } catch { /* 已失效的监听器 */ }
}
function attachDprWatcher(): void {
  detachDprWatcher();
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
  try {
    const ratio = currentDpr();
    const query = window.matchMedia("(resolution: " + ratio + "dppx)");
    const listener = () => {
      // 先重新挂上新比率的监听（DPR 可多次变化），再让板面所有卡片立即重选档位。
      attachDprWatcher();
      imageResolutionRevision.value += 1;
    };
    dprMediaQuery = query;
    dprChangeListener = listener;
    if (typeof query.addEventListener === "function") query.addEventListener("change", listener);
    else if (typeof (query as unknown as { addListener?: (cb: () => void) => void }).addListener === "function") {
      (query as unknown as { addListener: (cb: () => void) => void }).addListener(listener);
    }
  } catch {
    dprMediaQuery = null;
    dprChangeListener = null;
  }
}
/** 连续缩放期间只重置同一个板级计时器；停止约 200ms 后才递增一次 revision。 */
function scheduleImageResolutionSettle(): void {
  clearImageResolutionTimer();
  imageResolutionTimer = setTimeout(() => {
    imageResolutionTimer = null;
    imageResolutionRevision.value += 1;
  }, BOARD_ZOOM_SETTLE_MS);
}
let unsubscribePoolInvalidation: (() => void) | null = null;
/** [修复轮 R1/R4] 显式重试移除了池内墓碑时，只解除对应附件的调度器阻塞（不清全板/不刷新其它附件）。 */
let unsubscribePoolRecovery: (() => void) | null = null;
/** 资源池失效原因里这些属于终态拒绝：缩略图调度器要同步 blocked，之后 getForCard 不再发新任务。 */
const POOL_BLOCKING_INVALIDATION_REASONS: ReadonlySet<BoardImageInvalidationReason> = new Set<BoardImageInvalidationReason>([
  "deleted",
  "auth",
  "missing",
  "approval",
  "revoked",
]);
function releasePoolInvalidationSubscription(): void {
  const subscriptions = [unsubscribePoolInvalidation, unsubscribePoolRecovery];
  unsubscribePoolInvalidation = null;
  unsubscribePoolRecovery = null;
  for (const unsubscribe of subscriptions) {
    if (!unsubscribe) continue;
    try { unsubscribe(); } catch { /* 订阅方已释放 */ }
  }
}
/**
 * [修复轮 R1/R4] 池事件 → 真实缩略图调度器（按冻结契约 target 分流）：
 * - target=attachment：按原因是否终态同步 invalidateAttachment(id, {blocked})；不是终态的 relocated/changed 不阻塞；
 * - target=board|scope：整资源失效（含空池/只有缩略图/后端 resetBackend 广播）。attachmentId 为空串也必须处理，
 *   调用 real provider.resetBoardResources(target) 完整重置当前范围（板 id 不变、generation 递增并清旧缓存/阻塞）。
 */
function onBoardImagePoolInvalidated(event: BoardImagePoolInvalidatedEvent): void {
  if (!event || typeof event !== "object") return;
  if (event.target === "board" || event.target === "scope") {
    try { thumbnailProvider.value?.resetBoardResources(event.target); } catch { /* provider 已释放：不再触碰旧调度器 */ }
    return;
  }
  const attachmentId = typeof event.attachmentId === "string" ? event.attachmentId.trim() : "";
  if (!attachmentId) return;
  try {
    thumbnailProvider.value?.invalidateAttachment(attachmentId, { blocked: POOL_BLOCKING_INVALIDATION_REASONS.has(event.reason) });
  } catch { /* provider 已释放：池的失效通知不再触碰旧调度器 */ }
}
/** [修复轮 R1] 仅 retryAttachment(id) 实际移除墓碑后的显式恢复：只清该附件在调度器的阻塞，不刷新全体。 */
function onBoardImagePoolRecovered(event: BoardImagePoolRecoveredEvent): void {
  const attachmentId = typeof event?.attachmentId === "string" ? event.attachmentId.trim() : "";
  if (!attachmentId) return;
  try {
    thumbnailProvider.value?.clearBlockedAttachment(attachmentId);
  } catch { /* provider 已释放：不再触碰旧调度器 */ }
}
/** 调度器取源桥：lite 缩略图从共享资源池借完整原图短租约；refresh 先清池里的终态阻塞再取。 */
function acquirePoolSourceForThumbnail(pool: BoardImageResourcePool, request: ThumbnailSourceRequest): Promise<BoardImageLease> {
  if (request.refresh) {
    try { pool.retryAttachment(request.attachmentId); } catch { /* 池已释放：交由 acquire 报错 */ }
  }
  // [Phase 4A2] lite 取源同样走按需预览：把 provider 选出的目标档位 / 板面显示高度 / 原图真实尺寸透传给池；
  // 旧调用没有这些字段时不带（保持 A1 请求形状）。池负责 pending/unavailable/终态拒绝的回退与阻塞语义。
  const raw = request as ThumbnailSourceRequest & {
    displayWidthCss?: number; displayHeightCss?: number; dpr?: number; originalWidth?: number; originalHeight?: number;
  };
  // provider 的取源请求只带展示身份；尺寸由本板当前渲染的同附件卡片（同一缩放比例）补齐。
  const card = liveCards.value.find((item) => cardAttachmentId(item.meta, item.kind) === request.attachmentId) ?? null;
  const cardDisplay = readImageDisplay((card?.meta ?? null) as Record<string, unknown> | null);
  const extra: Record<string, unknown> = { allowPreview: true };
  if (card) {
    extra.displayWidthCss = card.w * scaleSafe.value;
    extra.displayHeightCss = card.h * scaleSafe.value;
    extra.dpr = currentDpr();
    if (cardDisplay) { extra.originalWidth = cardDisplay.width; extra.originalHeight = cardDisplay.height; }
  }
  if (typeof raw.displayWidthCss === "number" && Number.isFinite(raw.displayWidthCss) && raw.displayWidthCss > 0) extra.displayWidthCss = raw.displayWidthCss;
  if (typeof raw.displayHeightCss === "number" && Number.isFinite(raw.displayHeightCss) && raw.displayHeightCss > 0) extra.displayHeightCss = raw.displayHeightCss;
  if (typeof raw.dpr === "number" && Number.isFinite(raw.dpr) && raw.dpr > 0) extra.dpr = raw.dpr;
  if (typeof raw.originalWidth === "number" && Number.isFinite(raw.originalWidth) && raw.originalWidth > 0) extra.originalWidth = raw.originalWidth;
  if (typeof raw.originalHeight === "number" && Number.isFinite(raw.originalHeight) && raw.originalHeight > 0) extra.originalHeight = raw.originalHeight;
  if (request.tier) extra.preferredTier = request.tier;
  return pool.acquire({
    identity: { boardId: request.boardId, attachmentId: request.attachmentId },
    purpose: "lite",
    priority: request.priority,
    signal: request.signal,
    // [修复轮 R2] 调度器的实际上限透传给池：lite 消费者同样按自己的字节上限拒绝/不保留。
    sizeLimitBytes: request.sizeLimitBytes,
    ...(extra as object),
  });
}
function resetBoardScopedRenderResources(boardId: string): void {
  wheelZoomQueue.flush();
  wheelZoomQueue.cancel();
  // [Phase 4A2] 切板 / 重建：取消板级清晰度去抖与旧 DPR 监听；旧代次请求结果由各卡与池的旧代次/卸载清理隔离。
  clearImageResolutionTimer();
  detachDprWatcher();
  if (boardRenderStarted) imageResolutionRevision.value += 1;
  // [Phase 4A1] 先退订旧池的失效监听；旧 provider 先于旧池释放（provider 归还全部租约/任务后池再收口）。
  releasePoolInvalidationSubscription();
  const oldProvider = thumbnailProvider.value;
  const oldPool = imageResourcePool.value;
  thumbnailProvider.value = null;
  imageResourcePool.value = null;
  try { oldProvider?.dispose(); } catch { /* provider disposed best effort */ }
  try { oldPool?.dispose(); } catch { /* pool disposed best effort */ }
  imageReceipts = createImageDisplayReceiptLedger(boardId);
  if (activationTimer) { clearTimeout(activationTimer); activationTimer = null; }
  recentActivation = null;
  activationPendingEdit = null;
  pins.activation.clear(); pins.editing.clear(); pins.dragging.clear(); pins.resizing.clear(); pins.composing.clear();
  pins.menuOwners.clear(); pins.pendingFocus.clear(); pins.activePreview.clear(); pins.connecting.clear(); pins.conflict.clear();
  toolbarMountIds.value = toolbarOwnerId.value ? new Set([toolbarOwnerId.value]) : new Set();
  pinnedCardIdSet.value = new Set(toolbarMountIds.value);
  boardViewState.setBoard(boardId);
  if (boardId) {
    let pool: BoardImageResourcePool | null = null;
    try { pool = createBoardImageResourcePool({ boardId }); } catch { pool = null; }
    imageResourcePool.value = pool;
    if (pool) {
      try {
        unsubscribePoolInvalidation = pool.subscribeInvalidated(onBoardImagePoolInvalidated);
      } catch { unsubscribePoolInvalidation = null; }
      try {
        unsubscribePoolRecovery = pool.subscribeRecovered(onBoardImagePoolRecovered);
      } catch { unsubscribePoolRecovery = null; }
    }
    try {
      // 池创建失败时退回既有 fetchBytes 路径（不共享、不假装走池）；正常每板都走共享资源池。
      thumbnailProvider.value = pool
        ? createThumbnailProvider({ boardId, acquireSource: (request) => acquirePoolSourceForThumbnail(pool as BoardImageResourcePool, request) })
        : createThumbnailProvider({ boardId });
    } catch { thumbnailProvider.value = null; }
  }
}
function updateInteractionPin(kind: Parameters<typeof setInteractionPin>[1], cardId: string, active: boolean): void {
  setInteractionPin(pins, kind, cardId, active);
  refreshPins();
}
function onCardInteraction(cardId: string, kind: Parameters<typeof setInteractionPin>[1], active: boolean): void {
  updateInteractionPin(kind, cardId, active);
  if (kind === "editing") {
    // 真实编辑开始：短期激活保护交给 editing pin，连续双击资格也不再有意义（拖动同样会结束它）。
    if (active) {
      releaseActivation(cardId);
      if (recentActivation?.cardId === cardId) recentActivation = null;
    } else if (pins.pendingFocus.has(cardId)) {
      // 真实编辑结束 / 取消：清掉可能残留的焦点等待。
      updateInteractionPin("pendingFocus", cardId, false);
    }
  }
}
function forgetCardRenderState(cardId: string): void {
  if (recentActivation?.cardId === cardId) recentActivation = null;
  if (activationPendingEdit === cardId) {
    activationPendingEdit = null;
    clearSharedCardFocus(store);
  }
  if (pins.activation.has(cardId)) {
    clearActivationTimer();
    setInteractionPin(pins, "activation", cardId, false);
  }
  if (toolbarMountIds.value.has(cardId)) {
    const next = new Set(toolbarMountIds.value);
    next.delete(cardId);
    toolbarMountIds.value = next;
  }
  removeInteractionPinCard(pins, cardId); refreshPins();
  imageReceipts.forgetCard(cardId);
  boardViewState.forgetCard(cardId);
  try { thumbnailProvider.value?.cancelCard(cardId); } catch { /* ignore */ }
}

const dragging = ref<DragState | null>(null);
/**
 * 尺寸拖动中的本地预览（只用于显示：跟手、无过渡动画）。
 * 拖动期间**不写板面状态**，松手才 commit 一次（任务书 §3.7）。
 */
const resizing = ref<{ cardId: string; box: ResizeBox } | null>(null);
/** 尺寸手势起点的显示槽位与可用范围（按下那一刻取快照，拖动期间必须稳定） */
const resizeStartBox = ref<ResizeBox>({ x: 0, y: 0, w: 0, h: 0 });
const resizeLimits = ref<SizeLimits>({ minW: 1, minH: 1, maxW: 1, maxH: 1 });
/** 本次尺寸手势作用于哪张卡（useResizeGesture 只认 box，不认 id） */
let resizeTargetId: string | null = null;
const panning = ref<PanState | null>(null);
const rectSelect = ref<RectDrag | null>(null);
const linkDraft = ref<LinkDraft | null>(null);
const spaceDown = ref(false);
const editingLinkId = ref<string | null>(null);
const linkEditorOpen = ref(false);
const linkEditorPos = ref<{ x: number; y: number } | null>(null);
const linkMeaning = ref("");
const linkDirection = ref(false);
/**
 * #10：本次会话里**新建**的关系 id。关系编辑框据此提供「撤销这条新连线」，
 * 撤销按连线身份（id）删除，只撤这一条；普通关闭不动板面状态（新线保留）。
 */
const newLinkIds = ref<string[]>([]);
/** #11：最近一次真正失败的建链尝试；重试绑定这次操作，先查重再建，绝不重复建同一条线。 */
let lastLinkAttempt: { fromId: string; targetId: string } | null = null;
/** 指针悬停的组（纯显示）：只让该组的已有锚点从圆点变短条。 */
const hoveredGroupId = ref<string | null>(null);
/** 指针悬停的卡片（纯显示）：只让该卡已有的锚点从圆点变短条。 */
const hoveredCardId = ref<string | null>(null);
const notice = ref("");
/*
  #11：画布提示分级。
  - 成功 / 一般提示自动消失（约 4 秒）；
  - 失败提示不自动消失：就地可关闭、可重试；重试绑定**原操作**（例如原这次建链），
    重试前先查关系是否已存在，绝不重复创建同一条线。
*/
const noticeTone = ref<"info" | "success" | "error">("info");
const noticeRetry = ref<{ label: string; run: () => void } | null>(null);
const NOTICE_AUTO_DISMISS_MS = 4000;
let noticeTimer: ReturnType<typeof setTimeout> | null = null;

function clearNotice(): void {
  if (noticeTimer) {
    clearTimeout(noticeTimer);
    noticeTimer = null;
  }
  notice.value = "";
  noticeTone.value = "info";
  noticeRetry.value = null;
}

function showNotice(
  text: string,
  options: { tone?: "info" | "success" | "error"; retry?: { label: string; run: () => void } | null } = {},
): void {
  noticeTone.value = options.tone ?? "info";
  noticeRetry.value = options.retry ?? null;
  notice.value = text;
  if (noticeTimer) {
    clearTimeout(noticeTimer);
    noticeTimer = null;
  }
  if (noticeTone.value !== "error") {
    noticeTimer = setTimeout(() => {
      noticeTimer = null;
      notice.value = "";
      noticeTone.value = "info";
      noticeRetry.value = null;
    }, NOTICE_AUTO_DISMISS_MS);
  }
}

function runNoticeRetry(): void {
  const retry = noticeRetry.value;
  clearNotice();
  retry?.run();
}

// 直接写 notice.value 的既有代码同样享受「成功自动消失」：错误提示（noticeTone=error）保留。
watch(notice, (value) => {
  if (!value) return;
  if (noticeTimer) {
    clearTimeout(noticeTimer);
    noticeTimer = null;
  }
  if (noticeTone.value === "error") return;
  noticeTimer = setTimeout(() => {
    noticeTimer = null;
    if (noticeTone.value === "error") return;
    notice.value = "";
    noticeRetry.value = null;
  }, NOTICE_AUTO_DISMISS_MS);
});

/**
 * 拖线目标按**端点类型**拆开：卡片给卡片高亮 / 「连接到卡片」，
 * 组给组框高亮 / 「连接到组」。这里只读 linkDraft.targetId，
 * 不把组里的卡片目标升级成组，也不反过来降级。
 */
const linkTarget = computed(() => {
  const raw = linkDraft.value?.targetId ?? "";
  const parsed = parseEndpoint(raw);
  if (!parsed.ok) return { kind: null as "card" | "group" | null, cardId: null as string | null, groupId: null as string | null };
  if (parsed.endpoint.kind === "group") {
    return { kind: "group" as const, cardId: null, groupId: parsed.endpoint.id };
  }
  return { kind: "card" as const, cardId: parsed.endpoint.id, groupId: null };
});
/**
 * 板面操作提示**不常驻**（2026-10-14 修）。
 *
 * 原来 `.view-hint` 是无条件渲染的：一进板面就永远占着顶部一行，与互动空间既有规则冲突 ——
 * 互动页的既有规则是「快捷键说明只留一处（帮助入口里），面板里不再常驻小字」。
 * 现在只在本机**还没用过**这三个查看手势时显示一条，用过一次就永久收起；
 * 完整说明同时留在帮助入口里（板面手势一节）。
 *
 * 读写沿用项目既有的防御式 localStorage 范式（interactive/drafts.ts / chatFrameState.ts）：
 * 隐私模式或企业策略下连读属性都可能抛异常，抛了就退回「本次会话内存」。
 */
const BOARD_HINT_KEY = "qio-board-hint-seen";
const hintSeen = ref(readBoardHintSeen());

function readBoardHintSeen(): boolean {
  try {
    return (globalThis as { localStorage?: Storage | null }).localStorage?.getItem(BOARD_HINT_KEY) === "1";
  } catch {
    return false;
  }
}

/** 手势结束时调用（不是开始时）：避免收起提示造成的高度变化发生在拖动过程中。 */
function markBoardHintSeen(): void {
  if (hintSeen.value) return;
  hintSeen.value = true;
  try {
    (globalThis as { localStorage?: Storage | null }).localStorage?.setItem(BOARD_HINT_KEY, "1");
  } catch {
    // 存不进去也不影响：内存里已经记住，本次会话不再显示
  }
}

const highlightId = ref<string | null>(null);
const locatedIntentId = ref<string | null>(null);
/**
 * 工具栏的浮层位置：left / top 是**相对工具栏宿主（.card-toolbar-host）定位原点**的屏幕像素。
 * visible = 「所属卡片 ∩ 板面可视区」且「工具栏屏幕外框 ∩ 板面可视区」都相交
 * （严格相交；两者缺一才隐藏，部分相交照常显示）。
 * 它只决定显隐：位置公式不受影响，任何视口边缘都不改变相对位置。
 */
const overlay = ref({ left: 0, top: 0, visible: false });
/**
 * 当前所有者是否已经完成过一次测量。
 * 未完成时先不显示：否则切换所有者的那一帧会用**上一位所有者**的位置闪一下
 * （用户报告的「偏移」里最刺眼的一种）。测量完成后立刻置真。
 */
const overlaySettled = ref(false);
let highlightTimer: ReturnType<typeof setTimeout> | null = null;
let locatedTimer: ReturnType<typeof setTimeout> | null = null;

/**
 * 手势是固定的（契约 §10.7），画布不再有「指针模式」：
 * 不按空格拖空白＝平移；空格＋拖空白＝框选；从连接点拖线＝建立关系。
 * 以前工具栏的常驻模式会改变同一个手势的含义（选了「框选」后不按空格也框选），已移除。
 */

/** 仍在等待的意图：它们的虚线预览要一直画在真实板面上（未确定 ≠ 已确定结论）。 */
const OPEN_INTENT_STATUSES = ["pending", "needs_update", "waiting_dependency", "waiting_confirm", "running"];

/**
 * F02（Lead 集成修复）：新链意图视图已经由 IntentLayer 画在板面坐标系里时，
 * 旧链 BoardPreviewLayer 不得再把同一条意图画一份虚线预览 ——
 * 否则同一意图同时出现两套卡 / 两套操作面，用户会看到重复对象并可能在两边各点一次。
 * 新链没有对应视图时（纯旧链兼容记录）仍按原行为画预览。
 */
const newChainIntentIds = computed(() => new Set(store.intentViews.map((view) => String(view.intent_id))));

const previewIntents = computed<Intent[]>(() =>
  store.intents.filter(
    (item) =>
      OPEN_INTENT_STATUSES.includes(item.status) &&
      item.preview &&
      !newChainIntentIds.value.has(String(item.id)),
  ),
);

const liveCards = computed(() => (boardState.value?.cards ?? []).filter((card) => !card.deleted));
const groups = computed(() => boardState.value?.groups ?? []);
const links = computed(() => boardState.value?.links ?? []);
const selection = computed(() => boardState.value?.selection ?? []);
/**
 * 稳定对象索引（R5 §10.4）：liveCards 只在正式板面状态变化时重建；平移 / 缩放 / 拖动 / 悬停
 * 只读取本索引，不再每帧 new Map(liveCards.map(...))。BoardCard 对象在提交前不会改变
 * （拖动只改 transient 显示覆盖表），所以这张表就是「正式几何」对应的对象表。
 */
const liveCardById = computed(() => {
  const index = new Map<string, BoardCardModel>();
  for (const card of liveCards.value) index.set(card.id, card);
  return index;
});
const liveLinkById = computed(() => {
  const index = new Map<string, BoardLinkModel>();
  for (const link of links.value) index.set(link.id, link);
  return index;
});
/** 正式卡片在 liveCards 里的顺序（稳定；只有板面状态变化才重建）。 */
const liveCardOrder = computed(() => {
  const order = new Map<string, number>();
  let index = 0;
  for (const card of liveCards.value) order.set(card.id, index++);
  return order;
});

// --- Phase 2 集成状态（全部是显示态 / 临时手势，不写板面、不进材料范围） -----

/** 组收起：纯显示状态，只决定「组内成员卡片是否还单独画」。 */
const collapsedGroupIds = ref<string[]>([]);
const collapsedGroupSet = computed(() => new Set(collapsedGroupIds.value));
/** 收起组的成员：只隐藏卡片本体，仍是正式状态与全部连线的真实端点。 */
const hiddenMemberIds = computed(() => {
  const hidden = new Set<string>();
  for (const group of groups.value) {
    if (!collapsedGroupSet.value.has(group.id)) continue;
    for (const cardId of group.members) hidden.add(cardId);
  }
  return hidden;
});
/** 业务逻辑集合（非裁剪）：收起的组只留组框概览。 */
const renderedCards = computed(() => liveCards.value.filter((card) => !hiddenMemberIds.value.has(card.id)));
/** O(1) 候选解析：只在卡片集合变化时重建，pointermove 不扫描整板。 */
const renderedCardIndex = computed(() => new Map(renderedCards.value.map((card) => [card.id, card] as const)));

/** 当前可见（真正画在板面上）的选择：#43 删除快捷键与 #58 删除都只作用于它们。 */
const visibleSelectedIds = computed(() => {
  const ids = new Set(renderedCards.value.map((card) => card.id));
  return selection.value.filter((cardId) => ids.has(cardId));
});

/** 参与范围（§5.1 participation 是唯一事实源）：给连线层与卡片参与控件。 */
const includedCardIds = computed(() =>
  liveCards.value.filter((card) => participationOf(card) === "included").map((card) => card.id),
);

interface GroupDragState {
  groupId: string;
  delta: { x: number; y: number };
  moved: boolean;
  startClient: { x: number; y: number };
}
/** 组标题拖动整组：只预演（显示坐标），松手才一次提交。 */
const groupDrag = ref<GroupDragState | null>(null);

type GroupResizeEdge = "e" | "s" | "se";

interface GroupResizePreview {
  slots: Record<string, V2Rect>;
  frame: V2Rect;
  issues: string[];
}
interface GroupResizeState {
  groupId: string;
  edge: GroupResizeEdge;
  moved: boolean;
  preview: GroupResizePreview | null;
}
/** 组框缩放：成员槽位由 A 的 planGroupResize 算，拖动中只预演，松手一次提交。 */
const groupResize = ref<GroupResizeState | null>(null);

function groupRect(group: BoardGroup): V2Rect {
  return { x: group.x, y: group.y, w: group.w, h: group.h };
}

/**
 * 收起 / 展开一个组。
 *
 * #59：收起偏好按板面保存（group.collapsed 是纯显示状态，成员与提交范围不变），刷新后恢复；
 * #58：收起后成员卡片不可见，选择里必须同步剔除它们（删除 / 工具栏 / 提交都不再作用于不可见成员）。
 */
function onGroupToggleCollapse(groupId: string, collapsed: boolean): void {
  const next = new Set(collapsedGroupSet.value);
  if (collapsed) next.add(groupId);
  else next.delete(groupId);
  collapsedGroupIds.value = [...next];
  const current = boardState.value;
  if (current) {
    const hidden = new Set<string>();
    if (collapsed) {
      const group = current.groups.find((item) => item.id === groupId && !item.deleted);
      for (const cardId of group?.members ?? []) hidden.add(cardId);
    }
    const visibleSelection = current.selection.filter((cardId) => !hidden.has(cardId));
    let committed = setGroupCollapsed(current, groupId, collapsed);
    if (visibleSelection.length !== current.selection.length) {
      committed = setSelection(committed, visibleSelection);
    }
    commit(committed, collapsed ? "收起组（显示状态）" : "展开组（显示状态）");
  }
  notice.value = collapsed ? "已收起这个组：只显示组框概览，成员没有变化。" : "已展开这个组。";
}

function isGroupCollapsed(groupId: string): boolean {
  return collapsedGroupSet.value.has(groupId);
}

/*
  #59：刷新 / 撤销重做 / 换板后，以板面状态里的 group.collapsed 为准恢复收起显示
  （只同步显示态；不写回板面、不触发保存）。
*/
watch(boardState, (next) => {
  if (!next) return;
  const persisted = next.groups
    .filter((group) => !group.deleted && Boolean(group.collapsed))
    .map((group) => group.id);
  if (persisted.length === collapsedGroupIds.value.length && persisted.every((id) => collapsedGroupSet.value.has(id))) {
    return;
  }
  collapsedGroupIds.value = persisted;
}, { immediate: true });

/** 传给连线层：收起组的成员的对外连线汇聚到组边缘（真实端点身份不变）。 */
const foldedGroupIds = computed(() =>
  [...collapsedGroupSet.value].filter((id) => groups.value.some((group) => group.id === id && !group.deleted)),
);

/** 组拖动 / 缩放的临时状态在切换手势时一次清掉（与既有手势同一条规则）。 */
function releaseGroupGestures(): void {
  groupDrag.value = null;
  groupResize.value = null;
}

// --- 显示帧：A 的 geometry.resolveDisplayFrames 是唯一来源 --------------------
//
// 拖动卡片 / 整组时，卡片、组框、连线、命中测试读**同一份**显示帧（契约 §11.10）：
// 拖动中线与组框实时跟随，松手前板面状态一个字段都不改。

/**
 * 卡片 → 所属组 id 的映射（卡片模板、端点与几何共用这一份）。
 *
 * 口径必须与 `interactive/board.ts::groupOfCard()` 完全一致：
 * 按板面组顺序找**第一个未删除**且成员包含该卡的组；重复成员（G1 之外的数据）
 * 保留首次有效关系，已删除组整体跳过。以前是「遍历所有组、最后一次写入覆盖」，
 * 重复成员会指向最后一个组（甚至是已删除组），与 groupOfCard 的语义相反。
 */
const groupIdByCard = computed(() => {
  const map = new Map<string, string>();
  for (const group of groups.value) {
    if (group.deleted) continue;
    for (const cardId of group.members) {
      if (!map.has(cardId)) map.set(cardId, group.id);
    }
  }
  return map;
});

/**
 * 手势临时几何覆盖表（R5 §10.3 静态/手势分离）：只有「这一帧真的被手势移动 / 缩放」的对象才写进本表，
 * 其余卡片一律读正式几何。没有手势时返回同一个空表，不分配对象。
 *
 * 覆盖语义与原先整板 resolveDisplayFrames 逐项一致，只是从 O(全部卡片 × 每帧) 缩到 O(受影响卡片 × 每帧)：
 * - 单卡拖动：只覆盖被拖的那一张；整组拖动：只覆盖该组实际成员（组框仍由 displayGroups 从成员派生）；
 * - 组缩放预览：只覆盖 preview.slots 里的成员槽位；
 * - 单卡尺寸预览：只覆盖 resizing.cardId，且优先级最高（size > group slot > drag）。
 */
const transientCardRects = computed<ReadonlyMap<string, LayoutRect>>(() =>
  // 纯函数在 render/transientGeometry.ts：单卡拖动只覆盖该卡、组拖动只覆盖成员、预览只覆盖槽位；无手势返回同一空表。
  resolveTransientCardRects({
    drag: dragging.value,
    resize: resizing.value,
    groupDrag: groupDrag.value,
    groupResize: groupResize.value,
    findCard: (id) => liveCardById.value.get(id),
    membersOfGroup: (groupId) => {
      const group = groups.value.find((item) => item.id === groupId && !item.deleted);
      if (!group) return [];
      const groupOf = groupIdByCard.value;
      const byId = liveCardById.value;
      const members: BoardCardModel[] = [];
      for (const memberId of group.members) {
        if (groupOf.get(memberId) !== groupId) continue;
        const card = byId.get(memberId);
        if (card) members.push(card);
      }
      return members;
    },
  }),
);

// --- 显示几何：正式矩形是唯一权威（F1；展开不再产生临时槽位） ---------------

/** 窗口尺寸变化后重新读一次容器尺寸（clientWidth 不是响应式的） */
const stageTick = ref(0);
function onWindowResize(): void {
  stageTick.value += 1;
  boardViewport.refresh();
  // [Phase 4A2] 窗口尺寸变化会改变各卡的显示盒 → 立即让板面卡片重选预览档位（单次 revision，不每卡监听）。
  imageResolutionRevision.value += 1;
  // 窗口尺寸变化会改变可视区与宿主几何：重新测量一次
  requestPlacement();
}

/**
 * 板面可视范围（**板面坐标**）：容器像素尺寸 ÷ 缩放。
 * 这是「可用区域」的兜底口径：量不到屏幕几何时退回到它 + 原点 0。
 */
const stageSize = computed(() => {
  void stageTick.value;
  const scale = scaleSafe.value;
  const size = containerSize();
  return { w: size.w / scale, h: size.h / scale };
});

/**
 * 缩放的安全值：非有限 / 非正一律按 1。
 *
 * 注意**不夹到 MIN_SCALE**：「查看全部」可能把比例压到 25% 以下，
 * 投影 / 逆投影 / 点阵 / 后续滚轮必须读同一个比例，否则画面与命中会错位。
 */
const scaleSafe = computed(() => safeScale(view.value.scale));

/** 屏幕矩形（左上 + 右下）。 */
interface ScreenBox {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

function overlapsBox(a: ScreenBox, b: ScreenBox): boolean {
  return a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
}

/**
 * 从可用区里扣掉一块浮层：取「剩下四块里面积最大的一块」。
 * 宁可把可用区算小（保守），也不让展开卡压在浮层上 —— 这才是「可用区域」该有的口径。
 */
function cutOutScreenBox(box: ScreenBox, obstacle: ScreenBox): ScreenBox {
  if (!overlapsBox(box, obstacle)) return box;
  const candidates: ScreenBox[] = [
    { ...box, bottom: Math.min(box.bottom, obstacle.top) },
    { ...box, top: Math.max(box.top, obstacle.bottom) },
    { ...box, right: Math.min(box.right, obstacle.left) },
    { ...box, left: Math.max(box.left, obstacle.right) },
  ].filter((item) => item.right - item.left > 1 && item.bottom - item.top > 1);
  if (!candidates.length) return box;
  let best = candidates[0];
  let bestArea = -1;
  for (const item of candidates) {
    const area = (item.right - item.left) * (item.bottom - item.top);
    if (area > bestArea) {
      bestArea = area;
      best = item;
    }
  }
  return best;
}

/** 一个浮层元素的屏幕矩形；不存在 / 零尺寸 / 量不到时 null（不产生假的扣减）。 */
function overlayScreenBox(selector: string): ScreenBox | null {
  if (typeof document === "undefined" || typeof document.querySelector !== "function") return null;
  const element = document.querySelector<HTMLElement>(selector);
  if (!element || typeof element.getBoundingClientRect !== "function") return null;
  const rect = element.getBoundingClientRect();
  if (!(rect.width > 0 && rect.height > 0)) return null;
  return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom };
}

/**
 * **实际可用屏幕区域**：容器可视矩形扣掉自绘标题栏、底部工具栏、审批浮层与对话窗口。
 *
 * 与 boardRegion（板面坐标版本）共用这一份扣减顺序：展开阅读、定位、添加菜单看到的
 * 是同一块「用户真的能看到 / 点到」的区域，不会各自算一套。量不到容器几何时返回 null
 * （jsdom / 未挂载），调用方回落到既有口径。
 */
function usableScreenBox(): ScreenBox | null {
  const box = viewportScreenBox();
  if (!box) return null;
  let work: ScreenBox = { ...box };
  // 0.2.3 自绘标题栏：它压在视口顶部时扣掉它那一行（视口本来就在标题栏之下时是空操作）
  const titlebar = Math.max(0, titlebarHeight());
  if (titlebar > 0) {
    work = cutOutScreenBox(work, { left: 0, top: 0, right: work.right, bottom: titlebar });
  }
  // 底部工具栏与审批浮层：按自己的真实矩形扣
  for (const selector of ['[data-im="board-toolbar"]', '[data-im="impact-dialog"]']) {
    const obstacle = overlayScreenBox(selector);
    if (obstacle) work = cutOutScreenBox(work, obstacle);
  }
  // 对话窗口：IRL-D / A 发布的真实显示框（收起时 chatObstacleFrame 返回 null = 不避让）
  const chat = chatObstacleFrame();
  if (chat && chat.w > 0 && chat.h > 0) {
    work = cutOutScreenBox(work, { left: chat.x, top: chat.y, right: chat.x + chat.w, bottom: chat.y + chat.h });
  }
  return work;
}

/**
 * 板面**可用区域**（板面坐标）：当前视野再扣掉自绘标题栏、底部工具栏、
 * 对话窗口（chatObstacleFrame）与审批浮层。
 *
 * 为什么必须扣：只按「容器宽高 + 世界原点」算，展开卡会盖住底部工具栏 / 对话窗口，
 * 用户既读不到展开的内容，也点不到被压住的按钮（任务书 §7.4）。
 * X 轴与 Y 轴都要扣：工具栏吃的是高度、对话窗口两轴都吃。
 *
 * 无限画布下换算只有一步：可用区左上角相对视口原点的屏幕偏移 ÷ 缩放，
 * 再加上「视口左上角对应的板面点」（= −view.x / scale）。没有滚动量可减。
 */
const boardRegion = computed<{ origin: { x: number; y: number }; size: { w: number; h: number } }>(() => {
  void stageTick.value;
  const scale = safeScale(view.value.scale);
  const box = viewportScreenBox();
  const usable = usableScreenBox();
  if (!box || !usable) {
    // 量不到屏幕几何（jsdom / 还没挂载）：保持既有口径 —— 只用容器宽高，原点在板面原点
    return { origin: { x: 0, y: 0 }, size: stageSize.value };
  }
  const work: ScreenBox = usable;
  const insetLeft = Math.max(0, work.left - box.left);
  const insetTop = Math.max(0, work.top - box.top);
  return {
    origin: {
      x: -finiteNumber(view.value.x) / scale + insetLeft / scale,
      y: -finiteNumber(view.value.y) / scale + insetTop / scale,
    },
    size: {
      w: Math.max(0, work.right - work.left) / scale,
      h: Math.max(0, work.bottom - work.top) / scale,
    },
  };
});

/** 画布视口在屏幕上的矩形（含滚动量）；量不到时 null。 */
function viewportScreenBox(): ScreenBox | null {
  const cached = cachedViewportRect.value;
  if (cached.width > 0 && cached.height > 0) return { left: cached.left, top: cached.top, right: cached.left + cached.width, bottom: cached.top + cached.height };
  const element = viewportEl.value;
  if (!element || typeof element.getBoundingClientRect !== "function") return null;
  const rect = element.getBoundingClientRect();
  if (!(rect.width > 0 && rect.height > 0)) return null;
  return { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom };
}

/**
 * 把可用区域发布给别的组件（底部「添加」菜单要按它算新卡落点）。
 * 只发布显示态，不进板面状态；画布卸载时清空，别的组件据此回落到既有兜底行为。
 */
watch(
  boardRegion,
  (region) => {
    publishBoardArea({ x: region.origin.x, y: region.origin.y, w: region.size.w, h: region.size.h });
  },
  { immediate: true },
);

/**
 * 把画布缩放发布给提交路径（F6 冻结视图的 view.scale）。
 *
 * 与上面那块**同一个模式**：只读显示态，不进板面状态、不产生表达、不排保存；
 * 画布没挂载时提交侧如实拿 null，绝不编造一个 scale。缩放只是查看方式，不构成新意图。
 */
watch(scaleSafe, (scale) => publishBoardScale(scale), { immediate: true });
// [Phase 4A2] 板级集中缩放稳定：连续 wheel / 缩放只重置同一个计时器，停止约 200ms 后才递增 revision；
// 首次挂载（immediate watch 之前）不安排计时器，初始 revision 0 立即请求。
watch(
  scaleSafe,
  () => {
    if (!boardRenderStarted) return;
    scheduleImageResolutionSettle();
  },
);

/**
 * 某张卡这一帧画在哪：**正式矩形就是唯一权威**（F1，恒等映射）。
 *
 * 展开阅读只切卡内内容（BoardCard 的 reading 态），不改任何卡片的外框；
 * 缩放 / 平移 / 窗口变化 / 浮层开合都不参与这里的计算。
 */
function slotOf(card: BoardCardModel): LayoutRect {
  return cardRect(card);
}

/**
 * 卡片、组框、连线、尺寸把手**共用**的这一帧显示矩形。
 * 优先级：拖动中的实时坐标 > 尺寸拖动预览（已过几何约束） > 正式矩形。
 *
 * 这里**没有**第三套位置：展开不产生任何临时外框（F1）。
 */
function displayRect(card: BoardCardModel): LayoutRect {
  // 手势覆盖（单卡尺寸预览 > 组缩放预览 > 拖动）命中时直接返回；否则复用正式矩形对象，零分配。
  return transientCardRects.value.get(card.id) ?? slotOf(card);
}
/**
 * 命中测试用的显示矩形：折叠卡只画一条标题行（高 60，与 overlayCardFrames / BoardCard 折叠外观一致），
 * 不能拿折叠前的整卡高度当可点击区域，否则折叠卡下方的空白会被误判为卡片。
 */
function hitRectOf(card: BoardCardModel): LayoutRect {
  const rect = displayRect(card);
  if (!card.folded) return rect;
  const h = Math.min(60, rect.h);
  return h === rect.h ? rect : { ...rect, h };
}
/**
 * 稳定正式几何（R5 §10.3）：只随正式板面状态（卡片 / 成员显隐）变化，拖动 / 尺寸预览不触发重算，
 * 是空间索引的唯一同步来源。手势中的显示矩形由 planCardCandidates 用 transient 覆盖补齐。
 */
const stableCardRects = computed(() => renderedCards.value.map((card) => ({ id: card.id, rect: cardRect(card) })));
const renderGroups = computed(() => displayGroups.value.map((group) => ({ id: group.id, rect: { x: group.x, y: group.y, w: group.w, h: group.h } })));
const pinnedIds = pinnedCardIdSet;

/** 交给 BoardCard 的卡片对象：只把渲染坐标换成显示矩形，其余字段与正式状态一致 */
function renderCard(card: BoardCardModel): BoardCardModel {
  const rect = displayRect(card);
  if (rect.x === card.x && rect.y === card.y && rect.w === card.w && rect.h === card.h) return card;
  return { ...card, x: rect.x, y: rect.y, w: rect.w, h: rect.h };
}

const selectedGroupIds = computed(() => {
  const current = boardState.value;
  if (!current) return [] as string[];
  const ids = new Set<string>();
  for (const cardId of current.selection) {
    const group = groupOfCard(current, cardId);
    if (group) ids.add(group.id);
  }
  return [...ids];
});

function cardSummary(card: BoardCardModel | null | undefined): string {
  if (!card) return "（卡片）";
  const text = (card.content || String(card.meta?.name ?? card.meta?.title ?? "")).trim();
  if (!text) return CARD_KIND_LABELS[card.kind];
  return text.length > 14 ? text.slice(0, 14) + "…" : text;
}

/** 卡片所属组 id：拖动 / 端点 / 几何都读这一份已建好的映射，不再逐卡扫描 groups。 */
function groupIdOf(cardId: string): string | null {
  return groupIdByCard.value.get(cardId) ?? null;
}

function displayX(card: BoardCardModel): number {
  return displayRect(card).x;
}

function displayY(card: BoardCardModel): number {
  return displayRect(card).y;
}

/**
 * **显示用**卡片列表：位置按拖动中的实时坐标替换。
 *
 * 为什么需要：板面状态在松手前不变（只预演），所以 store 里的坐标是静止的。
 * 卡片自己用 displayX/displayY 拿到了实时坐标，但**关系线与组框**是另外的图层，
 * 它们只拿到 store 的卡片 —— 于是拖动时线还挂在旧位置上，松手（提交）才跟着跳过去。
 * 这两个图层是纯显示、不参与落点判定，所以给它们这一份实时坐标即可。
 */
const displayCards = computed<BoardCardModel[]>(() => {
  /**
   * 没有任何进行中的手势（单卡拖动 / 单卡尺寸预览 / 整组拖动 / 组框缩放预览）时原样返回，
   * 避免无谓的对象重建；有手势时只替换 transient 覆盖表里的那几张，其余卡片保留原对象引用
   * （连线层与组框读的仍是同一份显示坐标，但不再对整板逐张调用 displayRect）。
   */
  const overrides = transientCardRects.value;
  if (!overrides.size) return liveCards.value;
  let copies = 0;
  const out = liveCards.value.map((card) => {
    const rect = overrides.get(card.id);
    if (!rect) return card;
    if (rect.x === card.x && rect.y === card.y && rect.w === card.w && rect.h === card.h) return card;
    copies += 1;
    return { ...card, x: rect.x, y: rect.y, w: rect.w, h: rect.h };
  });
  return copies ? out : liveCards.value;
});

/**
 * 叠层避让用的**卡片矩形**（板面坐标）：随 overlay 插槽发布，让虚拟意图层绕开正式卡片。
 *
 * 与渲染同一份几何（displayCards：含拖动中的实时坐标与组缩放预览），
 * 折叠卡按折叠后的 60 高算（BoardCard 折叠时只画一条标题行，不占整卡高度）。
 * 只发布显示态，不进板面状态、不参与任何写回。
 */
const overlayCardFrames = computed<Array<{ id: string; x: number; y: number; w: number; h: number }>>(() =>
  // displayCards 已是这一帧的显示矩形（x/y/w/h），直接读取，不再逐张 displayRect（O(全部卡片) → 只做一次轻量映射）。
  displayCards.value.map((card) => ({
    id: card.id,
    x: card.x,
    y: card.y,
    w: card.w,
    h: card.folded ? Math.min(60, card.h) : card.h,
  })),
);

/**
 * 叠层**可用区域**（板面坐标）：与「添加」菜单、展开阅读读同一份「用户真的看得到 / 点得到」的区域
 * （已扣自绘标题栏、底部工具栏、对话窗口、审批浮层）。
 * 虚拟意图层挂在这块区域里，卡片就不会被对话窗口或工具栏压住。
 */
const overlaySafeArea = computed(() => ({
  x: boardRegion.value.origin.x,
  y: boardRegion.value.origin.y,
  w: boardRegion.value.size.w,
  h: boardRegion.value.size.h,
}));

// displayCards 只替换矩形，顺序与 liveCards 相同。拖动不改变成员关系，复用位置索引。
// 同一成员可被多个组引用；重复 ID 也要包含所有对应卡片，与原来的 filter 一致。
const groupMemberPositions = computed(() => {
  const positions = new Map<string, number[]>();
  liveCards.value.forEach((card, i) => {
    const indexes = positions.get(card.id);
    if (indexes) indexes.push(i);
    else positions.set(card.id, [i]);
  });
  return groups.value.map((group) =>
    [...new Set(group.members)].flatMap((id) => positions.get(id) ?? []),
  );
});

/**
 * 组框也走**显示坐标**：组框的存储外框来自成员**正式位置**（board.ts 的 reflowGroup 口径），
 * 卡片被拖动 / 预览尺寸之后必须跟着重算 —— 否则框不住成员，读起来像是「分组变了」。
 *
 * 这里不新引入间距常量：从存储外框与正式成员框**反推**四边的留白，再套到显示框上。
 * 显示坐标等于正式坐标时逐字段还原成存储值（既有行为与既有测试完全不变），
 * 并且**只用于显示**：真实分组、关系、成员顺序与材料范围一个字段都不动。
 */
const displayGroups = computed<BoardGroup[]>(() => {
  const cards = displayCards.value;
  const officialCards = liveCards.value;
  const positions = groupMemberPositions.value;
  return groups.value.map((group, index) => {
    const indexes = positions[index];
    if (!indexes.length) return group;
    const officialMembers = indexes.map((i) => officialCards[i]);
    const members = indexes.map((i) => cards[i]);
    const padLeft = Math.min(...officialMembers.map((card) => card.x)) - group.x;
    const padTop = Math.min(...officialMembers.map((card) => card.y)) - group.y;
    const padRight = group.x + group.w - Math.max(...officialMembers.map((card) => card.x + card.w));
    const padBottom = group.y + group.h - Math.max(...officialMembers.map((card) => card.y + card.h));
    const left = Math.min(...members.map((card) => card.x)) - padLeft;
    const top = Math.min(...members.map((card) => card.y)) - padTop;
    const right = Math.max(...members.map((card) => card.x + card.w)) + padRight;
    const bottom = Math.max(...members.map((card) => card.y + card.h)) + padBottom;
    const collapsed = collapsedGroupSet.value.has(group.id);
    if (left === group.x && top === group.y && right === group.x + group.w && bottom === group.y + group.h) {
      // 收起组即使成员没动过，也要把显示外框压成紧凑框：连线 / 锚点 / 命中
      // 必须和 BoardGroupFrame 的 120px 外框读同一份几何（存储几何保持不变）。
      return collapsed ? { ...group, h: Math.min(120, Math.max(56, group.h)) } : group;
    }
    const display = { ...group, x: left, y: top, w: Math.max(1, right - left), h: Math.max(1, bottom - top) };
    // 收起组：显示外框压成标题 + 一行概览，连线/命中读同一份紧凑框；存储的组几何不变。
    return collapsed
      ? { ...display, h: Math.min(120, Math.max(56, display.h)) }
      : display;
  });
});

// 三个图层共用同一帧的连线几何。折叠汇聚只改变显示端点，锚点仍跟随真实端点。
const linkGeometry = computed(() =>
  buildLinkGeometry({
    links: links.value,
    cards: displayCards.value,
    groups: displayGroups.value,
    foldedGroupIds: foldedGroupIds.value,
    includedCardIds: includedCardIds.value,
    activeLinkId: editingLinkId.value,
  }),
);
const groupAnchors = computed(() => linkGeometry.value.groupAnchors);
const cardAnchors = computed(() => linkGeometry.value.cardAnchors);
const renderRectById = computed(() => {
  const map = new Map<string, V2Rect>();
  for (const card of renderedCards.value) map.set(card.id, cardRect(card));
  for (const group of displayGroups.value) map.set(group.id, groupRect(group));
  return map;
});
const liveLinkIds = computed(() => {
  const link = editingLinkId.value;
  const draft = linkDraft.value;
  return new Set<string>([draft?.fromId && draft.fromId.startsWith("group:") ? draft.fromId.slice(6) : "", ...(link ? [link] : []), ...(draft?.targetId?.startsWith("group:") ? [draft.targetId.slice(6)] : [])].filter(Boolean));
});
// Avoid TDZ on the later `visibleWorld` const: the watcher in useBoardRenderPlan evaluates this synchronously during setup.
/**
 * 首次布局前的过渡状态（R5 §10.7）：
 * - 真实浏览器（有 ResizeObserver）：第一次渲染发生在视口 ref 尚未挂载、尺寸不可测时。此时给裁剪器
 *   0×0 的有效空视口 → 渲染计划为空 → 首帧不挂载任何卡片 / 轻量绘制；元素 ref 一挂载，
 *   useBoardViewportSize 的同步测量立即给出真实尺寸，再按真实视口建立第一个计划。
 *   这样不会出现「先按 1e6 兜底全量挂载、下一帧再卸载」的峰值。
 * - 兼容：已有有效尺寸后即使容器瞬时量到 0（隐藏 / 最小化）也沿用上一次有效尺寸，不退回全量兜底；
 *   从未量到有效尺寸的真实零尺寸容器，在两帧后（或 jsdom 等无布局测试环境立即）仍走 1e6 旧兜底。
 */
let lastValidViewportSize: ViewSize | null = null;
const layoutFallbackReady = ref(false);
let layoutFallbackFrame: number | null = null;
function scheduleLayoutFallback(): void {
  if (layoutFallbackReady.value || layoutFallbackFrame !== null) return;
  const raf = typeof requestAnimationFrame === "function" ? requestAnimationFrame : null;
  if (!raf) { layoutFallbackReady.value = true; return; }
  let frames = 0;
  const tick = (): void => {
    frames += 1;
    if (layoutFallbackReady.value) { layoutFallbackFrame = null; return; }
    if (frames >= 2) { layoutFallbackFrame = null; layoutFallbackReady.value = true; return; }
    try { layoutFallbackFrame = raf(tick); } catch { layoutFallbackFrame = null; layoutFallbackReady.value = true; }
  };
  try { layoutFallbackFrame = raf(tick); } catch { layoutFallbackFrame = null; layoutFallbackReady.value = true; }
}
const canMeasureLayout = computed(() => typeof ResizeObserver === "function");
const layoutViewportSize = computed<ViewSize>(() => {
  const element = viewportEl.value;
  const decision = resolveLayoutViewportSize({
    measured: viewportSize.value,
    clientWidth: element?.clientWidth || 0,
    clientHeight: element?.clientHeight || 0,
    lastValid: lastValidViewportSize,
    canMeasure: canMeasureLayout.value,
    fallbackReady: layoutFallbackReady.value,
  });
  if (decision.lastValid) lastValidViewportSize = decision.lastValid;
  return decision.size;
});
const linkViewWorld = computed<WorldRect>(() => visibleWorldRect(view.value, layoutViewportSize.value));
/**
 * 稳定空间索引同步（R5 §10.2–10.3）：只在正式几何（stableCardRects）变化时运行 ——
 * 板面提交 / 撤销重做 / 外部更新 / 切板 / 收起展开，而不再随每个拖动 pointermove 重算。
 * 增量同步与删除扫描都收敛在 render/stableCardIndex.ts；这里只负责把结果通知给渲染计划。
 */
function syncCardSpatialIndex(): void {
  stableCardIndex.sync(currentBoardId.value, stableCardRects.value);
  spatialIndexEpoch.value += 1;
}
// Deliberately keyed on the stable formal geometry (not display frames): dragging updates only the transient override table.
watch([currentBoardId, stableCardRects], syncCardSpatialIndex, { immediate: true, flush: "sync" });
/**
 * 渲染计划的候选输入：稳定索引按「正式几何 ∩ 退出缓冲」给出候选（小集合），
 * 手势覆盖表（transientCardRects，只含被拖动 / 缩放的卡片）再按真实显示几何校正 ——
 * 被拖走的旧位置剔除、拖入查询框的新位置补上，其余卡片零工作。业务落点 / 预览仍走 board.ts，不受影响。
 */
const planCardCandidates = computed<{ id: string; rect: WorldRect }[]>(() => {
  void spatialIndexEpoch.value;
  const exitRect = inflateWorldRect(linkViewWorld.value, EXIT_BUFFER_PX, safeScale(view.value.scale));
  return stableCardIndex.query(exitRect, {
    overrides: transientCardRects.value,
    pinnedIds: pinnedCardIdSet.value,
    fallbackRect: (id) => {
      const card = liveCardById.value.get(id);
      return card ? displayRect(card) : null;
    },
  });
});
const linkCulling = computed(() => cullLinksByViewport(linkGeometry.value.links, linkViewWorld.value, {
  activeLinkId: editingLinkId.value,
  pinnedLinkIds: liveLinkIds.value,
}));
const useRenderPlan = useBoardRenderPlan({
  boardId: () => currentBoardId.value,
  cards: () => planCardCandidates.value,
  groups: () => renderGroups.value,
  view: () => view.value,
  viewportSize: () => layoutViewportSize.value,
  pinnedCardIds: () => pinnedCardIdSet.value,
  visibleLinkIds: () => linkCulling.value.visibleLinkIds,
});
const plan = useRenderPlan.plan;
const bufferedGroupIds = useRenderPlan.bufferedGroupIds;
const visibleLinkList = computed(() => linkGeometry.value.links.filter((item) => linkCulling.value.visibleLinkIds.has(item.id)));
const visibleLabelLinkIds = computed(() => linkCulling.value.labelVisibleLinkIds);
/**
 * 正在交互、因此即使暂时移出缓冲也要保留挂载 / 锚点的对象（R5 §10.5）：
 * 被拖动 / 缩放的组与选中的组。原 groupAnchorKeep 把「有锚点的组」全部强制挂载，
 * 屏幕外只要有关系端点的组就永远常驻 DOM；现在组锚点几何不再等同组框挂载。
 * 组端点锚点层仍只挂 bufferedGroupIds（外加交互中 / 选中的组），真实端点与连接关系不变。
 */
const activeGroupIds = computed<ReadonlySet<string>>(() => {
  const ids = new Set<string>();
  for (const id of selectedGroupIds.value) ids.add(id);
  if (groupDrag.value) ids.add(groupDrag.value.groupId);
  if (groupResize.value) ids.add(groupResize.value.groupId);
  if (hoveredGroupId.value) ids.add(hoveredGroupId.value);
  return ids;
});
const renderedGroups = computed(() => {
  const buffered = bufferedGroupIds.value;
  const active = activeGroupIds.value;
  return displayGroups.value.filter((g) => buffered.has(g.id) || active.has(g.id));
});
const renderedCardsForMount = computed(() => {
  const full = plan.value.fullCardIds;
  const cardsById = liveCardById.value;
  const hidden = hiddenMemberIds.value;
  const out: BoardCardModel[] = [];
  for (const id of full) {
    const card = cardsById.get(id);
    if (card && !hidden.has(id)) out.push(card);
  }
  return out;
});
const renderedLinkObjects = computed(() => {
  const byId = liveLinkById.value;
  const out: BoardLinkModel[] = [];
  for (const item of visibleLinkList.value) {
    const link = byId.get(item.id);
    if (link) out.push(link);
  }
  return out;
});
function claimImageDisplay(cardId: string, attachmentId: string, attachmentVersion: string): boolean {
  return imageReceipts.claim(cardId, attachmentId, attachmentVersion);
}
function currentDpr(): number {
  const value = typeof window !== "undefined" ? Number(window.devicePixelRatio) : 1;
  return Number.isFinite(value) && value > 0 ? value : 1;
}
function onCardFocusIn(cardId: string): void {
  const pending = pendingCardFocus.value as unknown as { value?: { cardId?: string }; cardId?: string } | null;
  const pendingId = pending ? (pending.cardId ?? pending.value?.cardId) : undefined;
  if (pins.pendingFocus.has(cardId) || pendingId === cardId) updateInteractionPin("pendingFocus", cardId, true);
}
function onCardFocusOut(cardId: string): void {
  if (!pins.editing.has(cardId) && !pins.composing.has(cardId)) updateInteractionPin("pendingFocus", cardId, false);
}
function onCardComposition(cardId: string, active: boolean): void { updateInteractionPin("composing", cardId, active); }
function clearDraggingPin(cardId: string): void { if (dragging.value?.cardId !== cardId) updateInteractionPin("dragging", cardId, false); }
/* ==== R1：轻量卡片命中 / 激活保护 / 双击交接（统一入口） ==================== */

/**
 * 统一轻量卡片命中：只向 cardSpatialIndex 查询指针附近的小世界矩形，
 * 候选经 displayRect（当前显示帧）解析后交给 liteHitTest（内部复用 pickLiteCard）。
 * 绝不遍历整板；pointermove / 双击 / 按下共用这一条。
 */
function liteHitAtEvent(event: { clientX: number; clientY: number }): LiteCardHit | null {
  const lightweightIds = plan.value.lightweightCardIds;
  if (!lightweightIds || lightweightIds.size === 0) return null;
  const currentBoard = currentBoardId.value;
  if (!currentBoard) return null;
  return hitTestLiteCard({
    point: { x: event.clientX, y: event.clientY },
    view: view.value,
    viewportRect: viewportRect(),
    lightweightIds,
    selectedIds: new Set(selection.value),
    queryCandidates: (worldRect) => stableCardIndex.query(worldRect, { overrides: transientCardRects.value, pinnedIds: pinnedCardIdSet.value, fallbackRect: (id) => { const card = liveCardById.value.get(id); return card ? displayRect(card) : null; } }).map((row) => row.id),
    cardAt: (cardId) => {
      const card = renderedCardIndex.value.get(cardId);
      if (!card || card.deleted || hiddenMemberIds.value.has(cardId)) return null;
      const rect = hitRectOf(card);
      return { id: card.id, x: rect.x, y: rect.y, w: rect.w, h: rect.h, kind: card.kind, folded: card.folded, meta: card.meta };
    },
    orderOf: (cardId) => liveCardOrder.value.get(cardId) ?? Number.MAX_SAFE_INTEGER,
  });
}

function clearActivationTimer(): void {
  if (activationTimer !== null) {
    clearTimeout(activationTimer);
    activationTimer = null;
  }
}

/** 激活保护到点：只撤短期激活；真实手势 / 编辑各自的 pin 继续负责保留挂载。 */
function onActivationTimerExpired(): void {
  activationTimer = null;
  const pendingEdit = activationPendingEdit;
  if (pendingEdit && pins.activation.has(pendingEdit) && !pins.editing.has(pendingEdit)) {
    // 焦点握手在窗口内没有等来真实编辑：作废请求与保护，不留下半截 activation。
    activationPendingEdit = null;
    clearSharedCardFocus(store);
    setInteractionPin(pins, "activation", pendingEdit, false);
    if (pins.pendingFocus.has(pendingEdit)) setInteractionPin(pins, "pendingFocus", pendingEdit, false);
  }
  let changed = false;
  for (const id of [...pins.activation]) {
    if (pins.editing.has(id)) {
      // 真实编辑已经开始：mount 保护由 editing pin 接管，activation 到此释放。
      setInteractionPin(pins, "activation", id, false);
      changed = true;
      continue;
    }
    if (activationPendingEdit === id) continue;
    // 手势中的卡由 dragging / resizing / connecting 各自保护；activation 只保留到其安全时限。
    setInteractionPin(pins, "activation", id, false);
    changed = true;
  }
  if (changed) refreshPins();
}

function scheduleActivationTimer(ms: number): void {
  clearActivationTimer();
  activationTimer = setTimeout(onActivationTimerExpired, ms);
}

/** 轻量卡短期激活：目标卡在交互 / 双击交接期间保持完整挂载；不是 editing，也不持久。 */
function pinActivation(cardId: string, ms: number = ACTIVATION_POINTER_SAFETY_MS): void {
  if (!cardId) return;
  setInteractionPin(pins, "activation", cardId, true);
  refreshPins();
  scheduleActivationTimer(ms);
}

/**
 * 释放短期激活（可选只释放指定卡）。不触碰真实编辑 / 拖动 / 尺寸 / 连线各自的 pin；
 * 工具栏当前卡的完整挂载由 toolbarMountIds 独立管理。
 */
function releaseActivation(cardId?: string): void {
  if (activationPendingEdit !== null && (cardId === undefined || activationPendingEdit === cardId)) {
    activationPendingEdit = null;
    clearSharedCardFocus(store);
  }
  const targets = cardId === undefined ? [...pins.activation] : (pins.activation.has(cardId) ? [cardId] : []);
  if (!targets.length) {
    if (cardId === undefined) clearActivationTimer();
    return;
  }
  for (const id of targets) setInteractionPin(pins, "activation", id, false);
  if (!pins.activation.size) clearActivationTimer();
  refreshPins();
}

/** 记录最近一次有效卡片按下；之后若发生真实拖动或换指针 / 换板 / 点空白即不再承认连续激活。 */
function recordRecentActivation(cardId: string, event: { clientX: number; clientY: number; pointerId?: number }): void {
  const pointerId = typeof event.pointerId === "number" && Number.isFinite(event.pointerId) ? event.pointerId : 0;
  recentActivation = {
    boardId: currentBoardId.value,
    cardId,
    pointerId,
    clientX: finiteNumber(event.clientX),
    clientY: finiteNumber(event.clientY),
    timestamp: Date.now(),
    moved: false,
  };
}

function clearRecentActivation(): void { recentActivation = null; }

function markRecentActivationMoved(cardId: string): void {
  if (recentActivation && recentActivation.cardId === cardId) recentActivation.moved = true;
}

/**
 * 最近一次有效卡片按下是否构成「同一板面、同一卡片、同一指针、未拖动、满足双击窗口」的连续激活。
 * 只在画布层需要补位处理浏览器目标变化时使用；正常命中完整卡片仍由 BoardCard 自己处理。
 */
function matchRecentCardActivation(event: MouseEvent, cardId?: string): RecentCardActivation | null {
  const recent = recentActivation;
  if (!recent || recent.moved) return null;
  if (recent.boardId !== currentBoardId.value) return null;
  if (cardId && recent.cardId !== cardId) return null;
  if (Date.now() - recent.timestamp > RECENT_CARD_ACTIVATION_MS) return null;
  if (Math.abs(finiteNumber(event.clientX) - recent.clientX) > RECENT_CARD_ACTIVATION_DISTANCE_PX) return null;
  if (Math.abs(finiteNumber(event.clientY) - recent.clientY) > RECENT_CARD_ACTIVATION_DISTANCE_PX) return null;
  const eventPointerId = typeof (event as unknown as { pointerId?: unknown }).pointerId === "number"
    ? (event as unknown as { pointerId: number }).pointerId
    : null;
  if (eventPointerId !== null && recent.pointerId !== 0 && eventPointerId !== recent.pointerId) return null;
  const card = renderedCardIndex.value.get(recent.cardId);
  if (!card || card.deleted) return null;
  return recent;
}

/** 双击目标是否沿用 BoardCard.onCardDoubleClick 的原语义：只有未折叠的文字卡 / 成果卡进入编辑。 */
function cardOpensEditorOnDoubleClick(card: BoardCardModel | undefined): boolean {
  if (!card || card.deleted || card.folded) return false;
  return card.kind === "text" || card.kind === "reply";
}

/**
 * 双击轻量卡 / 最近激活卡的统一受控编辑入口。
 * 已挂载 → 只调用 cardHandles 里的 openEditor；尚未挂载 → 短期 activation 保护 + 既有焦点握手，
 * 由 registerCardHandle 在目标卡真实挂载时消费一次并调用同一个 openEditor。绝不直接开始第二套编辑。
 */
function requestLiteCardEdit(cardId: string): void {
  const card = renderedCardIndex.value.get(cardId);
  if (!cardOpensEditorOnDoubleClick(card)) return;
  const existing = cardHandles.get(cardId);
  releaseActivation(cardId === activationPendingEdit ? cardId : undefined);
  pinActivation(cardId, ACTIVATION_EDIT_HANDOFF_MS);
  activationPendingEdit = cardId;
  if (existing && typeof existing.openEditor === "function") {
    // 已挂载：走原受控入口；随后 editing 事件到达即释放 activation。
    existing.openEditor();
    return;
  }
  // 尚未挂载：先请求既有焦点握手；目标卡挂载（registerCardHandle）时消费并调用 openEditor。
  requestCardFocus(store, currentBoardId.value, cardId);
  updateInteractionPin("pendingFocus", cardId, true);
}

/**
 * 轻量卡片真实指针按下（只由画布统一入口调用一次）：
 * 1. 短期激活（不是编辑）；2. 原有选择语义（含 Ctrl / Shift / Meta）；3. 原有拖动入口（阈值判断不变）。
 * 坐标 / 按钮 / 修饰键 / pointerId 原样来自本次真实输入，不构造第二次事件、不等待 nextTick 才消费。
 */
function handleLiteCardPointerDown(event: PointerEvent, hit: LiteCardHit): void {
  const cardId = hit.cardId;
  const current = boardState.value;
  if (!current || !renderedCardIndex.value.has(cardId)) return;
  const additive = event.shiftKey || event.ctrlKey || event.metaKey;
  pinActivation(cardId);
  recordRecentActivation(cardId, event);
  if (!pins.editing.has(cardId)) updateInteractionPin("pendingFocus", cardId, false);
  onSelect(cardId, additive);
  onDragStart(cardId, event);
}

/** 轻量卡在画布统一入口上被 Ctrl / Shift 取消选择后回落到轻量层。 */
function releaseActivationOutsideToolbar(cardId: string): void {
  if (toolbarOwnerId.value === cardId || pins.editing.has(cardId)) return;
  if (pins.activation.has(cardId)) {
    setInteractionPin(pins, "activation", cardId, false);
    if (!pins.activation.size) clearActivationTimer();
    refreshPins();
  }
}

const pendingCardFocus = computed(() => { const raw = (store as unknown as { pendingCardFocus?: unknown }).pendingCardFocus; const unwrapped = raw && typeof raw === "object" && "value" in raw ? (raw as { value: unknown }).value : raw; return unwrapped && typeof unwrapped === "object" ? unwrapped as { boardId?: string; cardId?: string } : null; });
const renderedCardAnchorsForMount = computed(() => renderedCardAnchors.value.filter((a) => plan.value.bufferedCardIds.has(a.cardId) || pinnedCardIdSet.value.has(a.cardId)));
const renderedResizeBoxes = computed<Record<string, LayoutRect>>(() => {
  const out: Record<string, LayoutRect> = {};
  for (const [id, box] of Object.entries(resizeBoxes.value)) if (plan.value.bufferedCardIds.has(id) || pinnedCardIdSet.value.has(id)) out[id] = box;
  return out;
});
const renderedConnectBoxes = computed<Record<string, LayoutRect>>(() => {
  const out: Record<string, LayoutRect> = {};
  for (const [id, box] of Object.entries(connectBoxes.value)) if (plan.value.bufferedCardIds.has(id) || pinnedCardIdSet.value.has(id)) out[id] = box;
  return out;
});
const renderedGroupAnchorsForMount = computed(() => {
  const buffered = bufferedGroupIds.value;
  const active = activeGroupIds.value;
  return groupAnchors.value.filter((a) => buffered.has(a.groupId) || active.has(a.groupId));
});

/** 选中或悬停的卡片补四个可拖端口；已连接侧仍复用真实锚点，避免重复。 */
const hoverCardAnchors = computed<CardAnchor[]>(() => {
  const ids = new Set<string>(selection.value);
  if (hoveredCardId.value) ids.add(hoveredCardId.value);
  if (!ids.size) return [];
  // 只查选中的 / 悬停的那几张（O(选中数)），不再为每次悬停扫描整板 displayCards。
  const byId = liveCardById.value;
  const order = liveCardOrder.value;
  const overrides = transientCardRects.value;
  const targets: Array<{ card: BoardCardModel; rect: LayoutRect }> = [];
  for (const id of ids) {
    const card = byId.get(id);
    if (!card || card.deleted) continue;
    const rect = overrides.get(id) ?? cardRect(card);
    targets.push({ card, rect });
  }
  if (!targets.length) return [];
  targets.sort((a, b) => (order.get(a.card.id) ?? Number.MAX_SAFE_INTEGER) - (order.get(b.card.id) ?? Number.MAX_SAFE_INTEGER));
  const out: CardAnchor[] = [];
  for (const { card, rect } of targets) {
    const left = rect.x;
    const top = rect.y;
    const right = rect.x + rect.w;
    const bottom = rect.y + rect.h;
    const midX = left + rect.w / 2;
    const midY = top + rect.h / 2;
    const endpoint = card.id;
    const make = (side: CardAnchor["side"], x: number, y: number): CardAnchor => ({
      cardId: card.id,
      endpoint,
      side,
      x,
      y,
      linkIds: [],
    });
    out.push(
      make("top", midX, top - CARD_ANCHOR_GAP),
      make("right", right + CARD_ANCHOR_GAP, midY),
      make("bottom", midX, bottom + CARD_ANCHOR_GAP),
      make("left", left - CARD_ANCHOR_GAP, midY),
    );
  }
  return out;
});

const renderedCardAnchors = computed<CardAnchor[]>(() => {
  const keys = new Set(cardAnchors.value.map((anchor) => anchor.cardId + ":" + anchor.side));
  return [
    ...cardAnchors.value,
    ...hoverCardAnchors.value.filter((anchor) => !keys.has(anchor.cardId + ":" + anchor.side)),
  ];
});

/** 连接点的视觉半径（px）：工具栏与卡片外框的空隙必须大于它，否则会压住连接点。 */
const TOOLBAR_PORT_RADIUS = 9;

/**
 * 逐按钮实时位置（相对卡片左上角）。
 *
 * #04（PM-QIO032）：不再无条件贴上边 —— 按**板面可用矩形**换边 / 沿边内收：
 * - 卡片贴板面上沿（或放大到卡片顶边在可视区上方）→ 换到卡片下方；
 * - 卡片贴左 / 右边 → 整排沿边滑动，按钮始终完整落在可视区里；
 * - 卡片比可视区还大（放大查看）→ 按钮「向内调整」到可视区内，编辑按钮仍完整可点；
 * - 可视区量不到（jsdom / 首帧）时退回既有「按卡片自身尺寸分列」的行为（逐字段不变）。
 * 卡片外侧的按钮与卡片边缘留 12px（> 连接点半径），不压连接点；按钮不压卡片标题 / 编辑区。
 */
function toolbarButtonPositions(card: BoardCardModel): Array<{ x: number; y: number }> {
  const rect = displayRect(card);
  /*
    可用矩形只取**板面视口本身**，不扣对话窗口 / 底部工具栏。
    2026-12-09 用户口径：消息区可以把按钮压在下面，按钮的位置只能跟着卡片走。
    这里原来用 boardRegion（已经扣掉对话窗口），于是消息区一往上升、可用区跟着变矮，
    贴边内收的按钮就被那条边「带着走」——正是用户截的两张图。
    层级上对话窗口（z 80）本来就压在工具栏宿主（z 50）之上，盖住即可，不需要躲。
  */
  /*
    可用区 = 板面视口本身（**不扣对话窗口 / 底部工具栏**，屏幕像素 ÷ 缩放换算成板面单位）。
    2026-12-09 用户口径：
    - 「消息区可以把按钮压在下面」→ 不能再把对话窗口从可用区里扣掉（否则那个边一升起来，
      贴边内收的按钮就被带着走）；
    - 但要保留「按可用区排成一条」的规则 —— 不传可用区会退化成按卡片尺寸分列，
      按钮会散成两三列（用户 2026-12-09 截图）。
  */
  const scale = safeScale(view.value.scale);
  const stage = stageSize.value;
  const visible =
    stage.w > 0 && stage.h > 0
      ? {
          x: -finiteNumber(view.value.x) / scale,
          y: -finiteNumber(view.value.y) / scale,
          w: stage.w / scale,
          h: stage.h / scale,
        }
      : null;
  const ports = [
    { x: rect.w / 2, y: 0, r: TOOLBAR_PORT_RADIUS },
    { x: rect.w, y: rect.h / 2, r: TOOLBAR_PORT_RADIUS },
    { x: rect.w / 2, y: rect.h, r: TOOLBAR_PORT_RADIUS },
    { x: 0, y: rect.h / 2, r: TOOLBAR_PORT_RADIUS },
  ];
  /*
    #12：局部工具栏多了一个「相关对话」圆钮（第六个），逐按钮定位必须按 6 个算；
    否则第 6 个会落回 BoardCard 的兜底坐标、与其它按钮/邻卡叠在一起。
    toolbarButtonLayout 的默认按钮数（5）不变 —— 这里显式传入，其它调用方不受影响。
  */
  return toolbarButtonLayout({ card: rect, visible, ports, count: 6 }).map((box) => ({ x: box.x, y: box.y }));
}

/**
 * 写板面：store 在整板读取失败期间会拒绝编辑（#20）。这里如实返回是否写入成功，
 * 建链等「失败可重试」的路径据此给出真实的失败提示（不谎报成功）。
 */
function commit(next: BoardState, label: string): boolean {
  if (store.boardEditBlockedReason) {
    showNotice("板面当前不可编辑：" + store.boardEditBlockedReason, { tone: "error" });
    return false;
  }
  store.commit(next, label);
  return true;
}

// --- 卡片尺寸调整（任务书 §3） ---------------------------------------------

/**
 * 手势层只负责「指针 → 尺寸」：
 * - 拖动中只回调预览（跟手、不写状态、不排保存），松手 / 键盘 −/＋ 才回调一次提交；
 * - 指针取消 / Esc / 失焦 / 组件卸载 → 恢复拖动前显示（板面状态从头到尾没被改过）；
 * - `scale` 把屏幕位移换算回**板面单位**（画布是 1 / zoom）；少了它，缩放后拖动会跟着放大。
 */
const resizeGesture = useResizeGesture({
  box: () => ({ ...resizeStartBox.value }),
  limits: () => resizeLimits.value,
  scale: () => 1 / scaleSafe.value,
  onPreview: (box) => {
    if (!resizeTargetId) return;
    // 预览与提交共用同一份几何约束：松手后的外框逐字段等于最后一帧预览（A4/A5）
    resizing.value = { cardId: resizeTargetId, box: resolveResizeBox(box).rect };
    // 尺寸预览改变卡片外框：工具栏逐帧跟随（走合并调度，不直接写位置）
    requestPlacement();
  },
  onCommit: (box) => commitCardSize(box),
  onCancel: () => {
    resizing.value = null;
  },
});

/**
 * 尺寸口径：只夹进卡片口径 [CARD_MIN, CARD_MAX]。
 * **视野大小永远不是卡片上限**（F2/A4）：空白区域可以继续扩大，卡片可以大于可视区、
 * 可以部分 / 完全在屏外；这里不再有任何「到可用区域右下角的距离」这种视野口径。
 */
function clampToCardCaliber(box: ResizeBox): ResizeBox {
  const limits = resizeLimits.value;
  const anchor = resizeStartBox.value;
  let w = Math.max(Math.min(limits.minW, anchor.w), Math.min(limits.maxW, box.w));
  let h = Math.max(Math.min(limits.minH, anchor.h), Math.min(limits.maxH, box.h));
  /**
   * Phase 2-C（契约 §5.2）：图片卡的宽高必须满足原图比例，所有尺寸路径共用同一份约束。
   * 非图片卡 ratio 为 null，**一个字段都不改**（旧口径原样保留）。
   * driver=auto：拖哪条边就以变化更大的那一维为准，东西 / 南北拖动都跟手。
   */
  const cardId = resizeTargetId;
  const current = boardState.value;
  const card = cardId && current ? cardById(current, cardId) : null;
  if (card && imageRatioForCard(card) !== null) {
    const constrained = constrainCardSizeForCard(
      card,
      { w: anchor.w, h: anchor.h },
      { w, h },
      {
        driver: "auto",
        limits: {
          minW: limits.minW,
          minH: limits.minH,
          maxW: limits.maxW,
          maxH: limits.maxH,
        },
      },
    );
    w = constrained.w;
    h = constrained.h;
  }
  if (w === box.w && h === box.h) return box;
  // 夹紧后保持被拖动的边（对边不动）：拉西 / 拉北时回推左上角
  const x = box.x === anchor.x ? box.x : anchor.x + anchor.w - w;
  const y = box.y === anchor.y ? box.y : anchor.y + anchor.h - h;
  return { x, y, w, h };
}

/**
 * 这一帧的尺寸结果：**实时预览与最终提交都走这里**（A4/A5）。
 *
 * - 尺寸按 {@link clampToCardCaliber} 收敛到卡片口径；
 * - 位置 / 外框再经 `geometry.resolvePlacement` 的 **bounded** 策略：
 *   只把本次被拉伸的那条边停在「第一个碰撞邻卡边界 − gap」处，**绝不移动别的卡片**；
 * - `anchor` 是按下把手时的起始框，用来判断哪条边被拉了（西 / 北把手要对边不动）。
 */
function resolveResizeBox(box: ResizeBox): { rect: ResizeBox; reason: PlacementResult["reason"] } {
  const clamped = clampToCardCaliber(box);
  const current = boardState.value;
  const cardId = resizeTargetId;
  const others = (current?.cards ?? [])
    .filter((item) => !item.deleted && item.id !== cardId)
    .map((item) => cardRect(item));
  const result = resolvePlacement({
    rect: clamped,
    others,
    policy: "bounded",
    gap: DEFAULT_LAYOUT_GAP,
    anchor: resizeStartBox.value,
  });
  return { rect: result.rect, reason: result.reason };
}

/** 按下 / 键盘步进前先把这一帧的槽位快照给手势，保证拖动期间稳定。 */
function beginResize(cardId: string): LayoutRect | null {
  const current = boardState.value;
  const card = current ? cardById(current, cardId) : null;
  if (!card) return null;
  const rect = displayRect(card);
  resizeTargetId = cardId;
  resizeStartBox.value = { x: rect.x, y: rect.y, w: rect.w, h: rect.h };
  // 卡片口径（geometry 常量），与视野无关；视野不再参与上限
  const limits = cardSizeLimits();
  /**
   * 卡片本来就比最小口径还小时（历史数据、很小的卡片）：把最小值收敛到它自己的尺寸。
   * 否则按一下「−」会被夹到 180，看上去「点变小反而变大」；也让 +/− 在极小卡片上可预期。
   */
  resizeLimits.value = {
    ...limits,
    minW: Math.min(limits.minW, rect.w),
    minH: Math.min(limits.minH, rect.h),
  };
  return rect;
}

function onResizeHandleDown(cardId: string, handle: ResizeHandle, event: PointerEvent) {
  // 同一指针只驱动一种手势：开始调整尺寸就退出可能还在的拖动 / 平移 / 框选 / 拖线
  releaseGestures();
  if (!beginResize(cardId)) return;
  updateInteractionPin("resizing", cardId, true);
  // 尺寸调整不是移动卡片：不预演落点、不判定成组目标，也就不会触发重叠成组
  notice.value = "";
  resizeGesture.onHandleDown(handle, event);
}

function onResizeNudge(cardId: string, axis: "w" | "h", direction: 1 | -1) {
  if (!beginResize(cardId)) return;
  updateInteractionPin("resizing", cardId, true);
  resizeGesture.nudge(axis, direction);
}

/** 四舍五入到整数板面单位；差值不足 1 视为「没有变化」。 */
function sameSize(a: number, b: number): boolean {
  return Math.abs(a - b) < 1;
}

/**
 * 图片卡把尺寸收敛到原图比例（契约 §5.2）。
 * 非图片卡（ratio=null）原样返回 —— 这条路径**只**服务图片，不改任何别的卡片口径。
 */
function constrainImageCardState(state: BoardState, cardId: string): BoardState {
  const card = cardById(state, cardId);
  if (!card) return state;
  const ratio = imageRatioForCard(card);
  // 已经满足比例（含像素取整的 2% 容差）就不动尺寸：避免每次落点都改 ±1px
  if (ratio === null || isAspectSatisfied({ w: card.w, h: card.h }, ratio)) return state;
  const size = constrainCardSizeForCard(
    card,
    { w: card.w, h: card.h },
    { w: card.w, h: card.h },
    { driver: "width" },
  );
  if (sameSize(size.w, card.w) && sameSize(size.h, card.h)) return state;
  return updateCard(state, cardId, { w: size.w, h: size.h });
}

/**
 * 松手 / 键盘步进：**一次** `updateCard` + `store.commit`，标签固定「调整卡片尺寸」。
 *
 * 提交口径（F1/F2 之后只有一条）：外框就是正式几何，提交 { x, y, w, h }；
 * 「展开中 / 被让位只提交 w/h」那条旧口径随 F1 一起消失（展开不再有临时槽位）。
 *
 * 最终碰撞检查走 `geometry.resolvePlacement`（A5），结果与最后一帧预览逐字段一致
 * （同一个 resolveResizeBox）。无法满足时给一句简短原因。
 *
 * 只改尺寸 / 位置：不碰 selection、checked、hidden、deleted、expandedCardIds，也不清草稿。
 * 后端 submission.py 把纯几何变化归为 layout_only，不产生意图、不申请审批。
 */
function commitCardSize(box: ResizeBox) {
  const current = boardState.value;
  const cardId = resizeTargetId;
  if (cardId) updateInteractionPin("resizing", cardId, false);
  resizing.value = null;
  if (!current || !cardId) return;
  const card = cardById(current, cardId);
  if (!card) return;
  const official = cardRect(card);
  const resolved = resolveResizeBox(box);
  const x = Math.round(resolved.rect.x);
  const y = Math.round(resolved.rect.y);
  const w = Math.max(1, Math.round(resolved.rect.w));
  const h = Math.max(1, Math.round(resolved.rect.h));
  const changed =
    !sameSize(x, official.x) || !sameSize(y, official.y) || !sameSize(w, official.w) || !sameSize(h, official.h);
  if (changed) {
    commit(updateCard(current, cardId, { x, y, w, h }), "调整卡片尺寸");
  }
  // 无法满足时给一句简短原因（A5）：被邻卡挡住 / 附近真的没有空位
  if (resolved.reason === "bounded") {
    notice.value = "尺寸已停在相邻卡片的边界上（不会移动其他卡片）。";
  } else if (resolved.reason === "overlap") {
    notice.value = "附近没有空位：已停在最接近可行的位置。";
  }
  // 局部工具栏跟着卡片走（走合并调度：同一帧最多一次测量、一次位置写入）
  requestPlacement();
}

/**
 * 尺寸把手只给**当前选中的卡片**：未选中的卡先点一下（选择）再调整。
 * 每张卡都出八向热区会把板面变成一片抓不到卡片的把手海。
 */
const resizeBoxes = computed<Record<string, LayoutRect>>(() => {
  const out: Record<string, LayoutRect> = {};
  if (resizeDisabled.value) return out;
  const current = boardState.value;
  if (!current) return out;
  const byId = liveCardById.value;
  for (const cardId of current.selection) {
    const card = byId.get(cardId);
    if (!card || card.deleted) continue;
    /**
     * 折叠的卡片高度是 auto（只有一条标题），真实外框与板面尺寸不同：
     * 这时不摆把手，免得把手画在卡片外面（先展开再调尺寸）。
     */
    if (card.folded) continue;
    // 收起的组里成员卡片不画，把手也就不该出现在空处
    if (hiddenMemberIds.value.has(cardId)) continue;
    out[cardId] = displayRect(card);
  }
  return out;
});

const resizeLabels = computed<Record<string, string>>(() => {
  const out: Record<string, string> = {};
  const current = boardState.value;
  if (!current) return out;
  for (const cardId of Object.keys(resizeBoxes.value)) {
    out[cardId] = cardSummary(cardById(current, cardId)) + "：尺寸调整";
  }
  return out;
});

/** 关系编辑 / 拖线进行中：把手会让路，避免同一指针同时驱动两件事。 */
const resizeDisabled = computed(() => Boolean(linkDraft.value));

/**
 * 「同一个指针只驱动一种手势」（0.2.5 §三.6）：开始任何一种手势前，把其余手势的临时状态
 * 一次清掉 —— 拖线中不移动 / 不拉伸 / 不成组，拉伸中不拖线，半条关系都不留。
 *
 * 只清**临时状态**与监听：不碰板面状态，也不写提示（提示由各条取消路径自己给）。
 * `linkDraft` 被清掉后 `resizeDisabled` 立刻复原，尺寸把手在同一帧就回到可用状态。
 */
function releaseGestures(): void {
  linkDraft.value = null;
  dragging.value = null;
  panning.value = null;
  rectSelect.value = null;
  resizing.value = null;
  for (const id of [...pins.resizing, ...pins.dragging, ...pins.composing]) updateInteractionPin(id && pins.resizing.has(id) ? "resizing" : pins.dragging.has(id) ? "dragging" : "composing", id, false);
  hoveredGroupId.value = null;
  releaseGroupGestures();
  // 尺寸手势自带 document / window 监听：必须走它自己的取消入口，不能只清显示
  resizeGesture.cancel();
  detachPointerListeners();
}

/** 取消进行中的拖线：清临时状态、摘掉监听，并如实说明没有建立任何关系。 */
function cancelLinkDraft(message: string): void {
  if (linkDraft.value && !linkDraft.value.fromId.startsWith("group:")) updateInteractionPin("connecting", linkDraft.value.fromId, false);
  linkDraft.value = null;
  detachPointerListeners();
  notice.value = message;
}

// --- 视口：平移 / 缩放 / 坐标换算（无限画布） ------------------------------
//
// 唯一视图状态是 view { x, y, scale }：
//   x / y = 世界原点在视口内的 CSS 像素偏移；scale = 缩放。
// 内容层只做一次 translate(x, y) scale(scale)（transform-origin: 0 0），视口自己裁切。
// 没有容器滚动量、没有「内容撑多大」——空板与有内容的板走同一条路径。

/** 世界层（卡片 / 组框 / 连线 / 预览）的变换：只作用一次。 */
const surfaceStyle = computed(() => ({
  transform: `translate(${view.value.x}px, ${view.value.y}px) scale(${view.value.scale})`,
  transformOrigin: "0 0",
}));

/**
 * 定尺寸浮层的世界原点偏移（屏幕像素）。
 *
 * 这些层**不随画布缩放**（把手 / 连接点 / 锚点要保持真实屏幕命中尺寸），
 * 所以它们的局部坐标 = 板面锚点 × scale + 这个偏移。
 * 与 surfaceStyle 的 translate 是同一个量，只是浮层自己不做 scale。
 */
const viewOffset = computed(() => ({ x: finiteNumber(view.value.x), y: finiteNumber(view.value.y) }));

/**
 * 点阵：铺在 .board-viewport 上，由 view 决定原点与间距。
 *
 * 100% 缩放时点距仍是 24px（保留既有疏密）；缩得很小时按 2 的倍数合并点，
 * 避免糊成一片。相位用**同一个世界原点**算（gridPhase 处理负偏移），
 * 往返跨过零点不会跳格。
 */
const gridStyle = computed(() => {
  const metrics = dotGridMetrics(view.value, 24, 8);
  return {
    backgroundSize: `${metrics.spacing}px ${metrics.spacing}px`,
    backgroundPosition: `${metrics.phaseX}px ${metrics.phaseY}px`,
  };
});

/**
 * 同一份点阵发布到 :root —— 窗口表面（全局栏周围那圈留白）用它来铺点阵。
 *
 * 用户口径（2026-12-09）：全局栏「周围」必须是**真的板面**，不是另铺一层假底色。
 * 所以这里把点阵的间距与相位（同一套 dotGridMetrics）发布出去，
 * 窗口表面按「板面顶部在表面里的偏移（--titlebar-height）」对齐相位 ——
 * 平移 / 缩放板面时，全局栏周围那圈点阵跟板面一起动，接缝处也不会出现两层点。
 */
function publishBoardGridVars(): void {
  if (typeof document === "undefined") return;
  const style = document.documentElement?.style;
  if (!style) return;
  const metrics = dotGridMetrics(view.value, 24, 8);
  style.setProperty("--board-dot-size", `${metrics.spacing}px`);
  style.setProperty("--board-dot-x", `${metrics.phaseX}px`);
  style.setProperty("--board-dot-y", `${metrics.phaseY}px`);
}
watch(view, publishBoardGridVars, { immediate: true, deep: true });

function finiteNumber(value: unknown, fallback = 0): number {
  const result = typeof value === "number" ? value : Number(value);
  return Number.isFinite(result) ? result : fallback;
}

/**
 * 视口自身的屏幕矩形（**原始**矩形，不减任何滚动量）。
 * 这是坐标换算的唯一原点：屏幕 → 板面走 toBoardPoint(view, client, rect)，
 * 板面 → 屏幕走 toScreenPoint(view, point, rect)，两者严格互逆。
 */
function viewportRect(): DOMRectLike {
  const cached = cachedViewportRect.value;
  if (cached.width > 0 && cached.height > 0) return { left: finiteNumber(cached.left), top: finiteNumber(cached.top) };
  // Only before the first valid measurement (tests stub layout after mount / initial zero frame) fall back once to live geometry.
  const element = viewportEl.value;
  if (!element || typeof element.getBoundingClientRect !== "function") return { left: finiteNumber(cached.left), top: finiteNumber(cached.top) };
  const rect = element.getBoundingClientRect();
  return { left: finiteNumber(rect.left), top: finiteNumber(rect.top) };
}

/** 板面坐标 → 屏幕坐标（与 {@link boardPointOf} 严格互逆）。 */
function screenPointOfBoard(boardX: number, boardY: number, viewRect: DOMRectLike): { x: number; y: number } {
  return toScreenPoint(view.value, { x: finiteNumber(boardX), y: finiteNumber(boardY) }, viewRect);
}

/** 屏幕坐标 → 板面坐标。 */
function boardPointOf(event: { clientX: number; clientY: number }): { x: number; y: number } {
  return toBoardPoint(view.value, { x: event.clientX, y: event.clientY }, viewportRect());
}

/** 视口尺寸（CSS 像素）；量不到时退回 0（调用方据此回落到既有口径）。 */
function containerSize(): { w: number; h: number } {
  const size = viewportSize.value;
  if (size.w > 0 && size.h > 0) return { w: Math.max(0, size.w), h: Math.max(0, size.h) };
  const element = viewportEl.value;
  return { w: Math.max(0, element?.clientWidth || 0), h: Math.max(0, element?.clientHeight || 0) };
}

/** 当前视口覆盖的板面矩形（世界坐标）。 */
const visibleWorld = computed<WorldRect>(() => visibleWorldRect(view.value, containerSize()));
const wheelZoomQueue = createWheelZoomQueue({
  getView: () => view.value,
  setView: (next) => { view.value = next; },
  getRect: () => viewportRect(),
  getMinScale: () => minScale.value,
});

/** 以指针附近为缩放中心：指针下的板面点保持在同一屏幕位置。 */
function zoomAtPointer(factor: number, client: { x: number; y: number }) {
  wheelZoomQueue.flush();
  view.value = zoomAt(view.value, factor, client, viewportRect(), minScale.value);
}

/**
 * 把某个板面矩形移进**屏幕可用区**需要的位移（屏幕像素）。
 *
 * 只在用户明确点击「定位 / 完整查看」时调用：不给任何自动追踪，
 * 也绝不改卡片本身。返回的 dx / dy 直接加到 view.x / view.y 上。
 */
function revealDeltaInArea(
  bounds: LayoutRect,
  originRect: DOMRectLike,
  area: ScreenBox,
  margin: number,
): { dx: number; dy: number } {
  const scale = safeScale(view.value.scale);
  const screen = screenPointOfBoard(bounds.x, bounds.y, originRect);
  if (!Number.isFinite(screen.x) || !Number.isFinite(screen.y)) return { dx: 0, dy: 0 };
  const left = finiteNumber(area.left);
  const top = finiteNumber(area.top);
  const right = Math.max(left, finiteNumber(area.right));
  const bottom = Math.max(top, finiteNumber(area.bottom));
  const width = Math.max(0, finiteNumber(bounds.w)) * scale;
  const height = Math.max(0, finiteNumber(bounds.h)) * scale;
  const availW = Math.max(0, right - left - margin * 2);
  const availH = Math.max(0, bottom - top - margin * 2);
  let dx = 0;
  let dy = 0;
  if (width > availW) dx = left + margin - screen.x;
  else if (screen.x < left + margin) dx = left + margin - screen.x;
  else if (screen.x + width > right - margin) dx = right - margin - (screen.x + width);
  if (height > availH) dy = top + margin - screen.y;
  else if (screen.y < top + margin) dy = top + margin - screen.y;
  else if (screen.y + height > bottom - margin) dy = bottom - margin - (screen.y + height);
  return { dx, dy };
}

/** 只动查看位置（view），板面状态一个字段都不改。 */
function applyReveal(dx: number, dy: number): void {
  if (!dx && !dy) return;
  view.value = panBy(view.value, dx, dy);
}

// --- 查看全部 -------------------------------------------------------------

/**
 * 当前**可展示**对象的世界外框（板面坐标）。
 *
 * - 卡片：真正画在板面上的那些（收起的组成员不单独画，已删除 / 隐藏的不参与）；
 * - 组：收起组用**折叠后真正显示的外框**（displayGroups 已经压成紧凑框），
 *   展开组用成员派生出的显示外框；
 * - 已删除对象不参与。
 */
function contentWorldBounds(): WorldRect | null {
  const rects: WorldRect[] = [];
  for (const card of renderedCards.value) {
    const rect = displayRect(card);
    rects.push({ x: rect.x, y: rect.y, w: rect.w, h: rect.h });
  }
  for (const group of displayGroups.value) {
    if (group.deleted) continue;
    rects.push({ x: group.x, y: group.y, w: group.w, h: group.h });
  }
  return worldBoundsOf(rects);
}

/** 「查看全部」的四周留白（屏幕像素）：留出能辨认卡片边缘的余量。 */
const VIEW_ALL_MARGIN = 48;

/** 世界矩形 → 屏幕矩形（与视图换算同一条路径，用于提交视野前的复核）。 */
function projectWorldRect(bounds: WorldRect, fitted: Viewport, origin: DOMRectLike): ScreenBox {
  const topLeft = toScreenPoint(fitted, { x: bounds.x, y: bounds.y }, origin);
  return {
    left: topLeft.x,
    top: topLeft.y,
    right: topLeft.x + bounds.w * fitted.scale,
    bottom: topLeft.y + bounds.h * fitted.scale,
  };
}

/**
 * 「查看全部」：按**真实适配比例**把当前可展示内容放进扣掉遮挡后的可用区。
 *
 * - 空板：回到初始视野与 100%（不编造一个空包围盒）；
 * - 量不到布局：保留当前视野并如实说明（不把「还没量到」当成空板）；
 * - 单卡：居中且不被异常放大（适配比例上限 1）；
 * - 两张远卡需要 1.4% 才能同屏时：如实给出 1.4%，并把它记成**后续缩放的下限**
 *   （minScale），下一次滚轮不会跳回 0.25；
 * - 内容远到比例低于可辨认下限：保留当前视野并提示用搜索 / 书签定位，
 *   绝不把「算出一个比例」说成「全部内容已进入可用区」。
 *
 * 提交视野前用同一份换算（projectWorldRect）复核投影：包围盒四边必须真的落在
 * 可用区内，否则不提交。只改视图：卡片坐标、选中状态、连线记录一个字段都不改。
 */
function viewAll(options: { quiet?: boolean } = {}): void {
  const quiet = Boolean(options.quiet);
  const bounds = contentWorldBounds();
  if (!bounds) {
    // 空板：回到初始视野与 100%
    minScale.value = MIN_SCALE;
    view.value = { ...IDENTITY_VIEWPORT };
    if (!quiet) notice.value = "板面还没有内容：已回到初始视野。";
    return;
  }
  const element = viewportEl.value;
  const box = viewportScreenBox();
  const usable = usableScreenBox();
  if (!element || !box || !usable) {
    // 量不到布局 ≠ 空板：不提交一个编造的视野，也不谎报成功
    if (!quiet) {
      showNotice("还量不到板面的可用区域（布局尚未就绪）：视野没有变化。可以先用滚轮缩放。", { tone: "error" });
    }
    return;
  }
  const fitted = fitViewToBounds(bounds, containerSize(), {
    area: usable,
    rect: { left: box.left, top: box.top },
    margin: VIEW_ALL_MARGIN,
    maxScale: 1,
    // 真实适配比例：两张远卡需要 1.4% 时不能抬到 2%（否则包围盒中心平移后两侧都出界）
    exact: true,
  });
  if (!fitted || !Number.isFinite(fitted.scale) || !(fitted.scale > 0)) {
    if (!quiet) {
      showNotice(
        "这次没能算出可靠的适配比例：视野没有变化。可以先用滚轮缩放，或用搜索 / 书签定位到具体卡片。",
        { tone: "error" },
      );
    }
    return;
  }
  if (fitted.scale < VIEW_ALL_MIN_LEGIBLE_SCALE) {
    // 低于可辨认下限：内容只会变成一条细线，保留当前视野并给出可执行的退路
    if (!quiet) {
      showNotice(
        "内容相距太远，全部显示会让每张卡缩到看不清：视野保持不变。可以用搜索或书签定位到具体卡片。",
        { tone: "error" },
      );
    }
    return;
  }
  // 提交前用同一换算复核投影：四边必须真的落在可用区内（容差只吸收浮点噪声）
  const projected = projectWorldRect(bounds, fitted, { left: box.left, top: box.top });
  const tolerance = 0.75;
  if (
    !Number.isFinite(projected.left) ||
    !Number.isFinite(projected.top) ||
    !Number.isFinite(projected.right) ||
    !Number.isFinite(projected.bottom) ||
    projected.left < usable.left - tolerance ||
    projected.top < usable.top - tolerance ||
    projected.right > usable.right + tolerance ||
    projected.bottom > usable.bottom + tolerance
  ) {
    if (!quiet) {
      showNotice(
        "这次适配会把内容推到可用区之外：视野没有变化。可以先用滚轮缩放，或用搜索 / 书签定位到具体卡片。",
        { tone: "error" },
      );
    }
    return;
  }
  // 适配比例可能低于 MIN_SCALE：把它作为后续缩放的下限，滚轮才不会跳回 0.25
  minScale.value = Math.min(MIN_SCALE, fitted.scale);
  view.value = fitted;
  if (!quiet) notice.value = "已把全部内容放进当前可用区域（只改查看位置，不改卡片）。";
}

/**
 * 恢复某块板面的视野。
 *
 * 顺序：有效缓存 → 用它；没有缓存 → 用「查看全部」初始化（远坐标板面因此不会白屏）。
 * 只改查看状态，不碰任何板面数据。
 */
function restoreViewForBoard(boardId: string): void {
  const cached = readCachedView(boardId);
  if (cached) {
    // 缓存里的比例可能很小（查看全部适配过低比例）：恢复时仍走 safeScale，
    // 非有限 / 非正一律不写进视图；并把实际比例记成后续缩放下限。
    const scale = safeScale(cached.scale);
    minScale.value = Math.min(MIN_SCALE, scale);
    view.value = { x: finiteNumber(cached.x), y: finiteNumber(cached.y), scale };
    return;
  }
  // 没有有效视野：用「查看全部」初始化（空板会回到初始视野与 100%）。
  // 初始化不打扰用户：量不到布局 / 内容过远时只保留当前视野，不弹错误提示。
  viewAll({ quiet: true });
}

/**
 * 板面切换 / 首次读到内容：恢复该板面的视野（按 boardId 隔离）。
 *
 * 只在**真的读到过板面**（store.boardLoadedOnce）时恢复：
 * 挂载时 store 里可能只是本地占位 / 测试夹具，那时恢复缓存会覆盖调用方设定的视野。
 */
watch(
  () => [currentBoardId.value, Boolean(boardState.value), Boolean(store.boardLoadedOnce)] as const,
  ([boardId, hasBoard, loaded], previous) => {
    if (!hasBoard || !boardId || !loaded) return;
    const previousBoardId = previous?.[0] ?? "";
    const previousLoaded = Boolean(previous?.[2]);
    // 同一块板面已经恢复过：不重复覆盖用户当前的视野
    if (previousLoaded && previousBoardId === boardId) return;
    restoreViewForBoard(boardId);
  },
  { immediate: true },
);

/** 视野变化就写回缓存（只写显示态；与板面内容的保存状态完全分开）。 */
watch(
  view,
  (next) => {
    const boardId = currentBoardId.value;
    if (!boardId) return;
    writeCachedView(boardId, next);
  },
  { deep: true },
);

/** 「查看全部」入口（工具栏 / 更多菜单通过事件触发）。 */
function onViewAll(): void {
  viewAll();
}

/** window 事件包装：与 locate-card / locate-preview 同一个模式（显示态桥，不进板面状态）。 */
function onViewAllEvent(): void {
  viewAll();
}

// --- 拖动：预演 → 放下 / 中断 ---------------------------------------------

function onDragStart(cardId: string, event: PointerEvent) {
  const current = boardState.value;
  if (!current) return;
  /**
   * 拖线进行中：这一次指针已经属于连接点，不再开始拖动（同一指针只驱动一种手势）。
   * 否则两个手势会同时挂着 window 监听，松手时只结掉其中一个 —— 剩下半条拖线卡在那里。
   */
  if (linkDraft.value) return;
  const card = cardById(current, cardId);
  if (!card) return;
  const point = boardPointOf(event);
  const from = groupOfCard(current, cardId);
  // R1：记录最近一次有效卡片按下（完整卡由 BoardCard 发出、轻量卡由统一入口发出）；
  // 这份记录只用于判断连续双击，不构成任何编辑 / 持久 pin。
  recordRecentActivation(cardId, event);
  if (pins.activation.has(cardId)) {
    // 首次轻量按下已升级为完整组件：第二次按下落在真实卡片上时，延续短期激活到双击窗口结束。
    scheduleActivationTimer(ACTIVATION_POINTER_SAFETY_MS);
  }
  updateInteractionPin("dragging", cardId, true);
  updateInteractionPin("pendingFocus", cardId, true);
  dragging.value = {
    cardId,
    offsetX: point.x - card.x,
    offsetY: point.y - card.y,
    x: card.x,
    y: card.y,
    pointer: point,
    preview: previewDrop(current, cardId, card.x, card.y, point),
    fromGroupId: from ? from.id : null,
    // 是否真的移动过：纯单击（用来选中卡片）**不是**拖动，松手时不许判落点、不许成组、不许保存
    moved: false,
    startClient: { x: event.clientX, y: event.clientY },
  };
  panning.value = null;
  notice.value = "";
  attachPointerListeners();
}

function onPointerMove(event: PointerEvent) {
  const current = boardState.value;
  const pan = panning.value;
  if (pan) {
    // 平移用**屏幕位移**（不除以缩放）：视野跟着指针走，与缩放比例无关
    const dx = event.clientX - pan.startClient.x;
    const dy = event.clientY - pan.startClient.y;
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) pan.moved = true;
    // 从按下时的视图快照算起，不逐帧累加（避免误差累积与丢帧漂移）
    view.value = panBy(pan.startView, dx, dy);
    return;
  }
  const drag = dragging.value;
  if (drag && current) {
    // 与平移/框选一致：超过 3px 才算拖动；在此之前不移动卡片、不预演落点
    if (!drag.moved && (Math.abs(event.clientX - drag.startClient.x) > 3 || Math.abs(event.clientY - drag.startClient.y) > 3)) {
      drag.moved = true;
      // 真实拖动开始：最近激活不再承认双击（拖动结束后的 dblclick 也不得变成编辑 / 新增）。
      markRecentActivationMoved(drag.cardId);
      releaseActivation(drag.cardId);
    }
    if (!drag.moved) return;
    const point = boardPointOf(event);
    const x = point.x - drag.offsetX;
    const y = point.y - drag.offsetY;
      drag.x = x;
    drag.y = y;
    drag.pointer = point;
    // 只预演：板面状态在松手前不变
    drag.preview = previewDrop(current, drag.cardId, x, y, drag.pointer);
    // 拖动中也走同一个入口：只置脏标记、由同一帧 rAF 做一次测量与一次写入
    requestPlacement();
    return;
  }
  const rect = rectSelect.value;
  if (rect) {
    rect.currentClient = { x: event.clientX, y: event.clientY };
    if (Math.abs(event.clientX - rect.startClient.x) > 3 || Math.abs(event.clientY - rect.startClient.y) > 3) {
      rect.moved = true;
    }
    return;
  }
  const draft = linkDraft.value;
  if (draft) {
    draft.point = boardPointOf(event);
    // 目标可以是卡片，也可以是组框（group:<id>，契约 §5.3）
    draft.targetId = hitEndpointAt(draft.point, draft.fromId);
  }
}

function onPointerUp() {
  const current = boardState.value;
  const drag = dragging.value;
  if (drag && current) {
    detachPointerListeners();
    dragging.value = null;
    updateInteractionPin("dragging", drag.cardId, false);
    updateInteractionPin("pendingFocus", drag.cardId, false);
    if (!drag.moved) {
      // 纯单击：只当作选中（选中逻辑在 pointerdown 里已经处理），板面**不产生任何改动**。
      // R1：点击不是编辑，也不长期占用 activation；当前工具栏所有者的完整挂载由 toolbarMountIds 负责。
      releaseActivation(drag.cardId);
      requestPlacement();
      return;
    }
    // 拖动结束：激活保护与连续双击资格都到此结束。
    markRecentActivationMoved(drag.cardId);
    releaseActivation(drag.cardId);
    const result = dropCard(current, drag.cardId, drag.x, drag.y, drag.pointer);
    const formed = !drag.fromGroupId && Boolean(result.groupId);
    const label = dragLabel(drag, result.groupId, result.merged, formed);
    // 时间戳每次都不同，不能直接比较 JSON：只比较**真实含义**（位置 / 成员 / 顺序 / 选择 / 链接 / 勾选等）
    const changed = stateDiffers(normalizeState(current), result.state);
    if (changed) {
      /*
        2026-11-25（无限画布）：**不再**做整板重定位。
        从前卡片被拖到负坐标时会把整块板面整体平移回 ≥0 并补滚动量 ——
        拖动 A 跨过原点会改掉独立卡片 B 的坐标、更新时间和撤销记录。
        现在板面坐标本来就有符号：拖动只改本次应移动的对象，别人的坐标一个字段都不动。
      */
      // 图片卡落点后再收敛一次尺寸（比例来自 meta.display；非图片卡不受影响）
      const nextState = constrainImageCardState(result.state, drag.cardId);
      commit(nextState, label);
      /*
        2026-10-14（用户要求「把这个删掉」）：**只移动位置不再弹提示**。
        位置不构成意图依据这件事已经写在提交区与操作说明里，每次拖动都弹一条属于噪音；
        改变了结构的结果（成组 / 合并）仍然提示，因为它会真的改变板面组织方式。
      */
      if (result.groupId) {
        notice.value = label + "：已放入组（板面会自动保存，不会调用 QIO）。";
      }
    } else {
      notice.value = "卡片没有移动：板面没有产生改动，也没有保存。";
    }
    // 拖动卡片结束后浏览器仍会派发 dblclick：不能让它变成「双击建卡」
    suppressDblclickUntil = Date.now() + DBLCLICK_AFTER_DRAG_MS;
    requestPlacement();
    return;
  }
  const pan = panning.value;
  if (pan) {
    detachPointerListeners();
    panning.value = null;
    // 空白处单击（没有拖动）＝ 取消选择
    if (!pan.moved && current && current.selection.length) {
      commit(setSelection(current, []), "清空选择");
    }
    if (pan.moved) {
      markBoardHintSeen();
      // 拖动结束后浏览器仍会派发 dblclick：不能让它变成「双击建卡」
      suppressDblclickUntil = Date.now() + DBLCLICK_AFTER_DRAG_MS;
    }
    return;
  }
  const rect = rectSelect.value;
  if (rect && current) {
    rectSelect.value = null;
    detachPointerListeners();
    // 起止两点分别换算到板面坐标再判相交（缩放 / 平移后范围仍然准确）
    const area = rectFromDrag(view.value, rect.startClient, rect.currentClient, viewportRect());
    if (area.w > 4 || area.h > 4) {
      commit(selectInRect(current, area, rect.additive), "框选卡片");
      notice.value = "已框选 " + area.w.toFixed(0) + "×" + area.h.toFixed(0) + " 板面范围内的卡片。";
    }
    if (rect.moved) {
      markBoardHintSeen();
      suppressDblclickUntil = Date.now() + DBLCLICK_AFTER_DRAG_MS;
    }
    return;
  }
  const draft = linkDraft.value;
  if (draft) {
    finishLinkDraft(true);
  }
}

/**
 * Esc / 指针中断 / 窗口失焦：不提交，卡片回到操作前位置。
 *
 * 所有临时手势（拖动 / 框选 / 平移 / 拖线 / 尺寸预览）都在这里一次清掉并摘掉监听：
 * 取消路径只有一个出口，不会留下「拖了一半的线」或「停不下来的尺寸拖动」。
 */
function onDragCancel() {
  const hadDrag = Boolean(dragging.value);
  for (const id of [...pins.connecting, ...pins.dragging, ...pins.resizing]) { updateInteractionPin(pins.connecting.has(id) ? "connecting" : pins.resizing.has(id) ? "resizing" : "dragging", id, false); }
  if (hadDrag && dragging.value) { updateInteractionPin("dragging", dragging.value.cardId, false); updateInteractionPin("pendingFocus", dragging.value.cardId, false); }
  const hadRect = Boolean(rectSelect.value);
  const hadPan = Boolean(panning.value);
  const hadLink = Boolean(linkDraft.value);
  // R1：指针取消 / Esc / 失焦 / visibilitychange 等统一取消出口：短期激活、连续双击资格一并释放。
  if (recentActivation) markRecentActivationMoved(recentActivation.cardId);
  releaseActivation();
  releaseGestures();
  if (hadLink) {
    notice.value = "已取消建立关系：没有保存半条链接。";
    return;
  }
  if (hadDrag) notice.value = "已取消拖动：卡片回到操作前的位置，板面没有改动。";
  else if (hadRect) notice.value = "已取消框选：选择范围没有改变。";
  else if (hadPan) notice.value = "已停止平移查看位置（查看位置不属于板面改动）。";
}

/**
 * 两次板面状态在**含义**上是否有差别（忽略 updatedAt 这类每次都变的时间戳）。
 * 用于「松手后什么都没变」时不提交，避免留下无意义的改动与撤销记录。
 */
function stateDiffers(before: BoardState, after: BoardState): boolean {
  const strip = (value: unknown) => JSON.stringify(value, (key, item) => (key === "updatedAt" || key === "createdAt" ? "" : item));
  return strip(before) !== strip(after);
}

function dragLabel(drag: DragState, groupId: string | null, merged: boolean, formed: boolean): string {
  if (merged) return "合并组";
  if (groupId && drag.fromGroupId === groupId) return "调整组内顺序";
  if (groupId && drag.fromGroupId) return "换组";
  if (groupId) return "加入组";
  if (formed) return "两张卡片重叠成组";
  if (drag.fromGroupId) return "移出组";
  return "移动卡片";
}

function dragHintText(): string {
  const drag = dragging.value;
  const current = boardState.value;
  if (!drag || !current) return "";
  const preview = drag.preview;
  if (preview.groupId) {
    const target = groupById(current, preview.groupId);
    const name = target ? target.name : "组";
    if (preview.mergesWith) {
      const source = groupById(current, preview.mergesWith);
      return (
        "将把「" +
        (source ? source.name : "原组") +
        "」并入「" +
        name +
        "」，整组连续插入第 " +
        ((preview.index ?? 0) + 1) +
        " 位；合并后的新组用默认名。"
      );
    }
    if (target && target.ordered) {
      return "将加入「" + name + "」，插入第 " + ((preview.index ?? 0) + 1) + " 位（后续序号自动更新）。";
    }
    return "将加入「" + name + "」（普通组：摆放顺序不代表先后）。";
  }
  if (preview.mergesWith) {
    const other = cardById(current, preview.mergesWith);
    return "将与「" + cardSummary(other) + "」自动成组（默认组名「默认组名」）。";
  }
  if (drag.fromGroupId) return "松手后移出组（自由摆放，组空了会自动消失）。";
  /*
    2026-10-14（用户要求删掉这条粉边栏，两次反馈）：纯位置变化**不提示** ——
    拖动中它只是一直挂在头顶的噪音，而「位置不构成意图依据」已经写在提交区与操作说明里。
    返回空串，配合模板上的 v-if="dragging && dragHint" 让这条横幅根本不出现。
  */
  return "";
}

const dragHint = computed(dragHintText);

/**
 * 明确的成组目标：只有**明确重叠**才提示「松开后合并成组」，松手才成组。
 * 靠近、边框相碰都不提示（判定见 board.ts 的 MERGE_MIN_AREA_RATIO）。
 */
const mergeTarget = computed(() => {
  const drag = dragging.value;
  const current = boardState.value;
  if (!drag || !current) return null;
  // 已经会落入某个组（含两组相撞合并）时，用组框上的提示，不再叠一条「合并成组」
  if (drag.preview.groupId) return null;
  if (drag.fromGroupId) return null;
  /*
   * 与 previewDrop 的 mergesWith 用同一个业务判定（resolveDrop → bestMergeTarget）：
   * onPointerMove 已同步把当前落点的预演结果写进 drag.preview（唯一业务口径来源），
   * 这里直接读同一次预演的 mergesWith，只补一个覆盖比例给提示文案 —— 不再在同一帧
   * 对整板重复一次 normalizeState + bestMergeTarget（R5；提示是显示态，落点仍由 dropCard 判定）。
   */
  const targetId = drag.preview.mergesWith;
  if (!targetId) return null;
  const target = liveCardById.value.get(targetId);
  const self = liveCardById.value.get(drag.cardId);
  if (!target || !self) return null;
  const dragged = { x: finiteNumber(drag.x, self.x), y: finiteNumber(drag.y, self.y), w: Math.max(1, finiteNumber(self.w, 1)), h: Math.max(1, finiteNumber(self.h, 1)) };
  return { cardId: targetId, ratio: rectOverlapRatio(dragged, cardRect(target)) };
});

const mergeHintText = computed(() => {
  const target = mergeTarget.value;
  const current = boardState.value;
  if (!target || !current) return "";
  const card = cardById(current, target.cardId);
  const percent = Math.round(target.ratio * 100);
  return "松开后合并成组：与「" + cardSummary(card) + "」明确重叠（覆盖 " + percent + "%），松手才成组。";
});

/** 合并提示浮在目标卡片上方（data-im="group-merge-hint"）。 */
const mergeHintStyle = computed(() => {
  const target = mergeTarget.value;
  const current = boardState.value;
  if (!target || !current) return { display: "none" };
  const card = cardById(current, target.cardId);
  if (!card) return { display: "none" };
  const rect = cardRect(card);
  const element = viewportEl.value;
  const shellElement = shell.value;
  if (!element || !shellElement) return { display: "none" };
  const viewRect = element.getBoundingClientRect();
  const shellRect = shellElement.getBoundingClientRect();
  // 与局部工具栏同一个口径：板面 → 屏幕只走 screenPointOfBoard（滚动量不重复减）
  const screen = screenPointOfBoard(rect.x, rect.y, viewRect);
  // 放在目标卡片**上方**：卡片贴近容器顶部时才落到它下方，避免盖住卡片内容
  const above = screen.y - shellRect.top - 34;
  const below = screen.y - shellRect.top + rect.h * view.value.scale + 6;
  const minTop = viewRect.top - shellRect.top + 4;
  const maxTop = viewRect.bottom - shellRect.top - 30;
  return {
    left: Math.max(viewRect.left - shellRect.left + 4, Math.min(screen.x - shellRect.left, viewRect.right - shellRect.left - 300)) + "px",
    top: Math.max(minTop, Math.min(maxTop, above < minTop ? below : above)) + "px",
  };
});

/**
 * 临时按键与进行中的手势复位（20）：失焦、页面隐藏、取消手势、卸载时都必须复位。
 *
 * 反例：按住空格切窗口，在别的窗口松开 —— 本窗口收不到 keyup，spaceDown 残留成 true，
 * 回来后普通拖动被当成框选。这里在 blur / visibilitychange(hidden) / Escape / 卸载
 * 四个出口统一复位，而不是各写一份。
 */
function resetTransientGesture() {
  spaceDown.value = false;
  // R1：临时激活只属于正在进行的指针交互；Esc / 失焦 / 页面隐藏 / 卸载都必须释放。
  if (recentActivation) markRecentActivationMoved(recentActivation.cardId);
  releaseActivation();
  /**
   * 拖线也必须在这一条出口里被清掉：原来只判拖动 / 框选 / 平移，
   * 于是「拖线途中切窗口再回来」会留下一条半截的草稿 —— 尺寸把手一直被禁用（resizeDisabled），
   * 用户再也拉不动卡片，只能靠 Esc 收拾。取消路径必须覆盖全部临时手势。
   */
  if (dragging.value || rectSelect.value || panning.value || linkDraft.value) onDragCancel();
}

function onWindowBlur() {
  resetTransientGesture();
}

function onVisibilityChange() {
  if (document.visibilityState === "hidden") resetTransientGesture();
}

function attachPointerListeners() {
  window.addEventListener("pointermove", onPointerMove);
  window.addEventListener("pointerup", onPointerUp);
  window.addEventListener("pointercancel", onDragCancel);
  // 指针移出窗口 / 窗口失焦时不会再有 pointerup：按中断处理，回到操作前位置
  window.addEventListener("blur", onDragCancel);
}

function detachPointerListeners() {
  window.removeEventListener("pointermove", onPointerMove);
  window.removeEventListener("pointerup", onPointerUp);
  window.removeEventListener("pointercancel", onDragCancel);
  window.removeEventListener("blur", onDragCancel);
}

// --- 平移 / 空格框选 / 滚轮缩放 -------------------------------------------

/** 输入框、可编辑内容、聊天、菜单、确认框里的操作不算板面操作。 */
function isTypingTarget(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  if (!element) return false;
  const tag = element.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (element.isContentEditable) return true;
  if (typeof element.closest !== "function") return false;
  return Boolean(element.closest("[contenteditable='true'], [data-im='chat-panel'], [data-im='impact-dialog'], [role='dialog'], [role='menu']"));
}

function isBoardInteractive(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  if (!element || typeof element.closest !== "function") return false;
  return Boolean(
    element.closest(
      "article[data-im='card'], article[data-im='virtual-intent'], button, input, textarea, select, a, label, [contenteditable='true'], [data-im='card-editor'], [data-im='card-link-row'], [data-im='card-editor-toolbar'], [data-im='card-selection-toolbar'], [data-im='card-toolbar'], [data-im='group'], [data-im='preview'], [data-im='link-draft'], [data-im='search'], [data-im='group-merge-hint'], [data-im='board-toolbar'], [data-im='resize-layer'], [data-im='intent-layer']",
    ),
  );
}

/** 可滚动容器（聊天 / 列表 / 代码区）优先滚动自身，不穿透成板面缩放。 */
function canScroll(element: HTMLElement): boolean {
  const style = typeof getComputedStyle === "function" ? getComputedStyle(element) : null;
  if (!style) return false;
  const overflowY = style.overflowY;
  const overflowX = style.overflowX;
  const scrollableY = (overflowY === "auto" || overflowY === "scroll") && element.scrollHeight > element.clientHeight + 1;
  const scrollableX = (overflowX === "auto" || overflowX === "scroll") && element.scrollWidth > element.clientWidth + 1;
  return scrollableY || scrollableX;
}

function insideScrollable(target: EventTarget | null): boolean {
  let element = target as HTMLElement | null;
  while (element && element !== viewportEl.value) {
    if (canScroll(element)) return true;
    element = element.parentElement;
  }
  return false;
}

function onSurfacePointerDown(event: PointerEvent) {
  // 用户自己上手了：叠层请求的平滑平移立刻停下（手比动画优先）
  cancelPanAnim();
  wheelZoomQueue.flush();
  if (event.button !== 0 && event.button !== 1) return;
  if (isBoardInteractive(event.target) || insideScrollable(event.target)) return;
  // 输入框 / 可编辑内容里按下不启动板面操作（空格正常输入）
  if (isTypingTarget(event.target)) return;
  event.preventDefault();
  // 新的一次按下 = 用户真的又点了一下：上一次拖动留下的 dblclick 抑制到此为止
  // （拖动结束后浏览器会补发 dblclick，但那只发生在**没有**新的 pointerdown 时）
  suppressDblclickUntil = 0;
  const rect = rectSelect.value;
  if (rect) return;
  if (dragging.value || panning.value || linkDraft.value) return;
  const current = boardState.value;
  // 框选只由空格决定：没有常驻模式，同一个手势在任何时刻含义都一样
  const wantsRect = spaceDown.value;
  if (wantsRect) {
    // 空格 + 拖动空白处仍是框选：轻量卡不在这里被选中 / 拖动。
    releaseActivation();
    recentActivation = null;
    rectSelect.value = {
      startClient: { x: event.clientX, y: event.clientY },
      currentClient: { x: event.clientX, y: event.clientY },
      additive: event.shiftKey,
      moved: false,
    };
    attachPointerListeners();
    return;
  }
  // R1：左键（未按空格、未在连线草稿中）先走轻量卡片统一命中；中键仍是平移。
  // 命中后立即用本次真实 PointerEvent 完成选择 + 拖动入口，不等待 nextTick、不构造第二套事件。
  if (event.button === 0 && !spaceDown.value && !linkDraft.value) {
    const hit = liteHitAtEvent(event);
    if (hit) {
      handleLiteCardPointerDown(event, hit);
      return;
    }
  }
  // 没有命中轻量卡：这是空白处（或中键）的平移起手，旧的短期 activation / 连续激活记录到此结束。
  releaseActivation();
  recentActivation = null;
  panning.value = {
    startClient: { x: event.clientX, y: event.clientY },
    // 按下时的视图快照：平移量从它算起（不累加，避免逐帧误差）
    startView: { ...view.value },
    moved: false,
  };
  if (current && current.selection.length) {
    // 单击空白处会清空选择；拖动则只平移，不改变选择
    notice.value = "";
  }
  attachPointerListeners();
}

/**
 * 双击空白处建一张文字卡（与工具栏「添加」共用正式创建逻辑）。
 *
 * 落点 = 指针对应的**板面坐标**（不是屏幕坐标）：平移 / 缩放到 (-8000, -6000) 附近时，
 * 新卡就出现在眼前那块负坐标区域里。
 *
 * 不穿透：双击卡片、关系标签、把手、菜单或浮层时一律不建卡 ——
 * 这些元素自己会处理双击（或至少被 isBoardInteractive 认出来），
 * 完成一次拖动后浏览器仍可能派发 dblclick，这里用「刚结束拖动」的时间窗挡掉。
 */
const DBLCLICK_AFTER_DRAG_MS = 320;
let suppressDblclickUntil = 0;

/**
 * 双击建卡的落点（#9）：**提交前只算一次**。
 *
 * 可用区域用与展开阅读 / 定位 / 添加菜单同一份口径（已扣标题栏、底部工具栏、
 * 对话窗口、审批浮层）；已有卡片按当前显示矩形参与避让。
 * 量不到几何时 planNewCardAtPoint 回落到双击坐标，与改动前逐字段一致。
 */
function planCardDropAt(point: { x: number; y: number }): ReturnType<typeof planNewCardAtPoint> {
  const region = boardRegion.value;
  return planNewCardAtPoint({
    // 双击只建文字卡：与「添加」菜单同一份紧凑初始尺寸（旧卡尺寸不受影响）
    size: NEW_TEXT_CARD_SIZE,
    point,
    area: { x: region.origin.x, y: region.origin.y, w: region.size.w, h: region.size.h },
    cards: liveCards.value.map((card) => displayRect(card)),
    gap: DEFAULT_LAYOUT_GAP,
  });
}

/**
 * 落点没有完整落在可用区（卡片比可用区大 / 空位搜索向可视区外延伸）：
 * 只调视野把它带进来 —— 卡片坐标一个字段都不改（建卡位置已在提交前定死）。
 */
function revealNewCard(rect: LayoutRect): void {
  const box = viewportScreenBox();
  const area = usableScreenBox();
  if (!box || !area) return;
  const delta = revealDeltaInArea(rect, { left: box.left, top: box.top }, area, 24);
  applyReveal(delta.dx, delta.dy);
}

function onSurfaceDoubleClick(event: MouseEvent) {
  if (event.button !== 0) return;
  if (isBoardInteractive(event.target) || insideScrollable(event.target)) return;
  if (isTypingTarget(event.target)) return;
  // 刚结束一次拖动 / 平移 / 框选：浏览器仍会派发 dblclick，不能当成建卡意图
  if (Date.now() < suppressDblclickUntil) return;
  if (dragging.value || panning.value || rectSelect.value || linkDraft.value || resizing.value) return;
  const current = boardState.value;
  if (!current) return;
  if (store.boardEditBlockedReason) {
    showNotice("板面当前不可编辑：" + store.boardEditBlockedReason, { tone: "error" });
    return;
  }
  // R1：空白新增之前先判轻量卡命中。连续激活记录处理「第一次按下把 Canvas 卡升级为
  // Vue 卡后浏览器 dblclick 目标变化 / 卡片暂时不在 lightweightIds」的情形：
  // 只认同一板面、同一卡片、同一指针、没有发生拖动且满足双击时间 / 距离条件的连续激活。
  const directHit = liteHitAtEvent(event);
  const recentHit = matchRecentCardActivation(event, directHit?.cardId);
  // 完整卡片的双击由它自己的 BoardCard.onCardDoubleClick 处理（事件目标在 article 内，上面已提前返回）；
  // 画布这里只补位「轻量卡命中」与「同一卡连续激活但浏览器目标变化」两种情形，绝不在空白新增前漏判。
  const doubleClickCardId = directHit?.cardId ?? recentHit?.cardId ?? null;
  if (doubleClickCardId) {
    const targetCard = renderedCardIndex.value.get(doubleClickCardId);
    // 文字卡 / 未折叠成果卡：进入同一个受控编辑入口；文件、图片、折叠、遗留卡保持原语义（不新增、不编辑）。
    // 若完整 BoardCard 已由它自己的 dblclick 打开编辑，editing pin 已置位，这里幂等返回，绝不重复进入。
    if (!pins.editing.has(doubleClickCardId)) requestLiteCardEdit(doubleClickCardId);
    if (!cardOpensEditorOnDoubleClick(targetCard)) clearRecentActivation();
    return;
  }
  event.preventDefault();
  const point = boardPointOf(event);
  if (!Number.isFinite(point.x) || !Number.isFinite(point.y)) return;
  // #9：落点在提交前算一次（夹进可用区 / 压着已有卡片时找空位 / 太大时标记只调视野）
  const placement = planCardDropAt(point);
  const targetX = Math.round(placement.rect.x);
  const targetY = Math.round(placement.rect.y);
  // 与工具栏「添加」同一份默认内容与默认尺寸（board.ts 的 defaultCardSeed / NEW_TEXT_CARD_SIZE）
  const seed = defaultCardSeed("text");
  const before = new Set(current.cards.map((card) => card.id));
  const next = addCard(current, {
    kind: "text",
    content: seed.content,
    meta: seed.meta,
    // 新建文字卡默认提交给 QIO（与工具栏添加一致，可在卡片工具栏里取消）
    checked: true,
    x: targetX,
    y: targetY,
    w: NEW_TEXT_CARD_SIZE.w,
    h: NEW_TEXT_CARD_SIZE.h,
  });
  const created = next.cards.find((card) => !before.has(card.id));
  if (!created) return;
  // 建卡 + 选中是**一次**提交：撤销一次就回到建卡前
  if (!commit(setBoardSelection(next, [created.id]), "双击空白处新建文字卡")) return;
  /*
    提交之后**不再改坐标**：落点没有完整落在可用区时，只调视野把它带进来
    （revealDeltaInArea 只动 view；板面状态 / 撤销栈一个字段都不碰）。
  */
  if (placement.needsReveal) {
    revealNewCard({ x: targetX, y: targetY, w: NEW_TEXT_CARD_SIZE.w, h: NEW_TEXT_CARD_SIZE.h });
  }
  /*
    #7：等这张新卡挂载后进入编辑并聚焦正文首行。
    画布只做「一次性目标 ID 交接」，真正的编辑入口与冲突 / 草稿恢复判断在 BoardCard 里。
  */
  focusCardAfterCreate(created.id);
  updateInteractionPin("pendingFocus", created.id, true);
  showNotice("已新建一张文字卡：可以直接输入内容（板面会自动保存，不会调用 QIO）。", { tone: "success" });
  requestPlacement();
}

function onWheel(event: WheelEvent) {
  // 聊天 / 列表 / 代码区优先滚动自身
  if (insideScrollable(event.target) || isTypingTarget(event.target)) return;
  event.preventDefault();
  const delta = wheelDeltaY(event);
  if (!delta) return;
  wheelZoomQueue.enqueue(delta, { x: event.clientX, y: event.clientY });
  // Apply accumulated synchronous burst after the current microtask; rAF stays as the fallback when no microtask scheduled.
  wheelZoomQueue.flush();
  // 用户已经用上查看手势：这条一次性提示可以收起了（手势结束后再收，不在拖动中改高度）
  markBoardHintSeen();
}

/**
 * 框选虚线的样式：**板面单位**。
 *
 * .select-rect 画在 .board-surface 内部，而那一层带 transform: translate + scale ——
 * 它的坐标就是板面坐标，变换由世界层统一作用**一次**。所以这里必须给板面矩形：
 * 与松手时 selectInRect 用的是同一条换算（rectFromDrag + view + 视口原始矩形）。
 *
 * 现在板面单位 = 所见即所得：拖动全程跟着指针，缩放只作用一次。
 */
const rectStyle = computed(() => {
  const rect = rectSelect.value;
  if (!rect || !viewportEl.value) return {};
  const area = rectFromDrag(view.value, rect.startClient, rect.currentClient, viewportRect());
  return {
    left: area.x + "px",
    top: area.y + "px",
    width: area.w + "px",
    height: area.h + "px",
  };
});

// --- 选择 -----------------------------------------------------------------

function onSelect(cardId: string, additive: boolean) {
  const current = boardState.value;
  if (!current) return;
  const currentSelection = current.selection;
  let ids: string[];
  if (additive) {
    ids = currentSelection.includes(cardId)
      ? currentSelection.filter((id) => id !== cardId)
      : [...currentSelection, cardId];
  } else {
    ids = [cardId];
  }
  commit(setSelection(current, ids), additive ? "加选 / 减选卡片" : "选择卡片");
  // R1：Ctrl/Shift 把刚激活的卡取消选择时，不再让它停留在完整挂载；当前工具栏所有者由 toolbarMountIds 管理。
  if (additive && !ids.includes(cardId)) releaseActivationOutsideToolbar(cardId);
}

// --- 卡片局部工具栏：独立宿主 + 真实 DOM 锚点 + 单帧合并调度 ----------------
/*
  2026-10-14 第二轮（用户报告「工具栏与卡片有偏移、松手后还会漂」）：
  工具栏原来渲染在 .board-surface 内部（position: relative + transform: scale），
  行内 left/top 写的却是客户端像素差值 —— 浏览器再乘一次缩放，坐标系直接错；
  刷新用的锚点又走 card.x / card.y（正式板面坐标），与卡片本体使用的 displayRect()
  不是同一份坐标，于是「拖动中正确、松手后偏移」。
  现在两条都换掉：
  1. 工具栏由 BoardCard 用 Teleport 送进本组件自己的 .card-toolbar-host（不缩放、不滚动，
     与 .board-viewport 并列），行内 left/top 的语义 = 相对宿主定位原点的屏幕像素；
  2. 锚点唯一来源：所属卡片 <article> 的真实 getBoundingClientRect()
     （只有 jsdom 没有真实布局时才退回「板面坐标 × 缩放」的数学结果，见 measureAnchoredCard）。
  相对位置固定：左边缘对齐卡片左边缘，底边在卡片顶边上方 TOOLBAR_GAP 屏幕像素；
  不做夹取 / 翻转 / 侧移。卡片与可视区完全不相交时只隐藏（visible=false），重新相交自动恢复。
  所有触发源都走 requestPlacement()：同一帧最多一次有效测量与一次位置写入。
*/

interface BoardCardHandle {
  getCardElement: () => HTMLElement | null;
  getToolbarElement: () => HTMLElement | null;
  /**
   * 受控编辑入口（#7）：进入编辑态并聚焦正文首行。
   * 双击建卡后画布按新卡 ID 找到实例并调用它 —— 不复制第二套「打开编辑器」逻辑，
   * 冲突判断 / 草稿恢复 / 焦点落点全部复用 BoardCard 的既有路径。
   */
  openEditor?: () => void;
}

/** 工具栏宿主：本板面实例自己的 ref（绝不 querySelector 全局查找）。 */
const toolbarHostEl = ref<HTMLElement | null>(null);
/** card.id → BoardCard 暴露的锚点入口（卸载 / 回调收到 null 时删除）。 */
const cardHandles = new Map<string, BoardCardHandle>();
/** v-for 的 :ref 必须是稳定函数，否则每次 patch 都会重新注册（见 registerCardHandle）。 */
const cardRefHandlers = new Map<string, (instance: unknown) => void>();

/*
  建卡后的**一次性焦点交接**（#7 / 契约 §2.1）。

  新卡要等这一轮渲染才挂载，所以不能在建卡那一刻直接 focus：发起方（「添加」菜单 /
  双击空白处）只登记「目标 boardId + cardId」，等这张卡的 BoardCard 实例注册进
  cardHandles 时**匹配且只消费一次**。边界：
  - 请求与消费都走 interactive/cardFocus.ts 的唯一入口（共享 API 就绪时由 store 承载），
    画布不再自己维护第二份「待聚焦 ID」，也不用 setTimeout 猜挂载时机；
  - boardId 不匹配（切到别的板）一律不消费 —— 绝不把焦点交给上一块板或别的卡片；
  - 切板 / 卸载时作废请求，绝不在很久之后突然抢焦点。
*/
watch(currentBoardId, (boardId) => {
  clearSharedCardFocus(store);
  resetBoardScopedRenderResources(boardId);
});

/** 建卡后请求聚焦：只交接「当前板面 + 新卡 id」，由卡片实例挂载时消费。 */
function focusCardAfterCreate(cardId: string): void {
  requestCardFocus(store, currentBoardId.value, cardId);
}

/**
 * 工具栏所有者 = 选中列表的**最后一项**（与 BoardCard 的 isToolbarOwner 逐字同口径），
 * 并且必须是这一帧真的渲染出来的卡：已删除的卡不渲染，自然也不持有工具栏。
 */
const toolbarOwnerId = computed<string | null>(() => {
  const ids = boardState.value?.selection ?? [];
  const last = ids.length ? ids[ids.length - 1] : null;
  if (!last) return null;
  return renderedCardIndex.value.has(last) ? last : null;
});
/**
 * R1：当前工具栏所有者的真实完整挂载（支持显示真实工具栏），不是点击产生的临时 pin。
 * 仅「选中列表最后一项且确实渲染」这一张保持完整；换所有者 / 取消选择 / 删除 / 切板 / 卸载时释放，
 * 所以依次点击 500 张卡片最多只有当前所有者一张完整挂载，其余回到轻量层。
 */
watch(
  toolbarOwnerId,
  (owner) => {
    const previousOwner = toolbarMountIds.value;
    const next = owner && renderedCardIndex.value.has(owner) && !hiddenMemberIds.value.has(owner) ? new Set([owner]) : new Set<string>();
    toolbarMountIds.value = next;
    for (const id of pins.activation) {
      if (!next.has(id) && !pins.editing.has(id) && !pins.dragging.has(id) && !pins.resizing.has(id) && !pins.connecting.has(id) && activationPendingEdit !== id) {
        setInteractionPin(pins, "activation", id, false);
      }
    }
    if (!pins.activation.size) clearActivationTimer();
    if (recentActivation && !next.has(recentActivation.cardId) && !pins.activation.has(recentActivation.cardId)) {
      // 选中的工具栏所有者换人：旧的连续激活资格不再有效（同一卡片的新按下会重新记录）。
      if (recentActivation.cardId !== owner) recentActivation = null;
    }
    if (previousOwner.size === next.size && [...next].every((id) => previousOwner.has(id))) {
      // 所有者集合没变时不重复刷新 pinnedCardIdSet；pin 变化已由对应 updateInteractionPin 刷新。
      return;
    }
    refreshPins();
  },
  { immediate: true },
);

function cardRefFor(cardId: string): (instance: unknown) => void {
  let handler = cardRefHandlers.get(cardId);
  if (!handler) {
    handler = (instance: unknown) => registerCardHandle(cardId, instance);
    cardRefHandlers.set(cardId, handler);
  }
  return handler;
}

/** 按 card.id 注册 / 注销 BoardCard 实例：只登记实例，不写任何板面状态。 */
function registerCardHandle(cardId: string, instance: unknown): void {
  const handle = instance as BoardCardHandle | null;
  const usable = handle && typeof handle.getCardElement === "function" ? handle : null;
  const previous = cardHandles.get(cardId) ?? null;
  if (usable) {
    cardHandles.set(cardId, usable);
    /**
     * 目标卡挂载了：把这一次焦点请求交给它（**匹配 boardId + cardId** 才消费，只消费一次）。
     * 只调 BoardCard 的受控入口 openEditor —— 编辑 / 草稿恢复 / 冲突判断都在卡片里，
     * 这里不改任何板面状态。
     */
    if (consumeSharedCardFocus(store, currentBoardId.value, cardId)) {
      updateInteractionPin("pendingFocus", cardId, false);
      if (activationPendingEdit === cardId) activationPendingEdit = null;
      usable.openEditor?.();
      // 若这是 R1 双击交接：真正的 editing 事件会接管挂载保护；这里只结束"待交接"标记。
      if (pins.activation.has(cardId) && pins.editing.has(cardId)) releaseActivation(cardId);
    }
  } else {
    cardHandles.delete(cardId);
    cardRefHandlers.delete(cardId);
  }
  // 同一个实例的重复回调（函数 ref 每次 patch 都会被调用）不是几何变化，不排新帧
  if (usable === previous) return;
  if (toolbarOwnerId.value === cardId) requestPlacement();
}

/* ---- 单帧合并调度：所有触发源都走这里 ---------------------------------- */

let placementFrame: number | null = null;
let placementDirty = false;
let lastMeasureStamp = -1;

/** 请求一次定位：同一帧只做一次有效测量与一次位置写入，后续请求只置脏标记。 */
function requestPlacement(): void {
  placementDirty = true;
  if (placementFrame !== null) return;
  placementFrame = requestAnimationFrame((stamp: number) => {
    placementFrame = null;
    if (!placementDirty) return;
    placementDirty = false;
    applyToolbarPlacement(stamp);
  });
}

/* ---- 几何过渡跟随：逐帧测量直到静止 / 超时，空闲不跑 rAF --------------- */

/** 安全时限：再慢的过渡也不会让逐帧循环一直跑下去。 */
const FOLLOW_TIMEOUT_MS = 600;
/** 连续这么多帧没有位移就认为静止，做最后一次定位并停止。 */
const FOLLOW_STABLE_FRAMES = 3;
const FOLLOW_EPSILON = 0.5;

let followFrame: number | null = null;
let followDeadline = 0;
let followStable = 0;
let followLast: { left: number; top: number; width: number; height: number } | null = null;
let anchorCardEl: HTMLElement | null = null;
let anchorOwnerId: string | null = null;
/** 锚点是不是来自真实 DOM 外框（jsdom 里是数学兜底，没有几何可跟随）。 */
let anchorFromDom = false;
let cardResizeObserver: ResizeObserver | null = null;
let toolbarResizeObserver: ResizeObserver | null = null;
let hostResizeObserver: ResizeObserver | null = null;
let viewportResizeObserver: ResizeObserver | null = null;
let observedToolbarEl: HTMLElement | null = null;
/** 上一次实测到的工具栏宽度（收起时量不到，用它避免把可见性自锁在 false）。 */
let lastToolbarWidth = 0;

function nowMs(): number {
  return typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now();
}

/** 锚点卡片是否有 left / top / width / height（或 transform）的几何过渡。 */
function cardHasGeometryTransition(element: HTMLElement | null): boolean {
  if (!element || typeof getComputedStyle !== "function") return false;
  let style: CSSStyleDeclaration;
  try {
    style = getComputedStyle(element);
  } catch {
    return false;
  }
  const properties = String(style.transitionProperty ?? "")
    .split(",")
    .map((item) => item.trim());
  const durations = String(style.transitionDuration ?? "")
    .split(",")
    .map((item) => item.trim());
  const tracked = ["left", "top", "width", "height", "transform", "all"];
  return properties.some((property, index) => {
    if (!tracked.includes(property)) return false;
    const duration = durations.length ? durations[index % durations.length] : "";
    return Number.parseFloat(duration) > 0;
  });
}

function endFollow(): void {
  if (followFrame !== null) {
    cancelAnimationFrame(followFrame);
    followFrame = null;
  }
  followStable = 0;
  followLast = null;
  followDeadline = 0;
}

/** 过渡进行中：逐帧测量；连续若干帧静止或超过安全时限后做最后一次定位并停止。 */
function startFollow(): void {
  if (followFrame !== null) return;
  // jsdom 没有真实布局：没有几何可跟随，也不在这里空转
  if (!anchorFromDom) return;
  // 减少动画 / 没有几何过渡：绝不进入循环
  if (prefersReducedMotion()) return;
  if (!cardHasGeometryTransition(anchorCardEl)) return;
  followStable = 0;
  followLast = null;
  followDeadline = nowMs() + FOLLOW_TIMEOUT_MS;
  followFrame = requestAnimationFrame(stepFollow);
}

function stepFollow(stamp: number): void {
  followFrame = null;
  applyToolbarPlacement(stamp);
  const element = anchorCardEl;
  const rect = element && element.isConnected ? element.getBoundingClientRect() : null;
  if (!rect) {
    endFollow();
    return;
  }
  const previous = followLast;
  const still =
    previous !== null &&
    Math.abs(rect.left - previous.left) < FOLLOW_EPSILON &&
    Math.abs(rect.top - previous.top) < FOLLOW_EPSILON &&
    Math.abs(rect.width - previous.width) < FOLLOW_EPSILON &&
    Math.abs(rect.height - previous.height) < FOLLOW_EPSILON;
  followLast = { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
  followStable = still ? followStable + 1 : 0;
  if (followStable >= FOLLOW_STABLE_FRAMES || nowMs() >= followDeadline) {
    endFollow();
    return;
  }
  followFrame = requestAnimationFrame(stepFollow);
}

/** 过渡重新开始（transitionrun）：重新进入跟随，保证逐帧贴住卡片。 */
function onAnchorTransitionRun(): void {
  startFollow();
}

function attachAnchor(element: HTMLElement | null): void {
  if (anchorCardEl === element) return;
  if (anchorCardEl) anchorCardEl.removeEventListener("transitionrun", onAnchorTransitionRun);
  anchorCardEl = element;
  if (element) element.addEventListener("transitionrun", onAnchorTransitionRun);
  endFollow();
}

/** 切换所有者时重新绑定锚点、两个 ResizeObserver 与过渡监听。 */
function bindAnchorObservers(cardId: string, handle: BoardCardHandle): void {
  const element = handle.getCardElement();
  if (anchorOwnerId !== cardId || anchorCardEl !== element) {
    anchorOwnerId = cardId;
    attachAnchor(element);
    cardResizeObserver?.disconnect();
    cardResizeObserver = null;
  }
  if (element && !cardResizeObserver && typeof ResizeObserver === "function") {
    cardResizeObserver = new ResizeObserver(() => requestPlacement());
    cardResizeObserver.observe(element);
  }
  const toolbarElement = handle.getToolbarElement();
  if (toolbarElement !== observedToolbarEl) {
    toolbarResizeObserver?.disconnect();
    toolbarResizeObserver = null;
    observedToolbarEl = toolbarElement;
    if (toolbarElement && typeof ResizeObserver === "function") {
      toolbarResizeObserver = new ResizeObserver(() => requestPlacement());
      toolbarResizeObserver.observe(toolbarElement);
    }
  }
}

/** 卸载 / 切板 / 失去所有者：断开全部观察器与过渡监听，取消跟随。 */
function unbindAnchor(): void {
  anchorOwnerId = null;
  attachAnchor(null);
  cardResizeObserver?.disconnect();
  cardResizeObserver = null;
  toolbarResizeObserver?.disconnect();
  toolbarResizeObserver = null;
  observedToolbarEl = null;
  endFollow();
}

/* ---- 测量与写入 -------------------------------------------------------- */

function elementScreenRect(element: Element | null | undefined): OverlayRect | null {
  if (!element || typeof element.getBoundingClientRect !== "function") return null;
  const rect = element.getBoundingClientRect();
  const left = finiteNumber(rect.left);
  const top = finiteNumber(rect.top);
  const right = Number.isFinite(rect.right) ? finiteNumber(rect.right) : left + finiteNumber(rect.width);
  const bottom = Number.isFinite(rect.bottom) ? finiteNumber(rect.bottom) : top + finiteNumber(rect.height);
  return { left, top, right, bottom };
}

/**
 * 锚点唯一来源：所属卡片的真实 DOM 外框。
 * 只有「元素不存在 / 未 isConnected / 外框宽高都为 0」时才退回数学结果 ——
 * 那是 **jsdom 专用兜底**（测试环境没有真实布局），真实浏览器一律用 DOM 外框。
 */
function measureAnchoredCard(handle: BoardCardHandle, card: BoardCardModel): { rect: OverlayRect; fromDom: boolean } {
  const element = handle.getCardElement();
  const rect = element && element.isConnected ? elementScreenRect(element) : null;
  if (rect && rect.right - rect.left > 0 && rect.bottom - rect.top > 0) return { rect, fromDom: true };
  const viewRect = elementScreenRect(viewportEl.value) ?? { left: 0, top: 0, right: 0, bottom: 0 };
  const display = displayRect(card);
  const scale = scaleSafe.value;
  // 与 screenPointOfBoard 同一口径：视口原始矩形 + 完整 view（世界原点偏移 + 缩放）
  const left = viewRect.left + display.x * scale + finiteNumber(view.value.x);
  const top = viewRect.top + display.y * scale + finiteNumber(view.value.y);
  const height = card.folded ? 60 : display.h;
  return {
    rect: { left, top, right: left + display.w * scale, bottom: top + height * scale },
    fromDom: false,
  };
}

/** 宿主外框与自身布局盒的实测比例（hostRect / offsetWidth）；量不到就按 1（不缩放）。 */
function hostScaleOf(host: HTMLElement, rect: OverlayRect): { x: number; y: number } {
  const width = rect.right - rect.left;
  const height = rect.bottom - rect.top;
  const scaleX = host.offsetWidth > 0 && width > 0 ? width / host.offsetWidth : 1;
  const scaleY = host.offsetHeight > 0 && height > 0 ? height / host.offsetHeight : 1;
  return {
    x: Number.isFinite(scaleX) && scaleX > 0 ? scaleX : 1,
    y: Number.isFinite(scaleY) && scaleY > 0 ? scaleY : 1,
  };
}

function setOverlay(left: number, top: number, visible: boolean): void {
  const previous = overlay.value;
  if (previous.left === left && previous.top === top && previous.visible === visible) return;
  overlay.value = { left, top, visible };
}

/**
 * 本帧唯一的一次有效测量与位置写入。
 *
 * 顺序固定为「先量卡片外框 → 再量工具栏高度 → 最后写位置」，三段全部在**同一帧内**完成，
 * 不跨帧混用；坐标一律不取整（不引入任何取整 / 补偿常数），
 * 因此底边到卡片顶边只剩浏览器子像素舍入带来的 <0.2px 误差。
 * 工具栏自身高度变化（换行 / 文案）由它的 ResizeObserver 触发下一帧复测。
 *
 * stamp 由 requestAnimationFrame 传入：同一帧里的第二个调用直接返回（见 lastMeasureStamp），
 * 于是「统一请求入口」与「过渡跟随」共用同一帧预算，不会重复测量 / 重复写位置。
 */
function applyToolbarPlacement(stamp?: number): void {
  const currentStamp = stamp ?? nowMs();
  if (currentStamp === lastMeasureStamp) return;
  lastMeasureStamp = currentStamp;

  const host = toolbarHostEl.value;
  const ownerId = toolbarOwnerId.value;
  const handle = ownerId ? cardHandles.get(ownerId) ?? null : null;
  if (!host || !ownerId || !handle) {
    unbindAnchor();
    overlaySettled.value = false;
    setOverlay(0, 0, false);
    return;
  }
  const current = boardState.value;
  const card = current ? cardById(current, ownerId) : null;
  if (!card) {
    unbindAnchor();
    overlaySettled.value = false;
    setOverlay(0, 0, false);
    return;
  }

  bindAnchorObservers(ownerId, handle);

  const hostRect = elementScreenRect(host);
  if (!hostRect) {
    overlaySettled.value = false;
    setOverlay(0, 0, false);
    return;
  }
  const measured = measureAnchoredCard(handle, card);
  anchorFromDom = measured.fromDom;
  const cardRect = measured.rect;

  const toolbarElement = handle.getToolbarElement();
  const toolbarRect = toolbarElement && toolbarElement.isConnected ? elementScreenRect(toolbarElement) : null;
  const toolbarHeight =
    toolbarRect && toolbarRect.bottom - toolbarRect.top > 0 ? toolbarRect.bottom - toolbarRect.top : TOOLBAR_H;

  const hostScale = hostScaleOf(host, hostRect);
  const placed = placeToolbarRelativeToCard({
    cardRect,
    hostRect,
    anchorAtCard: true,
    toolbarHeight,
    toolbarWidth: toolbarRect && toolbarRect.right > toolbarRect.left ? toolbarRect.right - toolbarRect.left : lastToolbarWidth,
    gap: TOOLBAR_GAP,
    hostScale,
  });
  /*
    工具栏的屏幕外框：由「宿主原点 + 本帧 placement × 宿主实测缩放」算出 ——
    与写入位置同一份数据（placed）与同一份实测比例（hostScale），不另起一套换算；
    宽高也取本帧实测值。
    量不到宽度（工具栏被 v-show 收起时外框恒为 0）时沿用上一次实测宽度；
    从未量到过就只按竖向判断 —— 否则 display: none 会把宽高都变成 0，
    visible 会自锁在 false、再也回不来。
  */
  const widthThisFrame = toolbarRect ? toolbarRect.right - toolbarRect.left : 0;
  if (widthThisFrame > 0) lastToolbarWidth = widthThisFrame;
  const toolbarWidth = widthThisFrame > 0 ? widthThisFrame : lastToolbarWidth;

  /*
    可见性（状态诚实口径）：卡片与板面可视区相交 **且** 工具栏（按即将写入的位置算出的屏幕外框）
    与板面可视区相交，才算可见。二者缺一不可：
    - 卡片完全离屏：本来就不该有工具栏；
    - 卡片只部分可见、工具栏整条落在可视区上沿之外：宿主 overflow: hidden 会把它整条裁掉
      （屏幕上看不见、也点不到），此时 visible=false 才是诚实的，不会出现「标着可见却什么都没有」。
    严格相交（边贴边不算），部分相交照常显示；位置规则一个字都没改，这里只决定显隐。
    jsdom 量不到容器几何（宽高为 0）时不做隐藏判断 —— 不能把「测试环境没有布局」
    当成「卡片在视口外」。
  */
  const viewRect = elementScreenRect(viewportEl.value);
  const hasViewportGeometry = Boolean(
    viewRect && viewRect.right - viewRect.left > 0 && viewRect.bottom - viewRect.top > 0,
  );
  let visible = true;
  if (hasViewportGeometry) {
    const board: OverlayRect = viewRect as OverlayRect;
    const cardIntersects = rectsIntersect(cardRect, board);
    if (cardIntersects) {
      const toolbarScreen: OverlayRect = {
        left: hostRect.left + placed.left * hostScale.x,
        top: hostRect.top + placed.top * hostScale.y,
        right: hostRect.left + (placed.left + toolbarWidth) * hostScale.x,
        bottom: hostRect.top + (placed.top + toolbarHeight) * hostScale.y,
      };
      visible =
        toolbarWidth > 0
          ? rectsIntersect(toolbarScreen, board)
          : toolbarScreen.bottom > board.top && toolbarScreen.top < board.bottom;
    } else {
      visible = false;
    }
  }

  const wasHidden = !overlay.value.visible;
  setOverlay(placed.left, placed.top, visible);
  overlaySettled.value = true;
  // 从隐藏恢复到显示：工具栏元素是这一帧才挂上的，补量一次真实高度（只补一次）
  if (visible && wasHidden && !(toolbarRect && toolbarRect.bottom - toolbarRect.top > 0)) {
    requestPlacement();
    return;
  }
  if (visible) startFollow();
}

/** 恰好选中一张卡片时的那一张（连接点层用）。 */
const primarySelectedId = computed(() => {
  const current = boardState.value;
  if (!current || current.selection.length !== 1) return null;
  return current.selection[0];
});

/*
  触发源全部走 requestPlacement()：所有者 / 选择变化、view（scale / x / y）与真实 scroll、
  展开集合、store 状态（commit / 撤销 / 重做）、窗口 resize、宿主与锚点的 ResizeObserver、
  工具栏 ResizeObserver、拖动 pointermove、尺寸预览与提交、挂载与恢复。
  这里刻意**不**监听 layoutPlan：定位只读 DOM 几何，不把显示布局卷进来。
*/
watch(
  () => [view.value.scale, view.value.x, view.value.y, store.expandedCardIds],
  () => requestPlacement(),
);
watch(toolbarOwnerId, () => {
  // 换了所有者：先隐藏，等这一帧测完再显示（位置绝不会停留在上一张卡上）
  overlaySettled.value = false;
  requestPlacement();
});
watch(boardState, () => requestPlacement());

// --- 关系连接点：宿主交给交互层（BoardResizeLayer） -------------------------

/**
 * 关系连接点的宿主：**恰好选中一张、未折叠**的卡片才有
 * （与改动前的显示条件逐条一致 —— 原条件写在 BoardCard 模板里：selected && !folded && !multi）。
 *
 * 为什么放在 BoardResizeLayer 那一层：连接点原来画在卡片内部（.board-surface 的缩放层叠
 * 上下文里），四边中点正好落在同层 10px 的尺寸热区下面，真实鼠标按下先被尺寸调整接走。
 * 现在它与尺寸把手共用**同一份显示坐标**（displayRect）与**同一个不随画布缩放的层**：
 * 位置 = displayRect × scale，缩到 25% 时命中区仍是屏幕像素。
 *
 * 这里**不**看 resizeDisabled：拖线 / 关系编辑进行中连接点照常在（与改动前一致）；
 * 尺寸把手让不让路由 resizeBoxes 自己决定。
 */
const connectBoxes = computed<Record<string, LayoutRect>>(() => {
  const out: Record<string, LayoutRect> = {};
  const current = boardState.value;
  const cardId = primarySelectedId.value;
  if (!current || !cardId) return out;
  const card = liveCardById.value.get(cardId);
  if (!card || card.deleted || card.folded || hiddenMemberIds.value.has(cardId)) return out;
  out[cardId] = displayRect(card);
  return out;
});

// --- 卡片操作 -------------------------------------------------------------

function onCardPatch(cardId: string, patch: Partial<BoardCardModel>, label: string) {
  const current = boardState.value;
  if (!current) return;
  let next = updateCard(current, cardId, patch);
  /**
   * Phase 2-C「恢复」路径：图片解码后 BoardCard 通过 patch 写入 meta.display（真实比例）。
   * 比例一出现就把这张卡的 w/h 收敛到它 —— 与拖动 / 键盘 / 组缩放 / resize 同一份约束；
   * 非图片卡 ratio 为 null，一个字段都不改。
   */
  const card = cardById(next, cardId);
  const ratio = card ? imageRatioForCard(card) : null;
  if (card && ratio !== null && !isAspectSatisfied({ w: card.w, h: card.h }, ratio)) {
    const size = constrainCardSizeForCard(
      card,
      { w: card.w, h: card.h },
      { w: card.w, h: card.h },
      { driver: "width" },
    );
    if (!sameSize(size.w, card.w) || !sameSize(size.h, card.h)) {
      next = updateCard(next, cardId, { w: size.w, h: size.h });
    }
  }
  commit(next, label);
}

function onCardToggle(cardId: string, flag: "checked" | "hidden" | "folded" | "bookmarked" | "participation") {
  const current = boardState.value;
  if (!current) return;
  const card = cardById(current, cardId);
  if (!card) return;
  if (flag === "participation") {
    const included = participationOf(card) !== "included";
    commit(
      setParticipation(current, cardId, included),
      included ? "加入讨论范围" : "退出讨论范围",
    );
    return;
  }
  if (flag === "checked") {
    const checked = !card.checked;
    // 参与状态是 v2 的唯一事实源（§5.1）：勾选 / 取消必须同时写 participation，避免旧 checked 与它打架。
    // 文案用 R9 的口径「作为互动材料」——这只控制是否主动纳入互动上下文，不是操作系统文件访问权限。
    commit(
      updateCard(current, cardId, { checked, participation: checked ? "included" : "excluded" }),
      checked ? "勾选注释（本次作为互动材料）" : "取消勾选",
    );
    return;
  }
  if (flag === "hidden") {
    /*
      #08/#54/#54-文案12：隐藏快捷入口同样写三态 —— 隐藏 = 隐藏且不参与；
      恢复默认只回到「显示但不参与」，绝不自动重新授权读取。
    */
    const target: CardVisibilityState = card.hidden ? "displayed_excluded" : "hidden_excluded";
    commit(setCardVisibilityState(current, cardId, target), target === "hidden_excluded" ? "隐藏卡片（隐藏且不参与）" : "恢复显示（显示但不参与）");
    return;
  }
  if (flag === "folded") {
    commit(updateCard(current, cardId, { folded: !card.folded }), card.folded ? "展开卡片" : "折叠卡片");
    return;
  }
  commit(updateCard(current, cardId, { bookmarked: !card.bookmarked }), card.bookmarked ? "取消书签" : "加书签");
}

/**
 * #08/#54：三态入口的唯一落点。只改 hidden + participation（板面既有字段），
 * 与选择 / 预览 / 框选 / 提交完成无关；写板面走既有 commit（含保存与撤回能力）。
 */
function onCardVisibility(cardId: string, state: CardVisibilityState) {
  const current = boardState.value;
  if (!current) return;
  commit(setCardVisibilityState(current, cardId, state), "设置参与三态：" + CARD_VISIBILITY_LABELS[state]);
}

/**
 * 卡面文件行「预览」→ 页面（契约 §2.3）。
 *
 * 画布不创建预览宿主、也不碰聊天侧的 preview store：只把真实身份交给页面，
 * 由页面决定把它挂在哪个位置。身份 = 当前 boardId + 卡片 id + 附件 id。
 */
function onCardMaterialPreview(payload: { cardId: string; attachmentId: string | null }): void {
  const boardId = String(currentBoardId.value ?? "");
  if (!boardId || !payload?.cardId) return;
  emit("material-preview", {
    boardId,
    cardId: payload.cardId,
    attachmentId: payload.attachmentId ?? null,
  });
}

/**
 * 删除卡片时，它上面的编辑草稿的去向（收尾轮 07）。
 *
 * 这里只**登记**「这次板面变更成功后清掉这张卡的草稿」，不做真正的清除：
 * 删除还要经过影响确认与保存 —— 未确认、保存失败、用户取消的期间，
 * 草稿候选与本机恢复来源都必须原样留着（否则取消后新输入就找不回来了）。
 * 真正的清除由 store 在保存回执对应当前候选、且没有任何更新候选时按登记版本执行。
 * 没有草稿的卡片不登记，免得留下无意义的删除依据。
 */
function forgetCardDraft(cardId: string): void {
  if (!store.hasCardDraft(cardId)) return;
  store.requestDraftClear(cardDraftKey(cardId));
}

function onCardRemove(cardId: string) {
  const current = boardState.value;
  if (!current) return;
  commit(removeCard(current, cardId), "删除卡片（撤回这条材料或注释）");
  forgetCardDraft(cardId);
  forgetCardRenderState(cardId);
}

function onCardDuplicate(cardId: string) {
  const current = boardState.value;
  if (!current) return;
  // 复制只对这张卡片生效：多选时工具栏不显示「复制」，不会把单卡片编辑应用到整组
  commit(duplicateCard(current, cardId), "复制卡片");
}

/**
 * 菜单「移出组」（F07）：卡片**没有落点**，必须给它找组外最近的合理空位；
 * 剩余成员按既定纵向排列收拢、组框同步，成员变化与最终位置作为**一次提交**
 * （撤销一次就回到移出前，重做结果一致）。拖动出组不走这里（落点已有避让规则）。
 */
function commitLeaveGroup(current: BoardState, cardIds: string[]) {
  const outcome = leaveGroupToFreeSpots(current, cardIds);
  if (!outcome.placements.length) {
    notice.value = "所选卡片不在任何组里：没有需要移出的对象。";
    return;
  }
  commit(outcome.state, cardIds.length > 1 ? "把所选卡片移出组（自动避开重叠）" : "把卡片移出组（自动避开重叠）");
  const spilled = outcome.placements.filter((item) => !item.free);
  if (spilled.length) {
    const names = spilled
      .map((item) => {
        const card = cardById(outcome.state, item.cardId);
        return card ? cardSummary(card) : "卡片";
      })
      .join("、");
    notice.value =
      "已移出组，但没有找到完全不重叠的空位：" +
      names +
      " 停在最接近可行的位置，仍与其他对象有重叠，请手动拖开。";
    return;
  }
  const moved = outcome.placements.some((item) => item.moved);
  notice.value = moved
    ? "已移出组：卡片放到组外最近的空位，其余成员已按顺序收拢。"
    : "已移出组：位置不变（本来就在组外空位上），空掉的组会自动消失。";
}

function onCardLeaveGroup(cardId: string) {
  const current = boardState.value;
  if (!current) return;
  commitLeaveGroup(current, [cardId]);
}

function onCardJoinGroup(cardId: string, groupId: string) {
  const current = boardState.value;
  if (!current) return;
  commit(joinGroup(current, cardId, groupId), "把卡片加入组");
}

function deleteSelected() {
  const current = boardState.value;
  if (!current) return;
  // #43/#58：只删除当前可见的对象；收起组里的成员不在删除范围内。
  const removed = [...visibleSelectedIds.value];
  if (!removed.length) return;
  let next = current;
  for (const cardId of removed) next = removeCard(next, cardId);
  commit(next, "删除所选卡片（撤回材料或注释）");
  // 被删卡片上的编辑草稿同样要同步清除（§11.2）
  for (const cardId of removed) {
    forgetCardDraft(cardId);
    // R1/R2：删除后立即释放该卡的显示态 pin / 短期 activation / 连续双击记录与阅读位置，不留下已删卡的挂载保护。
    forgetCardRenderState(cardId);
  }
}

// --- 分组与顺序 -----------------------------------------------------------

function onGroupOp(op: GroupOp, groupId?: string) {
  const current = boardState.value;
  if (!current) return;
  const selected = current.selection.filter((cardId) => Boolean(cardById(current, cardId)));
  if (op === "form") {
    commit(createGroup(current, selected), "把所选卡片分成一组");
    return;
  }
  if (op === "join" && groupId) {
    let next = current;
    for (const cardId of selected) next = joinGroup(next, cardId, groupId);
    commit(next, "把所选卡片加入组");
    return;
  }
  if (op === "leave") {
    commitLeaveGroup(current, selected);
    return;
  }
  const targets = selectedGroupIds.value;
  if (!targets.length) {
    notice.value = "所选卡片不在任何组里：先用「所选成组」或把卡片拖到一起。";
    return;
  }
  if (op === "dissolve") {
    let next = current;
    for (const id of targets) next = dissolveGroup(next, id);
    commit(next, "解除组");
    return;
  }
  if (op === "ordered" || op === "unordered") {
    let next = current;
    for (const id of targets) next = setGroupOrdered(next, id, op === "ordered");
    commit(next, op === "ordered" ? "设为有序组（序号表示顺序）" : "取消有序（摆放不代表先后）");
    return;
  }
  if (op === "merge") {
    if (targets.length < 2) {
      notice.value = "合并组需要所选卡片分布在两个以上的组里。";
      return;
    }
    let next = current;
    const target = targets[0];
    for (const id of targets.slice(1)) next = mergeGroups(next, id, target);
    commit(next, "合并组（新组用默认名，成员连续插入）");
  }
}

function onMoveMember(groupId: string, cardId: string, index: number) {
  const current = boardState.value;
  if (!current) return;
  const group = groupById(current, groupId);
  if (!group || !group.members.includes(cardId)) return;
  commit(joinGroup(current, cardId, groupId, index), "调整组内顺序");
}

function onGroupRename(groupId: string, name: string) {
  const current = boardState.value;
  if (!current) return;
  commit(renameGroup(current, groupId, name), "改组名");
}

function onToggleOrdered(groupId: string, ordered: boolean) {
  const current = boardState.value;
  if (!current) return;
  commit(setGroupOrdered(current, groupId, ordered), ordered ? "设为有序组（序号表示顺序）" : "取消有序（摆放不代表先后）");
}

function onDissolveGroup(groupId: string) {
  const current = boardState.value;
  if (!current) return;
  commit(dissolveGroup(current, groupId), "解除组");
}

function onLeaveMember(groupId: string, cardId: string) {
  const current = boardState.value;
  if (!current) return;
  // 组内成员条上的「移出」与卡片菜单同一条语义（F07）：组外找空位 + 一次提交。
  void groupId;
  commitLeaveGroup(current, [cardId]);
}

// --- Phase 2-B 接线：组标题拖整组 / 组框缩放（组件只发意图，这里落板面） ---

interface BoardObstacle {
  id: string;
  kind: "card" | "group";
  frame: V2Rect;
  groupId: string | null;
}

/** 组以外的全部对象（其它组框 + 不在本组的卡片）：避让的最小障碍集合。 */
function otherBoardObjects(groupId: string): BoardObstacle[] {
  const group = groups.value.find((item) => item.id === groupId);
  const memberIds = new Set(group?.members ?? []);
  const others: BoardObstacle[] = [];
  for (const item of groups.value) {
    if (item.id === groupId || item.deleted) continue;
    others.push({ id: item.id, kind: "group", frame: groupRect(item), groupId: null });
  }
  for (const card of liveCards.value) {
    if (memberIds.has(card.id)) continue;
    others.push({ id: card.id, kind: "card", frame: cardRect(card), groupId: groupIdOf(card.id) });
  }
  return others;
}

function onGroupDragStart(groupId: string, point: { x: number; y: number }): void {
  // 同一指针只驱动一种手势：开始拖整组前把别的临时手势清掉（不碰板面状态）
  releaseGestures();
  const current = boardState.value;
  const group = current ? groupById(current, groupId) : null;
  if (!group) return;
  groupDrag.value = {
    groupId,
    delta: { x: 0, y: 0 },
    moved: false,
    startClient: { x: point.x, y: point.y },
  };
  notice.value = "";
}

function onGroupDragMove(groupId: string, delta: { dx: number; dy: number }): void {
  const state = groupDrag.value;
  if (!state || state.groupId !== groupId) return;
  if (!state.moved && (Math.abs(delta.dx) > 3 || Math.abs(delta.dy) > 3)) state.moved = true;
  if (!state.moved) return;
  // 屏幕位移 → 板面位移（画布缩放是查看方式，不参与板面坐标）
  state.delta = { x: delta.dx / scaleSafe.value, y: delta.dy / scaleSafe.value };
  requestPlacement();
}

function onGroupDragEnd(groupId: string, delta: { dx: number; dy: number }): void {
  const state = groupDrag.value;
  groupDrag.value = null;
  const moved = Boolean(state?.moved) || Math.abs(delta.dx) > 3 || Math.abs(delta.dy) > 3;
  if (!moved) {
    notice.value = "组没有移动：板面没有产生改动。";
    return;
  }
  commitGroupMove(groupId, {
    x: delta.dx / scaleSafe.value,
    y: delta.dy / scaleSafe.value,
  });
}

function onGroupDragCancel(groupId: string): void {
  if (groupDrag.value?.groupId === groupId) groupDrag.value = null;
  notice.value = "已取消移动组：板面没有改动。";
}

/**
 * 组移动：组框与成员**统一移动一次提交**（组框由 board.ts reflowGroup 从成员派生）。
 *
 * 避让用 A 的 geometry.avoidOverlaps：组是障碍单元、组与自身成员不互算；
 * 到达轮数 / 位移上限仍重叠时如实提示 limited，绝不无限推挤。
 */
function commitGroupMove(groupId: string, boardDelta: { x: number; y: number }): void {
  const current = boardState.value;
  if (!current) return;
  const group = groupById(current, groupId);
  if (!group) return;
  const members = group.members
    .map((cardId) => cardById(current, cardId))
    .filter((card): card is BoardCardModel => Boolean(card));
  if (!members.length) return;

  const movedFrame: V2Rect = {
    x: group.x + boardDelta.x,
    y: group.y + boardDelta.y,
    w: group.w,
    h: group.h,
  };
  const avoided = avoidOverlaps({
    moved: { id: groupId, kind: "group", frame: movedFrame, groupId: null },
    others: otherBoardObjects(groupId),
    gap: DEFAULT_LAYOUT_GAP,
  });
  const applied = { x: avoided.frame.x - group.x, y: avoided.frame.y - group.y };

  let next = current;
  for (const member of members) {
    next = updateCard(next, member.id, {
      x: Math.round(member.x + applied.x),
      y: Math.round(member.y + applied.y),
    });
  }
  if (!stateDiffers(normalizeState(current), normalizeState(next))) {
    notice.value = "组没有移动：板面没有产生改动。";
    return;
  }
  commit(next, "移动组（组框与成员一起移动）");
  if (avoided.limited) {
    notice.value = "组与其它对象仍有重叠（" + avoided.blockers.length + " 处）：已停在能到达的位置，没有无限推挤。";
  } else if (avoided.adjusted) {
    notice.value = "组已让开其它对象（不会移动别的卡片）。";
  }
}

/** 组框内部的成员区域（与 board.ts reflowGroup 同一份留白）。 */
function groupMemberAreaOf(rect: V2Rect): V2Rect {
  return {
    x: rect.x + GROUP_PAD_X,
    y: rect.y + GROUP_HEADER_HEIGHT,
    w: Math.max(1, rect.w - GROUP_PAD_X * 2),
    h: Math.max(1, rect.h - GROUP_HEADER_HEIGHT - GROUP_PAD_BOTTOM),
  };
}

/** 由成员槽位反推组框（与 reflowGroup 同口径；用于如实说明缩放后的组框位置）。 */
function frameOfSlots(slots: Record<string, V2Rect>): V2Rect | null {
  const values = Object.values(slots);
  if (!values.length) return null;
  const left = Math.min(...values.map((rect) => rect.x)) - GROUP_PAD_X;
  const top = Math.min(...values.map((rect) => rect.y)) - GROUP_HEADER_HEIGHT;
  const right = Math.max(...values.map((rect) => rect.x + rect.w)) + GROUP_PAD_X;
  const bottom = Math.max(...values.map((rect) => rect.y + rect.h)) + GROUP_PAD_BOTTOM;
  return { x: left, y: top, w: Math.max(1, right - left), h: Math.max(1, bottom - top) };
}

/**
 * 组缩放的一次规划（A 的 planGroupResize）：右 / 下 / 右下把手改变组框，成员按比例适配。
 *
 * 图片成员的 aspectRatio 来自 C 的 meta.display（未知传 null → 按普通成员处理，不猜比例）；
 * 组框与全部成员槽位摊成**一份原子清单**（groupResizeFrameChanges），一次提交。
 */
function planGroupResizeFor(
  groupId: string,
  edge: GroupResizeEdge,
  boardDelta: { x: number; y: number },
): GroupResizePreview | null {
  const current = boardState.value;
  const group = current ? groupById(current, groupId) : null;
  if (!current || !group) return null;
  const startGroup = groupRect(group);
  const nextGroup: V2Rect = {
    x: startGroup.x,
    y: startGroup.y,
    w: Math.max(1, startGroup.w + (edge === "e" || edge === "se" ? boardDelta.x : 0)),
    h: Math.max(1, startGroup.h + (edge === "s" || edge === "se" ? boardDelta.y : 0)),
  };
  const members = group.members
    .map((cardId) => cardById(current, cardId))
    .filter((card): card is BoardCardModel => Boolean(card))
    .map((card) => ({ id: card.id, frame: cardRect(card), aspectRatio: imageRatioForCard(card) }));
  if (!members.length) return null;

  const result = planGroupResize({
    frame: groupMemberAreaOf(startGroup),
    nextFrame: groupMemberAreaOf(nextGroup),
    members,
    gap: DEFAULT_LAYOUT_GAP,
    padding: 0,
  });
  const slots: Record<string, V2Rect> = {};
  for (const change of groupResizeFrameChanges(groupId, result)) {
    if (change.kind === "card") slots[change.id] = { ...change.frame };
  }
  return { slots, frame: frameOfSlots(slots) ?? groupRect(group), issues: [...result.issues] };
}

function onGroupResizeStart(groupId: string, edge: GroupResizeEdge, _point: { x: number; y: number }): void {
  releaseGestures();
  const current = boardState.value;
  const group = current ? groupById(current, groupId) : null;
  if (!group) return;
  groupResize.value = { groupId, edge, moved: false, preview: null };
  notice.value = "";
}

function onGroupResizeMove(
  groupId: string,
  edge: GroupResizeEdge,
  delta: { dx: number; dy: number },
): void {
  const state = groupResize.value;
  if (!state || state.groupId !== groupId) return;
  if (!state.moved && (Math.abs(delta.dx) > 3 || Math.abs(delta.dy) > 3)) state.moved = true;
  if (!state.moved) return;
  state.preview = planGroupResizeFor(groupId, edge, {
    x: delta.dx / scaleSafe.value,
    y: delta.dy / scaleSafe.value,
  });
  requestPlacement();
}

function onGroupResizeEnd(groupId: string, edge: GroupResizeEdge, delta: { dx: number; dy: number }): void {
  const state = groupResize.value;
  groupResize.value = null;
  const moved = Boolean(state?.moved) || Math.abs(delta.dx) > 3 || Math.abs(delta.dy) > 3;
  if (!moved) {
    notice.value = "组框尺寸没有改动：板面没有产生改动。";
    return;
  }
  const preview = planGroupResizeFor(groupId, edge, {
    x: delta.dx / scaleSafe.value,
    y: delta.dy / scaleSafe.value,
  });
  if (!preview) return;
  commitGroupResize(groupId, preview);
}

function onGroupResizeCancel(groupId: string): void {
  if (groupResize.value?.groupId === groupId) groupResize.value = null;
  notice.value = "已取消调整组框尺寸：板面没有改动。";
}

/** 组框缩放：成员槽位一次提交（组框由 reflowGroup 派生）；图片比例已在规划里约束。 */
function commitGroupResize(groupId: string, preview: GroupResizePreview): void {
  const current = boardState.value;
  if (!current) return;
  let next = current;
  for (const [cardId, rect] of Object.entries(preview.slots)) {
    const card = cardById(next, cardId);
    if (!card) continue;
    const x = Math.round(rect.x);
    const y = Math.round(rect.y);
    const w = Math.max(1, Math.round(rect.w));
    const h = Math.max(1, Math.round(rect.h));
    if (sameSize(x, card.x) && sameSize(y, card.y) && sameSize(w, card.w) && sameSize(h, card.h)) continue;
    next = updateCard(next, cardId, { x, y, w, h });
  }
  if (!stateDiffers(normalizeState(current), normalizeState(next))) {
    notice.value = "组框尺寸没有改动：板面没有产生改动。";
    return;
  }
  let nextGroup = groupById(next, groupId);
  let limited = false;
  /**
   * 缩放后若与其它对象冲突：先对**组本身**做确定性最小避让（整组平移），
   * 不移动无关卡片、不改成员顺序；避让受限时保留用户尺寸并如实提示。
   */
  if (nextGroup) {
    const avoided = avoidOverlaps({
      moved: { id: groupId, kind: "group", frame: groupRect(nextGroup), groupId: null },
      others: otherBoardObjects(groupId),
      gap: DEFAULT_LAYOUT_GAP,
    });
    if (!avoided.limited && avoided.adjusted) {
      const dx = Math.round(avoided.frame.x - nextGroup.x);
      const dy = Math.round(avoided.frame.y - nextGroup.y);
      const shifted = groupById(next, groupId);
      if (shifted && (dx !== 0 || dy !== 0)) {
        for (const cardId of shifted.members) {
          const card = cardById(next, cardId);
          if (!card) continue;
          next = updateCard(next, cardId, { x: card.x + dx, y: card.y + dy });
        }
        nextGroup = groupById(next, groupId);
      }
    } else if (avoided.limited) {
      limited = true;
    }
  }
  commit(next, "调整组框尺寸（成员按比例适配）");
  if (preview.issues.includes("min_clamped")) {
    notice.value = "组框已停在成员最小尺寸上（成员不会小于卡片最小尺寸）。";
  }
  if (limited) {
    notice.value = "缩放后的组框与其它对象仍有重叠：不会无限推挤，可再调整尺寸。";
  }
}

// --- 关系链接：连接点拖线 -------------------------------------------------

/**
 * 指针下的卡片：多个命中时取面积最小的（最具体）。
 *
 * **用当前显示矩形**（displayRect）：拖动 / 尺寸预览之后，卡片 / 连线 / 高亮画在哪，
 * 落点就判在哪 —— 用正式保存矩形（cardRect）会判在一个屏幕上不存在的旧位置上（0.2.5 §四）。
 * 入参 point 已经是板面坐标（boardPointOf 的结果），displayRect 也是板面坐标：
 * 全程板面坐标系比较，**不再乘除 scale**。displayRect 只读，临时显示坐标绝不写回板面。
 */
function hitCardAt(point: { x: number; y: number }, excludeId: string | null): string | null {
  const current = boardState.value;
  if (!current) return null;
  if (!Number.isFinite(point.x) || !Number.isFinite(point.y)) return null;
  // R1：只向稳定索引查询指针附近的小矩形（不是每次 pointermove 遍历整板）。
  // 索引由 stableCardRects 同步；手势覆盖（transientCardRects）在查询时校正，精确判定仍走 pointInRect。
  const epsilon = Math.max(0.01, 0.75 / scaleSafe.value);
  const candidates = stableCardIndex.query(
    { x: point.x - epsilon, y: point.y - epsilon, w: epsilon * 2, h: epsilon * 2 },
    { overrides: transientCardRects.value },
  );
  const candidatesCount = candidates.length;
  const index = renderedCardIndex.value;
  let best: { id: string; area: number } | null = null;
  for (let candidateIndex = 0; candidateIndex < candidatesCount; candidateIndex += 1) {
    const { id } = candidates[candidateIndex];
    if (id === excludeId) continue;
    const card = index.get(id);
    if (!card || card.deleted || hiddenMemberIds.value.has(id)) continue;
    const rect = hitRectOf(card);
    if (!pointInRect(point.x, point.y, rect)) continue; // board.ts 的签名是 (x, y, rect)
    const area = rect.w * rect.h;
    if (!best || area < best.area) best = { id, area };
  }
  return best ? best.id : null;
}

/**
 * 指针下的组框（收起 / 展开都算）：返回 group:<id>。
 *
 * 组框是**关系端点**（契约 §5.3）：拖线可以落在组上。这里只决定「落点指向哪个组」，
 * 是否真的能建链由 finishLinkDraft 按当前板面模型如实回答。
 */
function hitGroupAt(point: { x: number; y: number }, excludeEndpoint: string | null): string | null {
  const current = boardState.value;
  if (!current) return null;
  for (let index = displayGroups.value.length - 1; index >= 0; index -= 1) {
    const group = displayGroups.value[index];
    if (!group || group.deleted) continue;
    const value = GROUP_ENDPOINT_PREFIX + group.id;
    if (value === excludeEndpoint) continue;
    if (pointInRect(point.x, point.y, group)) return value;
  }
  return null;
}

/** 拖线起点所在的组：起点是组端点就直接取组 id，是卡片就按成员关系找。 */
function groupIdOfEndpoint(endpoint: string | null): string | null {
  if (!endpoint) return null;
  const parsed = parseEndpoint(endpoint);
  if (parsed.ok) {
    return parsed.endpoint.kind === "group" ? parsed.endpoint.id : groupIdOf(parsed.endpoint.id);
  }
  return groupIdOf(endpoint);
}

/**
 * 拖线落点：**先卡片（更具体），再组框**；返回裸卡片 id 或 group:<id>。
 *
 * 这就是「不自动升级」的入口：指针在组内成员卡上时命中卡片，即使组框也在指针下面，
 * 目标仍然是那张卡；只有指针落在组框标题 / 空白（没有卡片）时才命中组。
 */
function hitEndpointAt(point: { x: number; y: number }, fromId: string | null): string | null {
  const card = hitCardAt(point, fromId);
  if (card) return card;
  const fromGroup = groupIdOfEndpoint(fromId);
  const ownGroup = fromGroup ? GROUP_ENDPOINT_PREFIX + fromGroup : null;
  return hitGroupAt(point, ownGroup);
}

/**
 * 悬停卡片：精确命中优先；没有精确命中时，在卡片外保留一圈缓冲区。
 * 端点中心在卡片外 6px、命中区还有 17px，没有这圈缓冲区，指针从卡片移向端点时会先丢 hover，
 * 端点会在到达前消失。缓冲区按屏幕像素换算回板面单位，缩小时不会变窄。
 */
function hoveredCardAt(point: { x: number; y: number }): string | null {
  // R1：精确命中与外侧缓冲区都只查稳定索引候选（候选数 = 指针附近少量卡），不再扫描 displayCards。
  const exact = hitCardAt(point, null);
  if (exact) return exact;
  if (!renderedCardIndex.value.size) return null;
  const margin = 32 / scaleSafe.value;
  const queryMargin = margin + Math.max(0.01, 0.75 / scaleSafe.value);
  const candidates = stableCardIndex.query(
    { x: point.x - queryMargin, y: point.y - queryMargin, w: queryMargin * 2, h: queryMargin * 2 },
    { overrides: transientCardRects.value },
  );
  const candidatesCount = candidates.length;
  let bestId: string | null = null;
  let bestDistance = Number.POSITIVE_INFINITY;
  const index = renderedCardIndex.value;
  for (let candidateIndex = 0; candidateIndex < candidatesCount; candidateIndex += 1) {
    const { id } = candidates[candidateIndex];
    const card = index.get(id);
    if (!card || card.deleted || hiddenMemberIds.value.has(id)) continue;
    // 悬停读取与绘制同一份显示帧（拖动中的实时坐标与尺寸预览同样跟随）。
    const rect = hitRectOf(card);
    const dx = point.x < rect.x ? rect.x - point.x : point.x > rect.x + rect.w ? point.x - rect.x - rect.w : 0;
    const dy = point.y < rect.y ? rect.y - point.y : point.y > rect.y + rect.h ? point.y - rect.y - rect.h : 0;
    const distance = Math.hypot(dx, dy);
    if (distance <= margin && distance < bestDistance) {
      bestDistance = distance;
      bestId = id;
    }
  }
  return bestId;
}

/** 指针悬停在组框上（纯显示）：组已有锚点因此可以从圆点变短条。 */
function onBoardHoverMove(event: PointerEvent): void {
  // 没有任何被关系使用的锚点时，悬停状态没有可见效果，不必逐帧做命中测试。
  if (!groupAnchors.value.length && !cardAnchors.value.length) {
    hoveredGroupId.value = null;
    hoveredCardId.value = null;
    return;
  }
  if (dragging.value || panning.value || rectSelect.value || resizing.value || groupDrag.value || groupResize.value || linkDraft.value) {
    return;
  }
  const point = boardPointOf(event);
  // 指针在卡片上或卡片外侧缓冲区时，卡片锚点优先；组框其次。
  const cardId = hoveredCardAt(point);
  hoveredCardId.value = cardId;
  if (cardId) {
    hoveredGroupId.value = null;
    return;
  }
  const endpoint = hitGroupAt(point, null);
  hoveredGroupId.value = endpoint ? endpoint.slice(GROUP_ENDPOINT_PREFIX.length) : null;
}

function onBoardHoverLeave(): void {
  hoveredGroupId.value = null;
  hoveredCardId.value = null;
}

/** 从卡片已连接锚点开始拖线：起点身份仍是裸 card id。 */
function onCardAnchorDown(anchor: CardAnchor, event: PointerEvent): void {
  onConnectStart(anchor.endpoint, event);
}

/** 从组锚点开始拖线：起点身份就是 group:<id>，不是成员卡。 */
function onGroupAnchorDown(anchor: GroupAnchor, event: PointerEvent): void {
  onConnectStart(anchor.endpoint, event);
}

function onConnectStart(fromId: string, event: PointerEvent) {
  event.preventDefault();
  /**
   * 同一指针只驱动一种手势（0.2.5 §三.6）：从连接点开始拖线时，把可能残留的卡片拖动 /
   * 平移 / 框选 / **尺寸调整** 全部清掉 —— 拖线过程中不移动、不拉伸、不成组。
   */
  releaseGestures();
  linkDraft.value = { fromId, point: boardPointOf(event), targetId: null };
  if (!fromId.startsWith("group:")) updateInteractionPin("connecting", fromId, true);
  notice.value = "";
  attachPointerListeners();
}

function finishLinkDraft(allowCreate: boolean) {
  const draft = linkDraft.value;
  if (draft && !draft.fromId.startsWith("group:")) updateInteractionPin("connecting", draft.fromId, false);
  linkDraft.value = null;
  detachPointerListeners();
  const current = boardState.value;
  if (!draft || !current) return;
  if (!allowCreate || !draft.targetId || draft.targetId === draft.fromId) {
    // 拖到无效目标 / 取消：不落盘、也不提供「重试」——没有发生过建链操作。
    lastLinkAttempt = null;
    showNotice("没有建立关系：拖到无效位置或取消时不建链，也不保存半条链接。", { tone: "info" });
    return;
  }
  /*
    F04：端点对已经有关系时**不得**再走 addLink —— 那会用这次拖线传入的空方向 / 空含义
    覆盖原关系（id 变了、含义被清空、曲线之外的语义丢失），并在用户写任何内容前就保存。
    正确语义：无论从哪一端拖过来，都选中 / 打开**原关系**；打开编辑器不等于修改，
    关闭 / 取消原样保留，只有用户明确保存才更新对应字段。
  */
  const existing = linkBetween(current, draft.fromId, draft.targetId);
  if (existing) {
    lastLinkAttempt = null;
    openLinkEditor(existing.id);
    showNotice("这条关系已经存在：已打开原有关系（id、方向、含义与曲线都保留），没有新建，也没有改动。", {
      tone: "info",
    });
    return;
  }
  const created = createLinkOnce(draft.fromId, draft.targetId);
  if (!created) {
    // 保留原操作，提供可重试提示；重试前会再查重（不会建第二条同样的线）。
    lastLinkAttempt = { fromId: draft.fromId, targetId: draft.targetId };
    const reason = store.boardEditBlockedReason
      ? "板面当前不可编辑，关系没有建立。"
      : "端点卡片可能刚被删除，关系没有建立。";
    showNotice(reason + "可以重试这次建链，重复的线不会被建第二次。", {
      tone: "error",
      retry: { label: "重试这次建链", run: retryLastLinkAttempt },
    });
    return;
  }
  lastLinkAttempt = null;
  openLinkEditor(created.id);
}

/**
 * 建一条新线并登记为「本次新建」。返回 null 表示端点已不可用（不落盘）。
 * 建链前再次查重：重试 / 快速重复操作都不会创建同一条线。
 */
function createLinkOnce(fromId: string, targetId: string): { id: string } | null {
  const current = boardState.value;
  if (!current) return null;
  if (linkBetween(current, fromId, targetId)) return null;
  const next = addLink(current, fromId, targetId, false, "");
  const created = next.links.find(
    (link) =>
      (link.src === fromId && link.dst === targetId) || (link.src === targetId && link.dst === fromId),
  );
  if (!created) return null;
  if (!commit(next, "新建关系（方向与含义由你写明）")) {
    // 板面只读 / 保存被拦下：关系没有建立，保留原操作给用户重试（重试前会再次查重）。
    return null;
  }
  newLinkIds.value = [...newLinkIds.value, created.id];
  showNotice("已建立新关系：方向与含义可以稍后填写；关闭编辑框不会删除这条线。", { tone: "success" });
  return created;
}

/** #11：重试绑定原操作；先查重，已存在就打开原线（不重复创建）。 */
function retryLastLinkAttempt(): void {
  const attempt = lastLinkAttempt;
  if (!attempt) return;
  const current = boardState.value;
  if (!current) return;
  const existing = linkBetween(current, attempt.fromId, attempt.targetId);
  if (existing) {
    lastLinkAttempt = null;
    openLinkEditor(existing.id);
    showNotice("这条关系已经存在：已打开原关系，没有重复创建。", { tone: "info" });
    return;
  }
  const created = createLinkOnce(attempt.fromId, attempt.targetId);
  if (!created) {
    const reason = store.boardEditBlockedReason
      ? "板面当前不可编辑，关系没有建立。"
      : "仍然无法建立关系：端点已经不存在。";
    showNotice(reason, {
      tone: "error",
      retry: { label: "重试这次建链", run: retryLastLinkAttempt },
    });
    return;
  }
  lastLinkAttempt = null;
  openLinkEditor(created.id);
}

/** 关系模式（工具栏选择模式）里依次点两张卡片也能建立关系。 */
function pickLinkCard(cardId: string) {
  const current = boardState.value;
  if (!current) return;
  dragging.value = null;
  panning.value = null;
  rectSelect.value = null;
  const source = linkDraft.value?.fromId ?? null;
  if (!source) {
    linkDraft.value = { fromId: cardId, point: null, targetId: null };
    notice.value = "关系模式：已选起点「" + cardSummary(cardById(current, cardId)) + "」，再点一张卡片建立关系。";
    return;
  }
  if (source === cardId) {
    linkDraft.value = null;
    notice.value = "已取消建立关系。";
    return;
  }
  linkDraft.value = { fromId: source, point: null, targetId: cardId };
  finishLinkDraft(true);
}

function openLinkEditor(linkId: string, clientX?: number, clientY?: number) {
  const current = boardState.value;
  if (!current) return;
  const link = current.links.find((item) => item.id === linkId);
  if (!link) return;
  editingLinkId.value = linkId;
  linkEditorOpen.value = true;
  linkMeaning.value = link.meaning;
  linkDirection.value = link.direction;
  const host = shell.value;
  if (host && typeof clientX === "number" && typeof clientY === "number") {
    const rect = host.getBoundingClientRect();
    linkEditorPos.value = {
      x: Math.max(8, Math.min(rect.width - 380, clientX - rect.left + 12)),
      y: Math.max(8, Math.min(rect.height - 250, clientY - rect.top + 12)),
    };
  } else {
    linkEditorPos.value = null;
  }
}

const linkEditorStyle = computed<Record<string, string>>(() => {
  if (linkEditorPos.value) {
    const placed: Record<string, string> = { left: linkEditorPos.value.x + "px", top: linkEditorPos.value.y + "px" };
    return placed;
  }
  const fallback: Record<string, string> = { right: "16px", top: "16px" };
  return fallback;
});

function onLinkCurveChange(linkId: string, curve: { x: number; y: number }) {
  const current = boardState.value;
  if (!current) return;
  commit(updateLink(current, linkId, { curve }), "调整关系曲线");
}

/** 单击只选中并高亮关系，不弹出编辑卡；双击说明才编辑。 */
function selectLink(linkId: string) {
  editingLinkId.value = linkId;
  linkEditorOpen.value = false;
}

function saveLinkEditor() {
  const current = boardState.value;
  const linkId = editingLinkId.value;
  if (!current || !linkId) return;
  commit(updateLink(current, linkId, { meaning: linkMeaning.value, direction: linkDirection.value }), "修改关系含义 / 方向");
  notice.value = "已保存关系的方向与含义（含义是你写的原话，系统不补充解释）。";
  editingLinkId.value = null;
  linkEditorOpen.value = false;
  linkEditorPos.value = null;
}

function onDeleteLink(linkId: string) {
  const current = boardState.value;
  if (!current) return;
  forgetNewLink(linkId);
  commit(removeLink(current, linkId), "删除关系（撤回这条关联）");
  if (editingLinkId.value === linkId) {
    editingLinkId.value = null;
    linkEditorOpen.value = false;
    linkEditorPos.value = null;
  }
}

function deleteEditingLink() {
  const current = boardState.value;
  const linkId = editingLinkId.value;
  if (!current || !linkId) return;
  forgetNewLink(linkId);
  commit(removeLink(current, linkId), "删除关系（撤回这条关联）");
  showNotice("已删除这条关系（其它关系与卡片不受影响）。", { tone: "success" });
  editingLinkId.value = null;
  linkEditorOpen.value = false;
  linkEditorPos.value = null;
}

function forgetNewLink(linkId: string): void {
  if (!newLinkIds.value.includes(linkId)) return;
  newLinkIds.value = newLinkIds.value.filter((id) => id !== linkId);
}

/** 当前编辑的关系是否是本次会话新建的那一条（决定是否显示「撤销这条新连线」）。 */
const editingLinkIsNew = computed(() => {
  const linkId = editingLinkId.value;
  return Boolean(linkId && newLinkIds.value.includes(linkId));
});

/**
 * #10：按**连线身份**撤销本次新建的那一条；普通关闭（×/关闭按钮）不删除新线。
 * 撤销只删这一条关系，不动两端卡片、不动其它关系。
 */
function undoNewLink(): void {
  const current = boardState.value;
  const linkId = editingLinkId.value;
  if (!current || !linkId) return;
  const link = current.links.find((item) => item.id === linkId);
  if (!link || link.deleted) {
    forgetNewLink(linkId);
    editingLinkId.value = null;
    linkEditorOpen.value = false;
    linkEditorPos.value = null;
    showNotice("这条新连线已经不在了，没有可撤销的对象。", { tone: "error" });
    return;
  }
  forgetNewLink(linkId);
  commit(removeLink(current, linkId), "撤销这条新连线");
  showNotice("已撤销这条新连线（只撤销这一条，两端卡片与其它关系不变）。", { tone: "success" });
  editingLinkId.value = null;
  linkEditorOpen.value = false;
  linkEditorPos.value = null;
}

const editingLink = computed(() => {
  const current = boardState.value;
  if (!current || !editingLinkId.value) return null;
  return current.links.find((link) => link.id === editingLinkId.value) ?? null;
});

/**
 * #09：关系编辑框里的两端名字 —— 用户命名 > 真实文件名 > 正文首行；
 * 组端点用组名。空正文不拿占位文案冒充端点名。
 */
function linkEndpointSummary(raw: string): string {
  const current = boardState.value;
  if (!current) return "（卡片）";
  const parsed = parseEndpoint(raw);
  if (!parsed.ok) return "（已失效的端点）";
  if (parsed.endpoint.kind === "group") {
    const group = current.groups.find((item) => item.id === parsed.endpoint.id && !item.deleted);
    return "组「" + (group?.name || "未命名组") + "」";
  }
  const card = cardById(current, parsed.endpoint.id);
  if (!card || card.deleted) return "（已删除的卡片）";
  const name = endpointCardName(card);
  return name || cardSummary(card);
}

const editingLinkSummary = computed(() => {
  const link = editingLink.value;
  if (!link) return "";
  const src = linkEndpointSummary(link.src);
  const dst = linkEndpointSummary(link.dst);
  return linkDirection.value ? src + " → " + dst + "（方向由你标注）" : src + " ↔ " + dst + "（无方向）";
});

// --- 板内搜索定位（页面壳的搜索面板 dispatch 事件） -----------------------

/**
 * 屏幕矩形：DOMRectLike 的最小形状 + 可选的右 / 下边与宽高
 * （真实 DOMRect 四边都有；量不到时用 left + width 兜底）。
 */
type ScreenRectLike = DOMRectLike & { right?: number; bottom?: number; width?: number; height?: number };

/** 定位请求序号：只执行用户最后一次明确请求，不排队、不持续追踪（F08）。 */
let locateSeq = 0;

/** 等一帧：让「展开收起组」这类布局变化真正落地；没有 rAF 的环境退回宏任务。 */
function nextLayoutFrame(): Promise<void> {
  return new Promise<void>((resolve) => {
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
    else setTimeout(resolve, 16);
  });
}

/**
 * 定位一张卡片（F08）。搜索 / 书签等入口都发同一个事件，因此走同一个流程：
 * 1. 目标属于**已收起的组**：先展开该组（纯显示状态，不改成员 / 参与 / 正文），
 *    等一次渲染 + 一帧，让目标真的出现在板面上、布局可用；
 * 2. 按**实际可用视野**（扣掉标题栏 / 工具栏 / 审批浮层 / 浮动对话窗口）把卡片移进来：
 *    放得下就完整可见，比可用区还大就只对齐左上角（稳定可预期）；
 * 3. 高亮目标；只执行用户明确请求的这一次 —— 不持续追踪、不自动抢下一次视野。
 */
async function locate(cardId: string) {
  const current = boardState.value;
  if (!current) return;
  const card = cardById(current, cardId);
  if (!card) return;
  const seq = (locateSeq += 1);

  const group = groupOfCard(current, cardId);
  const needsExpand = Boolean(group && collapsedGroupSet.value.has(group.id));
  if (needsExpand && group) {
    // 收起只是显示态（collapsedGroupIds），展开不写板面状态、不产生保存。
    collapsedGroupIds.value = collapsedGroupIds.value.filter((id) => id !== group.id);
    notice.value = "已展开「" + group.name + "」，再把这张卡片定位到视野里。";
  }
  if (needsExpand) {
    await nextTick();
    await nextLayoutFrame();
    // 等待期间用户又点了另一个定位：只执行最后一次（每次定位都是一次明确请求）。
    if (seq !== locateSeq) return;
  }

  const latest = boardState.value;
  const target = latest ? cardById(latest, cardId) : null;
  if (!latest || !target) return;
  const element = viewportEl.value;
  if (element) {
    const container = element.getBoundingClientRect();
    const usable = usableScreenBox();
    // 显示矩形与卡片渲染同源（正式几何；展开收起只切显示，不改位置）。
    const bounds = displayRect(target);
    // 可用区 = 扣掉遮挡后的真实可见区域；量不到时退回视口自身矩形
    const area: ScreenBox = usable ?? {
      left: finiteNumber(container.left),
      top: finiteNumber(container.top),
      right: finiteNumber(container.left) + finiteNumber(container.width),
      bottom: finiteNumber(container.top) + finiteNumber(container.height),
    };
    const delta = revealDeltaInArea(bounds, container, area, 80);
    applyReveal(delta.dx, delta.dy);
  }
  highlightId.value = cardId;
  if (highlightTimer) clearTimeout(highlightTimer);
  highlightTimer = setTimeout(() => {
    highlightId.value = null;
  }, 1600);
}

function onLocateCard(event: Event) {
  const detail = (event as CustomEvent<{ cardId?: string }>).detail;
  if (!detail || !detail.cardId) return;
  void locate(detail.cardId);
}

/**
 * 页面把焦点还给原卡（契约 §2.3）：独立材料预览关闭后调用。
 *
 * - 走**既有定位路径**把卡片带进视野并高亮（不新建第二套「让卡片可见」逻辑）；
 * - 卡片常态不是 Tab 停靠点，这里临时给 tabindex=-1 再 focus：
 *   读屏与键盘能从这里继续，而不会把每张卡都塞进 Tab 序列；
 * - 只读视图（不产生板面状态 / 不调用 QIO / 不排保存）。
 *
 * 返回 false = 这张卡已经不在当前板面上（页面据此不再把焦点交给不存在的对象）。
 */
defineExpose({
  focusCard(cardId: string): boolean {
    const current = boardState.value;
    const id = String(cardId ?? "").trim();
    if (!current || !id) return false;
    const card = cardById(current, id);
    if (!card || card.deleted) return false;
    void locate(id);
    const element = cardHandles.get(id)?.getCardElement?.() ?? null;
    if (!element) return false;
    if (!element.hasAttribute("tabindex")) element.setAttribute("tabindex", "-1");
    element.focus({ preventScroll: true });
    return true;
  },
});

/* --------------------------------------------------------------------------
 * 卡片引用「相关对话」→ 展开原板对话并按消息 id 定位（R29 契约 §3.3）。
 *
 * 画布不持有会话实例，也不该自己滚动消息：这里只按既有的显示态桥接约定
 * （与 locate-card / locate-preview 同一个模式）把意图发出去，由页面壳展开
 * 互动对话并调用消息流的 revealMessage。**不改任何板面状态**。
 * ------------------------------------------------------------------------ */
function onOpenReferenceMessage(payload: {
  messageId?: string;
  refId?: string;
  boardId?: string;
  topicId?: string;
}): void {
  const messageId = String(payload?.messageId ?? "").trim();
  if (!messageId) return;
  window.dispatchEvent(
    new CustomEvent("qio:interactive:reveal-message", {
      detail: {
        messageId,
        refId: String(payload?.refId ?? ""),
        boardId: String(payload?.boardId ?? ""),
        topicId: String(payload?.topicId ?? ""),
      },
    }),
  );
}
// --- 待审批预览：定位事件 --------------------------------------------------

interface LocatePreviewDetail {
  intentId?: string;
  bounds?: { x: number; y: number; w: number; h: number };
}

/** C / D 的浮层点「在板面上定位」时 dispatch 这个事件；这里高亮 + 把预览移进可视区。 */
function onLocatePreview(event: Event) {
  const detail = (event as CustomEvent<LocatePreviewDetail>).detail;
  if (!detail || !detail.intentId) return;
  locatedIntentId.value = detail.intentId;
  if (locatedTimer) clearTimeout(locatedTimer);
  locatedTimer = setTimeout(() => {
    locatedIntentId.value = null;
  }, 2000);
  const bounds = detail.bounds;
  const element = viewportEl.value;
  if (!bounds || !element) return;
  /**
   * 用户明确点击「在板面上定位」：只调这一次视野（F1/A6）。
   * 四方向统一走 {@link revealDeltaInArea}：放得下就整块移进来，比可视区还大就只对齐左上角；
   * 数值先做有限性检查，NaN / 非有限值不参与计算，避免把视图写坏。
   */
  const container = element.getBoundingClientRect();
  const usable = usableScreenBox();
  const area: ScreenBox = usable ?? {
    left: finiteNumber(container.left),
    top: finiteNumber(container.top),
    right: finiteNumber(container.left) + finiteNumber(container.width),
    bottom: finiteNumber(container.top) + finiteNumber(container.height),
  };
  const delta = revealDeltaInArea(
    { x: bounds.x, y: bounds.y, w: bounds.w, h: bounds.h },
    container,
    area,
    60,
  );
  applyReveal(delta.dx, delta.dy);
}

// --- 键盘 -----------------------------------------------------------------

/**
 * #43：Delete / Backspace 的隔离面。
 * 输入框 / 可编辑区 / 工具栏 / 卡片详情 / 弹窗 / 菜单 / 关系编辑器里的删除键
 * 是**它们自己的**（删文字、删选项），画布一律不劫持。
 */
const DELETE_KEY_ISOLATED_SELECTOR = [
  "input",
  "textarea",
  "select",
  "[contenteditable='true']",
  "[data-im='card-toolbar']",
  "[data-im='board-toolbar']",
  "[data-im='selection-menu']",
  "[data-im='more-panel']",
  "[data-im='link-editor']",
  "[data-im='impact-dialog']",
  "[data-im='search']",
  "[data-im='preview']",
  "[role='dialog']",
  "[role='menu']",
  "[role='menuitem']",
  "button",
  "a",
  "label",
].join(",");

/**
 * 画布是否真的拥有这次删除快捷键（#43）：
 * 焦点在画布外（其它面板 / 聊天 / 浮层）或落在任何交互控件上时一律返回 false。
 */
function canvasOwnsDeleteKey(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  if (element && typeof element.closest === "function" && element.closest(DELETE_KEY_ISOLATED_SELECTOR)) return false;
  const active = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
  if (active && active !== document.body && active !== document.documentElement && typeof active.closest === "function") {
    if (active.closest(DELETE_KEY_ISOLATED_SELECTOR)) return false;
    const root = shell.value;
    if (root && !root.contains(active)) return false;
  }
  return true;
}

function onKeyDown(event: KeyboardEvent) {
  const typing = isTypingTarget(event.target);
  if (event.key === "Escape") {
    if (dragging.value || rectSelect.value || panning.value) {
      resetTransientGesture();
      return;
    }
    // R1：Escape 结束时释放短期 activation / 连续双击资格 / 尚未消费的焦点交接；
    // 工具栏当前卡的完整挂载仍由 toolbarMountIds 明确持有（选中还在 → 工具栏还在）。
    if (recentActivation) markRecentActivationMoved(recentActivation.cardId);
    releaseActivation();
    // Escape 也复位临时按键：取消手势之后不该继续停在框选模式（20）
    spaceDown.value = false;
    if (linkDraft.value) {
      // 拖线取消 = 清临时状态 + 摘掉监听 + 如实说明：不建立关系，也不留半条链接
      cancelLinkDraft("已退出建立关系。");
      return;
    }
    if (editingLinkId.value) editingLinkId.value = null;
    return;
  }
  // 空格 + 拖动空白处 = 框选卡片；输入框 / 可编辑内容 / 聊天 / 菜单 / 确认框里空格正常输入
  if (event.code === "Space" || event.key === " ") {
    // 中文输入法选字确认（isComposing）里的空格不是板面手势，绝不劫持（20）
    if (event.isComposing) return;
    if (typing) return;
    const target = event.target as HTMLElement | null;
    if (target && typeof target.closest === "function" && target.closest("button, a, [role='button'], [role='menuitem']")) {
      return; // 空格是这些控件的激活键，不劫持
    }
    if (!spaceDown.value) spaceDown.value = true;
    if (!event.repeat) event.preventDefault();
    return;
  }
  if (typing) return;
  if (event.key === "Delete" || event.key === "Backspace") {
    // #43：只有画布拥有焦点、且对象当前可见时才删除；否则把按键留给当前控件。
    if (!visibleSelectedIds.value.length) return;
    if (!canvasOwnsDeleteKey(event.target)) return;
    event.preventDefault();
    deleteSelected();
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
    event.preventDefault();
    store.undo();
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y") {
    event.preventDefault();
    store.redo();
  }
}

function onKeyUp(event: KeyboardEvent) {
  if (event.code === "Space" || event.key === " ") spaceDown.value = false;
}

/* ---- 叠层请求的视野平移（点屏外意图的水滴箭头） ---------------------------
   只改查看状态，不碰板面内容；用 rAF 逐帧插值 + 前端统一的 ease-1 曲线
   （cubic-bezier(.2,.8,.24,1)），所以是「非线性平滑」而不是瞬移。 */
let panAnimFrame = 0;

function cancelPanAnim(): void {
  if (!panAnimFrame) return;
  cancelAnimationFrame(panAnimFrame);
  panAnimFrame = 0;
}

/** cubic-bezier 求值（Newton 迭代），与 CSS 的 --ease-1 同一条曲线。 */
function easeValue(t: number): number {
  const p1x = 0.2;
  const p1y = 0.8;
  const p2x = 0.24;
  const p2y = 1;
  const calc = (u: number, a1: number, a2: number): number =>
    ((1 - 3 * a2 + 3 * a1) * u + (3 * a2 - 6 * a1)) * u * u + 3 * a1 * u;
  const slope = (u: number, a1: number, a2: number): number =>
    3 * (1 - 3 * a2 + 3 * a1) * u * u + 2 * (3 * a2 - 6 * a1) * u + 3 * a1;
  let u = t;
  for (let i = 0; i < 6; i += 1) {
    const s = slope(u, p1x, p2x);
    if (!s) break;
    u -= (calc(u, p1x, p2x) - t) / s;
  }
  return calc(u, p1y, p2y);
}

function animateViewTo(target: { x: number; y: number; scale: number }, ms: number): void {
  cancelPanAnim();
  const from = { x: finiteNumber(view.value.x), y: finiteNumber(view.value.y), scale: safeScale(view.value.scale) };
  const to = { x: finiteNumber(target.x), y: finiteNumber(target.y), scale: safeScale(target.scale) };
  const start = typeof performance !== "undefined" ? performance.now() : Date.now();
  const duration = Math.max(0, ms);
  if (!duration) {
    view.value = { ...view.value, ...to };
    return;
  }
  const step = (): void => {
    const now = typeof performance !== "undefined" ? performance.now() : Date.now();
    const p = Math.min(1, (now - start) / duration);
    const e = easeValue(p);
    view.value = {
      ...view.value,
      x: from.x + (to.x - from.x) * e,
      y: from.y + (to.y - from.y) * e,
      scale: from.scale + (to.scale - from.scale) * e,
    };
    panAnimFrame = p < 1 ? requestAnimationFrame(step) : 0;
  };
  panAnimFrame = requestAnimationFrame(step);
}

/** 叠层通过 window 事件请求移动视野（与 locate-card 同一模式：只发显示态）。 */
function onPanViewRequest(event: Event): void {
  const detail = (event as CustomEvent<{ x?: unknown; y?: unknown; scale?: unknown; ms?: unknown }>).detail ?? {};
  const x = finiteNumber(detail.x);
  const y = finiteNumber(detail.y);
  const scale = finiteNumber(detail.scale);
  if (!Number.isFinite(x) || !Number.isFinite(y)) return;
  const ms = Math.max(0, finiteNumber(detail.ms));
  animateViewTo({ x, y, scale: Number.isFinite(scale) && scale > 0 ? scale : safeScale(view.value.scale) }, ms);
}

// --- 生命周期 -------------------------------------------------------------

onMounted(() => {
  resetBoardScopedRenderResources(currentBoardId.value);
  boardRenderStarted = true;
  attachDprWatcher();
  // 滚轮要 preventDefault（否则浏览器会把页面也滚走），所以显式用非被动监听
  viewportEl.value?.addEventListener("wheel", onWheel, { passive: false });
  window.addEventListener("keydown", onKeyDown);
  window.addEventListener("keyup", onKeyUp);
  // 窗口尺寸变化会改变「板面可视范围」：展开卡的内收要跟着重算
  window.addEventListener("resize", onWindowResize);
  // 20：失焦与页面隐藏时复位临时按键与进行中的手势
  window.addEventListener("blur", onWindowBlur);
  document.addEventListener("visibilitychange", onVisibilityChange);
  window.addEventListener("qio:interactive:locate-preview", onLocatePreview as EventListener);
  window.addEventListener("qio:interactive:locate-card", onLocateCard as EventListener);
  window.addEventListener("qio:interactive:pan-view", onPanViewRequest as EventListener);
  // 「查看全部」：工具栏 / 更多菜单发事件，视野由画布自己算（它知道可用区与遮挡）
  window.addEventListener("qio:interactive:view-all", onViewAllEvent as EventListener);
  // 工具栏宿主自己的尺寸变化（窗口 / 布局变化）也要重新定位
  boardViewport.refresh();
  if (typeof ResizeObserver === "function" && viewportEl.value) {
    viewportResizeObserver = new ResizeObserver(() => { boardViewport.scheduleMeasure(); requestPlacement(); });
    viewportResizeObserver.observe(viewportEl.value);
  }
  if (typeof ResizeObserver === "function" && toolbarHostEl.value) {
    hostResizeObserver = new ResizeObserver(() => requestPlacement());
    hostResizeObserver.observe(toolbarHostEl.value);
  }
  boardViewport.scheduleMeasure();
  // 若真实容器在挂载后仍量不到有效尺寸（如真实零尺寸容器），两帧后允许退回旧 1e6 兜底；已有有效尺寸则永不回退。
  scheduleLayoutFallback();
  // 挂载后布局还没稳定（滚动位置 / 板面区域刚发布）：交给合并调度，下一帧做第一次测量
  requestPlacement();
});

/*
  选中的卡片一变就重算工具栏位置（2026-10-14）：引擎自己的 watch（toolbarOwnerId）负责 ——
  刷新页面时选中状态是从 store 恢复的，没有经过任何点击，也必须算准。
*/

onBeforeUnmount(() => {
  boardRenderStarted = false;
  // [Phase 4A2] 卸载：取消板级清晰度去抖计时器与 DPR 监听，旧代次请求不再进入本实例。
  clearImageResolutionTimer();
  detachDprWatcher();
  if (layoutFallbackFrame !== null && typeof cancelAnimationFrame === "function") {
    try { cancelAnimationFrame(layoutFallbackFrame); } catch { /* ignore */ }
  }
  layoutFallbackFrame = null;
  // R1：卸载时取消激活 / 连续双击 / 待交接焦点，避免定时器或晚到回调触碰已卸载实例。
  clearActivationTimer();
  recentActivation = null;
  activationPendingEdit = null;
  toolbarMountIds.value = new Set();
  wheelZoomQueue.dispose();
  boardViewport.dispose();
  // [Phase 4A1] 卸载：先退订、旧 provider 先释放，再释放旧池，晚到结果不可能再进入本实例/新板。
  releasePoolInvalidationSubscription();
  const oldProvider = thumbnailProvider.value;
  const oldPool = imageResourcePool.value;
  thumbnailProvider.value = null;
  imageResourcePool.value = null;
  try { oldProvider?.dispose(); } catch { /* ignore */ }
  try { oldPool?.dispose(); } catch { /* ignore */ }
  clearInteractionPins(pins);
  boardViewState.clear();
  imageReceipts.clear();
  stableCardIndex.clear();
  spatialIndexEpoch.value = 0;
  if (noticeTimer) {
    clearTimeout(noticeTimer);
    noticeTimer = null;
  }
  viewportEl.value?.removeEventListener("wheel", onWheel);
  window.removeEventListener("keydown", onKeyDown);
  window.removeEventListener("keyup", onKeyUp);
  window.removeEventListener("resize", onWindowResize);
  window.removeEventListener("blur", onWindowBlur);
  document.removeEventListener("visibilitychange", onVisibilityChange);
  window.removeEventListener("qio:interactive:locate-preview", onLocatePreview as EventListener);
  window.removeEventListener("qio:interactive:locate-card", onLocateCard as EventListener);
  window.removeEventListener("qio:interactive:pan-view", onPanViewRequest as EventListener);
  cancelPanAnim();
  window.removeEventListener("qio:interactive:view-all", onViewAllEvent as EventListener);
  detachPointerListeners();
  // 卸载时同样复位：组件已经不在了，临时按键状态不许残留（20）
  resetTransientGesture();
  // 拖线 / 尺寸预览也一样：卸载后不留半条手势（0.2.5 §三.7）
  releaseGestures();
  // 工具栏定位：取消待执行帧、断开全部 ResizeObserver 与过渡监听 / 跟随状态
  if (placementFrame !== null) {
    cancelAnimationFrame(placementFrame);
    placementFrame = null;
  }
  placementDirty = false;
  viewportResizeObserver?.disconnect();
  viewportResizeObserver = null;
  hostResizeObserver?.disconnect();
  hostResizeObserver = null;
  unbindAnchor();
  cardHandles.clear();
  cardRefHandlers.clear();
  clearSharedCardFocus(store);
  // 可用区域与缩放都是显示态桥：画布没了就清空，别的组件（添加菜单）回到既有兜底行为，
  // 提交路径也不再拿到上一块画布的 scale
  publishBoardArea(null);
  publishBoardScale(null);
  if (highlightTimer) clearTimeout(highlightTimer);
  if (locatedTimer) clearTimeout(locatedTimer);
});
</script>

<template>
  <section ref="shell" class="board-shell" data-im="board">
    <p v-if="dragging && dragHint" class="banner drag" role="status">{{ dragHint }}</p>
    <!-- #11：成功 / 一般提示自动消失；失败提示就地可关闭、可重试（重试绑定原操作）。 -->
    <p
      v-if="notice"
      class="banner"
      :class="'is-' + noticeTone"
      role="status"
      data-im="canvas-notice"
      :data-tone="noticeTone"
    >
      <span class="banner-text">{{ notice }}</span>
      <button
        v-if="noticeRetry"
        type="button"
        class="banner-action"
        data-im="canvas-notice-retry"
        @click="runNoticeRetry"
      >{{ noticeRetry.label }}</button>
      <button
        type="button"
        class="banner-action banner-close"
        data-im="canvas-notice-dismiss"
        aria-label="关闭提示"
        @click="clearNotice"
      >关闭</button>
    </p>
    <!--
      操作提示只在「本机还没用过查看手势」时出现一条，用过一次即永久收起。
      刻意不设 role="status"：它不是实时状态，而且文案里的缩放百分比会让 aria-live
      在每一次滚轮缩放时把整条提示重复播报一遍。
    -->
    <!-- 文案 6（PM-QIO032）：首次手势指引只用这一句，手势含义在帮助入口里展开。 -->
    <p v-if="!hintSeen" class="banner view-hint" data-im="board-view-hint">
      拖动空白处平移，按住空格拖动框选，滚轮缩放
    </p>

    <div class="board-main">
      <!--
        板面视口（无限画布）：**自己裁切**，不再靠容器滚动查看。
        - 点阵铺在这一层（背景由 view 决定原点与间距，见 gridStyle）；
        - 世界层 .board-surface 只做一次 translate + scale（transform-origin: 0 0），
          卡片 / 组框 / 连线 / 预览都在里面，坐标就是板面坐标；
        - 定尺寸浮层（尺寸把手、连接点、锚点）在**未缩放**的 .board-overlay 里，
          位置 = 板面锚点 × scale + view 偏移（屏幕像素命中尺寸不随缩放变化）；
        - 空板与有内容的板走同一条路径：四个方向都能连续平移。
      -->
      <div
        ref="viewportEl"
        class="board-viewport"
        v-qio-scrollbar="'hidden'"
        :class="{ dragging: Boolean(dragging), panning: Boolean(panning), framing: Boolean(rectSelect) }"
        :style="gridStyle"
        @pointerdown="onSurfacePointerDown"
        @pointermove="onBoardHoverMove"
        @pointerleave="onBoardHoverLeave"
        @dblclick="onSurfaceDoubleClick"
      >
        <BoardLiteLayer
          :board-id="currentBoardId"
          :cards="displayCards"
          :plan="plan"
          :view="view"
          :viewport-size="viewportSize"
          :selected-ids="selection"
          :hovered-id="hoveredCardId"
          :highlight-id="highlightId"
          :image-provider="thumbnailProvider ?? undefined"
        />

        <div
          ref="surface"
          class="board-surface"
          :class="{ resizing: Boolean(resizing), dragging: Boolean(dragging), 'link-target-card': linkTarget.kind === 'card' }"
          :style="surfaceStyle"
        >
          <BoardGroupFrame
            v-for="group in renderedGroups"
            :key="group.id"
            :group="group"
            :cards="displayCards"
            :selected-ids="selection"
            :drop-target="dragging !== null && dragging.preview.groupId === group.id"
            :drop-merge="dragging !== null && dragging.preview.mergesWith === group.id"
            :drop-index="dragging !== null && dragging.preview.groupId === group.id ? dragging.preview.index : null"
            :drop-card-id="dragging ? dragging.cardId : null"
            :collapsed="isGroupCollapsed(group.id)"
            :link-target="linkTarget.kind === 'group' && linkTarget.groupId === group.id"
            @rename="onGroupRename"
            @toggle-ordered="onToggleOrdered"
            @dissolve="onDissolveGroup"
            @move-member="onMoveMember"
            @leave="onLeaveMember"
            @select-member="(cardId) => onSelect(cardId, false)"
            @toggle-collapse="onGroupToggleCollapse"
            @group-drag-start="onGroupDragStart"
            @group-drag-move="onGroupDragMove"
            @group-drag-end="onGroupDragEnd"
            @group-drag-cancel="onGroupDragCancel"
            @group-resize-start="onGroupResizeStart"
            @group-resize-move="onGroupResizeMove"
            @group-resize-end="onGroupResizeEnd"
            @group-resize-cancel="onGroupResizeCancel"
          />

          <BoardCard
            v-for="card in renderedCardsForMount"
            :key="card.id"
            :ref="cardRefFor(card.id)"
            :card="renderCard(card)"
            :selected="selection.includes(card.id)"
            :highlight="highlightId === card.id || (linkTarget.kind === 'card' && linkTarget.cardId === card.id)"
            :dragging="dragging !== null && dragging.cardId === card.id"
            :group-dragging="groupDrag !== null && groupDrag.groupId === groupIdOf(card.id)"
            :x="displayX(card)"
            :y="displayY(card)"
            :toolbar-left="overlay.left"
            :toolbar-top="overlay.top"
            :toolbar-positions="toolbarButtonPositions(card)"
            :toolbar-host="toolbarHostEl"
            :toolbar-visible="overlay.visible && overlaySettled"
            :multi="selection.length > 1"
            :connecting="linkDraft !== null && linkDraft.fromId === card.id"
            :board-id="currentBoardId"
            :image-provider="thumbnailProvider ?? undefined"
            :image-resource-pool="imageResourcePool ?? undefined"
            :display-width-css="card.w * scaleSafe"
            :display-height-css="card.h * scaleSafe"
            :resolution-revision="imageResolutionRevision"
            :dpr="currentDpr()"
            :selected-ids="selection"
            :claim-image-display="claimImageDisplay"
            :board-view-state="boardViewState"
            @interaction="onCardInteraction"
            @select="onSelect"
            @focusin.capture="onCardFocusIn(card.id)"
            @focusout.capture="onCardFocusOut(card.id)"
            @compositionstart.capture="onCardComposition(card.id, true)"
            @compositionend.capture="onCardComposition(card.id, false)"
            @pointerup.capture="clearDraggingPin(card.id)"
            @pointercancel.capture="clearDraggingPin(card.id)"
            @drag-start="onDragStart"
            @patch="onCardPatch"
            @toggle="onCardToggle"
            @visibility="onCardVisibility"
            @remove="onCardRemove"
            @duplicate="onCardDuplicate"
            @leave-group="onCardLeaveGroup"
            @join-group="onCardJoinGroup"
            @material-preview="onCardMaterialPreview"
            @open-reference-message="onOpenReferenceMessage"
          />


          <BoardLinkLayer
            :display-links="visibleLinkList"
            :links="renderedLinkObjects"
            :cards="displayCards"
            :active-link-id="editingLinkId"
            :scale="scaleSafe"
            :width="visibleWorld.w"
            :height="visibleWorld.h"
            :draft-from-id="linkDraft ? linkDraft.fromId : null"
            :draft-point="linkDraft ? linkDraft.point : null"
            :draft-target-id="linkDraft ? linkDraft.targetId : null"
            :groups="displayGroups"
            :folded-group-ids="foldedGroupIds"
            :included-card-ids="includedCardIds"
            :visible-label-ids="visibleLabelLinkIds"
            @select-link="selectLink"
            @edit-link="openLinkEditor"
            @delete-link="onDeleteLink"
            @curve-change="onLinkCurveChange"
          />

          <BoardPreviewLayer
            :intents="previewIntents"
            :located-intent-id="locatedIntentId"
            :width="visibleWorld.w"
            :height="visibleWorld.h"
          />

          <!-- 虚拟意图层等板面坐标系叠层：由页面注入，随画布一起缩放/平移。 -->
          <slot
            name="overlay"
            :scale="scaleSafe"
            :width="visibleWorld.w"
            :height="visibleWorld.h"
            :obstacles="overlayCardFrames"
            :area="overlaySafeArea"
          />

            <div v-if="rectSelect" class="select-rect" :style="rectStyle"></div>
        </div>

        <!--
          定尺寸浮层（**不随画布缩放**）：尺寸把手、连接点、端点锚点。
          位置 = 板面锚点 × scale + view 偏移（见各层的 hostStyle），
          所以 10px 边 / 16px 角 / 18px 连接点在任何缩放下都是真实屏幕像素。
          整层 pointer-events: none，只有把手热区与连接点接管指针。
        -->
        <div class="board-overlay">
          <!--
            组端点锚点层：只画已经被关系使用的组边缘锚点（不常驻四个端口）。
          -->
          <BoardGroupAnchorLayer
            :anchors="renderedGroupAnchorsForMount"
            :scale="scaleSafe"
            :offset="viewOffset"
            :selected-group-ids="selectedGroupIds"
            :hovered-group-id="hoveredGroupId"
            @anchor-down="onGroupAnchorDown"
          />

          <!--
            卡片端点锚点层：未选中卡片只显示已连接空心点，悬停变短条、悬停锚点向外半圆。
            选中卡片的四向短条仍由 BoardResizeLayer 承载，避免同一边出现两套端口。
          -->
          <BoardCardAnchorLayer
            :anchors="renderedCardAnchorsForMount"
            :scale="scaleSafe"
            :offset="viewOffset"
            :selected-card-ids="selection"
            :hovered-card-id="hoveredCardId"
            @anchor-down="onCardAnchorDown"
          />

          <!--
            尺寸把手 + 关系连接点层：位置 = 显示槽位（displayRect）× 缩放 + view 偏移。
            连接点在同层更高 z-index 上：四边中点按下 = 拖线，其余边 / 角 = 尺寸调整。
          -->
          <BoardResizeLayer
            :boxes="renderedResizeBoxes"
            :scale="scaleSafe"
            :offset="viewOffset"
            :labels="resizeLabels"
            :disabled="resizeDisabled"
            :connect-boxes="renderedConnectBoxes"
            @handle-down="onResizeHandleDown"
            @nudge="onResizeNudge"
            @connect-start="onConnectStart"
          />
        </div>
      </div>

      <!--
        屏幕空间叠层（不随画布缩放 / 平移）：虚拟意图层用它画卡片、
        屏外指向标记、卡片工具栏、详情与提示 —— 这些都必须是恒定尺寸的 UI，
        不能挂在会 scale 的 .board-surface 里。
        传 view / scale / cards：卡片按板面坐标自己复制一份 translate+scale；
        cards 是含 id 的卡片真实外框（锚点、避让、屏外判定都用它）。
      -->
      <slot
        name="screen-overlay"
        :view="view"
        :scale="scaleSafe"
        :width="visibleWorld.w"
        :height="visibleWorld.h"
        :cards="overlayCardFrames"
      />

      <!--
        工具栏宿主：**独立、不缩放**的浮层容器，与 .board-viewport 并列（在 .board-main 里），
        所以不受 .board-surface 的 transform: scale() 与容器滚动影响；
        行内 left / top 由本组件按「卡片真实外框 − 宿主原点」算好。
        整层 pointer-events: none（只有工具栏与已打开菜单接收事件）。
        本层**裁切到板面可视区**（overflow: hidden）：卡片只部分可见时工具栏不会溢出到
        板面上方的页面头部；裁切只作用于绘制，元素的完整几何（getBoundingClientRect）
        不受影响，所以固定锚点仍然精确。菜单方向由 BoardCard 按实测几何决定，不会被裁掉。
        这里是本实例自己的 ref，绝不 querySelector 全局查找别处的节点。
      -->
      <div
        ref="toolbarHostEl"
        class="card-toolbar-host"
        data-im="card-toolbar-host"
        :data-owner-card-id="toolbarOwnerId ?? ''"
        :data-toolbar-visible="overlay.visible && overlaySettled ? '1' : '0'"
      ></div>

      <!-- 松开后合并成组：只在**明确重叠**时出现，松手才成组 -->
      <p
        v-if="mergeTarget"
        class="merge-hint"
        :style="mergeHintStyle"
        data-im="group-merge-hint"
        :data-target-card-id="mergeTarget.cardId"
        role="status"
      >
        {{ mergeHintText }}
      </p>
    </div>

    <div v-if="editingLink && linkEditorOpen" class="link-editor" :style="linkEditorStyle" role="dialog" aria-label="关系编辑">
      <p class="link-title">{{ editingLinkSummary }}</p>
      <label class="link-row">
        <input v-model="linkDirection" type="checkbox" data-im="link-direction" />
        <span>有方向（方向由你写明；系统不解释成因果 / 支持 / 先后）</span>
      </label>
      <label class="link-row">
        <span>含义</span>
        <input v-model="linkMeaning" type="text" data-im="link-meaning" placeholder="写下这条关系的含义（你的原话）" />
      </label>
      <div class="link-actions">
        <button class="btn primary" type="button" @click="saveLinkEditor">保存方向与含义</button>
        <!-- #10：本次会话新建的线，编辑框里明确给出「撤销这条新连线」（按连线身份撤销）。 -->
        <button
          v-if="editingLinkIsNew"
          class="btn"
          type="button"
          data-im="link-undo-new"
          @click="undoNewLink"
        >撤销这条新连线</button>
        <button v-else class="btn danger" type="button" @click="deleteEditingLink">删除关系</button>
        <button class="btn" type="button" @click="editingLinkId = null; linkEditorOpen = false; linkEditorPos = null">关闭</button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.board-shell {
  position: relative;
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  background: var(--bg-base);
}
/*
  2026-10-14（用户要求）：提示条**浮在板面上**，不许把整块板面顶下去。
  原来它们排在 flex 列里占一行 —— 一出现，板面与所有卡片整体下移，看起来像「板面跳了一下」。
  现在绝对定位到板面顶部、半透明底、pointer-events: none（不挡任何板面操作）。
*/
/* 2026-12-09 用户口径：这类提示全部改成**悬浮通知**（复用互动页 .im-notice 的观感），
   不再是一条通栏横条。位置仍绝对定位、不占布局、不吃板面操作。 */
.banner {
  position: absolute;
  left: 50%;
  top: var(--sp-2);
  transform: translateX(-50%);
  z-index: 40;
  margin: 0;
  width: max-content;
  max-width: min(680px, calc(100% - 32px));
  padding: var(--sp-2) var(--sp-3);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-2);
  pointer-events: none;
}
.banner-text { min-width: 0; overflow-wrap: anywhere; word-break: break-word; }
/* #11：失败提示不自动消失，就地可关闭 / 可重试；成功提示短暂显示后自动消失。 */
.banner.is-error { color: var(--text-strong); border-color: var(--danger); }
.banner.is-success { color: var(--text-secondary); }
.banner-action {
  pointer-events: auto;
  flex: 0 0 auto;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--link);
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  padding: 0 var(--sp-2);
  cursor: pointer;
  white-space: nowrap;
}
.banner-action:hover { border-color: var(--border-strong); color: var(--text-strong); }
.banner-close { color: var(--text-muted); }
.banner.drag { color: var(--text-strong); background: var(--bg-accent-subtle); }
/* #85（PM-QIO032）：板面操作指引必须可读 —— 用次级文字色，而不是更浅的 faint。 */
.banner.view-hint { color: var(--text-secondary); }
.board-main { position: relative; flex: 1; display: flex; min-height: 0; min-width: 0; }
/*
  工具栏宿主层：只有这一层（外加已打开菜单）接收指针事件，其余区域全部穿透。
  z-index 只要高过 BoardResizeLayer（45）这一层即可 —— 不靠无限抬 z-index 掩盖层级问题。
  它不在滚动区里，工具栏因此不随板面缩放、也不随容器滚动。
*/
.card-toolbar-host {
  position: absolute;
  inset: 0;
  z-index: 50;
  pointer-events: none;
  /*
    裁切到板面可视区（宿主盒 = .board-main 盒 = .board-viewport 盒，无 padding / border 偏差）。
    透明浮层因此不会覆盖板面之外的页面头部；接近边缘时按板面可视区域裁切是允许的。
    注意：裁切**不改变** getBoundingClientRect —— 固定锚点与外框测量都不受影响。
  */
  overflow: hidden;
}
/*
  板面视口（无限画布）：**自己裁切**，不再有滚动容器。
  - overflow: hidden 是这里唯一正确的选择：视口裁切画面，内容层做平移 / 缩放；
    没有滚动范围，所以空板也能向四个方向连续平移（旧模型靠容器滚动，负方向立刻到边界）。
  - 点阵铺在这一层：background-size / background-position 由 gridStyle 按 view 写入，
    100% 缩放时点距仍是 24px；缩得很小时按 2 的倍数合并点（同一个世界原点算相位）。
  - v-qio-scrollbar="'hidden'" 保留：它只补宿主标记，不建指示条、不挂监听。
*/
.board-viewport {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  overscroll-behavior: contain;
  background-color: var(--bg-surface);
  background-image: radial-gradient(circle, color-mix(in srgb, var(--accent) 16%, transparent) 0 1px, transparent 1.1px);
  background-repeat: repeat;
  touch-action: none;
}
.board-viewport.dragging { user-select: none; }
.board-viewport.panning { cursor: grabbing; }
.board-viewport.framing { cursor: crosshair; }
/*
  世界层：卡片 / 组框 / 连线 / 预览都在这里，坐标就是板面坐标。
  只做一次 translate + scale（transform-origin: 0 0），尺寸由内容自己决定 ——
  绝不按最远卡片的坐标分配等大的 DOM / Canvas / SVG。
*/
.board-surface {
  position: absolute;
  left: 0;
  top: 0;
  width: 0;
  height: 0;
  background: transparent;
  will-change: transform;
}
/*
  定尺寸浮层：不随画布缩放，位置 = 板面锚点 × scale + view 偏移。
  与 .board-surface 并列在视口里，所以不会被世界层的 scale 二次缩放。
*/
.board-overlay {
  position: absolute;
  left: 0;
  top: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  z-index: 45;
}
/* 暗色底同主题色点阵，略提高一点点可见度；亮色保持白底。 */
:global(:root:not([data-theme="light"])) .board-viewport {
  background-image: radial-gradient(circle, color-mix(in srgb, var(--accent) 20%, transparent) 0 1px, transparent 1.1px);
}
/*
 * 尺寸拖动中：关掉卡片的几何过渡（left / top / width / height）。
 * 卡片自己的过渡是「松手后归位」用的；拖动中还带着它，预览会滞后于指针（看着不跟手）。
 * 用父层类名 + :deep 关，避免动 BoardCard（子智能体 B 的写域）。
 */
.board-surface.resizing :deep(.card) { transition: none; }
/* 拖动中同样关掉几何过渡：位置预览必须逐帧跟手，不能有"追着指针跑"的滞后（A4）。 */
.board-surface.dragging :deep(.card) { transition: none; }
/*
  拖线落到成员卡：卡片通过既有的 highlight 布尔 prop 拿到 .highlight 高亮类
  （BoardCard 根节点是 article + Teleport 片段，class 不能可靠透传；不改卡片组件）。
  这里只在「拖线目标是卡片」时把高亮改成品牌色，组内成员卡优先于组框。
*/
.board-surface.link-target-card :deep(.card.highlight) {
  outline: 2px solid var(--accent);
  outline-offset: 3px;
  box-shadow: 0 0 0 4px var(--accent-soft), var(--shadow-1);
}
.select-rect {
  position: absolute;
  border: 1px dashed var(--accent);
  background: var(--accent-soft);
  pointer-events: none;
  z-index: 40;
}
/* 合并提示：浮在目标卡片附近，缩放平移后仍然指得准 */
.merge-hint {
  position: absolute;
  z-index: 55;
  margin: 0;
  max-width: 320px;
  padding: var(--sp-1) var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-strong);
  background: var(--bg-elevated);
  border: 1px dashed var(--accent);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-2);
  pointer-events: none;
}
.link-editor {
  position: absolute;
  z-index: 70;
  width: min(420px, 92%);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-3);
  background: var(--bg-elevated);
  border: 1px solid var(--border-strong);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-2);
}
.link-title { margin: 0; font-size: var(--fs-sm); color: var(--text-strong); }
.link-row { display: flex; align-items: center; gap: var(--sp-2); font-size: var(--fs-xs); color: var(--text-secondary); }
.link-row input[type="text"] {
  flex: 1;
  min-width: 0;
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--text-primary);
  background: var(--bg-inset);
  border: 1px solid var(--border-strong);
  border-radius: var(--r-lg);
  padding: var(--sp-1);
}
.link-actions { display: flex; gap: var(--sp-1); flex-wrap: wrap; }
.btn {
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  background: var(--bg-surface);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-lg);
  padding: 2px var(--sp-2);
  cursor: pointer;
}
.btn:hover { color: var(--text-strong); border-color: var(--border-strong); }
.btn:focus-visible { outline: 2px solid var(--link); outline-offset: 1px; }
.btn.primary { color: var(--on-accent); background: var(--accent); border-color: var(--accent); }
.btn.danger { color: var(--danger); }
@media (max-width: 900px) {
  .link-editor { left: var(--sp-2); bottom: var(--sp-2); }
  /* 窄窗隐藏首次使用提示条：两行提示会盖住板面顶部与组标题；手势本身仍可用。 */
  .banner.view-hint { display: none; }
}
</style>
