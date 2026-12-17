/**
 * R5 closeout · 手势 / 提交 / 渲染过渡的组件级定向回归（jsdom，真实 BoardCanvas 生产路径）。
 * 验证 §10.3 的要求：单卡拖动只改该卡显示，不写板面、不整板重算；松手提交正式几何；
 * 取消清临时；覆盖拖入 / 拖出组、合并、成员组拖；单卡拖动期间不动其它卡片 / 线条端点语义；
 * 组框只挂可见或交互中的组（不再因「有锚点」强制挂载屏幕外组）；平移缩放不产生提交。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import BoardCanvas from "../BoardCanvas.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { emptyState } from "../../../interactive/board";
import type { BoardCard as BoardCardModel, BoardGroup, BoardLink, BoardState } from "../../../interactive/types";

const VIEW_LEFT = 40;
const VIEW_TOP = 100;
const VIEW_W = 1400;
const VIEW_H = 900;
const STAMP = "2026-12-17T00:00:00.000Z";

function mkCard(id: string, x: number, y: number, w = 240, h = 150, patch: Partial<BoardCardModel> = {}): BoardCardModel {
  return {
    id, kind: "text", content: "卡片 " + id, meta: { name: "卡片 " + id },
    x, y, w, h, checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: STAMP, updatedAt: STAMP, ...patch,
  };
}
function mkGroup(id: string, members: string[], x: number, y: number, w: number, h: number): BoardGroup {
  return { id, name: "组 " + id, defaultName: false, ordered: false, x, y, w, h, members, collapsed: false, deleted: false, createdAt: STAMP, updatedAt: STAMP, version: 1 } as BoardGroup;
}
function mkLink(id: string, src: string, dst: string): BoardLink {
  return { id, src, dst, direction: false, meaning: "关系" + id, curve: { x: 0, y: 0 }, deleted: false, createdAt: STAMP, updatedAt: STAMP, version: 1 } as BoardLink;
}
function board(cards: BoardCardModel[], patch: Partial<BoardState> = {}): BoardState {
  return { ...emptyState("board_t"), cards, ...patch };
}
function pointer(type: string, x: number, y: number): MouseEvent {
  return new MouseEvent(type, { clientX: x, clientY: y, button: 0, bubbles: true, cancelable: true });
}
function styleOf(element: Element | null | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of (element?.getAttribute("style") ?? "").split(";")) {
    const at = part.indexOf(":");
    if (at < 0) continue;
    out[part.slice(0, at).trim()] = part.slice(at + 1).trim();
  }
  return out;
}
const px = (v: string | undefined) => Number.parseFloat((v ?? "").replace("px", ""));

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;
let commits: Array<{ label: string; state: BoardState }>;

function mountCanvas(): VueWrapper {
  wrapper = mount(BoardCanvas, { attachTo: document.body });
  const view = wrapper.get(".board-viewport").element as HTMLElement;
  const shell = wrapper.get(".board-shell").element as HTMLElement;
  const rect = () => ({ left: VIEW_LEFT, top: VIEW_TOP, right: VIEW_LEFT + VIEW_W, bottom: VIEW_TOP + VIEW_H, width: VIEW_W, height: VIEW_H, x: VIEW_LEFT, y: VIEW_TOP, toJSON: () => ({}) }) as DOMRect;
  view.getBoundingClientRect = rect;
  shell.getBoundingClientRect = rect;
  Object.defineProperty(view, "clientWidth", { value: VIEW_W, configurable: true });
  Object.defineProperty(view, "clientHeight", { value: VIEW_H, configurable: true });
  return wrapper;
}

/**
 * 让真实的视口测量跑一次（给 useBoardViewportSize 的 window resize 合并帧机会）：
 * jsdom 没有布局，未测量时走 1e6 旧兜底（全量挂载）；测量成功后裁剪按真实视口生效。
 */
async function measureViewport(): Promise<void> {
  window.dispatchEvent(new Event("resize"));
  await nextTick();
  await new Promise<void>((resolve) => setTimeout(resolve, 36));
  await nextTick();
}

function cardEl(cardId: string): Element | null {
  const found = wrapper!.findAll('[data-im="card"]').find((item) => item.attributes("data-card-id") === cardId);
  return found ? found.element : null;
}
function cardIds(): string[] {
  return wrapper!.findAll('[data-im="card"]').map((item) => item.attributes("data-card-id") ?? "").filter(Boolean);
}
function rectOf(cardId: string): { x: number; y: number; w: number; h: number } {
  const style = styleOf(cardEl(cardId));
  return { x: px(style.left), y: px(style.top), w: px(style.width), h: px(style.height) };
}
function groupIds(): string[] {
  return wrapper!.findAll('[data-im="group"][data-group-id]').map((item) => item.attributes("data-group-id") ?? "");
}

/** 单击卡片的中心（屏幕坐标 = 视口原点 + 板面坐标 × 1），真实 pointerdown 走选择路径。 */
async function pressCard(cardId: string, bx: number, by: number): Promise<void> {
  cardEl(cardId)!.dispatchEvent(pointer("pointerdown", VIEW_LEFT + bx, VIEW_TOP + by));
  await nextTick();
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  store = useInteractiveStore();
  commits = [];
  vi.spyOn(store, "commit").mockImplementation((next: BoardState, label: string) => {
    commits.push({ label, state: next });
    store.board = { ...next, boardId: store.boardId };
  });
});

afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

describe("R5 拖动热路径：只改受影响卡片显示、不写板面、提交 / 取消语义与 S 一致", () => {
  it("单卡拖动：指针经过正式点击阈值后只有被拖卡片显示位移，其它卡片与正式状态不动；松手提交正式坐标", async () => {
    store.board = board([mkCard("a", 100, 100), mkCard("b", 420, 100), mkCard("c", 100, 320)], { selection: [] });
    mountCanvas();
    await nextTick();
    const before = { a: rectOf("a"), b: rectOf("b"), c: rectOf("c") };
    expect(before.a).toEqual({ x: 100, y: 100, w: 240, h: 150 });
    await pressCard("a", 220, 180);
    // 移动超过 3px 阈值：只预演，不提交
    window.dispatchEvent(pointer("pointermove", VIEW_LEFT + 290, VIEW_TOP + 220));
    await nextTick();
    expect(rectOf("a")).toEqual({ x: 170, y: 140, w: 240, h: 150 });
    expect(rectOf("b")).toEqual(before.b);
    expect(rectOf("c")).toEqual(before.c);
    // 板面正式状态在松手前一个字段都没改
    expect(store.board!.cards.find((c) => c.id === "a")!.x).toBe(100);
    expect(store.board!.cards.find((c) => c.id === "a")!.y).toBe(100);
    expect(commits.map((c) => c.label)).not.toContain("移动卡片");
    // 松手：提交正式位置（落点无重叠，不触发自动让位）
    window.dispatchEvent(pointer("pointerup", VIEW_LEFT + 290, VIEW_TOP + 220));
    await nextTick();
    const moved = store.board!.cards.find((c) => c.id === "a")!;
    expect(moved.x).toBe(170);
    expect(moved.y).toBe(140);
    expect(store.board!.cards.find((c) => c.id === "b")).toMatchObject({ x: 420, y: 100 });
    expect(store.board!.cards.find((c) => c.id === "c")).toMatchObject({ x: 100, y: 320 });
    expect(commits.map((c) => c.label)).toContain("移动卡片");
    expect(rectOf("a")).toEqual({ x: 170, y: 140, w: 240, h: 150 });
  });

  it("取消拖动（pointercancel）：清掉临时显示，卡片回到操作前位置，板面不提交", async () => {
    store.board = board([mkCard("a", 100, 100), mkCard("b", 420, 100)]);
    mountCanvas();
    await nextTick();
    const before = rectOf("a");
    await pressCard("a", 220, 180);
    window.dispatchEvent(pointer("pointermove", VIEW_LEFT + 300, VIEW_TOP + 250));
    await nextTick();
    expect(rectOf("a")).toEqual({ x: 180, y: 170, w: 240, h: 150 });
    window.dispatchEvent(pointer("pointercancel", VIEW_LEFT + 300, VIEW_TOP + 250));
    await nextTick();
    expect(rectOf("a")).toEqual(before);
    expect(store.board!.cards.find((c) => c.id === "a")).toMatchObject({ x: 100, y: 100 });
    expect(commits.map((c) => c.label)).not.toContain("移动卡片");
    // 取消后再拖仍然可用（临时状态已清干净）
    await pressCard("a", 220, 180);
    window.dispatchEvent(pointer("pointermove", VIEW_LEFT + 260, VIEW_TOP + 200));
    await nextTick();
    expect(rectOf("a")).toEqual({ x: 140, y: 120, w: 240, h: 150 });
    window.dispatchEvent(pointer("pointerup", VIEW_LEFT + 260, VIEW_TOP + 200));
    await nextTick();
    expect(store.board!.cards.find((c) => c.id === "a")).toMatchObject({ x: 140, y: 120 });
  });

  it("拖入组：拖动中卡片显示在指针位置，松手业务 dropCard 把它加入组（落点口径不变）", async () => {
    const g = mkGroup("g1", ["m1", "m2"], 100, 300, 540, 430);
    store.board = board([mkCard("a", 80, 100), mkCard("m1", 160, 380), mkCard("m2", 410, 380)], { groups: [g] });
    mountCanvas();
    await nextTick();
    expect(groupIds()).toContain("g1");
    await pressCard("a", 200, 175);
    // 拖到组框内部空白 / 成员上（板面坐标 300, 470）
    window.dispatchEvent(pointer("pointermove", VIEW_LEFT + 300, VIEW_TOP + 470));
    await nextTick();
    expect(rectOf("a")).toEqual({ x: 180, y: 395, w: 240, h: 150 });
    window.dispatchEvent(pointer("pointerup", VIEW_LEFT + 300, VIEW_TOP + 470));
    await nextTick();
    const after = store.board!;
    const group = after.groups.find((item) => item.id === "g1")!;
    expect(group.members).toContain("a");
    expect(after.cards.find((c) => c.id === "a")!.x).not.toBe(80);
    expect(commits.some((c) => c.label.includes("加入组"))).toBe(true);
  });

  it("拖出组：松手调用业务 removeFromGroup / 组空自动消失，板面成员关系变化且不剩临时覆盖", async () => {
    const g = mkGroup("g1", ["m1"], 140, 380, 300, 200);
    store.board = board([mkCard("m1", 160, 380)], { groups: [g] });
    mountCanvas();
    await nextTick();
    await pressCard("m1", 280, 455);
    // 拖到远离组框的位置（板面 800, 150）
    window.dispatchEvent(pointer("pointermove", VIEW_LEFT + 800, VIEW_TOP + 150));
    await nextTick();
    expect(rectOf("m1")).toEqual({ x: 680, y: 75, w: 240, h: 150 });
    window.dispatchEvent(pointer("pointerup", VIEW_LEFT + 800, VIEW_TOP + 150));
    await nextTick();
    const after = store.board!;
    expect(after.groups.some((item) => item.id === "g1")).toBe(false);
    expect(after.cards.find((c) => c.id === "m1")!.x).toBeCloseTo(680, 0);
    expect(after.cards.find((c) => c.id === "m1")!.y).toBeCloseTo(75, 0);
    // 取消后的第一次重渲染就已回到正式几何（无残留临时覆盖）
    expect(rectOf("m1")).toEqual({ x: after.cards[0].x, y: after.cards[0].y, w: after.cards[0].w, h: after.cards[0].h });
  });

  it("合并：把未分组卡片拖到另一张未分组卡片上，松手按业务自动成组", async () => {
    store.board = board([mkCard("a", 100, 100), mkCard("b", 500, 100)]);
    mountCanvas();
    await nextTick();
    await pressCard("a", 220, 175);
    // 把 a 完全盖在 b 上（a 左上角 = 500,100 → 指针偏移 = (120,75)）
    window.dispatchEvent(pointer("pointermove", VIEW_LEFT + 620, VIEW_TOP + 175));
    await nextTick();
    expect(rectOf("a")).toEqual({ x: 500, y: 100, w: 240, h: 150 });
    window.dispatchEvent(pointer("pointerup", VIEW_LEFT + 620, VIEW_TOP + 175));
    await nextTick();
    const after = store.board!;
    expect(after.groups.length).toBe(1);
    expect([...after.groups[0].members].sort()).toEqual(["a", "b"]);
    // 自动成组在 dropCard 里以「加入组」提交（与 S 的既有业务标签一致）
    expect(commits.map((c) => c.label)).toContain("加入组");
  });
});

describe("R5 渲染过渡：组框只挂可见/交互组、平移缩放不写板、隐藏成员不渲染", () => {
  it("屏幕外有连线锚点的组不再强制挂载；可见组正常挂载（§10.5）", async () => {
    const visibleGroup = mkGroup("gv", ["v1"], 100, 100, 300, 200);
    const offscreenGroup = mkGroup("goff", ["o1"], 9000, 9000, 300, 200);
    const cards = [mkCard("v1", 160, 120), mkCard("o1", 9060, 9020), mkCard("z", 500, 100)];
    const links = [mkLink("l1", "group:goff", "z"), mkLink("l2", "group:gv", "z")];
    store.board = board(cards, { groups: [visibleGroup, offscreenGroup], links });
    mountCanvas();
    await nextTick();
    await measureViewport();
    const groups = groupIds();
    expect(groups).toContain("gv");
    // 锚点几何仍在（连线 / 端点不因组框未挂而丢失），但屏幕外组框不常驻 DOM
    expect(groups).not.toContain("goff");
    expect(cardIds()).toContain("z");
  });

  it("平移 / 缩放只改显示视口：不产生提交，卡片正式坐标与 DOM 数量保持裁剪后的可见集合", async () => {
    store.board = board([mkCard("a", 100, 100), mkCard("b", 420, 100), mkCard("far", 7000, 100)]);
    mountCanvas();
    await nextTick();
    await measureViewport();
    const before = cardIds().slice().sort();
    expect(before).toEqual(["a", "b"]);
    const view = wrapper!.get(".board-viewport").element as HTMLElement;
    // 平移空白 120px：不改变正式几何 / 不产生提交
    view.dispatchEvent(pointer("pointerdown", VIEW_LEFT + 20, VIEW_TOP + 20));
    window.dispatchEvent(pointer("pointermove", VIEW_LEFT + 140, VIEW_TOP + 20));
    await nextTick();
    window.dispatchEvent(pointer("pointerup", VIEW_LEFT + 140, VIEW_TOP + 20));
    await nextTick();
    expect(commits.filter((c) => c.label !== "选择卡片" && c.label !== "清空选择")).toEqual([]);
    expect(store.board!.cards.find((c) => c.id === "a")).toMatchObject({ x: 100, y: 100 });
    expect(wrapper!.get(".board-surface").element.getAttribute("style") ?? "").toContain("translate(120px, 0px)");
  });

  it("收起组成员：不单独挂载成员卡与尺寸把手，展开后按真实视图恢复（显示状态切换不改正式几何）", async () => {
    const g = mkGroup("g1", ["m1", "m2"], 100, 100, 540, 430);
    store.board = board([mkCard("m1", 160, 140), mkCard("m2", 420, 140, 240, 150, { folded: false })], { groups: [g], selection: ["m1"] });
    mountCanvas();
    await nextTick();
    await measureViewport();
    expect(cardIds().sort()).toEqual(["m1", "m2"]);
    expect(wrapper!.find('[data-resize-card-id="m1"]').exists()).toBe(true);
    store.board = { ...store.board!, groups: [{ ...g, collapsed: true }] };
    await nextTick();
    expect(cardIds()).toEqual([]);
    expect(wrapper!.find('[data-resize-card-id="m1"]').exists()).toBe(false);
    // 正式几何不变
    expect(store.board!.cards.find((c) => c.id === "m1")).toMatchObject({ x: 160, y: 140 });
    store.board = { ...store.board!, groups: [{ ...g, collapsed: false }] };
    await nextTick();
    expect(cardIds().sort()).toEqual(["m1", "m2"]);
  });
});
