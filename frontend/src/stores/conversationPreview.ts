/**
 * 对话页右侧只读预览的运行时 store（C 拥有）。
 *
 * 分工（唯一事实源）：
 *   * **标签与阅读位置**写在 conversationShell 的 previewTabs / activePreviewTabId（服务端
 *     conversation_layout 持久化，刷新/收起重开/全窗口切换都能恢复）；
 *   * 本 store 只放**运行时**内容：当前这一版预览结果、失败原因、更新提示、回复代码/任务
 *     成果的正文（只在内存里，绝不写进布局偏好）、以及每个标签的请求代次。
 *
 * 诚实规则：
 *   * 打开文件才打开预览栏；新附件/新成果**不自动展开**；
 *   * 文件更新只更新内容与提示，**不切换标签、不重新打开已收起的栏**；
 *   * 更新失败时保留上次内容并明确说「当前显示的是上次读取的内容」；
 *   * 迟到的旧请求按代次丢弃，旧请求不得覆盖新版本。
 */
import { defineStore } from "pinia";
import {
  AttachmentRequestError,
  PreviewAbortedError,
  downloadAttachment,
  fetchAttachmentPreview,
  isDesktopShell,
  openAttachment,
} from "../services/attachments";
import type { PreviewEnvelope } from "../services/attachments";
import { useConversationShellStore } from "./conversationShell";
import type { PreviewPosition, PreviewTabState, PreviewTarget } from "../conversation/previewTypes";
import { attachmentPreviewId, replyCodePreviewId } from "../conversation/previewTypes";
import {
  FILE_UPDATE_MAX_FAILURES,
  activePreviewTab,
  attachmentPreviewTarget,
  attachmentRefForTarget,
  classifyPreviewProblem,
  closePreviewTab,
  createPreviewVersionGuard,
  isFileVersionChanged,
  mediaPreviewProblem,
  mergePreviewPosition,
  openPreviewTab,
  positionForKind,
  previewKindForName,
  taskOutputPreviewTarget,
  replyCodePreviewTarget,
} from "../conversation/preview";
import type {
  AttachmentPreviewInput,
  PreviewProblem,
  PreviewVersionGuard,
  ReplyCodePreviewInput,
  TaskOutputPreviewInput,
} from "../conversation/preview";
import type { PreviewKind } from "../conversation/previewTypes";

// ---------------------------------------------------------------------------
// 运行时形状
// ---------------------------------------------------------------------------

export type PreviewRuntimePhase = "loading" | "ready" | "problem";

export interface PreviewRuntime {
  phase: PreviewRuntimePhase;
  /** 结构化预览结果（回复代码/任务输出正文没有 envelope）。 */
  envelope: PreviewEnvelope | null;
  problem: PreviewProblem | null;
  /** 当前内容对应的真实文件版本（后端 version；没有就是空串，不编造）。 */
  version: string;
  /** 「文件已更新」这类短暂提示。 */
  notice: string;
  /** 更新检查失败时的说明（此时页面显示的仍是上次读取的内容）。 */
  updateError: string;
  /** 连续失败次数（超过上限暂停自动检查）。 */
  updateFailures: number;
  loadedAt: number;
}

/** 回复代码 / 任务输出正文：只在内存里，不写布局偏好（契约 §4.2 只存轻量位置）。 */
export interface PreviewDocumentInput {
  text?: string;
  language?: string;
  /** 已知「正文已被保留策略清理 / 不在当前页面」时的真实说明。 */
  unavailableReason?: string;
}

export type PreviewOpenOutcome = "opened" | "skipped";

export interface PreviewActionResult {
  ok: boolean;
  note: string;
}

/** 模块级：请求代次 / 在途控制器 / 提示计时器（不进 Pinia state，避免响应式代理 controller）。 */
const guards = new Map<string, PreviewVersionGuard>();
const controllers = new Map<string, AbortController>();
const noticeTimers = new Map<string, ReturnType<typeof setTimeout>>();
let disposed = false;

/**
 * 消息 id → 轮次身份（turnId）的观察表。
 *
 * 为什么需要它：回复代码标签的身份是 `replycode:<messageId>:<blockIndex>`，而刚生成的回复
 * 先用本机乐观 id（`local_<ts>_<seq>`），历史快照接手后同一条回复换成后端 `msg_` id。
 * 交接必须能**确认是同一轮的同一条消息**，不能靠「代码正文一样」猜 —— 不同回复完全可能
 * 包含同一段代码。轮次身份只在消息**真的出现在列表里**时观察得到，所以在这里记下来：
 * 临时消息消失之后，仍然知道它属于哪一轮。
 *
 * 有界：只保留最近若干条（消息量级远小于这个上限；超出按插入顺序淘汰最旧的）。
 */
const TURN_IDENTITY_LIMIT = 400;
const observedTurnByMessage = new Map<string, string>();

/** 临时（本机乐观）消息 id：`local_<ts>_<seq>`（见 stores/session.ts 的 _nextId）。 */
const TEMPORARY_MESSAGE_ID_RE = /^local_/;

function isTemporaryMessageId(messageId: string): boolean {
  return TEMPORARY_MESSAGE_ID_RE.test(String(messageId || ""));
}

function rememberTurnIdentity(messageId: string, turnId: string): void {
  if (!messageId || !turnId) return;
  // 重新插入到末尾：最近出现过的消息最后被淘汰。
  observedTurnByMessage.delete(messageId);
  observedTurnByMessage.set(messageId, turnId);
  while (observedTurnByMessage.size > TURN_IDENTITY_LIMIT) {
    const oldest = observedTurnByMessage.keys().next();
    if (oldest.done) break;
    observedTurnByMessage.delete(oldest.value);
  }
}

function observedTurnFor(messageId: string): string {
  return observedTurnByMessage.get(String(messageId || "")) ?? "";
}

/**
 * 运行时世代：dispose() / resume() 各推进一次。
 *
 * 卸载时中止的在途请求可能晚一步才落地（abort 与响应赛跑）；重新挂载后
 * `disposed` 已经复位，光靠它挡不住这些迟到响应。请求发起时记下世代，
 * 落地时世代变了就按「旧请求」丢弃 —— 旧内容不得覆盖重新挂载后的新内容。
 */
let epoch = 0;

function guardFor(tabId: string): PreviewVersionGuard {
  let guard = guards.get(tabId);
  if (!guard) {
    guard = createPreviewVersionGuard();
    guards.set(tabId, guard);
  }
  return guard;
}

/**
 * 取一条助手消息里第 index 个围栏代码块的正文（与 MessageItem 的解析口径一致）。
 *
 * 只用于「临时消息 id → 持久化消息 id」的身份交接：正文逐字相同才算同一条消息，
 * 不做任何模糊匹配。
 */
function codeBlockText(content: string, index: number): string | null {
  const fence = /(?:^|\n)(`{3,}|~{3,})([^\n]*)\n([\s\S]*?)\n\1/g;
  let match: RegExpExecArray | null;
  let at = 0;
  while ((match = fence.exec(content)) !== null) {
    if (at === index) return match[3];
    at += 1;
  }
  return null;
}

function messageOf(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}

function statusOf(error: unknown): number | null {
  return error instanceof AttachmentRequestError ? error.status : null;
}

function isAbort(error: unknown): boolean {
  if (error instanceof PreviewAbortedError) return true;
  const name = error instanceof Error ? error.name : "";
  return name === "AbortError" || name === "PdfAbortedError";
}

function emptyRuntime(): PreviewRuntime {
  return {
    phase: "loading",
    envelope: null,
    problem: null,
    version: "",
    notice: "",
    updateError: "",
    updateFailures: 0,
    loadedAt: 0,
  };
}

/**
 * 后端 envelope.kind → 界面预览类别。
 * 旧版 Office / 不支持保持「不支持」；code 再按扩展名区分文本与代码（markdown 单独一类）。
 */
export function previewKindFromEnvelope(
  envelopeKind: string,
  declared: PreviewKind,
  title: string,
): PreviewKind {
  const kind = String(envelopeKind || "").trim().toLowerCase();
  if (kind === "legacy_office") return "unsupported";
  if (kind === "code") {
    if (declared === "markdown" || declared === "text" || declared === "code") return declared;
    return previewKindForName(title) === "markdown" ? "markdown" : "code";
  }
  if (kind === "image" || kind === "pdf" || kind === "docx" || kind === "xlsx" || kind === "pptx") {
    return kind;
  }
  if (kind === "unsupported" || !kind) return declared === "audio" || declared === "video" ? declared : "unsupported";
  return declared;
}

export const useConversationPreviewStore = defineStore("conversationPreview", {
  state: () => ({
    /** 按标签 id 的运行时内容。 */
    runtime: {} as Record<string, PreviewRuntime>,
    /** 回复代码 / 任务输出正文（内存，不持久化）。 */
    documents: {} as Record<string, PreviewDocumentInput>,
    /** 供 UI 展示最近一次系统操作的结果（打开/下载）——不持久化。 */
    lastActionNote: "",
    _disposed: false,
  }),
  getters: {
    tabs(): PreviewTabState[] {
      return useConversationShellStore().prefs.previewTabs;
    },
    activeTab(): PreviewTabState | null {
      const shell = useConversationShellStore();
      return activePreviewTab(shell.prefs.previewTabs, shell.prefs.activePreviewTabId);
    },
    /** 右栏是否展开（用户打开 + 有标签；全窗口也算展开）。 */
    isOpen(): boolean {
      return useConversationShellStore().rightVisible;
    },
    /** 集成别名：B/A 的入口按钮只读这个值决定「是否已打开」。 */
    visible(): boolean {
      return useConversationShellStore().rightVisible;
    },
    isFull(): boolean {
      return useConversationShellStore().effectivePreviewFull;
    },
    runtimeOf(): (tabId: string) => PreviewRuntime | null {
      return (tabId: string) => this.runtime[tabId] ?? null;
    },
    documentOf(): (tabId: string) => PreviewDocumentInput | null {
      return (tabId: string) => this.documents[tabId] ?? null;
    },
    /** 供阅读器恢复滚动位置：当前标签的轻量位置。 */
    positionOf(): (tabId: string) => PreviewPosition {
      return (tabId: string) => {
        const tab = this.tabs.find((item) => item.id === tabId);
        return tab ? { ...tab.position } : {};
      };
    },
  },
  actions: {
    // -- 打开 / 关闭 -------------------------------------------------------

    /** 打开一个附件预览（B：消息附件；A：任务成果文件）。只有用户动作才会调用。 */
    openAttachment(input: AttachmentPreviewInput): PreviewOpenOutcome {
      return this.openTarget(attachmentPreviewTarget(input));
    },

    /** 打开回复里的一个代码块（B）：不同消息/不同代码块各自一个稳定身份。 */
    openReplyCode(input: ReplyCodePreviewInput & PreviewDocumentInput): PreviewOpenOutcome {
      const target = replyCodePreviewTarget(input);
      return this.openTarget(target, {
        text: input.text,
        language: input.language,
        unavailableReason: input.unavailableReason,
      });
    },

    /** 打开任务成果文件或输出正文（A）：有附件走附件预览，只有文本就按只读代码/文本。 */
    openTaskOutput(input: TaskOutputPreviewInput & PreviewDocumentInput): PreviewOpenOutcome {
      const target = taskOutputPreviewTarget(input);
      return this.openTarget(target, {
        text: input.text,
        language: input.language,
        unavailableReason: input.unavailableReason,
      });
    },

    /** 统一的打开入口：同身份复用标签，新身份追加；写 shell 的标签与激活项。 */
    openTarget(target: PreviewTarget, document?: PreviewDocumentInput): PreviewOpenOutcome {
      if (!target.id) return "skipped";
      const shell = useConversationShellStore();
      const result = openPreviewTab(shell.prefs.previewTabs, target);
      if (result.replacedIndex === null) {
        // 新标签：交给 shell 的既有入口（它会合并、限制数量并持久化）。
        shell.setPreviewTabs([result.tab], result.activeId);
      } else if (result.previousId && result.previousId !== result.tab.id) {
        // 同一附件的旧版本标签：复用并更新身份（位置保留、顺序不变）。
        this.applyTabIdentity(result.previousId, result.tab.target);
        shell.setActivePreviewTab(result.tab.id);
      } else {
        const live = this.tabs.find((tab) => tab.id === result.tab.id);
        if (live) live.target = { ...live.target, ...result.tab.target };
        shell.setActivePreviewTab(result.tab.id);
      }
      if (document !== undefined) this.rememberDocument(result.activeId, document);
      // 打开 = 用户意图：展开预览栏（不改变全窗口偏好）。
      shell.setRightOpen(true);
      const liveTab = this.tabs.find((tab) => tab.id === result.activeId);
      if (liveTab) this.ensureLoaded(liveTab.id);
      return "opened";
    },

    /**
     * 集成入口（Lead 约定命名）：打开一个预览目标。
     * B/A 的按钮可以调 openPreview(attachmentPreviewTarget({...})) 或下面三个语义化方法。
     */
    openPreview(target: PreviewTarget): PreviewOpenOutcome {
      return this.openTarget(target);
    },

    /** 集成别名：保存阅读位置（组件内部用 savePosition，同一实现）。 */
    setPosition(tabId: string, position: Partial<PreviewPosition>): void {
      this.savePosition(tabId, position);
    },

    /** 集成别名：进入全窗口预览。 */
    openFull(): void {
      this.setFull(true);
    },

    /** 集成别名：从全窗口返回对话布局。 */
    closeFull(): void {
      this.setFull(false);
    },

    /** 切到一个已有标签（不改变内容与位置）。 */
    activateTab(tabId: string): void {
      const shell = useConversationShellStore();
      if (!shell.prefs.previewTabs.some((tab) => tab.id === tabId)) return;
      shell.setActivePreviewTab(tabId);
      shell.setRightOpen(true);
      this.ensureLoaded(tabId);
    },

    /** 关闭一个标签：只关这一份预览；最后一个关掉时收起预览栏（不删文件）。 */
    closeTab(tabId: string): void {
      const shell = useConversationShellStore();
      const result = closePreviewTab(shell.prefs.previewTabs, shell.prefs.activePreviewTabId, tabId);
      if (!result.closed) return;
      shell.prefs.previewTabs = result.tabs;
      shell.prefs.activePreviewTabId = result.activeId;
      shell.scheduleSave();
      this.releaseTab(tabId);
      if (!result.tabs.length) {
        shell.setRightOpen(false);
        return;
      }
      if (result.activeId) this.ensureLoaded(result.activeId);
    },

    /** 收起整个预览栏：标签与位置都保留（再次打开继续读）。 */
    collapsePanel(): void {
      useConversationShellStore().setRightOpen(false);
    },

    /** 重新打开预览栏（不新建标签）。 */
    reopenPanel(): void {
      const shell = useConversationShellStore();
      if (!shell.prefs.previewTabs.length) return;
      shell.setRightOpen(true);
      const active = this.activeTab;
      if (active) this.ensureLoaded(active.id);
    },

    /** 全窗口 / 返回对话；标签与位置不动。 */
    setFull(full: boolean): void {
      useConversationShellStore().setPreviewFull(full);
      const active = this.activeTab;
      if (active) this.ensureLoaded(active.id);
    },

    toggleFull(): void {
      this.setFull(!this.isFull);
    },

    // -- 阅读位置 ---------------------------------------------------------

    /** 保存某一个标签的轻量阅读位置（每个标签各存各的；不存正文）。 */
    savePosition(tabId: string, patch: Partial<PreviewPosition>): void {
      const shell = useConversationShellStore();
      const tab = shell.prefs.previewTabs.find((item) => item.id === tabId);
      if (!tab) return;
      // 只保留这一类文件有意义的位置键：换过文件类型时不会把上一类的页码/工作表带过去。
      tab.position = positionForKind(tab.target.kind, mergePreviewPosition(tab.position, patch));
      shell.scheduleSave();
    },

    // -- 内容加载与更新 ---------------------------------------------------

    /**
     * 确保这个标签的运行时内容已开始加载（幂等；已有内容/失败态不重复拉取）。
     *
     * 「停在 loading 但没有在途请求」是**残影**（上次卸载/中止留下的），不是正在读：
     * 以前这里直接 return，重新挂载后阅读器就永远停在「正在读取这个文件…」。
     * 现在把它当成「还没开始」重新发起 —— 有在途请求时仍然幂等，不重复拉取。
     */
    ensureLoaded(tabId: string): void {
      if (this._disposed || disposed) return;
      const tab = this.tabs.find((item) => item.id === tabId);
      if (!tab) return;
      const existing = this.runtime[tabId];
      if (existing) {
        if (existing.phase !== "loading" || controllers.has(tabId)) return;
        delete this.runtime[tabId];
      }
      if (tab.target.attachmentId) {
        if (tab.target.kind === "audio" || tab.target.kind === "video") {
          this.runtime[tabId] = {
            ...emptyRuntime(),
            phase: "problem",
            problem: mediaPreviewProblem(tab.target.kind),
            version: tab.target.version ?? "",
          };
          return;
        }
        void this.loadAttachment(tabId, "initial");
        return;
      }
      this.prepareContentRuntime(tab);
    },

    /** 用户点「重试」：重新读取（失败原因可能只是暂时的）。 */
    retryTab(tabId: string): void {
      const tab = this.tabs.find((item) => item.id === tabId);
      if (!tab) return;
      if (tab.target.attachmentId) {
        void this.loadAttachment(tabId, "retry");
        return;
      }
      delete this.runtime[tabId];
      this.prepareContentRuntime(tab);
    },

    /**
     * 检查文件是否更新（打开期间用轻量轮询 / 一轮结束后的 debounce 调用）。
     * 只比较**真实文件版本**；版本没变不做任何事；版本变了原地更新内容与提示。
     */
    async checkForUpdate(tabId: string): Promise<"unchanged" | "updated" | "failed" | "skipped"> {
      if (this._disposed || disposed) return "skipped";
      const tab = this.tabs.find((item) => item.id === tabId);
      const runtime = this.runtime[tabId];
      if (!tab || !tab.target.attachmentId) return "skipped";
      if (!runtime || runtime.phase !== "ready") return "skipped";
      if (runtime.updateFailures >= FILE_UPDATE_MAX_FAILURES) return "skipped";
      const result = await this.loadAttachment(tabId, "check");
      if (result === "updated") return "updated";
      if (result === "failed") return "failed";
      if (result === "unchanged") return "unchanged";
      return "skipped";
    },

    /** 读取一次附件预览；mode 决定失败时是展示错误还是保留旧内容并提示。 */
    async loadAttachment(
      tabId: string,
      mode: "initial" | "retry" | "check",
    ): Promise<"ready" | "problem" | "unchanged" | "updated" | "failed" | "stale" | "aborted" | "skipped"> {
      if (this._disposed || disposed) return "skipped";
      const tab = this.tabs.find((item) => item.id === tabId);
      if (!tab || !tab.target.attachmentId) return "skipped";
      const guard = guardFor(tabId);
      const sequence = guard.begin();
      // 发起时的运行时世代：卸载/重新挂载之后，这一代的结果一律作废（见 epoch 注释）。
      const startedAt = epoch;
      controllers.get(tabId)?.abort();
      const controller = new AbortController();
      controllers.set(tabId, controller);
      const previous = this.runtime[tabId];
      if (mode !== "check" || !previous) {
        this.runtime[tabId] = {
          ...(previous ?? emptyRuntime()),
          phase: "loading",
          problem: null,
          notice: previous?.notice ?? "",
          updateError: previous?.updateError ?? "",
          loadedAt: previous?.loadedAt ?? 0,
        };
      }
      try {
        const envelope = await fetchAttachmentPreview(tab.target.attachmentId, {
          signal: controller.signal,
        });
        if (!guard.isCurrent(sequence)) return "stale";
        if (startedAt !== epoch) return "stale";
        if (this._disposed || disposed) return "stale";
        return this.applyEnvelope(tabId, envelope, mode);
      } catch (error) {
        if (!guard.isCurrent(sequence)) return "stale";
        if (startedAt !== epoch) return "stale";
        if (isAbort(error)) {
          // 主动中止（收起/换标签/卸载）不是失败：只有我们自己这一代才需要复原状态。
          return "aborted";
        }
        return this.applyLoadError(tabId, error, mode);
      } finally {
        // 世代变了说明这一代已经被卸载作废：不能顺手删掉重新挂载后新请求的控制器。
        if (guard.isCurrent(sequence) && startedAt === epoch) controllers.delete(tabId);
      }
    },

    /** 把后端 envelope 应用到运行时；版本变化时原地更新标签身份（位置保留）。 */
    applyEnvelope(
      tabId: string,
      envelope: PreviewEnvelope,
      mode: "initial" | "retry" | "check",
    ): "ready" | "problem" | "unchanged" | "updated" | "failed" | "stale" {
      const tab = this.tabs.find((item) => item.id === tabId);
      if (!tab) return "stale";
      const previous = this.runtime[tabId];
      const knownVersion = previous?.version || tab.target.version || "";
      if (mode === "check") {
        if (!isFileVersionChanged(knownVersion, envelope.version)) {
          if (previous && (previous.updateError || previous.updateFailures)) {
            this.runtime[tabId] = { ...previous, updateError: "", updateFailures: 0 };
          }
          return "unchanged";
        }
        if (envelope.status !== "ready" && previous?.phase === "ready") {
          // 文件变了但新版本暂时读不出来：保留上次读取的内容，并如实说明看到的是旧内容。
          this.runtime[tabId] = {
            ...previous,
            updateFailures: previous.updateFailures + 1,
            updateError:
              "文件已更新，但新版本暂时读不出来：当前显示的是上次读取的内容（" +
              (envelope.reason || "原因未说明") +
              "）",
          };
          return "failed";
        }
      }
      const resolvedKind = previewKindFromEnvelope(
        String(envelope.kind || ""),
        tab.target.kind,
        tab.target.title,
      );
      const version = String(envelope.version || tab.target.version || "");
      let finalId = tab.id;
      if (version && version !== (tab.target.version ?? "")) {
        finalId = attachmentPreviewId(tab.target.attachmentId ?? "", version);
        if (finalId === tab.id || !tab.target.attachmentId) {
          finalId = tab.id;
          tab.target = { ...tab.target, version, kind: resolvedKind };
        } else {
          this.applyTabIdentity(tab.id, {
            ...tab.target,
            id: finalId,
            version,
            kind: resolvedKind,
          });
        }
      } else if (resolvedKind !== tab.target.kind) {
        tab.target = { ...tab.target, kind: resolvedKind };
      }
      const hasOpenTarget = Boolean(tab.target.attachmentId || tab.target.filePath);
      if (envelope.status === "ready") {
        this.runtime[finalId] = {
          phase: "ready",
          envelope,
          problem: null,
          version,
          notice: previous?.notice ?? "",
          updateError: "",
          updateFailures: 0,
          loadedAt: Date.now(),
        };
        if (mode === "check" && previous?.phase === "ready" && isFileVersionChanged(knownVersion, version)) {
          this.noteUpdate(finalId, "文件已更新，阅读位置已保留");
          return "updated";
        }
        return "ready";
      }
      const problem = classifyPreviewProblem({
        status: envelope.status,
        message: envelope.reason || "后端没有给出原因",
        hasOpenTarget,
        hasCopyText: Boolean(this.documents[finalId]?.text),
      });
      this.runtime[finalId] = {
        phase: "problem",
        envelope,
        problem,
        version,
        notice: previous?.notice ?? "",
        updateError: "",
        updateFailures: 0,
        loadedAt: Date.now(),
      };
      return "problem";
    },

    /** 加载失败：初次展示诚实状态；更新检查失败则保留上次内容并说明。 */
    applyLoadError(
      tabId: string,
      error: unknown,
      mode: "initial" | "retry" | "check",
    ): "problem" | "failed" | "stale" {
      const tab = this.tabs.find((item) => item.id === tabId);
      if (!tab) return "stale";
      const previous = this.runtime[tabId];
      const message = messageOf(error);
      if (mode === "check" && previous?.phase === "ready") {
        this.runtime[tabId] = {
          ...previous,
          updateFailures: previous.updateFailures + 1,
          updateError: "更新检查失败：当前显示的是上次读取的内容（" + message + "）",
        };
        return "failed";
      }
      const problem = classifyPreviewProblem({
        httpStatus: statusOf(error),
        message,
        hasOpenTarget: Boolean(tab.target.attachmentId || tab.target.filePath),
        hasCopyText: Boolean(this.documents[tabId]?.text),
      });
      this.runtime[tabId] = {
        phase: "problem",
        envelope: previous?.envelope ?? null,
        problem,
        version: previous?.version || tab.target.version || "",
        notice: previous?.notice ?? "",
        updateError: "",
        updateFailures: previous?.updateFailures ?? 0,
        loadedAt: Date.now(),
      };
      return "problem";
    },

    // -- 系统打开 / 下载 --------------------------------------------------

    /** 打开目标：桌面走系统默认程序（可执行类只定位文件夹），浏览器走既有 blob 链路。 */
    async openInSystem(tabId: string): Promise<PreviewActionResult> {
      const tab = this.tabs.find((item) => item.id === tabId);
      if (!tab) return { ok: false, note: "这个预览已经关闭" };
      const ref = attachmentRefForTarget(tab.target);
      if (!ref) {
        return { ok: false, note: "这个预览没有可打开的文件（正文来自回复或任务输出，可以直接复制）" };
      }
      try {
        const result = await openAttachment(ref, { desktop: isDesktopShell() });
        return { ok: true, note: result.note };
      } catch (error) {
        return { ok: false, note: "打不开：" + messageOf(error) };
      }
    },

    /** 下载副本（只在有真实附件时可用）。 */
    async downloadCopy(tabId: string): Promise<PreviewActionResult> {
      const tab = this.tabs.find((item) => item.id === tabId);
      if (!tab) return { ok: false, note: "这个预览已经关闭" };
      const ref = attachmentRefForTarget(tab.target);
      if (!ref) return { ok: false, note: "这个预览没有可下载的文件" };
      try {
        const result = await downloadAttachment(ref);
        return { ok: true, note: result.note };
      } catch (error) {
        return { ok: false, note: "下载失败：" + messageOf(error) };
      }
    },

    // -- 内部 -------------------------------------------------------------

    /** 回复代码 / 任务输出：正文在内存里；缺失或已被清理时给真实说明。 */
    prepareContentRuntime(tab: PreviewTabState): void {
      const document = this.documents[tab.id];
      if (document?.unavailableReason) {
        this.runtime[tab.id] = {
          ...emptyRuntime(),
          phase: "problem",
          problem: classifyPreviewProblem({
            unavailableReason: document.unavailableReason,
            message: document.unavailableReason,
            hasCopyText: false,
            hasOpenTarget: Boolean(tab.target.filePath),
          }),
        };
        return;
      }
      if (typeof document?.text === "string" && document.text.length >= 0) {
        this.runtime[tab.id] = {
          phase: "ready",
          envelope: null,
          problem: null,
          version: "",
          notice: "",
          updateError: "",
          updateFailures: 0,
          loadedAt: Date.now(),
        };
        return;
      }
      if (tab.target.kind === "audio" || tab.target.kind === "video") {
        this.runtime[tab.id] = {
          ...emptyRuntime(),
          phase: "problem",
          problem: mediaPreviewProblem(tab.target.kind),
        };
        return;
      }
      if (tab.target.filePath) {
        this.runtime[tab.id] = {
          ...emptyRuntime(),
          phase: "problem",
          problem: {
            kind: "archived",
            title: "这个成果只有本地路径，没有可读取的正文",
            detail: "用「打开」在桌面端定位/打开原文件；右侧预览不会去读任意路径。",
            retryable: false,
            openable: true,
            downloadable: false,
            copyable: false,
          },
        };
        return;
      }
      this.runtime[tab.id] = {
        ...emptyRuntime(),
        phase: "problem",
        problem: {
          kind: "archived",
          title: "这条内容不在当前页面里",
          detail:
            tab.target.source === "reply_code"
              ? "回复里的代码不会存进布局偏好：请从原消息重新点「预览」。"
              : "任务输出正文没有保存在预览状态里：请从任务详情重新点「预览」。",
          retryable: false,
          openable: false,
          downloadable: false,
          copyable: false,
        },
      };
    },

    /**
     * 按当前消息列表核对回复代码标签的身份（临时 id → 持久化 id 的交接）。
     *
     * 归属规则（返修轮 task-6）：
     *   * **已绑定正式消息 id 的标签继续指向原消息，永不迁移**。原消息只是暂时不在
     *     当前列表里（切换话题、历史分页、列表刷新），别处出现同一段代码不能成为改绑理由；
     *   * 只有**临时消息 id**（`local_<ts>_<seq>`）的标签才可能交接，而且必须能确认
     *     「临时消息与持久化消息属于同一条回复」：轮次身份（turnId）相同，且该轮里
     *     恰好只有一条助手消息在同一 blockIndex 上的代码块正文与标签记住的正文逐字相同；
     *   * 轮次身份只在消息真的出现在列表里时观察得到（见 observedTurnByMessage）：
     *     临时消息消失之后仍然知道它属于哪一轮，但**从未观察到**就不猜；
     *   * 确认不了（没有轮次身份 / 候选不唯一 / 正文对不上）时原标签原样保留：
     *     正文还在内存里，仍然可读，不迁移也不关闭。
     *
     * 代码正文、语言与块序号只用于**校验**，不能单独确定消息归属。
     *
     * 返回迁移了几个标签（0 = 没有需要交接的）。
     */
    reconcileReplyCodeIdentities(
      messages: { id: string; role: string; content: string; turnId?: string | null }[],
    ): number {
      const live = new Set(messages.map((m) => String(m.id || "")));
      const candidates = messages.filter((m) => m.role === "assistant" && String(m.id || ""));
      /**
       * 先观察：出现在列表里的助手消息，把它的轮次身份记下来。
       * 这一步必须在迁移判断之前做 —— 临时消息与持久化消息可能在同一份列表里交接。
       */
      for (const message of candidates) {
        const turnId = String(message.turnId ?? "").trim();
        if (turnId) rememberTurnIdentity(String(message.id), turnId);
      }
      let moved = 0;
      for (const tab of [...this.tabs]) {
        if (tab.target.source !== "reply_code") continue;
        const messageId = String(tab.target.messageId ?? "");
        if (!messageId || live.has(messageId)) continue;
        // 正式消息 id：原消息只是暂时离开列表，标签继续指向它（不改绑）。
        if (!isTemporaryMessageId(messageId)) continue;
        const text = this.documents[tab.id]?.text;
        if (typeof text !== "string") continue;
        const turnId = observedTurnFor(messageId);
        // 身份确认不了：不迁移、不关闭，旧标签继续用已有正文与位置。
        if (!turnId) continue;
        const blockIndex = Number(tab.target.blockIndex ?? 0);
        const matches = candidates.filter(
          (m) =>
            String(m.turnId ?? "").trim() === turnId &&
            !isTemporaryMessageId(String(m.id)) &&
            codeBlockText(String(m.content || ""), blockIndex) === text,
        );
        // 同一轮里可能有多条助手消息：候选不唯一就不猜是哪一条。
        if (matches.length !== 1) continue;
        const nextMessageId = String(matches[0].id);
        const nextId = replyCodePreviewId(nextMessageId, blockIndex);
        if (nextId === tab.id) continue;
        if (this.tabs.some((item) => item.id === nextId)) {
          this.mergeIntoExistingTab(tab.id, nextId);
        } else {
          this.applyTabIdentity(tab.id, {
            ...tab.target,
            id: nextId,
            messageId: nextMessageId,
            blockIndex,
          });
        }
        moved += 1;
      }
      return moved;
    },

    /**
     * 交接时正式标签已经打开：合并成一个，并保住**用户刚操作的那个标签**的位置。
     *
     * 「刚操作」= 当前激活标签。用户正在读临时标签时，它的滚动与搜索词要跟着过去；
     * 用户正在读正式标签时，正式标签自己的位置不被旧临时位置覆盖。
     * 合并后激活项落在留下的那个标签上（不会因为关掉临时标签而跳到别的文件）。
     *
     * 正文只在内存里（不写布局偏好）：正式标签若是刷新后从布局恢复出来的，它自己没有正文，
     * 这时把临时标签记住的正文交给它，并重新准备运行时 —— 否则合并完会变成「内容不在当前页面」。
     */
    mergeIntoExistingTab(oldId: string, keepId: string): void {
      const shell = useConversationShellStore();
      const activeId = shell.prefs.activePreviewTabId;
      const carryPosition = activeId === oldId;
      const source = shell.prefs.previewTabs.find((tab) => tab.id === oldId);
      const target = shell.prefs.previewTabs.find((tab) => tab.id === keepId);
      if (carryPosition && source && target) {
        target.position = positionForKind(
          target.target.kind,
          mergePreviewPosition(target.position, source.position),
        );
      }
      const sourceDocument = this.documents[oldId];
      const targetDocument = this.documents[keepId];
      const needsDocument =
        Boolean(sourceDocument) && typeof targetDocument?.text !== "string";
      if (needsDocument && sourceDocument) {
        this.documents[keepId] = { ...sourceDocument };
      }
      this.closeTab(oldId);
      if (needsDocument) {
        // 正文刚交过来：把「没有正文」的旧结论丢掉，按新正文重新准备（不伪造内容）。
        const runtime = this.runtime[keepId];
        if (!runtime || runtime.phase === "problem") {
          delete this.runtime[keepId];
          this.ensureLoaded(keepId);
        }
      }
      if (carryPosition) shell.setActivePreviewTab(keepId);
    },

    /** 记录回复代码 / 任务输出正文；已存在的旧内容按新内容替换。 */
    rememberDocument(tabId: string, document: PreviewDocumentInput): void {
      const next: PreviewDocumentInput = { ...(this.documents[tabId] ?? {}) };
      if (document.text !== undefined) next.text = document.text;
      if (document.language !== undefined) next.language = document.language;
      if (document.unavailableReason !== undefined) next.unavailableReason = document.unavailableReason;
      this.documents[tabId] = next;
      const runtime = this.runtime[tabId];
      if (runtime && runtime.phase === "problem") delete this.runtime[tabId];
    },

    /** 原地更新标签身份（附件版本变化）：顺序与阅读位置不变，运行时/正文一起迁移。 */
    applyTabIdentity(oldId: string, target: PreviewTarget): void {
      const shell = useConversationShellStore();
      const index = shell.prefs.previewTabs.findIndex((tab) => tab.id === oldId);
      if (index < 0) return;
      const newId = target.id;
      const conflict = newId !== oldId && shell.prefs.previewTabs.some((tab, at) => at !== index && tab.id === newId);
      if (conflict) {
        // 极少见：另一个标签已经是这个身份。合并掉旧标签，保留新身份的标签。
        shell.prefs.previewTabs.splice(index, 1);
      } else {
        const tab = shell.prefs.previewTabs[index];
        tab.id = newId;
        tab.target = target;
      }
      if (shell.prefs.activePreviewTabId === oldId) shell.prefs.activePreviewTabId = newId;
      const previousRuntime = this.runtime[oldId];
      if (previousRuntime) {
        /**
         * 版本已经不同：旧运行时内容不能挂在新版本标签下（那会把「旧内容」说成新版本）。
         * 丢掉旧运行时，交给 ensureLoaded 按新版本重新读取；位置仍在标签里。
         */
        if (target.version && previousRuntime.version && previousRuntime.version !== target.version) {
          delete this.runtime[oldId];
        } else {
          this.runtime[newId] = previousRuntime;
          delete this.runtime[oldId];
        }
      }
      if (this.documents[oldId]) {
        this.documents[newId] = this.documents[oldId];
        delete this.documents[oldId];
      }
      const notice = noticeTimers.get(oldId);
      if (notice) {
        noticeTimers.delete(oldId);
        noticeTimers.set(newId, notice);
      }
      const guard = guards.get(oldId);
      if (guard) {
        guards.delete(oldId);
        guards.set(newId, guard);
      }
      shell.scheduleSave();
    },

    /** 短暂提示（文件已更新）：几秒后自动消失。 */
    noteUpdate(tabId: string, text: string): void {
      const runtime = this.runtime[tabId];
      if (!runtime) return;
      this.runtime[tabId] = { ...runtime, notice: text, updateError: "", updateFailures: 0 };
      const existing = noticeTimers.get(tabId);
      if (existing) clearTimeout(existing);
      noticeTimers.set(
        tabId,
        setTimeout(() => {
          noticeTimers.delete(tabId);
          const current = this.runtime[tabId];
          if (current?.notice === text) this.runtime[tabId] = { ...current, notice: "" };
        }, 4_000),
      );
    },

    /** 释放一个标签的运行时资源（关闭标签 / 卸载）。 */
    releaseTab(tabId: string): void {
      controllers.get(tabId)?.abort();
      controllers.delete(tabId);
      delete this.runtime[tabId];
      delete this.documents[tabId];
      guards.delete(tabId);
      const timer = noticeTimers.get(tabId);
      if (timer) clearTimeout(timer);
      noticeTimers.delete(tabId);
    },

    /**
     * 页面离开 / 组件卸载：中止全部在途请求与计时器（位置已经在 shell 里）。
     *
     * 只清理**运行时**资源：标签、当前标签、阅读位置都在 conversationShell 里，
     * 不受影响。清理语义（在途请求全部中止、计时器全部清掉）保持不变。
     */
    dispose(): void {
      this._disposed = true;
      disposed = true;
      epoch += 1;
      for (const controller of controllers.values()) controller.abort();
      controllers.clear();
      for (const timer of noticeTimers.values()) clearTimeout(timer);
      noticeTimers.clear();
      guards.clear();
    },

    /**
     * 页面重新挂载：恢复接收新的加载请求（与 dispose 成对）。
     *
     * 为什么必须有它：dispose() 把 `_disposed` 与模块级 `disposed` 都置 true，
     * 而 ensureLoaded / loadAttachment / checkForUpdate 都以它们为闸门。以前没有任何
     * 地方复位 —— 从设置页返回对话后，重新打开同一段代码时 ensureLoaded 直接 return，
     * 阅读器永远停在「正在读取这个文件…」，只有整页刷新（模块重新求值）才恢复。
     *
     * 复位只做「重新接受请求」这一件事：不伪造内容、不清标签、不动阅读位置；
     * 上一轮留下的 loading 残影由 ensureLoaded 按「没有在途请求」重新发起。
     */
    resume(): void {
      if (!this._disposed && !disposed) return;
      this._disposed = false;
      disposed = false;
      epoch += 1;
      // 上一轮卸载时中止的请求可能已经落地并留下 loading 残影：清掉，交给 ensureLoaded 重发。
      for (const [tabId, runtime] of Object.entries(this.runtime)) {
        if (runtime?.phase === "loading") delete this.runtime[tabId];
      }
      /**
       * 重新挂载后当前标签要能继续读：有正文的直接进可读态，附件重新发起一次读取。
       *
       * 只在预览栏真的展开时做：子组件的 onMounted 早于父组件，阅读器挂载时
       * `_disposed` 还是 true，它的 ensureLoaded 会被闸门挡掉 —— 这里补上那一次。
       * 栏收起时没有阅读器在等，不发起请求（不制造无谓的读取）。
       */
      if (!this.isOpen) return;
      const active = this.activeTab;
      if (active) this.ensureLoaded(active.id);
    },

    /**
     * R29 卡片引用：把外部已经读好的运行时内容挂到一个**不进入布局**的临时标签上。
     *
     * 为什么需要：引用面板要复用同一个 PreviewReader（单一一套阅读器），但引用属于
     * 「当时版本」的归档，不是对话页的文件标签 —— 它不能写进 conversationShell 的
     * previewTabs（那是服务端持久化的对话布局）。所以正文/信封由面板自己按 refId 读取，
     * 这里只负责把结果放进阅读器读的那份运行时表；关面板时由 releaseSeededRuntime 清掉。
     */
    applySeededRuntime(tabId: string, runtime: PreviewRuntime): void {
      if (!tabId) return;
      this.runtime[tabId] = runtime;
    },

    /** 释放一个临时（非布局）标签的运行时内容：面板关闭 / 换引用时调用。 */
    releaseSeededRuntime(tabId: string): void {
      if (!tabId) return;
      delete this.runtime[tabId];
      delete this.documents[tabId];
    },

    /** 仅供测试：把模块级状态全部清掉（生产不调用）。 */
    resetForTests(): void {
      for (const controller of controllers.values()) controller.abort();
      controllers.clear();
      for (const timer of noticeTimers.values()) clearTimeout(timer);
      noticeTimers.clear();
      guards.clear();
      // 上一个用例的在途请求可能晚一步落地：推进世代，让它落不进新用例的 store。
      epoch += 1;
      disposed = false;
      this._disposed = false;
      // 轮次身份观察表是模块级的：用例之间必须隔离，否则上一个用例的观察会漏进来。
      observedTurnByMessage.clear();
      this.runtime = {};
      this.documents = {};
      this.lastActionNote = "";
    },
  },
});
