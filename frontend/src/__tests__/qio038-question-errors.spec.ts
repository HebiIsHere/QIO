/**
 * #13 回归：空答提交暴露接口错误原文（接口路径 / 400 / JSON）。
 *
 * 真实故障：打开含单选 + 填空的提问弹窗，留空提交 —— 题下有提示，顶部同时显示
 * `/api/questions/... -> 400: {"detail":{...}}`。这里从产品入口锁住三件事：
 * 1. 空答只出现可理解的补填提示，逐题绑定，不出现接口原文；
 * 2. 网络故障与「问题已过期」给出不同提示；
 * 3. 首个错误能被定位（滚动 + 聚焦），已填答案保留。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { useQuestionsStore } from "../stores/questions";
import AskUserModal from "../components/questions/AskUserModal.vue";
import type { QuestionGroupView } from "../services/questions";

const mocks = vi.hoisted(() => ({
  fetchPendingQuestions: vi.fn(),
  submitQuestionAnswers: vi.fn(),
  declineQuestionGroup: vi.fn(),
  retryQuestionContinuation: vi.fn(),
}));

vi.mock("../services/questions", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../services/questions")>();
  return { ...actual, ...mocks };
});

function apiError(status: number, path: string, body: unknown): Error {
  const text = body === undefined ? "<html>bad gateway</html>" : JSON.stringify(body);
  const error = new Error(`${path} -> ${status}: ${text.slice(0, 200)}`) as Error & {
    status: number;
    path: string;
    body?: unknown;
  };
  error.status = status;
  error.path = path;
  if (body !== undefined) error.body = body;
  return error;
}

function group(over: Partial<QuestionGroupView> = {}): QuestionGroupView {
  return {
    questionGroupId: "qgrp_1",
    turnId: "turn_1",
    topicId: "topic_1",
    mode: "normal",
    delivery: "chat",
    boardId: "",
    submissionId: "",
    intro: "还差一点信息",
    questions: [
      { questionId: "q1", kind: "text", prompt: "项目叫什么", placeholder: "例如 QIO" },
      {
        questionId: "q2",
        kind: "choice",
        prompt: "节奏",
        options: [
          { optionId: "o1", label: "快" },
          { optionId: "o2", label: "慢" },
        ],
      },
    ],
    answers: [],
    state: "waiting",
    continuation: { state: "none", turnId: "", code: "", reason: "" },
    canRetryContinuation: false,
    createdAt: "2026-12-13T00:00:00Z",
    updatedAt: "2026-12-13T00:00:00Z",
    answeredAt: "",
    declinedAt: "",
    ...over,
  };
}

const ANSWER_INVALID = {
  detail: {
    error: "answer_invalid",
    errors: [
      { questionId: "q1", code: "answer_empty", message: "请填写这道题" },
      { questionId: "q2", code: "option_required", message: "请选择一个选项" },
    ],
    reason: "答案不合法：请按题目补齐后再提交。",
  },
};

function assertNoProtocolText(text: string | null): void {
  const value = String(text ?? "");
  expect(value).not.toContain("/api/");
  expect(value).not.toContain("->");
  expect(value).not.toContain('"detail"');
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  mocks.fetchPendingQuestions.mockResolvedValue({
    ok: true,
    pending: group(),
    retryable: null,
    revision: 1,
  });
});

describe("#13 空答提交", () => {
  it("只出现可理解的补填提示：逐题绑定、组级受控、无接口原文、保留已填答案", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.open();
    // 只填了一题：失败后必须保留这条输入。
    store.setDraft("qgrp_1", "q1", "QIO");
    const tokenBefore = store.errorFocusToken;
    mocks.submitQuestionAnswers.mockRejectedValueOnce(
      apiError(400, "/api/questions/qgrp_1/answers", ANSWER_INVALID),
    );

    const ok = await store.submit();
    expect(ok).toBe(false);
    expect(store.submitState).toBe("failed");
    // 逐题：按 questionId 落到题下，文案是用户能读的。
    expect(store.errors).toEqual({
      q1: "请填写这道题",
      q2: "请选择一个选项",
    });
    // 组级：使用服务端面向用户的 reason，不是接口原文。
    expect(store.lastError).toBe("答案不合法：请按题目补齐后再提交。");
    assertNoProtocolText(store.lastError);
    // 已填答案保留。
    expect(store.draftsFor("qgrp_1")).toEqual({ q1: "QIO" });
    // 失败只定位一次（弹窗据此滚动 + 聚焦第一条错误）。
    expect(store.firstErrorQuestionId).toBe("q1");
    expect(store.errorFocusToken).toBe(tokenBefore + 1);
    // 补齐后可以再次提交（同一组、同一个幂等 requestId）。
    mocks.submitQuestionAnswers.mockResolvedValueOnce({
      ok: true,
      questionGroupId: "qgrp_1",
      state: "answered",
      replayed: false,
      continuation: { ok: true, state: "started", turnId: "turn_2", code: "", reason: "", retryable: false },
      group: group({ state: "answered" }),
    });
    mocks.fetchPendingQuestions.mockResolvedValue({ ok: true, pending: null, retryable: null, revision: 2 });
    store.setDraft("qgrp_1", "q2", "o2");
    await store.submit();
    const calls = mocks.submitQuestionAnswers.mock.calls;
    expect(calls.length).toBe(2);
    expect(calls[0][1]).toBe(calls[1][1]);
  });

  it("触不到题目的协议错误不伪造题目：只给组级可读提示", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.open();
    mocks.submitQuestionAnswers.mockRejectedValueOnce(
      apiError(400, "/api/questions/qgrp_1/answers", {
        detail: {
          error: "answer_invalid",
          errors: [{ questionId: "q_unknown", code: "answer_empty", message: "请填写这道题" }],
          reason: "答案不合法：请按题目补齐后再提交。",
        },
      }),
    );
    await store.submit();
    expect(store.errors).toEqual({});
    // 对不上题的协议错误不伪造一道题，只把可读结论放到组级提示里。
    expect(store.lastError).toContain("答案不合法：请按题目补齐后再提交。");
    expect(store.lastError).toContain("对不上题目");
    expect(store.lastError).not.toContain("q_unknown");
    expect(store.errorFocusToken).toBe(0);
    assertNoProtocolText(store.lastError);
  });

  it("网络故障与问题已过期是两种不同提示，且都不是接口原文", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.open();
    mocks.submitQuestionAnswers.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    await store.submit();
    const networkText = String(store.lastError ?? "");
    expect(networkText).toContain("网络没有响应");
    assertNoProtocolText(networkText);

    store.open();
    mocks.submitQuestionAnswers.mockRejectedValueOnce(
      apiError(404, "/api/questions/qgrp_1/answers", {
        detail: { error: "question_not_found", reason: "找不到这组问题" },
      }),
    );
    mocks.fetchPendingQuestions.mockResolvedValue({ ok: true, pending: null, retryable: null, revision: 2 });
    await store.submit();
    const expiredText = String(store.lastError ?? "");
    expect(expiredText).toContain("已经不存在");
    expect(expiredText).not.toBe(networkText);
    assertNoProtocolText(expiredText);
  });
});

describe("#13 首个错误可被定位", () => {
  let wrapper: VueWrapper | null = null;
  afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
    document.body.innerHTML = "";
  });

  it("提交失败后滚动并聚焦第一条有错误的题", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useQuestionsStore();
    store.pending = group();
    store.open();
    const scrolled: Element[] = [];
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function scrollIntoView(this: Element) {
      scrolled.push(this);
    } as typeof Element.prototype.scrollIntoView;
    try {
      mocks.submitQuestionAnswers.mockRejectedValueOnce(
        apiError(400, "/api/questions/qgrp_1/answers", ANSWER_INVALID),
      );
      wrapper = mount(AskUserModal, {
        global: { plugins: [pinia] },
        attachTo: document.body,
      });
      await nextTick();
      await nextTick();
      (document.querySelector('[data-test="ask-user-submit"]') as HTMLButtonElement).click();
      for (let i = 0; i < 8; i += 1) await nextTick();

      const row = document.querySelector('[data-test="ask-user-row-q1"]') as HTMLElement;
      expect(row).not.toBeNull();
      expect(scrolled).toContain(row);
      const active = document.activeElement as HTMLElement | null;
      expect(active?.tagName).toBe("TEXTAREA");
      expect(row.contains(active)).toBe(true);
      // 顶部提示同样可读（没有接口原文）。
      const banner = document.querySelector('[data-test="ask-user-error"]');
      expect(banner?.textContent?.trim()).toBe("答案不合法：请按题目补齐后再提交。");
      assertNoProtocolText(banner?.textContent ?? "");
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });
});