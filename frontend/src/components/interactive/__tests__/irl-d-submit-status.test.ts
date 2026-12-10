/**
 * IRL-D · 提交入口只显示**最新事实**（任务书 §5.1 — §5.5）。
 *
 * 本次的已知缺陷点：`submitNote` / `understandingNote` 与理解状态的组合 ——
 * 受理时写下的「正在理解」在理解已经有结论（理解完成 / 本次无需任务）之后
 * 仍然与当前状态并列显示，于是界面上同时出现两个互相矛盾的阶段。
 *
 * 2026-12-09 界面改版：提交区的说明区 / 状态行 / 待审批区 / 理解状态整块删除，
 * 提交区只剩按钮三态 + 冲突弹窗（失败等信息走板面上方提示区）。因此：
 * - 旧「状态行 / 待审批条目 / 定位 / 批量入口 / 执行事实 / 受理说明」的用例随界面删除；
 * - 仍成立的保证继续守：旧阶段说明不占当前区、旧提交的理解过程不再出现。
 *
 * 服务层全部 mock。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import SubmitCluster from "../SubmitCluster.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import type { Understanding } from "../../../interactive/types";

vi.mock("../../../services/interactive", () => ({
  fetchBoardState: vi.fn(async () => ({ pending: { expressions: [] } })),
  fetchVisibleRange: vi.fn(async () => ({ visibleRange: null })),
  fetchIntents: vi.fn(async () => ({ intents: [], conflicts: [], batchAvailable: false, recovery: { paused: [] } })),
  saveBoardState: vi.fn(async () => ({ ok: true, seq: 1, savedAt: "t" })),
  submitBoard: vi.fn(),
  fetchUnderstanding: vi.fn(async () => ({ understanding: null, understandings: [] })),
  fetchExecutions: vi.fn(async () => ({ executions: [] })),
}));

const NOW = "2026-10-13T00:00:00.000Z";
const mounted: VueWrapper[] = [];

function freshStore() {
  const store = useInteractiveStore();
  store.board = {
    boardId: "board_t",
    seq: 1,
    updatedAt: NOW,
    cards: [],
    groups: [],
    links: [],
    selection: [],
  };
  store.saveStatus = "saved";
  return store;
}

function understandingFixture(over: Partial<Understanding> = {}): Understanding {
  return {
    id: "u1",
    boardId: "board_t",
    submissionId: "s1",
    requestId: "req-1",
    status: "understanding",
    stage: "",
    kind: null,
    steps: [],
    materials: [],
    summary: "",
    clarification: null,
    validation: { ok: true, reasons: [] },
    error: null,
    attempt: 1,
    adapter: "fake",
    intentIds: [],
    memory: [],
    createdAt: NOW,
    updatedAt: NOW,
    ...over,
  };
}

function mountCluster(): VueWrapper {
  const wrapper = mount(SubmitCluster);
  mounted.push(wrapper);
  return wrapper;
}

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
});

afterEach(() => {
  while (mounted.length) mounted.pop()?.unmount();
  document.body.innerHTML = "";
  vi.clearAllMocks();
});

describe("当前只有最新一条事实（§5.2 / §5.3）", () => {
  it("本次无需开展任务时，不再并列显示旧阶段的「正在理解」", async () => {
    const store = freshStore();
    store.submitStatus = "succeeded";
    store.understanding = understandingFixture({ status: "no_action", kind: "no_action" });
    store.understandingStatus = "no_action";
    // 受理那一刻写下的说明（写的是「正在理解」）—— 理解已经有结论，它只是历史
    store.submitNote =
      "已受理：QIO 已经可靠收下这次提交，正在理解。受理不等于理解完成，也不等于批准执行。";
    const w = mountCluster();

    // 第三轮：旧「上次提交结果」入口已删除；已定局结论不再占主栏，当前只留提交事实
    expect(w.find('[data-im="submit-history-toggle"]').exists()).toBe(false);
    expect(
      w.find('[data-im="understanding"]').exists(),
      "已定局、无需行动的理解结论不再占主栏说明区",
    ).toBe(false);
    expect(w.get('[data-im="submit-cluster"]').text()).not.toContain("正在理解");
    // 2026-12-09：说明区整块删除后，「旧阶段说明不占当前区」由整块消失构成；
    // 旧受理说明的 DOM（submit-acceptance-note）已不存在。
    expect(w.find('[data-im="submit-acceptance-note"]').exists()).toBe(false);

    // 2026-10-14：用户要求详情里只留「本次有效改动」，过程历史不再渲染；
    // 「旧阶段不与当前状态并列」这条保证仍然成立（上面已断言）
    expect(w.find('[data-im="understanding-history"]').exists()).toBe(false);
  });

  it("理解完成之后，旧的「自动查询已停止」不再是当前说明", async () => {
    const store = freshStore();
    store.submitStatus = "succeeded";
    store.understanding = understandingFixture({ status: "understood", kind: "intent" });
    store.understandingStatus = "understood";
    store.understandingNote = "自动查询已停止：结果还没有回来，可以点「刷新理解状态」继续查询。";
    const w = mountCluster();

    expect(w.find('[data-im="understanding"]').exists()).toBe(false);
    expect(w.get('[data-im="submit-cluster"]').text()).not.toContain("自动查询已停止");
    expect(w.find('[data-im="understanding-note"]').exists()).toBe(false);
    // 2026-10-14：过程历史已删除（用户要求），这里只核对当前说明不含旧阶段
    expect(w.find('[data-im="understanding-history"]').exists()).toBe(false);
  });

  /* 2026-12-09：以下原用例随界面删除（提交区不再有状态行 / 受理说明 / 待审批 / 定位 /
     批量入口 / 执行事实）：仍在等结果时的「同一阶段说明」、受理说明行、
     待审批主动展开（批准 / 拒绝 / 定位 / 批量）、审批后的执行事实摘要。
     这些入口的替代位置（任务中心 / 页面提示区）不在提交区，另由对应文件验收。 */

  it("旧提交的理解过程不出现在当前状态里（2026-10-14：历史区已按用户要求删除）", async () => {
    const store = freshStore();
    store.submitStatus = "succeeded";
    store.understanding = understandingFixture({ status: "understood", kind: "intent" });
    store.understandingStatus = "understood";
    store.understandings = [
      store.understanding,
      understandingFixture({ id: "u0", submissionId: "s0", status: "no_action", summary: "上一次提交没有任务" }),
    ];
    const w = mountCluster();
    expect(w.find('[data-im="understanding"]').exists()).toBe(false);
    expect(w.get('[data-im="submit-cluster"]').text()).not.toContain("上一次提交");
    // 历史区与「查看过程」入口都已删除，旧提交的理解过程不再出现在界面上
    expect(w.find('[data-im="understanding-history"]').exists()).toBe(false);
    // 「查看过程」入口仍在（它打开的是「上次提交过程」面板），但不再有历史区
  });
});
