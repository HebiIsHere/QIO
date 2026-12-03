import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const invokeMock = vi.fn();
vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));

const listenMock = vi.fn();
vi.mock("@tauri-apps/api/event", () => ({
  listen: (...args: unknown[]) => listenMock(...args),
}));

import {
  installModelPack,
  listenModelPackProgress,
  readModelPackStatus,
} from "../modelPack";

function enterShell(): void {
  (globalThis as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__ = {};
}

function leaveShell(): void {
  delete (globalThis as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__;
}

beforeEach(() => {
  invokeMock.mockReset();
  listenMock.mockReset();
  listenMock.mockResolvedValue(() => {});
  leaveShell();
});

afterEach(() => {
  leaveShell();
});

describe("modelPack 服务", () => {
  it("浏览器预览里：状态返回 null，安装直接拒绝", async () => {
    expect(await readModelPackStatus()).toBeNull();
    await expect(installModelPack()).rejects.toThrow(/不在桌面壳里/);
    expect(invokeMock).not.toHaveBeenCalled();
  });

  it("桌面壳里：状态命令名与返回形状透传", async () => {
    enterShell();
    const status = {
      ready: false,
      state: "not-ready",
      name: "bge-small-zh-v1.5",
      variant: "fp32",
      version: "9e1a582d241c",
      detail: "未就位",
    };
    invokeMock.mockResolvedValue(status);

    await expect(readModelPackStatus()).resolves.toEqual(status);
    expect(invokeMock).toHaveBeenCalledWith("qio_model_pack_status");
  });

  it("安装命令失败时把壳的原始错误抛出来", async () => {
    enterShell();
    invokeMock.mockRejectedValue("全部下载地址都失败：HTTP 522");

    await expect(installModelPack()).rejects.toBe("全部下载地址都失败：HTTP 522");
    expect(invokeMock).toHaveBeenCalledWith("qio_model_pack_install");
  });

  it("进度事件只接受带数字字段的载荷，取消订阅会调用 unlisten", async () => {
    enterShell();
    const unlisten = vi.fn();
    // 用对象持有回调：直接给局部变量赋值时 TS 会把它的类型收窄成 never（赋值发生在回调里）
    const captured: { handler: ((event: { payload: unknown }) => void) | null } = { handler: null };
    listenMock.mockImplementation(
      async (_name: string, handler: (event: { payload: unknown }) => void) => {
        captured.handler = handler;
        return unlisten;
      },
    );

    const received: Array<{ downloaded: number; total: number }> = [];
    const stop = await listenModelPackProgress((value) => received.push(value));

    expect(listenMock).toHaveBeenCalledWith("qio://model-pack-progress", expect.any(Function));
    captured.handler?.({ payload: { downloaded: 10, total: 100 } });
    captured.handler?.({ payload: { downloaded: "10", total: 100 } });
    captured.handler?.({ payload: null });

    expect(received).toEqual([{ downloaded: 10, total: 100 }]);
    stop();
    expect(unlisten).toHaveBeenCalledTimes(1);
  });
});
