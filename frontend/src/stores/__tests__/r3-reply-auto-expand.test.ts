/**
 * 第三轮返修 2 / 第四轮返修 1：受理回执的真实 turnId 到达后，当前轮第一段可见回复自动展开一次对话。
 *
 * 只测 store 判定（页面 watcher 只负责把当前消息与话题传进来）：
 * - 板面 / 话题取**发起这次提交时**的归属，轮次取服务端返回的真实 turnId，三者对齐才展开；
 * - 受理、进度、工具结果、摘要、空占位、其它轮次都不触发；
 * - 同一轮只展开一次：用户收起后流式片段 / 同身份回执重放 / 切换话题都不再打开；
 * - 回复先于回执：布防时已有该轮回复也能展开；
 * - 回执丢失后按同一身份查证命中：只产生一次 POST，回复到达同样展开。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, getActivePinia, setActivePinia } from "pinia";
import { flushPromises, mount } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import { useSessionStore } from "../session";
import * as imApi from "../../services/interactive";
import { addCard, emptyState } from "../../interactive/board";
import SubmitCluster from "../../components/interactive/SubmitCluster.vue";
import type { BoardState, BoardStateResponse, SubmissionResult } from "../../interactive/types";

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  fetchVisibleRange: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  previewMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchAcceptance: vi.fn(),
  fetchIntents: vi.fn(),
  fetchIntentViews: vi.fn(),
  fetchExecutions: vi.fn(),
  fetchUnderstanding: vi.fn(),
}));

const BOARD_ID = "board_expand";
const STAMP = "2026-12-06T00:00:00.000Z";

function boardState(): BoardState {
  return addCard(emptyState(BOARD_ID), {
    kind: "text",
    content: "这次提交的内容",
    checked: true,
    participation: "included",
  });
}

function succeeded(
  state: BoardState,
  turnId = "turn_reply",
  submissionId = "s1",
): SubmissionResult {
  return {
    status: "succeeded",
    submission: { id: submissionId, seq: 2, status: "succeeded", createdAt: STAMP },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: { cards: state.cards, groups: [], links: [], selection: [], empty: false },
    expressions: [],
    baseline: { updated: true, previousSeq: 1, seq: 2 },
    delivery: { delivered: true, reason: "", detail: "", status: "accepted", turnId },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: false },
    checkedCleared: [],
  } as never;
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

function unknownReceipt(): Error {
  return Object.assign(new Error("回执没有回来"), { status: undefined });
}

/** 查证接口按请求身份回显事实：命中同一次提交（服务端原记录）。 */
function acceptanceForTurn(
  turnId: string,
  submissionId = "s1",
  deliveryExtra: Record<string, unknown> = {},
) {
  return async (_boardId: string, clientRequestId: string) =>
    ({
      acceptance: {
        clientRequestId,
        submissionId,
        status: "succeeded",
        delivery: {
          delivered: true,
          status: "accepted",
          turnId,
          boardId: BOARD_ID,
          submissionId,
          reason: "",
          detail: "",
          ...deliveryExtra,
        },
        understandingId: null,
        understandingStatus: "accepted",
        createdAt: STAMP,
      },
    }) as never;
}

async function ready(): Promise<{
  store: ReturnType<typeof useInteractiveStore>;
  session: ReturnType<typeof useSessionStore>;
  state: BoardState;
}> {
  const state = boardState();
  vi.mocked(imApi.fetchBoardState).mockResolvedValue({
    board: { id: BOARD_ID, title: "展开测试板" },
    state,
    seq: 1,
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: STAMP },
  } as BoardStateResponse);
  vi.mocked(imApi.saveBoardState).mockResolvedValue({ ok: true, seq: 1, savedAt: STAMP, state } as never);
  vi.mocked(imApi.saveDrafts).mockResolvedValue({ drafts: {}, rev: 1, updatedAt: STAMP } as never);
  vi.mocked(imApi.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
  vi.mocked(imApi.fetchIntents).mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false } as never);
  vi.mocked(imApi.fetchIntentViews).mockResolvedValue({ intents: [], source: "service" } as never);
  vi.mocked(imApi.fetchExecutions).mockResolvedValue({ executions: [] } as never);
  vi.mocked(imApi.fetchUnderstanding).mockResolvedValue({ understandings: [] } as never);
  const store = useInteractiveStore();
  const session = useSessionStore();
  store.boardId = BOARD_ID;
  session.currentTopicId = "topic_a";
  await store.load();
  await flushPromises();
  return { store, session, state };
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("受理回执的真实 turnId → 第一段可见回复自动展开", () => {
  it("同一板面 + 话题 + 轮次的第一段非空助手回复展开；之后片段不再重复打开", async () => {
    const { store, session, state } = await ready();
    vi.mocked(imApi.submitBoard).mockResolvedValue(succeeded(state, "turn_reply"));
    await store.submit();
    expect(store.chatOpen).toBe(false);

    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "第一段回复", turnId: "turn_reply" }],
        "topic_a",
      ),
    ).toBe(true);
    expect(store.chatOpen).toBe(true);

    // 用户手动收起后：后续流式片段 / 事件重放都不能再打开
    store.chatOpen = false;
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "第一段回复，又长了一点", turnId: "turn_reply" }],
        "topic_a",
      ),
    ).toBe(false);
    expect(store.chatOpen).toBe(false);
    session.currentTopicId = "topic_b";
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "历史回填", turnId: "turn_reply" }],
        "topic_b",
      ),
    ).toBe(false);
    expect(store.chatOpen).toBe(false);
  });

  it("受理 / 进度 / 工具结果 / 摘要 / 空占位 / 其它轮次都不触发展开", async () => {
    const { store, state } = await ready();
    vi.mocked(imApi.submitBoard).mockResolvedValue(succeeded(state, "turn_reply"));
    await store.submit();

    const cases = [
      [{ role: "tool", content: "工具结果", turnId: "turn_reply" }],
      [{ role: "narrative", content: "摘要", turnId: "turn_reply" }],
      [{ role: "assistant", content: "   ", turnId: "turn_reply" }],
      [{ role: "assistant", content: "别的轮次", turnId: "turn_other" }],
      [{ role: "assistant", content: "没有轮次" }],
    ];
    for (const messages of cases) {
      expect(store.noteConversationMessages(messages as never, "topic_a")).toBe(false);
      expect(store.chatOpen).toBe(false);
    }
  });

  it("回复先于回执到达：受理成功时按已有消息展开一次", async () => {
    const { store, session, state } = await ready();
    session.messages = [
      {
        id: "m1",
        role: "assistant",
        content: "回复已经先到了",
        turnId: "turn_early",
        createdAt: STAMP,
        contentType: "text",
      },
    ] as never;
    vi.mocked(imApi.submitBoard).mockResolvedValue(succeeded(state, "turn_early"));
    await store.submit();
    expect(store.chatOpen).toBe(true);
  });

  it("回执到达时已经切到别的话题：按发起话题布防，不在别的话题展开，回到发起话题展开一次", async () => {
    const { store, session, state } = await ready();
    const pendingReceipt = deferred<SubmissionResult>();
    vi.mocked(imApi.submitBoard).mockReturnValue(pendingReceipt.promise as never);
    const running = store.submit();
    await flushPromises();
    expect(imApi.submitBoard, "提交请求必须已经发出").toHaveBeenCalledTimes(1);

    // 回执回来之前用户已经切到话题 B：布防仍绑定**发起时**的话题 A
    session.currentTopicId = "topic_b";
    pendingReceipt.resolve(succeeded(state, "turn_topic"));
    await running;
    await flushPromises();

    const reply = [{ role: "assistant", content: "发起话题里的第一段回复", turnId: "turn_topic" }];
    expect(store.noteConversationMessages(reply, "topic_b")).toBe(false);
    expect(store.chatOpen).toBe(false);

    // 回到发起话题：本轮的首段可见回复第一次可见 → 展开一次
    session.currentTopicId = "topic_a";
    expect(store.noteConversationMessages(reply, "topic_a")).toBe(true);
    expect(store.chatOpen).toBe(true);

    // 用户手动收起后，同一轮后续片段不再打开
    store.chatOpen = false;
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "发起话题里的第一段回复，又长了一点", turnId: "turn_topic" }],
        "topic_a",
      ),
    ).toBe(false);
    expect(store.chatOpen).toBe(false);
  });

  it("同身份回执重放（POST 原记录）：收起后不再打开", async () => {
    const { store, session, state } = await ready();
    // 第一次 POST 回执丢失（服务端其实已经受理），查证暂时没命中：同一身份留在本机台账
    vi.mocked(imApi.submitBoard).mockRejectedValueOnce(unknownReceipt());
    vi.mocked(imApi.fetchAcceptance).mockResolvedValue({ acceptance: null, reason: "还没查到" } as never);
    await store.submit();
    expect(store.submitStatus).toBe("unknown");
    const identity = store.pendingSubmission;
    expect(identity, "未知回执必须留下同一请求身份").toBeTruthy();

    // 回复先到（此时还没有受理事实，不布防、不展开）
    const reply = {
      id: "m1",
      role: "assistant",
      content: "首段回复",
      turnId: "turn_replay",
      createdAt: STAMP,
      contentType: "text",
    };
    session.messages = [reply] as never;
    expect(store.noteConversationMessages(session.messages, "topic_a")).toBe(false);

    // 按同一身份重试：服务端返回原记录（replayed，同一个 turnId）→ 布防时立即展开一次
    vi.mocked(imApi.submitBoard).mockResolvedValueOnce({
      ...succeeded(state, "turn_replay"),
      replayed: true,
    } as never);
    await store.submit();
    expect(store.chatOpen).toBe(true);
    store.chatOpen = false;

    // 同一身份的回执重复到达（再重放一次）：用户已经收起，不许再打开
    store.pendingSubmission = identity;
    store.submitStatus = "unknown";
    vi.mocked(imApi.submitBoard).mockResolvedValueOnce({
      ...succeeded(state, "turn_replay"),
      replayed: true,
    } as never);
    await store.submit();
    expect(imApi.submitBoard, "第三次确实是同一身份的 POST 重放，不是重复提交短路").toHaveBeenCalledTimes(3);
    expect(store.chatOpen).toBe(false);
    expect(store.noteConversationMessages(session.messages, "topic_a")).toBe(false);
  });

  it("同一身份再次查证命中：用户收起后，同一轮次不再被重放重新打开", async () => {
    const { store, session } = await ready();
    // 一次真实的「回执丢失」提交：新台账会把发起话题与请求身份一起记下。
    vi.mocked(imApi.submitBoard).mockRejectedValue(unknownReceipt());
    vi.mocked(imApi.fetchAcceptance).mockResolvedValueOnce({
      acceptance: null,
      reason: "还没查到",
    } as never);
    await store.submit();
    const identity = store.pendingSubmission;
    expect(identity, "未知回执必须留下请求身份与发起归属").toBeTruthy();
    expect(store.submitStatus).toBe("unknown");
    vi.mocked(imApi.fetchAcceptance).mockImplementation(acceptanceForTurn("turn_replay") as never);
    session.messages = [
      {
        id: "m1",
        role: "assistant",
        content: "首段回复已经先到",
        turnId: "turn_replay",
        createdAt: STAMP,
        contentType: "text",
      },
    ] as never;

    // 第一次按同一身份查证命中：回复先于回执，布防时立即展开一次
    await store.confirmAcceptanceAfterUnclear(BOARD_ID);
    expect(store.chatOpen, "查证命中后同一 turnId 的已有回复必须展开").toBe(true);
    store.chatOpen = false;

    // 同身份回执重放（服务端返回原记录）：不许把用户已经收起的对话再打开
    store.pendingSubmission = identity;
    store.submitStatus = "unknown";
    store.submitResultUnknown = true;
    await store.confirmAcceptanceAfterUnclear(BOARD_ID);
    expect(imApi.fetchAcceptance, "第二次查证也真的执行了").toHaveBeenCalledTimes(3);
    expect(store.submitStatus).toBe("succeeded");
    expect(store.chatOpen).toBe(false);
    expect(store.noteConversationMessages(session.messages, "topic_a")).toBe(false);
  });

  it("POST 回执丢失 + 查证命中 + 回复到达：只产生一次 POST，对话展开一次", async () => {
    const { store, session } = await ready();
    vi.mocked(imApi.submitBoard).mockRejectedValue(unknownReceipt());
    vi.mocked(imApi.fetchAcceptance).mockImplementation(acceptanceForTurn("turn_lookup") as never);

    await store.submit();
    expect(store.submitStatus, "查证命中 = 这次提交已经被受理").toBe("succeeded");
    expect(imApi.fetchAcceptance, "查证按同一请求身份进行").toHaveBeenCalledTimes(1);
    expect(imApi.submitBoard, "查证绝不重复 POST").toHaveBeenCalledTimes(1);
    expect(store.chatOpen).toBe(false);

    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "查证命中后的第一段回复", turnId: "turn_lookup" }],
        "topic_a",
      ),
    ).toBe(true);
    expect(store.chatOpen).toBe(true);
    expect(imApi.submitBoard, "回复到达也不产生第二次 POST").toHaveBeenCalledTimes(1);
    expect(session.currentTopicId).toBe("topic_a");
  });

  it("切到别的板面后：该轮回复不抢当前画面，也不在切回时补开", async () => {
    const { store, state } = await ready();
    vi.mocked(imApi.submitBoard).mockResolvedValue(succeeded(state, "turn_reply"));
    await store.submit();
    store.boardId = "board_other";
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "原板面的回复", turnId: "turn_reply" }],
        "topic_a",
      ),
    ).toBe(false);
    expect(store.chatOpen).toBe(false);
    store.boardId = BOARD_ID;
    expect(
      store.noteConversationMessages(
        [{ role: "assistant", content: "原板面的回复", turnId: "turn_reply" }],
        "topic_a",
      ),
    ).toBe(false);
  });
});

/**
 * 第四轮返修 2（续）：进度与回复都绑定**本次受理记录**。
 *
 * 反例：同一板面第二笔提交回执丢失、按身份查证命中后，roundKey / roundReplyTurnId 仍读
 * 上一次 lastSubmission，第二笔被第一笔的终态与 turnId 抢占 —— 界面直接显示「已收到回复」
 * 或「已提交」，永远到不了第二笔自己的结束事件。
 */
describe("本轮受理记录绑定本次提交：历史 lastSubmission 不抢占查证结果", () => {
  it("同一板面连续提交：第二笔查证命中后按第二笔推进，并且只发一次 POST", async () => {
    const { store, session, state } = await ready();
    vi.mocked(imApi.submitBoard).mockResolvedValueOnce(succeeded(state, "turn_first", "s1"));
    await store.submit();
    expect(store.lastSubmission?.submission.id).toBe("s1");

    // 第一笔正常完成：首段回复与真实结束事件都按第一笔的 turnId 到达。
    session.messages = [
      { role: "assistant", content: "第一笔的回复", turnId: "turn_first" },
    ] as never;
    session.turnFacts = {
      turn_first: { turnId: "turn_first", status: "completed" },
    } as never;
    store.understandingStatus = "understood";
    expect(store.roundReplyTurnId).toBe("turn_first");
    expect(["replied", "settled"]).toContain(store.roundStatus);

    // 第二笔：内容确实变了；POST 回执丢失，按请求身份查证命中第二笔。
    const secondState = {
      ...state,
      cards: state.cards.map((card) => ({ ...card, content: "第二笔的内容" })),
    } as BoardState;
    store.commit(secondState, "改正文");
    vi.mocked(imApi.saveBoardState).mockResolvedValue({
      ok: true,
      seq: 2,
      savedAt: STAMP,
      state: secondState,
    } as never);
    vi.mocked(imApi.submitBoard).mockRejectedValueOnce(unknownReceipt());
    vi.mocked(imApi.fetchAcceptance).mockImplementation(
      acceptanceForTurn("turn_second", "s2") as never,
    );

    const pinia = getActivePinia();
    const wrapper = mount(SubmitCluster, { global: { plugins: [pinia!] } });
    await flushPromises();
    // 2026-12-09：提交区只剩三态按钮 + aria-label；「已收到回复」这一事实由 aria-label 承载
    const submitText = () => wrapper.get('[data-im="submit"]').text();
    const submitAria = () => wrapper.get('[data-im="submit"]').attributes("aria-label") ?? "";

    await store.submit();
    await flushPromises();

    expect(imApi.submitBoard, "第二笔只发一次 POST").toHaveBeenCalledTimes(2);
    expect(imApi.fetchAcceptance, "查证只读，只查一次").toHaveBeenCalledTimes(1);
    expect(store.submitStatus).toBe("succeeded");
    expect(store.lastAcceptance?.submissionId, "查证命中的是第二笔").toBe("s2");
    expect(store.roundReplyTurnId, "本轮回复只认第二笔的 turnId").toBe("turn_second");
    expect(store.roundReplySeen, "第一笔的回复不算第二笔已回复").toBe(false);
    expect(store.roundStatus, "第二笔的进度从自己的已受理开始").toBe("queued");
    expect(submitText(), "查证命中后先显示处理中").toBe("处理中…");

    session.messages = [
      { role: "assistant", content: "第一笔的回复", turnId: "turn_first" },
      { role: "assistant", content: "第二笔的首段回复", turnId: "turn_second" },
    ] as never;
    await flushPromises();
    expect(submitAria(), "第二笔自己的首段回复到达").toContain("已收到回复");
    expect(submitText(), "首段回复到达后按钮不再停在进行中").toBe("提交给 QIO");

    session.turnFacts = {
      turn_first: { turnId: "turn_first", status: "completed" },
      turn_second: { turnId: "turn_second", status: "completed" },
    } as never;
    await flushPromises();
    expect(submitText(), "第二笔自己的结束事件到达后进入终态").toBe("提交给 QIO");
    expect(submitAria(), "结束事件到达后不再声称「已收到回复」").not.toContain("已收到回复");
    expect(imApi.submitBoard, "查证与回复都没有重复 POST").toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });
});

/**
 * 第四轮返修 1（续）：刷新后恢复**原发起话题**。
 *
 * 未决请求身份与发起话题一起落本机台账；恢复时校验归属同一请求，旧台账没有话题时
 * 只接受可信的服务端绑定补足；补不齐就保留查证结果、跳过自动展开（不拿当前话题猜）。
 */
describe("刷新后恢复原发起话题", () => {
  const IDENTITY_KEY = "qio.interactive.pending-submission." + BOARD_ID;

  it("A 发起、B 刷新并查证、回 A 收到本轮首段回复：B 不展开，A 只展开一次", async () => {
    const { store: first, session: firstSession } = await ready();
    expect(firstSession.currentTopicId).toBe("topic_a");
    vi.mocked(imApi.submitBoard).mockRejectedValueOnce(unknownReceipt());
    vi.mocked(imApi.fetchAcceptance).mockResolvedValueOnce({
      acceptance: null,
      reason: "还没有这条记录",
    } as never);
    await first.submit();
    expect(first.submitStatus).toBe("unknown");
    const identity = first.pendingSubmission;
    expect(identity, "未知回执必须留下请求身份").toBeTruthy();
    expect(identity!.ownerTopicId, "台账同时记下发起话题").toBe("topic_a");
    expect(localStorage.getItem(IDENTITY_KEY) ?? "", "存储里确实带上了发起话题").toContain(
      "topic_a",
    );

    // 刷新：新的 pinia / store，打开时当前话题是 B；未决身份按原话题查证命中。
    setActivePinia(createPinia());
    vi.mocked(imApi.fetchAcceptance).mockImplementation(
      acceptanceForTurn("turn_lookup", "s1") as never,
    );
    const session = useSessionStore();
    const restarted = useInteractiveStore();
    restarted.boardId = BOARD_ID;
    session.currentTopicId = "topic_b";
    await restarted.load();
    await flushPromises();

    expect(restarted.submitStatus, "查证命中：恢复为已受理").toBe("succeeded");
    expect(restarted.lastAcceptance?.submissionId).toBe("s1");
    const reply = [{ role: "assistant", content: "本轮首段回复", turnId: "turn_lookup" }];
    expect(
      restarted.noteConversationMessages(reply, "topic_b"),
      "B 不是发起话题：不展开",
    ).toBe(false);
    expect(restarted.chatOpen).toBe(false);

    session.currentTopicId = "topic_a";
    expect(
      restarted.noteConversationMessages(reply, "topic_a"),
      "回到发起话题 A：展开一次",
    ).toBe(true);
    expect(restarted.chatOpen).toBe(true);

    restarted.chatOpen = false;
    expect(
      restarted.noteConversationMessages(reply, "topic_a"),
      "手动收起后同轮重放不再打开",
    ).toBe(false);
    expect(restarted.chatOpen).toBe(false);
    expect(imApi.submitBoard, "刷新与查证都不得重复 POST").toHaveBeenCalledTimes(1);
  });

  it("旧台账没有话题：保留查证结果，但无法核实归属时跳过自动展开", async () => {
    await ready();
    localStorage.setItem(
      IDENTITY_KEY,
      JSON.stringify({
        v: 1,
        clientRequestId: "creq_legacy_00000000000001",
        boardId: BOARD_ID,
        baseStateVersion: 1,
        note: "",
        createdAt: 0,
      }),
    );
    setActivePinia(createPinia());
    vi.mocked(imApi.fetchAcceptance).mockImplementation(
      acceptanceForTurn("turn_legacy", "s9") as never,
    );
    const session = useSessionStore();
    const restarted = useInteractiveStore();
    restarted.boardId = BOARD_ID;
    session.currentTopicId = "topic_b";
    await restarted.load();
    await flushPromises();

    expect(restarted.submitStatus, "查证命中的结果必须保留").toBe("succeeded");
    expect(restarted.lastAcceptance?.submissionId).toBe("s9");
    const reply = [{ role: "assistant", content: "旧台账对应的回复", turnId: "turn_legacy" }];
    expect(restarted.noteConversationMessages(reply, "topic_b")).toBe(false);
    expect(restarted.noteConversationMessages(reply, "topic_a")).toBe(false);
    expect(restarted.chatOpen).toBe(false);
  });

  it("旧台账没有话题、但可信服务端绑定给出原话题：按服务端归属恢复", async () => {
    await ready();
    localStorage.setItem(
      IDENTITY_KEY,
      JSON.stringify({
        v: 1,
        clientRequestId: "creq_legacy_00000000000002",
        boardId: BOARD_ID,
        baseStateVersion: 1,
        note: "",
        createdAt: 0,
      }),
    );
    setActivePinia(createPinia());
    vi.mocked(imApi.fetchAcceptance).mockImplementation(
      acceptanceForTurn("turn_bound", "s9", {
        boardId: BOARD_ID,
        submissionId: "s9",
        topicId: "topic_a",
      }) as never,
    );
    const session = useSessionStore();
    const restarted = useInteractiveStore();
    restarted.boardId = BOARD_ID;
    session.currentTopicId = "topic_b";
    await restarted.load();
    await flushPromises();

    expect(restarted.submitStatus).toBe("succeeded");
    const reply = [{ role: "assistant", content: "服务端绑定话题的回复", turnId: "turn_bound" }];
    expect(restarted.noteConversationMessages(reply, "topic_b"), "B 不展开").toBe(false);
    session.currentTopicId = "topic_a";
    expect(restarted.noteConversationMessages(reply, "topic_a"), "A 展开一次").toBe(true);
    expect(restarted.chatOpen).toBe(true);
  });
});
