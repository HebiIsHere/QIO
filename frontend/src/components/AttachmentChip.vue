<script setup lang="ts">
import { vQioTip } from "../composables/useQioTip";
/**
 * 附件 chip：一个附件 = 一条事实。
 *
 * 显示什么由 state 决定（准备中 / 已保存副本 / 引用本地文件 / 失败 / 不在原位 / 内容有变化），
 * **动作由服务端 payload.actions 决定**（契约 §1.4）：不许出现走不通的按钮 ——
 *   * retry    → 「重试」（有真实原路径，重新读它做副本）
 *   * relocate → 「重新定位」（引用型附件的唯一依据）
 *   * reupload → 「重新上传」+ 明说「QIO 无法从原地址恢复」（浏览器字节上传）
 *   * actions 为空 → 一个动作按钮都不出（「打开 / 移除」另算，见下）
 * 缺字段（老后端）才退回既有状态逻辑（见 attachmentActions）。
 * 引用型（> 100MB）明确写「引用本地文件」，悬停给出「历史保留的是位置，不保证内容仍然存在」。
 *
 * v4 视觉：单胶囊 + 文件图标 + 「眼睛 / ⋯」图标动作；破坏性/恢复类动作保留文字并收进 ⋯ 菜单。
 */
import { computed } from "vue";
import {
  REFERENCE_CAVEAT,
  attachmentActions,
  humanSize,
  isSendable,
  stateText,
  type AttachmentRef,
} from "../services/attachments";
import {
  MEDIA_KIND_LABELS,
  attachmentMediaPreparationOf,
  attachmentPreviewAvailabilityOf,
  mediaFactsOf,
  mediaKindOfAttachment,
  type AttachmentMediaPreparationFacts,
  type MediaFactInput,
} from "./mediaFacts";

const props = defineProps<{
  attachment: AttachmentRef;
  busy?: boolean;
  /**
   * **当前上下文有没有「在右侧只读预览」的入口**（消息区在预览桥接线后传 true；
   * 输入区没有这个入口，不传）。
   *
   * 它只代表入口，不代表这个附件真的能预览：最终判据是可读状态 + 格式能力 + 入口，
   * 三者合起来由 attachmentPreviewAvailabilityOf 统一裁决。
   */
  previewable?: boolean;
  /**
   * 这个 chip 在哪："draft"（输入区待发，默认）只陈述已经知道的准备 / 预览与不可用能力；
   * "message"（已经在这条消息上的附件）只陈述真实回执，不猜交付。
   */
  context?: "draft" | "message";
  /** 发出后后端回执的媒体读取事实（MessageItem 按**附件真实 ID**关联后传入） */
  mediaFacts?: readonly MediaFactInput[];
  /** 是否已随本轮发送（true/false；缺省 = 还不知道，不宣称） */
  sentWithTurn?: boolean | null;
}>();
const emit = defineEmits<{
  (e: "remove", id: string): void;
  (e: "retry", id: string): void;
  (e: "open", id: string): void;
  (e: "relocate", id: string): void;
  (e: "reupload", id: string): void;
  (e: "preview", id: string): void;
}>();

/** 可用动作：服务端说了算（空数组 = 没有动作）；缺字段才按状态兜底。 */
const actions = computed(() => attachmentActions(props.attachment));
function has(action: "retry" | "relocate" | "reupload"): boolean {
  return actions.value.includes(action);
}
/** 能打开：就绪或内容有变化（都读得到）。准备中/失败/丢失不给「打开」这个假入口。 */
const openable = computed(() => props.attachment.state === "ready" || props.attachment.state === "changed");

const title = computed(() => {
  const parts = [props.attachment.name, humanSize(props.attachment.sizeBytes)];
  if (props.attachment.kind === "reference") parts.push(REFERENCE_CAVEAT);
  if (props.attachment.error) parts.push(props.attachment.error);
  return parts.join("\n");
});

// -- 逐文件读取事实：草稿说「已经知道的」，消息说「真实回执」 --------------

const isDraft = computed(() => (props.context ?? "draft") === "draft");
/** 媒体类型：后端 media_kind 优先，缺字段才按扩展名（非媒体 = null，不出媒体事实） */
const mediaKind = computed(() => mediaKindOfAttachment(props.attachment));

/** 草稿：准备 / 预览 / 已知限制（不承诺交付） */
const preparation = computed<AttachmentMediaPreparationFacts | null>(() =>
  isDraft.value
    ? attachmentMediaPreparationOf(props.attachment, {
        sendable: isSendable(props.attachment),
        previewEntryAvailable: props.previewable === true,
      })
    : null,
);

/** 消息：按附件真实 ID 关联到的读取事实（可以多条；每一条都照原样呈现） */
const receiptFacts = computed(() =>
  (props.mediaFacts ?? []).map((raw) => ({ raw, fact: mediaFactsOf(raw) })),
);
/**
 * 此刻**实际**能不能预览：可读状态（ready / changed）+ 格式能力 + 当前上下文入口。
 * 摘要、详情、预览按钮都只用这一个事实，不各写一套。
 */
const previewAvailability = computed(() =>
  attachmentPreviewAvailabilityOf(props.attachment, {
    entryAvailable: props.previewable === true,
  }),
);
const canPreviewLocally = computed(() => previewAvailability.value.available);
const sentText = computed(() =>
  props.sentWithTurn === true
    ? "已随本轮发送"
    : props.sentWithTurn === false
      ? "未随本轮发送"
      : "",
);

/** 文件名旁的短状态：草稿是准备事实；消息是真实回执（含是否随本轮发送） */
const briefText = computed(() => {
  if (receiptFacts.value.length) {
    const labels = receiptFacts.value.map((entry) => entry.fact.label);
    return [sentText.value, ...labels].filter(Boolean).join(" · ");
  }
  if (isDraft.value) return preparation.value?.brief ?? "";
  if (!mediaKind.value) return "";
  return [sentText.value, MEDIA_KIND_LABELS[mediaKind.value], "这一轮没有媒体读取事实"]
    .filter(Boolean)
    .join(" · ");
});

/** 展开后的原有事实与原因：一行一条，不堆成一段 */
const detailLines = computed<string[]>(() => {
  const lines: string[] = [];
  if (isDraft.value) {
    const prep = preparation.value;
    if (!prep) return lines;
    lines.push(
      canPreviewLocally.value
        ? "本地预览：可用（只代表能在 QIO 里看，不代表模型收到）"
        : "本地预览：不可用 · " + previewAvailability.value.reason,
    );
    lines.push(...prep.limits);
    lines.push("交付：还没有交付事实——发送后按本轮真实回执说明");
    return lines;
  }
  if (props.sentWithTurn === true) {
    lines.push("随本轮发送：已随本轮发送（后端受理回执确认了这次绑定）");
  } else if (props.sentWithTurn === false) {
    lines.push("随本轮发送：未随本轮发送");
  }
  lines.push(
    canPreviewLocally.value
      ? "本地预览：可用（与模型是否收到内容无关）"
      : "本地预览：不可用 · " + previewAvailability.value.reason,
  );
  if (!receiptFacts.value.length && mediaKind.value) {
    lines.push("这一轮没有留下媒体读取事实（可能只加载了元数据），不据此推断是否交付");
  }
  return lines;
});

const hasFacts = computed(() => Boolean(briefText.value) || detailLines.value.length > 0);
const factsSummary = computed(() => (isDraft.value ? "会怎么读" : "读取事实"));

function formatFactTime(iso: string | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (value: number) => String(value).padStart(2, "0");
  return pad(date.getHours()) + ":" + pad(date.getMinutes()) + ":" + pad(date.getSeconds());
}
</script>

<template>
  <span
    class="chip"
    data-qio-fit
    :class="['s-' + attachment.state, 'k-' + attachment.kind]"
    v-qio-tip="title"
  >
    <!-- 文件类型的第一眼识别：一个轻量的圆形文件符号，不抢文件名 -->
    <span class="file-glyph" aria-hidden="true">
      <svg viewBox="0 0 24 24">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <path d="M14 2v6h6" />
        <path d="M8 13h8M8 17h6" />
      </svg>
    </span>

    <span class="chip-body">
      <span class="name">{{ attachment.name }}</span>
      <span class="meta">
        <span class="size mono">{{ humanSize(attachment.sizeBytes) }}</span>
        <span class="dot" aria-hidden="true">·</span>
        <span class="state">{{ stateText(attachment) }}</span>
      </span>
      <!--
        逐文件读取事实（把输入区泛化的「QIO 会怎么读图片 / 音频 / 视频」挪到这里）：
        草稿只陈述已经知道的准备 / 预览与不可用能力；消息只陈述真实回执。
        短状态放在文件名旁；展开后是原有事实与原因。
      -->
      <template v-if="hasFacts">
        <span
          class="media-brief"
          :data-kind="mediaKind ?? ''"
          :data-preview="canPreviewLocally ? 'true' : 'false'"
          :data-delivered="receiptFacts.some((entry) => entry.fact.read) ? 'true' : 'false'"
          data-test="attach-media-brief"
        >{{ briefText }}</span>
        <details class="fact-more" data-test="attach-fact-more">
          <summary class="fact-summary" data-test="attach-fact-summary">{{ factsSummary }}</summary>
          <span class="fact-body" data-test="attach-fact-details">
            <span
              v-for="line in detailLines"
              :key="line"
              class="fact-line"
              data-test="attach-fact-line"
            >{{ line }}</span>
            <!-- 真实回执：沿用消息区既有的 media-fact 事实口径（按附件真实 ID 关联） -->
            <span
              v-for="entry in receiptFacts"
              :key="entry.raw.id || entry.raw.label || entry.fact.source"
              class="media-fact"
              data-test="media-fact"
              :data-source="entry.fact.source"
              :data-read="entry.fact.read ? 'true' : 'false'"
            >
              <span class="media-fact-head">
                <span class="media-fact-name" data-test="media-fact-name">{{ attachment.name }}</span>
                <span class="media-fact-state" data-test="media-fact-label">{{ entry.fact.label }}</span>
                <span v-if="entry.raw.at" class="media-fact-at mono" data-test="media-fact-at">{{ formatFactTime(entry.raw.at) }}</span>
              </span>
              <span class="media-fact-detail" data-test="media-fact-detail">{{ entry.fact.detail }}</span>
              <span
                v-if="entry.fact.transcript"
                class="media-fact-transcript"
                data-test="media-fact-transcript"
              >{{ entry.fact.transcript }}</span>
            </span>
          </span>
        </details>
      </template>
      <!-- 失败原因必须**用户可见**（契约 §1.4）：不能只留在服务端日志里 -->
      <span
        v-if="attachment.error"
        class="err"
        data-test="attach-error"
        v-qio-tip="attachment.error"
      >
        {{ attachment.error }}
      </span>
      <span v-if="has('reupload')" class="no-recovery" data-test="attach-no-recovery-note">
        QIO 无法从原地址恢复
      </span>
    </span>

    <span class="chip-actions">
      <!-- 主操作：在右侧只读预览（只有真的读得到、格式支持且当前上下文有入口才出现） -->
      <button
        v-if="canPreviewLocally"
        class="act preview-open"
        type="button"
        data-test="attach-preview"
        :disabled="busy"
        :aria-label="'在右侧预览附件 ' + attachment.name"
        v-qio-tip="'在右侧只读预览（不改源文件）'"
        @click="emit('preview', attachment.id)"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z" />
          <circle cx="12" cy="12" r="3" />
        </svg>
      </button>

      <!-- 次操作收进 ⋯：打开副本 / 重新定位 / 重试 / 重新上传 / 移除 -->
      <details class="more">
        <summary
          class="more-btn"
          :aria-label="'更多附件操作：' + attachment.name"
          v-qio-tip="'更多附件操作（打开副本 / 重新定位 / 重试 / 移除）'"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="5" cy="12" r="1.6" />
            <circle cx="12" cy="12" r="1.6" />
            <circle cx="19" cy="12" r="1.6" />
          </svg>
        </summary>
        <div class="more-menu">
          <button
            v-if="openable"
            class="act open"
            type="button"
            :disabled="busy"
            :aria-label="'打开附件 ' + attachment.name"
            v-qio-tip="'打开 ' + attachment.name"
            @click="emit('open', attachment.id)"
          >
            打开副本
          </button>
          <button
            v-if="has('relocate')"
            class="act locate"
            type="button"
            :disabled="busy"
            :aria-label="'重新定位附件 ' + attachment.name"
            v-qio-tip="'文件被移动或改名了？重新指定它的位置'"
            @click="emit('relocate', attachment.id)"
          >
            重新定位
          </button>
          <button
            v-if="has('retry')"
            class="act retry"
            type="button"
            :disabled="busy"
            :aria-label="'重试附件 ' + attachment.name"
            @click="emit('retry', attachment.id)"
          >
            重试
          </button>
          <button
            v-if="has('reupload')"
            class="act reupload"
            type="button"
            :disabled="busy"
            :aria-label="'重新上传附件 ' + attachment.name + '（QIO 无法从原地址恢复）'"
            v-qio-tip="'QIO 无法从原地址恢复：请重新选择这个文件'"
            @click="emit('reupload', attachment.id)"
          >
            重新上传
          </button>
          <button
            class="act remove"
            type="button"
            :aria-label="'移除附件 ' + attachment.name"
            @click="emit('remove', attachment.id)"
          >
            移除附件
          </button>
        </div>
      </details>
    </span>
  </span>
</template>

<style scoped>
/* 单胶囊：文件符号 → 文件名（主）→ 大小/状态（次）→ 图标动作（末） */
.chip {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  max-width: 100%;
  padding: 4px 5px 4px 5px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  background: var(--bg-surface);
  font-family: var(--sans);
  font-size: var(--fs-xs);
  color: var(--text-secondary);
  position: relative;
  transition: border-color var(--dur-fast) var(--ease-1), color var(--dur-fast) var(--ease-1);
}
.chip:hover {
  border-color: var(--border-strong);
  color: var(--text-primary);
}
.file-glyph {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: var(--accent-soft);
  color: var(--link);
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
}
.file-glyph svg {
  width: 15px;
  height: 15px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.chip-body {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 1px;
  min-width: 0;
  padding-right: 1px;
}
.name {
  min-width: 0;
  max-width: min(320px, 52vw);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
  line-height: 1.35;
  color: var(--text-primary);
}
.meta {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  white-space: nowrap;
  font-size: 10.5px;
  line-height: 1.35;
  color: var(--text-muted);
}
.meta .dot {
  color: var(--text-faint);
}
.state {
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
}
/* 准备中：不假装完成，用最轻的一档提示 */
.s-prepared {
  border-style: dashed;
}
.s-prepared .state {
  color: var(--text-secondary);
}
/* 就绪：把保存方式说清楚（已保存副本 / 引用本地文件） */
.s-ready .state {
  color: var(--text-secondary);
}
/* 失败 / 不在原位：必须显眼，但仍可重试 */
.s-failed,
.s-missing {
  border-color: var(--danger);
}
.s-failed .state,
.s-missing .state {
  color: var(--danger);
}
/* 内容有变化：不是失败，但不能当成就绪 */
.s-changed {
  border-color: var(--warning);
}
.s-changed .state {
  color: var(--warning);
}
/* 失败/丢失原因：完整换行显示（不只是日志），完整原文仍在 title 里 */
.err {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
  color: var(--danger);
  font-size: 10.5px;
  line-height: 1.5;
}
/* 「QIO 无法从原地址恢复」：一句实话，别让用户以为点什么都能找回来 */
.no-recovery {
  font-size: 10px;
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
/* 逐文件读取事实：短状态挨着文件名；展开后是原有事实与原因 */
.media-brief {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
  font-size: 10px;
  line-height: 1.5;
  color: var(--text-muted);
}
.fact-more {
  min-width: 0;
  max-width: 100%;
  font-size: 10px;
}
.fact-summary {
  list-style: none;
  cursor: pointer;
  font-size: 10px;
  line-height: 1.5;
  color: var(--link);
}
.fact-summary::-webkit-details-marker {
  display: none;
}
.fact-summary::after {
  content: " ▸";
  font-size: 9px;
}
.fact-more[open] .fact-summary::after {
  content: " ▾";
}
.fact-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 2px;
  color: var(--text-muted);
}
.fact-line {
  overflow-wrap: anywhere;
}
.fact-body .media-fact {
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin: 2px 0;
  color: var(--text-secondary);
}
.media-fact-head {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  align-items: baseline;
}
.media-fact-name {
  color: var(--text-primary);
}
.media-fact-state {
  color: var(--text-secondary);
}
.media-fact-detail,
.media-fact-transcript {
  overflow-wrap: anywhere;
}
.media-fact-transcript {
  white-space: pre-wrap;
  color: var(--text-secondary);
}
.chip-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: none;
  margin-left: 1px;
  position: relative;
}
.act {
  border: 0;
  background: none;
  padding: 7px 9px;
  font: inherit;
  font-size: 11.5px;
  line-height: 1.4;
  color: var(--text-secondary);
  cursor: pointer;
  text-align: left;
  border-radius: var(--qio-ui-radius);
}
.act:disabled {
  color: var(--text-muted);
  cursor: default;
}
/* 眼睛：图标按钮，主操作用 */
.preview-open {
  width: 28px;
  height: 28px;
  padding: 0;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--text-muted);
  flex: none;
}
.preview-open:hover:not(:disabled) {
  background: var(--layer-hover);
  color: var(--accent);
}
.preview-open svg {
  width: 15px;
  height: 15px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}
/* ⋯ 菜单 */
.more {
  position: relative;
  display: inline-flex;
}
.more-btn {
  list-style: none;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--text-muted);
  cursor: pointer;
}
.more-btn::-webkit-details-marker {
  display: none;
}
.more-btn:hover,
.more[open] .more-btn {
  background: var(--layer-hover);
  color: var(--text-strong);
}
.more-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.more-btn svg {
  width: 15px;
  height: 15px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
}
.more-menu {
  position: absolute;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 40;
  min-width: 142px;
  padding: 4px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.more-menu .act {
  width: 100%;
  padding: 7px 9px;
  font-size: 11.5px;
  color: var(--text-secondary);
}
.more-menu .act:hover:not(:disabled) {
  background: var(--layer-hover);
  color: var(--text-strong);
  text-decoration: none;
}
.more-menu .act.remove {
  color: var(--danger);
}
.more-menu .act.remove:hover:not(:disabled) {
  color: var(--danger);
}
</style>
