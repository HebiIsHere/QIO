<!--
  本次可提交的有效改动（子智能体 B）。

  数据来自服务端求差（提交回执里的 expressions，或保存后重算的 board_pending），
  不是操作流水。展示口径（PDF 02）：
  - 按**真实对象 id**（cardIds / groupId / linkId）合并同一对象的重复事件：一行 = 一个对象；
  - 每行写清动作（新增 / 修改 / 删除 / 只影响显示）与「是否作为表达」的原因；
  - 合并只发生在展示层：原始事件保留在 data-object-id 与「审计」里，一条都不删；
  - 系统枚举（expression.kind）只作为类别文字出现，原始事件流水收在按需展开的审计里。
  状态一律用文字说明，颜色只做辅助。
-->
<script setup lang="ts">
import { computed } from "vue";
import {
  changeKindLabel,
  objectChangeActionLabel,
  objectChangeRows,
  objectKindLabel,
  summarizeChanges,
} from "../../interactive/submission";
// 改动列表是独立并列的列表：可以自己滚，但滚动条外观走统一 QIO 指示条。
import { vQioScrollbar } from "../../composables/useQioScrollbars";

const props = withDefaults(
  defineProps<{
    expressions?: import("../../interactive/types").Expression[];
    title?: string;
    emptyText?: string;
    /** true = 这些改动还没有提交（预览） */
    pending?: boolean;
  }>(),
  {
    expressions: () => [],
    title: "本次有效改动",
    emptyText: "本次还没有可提交的改动（服务端在每次保存后重算）。",
    pending: true,
  },
);

const changeSummary = computed(() => summarizeChanges(props.expressions));
/** 合并后的展示行：一行 = 一个真实对象（重复事件已合并，原始事件仍在 row.expressions 里）。 */
const rows = computed(() => objectChangeRows(props.expressions));
/**
 * 标题口径：**对象**条数（合并后的行数），不是事件条数、更不是材料条数。
 * 这里把 total 覆盖成对象数，标题仍用同一句「本次改动 · N 项」，
 * 免得标题数一份、列表数另一份。
 */
const summary = computed(() => ({ ...changeSummary.value, total: rows.value.length }));
const heading = computed(() => "本次改动 · " + summary.value.total + " 项");

/**
 * 行摘要只保留具体内容：服务端 summary 有时会在正文里再重复一次类别名
 * （如「新增关系：…」），行首已经用类别标签说了一次，这里只留后面的内容。
 */
function rowSummary(kind: string, summaryText: string): string {
  const label = changeKindLabel(kind as never);
  const text = String(summaryText ?? "").trim();
  if (!text) return "";
  if (text.startsWith(label)) {
    return text.slice(label.length).replace(/^[：:\s·\-—]+/, "").trim();
  }
  return text;
}

/** 一行里要说清的类别文字（合并了多条事件时按出现顺序列出去重后的类别）。 */
function kindLabelText(row: { kinds: string[] }): string {
  return row.kinds.map((kind) => changeKindLabel(kind as never)).join(" / ");
}

/**
 * 正文：去掉开头重复的类别名（可能连着出现多个），保证同一行里类别只说一次。
 * 正文为空时给「（服务端没有给出说明）」，不编造内容。
 */
function rowBody(row: { kinds: string[]; summary: string }): string {
  let text = String(row.summary ?? "").trim();
  for (let guard = 0; guard < 4 && text; guard += 1) {
    const label = row.kinds
      .map((kind) => changeKindLabel(kind as never))
      .find((candidate) => text.startsWith(candidate));
    if (!label) break;
    const rest = rowSummary(label, text);
    if (rest === text) break;
    text = rest;
  }
  return text || "（服务端没有给出说明）";
}
</script>

<template>
  <section class="changes" aria-label="本次有效改动" data-qio-fit data-im="submit-change-list">
    <header class="changes-head">
      <h3 class="changes-title">{{ heading }}</h3>
      <p class="changes-headline" data-im="change-summary">{{ summary.headline }}</p>
    </header>
    <ul
      v-if="rows.length"
      class="changes-list"
      data-im="change-list"
      v-qio-scrollbar="{ policy: 'auto', axis: 'y' }"
    >
      <li
        v-for="row in rows"
        :key="row.key"
        class="change"
        data-im="change-item"
        :data-change-action="row.action"
        :data-object-kind="row.objectKind"
        :data-object-id="row.objectId"
        :data-intent-bearing="row.intentBearing ? 'true' : 'false'"
      >
        <span class="change-action" data-im="change-action">{{ objectChangeActionLabel(row.action) }}</span>
        <span class="change-object" data-im="change-object">{{ objectKindLabel(row.objectKind) }}</span>
        <span class="change-kind" data-im="change-kind">{{ kindLabelText(row) }}</span>
        <span class="change-summary">{{ rowBody(row) }}</span>
        <span class="change-bearing" :class="{ faint: !row.intentBearing }">
          {{ row.excludedReason || "作为表达" }}
        </span>
        <!--
          合并只发生在展示层：同一对象的原始事件收在这里，默认不展开，
          既保住审计事实，也不把系统流水铺在默认阅读区。
        -->
        <details v-if="row.expressions.length > 1" class="change-audit" data-im="change-audit">
          <summary>审计 · {{ row.expressions.length }} 条事件</summary>
          <ul class="change-audit-list">
            <li v-for="item in row.expressions" :key="item.id" data-im="change-audit-item">
              <span class="change-audit-kind">{{ changeKindLabel(item.kind) }}</span>
              <span class="change-audit-text">{{ rowSummary(item.kind, item.summary) }}</span>
            </li>
          </ul>
        </details>
      </li>
    </ul>
    <p v-else class="changes-empty" data-im="change-list">{{ emptyText }}</p>
  </section>
</template>

<style scoped>
.changes {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
}
.changes-head {
  display: flex;
  align-items: baseline;
  gap: var(--sp-3);
  min-width: 0;
}
.changes-title {
  margin: 0;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-secondary);
  white-space: nowrap;
}
.changes-headline {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/*
  改动列表：独立并列的列表，可以自己滚（不把提交区拆进正文那一层）。
  滚动条外观由统一 QIO 指示条负责：默认隐藏、滚动时出现、不占布局列。
*/
.changes-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 118px;
  overflow-y: auto;
  overflow-x: hidden;
}
.change {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-primary);
  min-width: 0;
}
/* 动作：新增 / 修改 / 删除 / 只影响显示。用文字 + 中性边框，不靠颜色区分语义 */
.change-action {
  flex: none;
  color: var(--text-primary);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  padding: 0 var(--sp-1);
  white-space: nowrap;
}
.change-object {
  flex: none;
  color: var(--text-muted);
  white-space: nowrap;
}
.change-kind {
  flex: none;
  color: var(--link);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-lg);
  padding: 0 var(--sp-1);
  white-space: nowrap;
}
.change-summary {
  flex: 1 1 8ch;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-secondary);
}
.change-bearing {
  flex: none;
  color: var(--text-muted);
  white-space: nowrap;
}
.change-bearing.faint { color: var(--text-faint); }
/* 审计：默认收起，展开后是原始事件流水（按需查阅，不占默认阅读区） */
.change-audit {
  flex: 1 1 100%;
  min-width: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.change-audit > summary {
  cursor: pointer;
  color: var(--text-muted);
}
.change-audit-list {
  list-style: none;
  margin: 2px 0 0;
  padding: 0 0 0 var(--sp-2);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.change-audit-item {
  display: flex;
  gap: var(--sp-2);
  min-width: 0;
}
.change-audit-kind {
  flex: none;
  color: var(--link);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-lg);
  padding: 0 var(--sp-1);
}
.change-audit-text { min-width: 0; overflow-wrap: anywhere; }
.changes-empty {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-faint);
}
</style>
