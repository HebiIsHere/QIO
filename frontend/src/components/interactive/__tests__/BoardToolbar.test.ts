/**
 * 底部工具栏 + 选中整理菜单的接线测试（子智能体 A 负责）。
 *
 * 这一版测的是**契约 §9.6 的新规则**，不是旧实现的形状：
 * - 工具栏常态只留：添加、板内搜索、撤销/重做、视图控制、右端提交区；
 *   未选中时**没有一排禁用按钮**（反例：旧实现把「所选成组 / 移出组 / 解除组 / 设为有序 /
 *   取消有序 / 合并组 / 删除所选」常驻在工具栏上，下面第一条用例会直接判它不通过）；
 * - 分组类操作跟着**所选对象**出现（SelectionMenu，由所选里的最后一张卡片渲染），
 *   多选只显示共同可用的操作；
 * - 卡片局部工具栏只放这张卡片自己的操作（编辑 / 复制 / 折叠 / 隐藏 / 书签 / 删除），
 *   不再出现「加入组 / 移出组」；整卡许可勾选 / 说明已移除；
 * - 视图控制读写 store.boardMode（画布共用这一份状态）；
 * - 板内搜索是浮层：输入框 data-im="search"，点结果 dispatch qio:interactive:locate-card；
 * - 撤销 / 重做跟随 store.canUndo / canRedo。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import BoardToolbar from "../BoardToolbar.vue";
import BoardCard from "../BoardCard.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import * as board from "../../../interactive/board";
import type { BoardCard as CardModel, BoardState } from "../../../interactive/types";

// #12：卡片「相关对话」入口的回归 —— 点开才查询，列表拿到真实分页。
const cardRefMocks = vi.hoisted(() => ({ fetchCardReferences: vi.fn() }));
vi.mock("../../../services/cardReferences", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../../services/cardReferences")>();
  return { ...actual, fetchCardReferences: cardRefMocks.fetchCardReferences };
});

describe("BoardToolbar 接线", () => {
  let store: ReturnType<typeof useInteractiveStore>;
  let labels: string[];

  beforeEach(() => {
    setActivePinia(createPinia());
    store = useInteractiveStore();
    store.board = board.emptyState("board_t");
    labels = [];
    // 模拟 store.commit 的效果（推撤销栈 + 保存），但跳过自动保存的定时器与网络。
    vi.spyOn(store, "commit").mockImplementation((next: BoardState, label: string) => {
      labels.push(label);
      store.board = { ...next, boardId: store.boardId };
    });
  });

  function setBoard(next: BoardState): void {
    store.board = board.normalizeState(next);
  }

  function twoCards(): BoardState {
    return board.addCard(board.addCard(board.emptyState("board_t"), { kind: "text", content: "一" }), {
      kind: "text",
      content: "二",
    });
  }

  it("常态只留必要入口：添加 / 撤销重做 / 视图 / 提交，搜索只在全局栏", () => {
    const wrapper = mount(BoardToolbar);
    // 2026-10-14：用户要求删除「操作说明」入口（help-toggle），这里不再要求它存在
    expect(wrapper.find('[data-im="search-toggle"]').exists()).toBe(false);
    for (const hook of ["board-toolbar", "add-menu", "undo", "redo", "submit"]) {
      expect(wrapper.find('[data-im="' + hook + '"]').exists(), hook).toBe(true);
    }
    // 反例（旧实现会挂）：分组类操作曾经常驻工具栏，且未选中时是一排禁用按钮
    for (const old of [
      "group-form",
      "group-join",
      "group-leave",
      "group-dissolve",
      "group-ordered",
      "group-unordered",
      "group-merge",
      "delete-selected",
    ]) {
      expect(wrapper.find('[data-im="board-toolbar"] [data-im="' + old + '"]').exists(), "工具栏不应再有 " + old).toBe(false);
    }
    // 未选中时工具栏里只剩撤销 / 重做可能不可用（收纳次要操作，而不是摆一排点不动的）；
    // #13：没有有效内容时提交按钮也会禁用并给下一步提示，这是本轮要求的行为。
    const disabled = wrapper.findAll('[data-im="board-toolbar"] button:disabled').map((item) => item.attributes("data-im"));
    expect(disabled.every((hook) => hook === "undo" || hook === "redo" || hook === "submit"), String(disabled)).toBe(true);
    // 文字卡片不再单独常驻：它只出现在添加菜单里（此时菜单收起，所以不在 DOM）
    expect(wrapper.find('[data-im="add-text"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("添加菜单：收起时三类入口都不在 DOM，点开后三类都在，代码 / 网址不再是入口", async () => {
    const wrapper = mount(BoardToolbar);
    const trigger = wrapper.get('[data-im="add-menu"]');
    expect(trigger.attributes("aria-expanded")).toBe("false");
    // 2026-10-14：文件与图片合并成同一种材料，添加菜单只剩两类入口
    for (const kind of ["text", "file"]) {
      expect(wrapper.find('[data-im="add-' + kind + '"]').exists(), kind).toBe(false);
    }

    await trigger.trigger("click");
    expect(wrapper.get('[data-im="add-menu"]').attributes("aria-expanded")).toBe("true");
    // 2026-10-14：文件与图片合并成同一种材料，添加菜单只剩两类入口
    for (const kind of ["text", "file"]) {
      expect(wrapper.find('[data-im="add-' + kind + '"]').exists(), kind).toBe(true);
    }
    // 契约 §1.7：文字、链接、代码写在同一张文字卡里 —— 菜单不再有独立的「代码」「网址」
    for (const gone of ["code", "url"]) {
      expect(wrapper.find('[data-im="add-' + gone + '"]').exists(), gone).toBe(false);
    }

    await wrapper.get('[data-im="add-file"]').trigger("click");
    expect(labels[0]).toContain("添加");
    expect(labels[0]).toContain("文件");
    expect(store.board?.cards).toHaveLength(1);
    expect(store.board?.cards[0].kind).toBe("file");
    expect(store.board?.cards[0].meta.name).toBe("未命名文件");
    // 添加完菜单收起：入口不再留在 DOM 里
    expect(wrapper.find('[data-im="add-file"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("手势固定：工具栏不再有会改变手势的常驻模式（2026-10-14：操作说明入口已按用户要求删除）", async () => {
    const wrapper = mount(BoardToolbar);
    // 反例（旧实现会挂）：选择 / 框选 / 连线 三个常驻模式按钮
    for (const old of ["mode-select", "mode-rect", "mode-link"]) {
      expect(wrapper.find('[data-im="' + old + '"]').exists(), "工具栏不应再有常驻模式 " + old).toBe(false);
    }
    expect(
      (store as unknown as { boardMode?: unknown }).boardMode,
      "store 不应再暴露可切换的指针模式",
    ).toBeUndefined();

    // 2026-10-14：用户要求删除「操作说明」入口与浮层 —— 工具栏里不再有手势说明
    expect(wrapper.find('[data-im="help-toggle"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="help-popover"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("板内搜索浮层已删除，底部工具栏不再提供第二个搜索入口", () => {
    const wrapper = mount(BoardToolbar);
    expect(wrapper.find('[data-im="search-toggle"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="search-panel"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="search"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("撤销 / 重做跟随 store.canUndo / canRedo", async () => {
    vi.useFakeTimers();
    try {
      setBoard(board.addCard(board.emptyState("board_t"), { kind: "text", content: "一条注释" }));
      const wrapper = mount(BoardToolbar);
      expect(wrapper.get('[data-im="undo"]').attributes("disabled")).toBeDefined();

      store.undoStack.push(JSON.stringify(board.emptyState("board_t")));
      await nextTick();
      expect(wrapper.get('[data-im="undo"]').attributes("disabled")).toBeUndefined();

      await wrapper.get('[data-im="undo"]').trigger("click");
      expect(store.board?.cards).toHaveLength(0);
      await nextTick();
      expect(wrapper.get('[data-im="redo"]').attributes("disabled")).toBeUndefined();

      await wrapper.get('[data-im="redo"]').trigger("click");
      expect(store.board?.cards).toHaveLength(1);
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("选中对象附近的整理菜单（SelectionMenu）", () => {
  let store: ReturnType<typeof useInteractiveStore>;
  let labels: string[];

  beforeEach(() => {
    setActivePinia(createPinia());
    store = useInteractiveStore();
    store.board = board.emptyState("board_t");
    labels = [];
    vi.spyOn(store, "commit").mockImplementation((next: BoardState, label: string) => {
      labels.push(label);
      store.board = { ...next, boardId: store.boardId };
    });
  });

  function mountCard(cardId: string, opts: { y?: number; toolbarTop?: number } = {}) {
    const card = store.board?.cards.find((item) => item.id === cardId) as CardModel;
    const selection = store.board?.selection ?? [];
    return mount(BoardCard, {
      props: {
        card,
        selected: selection.includes(cardId),
        highlight: false,
        dragging: false,
        x: card.x,
        y: opts.y ?? card.y,
        groupName: null,
        groups: (store.board?.groups ?? []).filter((group) => !group.deleted),
        toolbarLeft: 0,
        toolbarTop: opts.toolbarTop ?? card.y - 60,
        multi: selection.length > 1,
        connecting: false,
      },
    });
  }

  it("未选中时既不渲染卡片工具栏，也不渲染整理菜单", () => {
    const seed = board.addCard(board.emptyState("board_t"), { kind: "text", content: "一条注释" });
    store.board = seed;
    const wrapper = mountCard(seed.cards[0].id);
    expect(wrapper.find('[data-im="card-toolbar"]').exists()).toBe(false);
    expect(wrapper.find('[data-im="selection-menu"]').exists()).toBe(false);
    wrapper.unmount();
  });

  it("选中一张：卡片工具栏里只有卡片自己的操作，分组操作在整理菜单里", async () => {
    const seed = board.addCard(board.emptyState("board_t"), { kind: "text", content: "一条注释" });
    store.board = board.setSelection(seed, [seed.cards[0].id]);
    const wrapper = mountCard(seed.cards[0].id);

    const toolbar = wrapper.get('[data-im="card-toolbar"]');
    for (const hook of ["card-edit", "card-duplicate", "card-fold", "delete-card"]) {
      expect(toolbar.find('[data-im="' + hook + '"]').exists(), hook).toBe(true);
    }
    // 2026-10-24：视觉上是圆形图标；旧按钮保留在 DOM 只作兼容。
    // #12（0.3.8 实测）：相关对话原来藏在被 display:none 的「更多」面板里，鼠标点不到；
    // 现在它是可见的第六个圆钮（卡片工具栏的唯一相关对话入口）。
    for (const hook of ["card-icon-edit", "card-icon-copy", "card-icon-hide", "card-icon-bookmark", "card-icon-delete", "card-icon-references"]) {
      expect(toolbar.find('[data-im="' + hook + '"]').exists(), hook).toBe(true);
    }
    expect(toolbar.findAll('button[data-im^="card-icon-"]')).toHaveLength(6);
    // 整卡许可 UI 已移除：工具栏里不再有勾选框与许可「说明」
    expect(toolbar.find('[data-im="check"]').exists()).toBe(false);
    expect(toolbar.find(".check").exists()).toBe(false);
    expect(toolbar.find('[data-im="check-detail-text"]').exists()).toBe(false);
    // 反例（旧实现会挂）：加入组 / 移出组 曾经在卡片工具栏里
    expect(toolbar.text()).not.toContain("移出组");
    expect(toolbar.find("select").exists()).toBe(false);

    const trigger = wrapper.get('[data-im="selection-menu"]');
    expect(trigger.attributes("aria-expanded")).toBe("false");
    expect(wrapper.find('[data-im="selection-menu-list"]').exists()).toBe(false);

    await trigger.trigger("click");
    const menu = wrapper.get('[data-im="selection-menu-list"]');
    // 单张卡片：成组、合并组都没有意义 → 不出现（不是禁用）
    expect(menu.find('[data-im="group-form"]').exists()).toBe(false);
    expect(menu.find('[data-im="group-merge"]').exists()).toBe(false);
    expect(menu.find('[data-im="group-leave"]').exists()).toBe(false);
    expect(menu.find('[data-im="delete-selected"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("两张未分组卡片：整理菜单里能成组，真的调 board.ts 纯函数并 commit", async () => {
    const seed = board.addCard(board.addCard(board.emptyState("board_t"), { kind: "text", content: "一" }), { kind: "text", content: "二" });
    const ids = seed.cards.map((card) => card.id);
    store.board = board.setSelection(seed, ids);
    const wrapper = mountCard(ids[1]);

    await wrapper.get('[data-im="selection-menu"]').trigger("click");
    const form = wrapper.get('[data-im="group-form"]');
    await form.trigger("click");

    expect(labels[0]).toContain("分成一组");
    expect(store.board?.groups).toHaveLength(1);
    expect([...(store.board?.groups[0].members ?? [])].sort()).toEqual([...ids].sort());
    wrapper.unmount();
  });

  it("多选只显示共同可用的操作：只有一张卡在组里时没有「移出组」，两张都在才有", async () => {
    const seed = twoCardsLocal();
    const grouped = board.createGroup(seed, [seed.cards[0].id], "第一组");
    const ids = grouped.cards.map((card) => card.id);
    store.board = board.setSelection(grouped, ids);

    const mixed = mountCard(ids[1]);
    await mixed.get('[data-im="selection-menu"]').trigger("click");
    expect(mixed.find('[data-im="group-leave"]').exists()).toBe(false);
    mixed.unmount();

    const both = board.createGroup(grouped, [grouped.cards[1].id], "第二组");
    store.board = board.setSelection(both, ids);
    const wrapper = mountCard(ids[1]);
    await wrapper.get('[data-im="selection-menu"]').trigger("click");
    const menu = wrapper.get('[data-im="selection-menu-list"]');
    expect(menu.find('[data-im="group-leave"]').exists()).toBe(true);
    // 两个组 → 合并可用；两个都是普通组 → 「取消有序」不出现
    expect(menu.find('[data-im="group-merge"]').exists()).toBe(true);
    expect(menu.find('[data-im="group-unordered"]').exists()).toBe(false);
    expect(menu.find('[data-im="group-ordered"]').exists()).toBe(true);

    await menu.get('[data-im="group-merge"]').trigger("click");
    expect(labels.some((label) => label.includes("合并组"))).toBe(true);
    expect((store.board?.groups ?? []).filter((group) => !group.deleted)).toHaveLength(1);
    wrapper.unmount();
  });

  it("多选时只有所选里的最后一张卡片渲染工具栏（不再叠成一摞）", () => {
    const seed = twoCardsLocal();
    const ids = seed.cards.map((card) => card.id);
    store.board = board.setSelection(seed, ids);
    const first = mountCard(ids[0]);
    expect(first.find('[data-im="card-toolbar"]').exists()).toBe(false);
    first.unmount();
    const last = mountCard(ids[1]);
    const toolbar = last.get('[data-im="card-toolbar"]');
    expect(toolbar.attributes("data-card-id")).toBe(ids[1]);
    expect(toolbar.attributes("data-multi")).toBe("1");
    expect(toolbar.text()).toContain("多选：只显示共同适用的操作");
    last.unmount();
  });

  it("选中卡片后按下 Esc 只关菜单（不让板面把它当成取消拖动）", async () => {
    const seed = twoCardsLocal();
    const ids = seed.cards.map((card) => card.id);
    store.board = board.setSelection(seed, ids);
    const wrapper = mountCard(ids[1]);
    await wrapper.get('[data-im="selection-menu"]').trigger("click");
    expect(wrapper.find('[data-im="selection-menu-list"]').exists()).toBe(true);

    const seen: number[] = [];
    const onWindowKeydown = (event: KeyboardEvent) => seen.push(event.keyCode);
    window.addEventListener("keydown", onWindowKeydown);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await nextTick();
    window.removeEventListener("keydown", onWindowKeydown);

    expect(wrapper.find('[data-im="selection-menu-list"]').exists()).toBe(false);
    expect(seen).toEqual([]);
    wrapper.unmount();
  });

  it("#12 相关对话是可见的圆钮：点开才查询，并显示真实引用行", async () => {
    const seed = board.addCard(board.emptyState("board_t"), { kind: "text", content: "一条注释" });
    const cardId = seed.cards[0].id;
    store.board = board.setSelection(seed, [cardId]);
    cardRefMocks.fetchCardReferences.mockResolvedValue({
      cardId,
      card: { exists: true, title: "一条注释", currentVersion: 1 },
      references: [
        {
          refId: "ref_1",
          archiveId: "arc_1",
          cardId,
          version: 1,
          title: "一条注释",
          kind: "text",
          availability: "readable",
          messageId: "msg_1",
          boardId: "board_t",
          topicId: "topic_1",
          createdAt: "2026-12-13T00:00:00Z",
          excerpt: "引用摘录",
          message: null,
        },
      ],
      total: 1,
      offset: 0,
      limit: 10,
    });
    const wrapper = mountCard(cardId);
    const icon = wrapper.get('[data-im="card-icon-references"]');
    // 入口必须真的在卡片工具栏里（旧的「更多」面板被 display:none，鼠标点不到）
    expect(icon.attributes("aria-expanded")).toBe("false");
    expect(cardRefMocks.fetchCardReferences).not.toHaveBeenCalled();

    await icon.trigger("click");
    await flushPromises();
    expect(icon.attributes("aria-expanded")).toBe("true");
    // #12：列表用共享弹窗打开（Teleport 到 body）——不会被画布/工具栏宿主裁切，
    // 这才是「用户真的看得到、点得到」的入口。
    const panel = document.querySelector('[data-im="card-references-panel"]');
    expect(panel).not.toBeNull();
    expect(document.body.textContent).toContain("引用摘录");
    expect(cardRefMocks.fetchCardReferences).toHaveBeenCalledTimes(1);
    expect(cardRefMocks.fetchCardReferences.mock.calls[0][1]).toBe(cardId);
    wrapper.unmount();
  });

  function twoCardsLocal(): BoardState {
    return board.addCard(board.addCard(board.emptyState("board_t"), { kind: "text", content: "一" }), {
      kind: "text",
      content: "二",
    });
  }
});
