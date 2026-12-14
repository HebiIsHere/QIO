// QIO 0.38 第一阶段最后一轮 · P1 修复的**相邻对照**（独立于随包四场景）。
//
// 这份文件只验证「覆盖判断」的两条边界，不改动 qio038-resync-order.spec.ts 的任何断言：
//   a) 新变化之后，恢复期里已经有**一次真实读取**（按序重放触发的）开始并完成 →
//      恢复结束时的兜底**不得**再多发一次（总读取数恰好 2，且安静窗口内不出现第 3 次）；
//   b) 变化**之前**发出的旧读取迟到返回旧值 → 不能被当成「已覆盖最新变化」，
//      最终必须再由一次读取（顺序串行、最大并发 1）拿到最新状态，旧结果不得成为终态。
//
// 挂载 / mock / 清理方式与 qio038-resync-recovery.spec.ts、qio038-resync-order.spec.ts 一致：
// 真实 App.vue + 真实 Pinia（events / questions / restore），只替换 SSE 传输与外部 HTTP。
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  bootStable,
  breakStream,
  openStream,
  injectMany,
  holdNextRuntimeState,
  snapshotQuestions,
  until,
  apiServiceMock,
  emptyPending,
  eventsServiceMock,
  flushAll,
  inject,
  mountQuestionsApp,
  pendingApi,
  questionGroup,
  resetTransport,
  runtimeApi,
  settlePending,
  sleep,
  waitingPending,
  writeApi,
  type MountedApp,
} from "./helpers/qio038QuestionsHarness";
import { RESYNC_BUFFER_LIMIT, useEventStore } from "../stores/events";

vi.mock("../services/events", () => eventsServiceMock());
vi.mock("../services/api", () => apiServiceMock());
vi.mock("../services/boot", () => ({
  waitForBackend: async () => ({ base: "http://127.0.0.1:1", token: "" }),
  BOOT_SLOW_MS: 10_000,
}));
vi.mock("../services/reset", () => ({ getResetStatus: async () => ({ pending: false }) }));
vi.mock("../services/backend", () => ({
  resetBackend: () => undefined,
  resolveBackend: async () => ({ base: "http://127.0.0.1:1", token: "" }),
}));
vi.mock("../services/approvalLifecycle", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    getPendingApprovals: async () => [],
    getApprovalHistory: async () => [],
  };
});
vi.mock("../services/recoveryApi", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    fetchRecoveryRecords: async () => ({ records: [], total: 0, truncated: false }),
  };
});
vi.mock("../services/questions", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    fetchPendingQuestions: () => pendingApi.fetch(),
    submitQuestionAnswers: (...args: unknown[]) => writeApi.submit(...args),
    declineQuestionGroup: (...args: unknown[]) => writeApi.decline(...args),
    retryQuestionContinuation: (...args: unknown[]) => writeApi.retry(...args),
  };
});
vi.mock("../stores/ui", () => ({ useUiStore: () => ({ load: async () => undefined }) }));
vi.mock("../stores/onboarding", () => ({
  useOnboardingStore: () => ({
    load: async () => undefined,
    showWizard: false,
    closeForSession: () => undefined,
  }),
}));
vi.mock("../stores/security", () => ({ useSecurityStore: () => ({ load: async () => undefined }) }));
vi.mock("../stores/modelPack", () => ({
  useModelPackStore: () => ({
    subscribe: async () => undefined,
    refresh: async () => undefined,
    ready: false,
    active: false,
    activate: async () => undefined,
  }),
}));

let mounted: MountedApp | null = null;

beforeEach(() => {
  vi.clearAllMocks();
  resetTransport();
  pendingApi.reset();
  pendingApi.setValue(emptyPending(0));
  runtimeApi.reset();
  writeApi.reset();
});

afterEach(() => {
  mounted?.wrapper.unmount();
  mounted = null;
});

it("相邻对照 a · 新变化之后已有一次真实读取完成时，兜底不再多读", async () => {
  mounted = await mountQuestionsApp();
  await bootStable();
  const events = useEventStore();
  breakStream();
  await flushAll();
  pendingApi.setValue(emptyPending(2));
  const held = holdNextRuntimeState();
  let droppedBeforeReplay = -1;
  try {
    openStream();
    await until(() => events.resyncing, "重连恢复开始");
    await flushAll();
    await settlePending();
    const before = await snapshotQuestions();
    // 重连触发的第一次读取已经完成、门禁正确（此时运行快照仍未释放）
    expect(before.calls).toBe(1);
    expect(before.blocked).toBe(false);
    inject("RESYNC", { reason: "replay_cursor_expired" });
    await flushAll();
    // 变化到达：不注入洪泛，通知会留在缓冲里随按序重放分发
    pendingApi.setValue(waitingPending(questionGroup({ questionGroupId: "new" }), 3));
    inject("QUESTIONS_CHANGED", { questionGroupId: "new", state: "waiting" });
    await flushAll();
    droppedBeforeReplay = events.resyncQuestionsDropped;
    expect(droppedBeforeReplay).toBe(0);
  } finally {
    held.release();
  }
  await until(() => !events.resyncing, "恢复完毕");
  await flushAll();
  await settlePending();
  const settled = await snapshotQuestions();
  // 安静窗口：兜底不得再多发一次（否则这里会看到第 3 次读取）
  await sleep(80);
  await flushAll();
  const callsAfterQuiet = pendingApi.calls;
  console.log(JSON.stringify({ case: "a", settled, callsAfterQuiet }));
  expect.soft(settled.pendingGroupId).toBe("new");
  expect.soft(settled.visible).toBe(true);
  expect.soft(settled.blocked).toBe(true);
  expect.soft(settled.maxInFlight).toBe(1);
  expect.soft(callsAfterQuiet).toBe(2);
  expect(settled.calls).toBe(2);
});

it("相邻对照 b · 变化前发出的旧读取迟到返回时，仍要再读一次拿到最新状态", async () => {
  mounted = await mountQuestionsApp();
  await bootStable();
  const events = useEventStore();
  breakStream();
  await flushAll();
  // 变化**之前**发出的读取：受控挂住，直到变化到达之后才返回旧值
  pendingApi.setValue(waitingPending(questionGroup({ questionGroupId: "old" }), 2));
  const stale = pendingApi.deferOneShot();
  const held = holdNextRuntimeState();
  let dropped = -1;
  let inFlightAtSettle = -1;
  try {
    openStream();
    await until(() => events.resyncing, "重连恢复开始");
    await until(() => pendingApi.inFlight === 1, "变化前的读取在飞");
    expect(pendingApi.calls).toBe(1);
    inject("RESYNC", { reason: "replay_cursor_expired" });
    await flushAll();
    // 服务端状态已经变了（旧组解决、出现新组）——但本地还拿着变化前的旧值
    pendingApi.setValue(waitingPending(questionGroup({ questionGroupId: "new" }), 3));
    inject("QUESTIONS_CHANGED", { questionGroupId: "new", state: "waiting" });
    // 淘汰：这条变化不会被重放，只能靠恢复结束后的兜底读取覆盖它
    injectMany("WARNING", RESYNC_BUFFER_LIMIT + 5, { message: "恢复期间的其他事件" });
    await flushAll();
    dropped = events.resyncQuestionsDropped;
    expect(dropped).toBe(1);
  } finally {
    held.release();
  }
  await until(() => !events.resyncing, "恢复完毕");
  await flushAll();
  // 恢复已经结束，而**变化前发出的那次读取仍在飞**：不能因此判定「已覆盖新变化」
  inFlightAtSettle = pendingApi.inFlight;
  expect(inFlightAtSettle).toBe(1);
  // 旧值迟到返回：它只能带来变化前的状态
  stale.resolve(waitingPending(questionGroup({ questionGroupId: "old" }), 2));
  await settlePending();
  const final = await snapshotQuestions();
  console.log(JSON.stringify({ case: "b", dropped, inFlightAtSettle, final }));
  // 最终状态必须是最新的，旧结果不得成为终态
  expect.soft(final.pendingGroupId).toBe("new");
  expect.soft(final.visible).toBe(true);
  expect.soft(final.blocked).toBe(true);
  expect.soft(final.maxInFlight).toBe(1);
  expect(final.calls).toBe(2);
});
