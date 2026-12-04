/**
 * Phase 1-B 顶栏搜索 / 保存状态控件（子智能体 p1-layout 负责）。
 *
 * FU4 交互更新：搜索不再是「按钮 + 弹窗」，而是直接渲染在
 * #qio-interactive-chrome-extra 里的**内联输入框**；聚焦即进入输入并加宽，
 * 除 input 自身 placeholder 外没有任何标题 / label / 说明 / 关闭按钮文字。
 * 结果列表是锚定在输入框下方的小浮层（Teleport 到 body + fixed，避免被全局栏裁切），
 * 点结果仍 dispatch locate-card 定位到卡片。这里只用真实 store 板面与真实搜索纯函数。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import InteractiveChromeTools from "../v2/InteractiveChromeTools.vue";
import { saveStatusView } from "../v2/saveStatus";
import { CHROME_SEARCH_COMPACT_BELOW, chromeSearchLayout } from "../v2/chromePlacement";
import { useInteractiveStore } from "../../../stores/interactive";
import * as board from "../../../interactive/board";

const TARGET_ID = "qio-interactive-chrome-extra";

let store: ReturnType<typeof useInteractiveStore>;
let target: HTMLDivElement | null = null;
let wrapper: VueWrapper | null = null;

beforeEach(() => {
  setActivePinia(createPinia());
  store = useInteractiveStore();
  store.board = board.emptyState("board_t");
  document.querySelectorAll("#" + TARGET_ID).forEach((node) => node.remove());
  target = document.createElement("div");
  target.id = TARGET_ID;
  document.body.appendChild(target);
});

afterEach(() => {
  wrapper?.unmount();
  wrapper = null;
  target?.remove();
  target = null;
});

async function settle(): Promise<void> {
  await nextTick();
  await nextTick();
}

async function mountTools(): Promise<VueWrapper> {
  wrapper = mount(InteractiveChromeTools, { attachTo: document.body });
  await settle();
  return wrapper;
}

function pick<T extends Element>(selector: string): T | null {
  return document.querySelector<T>(selector);
}

function pickOrFail<T extends Element>(selector: string): T {
  const node = pick<T>(selector);
  if (!node) throw new Error("找不到元素：" + selector);
  return node;
}

function saveText(): string {
  return pickOrFail('[data-iw-chrome-save]').textContent ?? "";
}

async function typeQuery(text: string): Promise<void> {
  const input = pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]");
  input.value = text;
  input.dispatchEvent(new Event("input"));
  await nextTick();
}

/** 聚焦内联搜索框（点击与聚焦是同一条入口：聚焦即进入输入状态并加宽）。 */
async function focusSearch(): Promise<HTMLInputElement> {
  const input = pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]");
  input.focus();
  input.dispatchEvent(new Event("focus"));
  await settle();
  return input;
}

describe("保存状态文案（纯函数）", () => {
  it("按真实状态说话：未保存 / 保存中 / 已保存 / 有改动", () => {
    expect(saveStatusView({ status: "idle", dirty: false, error: null })).toEqual({
      text: "尚未保存过",
      tone: "ok",
      detail: "",
    });
    expect(saveStatusView({ status: "saving", dirty: true, error: null }).text).toBe("正在保存…");
    expect(saveStatusView({ status: "saving", dirty: true, error: null }).tone).toBe("busy");
    expect(saveStatusView({ status: "saved", dirty: false, error: null }).text).toBe("已保存");
    expect(saveStatusView({ status: "saved", dirty: true, error: null }).text).toBe("有改动尚未保存");
  });

  it("保存失败：一句人话 + 可排查的详情，不把接口路径/内部代码铺在脸上", () => {
    const view = saveStatusView({
      status: "error",
      dirty: true,
      error: "/api/interactive/boards/b1/state -> 500: 服务端拒绝了这次请求",
    });
    expect(view.tone).toBe("err");
    expect(view.text.startsWith("保存失败：")).toBe(true);
    expect(view.text).not.toContain("/api/");
    expect(view.detail).not.toContain("/api/");
    expect(view.detail.length).toBeGreaterThan(0);
  });

  it("没有拿到失败原因时如实说，不编造", () => {
    const view = saveStatusView({ status: "error", dirty: true, error: null });
    expect(view.text).toBe("保存失败：没有拿到失败原因");
    expect(view.tone).toBe("err");
  });
});

describe("InteractiveChromeTools：挂载与保存状态", () => {
  it("挂载到 #qio-interactive-chrome-extra", async () => {
    await mountTools();
    const tools = pickOrFail("[data-iw-chrome-tools]");
    expect(target?.contains(tools)).toBe(true);
    expect(pickOrFail("[data-iw-chrome-search-input]").getAttribute("aria-label")).toBe("搜索板面");
    expect(pickOrFail("[data-iw-chrome-save]").getAttribute("role")).toBe("status");
  });

  it("目标挂载点不存在时不渲染，也不报错；挂载点出现后自动接上", async () => {
    target?.remove();
    target = null;
    await mountTools();
    expect(pick("[data-iw-chrome-tools]")).toBeNull();

    // 模拟 A 的 WindowChrome 在互动路由挂载出容器的时机
    target = document.createElement("div");
    target.id = TARGET_ID;
    document.body.appendChild(target);
    await new Promise((resolve) => setTimeout(resolve, 0));
    await settle();
    expect(target.contains(pickOrFail("[data-iw-chrome-tools]"))).toBe(true);
  });

  it("保存状态直接跟随真实 store，不落成假文案", async () => {
    store.saveStatus = "saving";
    await mountTools();
    expect(saveText()).toContain("正在保存");

    store.saveStatus = "saved";
    store.dirty = true;
    await settle();
    expect(saveText()).toContain("有改动尚未保存");

    store.saveStatus = "error";
    store.saveError = "/api/interactive/boards/b1/state -> 500: 服务端拒绝了这次请求";
    await settle();
    expect(saveText()).toContain("保存失败：");
    expect(saveText()).not.toContain("/api/");
  });

  it("保存失败：同一处提供唯一的重试入口（不再另起一条常驻横幅）", async () => {
    store.saveStatus = "error";
    store.saveError = "本机磁盘写满";
    const saveNow = vi.spyOn(store, "saveNow").mockResolvedValue(undefined as never);
    await mountTools();

    const retry = pickOrFail<HTMLButtonElement>("[data-iw-chrome-save-retry]");
    expect(retry.getAttribute("aria-label")).toContain("重试保存");
    retry.click();
    await settle();
    expect(saveNow).toHaveBeenCalledTimes(1);

    // 保存成功/没有失败时不出现重试按钮（避免一个没有对象的常驻动作）
    store.saveStatus = "saved";
    store.saveError = null;
    await settle();
    expect(pick("[data-iw-chrome-save-retry]")).toBeNull();
  });
});

describe("InteractiveChromeTools：板内搜索（内联输入）", () => {
  it("内联输入框直接渲染在挂载点里：无按钮、无弹窗，除 placeholder 外没有额外文字", async () => {
    await mountTools();
    const input = pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]");
    // 直接挂在全局栏挂载点里，不是按钮触发的弹窗
    expect(target?.contains(input)).toBe(true);
    expect(pick("[data-iw-chrome-search]"), "旧搜索按钮应已移除").toBeNull();
    expect(pick("[data-iw-chrome-search-panel]"), "旧弹窗应已移除").toBeNull();
    expect(pick('[role="dialog"]')).toBeNull();
    // input 自身之外没有标题 / label / 说明 / 关闭按钮文字
    const field = pickOrFail<HTMLElement>("[data-iw-chrome-search-field]");
    expect(field.textContent?.trim()).toBe("");
    expect(pickOrFail("[data-iw-chrome-tools]").textContent).not.toContain("板内搜索");
    expect(pickOrFail("[data-iw-chrome-tools]").textContent).not.toContain("搜你自己的板面");
    expect(pickOrFail("[data-iw-chrome-tools]").textContent).not.toContain("收起");
    expect(input.getAttribute("placeholder")).toBeTruthy();
    // aria-label 只落在控件本身
    expect(input.getAttribute("aria-label")).toBe("搜索板面");
  });

  it("点击 / 聚焦即进入输入状态并加宽（不需要点第二次）", async () => {
    await mountTools();
    const field = pickOrFail<HTMLElement>("[data-iw-chrome-search-field]");
    expect(field.getAttribute("data-expanded")).toBe("false");
    const input = await focusSearch();
    expect(field.getAttribute("data-expanded")).toBe("true");
    expect(document.activeElement).toBe(input);

    // 点搜索框任何位置（含放大镜图标区）都直接进入输入
    input.blur();
    await settle();
    field.click();
    await settle();
    expect(document.activeElement).toBe(input);
  });

  it("用真实板面数据搜索：结果列表在输入框下方，点结果 dispatch locate-card", async () => {
    store.board = board.addCard(board.emptyState("board_t"), {
      kind: "text",
      content: "预算表要重做",
      checked: false,
    });
    const cardId = store.board.cards[0].id;
    const seen: string[] = [];
    const onLocate = (event: Event) => {
      const detail = (event as CustomEvent<{ cardId?: string }>).detail;
      if (detail?.cardId) seen.push(detail.cardId);
    };
    window.addEventListener("qio:interactive:locate-card", onLocate);

    try {
      await mountTools();
      await focusSearch();
      await typeQuery("预算");

      const results = pickOrFail<HTMLElement>("[data-iw-chrome-search-results]");
      // 浮层列表（不是弹窗）：无标题、无 role=dialog，Teleport 到 body 用 fixed 定位
      expect(results.parentElement).toBe(document.body);
      expect(results.style.position).toBe("fixed");
      expect(results.getAttribute("role")).not.toBe("dialog");
      expect(results.querySelector("header")).toBeNull();
      expect(results.textContent).not.toContain("板内搜索");
      expect(results.textContent).not.toContain("搜索只查");

      const result = pickOrFail<HTMLElement>("[data-iw-chrome-search-result]");
      expect(result.getAttribute("data-card-id")).toBe(cardId);
      expect(result.textContent).toContain("预算表要重做");

      result.click();
      await nextTick();
      expect(seen).toEqual([cardId]);
    } finally {
      window.removeEventListener("qio:interactive:locate-card", onLocate);
    }
  });

  it("没有匹配时保留结果层并显示「没有找到卡片」；清空关键词后收起", async () => {
    store.board = board.addCard(board.emptyState("board_t"), { kind: "text", content: "预算表要重做" });
    await mountTools();
    await focusSearch();
    await typeQuery("完全不存在的关键词");
    // #55：无命中不静默消失 —— 结果层保留，并给出明确的空态文案。
    const results = pick("[data-iw-chrome-search-results]");
    expect(results).not.toBeNull();
    expect(pickOrFail("[data-iw-chrome-search-empty]").textContent).toContain("没有找到卡片");
    // 搜索框自身的文字仍只有 query，不加说明文字
    const input = pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]");
    expect(input.value).toBe("完全不存在的关键词");

    // 清空关键词 → 结果层收起
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await settle();
    expect(pick("[data-iw-chrome-search-results]")).toBeNull();
  });

  it("Esc 收起结果、保留输入，且不把 Esc 交给板面", async () => {
    store.board = board.addCard(board.emptyState("board_t"), { kind: "text", content: "预算表要重做" });
    await mountTools();
    await focusSearch();
    await typeQuery("预算");
    expect(pick("[data-iw-chrome-search-results]")).not.toBeNull();

    let leaked = false;
    const onDocKey = () => {
      leaked = true;
    };
    document.addEventListener("keydown", onDocKey);
    try {
      const input = pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]");
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      await settle();
      expect(pick("[data-iw-chrome-search-results]")).toBeNull();
      expect(pickOrFail("[data-iw-chrome-search-field]").getAttribute("data-expanded")).toBe("false");
      expect(input.value).toBe("预算"); // 收起结果不清空输入
      expect(document.activeElement).toBe(input);
      expect(leaked, "Esc 不应冒泡到板面（避免被当成取消选择）").toBe(false);
    } finally {
      document.removeEventListener("keydown", onDocKey);
    }
  });

  it("键盘可达：ArrowDown 从输入框进入结果列表，Esc 再收起并回到输入框", async () => {
    store.board = board.addCard(board.emptyState("board_t"), { kind: "text", content: "预算表要重做" });
    await mountTools();
    const input = await focusSearch();
    await typeQuery("预算");

    input.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
    await settle();
    const first = pickOrFail<HTMLElement>("[data-iw-chrome-search-result]");
    expect(document.activeElement).toBe(first);

    first.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await settle();
    expect(pick("[data-iw-chrome-search-results]")).toBeNull();
    expect(document.activeElement).toBe(input);
  });

  it("点击外部收起结果，输入保留", async () => {
    store.board = board.addCard(board.emptyState("board_t"), { kind: "text", content: "预算表要重做" });
    await mountTools();
    await focusSearch();
    await typeQuery("预算");
    expect(pick("[data-iw-chrome-search-results]")).not.toBeNull();

    document.body.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    await settle();
    expect(pick("[data-iw-chrome-search-results]")).toBeNull();
    expect(pickOrFail("[data-iw-chrome-search-field]").getAttribute("data-expanded")).toBe("false");
    expect(pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]").value).toBe("预算");
  });

  it("窄窗 480：结果列表被视口钳制，不横向溢出", async () => {
    store.board = board.addCard(board.emptyState("board_t"), { kind: "text", content: "预算表要重做" });
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 480 });
    Object.defineProperty(window, "innerHeight", { configurable: true, value: 600 });
    await mountTools();
    const field = pickOrFail<HTMLElement>("[data-iw-chrome-search-field]");
    field.getBoundingClientRect = () =>
      ({
        x: 300,
        y: 8,
        left: 300,
        top: 8,
        right: 470,
        bottom: 36,
        width: 170,
        height: 28,
        toJSON: () => ({}),
      }) as DOMRect;

    await focusSearch();
    await typeQuery("预算");
    const results = pickOrFail<HTMLElement>("[data-iw-chrome-search-results]");
    const left = Number.parseFloat(results.style.left);
    const width = Number.parseFloat(results.style.width);
    expect(Number.isFinite(left)).toBe(true);
    expect(Number.isFinite(width)).toBe(true);
    expect(left).toBeGreaterThanOrEqual(8);
    expect(left + width).toBeLessThanOrEqual(480 - 8);
    expect(width).toBeLessThanOrEqual(480 - 16);
  });
});
describe("中区太窄时的紧凑搜索入口（PDF 05 窄窗）", () => {
  /** 让挂载点量到真实中区宽度（jsdom 没有排版，按真实浏览器的 clientWidth 喂）。 */
  function setMiddleWidth(px: number): void {
    Object.defineProperty(target!, "clientWidth", { configurable: true, get: () => px });
    window.dispatchEvent(new Event("resize"));
  }

  it("纯函数：宽度未知时保持完整搜索（不误判紧凑）；真实 0 宽/低于阈值缩成入口", () => {
    // 未知（宿主还没出现 / jsdom 没有排版）：不能凭空出现入口
    expect(chromeSearchLayout(undefined)).toEqual({ compact: false });
    expect(chromeSearchLayout(null)).toEqual({ compact: false });
    expect(chromeSearchLayout(Number.NaN)).toEqual({ compact: false });
    // 真实量到的 0px（被左右两侧挤没了）必须缩成入口，否则控件会溢出压到右侧动作
    expect(chromeSearchLayout(0).compact).toBe(true);
    expect(chromeSearchLayout(CHROME_SEARCH_COMPACT_BELOW - 1).compact).toBe(true);
    expect(chromeSearchLayout(CHROME_SEARCH_COMPACT_BELOW).compact).toBe(false);
    expect(chromeSearchLayout(420).compact).toBe(false);
  });

  it("宽中区：输入框直接可见，没有多余的放大镜入口", async () => {
    await mountTools();
    expect(pickOrFail("[data-iw-chrome-tools]").getAttribute("data-compact")).toBe("false");
    expect(pick("[data-iw-chrome-search-toggle]")).toBeNull();
    const field = pickOrFail<HTMLElement>("[data-iw-chrome-search-field]");
    expect(field.style.display).not.toBe("none");
  });

  it("窄中区：搜索缩成放大镜入口；保存文字收起但状态与失败重试仍可达", async () => {
    store.saveStatus = "error";
    store.saveError = "本机磁盘写满";
    await mountTools();
    setMiddleWidth(120);
    await settle();

    const tools = pickOrFail("[data-iw-chrome-tools]");
    expect(tools.getAttribute("data-compact")).toBe("true");
    // 输入框让位给入口；入口可点、可访问名称完整
    expect(pickOrFail<HTMLElement>("[data-iw-chrome-search-field]").style.display).toBe("none");
    const toggle = pickOrFail<HTMLButtonElement>("[data-iw-chrome-search-toggle]");
    expect(toggle.getAttribute("aria-label")).toBe("搜索板面");
    // 保存状态仍可被读屏拿到（文字收起不等于状态消失），失败重试仍在
    const save = pickOrFail("[data-iw-chrome-save]");
    expect(save.getAttribute("role")).toBe("status");
    expect(save.getAttribute("aria-label")).toContain("保存失败");
    const retry = pickOrFail<HTMLButtonElement>("[data-iw-chrome-save-retry]");
    expect(retry.getAttribute("aria-label")).toContain("重试保存");
  });

  it("点开放大镜：同一份输入与关键词聚焦；Esc 收起并把焦点还给入口", async () => {
    store.board = board.addCard(board.emptyState("board_t"), {
      kind: "text",
      content: "预算表要重做",
    });
    await mountTools();
    setMiddleWidth(120);
    await settle();

    pickOrFail<HTMLButtonElement>("[data-iw-chrome-search-toggle]").click();
    await settle();
    const input = pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]");
    expect(pickOrFail<HTMLElement>("[data-iw-chrome-search-field]").style.display).not.toBe("none");
    expect(document.activeElement).toBe(input);
    // 展开后入口收起，同一时间只有一份搜索可见
    expect(pick("[data-iw-chrome-search-toggle]")).toBeNull();

    await typeQuery("预算");
    expect(pick("[data-iw-chrome-search-results]")).not.toBeNull();
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await settle();
    // 第一层 Esc 只收结果，输入与关键词保留（还能继续改词）
    expect(pick("[data-iw-chrome-search-results]")).toBeNull();
    expect(pickOrFail<HTMLElement>("[data-iw-chrome-search-field]").style.display).not.toBe("none");
    expect(document.activeElement).toBe(input);

    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await settle();
    // 第二层 Esc 收起入口，焦点回放大镜；关键词仍在（下次打开继续用）
    expect(pickOrFail<HTMLElement>("[data-iw-chrome-search-field]").style.display).toBe("none");
    const toggle = pickOrFail<HTMLButtonElement>("[data-iw-chrome-search-toggle]");
    expect(document.activeElement).toBe(toggle);
    expect(pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]").value).toBe("预算");
  });

  it("中文输入法组字中按 Esc 只取消选字：不收起结果、不收起入口", async () => {
    store.board = board.addCard(board.emptyState("board_t"), { kind: "text", content: "预算表要重做" });
    await mountTools();
    setMiddleWidth(120);
    await settle();
    pickOrFail<HTMLButtonElement>("[data-iw-chrome-search-toggle]").click();
    await settle();
    await typeQuery("预算");
    expect(pick("[data-iw-chrome-search-results]")).not.toBeNull();

    const input = pickOrFail<HTMLInputElement>("[data-iw-chrome-search-input]");
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", isComposing: true, bubbles: true }));
    await settle();
    // 组字优先：结果层与入口都保持打开（用户还在选字）
    expect(pick("[data-iw-chrome-search-results]")).not.toBeNull();
    expect(pickOrFail<HTMLElement>("[data-iw-chrome-search-field]").style.display).not.toBe("none");
    expect(document.activeElement).toBe(input);
  });

  it("点外部收起紧凑入口（结果同时收起）；用户点到别的控件时不抢焦点", async () => {
    store.board = board.addCard(board.emptyState("board_t"), { kind: "text", content: "预算表要重做" });
    await mountTools();
    setMiddleWidth(120);
    await settle();
    pickOrFail<HTMLButtonElement>("[data-iw-chrome-search-toggle]").click();
    await settle();
    await typeQuery("预算");

    document.body.dispatchEvent(new Event("pointerdown", { bubbles: true }));
    await settle();
    expect(pick("[data-iw-chrome-search-results]")).toBeNull();
    expect(pickOrFail<HTMLElement>("[data-iw-chrome-search-field]").style.display).toBe("none");
    expect(pick("[data-iw-chrome-search-toggle]")).not.toBeNull();
  });

  it("中区变宽后自动回到完整输入（同一份关键词与结果）", async () => {
    store.board = board.addCard(board.emptyState("board_t"), { kind: "text", content: "预算表要重做" });
    await mountTools();
    setMiddleWidth(120);
    await settle();
    expect(pickOrFail("[data-iw-chrome-tools]").getAttribute("data-compact")).toBe("true");

    setMiddleWidth(420);
    await settle();
    expect(pickOrFail("[data-iw-chrome-tools]").getAttribute("data-compact")).toBe("false");
    expect(pickOrFail<HTMLElement>("[data-iw-chrome-search-field]").style.display).not.toBe("none");
    expect(pick("[data-iw-chrome-search-toggle]")).toBeNull();
  });
});
