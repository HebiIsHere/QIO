/**
 * PDF 03（A 组）：关系线中点的「含义」表达与低频动作。
 *
 * 验收：
 * 1. 空含义：线中点给一个关系图标按钮，可访问名称就是「编辑关系」——
 *    不拿「关联（含义待填写）」这类占位文字冒充已经表达过的关系；
 * 2. 已有含义：照旧显示说明胶囊（用户原话），双击进入既有关系编辑；
 * 3. 删除等低频动作只在**选中这条关系**时展开，不常驻占用线中点；
 * 4. 拖曲线 / 单击选中 / 双击编辑的既有语义不变。
 */
import { afterEach, describe, expect, it } from "vitest";
import { mount, type VueWrapper } from "@vue/test-utils";
import BoardLinkLayer from "../BoardLinkLayer.vue";
import type { BoardCard, BoardLink } from "../../../interactive/types";

const STAMP = "2026-12-05T00:00:00.000Z";

function mkCard(id: string, x: number, y: number): BoardCard {
  return {
    id,
    kind: "text",
    content: "卡片 " + id,
    meta: {},
    x,
    y,
    w: 120,
    h: 80,
    checked: false,
    hidden: false,
    folded: false,
    bookmarked: false,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
  };
}

function mkLink(id: string, src: string, dst: string, patch: Partial<BoardLink> = {}): BoardLink {
  return {
    id,
    src,
    dst,
    direction: false,
    meaning: "",
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
    ...patch,
  };
}

const wrappers: VueWrapper[] = [];

function mountLayer(links: BoardLink[], activeLinkId: string | null = null): VueWrapper {
  const wrapper = mount(BoardLinkLayer, {
    props: {
      links,
      cards: [mkCard("a", 100, 100), mkCard("b", 400, 100)],
      activeLinkId,
      width: 2000,
      height: 2000,
      draftFromId: null,
      draftPoint: null,
      draftTargetId: null,
    },
  });
  wrappers.push(wrapper);
  return wrapper;
}

afterEach(() => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount();
  document.body.innerHTML = "";
});

describe("空关系：线中点的「编辑关系」按钮", () => {
  it("空含义显示关系图标按钮，可访问名称是「编辑关系」，没有占位说明文字", () => {
    const wrapper = mountLayer([mkLink("l1", "a", "b")]);
    const label = wrapper.get('[data-link-label="l1"]');
    expect(label.attributes("data-meaning-empty")).toBe("1");
    const icon = label.get('[data-im="link-empty-meaning"]');
    expect(icon.attributes("aria-label")).toBe("编辑关系");
    // 不拿占位文案冒充含义：标签里没有那串文字
    expect(label.text()).not.toContain("含义待填写");
    expect(label.text()).not.toContain("关联");
    // 可访问名称仍带着两端，读屏能区分是哪一条关系
    expect(label.element.querySelector("title")?.textContent ?? "").toContain("编辑关系");
  });

  it("空关系双击仍进入既有编辑（emit edit-link），单击仍选中", async () => {
    const wrapper = mountLayer([mkLink("l1", "a", "b")]);
    const bg = wrapper.get('[data-link-label="l1"] .label-bg').element;
    bg.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, clientX: 310, clientY: 140 }));
    expect(wrapper.emitted("select-link")?.[0]?.[0]).toBe("l1");
    bg.dispatchEvent(new MouseEvent("dblclick", { bubbles: true, cancelable: true, clientX: 310, clientY: 140 }));
    expect(wrapper.emitted("edit-link")?.[0]?.[0]).toBe("l1");
  });

  it("已有含义照旧显示说明胶囊，不出现空含义图标", () => {
    const wrapper = mountLayer([mkLink("l1", "a", "b", { meaning: "季度报告里引用过" })]);
    const label = wrapper.get('[data-link-label="l1"]');
    expect(label.attributes("data-meaning-empty")).toBe("0");
    expect(label.text()).toContain("季度报告里引用过");
    expect(label.find('[data-im="link-empty-meaning"]').exists()).toBe(false);
  });
});

describe("低频动作只在选中时展开", () => {
  it("未选中：没有删除按钮；选中后：删除按钮出现且带可访问名称", async () => {
    const wrapper = mountLayer([mkLink("l1", "a", "b", { meaning: "属于" })], null);
    expect(wrapper.find('[data-link-label="l1"] [data-link-delete]').exists()).toBe(false);

    await wrapper.setProps({ activeLinkId: "l1" });
    const del = wrapper.get('[data-link-label="l1"] [data-link-delete]');
    expect(del.attributes("aria-label")).toContain("删除关系");
    del.element.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    expect(wrapper.emitted("delete-link")?.[0]).toEqual(["l1"]);
  });

  it("空关系选中后同样能展开删除（不是只有写了含义的关系才能删）", async () => {
    const wrapper = mountLayer([mkLink("l1", "a", "b")], null);
    expect(wrapper.find('[data-link-label="l1"] [data-link-delete]').exists()).toBe(false);
    await wrapper.setProps({ activeLinkId: "l1" });
    expect(wrapper.find('[data-link-label="l1"] [data-link-delete]').exists()).toBe(true);
  });
});
