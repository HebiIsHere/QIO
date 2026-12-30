/**
 * D · 退出前的未保存数据准备（聊天草稿 + 互动板草稿）。
 *
 * 锁定的行为：
 * - 防抖中的编辑 / 最后一次输入在退出准备时立刻保存，不等计时器、不依赖 pagehide；
 * - 在途保存请求会被等待，且只有真实成功才放行退出；失败返回可读原因并阻止退出；
 * - 草稿删除（pending removals）与未完成保存一样被纳入准备并检查真实回执；
 * - 失败后的「重试」必须真的重发失败版本（不是空转的假重试）；
 * - 聊天草稿用 _flushDraftForRecovery 回读本机存储确认真正落盘，失败可读。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useSessionStore } from "../session";
import { useInteractiveStore } from "../interactive";
import { api } from "../../services/api";
import * as imApi from "../../services/interactive";
import { draftStorageKey, readDraft } from "../../interactive/drafts";

vi.mock("../../services/api", () => ({
  api: {
    sendTurn: vi.fn(),
    getSessionContext: vi.fn(),
    saveDrafts: vi.fn(),
    saveBoardState: vi.fn(),
    fetchBoardState: vi.fn(),
    fetchVisibleRange: vi.fn(),
    previewMaterialImpact: vi.fn(),
    submitBoard: vi.fn(),
    fetchIntents: vi.fn(),
    approveIntent: vi.fn(),
    rejectIntent: vi.fn(),
    batchDecide: vi.fn(),
    advanceIntent: vi.fn(),
    updateIntentPreview: vi.fn(),
  },
}));
vi.mock("../../services/interactive", () => ({
  saveDrafts: vi.fn(),
  fetchBoardState: vi.fn(),
  saveBoardState: vi.fn(),
  fetchVisibleRange: vi.fn(),
  previewMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchIntents: vi.fn(),
  approveIntent: vi.fn(),
  rejectIntent: vi.fn(),
  batchDecide: vi.fn(),
  advanceIntent: vi.fn(),
  updateIntentPreview: vi.fn(),
}));

const originalLocalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");

function breakLocalStorage(message: string): void {
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: () => {
        throw new Error(message);
      },
      setItem: () => {
        throw new Error(message);
      },
      removeItem: () => {
        throw new Error(message);
      },
    },
  });
}

function restoreLocalStorage(): void {
  if (originalLocalStorage) Object.defineProperty(globalThis, "localStorage", originalLocalStorage);
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function chatKey(topicId: string): string {
  return draftStorageKey("chat", topicId);
}

const savedDraftResult = () => ({ drafts: {}, updatedAt: "2026-10-07T00:00:00.000Z", rev: 1 });

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  vi.mocked(imApi.saveDrafts).mockResolvedValue(savedDraftResult() as never);
  setActivePinia(createPinia());
});

afterEach(() => {
  restoreLocalStorage();
  localStorage.clear();
  vi.useRealTimers();
});

describe("互动板：退出准备", () => {
  it("防抖中的最后输入会被立即保存（不等 600ms 计时器）", async () => {
    const store = useInteractiveStore();
    store.setDraft("card:c1", "第一版");
    store.setDraft("card:c1", "最后输入");

    const result = await store.prepareDraftsForQuit();

    expect(result).toEqual({ ok: true });
    expect(imApi.saveDrafts).toHaveBeenCalledTimes(1);
    expect(vi.mocked(imApi.saveDrafts).mock.calls[0][1]).toEqual({ "card:c1": "最后输入" });
    expect(store.draftStateFor("card:c1").status).toBe("saved");
    expect(store.draftFor("card:c1")).toBe("最后输入");
  });

  it("在途保存会被等待：请求未返回前准备不结束，成功后才放行", async () => {
    const store = useInteractiveStore();
    const gate = deferred<ReturnType<typeof savedDraftResult>>();
    vi.mocked(imApi.saveDrafts).mockImplementationOnce(() => gate.promise as never);
    store.setDraft("card:c1", "在途内容");
    const flushing = store.flushDrafts();
    expect(imApi.saveDrafts).toHaveBeenCalledTimes(1);

    let settled = false;
    const preparation = store.prepareDraftsForQuit().then((value) => {
      settled = true;
      return value;
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(settled, "保存请求还没返回，退出准备不应提前完成").toBe(false);

    gate.resolve(savedDraftResult());
    await flushing;
    const result = await preparation;
    expect(result).toEqual({ ok: true });
    expect(store.draftStateFor("card:c1").status).toBe("saved");
  });

  it("在途保存失败：阻止退出并返回真实原因；直接重试不重复发送同一失败版本", async () => {
    const store = useInteractiveStore();
    const gate = deferred<ReturnType<typeof savedDraftResult>>();
    vi.mocked(imApi.saveDrafts).mockImplementationOnce(() => gate.promise as never);
    store.setDraft("card:c1", "在途内容");
    const flushing = store.flushDrafts();

    const preparation = store.prepareDraftsForQuit();
    gate.reject(new Error("草稿接口 503"));
    await flushing;
    const result = await preparation;

    expect(result.ok).toBe(false);
    expect(result.detail).toContain("503");
    expect(store.draftStateFor("card:c1").status).toBe("error");
    expect(store.draftFor("card:c1"), "失败时内容必须留在内存里").toBe("在途内容");
    expect(imApi.saveDrafts).toHaveBeenCalledTimes(1);
  });

  it("失败后的显式重试会真正重发，并在成功后放行", async () => {
    const store = useInteractiveStore();
    vi.mocked(imApi.saveDrafts).mockRejectedValueOnce(new Error("暂时 503"));
    store.setDraft("card:c1", "要重试的内容");
    await store.flushDrafts();
    expect(store.draftStateFor("card:c1").status).toBe("error");

    const blocked = await store.prepareDraftsForQuit();
    expect(blocked.ok).toBe(false);
    expect(blocked.detail).toContain("503");
    expect(imApi.saveDrafts, "同一失败版本不自动重发").toHaveBeenCalledTimes(1);

    vi.mocked(imApi.saveDrafts).mockResolvedValueOnce(savedDraftResult() as never);
    const retried = await store.prepareDraftsForQuit({ retry: true });
    expect(retried).toEqual({ ok: true });
    expect(imApi.saveDrafts).toHaveBeenCalledTimes(2);
    expect(vi.mocked(imApi.saveDrafts).mock.calls[1][1]).toEqual({ "card:c1": "要重试的内容" });
    expect(store.draftStateFor("card:c1").status).toBe("saved");
  });

  it("草稿删除（pending removals）：清空最后一份草稿也会真的发出删除请求后才放行", async () => {
    const store = useInteractiveStore();
    store.setDraft("card:c1", "旧稿");
    await store.flushDrafts();
    vi.mocked(imApi.saveDrafts).mockClear();
    store.clearDraft("card:c1");
    expect(store.draftRemovalStateFor("card:c1").status).toBe("pending");

    const result = await store.prepareDraftsForQuit();

    expect(result).toEqual({ ok: true });
    expect(imApi.saveDrafts).toHaveBeenCalledTimes(1);
    const patch = vi.mocked(imApi.saveDrafts).mock.calls[0][2] as { removed?: string[] } | undefined;
    expect(patch?.removed).toEqual(["card:c1"]);
    expect(store.draftRemovalStateFor("card:c1").status).toBe("idle");
  });

  it("草稿删除失败：阻止退出并保留可读原因", async () => {
    const store = useInteractiveStore();
    store.setDraft("card:c1", "旧稿");
    await store.flushDrafts();
    vi.mocked(imApi.saveDrafts).mockClear();
    store.clearDraft("card:c1");
    vi.mocked(imApi.saveDrafts).mockRejectedValueOnce(new Error("删除接口 502"));

    const result = await store.prepareDraftsForQuit();

    expect(result.ok).toBe(false);
    expect(result.detail).toContain("502");
    expect(store.draftRemovalStateFor("card:c1").status).toBe("error");
  });
});

describe("聊天草稿：退出准备", () => {
  it("防抖中的最后输入会被立即写进本机存储", () => {
    const session = useSessionStore();
    session.currentTopicId = "t1";
    session.draft = "还没到防抖的最后输入";

    const result = session.prepareDraftForQuit();

    expect(result).toEqual({ ok: true });
    expect(readDraft(chatKey("t1"))?.text).toBe("还没到防抖的最后输入");
  });

  it("本机存储写不进去：返回可读失败原因并阻止退出", () => {
    breakLocalStorage("本地存储被禁用");
    const session = useSessionStore();
    session.currentTopicId = "t1";
    session.draft = "写不进本机的最后输入";

    const result = session.prepareDraftForQuit();

    expect(result.ok).toBe(false);
    expect(result.detail).toBeTruthy();
    expect(result.detail).toMatch(/本机|保存/);
  });

  it("清空草稿同样安全：删除本机记录后放行，不把空草稿误报成失败", () => {
    const session = useSessionStore();
    session.currentTopicId = "t1";
    session.draft = "旧稿";
    expect(session.prepareDraftForQuit()).toEqual({ ok: true });
    session.draft = "";

    const result = session.prepareDraftForQuit();

    expect(result).toEqual({ ok: true });
    expect(readDraft(chatKey("t1"))).toBeNull();
    expect(api.sendTurn).not.toHaveBeenCalled();
    expect(imApi.saveDrafts).not.toHaveBeenCalled();
  });
});
