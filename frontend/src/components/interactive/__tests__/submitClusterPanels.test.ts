/**
 * 第三轮返修 2：提交区删除「详情」与三个旧面板，只保留提交进度 / 失败与重试。
 *
 * 断言的是用户看得见的行为：
 * - 详情入口、范围摘要、对象清单、三个旧面板全部消失；
 * - 提交按钮在原位显示真实进度（提交中 / 已提交处理中 / 正在确认 / 暂时无法确认 / 重试）；
 * - 连续第三次同因失败才附失败码；审批与冲突处理仍可达。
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

describe("提交按钮原位反馈", () => {
  it("请求已发出、等待受理：正在提交…", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "submitting";
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("正在提交…");
    expect(wrapper.get('[data-im="submit"]').attributes("disabled")).toBeDefined();
  });

  it("已确认受理、等待回复：已提交，处理中…", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "succeeded";
    store.understandingStatus = "accepted";
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("已提交，处理中…");
    expect(wrapper.get('[data-im="submit-status"]').text()).toContain("已提交，处理中");
  });

  it("暂缺回执、正在查证：正在确认提交…", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "unknown";
    store.acceptanceLookupPending = true;
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("正在确认提交…");
  });

  it("查证仍未知：暂时无法确认是否提交（仍沿用同请求身份）", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "unknown";
    store.submitResultUnknown = true;
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("暂时无法确认是否提交");
    expect(wrapper.find('[data-im="submit-unknown"]').exists()).toBe(true);
    expect(wrapper.find('[data-im="submit-unknown-verify"]').exists()).toBe(true);
  });

  it("已确认失败：简短原因 + 原位「重试」，点击重新调用 store.submit()", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "failed";
    store.submitError = "服务端明确拒绝了这次提交";
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("重试");
    expect(wrapper.get('[data-im="submit-failure-reason"]').text()).toContain("明确拒绝");
    const submit = vi.spyOn(store, "submit").mockResolvedValue(null);
    await wrapper.get('[data-im="submit"]').trigger("click");
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it("连续第三次同因失败才附失败码；前两次不显示", async () => {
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
    const wrapper = mount(SubmitCluster, { global: { plugins: [pinia] } });
    mounted.push(wrapper);
    await flushPromises();
    expect(wrapper.find('[data-im="submit-failure-code"]').exists()).toBe(false);

    await store.submit();
    await flushPromises();
    expect(store.submitFailureCode).toBe("same_reason");
    expect(wrapper.get('[data-im="submit-failure-code"]').text()).toContain("same_reason");
    expect(wrapper.get('[data-im="submit"]').text()).toBe("重试");
  });

  it("正常状态下不出现说明区（不凭空多一行）", async () => {
    const { wrapper } = await mountCluster();
    expect(wrapper.find('[data-im="submit-notes"]').exists()).toBe(false);
  });
});
