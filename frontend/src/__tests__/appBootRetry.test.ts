/**
 * #13 启动页「重试」必须真的让壳重新拉起后台，而不是只再等一次：
 * - 连续点击合并成一次恢复；
 * - 恢复失败保留真实原因、可以再重试；
 * - 重试期间进入退出流程后不许把界面点亮成「已就绪」。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import App from "../App.vue";
import { beginQuitGuard, resetQuitGuard } from "../services/quitGuard";

const boot = vi.hoisted(() => ({ waitForBackend: vi.fn(), retryBackend: vi.fn() }));
vi.mock("../services/boot", () => ({
  waitForBackend: boot.waitForBackend,
  retryBackend: boot.retryBackend,
  BOOT_SLOW_MS: 10_000,
}));

const connect = vi.fn();
vi.mock("../stores/events", () => ({ useEventStore: () => ({ connect }) }));
vi.mock("../stores/ui", () => ({ useUiStore: () => ({ load: vi.fn() }) }));
vi.mock("../stores/onboarding", () => ({
  useOnboardingStore: () => ({ load: vi.fn(), showWizard: false, closeForSession: vi.fn() }),
}));

async function mountApp() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const wrapper = mount(App, {
    global: {
      plugins: [pinia],
      stubs: { RouterView: true, NonChatApprovalEntry: true, DevTaskEntry: true },
    },
  });
  await flushPromises();
  return wrapper;
}

async function mountFailedApp() {
  boot.waitForBackend.mockRejectedValueOnce(new Error("后端没有应答（最后一条错误：Failed to fetch）"));
  const wrapper = await mountApp();
  expect(wrapper.find(".boot-status.failed").exists()).toBe(true);
  return wrapper;
}

beforeEach(() => {
  vi.clearAllMocks();
  resetQuitGuard();
});

afterEach(() => {
  resetQuitGuard();
});

describe("App 启动重试（#13）", () => {
  it("失败后的重试走壳恢复流程，成功后建立事件流并进入主界面", async () => {
    const w = await mountFailedApp();
    boot.retryBackend.mockResolvedValue({ base: "http://127.0.0.1:1", token: "tk" });

    await w.find(".boot-retry").trigger("click");
    await flushPromises();

    expect(boot.retryBackend).toHaveBeenCalledTimes(1);
    expect(boot.waitForBackend).toHaveBeenCalledTimes(1); // 首次启动只等待，不恢复
    expect(w.find(".boot-status").exists()).toBe(false);
    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(true);
    expect(connect).toHaveBeenCalledTimes(1);
    w.unmount();
  });

  it("重试期间连续点击只触发一次恢复", async () => {
    const w = await mountFailedApp();
    let release: (value: unknown) => void = () => {};
    boot.retryBackend.mockReturnValue(new Promise((resolve) => { release = resolve; }));

    // 同一帧内连点三次：按钮还没被「启动中」替换，三次都会进 handler；只允许一次恢复。
    const retryButton = w.find(".boot-retry");
    void retryButton.trigger("click");
    void retryButton.trigger("click");
    void retryButton.trigger("click");
    await flushPromises();
    expect(boot.retryBackend).toHaveBeenCalledTimes(1);

    release({ base: "http://127.0.0.1:1", token: "tk" });
    await flushPromises();
    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(true);
    w.unmount();
  });

  it("恢复失败保留真实原因，并且还能再重试", async () => {
    const w = await mountFailedApp();
    boot.retryBackend.mockRejectedValueOnce(
      new Error("后端 pid 4242 已重新拉起，但 20 秒内没有发布会话令牌"),
    );

    await w.find(".boot-retry").trigger("click");
    await flushPromises();
    expect(w.find(".boot-status.failed").text()).toContain("20 秒内没有发布会话令牌");
    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(false);

    boot.retryBackend.mockResolvedValueOnce({ base: "http://127.0.0.1:1", token: "tk" });
    await w.find(".boot-retry").trigger("click");
    await flushPromises();
    expect(boot.retryBackend).toHaveBeenCalledTimes(2);
    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(true);
    w.unmount();
  });

  it("退出流程中不再发起恢复", async () => {
    const w = await mountFailedApp();
    beginQuitGuard();

    await w.find(".boot-retry").trigger("click");
    await flushPromises();

    expect(boot.retryBackend).not.toHaveBeenCalled();
    expect(w.find(".boot-status.failed").exists()).toBe(true);
    w.unmount();
  });

  it("重试期间进入退出流程：不把界面点亮成已就绪", async () => {
    const w = await mountFailedApp();
    let release: (value: unknown) => void = () => {};
    boot.retryBackend.mockReturnValue(new Promise((resolve) => { release = resolve; }));

    await w.find(".boot-retry").trigger("click");
    await flushPromises();
    beginQuitGuard();
    release({ base: "http://127.0.0.1:1", token: "tk" });
    await flushPromises();

    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(false);
    expect(connect).not.toHaveBeenCalled();
    expect(w.find(".boot-status.failed").text()).toContain("正在退出");
    w.unmount();
  });
});
