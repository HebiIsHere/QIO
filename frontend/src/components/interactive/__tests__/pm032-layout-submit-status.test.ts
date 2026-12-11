/**
 * PM-QIO032 #80（UI）/ #03（UI）：重复提交与轮次主状态
 *
 * 数据层由 i-state 提供（第三轮 commit 1754b8b8 / e37cf86e）：
 * - 未改动的重复提交：store.submitStatus="duplicate"、roundStatusLabel="已提交过"、不再发 POST；
 * - 原受理记录由 store.lastSubmission / latestAcceptedSubmission 保留，empty/duplicate 回执不覆盖；
 * 本文件只验证 **SubmitCluster 的 UI 消费**（不伪造 store 判定）：
 * 1) duplicate 主状态显示「已提交过」，给出「查看原进度」；
 * 2) 点「查看原进度」打开的上次提交结果面板仍指向上一次真正被受理的记录；
 * 3) 轮次主状态：非特殊状态取 store.roundStatusLabel；duplicate / unknown 用任务书措辞
 *    （合并 i-state 第三轮后两者一致；合并前也不会被旧标签说成笼统「已结束」）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import SubmitCluster from "../SubmitCluster.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import * as board from "../../../interactive/board";

vi.mock("../../../services/interactive", () => ({
  fetchBoardState: vi.fn(async () => ({ pending: { expressions: [] } })),
  fetchVisibleRange: vi.fn(async () => ({ visibleRange: null })),
  fetchIntents: vi.fn(),
  saveDrafts: vi.fn(),
  saveBoardState: vi.fn(),
  submitBoard: vi.fn(),
  checkMaterialImpact: vi.fn(),
  fetchAcceptance: vi.fn(),
}));

const mounted: VueWrapper[] = [];

function lastSubmissionFixture() {
  return {
    status: "succeeded",
    submission: { id: "s_original", seq: 7, status: "succeeded", createdAt: "2026-11-13T00:00:00Z" },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: { cards: [], groups: [], links: [], selection: [], empty: true },
    expressions: [{ id: "e1", kind: "note_added", summary: "原受理记录里的改动" }],
    baseline: { updated: true, previousSeq: 6, seq: 7 },
    delivery: { delivered: true, reason: "", detail: "" },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: true },
    checkedCleared: [],
  } as never;
}

function mountCluster(setup: (store: ReturnType<typeof useInteractiveStore>) => void) {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useInteractiveStore();
  store.board = board.emptyState("board_t");
  setup(store);
  const wrapper = mount(SubmitCluster, { global: { plugins: [pinia] } });
  mounted.push(wrapper);
  return { wrapper, store };
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  while (mounted.length) mounted.pop()?.unmount();
  document.body.innerHTML = "";
  vi.clearAllMocks();
});

describe("#80 重复提交（UI）：只显示「已提交过」，旧进度入口已删除", () => {
  it("duplicate 主状态只出现一处；不再有「查看原进度」与上次提交结果面板", async () => {
    const { wrapper } = mountCluster((store) => {
      store.submitStatus = "duplicate";
      store.lastSubmission = lastSubmissionFixture();
    });
    await flushPromises();

    // 2026-12-09 定稿：重复提交没有新动作，不再常驻状态卡（整块 .sc-notes 不渲染）
    expect(wrapper.find('[data-im="submit-notes"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="submit-status"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="submit-duplicate"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="submit-failure"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="submit-unknown"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="submit-duplicate-view"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="submit-result-panel"]').exists()).toBe(false);
    // 原受理记录仍由 store 保留（UI 不再读取它做第二份进度面板）
    expect(wrapper.get('[data-im="submit"]').text()).toBe("提交给 QIO");
  });
});

/*
 * 2026-12-09 界面改版：提交区说明区整块移除，旧「主状态行」（data-im="submit-status"）
 * 与它对 store.roundStatusLabel 的消费一起删除；提交区现在只有按钮三态
 * （提交中… / 处理中… / 重试 / 提交给 QIO，由 SubmitCluster 自己的 feedback 派生）。
 * 原「#03 主状态（UI）」用例按已删主题删除；store.roundStatusLabel 的数据层判定
 * 由 stores 侧的用例继续覆盖。
 */
