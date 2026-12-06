/**
 * 统一文字卡编辑区的行为用例（契约 2026-10-12 §1.3 / §1.6；本轮返修：正文即时可见格式）。
 *
 * 核心立场：**一个持续挂载的编辑面**。编辑面是 contenteditable：
 * - `**粗**` / `*斜*` / `~~删~~` / 行内代码在正文里即时渲染成 strong / em / del / code，
 *   正文字面不出现这些标记字符；块级标记与围栏内的代码逐字保真；
 * - 输入从 DOM 序列化回 markdown 并 emit change，不重建编辑面（原生撤销 / 光标可用）；
 * - 格式动作只作用在真实选区上，空选区不写空标记；工具按钮用 aria-pressed 显示选中态。
 *
 * 标注：
 * - 【组件/DOM】挂载真实 TextCardEditor.vue 与真实 contenteditable；
 * - 【真实选区】用 Selection / Range 驱动（editorHarness 与组件共用同一份序列化实现）。
 */
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { nextTick } from "vue";
import { mount, type VueWrapper } from "@vue/test-utils";
import TextCardEditor from "../TextCardEditor.vue";
import { FENCE, parseDocText, serializeDocText, type TextDoc } from "../../interactive/textCard";
import type { BoardCard } from "../../interactive/types";
import {
  readEditorText,
  selectEditor,
  selectionOffsets,
  setEditorText,
  typeInEditor,
} from "./editorHarness";

const STAMP = "2026-10-12T00:00:00.000Z";
const BACKTICK = String.fromCharCode(96);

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
  return mount(TextCardEditor, {
    props: { card: mkCard(patch), ...props },
    attachTo: document.body,
  });
}

function editor(vm: VueWrapper): HTMLElement {
  return vm.get('[data-im="card-editor"]').element as HTMLElement;
}

function lastChange(vm: VueWrapper): { docText: string; doc: TextDoc } {
  const events = vm.emitted("change");
  expect(events, "必须 emit change").toBeTruthy();
  return events![events!.length - 1][0] as { docText: string; doc: TextDoc };
}

/** 工具栏按钮：pointerdown 一律 preventDefault（不抢焦点），click 执行格式动作。 */
async function toolbar(vm: VueWrapper, action: string): Promise<void> {
  const btn = vm.get('[data-im="card-fmt-' + action + '"]');
  await btn.trigger("pointerdown");
  await btn.trigger("click");
}

/** 选区工具条上的 B / I / 代码。 */
async function selectionToolbar(vm: VueWrapper, hook: "bold" | "italic" | "code"): Promise<void> {
  const btn = vm.get('[data-im="card-sel-fmt-' + hook + '"]');
  await btn.trigger("pointerdown");
  await btn.trigger("click");
}

function pressShortcut(vm: VueWrapper, key: string, composing = false): KeyboardEvent {
  const event = new KeyboardEvent("keydown", { key, ctrlKey: true, bubbles: true, cancelable: true });
  if (composing) Object.defineProperty(event, "isComposing", { value: true });
  editor(vm).dispatchEvent(event);
  return event;
}

describe("TextCardEditor：一个连续编辑区", () => {
  it("只有一个 contenteditable 编辑面，承载 meta.docText；输入即 emit change { docText, doc }", async () => {
    const vm = mountEditor({ meta: { docText: "第一段\n" } });
    expect(vm.findAll('[data-im="card-editor"]')).toHaveLength(1);
    expect(editor(vm).getAttribute("contenteditable")).toBe("true");
    expect(readEditorText(editor(vm))).toBe("第一段\n");

    await setEditorText(editor(vm), "第一段\n\n## 标题\n");
    const payload = lastChange(vm);
    expect(payload.docText).toBe("第一段\n\n## 标题\n");
    expect(payload.doc.blocks.map((b) => b.kind)).toEqual(["paragraph", "heading"]);
    expect(serializeDocText(payload.doc)).toBe(payload.docText);
    vm.unmount();
  });

  it("没有 meta.docText 时用 meta.doc / content 兜底，绝不显示空编辑器把正文藏掉", () => {
    const fromDoc = mountEditor({
      meta: { doc: { schema: "qio.textcard/1", blocks: [{ id: "b1", kind: "paragraph", text: "来自块序列" }] } },
    });
    expect(readEditorText(editor(fromDoc))).toContain("来自块序列");
    fromDoc.unmount();
    const fromContent = mountEditor({ content: "来自 content 的正文" });
    expect(readEditorText(editor(fromContent))).toContain("来自 content 的正文");
    fromContent.unmount();
  });

  it("工具栏齐全：加粗 / 斜体 / 行内代码 / 删除线 / 标题2 / 列表 / 引用 / 链接 / 代码块", () => {
    const vm = mountEditor();
    const toolbarEl = vm.get('[data-im="card-editor-toolbar"]');
    for (const action of ["bold", "italic", "code", "strike", "heading2", "list", "quote", "link", "codeblock"]) {
      expect(toolbarEl.find('[data-im="card-fmt-' + action + '"]').exists(), action).toBe(true);
    }
    vm.unmount();
  });

  it("点 B：正文出现 strong、字面不露 **、docText 含标记、按钮 aria-pressed 选中", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    expect(readEditorText(el)).toBe("abcdef\n");
    await selectEditor(el, 1, 3);
    expect(vm.find('[data-im="card-selection-toolbar"]').exists(), "非空选区才有工具条").toBe(true);

    await selectionToolbar(vm, "bold");
    const strong = el.querySelector("strong");
    expect(strong, "正文里必须出现 strong").not.toBeNull();
    expect(strong!.textContent).toBe("bc");
    expect(el.textContent, "字面不能露 **").not.toContain("**");
    expect(lastChange(vm).docText).toBe("a**bc**def\n");
    expect(readEditorText(el)).toBe("a**bc**def\n");
    // 选区就是刚加粗的那几个字：用户不用重新选
    expect(selectionOffsets(el)).toEqual({ start: 3, end: 5 });
    // 选中态：aria-pressed + 可见样式（同一份状态）
    const bold = vm.get('[data-im="card-sel-fmt-bold"]');
    expect(bold.attributes("aria-pressed")).toBe("true");
    expect(bold.attributes("data-active")).toBe("1");
    expect(vm.get('[data-im="card-sel-fmt-italic"]').attributes("aria-pressed")).toBe("false");
    // 不再弹「格式已应用」占位提示
    expect(vm.find('[data-im="card-fmt-note"]').exists()).toBe(false);

    // 还能接着在加粗文字里输入（编辑面没被重建、光标仍在这个 strong 里）
    await selectEditor(el, 5, 5);
    await typeInEditor(el, "！");
    expect(readEditorText(el)).toBe("a**bc！**def\n");
    expect(el.querySelectorAll("strong")).toHaveLength(1);
    vm.unmount();
  });

  it("点 I：正文出现 em，docText 含 *标记*，按钮 aria-pressed 选中", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await selectEditor(el, 1, 3);
    await selectionToolbar(vm, "italic");
    expect(el.querySelector("em")?.textContent).toBe("bc");
    expect(el.textContent).not.toContain("*");
    expect(lastChange(vm).docText).toBe("a*bc*def\n");
    expect(selectionOffsets(el)).toEqual({ start: 2, end: 4 });
    expect(vm.get('[data-im="card-sel-fmt-italic"]').attributes("aria-pressed")).toBe("true");
    expect(vm.get('[data-im="card-sel-fmt-bold"]').attributes("aria-pressed")).toBe("false");
    vm.unmount();
  });

  it("点行内代码：正文出现 code，反引号字面不露，仍然是一个连续文本", async () => {
    const vm = mountEditor({ content: "https://example.com 打开" });
    const el = editor(vm);
    await selectEditor(el, 0, 19);
    await selectionToolbar(vm, "code");
    expect(el.querySelector("code")?.textContent).toBe("https://example.com");
    expect(el.textContent).not.toContain(BACKTICK);
    const text = lastChange(vm).docText;
    expect(text).toBe(BACKTICK + "https://example.com" + BACKTICK + " 打开\n");
    // 反引号里的内容不会被当成链接块
    expect(parseDocText(text).blocks[0].kind).toBe("paragraph");
    expect(vm.get('[data-im="card-sel-fmt-code"]').attributes("aria-pressed")).toBe("true");
    vm.unmount();
  });

  it("再点一次同一个格式 = 取消（只拆掉选中部分，正文恢复普通文字）", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await selectEditor(el, 1, 3);
    await selectionToolbar(vm, "bold");
    expect(el.querySelector("strong")).not.toBeNull();
    await selectEditor(el, 3, 5);
    await selectionToolbar(vm, "bold");
    expect(el.querySelector("strong"), "取消后不留空 strong").toBeNull();
    expect(lastChange(vm).docText).toBe("abcdef\n");
    expect(vm.get('[data-im="card-sel-fmt-bold"]').attributes("aria-pressed")).toBe("false");
    vm.unmount();
  });

  it("空选区格式化不写坏正文：不插入空标记、不 emit change", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await selectEditor(el, 2, 2);
    pressShortcut(vm, "b");
    await nextTick();
    expect(readEditorText(el)).toBe("abcdef\n");
    expect(el.querySelector("strong")).toBeNull();
    expect(vm.emitted("change"), "空选区不能因为“格式动作”生产一次变更").toBeFalsy();

    await selectEditor(el, 2, 2);
    pressShortcut(vm, "e");
    await nextTick();
    expect(readEditorText(el)).toBe("abcdef\n");
    expect(el.querySelector("code")).toBeNull();
    vm.unmount();
  });

  it("快捷键 Ctrl+B / Ctrl+I / Ctrl+E 与按钮同一批实现，且 preventDefault", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await selectEditor(el, 1, 3);
    const boldEvent = pressShortcut(vm, "b");
    await nextTick();
    expect(boldEvent.defaultPrevented).toBe(true);
    expect(el.querySelector("strong")?.textContent).toBe("bc");
    expect(lastChange(vm).docText).toBe("a**bc**def\n");

    await selectEditor(el, 3, 5);
    pressShortcut(vm, "i");
    await nextTick();
    expect(el.querySelector("em")?.textContent).toBe("bc");

    await selectEditor(el, 4, 6);
    pressShortcut(vm, "e");
    await nextTick();
    expect(el.querySelector("code")).not.toBeNull();
    vm.unmount();
  });

  it("输入法组合输入期间不劫持快捷键 / Esc", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await selectEditor(el, 1, 3);
    el.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
    const composing = pressShortcut(vm, "b", true);
    await nextTick();
    expect(composing.defaultPrevented, "组合输入期间不 preventDefault").toBe(false);
    expect(readEditorText(el)).toBe("abcdef\n");

    // 组合输入中的 Esc 是取消候选，不是结束编辑
    const escape = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    Object.defineProperty(escape, "isComposing", { value: true });
    el.dispatchEvent(escape);
    expect(vm.emitted("escape"), "组合输入期间 Esc 不结束编辑").toBeFalsy();

    el.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));
    await nextTick();
    expect(readEditorText(el)).toBe("abcdef\n");
    vm.unmount();
  });

  it("Esc：先收起选区工具条，再交给父组件结束编辑", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const el = editor(vm);
    await selectEditor(el, 1, 3);
    expect(vm.find('[data-im="card-selection-toolbar"]').exists()).toBe(true);
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await nextTick();
    expect(vm.find('[data-im="card-selection-toolbar"]').exists()).toBe(false);
    expect(vm.emitted("escape"), "第一次 Esc 只关局部层").toBeFalsy();
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await nextTick();
    expect(vm.emitted("escape"), "第二次 Esc 交给卡片结束编辑").toBeTruthy();
    vm.unmount();
  });

  it("Esc 先关格式菜单（菜单收起，不结束编辑）", async () => {
    const vm = mountEditor({ content: "abcdef" });
    await vm.get('[data-im="card-editor-format"]').trigger("click");
    expect(vm.get('[data-im="card-fmt-more-panel"]').isVisible()).toBe(true);
    vm.get('[data-im="text-card-editor"]').element.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
    );
    await nextTick();
    expect(vm.get('[data-im="card-fmt-more-panel"]').isVisible()).toBe(false);
    expect(vm.emitted("escape")).toBeFalsy();
    vm.unmount();
  });

  it("旧代码块 / 链接 / 空行逐字保真，且正文不露行内标记", () => {
    const text =
      "开头 **重点**\n\n" +
      FENCE +
      "py\n  x = **1**\n\n  y = *2*\n" +
      FENCE +
      "\n\n[QIO 仓库](https://github.com/HebiIsHere/QIO)\n\n\n";
    // 用 value 传入“编辑区正在显示的那一份原始文本”（父组件权威），逐字保真的口径就是它
    const vm = mountEditor({ meta: { docText: text } }, { value: text });
    const el = editor(vm);
    expect(readEditorText(el)).toBe(text);
    // 围栏外的行内标记已经渲染成元素；围栏里的 ** / * 是代码正文，逐字保留
    expect(el.querySelectorAll("strong").length).toBeGreaterThan(0);
    expect(el.textContent).not.toContain("**重点**");
    expect(el.textContent).toContain("  x = **1**");
    expect(el.textContent).toContain("  y = *2*");
    // 链接仍然是字面 markdown（可在链接行里原位修改），行数与空行不变
    expect(el.textContent).toContain("[QIO 仓库](https://github.com/HebiIsHere/QIO)");
    expect(readEditorText(el).split("\n").length).toBe(text.split("\n").length);
    vm.unmount();
  });

  it("粘贴只取纯文本：HTML 不进入编辑面", async () => {
    const vm = mountEditor({ content: "正文" });
    const el = editor(vm);
    await selectEditor(el, 2, 2);
    const event = new Event("paste", { bubbles: true, cancelable: true }) as ClipboardEvent;
    Object.defineProperty(event, "clipboardData", {
      value: {
        getData: (type: string) => (type === "text/plain" ? "粘贴的纯文本" : "<b>坏HTML</b>"),
      },
    });
    el.dispatchEvent(event);
    await nextTick();
    expect(event.defaultPrevented).toBe(true);
    expect(readEditorText(el)).toContain("粘贴的纯文本");
    expect(el.querySelector("b")).toBeNull();
    expect(vm.emitted("change")).toBeTruthy();
    vm.unmount();
  });

  it("格式动作不改动选中的代码块正文（逐字保真）", async () => {
    const vm = mountEditor({ meta: { docText: "开头\n\n" + FENCE + "py\n  x = 1\n" + FENCE + "\n" } });
    const el = editor(vm);
    await selectEditor(el, 0, 2);
    await toolbar(vm, "bold");
    const doc = parseDocText(lastChange(vm).docText);
    const code = doc.blocks.find((b) => b.kind === "code")!;
    expect(code.text).toBe("  x = 1\n");
    expect(code.attrs?.language).toBe("py");
    vm.unmount();
  });

  it("插入链接：在卡片里就地输入网址后 [标题](地址) 成为链接块，选区落在标题上", async () => {
    const vm = mountEditor({ content: "QIO 仓库" });
    const el = editor(vm);
    await selectEditor(el, 0, "QIO 仓库".length);
    await toolbar(vm, "link");
    expect(vm.find('[data-im="card-link-row"]').exists(), "必须出现行内网址输入行").toBe(true);
    expect(vm.get('[data-im="card-link-label"]').text()).toContain("插入链接");
    await vm.get('[data-im="card-link-input"]').setValue("https://github.com/HebiIsHere/QIO");
    await vm.get('[data-im="card-link-confirm"]').trigger("click");
    await nextTick();

    const payload = lastChange(vm);
    const doc = parseDocText(payload.docText);
    expect(doc.blocks[0].kind).toBe("link");
    expect(doc.blocks[0].text).toBe("QIO 仓库");
    expect(doc.blocks[0].attrs?.href).toBe("https://github.com/HebiIsHere/QIO");
    expect(selectionOffsets(el)).toEqual({ start: 1, end: 1 + "QIO 仓库".length });
    expect(vm.find('[data-im="card-link-row"]').exists(), "确认后行收起").toBe(false);
    vm.unmount();
  });

  it("插入链接：空地址确认时原地说明原因、不写坏正文；取消也不改正文", async () => {
    const vm = mountEditor({ content: "标题" });
    const el = editor(vm);
    await selectEditor(el, 0, 2);
    await toolbar(vm, "link");
    await vm.get('[data-im="card-link-confirm"]').trigger("click");
    expect(vm.get('[data-im="card-link-error"]').text()).toContain("不能为空");
    expect(readEditorText(el), "确认失败时正文一个字都不改").toBe("标题\n");
    expect(vm.emitted("change"), "不能因为校验失败就 emit change").toBeFalsy();

    await vm.get('[data-im="card-link-cancel"]').trigger("click");
    expect(vm.find('[data-im="card-link-row"]').exists()).toBe(false);
    expect(readEditorText(el)).toBe("标题\n");
    expect(vm.emitted("change")).toBeFalsy();
    vm.unmount();
  });

  it("修改已有链接：光标落在链接里时直接改地址（链接标题不变）", async () => {
    const text = "看这一行\n\n[示例](https://old.example.com)\n";
    const vm = mountEditor({ meta: { docText: text } });
    const el = editor(vm);
    const at = text.indexOf("示例");
    await selectEditor(el, at, at);
    await toolbar(vm, "link");
    expect(vm.get('[data-im="card-link-label"]').text()).toContain("修改链接");
    const input = vm.get('[data-im="card-link-input"]').element as HTMLInputElement;
    expect(input.value, "已有的地址必须带出来，而不是让人重打").toBe("https://old.example.com");
    expect(vm.find('[data-im="card-link-remove"]').exists(), "已有链接可以在原位移除").toBe(true);

    await vm.get('[data-im="card-link-input"]').setValue("https://new.example.com");
    await vm.get('[data-im="card-link-confirm"]').trigger("click");
    await nextTick();
    const payload = lastChange(vm);
    expect(payload.docText).toBe("看这一行\n\n[示例](https://new.example.com)\n");
    const doc = parseDocText(payload.docText);
    expect(doc.blocks.map((b) => b.kind)).toEqual(["paragraph", "link"]);
    expect(doc.blocks[1].attrs?.href).toBe("https://new.example.com");
    vm.unmount();
  });

  it("移除已有链接：只去掉链接包装，文字留在正文里", async () => {
    const text = "看 [示例](https://old.example.com) 这一行\n";
    const vm = mountEditor({ meta: { docText: text } });
    const el = editor(vm);
    const at = text.indexOf("示例");
    await selectEditor(el, at, at);
    await toolbar(vm, "link");
    await vm.get('[data-im="card-link-remove"]').trigger("click");
    await nextTick();
    const payload = lastChange(vm);
    expect(payload.docText).toBe("看 示例 这一行\n");
    expect(parseDocText(payload.docText).blocks[0].kind).toBe("paragraph");
    vm.unmount();
  });

  it("链接地址不合法：行内说清原因，正文不变（不当成可打开的地址写进去）", async () => {
    const vm = mountEditor({ content: "危险链接" });
    const el = editor(vm);
    await selectEditor(el, 0, 4);
    await toolbar(vm, "link");
    await vm.get('[data-im="card-link-input"]').setValue("javascript:alert(1)");
    await vm.get('[data-im="card-link-confirm"]').trigger("click");
    expect(vm.get('[data-im="card-link-error"]').text()).toContain("http");
    expect(readEditorText(el)).toBe("危险链接\n");
    vm.unmount();
  });

  it("链接行键盘：Enter 确认；输入法组合输入期间的回车不算确认；Esc 取消并把焦点还给编辑区", async () => {
    const vm = mountEditor({ content: "键盘" });
    const el = editor(vm);
    await selectEditor(el, 0, 2);
    await toolbar(vm, "link");
    const input = vm.get('[data-im="card-link-input"]');
    await input.setValue("https://example.com");

    // 组合输入（候选字确认）期间的回车不能当成确认
    const composing = new KeyboardEvent("keydown", { key: "Enter", bubbles: true });
    Object.defineProperty(composing, "isComposing", { value: true });
    input.element.dispatchEvent(composing);
    await vm.vm.$nextTick();
    expect(vm.find('[data-im="card-link-row"]').exists(), "组合输入期间回车不确认").toBe(true);
    expect(vm.emitted("change")).toBeFalsy();

    await input.trigger("keydown", { key: "Enter" });
    await nextTick();
    expect(vm.find('[data-im="card-link-row"]').exists()).toBe(false);
    expect(lastChange(vm).docText).toContain("[键盘](https://example.com)");

    // Esc 取消：不写正文，焦点回到编辑区
    const changes = (vm.emitted("change") ?? []).length;
    await selectEditor(el, 0, 2);
    await toolbar(vm, "link");
    await vm.get('[data-im="card-link-row"]').trigger("keydown", { key: "Escape" });
    await nextTick();
    expect(vm.find('[data-im="card-link-row"]').exists()).toBe(false);
    expect(document.activeElement).toBe(el);
    expect((vm.emitted("change") ?? []).length).toBe(changes);
    vm.unmount();
  });

  it("插入代码块：一对围栏 + 语言，正文逐字保留", async () => {
    const vm = mountEditor({ meta: { docText: "" } });
    const el = editor(vm);
    await selectEditor(el, 0, 0);
    await toolbar(vm, "codeblock");
    expect(lastChange(vm).docText).toBe(FENCE + "\n\n" + FENCE + "\n");

    // 在围栏之间写入，缩进与换行逐字保留
    const typed = FENCE + "python\n  def f():\n      return 1\n" + FENCE + "\n";
    await setEditorText(el, typed);
    const doc = parseDocText(lastChange(vm).docText);
    expect(doc.blocks[0].kind).toBe("code");
    expect(doc.blocks[0].text).toBe("  def f():\n      return 1\n");
    expect(doc.blocks[0].attrs?.language).toBe("python");
    vm.unmount();
  });

  it("在代码块内继续输入、再把光标移到链接行、又回到正文：都是同一个编辑面", async () => {
    const text = "正文\n\n" + FENCE + "js\nlet a = 1;\n" + FENCE + "\n\n[示例](https://example.com)\n";
    const vm = mountEditor({ meta: { docText: text } });
    const el = editor(vm);

    const codeLine = text.indexOf("let a = 1;") + "let a = 1;".length;
    await selectEditor(el, codeLine, codeLine);
    expect(selectionOffsets(el)).toEqual({ start: codeLine, end: codeLine });

    const linkLine = text.indexOf("[示例]");
    await selectEditor(el, linkLine, linkLine + 4);
    expect(selectionOffsets(el)).toEqual({ start: linkLine, end: linkLine + 4 });

    await selectEditor(el, text.length, text.length);
    await typeInEditor(el, "尾巴");
    const doc = lastChange(vm).doc;
    expect(doc.blocks.map((b) => b.kind)).toEqual(["paragraph", "code", "link", "paragraph"]);
    expect(doc.blocks[1].text).toBe("let a = 1;\n");
    vm.unmount();
  });

  it("原生撤销可用：组件不自建撤销栈、不拦截输入（输入交给 contenteditable）", () => {
    const source = readFileSync(resolve(__dirname, "../TextCardEditor.vue"), "utf8");
    expect(source).not.toMatch(/undoStack|redoStack|execCommand\(\s*["']undo/);
    // 输入路径不得 preventDefault：拦掉输入事件就等于自己实现编辑历史
    expect(source).not.toMatch(/@input[\s\S]{0,80}(preventDefault|stopPropagation)/);
    // 唯一编辑面是 contenteditable（不是 textarea），选区由 DOM Selection 负责
    expect(source).toContain("contenteditable");
    expect(source).toContain("setEditorSelection");
    expect(source).not.toMatch(/<textarea/);
    // 行内格式优先走浏览器原生命令（insertHTML），原生撤销栈因此仍可用
    expect(source).toContain("execCommand(\"insertHTML\"");
    expect(source).toContain("execCommand(\"styleWithCSS\"");
  });

  it("readonly 时不接受输入：编辑面只读、工具栏禁用", async () => {
    const vm = mountEditor({ content: "只读正文" }, { readonly: true });
    const el = editor(vm);
    expect(el.getAttribute("contenteditable")).toBe("false");
    expect(vm.get('[data-im="card-fmt-bold"]').attributes("disabled")).toBeDefined();
    await selectEditor(el, 0, 2);
    expect(vm.find('[data-im="card-sel-fmt-bold"]').attributes("disabled")).toBeDefined();
    pressShortcut(vm, "b");
    await nextTick();
    expect(readEditorText(el)).toBe("只读正文\n");
    vm.unmount();
  });

  it("minHeight 只影响编辑区高度，不改变格式（显示参数）", () => {
    const vm = mountEditor({ content: "x" }, { minHeight: 220 });
    expect(editor(vm).style.minHeight || "").toContain("220");
    vm.unmount();
  });

  /*
    连续编辑区（本轮滚动规则）：编辑框**自己从不滚动**，高度跟随内容长 ——
    这样纵向只剩卡片正文这一层，不会出现「外层正文滚一段、内层编辑框再滚一段」。
    只改显示高度；文本、选区、撤销重做与提交内容都不受影响。
  */
  it("编辑框自己不滚动：overflow hidden + 输入后按内容自动增高（jsdom 无布局时不写高度）", async () => {
    const source = readFileSync(resolve(__dirname, "../TextCardEditor.vue"), "utf8");
    // 基础档（不 fill）：编辑框自己不滚动，高度跟随内容长
    const baseAt = source.indexOf("\n.editor {");
    expect(baseAt, "找不到基础 .editor 规则").toBeGreaterThan(-1);
    const rule = source.slice(baseAt, source.indexOf("}", baseAt) + 1);
    expect(rule).toContain("overflow: hidden");
    expect(rule).toContain("resize: vertical");
    // 吃满卡片档（fill，2026-10-14 用户要求）：输入框占满卡片并自己滚动
    const fillAt = source.indexOf(".text-card-editor.is-fill .editor {");
    expect(fillAt, "找不到 fill 档的 .editor 规则").toBeGreaterThan(-1);
    const fillRule = source.slice(fillAt, source.indexOf("}", fillAt) + 1);
    expect(fillRule).toContain("flex: 1 1 0%");
    expect(fillRule).toContain("overflow: auto");

    const vm = mountEditor({ content: "第一行" });
    const area = editor(vm);
    // jsdom 里 scrollHeight 恒为 0：这时**不许**把高度写成 0（否则编辑区会被压没）
    Object.defineProperty(area, "scrollHeight", { value: 0, configurable: true });
    area.dispatchEvent(new Event("input"));
    await nextTick();
    expect(area.style.height === "" || area.style.height === "auto").toBe(true);
    // 真实布局里 scrollHeight > 0：高度跟着内容走
    Object.defineProperty(area, "scrollHeight", { value: 240, configurable: true });
    area.dispatchEvent(new Event("input"));
    await nextTick();
    expect(area.style.height).toBe("240px");
    vm.unmount();
  });

  it("编辑区容器带 data-qio-fit：横向边界由共享规则兜住，不靠裁切", () => {
    const vm = mountEditor({ content: "x" });
    expect(vm.get('[data-im="text-card-editor"]').attributes("data-qio-fit")).toBeDefined();
    vm.unmount();
  });
});

describe("TextCardEditor：外部更新跟随", () => {
  it("props.card 的正文被外部改掉时编辑面跟随（不留下旧文字）", async () => {
    const vm = mountEditor({ meta: { docText: "旧正文\n" } });
    expect(readEditorText(editor(vm))).toBe("旧正文\n");
    await vm.setProps({ card: mkCard({ meta: { docText: "新正文\n" } }) });
    await nextTick();
    expect(readEditorText(editor(vm))).toBe("新正文\n");
    vm.unmount();
  });
});
