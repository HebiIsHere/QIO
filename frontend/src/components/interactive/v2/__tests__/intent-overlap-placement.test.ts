/**
 * 意图卡落点解析（重叠避免）——2026-12-10 用户反馈「两张虚线卡叠在同一处，读不出来」。
 *
 * 守住三件事：
 * 1. 纯函数：同一份输入同一份几何 → 结果恒定；每张卡都在板面内、绝不 NaN；
 * 2. 优先尊重 QIO / 持久化的首选点，只有压住东西时才挪到最近空位（不整层重排）；
 * 3. 拖动中的卡 pinned：手决定位置，算法不给它让路，只让别的卡绕开。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

const mocks = vi.hoisted(() => ({
  api: {
    confirmSingleIntent: vi.fn(),
    batchConfirmIntents: vi.fn(),
    fetchRecoveryPreview: vi.fn(),
    recoverIntent: vi.fn(),
    rejectIntent: vi.fn(),
  },
  store: { boardId: "board_1" },
}));

vi.mock("../../../../services/interactive", () => mocks.api);
vi.mock("../../../../stores/interactive", () => ({ useInteractiveStore: () => mocks.store }));

import IntentLayer from "../IntentLayer.vue";
import {
  DEFAULT_INTENT_CARD_SIZE,
  placeIntentDisplaysAvoidingOverlap,
  type IntentViewWithDisplay,
} from "../intentDisplay";

const CARD = DEFAULT_INTENT_CARD_SIZE;
const BOUNDS = { w: 1600, h: 900 };
const STAMP = "2026-12-10T00:00:00.000Z";

function view(overrides: Partial<IntentViewWithDisplay> = {}): IntentViewWithDisplay {
  return {
    intent_id: "i1",
    board_id: "board_1",
    version: 1,
    status: "proposed",
    title: "整理材料",
    goal: "把材料整理成清单",
    expected: "得到清单",
    scope: { read_card_ids: ["c1"], allowed_actions: ["add_text_card"] },
    depends_on: [],
    conflicts_with: [],
    authorization_valid: true,
    created_at: STAMP,
    updated_at: STAMP,
    ...overrides,
  } as IntentViewWithDisplay;
}

function styleOf(element: Element): Record<string, number> {
  const out: Record<string, number> = {};
  for (const part of (element.getAttribute("style") ?? "").split(";")) {
    const at = part.indexOf(":");
    if (at < 0) continue;
    out[part.slice(0, at).trim()] = Number.parseFloat(part.slice(at + 1));
  }
  return out;
}

function rectOf(element: Element): { x: number; y: number; w: number; h: number } {
  const style = styleOf(element);
  return { x: style.left ?? 0, y: style.top ?? 0, w: CARD.w, h: CARD.h };
}

function overlaps(a: { x: number; y: number; w: number; h: number }, b: { x: number; y: number; w: number; h: number }): boolean {
  return (
    Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x) > 0 &&
    Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y) > 0
  );
}

function mountLayer(views: IntentViewWithDisplay[], extra: Record<string, unknown> = {}) {
  return mount(IntentLayer, {
    props: { views, boardId: "board_1", width: BOUNDS.w, height: BOUNDS.h, ...extra },
    attachTo: document.body,
  });
}

function cardOf(wrapper: ReturnType<typeof mountLayer>, intentId: string) {
  return wrapper.findAll('[data-im="virtual-intent"]').find((item) => item.attributes("data-intent-id") === intentId)!;
}

beforeEach(() => {
  vi.clearAllMocks();
  setActivePinia(createPinia());
  document.body.innerHTML = "";
});

describe("placeIntentDisplaysAvoidingOverlap：纯函数", () => {
  it("两张卡首选点完全相同：第二张被挪开，两张矩形不相交", () => {
    const placed = placeIntentDisplaysAvoidingOverlap(
      [
        { id: "a", point: { x: 300, y: 200 } },
        { id: "b", point: { x: 300, y: 200 } },
      ],
      CARD,
      BOUNDS,
    );
    expect(placed.a).toEqual({ x: 300, y: 200 });
    expect(placed.b).not.toEqual(placed.a);
    const ra = { ...placed.a, w: CARD.w, h: CARD.h };
    const rb = { ...placed.b, w: CARD.w, h: CARD.h };
    expect(overlaps(ra, rb)).toBe(false);
  });

  it("压住板面卡片：挪到障碍外的最近空位，且仍在板面内", () => {
    const obstacle = { x: 300, y: 200, w: 300, h: 180 };
    const placed = placeIntentDisplaysAvoidingOverlap(
      [{ id: "a", point: { x: 320, y: 210 } }],
      CARD,
      BOUNDS,
      [obstacle],
    );
    expect(placed.a).toBeDefined();
    expect(overlaps({ ...placed.a, w: CARD.w, h: CARD.h }, obstacle)).toBe(false);
    expect(placed.a.x).toBeGreaterThanOrEqual(0);
    expect(placed.a.y).toBeGreaterThanOrEqual(0);
    expect(placed.a.x + CARD.w).toBeLessThanOrEqual(BOUNDS.w);
    expect(placed.a.y + CARD.h).toBeLessThanOrEqual(BOUNDS.h);
  });

  it("拖动中的卡 pinned：位置一动不动，别的卡绕开它", () => {
    const obstacle = { x: 500, y: 300, w: 300, h: 300 };
    const placed = placeIntentDisplaysAvoidingOverlap(
      [
        { id: "dragged", point: { x: 520, y: 320 }, pinned: true },
        { id: "other", point: { x: 520, y: 320 } },
      ],
      CARD,
      BOUNDS,
      [obstacle],
    );
    // 手拖到障碍上也不挪：用户拖到哪就画到哪
    expect(placed.dragged).toEqual({ x: 520, y: 320 });
    expect(placed.other).not.toEqual(placed.dragged);
    expect(
      overlaps({ ...placed.other, w: CARD.w, h: CARD.h }, { x: 520, y: 320, w: CARD.w, h: CARD.h }),
    ).toBe(false);
  });

  it("确定性：同一份输入算两次结果完全相同（不会每帧抖）", () => {
    const items = [
      { id: "a", point: { x: 100, y: 100 } },
      { id: "b", point: { x: 100, y: 100 } },
      { id: "c", point: { x: 100, y: 100 } },
    ];
    const first = placeIntentDisplaysAvoidingOverlap(items, CARD, BOUNDS, [{ x: 90, y: 90, w: 280, h: 170 }]);
    const second = placeIntentDisplaysAvoidingOverlap(items, CARD, BOUNDS, [{ x: 90, y: 90, w: 280, h: 170 }]);
    expect(second).toEqual(first);
    expect(Object.keys(first)).toHaveLength(3);
  });

  it("量不到可用区域（0×0）时一张都不挪：保持首选点（接线前的老行为）", () => {
    // jsdom / 首帧宽度为 0：没有几何就谈不上「最近空位」，硬夹只会把卡片全压到原点
    const placed = placeIntentDisplaysAvoidingOverlap(
      [
        { id: "a", point: { x: 100, y: 100 } },
        { id: "b", point: { x: 100, y: 100 } },
      ],
      CARD,
      { w: 0, h: 0 },
      [{ x: 0, y: 0, w: 2000, h: 2000 }],
    );
    expect(placed).toEqual({ a: { x: 100, y: 100 }, b: { x: 100, y: 100 } });
  });

  it("可用区放不下时退回整块板面：卡片彼此仍不重叠（宁可被面板盖住也不叠）", () => {
    // 可用区 400×200 放不下两张 260×150 的卡
    const placed = placeIntentDisplaysAvoidingOverlap(
      [
        { id: "a", point: { x: 100, y: 100 } },
        { id: "b", point: { x: 100, y: 100 } },
      ],
      CARD,
      { x: 0, y: 0, w: 400, h: 200 },
      [],
      24,
      10,
      { x: 0, y: 0, w: 1600, h: 900 },
    );
    expect(overlaps({ ...placed.a, w: CARD.w, h: CARD.h }, { ...placed.b, w: CARD.w, h: CARD.h })).toBe(false);
    // 至少一张落在可用区之外（说明确实退回了整块板面）
    const inside = (p: { x: number; y: number }) => p.x + CARD.w <= 400 && p.y + CARD.h <= 200;
    expect(inside(placed.a) && inside(placed.b)).toBe(false);
  });

  it("坏输入不死：NaN 坐标 / 重复 id / 空列表都给出可用的结果", () => {
    const placed = placeIntentDisplaysAvoidingOverlap(
      [
        { id: "a", point: { x: Number.NaN, y: Number.NaN } },
        { id: "a", point: { x: 10, y: 10 } },
        { id: "", point: { x: 20, y: 20 } },
      ] as never,
      CARD,
      BOUNDS,
      [{ x: Number.NaN, y: 0, w: 100, h: 100 }] as never,
    );
    expect(Object.keys(placed)).toEqual(["a"]);
    expect(Number.isFinite(placed.a.x)).toBe(true);
    expect(Number.isFinite(placed.a.y)).toBe(true);
    expect(placeIntentDisplaysAvoidingOverlap([], CARD, BOUNDS)).toEqual({});
  });
});

describe("IntentLayer：两张意图卡不再叠死", () => {
  it("同一 display 坐标的两张卡渲染后位置不同、矩形不相交", () => {
    const wrapper = mountLayer([
      view({ intent_id: "i1", display: { x: 120, y: 90 } }),
      view({ intent_id: "i2", display: { x: 120, y: 90 } }),
    ]);
    const r1 = rectOf(cardOf(wrapper, "i1").element);
    const r2 = rectOf(cardOf(wrapper, "i2").element);
    expect(r1).not.toEqual(r2);
    expect(overlaps(r1, r2)).toBe(false);
    wrapper.unmount();
  });

  it("意图卡上的按下不再冒泡：拖它不会带着下面的板面一起平移", () => {
    const wrapper = mountLayer([view({ intent_id: "i1" })]);
    const spy = vi.fn();
    wrapper.find('[data-im="intent-layer"]').element.addEventListener("pointerdown", spy);
    cardOf(wrapper, "i1").element.dispatchEvent(
      new MouseEvent("pointerdown", { bubbles: true, cancelable: true, clientX: 20, clientY: 20 }),
    );
    expect(spy, "pointerdown 必须停在意图卡上，不能冒泡到板面").not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("可用区域：卡片被夹进可用区，层内矩形跟着可用区走（不被对话窗口压住）", () => {
    const area = { x: 40, y: 20, w: 600, h: 400 };
    const needle = mountLayer([view({ intent_id: "i1", display: { x: 900, y: 700 } })], { area });
    const section = needle.find('[data-im="intent-layer"]');
    expect(section.attributes("style")).toContain("left: 40px");
    expect(section.attributes("style")).toContain("top: 20px");
    expect(section.attributes("style")).toContain("width: 600px");
    expect(section.attributes("style")).toContain("height: 400px");
    // 首选点 (900,700) 在可用区之外 → 夹进右下角；卡片坐标相对本层左上角，所以要减掉原点
    const rect = rectOf(cardOf(needle, "i1").element);
    expect(rect.x).toBe(area.w - CARD.w);
    expect(rect.y).toBe(area.h - CARD.h);
    needle.unmount();
  });

  it("压住板面卡片的意图卡会挪到卡片外（obstacles 生效）", () => {
    const obstacle = { x: 300, y: 200, w: 340, h: 220 };
    const wrapper = mountLayer([view({ intent_id: "i1", display: { x: 320, y: 210 } })], {
      obstacles: [obstacle],
    });
    const rect = rectOf(cardOf(wrapper, "i1").element);
    expect(overlaps(rect, obstacle)).toBe(false);
    wrapper.unmount();
  });

  it("拖动中的卡跟着手走：障碍物不让路（pinned），松手仍交回 display-change", async () => {
    const obstacle = { x: 200, y: 100, w: 400, h: 400 };
    const wrapper = mountLayer([view({ intent_id: "i1", display: { x: 200, y: 100 } })], {
      obstacles: [obstacle],
    });
    const card = cardOf(wrapper, "i1");
    const start = rectOf(card.element);
    card.element.dispatchEvent(new MouseEvent("pointerdown", { clientX: 10, clientY: 10, bubbles: true }));
    window.dispatchEvent(new MouseEvent("pointermove", { clientX: 70, clientY: 40, bubbles: true }));
    await wrapper.vm.$nextTick();
    const moved = rectOf(cardOf(wrapper, "i1").element);
    // 手往右下推 60/30，卡片必须跟着走（哪怕下方就是障碍物）
    expect(moved.x).toBe(start.x + 60);
    expect(moved.y).toBe(start.y + 30);
    window.dispatchEvent(new MouseEvent("pointerup", { clientX: 70, clientY: 40, bubbles: true }));
    const emitted = wrapper.emitted("display-change") as Array<[{ intentId: string; x: number; y: number }]>;
    expect(emitted[emitted.length - 1]?.[0]).toEqual({ intentId: "i1", x: start.x + 60, y: start.y + 30 });
    wrapper.unmount();
  });
});