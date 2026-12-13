/**
 * 待答问题刷新的**可复跑测量场景**（子智能体 5）。
 *
 * 每个场景都挂载真实 App + 真实 Pinia events/questions + 真实 restore；
 * 只替换 SSE 传输、外部 HTTP 与壳级 store（见 qio038QuestionsHarness.ts）。
 *
 * 同一个场景集合被两处使用：
 * - qio038-questions-refresh.spec.ts：断言 C（优化后）的预期行为；
 * - qio038-questions-refresh-probe.spec.ts：只打印测量表（B/C 都能跑，不假设优化已合入）。
 */
import { RESYNC_BUFFER_LIMIT } from "../../stores/events";
import {
  bootStable,
  breakStream,
  emptyPending,
  flushAll,
  holdNextRuntimeState,
  inject,
  injectMany,
  lastResolvedElapsed,
  mountEventStoreOnly,
  mountQuestionsApp,
  openStream,
  pendingApi,
  questionGroup,
  resetTransport,
  runtimeApi,
  settlePending,
  snapshotQuestions,
  until,
  waitingPending,
  writeApi,
} from "./qio038QuestionsHarness";

export interface ScenarioMetric {
  /** 场景名（报告表的第一列） */
  scenario: string;
  /** 一句话说明 */
  description: string;
  /** 场景开始（最后一个事件注入前）到最终状态期间的 pending GET 增量 */
  pendingGetDelta: number;
  /** 期间同时最多有几个 pending GET */
  maxConcurrentPendingGets: number;
  /** 事件注入到「最后一次 pending 读取结束」的真实耗时（毫秒；jest/HTTP 为 0 延迟替身） */
  eventToStableMs: number;
  /** 最终显示的待答组 ID（空串 = 没有待答） */
  finalGroupId: string;
  /** 最终弹窗是否可见 */
  visible: boolean;
  /** 最终发送门禁是否生效（true = 仍在禁止发送） */
  blocked: boolean;
  /** 最终 lastError（null = 没有错误提示） */
  lastError: string | null;
  /** C 的预期值（B 未必满足；探针只打印，集成测试才断言） */
  expected: {
    pendingGetDelta: number;
    finalGroupId: string;
    visible: boolean;
  };
  /** 场景内部的关键中间事实（证据用） */
  checks: Record<string, unknown>;
}

interface ScenarioContext {
  events: Awaited<ReturnType<typeof mountEventStoreOnly>>["events"];
  questions: Awaited<ReturnType<typeof mountEventStoreOnly>>["questions"];
  /** 从此刻开始计时（最后一个真实事件注入前调用）。 */
  mark: () => number;
  checks: Record<string, unknown>;
}

export interface RefreshScenario {
  name: string;
  description: string;
  run: () => Promise<ScenarioMetric>;
}

function group(id: string): ReturnType<typeof questionGroup> {
  return questionGroup({ questionGroupId: id });
}

/** 每个场景独占：重置传输/计数 → 挂载真实 App → 启动稳定。 */
async function withFreshApp(
  name: string,
  description: string,
  expected: ScenarioMetric["expected"],
  body: (ctx: ScenarioContext) => Promise<void>,
): Promise<ScenarioMetric> {
  resetTransport();
  pendingApi.reset();
  pendingApi.setValue(emptyPending(0));
  runtimeApi.reset();
  writeApi.reset();
  let mounted: Awaited<ReturnType<typeof mountQuestionsApp>> | null = null;
  let startedAt = performance.now();
  let baselineCalls = 0;
  const checks: Record<string, unknown> = {};
  try {
    mounted = await mountQuestionsApp();
    await bootStable();
    const { useEventStore } = await import("../../stores/events");
    const { useQuestionsStore } = await import("../../stores/questions");
    const ctx: ScenarioContext = {
      events: useEventStore(),
      questions: useQuestionsStore(),
      mark: () => {
        startedAt = performance.now();
        // 场景内的增量只统计 mark 之后的读取（mark 之前已落定的用真实总数做对照）
        baselineCalls = pendingApi.calls;
        pendingApi.maxInFlight = pendingApi.inFlight;
        return startedAt;
      },
      checks,
    };
    await body(ctx);
    await settlePending();
    const snapshot = await snapshotQuestions();
    const metric: ScenarioMetric = {
      scenario: name,
      description,
      pendingGetDelta: snapshot.calls - baselineCalls,
      maxConcurrentPendingGets: pendingApi.maxInFlight,
      eventToStableMs: Number(lastResolvedElapsed(startedAt).toFixed(1)),
      finalGroupId: snapshot.pendingGroupId,
      visible: snapshot.visible,
      blocked: snapshot.blocked,
      lastError: snapshot.lastError,
      expected,
      checks,
    };
    return metric;
  } finally {
    mounted?.wrapper.unmount();
  }
}


/* ------------------------------------------------------------------ 场景 */

export const REFRESH_SCENARIOS: RefreshScenario[] = [
  {
    name: "single-questions-changed",
    description: "单条 QUESTIONS_CHANGED（列表很短）",
    run: () =>
      withFreshApp(
        "single-questions-changed",
        "单条 QUESTIONS_CHANGED（列表很短）",
        { pendingGetDelta: 1, finalGroupId: "qgrp_new", visible: true },
        async (ctx) => {
          pendingApi.setValue(waitingPending(group("qgrp_new"), 1));
          ctx.mark();
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
          await flushAll();
        },
      ),
  },
  {
    name: "after-300-display-events",
    description: "展示列表已有 300 条事件后再发一条问题变化",
    run: () =>
      withFreshApp(
        "after-300-display-events",
        "展示列表已有 300 条事件后再发一条问题变化",
        { pendingGetDelta: 1, finalGroupId: "qgrp_new", visible: true },
        async (ctx) => {
          // 先塞满 300 条展示用事件（events store 的展示列表上限就是 300）
          injectMany("WARNING", 300, { message: "展示列表噪声" });
          await flushAll();
          ctx.checks.displayEventsBefore = ctx.events.events.length;
          ctx.checks.pendingGetBeforeChange = pendingApi.calls;
          pendingApi.setValue(waitingPending(group("qgrp_new"), 2));
          ctx.mark();
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
          await flushAll();
        },
      ),
  },
  {
    name: "unrelated-event",
    description: "普通无关事件（WARNING）",
    run: () =>
      withFreshApp(
        "unrelated-event",
        "普通无关事件（WARNING）",
        { pendingGetDelta: 0, finalGroupId: "", visible: false },
        async (ctx) => {
          ctx.mark();
          inject("WARNING", { message: "一条普通提示" });
          await flushAll();
        },
      ),
  },
  {
    name: "change-while-first-read-in-flight",
    description: "首次读取未完成时又发生真实变化",
    run: () =>
      withFreshApp(
        "change-while-first-read-in-flight",
        "首次读取未完成时又发生真实变化",
        { pendingGetDelta: 2, finalGroupId: "qgrp_new", visible: true },
        async (ctx) => {
          // 两次读取都受控：第一次返回旧组，第二次返回新组
          const first = pendingApi.deferOneShot();
          const second = pendingApi.deferOneShot();
          ctx.mark();
          const inFlight = ctx.questions.refresh();
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
          await flushAll();
          ctx.checks.callsWhileFirstReadInFlight = pendingApi.calls;
          ctx.checks.maxConcurrentWhileFirstReadInFlight = pendingApi.maxInFlight;

          first.resolve(waitingPending(group("qgrp_old"), 1));
          await flushAll();
          ctx.checks.callsAfterFirstReadSettled = pendingApi.calls;
          ctx.checks.groupAfterFirstReadSettled = String(ctx.questions.pending?.questionGroupId ?? "");
          ctx.checks.maxConcurrentAfterFirstReadSettled = pendingApi.maxInFlight;

          second.resolve(waitingPending(group("qgrp_new"), 2));
          await inFlight;
          await flushAll();
          ctx.checks.groupAfterSecondReadSettled = String(ctx.questions.pending?.questionGroupId ?? "");
        },
      ),
  },
  {
    name: "resync-buffered-question-change",
    description: "连接保持时 RESYNC：同步期间的问题变化在快照后按序重放",
    run: () =>
      withFreshApp(
        "resync-buffered-question-change",
        "连接保持时 RESYNC：同步期间的问题变化在快照后按序重放",
        { pendingGetDelta: 1, finalGroupId: "qgrp_new", visible: true },
        async (ctx) => {
          const hold = holdNextRuntimeState();
          inject("RESYNC", {});
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          inject("WARNING", { message: "同步期间的噪声事件" });
          pendingApi.setValue(waitingPending(group("qgrp_new"), 3));
          ctx.mark();
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
          await flushAll();
          ctx.checks.bufferedQuestionEvents = ctx.events.resyncBuffer.filter(
            (event) => event.type === "QUESTIONS_CHANGED",
          ).length;
          ctx.checks.droppedWhileBuffered = ctx.events.resyncDroppedEvents;
          hold.release();
          await until(() => !ctx.events.resyncing, "RESYNC 同步结束");
          await flushAll();
        },
      ),
  },
  {
    name: "reconnect",
    description: "断线重连（连接保持期间没有缓冲事件）",
    run: () =>
      withFreshApp(
        "reconnect",
        "断线重连（连接保持期间没有缓冲事件）",
        { pendingGetDelta: 1, finalGroupId: "qgrp_new", visible: true },
        async (ctx) => {
          breakStream();
          await flushAll();
          ctx.checks.connectedAfterBreak = ctx.events.connected;
          pendingApi.setValue(waitingPending(group("qgrp_new"), 4));
          ctx.mark();
          openStream();
          await flushAll();
          await until(() => ctx.events.connected, "重连完成");
          await flushAll();
        },
      ),
  },
  {
    name: "resync-buffer-overflow-drops-question-change",
    description: "恢复缓冲超过 500 条，早期 QUESTIONS_CHANGED 被淘汰",
    run: () =>
      withFreshApp(
        "resync-buffer-overflow-drops-question-change",
        "恢复缓冲超过 500 条，早期 QUESTIONS_CHANGED 被淘汰",
        { pendingGetDelta: 1, finalGroupId: "qgrp_new", visible: true },
        async (ctx) => {
          const hold = holdNextRuntimeState();
          inject("RESYNC", {});
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          pendingApi.setValue(waitingPending(group("qgrp_new"), 5));
          ctx.mark();
          // 早期的问题变化先进入缓冲，随后被 500 条上限淘汰
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
          injectMany("WARNING", RESYNC_BUFFER_LIMIT + 5, { message: "恢复期洪泛" });
          await flushAll();
          ctx.checks.bufferLimit = RESYNC_BUFFER_LIMIT;
          ctx.checks.floodEvents = RESYNC_BUFFER_LIMIT + 5;
          ctx.checks.questionSurvivedBuffer = ctx.events.resyncBuffer.some(
            (event) => event.type === "QUESTIONS_CHANGED",
          );
          ctx.checks.bufferedEvents = ctx.events.resyncBuffer.length;
          ctx.checks.droppedWhileBuffered = ctx.events.resyncDroppedEvents;
          ctx.checks.scheduleAnotherRound = ctx.events._resyncAgain;
          hold.release();
          await until(() => !ctx.events.resyncing, "RESYNC 同步结束");
          await flushAll();
        },
      ),
  },
  {
    name: "read-failure-then-recovery",
    description: "读取失败后下一次真实变化恢复",
    run: () =>
      withFreshApp(
        "read-failure-then-recovery",
        "读取失败后下一次真实变化恢复",
        { pendingGetDelta: 2, finalGroupId: "qgrp_new", visible: true },
        async (ctx) => {
          pendingApi.deferOneShot().reject(new Error("网络断开"));
          ctx.mark();
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_after_failure", state: "waiting" });
          await flushAll();
          await settlePending();
          ctx.checks.callsAfterFailure = pendingApi.calls;
          ctx.checks.groupAfterFailure = String(ctx.questions.pending?.questionGroupId ?? "");
          ctx.checks.lastErrorAfterFailure = ctx.questions.lastError;

          pendingApi.setValue(waitingPending(group("qgrp_new"), 6));
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
          await flushAll();
          ctx.checks.callsAfterRecovery = pendingApi.calls;
          ctx.checks.lastErrorAfterRecovery = ctx.questions.lastError;
        },
      ),
  },
  {
    name: "resync-failure-keeps-existing-questions",
    description: "恢复失败（快照读不到）不补读、也不清空已有的待答问题",
    run: () =>
      withFreshApp(
        "resync-failure-keeps-existing-questions",
        "恢复失败（快照读不到）不补读、也不清空已有的待答问题",
        { pendingGetDelta: 0, finalGroupId: "qgrp_keep", visible: true },
        async (ctx) => {
          // 先让页面上有一组真实待答（qgrp_keep）
          pendingApi.setValue(waitingPending(group("qgrp_keep"), 1));
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_keep", state: "waiting" });
          await settlePending();
          ctx.checks.groupBeforeFailure = String(ctx.questions.pending?.questionGroupId ?? "");
          ctx.checks.visibleBeforeFailure = ctx.questions.visible;

          // 同步期间：服务端已经有了新组，但问题事件被 500 条上限淘汰
          const held = holdNextRuntimeState();
          inject("RESYNC", {});
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          pendingApi.setValue(waitingPending(group("qgrp_new"), 2));
          ctx.checks.callsBeforeMark = pendingApi.calls;
          ctx.mark();
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
          injectMany("WARNING", RESYNC_BUFFER_LIMIT + 5, { message: "恢复期洪泛" });
          await flushAll();
          ctx.checks.questionSurvivedBuffer = ctx.events.resyncBuffer.some(
            (event) => event.type === "QUESTIONS_CHANGED",
          );
          // 恢复轮失败：没有有效快照 → 不得补读、不得清空已有问题
          held.fail(new Error("snapshot failed"));
          await until(() => !ctx.events.resyncing, "RESYNC 同步失败结束");
          await flushAll();
          ctx.checks.callsAfterFailedRestore = pendingApi.calls;
          ctx.checks.groupAfterFailedRestore = String(ctx.questions.pending?.questionGroupId ?? "");
        },
      ),
  },
  {
    name: "collapse-then-same-group-refresh",
    description: "收起后同组刷新不自行重开，新组才重开",
    run: () =>
      withFreshApp(
        "collapse-then-same-group-refresh",
        "收起后同组刷新不自行重开，新组才重开",
        { pendingGetDelta: 2, finalGroupId: "qgrp_new", visible: true },
        async (ctx) => {
          pendingApi.setValue(waitingPending(group("qgrp_1"), 1));
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_1", state: "waiting" });
          await settlePending();
          ctx.questions.setDraft("qgrp_1", "q1", "草稿内容");
          ctx.questions.collapse();
          ctx.checks.visibleBeforeChange = ctx.questions.visible;
          ctx.checks.callsBeforeMark = pendingApi.calls;

          pendingApi.setValue(waitingPending(group("qgrp_1"), 2));
          ctx.mark();
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_1", state: "waiting" });
          await flushAll();
          ctx.checks.visibleAfterSameGroupRefresh = ctx.questions.visible;
          ctx.checks.draftAfterSameGroupRefresh = ctx.questions.draftFor("qgrp_1", "q1");
          ctx.checks.callsAfterSameGroupRefresh = pendingApi.calls;

          pendingApi.setValue(waitingPending(group("qgrp_new"), 3));
          inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
          await flushAll();
          ctx.checks.visibleAfterNewGroupRefresh = ctx.questions.visible;
          ctx.checks.callsAfterNewGroupRefresh = pendingApi.calls;
        },
      ),
  },
  {
    name: "event-layer-only",
    description: "只接事件层（不挂 App）注入同一条变化：对照双入口",
    run: async () => {
      resetTransport();
      pendingApi.reset();
      pendingApi.setValue(emptyPending(0));
      runtimeApi.reset();
      const startedAt = performance.now();
      const started = await mountEventStoreOnly();
      await flushAll();
      pendingApi.reset();
      pendingApi.setValue(waitingPending(group("qgrp_new"), 1));
      const injectedAt = performance.now();
      inject("QUESTIONS_CHANGED", { questionGroupId: "qgrp_new", state: "waiting" });
      await flushAll();
      await settlePending();
      const snapshot = await snapshotQuestions();
      return {
        scenario: "event-layer-only",
        description: "只接事件层（不挂 App）注入同一条变化：对照双入口",
        pendingGetDelta: snapshot.calls,
        maxConcurrentPendingGets: snapshot.maxInFlight,
        eventToStableMs: Number((lastResolvedElapsed(injectedAt) || performance.now() - startedAt).toFixed(1)),
        finalGroupId: snapshot.pendingGroupId,
        visible: snapshot.visible,
        blocked: snapshot.blocked,
        lastError: snapshot.lastError,
        expected: { pendingGetDelta: 1, finalGroupId: "qgrp_new", visible: false },
        checks: { startedAt: Number(startedAt.toFixed(1)) },
      } satisfies ScenarioMetric;
    },
  },
];

/** 顺序跑全部场景（探针与集成测试共用）。 */
export async function runAllScenarios(): Promise<ScenarioMetric[]> {
  const results: ScenarioMetric[] = [];
  for (const scenario of REFRESH_SCENARIOS) {
    results.push(await scenario.run());
  }
  return results;
}