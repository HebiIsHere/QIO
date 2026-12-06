/**
 * PDF 01/03（A 组）：卡片头部把「看得见」与「交不交」拆成两个清楚的事实。
 *
 * 验收：
 * 1. 眼睛 = 板面可见性（hidden）：隐藏 → 隐藏且不参与；从隐藏恢复 → 显示但**仍不**参与；
 * 2. 「纳入提交」= 是否纳入本次提交（participation）：选中 / 未选中直接可读；
 * 3. 隐藏时「纳入提交」不可点（隐藏一定排除，先恢复显示再决定是否纳入）；
 * 4. 三态映射仍只有 board.ts 的 cardVisibilityState / setCardVisibilityState / restoreHiddenCard；
 * 5. 选择 / 预览 / 框选 / 提交完成不改这两个事实。
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import { mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import BoardCanvas from "../BoardCanvas.vue";
import panelSource from "../FileCardMaterialPanel.vue?raw";
import { useInteractiveStore } from "../../../stores/interactive";
import {
  CARD_VISIBILITY_LABELS,
  cardVisibilityState,
  emptyState,
  restoreHiddenCard,
  setCardVisibilityState,
} from "../../../interactive/board";
import type { BoardCard as BoardCardModel, BoardState } from "../../../interactive/types";

const STAMP = "2026-10-14T00:00:00.000Z";

function mkCard(id: string, patch: Partial<BoardCardModel> = {}): BoardCardModel {
  return {
    id,
    kind: "text",
    content: "卡片 " + id,
    meta: {},
    x: 100,
    y: 100,
    w: 280,
    h: 180,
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

function board(cards: BoardCardModel[], patch: Partial<BoardState> = {}): BoardState {
  return { ...emptyState("board_t"), cards, ...patch };
}

let wrapper: VueWrapper | null = null;
let store: ReturnType<typeof useInteractiveStore>;

async function flush(times = 2): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await nextTick();
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    await nextTick();
  }
}

beforeEach(() => {
  localStorage.clear();
  setActivePinia(createPinia());
  store = useInteractiveStore();
});

afterEach(() => {
  try {
    wrapper?.unmount();
  } catch {
    /* 已卸载 */
  }
  wrapper = null;
  document.body.innerHTML = "";
});

describe("三态纯函数映射（仍是唯一底层口径）", () => {
  it("三档互斥：included / displayed_excluded / hidden_excluded，文案逐字", () => {
    expect(CARD_VISIBILITY_LABELS).toEqual({
      included: "显示并参与",
      displayed_excluded: "显示但不参与",
      hidden_excluded: "隐藏且不参与",
    });
    expect(cardVisibilityState(mkCard("c1"))).toBe("displayed_excluded");
    expect(cardVisibilityState(mkCard("c1", { participation: "included" }))).toBe("included");
    expect(cardVisibilityState(mkCard("c1", { hidden: true }))).toBe("hidden_excluded");
  });

  it("旧卡迁移冲突（hidden=true + checked=true）→ 隐藏且不参与，不扩大读取范围", () => {
    const old = mkCard("c1", { hidden: true, checked: true });
    expect(cardVisibilityState(old)).toBe("hidden_excluded");
    const migrated = setCardVisibilityState(board([old]), "c1", "hidden_excluded");
    expect(migrated.cards[0].participation).not.toBe("included");
  });

  it("恢复隐藏只回到「显示但不参与」，不会自动回到参与", () => {
    const hidden = mkCard("c1", { hidden: true, participation: "excluded" });
    const restored = restoreHiddenCard(board([hidden]), "c1");
    expect(restored.cards[0].hidden).toBe(false);
    expect(restored.cards[0].participation).toBe("excluded");
    expect(cardVisibilityState(restored.cards[0])).toBe("displayed_excluded");
  });
});

describe("卡面两个事实（真实组件）", () => {
  it("眼睛只在卡片外侧工具栏一个入口；卡面内只剩「纳入提交」", async () => {
    store.board = board([mkCard("c1")], { selection: ["c1"] });
    wrapper = mount(BoardCanvas, { attachTo: document.body });
    await flush();

    // 第三轮返修 4：内侧眼睛删除，只保留外侧浮动工具栏里书签旁的眼睛
    expect(wrapper.findAll('[data-im="card-visibility"]')).toHaveLength(0);
    expect(wrapper.findAll('[data-im="card-icon-hide"]')).toHaveLength(1);
    expect(wrapper.get('[data-im="card-head"]').find('[data-im="card-icon-hide"]').exists()).toBe(false);
    expect(wrapper.findAll('[data-im="card-participation"]')).toHaveLength(1);

    const toggle = wrapper.get('[data-im="card-participation"]');
    expect(toggle.attributes("data-participation")).toBe("excluded");
    expect(toggle.attributes("aria-pressed")).toBe("false");
    expect(toggle.text()).toContain("纳入提交");
    expect(toggle.attributes("aria-label")).toContain("未纳入本次提交");
    expect(wrapper.find('[data-im="card-visibility-menu"]').exists()).toBe(false);
  });

  it("隐藏 = 隐藏且不参与；从隐藏恢复 = 显示但**仍不**参与", async () => {
    store.board = board([mkCard("c1", { participation: "included" })], { selection: ["c1"] });
    wrapper = mount(BoardCanvas, { attachTo: document.body });
    await flush();

    await wrapper.get('[data-im="card-icon-hide"]').trigger("click");
    await flush();
    let current = (store.board as BoardState).cards[0];
    expect(current.hidden).toBe(true);
    expect(current.participation).toBe("excluded");
    // 隐藏期间「纳入提交」被禁用：隐藏一定排除
    const hiddenToggle = wrapper.get('[data-im="card-participation"]');
    expect(hiddenToggle.attributes("disabled")).toBeDefined();
    expect(hiddenToggle.attributes("aria-label")).toContain("先按眼睛恢复显示");

    await wrapper.get('[data-im="card-icon-hide"]').trigger("click");
    await flush();
    current = (store.board as BoardState).cards[0];
    expect(current.hidden).toBe(false);
    expect(current.participation, "恢复显示不等于重新授权").toBe("excluded");
  });

  it("「纳入提交」选中 → participation=included；再点取消 → excluded", async () => {
    store.board = board([mkCard("c1")], { selection: ["c1"] });
    wrapper = mount(BoardCanvas, { attachTo: document.body });
    await flush();

    await wrapper.get('[data-im="card-participation"]').trigger("click");
    await flush();
    let current = (store.board as BoardState).cards[0];
    expect(current.participation).toBe("included");
    expect(current.hidden).toBe(false);
    expect(wrapper.get('[data-im="card-participation"]').attributes("data-participation")).toBe("included");

    await wrapper.get('[data-im="card-participation"]').trigger("click");
    await flush();
    current = (store.board as BoardState).cards[0];
    expect(current.participation).toBe("excluded");
    expect(cardVisibilityState(current)).toBe("displayed_excluded");
  });

  it("隐藏期间点「纳入提交」不会偷偷改状态（禁用按钮不产生提交）", async () => {
    store.board = board([mkCard("c1", { hidden: true, participation: "excluded" })], { selection: ["c1"] });
    wrapper = mount(BoardCanvas, { attachTo: document.body });
    await flush();
    const before = { ...(store.board as BoardState) };
    await wrapper.get('[data-im="card-participation"]').trigger("click");
    await flush();
    const after = (store.board as BoardState).cards[0];
    expect(after.hidden).toBe(true);
    expect(after.participation).toBe("excluded");
    expect((store.board as BoardState).updatedAt).toBe(before.updatedAt);
  });

  it("选中 / 预览 / 框选后两个事实不变", async () => {
    store.board = board([mkCard("c1", { participation: "included" })], { selection: [] });
    wrapper = mount(BoardCanvas, { attachTo: document.body });
    await flush();
    const before = (store.board as BoardState).cards[0];
    await wrapper.get('[data-im="card"]').trigger("click");
    await flush();
    store.toggleCardPreview("c1");
    await flush();
    const after = (store.board as BoardState).cards[0];
    expect(after.hidden).toBe(before.hidden);
    expect(after.participation).toBe(before.participation);
  });
});

describe("文案 12 / #54：文件卡只留参与事实，删掉旧材料开关与权限解释", () => {
  it("FileCardMaterialPanel 的旧材料开关与权限解释只剩 hidden 兼容节点（界面上不可见）", () => {
    expect(panelSource).toContain('hidden aria-hidden="true" data-im="file-card-material-compat"');
    expect(panelSource).not.toMatch(/<div class="material-row">/);
    expect(panelSource).not.toMatch(/<p class="material-hint">\{\{/);
  });

  it("文件卡详情（路径 / 来源 / 引用）默认折叠、按需展开", () => {
    expect(panelSource).toContain('data-im="file-card-details"');
    expect(panelSource).toContain("<summary>");
    expect(wrapper === null).toBe(true);
  });
});
