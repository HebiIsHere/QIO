/**
 * C 组 #9：靠近右下边缘双击建卡，卡片必须完整落在可用区（回归用例，组件级）。
 *
 * 现象（856×656 互动窗口约 (777,483) 双击空白）：260px 宽的卡片只在视口露出约 51px，
 * 且与底部操作区重叠。
 *
 * 规则（本轮实现）：
 * - 用 usableScreenBox() 扣掉标题栏 / 底部工具栏 / 聊天浮层之后的**可用矩形**；
 * - 首选左上角按「可用区 − 卡片投影尺寸」夹取（四边、四角、负坐标、缩放后都成立）；
 * - 首选落点被已有卡片占用时，复用 planNewCardSlot 的空位搜索；
 * - 卡片比可用区还大时不缩小卡片，只调视野把它左上角带进可用区；
 * - 建卡位置只在提交前计算一次：提交后不再改任何对象的坐标（快照断言）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import BoardCanvas from "../BoardCanvas.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import { NEW_CARD_SIZE, NEW_TEXT_CARD_SIZE, rectsOverlap } from "../../../interactive/cardLayout";
import { publishChatFrame, resetChatFrameState } from "../../../interactive/chatFrameState";
import type { BoardCard, BoardGroup, BoardState } from "../../../interactive/types";

const VIEW_LEFT = 0;
const VIEW_TOP = 0;
const VIEW_W = 856;
const VIEW_H = 656;
const STAMP = "2026-11-25T00:00:00.000Z";
const TITLEBAR = 32;

interface ScreenBox {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

function mkCard(id: string, x: number, y: number, patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id,
    kind: "text",
    content: "卡片 " + id,
    meta: {},
    x,
    y,
    w: 260,
    h: 170,
    checked: false,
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

function pointer(type: string, x: number, y: number): MouseEvent {
  return new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true });
}

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;
let labels: string[];

function stubGeometry(w: VueWrapper): void {
  const view = w.get(".board-viewport").element as HTMLElement;
  const shell = w.get(".board-shell").element as HTMLElement;
  const rect = (left: number, top: number, width: number, height: number) =>
    ({ left, top, right: left + width, bottom: top + height, width, height, x: left, y: top, toJSON: () => ({}) }) as DOMRect;
  view.getBoundingClientRect = () => rect(VIEW_LEFT, VIEW_TOP, VIEW_W, VIEW_H);
  shell.getBoundingClientRect = () => rect(VIEW_LEFT, VIEW_TOP, VIEW_W, VIEW_H);
  Object.defineProperty(view, "clientWidth", { value: VIEW_W, configurable: true });
  Object.defineProperty(view, "clientHeight", { value: VIEW_H, configurable: true });
}

/** 底部操作区：真实页面里是 [data-im="board-toolbar"]，这里给它一个稳定的屏幕矩形。 */
function stubBottomToolbar(top: number): void {
  const element = document.createElement("div");
  element.setAttribute("data-im", "board-toolbar");
  element.getBoundingClientRect = () =>
    ({ left: 0, top, right: VIEW_W, bottom: VIEW_H, width: VIEW_W, height: VIEW_H - top, x: 0, y: top, toJSON: () => ({}) }) as DOMRect;
  document.body.appendChild(element);
}

function mountCanvas(): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body });
  stubGeometry(wrapper);
  return wrapper;
}

async function flushFrame(times = 4): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await new Promise<void>((resolve) => {
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => resolve());
      else setTimeout(resolve, 16);
    });
    await nextTick();
  }
}

interface ViewState {
  scale: number;
  offsetX: number;
  offsetY: number;
}

function viewState(): ViewState {
  const surface = wrapper!.get(".board-surface").element as HTMLElement;
  const transform = surface.style.transform;
  const scaleMatch = /scale\(([\d.eE+-]+)\)/.exec(transform);
  const translateMatch = /translate\((-?[\d.eE+-]+)px,\s*(-?[\d.eE+-]+)px\)/.exec(transform);
  return {
    scale: scaleMatch ? Number(scaleMatch[1]) : Number.NaN,
    offsetX: translateMatch ? Number(translateMatch[1]) : 0,
    offsetY: translateMatch ? Number(translateMatch[2]) : 0,
  };
}

function screenRectOf(card: BoardCard): ScreenBox {
  const state = viewState();
  return {
    left: card.x * state.scale + state.offsetX,
    top: card.y * state.scale + state.offsetY,
    right: (card.x + card.w) * state.scale + state.offsetX,
    bottom: (card.y + card.h) * state.scale + state.offsetY,
  };
}

function usableBox(): ScreenBox {
  return { left: 0, top: TITLEBAR, right: VIEW_W, bottom: VIEW_H };
}

function expectInside(box: ScreenBox, area: ScreenBox, tolerance = 1): void {
  expect(box.left).toBeGreaterThanOrEqual(area.left - tolerance);
  expect(box.top).toBeGreaterThanOrEqual(area.top - tolerance);
  expect(box.right).toBeLessThanOrEqual(area.right + tolerance);
  expect(box.bottom).toBeLessThanOrEqual(area.bottom + tolerance);
}

function createdCard(): BoardCard {
  const cards = store.board!.cards;
  expect(cards).toHaveLength(1);
  return cards[0];
}

beforeEach(() => {
  localStorage.clear();
  resetChatFrameState();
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
  resetChatFrameState();
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

describe("双击建卡落在可用区（#9）", () => {
  it("右下边缘（856×656 窗口的 (777,483)）：新卡完整可见，不再与底部操作区重叠", async () => {
    stubBottomToolbar(560);
    const w = mountCanvas();
    await flushFrame();
    w.get(".board-viewport").element.dispatchEvent(dblclick(777, 483));
    await flushFrame();

    const created = createdCard();
    expect({ w: created.w, h: created.h }).toEqual(NEW_TEXT_CARD_SIZE);
    const box = screenRectOf(created);
    expectInside(box, { left: 0, top: TITLEBAR, right: VIEW_W, bottom: 560 });
    // 夹取后的左上角就是「可用区右下角 − 卡片尺寸」（双击只建文字卡：紧凑初始尺寸）
    expect({ x: created.x, y: created.y }).toEqual({ x: VIEW_W - NEW_TEXT_CARD_SIZE.w, y: 560 - NEW_TEXT_CARD_SIZE.h });
    expect(labels).toEqual(["双击空白处新建文字卡"]);
    expect(store.board!.selection).toEqual([created.id]);
  });

  it("四个角与四条边：卡片都完整落在可用区", async () => {
    stubBottomToolbar(560);
    const clicks: Array<[number, number]> = [
      [0, 0],
      [VIEW_W - 1, 0],
      [0, VIEW_H - 1],
      [VIEW_W - 1, VIEW_H - 1],
      [VIEW_W / 2, 0],
      [VIEW_W / 2, VIEW_H - 1],
      [0, VIEW_H / 2],
      [VIEW_W - 1, VIEW_H / 2],
    ];
    for (const [x, y] of clicks) {
      store.board = board([]);
      wrapper?.unmount();
      document.body.innerHTML = "";
      resetChatFrameState();
      stubBottomToolbar(560);
      const w = mountCanvas();
      await flushFrame();
      w.get(".board-viewport").element.dispatchEvent(dblclick(x, y));
      await flushFrame();
      const created = createdCard();
      expectInside(screenRectOf(created), { left: 0, top: TITLEBAR, right: VIEW_W, bottom: 560 });
      expect(created.w).toBe(NEW_TEXT_CARD_SIZE.w);
      expect(created.h).toBe(NEW_TEXT_CARD_SIZE.h);
    }
  });

  it("负坐标区域：卡片落在指针对应的板面坐标，并且仍然完整可见", async () => {
    stubBottomToolbar(560);
    const w = mountCanvas();
    await flushFrame();
    const view = w.get(".board-viewport").element as HTMLElement;
    // 先平移到负坐标区
    view.dispatchEvent(pointer("pointerdown", 20, 20));
    window.dispatchEvent(pointer("pointermove", 1020, 720));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", 1020, 720));
    await nextTick();

    // 真实双击 = 两次 pointerdown/up + 一次 dblclick（新的一次按下会清掉平移留下的抑制窗口）
    for (let i = 0; i < 2; i += 1) {
      view.dispatchEvent(pointer("pointerdown", 500, 300));
      window.dispatchEvent(pointer("pointerup", 500, 300));
      await nextTick();
    }
    // 屏幕 (500,300) 对应板面 (-500,-400)
    view.dispatchEvent(dblclick(500, 300));
    await flushFrame();
    const created = createdCard();
    expect({ x: created.x, y: created.y }).toEqual({ x: -500, y: -400 });
    expectInside(screenRectOf(created), { left: 0, top: TITLEBAR, right: VIEW_W, bottom: 560 });
  });

  it("缩放后右下角双击：卡片按投影尺寸被夹进可用区，板面尺寸不变", async () => {
    stubBottomToolbar(560);
    const w = mountCanvas();
    await flushFrame();
    const view = w.get(".board-viewport").element as HTMLElement;
    view.dispatchEvent(
      new WheelEvent("wheel", { clientX: VIEW_W / 2, clientY: VIEW_H / 2, deltaY: -462, deltaMode: 0, bubbles: true, cancelable: true }),
    );
    await nextTick();
    const scale = viewState().scale;
    expect(scale).toBeGreaterThan(1.9);

    view.dispatchEvent(dblclick(VIEW_W - 6, VIEW_H - 6));
    await flushFrame();
    const created = createdCard();
    expect({ w: created.w, h: created.h }).toEqual(NEW_TEXT_CARD_SIZE);
    const box = screenRectOf(created);
    expectInside(box, { left: 0, top: TITLEBAR, right: VIEW_W, bottom: 560 });
    // 投影尺寸 = 板面尺寸 × 缩放（卡片没有被缩小）
    expect(box.right - box.left).toBeCloseTo(NEW_TEXT_CARD_SIZE.w * scale, 3);
    expect(box.bottom - box.top).toBeCloseTo(NEW_TEXT_CARD_SIZE.h * scale, 3);
  });

  it("底部聊天展开：新卡落进聊天窗口之外的可用区，不压在对话上", async () => {
    publishChatFrame({ x: 456, y: 100, w: 400, h: 500 });
    const w = mountCanvas();
    await flushFrame();
    // 点在聊天窗口区域内：可用区已扣掉它，新卡必须落在左侧
    w.get(".board-viewport").element.dispatchEvent(dblclick(600, 400));
    await flushFrame();
    const created = createdCard();
    const box = screenRectOf(created);
    expectInside(box, { left: 0, top: TITLEBAR, right: 456, bottom: VIEW_H });
    expect(box.right).toBeLessThanOrEqual(456 + 1);
  });

  it("卡片比可用区还大：保留真实尺寸与有符号坐标，只把视野带过去（不缩小卡片）", async () => {
    publishChatFrame({ x: 456, y: 100, w: 400, h: 500 });
    const w = mountCanvas();
    await flushFrame();
    const view = w.get(".board-viewport").element as HTMLElement;
    // 放大到 2.5 倍：卡片投影 650×425 > 左侧可用区 456 宽
    for (let i = 0; i < 3; i += 1) {
      view.dispatchEvent(
        new WheelEvent("wheel", { clientX: VIEW_W / 2, clientY: VIEW_H / 2, deltaY: -462, deltaMode: 0, bubbles: true, cancelable: true }),
      );
      await nextTick();
    }
    expect(viewState().scale).toBeCloseTo(2.5, 2);
    view.dispatchEvent(dblclick(400, 500));
    await flushFrame();
    const created = createdCard();
    expect({ w: created.w, h: created.h }).toEqual(NEW_TEXT_CARD_SIZE);
    const box = screenRectOf(created);
    const area = { left: 0, top: TITLEBAR, right: 456, bottom: VIEW_H };
    // 卡片比可用区大：只保证左上角被带进可用区，尺寸与坐标符号保持真实
    expect(box.left).toBeGreaterThanOrEqual(area.left - 1);
    expect(box.top).toBeGreaterThanOrEqual(area.top - 1);
    expect(box.right - box.left).toBeGreaterThan(area.right - area.left);
    expect(Number.isFinite(created.x) && Number.isFinite(created.y)).toBe(true);
  });

  it("首选落点压着已有卡片：改落空位，不覆盖已有卡片", async () => {
    const existing = mkCard("old", 100, 100, { w: 400, h: 300 });
    store.board = board([existing]);
    const w = mountCanvas();
    await flushFrame();
    w.get(".board-viewport").element.dispatchEvent(dblclick(150, 150));
    await flushFrame();
    const created = store.board!.cards.find((card) => card.id !== "old")!;
    expect(created).toBeTruthy();
    expect(rectsOverlap(created, existing)).toBe(false);
    expectInside(screenRectOf(created), { left: 0, top: TITLEBAR, right: VIEW_W, bottom: VIEW_H });
  });

  it("建卡只改新卡：已有卡片 / 组 / 连线的坐标与关系一个字段都不动（快照）", async () => {
    const a = mkCard("a", -300, -200);
    const b = mkCard("b", 500, 300);
    const group: BoardGroup = {
      id: "g1",
      name: "组",
      defaultName: true,
      ordered: false,
      // 组框几何由成员派生（board.ts 的 reflowGroup：左/右 16、上 58、下 16）：
      // 夹具先写成派生后的值，快照才只反映「建卡有没有动别人」。
      x: -316,
      y: -258,
      w: 292,
      h: 244,
      members: ["a"],
      deleted: false,
      createdAt: STAMP,
      updatedAt: STAMP,
    };
    const link = {
      id: "l1",
      src: "a",
      dst: "b",
      direction: true,
      meaning: "属于",
      deleted: false,
      createdAt: STAMP,
      updatedAt: STAMP,
    };
    store.board = board([a, b], { groups: [group], links: [link], selection: ["a"] });
    const before = JSON.parse(JSON.stringify(store.board)) as BoardState;
    const w = mountCanvas();
    await flushFrame();
    w.get(".board-viewport").element.dispatchEvent(dblclick(VIEW_W - 20, VIEW_H - 20));
    await flushFrame();

    const after = store.board!;
    const created = after.cards.find((card) => !before.cards.some((item) => item.id === card.id))!;
    expect(created).toBeTruthy();
    // 已有卡片的坐标 / 内容 / 状态一个字段都不变（normalize 补默认 participation 不算改动）
    const snapshotOf = (card: BoardCard) => ({
      id: card.id,
      kind: card.kind,
      content: card.content,
      meta: card.meta,
      x: card.x,
      y: card.y,
      w: card.w,
      h: card.h,
      checked: card.checked,
      hidden: card.hidden,
      folded: card.folded,
      bookmarked: card.bookmarked,
      deleted: card.deleted,
    });
    for (const card of before.cards) {
      expect(snapshotOf(after.cards.find((item) => item.id === card.id)!)).toEqual(snapshotOf(card));
    }
    // 组 / 连线 / 关系不变
    expect(after.groups).toEqual(before.groups);
    expect(after.links).toEqual(before.links);
    // 只多一张新卡、只多一次提交
    expect(after.cards).toHaveLength(before.cards.length + 1);
    expect(labels).toEqual(["双击空白处新建文字卡"]);
  });
});
