/**
 * 启动界面：后端没应答时不能是一片空白。
 *
 * 真实事故（2026-09-24）：外壳启动被本机系统程序拖住 1 分 42 秒，窗口一直是白的，
 * 用户只能判断"它没启动"。现在这段等待必须是有内容的，等不到还要能重试。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import App from "../App.vue";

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

beforeEach(() => {
  vi.clearAllMocks();
});

describe("App 启动状态", () => {
  it("后端还没应答：显示正在启动的说明，而不是空白", async () => {
    boot.waitForBackend.mockReturnValue(new Promise(() => {})); // 一直 pending

    const w = await mountApp();

    expect(w.find(".boot-status").text()).toContain("正在启动 QIO");
    // 任务书：超过 10 秒才显示「已等待 N 秒」——刚开始不显示数字，也不打扰
    expect(w.find(".boot-status").text()).not.toContain("已等待");
    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(false);
    expect(connect).not.toHaveBeenCalled();
    w.unmount();
  });

  it("后端应答后渲染主界面，并建立事件流", async () => {
    boot.waitForBackend.mockResolvedValue({ base: "http://127.0.0.1:1", token: "tk" });

    const w = await mountApp();

    expect(w.find(".boot-status").exists()).toBe(false);
    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(true);
    expect(connect).toHaveBeenCalled();
    w.unmount();
  });

  it("等不到后端：给出原因、日志位置与重试；重试成功后进入主界面", async () => {
    boot.waitForBackend.mockRejectedValueOnce(new Error("后端没有应答（最后一条错误：Failed to fetch）"));

    const w = await mountApp();

    expect(w.find(".boot-status.failed").text()).toContain("QIO 没有启动完成");
    expect(w.find(".boot-status.failed").text()).toContain("Failed to fetch");
    expect(w.find(".boot-status.failed").text()).toContain("重试");
    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(false);
    // 技术细节默认折叠：展开后才显示日志路径（不把技术信息常驻在最显眼处）
    expect(w.find(".boot-status.failed").text()).not.toContain("QIO.log");
    await w.find(".boot-details-toggle").trigger("click");
    expect(w.find(".boot-status.failed").text()).toContain("QIO.log");

    // #13：用户重试走壳恢复流程（retryBackend），不再重跑只等待的 waitForBackend。
    boot.retryBackend.mockResolvedValueOnce({ base: "http://127.0.0.1:1", token: "tk" });
    await w.find(".boot-retry").trigger("click");
    await flushPromises();

    expect(w.find(".boot-status").exists()).toBe(false);
    expect(w.findComponent({ name: "RouterView" }).exists()).toBe(true);
    w.unmount();
  });
});
