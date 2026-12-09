<!--
  互动模式入口与页面组合（v2 页面壳，Lead 集成）。

  结构：
  - 全局栏由 WindowChrome 提供（品牌 / 搜索与保存 / 设置 / 窗口按钮）；
  - 中央板面、底部工具栏与输入区、书签栏由 InteractiveWorkspace 分层；
  - 旧 im-top 板面头不再画第二条标题栏：板面名与真实状态收进板面内的轻量 HUD；
  - 统一审批层只挂这一处，旧 ApprovalEntry / ApprovalModal 在聊天路由让位（App.vue 门控）。
-->
<script setup lang="ts">
import { vQioTip } from "../composables/useQioTip";
import { computed, effectScope, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import type { Component, Ref } from "vue";
import { useRouter } from "vue-router";
import { useInteractiveStore } from "../stores/interactive";
import { useSessionStore } from "../stores/session";
import {
  boardTransitionRenderer,
  loadBoardTransitionRenderer,
  useBoardSwitchStore,
  type BoardSwitchPhase,
} from "../stores/boardSwitch";
import { registerEscapeLayer } from "../composables/useEscapeLayer";
import { panelSpaceMode } from "../components/interactive/v2/layout";
import { contentViewport } from "../utils/windowFrame";
import BoardCanvas from "../components/interactive/BoardCanvas.vue";
import BoardToolbar from "../components/interactive/BoardToolbar.vue";
import MaterialPreviewHost from "../components/interactive/MaterialPreviewHost.vue";
import type { PreviewPosition } from "../services/attachments";

import UnifiedApprovalLayer from "../components/conversation/UnifiedApprovalLayer.vue";
import {
  InteractiveWorkspace,
  InteractiveChromeTools,
  InteractiveConversation,
  RecoveryPanel,
  SaveFailureBanner,
  ImpactConfirmLayer,
  RECOVERY_ENTRY_TEXT,
  recoveryEntryVisible,
  IntentDisplayAuthority,
  type IntentDisplayPoint,
} from "../components/interactive/v2";
import IntentLayer from "../components/interactive/v2/IntentLayer.vue";
import InteractiveBookmarks from "../components/interactive/v2/InteractiveBookmarks.vue";
import ExecutionRecordPanel from "../components/interactive/ExecutionRecordPanel.vue";
import { submitFailureBrief } from "../interactive/submission";
import { humanizeFailure } from "../components/interactive/displayText";
import type { IntentView } from "../interactive/intentWorkbench";
import { saveIntentDisplay } from "../services/interactive";

const store = useInteractiveStore();

/* ── 提交：只有进行中 / 成功 / 失败三种状态（2026-12-09） ──────────────────
 * 失败与其它需要用户知道的问题都走这块「板面上方提示」，输入框上方不再有说明区；
 * 成功只闪一句「已提交给 QIO」，随后回到正常。冲突这类必须由用户决定的，走居中大弹窗。 */
const submitSuccessNote = ref("");
let submitSuccessTimer: number | null = null;
watch(
  () => store.submitStatus,
  (next, prev) => {
    if (next !== "succeeded" || prev === "succeeded") return;
    submitSuccessNote.value = "已提交给 QIO";
    if (submitSuccessTimer) window.clearTimeout(submitSuccessTimer);
    submitSuccessTimer = window.setTimeout(() => (submitSuccessNote.value = ""), 3200);
  },
);
onBeforeUnmount(() => {
  if (submitSuccessTimer) window.clearTimeout(submitSuccessTimer);
});

const submitNotice = computed<{ tone: "err" | "warn"; text: string } | null>(() => {
  const brief = submitFailureBrief({
    status: store.submitStatus,
    error: store.submitError,
    saveStatus: store.saveStatus,
    saveError: store.saveError,
    dirty: store.dirty,
    lastResult: store.lastSubmission,
  });
  if (store.submitStatus === "failed" || brief) {
    const reason = brief?.reason ?? store.submitError ?? "原因未知";
    return { tone: "err", text: "提交没有成功：" + humanizeFailure(reason).short + "（改动已保留，点「重试」再试）" };
  }
  if (store.submitStatus === "unknown" || store.submitResultUnknown) {
    return { tone: "warn", text: "提交结果待确认：点「重试」沿用同一次提交，不会重复提交" };
  }
  if (store.submitRefreshState === "error") {
    return { tone: "warn", text: "提交成功，但页面刷新失败：点「重试」重新读取板面" };
  }
  if (store.impactCheckError) {
    return { tone: "warn", text: "提交前的检查没有通过：" + humanizeFailure(store.impactCheckError).short };
  }
  const missing = store.understanding?.clarification?.missing ?? [];
  if (store.understanding?.clarification) {
    return { tone: "warn", text: "需要你补充：" + (missing.length ? missing.join("、") : "请补充这次要做什么") };
  }
  return null;
});
const session = useSessionStore();
const router = useRouter();
/**
 * 话题位置权威只读：本页不改 session，只在它变化时决定「等转场」还是「绑定目标板」。
 *
 * 会话 store 在首屏板面读取完成后再取用（不在 setup 里抢初始化）：页面自己的板面加载
 * 不依赖会话，先读自己的事实；随后再订阅话题变化，避免两个初始化互相拖慢/互相打断。
 */
const currentTopicId = ref("");
const currentTopicName = ref<string | null>(null);
const topicSessionScope = effectScope();
const boardSwitch = useBoardSwitchStore();

/* ------------------------------------------------------------------
 * R29-C（契约 §4.2 / §5）：话题审批 → 权威事件 → 板面转场
 *
 * 「这次批准是哪一次」与「只消费一次」都在 stores/boardSwitch（身份登记 + 权威事件匹配）；
 * 本页只做三件事：
 * 1. 有已匹配的转场时渲染 D 的覆盖层 BoardTopicTransition（props run/sourceEl/targetTitle，
 *    emits complete/cancel/phase），并把阶段写回 store；
 * 2. 转场期间把板面、HUD、任务入口与输入区置 inert，并用 aria-busy / data-switch-phase
 *    把阶段讲给辅助技术；统一审批层不在舞台内，原审批入口照常可用；
 * 3. 收口前核对**真实目标板**（A 的 bindToTopic / 基线页面级 load），成功才结束；
 *    失败就停在目标话题给出真实重试，绝不把上一个话题的板面当目标板。
 *
 * 动效、几何、减少动态 / 无 WebGL / 投影失败降级全部由 D 的组件负责，这里不做第二套动画；
 * D 的组件尚未交付时按「即时切换」降级，身份与收口语义不变。
 * ------------------------------------------------------------------ */
/** 来源 / 目标舞台：与覆盖层用的是同一个 [data-im="interactive-stage"] 元素（视口坐标）。 */
const stageEl = ref<HTMLElement | null>(null);
/**
 * D 的转场组件。显式标注为 `Ref<Component | null>`：`shallowRef<Component | null>` 的
 * UnwrapRef 会把组件类型联合抹平成 null，后面的赋值就通不过类型检查。
 */
const transitionRenderer = shallowRef<Component | null>(null) as Ref<Component | null>;
transitionRenderer.value = boardTransitionRenderer();
const rendererSettled = ref(false);
const switchActive = computed(() => boardSwitch.activeRun !== null);
const switchPhase = computed<BoardSwitchPhase>(() => boardSwitch.phase);
const switchBusy = ref(false);
const switchError = ref("");
/** 目标话题的真实名称：优先审批 payload 里的真实字段，其次 session 已接受的目标话题名。 */
const switchTargetTitle = computed(() => boardSwitch.activeTitle || currentTopicName.value || "");
const switchStageText = computed(() => {
  switch (switchPhase.value) {
    case "awaiting-authority":
      return "正在等待话题操作完成…";
    case "compressing":
      return "正在收束当前板面…";
    case "rotating":
      return "正在转向目标话题…";
    case "expanding":
      return "正在展开目标板面…";
    default:
      return "正在切换话题…";
  }
});

/**
 * 互动 store 上的话题板契约（A 的 `stores/interactive.ts`：topicId / bindToTopic）。
 *
 * 本分支还没有这些字段：这里全部走**可选调用 + 真实回读**，缺方法时退回基线页面级 load。
 * 合并时的接线：A 落地后无需改本页 —— `bindToTopic` 存在即被使用，`topicId` 存在即按话题核对。
 */
interface TopicBoardCapableStore {
  topicId?: string | null;
  boardId?: string | null;
  board?: unknown;
  loading?: boolean;
  loadError?: string | null;
  bindToTopic?: (topicId: string) => Promise<unknown> | unknown;
  selectTopicBoard?: (topicId: string) => Promise<unknown> | unknown;
  load?: () => Promise<unknown> | unknown;
}
/** 一次绑定调用的真实回执：方法是否存在 / 报告成功 / 服务端解析出的板面。 */
interface TopicBindingAttempt {
  attempted: boolean;
  ok: boolean;
  boardId: string;
}
const topicBoard = computed(() => store as unknown as TopicBoardCapableStore);

/** 页面是否有「按话题解析板面」的能力（看契约字段是否存在，不看值是否为空）。 */
function hasTopicBoardAuthority(): boolean {
  return "topicId" in (store as object);
}

/** store 真实回读的当前话题（没有这个能力时为 null）。 */
function boundTopicId(): string | null {
  const raw = topicBoard.value.topicId;
  return typeof raw === "string" && raw.trim() ? raw.trim() : null;
}

/** 板面内容自己的身份（空串 = 内容身份不可读）。 */
const renderedBoardId = computed(() => {
  const board = topicBoard.value.board as { boardId?: unknown } | null | undefined;
  return typeof board?.boardId === "string" ? board.boardId.trim() : "";
});

/**
 * 舞台上的**实际绑定身份**：只读 store 的真实回读，不用会话导航 / 卡片数量推断。
 *
 * D 的转场组件在展开前会核对舞台上的话题标识；空板或与来源板布局相同的话题
 * 没有内容差异可比较，只有这个真实绑定标识能让它认对目标板（不拿旧板冒充）。
 *
 * 只有「读取落定 + 内容真的属于当前板面」时才写出身份：
 * 切板读取失败会先把 topicId 写成目标、内容仍是上一块板 —— 这时绝不能标成目标。
 */
const boundTopicIdValue = computed(() => {
  const target = topicBoard.value;
  if (target.loading === true || target.loadError) return "";
  const contentId = renderedBoardId.value;
  const currentId = String(target.boardId ?? "").trim();
  if (contentId && currentId && contentId !== currentId) return "";
  return boundTopicId() ?? "";
});
const boundBoardIdValue = computed(() => {
  const contentId = renderedBoardId.value;
  if (contentId) return contentId;
  return String(topicBoard.value.boardId ?? "").trim();
});

/**
 * 调用 A 的契约绑定方法（bindToTopic / selectTopicBoard，存在哪个用哪个）。
 *
 * 回执不只看「调用没抛错」：A 返回 TopicBindResult 时按 ok + 解析出的 boardId 核对；
 * 测试 / 旧基线的布尔回执按布尔理解；没有回执的方法视为已尝试、由 store 回读判定。
 */
async function callTopicBinding(topicId: string): Promise<TopicBindingAttempt> {
  const target = topicBoard.value;
  for (const method of ["bindToTopic", "selectTopicBoard"] as const) {
    const fn = target[method];
    if (typeof fn !== "function") continue;
    try {
      const result = await fn.call(store, topicId);
      if (typeof result === "boolean") return { attempted: true, ok: result, boardId: "" };
      if (result && typeof result === "object") {
        const receipt = result as { ok?: unknown; boardId?: unknown };
        const boardId = typeof receipt.boardId === "string" ? receipt.boardId.trim() : "";
        return { attempted: true, ok: receipt.ok !== false, boardId };
      }
      return { attempted: true, ok: true, boardId: "" };
    } catch {
      // 失败不在这里猜：调用方按回执 + store 真实回读判定
      return { attempted: true, ok: false, boardId: "" };
    }
  }
  return { attempted: false, ok: false, boardId: "" };
}

/**
 * 转场收口前的真实核对：目标话题的板面确实已经加载。
 *
 * * 有话题板能力（A 已接入）：只认 store 回读的 topicId 等于目标且板面存在 —— 旧板不算；
 * * 基线没有该能力：页面级 load 成功且没有读取失败（此时本来就没有「按话题分板」的事实）。
 */
async function ensureTargetBoard(topicId: string): Promise<boolean> {
  const wanted = String(topicId ?? "").trim();
  if (!wanted) return false;
  const target = topicBoard.value;
  // 已经稳定绑定且没有在读取 / 读取失败：先让它经过渲染核对再算数。
  if (
    boundTopicId() === wanted &&
    Boolean(target.board) &&
    target.loading !== true &&
    !target.loadError
  ) {
    return settleRenderedTargetBoard(wanted);
  }
  const attempt = await callTopicBinding(wanted);
  if (attempt.attempted || hasTopicBoardAuthority()) {
    // 回执说失败也不在这里一句判死：最终只认 store 回读 + 内容身份 + 渲染完成
    // （避免「调用成功但还没换板」「失败却留下目标 topicId」两种误判）。
    return settleRenderedTargetBoard(wanted, attempt.boardId);
  }
  if (typeof target.load !== "function") return false;
  try {
    await target.load.call(store);
  } catch {
    return false;
  }
  if (target.loadError || !target.board) return false;
  await nextTick();
  return !target.loadError && Boolean(target.board);
}

/**
 * 数据侧绑定之后，再等 Vue 把这块板的真实内容渲染进舞台，然后**重新回读**：
 * 期间话题/板面若又变了（更高代次导航、读取失败），这次预加载就不算成功。
 *
 * 身份只认 store 的 topicId + 板面内容身份（回执给出了 boardId 时必须一致），
 * **不看卡片数量 / 内容差异** —— 空板与同布局板同样成立。
 */
async function settleRenderedTargetBoard(topicId: string, expectedBoardId = ""): Promise<boolean> {
  const target = topicBoard.value;
  // 并发绑定（会话话题变化 + 本次预加载）时，等正在进行的整板读取落定，不把「还在读」当失败。
  if (target.loading === true) await waitForTargetLoadSettled();
  if (target.loading === true || target.loadError) return false;
  if (boundTopicId() !== topicId || !target.board) return false;
  if (expectedBoardId && !boardContentMatches(expectedBoardId)) return false;
  await nextTick();
  // await 之后属性可能已被重新赋值：用 Boolean 而不是 === true，避免 TS 把此前的窄化当成定论。
  if (Boolean(target.loading) || target.loadError) return false;
  if (boundTopicId() !== topicId || !target.board) return false;
  return !expectedBoardId || boardContentMatches(expectedBoardId);
}

/** 等 store 的整板读取结束（最多 8s；超时仍按真实 loadError / 内容身份判定）。 */
async function waitForTargetLoadSettled(): Promise<void> {
  const deadline = Date.now() + 8000;
  while (topicBoard.value.loading === true && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 16));
  }
}

/** 板面内容身份：不等于「卡片数量 / 布局」，也不许拿上一块板的内容顶替。 */
function boardContentMatches(expectedBoardId: string): boolean {
  const contentId = renderedBoardId.value;
  if (!contentId) return true; // 内容身份不可读时由 topicId + loadError 兜底
  if (contentId !== expectedBoardId) return false;
  const currentId = String(topicBoard.value.boardId ?? "").trim();
  return !currentId || currentId === expectedBoardId;
}

/** 话题变化（不是这次转场带来的变化）时的绑定入口：A 落地后就是唯一的 per-topic 绑定。 */
async function bindTopicBoard(topicId: string): Promise<void> {
  await callTopicBinding(topicId);
}

/** 把焦点还给目标输入框；没有输入框（对话收起）时落到折叠把手。 */
function restoreSwitchFocus(): void {
  if (typeof document === "undefined") return;
  const root = stageEl.value ?? document.querySelector<HTMLElement>('[data-im="interactive-stage"]');
  if (!root) return;
  const composer = root.querySelector<HTMLElement>(
    "[data-ic-composer] textarea, [data-ic-composer] input, [data-ic-composer] [contenteditable='true']",
  );
  const foldHandle = root.querySelector<HTMLElement>("[data-ic-toggle]");
  const target = composer ?? foldHandle;
  if (!target) return;
  target.focus({ preventScroll: true } as FocusOptions);
}

/** 转场开始：焦点若在即将 inert 的舞台里，先移到舞台本身，避免焦点掉进不可交互区。 */
function holdSwitchFocus(): void {
  if (typeof document === "undefined") return;
  const root = stageEl.value;
  const active = document.activeElement as HTMLElement | null;
  if (root && active && root.contains(active)) root.focus({ preventScroll: true } as FocusOptions);
}

/**
 * 收口：等真实目标板加载成功后才结束覆盖层；失败保留覆盖层（停在目标话题）并给重试。
 * 这里的成败只从 store 回读，不从动画结果推断。
 */
/**
 * 目标板预加载（R29 §5）：权威结果一到就开始读目标板，旧板由覆盖层挡住；
 * 展开阶段只认这份真实结果。失败不提前换板，收口时给真实重试。
 */
let targetPreload: Promise<boolean> | null = null;
function preloadTargetBoard(topicId: string): Promise<boolean> {
  if (!targetPreload) {
    targetPreload = ensureTargetBoard(topicId).catch(() => false);
  }
  return targetPreload;
}

/**
 * D 的 targetReady 门：目标板真实加载完成才允许展开。
 *
 * 失败时**拒绝**而不是永远返回 false：D 的契约把「预加载检查失败」按降级收尾处理
 * （不能把动效卡死在旋转段），真实成败仍由 finishSwitch 回读 store 决定 ——
 * 失败时覆盖层保留、停在目标话题并给真实重试，绝不拿旧板冒充目标。
 */
function targetReadyForTransition(): Promise<boolean> {
  const run = boardSwitch.activeRun;
  if (!run) return Promise.resolve(false);
  return preloadTargetBoard(run.toTopicId).then((ready) => {
    if (!ready) throw new Error("target-board-not-ready");
    return true;
  });
}

/** 重试目标板读取：清掉上一次的失败结果，按同一次权威切换重新读。 */
function retrySwitch(): void {
  if (switchBusy.value) return;
  targetPreload = null;
  void finishSwitch();
}

async function finishSwitch(): Promise<void> {
  const run = boardSwitch.activeRun;
  if (!run || switchBusy.value) return;
  switchBusy.value = true;
  switchError.value = "";
  try {
    const ready = await (targetPreload ?? preloadTargetBoard(run.toTopicId));
    if (!ready) {
      switchError.value =
        "目标话题的板面没有加载出来（停留在这个话题，不显示上一个话题的板面）；可以重试。";
      await nextTick();
      if (typeof document !== "undefined") {
        document
          .querySelector<HTMLElement>('[data-im="board-switch-retry"]')
          ?.focus({ preventScroll: true } as FocusOptions);
      }
      return;
    }
    boardSwitch.complete();
    await nextTick();
    restoreSwitchFocus();
  } finally {
    switchBusy.value = false;
  }
}

/** 清掉覆盖层与等待（离开 / 缩窗 / 断线 / 更高代次的新导航）：位置事实仍在 session。 */
function cancelSwitch(reason: string): void {
  if (boardSwitch.activeRun || boardSwitch.pending) boardSwitch.cancel(reason);
  switchBusy.value = false;
  switchError.value = "";
}

function onTransitionPhase(phase: BoardSwitchPhase): void {
  boardSwitch.setPhase(phase);
}
function onTransitionComplete(): void {
  void finishSwitch();
}
function onTransitionCancel(reason?: string): void {
  const run = boardSwitch.activeRun;
  // 导航已经落在目标话题（session 已接受）而只是动效被放弃时：仍然把目标板绑定好，
  // 不因为「没播放」就把用户留在旧板上；被更高代次取代时 session 已经是别的话题，这里自然跳过。
  const landed = Boolean(run && currentTopicId.value === run.toTopicId);
  cancelSwitch(typeof reason === "string" && reason.trim() ? reason.trim() : "transition_cancel");
  restoreSwitchFocus();
  if (landed && run) void ensureTargetBoard(run.toTopicId);
}

/** 取 D 的覆盖层组件（缺失时保持 null → 即时切换降级；不抛错、不阻塞页面）。 */
function ensureTransitionRenderer(): void {
  if (transitionRenderer.value) {
    rendererSettled.value = true;
    return;
  }
  void loadBoardTransitionRenderer().then((component) => {
    if (component && !transitionRenderer.value) transitionRenderer.value = component;
    rendererSettled.value = true;
  });
}

/** 断线：覆盖层与等待都不能跨着断线继续（导航事实仍以 session 为准）。 */
function onOffline(): void {
  cancelSwitch("offline");
}

/** 没有 D 的组件（本分支 / 降级）：即时切换，但同样要等真实目标板加载成功。 */
watch(
  [switchActive, rendererSettled, transitionRenderer],
  ([active, settled, renderer]) => {
    if (active && settled && !renderer) void finishSwitch();
  },
  { immediate: true },
);

watch(switchActive, (active) => {
  if (!active) {
    targetPreload = null;
    return;
  }
  switchError.value = "";
  holdSwitchFocus();
  // 只有真的要播时再加载覆盖层组件；没有组件时由 rendererSettled 触发即时切换降级。
  ensureTransitionRenderer();
  // 权威结果一到就预加载目标板（旧板仍由覆盖层呈现，提前换的只是数据）
  const run = boardSwitch.activeRun;
  if (run) void preloadTargetBoard(run.toTopicId);
});

/**
 * 话题变化（首屏读取完成之后才订阅）：这次变化来自已经匹配的转场 → 等转场收口
 * （不重复绑定）；否则按契约绑定目标板；有更高代次的新导航 → 清掉覆盖层。
 */
function subscribeTopicSession(): void {
  try {
    const session = useSessionStore();
    const apply = (topicId: string | null | undefined): void => {
      currentTopicId.value = String(topicId ?? "").trim();
      currentTopicName.value = session.topicName ?? null;
    };
    apply(session.currentTopicId);
    topicSessionScope.run(() => {
      watch(
        () => session.currentTopicId,
        (topicId) => {
          apply(topicId);
          const next = currentTopicId.value;
          if (!next) return;
          if (boardSwitch.matchesActiveRun(next)) return;
          if (boardSwitch.activeRun) boardSwitch.cancel("superseded");
          void bindTopicBoard(next);
        },
        // 首次进入时话题可能早于本组件就绪：立即按当前真实话题绑定自己的板面。
        { immediate: true },
      );
    });
  } catch {
    // 会话尚未就绪：保持当前板面，等下一次话题事实变化再绑定（不伪造归属）
  }
}

/* ------------------------------------------------------------------
 * #05 / #71：面板空间规则（纯函数在 v2/layout.ts，按实际可用宽度分档）
 * 宽窗允许任务面板与提交详情并排；窄窗明确切换（同一时间只显示最近打开的那一块）。
 * 聊天开合不受影响（唯一入口在输入区旁）；执行记录层级更高，不会被它们遮住。
 * ------------------------------------------------------------------ */
const viewportWidth = ref(typeof window === "undefined" ? 0 : contentViewport().width);
const panelSpace = computed(() => panelSpaceMode(viewportWidth.value));

/**
 * 「查看全部」：工具栏只发事件，视野由画布自己算（它知道可用区、遮挡与内容包围盒）。
 *
 * 用 window 事件而不是组件 ref：画布在 #board 插槽里，页面壳不持有它的实例；
 * 与既有的 qio:interactive:locate-card / locate-preview 同一个模式（显示态桥，不进板面状态）。
 */
function onViewAll(): void {
  window.dispatchEvent(new CustomEvent("qio:interactive:view-all"));
}
/* #40：任务面板打开时注册一层 Esc（非模态面板；关闭只收面板，不改任务状态）。 */
let disposeTaskEscape: (() => void) | null = null;
watch(
  () => store.tasksOpen,
  (open) => {
    if (open && !disposeTaskEscape) {
      disposeTaskEscape = registerEscapeLayer({
        id: "interactive-task-center",
        active: () => store.tasksOpen,
        onEscape: () => {
          store.closeTaskCenter();
          return true;
        },
      });
    } else if (!open && disposeTaskEscape) {
      disposeTaskEscape();
      disposeTaskEscape = null;
    }
  },
  { immediate: true },
);

/* ------------------------------------------------------------------
 * #20：整板读取失败的门禁与页面壳
 *
 * 事实来源由 store 统一提供（i-state）：boardLoadedOnce / boardReadOnly /
 * boardEditBlockedReason / retryBoardLoad；基线版本还没有这些字段时用
 * loadError + board 退回同一语义（有上次成功数据 = 只读展示；没有 = 首次失败）。
 * 失败期间编辑与提交由 store 拦截，页面再把画布 / 工具栏置 inert。
 * ------------------------------------------------------------------ */
interface BoardLoadExtras {
  boardLoadedOnce?: boolean;
  boardReadOnly?: boolean;
  boardEditBlockedReason?: string | null;
  retryBoardLoad?: () => Promise<boolean>;
}
const boardLoad = computed(() => store as unknown as BoardLoadExtras);
const boardReadOnly = computed(() => {
  const extra = boardLoad.value.boardReadOnly;
  if (typeof extra === "boolean") return extra;
  return Boolean(store.loadError) && Boolean(store.board);
});
const boardFirstLoadFailed = computed(
  () => Boolean(store.loadError) && !store.board && boardLoad.value.boardLoadedOnce !== true,
);
const boardBlockedReason = computed(
  () => boardLoad.value.boardEditBlockedReason || store.loadError || "",
);
const boardRetrying = ref(false);
async function retryBoardLoad(): Promise<void> {
  if (boardRetrying.value) return;
  boardRetrying.value = true;
  try {
    const retry = boardLoad.value.retryBoardLoad;
    if (typeof retry === "function") await retry();
    else await store.load();
  } finally {
    boardRetrying.value = false;
  }
}
function backToConversation(): void {
  if (router?.push) void router.push("/");
}

/* #07：任务读取失败只在任务入口标记（消息区不再重复同一条失败）。 */


/** 执行记录：唯一的新入口，查看确认材料、范围、操作、结果、失败与重试事实。 */
const recordIntent = ref<IntentView | null>(null);
/** 书签栏纯查看状态；由工具栏切换，不写板面、不产生意图。 */
const bookmarksOpen = ref(false);
/**
 * 底聊展开时的最大高度：消息区的顶边可以一直拉到板面顶部（全局栏下方），
 * 只留面板底部那 12px 边距 —— 2026-12-09 用户口径，不再强制露出 220px 板面。
 * 82 = 板面顶部在内容视口里的偏移（70 = 全局栏 + 间距）+ 面板底部边距 12。
 */
const CONVERSATION_TOP_INSET = 82;
function conversationMaxHeightFor(height: number): number {
  return Math.max(280, Math.floor(height - CONVERSATION_TOP_INSET));
}
const conversationMaxHeight = ref(
  typeof window === "undefined" ? 420 : conversationMaxHeightFor(contentViewport().height),
);
function syncConversationMaxHeight(): void {
  if (typeof window === "undefined") return;
  // #05 / #71：面板空间规则量的是实际可用宽度（内容视口），不是 window 外框。
  viewportWidth.value = contentViewport().width;
  // 对话浮在板面上：最高可以把顶边拉到板面顶部（全局栏下方），见 conversationMaxHeightFor。
  conversationMaxHeight.value = conversationMaxHeightFor(contentViewport().height);
  // R29-C：缩窗会让覆盖层几何失效 → 清掉覆盖层（导航已发生就停在目标话题，不退回旧板）。
  if (boardSwitch.activeRun) boardSwitch.cancel("resized");
}

/* ------------------------------------------------------------------
 * F02：意图视图只读 store（唯一维护位置）
 *
 * 页面不再自己持有第二份 intentViews：加载 / 失败 / 乱序 / 刷新全部由 store 统一负责，
 * 页面只做呈现与「重试读取」入口。
 * ------------------------------------------------------------------ */
const intentViews = computed(() => store.intentViews);
const intentReadFailed = computed(() => store.intentViewsLoadState === "error");
/*
 * #07：同一次任务读取失败只在任务入口标记，并在任务面板提供一处可重试错误。
 * 这里不再渲染重复的 intent-read-error 横幅（同一失败出现在两处会像两件事）。
 */

/** 意图层确认 / 恢复 / 拒绝之后的统一刷新入口（意图状态 + 执行记录一起更新）。 */
const intentRefreshBusy = ref(false);
async function refreshAfterIntentAction(): Promise<void> {
  if (intentRefreshBusy.value) return;
  intentRefreshBusy.value = true;
  try {
    await store.refreshAfterIntentAction();
  } finally {
    intentRefreshBusy.value = false;
  }
}

/* ------------------------------------------------------------------
 * F10：意图显示位置的权威状态（服务器位置 / 等待保存 / 保存失败分开）
 *
 * 页面不再整块回滚 intentDisplay，也不再用「本机缓存优先」覆盖服务器事实：
 * 每次保存按对象 + 操作版本归属，失败只回退这一张卡到这次操作前的位置。
 * ------------------------------------------------------------------ */
function displayStorageKey(): string {
  return "qio-interactive-intent-display:" + (store.board?.boardId ?? "board_default");
}
function readDisplayCache(): Record<string, IntentDisplayPoint> {
  try {
    const raw = localStorage.getItem(displayStorageKey());
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const next: Record<string, IntentDisplayPoint> = {};
    for (const [id, value] of Object.entries(parsed)) {
      if (!value || typeof value !== "object") continue;
      const point = value as { x?: unknown; y?: unknown };
      if (
        typeof point.x === "number" && Number.isFinite(point.x) &&
        typeof point.y === "number" && Number.isFinite(point.y)
      ) {
        next[id] = { x: point.x, y: point.y };
      }
    }
    return next;
  } catch {
    // 本机显示位置不可用不影响意图真实状态
    return {};
  }
}
function writeDisplayCache(cache: Record<string, IntentDisplayPoint>): void {
  try {
    localStorage.setItem(displayStorageKey(), JSON.stringify(cache));
  } catch {
    // 同上
  }
}

const displayAuthority = new IntentDisplayAuthority(readDisplayCache());
const displayOverrides = ref<Record<string, IntentDisplayPoint>>({});
const displayStates = ref<Record<string, { phase: string; error?: string | null }>>({});
const displayFailures = ref<{ intentId: string; error: string }[]>([]);

function publishDisplay(): void {
  const snapshot = displayAuthority.snapshot();
  displayOverrides.value = snapshot.overrides;
  const states: Record<string, { phase: string; error?: string | null }> = {};
  for (const [intentId, state] of Object.entries(snapshot.states)) {
    states[intentId] = { phase: state.phase, error: state.error };
  }
  displayStates.value = states;
  displayFailures.value = snapshot.failures;
  writeDisplayCache(displayAuthority.cacheSnapshot());
}

const intentDisplayError = computed(() => {
  if (!displayFailures.value.length) return "";
  const detail = displayFailures.value
    .map((item) => item.intentId + "：" + item.error)
    .join("；");
  return (
    "意图位置保存失败：" + detail +
    "（已回到这次操作前的位置，可以重新拖动；本机缓存不会覆盖服务器上更新的位置）"
  );
});

async function onIntentDisplayChange(payload: { intentId: string; x: number; y: number }): Promise<void> {
  const intentId = String(payload?.intentId ?? "");
  if (!intentId) return;
  const op = displayAuthority.begin(intentId, { x: payload.x, y: payload.y });
  publishDisplay();
  const boardId = store.board?.boardId;
  if (!boardId) {
    displayAuthority.fail(intentId, op, "板面身份还没准备好，位置只保存在本机");
    publishDisplay();
    return;
  }
  try {
    const result = await saveIntentDisplay(intentId, boardId, payload.x, payload.y);
    const accepted = (result as { display?: IntentDisplayPoint } | null)?.display ?? {
      x: payload.x,
      y: payload.y,
    };
    displayAuthority.settle(intentId, op, accepted);
  } catch (err) {
    displayAuthority.fail(intentId, op, (err as Error)?.message ?? "原因未知");
  }
  publishDisplay();
}

/**
 * 服务器读取到的意图视图是位置事实的来源：
 * 每次成功读取都用它更新权威位置（给了 display 就以服务器为准，已结束操作的临时位置随之下线）。
 */
watch(
  () => store.intentViews,
  (views) => {
    displayAuthority.applyServerViews(views);
    publishDisplay();
  },
);

/* ------------------------------------------------------------------
 * F05：恢复事项摘要来自 store（不再依赖 RecoveryPanel 是否挂载）
 * ------------------------------------------------------------------ */
const recoveryEntries = computed(() => {
  const entry = store.recoveryEntry;
  return [
    {
      ...RECOVERY_ENTRY_TEXT,
      id: "recovery",
      count: entry.count,
      tone: "warn" as const,
      visible: recoveryEntryVisible(entry.count) || entry.readFailed || entry.pending,
    },
  ];
});
const recoveryReadError = computed(() => (store.recoveryEntry.readFailed ? store.recoveryEntry.readError : ""));
const recoveryReadBusy = ref(false);
async function retryRecoveryRead(): Promise<void> {
  if (recoveryReadBusy.value) return;
  recoveryReadBusy.value = true;
  try {
    await store.refreshIntentFacts();
  } finally {
    recoveryReadBusy.value = false;
  }
}

/* ------------------------------------------------------------------
 * F02.6：切页返回 / 窗口回前台 / 断线恢复时重新核实（只读，不重复创建/执行）
 * ------------------------------------------------------------------ */
function onPageVisibility(): void {
  if (typeof document === "undefined") return;
  if (document.visibilityState !== "visible") return;
  void store.reverifyAfterResume();
}
function onOnline(): void {
  void store.reverifyAfterResume();
}

function openRecordById(intentId: string): void {
  const view = store.intentViews.find((item) => item.intent_id === intentId);
  if (view) recordIntent.value = view as IntentView;
}

/* ------------------------------------------------------------------
 * R29 卡片引用：卡片「相关对话」点一行 → 展开原板对话并按消息 id 定位。
 *
 * 画布只发显示态事件（与 locate-card / locate-preview 同一个约定），
 * 展开与定位放在页面壳的唯一会话实例上；失败只留一句可读说明，
 * 不假装已经定位成功。
 * ------------------------------------------------------------------ */
const conversationRef = ref<{
  revealMessage?: (messageId: string) => Promise<boolean>;
} | null>(null);
const revealMessageNote = ref("");
let revealNoteTimer: ReturnType<typeof setTimeout> | null = null;

function noteRevealFailure(text: string): void {
  revealMessageNote.value = text;
  if (revealNoteTimer) clearTimeout(revealNoteTimer);
  revealNoteTimer = setTimeout(() => {
    revealNoteTimer = null;
    revealMessageNote.value = "";
  }, 4000);
}

async function onRevealMessageEvent(event: Event): Promise<void> {
  const detail = (event as CustomEvent<{ messageId?: string }>).detail;
  const messageId = String(detail?.messageId ?? "").trim();
  if (!messageId) return;
  const conversation = conversationRef.value;
  if (!conversation || typeof conversation.revealMessage !== "function") {
    noteRevealFailure("没有找到互动对话，无法定位这条消息");
    return;
  }
  const found = await conversation.revealMessage(messageId);
  if (!found) noteRevealFailure("这条消息不在当前话题里，无法定位到它");
}

onMounted(() => {
  syncConversationMaxHeight();
  window.addEventListener("resize", syncConversationMaxHeight);
  document.addEventListener("visibilitychange", onPageVisibility);
  window.addEventListener("online", onOnline);
  window.addEventListener("offline", onOffline);
  // R29-C：D 的转场组件只在真正需要播放时按需加载（首屏不做额外动态 import，
  // 缺失时本地降级，不影响任何审批与导航）。
  // R29-C2：卡片「相关对话」定位（沿用 locate-card 的显示态事件约定）
  window.addEventListener("qio:interactive:reveal-message", onRevealMessageEvent as EventListener);
  publishDisplay();
  void store.load().then(() => {
    displayAuthority.applyServerViews(store.intentViews);
    publishDisplay();
    // 页面事实先落地，再订阅会话话题（避免两个初始化互相打断）。
    subscribeTopicSession();
  });
});
onBeforeUnmount(() => {
  window.removeEventListener("resize", syncConversationMaxHeight);
  document.removeEventListener("visibilitychange", onPageVisibility);
  window.removeEventListener("online", onOnline);
  window.removeEventListener("offline", onOffline);
  // R29-C：离开页面清掉覆盖层与等待（不写回旧话题：导航事实仍在 session）
  cancelSwitch("page_left");
  // R29-C2：离开页面清理定位说明与监听
  window.removeEventListener("qio:interactive:reveal-message", onRevealMessageEvent as EventListener);
  if (revealNoteTimer) clearTimeout(revealNoteTimer);
  topicSessionScope.stop();
  // F02.7：离开互动页时停掉轮询与监听（重新进入时 load() 会重新核实）
  store.disposePageRuntime();
});

/**
 * 第三轮返修 2：当前轮第一段可见回复到达时，展开对话并直接显示该轮回复。
 *
 * 只把「当前消息 + 当前话题」交给 store：板面 / 话题 / 轮次与「同一轮只展开一次」
 * 的判定都在 store 内（不在这里另写一套）。轻量签名避免每条流式片段深遍历整段历史。
 */
watch(
  () => {
    const messages = session.messages;
    let lastAssistant: (typeof messages)[number] | undefined;
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      if (messages[index]?.role === "assistant") {
        lastAssistant = messages[index];
        break;
      }
    }
    return [
      messages.length,
      lastAssistant?.id ?? "",
      lastAssistant?.content?.length ?? 0,
      session.currentTopicId ?? "",
    ] as const;
  },
  () => {
    store.noteConversationMessages(session.messages, session.currentTopicId);
  },
  { immediate: true },
);

/* ------------------------------------------------------------------
 * 独立材料预览（PDF 04）
 *
 * 卡片只发真实身份（boardId + cardId + attachmentId），页面挂唯一宿主；
 * 与聊天侧 previewBridge 完全分开。关闭后把焦点还给原卡（画布 expose 的 focusCard），
 * 阅读位置交给既有 store.savePreviewPosition（按附件 + 文件版本归属，不写板面状态）。
 * ------------------------------------------------------------------ */
interface MaterialPreviewRequest {
  boardId: string;
  cardId: string;
  attachmentId: string | null;
}
interface MaterialPreviewPosition {
  attachmentId: string;
  version: string;
  position: PreviewPosition;
}
const canvasRef = ref<InstanceType<typeof BoardCanvas> | null>(null);
const materialPreviewRequest = ref<MaterialPreviewRequest | null>(null);

function onMaterialPreview(payload: MaterialPreviewRequest): void {
  if (!payload || !payload.boardId || !payload.cardId) return;
  materialPreviewRequest.value = {
    boardId: payload.boardId,
    cardId: payload.cardId,
    attachmentId: payload.attachmentId ?? null,
  };
}

function closeMaterialPreview(): void {
  const request = materialPreviewRequest.value;
  materialPreviewRequest.value = null;
  if (!request) return;
  // 等宿主卸载后再把焦点还给原卡，避免焦点被即将消失的关闭按钮抢回。
  void nextTick(() => {
    canvasRef.value?.focusCard?.(request.cardId);
  });
}

function onMaterialPreviewPosition(item: MaterialPreviewPosition): void {
  const request = materialPreviewRequest.value;
  if (!request || !item) return;
  void store.savePreviewPosition(request.cardId, item);
}

const boardSize = computed(() => {
  const state = store.board;
  if (!state) return "";
  const cards = state.cards.filter((card) => !card.deleted).length;
  if (!cards) return "";
  const groups = state.groups.filter((group) => !group.deleted).length;
  const links = state.links.filter((link) => !link.deleted).length;
  const parts = [cards + " 张卡片"];
  if (groups) parts.push(groups + " 个组");
  if (links) parts.push(links + " 条关系");
  return parts.join(" · ");
});
</script>

<template>
  <div class="interactive" :data-im-panel-space="panelSpace">
    <!-- 互动页的搜索 + 唯一保存状态：Teleport 到 WindowChrome 的挂载点。 -->
    <InteractiveChromeTools />
    <!-- 统一审批：互动页恰好一套；入口由输入区事项行第⑤项提供，不再另挂浮动入口。 -->
    <UnifiedApprovalLayer :show-memory="false" />
    <!-- F01：保存前影响确认的唯一承接界面（与统一审批共用「同时只有一个阻塞面」规则） -->
    <ImpactConfirmLayer />

    <!-- PDF 04：独立材料阅读区（卡片保持文件摘要；关闭后焦点回原卡） -->
    <div
      v-if="materialPreviewRequest"
      class="im-material-preview-layer"
      data-im="material-preview-layer"
      @click.self="closeMaterialPreview"
    >
      <MaterialPreviewHost
        :request="materialPreviewRequest"
        @close="closeMaterialPreview"
        @position="onMaterialPreviewPosition"
      />
      <p v-if="store.previewPositionError" class="im-material-preview-error" role="status">
        阅读位置没有保存：{{ store.previewPositionError }}
      </p>
    </div>

    <InteractiveWorkspace :bookmarks-open="bookmarksOpen">
      <template #board>
        <div
          ref="stageEl"
          class="im-board-stage"
          data-im="interactive-stage"
          :class="{ 'is-switching': switchActive }"
          :aria-busy="switchActive ? 'true' : undefined"
          :data-switch-phase="switchActive ? switchPhase : undefined"
          :data-topic-id="boundTopicIdValue || undefined"
          :data-board-id="boundBoardIdValue || undefined"
          :tabindex="switchActive ? -1 : undefined"
        >
          <BoardCanvas
            ref="canvasRef"
            :inert="boardReadOnly || switchActive || undefined"
            @material-preview="onMaterialPreview"
          >
            <template #overlay="{ scale, width, height }">
              <IntentLayer
                v-if="intentViews.length"
                :views="intentViews"
                :board-id="store.board?.boardId ?? ''"
                :width="width"
                :height="height"
                :scale="scale"
                :display-overrides="displayOverrides"
                :display-states="displayStates"
                :facts-stale="intentReadFailed"
                :facts-error="store.intentViewsLoadError"
                :disabled="store.saveStatus === 'saving'"
                @display-change="onIntentDisplayChange"
                @refresh="refreshAfterIntentAction"
                @open-record="recordIntent = $event"
              />
            </template>
          </BoardCanvas>

          <!-- 板面 HUD：板面名 / 数量 / 真实理解状态 / 旧能力入口；不再占一条标题栏。 -->
          <div class="im-board-hud" :inert="switchActive || undefined">
            <div class="im-hud-left">
              <h1 class="im-title">互动板面</h1>
              <span v-if="boardSize" class="im-count" data-im="board-counts">{{ boardSize }}</span>
            </div>
            <div class="im-hud-right">
              <span
                v-if="store.submissionStage === 'idle'"
                class="im-note"
                data-im="not-connected"
                v-qio-tip="'保存只落库、不调用模型；提交之后 QIO 才会读取本次互动材料的内容并开始理解'"
              >
                还没有提交给 QIO
              </span>
              <button
                v-if="store.previewExpandedCount"
                class="im-chip"
                type="button"
                data-im="collapse-previews"
                @click="store.collapseAllPreviews()"
              >收起预览（{{ store.previewExpandedCount }}）</button>
            </div>
          </div>

          <ExecutionRecordPanel
            v-if="recordIntent"
            :intent="recordIntent"
            :board-id="store.board?.boardId ?? ''"
            :open="true"
            @close="recordIntent = null"
          />

          <!-- 「相关对话」定位失败时的一句可读说明（成功不提示；几秒后自动消失） -->
          <p
            v-if="revealMessageNote"
            class="im-reveal-note"
            role="status"
            data-im="reveal-message-note"
          >{{ revealMessageNote }}</p>

          <!-- 悬浮对话：板面保持完整高度；工具栏与输入区固定在对话卡底部，消息向上展开。 -->
          <div class="im-floating-chat" data-im="floating-chat" :inert="switchActive || undefined">
            <div class="im-conversation-slot">
              <SaveFailureBanner />
              <InteractiveConversation
                ref="conversationRef"
                v-model:expanded="store.chatOpen"
                :binding="store.chatBinding"
                :max-height="conversationMaxHeight"
                :auto-collapse-on-board-action="true"
                :extra-entries="recoveryEntries"
              >
                <template #toolbar>
                  <BoardToolbar
                    rail
                    floating
                    :inert="boardReadOnly || switchActive || undefined"
                    :bookmarks-open="bookmarksOpen"
                    @toggle-bookmarks="bookmarksOpen = !bookmarksOpen"
                    @view-all="onViewAll"
                  />
                </template>
                <template #extra-panel="{ id }">
                  <!-- F05：面板只在被点开时挂载，因此它一挂载就是「正在查看」：
                       加载不再依赖消息区是否展开（对话收起时同样能读到真实事项）。 -->
                  <RecoveryPanel
                    v-if="id === 'recovery'"
                    :board-id="store.board?.boardId ?? ''"
                    :active="true"
                    @recovered="refreshAfterIntentAction"
                  />
                </template>
              </InteractiveConversation>
            </div>
          </div>

          <!-- 新链有 IntentView 时由 IntentLayer 接管；旧托盘只服务于旧链兼容记录。 -->

          <!-- #20：首次读取失败（没有上次成功数据）：整页明确失败，给「重试」「返回对话」。 -->
          <div
            v-if="boardFirstLoadFailed"
            class="im-load-failed"
            data-im="board-load-failed"
            role="alert"
          >
            <p class="im-load-failed-title serif">板面没有读取出来</p>
            <p class="im-load-failed-text">首次读取失败。失败期间不会对旧板面发起编辑或提交。</p>
            <div class="im-load-failed-actions">
              <button class="im-chip" type="button" data-im="board-load-retry" :disabled="boardRetrying" @click="retryBoardLoad">
                {{ boardRetrying ? "重试中…" : "重试" }}
              </button>
              <button class="im-chip" type="button" data-im="board-load-back" @click="backToConversation">返回对话</button>
            </div>
          </div>

          <!-- 页面级说明：多个失败可能同时成立，这里纵向堆叠，不能互相遮挡 / 抢点击。 -->
          <div class="im-notices" data-im="board-notices">
            <!-- #20：有上次成功数据 → 只读展示 + 重试；失败期间编辑与提交被停用。 -->
            <p v-if="boardReadOnly" class="im-notice err" role="alert" data-im="load-error">
              板面读取失败，当前只读展示上次成功读取的内容{{ boardBlockedReason ? "（" + boardBlockedReason + "）" : "" }}
              <button class="im-link" type="button" data-im="board-retry" :disabled="boardRetrying" @click="retryBoardLoad">
                {{ boardRetrying ? "重试中…" : "重试" }}
              </button>
            </p>
            <!-- F06 / #07：意图读取失败保留旧内容；同一次失败只在任务入口 + 任务面板各出现一次，
                 这里不再重复一条横幅（重试入口在任务面板内）。 -->
            <p v-if="recoveryReadError" class="im-notice warn" role="status" data-im="recovery-read-error">
              恢复事项读取失败：{{ recoveryReadError }}
              <button class="im-link" type="button" data-im="recovery-retry" :disabled="recoveryReadBusy" @click="retryRecoveryRead">
                {{ recoveryReadBusy ? "读取中…" : "重试读取" }}
              </button>
            </p>
            <p v-if="intentDisplayError" class="im-notice warn" role="status" data-im="intent-display-error">
              {{ intentDisplayError }}
            </p>
            <p v-if="store.recoverNotice.length" class="im-notice warn" role="status" data-im="recover-notice">
              上次没有结束的任务已经暂停（{{ store.recoverNotice.length }} 项）：重新打开不会自动继续，需要你确认后才会开始。
            </p>
            <p v-if="submitSuccessNote" class="im-notice" role="status" data-im="submit-success-note">
              {{ submitSuccessNote }}
            </p>
            <p v-if="submitNotice" class="im-notice" :class="submitNotice.tone" role="status" data-im="submit-notice">
              {{ submitNotice.text }}
            </p>

          </div>

          <!--
            R29-C：话题转场覆盖层（D 的 BoardTopicTransition，契约 §5）。
            只覆盖「板面舞台」这一块：统一审批层在舞台之外，审批入口不会被转场挡住。
            没有该组件时（本分支 / 降级）不渲染，收口仍等真实目标板加载。
          -->
          <div
            v-if="switchActive && transitionRenderer"
            class="im-switch-overlay"
            data-im="board-switch-overlay"
          >
            <component
              :is="transitionRenderer"
              :run="boardSwitch.activeRun"
              :source-el="stageEl"
              :target-title="switchTargetTitle"
              :target-ready="targetReadyForTransition"
              @complete="onTransitionComplete"
              @cancel="onTransitionCancel"
              @phase="onTransitionPhase"
            />
          </div>

          <!--
            转场阶段 / 目标板加载 / 失败重试：只用真实状态说话。
            失败时覆盖层保留、位置停在目标话题（session 已接受），重试只重做「读目标板」。
          -->
          <div
            v-if="switchActive"
            class="im-switch-status"
            data-im="board-switch-status"
            role="status"
            aria-live="polite"
            :data-switch-phase="switchPhase"
          >
            <span class="im-switch-phase mono" data-im="board-switch-phase-text">{{ switchStageText }}</span>
            <span v-if="switchBusy" class="im-switch-busy" data-im="board-switch-busy">
              正在读取目标话题的板面…
            </span>
            <template v-if="switchError">
              <span class="im-switch-error" role="alert" data-im="board-switch-error">{{ switchError }}</span>
              <button
                class="im-link"
                type="button"
                data-im="board-switch-retry"
                :disabled="switchBusy"
                @click="retrySwitch"
              >
                {{ switchBusy ? "重试中…" : "重试加载目标板面" }}
              </button>
            </template>
          </div>
        </div>
      </template>

      <template #bookmarks>
        <InteractiveBookmarks @close="bookmarksOpen = false" />
      </template>

    </InteractiveWorkspace>
  </div>
</template>

<style scoped>
/* 定位失败说明：一条安静的提示，不遮挡板面交互，也不假装定位成功 */
.im-reveal-note {
  position: absolute;
  left: 50%;
  bottom: calc(var(--sp-6) * 2);
  transform: translateX(-50%);
  z-index: 5;
  margin: 0;
  max-width: min(560px, calc(100vw - var(--sp-6)));
  padding: var(--sp-1) var(--sp-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  font-size: var(--fs-xs);
  box-shadow: var(--shadow-2);
  overflow-wrap: anywhere;
  pointer-events: none;
}
.interactive {
  position: relative;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--bg-base);
  color: var(--text-primary);
  font-family: var(--sans);
}
/* 独立材料预览层：只遮住互动页内容区（全局栏在更高层，窗口按钮仍可用）。 */
.im-material-preview-layer {
  position: absolute;
  inset: 0;
  z-index: calc(var(--im-z-dialog) + 22);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  min-width: 0;
  min-height: 0;
  background: var(--bg-overlay);
  backdrop-filter: blur(2px);
  -webkit-backdrop-filter: blur(2px);
}
.im-material-preview-layer > :deep(.material-preview) {
  width: min(900px, 100%);
  height: min(78vh, 720px);
}
.im-material-preview-error {
  position: absolute;
  left: 50%;
  bottom: 18px;
  transform: translateX(-50%);
  max-width: min(900px, calc(100% - 48px));
  margin: 0;
  padding: 6px 12px;
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated);
  color: var(--danger);
  font-size: var(--fs-sm);
}
/* 悬浮在板面上的对话：板面不被压缩；只有对话卡与工具栏接收指针。 */
.im-floating-chat {
  position: absolute;
  left: 50%;
  bottom: 12px;
  transform: translateX(-50%);
  /* 浮在板面卡片工具栏之上；审批对话框仍由统一层/Teleport 处理。 */
  z-index: calc(var(--im-z-dialog) + 20);
  /* 2026-11 底部操作区：对话卡与消息列/输入胶囊同轴（860），线框才真正包住左右操作按钮。 */
  width: min(calc(100% - 24px), 860px);
  min-width: 0;
  pointer-events: none;
}
.im-floating-chat > .im-conversation-slot {
  pointer-events: auto;
}
/*
  互动模式底部操作区（2026-11）：
  - 线框 / 玻璃 / 常驻把手 / 操作行 / 胶囊的视觉都在 InteractiveConversation 内部；
  - 页面只给这个浮层定位、宽度与指针事件，不再给工具栏套整条胶囊、也不再有独立的收起条。
*/
.im-floating-chat :deep(.ic) {
  padding: 0;
  border: 0;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
  backdrop-filter: none;
}
@media (max-width: 700px) {
  .im-floating-chat {
    bottom: 8px;
    width: calc(100% - 12px);
  }
}
/* ------------------------------------------------------------------
 * R29-C：话题转场覆盖层与阶段说明
 *
 * 覆盖层只压在板面舞台上（审批层在舞台之外，不被遮住）；它不可交互，
 * 板面 / HUD / 输入区在转场期间由 inert 停用，结束后焦点回到目标输入框。
 * 层级：高于对话卡（+20）与执行记录（+24/25），低于统一审批 / 影响确认（+30）。
 * ------------------------------------------------------------------ */
.im-switch-overlay {
  position: absolute;
  inset: 0;
  z-index: calc(var(--im-z-dialog) + 26);
  pointer-events: none;
}
.im-switch-status {
  position: absolute;
  left: 50%;
  top: 12px;
  transform: translateX(-50%);
  z-index: calc(var(--im-z-dialog) + 27);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  justify-content: center;
  gap: var(--sp-2);
  max-width: min(720px, calc(100vw - 32px));
  padding: var(--sp-2) var(--sp-4);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  pointer-events: auto;
  overflow-wrap: anywhere;
}
.im-switch-phase {
  color: var(--text-secondary);
}
.im-switch-busy {
  color: var(--text-muted);
}
.im-switch-error {
  color: var(--danger);
}
/* 转场期间舞台整体的指针语义：board / HUD / 输入已经 inert，这里只表达「正在处理」。 */
.im-board-stage.is-switching {
  cursor: progress;
}
.im-board-stage.is-switching:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -2px;
}
/* 板面槽内舞台：现有 BoardCanvas 的定位祖先。 */
.im-conversation-slot {
  width: 100%;
  min-width: 0;
}
/* #07：任务入口的读取失败标记（只加一个小点，不改按钮宽度与排列）。 */
.im-entry-err {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 13px;
  height: 13px;
  margin-left: 4px;
  border-radius: 50%;
  background: var(--danger);
  color: var(--bg-base);
  font-size: 9px;
  font-weight: 700;
  line-height: 1;
}
/* #20：首次读取失败的整页提示（居中浮层，不遮住任务入口与聊天输入）。 */
.im-load-failed {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  z-index: calc(var(--im-z-dialog) + 5);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  width: min(420px, calc(100% - 32px));
  padding: var(--sp-4);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-2);
  pointer-events: auto;
}
.im-load-failed-title { margin: 0; font-size: var(--fs-base); color: var(--text-strong); }
.im-load-failed-text { margin: 0; font-size: var(--fs-xs); color: var(--text-secondary); line-height: 1.7; }
.im-load-failed-actions { display: flex; flex-wrap: wrap; gap: var(--sp-2); }

.im-board-stage {
  position: relative;
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  height: 100%;
}
/* HUD 是轻量浮层，不占布局、不形成第二条标题栏。 */
.im-board-hud {
  position: absolute;
  top: 52px;
  left: 12px;
  right: 12px;
  z-index: 30;
  display: flex;
  align-items: flex-start;
  justify-content: flex-end;
  gap: var(--sp-3);
  pointer-events: none;
}
/* FU6：任务入口钉在板面右上角（HUD 只留状态；拖动/滚动不带走它）。 */
.im-board-corner {
  position: absolute;
  top: 10px;
  right: 10px;
  /* 高于板面自身的标题/提示层，否则上半个按钮会被那条白带盖住 */
  z-index: 60;
  pointer-events: auto;
}
@media (max-width: 900px) {
  .im-board-corner { top: 8px; right: 8px; }
}
/* 板面名让位给全局栏；HUD 只保留真实状态与旧能力入口，避免压住组标题。 */
.im-hud-left,
.im-hud-right {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  min-width: 0;
  pointer-events: auto;
}
.im-hud-left { display: none !important; }
.im-hud-left {
  padding: 5px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}
.im-title {
  margin: 0;
  font-family: var(--serif);
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-strong);
  white-space: nowrap;
}
.im-count {
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  font-family: var(--mono);
  white-space: nowrap;
}
.im-note {
  max-width: min(340px, 38vw);
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  border-bottom: 1px dashed var(--border-subtle);
  white-space: nowrap;
  cursor: help;
}
.im-note.tone-open { color: var(--link); }
.im-note.tone-waiting { color: var(--warning); }
.im-note.tone-active { color: var(--accent); }
.im-note.tone-settled { color: var(--text-secondary); }
.im-note.tone-problem { color: var(--danger); }
.im-chip {
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  padding: 4px 9px;
  cursor: pointer;
  white-space: nowrap;
}
.im-chip:hover { color: var(--text-strong); border-color: var(--accent); }
.im-chip:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.im-link {
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--link);
  background: none;
  border: none;
  padding: 0;
  cursor: pointer;
}
/* 页面级说明容器：多个失败可能同时成立，纵向堆叠，互不遮挡点击。 */
.im-notices {
  position: absolute;
  left: 50%;
  transform: translateX(-50%);
  top: 58px;
  z-index: 6;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  width: max-content;
  max-width: min(720px, calc(100vw - 32px));
  pointer-events: none;
}
.im-notice {
  margin: 0;
  padding: var(--sp-2) var(--sp-4);
  border-radius: var(--qio-ui-radius);
  font-size: var(--fs-sm);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  box-shadow: var(--shadow-1);
  pointer-events: auto;
  max-width: 100%;
  overflow-wrap: anywhere;
}
.im-notice.err { color: var(--danger); }
.im-notice.warn { color: var(--warning); }
@media (max-width: 900px) {
  .im-count { display: none; }
  .im-board-hud { top: 50px; left: 8px; right: 8px; }
  .im-hud-right { gap: 4px; }
  .im-note { display: none; }
  .im-hud-right {
    flex-wrap: wrap;
    justify-content: flex-end;
    max-width: calc(100vw - 32px);
    gap: 4px;
  }
  .im-chip { padding: 3px 7px; font-size: 10px; }
}
</style>