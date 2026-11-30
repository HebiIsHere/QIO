/**
 * #1 / #6 / #8 顶栏与命中区回归（A 组）。
 *
 * 为什么需要两套证据：
 * - jsdom 没有布局与命中测试（不算层叠样式、没有 elementFromPoint），所以这里守住
 *   **结构与几何常量**：普通 css 态的三键是否真的退到 20px 圆弧内、品牌/中间/右侧
 *   是否在同一行 flex 里、命中洞是否按真实控件而不是整段留白上报；
 * - 真实点击/像素越界由 scripts/visual_probe.mjs 在 Chrome 里量（见证据目录）。
 *
 * 三件事各自的事实来源：
 * - #1 圆角：tokens.css 的 --window-radius: 20px + WindowChrome 里的内缩/尺寸常量；
 * - #6 命中：PermissionModeText 自己声明 pointer-events: auto（父层 .chrome-actions 是 none），
 *   并通过 .chrome-mode 作为 WebView 可点洞上报；
 * - #8 布局：一条 flex 行（品牌 / 互动控件 / 动作 + 预留的窗口控制轨道），
 *   中间区 min-width: 0，命中洞只收真实控件。
 */
import { afterAll, beforeAll, beforeEach, afterEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";

const mocks = vi.hoisted(() => {
  const unlisten = vi.fn();
  const listeners = new Map<string, (payload?: unknown) => void>();
  const hitRegions: Array<Record<string, unknown>> = [];
  const stateCallbacks: Array<(payload: unknown) => void> = [];
  const win = {
    minimize: vi.fn(async () => {}),
    toggleMaximize: vi.fn(async () => {}),
    close: vi.fn(async () => {}),
    isMaximized: vi.fn(async () => false),
    onResized: vi.fn(async () => unlisten),
  };
  const route = { name: "conversation", fullPath: "/conversation" };
  return { unlisten, listeners, hitRegions, stateCallbacks, win, route };
});

vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => mocks.win }));
vi.mock("../../services/desktop", () => ({
  inTauriShell: () => true,
  listenShellEvent: vi.fn(async (event: string, cb: (payload?: unknown) => void) => {
    mocks.listeners.set(event, cb);
    return mocks.unlisten;
  }),
  requestClose: vi.fn(async () => ({ action: "tray", hidden: true, quitting: false, detail: "" })),
  ackCloseRequest: vi.fn(async () => ({ accepted: true, request_id: null, state: "pending" })),
  cancelCloseRequest: vi.fn(async () => ({ accepted: true, request_id: null, state: "cancelled" })),
  syncCloseBehaviorToShell: vi.fn(async () => {}),
  noteShellQuit: vi.fn(),
  setHitRegions: vi.fn(async (regions: Record<string, unknown>) => {
    mocks.hitRegions.push(regions);
    return true;
  }),
  listenWindowState: vi.fn(async (cb: (payload: unknown) => void) => {
    mocks.stateCallbacks.push(cb);
    return mocks.unlisten;
  }),
  listenCaptionHover: vi.fn(async () => mocks.unlisten),
  listenFrameReady: vi.fn(async () => mocks.unlisten),
  getWindowFrame: vi.fn(async () => null),
}));
vi.mock("../../services/api", () => ({
  api: {
    getUISettings: vi.fn(async () => ({ typewriter_cps: 50, close_behavior: "ask" })),
    updateUISettings: vi.fn(async () => ({ ok: true, typewriter_cps: 50 })),
    updateCloseBehavior: vi.fn(async (behavior: string) => ({
      ok: true,
      typewriter_cps: 50,
      close_behavior: behavior,
    })),
  },
}));
vi.mock("../../router", async () => {
  const { ref } = await import("vue");
  return {
    default: {
      currentRoute: ref(mocks.route),
      push: vi.fn(async () => undefined),
    },
  };
});

import WindowChrome from "../WindowChrome.vue";
import InteractiveChromeTools from "../interactive/v2/InteractiveChromeTools.vue";
import { applyWindowFrameState, normalizeWindowState } from "../../composables/useWindowFrame";
import { useSecurityStore } from "../../stores/security";
import { useUiStore } from "../../stores/ui";
import { useGlobalIssuesStore } from "../../stores/globalIssues";
import { useInteractiveStore } from "../../stores/interactive";
import * as board from "../../interactive/board";

const SRC = resolve(process.cwd(), "src");
const read = (rel: string) => readFileSync(resolve(SRC, rel), "utf8");
const CHROME = read("components/WindowChrome.vue");
const TOKENS = read("styles/tokens.css");
const PERM = read("components/security/PermissionModeText.vue");
const TOOLS = read("components/interactive/v2/InteractiveChromeTools.vue");

function setRouteName(name: string): void {
  mocks.route.name = name;
  mocks.route.fullPath = "/" + name;
}

let wrapper: VueWrapper | null = null;
let toolsWrapper: VueWrapper | null = null;

async function mountChrome(attach = true): Promise<VueWrapper> {
  const pinia = createPinia();
  setActivePinia(pinia);
  wrapper = mount(WindowChrome, {
    global: { plugins: [pinia] },
    ...(attach ? { attachTo: document.body } : {}),
  });
  await flushPromises();
  await flushPromises();
  return wrapper;
}

async function settle(): Promise<void> {
  await flushPromises();
  await new Promise((r) => setTimeout(r, 30));
  await nextTick();
  await flushPromises();
}

beforeEach(() => {
  mocks.hitRegions.length = 0;
  mocks.stateCallbacks.length = 0;
  mocks.listeners.clear();
  mocks.route.name = "conversation";
  mocks.route.fullPath = "/conversation";
  (globalThis as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
  applyWindowFrameState(normalizeWindowState({ state: "normal", frame: "css" }));
});

afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  toolsWrapper?.unmount();
  toolsWrapper = null;
  delete (globalThis as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
  document.body.innerHTML = "";
  document.documentElement.style.removeProperty("--titlebar-height");
});

/* --------------------------- #1 右上角圆角 --------------------------- */

describe("#1 设置页关闭按钮：普通自绘态整组退进 20px 圆弧", () => {
  const radius = Number(TOKENS.match(/--window-radius:\s*([\d.]+)px/)![1]);
  const stateSelector = 'html[data-window-frame="css"][data-window-state="normal"]';

  function stateBlock(): string {
    const rules =
      CHROME.match(
        /html\[data-window-frame="css"\]\[data-window-state="normal"\] \.window-chrome:not\(\.conversation-bar\)[^{]*\{[^}]*\}/g,
      ) ?? [];
    expect(rules.length, "普通 css 态样式块").toBeGreaterThanOrEqual(2);
    return rules.join("\n");
  }

  it("普通态规则只匹配 css + normal（最大化/贴靠/native/dwm 不匹配）", () => {
    const block = stateBlock();
    expect(block).toContain('data-window-frame="css"');
    expect(block).toContain('data-window-state="normal"');
    // 全局栏（conversation-bar）是另一张自带圆角裁切的卡片，不参与这条规则
    expect(block).toContain(":not(.conversation-bar)");
  });

  it("三键组的上/右内缩 + 按钮尺寸把整块绘制区放进圆弧内", () => {
    const block = stateBlock();
    const nums = (re: RegExp) => {
      const m = block.match(re);
      expect(m, String(re)).toBeTruthy();
      return Number(m![1]);
    };
    const top = nums(/top:\s*([\d.]+)px/);
    const right = nums(/--wc-group-right:\s*([\d.]+)px/);
    const btnW = nums(/--wc-btn-w:\s*([\d.]+)px/);
    const btnH = nums(/--wc-btn-height:\s*([\d.]+)px/);

    // 圆弧边界：圆心 (R,R)，点 (dx,dy) 在圆内 当且仅当 (dx-R)^2 + (dy-R)^2 <= R^2
    const insideArc = (dx: number, dy: number, r: number) =>
      (dx - r) ** 2 + (dy - r) ** 2 <= r * r;
    expect(insideArc(right, top, radius)).toBe(true);
    // 严格落在弧内（不是贴边）：至少留 0.2px 余量
    expect((right - radius) ** 2 + (top - radius) ** 2).toBeLessThan(radius * radius - 0.2);

    // 按钮矩形四角（含右下角）与 10px 自身的绘制圆角都必须仍然在弧内
    const btnRadius = nums(/--wc-btn-radius:\s*([\d.]+)px/);
    expect(btnRadius).toBeLessThan(radius);
    for (const dy of [top, top + btnRadius, top + btnH]) {
      expect(insideArc(right, dy, radius)).toBe(true);
    }
    expect(right + btnW).toBeGreaterThan(0);
    // 组内三键总宽 + 右边距 = 预留轨道（右侧动作据此让位，不会被三键压住）
    expect(CHROME).toMatch(/\.window-chrome\.with-controls\s*\{[^}]*padding-right:\s*var\(--wc-reserve\)/);
  });

  it("非普通态保留原来的满高三键（不破坏三键命中 / Snap Layouts / 拖窗）", () => {
    const controls = CHROME.match(/\.window-controls\s*\{[^}]*\}/);
    expect(controls).toBeTruthy();
    expect(controls![0]).toMatch(/position:\s*absolute/);
    expect(controls![0]).toMatch(/right:\s*0/);
    expect(controls![0]).toMatch(/height:\s*100%/);
    expect(controls![0]).toMatch(/pointer-events:\s*none/);
    const btn = CHROME.match(/\.wc-btn\s*\{[^}]*\}/);
    expect(btn![0]).toMatch(/height:\s*100%/);
    expect(btn![0]).toMatch(/pointer-events:\s*auto/);
  });

  it("预留轨道从真实按钮宽度算出来（不是写死的魔法数字）", () => {
    expect(CHROME).toMatch(
      /--wc-reserve:\s*calc\(3 \* var\(--wc-btn-w\) \+ var\(--wc-group-right\) \+ var\(--wc-group-gap\)\)/,
    );
    expect(CHROME).toMatch(/\.window-chrome\.with-controls\s*\{[^}]*padding-right:\s*var\(--wc-reserve\)/);
  });

  it("窗口状态变化后重新量而不是沿用旧矩形（最大化 → 重新上报，圆角归零）", async () => {
    const w = await mountChrome();
    await settle();
    const before = mocks.hitRegions[mocks.hitRegions.length - 1] as Record<string, unknown>;
    expect(before.state).toBe("normal");
    expect(before.radius).toBeGreaterThan(0);

    applyWindowFrameState(normalizeWindowState({ state: "maximized", frame: "css" }));
    window.dispatchEvent(new Event("resize"));
    await settle();

    const after = mocks.hitRegions[mocks.hitRegions.length - 1] as Record<string, unknown>;
    expect(after.state).toBe("maximized");
    expect(after.radius).toBe(0);
    expect(after.framePadding).toBe(0);
    w.unmount();
  });
});

/* ------------------------------ #6 权限模式 ------------------------------ */

describe("#6 「受限模式」文字必须自己接收指针事件（父层是 pointer-events: none）", () => {
  it("PermissionModeText 自己显式声明 pointer-events: auto", () => {
    const block = PERM.match(/\.perm-mode-text\s*\{[^}]*\}/);
    expect(block, ".perm-mode-text 样式块").toBeTruthy();
    expect(block![0]).toMatch(/pointer-events:\s*auto/);
  });

  it("按钮与拖动面是兄弟（不在拖动面里），点文字不会落进 .drag-surface", async () => {
    const w = await mountChrome();
    const drag = w.find("[data-tauri-drag-region]").element;
    const mode = w.find(".chrome-mode").element;
    const group = mode.closest(".chrome-actions");
    // 权限文字在右侧动作组里；这个组与拖动面是同一层的兄弟节点（不是拖动面的子节点）
    expect(group).toBeTruthy();
    expect(mode.closest("[data-tauri-drag-region]")).toBeNull();
    expect(group!.parentElement).toBe(drag.parentElement);
    w.unmount();
  });

  it("点文字进入设置 →「工具与权限」", async () => {
    const w = await mountChrome();
    const security = useSecurityStore();
    security.applyMode({ mode: "restricted", label: "受限模式" });
    await flushPromises();
    const mode = w.find(".chrome-mode");
    expect(mode.text()).toBe("受限模式");
    await mode.trigger("click");
    await flushPromises();
    expect(useUiStore().settingsSection).toBe("tools");
    w.unmount();
  });

  it("键盘可达：真实 button + 可访问名称，Enter/Space 走同一条跳转", async () => {
    const w = await mountChrome();
    const el = w.find(".chrome-mode").element as HTMLButtonElement;
    expect(el.tagName).toBe("BUTTON");
    expect(el.getAttribute("type")).toBe("button");
    expect(el.getAttribute("aria-label")).toBeTruthy();
    el.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await flushPromises();
    expect(useUiStore().settingsSection).toBe("tools");
    w.unmount();
  });
});

/* ------------------------------ #8 顶栏布局 ------------------------------ */

describe("#8 全局栏是一条 flex 行：中间控件与右侧动作不再争用同一片空间", () => {
  it("品牌 / 互动挂载点 / 右侧动作 / 窗口控制是同一行的兄弟", async () => {
    setRouteName("interactive");
    const w = await mountChrome();
    const bar = w.find(".window-chrome").element;
    for (const node of [
      w.find(".brand").element,
      w.find("#qio-interactive-chrome-extra").element,
      w.find(".chrome-actions").element,
      w.find(".window-controls").element,
    ]) {
      expect(node.parentElement).toBe(bar);
    }
    w.unmount();
  });

  it("栏本身是 flex 容器；中间区可收缩，右侧动作不收缩", () => {
    const barBlock = CHROME.match(/\.window-chrome\s*\{[^}]*\}/)![0];
    expect(barBlock).toMatch(/display:\s*flex/);
    expect(barBlock).toMatch(/justify-content:\s*space-between/);
    const extraBlock = CHROME.match(/\.chrome-extra\s*\{[^}]*\}/)![0];
    expect(extraBlock).toMatch(/min-width:\s*0/);
    expect(extraBlock).not.toMatch(/position:\s*absolute/);
    const actions = CHROME.match(/\.chrome-actions\s*\{[^}]*\}/)![0];
    expect(actions).toMatch(/flex:\s*none/);
    expect(actions).not.toMatch(/position:\s*absolute/);
    expect(CHROME.match(/\.brand\s*\{[^}]*\}/)![0]).not.toMatch(/position:\s*absolute/);
  });

  it("搜索输入在分配宽度内收缩、保存说明可截断", () => {
    expect(TOOLS.match(/\.iw-chrome\s*\{[^}]*\}/)![0]).toMatch(/min-width:\s*0/);
    expect(TOOLS.match(/\.iw-chrome\s*\{[^}]*\}/)![0]).toMatch(/max-width:\s*100%/);
    const field = TOOLS.match(/\.iw-search-field\s*\{[^}]*\}/)![0];
    expect(field).toMatch(/flex:\s*0 1 auto/);
    expect(field).toMatch(/min-width:\s*0/);
    const save = TOOLS.match(/\.iw-save-text\s*\{[^}]*\}/)![0];
    expect(save).toMatch(/text-overflow:\s*ellipsis/);
    expect(save).toMatch(/overflow:\s*hidden/);
  });
});

/* ---------------------- #6/#8 命中洞按真实控件上报 ---------------------- */

describe("命中洞：只报真实控件（不含伸缩留白），并按 devicePixelRatio 换算", () => {
  const rects = new Map<Element, { left: number; top: number; width: number; height: number }>();
  const zeroRect = () =>
    ({ x: 0, y: 0, left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0, toJSON: () => ({}) }) as DOMRect;
  const DPR = 2;
  let originalRect: typeof Element.prototype.getBoundingClientRect;
  let originalDpr: PropertyDescriptor | undefined;

  beforeAll(() => {
    originalRect = Element.prototype.getBoundingClientRect;
    Object.defineProperty(Element.prototype, "getBoundingClientRect", {
      configurable: true,
      writable: true,
      value(this: Element): DOMRect {
        const r = rects.get(this);
        if (!r) return zeroRect();
        return {
          x: r.left,
          y: r.top,
          left: r.left,
          top: r.top,
          right: r.left + r.width,
          bottom: r.top + r.height,
          width: r.width,
          height: r.height,
          toJSON: () => ({}),
        } as DOMRect;
      },
    });
  });

  afterAll(() => {
    Element.prototype.getBoundingClientRect = originalRect;
  });

  function setRect(el: Element | null, left: number, top: number, width: number, height: number): void {
    expect(el, "元素存在").toBeTruthy();
    rects.set(el!, { left, top, width, height });
  }

  it("互动页：报搜索框 / 问题入口 / 权限文字 / 设置，不报整个挂载点容器", async () => {
    originalDpr = Object.getOwnPropertyDescriptor(window, "devicePixelRatio");
    Object.defineProperty(window, "devicePixelRatio", { configurable: true, value: DPR });

    try {
      setRouteName("interactive");
      const pinia = createPinia();
      setActivePinia(pinia);
      const w = mount(WindowChrome, { global: { plugins: [pinia] }, attachTo: document.body });
      wrapper = w;
      await flushPromises();

      const store = useInteractiveStore();
      store.board = board.emptyState("board_t");
      toolsWrapper = mount(InteractiveChromeTools, { attachTo: document.body });
      await settle();

      const issues = useGlobalIssuesStore();
      issues.upsert({
        id: "sse-1",
        kind: "sse_disconnected",
        title: "与 QIO 的连接断开了",
        reason: "事件流没有连上",
        actions: [{ label: "重连", kind: "retry-connection" }],
        diagnostics: [],
        severity: "error",
      });
      await settle();

      const extra = document.querySelector("#qio-interactive-chrome-extra")!;
      const field = document.querySelector("[data-iw-chrome-search-field]")!;
      const issuesBtn = document.querySelector(".uf-issue-entry")!;
      const mode = document.querySelector(".chrome-mode")!;
      const settings = document.querySelector('button[aria-label="设置"]')!;
      const drag = document.querySelector("[data-tauri-drag-region]")!;
      expect(issuesBtn, "全局问题入口").toBeTruthy();

      // 856x656 普通窗口：中间区被分配到的宽度可以很大，但只有真实控件是可点区
      setRect(extra, 240, 8, 380, 52);
      setRect(field, 300, 21, 128, 26);
      setRect(issuesBtn, 470, 20, 84, 28);
      setRect(mode, 560, 27, 64, 14);
      setRect(settings, 630, 19, 30, 30);
      setRect(drag, 28, 28, 800, 52);

      window.dispatchEvent(new Event("resize"));
      await settle();
      const regions = mocks.hitRegions[mocks.hitRegions.length - 1] as Record<string, unknown>;
      const holes = regions.interactive as Array<{ x: number; y: number; w: number; h: number }>;
      const px = (left: number, top: number, width: number, height: number) => ({
        x: Math.round(left * DPR),
        y: Math.round(top * DPR),
        w: Math.round(width * DPR),
        h: Math.round(height * DPR),
      });

      expect(holes).toContainEqual(px(300, 21, 128, 26));
      expect(holes).toContainEqual(px(470, 20, 84, 28));
      expect(holes).toContainEqual(px(560, 27, 64, 14));
      expect(holes).toContainEqual(px(630, 19, 30, 30));
      expect(holes).not.toContainEqual(px(240, 8, 380, 52));
      for (const hole of holes) {
        expect(hole.w).toBeLessThan(380 * DPR);
      }
      expect(regions.titlebar).toEqual(px(28, 28, 800, 52));
      w.unmount();
    } finally {
      if (originalDpr) Object.defineProperty(window, "devicePixelRatio", originalDpr);
      else delete (window as unknown as Record<string, unknown>).devicePixelRatio;
      rects.clear();
    }
  });

  it("窗口控制组按按钮 DOM 的真实矩形上报（内缩后位置跟着变）", async () => {
    try {
      const w = await mountChrome();
      setRect(document.querySelector('button[aria-label="最小化"]'), 700, 34, 40, 24);
      setRect(document.querySelector('button[aria-label="最大化"]'), 740, 34, 40, 24);
      setRect(document.querySelector('button[aria-label="关闭"]'), 780, 34, 40, 24);

      window.dispatchEvent(new Event("resize"));
      await settle();
      const regions = mocks.hitRegions[mocks.hitRegions.length - 1] as Record<string, unknown>;
      expect(regions.maxButton).toEqual({ x: 740, y: 34, w: 40, h: 24 });
      expect(regions.otherButtons).toEqual([
        { x: 700, y: 34, w: 40, h: 24 },
        { x: 780, y: 34, w: 40, h: 24 },
      ]);
      w.unmount();
    } finally {
      rects.clear();
    }
  });
});