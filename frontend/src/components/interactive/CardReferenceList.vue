<script setup lang="ts">
/**
 * 卡片「相关对话」列表（R29 契约 §3.3 / 任务 §5）。
 *
 * 它回答的是：这张卡在互动对话里被谁、哪一版引用过。
 * - 分页走服务端真实接口（\`fetchCardReferences\`），不是从本地消息缓存里筛；
 * - 每行显示时间 / 摘录 / 所引用的版号；点击行 = 展开原板对话并按消息 id 定位
 *   （事件交给板面 → 页面壳；这里不自己动画布、不自己加载消息）；
 * - 「在互动板中查看」才用既有的视口定位事件 \`qio:interactive:locate-card\`；
 *   源卡已删除（本地 deleted 或服务端 card.exists=false）时**历史仍可读**，
 *   但失效的定位入口隐藏 —— 不给一个点了没反应的按钮。
 */
import { computed, onMounted, ref, watch } from "vue";
import { vQioScrollbar } from "../../composables/useQioScrollbars";
import { formatWhen } from "../../planet/manageViews";
import {
  fetchCardReferences,
  type CardReferenceRow,
} from "../../services/cardReferences";

const props = withDefaults(
  defineProps<{
    /** 真实的卡片 id（不是索引 / 标题） */
    cardId: string;
    /** 这张卡所属板面（引用按 board_id + card_id 归属） */
    boardId?: string;
    /** 本地已知卡片已删除：历史仍展示，定位入口隐藏 */
    deleted?: boolean;
  }>(),
  { boardId: "", deleted: false },
);

const emit = defineEmits<{
  (e: "open-message", payload: { messageId: string; refId: string; boardId: string; topicId: string }): void;
  (e: "locate-card"): void;
}>();

/** 一页取多少条：相关对话通常不多，一页够读又不会一次拉整段历史 */
const PAGE_SIZE = 10;

const rows = ref<CardReferenceRow[]>([]);
const total = ref(0);
const loading = ref(false);
const error = ref("");
/** 服务端对这张卡的存在性判断（null = 还没读到，不据此隐藏任何东西） */
const cardExists = ref<boolean | null>(null);
let seq = 0;

const canLocate = computed(() => !props.deleted && cardExists.value !== false);
const hasMore = computed(() => rows.value.length < total.value);

function messageOf(value: unknown): string {
  return value instanceof Error ? value.message : String(value);
}

async function load(more = false): Promise<void> {
  if (!props.cardId) return;
  const mine = ++seq;
  loading.value = true;
  error.value = "";
  const offset = more ? rows.value.length : 0;
  try {
    const page = await fetchCardReferences(props.boardId, props.cardId, offset, PAGE_SIZE);
    if (mine !== seq) return; // 期间切换了卡片 / 又刷新了一次：旧响应不覆盖新列表
    cardExists.value = page.card.exists;
    total.value = page.total;
    rows.value = more ? [...rows.value, ...page.references] : [...page.references];
  } catch (e) {
    if (mine !== seq) return;
    error.value = "读取相关对话失败：" + messageOf(e);
  } finally {
    if (mine === seq) loading.value = false;
  }
}

function openRow(row: CardReferenceRow): void {
  const messageId = String(row.messageId || row.message?.id || "").trim();
  if (!messageId) {
    error.value = "这一条引用没有可定位的来源消息";
    return;
  }
  emit("open-message", {
    messageId,
    refId: row.refId,
    boardId: row.boardId || props.boardId,
    topicId: row.topicId,
  });
}

onMounted(() => {
  void load();
});

// 卡片换了（同一面板复用）就重新从第一页读，绝不把上一张卡的相关对话留在新卡上。
watch(
  () => [props.cardId, props.boardId] as const,
  () => {
    rows.value = [];
    total.value = 0;
    cardExists.value = null;
    void load();
  },
);
</script>

<template>
  <section class="card-ref-list" data-im="card-references" :data-card-id="cardId">
    <p v-if="loading && !rows.length" class="crl-status" role="status" data-crl-loading>
      正在读取相关对话…
    </p>
    <div v-else-if="error && !rows.length" class="crl-error" role="alert" data-crl-error>
      <span>{{ error }}</span>
      <button class="qio-btn quiet mini" type="button" @click="load()">重试</button>
    </div>
    <p v-else-if="!rows.length" class="crl-status" data-crl-empty>这张卡片还没有被引用过。</p>
    <template v-else>
      <ul class="crl-rows" role="list" v-qio-scrollbar="{ policy: 'auto', axis: 'y' }">
        <li v-for="row in rows" :key="row.refId" class="crl-item">
          <button
            class="crl-row"
            type="button"
            :data-ref-id="row.refId"
            :data-message-id="row.messageId"
            :data-version="row.version"
            :aria-label="'打开来源对话：' + (row.excerpt || row.title || '这条引用')"
            @click="openRow(row)"
          >
            <span class="crl-when mono">{{ formatWhen(row.createdAt) }}</span>
            <span class="crl-excerpt">{{ row.excerpt || row.message?.content || "（没有摘录）" }}</span>
            <span class="crl-version mono">{{ row.version ? "第 " + row.version + " 版" : "版号未知" }}</span>
          </button>
        </li>
      </ul>
      <div class="crl-foot">
        <button
          v-if="hasMore"
          class="qio-btn quiet mini"
          type="button"
          data-crl-more
          :disabled="loading"
          @click="load(true)"
        >
          {{ loading ? "读取中…" : "加载更多（已读 " + rows.length + "/" + total + "）" }}
        </button>
        <span v-else class="crl-total mono">共 {{ total }} 条</span>
        <!--
          「在互动板中查看」= 既有视口定位 / 高亮（qio:interactive:locate-card）。
          源卡已删除时隐藏：历史仍可读，但那张卡已经不在板上，定位必然落空。
        -->
        <button
          v-if="canLocate"
          class="qio-btn quiet mini"
          type="button"
          data-crl-locate
          @click="emit('locate-card')"
        >在互动板中查看</button>
        <span v-else class="crl-total mono" data-crl-deleted>卡片已删除，只能查看历史</span>
      </div>
      <p v-if="error" class="crl-error" role="alert" data-crl-error>{{ error }}</p>
    </template>
  </section>
</template>

<style scoped>
.card-ref-list {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  gap: var(--sp-1);
  padding: var(--sp-2);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  color: var(--text-primary);
}
.crl-status {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.crl-error {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.crl-rows {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 220px;
  overflow-y: auto;
  overscroll-behavior: contain;
  min-width: 0;
}
.crl-item {
  min-width: 0;
}
.crl-row {
  display: grid;
  grid-template-columns: auto 1fr auto;
  align-items: baseline;
  gap: var(--sp-2);
  width: 100%;
  min-width: 0;
  padding: var(--sp-1) var(--sp-2);
  border: 0;
  border-radius: var(--qio-ui-radius);
  background: transparent;
  color: inherit;
  font-family: var(--sans);
  font-size: var(--fs-xs);
  text-align: left;
  cursor: pointer;
}
.crl-row:hover {
  background: var(--layer-hover);
}
.crl-row:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -2px;
}
.crl-when {
  flex: none;
  color: var(--text-muted);
  font-size: 10.5px;
  white-space: nowrap;
}
.crl-excerpt {
  min-width: 0;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.crl-version {
  flex: none;
  color: var(--text-muted);
  font-size: 10.5px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  padding: 0 6px;
  white-space: nowrap;
}
.crl-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--sp-1);
  min-width: 0;
}
.crl-total {
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
</style>
