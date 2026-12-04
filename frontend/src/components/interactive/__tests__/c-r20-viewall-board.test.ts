/**
 * C 组 #10：「查看全部」在远距离内容上必须真的把内容放进可用区（回归用例，组件级）。
 *
 * 现象：约 800px 宽视口放两张横向相隔 50,000 的卡片，点「查看全部」后两张卡分别落到
 * 视口左右外侧，界面却提示「全部内容已进入可用区」。
 *
 * 规则（本轮实现）：
 * - 用真实适配比例（可用宽高 / 留白 / 内容包围盒），不再抬到 2%；
 * - 包围盒中心对准可用区中心；提交前用同一换算复核投影结果；
 * - 比例低于可辨认下限（或量不到布局）时保留当前视野并如实提示，不假装成功；
 * - 空板回到初始视野；单卡居中不放大；该操作只更新视野与视野缓存。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import BoardCanvas from "../BoardCanvas.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import type { BoardCard, BoardGroup, BoardLink, BoardState } from "../../../interactive/types";

const VIEW_LEFT = 0;
const VIEW_TOP = 0;
const VIEW_W = 800;
const VIEW_H = 600;
const TITLEBAR = 32;
const STAMP = "2026-11-25T00:00:00.000Z";

function mkCard(id: string, x: number, y: number, w = 260, h = 170): BoardCard {
  return {
    id,
    kind: "text",
    content: "卡片 " + id,
    meta: {},
    x,
    y,
    w,
    h,
    checked: false,
    hidden: false,
    folded: false,
    bookmarked: false,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
  };
}

function board(cards: BoardCard[], patch: Partial<BoardState> = {}): BoardState {
  return { ...emptyState("board_t"), cards, ...patch };
}

function pointer(type: string, x: number, y: number): MouseEvent {
  return new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true });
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

async function flushFrame(times = 3): Promise<void> {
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

function screenOf(boardX: number, boardY: number, state: ViewState): { x: number; y: number } {
  return { x: boardX * state.scale + state.offsetX, y: boardY * state.scale + state.offsetY };
}

/** 可用区：视口扣掉自绘标题栏（jsdom 里用 FALLBACK 32px）后的矩形。 */
function usableBox() {
  return { left: 0, top: TITLEBAR, right: VIEW_W, bottom: VIEW_H };
}

function expectCardInside(card: BoardCard, state: ViewState, tolerance = 1): void {
  const area = usableBox();
  const screen = screenOf(card.x, card.y, state);
  expect(screen.x, card.id + " 左边").toBeGreaterThanOrEqual(area.left - tolerance);
  expect(screen.x + card.w * state.scale, card.id + " 右边").toBeLessThanOrEqual(area.right + tolerance);
  expect(screen.y, card.id + " 上边").toBeGreaterThanOrEqual(area.top - tolerance);
  expect(screen.y + card.h * state.scale, card.id + " 下边").toBeLessThanOrEqual(area.bottom + tolerance);
}

function viewAll(): void {
  window.dispatchEvent(new CustomEvent("qio:interactive:view-all"));
}

function noticeText(): string {
  const notice = wrapper!.find('[data-im="canvas-notice"]');
  return notice.exists() ? notice.text() : "";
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

describe("查看全部：真实适配比例（#10）", () => {
  it("横向相隔 50,000：约 1.4% 的真实比例，两张卡四边都进入可用区", async () => {
    const left = mkCard("left", 0, 0);
    const right = mkCard("right", 50000, 0);
    store.board = board([left, right]);
    mountCanvas();
    await flushFrame();
    viewAll();
    await flushFrame();

    const state = viewState();
    // 真实适配比例 = (800 - 2×48) / 50260 ≈ 1.4%，不能被抬回 2%
    expect(state.scale).toBeCloseTo((VIEW_W - 96) / (50000 + 260), 4);
    expect(state.scale).toBeLessThan(0.02);
    expectCardInside(left, state);
    expectCardInside(right, state);
    // 包围盒中心对准可用区中心（横竖都居中）
    const centerX = (state.offsetX + (50000 + 260) / 2 * state.scale);
    const centerY = (state.offsetY + 85 * state.scale);
    expect(centerX).toBeCloseTo(VIEW_W / 2, 0);
    expect(centerY).toBeCloseTo((TITLEBAR + VIEW_H) / 2, 0);
    // 只改视野：数据与撤销栈都不动
    expect(labels).toEqual([]);
    expect(store.board!.cards.map((card) => ({ id: card.id, x: card.x, y: card.y }))).toEqual([
      { id: "left", x: 0, y: 0 },
      { id: "right", x: 50000, y: 0 },
    ]);
    expect(noticeText()).toContain("全部内容");
  });

  it("低于 1% 的可用比例（相隔 120,000）：仍然如实适配并全部可见", async () => {
    const left = mkCard("left", 0, 0);
    const right = mkCard("right", 120000, 0);
    store.board = board([left, right]);
    mountCanvas();
    await flushFrame();
    viewAll();
    await flushFrame();
    const state = viewState();
    expect(state.scale).toBeLessThan(0.01);
    expect(state.scale).toBeGreaterThan(0);
    expectCardInside(left, state);
    expectCardInside(right, state);
  });

  it("极端距离（相隔 20,000,000）：保留当前视野并如实提示用搜索 / 书签定位，不假装成功", async () => {
    store.board = board([mkCard("left", 0, 0), mkCard("right", 20000000, 0)]);
    mountCanvas();
    await flushFrame();
    // 先给一个可识别的当前视野
    const view = wrapper!.get(".board-viewport").element as HTMLElement;
    view.dispatchEvent(pointer("pointerdown", 400, 300));
    window.dispatchEvent(pointer("pointermove", 150, 200));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", 150, 200));
    await nextTick();
    const before = viewState();
    viewAll();
    await flushFrame();
    const after = viewState();
    expect(after).toEqual(before);
    const text = noticeText();
    expect(text).toContain("搜索");
    expect(text).toContain("书签");
    expect(text).not.toContain("已把全部内容放进当前可用区域");
  });

  it("空板：回到初始视野与 100%", async () => {
    store.board = board([]);
    mountCanvas();
    await flushFrame();
    const view = wrapper!.get(".board-viewport").element as HTMLElement;
    view.dispatchEvent(pointer("pointerdown", 400, 300));
    window.dispatchEvent(pointer("pointermove", 200, 150));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", 200, 150));
    await nextTick();
    expect(viewState().offsetX).not.toBe(0);
    viewAll();
    await flushFrame();
    expect(viewState()).toEqual({ scale: 1, offsetX: 0, offsetY: 0 });
    expect(noticeText()).toContain("还没有内容");
  });

  it("单卡：居中且不被异常放大（比例上限 1）", async () => {
    const only = mkCard("only", 500, 400);
    store.board = board([only]);
    mountCanvas();
    await flushFrame();
    viewAll();
    await flushFrame();
    const state = viewState();
    expect(state.scale).toBe(1);
    const center = screenOf(only.x + only.w / 2, only.y + only.h / 2, state);
    expect(center.x).toBeCloseTo(VIEW_W / 2, 0);
    expect(center.y).toBeCloseTo((TITLEBAR + VIEW_H) / 2, 0);
  });

  it("折叠分组：用折叠后的真实外框参与包围盒", async () => {
    const m1 = mkCard("m1", 0, 0);
    const m2 = mkCard("m2", 400, 0);
    const group: BoardGroup = {
      id: "g1",
      name: "组",
      defaultName: true,
      ordered: false,
      x: -16,
      y: -30,
      w: 700,
      h: 260,
      members: ["m1", "m2"],
      deleted: false,
      createdAt: STAMP,
      updatedAt: STAMP,
    };
    store.board = board([m1, m2], { groups: [group] });
    mountCanvas();
    await flushFrame();
    await wrapper!.get('[data-im="group-collapse-toggle"]').trigger("click");
    await flushFrame();
    viewAll();
    await flushFrame();
    const state = viewState();
    expect(state.scale).toBeGreaterThan(0.5);
    expect(labels.filter((label) => label.includes("收起"))).toHaveLength(1);
  });

  it("再次滚轮缩放：以适配比例为下限，不会跳回 25%", async () => {
    store.board = board([mkCard("left", 0, 0), mkCard("right", 50000, 0)]);
    mountCanvas();
    await flushFrame();
    viewAll();
    await flushFrame();
    const fitted = viewState().scale;
    expect(fitted).toBeLessThan(0.02);

    const view = wrapper!.get(".board-viewport").element as HTMLElement;
    view.dispatchEvent(
      new WheelEvent("wheel", { clientX: 400, clientY: 300, deltaY: -100, deltaMode: 0, bubbles: true, cancelable: true }),
    );
    await nextTick();
    const zoomed = viewState().scale;
    expect(zoomed).toBeGreaterThan(fitted);
    expect(zoomed).toBeLessThan(0.25);
  });

  it("重开恢复缓存的低比例视野：照常使用，滚轮缩小时以它为下限", async () => {
    store.board = board([mkCard("left", 0, 0), mkCard("right", 50000, 0)]);
    store.boardId = "board_t";
    store.boardLoadedOnce = true;
    localStorage.setItem("qio-board-view:board_t", JSON.stringify({ x: 12, y: 34, scale: 0.0135 }));
    mountCanvas();
    await flushFrame();
    expect(viewState()).toEqual({ scale: 0.0135, offsetX: 12, offsetY: 34 });

    const view = wrapper!.get(".board-viewport").element as HTMLElement;
    view.dispatchEvent(
      new WheelEvent("wheel", { clientX: 400, clientY: 300, deltaY: 300, deltaMode: 0, bubbles: true, cancelable: true }),
    );
    await nextTick();
    // 不会跳回 25%，也不会继续掉到 0.0135 以下
    expect(viewState().scale).toBeCloseTo(0.0135, 6);
  });

  it("无效视野缓存（scale = 0）不会把视野写坏：可用区量到之后仍能正常查看全部", async () => {
    store.board = board([mkCard("left", 0, 0), mkCard("right", 50000, 0)]);
    store.boardId = "board_t";
    store.boardLoadedOnce = true;
    localStorage.setItem("qio-board-view:board_t", JSON.stringify({ x: 10, y: 20, scale: 0 }));
    mountCanvas();
    await flushFrame();
    // 无效缓存被丢弃：不写入 0 / NaN
    const cached = viewState();
    expect(cached.scale).toBeGreaterThan(0);
    expect(Number.isFinite(cached.offsetX) && Number.isFinite(cached.offsetY)).toBe(true);

    viewAll();
    await flushFrame();
    const state = viewState();
    expect(state.scale).toBeGreaterThan(0);
    for (const card of store.board!.cards) expectCardInside(card, state);
  });

  it("量不到布局：保留当前视野并如实说明，不假装已经适配", async () => {
    store.board = board([mkCard("left", 0, 0), mkCard("right", 50000, 0)]);
    mountCanvas(false); // 不给几何桩：viewport 矩形为 0
    await flushFrame();
    const view = wrapper!.get(".board-viewport").element as HTMLElement;
    view.dispatchEvent(pointer("pointerdown", 400, 300));
    window.dispatchEvent(pointer("pointermove", 460, 350));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", 460, 350));
    await nextTick();
    const before = viewState();
    expect(before.offsetX).toBe(60);

    viewAll();
    await flushFrame();
    expect(viewState()).toEqual(before);
    const text = noticeText();
    expect(text.length).toBeGreaterThan(0);
    expect(text).not.toContain("已把全部内容放进当前可用区域");
  });

  it("只改视野：卡片 / 组 / 连线数据与关系在操作前后逐字段一致（快照）", async () => {
    const a = mkCard("a", -500, -300);
    const b = mkCard("b", 50000, 400);
    const group: BoardGroup = {
      id: "g1",
      name: "组",
      defaultName: true,
      ordered: false,
      x: -532,
      y: -360,
      w: 400,
      h: 260,
      members: ["a"],
      deleted: false,
      createdAt: STAMP,
      updatedAt: STAMP,
    };
    const link: BoardLink = {
      id: "l1",
      src: "a",
      dst: "b",
      direction: true,
      meaning: "属于",
      curve: { x: 12, y: -8 },
      deleted: false,
      createdAt: STAMP,
      updatedAt: STAMP,
    };
    store.board = board([a, b], { groups: [group], links: [link], selection: ["a"] });
    const before = JSON.parse(JSON.stringify(store.board)) as BoardState;
    mountCanvas();
    await flushFrame();
    viewAll();
    await flushFrame();
    const after = store.board!;
    expect(after.cards).toEqual(before.cards);
    expect(after.groups).toEqual(before.groups);
    expect(after.links).toEqual(before.links);
    expect(after.selection).toEqual(before.selection);
    expect(labels).toEqual([]);
    expect(store.undoStack).toHaveLength(0);
  });
});
