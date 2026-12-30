/**
 * 问题 1：App 只在 boot() 成功（后端已应答、bootState=ready）后登记「前端已就绪」。
 * 启动失败 / 仅 splash / 重置页不得登记；重试成功后补登记。
 * 真实 desktop.ts 负责等待退出事件监听装好后再 invoke qio_frontend_ready（见 desktopFrontendReady.test.ts）。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import App from "../App.vue";

const boot = vi.hoisted(() => ({ waitForBackend: vi.fn() }));
const desktop = vi.hoisted(() => ({ notifyFrontendReady: vi.fn() }));
vi.mock("../services/boot", () => ({ waitForBackend: boot.waitForBackend, BOOT_SLOW_MS: 10_000 }));
vi.mock("../services/desktop", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../services/desktop")>();
  return { ...actual, notifyFrontendReady: desktop.notifyFrontendReady };
});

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

describe("App 启动成功才登记前端就绪", () => {
  it("后端还没应答（仅 splash）不登记", async () => {
    boot.waitForBackend.mockReturnValue(new Promise(() => {}));
    const w = await mountApp();
    expect(desktop.notifyFrontendReady).not.toHaveBeenCalled();
    w.unmount();
  });

  it("后端应答后渲染主界面并登记一次", async () => {
    boot.waitForBackend.mockResolvedValue({ base: "http://127.0.0.1:1", token: "tk" });
    const w = await mountApp();
    expect(desktop.notifyFrontendReady).toHaveBeenCalledTimes(1);
    w.unmount();
  });

  it("启动失败不登记；重试成功后补登记", async () => {
    boot.waitForBackend.mockRejectedValueOnce(new Error("后端没有应答"));
    const w = await mountApp();
    expect(desktop.notifyFrontendReady).not.toHaveBeenCalled();

    boot.waitForBackend.mockResolvedValueOnce({ base: "http://127.0.0.1:1", token: "tk" });
    await w.find(".boot-retry").trigger("click");
    await flushPromises();
    expect(desktop.notifyFrontendReady).toHaveBeenCalledTimes(1);
    w.unmount();
  });
});
