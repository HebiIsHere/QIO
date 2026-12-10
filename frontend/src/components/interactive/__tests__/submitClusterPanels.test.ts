/**
 * 第三轮返修 2：提交区删除「详情」与三个旧面板，只保留提交进度 / 失败与重试。
 *
 * 2026-12-09 界面改版（现状）：提交区只剩 .actions 里一个按钮 + 冲突弹窗；
 * 按钮文案只有 提交中… / 处理中… / 重试 / 提交给 QIO，失败原因与未知查证说明
 * 走板面上方提示区（InteractiveView 的 submit-notice）。本文件按现状验收：
 * - 详情入口、范围摘要、对象清单、三个旧面板、状态行 / 失败区 / 失败码全部消失；
 * - 按钮在原位显示真实进度，失败 / 结果未知时按钮变成「重试」并走 store.submit()；
 * - 连续第三次同因失败才产生失败码（数据层仍保留，界面不再直接展示）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import SubmitCluster from "../SubmitCluster.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import * as board from "../../../interactive/board";

vi.mock("../../../services/interactive", () => ({
  fetchBoardState: vi.fn(async () => ({
    boardId: "board_t",
    seq: 1,
    updatedAt: "2026-12-06T00:00:00.000Z",
    cards: [],
    groups: [],
    links: [],
    selection: [],
  })),
  saveBoardState: vi.fn(async (_id: string, state: unknown) => ({
    ok: true,
    seq: 1,
    savedAt: "2026-12-06T00:00:00.000Z",
    state,
  })),
  saveDrafts: vi.fn(),
  submitBoard: vi.fn(),
  fetchAcceptance: vi.fn(),
  fetchVisibleRange: vi.fn(async () => ({ visibleRange: null })),
  fetchIntents: vi.fn(async () => ({ intents: [], conflicts: [], batchAvailable: false })),
  fetchIntentViews: vi.fn(async () => ({ intents: [], source: "service" })),
  fetchExecutions: vi.fn(async () => ({ executions: [] })),
  fetchUnderstanding: vi.fn(async () => ({ understandings: [] })),
}));

const mounted: VueWrapper[] = [];

function freshStore() {
  const store = useInteractiveStore();
  store.board = board.emptyState("board_t");
  store.saveStatus = "saved";
  return store;
}

async function mountCluster(): Promise<{ wrapper: VueWrapper; store: ReturnType<typeof useInteractiveStore> }> {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = freshStore();
  const wrapper = mount(SubmitCluster, { global: { plugins: [pinia] } });
  mounted.push(wrapper);
  await flushPromises();
  return { wrapper, store };
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

afterEach(() => {
  while (mounted.length) mounted.pop()?.unmount();
  document.body.innerHTML = "";
});

describe("旧入口与专用面板全部删除", () => {
  it("没有详情 / 范围摘要 / 对象清单 / 三个旧面板入口", async () => {
    const { wrapper } = await mountCluster();
    for (const hook of [
      "submit-details",
      "submit-details-box",
      "submit-details-head",
      "submit-history",
      "submit-history-toggle",
      "understanding-history-toggle",
      "submit-process-panel",
      "submit-result-panel",
      "submit-panels",
      "submit-send-list",
      "submit-send-item",
      "submit-stats",
      "submit-range-chip",
      "visible-range",
      "submit-pending",
      "submit-delivery",
      "submit-uptodate",
    ]) {
      expect(wrapper.find('[data-im="' + hook + '"]').exists(), hook + " 应该已删除").toBe(false);
    }
    expect(wrapper.get('[data-im="submit"]').text()).toBe("提交给 QIO");
  });
});

describe("提交按钮原位反馈（2026-12-09 三态）", () => {
  it("请求已发出、等待受理：提交中…", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "submitting";
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("提交中…");
    expect(wrapper.get('[data-im="submit"]').attributes("disabled")).toBeDefined();
  });

  it("已确认受理、等待回复：处理中…", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "succeeded";
    store.understandingStatus = "accepted";
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("处理中…");
  });

  it("暂缺回执、正在查证：也停在提交中…", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "unknown";
    store.acceptanceLookupPending = true;
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("提交中…");
  });

  it("查证仍未知：按钮变「重试」，并经 aria-label 说明沿用同一次提交", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "unknown";
    store.submitResultUnknown = true;
    await flushPromises();
    const submit = wrapper.get('[data-im="submit"]');
    expect(submit.text()).toBe("重试");
    expect(submit.attributes("aria-label")).toContain("暂时无法确认是否提交");
    expect(submit.attributes("aria-label")).toContain("沿用同一个请求身份");
  });

  it("已确认失败：原位「重试」，点击重新调用 store.submit()", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "failed";
    store.submitError = "服务端明确拒绝了这次提交";
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("重试");
    expect(wrapper.get('[data-im="submit"]').attributes("aria-label")).toContain("重试这次提交");
    const submit = vi.spyOn(store, "submit").mockResolvedValue(null);
    await wrapper.get('[data-im="submit"]').trigger("click");
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it("连续第三次同因失败才产生失败码；前两次没有", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = freshStore();
    const api = await import("../../../services/interactive");
    vi.mocked(api.fetchBoardState).mockResolvedValue({
      board: { id: "board_t", title: "t" },
      state: store.board!,
      seq: 1,
      baseline: null,
      submissions: [],
      drafts: { drafts: {}, updatedAt: "2026-12-06T00:00:00.000Z" },
    } as never);
    store.boardId = "board_t";
    await store.load();
    await flushPromises();
    vi.mocked(api.submitBoard).mockRejectedValue(
      Object.assign(new Error("明确拒绝"), { status: 400, payload: { error: "same_reason" } }),
    );

    await store.submit();
    await store.submit();
    expect(store.submitFailureCount).toBe(2);
    expect(store.submitFailureCode).toBeNull();

    await store.submit();
    await flushPromises();
    expect(store.submitFailureCount).toBe(3);
    expect(store.submitFailureCode).toBe("same_reason");
    const wrapper = mount(SubmitCluster, { global: { plugins: [pinia] } });
    mounted.push(wrapper);
    await flushPromises();
    // 失败码不再铺在提交区，失败的全部结论都归到「重试」按钮
    expect(wrapper.find('[data-im="submit-failure-code"]').exists()).toBe(false);
    expect(wrapper.get('[data-im="submit"]').text()).toBe("重试");
  });

  it("正常状态下不出现说明区（不凭空多一行）", async () => {
    const { wrapper } = await mountCluster();
    expect(wrapper.find('[data-im="submit-notes"]').exists()).toBe(false);
  });
});
