/**
 * R29 × UI 合并定向测试：**展开前核对的是真实绑定并已渲染的目标板**。
 *
 * 空板 / 与来源板布局相同的话题没有「卡片数量或内容变化」可比较：
 * 页面必须把 store 真实回读的话题 / 板面身份标在舞台上，D 的转场组件据此
 * 认对目标板；目标板未真的绑定并渲染完成时，targetReady 门不得放行。
 *
 * 本文件只钉页面侧接线（store 回读 + 舞台身份 + 渲染等待），不复制 D 的动效实现。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { defineComponent, h, nextTick } from "vue";
import InteractiveView from "../InteractiveView.vue";
import { useSessionStore } from "../../stores/session";
import { useInteractiveStore } from "../../stores/interactive";
import { setBoardTransitionRenderer, useBoardSwitchStore } from "../../stores/boardSwitch";
import { emptyState } from "../../interactive/board";

const TransitionStub = defineComponent({
  name: "BoardTopicTransition",
  props: {
    run: { type: Object, default: null },
    sourceEl: { type: Object, default: null },
    targetTitle: { type: String, default: "" },
    targetReady: { type: Function, default: null },
  },
  emits: ["complete", "cancel", "phase"],
  setup() {
    return () => h("div", { "data-test": "board-topic-transition" });
  },
});

const WorkspaceStub = defineComponent({
  name: "InteractiveWorkspace",
  setup(_props, { slots }) {
    return () => h("div", { "data-stub": "workspace" }, [slots.board?.(), slots.bookmarks?.()]);
  },
});

const BoardCanvasStub = defineComponent({
  name: "BoardCanvas",
  setup(_props, { slots }) {
    return () =>
      h("div", { "data-stub": "board-canvas" }, [
        slots.overlay ? slots.overlay({ scale: 1, width: 2400, height: 1600 }) : null,
        slots["screen-overlay"]
          ? slots["screen-overlay"]({
              view: { x: 0, y: 0, scale: 1 },
              scale: 1,
              width: 2400,
              height: 1600,
              cards: [],
            })
          : null,
      ]);
  },
});

const ConversationStub = defineComponent({
  name: "InteractiveConversation",
  props: {
    expanded: { type: Boolean, default: false },
    binding: { type: Object, default: null },
    maxHeight: { type: Number, default: 0 },
    autoCollapseOnBoardAction: { type: Boolean, default: false },
    extraEntries: { type: Array, default: () => [] },
  },
  emits: ["update:expanded"],
  setup(_props, { slots }) {
    return () =>
      h("div", { "data-stub": "conversation" }, [
        h("button", { type: "button", "data-ic-toggle": "", "aria-label": "展开对话" }, "对话"),
        h("div", { "data-ic-composer": "" }, [h("textarea", { "data-test": "composer-input" })]),
        slots.toolbar ? slots.toolbar() : null,
      ]);
  },
});

const PassthroughStub = (name: string) =>
  defineComponent({
    name,
    setup(_props, { slots }) {
      return () => h("div", { "data-stub": name }, [slots.default ? slots.default() : null]);
    },
  });

const stubs = {
  InteractiveWorkspace: WorkspaceStub,
  BoardCanvas: BoardCanvasStub,
  InteractiveConversation: ConversationStub,
  InteractiveChromeTools: true,
  UnifiedApprovalLayer: PassthroughStub("UnifiedApprovalLayer"),
  ImpactConfirmLayer: true,
  IntentLayer: true,
  InteractiveBookmarks: true,
  BoardToolbar: PassthroughStub("BoardToolbar"),
  ConversationModeSwitch: true,
  ExecutionRecordPanel: true,
  TaskCenterPanel: true,
  RecoveryPanel: true,
  SaveFailureBanner: true,
};

type BindFn = (topicId: string) => Promise<boolean>;

function mountPage(): {
  wrapper: VueWrapper;
  store: ReturnType<typeof useInteractiveStore>;
  session: ReturnType<typeof useSessionStore>;
  boardSwitch: ReturnType<typeof useBoardSwitchStore>;
  bind: ReturnType<typeof vi.fn<BindFn>>;
} {
  setBoardTransitionRenderer(TransitionStub);
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useInteractiveStore();
  // 来源板是空的：目标板同样为空时，卡片数量 / 内容完全没有可比较的变化。
  store.boardId = "source-board";
  store.board = emptyState("source-board");
  store.topicId = "t1";
  store.load = vi.fn(async () => true) as never;
  store.disposePageRuntime = vi.fn() as never;
  const bind = vi.fn<BindFn>(async (topicId: string) => {
    store.topicId = topicId;
    // t1 = 当前来源板；t2 = 目标板（同样为空，身份只能靠真实绑定而不是内容差异）。
    store.boardId = topicId === "t1" ? "source-board" : "target-board";
    store.board = emptyState(store.boardId);
    return true;
  });
  store.bindToTopic = bind as never;
  const session = useSessionStore();
  session.currentTopicId = "t1";
  session.topicName = "来源话题";
  const boardSwitch = useBoardSwitchStore();
  const wrapper = mount(InteractiveView, {
    attachTo: document.body,
    global: { plugins: [pinia], stubs: stubs as never },
  });
  return { wrapper, store, session, boardSwitch, bind };
}

function startRun(boardSwitch: ReturnType<typeof useBoardSwitchStore>): void {
  boardSwitch.registerApproval({
    approvalId: "ap-1",
    operationId: "op-1",
    paramVersion: 1,
    turnId: "turn-1",
    fromTopicId: "t1",
    fromBoardId: "source-board",
    targetTopicId: "t2",
    baseNavVersion: 7,
    targetTitle: "目标话题",
  } as never);
  boardSwitch.consumeAuthority({
    origin: "topic_operation",
    operation_id: "op-1",
    param_version: 1,
    turn_id: "turn-1",
    topic_id: "t2",
    nav_version: 8,
    instance_id: "inst-1",
    seq: 1,
  } as never);
}

function stage(wrapper: VueWrapper) {
  return wrapper.find('[data-im="interactive-stage"]');
}

let mounted: VueWrapper | null = null;

beforeEach(() => {
  localStorage.clear();
  setBoardTransitionRenderer(null);
});

afterEach(() => {
  mounted?.unmount();
  mounted = null;
  setBoardTransitionRenderer(null);
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

describe("R29 × UI · 展开前的目标板身份", () => {
  it("空板：舞台标出 store 真实回读的话题 / 板面，targetReady 认的是绑定而不是卡片数量", async () => {
    const { wrapper, store, boardSwitch } = mountPage();
    mounted = wrapper;
    await flushPromises();
    await nextTick();

    // 首屏：身份来自 store 的真实回读（t1 / source-board）。
    expect(stage(wrapper).attributes("data-topic-id")).toBe("t1");
    expect(stage(wrapper).attributes("data-board-id")).toBe("source-board");

    startRun(boardSwitch);
    await flushPromises();
    await nextTick();

    // 目标板与来源板都是空板：没有任何卡片数量 / 内容差异可供判断。
    expect(store.board?.cards.filter((card) => !card.deleted)).toHaveLength(0);
    expect(store.topicId).toBe("t2");
    expect(stage(wrapper).attributes("data-topic-id")).toBe("t2");
    expect(stage(wrapper).attributes("data-board-id")).toBe("target-board");

    const overlay = wrapper.findComponent(TransitionStub);
    expect((overlay.props("run") as { toTopicId: string }).toTopicId).toBe("t2");
    const ready = await (overlay.props("targetReady") as () => Promise<boolean>)();
    expect(ready).toBe(true);

    overlay.vm.$emit("complete");
    await flushPromises();
    await nextTick();
    expect(boardSwitch.activeRun).toBeNull();
    expect(boardSwitch.phase).toBe("idle");
  });

  it("目标绑定没有真的落地：身份仍停在来源板，targetReady 不得放行（不把旧板当目标）", async () => {
    const { wrapper, store, boardSwitch, bind } = mountPage();
    mounted = wrapper;
    await flushPromises();
    await nextTick();

    bind.mockImplementation(async () => false);
    startRun(boardSwitch);
    await flushPromises();
    await nextTick();

    expect(store.topicId).toBe("t1");
    expect(stage(wrapper).attributes("data-topic-id")).toBe("t1");
    expect(stage(wrapper).attributes("data-board-id")).toBe("source-board");

    const overlay = wrapper.findComponent(TransitionStub);
    const gate = overlay.props("targetReady") as () => Promise<boolean>;
    await expect(gate()).rejects.toThrow("target-board-not-ready");

    // 失败不会伪造收口：覆盖层仍在，目标仍是这次批准的目标。
    expect(boardSwitch.activeRun?.toTopicId).toBe("t2");
  });

  it("绑定中途换了 topicId 但内容仍是旧板（读取失败）：不能被回读的 topicId 骗过", async () => {
    const { wrapper, store, boardSwitch, bind } = mountPage();
    mounted = wrapper;
    await flushPromises();
    await nextTick();

    bind.mockImplementation(async (topicId: string) => {
      // 复现真实失败路径：selectBoard 先把 topicId 写成目标，load() 失败后内容仍是旧板。
      store.topicId = topicId;
      store.loadError = "目标板读取失败";
      return { ok: false, reason: "目标板读取失败" } as never;
    });
    startRun(boardSwitch);
    await flushPromises();
    await nextTick();

    expect(store.topicId).toBe("t2");
    expect(store.board?.boardId).toBe("source-board");
    // 读取失败：topicId 已经是目标，但舞台不写目标身份（内容仍是旧板）。
    expect(stage(wrapper).attributes("data-topic-id")).toBeUndefined();
    expect(stage(wrapper).attributes("data-board-id")).toBe("source-board");

    const overlay = wrapper.findComponent(TransitionStub);
    const gate = overlay.props("targetReady") as () => Promise<boolean>;
    await expect(gate()).rejects.toThrow("target-board-not-ready");
    expect(boardSwitch.activeRun?.toTopicId).toBe("t2");
  });
});
