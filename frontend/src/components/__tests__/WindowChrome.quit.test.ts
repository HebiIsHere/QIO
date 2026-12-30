/**
 * D · WindowChrome 退出交互（QIO 退出专项）。
 *
 * 锁定与 Rust 壳的协议行为：
 * - 用户退出：冻结新操作 → 保存准备（失败可重试 / 取消）→ 最终守卫 + 断 SSE →
 *   request_close(quit, prepared=true)；正常返回 quitting=true 不误报失败；
 * - 壳发起：立即 qio_quit_prepare_ack（不等待、失联不阻塞），保存完成才 ready(true)；
 *   保存失败 ready(false, 原因) 且不进入最终守卫、不断 SSE；
 * - 壳 abort 才恢复可用；10s 旧超时不再误报，4s 对账无响应 / failed 给明确处理态；
 * - 最终失败后：无取消继续使用，只有继续等待（qio_quit_continue_wait）与二次确认强制退出；
 * - 快速退出无新增弹窗；稍慢才显示现有「正在退出 QIO…」；
 * - 准备 / 关闭 / 处理态冻结输入与点击。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import WindowChrome from "../WindowChrome.vue";
import { useUiStore } from "../../stores/ui";
import { useSessionStore } from "../../stores/session";
import { useInteractiveStore } from "../../stores/interactive";
import { useEventStore } from "../../stores/events";
import {
  QUIT_RECONCILE_AFTER_MS,
  beginQuitGuard,
  isQuitFinal,
  isQuitting,
  quitPhase,
  resetQuitGuard,
} from "../../services/quitGuard";

const mocks = vi.hoisted(() => {
  const unlisten = vi.fn();
  const listeners = new Map<string, (payload?: unknown) => void>();
  const win = {
    minimize: vi.fn(async () => {}),
    toggleMaximize: vi.fn(async () => {}),
    close: vi.fn(async () => {}),
    isMaximized: vi.fn(async () => false),
    onResized: vi.fn(async () => unlisten),
  };
  const push = vi.fn(async () => undefined);
  const requestClose = vi.fn(async (action: string) => ({
    action: action === "quit" ? "quitting" : action,
    hidden: action === "tray",
    quitting: action === "quit",
    detail: "fake",
  }));
  const ack = vi.fn(async () => undefined);
  const syncBehavior = vi.fn(async () => {});
  const noteQuit = vi.fn();
  const ackQuitPrepare = vi.fn(async (_requestId: string): Promise<any> => true);
  const sendQuitReady = vi.fn(async (_requestId: string, _ok: boolean, _detail?: string): Promise<any> => true);
  const getQuitStatus = vi.fn(async (): Promise<any> => ({
    state: "closing",
    backendPid: null,
    graceful: false,
    forced: false,
    verified: false,
    survivors: [],
    detail: "",
    canForce: true,
  }));
  const continueQuitWait = vi.fn(async (): Promise<any> => null);
  const forceQuit = vi.fn(async (): Promise<any> => null);
  const listen = vi.fn(async (event: string, cb: (payload?: unknown) => void) => {
    listeners.set(event, cb);
    return unlisten;
  });
  const getUISettings = vi.fn(async () => ({ typewriter_cps: 50, close_behavior: "ask" }));
  const updateCloseBehavior = vi.fn(async (behavior: string) => ({
    ok: true,
    typewriter_cps: 50,
    close_behavior: behavior,
  }));
  return {
    unlisten, listeners, win, push, requestClose, ack, syncBehavior, noteQuit,
    ackQuitPrepare, sendQuitReady, getQuitStatus, continueQuitWait, forceQuit, listen,
    getUISettings, updateCloseBehavior,
  };
});

vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => mocks.win }));
vi.mock("../../services/desktop", () => ({
  inTauriShell: () => true,
  listenShellEvent: mocks.listen,
  requestClose: mocks.requestClose,
  ackCloseRequest: mocks.ack,
  syncCloseBehaviorToShell: mocks.syncBehavior,
  noteShellQuit: mocks.noteQuit,
  ackQuitPrepare: mocks.ackQuitPrepare,
  sendQuitReady: mocks.sendQuitReady,
  getQuitStatus: mocks.getQuitStatus,
  continueQuitWait: mocks.continueQuitWait,
  forceQuit: mocks.forceQuit,
  setHitRegions: vi.fn(async () => true),
  listenWindowState: vi.fn(async () => mocks.unlisten),
  listenCaptionHover: vi.fn(async () => mocks.unlisten),
  listenFrameReady: vi.fn(async () => mocks.unlisten),
  getWindowFrame: vi.fn(async () => null),
}));
vi.mock("../../services/api", () => ({
  api: {
    getUISettings: mocks.getUISettings,
    updateUISettings: vi.fn(async () => ({ ok: true, typewriter_cps: 50 })),
    updateCloseBehavior: mocks.updateCloseBehavior,
  },
}));
vi.mock("../../router", async () => {
  const { ref } = await import("vue");
  const currentRoute = ref({ name: "conversation" });
  return { default: { currentRoute, push: mocks.push } };
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function flushMicrotasks(rounds = 12): Promise<void> {
  for (let i = 0; i < rounds; i += 1) await Promise.resolve();
}

async function mountChrome() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const session = useSessionStore(pinia);
  const interactive = useInteractiveStore(pinia);
  const events = useEventStore(pinia);
  const chatPrep = vi.spyOn(session, "prepareDraftForQuit").mockReturnValue({ ok: true });
  const boardPrep = vi.spyOn(interactive, "prepareDraftsForQuit").mockResolvedValue({ ok: true });
  const boardSavePrep = vi.spyOn(interactive, "prepareBoardForQuit").mockResolvedValue({ ok: true });
  const connectSpy = vi.spyOn(events, "connect").mockImplementation(() => {});
  const disconnectSpy = vi.spyOn(events, "disconnect").mockImplementation(() => {
    events.connected = false;
  });
  events.connected = true;
  const ui = useUiStore();
  ui.loaded = true;
  ui.closeBehavior = "ask";
  const w = mount(WindowChrome, { global: { plugins: [pinia] }, attachTo: document.body });
  await flushPromises();
  await flushPromises();
  return { w, pinia, session, interactive, events, chatPrep, boardPrep, boardSavePrep, connectSpy, disconnectSpy };
}

async function clickQuitFromAsk(w: ReturnType<typeof mount>) {
  const cb = mocks.listeners.get("qio://close-requested");
  expect(cb).toBeTypeOf("function");
  cb?.({});
  await flushPromises();
  const dialog = w.find('[role="dialog"]');
  const quitButton = dialog.findAll("button").find((b) => b.text() === "退出 QIO");
  expect(quitButton, "关闭确认框里应有退出 QIO").toBeTruthy();
  await quitButton!.trigger("click");
  await flushPromises();
}

/** 假定时器环境下的点击流程（不依赖 flushPromises 的调度器）。 */
async function clickQuitWithMicrotasks(w: ReturnType<typeof mount>) {
  const cb = mocks.listeners.get("qio://close-requested");
  expect(cb).toBeTypeOf("function");
  cb?.({});
  await flushMicrotasks();
  await nextTick();
  const quitButton = w
    .find('[role="dialog"]')
    .findAll("button")
    .find((b) => b.text() === "退出 QIO");
  expect(quitButton, "关闭确认框里应有退出 QIO").toBeTruthy();
  await quitButton!.trigger("click");
  await flushMicrotasks();
}

function emitQuitPrepare(requestId: string) {
  const cb = mocks.listeners.get("qio://quit-prepare");
  expect(cb).toBeTypeOf("function");
  cb?.({ request_id: requestId });
}

function emitQuitRequested(requestId: string) {
  const cb = mocks.listeners.get("qio://quit-requested");
  expect(cb).toBeTypeOf("function");
  cb?.({ request_id: requestId });
}

function emitQuitAborted(requestId: string, detail = "") {
  const cb = mocks.listeners.get("qio://quit-aborted");
  expect(cb).toBeTypeOf("function");
  cb?.({ request_id: requestId, detail });
}

function emitQuitFailed(status: Record<string, unknown>) {
  const cb = mocks.listeners.get("qio://quit-failed");
  expect(cb).toBeTypeOf("function");
  cb?.(status);
}

const failedStatus = {
  state: "failed",
  backendPid: 4242,
  graceful: false,
  forced: false,
  verified: false,
  survivors: [5151],
  detail: "退出预算耗尽：后端进程仍未退出",
  canForce: true,
};

function setShell(on: boolean) {
  const g = globalThis as unknown as Record<string, unknown>;
  if (on) g.__TAURI_INTERNALS__ = {};
  else delete g.__TAURI_INTERNALS__;
}

beforeEach(() => {
  vi.clearAllMocks();
  resetQuitGuard();
  setShell(true);
  mocks.listeners.clear();
  mocks.requestClose.mockImplementation(async (action: string) => ({
    action: action === "quit" ? "quitting" : action,
    hidden: action === "tray",
    quitting: action === "quit",
    detail: "fake",
  }));
  mocks.ack.mockResolvedValue(undefined);
  mocks.ackQuitPrepare.mockResolvedValue(true);
  mocks.sendQuitReady.mockResolvedValue(true);
  mocks.continueQuitWait.mockResolvedValue(null);
  mocks.forceQuit.mockResolvedValue(null);
  mocks.getQuitStatus.mockResolvedValue({
    state: "closing",
    backendPid: null,
    graceful: false,
    forced: false,
    verified: false,
    survivors: [],
    detail: "",
    canForce: true,
  });
  mocks.noteQuit.mockImplementation(() => {
    beginQuitGuard();
  });
});

afterEach(() => {
  vi.useRealTimers();
  setShell(false);
  resetQuitGuard();
  document.body.innerHTML = "";
});

describe("用户点退出：保存准备 → 最终守卫 → 壳", () => {
  it("保存期间冻结输入/点击，不提前请求壳；保存成功后断 SSE 并 request_close(quit, prepared)", async () => {
    const gate = deferred<{ ok: boolean }>();
    const { w, boardPrep, boardSavePrep, chatPrep, disconnectSpy } = await mountChrome();
    boardPrep.mockReturnValueOnce(gate.promise);
    const order: string[] = [];
    disconnectSpy.mockImplementation(() => {
      order.push("disconnect");
    });
    mocks.requestClose.mockImplementation(async (action: string) => {
      order.push("request_close");
      return { action: action === "quit" ? "quitting" : action, hidden: false, quitting: action === "quit", detail: "ok" };
    });

    await clickQuitFromAsk(w);

    expect(chatPrep).toHaveBeenCalledTimes(1);
    expect(boardPrep).toHaveBeenCalledTimes(1);
    expect(boardPrep).toHaveBeenCalledWith({ retry: false });
    // 草稿准备尚未完成：板面保存准备还没轮到，壳请求更不能提前发出。
    expect(boardSavePrep).not.toHaveBeenCalled();
    expect(chatPrep.mock.invocationCallOrder[0]).toBeLessThan(boardPrep.mock.invocationCallOrder[0]);
    expect(mocks.requestClose, "保存没完成前不能先让壳退出").not.toHaveBeenCalled();
    expect(isQuitting()).toBe(true);
    expect(quitPhase()).toBe("preparing");
    expect(w.find("[data-quit-freeze]").exists()).toBe(true);
    expect(w.find('[role="dialog"]').exists()).toBe(false);
    // 快速退出不增加弹窗/失败提示；稍慢的「正在退出」此时还没到点。
    expect(w.find(".chrome-failure").exists()).toBe(false);
    expect(w.find(".close-busy").exists()).toBe(false);
    // 冻结期间背景点击与键盘被拦下，设置入口点不动。
    await w.find('button[aria-label="设置"]').trigger("click");
    expect(mocks.push).not.toHaveBeenCalled();
    const key = new KeyboardEvent("keydown", { key: "a", bubbles: true, cancelable: true });
    window.dispatchEvent(key);
    expect(key.defaultPrevented).toBe(true);

    gate.resolve({ ok: true });
    await flushPromises();
    await flushPromises();

    expect(boardSavePrep).toHaveBeenCalledTimes(1);
    expect(boardPrep.mock.invocationCallOrder[0]).toBeLessThan(boardSavePrep.mock.invocationCallOrder[0]);
    expect(boardSavePrep.mock.invocationCallOrder[0]).toBeLessThan(mocks.requestClose.mock.invocationCallOrder[0]);
    expect(mocks.requestClose).toHaveBeenCalledTimes(1);
    expect(mocks.requestClose).toHaveBeenCalledWith("quit", { prepared: true });
    expect(isQuitFinal()).toBe(true);
    expect(order).toEqual(["disconnect", "request_close"]);
    // 正常受理（quitting=true）不显示失败，也不删除最终守卫。
    expect(w.find(".chrome-failure").exists()).toBe(false);
    expect(w.find("[data-quit-final]").exists()).toBe(false);
    expect(w.find("[data-quit-freeze]").exists()).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, 300));
    await nextTick();
    expect(w.find(".close-busy").text()).toContain("正在退出 QIO…");
    w.unmount();
  });

  it("互动板正文保存失败：不请求壳 / 不进入最终守卫，给出可读原因；重试会重新尝试板面保存", async () => {
    const { w, boardSavePrep } = await mountChrome();
    boardSavePrep.mockResolvedValueOnce({ ok: false, detail: "互动板改动没有保存成功：板面保存 500" });
    await clickQuitFromAsk(w);

    expect(boardSavePrep).toHaveBeenCalledTimes(1);
    expect(mocks.requestClose).not.toHaveBeenCalled();
    expect(isQuitting()).toBe(false);
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    expect(failure.text()).toContain("板面保存 500");
    expect(failure.find(".chrome-failure__cancel").exists()).toBe(true);

    boardSavePrep.mockResolvedValueOnce({ ok: true });
    await failure.find(".chrome-failure__retry").trigger("click");
    await flushPromises();
    await flushPromises();
    expect(boardSavePrep).toHaveBeenCalledTimes(2);
    expect(mocks.requestClose).toHaveBeenCalledWith("quit", { prepared: true });
    expect(isQuitFinal()).toBe(true);
    w.unmount();
  });

  it("保存失败阻止退出，显示可读原因；可取消继续使用，重试会真正重跑保存并成功退出", async () => {
    const { w, boardPrep } = await mountChrome();
    boardPrep.mockResolvedValueOnce({ ok: false, detail: "互动板草稿没有保存成功：草稿接口 503" });
    await clickQuitFromAsk(w);

    expect(mocks.requestClose).not.toHaveBeenCalled();
    expect(isQuitting()).toBe(false);
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    expect(failure.text()).toContain("草稿接口 503");
    expect(failure.find(".chrome-failure__retry").exists()).toBe(true);
    expect(failure.find(".chrome-failure__cancel").exists()).toBe(true);

    boardPrep.mockResolvedValueOnce({ ok: true });
    await failure.find(".chrome-failure__retry").trigger("click");
    await flushPromises();
    await flushPromises();
    expect(boardPrep).toHaveBeenLastCalledWith({ retry: true });
    expect(mocks.requestClose).toHaveBeenCalledWith("quit", { prepared: true });
    expect(w.find(".chrome-failure").exists()).toBe(false);
    expect(isQuitFinal()).toBe(true);
    w.unmount();
  });

  it("保存失败后点取消：提示关闭，守卫与操作都恢复可用（真实取消继续使用）", async () => {
    const { w, boardPrep } = await mountChrome();
    boardPrep.mockResolvedValueOnce({ ok: false, detail: "聊天草稿没有保存到本机" });
    await clickQuitFromAsk(w);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    await failure.find(".chrome-failure__cancel").trigger("click");
    await flushPromises();
    expect(w.find(".chrome-failure").exists()).toBe(false);
    expect(isQuitting()).toBe(false);
    expect(quitPhase()).toBe("idle");
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    expect(mocks.requestClose).not.toHaveBeenCalled();
    w.unmount();
  });
});

describe("壳发起退出：prepare 握手", () => {
describe("保存准备有界等待（≤5s 明确处理）", () => {
  it("用户退出保存准备卡住：4s 超时进入可撤销失败态，不取消底层保存；迟到结果不改 UI，重试生效", async () => {
    const gate = deferred<{ ok: boolean }>();
    const { w, boardSavePrep } = await mountChrome();
    boardSavePrep.mockReturnValueOnce(gate.promise);
    vi.useFakeTimers();
    await clickQuitWithMicrotasks(w);
    expect(isQuitting()).toBe(true);
    expect(mocks.requestClose).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(3_999);
    await flushMicrotasks();
    await nextTick();
    expect(w.find(".chrome-failure").exists()).toBe(false);
    expect(quitPhase()).toBe("preparing");

    await vi.advanceTimersByTimeAsync(1);
    await flushMicrotasks();
    await nextTick();
    expect(isQuitting()).toBe(false);
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    expect(failure.text()).toContain("退出准备超时");
    expect(failure.text()).toContain("保存尚未确认");
    expect(failure.find(".chrome-failure__cancel").exists()).toBe(true);
    expect(mocks.requestClose).not.toHaveBeenCalled();

    // 底层保存迟到成功：token 已失效，不得继续进入最终守卫或发起退出。
    gate.resolve({ ok: true });
    await flushMicrotasks();
    await nextTick();
    expect(mocks.requestClose).not.toHaveBeenCalled();
    expect(isQuitting()).toBe(false);
    expect(w.find(".chrome-failure").exists()).toBe(true);

    // 重试真实再跑准备并成功进入最终守卫。
    boardSavePrep.mockResolvedValueOnce({ ok: true });
    await failure.find(".chrome-failure__retry").trigger("click");
    await flushMicrotasks();
    await nextTick();
    expect(boardSavePrep).toHaveBeenCalledTimes(2);
    expect(mocks.requestClose).toHaveBeenCalledWith("quit", { prepared: true });
    expect(isQuitFinal()).toBe(true);
    w.unmount();
  });

  it("壳发起 prepare 保存准备卡住：4s 超时 ready(false) 并进入可撤销失败态；迟到结果不再 ready(true)", async () => {
    const gate = deferred<{ ok: boolean }>();
    const { w, boardSavePrep } = await mountChrome();
    boardSavePrep.mockReturnValueOnce(gate.promise);
    vi.useFakeTimers();
    emitQuitPrepare("req-timeout");
    await flushMicrotasks();
    await nextTick();
    expect(mocks.ackQuitPrepare).toHaveBeenCalledWith("req-timeout");

    await vi.advanceTimersByTimeAsync(3_999);
    await flushMicrotasks();
    await nextTick();
    expect(mocks.sendQuitReady).not.toHaveBeenCalled();
    expect(quitPhase()).toBe("preparing");

    await vi.advanceTimersByTimeAsync(1);
    await flushMicrotasks();
    await nextTick();
    expect(mocks.sendQuitReady).toHaveBeenCalledWith(
      "req-timeout",
      false,
      expect.stringContaining("超时"),
    );
    expect(mocks.sendQuitReady).not.toHaveBeenCalledWith("req-timeout", true);
    expect(isQuitting()).toBe(false);
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    expect(failure.text()).toContain("退出准备超时");
    expect(failure.find(".chrome-failure__cancel").exists()).toBe(true);

    gate.resolve({ ok: true });
    await flushMicrotasks();
    await nextTick();
    expect(mocks.sendQuitReady).not.toHaveBeenCalledWith("req-timeout", true);
    expect(mocks.requestClose).not.toHaveBeenCalled();
    w.unmount();
  });
});

  it("立即 ACK；保存完成前不 ready / 不断 SSE；成功后先断 SSE 再 ready(true)", async () => {
    const gate = deferred<{ ok: boolean }>();
    const { w, boardPrep, boardSavePrep, events, disconnectSpy } = await mountChrome();
    boardPrep.mockReturnValueOnce(gate.promise);
    const order: string[] = [];
    disconnectSpy.mockImplementation(() => {
      order.push("disconnect");
    });
    mocks.sendQuitReady.mockImplementation(async () => {
      order.push("ready");
      return true;
    });

    emitQuitPrepare("req-ok");
    await flushPromises();

    expect(mocks.ackQuitPrepare).toHaveBeenCalledWith("req-ok");
    expect(boardPrep).toHaveBeenCalledTimes(1);
    expect(boardSavePrep).not.toHaveBeenCalled();
    expect(mocks.sendQuitReady).not.toHaveBeenCalled();
    expect(disconnectSpy).not.toHaveBeenCalled();
    expect(quitPhase()).toBe("preparing");
    expect(w.find("[data-quit-freeze]").exists()).toBe(true);
    expect(events.connected).toBe(true);

    gate.resolve({ ok: true });
    await flushPromises();
    await flushPromises();

    expect(boardSavePrep).toHaveBeenCalledTimes(1);
    expect(boardPrep.mock.invocationCallOrder[0]).toBeLessThan(boardSavePrep.mock.invocationCallOrder[0]);
    expect(boardSavePrep.mock.invocationCallOrder[0]).toBeLessThan(mocks.sendQuitReady.mock.invocationCallOrder[0]);
    expect(mocks.sendQuitReady).toHaveBeenCalledWith("req-ok", true);
    expect(isQuitFinal()).toBe(true);
    expect(disconnectSpy).toHaveBeenCalledTimes(1);
    expect(order).toEqual(["disconnect", "ready"]);
    expect(w.find(".chrome-failure").exists()).toBe(false);
    w.unmount();
  });

  it("同一 request_id 的 prepare 重发（恢复/重载补收）：重复 ACK 幂等，不重跑保存准备", async () => {
    const gate = deferred<{ ok: boolean }>();
    const { w, boardPrep } = await mountChrome();
    boardPrep.mockReturnValueOnce(gate.promise);
    emitQuitPrepare("req-dup");
    await flushPromises();
    emitQuitPrepare("req-dup");
    await flushPromises();
    expect(mocks.ackQuitPrepare).toHaveBeenCalledTimes(2);
    expect(boardPrep).toHaveBeenCalledTimes(1);
    expect(mocks.sendQuitReady).not.toHaveBeenCalled();

    gate.resolve({ ok: true });
    await flushPromises();
    await flushPromises();
    expect(mocks.sendQuitReady).toHaveBeenCalledTimes(1);
    expect(mocks.sendQuitReady).toHaveBeenCalledWith("req-dup", true);
    w.unmount();
  });

  it("壳 prepare 时互动板正文保存失败：ready(false, 原因)，不进入最终守卫 / 不断 SSE", async () => {
    const { w, boardSavePrep, disconnectSpy } = await mountChrome();
    boardSavePrep.mockResolvedValueOnce({ ok: false, detail: "互动板改动没有保存成功：板面保存 502" });
    emitQuitPrepare("req-board-fail");
    await flushPromises();
    await flushPromises();

    expect(mocks.ackQuitPrepare).toHaveBeenCalledWith("req-board-fail");
    expect(mocks.sendQuitReady).toHaveBeenCalledWith(
      "req-board-fail",
      false,
      expect.stringContaining("502"),
    );
    expect(mocks.sendQuitReady).not.toHaveBeenCalledWith("req-board-fail", true);
    expect(isQuitting()).toBe(false);
    expect(disconnectSpy).not.toHaveBeenCalled();
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    expect(failure.text()).toContain("502");
    expect(failure.find(".chrome-failure__cancel").exists()).toBe(true);
    w.unmount();
  });

  it("保存失败：ready(false, 原因)，不进入最终守卫 / 不断 SSE；可重试与取消", async () => {
    const { w, boardPrep, disconnectSpy } = await mountChrome();
    boardPrep.mockResolvedValueOnce({ ok: false, detail: "草稿删除还没有同步成功：删除接口 502" });
    emitQuitPrepare("req-fail");
    await flushPromises();
    await flushPromises();

    expect(mocks.ackQuitPrepare).toHaveBeenCalledWith("req-fail");
    expect(mocks.sendQuitReady).toHaveBeenCalledWith(
      "req-fail",
      false,
      expect.stringContaining("502"),
    );
    expect(mocks.sendQuitReady).not.toHaveBeenCalledWith("req-fail", true);
    expect(isQuitting()).toBe(false);
    expect(disconnectSpy).not.toHaveBeenCalled();
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    expect(failure.text()).toContain("502");
    expect(failure.find(".chrome-failure__retry").exists()).toBe(true);
    expect(failure.find(".chrome-failure__cancel").exists()).toBe(true);
    w.unmount();
  });

  it("壳 abort（准备期间）：恢复可用；迟到的保存结果不再 ready，重试可重新走用户退出", async () => {
    const gate = deferred<{ ok: boolean }>();
    const { w, boardPrep } = await mountChrome();
    boardPrep.mockReturnValueOnce(gate.promise);
    emitQuitPrepare("req-abort");
    await flushPromises();
    expect(w.find("[data-quit-freeze]").exists()).toBe(true);

    emitQuitAborted("req-abort", "等待保存准备超时");
    await flushPromises();
    expect(isQuitting()).toBe(false);
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    expect(failure.text()).toContain("退出已取消");
    expect(failure.text()).toContain("等待保存准备超时");
    expect(failure.find(".chrome-failure__cancel").exists()).toBe(true);
    expect(mocks.sendQuitReady).not.toHaveBeenCalled();

    // 保存请求在 abort 之后才返回：不得再发 ready 把壳拉回关闭流程。
    gate.resolve({ ok: true });
    await flushPromises();
    expect(mocks.sendQuitReady).not.toHaveBeenCalled();

    boardPrep.mockResolvedValueOnce({ ok: true });
    await failure.find(".chrome-failure__retry").trigger("click");
    await flushPromises();
    await flushPromises();
    expect(mocks.requestClose).toHaveBeenCalledWith("quit", { prepared: true });
    expect(isQuitFinal()).toBe(true);
    w.unmount();
  });

  it("ready 返回 false 且壳状态为 idle：安全撤销最终守卫、恢复 SSE，不留下假退出态", async () => {
    const { w, boardPrep, connectSpy, disconnectSpy } = await mountChrome();
    mocks.sendQuitReady.mockResolvedValueOnce(false);
    mocks.getQuitStatus.mockResolvedValueOnce({
      state: "idle",
      backendPid: null,
      graceful: false,
      forced: false,
      verified: false,
      survivors: [],
      detail: "",
      canForce: false,
    });
    emitQuitPrepare("req-late");
    await flushPromises();
    await flushPromises();
    await flushPromises();

    expect(disconnectSpy).toHaveBeenCalledTimes(1);
    expect(connectSpy).toHaveBeenCalledTimes(1);
    expect(isQuitting()).toBe(false);
    expect(w.find("[data-quit-freeze]").exists()).toBe(false);
    const failure = w.find(".chrome-failure");
    expect(failure.exists()).toBe(true);
    expect(failure.find(".chrome-failure__cancel").exists()).toBe(true);
    w.unmount();
  });

  it("前端失联（ACK 一直不返回）不阻塞保存准备；壳随后发关闭通知仍进入最终守卫并断 SSE", async () => {
    const gate = deferred<{ ok: boolean }>();
    const { w, boardPrep, disconnectSpy } = await mountChrome();
    mocks.ackQuitPrepare.mockReturnValueOnce(new Promise<boolean>(() => {}));
    boardPrep.mockReturnValueOnce(gate.promise);
    emitQuitPrepare("req-noack");
    await flushPromises();

    expect(mocks.ackQuitPrepare).toHaveBeenCalledWith("req-noack");
    expect(boardPrep).toHaveBeenCalledTimes(1);
    expect(mocks.sendQuitReady).not.toHaveBeenCalled();

    // 壳等不到 ack 自行进入 closing：发 quit-requested；前端不再等准备结果，直接最终守卫。
    emitQuitRequested("req-noack");
    await flushPromises();
    expect(isQuitFinal()).toBe(true);
    expect(disconnectSpy).toHaveBeenCalledTimes(1);
    expect(w.find("[data-quit-freeze]").exists()).toBe(true);
    expect(w.find(".chrome-failure").exists()).toBe(false);

    gate.resolve({ ok: true });
    await flushPromises();
    expect(mocks.sendQuitReady).not.toHaveBeenCalled();
    w.unmount();
  });
});

describe("慢退出 / 异常状态 ≤5s 明确化", () => {
  it("4s 对账：仍 closing → 明确的「仍在进行/继续等待」态，不误报失败；旧 10s 也不误报", async () => {
    const { w } = await mountChrome();
    vi.useFakeTimers();
    await clickQuitWithMicrotasks(w);
    expect(isQuitFinal()).toBe(true);
    expect(mocks.requestClose).toHaveBeenCalledTimes(1);
    // 对账窗口从点击时开始算。
    await vi.advanceTimersByTimeAsync(QUIT_RECONCILE_AFTER_MS - 1);
    expect(mocks.getQuitStatus).not.toHaveBeenCalled();
    expect(w.find("[data-quit-waiting]").exists()).toBe(false);

    await vi.advanceTimersByTimeAsync(1);
    await flushMicrotasks();
    await nextTick();
    expect(mocks.getQuitStatus).toHaveBeenCalledTimes(1);
    expect(w.find("[data-quit-waiting]").exists()).toBe(true);
    expect(w.find("[data-quit-final]").exists()).toBe(false);
    expect(w.find(".chrome-failure__cancel").exists()).toBe(false);
    expect(w.find("[data-quit-freeze]").exists()).toBe(true);

    // 再推进 10s（旧超时点）：壳仍在正常预算内收尾时绝不误报失败。
    await vi.advanceTimersByTimeAsync(10_000);
    await flushMicrotasks();
    await nextTick();
    expect(w.find("[data-quit-final]").exists()).toBe(false);
    expect(w.find("[data-quit-waiting]").exists()).toBe(true);
    w.unmount();
  });

  it("4s 对账：壳状态查询无响应 → 5s 内进入「无法确认退出状态」，有继续等待与需确认的强制退出", async () => {
    const { w } = await mountChrome();
    mocks.getQuitStatus.mockImplementationOnce(() => new Promise(() => {}));
    vi.useFakeTimers();
    await clickQuitWithMicrotasks(w);
    await vi.advanceTimersByTimeAsync(QUIT_RECONCILE_AFTER_MS);
    expect(w.find("[data-quit-unknown]").exists()).toBe(false);
    // 状态查询最多等 1s：总时长 ≤5s 给出明确处理态。
    await vi.advanceTimersByTimeAsync(1_000);
    await flushMicrotasks();
    await nextTick();
    expect(w.find("[data-quit-unknown]").exists()).toBe(true);
    expect(w.find("[data-quit-final]").exists()).toBe(false);
    expect(w.find(".chrome-failure__cancel").exists()).toBe(false);
    expect(w.find("[data-quit-continue-wait]").exists()).toBe(true);
    expect(w.find("[data-quit-force]").exists()).toBe(true);
    // 强制退出仍需二次确认。
    await w.find("[data-quit-force]").trigger("click");
    expect(mocks.forceQuit).not.toHaveBeenCalled();
    expect(w.find("[data-quit-force-risk]").text()).toContain("未保存的改动可能丢失");
    await w.find("[data-quit-force-confirm]").trigger("click");
    await flushMicrotasks();
    expect(mocks.forceQuit).toHaveBeenCalledTimes(1);
    w.unmount();
  });

  it("对账发现 preparing+frontendUnresponsive：诚实展示等待前端确认（不报失败/可取消），按 canForce 提供强制退出", async () => {
    const { w } = await mountChrome();
    const unresponsiveStatus = {
      state: "preparing",
      backendPid: 4242,
      graceful: false,
      forced: false,
      verified: false,
      survivors: [],
      detail: "前端未在 1200ms 内应答退出准备，正在等待前端确认",
      canForce: true,
      frontendUnresponsive: true,
      requestId: "req-unresponsive",
    };
    mocks.getQuitStatus.mockResolvedValueOnce(unresponsiveStatus);
    vi.useFakeTimers();
    await clickQuitWithMicrotasks(w);
    await vi.advanceTimersByTimeAsync(QUIT_RECONCILE_AFTER_MS);
    await flushMicrotasks();
    await nextTick();
    const panel = w.find("[data-quit-waiting]");
    expect(panel.exists()).toBe(true);
    expect(w.find("[data-quit-final]").exists()).toBe(false);
    expect(w.find("[data-quit-unknown]").exists()).toBe(false);
    expect(panel.text()).toContain("退出尚未进入关闭");
    expect(panel.text()).toContain("等待前端确认");
    expect(panel.text()).not.toContain("取消继续使用");
    expect(w.find(".chrome-failure__cancel").exists()).toBe(false);
    expect(w.find("[data-quit-continue-wait]").exists()).toBe(true);
    expect(w.find("[data-quit-force]").exists()).toBe(true);
    // 强制退出仍需二次确认：第一次点只展开风险说明，不调用壳。
    await w.find("[data-quit-force]").trigger("click");
    expect(w.find("[data-quit-force-risk]").exists()).toBe(true);
    expect(mocks.forceQuit).not.toHaveBeenCalled();
    w.unmount();
  });

  it("最终失败（quit-failed）：无取消，继续等待调用 qio_quit_continue_wait 不重发关闭，强制退出需二次确认", async () => {
    const { w } = await mountChrome();
    await clickQuitFromAsk(w);
    await flushPromises();
    expect(mocks.requestClose).toHaveBeenCalledTimes(1);

    emitQuitFailed(failedStatus);
    await flushPromises();
    const panel = w.find("[data-quit-final]");
    expect(panel.exists()).toBe(true);
    expect(panel.text()).toContain("退出预算耗尽");
    expect(w.find("[data-quit-freeze]").exists()).toBe(true);
    expect(w.find(".chrome-failure__cancel").exists()).toBe(false);
    expect(panel.text()).not.toContain("取消继续使用");
    expect(panel.findAll("button").map((b) => b.text())).toEqual(["继续等待", "强制退出"]);

    mocks.continueQuitWait.mockResolvedValueOnce(failedStatus);
    await panel.find("[data-quit-continue-wait]").trigger("click");
    await flushPromises();
    expect(mocks.continueQuitWait).toHaveBeenCalledTimes(1);
    expect(mocks.requestClose).toHaveBeenCalledTimes(1);
    expect(w.find("[data-quit-final]").exists()).toBe(true);

    // 第一次点强制退出只展开风险说明，不调用壳；返回等待也不调用。
    await w.find("[data-quit-force]").trigger("click");
    expect(mocks.forceQuit).not.toHaveBeenCalled();
    expect(w.find("[data-quit-force-risk]").exists()).toBe(true);
    expect(w.find("[data-quit-force-risk]").text()).toContain("未保存的改动可能丢失");
    expect(w.find("[data-quit-force-confirm]").text()).toContain("确认强制退出");
    await w.find("[data-quit-force-cancel]").trigger("click");
    expect(mocks.forceQuit).not.toHaveBeenCalled();
    expect(w.find("[data-quit-force-risk]").exists()).toBe(false);

    await w.find("[data-quit-force]").trigger("click");
    await w.find("[data-quit-force-confirm]").trigger("click");
    await flushPromises();
    expect(mocks.forceQuit).toHaveBeenCalledTimes(1);
    expect(mocks.requestClose).toHaveBeenCalledTimes(1);
    w.unmount();
  });

  it("仍在收尾后的周期对账发现 failed：同样进入最终失败态且不提供取消", async () => {
    const { w } = await mountChrome();
    vi.useFakeTimers();
    await clickQuitWithMicrotasks(w);
    await vi.advanceTimersByTimeAsync(QUIT_RECONCILE_AFTER_MS);
    await flushMicrotasks();
    await nextTick();
    expect(w.find("[data-quit-waiting]").exists()).toBe(true);

    mocks.getQuitStatus.mockResolvedValueOnce(failedStatus);
    await vi.advanceTimersByTimeAsync(5_000);
    await flushMicrotasks();
    await nextTick();
    expect(w.find("[data-quit-final]").exists()).toBe(true);
    expect(w.find("[data-quit-waiting]").exists()).toBe(false);
    expect(w.find(".chrome-failure__cancel").exists()).toBe(false);
    expect(w.find("[data-quit-continue-wait]").exists()).toBe(true);
    w.unmount();
  });
});
