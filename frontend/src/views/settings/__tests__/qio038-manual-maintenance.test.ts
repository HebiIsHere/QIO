/**
 * QIO 0.3.8 #6：「立即整理」的界面结论必须来自真实回执。
 *
 * 缺陷：以前无论后端做了什么都说「后台整理已启动」，于是待处理项没少、整理记录还是 0。
 * 修好后按后端知识整理的真实原因分开说：执行成功（带批次）/ 已有一批在跑 /
 * 没有可整理内容 / 执行失败（保留重试）。这里锁住这几条界面文案与双击防护。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { resetFloatPositions } from "../../../composables/floatingState";
import { flushFrames, mountSettings, openCategory, sectionById } from "./settingsTestUtils";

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
  resetFloatPositions();
  document.body.innerHTML = "";
});

afterEach(() => {
  document.body.innerHTML = "";
});

async function openMemory(w: Awaited<ReturnType<typeof mountSettings>>) {
  await openCategory(w, "memory");
  return sectionById(w, "memory");
}

/** 点「立即整理」→ 在窗口层确认框里确认（layer 档 Teleport 到 body，按文档查）。 */
async function runNow(models: ReturnType<typeof sectionById>) {
  await models.find('[data-testid="maintenance-run"]').trigger("click");
  await nextTick();
  const confirm = document.querySelector('[data-qio-confirm-action="confirm"]') as HTMLElement | null;
  expect(confirm).not.toBeNull();
  confirm!.click();
  await flushFrames();
}

describe("#6 立即整理：界面按真实回执说话", () => {
  it("执行成功：说清批次、状态与生效条数，并指向整理记录", async () => {
    const { api } = await import("../../../services/api");
    (api.runMaintenance as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      started: true,
      accepted: true,
      running: false,
      reason: null,
      knowledge: {
        ok: true,
        accepted: true,
        started: true,
        running: false,
        reason: "completed",
        batch_id: "mb_abc123",
        batch_seq: 3,
        status: "completed",
        applied: 2,
        asked: 1,
        rejected: 0,
        pending_change_count: 5,
        processed_change_seq: 5,
        error: null,
      },
    });
    const w = await mountSettings();
    const models = await openMemory(w);
    await runNow(models);

    const notice = models.find(".set-notice");
    expect(notice.exists()).toBe(true);
    const text = notice.text();
    expect(text).toContain("整理已完成");
    expect(text).toContain("批次 mb_abc123");
    expect(text).toContain("生效 2 条");
    expect(text).toContain("新增提问 1 条");
    expect(text).toContain("星球");
    expect(text).not.toContain("后台整理已启动");
    w.unmount();
  });

  it("没有可整理内容：直接说没有待处理变更（不说「已启动」）", async () => {
    const { api } = await import("../../../services/api");
    (api.runMaintenance as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      started: true,
      accepted: true,
      running: false,
      reason: null,
      knowledge: {
        ok: true,
        accepted: true,
        started: false,
        running: false,
        reason: "no_pending",
        pending_change_count: 0,
      },
    });
    const w = await mountSettings();
    const models = await openMemory(w);
    await runNow(models);
    const text = models.find(".set-notice").text();
    expect(text).toContain("没有可整理的内容");
    expect(text).not.toContain("后台整理已启动");
    w.unmount();
  });

  it("已有一批在运行：说明没有重复启动", async () => {
    const { api } = await import("../../../services/api");
    (api.runMaintenance as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      started: true,
      accepted: true,
      running: true,
      reason: null,
      knowledge: {
        ok: true,
        accepted: true,
        started: false,
        running: true,
        reason: "already_running",
        batch_seq: 7,
        pending_change_count: 5,
      },
    });
    const w = await mountSettings();
    const models = await openMemory(w);
    await runNow(models);
    const text = models.find(".set-notice").text();
    expect(text).toContain("已有一批整理在运行");
    expect(text).toContain("没有重复启动");
    w.unmount();
  });

  it("执行失败：错误提示保留可重试，处理位置保留", async () => {
    const { api } = await import("../../../services/api");
    (api.runMaintenance as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      started: true,
      accepted: true,
      running: false,
      reason: null,
      knowledge: {
        ok: false,
        accepted: true,
        started: true,
        running: false,
        reason: "failed",
        batch_id: "mb_failed",
        status: "failed",
        applied: 0,
        pending_change_count: 5,
        processed_change_seq: 0,
        error: "RuntimeError: 没有可用模型适配器",
      },
    });
    const w = await mountSettings();
    const models = await openMemory(w);
    await runNow(models);

    const errNotice = models.find(".set-notice.err");
    expect(errNotice.exists()).toBe(true);
    expect(errNotice.text()).toContain("这次整理没有完成");
    expect(models.find('[data-settings-action="retry"]').exists()).toBe(true);
    const detail = models.find('[data-settings-notice="memory"] details').text();
    expect(detail).toContain("没有可用模型适配器");
    w.unmount();
  });

  it("启动请求在途：按钮不再接受第二次点击（不重复提交）", async () => {
    const { api } = await import("../../../services/api");
    let resolveRun: (value: unknown) => void = () => {};
    (api.runMaintenance as ReturnType<typeof vi.fn>).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveRun = resolve;
        }),
    );
    const w = await mountSettings();
    const models = await openMemory(w);
    await models.find('[data-testid="maintenance-run"]').trigger("click");
    await nextTick();
    const confirm = document.querySelector('[data-qio-confirm-action="confirm"]') as HTMLElement | null;
    expect(confirm).not.toBeNull();
    confirm!.click();
    await nextTick();

    const button = models.find('[data-testid="maintenance-run"]');
    expect(button.attributes("disabled")).toBeDefined();
    expect(button.text()).toContain("正在启动");
    await button.trigger("click");
    await button.trigger("click");
    expect(api.runMaintenance).toHaveBeenCalledTimes(1);

    resolveRun({
      ok: true,
      started: true,
      accepted: true,
      running: false,
      reason: null,
      knowledge: { ok: true, accepted: true, started: false, running: false, reason: "no_pending" },
    });
    await flushFrames();
    expect(models.find(".set-notice").text()).toContain("没有可整理的内容");
    w.unmount();
  });
});
