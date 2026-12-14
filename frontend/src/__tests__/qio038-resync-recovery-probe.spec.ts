/**
 * QIO 0.38 第一阶段收尾 · 服务端 RESYNC 丢失问题通知**测量探针**（P1-1）。
 *
 * 只打印数据、不假设修复已合入：S（修复前）与 T（修复后）用同一条命令即可对照。
 * 功能断言在同目录 qio038-resync-recovery.spec.ts。
 *
 * 复跑（在 worktree/frontend 下）：
 *   $env:QIO_RESYNC_PROBE_REPEAT="5"; npx vitest run src/__tests__/qio038-resync-recovery-probe.spec.ts
 * 每行：场景 / 本次新增 pending GET / 最大并发 / mark→最终读取结束真实耗时（毫秒）/
 *       最终待答组 / 弹窗可见 / 发送门禁 / 期望（T）。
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
import { RESYNC_SCENARIOS, type ResyncScenarioMetric } from "./helpers/qio038ResyncScenarios";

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

/** 重复次数：默认 1（进 npm test 时足够快）；正式测量用 QIO_RESYNC_PROBE_REPEAT=5。 */
const REPEAT = Math.max(1, Number(process.env.QIO_RESYNC_PROBE_REPEAT ?? "1") || 1);

function median(values: number[]): number {
  const sorted = [...values].sort((left, right) => left - right);
  const middle = Math.floor(sorted.length / 2);
  if (!sorted.length) return 0;
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

interface ProbeRow {
  scenario: string;
  description: string;
  expected: ResyncScenarioMetric["expected"];
  samples: Array<{
    pendingGetDelta: number;
    maxConcurrentPendingGets: number;
    eventToStableMs: number;
    finalGroupId: string;
    visible: boolean;
    blocked: boolean;
    lastError: string | null;
  }>;
  pendingGetDelta: number;
  maxConcurrentPendingGets: number;
  medianEventToStableMs: number;
  finalGroupId: string;
  visible: boolean;
  blocked: boolean;
  expectedPendingGetDelta: number;
  checks: Record<string, unknown>;
}

describe("服务端 RESYNC 丢失问题通知测量探针", () => {
  it(
    "输出 " + RESYNC_SCENARIOS.length + " 个场景的 pending GET / 并发 / 稳定耗时（repeat=" + REPEAT + "）",
    async () => {
      const rows: ProbeRow[] = [];
      for (const scenario of RESYNC_SCENARIOS) {
        const samples: ProbeRow["samples"] = [];
        let last: ResyncScenarioMetric | null = null;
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
          // 结构不变量（与修复无关）：任何时刻 pending 读取最多一个在飞
          expect(last.maxConcurrentPendingGets, scenario.name).toBeLessThanOrEqual(1);
        }
        const metric = last as ResyncScenarioMetric;
        rows.push({
          scenario: metric.scenario,
          description: metric.description,
          expected: metric.expected,
          samples,
          pendingGetDelta: metric.pendingGetDelta,
          maxConcurrentPendingGets: metric.maxConcurrentPendingGets,
          medianEventToStableMs: Number(
            median(samples.map((item) => item.eventToStableMs)).toFixed(1),
          ),
          finalGroupId: metric.finalGroupId,
          visible: metric.visible,
          blocked: metric.blocked,
          expectedPendingGetDelta: metric.expected.pendingGetDelta,
          checks: metric.checks,
        });
      }

      const header = [
        "场景",
        "本次新增 pending GET",
        "最大并发",
        "事件→稳定(中位 ms)",
        "最终组",
        "显示",
        "发送门禁",
        "T 期望 GET",
      ];
      const lines = rows.map((row) => [
        row.scenario,
        String(row.pendingGetDelta),
        String(row.maxConcurrentPendingGets),
        String(row.medianEventToStableMs),
        row.finalGroupId || "(无)",
        row.visible ? "可见" : "不可见",
        row.blocked ? "受限" : "放行",
        String(row.expectedPendingGetDelta),
      ]);
      const widths = header.map((title, index) =>
        Math.max(title.length, ...lines.map((line) => line[index].length)),
      );
      const format = (line: string[]) =>
        line.map((cell, index) => cell.padEnd(widths[index])).join(" | ");
      console.log("[QIO038-RESYNC-PROBE] " + JSON.stringify({ repeat: REPEAT, rows }));
      console.log("[QIO038-RESYNC-PROBE-TABLE]");
      console.log(format(header));
      console.log(widths.map((width) => "-".repeat(width)).join("-+-"));
      for (const line of lines) console.log(format(line));
    },
    600_000,
  );
});
