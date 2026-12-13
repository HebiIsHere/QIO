/**
 * QIO 0.38 第一阶段 · 待答问题刷新（子智能体 5）集成测试共享夹具。
 *
 * 真实性边界（任务书 §五.4）：
 * - **真实**：App.vue、Pinia 的 events / questions store、stores/restore.ts 的恢复协议、
 *   其余真实 store（session / approvals / modalArbiter…）与真实的 App 模板渲染；
 * - **只替换**：SSE 事件传输（connectEvents）、外部 HTTP（services/api、services/questions
 *   的 fetch/submit/decline/retry）、启动握手与与场景无关的壳级 store（ui / onboarding /
 *   security / modelPack）—— 与现有 questions-app-autopen.spec.ts 不同，这里**不替换**
 *   events store：双入口与恢复期补读只有用真实 events store 才测得到。
 *
 * 事件注入沿用 stores/__tests__/eventBufferOverflow.test.ts 的思路（可控 onEvent 回调 +
 * 受控 Promise），但这里补上「真实 App 挂载」和「真实计时」。
 */
import { vi, type Mock } from "vitest";
import type { Pinia } from "pinia";
import type { Router } from "vue-router";
import type { VueWrapper } from "@vue/test-utils";
import type { QuestionGroupView } from "../../services/questions";
import type { PendingQuestionsView } from "../../services/questions";

/* ---------------------------------------------------------------- transport */

export interface InjectedEvent {
  id: string;
  ts: string;
  type: string;
  data: Record<string, unknown>;
}

export interface EventTransportState {
  onEvent: ((event: InjectedEvent) => void) | null;
  handle: { onopen: (() => void) | null; onerror: (() => void) | null; close: () => void } | null;
  connectCount: number;
}

/** 真实 events store 调用 connectEvents() 时拿到的传输句柄（测试可 open / 断线 / 注入）。 */
export const transport: EventTransportState = { onEvent: null, handle: null, connectCount: 0 };

export function resetTransport(): void {
  transport.onEvent = null;
  transport.handle = null;
  transport.connectCount = 0;
}

/** vi.mock("../services/events", ...) 的工厂实现。 */
export function eventsServiceMock() {
  return {
    connectEvents: (onEvent: (event: InjectedEvent) => void) => {
      transport.onEvent = onEvent;
      transport.connectCount += 1;
      const handle = {
        onopen: null as (() => void) | null,
        onerror: null as (() => void) | null,
        close: () => {
          transport.onEvent = null;
        },
      };
      transport.handle = handle;
      return handle;
    },
    publishTestEvent: async () => undefined,
  };
}

/** 事件流建立（真实 App 的 boot 里 connect() 之后由传输层回调）。 */
export function openStream(): void {
  transport.handle?.onopen?.();
}

/** 事件流断开（SSE onerror）。 */
export function breakStream(): void {
  transport.handle?.onerror?.();
}

let sequence = 0;

/** 注入一条后端事件（与 SSE 推送同形：{id, ts, type, data}）。 */
export function inject(type: string, data: Record<string, unknown> = {}): InjectedEvent {
  sequence += 1;
  const event: InjectedEvent = {
    id: `${type}_${sequence}`,
    ts: new Date(1750000000000 + sequence).toISOString(),
    type,
    data,
  };
  transport.onEvent?.(event);
  return event;
}

/** 连续注入 count 条同类事件（同一 tick，与真实突发一致）。 */
export function injectMany(type: string, count: number, data: Record<string, unknown> = {}): void {
  for (let index = 0; index < count; index += 1) inject(type, { ...data, index });
}

/* ------------------------------------------------------------ pending GET API */

export interface OneShotResponse {
  promise: Promise<unknown>;
  resolve: (value: unknown) => void;
  reject: (error: unknown) => void;
}

/**
 * GET /api/questions/pending 的计数/可控替身。
 *
 * 统计口径与任务书一致：**真实的 pending 读取调用次数**（按调用计，不按 HTTP 层重试计），
 * inFlight / maxInFlight 用来验证「串行补读、最大并发 1」。
 */
export const pendingApi = {
  calls: 0,
  inFlight: 0,
  maxInFlight: 0,
  /** 默认响应（每次未命中一次性响应时使用）。 */
  defaultValue: null as unknown,
  /** 一次性响应队列（按调用顺序消费）。 */
  oneShots: [] as Array<() => Promise<unknown>>,
  /** 调用时间线（真实 performance.now），用于测量事件到稳定的真实耗时。 */
  timeline: [] as Array<{ kind: "start" | "end"; at: number }>,
  reset(): void {
    this.calls = 0;
    this.inFlight = 0;
    this.maxInFlight = 0;
    this.oneShots = [];
    this.timeline = [];
  },
  setValue(value: unknown): void {
    this.defaultValue = value;
  },
  /** 排队一次受控响应：下一次读取用它（测试手动 resolve / reject）。 */
  deferOneShot(): OneShotResponse {
    let resolve!: (value: unknown) => void;
    let reject!: (error: unknown) => void;
    const promise = new Promise<unknown>((resolveFn, rejectFn) => {
      resolve = resolveFn;
      reject = rejectFn;
    });
    this.oneShots.push(() => promise);
    return { promise, resolve, reject };
  },
  async fetch(): Promise<unknown> {
    this.calls += 1;
    this.inFlight += 1;
    this.maxInFlight = Math.max(this.maxInFlight, this.inFlight);
    this.timeline.push({ kind: "start", at: performance.now() });
    try {
      const oneShot = this.oneShots.shift();
      return oneShot ? await oneShot() : this.defaultValue;
    } finally {
      this.inFlight -= 1;
      this.timeline.push({ kind: "end", at: performance.now() });
    }
  },
};

type QuestionWriteMock = Mock<(...args: unknown[]) => Promise<unknown>>;

export interface QuestionWriteApi {
  submit: QuestionWriteMock;
  decline: QuestionWriteMock;
  retry: QuestionWriteMock;
  reset(): void;
}

const notConfigured = (name: string) =>
  async (..._args: unknown[]): Promise<unknown> => {
    throw new Error(`${name} 未配置`);
  };

export const writeApi: QuestionWriteApi = {
  submit: vi.fn(notConfigured("submitQuestionAnswers")),
  decline: vi.fn(notConfigured("declineQuestionGroup")),
  retry: vi.fn(notConfigured("retryQuestionContinuation")),
  reset(): void {
    this.submit.mockReset();
    this.decline.mockReset();
    this.retry.mockReset();
    this.submit.mockImplementation(notConfigured("submitQuestionAnswers"));
    this.decline.mockImplementation(notConfigured("declineQuestionGroup"));
    this.retry.mockImplementation(notConfigured("retryQuestionContinuation"));
  },
};

/* ------------------------------------------------------------ runtime state API */

export interface RuntimeApiState {
  calls: number;
  /** getRuntimeState 的响应工厂：默认给一份干净快照。 */
  handler: () => Promise<unknown>;
  reset(): void;
  fetch(): Promise<unknown>;
}

export const runtimeApi: RuntimeApiState = {
  calls: 0,
  handler: () => Promise.resolve(runtimeState()),
  reset(): void {
    this.calls = 0;
    this.handler = () => Promise.resolve(runtimeState());
  },
  fetch(): Promise<unknown> {
    this.calls += 1;
    return this.handler();
  },
};

/** GET /api/runtime/state 的权威快照（形状与 eventBufferOverflow.test.ts 一致）。 */
export function runtimeState(): Record<string, unknown> {
  return {
    instance_id: "inst_test",
    revision: 1,
    turn_queue: { instance_id: "inst_test", revision: 1, running: null, queued: [], cancelled: [] },
    approvals: [],
    tasks: [],
    tools: [],
    narratives: [],
    turn_facts: [],
  };
}

/** vi.mock("../services/api", ...) 的工厂实现。 */
export function apiServiceMock() {
  return {
    api: {
      getRuntimeState: () => runtimeApi.fetch(),
      getDevTasks: async () => ({ tasks: [] }),
      listDevAuthorizations: async () => ({ authorizations: [] }),
    },
    request: async () => ({}),
    ApiError: class ApiError extends Error {
      status = 0;
      body: unknown = null;
    },
  };
}

/**
 * 让**下一次** GET /api/runtime/state 挂住，之后的读取恢复默认响应。
 * 用于「同步进行中」注入事件（恢复期缓冲 / 淘汰场景）。
 */
export interface HeldRuntimeState {
  /** 让挂住的那次读取成功返回权威快照。 */
  release: () => void;
  /** 让挂住的那次读取失败（模拟恢复轮失败）。 */
  fail: (error?: unknown) => void;
  releaseCount: () => number;
}

export function holdNextRuntimeState(): HeldRuntimeState {
  const original = runtimeApi.handler;
  let release: (() => void) | null = null;
  let fail: ((error?: unknown) => void) | null = null;
  let released = 0;
  let used = false;
  runtimeApi.handler = () => {
    if (used) return original();
    used = true;
    return new Promise<unknown>((resolve, reject) => {
      release = () => {
        released += 1;
        resolve(runtimeState());
      };
      fail = (error?: unknown) => {
        released += 1;
        reject(error ?? new Error("runtime state unavailable"));
      };
    });
  };
  return {
    release: () => release?.(),
    fail: (error?: unknown) => fail?.(error),
    releaseCount: () => released,
  };
}

/**
 * 只接事件层、不挂 App（双入口对照）：真实 events / questions store + 真实 Pinia，
 * 用同一个传输注入同一条事件，测「事件分发处自己」会发起几次 pending 读取。
 */
export async function mountEventStoreOnly(): Promise<{
  events: Awaited<ReturnType<typeof import("../../stores/events").useEventStore>>;
  questions: Awaited<ReturnType<typeof import("../../stores/questions").useQuestionsStore>>;
}> {
  const { createPinia, setActivePinia } = await import("pinia");
  setActivePinia(createPinia());
  const { useEventStore } = await import("../../stores/events");
  const { useQuestionsStore } = await import("../../stores/questions");
  const events = useEventStore();
  events.connect();
  return { events, questions: useQuestionsStore() };
}

/* ------------------------------------------------------------------ fixtures */

/** 一组待答（契约 §8 的 public 形状）。 */
export function questionGroup(over: Partial<QuestionGroupView> = {}): QuestionGroupView {
  return {
    questionGroupId: "qgrp_1",
    turnId: "turn_1",
    topicId: "topic_1",
    mode: "normal",
    delivery: "chat",
    boardId: "",
    submissionId: "",
    intro: "还差一个信息",
    questions: [{ questionId: "q1", kind: "text", prompt: "项目叫什么" }],
    answers: [],
    state: "waiting",
    continuation: { state: "none", turnId: "", code: "", reason: "" },
    canRetryContinuation: false,
    createdAt: "2026-12-14T00:00:00Z",
    updatedAt: "2026-12-14T00:00:00Z",
    answeredAt: "",
    declinedAt: "",
    ...over,
  };
}

/** GET /api/questions/pending 的空待答响应。 */
export function emptyPending(revision = 0): PendingQuestionsView {
  return { ok: true, pending: null, retryable: null, revision };
}

/** GET /api/questions/pending 的待答响应。 */
export function waitingPending(
  group: QuestionGroupView = questionGroup(),
  revision = 1,
): PendingQuestionsView {
  return { ok: true, pending: group, retryable: null, revision };
}

/* -------------------------------------------------------------------- timing */

/** 真实计时等待（退款：用真实 setTimeout，不用虚拟定时器推进量冒充延迟）。 */
export function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** 把微任务与 Vue 更新轮次推干净（真实延时 0ms，让 watcher/nextTick 有机会跑）。 */
export async function flushAll(rounds = 6): Promise<void> {
  const { flushPromises } = await import("@vue/test-utils");
  for (let index = 0; index < rounds; index += 1) {
    await flushPromises();
    await sleep(0);
  }
  await flushPromises();
}

/** 轮询直到条件成立，返回真实耗时（毫秒）。 */
export async function until(
  check: () => boolean,
  label: string,
  timeoutMs = 4000,
): Promise<number> {
  const started = performance.now();
  while (performance.now() - started < timeoutMs) {
    await flushAll(1);
    if (check()) return performance.now() - started;
    await sleep(1);
  }
  throw new Error(`等待${label}超时（${timeoutMs}ms）`);
}

/**
 * 事件到「最终状态稳定」的真实耗时：
 * 从 afterInject 里的时间点（调用方传入）到最后一次 pending 读取结束；
 * 没有读取时返回 0。quietMs 只用来确认没有后续读取，不计入返回值的声称之外。
 */
export function lastResolvedElapsed(startedAt: number): number {
  const ends = pendingApi.timeline.filter((item) => item.kind === "end");
  if (!ends.length) return 0;
  return Math.max(0, ends[ends.length - 1].at - startedAt);
}

/** 等最后一次 pending 读取结束、且事件循环安静下来（真实计时）。 */
export async function settlePending(quietMs = 25, timeoutMs = 4000): Promise<void> {
  const { useQuestionsStore } = await import("../../stores/questions");
  const questions = useQuestionsStore();
  const started = performance.now();
  let lastCalls = pendingApi.calls;
  let lastChange = performance.now();
  while (performance.now() - started < timeoutMs) {
    await flushAll(1);
    if (pendingApi.calls !== lastCalls) {
      lastCalls = pendingApi.calls;
      lastChange = performance.now();
    }
    const idle = pendingApi.inFlight === 0 && !questions.refreshing;
    if (idle && performance.now() - lastChange >= quietMs) return;
    await sleep(1);
  }
}

/* --------------------------------------------------------------------- mount */

export interface MountedApp {
  wrapper: VueWrapper;
  pinia: Pinia;
  router: Router;
}

/**
 * 挂载**真实 App**（真实 Pinia；events / questions / session / approvals / restore 全真实）。
 *
 * 只传 RouterView 与场景无关的壳级组件桩；AskUserModal 保持真实（自动打开与仲裁
 * 需要它把弹窗注册进 modalArbiter）。
 */
export async function mountQuestionsApp(): Promise<MountedApp> {
  const { createPinia, setActivePinia } = await import("pinia");
  const { createRouter, createMemoryHistory } = await import("vue-router");
  const { mount } = await import("@vue/test-utils");
  const App = (await import("../../App.vue")).default;

  const pinia = createPinia();
  setActivePinia(pinia);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "conversation", component: { template: "<div />" } },
      { path: "/interactive", name: "interactive", component: { template: "<div />" } },
    ],
  });
  await router.push("/");
  await router.isReady();
  const wrapper = mount(App as never, {
    global: {
      plugins: [pinia, router],
      stubs: {
        RouterView: true,
        NonChatApprovalEntry: true,
        DevTaskEntry: true,
        WindowChrome: true,
        QTipLayer: true,
        GlobalFeedbackHost: true,
        SetupIncompleteNotice: true,
        OnboardingWizard: true,
        ResetApplicationDialog: true,
        UnifiedApprovalLayer: true,
      },
    },
  });
  await flushAll();
  return { wrapper, pinia, router };
}

/** 启动 + 首连稳定（boot 完成、事件流 onopen、启动读取落地），然后把计数清零。 */
export async function bootStable(): Promise<void> {
  await flushAll();
  openStream();
  await flushAll();
  await settlePending(20);
  pendingApi.reset();
  runtimeApi.reset();
}

/* ------------------------------------------------------------- final snapshot */

export interface QuestionsSnapshot {
  calls: number;
  maxInFlight: number;
  pendingGroupId: string;
  visible: boolean;
  expanded: boolean;
  collapsed: boolean;
  dismissedGroupId: string;
  blocked: boolean;
  lastError: string | null;
}

/** 读取最终 UI 状态（组 ID + 显示状态 + 门禁）。 */
export async function snapshotQuestions(): Promise<QuestionsSnapshot> {
  const { useQuestionsStore } = await import("../../stores/questions");
  const questions = useQuestionsStore();
  return {
    calls: pendingApi.calls,
    maxInFlight: pendingApi.maxInFlight,
    pendingGroupId: String(questions.pending?.questionGroupId ?? ""),
    visible: questions.visible,
    expanded: questions.expanded,
    collapsed: questions.collapsed,
    dismissedGroupId: questions.dismissedGroupId,
    blocked: questions.canSend === false,
    lastError: questions.lastError,
  };
}