/**
 * QIO 0.38 实测问题 #1：Markdown 把 `15:00` 显示成 `15`。
 *
 * 旧实现把 remark-directive 放进了**唯一**解析管线（utils/markdownTree.ts）：
 * 冒号被当成 directive 语法，`15:00` 解析成 textDirective{name:"00"}（子节点为空），
 * 渲染层只画子节点 → 字面量 `:00` 被吃掉。聊天正文、成果卡阅读态、成果卡原位编辑
 * 三处同时退化成 `15`；表格、有序列表、普通段落都会中招（`08:30`、`1:2` 同理）。
 *
 * 本文件锁的是「逐字一致」这件具体事实，不是实现细节：
 * 1. 解析树里不再出现任何 directive 节点（不支持的东西不进入解析结果）；
 * 2. 聊天正文（MarkdownContent）：段落 / 有序列表 / 表格逐字完整；
 * 3. 成果卡阅读态（BoardCard 的 reply 卡走 MarkdownContent）逐字完整；
 * 4. 成果卡原位编辑（ReplyCardEditor）：编辑面逐字完整，**编辑保存后**仍逐字完整；
 * 5. 原本受支持的 Markdown（标题 / 列表 / 表格 / 代码块 / 任务列表 / GFM / 链接白名单）
 *    不受影响。
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import MarkdownContent from "../MarkdownContent.vue";
import BoardCard from "../interactive/BoardCard.vue";
import ReplyCardEditor from "../../interactive/ReplyCardEditor.vue";
import { parseMarkdownTree } from "../../utils/markdownTree";
import { renderReplyDocument, serializeReplyBlock } from "../../interactive/replyMarkdown";
import { useInteractiveStore } from "../../stores/interactive";
import { emptyState } from "../../interactive/board";
import type { BoardCard as BoardCardModel } from "../../interactive/types";

const STAMP = "2026-10-15T00:00:00.000Z";
/** 反引号用常量拼：源码里不出现三连反引号，避免被 Markdown 工具链误读 */
const B = String.fromCharCode(96);
const FENCE = B + B + B;

/** 三处必须逐字完整的字面量（每处都是实测里被吃掉的形态）。 */
const LITERALS = ["15:00", "08:30", "1:2"] as const;

const DOC = [
  "会议在 15:00 开始，出发时间是 08:30，比分 1:2。",
  "",
  "1. 上午 15:00 开会",
  "2. 下午 08:30 出发",
  "3. 比值 1:2",
  "",
  "| 时间 | 事项 |",
  "| --- | --- |",
  "| 15:00 | 开会 |",
  "| 08:30 | 出发 |",
].join("\n");

function collect(node: any, out: any[] = []): any[] {
  out.push(node);
  for (const child of node?.children ?? []) collect(child, out);
  return out;
}

/** 任意 directive 节点（textDirective / leafDirective / containerDirective）。 */
function directiveNodes(tree: any): any[] {
  return collect(tree).filter((node) => /Directive$/.test(String(node?.type ?? "")));
}

function textValue(node: any): string {
  if (!node) return "";
  if (typeof node.value === "string") return node.value;
  return (node.children ?? []).map(textValue).join("");
}

function mkCard(id: string, patch: Partial<BoardCardModel> = {}): BoardCardModel {
  return {
    id,
    kind: "reply",
    content: DOC,
    meta: {},
    x: 40,
    y: 60,
    w: 420,
    h: 320,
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

afterEach(() => {
  document.body.innerHTML = "";
});

/* =========================================================================
 * 1. 解析层：冒号文本不再被识别成指令
 * ======================================================================= */

describe("markdownTree：普通冒号文本不被识别成 directive", () => {
  it("15:00 / 08:30 / 1:2 都留在 text 节点里，解析树没有任何 directive 节点", () => {
    const tree = parseMarkdownTree(DOC);
    expect(directiveNodes(tree)).toEqual([]);
    for (const literal of LITERALS) {
      expect(textValue(tree)).toContain(literal);
    }
  });
});

/* =========================================================================
 * 2. 聊天正文：段落 / 有序列表 / 表格逐字完整
 * ======================================================================= */

describe("MarkdownContent：聊天正文里的时间与比值逐字完整", () => {
  it("段落 / 有序列表 / 表格单元格都是完整字面量", () => {
    const w = mount(MarkdownContent, { props: { source: DOC } });
    expect(w.find("p").text()).toBe("会议在 15:00 开始，出发时间是 08:30，比分 1:2。");
    expect(w.findAll("ol li").map((li) => li.text())).toEqual([
      "上午 15:00 开会",
      "下午 08:30 出发",
      "比值 1:2",
    ]);
    expect(w.findAll("tbody tr td").map((td) => td.text())).toEqual(["15:00", "开会", "08:30", "出发"]);
    // 整段文本也逐字完整（防止「单元格对、整段被别处吞掉」）
    const text = w.text();
    for (const literal of LITERALS) expect(text).toContain(literal);
    w.unmount();
  });

  it("行内代码里的 15:00 仍按代码渲染（不是被当成指令）", () => {
    const src = "时间是 " + B + "15:00" + B + "。";
    const w = mount(MarkdownContent, { props: { source: src } });
    expect(w.find("code.inline").text()).toBe("15:00");
    w.unmount();
  });
});

/* =========================================================================
 * 3. 成果卡阅读态：BoardCard 的 reply 卡正文逐字完整
 * ======================================================================= */

describe("成果卡阅读态：正文里的时间与比值逐字完整", () => {
  let store: ReturnType<typeof useInteractiveStore>;
  let wrapper: VueWrapper | null = null;

  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
    store = useInteractiveStore();
  });

  afterEach(() => {
    wrapper?.unmount();
    wrapper = null;
  });

  function mountCard(card: BoardCardModel): VueWrapper {
    store.board = { ...emptyState("board_t"), cards: [card], selection: [] } as never;
    return mount(BoardCard, {
      props: {
        card,
        selected: false,
        highlight: false,
        dragging: false,
        x: card.x,
        y: card.y,
        groupName: null,
        groups: [],
        toolbarLeft: 0,
        toolbarTop: 0,
        multi: false,
        connecting: false,
      },
      attachTo: document.body,
    });
  }

  it("阅读态正文：段落 / 列表 / 表格都完整，不出现被吃掉的 15 / 08 / 1", () => {
    wrapper = mountCard(mkCard("r15"));
    const body = wrapper.get('[data-im="card-reply-markdown"]');
    expect(body.find("p").text()).toBe("会议在 15:00 开始，出发时间是 08:30，比分 1:2。");
    expect(body.findAll("ol li").map((li) => li.text())).toEqual([
      "上午 15:00 开会",
      "下午 08:30 出发",
      "比值 1:2",
    ]);
    expect(body.findAll("tbody tr td").map((td) => td.text())).toEqual([
      "15:00",
      "开会",
      "08:30",
      "出发",
    ]);
    const text = body.text();
    for (const literal of LITERALS) expect(text).toContain(literal);
  });
});

/* =========================================================================
 * 4. 成果卡原位编辑：编辑面逐字完整，编辑保存后仍完整
 * ======================================================================= */

describe("成果卡原位编辑：编辑面与保存后的 Markdown 都逐字完整", () => {
  it("编辑面（contenteditable）里的段落 / 列表 / 表格逐字完整", () => {
    const w = mount(ReplyCardEditor, { props: { value: DOC }, attachTo: document.body });
    const surface = w.get(".reply-editor-surface");
    expect(surface.find("p").text()).toBe("会议在 15:00 开始，出发时间是 08:30，比分 1:2。");
    expect(surface.findAll("ol li").map((li) => li.text())).toEqual([
      "上午 15:00 开会",
      "下午 08:30 出发",
      "比值 1:2",
    ]);
    expect(surface.findAll("tbody tr td").map((td) => td.text())).toEqual([
      "15:00",
      "开会",
      "08:30",
      "出发",
    ]);
    w.unmount();
  });

  it("改一段再保存：只有被改的块变化，15:00 / 08:30 / 1:2 仍逐字保留", async () => {
    const w = mount(ReplyCardEditor, { props: { value: DOC }, attachTo: document.body });
    const surface = w.get(".reply-editor-surface");
    const paragraph = surface.get("p").element as HTMLElement;
    paragraph.textContent = "会议在 15:00 开始（已确认），出发时间是 08:30，比分 1:2。";
    paragraph.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText" }));
    await flushPromises();
    const events = w.emitted("change") as unknown[][] | undefined;
    expect(events?.length).toBe(1);
    const next = String(events![0][0]);
    expect(next).toContain("会议在 15:00 开始（已确认），出发时间是 08:30，比分 1:2。");
    // 未编辑的块逐字保留（列表 / 表格）
    expect(next).toContain("1. 上午 15:00 开会");
    expect(next).toContain("| 15:00 | 开会 |");
    expect(next).toContain("| 08:30 | 出发 |");
    for (const literal of LITERALS) expect(next).toContain(literal);
    w.unmount();
  });

  it("renderReplyDocument + serializeReplyBlock 往返：正文逐字不变", () => {
    const doc = renderReplyDocument(DOC);
    const host = document.createElement("div");
    host.innerHTML = doc.html;
    document.body.appendChild(host);
    const blocks = Array.from(host.querySelectorAll("[data-reply-block]")) as HTMLElement[];
    const roundTrip = blocks.map((block) => serializeReplyBlock(block)).join("\n\n");
    for (const literal of LITERALS) expect(roundTrip).toContain(literal);
    expect(roundTrip).toContain("会议在 15:00 开始，出发时间是 08:30，比分 1:2。");
    host.remove();
  });
});

/* =========================================================================
 * 5. 原本受支持的 Markdown 不受影响
 * ======================================================================= */

describe("既有受支持的 Markdown 不受影响", () => {
  it("标题 / 任务列表 / 代码块 / 链接白名单 / 表格照旧", () => {
    const src = [
      "## 标题",
      "",
      "- [x] 已完成",
      "- [ ] 未完成",
      "",
      FENCE + "js",
      "const a = 1;",
      FENCE,
      "",
      "[外链](https://example.com)",
      "",
      "| 列 A | 列 B |",
      "| --- | --- |",
      "| 1 | 2 |",
    ].join("\n");
    const w = mount(MarkdownContent, { props: { source: src } });
    expect(w.find("h2").text()).toBe("标题");
    expect(w.findAll("input.task-checkbox")).toHaveLength(2);
    expect((w.find("pre code").element as HTMLElement).textContent).toContain("const a = 1;");
    expect(w.find("a.ext-link").attributes("href")).toBe("https://example.com");
    expect(w.find("table tbody td").text()).toBe("1");
    w.unmount();
  });
});
