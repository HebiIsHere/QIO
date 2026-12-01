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
 *
 * 0.3.5 第二轮 #12：壳会拒绝**已经结束**的旧请求回执（accepted=false）。迟到的旧事件
 * 既不能重新弹框，也不能把当前 ID 换回旧请求 —— 否则用户下一次点取消，取消的是壳里
 * 早就结束的 ID，真正在等待的新请求没人应答（用户按了取消，窗口却既不关也不响应）。
 * 回执结果只对「仍然是当前那一个请求」生效：已取消/已作答的 ID 有墓碑，ACK 晚到成功
 * 也不许复活；不同旧 ID 的 ACK 不许覆盖更新的请求。
 *
 * 0.3.5 第三轮 #12（本文件新增用例）：壳的 request_id 是 `<进程PID>-<递增序号>`
 * （src-tauri/src/close_request.rs 的 begin()）。旧请求 4242-1 已超时，它的事件可能在新
 * 请求 4242-2 之后才到达 —— 前端必须按**数值序号**判新旧（字符串排序会把 "4242-9" 判成
 * 比 "4242-10" 新）。低代次事件仍必须 ACK，但不许覆盖最高代次、不许改当前 ID、不许弹框
 * 或抢焦点；ACK 回来之后还要重新校验「该 ID 未结束 / 仍是最高代次 / accepted===true
 * 且 result.request_id 指向它」。否则壳接受 4242-2 的有效回执会被丢弃，而壳已把 4242-2
 * 标成 dialog-shown、停掉 1.8s 兜底 —— 新请求被彻底吞掉（用户按了关闭，既没弹框、
 * 壳也不再兜底隐藏）。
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
  /**
   * ACK：默认接受当前请求。用例可以排队覆盖下一个 ACK 的结果（迟到的旧事件返回
   * accepted:false），或改成手动 resolve 的 deferred（回执晚于取消才返回）。
   */
  const ackState: {
    deferred: boolean;
    resolvers: Array<(v: unknown) => void>;
    results: unknown[];
  } = { deferred: false, resolvers: [], results: [] };
  const ack = vi.fn(async (requestId: string | null) => {
    if (ackState.results.length) return ackState.results.shift();
    if (ackState.deferred) {
      return await new Promise((resolve) => ackState.resolvers.push(resolve));
    }
    return { accepted: true, request_id: requestId, state: "pending" };
  });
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
  return { listeners, unlisten, win, ack, ackState, cancel, cancelState, requestClose };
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

/** 当前壳关闭请求 ID：直接读 setup 状态，用来验证旧 ID 没有「复活」。 */
function currentIdOf(w: VueWrapper): string | null {
  return (w.vm as unknown as { currentCloseRequestId: string | null }).currentCloseRequestId ?? null;
}

beforeEach(() => {
  mocks.listeners.clear();
  mocks.ack.mockClear();
  mocks.cancel.mockClear();
  mocks.requestClose.mockClear();
  mocks.ackState.deferred = false;
  mocks.ackState.resolvers.length = 0;
  mocks.ackState.results.length = 0;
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

  it("取消之后同一旧事件的迟到回执被壳拒绝（accepted:false）：不重新弹框、当前 ID 不复活", async () => {
    const w = await mountChrome();
    await emitAsk("req-old");
    expect(dialog(w).exists()).toBe(true);
    expect(currentIdOf(w)).toBe("req-old");

    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(dialog(w).exists()).toBe(false);
    expect(currentIdOf(w)).toBe(null);

    // 壳在取消时已经结束这个请求：同一个旧事件这时才到，回执只能被拒绝
    mocks.ackState.results.push({ accepted: false, request_id: "req-old", state: "cancelled" });
    await emitAsk("req-old");

    expect(mocks.ack).toHaveBeenLastCalledWith("req-old"); // 每次到达都要 ACK
    expect(dialog(w).exists()).toBe(false); // 不重新弹框
    expect(currentIdOf(w)).toBe(null); // 当前 ID 不复活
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

  it("取消旧请求后打开新请求，再收到迟到的旧事件：下一次取消作用于新请求", async () => {
    const w = await mountChrome();
    await emitAsk("req-old");
    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(dialog(w).exists()).toBe(false);

    await emitAsk("req-new");
    expect(dialog(w).exists()).toBe(true);
    expect(currentIdOf(w)).toBe("req-new");

    // 迟到的旧事件：壳此刻等的是 req-new，所以对 req-old 的回执是 accepted:false
    mocks.ackState.results.push({ accepted: false, request_id: "req-new", state: "dialog-shown" });
    await emitAsk("req-old");
    expect(mocks.ack).toHaveBeenLastCalledWith("req-old");
    expect(dialog(w).exists()).toBe(true);
    expect(currentIdOf(w)).toBe("req-new");

    // 用户点取消：必须取消真正在等待的 req-new，并关掉它的框
    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(mocks.cancel).toHaveBeenLastCalledWith("req-new");
    expect(dialog(w).exists()).toBe(false);
  });

  it("ACK 在取消完成之后才返回（accepted:true）：不恢复已经结束的弹窗", async () => {
    const w = await mountChrome();
    await emitAsk("req-1");
    expect(dialog(w).exists()).toBe(true);

    // 同一次请求的重复事件：它的回执迟迟不返回
    mocks.ackState.deferred = true;
    await emitAsk("req-1");
    expect(mocks.ackState.resolvers).toHaveLength(1);
    expect(dialog(w).exists()).toBe(true);

    // 用户取消并完成：这一轮已经结束
    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(dialog(w).exists()).toBe(false);
    expect(currentIdOf(w)).toBe(null);

    // 迟到的回执此刻才确认「壳接受」：不能把已结束的请求重新弹出来
    mocks.ackState.deferred = false;
    mocks.ackState.resolvers.shift()?.({ accepted: true, request_id: "req-1", state: "dialog-shown" });
    await flushPromises();
    expect(dialog(w).exists()).toBe(false);
    expect(currentIdOf(w)).toBe(null);
  });

  it("壳拒绝取消且回执指向另一个仍在等待的请求：不错误关框，改为处理那个有效请求", async () => {
    const w = await mountChrome();
    await emitAsk("req-old");
    // 壳里真正等待的是 req-new（前端还停在旧 ID 上，例如回执晚到）
    mocks.cancel.mockResolvedValueOnce({
      accepted: false,
      request_id: "req-new",
      state: "dialog-shown",
    });
    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(mocks.cancel).toHaveBeenLastCalledWith("req-old");
    expect(dialog(w).exists()).toBe(true); // 不能错误关闭仍在等待的有效请求
    expect(currentIdOf(w)).toBe("req-new"); // 保留/聚焦该有效请求的处理入口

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

describe("#12 第三轮：迟到的旧关闭事件不能吞掉有效的新请求", () => {
  it("旧事件 4242-1 在新请求 4242-2 之后到达：两次都 ACK，只显示 4242-2，取消也作用于 4242-2", async () => {
    const w = await mountChrome();

    // 壳里旧请求 4242-1 已经超时，但它的旧事件还在路上：新请求 4242-2 先到前端并 ACK。
    mocks.ackState.deferred = true;
    await emitAsk("4242-2");
    expect(mocks.ack).toHaveBeenCalledTimes(1);
    expect(mocks.ack).toHaveBeenLastCalledWith("4242-2");

    // 旧事件 4242-1 随后才到：也必须 ACK，但绝不能覆盖「最高代次」。
    await emitAsk("4242-1");
    expect(mocks.ack).toHaveBeenCalledTimes(2);
    expect(mocks.ack).toHaveBeenLastCalledWith("4242-1");
    expect(mocks.ackState.resolvers).toHaveLength(2);
    expect(dialog(w).exists()).toBe(false); // 两份回执都没回来，不能先开框
    expect(currentIdOf(w)).toBe(null);

    // 壳接受 4242-2：有效回执一到就显示唯一弹框（基线会因最新 ID 被改成 4242-1 而丢掉它）。
    mocks.ackState.resolvers[0]?.({ accepted: true, request_id: "4242-2", state: "dialog-shown" });
    await flushPromises();
    expect(w.findAll('[role="dialog"]')).toHaveLength(1);
    expect(currentIdOf(w)).toBe("4242-2");
    const cancelButton = dialog(w).findAll("button")[2].element as HTMLButtonElement;
    expect(document.activeElement).toBe(cancelButton);

    // 焦点先被用户拿走，用来验证旧事件的拒绝回执不抢焦点。
    const settingsButton = w.find('button[aria-label="设置"]').element as HTMLButtonElement;
    settingsButton.focus();
    expect(document.activeElement).toBe(settingsButton);

    // 壳拒绝 4242-1，并指出当前等待的仍是 4242-2：已经显示的框不受影响。
    mocks.ackState.resolvers[1]?.({ accepted: false, request_id: "4242-2", state: "dialog-shown" });
    await flushPromises();
    expect(w.findAll('[role="dialog"]')).toHaveLength(1);
    expect(currentIdOf(w)).toBe("4242-2");
    expect(document.activeElement).toBe(settingsButton);

    // 用户点取消：取消的是壳里真正在等待的 4242-2。
    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(mocks.cancel).toHaveBeenLastCalledWith("4242-2");
    expect(dialog(w).exists()).toBe(false);
  });

  it("交换两份回执的返回顺序：先到 4242-1 的拒绝、后来 4242-2 的成功，仍然只显示 4242-2", async () => {
    const w = await mountChrome();
    mocks.ackState.deferred = true;
    await emitAsk("4242-2");
    await emitAsk("4242-1");
    expect(mocks.ack).toHaveBeenCalledTimes(2);
    expect(mocks.ackState.resolvers).toHaveLength(2);

    // 旧请求的拒绝回执先回来：不许清掉新请求的排序状态，也不许开框。
    mocks.ackState.resolvers[1]?.({ accepted: false, request_id: "4242-2", state: "waiting-ack" });
    await flushPromises();
    expect(dialog(w).exists()).toBe(false);
    expect(currentIdOf(w)).toBe(null);

    // 新请求的成功回执随后到：唯一弹框出现，取消作用于 4242-2。
    mocks.ackState.resolvers[0]?.({ accepted: true, request_id: "4242-2", state: "dialog-shown" });
    await flushPromises();
    expect(w.findAll('[role="dialog"]')).toHaveLength(1);
    expect(currentIdOf(w)).toBe("4242-2");

    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(mocks.cancel).toHaveBeenLastCalledWith("4242-2");
    expect(dialog(w).exists()).toBe(false);
  });

  it("序号按数值比较：4242-10 之后的 4242-9 是旧代次（字符串排序会判反）", async () => {
    const w = await mountChrome();

    // 新请求 4242-10 先到，回执未返回。
    mocks.ackState.deferred = true;
    await emitAsk("4242-10");
    expect(mocks.ack).toHaveBeenLastCalledWith("4242-10");

    // 迟到的 4242-9 才到：字符串排序会认为 "4242-9" > "4242-10"，从而把它当最新。
    mocks.ackState.deferred = false;
    await emitAsk("4242-9");
    expect(mocks.ack).toHaveBeenLastCalledWith("4242-9");
    expect(dialog(w).exists()).toBe(false); // 低代次即使回执「接受」也不能开框
    expect(currentIdOf(w)).toBe(null);

    // 4242-10 的有效回执回来：唯一弹框显示的是它，取消也作用于它。
    mocks.ackState.resolvers.shift()?.({ accepted: true, request_id: "4242-10", state: "dialog-shown" });
    await flushPromises();
    expect(w.findAll('[role="dialog"]')).toHaveLength(1);
    expect(currentIdOf(w)).toBe("4242-10");

    await dialog(w).findAll("button")[2].trigger("click");
    await flushPromises();
    expect(mocks.cancel).toHaveBeenLastCalledWith("4242-10");
    expect(dialog(w).exists()).toBe(false);
  });

  it("最高代次被拒绝后不回退：更低的 4242-1 无论回执说什么都不许补开框", async () => {
    const w = await mountChrome();

    // 最高代次 4242-2 到达，壳拒绝了它（例如它自己也已经结束）。
    mocks.ackState.deferred = true;
    await emitAsk("4242-2");
    mocks.ackState.deferred = false;
    mocks.ackState.resolvers.shift()?.({ accepted: false, request_id: "4242-2", state: "cancelled" });
    await flushPromises();
    expect(dialog(w).exists()).toBe(false);
    expect(currentIdOf(w)).toBe(null);

    // 更低的 4242-1 迟到，且回执（最坏情况）声称接受：仍不许成为当前请求。
    mocks.ackState.results.push({ accepted: true, request_id: "4242-1", state: "dialog-shown" });
    await emitAsk("4242-1");
    expect(mocks.ack).toHaveBeenLastCalledWith("4242-1");
    expect(dialog(w).exists()).toBe(false);
    expect(currentIdOf(w)).toBe(null);
  });
});
