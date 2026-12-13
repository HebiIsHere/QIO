/**
 * QIO 0.38 第一阶段 · 待答问题刷新集成验收（子智能体 5）。
 *
 * 真实 App + 真实 Pinia events/questions + 真实 restore 恢复协议；只替换 SSE 传输、
 * 外部 HTTP 与场景无关的壳级 store。场景实现见 ./helpers/qio038QuestionsScenarios.ts。
 *
 * 这里的断言是 **C（优化后）** 的预期：B 基线会在「单条变化 = 2 次读取」「恢复期淘汰
 * 后 0 次补读」等场景失败 —— 这正是要修的缺口；基线数值由同名 probe 文件输出。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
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
import { REFRESH_SCENARIOS } from "./helpers/qio038QuestionsScenarios";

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

/** 每个场景自己挂载 / 卸载 App（隔离事件流与 Pinia）。 */
for (const scenario of REFRESH_SCENARIOS) {
  describe(`集成场景：${scenario.name}`, () => {
    it(scenario.description, async () => {
      const metric = await scenario.run();
      expect(metric.pendingGetDelta, "pending GET 增量").toBe(metric.expected.pendingGetDelta);
      expect(metric.maxConcurrentPendingGets, "pending GET 最大并发").toBeLessThanOrEqual(1);
      expect(metric.finalGroupId, "最终显示的待答组").toBe(metric.expected.finalGroupId);
      expect(metric.visible, "最终弹窗可见性").toBe(metric.expected.visible);

      const checks = metric.checks;
      switch (scenario.name) {
        case "after-300-display-events":
          expect(checks.displayEventsBefore).toBe(300);
          expect(checks.pendingGetBeforeChange).toBe(0);
          break;
        case "change-while-first-read-in-flight": {
          expect(checks.callsWhileFirstReadInFlight).toBe(1);
          expect(checks.maxConcurrentWhileFirstReadInFlight).toBe(1);
          expect(checks.callsAfterFirstReadSettled).toBe(2);
          expect(checks.groupAfterFirstReadSettled).toBe("qgrp_old");
          expect(checks.groupAfterSecondReadSettled).toBe("qgrp_new");
          expect(checks.maxConcurrentAfterFirstReadSettled).toBe(1);
          break;
        }
        case "resync-buffered-question-change":
          expect(checks.bufferedQuestionEvents).toBe(1);
          expect(checks.droppedWhileBuffered).toBe(0);
          break;
        case "reconnect":
          expect(checks.connectedAfterBreak).toBe(false);
          break;
        case "resync-buffer-overflow-drops-question-change":
          expect(checks.bufferLimit).toBe(500);
          expect(checks.floodEvents).toBe(505);
          // 复现：早期问题变化真的被 500 条上限淘汰（不在缓冲里、且记了溢出）
          expect(checks.questionSurvivedBuffer).toBe(false);
          expect(Number(checks.droppedWhileBuffered)).toBeGreaterThan(0);
          expect(checks.bufferedEvents).toBe(500);
          expect(checks.scheduleAnotherRound).toBe(true);
          break;
        case "read-failure-then-recovery":
          expect(checks.callsAfterFailure).toBe(1);
          expect(String(checks.lastErrorAfterFailure)).toContain("暂时读不到待回答的问题");
          expect(checks.groupAfterFailure).toBe("");
          expect(checks.lastErrorAfterRecovery).toBeNull();
          break;
        case "resync-failure-keeps-existing-questions":
          // 恢复失败：0 次补读，已有待答既不清空也不改写
          expect(checks.groupBeforeFailure).toBe("qgrp_keep");
          expect(checks.visibleBeforeFailure).toBe(true);
          expect(checks.questionSurvivedBuffer).toBe(false);
          expect(Number(checks.callsAfterFailedRestore) - Number(checks.callsBeforeMark)).toBe(0);
          expect(checks.groupAfterFailedRestore).toBe("qgrp_keep");
          break;
        case "collapse-then-same-group-refresh":
          expect(checks.visibleBeforeChange).toBe(false);
          expect(checks.visibleAfterSameGroupRefresh).toBe(false);
          expect(checks.draftAfterSameGroupRefresh).toBe("草稿内容");
          // mark 之后同组变化只多一次读取（初始那次读取已记在 callsBeforeMark）
          expect(Number(checks.callsAfterSameGroupRefresh) - Number(checks.callsBeforeMark)).toBe(1);
          expect(Number(checks.callsAfterNewGroupRefresh) - Number(checks.callsBeforeMark)).toBe(2);
          expect(checks.visibleAfterNewGroupRefresh).toBe(true);
          break;
        case "event-layer-only":
          // 事件层自己只发起一次读取：App 里多出来的那次才是被删掉的双入口
          expect(metric.pendingGetDelta).toBe(1);
          break;
        default:
          break;
      }
    }, 30_000);
  });
}

/* ------------------------------------------------ 行为保持（真实 App + 真实 store） */

async function bootRealApp(): Promise<MountedApp> {
  pendingApi.setValue(emptyPending(0));
  const app = await mountQuestionsApp();
  await flushAll();
  transport.handle?.onopen?.();
  await flushAll();
  await settlePending(20);
  pendingApi.reset();
  runtimeApi.reset();
  return app;
}

describe("行为保持：门禁 / 拒答 / 续作失败重试 / 审批优先", () => {
  it("待答时发送受限；拒答完成后门禁解除且只补读一次", async () => {
    mounted = await bootRealApp();
    const { useQuestionsStore } = await import("../stores/questions");
    const questions = useQuestionsStore();

    pendingApi.setValue(waitingPending(questionGroup({ questionGroupId: "qgrp_1" }), 1));
    inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_1", state: "waiting" });
    await flushAll();
    await settlePending();
    expect(questions.canSend).toBe(false);
    expect(questions.visible).toBe(true);
    expect(questions.draftFor("qgrp_1", "q1")).toBeUndefined();

    const callsBefore = pendingApi.calls;
    pendingApi.setValue(emptyPending(2));
    writeApi.decline.mockResolvedValue({
      ok: true,
      state: "declined",
      replayed: false,
      group: questionGroup({ questionGroupId: "qgrp_1", state: "declined" }),
    });
    await questions.decline();
    await settlePending();

    expect(pendingApi.calls - callsBefore).toBe(1);
    expect(questions.canSend).toBe(true);
    expect(questions.pending).toBeNull();
    expect(questions.visible).toBe(false);
  }, 30_000);

  it("回答已保存但续作失败：保留重试入口；重试成功后收起并补读一次", async () => {
    mounted = await bootRealApp();
    const { useQuestionsStore } = await import("../stores/questions");
    const questions = useQuestionsStore();

    const waiting = questionGroup({ questionGroupId: "qgrp_1" });
    pendingApi.setValue(waitingPending(waiting, 1));
    inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_1", state: "waiting" });
    await flushAll();
    await settlePending();
    expect(questions.canSend).toBe(false);

    writeApi.submit.mockResolvedValue({
      ok: true,
      questionGroupId: "qgrp_1",
      state: "answered",
      replayed: false,
      revision: 2,
      continuation: { ok: false, state: "failed", turnId: "", code: "continuation_failed", reason: "模型调用失败", retryable: true },
      group: { ...waiting, state: "answered" },
    });
    const saved = await questions.submit();
    expect(saved).toBe(true);
    expect(questions.submitState).toBe("saved");
    expect(questions.pending).toBeNull();
    expect(questions.retryable?.questionGroupId).toBe("qgrp_1");
    expect(questions.lastError).toContain("答案已经保存");
    expect(questions.canSend).toBe(true);
    expect(questions.visible).toBe(true);

    pendingApi.setValue(emptyPending(3));
    writeApi.retry.mockResolvedValue({
      ok: true,
      continuation: { ok: true, state: "started", turnId: "turn_2", code: "", reason: "", retryable: false },
    });
    const callsBefore = pendingApi.calls;
    const retried = await questions.retryContinuation();
    await settlePending();
    expect(retried).toBe(true);
    expect(pendingApi.calls - callsBefore).toBe(1);
    expect(questions.retryable).toBeNull();
    expect(questions.visible).toBe(false);
    expect(questions.submitState).toBe("idle");
  }, 30_000);

  it("审批优先：别的中央弹窗开着时待答不自动打开，关闭后自动打开", async () => {
    mounted = await bootRealApp();
    const { useQuestionsStore } = await import("../stores/questions");
    const { useModalArbiterStore } = await import("../stores/modalArbiter");
    const questions = useQuestionsStore();
    const arbiter = useModalArbiterStore();

    expect(arbiter.open({ id: "unified-approval", kind: "approval" })).toBe(true);
    pendingApi.setValue(waitingPending(questionGroup({ questionGroupId: "qgrp_1" }), 1));
    inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_1", state: "waiting" });
    await flushAll();
    await settlePending();
    expect(questions.pending?.questionGroupId).toBe("qgrp_1");
    expect(questions.visible).toBe(false);
    expect(arbiter.isOpen("ask-user")).toBe(false);

    arbiter.close("unified-approval");
    await flushAll();
    await flushAll();
    expect(questions.visible).toBe(true);
    expect(arbiter.isOpen("ask-user")).toBe(true);
  }, 30_000);
});