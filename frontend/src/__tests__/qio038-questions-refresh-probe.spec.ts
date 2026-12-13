/**
 * QIO 0.38 第一阶段 · 待答问题刷新**测量探针**（子智能体 5）。
 *
 * 只打印测量数据、不假设优化已合入：B（基线）与 C（优化后）都能原样跑通，
 * 主智能体用同一命令即可对比。功能预期断言在同目录 qio038-questions-refresh.spec.ts。
 *
 * 复跑（在 worktree/frontend 下）：
 *   $env:QIO_PROBE_REPEAT="5"; npx vitest run src/__tests__/qio038-questions-refresh-probe.spec.ts
 * 输出：每个场景的 pending GET 增量 / 最大并发 / 事件→最终状态稳定真实耗时（毫秒）/
 *       最终组 ID / 显示状态，逐次采样 + 中位数。
 *
 * 测试层级与延迟说明：HTTP 由 0 延迟替身（Promise 立即 resolve）提供，
 * 事件由 onEvent 回调同步注入；stableMs 是真实 performance.now 计时，
 * 量到的是「串行补读 + 事件重放 + 恢复轮」的真实调度开销，不含网络 RTT。
 */
import { describe, expect, it, vi } from "vitest";
import {
  apiServiceMock,
  emptyPending,
  eventsServiceMock,
  pendingApi,
  resetTransport,
  runtimeApi,
  writeApi,
} from "./helpers/qio038QuestionsHarness";
import { REFRESH_SCENARIOS, type ScenarioMetric } from "./helpers/qio038QuestionsScenarios";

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

/** 重复次数：默认 1（进 npm test 时足够快）；正式测量用 QIO_PROBE_REPEAT=5。 */
const REPEAT = Math.max(1, Number(process.env.QIO_PROBE_REPEAT ?? "1") || 1);

function median(values: number[]): number {
  const sorted = [...values].sort((left, right) => left - right);
  const middle = Math.floor(sorted.length / 2);
  if (!sorted.length) return 0;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

interface ProbeRow {
  scenario: string;
  description: string;
  repeat: number;
  /** 各次采样 */
  samples: Array<{
    pendingGetDelta: number;
    maxConcurrentPendingGets: number;
    eventToStableMs: number;
    finalGroupId: string;
    visible: boolean;
    blocked: boolean;
    lastError: string | null;
  }>;
  medianEventToStableMs: number;
  pendingGetDelta: number;
  maxConcurrentPendingGets: number;
  finalGroupId: string;
  visible: boolean;
  expected: ScenarioMetric["expected"];
  checks: Record<string, unknown>;
}

describe("待答问题刷新测量探针", () => {
  it(
    `输出 ${REFRESH_SCENARIOS.length} 个场景的 pending GET / 并发 / 稳定耗时（repeat=${REPEAT}）`,
    async () => {
      const rows: ProbeRow[] = [];
      for (const scenario of REFRESH_SCENARIOS) {
        const samples: ProbeRow["samples"] = [];
        let last: ScenarioMetric | null = null;
        for (let index = 0; index < REPEAT; index += 1) {
          resetTransport();
          pendingApi.reset();
          pendingApi.setValue(emptyPending(0));
          runtimeApi.reset();
          writeApi.reset();
          last = await scenario.run();
          samples.push({
            pendingGetDelta: last.pendingGetDelta,
            maxConcurrentPendingGets: last.maxConcurrentPendingGets,
            eventToStableMs: last.eventToStableMs,
            finalGroupId: last.finalGroupId,
            visible: last.visible,
            blocked: last.blocked,
            lastError: last.lastError,
          });
          // 结构不变量（与优化无关）：任何时刻 pending 读取最多一个在飞
          expect(last.maxConcurrentPendingGets, scenario.name).toBeLessThanOrEqual(1);
        }
        const metric = last as ScenarioMetric;
        rows.push({
          scenario: metric.scenario,
          description: metric.description,
          repeat: REPEAT,
          samples,
          medianEventToStableMs: Number(median(samples.map((item) => item.eventToStableMs)).toFixed(1)),
          pendingGetDelta: metric.pendingGetDelta,
          maxConcurrentPendingGets: metric.maxConcurrentPendingGets,
          finalGroupId: metric.finalGroupId,
          visible: metric.visible,
          expected: metric.expected,
          checks: metric.checks,
        });
      }

      // 人类可读表（报告第一列场景名；C 的预期值单独一列，B 的实测值可能不同）
      const header = [
        "场景",
        "pending GET 增量",
        "最大并发",
        "事件→稳定(中位 ms)",
        "最终组",
        "显示",
        "C 预期增量",
      ];
      const lines = rows.map((row) => [
        row.scenario,
        String(row.pendingGetDelta),
        String(row.maxConcurrentPendingGets),
        String(row.medianEventToStableMs),
        row.finalGroupId || "(无)",
        row.visible ? "可见" : "不可见",
        String(row.expected.pendingGetDelta),
      ]);
      const widths = header.map((title, index) =>
        Math.max(title.length, ...lines.map((line) => line[index].length)),
      );
      const format = (line: string[]) =>
        line.map((cell, index) => cell.padEnd(widths[index])).join(" | ");
      console.log("[QIO038-QUESTIONS-PROBE] " + JSON.stringify({ repeat: REPEAT, rows }));
      console.log("[QIO038-QUESTIONS-PROBE-TABLE]");
      console.log(format(header));
      console.log(widths.map((width) => "-".repeat(width)).join("-+-"));
      for (const line of lines) console.log(format(line));
    },
    180_000,
  );
});
