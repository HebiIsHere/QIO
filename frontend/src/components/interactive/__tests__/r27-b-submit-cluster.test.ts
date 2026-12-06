/**
 * R27-B · PDF 02 互动提交区（第三轮返修后）。
 *
 * 旧「范围 / 改动 / 交付 / 详情面板」验收已随入口删除；这里只验证仍然存在的用户可见行为：
 * - 提交按钮是唯一进度与重试位置；
 * - 失败 / 未知 / 刷新失败 / 影响预判被挡各有原位入口，且调用的是既有 store 动作；
 * - 待审批仍在提交区可达；提交范围与对象清单不再出现在提交区。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import SubmitCluster from "../SubmitCluster.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { useSessionStore } from "../../../stores/session";
import { addCard, emptyState } from "../../../interactive/board";
import type { BoardState, Intent } from "../../../interactive/types";

const mounted: VueWrapper[] = [];

/** 受理成功回执（真实 turnId = 本轮会话事实的归属依据）。 */
function acceptedSubmission(turnId: string) {
  return {
    status: "succeeded",
    submission: { id: "s1", seq: 2, status: "succeeded", createdAt: "2026-12-06T00:00:00.000Z" },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: { cards: [], groups: [], links: [], selection: [], empty: false },
    expressions: [],
    baseline: { updated: true, previousSeq: 1, seq: 2 },
    delivery: { delivered: true, reason: "", detail: "", status: "accepted", turnId },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: false },
    checkedCleared: [],
  } as never;
}

function assistantMessage(id: string, turnId: string, content: string) {
  return {
    id,
    role: "assistant",
    content,
    turnId,
    createdAt: "2026-12-06T00:00:00.000Z",
    contentType: "text",
  } as never;
}

async function mountCluster() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useInteractiveStore();
  store.board = addCard(emptyState("board_t"), {
    kind: "text",
    content: "要提交的文字",
    checked: true,
    participation: "included",
  }) as BoardState;
  store.saveStatus = "saved";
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

describe("提交按钮：唯一进度与重试位置", () => {
  it("可以提交时只说「提交给 QIO」；没有旧详情 / 范围入口", async () => {
    const { wrapper } = await mountCluster();
    const submit = wrapper.get('[data-im="submit"]');
    expect(submit.text()).toBe("提交给 QIO");
    expect(wrapper.find('[data-im="submit-details"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="visible-range"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="submit-send-list"]').exists()).toBe(false);
  });

  it("等回执：按钮与状态行都说「正在提交…」", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "submitting";
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("正在提交…");
    expect(wrapper.get('[data-im="submit-status"]').text()).toContain("正在提交");
  });

  it("已受理等待回复：同一 turnId 还没有回复时停在「已提交，处理中…」", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "succeeded";
    store.understandingStatus = "understanding";
    store.lastSubmission = acceptedSubmission("turn_wait");
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("已提交，处理中…");
    expect(wrapper.get('[data-im="submit-status"]').text()).toContain("已提交，处理中");
  });

  it("首段回复已显示：同一 turnId 的会话事实结束等待回复状态，不再说「已提交，处理中…」", async () => {
    const { wrapper, store } = await mountCluster();
    const session = useSessionStore();
    store.submitStatus = "succeeded";
    store.understandingStatus = "understanding";
    store.lastSubmission = acceptedSubmission("turn_reply");
    session.messages = [assistantMessage("m1", "turn_reply", "第一段可见回复")];
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("已收到回复");
    expect(wrapper.get('[data-im="submit-status"]').text()).toBe("本次提交：已收到回复");
    expect(wrapper.text()).not.toContain("已提交，处理中");
  });

  it("别的轮次的回复不算本轮已回复", async () => {
    const { wrapper, store } = await mountCluster();
    const session = useSessionStore();
    store.submitStatus = "succeeded";
    store.lastSubmission = acceptedSubmission("turn_reply");
    session.messages = [assistantMessage("m2", "turn_other", "别的轮次的回复")];
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("已提交，处理中…");
  });

  it("首段回复不是整轮完成：真实结束事件到达后才算结束", async () => {
    const { wrapper, store } = await mountCluster();
    const session = useSessionStore();
    store.submitStatus = "succeeded";
    store.lastSubmission = acceptedSubmission("turn_reply");
    session.messages = [assistantMessage("m1", "turn_reply", "第一段可见回复")];
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("已收到回复");

    session.turnFacts = {
      turn_reply: { turnId: "turn_reply", status: "completed", endedAt: "2026-12-06T00:00:02.000Z" },
    } as never;
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("提交给 QIO");
    expect(wrapper.get('[data-im="submit-status"]').text()).toBe("本次提交：已提交");
  });

  it("空提交：显示没有可提交的改动，不再说「已提交」", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "empty";
    await flushPromises();
    expect(wrapper.get('[data-im="submit-status"]').text()).toBe("本次提交：没有可提交的改动");
    expect(wrapper.text()).not.toContain("本次提交：已提交");
  });

  it("受理已回复 / 结束：按钮恢复为「提交给 QIO」", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "succeeded";
    store.understandingStatus = "understood";
    await flushPromises();
    expect(wrapper.get('[data-im="submit"]').text()).toBe("提交给 QIO");
  });

  it("结果未知时保留查证入口；查证调用既有 confirmAcceptanceAfterUnclear", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "unknown";
    store.submitResultUnknown = true;
    await flushPromises();
    const verify = vi.spyOn(store, "confirmAcceptanceAfterUnclear").mockResolvedValue(null as never);
    await wrapper.get('[data-im="submit-unknown-verify"]').trigger("click");
    await flushPromises();
    expect(verify).toHaveBeenCalledTimes(1);
  });

  it("提交成功但刷新失败：只提供重试读取，不重复提交", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "succeeded";
    store.submitRefreshState = "error";
    store.submitRefreshError = "读取失败";
    await flushPromises();
    const retry = vi.spyOn(store, "retrySubmitRefresh").mockResolvedValue({ ok: true });
    await wrapper.get('[data-im="submit-refresh-retry"]').trigger("click");
    await flushPromises();
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it("影响预判被挡：原位重试只重新预判并保存", async () => {
    const { wrapper, store } = await mountCluster();
    store.impactCheckError = "影响预判没有完成";
    await flushPromises();
    const save = vi.spyOn(store, "saveNow").mockResolvedValue(undefined);
    await wrapper.get('[data-im="submit-recheck"]').trigger("click");
    await flushPromises();
    expect(save).toHaveBeenCalled();
  });
});

describe("待审批仍在提交区可达（共用逻辑不随面板删除）", () => {
  it("渲染待审批条目与批准 / 拒绝 / 定位入口", async () => {
    const { wrapper, store } = await mountCluster();
    const intent = {
      id: "i1",
      title: "整理成一篇摘要",
      status: "pending",
      preview: null,
      demo: false,
      understandingId: "u1",
    } as unknown as Intent;
    store.understandingStatus = "understood";
    store.understanding = { id: "u1", status: "understood", summary: "", materials: [] } as never;
    store.intents = [intent] as never;
    await flushPromises();
    expect(wrapper.find('[data-im="submit-approval-item"]').exists()).toBe(true);
    expect(wrapper.find('[data-im="submit-approve"]').exists()).toBe(true);
    expect(wrapper.find('[data-im="submit-reject"]').exists()).toBe(true);
    expect(wrapper.find('[data-im="submit-locate"]').exists()).toBe(true);
  });
});

describe("源码约束：旧入口与转发已清理", () => {
  it("BoardToolbar 不再有 board-more-details / 详情转发；SubmitCluster 不再有旧面板", () => {
    const toolbar = readFileSync(
      resolve(process.cwd(), "src/components/interactive/BoardToolbar.vue"),
      "utf8",
    );
    expect(toolbar).not.toContain("board-more-details");
    expect(toolbar).not.toContain("toggleDetails");
    expect(toolbar).not.toContain("closeSubmitDetails");
    expect(toolbar).not.toContain("panel-open");

    const submit = readFileSync(
      resolve(process.cwd(), "src/components/interactive/SubmitCluster.vue"),
      "utf8",
    );
    expect(submit).not.toContain("submit-history");
    expect(submit).not.toContain("submit-details");
    expect(submit).not.toContain("submit-process-panel");
    expect(submit).not.toContain("submit-send-list");
  });

  it("InteractiveView 不再显示重复理解状态 / 刷新理解状态", () => {
    const view = readFileSync(resolve(process.cwd(), "src/views/InteractiveView.vue"), "utf8");
    expect(view).not.toContain('data-im="understanding-status"');
    expect(view).not.toContain('data-im="understanding-refresh"');
    expect(view).not.toContain("onSubmitPanelOpen");
  });
});
