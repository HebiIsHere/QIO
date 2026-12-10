/**
 * 意图层的「到达动效 / 屏外水滴 / 屏幕空间恒定尺寸 / B2 卡片工具栏」（2026-12-10 定稿）。
 *
 * 守住四件事：
 * 1. 新意图到达：整块板四边闪一次（660ms），闪动**开始淡出**时屏外水滴浮现；
 * 2. 屏外标记：同方向合并成大水滴，不同方向各一个；尺寸是屏幕空间的（不在缩放层里）；
 * 3. 工具栏/详情/结果都在屏幕空间，不随画布缩放（结构上不在 .intent-world 里）；
 * 4. B2：没有常驻批量条；选中卡片才出卡片工具栏；勾满 2 条才出批次按钮。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

const mocks = vi.hoisted(() => ({
  api: {
    confirmSingleIntent: vi.fn(),
    batchConfirmIntents: vi.fn(),
    fetchRecoveryPreview: vi.fn(),
    recoverIntent: vi.fn(),
    rejectIntent: vi.fn(),
  },
  store: { boardId: "board_1", cancelExecution: vi.fn() },
}));

vi.mock("../../../../services/interactive", () => mocks.api);
vi.mock("../../../../stores/interactive", () => ({ useInteractiveStore: () => mocks.store }));

import IntentLayer from "../IntentLayer.vue";
import type { IntentViewWithDisplay } from "../intentDisplay";

const STAMP = "2026-12-10T00:00:00.000Z";
const VIEW_PORT = { width: 1000, height: 700, scale: 1 };

function view(id: string, overrides: Partial<IntentViewWithDisplay> = {}): IntentViewWithDisplay {
  return {
    intent_id: id,
    board_id: "board_1",
    version: 1,
    status: "proposed",
    title: "意图 " + id,
    goal: "做点事",
    expected: "得到结果",
    scope: { read_card_ids: [], allowed_actions: [] },
    depends_on: [],
    conflicts_with: [],
    authorization_valid: true,
    created_at: STAMP,
    updated_at: STAMP,
    ...overrides,
  } as unknown as IntentViewWithDisplay;
}

function mountLayer(views: IntentViewWithDisplay[], extra: Record<string, unknown> = {}) {
  return mount(IntentLayer, {
    props: {
      views,
      boardId: "board_1",
      view: { x: 0, y: 0, scale: 1 },
      width: VIEW_PORT.width,
      height: VIEW_PORT.height,
      scale: 1,
      cards: [],
      ...extra,
    },
    attachTo: document.body,
  });
}

function cardOf(wrapper: ReturnType<typeof mountLayer>, id: string) {
  return wrapper.findAll('[data-im="virtual-intent"]').find((item) => item.attributes("data-intent-id") === id)!;
}

/** 让一张卡成为「屏外」：放到视口右侧很远的有据可查的位置上（display 是板面坐标）。 */
function farRight(id: string) {
  return view(id, { display: { x: 4000, y: 200 } });
}

beforeEach(() => {
  vi.clearAllMocks();
  setActivePinia(createPinia());
  document.body.innerHTML = "";
});

describe("新意图到达：闪一次 + 淡出时水滴浮现", () => {
  it("首次挂载不闪；新增意图到达时整块板闪一次，闪动开始淡出（30%）时屏外水滴出现", async () => {
    vi.useFakeTimers();
    try {
      const wrapper = mountLayer([farRight("i1")]);
      await flushPromises();
      expect(wrapper.find('[data-im="intent-arrival-flash"]').exists(), "首屏不闪").toBe(false);
      // 首屏的屏外标记直接可见
      expect(wrapper.find('[data-im="intent-offscreen-arrow"]').exists()).toBe(true);

      await wrapper.setProps({ views: [farRight("i1"), farRight("i2")] });
      await flushPromises();
      expect(wrapper.find('[data-im="intent-arrival-flash"]').exists(), "新意图到达要闪一次").toBe(true);
      expect(wrapper.find('[data-im="intent-offscreen-arrow"]').exists(), "闪动期间标记先隐藏").toBe(false);

      // 30% × 660ms ≈ 198ms：闪动开始淡出，水滴开始浮现
      await vi.advanceTimersByTimeAsync(200);
      await flushPromises();
      expect(wrapper.find('[data-im="intent-arrival-flash"]').exists(), "闪动还在（尚未结束）").toBe(true);
      expect(wrapper.find('[data-im="intent-offscreen-arrow"]').exists(), "水滴已经浮现").toBe(true);

      // 660ms 之后闪动结束
      await vi.advanceTimersByTimeAsync(600);
      expect(wrapper.find('[data-im="intent-arrival-flash"]').exists(), "闪动只闪一次").toBe(false);
      wrapper.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("同方向的屏外意图合并成一个大水滴；不同方向各出一个小水滴", async () => {
    const same = mountLayer([farRight("a"), farRight("b")], { cards: [{ id: "c_low", x: -2000, y: -2000, w: 100, h: 100 }, { id: "c_high", x: 2000, y: 2000, w: 100, h: 100 }] });
    await flushPromises();
    const sameArrows = same.findAll('[data-im="intent-offscreen-arrow"]');
    expect(sameArrows).toHaveLength(1);
    expect(sameArrows[0].attributes("data-big")).toBe("1");
    same.unmount();

    const diff = mountLayer(
      [
        view("r", { display: { x: 4000, y: 200 } }),
        view("d", { display: { x: 300, y: 4000 } }),
        view("u", { display: { x: 300, y: -4000 } }),
      ],
      { cards: [{ id: "c_low", x: -2000, y: -2000, w: 100, h: 100 }, { id: "c_high", x: 2000, y: 2000, w: 100, h: 100 }] },
    );
    await flushPromises();
    const diffArrows = diff.findAll('[data-im="intent-offscreen-arrow"]');
    expect(diffArrows.length).toBe(3);
    expect(diffArrows.every((item) => item.attributes("data-big") === "0")).toBe(true);
    diff.unmount();
  });
});

describe("屏幕空间：标记/工具栏/详情不在缩放层里（恒定尺寸）", () => {
  it("卡片在 .intent-world 里（随板面缩放），标记与详情不在", async () => {
    const wrapper = mountLayer([farRight("i1")]);
    await flushPromises();
    expect(cardOf(wrapper, "i1").element.closest(".intent-world"), "卡片必须随画布缩放").not.toBeNull();
    expect(
      wrapper.find('[data-im="intent-offscreen-arrow"]').element.closest(".intent-world"),
      "水滴是屏幕空间 UI，不能被缩放",
    ).toBeNull();

    // 选中后：详情面板与工具栏也必须在屏幕空间
    cardOf(wrapper, "i1").element.dispatchEvent(
      new MouseEvent("pointerdown", { button: 0, clientX: 10, clientY: 10, bubbles: true }),
    );
    window.dispatchEvent(new MouseEvent("pointerup", { clientX: 10, clientY: 10, bubbles: true }));
    await flushPromises();
    expect(wrapper.find('[data-im="intent-detail"]').element.closest(".intent-world")).toBeNull();
    expect(wrapper.find('[data-im="intent-card-toolbar"]').element.closest(".intent-world")).toBeNull();
    wrapper.unmount();
  });
});

describe("B2 卡片工具栏", () => {
  it("没有常驻批量条；选中卡片出现工具栏；勾满两条才出批次按钮", async () => {
    const wrapper = mountLayer([farRight("i1"), farRight("i2")]);
    await flushPromises();
    expect(wrapper.find('[data-im="intent-batch-bar"]').exists(), "批量条不再常驻").toBe(false);
    expect(wrapper.find('[data-im="intent-card-toolbar"]').exists()).toBe(false);

    cardOf(wrapper, "i1").element.dispatchEvent(
      new MouseEvent("pointerdown", { button: 0, clientX: 10, clientY: 10, bubbles: true }),
    );
    window.dispatchEvent(new MouseEvent("pointerup", { clientX: 10, clientY: 10, bubbles: true }));
    await flushPromises();
    const toolbar = wrapper.find('[data-im="intent-card-toolbar"]');
    expect(toolbar.exists(), "选中后出现卡片工具栏").toBe(true);
    expect(toolbar.find('[data-im="intent-confirm"]').exists(), "单条确认在工具栏里").toBe(true);
    expect(wrapper.find('[data-im="intent-batch-confirm"]').exists()).toBe(false);

    for (const id of ["i1", "i2"]) {
      await cardOf(wrapper, id).find('[data-im="intent-check"]').setValue(true);
    }
    await flushPromises();
    expect(wrapper.find('[data-im="intent-batch-confirm"]').exists(), "勾满两条出现批次按钮").toBe(true);
    const batchButton = wrapper.find('[data-im="intent-batch-confirm"]');
    expect(batchButton.text()).toContain("同批确认");
    expect(batchButton.get('[data-im="intent-batch-count"]').text()).toBe("2");
    expect(wrapper.find('[data-im="intent-batch-hint"]').exists(), "不再有解释句").toBe(false);
    wrapper.unmount();
  });
});

describe("点击水滴：请求平滑平移视野", () => {
  it("单张：请求把那张卡带到视口中心；多张：请求刚好装下这一组", async () => {
    const wrapper = mountLayer([farRight("i1")]);
    await flushPromises();
    const events: Array<{ x: number; y: number; scale: number; ms: number }> = [];
    const listener = (event: Event) => events.push((event as CustomEvent).detail);
    window.addEventListener("qio:interactive:pan-view", listener as EventListener);
    wrapper.find('[data-im="intent-offscreen-arrow"]').trigger("click");
    expect(events).toHaveLength(1);
    expect(events[0].ms).toBe(820);
    window.removeEventListener("qio:interactive:pan-view", listener as EventListener);

    const multi = mountLayer([farRight("a"), farRight("b")], { cards: [{ id: "c_low", x: -2000, y: -2000, w: 100, h: 100 }, { id: "c_high", x: 2000, y: 2000, w: 100, h: 100 }] });
    await flushPromises();
    const groupEvents: Array<{ ms: number }> = [];
    const groupListener = (event: Event) => groupEvents.push((event as CustomEvent).detail);
    window.addEventListener("qio:interactive:pan-view", groupListener as EventListener);
    multi.find('[data-im="intent-offscreen-arrow"]').trigger("click");
    expect(groupEvents).toHaveLength(1);
    expect(groupEvents[0].ms, "多张合并的大水滴用更长一点的时间").toBe(900);
    window.removeEventListener("qio:interactive:pan-view", groupListener as EventListener);
    wrapper.unmount();
    multi.unmount();
  });
});