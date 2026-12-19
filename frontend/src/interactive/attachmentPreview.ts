/**
 * 板面卡片的「附件预览计划」（P2）。
 *
 * 契约：docs/interactive-mode-contract.md §14.1（拿到文件名 ≠ 读到正文）。
 * 这里只做两件事：
 * 1. **计划是纯的**：把卡片 meta（meta.file = {name, attachmentId, size}；2026-10-15 起只读 meta.file）
 *    翻成「能看见什么、点一下会发生什么、为什么不能」，可单测、不碰 DOM；
 * 2. **执行辅助不 import vue**：缩略图的 blob URL 生命周期（建 → 卸载 / 换附件时 revoke）
 *    与「点一下」到底走哪条既有链路（桌面 open / reveal，浏览器带认证 fetch + blob 新标签页）
 *    收在一处 —— 组件只负责渲染与接线，判断只有一份。
 *
 * 复用而不是重造（services/attachments 是唯一来源）：
 *   fetchAttachmentContent(id)    带认证 fetch 出 Blob
 *   openPlanFor(ref, {desktop})   这个附件在桌面 / 浏览器会怎么打开
 *   openAttachment(ref, opts)     真的去执行那个计划（可执行类降级为 reveal）
 *   openBlobInNewTab / humanSize / isDesktopShell / isExecutableName / isViewableName
 *
 * 诚实规则：
 *   * 没有 attachmentId → 没有预览、没有假按钮（unlinked）；
 *   * 可执行 / 脚本类 → 不自动运行，桌面端只「在文件夹中显示」并说明原因；
 *   * 浏览器 + 引用型（没有 QIO 副本）→ openAttachment 抛错，界面如实显示那句话；
 *   * 「已交给浏览器」不等于「已经打开」（noopener 下 window.open 返回 null），文案不谎报成功；
 *   * 超出缩略图上限时**不发起**请求，直接说清原因（预算是显示性能，不是不让你看）。
 */
import { humanSize, openPlanFor } from "../services/attachments";
import type { AttachmentRef } from "../services/attachments";
import {
  attachmentCardState,
  attachmentPreviewActionLabel,
  attachmentPreviewUnavailableReason,
} from "./materials";
import { isExecutableName, isViewableName } from "../services/attachments";
import type { CardKind } from "./types";
import type { ThumbnailTier } from "./render/thumbnailCache";

/**
 * 缩略图字节上限：超过就不发起 fetch。
 * 目的是显示性能与内存（渲染位图的内存约等于宽 × 高 × 4），不是「不让你看」——
 * 超限时如实显示原因，并保留「查看 / 打开」入口。
 */
export const IMAGE_PREVIEW_MAX_BYTES = 24_000_000;

/** 一次「点一下会发生什么」的类型（动作串与 AttachmentOpenAction 同名，便于对照）。 */
export type AttachmentPreviewAction =
  | "open"
  | "reveal"
  | "view"
  | "download"
  | "open_in_folder"
  | "blocked";

export interface AttachmentPreviewPlan {
  state: "linked" | "unlinked";
  /** meta 里的真实附件 id；没有就是空串 */
  attachmentId: string;
  displayName: string;
  sizeBytes: number | null;
  /** 卡片是图片类，且附件能安全渲染成缩略图（位图扩展名） */
  imagePreviewable: boolean;
  /** 缩略图的字节上限（拿不到 content 端点时，用卡片 meta 的 size 做预算） */
  imageSizeLimitBytes: number;
  /** 计划动作（"blocked" = 这个环境里没有可用的打开方式，例如浏览器里的引用型附件） */
  action: AttachmentPreviewAction | null;
  /** 点一下会发生什么（可读，含原因） */
  openNote: string;
  /** 缩略图不可用的原因；可预览时为空 */
  unavailableReason: string;
  /** 关联状态一行（meta 里有名字但没 id 时要说清「名字不等于正文」） */
  statusText: string;
  /** 按钮的可读标签（可执行类明确「在文件夹中显示」/「不自动运行」） */
  actionLabel: string;
}

/**
 * 可执行 / 脚本类与「可安全内联查看」这两份名单**只有一处来源**：services/attachments。
 * 这里显式绑定一次，保证预览计划与真正的打开计划（openPlanFor）用的是同一份判断 ——
 * 否则会出现「按钮说查看、点下去是下载」这种两套说法。
 */
const AVAILABILITY_LOOKUPS = { executable: isExecutableName, viewable: isViewableName };

/**
 * 从卡片 meta 算出预览计划（纯函数；desktop 显式传入 ——
 * 组件传 isDesktopShell() 的真实结果，测试传 true / false）。
 */
export function attachmentPreviewPlan(
  kind: CardKind | string,
  meta: Record<string, unknown> | null | undefined,
  options: { desktop: boolean },
): AttachmentPreviewPlan {
  const availability = attachmentCardState(meta, kind, AVAILABILITY_LOOKUPS);
  const actionLabel = attachmentPreviewActionLabel(availability, options.desktop);
  const unavailableReason = attachmentPreviewUnavailableReason(availability);

  if (availability.state !== "linked") {
    return {
      state: "unlinked",
      attachmentId: "",
      displayName: availability.name,
      sizeBytes: availability.size,
      imagePreviewable: false,
      imageSizeLimitBytes: IMAGE_PREVIEW_MAX_BYTES,
      action: null,
      openNote: "",
      unavailableReason,
      statusText: attachmentUnlinkedStatus(availability),
      actionLabel,
    };
  }

  const ref = attachmentRefForPreview(availability);
  const detail = previewActionDetail(ref, options.desktop);
  return {
    state: "linked",
    attachmentId: availability.attachmentId,
    displayName: ref.name,
    sizeBytes: availability.size,
    imagePreviewable: availability.imagePreviewable,
    imageSizeLimitBytes: IMAGE_PREVIEW_MAX_BYTES,
    action: detail.action,
    openNote: detail.note,
    unavailableReason,
    statusText:
      "已关联已保存的附件：" + (availability.name || "未命名附件") + sizeSuffix(availability.size),
    actionLabel,
  };
}

function attachmentUnlinkedStatus(availability: { name: string }): string {
  const name = availability.name;
  return name
    ? "还没有关联已保存的附件：卡片上只记着文件名「" + name + "」，QIO 读不到它的正文，也打不开它"
    : "还没有关联已保存的附件：QIO 读不到它的正文，也打不开它";
}

function sizeSuffix(size: number | null): string {
  return size && size > 0 ? "（" + humanSize(size) + "）" : "";
}

/**
 * 这个附件在这台机器上「点一下」会怎么打开 —— **判断复用 openPlanFor**，
 * 这里只补两句界面必须说清楚的话：
 *
 * * 桌面端 + 卡片没有本地路径：meta 里本来就没有 storedPath / sourcePath，
 *   不猜路径也不要一个点了会报错的按钮 —— 改为查看 QIO 保存的副本字节（带认证 fetch），
 *   并把「这条链路到底是什么」写进提示；
 * * 浏览器 + 引用型（没有 QIO 副本）：openPlanFor 给的是 blocked，界面如实显示原因，
 *   不给假入口。
 */
function previewActionDetail(
  ref: AttachmentRef,
  desktop: boolean,
): { action: AttachmentPreviewAction; note: string } {
  const plan = openPlanFor(ref, { desktop });
  if (plan.action === "reveal" || plan.action === "open") {
    return {
      action: plan.action,
      note: plan.action === "reveal" ? plan.reason : "已交给系统默认程序打开：「" + ref.name + "」",
    };
  }
  /**
   * 可执行 / 脚本类**优先**判断，而且不依赖本地路径：
   * 卡片 meta 里本来就没有 storedPath（那是附件行上的事实），
   * 如果照抄 openPlanFor 的「没有路径 → 按副本处理」，一个 .exe 会被说成「查看 / 下载」——
   * 与「绝不自动运行」的规则不一致。所以：
   *   桌面：没有路径就给 blocked，并让用户用卡片上的「重新关联」补上路径；
   *   浏览器：只能下载（要打开就在桌面端点）。
   */
  if (isExecutableName(ref.name)) {
    if (desktop) {
      return {
        action: "open_in_folder",
        note:
          "可执行 / 脚本类文件不自动运行；这张卡片上没有可定位的本地路径（meta 只记了附件 id）：" +
          "先在卡片上重新关联这个文件，就能用「在文件夹中显示」定位到它",
      };
    }
    return {
      action: "download",
      note: "可执行 / 脚本类文件不自动运行：浏览器里只能下载副本，要打开请在桌面端点「在文件夹中显示」",
    };
  }
  if (plan.action === "blocked") {
    return { action: "blocked", note: plan.reason };
  }
  if (plan.action === "download") {
    return { action: "download", note: plan.reason || "这种类型不内联查看：改为下载副本" };
  }
  return {
    action: "view",
    note:
      (desktop ? "卡片上没有本地路径：" : "") +
      "查看的是 QIO 保存的副本字节（带认证 fetch 后在浏览器新标签页打开；没有出现可能是弹窗被拦截，可改用下载）",
  };
}

/** 卡片 meta → 最小 AttachmentRef（只带上 meta 里**真实有**的事实，不伪造路径 / 状态）。 */
export function attachmentRefForPreview(availability: {
  attachmentId: string;
  name: string;
  size: number | null;
}): AttachmentRef {
  return {
    id: availability.attachmentId,
    name: availability.name || "未命名附件",
    sizeBytes: availability.size ?? 0,
    kind: "copy",
    display: "已保存副本",
    state: "ready",
    error: null,
  };
}

/**
 * 「点一下」本身**没有第二套实现**：组件直接调用既有 openAttachment（services/attachments），
 * 失败原样抛出、界面如实显示 —— 绝不把「打不开」说成「已打开」。
 * 这里不包一层转发函数：多一层只会多一种说法。
 */

// ---------------------------------------------------------------------------
// 执行辅助（不 import vue，可在纯函数测试里直接测）
// ---------------------------------------------------------------------------

/** 缩略图字节的取用口（组件把带认证 fetch 传进来，测试里换成假 Blob）。 */
export interface PreviewContentFetcher {
  (id: string): Promise<Blob>;
}

export interface PreviewBlobResult {
  url: string;
  /** 真实字节数（后端实际返回了多少，不是 meta 里记的） */
  bytes: number;
}

export interface PreviewBlobHost {
  /** 取字节并建 blob URL（并发 / 重复调用只取一次；按附件 id 缓存并复用）。 */
  load(ref: AttachmentRef): Promise<PreviewBlobResult | null>;
  /** 失败原因（成功后清空）。 */
  failure(): string | null;
  /** 释放当前 blob URL（重复调用安全）。 */
  revoke(): void;
}

/**
 * blob URL 的生命周期宿主：按附件 id 缓存，切换附件时释放上一个，卸载时释放当前的。
 *
 * 为什么要有它：板面上可能同时挂很多卡片，每次重渲染都新建 URL 会泄漏；
 * 这里把「什么时候建、什么时候 revoke」收成一个可测对象，组件只负责调用。
 */
export function createPreviewBlobHost(fetcher: PreviewContentFetcher): PreviewBlobHost {
  let objectUrl: string | null = null;
  let loadedFor: string | null = null;
  let loadedBytes = 0;
  let failureReason: string | null = null;
  /** 在途请求按附件 id 记：不同附件的请求不会互相顶掉（组件还有一层自己那代作废） */
  const inflight = new Map<string, Promise<PreviewBlobResult | null>>();

  function revoke() {
    if (!objectUrl) return;
    const url = objectUrl;
    objectUrl = null;
    try {
      URL.revokeObjectURL(url);
    } catch {
      /* 已经释放过就算了：释放失败不该影响界面 */
    }
  }

  return {
    async load(ref: AttachmentRef): Promise<PreviewBlobResult | null> {
      // 同一个附件已经有 URL：直接复用，不重复取字节、不重复建 URL
      if (ref.id && ref.id === loadedFor && objectUrl) {
        return { url: objectUrl, bytes: loadedBytes };
      }
      // 换了附件：先把上一个释放掉（同一时刻只持有一个 URL）
      if (loadedFor && ref.id !== loadedFor) {
        revoke();
        loadedFor = null;
        loadedBytes = 0;
      }
      const pending = inflight.get(ref.id);
      if (pending) return pending;
      const task = (async (): Promise<PreviewBlobResult | null> => {
        try {
          const blob = await fetcher(ref.id);
          const create = (URL as unknown as { createObjectURL?: (value: Blob) => string })
            .createObjectURL;
          if (typeof create !== "function") {
            failureReason = "这个环境不支持 Blob 缩略图（可以打开或下载副本）";
            return null;
          }
          revoke();
          objectUrl = create(blob);
          loadedFor = ref.id;
          loadedBytes = blob.size;
          failureReason = null;
          return { url: objectUrl, bytes: blob.size };
        } catch (err) {
          failureReason = err instanceof Error ? err.message : String(err);
          return null;
        } finally {
          inflight.delete(ref.id);
        }
      })();
      inflight.set(ref.id, task);
      return task;
    },
    failure() {
      return failureReason;
    },
    revoke,
  };
}

/**
 * Phase 4A1：池化共享图片来源（由组件把 pool.acquire 包成一个最小接口传进来）。
 * 纯模块本身不 import pool / 不 import vue：只认「租约形状」，便于单测与 legacy 兼容。
 */
export interface PreviewImageLeaseLike {
  readonly blob: Blob;
  readonly bytes: number;
  readonly invalidated: boolean;
  /** Phase 4A2：池给出的可信内容版本与表示（旧形状的假租约可以不带）。 */
  readonly contentVersion?: string;
  readonly representation?: { kind: "original" } | { kind: "preview"; tier: number; recipe?: string };
  readonly originalWidth?: number;
  readonly originalHeight?: number;
  readonly previewWidth?: number;
  readonly previewHeight?: number;
  readonly recipe?: string;
  release(): void;
  subscribeInvalidated?(cb: (reason: string) => void): () => void;
}

export interface PreviewImageAcquireOptions {
  /** 组件侧代次（用于日志/测试），池本身不认。 */
  attachmentId: string;
  purpose: "cover" | "detail";
  priority: "interactive" | "visible";
  /** 本消费者自己的字节上限（封面预算）；池必须按它判断是否发租约及是否保留条目。详情不得传封面 limit。 */
  sizeLimitBytes?: number;
  /** 显式重试时强制向服务端确认/换新。 */
  revalidate?: boolean;
  forceRefresh?: boolean;
  signal?: AbortSignal;
}

export interface PreviewImageAcquire {
  (options: PreviewImageAcquireOptions): Promise<PreviewImageLeaseLike>;
}

export interface PreviewImageState {
  /** 正在取字节 */
  loading(): boolean;
  /** 已就绪的 blob URL（未就绪时 null） */
  url(): string | null;
  /** 失败 / 不可用的原因（可读一句话；可用时 null） */
  error(): string | null;
  /** 释放（组件卸载、或同一个组件换了另一个附件时） */
  release(): void;
  /** 是否走池化路径（legacy 无池 = false） */
  pooled(): boolean;
}

/** 失效时给用户的统一可读原因（与组件文案一致；不假装自动恢复）。 */
export const PREVIEW_IMAGE_INVALIDATED_MESSAGE =
  "这张图片已失效：附件已变更、被移除或无法访问（可以重试）";

/** 回收池化租约 + 取消订阅（幂等；任何清理路径都必须调用）。 */
function releaseLease(lease: PreviewImageLeaseLike | null, unsubscribe: (() => void) | null): void {
  if (unsubscribe) {
    try {
      unsubscribe();
    } catch {
      /* 已释放的订阅 */
    }
  }
  if (!lease) return;
  try {
    lease.release();
  } catch {
    /* 释放失败不打断清理；租约 release 本身幂等 */
  }
}

export interface PreviewImageStartBudget {
  sizeBytes?: number | null;
  sizeLimitBytes: number;
}

export interface PreviewImageStartOptions {
  /** 池化路径：显式重试时强制向服务端确认并换新内容（默认 false；普通首显 / 复用由池自己的新鲜度规则决定）。 */
  forceRefresh?: boolean;
}

type boardSizeLimit = { bytes: number; limit: number };

/** 浏览器 / 池的取消错误：消费者主动取消不是失败，不写错误文案。 */
function isAbortName(err: unknown): boolean {
  return Boolean(err) && typeof err === "object" && (err as { name?: unknown }).name === "AbortError";
}

/**
 * 图片缩略图状态机（不 import vue）：超限**不请求**，失败如实报错，释放是显式的。
 *
 * 组件在 watch 里 re-run 时先 release 再 start，所以同一时刻只持有一个 blob URL。
 *
 * Phase 4A1：deps.acquireContent 存在时走**池化共享来源**（共享租约 + 失效通知 + 自有 Object URL），
 * 否则保持既有 legacy 字节 fetch 路径（行为不变，既有测试继续覆盖）。
 * 两条路径的预算文案 / 真实字节复核 / clearUrl / onUpdate 口径一致。
 */
export function createPreviewImageState(deps: {
  /** legacy 字节取用口（无池时使用；有 acquireContent 时不会调用）。 */
  fetchContent?: PreviewContentFetcher;
  /** Phase 4A1 池化来源（有池时由组件传入）：共享 / 校验 / 失效由池负责，本状态机只管自己的 URL。 */
  acquireContent?: PreviewImageAcquire;
  /**
   * 清掉 img.src 的引用（组件里是 removeAttribute）。
   * **url 不做成回调**：界面用的是 v-if + ref，元素要等这一版渲染之后才存在；
   * 由消费方 watch(url) 在渲染后 setAttribute，避免「回调时元素还不存在」的竞态。
   */
  clearUrl?(): void;
  /** 状态变化时通知一次（组件用它刷新模板） */
  onUpdate?(): void;
}): PreviewImageState & {
  start(ref: AttachmentRef, budget: PreviewImageStartBudget, options?: PreviewImageStartOptions): void;
} {
  const host = deps.fetchContent ? createPreviewBlobHost(deps.fetchContent) : null;
  let loading = false;
  let url: string | null = null;
  let error: string | null = null;
  let seq = 0;
  /** 当前持有的池化租约（legacy 路径恒为 null）。 */
  let activeLease: PreviewImageLeaseLike | null = null;
  let activeUnsubscribe: (() => void) | null = null;
  let activeController: AbortController | null = null;
  /** 本组件自己从租约 blob 建的 Object URL（与租约分离：同一 blob 被多张卡复用时各建各的）。 */
  let activeObjectUrl: string | null = null;

  function dropObjectUrl(): void {
    if (!activeObjectUrl) return;
    const target = activeObjectUrl;
    activeObjectUrl = null;
    try {
      URL.revokeObjectURL(target);
    } catch {
      /* 已经释放过就算了：释放失败不该影响界面 */
    }
  }

  /** 静默停掉当前这一代（交给 start 用）：不通知，避免一次 start 触发两轮渲染。 */
  function stop() {
    seq += 1;
    loading = false;
    url = null;
    error = null;
    deps.clearUrl?.();
    const ctrl = activeController;
    activeController = null;
    try {
      ctrl?.abort();
    } catch {
      /* 已中止 */
    }
    const lease = activeLease;
    const unsubscribe = activeUnsubscribe;
    activeLease = null;
    activeUnsubscribe = null;
    // 先退订，再归还租约（release 幂等；绝不能漏还，否则池的引用计数永远不归零）
    releaseLease(lease, unsubscribe);
    dropObjectUrl();
    host?.revoke();
  }

  function release() {
    stop();
    deps.onUpdate?.();
  }

  /** 池化租约失效：清掉 URL / 释放租约 / 写可读原因；不自动重试（由用户点重试）。 */
  function onLeaseInvalidated(mine: number, lease: PreviewImageLeaseLike, _reason: string): void {
    if (mine !== seq || activeLease !== lease) return; // 已经换过附件 / 已卸载 / 已处理过
    seq += 1; // 这一代彻底作废：之后任何迟到结果 / 重复通知都不再写入
    loading = false;
    url = null;
    activeLease = null;
    const unsubscribe = activeUnsubscribe;
    activeUnsubscribe = null;
    releaseLease(lease, unsubscribe);
    dropObjectUrl();
    deps.clearUrl?.();
    error = PREVIEW_IMAGE_INVALIDATED_MESSAGE;
    deps.onUpdate?.();
  }

  /** 取得租约之后的唯一落点：所有失败 / 过期分支都归还租约，只有成功分支留下自有 Object URL。 */
  function applyPooledLease(mine: number, lease: PreviewImageLeaseLike, budget: PreviewImageStartBudget): void {
    if (mine !== seq) {
      // 已经换过附件 / 已卸载 / 被释放：这次结果作废并立刻归还租约
      releaseLease(lease, null);
      return;
    }
    if (lease.invalidated) {
      loading = false;
      releaseLease(lease, null);
      error = PREVIEW_IMAGE_INVALIDATED_MESSAGE;
      deps.onUpdate?.();
      return;
    }
    const rawBytes = Number(lease.bytes);
    const realBytes = Number.isFinite(rawBytes) ? rawBytes : (lease.blob ? lease.blob.size : 0);
    if (realBytes > budget.sizeLimitBytes) {
      // meta 里的 size 缺了或过期：以**真实字节**为准再判一次，超限就立刻释放已读入的字节
      loading = false;
      error =
        "这个文件实际 " +
        humanSize(realBytes) +
        " 超过缩略图上限 " +
        humanSize(budget.sizeLimitBytes) +
        "：已停止生成缩略图并释放已读入的字节（可以打开或下载副本）";
      deps.clearUrl?.();
      releaseLease(lease, null);
      deps.onUpdate?.();
      return;
    }
    const create = (URL as unknown as { createObjectURL?: (value: Blob) => string }).createObjectURL;
    if (typeof create !== "function") {
      loading = false;
      releaseLease(lease, null);
      error = "这个环境不支持 Blob 缩略图（可以打开或下载副本）";
      deps.onUpdate?.();
      return;
    }
    let objectUrl: string;
    try {
      objectUrl = create(lease.blob);
    } catch (err) {
      // createObjectURL 抛错也必须归还租约，绝不泄漏引用计数
      loading = false;
      releaseLease(lease, null);
      error = err instanceof Error ? err.message : String(err);
      deps.onUpdate?.();
      return;
    }
    if (mine !== seq) {
      try {
        URL.revokeObjectURL(objectUrl);
      } catch {
        /* 已释放 */
      }
      releaseLease(lease, null);
      return;
    }
    activeLease = lease;
    activeObjectUrl = objectUrl;
    let unsubscribe: (() => void) | null = null;
    if (typeof lease.subscribeInvalidated === "function") {
      try {
        unsubscribe = lease.subscribeInvalidated((reason) => onLeaseInvalidated(mine, lease, reason));
      } catch {
        unsubscribe = null;
      }
    }
    if (activeLease !== lease) {
      // 订阅期间同步失效（onLeaseInvalidated 已经清理过全部资源）：补退订刚刚拿到的函数
      releaseLease(null, unsubscribe);
      return;
    }
    activeUnsubscribe = unsubscribe;
    if (lease.invalidated || mine !== seq) {
      // 租约在交给本组件前已被标记失效（未走回调）：同样按失效处理，不显示失效内容
      if (activeLease === lease) {
        activeLease = null;
        const pendingUnsubscribe = activeUnsubscribe;
        activeUnsubscribe = null;
        releaseLease(lease, pendingUnsubscribe);
        dropObjectUrl();
        deps.clearUrl?.();
        loading = false;
        url = null;
        if (mine === seq) {
          error = PREVIEW_IMAGE_INVALIDATED_MESSAGE;
          deps.onUpdate?.();
        }
      }
      return;
    }
    loading = false;
    url = objectUrl;
    error = null;
    deps.onUpdate?.();
  }

  function startPooled(ref: AttachmentRef, budget: PreviewImageStartBudget, mine: number, options?: PreviewImageStartOptions): void {
    const acquire = deps.acquireContent;
    if (!acquire) return;
    const forceRefresh = options?.forceRefresh === true;
    const controller = new AbortController();
    activeController = controller;
    loading = true;
    deps.onUpdate?.();
    let request: Promise<PreviewImageLeaseLike> | null = null;
    /** 池按每消费者上限/校验拒绝时必须保留可读文案：说清真实上限、已停止/未读取缩略图，并保留打开下载入口。 */
    // 池在发租约前就按本消费者 limit 拒绝且不保留，未进入本组件的缩略图生成；不要谎称已生成/已显示过。
    const sizeLimitMessage = (bytes: number, limit: number): string =>
      "这个文件实际 " + humanSize(bytes) + " 超过缩略图上限 " + humanSize(limit) +
      "：不生成缩略图，避免为了看一眼把整张位图读进内存（可以打开或下载副本）";
    const readLimitError = (err: unknown): boardSizeLimit | null => {
      if (!err || typeof err !== "object") return null;
      const bag = err as { code?: unknown; bytes?: unknown; limit?: unknown; name?: unknown };
      if (bag.code !== "size_limit" && bag.name !== "BoardImageSizeLimitError") return null;
      if (typeof bag.bytes !== "number" || typeof bag.limit !== "number") return null;
      return { bytes: bag.bytes, limit: bag.limit };
    };
    const readableError = (err: unknown): string => {
      const limited = readLimitError(err);
      if (limited) return sizeLimitMessage(limited.bytes, limited.limit);
      return err instanceof Error ? err.message : String(err);
    };
    try {
      request = acquire({
        attachmentId: ref.id,
        purpose: "cover",
        priority: "visible",
        signal: controller.signal,
        forceRefresh,
        revalidate: forceRefresh,
        sizeLimitBytes: budget.sizeLimitBytes,
      });
    } catch (err) {
      if (mine === seq) {
        if (activeController === controller) activeController = null;
        loading = false;
        error = readableError(err);
        deps.onUpdate?.();
      }
      return;
    }
    if (!request) return;
    void Promise.resolve(request).then(
      (lease) => {
        if (activeController === controller) activeController = null;
        applyPooledLease(mine, lease, budget);
      },
      (err) => {
        if (activeController === controller) activeController = null;
        if (mine !== seq) return; // 已经换过附件 / 已卸载：这次失败作废
        loading = false;
        if (isAbortName(err)) return; // 消费者取消不是失败，不显示错误
        error = readableError(err);
        deps.onUpdate?.();
      },
    );
  }

  function start(
    ref: AttachmentRef,
    budget: PreviewImageStartBudget,
    options?: PreviewImageStartOptions,
  ): void {
    stop();
    const mine = seq;
    const size = typeof budget.sizeBytes === "number" ? budget.sizeBytes : null;
    if (size !== null && size > budget.sizeLimitBytes) {
      // 超限不发请求：如实说原因（不是失败，是预算）
      error =
        "这个文件 " +
        humanSize(size) +
        " 超过缩略图上限 " +
        humanSize(budget.sizeLimitBytes) +
        "：不生成缩略图，避免为了看一眼把整张位图读进内存（可以打开或下载副本）";
      deps.onUpdate?.();
      return;
    }
    if (deps.acquireContent) {
      startPooled(ref, budget, mine, options);
      return;
    }
    if (!host) {
      error = "缩略图加载失败（原因未说明）";
      deps.onUpdate?.();
      return;
    }
    const legacyHost = host;
    loading = true;
    deps.onUpdate?.();
    void legacyHost.load(ref).then((next) => {
      if (mine !== seq) return; // 已经换过附件 / 已卸载：这次结果作废（blob 由 host 管）
      loading = false;
      url = null;
      if (!next) {
        error = legacyHost.failure() ?? "缩略图加载失败（原因未说明）";
        deps.onUpdate?.();
        return;
      }
      if (next.bytes > budget.sizeLimitBytes) {
        // meta 里的 size 缺了或过期：以**真实字节**为准再判一次，超限就立刻释放已读入的字节
        error =
          "这个文件实际 " +
          humanSize(next.bytes) +
          " 超过缩略图上限 " +
          humanSize(budget.sizeLimitBytes) +
          "：已停止生成缩略图并释放已读入的字节（可以打开或下载副本）";
        deps.clearUrl?.();
        legacyHost.revoke();
        deps.onUpdate?.();
        return;
      }
      url = next.url;
      error = null;
      deps.onUpdate?.();
    });
  }

  return {
    loading() {
      return loading;
    },
    url() {
      return url;
    },
    error() {
      return error;
    },
    release,
    start,
    pooled() {
      return Boolean(deps.acquireContent);
    },
  };
}

// ---------------------------------------------------------------------------
// [Phase 4A2] 池化封面：无闪烁清晰度切换状态机
//
// 与 legacy 的 createPreviewImageState 分开：legacy 路径保持原有行为；池化路径在
// 「同一来源的清晰度重选」时保留旧合法 active 图（activeLease/activeUrl），新档位先进入
// pending（pendingLease/pendingUrl）：真实解码成功 → 再次确认身份/代次 → 原子切换显示来源 →
// 新图接管显示后再释放旧 URL 与旧租约。附件切换/失效/卸载/换池立即清理 active 与 pending。
// 每个 Object URL 与租约只在 disposeEntry 里 revoke/release 一次（cleaned 幂等标记）。
// ---------------------------------------------------------------------------

/** 组件发出的图片来源事实（image-source-facts）。 */
export type PreviewImageRepresentation =
  | { kind: "original" }
  | { kind: "preview"; tier: number; recipe?: string };

export interface ImageSourceFacts {
  attachmentId: string;
  contentVersion: string;
  representation: PreviewImageRepresentation;
  originalWidth?: number;
  originalHeight?: number;
  previewWidth?: number;
  previewHeight?: number;
  recipe?: string;
}

export interface PooledPreviewAcquireOptions extends PreviewImageAcquireOptions {
  displayWidthCss?: number;
  displayHeightCss?: number;
  dpr?: number;
  originalWidth?: number;
  originalHeight?: number;
  allowPreview?: boolean;
  preferredTier?: ThumbnailTier;
}

/** 期望的有效表示：与当前 active 表示一致时直接复用，不重复 acquire / 解码。 */
export type PreviewImageTarget = { kind: "original" } | { kind: "preview"; tier: number };

export interface PooledPreviewStartOptions extends PreviewImageStartOptions {
  /** 来源 token（附件 + 路径 + 池代次 + 重试代次）；变化即硬清理旧图。 */
  sourceKey: string;
  /** 旧图解码失败等场景不允许保留旧 active。 */
  retainActive?: boolean;
  /** 本次 acquire 追加的 A2 参数（尺寸 / 原图尺寸 / allowPreview / preferredTier）。 */
  acquire?: Omit<
    PooledPreviewAcquireOptions,
    "attachmentId" | "purpose" | "priority" | "signal" | "sizeLimitBytes" | "forceRefresh" | "revalidate"
  >;
  effectiveTarget?: PreviewImageTarget;
  /** 原子切换前的最终确认（当前卡片/附件/版本/池代次/未卸载）。返回 false 则丢弃 pending。 */
  confirm?: () => boolean;
}

export interface PreviewPooledImageState extends PreviewImageState {
  start(ref: AttachmentRef, budget: PreviewImageStartBudget, options?: PooledPreviewStartOptions): void;
  /** 指定来源 token 当前有效的 active 表示；来源不一致 / 无 active 返回 null。 */
  activeRepresentation(sourceKey?: string): PreviewImageRepresentation | null;
}

function safeRevokeObjectUrl(url: string | null): void {
  if (!url) return;
  try {
    URL.revokeObjectURL(url);
  } catch {
    /* 已经释放过 / 环境不支持：释放失败不影响清理 */
  }
}

function releaseLeaseSafely(lease: PreviewImageLeaseLike | null): void {
  if (!lease) return;
  try {
    lease.release();
  } catch {
    /* release 幂等；失败不打断清理 */
  }
}

function positivePixel(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value > 0 && Math.round(value) === value ? value : undefined;
}

function representationOfLease(lease: PreviewImageLeaseLike): PreviewImageRepresentation {
  const raw = lease.representation as unknown;
  if (raw && typeof raw === "object" && (raw as { kind?: unknown }).kind === "preview") {
    const bag = raw as { tier?: unknown; recipe?: unknown };
    if (typeof bag.tier === "number" && Number.isFinite(bag.tier) && bag.tier > 0) {
      const recipe = typeof bag.recipe === "string" && bag.recipe
        ? bag.recipe
        : (typeof lease.recipe === "string" && lease.recipe ? lease.recipe : undefined);
      return recipe ? { kind: "preview", tier: bag.tier, recipe } : { kind: "preview", tier: bag.tier };
    }
  }
  return { kind: "original" };
}

function factsForLease(attachmentId: string, lease: PreviewImageLeaseLike, representation: PreviewImageRepresentation): ImageSourceFacts {
  const contentVersion = typeof lease.contentVersion === "string" ? lease.contentVersion : "";
  if (representation.kind === "preview") {
    const facts: ImageSourceFacts = {
      attachmentId,
      contentVersion,
      representation: representation.recipe
        ? { kind: "preview", tier: representation.tier, recipe: representation.recipe }
        : { kind: "preview", tier: representation.tier },
    };
    const originalWidth = positivePixel(lease.originalWidth);
    const originalHeight = positivePixel(lease.originalHeight);
    const previewWidth = positivePixel(lease.previewWidth);
    const previewHeight = positivePixel(lease.previewHeight);
    if (originalWidth !== undefined) facts.originalWidth = originalWidth;
    if (originalHeight !== undefined) facts.originalHeight = originalHeight;
    if (previewWidth !== undefined) facts.previewWidth = previewWidth;
    if (previewHeight !== undefined) facts.previewHeight = previewHeight;
    const recipe = typeof lease.recipe === "string" && lease.recipe ? lease.recipe : representation.recipe;
    if (recipe) facts.recipe = recipe;
    return facts;
  }
  return { attachmentId, contentVersion, representation: { kind: "original" } };
}

function targetMatchesRepresentation(current: PreviewImageRepresentation, target: PreviewImageTarget): boolean {
  if (target.kind === "original") return current.kind === "original";
  return current.kind === "preview" && current.tier === target.tier;
}

/**
 * 真实解码一个 Object URL：优先用 new Image() + decode()；无 decode 的旧浏览器退回 onload/onerror。
 * jsdom 测试通过替换全局 Image 控制 decode 的完成 / 失败；首次加载不经过这里（保持 A1 立即绑定行为）。
 */
export function decodeImageObjectUrl(objectUrl: string): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    if (typeof Image === "undefined") {
      resolve(true);
      return;
    }
    let image: HTMLImageElement;
    try {
      image = new Image();
    } catch {
      resolve(false);
      return;
    }
    let done = false;
    const finish = (ok: boolean) => {
      if (done) return;
      done = true;
      try {
        image.onload = null;
        image.onerror = null;
      } catch {
        /* 只读实现 */
      }
      resolve(ok);
    };
    image.onload = () => {
      if (typeof image.decode === "function") {
        Promise.resolve().then(() => image.decode()).then(
          () => finish(true),
          () => finish(false),
        );
      } else {
        finish(true);
      }
    };
    image.onerror = () => finish(false);
    try {
      image.src = objectUrl;
    } catch {
      finish(false);
      return;
    }
    if (typeof image.decode === "function") {
      // 浏览器 decode() 会等待该 src 真正解码完成（仅创建 URL / 挂 src 不算解码完成）。
      Promise.resolve().then(() => image.decode()).then(
        () => finish(true),
        () => finish(false),
      );
    }
  });
}

type PooledEntry = {
  lease: PreviewImageLeaseLike | null;
  bytes: number;
  url: string | null;
  unsubscribe: (() => void) | null;
  cleaned: boolean;
  invalidated: boolean;
  sourceKey: string;
  representation: PreviewImageRepresentation;
  facts: ImageSourceFacts;
};

export function createPooledPreviewImageState(deps: {
  acquireContent: (options: PooledPreviewAcquireOptions) => Promise<PreviewImageLeaseLike>;
  decode?: (objectUrl: string) => Promise<boolean>;
  clearUrl?(): void;
  onUpdate?(): void;
  /** 当前 active 接管显示 / 清空时通知（null = 当前无可信图片来源）。 */
  onFacts?: (facts: ImageSourceFacts | null) => void;
  /** 新图绑定到 <img> 之后的确认（组件里是 nextTick 链）；解析后才释放旧 URL / 旧租约。 */
  afterSwap?: (objectUrl: string) => Promise<void> | void;
}): PreviewPooledImageState {
  let seq = 0;
  let loading = false;
  let error: string | null = null;
  let active: PooledEntry | null = null;
  let pending: PooledEntry | null = null;
  const retiring: PooledEntry[] = [];
  let controller: AbortController | null = null;

  function emitFacts(facts: ImageSourceFacts | null): void {
    try {
      deps.onFacts?.(facts);
    } catch {
      /* 订阅方异常不影响图片状态机 */
    }
  }

  function abortPendingController(): void {
    const current = controller;
    controller = null;
    if (!current) return;
    try {
      current.abort();
    } catch {
      /* 已中止 */
    }
  }

  /** 每个 entry 的唯一释放点：退订 → revoke URL → release 租约；cleaned 保证恰好一次。 */
  function disposeEntry(entry: PooledEntry | null): void {
    if (!entry || entry.cleaned) return;
    entry.cleaned = true;
    const unsubscribe = entry.unsubscribe;
    entry.unsubscribe = null;
    if (unsubscribe) {
      try {
        unsubscribe();
      } catch {
        /* 已释放的订阅 */
      }
    }
    const url = entry.url;
    entry.url = null;
    safeRevokeObjectUrl(url);
    const lease = entry.lease;
    entry.lease = null;
    releaseLeaseSafely(lease);
  }

  function activeUsable(): boolean {
    return Boolean(active && !active.cleaned && !active.invalidated && active.url && active.lease && !active.lease.invalidated);
  }

  function handleActiveInvalidated(entry: PooledEntry): void {
    if (active !== entry) {
      // 回调在接管之前同步到达：只清理这一项，由接管路径再决定错误状态。
      disposeEntry(entry);
      return;
    }
    // 附件删除 / 权限失效 / 来源失效：立即停用旧图并释放全部 active / pending URL 与租约。
    seq += 1;
    abortPendingController();
    active = null;
    if (pending) {
      const doomedPending = pending;
      pending = null;
      disposeEntry(doomedPending);
    }
    for (const old of retiring.splice(0)) disposeEntry(old);
    disposeEntry(entry);
    loading = false;
    error = PREVIEW_IMAGE_INVALIDATED_MESSAGE;
    emitFacts(null);
    deps.clearUrl?.();
    deps.onUpdate?.();
  }

  function handleEntryInvalidated(entry: PooledEntry): void {
    if (entry.cleaned) return;
    entry.invalidated = true;
    if (pending === entry) {
      pending = null;
      disposeEntry(entry);
      loading = false;
      if (!activeUsable()) {
        if (active && !active.cleaned) {
          // active 也失效但回调未处理：按 active 失效收口（清理全部并显示可读错误）。
          handleActiveInvalidated(active);
          return;
        }
        error = PREVIEW_IMAGE_INVALIDATED_MESSAGE;
        emitFacts(null);
        deps.clearUrl?.();
      }
      deps.onUpdate?.();
      return;
    }
    if (active === entry) {
      handleActiveInvalidated(entry);
      return;
    }
    const index = retiring.indexOf(entry);
    if (index >= 0) {
      retiring.splice(index, 1);
      disposeEntry(entry);
    }
  }

  function attachInvalidation(entry: PooledEntry): void {
    const lease = entry.lease;
    if (!lease || typeof lease.subscribeInvalidated !== "function") return;
    let firedSynchronously = false;
    try {
      const unsubscribe = lease.subscribeInvalidated(() => {
        firedSynchronously = true;
        entry.invalidated = true;
        handleEntryInvalidated(entry);
      });
      entry.unsubscribe = typeof unsubscribe === "function" ? unsubscribe : null;
    } catch {
      entry.unsubscribe = null;
    }
    if (firedSynchronously) entry.invalidated = true;
  }

  function overLimitMessage(bytes: number, limit: number, generated: boolean): string {
    if (generated) {
      return "这个文件实际 " + humanSize(bytes) + " 超过缩略图上限 " + humanSize(limit) +
        "：已停止生成缩略图并释放已读入的字节（可以打开或下载副本）";
    }
    return "这个文件实际 " + humanSize(bytes) + " 超过缩略图上限 " + humanSize(limit) +
      "：不生成缩略图，避免为了看一眼把整张位图读进内存（可以打开或下载副本）";
  }

  function failCurrent(errorMessage: string, budgetError: boolean): void {
    // 未进入 pending 的失败（acquire 拒绝 / 无效租约 / size / URL 失败）。
    loading = false;
    if (activeUsable()) {
      // 旧图仍合法：保留旧图不空白、不显示错误。
      error = null;
      deps.onUpdate?.();
      return;
    }
    error = errorMessage;
    emitFacts(null);
    deps.clearUrl?.();
    void budgetError;
    deps.onUpdate?.();
  }

  function handleRequestError(mine: number, err: unknown): void {
    if (mine !== seq) return; // 旧代次 / 已被取代 / 已卸载：忽略（租约由迟到成功分支归还）
    controller = null;
    if (isAbortName(err)) {
      // 消费者取消：不写错误文案；若此时已无旧图则保持 loading=false 的静默。
      loading = false;
      deps.onUpdate?.();
      return;
    }
    // 池按消费者字节上限在发租约前拒绝（例如真实字节超限 / 预览 Blob 超限）：沿用 A1 既有「不生成缩略图」文案。
    if (err && typeof err === "object") {
      const bag = err as { code?: unknown; name?: unknown; bytes?: unknown; limit?: unknown };
      if ((bag.code === "size_limit" || bag.name === "BoardImageSizeLimitError" || bag.name === "BoardImagePreviewSizeLimitError") &&
          typeof bag.bytes === "number" && typeof bag.limit === "number") {
        const message = "这个文件实际 " + humanSize(bag.bytes) + " 超过缩略图上限 " + humanSize(bag.limit) +
          "：不生成缩略图，避免为了看一眼把整张位图读进内存（可以打开或下载副本）";
        failCurrent(message, true);
        return;
      }
    }
    const readable = err instanceof Error ? err.message : String(err);
    failCurrent(readable, false);
  }

  function handleLease(
    mine: number,
    attachmentId: string,
    sourceKey: string,
    lease: PreviewImageLeaseLike | null,
    budget: PreviewImageStartBudget,
    confirm: (() => boolean) | undefined,
    desiredTarget: PreviewImageTarget | undefined,
  ): void {
    if (controller && mine === seq) controller = null;
    if (mine !== seq) {
      releaseLeaseSafely(lease);
      return;
    }
    if (!lease || typeof lease !== "object" || typeof lease.release !== "function") {
      handleRequestError(mine, new Error("图片租约无效"));
      return;
    }
    if (lease.invalidated) {
      releaseLeaseSafely(lease);
      loading = false;
      if (activeUsable()) {
        error = null;
        deps.onUpdate?.();
        return;
      }
      error = PREVIEW_IMAGE_INVALIDATED_MESSAGE;
      emitFacts(null);
      deps.clearUrl?.();
      deps.onUpdate?.();
      return;
    }
    const rawBytes = Number(lease.bytes);
    const realBytes = Number.isFinite(rawBytes) ? rawBytes : (lease.blob ? lease.blob.size : 0);
    if (realBytes > budget.sizeLimitBytes) {
      releaseLeaseSafely(lease);
      const message = overLimitMessage(realBytes, budget.sizeLimitBytes, true);
      if (activeUsable()) {
        error = null;
        loading = false;
        deps.onUpdate?.();
      } else {
        failCurrent(message, true);
      }
      return;
    }
    const representation = representationOfLease(lease);
    const keepOld = activeUsable();
    if (keepOld && representation.kind === "original" && desiredTarget?.kind === "preview") {
      // 预览 202 pending / 非终态失败后池合法回退原图：旧预览仍合法时保留旧图（不降级、不闪烁），
      // 归还本次回退租约；等下一次稳定 revision / 重试时再按池规则重试预览。
      releaseLeaseSafely(lease);
      loading = false;
      error = null;
      deps.onUpdate?.();
      return;
    }
    if (keepOld && active && targetMatchesRepresentation(active.representation, representation as PreviewImageTarget)) {
      // 同有效资源命中（例如回退原图仍是同一个原图）：不重复建 URL / 解码 / 切换，直接归还新租约。
      releaseLeaseSafely(lease);
      loading = false;
      error = null;
      deps.onUpdate?.();
      return;
    }
    const create = (URL as unknown as { createObjectURL?: (value: Blob) => string }).createObjectURL;
    if (typeof create !== "function") {
      releaseLeaseSafely(lease);
      failCurrent("这个环境不支持 Blob 缩略图（可以打开或下载副本）", false);
      return;
    }
    let objectUrl: string;
    try {
      objectUrl = create(lease.blob);
    } catch (err) {
      releaseLeaseSafely(lease);
      failCurrent(err instanceof Error ? err.message : String(err), false);
      return;
    }
    if (mine !== seq) {
      safeRevokeObjectUrl(objectUrl);
      releaseLeaseSafely(lease);
      return;
    }
    const entry: PooledEntry = {
      lease,
      bytes: realBytes,
      url: objectUrl,
      unsubscribe: null,
      cleaned: false,
      invalidated: false,
      sourceKey,
      representation,
      facts: factsForLease(attachmentId, lease, representation),
    };
    if (keepOld) {
      // 升/降档请求：旧合法 active 继续显示；新 URL/租约先作为 pending，解码完成并确认后才切换。
      pending = entry;
      attachInvalidation(entry);
      if (entry.invalidated || entry.cleaned || pending !== entry) return;
      const decode = deps.decode ?? decodeImageObjectUrl;
      let decoded: Promise<boolean>;
      try {
        decoded = Promise.resolve(decode(objectUrl));
      } catch {
        decoded = Promise.resolve(false);
      }
      void decoded.then(
        (ok) => handleDecoded(mine, entry, ok === true, confirm),
        () => handleDecoded(mine, entry, false, confirm),
      );
      return;
    }
    // 首次加载 / 无旧合法图：保持 A1 行为，租约到达立即成为 active 并显示（不经过解码门）。
    if (active && active !== entry) {
      const stale = active;
      active = null;
      disposeEntry(stale);
    }
    for (const old of retiring.splice(0)) disposeEntry(old);
    active = entry;
    attachInvalidation(entry);
    if (entry.invalidated || entry.cleaned || active !== entry) return;
    loading = false;
    error = null;
    emitFacts(entry.facts);
    deps.onUpdate?.();
  }

  function handleDecoded(mine: number, entry: PooledEntry, ok: boolean, confirm?: () => boolean): void {
    if (entry.cleaned) return; // 已被取代 / 失效 / 卸载清理：资源已经释放
    if (mine !== seq || pending !== entry) {
      if (active !== entry) disposeEntry(entry);
      return;
    }
    if (entry.invalidated || entry.lease?.invalidated) {
      pending = null;
      disposeEntry(entry);
      loading = false;
      if (!activeUsable()) {
        error = PREVIEW_IMAGE_INVALIDATED_MESSAGE;
        emitFacts(null);
        deps.clearUrl?.();
      }
      deps.onUpdate?.();
      return;
    }
    if (!ok) {
      // 新档位解不开：丢弃 pending 的 URL 与租约，旧合法 active 继续显示（不空白、不报错）。
      pending = null;
      disposeEntry(entry);
      loading = false;
      if (!activeUsable()) {
        error = "这张图片解不开：文件可能已损坏，或它不是真正的图片";
        emitFacts(null);
        deps.clearUrl?.();
      }
      deps.onUpdate?.();
      return;
    }
    // 原子切换前最终确认：当前卡片 / 附件 / 版本 / 池代次 / 未卸载（由组件注入）。
    if (typeof confirm === "function") {
      let valid = false;
      try {
        valid = confirm() === true;
      } catch {
        valid = false;
      }
      if (!valid) {
        if (pending === entry) {
          pending = null;
          disposeEntry(entry);
        }
        return;
      }
    }
    if (mine !== seq || pending !== entry) return;
    const old = active;
    pending = null;
    active = entry;
    if (old && old !== entry) retiring.push(old);
    loading = false;
    error = null;
    emitFacts(entry.facts);
    deps.onUpdate?.();
    // 新 URL 已通过状态更新绑定到 <img>；等组件确认接管（nextTick）后再释放旧 URL / 旧租约。
    void (async () => {
      try {
        await deps.afterSwap?.(entry.url ?? "");
      } catch {
        /* 接管确认失败也仍需释放旧资源 */
      }
      if (old && old !== entry) {
        const index = retiring.indexOf(old);
        if (index >= 0) {
          retiring.splice(index, 1);
          disposeEntry(old);
        }
      }
    })();
  }

  function start(ref: AttachmentRef, budget: PreviewImageStartBudget, options?: PooledPreviewStartOptions): void {
    const sourceKey = typeof options?.sourceKey === "string" ? options.sourceKey : ref.id;
    const retainRequested = options?.retainActive !== false;
    const keepActive = retainRequested && activeUsable() && Boolean(active && active.sourceKey === sourceKey);
    const mine = ++seq;
    abortPendingController();
    if (pending) {
      const doomedPending = pending;
      pending = null;
      disposeEntry(doomedPending);
    }
    if (!keepActive) {
      if (active) {
        const old = active;
        active = null;
        disposeEntry(old);
      }
      for (const old of retiring.splice(0)) disposeEntry(old);
      loading = false;
      error = null;
      emitFacts(null);
      deps.clearUrl?.();
    } else {
      error = null;
    }
    const size = typeof budget.sizeBytes === "number" ? budget.sizeBytes : null;
    if (size !== null && size > budget.sizeLimitBytes) {
      // 超出预算不发起新请求；有旧合法图则继续显示旧图，否则如实说明原因。
      if (!activeUsable()) {
        loading = false;
        error = overLimitMessage(size, budget.sizeLimitBytes, false);
      }
      deps.onUpdate?.();
      return;
    }
    if (keepActive && active && options?.effectiveTarget && targetMatchesRepresentation(active.representation, options.effectiveTarget)) {
      // 同有效资源命中（清晰度代次变化但目标档位/表示未变）：不重新 acquire、不重新解码、不重建 URL。
      loading = false;
      error = null;
      deps.onUpdate?.();
      return;
    }
    const abort = new AbortController();
    controller = abort;
    loading = !keepActive;
    deps.onUpdate?.();
    const acquireOptions: PooledPreviewAcquireOptions = {
      ...(options?.acquire ?? {}),
      attachmentId: ref.id,
      purpose: "cover",
      priority: "visible",
      signal: abort.signal,
      forceRefresh: options?.forceRefresh === true,
      revalidate: options?.forceRefresh === true,
      sizeLimitBytes: budget.sizeLimitBytes,
    };
    let request: Promise<PreviewImageLeaseLike>;
    try {
      request = Promise.resolve(deps.acquireContent(acquireOptions));
    } catch (err) {
      handleRequestError(mine, err);
      return;
    }
    void request.then(
      (lease) => handleLease(mine, ref.id, sourceKey, lease, budget, options?.confirm, options?.effectiveTarget),
      (err) => handleRequestError(mine, err),
    );
  }

  function release(): void {
    seq += 1;
    abortPendingController();
    if (pending) {
      const doomedPending = pending;
      pending = null;
      disposeEntry(doomedPending);
    }
    if (active) {
      const old = active;
      active = null;
      disposeEntry(old);
    }
    for (const old of retiring.splice(0)) disposeEntry(old);
    loading = false;
    error = null;
    emitFacts(null);
    deps.clearUrl?.();
    deps.onUpdate?.();
  }

  return {
    start,
    release,
    loading() {
      return activeUsable() ? false : loading;
    },
    url() {
      return active && !active.cleaned && !active.invalidated ? active.url : null;
    },
    error() {
      return activeUsable() ? null : error;
    },
    pooled() {
      return true;
    },
    activeRepresentation(sourceKey?: string) {
      if (!active || active.cleaned || active.invalidated) return null;
      if (sourceKey !== undefined && active.sourceKey !== sourceKey) return null;
      return active.representation;
    },
  };
}
