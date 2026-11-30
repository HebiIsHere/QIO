/**
 * #5 · 设置页消费外部定位请求：首次进入 / 已打开 / 同一入口重复点击 /
 * 旧分区名归一，都要真的落到「添加 Key」按钮。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useUiStore } from "../../../stores/ui";
import {
  requestSettingsReveal,
  settingsReveal,
} from "../reveal";
import { flushFrames, makePinia, mountSettings } from "./settingsTestUtils";

vi.mock("../../../services/api", async () => {
  const { settingsApiModule } = await import("./settingsApiMock");
  return settingsApiModule();
});

vi.mock("../../../services/modelCatalog", async () => {
  const { modelCatalogModule } = await import("./settingsApiMock");
  return modelCatalogModule();
});

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  settingsReveal.target = null;
  document.body.innerHTML = "";
  document.documentElement.removeAttribute("style");
});

describe("#5 设置页消费定位请求", () => {
  it("首次进入设置：先登记的请求在挂载后切到模型与服务并高亮「添加 Key」", async () => {
    requestSettingsReveal("models.key.create", null, "models");
    const w = await mountSettings();
    await flushFrames();

    expect(w.find('[data-testid="settings-page"]').attributes("data-settings-page")).toBe(
      "models",
    );
    const button = w.find('[data-settings-key="models.key.create"]');
    expect(button.exists()).toBe(true);
    expect(button.text()).toBe("添加 Key");
    expect(button.classes()).toContain("is-revealed");
    w.unmount();
  });

  it("设置已经打开：token 到达立即切分类并定位，不需要重新进入", async () => {
    const w = await mountSettings();
    expect(w.find('[data-testid="settings-page"]').attributes("data-settings-page")).toBe(
      "regular",
    );

    requestSettingsReveal("models.key.create", null, "models");
    await flushFrames();
    expect(w.find('[data-testid="settings-page"]').attributes("data-settings-page")).toBe(
      "models",
    );
    expect(w.find('[data-settings-key="models.key.create"]').classes()).toContain(
      "is-revealed",
    );
    w.unmount();
  });

  it("同一入口点两次：每次换 token 都重新滚动/高亮", async () => {
    const scroll = vi.fn();
    (Element.prototype as unknown as { scrollIntoView: (arg?: unknown) => void }).scrollIntoView =
      scroll;
    const w = await mountSettings();

    requestSettingsReveal("models.key.create", null, "models");
    await flushFrames();
    requestSettingsReveal("models.key.create", null, "models");
    await flushFrames();

    expect(scroll.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(w.find('[data-settings-key="models.key.create"]').classes()).toContain(
      "is-revealed",
    );
    w.unmount();
  });

  it("旧分区名 cred/model 归一为 models，不再看起来落在常规", async () => {
    const pinia = makePinia();
    useUiStore(pinia).settingsSection = "cred";
    const w = await mountSettings(pinia);
    await flushFrames();
    expect(w.find('[data-testid="settings-page"]').attributes("data-settings-page")).toBe(
      "models",
    );
    w.unmount();
  });
});
