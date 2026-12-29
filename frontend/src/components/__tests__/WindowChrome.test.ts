/**
 * 顶部全局栏（无边框窗口的自定义标题条）+ 关闭行为（R9 契约 §11，真机 E2E 后的约定）。
 *
 * 系统页眉被 `decorations: false` 去掉之后，「能拖窗口」「能最小化/最大化/关闭」这两件事
 * 只剩下前端这一处承担。本文件同时守住两条来源线，合并后两边都是有效行为：
 *
 * 页面线（对话页 v2 / 互动页 v2 共用全局栏）：
 * - 浏览器预览里不许画点了没反应的窗口按钮；设置入口是真的可用的（会进设置页）；
 * - 按钮/字标不能长在拖拽区里面；拖拽面始终存在；
 * - 标题条只在共用全局栏的路由（对话 / 互动）加高，离开时恢复，不影响设置/星球等页面
 *   （互动页与挂载点的专项用例见 p1a-shared-global-bar.test.ts）。
 *
 * R9 线（关闭行为由壳执行）：
 * - X 一律交给壳（`window.close()`），前端不自行判断 behavior；
 * - ask 问询：先 ACK，再弹三选确认框；取消不触发任何动作；
 * - 记住选择会写回设置并同步给壳；
 * - 壳侧退出通知只置守卫（不再由前端发 HTTP / 二次判断）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import WindowChrome from "../WindowChrome.vue";
import QTipLayer from "../ui/QTipLayer.vue";
import { hideTip } from "../../composables/useQioTip";
import { useUiStore } from "../../stores/ui";
import { resetQuitGuard } from "../../services/quitGuard";

const mocks = vi.hoisted(() => {
  const unlisten = vi.fn();
  const resizeUnlisten = vi.fn();
  const listeners = new Map<string, (payload?: unknown) => void>();
  const state: { resized: (() => void) | null } = { resized: null };
  const win = {
    minimize: vi.fn(async () => {}),
    toggleMaximize: vi.fn(async () => {}),
    close: vi.fn(async () => {}),
    isMaximized: vi.fn(async () => false),
    onResized: vi.fn(async (cb: () => void) => {
      state.resized = cb;
      return resizeUnlisten;
    }),
  };
  const push = vi.fn(async () => undefined);
  const requestClose = vi.fn(async (action: string) => ({
    action: action === "ask" ? "ask" : action === "tray" ? "hidden" : "quitting",
    hidden: action === "tray",
    quitting: action === "quit",
    detail: "fake",
  }));
  const ack = vi.fn(async () => {});
  const syncBehavior = vi.fn(async () => {});
  const noteQuit = vi.fn();
  const ackQuitPrepare = vi.fn(async () => true);
  const sendQuitReady = vi.fn(async () => true);
  const getQuitStatus = vi.fn(async () => null);
  const continueQuitWait = vi.fn(async () => null);
  const forceQuit = vi.fn(async () => null);
  const listen = vi.fn(async (event: string, cb: (payload?: unknown) => void) => {
    listeners.set(event, cb);
    return unlisten;
  });
  const getUISettings = vi.fn(async () => ({ typewriter_cps: 50, close_behavior: "ask" }));
  const updateCloseBehavior = vi.fn(async (behavior: string) => ({
    ok: true,
    typewriter_cps: 50,
    close_behavior: behavior,
  }));
  return {
    win,
    unlisten,
    resizeUnlisten,
    listeners,
    state,
    push,
    requestClose,
    ack,
    syncBehavior,
    noteQuit,
    ackQuitPrepare,
    sendQuitReady,
    getQuitStatus,
    continueQuitWait,
    forceQuit,
    listen,
    getUISettings,
    updateCloseBehavior,
  };
});

vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => mocks.win }));
vi.mock("../../services/desktop", () => ({
  inTauriShell: () => true,
  listenShellEvent: mocks.listen,
  requestClose: mocks.requestClose,
  ackCloseRequest: mocks.ack,
  syncCloseBehaviorToShell: mocks.syncBehavior,
  noteShellQuit: mocks.noteQuit,
  ackQuitPrepare: mocks.ackQuitPrepare,
  sendQuitReady: mocks.sendQuitReady,
  getQuitStatus: mocks.getQuitStatus,
  continueQuitWait: mocks.continueQuitWait,
  forceQuit: mocks.forceQuit,
  /* 0.3.2 窗口通道：WindowChrome 会上报命中区、监听状态与 caption-hover */
  setHitRegions: vi.fn(async () => true),
  listenWindowState: vi.fn(async () => mocks.unlisten),
  listenCaptionHover: vi.fn(async () => mocks.unlisten),
  listenFrameReady: vi.fn(async () => mocks.unlisten),
  getWindowFrame: vi.fn(async () => null),
}));
vi.mock("../../services/api", () => ({
  api: {
    getUISettings: mocks.getUISettings,
    updateUISettings: vi.fn(async () => ({ ok: true, typewriter_cps: 50 })),
    updateCloseBehavior: mocks.updateCloseBehavior,
  },
}));

vi.mock("../../router", async () => {
  const { ref } = await import("vue");
  const currentRoute = ref<{ name: string }>({ name: "conversation" });
  return {
    default: { currentRoute, push: mocks.push },
    setRouteName: (name: string) => {
      currentRoute.value = { name };
    },
  };
});

import * as routerModule from "../../router";

function setRouteName(name: string) {
  (routerModule as unknown as { setRouteName: (name: string) => void }).setRouteName(name);
}

function setShell(on: boolean) {
  const g = globalThis as unknown as Record<string, unknown>;
  if (on) g.__TAURI_INTERNALS__ = {};
  else delete g.__TAURI_INTERNALS__;
}

async function mountChrome(behavior: "ask" | "tray" | "quit" = "ask", attach = false) {
  const pinia = createPinia();
  setActivePinia(pinia);
  mocks.getUISettings.mockResolvedValue({ typewriter_cps: 50, close_behavior: behavior });
  const ui = useUiStore();
  ui.loaded = true;
  ui.closeBehavior = behavior;
  const w = mount(WindowChrome, {
    global: { plugins: [pinia] },
    // 用途说明要在真实 DOM 里量位置，需要挂到 document 上
    ...(attach ? { attachTo: document.body } : {}),
  });
  await flushPromises();
  await flushPromises();
  return w;
}

/** 模拟壳发来的关闭问询（ask 档）。 */
async function emitCloseRequested() {
  const cb = mocks.listeners.get("qio://close-requested");
  expect(cb).toBeTypeOf("function");
  cb?.({ forcedBehavior: null });
  await flushPromises();
}

const TITLEBAR_PROPERTY = "--titlebar-height";

/* ---- 源码级守卫：真实三区布局不再靠绝对定位互相让位（PDF 05） ---- */
const CHROME_SOURCE = readFileSync(
  resolve(process.cwd(), "src/components/WindowChrome.vue"),
  "utf8",
);

/** 取第一条命中「选择器 + {」的样式块内容（选择器按字面量匹配；与 p1a 守卫同一套写法）。 */
function cssBlock(selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = CHROME_SOURCE.match(new RegExp(escaped + "\\s*\\{([^}]*)\\}"));
  return match?.[1] ?? "";
}

beforeEach(() => {
  vi.clearAllMocks();
  resetQuitGuard();
  mocks.listeners.clear();
  mocks.state.resized = null;
  mocks.win.isMaximized.mockResolvedValue(false);
  setShell(true);
  setRouteName("conversation");
  document.documentElement.style.removeProperty(TITLEBAR_PROPERTY);
});

afterEach(() => {
  setShell(false);
  document.documentElement.style.removeProperty(TITLEBAR_PROPERTY);
});

describe("顶部全局栏布局", () => {
  it("拖拽面始终存在（窗口没有系统标题栏，只能靠它移动）", async () => {
    const w = await mountChrome();
    expect(w.find("[data-tauri-drag-region]").exists()).toBe(true);
    w.unmount();
  });

  it("对话页左侧是轨道标志 + 当前话题（不再显示 PERSONAL AGENT 单词）", async () => {
    const w = await mountChrome();
    const logo = w.find(".brand-logo");
    expect(logo.exists()).toBe(true);
    expect(logo.attributes("src")).toBeTruthy();
    expect(w.find(".brand-name").exists()).toBe(false);
    // 2026-12-10 用户定稿：品牌只保留轨道标志，单词位显示真实上下文（话题）
    expect(w.find(".brand-caption").exists()).toBe(false);
    expect(w.find('[data-test="chrome-context"]').text()).toBe("默认话题");
    // 没有历史接续位置时不占位
    expect(w.find('[data-test="chrome-continuation"]').exists()).toBe(false);
    w.unmount();
  });

  it("互动页同样显示当前话题；设置在话题后只读展示接续片段（有才显示）", async () => {
    const { useSessionStore } = await import("../../stores/session");

    setRouteName("interactive");
    const i = await mountChrome();
    expect(i.find('[data-test="chrome-context"]').text()).toBe("默认话题");
    // 互动模式不显示历史接续片段（2026-12-10 用户定稿）
    useSessionStore().setPendingContinuation({
      intentId: "intent_1",
      sourceTitle: "早前讨论：滚动判定口径",
    });
    await flushPromises();
    expect(i.find('[data-test="chrome-continuation"]').exists()).toBe(false);
    i.unmount();

    setRouteName("conversation");
    const c = await mountChrome();
    useSessionStore().setPendingContinuation({
      intentId: "intent_1",
      sourceTitle: "早前讨论：滚动判定口径",
    });
    await flushPromises();
    // 只读展示：不是按钮、没有点击处理
    const snippet = c.find('[data-test="chrome-continuation"]');
    expect(snippet.exists()).toBe(true);
    expect(snippet.element.tagName).toBe("SPAN");
    expect(snippet.text()).toContain("续接 · 早前讨论：滚动判定口径");
    c.unmount();
  });

  it("右侧固定顺序：设置入口 → 窗口控制（最右）", async () => {
    const w = await mountChrome();
    expect(w.find('button[aria-label="设置"]').exists()).toBe(true);
    // 设置按钮与窗口控制容器都在，窗口控制在最右
    expect(w.find(".window-controls").exists()).toBe(true);
    w.unmount();
  });

  it("设置按钮打开现有完整设置页", async () => {
    const w = await mountChrome();
    await w.find('button[aria-label="设置"]').trigger("click");
    expect(mocks.push).toHaveBeenCalledWith({ name: "settings" });
    w.unmount();
  });

  it("互动页：模式切换在全局栏左侧、搜索挂载点之前；对话/设置页不渲染", async () => {
  setRouteName("interactive");
  const w = await mountChrome();
  const sw = w.find(".chrome-mode-switch");
  expect(sw.exists()).toBe(true);
  expect(sw.attributes("id")).toBe("composer-mode-switch");
  const html = w.html();
  expect(html.indexOf('class="brand"')).toBeLessThan(html.indexOf("chrome-mode-switch"));
  expect(html.indexOf("chrome-mode-switch")).toBeLessThan(html.indexOf("qio-interactive-chrome-extra"));
  w.unmount();

  setRouteName("conversation");
  const c = await mountChrome();
  expect(c.find(".chrome-mode-switch").exists()).toBe(false);
  c.unmount();

  setRouteName("settings");
  const s = await mountChrome();
  expect(s.find(".chrome-mode-switch").exists()).toBe(false);
  s.unmount();
});

it("设置页也使用同一条全局栏：不显示设置入口，但标志 / 权限 / 窗口按钮与中部搜索挂载点都在", async () => {
    const w = await mountChrome();
    expect(w.find('button[aria-label="设置"]').exists()).toBe(true);
    setRouteName("settings");
    await flushPromises();
    expect(w.find('button[aria-label="设置"]').exists()).toBe(false);
    // 12：标志与权限状态沿用对话 / 互动模式；窗口按钮仍在最右。
    expect(w.find(".brand-logo").exists()).toBe(true);
    // 设置页的上下文位只显示「设置」，不再显示话题
    expect(w.find('[data-test="chrome-context"]').text()).toBe("设置");
    expect(w.find(".chrome-mode").exists()).toBe(true);
    expect(w.find(".window-controls").exists()).toBe(true);
    expect(w.find("#qio-settings-chrome-search").exists()).toBe(true);
    w.unmount();
  });

  it("浏览器预览（没有 Tauri 壳）不画窗口按钮：画了也点不动", async () => {
    setShell(false);
    const w = await mountChrome();
    expect(w.find(".window-controls").exists()).toBe(false);
    expect(w.findAll(".wc-btn")).toHaveLength(0);
    // 设置入口不依赖 Tauri，浏览器里是真实可用的
    expect(w.find('button[aria-label="设置"]').exists()).toBe(true);
    w.unmount();
  });

  it("按钮与字标都不在拖拽区内部：点它们不会被拖拽逻辑吃掉", async () => {
    const w = await mountChrome();
    expect(w.find(".window-controls").element.closest("[data-tauri-drag-region]")).toBeNull();
    expect(w.find('button[aria-label="设置"]').element.closest("[data-tauri-drag-region]")).toBeNull();
    expect(w.find(".brand").element.closest("[data-tauri-drag-region]")).toBeNull();
    w.unmount();
  });
});

describe("PDF 05：品牌 / 中区 / 右侧动作的真三分区布局", () => {
  it("全局栏是 grid：左 auto（品牌 + 互动模式入口）· 中 minmax(0,1fr)（搜索/保存挂载点）· 右 auto（问题/权限/设置）；不再绝对定位互相压", () => {
    const bar = cssBlock(".window-chrome.conversation-bar");
    expect(bar, ".window-chrome.conversation-bar 样式块").toBeTruthy();
    expect(bar).toContain("display: grid");
    expect(bar).toMatch(/grid-template-columns:\s*auto minmax\(0, 1fr\) auto/);

    // 左区：品牌与互动页模式入口是一个真实 flex 组；整组不吃点击，空白仍归拖动面
    const left = cssBlock(".chrome-left");
    expect(left, ".chrome-left 样式块").toBeTruthy();
    expect(left).toContain("display: flex");
    expect(left).toMatch(/pointer-events:\s*none/);

    // 中区：挂载点占第 2 列、自身不吃点击（只有真实控件接收），可被压缩到 0 以下
    const extra = cssBlock(".chrome-extra");
    expect(extra).toMatch(/grid-column:\s*2/);
    expect(extra).toMatch(/min-width:\s*0/);
    expect(extra).toMatch(/pointer-events:\s*none/);

    // 右区：真实 flex 行（问题入口 / 权限文字 / 设置 / 窗口按钮）
    const actions = cssBlock(".conversation-bar .chrome-actions");
    expect(actions, ".conversation-bar .chrome-actions 样式块").toBeTruthy();
    expect(actions).toMatch(/grid-column:\s*3/);
    expect(actions).toMatch(/justify-self:\s*end/);

    // PR #12 的绝对 left:207px / 64px 与媒体查询是临时基线：已不存在
    expect(CHROME_SOURCE).not.toContain("left: 207px");
    expect(CHROME_SOURCE).not.toContain("left: 64px");
  });

  it("互动页模式入口在左区：品牌右侧、搜索左侧，位置由 flex 决定而不是绝对 left", () => {
    const mode = cssBlock(".conversation-bar .chrome-mode-switch");
    expect(mode, ".conversation-bar .chrome-mode-switch 样式块").toBeTruthy();
    expect(mode).toMatch(/position:\s*static/);
    // 可点：整组 pointer-events:none 里只有它重新打开命中
    expect(mode).toMatch(/pointer-events:\s*auto/);
    expect(CHROME_SOURCE).toContain('class="chrome-left"');
  });

  it("窗口按钮的真实宽度从右区里让出：壳里给三键留出固定宽度，右区动作不被压到窗口按钮下面", () => {
    // 3 × 44px 窗口按钮 + 8px 右缘 + 12px 间隔 = 152px：用容器 padding 真实让位
    const withControls = cssBlock(".window-chrome.conversation-bar.with-window-controls");
    expect(withControls, "带窗口控制的全局栏样式块").toBeTruthy();
    expect(withControls).toMatch(/padding-right:\s*152px/);
    expect(CHROME_SOURCE).toContain("'with-window-controls': inShell");
    // 浏览器预览（无窗口按钮）不白让位
    expect(cssBlock(".window-chrome.conversation-bar")).toMatch(/padding:\s*0 20px 0 18px/);
  });

  it("新可见控件都登记进命中区：模式按钮 / 窄态搜索按钮 / 搜索输入 / 保存失败重试 / 权限文字", () => {
    const holes = CHROME_SOURCE.slice(
      CHROME_SOURCE.indexOf("const nodes = root.querySelectorAll"),
    );
    expect(holes).toContain(".chrome-mode-switch .mode-btn");
    expect(holes).toContain("#qio-interactive-chrome-extra .iw-search-field");
    expect(holes).toContain("#qio-interactive-chrome-extra .iw-search-toggle");
    expect(holes).toContain("#qio-interactive-chrome-extra .iw-save-retry");
    expect(holes).toContain(".chrome-mode");
    // 权限文字是按钮：父级 .chrome-actions 关了命中，它必须自己打开，否则点不到
    expect(cssBlock(".chrome-mode")).toMatch(/pointer-events:\s*auto/);
  });

  it("DOM：品牌 + 模式入口同属左区，左区在搜索挂载点之前，挂载点仍在拖动面的兄弟层", async () => {
    setRouteName("interactive");
    const w = await mountChrome();
    const left = w.find(".chrome-left");
    expect(left.exists()).toBe(true);
    expect(left.find(".brand").exists()).toBe(true);
    expect(left.find(".chrome-mode-switch").exists()).toBe(true);
    const extra = w.find("#qio-interactive-chrome-extra");
    expect(extra.exists()).toBe(true);
    expect(
      left.element.compareDocumentPosition(extra.element) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // 挂载点仍是拖动面的兄弟（命中区按真实矩形上报，不能藏进拖动面里）
    expect(extra.element.closest("[data-tauri-drag-region]")).toBeNull();
    w.unmount();
  });
});

describe("窗口控制语义", () => {
  it("壳里渲染三个窗口按钮，且带可访问标签", async () => {
    const w = await mountChrome();
    const labels = w.findAll(".window-controls button").map((b) => b.attributes("aria-label"));
    expect(labels).toEqual(["最小化", "最大化", "关闭"]);
    w.unmount();
  });

  it("最小化用途说明只说「最小化到任务栏」；按钮名称与键盘聚焦说明保持不变", async () => {
    const w = await mountChrome("ask", true);
    const layer = mount(QTipLayer, { attachTo: document.body });
    const button = w.find('button[aria-label="最小化"]').element as HTMLButtonElement;
    // 准确的按钮名称（读屏拿到的名字）不因缩短提示而改变
    expect(button.getAttribute("aria-label")).toBe("最小化");
    expect(button.tagName).toBe("BUTTON");
    expect(button.getAttribute("type")).toBe("button");

    vi.useFakeTimers();
    try {
      // 鼠标悬停：500ms 后出现，文案只保留最短的必要信息
      button.dispatchEvent(new Event("pointerenter"));
      vi.advanceTimersByTime(600);
      await nextTick();
      await nextTick();
      expect(document.querySelector('[role="tooltip"]')?.textContent?.trim()).toBe("最小化到任务栏");

      // 键盘聚焦：立即可见（键盘用户不用等 500ms）
      hideTip();
      await nextTick();
      await nextTick();
      expect(document.querySelector('[role="tooltip"]')).toBeNull();

      // 2026-12-09 起焦点说明只对**键盘聚焦**（:focus-visible）立即显示：
      // 程序性 focusin（jsdom 里 matches(':focus-visible') 恒为 false）不得自己弹。
      button.dispatchEvent(new Event("focusin"));
      await nextTick();
      await nextTick();
      expect(document.querySelector('[role="tooltip"]'), "程序性聚焦不应自己弹说明").toBeNull();

      // jsdom 不实现 :focus-visible（matches 恒 false）：显式模拟键盘聚焦后，
      // 「键盘聚焦立即出现」这条仍然成立，覆盖不丢。
      const originalMatches = button.matches.bind(button);
      button.matches = (selector: string) =>
        selector === ":focus-visible" ? true : originalMatches(selector);
      button.dispatchEvent(new Event("focusin"));
      await nextTick();
      await nextTick();
      expect(document.querySelector('[role="tooltip"]')?.textContent?.trim()).toBe("最小化到任务栏");
    } finally {
      vi.useRealTimers();
      hideTip();
      layer.unmount();
      w.unmount();
      document.body.innerHTML = "";
    }
  });

  it("最小化 / 最大化按钮调到壳的窗口接口", async () => {
    const w = await mountChrome();

    await w.find('button[aria-label="最小化"]').trigger("click");
    await flushPromises();
    expect(mocks.win.minimize).toHaveBeenCalledTimes(1);

    await w.find('button[aria-label="最大化"]').trigger("click");
    await flushPromises();
    expect(mocks.win.toggleMaximize).toHaveBeenCalledTimes(1);

    w.unmount();
  });

  it("关闭按钮把请求交给壳（window.close），不在前端自行判断 behavior", async () => {
    // 即使设置是 tray，前端也仍只发关闭请求：行为由壳在 CloseRequested 里执行。
    const w = await mountChrome("tray");
    await w.find('button[aria-label="关闭"]').trigger("click");
    await flushPromises();
    expect(mocks.win.close).toHaveBeenCalledTimes(1);
    expect(mocks.requestClose).not.toHaveBeenCalled();
    expect(w.find('[role="dialog"]').exists()).toBe(false);
    w.unmount();
  });

  it("已经是最大化：按钮说的是「向下还原」", async () => {
    mocks.win.isMaximized.mockResolvedValue(true);
    const w = await mountChrome();
    expect(w.find('button[aria-label="向下还原"]').exists()).toBe(true);
    w.unmount();
  });

  it("系统改了最大化状态（拖边缩放 / Win+方向键）：按钮跟着变", async () => {
    const w = await mountChrome();
    expect(w.find('button[aria-label="最大化"]').exists()).toBe(true);

    mocks.win.isMaximized.mockResolvedValue(true);
    mocks.state.resized?.();
    await flushPromises();

    expect(w.find('button[aria-label="向下还原"]').exists()).toBe(true);
    w.unmount();
  });

  it("卸载时取消订阅（窗口缩放 + 壳事件），不留悬挂监听", async () => {
    const w = await mountChrome();
    w.unmount();
    expect(mocks.resizeUnlisten).toHaveBeenCalled();
    expect(mocks.unlisten).toHaveBeenCalled();
  });
});

describe("WindowChrome ask 确认框（壳侧判定，前端只做 UI）", () => {
  it("收到壳的问询：先 ACK，再弹出三选确认框", async () => {
    const w = await mountChrome("ask");
    await emitCloseRequested();

    expect(mocks.ack).toHaveBeenCalledTimes(1);
    const dialog = w.find('[role="dialog"]');
    expect(dialog.exists()).toBe(true);
    expect(dialog.findAll("button").map((b) => b.text())).toEqual([
      "最小化到托盘",
      "退出 QIO",
      "取消",
    ]);

    // 取消：只关框，不触发隐藏/退出
    await dialog.findAll("button")[2].trigger("click");
    await flushPromises();
    expect(w.find('[role="dialog"]').exists()).toBe(false);
    expect(mocks.win.close).not.toHaveBeenCalled();
    w.unmount();
  });

  it("选「最小化到托盘」：调壳 request_close(tray)，前端不发后端 HTTP", async () => {
    const w = await mountChrome("ask");
    await emitCloseRequested();
    await w.find('[role="dialog"] button.primary').trigger("click");
    await flushPromises();
    expect(mocks.requestClose).toHaveBeenCalledWith("tray");
    w.unmount();
  });

  it("选「退出 QIO」：先完成保存准备，再调壳 request_close(quit, { prepared: true })", async () => {
    const w = await mountChrome("ask");
    await emitCloseRequested();
    await w.find('[role="dialog"] button.danger').trigger("click");
    await flushPromises();
    expect(mocks.requestClose).toHaveBeenCalledWith("quit", { prepared: true });
    w.unmount();
  });

  it("记住我的选择：写回设置并把新行为同步给壳", async () => {
    const w = await mountChrome("ask");
    await emitCloseRequested();
    await w.find('[role="dialog"] input[type="checkbox"]').setValue(true);
    await w.find('[role="dialog"] button.primary').trigger("click");
    await flushPromises();

    expect(mocks.updateCloseBehavior).toHaveBeenCalledWith("tray");
    expect(mocks.syncBehavior).toHaveBeenCalledWith("tray");
    expect(mocks.requestClose).toHaveBeenCalledWith("tray");
    w.unmount();
  });

  it("壳侧退出通知（旧壳 / 托盘 quit）：只置守卫、断 SSE，稍慢显示退出进度，不再 invoke 业务命令", async () => {
    const w = await mountChrome("ask");
    const cb = mocks.listeners.get("qio://quit-requested");
    expect(cb).toBeTypeOf("function");
    cb?.({ request_id: "old-shell-quit" });
    await flushPromises();
    // 快速退出不闪「正在退出」；稍慢（>250ms）才显示现有提示。
    expect(w.find(".close-busy").exists()).toBe(false);
    await new Promise((resolve) => setTimeout(resolve, 300));
    await nextTick();
    expect(w.find(".close-busy").text()).toContain("正在退出 QIO…");
    expect(mocks.noteQuit).toHaveBeenCalledTimes(1);
    expect(mocks.requestClose).not.toHaveBeenCalled();
    w.unmount();
  });
});

describe("12：设置页搜索框的标题栏命中区", () => {
  it("只把真实输入条上报为可点区域，中区空白仍归拖动面", () => {
    // 命中区选择器必须指向输入条，而不是整个 50px 高的宿主（否则标题条中段拖不动）。
    expect(CHROME_SOURCE).toContain("#qio-settings-chrome-search .set-search__bar");
    // 宿主自身不吃点击；真实输入条重新打开命中
    expect(cssBlock(".chrome-extra")).toMatch(/pointer-events:\s*none/);
    expect(cssBlock(".settings-chrome-search :deep(.set-search__bar)")).toMatch(
      /pointer-events:\s*auto/,
    );
  });

  it("窄窗宽度由真实中区列决定：不再用绝对 left / right 让位，搜索框只在中区里收缩", () => {
    const bar = cssBlock(".window-chrome.conversation-bar");
    expect(bar).toMatch(/minmax\(0, 1fr\)/);
    // 旧的绝对让位（left:210 / left:72 / right:300 等）已移除：中区宽度是网格算出来的
    expect(CHROME_SOURCE).not.toMatch(/left:\s*210px/);
    expect(CHROME_SOURCE).not.toContain("left: 72px");
    expect(cssBlock(".settings-chrome-search :deep(.set-search__bar)")).toMatch(
      /width:\s*min\(320px, 100%\)/,
    );
  });
});

describe("标题条高度在共用全局栏的路由保持一致", () => {
  it("对话 / 互动 / 设置共用 70px，离开到普通页才恢复原值", async () => {
    document.documentElement.style.setProperty(TITLEBAR_PROPERTY, "56px");
    const w = await mountChrome();
    expect(document.documentElement.style.getPropertyValue(TITLEBAR_PROPERTY)).toBe("70px");

    // 12：设置页纳入同一条全局栏，高度不回落，内容区不会被标题条压住。
    setRouteName("settings");
    await flushPromises();
    expect(document.documentElement.style.getPropertyValue(TITLEBAR_PROPERTY)).toBe("70px");

    setRouteName("debug");
    await flushPromises();
    expect(document.documentElement.style.getPropertyValue(TITLEBAR_PROPERTY)).toBe("56px");

    setRouteName("conversation");
    await flushPromises();
    expect(document.documentElement.style.getPropertyValue(TITLEBAR_PROPERTY)).toBe("70px");

    w.unmount();
    expect(document.documentElement.style.getPropertyValue(TITLEBAR_PROPERTY)).toBe("56px");
  });
});
