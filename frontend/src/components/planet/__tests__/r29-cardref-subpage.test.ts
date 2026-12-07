/**
 * R29-C：管理区「卡片引用」子页标题 + 记忆页暴露面（合并冲突的回归锁）。
 *
 * 守的线：
 * - 子页标题合入 cardref =「卡片引用」，同时保留 UI 分支的 contextTitle / contextCount：
 *   引用预览是**最内一层子页**，有返回按钮、不显示计数（计数只属于待处理 / 整理记录）；
 * - Esc 分层：引用预览层先退回讨论记录（escapeLayer 返回 true），再按才收起管理区；
 * - MemoryTab 只暴露一次且正好四个方法（focusTopicList / restoreAfterCardRef /
 *   dropCardReference / updateCardReference）：合并两次 defineExpose 后不允许再分裂。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import ManagementArea from "../ManagementArea.vue";
import MemoryTab from "../MemoryTab.vue";
import type { TopicDetail, TopicFingerprint } from "../../../services/api";
import type { CardReferenceSummary } from "../../../services/cardReferences";

const mocks = vi.hoisted(() => ({
  apiMock: {
    listTopics: vi.fn<() => Promise<{ topics: TopicFingerprint[] }>>(async () => ({ topics: [] })),
    getTopicDetail: vi.fn<(id: string) => Promise<TopicDetail>>(async () => ({}) as TopicDetail),
    fragmentMessages: vi.fn(async (_id: string, offset = 0, limit = 20) => ({
      fragment_id: _id,
      topic_id: "t1",
      total: 0,
      offset,
      limit,
      messages: [] as {
        id: string;
        role: string;
        content: string;
        content_type: string;
        created_at: string;
        cardRefs?: CardReferenceSummary[];
      }[],
    })),
  },
}));

vi.mock("../../../services/api", () => ({ api: mocks.apiMock }));

/** 引用面板替身：真面板行为在 cardrefs/__tests__ 里，这里只验管理区的层级与标题。 */
const CardReferencePanelStub = {
  emits: ["close", "detached", "rebound"],
  template: `<div data-crp-stub="1"></div>`,
};

const REF: CardReferenceSummary = {
  refId: "ref_1",
  archiveId: "arc_1",
  cardId: "card_1",
  version: 3,
  title: "课程笔记",
  kind: "text",
  availability: "readable",
};

const TOPIC: TopicFingerprint = {
  topic_id: "t1",
  title: "话题 A",
  keywords: [],
  fragment_count: 1,
  last_activity: null,
  summary_preview: null,
};

const DETAIL: TopicDetail = {
  topic_id: "t1",
  name: "话题 A",
  summary: "一句摘要",
  keywords: [],
  last_activity: "2026-09-14T09:00:00Z",
  message_count: 1,
  fragments: [
    { fragment_id: "f1", summary: "最近一段", closed_at: null, created_at: "2026-09-14T07:00:00Z", message_count: 1 },
  ],
  entities: [],
  knowledge: [],
};

function mountArea() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(ManagementArea, {
    props: {},
    attachTo: document.body,
    global: {
      plugins: [pinia],
      stubs: { CardReferencePanel: CardReferencePanelStub },
    },
  });
}

async function openCardRefView(w: ReturnType<typeof mount>) {
  await w.find("[data-topic-id='t1']").trigger("click");
  await flushPromises();
  await w.find(".mt-open-record").trigger("click");
  await flushPromises();
  const chip = w.find("[data-test='memory-card-refs'] .card-ref-chip");
  expect(chip.exists()).toBe(true);
  await chip.trigger("click");
  await flushPromises();
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.apiMock.listTopics.mockResolvedValue({ topics: [TOPIC] });
  mocks.apiMock.getTopicDetail.mockResolvedValue(DETAIL);
  mocks.apiMock.fragmentMessages.mockImplementation(async (id: string, offset = 0, limit = 20) => ({
    fragment_id: id,
    topic_id: "t1",
    total: 1,
    offset,
    limit,
    messages: [
      {
        id: "msg_1",
        role: "user",
        content: "讨论这张卡",
        content_type: "text",
        created_at: "2026-09-14T08:00:00Z",
        cardRefs: [REF],
      },
    ],
  }));
});

describe("管理区：引用预览子页标题", () => {
  it("标题是「卡片引用」，带导航返回但没有计数（保留 UI 的 contextTitle 口径）", async () => {
    const w = mountArea();
    await flushPromises();
    await openCardRefView(w);

    expect(w.attributes("data-view")).toBe("cardref");
    expect(w.find(".ma-context-title").text()).toBe("卡片引用");
    expect(w.find("[data-mp-context-back]").exists()).toBe(true);
    // 计数只属于待处理 / 整理记录：引用预览不重复数字
    expect(w.find("[data-mp-context-count]").exists()).toBe(false);
    w.unmount();
  });

  it("Esc 分层：引用预览先退回讨论记录（不收起管理区），再按才交给父级", async () => {
    const w = mountArea();
    await flushPromises();
    await openCardRefView(w);

    const vm = w.vm as unknown as { escapeLayer: () => boolean };
    expect(vm.escapeLayer()).toBe(true);
    await flushPromises();
    expect(w.attributes("data-view")).toBe("tabs");
    expect(w.attributes("data-tab")).toBe("memory");
    // 讨论记录的现场还在（面板已撤，记录层仍挂着）
    expect(w.find("[data-memory-record]").exists()).toBe(true);

    // 标签页层：Esc 交给父级收起整个管理区
    expect(vm.escapeLayer()).toBe(false);
    w.unmount();
  });
});

describe("记忆页：唯一的 defineExpose（四个方法）", () => {
  function mountMemoryTab() {
    const pinia = createPinia();
    setActivePinia(pinia);
    return mount(MemoryTab, { global: { plugins: [pinia] } });
  }

  it("只暴露四个方法：focusTopicList / restoreAfterCardRef / dropCardReference / updateCardReference", async () => {
    const w = mountMemoryTab();
    await flushPromises();
    const exposed = Object.keys(
      (w.vm as unknown as { $: { exposed: Record<string, unknown> } }).$.exposed ?? {},
    ).sort();
    expect(exposed).toEqual([
      "dropCardReference",
      "focusTopicList",
      "restoreAfterCardRef",
      "updateCardReference",
    ]);
    // 四次合并后的每一个都真的可调用（不是复制粘贴留下的空名）
    for (const name of exposed) {
      expect(typeof (w.vm as unknown as Record<string, unknown>)[name]).toBe("function");
    }
    w.unmount();
  });

  it("引用方法签名可用：移除按 refId、改绑按回执、返回恢复不抛错", async () => {
    const w = mountMemoryTab();
    await flushPromises();
    const vm = w.vm as unknown as {
      focusTopicList: () => boolean;
      restoreAfterCardRef: () => void;
      dropCardReference: (refId: string) => void;
      updateCardReference: (refId: string, reference: CardReferenceSummary) => void;
    };
    expect(typeof vm.focusTopicList()).toBe("boolean");
    expect(() => vm.restoreAfterCardRef()).not.toThrow();
    expect(() => vm.dropCardReference("ref_missing")).not.toThrow();
    expect(() =>
      vm.updateCardReference("ref_missing", { ...REF, version: 5 }),
    ).not.toThrow();
    await nextTick();
    w.unmount();
  });
});
