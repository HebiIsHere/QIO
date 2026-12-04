import { describe, expect, it, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import MaintenanceRecords from "../MaintenanceRecords.vue";
import { useModalArbiterStore } from "../../../stores/modalArbiter";
import type { ManagePanelState } from "../managePanelState";

const mocks = vi.hoisted(() => ({
  listBatches: vi.fn(),
  getBatch: vi.fn(),
  previewRestore: vi.fn(),
  restore: vi.fn(),
}));

vi.mock("../../../services/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/api")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      listMaintenanceBatches: mocks.listBatches,
      getMaintenanceBatch: mocks.getBatch,
      previewMaintenanceRestore: mocks.previewRestore,
      restoreMaintenance: mocks.restore,
    },
  };
});

const batch = {
  id: "mb_1",
  trigger: "change_count",
  status: "completed",
  model: "fake-model",
  created_at: "2026-10-21T01:00:00+00:00",
  finished_at: "2026-10-21T01:03:00+00:00",
  stats: { applied: 1 },
  error: null,
};

const detail = {
  batch,
  items: [
    {
      id: "mi_1",
      batch_id: "mb_1",
      kind: "ask",
      status: "processed",
      question: "你最近还养着那只鹅吗？",
      reason: "需要确认现状",
      error: null,
      before: [{ content: "旧问题快照" }],
      after: [{ content: "新问题快照" }],
      updated_at: "2026-10-21T01:02:00+00:00",
    },
  ],
  operations: [
    {
      id: "op_merge",
      batch_id: "mb_1",
      action: "merge",
      status: "applied",
      target_ids: [{ knowledge_id: "kn_a" }],
      result_id: "kn_z",
      before: [{ content: "合并前的知识 A" }],
      after: [{ content: "合并后的知识 Z" }],
      created_at: "2026-10-21T01:01:00+00:00",
    },
  ],
  available: true,
};

const preview = {
  ok: true,
  preview: {
    ok: true,
    status: "preview",
    operations: [
      {
        operation_id: "op_merge",
        action: "merge",
        restoreable: true,
        partial: false,
        already_restored: false,
        reasons: [],
        targets: [{ knowledge_id: "kn_a", status: "restorable" }],
        product: { id: "kn_z", state: "current", reason: "" },
      },
    ],
    restoreable_count: 1,
    partial_count: 0,
    blocked_count: 0,
    already_restored_count: 0,
    warnings: [],
  },
};

function mountPanel(props: Record<string, unknown> = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(MaintenanceRecords, { props, global: { plugins: [pinia] } });
}

function detailVisible(w: ReturnType<typeof mountPanel>): boolean {
  return (w.find('[data-record-detail]').element as HTMLElement).style.display !== "none";
}

async function openBatch(w: ReturnType<typeof mountPanel>) {
  await flushPromises();
  await w.find('[data-record-id="mb_1"]').trigger("click");
  await flushPromises();
  await nextTick();
  return w;
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.listBatches.mockResolvedValue({
    batches: [batch],
    total: 1,
    truncated: false,
    available: true,
    warnings: [],
  });
  mocks.getBatch.mockResolvedValue(detail);
  mocks.previewRestore.mockResolvedValue(preview);
  mocks.restore.mockResolvedValue({
    ok: true,
    status: "restored",
    operations: [
      {
        operation_id: "op_merge",
        status: "restored",
        restored_knowledge_ids: ["kn_a"],
        blocked_knowledge_ids: [],
        reasons: [],
      },
    ],
  });
});

describe("MaintenanceRecords 列表 → 详情", () => {
  it("列表展示真实批次（状态/触发原因/时间/统计），点开进入详情", async () => {
    const w = mountPanel();
    await flushPromises();
    const row = w.find('[data-record-id="mb_1"]');
    expect(row.exists()).toBe(true);
    expect(row.text()).toContain("已完成");
    expect(row.text()).toContain("变化数达到阈值");
    expect(row.text()).toContain("2026-10-21T01:00:00+00:00");
    await requestOpen(w);
    expect(detailVisible(w)).toBe(true);
    const text = w.find('[data-record-detail]').text();
    expect(text).toContain("生效 1");
    expect(text).toContain("耗时 3 分钟");
    expect(text).toContain("fake-model");
  });

  it("打开详情后返回列表", async () => {
    const w = mountPanel();
    await openBatch(w);
    await w.find('[data-records-back]').trigger("click");
    await flushPromises();
    await nextTick();
    expect(detailVisible(w)).toBe(false);
    expect(w.find('[data-record-id="mb_1"]').exists()).toBe(true);
  });

  it("列表读取失败给原因与重试；不可用时不伪造数据", async () => {
    mocks.listBatches.mockRejectedValueOnce(new Error("offline"));
    const w = mountPanel();
    await flushPromises();
    expect(w.find(".mr-error").text()).toContain("offline");
    w.unmount();

    mocks.listBatches.mockResolvedValueOnce({
      batches: [],
      total: 0,
      truncated: false,
      available: false,
      warnings: ["维护记录存储不可用"],
    });
    const w2 = mountPanel();
    await flushPromises();
    expect(w2.text()).toContain("维护记录存储不可用");
    w2.unmount();
  });

  it("focusBatchId 直接打开对应批次详情", async () => {
    const w = mountPanel({ focusBatchId: "mb_1" });
    await flushPromises();
    await nextTick();
    expect(detailVisible(w)).toBe(true);
    expect(w.find('[data-record-detail]').text()).toContain("整理详情");
    w.unmount();
  });
});

async function requestOpen(w: ReturnType<typeof mountPanel>) {
  await w.find('[data-record-id="mb_1"]').trigger("click");
  await flushPromises();
}

describe("MaintenanceRecords 受影响条目：默认折叠、点开才看前后对比", () => {
  it("默认不展开差异；点开显示真实修改前后内容，再点收起", async () => {
    const w = mountPanel();
    await openBatch(w);
    const item = w.find('[data-record-item-id="op_merge"]');
    expect(item.exists()).toBe(true);
    expect(w.find('[data-record-diff]').exists()).toBe(false);
    await item.find(".mr-item-head").trigger("click");
    await nextTick();
    const diff = w.find('[data-record-diff]');
    expect(diff.exists()).toBe(true);
    expect(diff.text()).toContain("合并前的知识 A");
    expect(diff.text()).toContain("合并后的知识 Z");
    await w.find('[data-record-item-id="op_merge"] .mr-item-head').trigger("click");
    await nextTick();
    expect(w.find('[data-record-diff]').exists()).toBe(false);
    w.unmount();
  });

  it("没有快照时如实说明，而不是留空", async () => {
    mocks.getBatch.mockResolvedValueOnce({
      ...detail,
      operations: [{ ...detail.operations[0], before: [], after: [] }],
    });
    const w = mountPanel();
    await openBatch(w);
    await w.find('[data-record-item-id="op_merge"] .mr-item-head').trigger("click");
    await nextTick();
    const diff = w.find('[data-record-diff]').text();
    expect(diff).toContain("没有留下修改前快照");
    expect(diff).toContain("没有留下修改后快照");
    w.unmount();
  });
});

describe("MaintenanceRecords 撤回 / 恢复：预览与确认复用中央弹窗", () => {
  it("整批撤回：先预览影响，取消不发请求，确认才调用恢复", async () => {
    const w = mountPanel();
    await openBatch(w);
    await w.find(".mr-preview-batch").trigger("click");
    await flushPromises();
    expect(mocks.previewRestore).toHaveBeenCalledWith({ batch_id: "mb_1" });
    const dialog = w.find(".restore-dialog");
    expect(dialog.exists()).toBe(true);
    expect(dialog.text()).toContain("整批撤回这次记忆整理");
    expect(dialog.find('[data-testid="restore-summary"]').text()).toContain("可恢复 1");

    await w.find(".restore-dialog__cancel").trigger("click");
    await flushPromises();
    expect(mocks.restore).not.toHaveBeenCalled();
    expect(w.find(".restore-dialog").exists()).toBe(false);

    await w.find(".mr-preview-batch").trigger("click");
    await flushPromises();
    await w.find(".restore-dialog__confirm").trigger("click");
    await flushPromises();
    expect(mocks.restore).toHaveBeenCalledWith({ batch_id: "mb_1", confirm: true });
    expect(w.find(".restore-dialog").exists()).toBe(false);
    expect(w.find(".mr-result").text()).toContain("恢复已完成");
    expect(w.find(".mr-result").text()).toContain("已恢复");
    w.unmount();
  });

  it("单条恢复：中央弹窗标题与确认文案是「这一项」，并带真实 item_id", async () => {
    const w = mountPanel();
    await openBatch(w);
    await w.find(".mr-item-restore-open").trigger("click");
    await flushPromises();
    expect(mocks.previewRestore).toHaveBeenCalledWith({ item_id: "mi_1" });
    const dialog = w.find(".restore-dialog");
    expect(dialog.text()).toContain("恢复这一项的维护修改");
    expect(dialog.find(".restore-dialog__confirm").text()).toContain("恢复这一项");
    await w.find(".restore-dialog__confirm").trigger("click");
    await flushPromises();
    expect(mocks.restore).toHaveBeenCalledWith({ item_id: "mi_1", confirm: true });
    w.unmount();
  });

  it("恢复失败留在弹窗里、给出原因，不假装完成", async () => {
    mocks.restore.mockRejectedValueOnce(new Error("offline"));
    const w = mountPanel();
    await openBatch(w);
    await w.find(".mr-preview-batch").trigger("click");
    await flushPromises();
    await w.find(".restore-dialog__confirm").trigger("click");
    await flushPromises();
    expect(w.find(".restore-dialog").exists()).toBe(true);
    expect(w.find(".restore-dialog").text()).toContain("恢复没有完成");
    expect(w.find(".restore-dialog").text()).toContain("offline");
    w.unmount();
  });

  it("更高优先级中央弹窗占用时不强行叠层，给出真实说明", async () => {
    const w = mountPanel();
    await openBatch(w);
    const arbiter = useModalArbiterStore();
    arbiter.open({ id: "qio-close-ask", kind: "close-ask", dismissible: true });
    await w.find(".mr-preview-batch").trigger("click");
    await flushPromises();
    expect(w.find(".restore-dialog").exists()).toBe(false);
    expect(w.text()).toContain("另一个中央弹窗正在处理");
    arbiter.reset();
    w.unmount();
  });
});

/** 父页头契约：组件只报告自己那次请求的真实状态。 */
function lastState(w: ReturnType<typeof mountPanel>): ManagePanelState | undefined {
  const events = w.emitted("state") as ManagePanelState[][] | undefined;
  return events && events.length ? events[events.length - 1]![0] : undefined;
}

describe("MaintenanceRecords 列表状态：未读取 / 读取中 / 不可用 / 失败 / 空 / 截断", () => {
  it("列表不再重复父页头标题，刷新与详情操作保留", async () => {
    const w = mountPanel();
    await flushPromises();
    expect(w.find(".mr-title").exists()).toBe(false);
    expect(w.find(".mr-refresh").exists()).toBe(true);
    await openBatch(w);
    expect(w.find("[data-record-detail]").text()).toContain("整理详情");
    w.unmount();
  });

  it("读取中如实说明，不提前写「暂无整理记录」", async () => {
    let release!: (value: unknown) => void;
    mocks.listBatches.mockImplementationOnce(
      () => new Promise((resolve) => { release = resolve; }),
    );
    const w = mountPanel();
    await nextTick();
    expect(w.find('[data-records-state="loading"]').text()).toContain("正在读取整理记录");
    expect(w.text()).not.toContain("暂无整理记录");
    release({ batches: [], total: 0, truncated: false, available: true, warnings: [] });
    await flushPromises();
    expect(w.find("[data-records-empty]").text()).toContain("暂无整理记录");
    w.unmount();
  });

  it("成功读取且服务端可用、确实为空才写「暂无整理记录」", async () => {
    mocks.listBatches.mockResolvedValueOnce({
      batches: [],
      total: 0,
      truncated: false,
      available: true,
      warnings: [],
    });
    const w = mountPanel();
    await flushPromises();
    expect(w.find("[data-records-empty]").text()).toContain("暂无整理记录");
    w.unmount();
  });

  it("后端暂不提供：说明不可用与真实重试，不写成「本来就没有」", async () => {
    mocks.listBatches.mockResolvedValueOnce({
      batches: [],
      total: 0,
      truncated: false,
      available: false,
      warnings: ["整理记录存储不可用（迁移 48 未应用）"],
    });
    const w = mountPanel();
    await flushPromises();
    const box = w.find('[data-records-state="unavailable"]');
    expect(box.text()).toContain("整理记录存储不可用");
    expect(w.text()).not.toContain("暂无整理记录");
    expect(w.find("[data-records-retry]").exists()).toBe(true);
    w.unmount();
  });

  it("listTotal 大于本批展示数：分别说明本批条数与总数", async () => {
    mocks.listBatches.mockResolvedValueOnce({
      batches: [batch],
      total: 7,
      truncated: false,
      available: true,
      warnings: [],
    });
    const w = mountPanel();
    await flushPromises();
    const note = w.find("[data-records-partial]").text();
    expect(note).toContain("本批显示 1 个");
    expect(note).toContain("共 7 个");
    w.unmount();
  });

  it("截断时明确说明服务端只返回了一部分", async () => {
    mocks.listBatches.mockResolvedValueOnce({
      batches: [batch],
      total: 7,
      truncated: true,
      available: true,
      warnings: [],
    });
    const w = mountPanel();
    await flushPromises();
    const note = w.find("[data-records-truncated]").text();
    expect(note).toContain("服务端已截断");
    expect(note).toContain("本批显示 1 个");
    w.unmount();
  });

  it("刷新失败：给真实原因与重试，不把「没读到」当成空列表", async () => {
    const w = mountPanel();
    await flushPromises();
    mocks.listBatches.mockRejectedValueOnce(new Error("offline"));
    await w.find(".mr-refresh").trigger("click");
    await flushPromises();
    expect(w.find('[data-records-state="error"]').text()).toContain("offline");
    expect(w.find("[data-records-retry]").exists()).toBe(true);
    expect(w.text()).not.toContain("暂无整理记录");
    w.unmount();
  });
});

describe("MaintenanceRecords 向上报告真实状态（父页头计数，不重复请求）", () => {
  it("挂载后报告 ok + 真实 total，且只读一次列表", async () => {
    const w = mountPanel();
    await flushPromises();
    expect(mocks.listBatches).toHaveBeenCalledTimes(1);
    expect(lastState(w)).toMatchObject({ status: "ok", total: 1, truncated: false, error: null });
    w.unmount();
  });

  it("初次读取失败：status=error、total=null、error 是真实原因", async () => {
    mocks.listBatches.mockRejectedValueOnce(new Error("offline"));
    const w = mountPanel();
    await flushPromises();
    expect(lastState(w)).toMatchObject({
      status: "error",
      total: null,
      error: expect.stringContaining("offline"),
    });
    w.unmount();
  });

  it("刷新失败保留上次真实 total 并标记 error", async () => {
    const w = mountPanel();
    await flushPromises();
    mocks.listBatches.mockRejectedValueOnce(new Error("offline"));
    await w.find(".mr-refresh").trigger("click");
    await flushPromises();
    expect(lastState(w)).toMatchObject({
      status: "error",
      total: 1,
      error: expect.stringContaining("offline"),
    });
    w.unmount();
  });

  it("后端不可用：status=unavailable，total 不用 0 冒充", async () => {
    mocks.listBatches.mockResolvedValueOnce({
      batches: [],
      total: 0,
      truncated: false,
      available: false,
      warnings: [],
    });
    const w = mountPanel();
    await flushPromises();
    expect(lastState(w)).toMatchObject({ status: "unavailable", total: null });
    w.unmount();
  });
});

describe("MaintenanceRecords 恢复确认的回执", () => {
  it("取消恢复：不发恢复请求，并明确本次没有执行写入", async () => {
    const w = mountPanel();
    await openBatch(w);
    await w.find(".mr-preview-batch").trigger("click");
    await flushPromises();
    await w.find(".restore-dialog__cancel").trigger("click");
    await flushPromises();
    expect(mocks.restore).not.toHaveBeenCalled();
    expect(w.find("[data-records-notice]").text()).toContain("没有执行任何写入");
    w.unmount();
  });

  it("确认成功：弹窗关闭并给出真实结果回执", async () => {
    const w = mountPanel();
    await openBatch(w);
    await w.find(".mr-preview-batch").trigger("click");
    await flushPromises();
    await w.find(".restore-dialog__confirm").trigger("click");
    await flushPromises();
    expect(w.find(".restore-dialog").exists()).toBe(false);
    expect(w.find("[data-restore-result]").text()).toContain("恢复已完成");
    w.unmount();
  });
});

describe("MaintenanceRecords 列表现场与层级返回", () => {
  it("详情返回列表保留滚动位置", async () => {
    const w = mountPanel();
    await flushPromises();
    const root = w.find('[data-scroll="records-list"]').element as HTMLElement;
    root.scrollTop = 120;
    await w.find('[data-record-id="mb_1"]').trigger("click");
    await flushPromises();
    await w.find("[data-records-back]").trigger("click");
    await flushPromises();
    await nextTick();
    expect(detailVisible(w)).toBe(false);
    expect(root.scrollTop).toBe(120);
    w.unmount();
  });

  it("刷新失败时保留上次真实列表并说明不是本次结果", async () => {
    const w = mountPanel();
    await flushPromises();
    mocks.listBatches.mockRejectedValueOnce(new Error("offline"));
    await w.find(".mr-refresh").trigger("click");
    await flushPromises();
    expect(w.find('[data-record-id="mb_1"]').exists()).toBe(true);
    expect(w.text()).toContain("下面仍是上次成功读取的整理记录");
    w.unmount();
  });

  it("escapeLayer：详情先回列表，列表层交给父级", async () => {
    const w = mountPanel();
    await openBatch(w);
    const vm = w.vm as unknown as { escapeLayer: () => boolean };
    expect(vm.escapeLayer()).toBe(true);
    await flushPromises();
    await nextTick();
    expect(detailVisible(w)).toBe(false);
    expect(vm.escapeLayer()).toBe(false);
    w.unmount();
  });
});
