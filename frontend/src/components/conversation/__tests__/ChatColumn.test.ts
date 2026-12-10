/**
 * 中央工作区（B）：全局状态区 / 消息流空状态。
 *
 * 话题栏与话题说明已下线（2026-12-10 用户定稿）：话题与历史接续只在窗口全局栏
 * 只读展示，本列不再有话题标题 / 展开 / 详情。
 *
 * 钉住的行为：
 * - 本列不再渲染话题栏与话题说明（结构守卫在 chat-box-layout.test.ts）；
 * - 全局错误 / 凭据 / 同步失败进顶部状态区，不塞进消息流；
 * - 消息流的空 / 加载 / 失败三态如实；「回到最新消息」的未读计数来自流内真实逻辑。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia, type Pinia } from "pinia";
import { nextTick } from "vue";

const mocks = vi.hoisted(() => ({
  sendTurn: vi.fn(async () => ({ ok: true, accepted: true, turn_id: "turn_1", topic_id: null })),
  getSessionContext: vi.fn(async () => ({ topic_id: "", topic_name: null, anchor_fragment: null, messages: [] })),
  cancelTurn: vi.fn(async (id: string) => ({ ok: true, cancelled: true, turn_id: id })),
  restoreRuntimeState: vi.fn(async () => ({ ok: true })),
}));

vi.mock("../../../services/api", () => ({
  api: {
    sendTurn: mocks.sendTurn,
    getSessionContext: mocks.getSessionContext,
    cancelTurn: mocks.cancelTurn,
  },
}));

vi.mock("../../../stores/restore", () => ({
  restoreRuntimeState: mocks.restoreRuntimeState,
}));

import ChatColumn from "../ChatColumn.vue";
import MessageStream from "../../MessageStream.vue";
import { useSessionStore } from "../../../stores/session";
import { useEventStore } from "../../../stores/events";
import { useChatViewportStore } from "../../../stores/chatViewport";

function freshPinia(): Pinia {
  const pinia = createPinia();
  setActivePinia(pinia);
  return pinia;
}

function mountColumn(pinia = freshPinia()) {
  return mount(ChatColumn, {
    global: {
      plugins: [pinia],
      stubs: {
        MessageStream: { template: '<div class="stream-stub" />' },
        ComposerDock: { template: '<div class="dock-stub" />' },
        RouterLink: { props: ["to"], template: "<a><slot /></a>" },
      },
    },
  });
}

beforeEach(() => {
  localStorage.clear();
});

describe("全局状态区：影响整个对话的异常按顺序显示在对话列顶部", () => {
  it("历史读取失败：可重试、明确不是没有历史，且不进消息流", async () => {
    const pinia = freshPinia();
    const session = useSessionStore();
    session.history = { status: "error", error: "timeout" };
    const retry = vi.spyOn(session, "retryHistory").mockResolvedValue(undefined as never);
    const w = mountColumn(pinia);
    const notice = w.find('[data-notice="history"]');
    expect(notice.exists()).toBe(true);
    // 文案：失败态自己说清「暂时无法读取 + 已加载内容仍保留」，不再补一句「不代表没有历史」。
    expect(notice.text()).toContain("暂时无法读取");
    expect(notice.text()).toContain("已经加载的内容仍保留");
    expect(notice.text()).not.toContain("不代表没有历史");
    await notice.find("button.link").trigger("click");
    expect(retry).toHaveBeenCalledTimes(1);
    // 状态区在消息流之上：消息流桩里不该出现这条提示
    expect(w.find(".stream-stub").text()).not.toContain("历史记录暂时无法读取");
    w.unmount();
  });

  it("全局错误留在原位；凭据 / warning 这类整体异常不再页内重复（统一走顶部全局入口）", async () => {
    const pinia = freshPinia();
    const session = useSessionStore();
    const events = useEventStore();
    session.lastError = "模型凭据已失效";
    events.credentialNotice = "必须显示在设置里";
    session.warning = "模型回退到兼容模式";
    const w = mountColumn(pinia);
    expect(w.find('[data-notice="lastError"]').text()).toContain("模型凭据已失效");
    // 同一条整体事实只在一个地方说：页内不再复制 credential / warning 常驻条
    expect(w.find('[data-notice="credential"]').exists()).toBe(false);
    expect(w.find('[data-notice="warning"]').exists()).toBe(false);
    w.unmount();

    const w2 = mountColumn(freshPinia());
    useEventStore().credentialNotice = "当前没有可用的模型凭据";
    await nextTick();
    expect(w2.find('[data-notice="credential"]').exists()).toBe(false);
    expect(useEventStore().credentialNotice, "数据保留给全局异常入口").toBe("当前没有可用的模型凭据");
    w2.unmount();
  });

  it("断线后同步失败：说「可能不是最新」并可重新同步", async () => {
    const pinia = freshPinia();
    const session = useSessionStore();
    session.resyncState = "failed";
    const w = mountColumn(pinia);
    const notice = w.find('[data-notice="resync"]');
    expect(notice.exists()).toBe(true);
    expect(notice.text()).toContain("可能不是最新");
    await notice.find("button.link").trigger("click");
    await flushPromises();
    expect(mocks.restoreRuntimeState).toHaveBeenCalledWith("resync");
    w.unmount();
  });
});

describe("消息流空 / 加载 / 失败三态（真实 MessageStream）", () => {
  async function mountStream(pinia = freshPinia()) {
    const w = mount(MessageStream, { global: { plugins: [pinia] } });
    await nextTick();
    return w;
  }

  it("正在读取历史 → 加载态，不显示成没有消息", async () => {
    const pinia = freshPinia();
    useSessionStore().history = { status: "loading", error: null };
    const w = await mountStream(pinia);
    const empty = w.find('[data-test="stream-empty"]');
    expect(empty.text()).toContain("正在读取历史");
    expect(empty.text()).not.toContain("今天想聊点什么");
    w.unmount();
  });

  it("历史读取失败 → 如实说没有读出来，不显示空对话引导", async () => {
    const pinia = freshPinia();
    useSessionStore().history = { status: "error", error: "timeout" };
    const w = await mountStream(pinia);
    const empty = w.find('[data-test="stream-empty"]');
    expect(empty.text()).toContain("历史没有读取出来");
    expect(empty.text()).not.toContain("今天想聊点什么");
    w.unmount();
  });

  it("真的没有消息才显示空对话引导（不再有未接线的假按钮）", async () => {
    const pinia = freshPinia();
    useSessionStore().history = { status: "ready", error: null };
    const w = await mountStream(pinia);
    const empty = w.find('[data-test="stream-empty"]');
    expect(empty.text()).toContain("今天想聊点什么");
    expect(empty.find(".chip").exists()).toBe(false);
    w.unmount();
  });

  it("「回到最新消息」的未读数量来自流内真实计数（上翻后新消息才累加）", async () => {
    const pinia = freshPinia();
    const session = useSessionStore();
    const w = await mountStream(pinia);
    const stream = w.find(".stream").element as HTMLElement;
    Object.defineProperty(stream, "scrollHeight", { value: 1000, configurable: true });
    Object.defineProperty(stream, "clientHeight", { value: 400, configurable: true });
    stream.scrollTop = 100; // 距底部很远 → 停止跟随
    stream.dispatchEvent(new Event("scroll"));
    await nextTick();
    await nextTick();

    session.pushUser("上翻之后来的消息");
    await nextTick();
    await nextTick();
    await nextTick();

    // 「回到最新」入口已并入输入区辅助入口行（ComposerEntries），按钮本身由该组件的
    // 定向用例覆盖；消息流这里钉住同一份共享阅读状态（未读计数来自真实流内计数）。
    const viewport = useChatViewportStore();
    expect(viewport.following).toBe(false);
    expect(viewport.unseen).toBe(1);
    w.unmount();
  });
});