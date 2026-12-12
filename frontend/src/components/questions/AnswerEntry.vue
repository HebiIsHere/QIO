<script setup lang="ts">
/**
 * 待答 / 续作重试的**唯一入口**（契约 §8）。
 *
 * Composer 与互动提交区都挂它，但共享 store 用登记优先级保证全局只显示一个：
 * 互动页由提交区（priority 20）显示，对话页由输入区（priority 10）显示。
 * 门禁生效时按钮是「回答问题」；答案已保存但续作失败且弹窗被收起时，是「重试」。
 */
import { computed, onBeforeUnmount, onMounted } from "vue";
import { useQuestionsStore } from "../../stores/questions";

const props = withDefaults(
  defineProps<{
    /** 稳定身份（同一时刻只有一个区域能显示）。 */
    entryId: string;
    /** 大者优先：互动页提交区 > 输入区。 */
    priority?: number;
  }>(),
  { priority: 0 },
);

const questions = useQuestionsStore();

onMounted(() => questions.claimEntry(props.entryId, props.priority));
onBeforeUnmount(() => questions.releaseEntry(props.entryId));

const visible = computed(() => questions.answersEntryVisibleFor(props.entryId));
const blocked = computed(() => questions.sendBlockedReason);
const retryOnly = computed(() => !blocked.value && questions.retryEntryVisible);
const label = computed(() => (blocked.value ? "回答问题" : "重试"));
const reason = computed(() => {
  if (blocked.value) return blocked.value;
  if (retryOnly.value) return "上一组问题的答案已保存，但继续原任务没有成功。";
  return "";
});

function openModal(): void {
  questions.open();
}
</script>

<template>
  <div v-if="visible" class="ask-entry" :data-question-entry="props.entryId">
    <p class="ask-entry__reason" role="status">{{ reason }}</p>
    <button
      class="qio-btn primary ask-entry__button"
      type="button"
      data-test="ask-user-entry"
      @click="openModal"
    >
      {{ label }}
    </button>
  </div>
</template>

<style scoped>
.ask-entry {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  min-width: 0;
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated);
}
.ask-entry__reason {
  margin: 0;
  flex: 1 1 14ch;
  min-width: 0;
  color: var(--text-secondary);
  font-size: var(--fs-xs);
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.ask-entry__button {
  flex: none;
}
@media (max-width: 480px) {
  .ask-entry {
    align-items: stretch;
  }
  .ask-entry__button {
    width: 100%;
  }
}
</style>
