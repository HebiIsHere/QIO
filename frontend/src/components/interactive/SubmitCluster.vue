<!--
  提交区（底部工具栏右端，由 BoardToolbar 渲染）。

  第三轮返修（2026-12-06）后的唯一职责：
  1. 保存与提交分开：「已保存」不等于「QIO 已收到」；
  2. 提交按钮就是进度与重试的唯一位置（正在提交 / 已提交处理中 / 正在确认 / 暂时无法确认 / 重试）；
  3. 失败原因与「确认失败后直接重试」默认可见；连续第三次同因失败才附失败码；
  4. 待审批、理解状态、保存冲突与提交结果未知的查证都保留（不在这一轮删除）。

  已删除：提交详情 / 提交范围摘要 / 对象清单 / 「上次提交结果」「上次提交过程」
  「本次提交范围与改动」三个旧面板及其专用开合、焦点恢复与 Esc 注册。
-->
<script setup lang="ts">
import { vQioTip } from "../../composables/useQioTip";
import { computed, ref } from "vue";
import { useInteractiveStore } from "../../stores/interactive";
import {
  BATCH_LIST_MIN,
  approveAvailability,
  locatePreview,
  previewBounds,
  rejectAvailability,
  understandingOutcome,
  understandingSettled,
  understandingStatusLabel,
  understandingText,
} from "../../interactive/approval";
import type { Intent } from "../../interactive/types";
import { submitFailureBrief } from "../../interactive/submission";
import { humanizeFailure } from "./displayText";
import { vQioScrollbar } from "../../composables/useQioScrollbars";

const props = withDefaults(
  defineProps<{
    /** 悬浮对话工具栏 / rail icons 档：只压紧外观，不改提交逻辑。 */
    compact?: boolean;
    /** 互动页底部操作行（窄形态）：没有第二行统计。 */
    dense?: boolean;
  }>(),
  { compact: false, dense: false },
);
const store = useInteractiveStore();

const busy = computed(() => store.submitStatus === "submitting");
const submitting = computed(() => busy.value);
const uStatus = computed(() => store.understandingStatus);
const uSettled = computed(() => understandingSettled(uStatus.value));
const uOutcome = computed(() => understandingOutcome(uStatus.value));
const missingText = computed(() => {
  const missing = store.understanding?.clarification?.missing ?? [];
  return missing.length ? missing.join("、") : "请补充这次要做什么";
});
const newChainLayerActive = computed(() => store.intentViews.length > 0);
const pendingApprovals = computed(() =>
  store.understandingIntents.filter((item) =>
    ["pending", "needs_update", "waiting_dependency", "waiting_confirm"].includes(item.status),
  ),
);
const batchListAvailable = computed(() =>
  store.batches.some(
    (batch) => batch.intentIds.length >= BATCH_LIST_MIN && batch.pendingIds.length > 0,
  ),
);

/**
 * 失败说明（契约 §11.6）：原因、保留情况、下一步全部取**本次请求**的事实。
 * 连续同因失败第三次起才附失败码（stable reason，非展示文案）。
 */
const failure = computed(() =>
  submitFailureBrief({
    status: store.submitStatus,
    error: store.submitError,
    saveStatus: store.saveStatus,
    saveError: store.saveError,
    dirty: store.dirty,
    lastResult: store.lastSubmission,
  }),
);

/**
 * 提交区反馈（第三轮任务书的状态表）：只从 store 的真实提交状态 / 受理回执 / 查证结果派生，
 * 不猜、不按旧结果冒充本次。
 */
type SubmitFeedback =
  | "ready"
  | "submitting"
  | "accepted"
  | "replied"
  | "verifying"
  | "unknown"
  | "failed"
  | "settled";
const feedback = computed<SubmitFeedback>(() => {
  if (store.acceptanceLookupPending) return "verifying";
  if (store.submitStatus === "submitting") return "submitting";
  if (store.submitStatus === "unknown" || store.submitResultUnknown) return "unknown";
  if (store.submitStatus === "failed" || failure.value) return "failed";
  if (store.submitStatus === "succeeded") {
    /**
     * 第四轮返修 2：等待回复状态由**同一 turnId 的会话事实**结束。
     *
     * - 首段可见助手回复已经出现 = 已收到回复，不再显示「已提交，处理中…」；
     * - 整轮完成只认真实结束事件（TURN_END 的权威事实 / endTurn），首段回复不算完成；
     * - 没有真实 turnId 时不猜，回退到既有理解状态判定。
     */
    if (store.roundReplyEnded) return "settled";
    if (store.roundReplySeen) return "replied";
    const round = store.roundStatus;
    if (round === "queued" || round === "processing" || round === "awaiting_confirm") return "accepted";
    return "settled";
  }
  if (store.submitStatus === "duplicate" || store.submitStatus === "empty") return "settled";
  return "ready";
});
const progressText = computed(() => {
  switch (feedback.value) {
    case "submitting":
      return "正在提交…";
    case "verifying":
      return "正在确认提交…";
    case "accepted":
      return "已提交，处理中…";
    case "replied":
      return "已收到回复";
    case "unknown":
      return "暂时无法确认是否提交";
    case "failed":
      return "这次提交没有成功";
    case "settled":
      // 第四轮返修 2：空提交没有可提交的改动，不能说成「已提交」。
      if (store.submitStatus === "duplicate") return "已提交过";
      if (store.submitStatus === "empty") return "没有可提交的改动";
      return "已提交";
    default:
      return "";
  }
});
const submitLabel = computed(() => {
  switch (feedback.value) {
    case "submitting":
      return "正在提交…";
    case "verifying":
      return "正在确认提交…";
    case "accepted":
      return "已提交，处理中…";
    case "replied":
      return "已收到回复";
    case "unknown":
      return "暂时无法确认是否提交";
    case "failed":
      return "重试";
    default:
      return "提交给 QIO";
  }
});
const submitAriaLabel = computed(() => {
  if (feedback.value === "unknown") {
    return "暂时无法确认是否提交：点这里沿用同一个请求身份继续提交或查证，不会创建第二笔提交";
  }
  if (feedback.value === "accepted") return "已提交，处理中…";
  if (feedback.value === "replied") return "已收到回复：整轮是否结束以真实结束事件为准";
  if (feedback.value === "failed") return "重试这次提交（沿用同一笔提交的内容与范围）";
  return submitLabel.value;
});
const statusTone = computed(() => {
  if (feedback.value === "failed" || feedback.value === "unknown") return "problem";
  if (feedback.value === "submitting" || feedback.value === "verifying") return "waiting";
  if (feedback.value === "accepted") return "active";
  return "plain";
});

const failureShort = computed(() => humanizeFailure(failure.value?.reason).short);
const failureCode = computed(() => store.submitFailureCode);
const isFailed = computed(() => failure.value !== null);

const impactCheckErrorText = computed(() => {
  const raw = store.impactCheckError;
  return raw ? humanizeFailure(raw, { maxShort: 60 }).short : "";
});
const rechecking = ref(false);
async function recheckImpact(): Promise<void> {
  if (rechecking.value) return;
  rechecking.value = true;
  try {
    await store.saveNow();
  } finally {
    rechecking.value = false;
  }
}

const refreshFailed = computed(
  () => store.submitRefreshState === "error" || Boolean(store.submitRefreshError),
);
const refreshErrorText = computed(() =>
  store.submitRefreshError ? humanizeFailure(store.submitRefreshError).short : "原因未知",
);
const refreshRetrying = ref(false);
async function retryRefresh(): Promise<void> {
  if (refreshRetrying.value) return;
  refreshRetrying.value = true;
  try {
    await store.retrySubmitRefresh();
  } finally {
    refreshRetrying.value = false;
  }
}

const verifyingAcceptance = ref(false);
async function verifyAcceptance(): Promise<void> {
  if (verifyingAcceptance.value) return;
  verifyingAcceptance.value = true;
  try {
    await store.confirmAcceptanceAfterUnclear();
  } finally {
    verifyingAcceptance.value = false;
  }
}

const removalConflicts = computed(() => Object.values(store.boardRemovalConflicts));
function resolveRemovalConflict(id: string, choice: "keep-deleted" | "restore-server"): void {
  store.resolveBoardRemovalConflict(id, choice);
}

const promotedCount = computed(() => store.promotedDraftsCount);
const handledSummary = computed(() => {
  const items = store.understandingIntents;
  if (!items.length || pendingApprovals.value.length) return "";
  let live = 0;
  let waiting = 0;
  let settled = 0;
  for (const intent of items) {
    const status = store.executionStatus[intent.id] ?? intent.execution?.status ?? "none";
    if (status === "queued" || status === "running") live += 1;
    else if (status === "done" || status === "failed" || status === "cancelled") settled += 1;
    else waiting += 1;
  }
  const parts: string[] = [];
  if (live) parts.push("执行中 " + live + " 项");
  if (waiting) parts.push("等待执行记录 " + waiting + " 项");
  if (settled) parts.push("已结束 " + settled + " 项");
  return parts.length ? "本次任务：" + parts.join(" · ") + "（取服务端执行记录）" : "";
});

const decisionBusy = ref<string | null>(null);
const decisionNote = ref<string | null>(null);
async function decide(intent: Intent, decision: "approve" | "reject"): Promise<void> {
  if (decisionBusy.value) return;
  decisionBusy.value = intent.id;
  decisionNote.value = null;
  try {
    const result =
      decision === "approve"
        ? await store.approve(intent.id, approveAvailability(intent).needsConfirm)
        : await store.reject(intent.id);
    decisionNote.value = result.ok
      ? decision === "approve"
        ? result.detail ?? "已批准：任务已经交给真实执行，进度以执行记录为准。"
        : "已拒绝：预览消失，板面原内容保留。"
      : "没有" +
        (decision === "approve" ? "批准" : "拒绝") +
        "：" +
        (result.detail ?? result.reason ?? "服务端未说明原因");
  } finally {
    decisionBusy.value = null;
  }
}
function locateOnBoard(intent: Intent): void {
  locatePreview(intent.id, previewBounds(intent.preview));
}
function openBatchList(): void {
  store.openTaskCenter("pending");
}

const retrying = ref(false);
const understandingActionNote = ref("");
async function retryUnderstandingNow(): Promise<void> {
  if (retrying.value) return;
  retrying.value = true;
  understandingActionNote.value = "";
  try {
    const result = await store.retryUnderstanding();
    if (!result.ok) understandingActionNote.value = result.reason ?? "没有开始重试";
  } finally {
    retrying.value = false;
  }
}
/** 当前阶段说明：只留**当前**阶段的（理解已结束 / 已有结论时旧的「正在理解」只算历史，不显示）。 */
const currentNotes = computed(() => {
  const list: { key: string; text: string }[] = [];
  if (store.understandingNote && store.understandingNoteOwnsCurrentStage) {
    list.push({ key: "understanding", text: store.understandingNote });
  }
  if (store.submitNote && store.submitNoteOwnsCurrentStage) {
    list.push({ key: "submit", text: store.submitNote });
  }
  return list;
});
const showUnderstanding = computed(
  () =>
    uOutcome.value === "clarification" ||
    uStatus.value === "failed" ||
    Boolean(uStatus.value && !uSettled.value) ||
    pendingApprovals.value.length > 0,
);
const uText = computed(() => {
  if (submitting.value) {
    return {
      label: "正在提交",
      detail: "正在保存板面并把这次表达交给 QIO；受理成功后会立刻显示「已提交，处理中…」。",
      tone: "waiting" as const,
    };
  }
  if (!store.understandingStatus && store.submitStatus === "succeeded") {
    return {
      label: "已提交",
      detail: "这次提交已经记录；理解状态以服务端记录为准。",
      tone: "waiting" as const,
    };
  }
  return understandingText(store.understanding, store.understandingStatus);
});
const outcomeLabel = computed(() => {
  const state = store.understandingStatus ?? store.understanding?.status ?? null;
  return state ? understandingStatusLabel(state) : "";
});

/**
 * 提交已经落定、且没有任何需要用户处理的事（2026-12-09 用户要求）：
 * 「本次提交 / 已受理 / 已提交过」这张常驻状态卡不再显示，输入框上方保持干净。
 * 失败、结果未知、刷新失败、冲突、待审批、需要补充——这些仍然照常出现。
 */
const quietSettled = computed(() => {
  // 只收掉「已提交过」这一张：重复提交没有新动作，不该在输入框上方常驻一张卡。
  // 进行中（正在提交 / 已提交处理中）、失败、结果未知、冲突、待审批、需要补充仍照常显示。
  if (store.submitStatus !== "duplicate") return false;
  if (failure.value || refreshFailed.value || removalConflicts.value.length || impactCheckErrorText.value) return false;
  if (pendingApprovals.value.length || understandingActionNote.value) return false;
  if (uOutcome.value === "clarification" || uStatus.value === "failed") return false;
  return true;
});

const hasNotes = computed(
  () =>
    feedback.value !== "ready" ||
    promotedCount.value > 0 ||
    isFailed.value ||
    refreshFailed.value ||
    removalConflicts.value.length > 0 ||
    Boolean(impactCheckErrorText.value) ||
    showUnderstanding.value ||
    Boolean(handledSummary.value) ||
    Boolean(understandingActionNote.value),
);

function onSubmit(): void {
  void store.submit();
}

/** 已删除的详情 / 面板入口：页面壳与工具栏不再转发；保留空实现只为旧调用方不抛错。 */
function closePanel(): void {}
function isPanelOpen(): boolean {
  return false;
}
</script>

<template>
  <div
    class="submit-cluster"
    :class="{ 'is-compact': compact, 'is-dense': dense }"
    data-im="submit-cluster"
    :data-im-failed="isFailed ? '1' : undefined"
    :data-feedback="feedback"
  >
    <!-- 说明区：提交进度 / 失败与重试 / 待审批 / 冲突处理；默认可见，不再藏进面板。 -->
    <div v-if="hasNotes && !quietSettled" class="sc-notes" data-im="submit-notes">
      <p
        v-if="feedback !== 'ready'"
        class="line state-line"
        :data-state-tone="statusTone"
        data-im="submit-status"
        role="status"
      >本次提交：{{ progressText }}</p>

      <p
        v-if="promotedCount > 0"
        class="promoted line faint"
        data-im="submit-draft-promoted"
        role="status"
      >
        这次有 {{ promotedCount }} 条未点完成编辑的文字已随本次提交生效（已作为正式正文提交给 QIO，不是丢弃）。
      </p>

      <div
        v-if="showUnderstanding"
        class="understanding"
        data-im="understanding"
        :data-understanding-status="uStatus ?? 'none'"
        :data-understanding-outcome="uOutcome"
      >
        <p class="u-line">
          <strong class="u-label" :class="'tone-' + uText.tone" data-im="understanding-status">
            {{ uText.label }}
          </strong>
          <span class="u-detail" data-im="understanding-detail" v-qio-tip="uText.detail">
            {{ outcomeLabel || uText.detail }}
          </span>
        </p>
        <button
          v-if="!submitting && uStatus === 'failed'"
          class="details"
          type="button"
          data-im="understanding-retry"
          :disabled="retrying"
          @click="retryUnderstandingNow"
        >
          {{ retrying ? "重试中…" : "重试理解（从这次提交的快照恢复）" }}
        </button>

        <div
          v-if="pendingApprovals.length && !newChainLayerActive"
          class="approvals"
          data-im="submit-approvals"
          :data-approval-count="pendingApprovals.length"
        >
          <p class="approvals-head" data-im="submit-approval-state" role="status">
            待审批 {{ pendingApprovals.length }} 项（批准前不会改动板面）
          </p>
          <ul class="approval-rows" v-qio-scrollbar data-qio-fit>
            <li
              v-for="intent in pendingApprovals"
              :key="intent.id"
              class="approval-row"
              data-im="submit-approval-item"
              :data-intent-id="intent.id"
            >
              <span v-if="intent.demo" class="approval-demo">演示</span>
              <span class="approval-name">{{ intent.title }}</span>
              <button
                class="mini"
                type="button"
                data-im="submit-approve"
                :data-intent-id="intent.id"
                :disabled="decisionBusy === intent.id || !approveAvailability(intent).allowed"
                v-qio-tip="approveAvailability(intent).text"
                @click="decide(intent, 'approve')"
              >
                {{ decisionBusy === intent.id ? "处理中…" : "批准" }}
              </button>
              <button
                class="mini"
                type="button"
                data-im="submit-reject"
                :data-intent-id="intent.id"
                :disabled="decisionBusy === intent.id || !rejectAvailability(intent).allowed"
                v-qio-tip="rejectAvailability(intent).text"
                @click="decide(intent, 'reject')"
              >
                拒绝
              </button>
              <button
                class="mini ghost"
                type="button"
                data-im="submit-locate"
                :data-intent-id="intent.id"
                @click="locateOnBoard(intent)"
              >
                定位
              </button>
            </li>
          </ul>
          <span class="approvals-actions">
            <button
              v-if="batchListAvailable"
              class="details"
              type="button"
              data-im="submit-open-batch"
              @click="openBatchList"
            >
              打开批量审批
            </button>
            <span v-if="decisionNote" class="u-note" data-im="submit-decision-note" role="status">
              {{ decisionNote }}
            </span>
          </span>
        </div>

        <p v-if="uOutcome === 'clarification'" class="u-note" data-im="understanding-missing">
          需要你补充：{{ missingText }}；这次没有生成任何任务。
        </p>
      </div>

      <p
        v-for="note in currentNotes"
        :key="'note-' + note.key"
        class="u-note"
        :data-im="note.key === 'submit' ? 'submit-acceptance-note' : 'understanding-note'"
        role="status"
      >{{ note.text }}</p>

      <p v-if="handledSummary" class="u-note" data-im="submit-handled-state" role="status">
        {{ handledSummary }}
      </p>
      <p v-if="understandingActionNote" class="u-note err" data-im="understanding-action-note">
        {{ understandingActionNote }}
      </p>

      <!-- 失败：原因 + 保留情况 + 重试就在原位；连续同因第三次才附失败码。 -->
      <p v-if="failure" class="failure" role="alert" data-im="submit-failure">
        <span class="failure-reason" data-im="submit-failure-reason"><span class="failure-label">失败原因：</span>{{ failureShort }}</span>
        <span class="failure-retention" data-im="submit-failure-retention">{{ failure.retention }}</span>
        <span v-if="failureCode" class="failure-code mono" data-im="submit-failure-code">失败码：{{ failureCode }}</span>
      </p>

      <!-- 结果未知：既不是成功也不是失败；保留改动，按同一请求身份查证。 -->
      <p v-else-if="store.submitStatus === 'unknown'" class="blocked" role="status" data-im="submit-unknown">
        <span class="blocked-text" data-im="submit-unknown-reason">提交结果待确认，改动已保留</span>
        <button
          class="details"
          type="button"
          data-im="submit-unknown-verify"
          :disabled="verifyingAcceptance"
          @click="verifyAcceptance"
        >
          {{ verifyingAcceptance ? "查证中…" : "查提交结果" }}
        </button>
        <span
          v-if="store.acceptanceLookupNote"
          class="blocked-text faint"
          data-im="submit-unknown-lookup-note"
        >{{ store.acceptanceLookupNote }}</span>
      </p>

      <p v-else-if="store.submitStatus === 'duplicate'" class="blocked" role="status" data-im="submit-duplicate">
        <span class="blocked-text" data-im="submit-duplicate-text">已提交过：这次请求保留了原来的受理记录，没有再次执行</span>
      </p>

      <p v-else-if="refreshFailed" class="blocked" role="status" data-im="submit-refresh-failed">
        <span class="blocked-text" data-im="submit-refresh-reason">
          提交成功，页面刷新失败（{{ refreshErrorText }}）：这次提交已经成立、基准已经更新，
          页面上的板面与可见范围可能不是最新事实。
        </span>
        <button
          class="details"
          type="button"
          data-im="submit-refresh-retry"
          :disabled="refreshRetrying"
          @click="retryRefresh"
        >
          {{ refreshRetrying ? "重新读取中…" : "重试刷新" }}
        </button>
      </p>

      <p
        v-else-if="removalConflicts.length"
        class="blocked"
        role="status"
        data-im="board-removal-conflict"
      >
        <span class="blocked-text" data-im="board-removal-conflict-reason">
          本地删除的对象在服务器上被改过：请选择保持删除，还是恢复服务器版（两种选择都会保存一次）。
        </span>
        <span
          v-for="item in removalConflicts"
          :key="item.id"
          class="removal-row"
          data-im="board-removal-conflict-row"
        >
          <span class="mono">{{ item.id }}</span>
          <button
            class="details"
            type="button"
            data-im="board-removal-keep-deleted"
            :data-object-id="item.id"
            @click="resolveRemovalConflict(item.id, 'keep-deleted')"
          >
            保持删除
          </button>
          <button
            class="details"
            type="button"
            data-im="board-removal-restore-server"
            :data-object-id="item.id"
            @click="resolveRemovalConflict(item.id, 'restore-server')"
          >
            恢复服务器版
          </button>
        </span>
      </p>

      <p v-else-if="impactCheckErrorText" class="blocked" role="status" data-im="submit-blocked">
        <span class="blocked-text" data-im="submit-blocked-reason">{{ impactCheckErrorText }}</span>
        <button
          class="details"
          type="button"
          data-im="submit-recheck"
          :disabled="rechecking"
          @click="recheckImpact"
        >
          {{ rechecking ? "重新预判中…" : "重新预判并保存" }}
        </button>
      </p>
    </div>

    <div class="actions" data-im="submit-actions">
      <button
        class="submit"
        type="button"
        data-im="submit"
        :data-submit-state="store.submitStatus"
        :data-submit-feedback="feedback"
        :aria-label="submitAriaLabel"
        v-qio-tip="feedback === 'failed'
          ? '重试这次提交：沿用同一笔提交的内容与范围'
          : store.canSubmit ? '' : (store.submitBlockedReason || '没有可提交的有效改动')"
        :disabled="busy || (feedback !== 'failed' && feedback !== 'unknown' && !store.canSubmit)"
        @click="onSubmit"
      >
        {{ submitLabel }}
      </button>
    </div>
  </div>
</template>

<style scoped>
/*
  主栏排布完全交给 BoardToolbar 的 grid：这里 display: contents，
  四个子块各自声明 grid-area（契约区名：edit / history / stats / notes / actions）。
  旧版的 flex / 边框 / 内边距在 display: contents 下全部失效，因此删除，不保留死样式。
*/
.submit-cluster {
  display: contents;
}

/* 第一行右：上次提交简短状态 + 查看过程（低强调；主强调只留给主提交按钮） */
.sc-history {
  grid-area: history;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  min-width: 0;
}
.sc-chip {
  font: inherit;
  font-size: var(--fs-xs);
  line-height: var(--lh-tight);
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  padding: 2px var(--sp-2);
  max-width: 100%;
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
}
.sc-chip:hover { color: var(--text-strong); border-color: var(--border-strong); }
.sc-chip:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.sc-chip[aria-expanded="true"] {
  color: var(--text-strong);
  border-color: var(--border-strong);
  background: var(--bg-inset);
}

/*
  第二行左：本次可见统计 + 未提交改动数量。
  统计允许**受控换行**（长数字 / 窄栏都不竖排、不省略号截断）。
*/
.sc-stats {
  grid-area: stats;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  min-width: 0;
}
.sc-stat {
  min-width: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.sc-pill {
  min-width: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--text-secondary);
  background: var(--bg-inset);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  padding: 0 var(--sp-2);
  white-space: normal;
  overflow-wrap: anywhere;
}

/* 说明区：失败 / 未知 / 被挡 / 理解补充说明与阶段说明默认可见；永远整行独占 */
.sc-notes {
  grid-area: notes;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
  font-family: var(--sans);
}
.sc-notes > * { min-width: 0; }
.state-line { color: var(--text-muted); }

.line {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--text-muted);
}
/*
  理解过程（契约 §14.1 / §14.6）：常态一行统一状态 + 需要用户做事时的明确说明。
  颜色只做辅助：每个状态都有文字；说明不裁切（换行显示），完整文本同时给 title。
*/
.understanding {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
}
.u-line {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
  min-width: 0;
}
.u-label {
  flex: none;
  font-family: var(--mono);
  font-size: var(--fs-xs);
  color: var(--text-primary);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  padding: 0 var(--sp-1);
}
.u-label.tone-open { color: var(--link); border-color: var(--link); }
.u-label.tone-waiting { color: var(--warning); border-color: var(--warning); }
.u-label.tone-active { color: var(--accent); border-color: var(--accent); }
.u-label.tone-settled { color: var(--text-secondary); }
.u-label.tone-problem { color: var(--danger); border-color: var(--danger); }
.u-detail {
  min-width: 0;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.u-actions { display: flex; align-items: center; gap: var(--sp-1); flex-wrap: wrap; }
.u-note {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.u-note.err { color: var(--danger); }
/*
  待审批入口（任务书 §5.4）：整块展开在提交状态下方；列表高度有上限、超出时区内滚动 ——
  审批再多也不会把底部工具栏越撑越高（「常态工具栏高度有上限」那条口径仍然成立）。
*/
.approvals {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--sp-1) var(--sp-2);
  border-left: 2px solid var(--accent);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
}
.approvals-head {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--text-primary);
}
.approval-rows {
  /* 这一列是**独立列表**（每条自带批准 / 拒绝），允许自己有唯一一层纵向滚动：
     滚动条走统一策略（原生外观已全局移除），横向永不滚动；列表之外的内容不自开滚动层。 */
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: min(200px, 26vh);
  overflow-y: auto;
  overflow-x: clip;
  overscroll-behavior: contain;
}
.approval-row {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  min-width: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
}
.approval-name {
  flex: 1 1 8ch;
  min-width: 0;
  color: var(--text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.approval-demo {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--warning);
  border: 1px solid var(--warning);
  border-radius: var(--r-pill);
  padding: 0 var(--sp-1);
}
/* 审批行内的小按钮：只保留可点面积与可读性，不做装饰色（颜色一律走令牌） */
.mini {
  flex: none;
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--text-primary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  padding: 0 var(--sp-1);
  cursor: pointer;
}
.mini:hover:enabled { color: var(--text-strong); border-color: var(--border-strong); }
.mini.ghost { background: none; color: var(--link); }
.mini:disabled { opacity: 0.55; cursor: default; }
.mini:focus-visible { outline: 2px solid var(--link); outline-offset: 1px; }
.approvals-actions {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.approvals-actions .u-note { flex: 1 1 auto; }
/*
  失败区（契约 §11.6 / §11.8）：默认就给出「本次原因 + 保留情况」，各占一行、顺序固定。
  长原因允许换行（overflow-wrap），内容策略是**完整显示**、不自开滚动层 ——
  唯一一层滚动只由展开面板承担，所以既不会撑坏提交按钮，也不会藏住原因。
*/
.failure {
  flex: none;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: var(--sp-1) var(--sp-2);
  overflow-wrap: anywhere;
  border-left: 2px solid var(--danger);
  border-radius: var(--qio-ui-radius);
  background: var(--danger-soft);
  font-size: var(--fs-xs);
  line-height: 1.45;
}
/* 被挡住的那一条（影响预判未完成）：与失败区同宽、层级低一档，文字用正文色、按钮可点 */
.blocked {
  flex: none;
  min-width: 0;
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  margin: 0;
  padding: var(--sp-1) var(--sp-2);
  border-left: 2px solid var(--warning);
  border-radius: var(--qio-ui-radius);
  background: var(--warning-soft);
  font-size: var(--fs-xs);
  line-height: 1.45;
}
.blocked-text { color: var(--text-secondary); overflow-wrap: anywhere; }
/* F07：同一行里放对象 id 与两个明确选择，窄栏自动换行 */
.removal-row {
  display: inline-flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-1);
}
.removal-row .mono { font-family: var(--mono); font-size: var(--fs-xs); color: var(--text-muted); }
/* 失败原因这一行是**要读的内容**：颜色用正文色保证对比度（实测 --danger 铺在 --danger-soft 上
   只有 4.07:1，小字不达标），错误信号由左侧红边与「失败原因：」这个标签承担 */
.failure-reason { color: var(--text-primary); }
.failure-label { color: var(--danger); }
.failure-retention { color: var(--text-secondary); }
.line.retain { color: var(--warning); }
.line.err { color: var(--danger); }
/* 低强调提示（提升说明等）用可读的元数据色，不做装饰 */
.line.faint { color: var(--text-muted); }
/*
  P1：提升说明是**要读的内容**（用户的字到底去哪了），不做装饰、不用警告色抢注意力：
  它只报告一件已经发生的事实，需要用户行动的情况由失败区承担。
*/
.promoted { overflow-wrap: anywhere; }
/* 第二行右：主状态 + 范围（窄形态）+ 详情 + 提交（右对齐由 BoardToolbar 的栅格统一给） */
.actions {
  grid-area: actions;
  display: flex;
  align-items: center;
  flex: none;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: var(--sp-1) var(--sp-2);
}
/* 主状态行的语气：颜色只做辅助（文字本身已经说清状态） */
.state-line[data-state-tone="active"] { color: var(--accent); }
.state-line[data-state-tone="waiting"] { color: var(--warning); }
.state-line[data-state-tone="problem"] { color: var(--danger); }
/*
  窄形态的范围胶囊：图标 + 总数；完整对象清单在 aria-label / sr-only 里。
  它**不是**开合入口（同一屏不摆第二份），点击行为与普通文字一致。
*/
.sc-range-chip {
  display: inline-flex;
  align-items: center;
  gap: var(--sp-1);
  flex: none;
  height: 28px;
  padding: 0 var(--sp-2);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  font-size: var(--fs-xs);
  line-height: 1;
  color: var(--text-secondary);
  white-space: nowrap;
}
.sc-range-chip svg { width: 14px; height: 14px; flex: none; }
.details {
  font: inherit;
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  padding: 2px var(--sp-2);
  cursor: pointer;
}
.details:hover { color: var(--text-strong); border-color: var(--border-strong); }
.details:focus-visible { outline: 2px solid var(--link); outline-offset: 1px; }
/* 主提交按钮：整个功能栏唯一的强调色操作 */
.submit {
  font: inherit;
  font-size: var(--fs-base);
  color: var(--on-accent);
  background: var(--accent);
  border: none;
  border-radius: var(--qio-ui-radius);
  padding: var(--sp-2) var(--sp-5);
  cursor: pointer;
}
.submit:hover:not(:disabled) { background: var(--accent-hover); }
.submit:disabled { opacity: 0.55; cursor: default; }
.submit:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }

/*
  展开面板：绝对定位（包含块 = .board-toolbar），宽度 = 功能栏完整宽度，长在主栏上方。
  - 不参与主栏高度，也不横向挤压按钮（left/right: 0 独立于主栏栅格）；
  - 限高 + **唯一一层**纵向滚动；overflow-x: clip 保证永不出现横向滚动条；
  - 长文本自然换行（overflow-wrap: anywhere），不用省略号隐藏正文；
  - user-select: text：面板里的说明可以选中复制（舞台层全局是 none）。
*/
/*
 * #05：默认仍是「工具栏上方 + 视口比例限高」的 CSS 兜底（量不到真实几何时用）；
 * 一旦量到工具栏矩形，组件写入 inline style（left/width/bottom/max-height），
 * 底边固定 = 工具栏顶边 - gap，顶边不越过任务入口，内容再多只内部滚动。
 */
.sc-panels {
  position: absolute;
  left: 0;
  right: 0;
  bottom: calc(100% + var(--sp-2));
  z-index: 30;
  max-height: min(46vh, 420px);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
  padding: var(--sp-3);
  overflow-y: auto;
  overflow-x: clip;
  overscroll-behavior: contain;
  background: var(--bg-elevated);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  box-shadow: var(--shadow-2);
  font-family: var(--sans);
  user-select: text;
}
/*
  面板顶栏：唯一的「收起」按钮。sticky 在面板自己的唯一滚动层里，
  内容再长也不用滚回顶部才能关（Esc 仍走共用层级栈）。
*/
.sc-panel-bar {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  justify-content: flex-end;
  margin: calc(-1 * var(--sp-1)) 0 0;
  background: var(--bg-elevated);
}
.sc-panel {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  min-width: 0;
}
.sc-panel-head {
  margin: 0;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-strong);
}
.sc-panel-line {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.sc-panel-text {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.55;
  color: var(--text-secondary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.sc-panel-note {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: 1.45;
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
/* 「将发送」对象清单：与计数同一份推导；只排内容，不开第二层滚动 */
.sc-panel-subhead {
  margin: 0;
  font-size: var(--fs-sm);
  font-weight: 600;
  color: var(--text-strong);
}
.sc-send {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  min-width: 0;
}
.sc-send-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.sc-send-item {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  min-width: 0;
  font-size: var(--fs-xs);
  line-height: 1.5;
}
.sc-send-name {
  flex: 1 1 12ch;
  min-width: 0;
  color: var(--text-primary);
  overflow-wrap: anywhere;
}
.sc-send-detail {
  flex: 0 1 auto;
  min-width: 0;
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
.sc-process-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.sc-process-item {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: var(--sp-1) var(--sp-2);
  min-width: 0;
  font-size: var(--fs-xs);
  line-height: 1.5;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.sc-process-label {
  flex: none;
  font-family: var(--mono);
  color: var(--text-primary);
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  padding: 0 var(--sp-1);
}
.sc-process-text { min-width: 0; overflow-wrap: anywhere; }

/* 展开 / 收起的过渡克制（低频、短时长）；reduced-motion 由动效令牌统一归零 */
.sc-fade-enter-active,
.sc-fade-leave-active { transition: opacity var(--dur-menu) var(--ease-1); }
.sc-fade-enter-from,
.sc-fade-leave-to { opacity: 0; }
/* 退出动画期间不拦截点击（面板下方的按钮仍可点）；点击目标也不会是「已经关掉」的面板 */
.sc-fade-leave-active { pointer-events: none; }

/*
  视口兜底（老窗口尺寸下的小屏）：只压内边距与间距，**不缩字号、不隐藏任何说明**。
  真正的窄档重排由 BoardToolbar 按功能栏实际可用宽度写 data-tb-band + 栅格完成。
*/
@media (max-width: 900px) {
  .actions { gap: var(--sp-1); }
  .submit { padding: var(--sp-1) var(--sp-4); }
}
@media (max-width: 620px) {
  .actions { gap: var(--sp-1); }
  .submit { padding: 1px var(--sp-2); }
  .details { padding: 1px var(--sp-2); }
}
</style>
