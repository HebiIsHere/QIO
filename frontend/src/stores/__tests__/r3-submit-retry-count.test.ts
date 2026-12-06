/**
 * 第三轮返修 3：确认提交失败后直接重试；同一笔逻辑提交按稳定原因统计连续失败。
 *
 * 验收矩阵：
 * - A、A、A 第三次才附失败码；
 * - A、A、B、A 不显示失败码（原因变化从 1 开始）；
 * - 同因第三次后重试成功清空；
 * - 未知回执不计次（仍走同一请求身份的查证路径）；
 * - 三个不同的无结构化原因不显示失败码，也不累计同因次数；
 * - 查证确认受理清掉旧计数：之后再失败从 1 开始。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import * as imApi from "../../services/interactive";
import { addCard, emptyState } from "../../interactive/board";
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

const BOARD_ID = "board_retry";
const STAMP = "2026-12-06T00:00:00.000Z";

function boardState(): BoardState {
  return addCard(emptyState(BOARD_ID), {
    kind: "text",
    content: "这次要提交的文字",
    checked: true,
    participation: "included",
  });
}

function rejection(reason: string) {
  return Object.assign(new Error("明确拒绝：" + reason), {
    status: 400,
    payload: { error: reason },
  });
}

/** 200 响应但明确失败（没有稳定错误码，只有展示文案）。 */
function failedResult(error = "提交处理失败：服务端没能处理这次提交"): SubmissionResult {
  return {
    status: "failed",
    submission: { id: "s2", seq: 2, status: "failed", createdAt: STAMP, error },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: { cards: [], groups: [], links: [], selection: [], empty: true },
    expressions: [],
    baseline: { updated: false, previousSeq: 1, seq: 1 },
    delivery: { delivered: false, status: "failed", reason: "提交未成功：没有调用 QIO", detail: error },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: true },
    checkedCleared: [],
  } as never;
}

/** 查证接口按请求身份回显受理事实（同一次提交的服务端原记录）。 */
function acceptanceForTurn(turnId: string) {
  return async (_boardId: string, clientRequestId: string) =>
    ({
      acceptance: {
        clientRequestId,
        submissionId: "s1",
        status: "succeeded",
        delivery: {
          delivered: true,
          status: "accepted",
          turnId,
          boardId: BOARD_ID,
          submissionId: "s1",
          reason: "",
          detail: "",
        },
        understandingStatus: "accepted",
        createdAt: STAMP,
      },
    }) as never;
}

function succeeded(state: BoardState): SubmissionResult {
  return {
    status: "succeeded",
    submission: { id: "s1", seq: 2, status: "succeeded", createdAt: STAMP },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: { cards: state.cards, groups: [], links: [], selection: [], empty: false },
    expressions: [],
    baseline: { updated: true, previousSeq: 1, seq: 2 },
    delivery: { delivered: true, reason: "", detail: "", status: "accepted", turnId: "turn_1" },
    visibleRange: { cards: [], groups: [], links: [], selection: [], empty: false },
    checkedCleared: [],
  } as never;
}

async function readyStore(): Promise<{ store: ReturnType<typeof useInteractiveStore>; state: BoardState }> {
  const state = boardState();
  vi.mocked(imApi.fetchBoardState).mockResolvedValue({
    board: { id: BOARD_ID, title: "重试测试板" },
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
  store.boardId = BOARD_ID;
  await store.load();
  await flushPromises();
  return { store, state };
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("确认失败后的连续同因计数", () => {
  it("A、A、A：前两次只给原因，第三次才附失败码", async () => {
    const { store } = await readyStore();
    vi.mocked(imApi.submitBoard).mockRejectedValue(rejection("same_reason"));

    await store.submit();
    expect(store.submitFailureCount).toBe(1);
    expect(store.submitFailureCode).toBeNull();

    await store.submit();
    expect(store.submitFailureCount).toBe(2);
    expect(store.submitFailureCode).toBeNull();

    await store.submit();
    expect(store.submitFailureCount).toBe(3);
    expect(store.submitFailureCode).toBe("same_reason");
  });

  it("A、A、B、A：原因变化从 1 开始并收起旧码", async () => {
    const { store } = await readyStore();
    vi.mocked(imApi.submitBoard)
      .mockRejectedValueOnce(rejection("reason_a"))
      .mockRejectedValueOnce(rejection("reason_a"))
      .mockRejectedValueOnce(rejection("reason_b"))
      .mockRejectedValueOnce(rejection("reason_a"));

    await store.submit();
    await store.submit();
    expect(store.submitFailureCount).toBe(2);
    await store.submit();
    expect(store.submitFailureCount).toBe(1);
    expect(store.submitFailureReasonKey).toBe("reason_b");
    expect(store.submitFailureCode).toBeNull();
    await store.submit();
    expect(store.submitFailureCount).toBe(1);
    expect(store.submitFailureCode).toBeNull();
  });

  it("同因第三次后重试成功：次数与失败码清空", async () => {
    const { store, state } = await readyStore();
    vi.mocked(imApi.submitBoard)
      .mockRejectedValueOnce(rejection("same_reason"))
      .mockRejectedValueOnce(rejection("same_reason"))
      .mockRejectedValueOnce(rejection("same_reason"))
      .mockResolvedValueOnce(succeeded(state));

    await store.submit();
    await store.submit();
    await store.submit();
    expect(store.submitFailureCode).toBe("same_reason");
    await store.submit();
    expect(store.submitStatus).toBe("succeeded");
    expect(store.submitFailureCount).toBe(0);
    expect(store.submitFailureCode).toBeNull();
  });

  it("三个不同的无结构化原因：不显示失败码，并中断同因连续计数", async () => {
    const { store } = await readyStore();
    vi.mocked(imApi.submitBoard)
      .mockRejectedValueOnce(Object.assign(new Error("拒绝一"), { status: 400, payload: { detail: "拒绝一" } }))
      .mockRejectedValueOnce(Object.assign(new Error("拒绝二"), { status: 400 }))
      .mockResolvedValueOnce(failedResult("服务端处理失败：写入失败"));

    for (const attempt of [1, 2, 3]) {
      await store.submit();
      expect(store.submitStatus, "第 " + attempt + " 次都是明确失败").toBe("failed");
      // 识别不了实际原因 → 一次也不累计（旧实现会统一归成 submission_rejected / submission_failed）
      expect(store.submitFailureCount, "第 " + attempt + " 次不计同因次数").toBe(0);
      expect(store.submitFailureCode).toBeNull();
    }
  });

  it("查证确认受理后清掉旧计数：再失败从 1 开始", async () => {
    const { store } = await readyStore();
    vi.mocked(imApi.submitBoard)
      // ① 明确结构化失败：count = 1
      .mockRejectedValueOnce(rejection("same_reason"))
      // ② 未知回执（不计次），按同一身份查证命中 → 受理成功，旧计数清掉
      .mockRejectedValueOnce(Object.assign(new Error("断线"), { status: undefined }))
      // ③ 再失败：从 1 开始（旧计数若没清，这里会是 2）
      .mockRejectedValueOnce(rejection("same_reason"));
    vi.mocked(imApi.fetchAcceptance).mockImplementation(acceptanceForTurn("turn_lookup") as never);

    await store.submit();
    expect(store.submitFailureCount).toBe(1);

    await store.submit();
    expect(imApi.fetchAcceptance, "查证按同一请求身份进行").toHaveBeenCalledTimes(1);
    expect(store.submitStatus).toBe("succeeded");
    expect(store.submitFailureCount).toBe(0);
    expect(store.submitFailureCode).toBeNull();

    await store.submit();
    expect(store.submitFailureCount).toBe(1);
    expect(store.submitFailureReasonKey).toBe("same_reason");
    expect(store.submitFailureCode).toBeNull();
  });

  it("未知回执不计次；同一请求身份继续查证", async () => {
    const { store } = await readyStore();
    vi.mocked(imApi.submitBoard).mockRejectedValue(Object.assign(new Error("断线"), { status: undefined }));
    vi.mocked(imApi.fetchAcceptance).mockResolvedValue({ acceptance: null, reason: "没有记录" } as never);

    await store.submit();
    expect(store.submitStatus).toBe("unknown");
    expect(store.submitFailureCount).toBe(0);
    expect(store.submitFailureCode).toBeNull();
    expect(imApi.fetchAcceptance).toHaveBeenCalled();
  });
});
