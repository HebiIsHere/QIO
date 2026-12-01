/**
 * #5 · 设置页消费外部定位请求：首次进入 / 已打开 / 搜索打开时 /
 * 同一入口重复点击 / 旧分区名归一，都要真的落到「添加 Key」按钮。
 *
 * 「落到按钮上」= 用户能看见、能点到：目标 DOM 存在还不够，
 * 正文容器与折叠组都用 v-show 收起，找到隐藏元素再高亮等于没定位。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { useUiStore } from "../../../stores/ui";
import {
  requestSettingsReveal,
  settingsReveal,
} from "../reveal";
import { flushFrames, isDisplayed, makePinia, mountSettings } from "./settingsTestUtils";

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

  it("先打开搜索再收到定位请求：搜索收起、正文恢复可见，「添加 Key」可见且高亮", async () => {
    const scroll = vi.fn();
    (Element.prototype as unknown as { scrollIntoView: (arg?: unknown) => void }).scrollIntoView =
      scroll;
    const w = await mountSettings();
    await w.find('[data-testid="settings-search-entry"]').trigger("click");
    await nextTick();

    // 复现前提：搜索打开时正文容器被 v-show 收起 —— 这就是「切到了 models 也看不见入口」的来源
    expect(isDisplayed(w.find('[data-testid="settings-panels"]').element)).toBe(false);

    // 设置页已经打开、搜索也开着：外部动作（打开凭据设置）此刻到达
    requestSettingsReveal("models.key.create", null, "models");
    await flushFrames();

    expect(w.find('[data-testid="settings-page"]').attributes("data-settings-page")).toBe("models");
    // 搜索面板收起（否则正文永远被它挡着）
    expect(
      (w.find('[data-testid="settings-search-panel"]').element as HTMLElement).style.display,
    ).toBe("none");
    // 正文容器恢复显示，目标真的看得见
    expect(isDisplayed(w.find('[data-testid="settings-panels"]').element)).toBe(true);
    const button = w.find('[data-settings-key="models.key.create"]');
    expect(button.exists()).toBe(true);
    expect(button.text()).toBe("添加 Key");
    expect(isDisplayed(button.element)).toBe(true);
    expect(button.classes()).toContain("is-revealed");
    expect(scroll).toHaveBeenCalled();
    w.unmount();
  });

  it("搜索打开时定位折叠组里的项：搜索收起、折叠组展开、目标可见且高亮", async () => {
    const w = await mountSettings();
    await w.find('[data-testid="settings-search-entry"]').trigger("click");
    await nextTick();

    requestSettingsReveal("memory.fragment.max-tokens", "memory.advanced", "memory");
    await flushFrames();

    expect(w.find('[data-testid="settings-page"]').attributes("data-settings-page")).toBe("memory");
    expect(
      (w.find('[data-testid="settings-search-panel"]').element as HTMLElement).style.display,
    ).toBe("none");
    expect(isDisplayed(w.find('[data-testid="settings-panels"]').element)).toBe(true);
    expect(
      w.find('[data-settings-fold-toggle="memory.advanced"]').attributes("aria-expanded"),
    ).toBe("true");
    const target = w.find('[data-settings-key="memory.fragment.max-tokens"]');
    expect(isDisplayed(target.element)).toBe(true);
    expect(target.classes()).toContain("is-revealed");
    w.unmount();
  });

  it("目标在 DOM 里但所在折叠组仍收起：不滚到隐藏位置、不加高亮", async () => {
    const scroll = vi.fn();
    (Element.prototype as unknown as { scrollIntoView: (arg?: unknown) => void }).scrollIntoView =
      scroll;
    const w = await mountSettings();

    // 外部请求只给了 key（不知道 fold）：目标在「记忆 · 高级选项」折叠组里，默认收起
    requestSettingsReveal("memory.fragment.max-tokens", null, "memory");
    await flushFrames();

    expect(w.find('[data-testid="settings-page"]').attributes("data-settings-page")).toBe("memory");
    const target = w.find('[data-settings-key="memory.fragment.max-tokens"]');
    expect(target.exists()).toBe(true);
    expect(isDisplayed(target.element)).toBe(false);
    expect(target.classes()).not.toContain("is-revealed");
    expect(scroll).not.toHaveBeenCalled();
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
