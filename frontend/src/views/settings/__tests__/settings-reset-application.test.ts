/**
 * 重置 QIO：设置入口、搜索定位、三步确认、按键保护、执行/失败状态与重试。
 *
 * 桌面壳由 services/reset 替身承担（true Tauri 调用在 Rust 定向测试与真机验收里覆盖），
 * 这里只验证界面契约：最终确认之前不产生任何不可逆动作。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { flushPromises } from "@vue/test-utils";
import { resetFloatPositions } from "../../../composables/floatingState";
import { searchSettings } from "../searchIndex";
import {
  flushFrames,
  mountSettings,
  openCategory,
  sectionById,
  setViewportWidth,
} from "./settingsTestUtils";

vi.mock("../../../services/api", async () => {
  const { settingsApiModule } = await import("./settingsApiMock");
  return settingsApiModule();
});

vi.mock("../../../services/modelCatalog", async () => {
  const { modelCatalogModule } = await import("./settingsApiMock");
  return modelCatalogModule();
});

const resetMocks = vi.hoisted(() => ({
  getResetStatus: vi.fn(),
  startReset: vi.fn(),
  listenResetProgress: vi.fn(),
}));

vi.mock("../../../services/reset", () => resetMocks);

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  resetFloatPositions();
  document.body.innerHTML = "";
  setViewportWidth(1280);
  resetMocks.getResetStatus.mockResolvedValue({
    pending: false,
    state: "idle",
    stage: "",
    stageLabel: "",
    detail: "",
    canRetry: false,
  });
  resetMocks.startReset.mockResolvedValue({
    started: true,
    already: false,
    ok: false,
    status: { pending: true, state: "failed", stage: "files", stageLabel: "正在清理本机数据", detail: "文件被占用", canRetry: true },
    detail: "重置没有完成",
  });
  resetMocks.listenResetProgress.mockResolvedValue(() => {});
});

afterEach(() => {
  document.body.innerHTML = "";
});

function modal(): HTMLElement | null {
  return document.querySelector('[data-modal-id="qio-reset-application"]');
}

function modalTitle(): string {
  return modal()?.querySelector(".qio-modal-title")?.textContent?.trim() ?? "";
}

function modalButtons(): HTMLButtonElement[] {
  return Array.from(modal()?.querySelectorAll<HTMLButtonElement>(".qio-modal-actions button") ?? []);
}

function buttonByText(text: string): HTMLButtonElement {
  const found = modalButtons().find((button) => button.textContent?.trim() === text);
  if (!found) throw new Error("找不到按钮：" + text);
  return found;
}

async function openResetDialog() {
  const w = await mountSettings();
  const row = sectionById(w, "regular").find('[data-settings-key="regular.data.reset"]');
  // 真实鼠标点击会先聚焦按钮；jsdom 的 trigger 不会，这里显式补上以便断言焦点归还。
  (row.find("button").element as HTMLElement).focus();
  await row.find("button").trigger("click");
  await flushPromises();
  await nextTick();
  return { w, row };
}

function resetTrigger(): HTMLElement {
  return document.querySelector(
    '[data-settings-key="regular.data.reset"] button',
  ) as HTMLElement;
}

describe("重置 QIO：设置入口与搜索", () => {
  it("常规页最下方、高级选项之后新增「数据管理」，该组只有「重置应用」一行", async () => {
    const w = await mountSettings();
    const regular = sectionById(w, "regular");
    const text = regular.text();
    expect(text).toContain("数据管理");
    expect(text.indexOf("数据管理")).toBeGreaterThan(text.indexOf("高级选项"));

    const row = regular.find('[data-settings-key="regular.data.reset"]');
    expect(row.exists()).toBe(true);
    expect(row.text()).toContain("重置应用");
    expect(row.text()).toContain("清除本机 QIO 的数据和设置，重新开始设置。");
    expect(row.find("button").text()).toBe("重置 QIO");
    // 该分组只有这一行：从「数据管理」到分区末尾不再有第二个设置行
    const afterData = regular
      .findAll(".set-row")
      .slice(regular.findAll(".set-row").findIndex((item) => item.text().includes("重置应用")) + 1);
    expect(afterData).toHaveLength(0);
    w.unmount();
  });

  it("搜索「重置」或「初始化」都会定位到重置应用那一行", async () => {
    const w = await mountSettings();
    await w.find('[data-testid="settings-search-entry"]').trigger("click");
    await nextTick();
    const input = w.find('[data-testid="settings-search-input"]');
    await input.setValue("初始化");
    await nextTick();
    const hit = w.find('[data-search-hit="regular.data.reset"]');
    expect(hit.exists()).toBe(true);
    expect(hit.text()).toContain("重置应用");
    await hit.trigger("click");
    await flushFrames();

    expect(w.find('[data-testid="settings-page"]').attributes("data-settings-page")).toBe("regular");
    const row = sectionById(w, "regular").find('[data-settings-key="regular.data.reset"]');
    expect(row.classes()).toContain("is-revealed");
    expect(searchSettings("重置")[0]?.key).toBe("regular.data.reset");
    w.unmount();
  });
});

describe("重置 QIO：三步确认与按键保护", () => {
  it("入口只打开弹窗；第一步取消不调用重置，再次打开回到第一步且输入被清空", async () => {
    const { w } = await openResetDialog();
    expect(modal()).not.toBeNull();
    expect(modalTitle()).toBe("重置 QIO");
    expect(modal()!.textContent).toContain("对话、板面、记忆、凭据、设置和本地备份");
    expect(modal()!.textContent).toContain("原始文件");
    expect(resetMocks.startReset).not.toHaveBeenCalled();

    // 进入第二步填一半再取消
    buttonByText("继续").click();
    await nextTick();
    const input = modal()!.querySelector<HTMLInputElement>(".qio-modal-body input")!;
    input.value = "重置";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    buttonByText("取消").click();
    await flushPromises();
    expect(modal()).toBeNull();
    expect(resetMocks.startReset).not.toHaveBeenCalled();
    // 关闭 = 取消：焦点还给设置页入口（下一次 Tab 不从页面开头重新数）
    expect(document.activeElement).toBe(resetTrigger());

    const row = sectionById(w, "regular").find('[data-settings-key="regular.data.reset"]');
    await row.find("button").trigger("click");
    await flushPromises();
    expect(modalTitle()).toBe("重置 QIO");
    expect(modal()!.querySelector(".qio-modal-body input")).toBeNull();
    w.unmount();
  });

  it("输入不匹配时「下一步」不可用；回车不会推进，也不会触发重置", async () => {
    await openResetDialog();
    buttonByText("继续").click();
    await nextTick();
    expect(modalTitle()).toBe("确认重置");
    const input = modal()!.querySelector<HTMLInputElement>(".qio-modal-body input")!;
    expect(buttonByText("下一步").disabled).toBe(true);

    input.value = "重置 QlO";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(buttonByText("下一步").disabled).toBe(true);

    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    input.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", bubbles: true }));
    await flushPromises();
    expect(modalTitle()).toBe("确认重置");
    expect(resetMocks.startReset).not.toHaveBeenCalled();

    input.value = "重置QIO";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(buttonByText("下一步").disabled).toBe(false);
  });

  it("确认文字不含不可见字符：带空格、全角空格、多个空格都能通过；不匹配时给出提示", async () => {
    await openResetDialog();
    buttonByText("继续").click();
    await nextTick();
    const input = modal()!.querySelector<HTMLInputElement>(".qio-modal-body input")!;
    const type = async (value: string) => {
      input.value = value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      await nextTick();
    };

    // 旧写法（半角空格）与中文输入法常见的全角空格都应被接受：确认的是可见文字，不是空白
    await type("重置 QIO");
    expect(buttonByText("下一步").disabled).toBe(false);
    await type("重置　QIO");
    expect(buttonByText("下一步").disabled).toBe(false);
    await type("重置QIO");
    expect(buttonByText("下一步").disabled).toBe(false);

    // 真的不匹配：按钮禁用，并显示可行动的原因（不再静默变灰）
    await type("重置");
    expect(buttonByText("下一步").disabled).toBe(true);
    expect(modal()!.querySelector('[data-testid="reset-confirm-hint"]')?.textContent).toContain(
      "重置QIO",
    );
  });

  it("最后一步默认聚焦「取消」；连续回车不会触发重置，只有显式点击「永久重置」才开始", async () => {
    await openResetDialog();
    buttonByText("继续").click();
    await nextTick();
    const input = modal()!.querySelector<HTMLInputElement>(".qio-modal-body input")!;
    input.value = "重置QIO";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    buttonByText("下一步").click();
    await nextTick();
    await flushPromises();

    expect(modalTitle()).toBe("永久重置 QIO");
    expect(modal()!.textContent).toContain("重置后无法恢复本机的 QIO 数据。应用将重启并进入首次设置。");
    const cancel = buttonByText("取消");
    expect(document.activeElement).toBe(cancel);
    expect(resetMocks.startReset).not.toHaveBeenCalled();

    // 回车落在「取消」上：只会取消，不会重置
    cancel.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    cancel.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", bubbles: true }));
    await flushPromises();
    expect(resetMocks.startReset).not.toHaveBeenCalled();
  });

  it("显式点击「永久重置」只启动一次；执行中显示真实阶段且没有取消按钮", async () => {
    let release!: (value: unknown) => void;
    resetMocks.startReset.mockImplementationOnce(
      () => new Promise((resolve) => { release = resolve; }),
    );
    await openResetDialog();
    buttonByText("继续").click();
    await nextTick();
    const input = modal()!.querySelector<HTMLInputElement>(".qio-modal-body input")!;
    input.value = "重置QIO";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    buttonByText("下一步").click();
    await nextTick();
    await flushPromises();

    const finalButton = buttonByText("永久重置");
    finalButton.click();
    finalButton.click();
    finalButton.click();
    await nextTick();
    await flushPromises();

    expect(resetMocks.startReset).toHaveBeenCalledTimes(1);
    expect(modalTitle()).toBe("正在重置 QIO");
    expect(modal()!.textContent).toContain("正在停止后台任务");
    expect(modalButtons()).toHaveLength(0);

    release({
      started: true,
      already: false,
      ok: false,
      status: { pending: true, state: "failed", stage: "files", stageLabel: "正在清理本机数据", detail: "文件被占用，请重试", canRetry: true },
      detail: "重置没有完成",
    });
    await flushPromises();
    await nextTick();
    expect(modalTitle()).toBe("重置尚未完成");
    expect(modal()!.textContent).toContain("文件被占用，请重试");
  });

  it("只读预检失败：留在弹窗显示「无法开始重置」与原因，底部左侧「关闭」；不进入待恢复状态", async () => {
    resetMocks.startReset.mockResolvedValueOnce({
      started: false,
      already: false,
      ok: false,
      preflight: true,
      status: { pending: false, state: "idle", stage: "", stageLabel: "", detail: "", canRetry: false },
      detail: "归档目录不在 QIO 数据目录内，拒绝删除",
    });
    await openResetDialog();
    buttonByText("继续").click();
    await nextTick();
    const input = modal()!.querySelector<HTMLInputElement>(".qio-modal-body input")!;
    input.value = "重置QIO";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    buttonByText("下一步").click();
    await nextTick();
    await flushPromises();
    buttonByText("永久重置").click();
    await flushPromises();
    await nextTick();

    expect(modalTitle()).toBe("无法开始重置");
    expect(modal()!.textContent).toContain("归档目录不在 QIO 数据目录内，拒绝删除");
    expect(modal()!.textContent).toContain("本次没有删除任何数据或凭据");
    const buttons = modalButtons();
    expect(buttons.map((button) => button.textContent?.trim())).toEqual(["关闭"]);
    expect(resetMocks.startReset).toHaveBeenCalledTimes(1);

    buttons[0].click();
    await flushPromises();
    expect(modal()).toBeNull();
    // 没有进入待恢复的重置状态：重新打开仍是第一步，且原应用可继续使用。
    expect(resetMocks.getResetStatus).not.toHaveBeenCalled();
  });

  it("执行失败后显示失败阶段与可操作原因；「继续重置」只重试，不重新走三步", async () => {
    resetMocks.startReset.mockRejectedValueOnce(new Error("凭据存储被占用，请重试"));
    await openResetDialog();
    buttonByText("继续").click();
    await nextTick();
    const input = modal()!.querySelector<HTMLInputElement>(".qio-modal-body input")!;
    input.value = "重置QIO";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    buttonByText("下一步").click();
    await nextTick();
    await flushPromises();
    buttonByText("永久重置").click();
    await flushPromises();
    await nextTick();

    expect(modalTitle()).toBe("重置尚未完成");
    expect(modal()!.textContent).toContain("凭据存储被占用，请重试");
    expect(resetMocks.startReset).toHaveBeenCalledTimes(1);

    buttonByText("继续重置").click();
    await flushPromises();
    expect(resetMocks.startReset).toHaveBeenCalledTimes(2);
  });
});