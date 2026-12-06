/**
 * PDF 01/04（A 组）：编辑面的格式入口改成「按需」——不再常驻一排 Markdown 命令。
 *
 * 规则：
 * - 常态只留正文：没有命令排；格式入口在编辑面有焦点 / 菜单展开时才显形（仍可 Tab 到）；
 * - 只有**非空正文选区**才出现 B / I / 行内代码三个动作（点击保留选区）；
 * - 三个动作在正文里即时可见（strong / em / code），按钮 aria-pressed 同步选中态；
 * - 标题 / 列表 / 引用 / 代码块 / 链接 / 删除线保留在按需格式菜单里，能力一个不少；
 * - 快捷键 Ctrl/Cmd+B / I / E / K 走同一批实现；
 * - 编辑面仍有明确的最小可编辑高度与单一滚动层。
 */
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import TextCardEditor from "../TextCardEditor.vue";
import type { BoardCard } from "../../interactive/types";
import { readEditorText, selectEditor, selectionOffsets, setEditorText } from "./editorHarness";

const STAMP = "2026-12-05T00:00:00.000Z";

function mkCard(patch: Partial<BoardCard> = {}): BoardCard {
  return {
    id: "c_text",
    kind: "text",
    content: "",
    meta: {},
    x: 0,
    y: 0,
    w: 260,
    h: 170,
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

function mountEditor(patch: Partial<BoardCard> = {}, props: Record<string, unknown> = {}): VueWrapper {
  return mount(TextCardEditor, { props: { card: mkCard(patch), ...props }, attachTo: document.body });
}

function editor(vm: VueWrapper): HTMLElement {
  return vm.get('[data-im="card-editor"]').element as HTMLElement;
}

async function select(vm: VueWrapper, start: number, end: number): Promise<void> {
  await selectEditor(editor(vm), start, end);
}

function cssBlock(source: string, selector: string): string {
  const at = source.indexOf(selector);
  expect(at, "源码里找不到 " + selector).toBeGreaterThan(-1);
  return source.slice(at, source.indexOf("}", at) + 1);
}

describe("常态：不摆 Markdown 命令排", () => {
  it("没有选区时不出现选区工具条；格式按钮仍在 DOM（可 Tab 到）", () => {
    const vm = mountEditor({ content: "abcdef" });
    const toolbar = vm.get('[data-im="card-editor-toolbar"]');
    expect(toolbar.attributes("data-has-selection")).toBe("0");
    expect(vm.find('[data-im="card-selection-toolbar"]').exists()).toBe(false);
    expect(vm.find('[data-im="card-sel-fmt-bold"]').exists()).toBe(false);
    // 按需入口与全部能力仍在 DOM 里（不是删掉能力，只是不再常驻排成一排）
    const trigger = vm.get('[data-im="card-editor-format"]');
    expect(trigger.attributes("aria-haspopup")).toBe("menu");
    expect(trigger.attributes("aria-expanded")).toBe("false");
    expect(vm.get('[data-im="card-fmt-more-panel"]').isVisible()).toBe(false);
    for (const action of ["bold", "italic", "code", "strike", "heading2", "list", "quote", "link", "codeblock"]) {
      expect(vm.find('[data-im="card-fmt-' + action + '"]').exists(), action).toBe(true);
    }
    vm.unmount();
  });

  it("空白选区（只有空格）不算非空正文选区：工具条不出现", async () => {
    const vm = mountEditor({ content: "ab   cd" });
    await select(vm, 2, 5);
    expect(vm.find('[data-im="card-selection-toolbar"]').exists()).toBe(false);
    vm.unmount();
  });
});

describe("非空选区：B / I / 行内代码", () => {
  it("出现三个动作，点击保留选区并立刻改正文（strong / aria-pressed 同步）", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await select(vm, 1, 3);
    const bar = vm.get('[data-im="card-selection-toolbar"]');
    expect(bar.find('[data-im="card-sel-fmt-bold"]').exists()).toBe(true);
    expect(bar.find('[data-im="card-sel-fmt-italic"]').exists()).toBe(true);
    expect(bar.find('[data-im="card-sel-fmt-code"]').exists()).toBe(true);
    for (const hook of ["bold", "italic", "code"]) {
      expect(bar.get('[data-im="card-sel-fmt-' + hook + '"]').attributes("aria-label")).toBeTruthy();
    }

    const bold = bar.get('[data-im="card-sel-fmt-bold"]');
    await bold.trigger("pointerdown");
    await bold.trigger("click");

    const events = vm.emitted("change");
    expect(events, "必须 emit change").toBeTruthy();
    expect(String((events![events!.length - 1][0] as { docText: string }).docText)).toBe("a**bc**def\n");
    // 正文里是 strong，不是字面 **
    expect(el.querySelector("strong")?.textContent).toBe("bc");
    expect(el.textContent).not.toContain("**");
    expect(readEditorText(el)).toBe("a**bc**def\n");
    // 选区就是刚加粗的那几个字：用户不用重新选
    expect(selectionOffsets(el)).toEqual({ start: 3, end: 5 });
    expect(vm.get('[data-im="card-sel-fmt-bold"]').attributes("aria-pressed")).toBe("true");
    expect(vm.get('[data-im="card-sel-fmt-italic"]').attributes("aria-pressed")).toBe("false");
    expect(vm.get('[data-im="card-sel-fmt-code"]').attributes("aria-pressed")).toBe("false");
    vm.unmount();
  });

  it("斜体与行内代码同样即时可见；按钮选中态跟着当前选区走", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await select(vm, 1, 3);
    await vm.get('[data-im="card-sel-fmt-italic"]').trigger("click");
    expect(el.querySelector("em")?.textContent).toBe("bc");
    expect(readEditorText(el)).toBe("a*bc*def\n");
    expect(vm.get('[data-im="card-sel-fmt-italic"]').attributes("aria-pressed")).toBe("true");

    // 选区移到普通文字：选中态跟着消失
    await select(vm, 5, 6);
    expect(vm.get('[data-im="card-sel-fmt-italic"]').attributes("aria-pressed")).toBe("false");

    await select(vm, 0, 1);
    await vm.get('[data-im="card-sel-fmt-code"]').trigger("click");
    expect(el.querySelector("code")?.textContent).toBe("a");
    expect(vm.get('[data-im="card-sel-fmt-code"]').attributes("aria-pressed")).toBe("true");
    vm.unmount();
  });

  it("切到没有选区的状态：工具条收起", async () => {
    const vm = mountEditor({ content: "abcdef" });
    await select(vm, 1, 3);
    expect(vm.find('[data-im="card-selection-toolbar"]').exists()).toBe(true);
    await select(vm, 2, 2);
    expect(vm.find('[data-im="card-selection-toolbar"]').exists()).toBe(false);
    vm.unmount();
  });
});

describe("按需格式菜单", () => {
  it("展开后标题 / 列表 / 引用 / 代码块 / 链接都在；点列表动作立刻改正文并收起", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const trigger = vm.get('[data-im="card-editor-format"]');
    await trigger.trigger("click");
    const panel = vm.get('[data-im="card-fmt-more-panel"]');
    expect(panel.isVisible()).toBe(true);
    expect(trigger.attributes("aria-expanded")).toBe("true");

    await select(vm, 0, 3);
    await panel.get('[data-im="card-fmt-list"]').trigger("click");
    await nextTick();
    const events = vm.emitted("change");
    expect(String((events![events!.length - 1][0] as { docText: string }).docText)).toContain("- abc");
    expect(vm.get('[data-im="card-fmt-more-panel"]').isVisible()).toBe(false);
    vm.unmount();
  });

  it("插入链接仍走卡片内的网址输入行（不是原生 prompt）", async () => {
    const vm = mountEditor({ content: "QIO 仓库" });
    await select(vm, 0, 6);
    await vm.get('[data-im="card-editor-format"]').trigger("click");
    await vm.get('[data-im="card-fmt-link"]').trigger("click");
    expect(vm.find('[data-im="card-link-row"]').exists()).toBe(true);
    vm.unmount();
  });
});

describe("快捷键：与菜单同一批动作", () => {
  it("Ctrl+B / Ctrl+I / Ctrl+E 直接格式化，且 preventDefault", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await select(vm, 1, 3);
    const evt = new KeyboardEvent("keydown", { key: "b", ctrlKey: true, bubbles: true, cancelable: true });
    el.dispatchEvent(evt);
    await nextTick();
    expect(evt.defaultPrevented).toBe(true);
    expect(readEditorText(el)).toBe("a**bc**def\n");
    expect(el.querySelector("strong")?.textContent).toBe("bc");

    await select(vm, 3, 5);
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "i", ctrlKey: true, bubbles: true, cancelable: true }));
    await nextTick();
    expect(el.querySelector("em")).not.toBeNull();
    expect(readEditorText(el)).toContain("*bc*");

    await select(vm, 4, 6);
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "e", ctrlKey: true, bubbles: true, cancelable: true }));
    await nextTick();
    expect(el.querySelector("code")).not.toBeNull();
    expect(vm.get('[data-im="card-sel-fmt-code"]').attributes("aria-pressed")).toBe("true");
    vm.unmount();
  });

  it("输入法组合输入期间不劫持快捷键", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await select(vm, 1, 3);
    const event = new KeyboardEvent("keydown", { key: "b", ctrlKey: true, bubbles: true, cancelable: true });
    Object.defineProperty(event, "isComposing", { value: true });
    el.dispatchEvent(event);
    await nextTick();
    expect(readEditorText(el)).toBe("abcdef\n");
    expect(el.querySelector("strong")).toBeNull();
    vm.unmount();
  });
});

describe("只读与编辑面高度契约", () => {
  it("只读：格式动作禁用，快捷键不生效", async () => {
    const vm = mountEditor({ content: "abcdef" }, { readonly: true });
    const el = editor(vm);
    expect(el.getAttribute("contenteditable")).toBe("false");
    expect(vm.get('[data-im="card-fmt-bold"]').attributes("disabled")).toBeDefined();
    await select(vm, 1, 3);
    expect(vm.find('[data-im="card-sel-fmt-bold"]').attributes("disabled")).toBeDefined();
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "b", ctrlKey: true, bubbles: true, cancelable: true }));
    await nextTick();
    expect(readEditorText(el)).toBe("abcdef\n");
    vm.unmount();
  });

  it("编辑面有明确的最小可编辑高度（卡片不够高时正文内部滚动）", () => {
    const source = readFileSync(resolve(__dirname, "../TextCardEditor.vue"), "utf8");
    const fillContainer = cssBlock(source, ".text-card-editor.is-fill {");
    const match = /min-height:\s*(\d+)px/.exec(fillContainer);
    expect(match, "fill 容器必须有像素级 min-height").toBeTruthy();
    // 2026-12：新建文字卡压缩到 136px（正文可用约 90px）。fill 的最小高度必须
    // 小于等于这个值，否则卡片正文与编辑器会同时出现滚动条（两层滚动）。
    expect(Number(match![1])).toBeGreaterThanOrEqual(80);
    expect(Number(match![1])).toBeLessThanOrEqual(90);
    const fillEditor = cssBlock(source, ".text-card-editor.is-fill .editor {");
    expect(fillEditor).toContain("flex: 1 1 0%");
    expect(fillEditor).toContain("overflow: auto");
  });

  it("编辑面可编辑、原生行内格式元素有可见样式（不是只改字面文本）", () => {
    const source = readFileSync(resolve(__dirname, "../TextCardEditor.vue"), "utf8");
    expect(source).toContain("contenteditable");
    expect(source).toContain(":deep(strong)");
    expect(source).toContain(":deep(em)");
    expect(source).toContain("font-weight: 700");
    expect(source).toContain("font-style: italic");
    expect(source).toContain(".fmt-sel[aria-pressed=\"true\"]");
  });
});
