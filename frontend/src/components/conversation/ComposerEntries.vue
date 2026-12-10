<script setup lang="ts">
import { vQioTip } from "../../composables/useQioTip";
/**
 * 输入框正上方紧邻的五个图标入口（B）。
 *
 * 规则（契约 §6）：
 * - 有事项才显示；没有就不占位置（不常驻横幅）；
 * - 默认全部收起；每次最多展开一个；打开另一项收起当前；再点当前收起；
 * - 收起 ≠ 处理完成 / 忽略 / 删除 —— 面板只是折叠，记录与状态原样保留；
 * - 待审批入口**不展开面板**：它直接打开统一审批弹窗（D 的实现），并收起其余四项。
 *
 * 图标本身不自证用途：每个入口都有 title / aria-label / aria-expanded，键盘可聚焦。
 */
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useSessionStore } from "../../stores/session";
import { useApprovalsStore } from "../../stores/approvals";
import { useChatViewportStore } from "../../stores/chatViewport";
import { useApprovalResultsStore } from "../../stores/approvalResults";
import { useUnifiedApprovalsStore } from "../../stores/unifiedApprovals";
import { vQioScrollbar } from "../../composables/useQioScrollbars";
import SendIssuesPanel from "./SendIssuesPanel.vue";
import QueuePanel from "./QueuePanel.vue";
import {
  COMPOSER_ENTRY_TEXT,
  deriveComposerEntries,
  localQueuedOf,
  snippetOf,
  type ComposerEntryBadge,
  type ComposerEntryId,
} from "./entries";

/**
 * 调用方额外挂进**同一条事项行**的入口（Phase 3-C：恢复 / 重试 / 其它事项）。
 *
 * 它们与内置五入口共用同一个展开状态 —— 同一时刻最多展开一个普通事项
 * （审批入口仍然直接打开统一弹窗，不展开面板）。
 * 默认空数组：对话页行为一字不变。
 */
export interface ExtraComposerEntry {
  id: string;
  title: string;
  hint?: string;
  /** 需要用户处理的事项数量；0 / 未给时不显示数字，只显示状态点。 */
  count?: number;
  tone?: "warn" | "info" | "plain";
  /** false 显式隐藏（例如能力未上线时由调用方决定不占位）。 */
  visible?: boolean;
  /** true：像审批入口一样不展开面板（由调用方在 extra-open 里自己处理）。 */
  opensModal?: boolean;
}

const props = withDefaults(
  defineProps<{
    /** 仅用于读屏文案定位（对话页 / 互动页），不改变任何行为。 */
    context?: "conversation" | "interactive";
    /** 额外入口（同上）；不传 = 内置五入口。 */
    extraEntries?: ExtraComposerEntry[];
    /**
     * 紧凑模式：不渲染整行，只渲染一个 28×28 的「事项」按钮 + 向上弹出的列表。
     * 供互动页把事项收进板面工具栏（放在「添加」左边）。
     */
    compact?: boolean;
  }>(),
  { context: "conversation", extraEntries: () => [], compact: false },
);

const emit = defineEmits<{
  /** 一个额外事项被打开（含 opensModal 的显式打开请求）。 */
  "extra-open": [id: string];
  /** 一个额外事项被收起（不删除任何记录）。 */
  "extra-close": [id: string];
}>();

const session = useSessionStore();
const approvals = useApprovalsStore();
// 「回到最新」与消息流共用同一份真实阅读状态（跟随 / 未读），不另造一套
const viewport = useChatViewportStore();
// ⑤ 的数量与打开动作走统一审批队列：工具/权限类 + 知识保存类按身份去重后的有效数量。
const unified = useUnifiedApprovalsStore();
// F02：结果与历史也走同一个 ⑤ 入口（0 待办时仍可达），不新增第二套常驻按钮。
const results = useApprovalResultsStore();

/** 当前展开的入口（null = 全部收起）：内置与额外入口共用这一个状态。 */
const openEntry = ref<string | null>(null);
/** 紧凑模式下的「事项列表」是否展开（与面板互斥：选一项后列表收起、面板出现）。 */
const listOpen = ref(false);

const extraVisible = computed(() => props.extraEntries.filter((entry) => entry.visible !== false));
const extraById = computed(() => new Map(props.extraEntries.map((entry) => [entry.id, entry])));
const openExtra = computed(() =>
  openEntry.value ? extraById.value.get(openEntry.value) ?? null : null,
);

const entries = computed(() =>
  deriveComposerEntries({
    sendIssues: {
      failedSends: session.failedSendsForTopic(session.currentTopicId),
      pendingSends: session.unresolvedSendsForTopic(session.currentTopicId),
      displacedDrafts: session.displacedDraftsForTopic(session.currentTopicId),
      interruptedTurnIds: session.interruptedTurns.map((turn) => turn.turn_id),
      interruptedNotice: session.interruptedNotice,
      draftSaveFailed: session.draftSaveStatus === "error",
      storageWriteError: session.failedSendPersistError,
      storageReadError: session.failedSendReadError,
    },
    // 入口③：本对话有等待选择话题的申请（只读派生自统一审批队列）。
    // 旧 TOPIC_SWITCH_SUGGESTED 的可执行确认路径已退役，这里不再建立第二套建议状态。
    topicSwitch: Boolean(session.topicApprovalPending),
    queue: session.turnQueue,
    localQueued: localQueuedOf(session.messages),
    approvals: unified.count,
  }),
);

/**
 * ⑤ 是否可见（F02）。
 *
 * 原有规则「没有事项就不占位置」保留；「审批结果与历史」本身也是需要可达的事项：
 * 有待办、有历史结果、或恢复/历史读取失败时，⑤ 都在（失败时用户才能点开重试）。
 * 完全空白（无待办、无历史、无错误）时仍不显示空入口。
 */
const showApprovalEntry = computed(
  () =>
    unified.count > 0 ||
    results.hasAny ||
    Boolean(results.historyError) ||
    Boolean(approvals.recoveryError),
);

const visibleEntries = computed(() =>
  entries.value
    .filter((entry) => entry.visible || (entry.id === "approvals" && showApprovalEntry.value))
    .map((entry) =>
      entry.id === "approvals" ? { ...entry, visible: true, count: unified.count } : entry,
    ),
);

/** 紧凑模式的合计数量与「有无事项」。 */
const mattersItems = computed(() => [...visibleEntries.value, ...extraVisible.value]);
const mattersTotal = computed(() =>
  mattersItems.value.reduce((sum, entry) => sum + (Number(entry.count) || 0), 0),
);
const mattersAny = computed(() => mattersItems.value.length > 0);
/** 规整成列表行：id / 标题 / 数量（数量缺失按 0，模板里不做可选链判断）。 */
const matterRows = computed(() =>
  mattersItems.value.map((entry) => ({
    id: entry.id,
    title: (entry as { title?: string }).title ?? "",
    count: Number(entry.count) || 0,
  })),
);

/** 紧凑列表里的一项叫什么：审批用更能说明用途的名字，其余沿用原入口标题。 */
function matterLabel(entry: { id: string; title?: string }): string {
  if (entry.id === "approvals") return "待审批 / 结果与历史";
  const text = COMPOSER_ENTRY_TEXT[entry.id as ComposerEntryId];
  return text?.title ?? entry.title ?? entry.id;
}

/** 列表里点一项：列表收起，交给 toggle 打开对应的面板 / 统一审批弹窗。 */
function openMatter(id: string): void {
  listOpen.value = false;
  if (openEntry.value === id) return;
  toggle(id);
}

/**
 * 「回到最新消息」入口（§三）：
 * - 只有用户离开底部、且当前确实有消息时出现；
 * - 放在辅助入口行**固定顺序的末尾**，与其它入口同一尺寸/间距；
 * - 只改变阅读位置，不取消「从历史继续」选择、不改消息状态。
 */
const showBackToLatest = computed(
  () => !viewport.following && session.messages.length > 0,
);
/** 「回到最新消息」在本页是否真的作为入口出现：互动页把它放在操作行正中，这条入口不渲染。 */
const backToLatestEntryVisible = computed(
  () => showBackToLatest.value && props.context !== "interactive",
);
/**
 * 入口行是否真的有东西：只有真空时整行不渲染。
 * 否则互动页滚上去时（只剩「回到最新消息」一条、而它又不在这里渲染）会撑出 12px 空行，
 * 把整个操作行顶高 12px —— 按钮位置在「跟着最新消息」和「往上翻」之间跳。
 */
const showEntryRow = computed(
  () =>
    !props.compact &&
    (visibleEntries.value.length > 0 ||
      extraVisible.value.length > 0 ||
      backToLatestEntryVisible.value),
);
const backToLatestLabel = computed(() =>
  viewport.unseen > 0
    ? `回到最新消息（${viewport.unseen} 条新消息）`
    : "回到最新消息",
);
function backToLatest(): void {
  viewport.requestBackToLatest();
}

/** 展开中的入口如果不再有事项（被处理完 / 切了话题 / 调用方隐藏），面板自动收起（状态本身不动）。 */
watch(
  [visibleEntries, extraVisible],
  ([list, extras]) => {
    if (!openEntry.value) return;
    if (list.some((entry) => entry.id === openEntry.value)) return;
    if (extras.some((entry) => entry.id === openEntry.value)) return;
    openEntry.value = null;
  },
);

function toggle(id: string) {
  const extra = extraById.value.get(id);
  if (extra) {
    // 额外入口：opensModal 只发出打开请求（由调用方决定打开什么），不展开面板
    if (extra.opensModal) {
      openEntry.value = null;
      emit("extra-open", id);
      return;
    }
    if (openEntry.value === id) {
      openEntry.value = null;
      emit("extra-close", id);
      return;
    }
    openEntry.value = id;
    emit("extra-open", id);
    return;
  }
  if (id === "topicSwitch") {
    /**
     * 话题申请：旧确认条已退役。入口只打开**同一份**申请的统一弹窗，
     * 一切决定（转到/新建/在当前话题回答）都走统一审批路径；
     * 这里不展开面板、不提交、不改 Anchor、不动草稿归属。
     */
    openEntry.value = null;
    const key = session.topicApprovalKey;
    if (key) unified.openTopicApproval(key);
    return;
  }
  if (id === "approvals") {
    // 审批：直接打开统一弹窗并收起其余事项（不在这里放内联批准/拒绝按钮）。
    // unified.open() 按类型分派：工具/权限仍走既有审批接口，知识走知识原子接口。
    // 没有待办时打开同一个弹窗的「结果与历史」——入口仍然只有这一个（F02）。
    openEntry.value = null;
    if (unified.count === 0) {
      unified.openResults();
    } else {
      unified.open();
    }
    return;
  }
  openEntry.value = openEntry.value === id ? null : id;
}

function close() {
  if (openEntry.value) emit("extra-close", openEntry.value);
  openEntry.value = null;
}

/**
 * ⑤ 的读屏/悬停文案（F02 入口可访问名）。
 *
 * 宽口径验收会用「执行结果 / 审批历史 / 结果与历史」匹配入口，所以这里必须
 * 明确写出能打开什么；失败状态也要说清（不是「0 项申请」）。
 */
/** 入口上的可见失败标记（F04）：只有真的读取失败时才出现；没有错误时不渲染。 */
const approvalEntryError = computed(() => {
  if (approvals.recoveryError) return "恢复待审批项失败";
  if (results.historyError) return "审批历史读取失败";
  return "";
});

function approvalEntryLabel(entry: ComposerEntryBadge): string {
  if (entry.count > 0) {
    return `待审批申请（${entry.count} 项）：打开统一审批窗口，可切换查看审批结果与历史`;
  }
  if (approvals.recoveryError) return "审批：待审批列表读取失败，打开查看原因与重试";
  if (results.historyError) return "审批结果与历史：历史读取失败，打开查看原因与重试";
  return "审批结果与历史：查看审批最终结果与后端历史（只读，刷新后仍可查看）";
}

function extraAriaLabel(entry: ExtraComposerEntry): string {
  const hint = entry.hint ? "：" + entry.hint : "";
  const count = entry.count && entry.count > 0 ? "（" + entry.count + " 项）" : "";
  return entry.title + hint + count;
}

/** 供外层主动收起（例如切页 / 打开板面弹层）。 */
function closeAll() {
  close();
}

defineExpose({ closeAll, openId: computed(() => openEntry.value) });

/** Esc 收起当前面板（不动任何记录） */
function onKeydown(event: KeyboardEvent) {
  if (event.key !== "Escape" || !openEntry.value) return;
  event.stopPropagation();
  close();
}

const panelTitle = computed(() => {
  if (!openEntry.value) return null;
  const extra = extraById.value.get(openEntry.value);
  if (extra) return { title: extra.title, hint: extra.hint ?? "" };
  if (openEntry.value === "approvals") return null;
  return COMPOSER_ENTRY_TEXT[openEntry.value as ComposerEntryId] ?? null;
});
</script>

<template>
  <div class="composer-entries" :class="{ compact: props.compact }" data-qio-fit @keydown="onKeydown">
    <!-- 紧凑模式（互动页工具栏）：一个 28×28 的「事项」按钮，点开向上列出五类事项 -->
    <template v-if="props.compact">
      <button
        v-if="mattersAny"
        class="entry-btn matters-trigger"
        type="button"
        data-entry="matters"
        :aria-expanded="listOpen ? 'true' : 'false'"
        aria-label="事项：发送异常、话题申请、待发送消息、待审批"
        v-qio-tip="'事项：发送异常 / 话题申请 / 待发送 / 审批'"
        @click="listOpen = !listOpen"
      >
        <svg class="ico" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round">
          <path d="M3 4.5h10M3 8h10M3 11.5h6" />
        </svg>
        <span v-if="mattersTotal > 0" class="count">{{ mattersTotal }}</span>
        <span v-else class="dot" aria-hidden="true"></span>
      </button>
      <section v-if="listOpen" class="panel matters-list" role="dialog" aria-label="事项">
        <header class="panel-head">
          <span class="panel-title">事项</span>
          <span class="panel-hint mono">点一项查看</span>
          <button class="panel-close" type="button" aria-label="关闭事项列表" @click="listOpen = false">×</button>
        </header>
        <div class="panel-body" data-qio-fit>
          <button
            v-for="entry in matterRows"
            :key="'m-' + entry.id"
            class="matters-row"
            type="button"
            :data-entry="entry.id"
            @click="openMatter(entry.id)"
          >
            <span class="matters-label">{{ matterLabel(entry) }}</span>
            <span v-if="entry.count > 0" class="matters-count">{{ entry.count }}</span>
            <span v-else class="matters-dot" aria-hidden="true"></span>
          </button>
          <p v-if="!mattersItems.length" class="matters-empty">没有需要处理的事项</p>
        </div>
      </section>
    </template>

    <!-- 面板在前（贴着输入区向上生长），图标行紧随输入框上缘 -->
    <transition name="qio-rise">
      <section
        v-if="openEntry && panelTitle"
        class="panel"
        role="region"
        :data-panel="openEntry"
        :aria-label="panelTitle.title"
        data-qio-fit
      >
        <header class="panel-head">
          <span class="panel-title">{{ panelTitle.title }}</span>
          <span class="panel-hint mono">{{ panelTitle.hint }}</span>
          <button
            class="panel-close"
            type="button"
            :aria-label="`收起${panelTitle.title}（不会处理或删除其中事项）`"
            @click="close"
          >
            ×
          </button>
        </header>
        <div class="panel-body" data-qio-fit v-qio-scrollbar="{ policy: 'auto', axis: 'y' }">
          <SendIssuesPanel v-if="openEntry === 'sendIssues'" />
          <QueuePanel v-else-if="openEntry === 'queue'" @open-send-issues="openEntry = 'sendIssues'" />

          <!--
            调用方挂进来的额外事项（恢复 / 重试 / 其它）：与内置入口共用同一个展开状态，
            因此同一时刻最多展开一个普通事项；审批入口仍然不占面板（直接开统一弹窗）。
          -->
          <div
            v-else-if="openExtra"
            class="simple extra-panel"
            :data-section="'extra:' + openExtra.id"
            :data-extra-entry="openExtra.id"
          >
            <slot name="extra-panel" :id="openExtra.id" :entry="openExtra" />
          </div>
        </div>
      </section>
    </transition>

    <div
      v-if="showEntryRow"
      class="entry-row"
      role="toolbar"
      :aria-label="props.context === 'interactive' ? '输入区事项入口' : '输入区快捷入口'"
      data-qio-fit
    >
      <button
        v-for="entry in visibleEntries"
        :key="entry.id"
        class="entry-btn"
        type="button"
        :data-entry="entry.id"
        :data-tone="entry.tone"
        :aria-expanded="openEntry === entry.id ? 'true' : 'false'"
        :aria-label="entry.id === 'approvals' ? approvalEntryLabel(entry) : `${COMPOSER_ENTRY_TEXT[entry.id].title}：${COMPOSER_ENTRY_TEXT[entry.id].hint}${entry.count > 0 ? `（${entry.count} 项）` : ''}`"
        v-qio-tip="entry.id === 'approvals' ? approvalEntryLabel(entry) : `${COMPOSER_ENTRY_TEXT[entry.id].title} — ${COMPOSER_ENTRY_TEXT[entry.id].hint}`"
        @click="toggle(entry.id)"
      >
        <svg class="ico" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round">
          <template v-if="entry.id === 'sendIssues'">
            <path d="M8 1.9 14.7 13.4H1.3Z" />
            <path d="M8 6v3.1" />
            <circle cx="8" cy="11.4" r="0.55" fill="currentColor" stroke="none" />
          </template>
          <template v-else-if="entry.id === 'topicSwitch'">
            <path d="M2.2 5.2h10.2M9.6 2.4l2.8 2.8-2.8 2.8" />
            <path d="M13.8 10.8H3.6M6.4 8l-2.8 2.8 2.8 2.8" />
          </template>
          <template v-else-if="entry.id === 'queue'">
            <path d="M2.6 4h10.8M2.6 8h10.8M2.6 12h6.2" />
          </template>
          <template v-else>
            <path d="M8 1.6 13.5 3.6v4.1c0 3-2.2 5.2-5.5 6.4-3.3-1.2-5.5-3.4-5.5-6.4V3.6Z" />
            <path d="M5.6 7.8 7.3 9.5l3.2-3.4" />
          </template>
        </svg>
        <span v-if="entry.count > 0" class="count mono">{{ entry.count }}</span>
        <span
          v-else-if="entry.tone === 'warn' && !(entry.id === 'approvals' && approvalEntryError)"
          class="dot"
          aria-hidden="true"
        ></span>
        <!-- F04：读取失败要**看得见**（不只在 aria-label 里）：入口角上的警示标 -->
        <span
          v-if="entry.id === 'approvals' && approvalEntryError"
          class="entry-error"
          data-test="approval-entry-error"
          v-qio-tip="approvalEntryError + '（打开查看原因与重试）'"
          aria-hidden="true"
        >!</span>
        <span v-if="entry.id === 'queue'" class="entry-label">排队</span>
        <span v-else-if="entry.id === 'approvals'" class="entry-label">审批</span>
      </button>

      <!-- 额外事项入口（调用方提供；与内置入口共用展开状态） -->
      <button
        v-for="entry in extraVisible"
        :key="'extra-' + entry.id"
        class="entry-btn"
        type="button"
        :data-entry="entry.id"
        :data-extra="'1'"
        :data-tone="entry.tone ?? 'plain'"
        :aria-expanded="openEntry === entry.id ? 'true' : 'false'"
        :aria-label="extraAriaLabel(entry)"
        v-qio-tip="entry.hint ? entry.title + ' — ' + entry.hint : entry.title"
        @click="toggle(entry.id)"
      >
        <svg class="ico" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round">
          <path d="M8 2.2v11.6M2.2 8h11.6" />
        </svg>
        <span v-if="entry.count && entry.count > 0" class="count mono">{{ entry.count }}</span>
        <span v-else-if="(entry.tone ?? 'plain') === 'warn'" class="dot" aria-hidden="true"></span>
      </button>

      <!--
        回到最新：固定顺序的末尾。强调色实底 + 白色向下箭头；
        角标用页面底色 + 强调色文字，与实底清楚区分（不把所有辅助按钮都染成强调色）。
      -->
      <button
        v-if="backToLatestEntryVisible"
        class="entry-btn back-latest"
        type="button"
        data-entry="backToLatest"
        data-test="back-to-latest"
        :aria-label="backToLatestLabel"
        v-qio-tip="backToLatestLabel"
        @click="backToLatest"
      >
        <svg class="ico" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
          <path d="M8 2.6v10.8M3.4 8.6 8 13.2l4.6-4.6" />
        </svg>
        <span v-if="viewport.unseen > 0" class="count mono" aria-hidden="true">{{ viewport.unseen }}</span>
      </button>
    </div>

  </div>
</template>

<style scoped>
.composer-entries {
  min-width: 0;
}
.panel {
  /* 打开的面板是真实交互区：只有它（和按钮）接收点击，空白仍可滚动 / 选择正文。 */
  pointer-events: auto;
  margin-bottom: 8px;
  min-width: 0;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  overflow: hidden;
}
.panel-head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  padding: 7px 10px 4px;
  min-width: 0;
}
.panel-title {
  font-family: var(--serif);
  font-size: var(--fs-sm);
  color: var(--text-strong);
}
.panel-hint {
  flex: 1;
  min-width: 0;
  color: var(--text-faint);
  font-size: 10.5px;
  overflow-wrap: anywhere;
}
.panel-close {
  flex: none;
  border: none;
  background: none;
  padding: 0 2px;
  color: var(--text-muted);
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
}
.panel-close:hover {
  color: var(--text-strong);
}
.panel-close:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.panel-body {
  max-height: min(34vh, 320px);
  overflow-y: auto;
  overflow-x: clip;
  padding: 4px 10px 10px;
  min-width: 0;
}
.simple {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}
.simple .line {
  margin: 0;
  color: var(--text-primary);
  font-size: var(--fs-sm);
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.simple .sub {
  margin: 0;
  color: var(--text-muted);
  font-size: var(--fs-xs);
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}
.simple .qio-btn {
  height: auto;
  padding: 3px 10px;
  font-size: 11.5px;
  border-radius: var(--qio-ui-radius);
}
.feedback {
  margin: 0;
  color: var(--text-secondary);
  font-size: var(--fs-xs);
  overflow-wrap: anywhere;
}
.feedback.err {
  color: var(--danger);
}
.entry-row {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
  /* 行容器不拦截点击：只有真实按钮可点，按钮之间的空白交给消息区。 */
  pointer-events: none;
  /* 入口按钮行与胶囊之间统一 12px；上方的间距由消息区自身 padding-bottom 12px 提供
     （配合 ComposerDock 里 .composer-entries:has(.entry-row) 去掉底部外边距）。 */
  padding: 0 0 var(--chat-pad-bottom, 12px);
}
.entry-btn {
  position: relative;
  pointer-events: auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  padding: 0;
  border: 1px solid var(--border-subtle);
  border-radius: 50%;
  background: var(--bg-elevated);
  color: var(--text-secondary);
  font-family: var(--sans);
  font-size: var(--fs-xs);
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease-1), border-color var(--dur-fast) var(--ease-1),
    background var(--dur-fast) var(--ease-1);
}
.entry-btn:hover,
.entry-btn[aria-expanded="true"] {
  color: var(--text-strong);
  border-color: var(--border-subtle);
  background: var(--layer-hover);
}
.entry-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.entry-btn[data-tone="warn"] {
  color: var(--warning);
}
.entry-btn[data-tone="warn"]:hover {
  color: var(--warning);
  border-color: var(--warning);
}
.entry-btn .ico {
  width: 16px;
  height: 16px;
  flex: none;
}
.entry-label {
  display: none;
}
.entry-btn .count {
  position: absolute;
  top: -4px;
  right: -4px;
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border: 1px solid var(--bg-elevated);
  border-radius: var(--r-pill);
  background: var(--accent);
  color: var(--on-accent);
  font-size: 9px;
  line-height: 13px;
  text-align: center;
}
/* 回到最新：强调色实底、白色箭头；尺寸/图标/间距与其它入口一致，不加光晕 */
.entry-btn.back-latest {
  border-color: var(--accent);
  background: var(--accent);
  color: var(--on-accent);
}
.entry-btn.back-latest:hover {
  border-color: var(--accent-hover);
  background: var(--accent-hover);
  color: var(--on-accent);
}
.entry-btn.back-latest:active {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
  color: var(--on-accent);
}
.entry-btn.back-latest .count {
  border-color: var(--bg-surface);
  background: var(--bg-surface);
  color: var(--accent);
}
.entry-btn .dot {
  position: absolute;
  top: 2px;
  right: 2px;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--warning);
}
/* 读取失败的警示标：绝对定位，不参与布局（480px 也不会把图标行挤坏） */
.entry-btn .entry-error {
  position: absolute;
  left: -3px;
  bottom: -3px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  border: 1px solid var(--bg-elevated);
  background: var(--danger);
  color: var(--bg-base);
  font-family: var(--mono);
  font-size: 9px;
  font-weight: 700;
  line-height: 1;
}
.entry-label {
  letter-spacing: 0.02em;
}

/* 紧凑模式（互动页工具栏）：28×28 图标，列表/面板向上弹出，不占输入框上方一行 */
.composer-entries.compact { position: relative; display: inline-flex; align-items: center; }
.composer-entries.compact .matters-trigger { width: 28px; height: 28px; padding: 0; display: inline-flex; align-items: center; justify-content: center; }
.composer-entries.compact .panel { position: absolute; right: 0; bottom: calc(100% + 8px); width: 264px; max-height: 320px; z-index: 40; }
.composer-entries.compact .matters-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%; padding: 7px 8px; border-radius: 8px; border: 1px solid transparent; background: transparent; color: var(--text-primary); font: inherit; text-align: left; cursor: pointer; }
.composer-entries.compact .matters-row:hover, .composer-entries.compact .matters-row:focus-visible { background: var(--bg-inset); border-color: var(--border-subtle); }
.composer-entries.compact .matters-count { min-width: 18px; padding: 0 6px; border-radius: 9px; background: var(--accent); color: var(--on-accent); font-size: 11px; line-height: 18px; text-align: center; }
.composer-entries.compact .matters-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--warning); }
.composer-entries.compact .matters-empty { margin: 6px; color: var(--text-secondary); font-size: 12px; }
</style>