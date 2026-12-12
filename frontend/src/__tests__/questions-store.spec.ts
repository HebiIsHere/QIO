/**
 * 统一提问 store（契约 §8）的定向验收：
 * - 草稿按组/题保留；收起后事件重放 / 刷新不得自动重开；
 * - 门禁原因唯一、可发送判断与它同源；
 * - 双击只发一次、400 逐题错误、续作失败 saved+重试、不回答恢复；
 * - 请求标识稳定（失败重试复用、换组才换新）。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useQuestionsStore, QUESTIONS_BLOCK_REASON } from "../stores/questions";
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

function group(over: Partial<QuestionGroupView> = {}): QuestionGroupView {
  return {
    questionGroupId: "qgrp_1",
    turnId: "turn_1",
    topicId: "topic_1",
    mode: "normal",
    delivery: "chat",
    boardId: "",
    submissionId: "",
    intro: "还差两个信息",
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
    createdAt: "2026-12-12T00:00:00Z",
    updatedAt: "2026-12-12T00:00:00Z",
    answeredAt: "",
    declinedAt: "",
    ...over,
  };
}

function answeredGroup(over: Partial<QuestionGroupView> = {}): QuestionGroupView {
  return group({
    state: "answered",
    answers: [
      { questionId: "q1", text: "QIO" },
      { questionId: "q2", optionIds: ["o2"] },
    ],
    canRetryContinuation: true,
    ...over,
  });
}

function apiError(status: number, detail: Record<string, unknown>): Error {
  const error = new Error(String(detail.message ?? detail.error ?? "请求失败")) as Error & {
    status: number;
    body: unknown;
  };
  error.status = status;
  error.body = { detail };
  return error;
}

function emptyPending(revision = 2) {
  return { ok: true, pending: null, retryable: null, revision };
}

function startedContinuation() {
  return { ok: true, state: "started", turnId: "turn_2", code: "", reason: "", retryable: false };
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

describe("待答门禁与自动打开", () => {
  it("waiting 组让 sendBlockedReason 生效；收起后事件刷新不自动重开，新组才允许", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    expect(store.sendBlockedReason).toBe(QUESTIONS_BLOCK_REASON);
    expect(store.canSend).toBe(false);
    expect(store.hasWaiting).toBe(true);

    // 未展开时不可见；open 后可见
    expect(store.visible).toBe(false);
    store.open();
    expect(store.visible).toBe(true);

    // 稍后回答 / × / Esc 都走 collapse：只改前端，草稿与服务端都不动
    store.collapse();
    expect(store.visible).toBe(false);
    expect(store.collapsed).toBe(true);
    expect(store.dismissedGroupId).toBe("qgrp_1");
    expect(store.sendBlockedReason).toBe(QUESTIONS_BLOCK_REASON);

    // 事件重放 / 刷新读到同一组：保持收起
    await store.refresh();
    expect(store.visible).toBe(false);
    expect(store.autoOpen("conversation")).toBe(false);

    // 新的一组：允许自动打开（页面来源一致时）
    mocks.fetchPendingQuestions.mockResolvedValue({
      ok: true,
      pending: group({ questionGroupId: "qgrp_2" }),
      retryable: null,
      revision: 2,
    });
    await store.refresh();
    expect(store.autoOpen("conversation")).toBe(true);
    expect(store.visible).toBe(true);
  });

  it("自动打开只看组来源与当前页面：互动组不在对话页打开", async () => {
    mocks.fetchPendingQuestions.mockResolvedValue({
      ok: true,
      pending: group({ questionGroupId: "qgrp_i", mode: "interactive", boardId: "board_1" }),
      retryable: null,
      revision: 3,
    });
    const store = useQuestionsStore();
    await store.refresh();
    expect(store.autoOpen("conversation")).toBe(false);
    expect(store.visible).toBe(false);
    expect(store.autoOpen("interactive")).toBe(true);
    expect(store.visible).toBe(true);
  });

  it("refresh 失败不伪造空：保留上一次状态并暴露 lastError", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    mocks.fetchPendingQuestions.mockRejectedValueOnce(new Error("网络断开"));
    await store.refresh();
    expect(store.pending?.questionGroupId).toBe("qgrp_1");
    expect(store.canSend).toBe(false);
    expect(store.lastError).toContain("暂时读不到待回答的问题");
    expect(store.lastError).toContain("网络断开");
  });

  it("入口登记：同一时刻只有一个区域拿到「回答问题」入口", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.claimEntry("composer", 10);
    store.claimEntry("submit-cluster", 20);
    expect(store.answersEntryVisibleFor("composer")).toBe(false);
    expect(store.answersEntryVisibleFor("submit-cluster")).toBe(true);
    store.releaseEntry("submit-cluster");
    expect(store.answersEntryVisibleFor("composer")).toBe(true);
  });
});

describe("草稿与提交", () => {
  it("草稿按题保留：收起 + 刷新后仍在，答案按题型组装", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.open();
    // 冻结签名（三参）+ 旧两参兼容：两种写法写进同一个按题草稿
    store.setDraft("qgrp_1", "q1", "QIO");
    store.setDraft("q2", "o2");
    store.collapse();
    await store.refresh();

    expect(store.draftsFor("qgrp_1")).toEqual({ q1: "QIO", q2: "o2" });
    expect(store.visible).toBe(false);

    let resolveSubmit: (value: unknown) => void = () => {};
    mocks.submitQuestionAnswers.mockReturnValue(
      new Promise((resolve) => {
        resolveSubmit = resolve;
      }),
    );
    const first = store.submit();
    const second = store.submit();
    expect(mocks.submitQuestionAnswers).toHaveBeenCalledTimes(1);
    const [groupId, requestId, answers] = mocks.submitQuestionAnswers.mock.calls[0] as [
      string,
      string,
      { questionId: string; text?: string; optionIds?: string[] }[],
    ];
    expect(groupId).toBe("qgrp_1");
    expect(requestId).toBeTruthy();
    expect(answers).toEqual([
      { questionId: "q1", text: "QIO" },
      { questionId: "q2", optionIds: ["o2"] },
    ]);
    // 服务端权威状态：这组已经 answered，没有新的待答组
    mocks.fetchPendingQuestions.mockResolvedValue(emptyPending());
    resolveSubmit({
      ok: true,
      questionGroupId: "qgrp_1",
      state: "answered",
      replayed: false,
      continuation: startedContinuation(),
      group: answeredGroup(),
    });
    await first;
    await second;
    // 答案已保存（契约 §8 的 saved 事实）；弹窗收起、门禁解除。
    expect(store.submitState).toBe("saved");
    // 选中项清空、弹窗收起、门禁解除
    expect(store.draftsFor("qgrp_1")).toEqual({});
    expect(store.visible).toBe(false);
    expect(store.canSend).toBe(true);
  });

  it("双击 / 失败重试复用同一个 requestId；400 按题落错误并保留输入", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.open();
    store.setDraft("q1", "  ");
    mocks.submitQuestionAnswers.mockRejectedValueOnce(
      apiError(400, {
        error: "answer_invalid",
        message: "有答案没有通过校验",
        errors: [
          { questionId: "q1", code: "answer_empty", message: "第 1 题需要填写" },
          { questionId: "q2", code: "answer_missing", message: "第 2 题需要选择一个选项" },
        ],
      }),
    );
    const first = await store.submit();
    expect(first).toBe(false);
    expect(store.submitState).toBe("failed");
    expect(store.errors).toEqual({
      q1: "第 1 题需要填写",
      q2: "第 2 题需要选择一个选项",
    });
    expect(store.lastError).toContain("没有通过校验");
    expect(store.draftsFor("qgrp_1").q1).toBe("  ");
    expect(store.visible).toBe(true);

    mocks.submitQuestionAnswers.mockResolvedValueOnce({
      ok: true,
      questionGroupId: "qgrp_1",
      state: "answered",
      replayed: false,
      continuation: startedContinuation(),
      group: answeredGroup(),
    });
    mocks.fetchPendingQuestions.mockResolvedValue(emptyPending());
    await store.submit();
    const calls = mocks.submitQuestionAnswers.mock.calls;
    expect(calls.length).toBe(2);
    expect(calls[0][1]).toBe(calls[1][1]);
  });

  it("答案已保存但续作失败：saved + 保留答案 + 重试（同一 requestId 幂等）", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.setDraft("q1", "QIO");
    mocks.submitQuestionAnswers.mockResolvedValueOnce({
      ok: true,
      questionGroupId: "qgrp_1",
      state: "answered",
      replayed: false,
      continuation: {
        ok: false,
        state: "failed",
        turnId: "",
        code: "model_unavailable",
        reason: "模型不可用",
        retryable: true,
      },
      group: answeredGroup(),
    });
    await store.submit();
    expect(store.submitState).toBe("saved");
    expect(store.pending).toBeNull();
    expect(store.sendBlockedReason).toBeNull();
    expect(store.retryable?.questionGroupId).toBe("qgrp_1");
    expect(store.expanded).toBe(true);
    expect(store.visible).toBe(true);
    expect(store.lastError).toContain("模型不可用");

    // 重试两次都失败：同一个续作 requestId（服务端按它幂等）
    mocks.retryQuestionContinuation
      .mockRejectedValueOnce(new Error("网络没有响应"))
      .mockRejectedValueOnce(new Error("网络没有响应"));
    await store.retryContinuation();
    await store.retryContinuation();
    const retryCalls = mocks.retryQuestionContinuation.mock.calls;
    expect(retryCalls.length).toBe(2);
    expect(retryCalls[0][1]).toBe(retryCalls[1][1]);
    expect(store.submitState).toBe("saved");

    mocks.retryQuestionContinuation.mockResolvedValueOnce({
      ok: true,
      continuation: startedContinuation(),
    });
    mocks.fetchPendingQuestions.mockResolvedValue(emptyPending());
    await store.retryContinuation();
    expect(store.submitState).toBe("idle");
    expect(store.retryable).toBeNull();
    expect(store.visible).toBe(false);
  });

  it("不回答：服务端 declined 后门禁解除、草稿清空、刷新权威状态", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.open();
    store.setDraft("q1", "QIO");
    mocks.declineQuestionGroup.mockResolvedValueOnce({
      ok: true,
      state: "declined",
      replayed: false,
      group: group({ state: "declined" }),
    });
    mocks.fetchPendingQuestions.mockResolvedValue(emptyPending());
    const ok = await store.decline();
    expect(ok).toBe(true);
    const [groupId, requestId] = mocks.declineQuestionGroup.mock.calls[0] as [string, string];
    expect(groupId).toBe("qgrp_1");
    expect(requestId).toBeTruthy();
    expect(store.pending).toBeNull();
    expect(store.canSend).toBe(true);
    expect(store.draftsFor("qgrp_1")).toEqual({});
    expect(store.visible).toBe(false);
    expect(store.submitState).toBe("idle");
  });

  it("不回答失败：保留弹窗与草稿，给出可读原因", async () => {
    const store = useQuestionsStore();
    await store.refresh();
    store.setDraft("q1", "QIO");
    mocks.declineQuestionGroup.mockRejectedValueOnce(new Error("网络断开"));
    const ok = await store.decline();
    expect(ok).toBe(false);
    expect(store.submitState).toBe("failed");
    expect(store.visible).toBe(true);
    expect(store.draftsFor("qgrp_1").q1).toBe("QIO");
    expect(store.lastError).toContain("没有提交「不回答」");
  });
});
