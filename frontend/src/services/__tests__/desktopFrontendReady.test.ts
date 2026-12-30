/**
 * A（问题 1）：前端就绪标识的发送条件。
 *
 * 壳用 `qio_frontend_ready` 区分「从未完成初始化」（退出准备 1200ms 无 ACK → 有界继续退出）
 * 与「正常运行后暂时无响应」（不得直接关闭后端，进入可撤销异常等待）。
 * 因此 boot() 成功后立即（幂等）通知壳；退出协议事件监听晚于 boot 齐备时再补发一次
 * （首次失败重试 + 让 Preparing 的壳重发 quit-prepare 补收丢失事件）。
 * 启动失败/仅 splash/浏览器预览/旧壳失败都必须静默降级，不能误报就绪。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  invoke: vi.fn(),
  listen: vi.fn(),
}));

vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
vi.mock("@tauri-apps/api/event", () => ({ listen: mocks.listen }));

const QUIT_EVENTS = [
  "qio://close-requested",
  "qio://quit-requested",
  "qio://quit-prepare",
  "qio://quit-aborted",
  "qio://quit-failed",
] as const;

/** 每次重新加载模块，避免模块内就绪状态在用例间串扰。 */
async function loadDesktop() {
  vi.resetModules();
  return await import("../desktop");
}

async function flushAsync(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function readyCalls(): number {
  return mocks.invoke.mock.calls.filter((call) => call[0] === "qio_frontend_ready").length;
}

function enableTauri(): void {
  (globalThis as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.invoke.mockResolvedValue(undefined);
  mocks.listen.mockResolvedValue(() => {});
  enableTauri();
});

afterEach(() => {
  delete (globalThis as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

describe("notifyFrontendReady：boot 成功即通知；退出监听齐备后按需补发", () => {
  it("boot 成功立即通知一次；监听晚于 boot 齐备时再补发一次；重复 boot 幂等", async () => {
    const desktop = await loadDesktop();
    desktop.notifyFrontendReady();
    await flushAsync();
    expect(readyCalls()).toBe(1);
    expect(mocks.invoke).toHaveBeenCalledWith("qio_frontend_ready");

    for (const event of QUIT_EVENTS.slice(0, QUIT_EVENTS.length - 1)) {
      await desktop.listenShellEvent(event, () => {});
    }
    await flushAsync();
    expect(readyCalls()).toBe(1);

    // 五个监听齐备：补发一次，让处于 Preparing 的壳重发 quit-prepare（补收丢失事件）。
    await desktop.listenShellEvent(QUIT_EVENTS[QUIT_EVENTS.length - 1], () => {});
    await flushAsync();
    expect(readyCalls()).toBe(2);

    // 幂等：重复 boot 成功不重复通知。
    desktop.notifyFrontendReady();
    await flushAsync();
    expect(readyCalls()).toBe(2);
  });

  it("监听先于 boot 齐备：boot 成功时只立即通知一次（不重复补发）；重复 boot 幂等", async () => {
    const desktop = await loadDesktop();
    for (const event of QUIT_EVENTS) {
      await desktop.listenShellEvent(event, () => {});
    }
    await flushAsync();
    expect(readyCalls()).toBe(0);

    desktop.notifyFrontendReady();
    await flushAsync();
    expect(readyCalls()).toBe(1);
    desktop.notifyFrontendReady();
    await flushAsync();
    expect(readyCalls()).toBe(1);
  });

  it("监听全部装好但 boot 从未成功（启动失败/仅 splash）不通知", async () => {
    const desktop = await loadDesktop();
    for (const event of QUIT_EVENTS) {
      await desktop.listenShellEvent(event, () => {});
    }
    await flushAsync();
    expect(readyCalls()).toBe(0);
  });

  it("浏览器预览（无 Tauri）不监听也不通知", async () => {
    delete (globalThis as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
    const desktop = await loadDesktop();
    for (const event of QUIT_EVENTS) {
      await desktop.listenShellEvent(event, () => {});
    }
    desktop.notifyFrontendReady();
    await flushAsync();
    expect(mocks.listen).not.toHaveBeenCalled();
    expect(mocks.invoke).not.toHaveBeenCalled();
  });

  it("旧壳没有 qio_frontend_ready / 首次失败时不抛错，监听齐备补发可重试", async () => {
    mocks.invoke.mockRejectedValueOnce(new Error("command qio_frontend_ready not found"));
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const desktop = await loadDesktop();
    desktop.notifyFrontendReady();
    await flushAsync();
    expect(readyCalls()).toBe(1);
    expect(warn).toHaveBeenCalled();

    // 首次失败后，五个监听齐备时的补发会重试一次（旧壳仍然安全降级）。
    for (const event of QUIT_EVENTS) {
      await desktop.listenShellEvent(event, () => {});
    }
    await flushAsync();
    expect(readyCalls()).toBe(2);
    warn.mockRestore();
  });
});
