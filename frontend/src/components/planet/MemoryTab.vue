<script setup lang="ts">
/**
 * 记忆标签页（契约 §3.5 / A 交付 §4）。
 *
 * 三层浏览，每一层都保留上一层的状态（列表滚动、搜索词、打开的条目）：
 *   话题列表（进行中 / 已结束分组 + 搜索 + 结束/恢复）
 *     → 话题概览（名称/概览、讨论记录预览、关联知识、关联实体、对话当前话题）
 *       → 完整讨论记录（真实 api.fragmentMessages 分页，随时回到概览）
 *
 * 两个必须分清的「话题」：
 * - **对话当前话题** = 会话起点（session.currentTopicId），是真实生效的对话位置；
 * - **正在浏览的话题** = 这里打开的那一个，纯浏览，**不改变**起点。
 * 只有按「继续讨论 / 从这里继续」才走既有的锚点切换机制（emit continue，由 PlanetView 执行），
 * 浏览、搜索、切标签页都不碰锚点。
 *
 * 关联知识 / 关联实体点击不在这里自己开面板：emit 出去由管理区切标签页并用 focusId 定位，
 * 这样「记忆页的状态」原样留在原地（v-show 保活）。
 */
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { api, type TopicDetail, type TopicDetailFragment, type TopicFingerprint } from "../../services/api";
import CardReferenceChip from "../CardReferenceChip.vue";
import {
  fetchFragmentMessages,
  normalizeCardRefs,
  type CardReferenceSummary,
} from "../../services/cardReferences";
import QInput from "../ui/QInput.vue";
import QIconButton from "../ui/QIconButton.vue";
import { vQioScrollbar } from "../../composables/useQioScrollbars";
import { useSessionStore } from "../../stores/session";
import {
  formatWhen,
  groupTopics,
  hasMoreMessages,
  isCurrentTopic,
  mergeMessagePage,
  type PagedMessages,
} from "../../planet/manageViews";
import { applyCardRefFacts } from "../../planet/cardRefFacts";

/** 一页取多少条讨论记录：够读一段，不把整段历史一次拉回来 */
const RAW_PAGE = 20;

interface RawMessage {
  id: string;
  role: string;
  content: string;
  created_at: string;
  /** 这条记录引用过的卡片（契约 §3.3）；没有引用就是空数组，不编造 */
  cardRefs: CardReferenceSummary[];
}

const props = withDefaults(
  defineProps<{
    /** 星球上选中的话题（用户点了话题点/列表行）→ 打开它的概览 */
    focusTopicId?: string | null;
    /** 聚焦请求代号：同一个话题再次被请求也要重新打开（不会因为值没变而失效） */
    focusTicket?: number;
    /** 锚点切换的进行中 / 失败原因由父级给（真实状态只有一个来源） */
    continueBusy?: boolean;
    continueError?: string;
    /**
     * 「回到话题列表」请求代号（星球 WebGL 降级的「打开话题列表」入口用）。
     * 每次自增都要求回到列表层：只切到记忆标签页还不够，旧的话题详情会留在原地。
     */
    listTicket?: number;
  }>(),
  { focusTopicId: null, focusTicket: 0, continueBusy: false, continueError: "", listTicket: 0 },
);

const emit = defineEmits<{
  /** 列表里选了一个话题：星球同步聚焦（只是浏览） */
  "topic-select": [topicId: string];
  /**
   * 当前话题概览的「回到对话」：只关闭星球层。
   * 不改历史锚点、不清待接续、**不发任何导航请求**（与 continue 是两条独立路径）。
   */
  "return-to-chat": [];
  /**
   * 继续讨论 / 从这里继续：走既有的锚点切换机制（父级执行）。
   * `historic` 必须一起给：选的是**当前开放片段**时仍属于「落到当前位置」，
   * 父级要先原子取消旧的接续选择（M01 口径），历史片段则不需要。
   */
  continue: [payload: { topicId: string; fragmentId: string | null; historic: boolean }];
  "focus-knowledge": [knowledgeId: string];
  "focus-entity": [entityId: string];
  "topics-changed": [];
  /**
   * 打开一条卡片引用预览（契约 §3.3）：由管理区**深入一层**展示，记忆页留在原地
   * （v-show 保活），返回时消息位置 / 片段 / 筛选原样还在。
   */
  "open-card-ref": [payload: {
    reference: CardReferenceSummary;
    messageId: string;
    fragmentId: string | null;
  }];
}>();

const session = useSessionStore();

type Mode = "list" | "overview" | "record";
const mode = ref<Mode>("list");

const topics = ref<TopicFingerprint[]>([]);
const listLoading = ref(false);
const listError = ref("");
const query = ref("");
/** 列表头里的真实搜索入口：降级按钮撤下后把焦点交到这里（不伪造焦点） */
const searchInputRef = ref<{ $el?: HTMLInputElement } | null>(null);
const actionError = ref("");
const busyTopicId = ref<string | null>(null);

const groups = computed(() => groupTopics(topics.value, query.value));

const openedTopicId = ref<string | null>(null);
const detail = ref<TopicDetail | null>(null);
const detailLoading = ref(false);
const detailError = ref("");
let detailSeq = 0;

const selectedFragmentId = ref<string | null>(null);
const page = ref<PagedMessages<RawMessage>>({ items: [], total: 0 });
/**
 * 卡片引用筛选（契约 §3.3）。
 *
 * cardId 只有一个诚实来源：用户真的点开过某条引用（讨论记录里的卡片胶囊）。
 * 打开筛选后请求带 card_id —— 服务端在 SQL 里过滤并分页，返回的是**真实整话题**里
 * 引用过这张卡的记录，不是把当前缓存页筛一遍。
 */
const cardFilter = ref<{ cardId: string; title: string } | null>(null);
const cardFilterEnabled = ref(false);
/** 讨论记录滚动容器：从引用预览返回时把阅读位置还原 */
const recordScrollRef = ref<HTMLElement | null>(null);
const savedRecordScroll = ref(0);
const pageLoading = ref(false);
const pageError = ref("");
let pageSeq = 0;

const ROLE_LABELS: Record<string, string> = { user: "你", assistant: "QIO", tool: "工具", system: "系统" };
function roleLabel(role: string): string {
  return ROLE_LABELS[role] ?? role;
}

const currentTopicLabel = computed(() => {
  const id = session.currentTopicId;
  if (!id) return "未设置（按最新位置继续）";
  const name = session.topicName || topics.value.find((t) => t.topic_id === id)?.title || "已设置的话题";
  const fragment = session.anchorFragment?.title;
  return fragment ? `${name} · ${fragment}` : name;
});

const browsingIsCurrent = computed(() => isCurrentTopic(openedTopicId.value, session.currentTopicId));
/**
 * 对话当前位置是否停在一段历史片段上。
 * 只有这时「到最新位置」才是一个真实有意义的显式动作（否则我们已经在最新处）。
 */
const anchorIsHistoric = computed(() => session.anchorHistoric === true);
/** 同话题 + 停在历史位置：才提供独立的显式「到最新位置」 */
const showLatestAction = computed(
  () => browsingIsCurrent.value && anchorIsHistoric.value && !props.continueBusy,
);

/** 概览顶部的「讨论记录预览」：最新一段的摘要（没有摘要就不编造内容） */
const previewFragment = computed<TopicDetailFragment | null>(() => {
  const list = detail.value?.fragments ?? [];
  return list.length ? list[list.length - 1] : null;
});

const detailFacts = computed(() => {
  const d = detail.value;
  if (!d) return "";
  const parts: string[] = [];
  if (d.last_activity) parts.push(`最近活动 ${formatWhen(d.last_activity)}`);
  parts.push(`${d.fragments.length} 个片段`);
  if (typeof d.message_count === "number") parts.push(`${d.message_count} 条消息`);
  return parts.join(" · ");
});

/**
 * 概览里的三组内容全部从真实 TopicDetail 派生：
 * 只有真有数据的组才画；三组全空时合并成一条空态（不是三段「还没有…」）。
 */
const fragmentCount = computed(() => detail.value?.fragments.length ?? 0);
const knowledgeCount = computed(() => detail.value?.knowledge.length ?? 0);
const entityCount = computed(() => detail.value?.entities.length ?? 0);
const hasRelated = computed(() => fragmentCount.value + knowledgeCount.value + entityCount.value > 0);

const selectedFragment = computed<TopicDetailFragment | null>(() => {
  const id = selectedFragmentId.value;
  if (!id) return null;
  return detail.value?.fragments.find((f) => f.fragment_id === id) ?? null;
});

const continueHint = computed(() => {
  if (mode.value === "record") {
    if (!selectedFragmentId.value) return "先选一段讨论记录，再从那个位置继续。";
    return browsingIsCurrent.value
      ? "从这里继续会把对话位置移到这段记录；收起星球不会改变位置。"
      : "从这里继续会把对话起点切换到这段记录，然后回到对话。";
  }
  if (browsingIsCurrent.value) {
    return showLatestAction.value
      ? "这是对话当前的话题，当前停在历史位置：「回到对话」保持原位置，「到最新位置」才会改变对话位置。"
      : "这是对话当前的话题；「回到对话」只关闭星球层，不改变对话位置。";
  }
  return "「继续这个话题」会把对话起点切换到这个话题的最新位置，然后回到对话。";
});

/** 概览/记录主按钮文案：同话题不再假装「继续」，只有浏览别的才需要「继续这个话题」 */
const continueLabel = computed(() => {
  if (props.continueBusy) return "切换中…";
  if (mode.value === "record" && selectedFragmentId.value) return "从这里继续";
  return "继续这个话题";
});

const canContinue = computed(() => {
  if (props.continueBusy) return false;
  if (!openedTopicId.value) return false;
  if (mode.value === "record" && !selectedFragmentId.value) return false;
  return true;
});

async function loadTopics() {
  listLoading.value = true;
  listError.value = "";
  try {
    const r = await api.listTopics();
    topics.value = r.topics;
  } catch (e) {
    // 失败必须自己可见：不拿空列表冒充「没有话题」
    listError.value = `读取话题失败：${(e as Error).message}`;
  } finally {
    listLoading.value = false;
  }
}

/** 结束 / 恢复话题：结束不是删掉（它仍可被搜到、被恢复） */
async function toggleEnded(topic: TopicFingerprint) {
  if (busyTopicId.value) return;
  busyTopicId.value = topic.topic_id;
  actionError.value = "";
  try {
    if (topic.ended) await api.resumeTopic(topic.topic_id);
    else await api.endTopic(topic.topic_id);
    await loadTopics();
    emit("topics-changed");
  } catch (e) {
    actionError.value = `操作失败，话题状态没有改变：${(e as Error).message}`;
  } finally {
    busyTopicId.value = null;
  }
}

async function loadDetail(topicId: string) {
  const seq = ++detailSeq;
  detailLoading.value = true;
  detailError.value = "";
  try {
    const d = await api.getTopicDetail(topicId);
    if (seq !== detailSeq) return; // 期间又打开了别的话题：丢弃过期响应
    detail.value = d;
  } catch (e) {
    if (seq !== detailSeq) return;
    detail.value = null;
    detailError.value = `读取话题概览失败：${(e as Error).message}`;
  } finally {
    if (seq === detailSeq) detailLoading.value = false;
  }
}

async function openTopic(topicId: string) {
  if (!topicId) return;
  if (openedTopicId.value === topicId && mode.value !== "list") {
    mode.value = "overview";
    return;
  }
  openedTopicId.value = topicId;
  selectedFragmentId.value = null;
  /**
   * 打开另一个话题 = 上一段讨论记录的分页作废。
   * 只清 page 数组还不够：在途的旧请求返回时序号仍匹配，会把旧话题的消息落进
   * 新话题的记录层（「新话题收到旧分页」）。所以这里必须推进 pageSeq。
   */
  pageSeq += 1;
  page.value = { items: [], total: 0 };
  pageError.value = "";
  // 换话题 = 换讨论记录：卡片引用的上下文与筛选不能带到另一个话题上
  cardFilter.value = null;
  cardFilterEnabled.value = false;
  mode.value = "overview";
  await loadDetail(topicId);
}

/** 列表点击：先让星球同步聚焦（浏览），再打开概览 */
function pickTopic(topicId: string) {
  emit("topic-select", topicId);
  void openTopic(topicId);
}

function backToList() {
  mode.value = "list";
}

/**
 * 把焦点交给列表里的真实搜索入口。
 *
 * WebGL 降级按钮在管理区展开时会被撤下：由管理区在列表回到可见后转调这里，
 * 而不是让焦点掉到 body，也不是在别处 querySelector 猜元素。
 * 只在列表层可见时生效；返回焦点是否真的落下（调用方据此知道有没有成功）。
 */
function focusTopicList(): boolean {
  if (mode.value !== "list") return false;
  const input = searchInputRef.value?.$el;
  if (!input || typeof input.focus !== "function") return false;
  input.focus();
  return document.activeElement === input;
}
function backToOverview() {
  mode.value = "overview";
}

async function openRecord() {
  mode.value = "record";
  if (!detail.value) return;
  const list = detail.value.fragments;
  if (!selectedFragmentId.value && list.length) {
    selectedFragmentId.value = list[list.length - 1].fragment_id;
  }
  page.value = { items: [], total: 0 };
  pageError.value = "";
  if (selectedFragmentId.value) await loadPage(0);
}

async function selectFragment(fragmentId: string) {
  if (selectedFragmentId.value === fragmentId) return;
  selectedFragmentId.value = fragmentId;
  await loadPage(0);
}

async function loadPage(offset: number) {
  const fragmentId = selectedFragmentId.value;
  if (!fragmentId) return;
  const seq = ++pageSeq;
  pageLoading.value = true;
  pageError.value = "";
  const cardId = cardFilterEnabled.value ? cardFilter.value?.cardId ?? "" : "";
  try {
    /**
     * 未筛选：走既有 api.fragmentMessages（行为、超时、重试一字未变）；
     * 筛选：走同一请求栈的 fetchFragmentMessages（带 card_id，服务端真正分页）。
     * 两条路径都把消息归一化成同一种 RawMessage，渲染只有一处。
     */
    const pageResult = cardId
      ? await fetchFragmentMessages(fragmentId, { offset, limit: RAW_PAGE, cardId })
      : await api.fragmentMessages(fragmentId, offset, RAW_PAGE);
    if (seq !== pageSeq) return; // 期间切了片段：旧响应不得覆盖
    const items: RawMessage[] = (pageResult.messages ?? []).map((message) => {
      const raw = message as unknown as { cardRefs?: unknown; card_refs?: unknown };
      return {
        id: message.id,
        role: message.role,
        content: message.content,
        created_at: message.created_at,
        // 契约 §3.3 是 camelCase cardRefs；同时接受 snake_case 的旧写法，缺省就是空数组
        cardRefs: normalizeCardRefs(raw.cardRefs ?? raw.card_refs),
      };
    });
    /**
     * 迟到分页校正（R29 卡片引用）：这份响应是**请求发出时**的快照，期间用户可能
     * 已在星球页或聊天里改绑 / 移除了某条引用。合并前按引用 id 过一遍共享 store 的
     * 事实 —— 已移除的不回填、改绑过的用新摘要（不把新版本改回旧版）。
     */
    page.value = mergeMessagePage(
      page.value,
      { messages: items, total: pageResult.total },
      offset,
      (messages) =>
        messages.map((message) => ({
          ...message,
          cardRefs: applyCardRefFacts(message.cardRefs, {
            removedCardRefIds: session.removedCardRefIds,
            rebasedCardRefs: session.rebasedCardRefs,
          }),
        })),
    );
  } catch (e) {
    if (seq !== pageSeq) return;
    pageError.value = `读取讨论记录失败：${(e as Error).message}`;
  } finally {
    if (seq === pageSeq) pageLoading.value = false;
  }
}

/* ── 卡片引用：筛选 / 打开预览 / 返回恢复 ─────────────────────────────── */

function toggleCardFilter(): void {
  if (!cardFilter.value) return;
  cardFilterEnabled.value = !cardFilterEnabled.value;
  page.value = { items: [], total: 0 };
  pageError.value = "";
  void loadPage(0);
}

function clearCardFilter(): void {
  cardFilter.value = null;
  cardFilterEnabled.value = false;
  page.value = { items: [], total: 0 };
  pageError.value = "";
  void loadPage(0);
}

/**
 * 点消息末尾的卡片胶囊：记住这张卡的上下文（筛选的真实 cardId 来源），
 * 并上报给管理区「深入一层」打开引用预览。记忆页本身保持挂载。
 */
function openCardReference(reference: CardReferenceSummary, messageId: string): void {
  if (!reference?.refId) return;
  cardFilter.value = { cardId: reference.cardId, title: reference.title };
  savedRecordScroll.value = recordScrollRef.value?.scrollTop ?? 0;
  emit("open-card-ref", {
    reference,
    messageId,
    fragmentId: selectedFragmentId.value,
  });
}

/** 从引用预览返回：恢复讨论记录的阅读位置（片段 / 筛选 / 已读分页都还在） */
function restoreAfterCardRef(): void {
  const container = recordScrollRef.value;
  if (container) container.scrollTop = savedRecordScroll.value;
}

/**
 * 引用移除后的焦点兜底：原触发胶囊已经随移除消失时，焦点移回它所属的消息行；
 * 消息行不在 DOM 时退回可聚焦的讨论记录容器，不让键盘用户掉到 body。
 */
function focusRecordMessage(messageId: string): void {
  void nextTick(() => {
    const container = recordScrollRef.value;
    if (!container) return;
    let target: HTMLElement | null = null;
    if (messageId) {
      target = container.querySelector<HTMLElement>(
        '[data-memory-message-id="' + messageId.replace(/["\\]/g, "\\$&") + '"]',
      );
    }
    if (!target) target = container;
    if (target.getAttribute("tabindex") === null) target.setAttribute("tabindex", "-1");
    target.focus({ preventScroll: true });
  });
}

/** 移除引用之后把这条胶囊从本地列表里去掉（服务端已解绑，界面不留下点了没用的入口） */
function dropCardReference(refId: string): void {
  if (!refId) return;
  let ownerMessageId = "";
  for (const message of page.value.items) {
    if (!ownerMessageId && message.cardRefs.some((reference) => reference.refId === refId)) {
      ownerMessageId = message.id;
    }
    message.cardRefs = message.cardRefs.filter((reference) => reference.refId !== refId);
  }
  focusRecordMessage(ownerMessageId);
}

/** 改绑成功：按服务端回执把讨论记录里的同一 refId 胶囊更新为新版本（其它引用不动）。 */
function updateCardReference(refId: string, reference: CardReferenceSummary): void {
  if (!refId || !reference) return;
  for (const message of page.value.items) {
    message.cardRefs = message.cardRefs.map((item) =>
      item.refId === refId ? { ...reference, refId: reference.refId || refId } : item,
    );
  }
}

const hasMore = computed(() => hasMoreMessages(page.value));

/** 继续讨论 / 从这里继续：只上报真实 id、位置与「是不是历史位置」，锚点切换由父级统一执行 */
function continueDiscussion(fragmentId: string | null) {
  const topicId = openedTopicId.value;
  if (!topicId) return;
  const historic = fragmentId ? Boolean(selectedFragment.value?.closed_at) : false;
  emit("continue", { topicId, fragmentId: fragmentId ?? null, historic });
}

watch(
  () => props.focusTicket,
  () => {
    if (props.focusTopicId) void openTopic(props.focusTopicId);
  },
  { immediate: true },
);

/**
 * 星球降级入口的「打开话题列表」：只切到记忆标签页还不够 —— 这里可能正停在
 * 某个话题的概览/记录里，请求代号要求真的回到列表层。
 */
watch(
  () => props.listTicket,
  (ticket) => {
    if (ticket > 0) backToList();
  },
);

/** 当前话题概览的「回到对话」：只关星球层，不发导航、不动待接续 */
function returnToChat() {
  emit("return-to-chat");
}

/** 同话题、停在历史位置时的显式「到最新位置」：这是唯一会移动对话位置的按钮 */
function goToLatest() {
  const topicId = openedTopicId.value;
  if (!topicId || props.continueBusy) return;
  emit("continue", { topicId, fragmentId: null, historic: false });
}

onMounted(() => void loadTopics());

/**
 * 对外暴露（管理区通过同一个实例引用接线）：
 * - focusTopicList：WebGL 降级入口展开后把焦点交给列表里的真实搜索入口；
 * - restoreAfterCardRef：从引用预览返回时恢复讨论记录的阅读位置；
 * - dropCardReference：移除成功后就地去掉这条胶囊（并把焦点移回所属消息行）；
 * - updateCardReference：改绑成功后按服务端回执更新同一 refId 的胶囊。
 */
defineExpose({ focusTopicList, restoreAfterCardRef, dropCardReference, updateCardReference });
</script>

<template>
  <div class="memory-tab">
    <!-- 1. 话题列表 -->
    <section v-show="mode === 'list'" class="mt-pane" aria-label="话题列表">
      <div class="mt-list-head">
        <QInput ref="searchInputRef" v-model="query" placeholder="搜索话题…" aria-label="搜索话题" />
        <QIconButton
          icon="refresh"
          label="刷新话题列表"
          description="重新读取话题列表"
          size="sm"
          :busy="listLoading"
          @click="loadTopics"
        />
      </div>
      <p v-if="actionError" class="mt-error" role="alert">{{ actionError }}</p>
      <div class="mt-scroll" v-qio-scrollbar data-qio-fit data-scroll="memory-topics">
        <p v-if="listLoading && !topics.length" class="mt-status" role="status">正在读取话题…</p>
        <div v-else-if="listError" class="mt-block" role="alert">
          <p class="mt-error-text">{{ listError }}</p>
          <button class="qio-btn mini" type="button" @click="loadTopics">重试</button>
        </div>
        <template v-else>
          <ul class="topic-list" role="listbox" aria-label="进行中的话题" data-memory-topics>
            <li
              v-for="t in groups.active"
              :key="t.topic_id"
              class="topic-item"
              :data-topic-id="t.topic_id"
              :class="{ active: t.topic_id === openedTopicId }"
              tabindex="0"
              role="option"
              :aria-selected="t.topic_id === openedTopicId"
              @click="pickTopic(t.topic_id)"
              @keydown.enter.prevent="pickTopic(t.topic_id)"
              @keydown.space.prevent="pickTopic(t.topic_id)"
            >
              <span class="name serif">{{ t.title }}</span>
              <span class="meta mono">{{ t.fragment_count }} 片段</span>
              <span class="row-actions">
                <QIconButton
                  class="topic-toggle-ended"
                  icon="pause"
                  label="结束这个话题"
                  description="结束这个话题：它不再出现在进行中的列表里，随时可以恢复"
                  size="sm"
                  tone="quiet"
                  :busy="busyTopicId === t.topic_id"
                  @click.stop="toggleEnded(t)"
                />
              </span>
            </li>
          </ul>
          <p v-if="!groups.active.length && !groups.ended.length" class="mt-status">
            {{ query.trim() ? "没有匹配的话题。" : "还没有话题：对话开始后，这里会出现第一个话题。" }}
          </p>
          <ul v-if="groups.ended.length" class="topic-list ended-list" role="listbox" aria-label="已结束的话题">
            <!-- 分组标题不是可选项：给它 presentation，避免 listbox 里混进非 option 子节点 -->
            <li class="ended-head" role="presentation">已结束（{{ groups.ended.length }}）</li>
            <li
              v-for="t in groups.ended"
              :key="t.topic_id"
              class="topic-item"
              :data-topic-id="t.topic_id"
              :class="{ active: t.topic_id === openedTopicId }"
              tabindex="0"
              role="option"
              :aria-selected="t.topic_id === openedTopicId"
              @click="pickTopic(t.topic_id)"
              @keydown.enter.prevent="pickTopic(t.topic_id)"
            >
              <span class="name serif">{{ t.title }}</span>
              <span class="meta mono">{{ t.fragment_count }} 片段</span>
              <span class="row-actions">
                <QIconButton
                  class="topic-resume"
                  icon="play"
                  label="恢复这个话题"
                  description="恢复这个话题：它回到进行中的列表"
                  size="sm"
                  tone="quiet"
                  :busy="busyTopicId === t.topic_id"
                  @click.stop="toggleEnded(t)"
                />
              </span>
            </li>
          </ul>
        </template>
      </div>
    </section>

    <!-- 2. 话题概览 -->
    <section v-show="mode === 'overview'" class="mt-pane" aria-label="话题概览" data-memory-overview>
      <div class="mt-pane-head">
        <button class="qio-btn quiet mini mt-back" type="button" @click="backToList">← 话题列表</button>
      </div>
      <div class="mt-scroll" v-qio-scrollbar data-qio-fit data-scroll="memory-overview">
        <p v-if="detailLoading" class="mt-status" role="status">正在读取话题概览…</p>
        <div v-else-if="detailError" class="mt-block" role="alert">
          <p class="mt-error-text">{{ detailError }}</p>
          <button class="qio-btn mini" type="button" @click="openedTopicId && loadDetail(openedTopicId)">重试</button>
        </div>
        <template v-else-if="detail">
          <!-- 话题名只出现这一处；是当前对话就在名字后面直接标状态，不再写一遍「正在浏览」 -->
          <div class="mt-heading">
            <h2 class="serif mt-title">{{ detail.name }}</h2>
            <span v-if="browsingIsCurrent" class="mt-current-badge" data-memory-current>当前对话</span>
          </div>
          <p v-if="detail.summary" class="mt-summary">{{ detail.summary }}</p>
          <p class="mt-facts mono">{{ detailFacts }}</p>
          <div v-if="detail.keywords?.length" class="mt-keywords">
            <span v-for="k in detail.keywords.slice(0, 6)" :key="k" class="qio-tag">{{ k }}</span>
          </div>

          <!-- 只有浏览别的才需要交代「对话现在在哪」：同话题时上面已经标成「当前对话」 -->
          <dl v-if="!browsingIsCurrent" class="mt-identity">
            <div class="id-row">
              <dt>对话当前话题</dt>
              <dd class="mono">{{ currentTopicLabel }}</dd>
            </div>
          </dl>

          <!-- 三组内容只画有真实数据的；全空时合并成一条空态 -->
          <section v-if="fragmentCount" class="mt-section" data-memory-group="fragments">
            <h3 class="mt-section-title serif">讨论记录（{{ fragmentCount }} 个片段）</h3>
            <p v-if="previewFragment" class="mt-preview">
              {{ previewFragment.summary || "（这一段的摘要还没生成）" }}
            </p>
            <button class="qio-btn mini mt-open-record" type="button" @click="openRecord">
              查看讨论记录
            </button>
          </section>

          <section v-if="knowledgeCount" class="mt-section" data-memory-group="knowledge">
            <h3 class="mt-section-title serif">关联知识（{{ knowledgeCount }}）</h3>
            <div class="mt-chips">
              <button
                v-for="k in detail.knowledge"
                :key="k.id"
                class="mt-chip"
                type="button"
                :data-rel-knowledge-id="k.id"
                @click="emit('focus-knowledge', k.id)"
              >
                {{ k.content }}
              </button>
            </div>
          </section>

          <section v-if="entityCount" class="mt-section" data-memory-group="entities">
            <h3 class="mt-section-title serif">关联实体（{{ entityCount }}）</h3>
            <div class="mt-chips">
              <button
                v-for="e in detail.entities"
                :key="e.id"
                class="mt-chip"
                type="button"
                :data-rel-entity-id="e.id"
                @click="emit('focus-entity', e.id)"
              >
                {{ e.name }}
              </button>
            </div>
          </section>

          <p v-if="!hasRelated" class="mt-hint mt-empty" data-memory-empty>
            这个话题还没有讨论记录、关联知识或关联实体。可以在对话里继续讨论。
          </p>
        </template>
      </div>
      <div v-if="detail && !detailLoading" class="mt-actions">
        <p v-if="continueHint" class="mt-action-hint">{{ continueHint }}</p>
        <p v-if="continueError" class="mt-error" role="alert">{{ continueError }}</p>
        <!-- 浏览当前话题：主按钮只关星球层；「到最新位置」才是真的移动对话位置 -->
        <template v-if="browsingIsCurrent">
          <button
            class="qio-btn primary mt-continue"
            type="button"
            data-memory-return-chat
            :disabled="continueBusy"
            @click="returnToChat"
          >
            回到对话
          </button>
          <button
            v-if="showLatestAction"
            class="qio-btn mini mt-latest"
            type="button"
            data-memory-latest
            :disabled="continueBusy"
            @click="goToLatest"
          >
            到最新位置
          </button>
        </template>
        <button
          v-else
          class="qio-btn primary mt-continue"
          type="button"
          data-memory-continue
          :disabled="!canContinue"
          @click="continueDiscussion(null)"
        >
          {{ continueLabel }}
        </button>
      </div>
    </section>

    <!-- 3. 讨论记录（只读 + 分页） -->
    <section v-show="mode === 'record'" class="mt-pane" aria-label="讨论记录" data-memory-record>
      <div class="mt-pane-head">
        <button class="qio-btn quiet mini mt-back" type="button" @click="backToOverview">← 话题概览</button>
      </div>
      <div
        ref="recordScrollRef"
        class="mt-scroll"
        v-qio-scrollbar
        data-qio-fit
        data-scroll="memory-record"
      >
        <h2 class="serif mt-title mt-record-title">讨论记录</h2>
        <!--
          卡片引用筛选（契约 §3.3）：只有点开过某条引用才有真实 cardId 可用；
          打开后请求带 card_id，分页在服务端做（不是筛当前缓存页）。
        -->
        <div class="mt-cardfilter" data-memory-card-filter>
          <button
            class="mt-filter-toggle"
            type="button"
            data-memory-card-filter-toggle
            :aria-pressed="cardFilterEnabled"
            :disabled="!cardFilter"
            :title="cardFilter ? '只列引用过这张卡的记录（服务端分页）' : '先在讨论记录里点一张卡片引用'"
            @click="toggleCardFilter"
          >
            {{ cardFilterEnabled ? "只列有引用卡片的记录：已筛选" : "只列有引用卡片的记录" }}
          </button>
          <span v-if="cardFilter" class="mt-filter-name" data-memory-card-filter-name>
            {{ cardFilter.title }}
          </span>
          <button
            v-if="cardFilter"
            class="qio-btn quiet mini"
            type="button"
            data-memory-card-filter-clear
            @click="clearCardFilter"
          >清除</button>
          <span v-else class="mt-hint mt-filter-hint">在讨论记录里点一张卡片引用后可用</span>
        </div>
        <div v-if="detail && detail.fragments.length > 1" class="mt-fragments">
          <button
            v-for="f in detail.fragments"
            :key="f.fragment_id"
            class="mt-fragment"
            :class="{ active: f.fragment_id === selectedFragmentId }"
            type="button"
            :aria-pressed="f.fragment_id === selectedFragmentId"
            @click="selectFragment(f.fragment_id)"
          >
            <span class="mono mt-fragment-when">{{ formatWhen(f.created_at ?? f.closed_at) }}</span>
            <span class="mt-fragment-summary">{{ f.summary || "（无摘要）" }}</span>
            <span class="mono mt-fragment-count">{{ f.message_count }} 条</span>
          </button>
        </div>
        <p v-if="pageLoading && !page.items.length" class="mt-status" role="status">正在读取讨论记录…</p>
        <div v-else-if="pageError" class="mt-block" role="alert">
          <p class="mt-error-text">{{ pageError }}</p>
          <button class="qio-btn mini" type="button" @click="loadPage(page.items.length)">重试</button>
        </div>
        <template v-else>
          <ul class="raw-list">
            <li
              v-for="m in page.items"
              :key="m.id"
              class="raw-item"
              :class="m.role"
              :data-memory-message-id="m.id"
            >
              <span class="raw-role mono">{{ roleLabel(m.role) }}</span>
              <span class="raw-content">{{ m.content }}</span>
              <!-- 消息内容末尾的卡片引用（与对话消息同一种胶囊与键盘行为） -->
              <span
                v-if="m.cardRefs.length"
                class="raw-cardrefs"
                data-test="memory-card-refs"
              >
                <CardReferenceChip
                  v-for="reference in m.cardRefs"
                  :key="reference.refId"
                  :reference="reference"
                  @open="openCardReference($event, m.id)"
                />
              </span>
            </li>
          </ul>
          <button
            v-if="hasMore"
            class="qio-btn mini raw-more"
            type="button"
            :disabled="pageLoading"
            @click="loadPage(page.items.length)"
          >
            {{ pageLoading ? "读取中…" : `继续读取（已读 ${page.items.length}/${page.total}）` }}
          </button>
          <p v-else-if="page.total" class="mt-hint mono">已读完这段记录（共 {{ page.total }} 条）</p>
          <p v-else-if="!selectedFragmentId" class="mt-hint">这个话题还没有讨论记录。</p>
        </template>
      </div>
      <div v-if="detail" class="mt-actions">
        <p v-if="continueHint" class="mt-action-hint">{{ continueHint }}</p>
        <p v-if="continueError" class="mt-error" role="alert">{{ continueError }}</p>
        <button
          class="qio-btn primary mt-continue"
          type="button"
          data-memory-continue
          :disabled="!canContinue"
          @click="continueDiscussion(selectedFragmentId)"
        >
          {{ continueLabel }}
        </button>
        <button
          v-if="showLatestAction"
          class="qio-btn mini mt-latest"
          type="button"
          data-memory-latest
          :disabled="continueBusy"
          @click="goToLatest"
        >
          到最新位置
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.memory-tab {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
}
.mt-pane {
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1 1 auto;
}
.mt-list-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-3) var(--sp-4) var(--sp-2);
  flex: none;
}
.mt-pane-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-4);
  flex: none;
}
.mt-back {
  padding-left: 0;
}
.mt-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overflow-x: clip;
  overscroll-behavior: contain;
  max-width: 100%;
  padding: 0 var(--sp-4) var(--sp-4);
}
/* 长话题名 / 长摘要 / 长 id 一律可换行 —— 横向不溢出的根因修复 */
.mt-scroll :where(p, li, dd, dt, span, h2, h3, button) {
  overflow-wrap: anywhere;
}
.mt-heading {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin: var(--sp-3) 0 var(--sp-2);
}
.mt-heading .mt-title {
  margin: 0;
}
.mt-title {
  margin: var(--sp-3) 0 var(--sp-2);
  font-size: var(--fs-md);
  color: var(--text-strong);
}
/* 「当前对话」是状态不是标题：跟在唯一一处话题名后面，安静但一眼可见 */
.mt-current-badge {
  flex: none;
  padding: 1px 7px;
  border: 1px solid var(--accent-soft);
  border-radius: var(--qio-ui-radius);
  background: var(--accent-soft);
  color: var(--link);
  font-family: var(--sans);
  font-size: var(--fs-xs);
  line-height: 1.6;
}
.mt-summary {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.75;
  color: var(--text-primary);
}
.mt-facts {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-muted);
  letter-spacing: 0.04em;
}
.mt-keywords {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  margin-bottom: var(--sp-3);
}
.mt-identity {
  margin: var(--sp-2) 0 var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
}
.mt-identity .id-row {
  display: flex;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
.mt-identity dt {
  flex: 0 0 88px;
  margin: 0;
  color: var(--text-muted);
}
.mt-identity dd {
  margin: 0;
  min-width: 0;
  color: var(--text-primary);
}
.mt-section {
  margin: var(--sp-4) 0 0;
}
.mt-section-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--text-secondary);
  letter-spacing: 0.02em;
}
.mt-preview {
  margin: 0 0 var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--text-primary);
}
.mt-chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.mt-chip {
  max-width: 100%;
  padding: 3px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  color: var(--text-secondary);
  font-family: var(--sans);
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease-1), border-color var(--dur-fast) var(--ease-1);
}
.mt-chip:hover {
  color: var(--accent);
  border-color: var(--accent);
}
.mt-chip:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.mt-status {
  margin: var(--sp-3) 0;
  font-size: var(--fs-sm);
  color: var(--text-muted);
}
.mt-hint {
  margin: var(--sp-2) 0;
  font-size: var(--fs-sm);
  color: var(--text-muted);
  line-height: 1.7;
}
.mt-block {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sp-2);
  margin: var(--sp-2) 0;
}
.mt-error-text,
.mt-error {
  margin: 0;
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--danger);
}
.mt-error {
  padding: 0 var(--sp-4) var(--sp-2);
}
/* ---- 话题列表 ---- */
.topic-list {
  list-style: none;
  margin: var(--sp-1) 0;
  padding: 0;
  min-width: 0;
}
.topic-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--sp-2);
  padding: 8px 10px;
  border: 1px solid transparent;
  border-radius: var(--qio-ui-radius);
  cursor: pointer;
  font-size: var(--fs-base);
  min-width: 0;
  flex-wrap: wrap;
}
.topic-item:hover {
  background: var(--layer-hover);
}
.topic-item.active {
  background: var(--accent-soft);
  border-color: var(--accent-soft);
}
.topic-item:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}
.topic-list .name {
  font-size: var(--fs-md);
  color: var(--text-primary);
  min-width: 0;
  overflow-wrap: anywhere;
}
/* 片段数是「数据」不是「状态」：等宽小字，不占徽章的视觉层级 */
.topic-list .meta {
  flex-shrink: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  letter-spacing: 0.04em;
}
/* 行内管理动作默认退场：25 行各挂一个文字按钮太吵；hover / 键盘聚焦 / 触屏才显示 */
.topic-item .row-actions {
  flex: none;
  opacity: 0;
  transition: opacity var(--dur-fast) var(--ease-1);
}
.topic-item:hover .row-actions,
.topic-item:focus-within .row-actions {
  opacity: 1;
}
@media (hover: none) {
  .topic-item .row-actions {
    opacity: 1;
  }
}
.ended-list {
  margin-top: var(--sp-3);
  border-top: 1px solid var(--border-subtle);
  padding-top: var(--sp-2);
}
.ended-head {
  padding: 2px 10px;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  letter-spacing: 0.04em;
}
/* ---- 完整讨论记录 ---- */
.mt-record-title {
  margin-top: var(--sp-2);
}
.mt-fragments {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  margin: var(--sp-2) 0 var(--sp-3);
}
.mt-fragment {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  width: 100%;
  min-width: 0;
  padding: 6px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  color: var(--text-secondary);
  font: inherit;
  font-size: var(--fs-sm);
  text-align: left;
  cursor: pointer;
}
.mt-fragment.active {
  border-color: var(--accent);
  color: var(--text-strong);
}
.mt-fragment:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.mt-fragment-when {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.mt-fragment-summary {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
}
.mt-fragment-count {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.raw-list {
  list-style: none;
  margin: var(--sp-2) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.raw-item {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.65;
}
.raw-role {
  flex: 0 0 34px;
  padding-top: 2px;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  letter-spacing: 0.04em;
}
.raw-content {
  /* 正文占满角色列之后的空间；有卡片引用时引用行换到下一行，不挤压正文。 */
  flex: 1 1 220px;
  min-width: 0;
  color: var(--text-secondary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.raw-item.assistant .raw-content {
  color: var(--text-primary);
}
/* 消息末尾的卡片引用：换行到正文下方，不与角色列抢宽度 */
.raw-cardrefs {
  flex: 1 0 100%;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  gap: 6px;
  margin-left: 42px;
  min-width: 0;
}
/* ---- 卡片引用筛选条 ---- */
.mt-cardfilter {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-2);
  margin: var(--sp-2) 0 var(--sp-1);
  min-width: 0;
}
.mt-filter-toggle {
  padding: 3px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: transparent;
  color: var(--text-secondary);
  font-family: var(--sans);
  font-size: var(--fs-xs);
  cursor: pointer;
}
.mt-filter-toggle[aria-pressed="true"] {
  border-color: var(--accent-soft);
  background: var(--accent-soft);
  color: var(--text-strong);
}
.mt-filter-toggle:disabled {
  color: var(--text-faint);
  cursor: default;
}
.mt-filter-toggle:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.mt-filter-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.mt-filter-hint {
  margin: 0;
}
.raw-more {
  align-self: flex-start;
  margin-top: var(--sp-3);
}
/* ---- 底部动作区（在正常流里，不覆盖正文） ---- */
.mt-actions {
  flex: none;
  padding: var(--sp-3) var(--sp-4) var(--sp-4);
  border-top: 1px solid var(--border-subtle);
  background: var(--bg-panel);
}
.mt-action-hint {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.6;
  color: var(--text-secondary);
}
.mt-continue {
  width: 100%;
  height: 38px;
  font-size: var(--fs-base);
}
/* 同话题的显式「到最新位置」：次一级动作，与主按钮同宽排在下方 */
.mt-latest {
  width: 100%;
  margin-top: var(--sp-2);
  height: 32px;
  font-size: var(--fs-sm);
}
.mt-empty {
  margin-top: var(--sp-4);
}
.mt-continue:disabled {
  opacity: 0.55;
  cursor: default;
}
</style>
