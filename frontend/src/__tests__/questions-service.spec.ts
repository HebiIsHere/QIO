/**
 * 统一提问接口客户端（契约 §5）：路径、请求体与错误解析都是冻结契约，
 * 这里锁死名字与形状，避免前端悄悄改出一套平行协议。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  declineQuestionGroup,
  fetchPendingQuestions,
  questionApiError,
  retryQuestionContinuation,
  submitQuestionAnswers,
} from "../services/questions";

const mocks = vi.hoisted(() => ({ request: vi.fn() }));

vi.mock("../services/api", () => ({
  request: mocks.request,
  ApiError: class ApiError extends Error {},
}));

beforeEach(() => {
  mocks.request.mockReset();
  mocks.request.mockResolvedValue({ ok: true });
});

describe("统一提问接口客户端", () => {
  it("GET /api/questions/pending", async () => {
    await fetchPendingQuestions();
    expect(mocks.request).toHaveBeenCalledWith("/api/questions/pending");
  });

  it("POST answers：路径 + requestId + 逐题答案", async () => {
    await submitQuestionAnswers("qgrp_1", "req-1", [
      { questionId: "q1", text: "QIO" },
      { questionId: "q2", optionIds: ["o2"] },
    ]);
    const [path, init] = mocks.request.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/questions/qgrp_1/answers");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({
      requestId: "req-1",
      answers: [
        { questionId: "q1", text: "QIO" },
        { questionId: "q2", optionIds: ["o2"] },
      ],
    });
  });

  it("POST decline / continuation：各自路径与 requestId", async () => {
    await declineQuestionGroup("qgrp_1", "req-d");
    await retryQuestionContinuation("qgrp_1", "req-c");
    const [declinePath, declineInit] = mocks.request.mock.calls[0] as [string, RequestInit];
    const [retryPath, retryInit] = mocks.request.mock.calls[1] as [string, RequestInit];
    expect(declinePath).toBe("/api/questions/qgrp_1/decline");
    expect(JSON.parse(String(declineInit.body))).toEqual({ requestId: "req-d" });
    expect(retryPath).toBe("/api/questions/qgrp_1/continuation");
    expect(JSON.parse(String(retryInit.body))).toEqual({ requestId: "req-c" });
  });

  it("questionApiError：解析 detail.error / errors / state（不做中文匹配）", () => {
    const error = Object.assign(new Error("bad"), {
      status: 400,
      body: {
        detail: {
          error: "answer_invalid",
          message: "有答案不合法",
          state: "waiting",
          errors: [{ questionId: "q1", code: "answer_empty", message: "需要填写" }],
        },
      },
    });
    const parsed = questionApiError(error);
    expect(parsed.status).toBe(400);
    expect(parsed.code).toBe("answer_invalid");
    expect(parsed.message).toBe("有答案不合法");
    expect(parsed.state).toBe("waiting");
    expect(parsed.errors).toEqual([{ questionId: "q1", code: "answer_empty", message: "需要填写" }]);
  });

  it("questionApiError：普通 Error 不伪造结构化字段", () => {
    const parsed = questionApiError(new Error("网络断开"));
    expect(parsed.status).toBe(0);
    expect(parsed.code).toBe("");
    expect(parsed.errors).toEqual([]);
    expect(parsed.message).toBe("网络断开");
  });
});
