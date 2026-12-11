import { describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import type { IntentExecutionRecord } from "../../services/api";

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

/** jsdom 没有布局：与既有 MessageStream 用例同一套确定性虚拟列表替身。 */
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

import MessageStream from "../MessageStream.vue";
import { useSessionStore } from "../../stores/session";

const RECORD: IntentExecutionRecord = {
  record_key: "ie:sub_1:int_a",
  record_head: true,
  title: "整理这组资料",
  status: "completed",
  status_label: "已完成",
  scope: { board_name: "互动板面", intent_titles: ["整理这组资料"], source: "confirm" },
  intents: [],
  attempts: [],
  verified: true,
};

const INTERNAL_SUBMISSION_TEXT =
  "【互动板面提交】board_id=board_default submission_id=sub_r5 这是程序生成的提交消息。";

async function mountStream() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const w = mount(MessageStream, { global: { plugins: [pinia] } });
  await nextTick();
  return { w, session: useSessionStore() };
}

describe("R5 提交轮程序消息（board_submission）：提交成果专用样式，不套用户气泡", () => {
  it("board_submission 渲染成「提交成果」专用消息：内部绑定文字一个字都不出现", async () => {
    const { w, session } = await mountStream();
    session.pushMessage({
      role: "user",
      content: INTERNAL_SUBMISSION_TEXT,
      contentType: "board_submission",
    });
    await nextTick();
    const card = w.find('[data-test="internal-program-message"]');
    expect(card.exists()).toBe(true);
    expect(card.attributes("data-kind")).toBe("board_submission");
    expect(w.find('[data-test="internal-program-tag"]').text()).toBe("提交成果");
    // 明确标签 + 一句可读摘要，不套用户消息气泡、不显示内部提示原文
    expect(w.find(".user-bubble").exists()).toBe(false);
    expect(w.text()).toContain("QIO 已收到这次板面提交");
    expect(w.text()).not.toContain("【互动板面提交】");
    expect(w.text()).not.toContain("board_default");
    expect(w.text()).not.toContain("sub_r5");
    w.unmount();
  });

  it("历史旧消息（content_type=text）保持原样渲染，不回溯改写", async () => {
    const { w, session } = await mountStream();
    session.pushMessage({
      role: "user",
      content: INTERNAL_SUBMISSION_TEXT,
      contentType: "text",
    });
    await nextTick();
    expect(w.find(".user-bubble").text()).toContain("【互动板面提交】");
    w.unmount();
  });

  it("同一条提交轮只影响程序消息，用户自己发的文字仍是用户气泡（回归）", async () => {
    const { w, session } = await mountStream();
    session.pushMessage({ role: "user", content: "用户自己输入的问题", contentType: "text" });
    session.pushMessage({
      role: "user",
      content: "【互动意图执行】内部工作文字",
      contentType: "intent_execution",
      intentExecution: RECORD,
    });
    await nextTick();
    expect(w.find('[data-test="intent-execution"]').exists()).toBe(true);
    expect(w.text()).toContain("用户自己输入的问题");
    expect(w.text()).not.toContain("【互动意图执行】");
    w.unmount();
  });

  it("重试失败的提交轮：乐观消息仍是「提交成果」，消息区不出现内部原文", async () => {
    const { w, session } = await mountStream();
    session.pushMessage({
      role: "user",
      content: INTERNAL_SUBMISSION_TEXT,
      contentType: "board_submission",
    });
    const source = session.messages[session.messages.length - 1];
    if (source) source.turnId = "turn_failed_sub";
    await nextTick();

    const ok = await session.retryTurn("turn_failed_sub");
    expect(ok).toBe(true);
    await nextTick();
    // 两帧都是程序消息（原轮 + 重试轮），没有内部指令气泡
    expect(w.findAll('[data-test="internal-program-message"]').length).toBeGreaterThanOrEqual(2);
    expect(w.find(".user-bubble").exists()).toBe(false);
    expect(w.text()).not.toContain("【互动板面提交】");
    expect(w.text()).not.toContain("sub_r5");
    w.unmount();
  });
});
