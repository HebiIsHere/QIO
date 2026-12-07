<script setup lang="ts">
/**
 * 消息末尾的卡片引用胶囊（R29 契约 §3.3）。
 *
 * 只做一件事：把「卡名 · 第 N 版」显示成一个可打开的入口。
 * - 位置：**只在消息内容末尾**由宿主（MessageItem / 星球讨论记录）渲染，
 *   不进正文 Markdown、不占全局栏、不自己开侧栏；
 * - 键盘：Enter / Space 与鼠标点击等价（这里显式处理，不依赖浏览器给
 *   role="button" 合成的 click —— 测试与真实键盘走同一条路径）；
 * - 关闭后的焦点返回由引用面板负责（它打开时记住触发元素），胶囊只负责被聚焦；
 * - cleaned：历史副本已清理时仍可打开面板看历史标题，胶囊上如实标注状态。
 */
import { computed } from "vue";
import { vQioTip } from "../composables/useQioTip";
import { cardReferenceChipLabel, type CardReferenceSummary } from "../services/cardReferences";

const props = withDefaults(
  defineProps<{
    reference: CardReferenceSummary;
    /** 面板正打开这一条：只用于视觉选中态，不改变行为 */
    active?: boolean;
  }>(),
  { active: false },
);

const emit = defineEmits<{ (e: "open", reference: CardReferenceSummary): void }>();

const label = computed(() => cardReferenceChipLabel(props.reference));
const cleaned = computed(() => props.reference.availability === "cleaned");
const retryable = computed(() => props.reference.availability === "retryable");

const ariaLabel = computed(() => {
  const base = "查看引用：" + label.value;
  if (cleaned.value) return base + "（历史副本已清理，只能查看历史标题）";
  if (retryable.value) return base + "（历史副本暂时读不到，可以重试）";
  return base;
});
const tip = computed(() => {
  if (cleaned.value) return "这张卡片的历史副本已按清理规则清除，只保留历史标题";
  if (retryable.value) return "历史副本暂时读不到（权限 / 忙碌 / 路径暂不可用），打开后可重试";
  return "打开这次引用的当时版本（只读）";
});

/**
 * 打开。点击 / Enter / Space 都先把这个胶囊本身聚焦：
 * 面板打开时会记住当时的 activeElement，关闭后焦点才能回到这里，
 * 而不是掉到 body 上（键盘用户必须能接着用 Tab 走下去）。
 */
function activate(event?: Event): void {
  const target = event?.currentTarget;
  if (event && target instanceof HTMLElement && typeof target.focus === "function") {
    target.focus({ preventScroll: true });
  }
  emit("open", props.reference);
}

/**
 * Enter / Space 激活。输入法选词中的空格（isComposing）不是激活键 ——
 * 中文输入时按空格确认候选词不该打开面板。
 */
function onKeydown(event: KeyboardEvent): void {
  if (event.isComposing) return;
  if (event.key !== "Enter" && event.key !== " " && event.key !== "Spacebar") return;
  event.preventDefault();
  event.stopPropagation();
  activate();
}
</script>

<template>
  <span
    class="card-ref-chip"
    role="button"
    tabindex="0"
    :data-ref-id="reference.refId"
    :data-card-id="reference.cardId"
    :data-version="reference.version"
    :data-availability="reference.availability"
    :data-active="active ? 'true' : undefined"
    :aria-label="ariaLabel"
    :aria-pressed="active ? 'true' : undefined"
    v-qio-tip="tip"
    @click="activate($event)"
    @keydown="onKeydown"
  >
    <span class="crc-text">{{ label }}</span>
    <span
      v-if="cleaned || retryable"
      class="crc-state mono"
      :data-state="cleaned ? 'cleaned' : 'retryable'"
    >{{ cleaned ? "已清理" : "待重试" }}</span>
  </span>
</template>

<style scoped>
/*
  胶囊：等宽字只用于版本号（数据声部），卡名走正文声部。
  颜色全部用 token；暗色 / 亮色跟随 :root[data-theme]。
*/
.card-ref-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 2px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  background: var(--bg-inset);
  color: var(--text-secondary);
  font-family: var(--sans);
  font-size: var(--fs-xs);
  line-height: 1.7;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease-1), background var(--dur-fast) var(--ease-1),
    border-color var(--dur-fast) var(--ease-1);
}
.card-ref-chip:hover {
  color: var(--text-strong);
  background: var(--layer-hover);
  border-color: var(--border-strong);
}
.card-ref-chip:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.card-ref-chip[data-active="true"] {
  color: var(--text-strong);
  border-color: var(--accent-soft);
  background: var(--accent-soft);
}
.card-ref-chip[data-availability="cleaned"] {
  color: var(--text-muted);
  border-style: dashed;
}
.card-ref-chip[data-availability="retryable"] {
  color: var(--text-muted);
}
.crc-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.crc-state {
  flex: none;
  font-size: 10px;
  letter-spacing: 0.04em;
  color: var(--text-faint);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  padding: 0 5px;
}
@media (prefers-reduced-motion: reduce) {
  .card-ref-chip {
    transition: none;
  }
}
</style>
