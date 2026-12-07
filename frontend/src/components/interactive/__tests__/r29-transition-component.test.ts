/**
 * R29-D 转场覆盖层（组件层）。
 *
 * 这里守的是三件容易被“看起来能跑”掩盖的事：
 * - 旧板静态副本必须真的去交互/id/tabindex/aria，且画布快照、裁剪与滚动位置正确；
 * - 真实星球的端口调用顺序（init → 挂浏览窗口 → 先源点后目标点 → 转向 → 清理）；
 * - 卸载/完成只发生一次，且不残留 RAF。
 *
 * usePlanetScene 与后端接口一律 fake：本文件不依赖 WebGL、网络或模型。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import BoardTopicTransition from "../v2/BoardTopicTransition.vue";
import type { BoardSwitchRunLike } from "../../../composables/useBoardTopicTransition";

const h = vi.hoisted(() => {
  const calls: string[] = [];
  const fns = {
    calls,
    init: vi.fn(() => {
      calls.push("init");
    }),
    attachBrowse: vi.fn(() => {
      calls.push("attachBrowse");
    }),
    setTopics: vi.fn(),
    refreshWindow: vi.fn(),
    primeCamera: vi.fn(),
    setReveal: vi.fn((t: number) => {
      calls.push(`reveal:${t}`);
    }),
    cancelAnimation: vi.fn(() => {
      calls.push("cancelAnimation");
    }),
    setPaused: vi.fn(),
    dispose: vi.fn(() => {
      calls.push("scene.dispose");
    }),
    projectTopic: vi.fn((topicId: string) => {
      calls.push(`project:${topicId}`);
      return topicId === "topic-a" ? { x: 200, y: 220, z: 0 } : { x: 820, y: 460, z: 0 };
    }),
    rotateToTopic: vi.fn((topicId: string, _durationMs?: number, _onFrame?: (progress: number) => void) => {
      calls.push(`rotate:${topicId}`);
      return Promise.resolve();
    }),
    planetOverview: vi.fn(async () => ({ topics: [], total: 0, visible_capacity: 16 })),
    webglOK: { value: true },
    scene: null as unknown,
  };
  return fns;
});

vi.mock("../../../composables/usePlanetScene", () => ({
  usePlanetScene: () => {
    const scene = {
      webglOK: h.webglOK,
      init: h.init,
      attachBrowse: h.attachBrowse,
      setTopics: h.setTopics,
      refreshWindow: h.refreshWindow,
      primeCamera: h.primeCamera,
      setReveal: h.setReveal,
      cancelAnimation: h.cancelAnimation,
      setPaused: h.setPaused,
      dispose: h.dispose,
      projectTopic: h.projectTopic,
      rotateToTopic: h.rotateToTopic,
    };
    h.scene = scene;
    return scene;
  },
}));

vi.mock("../../../services/api", () => ({
  api: { planetOverview: h.planetOverview },
}));

interface Clock {
  readonly now: number;
  raf: (cb: (time: number) => void) => number;
  cancel: (handle: number) => void;
  step: (ms?: number) => void;
  pending: () => number;
}

function makeClock(): Clock {
  let now = 0;
  let next = 0;
  const pending = new Map<number, (time: number) => void>();
  return {
    get now() {
      return now;
    },
    raf: (cb) => {
      const id = ++next;
      pending.set(id, cb);
      return id;
    },
    cancel: (id) => {
      pending.delete(id);
    },
    step: (ms = 16) => {
      now += ms;
      const batch = [...pending.values()];
      pending.clear();
      for (const cb of batch) cb(now);
    },
    pending: () => pending.size,
  };
}

let clock!: Clock;
let canvasContext: { drawImage: ReturnType<typeof vi.fn> };

beforeEach(() => {
  clock = makeClock();
  canvasContext = { drawImage: vi.fn() };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(((type: string) => {
    if (type === "2d") return canvasContext as unknown as CanvasRenderingContext2D;
    return null;
  }) as never);
  vi.spyOn(performance, "now").mockImplementation(() => clock.now);
  vi.stubGlobal("requestAnimationFrame", clock.raf);
  vi.stubGlobal("cancelAnimationFrame", clock.cancel);
  h.calls.length = 0;
  h.webglOK.value = true;
  for (const fn of [
    h.init,
    h.attachBrowse,
    h.setTopics,
    h.refreshWindow,
    h.primeCamera,
    h.setReveal,
    h.cancelAnimation,
    h.setPaused,
    h.dispose,
    h.projectTopic,
    h.rotateToTopic,
    h.planetOverview,
  ]) {
    fn.mockClear();
  }
  h.planetOverview.mockResolvedValue({ topics: [], total: 0, visible_capacity: 16 });
});

afterEach(() => {
  document.documentElement.removeAttribute("data-motion");
  // 断言失败时 wrapper 可能来不及 unmount：清掉挂在 body 上的覆盖层，避免污染下一个用例
  document.body.innerHTML = "";
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const RUN: BoardSwitchRunLike = {
  operationId: "op-r29",
  paramVersion: 1,
  turnId: "turn-r29",
  fromTopicId: "topic-a",
  fromBoardId: "board-a",
  toTopicId: "topic-b",
  navVersion: 2,
};

function sourceEl(): HTMLElement {
  const el = document.createElement("div");
  el.className = "im-board-stage";
  el.setAttribute("data-im", "interactive-stage");
  el.id = "old-board";
  // 结构与真实舞台一致：[data-im="interactive-stage"] > HUD + [data-im="board"] 容器
  // （板面指纹要用真实的 [data-im="board"] / [data-im="card"][data-card-id] / 计数文本）。
  el.innerHTML = [
    '<div class="window-bar" id="winbar"><span>窗口栏</span></div>',
    '<div class="im-board-hud" id="hud" tabindex="0" aria-label="板面">',
    '  <h1 class="im-title">旧板</h1>',
    '  <span class="im-count" data-im="board-counts">1 张卡片</span>',
    '  <button id="btn" type="button">操作</button>',
    '  <input id="inp" value="draft" tabindex="1" aria-label="输入" />',
    "</div>",
    '<section class="board-shell" data-im="board">',
    '  <div class="board-viewport" style="overflow:auto">',
    '    <div class="board-surface" id="surface">',
    '      <span class="card" role="button" data-im="card" data-card-id="card-a">卡片</span>',
    "    </div>",
    "  </div>",
    '  <canvas id="preview-canvas" width="800" height="600" style="width:400px;height:300px"></canvas>',
    "</section>",
  ].join("");
  el.getBoundingClientRect = () =>
    ({
      x: 100,
      y: 100,
      left: 100,
      top: 100,
      right: 900,
      bottom: 700,
      width: 800,
      height: 600,
      toJSON: () => ({}),
    }) as DOMRect;
  const viewport = el.querySelector(".board-viewport") as HTMLElement;
  Object.defineProperty(viewport, "scrollTop", { value: 37, writable: true, configurable: true });
  Object.defineProperty(viewport, "scrollLeft", { value: 21, writable: true, configurable: true });
  return el;
}

interface MountExtra {
  targetReady?: (() => boolean | Promise<boolean>) | null;
  targetTitle?: string;
}

async function mountTransition(
  run: BoardSwitchRunLike | null = RUN,
  el: HTMLElement | null = sourceEl(),
  extra: MountExtra = {},
): Promise<VueWrapper> {
  const wrapper = mount(BoardTopicTransition, {
    props: { run, sourceEl: el, targetTitle: "目标话题", ...extra },
    attachTo: document.body,
  });
  await flushPromises();
  await nextTick();
  await flushPromises();
  return wrapper;
}

/** 把真实舞台画成另一块板：真实卡 id / 计数文本 / 可选的当前话题标识。 */
function paintBoard(el: HTMLElement, cardIds: string[], topicId?: string | null): void {
  if (topicId === null) el.removeAttribute("data-topic-id");
  else if (typeof topicId === "string") el.setAttribute("data-topic-id", topicId);
  const surface = (el.querySelector(".board-surface") ?? el) as HTMLElement;
  surface.innerHTML = cardIds
    .map((id) => `<article data-im="card" data-card-id="${id}">${id}</article>`)
    .join("");
  const counts = el.querySelector('[data-im="board-counts"]');
  if (counts) counts.textContent = `${cardIds.length} 张卡片`;
}

function targetClone(wrapper: VueWrapper): HTMLElement | null {
  return wrapper.find(".btt-target-host").element.firstElementChild as HTMLElement | null;
}

function targetScale(wrapper: VueWrapper): { x: number; y: number } | null {
  const style = (wrapper.find(".btt-target").element as HTMLElement).style.transform;
  const match = /scale\(([-\d.]+),\s*([-\d.]+)\)/.exec(style);
  if (!match) return null;
  return { x: Number(match[1]), y: Number(match[2]) };
}

async function advance(ms: number, step = 16): Promise<void> {
  const target = clock.now + ms;
  while (clock.now < target) {
    clock.step(Math.min(step, target - clock.now));
    await nextTick();
  }
  await flushPromises();
}

describe("BoardTopicTransition 旧板静态副本", () => {
  it("cloneNode 后去掉交互/id/tabindex/aria，禁用表单与画布事件", async () => {
    const wrapper = await mountTransition();
    const clone = wrapper.find(".btt-clone-host > *").element as HTMLElement;
    expect(clone).toBeTruthy();
    expect(clone.id).toBe("");
    expect(clone.querySelectorAll("[id]")).toHaveLength(0);
    expect(clone.querySelectorAll("[tabindex]")).toHaveLength(0);
    expect(clone.querySelectorAll("[aria-label]")).toHaveLength(0);
    expect(clone.querySelectorAll("[role]")).toHaveLength(0);
    expect(clone.getAttribute("aria-hidden")).toBe("true");
    expect(clone.style.pointerEvents).toBe("none");
    const input = clone.querySelector("input") as HTMLInputElement;
    expect(input.disabled).toBe(true);
    expect(input.getAttribute("tabindex")).toBeNull();
    const button = clone.querySelector("button") as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(wrapper.find(".btt").attributes("aria-hidden")).toBe("true");
    expect(wrapper.find(".btt").attributes("role")).toBe("presentation");
    wrapper.unmount();
  });

  it("真实画布按原像素比/尺寸换成静态快照，滚动位置与输入值一并保留", async () => {
    const el = sourceEl();
    const wrapper = await mountTransition(RUN, el);
    const clone = wrapper.find(".btt-clone-host > *").element as HTMLElement;
    const canvas = clone.querySelector("canvas") as HTMLCanvasElement;
    expect(canvas.width).toBe(800);
    expect(canvas.height).toBe(600);
    expect(canvas.style.width).toBe("400px");
    expect(canvas.style.height).toBe("300px");
    expect(canvasContext.drawImage).toHaveBeenCalled();
    const viewport = clone.querySelector(".board-viewport") as HTMLElement;
    expect(viewport.scrollTop).toBe(37);
    expect(viewport.scrollLeft).toBe(21);
    const input = clone.querySelector("input") as HTMLInputElement;
    expect(input.value).toBe("draft");
    wrapper.unmount();
  });

  it("输入区/操作行/板侧栏先淡出，窗口栏不参与早退", async () => {
    const wrapper = await mountTransition();
    const clone = wrapper.find(".btt-clone-host > *").element as HTMLElement;
    expect((clone.querySelector(".im-board-hud") as HTMLElement).classList.contains("btt-soft")).toBe(true);
    const winbar = clone.querySelector(".window-bar") as HTMLElement;
    expect(winbar.classList.contains("btt-soft")).toBe(false);
    wrapper.unmount();
  });

  it("转场期间隐藏真实旧板（副本负责被看见），完成与卸载都恢复原样", async () => {
    const el = sourceEl();
    el.querySelector(".window-bar")?.remove(); // 不含窗口栏时才允许隐藏整块旧板
    const wrapper = await mountTransition(RUN, el);
    expect(el.style.visibility).toBe("hidden");
    await advance(2600);
    expect(el.style.visibility).toBe("");
    wrapper.unmount();
  });

  it("run 为空时不挂载覆盖层、不初始化第二个场景", async () => {
    const wrapper = await mountTransition(null);
    expect(wrapper.find(".btt").exists()).toBe(false);
    expect(h.init).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});

describe("BoardTopicTransition 端口编排", () => {
  it("调用顺序：init → 挂浏览窗口 → 先源点后目标点 → 转向 → 完成清理", async () => {
    const wrapper = await mountTransition();
    const firstIndexOf = (label: string): number => h.calls.indexOf(label);
    expect(firstIndexOf("init")).toBeGreaterThanOrEqual(0);
    expect(firstIndexOf("attachBrowse")).toBeGreaterThan(firstIndexOf("init"));
    expect(firstIndexOf("project:topic-a")).toBeGreaterThan(firstIndexOf("attachBrowse"));
    expect(firstIndexOf("project:topic-b")).toBeGreaterThan(firstIndexOf("project:topic-a"));
    expect(h.projectTopic.mock.calls.slice(0, 2).map((call) => call[0])).toEqual(["topic-a", "topic-b"]);
    // 压缩段不应提前转向
    expect(h.rotateToTopic).not.toHaveBeenCalled();
    await advance(800);
    expect(h.rotateToTopic).toHaveBeenCalledTimes(1);
    expect(h.rotateToTopic.mock.calls[0][0]).toBe("topic-b");
    expect(h.rotateToTopic.mock.calls[0][1]).toBe(920);
    expect(typeof h.rotateToTopic.mock.calls[0][2]).toBe("function");
    // 透明度由 setReveal 驱动：压缩段应出现 0 与中间值
    const revealValues = h.setReveal.mock.calls.map((call) => call[0]);
    expect(revealValues[0]).toBe(0);
    expect(revealValues.some((v) => v > 0 && v < 1)).toBe(true);
    expect(revealValues.every((v) => v >= 0 && v <= 1)).toBe(true);
    // 相位边界按 16ms 帧步进，展开段可能晚一帧起算：给足余量
    await advance(1800);
    expect(h.cancelAnimation).toHaveBeenCalled();
    expect(h.dispose).toHaveBeenCalledTimes(1);
    const lastIndex = (label: string) => h.calls.lastIndexOf(label);
    expect(lastIndex("cancelAnimation")).toBeGreaterThan(lastIndex("rotate:topic-b"));
    expect(wrapper.emitted("complete")).toHaveLength(1);
    wrapper.unmount();
  });

  it("单次完成：完成后再推进时钟/替换同一次 run 不会第二次 complete", async () => {
    const wrapper = await mountTransition();
    await advance(2600);
    expect(wrapper.emitted("complete")).toHaveLength(1);
    await advance(500);
    await wrapper.setProps({ run: { ...RUN } });
    await flushPromises();
    await advance(500);
    expect(wrapper.emitted("complete")).toHaveLength(1);
    expect(h.init).toHaveBeenCalledTimes(1);
    expect(h.dispose).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("减少动态：即时完成，不转向、不等待三段", async () => {
    // 与星球页/设置页共用同一份偏好：html[data-motion="reduced"] 先说话
    document.documentElement.setAttribute("data-motion", "reduced");
    const wrapper = await mountTransition();
    await flushPromises();
    expect(h.rotateToTopic).not.toHaveBeenCalled();
    expect(wrapper.emitted("complete")).toHaveLength(1);
    expect(h.dispose).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("无 WebGL：同位置短淡入淡出后完成，不调用旋转", async () => {
    h.webglOK.value = false;
    const wrapper = await mountTransition();
    await advance(320);
    expect(wrapper.emitted("complete")).toHaveLength(1);
    expect(h.rotateToTopic).not.toHaveBeenCalled();
    expect(h.projectTopic).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("卸载即取消：不 emit complete，取消 RAF，清理场景", async () => {
    const wrapper = await mountTransition();
    await advance(300);
    wrapper.unmount();
    await flushPromises();
    expect(wrapper.emitted("complete")).toBeUndefined();
    expect(h.cancelAnimation).toHaveBeenCalled();
    expect(h.dispose).toHaveBeenCalledTimes(1);
    expect(clock.pending()).toBe(0);
  });
});

describe("BoardTopicTransition 目标板副本（展开空白修复）", () => {
  /** 真实旧板被隐藏后，克隆根会继承 visibility:hidden；目标副本必须把这次转场写入的值还原。 */
  it("目标副本根节点恢复可见，卡片随副本出现，不把旧板卡片带进目标", async () => {
    const el = sourceEl();
    el.querySelector(".window-bar")?.remove(); // 不含窗口栏时真实旧板才会被隐藏（本次转场的写法）
    paintBoard(el, ["card-a"]);
    const wrapper = await mountTransition(RUN, el, {
      targetReady: async () => {
        paintBoard(el, ["card-b"], "topic-b");
        return true;
      },
    });
    expect(el.style.visibility).toBe("hidden"); // 真实舞台在转场期间确实是隐藏态

    await advance(1900); // 800 + 920 之后进入 expanding；目标副本在下一跳构建
    const clone = targetClone(wrapper);
    expect(clone).toBeTruthy();
    // 根节点不能带着 hideRealSource 写入的 visibility:hidden
    expect(clone!.style.visibility).toBe("");
    expect(window.getComputedStyle(clone!).visibility).not.toBe("hidden");
    expect(clone!.getAttribute("aria-hidden")).toBe("true");
    expect(clone!.style.pointerEvents).toBe("none");
    // 克隆的是真实目标板（topic-b 的 card-b），不是旧板
    expect(clone!.querySelector("[data-card-id='card-b']")).not.toBeNull();
    expect(clone!.querySelector("[data-card-id='card-a']")).toBeNull();
    expect(wrapper.find(".btt-target").attributes("data-btt-target-clone")).toBe("built");
    wrapper.unmount();
  });

  it("展开中间帧：目标副本 scale 在 (最小,1) 之间、卡片节点在 DOM 且目标层已开始显现", async () => {
    const el = sourceEl();
    el.querySelector(".window-bar")?.remove();
    paintBoard(el, ["card-a"]);
    const wrapper = await mountTransition(RUN, el, {
      targetReady: async () => {
        paintBoard(el, ["card-b"], "topic-b");
        return true;
      },
    });
    await advance(2120); // expanding 中段（约 p≈0.5，动画尚未结束）
    const scale = targetScale(wrapper);
    expect(scale).not.toBeNull();
    // 收束点是 24x24、目标舞台是 800x600：x/y 比例接近但不要求逐位相等（非线性展开）
    expect(scale!.x).toBeGreaterThan(0.05);
    expect(scale!.x).toBeLessThan(0.999);
    expect(scale!.y).toBeGreaterThan(0.05);
    expect(scale!.y).toBeLessThan(0.999);
    expect(Math.abs(scale!.x - scale!.y)).toBeLessThan(0.05);
    const target = wrapper.find(".btt-target").element as HTMLElement;
    expect(Number(target.style.opacity)).toBeGreaterThan(0);
    const clone = targetClone(wrapper);
    expect(clone).toBeTruthy();
    expect(clone!.querySelectorAll("[data-im='card']")).toHaveLength(1);
    expect(window.getComputedStyle(clone!).visibility).not.toBe("hidden");
    expect(wrapper.emitted("complete")).toBeUndefined(); // 确实还在动画里
    wrapper.unmount();
  });

  it("两个克隆容器钉在真实舞台矩形上（否则 absolute 宿主 + overflow 会把副本裁成 0×0）", async () => {
    const el = sourceEl();
    el.querySelector(".window-bar")?.remove();
    const wrapper = await mountTransition(RUN, el);
    const crop = wrapper.find(".btt-board-crop").element as HTMLElement;
    expect(crop.style.left).toBe("100px");
    expect(crop.style.top).toBe("100px");
    expect(crop.style.width).toBe("800px");
    expect(crop.style.height).toBe("600px");
    await advance(1900);
    const target = wrapper.find(".btt-target").element as HTMLElement;
    expect(target.style.left).toBe("100px");
    expect(target.style.top).toBe("100px");
    expect(target.style.width).toBe("800px");
    expect(target.style.height).toBe("600px");
    wrapper.unmount();
  });

  it("targetReady 已通过但真实舞台没换成目标板：保留底纹兜底，不把旧板克隆成目标", async () => {
    const el = sourceEl();
    el.querySelector(".window-bar")?.remove();
    paintBoard(el, ["card-a"]);
    const wrapper = await mountTransition(RUN, el, { targetReady: async () => true });
    await advance(2250); // expanding 中段，覆盖层仍在
    const target = wrapper.find(".btt-target");
    expect(target.attributes("data-btt-target-clone")).toBe("degraded");
    expect(target.attributes("data-btt-target-reason")).toBe("target-not-verified");
    expect(wrapper.find(".btt-target-host").element.children).toHaveLength(0);
    expect(wrapper.find(".btt-target-host").html()).not.toContain("card-a");
    await advance(700);
    expect(wrapper.emitted("complete")).toHaveLength(1);
    expect(document.querySelector(".btt-target-host")).toBeNull(); // 结束即移除覆盖层与副本
    wrapper.unmount();
  });

  it("run 清空（取消）时恢复真实舞台 visibility 并移除目标副本", async () => {
    const el = sourceEl();
    el.querySelector(".window-bar")?.remove();
    paintBoard(el, ["card-a"]);
    const wrapper = await mountTransition(RUN, el, {
      targetReady: async () => {
        paintBoard(el, ["card-b"], "topic-b");
        return true;
      },
    });
    expect(el.style.visibility).toBe("hidden");
    await advance(1900);
    expect(document.querySelector(".btt-target-host > *")).not.toBeNull();
    await wrapper.setProps({ run: null });
    await flushPromises();
    await nextTick();
    expect(el.style.visibility).toBe(""); // 原值（空 = 未内联）原样还回
    expect(wrapper.find(".btt").exists()).toBe(false);
    expect(document.querySelector(".btt-target-host")).toBeNull();
    wrapper.unmount();
  });

  it("转场中卸载：真实舞台 visibility 恢复、目标副本 DOM 移除", async () => {
    const el = sourceEl();
    el.querySelector(".window-bar")?.remove();
    paintBoard(el, ["card-a"]);
    const wrapper = await mountTransition(RUN, el, {
      targetReady: async () => {
        paintBoard(el, ["card-b"], "topic-b");
        return true;
      },
    });
    expect(el.style.visibility).toBe("hidden");
    await advance(1900);
    expect(document.querySelector(".btt-target-host > *")).not.toBeNull();
    wrapper.unmount();
    await flushPromises();
    expect(el.style.visibility).toBe("");
    expect(document.querySelector(".btt-target-host")).toBeNull();
    expect(clock.pending()).toBe(0);
  });
});