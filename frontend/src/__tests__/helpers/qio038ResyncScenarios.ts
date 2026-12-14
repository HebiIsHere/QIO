/**
 * QIO 0.38 第一阶段收尾 · 服务端 RESYNC 丢失问题通知的可复跑场景。
 *
 * 覆盖任务书 §三.2/§三.3 的新增场景（真实 App + 真实 Pinia events/questions +
 * 真实 stores/restore 恢复协议；只替换 SSE 传输与外部 HTTP，见 qio038QuestionsHarness.ts）：
 *
 * - 服务端新增 waiting / 旧组已 answered，通知在服务端丢失，仅收到 RESYNC；
 * - 同步期间有一次有效问题重放（不因兜底多读）；
 * - 问题通知被前端 500 条恢复缓冲淘汰（补读一次）；
 * - 相同丢失在恢复中重复通知（跨内部轮次合并为一次）；
 * - 重连与 RESYNC（replay_cursor_expired）重叠：复用重连触发的有效读取；
 * - 重放后再次丢失：两次丢失各需要一次覆盖读取；
 * - 补读失败保留旧状态、下一条真实变化恢复；
 * - 早于丢失的在飞读取不算覆盖：恢复结束后串行补读，旧结果不覆盖新状态；
 * - 同组收起 + 草稿保留；
 * - 恢复失败（无有效快照）不补读、不清空已有待答。
 *
 * 控制事件来自真实 EventBus 的采集结果（backend/tests/test_events_overflow_resync.py
 * 用 QIO_RESYNC_FIXTURE_PATH 生成 ../fixtures/qio038ResyncControlEvents.json）。
 */
import { RESYNC_BUFFER_LIMIT, useEventStore } from "../../stores/events";
import { useQuestionsStore } from "../../stores/questions";
import { useSessionStore } from "../../stores/session";
import {
  bootStable,
  breakStream,
  emptyPending,
  flushAll,
  holdNextRuntimeState,
  inject,
  injectMany,
  lastResolvedElapsed,
  mountQuestionsApp,
  openStream,
  pendingApi,
  questionGroup,
  resetTransport,
  runtimeApi,
  runtimeState,
  settlePending,
  snapshotQuestions,
  transport,
  until,
  waitingPending,
  writeApi,
  type InjectedEvent,
  type QuestionsSnapshot,
} from "./qio038QuestionsHarness";
import controlFixture from "../fixtures/qio038ResyncControlEvents.json";

/** 真实总线采集到的控制事件（原样注入，不改 id/ts/reason/message）。 */
export const RESYNC_CONTROLS = {
  overflowWaiting: controlFixture.overflow.waiting as unknown as InjectedEvent,
  overflowAnswered: controlFixture.overflow.answered as unknown as InjectedEvent,
  replayCursorExpired: controlFixture.replay_cursor_expired as unknown as InjectedEvent,
};

/** 把一条控制事件直接交给真实 events store 的传输回调（与 SSE 到达同形）。 */
export function injectControl(event: InjectedEvent): void {
  transport.onEvent?.(event);
}

export interface ResyncScenarioMetric {
  scenario: string;
  description: string;
  /** 从 mark（最后一个控制事件注入前）到最终状态期间的 pending GET 增量 */
  pendingGetDelta: number;
  /** 期间同时最多有几个 pending GET */
  maxConcurrentPendingGets: number;
  /** mark 到「最后一次 pending 读取结束」的真实耗时（毫秒） */
  eventToStableMs: number;
  finalGroupId: string;
  visible: boolean;
  blocked: boolean;
  lastError: string | null;
  expected: {
    pendingGetDelta: number;
    finalGroupId: string;
    visible: boolean;
    blocked: boolean;
  };
  checks: Record<string, unknown>;
}

interface ResyncContext {
  events: ReturnType<typeof useEventStore>;
  questions: ReturnType<typeof useQuestionsStore>;
  session: ReturnType<typeof useSessionStore>;
  /** 标记测量起点：之后的 pending GET 增量与耗时都从这里算。 */
  mark: () => number;
  checks: Record<string, unknown>;
}

export interface ResyncScenario {
  name: string;
  description: string;
  run: () => Promise<ResyncScenarioMetric>;
}

function group(id: string): ReturnType<typeof questionGroup> {
  return questionGroup({ questionGroupId: id });
}

/** 每个场景独占：重置传输/计数 → 挂载真实 App → 启动稳定（并清零计数）。 */
async function withFreshApp(
  name: string,
  description: string,
  expected: ResyncScenarioMetric["expected"],
  body: (ctx: ResyncContext) => Promise<void>,
): Promise<ResyncScenarioMetric> {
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
    const ctx: ResyncContext = {
      events: useEventStore(),
      questions: useQuestionsStore(),
      session: useSessionStore(),
      mark: () => {
        startedAt = performance.now();
        baselineCalls = pendingApi.calls;
        pendingApi.maxInFlight = pendingApi.inFlight;
        return startedAt;
      },
      checks,
    };
    await body(ctx);
    await settlePending();
    const snapshot: QuestionsSnapshot = await snapshotQuestions();
    return {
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
  } finally {
    mounted?.wrapper.unmount();
  }
}

/** 等一次真实 RESYNC 恢复完整结束（含内部 do/while 轮次与缓冲补放）。 */
async function waitResyncSettled(ctx: ResyncContext, label: string): Promise<void> {
  await until(() => !ctx.events.resyncing, label);
  await flushAll();
}

/**
 * 有界等待一个「修复后才会发生」的事件，超时返回 false（不 throw）。
 *
 * 探针要在 S（修复前）与 T（修复后）都能跑完并输出对照数据：S 上「补读还没发起」
 * 是真实结果（0 次读取），不能让它把整张测量表打断。
 */
async function untilSoft(check: () => boolean, label: string, timeoutMs = 2000): Promise<boolean> {
  try {
    await until(check, label, timeoutMs);
    return true;
  } catch {
    return false;
  }
}

function groupIdOf(ctx: ResyncContext): string {
  return String(ctx.questions.pending?.questionGroupId ?? "");
}

export const RESYNC_SCENARIOS: ResyncScenario[] = [
  {
    name: "server-loss-new-waiting",
    description: "服务端新增 waiting，通知丢失，连接保持只收到 RESYNC",
    run: () =>
      withFreshApp(
        "server-loss-new-waiting",
        "服务端新增 waiting，通知丢失，连接保持只收到 RESYNC",
        { pendingGetDelta: 1, finalGroupId: "server_new", visible: true, blocked: true },
        async (ctx) => {
          const held = holdNextRuntimeState();
          pendingApi.setValue(waitingPending(group("server_new"), 3));
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          ctx.checks.injectedControlId = RESYNC_CONTROLS.overflowWaiting.id;
          held.release();
          await waitResyncSettled(ctx, "RESYNC 同步结束");
        },
      ),
  },
  {
    name: "server-loss-resolved-answered",
    description: "旧组已 answered，通知丢失，连接保持只收到 RESYNC",
    run: () =>
      withFreshApp(
        "server-loss-resolved-answered",
        "旧组已 answered，通知丢失，连接保持只收到 RESYNC",
        { pendingGetDelta: 1, finalGroupId: "", visible: false, blocked: false },
        async (ctx) => {
          pendingApi.setValue(waitingPending(group("server_old"), 2));
          inject("QUESTIONS_CHANGED", { questionGroupId: "server_old", state: "waiting" });
          await settlePending();
          ctx.checks.blockedBefore = ctx.questions.canSend === false;
          pendingApi.setValue(emptyPending(3));
          const held = holdNextRuntimeState();
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowAnswered);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          held.release();
          await waitResyncSettled(ctx, "RESYNC 同步结束");
        },
      ),
  },
  {
    name: "server-loss-with-replay",
    description: "同步期间有一次有效问题重放：不因兜底多读",
    run: () =>
      withFreshApp(
        "server-loss-with-replay",
        "同步期间有一次有效问题重放：不因兜底多读",
        { pendingGetDelta: 1, finalGroupId: "replay_new", visible: true, blocked: true },
        async (ctx) => {
          const held = holdNextRuntimeState();
          pendingApi.setValue(waitingPending(group("replay_new"), 4));
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          inject("QUESTIONS_CHANGED", { questionGroupId: "replay_new", state: "waiting" });
          await flushAll();
          ctx.checks.bufferedQuestionEvents = ctx.events.resyncBuffer.filter(
            (event) => event.type === "QUESTIONS_CHANGED",
          ).length;
          held.release();
          await waitResyncSettled(ctx, "RESYNC 同步结束");
        },
      ),
  },
  {
    name: "server-loss-buffer-dropped",
    description: "问题通知被前端 500 条恢复缓冲淘汰：快照后补读一次",
    run: () =>
      withFreshApp(
        "server-loss-buffer-dropped",
        "问题通知被前端 500 条恢复缓冲淘汰：快照后补读一次",
        { pendingGetDelta: 1, finalGroupId: "dropped_new", visible: true, blocked: true },
        async (ctx) => {
          const held = holdNextRuntimeState();
          pendingApi.setValue(waitingPending(group("dropped_new"), 5));
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          inject("QUESTIONS_CHANGED", { questionGroupId: "dropped_new", state: "waiting" });
          injectMany("WARNING", RESYNC_BUFFER_LIMIT + 5, { message: "恢复期洪泛" });
          await flushAll();
          ctx.checks.bufferLimit = RESYNC_BUFFER_LIMIT;
          ctx.checks.questionSurvivedBuffer = ctx.events.resyncBuffer.some(
            (event) => event.type === "QUESTIONS_CHANGED",
          );
          ctx.checks.droppedWhileBuffered = ctx.events.resyncDroppedEvents;
          held.release();
          await waitResyncSettled(ctx, "RESYNC 同步结束");
        },
      ),
  },
  {
    name: "server-loss-repeated-during-recovery",
    description: "相同丢失在恢复中重复通知：跨内部轮次合并为一次",
    run: () =>
      withFreshApp(
        "server-loss-repeated-during-recovery",
        "相同丢失在恢复中重复通知：跨内部轮次合并为一次",
        { pendingGetDelta: 1, finalGroupId: "repeat_new", visible: true, blocked: true },
        async (ctx) => {
          const held = holdNextRuntimeState();
          pendingApi.setValue(waitingPending(group("repeat_new"), 6));
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          injectControl(RESYNC_CONTROLS.overflowAnswered);
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await flushAll();
          ctx.checks.roundsRequested = 1;
          held.release();
          await waitResyncSettled(ctx, "RESYNC 同步结束");
        },
      ),
  },
  {
    name: "reconnect-with-expired-cursor-resync",
    description: "重连与 RESYNC（replay_cursor_expired）重叠：复用重连触发的有效读取",
    run: () =>
      withFreshApp(
        "reconnect-with-expired-cursor-resync",
        "重连与 RESYNC（replay_cursor_expired）重叠：复用重连触发的有效读取",
        { pendingGetDelta: 1, finalGroupId: "reconnect_new", visible: true, blocked: true },
        async (ctx) => {
          breakStream();
          await flushAll();
          ctx.checks.connectedAfterBreak = ctx.events.connected;
          pendingApi.setValue(waitingPending(group("reconnect_new"), 7));
          const held = holdNextRuntimeState();
          ctx.mark();
          openStream();
          await until(() => ctx.events.resyncing, "重连恢复开始");
          await flushAll();
          ctx.checks.callsAfterReconnectRead = pendingApi.calls;
          injectControl(RESYNC_CONTROLS.replayCursorExpired);
          await flushAll();
          held.release();
          await waitResyncSettled(ctx, "重连恢复结束");
        },
      ),
  },
  {
    name: "server-loss-replay-then-second-loss",
    description: "重放后再次丢失：两次丢失各需要一次覆盖读取",
    run: () =>
      withFreshApp(
        "server-loss-replay-then-second-loss",
        "重放后再次丢失：两次丢失各需要一次覆盖读取",
        { pendingGetDelta: 2, finalGroupId: "loss_two", visible: true, blocked: true },
        async (ctx) => {
          // 第一次恢复的快照挂住：期间到达的 QUESTIONS_CHANGED 会进恢复缓冲并在快照后重放
          const baseHandler = runtimeApi.handler;
          let runtimeCalls = 0;
          const releaseFirst = { run: null as (() => void) | null };
          runtimeApi.handler = () => {
            runtimeCalls += 1;
            if (runtimeCalls === 1) {
              return new Promise<unknown>((resolve) => {
                releaseFirst.run = () => resolve(runtimeState());
              });
            }
            return Promise.resolve(runtimeState());
          };
          const firstRead = pendingApi.deferOneShot();
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          inject("QUESTIONS_CHANGED", { questionGroupId: "loss_one", state: "waiting" });
          await flushAll();
          releaseFirst.run?.();
          await waitResyncSettled(ctx, "第一次丢失的重放恢复结束");
          await until(() => pendingApi.calls >= 1, "重放的权威读取已发起");
          firstRead.resolve(waitingPending(group("loss_one"), 8));
          await settlePending();
          ctx.checks.callsBeforeSecondLoss = pendingApi.calls;
          ctx.checks.groupAfterReplay = groupIdOf(ctx);
          // 重放读取开始之后又发生第二次丢失：这次没有可重放的通知，必须再核一次
          pendingApi.setValue(waitingPending(group("loss_two"), 9));
          injectControl(RESYNC_CONTROLS.overflowAnswered);
          await waitResyncSettled(ctx, "第二次丢失的恢复结束");
          ctx.checks.secondLossReadStarted = await untilSoft(
            () => pendingApi.calls >= 2,
            "第二次丢失的补读已发起",
          );
          await settlePending();
          ctx.checks.runtimeCalls = runtimeCalls;
          runtimeApi.handler = baseHandler;
        },
      ),
  },
  {
    name: "server-loss-fallback-read-failed-then-retry",
    description: "补读失败后重试：保留旧状态，下一条真实变化恢复",
    run: () =>
      withFreshApp(
        "server-loss-fallback-read-failed-then-retry",
        "补读失败后重试：保留旧状态，下一条真实变化恢复",
        { pendingGetDelta: 2, finalGroupId: "fail_recovered", visible: true, blocked: true },
        async (ctx) => {
          pendingApi.setValue(waitingPending(group("fail_old"), 2));
          inject("QUESTIONS_CHANGED", { questionGroupId: "fail_old", state: "waiting" });
          await settlePending();
          ctx.checks.groupBeforeFailure = groupIdOf(ctx);
          const failingRead = pendingApi.deferOneShot();
          // 先挂一个空处理器：受控拒绝发生在真正读取之前，避免测试进程把它当未处理拒绝
          void failingRead.promise.catch(() => undefined);
          pendingApi.setValue(waitingPending(group("fail_lost"), 3));
          const held = holdNextRuntimeState();
          ctx.checks.callsBeforeResync = pendingApi.calls;
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          held.release();
          await waitResyncSettled(ctx, "RESYNC 同步结束");
          ctx.checks.fallbackReadStarted = await untilSoft(
            () => pendingApi.calls >= 1,
            "补读已发起",
            2500,
          );
          failingRead.reject(new Error("网络断开"));
          await settlePending();
          ctx.checks.callsAfterFailedFallback =
            pendingApi.calls - Number(ctx.checks.callsBeforeResync);
          ctx.checks.groupAfterFailedFallback = groupIdOf(ctx);
          ctx.checks.lastErrorAfterFailedFallback = ctx.questions.lastError;
          pendingApi.setValue(waitingPending(group("fail_recovered"), 4));
          inject("QUESTIONS_CHANGED", { questionGroupId: "fail_recovered", state: "waiting" });
          await settlePending();
        },
      ),
  },
  {
    name: "server-loss-stale-read-not-coverage",
    description: "早于丢失的在飞读取不算覆盖：旧结果不覆盖新状态",
    run: () =>
      withFreshApp(
        "server-loss-stale-read-not-coverage",
        "早于丢失的在飞读取不算覆盖：旧结果不覆盖新状态",
        { pendingGetDelta: 2, finalGroupId: "stale_new", visible: true, blocked: true },
        async (ctx) => {
          const staleRead = pendingApi.deferOneShot();
          const secondRead = pendingApi.deferOneShot();
          const held = holdNextRuntimeState();
          ctx.mark();
          // 早于丢失的在飞读取：返回的是丢失前的旧状态
          const inFlight = ctx.questions.refresh();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          pendingApi.setValue(waitingPending(group("stale_new"), 3));
          held.release();
          await waitResyncSettled(ctx, "RESYNC 同步结束");
          await flushAll();
          ctx.checks.callsWhileStaleInFlight = pendingApi.calls;
          staleRead.resolve(waitingPending(group("stale_old"), 2));
          ctx.checks.secondReadStarted = await untilSoft(
            () => pendingApi.calls >= 2,
            "补读在旧读取落地后串行发起",
          );
          // 第二次读取还没落地：此刻看到的必须是旧结果，而不是被当作覆盖后跳过
          ctx.checks.groupAfterStaleSettled = groupIdOf(ctx);
          ctx.checks.maxConcurrentAfterStaleSettled = pendingApi.maxInFlight;
          // 释放受控响应：T 上由串行补读消费；S（未修复）不会补读，留在队列里也能正常结束
          secondRead.resolve(waitingPending(group("stale_new"), 3));
          await inFlight;
          await settlePending();
        },
      ),
  },
  {
    name: "server-loss-same-group-collapsed-draft",
    description: "同组收起与草稿保留：RESYNC 后不自行弹开、草稿不丢",
    run: () =>
      withFreshApp(
        "server-loss-same-group-collapsed-draft",
        "同组收起与草稿保留：RESYNC 后不自行弹开、草稿不丢",
        { pendingGetDelta: 1, finalGroupId: "grp_collapse", visible: false, blocked: true },
        async (ctx) => {
          pendingApi.setValue(waitingPending(group("grp_collapse"), 2));
          inject("QUESTIONS_CHANGED", { questionGroupId: "grp_collapse", state: "waiting" });
          await settlePending();
          ctx.questions.setDraft("grp_collapse", "q1", "草稿内容");
          ctx.questions.collapse();
          ctx.checks.visibleBefore = ctx.questions.visible;
          pendingApi.setValue(waitingPending(group("grp_collapse"), 3));
          const held = holdNextRuntimeState();
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          held.release();
          await waitResyncSettled(ctx, "RESYNC 同步结束");
          ctx.checks.draftAfter = ctx.questions.draftFor("grp_collapse", "q1");
        },
      ),
  },
  {
    name: "manual-resync-no-question-check",
    description: "手动同步入口（startResync）不额外读待答：只有服务端 RESYNC 才核对",
    run: () =>
      withFreshApp(
        "manual-resync-no-question-check",
        "手动同步入口（startResync）不额外读待答：只有服务端 RESYNC 才核对",
        { pendingGetDelta: 0, finalGroupId: "", visible: false, blocked: false },
        async (ctx) => {
          // 手动/默认恢复入口与 RESYNC 同名（reason = "resync"），但**不是**服务端丢失信号：
          // 不传显式参数就不能触发待答核对补读（防止靠字符串误触发）。
          pendingApi.setValue(waitingPending(group("manual_new"), 2));
          ctx.mark();
          const startedAt = performance.now();
          await ctx.events.startResync();
          ctx.checks.manualResyncMs = Number((performance.now() - startedAt).toFixed(1));
          await waitResyncSettled(ctx, "手动同步结束");
        },
      ),
  },
  {
    name: "server-loss-restore-failure",
    description: "恢复失败（无有效快照）不补读、不清空已有待答",
    run: () =>
      withFreshApp(
        "server-loss-restore-failure",
        "恢复失败（无有效快照）不补读、不清空已有待答",
        { pendingGetDelta: 0, finalGroupId: "grp_keep", visible: true, blocked: true },
        async (ctx) => {
          pendingApi.setValue(waitingPending(group("grp_keep"), 2));
          inject("QUESTIONS_CHANGED", { questionGroupId: "grp_keep", state: "waiting" });
          await settlePending();
          ctx.checks.groupBeforeFailure = groupIdOf(ctx);
          pendingApi.setValue(waitingPending(group("grp_lost"), 3));
          const held = holdNextRuntimeState();
          ctx.mark();
          injectControl(RESYNC_CONTROLS.overflowWaiting);
          await until(() => ctx.events.resyncing, "进入 RESYNC 同步");
          held.fail(new Error("snapshot failed"));
          await waitResyncSettled(ctx, "RESYNC 同步失败结束");
          ctx.checks.resyncState = ctx.session.resyncState;
          ctx.checks.groupAfterFailure = groupIdOf(ctx);
          ctx.checks.lastError = ctx.questions.lastError;
        },
      ),
  },
];
