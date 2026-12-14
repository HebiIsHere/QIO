// 将本文件放入 frontend/src/__tests__/，依赖原有的 qio038QuestionsHarness。
// 先完成重连读取，再产生新变化。只有淘汰组需要额外的恢复兜底。
// 两组都应读取两次，分别覆盖重连时和之后的新状态。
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

for (const direction of ["new", "resolved"] as const) {
  for (const evict of [true, false]) {
    it(`重连读取完成后的新变化 · ${direction} · ${evict ? "通知被淘汰" : "正常重放"}`, async () => {
      mounted = await mountQuestionsApp();
      await bootStable();
      const events = useEventStore();
      breakStream();
      await flushAll();
      const old = waitingPending(questionGroup({ questionGroupId: "old" }), 2);
      pendingApi.setValue(direction === "new" ? emptyPending(2) : old);
      const held = holdNextRuntimeState();
      let dropped = 0;
      try {
        openStream();
        await until(() => events.resyncing, "重连恢复开始");
        await flushAll();
        await settlePending();
        const before = await snapshotQuestions();
        expect(before.calls).toBe(1);
        expect(before.blocked).toBe(direction === "resolved");
        inject("RESYNC", { reason: "replay_cursor_expired" });
        await flushAll();
        pendingApi.setValue(direction === "new"
          ? waitingPending(questionGroup({ questionGroupId: "new" }), 3)
          : emptyPending(3));
        inject("QUESTIONS_CHANGED", {
          questionGroupId: direction === "new" ? "new" : "old",
          state: direction === "new" ? "waiting" : "answered",
        });
        if (evict) injectMany("WARNING", RESYNC_BUFFER_LIMIT + 5, { message: "恢复期间的其他事件" });
        await flushAll();
        dropped = events.resyncQuestionsDropped;
        expect(dropped).toBe(evict ? 1 : 0);
      } finally {
        held.release();
      }
      await until(() => !events.resyncing, "恢复完毕");
      await flushAll();
      await settlePending();
      const final = await snapshotQuestions();
      console.log(JSON.stringify({ direction, evict, dropped, final }));
      expect.soft(final.pendingGroupId).toBe(direction === "new" ? "new" : "");
      expect.soft(final.blocked).toBe(direction === "new");
      expect.soft(final.visible).toBe(direction === "new");
      expect.soft(final.maxInFlight).toBe(1);
      expect(final.calls).toBe(2);
    });
  }
}
