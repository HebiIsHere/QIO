/**
 * C 组 #7：双击建卡 / 点「编辑」之后，焦点必须真的进入正文（回归用例）。
 *
 * 现象：双击空白处新建文字卡，提示「可以直接输入」，但键盘事件仍落在板面上；
 * 点「编辑」后焦点停在编辑按钮上，用户必须先手动点一下正文才能打字。
 *
 * 规则（本轮实现）：
 * - 建卡 + 选中仍是**一次**提交（撤销一次回到建卡前），提交成功后按新卡 ID 等待
 *   目标 BoardCard 挂载，再走既有 startEdit() / TextCardEditor.focusLine(0) 路径；
 * - 手动点「编辑」与双击建卡走同一条焦点路径；
 * - 焦点请求是一次性的：切板 / 卸载 / 消费后都不再抢焦点；
 * - 编辑冲突与已有草稿恢复判断保持原样（冲突未决不写草稿）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import BoardCanvas from "../BoardCanvas.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import { cardDraftKey } from "../../../interactive/drafts";
import type { BoardCard, BoardState } from "../../../interactive/types";
import { readEditorText, setEditorText } from "../../../interactive/__tests__/editorHarness";

const VIEW_LEFT = 0;
const VIEW_TOP = 0;
const VIEW_W = 900;
const VIEW_H = 700;
const STAMP = "2026-11-25T00:00:00.000Z";

function mkCard(id: string, patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id,
    kind: "text",
    content: "",
    meta: {},
    x: 100,
    y: 100,
    w: 260,
    h: 170,
    checked: true,
    hidden: false,
    folded: false,
    bookmarked: false,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
    ...patch,
  };
}

function board(cards: BoardCard[], patch: Partial<BoardState> = {}): BoardState {
  return { ...emptyState("board_t"), cards, ...patch };
}

function dblclick(x: number, y: number): MouseEvent {
  return new MouseEvent("dblclick", { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true });
}

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;
let labels: string[];

function mountCanvas(stubGeometry = true): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body });
  if (stubGeometry) {
    const view = wrapper.get(".board-viewport").element as HTMLElement;
    const shell = wrapper.get(".board-shell").element as HTMLElement;
    const rect = (left: number, top: number, width: number, height: number) =>
      ({ left, top, right: left + width, bottom: top + height, width, height, x: left, y: top, toJSON: () => ({}) }) as DOMRect;
    view.getBoundingClientRect = () => rect(VIEW_LEFT, VIEW_TOP, VIEW_W, VIEW_H);
    shell.getBoundingClientRect = () => rect(VIEW_LEFT, VIEW_TOP, VIEW_W, VIEW_H);
    Object.defineProperty(view, "clientWidth", { value: VIEW_W, configurable: true });
    Object.defineProperty(view, "clientHeight", { value: VIEW_H, configurable: true });
  }
  return wrapper;
}

async function flushFrame(times = 5): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await new Promise<void>((resolve) => {
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
      else setTimeout(resolve, 16);
    });
    await nextTick();
  }
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  store = useInteractiveStore();
  store.board = board([]);
  labels = [];
  vi.spyOn(store, "commit").mockImplementation((next: BoardState, label: string) => {
    labels.push(label);
    store.board = { ...next, boardId: store.boardId };
  });
});

afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

describe("双击建卡后的焦点（#7）", () => {
  it("创建成功后焦点与光标直接进入正文，首个中文输入落在新卡草稿里", async () => {
    const w = mountCanvas();
    await flushFrame();
    w.get(".board-viewport").element.dispatchEvent(dblclick(VIEW_LEFT + 420, VIEW_TOP + 320));
    await flushFrame();

    expect(store.board!.cards).toHaveLength(1);
    const created = store.board!.cards[0];
    // 建卡 + 选中是一次提交（撤销一次回到建卡前）
    expect(labels).toEqual(["双击空白处新建文字卡"]);
    expect(store.board!.selection).toEqual([created.id]);
    expect(w.get('[data-im="canvas-notice"]').text()).toContain("可以直接输入");

    const area = w.get('[data-im="card-editor"]').element as HTMLElement;
    expect(document.activeElement, "焦点必须在正文编辑区").toBe(area);
    expect(area.getAttribute("contenteditable")).toBe("true");

    // 首个中文输入：走真实 contenteditable 的输入路径，草稿通道立刻拿到这一份文字
    await setEditorText(area, "中文输入");
    await nextTick();
    expect(store.cardDraftText(created.id)).toBe("中文输入");
  });

  it("手动点「编辑」也把焦点落到正文首行（不再停在编辑按钮上）", async () => {
    const card = mkCard("c1", { content: "已有正文" });
    store.board = board([card], { selection: ["c1"] });
    const w = mountCanvas();
    await flushFrame();

    const button = w.get('[data-im="card-edit"]');
    (button.element as HTMLElement).focus();
    expect(document.activeElement).toBe(button.element);

    await button.trigger("click");
    await flushFrame();
    const area = w.get('[data-im="card-editor"]').element as HTMLElement;
    expect(document.activeElement).toBe(area);
    expect(readEditorText(area).replace(/\n$/, "")).toBe("已有正文");
  });

  it("已有草稿先恢复、再聚焦：打开编辑器不丢用户上次的未完成输入", async () => {
    const card = mkCard("c1", { content: "正式正文" });
    store.board = board([card], { selection: ["c1"] });
    store.setDraft(cardDraftKey("c1"), "未完成草稿");
    const w = mountCanvas();
    await flushFrame();

    await w.get('[data-im="card-edit"]').trigger("click");
    await flushFrame();
    const area = w.get('[data-im="card-editor"]').element as HTMLElement;
    expect(readEditorText(area)).toBe("未完成草稿");
    expect(document.activeElement).toBe(area);
    expect(store.hasCardDraft("c1")).toBe(true);
  });

  it("焦点请求只交给当次的新卡：切板后回到原板不会突然进入编辑", async () => {
    const w = mountCanvas();
    await flushFrame();
    // 同一拍建卡后立刻切板：新卡的挂载被跳过，这次焦点请求必须作废
    w.get(".board-viewport").element.dispatchEvent(dblclick(VIEW_LEFT + 400, VIEW_TOP + 300));
    const createdBoard = store.board!;
    const created = createdBoard.cards[0];
    expect(created).toBeTruthy();
    store.boardId = "board_other";
    store.board = { ...emptyState("board_other") };
    await flushFrame();

    // 回到原板：卡片还在，但不会再自动进入编辑、也不会抢焦点
    store.boardId = "board_t";
    store.board = createdBoard;
    await flushFrame();
    expect(w.find('[data-im="card-editor"]').exists()).toBe(false);
    expect((document.activeElement as HTMLElement | null)?.getAttribute("data-im")).not.toBe("card-editor");
  });
});
