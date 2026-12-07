<script setup lang="ts">
/**
 * 卡片引用侧栏（R29 契约 §3.3 / 任务 §4）。
 *
 * 它是什么：一条消息引用了某张卡片的**当时版本**（归档），点引用胶囊后在这里只读地看那一次引用。
 *
 * 硬边界：
 * - **复用现有阅读器，不写第二套**：文字 / 代码 / Markdown 用对话预览同一个
 *   \`PreviewTextPane\`，图片用同一个 \`PreviewImageViewer\`，PDF / Office 文件用同一个
 *   \`PreviewReader\`（运行时由本面板按 refId 读好、经 \`conversationPreview\` 的
 *   「非布局临时标签」挂进去，绝不写进对话布局的 previewTabs）；
 * - 默认就是**当时版本**（refId 指向的归档），卡片现在更新到第几版只作为一句事实说明，
 *   不自动换成当前版、不伪造「最新」；
 * - 状态只有四种：loading / readable / retryable / cleaned。cleaned 只显示历史标题，
 *   预览与下载都禁用；retryable 必须给出重试；临时读不到时**不谎报已清理**；
 * - 打开方式（桌面右侧覆盖 / 管理区里深入一层）由宿主决定；覆盖打开时**不改变布局**，
 *   不平移、不缩放画布；窄窗整幅可滚动，关闭入口始终可见；
 * - 面板**不带切题按钮**，也不发起任何话题导航（切题只走现有审批与锚点导航）；
 * - 「更多」里只有改绑与移除：移除走真实的 \`detachCardReference\`（只解绑这一条）；
 *   改绑按需读取这张卡的历史版本（卡名 / 版号 / 可用性），成功后用**服务端回执**更新
 *   当前引用与消息标签，失败保留原展示并给出可读原因与重试。cleaned 版本如实禁用；
 * - 改绑只动当前消息的这一条关联：原消息文本、板面卡片、其它消息引用都不动。
 */
import { computed, getCurrentInstance, onBeforeUnmount, onMounted, ref } from "vue";
import { vQioTip } from "../../composables/useQioTip";
import { useEscapeLayer } from "../../composables/useEscapeLayer";
import { vQioScrollbar } from "../../composables/useQioScrollbars";
import PreviewTextPane from "../conversation/preview/PreviewTextPane.vue";
import PreviewImageViewer from "../conversation/preview/PreviewImageViewer.vue";
import PreviewReader from "../conversation/preview/PreviewReader.vue";
import { PREVIEW_KIND_LABEL, previewKindForName, supportsZoom, zoomStep } from "../../conversation/preview";
import type { PreviewKind, PreviewTabState } from "../../conversation/previewTypes";
import { useConversationPreviewStore } from "../../stores/conversationPreview";
import { downloadAttachment, fetchAttachmentPreview, type AttachmentRef } from "../../services/attachments";
import {
  cardReferenceChipLabel,
  detachCardReference,
  fetchCardArchives,
  fetchCardReferenceDetail,
  rebindCardReference,
  type CardArchiveOption,
  type CardReferenceDetail,
  type CardReferenceSummary,
} from "../../services/cardReferences";

const props = withDefaults(
  defineProps<{
    /** 要打开的引用（真实的 ref_id） */
    refId: string;
    /** 消息上已有的轻量摘要：先显示标题 / 版本，避免打开瞬间只有空白 */
    summary?: CardReferenceSummary | null;
    /** overlay = 桌面右侧覆盖（不平移画布）；inline = 管理区里深入一层 */
    variant?: "overlay" | "inline";
    /** 关闭后把焦点还给它；不传时用挂载那一刻的 activeElement（= 触发胶囊） */
    returnFocus?: HTMLElement | null;
  }>(),
  { summary: null, variant: "overlay", returnFocus: null },
);

const emit = defineEmits<{
  (e: "close"): void;
  (e: "detached", payload: { refId: string }): void;
  /** 改绑成功：宿主据此用服务端回执更新当前消息的引用标签。 */
  (
    e: "rebound",
    payload: {
      refId: string;
      previousArchiveId: string;
      reference: CardReferenceSummary;
    },
  ): void;
}>();

const previewStore = useConversationPreviewStore();

const loading = ref(true);
const loadError = ref("");
const detail = ref<CardReferenceDetail | null>(null);
let loadSeq = 0;

const title = computed(
  () => detail.value?.title || props.summary?.title || "未命名卡片",
);
const version = computed(() => detail.value?.version || props.summary?.version || 0);
const chipLabel = computed(() =>
  cardReferenceChipLabel({ title: title.value, version: version.value }),
);

/**
 * 四态。\`availability\` 是服务端的事实：readable 可读、retryable 临时读不到（可重试）、
 * cleaned 已清理（只剩标题）。请求本身失败时也是 retryable —— 不能因为一次网络失败
 * 就把一份还在的副本说成「已清理」。
 */
const state = computed<"loading" | "readable" | "retryable" | "cleaned">(() => {
  if (loading.value) return "loading";
  if (loadError.value) return "retryable";
  const current = detail.value;
  if (!current) return "retryable";
  if (current.availability === "cleaned") return "cleaned";
  if (current.availability === "retryable") return "retryable";
  return "readable";
});

const file = computed(() => detail.value?.file ?? null);
const currentVersion = computed(() => detail.value?.currentVersion ?? null);
/** 卡片已改版：只说事实（现在第 M 版），不换内容 */
const newerVersionNote = computed(() => {
  const now = currentVersion.value;
  const shown = version.value;
  return now && shown && now > shown ? "卡片现在是第 " + now + " 版；这里显示第 " + shown + " 版（当时引用）。" : "";
});

const kindLabel = computed(() => {
  const kind = detail.value?.kind || props.summary?.kind || "";
  if (kind === "text") return "文字卡片";
  if (kind === "code") return "代码卡片";
  if (kind === "file") return "文件卡片";
  if (kind === "url") return "链接卡片";
  if (kind === "reply") return "回复卡片";
  return PREVIEW_KIND_LABEL[previewKind.value] ?? "卡片";
});

const previewKind = computed<PreviewKind>(() => {
  const current = detail.value;
  if (!current) return "text";
  if (current.file.name) return previewKindForName(current.file.name);
  if (current.kind === "code") return "code";
  if (current.kind === "file") return "unsupported";
  return "text";
});

/** 文字 / 代码 / Markdown：直接出正文（复用预览阅读面，不塞进 Markdown 正文）。 */
const textContent = computed(() => detail.value?.content ?? "");
const textLines = computed(() => textContent.value.split("\n"));
const textMode = computed<"code" | "markdown">(() => (previewKind.value === "markdown" ? "markdown" : "code"));
const languageLabel = computed(() => {
  const language = String(detail.value?.meta?.language ?? "").trim();
  return language || "纯文本";
});

/** 图片：可放大（缩放步进与预览栏同一个函数）。 */
const imageZoom = ref(1);
function zoomBy(direction: 1 | -1): void {
  imageZoom.value = zoomStep(imageZoom.value, direction);
}
function resetZoom(): void {
  imageZoom.value = 1;
}
const imageZoomPercent = computed(() => Math.round(imageZoom.value * 100) + "%");

/* ── 文件：展开阅读 / 下载历史副本 ─────────────────────────────────────── */

const fileOpen = ref(false);
const fileLoading = ref(false);
const fileError = ref("");
const readerTabId = ref("");

const readerTab = computed<PreviewTabState | null>(() => {
  const current = detail.value;
  const tabId = readerTabId.value;
  if (!current || !tabId || !current.file.attachmentId) return null;
  return {
    id: tabId,
    target: {
      id: tabId,
      kind: previewKind.value,
      title: title.value,
      source: "attachment",
      attachmentId: current.file.attachmentId,
      version: String(current.version || ""),
    },
    position: {},
  };
});

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * 展开阅读：按归档的托管副本附件读取同一个预览信封，再交给同一个 PreviewReader。
 * 读不出来只说明这一次读取失败（可重试），不是「历史副本已清理」。
 */
async function toggleFileReader(): Promise<void> {
  if (fileOpen.value) {
    fileOpen.value = false;
    return;
  }
  const current = detail.value;
  const attachmentId = current?.file.attachmentId || "";
  if (!attachmentId) {
    fileError.value = "这条引用没有可展开阅读的托管副本（可以下载历史副本）";
    return;
  }
  fileLoading.value = true;
  fileError.value = "";
  try {
    const envelope = await fetchAttachmentPreview(attachmentId);
    if (!envelope || envelope.status !== "ready") {
      fileError.value =
        "这份历史副本暂时读不出来：" + (envelope?.reason || "原因未说明") + "（可以重试）";
      return;
    }
    const tabId = "cardref:" + props.refId;
    readerTabId.value = tabId;
    previewStore.applySeededRuntime(tabId, {
      phase: "ready",
      envelope,
      problem: null,
      version: String(envelope.version || current?.version || ""),
      notice: "",
      updateError: "",
      updateFailures: 0,
      loadedAt: Date.now(),
    });
    fileOpen.value = true;
  } catch (error) {
    fileError.value = "读取这份历史副本失败：" + messageOf(error) + "（可以重试）";
  } finally {
    fileLoading.value = false;
  }
}

const downloadNote = ref("");
const downloading = ref(false);

/** 下载历史副本：有托管附件 id 就走既有附件下载链路（同一个鉴权与落盘路径）。 */
async function downloadCopy(): Promise<void> {
  if (state.value !== "readable" || downloading.value) return;
  const current = detail.value;
  if (!current) return;
  if (!current.file.attachmentId) {
    downloadNote.value = "这条引用只有后端提供的下载地址，请用地址下载";
    return;
  }
  downloading.value = true;
  downloadNote.value = "";
  try {
    const ref = {
      id: current.file.attachmentId,
      name: current.file.name || title.value || "历史副本",
    } as AttachmentRef;
    const result = await downloadAttachment(ref);
    downloadNote.value = result.note;
  } catch (error) {
    downloadNote.value = "下载失败：" + messageOf(error);
  } finally {
    downloading.value = false;
  }
}

/* ── 加载 ─────────────────────────────────────────────────────────────── */

async function load(): Promise<void> {
  const mine = ++loadSeq;
  loading.value = true;
  loadError.value = "";
  try {
    const next = await fetchCardReferenceDetail(props.refId);
    if (mine !== loadSeq) return;
    detail.value = next;
  } catch (error) {
    if (mine !== loadSeq) return;
    detail.value = null;
    loadError.value = "读取这次引用失败：" + messageOf(error);
  } finally {
    if (mine === loadSeq) loading.value = false;
  }
}

/* ── 更多：改绑 / 移除 ─────────────────────────────────────────────────── */

const moreOpen = ref(false);
const detaching = ref(false);
const actionError = ref("");

async function detach(): Promise<void> {
  if (detaching.value) return;
  moreOpen.value = false;
  actionError.value = "";
  detaching.value = true;
  try {
    await detachCardReference(props.refId);
    // 只上报事实：关闭与「返回哪一层」由宿主决定（覆盖面板 / 管理区各有一条路径）。
    emit("detached", { refId: props.refId });
  } catch (error) {
    actionError.value = "移除这条引用失败：" + messageOf(error);
  } finally {
    detaching.value = false;
  }
}

/* ── 改绑：按需读取这张卡的历史版本 ───────────────────────────────────── */

const actionNote = ref("");
const rebindOpen = ref(false);
const archives = ref<CardArchiveOption[]>([]);
const archivesLoading = ref(false);
const archivesError = ref("");
const rebindingId = ref("");
let archivesSeq = 0;

function closeRebind(): void {
  rebindOpen.value = false;
  archivesError.value = "";
}

async function openRebind(): Promise<void> {
  moreOpen.value = false;
  actionError.value = "";
  actionNote.value = "";
  rebindOpen.value = true;
  await loadArchives();
}

/** 只读列表：卡名 / 版号 / 可用状态；失败可重试，不清空原详情。 */
async function loadArchives(): Promise<void> {
  const mine = ++archivesSeq;
  const current = detail.value;
  if (!current) {
    archives.value = [];
    archivesLoading.value = false;
    archivesError.value = "引用详情还没读出来，稍后再试";
    return;
  }
  archivesLoading.value = true;
  archivesError.value = "";
  try {
    const list = await fetchCardArchives(current.boardId, current.cardId, current.topicId);
    if (mine !== archivesSeq) return;
    archives.value = list.archives;
  } catch (error) {
    if (mine !== archivesSeq) return;
    archives.value = [];
    archivesError.value = "读取可改绑版本失败：" + messageOf(error);
  } finally {
    if (mine === archivesSeq) archivesLoading.value = false;
  }
}

function archiveStateLabel(option: CardArchiveOption): string {
  if (option.availability === "cleaned") return "已清理";
  if (option.availability === "retryable") return "待重试";
  return "可读";
}

function archiveOptionLabel(option: CardArchiveOption): string {
  const name = option.title || title.value || "未命名卡片";
  return cardReferenceChipLabel({ title: name, version: option.version });
}

function isCurrentArchive(option: CardArchiveOption): boolean {
  return Boolean(detail.value && option.archiveId === detail.value.archiveId);
}

/**
 * 改绑这一条。成功后用服务端回执更新详情并上报 rebound；失败保留原展示，
 * 可以点同一项重试（不关闭列表、不先改本地状态）。
 */
async function rebindTo(option: CardArchiveOption): Promise<void> {
  if (rebindingId.value || !option?.archiveId) return;
  if (!option.selectable || option.availability === "cleaned") return;
  if (isCurrentArchive(option)) return;
  rebindingId.value = option.archiveId;
  actionError.value = "";
  actionNote.value = "";
  try {
    const result = await rebindCardReference(props.refId, option.archiveId);
    if (result.deduped && !result.changed) {
      // 同一条消息已有目标版本：不重复添加，原引用不动，按服务端事实重读详情。
      rebindOpen.value = false;
      actionNote.value = "这条消息已经引用了这个版本，没有重复添加。";
      await load();
      return;
    }
    if (result.detail) detail.value = result.detail;
    else await load();
    rebindOpen.value = false;
    actionNote.value = result.changed
      ? "已改绑到" + archiveOptionLabel(option) + "。"
      : "这条引用已经指向该版本。";
    if (result.changed && result.reference) {
      emit("rebound", {
        refId: props.refId,
        previousArchiveId: result.previousArchiveId,
        reference: result.reference,
      });
    }
  } catch (error) {
    // 失败保留原展示与当前详情；可点同一项重试。
    actionError.value =
      "改绑没有成功：" + messageOf(error) + "（原引用保持不变，可以重试）";
  } finally {
    rebindingId.value = "";
  }
}

/* ── 关闭与焦点返回 ───────────────────────────────────────────────────── */

/** 打开时记住触发元素（引用胶囊）：关闭后焦点必须回到它，而不是掉到 body 上。 */
const triggerEl = ref<HTMLElement | null>(null);

function restoreFocus(): void {
  const element = triggerEl.value;
  triggerEl.value = null;
  if (!element || typeof element.focus !== "function") return;
  if (typeof element.isConnected === "boolean" && !element.isConnected) return;
  element.focus({ preventScroll: true });
}

function close(): void {
  restoreFocus();
  emit("close");
}

const instanceId = getCurrentInstance()?.uid ?? 0;
/**
 * 覆盖态自己收 Esc。管理区里的 inline 版由管理区的 Esc 分层处理（不在这里抢）。
 */
useEscapeLayer({
  id: "card-reference-panel-" + instanceId,
  active: () => props.variant === "overlay",
  onEscape: () => {
    if (props.variant !== "overlay") return false;
    close();
    return true;
  },
});

onMounted(() => {
  if (props.returnFocus) {
    triggerEl.value = props.returnFocus;
  } else if (typeof document !== "undefined" && document.activeElement instanceof HTMLElement) {
    triggerEl.value = document.activeElement;
  }
  void load();
});

onBeforeUnmount(() => {
  restoreFocus();
  if (readerTabId.value) previewStore.releaseSeededRuntime(readerTabId.value);
  readerTabId.value = "";
});

function formatSize(bytes: number | null): string {
  if (!bytes || bytes <= 0) return "大小未知";
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}
</script>

<template>
  <aside
    class="card-ref-panel"
    :class="variant"
    :data-variant="variant"
    :data-state="state"
    :data-ref-id="refId"
    aria-label="卡片引用"
    role="region"
  >
    <header class="crp-head">
      <div class="crp-head-main">
        <div class="crp-title-row">
          <span class="crp-title serif" data-crp-title>{{ title }}</span>
          <span v-if="version" class="crp-version mono" data-crp-version>第 {{ version }} 版</span>
        </div>
        <p class="crp-sub mono">
          <span>{{ kindLabel }}</span>
          <span v-if="detail?.archivedAt"> · 归档于 {{ detail.archivedAt }}</span>
          <span> · 当时版本（只读）</span>
        </p>
      </div>
      <div class="crp-head-actions">
        <div class="crp-more-wrap">
          <button
            class="qio-btn quiet mini"
            type="button"
            data-crp-more
            aria-haspopup="menu"
            :aria-expanded="moreOpen"
            v-qio-tip="'改绑或移除这条引用'"
            @click="moreOpen = !moreOpen"
          >
            更多
          </button>
          <div v-if="moreOpen" class="crp-menu" role="menu" aria-label="引用操作">
            <button
              class="qio-btn quiet mini"
              type="button"
              role="menuitem"
              data-crp-rebind
              :aria-expanded="rebindOpen"
              v-qio-tip="'改绑到这张卡的其它历史版本（只改这条引用）'"
              @click="openRebind"
            >改绑到其它版本</button>
            <button
              class="qio-btn quiet mini danger"
              type="button"
              role="menuitem"
              data-crp-detach
              :disabled="detaching"
              v-qio-tip="'只解绑这一条引用，不删归档、不删卡片'"
              @click="detach"
            >{{ detaching ? "移除中…" : "移除这条引用" }}</button>
          </div>
        </div>
        <button
          class="qio-btn quiet mini"
          type="button"
          data-crp-close
          aria-label="关闭引用预览"
          v-qio-tip="'关闭引用预览'"
          @click="close"
        >关闭</button>
      </div>
    </header>

    <div class="crp-body" v-qio-scrollbar="{ policy: 'auto', axis: 'y' }">
      <p v-if="actionError" class="crp-error" role="alert" data-crp-action-error>{{ actionError }}</p>
      <p v-if="actionNote" class="crp-note" role="status" data-crp-action-note>{{ actionNote }}</p>

      <!-- 改绑：按需读取这张卡的历史版本；cleaned 如实标注并禁用 -->
      <section
        v-if="rebindOpen"
        class="crp-rebind"
        aria-label="改绑到其它版本"
        data-crp-rebind-panel
      >
        <div class="crp-rebind-head">
          <span class="crp-rebind-title">改绑到其它版本</span>
          <button
            class="qio-btn quiet mini"
            type="button"
            data-crp-rebind-cancel
            @click="closeRebind"
          >取消</button>
        </div>
        <p
          v-if="archivesLoading"
          class="crp-state-text"
          role="status"
          data-crp-archives-loading
        >正在读取这张卡的历史版本…</p>
        <div v-else-if="archivesError" class="crp-rebind-error" role="alert">
          <p class="crp-state-text" data-crp-archives-error>{{ archivesError }}</p>
          <button class="qio-btn mini" type="button" data-crp-archives-retry @click="loadArchives">重试</button>
        </div>
        <p v-else-if="!archives.length" class="crp-state-text" data-crp-archives-empty>
          这张卡没有其它可改绑的历史版本。
        </p>
        <ul v-else class="crp-archive-list" data-crp-archive-list>
          <li v-for="option in archives" :key="option.archiveId">
            <button
              class="qio-btn quiet mini crp-archive-option"
              type="button"
              data-crp-archive-option
              :data-archive-id="option.archiveId"
              :data-version="option.version"
              :data-availability="option.availability"
              :data-current="isCurrentArchive(option) ? 'true' : undefined"
              :disabled="!option.selectable || rebindingId !== '' || isCurrentArchive(option)"
              @click="rebindTo(option)"
            >
              <span class="crp-archive-label">{{ archiveOptionLabel(option) }}</span>
              <span
                class="mono crp-archive-state"
                :data-state="option.availability"
              >{{ archiveStateLabel(option) }}</span>
              <span v-if="isCurrentArchive(option)" class="crp-archive-current mono">当前</span>
              <span v-else-if="rebindingId === option.archiveId" class="crp-archive-current mono">改绑中…</span>
            </button>
          </li>
        </ul>
        <p v-if="rebindingId" class="crp-note" role="status" data-crp-rebinding>正在改绑…</p>
        <p v-if="archives.length" class="crp-note">
          只改这条引用；原消息文本、板面卡片和其它消息引用都不动。
        </p>
      </section>

      <p v-if="newerVersionNote" class="crp-note" data-crp-newer>{{ newerVersionNote }}</p>

      <!-- loading -->
      <div v-if="state === 'loading'" class="crp-state" role="status" aria-busy="true" data-crp-loading>
        正在读取这次引用…
      </div>

      <!-- retryable：临时读不到，可以重试；不谎报已清理 -->
      <div v-else-if="state === 'retryable'" class="crp-state" role="alert" data-crp-retryable>
        <p class="crp-state-text">
          {{ loadError || "这份历史副本暂时读不到（权限 / 忙碌 / 路径暂不可用），可以重试。" }}
        </p>
        <button class="qio-btn mini" type="button" data-crp-retry @click="load">重试</button>
      </div>

      <!-- cleaned：只剩历史标题；预览与下载一律不出现 -->
      <div v-else-if="state === 'cleaned'" class="crp-state" data-crp-cleaned>
        <p class="crp-state-text">
          这张卡片的历史副本已按清理规则清除，只保留当时的标题：{{ chipLabel }}。
        </p>
      </div>

      <!-- readable -->
      <template v-else>
        <!-- 文字 / 代码 / Markdown：直出正文（复用预览阅读面，不进消息 Markdown） -->
        <section v-if="previewKind === 'text' || previewKind === 'code' || previewKind === 'markdown'" class="crp-text" data-crp-text>
          <PreviewTextPane
            :mode="textMode"
            :lines="textLines"
            :markdown-source="textContent"
            :language-label="languageLabel"
            encoding="未说明"
            :total-lines="textLines.length"
            :truncated="false"
            :wrap="true"
            query=""
            :active-line="null"
          />
          <p v-if="!textContent.trim()" class="crp-state-text" data-crp-empty-body>这份历史副本没有可显示的正文。</p>
        </section>

        <!-- 图片：可放大 / 缩小 / 适应（同一个图片阅读面与缩放步进） -->
        <section v-else-if="previewKind === 'image'" class="crp-image" data-crp-image>
          <div v-if="file?.attachmentId" class="crp-zoom">
            <button class="qio-btn quiet mini" type="button" data-crp-zoom-out aria-label="缩小" @click="zoomBy(-1)">−</button>
            <span class="crp-zoom-value mono">{{ imageZoomPercent }}</span>
            <button class="qio-btn quiet mini" type="button" data-crp-zoom-in aria-label="放大" @click="zoomBy(1)">＋</button>
            <button class="qio-btn quiet mini" type="button" data-crp-zoom-reset @click="resetZoom">适应</button>
          </div>
          <PreviewImageViewer
            v-if="file?.attachmentId"
            :attachment-id="file.attachmentId"
            :version="String(detail?.version || '')"
            :title="title"
            :zoom="imageZoom"
            :initial-scroll-top="0"
          />
          <p v-else class="crp-state-text">这条引用没有可展示的图片副本。</p>
        </section>

        <!-- 文件：展开阅读（同一个 PreviewReader）或下载历史副本 -->
        <section v-else class="crp-file" data-crp-file>
          <dl class="crp-facts">
            <div class="crp-fact">
              <dt>文件</dt>
              <dd>{{ file?.name || "未命名文件" }}</dd>
            </div>
            <div class="crp-fact">
              <dt>大小</dt>
              <dd class="mono">{{ formatSize(file?.size ?? null) }}</dd>
            </div>
          </dl>
          <div class="crp-file-actions">
            <button
              v-if="file?.attachmentId"
              class="qio-btn mini"
              type="button"
              data-crp-expand
              :disabled="fileLoading"
              @click="toggleFileReader"
            >{{ fileOpen ? "收起阅读" : fileLoading ? "正在打开…" : "展开阅读" }}</button>
            <button
              v-if="file?.attachmentId"
              class="qio-btn mini"
              type="button"
              data-crp-download
              :disabled="downloading"
              @click="downloadCopy"
            >{{ downloading ? "下载中…" : "下载历史副本" }}</button>
            <a
              v-else-if="file?.downloadUrl"
              class="qio-btn mini"
              data-crp-download-link
              :href="file.downloadUrl"
              :download="file?.name || undefined"
              rel="noopener"
            >下载历史副本</a>
          </div>
          <p v-if="!file?.attachmentId && !file?.downloadUrl" class="crp-state-text">
            这条引用没有可阅读或下载的历史副本。
          </p>
          <p v-if="fileError" class="crp-error" role="alert" data-crp-file-error>
            {{ fileError }}
            <button class="qio-btn quiet mini" type="button" @click="toggleFileReader">重试</button>
          </p>
          <div v-if="fileOpen && readerTab" class="crp-reader" data-crp-reader>
            <PreviewReader :key="readerTab.id" :tab="readerTab" />
          </div>
        </section>

        <p v-if="downloadNote" class="crp-note" role="status" data-crp-download-note>{{ downloadNote }}</p>
      </template>
    </div>
  </aside>
</template>

<style scoped>
/*
  桌面右侧覆盖：fixed 定位 + 自有滚动，**不参与任何布局**（打开/关闭都不平移、不缩放画布）。
  层级低于模态遮罩（90），不抢审批与确认框。
*/
.card-ref-panel {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--bg-surface);
  color: var(--text-primary);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-2);
  overflow: hidden;
}
.card-ref-panel.overlay {
  position: fixed;
  /* 不压住全局窗口栏：从窗口栏下沿开始，右侧覆盖内容区（不参与布局）。 */
  top: calc(var(--chrome-top) + var(--sp-2));
  right: calc(var(--sp-3) + env(safe-area-inset-right, 0px));
  width: min(480px, calc(100vw - var(--sp-6)));
  max-height: min(78vh, 760px);
  z-index: 70;
}
.card-ref-panel.inline {
  flex: 1 1 auto;
  height: 100%;
  border: 0;
  border-radius: 0;
  box-shadow: none;
  background: transparent;
}
.crp-head {
  flex: none;
  display: flex;
  align-items: flex-start;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--border-subtle);
  background: var(--bg-surface);
}
.crp-head-main {
  min-width: 0;
  flex: 1 1 auto;
}
.crp-title-row {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  min-width: 0;
}
.crp-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--fs-md);
  color: var(--text-strong);
}
.crp-version {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  border: 1px solid var(--border-subtle);
  border-radius: var(--r-pill);
  padding: 0 6px;
}
.crp-sub {
  margin: 2px 0 0;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
.crp-head-actions {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--sp-1);
}
.crp-more-wrap {
  position: relative;
}
.crp-menu {
  position: absolute;
  top: calc(100% + 4px);
  right: 0;
  z-index: 2;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 168px;
  padding: var(--sp-1);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-2);
}
.crp-menu .qio-btn {
  justify-content: flex-start;
}
.crp-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overflow-x: clip;
  overscroll-behavior: contain;
  padding: var(--sp-3);
}
.crp-state {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--text-secondary);
  line-height: var(--lh-base);
}
.crp-state-text {
  margin: 0;
  overflow-wrap: anywhere;
}
.crp-note {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-xs);
  color: var(--text-muted);
  overflow-wrap: anywhere;
}
.crp-error {
  margin: 0 0 var(--sp-2);
  padding: var(--sp-1) var(--sp-2);
  border-left: 2px solid var(--danger);
  background: var(--danger-soft);
  color: var(--text-secondary);
  font-size: var(--fs-xs);
  overflow-wrap: anywhere;
}
.crp-rebind {
  margin: 0 0 var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
}
.crp-rebind-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-2);
  margin-bottom: var(--sp-2);
}
.crp-rebind-title {
  font-size: var(--fs-sm);
  color: var(--text-strong);
}
.crp-rebind-error {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--sp-1);
}
.crp-archive-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.crp-archive-option {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  gap: var(--sp-2);
  width: 100%;
  text-align: left;
}
.crp-archive-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.crp-archive-state {
  flex: none;
  margin-left: auto;
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.crp-archive-state[data-state="retryable"] {
  color: var(--warning);
}
.crp-archive-current {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--text-muted);
}
.crp-archive-option:disabled {
  opacity: 0.6;
  cursor: default;
}
.crp-text {
  min-width: 0;
}
.crp-image {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  min-width: 0;
}
.crp-zoom {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
}
.crp-zoom-value {
  font-size: var(--fs-xs);
  color: var(--text-muted);
  min-width: 44px;
  text-align: center;
}
.crp-facts {
  margin: 0 0 var(--sp-2);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
}
.crp-fact {
  display: flex;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
.crp-fact dt {
  flex: 0 0 48px;
  margin: 0;
  color: var(--text-muted);
}
.crp-fact dd {
  margin: 0;
  min-width: 0;
  overflow-wrap: anywhere;
}
.crp-file-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-1);
  margin-bottom: var(--sp-2);
}
.crp-reader {
  margin-top: var(--sp-2);
  min-height: 320px;
  max-height: 60vh;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  overflow: hidden;
}
/* 窄窗：整幅覆盖、整幅可滚动，关闭入口始终在顶边（sticky），不靠横向滚动 */
@media (max-width: 720px) {
  .card-ref-panel.overlay {
    top: 0;
    right: 0;
    left: 0;
    bottom: 0;
    width: auto;
    max-height: none;
    border: 0;
    border-radius: 0;
  }
  .crp-head {
    position: sticky;
    top: 0;
    z-index: 1;
  }
  .crp-reader {
    max-height: none;
    min-height: 240px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .card-ref-panel *,
  .card-ref-panel *::before,
  .card-ref-panel *::after {
    transition: none !important;
    animation: none !important;
  }
}
</style>
