/**
 * F03 行为回归（任务入口下线后仍保留的部分）。
 *
 * 历史背景：本文件原验「任务 / 批量入口必须接到新页面有效界面」——HUD「任务」入口打开
 * v2/TaskCenterPanel、提交区「打开批量审批」接到任务面板待确认分区、运行中任务可暂停 / 继续 / 取消。
 * 2026-12-08 用户定稿「事项收进输入框左上方、任务入口下线」：任务入口、TaskCenterPanel、
 * 提交区批量入口与任务控制入口都已从互动页移除，相关用例随入口一起删除（历史见 git）。
 *
 * 仍保留并生效的页面行为：
 * - 新链已有意图视图时，旧提交区不再叠同一对象的批准 / 拒绝按钮；
 * - 拒绝能力保留在新意图详情里（不是被删掉）。
 * 意图层批量确认由 acceptance-i2v2-page-tasks.test.ts 覆盖。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

const mocks = vi.hoisted(() => ({
  api: {
    fetchBoardState: vi.fn(),
    fetchVisibleRange: vi.fn(),
    fetchIntents: vi.fn(),
    fetchIntentViews: vi.fn(),
    fetchUnderstanding: vi.fn(),
    fetchExecutions: vi.fn(),
    fetchDrafts: vi.fn(),
    saveBoardState: vi.fn(),
    checkMaterialImpact: vi.fn(),
    submitBoard: vi.fn(),
    fetchAcceptance: vi.fn(),
    createIntents: vi.fn(),
    saveDrafts: vi.fn(),
    approveIntent: vi.fn(),
    rejectIntent: vi.fn(),
    batchDecide: vi.fn(),
    updateIntentPreview: vi.fn(),
    advanceIntent: vi.fn(),
    pauseIntent: vi.fn(),
    resumeIntent: vi.fn(),
    cancelIntent: vi.fn(),
    previewMaterialImpact: vi.fn(),
    retryUnderstanding: vi.fn(),
  },
}));
vi.mock("../../services/interactive", () => mocks.api);

import InteractiveView from "../InteractiveView.vue";
import { VIEW_STUBS, byIm, textOf } from "./i2v2-a-harness";

const STAMP = "2026-10-25T00:00:00.000Z";

function emptyPayload() {
  return {
    board: { id: "board_default", title: "互动板面", seq: 1 },
    seq: 1,
    state: { boardId: "board_default", seq: 1, cards: [], groups: [], links: [], updatedAt: STAMP },
    submissions: [],
    drafts: { drafts: {}, updatedAt: null, rev: 1, keyVersions: {} },
  };
}

function view(overrides: Record<string, unknown> = {}) {
  return {
    intent_id: "i1",
    board_id: "board_default",
    version: 1,
    status: "proposed",
    title: "整理材料",
    depends_on: [],
    conflicts_with: [],
    authorization_valid: true,
    created_at: STAMP,
    updated_at: STAMP,
    ...overrides,
  };
}

function legacyIntent(overrides: Record<string, unknown> = {}) {
  return {
    id: "i1",
    boardId: "board_default",
    title: "整理材料",
    status: "pending",
    version: 1,
    createdAt: STAMP,
    updatedAt: STAMP,
    ...overrides,
  };
}

function mountView() {
  const stubs: Record<string, unknown> = { ...VIEW_STUBS };
  delete stubs.BoardToolbar; // 挂真实工具栏（提交区仍在其中；旧批量入口已随改版删除）
  return mount(InteractiveView, { attachTo: document.body, global: { stubs: stubs as never } });
}

beforeEach(() => {
  // resetAllMocks：连 mockImplementationOnce 的排队一起清掉，避免上一个用例的
  // 未决 promise 被下一个用例的页面加载吃掉（跨用例串扰会让正确实现看起来像卡住）
  vi.resetAllMocks();
  setActivePinia(createPinia());
  document.body.innerHTML = "";
  Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
  localStorage.clear();
  const api = mocks.api;
  api.fetchBoardState.mockResolvedValue(emptyPayload());
  api.fetchVisibleRange.mockResolvedValue({ visibleRange: { cardIds: [], groupIds: [] } });
  api.fetchIntents.mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false, recovery: { paused: [] } });
  api.fetchIntentViews.mockResolvedValue({ available: true, source: "service", intents: [] });
  api.fetchUnderstanding.mockResolvedValue({ understandings: [] });
  api.fetchExecutions.mockResolvedValue({ executions: [] });
  api.fetchDrafts.mockResolvedValue({ drafts: {}, updatedAt: null, rev: 1, keyVersions: {} });
  api.saveDrafts.mockResolvedValue({ drafts: {}, updatedAt: null, rev: 1, keyVersions: {} });
  api.createIntents.mockResolvedValue({ created: [], demo: false });
  api.saveBoardState.mockResolvedValue({ ok: true, seq: 2, savedAt: STAMP, state: emptyPayload().state });
  api.checkMaterialImpact.mockResolvedValue({ ok: true, affected: [], impactConfirmationRequired: false });
});

describe("F03 审批承接：意图详情拒绝与旧提交区不叠加（任务入口已下线）", () => {
  it("新链已有意图视图时，旧提交区不再叠同一对象的批准 / 拒绝按钮", async () => {
    mocks.api.fetchIntentViews.mockResolvedValue({
      available: true,
      source: "service",
      intents: [view({ intent_id: "i1", status: "proposed", title: "整理材料" })],
    });
    mocks.api.fetchIntents.mockResolvedValue({
      intents: [legacyIntent({ id: "i1" })],
      conflicts: [],
      batchAvailable: false,
      recovery: { paused: [] },
    });
    const wrapper = mountView();
    await flushPromises();
    expect(byIm(wrapper, "virtual-intent").length).toBe(1);
    expect(byIm(wrapper, "submit-approvals").length, "同一意图不能同时有两套审批按钮").toBe(0);
    wrapper.unmount();
  });

  it("拒绝能力保留在新意图详情里（不是被删掉）", async () => {
    mocks.api.fetchIntentViews.mockResolvedValue({
      available: true,
      source: "legacy",
      intents: [view({ intent_id: "i1", status: "proposed", raw_legacy_status: "pending" })],
    });
    mocks.api.rejectIntent.mockResolvedValue({ ok: true, intent: { id: "i1", status: "rejected" } });
    const wrapper = mountView();
    await flushPromises();
    const card = byIm(wrapper, "virtual-intent")[0];
    card.element.dispatchEvent(new MouseEvent("pointerdown", { clientX: 10, clientY: 10, bubbles: true }));
    window.dispatchEvent(new MouseEvent("pointerup", { clientX: 10, clientY: 10, bubbles: true }));
    await flushPromises();
    const reject = byIm(wrapper, "intent-reject");
    expect(reject.length, "新意图详情必须保留拒绝能力").toBe(1);
    await reject[0].trigger("click");
    await flushPromises();
    expect(mocks.api.rejectIntent).toHaveBeenCalledWith("i1");
    expect(textOf(wrapper, "intent-layer-notice")).toContain("拒绝");
    wrapper.unmount();
  });
});
