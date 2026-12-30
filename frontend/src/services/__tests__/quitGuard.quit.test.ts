/**
 * D · 退出守卫 / API 门禁 / SSE 断连（QIO 退出专项）。
 *
 * 锁定的行为：
 * - preparing 阶段阻止新 turn / 业务写请求，但允许互动板草稿保存与退出接口；
 * - final 阶段不再允许互动板草稿保存，只允许退出接口；
 * - 只有壳确认 abort / 尚未进入最终关闭时才允许恢复；
 * - 对账阈值不得早于壳的正常退出上界（ack 1.2s + prepare 4s + 关闭 15s = 20.2s）；
 * - final 后不再建立新的 SSE 连接。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const backend = vi.hoisted(() => ({
  resolveBackend: vi.fn(async () => ({ base: "http://127.0.0.1:1", token: "t0ken" })),
  authHeaders: vi.fn(() => ({ Authorization: "Bearer t0ken" })),
  resetBackend: vi.fn(),
}));
vi.mock("../backend", () => backend);

import { request } from "../api";
import { connectEvents } from "../events";
import {
  QUIT_NORMAL_COMPLETION_BUDGET_MS,
  QUIT_RECONCILE_AFTER_MS,
  abortQuitAfterShellAbort,
  abortQuitPreparation,
  allowsWriteDuringQuit,
  beginQuitGuard,
  beginQuitPreparation,
  isQuitFinal,
  isQuitting,
  quitPhase,
  resetQuitGuard,
} from "../quitGuard";

function okResponse(): unknown {
  return {
    ok: true,
    status: 200,
    headers: { get: () => "application/json" },
    json: async () => ({ ok: true }),
    text: async () => JSON.stringify({ ok: true }),
  };
}

beforeEach(() => {
  resetQuitGuard();
  vi.clearAllMocks();
});
afterEach(() => {
  resetQuitGuard();
  vi.unstubAllGlobals();
});

describe("退出守卫阶段", () => {
  it("preparing：阻止新业务写请求，但放行互动板草稿保存与退出接口", () => {
    expect(beginQuitPreparation()).toBe(true);
    expect(quitPhase()).toBe("preparing");
    expect(isQuitting()).toBe(true);
    expect(isQuitFinal()).toBe(false);
    expect(allowsWriteDuringQuit("/api/turns")).toBe(false);
    expect(allowsWriteDuringQuit("/api/settings/ui")).toBe(false);
    expect(allowsWriteDuringQuit("/api/interactive/drafts/board-1")).toBe(true);
    expect(allowsWriteDuringQuit("/api/interactive/drafts/board-1?x=1")).toBe(true);
    expect(allowsWriteDuringQuit("/api/lifecycle/shutdown")).toBe(true);
  });

  it("final：草稿保存也不再放行，只保留退出接口", () => {
    beginQuitPreparation();
    expect(beginQuitGuard()).toBe(true);
    expect(quitPhase()).toBe("final");
    expect(isQuitFinal()).toBe(true);
    expect(allowsWriteDuringQuit("/api/interactive/drafts/board-1")).toBe(false);
    expect(allowsWriteDuringQuit("/api/turns")).toBe(false);
    expect(allowsWriteDuringQuit("/api/lifecycle/shutdown")).toBe(true);
  });

  it("preparing 可由本地取消回退；final 不能被普通取消回退，只能由壳 abort 后恢复", () => {
    beginQuitPreparation();
    expect(abortQuitPreparation()).toBe(true);
    expect(quitPhase()).toBe("idle");
    expect(beginQuitPreparation()).toBe(true);
    beginQuitGuard();
    expect(abortQuitPreparation()).toBe(false);
    expect(quitPhase()).toBe("final");
    expect(abortQuitAfterShellAbort()).toBe(true);
    expect(quitPhase()).toBe("idle");
  });
});

describe("API 写请求门禁", () => {
  it("preparing 时拦截普通写请求，但真实放行草稿 PUT 与退出 POST", async () => {
    const fetchMock = vi.fn(async () => okResponse());
    vi.stubGlobal("fetch", fetchMock);
    beginQuitPreparation();

    await expect(request("/api/turns", { method: "POST", body: "{}" })).rejects.toThrow(/准备退出/);
    expect(fetchMock).not.toHaveBeenCalled();

    await expect(request("/api/interactive/drafts/board-1", { method: "PUT", body: "{}" })).resolves.toEqual({ ok: true });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await expect(request("/api/lifecycle/shutdown", { method: "POST", body: "{}" })).resolves.toEqual({ ok: true });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("final 时草稿 PUT 也被拦截；GET 仍可读", async () => {
    const fetchMock = vi.fn(async () => okResponse());
    vi.stubGlobal("fetch", fetchMock);
    beginQuitGuard();

    await expect(request("/api/interactive/drafts/board-1", { method: "PUT", body: "{}" })).rejects.toThrow(/正在退出/);
    expect(fetchMock).not.toHaveBeenCalled();

    await expect(request("/api/runtime/state", { method: "GET", retries: 0 })).resolves.toEqual({ ok: true });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("退出阶段与 SSE", () => {
  it("4–5s 内进入明确处理态；壳的正常退出上界仍作为失败判定依据（不按 4s 直接判失败）", () => {
    expect(QUIT_RECONCILE_AFTER_MS).toBeGreaterThanOrEqual(4_000);
    expect(QUIT_RECONCILE_AFTER_MS).toBeLessThanOrEqual(5_000);
    expect(QUIT_NORMAL_COMPLETION_BUDGET_MS).toBeGreaterThan(QUIT_RECONCILE_AFTER_MS);
  });

  it("final 后 connectEvents 不建立新的连接；可安全关闭", () => {
    const EventSourceMock = vi.fn();
    vi.stubGlobal("EventSource", EventSourceMock);
    beginQuitGuard();
    const handle = connectEvents(() => {});
    expect(EventSourceMock).not.toHaveBeenCalled();
    expect(() => handle.close()).not.toThrow();
  });
});
