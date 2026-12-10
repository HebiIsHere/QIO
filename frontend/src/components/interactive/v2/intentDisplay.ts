/**
 * Phase 3-A：虚拟意图层的**纯逻辑**（显示位置 / 显式 ids / 确认结果 / 能力迁移）。
 *
 * 契约：docs/interactive-page-v2-contract.md §6.1 / §6.2 / §3（Phase 1-D 审计结论）。
 *
 * 边界：
 * - 不发请求、不读 store、不碰 DOM；只做「真实字段 → 可判定的结果」映射；
 * - 状态只映射服务端真实状态；**绝不说成「已完成」**，除非服务端真的返回 completed；
 * - needs_update / 未知状态 / 已开始的意图**不能确认**（不冒充可确认）；
 * - 确认结果逐项给出显式 intent_id；服务端没返回的项按「未返回结果」如实标注，不猜成功；
 * - 只有响应里真的带 turn_id / turnId 才显示执行轮次；没有就说「没有返回执行轮次」，不假装已开始。
 */
import {
  BATCH_CONFIRM_MIN,
  canRecover,
  dependencyText,
  isConfirmable,
  operationsSummaryText,
  scopeSummary,
  statusLabel,
  statusTone,
  type ConfirmItemResult,
  type ConfirmResponse,
  type IntentView,
  type RecoveryPreviewView,
  type RecoveryResultView,
  type StatusTone,
} from "../../../interactive/intentWorkbench";

// --- 显示位置（契约 §6.1：display 按 intent_id 绑定，与目标/授权版本分开） -----

export interface IntentDisplayPoint {
  x: number;
  y: number;
}

/** IntentView 的 Phase 3 追加字段（后端 D 并行；前端先做兼容读取，缺省好过猜）。 */
export type IntentViewWithDisplay = IntentView & {
  /** 稳定 intent_id 绑定的显示位置；旧数据缺省 null */
  display?: { x?: unknown; y?: unknown } | null;
  /** 契约 §6.2：确认/恢复响应给真实执行轮次（snake_case 与 camelCase 都兼容读取） */
  turn_id?: string | null;
  turnId?: string | null;
  /**
   * P2：QIO 给的**落点锚点**（相对哪张材料卡、哪一侧）。
   * 有它时前端把意图卡放在那张卡旁边；用户拖过之后 display 变成 {x,y}，锚点失效（以拖为准）。
   */
  anchor?: { card_id?: unknown; side?: unknown; gap?: unknown } | null;
};

export type IntentAnchorSide = "right" | "left" | "below" | "above";

export interface IntentAnchorFacts {
  card_id: string;
  side: IntentAnchorSide;
  gap: number;
}

/** 读取 QIO 的锚点：只认合法卡 id 与四个方向；缺的方向按 right，间距缺省 24。 */
export function readIntentAnchor(view: IntentViewWithDisplay | null | undefined): IntentAnchorFacts | null {
  const raw = view?.anchor;
  if (!raw || typeof raw !== "object") return null;
  const cardId = typeof raw.card_id === "string" ? raw.card_id.trim() : "";
  if (!cardId) return null;
  const sideRaw = typeof raw.side === "string" ? raw.side : "";
  const side: IntentAnchorSide = ["right", "left", "below", "above"].includes(sideRaw)
    ? (sideRaw as IntentAnchorSide)
    : "right";
  const gap = Math.max(0, finiteNumber(raw.gap) ?? 24);
  return { card_id: cardId, side, gap };
}

/** 虚拟卡默认尺寸（板面坐标；只用于命中与拖动边界，不是材料卡尺寸）。 */
export const DEFAULT_INTENT_CARD_SIZE = { w: 260, h: 150 } as const;
/** 没有持久化 display 时的确定性落位（同一列表顺序永远同一位置，不随机）。 */
export const DEFAULT_INTENT_DISPLAY_ORIGIN = { x: 80, y: 80 } as const;
export const DEFAULT_INTENT_DISPLAY_STEP = { x: 300, y: 200 } as const;
export const DEFAULT_INTENT_DISPLAY_COLUMNS = 3;

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** 读取持久化的 display：宽高都必须有限，旧数据 / 坏数据一律 null（不猜、不补 0）。 */
export function readIntentDisplay(view: IntentViewWithDisplay | null | undefined): IntentDisplayPoint | null {
  const display = view?.display;
  if (!display || typeof display !== "object") return null;
  const x = finiteNumber(display.x);
  const y = finiteNumber(display.y);
  if (x === null || y === null) return null;
  return { x, y };
}

/** 后端还没持久化时的确定性落位：按列表顺序排成网格（同一输入永远同一位置）。 */
export function fallbackIntentDisplay(
  index: number,
  origin: IntentDisplayPoint = DEFAULT_INTENT_DISPLAY_ORIGIN,
  step: IntentDisplayPoint = DEFAULT_INTENT_DISPLAY_STEP,
  columns = DEFAULT_INTENT_DISPLAY_COLUMNS,
): IntentDisplayPoint {
  const safeIndex = Number.isFinite(index) && index >= 0 ? Math.floor(index) : 0;
  const safeColumns = Math.max(1, Math.floor(columns) || 1);
  return {
    x: origin.x + (safeIndex % safeColumns) * step.x,
    y: origin.y + Math.floor(safeIndex / safeColumns) * step.y,
  };
}

/** 一张意图这一帧画在哪：优先持久化 display（或外部覆盖），否则确定性落位。 */
export function resolveIntentDisplay(
  view: IntentViewWithDisplay,
  index: number,
  overrides?: Record<string, IntentDisplayPoint> | null,
): { point: IntentDisplayPoint; persisted: boolean } {
  const override = overrides?.[view.intent_id];
  if (override && Number.isFinite(override.x) && Number.isFinite(override.y)) {
    return { point: { x: override.x, y: override.y }, persisted: true };
  }
  const stored = readIntentDisplay(view);
  if (stored) return { point: stored, persisted: true };
  return { point: fallbackIntentDisplay(index), persisted: false };
}

/** 全量显示位置映射（layer 渲染用；同一 intent_id 只出现一次）。 */
export function intentDisplayMap(
  views: readonly IntentViewWithDisplay[],
  overrides?: Record<string, IntentDisplayPoint> | null,
): Record<string, IntentDisplayPoint> {
  const map: Record<string, IntentDisplayPoint> = {};
  const seen = new Set<string>();
  for (const [index, view] of (views ?? []).entries()) {
    const id = view?.intent_id;
    if (!id || seen.has(id)) continue;
    seen.add(id);
    map[id] = resolveIntentDisplay(view, index, overrides).point;
  }
  return map;
}

/**
 * 意图卡落点解析：在**实时板面**上把 QIO 给的坐标挪到一个不压任何已有矩形的位置。
 *
 * 为什么不在后端做：QIO 给的是"打算放哪"，它是提前算的；用户可能正在拖卡片，
 * 或者同一轮里还有别的意图——真正保证不重叠只能发生在放置那一刻，以实时几何为准。
 * 这里只做纯函数：输入首选点 + 已占用矩形，输出最近的空位（24px 步长向外找）。
 *
 * @param preferred QIO 给的首选点（板面坐标）
 * @param cardSize 意图卡尺寸
 * @param bounds   板面范围（w/h）
 * @param occupied 已占用的矩形（板面卡片 + 已解析过的意图卡，板面坐标）
 */
export function placeIntentDisplayAvoidingOverlap(
  preferred: IntentDisplayPoint,
  cardSize: { w: number; h: number } = DEFAULT_INTENT_CARD_SIZE,
  bounds: IntentDisplayBounds = { w: 0, h: 0 },
  occupied: ReadonlyArray<{ x: number; y: number; w: number; h: number }> = [],
  step = 24,
  rings = 24,
  fallbackBounds: IntentDisplayBounds | null = null,
): IntentDisplayPoint {
  const base = clampIntentDisplay(preferred, bounds, cardSize);
  const w = Math.max(1, finiteNumber(cardSize?.w) ?? DEFAULT_INTENT_CARD_SIZE.w);
  const h = Math.max(1, finiteNumber(cardSize?.h) ?? DEFAULT_INTENT_CARD_SIZE.h);
  const gap = Math.max(0, finiteNumber(step) ?? 24);
  const maxRings = Math.max(0, Math.floor(finiteNumber(rings) ?? 24));

  const hits = (x: number, y: number): boolean =>
    occupied.some((other) => {
      const ox = finiteNumber(other?.x) ?? 0;
      const oy = finiteNumber(other?.y) ?? 0;
      const ow = Math.max(0, finiteNumber(other?.w) ?? 0);
      const oh = Math.max(0, finiteNumber(other?.h) ?? 0);
      return x < ox + ow && x + w > ox && y < oy + oh && y + h > oy;
    });

  if (!hits(base.x, base.y)) return base;

  /* 由内向外找：每圈看一个十字（右/左/下/上），先近后远，夹进板面范围后再判一次重叠。 */
  const search = (searchBounds: IntentDisplayBounds, start: IntentDisplayPoint): IntentDisplayPoint | null => {
    for (let ring = 1; ring <= maxRings; ring += 1) {
      const d = ring * gap;
      const candidates: Array<{ x: number; y: number }> = [
        { x: start.x + d, y: start.y },
        { x: start.x - d, y: start.y },
        { x: start.x, y: start.y + d },
        { x: start.x, y: start.y - d },
        { x: start.x + d, y: start.y + d },
        { x: start.x - d, y: start.y + d },
        { x: start.x + d, y: start.y - d },
        { x: start.x - d, y: start.y - d },
      ];
      for (const candidate of candidates) {
        const spot = clampIntentDisplay(candidate, searchBounds, cardSize);
        if (!hits(spot.x, spot.y)) return spot;
      }
    }
    return null;
  };

  const inBounds = search(bounds, base);
  if (inBounds) return inBounds;

  /**
   * 可用区里真的放不下（例如对话窗口拉得很高、这块区域比卡还矮）：
   * 退回**整块板面**再找一次 —— 宁可让卡被面板盖住一部分，也不让两张卡叠成一张
   * （重叠 = 两张都读不出来，被盖住至少收面板就能看见）。仍是找不到才回到首选点。
   */
  if (fallbackBounds) {
    const fallbackW = Math.max(0, finiteNumber(fallbackBounds?.w) ?? 0);
    const fallbackH = Math.max(0, finiteNumber(fallbackBounds?.h) ?? 0);
    if (fallbackW > 0 && fallbackH > 0) {
      const wideBase = clampIntentDisplay(preferred, fallbackBounds, cardSize);
      if (!hits(wideBase.x, wideBase.y)) return wideBase;
      const wide = search(fallbackBounds, wideBase);
      if (wide) return wide;
    }
  }
  return base;
}

/** 一张待落位的意图卡（IntentLayer 渲染用的最小输入）。 */
export interface IntentPlacementInput {
  id: string;
  /** 首选点：QIO 给的 / 持久化的 / 拖动中的（板面坐标）。 */
  point: IntentDisplayPoint;
  /**
   * 用户正在拖动这张卡：位置由手决定，不被算法挪开，反过来作为别张卡的障碍。
   * 手比算法优先——拖到哪就画到哪，只有别的卡要让开。
   */
  pinned?: boolean;
}

export interface IntentPlacementRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** 意图卡这一帧的真实落点表（intent_id → 板面坐标）。 */
export function placeIntentDisplaysAvoidingOverlap(
  items: readonly IntentPlacementInput[],
  cardSize: { w: number; h: number } = DEFAULT_INTENT_CARD_SIZE,
  bounds: IntentDisplayBounds = { w: 0, h: 0 },
  obstacles: readonly IntentPlacementRect[] = [],
  step = 24,
  rings = 40,
  fallbackBounds: IntentDisplayBounds | null = null,
): Record<string, IntentDisplayPoint> {
  const size = {
    w: Math.max(1, finiteNumber(cardSize?.w) ?? DEFAULT_INTENT_CARD_SIZE.w),
    h: Math.max(1, finiteNumber(cardSize?.h) ?? DEFAULT_INTENT_CARD_SIZE.h),
  };
  /** 已被占住的地方：板面卡片（障碍）+ 本层已经落位的意图卡。 */
  const occupied: IntentPlacementRect[] = [];
  for (const other of obstacles ?? []) {
    const x = finiteNumber(other?.x);
    const y = finiteNumber(other?.y);
    const w = Math.max(0, finiteNumber(other?.w) ?? 0);
    const h = Math.max(0, finiteNumber(other?.h) ?? 0);
    if (x === null || y === null || w <= 0 || h <= 0) continue;
    occupied.push({ x, y, w, h });
  }

  const unique: IntentPlacementInput[] = [];
  const seen = new Set<string>();
  for (const item of items ?? []) {
    if (!item || typeof item.id !== "string" || !item.id) continue;
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    unique.push(item);
  }

  /**
   * 量不到可用区域（jsdom / 还没挂载 / 首帧宽度为 0）时**不做任何挪动**：
   * 没有几何就谈不上「最近空位」，硬夹只会把卡片全压到原点。
   * 这正是接线前的老行为 —— 有几何才解析。
   */
  const boundsW = Math.max(0, finiteNumber(bounds?.w) ?? 0);
  const boundsH = Math.max(0, finiteNumber(bounds?.h) ?? 0);
  const boundsUsable = boundsW > 0 && boundsH > 0;

  const out: Record<string, IntentDisplayPoint> = {};
  const put = (item: IntentPlacementInput, avoid: boolean): void => {
    const spot = !boundsUsable
      ? {
          x: Math.round(finiteNumber(item.point?.x) ?? 0),
          y: Math.round(finiteNumber(item.point?.y) ?? 0),
        }
      : avoid
        ? placeIntentDisplayAvoidingOverlap(item.point, size, bounds, occupied, step, rings, fallbackBounds)
        : clampIntentDisplay(item.point, bounds, size);
    out[item.id] = spot;
    occupied.push({ x: spot.x, y: spot.y, w: size.w, h: size.h });
  };
  // 第一轮：拖动中的卡先行落位（手决定位置，别的卡绕开它）
  for (const item of unique) if (item.pinned) put(item, false);
  // 第二轮：其余按输入顺序解析，先到先占，后到的挪到最近空位
  for (const item of unique) if (!item.pinned) put(item, true);
  return out;
}

/**
 * 意图卡允许落下的矩形（板面坐标）：`x` / `y` 可省略（= 从板面原点算），
 * `w` / `h` 是这块区域的尺寸。传「可用区域」时卡片就不会跑到对话窗口下面。
 */
export interface IntentDisplayBounds {
  x?: number;
  y?: number;
  w: number;
  h: number;
}

/** 拖动后钳进板面范围：不把虚拟卡拖到看不见的地方，也不产生 NaN。 */
export function clampIntentDisplay(
  point: IntentDisplayPoint,
  bounds: IntentDisplayBounds,
  cardSize: { w: number; h: number } = DEFAULT_INTENT_CARD_SIZE,
): IntentDisplayPoint {
  const left = finiteNumber(bounds?.x) ?? 0;
  const top = finiteNumber(bounds?.y) ?? 0;
  const width = Math.max(0, finiteNumber(bounds?.w) ?? 0);
  const height = Math.max(0, finiteNumber(bounds?.h) ?? 0);
  const cardW = Math.max(1, finiteNumber(cardSize?.w) ?? DEFAULT_INTENT_CARD_SIZE.w);
  const cardH = Math.max(1, finiteNumber(cardSize?.h) ?? DEFAULT_INTENT_CARD_SIZE.h);
  const x = finiteNumber(point?.x) ?? left;
  const y = finiteNumber(point?.y) ?? top;
  // 区域比卡还小时，右下界不能小于左上界（否则会被夹成负值 / 越界）
  const maxX = Math.max(left, left + width - cardW);
  const maxY = Math.max(top, top + height - cardH);
  return {
    x: Math.round(Math.max(left, Math.min(maxX, x))),
    y: Math.round(Math.max(top, Math.min(maxY, y))),
  };
}

/** 拖动中的显示位置：起点 + 屏幕位移 / 画布缩放，再钳进板面范围。 */
export function dragIntentDisplay(
  start: IntentDisplayPoint,
  screenDelta: { dx: number; dy: number },
  options: {
    bounds: IntentDisplayBounds;
    scale?: number;
    cardSize?: { w: number; h: number };
  },
): IntentDisplayPoint {
  const scaleRaw = finiteNumber(options?.scale) ?? 1;
  const scale = scaleRaw > 0 ? scaleRaw : 1;
  const dx = (finiteNumber(screenDelta?.dx) ?? 0) / scale;
  const dy = (finiteNumber(screenDelta?.dy) ?? 0) / scale;
  return clampIntentDisplay(
    { x: (finiteNumber(start?.x) ?? 0) + dx, y: (finiteNumber(start?.y) ?? 0) + dy },
    options?.bounds ?? { w: 0, h: 0 },
    options?.cardSize,
  );
}

export function displayEquals(a: IntentDisplayPoint | null, b: IntentDisplayPoint | null, epsilon = 0.5): boolean {
  if (!a || !b) return a === b;
  return Math.abs(a.x - b.x) <= epsilon && Math.abs(a.y - b.y) <= epsilon;
}

// --- 可确认性（needs_update / 未知状态 / 已开始都不能确认） ---------------------

export type ConfirmBlockReason =
  | "needs_update"
  | "not_proposed"
  | "unknown_status"
  | "already_started"
  | "missing_id"
  | null;

/** needs_update 是旧链「需要更新预览」的状态；新链视图也可能经 raw_legacy_status 带出来。 */
export function isNeedsUpdate(view: IntentView | null | undefined): boolean {
  if (!view) return false;
  const status = String(view.status ?? "");
  const legacy = String((view as { raw_legacy_status?: string }).raw_legacy_status ?? "");
  return status === "needs_update" || legacy === "needs_update";
}

/**
 * 为什么这一条不能确认（返回 null = 可以确认）。
 * 只有 proposed / awaiting_confirmation 可以确认；needs_update 必须先更新预览。
 */
export function confirmBlockReason(view: IntentView | null | undefined): ConfirmBlockReason {
  if (!view || typeof view.status !== "string") return "missing_id";
  if (!view.intent_id) return "missing_id";
  if (isNeedsUpdate(view)) return "needs_update";
  if (isConfirmable(view)) return null;
  if (view.status === "approved" || view.status === "running" || view.status === "paused") {
    return "already_started";
  }
  if (["completed", "partially_completed", "failed", "cancelled", "rejected"].includes(view.status)) {
    return "not_proposed";
  }
  return "unknown_status";
}

export function confirmBlockText(view: IntentView | null | undefined): string {
  switch (confirmBlockReason(view)) {
    case "needs_update":
      return "需要更新：这条意图的预览已过期，必须先重新理解 / 更新预览才能确认（不能当作可确认）。";
    case "already_started":
      return "已经开始过：不能重复确认（同一意图同一时刻只有一个有效执行）。";
    case "not_proposed":
      return "这条意图已经结束或已拒绝：不能再次确认。";
    case "unknown_status":
      return "状态未知：不能确认（不做猜测）。";
    case "missing_id":
      return "缺少意图身份：不能确认。";
    default:
      return "";
  }
}

/** 可选择的意图 ids：只含真正可确认的（explicit ids，顺序稳定）。 */
export function selectableIntentIds(views: readonly IntentView[]): string[] {
  return (views ?? []).filter((view) => view && view.intent_id && confirmBlockReason(view) === null).map((view) => view.intent_id);
}

/** 已选 ids 里真正能提交的（显式 ids ∩ 可确认；去重、保序、忽略未知 id）。 */
export function selectedConfirmIds(
  views: readonly IntentView[],
  selectedIds: readonly string[],
): string[] {
  const eligible = new Set(selectableIntentIds(views));
  const out: string[] = [];
  for (const id of selectedIds ?? []) {
    if (typeof id !== "string" || !id || !eligible.has(id) || out.includes(id)) continue;
    out.push(id);
  }
  return out;
}

export interface BatchConfirmState {
  ids: string[];
  count: number;
  enabled: boolean;
  hint: string;
}

/** 同批确认：至少两条（BATCH_CONFIRM_MIN，与后端同口径）；单条必须走单项确认。 */
export function batchConfirmState(
  views: readonly IntentView[],
  selectedIds: readonly string[],
): BatchConfirmState {
  const ids = selectedConfirmIds(views, selectedIds);
  const count = ids.length;
  const enabled = count >= BATCH_CONFIRM_MIN;
  let hint: string;
  if (count <= 0) {
    hint = "同批确认至少选择 " + BATCH_CONFIRM_MIN + " 条；只处理一条时请用单项确认。";
  } else if (!enabled) {
    hint =
      "已选 " + count + " 条：同批批量确认至少 " + BATCH_CONFIRM_MIN +
      " 条；单条请用该项自己的「确认」，这里不会提交。";
  } else {
    hint = "已选 " + count + " 条：可同批确认（依赖 / 冲突 / 授权仍由服务端逐项校验）。";
  }
  return { ids, count, enabled, hint };
}

// --- #27 授权状态：首次未授权（待确认）vs 原授权确实失效（需重新确认）+ 真实变更 ---

export type AuthorizationStateKind = "ok" | "pending" | "reconfirm";

export interface AuthorizationNotice {
  state: AuthorizationStateKind;
  /** 卡片 / 详情上的状态标签：待确认 / 需重新确认（ok 时为空串） */
  label: string;
  /** 一句人话（含真实变更；拿不到变更时如实说明，不编造） */
  reason: string;
  /** 逐条真实变更（服务端事实；空数组 = 服务端没给变更明细） */
  changes: string[];
}

function asRecordOrNull(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function scopeCounts(scope: unknown): Record<string, number> {
  const record = asRecordOrNull(scope);
  if (!record) return {};
  const count = (value: unknown): number => (Array.isArray(value) ? value.length : 0);
  return {
    读取: count(record.read_card_ids),
    修改: count(record.write_card_ids),
    组: count(record.group_ids),
    动作: count(record.allowed_actions),
  };
}

function scopeDiffText(before: unknown, after: unknown): string {
  const left = scopeCounts(before);
  const right = scopeCounts(after);
  const parts: string[] = [];
  for (const key of ["读取", "修改", "组", "动作"]) {
    const from = left[key] ?? 0;
    const to = right[key] ?? 0;
    if (from !== to) parts.push(key + " " + from + " → " + to);
  }
  return parts.join("；");
}

/** 读取服务端给的授权变更明细：只认字符串 / {text|label|field,from,to}，不认识的不猜。 */
function readAuthorizationChanges(view: IntentViewWithDisplay): string[] {
  const raw = (view as { authorization_changes?: unknown }).authorization_changes;
  if (!Array.isArray(raw)) return [];
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item === "string" && item.trim()) {
      out.push(item.trim());
      continue;
    }
    const record = asRecordOrNull(item);
    if (!record) continue;
    const direct = record.text ?? record.label ?? record.message;
    if (typeof direct === "string" && direct.trim()) {
      out.push(direct.trim());
      continue;
    }
    const field = typeof record.field === "string" ? record.field : "";
    if (field) {
      const from = record.from === undefined ? "未记录" : String(record.from);
      const to = record.to === undefined ? "未记录" : String(record.to);
      out.push(field + "：" + from + " → " + to);
    }
  }
  return out;
}

/**
 * #27：授权的真实状态。
 *
 * - authorization_valid !== false → ok（不显示授权提示）；
 * - 首次未授权（proposed / 没有任何授权快照）→ pending「待确认」；
 * - 原授权确实失效（服务端 authorization_invalidated=true，或曾进入过执行状态、
 *   只剩版本不符的旧快照）→ reconfirm「需重新确认」，并带上真实变更；
 * - 不能证明「曾经授权过」时按 pending 处理 —— 只说事实，不夸大。
 */
export function authorizationNotice(view: IntentViewWithDisplay | null | undefined): AuthorizationNotice {
  const ok: AuthorizationNotice = { state: "ok", label: "", reason: "", changes: [] };
  if (!view || view.authorization_valid !== false) return ok;
  const status = String(view.status ?? "");
  const authorization = asRecordOrNull(view.authorization);
  const snapshotVersion = authorization ? Number(authorization.version) : Number.NaN;
  const versionMismatch =
    Boolean(authorization) &&
    Number.isFinite(snapshotVersion) &&
    Number.isFinite(Number(view.version)) &&
    snapshotVersion !== Number(view.version);
  const invalidatedFlag = (view as { authorization_invalidated?: unknown }).authorization_invalidated === true;
  const everExecuted = ["approved", "running", "paused", "partially_completed", "failed"].includes(status);
  const reconfirm = invalidatedFlag || everExecuted || versionMismatch;
  const changes = readAuthorizationChanges(view);
  if (!reconfirm) {
    return {
      state: "pending",
      label: "待确认",
      reason: "还没有确认过这次操作（首次未授权）：确认后才会执行，现在不会自动开始。",
      changes: [],
    };
  }
  const derived: string[] = [];
  if (versionMismatch) derived.push("授权版本 v" + snapshotVersion + " → 当前 v" + Number(view.version));
  // 没有授权快照就没有可比较的「变更」：绝不拿空值拼一段看起来像事实的差异
  if (authorization) {
    const diff = scopeDiffText(authorization.scope, view.scope);
    if (diff) derived.push("范围：" + diff);
  }
  const merged = changes.length ? changes : derived;
  const reason = merged.length
    ? "旧授权已失效（需重新确认）：" + merged.join("；") + "。"
    : "旧授权已失效（需重新确认）：服务端未返回具体变更，不能猜测，请按当前目标与范围重新确认。";
  return { state: "reconfirm", label: "需重新确认", reason, changes: merged };
}

// --- #14 / 文案 10/14：已确认的意图显示实际进度；部分完成分开列成功 / 失败项 ----------

/** 确认过的意图当前的真实进度（只来自 operations_summary；没有事实就不显示）。 */
export function intentProgressText(view: IntentViewWithDisplay | null | undefined): string {
  if (!view) return "";
  if (!["approved", "running", "paused", "partially_completed", "failed"].includes(String(view.status ?? ""))) return "";
  const summary = view.operations_summary;
  if (!summary) return "";
  const applied = Number(summary.applied ?? 0) || 0;
  const running = Number(summary.running ?? 0) || 0;
  const pending = Number(summary.pending ?? 0) || 0;
  const failed = Number(summary.failed ?? 0) || 0;
  const conflict = Number(summary.conflict ?? 0) || 0;
  const total = applied + running + pending + failed + conflict;
  if (total <= 0) return "进度：尚未开始操作（0 项）";
  const parts = ["进度：已完成 " + applied + " / 共 " + total + " 项"];
  if (running) parts.push("执行中 " + running);
  if (failed) parts.push("失败 " + failed);
  if (pending) parts.push("未开始 " + pending);
  return parts.join(" · ");
}

/**
 * #14：卡片上的拦截说明只在「这条意图当前状态确实需要用户知道原因」时出现。
 * 已开始 / 已结束的重复确认原因**不常态显示** —— 只有真的点了确认被拦住时才在错误行说明。
 */
export function cardBlockText(view: IntentViewWithDisplay | null | undefined): string {
  const reason = confirmBlockReason(view);
  if (reason === "needs_update" || reason === "unknown_status" || reason === "missing_id") {
    return confirmBlockText(view);
  }
  return "";
}

export interface PartialConfirmView {
  /** 真正的「部分完成」：既有成功项，也有失败项 */
  partial: boolean;
  /** 全部失败（没有成功项） */
  allFailed: boolean;
  title: string;
  succeeded: string[];
  failed: string[];
  retryable: string[];
}

/** #文案 10：部分完成 = 标题 + 成功项 + 失败项 + 重试入口（重试交给调用方按显式 id 执行）。 */
export function partialConfirmView(summary: ConfirmSummary | null | undefined): PartialConfirmView {
  const empty: PartialConfirmView = { partial: false, allFailed: false, title: "", succeeded: [], failed: [], retryable: [] };
  if (!summary) return empty;
  const succeeded = [...(summary.succeededIds ?? [])];
  const failed = [...(summary.failedIds ?? [])];
  if (!failed.length) return { ...empty, succeeded };
  if (!succeeded.length) {
    return { partial: false, allFailed: true, title: "确认未完成", succeeded, failed, retryable: failed };
  }
  return { partial: true, allFailed: false, title: "部分完成", succeeded, failed, retryable: failed };
}

// --- 确认结果：显式 ids / 部分失败分别可见 / 真实 turnId ----------------------

export type ConfirmItemWithTurn = ConfirmItemResult & {
  turn_id?: string | null;
  turnId?: string | null;
};
export type ConfirmResponseWithTurn = Omit<ConfirmResponse, "results"> & {
  results?: ConfirmItemWithTurn[];
  turn_id?: string | null;
  turnId?: string | null;
  resume?: boolean;
  /**
   * A 的修复：确认已保存但续作 Turn 没起来时的真实原因。
   * 后端可能放在 turnStart（{code, reason}）/ startError / 顶层 reason。
   */
  turnStart?: {
    code?: string | null;
    reason?: string | null;
  } | null;
  startCode?: string | null;
  reason?: string | null;
};

/** 读取真实执行轮次：逐项优先，其次响应级；没有就 null（绝不编造）。 */
export function readTurnId(source: ConfirmItemWithTurn | ConfirmResponseWithTurn | null | undefined): string | null {
  if (!source || typeof source !== "object") return null;
  const record = source as Record<string, unknown>;
  for (const key of ["turn_id", "turnId"]) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return null;
}

export interface ConfirmRowView {
  intentId: string;
  /** 服务端是否给了这一项（没给 = 未返回结果，不是成功） */
  returned: boolean;
  ok: boolean;
  status: string;
  statusText: string;
  statusTone: StatusTone;
  reason: string;
  /** 真实执行轮次（只有响应里真的有值） */
  turnId: string | null;
  /** 只有服务端状态 completed 才算完成 */
  completed: boolean;
  /** ok 且没有 turnId、也没有 completed：不能声称「已开始」 */
  startedUnknown: boolean;
}

export interface ConfirmSummary {
  batch: boolean;
  rows: ConfirmRowView[];
  succeededIds: string[];
  failedIds: string[];
  completedIds: string[];
  /** ok 但没有执行轮次的 id：界面必须说明「不知道有没有开始」 */
  startedUnknownIds: string[];
  turnIds: Record<string, string>;
  /** 服务端响应级 turn_id（有些实现放在顶层） */
  responseTurnId: string | null;
  resume: boolean;
  /** 确认已保存，但后端明确说本次**没有开始执行**（started===false）。 */
  startFailed: boolean;
  /** 没开始执行的原因码（如 topic_unresolved；没有就空串） */
  startCode: string;
  /** 没开始执行的真实原因（给人看；没有就空串） */
  startError: string;
  /** 可直接展示的一句人话（绝不说成已完成） */
  notice: string;
}

/**
 * 把确认响应摊成逐项结果：**显式 ids** 是唯一的行来源。
 * 服务端没返回的 id 记为「未返回结果」，不按成功处理；部分失败逐项可见。
 */
export function summarizeConfirm(
  response: ConfirmResponseWithTurn | null | undefined,
  requestedIds: readonly string[],
  options: { batch?: boolean } = {},
): ConfirmSummary {
  const requested = [...new Set((requestedIds ?? []).filter((id): id is string => typeof id === "string" && id.length > 0))];
  const items = Array.isArray(response?.results) ? response!.results! : [];
  const byId = new Map<string, ConfirmItemWithTurn>();
  for (const item of items) {
    if (!item || typeof item.intent_id !== "string" || !item.intent_id) continue;
    if (!byId.has(item.intent_id)) byId.set(item.intent_id, item);
  }
  const responseTurnId = readTurnId(response);
  const batch = options.batch ?? Boolean(response?.batch);
  /**
   * A 的修复：确认"已保存但没开始执行"时后端给的真实原因。
   * 读取顺序（后端契约）：turnStart.reason → startError → 顶层 reason；
   * 原因码：turnStart.code → startCode。**只有 started===false 才当失败**，
   * started 缺省 / true 都不伪造失败。
   */
  const turnStart =
    response?.turnStart && typeof response.turnStart === "object" ? response.turnStart : null;
  const startFailed = response?.started === false;
  const startCode = String(turnStart?.code ?? response?.startCode ?? "").trim();
  const startError = startFailed
    ? String(turnStart?.reason ?? response?.startError ?? response?.reason ?? "").trim()
    : "";

  const rows: ConfirmRowView[] = requested.map((intentId) => {
    const item = byId.get(intentId);
    if (!item) {
      return {
        intentId,
        returned: false,
        ok: false,
        status: "",
        statusText: "状态未知",
        statusTone: "open",
        reason: "服务端没有返回这一项的结果：状态以意图列表为准，不按成功处理。",
        turnId: null,
        completed: false,
        startedUnknown: false,
      };
    }
    const status = String(item.status ?? "");
    const completed = status === "completed";
    const ok = item.ok === true;
    const turnId = readTurnId(item) ?? responseTurnId;
    return {
      intentId,
      returned: true,
      ok,
      status,
      statusText: statusLabel(status),
      statusTone: statusTone(status),
      reason: String(item.reason ?? "").trim(),
      turnId,
      completed,
      startedUnknown: ok && !turnId && !completed,
    };
  });

  const succeededIds = rows.filter((row) => row.returned && row.ok).map((row) => row.intentId);
  const failedIds = rows.filter((row) => !row.returned || !row.ok).map((row) => row.intentId);
  const completedIds = rows.filter((row) => row.completed).map((row) => row.intentId);
  // 已知没开始（started=false）时由下面的明确原因收口，不再叠一句"没有返回执行轮次"
  const startedUnknownIds = startFailed
    ? []
    : rows.filter((row) => row.startedUnknown).map((row) => row.intentId);
  const turnIds: Record<string, string> = {};
  for (const row of rows) if (row.turnId) turnIds[row.intentId] = row.turnId;

  const parts: string[] = [];
  parts.push(batch ? "同批确认结果：" : "确认结果：");
  if (!items.length) parts.push("服务端没有返回逐项结果，状态以意图列表为准。");
  else {
    parts.push(
      rows
        .map((row) => {
          const status = row.returned ? row.statusText : "未返回结果";
          const reason = row.reason ? "（" + row.reason + "）" : "";
          const turn = row.turnId ? " · 执行轮次 " + row.turnId : "";
          return row.intentId + "：" + status + reason + turn;
        })
        .join("；") + "。",
    );
  }
  if (failedIds.length) {
    // 重试入口就在结果面板里；这句话只说「哪些没成功」，不再教用户点哪里。
    parts.push("部分失败：" + failedIds.join("、") + " 没有确认成功。");
  }
  if (startedUnknownIds.length) {
    parts.push(
      "已确认但没有执行轮次：" + startedUnknownIds.join("、") +
        " —— 不能认为已经开始执行（服务端没有返回 turn_id）。",
    );
  }
  /**
   * 「已确认但没有开始执行」必须说清原因（A 的 topic_unresolved 就是这一类）。
   * 不能只留一句"没有返回执行轮次"——用户会以为已经排队，实际那次续作根本没起来。
   */
  if (startFailed) {
    const reason = startError || "服务端没有返回具体原因";
    const prefix = startCode === "topic_unresolved" ? "原提交话题无法确认" : "";
    const detail = prefix ? prefix + "（" + reason + "）" : reason;
    parts.push("已确认，但本次没有开始执行：" + detail + "。事务已保存，可查看原因后重试。");
  }
  if (completedIds.length) {
    parts.push("服务端已完成：" + completedIds.join("、") + "。");
  }
  // 「已确认不等于已完成」不再写成一句解释：逐项状态 + 卡片上的真实进度已经说明这件事，
  // 状态不同仍分开显示（成功项 / 已完成 / 未开始），只是不重复解释判据。

  return {
    batch,
    rows,
    succeededIds,
    failedIds,
    completedIds,
    startedUnknownIds,
    turnIds,
    responseTurnId,
    resume: response?.resume === true,
    startFailed,
    startCode,
    startError,
    notice: parts.join(""),
  };
}

/** 详情面板里的能力行：依赖 / 冲突 / 账本 / 范围 / 授权 / 恢复。 */
export interface CapabilityRow {
  key: "scope" | "basis" | "dependencies" | "operations" | "authorization" | "recovery" | "outcome";
  label: string;
  text: string;
  tone: StatusTone;
}

export function capabilityRows(view: IntentViewWithDisplay): CapabilityRow[] {
  const rows: CapabilityRow[] = [{ key: "scope", label: "范围", text: scopeSummary(view.scope), tone: "open" }];
  if (view.basis?.length) {
    rows.push({
      key: "basis",
      label: "依据",
      text: view.basis.map((item) => item.card_id + " · v" + item.version).join("、"),
      tone: "open",
    });
  }
  const dependency = dependencyText(view);
  if (dependency) rows.push({ key: "dependencies", label: "依赖 / 冲突", text: dependency, tone: "waiting" });
  const operations = operationsSummaryText(view);
  if (operations) rows.push({ key: "operations", label: "操作账本", text: operations, tone: "active" });
  const auth = authorizationNotice(view);
  if (auth.state === "pending") {
    // #27：首次未授权 = 待确认（不是「需重新确认」）
    rows.push({ key: "authorization", label: "授权", text: auth.reason, tone: "waiting" });
  } else if (auth.state === "reconfirm") {
    // #27：只有原授权确实失效才说「需重新确认」，并给出真实变更（拿不到变更就不编造）
    rows.push({ key: "authorization", label: "授权", text: auth.reason, tone: "problem" });
  }
  if (canRecover(view)) {
    rows.push({ key: "recovery", label: "恢复", text: "可进入恢复（只把意图放回可继续状态，不自动执行操作）。", tone: "waiting" });
  }
  if (view.summary) rows.push({ key: "outcome", label: "说明", text: view.summary, tone: statusTone(view.status) });
  return rows;
}

// --- 恢复（能力迁移：旧「恢复预览」入口保持同一套真实条件） ----------------------

export interface RecoveryFacts {
  available: boolean;
  canResume: boolean;
  reasons: string[];
  operations: string[];
  dependencies: string[];
  text: string;
}

/** 恢复预览 → 可读事实；不可用时如实说明，不臆造可恢复结论。 */
export function recoveryFacts(
  preview: RecoveryPreviewView | null | undefined,
  available = true,
): RecoveryFacts {
  if (!preview) {
    return {
      available: false,
      canResume: false,
      reasons: [],
      operations: [],
      dependencies: [],
      text: available ? "服务端没有返回恢复预览，不臆造可恢复结论。" : "恢复预览不可用。",
    };
  }
  const mapItems = (items: unknown[] | undefined): string[] =>
    (items ?? []).map((item) => {
      if (item && typeof item === "object") {
        const record = item as Record<string, unknown>;
        const key = record.operation_key ?? record.operation_id ?? record.action ?? record.intent_id ?? record.id;
        const status = record.status ? "（" + String(record.status) + "）" : "";
        return (key ? String(key) : "未标注项") + status;
      }
      return String(item);
    });
  const reasons = (preview.reasons ?? []).filter((reason) => typeof reason === "string" && reason.trim());
  const operations = mapItems(preview.unfinished_operations);
  const dependencies = mapItems(preview.unfinished_dependencies);
  const canResume = preview.can_resume === true;
  const parts: string[] = [];
  parts.push(canResume ? "可恢复" : "不可恢复（不会写入）");
  if (reasons.length) parts.push("原因：" + reasons.join("；"));
  if (operations.length) parts.push("未完成操作：" + operations.join("、"));
  if (dependencies.length) parts.push("未完成依赖：" + dependencies.join("、"));
  return { available: true, canResume, reasons, operations, dependencies, text: parts.join("；") };
}

/** 恢复结果的人话：只说「恢复已受理 / 没有恢复」，不说成「已执行完」。 */
export function recoveryResultText(result: RecoveryResultView | null | undefined): string {
  if (!result) return "恢复没有返回结果。";
  const status = statusLabel(result.status);
  if (!result.ok) {
    return "恢复没有完成：" + ((result.reason ?? "").trim() || "服务端未说明原因") + "（状态 " + status + "）。";
  }
  return "恢复已受理：当前状态「" + status + "」；不会自动执行操作，后续由服务端续作（不代表已完成）。";
}