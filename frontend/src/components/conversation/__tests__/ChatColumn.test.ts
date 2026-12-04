/**
 * 中央工作区（B）：话题栏 / 全局状态区 / 消息流空状态。
 *
 * 钉住的行为：
 * - 话题栏只保留「当前话题名 + 展开能力」：不再有 TOPIC 装饰、不再有第二份续接胶囊
 *   （实际续接起点统一显示在输入框上方，见 ComposerEntries 的接续行）；
 * - 点击才去读话题说明，读不到如实说、可重试、不编造描述；详情不重复标题，
 *   摘要 / 记录按真实数据存在显示，全空只合成一条；
 * - 历史读取失败出现在话题栏下方（可重试），说明「暂时无法读取 + 已加载内容仍保留」，不使用全局空态；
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
  getTopicDetail: vi.fn(),
  sendTurn: vi.fn(async () => ({ ok: true, accepted: true, turn_id: "turn_1", topic_id: null })),
  getSessionContext: vi.fn(async () => ({ topic_id: "", topic_name: null, anchor_fragment: null, messages: [] })),
  cancelTurn: vi.fn(async (id: string) => ({ ok: true, cancelled: true, turn_id: id })),
  restoreRuntimeState: vi.fn(async () => ({ ok: true })),
}));

vi.mock("../../../services/api", () => ({
  api: {
    getTopicDetail: mocks.getTopicDetail,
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
  mocks.getTopicDetail.mockReset();
  mocks.getTopicDetail.mockResolvedValue({
    topic_id: "t1",
    name: "架构认知",
    summary: "关于工具与记忆的讨论",
    keywords: ["工具", "记忆"],
    message_count: 12,
    last_activity: "2026-10-20T10:00:00+08:00",
    fragments: [{ fragment_id: "f1", summary: null, closed_at: null, message_count: 3 }],
    entities: [],
    knowledge: [],
  });
});

describe("话题栏：标题常驻 + 完整说明", () => {
  it("标题来自当前话题；没有话题时使用如实的默认称法", async () => {
    const pinia = freshPinia();
    const session = useSessionStore();
    session.topicName = "架构认知";
    const w = mountColumn(pinia);
    expect(w.find('[data-test="topic-title"]').text()).toBe("架构认知");
    w.unmount();

    session.topicName = null;
    session.currentTopicId = null;
    const w2 = mountColumn(pinia);
    expect(w2.find('[data-test="topic-title"]').text()).toBe("默认话题");
    w2.unmount();
  });

  it("点击标题才读取话题说明；描述 / 关键词 / 规模都来自后端真实数据", async () => {
    const pinia = freshPinia();
    useSessionStore().currentTopicId = "t1";
    const w = mountColumn(pinia);
    expect(mocks.getTopicDetail).not.toHaveBeenCalled();
    await w.find(".topic-main").trigger("click");
    await flushPromises();
    expect(mocks.getTopicDetail).toHaveBeenCalledWith("t1");
    const details = w.find("#topic-details");
    expect(details.exists()).toBe(true);
    expect(details.text()).toContain("关于工具与记忆的讨论");
    expect(details.text()).toContain("工具 · 记忆");
    expect(details.text()).toContain("12 条");
    // 详情里不再重复话题标题（标题常驻在上方话题栏）
    expect(details.find(".td-head").exists()).toBe(false);
    expect(details.find(".td-name").exists()).toBe(false);
    w.unmount();
  });

  it("说明读取失败：如实说原因并给重试，不编造描述", async () => {
    const pinia = freshPinia();
    useSessionStore().currentTopicId = "t1";
    mocks.getTopicDetail.mockRejectedValueOnce(new Error("network down"));
    const w = mountColumn(pinia);
    await w.find(".topic-main").trigger("click");
    await flushPromises();
    const details = w.find("#topic-details");
    expect(details.text()).toContain("话题说明没有读出来");
    expect(details.text()).not.toContain("关于工具与记忆的讨论");
    expect(details.text()).not.toContain("还没有描述");

    mocks.getTopicDetail.mockResolvedValueOnce({
      topic_id: "t1",
      name: "架构认知",
      summary: null,
      fragments: [],
      entities: [],
      knowledge: [],
    });
    await details.find(".qio-btn").trigger("click");
    await flushPromises();
    // 重试成功但摘要 / 记录全空：只合成一条如实说明，不编一段
    const detailsText = w.find("#topic-details").text();
    expect(detailsText).toContain("暂无话题说明与记录");
    expect(w.find('[data-test="topic-detail-empty"]').exists()).toBe(true);
    expect(detailsText).not.toContain("还没有描述");
    w.unmount();
  });

  it("话题栏只有标题与展开：不渲染 TOPIC 装饰，也不渲染第二份续接胶囊", async () => {
    const pinia = freshPinia();
    const session = useSessionStore();
    session.currentTopicId = "t1";
    // 常态：停在话题最新处 → 没有任何附加胶囊
    const normal = mountColumn(pinia);
    expect(normal.find(".topic-mark").exists()).toBe(false);
    expect(normal.find(".topic-chip").exists()).toBe(false);
    expect(normal.find('[data-test="topic-continuation"]').exists()).toBe(false);
    expect(normal.find('[data-test="topic-anchor"]').exists()).toBe(false);
    await normal.find(".topic-main").trigger("click");
    await flushPromises();
    expect(normal.find("#topic-details").text()).not.toContain("话题最新处");
    normal.unmount();

    // 选了历史片段并登记续接：话题栏仍然只有标题与展开（续接起点只出现在输入框上方）
    session.setAnchor("t1", "f13", "话题A", { id: "f13", title: "锚点片段" }, true);
    session.setPendingContinuation({ intentId: "intent_1", sourceTitle: "锚点片段" });
    const w = mountColumn(pinia);
    expect(w.find(".topic-chip").exists()).toBe(false);
    expect(w.find('[data-test="topic-continuation"]').exists()).toBe(false);
    expect(w.find("#topic-details").exists()).toBe(false);
    await w.find(".topic-main").trigger("click");
    await flushPromises();
    // 详情里也不再重复一份历史续接说明（唯一入口在输入框上方）
    expect(w.find("#topic-details .td-continuation").exists()).toBe(false);
    expect(w.find("#topic-details").text()).not.toContain("下一条消息将从");
    w.unmount();
  });
});

/**
 * 纵向节奏（视觉修复轮）：展开后整张卡只用一套间距值，关闭按钮不另起一行标题。
 * jsdom 不计算样式表，所以这里静态扫描 SFC 的 scoped style（与 settings-visual.test.ts 同口径）。
 */
describe("文案：关闭提示 / 空说明只说一句（文案 10、17）", () => {
  const SFC = readFileSync(
    resolve(process.cwd(), "src/components/conversation/ChatColumn.vue"),
    "utf8",
  );

  it("话题说明关闭按钮只写「收起话题说明」，不再追加第二句解释", async () => {
    const w = mountColumn(freshPinia());
    await w.find(".topic-main").trigger("click");
    await flushPromises();
    const close = w.find(".td-close");
    expect(close.exists()).toBe(true);
    expect(close.attributes("aria-label")).toBe("收起话题说明");
    expect(SFC).not.toContain("收起话题说明，话题与消息都不受影响");
    w.unmount();
  });
});

describe("话题详情的纵向节奏：一套固定值 + 关闭按钮不另起标题行", () => {
  const SFC = readFileSync(
    resolve(process.cwd(), "src/components/conversation/ChatColumn.vue"),
    "utf8",
  );
  const RHYTHM = new Map([["--td-gap-desc-meta", "10px"]]);

  it("间距值只在 .topic-details 上定义一次（整卡一套，不各写各的）", () => {
    for (const [name, value] of RHYTHM) {
      const decls = [...SFC.matchAll(new RegExp(`${name}:\\s*([^;]+);`, "g"))].map((m) => m[1].trim());
      expect(decls, name).toEqual([value]);
    }
  });

  it("每个节奏点都真的用上了对应变量", () => {
    const pairs: [string, string][] = [[".td-rows", "--td-gap-desc-meta"]];
    for (const [selector, name] of pairs) {
      const rule = new RegExp(`\\${selector}\\s*\\{([^}]*)\\}`).exec(SFC);
      expect(rule, selector).not.toBeNull();
      expect(rule![1], `${selector} → ${name}`).toContain(`var(${name})`);
    }
  });

  it("关闭按钮绝对定位在卡片右上角：详情不再为「重复标题」单独占一行", () => {
    expect(/\.topic-details\s*\{([^}]*)\}/.exec(SFC)?.[1] ?? "").toContain("position: relative");
    const close = /\.td-close\s*\{([^}]*)\}/.exec(SFC)?.[1] ?? "";
    expect(close).toContain("position: absolute");
    expect(SFC).not.toMatch(/\.td-head\s*\{/);
    expect(SFC).not.toMatch(/\.td-name\s*\{/);
  });

  it("摘要段落行高与正文一致：走 var(--lh-base)，没有另设更松的行高", () => {
    const rule = /\.td-summary\s*\{([^}]*)\}/.exec(SFC)?.[1] ?? "";
    expect(rule).toContain("line-height: var(--lh-base)");
    expect(rule).not.toMatch(/line-height:\s*1\.\d+/);
  });
});


describe("全局状态区：影响整个对话的异常在话题栏下方", () => {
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
