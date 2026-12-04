<!--
  独立材料预览宿主（契约 §2.3 / PDF 04）。

  为什么要独立宿主：文档全文（PDF / docx / 表格 / 代码…）需要一块**比卡片大**的阅读区，
  但卡片本身要保持文件摘要 / 缩略信息 / 既有详情功能。这里只做「材料预览」这一件事：

  - 复用 CardInlinePreview 的既有契约（context="material"、active、onClose、position），
    不另造第二套渲染 / 安全 URL / 对象 URL 清理 / 过期请求保护 —— 那些都在 CardInlinePreview；
  - 身份完全来自调用方给的 **boardId + cardId + attachmentId**（真实键），
    不拿聊天 topicId 猜文件身份；板面已切换 / 卡片已删除 / 材料已更换都如实说明，
    绝不把另一份文件的预览显示在当前请求上；
  - Esc 关闭走共享层级栈（useEscapeLayer），打开后焦点落在关闭按钮；
  - 关闭只 emit close：**由页面把焦点还给原卡**（BoardCanvas expose 的 focusCard）。

  与聊天侧边界：聊天有自己的 previewBridge / store（C 组），互动底聊继续 context="chat"；
  本宿主永远 context="material"，不读写聊天的预览状态。
-->
<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from "vue";
import { useInteractiveStore } from "../../stores/interactive";
import { useEscapeLayer } from "../../composables/useEscapeLayer";
import { cardAttachmentId, cardFileName } from "../../interactive/previewPlan";
import type { PreviewPosition } from "../../services/attachments";
import CardInlinePreview from "./CardInlinePreview.vue";

/** 打开请求：全部是真实身份键，不猜。 */
export interface MaterialPreviewRequest {
  boardId: string;
  cardId: string;
  /** 请求发起时这张卡上的附件 id（null = 以卡片当前关联为准） */
  attachmentId: string | null;
}

/** CardInlinePreview 的阅读位置回执（结构相同，直接转发给调用方持久化）。 */
export interface MaterialPreviewPosition {
  attachmentId: string;
  version: string;
  position: PreviewPosition;
}

const props = defineProps<{ request: MaterialPreviewRequest }>();

const emit = defineEmits<{
  (e: "close"): void;
  (e: "position", item: MaterialPreviewPosition): void;
}>();

const store = useInteractiveStore();
const hostEl = ref<HTMLElement | null>(null);
const closeButton = ref<HTMLButtonElement | null>(null);

/** 独立预览是阻断式阅读层：Tab 只在宿主内循环，不跑到底下的板面 / 工具栏。 */
function onHostKeydown(event: KeyboardEvent): void {
  if (event.key !== "Tab") return;
  const nodes = Array.from(
    hostEl.value?.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
    ) ?? [],
  ).filter((node) => node.offsetParent !== null);
  if (!nodes.length) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  const active = document.activeElement as HTMLElement | null;
  if (!event.shiftKey && active === last) {
    event.preventDefault();
    first.focus();
  } else if (event.shiftKey && active === first) {
    event.preventDefault();
    last.focus();
  }
}

/** 当前板面上的这张卡：板面、卡 id、附件 id 三项都要对得上才算同一份材料。 */
const card = computed(() => {
  if (String(store.boardId ?? "") !== String(props.request.boardId ?? "")) return null;
  const board = store.board;
  if (!board) return null;
  return board.cards.find((item) => item.id === props.request.cardId && !item.deleted) ?? null;
});

const currentAttachmentId = computed(() => (card.value ? cardAttachmentId(card.value) : ""));

/**
 * 不可预览的真实原因（null = 可以预览）。
 * 每一句都说明「哪一件事不成立」，不冒充成加载中，也不自动换一份文件顶上。
 */
const unavailableReason = computed<string | null>(() => {
  if (String(store.boardId ?? "") !== String(props.request.boardId ?? "")) {
    return "这块板面已经切换：当前板面上没有这次预览对应的卡片，请回到原板再打开。";
  }
  if (!card.value) return "这张卡片已经不在当前板面上（可能已删除），没有可预览的材料。";
  const expected = String(props.request.attachmentId ?? "").trim();
  if (expected && expected !== currentAttachmentId.value) {
    return "这张卡的材料已经更换：原来的预览请求已经失效，请用卡片上的预览入口重新打开。";
  }
  if (!currentAttachmentId.value) return "这张卡还没有关联材料：没有可预览的内容。";
  return null;
});

const fileName = computed(() => {
  if (!card.value) return "";
  return cardFileName(card.value) || "未命名附件";
});

const title = computed(() => (unavailableReason.value ? "材料预览不可用" : "材料预览：" + fileName.value));

function close(): void {
  emit("close");
}

function onPosition(item: MaterialPreviewPosition): void {
  emit("position", item);
}

useEscapeLayer({
  id: "material-preview-host",
  active: () => true,
  onEscape: () => {
    close();
    return true;
  },
});

onMounted(() => {
  void nextTick(() => closeButton.value?.focus());
});

defineExpose({
  /** 关闭按钮元素（页面把焦点还给原卡前可以用它做兜底判断）。 */
  getCloseButton: () => closeButton.value,
});
</script>

<template>
  <section
    ref="hostEl"
    class="material-preview"
    data-im="material-preview-host"
    aria-modal="true"
    @keydown="onHostKeydown"
    :data-card-id="props.request.cardId"
    :data-attachment-id="props.request.attachmentId ?? ''"
    :data-unavailable="unavailableReason ? '1' : '0'"
    role="dialog"
    :aria-label="title"
  >
    <header class="mp-head">
      <h2 class="mp-title" data-im="material-preview-title">{{ title }}</h2>
      <button
        ref="closeButton"
        type="button"
        class="mp-close"
        data-im="material-preview-close"
        aria-label="关闭材料预览（焦点回到原卡）"
        v-qio-tip="'关闭预览：焦点回到原来的卡片'"
        @click="close"
      >关闭</button>
    </header>

    <div class="mp-body" data-im="material-preview-body">
      <CardInlinePreview
        v-if="!unavailableReason"
        :card="card!"
        :active="true"
        :on-close="close"
        context="material"
        @position="onPosition"
      />
      <p v-else class="mp-state" role="status" data-im="material-preview-unavailable">
        {{ unavailableReason }}
      </p>
    </div>
  </section>
</template>

<style scoped>
/* 独立预览区：桌面 / 侧栏风格的一块圆角面板；不遮住整页，可继续看到板面上下文。 */
.material-preview {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  width: 100%;
  height: 100%;
  background: var(--bg-elevated);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  box-shadow: var(--elev-floating, var(--shadow-2));
  overflow: hidden;
}
.mp-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  flex: none;
  padding: var(--sp-2);
  border-bottom: 1px solid var(--border-subtle);
  background: var(--bg-surface);
}
.mp-title {
  margin: 0;
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--serif);
  font-size: var(--fs-md);
  color: var(--text-strong);
}
.mp-close {
  flex: none;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  padding: 1px var(--sp-2);
  cursor: pointer;
}
.mp-close:hover { color: var(--text-strong); border-color: var(--border-strong); }
.mp-close:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.mp-body {
  flex: 1 1 auto;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.mp-state {
  margin: 0;
  padding: var(--sp-3);
  font-size: var(--fs-sm);
  color: var(--text-secondary);
  line-height: var(--lh-base);
}
</style>
