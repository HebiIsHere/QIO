/**
 * E 独立验收 · 互动页接线（阶段 1 基线复现 / 阶段 2 候选复验）
 *
 * 1. 对话窗显示框桥（COMMON §4.3）：v2 互动对话窗是**唯一生产者**；
 *    展开 / 调高要发布真实显示框，收起 / 卸载发布 null（不留幽灵矩形）。
 *    基线：生产者仍只在未挂载的旧 ChatDock 里，互动页 chatObstacleFrame() 永远是 null，
 *    卡片的浮层避让拿不到对话窗位置。
 * 2. 提交区批量入口（COMMON §4.4）：2026-12-08 任务入口下线后，提交区不再有「打开批量审批」按钮，
 *    批量确认由意图层批量栏承接（acceptance-i2v2-page-tasks.test.ts 覆盖）。
 * 3. 旧能力迁移表（BRIEF §1.9）：MIGRATED_CAPABILITIES 的 status 必须与真实实现一致。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { defineComponent, h, nextTick } from "vue";

const mocks = vi.hoisted(() => ({
  service: {
    fetchBoardState: vi.fn(),
    fetchVisibleRange: vi.fn(),
    fetchIntents: vi.fn(),
    fetchIntentViews: vi.fn(),
    fetchUnderstanding: vi.fn(),
    fetchExecutions: vi.fn(),
    fetchDrafts: vi.fn(),
    saveBoardState: vi.fn(),
    saveDrafts: vi.fn(),
    checkMaterialImpact: vi.fn(),
    previewMaterialImpact: vi.fn(),
    submitBoard: vi.fn(),
    fetchAcceptance: vi.fn(),
    createIntents: vi.fn(),
    createDemoIntents: vi.fn(),
    approveIntent: vi.fn(),
    rejectIntent: vi.fn(),
    batchDecide: vi.fn(),
    updateIntentPreview: vi.fn(),
    advanceIntent: vi.fn(),
    pauseIntent: vi.fn(),
    resumeIntent: vi.fn(),
    cancelIntent: vi.fn(),
    retryUnderstanding: vi.fn(),
    saveIntentDisplay: vi.fn(),
  },
  request: vi.fn(),
}));

vi.mock("../../services/interactive", () => mocks.service);
vi.mock("../../services/api", () => ({
  request: mocks.request,
  api: { loadHistory: vi.fn(), getUISettings: vi.fn(), respondApproval: vi.fn() },
}));

import InteractiveConversation from "../../components/interactive/v2/InteractiveConversation.vue";
import { useSessionStore } from "../../stores/session";
import { chatObstacleFrame, readChatFrame, resetChatFrameState } from "../../interactive/chatFrameState";

const STAMP = "2026-10-26T00:00:00.000Z";
const mounted: VueWrapper[] = [];
function track<T extends VueWrapper>(wrapper: T): T {
  mounted.push(wrapper);
  return wrapper;
}

/** jsdom 没有布局：给需要「量到真实矩形」的场景一个非零、可预期的框。 */
let originalRect: typeof Element.prototype.getBoundingClientRect | null = null;
function installRect(box: { left: number; top: number; width: number; height: number }): void {
  originalRect = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = function (this: Element): DOMRect {
    return {
      x: box.left,
      y: box.top,
      top: box.top,
      left: box.left,
      width: box.width,
      height: box.height,
      right: box.left + box.width,
      bottom: box.top + box.height,
      toJSON: () => ({}),
    } as DOMRect;
  };
}

const StreamStub = defineComponent({
  name: "MessageStream",
  setup() {
    return () => h("div", { "data-stub": "stream" });
  },
});
const EntriesStub = defineComponent({
  name: "ComposerEntries",
  setup() {
    return () => h("div", { "data-stub": "entries" });
  },
});
const ComposerStub = defineComponent({
  name: "Composer",
  setup() {
    return () => h("div", { "data-stub": "composer" });
  },
});

function mountConversationWindow(props: Record<string, unknown>): VueWrapper {
  const pinia = createPinia();
  setActivePinia(pinia);
  const session = useSessionStore();
  session.currentTopicId = "A";
  return track(
    mount(InteractiveConversation, {
      props,
      global: {
        plugins: [pinia],
        stubs: { MessageStream: StreamStub, ComposerEntries: EntriesStub, Composer: ComposerStub },
      },
      attachTo: document.body,
    }),
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  setActivePinia(createPinia());
  document.body.innerHTML = "";
  localStorage.clear();
  resetChatFrameState();
  Object.defineProperty(window, "innerWidth", { value: 1024, configurable: true, writable: true });
  Object.defineProperty(window, "innerHeight", { value: 768, configurable: true, writable: true });

  const api = mocks.service;
  api.fetchBoardState.mockResolvedValue({
    board: { id: "board_t", title: "互动板面", seq: 1 },
    seq: 1,
    state: { boardId: "board_t", seq: 1, cards: [], groups: [], links: [], updatedAt: STAMP },
    submissions: [],
    drafts: { drafts: {}, updatedAt: null, rev: 1, keyVersions: {} },
  });
  api.fetchVisibleRange.mockResolvedValue({ visibleRange: { cardIds: [], groupIds: [] } });
  api.fetchIntents.mockResolvedValue({ intents: [], conflicts: [], batchAvailable: false, recovery: { paused: [] } });
  api.fetchIntentViews.mockResolvedValue({ available: true, source: "service", intents: [] });
  api.fetchUnderstanding.mockResolvedValue({ understandings: [] });
  api.fetchExecutions.mockResolvedValue({ executions: [] });
  api.fetchDrafts.mockResolvedValue({ drafts: {}, updatedAt: null, rev: 1, keyVersions: {} });
  api.saveDrafts.mockResolvedValue({ drafts: {}, updatedAt: null, rev: 1, keyVersions: {} });
  api.saveBoardState.mockResolvedValue({ ok: true, seq: 2, savedAt: STAMP });
  api.checkMaterialImpact.mockResolvedValue({ ok: true, affected: [], impactConfirmationRequired: false });
  api.fetchAcceptance.mockResolvedValue({ acceptances: [] });
  api.saveIntentDisplay.mockResolvedValue({ ok: true });
  mocks.request.mockResolvedValue({ items: [] });
});

afterEach(() => {
  while (mounted.length) mounted.pop()?.unmount();
  document.body.innerHTML = "";
  resetChatFrameState();
  if (originalRect) Element.prototype.getBoundingClientRect = originalRect;
  originalRect = null;
});

// ---------------------------------------------------------------------------
// §4.3 互动几何桥：v2 对话窗必须是真实生产者
// ---------------------------------------------------------------------------
describe("互动对话窗显示框桥（基线：只有未挂载的 ChatDock 会发布，互动页读到 null）", () => {
  it("展开时发布非零的真实显示框（卡片避让才有位置可用）", async () => {
    installRect({ left: 240, top: 320, width: 420, height: 360 });
    mountConversationWindow({ expanded: true });
    await flushPromises();
    await nextTick();
    window.dispatchEvent(new Event("resize"));
    await new Promise((done) => setTimeout(done, 120));

    const frame = readChatFrame();
    expect(frame, "互动页的对话窗没有发布显示框：chatObstacleFrame() 永远是 null").not.toBeNull();
    expect(frame!.w, "发布的显示框宽度为 0，下游无法用它避让").toBeGreaterThan(0);
    expect(frame!.h, "发布的显示框高度为 0").toBeGreaterThan(0);
  });

  it("收起后不留幽灵矩形：chatObstacleFrame() 返回 null，显示框同步清空", async () => {
    installRect({ left: 240, top: 320, width: 420, height: 360 });
    const w = mountConversationWindow({ expanded: true });
    await flushPromises();
    window.dispatchEvent(new Event("resize"));
    await new Promise((done) => setTimeout(done, 80));
    expect(readChatFrame(), "前提不成立：展开时就没有发布显示框").not.toBeNull();

    await w.setProps({ expanded: false });
    await nextTick();
    window.dispatchEvent(new Event("resize"));
    await new Promise((done) => setTimeout(done, 80));

    expect(chatObstacleFrame(), "收起后仍把对话窗当作障碍（幽灵矩形）").toBeNull();
    expect(readChatFrame(), "收起后显示框没有清空").toBeNull();
  });

  it("卸载后清空显示框，不给下一个页面留状态", async () => {
    installRect({ left: 240, top: 320, width: 420, height: 360 });
    const w = mountConversationWindow({ expanded: true });
    await flushPromises();
    window.dispatchEvent(new Event("resize"));
    await new Promise((done) => setTimeout(done, 80));
    w.unmount();
    mounted.pop();
    await nextTick();
    expect(readChatFrame()).toBeNull();
  });

  it("未展开时不发布显示框（收起状态不占障碍空间）", async () => {
    installRect({ left: 240, top: 320, width: 420, height: 360 });
    mountConversationWindow({ expanded: false });
    await flushPromises();
    window.dispatchEvent(new Event("resize"));
    await new Promise((done) => setTimeout(done, 80));
    expect(readChatFrame()).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// BRIEF §1.9 迁移表与真实实现的一致性
// ---------------------------------------------------------------------------
describe("旧能力迁移表与真实实现一致（基线：过时标注；C 的清理允许整表删除）", () => {
  /**
   * 这组断言有两种都可接受的结局：
   * - 表已删除（C04：过时的能力迁移审计常量删除）→ 不再有过时声明，PASS；
   * - 表仍存在 → 每条 status 必须与真实实现一致（不能留 needs-backend / kept-legacy 误导）。
   * 用动态导入，避免「表被删了」把整份验收测试变成导入失败。
   */
  async function loadMigratedTable(): Promise<Array<{ capability: string; status: string }> | null> {
    try {
      const mod = (await import("../../components/interactive/v2/intentDisplay")) as Record<string, unknown>;
      const table = mod.MIGRATED_CAPABILITIES;
      return Array.isArray(table) ? (table as Array<{ capability: string; status: string }>) : null;
    } catch {
      return null;
    }
  }

  it("暂停 / 继续 / 取消执行已在新任务面板落地：表若还在，不能仍标 needs-backend", async () => {
    const table = await loadMigratedTable();
    if (!table) return; // 整表已删除：没有过时声明可误导
    const entry = table.find((item) => /暂停/.test(item.capability) && /继续/.test(item.capability));
    expect(entry, "迁移表里没有暂停 / 继续 / 取消条目").toBeTruthy();
    expect(
      entry!.status,
      "暂停 / 继续 / 取消已有后端接口与新版任务面板入口，迁移表却仍说「需要后端」（与真实不符）",
    ).toBe("migrated");
  });

  it("批次列表 / 同批批准 / 拒绝已由新任务面板承接：表若还在，不能仍只说 kept-legacy", async () => {
    const table = await loadMigratedTable();
    if (!table) return;
    const entry = table.find((item) => /批次列表/.test(item.capability));
    expect(entry, "迁移表里没有批次列表条目").toBeTruthy();
    expect(
      entry!.status,
      "批次列表与同批批准已在任务面板真实可用，迁移表仍标为旧链保留（误导后续删除判断）",
    ).toBe("migrated");
  });
});