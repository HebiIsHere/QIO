/**
 * 消息流「简短执行记录」→ 左侧任务栏定位的接线桥（B 提供，Lead/A 集成时注册）。
 *
 * 为什么是桥而不是直接 import：左栏任务 store 属于 A（conversationTasks），
 * 消息流属于 B；两边在同一屏上，但代码归属不同。这里只暴露可注册的定位函数，
 * 没有注册时按钮不渲染 —— 不出现点不动的假按钮，也不复制一套任务状态。
 *
 * 集成方式（Lead 在 ConversationView.vue 里，A 的 store 就绪后）：
 *   registerExecutionTaskLocator(
 *     (ref) => taskStore.focusTask(`${ref.source}:${ref.sourceId}`),
 *     (ref) => taskStore.hasTask(`${ref.source}:${ref.sourceId}`),
 *   );
 * - 定位函数返回 Promise<boolean>：true = 左侧确实定位到了对应任务；
 * - 可定位函数是**同步的**，只读任务栏已经拿到的权威快照：后端不会生成条目的调用
 *   （例如 memory_search / 被过滤的瞬时失败）不显示「在任务栏查看」。
 */
export interface ExecutionTaskRef {
  /** 任务来源：工具调用 / 独立任务（与契约 TaskSource 对齐） */
  source: "tool" | "subagent";
  /** 来源 id：工具调用 id 或独立任务 id */
  sourceId: string;
  /** 这条执行记录属于哪一轮（归档任务定位历史时可能需要） */
  turnId: string | null;
  /** 展示用标题（找不到任务时给用户一句人话） */
  title?: string;
}

/**
 * 结果同时给出「是否真的定位到」与可直接展示的准确说明。
 * 消息卡只显示这一处；任务列表不可用时不能笼统说成「未找到」。
 */
export interface ExecutionTaskLocateResult {
  ok: boolean;
  message: string;
}
export type ExecutionTaskLocator = (
  ref: ExecutionTaskRef,
) =>
  | ExecutionTaskLocateResult
  | boolean
  | Promise<ExecutionTaskLocateResult | boolean>;

/** 同步判断：这条执行记录是否已经出现在任务栏的真实条目里。 */
export type ExecutionTaskLocatable = (ref: ExecutionTaskRef) => boolean;

let locator: ExecutionTaskLocator | null = null;
let locatable: ExecutionTaskLocatable | null = null;

export function registerExecutionTaskLocator(
  fn: ExecutionTaskLocator | null,
  canLocate?: ExecutionTaskLocatable | null,
): void {
  locator = fn;
  locatable = canLocate ?? null;
}

export function hasExecutionTaskLocator(): boolean {
  return locator !== null;
}

/**
 * 这条执行记录现在是否**可能**定位到左侧任务。
 *
 * 只有注册了定位函数才会被问；没有注册可定位函数时保留旧的「有记录 id 就显示」
 * 行为（单测 / 旧集成不会因为缺第二个参数而失去按钮）。真实页面一定注册两者，
 * 因此 memory_search 这类后端不会生成任务条目的调用不会出现按钮。
 */
export function isExecutionTaskLocatable(ref: ExecutionTaskRef | null): boolean {
  if (!locator || !ref) return false;
  if (!locatable) return true;
  try {
    return locatable(ref) === true;
  } catch {
    return false;
  }
}

/**
 * 等待定位流程结束。`ok` = 左侧已定位并高亮；失败时 `message` 是唯一一处准确提示。
 * 兼容旧的布尔接线：true → ok，false → 「未找到对应任务」。
 */
export async function locateExecutionTask(
  ref: ExecutionTaskRef,
): Promise<ExecutionTaskLocateResult> {
  if (!locator) return { ok: false, message: "未找到对应任务" };
  try {
    const result = await locator(ref);
    if (typeof result === "boolean") {
      return { ok: result, message: result ? "" : "未找到对应任务" };
    }
    return {
      ok: result.ok === true,
      message: result.ok === true ? "" : String(result.message || "未找到对应任务"),
    };
  } catch {
    return { ok: false, message: "未找到对应任务" };
  }
}
