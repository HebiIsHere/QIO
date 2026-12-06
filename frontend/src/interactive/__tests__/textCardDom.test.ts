/** textCardDom：行内渲染 / 序列化 / 选区偏移的唯一实现（纯 DOM 工具）。 */
import { describe, expect, it } from "vitest";
import {
  editorSelectionOffsets,
  offsetOfPoint,
  renderEditorText,
  serializeEditorText,
  setEditorSelection,
} from "../textCardDom";

const BACKTICK = String.fromCharCode(96);
const FENCE = BACKTICK.repeat(3);

function roundTrip(text: string): string {
  const root = document.createElement("div");
  document.body.appendChild(root);
  renderEditorText(root, text);
  const back = serializeEditorText(root);
  root.remove();
  return back;
}

function visibleLineText(text: string): string[] {
  const root = document.createElement("div");
  document.body.appendChild(root);
  renderEditorText(root, text);
  const lines = Array.from(root.children).map((line) => line.textContent ?? "");
  root.remove();
  return lines;
}

describe("textCardDom：序列化逐字保真", () => {
  const corpus = [
    "",
    "\n",
    "abc\n",
    "a\n\nb\n",
    "第一段\n\n## 标题\n",
    "**加粗**\n",
    "*斜体*\n",
    "~~删除~~\n",
    BACKTICK + "行内代码" + BACKTICK + "\n",
    "看 **粗** 和 *斜* 和 " + BACKTICK + "代码" + BACKTICK + "\n",
    "**a *b* c**\n",
    "*a **b** c*\n",
    "**a** 与 *b* 混排\n",
    "## **粗标题**\n",
    "- **列表**\n- 第二项\n",
    "> 引用 **重点**\n",
    "[QIO 仓库](https://github.com/HebiIsHere/QIO)\n",
    "  indented\n    deeper\n",
    "结尾没有换行",
    "a\n\n",
    FENCE + "py\n  x = **1**\n  y = *2*\n" + FENCE + "\n",
    "开头\n\n" + FENCE + "js\nlet a = 1;\n" + FENCE + "\n\n结尾\n",
    "未闭合 " + FENCE + "\n  x\n",
    "未配对 **标记\n",
    "反引号 " + BACKTICK + "a" + BACKTICK + BACKTICK + "b" + BACKTICK + "\n",
  ];
  it.each(corpus)("serialize(render(t)) === t：%j", (text) => {
    expect(roundTrip(text)).toBe(text);
  });

  it("行内标记不露字面：** / * / ~~ / 反引号 变成元素", () => {
    expect(visibleLineText("看 **粗** 和 *斜* 和 ~~删~~ 和 " + BACKTICK + "码" + BACKTICK + "\n")[0]).toBe(
      "看 粗 和 斜 和 删 和 码",
    );
    const root = document.createElement("div");
    document.body.appendChild(root);
    renderEditorText(root, "看 **粗** 和 *斜* 和 ~~删~~ 和 " + BACKTICK + "码" + BACKTICK);
    expect(root.querySelectorAll("strong")).toHaveLength(1);
    expect(root.querySelectorAll("em")).toHaveLength(1);
    expect(root.querySelectorAll("del")).toHaveLength(1);
    expect(root.querySelectorAll("code")).toHaveLength(1);
    root.remove();
  });

  it("NBSP 归一为普通空格：contenteditable 的行尾空格不会把提交内容变成隐藏字符", () => {
    const root = document.createElement("div");
    document.body.appendChild(root);
    const line = document.createElement("div");
    line.className = "line";
    line.appendChild(document.createTextNode("a\u00a0b\u00a0"));
    root.appendChild(line);
    expect(serializeEditorText(root)).toBe("a b ");
    root.remove();
  });

  it("围栏内不解析行内标记：代码正文逐字保留（含 ** 与 *）", () => {
    const text = FENCE + "py\n  x = **1**\n" + FENCE + "\n";
    expect(roundTrip(text)).toBe(text);
    const root = document.createElement("div");
    document.body.appendChild(root);
    renderEditorText(root, text);
    expect(root.querySelectorAll("strong")).toHaveLength(0);
    expect(root.textContent).toContain("  x = **1**");
    root.remove();
  });
});

describe("textCardDom：选区 ↔ 正文偏移", () => {
  it("每个可放置的 DOM 点都能读回正文偏移，并且能再放回去（含标记边界与空行）", () => {
    const root = document.createElement("div");
    document.body.appendChild(root);
    const text = "a**bc**def\n\n" + BACKTICK + "x" + BACKTICK + " 尾巴\n";
    renderEditorText(root, text);
    const points: { node: Node; offset: number }[] = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    let node = walker.nextNode();
    while (node) {
      if (node.nodeType === 3) {
        for (let at = 0; at <= (node as Text).data.length; at += 1) points.push({ node, offset: at });
      }
      node = walker.nextNode();
    }
    expect(points.length).toBeGreaterThan(10);
    for (const point of points) {
      const expected = offsetOfPoint(root, point.node, point.offset);
      expect(expected, "point").not.toBeNull();
      setEditorSelection(root, expected!, expected!);
      const offsets = editorSelectionOffsets(root);
      expect([offsets!.start, offsets!.end], "offset " + expected).toEqual([expected, expected]);
    }
    root.remove();
  });

  it("非空选区读回来就是正文偏移（可以继续格式化 / 插链接）", () => {
    const root = document.createElement("div");
    document.body.appendChild(root);
    const text = "看 **粗** 这一行\n";
    renderEditorText(root, text);
    setEditorSelection(root, 2, 7);
    expect(editorSelectionOffsets(root)).toEqual({ start: 2, end: 7 });
    root.remove();
  });
});
