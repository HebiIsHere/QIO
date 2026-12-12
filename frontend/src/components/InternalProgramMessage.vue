<!--
  程序生成的消息（互动意图续作 / 板面提交轮 / 问答续作轮）。

  2026-12-10 用户实测：后端把这类轮次的 user 消息标成
  content_type=intent_execution / board_submission / question_resume，正文是程序内部提示
  （板面 id、提交 id、意图 id、尝试次数、授权版本……）。它**不是用户说的话**：
  - 不套用户消息气泡、不显示任何内部编号 / 尝试次数 / 授权版本 / 原始提示；
  - 只用固定标签（提交成果 / 程序续作）+ 一句用户可读摘要；
  - 历史与实时、对话模式与互动模式共用本组件（消息流是同一个）。

  有服务端 intent_execution 展示对象的记录仍由 IntentExecutionMessage 渲染
  （那张卡有状态与执行经过）；本组件只负责「没有展示对象 / 板面提交」的兜底。
-->
<script setup lang="ts">
import { computed } from "vue";

/** 程序消息的种类：意图续作 / 板面提交 / 问答续作。 */
export type ProgramMessageKind = "intent_execution" | "board_submission" | "question_resume";

const props = defineProps<{ kind: ProgramMessageKind }>();

/** 固定标签：用户一眼能看出这是程序发的，不是自己发的话。 */
const label = computed(() => {
  if (props.kind === "board_submission") return "提交成果";
  if (props.kind === "question_resume") return "问答续作";
  return "程序续作";
});

/** 可读摘要：只描述「发生了什么」，不含内部编号与原始提示。 */
const summary = computed(() => {
  if (props.kind === "board_submission") {
    return "QIO 已收到这次板面提交，正在按提交的内容处理。";
  }
  if (props.kind === "question_resume") {
    return "QIO 正在按你的回答继续原请求。";
  }
  return "QIO 正在按你确认的意图继续执行。";
});
</script>

<template>
  <section
    class="program-message qio-card"
    :data-kind="kind"
    data-test="internal-program-message"
    :aria-label="label + '：程序生成的消息'"
  >
    <span class="program-tag qio-tag" data-test="internal-program-tag">{{ label }}</span>
    <span class="program-summary" data-test="internal-program-summary">{{ summary }}</span>
  </section>
</template>

<style scoped>
/* 与用户消息明确区分：左侧整宽记录条，不用气泡、不用用户侧玫红规线。 */
.program-message {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 10px;
  width: 100%;
  min-width: 0;
  margin: 6px 0;
  padding: 10px 14px;
  color: var(--text-secondary);
  font-size: var(--fs-sm);
  line-height: 1.6;
}
.program-tag {
  flex: none;
}
.program-summary {
  min-width: 0;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
</style>
