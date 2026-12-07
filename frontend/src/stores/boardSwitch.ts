/**
 * R29-C 契约 §4：**一次话题审批 → 一条权威位置事件 → 一次转场** 的身份登记处。
 *
 * 职责只有三件事：
 * 1. 批准请求发出**之前**登记这次切换的真实身份（operation / param_version / turn / 来源与目标话题）；
 * 2. 在既有位置事件接受逻辑之后，按权威 ANCHOR 精确匹配并**只消费一次**；
 * 3. 给界面一个可断言的阶段（phase）与一次性的 activeRun。
 *
 * 硬边界（契约 §0 / §4）：
 * * 不写 session anchor、不改导航状态、不发请求 —— 导航权威仍只有 session/events 一处；
 * * 不按显示文本（话题名、理由）推断身份：只用 payload 里的结构化字段；
 * * 主动点击批准本身不启动转场；只有**批准 + 权威事件匹配**才启动；
 * * 拒绝 / 过期 / 旧事件 / 重放 / 双击 / nav 代次回退一律清除等待并留在原板（返回 false）。
 *
 * 与 D 的转场组件解耦：本模块只登记 renderer（D 交付后由 import.meta.glob 自动接入），
 * 没有组件时就地降级，不影响身份与收口逻辑。
 */
import { defineStore } from "pinia";
import { ref } from "vue";
import type { Component } from "vue";

/* ── 契约 §4.1 类型 ─────────────────────────────────────────────────────── */

/** 契约 §4.1：一次**已经被批准、且权威结果已到**的话题切换。 */
export interface ApprovedBoardSwitch {
  operationId: string;
  paramVersion: number;
  turnId: string;
  fromTopicId: string;
  fromBoardId: string;
  /** 新建话题时先为空串，权威结果到达后由真实 topic 补全（不猜）。 */
  toTopicId: string;
  /** 申请时的 base_nav_version；权威事件到达后记录真实 nav_version。 */
  navVersion: number;
}

/** 覆盖层阶段（与契约 §4.1 / §5 同名；`idle` = 没有覆盖层）。 */
export type BoardSwitchPhase =
  | "idle"
  | "awaiting-authority"
  | "compressing"
  | "rotating"
  | "expanding";

/** 契约里界面可推进的三个动效阶段（awaiting-authority 只由登记产生）。 */
export const BOARD_SWITCH_MOTION_PHASES = ["compressing", "rotating", "expanding"] as const;
export const BOARD_SWITCH_PHASES: readonly BoardSwitchPhase[] = [
  "idle",
  "awaiting-authority",
  "compressing",
  "rotating",
  "expanding",
];

/** 视口坐标矩形（D 的转场几何只需要读取，不在本模块计算）。 */
export interface RectLike {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** 已登记、尚未见到权威结果的这次批准（比 ApprovedBoardSwitch 多出等待期事实）。 */
export interface PendingBoardSwitch extends ApprovedBoardSwitch {
  /** 这次批准在既有审批队列里的稳定身份（改名推进 param_version 时仍不变）。 */
  approvalId: string;
  /** 申请里的真实展示名（switch 的目标名 / create 的新名称；缺失就是空串，不伪造）。 */
  targetTitle: string;
  /** 批准时舞台的视觉矩形（D 的收束起点；缺失就是 null）。 */
  originRect: RectLike | null;
  registeredAt: number;
  expiresAt: number;
}

/** 权威 ANCHOR 事件里本模块需要的字段（扁平 snake_case 原文，兼容 camelCase 读取）。 */
export interface AnchorAuthorityEvent {
  origin?: unknown;
  operation_id?: unknown;
  param_version?: unknown;
  turn_id?: unknown;
  topic_id?: unknown;
  nav_version?: unknown;
  instance_id?: unknown;
  seq?: unknown;
  approval_id?: unknown;
  operationId?: unknown;
  paramVersion?: unknown;
  turnId?: unknown;
  topicId?: unknown;
  navVersion?: unknown;
  instanceId?: unknown;
  approvalId?: unknown;
}

export interface RegisterApprovalInput {
  approvalId?: string | null;
  operationId?: string | null;
  paramVersion?: number | null;
  turnId?: string | null;
  fromTopicId?: string | null;
  fromBoardId?: string | null;
  /** switch 的真实目标；create 时为空串（等权威结果补全）。 */
  targetTopicId?: string | null;
  baseNavVersion?: number | null;
  /** 申请里的真实展示名（只用于界面文案，不参与身份匹配）。 */
  targetTitle?: string | null;
  /** 批准时舞台矩形（可选；只在登记时读一次）。 */
  originRect?: RectLike | null;
  /** 等待权威结果的时限（毫秒）；默认见 BOARD_SWITCH_TTL_MS。 */
  ttlMs?: number | null;
}

/** 等待权威结果的默认时限：模型执行 + 事件回传都在这个窗口内。 */
export const BOARD_SWITCH_TTL_MS = 60_000;

/** 已经消费过的权威身份（只用于可观察/测试断言，不参与再次匹配）。 */
export interface ConsumedAuthorityIdentity {
  approvalId: string;
  operationId: string;
  paramVersion: number;
  turnId: string;
  topicId: string;
  navVersion: number;
  instanceId: string;
  seq: number | null;
}

/* ── 读取工具：只做规范化，不补造值 ─────────────────────────────────────── */

function readText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function readVersion(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? Math.trunc(value) : null;
}

function isMotionPhase(value: unknown): value is BoardSwitchPhase {
  return typeof value === "string" && (BOARD_SWITCH_MOTION_PHASES as readonly string[]).includes(value);
}

/* ── D 的转场组件：只登记，不复制实现 ───────────────────────────────────── */

/**
 * 组件加载器：D 的 `components/interactive/v2/BoardTopicTransition.vue` 交付后**自动**接入，
 * 本分支没有该文件时为 {}（空对象），renderer 保持 null，页面走即时切换降级。
 */
const transitionModules = import.meta.glob<{ default: Component }>(
  "../components/interactive/v2/BoardTopicTransition.vue",
);

let transitionRenderer: Component | null = null;
let transitionLoading: Promise<Component | null> | null = null;
/**
 * 显式禁用自动加载（测试 / 无组件降级）。
 *
 * `setBoardTransitionRenderer(null)` 的语义是「本次明确没有覆盖层」：不能再去 glob
 * 里把真实组件加载回来，否则「没有 D 组件」的降级路径永远测不到。
 */
let transitionDisabled = false;

/** 测试替身 / 静态注册（只影响渲染，不影响任何身份判定）。 */
export function setBoardTransitionRenderer(component: Component | null): void {
  transitionRenderer = component ?? null;
  transitionLoading = null;
  transitionDisabled = !component;
}

export function boardTransitionRenderer(): Component | null {
  return transitionRenderer;
}

/** 按需加载 D 的组件（只会成功一次；缺失时返回 null，不抛错）。 */
export async function loadBoardTransitionRenderer(): Promise<Component | null> {
  if (transitionRenderer) return transitionRenderer;
  if (transitionDisabled) return null;
  const loader = Object.values(transitionModules)[0];
  if (!loader) return null;
  if (!transitionLoading) {
    transitionLoading = loader()
      .then((module) => {
        const component = (module as { default?: Component } | null)?.default ?? null;
        if (component) transitionRenderer = component;
        return component;
      })
      .catch(() => null);
  }
  return transitionLoading;
}

/* ── store ──────────────────────────────────────────────────────────────── */

/**
 * 转场身份 store。
 *
 * 一个时刻最多一次等待 / 一次转场：新的批准登记会替换旧的等待（双击不产生第二条），
 * cancel / complete / reset 把这个 store 清回 idle（不动 session 的位置事实）。
 */
export const useBoardSwitchStore = defineStore("boardSwitch", () => {
  /** 覆盖层阶段；idle = 没有覆盖层。 */
  const phase = ref<BoardSwitchPhase>("idle");
  /** 已登记、等权威结果的这次批准（null = 没有在等）。 */
  const pending = ref<PendingBoardSwitch | null>(null);
  /** 已匹配、正在播放 / 等待目标板回读的这次切换（null = 没有转场）。 */
  const activeRun = ref<ApprovedBoardSwitch | null>(null);
  /** 这次切换的真实目标名（只做界面文案；缺失时页面用 session.topicName 兜底）。 */
  const activeTitle = ref("");
  /** 最近一次清除等待的真实原因（界面可读；不是成功标志）。 */
  const lastStopReason = ref("");
  /** 上一次真正消费掉的权威身份（可观察事实）。 */
  const lastConsumed = ref<ConsumedAuthorityIdentity | null>(null);

  /** 同一实例的事件序号只增不减（跨实例不可比，详见 consumeAuthority）。 */
  let lastInstanceId = "";
  let lastSeq: number | null = null;

  function clearWaiting(reason: string): void {
    lastStopReason.value = reason;
    pending.value = null;
    if (!activeRun.value) phase.value = "idle";
  }

  /**
   * 登记一次**已经点下批准**的切换（必须在既有 POST /respond 之前调用）。
   *
   * 缺 operation / param_version / turn 时**不登记**（返回 null）：账号可能来自旧后端，
   * 没有可核对的稳定身份，宁可不动效也不猜。返回登记事实（供调用方观察）。
   */
  function registerApproval(input: RegisterApprovalInput): PendingBoardSwitch | null {
    const approvalId = readText(input?.approvalId);
    const operationId = readText(input?.operationId);
    const paramVersion = readVersion(input?.paramVersion);
    const turnId = readText(input?.turnId);
    if (!approvalId || !operationId || paramVersion === null || !turnId) return null;
    const now = Date.now();
    const ttl = readVersion(input?.ttlMs) ?? BOARD_SWITCH_TTL_MS;
    const next: PendingBoardSwitch = {
      approvalId,
      operationId,
      paramVersion,
      turnId,
      fromTopicId: readText(input?.fromTopicId),
      fromBoardId: readText(input?.fromBoardId),
      toTopicId: readText(input?.targetTopicId),
      navVersion: readVersion(input?.baseNavVersion) ?? 0,
      targetTitle: readText(input?.targetTitle),
      originRect: input?.originRect ?? null,
      registeredAt: now,
      expiresAt: now + Math.max(1, ttl),
    };
    pending.value = next;
    if (!activeRun.value) phase.value = "awaiting-authority";
    lastStopReason.value = "";
    return { ...next };
  }

  /**
   * 消费一条权威位置事件（events.ts 在 acceptPositionState 之后、仅 accepted + topic_operation 调用）。
   *
   * 接受条件（全部成立才返回 true，且只消费一次）：
   * * origin === "topic_operation"；
   * * operation_id / turn_id 精确相同；param_version 精确相同
   *   （同一 approval 在弹窗里改名后推进的版本仍算这次确认 —— 与 F12 既有口径一致）；
   * * topic_id 等于登记目标；登记目标为空（新建）时用事件真实 topic 补全；
   * * nav_version 不低于登记依据；
   * * 同实例的 seq 必须前进（跨实例不比较，重连/重启的 seq 归零不误判）。
   *
   * 其余情况（旧 param / 别的操作 / 别的轮 / 目标不符 / nav 回退 / 同实例 seq 回退 / 过期）
   * 一律清除等待并返回 false —— 覆盖层不播放，位置仍以 session 已接受的权威状态为准。
   */
  function consumeAuthority(event: AnchorAuthorityEvent | Record<string, unknown> | null | undefined): boolean {
    const current = pending.value;
    if (!current) return false;
    const data = (event ?? {}) as Record<string, unknown>;
    // 只接受真实话题操作驱动的权威事件：手动导航 / 普通通知 / HTTP 200 都不启动
    if (readText(data.origin) !== "topic_operation") return false;
    if (Date.now() > current.expiresAt) {
      clearWaiting("expired");
      return false;
    }
    const operationId = readText(data.operation_id ?? data.operationId);
    const paramVersion = readVersion(data.param_version ?? data.paramVersion);
    const turnId = readText(data.turn_id ?? data.turnId);
    const topicId = readText(data.topic_id ?? data.topicId);
    const navVersion = readVersion(data.nav_version ?? data.navVersion);
    const approvalId = readText(data.approval_id ?? data.approvalId);
    const instanceId = readText(data.instance_id ?? data.instanceId);
    const seq = readVersion(data.seq);
    if (!operationId || operationId !== current.operationId) {
      clearWaiting("other_operation");
      return false;
    }
    if (!turnId || turnId !== current.turnId) {
      clearWaiting("other_turn");
      return false;
    }
    if (paramVersion === null) {
      clearWaiting("param_missing");
      return false;
    }
    const sameParam = paramVersion === current.paramVersion;
    const renamedSameApproval =
      paramVersion > current.paramVersion && approvalId !== "" && approvalId === current.approvalId;
    if (!sameParam && !renamedSameApproval) {
      clearWaiting(paramVersion < current.paramVersion ? "stale_param" : "different_confirmation");
      return false;
    }
    if (!topicId) {
      clearWaiting("topic_missing");
      return false;
    }
    if (current.toTopicId && topicId !== current.toTopicId) {
      clearWaiting("topic_mismatch");
      return false;
    }
    if (current.navVersion !== null && navVersion !== null && navVersion < current.navVersion) {
      clearWaiting("stale_nav");
      return false;
    }
    if (
      instanceId &&
      seq !== null &&
      instanceId === lastInstanceId &&
      lastSeq !== null &&
      seq <= lastSeq
    ) {
      clearWaiting("stale_seq");
      return false;
    }
    const run: ApprovedBoardSwitch = {
      operationId: current.operationId,
      paramVersion,
      turnId: current.turnId,
      fromTopicId: current.fromTopicId,
      fromBoardId: current.fromBoardId,
      toTopicId: current.toTopicId || topicId,
      navVersion: navVersion ?? current.navVersion,
    };
    pending.value = null;
    activeRun.value = run;
    activeTitle.value = current.targetTitle;
    phase.value = "compressing";
    lastStopReason.value = "";
    lastConsumed.value = {
      approvalId: current.approvalId,
      operationId: run.operationId,
      paramVersion: run.paramVersion,
      turnId: run.turnId,
      topicId: run.toTopicId,
      navVersion: run.navVersion,
      instanceId,
      seq,
    };
    if (instanceId) {
      lastInstanceId = instanceId;
      lastSeq = seq ?? lastSeq;
    }
    return true;
  }

  /** 这次话题变化是不是来自已经匹配的转场（是 → 等转场，不再重复绑定）。 */
  function matchesActiveRun(topicId: string | null | undefined): boolean {
    const run = activeRun.value;
    const id = typeof topicId === "string" ? topicId.trim() : "";
    return Boolean(run && id && run.toTopicId === id);
  }

  /**
   * 推进覆盖层阶段（只由 D 的组件 emit 驱动；没有 activeRun 时不接受任何写入，
   * 免得界面把「等待批准」写成一个动效阶段）。
   */
  function setPhase(next: BoardSwitchPhase): void {
    if (!activeRun.value) return;
    if (!isMotionPhase(next)) return;
    phase.value = next;
  }

  /** 转场正常结束（目标板真实加载成功之后才调用）。 */
  function complete(): void {
    pending.value = null;
    activeRun.value = null;
    activeTitle.value = "";
    phase.value = "idle";
    lastStopReason.value = "";
  }

  /**
   * 取消等待 / 清掉覆盖层（拒绝、离开页面、缩窗、断线、更高代次的新导航）。
   *
   * 只清本 store：位置事实仍在 session（导航已经发生就保持发生后的状态），
   * 这里不写回旧话题，也不撤销任何已接受的权威状态。
   * 传入 approvalId 时只清这一条申请（别的申请还在等待时不误伤）。
   */
  function cancel(reason = "", approvalId = ""): void {
    const current = pending.value;
    if (approvalId && current && current.approvalId !== approvalId) return;
    pending.value = null;
    if (activeRun.value) {
      activeRun.value = null;
      activeTitle.value = "";
    }
    phase.value = "idle";
    lastStopReason.value = reason;
  }

  /** 等待超时（页面定时器 / 测试显式调用）：清除等待并返回是否真的清掉了。 */
  function expire(now = Date.now()): boolean {
    const current = pending.value;
    if (!current) return false;
    if (now <= current.expiresAt) return false;
    clearWaiting("expired");
    return true;
  }

  /** 回到初始状态（页面销毁 / 测试重置）；同实例 seq 记录也一起清掉。 */
  function reset(): void {
    pending.value = null;
    activeRun.value = null;
    activeTitle.value = "";
    phase.value = "idle";
    lastStopReason.value = "";
    lastConsumed.value = null;
    lastInstanceId = "";
    lastSeq = null;
  }

  return {
    phase,
    pending,
    activeRun,
    activeTitle,
    lastStopReason,
    lastConsumed,
    registerApproval,
    consumeAuthority,
    matchesActiveRun,
    setPhase,
    complete,
    cancel,
    expire,
    reset,
  };
});
