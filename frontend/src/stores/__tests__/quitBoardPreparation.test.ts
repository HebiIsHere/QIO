/**
 * D · 退出前的互动板正文/结构保存准备（QIO 退出专项补缺）。
 *
 * 复用现有 saveNow 机制（影响确认 / 冲突处理 / 版本校验 / 在途保存 / 暂存会话）保护板面内容：
 * - 防抖中的最后编辑会被真正保存，成功后 dirty=false 才放行；
 * - 在途保存被等待，保存期间候选更新会按现有机制再存最新一轮；
 * - 保存失败 / 正文冲突 / 未确认影响都会阻止退出并返回可读原因；
 * - 暂存的其他板面不静默丢弃、不偷切板：提示先切回保存，并保留其本机候选恢复记录。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useInteractiveStore } from "../interactive";
import * as api from "../../services/interactive";
import type { BoardState } from "../../interactive/types";
import { readPendingBoard } from "../../interactive/boardRecovery";

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  fetchVisibleRange: vi.fn(),
  previewMaterialImpact: vi.fn(),
  checkMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchIntents: vi.fn(),
  fetchBoards: vi.fn(),
}));

function card(id: string, content: string): BoardState["cards"][number] {
  return {
    id, kind: "text", content, meta: {}, x: 0, y: 0, w: 1, h: 1,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "", updatedAt: "",
  };
}

function state(boardId: string, seq: number, cards: BoardState["cards"]): BoardState {
  return { boardId, seq, updatedAt: "2026-10-10T00:00:00Z", cards, groups: [], links: [], selection: [] };
}

function payload(boardId: string, seq: number, cards: BoardState["cards"]): never {
  return {
    board: { id: boardId, title: "板面-" + boardId },
    state: state(boardId, seq, cards),
    seq,
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: null },
  } as never;
}

function saved(boardId: string, seq: number, cards: BoardState["cards"]): never {
  return { ok: true, seq, savedAt: "t", state: state(boardId, seq, cards) } as never;
}

function apiError(status: number, payloadBody: unknown): Error {
  return Object.assign(new Error(String(status)), { status, payload: payloadBody });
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

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  setActivePinia(createPinia());
  vi.mocked(api.fetchBoardState).mockImplementation(async (id?: string) => {
    const boardId = String(id ?? "board_default");
    return payload(boardId, 3, [card("c1", boardId === "board_b" ? "B 原文" : "服务器原文")]);
  });
  vi.mocked(api.saveBoardState).mockResolvedValue(saved("board_default", 4, [card("c1", "已保存")]));
  vi.mocked(api.saveDrafts).mockResolvedValue({ drafts: {}, updatedAt: "t" } as never);
  vi.mocked(api.fetchVisibleRange).mockResolvedValue({
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: true, notVisibleCount: 0 },
  } as never);
  vi.mocked(api.fetchIntents).mockResolvedValue({
    intents: [], conflicts: [], batchAvailable: false, recovery: { paused: [] },
  } as never);
  vi.mocked(api.checkMaterialImpact).mockResolvedValue({
    ok: true, checkId: "chk_none", stateVersion: 3, affected: [], impactConfirmationRequired: false,
  } as never);
  vi.mocked(api.previewMaterialImpact).mockResolvedValue({ affected: [] } as never);
  vi.mocked(api.submitBoard).mockResolvedValue({ status: "empty" } as never);
  vi.mocked(api.fetchBoards).mockResolvedValue({
    boards: [{ id: "board_default" }, { id: "board_b" }],
  } as never);
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("互动板正文/结构：退出准备", () => {
  it("防抖中的最后编辑：清掉防抖并调用真实 saveNow，成功后 dirty=false 才放行", async () => {
    const store = useInteractiveStore();
    await store.load();
    expect(store.board?.cards[0].content).toBe("服务器原文");
    expect(store.dirty).toBe(false);

    vi.mocked(api.saveBoardState).mockClear();
    vi.mocked(api.saveBoardState).mockResolvedValueOnce(saved("board_default", 4, [card("c1", "防抖最后编辑")]));
    store.commit(state("board_default", 3, [card("c1", "防抖最后编辑")]), "编辑正文");
    expect(store.dirty).toBe(true);

    const result = await store.prepareBoardForQuit();

    expect(result).toEqual({ ok: true });
    expect(api.saveBoardState).toHaveBeenCalledTimes(1);
    expect(vi.mocked(api.saveBoardState).mock.calls[0][1].cards[0].content).toBe("防抖最后编辑");
    expect(store.dirty).toBe(false);
    expect(store.saveStatus).toBe("saved");
    // 防抖计时器已经被清掉：稍后不会再重复发一次。
    await new Promise((resolve) => setTimeout(resolve, 500));
    expect(api.saveBoardState).toHaveBeenCalledTimes(1);
  });

  it("在途保存：等待真实回执（未返回前不结束），成功后 dirty=false 才放行", async () => {
    const store = useInteractiveStore();
    await store.load();
    const gate = deferred<never>();
    vi.mocked(api.saveBoardState).mockImplementationOnce(() => gate.promise);
    store.commit(state("board_default", 3, [card("c1", "在途内容")]), "编辑正文");
    const inflight = store.saveNow();
    expect(api.saveBoardState).toHaveBeenCalledTimes(1);

    let settled = false;
    const preparation = store.prepareBoardForQuit().then((value) => {
      settled = true;
      return value;
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(settled, "板面保存还没返回，退出准备不应提前结束").toBe(false);

    gate.resolve(saved("board_default", 4, [card("c1", "在途内容")]));
    await inflight;
    const result = await preparation;
    expect(result).toEqual({ ok: true });
    expect(store.dirty).toBe(false);
    expect(store.saveStatus).toBe("saved");
  });

  it("保存期间候选又更新：按现有机制再排/再存最新一轮，直到 dirty=false", async () => {
    const store = useInteractiveStore();
    await store.load();
    const firstGate = deferred<never>();
    vi.mocked(api.saveBoardState).mockImplementationOnce(() => firstGate.promise);
    store.commit(state("board_default", 3, [card("c1", "第一版")]), "第一版");
    const first = store.saveNow();
    store.commit(state("board_default", 3, [card("c1", "第二版")]), "第二版");
    vi.mocked(api.saveBoardState).mockResolvedValueOnce(saved("board_default", 5, [card("c1", "第二版")]));

    const preparation = store.prepareBoardForQuit();
    firstGate.resolve(saved("board_default", 4, [card("c1", "第一版")]));
    await first;
    const result = await preparation;

    expect(result).toEqual({ ok: true });
    expect(api.saveBoardState).toHaveBeenCalledTimes(2);
    expect(vi.mocked(api.saveBoardState).mock.calls[0][1].cards[0].content).toBe("第一版");
    expect(vi.mocked(api.saveBoardState).mock.calls[1][1].cards[0].content).toBe("第二版");
    expect(store.board?.cards[0].content).toBe("第二版");
    expect(store.dirty).toBe(false);
    expect(store.saveStatus).toBe("saved");
  });

  it("保存失败：阻止退出并返回真实原因；再次准备会真正重试并成功", async () => {
    const store = useInteractiveStore();
    await store.load();
    store.commit(state("board_default", 3, [card("c1", "重试内容")]), "编辑正文");
    vi.mocked(api.saveBoardState).mockRejectedValueOnce(new Error("板面保存 500"));

    const blocked = await store.prepareBoardForQuit();
    expect(blocked.ok).toBe(false);
    expect(blocked.detail).toContain("500");
    expect(store.dirty).toBe(true);
    expect(store.saveStatus).toBe("error");

    vi.mocked(api.saveBoardState).mockResolvedValueOnce(saved("board_default", 4, [card("c1", "重试内容")]));
    const retried = await store.prepareBoardForQuit();
    expect(retried).toEqual({ ok: true });
    expect(api.saveBoardState).toHaveBeenCalledTimes(2);
    expect(store.dirty).toBe(false);
    expect(store.saveStatus).toBe("saved");
  });

  it("正文冲突：不绕过用户选择、不覆盖服务器；阻止退出并留下冲突状态", async () => {
    const store = useInteractiveStore();
    await store.load();
    store.intents = [];
    store.commit(state("board_default", 3, [card("c1", "本页正文")]), "编辑正文");
    vi.mocked(api.saveBoardState).mockRejectedValue(
      apiError(409, { error: "stale_check", reason: "板面版本已变化" }),
    );
    vi.mocked(api.fetchBoardState).mockResolvedValue(
      payload("board_default", 4, [card("c1", "另一页正文")]),
    );
    vi.mocked(api.checkMaterialImpact).mockResolvedValue({
      ok: true, affected: [], impactConfirmationRequired: false,
    } as never);

    const result = await store.prepareBoardForQuit();

    expect(result.ok).toBe(false);
    expect(store.boardContentConflictFor("c1"), "应保留正文冲突给用户明确选择").not.toBeNull();
    expect(store.board?.cards[0].content, "本页正文不许被静默覆盖").toBe("本页正文");
    expect(store.saveStatus).toBe("error");
    expect(result.detail).toMatch(/正文|冲突/);
    expect(api.saveBoardState).toHaveBeenCalledTimes(1);
  });

  it("影响确认未决：不绕过影响确认直接保存；阻止退出并保留待确认说明", async () => {
    const store = useInteractiveStore();
    await store.load();
    store.intents = [
      { id: "A", status: "running", title: "任务-A", boardId: "board_default" } as never,
    ];
    store.commit(state("board_default", 3, [card("c1", "改动了任务材料")]), "编辑正文");
    vi.mocked(api.checkMaterialImpact).mockResolvedValueOnce({
      ok: true,
      checkId: "chk_1",
      stateVersion: 3,
      affected: [{ intentId: "A", title: "任务-A", materials: ["c1"], consequence: "暂停并保留进度" }],
      impactConfirmationRequired: true,
    } as never);

    const result = await store.prepareBoardForQuit();

    expect(result.ok).toBe(false);
    expect(result.detail).toMatch(/影响|确认/);
    expect(store.pendingImpact).not.toBeNull();
    expect(store.dirty).toBe(true);
    expect(api.saveBoardState).not.toHaveBeenCalled();
  });

  it("暂存的其他板面有未保存改动：不静默丢弃、不偷切板，提示先切回并保留本机候选", async () => {
    const store = useInteractiveStore();
    await store.load();
    vi.mocked(api.saveBoardState).mockClear();
    store.commit(state("board_default", 3, [card("c1", "A 未保存")]), "编辑 A 板");
    expect(store.dirty).toBe(true);
    expect(readPendingBoard("board_default"), "编辑排保存时已写本机候选恢复记录").not.toBeNull();

    const switched = await store.selectBoard("board_b");
    expect(switched.ok).toBe(true);
    expect(store.boardId).toBe("board_b");
    expect(store.dirty).toBe(false);

    const result = await store.prepareBoardForQuit();

    expect(result.ok).toBe(false);
    expect(result.detail).toContain("另一块板面");
    expect(result.detail).toContain("切回");
    expect(api.saveBoardState).not.toHaveBeenCalled();
    expect(store.boardId, "不偷切当前板面").toBe("board_b");
    expect(readPendingBoard("board_default"), "A 板本机候选记录必须保留").not.toBeNull();
  });

  it("暂存板面的在途保存：等待其真实落定成功后才放行（不误报、不丢改动）", async () => {
    const store = useInteractiveStore();
    await store.load();
    const gate = deferred<never>();
    vi.mocked(api.saveBoardState).mockImplementationOnce(() => gate.promise);
    store.commit(state("board_default", 3, [card("c1", "A 在途")]), "编辑 A 板");
    const savingA = store.saveNow();

    const switched = await store.selectBoard("board_b");
    expect(switched.ok).toBe(true);
    let settled = false;
    const preparation = store.prepareBoardForQuit().then((value) => {
      settled = true;
      return value;
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(settled, "A 板在途保存未完成前不应放行").toBe(false);

    gate.resolve(saved("board_default", 4, [card("c1", "A 在途")]));
    await savingA;
    const result = await preparation;
    expect(result).toEqual({ ok: true });
  });
});
