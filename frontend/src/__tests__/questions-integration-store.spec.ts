/**
 * D · 统一提问前端 store 的跨层验收（契约 §8、§10 验收 2/4）。
 *
 * 只按冻结的 store 名称 / 字段 / 动作断言用户可见行为：
 * - waiting 是实例级全局门禁：收起、刷新重读、重连都不解除；只有「不回答」或提交成功解除。
 * - 收起（稍后回答 / × / Esc 的共同动作）只改前端，草稿保留，事件重放不自动重开。
 * - 答复请求失败保留弹窗与输入；答案已保存但续作失败给「重试」且不重发答案。
 * - 双击提交不产生两套答案（同 requestId 幂等由后端兜底，前端不得换身份）。
 *
 * fetch 一律假闸门，不联网；store 用真实的 services/api 请求路径。
 */
import { beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useQuestionsStore } from "../stores/questions";
import { installFakeFetch, okResponse, statusResponse, type FakeFetchGate } from "./sr-e-helpers";

const GID = "qgrp_demo_1";

let gate: FakeFetchGate;

function waitingGroup(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    questionGroupId: GID,
    turnId: "turn_1",
    topicId: "topic_1",
    mode: "normal",
    delivery: "chat",
    boardId: "",
    submissionId: "",
    intro: "回答后我继续",
    questions: [
      { questionId: "q1", kind: "text", prompt: "先做什么？" },
      { questionId: "q2", kind: "text", prompt: "做到什么程度？" },
    ],
    answers: [],
    state: "waiting",
    continuation: { state: "none", turnId: "", code: "", reason: "" },
    canRetryContinuation: false,
    createdAt: "t0",
    updatedAt: "t0",
    answeredAt: "",
    declinedAt: "",
    ...overrides,
  };
}

function pendingBody(pending: unknown, retryable: unknown = null): Record<string, unknown> {
  return { ok: true, pending, retryable, revision: 1 };
}

/** 每个用例默认的 GET /api/questions/pending 回应。 */
function servePending(group: unknown, retryable: unknown = null): void {
  gate.respond((url, init) => {
    if (url.includes("/api/questions/pending") && init.method === "GET") {
      return okResponse(pendingBody(group, retryable));
    }
    return undefined;
  });
}

function draftSnapshot(store: ReturnType<typeof useQuestionsStore>): string {
  return JSON.stringify(store.drafts ?? {});
}

/**
 * 写一条草稿。
 *
 * 契约只冻结了动作名 `setDraft()`，没有冻结参数顺序；这里优先用最自然的
 * (groupId, questionId, text)，若实现是另一套顺序，则退回到 (questionId, text)，
 * 最后用「草稿里确实出现了这段文字」作为唯一判据 —— 断言仍然只依赖用户可见事实。
 */
function seedDraft(
  store: ReturnType<typeof useQuestionsStore>,
  groupId: string,
  questionId: string,
  text: string,
): void {
  (store.setDraft as (...args: unknown[]) => void)(groupId, questionId, text);
  if (!draftSnapshot(store).includes(text)) {
    (store.setDraft as (...args: unknown[]) => void)(questionId, text);
  }
  expect(draftSnapshot(store)).toContain(text);
}

function answersCalls() {
  return gate.calls.filter(
    (call) => call.method === "POST" && call.url.includes("/answers"),
  );
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  gate = installFakeFetch();
});

describe("统一提问 store · 门禁与收起", () => {
  it("waiting 组拦住发送；收起只收起；事件重放刷新不自动重开、草稿仍在", async () => {
    const store = useQuestionsStore();
    servePending(waitingGroup());

    await store.refresh();
    expect(store.pending?.questionGroupId).toBe(GID);
    expect(store.sendBlockedReason).toBeTruthy();
    expect(store.canSend).toBe(false);

    store.open();
    expect(store.expanded).toBe(true);
    seedDraft(store, GID, "q1", "先写测试");
    const draftsBefore = draftSnapshot(store);

    // 「稍后回答」/ × / Esc 的共同动作。
    store.collapse();
    expect(store.expanded).toBe(false);
    expect(store.collapsed).toBe(true);
    expect(store.dismissedGroupId).toBe(GID);
    expect(draftSnapshot(store)).toBe(draftsBefore);
    // 收起不是解除：发送仍然被拦。
    expect(store.sendBlockedReason).toBeTruthy();
    expect(store.canSend).toBe(false);

    // 事件重放 / 页面重读：不得自动弹开，也不得丢掉收起标记。
    await store.refresh();
    expect(store.pending?.questionGroupId).toBe(GID);
    expect(store.expanded).toBe(false);
    expect(store.dismissedGroupId).toBe(GID);
    expect(draftSnapshot(store)).toBe(draftsBefore);
    expect(store.sendBlockedReason).toBeTruthy();

    // 唯一入口能重新打开，草稿原样还在。
    store.open();
    expect(store.expanded).toBe(true);
    expect(store.collapsed).toBe(false);
    expect(draftSnapshot(store)).toBe(draftsBefore);
  });

  it("「不回答」后恢复发送；pending 为空时不再拦", async () => {
    const store = useQuestionsStore();
    gate.respond((url, init) => {
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(waitingGroup()));
      }
      if (url.includes("/decline") && init.method === "POST") {
        return okResponse({
          ok: true,
          state: "declined",
          replayed: false,
          group: waitingGroup({ state: "declined", declinedAt: "t1" }),
        });
      }
      return undefined;
    });

    await store.refresh();
    expect(store.sendBlockedReason).toBeTruthy();

    await store.decline();
    // 拒答之后服务端不再有 pending。
    servePending(null);
    await store.refresh();
    expect(store.pending).toBeNull();
    expect(store.sendBlockedReason).toBeFalsy();
    expect(store.canSend).toBe(true);
  });

  it("重连（新 pinia、重新 refresh）后门禁仍然生效", async () => {
    const first = useQuestionsStore();
    servePending(waitingGroup());
    await first.refresh();
    expect(first.sendBlockedReason).toBeTruthy();

    setActivePinia(createPinia());
    const second = useQuestionsStore();
    await second.refresh();
    expect(second.pending?.questionGroupId).toBe(GID);
    expect(second.sendBlockedReason).toBeTruthy();
    expect(second.canSend).toBe(false);
  });
});

describe("统一提问 store · 提交与幂等", () => {
  it("双击提交只保存一套答案：所有答复请求共用同一个 requestId", async () => {
    const store = useQuestionsStore();
    servePending(waitingGroup());
    await store.refresh();
    seedDraft(store, GID, "q1", "先写跨层测试");
    seedDraft(store, GID, "q2", "覆盖幂等与故障");

    let answerCalls = 0;
    gate.respond((url, init) => {
      if (url.includes("/answers") && init.method === "POST") {
        answerCalls += 1;
        return okResponse({
          ok: true,
          questionGroupId: GID,
          state: "answered",
          replayed: answerCalls > 1,
          continuation: {
            ok: true,
            state: "started",
            turnId: "turn_cont_1",
            code: "",
            reason: "",
            retryable: false,
          },
          group: waitingGroup({
            state: "answered",
            answeredAt: "t1",
            answers: [
              { questionId: "q1", text: "先写跨层测试" },
              { questionId: "q2", text: "覆盖幂等与故障" },
            ],
          }),
        });
      }
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(null));
      }
      return undefined;
    });

    const first = store.submit();
    const second = store.submit();
    await Promise.allSettled([first, second]);
    await store.refresh();

    const calls = answersCalls();
    expect(calls.length).toBeGreaterThanOrEqual(1);
    expect(calls.length).toBeLessThanOrEqual(2);
    const requestIds = new Set(calls.map((call) => String((call.body as Record<string, unknown>)?.requestId ?? "")));
    expect(requestIds.size).toBe(1);
    const requestId = [...requestIds][0];
    expect(requestId).toBeTruthy();
    expect(store.pending).toBeNull();
    expect(store.sendBlockedReason).toBeFalsy();

    // 请求体形状：camelCase，按题给答案。
    const body = calls[0].body as { answers?: Array<Record<string, unknown>> };
    const answers = body.answers ?? [];
    expect(new Set(answers.map((item) => item.questionId))).toEqual(new Set(["q1", "q2"]));
    for (const answer of answers) {
      expect(typeof answer.text).toBe("string");
      expect(String(answer.text)).toContain(answer.questionId === "q1" ? "跨层测试" : "幂等与故障");
    }
  });

  it("答复失败保留弹窗与草稿、显示错误、可重试；成功后才清空等待", async () => {
    const store = useQuestionsStore();
    servePending(waitingGroup());
    await store.refresh();
    store.open();
    seedDraft(store, GID, "q1", "失败也不该丢");
    seedDraft(store, GID, "q2", "重试要用同一份输入");
    const draftsBefore = draftSnapshot(store);

    gate.respond((url, init) => {
      if (url.includes("/answers") && init.method === "POST") {
        return statusResponse(500, { detail: "backend exploded" });
      }
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(waitingGroup()));
      }
      return undefined;
    });

    await store.submit();
    expect(store.submitState).toBe("failed");
    expect(store.expanded).toBe(true);
    expect(JSON.stringify(store.errors ?? {})).not.toBe("{}");
    expect(draftSnapshot(store)).toBe(draftsBefore);
    expect(store.pending?.questionGroupId).toBe(GID);
    expect(store.sendBlockedReason).toBeTruthy();

    // 重试：同一份输入、同一个待答组，成功后服务端不再有 pending。
    gate.respond((url, init) => {
      if (url.includes("/answers") && init.method === "POST") {
        return okResponse({
          ok: true,
          questionGroupId: GID,
          state: "answered",
          replayed: false,
          continuation: { ok: true, state: "started", turnId: "turn_cont_1", code: "", reason: "", retryable: false },
          group: waitingGroup({
            state: "answered",
            answers: [
              { questionId: "q1", text: "失败也不该丢" },
              { questionId: "q2", text: "重试要用同一份输入" },
            ],
          }),
        });
      }
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(null));
      }
      return undefined;
    });
    await store.submit();
    await store.refresh();
    expect(store.submitState).toBe("saved");
    expect(store.pending).toBeNull();
    expect(store.sendBlockedReason).toBeFalsy();
  });

  it("服务端逐题校验错误直接呈现（可纠正），不吞成通用失败", async () => {
    const store = useQuestionsStore();
    servePending(waitingGroup());
    await store.refresh();
    seedDraft(store, GID, "q1", "");
    seedDraft(store, GID, "q2", "只答了一题");

    gate.respond((url, init) => {
      if (url.includes("/answers") && init.method === "POST") {
        return statusResponse(400, {
          detail: {
            error: "answer_invalid",
            errors: [
              { questionId: "q1", code: "answer_empty", message: "请填写这道题" },
            ],
          },
        });
      }
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(waitingGroup()));
      }
      return undefined;
    });

    await store.submit();
    expect(store.submitState).toBe("failed");
    const errorsText = JSON.stringify(store.errors ?? {});
    expect(errorsText).toContain("q1");
    expect(errorsText).toMatch(/answer_empty|请填写这道题/);
    expect(store.pending?.questionGroupId).toBe(GID);
  });
});

describe("统一提问 store · 答案已保存但续作失败", () => {
  it("保留答案与重试入口；重试只调 continuation，不重发答案", async () => {
    const store = useQuestionsStore();
    servePending(waitingGroup());
    await store.refresh();
    seedDraft(store, GID, "q1", "答案甲");
    seedDraft(store, GID, "q2", "答案乙");

    const answered = waitingGroup({
      state: "answered",
      answers: [
        { questionId: "q1", text: "答案甲" },
        { questionId: "q2", text: "答案乙" },
      ],
      continuation: { state: "failed", turnId: "", code: "continuation_failed", reason: "启动失败", retryable: true },
      canRetryContinuation: true,
    });

    gate.respond((url, init) => {
      if (url.includes("/answers") && init.method === "POST") {
        return okResponse({
          ok: true,
          questionGroupId: GID,
          state: "answered",
          replayed: false,
          continuation: { ok: false, state: "failed", turnId: "", code: "continuation_failed", reason: "启动失败", retryable: true },
          group: answered,
        });
      }
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(null, answered));
      }
      return undefined;
    });

    await store.submit();
    await store.refresh();
    // 已保存的答案不再阻塞发送。
    expect(store.sendBlockedReason).toBeFalsy();
    expect(store.canSend).toBe(true);
    expect(store.retryable?.questionGroupId).toBe(GID);

    let continuationCalls = 0;
    gate.respond((url, init) => {
      if (url.includes("/continuation") && init.method === "POST") {
        continuationCalls += 1;
        return okResponse({
          ok: true,
          state: "answered",
          replayed: false,
          continuation: { ok: true, state: "started", turnId: "turn_cont_2", code: "", reason: "", retryable: false },
          group: waitingGroup({ state: "answered", answers: answered.answers as unknown[] }),
        });
      }
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(null, null));
      }
      return undefined;
    });

    await store.retryContinuation();
    expect(continuationCalls).toBe(1);
    const continuationBody = gate.calls.find(
      (call) => call.method === "POST" && call.url.includes("/continuation"),
    )?.body as Record<string, unknown> | undefined;
    expect(String(continuationBody?.requestId ?? "")).toBeTruthy();

    await store.refresh();
    expect(store.retryable).toBeNull();
    expect(answersCalls().length).toBe(1); // 重试没有重新提交答案
  });
});