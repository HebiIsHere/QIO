<!--
  本次可提交的有效改动（子智能体 B）。

  数据来自服务端求差（提交回执里的 expressions，或保存后重算的 board_pending），
  不是操作流水。展示口径（PDF 02 / R28-B）：
  - 按**真实对象 id**（cardIds / groupId / linkId）合并同一对象的重复事件：一行 = 一个对象；
  - 默认一行只显示「动作 + 对象名称 + 会影响判断的短原因」；
  - 类别只作为中文短句出现（blank_card_added 等已知事件有用户可读映射，未知枚举回退
    「其他变化」），绝不把枚举 / 类型标记直出到默认阅读区；
  - 原始事件与内部字段收在按需展开的审计里，一条都不删；
  - 不自己开滚动层：空间与纵向滚动由外层提交面板统一承担（这里只负责内容）。
  状态一律用文字说明，颜色只做辅助。
-->
<script setup lang="ts">
import { computed } from "vue";
import {
  changeKindLabel,
  changeSummaryBody,
  objectChangeActionLabel,
  objectChangeRows,
  summarizeChanges,
} from "../../interactive/submission";
import type { BoardState } from "../../interactive/types";

const props = withDefaults(
  defineProps<{
    expressions?: import("../../interactive/types").Expression[];
    title?: string;
    emptyText?: string;
    /** true = 这些改动还没有提交（预览） */
    pending?: boolean;
    /**
     * 当前板面状态：只用来把改动行显示成**真实对象名称**（卡片 / 组 / 关系两端）。
     * 不参与求差，也不改变任何参与 / 清理判定；没有它时用中性回退。
     */
    state?: BoardState | null;
  }>(),
  {
    expressions: () => [],
    title: "本次有效改动",
    emptyText: "本次还没有可提交的改动（服务端在每次保存后重算）。",
    pending: true,
    state: null,
  },
);

const changeSummary = computed(() => summarizeChanges(props.expressions));
/** 合并后的展示行：一行 = 一个真实对象（重复事件已合并，原始事件仍在 row.expressions 里）。 */
const rows = computed(() => objectChangeRows(props.expressions, { state: props.state }));
/**
 * 标题口径：**对象**条数（合并后的行数），不是事件条数、更不是材料条数。
 * 这里把 total 覆盖成对象数，标题仍用同一句「本次改动 · N 项」，
 * 免得标题数一份、列表数另一份。
 */
const summary = computed(() => ({ ...changeSummary.value, total: rows.value.length }));
const heading = computed(() => "本次改动 · " + summary.value.total + " 项");

/** 事件摘要里只保留用户能读的对象 / 内容；类别名与枚举不进默认行。 */
function rowSummary(kind: string, summaryText: string): string {
  return changeSummaryBody(kind, summaryText);
}
</script>

<template>
  <section class="changes" aria-label="本次有效改动" data-qio-fit data-im="submit-change-list">
    <header class="changes-head">
      <h3 class="changes-title">{{ heading }}</h3>
      <p class="changes-headline" data-im="change-summary">{{ summary.headline }}</p>
    </header>
    <ul v-if="rows.length" class="changes-list" data-im="change-list">
      <li
        v-for="row in rows"
        :key="row.key"
        class="change"
        data-im="change-item"
        :data-change-action="row.action"
        :data-object-kind="row.objectKind"
        :data-object-id="row.objectId"
        :data-intent-bearing="row.intentBearing ? 'true' : 'false'"
        :data-change-kind="row.kinds.join(' ')"
      >
        <span class="change-action" data-im="change-action">{{ objectChangeActionLabel(row.action) }}</span>
        <span class="change-object" data-im="change-object">{{ row.objectName }}</span>
        <!-- 只有会影响判断（不算表达 / 空白卡 / 未知事件）时才写短原因 -->
        <span v-if="row.excludedReason" class="change-reason" data-im="change-reason">
          {{ row.excludedReason }}
        </span>
        <!--
          合并只发生在展示层：同一对象的原始事件收在这里，默认不展开，
          既保住审计事实，也不把系统流水铺在默认阅读区。
        -->
        <details v-if="row.expressions.length > 1" class="change-audit" data-im="change-audit">
          <summary>审计 · {{ row.expressions.length }} 条事件</summary>
          <ul class="change-audit-list">
            <li v-for="item in row.expressions" :key="item.id" data-im="change-audit-item">
              <span class="change-audit-kind" data-im="change-kind" :data-kind="item.kind">
                {{ changeKindLabel(item.kind) }}
              </span>
              <span class="change-audit-text">{{ rowSummary(item.kind, item.summary) || "（没有说明）" }}</span>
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
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-3);
  min-width: 0;
}
.changes-title {
  margin: 0;
  font-size: var(--fs-xs);
  font-weight: 600;
  color: var(--text-secondary);
}
.changes-headline {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
/*
  改动列表：**不自己开滚动层**。长列表由外层提交面板统一限高与纵向滚动，
  避免面板里再套一层列表滚动（长列表 + 窄窗只允许一层纵向滚动）。
*/
.changes-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.change {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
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
/* 对象名称是这一行要读的内容：允许换行，不用省略号藏住名字 */
.change-object {
  flex: 1 1 12ch;
  min-width: 0;
  color: var(--text-primary);
  overflow-wrap: anywhere;
}
.change-reason {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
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
  white-space: nowrap;
}
.change-audit-text { min-width: 0; overflow-wrap: anywhere; }
.changes-empty {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-faint);
}
</style>
