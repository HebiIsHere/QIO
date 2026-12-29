/**
 * 退出守卫（R9 契约 §11，W5；QIO 退出专项扩展为两阶段）。
 *
 * 独立成模块的原因：API 客户端、SSE 客户端与桌面服务都要问「现在处于退出哪一步」，
 * 但 API 客户端不能反过来依赖桌面服务（会形成循环）。这里只放纯内存状态，
 * 不碰后端、不碰 Tauri。
 *
 * 阶段：
 * - idle      ：正常使用；
 * - preparing ：已决定退出/壳要求准备退出：冻结新操作，阻止新 turn / 业务写请求，
 *               但放行互动板草稿保存与退出接口。保存失败 / 壳 abort 时可以安全取消回 idle；
 * - final     ：最终不可撤销守卫：保存已完成（或壳已进入关闭），不再放行草稿保存，
 *               不再建立新的 SSE 连接；只有壳确认 abort / 「后端未 shutdown」的状态对账
 *               才能把守卫恢复为 idle。
 *
 * 旧的 10s 「退出没完成就算失败」超时已经移除：正常退出预算远大于 10s，
 * 由壳事件 / qio_quit_status 决定失败态；前端只在 4s 后主动对账一次状态：
 * 仍在 closing/preparing 就进入「仍在收尾」明确状态（继续等待可用，不误报失败），
 * failed → 最终失败处理态，状态不可用 → 「无法确认退出状态」处理态（均 ≤5s 给出反馈）。
 */

export type CloseBehavior = "ask" | "tray" | "quit";

/** 关闭行为的三档（契约 §11）：每次询问 / 最小化到托盘 / 直接退出。 */
export const CLOSE_BEHAVIOR_OPTIONS: { value: CloseBehavior; label: string; desc: string }[] = [
  {
    value: "ask",
    label: "每次询问",
    desc: "关闭主窗口时弹出确认框：最小化到托盘 / 退出 QIO / 取消",
  },
  {
    value: "tray",
    label: "最小化到托盘",
    desc: "关闭主窗口只隐藏窗口，QIO 与后端继续运行；托盘可恢复",
  },
  {
    value: "quit",
    label: "直接退出",
    desc: "关闭主窗口即进入真正退出流程（保存状态、有界收尾、结束后端进程树）",
  },
];

export const DEFAULT_CLOSE_BEHAVIOR: CloseBehavior = "ask";

/** 旧客户端/后端没有该字段时的保守默认：先问用户，不静默杀掉或藏起来。 */
export function normalizeCloseBehavior(value: unknown): CloseBehavior {
  return value === "tray" || value === "quit" || value === "ask"
    ? value
    : DEFAULT_CLOSE_BEHAVIOR;
}

export type QuitPhase = "idle" | "preparing" | "final";

/**
 * 壳退出流程的正常上界（与 Rust 侧协议一致）：
 * 等 ack ≤1.2s + 等 ready ≤4.0s + 后端关闭/等待总预算 15s = 20.2s。
 * 这是「什么时候才可能由壳判定 failed」的上界，不是前端显示处理态的门槛：
 * 前端 4s 就查状态并给出「仍在收尾 / 已失败 / 无法确认」的明确状态（不把正常关闭误报失败）。
 */
export const QUIT_NORMAL_COMPLETION_BUDGET_MS = 20_200;
export const QUIT_RECONCILE_AFTER_MS = 4_000;
/** 进入「仍在收尾」明确状态后，周期性向壳核对状态（不重复发起关闭）。 */
export const QUIT_STATUS_POLL_MS = 5_000;

let phase: QuitPhase = "idle";

export function quitPhase(): QuitPhase {
  return phase;
}

/** 退出流程是否已开始（preparing 或 final）—— 不再发起新的业务工作。 */
export function isQuitting(): boolean {
  return phase !== "idle";
}

export function isQuitPreparing(): boolean {
  return phase === "preparing";
}

/** 是否已进入最终不可撤销阶段（SSE 不再重连）。 */
export function isQuitFinal(): boolean {
  return phase === "final";
}

/** 进入准备阶段：冻结新操作，但允许草稿保存完成。只允许从 idle 进入。 */
export function beginQuitPreparation(): boolean {
  if (phase !== "idle") return false;
  phase = "preparing";
  return true;
}

/** 进入最终不可撤销阶段：从 idle 或 preparing 都可进入；已 final 时返回 false。 */
export function beginQuitGuard(): boolean {
  if (phase === "final") return false;
  phase = "final";
  return true;
}

/** 准备阶段本地取消（保存失败 / 还没把退出请求交给壳）：安全回 idle。 */
export function abortQuitPreparation(): boolean {
  if (phase !== "preparing") return false;
  phase = "idle";
  return true;
}

/**
 * 壳明确 abort（或状态对账证明壳已回到 idle）后恢复：只有这时 final 才允许撤销，
 * 因为协议保证 abort 只发生在后端 shutdown 之前。
 */
export function abortQuitAfterShellAbort(): boolean {
  if (phase === "idle") return false;
  phase = "idle";
  return true;
}

/** 测试 / 「壳不可用」硬失败复位；生产安全取消路径请用上面两个精确函数。 */
export function resetQuitGuard(): void {
  phase = "idle";
}

/** 退出期间仍允许发出的非 GET 请求（退出接口；preparing 还允许互动板草稿保存）。 */
export function allowsWriteDuringQuit(path: string, forPhase: QuitPhase = phase): boolean {
  if (forPhase === "idle") return true;
  const clean = path.split("?")[0] ?? path;
  if (clean === "/api/lifecycle/shutdown") return true;
  if (forPhase === "preparing" && clean.startsWith("/api/interactive/drafts/")) return true;
  return false;
}
