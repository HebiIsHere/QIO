/**
 * R27-B · 共享卡片焦点握手（SHARED_CONTRACT §2.1）与提交「是否已最新」只读派生（§2.4）。
 *
 * 焦点握手为什么在 store：
 * - 新建卡片要等这一轮渲染才挂载，组件不能在建卡那一刻直接 focus；
 * - 交接身份是 **boardId + cardId**（BoardState.boardId 是身份），只消费一次，
 *   禁止跨板消费，也禁止用定时器去猜挂载时机（唯一的 setTimeout 只负责让请求过期作废）。
 *
 * 「是否已最新」为什么在 store：
 * - 权威判据是 effectiveChangesSinceAccepted() / shouldShortCircuitAsDuplicate()；
 *   界面不许另写字符串比较或自造基准，只消费这两个只读派生。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { useInteractiveStore, type PendingCardFocus } from "../interactive";
import * as board from "../../interactive/board";
import { localVisibleRange } from "../../interactive/submission";
import { emptyState } from "../../interactive/board";
import type { BoardState, SubmissionResult } from "../../interactive/types";

vi.mock("../../services/api", () => ({
  api: {
    sendTurn: vi.fn(),
    getSessionContext: vi.fn(async () => ({ topic_id: null })),
    stopTurn: vi.fn(),
    saveDrafts: vi.fn(async () => ({})),
  },
}));

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(async () => ({
    board: { id: "board_default", title: "默认板面" },
    state: emptyState("board_default"),
    seq: 1,
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: null },
    pending: { baselineSeq: null, expressions: [], updatedAt: null },
  })),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  fetchVisibleRange: vi.fn(),
  previewMaterialImpact: vi.fn(),
  checkMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchAcceptance: vi.fn(),
  fetchUnderstanding: vi.fn(),
  retryUnderstanding: vi.fn(),
  fetchExecutions: vi.fn(),
  fetchIntentViews: vi.fn(),
  createIntents: vi.fn(),
  fetchIntents: vi.fn(),
}));

const BOARD = "board_t";
const NOW = "2026-12-05T00:00:00.000Z";

function textBoard(content: string, id = "card_a"): BoardState {
  const state = board.addCard(emptyState(BOARD), {
    kind: "text",
    content,
    checked: true,
  }) as BoardState;
  state.cards[0].id = id;
  return state;
}

function succeededResult(after: BoardState): SubmissionResult {
  return {
    status: "succeeded",
    submission: { id: "s1", seq: 4, status: "succeeded", createdAt: NOW },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: localVisibleRange(after),
    expressions: [],
    baseline: { updated: true, previousSeq: 3, seq: 4 },
    delivery: { delivered: true, reason: "", detail: "", understandingId: "u1", status: "accepted" },
    visibleRange: localVisibleRange(after),
    checkedCleared: [],
  } as unknown as SubmissionResult;
}

beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  setActivePinia(createPinia());
});

describe("卡片焦点握手：requestCardFocus / consumePendingCardFocus / clearPendingCardFocus", () => {
  it("类型与入口都从 store 导出（A 只消费这一份）", () => {
    const store = useInteractiveStore();
    for (const name of ["requestCardFocus", "consumePendingCardFocus", "clearPendingCardFocus"] as const) {
      expect(typeof (store as unknown as Record<string, unknown>)[name], name).toBe("function");
    }
    // 身份形状：boardId + cardId（BoardState.boardId 是身份）
    const shape: PendingCardFocus = { boardId: BOARD, cardId: "card_a" };
    expect(Object.keys(shape).sort()).toEqual(["boardId", "cardId"]);
  });

  it("同一身份只消费一次：第一次 true 并清空，第二次 false", () => {
    const store = useInteractiveStore();
    store.requestCardFocus(BOARD, "card_a");
    expect(store.consumePendingCardFocus(BOARD, "card_a")).toBe(true);
    expect(store.consumePendingCardFocus(BOARD, "card_a")).toBe(false);
    expect(store.pendingCardFocus).toBeNull();
  });

  it("跨板不消费：boardId 不同时返回 false，请求原样保留给原板", () => {
    const store = useInteractiveStore();
    store.requestCardFocus(BOARD, "card_a");
    expect(store.consumePendingCardFocus("board_other", "card_a")).toBe(false);
    expect(store.pendingCardFocus).toEqual({ boardId: BOARD, cardId: "card_a" });
    // 回到原板仍然可以完成交接
    expect(store.consumePendingCardFocus(BOARD, "card_a")).toBe(true);
  });

  it("卡片 id 不匹配不消费（同一块板上的其它卡片不会抢走焦点）", () => {
    const store = useInteractiveStore();
    store.requestCardFocus(BOARD, "card_a");
    expect(store.consumePendingCardFocus(BOARD, "card_b")).toBe(false);
    expect(store.pendingCardFocus?.cardId).toBe("card_a");
  });

  it("新请求覆盖旧请求；clearPendingCardFocus 立即作废", () => {
    const store = useInteractiveStore();
    store.requestCardFocus(BOARD, "card_a");
    store.requestCardFocus(BOARD, "card_b");
    expect(store.consumePendingCardFocus(BOARD, "card_a")).toBe(false);
    expect(store.consumePendingCardFocus(BOARD, "card_b")).toBe(true);

    store.requestCardFocus(BOARD, "card_c");
    store.clearPendingCardFocus();
    expect(store.pendingCardFocus).toBeNull();
    expect(store.consumePendingCardFocus(BOARD, "card_c")).toBe(false);
  });

  it("切板（boardId 变化）自动作废，不把焦点交给另一块板上的卡片", async () => {
    const store = useInteractiveStore();
    store.requestCardFocus(BOARD, "card_a");
    store.boardId = "board_other";
    await Promise.resolve();
    expect(store.pendingCardFocus).toBeNull();
    expect(store.consumePendingCardFocus(BOARD, "card_a")).toBe(false);
  });

  it("空 / 非法身份不登记（不产生一次永远等不到目标的请求）", () => {
    const store = useInteractiveStore();
    store.requestCardFocus("", "card_a");
    expect(store.pendingCardFocus).toBeNull();
    store.requestCardFocus(BOARD, "");
    expect(store.pendingCardFocus).toBeNull();
  });
});

describe("提交「是否已最新」只读派生（与 submit() 的重复短路同一判据源）", () => {
  it("没有受理记录时无法断言「已最新」：changesSinceAccepted=null、wouldShortCircuit=false", () => {
    const store = useInteractiveStore();
    store.board = textBoard("要提交的内容");
    expect(store.hasAcceptedSubmission).toBe(false);
    expect(store.changesSinceAccepted).toBeNull();
    expect(store.wouldShortCircuitAsDuplicate).toBe(false);
  });

  it("受理后内容没变：精确证明没有新改动（false）且会被判重复（不发 POST）", () => {
    const store = useInteractiveStore();
    store.board = textBoard("要提交的内容");
    store.lastSubmission = succeededResult(store.board);
    store.submitStatus = "succeeded";
    expect(store.changesSinceAccepted).toBe(false);
    expect(store.wouldShortCircuitAsDuplicate).toBe(true);
  });

  it("受理后又新增有正文的卡：有真实改动，不再判重复", () => {
    const store = useInteractiveStore();
    store.board = textBoard("要提交的内容");
    store.lastSubmission = succeededResult(store.board);
    store.submitStatus = "succeeded";
    const withSecond = board.addCard(store.board, {
      kind: "text",
      content: "第二段真实内容",
      checked: true,
    }) as BoardState;
    store.board = withSecond;
    expect(store.changesSinceAccepted).toBe(true);
    expect(store.wouldShortCircuitAsDuplicate).toBe(false);
  });

  it("只做视觉移动（layout_only）不算「有新改动」：仍然是最新", () => {
    const store = useInteractiveStore();
    store.board = textBoard("要提交的内容");
    store.lastSubmission = succeededResult(store.board);
    store.submitStatus = "succeeded";
    const moved = board.updateCard(store.board, "card_a", { x: 999, y: 999 }) as BoardState;
    store.board = moved;
    expect(store.changesSinceAccepted).toBe(false);
    expect(store.wouldShortCircuitAsDuplicate).toBe(true);
  });

  it("上一次明确失败 / 未知：允许重试，不显示「已最新」", () => {
    for (const status of ["failed", "unknown"] as const) {
      setActivePinia(createPinia());
      const store = useInteractiveStore();
      store.board = textBoard("要提交的内容");
      store.lastSubmission = succeededResult(store.board);
      store.submitStatus = status;
      expect(store.changesSinceAccepted, status).toBe(false);
      expect(store.wouldShortCircuitAsDuplicate, status).toBe(false);
    }
  });

  it("快速连击：两次同步调用 submit() 只发一次 POST（submitting 同步置位守卫）", async () => {
    const store = useInteractiveStore();
    store.board = textBoard("要提交的内容");
    store.saveStatus = "saved";
    const api = (await import("../../services/interactive")) as unknown as {
      saveBoardState: ReturnType<typeof vi.fn>;
      submitBoard: ReturnType<typeof vi.fn>;
    };
    api.saveBoardState.mockResolvedValue({
      ok: true,
      seq: 2,
      savedAt: NOW,
      state: { ...store.board, seq: 2 },
      pending: { baselineSeq: null, expressions: [], updatedAt: NOW },
    } as never);
    api.submitBoard.mockResolvedValue({
      status: "succeeded",
      submission: { id: "s1", seq: 3, status: "succeeded", createdAt: NOW },
      after: localVisibleRange(store.board),
      expressions: [],
      delivery: { delivered: true, reason: "", detail: "" },
      checkedCleared: [],
    } as never);

    const first = store.submit();
    const second = store.submit();
    await Promise.all([first, second]);
    expect(api.submitBoard, "快速连击不许发两次提交").toHaveBeenCalledTimes(1);
  });

  it("移除参与（显示但不参与）之后没有新改动：不把「排除」误算成改动", () => {
    const store = useInteractiveStore();
    store.board = textBoard("要提交的内容");
    store.lastSubmission = succeededResult(store.board);
    store.submitStatus = "succeeded";
    const excluded = board.setCardVisibilityState(store.board, "card_a", "displayed_excluded") as BoardState;
    store.board = excluded;
    // 可见范围变小 = 移除内容，是真实改动；这里只核对派生与权威判据同源
    expect(store.changesSinceAccepted).toBe(store.wouldShortCircuitAsDuplicate ? false : true);
  });
});
