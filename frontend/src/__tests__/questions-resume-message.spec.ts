/**
 * 问答续作轮（content_type=question_resume）的程序消息展示。
 *
 * 后端把续作轮的 user 消息正文写成「原请求 + 答案」的内部指令；
 * 前端必须只显示固定标签 + 可读摘要，不能把内部指令当用户气泡漏出来
 * （历史与实时共用同一条渲染路径）。
 */
import { describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";

vi.mock("../../services/api", () => ({
  api: {
    sendTurn: vi.fn(async () => ({ ok: true })),
    getSessionMessagesBefore: vi.fn(async () => ({ messages: [], has_more: false, next_before: null })),
    getSessionContext: vi.fn(async () => ({
      topic_id: "t1",
      topic_name: "话题",
      anchor_fragment: null,
      messages: [],
    })),
  },
}));

vi.mock("@tanstack/vue-virtual", async () => {
  const { computed } = await import("vue");
  return {
    useVirtualizer: (options: { value?: { count?: number } }) =>
      computed(() => {
        const count = Number(options.value?.count ?? 0);
        return {
          getTotalSize: () => count * 180,
          getVirtualItems: () =>
            Array.from({ length: count }, (_, index) => ({
              index,
              key: index,
              start: index * 180,
              size: 180,
            })),
          measureElement: () => undefined,
        };
      }),
  };
});

import MessageStream from "../components/MessageStream.vue";
import { useSessionStore } from "../stores/session";

const INTERNAL_TEXT =
  "【问答续作】原请求：整理这组资料。回答：q1=QIO；q2=先把设计定稿。请按已保存的答案继续。";

async function mountStream() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const wrapper = mount(MessageStream, { global: { plugins: [pinia] } });
  await nextTick();
  return { wrapper, session: useSessionStore() };
}

describe("问答续作轮：内部指令不进入用户气泡", () => {
  it("question_resume 渲染成「问答续作」程序消息，内部正文不出现", async () => {
    const { wrapper, session } = await mountStream();
    session.pushMessage({ role: "user", content: INTERNAL_TEXT, contentType: "question_resume" });
    await nextTick();
    const card = wrapper.find('[data-test="internal-program-message"]');
    expect(card.exists()).toBe(true);
    expect(card.attributes("data-kind")).toBe("question_resume");
    expect(wrapper.find('[data-test="internal-program-tag"]').text()).toBe("问答续作");
    expect(wrapper.find('[data-test="internal-program-summary"]').text()).toBe(
      "QIO 正在按你的回答继续原请求。",
    );
    expect(wrapper.find(".user-bubble").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("【问答续作】");
    expect(wrapper.text()).not.toContain("原请求：");
    wrapper.unmount();
  });

  it("普通 text 用户消息保持原样（不误伤）", async () => {
    const { wrapper, session } = await mountStream();
    session.pushMessage({ role: "user", content: "用户自己输入的问题", contentType: "text" });
    await nextTick();
    expect(wrapper.find(".user-bubble").text()).toContain("用户自己输入的问题");
    expect(wrapper.find('[data-test="internal-program-message"]').exists()).toBe(false);
    wrapper.unmount();
  });
});
