/**
 * R29-C 定向测试（页面接线）：批准前登记 → 权威事件 → 转场覆盖层 → 等目标板回读 → 收口。
 *
 * 本轮只钉真实接线，不测 D 的动效实现（组件用替身，契约 §5 的 props/emits）：
 * 1) 批准：decideTopic 在既有 POST /respond **之前**登记；拒绝调用 cancel、不登记；
 * 2) 转场期间板面 / 工具栏 / 输入不可交互（inert + aria-busy + data-switch-phase），
 *    原审批入口（UnifiedApprovalLayer）保持挂载；
 * 3) 完成：先等 store 的真实目标板加载（bindToTopic 契约方法），成功才结束并恢复焦点；
 * 4) 失败：停在目标话题，显示真实原因与重试；不把旧板当新板；
 * 5) 话题变化：来自已登记转场就等转场，否则走 bindToTopic；
 * 6) 更高代次 / 离开 / 缩窗 / 断线：清掉覆盖层；
 * 7) 没有 D 的组件时就地降级为即时切换（仍要等真实目标板加载）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { defineComponent, h, nextTick } from "vue";
import InteractiveView from "../InteractiveView.vue";
import { api } from "../../services/api";
import { useApprovalsStore } from "../../stores/approvals";
import { useUnifiedApprovalsStore } from "../../stores/unifiedApprovals";
import { useSessionStore } from "../../stores/session";
import { useInteractiveStore } from "../../stores/interactive";
import { setBoardTransitionRenderer, useBoardSwitchStore } from "../../stores/boardSwitch";
import { emptyState } from "../../interactive/board";

/* ── 归档替身：只保留契约 §5 的 props / emits ───────────────────────────── */

const TransitionStub = defineComponent({
  name: "BoardTopicTransition",
  props: {
    run: { type: Object, default: null },
    sourceEl: { type: Object, default: null },
    targetTitle: { type: String, default: "" },
  },
  emits: ["complete", "cancel", "phase"],
  setup() {
    return () => h("div", { "data-test": "board-topic-transition" });
  },
});

/* ── 页面子组件替身：真实接线在 InteractiveView.vue ─────────────────────── */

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

interface TopicBoardDoubles {
  topicId?: string | null;
  bindToTopic?: (topicId: string) => Promise<unknown> | unknown;
}

type InteractiveStore = ReturnType<typeof useInteractiveStore> & TopicBoardDoubles;

interface PageHarness {
  wrapper: VueWrapper;
  store: InteractiveStore;
  session: ReturnType<typeof useSessionStore>;
  boardSwitch: ReturnType<typeof useBoardSwitchStore>;
}

function mountPage(options: { withTransition?: boolean } = {}): PageHarness {
  if (options.withTransition) setBoardTransitionRenderer(TransitionStub);
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useInteractiveStore() as InteractiveStore;
  store.board = emptyState("b1");
  store.topicId = "t1";
  store.load = vi.fn(async () => true) as never;
  store.disposePageRuntime = vi.fn() as never;
  store.bindToTopic = vi.fn(async (topicId: string) => {
    // A 的契约语义：解析并选中目标话题的板面，真实回读 topicId
    store.topicId = topicId;
    store.board = emptyState("b1");
    return true;
  }) as never;
  const session = useSessionStore();
  session.currentTopicId = "t1";
  session.topicName = "来源话题";
  const boardSwitch = useBoardSwitchStore();
  const wrapper = mount(InteractiveView, {
    attachTo: document.body,
    global: { plugins: [pinia], stubs: stubs as never },
  });
  return { wrapper, store, session, boardSwitch };
}

function startRun(boardSwitch: ReturnType<typeof useBoardSwitchStore>, over: Record<string, unknown> = {}) {
  boardSwitch.registerApproval({
    approvalId: "ap-1",
    operationId: "op-1",
    paramVersion: 1,
    turnId: "turn-1",
    fromTopicId: "t1",
    fromBoardId: "b1",
    targetTopicId: "t2",
    baseNavVersion: 7,
    targetTitle: "目标话题",
    ...over,
  } as never);
  return boardSwitch.consumeAuthority({
    origin: "topic_operation",
    operation_id: "op-1",
    param_version: 1,
    turn_id: "turn-1",
    topic_id: String(over.targetTopicId ?? "t2"),
    nav_version: 8,
    instance_id: "inst-1",
    seq: 1,
  } as never);
}

function topicRow(over: Record<string, unknown> = {}) {
  return {
    approval_id: "ap-1",
    kind: "topic_switch",
    payload: {
      action: "switch",
      turn_id: "turn-1",
      from_topic_id: "t1",
      from_topic_name: "来源话题",
      operation_id: "op-1",
      param_version: 1,
      base_nav_version: 7,
      target_topic_id: "t2",
      target_topic_name: "目标话题",
      reason: "这段内容更像目标话题",
    },
    turnId: "turn-1",
    ...over,
  };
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

/* ────────────────────────────────────────────────────────────────────────── */

describe("R29-C · 批准前登记（store 的唯一决定入口）", () => {
  it("批准：在既有 POST /respond 之前登记这次切换的真实身份", async () => {
    setActivePinia(createPinia());
    const approvals = useApprovalsStore();
    const unified = useUnifiedApprovalsStore();
    const boardSwitch = useBoardSwitchStore();
    approvals.queue.push(topicRow() as never);

    let pendingAtPost: Record<string, unknown> | null = null;
    const post = vi.spyOn(api, "respondTopicApproval").mockImplementation(async () => {
      pendingAtPost = boardSwitch.pending ? { ...boardSwitch.pending } : null;
      return { ok: true } as never;
    });

    const ok = await unified.decideTopic("topic:ap-1", { decision: "approve" });

    expect(ok).toBe(true);
    expect(post).toHaveBeenCalledTimes(1);
    expect(pendingAtPost).toMatchObject({
      approvalId: "ap-1",
      operationId: "op-1",
      paramVersion: 1,
      turnId: "turn-1",
      fromTopicId: "t1",
      fromBoardId: "",
      toTopicId: "t2",
    });
    expect(boardSwitch.phase).toBe("awaiting-authority");
  });

  it("新建话题：目标话题为空、新名称来自 payload（不伪造 topic id）", async () => {
    setActivePinia(createPinia());
    const approvals = useApprovalsStore();
    const unified = useUnifiedApprovalsStore();
    const boardSwitch = useBoardSwitchStore();
    approvals.queue.push(
      topicRow({
        approval_id: "ap-2",
        kind: "topic_create",
        payload: {
          action: "create",
          turn_id: "turn-1",
          from_topic_id: "t1",
          from_topic_name: "来源话题",
          operation_id: "op-2",
          param_version: 1,
          base_nav_version: 7,
          new_name: "新话题",
        },
      }) as never,
    );

    let pendingAtPost: Record<string, unknown> | null = null;
    vi.spyOn(api, "respondTopicApproval").mockImplementation(async () => {
      pendingAtPost = boardSwitch.pending ? { ...boardSwitch.pending } : null;
      return { ok: true } as never;
    });

    const ok = await unified.decideTopic("topic:ap-2", { decision: "approve", edits: { name: "新话题" } });

    expect(ok).toBe(true);
    expect(pendingAtPost).toMatchObject({ approvalId: "ap-2", toTopicId: "", targetTitle: "新话题" });
  });

  it("拒绝：调用 cancel、不登记、不启动转场", async () => {
    setActivePinia(createPinia());
    const approvals = useApprovalsStore();
    const unified = useUnifiedApprovalsStore();
    const boardSwitch = useBoardSwitchStore();
    approvals.queue.push(topicRow() as never);
    // 上一次（双击/重开）残留的等待也随拒绝清掉
    boardSwitch.registerApproval({
      approvalId: "ap-1",
      operationId: "op-1",
      paramVersion: 1,
      turnId: "turn-1",
      fromTopicId: "t1",
      fromBoardId: "b1",
      targetTopicId: "t2",
      baseNavVersion: 7,
    } as never);

    let pendingAtPost: Record<string, unknown> | null = { stale: true };
    const post = vi.spyOn(api, "respondTopicApproval").mockImplementation(async () => {
      pendingAtPost = boardSwitch.pending ? { ...boardSwitch.pending } : null;
      return { ok: true } as never;
    });

    const ok = await unified.decideTopic("topic:ap-1", { decision: "reject" });

    expect(ok).toBe(true);
    expect(post).toHaveBeenCalledTimes(1);
    expect(pendingAtPost).toBeNull();
    expect(boardSwitch.phase).toBe("idle");
  });

  it("失败恢复：提交失败清掉等待，申请保留可重试（不留下半条转场）", async () => {
    setActivePinia(createPinia());
    const approvals = useApprovalsStore();
    const unified = useUnifiedApprovalsStore();
    const boardSwitch = useBoardSwitchStore();
    approvals.queue.push(topicRow() as never);
    vi.spyOn(api, "respondTopicApproval").mockRejectedValue(new Error("网络中断"));

    const ok = await unified.decideTopic("topic:ap-1", { decision: "approve" });

    expect(ok).toBe(false);
    expect(boardSwitch.pending).toBeNull();
    expect(approvals.queue.some((row) => row.approval_id === "ap-1")).toBe(true);
    expect(unified.submitError).not.toBe("");
  });
});

describe("R29-C · 互动页：权威事件之后的转场接线", () => {
  it("覆盖层只在权威匹配后出现，来源/目标都是 [data-im=interactive-stage]", async () => {
    const { wrapper, boardSwitch } = mountPage({ withTransition: true });
    mounted = wrapper;
    await flushPromises();
    expect(wrapper.find('[data-test="board-topic-transition"]').exists()).toBe(false);

    // 登记但还没有权威事件：不播放
    boardSwitch.registerApproval({
      approvalId: "ap-1",
      operationId: "op-1",
      paramVersion: 1,
      turnId: "turn-1",
      fromTopicId: "t1",
      fromBoardId: "b1",
      targetTopicId: "t2",
      baseNavVersion: 7,
      targetTitle: "目标话题",
    } as never);
    await nextTick();
    expect(wrapper.find('[data-test="board-topic-transition"]').exists()).toBe(false);

    startRun(boardSwitch);
    await nextTick();

    const overlay = wrapper.findComponent(TransitionStub);
    expect(overlay.exists()).toBe(true);
    const stage = wrapper.find('[data-im="interactive-stage"]');
    expect(overlay.props("sourceEl")).toBe(stage.element);
    expect(overlay.props("targetTitle")).toBe("目标话题");
    expect((overlay.props("run") as { toTopicId: string }).toTopicId).toBe("t2");
  });

  it("转场期间：板面 / 工具栏 / 输入 inert，aria-busy 与阶段可见，审批入口不被拆掉", async () => {
    const { wrapper, boardSwitch } = mountPage({ withTransition: true });
    mounted = wrapper;
    await flushPromises();
    startRun(boardSwitch);
    await nextTick();

    const stage = wrapper.find('[data-im="interactive-stage"]');
    expect(stage.attributes("aria-busy")).toBe("true");
    expect(stage.attributes("data-switch-phase")).toBe("compressing");
    expect(wrapper.find('[data-stub="board-canvas"]').element.hasAttribute("inert")).toBe(true);
    expect(wrapper.find('[data-im="floating-chat"]').element.hasAttribute("inert")).toBe(true);
    expect(wrapper.find('[data-stub="BoardToolbar"]').element.hasAttribute("inert")).toBe(true);
    // 原审批入口仍挂载（不因转场被拆）
    expect(wrapper.findComponent({ name: "UnifiedApprovalLayer" }).exists()).toBe(true);

    wrapper.findComponent(TransitionStub).vm.$emit("phase", "rotating");
    await nextTick();
    expect(stage.attributes("data-switch-phase")).toBe("rotating");
    expect(boardSwitch.phase).toBe("rotating");
  });

  it("完成：先等真实目标板加载成功才结束，并把焦点还给输入框", async () => {
    const { wrapper, store, boardSwitch } = mountPage({ withTransition: true });
    mounted = wrapper;
    await flushPromises();
    startRun(boardSwitch);
    await nextTick();

    // R29 §5：权威结果一进来就先预加载目标板（旧板仍由覆盖层呈现）
    expect(store.bindToTopic).toHaveBeenCalledWith("t2");
    (store.bindToTopic as ReturnType<typeof vi.fn>).mockClear();
    wrapper.findComponent(TransitionStub).vm.$emit("complete");
    await flushPromises();
    await nextTick();

    expect(store.topicId).toBe("t2");
    expect(boardSwitch.activeRun).toBeNull();
    expect(boardSwitch.phase).toBe("idle");
    expect(document.activeElement).toBe(wrapper.find('[data-test="composer-input"]').element);
  });

  it("目标板没加载出来：留在目标话题、给真实重试，不把旧板当新板", async () => {
    const { wrapper, store, boardSwitch } = mountPage({ withTransition: true });
    mounted = wrapper;
    await flushPromises();
    // A 的绑定失败：预加载就失败，topicId 仍是来源话题
    const bind = store.bindToTopic as ReturnType<typeof vi.fn>;
    bind.mockImplementation(async () => false);
    startRun(boardSwitch);
    await nextTick();
    wrapper.findComponent(TransitionStub).vm.$emit("complete");
    await flushPromises();
    await nextTick();

    expect(boardSwitch.activeRun?.toTopicId).toBe("t2");
    expect(store.topicId).toBe("t1");
    expect(wrapper.find('[data-im="board-switch-status"]').text()).toContain("没有加载");

    // 重试：真实绑定成功后才收口
    bind.mockImplementation(async (topicId: string) => {
      store.topicId = topicId;
      store.board = emptyState("b1");
      return true;
    });
    await wrapper.find('[data-im="board-switch-retry"]').trigger("click");
    await flushPromises();
    await nextTick();

    expect(store.topicId).toBe("t2");
    expect(boardSwitch.activeRun).toBeNull();
    expect(boardSwitch.phase).toBe("idle");
  });

  it("话题变化：来自已登记的转场就等转场，不重复 bindToTopic；否则走契约绑定", async () => {
    const { wrapper, store, session, boardSwitch } = mountPage({ withTransition: true });
    mounted = wrapper;
    await flushPromises();
    const bind = store.bindToTopic as ReturnType<typeof vi.fn>;

    startRun(boardSwitch);
    await nextTick();
    bind.mockClear();
    session.currentTopicId = "t2";
    await nextTick();
    expect(bind).not.toHaveBeenCalled();
    expect(boardSwitch.activeRun).not.toBeNull();

    // 别的目标：不是这次转场，正常绑定
    session.currentTopicId = "t3";
    await nextTick();
    expect(bind).toHaveBeenCalledWith("t3");
  });

  it("更高代次的新导航 / 离开页面：清掉覆盖层，导航仍以 session 为准", async () => {
    const { wrapper, session, boardSwitch } = mountPage({ withTransition: true });
    mounted = wrapper;
    await flushPromises();
    startRun(boardSwitch);
    await nextTick();
    expect(wrapper.find('[data-test="board-topic-transition"]').exists()).toBe(true);

    session.currentTopicId = "t9";
    await nextTick();
    expect(boardSwitch.activeRun).toBeNull();
    expect(boardSwitch.phase).toBe("idle");
    expect(wrapper.find('[data-test="board-topic-transition"]').exists()).toBe(false);

    // 再起一次，离开页面时也要清
    startRun(boardSwitch);
    await nextTick();
    wrapper.unmount();
    mounted = null;
    expect(boardSwitch.activeRun).toBeNull();
    expect(boardSwitch.phase).toBe("idle");
  });

  it("缩窗 / 断线：清掉覆盖层与等待", async () => {
    const { wrapper, boardSwitch } = mountPage({ withTransition: true });
    mounted = wrapper;
    await flushPromises();
    startRun(boardSwitch);
    await nextTick();
    window.dispatchEvent(new Event("resize"));
    await nextTick();
    expect(boardSwitch.activeRun).toBeNull();

    startRun(boardSwitch);
    await nextTick();
    window.dispatchEvent(new Event("offline"));
    await nextTick();
    expect(boardSwitch.activeRun).toBeNull();
    expect(wrapper.find('[data-test="board-topic-transition"]').exists()).toBe(false);
  });

  it("动效被取消但导航已落在目标话题：不播放，但目标板仍绑定（不留在旧板）", async () => {
    const { wrapper, store, session, boardSwitch } = mountPage({ withTransition: true });
    mounted = wrapper;
    await flushPromises();
    startRun(boardSwitch);
    await nextTick();
    session.currentTopicId = "t2";
    await nextTick();
    // 预加载已经读了目标板（数据层换板，旧板仍由覆盖层挡住）
    expect(store.topicId).toBe("t2");

    wrapper.findComponent(TransitionStub).vm.$emit("cancel", "reduced_motion");
    await flushPromises();
    await nextTick();

    expect(boardSwitch.activeRun).toBeNull();
    expect(wrapper.find('[data-test="board-topic-transition"]').exists()).toBe(false);
    expect(store.topicId).toBe("t2");
  });

  it("没有 D 的组件时就地降级：仍等真实目标板加载成功才收口", async () => {
    const { wrapper, store, boardSwitch } = mountPage();
    mounted = wrapper;
    await flushPromises();
    expect(wrapper.find('[data-test="board-topic-transition"]').exists()).toBe(false);

    startRun(boardSwitch);
    await flushPromises();
    await nextTick();

    expect(store.bindToTopic).toHaveBeenCalledWith("t2");
    expect(boardSwitch.activeRun).toBeNull();
    expect(boardSwitch.phase).toBe("idle");
  });
});
