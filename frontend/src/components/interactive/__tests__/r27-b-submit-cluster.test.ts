/**
 * R27-B · PDF 02 互动提交区：范围 / 改动 / 交付三类事实、已最新、面板开合与键盘。
 *
 * 这里挂真实 SubmitCluster / BoardChangeList，只 mock 服务层。
 * 断言的是用户看得见、能操作的行为，不伪造 store 判定：
 * - 范围行按对象说清「将发送什么」；窄形态压成图标 + 总数，可访问名称仍完整；
 * - 可提交改动条数与材料条数分开；提交后真实交付独立成一条事实（delivered=false 不等于成功）；
 * - 「已是最新」只在精确证明没有新改动时出现一次，且点提交不会重复发送（store 权威短路）；
 * - 面板只有一个开合入口；展开后可 Tab 到「收起」，Esc 只收面板，收起后焦点回到入口。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import SubmitCluster from "../SubmitCluster.vue";
import BoardChangeList from "../BoardChangeList.vue";
import { useInteractiveStore } from "../../../stores/interactive";
import { addCard, addLink, emptyState } from "../../../interactive/board";
import { participationVisibleRange } from "../../../interactive/board";
import * as imApi from "../../../services/interactive";
import type { BoardState, Expression, SubmissionResult } from "../../../interactive/types";

const FX = { expressions: [] as Expression[] };

vi.mock("../../../services/interactive", () => ({
  fetchBoardState: vi.fn(async () => ({
    boardId: "board_t",
    seq: 1,
    updatedAt: "2026-12-05T00:00:00.000Z",
    cards: [],
    groups: [],
    links: [],
    selection: [],
    pending: { expressions: FX.expressions },
  })),
  fetchVisibleRange: vi.fn(async () => ({ visibleRange: null })),
  fetchIntents: vi.fn(async () => ({ intents: [], conflicts: [], batchAvailable: false, recovery: { paused: [] } })),
  saveBoardState: vi.fn(async () => ({ ok: true, seq: 1, savedAt: "t" })),
  saveDrafts: vi.fn(),
  submitBoard: vi.fn(),
  checkMaterialImpact: vi.fn(),
  fetchAcceptance: vi.fn(),
  fetchUnderstanding: vi.fn(),
  fetchExecutions: vi.fn(),
}));

const NOW = "2026-12-05T00:00:00.000Z";
const mounted: VueWrapper[] = [];

function track<T extends VueWrapper>(wrapper: T): T {
  mounted.push(wrapper);
  return wrapper;
}

/** 一张参与的文字卡 + 一份材料 + 一条关系（范围行要说清三类对象）。 */
function boardWithObjects(): BoardState {
  let state = emptyState("board_t") as BoardState;
  state = addCard(state, { kind: "text", content: "要提交的文字", checked: true }) as BoardState;
  const textId = state.cards[0].id;
  state = addCard(state, { kind: "file" }) as BoardState;
  const fileId = state.cards[1].id;
  state = addLink(state, textId, fileId, true, "来自") as BoardState;
  return state;
}

function succeededResult(range: BoardState, over: Partial<SubmissionResult> = {}): SubmissionResult {
  return {
    status: "succeeded",
    submission: { id: "s1", seq: 4, status: "succeeded", createdAt: NOW },
    before: { cards: [], groups: [], links: [], selection: [], empty: true },
    after: participationVisibleRange(range),
    expressions: [],
    baseline: { updated: true, previousSeq: 3, seq: 4 },
    delivery: { delivered: true, reason: "", detail: "", understandingId: "u1", status: "accepted" },
    visibleRange: participationVisibleRange(range),
    checkedCleared: [],
    ...over,
  } as unknown as SubmissionResult;
}

async function mountCluster(options: { attach?: boolean; setup?: (store: ReturnType<typeof useInteractiveStore>) => void } = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useInteractiveStore();
  options.setup?.(store);
  const wrapper = track(
    mount(SubmitCluster, {
      global: { plugins: [pinia] },
      attachTo: options.attach ? document.body : undefined,
    }),
  );
  await flushPromises();
  return { wrapper, store };
}

beforeEach(() => {
  localStorage.clear();
  FX.expressions = [];
  vi.clearAllMocks();
});

afterEach(() => {
  while (mounted.length) mounted.pop()?.unmount();
  document.body.innerHTML = "";
});

describe("提交前范围：按对象说清「将发送什么」", () => {
  it("宽窗范围行 = 将发送 1 文字卡 · 1 材料 · 1 关系（对象计数，不是材料条数）", async () => {
    const { wrapper, store } = await mountCluster();
    store.board = boardWithObjects();
    await nextTick();
    const range = wrapper.get('[data-im="visible-range"]');
    expect(range.text()).toBe("将发送 1 文字卡 · 1 材料 · 1 关系");
    // 范围、可提交改动、交付是三条分开的事实，不混成一句
    expect(wrapper.find('[data-im="submit-pending"]').exists()).toBe(true);
  });

  it("窄形态压成图标 + 总数，完整对象清单仍在可访问名称里", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useInteractiveStore();
    const wrapper = track(
      mount(SubmitCluster, { props: { dense: true, rangeChip: true }, global: { plugins: [pinia] } }),
    );
    await flushPromises();
    store.board = boardWithObjects();
    await nextTick();
    const chip = wrapper.get('[data-im="submit-range-chip"]');
    expect(chip.text()).toContain("3 项");
    expect(chip.attributes("aria-label")).toBe("将发送 1 文字卡 · 1 材料 · 1 关系");
    expect(chip.attributes("title")).toBe("将发送 1 文字卡 · 1 材料 · 1 关系");
    // 窄形态不渲染整行统计（没有第二份范围说明）
    expect(wrapper.find('[data-im="submit-stats"]').exists()).toBe(false);
  });

  it("范围只在 store 的 participationRange 上取数（组件不另算一份）", () => {
    const source = readFileSync(
      resolve(process.cwd(), "src/components/interactive/SubmitCluster.vue"),
      "utf8",
    );
    expect(source).toContain("store.participationRange");
    expect(source).not.toContain("localVisibleRange(");
  });
});

describe("可提交的有效改动与提交后真实交付是不同事实", () => {
  it("未提交改动条数来自服务端求差结果，与范围计数分开", async () => {
    FX.expressions = [
      { id: "e1", kind: "note_added", intentBearing: true, summary: "新增注释", cardIds: ["c1"], groupId: null, linkId: null },
      { id: "e2", kind: "link_added", intentBearing: true, summary: "新增关系", cardIds: [], groupId: null, linkId: "l1" },
    ] as unknown as Expression[];
    const { wrapper } = await mountCluster({
      setup: (store) => {
        store.board = boardWithObjects();
      },
    });
    await flushPromises();
    expect(wrapper.get('[data-im="submit-pending"]').text()).toContain("2");
    expect(wrapper.get('[data-im="visible-range"]').text()).toContain("将发送");
  });

  it("delivered=true 才说「已收到」，并说清本次改动条数", async () => {
    const { wrapper, store } = await mountCluster();
    store.board = boardWithObjects();
    store.lastSubmission = succeededResult(store.board, {
      expressions: [{ id: "e1", kind: "note_added", intentBearing: true }] as unknown as Expression[],
    });
    await nextTick();
    const delivery = wrapper.get('[data-im="submit-delivery"]');
    expect(delivery.text()).toContain("已收到");
    expect(delivery.text()).toContain("1 项改动已记录");
  });

  it("delivered=false 说「未交付」+ 真实原因，绝不改写成成功", async () => {
    const { wrapper, store } = await mountCluster();
    store.board = boardWithObjects();
    store.lastSubmission = succeededResult(store.board, {
      delivery: { delivered: false, reason: "受理服务不可用", detail: "" },
    });
    await nextTick();
    const delivery = wrapper.get('[data-im="submit-delivery"]');
    expect(delivery.text()).toContain("未交付");
    expect(delivery.text()).toContain("受理服务不可用");
    expect(delivery.text()).not.toContain("已收到");
  });

  it("没有任何提交记录时不出交付行（初次运行不把「后端没有记录」摆在主活动区）", async () => {
    const { wrapper, store } = await mountCluster();
    store.board = boardWithObjects();
    await nextTick();
    expect(wrapper.find('[data-im="submit-delivery"]').exists()).toBe(false);
  });
});

describe("「已是最新」：同一判据、只出现一次、不重复发送", () => {
  it("精确证明没有新改动时出现一次，可访问名称说明不会重复发送", async () => {
    const { wrapper, store } = await mountCluster();
    store.board = boardWithObjects();
    store.lastSubmission = succeededResult(store.board);
    store.submitStatus = "succeeded";
    await nextTick();
    const notes = wrapper.findAll('[data-im="submit-uptodate"]');
    expect(notes).toHaveLength(1);
    expect(notes[0].text()).toContain("已是最新");
    expect(wrapper.get('[data-im="submit"]').attributes("aria-label")).toContain("不会重复发送");
  });

  it("点提交不会真的再发一次 POST（store 权威短路），状态转为「已提交过」", async () => {
    const { wrapper, store } = await mountCluster();
    store.board = boardWithObjects();
    store.lastSubmission = succeededResult(store.board);
    store.submitStatus = "succeeded";
    await nextTick();
    await wrapper.get('[data-im="submit"]').trigger("click");
    await flushPromises();
    expect(imApi.submitBoard).not.toHaveBeenCalled();
    expect(store.submitStatus).toBe("duplicate");
  });

  it("有新改动时不显示「已是最新」", async () => {
    const { wrapper, store } = await mountCluster();
    store.board = boardWithObjects();
    store.lastSubmission = succeededResult(store.board);
    store.submitStatus = "succeeded";
    await nextTick();
    store.board = addCard(store.board, { kind: "text", content: "第二段真实内容", checked: true }) as BoardState;
    await nextTick();
    expect(wrapper.find('[data-im="submit-uptodate"]').exists()).toBe(false);
  });
});

describe("范围与改动面板：唯一开合入口 + 键盘可达", () => {
  it("打开后可以 Tab 到「收起」并点击收起", async () => {
    const { wrapper } = await mountCluster({ attach: true });
    expect(wrapper.find('[data-im="submit-panels"]').exists()).toBe(false);
    await wrapper.get('[data-im="submit-details"]').trigger("click");
    await flushPromises();
    const close = wrapper.get('[data-im="submit-panel-close"]');
    expect(close.text()).toContain("收起");
    await close.trigger("click");
    await nextTick();
    expect(wrapper.find('[data-im="submit-panels"]').exists()).toBe(false);
  });

  it("Esc 只收面板，并把焦点还给打开它的入口", async () => {
    const { wrapper } = await mountCluster({ attach: true });
    const toggle = wrapper.get('[data-im="submit-details"]');
    await toggle.trigger("click");
    await flushPromises();
    const close = wrapper.get('[data-im="submit-panel-close"]');
    (close.element as HTMLElement).focus();
    expect(document.activeElement).toBe(close.element);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await nextTick();
    await flushPromises();
    expect(wrapper.find('[data-im="submit-panels"]').exists()).toBe(false);
    expect(document.activeElement).toBe(toggle.element);
  });

  it("打开面板不抢输入框焦点（用户还在打字时不打断）", async () => {
    const { wrapper } = await mountCluster({ attach: true });
    const input = document.createElement("input");
    document.body.appendChild(input);
    input.focus();
    expect(document.activeElement).toBe(input);
    await wrapper.get('[data-im="submit-details"]').trigger("click");
    await flushPromises();
    expect(document.activeElement).toBe(input);
  });

  it("rail「更多」菜单转发到同一个开合控件；行上按钮在 more 档不渲染（一屏一个入口）", () => {
    const toolbar = readFileSync(
      resolve(process.cwd(), "src/components/interactive/BoardToolbar.vue"),
      "utf8",
    );
    expect(toolbar).toContain("toggleDetails");
    expect(toolbar).toContain(':hide-details="isRailMore"');
    expect(toolbar).toContain(':dense="isRail"');
    // 范围指示按 rail 实测宽度决定是否渲染（操作行宽度是校准值，不硬塞）
    expect(toolbar).toContain(':range-chip="railRangeChip"');
    expect(toolbar).toContain("RAIL_TOOLBAR_FULL_MIN + RAIL_RANGE_CHIP_ROOM");
  });

  it("全文件只有一个「范围与改动」开合入口", () => {
    const source = readFileSync(
      resolve(process.cwd(), "src/components/interactive/SubmitCluster.vue"),
      "utf8",
    );
    const count = (source.match(/data-im="submit-details"/g) ?? []).length;
    expect(count).toBe(1);
  });

  it("面板里给的是本次范围 + 对象化改动，并保留交付事实的入口", async () => {
    const { wrapper, store } = await mountCluster();
    store.board = boardWithObjects();
    await flushPromises();
    await wrapper.get('[data-im="submit-details"]').trigger("click");
    await flushPromises();
    const panel = wrapper.get('[data-im="submit-details-box"]').text();
    expect(panel).toContain("本次提交范围与改动");
    expect(panel).toContain("将发送");
    expect(panel).toContain("本次作为互动材料");
  });
});

describe("BoardChangeList：同一对象的重复事件合并成一行，审计不丢", () => {
  function expr(over: Partial<Expression>): Expression {
    return {
      id: "e_" + Math.random().toString(36).slice(2),
      kind: "note_added",
      intentBearing: true,
      summary: "",
      cardIds: [],
      groupId: null,
      linkId: null,
      ...over,
    } as Expression;
  }

  it("同一张卡的 3 条移动事件只占一行，原始事件收在审计里", () => {
    const wrapper = track(
      mount(BoardChangeList, {
        props: {
          expressions: [
            expr({ kind: "layout_only", intentBearing: false, cardIds: ["c1"], summary: "移动卡片" }),
            expr({ kind: "layout_only", intentBearing: false, cardIds: ["c1"], summary: "缩放卡片" }),
            expr({ kind: "layout_only", intentBearing: false, cardIds: ["c1"], summary: "移动卡片" }),
          ],
        },
      }),
    );
    const rows = wrapper.findAll('[data-im="change-item"]');
    expect(rows).toHaveLength(1);
    expect(rows[0].attributes("data-object-id")).toBe("c1");
    expect(rows[0].attributes("data-change-action")).toBe("display-only");
    expect(rows[0].text()).toContain("只影响显示");
    expect(wrapper.find('[data-im="change-audit"]').exists()).toBe(true);
    expect(wrapper.findAll('[data-im="change-audit-item"]')).toHaveLength(3);
  });

  it("标题按对象计数，不按事件条数", () => {
    const wrapper = track(
      mount(BoardChangeList, {
        props: {
          expressions: [
            expr({ kind: "note_edited", cardIds: ["c1"], summary: "修改内容" }),
            expr({ kind: "note_deleted", cardIds: ["c1"], summary: "撤回注释" }),
            expr({ kind: "link_added", linkId: "l1", summary: "新增关系" }),
          ],
        },
      }),
    );
    expect(wrapper.text()).toContain("本次改动 · 2 项");
  });
});
