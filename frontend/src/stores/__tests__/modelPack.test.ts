/**
 * 模型包 store：把「壳的磁盘事实」和「后端的生效事实」合成为一条编排。
 *
 * 钉死三件事：
 * 1. 下完（壳 ready）不等于可用 —— 必须再调一次热接；
 * 2. 已经生效时不重复热接（幂等，避免每次刷新都重建索引）；
 * 3. 热接失败不篡改「已下载」事实，错误要能显示出来（下次还能重试）。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

const mocks = vi.hoisted(() => ({
  readModelPackStatus: vi.fn(),
  installModelPack: vi.fn(),
  listenModelPackProgress: vi.fn(),
  listenModelPackReady: vi.fn(),
  readLocalModelStatus: vi.fn(),
  reloadLocalModel: vi.fn(),
}));

vi.mock("../../services/modelPack", () => ({
  readModelPackStatus: mocks.readModelPackStatus,
  installModelPack: mocks.installModelPack,
  listenModelPackProgress: mocks.listenModelPackProgress,
  listenModelPackReady: mocks.listenModelPackReady,
}));

vi.mock("../../services/localModel", () => ({
  readLocalModelStatus: mocks.readLocalModelStatus,
  reloadLocalModel: mocks.reloadLocalModel,
}));

import { useModelPackStore } from "../modelPack";

const READY = {
  ready: true,
  state: "ok",
  name: "bge-small-zh-v1.5",
  variant: "fp32",
  version: "9e1a582d241c",
  detail: "已就位",
  downloaded: 0,
  total: 55370028,
  error: "",
};
const NOT_READY = { ...READY, ready: false, state: "not-ready", detail: "未就位" };
const BM25 = { enabled: false, backend: "bm25", model: "", identity: "", dims: 0, docs: 0 };
const ONNX = { enabled: true, backend: "onnx", model: "bge-small-zh-v1.5", identity: "onnx:x", dims: 512, docs: 3 };

beforeEach(() => {
  vi.clearAllMocks();
  setActivePinia(createPinia());
  mocks.listenModelPackProgress.mockResolvedValue(() => {});
  mocks.listenModelPackReady.mockResolvedValue(() => {});
  mocks.readLocalModelStatus.mockResolvedValue(BM25);
});

describe("modelPack store", () => {
  it("下载完成后自动热接：ready + 后端未启用 → 调一次 reload", async () => {
    mocks.readModelPackStatus.mockResolvedValue(NOT_READY);
    mocks.installModelPack.mockResolvedValue({ installed: true, reason: "downloaded", bytes_used: 1, source: "x" });
    mocks.reloadLocalModel.mockResolvedValue({ ...ONNX, changed: true, reason: "loaded" });

    const store = useModelPackStore();
    await store.refresh();
    mocks.readModelPackStatus.mockResolvedValue(READY); // 装完之后壳的事实

    await store.install();

    expect(mocks.reloadLocalModel).toHaveBeenCalledTimes(1);
    expect(store.active).toBe(true);
    expect(store.ready).toBe(true);
    expect(store.error).toBe("");
  });

  it("已经生效时不重复热接", async () => {
    mocks.readModelPackStatus.mockResolvedValue(READY);
    mocks.readLocalModelStatus.mockResolvedValue(ONNX);

    const store = useModelPackStore();
    await store.refresh();
    const ok = await store.activate();

    expect(ok).toBe(true);
    expect(mocks.reloadLocalModel).not.toHaveBeenCalled();
  });

  it("热接失败：保留「已下载」，显示错误，下次还能再试", async () => {
    mocks.readModelPackStatus.mockResolvedValue(READY);
    mocks.readLocalModelStatus.mockResolvedValue(BM25);
    mocks.reloadLocalModel.mockRejectedValueOnce(new Error("后端还没起来"));

    const store = useModelPackStore();
    await store.refresh();
    const ok = await store.activate();

    expect(ok).toBe(false);
    expect(store.ready).toBe(true);
    expect(store.active).toBe(false);
    expect(store.error).toContain("后端还没起来");

    mocks.reloadLocalModel.mockResolvedValueOnce({ ...ONNX, changed: true });
    expect(await store.activate()).toBe(true);
    expect(store.active).toBe(true);
  });

  it("没有下载完就不去热接（避免无意义的请求）", async () => {
    mocks.readModelPackStatus.mockResolvedValue(NOT_READY);
    const store = useModelPackStore();
    await store.refresh();
    expect(await store.activate()).toBe(false);
    expect(mocks.reloadLocalModel).not.toHaveBeenCalled();
  });

  it("进度百分比：优先用实时事件，其次用断点字节", async () => {
    mocks.readModelPackStatus.mockResolvedValue({ ...NOT_READY, state: "paused", downloaded: 25, total: 100 });
    const store = useModelPackStore();
    await store.refresh();
    expect(store.percent).toBe(25);
    store.progress = { downloaded: 50, total: 100 };
    expect(store.percent).toBe(50);
  });
});
