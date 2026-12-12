<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { useEventStore } from "./stores/events";
import { useUiStore } from "./stores/ui";
import { useOnboardingStore } from "./stores/onboarding";
import { useModelPackStore } from "./stores/modelPack";
import { useApprovalsStore } from "./stores/approvals";
import { useSecurityStore } from "./stores/security";
import { useQuestionsStore } from "./stores/questions";
import { useModalArbiterStore } from "./stores/modalArbiter";
import NonChatApprovalEntry from "./components/approval/NonChatApprovalEntry.vue";
import UnifiedApprovalLayer from "./components/conversation/UnifiedApprovalLayer.vue";
import DevTaskEntry from "./components/DevTaskEntry.vue";
import WindowChrome from "./components/WindowChrome.vue";
import OnboardingWizard from "./components/onboarding/OnboardingWizard.vue";
import QTipLayer from "./components/ui/QTipLayer.vue";
import GlobalFeedbackHost from "./components/feedback/GlobalFeedbackHost.vue";
import BootStatus from "./components/BootStatus.vue";
import SetupIncompleteNotice from "./components/onboarding/SetupIncompleteNotice.vue";
import ResetApplicationDialog from "./components/settings/ResetApplicationDialog.vue";
import AskUserModal from "./components/questions/AskUserModal.vue";
import { waitForBackend } from "./services/boot";
import { setSendGate } from "./services/sendGate";
import type { AgentEvent } from "./services/events";
import { getResetStatus, type ResetStatus } from "./services/reset";
import { useWindowFrame } from "./composables/useWindowFrame";

/**
 * 窗口外框（0.3.2）：透明留白 + 20px 圆角 + 亮暗两套阴影；最大化/贴靠归零。
 * 必须在 setup 阶段就订阅壳状态通道（首屏 get + qio://window-state），
 * 否则 BootStatus 期间窗口已经是透明留白，data-window-* 却要等后端就绪才可能被写。
 */
useWindowFrame();

const events = useEventStore();
const ui = useUiStore();
const onboarding = useOnboardingStore();
/**
 * 语义检索模型包：首启后台下载完成后要**立刻热接**进后端（用户不重启）。
 * 这一段只看「壳就绪 → 后端未生效」这个组合，下载本身仍由壳负责。
 */
const modelPack = useModelPackStore();
const approvals = useApprovalsStore();
/**
 * 统一提问（契约 §8）：实例级全局门禁 + 共享弹窗。
 * 事件只是「去重读」的信号；启动 / 重连 / 刷新都从 GET /api/questions/pending 恢复。
 */
const questions = useQuestionsStore();
const arbiter = useModalArbiterStore();
/**
 * 路由可能不存在（组件单测会直接挂载 App，不经过 router）。
 * 读不到路由时按「非对话页」处理：旧的全局入口保持原样，不因为缺路由而渲染崩溃。
 */
let routeRef: ReturnType<typeof useRoute> | undefined;
try {
  routeRef = useRoute();
} catch {
  routeRef = undefined;
}
/**
 * 对话页 v2 自己承载审批与任务入口（统一弹窗 / 左侧任务栏 / 输入区五入口）。
 * 旧的顶部居中悬浮入口只留给互动、设置、调试等页面，避免同一时刻出现两套按钮。
 */
const isConversation = computed(() => routeRef?.name === "conversation");
/**
 * 聊天路由 = 对话 + 互动。两页都由统一审批层接管；旧顶部审批入口/旧弹窗
 * 只留给设置、调试等非聊天页面，避免同一时刻出现两套按钮。
 * 与 WindowChrome 的 hasGlobalBar 口径保持一致（Phase 1-A）。
 */
const isChatRoute = computed(
  () => routeRef?.name === "conversation" || routeRef?.name === "interactive",
);
// R9：当前权限模式是常驻可见的事实，后端一就绪就恢复真实值（见下方 boot()）。
const security = useSecurityStore();

/**
 * 启动状态：后端没应答之前不渲染主界面。
 *
 * 真实事故（2026-09-24）：外壳启动被本机系统程序拖住 1 分 42 秒，窗口一直空白，
 * 用户只能判断"它没启动"。现在这段等待是有内容的，等不到还给原因与重试。
 */
/**
 * 启动时先识别未完成的重置：有未完成状态就**不启动主页/正常会话流程**，
 * 直接显示「重置尚未完成」，把继续/重试交给同一套弹窗（壳负责实际清理与重启）。
 */
const pendingReset = ref<ResetStatus | null>(null);
const bootState = ref<"starting" | "ready" | "failed">("starting");
const bootDetail = ref("");
const waitedSeconds = ref(0);
let ticker: ReturnType<typeof setInterval> | null = null;

function stopTicker() {
  if (ticker) {
    clearInterval(ticker);
    ticker = null;
  }
}

async function boot() {
  bootState.value = "starting";
  bootDetail.value = "";
  waitedSeconds.value = 0;
  const started = Date.now();
  stopTicker();
  ticker = setInterval(() => {
    waitedSeconds.value = Math.floor((Date.now() - started) / 1000);
  }, 1000);
  try {
    await waitForBackend();
    bootState.value = "ready";
    // 后端确实在应答了，才建立事件流与首屏数据（提前连只会连到一个不存在的端口）
    events.connect();
    void ui.load();
    void onboarding.load();
    // 当前权限模式是常驻可见的事实：后端一就绪就恢复真实值（不靠事件）
    void security.load();
    // 审批生命周期 v2：断线/刷新/重启后主动恢复待审批项（旧后端没有该接口时静默跳过）
    void approvals.recoverPending();
    // 统一提问：启动即恢复待答（失败把原因放进 questions.lastError，不伪造空）。
    void questions.refresh();
    // 模型包：磁盘已就位、后端还用着 BM25（上次下载完没热接/刚下完）→ 这次启动顺手接上。
    void modelPack.refresh().then(() => {
      if (modelPack.ready && !modelPack.active) void modelPack.activate();
    });
  } catch (err) {
    bootState.value = "failed";
    bootDetail.value = (err as Error)?.message || "未知原因";
  } finally {
    stopTicker();
  }
}

async function checkResetThenBoot() {
  const status = await getResetStatus();
  if (status.pending) {
    pendingReset.value = status;
    stopTicker();
    return;
  }
  await boot();
}

/**
 * 待答状态只以 GET /api/questions/pending 为准：
 * - QUESTIONS_CHANGED 事件到达 → 重读一次（不拿载荷拼状态）；
 * - 事件流重连（connected 变 true）→ 重读，补上断线期间的变化。
 *
 * 事件流在组件单测里可能被替换成只有 connect() 的桩：读取一律走可选链，
 * 没有事件数组时不建立任何监听副作用。
 */
const eventList = computed<AgentEvent[]>(() => {
  const list = (events as unknown as { events?: AgentEvent[] }).events;
  return Array.isArray(list) ? list : [];
});
let lastSeenEvent: AgentEvent | null = null;
watch(
  () => eventList.value.length,
  () => {
    const list = eventList.value;
    const index = lastSeenEvent ? list.lastIndexOf(lastSeenEvent) : -1;
    // 数组有上限会丢最旧的：找不到上次那条时只看最后一条，避免把旧事件当新事件。
    const fresh = index >= 0 ? list.slice(index + 1) : list.slice(-1);
    lastSeenEvent = list[list.length - 1] ?? lastSeenEvent;
    if (fresh.some((event) => event?.type === "QUESTIONS_CHANGED")) void questions.refresh();
  },
);
watch(
  () => (events as unknown as { connected?: boolean }).connected,
  (connected) => {
    if (connected) void questions.refresh();
  },
);

/**
 * 自动打开的唯一时机：页面与组来源一致（normal→对话页，interactive→互动页）、
 * 没有被用户收起，并且**仲裁器没有别的中央弹窗**（审批优先）。
 */
const questionsPage = computed<"conversation" | "interactive" | "other">(() => {
  const name = routeRef?.name;
  if (name === "conversation") return "conversation";
  if (name === "interactive") return "interactive";
  return "other";
});
const otherModalActive = computed(() =>
  arbiter.stack.some((descriptor) => descriptor.id !== "ask-user"),
);
function maybeAutoOpenQuestions(): void {
  const page = questionsPage.value;
  if (page === "other" || otherModalActive.value) return;
  questions.autoOpen(page);
}
watch([() => questions.pending, questionsPage, otherModalActive], maybeAutoOpenQuestions);

onMounted(() => {
  // 先订阅再启动：首启下载可能在窗口刚起来时就完成，晚订阅会漏掉 ready 事件。
  void modelPack.subscribe();
  // 发送 / 重发的**直接调用**也读同一份门禁（按钮与 Enter 之外的最后一道前端检查）。
  setSendGate(() => questions.sendBlockedReason);
  void checkResetThenBoot();
});
onUnmounted(() => {
  stopTicker();
  setSendGate(null);
});
</script>

<template>
  <!-- 窗口外框：外层 fixed 铺满客户区，留白区透明（透出桌面/阴影带）；
       内层 surface 才有实底、20px 圆角与自绘阴影，并裁切所有非 fixed 内容。
       native/dwm 模式与最大化/贴靠时 --window-frame-pad/--window-radius 归零（见 tokens.css）。 -->
  <div class="window-frame">
    <div class="window-frame__surface">
      <div class="app-shell">
    <!-- 无边框窗口的自定义标题条：系统页眉没了，可拖拽与三个窗口按钮由它补上。
         它是 fixed 的窗口层，所以这里用 padding-top 把页面内容整体让下去一个条高，
         而不是靠浮在上面 —— 否则顶部那一条里的控件会「看得见、点不到」。 -->
    <WindowChrome />
    <!-- 未完成的重置优先于主页与正常启动：应用重开后也显示同一失败状态。 -->
    <ResetApplicationDialog
      v-if="pendingReset"
      :open="true"
      :initial-state="pendingReset"
      @close="pendingReset = null"
    />
    <!-- 启动状态：简洁标识 + 真实状态；超过 10 秒才显示等待秒数，技术细节折叠，失败可重试 -->
    <BootStatus
      v-else-if="bootState !== 'ready'"
      :state="bootState === 'failed' ? 'failed' : 'starting'"
      :waited-seconds="waitedSeconds"
      :detail="bootDetail"
      @retry="boot"
    />
    <template v-else>
      <router-view />
      <!-- 统一提问弹窗：全站唯一一份，挂在 App 层（对话页 / 互动页都可达）。
           审批弹窗优先级更高：仲裁器会让它等审批关闭后再显示（QModal 内置重试）。 -->
      <AskUserModal />
      <!--
        对话页顶部的常驻提示都放在这一个容器里：它们各自 fixed 定位会互相盖住
        （真实情况：一句「上次那项操作没有执行」和「有 N 项操作等待确认」重叠）。
        容器本身不接收点击，只有里面的按钮可点。
      -->
      <!--
        非聊天路由（设置 / 调试 / 星球）的统一审批入口：与聊天页同一个入口语义
        （有待办时亮出、可打开列表），没有待办时也能打开「结果与历史」。
        互动的 DevTaskEntry 仍可见（不与审批混在一起）。
      -->
      <div v-if="!isConversation" class="top-notes">
        <NonChatApprovalEntry v-if="!isChatRoute" />
        <DevTaskEntry />
      </div>
      <!-- 非聊天路由的审批弹窗：与聊天页是同一个 UnifiedApprovalModal（不是第二套按钮） -->
      <UnifiedApprovalLayer v-if="!isChatRoute" :show-memory="false" />
      <!-- 首次引导：真正首次启动，或「本版本还没展示过欢迎页」（刚更新的用户）时展开一次 -->
      <OnboardingWizard v-if="onboarding.showWizard" @done="onboarding.closeForSession()" />
    </template>
    <!-- 全局唯一的用途说明浮层（500ms 悬停 / 聚焦 / 触控长按；由 v-qio-tip 驱动） -->
    <QTipLayer />
    <!-- 顶部短通知 + 全局异常入口/面板 + 任务失败监听 + 输入门控（只挂一次） -->
    <GlobalFeedbackHost />
    <!-- 初始设置未完成的一次性中性提醒：只有真正显示过才记为已提醒（Lead 挂一次） -->
    <SetupIncompleteNotice />
      </div>
    </div>
  </div>
</template>

<style>
:root {
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  color: var(--text-primary);
  /* 透明窗：最外层不能有实底（实底在 .window-frame__surface） */
  background: transparent;
}
* { box-sizing: border-box; }
body { margin: 0; background: transparent; }
/*
 * 窗口外框（0.3.2，唯一一份窗口级几何）：
 * - 外层铺满 WebView 客户区，只负责透明留白；pointer-events:none 让留白带不拦截点击
 *   （留白处的桌面连接/穿透由壳处理，网页层不额外捕获）。
 * - surface 是唯一实底/圆角/阴影来源；overflow:hidden 只裁普通内容，
 *   不影响 fixed 后代（没有 transform/filter/contain，不创建包含块）。
 */
.window-frame {
  position: fixed;
  inset: 0;
  padding: var(--window-frame-pad);
  pointer-events: none;
}
.window-frame__surface {
  position: relative;
  width: 100%;
  height: 100%;
  border-radius: var(--window-radius);
  background: var(--bg-base);
  box-shadow: var(--window-shadow);
  overflow: hidden;
  pointer-events: auto;
}
/* 页面内容相对 surface 铺满；标题条是 fixed 窗口层，这里用 padding-top 让出一条 */
.app-shell { width: 100%; height: 100%; overflow: hidden; padding-top: var(--titlebar-height); }
/*
 * 互动页：全局框周围那圈留白铺的是**板面自己的点阵**。
 *
 * 用户口径（2026-12-09）：「全局栏周围不是板面，现在是伪造的，我需要是真实的」——
 * 所以点阵的间距与相位取 BoardCanvas 发布到 :root 的 --board-dot-*（与板面同一套 dotGridMetrics），
 * 相位再按「板面顶部在表面里的偏移」对齐：板面平移 / 缩放时，这圈点阵跟着一起动，
 * 与板面的接缝处也不会出现两层点。全局框自己保持不透明实底（用户口径：全局框不变）。
 * 只在互动页生效（.interactive-bar 是全局框的类名）。
 */
.window-frame__surface:has(.interactive-bar) {
  background-color: var(--bg-surface);
  background-image: radial-gradient(circle, color-mix(in srgb, var(--accent) 16%, transparent) 0 1px, transparent 1.1px);
  background-size: var(--board-dot-size, 24px) var(--board-dot-size, 24px);
  background-position: var(--board-dot-x, 0) calc(var(--board-dot-y, 0px) + var(--titlebar-height, 32px));
  background-repeat: repeat;
}
:root:not([data-theme="light"]) .window-frame__surface:has(.interactive-bar) {
  background-image: radial-gradient(circle, color-mix(in srgb, var(--accent) 20%, transparent) 0 1px, transparent 1.1px);
}
/*
 * 顶部居中的提示条（待确认的审批 / 上次没执行的操作 / 没做完的开发任务）。
 * 容器 shrink-to-fit，空白区域不挡下面页面的点击。
 */
.top-notes {
  /* 顶部有「还没设置完」横幅时，对话页会把这条浮层让到横幅下面（见 ConversationView）；
     没有横幅时默认落在自定义标题条下方一个边距 —— 标题条是窗口层（z-index 240），
     比这里的 190 高，压在它底下会「看得见、点不到」。 */
  position: fixed; top: var(--qio-top-notes-offset, calc(var(--chrome-top) + 12px)); left: 50%; transform: translateX(-50%);
  z-index: 190; display: flex; flex-direction: column; align-items: center; gap: 8px;
  max-width: min(560px, calc(100vw - 2 * var(--window-frame-inset) - 32px));
  pointer-events: none;
}
</style>
