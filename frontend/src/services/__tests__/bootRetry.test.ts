/**
 * #13 启动页「重试」：后台失联时必须让壳重新拉起同一实例的后台，
 * 再用 resetBackend() 作废旧连接、重新解析端口与令牌，最后才等健康检查。
 *
 * 只等待（waitForBackend）永远等不回一个已经退出的进程 —— 这一组测试钉住顺序与失败语义。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const desktop = vi.hoisted(() => ({ restoreBackend: vi.fn() }));
vi.mock("../desktop", () => ({ restoreBackend: desktop.restoreBackend }));

const backend = vi.hoisted(() => ({
  resolveBackend: vi.fn(),
  resetBackend: vi.fn(),
}));
vi.mock("../backend", () => ({
  resolveBackend: backend.resolveBackend,
  resetBackend: backend.resetBackend,
  authHeaders: vi.fn(() => ({})),
}));

import { retryBackend } from "../boot";

const READY = { base: "http://127.0.0.1:43117", token: "tk", source: "tauri" as const };

beforeEach(() => {
  vi.clearAllMocks();
  backend.resolveBackend.mockResolvedValue(READY);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
});

describe("retryBackend", () => {
  it("先请壳恢复本实例后台，再重置连接并重新等健康检查", async () => {
    desktop.restoreBackend.mockResolvedValue({
      restored: true,
      started: true,
      port: 43117,
      detail: "已重新拉起后端 pid 4242（端口 43117）",
    });

    const ready = await retryBackend({ timeoutMs: 2000, intervalMs: 5, probeTimeoutMs: 50 });

    expect(ready.base).toBe(READY.base);
    expect(desktop.restoreBackend).toHaveBeenCalledTimes(1);
    expect(backend.resetBackend).toHaveBeenCalledTimes(1);
    // 顺序：restore → reset → 重新解析连接 → 健康检查
    expect(desktop.restoreBackend.mock.invocationCallOrder[0]).toBeLessThan(
      backend.resetBackend.mock.invocationCallOrder[0],
    );
    expect(backend.resolveBackend).toHaveBeenCalled();
  });

  it("壳报告没有恢复时不假装成功：不重置连接、不进入等待", async () => {
    desktop.restoreBackend.mockResolvedValue({
      restored: false,
      started: false,
      port: 43117,
      detail: "后端进程已退出，且本次重新拉起失败",
    });

    await expect(
      retryBackend({ timeoutMs: 200, intervalMs: 5, probeTimeoutMs: 20 }),
    ).rejects.toThrow("后端进程已退出，且本次重新拉起失败");
    expect(backend.resetBackend).not.toHaveBeenCalled();
    expect(backend.resolveBackend).not.toHaveBeenCalled();
  });

  it("壳报告后台仍存活但健康检查失败：如实失败，不把界面点亮", async () => {
    // 进程存活 ≠ 能应答：restore 成功只代表壳没重复启动，健康检查必须真过。
    desktop.restoreBackend.mockResolvedValue({
      restored: true,
      started: false,
      port: 43117,
      detail: "本实例后端仍在运行，未重复启动",
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 503 })),
    );

    await expect(
      retryBackend({ timeoutMs: 120, intervalMs: 5, probeTimeoutMs: 20 }),
    ).rejects.toThrow("后端没有应答");
    expect(backend.resetBackend).toHaveBeenCalledTimes(1);
  });

  it("恢复请求真实报错时原样带出原因（例如外壳正在退出/写归属失败）", async () => {
    desktop.restoreBackend.mockRejectedValue(new Error("外壳正在退出，不再拉起后端"));

    await expect(
      retryBackend({ timeoutMs: 200, intervalMs: 5, probeTimeoutMs: 20 }),
    ).rejects.toThrow("外壳正在退出，不再拉起后端");
    expect(backend.resetBackend).not.toHaveBeenCalled();
  });
});
