/**
 * 保存模型：按组保存 / 取消 / 未保存标记 / 失败保留草稿 / 迟到的旧响应 / 即时保存回滚。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { resetFloatPositions } from "../../../composables/floatingState";
import {
  chooseSelectOption,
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

// 「模型与服务」是真实面板（不是占位）：把它的数据源换成确定性替身，
// 否则每个设置页用例都要跟随网络失败的时序。
vi.mock("../../../services/modelCatalog", async () => {
  const { modelCatalogModule } = await import("./settingsApiMock");
  return modelCatalogModule();
});

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  resetFloatPositions();
  document.body.innerHTML = "";
  setViewportWidth(1280);
});

describe("记忆分段：按组保存", () => {
  it("改完先标「未保存」，保存时两个字段一起提交", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "memory");
    const memory = sectionById(w, "memory");

    // #16：无改动时不显示保存条（不摆一个常驻的「已保存」操作行）
    expect(memory.find('[data-settings-group="memory.fragment"]').exists()).toBe(false);

    await chooseSelectOption(memory, "自定义");
    const turns = memory.find('input[aria-label="自定义轮数"]');
    await turns.setValue("12");
    await nextTick();
    await memory.find('input[aria-label="单段长度目标"]').setValue("8000");
    await nextTick();

    expect(memory.find('[data-settings-group="memory.fragment"] [data-settings-dirty]').text()).toContain(
      "未保存",
    );

    await memory
      .find('[data-settings-group="memory.fragment"] [data-settings-action="save"]')
      .trigger("click");
    await flushFrames();

    expect(api.updateMemorySettings).toHaveBeenCalledWith({
      fragment_max_turns: 12,
      fragment_max_tokens: 8000,
    });
    // 保存真正成功后：保存条收起，并给一次短反馈
    expect(memory.find('[data-settings-group="memory.fragment"]').exists()).toBe(false);
    expect(memory.find(".set-notice.ok").text()).toContain("记忆分段已保存");
    w.unmount();
  });

  it("取消：草稿回到已保存值，也不发写请求", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "memory");
    const memory = sectionById(w, "memory");

    await memory.find('input[aria-label="单段长度目标"]').setValue("9000");
    await nextTick();
    await memory
      .find('[data-settings-group="memory.fragment"] [data-settings-action="cancel"]')
      .trigger("click");
    await nextTick();

    expect(
      (memory.find('input[aria-label="单段长度目标"]').element as HTMLInputElement).value,
    ).toBe("4096");
    // 取消后没有改动：保存条收起
    expect(memory.find('[data-settings-group="memory.fragment"]').exists()).toBe(false);
    expect(api.updateMemorySettings).not.toHaveBeenCalled();
    w.unmount();
  });

  it("显式保存失败：保留草稿并给出错误语义", async () => {
    const { api } = await import("../../../services/api");
    (api.updateMemorySettings as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("PUT /api/settings/memory -> 500: boom"),
    );
    const w = await mountSettings();
    await openCategory(w, "memory");
    const memory = sectionById(w, "memory");

    await memory.find('input[aria-label="单段长度目标"]').setValue("9000");
    await nextTick();
    await memory
      .find('[data-settings-group="memory.fragment"] [data-settings-action="save"]')
      .trigger("click");
    await flushFrames();

    const group = memory.find('[data-settings-group="memory.fragment"]');
    expect(group.find(".set-notice.err").text()).toContain("保存记忆分段失败");
    // 草稿保留（用户填的内容不能因为后端 500 就消失）
    expect(
      (memory.find('input[aria-label="单段长度目标"]').element as HTMLInputElement).value,
    ).toBe("9000");
    expect(group.find('[data-settings-dirty]').text()).toContain("未保存");
    w.unmount();
  });

  it("越界输入先被步进器收口到范围内（30），而不是把非法值发出去", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "memory");
    const memory = sectionById(w, "memory");

    await chooseSelectOption(memory, "自定义");
    const turns = memory.find('input[aria-label="自定义轮数"]');
    await turns.setValue("99");
    // 失焦提交：QNumber 按 min/max 收口
    await turns.trigger("blur");
    await nextTick();
    await memory
      .find('[data-settings-group="memory.fragment"] [data-settings-action="save"]')
      .trigger("click");
    await flushFrames();

    expect(api.updateMemorySettings).toHaveBeenCalledWith({
      fragment_max_turns: 30,
      fragment_max_tokens: 4096,
    });
    w.unmount();
  });

  it("#64 清空只是编辑过程：失焦提示必填并回显当前值，不把空值当 0 / 下限发出去", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "memory");
    const memory = sectionById(w, "memory");

    await chooseSelectOption(memory, "自定义");
    const turns = memory.find('input[aria-label="自定义轮数"]');
    // 真实打字只有 input 事件（VTU 的 setValue 会顺带触发 change，等于同时离开输入框）
    (turns.element as HTMLInputElement).value = "";
    await turns.trigger("input");
    await nextTick();
    // 只清空、还没离开：不伪造 0（父级值仍是 10）
    expect((turns.element as HTMLInputElement).value).toBe("");
    await turns.trigger("blur");
    await nextTick();

    // 离开时提示必填，并把显示恢复为当前值（不是 0、也不是下限 1）
    expect(memory.text()).toContain("这项必填");
    expect((turns.element as HTMLInputElement).value).toBe("10");
    await memory
      .find('[data-settings-group="memory.fragment"] [data-settings-action="save"]')
      .trigger("click");
    await flushFrames();

    expect(api.updateMemorySettings).toHaveBeenCalledWith({
      fragment_max_turns: 10,
      fragment_max_tokens: 4096,
    });
    w.unmount();
  });
});

describe("搜索配置组：按组保存与「留空不等于清除」", () => {
  it("高级参数与 SearXNG 地址一起提交，且默认不发送 bocha_api_key", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "models");
    const models = sectionById(w, "models");
    await models.find('[data-settings-fold-toggle="models.search.advanced"]').trigger("click");
    await nextTick();

    await models.find('input[aria-label="返回条数"]').setValue("8");
    await nextTick();
    await models.find('input[aria-label="自建 SearXNG 地址"]').setValue("https://s.example");
    await nextTick();

    await models
      .find('[data-settings-group="models.search"] [data-settings-action="save"]')
      .trigger("click");
    await flushFrames();

    const body = (api.updateSearchSettings as ReturnType<typeof vi.fn>).mock.calls[0][0];
    expect(body).toEqual({
      top_k_default: 8,
      max_fetch_chars: 15000,
      searxng_url: "https://s.example",
    });
    expect(body).not.toHaveProperty("bocha_api_key");
    expect(models.find(".set-notice.ok").text()).toContain("搜索配置已保存");
    w.unmount();
  });

  it("已配置博查 Key 时留空保存不会清除它", async () => {
    const { api } = await import("../../../services/api");
    (api.getSearchSettings as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      searxng_url: "",
      bocha_has_key: true,
      keyless_fallback: true,
      top_k_default: 5,
      max_fetch_chars: 15000,
    });
    const w = await mountSettings();
    await openCategory(w, "models");
    const models = sectionById(w, "models");
    await models.find('input[aria-label="返回条数"]').setValue("6");
    await nextTick();
    await models
      .find('[data-settings-group="models.search"] [data-settings-action="save"]')
      .trigger("click");
    await flushFrames();
    const body = (api.updateSearchSettings as ReturnType<typeof vi.fn>).mock.calls[0][0];
    expect(body).not.toHaveProperty("bocha_api_key");
    w.unmount();
  });

  it("只进入替换态但留空：保存被拦下并说明原因", async () => {
    const { api } = await import("../../../services/api");
    (api.getSearchSettings as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      searxng_url: "",
      bocha_has_key: true,
      keyless_fallback: true,
      top_k_default: 5,
      max_fetch_chars: 15000,
    });
    const w = await mountSettings();
    await openCategory(w, "models");
    const models = sectionById(w, "models");
    const replace = models.findAll(".qio-btn").find((button) => button.text() === "替换");
    await replace!.trigger("click");
    await nextTick();
    // 让分组进入「脏」状态（否则保存按钮本身就是禁用的，用户不会误以为能提交空 Key）
    await models.find('input[aria-label="返回条数"]').setValue("6");
    await nextTick();
    await models
      .find('[data-settings-group="models.search"] [data-settings-action="save"]')
      .trigger("click");
    await flushFrames();
    expect(api.updateSearchSettings).not.toHaveBeenCalled();
    expect(models.text()).toContain("请输入新的博查 API Key");
    w.unmount();
  });
});

describe("迟到的旧响应不覆盖新修改（即时保存）", () => {
  it("维护间隔：同一设置连改两次，旧响应晚回来不覆盖后改的值", async () => {
    const { api } = await import("../../../services/api");
    const update = api.updateMaintenanceSettings as ReturnType<typeof vi.fn>;
    let releaseFirst: (value: unknown) => void = () => {};
    update.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          releaseFirst = resolve;
        }),
    );
    update.mockImplementationOnce(async (body: { enabled?: boolean; interval_hours?: number }) => ({
      enabled: body.enabled ?? true,
      interval_hours: body.interval_hours ?? 24,
    }));

    const w = await mountSettings();
    await openCategory(w, "memory");
    const memory = sectionById(w, "memory");
    const interval = memory.find('input[aria-label="整理间隔（小时）"]');

    // 第一次修改：间隔改成 30（请求挂起）
    await interval.setValue("30");
    await interval.trigger("blur");
    await flushFrames();
    expect(update).toHaveBeenCalledTimes(1);

    // 第二次修改：间隔再改成 40；同一设置串行，第二次在前一次结算后才发出
    await interval.setValue("40");
    await interval.trigger("blur");
    await flushFrames();
    expect(update).toHaveBeenCalledTimes(1);

    // 旧请求此刻才返回，带着过期值 30：不得把界面改回 30
    releaseFirst({ enabled: true, interval_hours: 30 });
    await flushFrames();
    expect(update).toHaveBeenCalledTimes(2);
    expect((memory.find('input[aria-label="整理间隔（小时）"]').element as HTMLInputElement).value).toBe(
      "40",
    );
    expect(memory.find('button[aria-label="后台整理开关"]').attributes("aria-checked")).toBe("true");
    w.unmount();
  });
});


/* ------------------------------------------------------------------ *
 * 保留期限（PDF 13-14）的公共操作：全部走真实交互（选方式 → 填天数 → 保存 → 确认）
 * ------------------------------------------------------------------ */

function retentionRoot(tools: ReturnType<typeof sectionById>, field: "output" | "record") {
  return tools.find('[data-retention-field="' + field + '"]');
}

function retentionInput(tools: ReturnType<typeof sectionById>, field: "output" | "record") {
  const label = field === "output" ? "输出保留（天）" : "记录保留（天）";
  return tools.find('input[aria-label="' + label + '"]');
}

async function chooseRetentionMode(
  root: ReturnType<typeof retentionRoot>,
  choice: "forever" | "days",
): Promise<void> {
  const label = choice === "forever" ? "永久保留" : "保留指定天数";
  const option = root.findAll('[role="radio"]').find((item) => item.text().includes(label));
  if (!option) throw new Error("找不到保留方式：" + label);
  await option.trigger("click");
  await nextTick();
}

async function clickRetentionSave(
  tools: ReturnType<typeof sectionById>,
  field: "output" | "record",
): Promise<void> {
  await retentionRoot(tools, field).find('[data-settings-action="save-retention"]').trigger("click");
  await flushFrames();
}

/** 确认层关闭走 Transition：等它的离场动画结束再卸载，避免跨用例的残留 DOM 回调。 */
async function settleDialogClose(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 220));
  await flushFrames();
}

async function confirmRetentionDialog(): Promise<void> {
  const confirm = document.querySelector<HTMLElement>('[data-qio-confirm-action="confirm"]');
  if (!confirm) throw new Error("没有出现保留期限确认框");
  confirm.click();
  await flushFrames();
  await settleDialogClose();
}

async function cancelRetentionDialog(): Promise<void> {
  const cancel = document.querySelector<HTMLElement>('[data-qio-confirm-action="cancel"]');
  if (!cancel) throw new Error("没有出现保留期限确认框");
  cancel.click();
  await flushFrames();
  await settleDialogClose();
}

async function submitRetention(
  tools: ReturnType<typeof sectionById>,
  field: "output" | "record",
  choice: "forever" | "days",
  days?: number,
): Promise<void> {
  await chooseRetentionMode(retentionRoot(tools, field), choice);
  if (choice === "days") {
    await retentionInput(tools, field).setValue(String(days));
    await nextTick();
  }
  await clickRetentionSave(tools, field);
  await confirmRetentionDialog();
}

async function typeOnly(
  input: { element: Element; trigger: (event: string) => Promise<void> },
  value: string,
): Promise<void> {
  (input.element as HTMLInputElement).value = value;
  await input.trigger("input");
  await nextTick();
}

async function mountTools() {
  const { api } = await import("../../../services/api");
  const w = await mountSettings();
  await openCategory(w, "tools");
  const tools = sectionById(w, "tools");
  return { api, w, tools };
}

describe("即时保存失败回滚", () => {
  it("工具记录开关失败：控件回到真实值并给出分区内联错误", async () => {
    const { api } = await import("../../../services/api");
    (api.updateToolHistorySettings as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("500 boom"),
    );
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");

    await tools.find('button[aria-label="保存工具输出全文开关"]').trigger("click");
    await flushFrames();

    expect(
      tools.find('button[aria-label="保存工具输出全文开关"]').attributes("aria-checked"),
    ).toBe("true");
    expect(tools.find(".set-notice.err").text()).toContain("保存工具记录设置失败");
    w.unmount();
  });

  it("工具记录有两个保留期限（输出 vs 整条记录），各自保存且只写自己那个字段", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");

    expect(tools.text()).toContain("输出保留天数");
    expect(tools.text()).toContain("记录保留天数");
    expect(tools.text()).toContain("删除整条工具记录");

    // 输出：指定 30 天 → 保存 → 确认框先说清将应用的期限与清理后果
    await chooseRetentionMode(retentionRoot(tools, "output"), "days");
    await retentionInput(tools, "output").setValue("30");
    await nextTick();
    await clickRetentionSave(tools, "output");
    const outputDialog = document.querySelector('[role="dialog"]')?.textContent ?? "";
    expect(outputDialog).toContain("保留 30 天");
    expect(outputDialog).toContain("只清空输出全文");
    await confirmRetentionDialog();
    expect(api.updateToolHistorySettings).toHaveBeenCalledWith({ output_retention_days: 30 });
    expect(api.updateToolHistorySettings).toHaveBeenCalledTimes(1);

    // 记录：指定 120 天 → 保存 → 确认；只写 record_retention_days
    await chooseRetentionMode(retentionRoot(tools, "record"), "days");
    await retentionInput(tools, "record").setValue("120");
    await nextTick();
    await clickRetentionSave(tools, "record");
    const recordDialog = document.querySelector('[role="dialog"]')?.textContent ?? "";
    expect(recordDialog).toContain("保留 120 天");
    expect(recordDialog).toContain("删除已超期的整条工具记录");
    await confirmRetentionDialog();
    expect(api.updateToolHistorySettings).toHaveBeenCalledWith({ record_retention_days: 120 });
    w.unmount();
  });
});

describe("#63 非法文本不保存 / 永久保留只在明确选择并提交后写 0", () => {
  it("输出保留期输入 abc / 1e / -1：不发保存请求、有可读提示、显示最近保存值 90", async () => {
    const { api, w, tools } = await mountTools();
    const update = api.updateToolHistorySettings as ReturnType<typeof vi.fn>;
    const input = retentionInput(tools, "output");

    for (const bad of ["abc", "1e", " -1"]) {
      await typeOnly(input, bad);
      await input.trigger("blur");
      await flushFrames();
      // 不发保存请求（空白/非法/低于下限都不是用户表达的合法值）
      expect(update, bad).not.toHaveBeenCalled();
      // 可读提示（不是把错误塞进控制台）：保留期限自己的范围口径
      expect(tools.text(), bad).toContain(
        "请输入 1–3650 的整数天数，或选择永久保留",
      );
      // 显示仍是最近已保存值 90，而不是空白或 0
      expect((input.element as HTMLInputElement).value, bad).toBe("90");
    }
    w.unmount();
  });

  it("旧的 0 = 永久：进入设置显示「永久保留」被选中，不出现天数输入，也不自动写", async () => {
    const { api } = await import("../../../services/api");
    (api.getToolHistorySettings as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 0,
      record_retention_days: 0,
      record_count: 3,
    });
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");
    const root = retentionRoot(tools, "output");
    const modes = root.findAll('[role="radio"]');
    expect(modes[0].text()).toContain("永久保留");
    expect(modes[0].attributes("aria-checked")).toBe("true");
    expect(tools.find('input[aria-label="输出保留（天）"]').exists()).toBe(false);
    expect(root.find('[data-retention-saved]').text()).toContain("永久保留");
    expect(retentionRoot(tools, "record").find('[data-retention-saved]').text()).toContain(
      "当前共 3 条记录",
    );
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    w.unmount();
  });

  it("从「指定天数」明确改成永久保留并确认：只写一个字段（值为 0），保留真实清理结果", async () => {
    const { api } = await import("../../../services/api");
    (api.updateToolHistorySettings as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 0,
      record_retention_days: 0,
      purged: 2,
    });
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");

    await submitRetention(tools, "output", "forever");
    expect(api.updateToolHistorySettings).toHaveBeenCalledTimes(1);
    expect(api.updateToolHistorySettings).toHaveBeenCalledWith({ output_retention_days: 0 });
    expect(tools.find(".set-notice.ok").text()).toContain("清理了 2 条旧输出");
    expect(retentionRoot(tools, "output").findAll('[role="radio"]')[0].attributes("aria-checked")).toBe(
      "true",
    );
    w.unmount();
  });
});

describe("#64 清空 / 离开 / 只切模式都只是草稿：不写入、回显真实保存值", () => {
  it("清空输出保留天数后失焦：提示必填、回显 90、不发请求；不出现假 0", async () => {
    const { api, w, tools } = await mountTools();
    const input = retentionInput(tools, "output");

    await typeOnly(input, "");
    // 编辑过程中：输入框为空，但父级没被写成 0（不能出现「后端是 90、界面显示 0」）
    expect((input.element as HTMLInputElement).value).toBe("");
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();

    await input.trigger("blur");
    await flushFrames();
    expect(tools.text()).toContain("请输入 1–3650 的整数天数，或选择永久保留");
    expect((input.element as HTMLInputElement).value).toBe("90");
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    w.unmount();
  });

  it("只切到「永久保留」但不保存：0 次写入；离开再进来仍是 90 天", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");
    const root = retentionRoot(tools, "output");

    await chooseRetentionMode(root, "forever");
    expect(root.findAll('[role="radio"]')[0].attributes("aria-checked")).toBe("true");
    expect(root.find('[data-retention-next]').text()).toContain("永久保留");
    expect(root.find('[data-retention-next]').attributes("data-retention-dirty")).toBe("1");
    await flushFrames();
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    w.unmount();
    document.body.innerHTML = "";

    const again = await mountSettings();
    await openCategory(again, "tools");
    const againTools = sectionById(again, "tools");
    expect(
      (retentionInput(againTools, "output").element as HTMLInputElement).value,
    ).toBe("90");
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    again.unmount();
  });
});

describe("保留期限：确认前不写入（取消 / Esc / 载入未完成）", () => {
  it("选了指定天数并点保存，取消确认：0 次写入，草稿保留但标未保存", async () => {
    const { api, w, tools } = await mountTools();
    const root = retentionRoot(tools, "output");
    await retentionInput(tools, "output").setValue("30");
    await nextTick();

    await clickRetentionSave(tools, "output");
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    await cancelRetentionDialog();

    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(root.find('[data-retention-next]').attributes("data-retention-dirty")).toBe("1");
    expect((retentionInput(tools, "output").element as HTMLInputElement).value).toBe("30");
    w.unmount();
  });

  it("确认框按 Esc：0 次写入，模式与草稿不变", async () => {
    const { api, w, tools } = await mountTools();
    await retentionInput(tools, "output").setValue("30");
    await nextTick();
    await clickRetentionSave(tools, "output");
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await flushFrames();
    await settleDialogClose();

    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect((retentionInput(tools, "output").element as HTMLInputElement).value).toBe("30");
    w.unmount();
  });

  it("载入完成前不能保存（也不会写默认天数）；读到真实值后才可编辑提交", async () => {
    const { api } = await import("../../../services/api");
    let resolveLoad: (value: unknown) => void = () => {};
    (api.getToolHistorySettings as ReturnType<typeof vi.fn>).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveLoad = resolve;
        }),
    );
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");

    expect(tools.find('[data-im="tools-records-status"]').text()).toContain("正在读取工具记录设置");
    expect(
      retentionRoot(tools, "output")
        .find('[data-settings-action="save-retention"]')
        .attributes("disabled"),
    ).toBeDefined();
    expect(
      retentionRoot(tools, "output").findAll('[role="radio"]')[1].attributes("disabled"),
    ).toBeDefined();
    // 尚未读取：默认值不是事实，不能先亮出「当前已保存 / 将应用」
    expect(retentionRoot(tools, "output").find('[data-retention-saved]').exists()).toBe(false);
    expect(retentionRoot(tools, "output").find('[data-retention-next]').exists()).toBe(false);

    resolveLoad({ record_outputs: true, output_retention_days: 90, record_retention_days: 0 });
    await flushFrames();
    expect(tools.find('[data-im="tools-records-status"]').exists()).toBe(false);
    // 读取后无改动：只有一份已保存值，不再出现同值的「将应用」
    expect(retentionRoot(tools, "output").find('[data-retention-saved]').text()).toContain(
      "保留 90 天",
    );
    expect(retentionRoot(tools, "output").find('[data-retention-next]').exists()).toBe(false);
    expect(
      retentionRoot(tools, "output").findAll('[role="radio"]')[1].attributes("disabled"),
    ).toBeUndefined();

    await retentionInput(tools, "output").setValue("30");
    await nextTick();
    expect(
      retentionRoot(tools, "output")
        .find('[data-settings-action="save-retention"]')
        .attributes("disabled"),
    ).toBeUndefined();
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    w.unmount();
  });
});

describe("#65 保存失败：回到实际生效值、可关闭、可重试、旧错误不残留", () => {
  it("503 失败：控件回 90、错误简短可关闭、技术详情可展开；重新保存成功后显示真正成功", async () => {
    const { api } = await import("../../../services/api");
    const update = api.updateToolHistorySettings as ReturnType<typeof vi.fn>;
    update.mockRejectedValueOnce(new Error("PUT /api/settings/tool-history -> 503: upstream overloaded"));
    update.mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 30,
      record_retention_days: 0,
      purged: 0,
    });

    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");
    await submitRetention(tools, "output", "days", 30);
    const input = retentionInput(tools, "output");

    expect((input.element as HTMLInputElement).value).toBe("90");
    const error = tools.find(".set-notice.err");
    expect(error.text()).toContain("保存输出保留期失败");
    // 错误简短：不把整段 URL/状态码塞进主提示
    expect(error.text()).not.toContain("503");
    // 技术诊断按需查看（只在分区提示的 details 里，不混进诊断区）
    expect(tools.find('[data-settings-notice="tools"] details').text()).toContain("技术详情");
    expect(tools.find('[data-settings-notice="tools"] details').text()).toContain("503");
    // 可关闭
    await tools.find('button[aria-label="关闭这项提示"]').trigger("click");
    await nextTick();
    expect(tools.find(".set-notice.err").exists()).toBe(false);

    // 关闭后重新输入同一个值再保存：仍能真正保存（不是只能靠「重试」按钮）
    await submitRetention(tools, "output", "days", 30);
    expect((input.element as HTMLInputElement).value).toBe("30");
    expect(tools.find(".set-notice.ok").text()).toContain("输出保留期已保存");
    w.unmount();
  });

  it("重试按钮重放原操作：失败后点重试，成功后值真正生效", async () => {
    const { api } = await import("../../../services/api");
    const update = api.updateToolHistorySettings as ReturnType<typeof vi.fn>;
    update.mockRejectedValueOnce(new Error("503 boom"));
    update.mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 40,
      record_retention_days: 0,
      purged: 0,
    });
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");
    await submitRetention(tools, "output", "days", 40);
    const input = retentionInput(tools, "output");
    expect((input.element as HTMLInputElement).value).toBe("90");

    await tools.find('[data-settings-action="retry"]').trigger("click");
    await flushFrames();
    expect(update).toHaveBeenCalledTimes(2);
    // 重试的是原来那次写入（同一字段 40），不是让用户从头再填
    expect(update.mock.calls[1][0]).toEqual({ output_retention_days: 40 });
    expect((input.element as HTMLInputElement).value).toBe("40");
    expect(tools.find(".set-notice.ok").text()).toContain("输出保留期已保存");
    w.unmount();
  });

  it("失败后再保存新值成功：旧错误被这次成功清掉，控件显示新值", async () => {
    const { api } = await import("../../../services/api");
    const update = api.updateToolHistorySettings as ReturnType<typeof vi.fn>;
    update.mockRejectedValueOnce(new Error("503 boom"));
    update.mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 30,
      record_retention_days: 0,
      purged: 0,
    });
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");

    await submitRetention(tools, "output", "days", 30);
    expect(tools.find(".set-notice.err").exists()).toBe(true);
    await submitRetention(tools, "output", "days", 30);

    expect((retentionInput(tools, "output").element as HTMLInputElement).value).toBe("30");
    expect(tools.find(".set-notice.err").exists()).toBe(false);
    expect(tools.find(".set-notice.ok").text()).toContain("输出保留期已保存");
    w.unmount();
  });
});

describe("保留期限：读取失败可重试 / 清理结果如实显示", () => {
  it("工具记录设置读取失败：分区内联报错并可重试；重试成功后恢复真实已保存期限", async () => {
    const { api } = await import("../../../services/api");
    const load = api.getToolHistorySettings as ReturnType<typeof vi.fn>;
    load.mockRejectedValueOnce(new Error("network down"));
    load.mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 45,
      record_retention_days: 0,
    });
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");

    expect(tools.find(".set-notice.err").text()).toContain("加载工具调用历史设置失败");
    expect(tools.find('[data-im="tools-records-status"]').text()).toContain("尚未读取");
    // 暂未读取不能提交任何天数
    expect(
      retentionRoot(tools, "output")
        .find('[data-settings-action="save-retention"]')
        .attributes("disabled"),
    ).toBeDefined();

    await tools.find('[data-settings-action="retry"]').trigger("click");
    await flushFrames();
    expect(tools.find('[data-im="tools-records-status"]').exists()).toBe(false);
    expect((retentionInput(tools, "output").element as HTMLInputElement).value).toBe("45");
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    w.unmount();
  });

  it("整条记录按天到期删除：成功提示保留真实删除条数", async () => {
    const { api } = await import("../../../services/api");
    (api.updateToolHistorySettings as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 90,
      record_retention_days: 30,
      records_purged: 4,
    });
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");

    await submitRetention(tools, "record", "days", 30);
    expect(api.updateToolHistorySettings).toHaveBeenCalledWith({ record_retention_days: 30 });
    expect(tools.find(".set-notice.ok").text()).toContain("删除了 4 条整条记录");
    expect(
      retentionRoot(tools, "record").find('[data-retention-saved]').text(),
    ).toContain("保留 30 天");
    expect(retentionRoot(tools, "record").find('[data-retention-next]').exists()).toBe(false);
    expect(retentionRoot(tools, "record").attributes("data-retention-dirty")).toBe("0");
    w.unmount();
  });
});

describe("保留期限：双字段并发 / 关闭输出全文不改期限 / 待确认期间重新读取", () => {
  it("双字段并发保存：各自在途、各自成功；响应只回填自己那个字段", async () => {
    const { api } = await import("../../../services/api");
    const update = api.updateToolHistorySettings as ReturnType<typeof vi.fn>;
    const calls: Array<{ body: Record<string, number>; resolve: (value: unknown) => void }> = [];
    update.mockImplementation(
      (body: Record<string, number>) =>
        new Promise((resolve) => {
          calls.push({ body, resolve });
        }),
    );
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");

    await chooseRetentionMode(retentionRoot(tools, "output"), "days");
    await retentionInput(tools, "output").setValue("30");
    await nextTick();
    await clickRetentionSave(tools, "output");
    await confirmRetentionDialog();

    await chooseRetentionMode(retentionRoot(tools, "record"), "days");
    await retentionInput(tools, "record").setValue("120");
    await nextTick();
    await clickRetentionSave(tools, "record");
    await confirmRetentionDialog();

    expect(update).toHaveBeenCalledTimes(2);
    const outputCall = calls.find((call) => typeof call.body.output_retention_days === "number");
    const recordCall = calls.find((call) => typeof call.body.record_retention_days === "number");
    expect(outputCall, "输出字段的请求").toBeTruthy();
    expect(recordCall, "记录字段的请求").toBeTruthy();

    // 输出先结算：记录字段的已保存事实不能被它的响应（可能更旧）改掉
    outputCall!.resolve({ record_outputs: true, output_retention_days: 30, record_retention_days: 0 });
    await flushFrames();
    expect((retentionInput(tools, "output").element as HTMLInputElement).value).toBe("30");
    // 记录字段仍在途（草稿 120）：已保存值 0 只在「未保存」这一句里出现一次
    expect(retentionRoot(tools, "record").find('[data-retention-next]').text()).toContain(
      "当前已保存 永久保留",
    );
    expect(retentionRoot(tools, "record").find('[data-retention-saved]').exists()).toBe(false);

    recordCall!.resolve({ record_outputs: true, output_retention_days: 30, record_retention_days: 120 });
    await flushFrames();
    expect((retentionInput(tools, "record").element as HTMLInputElement).value).toBe("120");
    expect(retentionRoot(tools, "record").find('[data-retention-saved]').text()).toContain("保留 120 天");
    w.unmount();
  });

  it("关闭输出全文不改动此前保留期限：只提交 record_outputs，天数草稿与已保存事实不变", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");
    const root = retentionRoot(tools, "output");

    expect(root.find('[data-retention-saved]').text()).toContain("保留 90 天");
    await tools.find('button[aria-label="保存工具输出全文开关"]').trigger("click");
    await flushFrames();

    expect(api.updateToolHistorySettings).toHaveBeenCalledWith({ record_outputs: false });
    expect(api.updateToolHistorySettings).toHaveBeenCalledTimes(1);
    expect(root.find('[data-retention-saved]').text()).toContain("保留 90 天");
    expect((retentionInput(tools, "output").element as HTMLInputElement).value).toBe("90");
    w.unmount();
  });

  it("待确认期间重新读取到别的已保存期限：这次确认取消，0 次写入", async () => {
    const { api } = await import("../../../services/api");
    const w = await mountSettings();
    await openCategory(w, "tools");
    const tools = sectionById(w, "tools");
    await retentionInput(tools, "output").setValue("30");
    await nextTick();
    await clickRetentionSave(tools, "output");
    expect(document.querySelector('[role="dialog"]')).not.toBeNull();

    // 确认期间权威读取返回了另一个已保存值：不能按旧结论写入
    (api.getToolHistorySettings as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 120,
      record_retention_days: 0,
    });
    await tools.find('[data-im="tools-diagnostics"] summary').trigger("click");
    await nextTick();
    await tools.find('[data-im="tools-records-reload"]').trigger("click");
    await flushFrames();

    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    expect((retentionInput(tools, "output").element as HTMLInputElement).value).toBe("120");
    w.unmount();
  });
});

/* ------------------------------------------------------------------ *
 * 返修 E：保留期限只呈现一份「已保存」；有改动才显示「未保存」的变化
 * ------------------------------------------------------------------ */

function countIn(text: string, needle: string): number {
  return text.split(needle).length - 1;
}

describe("返修 E：保留期限显示状态（一份已保存 / 未保存变化 / 无效草稿）", () => {
  it("载入后无改动：两个字段都只有一份已保存值，不再出现「将应用」", async () => {
    const { api, w, tools } = await mountTools();
    for (const field of ["output", "record"] as const) {
      const root = retentionRoot(tools, field);
      expect(root.find('[data-retention-saved]').exists(), field).toBe(true);
      expect(root.find('[data-retention-next]').exists(), field).toBe(false);
      expect(root.find('[data-retention-invalid]').exists(), field).toBe(false);
      expect(root.attributes("data-retention-dirty"), field).toBe("0");
    }
    // 同一个已保存值在字段里只出现一次（旧行为是「当前已保存 90 天」+「将应用 90 天」）
    expect(countIn(retentionRoot(tools, "output").text(), "保留 90 天")).toBe(1);

    // 无改动：保存按钮不可点，也不会进入确认框
    const save = retentionRoot(tools, "output").find('[data-settings-action="save-retention"]');
    expect(save.attributes("disabled")).toBeDefined();
    await save.trigger("click");
    await flushFrames();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    w.unmount();
  });

  it("改成有效天数：只显示「未保存」的当前已保存 → 将应用；改回原值后提示消失", async () => {
    const { api, w, tools } = await mountTools();
    const root = retentionRoot(tools, "output");
    const input = retentionInput(tools, "output");

    await input.setValue("30");
    await nextTick();
    expect(root.attributes("data-retention-dirty")).toBe("1");
    // 有变化时不再另起一行重复已保存值：当前值与将应用值在同一句里说清
    expect(root.find('[data-retention-saved]').exists()).toBe(false);
    const next = root.find('[data-retention-next]');
    expect(next.exists()).toBe(true);
    expect(next.text()).toContain("未保存");
    expect(next.text()).toContain("当前已保存");
    expect(next.text()).toContain("保留 90 天");
    expect(next.text()).toContain("将应用");
    expect(next.text()).toContain("保留 30 天");
    expect(next.text()).toContain("只清空输出全文");
    expect(countIn(next.text(), "保留 90 天")).toBe(1);
    expect(countIn(next.text(), "保留 30 天")).toBe(1);

    // 改回原值：dirty=false，未保存提示消失，只剩一份已保存值
    await input.setValue("90");
    await nextTick();
    expect(root.attributes("data-retention-dirty")).toBe("0");
    expect(root.find('[data-retention-next]').exists()).toBe(false);
    expect(root.find('[data-retention-saved]').text()).toContain("保留 90 天");
    expect(countIn(root.text(), "保留 90 天")).toBe(1);
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    w.unmount();
  });

  it("切换模式再切回同一模式：草稿与原值一致，dirty 归零且不显示未保存", async () => {
    const { w, tools } = await mountTools();
    const root = retentionRoot(tools, "output");

    await chooseRetentionMode(root, "forever");
    expect(root.attributes("data-retention-dirty")).toBe("1");
    expect(root.find('[data-retention-next]').text()).toContain("永久保留");

    await chooseRetentionMode(root, "days");
    expect(root.attributes("data-retention-dirty")).toBe("0");
    expect(root.find('[data-retention-next]').exists()).toBe(false);
    expect(root.find('[data-retention-saved]').text()).toContain("保留 90 天");
    w.unmount();
  });

  it("无效草稿（非整数 / 超上限）：就地校验、不显示将应用伪值、不打开确认、不发请求", async () => {
    const { api, w, tools } = await mountTools();
    const root = retentionRoot(tools, "output");
    const input = retentionInput(tools, "output");
    const save = root.find('[data-settings-action="save-retention"]');

    for (const bad of ["1.5", "3651", "5000"]) {
      await typeOnly(input, bad);
      expect(root.attributes("data-retention-dirty"), bad).toBe("1");
      // 已保存值仍是事实，但这里只显示它，不显示「将应用」的伪值
      expect(root.find('[data-retention-saved]').text(), bad).toContain("保留 90 天");
      expect(root.find('[data-retention-next]').exists(), bad).toBe(false);
      expect(root.text(), bad).not.toContain("将应用");
      const invalid = root.find('[data-retention-invalid]');
      expect(invalid.exists(), bad).toBe(true);
      expect(invalid.text(), bad).toContain("请输入 1–3650 的整数天数，或选择永久保留");
      expect(save.attributes("disabled"), bad).toBeDefined();

      await save.trigger("click");
      await flushFrames();
      expect(document.querySelector('[role="dialog"]'), bad).toBeNull();
      expect(api.updateToolHistorySettings, bad).not.toHaveBeenCalled();
    }
    w.unmount();
  });

  it("无效草稿（空 / 0 / 负数 / 非数字）：不伪造 0 或永久，回显已保存值并给同一句校验", async () => {
    const { api, w, tools } = await mountTools();
    const root = retentionRoot(tools, "output");
    const input = retentionInput(tools, "output");

    for (const bad of ["", "0", "-5", "abc"]) {
      await typeOnly(input, bad);
      // 编辑过程中父级仍是已保存的 90：不出现假的 0 天 / 永久，也没有未保存变化
      expect(root.attributes("data-retention-dirty"), bad).toBe("0");
      expect(root.find('[data-retention-next]').exists(), bad).toBe(false);
      expect(root.find('[data-retention-saved]').text(), bad).toContain("保留 90 天");
      expect(root.text(), bad).not.toContain("将应用");
      expect(api.updateToolHistorySettings, bad).not.toHaveBeenCalled();
    }

    await input.trigger("blur");
    await flushFrames();
    expect((input.element as HTMLInputElement).value).toBe("90");
    expect(tools.text()).toContain("请输入 1–3650 的整数天数，或选择永久保留");
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(api.updateToolHistorySettings).not.toHaveBeenCalled();
    w.unmount();
  });

  it("保存成功后回填：只剩一份新的已保存值；确认框说清当前值与将应用值且不重复", async () => {
    const { api, w, tools } = await mountTools();
    (api.updateToolHistorySettings as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      record_outputs: true,
      output_retention_days: 30,
      record_retention_days: 0,
    });
    const root = retentionRoot(tools, "output");
    const input = retentionInput(tools, "output");

    await input.setValue("30");
    await nextTick();
    await clickRetentionSave(tools, "output");

    const dialog = document.querySelector('[role="dialog"]')?.textContent ?? "";
    expect(dialog).toContain("当前已保存：保留 90 天");
    expect(dialog).toContain("新期限：保留 30 天");
    expect(dialog).toContain("只清空输出全文");
    // 确认框里两个值各出现一次，不是两份同值
    expect(countIn(dialog, "保留 90 天")).toBe(1);
    expect(countIn(dialog, "保留 30 天")).toBe(1);

    await confirmRetentionDialog();
    expect(api.updateToolHistorySettings).toHaveBeenCalledWith({ output_retention_days: 30 });
    expect(root.attributes("data-retention-dirty")).toBe("0");
    expect(root.find('[data-retention-next]').exists()).toBe(false);
    expect(root.find('[data-retention-saved]').text()).toContain("保留 30 天");
    expect(countIn(root.text(), "保留 30 天")).toBe(1);
    w.unmount();
  });
});
