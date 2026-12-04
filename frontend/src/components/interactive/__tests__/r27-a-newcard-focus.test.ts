/**
 * A 组（契约 §2.1）：新建文字卡的焦点握手。
 *
 * 验收口径：
 * 1. 「添加」菜单新建文字卡 → 卡片可见且选中 → 焦点与光标进入正文，第一个字直接写进这张卡；
 * 2. 握手只用「boardId + cardId」双键：切到别的板绝不把它消费到别人的卡片上；
 * 3. 既有双击空白处建卡路径继续可用（同一个共享通道）；
 * 4. 不靠 setTimeout 猜挂载时机（请求只在卡片实例挂载这一真实事件上被消费）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import BoardCanvas from "../BoardCanvas.vue";
import AddMenu from "../AddMenu.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import {
  consumePendingCardFocus,
  hasLocalPendingCardFocus,
  requestCardFocus,
} from "../../../interactive/cardFocus";
import type { BoardState } from "../../../interactive/types";

const VIEW_W = 900;
const VIEW_H = 700;

let canvas: VueWrapper | null = null;
let menu: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;

function mountCanvas(): VueWrapper {
  const wrapper = mount(BoardCanvas, { attachTo: document.body });
  const view = wrapper.get(".board-viewport").element as HTMLElement;
  const shell = wrapper.get(".board-shell").element as HTMLElement;
  const rect = (left: number, top: number, width: number, height: number) =>
    ({ left, top, right: left + width, bottom: top + height, width, height, x: left, y: top, toJSON: () => ({}) }) as DOMRect;
  view.getBoundingClientRect = () => rect(0, 0, VIEW_W, VIEW_H);
  shell.getBoundingClientRect = () => rect(0, 0, VIEW_W, VIEW_H);
  Object.defineProperty(view, "clientWidth", { value: VIEW_W, configurable: true });
  Object.defineProperty(view, "clientHeight", { value: VIEW_H, configurable: true });
  return wrapper;
}

async function flush(times = 6): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await new Promise<void>((resolve) => {
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
      else setTimeout(resolve, 16);
    });
    await nextTick();
  }
}

async function addTextCard(): Promise<void> {
  menu = mount(AddMenu, { attachTo: document.body });
  await menu.get('[data-im="add-menu"]').trigger("click");
  await menu.get('[data-im="add-text"]').trigger("click");
  await flush();
}

function dblclick(x: number, y: number): MouseEvent {
  return new MouseEvent("dblclick", { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true });
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  store = useInteractiveStore();
  store.board = { ...emptyState("board_t") } as BoardState;
  vi.spyOn(store, "commit").mockImplementation((next: BoardState, label: string) => {
    void label;
    store.board = { ...next, boardId: store.boardId };
  });
});

afterEach(() => {
  canvas?.unmount();
  canvas = null;
  menu?.unmount();
  menu = null;
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

describe("添加菜单 → 新文字卡聚焦", () => {
  it("新建文字卡：卡片可见且选中，焦点在正文，直接输入即写进这张卡的草稿", async () => {
    canvas = mountCanvas();
    await flush();
    await addTextCard();

    expect(store.board!.cards).toHaveLength(1);
    const created = store.board!.cards[0];
    expect(store.board!.selection).toEqual([created.id]);
    expect(canvas.find('[data-im="card"]').exists()).toBe(true);

    const area = canvas.get('[data-im="card-editor"]').element as HTMLTextAreaElement;
    expect(document.activeElement, "焦点必须在正文编辑区").toBe(area);
    expect(area.readOnly).toBe(false);

    area.value = "第一行";
    area.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(store.cardDraftText(created.id)).toBe("第一行");
  });

  it("同一拍切到别的板：这次请求不消费到别人的卡片上（双键匹配）", async () => {
    canvas = mountCanvas();
    await flush();
    menu = mount(AddMenu, { attachTo: document.body });
    await menu.get('[data-im="add-menu"]').trigger("click");
    await menu.get('[data-im="add-text"]').trigger("click");
    // 提交之后、卡片挂载之前切板：请求必须作废
    const created = store.board!.cards[0];
    store.boardId = "board_other";
    store.board = { ...emptyState("board_other") } as BoardState;
    await flush();
    expect(canvas.find('[data-im="card-editor"]').exists()).toBe(false);

    // 回到原板：卡片还在，但不会再突然进入编辑 / 抢焦点
    store.boardId = "board_t";
    store.board = { ...emptyState("board_t"), cards: [created], selection: [created.id] } as BoardState;
    await flush();
    expect(canvas.find('[data-im="card-editor"]').exists()).toBe(false);
  });

  it("双击空白处建卡仍走同一条焦点路径（既有行为不回退）", async () => {
    canvas = mountCanvas();
    await flush();
    canvas.get(".board-viewport").element.dispatchEvent(dblclick(420, 320));
    await flush();
    expect(store.board!.cards).toHaveLength(1);
    const area = canvas.get('[data-im="card-editor"]').element as HTMLTextAreaElement;
    expect(document.activeElement).toBe(area);
  });
});

describe("编辑退出（Esc）", () => {
  it("正文里按 Esc 结束编辑，草稿与卡片内容都还在", async () => {
    store.board = {
      ...emptyState("board_t"),
      cards: [
        {
          id: "c1",
          kind: "text",
          content: "已有正文",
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
          createdAt: "2026-12-05T00:00:00.000Z",
          updatedAt: "2026-12-05T00:00:00.000Z",
        },
      ],
      selection: ["c1"],
    } as BoardState;
    canvas = mountCanvas();
    await flush();
    await canvas.get('[data-im="card-edit"]').trigger("click");
    await flush();
    const area = canvas.get('[data-im="card-editor"]').element as HTMLTextAreaElement;
    area.value = "改了但没确认";
    area.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    area.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await flush();
    // Esc 结束编辑 = 走既有 finishEdit 路径（与点卡外空白同一条）：有改动就形成一次正式编辑，
    // 没有改动只收回草稿；编辑面收起，输入不丢。
    expect(canvas.find('[data-im="card-editor"]').exists()).toBe(false);
    expect(store.board!.cards[0].content).toBe("改了但没确认");
    expect(store.cardDraftText("c1")).toBe("改了但没确认");
  });
});

describe("文字卡正文的鼠标 / 键盘进入（PDF 01）", () => {
  function boardWithText(selection: string[] = ["c1"]): BoardState {
    return {
      ...emptyState("board_t"),
      cards: [
        {
          id: "c1",
          kind: "text",
          content: "已有正文",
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
          createdAt: "2026-12-05T00:00:00.000Z",
          updatedAt: "2026-12-05T00:00:00.000Z",
        },
      ],
      selection,
    } as BoardState;
  }

  it("双击卡片正文进入编辑并把焦点放进正文", async () => {
    store.board = boardWithText();
    canvas = mountCanvas();
    await flush();
    const body = canvas.get('[data-im="card-body"]').element;
    body.dispatchEvent(new MouseEvent("dblclick", { bubbles: true, cancelable: true }));
    await flush();
    const area = canvas.get('[data-im="card-editor"]').element as HTMLTextAreaElement;
    expect(document.activeElement).toBe(area);
  });

  it("选中的卡片是键盘停靠点：Enter 进入编辑", async () => {
    store.board = boardWithText();
    canvas = mountCanvas();
    await flush();
    const cardEl = canvas.get('[data-im="card"]').element as HTMLElement;
    expect(cardEl.getAttribute("tabindex")).toBe("0");
    cardEl.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    await flush();
    expect(canvas.find('[data-im="card-editor"]').exists()).toBe(true);
  });

  it("未选中的卡片不抢 Tab 序列（tabindex=-1）", async () => {
    store.board = boardWithText([]);
    canvas = mountCanvas();
    await flush();
    expect(canvas.get('[data-im="card"]').element.getAttribute("tabindex")).toBe("-1");
  });
});

describe("焦点通道自身是防御式的", () => {
  it("boardId 不匹配时不消费，也不留本地残值", () => {
    const api: Record<string, unknown> = {};
    requestCardFocus(api, "board_a", "c1");
    expect(hasLocalPendingCardFocus()).toBe(true);
    expect(consumePendingCardFocus(api, "board_b", "c1")).toBe(false);
    expect(consumePendingCardFocus(api, "board_a", "c2")).toBe(false);
    expect(consumePendingCardFocus(api, "board_a", "c1")).toBe(true);
    // 只消费一次
    expect(consumePendingCardFocus(api, "board_a", "c1")).toBe(false);
  });

  it("共享 API 就绪时一律走共享 API（本地队列不产生第二份待处理状态）", () => {
    const calls: string[] = [];
    let pending: string | null = null;
    const shared = {
      requestCardFocus: (boardId: string, cardId: string) => {
        pending = boardId + ":" + cardId;
        calls.push("request:" + boardId + ":" + cardId);
      },
      consumePendingCardFocus: (boardId: string, cardId: string) => {
        if (pending !== boardId + ":" + cardId) return false;
        pending = null;
        return true;
      },
      clearPendingCardFocus: () => {
        pending = null;
        calls.push("clear");
      },
    };
    requestCardFocus(shared, "board_a", "c1");
    expect(hasLocalPendingCardFocus()).toBe(false);
    expect(calls).toEqual(["request:board_a:c1"]);
    expect(consumePendingCardFocus(shared, "board_a", "c1")).toBe(true);
    expect(consumePendingCardFocus(shared, "board_a", "c1")).toBe(false);
  });
});
