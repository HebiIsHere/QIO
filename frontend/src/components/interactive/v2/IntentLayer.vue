<!--
  虚拟意图层（Phase 3-A 契约 §6.1 / §6.2；2026-12-10 重做为屏幕空间叠层）。

  它画的是**确认前**的意图：虚线、轻量、明确写「虚拟 / 确认前不执行真实板面改动」。
  三件事：
  1. 卡片位置 = 板面里的**真实位置**（P2 锚点优先，其次用户拖过的位置），不夹进视口；
     屏外可发现性交给「水滴指向标记」：卡进视野它自己消失；
  2. 整层挂在**屏幕空间**（BoardCanvas 的 screen-overlay 插槽，不随缩放/平移）：
     卡片自己复制一份 translate+scale 保持板面坐标，工具栏 / 详情 / 结果 / 标记全是恒定尺寸；
  3. 单条 / 同批确认都只用**显式 ids**；needs_update / 未知状态 / 已开始的不冒充可确认。
     批量入口按 B2 收进卡片自己的工具栏（选中或勾选的卡才出现，不常驻）。
-->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from "vue";
import {
  batchConfirmIntents,
  confirmSingleIntent,
  fetchRecoveryPreview,
  recoverIntent,
  rejectIntent,
} from "../../../services/interactive";
import {
  capabilityRows,
  batchConfirmState,
  confirmBlockReason,
  confirmBlockText,
  cardBlockText,
  isNeedsUpdate,
  intentDisplayMap,
  intentProgressText,
  authorizationNotice,
  partialConfirmView,
  placeIntentDisplaysAvoidingOverlap,
  readIntentAnchor,
  readIntentDisplay,
  recoveryFacts,
  recoveryResultText,
  selectedConfirmIds,
  summarizeConfirm,
  fallbackIntentDisplay,
  DEFAULT_INTENT_CARD_SIZE,
  type ConfirmSummary,
  type IntentDisplayPoint,
  type IntentPlacementRect,
  type IntentViewWithDisplay,
  type RecoveryFacts,
} from "./intentDisplay";
import {
  clampCardToBounds,
  groupOffscreen,
  rectToScreen,
  resolveAnchorPoint,
  viewToCenterCard,
  viewToFitRects,
  type OverlayView,
  type Rect,
} from "./intentOverlay";
import { canRecover, isConfirmable, statusLabel, statusTone, type IntentView } from "../../../interactive/intentWorkbench";
import { useInteractiveStore } from "../../../stores/interactive";

const props = withDefaults(
  defineProps<{
    /** 新链意图视图（真实 IntentView；display / anchor / turn_id 是 Phase 3 追加字段） */
    views: IntentViewWithDisplay[];
    /** 板面身份；没有时不发任何确认 / 恢复请求（如实禁用，不伪造结果） */
    boardId?: string;
    /** 画布视野（板面→屏幕：sx = view.x + boardX * view.scale） */
    view?: { x: number; y: number; scale: number } | null;
    /** 板面可视范围（板面坐标，用于屏外判定与夹取范围） */
    width: number;
    height: number;
    scale?: number;
    /** 板面正式卡片的真实外框（含 id）：锚点、避让、屏外判定都用它 */
    cards?: Array<{ id: string; x: number; y: number; w: number; h: number }>;
    /** 板面卡片的可读标题（id → 标题）：详情「依据」用标题而不是裸 id */
    cardLabels?: Record<string, string> | null;
    /** 外部选中的意图 id（可选；不传就由本层自己管） */
    selectedId?: string | null;
    /** 外部覆盖的显示位置（例如 Lead 的乐观更新） */
    displayOverrides?: Record<string, IntentDisplayPoint> | null;
    /** 只读（例如提交 / 审批进行中） */
    disabled?: boolean;
    /** F10：每张卡的显示位置保存状态（等待保存 / 保存失败），由页面权威状态传入 */
    displayStates?: Record<string, { phase: string; error?: string | null }> | null;
    /** F06：意图清单读取失败时，依赖最新事实的确认 / 恢复必须先核实。 */
    factsStale?: boolean;
    factsError?: string | null;
  }>(),
  {
    boardId: "",
    view: null,
    scale: 1,
    cards: () => [],
    cardLabels: null,
    selectedId: null,
    displayOverrides: null,
    disabled: false,
    displayStates: null,
    factsStale: false,
    factsError: null,
  },
);

const emit = defineEmits<{
  (e: "select", intentId: string | null): void;
  /** 持久化接口：位置按 intent_id 绑定（Lead 写 store / API；本层只做显示） */
  (e: "display-change", payload: { intentId: string; x: number; y: number }): void;
  /** 确认 / 恢复之后让外层重新读取意图视图（真实状态以服务端为准） */
  (e: "refresh"): void;
  (e: "confirmed", summary: ConfirmSummary): void;
  (e: "open-record", intent: IntentView): void;
}>();

const CARD = DEFAULT_INTENT_CARD_SIZE;
const store = useInteractiveStore();

function finiteOr(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

/* ---- 视野 / 屏幕空间 ----------------------------------------------------- */

const overlayView = computed<OverlayView>(() => {
  const raw = props.view;
  const scale = finiteOr(raw?.scale, finiteOr(props.scale, 1));
  return {
    x: finiteOr(raw?.x, 0),
    y: finiteOr(raw?.y, 0),
    scale: scale > 0 ? scale : 1,
  };
});

/** 本层盒子 = 板面视口（屏幕像素）。宽高由板面可视范围 × 缩放得到。 */
const viewportSize = computed<{ w: number; h: number }>(() => ({
  w: Math.max(0, finiteOr(props.width, 0) * overlayView.value.scale),
  h: Math.max(0, finiteOr(props.height, 0) * overlayView.value.scale),
}));

const worldStyle = computed(() => ({
  transform: "translate(" + overlayView.value.x + "px," + overlayView.value.y + "px) scale(" + overlayView.value.scale + ")",
}));

const layerStyle = computed(() => ({ width: "100%", height: "100%" }));

/* ---- 板面卡片与可放范围 --------------------------------------------------- */

const boardCards = computed(() => (props.cards ?? []).filter((card) => card && typeof card.id === "string" && card.id));

function cardFrameOf(cardId: string): Rect | null {
  const card = boardCards.value.find((item) => item.id === cardId);
  return card ? { x: card.x, y: card.y, w: card.w, h: card.h } : null;
}

/**
 * 卡片允许存在的世界范围：板面内容包围盒再向外一屏。
 * 只防「离谱坐标」，**不再夹进视口** —— 夹进视口正是「永远看不到真实位置」的原因。
 */
const boardBounds = computed<Rect>(() => {
  const cards = boardCards.value;
  if (!cards.length) {
    // 没有板面卡片可量（空板 / 首帧 / jsdom）：给一块足够大的世界范围。
    // 绝不能退化成 1×1 —— 那会把所有意图卡夹到原点（真实位置的显示就丢了）。
    const w = Math.max(2400, finiteOr(props.width, 0) * 2);
    const h = Math.max(1600, finiteOr(props.height, 0) * 2);
    return { x: 0, y: 0, w, h };
  }
  const minX = Math.min(...cards.map((card) => card.x));
  const minY = Math.min(...cards.map((card) => card.y));
  const maxX = Math.max(...cards.map((card) => card.x + card.w));
  const maxY = Math.max(...cards.map((card) => card.y + card.h));
  const pad = 800;
  return { x: minX - pad, y: minY - pad, w: maxX - minX + pad * 2, h: maxY - minY + pad * 2 };
});

/**
 * 首选落点（板面坐标）：拖动中的手 > 父级权威覆盖 > 用户拖过的持久化位置 > QIO 锚点 > 网格兜底。
 * 锚点（P2）优先级低于用户已经拖过的位置：用户的手永远赢。
 */
interface PreferredPlacement {
  point: IntentDisplayPoint;
  /** 落点来自哪里（调试与测试用；也解释「为什么这张卡在这里」） */
  source: "drag" | "override" | "display" | "anchor" | "grid";
  anchorCardId: string | null;
}

function preferredPointOf(view: IntentViewWithDisplay, index: number): PreferredPlacement {
  const id = view.intent_id;
  if (dragPoint.value[id]) {
    const point = dragPoint.value[id];
    return { point: { x: point.x, y: point.y }, source: "drag", anchorCardId: null };
  }
  const override = props.displayOverrides?.[id];
  if (override && Number.isFinite(override.x) && Number.isFinite(override.y)) {
    return { point: { x: override.x, y: override.y }, source: "override", anchorCardId: null };
  }
  const stored = readIntentDisplay(view);
  if (stored) return { point: stored, source: "display", anchorCardId: null };
  const anchor = readIntentAnchor(view) ?? basisAnchorOf(view);
  if (anchor) {
    const frame = cardFrameOf(anchor.card_id);
    if (frame) {
      const spot = resolveAnchorPoint(anchor, frame, CARD, boardBounds.value);
      if (spot) return { point: spot, source: "anchor", anchorCardId: anchor.card_id };
    }
  }
  return { point: fallbackIntentDisplay(index), source: "grid", anchorCardId: null };
}

/** 每张卡的首选落点与来源（落点解析前的那一步，单独可读）。 */
const preferred = computed<Record<string, PreferredPlacement>>(() => {
  const out: Record<string, PreferredPlacement> = {};
  (props.views ?? []).forEach((view, index) => {
    if (!view || typeof view.intent_id !== "string" || !view.intent_id) return;
    out[view.intent_id] = preferredPointOf(view, index);
  });
  return out;
});

/** 没有 anchor 时的兜底锚点：依据里 role=target 的那张卡（没有就第一张）。 */
function basisAnchorOf(view: IntentViewWithDisplay): { card_id: string; side: "right"; gap: number } | null {
  const basis = (view.basis ?? []) as Array<{ card_id?: unknown; role?: unknown }>;
  const target = basis.find((item) => item && item.role === "target") ?? basis[0];
  const cardId = target && typeof target.card_id === "string" ? target.card_id : "";
  return cardId ? { card_id: cardId, side: "right", gap: 24 } : null;
}

/* ---- 拖动 ---------------------------------------------------------------- */

const dragPoint = ref<Record<string, IntentDisplayPoint>>({});

interface DragState {
  intentId: string;
  startClient: { x: number; y: number };
  startDisplay: IntentDisplayPoint;
  moved: boolean;
}
const drag = ref<DragState | null>(null);

function onCardPointerDown(view: IntentViewWithDisplay, event: PointerEvent): void {
  event.stopPropagation();
  if (props.disabled) return;
  if (event.button !== undefined && event.button !== 0) return;
  const start = displays.value[view.intent_id] ?? { x: 0, y: 0 };
  drag.value = {
    intentId: view.intent_id,
    startClient: { x: event.clientX, y: event.clientY },
    startDisplay: { x: start.x, y: start.y },
    moved: false,
  };
  window.addEventListener("pointermove", onPointerMove);
  window.addEventListener("pointerup", onPointerUp);
  window.addEventListener("pointercancel", onPointerCancel);
}

function onPointerMove(event: PointerEvent): void {
  const state = drag.value;
  if (!state) return;
  const dx = event.clientX - state.startClient.x;
  const dy = event.clientY - state.startClient.y;
  if (!state.moved && Math.abs(dx) + Math.abs(dy) < 4) return;
  state.moved = true;
  const scale = overlayView.value.scale;
  dragPoint.value = {
    ...dragPoint.value,
    [state.intentId]: clampCardToBounds(
      { x: state.startDisplay.x + dx / scale, y: state.startDisplay.y + dy / scale },
      CARD,
      boardBounds.value,
    ),
  };
}

function clearDragPoint(intentId: string): void {
  if (!Object.prototype.hasOwnProperty.call(dragPoint.value, intentId)) return;
  const next = { ...dragPoint.value };
  delete next[intentId];
  dragPoint.value = next;
}

function onPointerUp(): void {
  const state = drag.value;
  detachDrag();
  if (!state) return;
  if (!state.moved) {
    clearDragPoint(state.intentId);
    select(state.intentId);
    return;
  }
  const point = dragPoint.value[state.intentId];
  clearDragPoint(state.intentId);
  if (!point) return;
  emit("display-change", { intentId: state.intentId, x: point.x, y: point.y });
}

function onPointerCancel(): void {
  const state = drag.value;
  detachDrag();
  if (state) clearDragPoint(state.intentId);
}

function detachDrag(): void {
  drag.value = null;
  window.removeEventListener("pointermove", onPointerMove);
  window.removeEventListener("pointerup", onPointerUp);
  window.removeEventListener("pointercancel", onPointerCancel);
}

onBeforeUnmount(() => {
  detachDrag();
  clearArrivalTimers();
});

/* ---- 落点：锚点 → 真实位置 → 互相避让（不夹视口） ------------------------ */

/*
 * 板上只画「还需要用户处理」的意图。
 * completed / cancelled / rejected 是已结束的结论：成果已经落板（或被取消 / 拒绝），
 * 板上不该再留虚线意图卡与详情 —— 2026-12-10 用户返修：成果卡出现后意图卡与详情仍在。
 * 历史仍可在「执行记录 / 恢复」里查，不靠这块浮层承担。
 */
const TERMINAL_FOR_BOARD = new Set(["completed", "cancelled", "rejected"]);
function visibleOnBoard(view: IntentViewWithDisplay | null | undefined): boolean {
  if (!view || typeof view.intent_id !== "string" || !view.intent_id) return false;
  return !TERMINAL_FOR_BOARD.has(String(view.status ?? ""));
}

const displays = computed<Record<string, IntentDisplayPoint>>(() => {
  const views = (props.views ?? []).filter(visibleOnBoard);
  const items = views.map((view) => ({
    id: view.intent_id,
    point: preferred.value[view.intent_id]?.point ?? { x: 0, y: 0 },
    pinned: Boolean(dragPoint.value[view.intent_id]),
  }));
  const obstacles: IntentPlacementRect[] = boardCards.value.map((card) => ({ x: card.x, y: card.y, w: card.w, h: card.h }));
  return placeIntentDisplaysAvoidingOverlap(items, CARD, boardBounds.value, obstacles);
});

/* ---- 选中 / 勾选 ---------------------------------------------------------- */

const selected = ref<string | null>(props.selectedId ?? null);
watch(
  () => props.selectedId,
  (value) => {
    selected.value = value ?? null;
  },
);

const checkedIds = ref<string[]>([]);
const notice = ref("");
const error = ref("");
const busy = ref("");
const summary = ref<ConfirmSummary | null>(null);
const recoveryTargetId = ref("");
const recovery = ref<RecoveryFacts | null>(null);

const canCancelSelected = computed(() => {
  const status = selectedView.value?.view.status;
  return status === "running" || status === "queued";
});

function displayStateOf(intentId: string): { phase: string; error?: string | null } | null {
  return props.displayStates?.[intentId] ?? null;
}

interface RenderedIntent {
  view: IntentViewWithDisplay;
  display: IntentDisplayPoint;
  persisted: boolean;
  tone: string;
  blockReason: ReturnType<typeof confirmBlockReason>;
  blockText: string;
  selectable: boolean;
  recoverable: boolean;
  auth: ReturnType<typeof authorizationNotice>;
  progressText: string;
  statusText: string;
  displaySource: PreferredPlacement["source"];
  anchorCardId: string | null;
}

const rendered = computed<RenderedIntent[]>(() =>
  (props.views ?? [])
    .filter(visibleOnBoard)
    .map((view) => {
      const display = displays.value[view.intent_id] ?? { x: 0, y: 0 };
      const stored = readIntentDisplay(view);
      const persisted = Boolean(
        stored || (props.displayOverrides && props.displayOverrides[view.intent_id]) || dragPoint.value[view.intent_id],
      );
      const blockReason = confirmBlockReason(view);
      const auth = authorizationNotice(view);
      return {
        view,
        display,
        persisted,
        tone: statusTone(view.status),
        blockReason,
        blockText: cardBlockText(view),
        selectable: blockReason === null,
        recoverable: canRecover(view),
        auth,
        progressText: intentProgressText(view),
        statusText: auth.state === "reconfirm" ? auth.label : statusLabel(view.status),
        displaySource: preferred.value[view.intent_id]?.source ?? "grid",
        anchorCardId: preferred.value[view.intent_id]?.anchorCardId ?? null,
      };
    }),
);

/** F06：事实可疑时给用户看的一致说明（确认 / 恢复 / 拒绝都先停一下）。 */
const staleBanner = computed(
  () =>
    (props.factsError ? "意图清单更新失败（" + props.factsError + "）。" : "意图清单更新失败。") +
    "界面上是上次读到的事实：确认 / 恢复 / 拒绝会先暂停，请先重试读取最新事实。",
);

function staleText(): string {
  return staleBanner.value + "（已暂停这次动作，不做猜测，也不会自动重试成确认。）";
}

function canReject(view: IntentViewWithDisplay | null | undefined): boolean {
  if (!view) return false;
  return Boolean(view.raw_legacy_status) || isNeedsUpdate(view);
}

const batch = computed(() => batchConfirmState(props.views, checkedIds.value));
const checkedCount = computed(() => batch.value.count);
const selectedView = computed(() => rendered.value.find((item) => item.view.intent_id === selected.value) ?? null);
/** 「范围」用可数的 chips 表达，而不是一句话（读起来先看结构）。 */
const scopeChips = computed<Array<{ key: string; label: string; value: number; unit: string }>>(() => {
  const scope = selectedView.value?.view.scope;
  if (!scope) return [];
  const count = (value: unknown): number => (Array.isArray(value) ? value.length : 0);
  const chips: Array<{ key: string; label: string; value: number; unit: string }> = [];
  const read = count(scope.read_card_ids);
  const write = count(scope.write_card_ids);
  const groups = count(scope.group_ids);
  const actions = count(scope.allowed_actions);
  const maxNew = Number((scope as { max_new_cards?: unknown }).max_new_cards ?? 0) || 0;
  if (read) chips.push({ key: "read", label: "读取", value: read, unit: "张" });
  if (write) chips.push({ key: "write", label: "修改", value: write, unit: "张" });
  if (groups) chips.push({ key: "groups", label: "组", value: groups, unit: "个" });
  if (actions) chips.push({ key: "actions", label: "动作", value: actions, unit: "类" });
  if (maxNew > 0) chips.push({ key: "new", label: "新建", value: maxNew, unit: "个以内" });
  return chips;
});

/** 「依据」：角色 + 卡片标题（拿不到标题才退回短 id）+ 版本。 */
const basisRows = computed<Array<{ key: string; role: string; roleKey: string; name: string; version: number; cardId: string }>>(() => {
  const basis = selectedView.value?.view.basis ?? [];
  return basis.map((item, index) => {
    const role = String(item.role ?? "");
    const roleKey = role === "target" ? "target" : role === "source" ? "source" : role === "context" ? "context" : "other";
    const roleLabel = roleKey === "target" ? "目标" : roleKey === "source" ? "来源" : roleKey === "context" ? "上下文" : "依据";
    const cardId = String(item.card_id ?? "");
    const label = props.cardLabels?.[cardId] || "";
    const short = cardId.length > 18 ? cardId.slice(0, 8) + "…" + cardId.slice(-4) : cardId;
    return { key: cardId + ":" + index, role: roleLabel, roleKey, name: label || short, version: Number(item.version ?? 0), cardId };
  });
});

/** 详情里的其余能力行（范围 / 依据 / 授权已在专门区块里，不重复）。 */
const selectedRows = computed(() =>
  (selectedView.value ? capabilityRows(selectedView.value.view) : []).filter(
    (row) => row.key === "dependencies" || row.key === "operations" || row.key === "outcome",
  ),
);
const selectableCount = computed(() => rendered.value.filter((item) => item.selectable).length);
const partialView = computed(() => partialConfirmView(summary.value));
const retryFailedIds = computed(() => selectedConfirmIds(props.views, partialView.value.retryable));

/**
 * 确认结果是否需要额外说明。
 *
 * 2026-12-10 用户实测口径：**确认成功后意图卡自身的状态就是反馈** ——
 * 绿色 notice 与逐项结果面板都不再出现（两个块都不显示，不是只留一个）。
 * 只有「失败 / 部分失败 / 已确认但没开始执行（含没有执行轮次）」这类需要解释原因的结果
 * 才显示，而且只显示一处：结果面板（它同时承载重试失败项入口）。
 */
function confirmNeedsReport(result: ConfirmSummary): boolean {
  return result.startFailed || result.failedIds.length > 0 || result.startedUnknownIds.length > 0;
}

/**
 * 结果面板里的意图称呼：卡片标题优先（拿不到才退回短 id）。
 * 失败说明是给用户看的，不该以内部 id 开头；id 仍保留在 data 属性里供排查。
 */
function labelOf(intentId: string): string {
  const view = (props.views ?? []).find((item) => item && item.intent_id === intentId);
  const title = String(view?.title ?? "").trim() || String(props.cardLabels?.[intentId] ?? "").trim();
  if (title) return title;
  return intentId.length > 18 ? intentId.slice(0, 8) + "…" + intentId.slice(-4) : intentId;
}

function labelsOf(ids: readonly string[]): string {
  return ids.map(labelOf).join("、");
}

/** 「已确认但本次没有开始执行」的真实原因（topic_unresolved 这类原因码翻成一句人话）。 */
const startFailedText = computed(() => {
  const result = summary.value;
  if (!result || !result.startFailed) return "";
  const reason = result.startError || "服务端没有返回具体原因";
  return result.startCode === "topic_unresolved" ? "原提交话题无法确认（" + reason + "）" : reason;
});

/** 结果面板标题：部分完成用 partialView 的标题；「已确认但没开始执行」单独说清。 */
const summaryTitle = computed(() => {
  const result = summary.value;
  if (!result) return "";
  if (partialView.value.title) return partialView.value.title;
  return result.startFailed ? "已确认，但本次没有开始执行" : "";
});
const canAct = computed(() => Boolean(props.boardId) && !props.disabled);

/**
 * #8：详情头部的状态与卡片同口径 —— 只有授权事实说「需重新确认」时才用授权标签，
 * 否则按真实状态显示（首次待确认 = 待确认，不写「待再次确认」）。
 */
function displayStatusOf(item: RenderedIntent | null): string {
  if (!item) return "";
  return item.auth.state === "reconfirm" ? item.auth.label : statusLabel(item.view.status);
}

/** #9：这张卡在视口里是否完整可见（不完整时工具栏给「定位」，用既有居中逻辑把它带回来）。 */
const activeFullyVisible = computed<boolean>(() => {
  const item = activeItem.value;
  if (!item) return true;
  const screen = rectToScreen({ x: item.display.x, y: item.display.y, w: CARD.w, h: CARD.h }, overlayView.value);
  const vp = viewportSize.value;
  if (vp.w <= 0 || vp.h <= 0) return true;
  return screen.x >= 0 && screen.y >= 0 && screen.x + screen.w <= vp.w && screen.y + screen.h <= vp.h;
});

/** 定位到当前意图：复用屏外水滴的同一套居中 + 平滑平移入口（只改视野，不改状态）。 */
function locateActive(): void {
  const item = activeItem.value;
  if (!item) return;
  const target = viewToCenterCard(
    { x: item.display.x, y: item.display.y, w: CARD.w, h: CARD.h },
    viewportSize.value,
    overlayView.value,
  );
  window.dispatchEvent(
    new CustomEvent("qio:interactive:pan-view", {
      detail: { x: target.x, y: target.y, scale: target.scale, ms: 620 },
    }),
  );
}

/** 工具栏跟着「当前那张卡」：优先选中卡，其次最后勾选的卡。 */
const activeItem = computed<RenderedIntent | null>(() => {
  if (selectedView.value) return selectedView.value;
  const lastChecked = checkedIds.value[checkedIds.value.length - 1];
  if (!lastChecked) return null;
  return rendered.value.find((item) => item.view.intent_id === lastChecked) ?? null;
});

function arrowDegrees(angle: number): number {
  return (angle * 180) / Math.PI - 90;
}

/* 工具栏宽度：按内容量（固定 200px 会留一片空白），量不到时用 140 兜底。 */
const toolbarEl = ref<HTMLElement | null>(null);
const toolbarWidth = ref(0);
let toolbarResize: ResizeObserver | null = null;

function measureToolbar(): void {
  const el = toolbarEl.value;
  if (!el) return;
  const width = el.getBoundingClientRect?.().width || el.offsetWidth || 0;
  toolbarWidth.value = width > 0 ? Math.ceil(width) : 0;
}

watch(
  () => [activeItem.value?.view.intent_id ?? "", batch.value.enabled, batch.value.count, busy.value, props.factsStale],
  async () => {
    await nextTick();
    measureToolbar();
    const el = toolbarEl.value;
    if (!toolbarResize && el && typeof ResizeObserver === "function") {
      toolbarResize = new ResizeObserver(() => measureToolbar());
      toolbarResize.observe(el);
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  toolbarResize?.disconnect();
  toolbarResize = null;
});

const toolbarStyle = computed(() => {
  const item = activeItem.value;
  if (!item) return {};
  const screen = rectToScreen({ x: item.display.x, y: item.display.y, w: CARD.w, h: CARD.h }, overlayView.value);
  const vp = viewportSize.value;
  const width = toolbarWidth.value || 140;
  const height = 30;
  // 详情面板开着时，工具栏不许压到详情上（窄窗口里两者会撞在一起）。
  const detailWidth = Math.min(380, vp.w * 0.48);
  const rightLimit = selectedView.value && vp.w > detailWidth * 2 ? vp.w - detailWidth - 12 : vp.w - 8;
  let left = screen.x + screen.w + 8;
  if (left + width > rightLimit) left = screen.x - width - 8;
  left = Math.max(8, Math.min(left, Math.max(8, rightLimit - width)));
  /*
    #9：工具栏必须留在意图层自己的可视区内 —— 卡片被平移到视口上缘外时，
    原实现直接把 top 写成负值：工具栏被层的 overflow:hidden 裁掉（或被全局栏盖住），
    「确认这条」既看不见也点不到。上下都夹进 [8, vp.h - 8 - height]。
  */
  const maxTop = Math.max(8, vp.h - height - 8);
  const top = Math.max(8, Math.min(maxTop, screen.y));
  return { left: Math.round(left) + "px", top: Math.round(top) + "px" };
});

/* ---- 屏外水滴标记 ---------------------------------------------------------- */

const arrowsShown = ref(true);

const arrows = computed(() => {
  if (!arrowsShown.value) return [];
  const frames = rendered.value.map((item) => ({
    id: item.view.intent_id,
    rect: { x: item.display.x, y: item.display.y, w: CARD.w, h: CARD.h },
  }));
  return groupOffscreen(
    frames,
    { x: 0, y: 0, w: viewportSize.value.w, h: viewportSize.value.h },
    overlayView.value,
  ).map((group) => ({
    key: group.ids.join("|"),
    ids: group.ids,
    point: group.point,
    big: group.big,
    angle: group.angle,
  }));
});

function onArrowClick(arrow: { ids: string[]; big: boolean }): void {
  const frames = rendered.value
    .filter((item) => arrow.ids.includes(item.view.intent_id))
    .map((item) => ({ x: item.display.x, y: item.display.y, w: CARD.w, h: CARD.h }));
  if (!frames.length) return;
  const target =
    frames.length > 1
      ? viewToFitRects(frames, viewportSize.value, 60)
      : viewToCenterCard(frames[0], viewportSize.value, overlayView.value);
  window.dispatchEvent(
    new CustomEvent("qio:interactive:pan-view", {
      detail: { x: target.x, y: target.y, scale: target.scale, ms: frames.length > 1 ? 900 : 820 },
    }),
  );
}

/* ---- 新意图到达：整块板四边闪一次，闪动开始淡出时标记浮现 ---------------- */

const FLASH_MS = 660;
const ARROW_REVEAL_MS = Math.round(FLASH_MS * 0.3);

const flashActive = ref(false);
const flashKey = ref(0);
let flashTimer = 0;
let arrowTimer = 0;
let knownIntentIds = new Set<string>();

function clearArrivalTimers(): void {
  if (flashTimer) window.clearTimeout(flashTimer);
  if (arrowTimer) window.clearTimeout(arrowTimer);
  flashTimer = 0;
  arrowTimer = 0;
}

function runArrival(): void {
  clearArrivalTimers();
  arrowsShown.value = false;
  flashActive.value = true;
  flashKey.value += 1;
  arrowTimer = window.setTimeout(() => {
    arrowsShown.value = true;
    arrowTimer = 0;
  }, ARROW_REVEAL_MS);
  flashTimer = window.setTimeout(() => {
    flashActive.value = false;
    flashTimer = 0;
  }, FLASH_MS + 40);
}

watch(
  () => (props.views ?? []).map((view) => view?.intent_id).filter(Boolean).join("\u0001"),
  () => {
    const ids = (props.views ?? []).map((view) => view?.intent_id).filter(Boolean) as string[];
    const added = ids.filter((id) => !knownIntentIds.has(id));
    const first = knownIntentIds.size === 0;
    knownIntentIds = new Set(ids);
    if (!added.length) return;
    if (first) {
      arrowsShown.value = true;
      return;
    }
    runArrival();
  },
  { immediate: true },
);

/* ---- 确认 / 恢复 / 拒绝（沿用既有语义，只换界面位置） -------------------- */

function errorMessage(cause: unknown): string {
  return (cause as Error)?.message ?? String(cause) ?? "原因未知";
}

function isChecked(intentId: string): boolean {
  return checkedIds.value.includes(intentId);
}

function toggleChecked(intentId: string): void {
  if (!rendered.value.find((item) => item.view.intent_id === intentId)?.selectable) return;
  checkedIds.value = isChecked(intentId)
    ? checkedIds.value.filter((item) => item !== intentId)
    : [...checkedIds.value, intentId];
}

function select(intentId: string | null): void {
  selected.value = intentId;
  recoveryTargetId.value = "";
  recovery.value = null;
  emit("select", intentId);
}

function closeDetail(): void {
  select(null);
}

async function confirmOne(view: IntentViewWithDisplay): Promise<void> {
  error.value = "";
  notice.value = "";
  summary.value = null;
  if (props.factsStale) {
    error.value = staleText();
    return;
  }
  const block = confirmBlockReason(view);
  if (block) {
    error.value = confirmBlockText(view);
    return;
  }
  if (!canAct.value) {
    error.value = "没有板面身份或正在处理：不能确认（不会伪造结果）。";
    return;
  }
  if (busy.value) return;
  busy.value = view.intent_id;
  try {
    const response = await confirmSingleIntent(view.intent_id, props.boardId);
    const result = summarizeConfirm(response, [view.intent_id], { batch: false });
    // 成功 = 安静（卡片状态即反馈）；只有需要解释原因的结果才留在结果面板里（唯一一处）。
    summary.value = confirmNeedsReport(result) ? result : null;
    emit("confirmed", result);
    emit("refresh");
  } catch (cause) {
    error.value = "确认没有完成：" + errorMessage(cause);
  } finally {
    busy.value = "";
  }
}

async function confirmBatch(): Promise<void> {
  error.value = "";
  notice.value = "";
  summary.value = null;
  if (props.factsStale) {
    error.value = staleText();
    return;
  }
  const state = batch.value;
  if (!state.enabled) {
    error.value = state.hint;
    return;
  }
  if (!canAct.value) {
    error.value = "没有板面身份或正在处理：不能确认（不会伪造结果）。";
    return;
  }
  if (busy.value) return;
  busy.value = "batch";
  try {
    const response = await batchConfirmIntents(props.boardId, state.ids);
    const result = summarizeConfirm(response, state.ids, { batch: true });
    summary.value = confirmNeedsReport(result) ? result : null;
    checkedIds.value = [];
    emit("confirmed", result);
    emit("refresh");
  } catch (cause) {
    error.value = "同批确认没有完成：" + errorMessage(cause);
  } finally {
    busy.value = "";
  }
}

async function retryFailedConfirm(): Promise<void> {
  // 先按**当前结果面板**取出失败项身份，再收起面板；顺序反了就等于清空重试目标。
  const ids = retryFailedIds.value;
  error.value = "";
  notice.value = "";
  summary.value = null;
  if (props.factsStale) {
    error.value = staleText();
    return;
  }
  if (!ids.length) {
    error.value = "没有可重试的失败项：这些意图的状态已经变化，请按最新状态处理。";
    return;
  }
  if (!canAct.value) {
    error.value = "没有板面身份或正在处理：不能重试确认（不会伪造结果）。";
    return;
  }
  if (busy.value) return;
  busy.value = "retry-failed";
  try {
    const response = ids.length === 1 ? await confirmSingleIntent(ids[0], props.boardId) : await batchConfirmIntents(props.boardId, ids);
    const result = summarizeConfirm(response, ids, { batch: ids.length > 1 });
    summary.value = confirmNeedsReport(result) ? result : null;
    emit("confirmed", result);
    emit("refresh");
  } catch (cause) {
    error.value = "重试确认没有完成：" + errorMessage(cause);
  } finally {
    busy.value = "";
  }
}

async function cancelSelected(): Promise<void> {
  const view = selectedView.value?.view;
  if (!view) return;
  busy.value = "cancel:" + view.intent_id;
  error.value = "";
  try {
    await store.cancelExecution(view.intent_id);
    emit("refresh");
  } catch (cause) {
    error.value = errorMessage(cause);
  } finally {
    busy.value = "";
  }
}

async function openRecovery(view: IntentViewWithDisplay): Promise<void> {
  if (!canRecover(view)) return;
  if (props.factsStale) {
    error.value = staleText();
    return;
  }
  recoveryTargetId.value = view.intent_id;
  recovery.value = null;
  try {
    const response = await fetchRecoveryPreview(view.intent_id);
    recovery.value = recoveryFacts(response?.preview, response?.available !== false);
  } catch (cause) {
    recovery.value = {
      available: false,
      canResume: false,
      reasons: [],
      operations: [],
      dependencies: [],
      text: "读取恢复预览失败：" + errorMessage(cause),
    };
  }
}

async function confirmRecovery(view: IntentViewWithDisplay): Promise<void> {
  const facts = recovery.value;
  if (!facts || !facts.canResume || busy.value) return;
  if (props.factsStale) {
    error.value = staleText();
    return;
  }
  if (!props.boardId) {
    error.value = "没有板面身份：不能恢复（不会伪造结果）。";
    return;
  }
  busy.value = "recover:" + view.intent_id;
  error.value = "";
  try {
    const result = await recoverIntent(view.intent_id, props.boardId, view.version);
    notice.value = recoveryResultText(result);
    recoveryTargetId.value = "";
    recovery.value = null;
    emit("refresh");
  } catch (cause) {
    error.value = "恢复没有完成：" + errorMessage(cause);
  } finally {
    busy.value = "";
  }
}

async function rejectOne(view: IntentViewWithDisplay): Promise<void> {
  error.value = "";
  notice.value = "";
  if (props.factsStale) {
    error.value = staleText();
    return;
  }
  if (!canReject(view)) {
    error.value = "这条意图不在旧链存储里：走对应的确认 / 取消流程，不用拒绝接口。";
    return;
  }
  if (!canAct.value) {
    error.value = "没有板面身份或正在处理：不能拒绝（不会伪造结果）。";
    return;
  }
  if (busy.value) return;
  busy.value = "reject:" + view.intent_id;
  try {
    await rejectIntent(view.intent_id);
    notice.value = "已拒绝：" + (view.title || view.intent_id) + "（板面原内容保留，不会执行）。";
    emit("refresh");
  } catch (cause) {
    error.value = "拒绝没有完成：" + errorMessage(cause);
  } finally {
    busy.value = "";
  }
}

/** 供测试 / 外层读当前显示位置（不改任何状态） */
function displayOf(intentId: string): IntentDisplayPoint | null {
  return displays.value[intentId] ?? null;
}

defineExpose({ displayOf, select, confirmOne, confirmBatch });
</script>

<template>
  <!--
    #9 / #10：意图层拆成**两个显式子层**，层级有确定语义（见 style 里的注释）：
    - cards 子层（z 46）：意图卡本身 —— 在板面卡片与尺寸把手（45）之上，
      但**低于**卡片局部工具栏宿主（50）：卡片的「更多 / 整理」菜单打开时，
      菜单永远收得到鼠标，不会被一张飘过去的意图卡挡住；
    - ui 子层（z 56）：当前意图的工具栏 / 详情 / 屏外水滴 / 结果 —— 必须高于
      卡片局部工具栏，选中的意图点「确认这条」不会被邻卡的复制 / 书签等按钮抢走。
  -->
  <section class="intent-layer" data-im="intent-layer" aria-label="虚拟意图（确认前不执行）" :style="layerStyle">
    <div class="intent-cards-layer">
    <!-- 世界层：卡片保持板面坐标（自己复制画布的 translate + scale） -->
    <div class="intent-world" :style="worldStyle">
      <article
        v-for="item in rendered"
        :key="item.view.intent_id"
        class="virtual-intent"
        :class="[item.tone, { selected: selected === item.view.intent_id, checked: isChecked(item.view.intent_id) }]"
        :style="{ left: item.display.x + 'px', top: item.display.y + 'px', width: CARD.w + 'px', minHeight: CARD.h + 'px' }"
        data-im="virtual-intent"
        data-virtual="1"
        :data-intent-id="item.view.intent_id"
        :data-status="item.view.status"
        :data-selected="selected === item.view.intent_id ? 'true' : 'false'"
        :data-display-persisted="item.persisted ? 'true' : 'false'"
        :data-display-state="displayStateOf(item.view.intent_id)?.phase ?? 'confirmed'"
        :data-display-source="item.displaySource"
        :data-anchor-card-id="item.anchorCardId ?? undefined"
        @pointerdown="onCardPointerDown(item.view, $event)"
      >
        <header class="vi-head">
          <span class="vi-badge">虚拟</span>
          <span class="vi-title">{{ item.view.title || "待确认意图" }}</span>
          <span
            class="vi-status"
            :class="item.tone"
            data-im="virtual-intent-status"
            :data-auth-state="item.auth.state"
            :title="item.auth.state === 'reconfirm' ? item.auth.reason : undefined"
          >{{ item.statusText }}</span>
          <span v-if="dragPoint[item.view.intent_id]" class="vi-move" data-im="intent-move-preview">移动预览</span>
          <label v-if="item.selectable" class="vi-check" @pointerdown.stop>
            <input
              type="checkbox"
              data-im="intent-check"
              :checked="isChecked(item.view.intent_id)"
              @change="toggleChecked(item.view.intent_id)"
            />
            选择
          </label>
        </header>
        <p v-if="item.blockText" class="vi-block" data-im="intent-block">{{ item.blockText }}</p>
        <p v-else-if="!item.progressText" class="vi-note" data-im="intent-virtual-note">确认后由服务端续作。</p>
        <p v-if="displayStateOf(item.view.intent_id)?.phase === 'pending'" class="vi-meta mono" data-im="intent-display-pending">位置等待保存…</p>
        <p v-else-if="displayStateOf(item.view.intent_id)?.phase === 'failed'" class="vi-meta warn" data-im="intent-display-failed">位置保存失败：{{ displayStateOf(item.view.intent_id)?.error }}</p>
        <p v-if="item.progressText" class="vi-meta mono" data-im="intent-progress">{{ item.progressText }}</p>
        <p
          v-if="item.view.operations_summary && (item.view.operations_summary.applied || item.view.operations_summary.running || item.view.operations_summary.pending || item.view.operations_summary.failed)"
          class="vi-meta mono"
          data-im="intent-operations-summary"
        >操作：已完成 {{ item.view.operations_summary.applied ?? 0 }} · 执行中 {{ item.view.operations_summary.running ?? 0 }} · 未开始 {{ item.view.operations_summary.pending ?? 0 }} · 失败 {{ item.view.operations_summary.failed ?? 0 }}</p>
        <p v-if="item.view.raw_legacy_status" class="vi-meta mono" data-im="intent-legacy-status">旧状态 {{ item.view.raw_legacy_status }}（只读，不冒充新状态）</p>
      </article>
    </div>
    </div>

    <div class="intent-ui-layer">
    <!-- ① 新意图到达：整块板四边主题色闪一次（屏幕空间，恒定） -->
    <div v-if="flashActive" :key="flashKey" class="intent-arrival-flash" data-im="intent-arrival-flash"></div>

    <!-- ② 屏外指向标记：水滴（圆身 + 沿朝向收尖），一个方向一个；同向多张合并成大水滴 -->
    <button
      v-for="arrow in arrows"
      :key="arrow.key"
      type="button"
      class="intent-arrow"
      :class="{ big: arrow.big }"
      :style="{ left: arrow.point.x + 'px', top: arrow.point.y + 'px' }"
      data-im="intent-offscreen-arrow"
      :data-intent-ids="arrow.ids.join(',')"
      :data-big="arrow.big ? '1' : '0'"
      :aria-label="arrow.big ? '移动到 ' + arrow.ids.length + ' 张屏外意图' : '移动到屏外意图'"
      @click="onArrowClick(arrow)"
    >
      <svg viewBox="-14 -14 28 28" aria-hidden="true" :style="{ transform: 'rotate(' + arrowDegrees(arrow.angle) + 'deg)' }">
        <path d="M0 -7 C-3.87 -7 -7 -3.87 -7 0 c0 5.25 7 13 7 13 s7 -7.75 7 -13 c0 -3.87 -3.13 -7 -7 -7 Z" />
      </svg>
    </button>

    <!--
      详情（屏幕空间右侧固定，恒定尺寸）：
      信息按「标题 → 目标/预期 → 范围 → 依据 → 依赖/账本 → 授权 → 进度 → 操作」分层，
      数字用 chips、依据用「角色 + 卡名 + 版本」的行，不再把长句和裸 id 堆成一段。
    -->
    <aside v-if="selectedView" class="detail" data-im="intent-detail" :data-intent-id="selectedView.view.intent_id">
      <header class="d-head">
        <div class="d-head-main">
          <h2 class="d-title">{{ selectedView.view.title || "待确认意图" }}</h2>
          <div class="d-meta">
            <span class="vi-status" :class="selectedView.tone" data-im="intent-detail-status">{{ displayStatusOf(selectedView) }}</span>
            <span class="d-ver mono" data-im="intent-detail-version">v{{ selectedView.view.version }}</span>
          </div>
        </div>
        <button class="d-close" type="button" data-im="intent-detail-close" aria-label="关闭详情" @click="closeDetail">
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" /></svg>
        </button>
      </header>

      <div class="d-body">
        <section v-if="selectedView.view.goal" class="d-section">
          <h3 class="d-label">目标</h3>
          <p class="d-goal" data-im="intent-goal">{{ selectedView.view.goal }}</p>
        </section>
        <section v-if="selectedView.view.expected" class="d-section">
          <h3 class="d-label">预期结果</h3>
          <p class="d-text" data-im="intent-expected">{{ selectedView.view.expected }}</p>
        </section>

        <section v-if="scopeChips.length" class="d-section">
          <h3 class="d-label">范围</h3>
          <ul class="d-chips" data-im="intent-row:scope">
            <li v-for="chip in scopeChips" :key="chip.key" :data-scope="chip.key">{{ chip.label }}<b>{{ chip.value }}</b>{{ chip.unit }}</li>
          </ul>
        </section>

        <section v-if="basisRows.length" class="d-section">
          <h3 class="d-label">依据</h3>
          <ul class="d-basis" data-im="intent-row:basis">
            <li v-for="row in basisRows" :key="row.key">
              <span class="d-role" :data-role="row.roleKey">{{ row.role }}</span>
              <span class="d-basis-name" :title="row.cardId">{{ row.name }}</span>
              <span class="d-basis-ver mono">v{{ row.version }}</span>
            </li>
          </ul>
        </section>

        <section v-for="row in selectedRows" :key="row.key" class="d-section" :data-im="'intent-row:' + row.key">
          <h3 class="d-label">{{ row.label }}</h3>
          <p class="d-text" :class="'tone-' + row.tone">{{ row.text }}</p>
        </section>

        <section v-if="selectedView.auth.state !== 'ok'" class="d-section">
          <h3 class="d-label">授权</h3>
          <p v-if="selectedView.auth.state === 'reconfirm'" class="d-auth is-reconfirm" role="status" data-im="intent-reauth-change">
            <span class="d-dot"></span><span class="d-auth-state">{{ selectedView.auth.label }}</span>
            <span class="d-auth-detail">{{ selectedView.auth.reason }}</span>
          </p>
          <p v-else class="d-auth" data-im="intent-auth-pending">
            <span class="d-dot"></span><span class="d-auth-state">{{ selectedView.auth.label }}</span>
            <span class="d-auth-detail">确认后才会开始执行。</span>
          </p>
        </section>

        <p v-if="selectedView.blockText" class="d-warn" data-im="intent-needs-update">{{ selectedView.blockText }}</p>
        <p v-if="selectedView.progressText" class="d-text mono" data-im="intent-detail-progress">{{ selectedView.progressText }}</p>
      </div>

      <footer class="d-foot">
        <button v-if="canReject(selectedView.view)" class="d-btn" type="button" data-im="intent-reject" :disabled="!canAct || Boolean(busy) || props.factsStale" title="拒绝这条待处理意图（板面原内容保留，不会执行）" @click="rejectOne(selectedView.view)">{{ busy === "reject:" + selectedView.view.intent_id ? "拒绝中…" : "拒绝" }}</button>
        <button v-if="selectedView.recoverable" class="d-btn" type="button" data-im="intent-recover-preview" :disabled="Boolean(busy)" @click="openRecovery(selectedView.view)">恢复预览</button>
        <button v-if="canCancelSelected" class="d-btn" type="button" data-im="intent-cancel" :disabled="Boolean(busy) || props.factsStale" title="取消这条任务的执行（不等于停止聊天）" @click="cancelSelected">{{ busy === "cancel:" + selectedView.view.intent_id ? "取消中…" : "取消执行" }}</button>
        <button class="d-link" type="button" data-im="intent-execution-record" @click="emit('open-record', selectedView.view)">执行记录</button>
      </footer>

      <div v-if="recoveryTargetId === selectedView.view.intent_id && recovery" class="d-recovery" data-im="intent-recovery">
        <p class="d-text" data-im="intent-recovery-text">{{ recovery.text }}</p>
        <div class="d-foot-actions">
          <button class="d-btn primary" type="button" data-im="intent-recover-confirm" :disabled="!recovery.canResume || !canAct || Boolean(busy)" @click="confirmRecovery(selectedView.view)">确认恢复</button>
          <button class="d-btn" type="button" data-im="intent-recover-cancel" @click="recoveryTargetId = ''">取消</button>
        </div>
      </div>
    </aside>

    <!--
      ③ B2 卡片工具栏：内容定宽，**只有一个主操作**。
      勾选 1 条 = 确认这条；勾选 ≥2 条 = 同批确认（数量是按钮上的徽标，不用句子解释）。
    -->
    <div v-if="activeItem" ref="toolbarEl" class="intent-card-toolbar" data-im="intent-card-toolbar" :style="toolbarStyle">
      <!--
        #9：这张意图没有完整落在视口里（标题被上缘裁掉 / 主体在屏外）时，
        先给一个「定位」入口，用既有的居中 + 平移把它带回可视区，再确认。
        工具栏本身已被夹进可视区，所以这个入口一定点得到。
      -->
      <button
        v-if="!activeFullyVisible"
        type="button"
        class="tb"
        data-im="intent-locate"
        title="把这张意图移到视野中央（只改视野，不改意图）"
        @click="locateActive"
      >定位</button>
      <button
        v-if="batch.enabled"
        type="button"
        class="tb primary"
        data-im="intent-batch-confirm"
        :disabled="!canAct || Boolean(busy) || props.factsStale"
        :aria-label="'同批确认已选 ' + batch.count + ' 条'"
        @click="confirmBatch"
      ><span class="tb-count" data-im="intent-batch-count">{{ batch.count }}</span>{{ busy === "batch" ? "提交中…" : "同批确认" }}</button>
      <button
        v-else
        type="button"
        class="tb primary"
        data-im="intent-confirm"
        :disabled="!activeItem.selectable || !canAct || Boolean(busy) || props.factsStale"
        @click="confirmOne(activeItem.view)"
      >{{ busy === activeItem.view.intent_id ? "提交中…" : "确认这条" }}</button>
    </div>

    <!--
      结果 / 异常提示统一放**左上角浮层**（板面顶部，不压输入区、也不会被下方浮出的聊天面板盖住）：
      确认成功时这里什么都不渲染（卡片状态即反馈）；失败 / 部分失败 / 已确认但没开始执行
      才出现，而且只有这一处。
    -->
    <div class="intent-results" data-im="intent-results">
      <p v-if="props.factsStale" class="stale" role="alert" data-im="intent-stale">
        {{ staleBanner }}
        <button class="btn" type="button" data-im="intent-stale-retry" @click="emit('refresh')">重试读取意图清单</button>
      </p>

      <p v-if="error" class="error" role="alert" data-im="intent-layer-error">{{ error }}</p>
      <p v-if="notice" class="notice" role="status" data-im="intent-layer-notice">{{ notice }}</p>

      <!--
        确认结果（**唯一一处**）：成功时整块不渲染；只有需要解释原因的结果才出现。
      -->
      <div v-if="summary" class="summary" data-im="intent-confirm-summary">
        <header class="summary-head">
          <p v-if="summaryTitle" class="row summary-title" data-im="intent-confirm-partial-title">{{ summaryTitle }}</p>
          <button
            class="summary-close"
            type="button"
            data-im="intent-confirm-dismiss"
            aria-label="关闭这次确认的结果说明"
            title="关闭结果说明（不影响已保存的确认）"
            @click="summary = null"
          >×</button>
        </header>
        <p v-if="partialView.succeeded.length" class="row ok" data-im="intent-confirm-succeeded">成功项：{{ labelsOf(partialView.succeeded) }}</p>
        <ul class="rows" data-im="intent-confirm-rows">
          <li v-for="row in summary.rows" :key="row.intentId" data-im="intent-confirm-row" :data-intent-id="row.intentId" :data-ok="row.ok ? 'true' : 'false'" :data-turn-id="row.turnId ?? ''" :data-completed="row.completed ? 'true' : 'false'">{{ labelOf(row.intentId) }} · {{ row.statusText }}<span v-if="row.reason"> · {{ row.reason }}</span></li>
        </ul>
        <p v-if="summary.startFailed" class="warn" data-im="intent-confirm-start-failed">本次没有开始执行：{{ startFailedText }}<span v-if="summary.startCode">（{{ summary.startCode }}）</span></p>
        <p v-if="summary.failedIds.length" class="warn" data-im="intent-confirm-partial">失败项：{{ labelsOf(summary.failedIds) }}</p>
        <button v-if="partialView.failed.length" class="btn" type="button" data-im="intent-confirm-retry-failed" :disabled="!retryFailedIds.length || !canAct || Boolean(busy) || props.factsStale" :title="retryFailedIds.length ? '只重试这些失败项的显式 id，不重复提交已成功的项' : '失败项状态已变化，不能按旧结果重试'" @click="retryFailedConfirm">{{ busy === "retry-failed" ? "重试中…" : "重试失败项（" + retryFailedIds.length + "）" }}</button>
        <p v-if="summary.startedUnknownIds.length" class="warn" data-im="intent-confirm-started-unknown">没有返回执行轮次：{{ labelsOf(summary.startedUnknownIds) }}（不能认为已经开始执行）</p>
      </div>
    </div>
    </div>
  </section>
</template>

<style scoped>
/*
  意图层 = 屏幕空间叠层（BoardCanvas 的 screen-overlay 插槽）：
  - 不随画布缩放 / 平移，所以工具栏、详情、结果、屏外标记全是恒定尺寸；
  - 卡片在 .intent-world 里，由本组件复制一份 translate+scale，保持板面坐标与缩放。
*/
/*
  #9 / #10：层级是**显式优先级**，不是随手抬 z-index：
  - 板面卡片 / 连线（board-surface 里，z 自动）；
  - 尺寸把手 / 连接点（.board-overlay，z 45）；
  - 意图**卡**子层（z 46）：在把手之上，但在卡片局部工具栏宿主（z 50）之下
    —— 卡片打开「更多 / 整理」菜单时，菜单不会被飘在上面的意图卡截走点击；
  - 意图**工具**子层（z 56）：当前意图的工具栏 / 详情 / 水滴 / 结果，必须高于
    卡片局部工具栏，选中的意图点「确认这条」不会被邻卡的复制 / 书签按钮抢走；
  - 对话窗口 / 审批等全局浮层（z 80+）仍在两层之上。
  根节点自身不建层叠上下文（z-index: auto），两个子层才带 z-index，所以上面的
  优先级真实生效；透明区域继续穿透（pointer-events: none，只有控件自己收回事件）。
*/
.intent-layer {
  position: absolute;
  inset: 0;
  overflow: hidden;
  pointer-events: none; /* 整层不挡板面；卡片与浮层自己收回事件 */
  font-family: var(--sans);
}
.intent-cards-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 46;
}
.intent-ui-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 56;
}
.intent-world {
  position: absolute;
  left: 0;
  top: 0;
  width: 0;
  height: 0;
  transform-origin: 0 0;
  pointer-events: none;
}

/* ---- 卡片（板面坐标，随缩放） ---- */
.virtual-intent {
  position: absolute;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-2);
  border: 1px dashed var(--link);
  border-radius: var(--r-lg);
  min-width: 220px;
  max-width: 320px;
  overflow-wrap: anywhere;
  word-break: break-word;
  white-space: normal;
  background: var(--bg-elevated);
  color: var(--text-primary);
  font-size: var(--fs-sm);
  cursor: grab;
  pointer-events: auto;
  user-select: none;
}
.virtual-intent.selected { border-style: solid; box-shadow: var(--shadow-1); }
.virtual-intent.checked { border-color: var(--accent); }
.virtual-intent.settled { border-color: var(--success); }
.virtual-intent.problem { border-color: var(--danger); }
.virtual-intent.waiting { border-color: var(--warning); }
.vi-head { display: flex; align-items: center; gap: var(--sp-1); flex-wrap: wrap; }
.vi-badge { font-size: var(--fs-xs); color: var(--on-accent); background: var(--link); border-radius: var(--r-pill); padding: 0 var(--sp-1); }
.vi-title { font-size: var(--fs-sm); color: var(--text-strong); }
.vi-status { font-size: var(--fs-xs); color: var(--text-secondary); border: 1px solid var(--border-subtle); border-radius: var(--r-lg); padding: 0 var(--sp-1); }
.vi-status.open { color: var(--link); }
.vi-status.waiting { color: var(--warning); }
.vi-status.active { color: var(--accent); }
.vi-status.settled { color: var(--success); }
.vi-status.problem { color: var(--danger); }
.vi-move { font-size: var(--fs-xs); color: var(--on-accent); background: var(--accent); border-radius: var(--r-pill); padding: 0 var(--sp-1); }
.vi-check { margin-left: auto; display: inline-flex; align-items: center; gap: 4px; font-size: var(--fs-sm); color: var(--text-secondary); cursor: pointer; }
.vi-check input { width: 14px; height: 14px; margin: 0; accent-color: var(--accent); cursor: pointer; }
.vi-block, .warn { margin: 0; color: var(--warning); font-size: var(--fs-sm); line-height: 1.65; }
.vi-note, .hint { margin: 0; color: var(--text-muted); font-size: var(--fs-sm); line-height: 1.65; }
.vi-meta { margin: 0; color: var(--text-muted); font-size: var(--fs-sm); }

/* ---- ① 新意图到达：整块板四边闪一次 ---- */
.intent-arrival-flash {
  position: absolute;
  inset: 0;
  pointer-events: none;
  box-shadow:
    inset 0 0 0 2px var(--accent),
    inset 0 0 22px 6px color-mix(in srgb, var(--accent) 34%, transparent),
    inset 0 0 60px 12px color-mix(in srgb, var(--accent) 12%, transparent);
  animation: intent-arrival-flash 660ms var(--ease-1) forwards;
}
@keyframes intent-arrival-flash {
  0% { opacity: 0; }
  16% { opacity: 1; }
  30% { opacity: .92; }
  62% { opacity: .55; }
  100% { opacity: 0; }
}

/* ---- ② 屏外水滴标记（尺寸恒定，不进缩放层） ---- */
.intent-arrow {
  position: absolute;
  width: 32px;
  height: 32px;
  margin: -16px 0 0 -16px;
  padding: 0;
  border: 0;
  background: none;
  cursor: pointer;
  pointer-events: auto;
  opacity: 0;
  animation: intent-arrow-in 300ms var(--ease-1) forwards;
}
.intent-arrow.big { width: 44px; height: 44px; margin: -22px 0 0 -22px; }
@keyframes intent-arrow-in {
  from { opacity: 0; transform: scale(.6); }
  to { opacity: 1; transform: scale(1); }
}
.intent-arrow svg { display: block; width: 100%; height: 100%; overflow: visible; }
.intent-arrow svg path { fill: var(--accent); }
.intent-arrow:hover svg path { fill: var(--accent-hover); }
.intent-arrow:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; border-radius: 50%; }

/* ---- ③ B2 卡片工具栏：内容定宽，只有一个主操作 ---- */
.intent-card-toolbar {
  position: absolute;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  pointer-events: auto;
  white-space: nowrap;
}
.tb {
  font: inherit;
  font-size: var(--fs-sm);
  line-height: 1;
  color: var(--text-secondary);
  background: none;
  border: 0;
  border-radius: var(--r-pill);
  padding: 7px 12px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.tb:hover { color: var(--text-strong); background: var(--bg-inset); }
.tb:disabled { opacity: .5; cursor: default; background: none; }
.tb.primary { color: var(--on-accent); background: var(--accent); }
.tb.primary:hover { background: var(--accent-hover); color: var(--on-accent); }
.tb-count {
  display: inline-grid;
  place-items: center;
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: var(--r-pill);
  background: var(--on-accent);
  color: var(--accent);
  font-size: var(--fs-xs);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

/* ---- 详情：信息分层（标题 / 目标 / 预期 / 范围 / 依据 / 授权 / 操作） ---- */
.detail {
  position: absolute;
  right: var(--sp-3);
  top: var(--sp-3);
  width: min(380px, 48%);
  max-height: 74%;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-lg);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-2);
  pointer-events: auto;
  overflow: hidden;
}
.d-head {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-3) var(--sp-2);
  border-bottom: 1px solid var(--border-subtle);
}
.d-head-main { display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.d-title {
  margin: 0;
  font-family: var(--serif);
  font-size: var(--fs-md);
  font-weight: 600;
  line-height: 1.35;
  color: var(--text-strong);
}
.d-meta { display: flex; align-items: center; gap: var(--sp-2); }
.d-ver { font-size: var(--fs-meta); color: var(--text-faint); }
.d-close {
  margin-left: auto;
  flex: none;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--r-sm);
  background: none;
  color: var(--text-muted);
  cursor: pointer;
}
.d-close svg { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.6; stroke-linecap: round; }
.d-close:hover { background: var(--bg-inset); color: var(--text-strong); }
.d-body {
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-3);
  overflow-y: auto;
  min-height: 0;
}
.d-section { display: flex; flex-direction: column; gap: 6px; }
.d-label {
  margin: 0;
  font-size: var(--fs-xs);
  font-weight: 600;
  letter-spacing: .04em;
  color: var(--text-muted);
}
.d-goal { margin: 0; font-size: var(--fs-base); line-height: 1.75; color: var(--text-primary); }
.d-text { margin: 0; font-size: var(--fs-sm); line-height: 1.75; color: var(--text-secondary); overflow-wrap: anywhere; }
.d-chips { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 6px; }
.d-chips li {
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--text-secondary);
  background: var(--bg-inset);
  border-radius: var(--r-pill);
  padding: 1px 10px;
}
.d-chips b { margin: 0 4px; color: var(--text-strong); font-variant-numeric: tabular-nums; }
.d-basis { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.d-basis li { display: flex; align-items: center; gap: var(--sp-2); min-width: 0; }
.d-role {
  flex: none;
  font-size: var(--fs-xs);
  line-height: 1.6;
  color: var(--accent);
  background: var(--accent-soft);
  border-radius: var(--r-xs);
  padding: 0 6px;
}
.d-basis-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--fs-sm);
  color: var(--text-primary);
}
.d-basis-ver { flex: none; font-size: var(--fs-meta); color: var(--text-faint); }
.d-auth {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--text-secondary);
}
.d-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--warning); flex: none; align-self: center; }
.d-auth.is-reconfirm .d-dot { background: var(--danger); }
.d-auth-state { color: var(--text-strong); }
.d-auth-detail { color: var(--text-muted); }
.d-warn { margin: 0; font-size: var(--fs-sm); line-height: 1.7; color: var(--warning); }
.d-foot {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-top: 1px solid var(--border-subtle);
}
.d-foot-actions { display: flex; align-items: center; gap: var(--sp-2); }
.d-btn {
  font: inherit;
  font-size: var(--fs-sm);
  line-height: 1;
  color: var(--text-secondary);
  background: none;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  padding: 6px 12px;
  cursor: pointer;
}
.d-btn:hover { color: var(--text-strong); border-color: var(--border-strong); }
.d-btn:disabled { opacity: .5; cursor: default; }
.d-btn.primary { color: var(--on-accent); background: var(--accent); border-color: var(--accent); }
.d-btn.primary:hover { background: var(--accent-hover); color: var(--on-accent); }
.d-link {
  margin-left: auto;
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--link);
  background: none;
  border: 0;
  padding: 4px 0;
  cursor: pointer;
}
.d-link:hover { color: var(--accent-hover); text-decoration: underline; text-underline-offset: 3px; }
.d-recovery {
  border-top: 1px dashed var(--border-subtle);
  padding: var(--sp-2) var(--sp-3);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.row { margin: 0; font-size: var(--fs-sm); line-height: 1.7; overflow-wrap: anywhere; color: var(--text-primary); }
.label { display: inline-block; margin-right: var(--sp-1); color: var(--text-muted); }
.tone-problem { color: var(--danger); }
.tone-waiting { color: var(--warning); }
/* ---- 结果 / 异常：左上角浮层（板面顶部，避开下方浮出的聊天面板与右侧详情） ---- */
.intent-results {
  position: absolute;
  left: var(--sp-2);
  top: var(--sp-2);
  width: min(520px, 48%);
  max-height: calc(100% - 2 * var(--sp-2));
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  pointer-events: none; /* 空白处继续交给板面；每条提示自己接收事件 */
}
.intent-results > * { pointer-events: auto; }
.stale {
  margin: 0; padding: var(--sp-1) var(--sp-2);
  border: 1px solid var(--warning); border-radius: var(--r-lg);
  background: var(--bg-elevated); color: var(--warning);
  font-size: var(--fs-xs); line-height: 1.6;
}
.stale .btn { margin-left: var(--sp-2); }
.notice, .error {
  margin: 0; padding: var(--sp-1) var(--sp-2);
  border-radius: var(--r-lg); font-size: var(--fs-xs);
}
.notice { color: var(--success); background: var(--success-soft); border: 1px solid var(--success-soft); }
.error { color: var(--danger); background: var(--danger-soft); border: 1px solid var(--border-danger); }
.summary {
  display: flex; flex-direction: column; gap: var(--sp-1);
  padding: var(--sp-2);
  border: 1px solid var(--border-subtle); border-radius: var(--r-lg);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}
.summary-head { display: flex; align-items: flex-start; gap: var(--sp-2); }
.summary-head .summary-title { flex: 1; min-width: 0; }
.summary-close {
  flex: none;
  width: 20px; height: 20px; margin: -2px -4px 0 0;
  display: grid; place-items: center;
  border: 0; border-radius: var(--r-sm);
  background: none; color: var(--text-muted);
  font: inherit; font-size: var(--fs-md); line-height: 1;
  cursor: pointer;
}
.summary-close:hover { color: var(--text-strong); background: var(--bg-inset); }
.summary-close:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.summary-title { font-size: var(--fs-sm); color: var(--text-strong); }
.rows { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 2px; }
.rows li { font-size: var(--fs-xs); color: var(--text-secondary); }
.btn {
  font: inherit; font-size: var(--fs-xs); color: var(--text-secondary);
  background: none; border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill); padding: 2px var(--sp-2);
  cursor: pointer; pointer-events: auto;
}
.btn:hover { color: var(--text-strong); border-color: var(--border-strong); }
.btn:disabled { opacity: .5; cursor: default; }
.btn.primary { color: var(--on-accent); background: var(--accent); border-color: var(--accent); }
.btn.primary:hover { background: var(--accent-hover); color: var(--on-accent); }
.btn.quiet { border-color: transparent; }
.mono { font-family: var(--mono); }
</style>