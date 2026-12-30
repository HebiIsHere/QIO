<script setup lang="ts">
/**
 * 顶部全局栏（窗口层）—— 无边框窗口（tauri.conf.json: `decorations: false`）的页眉。
 *
 * 对话页与互动页**共用同一条全局栏**（互动页 v2 契约 §2.1）：同一张圆角栏、同一份品牌
 * （轨道标志 + PERSONAL AGENT）、同一个设置入口与同一组窗口控制。互动页因此不再需要
 * 自己再画一条窗口标题栏。
 *
 * 这里承担五件事：
 * 1. 可拖拽面（窗口没有系统标题栏，拖窗口只能靠它）；
 * 2. 最小化 / 最大化还原 / 关闭三个窗口按钮（Tauri 语义保持原样，R9 会替换关闭/托盘实现）；
 * 3. 上下文（轨道标志 + 当前话题；设置页显示「设置」；历史接续片段只读跟在话题后）；
 * 4. 设置入口（对话 / 互动页显示；打开现有完整设置页，返回时各 store 保留草稿/附件/阅读位置）；
 * 5. 互动页的 `#qio-interactive-chrome-extra` 挂载点（搜索 / 保存状态由互动页 Teleport 进来，
 *    位于品牌与设置之间；对话页不渲染它，现有视觉不回退）。
 *
 * 拖拽面与按钮是**兄弟节点**而不是父子：Tauri 的拖拽区按命中元素判定，
 * 按钮/挂载点若在拖拽面内部，点击就会先被拖拽逻辑截走（不同版本判定 `hasAttribute`
 * 或 `closest` 的行为还不一致），拆开两种判定都安全。字标同理：pointer-events 关掉，
 * 点在字标上也还能拖窗口。
 *
 * 高度：对话页与互动页都需要一条真正放得下字标、设置入口与顶栏控件的全局栏，所以在这两个
 * 路由把 `--titlebar-height` 调高（documentElement 内联变量），离开时恢复。其他页面的
 * 标题条高度、定位与交互完全不变。
 *
 * R9 §11（W5）：关闭按钮**不自己判断行为**，而是发窗口关闭请求（`window.close()`）——
 * 由壳在 CloseRequested 里按 ui.close_behavior 执行：tray 直接 hide、quit 直接退出，
 * ask 才发 `qio://close-requested` 回来让前端弹确认框。这一层只承担 ask 的 UI，
 * 外观（品牌 / 设置入口 / 全局栏高度）用页面线 v2 的版本。
 *
 * 真机 install_e2e 的教训：关闭行为不能依赖前端是否还能正常 invoke / 读设置 ——
 * 前端启动握手异常时点 X 必须仍有反应（壳侧独立执行）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import router from "../router";
import brandLogo from "../assets/qio-orbit-logo.png";
import PermissionModeText from "./security/PermissionModeText.vue";
import { useUiStore } from "../stores/ui";
import { useUpdaterStore } from "../stores/updater";
import { useModalArbiterStore } from "../stores/modalArbiter";
import { useSessionStore } from "../stores/session";
import { useNotificationsStore } from "../stores/notifications";
import QIcon from "./ui/QIcon.vue";
import GlobalIssueEntry from "./feedback/GlobalIssueEntry.vue";
import ConversationModeSwitch from "./conversation/ConversationModeSwitch.vue";
import { vQioTip } from "../composables/useQioTip";
import { useQuitFlow } from "../composables/useQuitFlow";
import { CLOSE_BEHAVIOR_OPTIONS, abortQuitPreparation, type CloseBehavior } from "../services/quitGuard";
import {
  ackCloseRequest,
  cancelCloseRequest,
  listenCaptionHover,
  listenShellEvent,
  listenWindowState,
  requestClose,
  setHitRegions,
  type QioHitRegions,
  type WindowRectPx,
} from "../services/desktop";
import { currentWindowFrameState } from "../composables/useWindowFrame";
import { frameInsetPx, windowRadiusPx } from "../utils/windowFrame";

/** @tauri-apps/api/window 里我们真正用到的那几个方法（只声明用到的部分，便于测试替身）。 */
interface ShellWindow {
  minimize(): Promise<void>;
  toggleMaximize(): Promise<void>;
  close(): Promise<void>;
  isMaximized(): Promise<boolean>;
  onResized(handler: () => void): Promise<() => void>;
}

/** 全局栏（对话页与互动页共用）的标题条高度：8px 外边距 + 52px 圆角栏 + 10px 呼吸，给下方卡片留出同一条顶线。 */
const GLOBAL_BAR_TITLEBAR_HEIGHT = "70px";

function tauriInternals(): unknown {
  return (globalThis as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__;
}

/** 是否在 Tauri 壳里。浏览器开发预览（IAB）里没有它，此时不画窗口按钮：
 *  画了也点不动 —— 那正是「看起来能用、其实不能用」。 */
const inShell = ref(false);
const maximized = ref(false);
const ui = useUiStore();

/** 关闭确认框（仅在关闭行为 = ask 时出现）。 */
const askOpen = ref(false);
/**
 * 壳当前等待答复的关闭请求 ID（qio://close-requested -> { request_id }）。
 *
 * 一个真实关闭请求只有一个稳定 ID：重复的 X / Alt+F4 复用同一个 ID，前端据此只显示
 * 一个确认框；回执与取消都必须带回同一个 ID —— 旧 ID 的 ACK/取消结果永远不能影响
 * 已经换上的新请求。旧壳没有该字段时为 null（兼容路径）。
 */
const currentCloseRequestId = ref<string | null>(null);
const rememberChoice = ref(false);

/* ---- 关闭请求 ID 的墓碑与代次（#12） ---- */
const ENDED_CLOSE_REQUEST_LIMIT = 32;
const endedCloseRequestIds: string[] = [];

/** 记一条墓碑（重复记时移到最新，超出上限丢最旧的）。 */
function rememberEndedCloseRequest(requestId: string | null): void {
  if (!requestId) return;
  const existing = endedCloseRequestIds.indexOf(requestId);
  if (existing >= 0) endedCloseRequestIds.splice(existing, 1);
  endedCloseRequestIds.push(requestId);
  if (endedCloseRequestIds.length > ENDED_CLOSE_REQUEST_LIMIT) {
    endedCloseRequestIds.splice(0, endedCloseRequestIds.length - ENDED_CLOSE_REQUEST_LIMIT);
  }
}

function isEndedCloseRequest(requestId: string | null): boolean {
  return requestId !== null && endedCloseRequestIds.includes(requestId);
}

/** 最近一次到达、且当时还不算结束的关闭请求 ID（事件代次的最新项）。 */
let latestCloseRequestId: string | null = null;

/** 把焦点拉回已打开的确认框（同一 ID 重复到达 / 新 ID 替换时用，不重复开框）。 */
async function focusCloseAsk() {
  await nextTick();
  if (!askOpen.value) return;
  askCancelRef.value?.focus();
  const root = askDialogRef.value;
  if (root && typeof root.scrollIntoView === "function") {
    root.scrollIntoView({ block: "nearest" });
  }
}

/* ---- 0.3.2 命中区上报需要的 DOM（物理 px 几何从这里量） ---- */
const chromeRoot = ref<HTMLElement | null>(null);
const dragSurface = ref<HTMLElement | null>(null);
const btnMin = ref<HTMLButtonElement | null>(null);
const btnMax = ref<HTMLButtonElement | null>(null);
const btnClose = ref<HTMLButtonElement | null>(null);
/** max 按钮的 hover（overlay 覆盖后 DOM :hover 不触发，由 qio://caption-hover 驱动） */
const maxHovered = ref(false);

/* ------------------------------------------------------------------
 * 退出流程协调（状态机 / 保存准备 / 壳事件 / 输入冻结 / SSE 暂停 / 状态对账）
 * 见 composables/useQuitFlow.ts；这里只保留标题条 UI 与关闭询问。
 * ------------------------------------------------------------------ */
const {
  chromeFailure,
  stage: quitStage,
  busyVisible: quitBusyVisible,
  frozen: quitFrozen,
  panelText: quitPanelText,
  forceAvailable: quitForceAvailable,
  forceConfirmOpen,
  forcePending,
  continueWaitPending,
  beginUserQuit,
  handleContinueWait,
  requestForceQuit,
  cancelForceQuit,
  confirmForceQuit,
  onShellQuitPrepare,
  onShellQuitRequested,
  onShellQuitFailed,
  onShellQuitAborted,
  isQuitInteractiveTarget,
  closeRequestIdOf,
  disposeQuitFlow,
} = useQuitFlow(chromeRoot);
const session = useSessionStore();
const updater = useUpdaterStore();
const arbiter = useModalArbiterStore();
/** 关闭询问在仲裁器里的稳定身份（最高优先级 close-ask）。 */
const CLOSE_ASK_ID = "qio-close-ask";
/** 后台发现更新：只在设置入口留一个小标记（不弹通知、不自动打开更新内容）。 */
const updateAvailable = computed(() => updater.hasUpdate);
const settingsLabel = computed(() =>
  updateAvailable.value ? "设置（有可用更新）" : "设置",
);

/** 是否共用这条全局栏：对话页、互动页与设置页（其余页的页眉保持原样）。 */
const hasGlobalBar = computed(() => {
  const name = router.currentRoute.value.name;
  return name === "conversation" || name === "interactive" || name === "settings";
});

/** 互动页专属：搜索 / 保存状态的顶栏挂载点，对话页不渲染（现有视觉不回退）。 */
const isInteractive = computed(() => router.currentRoute.value.name === "interactive");

/** 设置页专属：顶栏中部的「搜索设置」输入框挂载点。 */
const isSettings = computed(() => router.currentRoute.value.name === "settings");

/**
 * 全局栏左侧的上下文（2026-12-10 用户定稿）：
 * - 设置页显示「设置」；
 * - 对话 / 互动（含星球覆盖层）显示当前话题；
 * - 品牌只保留轨道标志，不再显示 PERSONAL AGENT 单词。
 * 这里是**只读展示**，不做任何点击交互（拖动面因此不受影响）。
 */
const contextTitle = computed(() => {
  if (isSettings.value) return "设置";
  const name = String(session.topicName ?? "").trim();
  if (name) return name;
  return session.currentTopicId ? "当前话题" : "默认话题";
});

/** 历史接续片段在全局栏最多显示多少个字符（超出用省略号；不提供任何交互）。 */
const CONTINUATION_DISPLAY_LIMIT = 18;
/**
 * 历史接续片段（只读）：只在**对话模式**显示，互动模式与设置页不显示。
 * 已登记接续优先，其次是「当前位置停在历史片段」；没有就说没有，不占位。
 */
const continuationFullTitle = computed(() => {
  if (isInteractive.value || isSettings.value) return "";
  const pendingTitle = String(session.pendingContinuation?.sourceTitle ?? "").trim();
  if (pendingTitle) return pendingTitle;
  if (session.anchorHistoric) {
    const anchorTitle = String(session.anchorFragment?.title ?? "").trim();
    if (anchorTitle) return anchorTitle;
  }
  return "";
});
const continuationTitle = computed(() => {
  const full = continuationFullTitle.value;
  if (!full) return "";
  return full.length > CONTINUATION_DISPLAY_LIMIT
    ? full.slice(0, CONTINUATION_DISPLAY_LIMIT) + "…"
    : full;
});

let shell: ShellWindow | null = null;
/** 壳事件 / 窗口通道的取消订阅：卸载时统一释放；晚到的订阅在登记时立即取消。 */
const shellUnlisteners: Array<() => void> = [];
function trackShellUnlisten(off: () => void): void {
  if (disposed) off();
  else shellUnlisteners.push(off);
}
let chromeResizeObserver: ResizeObserver | null = null;
let chromeMutationObserver: MutationObserver | null = null;
let disposed = false;
/** 进入对话页前 documentElement 上的内联标题条高度（离开时原样恢复）。 */
let previousTitlebarHeight: string | null = null;
let previousTitlebarPriority = "";

async function syncMaximized() {
  if (!shell) return;
  try {
    maximized.value = await shell.isMaximized();
  } catch {
    // 读不到就保持上一次的样子：图标不准比按钮失灵轻得多
  }
}

async function run(action: "minimize" | "toggleMaximize") {
  if (!shell) return;
  try {
    await shell[action]();
    await syncMaximized();
  } catch (err) {
    // 不静默：窗口按钮失灵时至少要留下可查的原因（多半是 capabilities 少了权限）
    console.error("[qio] 窗口操作 " + action + " 失败", err);
  }
}

function openSettings() {
  if (!hasGlobalBar.value) return;
  void router.push({ name: "settings" });
}

/**
 * 只在共用全局栏的路由（对话 / 互动）加高标题条。
 *
 * 直接改 documentElement 的内联变量：App.vue 的 padding-top 与自家 height 读同一个
 * 令牌，两边自动一致；两个路由之间切换不闪动（高度相同），离开到设置/星球等页面时
 * 恢复原值。
 */
function applyGlobalBarChrome(on: boolean) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (on) {
    if (previousTitlebarHeight === null) {
      previousTitlebarHeight = root.style.getPropertyValue("--titlebar-height");
      previousTitlebarPriority = root.style.getPropertyPriority("--titlebar-height");
    }
    root.style.setProperty("--titlebar-height", GLOBAL_BAR_TITLEBAR_HEIGHT);
    return;
  }
  if (previousTitlebarHeight === null) return;
  if (previousTitlebarHeight) {
    root.style.setProperty("--titlebar-height", previousTitlebarHeight, previousTitlebarPriority);
  } else {
    root.style.removeProperty("--titlebar-height");
  }
  previousTitlebarHeight = null;
  previousTitlebarPriority = "";
}

watch(
  hasGlobalBar,
  (value) => {
    applyGlobalBarChrome(value);
    /* 标题条高度 32↔70 会改变拖拽面与按钮矩形：布局落地后重新上报 */
    void nextTick(() => scheduleHitRegions());
  },
  { immediate: true },
);
/* 路由切换会改变全局栏控件（设置/权限/异常/互动挂载点）：洞的矩形跟着变 */
watch([() => router.currentRoute.value.fullPath, isInteractive, isSettings], () => {
  void nextTick(() => scheduleHitRegions());
});

// ── R9 §11：关闭请求 / ask 确认框（壳负责真正的关闭行为，这里只做 UI）─────────────

/** 标题条 X / 系统关闭的统一动作：把关闭请求交给壳，由壳按设置执行。 */
async function requestWindowClose() {
  if (!shell || quitFrozen.value) return;
  chromeFailure.value = null;
  try {
    await shell.close();
  } catch (err) {
    // 窗口接口失败（极少见）：保留可查原因，不假装已关闭。
    console.error("[qio] 发送窗口关闭请求失败", err);
    chromeFailure.value = {
      kind: "close",
      text: "无法关闭窗口（详见日志）。可以重试；如果持续失败，可用系统托盘或任务管理器退出。",
      retryLabel: "重试关闭",
    };
  }
}

/**
 * 壳发来 ask 问询：**先 ACK**（壳 1.8s 没收到会兜底隐藏到托盘），再决定界面。
 *
 * 每次到达都 ACK；ACK 的结果决定这次事件还能不能改变界面（壳会拒绝已经结束的旧请求：
 * accepted=false）。迟到的旧事件不许重新弹框、不许改当前 ID、不许抢焦点。
 */
async function onShellCloseRequested(payload?: unknown) {
  const requestId = closeRequestIdOf(payload);
  if (requestId !== null && !isEndedCloseRequest(requestId)) {
    latestCloseRequestId = requestId;
  }
  const result = await ackCloseRequest(requestId);
  if (requestId !== null) {
    // 已结束的 ID：回执晚到、哪怕 accepted=true 也不许把弹窗复活。
    if (isEndedCloseRequest(requestId)) return;
    // 更新的请求已经到达：这份结果不再适用，不能覆盖它。
    if (latestCloseRequestId !== null && latestCloseRequestId !== requestId) return;
    // 旧壳没有该命令 / IPC 失败：拿不到「壳接受」这个事实，不能据此开框。
    if (!result || result.accepted !== true) {
      if (latestCloseRequestId === requestId) latestCloseRequestId = null;
      return;
    }
    if (result.request_id && result.request_id !== requestId) return;
    currentCloseRequestId.value = requestId;
  }
  if (quitFrozen.value) return;
  chromeFailure.value = null;
  if (askOpen.value) {
    await focusCloseAsk();
    return;
  }
  enterCloseAsk();
}

/** 最小化到托盘：由壳执行 hide（前端只发动作，不判断设置）。失败必须仍可见并可重试。 */
async function chooseTray() {
  if (quitFrozen.value) return;
  if (askOpen.value) leaveCloseAsk();
  /* 这一次请求由「托盘」动作作答，壳侧不再等它：记墓碑，迟到的 ACK 不许复活弹窗 */
  rememberEndedCloseRequest(currentCloseRequestId.value);
  currentCloseRequestId.value = null;
  chromeFailure.value = null;
  try {
    await requestClose("tray");
  } catch (err) {
    console.error("[qio] 隐藏到托盘失败", err);
    chromeFailure.value = {
      kind: "tray",
      text: "无法隐藏到系统托盘（详见日志）。可以重试，或直接用窗口按钮。",
      retryLabel: "重试隐藏到托盘",
    };
  }
}

/** 退出 QIO：先冻结新操作并完成保存准备，成功后才启动最终守卫、让壳退出。 */
async function chooseQuit() {
  if (quitFrozen.value) return;
  if (askOpen.value) leaveCloseAsk();
  /* 这一次请求由「退出」动作作答：记墓碑，迟到的 ACK 不许复活弹窗 */
  rememberEndedCloseRequest(currentCloseRequestId.value);
  currentCloseRequestId.value = null;
  chromeFailure.value = null;
  await beginUserQuit();
}

/** 失败状态条上的「重试」：重放同一个真实动作（不是假按钮）。 */
async function retryChromeAction() {
  const failure = chromeFailure.value;
  if (!failure || quitFrozen.value) return;
  chromeFailure.value = null;
  if (failure.kind === "close") {
    await requestWindowClose();
    return;
  }
  if (failure.kind === "tray") {
    await chooseTray();
    return;
  }
  // 重试退出要真正重发失败草稿 / 删除，而不是空转一次就再次失败。
  await beginUserQuit({ retry: true });
}

function dismissChromeFailure() {
  if (chromeFailure.value?.kind === "quit") {
    abortQuitPreparation();
  }
  chromeFailure.value = null;
}

async function chooseClose(action: "tray" | "quit") {
  if (quitFrozen.value) return;
  if (rememberChoice.value) {
    try {
      // setCloseBehavior 会同时把新值同步给壳（下次点 X 立即按新行为）。
      await ui.setCloseBehavior(action);
    } catch (err) {
      // 记忆失败不影响本次选择，但要留下可查原因（下次还会问）。
      console.error("[qio] 保存关闭行为失败", err);
    }
  }
  rememberChoice.value = false;
  if (action === "tray") await chooseTray();
  else await chooseQuit();
}

/**
 * 取消当前关闭请求：先让壳确认取消（cancelCloseRequest(当前 ID)），成功（或壳不可用的
 * 等价结束）之后才关框 —— 否则界面显示「已取消」，壳却仍停在等待态。
 *
 * - 旧 ID 在 await 之前就记进墓碑：它的 ACK 晚到也不能把框重开；
 * - await 之后只有「当前 ID 仍是它」且壳接受，才关框；旧取消结果不能关掉新请求的框；
 * - 壳拒绝取消、且回执指向另一个仍在等待的有效请求时：不关框，改喂那个有效 ID。
 */
async function cancelAsk() {
  if (quitFrozen.value) return;
  const requestId = currentCloseRequestId.value;
  rememberChoice.value = false;
  chromeFailure.value = null;
  /* 先记墓碑：这个 ID 从这里起就算结束，之后到达的 ACK 不许再复活界面。 */
  rememberEndedCloseRequest(requestId);
  if (requestId) {
    const result = await cancelCloseRequest(requestId);
    /* 等待期间来了新请求：这次取消属于旧 ID，不能清掉新请求的等待态 */
    if (currentCloseRequestId.value !== requestId) return;
    if (result && result.accepted !== true) {
      const pendingId = result.request_id;
      const stillWaiting =
        typeof pendingId === "string" &&
        pendingId.length > 0 &&
        pendingId !== requestId &&
        (result.state === "waiting-ack" || result.state === "dialog-shown");
      if (stillWaiting) {
        currentCloseRequestId.value = pendingId;
        await focusCloseAsk();
        return;
      }
    }
  }
  currentCloseRequestId.value = null;
  leaveCloseAsk();
}

/**
 * 关闭询问是最高层触发器（kind=close-ask，优先级 100）：
 * - 先向仲裁器注册；被 false 挡住时**不强行显示**（壳 1.8s 后会兜底隐藏到托盘）；
 * - 注册成功后 suspendAll("close-ask")：业务弹窗只隐藏（v-show），DOM/状态/草稿都不丢；
 * - 取消 / 完成（成功或失败）后 resumeAll()，并让排队的通知重新有机会显示。
 *
 * F01 说明：close-ask 自己是「整体挂起」的发起方，因此它的显示条件**不能**用
 * arbiter.isActive/isVisible 判断（suspendAll 之后栈内任何项都不是活动项，包括发起者）。
 * 它的可见条件就是「open() 成功 + askOpen」：同一时刻它是唯一最高优先级层，
 * 注册被拒时不会显示。
 */
function enterCloseAsk(): boolean {
  if (askOpen.value) return true;
  const opened = arbiter.open({
    id: CLOSE_ASK_ID,
    kind: "close-ask",
    dismissible: true,
  });
  if (!opened) {
    // 被更高/同优先级弹窗挡住：不显示（也不叠层抢焦点）。壳会自己走兜底。
    console.warn("[qio] 关闭询问被其它中央弹窗挡住，未显示");
    return false;
  }
  arbiter.suspendAll("close-ask");
  askOpen.value = true;
  return true;
}

function leaveCloseAsk() {
  askOpen.value = false;
  arbiter.close(CLOSE_ASK_ID);
  arbiter.resumeAll();
  // 弹窗结束后通知可以继续排队显示（B 的通知 host 也会在合适的时机 flush；
  // 这里补一次，保证「关闭询问期间入队」的通知不会一直等下去）。
  try {
    useNotificationsStore().flushQueue();
  } catch {
    /* 通知 store 不可用不影响关闭流程 */
  }
}

function behaviorLabel(value: CloseBehavior): string {
  return CLOSE_BEHAVIOR_OPTIONS.find((o) => o.value === value)?.label ?? value;
}

/** 关闭询问的焦点管理：打开前记住焦点、打开后聚焦「取消」、关闭后归还。 */
const askDialogRef = ref<HTMLElement | null>(null);
const askCancelRef = ref<HTMLButtonElement | null>(null);
let askRestoreFocusTo: HTMLElement | null = null;

function focusablesWithin(root: HTMLElement | null): HTMLElement[] {
  if (!root) return [];
  return Array.from(
    root.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), [href], [tabindex]:not([tabindex="-1"])',
    ),
  );
}

function rememberAskFocus() {
  const active = document.activeElement;
  askRestoreFocusTo = active instanceof HTMLElement ? active : null;
}

function restoreAskFocus() {
  const el = askRestoreFocusTo;
  askRestoreFocusTo = null;
  if (el && el.isConnected) {
    el.focus();
    return;
  }
  // 触发元素可能已经不存在（例如窗口控制被重渲染）：退回到设置入口或整条栏。
  const fallback =
    document.querySelector<HTMLElement>('button[aria-label^="设置"]') ?? null;
  if (fallback && fallback.isConnected) fallback.focus();
}

watch(askOpen, async (open) => {
  if (open) {
    rememberAskFocus();
    await nextTick();
    askCancelRef.value?.focus();
    return;
  }
  restoreAskFocus();
});

function onKeydown(e: KeyboardEvent) {
  if (quitFrozen.value) {
    // 冻结期间只允许退出状态面板里的控件接收键盘；其余输入全部拦在捕获阶段。
    if (!isQuitInteractiveTarget(e.target)) {
      e.preventDefault();
      e.stopPropagation();
      e.stopImmediatePropagation?.();
      return;
    }
    if (e.key === "Escape" && forceConfirmOpen.value) {
      e.preventDefault();
      cancelForceQuit();
    }
    return;
  }
  if (!askOpen.value) return;
  if (e.key === "Escape") {
    e.preventDefault();
    if (!quitFrozen.value) cancelAsk();
    return;
  }
  // 模态焦点限制：Tab 只在关闭询问内循环，不跑到后面的页面/业务弹窗上。
  if (e.key !== "Tab") return;
  const root = askDialogRef.value;
  const items = focusablesWithin(root);
  if (!root || !items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  const active = document.activeElement as HTMLElement | null;
  if (e.shiftKey && (active === first || !root.contains(active))) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && active === last) {
    e.preventDefault();
    first.focus();
  }
}

/* ------------------------------------------------------------------
 * 0.3.2 窗口命中区上报（全部物理 px、窗口客户区坐标 = rect * devicePixelRatio）
 *
 * 为什么必须上报：css/dwm 模式的标题栏上盖了原生 overlay 子窗。
 * - maxButton → 壳返回 HTMAXBUTTON（Win11 Snap Layouts），点击由壳 toggle；
 * - titlebar → HTCAPTION（系统拖动/Aero Snap/双击最大化）；
 * - 其余可点控件（设置 / 权限模式 / 异常入口 / 互动挂载点 / min / close）必须作为
 *   interactive 洞上报，否则会被 HTCAPTION 吃掉点击。
 *
 * 时机：mount / resize / onResized / 标题条高度切换（32↔70）/ 路由切换 / qio://window-state
 * 事件后 rAF 合并；区域的坐标每次都重新量，不缓存。
 * ------------------------------------------------------------------ */
let hitRaf = 0;
let lastHitJson = "";

function reportHitRegions(): void {
  if (!inShell.value) return;
  const dpr = window.devicePixelRatio || 1;
  const frame = currentWindowFrameState();
  const zeroed =
    frame.frame === "native" || frame.frame === "dwm" || frame.state !== "normal";
  const paddingCss = zeroed ? 0 : frameInsetPx();
  const radiusCss = zeroed ? 0 : windowRadiusPx();
  const visibleRect = (el: Element | null): WindowRectPx | null => {
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    return {
      x: Math.round(rect.left * dpr),
      y: Math.round(rect.top * dpr),
      w: Math.round(rect.width * dpr),
      h: Math.round(rect.height * dpr),
    };
  };
  const collectHoles = (): WindowRectPx[] => {
    const root = chromeRoot.value;
    if (!root) return [];
    /* 这些控件必须保持 WebView 可点；max 单独走 maxButton，不重复上报。
       中区宿主本身不再上报（否则整段中区都拖不动窗口），只报里面真实可点的控件。 */
    const nodes = root.querySelectorAll<HTMLElement>(
      ".chrome-actions .chrome-btn, .chrome-mode, .chrome-mode-switch .mode-btn, .uf-issue-entry, " +
        "#qio-interactive-chrome-extra .iw-search-field, #qio-interactive-chrome-extra .iw-search-toggle, " +
        "#qio-interactive-chrome-extra .iw-save-retry, #qio-settings-chrome-search .set-search__bar",
    );
    const holes: WindowRectPx[] = [];
    for (const node of Array.from(nodes)) {
      const rect = visibleRect(node);
      if (rect) holes.push(rect);
    }
    return holes;
  };
  const nativeFrame = frame.frame === "native";
  const regions: QioHitRegions = {
    dpr,
    framePadding: Math.round(paddingCss * dpr),
    radius: Math.round(radiusCss * dpr),
    cornerRadius: Math.round(radiusCss * dpr),
    /* 可见边缘内 8 物理 px 八方向缩放（仅 css + normal；其余模式交给系统/tao） */
    resizeBorder: frame.frame === "css" && frame.state === "normal" ? 8 : 0,
    state: frame.state,
    /* native 模式由系统窗框提供标题条/三键：不上报自绘命中，避免双层处理 */
    titlebar: nativeFrame ? null : visibleRect(dragSurface.value),
    maxButton: nativeFrame ? null : visibleRect(btnMax.value),
    otherButtons: nativeFrame
      ? []
      : [visibleRect(btnMin.value), visibleRect(btnClose.value)].filter(
          (rect): rect is WindowRectPx => rect !== null,
        ),
    interactive: collectHoles(),
  };
  const json = JSON.stringify(regions);
  if (json === lastHitJson) return;
  lastHitJson = json;
  void setHitRegions(regions);
}

function scheduleHitRegions(): void {
  if (typeof window === "undefined") return;
  /* jsdom/无 rAF 环境退回 setTimeout：上报是纯增强，不能因为没有 rAF 就抛错 */
  const hasRaf = typeof window.requestAnimationFrame === "function";
  if (hitRaf) {
    if (hasRaf && typeof window.cancelAnimationFrame === "function") window.cancelAnimationFrame(hitRaf);
    else window.clearTimeout(hitRaf);
  }
  hitRaf = hasRaf
    ? window.requestAnimationFrame(() => {
        hitRaf = 0;
        reportHitRegions();
      })
    : (window.setTimeout(() => {
        hitRaf = 0;
        reportHitRegions();
      }, 0) as unknown as number);
}

onMounted(async () => {
  if (!tauriInternals()) return;
  try {
    const { getCurrentWindow } = await import("@tauri-apps/api/window");
    const win = getCurrentWindow() as unknown as ShellWindow;
    if (disposed) return;
    shell = win;
    inShell.value = true;
    await syncMaximized();
    // 拖边缩放、Win+方向键、双击标题条都可能改变最大化状态：跟着系统走
    trackShellUnlisten(
      await win.onResized(() => {
        void syncMaximized();
        /* 拖边缩放 / Win+方向 / 双击标题条都会改变命中区 */
        scheduleHitRegions();
      }),
    );
    // 系统关闭（Alt+F4 / 任务栏关闭 / WM_CLOSE / 标题条 X）由壳按设置执行；
    // 只有 ask 档会发这个事件回来 —— 前端只负责 ACK + 渲染确认框。
    trackShellUnlisten(
      await listenShellEvent("qio://close-requested", (payload) => {
        void onShellCloseRequested(payload);
      }),
    );
    // 退出协议（与 Rust 侧一致）：
    // - quit-prepare：壳发起保存准备握手，立即 ACK，保存完成后 ready；
    // - quit-requested：进入关闭（新壳在 prepare 后发；旧壳直接发），置最终守卫、断 SSE；
    // - quit-aborted：后端尚未 shutdown，退出可安全撤销；
    // - quit-failed：已进入关闭但未验证（预算耗尽 / 核验失败），应用仍打开、不可撤销。
    trackShellUnlisten(
      await listenShellEvent("qio://quit-requested", (payload) => {
        onShellQuitRequested(payload);
      }),
    );
    trackShellUnlisten(
      await listenShellEvent("qio://quit-prepare", (payload) => {
        void onShellQuitPrepare(payload);
      }),
    );
    trackShellUnlisten(
      await listenShellEvent("qio://quit-aborted", (payload) => {
        onShellQuitAborted(payload);
      }),
    );
    trackShellUnlisten(
      await listenShellEvent("qio://quit-failed", (payload) => {
        onShellQuitFailed(payload);
      }),
    );
    /* 窗口状态 / hover 通道（旧壳/浏览器里静默降级为空取消函数） */
    trackShellUnlisten(
      await listenWindowState(() => {
        /* CSS 令牌由 useWindowFrame 更新；这里只重新量命中区并清掉可能残留的 hover */
        maxHovered.value = false;
        scheduleHitRegions();
      }),
    );
    trackShellUnlisten(
      await listenCaptionHover((payload) => {
        if (payload.target === "max") maxHovered.value = Boolean(payload.hover);
      }),
    );
    /* 布局变化（resize / 全局栏控件出现/消失）后重新上报；变化都合并到同一帧 */
    window.addEventListener("resize", scheduleHitRegions);
    if (typeof ResizeObserver === "function" && chromeRoot.value) {
      chromeResizeObserver = new ResizeObserver(() => scheduleHitRegions());
      chromeResizeObserver.observe(chromeRoot.value);
    }
    if (typeof MutationObserver === "function" && chromeRoot.value) {
      chromeMutationObserver = new MutationObserver(() => scheduleHitRegions());
      chromeMutationObserver.observe(chromeRoot.value, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["class", "style", "hidden"],
      });
    }
    scheduleHitRegions();
    window.addEventListener("keydown", onKeydown, true);
  } catch (err) {
    console.error("[qio] 窗口标题条初始化失败", err);
    shell = null;
    inShell.value = false;
  }
});

onBeforeUnmount(() => {
  disposed = true;
  disposeQuitFlow();
  for (const off of shellUnlisteners.splice(0)) off();
  chromeResizeObserver?.disconnect();
  chromeResizeObserver = null;
  chromeMutationObserver?.disconnect();
  chromeMutationObserver = null;
  if (hitRaf) window.cancelAnimationFrame(hitRaf);
  hitRaf = 0;
  window.removeEventListener("resize", scheduleHitRegions);
  window.removeEventListener("keydown", onKeydown, true);
  if (askOpen.value) leaveCloseAsk();
  shell = null;
  applyGlobalBarChrome(false);
});
</script>

<template>
  <div
    ref="chromeRoot"
    class="window-chrome"
    :class="{
      'conversation-bar': hasGlobalBar,
      'interactive-bar': isInteractive,
      'with-window-controls': inShell && hasGlobalBar,
    }"
  >
    <!-- 拖拽面：双击由 Tauri 内置逻辑转成「最大化/还原」 -->
    <div ref="dragSurface" class="drag-surface" data-tauri-drag-region aria-hidden="true"></div>
    <div v-if="inShell" class="window-controls">
      <button
        ref="btnMin"
        class="wc-btn"
        type="button"
        aria-label="最小化"
        v-qio-tip="'最小化到任务栏'"
        @click="run('minimize')"
      >
        <QIcon name="window-minimize" :size="12" />
      </button>
      <button
        ref="btnMax"
        class="wc-btn"
        :class="{ 'is-hover': maxHovered }"
        type="button"
        :aria-label="maximized ? '向下还原' : '最大化'"
        v-qio-tip="maximized ? '把窗口还原到原来的大小' : '把窗口最大化（也可以双击标题条）'"
        @click="run('toggleMaximize')"
      >
        <QIcon :name="maximized ? 'window-restore' : 'window-maximize'" :size="12" />
      </button>
      <!-- R9 §11：发窗口关闭请求，由壳按 ui.close_behavior 执行（ask 才回来弹框） -->
      <button
        ref="btnClose"
        class="wc-btn wc-close"
        type="button"
        aria-label="关闭"
        v-qio-tip="'关闭主窗口（按设置里的关闭行为处理；可能只是收进托盘）'"
        @click="requestWindowClose"
      >
        <QIcon name="window-close" :size="12" />
      </button>
    </div>

    <!--
      左区：品牌 +（互动页）模式入口。两者是同一个真实 flex 组，宽度只由内容决定，
      和右侧动作、中区搜索互不重叠。整组 pointer-events 关掉（品牌与组内间隙仍可拖窗口），
      只有模式按钮自己重新打开命中；非全局栏路由保持原来克制的 QIO 字标。
    -->
    <div class="chrome-left">
      <div class="brand">
        <template v-if="hasGlobalBar">
          <img class="brand-logo" :src="brandLogo" alt="" />
          <span class="brand-sep" aria-hidden="true"></span>
          <span class="brand-context" data-test="chrome-context">{{ contextTitle }}</span>
          <!-- 历史接续片段：只读展示（2026-12-10 用户定稿：不做任何可交互），互动模式不显示 -->
          <template v-if="continuationTitle">
            <span class="brand-divider" aria-hidden="true"></span>
            <span class="brand-continuation" data-test="chrome-continuation">续接 · {{ continuationTitle }}</span>
          </template>
        </template>
        <template v-else>
          <span class="brand-dot"></span>
          <span class="brand-name">QIO</span>
        </template>
      </div>

      <!--
      互动页：模式切换放在全局栏左区、品牌右侧、搜索左侧（PDF 05：入口只在全局栏一处）。
      放在这里而不是底部操作行：底部附件菜单向上展开会盖住操作行左侧，
      消息把手也占据操作行中央；顶栏没有这两个遮挡。
      -->
      <ConversationModeSwitch v-if="isInteractive" class="chrome-mode-switch" />
    </div>

    <!--
      中区：互动页的搜索 / 保存状态挂载点（互动页把控件 Teleport 到这里）。
      它是网格的第 2 列（auto · minmax(0,1fr) · auto 的中间列），宽度就是真实可用宽度；
      宿主自身 pointer-events: none（中区空白仍归拖动面），真实控件自己重新打开命中。
      对话页不渲染中区列，现有视觉不回退。
    -->
    <div v-if="isInteractive" id="qio-interactive-chrome-extra" class="chrome-extra"></div>

    <!--
      设置页：搜索框放在同一个中区列里（由设置页 Teleport 进来），宽窗居中、窄窗按
      真实列宽收紧。与互动页共用同一套命中规则：宿主不吃点击，只有真实输入条接收。
    -->
    <div
      v-if="isSettings"
      id="qio-settings-chrome-search"
      class="chrome-extra settings-chrome-search"
    ></div>

    <!-- 设置入口：对话页 / 互动页出现，固定排在窗口按钮左边（最右仍是窗口控制）。 -->
    <div v-if="hasGlobalBar" class="chrome-actions" :class="{ 'with-controls': inShell }">
      <!-- 全局异常入口（B）：同一根因去重后的独立问题数量；无问题时不渲染、不占位 -->
      <GlobalIssueEntry />
      <!-- 权限模式：纯文字，常驻全局栏（对话页 / 互动页同一处）；不再用页面内胶囊徽标。 -->
      <PermissionModeText class="chrome-mode" />
      <button
        v-if="!isSettings"
        class="chrome-btn"
        type="button"
        :aria-label="settingsLabel"
        :data-has-update="updateAvailable ? '1' : '0'"
        v-qio-tip="updateAvailable ? '打开设置（有可用更新，在「数据与维护」里查看）' : '打开设置'"
        @click="openSettings"
      >
        <QIcon name="settings" :size="16" />
        <!-- 后台发现更新：只在这个入口留一个小标记；不弹通知、不自动打开更新内容 -->
        <span v-if="updateAvailable" class="chrome-update-dot" aria-hidden="true"></span>
        <span class="sr-only" v-if="updateAvailable">有可用更新</span>
      </button>
      <span class="chrome-sep" aria-hidden="true"></span>
    </div>

    <!-- 非对话/互动页（设置/调试等）：全局异常入口仍然只能有一个；
         这里不渲染设置按钮（设置页本身就是设置），但连接/模型/更新等整体异常
         必须在任何页面都看得见，而不是只在对话页顶部栏。 -->
    <div
      v-if="!hasGlobalBar"
      class="chrome-actions chrome-actions--minimal"
      :class="{ 'with-controls': inShell }"
    >
      <GlobalIssueEntry />
    </div>

    <!-- 关闭确认框（关闭行为 = ask）：三个选择明文保留（最小化到托盘 / 退出 QIO / 取消）。
         只说明「退出会结束当前运行」，不展示任务概况/名称/数量。 -->
    <Transition name="qio-fade">
      <div v-if="askOpen" class="close-ask-scrim">
        <div
          ref="askDialogRef"
          class="close-ask qio-floating"
          role="dialog"
          aria-modal="true"
          aria-labelledby="qio-close-ask-title"
          aria-describedby="qio-close-ask-desc"
        >
          <p id="qio-close-ask-title" class="close-ask__title">关闭 QIO 主窗口？</p>
          <!-- 文案 #16：只交代两件事 —— 托盘时继续运行、退出后仍有效的待审批事项去向。 -->
          <p id="qio-close-ask-desc" class="close-ask__desc">
            最小化到托盘：窗口收起，QIO 继续在后台运行。<br />
            退出 QIO：仍有效的待审批事项会保留到下次启动。
          </p>
          <div class="close-ask__actions">
            <button
              class="qio-btn primary close-ask__btn"
              type="button"
              :disabled="quitFrozen"
              @click="chooseClose('tray')"
            >
              最小化到托盘
            </button>
            <button
              class="qio-btn danger close-ask__btn"
              type="button"
              :disabled="quitFrozen"
              @click="chooseClose('quit')"
            >
              退出 QIO
            </button>
            <button
              ref="askCancelRef"
              class="qio-btn quiet close-ask__btn"
              type="button"
              :disabled="quitFrozen"
              @click="cancelAsk"
            >
              取消
            </button>
          </div>
          <label class="close-ask__remember">
            <input v-model="rememberChoice" class="close-ask__check" type="checkbox" :disabled="quitFrozen" />
            <span>记住我的选择（以后按「{{ behaviorLabel(ui.closeBehavior) }}」处理）</span>
          </label>
        </div>
      </div>
    </Transition>

    <!-- 退出准备 / 关闭 / 异常处理期间冻结背后的输入与点击；状态面板自身在更高层且可交互。 -->
    <div v-if="quitFrozen" class="quit-freeze" data-quit-freeze aria-hidden="true"></div>

    <!-- 标题条操作失败 / 退出异常处理态：留在仍可见的界面里；失败给真实重试与取消，最终态只给继续等待 / 二次确认强制退出。 -->
    <div
      v-if="chromeFailure || quitStage === 'waiting' || quitStage === 'unknown' || quitStage === 'failed'"
      class="chrome-failure"
      :class="{
        'chrome-failure--final': quitStage === 'waiting' || quitStage === 'unknown' || quitStage === 'failed',
        'chrome-failure--waiting': quitStage === 'waiting',
      }"
      role="alert"
      :data-quit-final="quitStage === 'failed' ? '1' : undefined"
      :data-quit-waiting="quitStage === 'waiting' ? '1' : undefined"
      :data-quit-unknown="quitStage === 'unknown' ? '1' : undefined"
      data-quit-interactive
    >
      <span class="chrome-failure__text">
        {{ chromeFailure ? chromeFailure.text : quitPanelText }}
      </span>
      <span v-if="chromeFailure" class="chrome-failure__actions">
        <button
          class="qio-btn mini chrome-failure__retry"
          type="button"
          :disabled="quitFrozen"
          @click="retryChromeAction"
        >
          {{ chromeFailure.retryLabel }}
        </button>
        <button
          class="qio-btn mini quiet chrome-failure__cancel"
          type="button"
          :disabled="quitFrozen"
          @click="dismissChromeFailure"
        >
          取消
        </button>
      </span>
      <span v-else class="chrome-failure__actions">
        <template v-if="forceConfirmOpen">
          <span class="chrome-failure__risk" data-quit-force-risk>
            强制退出会立即放弃优雅收尾并结束后端进程树，未保存的改动可能丢失。确认后才会执行。
          </span>
          <button
            class="qio-btn mini quiet"
            type="button"
            data-quit-force-cancel
            :disabled="forcePending"
            @click="cancelForceQuit"
          >
            返回等待
          </button>
          <button
            class="qio-btn mini danger"
            type="button"
            data-quit-force-confirm
            :disabled="forcePending"
            @click="confirmForceQuit"
          >
            确认强制退出
          </button>
        </template>
        <template v-else>
          <button
            class="qio-btn mini"
            type="button"
            data-quit-continue-wait
            :disabled="continueWaitPending || forcePending"
            @click="handleContinueWait"
          >
            继续等待
          </button>
          <button
            v-if="quitForceAvailable"
            class="qio-btn mini danger"
            type="button"
            data-quit-force
            :disabled="forcePending || continueWaitPending"
            @click="requestForceQuit"
          >
            强制退出
          </button>
        </template>
      </span>
    </div>

    <!-- 退出进行中（稍慢才显示）：给用户一个明确的「正在退出」反馈；此期间按钮不可再触发 -->
    <div v-if="quitBusyVisible" class="close-busy" role="status">
      <span class="close-busy__dot" aria-hidden="true"></span>
      正在退出 QIO…
    </div>
  </div>
</template>

<style scoped>
/* 窗口层：高度取 --titlebar-height，透明底，永远在页面内容之上。
   层级 240 的依据（各组件现有值）：星球页 50 / 设置页与引导 60 / 等待确认入口 190 /
   模态遮罩 200。标题条属于窗口本身，比模态还高一层才符合桌面惯例 ——
   模态开着也应该能拖窗口、能关窗口。 */
.window-chrome {
  position: fixed;
  /* 窗口层：贴可见内容区（透明留白之外），最大化/贴靠/native/dwm 时 inset=0 */
  top: var(--window-frame-inset);
  left: var(--window-frame-inset);
  right: var(--window-frame-inset);
  height: var(--titlebar-height);
  z-index: 240;
  user-select: none;
  -webkit-user-select: none;
}
.drag-surface {
  position: absolute;
  inset: 0;
}
/* 按钮容器只占自己那一块（贴右），**不许铺满整条**：
   flex 默认会把容器拉成整宽，那样子节点在拖拽面之上、整个条都拖不动了
   （实测：拖拽面中心的命中结果是 div.window-controls）。pointer-events 再兜一层。 */
.window-controls {
  position: absolute;
  top: 0;
  right: 0;
  height: 100%;
  z-index: 1;
  display: flex;
  align-items: stretch;
  pointer-events: none;
}
.wc-btn {
  pointer-events: auto;
  width: 46px;
  height: 100%;
  padding: 0;
  border: none;
  /* 图标按钮外轮廓统一 14px（窗口按钮虽是条状命中区，仍按同一套圆角语言） */
  border-radius: var(--qio-ui-radius);
  background: transparent;
  color: var(--text-muted);
  cursor: default;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
}
.wc-btn svg {
  width: 12px;
  height: 12px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.1;
  stroke-linecap: round;
}
/* :hover 与壳事件驱动二选一：css 模式 max 按钮被原生 overlay 覆盖时 DOM:hover 不触发，
   由 qio://caption-hover 给 .is-hover 补同一份视觉。 */
.wc-btn:hover,
.wc-btn.is-hover {
  background: var(--layer-hover);
  color: var(--text-strong);
}
.wc-btn:active {
  background: var(--bg-elevated);
}
.wc-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -2px;
}
.wc-close:hover,
.wc-close:active,
.wc-close.is-hover {
  background: var(--danger-soft);
  color: var(--danger);
}

/* ---- 品牌字标 ---- */
.brand {
  position: absolute;
  top: 0;
  left: 16px;
  height: 100%;
  display: flex;
  align-items: center;
  gap: 7px;
  pointer-events: none;
  z-index: 1;
}
.brand-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--accent);
  opacity: 0.9;
}
.brand-name {
  font-family: var(--serif);
  font-size: 14px;
  letter-spacing: 0.16em;
  line-height: 1;
  color: var(--text-strong);
  opacity: 0.86;
}

/* ---- 设置入口（对话页 / 互动页出现，其他页保持原来的短标题条） ---- */
/* 互动页顶栏的模式切换：左区里品牌右侧（真实 flex 布局，位置不再写死 left）。 */
.conversation-bar .chrome-mode-switch {
  position: static;
  transform: none;
  z-index: 2;
  flex: none;
  /* 左区整组关掉命中（品牌区仍可拖窗口），模式按钮自己重新打开。 */
  pointer-events: auto;
}
.chrome-mode-switch :deep(.mode-btn) {
  height: 30px;
  padding: 0 9px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-surface);
  font-size: 12px;
}
.chrome-mode-switch :deep(.mode-btn:hover) {
  border-color: var(--border-strong);
  background: var(--layer-hover);
  color: var(--text-strong);
}

/* 左区：品牌 + 互动页模式入口。宽度只由内容决定；空白仍归拖动面（整组不吃点击）。 */
.chrome-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  z-index: 1;
  pointer-events: none;
}
.conversation-bar .chrome-left {
  grid-column: 1;
}

/* 右区：问题入口 / 权限文字 / 设置。全局栏里是网格第 3 列的真实 flex 行；
   窗口按钮是它的邻居（绝对贴右），宽度由容器 padding 让出。 */
.chrome-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  z-index: 1;
  pointer-events: none;
}
.conversation-bar .chrome-actions {
  grid-column: 3;
  justify-self: end;
  height: 100%;
}
/* 非全局栏页面（设置/调试等旧标题条）：只放全局异常入口，保持原来的绝对右对齐。 */
.chrome-actions--minimal {
  position: absolute;
  top: 0;
  right: 8px;
  height: 100%;
}
/* 非全局栏页里窗口按钮占 3 × 46px：异常入口固定在它们左边。 */
.chrome-actions--minimal.with-controls {
  right: 146px;
}
.chrome-btn {
  position: relative;
  pointer-events: auto;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--qio-ui-radius);
  background: transparent;
  color: var(--text-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease), background var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}
.chrome-btn svg {
  width: 15px;
  height: 15px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.2;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.chrome-btn:hover {
  color: var(--text-strong);
  background: var(--layer-hover);
  border-color: var(--border-subtle);
}
.chrome-btn:active {
  background: var(--bg-elevated);
}
.chrome-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -1px;
}
.chrome-sep {
  width: 1px;
  height: 16px;
  margin: 0 2px;
  background: var(--border-subtle);
}
/* 后台发现更新：设置入口上的一个小标记（安静、不抢焦点、不弹通知）。 */
.chrome-update-dot {
  position: absolute;
  top: 4px;
  right: 4px;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 0 0 2px var(--bg-surface);
  pointer-events: none;
}
/* 只给读屏软件的文本（小标记本身 aria-hidden，语义由这里补全）。 */
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

/* ---- 对话页 / 互动页：整条全局栏是一张圆角卡片（与下方工作区卡片同一条视觉基线） ---- */
/*
 * 其他页面保持原来的 32px 透明标题条；只有共用全局栏的两个路由（对话 / 互动）把窗口层
 * 变成 52px 高的可见全局栏。这样设置入口、窗口控制在 Tauri 里仍然可点，
 * 浏览器里只留真实可用的设置入口（不画点了没反应的窗口按钮）。
 */
.window-chrome.conversation-bar {
  top: calc(var(--window-frame-inset) + 8px);
  left: calc(var(--window-frame-inset) + 8px);
  right: calc(var(--window-frame-inset) + 8px);
  height: 52px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-xl);
  background: var(--bg-surface);
  box-shadow: var(--shadow-1);
  overflow: hidden;
  /* 真三分区：左 auto（品牌 + 互动页模式入口）· 中 minmax(0,1fr)（搜索/保存）·
     右 auto（问题入口 / 权限 / 设置）。三区各占真实宽度，不再绝对定位互相压。 */
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  column-gap: 8px;
  padding: 0 20px 0 18px;
}
/* 壳里最右是三个真实窗口按钮（3×44px + 8px 右缘 + 12px 间隔）：从容器 padding 里
   真实让出这一段，右区动作不会压到窗口按钮下面；浏览器预览没有按钮，不白让位。 */
.window-chrome.conversation-bar.with-window-controls {
  padding-right: 152px;
}
.conversation-bar .drag-surface {
  border-radius: inherit;
}
.conversation-bar .brand {
  /* 左区里的普通 flex 项：位置由 .chrome-left 排版，不再是绝对 left。 */
  position: static;
  left: auto;
  top: auto;
  height: auto;
  flex: none;
  gap: 9px;
}
.conversation-bar .brand-logo {
  width: auto;
  height: 30px;
  display: block;
  flex: none;
  object-fit: contain;
}
.conversation-bar .brand-dot {
  width: 8px;
  height: 8px;
  opacity: 1;
}
.conversation-bar .brand-name {
  font-size: 20px;
  font-weight: 700;
  letter-spacing: -0.02em;
  opacity: 1;
}
.brand-sep {
  width: 1px;
  height: 20px;
  margin: 0 2px;
  background: var(--border-subtle);
}
.brand-context {
  font-family: var(--serif);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.2;
  color: var(--text-strong);
  max-width: min(260px, 24vw);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.brand-divider {
  width: 1px;
  height: 14px;
  flex: none;
  background: var(--border-subtle);
}
.brand-continuation {
  font-family: var(--sans);
  font-size: var(--fs-xs);
  line-height: 1.2;
  color: var(--text-muted);
  max-width: min(200px, 18vw);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.conversation-bar .window-controls {
  right: 8px;
  align-items: center;
}
.conversation-bar .wc-btn {
  width: 44px;
  height: 38px;
  border-radius: var(--qio-ui-radius);
}
.conversation-bar .chrome-btn {
  width: 30px;
  height: 30px;
  border-radius: 50%;
}
.conversation-bar .chrome-btn svg {
  width: 16px;
  height: 16px;
}
.conversation-bar .chrome-sep {
  height: 18px;
}

/* ---- 互动页顶栏挂载点（搜索 / 保存状态，由互动页 Teleport 注入） ---- */
/*
 * 位置：品牌与设置之间 —— 左右都靠 0 + 内容宽 + 自动外边距居中。**不用 transform**：
 * transform 会让挂载点变成 fixed 子元素的包含块，B 若用 position: fixed 画搜索结果，
 * 位置与裁切都会跟着错。
 * 命中：它是拖动面的兄弟、z-index 压过拖动面，并显式 pointer-events: auto ——
 * 点搜索框 / 保存状态不会被窗口拖拽截走。宽度只取内容（fit-content），空容器与
 * 两侧留白仍然归拖动面，整条栏照样能拖。
 * 溢出：容器本身 overflow: visible，整条栏在互动路由也覆盖成 visible（见下），
 * 否则搜索结果 / 保存说明的浮层会被圆角栏裁掉。
 * 选择：全局栏整体关掉了文本选择，但挂载点里会放真实输入框，这里恢复可选中。
 */
.chrome-extra {
  /* 中区：网格第 2 列，宽度就是真实可用宽度（不是 fit-content 的绝对居中）。 */
  grid-column: 2;
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 0;
  max-width: 100%;
  height: 100%;
  z-index: 1;
  /* 宿主自身不吃点击：中区空白仍归拖动面；真实控件各自重新打开命中。 */
  pointer-events: none;
  user-select: text;
  -webkit-user-select: text;
  overflow: visible;
}

/* 设置页搜索：只占中区列。宽窗居中 320px；窄窗跟着真实列宽收紧，不再用
   绝对 left/right 人工让位（那正是和品牌/权限/窗口按钮互相压的来源）。 */
.settings-chrome-search {
  min-width: 0;
}
.settings-chrome-search :deep(.set-search__bar) {
  width: min(320px, 100%);
  min-width: 0;
  /* 只有真实输入条接收点击 / 上报命中区；中区空白仍归拖动面。 */
  pointer-events: auto;
}
.settings-chrome-search :deep(.set-search__field) {
  width: 100%;
  min-width: 0;
}

/* 全局栏里的权限模式文字：与设置按钮同一组，右对齐；纯文字，不加胶囊。 */
.chrome-mode {
  margin-right: 10px;
  align-self: center;
  /* 它是按钮（点进设置的「工具与权限」）：父级 .chrome-actions 关了命中，
     这里必须自己打开，否则只「看得见、点不到」。 */
  pointer-events: auto;
}

/* 互动路由：整条栏不裁剪挂载点里的浮层（对话页保持原来的圆角裁剪，视觉不回退）。 */
.conversation-bar.interactive-bar {
  overflow: visible;
}

/* 窄窗只收容器内边距与品牌副标：中区宽度仍由网格列算出来，
   不再给中区/右区写绝对 left/right（那会互相压，正是 PDF 05 要修的问题）。 */
@media (max-width: 900px) {
  .window-chrome.interactive-bar {
    padding-left: 12px;
  }
  .interactive-bar .brand {
    gap: 6px;
  }
  .interactive-bar .brand-logo {
    height: 24px;
  }
  .interactive-bar .brand-continuation,
  .interactive-bar .brand-divider {
    display: none;
  }
}
@media (max-width: 760px) {
  .window-chrome.conversation-bar {
    padding-right: 12px;
    padding-left: 12px;
  }
  .conversation-bar .brand {
    gap: 6px;
  }
  .conversation-bar .brand-logo {
    height: 24px;
  }
  .conversation-bar .brand-continuation,
  .conversation-bar .brand-divider {
    display: none;
  }
}
/* 壳里最窄的一段（浏览器预览 640/600/560 实测也走这条）：右侧有三个月真实窗口按钮时，
   空间先留给可点控件本身而不是文字 —— 模式入口只留圆点、问题入口只留图标 + 数字；
   两者的可访问名称（aria-label）与锚点标识（data-*）都保持不变。 */
@media (max-width: 640px) {
  .window-chrome.conversation-bar.with-window-controls .chrome-mode-switch :deep(.mode-text) {
    display: none;
  }
  .window-chrome.conversation-bar.with-window-controls .chrome-mode-switch :deep(.mode-btn) {
    padding: 0 8px;
  }
  .window-chrome.conversation-bar.with-window-controls :deep(.uf-issue-entry__text) {
    display: none;
  }
}

/* 极窄：模式入口只留圆点（可访问名称仍由 aria-label 说清点它会去哪）。 */
@media (max-width: 520px) {
  .chrome-mode-switch :deep(.mode-text) {
    display: none;
  }
  .chrome-mode-switch :deep(.mode-btn) {
    padding: 0 8px;
  }
}

/* ---- R9 §11：关闭确认框与退出反馈 ---- */

/* 退出准备 / 关闭 / 异常处理期间冻结背后的点击与输入（状态面板在更高层且标记 data-quit-interactive）。 */
.quit-freeze {
  position: fixed;
  inset: var(--window-frame-inset);
  z-index: 3;
  background: transparent;
  pointer-events: auto;
}

/* 关闭确认框：盖住整个窗口（fixed 相对视口），轻遮罩 + 轻模糊；比标题条自身再高一层。 */
.close-ask-scrim {
  position: fixed;
  inset: var(--window-frame-inset);
  border-radius: var(--window-radius);
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: var(--bg-overlay);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}
/* 居中对称：标题 / 说明 / 按钮组都以同一条中轴对齐；三选项同高、等宽。 */
.close-ask {
  width: min(440px, 100%);
  padding: 22px 24px 18px;
  border-radius: var(--qio-ui-radius);
  border: 1px solid var(--border-strong);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-float);
  color: var(--text-secondary);
  text-align: center;
}
.close-ask__title {
  margin: 0 0 8px;
  font-family: var(--serif);
  font-size: 17px;
  color: var(--text-strong);
  text-align: center;
}
.close-ask__desc {
  margin: 0 0 18px;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--text-secondary);
  text-align: center;
}
.close-ask__actions {
  display: flex;
  align-items: stretch;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
}
/* 三选项等宽同高：不出现「退出」比「取消」大一圈的暗示。 */
.close-ask__btn {
  flex: 1 1 0;
  min-width: 112px;
  max-width: 150px;
  height: 36px;
  white-space: nowrap;
}
/* 窄窗纵排：最小宽度下文字优先，不挤压成两行。 */
@media (max-width: 520px) {
  .close-ask__actions {
    flex-direction: column;
    align-items: stretch;
  }
  .close-ask__btn {
    flex: 0 0 auto;
    max-width: none;
    width: 100%;
  }
}
.close-ask__remember {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin-top: 14px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-muted);
  cursor: pointer;
  text-align: left;
}
/* 自定义外观复选：不用系统默认方框；保留真实 input 的键盘/读屏语义。 */
.close-ask__check {
  appearance: none;
  -webkit-appearance: none;
  width: 16px;
  height: 16px;
  flex: none;
  display: inline-grid;
  place-content: center;
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  cursor: pointer;
  transition: background var(--mo-1-state) var(--ease-1), border-color var(--mo-1-state) var(--ease-1);
}
.close-ask__check::after {
  content: "";
  width: 8px;
  height: 5px;
  margin-top: -2px;
  border-left: 1.6px solid var(--on-accent);
  border-bottom: 1.6px solid var(--on-accent);
  transform: rotate(-45deg) scale(0);
  transition: transform var(--mo-1-fast) var(--ease-1);
}
.close-ask__check:checked {
  background: var(--accent);
  border-color: var(--accent);
}
.close-ask__check:checked::after {
  transform: rotate(-45deg) scale(1);
}
.close-ask__check:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 2px;
}
.close-ask__check:disabled {
  opacity: 0.5;
  cursor: default;
}

/* ---- 标题条操作的可见失败：原因 + 真实重试 + 取消 ---- */
.chrome-failure {
  position: fixed;
  top: calc(var(--chrome-top) + 10px);
  left: 50%;
  transform: translateX(-50%);
  z-index: 4;
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: min(600px, calc(100vw - 2 * var(--window-frame-inset) - 32px));
  padding: 8px 12px;
  border: 1px solid var(--border-danger);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-float);
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
}
.chrome-failure__text {
  min-width: 0;
  overflow-wrap: anywhere;
}
.chrome-failure__actions {
  display: flex;
  gap: 6px;
  flex: none;
}
/* 慢退出 / 无法确认 / 最终失败：仍用同一条状态条样式，只允许继续等待或二次确认强制退出，不提供取消。 */
.chrome-failure--final {
  align-items: flex-start;
  max-width: min(720px, calc(100vw - 2 * var(--window-frame-inset) - 32px));
}
.chrome-failure--final .chrome-failure__actions {
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
}
.chrome-failure--waiting {
  border-color: var(--border-subtle);
}
.chrome-failure__risk {
  flex: 1 1 100%;
  color: var(--text-secondary);
  text-align: left;
}
@media (max-width: 520px) {
  .chrome-failure {
    flex-direction: column;
    align-items: stretch;
  }
  .chrome-failure__actions {
    justify-content: flex-end;
  }
}

/* 退出进行中的轻量反馈：稍慢才显示；输入由 .quit-freeze 冻结，这里只说明正在发生什么。 */
.close-busy {
  position: fixed;
  left: 50%;
  bottom: calc(var(--window-frame-inset) + 24px);
  transform: translateX(-50%);
  z-index: 4;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  border-radius: var(--qio-ui-radius);
  border: 1px solid var(--border-subtle);
  background: var(--bg-elevated);
  color: var(--text-secondary);
  font-size: 12px;
  box-shadow: var(--shadow-float);
}
.close-busy__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent);
  animation: close-busy-pulse 1s var(--ease) infinite alternate;
}
@keyframes close-busy-pulse {
  from {
    opacity: 0.35;
  }
  to {
    opacity: 1;
  }
}
</style>
