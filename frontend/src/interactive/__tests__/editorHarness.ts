/**
 * 测试驱动工具：把 contenteditable 当成“用户正在输入”。
 *
 * 产品代码不依赖这个文件；它只把和组件相同的 DOM 渲染 / 序列化实现暴露给用例，
 * 让测试像用户一样“写正文、选文字”，而不是去读 textarea 的 .value / selectionStart。
 *
 * 兼容：历史 code / url 卡仍用普通 textarea 承载正文（BoardCard 的遗留分支），
 * 这时按 textarea 的真实输入路径读写；统一文字卡的 contenteditable 走序列化实现。
 */
import { nextTick } from "vue";
import {
  editorSelectionOffsets,
  renderEditorText,
  serializeEditorText,
  setEditorSelection,
} from "../textCardDom";

function isPlainTextControl(el: HTMLElement): el is HTMLTextAreaElement | HTMLInputElement {
  return el.tagName === "TEXTAREA" || el.tagName === "INPUT";
}

/** 编辑面当前显示的正文（contenteditable 序列化回 markdown；历史 textarea 读 .value）。 */
export function readEditorText(el: HTMLElement): string {
  if (isPlainTextControl(el)) return el.value;
  return serializeEditorText(el);
}

/** 用户可见的行文本（不带行内标记字符；用于断言“正文里不露 ** / * / 反引号”）。 */
export function readVisibleText(el: HTMLElement): string {
  if (isPlainTextControl(el)) return el.value;
  return Array.from(el.children)
    .map((line) => (line.textContent ?? "").replace(/\u00a0/g, " "))
    .join("\n");
}

/** 把整段文本写进编辑面并派发 input（与用户粘贴 / 输入后组件走的路径一致）。 */
export async function setEditorText(el: HTMLElement, text: string): Promise<void> {
  if (isPlainTextControl(el)) {
    el.value = text;
    el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
    await nextTick();
    return;
  }
  renderEditorText(el, text);
  el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
  await nextTick();
}

/** 选中正文偏移 [start,end]（end 缺省时是插入光标）。 */
export async function selectEditor(el: HTMLElement, start: number, end: number = start): Promise<void> {
  el.focus();
  setEditorSelection(el, start, end);
  document.dispatchEvent(new Event("selectionchange"));
  await nextTick();
}

/** 当前编辑面里的选区（正文偏移）；不在编辑面里时返回 null。 */
export function selectionOffsets(el: HTMLElement): { start: number; end: number } | null {
  if (isPlainTextControl(el)) return { start: el.selectionStart ?? 0, end: el.selectionEnd ?? 0 };
  return editorSelectionOffsets(el);
}

/** 在当前光标处输入纯文本（替换选区；与用户按键同一条 DOM 路径）。 */
export async function typeInEditor(el: HTMLElement, text: string): Promise<void> {
  if (isPlainTextControl(el)) {
    const start = el.selectionStart ?? el.value.length;
    const end = el.selectionEnd ?? start;
    el.value = el.value.slice(0, start) + text + el.value.slice(end);
    const caret = start + text.length;
    el.setSelectionRange(caret, caret);
    el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
    await nextTick();
    return;
  }
  const selection = window.getSelection();
  if (!selection || !selection.rangeCount) throw new Error("没有可输入的选区");
  const range = selection.getRangeAt(0);
  range.deleteContents();
  const node = document.createTextNode(text);
  range.insertNode(node);
  const caret = document.createRange();
  caret.setStart(node, node.data.length);
  caret.collapse(true);
  selection.removeAllRanges();
  selection.addRange(caret);
  el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
  await nextTick();
}
