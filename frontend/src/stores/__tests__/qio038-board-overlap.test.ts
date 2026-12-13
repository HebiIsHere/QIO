/**
 * QIO 0.38 专项：自动刷新读取与业务读取并发时「新版本被吞」的覆盖测试（R17–R25）。
 *
 * 缺陷域（只走公开 store 动作，不碰内部读取计数 / 定时器数量）：
 * 板面 A 已读到 seq 5 →
 *   1) 版本 6 事件 → 120ms 去抖后自动刷新 GET-1；
 *   2) 业务调用 store.load()（或 store.refreshBoardFromServer()）→ 并发 GET-2；
 *   3) 两次读取都返回前，又收到版本 7 通知 / TURN_END；
 *   4) GET-1 先返回 6（被 GET-2 的读取代次取代），GET-2 返回 6（被采纳）。
 * 当前基线在这里停在 seq=6、共 2 次请求，且不再补读 —— 因为自动刷新任务在 GET-1 落定时
 * 看到「已采纳版本 5 < 目标 6」，判定为服务器暂时落后就退出；等 GET-2 之后采纳 6 时，
 * 待读的版本 7 再没有人检查。正确行为是：待读的新版本仍未覆盖时必须再补读一次
 * （最终 seq=7、共 3 次请求；第三次只在新更新没有被前两次读取覆盖时发生）。
 *
 * 断言口径：
 * - 请求次数 = api.fetchBoardState 的真实调用次数（按板面分别计数）；
 * - 最终版本 = store.board.seq（公开状态），外加真实卡片集合；
 * - 初始化 = 真实执行一次 selectBoard()/load() 读到 seq 5，并用「同版本事件被去重」
 *   证明 adopted 版本确实是 5；随后清空 mock 调用计数；
 * - 两次读取用可手动 resolve 的 Promise（delayedRead）表示，时间全部用 fake timers 推进；
 * - 不使用 vi.getTimerCount()、不读 store 内部变量：只依赖公开 API 与 mock 的 api。
 *
 * 基线（870cdc65）预期：R17、R18、R19、R22、R24、R25 失败（停在 6 / 2 次）；
 * R20 必须通过（GET-2 已带回 7，不得多读）；R21、R23 记录实测结果。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import * as api from "../../services/interactive";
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

const NOW = "2026-12-13T00:00:00Z";
const BOARD_A = "board_a";
const BOARD_B = "board_b";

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

/** 与既有 qio038 测试相同的响应形状（board / state / seq / baseline / submissions / drafts）。 */
function payloadFor(boardId: string, seq: number, cards: BoardState["cards"]): never {
  return {
    board: { id: boardId, title: boardId },
    state: boardState(boardId, seq, cards),
    seq,
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: null },
  } as never;
}

/** 一次真实发出、由测试手动 resolve 的 GET /api/interactive/boards/{id}。 */
interface PendingRead {
  index: number;
  boardId: string;
  resolve: (payload: never) => void;
  reject: (error: unknown) => void;
}

let store: Store;

function totalBoardCalls(): number {
  return vi.mocked(api.fetchBoardState).mock.calls.length;
}

function boardCalls(boardId: string): number {
  return vi.mocked(api.fetchBoardState).mock.calls.filter((call) => String(call[0]) === boardId).length;
}

function liveCardIds(): string[] {
  return (store.board?.cards ?? []).filter((card) => !card.deleted).map((card) => card.id);
}

/** 把 fetchBoardState 换成「每次调用都挂起、由测试决定何时返回什么」的实现。 */
function installDelayedBoardReads(): PendingRead[] {
  const queue: PendingRead[] = [];
  vi.mocked(api.fetchBoardState).mockImplementation((((id: string) =>
    new Promise<never>((resolve, reject) => {
      queue.push({ index: queue.length, boardId: String(id), resolve, reject });
    })) as never));
  return queue;
}

/** resolve 第 index 次读取；不存在时返回 false（用于补读没有发生的情形，让后续断言如实报告）。 */
function resolveRead(queue: PendingRead[], index: number, payload: never): boolean {
  const read = queue[index];
  if (!read) return false;
  read.resolve(payload);
  return true;
}

function readsFor(queue: PendingRead[], boardId: string): PendingRead[] {
  return queue.filter((read) => read.boardId === boardId);
}

/** 推进 fake timers 并清空微任务队列。 */
async function settle(ms = 200): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms);
  await flushPromises();
}

/** 按固定步长推进 fake 时间，直到条件成立或超出上限（不假设实现用多长的定时器）。 */
async function advanceUntil(predicate: () => boolean, totalMs = 3000, stepMs = 50): Promise<boolean> {
  let elapsed = 0;
  while (elapsed < totalMs) {
    if (predicate()) return true;
    await vi.advanceTimersByTimeAsync(stepMs);
    await flushPromises();
    elapsed += stepMs;
  }
  return predicate();
}

/**
 * 真实初始化到「板面 A、已采用 seq 5」：
 * - selectBoard() 真正走一次 load()（用 mock 的 fetchBoardState 返回 5）；
 * - 同版本事件必须被去重，证明 adopted 版本是 5（不是伪造的内部状态）；
 * - 随后清空 mock 调用计数，并换成 delayedRead。
 */
async function bootAtVersion5(): Promise<PendingRead[]> {
  vi.mocked(api.fetchBoardState).mockResolvedValueOnce(
    payloadFor(BOARD_A, 5, [textCard("a5", "版本 5 的卡")]) as never,
  );
  await store.selectBoard(BOARD_A);
  expect(store.boardId, "初始化后当前板面应是 A").toBe(BOARD_A);
  expect(store.board?.seq, "初始化必须真的执行加载并读到 seq 5").toBe(5);
  expect(
    store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 5 }),
    "初始化后 adopted 版本应为 5：同版本事件必须被判成已处理",
  ).toBe(false);
  await flushPromises();
  vi.mocked(api.fetchBoardState).mockClear();
  expect(totalBoardCalls(), "初始化读取之后的 mock 调用计数应已清零").toBe(0);
  return installDelayedBoardReads();
}

/** 版本 6 事件 → 120ms 去抖后的 GET-1（真实发出、挂起）。 */
async function fireVersion6AndWaitForFirstRead(reads: PendingRead[]): Promise<void> {
  expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 6 })).toBe(true);
  const issued = await advanceUntil(() => totalBoardCalls() >= 1, 1500);
  expect(issued, "版本 6 事件没有触发自动刷新读取").toBe(true);
  expect(totalBoardCalls(), "版本 6 事件应只发出一读").toBe(1);
  expect(reads.length, "自动刷新读取没有进入 delayedRead 队列").toBe(1);
  expect(reads[0]?.boardId).toBe(BOARD_A);
}

/** 业务读取 GET-2 与 GET-1 并发（load() 或 refreshBoardFromServer()）。 */
async function startBusinessReadThroughLoad(): Promise<void> {
  void store.load().catch(() => {
    /* load() 自己吞掉读取失败；这里只避免未处理的 rejection */
  });
  await flushPromises();
}

beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  vi.useFakeTimers();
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
  vi.mocked(api.fetchVisibleRange).mockResolvedValue({
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: true },
  } as never);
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
  vi.clearAllMocks();
  vi.useRealTimers();
  localStorage.clear();
});

describe("QIO 0.38 自动刷新与业务读取并发：新版本不得被吞", () => {
  it("R17 两次并发读取期间收到版本 7；GET-1、GET-2 都返回 6 → 必须补读一次，最终 seq=7、共 3 次", async () => {
    const reads = await bootAtVersion5();

    // 1) 版本 6 事件 → 去抖后 GET-1（挂起）
    await fireVersion6AndWaitForFirstRead(reads);

    // 2) 业务调用 load() → 并发 GET-2（挂起）
    await startBusinessReadThroughLoad();
    expect(totalBoardCalls(), "load() 没有发出并发的第二次读取").toBe(2);

    // 3) 两次读取都返回前，版本 7 到达
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 })).toBe(true);

    // 4) GET-1 先返回 6：它已被后发出的 GET-2 取代，不得改动板面
    expect(resolveRead(reads, 0, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never)).toBe(true);
    await flushPromises();
    expect.soft(store.board?.seq ?? 0, "被读取代次取代的 GET-1 不应改动板面").toBe(5);

    // 5) GET-2 返回 6：被采纳
    expect(resolveRead(reads, 1, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never)).toBe(true);
    await flushPromises();
    expect.soft(store.board?.seq ?? 0, "GET-2 采纳 6 之后的板面版本").toBe(6);

    // 6) 版本 7 还没有被任何一次读取覆盖：必须再补读一次
    await advanceUntil(() => totalBoardCalls() >= 3, 3000);
    if (resolveRead(reads, 2, payloadFor(BOARD_A, 7, [textCard("a7", "版本 7 的卡")]) as never)) {
      await flushPromises();
    }
    await settle(300);

    expect.soft(totalBoardCalls(), `R17 读取次数（实际 ${totalBoardCalls()} 次）`).toBe(3);
    expect(store.board?.seq ?? 0, `R17 最终 seq（实际 ${store.board?.seq ?? 0}，读取 ${totalBoardCalls()} 次）`).toBe(7);
    expect(liveCardIds(), "R17 最终板面必须包含版本 7 的卡").toContain("a7");
  });

  it("R18 两次并发读取期间只收到 TURN_END；第三次读取返回 7 → 最终 seq=7、共 3 次", async () => {
    const reads = await bootAtVersion5();
    await fireVersion6AndWaitForFirstRead(reads);
    await startBusinessReadThroughLoad();
    expect(totalBoardCalls()).toBe(2);

    // 只收到 TURN_END（无版本兜底），且发生在两次读取返回前
    expect(store.applyInteractiveBoardChanged({ reason: "turn_end" }), "TURN_END 兜底未被接受").toBe(true);

    // GET-1 先返回 6（被取代），GET-2 返回 6（被采纳）
    resolveRead(reads, 0, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    resolveRead(reads, 1, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    expect.soft(store.board?.seq ?? 0, "GET-2 采纳 6 之后的板面版本").toBe(6);

    await advanceUntil(() => totalBoardCalls() >= 3, 3000);
    if (resolveRead(reads, 2, payloadFor(BOARD_A, 7, [textCard("a7", "版本 7 的卡")]) as never)) {
      await flushPromises();
    }
    await settle(300);

    expect.soft(totalBoardCalls(), `R18 读取次数（实际 ${totalBoardCalls()} 次）`).toBe(3);
    expect(store.board?.seq ?? 0, `R18 最终 seq（实际 ${store.board?.seq ?? 0}，读取 ${totalBoardCalls()} 次）`).toBe(7);
    expect(liveCardIds()).toContain("a7");
  });

  it("R19 同时收到版本 7 与 TURN_END；第三次返回 7 → 合并为一次补读、seq=7、共 3 次", async () => {
    const reads = await bootAtVersion5();
    await fireVersion6AndWaitForFirstRead(reads);
    await startBusinessReadThroughLoad();
    expect(totalBoardCalls()).toBe(2);

    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 })).toBe(true);
    expect(store.applyInteractiveBoardChanged({ reason: "turn_end" })).toBe(true);

    resolveRead(reads, 0, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    resolveRead(reads, 1, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    expect.soft(store.board?.seq ?? 0, "GET-2 采纳 6 之后的板面版本").toBe(6);

    await advanceUntil(() => totalBoardCalls() >= 3, 3000);
    if (resolveRead(reads, 2, payloadFor(BOARD_A, 7, [textCard("a7", "版本 7 的卡")]) as never)) {
      await flushPromises();
    }
    await settle(300);

    expect.soft(totalBoardCalls(), `R19 读取次数（实际 ${totalBoardCalls()} 次）`).toBe(3);
    expect(store.board?.seq ?? 0, `R19 最终 seq（实际 ${store.board?.seq ?? 0}，读取 ${totalBoardCalls()} 次）`).toBe(7);
    expect(liveCardIds()).toContain("a7");
  });

  it("R20 GET-2 返回 7 → 新版本已被覆盖，不得多读：seq=7、共 2 次", async () => {
    const reads = await bootAtVersion5();
    await fireVersion6AndWaitForFirstRead(reads);
    await startBusinessReadThroughLoad();
    expect(totalBoardCalls()).toBe(2);

    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 })).toBe(true);

    // GET-1 先返回 6（被取代）；GET-2 直接带回 7（被采纳）
    resolveRead(reads, 0, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    resolveRead(reads, 1, payloadFor(BOARD_A, 7, [textCard("a7", "版本 7 的卡")]) as never);
    await flushPromises();

    // 给补读留足机会：新版本 7 已被采纳，任何额外读取都是多余
    await settle(3000);

    expect.soft(totalBoardCalls(), `R20 读取次数（实际 ${totalBoardCalls()} 次，必须仍是 2 次）`).toBe(2);
    expect(store.board?.seq ?? 0, `R20 最终 seq（实际 ${store.board?.seq ?? 0}，读取 ${totalBoardCalls()} 次）`).toBe(7);
    expect(liveCardIds()).toContain("a7");
  });

  it("R21 GET-2 先返回 6、GET-1 后返回 6 → 补读 7、过程中不回退、共 3 次", async () => {
    const reads = await bootAtVersion5();
    await fireVersion6AndWaitForFirstRead(reads);
    await startBusinessReadThroughLoad();
    expect(totalBoardCalls()).toBe(2);

    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 })).toBe(true);

    // 顺序与 R17 相反：GET-2 先返回 6 并被采纳
    resolveRead(reads, 1, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    const seqAfterSecondRead = store.board?.seq ?? 0;
    expect.soft(seqAfterSecondRead, "并发的业务读取返回 6 后没有采用").toBe(6);

    // GET-1 后返回 6：被取代，不得把板面回退
    resolveRead(reads, 0, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    expect.soft(store.board?.seq ?? 0, "迟到的 GET-1 把板面回退了").toBeGreaterThanOrEqual(seqAfterSecondRead);

    await advanceUntil(() => totalBoardCalls() >= 3, 3000);
    if (resolveRead(reads, 2, payloadFor(BOARD_A, 7, [textCard("a7", "版本 7 的卡")]) as never)) {
      await flushPromises();
    }
    await settle(300);

    expect.soft(totalBoardCalls(), `R21 读取次数（实际 ${totalBoardCalls()} 次）`).toBe(3);
    expect(store.board?.seq ?? 0, `R21 最终 seq（实际 ${store.board?.seq ?? 0}，读取 ${totalBoardCalls()} 次）`).toBe(7);
    expect(liveCardIds()).toContain("a7");
  });

  it("R22 并发由 store.refreshBoardFromServer() 产生 → 同样补读到 7、共 3 次", async () => {
    const reads = await bootAtVersion5();
    await fireVersion6AndWaitForFirstRead(reads);

    // 不经过 load()：用公开的 refreshBoardFromServer() 发出第二次读取
    void store.refreshBoardFromServer(BOARD_A).catch(() => {
      /* 读取失败由调用方处理；这里只避免未处理的 rejection */
    });
    await flushPromises();
    expect(totalBoardCalls(), "refreshBoardFromServer() 没有发出并发的第二次读取").toBe(2);

    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 })).toBe(true);

    resolveRead(reads, 0, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    resolveRead(reads, 1, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    expect.soft(store.board?.seq ?? 0, "并发的 refreshBoardFromServer() 采纳 6 之后的板面版本").toBe(6);

    await advanceUntil(() => totalBoardCalls() >= 3, 3000);
    if (resolveRead(reads, 2, payloadFor(BOARD_A, 7, [textCard("a7", "版本 7 的卡")]) as never)) {
      await flushPromises();
    }
    await settle(300);

    expect.soft(totalBoardCalls(), `R22 读取次数（实际 ${totalBoardCalls()} 次）`).toBe(3);
    expect(store.board?.seq ?? 0, `R22 最终 seq（实际 ${store.board?.seq ?? 0}，读取 ${totalBoardCalls()} 次）`).toBe(7);
    expect(liveCardIds()).toContain("a7");
  });

  it("R23 并发等待期间切到 B：不额外读取 A、B 正常、B 不被 A 的迟到响应覆盖", async () => {
    const reads = await bootAtVersion5();
    await fireVersion6AndWaitForFirstRead(reads);
    await startBusinessReadThroughLoad();
    expect(boardCalls(BOARD_A), "A 的并发读取次数").toBe(2);

    // A 又收到版本 7（本应触发补读），随后立刻切到 B
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 })).toBe(true);
    const selectB = store.selectBoard(BOARD_B);
    await flushPromises();
    expect(store.boardId, "切到 B 后当前板面应立刻是 B").toBe(BOARD_B);

    const bReads = readsFor(reads, BOARD_B);
    expect(bReads.length, "切到 B 后没有读取 B").toBe(1);
    bReads[0].resolve(payloadFor(BOARD_B, 1, [textCard("b1", "B 原有卡")]) as never);
    await selectB;
    expect(store.board?.seq, "B 的初次读取没有落地").toBe(1);
    expect(liveCardIds(), "B 的初次读取内容不对").toEqual(["b1"]);

    // A 的两次迟到响应（含版本 7 的内容）此时才返回：都不许写进 B，也不许因此再读 A
    resolveRead(reads, 0, payloadFor(BOARD_A, 7, [textCard("a7", "A 迟到卡")]) as never);
    resolveRead(reads, 1, payloadFor(BOARD_A, 7, [textCard("a7", "A 迟到卡")]) as never);
    await flushPromises();
    await settle(1000);

    expect(store.boardId, "A 的迟到响应把当前板面切回了 A").toBe(BOARD_B);
    expect(store.board?.seq, `B 的内容被 A 的迟到响应覆盖（实际 seq ${store.board?.seq ?? 0}）`).toBe(1);
    expect(liveCardIds(), "B 的卡片被 A 的迟到响应写入").toEqual(["b1"]);
    expect(boardCalls(BOARD_A), `切到 B 后又读取了 A（实际 A 共 ${boardCalls(BOARD_A)} 次）`).toBe(2);

    // B 自己的新版本仍能正常刷新（证明 A 的遗留状态没有阻塞 B）
    const bReadsBefore = readsFor(reads, BOARD_B).length;
    const bCallsBefore = boardCalls(BOARD_B);
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_B, board_version: 2 })).toBe(true);
    const bRefreshIssued = await advanceUntil(() => boardCalls(BOARD_B) > bCallsBefore, 2000);
    expect(bRefreshIssued, "B 自己的版本 2 事件没有触发 B 的读取").toBe(true);
    const bSecond = readsFor(reads, BOARD_B)[bReadsBefore];
    expect(bSecond, "B 的刷新读取没有进入 delayedRead 队列").toBeDefined();
    bSecond.resolve(payloadFor(BOARD_B, 2, [textCard("b1", "B 原有卡"), textCard("b2", "B 新成果卡")]) as never);
    await flushPromises();
    await settle(300);
    expect(boardCalls(BOARD_B), "B 自己的刷新读取次数").toBe(2);
    expect(boardCalls(BOARD_A), `B 刷新时又读取了 A（实际 A 共 ${boardCalls(BOARD_A)} 次）`).toBe(2);
    expect(store.board?.seq ?? 0, `B 自己的新版本没有采用（实际 seq ${store.board?.seq ?? 0}）`).toBe(2);
    expect(liveCardIds()).toContain("b2");
  });

  it("R24 补读持续返回旧版本 6 → 请求有界（不超过 3 次）不循环；随后版本 7 事件仍能恢复（第 4 次）", async () => {
    const reads = await bootAtVersion5();
    await fireVersion6AndWaitForFirstRead(reads);
    await startBusinessReadThroughLoad();
    expect(totalBoardCalls()).toBe(2);

    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 })).toBe(true);
    resolveRead(reads, 0, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    resolveRead(reads, 1, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();

    // 补读发生，但服务端仍只给 6
    await advanceUntil(() => totalBoardCalls() >= 3, 3000);
    if (resolveRead(reads, 2, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never)) {
      await flushPromises();
    }
    // 陈旧补读之后必须停下：再推进 5 秒也不许无限补读
    await settle(5000);

    expect.soft(totalBoardCalls(), `R24 陈旧补读后的读取次数（实际 ${totalBoardCalls()} 次，要求 ≤3）`).toBeLessThanOrEqual(3);
    expect.soft(store.board?.seq ?? 0, "R24 陈旧补读不应把板面改到别的版本").toBe(6);

    // 再来一次真实的版本 7 事件：必须走第 4 次读取并最终到达 7
    const replayed = store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 });
    expect(replayed, "陈旧的待读版本 7 让同一版本的重投递被丢弃").toBe(true);
    await advanceUntil(() => totalBoardCalls() >= 4, 3000);
    if (resolveRead(reads, 3, payloadFor(BOARD_A, 7, [textCard("a7", "版本 7 的卡")]) as never)) {
      await flushPromises();
    }
    await settle(300);

    expect.soft(totalBoardCalls(), `R24 恢复后的读取次数（实际 ${totalBoardCalls()} 次）`).toBe(4);
    expect(store.board?.seq ?? 0, `R24 最终 seq（实际 ${store.board?.seq ?? 0}，读取 ${totalBoardCalls()} 次）`).toBe(7);
    expect(liveCardIds()).toContain("a7");
  });

  it("R25 多个新版本与多个 TURN_END 连续到达 → 合并补读（恰好 3 次）、第三次已返回最新版本时不得再读第 4 次", async () => {
    const reads = await bootAtVersion5();
    await fireVersion6AndWaitForFirstRead(reads);
    await startBusinessReadThroughLoad();
    expect(totalBoardCalls()).toBe(2);

    // 连续到达：7、8、TURN_END、9、TURN_END
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 7 })).toBe(true);
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 8 })).toBe(true);
    expect(store.applyInteractiveBoardChanged({ reason: "turn_end" })).toBe(true);
    expect(store.applyInteractiveBoardChanged({ board_id: BOARD_A, board_version: 9 })).toBe(true);
    expect(store.applyInteractiveBoardChanged({ reason: "turn_end" })).toBe(true);

    resolveRead(reads, 0, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();
    resolveRead(reads, 1, payloadFor(BOARD_A, 6, [textCard("a6", "版本 6 的卡")]) as never);
    await flushPromises();

    await advanceUntil(() => totalBoardCalls() >= 3, 3000);
    // 补读一次即覆盖到最新版本 9：第三次读取已带回最新版本，此后不得再发第 4 次
    resolveRead(reads, 2, payloadFor(BOARD_A, 9, [textCard("a9", "版本 9 的卡")]) as never);
    await flushPromises();
    expect(totalBoardCalls(), `R25 读取次数（实际 ${totalBoardCalls()} 次，应恰好 3 次）`).toBe(3);
    expect(reads.length, `R25 读取队列（实际 ${reads.length} 次，应恰好 3 次）`).toBe(3);

    // 再推进 3 秒：第三次已返回最新版本 9、本批补读额度已用尽，不得出现第 4 次请求
    await settle(3000);
    expect(
      totalBoardCalls(),
      `R25 第三次已返回最新版本 9，却又发了第 4 次请求（实际 ${totalBoardCalls()} 次）`,
    ).toBe(3);
    expect(reads.length, `R25 推进时间后出现了第 4 次读取（实际 ${reads.length} 次）`).toBe(3);

    expect(store.board?.seq ?? 0, `R25 最终 seq（实际 ${store.board?.seq ?? 0}，读取 ${totalBoardCalls()} 次）`).toBe(9);
    expect(liveCardIds(), "R25 最终板面必须采用最新版本 9 的内容").toContain("a9");
  });
});
