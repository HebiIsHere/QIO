/**
 * #12 关闭请求 ID 接线（前端侧，D 定义协议 / A 消费）。
 *
 * 真实故障面（0.3.5 安装版）：
 * - 前端把「每次 ask 都复位」当成事实：对话框开着时再来一次真实关闭请求会被
 *   `if (busy || askOpen) return` 直接丢掉 —— 连 ACK 都不发，壳 1.8s 后按「无应答」
 *   兜底隐藏到托盘，用户按了关闭却什么都没发生；
 * - 忙（正在退出）时同样不 ACK；
 * - 取消只关自己的框，从不通知壳，壳仍停在等待态。
 *
 * 冻结协议：事件 payload { request_id }，回执 ackCloseRequest(requestId)，
 * 取消 cancelCloseRequest(requestId)。旧请求的 ack/cancel 结果不能清掉新请求。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import WindowChrome from "../WindowChrome.vue";
import { resetQuitGuard } from "../../services/quitGuard";
import { applyWindowFrameState, normalizeWindowState } from "../../composables/useWindowFrame";

const mocks = vi.hoisted(() => {
  const listeners = new Map<string, (payload?: unknown) => void>();
  const unlisten = vi.fn();
  const win = {
    minimize: vi.fn(async () => {}),
    toggleMaximize: vi.fn(async () => {}),
    close: vi.fn(async () => {}),
    isMaximized: vi.fn(async () => false),
    onResized: vi.fn(async () => unlisten),
  };
  const ack = vi.fn(async (requestId: string | null) => ({
    accepted: true,
    request_id: requestId,
    state: "pending",
  }));
  /** 取消：默认立即成功；用例可改成手动 resolve 的 deferred。 */
  const cancelState: { deferred: boolean; resolvers: Array<(v: unknown) => void> } = {
    deferred: false,
    resolvers: [],
  };
  const cancel = vi.fn(async (requestId: string | null) => {
    if (cancelState.deferred) {
      return await new Promise((resolve) => cancelState.resolvers.push(resolve));
    }
    return { accepted: true, request_id: requestId, state: "cancelled" };
  });
  const requestClose = vi.fn(async (action: string) => ({
    action,
    hidden: action === "tray",
    quitting: action === "quit",
    detail: "fake",
  }));
  return { listeners, unlisten, win, ack, cancel, cancelState, requestClose };
});

vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => mocks.win }));
vi.mock("../../services/desktop", () => ({
  inTauriShell: () => true,
  listenShellEvent: vi.fn(async (event: string, cb: (payload?: unknown) => void) => {
    mocks.listeners.set(event, cb);
    return mocks.unlisten;
  }),
  requestClose: mocks.requestClose,
  ackCloseRequest: mocks.ack,
  cancelCloseRequest: mocks.cancel,
  syncCloseBehaviorToShell: vi.fn(async () => {}),
  noteShellQuit: vi.fn(),
  setHitRegions: vi.fn(async () => true),
  listenWindowState: vi.fn(async () => mocks.unlisten),
  listenCaptionHover: vi.fn(async () => mocks.unlisten),
  listenFrameReady: vi.fn(async () => mocks.unlisten),
  getWindowFrame: vi.fn(async () => null),
}));
vi.mock("../../services/api", () => ({
  api: {
    getUISettings: vi.fn(async () => ({ typewriter_cps: 50, close_behavior: "ask" })),
    updateUISettings: vi.fn(async () => ({ ok: true, typewriter_cps: 50 })),
    updateCloseBehavior: vi.fn(async (behavior: string) => ({
      ok: true,
      typewriter_cps: 50,
      close_behavior: behavior,
    })),
  },
}));
vi.mock("../../router", async () => {
  const { ref } = await import("vue");
  return {
    default: { currentRoute: ref({ name: "conversation", fullPath: "/conversation" }), push: vi.fn() },
  };
});

let wrapper: VueWrapper | null = null;

async function mountChrome(): Promise<VueWrapper> {
  const pinia = createPinia();
  setActivePinia(pinia);
  wrapper = mount(WindowChrome, { global: { plugins: [pinia] }, attachTo: document.body });
  await flushPromises();
  await flushPromises();
  return wrapper;
}

/** 壳发来的 ask 问询（新协议：带 request_id）。 */
async function emitAsk(requestId?: string): Promise<void> {
  const cb = mocks.listeners.get("qio://close-requested");
  expect(cb).toBeTypeOf("function");
  cb?.(requestId === undefined ? { forcedBehavior: null } : { request_id: requestId });
  await flushPromises();
  await flushPromises();
}

function dialog(w: VueWrapper) {
  return w.find('[role="dialog"]');
}

beforeEach(() => {
  mocks.listeners.clear();
  mocks.ack.mockClear();
  mocks.cancel.mockClear();
  mocks.requestClose.mockClear();
  mocks.cancelState.deferred = false;
  mocks.cancelState.resolvers.length = 0;
  resetQuitGuard();
  (globalThis as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  applyWindowFrameState(normalizeWindowState({ state: "normal", frame: "css" }));
});

afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  delete (globalThis as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
  document.body.innerHTML = "";
});

describe("#12 关闭请求 ID：同一次请求只开一个框，但每次到达都要 ACK", () => {
  it("带 ID 的问询：ACK 带回同一个 ID，并弹出一个确认框", async () => {
    const w = await mountChrome();
    await emitAsk("req-1");

    expect(mocks.ack).toHaveBeenCalledTimes(1);
    expect(mocks.ack).toHaveBeenCalledWith("req-1");
    expect(dialog(w).exists()).toBe(true);
  });

  it("同一 ID 重复到达：不重复打开，仍然 ACK，并把焦点拉回已有确认框", async () => {
    const w = await mountChrome();
    await emitAsk("req-1");
    const cancelButton = dialog(w).findAll("button")[2].element as HTMLButtonElement;
    // 焦点先被别人拿走，模拟用户在框外点了别处
    (w.find('button[aria-label="设置"]').element as HTMLButtonElement).focus();
    expect(document.activeElement).not.toBe(cancelButton);

    await emitAsk("req-1");

    expect(w.findAll('[role="dialog"]')).toHaveLength(1);
    expect(mocks.ack).toHaveBeenCalledTimes(2);
    expect(mocks.ack).toHaveBeenLastCalledWith("req-1");
    expect(document.activeElement).toBe(cancelButton);
  });

  it("忙（正在退出）时收到关闭请求：也要 ACK，但不重复弹框", async () => {
    const w = await mountChrome();
    // 壳侧退出通知 → busy
    mocks.listeners.get("qio://quit-requested")?.();
    await flushPromises();
    expect(w.find(".close-busy").exists()).toBe(true);

    await emitAsk("req-busy");

    expect(mocks.ack).toHaveBeenCalledWith("req-busy");
    expect(dialog(w).exists()).toBe(false);
  });

  it("确认框已开着时来了新 ID：替换当前请求 ID（取消时取消的是新 ID），不叠第二个框", async () => {
    const w = await mountChrome();
    await emitAsk("req-1");
    await emitAsk("req-2");

    expect(w.findAll('[role="dialog"]')).toHaveLength(1);
    expect(mocks.ack).toHaveBeenLastCalledWith("req-2");

    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(mocks.cancel).toHaveBeenCalledWith("req-2");
    expect(dialog(w).exists()).toBe(false);
  });

  it("旧壳问询没有 request_id：ACK 仍发（null），确认框照常出现", async () => {
    const w = await mountChrome();
    await emitAsk();

    expect(mocks.ack).toHaveBeenCalledTimes(1);
    expect(mocks.ack).toHaveBeenCalledWith(null);
    expect(dialog(w).exists()).toBe(true);
  });
});

describe("#12 取消：取消当前 ID 成功后才是真的结束", () => {
  it("点取消：先 cancelCloseRequest(当前 ID)，成功后关框", async () => {
    const w = await mountChrome();
    await emitAsk("req-9");

    mocks.cancelState.deferred = true;
    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();

    expect(mocks.cancel).toHaveBeenCalledWith("req-9");
    // 壳还没确认取消：框不能先消失（否则真实状态与界面不一致）
    expect(dialog(w).exists()).toBe(true);

    mocks.cancelState.resolvers.shift()?.({ accepted: true, request_id: "req-9", state: "cancelled" });
    await flushPromises();
    expect(dialog(w).exists()).toBe(false);
  });

  it("取消进行中来了新请求：旧取消的结果不能关掉新请求的框", async () => {
    const w = await mountChrome();
    await emitAsk("req-old");

    mocks.cancelState.deferred = true;
    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(dialog(w).exists()).toBe(true);

    // 用户点了取消，但壳已经开始了**下一次**真实关闭：新 ID 到达 → 更新当前请求
    await emitAsk("req-new");
    expect(dialog(w).exists()).toBe(true);

    // 旧请求的取消结果此刻才回来：不能让新请求的框消失
    mocks.cancelState.resolvers.shift()?.({ accepted: false, request_id: "req-old", state: "none" });
    await flushPromises();
    expect(dialog(w).exists()).toBe(true);

    // 新请求的取消仍然作用于新 ID
    mocks.cancelState.deferred = false;
    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(mocks.cancel).toHaveBeenLastCalledWith("req-new");
    expect(dialog(w).exists()).toBe(false);
  });

  it("Esc 与取消按钮走同一条取消路径", async () => {
    const w = await mountChrome();
    await emitAsk("req-esc");
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await flushPromises();
    expect(mocks.cancel).toHaveBeenCalledWith("req-esc");
    expect(dialog(w).exists()).toBe(false);
  });

  it("选择托盘/退出会结束当前请求：之后再取消不会取消一个已经结束的 ID", async () => {
    const w = await mountChrome();
    await emitAsk("req-tray");
    await dialog(w).findAll("button")[0].trigger("click");
    await flushPromises();
    expect(mocks.requestClose).toHaveBeenCalledWith("tray");
    expect(dialog(w).exists()).toBe(false);

    mocks.cancel.mockClear();
    await emitAsk("req-quit");
    await dialog(w).findAll("button")[1].trigger("click");
    await flushPromises();
    expect(mocks.requestClose).toHaveBeenLastCalledWith("quit");
    expect(mocks.cancel).not.toHaveBeenCalled();
  });
});
