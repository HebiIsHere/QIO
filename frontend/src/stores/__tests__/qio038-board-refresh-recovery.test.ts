/**
 * QIO 0.3.8「成果卡自动同步」最后两个缺陷的定向回归测试（R1–R15）。
 *
 * 缺陷域（同一函数区域 stores/interactive.ts，只走公开动作断言）：
 *  - applyInteractiveBoardChanged / scheduleBoardRefresh / refreshBoardFromServer：
 *    自动刷新失败后没有任何恢复路径 —— 既没有有限自动重试，也会把失败过的
 *    board_version 记成「已见过」，于是后端重投完全相同的版本时被静默丢弃；
 *  - 单例去抖定时器跨板面共享：A 板等待刷新期间切到 B，B 的事件被吞掉；
 *    板面切换时在飞的旧读取也不得干扰新板面 / 同一板面的第二次刷新。
 *
 * 断言口径：
 *  - 请求次数 = api.fetchBoardState 的真实调用次数（按板面分别计数）；
 *  - 最终状态 = store.board.seq 与真实未删除卡片 id 集合；
 *  - 未处理 rejection = 本文件自己登记的 process unhandledRejection（自动刷新
 *    失败不得留下未处理的 Promise）。
 *
 * 全部用 fake timers 推进（vi.useFakeTimers + advanceTimersByTimeAsync + flushPromises），
 * 请求顺序用可手动 resolve/reject 的 Promise，不依赖机器速度、不做真实等待。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import * as api from "../../services/interactive";
import { cardDraftKey } from "../../interactive/drafts";
import type { BoardState } from "../../interactive/types";

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  fetchBoards: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  fetchVisibleRange: vi.fn(),
  previewMaterialImpact: vi.fn(),
  checkMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchIntents: vi.fn(),
  fetchAcceptance: vi.fn(),
  fetchUnderstanding: vi.fn(),
  retryUnderstanding: vi.fn(),
  fetchExecutions: vi.fn(),
  fetchIntentViews: vi.fn(),
  createIntents: vi.fn(),
  fetchDrafts: vi.fn(),
}));

vi.mock("../../services/api", () => ({
  api: {
    sendTurn: vi.fn(),
    getSessionContext: vi.fn(async () => ({ topic_id: "", messages: [] })),
    stopTurn: vi.fn(),
    saveDrafts: vi.fn(async () => ({})),
    getRuntimeState: vi.fn(async () => ({ instance_id: "i", revision: 1 })),
    getDevTasks: vi.fn(async () => ({ tasks: [] })),
    listDevAuthorizations: vi.fn(async () => ({ authorizations: [] })),
  },
}));

/**
 * 自动刷新失败留下的未处理 rejection：本文件自己登记一份，用于如实记录
 * 「失败后不是靠一个没人处理的 Promise 静默吞掉」。
 */
const unhandledRejections: unknown[] = [];
process.on("unhandledRejection", (reason) => {
  unhandledRejections.push(reason);
});

const NOW = "2026-12-13T00:00:00Z";
const BOARD_A = "board_a";
const BOARD_B = "board_b";
const DEFAULT_BOARD = "board_default";

type Store = ReturnType<typeof useInteractiveStore>;

function textCard(id: string, content: string): BoardState["cards"][number] {
  return {
    id,
    kind: "text",
    content,
    meta: {},
    x: 0,
    y: 0,
    w: 200,
    h: 120,
    checked: false,
    hidden: false,
    folded: false,
    bookmarked: false,
    deleted: false,
    createdAt: NOW,
    updatedAt: NOW,
  } as BoardState["cards"][number];
}

function boardState(boardId: string, seq: number, cards: BoardState["cards"]): BoardState {
  return { boardId, seq, updatedAt: NOW, cards, groups: [], links: [], selection: [] };
}

function payloadFor(
  boardId: string,
  seq: number,
  cards: BoardState["cards"],
  drafts: Record<string, string> = {},
): never {
  const state = boardState(boardId, seq, cards);
  return {
    board: { id: boardId, title: boardId },
    state,
    seq,
    baseline: null,
    submissions: [],
    drafts: { drafts, updatedAt: null },
  } as never;
}

function liveCardIds(store: Store): string[] {
  return (store.board?.cards ?? []).filter((card) => !card.deleted).map((card) => card.id);
}

function fetchCalls(): number {
  return vi.mocked(api.fetchBoardState).mock.calls.length;
}

function fetchCallsFor(boardId: string): number {
  return vi.mocked(api.fetchBoardState).mock.calls.filter((call) => String(call[0]) === boardId).length;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** 推进 fake timers 并清空微任务队列（200ms 覆盖 120ms 去抖）。 */
async function settle(ms = 200): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
  await flushPromises();
}

/**
 * 按固定步长推进 fake 时间，直到条件成立或超出上限。
 * 定时器时长由实现决定，测试只断言「有限时间内一定会做 / 一定不再做」。
 */
async function advanceUntil(
  predicate: () => boolean,
  totalMs = 5000,
  stepMs = 50,
): Promise<boolean> {
  let elapsed = 0;
  while (elapsed < totalMs) {
    if (predicate()) return true;
    await vi.advanceTimersByTimeAsync(stepMs);
    await flushPromises();
    elapsed += stepMs;
  }
  return predicate();
}

function emptyVisibleRange() {
  return { visibleRange: { cards: [], groups: [], links: [], selection: [], empty: true } };
}

let store: Store;

beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  vi.useFakeTimers();
  unhandledRejections.length = 0;
  setActivePinia(createPinia());
  store = useInteractiveStore();

  vi.mocked(api.fetchBoards).mockResolvedValue({
    boards: [
      { id: BOARD_A, title: "板面 A" },
      { id: BOARD_B, title: "板面 B" },
    ],
  } as never);
  vi.mocked(api.fetchBoardState).mockImplementation((async (id: string) =>
    payloadFor(String(id), 1, [])) as never);
  vi.mocked(api.saveBoardState).mockImplementation((async (id: string, candidate: BoardState) => ({
    ok: true,
    seq: Number(candidate?.seq ?? 0) + 1,
    savedAt: NOW,
    state: { ...candidate, boardId: id },
  })) as never);
  vi.mocked(api.saveDrafts).mockResolvedValue({ drafts: {}, updatedAt: NOW } as never);
  vi.mocked(api.fetchVisibleRange).mockResolvedValue(emptyVisibleRange() as never);
  vi.mocked(api.fetchIntents).mockResolvedValue({
    intents: [],
    conflicts: [],
    batchAvailable: false,
    recovery: { paused: [] },
  } as never);
  vi.mocked(api.fetchIntentViews).mockResolvedValue({ intents: [], source: "service" } as never);
  vi.mocked(api.fetchExecutions).mockResolvedValue({ executions: [] } as never);
  vi.mocked(api.fetchUnderstanding).mockResolvedValue({ understandings: [] } as never);
  vi.mocked(api.fetchAcceptance).mockResolvedValue({ acceptance: null } as never);
});

afterEach(() => {
  /**
   * 本文件自己登记未处理 rejection（Vitest 见到第二个 unhandledRejection 监听会
   * 认为「用户代码已处理」，所以必须由测试自己如实记录并断言）。
   */
  if (unhandledRejections.length > 0) {
    console.warn(
      "[baseline] 未处理 rejection × " +
        unhandledRejections.length +
        " @ " +
        String(expect.getState().currentTestName ?? "unknown"),
    );
  }
  vi.clearAllMocks();
  vi.useRealTimers();
  localStorage.clear();
});

describe("QIO 0.38 成果卡自动同步：自动刷新失败恢复与切板隔离", () => {
  it("R1 正常收到 version 6 → 自动采用 6，成果卡出现，请求 1 次", async () => {
    vi.mocked(api.fetchBoardState).mockResolvedValue(
      payloadFor(DEFAULT_BOARD, 6, [textCard("c6", "本轮成果卡")]) as never,
    );
    expect(store.boardId).toBe(DEFAULT_BOARD);

    expect(store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 })).toBe(true);
    await settle();

    expect(api.fetchBoardState, "一次新版本事件不应读多次").toHaveBeenCalledTimes(1);
    expect(api.fetchBoardState).toHaveBeenCalledWith(DEFAULT_BOARD);
    expect(store.board?.seq, "读取成功后板面没有采用 seq 6").toBe(6);
    expect(liveCardIds(store), "成果卡没有出现在当前板面").toContain("c6");
  });

  it("R2 两次读取都失败并耗尽自动重试后，重复投递完全相同的 version 6 仍能恢复", async () => {
    let attempts = 0;
    vi.mocked(api.fetchBoardState).mockImplementation((async () => {
      attempts += 1;
      if (attempts <= 2) throw new Error("读取板面失败 #" + attempts);
      return payloadFor(DEFAULT_BOARD, 6, [textCard("c6", "恢复后的成果卡")]);
    }) as never);

    expect(store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 })).toBe(true);
    await settle();
    expect.soft(api.fetchBoardState, "第一次读取没有发出").toHaveBeenCalledTimes(1);

    // 等「自动重试」也失败并耗尽（有限次：一共两次）
    await advanceUntil(() => fetchCalls() >= 2, 5000);
    await flushPromises();
    expect.soft(api.fetchBoardState, "第一次失败后没有自动重试（第二次读取没有发出）").toHaveBeenCalledTimes(2);
    expect.soft(vi.getTimerCount(), "自动重试耗尽后仍有待执行的定时器").toBe(0);
    expect.soft(store.board?.seq ?? 0, "两次读取都失败却宣布已读到板面").toBe(0);

    // 重复投递**完全相同**的 version 6：这一条必须有恢复能力（不被「已见过」吞掉）
    const replayed = store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 });
    expect(replayed, "失败过的 version 6 被重复投递时仍被判成「已处理」而丢弃").toBe(true);
    await settle(500);

    expect(api.fetchBoardState, "重复投递没有带来新的读取").toHaveBeenCalledTimes(3);
    expect(store.board?.seq, "重复投递后板面没有恢复到 seq 6").toBe(6);
    expect(liveCardIds(store), "重复投递后成果卡没有出现").toContain("c6");
  });

  it("R3 第一次读取失败后没有任何其他事件，仅推进定时器 → 有限自动重试成功（请求 2 次，seq=6）", async () => {
    let attempts = 0;
    vi.mocked(api.fetchBoardState).mockImplementation((async () => {
      attempts += 1;
      if (attempts === 1) throw new Error("第一次读取失败");
      return payloadFor(DEFAULT_BOARD, 6, [textCard("c6", "重试后的成果卡")]);
    }) as never);

    expect(store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 })).toBe(true);
    await settle();
    expect(api.fetchBoardState, "第一次读取没有发出").toHaveBeenCalledTimes(1);

    // 没有新事件，只让时间往前走：自动重试必须自己发生
    await advanceUntil(() => fetchCalls() >= 2, 5000);
    await flushPromises();

    expect(api.fetchBoardState, "第一次失败后没有有限自动重试").toHaveBeenCalledTimes(2);
    expect(store.board?.seq, "自动重试成功后没有采用 seq 6").toBe(6);
    expect(liveCardIds(store), "自动重试成功后成果卡没有出现").toContain("c6");
  });

  it("R4 请求持续失败 → 重试有限（请求总数 2 次），之后 5 秒不再增长，且没有未处理 rejection", async () => {
    vi.mocked(api.fetchBoardState).mockImplementation((async () => {
      throw new Error("读取板面持续失败");
    }) as never);

    expect(store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 })).toBe(true);
    await settle();

    await advanceUntil(() => fetchCalls() >= 2, 5000);
    await flushPromises();
    expect.soft(fetchCalls(), "持续失败时没有恰好自动重试一次（应为 2 次）").toBe(2);
    expect.soft(store.board?.seq ?? 0, "持续失败却宣布已读到板面").toBe(0);

    // 重试耗尽后：再过 5 秒也不许继续打服务端
    const callsAfterExhaustion = fetchCalls();
    await vi.advanceTimersByTimeAsync(5000);
    await flushPromises();
    expect(fetchCalls(), "重试耗尽后请求数又增长了（重试没有上限）").toBe(callsAfterExhaustion);
    expect.soft(fetchCalls(), "持续失败的请求总数不是 2 次（首次 + 一次自动重试）").toBe(2);
    expect(unhandledRejections, "自动刷新失败留下了未处理的 rejection").toEqual([]);
  });

  it("R5 成功采用 6 后重复 version 6 → 0 次额外请求", async () => {
    vi.mocked(api.fetchBoardState).mockResolvedValue(
      payloadFor(DEFAULT_BOARD, 6, [textCard("c6", "成果卡")]) as never,
    );
    store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 });
    await settle();
    expect(api.fetchBoardState).toHaveBeenCalledTimes(1);
    expect(store.board?.seq).toBe(6);

    const again = store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 });
    expect(again, "已成功采用的同一版本又被当成新事件").toBe(false);
    await settle(600);
    expect(api.fetchBoardState, "重复 version 6 又读了一次板面").toHaveBeenCalledTimes(1);
    expect(store.board?.seq).toBe(6);
  });

  it("R6 成功采用 6 后收到更旧的 version 5 → 0 次请求、seq 不回退", async () => {
    vi.mocked(api.fetchBoardState).mockResolvedValue(
      payloadFor(DEFAULT_BOARD, 6, [textCard("c6", "成果卡")]) as never,
    );
    store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 });
    await settle();
    expect(store.board?.seq).toBe(6);

    const older = store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 5 });
    expect(older, "迟到的旧版本被当成新事件").toBe(false);
    await settle(600);
    expect(api.fetchBoardState, "旧版本触发了额外读取").toHaveBeenCalledTimes(1);
    expect(store.board?.seq, "迟到的旧版本把板面版本回退了").toBe(6);
    expect(liveCardIds(store)).toContain("c6");
  });

  it("R7 120ms 内连续收到 6、7、8、8、7 → 合并为 1 次请求，最终 seq=8", async () => {
    vi.mocked(api.fetchBoardState).mockResolvedValue(
      payloadFor(DEFAULT_BOARD, 8, [textCard("c8", "最新成果卡")]) as never,
    );

    const results = [
      store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 }),
      store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 7 }),
      store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 8 }),
      store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 8 }),
      store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 7 }),
    ];
    expect(results, "同一批事件里新版本应被接受、重复 / 旧版本应被拒绝").toEqual([true, true, true, false, false]);

    await settle();
    expect(api.fetchBoardState, "一批事件没有被去抖合并成一次读取").toHaveBeenCalledTimes(1);
    expect(store.board?.seq, "合并读取后没有采用最新的 seq 8").toBe(8);
    expect(liveCardIds(store), "合并读取后最新成果卡没有出现").toContain("c8");
  });

  it("R8 A 板等待刷新期间切到 B：B 收到 version 2 能正常采用，且不再额外读取 A", async () => {
    let bState = payloadFor(BOARD_B, 1, [textCard("b1", "B 原有卡")]);
    vi.mocked(api.fetchBoardState).mockImplementation((async (id: string) => {
      if (String(id) === BOARD_B) return bState;
      return payloadFor(BOARD_A, 1, [textCard("a1", "A 原有卡")]);
    }) as never);

    await store.selectBoard(BOARD_A);
    expect(store.boardId).toBe(BOARD_A);
    expect(fetchCallsFor(BOARD_A), "前提：A 的初次读取已发生").toBe(1);

    // A 收到新版本 → 进入 120ms 去抖窗口，还没真正读取
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 6 })).toBe(true);

    // 去抖窗口内切到 B（B 的初次读取 seq=1）
    await store.selectBoard(BOARD_B);
    expect(store.boardId).toBe(BOARD_B);
    expect(store.board?.seq, "B 的初次读取没有落地").toBe(1);
    expect(fetchCallsFor(BOARD_A), "切到 B 后不应主动再读 A").toBe(1);

    // B 收到自己的新版本：不能被 A 的待执行刷新吞掉
    bState = payloadFor(BOARD_B, 2, [textCard("b1", "B 原有卡"), textCard("b2", "B 新成果卡")]);
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_B, board_version: 2 })).toBe(true);
    await settle(300);

    expect(store.boardId).toBe(BOARD_B);
    expect(store.board?.seq, "B 的新版本事件被 A 的待执行刷新吞掉（B 仍停在 1）").toBe(2);
    expect(liveCardIds(store), "B 的新成果卡没有出现").toContain("b2");
    expect(fetchCallsFor(BOARD_A), "切板后仍在额外读取 A").toBe(1);
  });

  it("R9 A 板请求飞行中切到 B：A 的迟到回执不影响 B 的内容与刷新状态", async () => {
    const lateA = deferred<never>();
    let aSeq = 1;
    vi.mocked(api.fetchBoardState).mockImplementation((async (id: string) => {
      if (String(id) === BOARD_A) return payloadFor(BOARD_A, aSeq, [textCard("a1", "A 原有卡")]);
      return payloadFor(BOARD_B, 1, [textCard("b1", "B 原有卡")]);
    }) as never);

    await store.selectBoard(BOARD_A);
    expect(fetchCallsFor(BOARD_A)).toBe(1);

    // A 触发一次刷新：请求挂起（飞行中）
    vi.mocked(api.fetchBoardState).mockImplementationOnce(() => lateA.promise);
    store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 5 });
    await settle(150);
    expect(fetchCallsFor(BOARD_A), "A 的自动刷新没有发出").toBe(2);

    // 请求飞行中切到 B
    await store.selectBoard(BOARD_B);
    expect(store.boardId).toBe(BOARD_B);
    expect(store.board?.seq).toBe(1);
    expect(liveCardIds(store)).toEqual(["b1"]);

    // A 的迟到回执落地：不许写进 B
    aSeq = 6;
    lateA.resolve(payloadFor(BOARD_A, 6, [textCard("a1", "A 原有卡"), textCard("a6", "A 迟到成果卡")]));
    await flushPromises();
    await settle(100);
    expect(store.boardId, "A 的迟到回执把当前板面切回了 A").toBe(BOARD_B);
    expect(store.board?.seq, "A 的迟到回执写进了 B 的版本").toBe(1);
    expect(liveCardIds(store), "A 的迟到回执把 A 的卡片写进了 B").toEqual(["b1"]);

    // B 自己的新版本仍能正常采用
    vi.mocked(api.fetchBoardState).mockImplementation((async (id: string) =>
      String(id) === BOARD_B
        ? payloadFor(BOARD_B, 2, [textCard("b1", "B 原有卡"), textCard("b2", "B 新成果卡")])
        : payloadFor(BOARD_A, 6, [textCard("a1", "A 原有卡")])) as never);
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_B, board_version: 2 })).toBe(true);
    await settle(300);
    expect(store.board?.seq, "A 的迟到回执影响了 B 的刷新（B 没有采用 version 2）").toBe(2);
    expect(liveCardIds(store)).toContain("b2");
  });

  it("R10 读取 6 期间收到 7，首次返回 6 → 自动补读，最终 seq=7，请求 2 次", async () => {
    const first = deferred<never>();
    let calls = 0;
    vi.mocked(api.fetchBoardState).mockImplementation((async () => {
      calls += 1;
      if (calls === 1) return first.promise;
      return payloadFor(DEFAULT_BOARD, 7, [textCard("c7", "version 7 成果卡")]);
    }) as never);

    store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 });
    await settle();
    expect(calls, "第一次读取没有发出").toBe(1);

    // 读取 6 还在飞时收到 7
    expect(store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 7 })).toBe(true);
    await settle();
    first.resolve(payloadFor(DEFAULT_BOARD, 6, [textCard("c6", "version 6 成果卡")]));
    await flushPromises();
    await advanceUntil(() => calls >= 2, 2000);
    await flushPromises();
    await settle(300);

    expect(calls, "首次返回 6 后没有自动补读 version 7").toBe(2);
    expect(store.board?.seq, "补读后没有采用最新的 seq 7").toBe(7);
    expect(liveCardIds(store), "version 7 的成果卡没有出现").toContain("c7");
  });

  it("R11 读取 6 期间收到 7，首次直接返回 7 → 无额外重复读取，请求 1 次", async () => {
    const first = deferred<never>();
    let calls = 0;
    vi.mocked(api.fetchBoardState).mockImplementation((async () => {
      calls += 1;
      if (calls === 1) return first.promise;
      return payloadFor(DEFAULT_BOARD, 7, [textCard("c7", "version 7 成果卡")]);
    }) as never);

    store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 6 });
    await settle();
    expect(calls).toBe(1);

    expect(store.applyInteractiveBoardChanged({ board_id: DEFAULT_BOARD, board_version: 7 })).toBe(true);
    // 首次读取直接带着 version 7 的正文回来
    first.resolve(payloadFor(DEFAULT_BOARD, 7, [textCard("c7", "version 7 成果卡")]));
    await flushPromises();
    await settle(2000);

    expect(calls, "首次已返回 7，却又发了一次重复读取").toBe(1);
    expect(store.board?.seq, "首次返回 7 却没有采用").toBe(7);
    expect(liveCardIds(store)).toContain("c7");
  });

  it("R12 纯对话模式（从未读过板面）收到 TURN_END → 0 次板面读取", async () => {
    expect(store.board, "前提：这块板面从未读过").toBeNull();
    const applied = store.applyInteractiveBoardChanged({ reason: "turn_end" });
    expect(applied, "从未读过的板面不应为 TURN_END 安排读取").toBe(false);
    await settle(1000);
    expect(api.fetchBoardState, "对话模式因为 TURN_END 去读了从未打开的板面").not.toHaveBeenCalled();
  });

  it("R13 自动刷新时存在未保存草稿 → 刷新后草稿与正在编辑内容保留", async () => {
    vi.mocked(api.fetchBoardState).mockImplementationOnce((async () =>
      payloadFor(BOARD_A, 1, [textCard("c1", "正式正文")])) as never);
    await store.selectBoard(BOARD_A);
    expect(store.board?.seq).toBe(1);

    const key = cardDraftKey("c1");
    store.setDraft(key, "用户正在编辑、还没保存的草稿");
    expect(store.draftFor(key)).toBe("用户正在编辑、还没保存的草稿");
    expect(store.hasCardDraft("c1"), "前提：草稿已进入 store").toBe(true);

    vi.mocked(api.fetchBoardState).mockResolvedValueOnce(
      payloadFor(BOARD_A, 6, [textCard("c1", "正式正文"), textCard("c6", "新成果卡")]) as never,
    );
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 6 })).toBe(true);
    await settle(200);

    expect(store.board?.seq, "自动刷新没有落地").toBe(6);
    expect(liveCardIds(store)).toContain("c6");
    expect(store.draftFor(key), "自动刷新把正在编辑的未保存草稿冲掉了").toBe("用户正在编辑、还没保存的草稿");
    expect(store.drafts[key], "草稿集合里已经没有正在编辑的内容").toBe("用户正在编辑、还没保存的草稿");
    expect(liveCardIds(store), "正在编辑的那张卡被刷新删掉了").toContain("c1");
  });

  it("R14 A→B→A 快速切板：第一次 A 的迟到任务不干扰第二次 A 的刷新（A 收到 version 6 正常采用）", async () => {
    const lateOldA = deferred<never>();
    let aPayload = payloadFor(BOARD_A, 1, [textCard("a1", "A 原有卡")]);
    vi.mocked(api.fetchBoardState).mockImplementation((async (id: string) => {
      if (String(id) === BOARD_B) return payloadFor(BOARD_B, 1, [textCard("b1", "B 原有卡")]);
      return aPayload;
    }) as never);

    await store.selectBoard(BOARD_A);
    expect(fetchCallsFor(BOARD_A)).toBe(1);

    // 第一次 A 的刷新：请求飞行中（迟到的旧读取）
    vi.mocked(api.fetchBoardState).mockImplementationOnce(() => lateOldA.promise);
    store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 5 });
    await settle(150);
    expect(fetchCallsFor(BOARD_A), "第一次 A 的刷新没有发出").toBe(2);

    // 快速 A → B → A
    await store.selectBoard(BOARD_B);
    await store.selectBoard(BOARD_A);
    expect(store.boardId).toBe(BOARD_A);
    expect(store.board?.seq, "回到 A 后没有读到 A 自己的事实").toBe(1);

    // 第一次 A 的迟到回执现在才落地：不许把板面退回旧内容
    lateOldA.resolve(payloadFor(BOARD_A, 5, [textCard("a1", "A 原有卡"), textCard("a5", "A 旧成果卡")]));
    await flushPromises();
    await settle(200);
    expect(store.board?.seq, "第一次 A 的迟到任务把板面回退成了旧版本").toBe(1);
    expect(liveCardIds(store), "第一次 A 的迟到任务把旧卡片塞进了板面").not.toContain("a5");

    // 切回来之后 A 收到 version 6：第二次刷新必须能正常采用
    aPayload = payloadFor(BOARD_A, 6, [textCard("a1", "A 原有卡"), textCard("a6", "A 新成果卡")]);
    expect(
      store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 6 }),
      "回到 A 后 version 6 被第一次 A 的旧任务挡住",
    ).toBe(true);
    await settle(300);
    expect(store.board?.seq, "第一次 A 的旧任务干扰了第二次 A 的刷新（没有采用 seq 6）").toBe(6);
    expect(liveCardIds(store), "第二次 A 的刷新没有拿到新成果卡").toContain("a6");
  });

  it("R15 目标 version 6 但读取结果仍是 seq 5 → 不得标记完成；重复投递 version 6 能恢复", async () => {
    let aPayload = payloadFor(BOARD_A, 5, [textCard("c5", "旧成果卡")]);
    vi.mocked(api.fetchBoardState).mockImplementation((async () => aPayload) as never);

    await store.selectBoard(BOARD_A);
    expect(store.board?.seq, "前提：当前板面 seq=5").toBe(5);
    expect(fetchCallsFor(BOARD_A)).toBe(1);

    // 收到目标 version 6，但服务端这次读回来仍是 seq 5
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 6 })).toBe(true);
    await settle(300);
    expect(fetchCallsFor(BOARD_A), "目标版本 6 没有触发读取").toBe(2);
    expect(store.board?.seq, "读取结果仍是 5，板面却被改成了别的版本").toBe(5);
    expect(liveCardIds(store), "seq 5 的读取却出现了 version 6 才有的卡片").not.toContain("c6");

    // 服务端真正到达 6 后，后端会重投同一个 version 6：必须还能恢复
    aPayload = payloadFor(BOARD_A, 6, [textCard("c5", "旧成果卡"), textCard("c6", "迟到的成果卡")]);
    const replayed = store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 6 });
    expect(replayed, "没读到 6 就把 version 6 标记成「已完成」，重投递被丢弃").toBe(true);
    await settle(300);

    expect(fetchCallsFor(BOARD_A), "重复投递 version 6 没有带来新读取").toBe(3);
    expect(store.board?.seq, "重复投递后板面仍停在 seq 5").toBe(6);
    expect(liveCardIds(store), "重复投递后成果卡没有出现").toContain("c6");
  });

  /**
   * R16（集成评审后补充）：无版本信号（TURN_END 兜底）失败后也要有同一条有界重试路径，
   * 不能只给带版本的事件加自动重试。
   */
  it("R16 补充：TURN_END 兜底读取失败也有一次有限重试（无版本信号同样适用）", async () => {
    let aPayload = payloadFor(BOARD_A, 1, [textCard("c1", "原有卡")]);
    vi.mocked(api.fetchBoardState).mockImplementation((async () => aPayload) as never);
    await store.selectBoard(BOARD_A);
    expect(store.board?.seq).toBe(1);
    expect(fetchCallsFor(BOARD_A)).toBe(1);

    let attempts = 0;
    vi.mocked(api.fetchBoardState).mockImplementation((async () => {
      attempts += 1;
      if (attempts === 1) throw new Error("TURN_END 兜底读取失败");
      aPayload = payloadFor(BOARD_A, 2, [textCard("c1", "原有卡"), textCard("c2", "兜底补读成果卡")]);
      return aPayload;
    }) as never);

    expect(store.applyInteractiveBoardChanged({ reason: "turn_end" })).toBe(true);
    await settle();
    expect(fetchCallsFor(BOARD_A), "TURN_END 兜底读取没有发出").toBe(2);

    // 没有新的 TURN_END / 版本事件：只推进时间，必须自动重试一次并落地
    await advanceUntil(() => fetchCallsFor(BOARD_A) >= 3, 5000);
    await flushPromises();
    expect(fetchCallsFor(BOARD_A), "无版本信号失败后没有自动重试").toBe(3);
    expect(store.board?.seq, "兜底重试成功后没有采用 seq 2").toBe(2);
    expect(liveCardIds(store), "兜底重试成功后成果卡没有出现").toContain("c2");
  });
});
