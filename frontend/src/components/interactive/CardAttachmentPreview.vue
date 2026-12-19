<!--
  卡片附件预览（P2）：把「这张卡片上的附件能看见什么、点一下会发生什么」直接渲染出来。

  契约：docs/interactive-mode-contract.md §14.1 —— 有真实 attachmentId 才算有关联；
  没有关联时**不给假预览、不给假按钮**，如实说「QIO 读不到它的正文」。

  交付给 BoardCard.vue（由 P1 同事接线，见 _diag_qio/p2-report.md）：
    props: kind  = 卡片种类（只有 file 有附件内容 —— 图片统一是 kind="file" + meta.file）、
           meta  = 卡片 meta（读 meta.file = {name, attachmentId, size}）、
           cardId（可选，用于 data-card-id 钩子）
    open    = 可注入的执行函数，默认就是 services/attachments 的 openAttachment
              （预留的测试缝：组件测试注入 spy，生产代码不传）
    emits:  relink-attachment —— 封面变体里的失败入口「重新关联」交给卡片用既有 pickAttachment 处理

  行为：
  * 有关联：图片且是位图 → 带认证 fetch（fetchAttachmentContent）+ blob URL；
    卸载 / 换附件时 revoke（生命周期在 interactive/attachmentPreview.ts 里，可单测）；
  * 有关联但不可预览 / 超限 / 加载失败 / **解码失败** → 显示**原因**与可用入口，不留空白；
  * 可执行 / 脚本类 → 「在文件夹中显示」并说明不自动运行的原因（桌面端）；
  * 浏览器 → 带认证 fetch 的 blob 新标签页（不能内联的类型改为下载）；
  * 没有关联 → 只显示诚实文案，没有按钮、没有缩略图。

  本轮（互动模式图片展示简化）：
  * 封面变体承担**完整**的图片展示 —— object-fit: contain（等比完整、不裁切、留白走 --bg-inset）；
  * 不再有上下各 42% 的大面积蒙版，也不再重复文件名或常驻占位说明；
  * 图片层不吃指针事件（连接点 / 尺寸把手 / 工具栏不被它盖住），禁止原生拖动；
  * 入口文案与真实动作一致：action === "view" 且是可预览图片 →「查看原图」。
-->
<script setup lang="ts">
import { vQioTip } from "../../composables/useQioTip";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { fetchAttachmentContent, isDesktopShell, openAttachment } from "../../services/attachments";
import type { AttachmentOpenResult, AttachmentRef } from "../../services/attachments";
import {
  createPooledPreviewImageState,
  createPreviewImageState,
  decodeImageObjectUrl as decodePreviewObjectUrl,
  IMAGE_PREVIEW_MAX_BYTES,
  type ImageSourceFacts,
  type PreviewImageRepresentation,
  type PreviewImageTarget,
  type PooledPreviewAcquireOptions,
} from "../../interactive/attachmentPreview";
import {
  computeImageResolution,
  nextTierWithHysteresis,
} from "../../interactive/render/imageResolution";
import type { ThumbnailTier } from "../../interactive/render/thumbnailCache";
import { readImageDisplay } from "../../interactive/renderers/imageDisplay";
import { attachmentPreviewPlan } from "../../interactive/attachmentPreview";
import type { CardKind, BoardCard } from "../../interactive/types";
import type { LiteImageProvider, ThumbnailPriority, ThumbnailProvider } from "../../interactive/render/attachmentScheduler";
import { createThumbnailProvider } from "../../interactive/render/attachmentScheduler";
import type { BoardImageResourcePool } from "../../interactive/render/boardImageResourcePool";

/** 可注入的共享缩略图提供方：最少 getForCard + subscribe；cancelCard/refresh/dispose 可选。 */
type SharedImageProvider = Pick<LiteImageProvider, "getForCard" | "subscribe"> &
  Partial<Pick<ThumbnailProvider, "cancelCard" | "refresh" | "dispose" | "setBoard">>;

const props = withDefaults(
  defineProps<{
    /** 卡片种类：只有 file 有附件预览（图片统一是 kind="file" + meta.file） */
    kind: CardKind | string;
    /** 卡片 meta（meta.file = { name, attachmentId, size }） */
    meta?: Record<string, unknown> | null;
    /** 可选：卡片 id，仅用于 data-card-id 钩子 */
    cardId?: string;
    /** 测试缝：默认就是被接线的 openAttachment（生产不传） */
    open?: (ref: AttachmentRef, options: { desktop: boolean }) => Promise<AttachmentOpenResult>;
    /**
     * 紧凑档（任务书 §6.3）：卡片进入阅读展开时，主体让给真实预览 ——
     * 这里只留**外部打开**这一个入口，不再重复铺缩略图、关联状态与大段说明。
     * 默认 false，既有调用方行为一字不变。封面变体用同一口径：说明行让位。
     */
    compact?: boolean;
    /**
     * 呈现变体（2026-10-14 第六个问题，2026-10-15 收敛）：
     * - `default`：既有形态（关联状态 + 缩略图 + 查看按钮 + 说明）；
     * - `cover`：**常态图片展示** —— 图片等比完整铺在卡片上，只留一行真实说明 + 「查看原图」，
     *   供「附件是图片的文件卡」在常态与折叠态使用（编辑态不铺封面）。
     */
    variant?: "default" | "cover";
    /** 封面变体底部那一行补充说明（卡片正文；空串 = 没有真实说明，不渲染任何占位） */
    desc?: string;
    /**
     * Phase 3B opt-in：当前板 id。未传（空串）时完全走既有单测覆盖的字节预览路径；
     * 传入非空值时图片卡改为共享缩略图 provider（不缓存完整原图，不占用旧 blob URL）。
     */
    boardId?: string;
    /** 可选的共享缩略图 provider（Lead 每板创建）；不传时本组件按 boardId 自建并在卸载释放。 */
    imageProvider?: SharedImageProvider;
    /** 图片当前在屏幕上的显示宽度（CSS px，默认 260）——档位 = width × dpr。 */
    displayWidthCss?: number;
    /** [Phase 4A2] 图片当前在屏幕上的显示盒高度（CSS px）；配合宽度/原图尺寸计算目标档位。 */
    displayHeightCss?: number;
    /** [Phase 4A2] 板级清晰度代次：缩放稳定 / 窗口与 DPR 变化时递增，触发池化封面重选档位（同有效资源不重新解码）。 */
    resolutionRevision?: number;
    /** 设备像素比（默认 1）。 */
    dpr?: number;
    /** opt-in 时显式附件版本（覆盖 meta.file.version），如时间戳；缺省用卡片自身版本。 */
    attachmentVersion?: string | number;
    /**
     * Phase 4A1：板面共享图片资源池（BoardCanvas 每板创建一个）。
     * 不传时本组件完全走既有 legacy 字节 fetch + 自有 blob URL 路径（行为不变）；
     * 传入且是「已关联 + 可预览图片 + 非旧 sharedImageCard opt-in 分支」时，从池借完整原图短租约
     * （cover / visible），共享读取与新鲜度校验；blob URL 仍由本组件自建并在所有清理路径 revoke。
     */
    imageResourcePool?: BoardImageResourcePool | undefined;
  }>(),
  { meta: null, cardId: "", open: undefined, compact: false, variant: "default", desc: "", boardId: "", imageProvider: undefined, displayWidthCss: 260, displayHeightCss: undefined, resolutionRevision: 0, dpr: 1, attachmentVersion: undefined, imageResourcePool: undefined },
);

/** 「重新关联」：封面变体里的失败入口，交给卡片用既有 pickAttachment 处理（组件不自己选文件）。 */
const emit = defineEmits<{
  (e: "relink-attachment"): void;
  /** [Phase 4A2] 池化租约成为当前显示来源时上报可信来源事实（预览档位 / 原图尺寸 / 内容版本 / 配方）；清理时上报 null。 */
  (e: "image-source-facts", payload: ImageSourceFacts | null): void;
}>();

/** 附件只认 kind="file"：图片是文件卡的附件，不再是独立卡片类型。 */
const attachKind = computed<"file" | null>(() => (props.kind === "file" ? "file" : null));

/** 桌面壳判定只在这里读一次：计划、缩略图、执行三条路共用同一个事实。 */
const desktop = ref(false);
if (typeof window !== "undefined") desktop.value = isDesktopShell();

const plan = computed(() =>
  attachmentPreviewPlan(props.kind, props.meta, { desktop: desktop.value }),
);

const linked = computed(() => plan.value.state === "linked" && Boolean(plan.value.attachmentId));
const runOpen = computed(
  () => props.open ?? ((ref: AttachmentRef, options: { desktop: boolean }) => openAttachment(ref, options)),
);

function attachmentRef(): AttachmentRef {
  return {
    id: plan.value.attachmentId,
    name: plan.value.displayName,
    sizeBytes: plan.value.sizeBytes ?? 0,
    kind: "copy",
    display: "已保存副本",
    state: "ready",
    error: null,
  };
}

// ---------------------------------------------------------------------------
// Phase 3B opt-in：缩略图共享缓存路径（仅传 boardId 且是 file + 位图图片卡 + 有 cardId）
// 无 boardId 的旧调用完全走下方 legacy 预览字节路径；不改变既有行为。
// ---------------------------------------------------------------------------
const boardKey = computed(() => String(props.boardId ?? "").trim());
/** 图片是否是 kind=file 的位图附件（plan 已复用 attachmentCardState / meta.file 口径）。 */
const sharedImageCard = computed(() =>
  boardKey.value.length > 0 && Boolean(props.cardId) && linked.value && plan.value.imagePreviewable,
);
const sharedIdentityKey = computed(() => {
  if (!sharedImageCard.value) return "";
  const meta = (props.meta ?? {}) as Record<string, unknown>;
  const file = meta.file && typeof meta.file === "object" && !Array.isArray(meta.file) ? (meta.file as Record<string, unknown>) : {};
  const version = props.attachmentVersion !== undefined && props.attachmentVersion !== null && String(props.attachmentVersion).trim() !== ""
    ? String(props.attachmentVersion)
    : String(file.version ?? file.attachmentVersion ?? file.attachment_version ?? "");
  return [boardKey.value, String(props.cardId), plan.value.attachmentId, version].join("\u001f");
});

let sharedProvider: SharedImageProvider | null = props.imageProvider ?? null;
let ownsSharedProvider = false;
let sharedUnsubscribe: (() => void) | null = null;
let sharedListening = false;
const sharedTick = ref(0);
let sharedDrawnSource: CanvasImageSource | null = null;
let sharedDrawnWidth = 0;
let sharedDrawnHeight = 0;

/** provider 回调只推进本组件的 revision，不持有已卸载组件（卸载前先 unsubscribe）。 */
function onSharedProviderUpdate(): void {
  sharedTick.value += 1;
}
function disposeOwnedSharedProvider(): void {
  if (ownsSharedProvider && sharedProvider) {
    try { sharedProvider.dispose?.(); } catch { /* 释放失败不打断卸载 */ }
  }
  if (ownsSharedProvider) sharedProvider = null;
  ownsSharedProvider = false;
}
/** opt-in 图片才解析 / 创建 provider；非图片卡绝不为共享路径发请求。 */
function resolveSharedProvider(): SharedImageProvider | null {
  if (sharedProvider) return sharedProvider;
  if (!sharedImageCard.value) return null;
  const created = createThumbnailProvider({ boardId: boardKey.value });
  sharedProvider = created;
  ownsSharedProvider = true;
  return sharedProvider;
}
function sharedCardForProvider(): BoardCard | null {
  if (!sharedImageCard.value) return null;
  const baseMeta = (props.meta && typeof props.meta === "object" ? props.meta : {}) as Record<string, unknown>;
  let meta = baseMeta;
  const explicit = props.attachmentVersion;
  if (explicit !== undefined && explicit !== null && String(explicit).trim() !== "") {
    const file = baseMeta.file && typeof baseMeta.file === "object" && !Array.isArray(baseMeta.file)
      ? { ...(baseMeta.file as Record<string, unknown>) }
      : {};
    meta = { ...baseMeta, file: { ...file, version: explicit } };
  }
  return {
    id: String(props.cardId),
    kind: props.kind as BoardCard["kind"],
    content: "",
    meta,
    x: 0, y: 0, w: 0, h: 0,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "", updatedAt: "",
  };
}
function sourceBox(source: CanvasImageSource): { width: number; height: number } {
  const raw = source as unknown as Record<string, unknown>;
  const width = Number(raw.naturalWidth ?? raw.videoWidth ?? raw.displayWidth ?? raw.width);
  const height = Number(raw.naturalHeight ?? raw.videoHeight ?? raw.displayHeight ?? raw.height);
  return {
    width: Number.isFinite(width) && width > 0 ? Math.max(1, Math.round(width)) : 1,
    height: Number.isFinite(height) && height > 0 ? Math.max(1, Math.round(height)) : 1,
  };
}
/** 取当前 resident source（同步）；未就绪返回 null 由 Lead 保持完整卡。 */
const sharedImage = computed<{ source: CanvasImageSource; width: number; height: number } | null>(() => {
  void sharedTick.value; // 订阅通知只推进 revision
  const provider = resolveSharedProvider();
  if (!provider) return null;
  const card = sharedCardForProvider();
  if (!card) return null;
  let source: CanvasImageSource | null = null;
  try {
    const width = Number(props.displayWidthCss);
    const ratio = Number(props.dpr);
    const priority: ThumbnailPriority = "visible";
    source = provider.getForCard({
      boardId: boardKey.value,
      card,
      displayWidthCss: Number.isFinite(width) && width > 0 ? width : 260,
      displayHeightCss: displayHeightForCard(),
      dpr: Number.isFinite(ratio) && ratio > 0 ? ratio : 1,
      visible: true,
      priority,
      originalWidth: originalDisplaySize()?.width,
      originalHeight: originalDisplaySize()?.height,
    });
  } catch {
    return null;
  }
  if (!source) return null;
  const box = sourceBox(source);
  return { source, width: box.width, height: box.height };
});
const sharedSource = computed<CanvasImageSource | null>(() => sharedImage.value?.source ?? null);
const sharedWidth = computed(() => sharedImage.value?.width ?? 0);
const sharedHeight = computed(() => sharedImage.value?.height ?? 0);
const sharedLoading = computed(() => sharedImageCard.value && !sharedSource.value);

function ensureSharedSubscription(): void {
  if (sharedUnsubscribe || !sharedImageCard.value) return;
  const provider = resolveSharedProvider();
  if (!provider) return;
  sharedListening = true;
  try {
    sharedUnsubscribe = provider.subscribe(onSharedProviderUpdate);
  } catch {
    sharedUnsubscribe = null;
    sharedListening = false;
  }
}
function stopSharedSubscription(): void {
  if (!sharedUnsubscribe) return;
  const unsubscribe = sharedUnsubscribe;
  sharedUnsubscribe = null;
  try { unsubscribe(); } catch { /* 已卸载的订阅方 */ }
}

// ---------------------------------------------------------------------------
// 缩略图 / 封面图：带认证 fetch + blob URL；卸载 / 换附件时 revoke（生命周期在纯模块里）
// ---------------------------------------------------------------------------

const thumb = ref<HTMLImageElement | null>(null);
/** 封面变体的图片（与缩略图共用同一条 blob 通道与生命周期：同一时刻只持有一个 URL） */
const coverImg = ref<HTMLImageElement | null>(null);
const previewTick = ref(0);
function displayHeightForCard(): number | undefined {
  const raw = Number(props.displayHeightCss);
  return Number.isFinite(raw) && raw > 0 ? raw : undefined;
}
/** 原图真实显示尺寸：只从卡片 meta.display 的合法正整数读取（不猜、不读预览 DOM 像素）。 */
function originalDisplaySize(): { width: number; height: number } | null {
  const display = readImageDisplay((props.meta ?? null) as Record<string, unknown> | null);
  return display ? { width: display.width, height: display.height } : null;
}
/** 目标档位（不含迟滞；纯按当前显示盒 / dpr / 原图尺寸计算）。 */
function targetResolution(): { tier: ThumbnailTier; useOriginalFallback: boolean; knownOriginalSize: boolean } {
  const widthRaw = Number(props.displayWidthCss);
  const heightRaw = Number(props.displayHeightCss);
  const dprRaw = Number(props.dpr);
  const original = originalDisplaySize();
  const decision = computeImageResolution({
    displayWidthCss: widthRaw,
    displayHeightCss: Number.isFinite(heightRaw) && heightRaw > 0 ? heightRaw : 0,
    dpr: Number.isFinite(dprRaw) && dprRaw > 0 ? dprRaw : 1,
    originalWidth: original?.width,
    originalHeight: original?.height,
    purpose: "cover",
  });
  return { tier: decision.tier, useOriginalFallback: decision.useOriginalFallback, knownOriginalSize: decision.knownOriginalSize };
}
/** 迟滞后的期望档位：持有旧预览租约时降档只在 2× 迟滞满足后发生；升档立即；原图回退由池按同样规则合法处理。 */
function preferredTierWithHysteresis(): ThumbnailTier | undefined {
  const decision = targetResolution();
  if (decision.useOriginalFallback) return undefined;
  const active = poolPreview.activeRepresentation(poolSourceKey());
  if (active && active.kind === "preview") return nextTierWithHysteresis(active.tier as ThumbnailTier, decision.tier);
  return decision.tier;
}
/** 当前有效的期望表示（用于同有效资源命中不重取 / 不重新解码）。 */
function effectiveTarget(): PreviewImageTarget {
  const decision = targetResolution();
  if (decision.useOriginalFallback) return { kind: "original" };
  return { kind: "preview", tier: preferredTierWithHysteresis() ?? decision.tier };
}
/**
 * 解码失败只可能是 <img> 的 error 事件（字节拿到了，但浏览器解不开）。
 * 声明在 preview 的 watch 之前：schedulePreview() 每一代都会把它复位（immediate watch 先跑）。
 */
const decodeFailed = ref(false);
const COVER_DECODE_FAILURE = "这张图片解不开：文件可能已损坏，或它不是真正的图片";

function onCoverDecodeError(): void {
  decodeFailed.value = true;
}

const previewImage = createPreviewImageState({
  fetchContent: (id: string) => fetchAttachmentContent(id),
  clearUrl: () => {
    if (thumb.value) thumb.value.removeAttribute("src");
    if (coverImg.value) coverImg.value.removeAttribute("src");
  },
  onUpdate: () => {
    previewTick.value += 1;
  },
});

/**
 * Phase 4A1 池化路径（仅当传入 imageResourcePool 且不是旧 sharedImageCard opt-in 分支时生效）。
 * 与 legacy 的 previewImage 是两个独立状态机：不用池时绝不碰 acquireContent；用池时绝不 fetch。
 * 这里不 import pool 值、只 import type：acquire 走 props.imageResourcePool.acquire。
 */
const poolPreview = createPooledPreviewImageState({
  acquireContent: (options) => {
    const pool = props.imageResourcePool;
    if (!pool) throw new Error("图片资源池不可用");
    // 生产调用方只传 imageResourcePool、不传 boardId（契约禁止给生产封面加 board-id）：
    // 优先取池自身公开的 boardId（若实现暴露），否则留空串 —— 由池按自己配置的 boardId 归属与本板校验。
    const poolBoardId = (pool as unknown as { boardId?: unknown }).boardId;
    const identityBoardId = typeof poolBoardId === "string" ? poolBoardId : "";
    return pool.acquire({
      identity: { boardId: identityBoardId, attachmentId: options.attachmentId },
      purpose: options.purpose,
      priority: options.priority,
      signal: options.signal,
      revalidate: options.revalidate === true,
      forceRefresh: options.forceRefresh === true,
      sizeLimitBytes: options.sizeLimitBytes,
      displayWidthCss: options.displayWidthCss,
      displayHeightCss: options.displayHeightCss,
      dpr: options.dpr,
      originalWidth: options.originalWidth,
      originalHeight: options.originalHeight,
      allowPreview: options.allowPreview,
      preferredTier: options.preferredTier,
    });
  },
  decode: (objectUrl) => decodePreviewObjectUrl(objectUrl),
  clearUrl: () => {
    if (thumb.value) thumb.value.removeAttribute("src");
    if (coverImg.value) coverImg.value.removeAttribute("src");
  },
  onUpdate: () => {
    previewTick.value += 1;
  },
  onFacts: (facts) => {
    // 清理 / 无图 / 换附件时显式上报 null；成为 active 时上报可信来源事实（原图 / 预览档位+配方+原图尺寸）。
    emit("image-source-facts", facts);
  },
  afterSwap: async (objectUrl) => {
    // 新图已接管显示：等模板把新 URL 绑定到 <img> 并完成本轮渲染（下一 tick）后再释放旧 URL / 旧租约。
    await nextTick();
    const img = props.variant === "cover" ? coverImg.value : thumb.value;
    if (img && objectUrl && img.getAttribute("src") !== objectUrl) img.setAttribute("src", objectUrl);
    await nextTick();
  },
});

/**
 * 是否走池化路径：有池 + 已关联 + 图片可预览，且没有命中旧 sharedImageCard opt-in 分支
 * （旧分支是给显式传 boardId+cardId 的调用方保留的，正常生产封面/常态卡不会启用它）。
 */
const pooledPreview = computed(
  () => Boolean(props.imageResourcePool) && linked.value && plan.value.imagePreviewable && !sharedImageCard.value,
);

/** 显式重试计数：每次点「重试」都 +1，强制重新走一次 start（池化路径带 forceRefresh）。 */
const retryNonce = ref(0);
/** 池实例代次：换池（板面重建）时 +1，使 previewKey 变化并让当前池化租约按新池重新取。 */
const poolEpoch = ref(0);
/** 仅对「下一次」池化 acquire 生效的 forceRefresh（消费后复位：不会污染换附件后的正常封面复用）。 */
let pendingForceRefresh = false;

/** 当前生效的状态机视图：池化优先；两条路径互斥，同一时刻只有一个持有 URL / 租约。 */
const activePreview = computed(() => (pooledPreview.value ? poolPreview : previewImage));

// 池化开关变化时清掉可能残留的 URL / 租约，避免切换后另一条路径仍占着资源。
watch(pooledPreview, () => {
  poolPreview.release();
  previewImage.release();
});
// 换了另一个池实例（例如板面重建）：当前池化租约属于旧池，必须先释放再按新池重新取。
watch(
  () => props.imageResourcePool,
  (next, previous) => {
    if (next === previous) return;
    if (poolPreview.url() || poolPreview.loading() || poolPreview.error()) poolPreview.release();
    pendingForceRefresh = false;
    poolEpoch.value += 1;
  },
);

/** 只认「关联了哪个附件 / 要不要缩略图 / 走哪条路径 / 重试 / 换池」：同一张卡片的其它字段变了不该重取字节。 */
const previewKey = computed(() => {
  void retryNonce.value;
  return (
    plan.value.attachmentId +
    "|" +
    (plan.value.imagePreviewable ? "1" : "0") +
    "|" +
    (sharedImageCard.value ? "shared:" + boardKey.value : pooledPreview.value ? "pool#" + poolEpoch.value : "legacy") +
    // 重试必须改变 key 的**值**（仅读取 ref 只会让 computed 失效，watch 不会因同值重算而触发）。
    "|r" + retryNonce.value
  );
});

watch(
  previewKey,
  () => {
    schedulePreview();
  },
  { immediate: true },
);

/**
 * [Phase 4A2] 显示需求 / 原图尺寸 / DPR / 板级清晰度代次变化：只在池化封面路径触发重选（保留旧合法 active 图）。
 * 与 previewKey 分开：previewKey 的源身份变化（换附件 / 换池 / 重试）走硬清理；这里的清晰度变化走无闪烁切换。
 */
const resolutionTrigger = computed(() => {
  const display = originalDisplaySize();
  return [
    props.displayWidthCss,
    props.displayHeightCss,
    props.dpr,
    props.resolutionRevision,
    display?.width ?? 0,
    display?.height ?? 0,
  ].join("|");
});
watch(resolutionTrigger, () => {
  if (!pooledPreview.value || sharedImageCard.value) return;
  if (!plan.value.imagePreviewable || !plan.value.attachmentId) return;
  reschedulePooledForResolution();
});
/** 同有效资源命中由 poolPreview.start 的 effectiveTarget 判断短路，不重新 acquire / 解码。 */
function reschedulePooledForResolution(): void {
  poolPreview.start(attachmentRef(), {
    sizeBytes: plan.value.sizeBytes,
    sizeLimitBytes: plan.value.imageSizeLimitBytes || IMAGE_PREVIEW_MAX_BYTES,
  }, pooledStartOptions(false));
}
/** 池化封面 start 选项：来源 token / 尺寸 / 原图尺寸 / 目标档位 / 最终确认。 */
function poolSourceKey(): string {
  return plan.value.attachmentId + "|pool#" + poolEpoch.value + "|r" + retryNonce.value;
}
function pooledStartOptions(forceRefresh: boolean): {
  sourceKey: string;
  forceRefresh: boolean;
  retainActive: boolean;
  effectiveTarget: PreviewImageTarget;
  confirm: () => boolean;
  acquire: Omit<PooledPreviewAcquireOptions, "attachmentId" | "purpose" | "priority" | "signal" | "sizeLimitBytes" | "forceRefresh" | "revalidate">;
} {
  const original = originalDisplaySize();
  const widthRaw = Number(props.displayWidthCss);
  const dprRaw = Number(props.dpr);
  // [Phase 4A2] 只有调用方显式提供显示高度（板面实时卡片尺寸）时才启用按需预览；
  // 旧 A1 调用（只传宽度 / 完全不传尺寸）保持 A1 原图请求形状，不发起任何预览请求。
  const hasA2Sizing = displayHeightForCard() !== undefined;
  const preferred = hasA2Sizing ? preferredTierWithHysteresis() : undefined;
  const sourceKey = poolSourceKey();
  if (!hasA2Sizing) {
    return {
      sourceKey,
      forceRefresh,
      retainActive: !forceRefresh,
      effectiveTarget: { kind: "original" },
      confirm: () =>
        pooledPreview.value &&
        !sharedImageCard.value &&
        plan.value.imagePreviewable &&
        Boolean(plan.value.attachmentId) &&
        plan.value.attachmentId === attachmentRef().id &&
        poolSourceKey() === sourceKey,
      acquire: {},
    };
  }
  const target = effectiveTarget();
  return {
    sourceKey,
    forceRefresh,
    retainActive: !forceRefresh,
    effectiveTarget: target,
    confirm: () =>
      pooledPreview.value &&
      !sharedImageCard.value &&
      plan.value.imagePreviewable &&
      Boolean(plan.value.attachmentId) &&
      plan.value.attachmentId === attachmentRef().id &&
      poolSourceKey() === sourceKey,
    acquire: {
      displayWidthCss: Number.isFinite(widthRaw) && widthRaw > 0 ? widthRaw : undefined,
      displayHeightCss: displayHeightForCard(),
      dpr: Number.isFinite(dprRaw) && dprRaw > 0 ? dprRaw : 1,
      originalWidth: original?.width,
      originalHeight: original?.height,
      allowPreview: true,
      preferredTier: preferred,
    },
  };
}

function schedulePreview(): void {
  // 每一代预览都从「没有解码失败」开始：换了附件 / 重试之后旧结论作废
  decodeFailed.value = false;
  const pooled = pooledPreview.value;
  // 另一条路径若有残留（切池 / 切换 shared 分支）：先清掉。不能把当前路径刚起的状态也清掉。
  if (pooled && (previewImage.url() || previewImage.loading() || previewImage.error())) previewImage.release();
  if (!pooled && (poolPreview.url() || poolPreview.loading() || poolPreview.error())) poolPreview.release();
  if (sharedImageCard.value) {
    // opt-in：图片交给共享缩略图 provider；释放旧路径可能已持有的 blob URL。
    if (previewImage.url() || previewImage.loading() || previewImage.error()) previewImage.release();
    return;
  }
  if (!plan.value.imagePreviewable || !plan.value.attachmentId) {
    // release 只在**确实持有东西**时才做（避免挂载时白通知一轮）
    if (pooled && (poolPreview.url() || poolPreview.loading() || poolPreview.error())) poolPreview.release();
    if (previewImage.url() || previewImage.loading() || previewImage.error()) previewImage.release();
    return;
  }
  const budget = {
    sizeBytes: plan.value.sizeBytes,
    sizeLimitBytes: plan.value.imageSizeLimitBytes || IMAGE_PREVIEW_MAX_BYTES,
  };
  if (pooled) {
    // 池化：shared 租约 + 新鲜度校验；仅显式重试发起的那一代带 forceRefresh（消费后复位）。
    // 不带 revalidate：正常封面复用允许池按 reuseFreshMs 的新鲜窗口直接命中（不额外发 verify）。
    const forceRefresh = pendingForceRefresh;
    pendingForceRefresh = false;
    // 显式重试：retryNonce 已改变来源 token → 状态机硬清理旧图并按新代次强制向服务端确认；
    // 普通状态变更（同来源 token）：保留旧合法 active，按新目标档位无闪烁切换。
    poolPreview.start(attachmentRef(), budget, pooledStartOptions(forceRefresh));
    return;
  }
  // 无池 / 旧 opt-in 未命中的既有路径：逐字保留原行为（fetchAttachmentContent + 自有 blob URL）。
  previewImage.start(attachmentRef(), budget);
}

const previewUrl = computed(() => (previewTick.value, activePreview.value.url()));
const previewError = computed(() => (previewTick.value, activePreview.value.error()));
const previewLoading = computed(() => (previewTick.value, activePreview.value.loading()));

/**
 * blob URL 只在**渲染之后**绑到 <img>：元素由 v-if="previewUrl" 控制，
 * 在状态回调里绑会撞上「元素还不存在」的竞态（这正是组件测试第一次抓到的 bug）。
 */
watch(
  previewUrl,
  (url) => {
    if (url) {
      if (thumb.value) thumb.value.setAttribute("src", url);
      if (coverImg.value) coverImg.value.setAttribute("src", url);
      return;
    }
    if (thumb.value) thumb.value.removeAttribute("src");
    if (coverImg.value) coverImg.value.removeAttribute("src");
  },
  { flush: "post" },
);

/** 缩略图位置的两句说明：加载中 / 不可用（含失败与超限），都不留空白。 */
const previewNote = computed(() => {
  if (sharedImageCard.value) return sharedSource.value ? "" : "正在读取缩略图…";
  if (previewLoading.value) return "正在读取缩略图…";
  return previewError.value ?? plan.value.unavailableReason;
});

// ---------------------------------------------------------------------------
// 封面变体的「解不开」与失败入口
//
// 图片**解码失败**（文件损坏 / 不是真正的图片）与「取字节失败 / 文件丢失 / 超限」是两回事，
// 但界面口径一致：说清真实原因，并给出**重试**（重走既有预览 blob 加载，不新建加载链路）、
// **查看原图**（既有 openAttachment）与**重新关联**（交给卡片）三个可用入口。
// ---------------------------------------------------------------------------

/** 原图片区域里要显示的状态：解码失败 > 取字节失败 / 超限 / 不可用 > 加载中。 */
const coverMessage = computed(() => {
  if (decodeFailed.value) return COVER_DECODE_FAILURE;
  if (previewUrl.value || sharedSource.value) return "";
  if (previewLoading.value || sharedLoading.value) return "正在读取图片…";
  return previewError.value ?? plan.value.unavailableReason;
});

/** 失败（不是加载中）时给三个可用入口；没有真附件时不给「重试 / 查看原图」这类假入口。 */
const coverFailed = computed(
  () => decodeFailed.value || (!previewUrl.value && !sharedSource.value && !previewLoading.value && !sharedLoading.value && Boolean(previewError.value)),
);
const coverActionsVisible = computed(() => coverFailed.value && (linked.value || decodeFailed.value));

/**
 * 重试：
 * - 旧 sharedImageCard opt-in：provider.refresh() 清失败态并重新排请求；不把失败永久拉黑；
 * - Phase 4A1 池化：先 pool.retryAttachment(id) 清该附件的 blocked/墓碑（若池实现提供），
 *   再以 forceRefresh 重新 acquire（池负责失效旧条目、向服务端重新确认/换新）；
 * - 无池 legacy：重走既有预览 blob 加载（在途请求由 attachmentPreview.ts 的 host 按附件 id 复用）。
 */
function retryPreview(): void {
  decodeFailed.value = false;
  if (sharedImageCard.value) {
    // 显式重试：provider.refresh() 清失败态并重新排请求；不把失败永久拉黑。
    try { sharedProvider?.refresh?.(); } catch { /* 调度器已释放 */ }
    sharedTick.value += 1;
    return;
  }
  if (pooledPreview.value) {
    const pool = props.imageResourcePool;
    const id = plan.value.attachmentId;
    try {
      if (pool && id && typeof pool.retryAttachment === "function") pool.retryAttachment(id);
    } catch { /* 池已释放：仍然尝试重新 acquire（会给出可读错误） */ }
    pendingForceRefresh = true;
    // retryNonce 参与 previewKey：递增后 watch(previewKey) 会调用一次 schedulePreview()（只一次，
    // 消费 pendingForceRefresh 并以新代次重取）。这里不能再直接调用 schedulePreview，否则同一轮
    // 会起两代 acquire（第一代被立刻 abort，池计数翻倍、forceRefresh 也被重置）。
    retryNonce.value += 1;
    return;
  }
  schedulePreview();
}

// ---------------------------------------------------------------------------
// 点一下：走既有 openAttachment（桌面原生 / 浏览器 blob），结果如实显示
// ---------------------------------------------------------------------------

const actionStatus = ref<{ tone: "busy" | "ok" | "error"; text: string } | null>(null);
const actionBusy = ref(false);

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

async function onOpen(): Promise<void> {
  if (!linked.value || actionBusy.value) return;
  const current = plan.value;
  if (current.action === "blocked" || current.action === "open_in_folder") {
    // 计划说这条路现在走不通：如实显示原因，不去执行一个注定报错的调用
    actionStatus.value = { tone: "error", text: current.openNote || "这个附件现在打不开" };
    return;
  }
  actionBusy.value = true;
  actionStatus.value = {
    tone: "busy",
    text: current.action === "reveal" ? "正在定位到文件夹…" : "正在打开「" + current.displayName + "」…",
  };
  try {
    const result = await runOpen.value(attachmentRef(), { desktop: desktop.value });
    actionStatus.value = { tone: "ok", text: result.note };
  } catch (error) {
    actionStatus.value = { tone: "error", text: "打不开：" + messageOf(error) };
  } finally {
    actionBusy.value = false;
  }
}

/**
 * 入口文案与**真实动作**一致：
 * reveal / open_in_folder → 在文件夹中显示；download → 下载副本；blocked → 无法打开；
 * action === "view" 且附件是可预览图片 → 「查看原图」；其余 view 保持「查看」。
 */
const actionText = computed(() => {
  const action = plan.value.action;
  if (action === "reveal" || action === "open_in_folder") return "在文件夹中显示";
  if (action === "download") return "下载副本";
  if (action === "blocked") return "无法打开（详见说明）";
  if (action === "view") return plan.value.imagePreviewable ? "查看原图" : "查看";
  if (action === "open") return "打开";
  return "查看";
});

/** 真点下去会发生什么（计划里那句），或者在文件夹中显示会调用哪个原生命令。 */
const actionWillDo = computed(() => {
  const current = plan.value;
  if (current.action === "reveal") return "点一下会调用「在文件夹中显示」，不会运行这个文件";
  if (current.action === "open_in_folder") return "先在卡片上重新关联文件，才能「在文件夹中显示」";
  return current.openNote;
});

/** 可读标签：动作 + 对象名 + 一句话说明（可执行类说明「不自动运行」）。 */
const actionAriaLabel = computed(() => {
  const current = plan.value;
  if (!linked.value) return current.actionLabel;
  // 标签说清「会做什么」；可执行类在「在文件夹中显示」这一路要写明不自动运行
  const what = actionText.value === "在文件夹中显示" ? "（不自动运行）" : "";
  return current.actionLabel + what + "：" + actionWillDo.value;
});

const usageNote = computed(() => {
  const current = plan.value;
  if (!linked.value) return "";
  if (current.action === "reveal") return current.openNote;
  if (current.action === "open_in_folder") return current.openNote;
  if (current.action === "blocked") return current.openNote;
  if (current.action === "open") return "用系统默认程序打开；不会复制或上传内容";
  return current.openNote;
});

/** 把 resident 缩略图直接画进 canvas（CSS 负责 size/contain；绘制像素等于档位真实尺寸）。 */
function drawSharedCanvasNow(): void {
  const image = sharedImage.value;
  if (!image) return;
  const element = props.variant === "cover" ? coverCanvas.value : thumbCanvas.value;
  if (!element) return;
  if (sharedDrawnSource === image.source && sharedDrawnWidth === image.width && sharedDrawnHeight === image.height) return;
  const ctx = element.getContext("2d");
  if (!ctx) return;
  try {
    if (element.width !== image.width) element.width = image.width;
    if (element.height !== image.height) element.height = image.height;
    if (typeof (ctx as unknown as { clearRect?: unknown }).clearRect === "function") {
      ctx.clearRect(0, 0, image.width, image.height);
    }
    ctx.drawImage(image.source, 0, 0, image.width, image.height);
    sharedDrawnSource = image.source;
    sharedDrawnWidth = image.width;
    sharedDrawnHeight = image.height;
  } catch { /* 图片失效 / 上下文丢失：不崩组件，下一通知重试 */ }
}
const thumbCanvas = ref<HTMLCanvasElement | null>(null);
const coverCanvas = ref<HTMLCanvasElement | null>(null);

watch(
  sharedImage,
  () => {
    // post：v-if 的 canvas 元素在本轮 DOM 更新后才存在；同一 source 不重复绘制。
    void nextTick(() => { drawSharedCanvasNow(); });
  },
  // immediate：provider 首帧已经 resident（同步命中缓存）时也必须在挂载后绘制一次。
  { flush: "post", immediate: true },
);
watch(
  () => props.variant,
  () => { void nextTick(() => { drawSharedCanvasNow(); }); },
  { flush: "post" },
);
watch(
  sharedIdentityKey,
  (next, previous) => {
    if (!previous || next === previous) return;
    // 换板 / 版本变化 / 换附件：取消本卡上一身份的租约与在途任务；新身份由计算属性重新取。
    try { sharedProvider?.cancelCard?.(String(props.cardId)); } catch { /* 已释放 */ }
    sharedTick.value += 1;
  },
);
watch(
  boardKey,
  (next, previous) => {
    if (next === previous) return;
    if (ownsSharedProvider && sharedProvider) {
      if (next) {
        try { sharedProvider.setBoard?.(next); } catch { /* 已释放 */ }
      } else {
        stopSharedSubscription();
        disposeOwnedSharedProvider();
      }
    }
    sharedTick.value += 1;
  },
);
watch(
  sharedImageCard,
  (active, wasActive) => {
    if (active) { ensureSharedSubscription(); sharedTick.value += 1; return; }
    if (wasActive) {
      stopSharedSubscription();
      try { sharedProvider?.cancelCard?.(String(props.cardId)); } catch { /* 已释放 */ }
      sharedDrawnSource = null;
      if (ownsSharedProvider) disposeOwnedSharedProvider();
      sharedTick.value += 1;
    }
  },
);

onMounted(() => {
  if (sharedImageCard.value) ensureSharedSubscription();
  // 首帧已有 resident source 时：等 canvas 挂载后立刻绘制。
  void nextTick(() => { drawSharedCanvasNow(); });
});

onBeforeUnmount(() => {
  // opt-in：先退订、取消本卡租约，再释放自建 provider；只由 Lead 拥有的共享 cache 不在这里 dispose。
  stopSharedSubscription();
  if (sharedListening && sharedProvider) {
    try { sharedProvider.cancelCard?.(String(props.cardId)); } catch { /* 已释放 */ }
  }
  sharedListening = false;
  disposeOwnedSharedProvider();
  sharedDrawnSource = null;
  // 卸载即释放：blob URL 不留给下一个页面（缩略图与「查看」用的是不同 URL，这里只管预览字节）
  // 两条路径都 release：池化路径会退订租约失效通知、释放租约、revoke 自有 URL（迟到的 acquire 结果也会立刻归还）。
  previewImage.release();
  poolPreview.release();
});
</script>

<template>
  <!--
    封面式（variant="cover"）：图片等比完整地铺在卡片上，文字退到上下两条**小条**里。
    这一层**不吃指针事件**（pointer-events: none）：卡片拖动 / 选中 / 双击手势照旧落在卡片上，
    只有按钮自己接事件。图片是装饰（aria-hidden + 空 alt）：卡片名由卡片头部承担，不在这里重复。
  -->
  <div
    v-if="attachKind && variant === 'cover'"
    class="card-cover"
    data-qio-fit
    :data-im="'card-cover'"
    :data-card-id="cardId"
    :data-state="linked ? 'linked' : 'unlinked'"
    :data-open-action="plan.action ?? 'none'"
    :data-preview-state="decodeFailed ? 'decode-failed' : (previewUrl || sharedSource) ? 'ready' : (previewLoading || sharedLoading) ? 'loading' : 'unavailable'"
  >
    <canvas
      v-if="sharedSource && !decodeFailed"
      ref="coverCanvas"
      class="cover-img cover-img-shared"
      aria-hidden="true"
      :width="sharedWidth"
      :height="sharedHeight"
      :data-im="'card-cover-img'"
      :data-card-id="cardId"
    ></canvas>
    <img
      v-else-if="previewUrl && !decodeFailed"
      ref="coverImg"
      class="cover-img"
      alt=""
      aria-hidden="true"
      draggable="false"
      :data-im="'card-cover-img'"
      :data-card-id="cardId"
      @error="onCoverDecodeError"
    />
    <!-- 解不开 / 取不到字节：原因落在**原图片区域**中间，并给出三个可用入口 -->
    <div v-if="coverFailed" class="cover-failed" :data-im="'card-cover-failed'">
      <p class="cover-reason" :data-im="'card-attachment-preview-state'">{{ coverMessage }}</p>
      <div v-if="coverActionsVisible" class="cover-actions">
        <button type="button" class="btn" :data-im="'card-cover-retry'" @click.stop="retryPreview">重试</button>
        <button
          v-if="linked"
          type="button"
          class="btn"
          :data-im="'card-cover-original'"
          :data-open-action="plan.action ?? 'none'"
          :disabled="actionBusy"
          @click.stop="onOpen"
        >{{ actionText }}</button>
        <button
          type="button"
          class="btn"
          :data-im="'card-cover-relink'"
          @click.stop="emit('relink-attachment')"
        >重新关联</button>
      </div>
    </div>
    <p
      v-else-if="!previewUrl && coverMessage"
      class="cover-loading"
      :data-im="'card-attachment-preview-state'"
    >{{ coverMessage }}</p>

    <!-- 底部一条小蒙版：说明与「查看原图」贴在这一条上（不再盖住半张图） -->
    <div class="cover-foot">
      <p
        v-if="actionStatus"
        class="cover-status"
        :class="'is-' + actionStatus.tone"
        :data-im="'card-attachment-open-status'"
        role="status"
      >{{ actionStatus.text }}</p>
      <div class="cover-foot-row">
        <p v-if="desc && !compact" class="cover-desc" :data-im="'card-cover-desc'" v-qio-tip="desc">{{ desc }}</p>
        <button
          v-if="linked && !coverFailed"
          type="button"
          class="btn cover-open"
          :data-im="'card-cover-open'"
          :data-card-id="cardId"
          :data-open-action="plan.action ?? 'none'"
          :aria-label="actionAriaLabel"
          :disabled="actionBusy"
          @click.stop="onOpen"
        >{{ actionText }}</button>
      </div>
    </div>
  </div>

  <div
    v-else-if="attachKind"
    class="card-attach-preview"
    data-qio-fit
    :class="{ compact }"
    :data-im="'card-attachment-preview'"
    :data-card-id="cardId"
    :data-state="linked ? 'linked' : 'unlinked'"
    :data-open-action="plan.action ?? 'none'"
  >
    <!-- 紧凑档不再重复关联状态：文件名与说明留在标题附近，这里只说「怎么外部打开」 -->
    <p
      v-if="!compact || !linked"
      class="attach-line"
      :class="linked ? 'is-linked' : 'is-missing'"
      :data-im="'card-attachment'"
    >{{ plan.statusText }}</p>

    <template v-if="linked">
      <div v-if="plan.imagePreviewable && !compact" class="thumb-box" :data-card-id="cardId">
        <canvas
          v-if="sharedSource"
          ref="thumbCanvas"
          class="thumb"
          role="img"
          :aria-label="'附件缩略图：' + plan.displayName"
          :width="sharedWidth"
          :height="sharedHeight"
          :data-im="'card-attachment-thumb'"
          :data-card-id="cardId"
        ></canvas>
        <img
          v-else-if="previewUrl"
          ref="thumb"
          class="thumb"
          :alt="'附件缩略图：' + plan.displayName"
          :data-im="'card-attachment-thumb'"
          :data-card-id="cardId"
        />
        <p class="thumb-note" :data-im="'card-attachment-preview-state'">{{ previewNote }}</p>
      </div>
      <p v-else-if="!compact" class="preview-note" :data-im="'card-attachment-preview-state'">{{ previewNote }}</p>

      <div class="actions">
        <button
          type="button"
          class="btn"
          :data-im="'card-attachment-open'"
          :data-card-id="cardId"
          :data-open-action="plan.action ?? 'none'"
          :aria-label="actionAriaLabel"
          :disabled="actionBusy"
          @click="onOpen"
        >{{ actionText }}</button>
      </div>
      <p v-if="usageNote && !compact" class="usage" :data-im="'card-attachment-open-note'">{{ usageNote }}</p>
      <p v-if="actionStatus" class="note" :class="'is-' + actionStatus.tone" :data-im="'card-attachment-open-status'" role="status">{{ actionStatus.text }}</p>
    </template>
  </div>
</template>

<style scoped>
/* 颜色一律走令牌；容器只负责排版，不抢卡片标题与连接点的位置（连接点在卡片四边，这里只占内容流） */
.card-attach-preview {
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  margin-top: var(--sp-2);
  min-width: 0;
  max-width: 100%;
  font-size: var(--fs-xs);
}
.attach-line {
  margin: 0;
  line-height: var(--lh-tight);
  overflow-wrap: anywhere;
}
.attach-line.is-linked { color: var(--text-secondary); }
.attach-line.is-missing { color: var(--text-muted); }
.thumb-box { display: flex; flex-direction: column; gap: var(--sp-1); min-width: 0; }
.thumb {
  display: block;
  max-width: 100%;
  /* 窄窗口里缩略图不能把卡片撑开：高度落在卡片正文区，超出由 .card-body 滚动接住 */
  max-height: 140px;
  width: auto;
  height: auto;
  object-fit: contain;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
}
.thumb-note, .preview-note, .usage, .note {
  margin: 0;
  line-height: var(--lh-tight);
  overflow-wrap: anywhere;
}
.thumb-note, .preview-note { color: var(--text-muted); }
.usage { color: var(--text-muted); }
.note.is-busy { color: var(--text-muted); }
.note.is-ok { color: var(--text-secondary); }
.note.is-error { color: var(--danger, var(--text-strong)); }
.actions { display: flex; flex-wrap: wrap; gap: var(--sp-2); align-items: center; }
/* 紧凑档：一行放得下「外部打开」，缩略图与大段说明都不再出现（主体是预览） */
.card-attach-preview.compact { margin-top: 0; }
.btn {
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--text-primary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  padding: 1px var(--sp-3);
  cursor: pointer;
}
.btn:hover { border-color: var(--border-strong); }
.btn:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
.btn:disabled { color: var(--text-muted); cursor: progress; }

/* --- 封面式：图片是**常态展示主体**（本轮：完整等比展示 + 小条蒙版） ------------------ */
/*
  这一层是**背景**：position: absolute 填满卡片（.card 本身是定位元素），
  border-radius: inherit 让它跟着卡片圆角；overflow: hidden 保证不产生任何滚动条；
  pointer-events: none 保证卡片拖动 / 选中 / 双击手势照旧落在卡片上，只有按钮自己接事件。
  留白用既有令牌 --bg-inset（图片比例与卡片不同时等比完整显示，四周留白）。
*/
.card-cover {
  position: absolute;
  inset: 0;
  z-index: 0;
  border-radius: inherit;
  overflow: hidden;
  pointer-events: none;
  background: var(--bg-inset);
}
.cover-img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  /* 等比完整显示：不拉伸、不裁切；卡片与图片比例不同时留白 */
  object-fit: contain;
  display: block;
  /* 图片层是背景：不吃指针事件（连接点 / 尺寸把手 / 工具栏不被它盖住），也不做原生拖动与选中 */
  pointer-events: none;
  user-select: none;
  -webkit-user-drag: none;
}
/* 共享缩略图 canvas：按真实档位像素绘制，用 CSS contain 居中且不拉伸（canvas 的 object-fit 不生效）。 */
.cover-img-shared {
  inset: auto;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: auto;
  height: auto;
  max-width: 100%;
  max-height: 100%;
}
/*
  失败 / 解不开：原因与可用入口落在**原图片区域**中间。
  文字只在自己身后带一条窄蒙版（token 派生，不写死色值），不再有覆盖整张图的大面积蒙版。
*/
.cover-failed {
  position: absolute;
  left: var(--sp-2);
  right: var(--sp-2);
  top: var(--sp-2);
  bottom: calc(var(--sp-2) + 54px);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--sp-2);
  text-align: center;
}
.cover-reason {
  margin: 0;
  max-width: 100%;
  padding: 2px var(--sp-2);
  border-radius: var(--qio-ui-radius);
  background: color-mix(in srgb, var(--bg-surface) 88%, transparent);
  font-size: var(--fs-xs);
  line-height: var(--lh-tight);
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.cover-actions { display: flex; flex-wrap: wrap; gap: var(--sp-2); justify-content: center; }
.cover-actions .btn { pointer-events: auto; }
.cover-loading {
  position: absolute;
  left: var(--sp-3);
  right: var(--sp-3);
  top: 50%;
  transform: translateY(-50%);
  margin: 0;
  padding: 2px var(--sp-2);
  border-radius: var(--qio-ui-radius);
  background: color-mix(in srgb, var(--bg-surface) 88%, transparent);
  font-size: var(--fs-xs);
  color: var(--text-muted);
  text-align: center;
  overflow-wrap: anywhere;
}
/*
  底部小条：一行真实说明 + 「查看原图」。
  蒙版只贴在这一条后面（linear-gradient 落在这一条的盒子里），卡片页脚另有一条自己的窄蒙版（BoardCard）。

  2026-10-15（用户要求「渐变的光晕放到卡片最下方」）：整条原来抬升
  `calc(var(--sp-2) + 22px)`，渐变到离卡片底边 30px 就没了，底边那条露出原图。
  现在把盒子贴到卡片最下沿（bottom: 0），把原来那段抬升改成等量的**下内边距** ——
  内容（说明 / 查看原图）位置一点没动，渐变（画在内边距盒里）却一直铺到卡片底边。
*/
.cover-foot {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  padding: var(--sp-1) var(--sp-3) calc(var(--sp-2) + 22px);
  background: linear-gradient(to top, color-mix(in srgb, var(--bg-surface) 92%, transparent), transparent);
  pointer-events: none;
}
.cover-foot-row { display: flex; align-items: center; gap: var(--sp-2); min-width: 0; }
.cover-desc {
  flex: 1 1 auto;
  min-width: 0;
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.cover-open { flex: none; margin-left: auto; pointer-events: auto; }
.cover-status {
  margin: 0;
  font-size: var(--fs-xs);
  line-height: var(--lh-tight);
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cover-status.is-busy { color: var(--text-muted); }
.cover-status.is-ok { color: var(--text-secondary); }
.cover-status.is-error { color: var(--danger, var(--text-strong)); }
</style>
