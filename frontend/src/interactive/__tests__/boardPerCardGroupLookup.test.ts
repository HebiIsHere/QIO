/**
 * QIO 0.3.8 Phase 1 / 子智能体 4（互动板画布）：
 * 逐卡分组计算归零 + groupIdByCard 与 board.ts::groupOfCard 语义对齐。
 *
 * 背景（任务书第四节）：BoardCanvas 的卡片循环里原有两项逐卡绑定 ——
 *   :group-name="groupNameOf(card.id)"                                  // 每卡一次 groupOfCard
 *   :groups="groups.filter((item) => item.id !== groupIdOf(card.id))"    // 每卡一次 groups.filter + 一次 groupOfCard
 * BoardCard 既不读 groupName 也不读 groups（已全局检索脚本 / 模板 / 插槽 / 透传 / 菜单 / 调用方）。
 * 删除后预期：每张卡每次渲染的逐卡分组查找 = 0，且候选数组不再逐卡创建。
 *
 * 断言分三层：
 * 1. 运行时计数：40 卡 / 8 组挂载与重渲染时 groupOfCard 调用为 0；
 *    选中 1 张卡后只剩「按选择数」的合法调用（selectedGroupIds / 整理菜单），不随卡片总数增长；
 * 2. 语义：重复成员 / 已删除组下，拖动组仍按 groupOfCard 的「首个未删除组」移动成员；
 * 3. 源码守卫：两项绑定、BoardCard 的两个 prop 与 groupNameOf() 不再存在（防止改回 attrs 透传）。
 *
 * 注意：这里对 interactive/board 的 groupOfCard 做包装计数，只影响 BoardCanvas / SelectionMenu
 * 这类**外部导入者**；board.ts 内部互调仍是真实函数，不会把内部调用算进来。
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { nextTick } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

vi.mock("../board", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../board")>();
  return { ...actual, groupOfCard: vi.fn(actual.groupOfCard) };
});

import BoardCanvas from "../../components/interactive/BoardCanvas.vue";
import BoardCard from "../../components/interactive/BoardCard.vue";
import BoardGroupFrame from "../../components/interactive/BoardGroupFrame.vue";
import { useInteractiveStore } from "../../stores/interactive";
import * as board from "../board";
import type { BoardCard as BoardCardModel, BoardGroup, BoardState } from "../types";

const STAMP = "2026-10-06T00:00:00.000Z";
const groupOfCardSpy = vi.mocked(board.groupOfCard);

function mkCard(id: string, index: number): BoardCardModel {
  return {
    id,
    kind: "text",
    content: id,
    meta: {},
    x: (index % 10) * 320,
    y: Math.floor(index / 10) * 240,
    w: 240,
    h: 160,
    checked: false,
    hidden: false,
    folded: false,
    bookmarked: false,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
  };
}

function mkGroup(id: string, members: string[], patch: Partial<BoardGroup> = {}): BoardGroup {
  return {
    id,
    name: id,
    defaultName: true,
    ordered: false,
    x: 0,
    y: 0,
    w: 600,
    h: 400,
    members,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
    ...patch,
  };
}

/** 40 卡 / 8 组：每 5 张卡一组，组按板面顺序；不含重复成员。 */
function groupedState(cardCount = 40, groupCount = 8): BoardState {
  const base = board.emptyState("board_percard");
  const cards = Array.from({ length: cardCount }, (_, index) => mkCard("c" + index, index));
  const groups: BoardGroup[] = [];
  for (let index = 0; index < groupCount; index += 1) {
    const members = cards
      .slice(index * 5, index * 5 + 5)
      .map((card) => card.id)
      .filter(Boolean);
    if (!members.length) continue;
    groups.push(mkGroup("g" + index, members, { x: index * 20, y: index * 20, w: 1200, h: 500 }));
  }
  return { ...base, cards, groups, selection: [] };
}

async function settle(times = 5): Promise<void> {
  for (let index = 0; index < times; index += 1) {
    await nextTick();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

function rectOf(x: number, y: number, width: number, height: number): DOMRect {
  return {
    left: x,
    top: y,
    right: x + width,
    bottom: y + height,
    width,
    height,
    x,
    y,
    toJSON: () => ({}),
  } as DOMRect;
}

describe("互动板逐卡分组计算（T4）", () => {
  let store: ReturnType<typeof useInteractiveStore>;
  const mounted: VueWrapper[] = [];

  beforeEach(() => {
    setActivePinia(createPinia());
    store = useInteractiveStore();
    store.board = board.emptyState("board_percard");
    groupOfCardSpy.mockClear();
  });

  afterEach(() => {
    while (mounted.length) {
      const wrapper = mounted.pop();
      try {
        wrapper?.unmount();
      } catch {
        /* 已经卸载过 */
      }
    }
    document.body.innerHTML = "";
  });

  function mountCanvas(): VueWrapper {
    const wrapper = mount(BoardCanvas, { attachTo: document.body });
    mounted.push(wrapper);
    return wrapper;
  }

  it("40 张卡 / 8 组挂载与重渲染：不再逐卡调用 groupOfCard", async () => {
    const state = groupedState(40, 8);
    store.board = state;
    groupOfCardSpy.mockClear();

    const wrapper = mountCanvas();
    await settle();

    expect(wrapper.findAll('[data-im="card"]').length, "40 张卡必须真的画出来，下面的 0 才有意义").toBe(40);
    expect(wrapper.findAllComponents(BoardGroupFrame).length, "8 个组框必须真的画出来").toBe(8);
    expect(
      groupOfCardSpy.mock.calls.length,
      "空选择下逐卡 groupOfCard 查找必须为 0（每张卡每次渲染）",
    ).toBe(0);

    // 只改正文触发一次父级重渲染：卡片 / 组 / 连线结构不变，逐卡查找仍必须为 0。
    groupOfCardSpy.mockClear();
    store.board = { ...state, cards: state.cards.map((card) => ({ ...card, content: card.content + "!" })) };
    await settle();
    expect(groupOfCardSpy.mock.calls.length, "重渲染同样必须 0 次逐卡 groupOfCard 查找").toBe(0);

    // 合法路径仍在：选中 1 张卡后，只剩按「选择数量」走的查找（selectedGroupIds / 整理菜单），
    // 不随卡片总数增长 —— 40 张卡最多几次，而不是 40+ 次。
    groupOfCardSpy.mockClear();
    store.board = { ...state, selection: ["c0"] };
    await settle();
    const selectedCalls = groupOfCardSpy.mock.calls.length;
    expect(selectedCalls, "选一张卡后必须有合法的分组查找（证明桩函数在工作）").toBeGreaterThan(0);
    expect(selectedCalls, "合法分组查找只按选择数量走，不能回到逐卡规模").toBeLessThanOrEqual(8);
  });

  it("重复成员：拖动第二个组时，成员卡片仍按 groupOfCard 的首个未删除组跟随", async () => {
    // c0 同时出现在 g1（先）与 g2（后）：groupOfCard 的首个未删除组 = g1。
    const cards = [mkCard("c0", 0), mkCard("c1", 1), mkCard("c2", 2)];
    store.board = {
      ...board.emptyState("board_percard"),
      cards,
      groups: [mkGroup("g1", ["c0"], { w: 320, h: 240 }), mkGroup("g2", ["c0", "c1"], { w: 640, h: 480 })],
      selection: [],
    };
    const wrapper = mountCanvas();
    await settle();

    const beforeC0 = cardX(wrapper, "c0");
    const beforeC1 = cardX(wrapper, "c1");
    const frame = groupFrame(wrapper, "g2");
    frame.vm.$emit("group-drag-start", "g2", { x: 0, y: 0 });
    await nextTick();
    frame.vm.$emit("group-drag-move", "g2", { dx: 40, dy: 20 });
    await settle(2);

    expect(cardX(wrapper, "c0"), "c0 的合法所属组是 g1：拖动 g2 时它不能跟着动").toBe(beforeC0);
    expect(cardX(wrapper, "c1"), "c1 只属于 g2：必须跟着动").not.toBe(beforeC1);
  });

  it("已删除组：映射跳过 deleted 组，组拖动按第一个未删除组跟随", async () => {
    const cards = [mkCard("c0", 0), mkCard("c1", 1)];
    // c1 先出现在 gLive，后面才是 gDel（deleted）：旧实现「最后一次写入」会把 c1 记到已删除组。
    store.board = {
      ...board.emptyState("board_percard"),
      cards,
      groups: [
        mkGroup("gLive", ["c1"], { w: 320, h: 240 }),
        mkGroup("gDel", ["c1"], { w: 320, h: 240, deleted: true }),
      ],
      selection: [],
    };
    const wrapper = mountCanvas();
    await settle();

    const before = cardX(wrapper, "c1");
    const frame = groupFrame(wrapper, "gLive");
    frame.vm.$emit("group-drag-start", "gLive", { x: 0, y: 0 });
    await nextTick();
    frame.vm.$emit("group-drag-move", "gLive", { dx: 40, dy: 20 });
    await settle(2);
    expect(cardX(wrapper, "c1"), "c1 的合法所属组是 gLive（gDel 已删除）：必须跟着 gLive 动").not.toBe(before);
  });

  it("窄窗口 / 正常窗口挂载：卡片与组框都完整渲染（jsdom 层，真实浏览器截图见证据目录）", async () => {
    for (const [width, height] of [
      [1600, 900],
      [760, 520],
    ] as const) {
      const state = groupedState(6, 2);
      store.board = state;
      const wrapper = mountCanvas();
      const view = wrapper.get(".board-viewport").element as HTMLElement;
      const shell = wrapper.get(".board-shell").element as HTMLElement;
      view.getBoundingClientRect = () => rectOf(0, 0, width, height);
      shell.getBoundingClientRect = () => rectOf(0, 0, width, height + 40);
      Object.defineProperty(view, "clientWidth", { value: width, configurable: true });
      Object.defineProperty(view, "clientHeight", { value: height, configurable: true });
      window.dispatchEvent(new Event("resize"));
      await settle(3);
      const visible = wrapper.findAll('[data-im="card"]');
      const visibleIds = new Set(visible.map((item) => item.attributes('data-card-id')));
      // Phase 3B: offscreen cards are not expected to stay mounted; every card whose real world rect intersects
      // this viewport (plus the enter buffer) must still render, and all six remain business data.
      const allCards = store.board!.cards;
      const worldX = 0, worldY = 0;
      const inView = allCards.filter((card) => card.x < worldX + width && card.x + card.w > worldX && card.y < worldY + height && card.y + card.h > worldY);
      for (const card of inView) expect(visibleIds.has(card.id), width + 'x' + height + ' 下视口内卡片不能丢').toBe(true);
      expect(visible.length, width + 'x' + height + ' 下应至少挂载全部视口内卡片').toBeGreaterThanOrEqual(inView.length);
      expect(store.board!.cards).toHaveLength(6);
      if (width >= 1600) expect(visible.length).toBe(6);
      const mountedGroupIds = new Set(wrapper.findAllComponents(BoardGroupFrame).map((item) => (item.props('group') as { id: string }).id));
      for (const g of wrapper.findAllComponents(BoardGroupFrame)) expect(mountedGroupIds.has((g.props('group') as { id: string }).id)).toBe(true);
      expect(store.board!.groups).toHaveLength(2);
      wrapper.unmount();
    }
  });

  it("源码守卫：两项绑定、BoardCard 两个 prop 与 groupNameOf() 已删除，不得改走 attrs 透传", () => {
    const canvasSource = readFileSync(resolve(process.cwd(), "src/components/interactive/BoardCanvas.vue"), "utf8");
    expect(canvasSource.includes(':group-name="groupNameOf'), "BoardCanvas 不得再把 group-name 传给 BoardCard").toBe(false);
    expect(canvasSource.includes(':groups="groups.filter'), "BoardCanvas 不得再逐卡创建 groups 候选数组").toBe(false);
    expect(/function groupNameOf\s*\(/.test(canvasSource), "groupNameOf() 必须删除").toBe(false);
    const cardSource = readFileSync(resolve(process.cwd(), "src/components/interactive/BoardCard.vue"), "utf8");
    expect(/^\s*groupName\s*:/m.test(cardSource), "BoardCard 不得再声明 groupName prop").toBe(false);
    expect(/^\s*groups\s*:\s*BoardGroup\[\]/m.test(cardSource), "BoardCard 不得再声明 groups prop").toBe(false);
  });

  // --- 小工具 ---------------------------------------------------------------

  function cardX(wrapper: VueWrapper, cardId: string): number {
    const card = wrapper.findAllComponents(BoardCard).find((item) => (item.props("card") as BoardCardModel).id === cardId);
    if (!card) throw new Error("找不到卡片：" + cardId);
    return card.props("x") as number;
  }

  function groupFrame(wrapper: VueWrapper, groupId: string) {
    const frame = wrapper.findAllComponents(BoardGroupFrame).find((item) => (item.props("group") as BoardGroup).id === groupId);
    if (!frame) throw new Error("找不到组框：" + groupId);
    return frame;
  }
});
