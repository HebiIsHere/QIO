/**
 * R3 × R29 合并回归：提交的「原板所属话题」归属（只通过 store 公开动作驱动）。
 *
 * 锁死的行为：
 * - 新提交在发起时按板—话题绑定冻结归属：同一份归属写进 pendingSubmission 的
 *   ownerBoardId / ownerTopicId、本机台账（localStorage）与 POST 的第 8 个 topicId 参数；
 * - 当前显示话题只决定显示哪块板：A 上发起、批准切到 B 后，A 的迟到回执 / 查证结果
 *   只落 A（切回 A 可见），B 的提交状态与回复进度一个字都不动；
 * - 同一 clientRequestId 重试沿用原请求的话题（即使这块板现在的话题已经变了）；
 *   内容变了 = 新请求，用板面现在的话题；
 * - 旧台账缺话题时保持未知：重试不带 topicId，也不把当前话题写回台账；
 * - 页面级绑定还没到达时，会话当前话题可以作为**当前显示板面**的归属；
 *   但它已经属于别的板面时绝不拿来用（那正是「拿 B 的话题当 A 的归属」）。
 *
 * 标注：【状态/单元】真实 store；【模拟】只有 HTTP 响应与到达顺序。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import { useSessionStore } from "../session";
import * as api from "../../services/interactive";
import { addCard, emptyState } from "../../interactive/board";
import type { BoardState, BoardStateResponse, SubmissionResult } from "../../interactive/types";

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  fetchBoards: vi.fn(),
  resolveTopicBoard: vi.fn(),
  fetchVisibleRange: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  previewMaterialImpact: vi.fn(),
  checkMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchAcceptance: vi.fn(),
  fetchIntents: vi.fn(),
  fetchIntentViews: vi.fn(),
  fetchExecutions: vi.fn(),
  fetchUnderstanding: vi.fn(),
  retryUnderstanding: vi.fn(),
  createIntents: vi.fn(),
}));

const BOARD_A = "board_topic_owner_a";
const BOARD_B = "board_topic_owner_b";
const TOPIC_A = "topic_owner_a";
const TOPIC_B = "topic_owner_b";
const TOPIC_REBOUND = "topic_owner_a_rebound";
const STAMP = "2026-12-08T00:00:00.000Z";
const IDENTITY_KEY_A = "qio.interactive.pending-submission." + BOARD_A;

function boardState(boardId: string, content: string): BoardState {
  return addCard(emptyState(boardId), {
    kind: "text",
    content,
    checked: true,
    participation: "included",
  });
}

function boardPayload(state: BoardState): BoardStateResponse {
  return {
    board: { id: state.boardId, title: state.boardId },
    state,
    seq: Number(state.seq ?? 1),
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: STAMP },
    pending: { baselineSeq: null, expressions: [], updatedAt: STAMP },
  } as never;
}

function succeeded(state: BoardState, turnId: string, submissionId: string): SubmissionResult {
  return {
    status: "succeeded",
    submission: { id: submissionId, seq: Number(state.seq ?? 2), status: "succeeded", createdAt: STAMP },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: { cards: state.cards, groups: [], links: [], selection: [], empty: false },
    expressions: [],
    baseline: { updated: true, previousSeq: 1, seq: Number(state.seq ?? 2) },
    delivery: {
      delivered: true,
      reason: "",
      detail: "",
      status: "accepted",
      turnId,
      boardId: state.boardId,
      submissionId,
    },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: false },
    checkedCleared: [],
  } as never;
}

function unknownReceipt(): Error {
  return Object.assign(new Error("回执没有回来"), { status: undefined });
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

/** 服务端事实（按板面）：保存会更新它，读取返回它。 */
const serverStates = new Map<string, BoardState>();

function seedServer(boardId: string, cardText: string): void {
  serverStates.set(boardId, boardState(boardId, cardText));
}

/** 最近一次提交请求的「目标板面 + 请求身份 + 话题归属（第 8 参）」。 */
function lastSubmitCall(): { boardId: string; clientRequestId: string; topicId: string | undefined } {
  const calls = vi.mocked(api.submitBoard).mock.calls;
  const call = calls[calls.length - 1];
  return {
    boardId: String(call[0]),
    clientRequestId: String(call[5] ?? ""),
    topicId: call[7] as string | undefined,
  };
}

/** 建立板面 A 的话题绑定（页面级 bindToTopic 的真实路径）。 */
async function ready(): Promise<{
  store: ReturnType<typeof useInteractiveStore>;
  session: ReturnType<typeof useSessionStore>;
  stateA: BoardState;
}> {
  const store = useInteractiveStore();
  const session = useSessionStore();
  store.boardId = BOARD_A;
  session.currentTopicId = TOPIC_A;
  await store.load();
  await flushPromises();
  return { store, session, stateA: serverStates.get(BOARD_A)! };
}

beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  serverStates.clear();
  seedServer(BOARD_A, "A 板正文");
  seedServer(BOARD_B, "B 板正文");
  setActivePinia(createPinia());

  vi.mocked(api.fetchBoards).mockResolvedValue({
    boards: [
      { id: BOARD_A, title: "话题 A 的板" },
      { id: BOARD_B, title: "话题 B 的板" },
    ],
  } as never);
  vi.mocked(api.resolveTopicBoard).mockImplementation((async (topic: string) => {
    if (topic === TOPIC_B) {
      return { topicId: TOPIC_B, topicName: "话题 B", boardId: BOARD_B, created: false };
    }
    // 同一块板被重新解析成另一个真实话题（服务端重绑）
    return {
      topicId: topic === TOPIC_REBOUND ? TOPIC_REBOUND : TOPIC_A,
      topicName: "话题 A",
      boardId: BOARD_A,
      created: false,
    };
  }) as never);
  vi.mocked(api.fetchBoardState).mockImplementation((async (id: string) => {
    const state = serverStates.get(String(id));
    if (!state) throw Object.assign(new Error("没有这块板面"), { status: 404 });
    return boardPayload(state);
  }) as never);
  /**
   * 保存替身：同一份候选重复保存返回同一版本（真实服务端会推进 seq）。
   * 这里只为构造 store 的「同一 clientRequestId 重试」分支：
   * 该分支的触发条件就是保存回执给出的 baseStateVersion 与台账一致。
   */
  vi.mocked(api.saveBoardState).mockImplementation((async (id: string, candidate: BoardState) => {
    const board = String(id);
    const before = serverStates.get(board) ?? boardState(board, "");
    const changed =
      JSON.stringify(candidate?.cards ?? []) !== JSON.stringify(before.cards ?? []) ||
      JSON.stringify(candidate?.groups ?? []) !== JSON.stringify(before.groups ?? []) ||
      JSON.stringify(candidate?.links ?? []) !== JSON.stringify(before.links ?? []);
    const seq = Number(before.seq ?? 0) + (changed ? 1 : 0);
    const next = { ...candidate, boardId: board, seq } as BoardState;
    serverStates.set(board, next);
    return {
      ok: true,
      seq,
      savedAt: STAMP,
      state: next,
      pending: { baselineSeq: null, expressions: [], updatedAt: STAMP },
    };
  }) as never);
  vi.mocked(api.saveDrafts).mockResolvedValue({ drafts: {}, updatedAt: STAMP } as never);
  vi.mocked(api.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
  vi.mocked(api.previewMaterialImpact).mockResolvedValue({ affected: [] } as never);
  vi.mocked(api.checkMaterialImpact).mockResolvedValue({ ok: true, affected: [] } as never);
  vi.mocked(api.fetchIntents).mockResolvedValue({
    intents: [],
    conflicts: [],
    batchAvailable: false,
  } as never);
  vi.mocked(api.fetchIntentViews).mockResolvedValue({ intents: [], source: "service" } as never);
  vi.mocked(api.fetchExecutions).mockResolvedValue({ executions: [] } as never);
  vi.mocked(api.fetchUnderstanding).mockResolvedValue({ understanding: null, understandings: [] } as never);
  vi.mocked(api.fetchAcceptance).mockResolvedValue({ acceptance: null, reason: "没有记录" } as never);
});

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("新提交按板—话题绑定冻结归属", () => {
  it("归属同时写进 pendingSubmission、本机台账与 POST 的 topicId 参数", async () => {
    const { store } = await ready();
    await store.bindToTopic(TOPIC_A);
    await flushPromises();
    expect(store.topicId, "前提：板 A 已按真实话题绑定").toBe(TOPIC_A);

    vi.mocked(api.submitBoard).mockRejectedValueOnce(unknownReceipt());
    await store.submit();

    const identity = store.pendingSubmission;
    expect(identity, "未知回执必须留下同一请求身份").toBeTruthy();
    expect(identity!.ownerBoardId, "台账没有记下发起板面").toBe(BOARD_A);
    expect(identity!.ownerTopicId, "台账没有记下发起话题").toBe(TOPIC_A);
    const stored = JSON.parse(localStorage.getItem(IDENTITY_KEY_A) ?? "{}") as Record<string, unknown>;
    expect(stored.ownerBoardId, "本机台账没有记下发起板面").toBe(BOARD_A);
    expect(stored.ownerTopicId, "本机台账没有记下发起话题").toBe(TOPIC_A);
    expect(lastSubmitCall().topicId, "提交请求没有带原板话题").toBe(TOPIC_A);
  });

  it("页面级绑定还没到达时，用会话当前话题作为当前显示板面的归属（真实入口）", async () => {
    const { store } = await ready();
    // 前提：这块板还没有任何绑定记录 —— 只能靠「当前显示的就是它」这一事实
    expect(store.topicId, "前提：板 A 还没有绑定记录").toBe("");

    vi.mocked(api.submitBoard).mockRejectedValueOnce(unknownReceipt());
    await store.submit();

    expect(store.pendingSubmission?.ownerTopicId, "没有冻结当前显示板面的话题").toBe(TOPIC_A);
    expect(lastSubmitCall().topicId).toBe(TOPIC_A);
  });

  it("会话当前话题已经属于别的板面时，绝不拿来当这块板面的归属", async () => {
    const { store, session } = await ready();
    // 用户先在话题 B 的板面上，随后从结果入口直接打开板 A（没有按话题绑定）
    await store.bindToTopic(TOPIC_B);
    await flushPromises();
    session.currentTopicId = TOPIC_B;
    await store.selectBoard(BOARD_A);
    await flushPromises();
    expect(store.boardId, "前提：当前显示的是板 A").toBe(BOARD_A);
    expect(store.topicId, "前提：板 A 没有话题绑定").toBe("");

    vi.mocked(api.submitBoard).mockRejectedValueOnce(unknownReceipt());
    await store.submit();

    expect(
      lastSubmitCall().topicId,
      "把话题 B 的归属当成板 A 的提交话题发出去了",
    ).toBeUndefined();
    expect(store.pendingSubmission?.ownerTopicId, "台账里写进了别的板面的话题").toBe("");
  });
});

describe("A 发起、批准切到 B：A 的迟到回执只落 A", () => {
  it("B 的提交/回复状态一个字都不动；切回 A 才恢复 A 的受理状态", async () => {
    const { store } = await ready();
    await store.bindToTopic(TOPIC_A);
    await flushPromises();

    const gate = deferred<SubmissionResult>();
    vi.mocked(api.submitBoard).mockReturnValue(gate.promise as never);
    const submitting = store.submit();
    await flushPromises();
    expect(api.submitBoard, "前提：A 的提交已经发出").toHaveBeenCalledTimes(1);
    expect(lastSubmitCall()).toMatchObject({ boardId: BOARD_A, topicId: TOPIC_A });

    // 用户批准话题切换：A 被冻结，B 成为当前板面
    await store.bindToTopic(TOPIC_B);
    await flushPromises();
    expect(store.boardId, "前提：已经切到 B").toBe(BOARD_B);
    expect(store.submitStatus, "B 自己的提交状态").toBe("idle");

    // A 的回执这时才到
    gate.resolve(succeeded(serverStates.get(BOARD_A)!, "turn_a", "s_a"));
    await submitting;
    await flushPromises();

    expect(store.boardId, "A 的迟到回执把页面切回了 A").toBe(BOARD_B);
    expect(store.submitStatus, "B 上出现了 A 的受理状态").toBe("idle");
    expect(store.lastSubmission, "A 的提交结果写进了 B 的会话").toBeNull();
    expect(store.lastAcceptance, "A 的查证事实出现在 B 上").toBeNull();
    expect(store.roundReplyTurnId, "B 的回复进度被 A 的轮次占用了").toBe("");
    // 不在 B 展开 A 的回复
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "A 的首段回复", turnId: "turn_a" }],
        TOPIC_B,
      ),
    ).toBe(false);
    expect(store.chatOpen).toBe(false);

    // 切回 A：A 自己的受理进度 / 回复轮次 / 提交结果原样恢复
    await store.bindToTopic(TOPIC_A);
    await flushPromises();
    expect(store.boardId).toBe(BOARD_A);
    expect(store.submitStatus, "切回 A 看不到 A 自己的受理事实").toBe("succeeded");
    expect(store.lastSubmission?.submission.id, "A 自己的提交结果丢了").toBe("s_a");
    expect(store.roundReplyTurnId, "A 自己的本轮轮次丢了").toBe("turn_a");
  });

  it("A 的受理查证在切到 B 之后才返回：结果仍然落 A（B 不动），切回 A 可见", async () => {
    const { store } = await ready();
    await store.bindToTopic(TOPIC_A);
    await flushPromises();

    let lookupIdentity = "";
    const lookup = deferred<{ acceptance: unknown }>();
    vi.mocked(api.submitBoard).mockRejectedValue(unknownReceipt());
    vi.mocked(api.fetchAcceptance).mockImplementation((async (_boardId: string, requestId: string) => {
      lookupIdentity = requestId;
      return lookup.promise as never;
    }) as never);

    const submitting = store.submit();
    await flushPromises();
    expect(api.fetchAcceptance, "回执未知时必须按同一身份查证").toHaveBeenCalledTimes(1);

    await store.bindToTopic(TOPIC_B);
    await flushPromises();
    expect(store.boardId).toBe(BOARD_B);

    // 查证这时才返回：服务端确认 A 的那次提交已经被受理
    lookup.resolve({
      acceptance: {
        clientRequestId: lookupIdentity,
        submissionId: "s_a",
        status: "succeeded",
        delivery: {
          delivered: true,
          status: "accepted",
          turnId: "turn_lookup_a",
          boardId: BOARD_A,
          submissionId: "s_a",
          reason: "",
          detail: "",
          topicId: TOPIC_A,
        },
        understandingStatus: "accepted",
        createdAt: STAMP,
      },
    } as never);
    await submitting;
    await flushPromises();

    expect(store.submitStatus, "A 的查证结果写进了 B").toBe("idle");
    expect(store.lastAcceptance, "A 的查证事实出现在 B 上").toBeNull();
    expect(store.roundReplyTurnId, "B 的回复进度被 A 的轮次占用").toBe("");

    vi.mocked(api.fetchAcceptance).mockResolvedValue({ acceptance: null } as never);
    await store.bindToTopic(TOPIC_A);
    await flushPromises();
    expect(store.submitStatus, "A 迟到的查证结果没有落到 A").toBe("succeeded");
    expect(store.lastAcceptance?.submissionId, "A 的受理事实丢了").toBe("s_a");
    expect(store.roundReplyTurnId).toBe("turn_lookup_a");
  });
});

describe("同一 clientRequestId 重试沿用原请求的话题", () => {
  it("重试用原话题（即使板面话题已经变了）；新请求用板面现在的话题", async () => {
    const { store } = await ready();
    await store.bindToTopic(TOPIC_A);
    await flushPromises();

    // ① 第一次提交：回执丢失，台账记下 topic_a
    vi.mocked(api.submitBoard).mockRejectedValueOnce(unknownReceipt());
    await store.submit();
    const first = store.pendingSubmission!;
    expect(first.ownerTopicId).toBe(TOPIC_A);
    expect(lastSubmitCall().topicId).toBe(TOPIC_A);

    // ② 这块板面的话题被重新解析成另一个真实话题（页面重新绑定）
    await store.bindToTopic(TOPIC_REBOUND);
    await flushPromises();
    expect(store.topicId, "前提：板面现在的话题已经变了").toBe(TOPIC_REBOUND);
    expect(store.pendingSubmission?.clientRequestId, "前提：未决身份仍在").toBe(
      first.clientRequestId,
    );

    // ③ 同一身份重试：沿用该请求原来的话题，而不是此刻的话题
    vi.mocked(api.submitBoard).mockRejectedValueOnce(unknownReceipt());
    await store.submit();
    const retry = lastSubmitCall();
    expect(retry.clientRequestId, "重试换了请求身份").toBe(first.clientRequestId);
    expect(retry.topicId, "重试换成了板面现在的话题（原请求归属被改写）").toBe(TOPIC_A);
    expect(store.pendingSubmission?.ownerTopicId, "台账里的发起话题被改写").toBe(TOPIC_A);

    // ④ 内容变了 = 新请求：用这块板面现在的话题
    const current = store.board!;
    store.commit(
      {
        ...current,
        cards: current.cards.map((card) => ({ ...card, content: "A 的新正文" })),
      },
      "改 A 正文",
    );
    vi.mocked(api.submitBoard).mockResolvedValueOnce(
      succeeded(serverStates.get(BOARD_A)!, "turn_new", "s_new") as never,
    );
    await store.submit();
    const next = lastSubmitCall();
    expect(next.clientRequestId, "内容变了却复用了旧请求身份").not.toBe(first.clientRequestId);
    expect(next.topicId, "新请求没有用板面现在的话题").toBe(TOPIC_REBOUND);
  });

  it("旧台账没有话题：重试不带 topicId，也不把当前话题写回台账", async () => {
    const { store } = await ready();
    await store.bindToTopic(TOPIC_A);
    await flushPromises();
    // 旧版本写下的台账：有请求身份，没有 ownerBoardId / ownerTopicId
    const legacyId = "creq_legacy_00000000000001";
    localStorage.setItem(
      IDENTITY_KEY_A,
      JSON.stringify({
        v: 1,
        clientRequestId: legacyId,
        boardId: BOARD_A,
        baseStateVersion: 1,
        note: "",
        createdAt: 0,
      }),
    );

    // 刷新：恢复旧台账，查证没有命中 → 结果仍然未知
    setActivePinia(createPinia());
    const session = useSessionStore();
    session.currentTopicId = TOPIC_A;
    const restarted = useInteractiveStore();
    restarted.boardId = BOARD_A;
    await restarted.load();
    await flushPromises();
    expect(restarted.submitStatus, "前提：恢复后保持结果未知").toBe("unknown");
    expect(restarted.pendingSubmission?.clientRequestId).toBe(legacyId);

    /**
     * 保存替身固定回同一版本：这条用例只锁「身份不变 → 归属也不变」这一条，
     * 保存版本推进与 identity 复用的关系另有用例。
     */
    vi.mocked(api.saveBoardState).mockImplementation((async (id: string, candidate: BoardState) => ({
      ok: true,
      seq: 1,
      savedAt: STAMP,
      state: { ...candidate, boardId: String(id), seq: 1 },
      pending: { baselineSeq: null, expressions: [], updatedAt: STAMP },
    })) as never);

    // 同一身份重试：归属未知，就不带话题，也不用当前话题补
    vi.mocked(api.submitBoard).mockRejectedValueOnce(unknownReceipt());
    await restarted.submit();
    const retry = lastSubmitCall();
    expect(retry.clientRequestId, "重试没有沿用旧台账的身份").toBe(legacyId);
    expect(retry.topicId, "旧台账缺话题时拿当前话题补了归属").toBeUndefined();
    const stored = JSON.parse(localStorage.getItem(IDENTITY_KEY_A) ?? "{}") as Record<string, unknown>;
    expect(stored.ownerBoardId, "旧台账被补上了发起板面").toBeUndefined();
    expect(stored.ownerTopicId, "旧台账被补上了发起话题").toBeUndefined();
  });
});
