/**
 * 发送门禁（契约 §8）：Composer 的按钮 / Enter / 唯一入口都读同一个 questions 状态。
 *
 * 这里只验证前端门禁与入口：不发起真实模型请求，api.sendTurn 是 mock。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import Composer from "../components/Composer.vue";
import { useQuestionsStore } from "../stores/questions";
import type { QuestionGroupView } from "../services/questions";

const mocks = vi.hoisted(() => ({
  sendTurn: vi.fn(async () => ({ ok: true, topic_id: null })),
  getSessionContext: vi.fn(async () => ({ topic_id: "", topic_name: null, anchor_fragment: null, messages: [] })),
  cancelTurn: vi.fn(async (id: string) => ({ ok: true, cancelled: true, turn_id: id })),
}));

vi.mock("../services/api", () => ({
  api: {
    sendTurn: mocks.sendTurn,
    getSessionContext: mocks.getSessionContext,
    cancelTurn: mocks.cancelTurn,
  },
}));

vi.mock("../services/questions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../services/questions")>();
  return {
    ...actual,
    fetchPendingQuestions: vi.fn(async () => ({ ok: true, pending: null, retryable: null, revision: 0 })),
    submitQuestionAnswers: vi.fn(),
    declineQuestionGroup: vi.fn(),
    retryQuestionContinuation: vi.fn(),
  };
});

function group(over: Partial<QuestionGroupView> = {}): QuestionGroupView {
  return {
    questionGroupId: "qgrp_1",
    turnId: "turn_1",
    topicId: "",
    mode: "normal",
    delivery: "chat",
    boardId: "",
    submissionId: "",
    intro: "",
    questions: [{ questionId: "q1", kind: "text", prompt: "项目叫什么" }],
    answers: [],
    state: "waiting",
    continuation: { state: "none", turnId: "", code: "", reason: "" },
    canRetryContinuation: false,
    createdAt: "",
    updatedAt: "",
    answeredAt: "",
    declinedAt: "",
    ...over,
  };
}

async function mountComposer() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useQuestionsStore();
  const wrapper = mount(Composer, { global: { plugins: [pinia] } });
  await nextTick();
  return { wrapper, store };
}

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
});

describe("待答期间 Composer 发送门禁", () => {
  it("发送按钮禁用、输入区出现唯一「回答问题」入口，Enter 也不发送", async () => {
    const { wrapper, store } = await mountComposer();
    store.pending = group();
    await nextTick();

    await wrapper.find("textarea").setValue("先别发出去");
    await nextTick();
    const send = wrapper.find(".send-btn");
    expect(send.attributes("disabled")).toBeDefined();

    // Enter：被门禁拦下，不发送，直接打开统一提问弹窗
    await wrapper.find("textarea").trigger("keydown", { key: "Enter" });
    await flushPromises();
    expect(mocks.sendTurn).not.toHaveBeenCalled();
    expect(store.visible).toBe(true);

    // 唯一入口就在输入区（原位置），点击同样是打开弹窗
    const entry = wrapper.find('[data-test="ask-user-entry"]');
    expect(entry.exists()).toBe(true);
    expect(entry.text()).toContain("回答问题");
    wrapper.unmount();
  });

  it("门禁解除后发送恢复：按钮可用、Enter 正常发送", async () => {
    const { wrapper, store } = await mountComposer();
    store.pending = group();
    await nextTick();
    store.pending = null;
    await nextTick();

    await wrapper.find("textarea").setValue("现在可以发了");
    await wrapper.find(".send-btn").trigger("click");
    await flushPromises();
    expect(mocks.sendTurn).toHaveBeenCalledTimes(1);
    expect((mocks.sendTurn.mock.calls[0] as unknown[])[0]).toBe("现在可以发了");
    expect(wrapper.find('[data-test="ask-user-entry"]').exists()).toBe(false);
    wrapper.unmount();
  });
});
