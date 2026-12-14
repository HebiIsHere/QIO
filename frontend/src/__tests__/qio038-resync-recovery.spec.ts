// QIO 0.38 第一阶段收尾 · 服务端 RESYNC 丢失问题通知（P1-1）App 集成复现。
//
// 测试层级（两段分开标注）：
//   * 服务端层：真实 EventBus 的 SSE 帧与 RESYNC 语义 —— backend/tests/test_events_overflow_resync.py；
//   * App 集成层（本文件）：真实 App.vue + 真实 Pinia（events / questions / session / restore）
//     + 真实 SSE 路由；只替换事件传输（connectEvents）、外部 HTTP（services/api、services/questions）
//     与无关壳级 store。控制事件来自真实 EventBus 的采集结果（见 ./fixtures）。
//
// 保持连接、不触发第二次 onopen；先改服务端状态，再只注入控制事件，释放快照后等待稳定。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  bootStable,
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
  transport,
  waitingPending,
  writeApi,
  type MountedApp,
} from "./helpers/qio038QuestionsHarness";
import { useEventStore } from "../stores/events";
// 放在最后：helper 会在导入期拉起真实 store；上面的 harness 绑定必须先初始化，
// 否则 vi.mock 工厂里引用的 __vi_import_* 还没完成初始化（vitest hoisting）。
import controlFixture from "./fixtures/qio038ResyncControlEvents.json";
import { RESYNC_SCENARIOS } from "./helpers/qio038ResyncScenarios";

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

/** 真实 EventBus 采集的溢出控制事件（backend/tests/test_events_overflow_resync.py 生成）。 */
const controls = {
  waiting: controlFixture.overflow.waiting as unknown as {
    type: string;
    id: string;
    ts: string;
    data: Record<string, unknown>;
  },
  answered: controlFixture.overflow.answered as unknown as {
    type: string;
    id: string;
    ts: string;
    data: Record<string, unknown>;
  },
};

for (const mode of ["new", "resolved", "normal-replay"] as const) {
  it(`连接保持，服务端过载触发 RESYNC 后同步待答状态且不重复读 · ${mode}`, async () => {
    mounted = await mountQuestionsApp();
    await bootStable();
    const events = useEventStore();
    const resolved = mode === "resolved";
    if (resolved) {
      pendingApi.setValue(waitingPending(questionGroup({ questionGroupId: "old" }), 2));
      inject("QUESTIONS_CHANGED", { questionGroupId: "old", state: "waiting" });
      await settlePending();
      expect((await snapshotQuestions()).blocked).toBe(true);
    }
    const before = pendingApi.calls;
    pendingApi.setValue(resolved
      ? emptyPending(3)
      : waitingPending(questionGroup({ questionGroupId: "new" }), 3));
    const held = holdNextRuntimeState();
    expect(transport.onEvent).toBeTypeOf("function");
    transport.onEvent?.(resolved ? controls.answered : controls.waiting);
    try {
      await until(() => events.resyncing, "同步开始");
      if (mode === "normal-replay") {
        inject("QUESTIONS_CHANGED", { questionGroupId: "new", state: "waiting" });
      }
    } finally {
      held.release();
    }
    await until(() => !events.resyncing, "同步完成");
    await flushAll();
    await settlePending();
    const state = await snapshotQuestions();
    console.log(JSON.stringify({ mode, reads: state.calls - before, state }));
    expect.soft(state.pendingGroupId).toBe(resolved ? "" : "new");
    expect.soft(state.blocked).toBe(!resolved);
    expect.soft(state.visible).toBe(!resolved);
    expect.soft(state.calls - before).toBe(1);
    expect(state.maxInFlight).toBeLessThanOrEqual(1);
  });
}

/** 随包三段已覆盖的场景名：这里不重复断言（探针仍会全部测量）。 */
const BUNDLED_SCENARIOS = new Set([
  "server-loss-new-waiting",
  "server-loss-resolved-answered",
  "server-loss-with-replay",
]);

describe("新增场景：服务端丢失问题通知后的核对补读（App 集成层）", () => {
  for (const scenario of RESYNC_SCENARIOS.filter((item) => !BUNDLED_SCENARIOS.has(item.name))) {
    it(
      scenario.name + "：" + scenario.description,
      async () => {
        const metric = await scenario.run();
        console.log("[QIO038-RESYNC] " + JSON.stringify(metric));
        expect(metric.pendingGetDelta, "本次新增 pending GET").toBe(metric.expected.pendingGetDelta);
        expect(metric.maxConcurrentPendingGets, "最大并发 pending GET").toBeLessThanOrEqual(1);
        expect(metric.finalGroupId, "最终待答组").toBe(metric.expected.finalGroupId);
        expect(metric.visible, "弹窗可见").toBe(metric.expected.visible);
        expect(metric.blocked, "发送 / 板面提交门禁").toBe(metric.expected.blocked);
        expect(Number.isFinite(metric.eventToStableMs)).toBe(true);

        const checks = metric.checks;
        switch (scenario.name) {
          case "server-loss-buffer-dropped":
            expect(checks.bufferLimit).toBe(500);
            expect(checks.questionSurvivedBuffer).toBe(false);
            expect(Number(checks.droppedWhileBuffered)).toBeGreaterThan(0);
            break;
          case "server-loss-repeated-during-recovery":
            expect(checks.roundsRequested).toBe(1);
            break;
          case "reconnect-with-expired-cursor-resync":
            expect(checks.connectedAfterBreak).toBe(false);
            expect(checks.callsAfterReconnectRead).toBe(1);
            break;
          case "server-loss-replay-then-second-loss":
            expect(checks.callsBeforeSecondLoss).toBe(1);
            expect(checks.groupAfterReplay).toBe("loss_one");
            expect(Number(checks.runtimeCalls)).toBeGreaterThanOrEqual(2);
            break;
          case "server-loss-fallback-read-failed-then-retry":
            expect(checks.callsAfterFailedFallback).toBe(1);
            expect(checks.groupAfterFailedFallback).toBe("fail_old");
            expect(String(checks.lastErrorAfterFailedFallback)).toContain("暂时读不到待回答的问题");
            break;
          case "server-loss-stale-read-not-coverage":
            expect(checks.callsWhileStaleInFlight).toBe(1);
            expect(checks.secondReadStarted).toBe(true);
            expect(checks.groupAfterStaleSettled).toBe("stale_old");
            expect(checks.maxConcurrentAfterStaleSettled).toBe(1);
            break;
          case "server-loss-same-group-collapsed-draft":
            expect(checks.visibleBefore).toBe(false);
            expect(checks.draftAfter).toBe("草稿内容");
            break;
          case "manual-resync-no-question-check":
            expect(metric.pendingGetDelta).toBe(0);
            break;
          case "server-loss-restore-failure":
            expect(checks.resyncState).toBe("failed");
            expect(checks.groupAfterFailure).toBe("grp_keep");
            expect(checks.lastError).toBeNull();
            break;
          default:
            break;
        }
      },
      30_000,
    );
  }
});
