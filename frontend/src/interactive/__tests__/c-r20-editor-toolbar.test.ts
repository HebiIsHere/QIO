/**
 * C 组 #7：小卡片的格式栏保持一行，放不下的格式进「更多格式」菜单（回归用例）。
 *
 * 现象：260×170 的默认卡片点「编辑」后，格式栏按钮换行成三行，正文区只剩约 5px；
 * 用户既看不到正文，也没法直接输入。
 *
 * 规则（本轮实现）：
 * - 格式栏第一行只放**放得下**的动作与「更多格式」入口，绝不换行成两排；
 * - 放不下的动作全部收进同一个菜单（同一批动作、同样的 data-im 钩子，能力一个都不少）；
 * - 卡片足够宽时继续把全部动作摆在格式栏上（不强制使用菜单）；
 * - 编辑面拿到明确的最小可编辑高度（卡片不够高时由卡片正文这一层滚动接住）。
 */
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { mount, type VueWrapper } from "@vue/test-utils";
import { nextTick } from "vue";
import TextCardEditor from "../TextCardEditor.vue";
import type { BoardCard } from "../../interactive/types";

const STAMP = "2026-10-12T00:00:00.000Z";
const ALL_ACTIONS = ["bold", "italic", "code", "strike", "heading2", "list", "quote", "link", "codeblock"];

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

function editor(vm: VueWrapper): HTMLTextAreaElement {
  return vm.get('[data-im="card-editor"]').element as HTMLTextAreaElement;
}

/** 取源码里某个选择器的 CSS 块（与既有源码守卫同一种做法）。 */
function cssBlock(source: string, selector: string): string {
  const at = source.indexOf(selector);
  expect(at, "源码里找不到 " + selector).toBeGreaterThan(-1);
  return source.slice(at, source.indexOf("}", at) + 1);
}

describe("小卡格式栏一行化（#7）", () => {
  it("默认 260 宽：第一行只放放得下的动作 + 更多格式，全部动作仍可到达", () => {
    const vm = mountEditor();
    const toolbar = vm.get('[data-im="card-editor-toolbar"]');
    expect(toolbar.attributes("data-compact")).toBe("1");
    expect(Number(toolbar.attributes("data-inline-count"))).toBe(3);
    // 第一行：加粗 / 斜体 / 行内代码 + 更多格式
    const row = toolbar.get(".fmt-row");
    for (const action of ["bold", "italic", "code"]) {
      expect(row.find('[data-im="card-fmt-' + action + '"]').exists(), action).toBe(true);
    }
    expect(row.find('[data-im="card-fmt-more"]').exists()).toBe(true);
    // 放不下的动作全部在同一菜单里（能力一个都不少）
    const panel = toolbar.get('[data-im="card-fmt-more-panel"]');
    for (const action of ["strike", "heading2", "list", "quote", "link", "codeblock"]) {
      expect(panel.find('[data-im="card-fmt-' + action + '"]').exists(), action).toBe(true);
    }
    for (const action of ALL_ACTIONS) {
      expect(toolbar.find('[data-im="card-fmt-' + action + '"]').exists(), action).toBe(true);
    }
    // 菜单默认收起
    expect(panel.isVisible()).toBe(false);
    vm.unmount();
  });

  it("点「更多格式」展开菜单；点菜单里的动作照常改正文并收起菜单", async () => {
    const vm = mountEditor({ content: "abcdef" });
    const more = vm.get('[data-im="card-fmt-more"]');
    await more.trigger("click");
    const panel = vm.get('[data-im="card-fmt-more-panel"]');
    expect(panel.isVisible()).toBe(true);
    expect(more.attributes("aria-expanded")).toBe("true");

    editor(vm).setSelectionRange(0, 4);
    await panel.get('[data-im="card-fmt-strike"]').trigger("click");
    await nextTick();
    const events = vm.emitted("change");
    expect(events, "菜单里的动作必须照常 emit change").toBeTruthy();
    expect(String((events![events!.length - 1][0] as { docText: string }).docText)).toContain("~~");
    expect(panel.isVisible()).toBe(false);
    vm.unmount();
  });

  it("卡片足够宽：全部动作直接摆在格式栏上，不出现更多菜单", () => {
    const vm = mountEditor({ w: 720 });
    const toolbar = vm.get('[data-im="card-editor-toolbar"]');
    expect(toolbar.attributes("data-compact")).toBe("0");
    expect(toolbar.find('[data-im="card-fmt-more"]').exists()).toBe(false);
    const row = toolbar.get(".fmt-row");
    for (const action of ALL_ACTIONS) {
      expect(row.find('[data-im="card-fmt-' + action + '"]').exists(), action).toBe(true);
    }
    vm.unmount();
  });

  it("最小宽度 180：仍然只保留第一行（低频动作全进菜单）", () => {
    const vm = mountEditor({ w: 180 });
    const toolbar = vm.get('[data-im="card-editor-toolbar"]');
    expect(toolbar.attributes("data-compact")).toBe("1");
    expect(Number(toolbar.attributes("data-inline-count"))).toBe(2);
    expect(toolbar.get(".fmt-row").find('[data-im="card-fmt-more"]').exists()).toBe(true);
    vm.unmount();
  });

  it("编辑面有明确的最小可编辑高度（卡片不够高时正文内部滚动）", () => {
    const source = readFileSync(resolve(__dirname, "../TextCardEditor.vue"), "utf8");
    const fillContainer = cssBlock(source, ".text-card-editor.is-fill {");
    const match = /min-height:\s*(\d+)px/.exec(fillContainer);
    expect(match, "fill 容器必须有像素级 min-height").toBeTruthy();
    expect(Number(match![1])).toBeGreaterThanOrEqual(100);
    // 格式栏第一行是独立的一行（不会把动作和菜单混成同一行换行）
    const row = cssBlock(source, ".fmt-row {");
    expect(row).toContain("display: flex");
    // 编辑区本身仍按既有规则吃满/滚动（不改既有滚动契约）
    const fillEditor = cssBlock(source, ".text-card-editor.is-fill .editor {");
    expect(fillEditor).toContain("flex: 1 1 0%");
    expect(fillEditor).toContain("overflow: auto");
  });
});
