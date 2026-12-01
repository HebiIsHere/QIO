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
 * 3. 品牌（轨道标志 + PERSONAL AGENT，不放副标题，也不显示当前话题标题 —— 话题在页面里）；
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
import { useEventStore } from "../stores/events";
import { useUpdaterStore } from "../stores/updater";
import { useModalArbiterStore } from "../stores/modalArbiter";
import { useNotificationsStore } from "../stores/notifications";
import QIcon from "./ui/QIcon.vue";
import GlobalIssueEntry from "./feedback/GlobalIssueEntry.vue";
import { vQioTip } from "../composables/useQioTip";
import { CLOSE_BEHAVIOR_OPTIONS, type CloseBehavior } from "../services/quitGuard";
import {
  ackCloseRequest,
  cancelCloseRequest,
  listenCaptionHover,
  listenShellEvent,
  listenWindowState,
  noteShellQuit,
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
 * 壳当前等待答复的关闭请求 ID（0.3.5 冻结协议：qio://close-requested -> { request_id }）。
 *
 * 一个真实关闭请求只有一个稳定 ID：重复的 X / Alt+F4 复用同一个 ID，前端据此只显示
 * 一个确认框；回执（ack）与取消（cancel）都必须带回同一个 ID，壳只接受当前等待的那个 ——
 * 旧 ID 的 ACK/取消结果永远不能影响已经换上的新请求。旧壳没有该字段时为 null（兼容路径）。
 */
const currentCloseRequestId = ref<string | null>(null);
const rememberChoice = ref(false);
const busy = ref(false);

/* ---- 0.3.2 命中区上报需要的 DOM（物理 px 几何从这里量） ---- */
const chromeRoot = ref<HTMLElement | null>(null);
const dragSurface = ref<HTMLElement | null>(null);
const btnMin = ref<HTMLButtonElement | null>(null);
const btnMax = ref<HTMLButtonElement | null>(null);
const btnClose = ref<HTMLButtonElement | null>(null);
/** max 按钮的 hover（overlay 覆盖后 DOM :hover 不触发，由 qio://caption-hover 驱动） */
const maxHovered = ref(false);
/**
 * 标题条操作的真实失败（可见、可重试、可取消）。
 *
 * 以前这些提示写在 ask 弹窗里：弹窗一关就再也看不到（失败被藏进一个已经不可见的 DOM），
 * 退出失败时 busy 还会一直是 true。现在统一放在标题条下方的浮动状态条里：
 * 失败原因 + 真实的重新动作 + 取消（只关闭这条提示，不假装已经成功）。
 */
type ChromeFailureKind = "close" | "tray" | "quit";
interface ChromeFailure {
  kind: ChromeFailureKind;
  text: string;
  /** 重试文案（动作真实可重放：同一个壳请求，不是假按钮） */
  retryLabel: string;
}
const chromeFailure = ref<ChromeFailure | null>(null);
/** 退出请求 10 秒仍未结束：应用还在运行，就必须结束「正在退出」的等待态并给可重试入口。 */
const QUIT_PENDING_TIMEOUT_MS = 10_000;
let quitTimer: ReturnType<typeof setTimeout> | null = null;

const updater = useUpdaterStore();
const arbiter = useModalArbiterStore();
/** 关闭询问在仲裁器里的稳定身份（最高优先级 close-ask）。 */
const CLOSE_ASK_ID = "qio-close-ask";
/** 后台发现更新：只在设置入口留一个小标记（不弹通知、不自动打开更新内容）。 */
const updateAvailable = computed(() => updater.hasUpdate);
const settingsLabel = computed(() =>
  updateAvailable.value ? "设置（有可用更新）" : "设置",
);

/** 是否共用这条全局栏：对话页与互动页（其他页的页眉保持原样）。 */
const hasGlobalBar = computed(() => {
  const name = router.currentRoute.value.name;
  return name === "conversation" || name === "interactive";
});

/** 互动页专属：搜索 / 保存状态的顶栏挂载点，对话页不渲染（现有视觉不回退）。 */
const isInteractive = computed(() => router.currentRoute.value.name === "interactive");

let shell: ShellWindow | null = null;
let unlisten: (() => void) | null = null;
let unlistenClose: (() => void) | null = null;
let unlistenTrayQuit: (() => void) | null = null;
let unlistenWindowState: (() => void) | null = null;
let unlistenCaptionHover: (() => void) | null = null;
let chromeResizeObserver: ResizeObserver | null = null;
let chromeMutationObserver: MutationObserver | null = null;
/** 跨屏 DPI 监听（devicePixelRatio 变化 → 命中区必须按新换算重量）。 */
let dpiMedia: MediaQueryList | null = null;
let dpiMediaHandler: (() => void) | null = null;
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
watch(
  () => router.currentRoute.value.fullPath,
  () => {
    void nextTick(() => scheduleHitRegions());
  },
);
watch(
  isInteractive,
  () => {
    void nextTick(() => scheduleHitRegions());
  },
);

// ── R9 §11：关闭请求 / ask 确认框（壳负责真正的关闭行为，这里只做 UI）─────────────

function clearQuitTimer() {
  if (quitTimer) {
    clearTimeout(quitTimer);
    quitTimer = null;
  }
}

/** 退出请求发出后应用仍在运行：结束等待态，显示可重试/可取消的真实状态。 */
function noteQuitStillRunning() {
  clearQuitTimer();
  busy.value = false;
  chromeFailure.value = {
    kind: "quit",
    text: "退出还没有完成：QIO 仍在运行。可以重试，或先取消继续使用。",
    retryLabel: "重试退出",
  };
}

/** 标题条 X / 系统关闭的统一动作：把关闭请求交给壳，由壳按设置执行。 */
async function requestWindowClose() {
  if (!shell || busy.value) return;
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

/** 从壳事件 payload 里取 request_id；字段缺失/类型不对按旧壳处理（null）。 */
function closeRequestIdOf(payload: unknown): string | null {
  if (!payload || typeof payload !== "object") return null;
  const raw = (payload as { request_id?: unknown }).request_id;
  return typeof raw === "string" && raw.trim() ? raw.trim() : null;
}

/**
 * 已结束（取消 / 作答）的关闭请求 ID 墓碑：有界保留最近若干个。
 *
 * 壳对已经结束的请求一律回 accepted=false，但**回执与事件都可能晚到**：取消之后同一个
 * 旧事件再到达时，不能因为这次 ACK 又把确认框打开，也不能把 currentCloseRequestId
 * 换回那个旧 ID —— 否则用户下一次点取消，取消的是壳里早已结束的 ID，真正在等待的
 * 新请求没人应答（0.3.5 第二轮 #12 的第二个现象）。
 * 有界只留最近 ENDED_CLOSE_REQUEST_LIMIT 个，避免长期运行无限增长。
 */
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

/**
 * 壳侧关闭请求的代次：`begin()` 生成 `<进程 PID>-<递增序号>`（src-tauri/src/close_request.rs）。
 *
 * 只有同一进程前缀内的序号可以比较（壳进程重启后序号从 1 重新开始）。
 */
interface CloseRequestOrder {
  prefix: string;
  seq: number;
}

/** 从 request_id 里取代次；不是 `<前缀>-<数字>` 形状（旧壳 / 非标准 ID）时返回 null。 */
function closeRequestOrderOf(requestId: string): CloseRequestOrder | null {
  const matched = /^(.*)-(\d+)$/.exec(requestId);
  if (!matched) return null;
  const seq = Number(matched[2]);
  return Number.isSafeInteger(seq) ? { prefix: matched[1], seq } : null;
}

/**
 * 已收到的最高代次（**只增不减**：最高代次被壳拒绝也不回退到更低的代次）。
 *
 * 为什么需要它（0.3.5 第三轮 #12）：旧请求 4242-1 已经超时，它的事件仍可能在新请求
 * 4242-2 **之后**才到达。只按「到达先后」记最新，4242-1 的旧事件就会把 4242-2 顶掉：
 * 壳随后接受 4242-2 的有效回执被前端丢弃，而壳已经把 4242-2 标成 dialog-shown、
 * 停掉 1.8s 兜底 —— 新请求被彻底吞掉（既不弹框，也不会兜底隐藏）。
 *
 * 比较必须用**数值序号**：字符串排序会把 "4242-9" 判成比 "4242-10" 新。
 */
let highestCloseRequest: CloseRequestOrder | null = null;

/** 这次到达的代次是否比已收到的最高代次旧（进程前缀不同 = 换了一个壳进程，按最新处理）。 */
function isOlderThanHighestCloseRequest(order: CloseRequestOrder): boolean {
  if (highestCloseRequest === null || highestCloseRequest.prefix !== order.prefix) return false;
  return order.seq < highestCloseRequest.seq;
}

/**
 * 最近一次到达、且当时还不算结束的关闭请求 ID（事件代次的最新项）。
 *
 * ACK 是异步的：一个旧 ID 的回执可能在更新的请求已经换了上来之后才返回。结果只有在
 * 「之后没有更新的请求到达」时才能改变界面 —— 不同旧 ID 的 ACK 不能覆盖更新的请求。
 * 迟到的**已结束**事件不参与这个「最新」判定：它不该把仍在飞的有效结果顶掉。
 * 为 null 表示没有可比较的最新请求（例如最新一次是旧壳的无 ID 事件）。
 */
let latestCloseRequestId: string | null = null;

/**
 * ACK 回来后重新校验：这个 ID 是否仍是「最高代次的那一个」。
 *
 * 等待期间可能已经有代次更高的请求到达（它才是当前该显示的），也可能这份回执属于
 * 更低的旧代次 —— 两种都不许由这份回执推动界面。无法比较代次（旧壳 / 非标准 ID）
 * 时退回「到达顺序」判定，与最高代次无关。
 */
function isStillNewestCloseRequest(requestId: string): boolean {
  if (latestCloseRequestId !== requestId) return false;
  const order = closeRequestOrderOf(requestId);
  if (order === null) return true;
  const highest = highestCloseRequest;
  return highest !== null && highest.prefix === order.prefix && highest.seq === order.seq;
}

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

/**
 * 壳发来 ask 问询：**先 ACK**（壳 1.8s 没收到会兜底隐藏到托盘），再决定界面。
 *
 * 0.3.5 回归：本函数以前是 `if (busy || askOpen) return` —— 对话框开着时再来一次真实
 * 关闭请求，连 ACK 都被一起丢掉，壳等 1.8s 后按「无应答」兜底隐藏到托盘，用户按了 X
 * 却什么都没发生。硬约束始终是「每次到达都 ACK」。
 *
 * 0.3.5 第二轮：ACK 的结果决定这次事件还能不能改变界面（壳会拒绝**已经结束**的旧请求：
 * accepted=false）。迟到的旧事件不许重新弹框、不许改当前 ID、不许抢焦点：
 * - 同一 ID 重复到达：不重复开框，把焦点拉回已有的确认框；
 * - 新 ID：替换当前请求 ID，仍然只有一个框；旧 ID 之后到达的结果一律丢弃；
 * - 已结束（取消/作答）ID 的 ACK 即使晚到 accepted=true 也不复活界面（墓碑）；
 * - 旧壳（payload 没有 request_id）：保持原来的兼容行为，ACK(null) 之后照常开框；
 * - busy（正在退出）：ACK 之后不再弹框。
 *
 * 0.3.5 第三轮：新旧按**壳侧代次**判定，不按到达顺序（见上方 highestCloseRequest 说明）：
 * 旧请求 4242-1 的超时事件可能晚于新请求 4242-2 到达。代次更低的事件仍然要 ACK，
 * 但它不许覆盖最高代次、不许改当前 ID、不许弹框或抢焦点；回执回来后再校验
 * 「未结束 / 仍是最高代次 / accepted===true 且 request_id 指向它」，全部通过才动界面。
 * 最高代次被拒绝时也不回退到更低代次重放旧回执。
 */
async function onShellCloseRequested(payload?: unknown) {
  const requestId = closeRequestIdOf(payload);
  /**
   * 这次到达之后，它的回执还有没有资格改变界面。
   * - 旧壳无 ID（requestId === null）：兼容路径，不参与代次比较；
   * - 代次不低于已收到的最高代次：成为「最新」，回执回来后再校验；
   * - 代次更低（迟到的旧请求）：照样 ACK，但界面到此为止。
   */
  let applies = false;
  if (requestId === null) {
    applies = true;
  } else if (!isEndedCloseRequest(requestId)) {
    const order = closeRequestOrderOf(requestId);
    if (order === null) {
      /* 无法解析代次（旧壳 / 非标准 ID）：沿用「到达即最新」的旧规则，不动最高代次。 */
      latestCloseRequestId = requestId;
      applies = true;
    } else if (!isOlderThanHighestCloseRequest(order)) {
      highestCloseRequest = order;
      latestCloseRequestId = requestId;
      applies = true;
    }
  }
  /* 每次到达都 ACK；结果只用于判断「还能不能改变界面」，不影响 ACK 已经发出的事实。 */
  const result = await ackCloseRequest(requestId);
  /* 迟到的低代次 / 已结束的 ID：ACK 已发，但不许覆盖最高代次、改当前 ID、弹框或抢焦点。 */
  if (!applies) return;
  if (requestId !== null) {
    /* 已结束的 ID：回执晚到、哪怕 accepted=true 也不许把弹窗复活。 */
    if (isEndedCloseRequest(requestId)) return;
    /* 等待期间已经有更新的请求到达，或这份回执属于更低的旧代次：不再适用。 */
    if (!isStillNewestCloseRequest(requestId)) return;
    /* 旧壳没有该命令 / IPC 失败：拿不到「壳接受」这个事实，不能据此开框。
     * 这里也不清排序状态：最高代次被拒绝不回退到更低代次重放旧回执。 */
    if (!result || result.accepted !== true) return;
    /* 回执必须指向这个 ID（壳接受后一定带回当前等待中的 ID）。 */
    if (result.request_id !== requestId) return;
    currentCloseRequestId.value = requestId;
  }
  if (busy.value) return;
  chromeFailure.value = null;
  if (askOpen.value) {
    await focusCloseAsk();
    return;
  }
  enterCloseAsk();
}

/** 最小化到托盘：由壳执行 hide（前端只发动作，不判断设置）。失败必须仍可见并可重试。 */
async function chooseTray() {
  if (busy.value) return;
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

/** 退出 QIO：壳自己完成后端收尾/进程树核验/退出；前端只置守卫。 */
async function chooseQuit() {
  if (busy.value) return;
  if (askOpen.value) leaveCloseAsk();
  /* 这一次请求由「退出」动作作答：记墓碑，迟到的 ACK 不许复活弹窗 */
  rememberEndedCloseRequest(currentCloseRequestId.value);
  currentCloseRequestId.value = null;
  chromeFailure.value = null;
  busy.value = true;
  // 有界等待：壳正常会在预算内退出（页面不再返回）；如果 10 秒后页面还在，
  // 说明退出没有完成 —— 必须结束「正在退出」并给出重试，而不是永远锁死 busy。
  clearQuitTimer();
  quitTimer = setTimeout(noteQuitStillRunning, QUIT_PENDING_TIMEOUT_MS);
  try {
    await requestClose("quit");
    // 壳会 app.exit(0)：正常路径下这里不会返回；返回说明退出没完成。
    noteQuitStillRunning();
  } catch (err) {
    console.error("[qio] 请求退出失败（壳可能已经退出）", err);
    clearQuitTimer();
    busy.value = false;
    chromeFailure.value = {
      kind: "quit",
      text: "退出请求没有完成：QIO 仍在运行。可以重试，或先取消继续使用。",
      retryLabel: "重试退出",
    };
  }
}

/** 失败状态条上的「重试」：重放同一个真实动作（不是假按钮）。 */
async function retryChromeAction() {
  const failure = chromeFailure.value;
  if (!failure || busy.value) return;
  chromeFailure.value = null;
  if (failure.kind === "close") {
    await requestWindowClose();
    return;
  }
  if (failure.kind === "tray") {
    await chooseTray();
    return;
  }
  await chooseQuit();
}

function dismissChromeFailure() {
  chromeFailure.value = null;
}

async function chooseClose(action: "tray" | "quit") {
  if (busy.value) return;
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
 * 取消当前关闭请求：**先让壳确认取消**（cancelCloseRequest(当前 ID)），成功（或壳不可用的
 * 等价结束）之后才关框 —— 否则界面显示「已取消」，壳却仍停在等待态。
 *
 * 0.3.5 第二轮：
 * - 旧 ID 在 await **之前**就记进墓碑：它的 ACK 晚到（哪怕 accepted=true）也不能把框重开；
 * - await 之后只有「当前 ID 仍是它」且壳接受，才关框；旧取消结果不能关掉新请求的框；
 * - 壳拒绝取消、且回执指向**另一个仍在等待**的有效请求时：不关框，改喂那个有效 ID
 *   （用户下一次点取消/选择才是对壳里真正等待中的请求作答）。
 */
async function cancelAsk() {
  if (busy.value) return;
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
        /* 壳真正在等的是另一个仍然有效的请求：保留这个入口（并聚焦），不错误关闭。 */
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
  if (!askOpen.value) return;
  if (e.key === "Escape") {
    e.preventDefault();
    if (!busy.value) void cancelAsk();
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
    /*
     * 只上报**真实控件本体**（这些必须保持 WebView 可点；max 单独走 maxButton，不重复上报）：
     * - 右侧动作：设置按钮 / 问题入口 / 权限模式文字；
     * - 互动页顶栏：搜索输入框 / 保存失败重试（只有失败时才存在）。
     *
     * 为什么不再报 #qio-interactive-chrome-extra 容器：它是会随窗口伸缩的中间区，
     * 把整块标成可点等于把那一带的拖动面挖掉一大片（0.3.5 #8：容器宽 380+，
     * 里面的控件只占两百多），窗口在顶栏空白处就拖不动了。控件之间的距离
     * 必须继续归拖动面（HTCAPTION），否则「点搜索框旁边也能拖窗」会失效。
     */
    const nodes = root.querySelectorAll<HTMLElement>(
      [
        ".chrome-actions .chrome-btn",
        ".chrome-actions .uf-issue-entry",
        ".chrome-mode",
        "#qio-interactive-chrome-extra [data-iw-chrome-search-field]",
        "#qio-interactive-chrome-extra [data-iw-chrome-save-retry]",
      ].join(", "),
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

/**
 * 监听 devicePixelRatio 变化（拖动窗口跨到另一块 DPI 不同的屏幕）。
 *
 * 命中区的单位是**物理像素**（rect × dpr）：dpr 变了还沿用旧矩形，洞会整体偏一半，
 * 三键/设置/搜索框就点不准。qio://window-state 在 DPI 变化时也会来（主通道），
 * 这里用 matchMedia 补一条兜底（旧壳不发事件、或 WebView2 自己缩放的情况）。
 */
function watchDevicePixelRatio(): void {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
  stopDevicePixelRatioWatch();
  try {
    const query = window.matchMedia("(resolution: " + (window.devicePixelRatio || 1) + "dppx)");
    dpiMedia = query;
    dpiMediaHandler = () => {
      scheduleHitRegions();
      /* dppx 已经变了：挂到新的分辨率查询上，下一次跨屏还能收到 */
      watchDevicePixelRatio();
    };
    if (typeof query.addEventListener === "function") {
      query.addEventListener("change", dpiMediaHandler);
    } else if (typeof query.addListener === "function") {
      query.addListener(dpiMediaHandler);
    }
  } catch {
    /* 旧 WebView / jsdom：没有 matchMedia 或 dppx 查询失败都不影响其它通道 */
    dpiMedia = null;
    dpiMediaHandler = null;
  }
}

function stopDevicePixelRatioWatch(): void {
  if (!dpiMedia || !dpiMediaHandler) {
    dpiMedia = null;
    dpiMediaHandler = null;
    return;
  }
  try {
    if (typeof dpiMedia.removeEventListener === "function") {
      dpiMedia.removeEventListener("change", dpiMediaHandler);
    } else if (typeof dpiMedia.removeListener === "function") {
      dpiMedia.removeListener(dpiMediaHandler);
    }
  } catch {
    /* 取消订阅失败不影响卸载 */
  }
  dpiMedia = null;
  dpiMediaHandler = null;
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
    unlisten = await win.onResized(() => {
      void syncMaximized();
      /* 拖边缩放 / Win+方向 / 双击标题条都会改变命中区 */
      scheduleHitRegions();
    });
    if (disposed) {
      unlisten?.();
      unlisten = null;
    }
    // 系统关闭（Alt+F4 / 任务栏关闭 / WM_CLOSE / 标题条 X）由壳按设置执行；
    // 只有 ask 档会发这个事件回来 —— 前端只负责 ACK + 渲染确认框。
    unlistenClose = await listenShellEvent("qio://close-requested", (payload) => {
      void onShellCloseRequested(payload);
    });
    // 壳侧退出（托盘菜单 / 系统关闭 quit）：前端只置守卫、断开 SSE 长连接，
    // 让后端 uvicorn 不必等这条连接就能在预算内退出（否则只能被超时强杀）。
    unlistenTrayQuit = await listenShellEvent("qio://quit-requested", () => {
      noteShellQuit();
      busy.value = true;
      try {
        useEventStore().disconnect();
      } catch (err) {
        console.warn("[qio] 退出时断开事件流失败（不影响壳侧退出）", err);
      }
    });
    /* 窗口状态 / hover 通道（旧壳/浏览器里静默降级为空取消函数） */
    unlistenWindowState = await listenWindowState(() => {
      /* CSS 令牌由 useWindowFrame 更新；这里只重新量命中区并清掉可能残留的 hover */
      maxHovered.value = false;
      scheduleHitRegions();
    });
    unlistenCaptionHover = await listenCaptionHover((payload) => {
      if (payload.target === "max") maxHovered.value = Boolean(payload.hover);
    });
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
        /* 互动页搜索框展开/收起、保存状态变化都会改这些属性：矩形跟着变，必须重量 */
        attributeFilter: ["class", "style", "hidden", "data-expanded", "data-tone"],
      });
    }
    scheduleHitRegions();
    watchDevicePixelRatio();
    window.addEventListener("keydown", onKeydown, true);
  } catch (err) {
    console.error("[qio] 窗口标题条初始化失败", err);
    shell = null;
    inShell.value = false;
  }
});

onBeforeUnmount(() => {
  disposed = true;
  clearQuitTimer();
  unlisten?.();
  unlisten = null;
  unlistenClose?.();
  unlistenClose = null;
  unlistenTrayQuit?.();
  unlistenTrayQuit = null;
  unlistenWindowState?.();
  unlistenWindowState = null;
  unlistenCaptionHover?.();
  unlistenCaptionHover = null;
  chromeResizeObserver?.disconnect();
  chromeResizeObserver = null;
  chromeMutationObserver?.disconnect();
  chromeMutationObserver = null;
  stopDevicePixelRatioWatch();
  if (hitRaf) window.cancelAnimationFrame(hitRaf);
  hitRaf = 0;
  window.removeEventListener("resize", scheduleHitRegions);
  window.removeEventListener("keydown", onKeydown, true);
  if (askOpen.value) leaveCloseAsk();
  currentCloseRequestId.value = null;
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
      'with-controls': inShell,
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

    <!-- 对话页 / 互动页：左侧用轨道标志 + PERSONAL AGENT；其他页保持原来克制的 QIO 字标。
         pointer-events 关掉，点在品牌区上仍可拖窗口。 -->
    <div class="brand" aria-hidden="true">
      <template v-if="hasGlobalBar">
        <img class="brand-logo" :src="brandLogo" alt="" />
        <span class="brand-sep"></span>
        <span class="brand-caption">PERSONAL AGENT</span>
      </template>
      <template v-else>
        <span class="brand-dot"></span>
        <span class="brand-name">QIO</span>
      </template>
    </div>

    <!--
      互动页：搜索 / 保存状态挂载点（互动页把控件 Teleport 到这里）。
      位置在品牌与设置之间；拖动面是它的兄弟，pointer-events 在样式里显式打开，
      点搜索框/保存状态不会被窗口拖拽吃掉。对话页不渲染它，现有视觉不回退。
    -->
    <div v-if="isInteractive" id="qio-interactive-chrome-extra" class="chrome-extra"></div>

    <!-- 设置入口：对话页 / 互动页出现，固定排在窗口按钮左边（最右仍是窗口控制）。 -->
    <div v-if="hasGlobalBar" class="chrome-actions">
      <!-- 全局异常入口（B）：同一根因去重后的独立问题数量；无问题时不渲染、不占位 -->
      <GlobalIssueEntry />
      <!-- 权限模式：纯文字，常驻全局栏（对话页 / 互动页同一处）；不再用页面内胶囊徽标。 -->
      <PermissionModeText class="chrome-mode" />
      <button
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
    <div v-if="!hasGlobalBar" class="chrome-actions chrome-actions--minimal">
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
              :disabled="busy"
              @click="chooseClose('tray')"
            >
              最小化到托盘
            </button>
            <button
              class="qio-btn danger close-ask__btn"
              type="button"
              :disabled="busy"
              @click="chooseClose('quit')"
            >
              退出 QIO
            </button>
            <button
              ref="askCancelRef"
              class="qio-btn quiet close-ask__btn"
              type="button"
              :disabled="busy"
              @click="cancelAsk"
            >
              取消
            </button>
          </div>
          <label class="close-ask__remember">
            <input v-model="rememberChoice" class="close-ask__check" type="checkbox" :disabled="busy" />
            <span>记住我的选择（以后按「{{ behaviorLabel(ui.closeBehavior) }}」处理）</span>
          </label>
        </div>
      </div>
    </Transition>

    <!-- 标题条操作失败：留在仍可见的界面里，给真实重试与取消；不写进已关闭的弹窗、不永远 busy。 -->
    <div v-if="chromeFailure" class="chrome-failure" role="alert">
      <span class="chrome-failure__text">{{ chromeFailure.text }}</span>
      <span class="chrome-failure__actions">
        <button
          class="qio-btn mini chrome-failure__retry"
          type="button"
          :disabled="busy"
          @click="retryChromeAction"
        >
          {{ chromeFailure.retryLabel }}
        </button>
        <button
          class="qio-btn mini quiet chrome-failure__cancel"
          type="button"
          :disabled="busy"
          @click="dismissChromeFailure"
        >
          取消
        </button>
      </span>
    </div>

    <!-- 退出进行中：给用户一个明确的「正在退出」反馈；此期间按钮不可再触发 -->
    <div v-if="busy" class="close-busy" role="status">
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
  /*
   * 一条 flex 行（0.3.5 #8）：品牌 / 互动页控件 / 右侧动作不再是三个各自绝对定位的层。
   * 旧实现里互动挂载点 left:0;right:0;margin:auto 独立居中、右侧动作独立右对齐 ——
   * 窄窗（856x656）时两者争用同一片空间，「问题」按钮压住搜索框右侧几十像素。
   * 现在它们是同一行的 flex 项：中间区 min-width: 0 先让位，右侧动作 flex: none
   * 保持实际点击宽度，构造上不可能叠压。
   */
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-left: 16px;
  /*
   * 窗口控制组的预留轨道：3 个按钮 + 组右外边距 + 与右侧动作之间的间隙。
   * 三键仍然是绝对贴右的原生命中区（Snap Layouts / HTMAXBUTTON 依赖它保持满高条状），
   * 右侧动作靠这条「按真实按钮宽度算出来」的轨道让位 —— 不再写 146 / 152 这类魔法数，
   * 按钮尺寸一变（见下方普通 css 态）轨道自动跟着变，不会重新压到三键。
   */
  --wc-btn-w: 46px;
  --wc-btn-height: 100%;
  --wc-group-right: 0px;
  --wc-group-gap: 8px;
  --wc-reserve: calc(3 * var(--wc-btn-w) + var(--wc-group-right) + var(--wc-group-gap));
}
/* 只有壳里真的画了三键时才预留轨道；浏览器预览里整条栏仍归拖动面。 */
.window-chrome.with-controls {
  padding-right: var(--wc-reserve);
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
  /* 宽度是窗口控制组轨道与三键共用的唯一来源（见 .window-chrome 的 --wc-btn-w） */
  width: var(--wc-btn-w);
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

/*
 * 普通 css 自绘窗口（设置等短标题条页）的右上角：窗口可见区有 20px 圆角，
 * 而窗口层是独立 fixed 层、按钮组贴 top/right 0 —— hover/active/focus 的底色会画到
 * 圆弧之外（0.3.5 复现：hover 时 41 个像素越出圆弧）。
 * 几何依据：圆弧是圆心 (R,R)、半径 R 的 1/4 圆；点在弧内 ⇔ (dx-R)² + (dy-R)² ≤ R²。
 * 取上/右内缩各 6px 时，(6-20)² + (6-20)² = 392 < 400 → 严格落在弧内（边界 5.72px）。
 * 按钮同时从 46×32 收到 40×24、自身圆角 14 → 10：绘制区（含 10px 圆角与 -2px 内描边）
 * 离弧线更远。最大化/贴靠/native/dwm 时圆角令牌归零、选择器不匹配 → 恢复满高三键。
 */
html[data-window-frame="css"][data-window-state="normal"] .window-chrome:not(.conversation-bar) {
  --wc-btn-w: 40px;
  --wc-btn-height: 24px;
  --wc-btn-radius: 10px;
  --wc-btn-inset-top: 6px;
  --wc-group-right: 6px;
  --wc-group-gap: 8px;
}
html[data-window-frame="css"][data-window-state="normal"] .window-chrome:not(.conversation-bar) .window-controls {
  top: var(--wc-btn-inset-top);
  right: var(--wc-group-right);
  height: var(--wc-btn-height);
}
html[data-window-frame="css"][data-window-state="normal"] .window-chrome:not(.conversation-bar) .wc-btn {
  width: var(--wc-btn-w);
  height: var(--wc-btn-height);
  border-radius: var(--wc-btn-radius, var(--qio-ui-radius));
}

/* ---- 品牌字标（同一行 flex 的第一项，不再是绝对定位） ---- */
.brand {
  height: 100%;
  display: flex;
  align-items: center;
  gap: 7px;
  flex: none;
  min-width: 0;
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

/* ---- 设置入口（对话页 / 互动页出现，其他页保持原来的短标题条） ----
   同一行 flex 的最后一段：flex: none —— 窗口变窄时让中间区先收缩，
   这里的问题 / 权限 / 设置按钮保持实际点击宽度，不被挤没。 */
.chrome-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
  z-index: 1;
  pointer-events: none;
}
/* 非全局栏页面（设置/调试）：只放全局异常入口，位置与对话页同一套右对齐规则
   （靠 .window-chrome 的 flex + 右侧预留轨道右对齐，不再各写一个 right 值）。 */
.chrome-actions--minimal {
  flex: none;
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
}
.conversation-bar .drag-surface {
  border-radius: inherit;
}
.conversation-bar {
  --wc-btn-w: 44px;
  --wc-group-right: 8px;
  --wc-group-gap: 12px;
  padding-left: 18px;
}
.conversation-bar .brand {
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
.brand-caption {
  font-family: var(--sans);
  font-size: 10px;
  line-height: 1;
  letter-spacing: 0.18em;
  color: var(--text-faint);
}
.conversation-bar .window-controls {
  align-items: center;
}
.conversation-bar .wc-btn {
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
 * 位置：品牌与设置**之间的一条 flex 轨道**（.window-chrome 是 flex 容器，
 * justify-content: space-between 把它放在品牌与右侧动作之间）。**不用 transform**：
 * transform 会让挂载点变成 fixed 子元素的包含块，B 若用 position: fixed 画搜索结果，
 * 位置与裁切都会跟着错。
 * 宽度：只取内容（fit-content）且 min-width: 0 —— 窗口变窄时它先收缩，
 * 里面的搜索输入在自己的分配宽度内收窄，右侧「问题/权限/设置」保持实际点击宽度。
 * 0.3.5 #8 之前这里是「left:0;right:0;margin:auto 独立居中」+ 右侧动作独立右对齐，
 * 两者在 856x656 下会叠压（「问题」按钮盖住搜索框右侧几十像素）。
 * 命中：它是拖动面的兄弟、z-index 压过拖动面，并显式 pointer-events: auto ——
 * 点搜索框 / 保存状态不会被窗口拖拽截走；容器两侧的空白仍然归拖动面（命中区只报控件）。
 * 溢出：容器本身 overflow: visible，整条栏在互动路由也覆盖成 visible（见下），
 * 否则搜索结果 / 保存说明的浮层会被圆角栏裁掉。
 * 选择：全局栏整体关掉了文本选择，但挂载点里会放真实输入框，这里恢复可选中。
 */
.chrome-extra {
  width: fit-content;
  max-width: min(560px, 50vw);
  /* 中间区：宽度不够时先收缩（min-width: 0 允许收到比内容更窄），
     里面的搜索输入再在自己的分配宽度内收窄 —— 右侧动作不参与收缩。 */
  min-width: 0;
  flex: 0 1 auto;
  height: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  z-index: 1;
  pointer-events: auto;
  user-select: text;
  -webkit-user-select: text;
  overflow: visible;
}

/* 全局栏里的权限模式文字：与设置按钮同一组，右对齐；纯文字，不加胶囊。 */
.chrome-mode {
  margin-right: 10px;
  align-self: center;
}

/* 互动路由：整条栏不裁剪挂载点里的浮层（对话页保持原来的圆角裁剪，视觉不回退）。 */
.conversation-bar.interactive-bar {
  overflow: visible;
}

/* 窄窗：品牌只留标志，副标与分隔线让位给搜索/保存；否则 480px 会互相压住。 */
@media (max-width: 760px) {
  .conversation-bar {
    padding-left: 12px;
  }
  .conversation-bar .brand {
    gap: 6px;
  }
  .conversation-bar .brand-logo {
    height: 24px;
  }
  .conversation-bar .brand-caption,
  .conversation-bar .brand-sep {
    display: none;
  }
  .conversation-bar .chrome-extra {
    max-width: min(160px, calc(100vw - 160px));
  }
}

/* ---- R9 §11：关闭确认框与退出反馈 ---- */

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
  z-index: 2;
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
@media (max-width: 520px) {
  .chrome-failure {
    flex-direction: column;
    align-items: stretch;
  }
  .chrome-failure__actions {
    justify-content: flex-end;
  }
}

/* 退出进行中的轻量反馈：不拦截输入（壳马上就要退出），只说明正在发生什么。 */
.close-busy {
  position: fixed;
  left: 50%;
  bottom: calc(var(--window-frame-inset) + 24px);
  transform: translateX(-50%);
  z-index: 2;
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
