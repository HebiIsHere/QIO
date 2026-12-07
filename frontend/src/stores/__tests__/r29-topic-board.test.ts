/**
 * R29-A 定向测试：话题—板绑定与前端板面解析（契约 docs/multi-board-20261207-contract.md §2.4）。
 *
 * 锁死的行为（只通过 store 公开动作驱动）：
 * - `bindToTopic` / `selectTopicBoard`：resolveTopicBoard → selectBoard，成功后 topicId 是真实话题；
 * - 解析失败只改自己的绑定状态，当前板面 / 内容 / 保存状态一概不动；
 * - A→B→A：候选、版本与话题都按板面各自保留（沿用既有 stash 与 seq 保护）；
 * - 迟到的旧读取（A 的整板读取在 B 打开后落地）不得覆盖新视图，也不得把 topicId 退回 A；
 * - 保存与提交都带上**这块候选所属板面**的 topicId；未绑定 / 未知话题时不带（旧客户端兼容）。
 *
 * 标注：【状态/单元】真实 store；【模拟】只有 HTTP 响应（受控 promise 控制到达顺序）。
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
  resolveTopicBoard: vi.fn(),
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
}));

const NOW = "2026-12-07T00:00:00Z";
const DEFAULT_BOARD = "board_default";
const TOPIC_A = "topic_alpha";
const TOPIC_B = "topic_beta";
const BOARD_A = "tb_aaaaaaaaaaaaaaaa";
const BOARD_B = "tb_bbbbbbbbbbbbbbbb";
const A_TEXT = "A 的正文";
const B_TEXT = "B 的正文";
const A_EDIT = "A 的改动";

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

function boardState(boardId: string, cards: BoardState["cards"], seq = 1): BoardState {
  return { boardId, seq, updatedAt: NOW, cards, groups: [], links: [], selection: [] };
}

function boardPayload(state: BoardState) {
  return {
    board: { id: state.boardId, title: state.boardId },
    state,
    seq: state.seq ?? 1,
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: null },
    pending: { baselineSeq: null, expressions: [], updatedAt: null },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: true },
  };
}

function topicBoard(topicId: string, boardId: string) {
  return {
    topicId,
    topicName: topicId === TOPIC_A ? "话题 A" : "话题 B",
    boardId,
    created: false,
    stateVersion: serverStates.get(boardId)?.seq ?? 1,
  };
}

function apiError(status: number, message: string, payload: Record<string, unknown> = {}): Error {
  return Object.assign(new Error(message), { status, payload });
}

function deferred<T = never>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

/** 服务端事实（按板面）：保存会更新它，读取返回它 —— 重读不会把刚保存的改动吞掉。 */
const serverStates = new Map<string, BoardState>();

function seedServer(boardId: string, cards: BoardState["cards"], seq = 1): void {
  serverStates.set(boardId, boardState(boardId, cards, seq));
}

function liveCards(store: ReturnType<typeof useInteractiveStore>) {
  return (store.board?.cards ?? []).filter((card) => !card.deleted);
}

function editCard(store: ReturnType<typeof useInteractiveStore>, cardId: string, content: string) {
  const current = store.board!;
  return {
    ...current,
    cards: current.cards.map((card) => (card.id === cardId ? { ...card, content } : card)),
  };
}

function saveTopicOfLastCall(): string | undefined {
  const calls = vi.mocked(api.saveBoardState).mock.calls;
  return calls[calls.length - 1]?.[4] as string | undefined;
}

function submitTopicOfLastCall(): string | undefined {
  const calls = vi.mocked(api.submitBoard).mock.calls;
  return calls[calls.length - 1]?.[7] as string | undefined;
}

async function settle(times = 12): Promise<void> {
  for (let i = 0; i < times; i += 1) await flushPromises();
}

let store: ReturnType<typeof useInteractiveStore>;

beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  serverStates.clear();
  seedServer(DEFAULT_BOARD, [textCard("card_default", "默认板正文")], 1);
  seedServer(BOARD_A, [textCard("card_a", A_TEXT)], 3);
  seedServer(BOARD_B, [textCard("card_b", B_TEXT)], 7);

  setActivePinia(createPinia());
  store = useInteractiveStore();

  vi.mocked(api.fetchBoards).mockResolvedValue({
    boards: [
      { id: DEFAULT_BOARD, title: "默认板" },
      { id: BOARD_A, title: "话题 A 的板" },
      { id: BOARD_B, title: "话题 B 的板" },
    ],
  } as never);
  vi.mocked(api.fetchBoardState).mockImplementation((async (id: string) => {
    const state = serverStates.get(String(id));
    if (!state) throw apiError(404, `没有这块板面：${id}`);
    return boardPayload(state);
  }) as never);
  vi.mocked(api.resolveTopicBoard).mockImplementation((async (topic: string) => {
    if (topic === TOPIC_A) return topicBoard(TOPIC_A, BOARD_A);
    if (topic === TOPIC_B) return topicBoard(TOPIC_B, BOARD_B);
    throw apiError(404, "没有这个话题", { error: "topic_not_found" });
  }) as never);
  vi.mocked(api.saveBoardState).mockImplementation((async (
    id: string,
    candidate: BoardState,
  ) => {
    const nextSeq = Number(candidate?.seq ?? 0) + 1;
    const next = { ...candidate, boardId: id, seq: nextSeq };
    serverStates.set(id, next);
    return {
      ok: true,
      seq: nextSeq,
      savedAt: NOW,
      state: next,
      pending: { baselineSeq: null, expressions: [], updatedAt: NOW },
    };
  }) as never);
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
  vi.mocked(api.fetchUnderstanding).mockResolvedValue({
    understanding: null,
    understandings: [],
  } as never);
  vi.mocked(api.fetchAcceptance).mockResolvedValue({ acceptance: null } as never);
  vi.mocked(api.previewMaterialImpact).mockResolvedValue({ affected: [] } as never);
  vi.mocked(api.checkMaterialImpact).mockResolvedValue({ ok: true, affected: [] } as never);
  vi.mocked(api.submitBoard).mockResolvedValue({ status: "empty" } as never);
});

afterEach(async () => {
  await new Promise((resolve) => setTimeout(resolve, 700));
  await settle();
  localStorage.clear();
  serverStates.clear();
});

describe("话题—板绑定：bindToTopic 解析真实话题的板面", () => {
  it("bindToTopic 按话题打开板面并记住真实 topicId", async () => {
    const result = await store.bindToTopic(TOPIC_A);
    await settle();

    expect(result.ok).toBe(true);
    expect(api.resolveTopicBoard).toHaveBeenCalledWith(TOPIC_A);
    expect(api.fetchBoardState).toHaveBeenCalledWith(BOARD_A);
    expect(store.boardId).toBe(BOARD_A);
    expect(store.topicId).toBe(TOPIC_A);
    expect(store.topicBindState).toBe("bound");
    expect(store.topicBindError).toBeNull();
    expect(liveCards(store).map((card) => card.id)).toEqual(["card_a"]);
  });

  it("selectTopicBoard 与 bindToTopic 走同一条路径（同一话题只解析一次、结果一致）", async () => {
    const bound = await store.selectTopicBoard(TOPIC_B);
    await settle();
    expect(bound.ok).toBe(true);
    expect(store.boardId).toBe(BOARD_B);
    expect(store.topicId).toBe(TOPIC_B);
    expect(liveCards(store).map((card) => card.content)).toEqual([B_TEXT]);

    const again = await store.bindToTopic(TOPIC_B);
    await settle();
    expect(again.ok).toBe(true);
    expect(store.boardId).toBe(BOARD_B);
    expect(store.topicId).toBe(TOPIC_B);
  });

  it("解析失败只改自己的绑定状态：当前板面、内容与保存状态都不动", async () => {
    await store.bindToTopic(TOPIC_A);
    await settle();
    const cardsBefore = liveCards(store).map((card) => card.content);
    const saveStatusBefore = store.saveStatus;

    const failed = await store.bindToTopic("topic_missing");
    await settle();

    expect(failed.ok).toBe(false);
    expect(store.boardId).toBe(BOARD_A);
    expect(store.topicId).toBe(TOPIC_A);
    expect(liveCards(store).map((card) => card.content)).toEqual(cardsBefore);
    expect(store.saveStatus).toBe(saveStatusBefore);
    expect(store.topicBindState).toBe("error");
    expect(String(store.topicBindError ?? "")).toContain("话题—板面解析失败");
    // 没有切到任何“话题缺失”的板：清单与整板读取都没被触发第二次
    expect(api.fetchBoards).toHaveBeenCalledTimes(1);
    expect(api.fetchBoardState).toHaveBeenCalledTimes(1);
  });
});

describe("A→B→A：候选、话题与保存归属都按板面各自保留", () => {
  it("A 编辑保存 → B 编辑保存 → 回 A：内容与 topicId 都还是 A 自己的", async () => {
    await store.bindToTopic(TOPIC_A);
    await settle();
    store.commit(editCard(store, "card_a", A_EDIT), "改 A 正文");
    await store.saveNow();
    await settle();
    expect(saveTopicOfLastCall(), "保存 A 时必须带 A 的话题").toBe(TOPIC_A);

    await store.bindToTopic(TOPIC_B);
    await settle();
    expect(store.topicId).toBe(TOPIC_B);
    store.commit(editCard(store, "card_b", "B 的改动"), "改 B 正文");
    await store.saveNow();
    await settle();
    expect(saveTopicOfLastCall(), "保存 B 时必须带 B 的话题").toBe(TOPIC_B);

    await store.bindToTopic(TOPIC_A);
    await settle();
    expect(store.boardId).toBe(BOARD_A);
    expect(store.topicId).toBe(TOPIC_A);
    expect(liveCards(store).map((card) => card.id)).toEqual(["card_a"]);
    expect(liveCards(store).map((card) => card.content)).toEqual([A_EDIT]);
    expect(store.dirty).toBe(false);

    // 回 A 后再保存，仍然带 A 的话题
    store.commit(editCard(store, "card_a", "A 的第二处改动"), "再改 A");
    await store.saveNow();
    await settle();
    expect(saveTopicOfLastCall()).toBe(TOPIC_A);
  });

  it("迟到的 A 整板读取不得覆盖已经打开的 B（内容与 topicId 都不回退）", async () => {
    await store.bindToTopic(TOPIC_A);
    await settle();

    // 重新解析 A：它的整板读取挂起（模拟慢响应）
    const lateARead = deferred<never>();
    vi.mocked(api.fetchBoardState).mockImplementationOnce(() => lateARead.promise as never);
    const pendingA = store.bindToTopic(TOPIC_A);
    await settle();
    expect(store.boardId, "前提：A 的选择开始，读取还没回来").toBe(BOARD_A);

    // 用户在 A 的读取回来之前打开了 B
    const boundB = await store.bindToTopic(TOPIC_B);
    await settle();
    expect(boundB.ok).toBe(true);
    expect(store.boardId).toBe(BOARD_B);
    expect(store.topicId).toBe(TOPIC_B);

    // A 的旧读取这时才落地：不覆盖新视图
    lateARead.resolve(boardPayload(serverStates.get(BOARD_A)!) as never);
    const lateResult = await pendingA;
    await settle();

    expect(lateResult.ok, "被 B 取代的 A 选择仍报告成功").toBe(false);
    expect(store.boardId, "旧的 A 读取把页面抢回了 A").toBe(BOARD_B);
    expect(store.topicId, "旧的 A 读取把 topicId 退回 A").toBe(TOPIC_B);
    expect(liveCards(store).map((card) => card.id), "B 的板面内容被 A 的旧读取覆盖").toEqual([
      "card_b",
    ]);
    expect(liveCards(store).map((card) => card.content)).toEqual([B_TEXT]);
    expect(store.loadError, "被丢弃的旧读取给当前板面留下了读取错误").toBeNull();
  });
});

describe("保存与提交都带真实 topicId", () => {
  it("保存把 topicId 放在请求体里；提交也带上同一个话题", async () => {
    await store.bindToTopic(TOPIC_A);
    await settle();
    store.commit(editCard(store, "card_a", A_EDIT), "改 A 正文");
    await store.saveNow();
    await settle();
    expect(saveTopicOfLastCall()).toBe(TOPIC_A);

    await store.submit();
    await settle();
    expect(api.submitBoard).toHaveBeenCalledTimes(1);
    expect(submitTopicOfLastCall(), "提交没有带上当前板面的真实话题").toBe(TOPIC_A);
  });

  it("未绑定 / 不知道话题的板面保存时不带 topicId（旧客户端兼容，不猜归属）", async () => {
    await store.load();
    await settle();
    expect(store.topicId).toBe("");
    store.commit(editCard(store, "card_default", "默认板改动"), "改默认板");
    await store.saveNow();
    await settle();
    expect(saveTopicOfLastCall()).toBeUndefined();
    expect(api.resolveTopicBoard).not.toHaveBeenCalled();
  });
});
