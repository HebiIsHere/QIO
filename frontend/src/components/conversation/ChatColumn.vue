<script setup lang="ts">
import { vQioTip } from "../../composables/useQioTip";
/**
 * 中央对话工作区（B 负责完整实现）。
 *
 * 结构（自上而下）：
 *   话题与历史接续只读显示在窗口全局栏（本列不再有话题栏 / 话题说明面板）
 *   历史续接起点不在这里重复：它统一显示在输入框上方（ComposerEntries 的接续行）。
 *   全局状态区（历史读取失败 / 连接与同步异常 / 错误 / 警告 / 凭据 / 兼容模式 / 布局保存失败）
 *   消息流（MessageStream：虚拟列表、流式、工具详情、轮次状态、回到最新）
 *   底部候选（高影响知识候选，需要用户决定时才出现）
 *   输入区（ComposerDock：五入口 + 模式切换 + 输入气泡；固定贴底）
 *
 * 两条迁移：
 * - 上次没执行的消息、失败原文、草稿恢复 → 输入区上方入口①（不再放在流里的横幅）；
 * - 排队消息 → 入口④；话题切换建议 → 入口③；用户消息恢复 → 入口①。
 * 全局异常只影响「整个对话」时才出现在顶部状态区，轮次自己的失败留在那一轮里。
 */
import { computed, ref, watch } from "vue";
import { useSessionStore } from "../../stores/session";
import { useEventStore } from "../../stores/events";
import { useConversationShellStore } from "../../stores/conversationShell";
import { restoreRuntimeState } from "../../stores/restore";
import MessageStream from "../MessageStream.vue";
import ComposerDock from "./ComposerDock.vue";

const session = useSessionStore();
const events = useEventStore();
const shell = useConversationShellStore();

/* ------------------------------------------------------------------ */
/* 全局状态区                                                          */
/* ------------------------------------------------------------------ */

interface StatusAction {
  label: string;
  to?: string;
  run?: () => void;
  busy?: boolean;
}

interface StatusNotice {
  id: string;
  tone: "error" | "warn" | "quiet";
  tag: string;
  text: string;
  actions: StatusAction[];
}

const resyncRetrying = ref(false);

async function retryResync(): Promise<void> {
  if (resyncRetrying.value) return;
  resyncRetrying.value = true;
  try {
    await restoreRuntimeState("resync");
  } finally {
    resyncRetrying.value = false;
  }
}

function retryHistory(): void {
  void session.retryHistory();
}

function retryLayoutSave(): void {
  void shell.flush();
}

function reconnectEvents(): void {
  events.connect();
}

/**
 * 只收「影响整个对话」且需要就地处理的真实状态：
 * 历史读取失败（不是没有历史）、连接/同步异常、全局错误、
 * 能力降级（兼容模式）、布局偏好保存失败。
 *
 * **整体性异常统一走顶部全局异常入口**（B 的 GlobalIssueEntry）：
 * 凭据不可用 / 模型不可用 / 连接中断这类跨页问题不再在这里重复一条常驻警告
 * —— 同一条事实在页面里说两遍会让人以为有两件事要处理。store 字段
 * （events.credentialNotice / session.warning）保留，由全局入口使用。
 * 单轮失败 / 中断 / 取消不在这里 —— 它们由对应轮次自己说明（TurnProcess）。
 */
const statusNotices = computed<StatusNotice[]>(() => {
  const out: StatusNotice[] = [];
  if (session.history.status === "error") {
    out.push({
      id: "history",
      tone: "quiet",
      tag: "历史",
      text: "历史记录暂时无法读取（已经加载的内容仍保留）",
      actions: [{ label: "重试", run: retryHistory }],
    });
  }
  if (session.resyncState === "failed") {
    out.push({
      id: "resync",
      tone: "warn",
      tag: "同步",
      text: "断线后的状态同步没有完成：当前显示可能不是最新",
      actions: [{ label: "重新同步", run: () => void retryResync(), busy: resyncRetrying.value }],
    });
  } else if (session.resyncState === "resyncing") {
    out.push({
      id: "resyncing",
      tone: "quiet",
      tag: "同步",
      text: "连接恢复后正在同步最新状态…",
      actions: [],
    });
  }
  if (events.error) {
    out.push({
      id: "connection",
      tone: "warn",
      tag: "连接",
      text: events.error,
      actions: [{ label: "重新连接", run: reconnectEvents }],
    });
  }
  if (session.lastError) {
    out.push({
      id: "lastError",
      tone: "error",
      tag: "错误",
      text: session.lastError,
      actions: [
        { label: "查看详情", to: "/debug" },
        { label: "前往设置", to: "/settings" },
      ],
    });
  } else if (session.lastTurnOutcome?.status === "cancelled") {
    // 取消是正常结局：安静地说一声（具体轮次状态仍由那一轮自己的过程区说明）
    out.push({
      id: "cancelled",
      tone: "quiet",
      tag: "已停止",
      text: "这一轮已按你的要求停止，可以继续输入",
      actions: [],
    });
  } else if (session.lastTurnOutcome?.status === "incomplete") {
    // 不完整结束：已收到的正文保留，但这**不是完成**（重试入口在过程区里）
    out.push({
      id: "incomplete",
      tone: "quiet",
      tag: "未完成",
      text: "这一轮没有正常结束：回答可能不完整，可以在过程区里重试",
      actions: [],
    });
  }
  if (events.fallbackNotice) {
    out.push({
      id: "fallback",
      tone: "quiet",
      tag: "兼容模式",
      text: events.fallbackNotice,
      actions: [{ label: "知道了", run: () => { events.fallbackNotice = null; } }],
    });
  }
  if (shell.saveError) {
    out.push({
      id: "layout",
      tone: "warn",
      tag: "布局",
      text: shell.saveError,
      actions: [{ label: "重试保存", run: retryLayoutSave }],
    });
  }
  return out;
});

/* ------------------------------------------------------------------ */
/* 底部让位 / 键盘                                                    */
/* ------------------------------------------------------------------ */

/** 底部候选块：按输入区真实高度让位（输入区是固定贴底的气泡） */

function focusComposer(e: MouseEvent): void {
  const el = document.getElementById("composer-input");
  if (!el) return;
  e.preventDefault();
  (el as HTMLTextAreaElement).focus();
}

/* 话题说明面板已随话题栏一起下线（话题与历史接续只读显示在全局栏），
   本列不再需要 Esc 处理，也没有注册/注销的全局监听。 */
</script>

<template>
  <section class="chat-column" aria-label="对话工作区" data-qio-scope="chat" data-qio-fit>
    <a class="skip-link" href="#composer-input" @click="focusComposer">跳到输入框</a>

    <!-- 全局状态区：只放影响整个对话的事项（轮次内部状态留在轮次里） -->
    <div v-if="statusNotices.length" class="status-zone" data-qio-fit>
      <div
        v-for="notice in statusNotices"
        :key="notice.id"
        class="notice"
        :class="notice.tone === 'error' ? 'err' : notice.tone"
        :data-notice="notice.id"
        :data-test="notice.id === 'incomplete' ? 'turn-incomplete-notice' : undefined"
        :role="notice.tone === 'error' ? 'alert' : 'status'"
        data-qio-fit
      >
        <span class="kind mono">{{ notice.tag }}</span>
        <span class="text">{{ notice.text }}</span>
        <template v-for="action in notice.actions" :key="action.label">
          <router-link v-if="action.to" class="link" :to="action.to">{{ action.label }}</router-link>
          <button
            v-else
            class="link"
            type="button"
            :disabled="action.busy"
            @click="action.run?.()"
          >
            {{ action.busy ? `${action.label}…` : action.label }}
          </button>
        </template>
      </div>
    </div>

    <!--
      消息框（2026-10-27 改版）：消息流与底部输入块（入口按钮行 / 模式切换 / 输入胶囊 /
      记忆星球入口）在**同一个圆角框**里。输入框上方的入口按钮出现、换行时只在框内
      向上生长 —— 输入胶囊不被推动，模式切换与星球入口始终和输入胶囊同一条中心线。
    -->
    <div class="chat-box" data-qio-fit>
      <MessageStream class="message-stage" />
      <ComposerDock>
        <template #planet><slot name="planet" /></template>
      </ComposerDock>
    </div>
  </section>
</template>

<style scoped>
.chat-column {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  height: 100%;
  /* 透明：外层工作区已经是统一的圆角底，中央列不再铺一块直角背景 */
  background: transparent;
  color: var(--text-primary);
  font-family: var(--sans);
  position: relative;
  /* 卡片/区块间距的唯一来源：话题卡 ↔ 状态区 ↔ 聊天卡都用它（不再由子项各自写 margin）。 */
  gap: var(--conversation-card-gap, 12px);
}
/* ---- 全局状态区 ---- */
.status-zone {
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 4px;
  /* 纵向间距由 .chat-column 的 gap 统一；这里只保留与左右内容对齐的 12px 内缩。 */
  margin: 0 var(--sp-3);
  min-width: 0;
}
.notice {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 6px 12px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-surface);
  font-size: var(--fs-sm);
  min-width: 0;
}
.notice.err {
  border-color: var(--border-danger);
  color: var(--danger);
}
.notice.warn {
  border-color: var(--warning);
}
.notice.quiet {
  color: var(--text-secondary);
}
.notice .kind {
  flex: none;
  font-size: 10.5px;
  letter-spacing: 0.08em;
  padding: 1px 8px;
  border-radius: var(--r-pill);
  border: 1px solid currentColor;
  opacity: 0.85;
}
.notice .text {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}
.notice .link {
  flex: none;
  align-self: baseline;
  padding: 0;
  border: none;
  background: none;
  font: inherit;
  color: var(--link);
  text-decoration: none;
  cursor: pointer;
  overflow-wrap: anywhere;
}
.notice .link:hover {
  text-decoration: underline;
}
.notice .link:disabled {
  color: var(--text-muted);
  text-decoration: none;
  cursor: default;
}
/* ---- 消息流 / 底部候选 ---- */
/* 消息框：消息流 + 底部输入块（输入胶囊 / 模式切换 / 星球入口 / 入口按钮行）同一个框。
   边框、圆角、底色都在这一层；消息流自己不再画表面。
   左右留白由 --chat-pad-inline 同时供给消息流与输入区（统一）。 */
.chat-box {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  /* 与话题/状态区的间距由 .chat-column 的 gap 提供（此前与 topic-bar margin 叠加成 24px）。 */
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-base);
  overflow: clip;
  --chat-pad-inline: 12px;
  --chat-pad-bottom: 12px;
}
.message-stage {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  border: none;
  border-radius: 0;
  background: transparent;
}
.skip-link {
  position: absolute;
  left: -9999px;
  top: 0;
  z-index: 5;
}
.skip-link:focus {
  left: 12px;
  top: 8px;
  padding: 6px 10px;
  background: var(--bg-elevated);
  border: 1px solid var(--accent);
  border-radius: var(--qio-ui-radius);
  color: var(--text-strong);
}
</style>