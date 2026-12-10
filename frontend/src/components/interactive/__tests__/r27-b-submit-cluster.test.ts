/**
 * R27-B · PDF 02 互动提交区（2026-12-09 改版后）。
 *
 * 旧「范围 / 改动 / 交付 / 详情面板」验收已随入口删除；这里只验证仍然存在的用户可见行为：
 * - 提交按钮是唯一进度与重试位置（三态：提交中… / 处理中… / 重试 / 提交给 QIO）；
 * - 「已收到回复 / 重试沿用同一请求身份 / 失败重试」等状态由按钮 aria-label 承载；
 * - 提交成功但刷新失败的重试入口已随提交区删除，改由页面 SaveFailureBanner 承接
 *   （本文件按新入口验收：只重试读取，不重复提交）；
 * - 待审批、影响预判重试等提交区旧入口已删除，替代入口不在提交区（另见报告）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import SubmitCluster from "../SubmitCluster.vue";
import SaveFailureBanner from "../v2/SaveFailureBanner.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { useSessionStore } from "../../../stores/session";
import { addCard, emptyState } from "../../../interactive/board";
import type { BoardState } from "../../../interactive/types";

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

async function mountCluster(attach = false) {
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
  const wrapper = mount(SubmitCluster, {
    attachTo: attach ? document.body : undefined,
    global: { plugins: [pinia] },
  });
  mounted.push(wrapper);
  await flushPromises();
  return { wrapper, store };
}

function submitText(wrapper: VueWrapper): string {
  return wrapper.get('[data-im="submit"]').text();
}

function submitAria(wrapper: VueWrapper): string {
  return wrapper.get('[data-im="submit"]').attributes("aria-label") ?? "";
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

afterEach(() => {
  while (mounted.length) mounted.pop()?.unmount();
  document.body.innerHTML = "";
  vi.useRealTimers();
});

describe("提交按钮：唯一进度与重试位置", () => {
  it("可以提交时只说「提交给 QIO」；没有旧详情 / 范围入口", async () => {
    const { wrapper } = await mountCluster();
    expect(submitText(wrapper)).toBe("提交给 QIO");
    expect(wrapper.find('[data-im="submit-details"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="visible-range"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="submit-send-list"]').exists()).toBe(false);
  });

  it("等回执：按钮说「提交中…」且禁用", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "submitting";
    await flushPromises();
    expect(submitText(wrapper)).toBe("提交中…");
    expect(wrapper.get('[data-im="submit"]').attributes("disabled")).toBeDefined();
  });

  it("已受理等待回复：同一 turnId 还没有回复时停在「处理中…」", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "succeeded";
    store.understandingStatus = "understanding";
    store.lastSubmission = acceptedSubmission("turn_wait");
    await flushPromises();
    expect(submitText(wrapper)).toBe("处理中…");
    expect(submitAria(wrapper)).toBe("已提交，处理中…");
  });

  it("首段回复已显示：同一 turnId 的会话事实结束等待回复状态", async () => {
    const { wrapper, store } = await mountCluster();
    const session = useSessionStore();
    store.submitStatus = "succeeded";
    store.understandingStatus = "understanding";
    store.lastSubmission = acceptedSubmission("turn_reply");
    session.messages = [assistantMessage("m1", "turn_reply", "第一段可见回复")];
    await flushPromises();
    // 2026-12-09：成功态按钮回到正常文案（不再常驻「已收到回复」）；差异由 aria-label 承载
    expect(submitText(wrapper)).toBe("提交给 QIO");
    expect(submitAria(wrapper)).toContain("已收到回复");
    expect(wrapper.text()).not.toContain("已提交，处理中");
  });

  it("别的轮次的回复不算本轮已回复", async () => {
    const { wrapper, store } = await mountCluster();
    const session = useSessionStore();
    store.submitStatus = "succeeded";
    store.lastSubmission = acceptedSubmission("turn_reply");
    session.messages = [assistantMessage("m2", "turn_other", "别的轮次的回复")];
    await flushPromises();
    expect(submitText(wrapper)).toBe("处理中…");
  });

  it("首段回复不是整轮完成：真实结束事件到达后才算结束", async () => {
    const { wrapper, store } = await mountCluster();
    const session = useSessionStore();
    store.submitStatus = "succeeded";
    store.lastSubmission = acceptedSubmission("turn_reply");
    session.messages = [assistantMessage("m1", "turn_reply", "第一段可见回复")];
    await flushPromises();
    expect(submitAria(wrapper)).toContain("已收到回复");

    session.turnFacts = {
      turn_reply: { turnId: "turn_reply", status: "completed", endedAt: "2026-12-06T00:00:02.000Z" },
    } as never;
    await flushPromises();
    // 结束事件到达：按钮回到「提交给 QIO」，aria 也不再声称「已收到回复」
    expect(submitText(wrapper)).toBe("提交给 QIO");
    expect(submitAria(wrapper)).not.toContain("已收到回复");
  });

  it("受理已回复 / 结束：按钮恢复为「提交给 QIO」", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "succeeded";
    store.understandingStatus = "understood";
    await flushPromises();
    expect(submitText(wrapper)).toBe("提交给 QIO");
  });

  it("结果未知时按钮是「重试」：沿用同一个请求身份继续提交 / 查证", async () => {
    const { wrapper, store } = await mountCluster();
    store.submitStatus = "unknown";
    store.submitResultUnknown = true;
    await flushPromises();
    expect(submitText(wrapper)).toBe("重试");
    expect(submitAria(wrapper)).toContain("暂时无法确认是否提交");
    expect(submitAria(wrapper)).toContain("沿用同一个请求身份");
    // 2026-12-09：独立的「查提交结果」入口已删除，点「重试」走 store.submit()
    // （同一身份的重放 / 查证在 store 内部完成）。
    const submit = vi.spyOn(store, "submit").mockResolvedValue(null);
    await wrapper.get('[data-im="submit"]').trigger("click");
    await flushPromises();
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it("提交成功但刷新失败：重试读取入口在页面 SaveFailureBanner（不重复提交）", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useInteractiveStore();
    store.submitStatus = "succeeded";
    store.submitRefreshState = "error";
    store.submitRefreshError = "读取失败";
    const banner = mount(SaveFailureBanner, { global: { plugins: [pinia] } });
    mounted.push(banner);
    await flushPromises();

    // 2026-12-09：提交区不再承载刷新失败的重试，改由页面横幅承接
    expect(banner.get('[data-im="p3c-save-failure"]').text()).toContain("读取失败");
    const retry = vi.spyOn(store, "retrySubmitRefresh").mockResolvedValue({ ok: true });
    const submit = vi.spyOn(store, "submit").mockResolvedValue(null);
    await banner.get('[data-im="p3c-save-failure-retry"]').trigger("click");
    await flushPromises();
    expect(retry).toHaveBeenCalledTimes(1);
    expect(submit, "刷新失败的重试绝不允许重复提交").not.toHaveBeenCalled();
  });

  it("提交区不再有影响预判的原位重试入口（已移到页面影响确认层）", async () => {
    const { wrapper, store } = await mountCluster();
    store.impactCheckError = "影响预判没有完成";
    await flushPromises();
    // 2026-12-09：submit-recheck 随说明区删除；预判失败的重试在 ImpactConfirmLayer
    //（impact-confirm-retry，已有 i2v2 / q46 用例覆盖），提交区只剩「提交给 QIO / 重试」。
    expect(wrapper.find('[data-im="submit-recheck"]').exists()).toBe(false);
    expect(["提交给 QIO", "重试"]).toContain(submitText(wrapper));
  });
});

describe("待审批已移出提交区（共用数据逻辑不随面板删除）", () => {
  it("提交区不再渲染待审批条目 / 批准 / 拒绝 / 定位入口", async () => {
    const { wrapper, store } = await mountCluster();
    const intent = {
      id: "i1",
      title: "整理成一篇摘要",
      status: "pending",
      preview: null,
      demo: false,
      understandingId: "u1",
    } as never;
    store.understandingStatus = "understood";
    store.understanding = { id: "u1", status: "understood", summary: "", materials: [] } as never;
    store.intents = [intent];
    await flushPromises();
    for (const hook of ["submit-approval-item", "submit-approve", "submit-reject", "submit-locate"]) {
      expect(wrapper.find('[data-im="' + hook + '"]').exists(), hook + " 应该已移出提交区").toBe(false);
    }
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
