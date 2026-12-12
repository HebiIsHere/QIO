/**
 * D · 互动板提交与统一提问门禁共用同一状态（契约 §8、§10 验收 2）。
 *
 * 断言用户可见行为：有待答问题时，互动板的「提交」被拦且不产生提交请求；
 * 「不回答」之后恢复；板面查看 / 草稿保存（服务端接口）不受影响由后端用例覆盖。
 *
 * 互动服务走模块替身（不联网）；提问服务走真实 services/api + 假 fetch。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useQuestionsStore } from "../stores/questions";
import { useInteractiveStore } from "../stores/interactive";
import * as api from "../services/interactive";
import { card, payload } from "../acceptance-state-recovery/support/harness";
import { installFakeFetch, okResponse, type FakeFetchGate } from "./sr-e-helpers";

vi.mock("../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  fetchVisibleRange: vi.fn(),
  previewMaterialImpact: vi.fn(),
  checkMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchIntents: vi.fn(),
}));

const GID = "qgrp_board_gate";

let gate: FakeFetchGate;

function waitingGroup(): Record<string, unknown> {
  return {
    questionGroupId: GID,
    turnId: "turn_1",
    topicId: "topic_1",
    mode: "interactive",
    delivery: "plan",
    boardId: "board_default",
    submissionId: "",
    intro: "",
    questions: [{ questionId: "q1", kind: "text", prompt: "这次想法面向谁？" }],
    answers: [],
    state: "waiting",
    continuation: { state: "none", turnId: "", code: "", reason: "" },
    canRetryContinuation: false,
    createdAt: "t0",
    updatedAt: "t0",
    answeredAt: "",
    declinedAt: "",
  };
}

function pendingBody(pending: unknown, retryable: unknown = null): Record<string, unknown> {
  return { ok: true, pending, retryable, revision: 2 };
}

function succeededResult(seq: number): unknown {
  return {
    status: "succeeded",
    submission: { id: "s1", seq, status: "succeeded", createdAt: "t" },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: { cards: [], groups: [], links: [], selection: [], empty: true },
    expressions: [],
    baseline: { updated: true, previousSeq: seq - 1, seq },
    delivery: { delivered: false, reason: "未接入", detail: "" },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: true },
    checkedCleared: [],
  };
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  gate = installFakeFetch();
  vi.clearAllMocks();
  vi.mocked(api.fetchBoardState).mockResolvedValue(payload(3, [card("c1", "正文")]) as never);
  vi.mocked(api.saveDrafts).mockResolvedValue({ drafts: {}, updatedAt: "t", rev: 1 } as never);
  vi.mocked(api.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
  vi.mocked(api.fetchIntents).mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false } as never);
  vi.mocked(api.previewMaterialImpact).mockResolvedValue({ affected: [] } as never);
  vi.mocked(api.checkMaterialImpact).mockResolvedValue({
    ok: true,
    affected: [],
    impactConfirmationRequired: false,
  } as never);
  vi.mocked(api.saveBoardState).mockImplementation(async (_boardId, putState) => {
    const put = putState as unknown as Record<string, unknown>;
    return { ok: true, seq: 4, savedAt: "t4", state: { ...put, seq: 4 } } as never;
  });
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("互动板提交 × 统一提问门禁", () => {
  it("有待答问题时提交被拦且不发提交请求；「不回答」后恢复", async () => {
    const questions = useQuestionsStore();
    gate.respond((url, init) => {
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(waitingGroup()));
      }
      return undefined;
    });
    await questions.refresh();
    expect(questions.pending?.questionGroupId).toBe(GID);

    const board = useInteractiveStore();
    await board.load();
    // 基线是 computed<string | null>：有待答问题时应给出可读原因。
    expect(board.submitBlockedReason).toBeTruthy();
    expect(typeof board.submitBlockedReason).toBe("string");

    const blocked = await board.submit();
    expect(blocked).toBeNull();
    expect(vi.mocked(api.submitBoard)).not.toHaveBeenCalled();

    // 「不回答」之后恢复：同一提交动作真正发出，且只发一次。
    gate.respond((url, init) => {
      if (url.includes("/decline") && init.method === "POST") {
        return okResponse({
          ok: true,
          state: "declined",
          replayed: false,
          group: waitingGroup(),
        });
      }
      if (url.includes("/api/questions/pending") && init.method === "GET") {
        return okResponse(pendingBody(null));
      }
      return undefined;
    });
    await questions.decline();
    await questions.refresh();
    expect(questions.pending).toBeNull();
    expect(board.submitBlockedReason).toBeNull();

    vi.mocked(api.submitBoard).mockResolvedValue(succeededResult(4) as never);
    await board.submit();
    expect(vi.mocked(api.submitBoard)).toHaveBeenCalledTimes(1);
  });
});