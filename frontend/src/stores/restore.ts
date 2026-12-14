/**
 * 运行时状态的**唯一恢复入口**（M12）。
 *
 * 为什么要有它：以前「连接建立」「RESYNC」「后端换实例」各自调不同的入口
 * （`connect().onopen` → `session.resyncTurnState()`；`RESYNC` → `events.startResync()`；
 * 实例变化 → 又一条 `startResync()`）。它们各自持有一半协议，于是：
 * 同步期间到达的实时事件有的被缓冲、有的被直接应用；旧实例的快照可能覆盖新状态；
 * 「已结束」的事项会在快照里复活成一个点不动的假待办。
 *
 * 这个模块把协议收敛成一条：
 *
 * 1. **单飞**：同一时间只跑一轮恢复；期间的重复请求只标记「完成后再来一轮」，
 *    绝不并发第二个快照请求；
 * 2. **generation**：每一轮领一个代次；外部失效（重连 / 显式 reset）会让代次 +1，
 *    迟到的旧结果整段丢弃并自动重来一轮 —— 旧快照不得覆盖新状态；
 * 3. **旧实例丢弃**：快照返回时若本地已经采用了**更新的实例**（例如同步期间
 *    缓冲事件里的 TURN_QUEUE 带来了新实例），这份属于旧实例的快照不应用，直接重来；
 * 4. **同步期间缓冲事件**：同步开始后到达的实时事件先进入缓冲区
 *    （`events.resyncBuffer`，有明确上限），快照应用完再按到达顺序补放 ——
 *    所以「同步期间结束的事项」不会被随后返回的旧快照复活；
 * 5. **覆盖全部权威状态**：turn 队列、待审批、独立任务、工具执行事实、叙事、
 *    上次没执行完的用户消息与「那次操作没执行」的审批，一次拉齐；
 * 6. **可恢复记录收件箱**：快照里的 `orphaned_turns` 与专用接口
 *    `/api/recovery/records` 并成**同一份**清单，并按「已解决 id 集合」过滤 ——
 *    旧快照不得复活已处理记录；专用接口失败时快照里的孤儿仍可见；
 * 7. **服务端丢失待答通知**：RESYNC 控制事件（关键事件溢出 / 重放游标过期）表示
 *    服务端事件流已不完整，被丢弃的 QUESTIONS_CHANGED 客户端根本收不到。
 *    Events store 通过可选的 RestoreOptions 传入「本次需要核对待答状态」，恢复在
 *    有效快照 + 按序重放完成后才判断是否已有覆盖最近一次丢失的读取，没有才补读一次。
 *
 * 首次连接、页面刷新、普通重连、RESYNC、实例变化全部走 `restoreRuntimeState(reason)`。
 */
import { resetBackend } from "../services/backend";
import { api } from "../services/api";
import { RESYNC_NOTICE, RESYNC_NOTICE_DELAY_MS, useEventStore } from "./events";
import { useSessionStore } from "./session";
import { useQuestionsStore } from "./questions";

export type RestoreReason =
  | "connect"
  | "refresh"
  | "reconnect"
  | "resync"
  | "instance-change"
  | (string & {});

/**
 * 恢复入口的显式控制信号（可选）。
 *
 * 只有 Events store 收到**服务端** RESYNC 控制事件（事件流在服务端已不完整、
 * 待答通知可能已丢失）时才传 questionsNeedCheck=true。启动 / 重连 / 手动同步
 * 等入口不传 —— 「reason === "resync"」这个字符串在所有这些入口都会出现，
 * 不能当成「服务端丢过事件」的判据。
 */
export interface RestoreOptions {
  /**
   * 本次恢复必须核对待答状态（GET /api/questions/pending）。
   *
   * 快照（GET /api/runtime/state）不含待答状态；服务端丢失的 QUESTIONS_CHANGED
   * 客户端根本收不到，恢复缓冲里也就没有可重放的通知。首次进入按此初始化，
   * 已有恢复在跑时逻辑或合并，跨内部轮次保留，恢复结束清理。
   */
  questionsNeedCheck?: boolean;
}

export interface RestoreOutcome {
  ok: boolean;
  reason: string;
  /** 本轮结束时生效的代次 */
  generation: number;
  /** 实际完成的快照轮数（不含被丢弃的轮次） */
  rounds: number;
  /** 有结果被丢弃时说明原因（旧代次 / 旧实例） */
  discarded?: "stale-generation" | "stale-instance";
}

/** 恢复代次：每开始一轮 +1；`invalidateRestore()` 也会 +1（让在飞的旧结果作废）。 */
let generation = 0;
/** 当前正在跑的那一轮（单飞句柄）。 */
let running: Promise<RestoreOutcome> | null = null;

let completedRounds = 0;

/** 当前代次（测试与诊断用）。 */
export function restoreGeneration(): number {
  return generation;
}

/** 是否有恢复在飞（单飞状态的只读视图）。 */
export function isRestoring(): boolean {
  return running !== null;
}

/** 已完成（未被丢弃）的快照轮数，诊断用。 */
export function restoreRoundCount(): number {
  return completedRounds;
}

/**
 * 让**在飞的**恢复结果全部作废（代次 +1）。
 *
 * 用在「连接被断开 / 事件流重建 / 页面重新进入」这类外部失效上：旧连接上发出的
 * 快照请求可能带回旧实例、旧 revision 的数据，绝不能覆盖新的本地状态。
 */
export function invalidateRestore(): number {
  generation += 1;
  return generation;
}

/**
 * 恢复入口。并发调用是**单飞**的：后来者只会登记「完成后再来一轮」，
 * 并拿到同一轮的结果。
 */
export async function restoreRuntimeState(
  reason: RestoreReason = "resync",
  options: RestoreOptions = {},
): Promise<RestoreOutcome> {
  const events = useEventStore();
  if (running) {
    // 单飞：重复请求只做标记（并在本轮结束时按顺序补放缓冲事件）。
    // 注意：这里绝不能建提示定时器 —— 以前每次重复 RESYNC 都会留下一个
    // 没人清理的 graceTimer（稍后可能写出一条过期提示）。
    events._resyncAgain = true;
    /**
     * 已有恢复在跑：新的控制信号必须在**提前返回前**合并进去。
     * 不能「先置位再被初始化清零」—— 首次初始化只在没有 running 时发生。
     */
    events.resyncQuestionsCheck =
      events.resyncQuestionsCheck || Boolean(options.questionsNeedCheck);
    return running;
  }

  const session = useSessionStore();
  session.resyncState = "resyncing";
  /**
   * 同步提示只在**真的卡住**时才出现：同步通常几十毫秒就完成，
   * 立刻写提示会被随后清掉、用户什么都看不到。超过宽限期还没完成才说话。
   */
  const notice = RESYNC_NOTICE;
  const graceTimer = setTimeout(() => {
    if (session.resyncState === "resyncing") session.warning = notice;
  }, RESYNC_NOTICE_DELAY_MS);
  /**
   * 恢复期的「待答变化」标记在本轮恢复开始时清零，之后**跨 runRestore 的内部轮次
   * （do/while rounds）累积**：每轮开始的 resyncDroppedEvents 清零不影响它。
   * 快照（GET /api/runtime/state）不含待答状态，靠它决定恢复结束后要不要补读。
   */
  events.resyncQuestionsChanged = false;
  events.resyncQuestionsDropped = 0;
  events.resyncQuestionsReplayed = false;
  events.resyncQuestionsReplayCoveredLoss = -1;
  events.resyncQuestionsLastChangeReadSeq = -1;
  /**
   * 首次进入：按**本次信号**初始化「待答状态需核对」标记（不是靠 reason 字符串）。
   * 该标记跨 runRestore 的 do/while 轮次保留，不能依赖每轮清零的 resyncDroppedEvents。
   */
  events.resyncQuestionsCheck = Boolean(options.questionsNeedCheck);
  events.resyncing = true;

  const outcome = runRestore(reason, notice);
  running = outcome;
  let settled: RestoreOutcome | null = null;
  try {
    settled = await outcome;
    return settled;
  } finally {
    // 顺序固定：先清提示定时器、再解除缓冲，最后才放开单飞锁。
    clearTimeout(graceTimer);
    events.resyncing = false;
    events.flushResyncBuffer();
    running = null;
    /**
     * 恢复期「待答状态需要核对」的两个来源：
     * * 服务端明确告知事件流不完整（RESYNC，经 RestoreOptions.questionsNeedCheck 传入的独立信号）；
     * * 恢复期到达过待答变化、却没有随按序重放被分发（旧口径：被 500 条缓冲上限淘汰）。
     *
     * 判定全部在**有效快照被采用 + 按序重放完成之后**进行。两种来源的覆盖关系必须
     * **分开算** —— 混在一起时，重连触发的那次读取（序号比后来才抵达的变化更大）会被
     * 误当成「那条新变化也读过了」，于是新增问题看不见、已解决的问题继续阻塞：
     * 1. 服务端丢失：重放里的 QUESTIONS_CHANGED 触发的读取覆盖到最近一次丢失
     *    （resyncQuestionsReplayCoveredLoss === lossSeq）→ 复用；
     * 2. 服务端丢失：最近一次丢失之后（按读取**开始顺序**，不用墙钟）已有读取开始
     *    —— 重连/启动补读、业务读取都算 → 复用，不再多发一次；
     * 3. 恢复期到达的变化：只有**变化抵达之后才发起**的读取（序号 > 抵达时序号）才算
     *    覆盖；重连/启动读到、早于变化发出的读取序号不大于它 → 仍然补读。
     *
     * 两种来源合起来**最多补读一次**（一次 refresh 读到的就是最新权威状态）。
     * 早于丢失的在飞读取序号更小，不算覆盖（它会带来丢失前的旧状态）。
     * 恢复失败（没有有效快照）不补读，也不清空已有问题、答案或草稿。
     */
    const questions = useQuestionsStore();
    const seq = questions.readSeq;
    const lossSeq = events.resyncQuestionsLossSeq;
    const serverLoss = events.resyncQuestionsCheck && lossSeq > 0;
    const replayCoversLoss =
      events.resyncQuestionsReplayed && events.resyncQuestionsReplayCoveredLoss === lossSeq;
    const needServerRead =
      serverLoss && !replayCoversLoss && seq <= events.resyncQuestionsLostReadSeq;
    const needBufferedRead =
      events.resyncQuestionsChanged &&
      !events.resyncQuestionsReplayed &&
      seq <= events.resyncQuestionsLastChangeReadSeq;
    if (settled?.ok && (needServerRead || needBufferedRead)) {
      void questions.refresh();
    }
    events.resyncQuestionsCheck = false;
    events.resyncQuestionsReplayCoveredLoss = -1;
    events.resyncQuestionsChanged = false;
    events.resyncQuestionsDropped = 0;
    events.resyncQuestionsReplayed = false;
    events.resyncQuestionsLastChangeReadSeq = -1;
  }
}

async function runRestore(reason: RestoreReason, notice: string): Promise<RestoreOutcome> {
  const events = useEventStore();
  const session = useSessionStore();
  let rounds = 0;
  let discarded: RestoreOutcome["discarded"];
  try {
    do {
      events._resyncAgain = false;
      // 本轮的溢出计数单独计：中间到过上限就必须再来一轮，不能静默丢事件
      events.resyncDroppedEvents = 0;
      const gen = ++generation;
      const instanceAtStart = session.instanceId;
      const state = await api.getRuntimeState();

      // ---- 归属校验：旧代次 / 旧实例的结果一律丢弃 ------------------
      if (gen !== generation) {
        // 期间发生了外部失效（重连 / 显式作废）→ 这份结果可能来自旧实例，丢弃重来
        discarded = "stale-generation";
        events._resyncAgain = true;
        continue;
      }
      if (
        instanceAtStart !== null &&
        session.instanceId !== null &&
        session.instanceId !== instanceAtStart &&
        state.instance_id !== session.instanceId
      ) {
        // 本地已经采用了一个**更新的实例**（缓冲区里的 TURN_QUEUE / TURN_START 带来了它）：
        // 这份旧实例的快照不能把它盖回去。
        discarded = "stale-instance";
        events._resyncAgain = true;
        continue;
      }

      const instanceBefore = session.instanceId;
      session.adoptInstance(state.instance_id);
      // 后端重启（实例变化）→ 地址与令牌都可能变：下一次请求重新解析
      if (instanceBefore && session.instanceId !== instanceBefore) resetBackend();

      // ---- 快照是权威：整份应用（队列先于其它状态，保证「在跑」的归属正确） ----
      session.applyTurnQueue(state.turn_queue);
      /**
       * R2：位置权威也在同一份快照里（state.anchor，R3 后端提供）。由
       * applyRuntimeState 交给 session.applyAuthoritativePositionSnapshot 采用：
       * 旧后端没有 anchor 字段时什么也不写（不伪造位置），同步期间缓冲的实时
       * 位置事件在 flushResyncBuffer 里按接受规则补放。
       */
      events.applyRuntimeState(state);
      // 上次没执行完的用户消息与「那次操作没执行」的审批（与队列同一份快照）。
      // 第三个参数是孤儿记录：它与 interrupted_turns 是两个出口，合并进同一份收件箱 ——
      // 专用接口失败时它们也必须在界面上看得见。
      session.applyInterruptedState(
        state.interrupted_approvals ?? [],
        state.interrupted_turns ?? [],
        state.orphaned_turns ?? [],
      );
      /**
       * 收件箱（A01 / A03 的专用接口）。它是**同一批事项的权威清单**，
       * 所以在这里一并拉齐；失败时 `loadRecoveryInbox` 内部已经把原因写在
       * `session.recoveryError` 上并保留快照里的孤儿 —— 不会把「拉不到」
       * 擦成「没有未完成的事」，也不会因为一个补充请求打断整个恢复。
       */
      await session.loadRecoveryInbox();
      // 开发任务是另一份权威状态（独立接口）：连上/抖动之后一起拉齐
      await session.refreshDevTasks();

      // 快照应用完，再按到达顺序补放同步期间缓冲的实时事件
      events.flushResyncBuffer();
      rounds += 1;
      completedRounds += 1;
    } while (events._resyncAgain);

    session.resyncState = "normal";
    // 只撤下**这条同步提示**：同步期间新到的提醒不能被顺手抹掉
    if (session.warning === notice) session.warning = null;
    return { ok: true, reason: String(reason), generation, rounds, discarded };
  } catch (e) {
    // 失败必须如实说：界面显示的状态可能已经不是最新的
    session.resyncState = "failed";
    if (session.warning === notice) session.warning = null;
    session.lastError = `状态同步失败，界面显示的状态可能不是最新的：${(e as Error).message}`;
    return { ok: false, reason: String(reason), generation, rounds, discarded };
  }
}
