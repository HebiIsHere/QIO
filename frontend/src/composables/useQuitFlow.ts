/**
 * WindowChrome 退出流程协调（QIO 退出专项）：与壳体 / 后端协议一一对应的状态机
 * （preparing → closing → waiting / unknown / failed），与标题条 UI、关闭询问解耦。
 * 集中维护状态切换、计时器、SSE 暂停/恢复、退出守卫、保存准备、错误反馈与状态对账；
 * 请求代次/迟到事件防护、request_id 墓碑、4s 超时后底层保存继续、无假取消、
 * 继续等待/二次确认强制退出、安全 abort 后恢复 SSE、退出期间冻结输入均保留。
 */
import { computed, ref, watch, type Ref } from "vue";
import { useEventStore } from "../stores/events";
import { useInteractiveStore } from "../stores/interactive";
import { useSessionStore } from "../stores/session";
import {
  QUIT_RECONCILE_AFTER_MS,
  QUIT_STATUS_POLL_MS,
  abortQuitAfterShellAbort,
  abortQuitPreparation,
  beginQuitGuard,
  beginQuitPreparation,
} from "../services/quitGuard";
import {
  ackQuitPrepare,
  continueQuitWait,
  forceQuit,
  getQuitStatus,
  noteShellQuit,
  requestClose,
  sendQuitReady,
  type QuitStatus,
} from "../services/desktop";

/** 标题条操作的真实失败（可见、可重试、可取消）：失败原因 + 真实重放动作 + 取消。 */
export type ChromeFailureKind = "close" | "tray" | "quit";
export interface ChromeFailure {
  kind: ChromeFailureKind;
  text: string;
  /** 重试文案（动作真实可重放：同一个壳请求，不是假按钮） */
  retryLabel: string;
}

type QuitStage = "idle" | "preparing" | "closing" | "waiting" | "unknown" | "failed";
type RecoveryAction = "force" | "continue";
/** 壳状态映射参数：failed / idle 的兜底原因，以及恢复动作（非周期对账）的强制重入。 */
interface QuitStatusOptions {
  failedDetail?: string;
  abortDetail?: string;
  recovery?: boolean;
}

const QUIT_BUSY_SHOW_AFTER_MS = 250;
const QUIT_STATUS_TIMEOUT_MS = 1_000;
/** 本地保存准备的有界等待：超时后进入可撤销失败态；底层保存继续，不取消请求。 */
const QUIT_PREPARE_TIMEOUT_MS = 4_000;
const QUIT_PREPARE_TIMED_OUT = Symbol("quit-prepare-timeout");
const QUIT_CONTINUE_WAIT_TIMEOUT_MS = 20_000;
const QUIT_FORCE_TIMEOUT_MS = 6_000;

export function useQuitFlow(chromeRoot: Ref<HTMLElement | null>) {
  const chromeFailure = ref<ChromeFailure | null>(null);
  const session = useSessionStore();
  const interactive = useInteractiveStore();
  const events = useEventStore() as unknown as {
    connected?: boolean;
    _source?: unknown;
    disconnect(): void;
    connect(): void;
  };

  /* ---- 状态：阶段 + 壳真实状态；busy/force/continue 由它们推导或单点复位 ---- */
  const quitStage = ref<QuitStage>("idle");
  const quitBusyVisible = ref(false);
  const quitStatus = ref<QuitStatus | null>(null);
  /** 壳 detail 之外的本地原因/提示（无响应、强制未生效等）；有壳状态时作为兜底。 */
  const quitDetail = ref("");
  const forceConfirmOpen = ref(false);
  const recoveryPending = ref<RecoveryAction | null>(null);
  const quitFrozen = computed(() => quitStage.value !== "idle");
  const forcePending = computed(() => recoveryPending.value === "force");
  const continueWaitPending = computed(() => recoveryPending.value === "continue");
  const quitForceAvailable = computed(canForceQuit);
  const quitPanelText = computed(() => {
    const status = quitStatus.value;
    if (quitStage.value === "waiting") {
      const raw = String(status?.detail || quitDetail.value || "").trim();
      // 壳停在可撤销的 preparing 等前端确认（后端未关闭）：不谎报已关闭 / 可取消。
      if (status?.state === "preparing" && status.frontendUnresponsive) {
        return `退出尚未进入关闭：${raw || "壳仍在等待前端确认退出准备，后端未关闭"}。可以继续等待；当前不会自动强制结束进程。`;
      }
      return `退出仍在进行：${raw || "后端还在收尾与核验，尚未确认退出"}。可以继续等待核验；当前不会自动强制结束进程。`;
    }
    if (quitStage.value === "unknown") {
      const raw = String(quitDetail.value || "").trim();
      return `无法确认退出状态：${raw || "状态查询没有响应"}。应用仍打开；可以继续等待核验，或确认后强制退出。`;
    }
    const raw = String(quitDetail.value || status?.detail || "").trim();
    const survivors = Array.isArray(status?.survivors) ? status.survivors.length : 0;
    const survivorsText = survivors > 0 ? `（仍有 ${survivors} 个后端进程未退出）` : "";
    const reason = raw ? (raw.startsWith("退出") ? raw : `退出没有完成：${raw}`) : "退出没有完成：后端收尾失败或未能核验";
    return `${reason}${survivorsText}。应用仍打开；可以继续等待核验，确认后也可以强制退出。`;
  });

  /* ---- 退出期间冻结输入与点击：遮罩 + inert + 捕获阶段拦截 ---- */
  let frozenInertRestore: Array<{ el: HTMLElement; inert: boolean }> = [];
  function isQuitInteractiveTarget(target: EventTarget | null): boolean {
    const node = target as HTMLElement | null;
    return Boolean(node && typeof node.closest === "function" && node.closest("[data-quit-interactive]"));
  }
  function setQuitInert(on: boolean): void {
    if (on) {
      if (frozenInertRestore.length) return;
      const root = chromeRoot.value;
      const targets: HTMLElement[] = [];
      for (const child of Array.from(root?.parentElement?.children ?? [])) {
        if (child !== root && child instanceof HTMLElement) targets.push(child);
      }
      for (const el of root?.querySelectorAll<HTMLElement>(
        ".window-controls, .chrome-left, .chrome-actions, .drag-surface",
      ) ?? []) {
        targets.push(el);
      }
      for (const el of targets) {
        frozenInertRestore.push({ el, inert: el.inert });
        el.inert = true;
      }
      return;
    }
    for (const { el, inert } of frozenInertRestore) el.inert = inert;
    frozenInertRestore = [];
  }
  watch(
    quitFrozen,
    (frozen) => {
      setQuitInert(frozen);
      if (!frozen) return;
      const active = document.activeElement;
      if (active instanceof HTMLElement && !isQuitInteractiveTarget(active)) active.blur();
    },
    { flush: "sync" },
  );
  const QUIT_BLOCKED_DOM_EVENTS = [
    "beforeinput", "input", "paste", "cut", "drop", "compositionstart", "compositionupdate",
    "click", "mousedown", "pointerdown", "touchstart", "contextmenu",
  ] as const;
  function blockQuitDomEvent(event: Event): void {
    if (!quitFrozen.value || isQuitInteractiveTarget(event.target)) return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation?.();
  }
  if (typeof document !== "undefined") {
    for (const name of QUIT_BLOCKED_DOM_EVENTS) document.addEventListener(name, blockQuitDomEvent, true);
  }

  /* ---- 计时器 / 代次 / SSE / request_id 墓碑 ---- */
  let quitBusyTimer: ReturnType<typeof setTimeout> | null = null;
  let quitReconcileTimer: ReturnType<typeof setTimeout> | null = null;
  let quitFlowToken = 0;
  let activePrepareRequestId: string | null = null;
  let locallyAbortedPrepareId: string | null = null;
  let sseDisconnectedForQuit = false;
  let sseWasActiveForQuit = false;
  const settledQuitRequestIds: string[] = [];

  function errorTextOf(err: unknown): string {
    return err instanceof Error ? err.message || "" : String(err ?? "");
  }
  /** 从壳事件 payload 里取 request_id；字段缺失/类型不对按旧壳处理（null）。 */
  function closeRequestIdOf(payload: unknown): string | null {
    if (!payload || typeof payload !== "object") return null;
    const raw = (payload as { request_id?: unknown }).request_id;
    return typeof raw === "string" && raw.trim() ? raw.trim() : null;
  }
  function parseQuitStatus(payload: unknown): QuitStatus | null {
    return payload && typeof payload === "object" && typeof (payload as { state?: unknown }).state === "string"
      ? (payload as QuitStatus)
      : null;
  }
  /** 有界等待一个异步核对：IPC 失联时也要在预算内给出明确状态，不能永远只显示「正在退出」。 */
  function withTimeout<T>(promise: Promise<T>, timeoutMs: number, fallback: T): Promise<T> {
    let timer: ReturnType<typeof setTimeout> | null = null;
    const timeout = new Promise<T>((resolve) => {
      timer = setTimeout(() => resolve(fallback), timeoutMs);
    });
    return Promise.race([promise.catch(() => fallback), timeout]).finally(() => {
      if (timer) clearTimeout(timer);
    });
  }
  function rememberSettledQuitRequest(requestId: string | null): void {
    if (!requestId) return;
    const existing = settledQuitRequestIds.indexOf(requestId);
    if (existing >= 0) settledQuitRequestIds.splice(existing, 1);
    settledQuitRequestIds.push(requestId);
    if (settledQuitRequestIds.length > 16) settledQuitRequestIds.shift();
  }
  function stopBusyIndicator(): void {
    if (quitBusyTimer) {
      clearTimeout(quitBusyTimer);
      quitBusyTimer = null;
    }
    quitBusyVisible.value = false;
  }
  function clearQuitReconcile(): void {
    if (quitReconcileTimer) {
      clearTimeout(quitReconcileTimer);
      quitReconcileTimer = null;
    }
  }
  /** 退出稍慢（默认 250ms）才显示现有「正在退出 QIO…」；快速退出不闪现任何新增 UI。 */
  function armBusyIndicator(): void {
    if (quitBusyTimer) clearTimeout(quitBusyTimer);
    quitBusyTimer = setTimeout(() => {
      quitBusyTimer = null;
      if (quitStage.value === "preparing" || quitStage.value === "closing" || quitStage.value === "waiting") {
        quitBusyVisible.value = true;
      }
    }, QUIT_BUSY_SHOW_AFTER_MS);
  }
  function armQuitReconcile(delayMs: number = QUIT_RECONCILE_AFTER_MS): void {
    clearQuitReconcile();
    quitReconcileTimer = setTimeout(() => {
      quitReconcileTimer = null;
      if (isQuitFinalClosing()) void syncQuitStatus(quitFlowToken);
    }, delayMs);
  }
  /** 最终守卫期间暂停 SSE（记住是否曾经在线），只有安全撤销后才恢复。 */
  function setQuitSsePaused(paused: boolean): void {
    if (paused) {
      if (sseDisconnectedForQuit) return;
      try {
        sseWasActiveForQuit = Boolean(events.connected || events._source);
        events.disconnect();
        sseDisconnectedForQuit = true;
      } catch (err) {
        console.warn("[qio] 退出时断开事件流失败", err);
      }
      return;
    }
    if (!sseDisconnectedForQuit) return;
    const shouldReconnect = sseWasActiveForQuit;
    sseDisconnectedForQuit = false;
    sseWasActiveForQuit = false;
    if (!shouldReconnect) return;
    try {
      events.connect();
    } catch (err) {
      console.warn("[qio] 退出撤销后恢复事件流失败", err);
    }
  }
  function nextQuitFlowToken(): number {
    quitFlowToken += 1;
    return quitFlowToken;
  }
  function isCurrentQuitFlow(token: number): boolean {
    return token === quitFlowToken;
  }
  /** 最终关闭相关阶段（closing / waiting）：既已不可撤销，也不再接受新的 prepare。 */
  function isQuitFinalClosing(): boolean {
    return quitStage.value === "closing" || quitStage.value === "waiting";
  }
  /** 已进入关闭 / 失败 / 处理态：协议允许忽略后续 prepare。 */
  function isQuitPastPreparation(): boolean {
    return quitStage.value !== "idle" && quitStage.value !== "preparing";
  }
  /** 可恢复的异常处理态（failed / unknown / waiting）：可继续等待或确认强制退出。 */
  function isQuitRecoveryStage(): boolean {
    return quitStage.value === "failed" || quitStage.value === "unknown" || quitStage.value === "waiting";
  }

  /* ---- 状态切换 / 结果映射：所有阶段进入与守卫、SSE、计时器起停只在这里维护 ---- */
  function resetQuitPending(): void {
    forceConfirmOpen.value = false;
    recoveryPending.value = null;
  }
  function resetQuitStateIdle(): void {
    stopBusyIndicator();
    clearQuitReconcile();
    quitStage.value = "idle";
    quitStatus.value = null;
    quitDetail.value = "";
    resetQuitPending();
    activePrepareRequestId = null;
  }
  /** 壳明确 abort / 状态证明未在退出：后端尚未 shutdown，可安全恢复使用。 */
  function handleSafeAbort(detail: string): void {
    const notify = quitStage.value !== "idle" && chromeFailure.value?.kind !== "quit";
    quitFlowToken += 1;
    abortQuitAfterShellAbort();
    setQuitSsePaused(false);
    resetQuitStateIdle();
    if (!notify) return;
    chromeFailure.value = {
      kind: "quit",
      text: `退出已取消${detail ? `：${detail}` : ""}。QIO 仍在运行，可以重试退出，或取消后继续使用。`,
      retryLabel: "重试退出",
    };
  }
  /** 仍在收尾（壳仍 closing / preparing / verified）：进入/保持 waiting 并周期对账。 */
  function enterQuitWaiting(status: QuitStatus | null = null): void {
    if (status) quitStatus.value = status;
    quitStage.value = "waiting";
    quitDetail.value = "";
    resetQuitPending();
    armBusyIndicator();
    armQuitReconcile(QUIT_STATUS_POLL_MS);
  }
  /** 进入不可撤销的异常终态（failed / unknown）：保留最终守卫、断开 SSE、停掉计时器。 */
  function enterQuitTerminal(target: "failed" | "unknown", text: string): void {
    beginQuitGuard();
    chromeFailure.value = null;
    quitStage.value = target;
    quitDetail.value = text;
    resetQuitPending();
    stopBusyIndicator();
    clearQuitReconcile();
    setQuitSsePaused(true);
  }
  /** 启动最终不可撤销守卫：先断 SSE，再由调用方发退出请求 / ready(true)。 */
  function enterFinalQuitGuard(): void {
    beginQuitGuard();
    chromeFailure.value = null;
    quitStage.value = "closing";
    quitStatus.value = null;
    quitDetail.value = "";
    resetQuitPending();
    setQuitSsePaused(true);
    armBusyIndicator();
    armQuitReconcile();
  }
  /** 壳侧状态映射：failed → 失败终态；idle → 安全撤销（failed 终态除外）；其余 → 仍在收尾 + 周期对账。 */
  function applyQuitStatus(next: QuitStatus, options: QuitStatusOptions = {}): void {
    quitStatus.value = next;
    if (next.state === "failed") {
      enterQuitTerminal("failed", next.detail || options.failedDetail || "后端收尾失败或未能核验");
      return;
    }
    if (next.state === "idle") {
      if (quitStage.value === "failed") {
        if (next.detail) quitDetail.value = next.detail;
      } else handleSafeAbort(options.abortDetail || next.detail || "壳当前没有在退出");
      return;
    }
    if (quitStage.value === "waiting" && !options.recovery) {
      // 已在「仍在收尾」：只刷新状态与对账节奏，不打断用户可能正在看的强制确认。
      armQuitReconcile(QUIT_STATUS_POLL_MS);
      return;
    }
    enterQuitWaiting(next);
  }
  /** 4s/5s 对账与主动退出 IPC 失败兜底共用：查壳真实状态并映射（ipcFailureReason 非空时只接受 closing）。 */
  async function syncQuitStatus(token: number, ipcFailureReason = ""): Promise<void> {
    const next = await withTimeout(getQuitStatus(), QUIT_STATUS_TIMEOUT_MS, null);
    if (!isCurrentQuitFlow(token)) return;
    if (ipcFailureReason ? quitStage.value !== "closing" : !isQuitFinalClosing()) return;
    if (!next) {
      enterQuitTerminal(
        "unknown",
        ipcFailureReason ? `${ipcFailureReason}；状态查询没有响应` : "无法确认退出状态：状态查询没有响应",
      );
      return;
    }
    applyQuitStatus(next, ipcFailureReason ? { abortDetail: ipcFailureReason } : {});
  }
  /** request_close(quit) / qio_quit_ready 失败后向壳对账，避免把已开始关闭误判成可取消。 */
  async function reconcileAfterIpcFailure(token: number, reason: string): Promise<void> {
    if (quitStage.value !== "closing") return;
    await syncQuitStatus(token, reason);
  }

  /* ---- 保存准备：用户主动退出与壳 prepare 握手共用 ---- */
  async function runSavePreparation(retry: boolean): Promise<{ ok: boolean; detail?: string }> {
    const reasons: string[] = [];
    const attempt = async (
      fallbackDetail: string,
      catchPrefix: string,
      run: () => Promise<{ ok: boolean; detail?: string }> | { ok: boolean; detail?: string },
    ): Promise<void> => {
      try {
        const result = await run();
        if (!result.ok) reasons.push(result.detail || fallbackDetail);
      } catch (err) {
        reasons.push(`${catchPrefix}：${errorTextOf(err) || "原因未知"}`);
      }
    };
    await attempt("聊天草稿没有保存到本机", "聊天草稿保存检查失败", () => session.prepareDraftForQuit());
    await attempt("互动板草稿还没有保存成功", "互动板草稿保存检查失败", () =>
      interactive.prepareDraftsForQuit({ retry }),
    );
    await attempt("互动板改动还没有保存成功", "互动板保存检查失败", () => interactive.prepareBoardForQuit());
    return reasons.length ? { ok: false, detail: reasons.join("；") } : { ok: true };
  }
  /** 启动可撤销的准备阶段：冻结输入、清掉上一次状态，返回本次请求代次。 */
  function beginQuitPreparationFlow(requestId: string | null): number {
    const token = nextQuitFlowToken();
    activePrepareRequestId = requestId;
    locallyAbortedPrepareId = null;
    beginQuitPreparation();
    chromeFailure.value = null;
    quitStatus.value = null;
    quitDetail.value = "";
    resetQuitPending();
    quitStage.value = "preparing";
    armBusyIndicator();
    return token;
  }
  /** 保存准备失败/超时：回到可撤销的未退出态，给出可读原因与真实重试/取消。 */
  function failQuitPreparation(text: string): void {
    abortQuitPreparation();
    resetQuitStateIdle();
    chromeFailure.value = { kind: "quit", text, retryLabel: "重试退出" };
  }
  /** 壳仍在等 ready 时告知失败，触发壳 abort（后端尚未 shutdown，应用可继续用）。 */
  function rejectShellQuitPrepare(requestId: string, detail: string): void {
    activePrepareRequestId = null;
    locallyAbortedPrepareId = requestId;
    rememberSettledQuitRequest(requestId);
    void sendQuitReady(requestId, false, detail);
  }
  /**
   * 可撤销的保存准备：有界等待保存结果，超时/失败都回到未退出态；底层保存请求不取消，
   * 迟到结果由请求代次与 activePrepareRequestId 失效。壳发起的请求以 ready(false) 告知壳。
   * 返回 true 表示可以进入最终守卫。
   */
  async function prepareForQuit(token: number, requestId: string | null, retry: boolean): Promise<boolean> {
    const preparation = await withTimeout<{ ok: boolean; detail?: string } | typeof QUIT_PREPARE_TIMED_OUT>(
      runSavePreparation(retry).catch((err) => ({
        ok: false,
        detail: "退出保存准备异常：" + (errorTextOf(err) || "原因未知"),
      })),
      QUIT_PREPARE_TIMEOUT_MS,
      QUIT_PREPARE_TIMED_OUT,
    );
    if (!isCurrentQuitFlow(token) || activePrepareRequestId !== requestId || quitStage.value !== "preparing") {
      return false;
    }
    if (preparation === QUIT_PREPARE_TIMED_OUT) {
      // 让迟到的保存结果彻底失效；底层保存请求不取消，继续在后台完成。
      nextQuitFlowToken();
      if (requestId) rejectShellQuitPrepare(requestId, "退出准备超时，保存尚未确认");
      failQuitPreparation("退出准备超时，保存尚未确认，QIO 仍在运行；可重试退出，或取消继续使用。");
      return false;
    }
    if (!preparation.ok) {
      if (requestId) rejectShellQuitPrepare(requestId, preparation.detail ?? "保存准备失败");
      const reason = preparation.detail ?? "草稿没有全部保存成功";
      const unsaved = requestId ? "" : "草稿尚未全部保存，";
      failQuitPreparation(`退出准备失败：${reason}。${unsaved}QIO 仍在运行；可以重试退出，或取消后继续使用。`);
      return false;
    }
    return true;
  }
  /** 退出入口（用户主动退出 / 壳 prepare 握手共用）：进入 preparing → 保存准备 → 最终守卫 → 向壳确认。 */
  async function beginQuitFlow(requestId: string | null, options: { retry?: boolean } = {}): Promise<void> {
    const token = beginQuitPreparationFlow(requestId);
    if (!(await prepareForQuit(token, requestId, options.retry === true))) return;
    enterFinalQuitGuard();
    if (requestId) {
      const accepted = await sendQuitReady(requestId, true);
      if (!isCurrentQuitFlow(token) || activePrepareRequestId !== requestId) return;
      if (accepted !== true) {
        await reconcileAfterIpcFailure(
          token,
          accepted === false ? "壳没有接受这次退出准备" : "无法确认壳是否接受了退出准备",
        );
      }
      return;
    }
    try {
      const outcome = await requestClose("quit", { prepared: true });
      if (!isCurrentQuitFlow(token) || quitStage.value !== "closing") return;
      // 壳快速返回 quitting=true 即正常受理；之后只由事件 / 状态核对决定结果。
      if (outcome && outcome.quitting === true) return;
      await reconcileAfterIpcFailure(token, "壳没有接受退出请求");
    } catch (err) {
      if (!isCurrentQuitFlow(token) || quitStage.value !== "closing") return;
      await reconcileAfterIpcFailure(token, `发送退出请求失败：${errorTextOf(err) || "原因未知"}`);
    }
  }
  /** 前端自己点退出：先保存准备，成功后才启动最终守卫并调用 request_close(prepared=true)。 */
  async function beginUserQuit(options: { retry?: boolean } = {}): Promise<void> {
    if (quitStage.value !== "idle") return;
    await beginQuitFlow(null, options);
  }

  /* ---- 壳事件：prepare / quit-requested / quit-failed / quit-aborted ---- */
  /** 壳发起准备：立即 ACK（不等待），做保存准备；成功才进入最终守卫并 ready(true)。 */
  async function onShellQuitPrepare(payload?: unknown): Promise<void> {
    const requestId = closeRequestIdOf(payload);
    if (!requestId) return;
    // 先立即 ACK：即使 ACK 调用本身失联 / 失败，也不阻塞本地保存准备。
    void ackQuitPrepare(requestId);
    // 已进入关闭 / 失败 / 处理态：协议允许忽略后续 prepare；同一请求的重复 prepare 幂等忽略。
    if (isQuitPastPreparation()) return;
    if (quitStage.value === "preparing" && activePrepareRequestId === requestId) return;
    await beginQuitFlow(requestId);
  }
  /** 壳通知进入关闭（新壳在 prepare 后发；旧壳直接发）：置最终守卫、断 SSE。 */
  function onShellQuitRequested(payload?: unknown): void {
    const requestId = closeRequestIdOf(payload);
    nextQuitFlowToken();
    activePrepareRequestId = null;
    if (quitStage.value === "failed") return;
    if (quitStage.value === "waiting" || quitStage.value === "unknown") {
      // 已经在明确处理态：壳的关闭通知确认它仍在收尾，不把已有状态降级 / 清掉。
      if (requestId) rememberSettledQuitRequest(requestId);
      setQuitSsePaused(true);
      enterQuitWaiting();
      return;
    }
    if (quitStage.value !== "closing") {
      noteShellQuit();
      // 旧测试替身 / 旧壳里 noteShellQuit 可能没落到守卫：这里确保最终守卫已置上。
      enterFinalQuitGuard();
    } else {
      setQuitSsePaused(true);
      armBusyIndicator();
      armQuitReconcile();
    }
    if (requestId) rememberSettledQuitRequest(requestId);
  }
  /** 壳已进入关闭但预算耗尽 / 核验失败：应用仍打开，不可撤销。 */
  function onShellQuitFailed(payload?: unknown): void {
    const next = parseQuitStatus(payload);
    if (!next) return;
    nextQuitFlowToken();
    activePrepareRequestId = null;
    quitStatus.value = next;
    enterQuitTerminal("failed", next.detail || "后端收尾失败或未能核验");
  }
  /** 壳 abort：只发生在后端 shutdown 之前，可安全取消并继续使用。 */
  function onShellQuitAborted(payload?: unknown): void {
    const requestId = closeRequestIdOf(payload);
    const rawDetail = payload && typeof payload === "object" ? (payload as { detail?: unknown }).detail : "";
    const detail = typeof rawDetail === "string" ? rawDetail.trim() : "";
    if (quitStage.value === "failed") return;
    if (requestId && requestId === locallyAbortedPrepareId) {
      locallyAbortedPrepareId = null;
      rememberSettledQuitRequest(requestId);
      return;
    }
    if (
      requestId &&
      (settledQuitRequestIds.includes(requestId) || (activePrepareRequestId && requestId !== activePrepareRequestId))
    ) {
      return;
    }
    if (quitStage.value === "idle") {
      activePrepareRequestId = null;
      return;
    }
    if (requestId) rememberSettledQuitRequest(requestId);
    handleSafeAbort(detail || "壳取消了这次退出");
  }

  /* ---- 异常处理：继续等待 / 二次确认强制退出（按壳真实状态与 canForce 决定可用性） ---- */
  /** 是否提供真正可用的强制退出：unknown 无状态可查时也允许确认后尝试；其余按壳的 canForce。 */
  function canForceQuit(): boolean {
    if (!isQuitRecoveryStage()) return false;
    if (quitStage.value === "unknown") return true;
    return quitStatus.value?.canForce !== false;
  }
  /** 继续等待：只调用 qio_quit_continue_wait 重试等待/核验，不重复发起关闭。 */
  async function handleContinueWait(): Promise<void> {
    if (!isQuitRecoveryStage() || recoveryPending.value) return;
    recoveryPending.value = "continue";
    forceConfirmOpen.value = false;
    const token = quitFlowToken;
    try {
      const next = await withTimeout(continueQuitWait(), QUIT_CONTINUE_WAIT_TIMEOUT_MS, null);
      if (!isCurrentQuitFlow(token)) return;
      if (next) {
        applyQuitStatus(next, { recovery: true });
        return;
      }
      const text = "继续等待失败：无法获取退出状态（详见日志），请稍后重试";
      if (quitStage.value === "failed") quitDetail.value = text;
      else enterQuitTerminal("unknown", text);
    } finally {
      if (isCurrentQuitFlow(token)) recoveryPending.value = null;
    }
  }
  function requestForceQuit(): void {
    if (!isQuitRecoveryStage() || recoveryPending.value || !canForceQuit()) return;
    forceConfirmOpen.value = true;
  }
  function cancelForceQuit(): void {
    if (recoveryPending.value === "force") return;
    forceConfirmOpen.value = false;
  }
  /** 二次确认后的强制退出：明确风险说明已在面板展示，这里才真正调用 qio_force_quit。 */
  async function confirmForceQuit(): Promise<void> {
    if (!isQuitRecoveryStage() || recoveryPending.value || !forceConfirmOpen.value || !canForceQuit()) return;
    recoveryPending.value = "force";
    const token = quitFlowToken;
    try {
      const next = await withTimeout(forceQuit(), QUIT_FORCE_TIMEOUT_MS, null);
      if (!isCurrentQuitFlow(token)) return;
      forceConfirmOpen.value = false;
      if (!next) {
        quitDetail.value = "强制退出请求没有送达壳（详见日志）；可以稍后重试";
      } else if (next.state === "idle") {
        quitStatus.value = next;
        quitDetail.value = "强制退出没有生效：壳当前不在可强制的关闭流程中";
      } else {
        applyQuitStatus(next, { recovery: true, failedDetail: "强制退出后仍有进程没有退出" });
      }
    } finally {
      if (isCurrentQuitFlow(token)) recoveryPending.value = null;
    }
  }

  /** 卸载时让进行中的异步流程失效，并清掉计时器、inert 与捕获监听。 */
  function disposeQuitFlow(): void {
    quitFlowToken += 1;
    stopBusyIndicator();
    clearQuitReconcile();
    setQuitInert(false);
    for (const name of QUIT_BLOCKED_DOM_EVENTS) {
      document.removeEventListener(name, blockQuitDomEvent, true);
    }
  }

  return {
    chromeFailure,
    stage: quitStage,
    busyVisible: quitBusyVisible,
    frozen: quitFrozen,
    panelText: quitPanelText,
    forceAvailable: quitForceAvailable,
    forceConfirmOpen,
    forcePending,
    continueWaitPending,
    beginUserQuit,
    handleContinueWait,
    requestForceQuit,
    cancelForceQuit,
    confirmForceQuit,
    onShellQuitPrepare,
    onShellQuitRequested,
    onShellQuitFailed,
    onShellQuitAborted,
    isQuitInteractiveTarget,
    closeRequestIdOf,
    disposeQuitFlow,
  };
}
