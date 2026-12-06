/**
 * 第三轮返修 1：正式保存后的草稿清除必须收敛到真实服务端事实。
 *
 * 真实缺陷：新卡草稿从未上传过（立即刷新），刷新后本机 cleared 依据登记了清除；
 * 服务端本来就没有这份草稿（removed 请求返回 cleared: []），旧实现把「本来就没有」
 * 当成「服务器没有确认删除」，于是三张卡都显示「草稿清除还没同步成功」。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { flushPromises } from "@vue/test-utils";
import { useInteractiveStore } from "../interactive";
import * as imApi from "../../services/interactive";
import { addCard, emptyState } from "../../interactive/board";
import { cardDraftKey, cardLocalDraftStorageKey, readCardLocalDraft, writeCardLocalClear } from "../../interactive/drafts";
import type { BoardState, BoardStateResponse } from "../../interactive/types";

vi.mock("../../services/interactive", () => ({
  fetchBoardState: vi.fn(),
  fetchVisibleRange: vi.fn(),
  saveBoardState: vi.fn(),
  saveDrafts: vi.fn(),
  previewMaterialImpact: vi.fn(),
  submitBoard: vi.fn(),
  fetchIntents: vi.fn(),
  approveIntent: vi.fn(),
  rejectIntent: vi.fn(),
  batchDecide: vi.fn(),
  advanceIntent: vi.fn(),
  updateIntentPreview: vi.fn(),
}));

const BOARD_ID = "board_clear";
const CARD_ID = "c_clear";
const STAMP = "2026-12-06T00:00:00.000Z";

function seededBoard(): BoardState {
  return addCard(emptyState(BOARD_ID), {
    id: CARD_ID,
    kind: "text",
    content: "已正式保存的正文",
    checked: true,
    participation: "included",
  });
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.useFakeTimers();
  const state = seededBoard();
  vi.mocked(imApi.fetchBoardState).mockResolvedValue({
    board: { id: BOARD_ID, title: "清除测试板" },
    state,
    seq: 1,
    baseline: null,
    submissions: [],
    drafts: { drafts: {}, updatedAt: STAMP },
  } as BoardStateResponse);
  vi.mocked(imApi.saveBoardState).mockResolvedValue({ ok: true, seq: 1, savedAt: STAMP, state } as never);
  vi.mocked(imApi.fetchVisibleRange).mockResolvedValue({ visibleRange: null } as never);
  vi.mocked(imApi.fetchIntents).mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false } as never);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

async function loadWithClearedRecord(): Promise<ReturnType<typeof useInteractiveStore>> {
  writeCardLocalClear(CARD_ID, { boardId: BOARD_ID, seq: 1 });
  const store = useInteractiveStore();
  store.boardId = BOARD_ID;
  await store.load();
  await flushPromises();
  return store;
}

describe("草稿清除按服务端真实结果收敛", () => {
  it("服务端本来就没有这份草稿（cleared 为空）：收敛到完成，不显示未同步告警", async () => {
    vi.mocked(imApi.saveDrafts).mockResolvedValue({
      drafts: {},
      rev: 1,
      keyVersions: {},
      cleared: [],
    } as never);
    const store = await loadWithClearedRecord();
    expect(store.draftRemovalStateFor(cardDraftKey(CARD_ID)).status).toBe("pending");

    await vi.advanceTimersByTimeAsync(900);
    await flushPromises();

    expect(imApi.saveDrafts).toHaveBeenCalled();
    const removal = store.draftRemovalStateFor(cardDraftKey(CARD_ID));
    expect(removal.status, "服务端已经确认没有这份草稿，应收敛到完成").toBe("idle");
    expect(readCardLocalDraft(CARD_ID), "确认清除后本机依据也要清掉").toBeNull();
    expect(localStorage.getItem(cardLocalDraftStorageKey(CARD_ID))).toBeNull();
  });

  it("服务端回执明确 cleared：同样收敛到完成", async () => {
    vi.mocked(imApi.saveDrafts).mockResolvedValue({
      drafts: {},
      rev: 1,
      keyVersions: {},
      cleared: [cardDraftKey(CARD_ID)],
    } as never);
    const store = await loadWithClearedRecord();
    await vi.advanceTimersByTimeAsync(900);
    await flushPromises();
    expect(store.draftRemovalStateFor(cardDraftKey(CARD_ID)).status).toBe("idle");
    expect(readCardLocalDraft(CARD_ID)).toBeNull();
  });

  it("服务端仍保有同一键：保留冲突/失败状态，不假装清除成功", async () => {
    vi.mocked(imApi.saveDrafts).mockResolvedValue({
      drafts: { [cardDraftKey(CARD_ID)]: "服务器上另一份文字" },
      rev: 2,
      keyVersions: { [cardDraftKey(CARD_ID)]: 2 },
      cleared: [],
    } as never);
    const store = await loadWithClearedRecord();
    await vi.advanceTimersByTimeAsync(900);
    await flushPromises();
    const removal = store.draftRemovalStateFor(cardDraftKey(CARD_ID));
    expect(removal.status).toBe("error");
    expect(removal.error || "").toContain("服务器没有确认这次删除");
    expect(readCardLocalDraft(CARD_ID), "服务器那份还在：本机 cleared 依据必须保留").not.toBeNull();
  });
});
