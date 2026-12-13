/**
 * #13 回归：提问接口错误不能被当成用户文案渲染。
 *
 * 真实故障：空答提交后，弹窗顶部显示 `/api/questions/... -> 400: {"detail":...}`。
 * 这里锁住 `questionApiError` 的口径：
 * - 结构化 detail 的 message / reason 才是用户文案；
 * - ApiError 自带的「路径 -> 状态码: JSON」永不进入 message；
 * - 网络层普通 Error.message 仍可作为可读事实（它不是接口排障文本）。
 */
import { describe, expect, it } from "vitest";
import { questionApiError, looksLikeProtocolText } from "../services/questions";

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

describe("#13 questionApiError", () => {
  it("answer_invalid：错误原文不进入 message，reason 是用户文案", () => {
    const error = apiError(400, "/api/questions/qgrp_1/answers", {
      detail: {
        error: "answer_invalid",
        errors: [
          { questionId: "q1", code: "option_required", message: "请选择一个选项" },
          { questionId: "q2", code: "answer_empty", message: "请填写这道题" },
        ],
        reason: "答案不合法：请按题目补齐后再提交。",
      },
    });
    const parsed = questionApiError(error);
    expect(parsed.structured).toBe(true);
    expect(parsed.code).toBe("answer_invalid");
    expect(parsed.reason).toBe("答案不合法：请按题目补齐后再提交。");
    expect(parsed.message).toBe("");
    expect(parsed.errors.map((item) => item.questionId)).toEqual(["q1", "q2"]);
  });

  it("非结构化错误（HTML / 纯文本 500）不把路径与状态码当 message", () => {
    const error = apiError(500, "/api/questions/qgrp_1/answers", undefined);
    const parsed = questionApiError(error);
    expect(parsed.structured).toBe(false);
    expect(parsed.message).toBe("");
    expect(parsed.message).not.toContain("/api/");
    expect(parsed.message).not.toContain("->");
  });

  it("网络层普通 Error 仍可读：message 保留，不是接口排障文本", () => {
    const parsed = questionApiError(new Error("Failed to fetch"));
    expect(parsed.status).toBe(0);
    expect(parsed.structured).toBe(false);
    expect(parsed.message).toBe("Failed to fetch");
  });

  it("looksLikeProtocolText 只认排障文本", () => {
    expect(looksLikeProtocolText("/api/questions/x/answers -> 400: {}")).toBe(true);
    expect(looksLikeProtocolText("{\"detail\":{\"error\":\"x\"}}")).toBe(true);
    expect(looksLikeProtocolText("请填写这道题")).toBe(false);
    expect(looksLikeProtocolText("网络断开")).toBe(false);
  });
});