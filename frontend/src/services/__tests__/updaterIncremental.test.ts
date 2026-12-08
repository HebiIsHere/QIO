/**
 * 增量更新优先、整包回退的编排验证。
 *
 * 只验证「编排」：增量的实际下载/替换在 Rust 侧（update_apply / qio-update-helper）。
 * 这里要钉死的是两件事：
 * 1. 增量可用时**不再碰** Tauri 整包路径（check/download/install 一次都不许调）；
 * 2. 增量任何一步失败都干净回退到整包；但 apply 成功之后必须走退出，不许再回退。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  invoke: vi.fn(),
  check: vi.fn(),
  relaunch: vi.fn(),
  getVersion: vi.fn(),
  listen: vi.fn(),
  requestClose: vi.fn(),
}));

vi.mock("@tauri-apps/api/core", () => ({ invoke: mocks.invoke }));
vi.mock("@tauri-apps/plugin-updater", () => ({ check: mocks.check }));
vi.mock("@tauri-apps/plugin-process", () => ({ relaunch: mocks.relaunch }));
vi.mock("@tauri-apps/api/app", () => ({ getVersion: mocks.getVersion }));
vi.mock("@tauri-apps/api/event", () => ({ listen: mocks.listen }));
vi.mock("../desktop", () => ({ requestClose: mocks.requestClose }));

import { tauriUpdaterApi } from "../updater";

const PREP_OK = {
  alreadyStopped: false,
  pid: 4242,
  stopped: true,
  verified: true,
  detail: "已结束本实例后端进程树",
};

function updateStub() {
  const stub = {
    version: "0.3.7",
    body: "notes",
    date: "2026-12-01",
    download: vi.fn(async (onEvent?: (event: unknown) => void) => {
      onEvent?.({ event: "Started", data: { contentLength: 100 } });
      onEvent?.({ event: "Finished" });
    }),
    install: vi.fn(async () => {}),
  };
  return stub;
}

beforeEach(() => {
  mocks.invoke.mockReset();
  mocks.check.mockReset();
  mocks.listen.mockReset();
  mocks.requestClose.mockReset();
  mocks.listen.mockResolvedValue(() => {});
  mocks.requestClose.mockResolvedValue({ action: "quitting", hidden: false, quitting: true, detail: "" });
});

describe("增量更新优先", () => {
  it("增量可用时：prepare → apply → request_close(quit)，完全不碰整包路径", async () => {
    mocks.invoke.mockImplementation(async (command: string, args?: Record<string, unknown>) => {
      if (command === "qio_refresh_updater_proxy") return null;
      if (command === "qio_update_prepare") {
        return { version: "0.3.7", files: 2, bytes: 100, staging_dir: "D:/x" };
      }
      if (command === "qio_update_apply") {
        expect(args).toEqual({ version: "0.3.7" });
        return { job_path: "job.json", helper: "helper.exe", version: "0.3.7" };
      }
      if (command === "request_close") return { action: "quitting", hidden: false, quitting: true, detail: "" };
      throw new Error("意外的命令：" + command);
    });

    const api = await tauriUpdaterApi();
    const stages: string[] = [];
    await api.downloadAndInstall(() => {}, { onStage: (stage) => stages.push(stage) });

    expect(mocks.check).not.toHaveBeenCalled();
    // 没有界面目标版本时明确传 null：壳按「只比本机版本」处理
    expect(mocks.invoke).toHaveBeenCalledWith("qio_update_prepare", { expectedVersion: null });
    expect(mocks.invoke).toHaveBeenCalledWith("qio_update_apply", { version: "0.3.7" });
    expect(mocks.requestClose).toHaveBeenCalledWith("quit");
    expect(stages).toContain("preparing");
    expect(stages).toContain("installing");
  });

  it("把界面确认的目标版本交给壳：增量清单版本对不上时由壳拒绝、回退整包", async () => {
    mocks.invoke.mockImplementation(async (command: string) => {
      if (command === "qio_refresh_updater_proxy") return null;
      if (command === "qio_update_prepare") {
        throw new Error("增量清单的版本是 0.3.6，界面显示的是 0.3.7");
      }
      if (command === "qio_prepare_for_update") return PREP_OK;
      return null;
    });
    const stub = updateStub();
    mocks.check.mockResolvedValue(stub);

    const api = await tauriUpdaterApi();
    await api.downloadAndInstall(() => {}, { expectedVersion: "0.3.7" });

    expect(mocks.invoke).toHaveBeenCalledWith("qio_update_prepare", { expectedVersion: "0.3.7" });
    // 增量被拒 → 走整包（这里只证明它没有停在增量，也没有把错误吞掉）
    expect(stub.download).toHaveBeenCalledTimes(1);
    expect(stub.install).toHaveBeenCalledTimes(1);
  });

  it("进度事件映射成百分比", async () => {
    let handler: ((event: { payload: unknown }) => void) | null = null;
    mocks.listen.mockImplementation(async (_name: string, cb: (event: { payload: unknown }) => void) => {
      handler = cb;
      return () => {};
    });
    mocks.invoke.mockImplementation(async (command: string) => {
      if (command === "qio_refresh_updater_proxy") return null;
      if (command === "qio_update_prepare") {
        return { version: "0.3.7", files: 1, bytes: 200, staging_dir: "D:/x" };
      }
      if (command === "qio_update_apply") {
        // 监听是在 prepare 之后、apply 之前建立的，所以进度事件在这里发
        handler?.({ payload: { downloaded: 50, total: 200 } });
        return { job_path: "j", helper: "h", version: "0.3.7" };
      }
      if (command === "request_close") return { action: "quitting", hidden: false, quitting: true, detail: "" };
      return null;
    });

    const api = await tauriUpdaterApi();
    const seen: number[] = [];
    await api.downloadAndInstall((progress) => {
      if (progress.percent !== null) seen.push(progress.percent);
    });

    expect(seen).toContain(25);
  });

  it("prepare 失败时回退整包：check / download / install 照旧，不退出", async () => {
    const stub = updateStub();
    mocks.check.mockResolvedValue(stub);
    mocks.invoke.mockImplementation(async (command: string) => {
      if (command === "qio_refresh_updater_proxy") return null;
      if (command === "qio_update_prepare") throw new Error("清单不存在");
      if (command === "qio_prepare_for_update") return PREP_OK;
      return null;
    });

    const api = await tauriUpdaterApi();
    await api.downloadAndInstall(() => {});

    expect(mocks.check).toHaveBeenCalledTimes(1);
    expect(stub.download).toHaveBeenCalledTimes(1);
    expect(stub.install).toHaveBeenCalledTimes(1);
    expect(mocks.requestClose).not.toHaveBeenCalled();
  });
});
