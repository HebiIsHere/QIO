/**
 * 建卡后的聚焦握手（SHARED_CONTRACT §2.1）。
 *
 * 为什么要一个模块：新建卡片的是「添加」菜单（AddMenu），而卡片实例与编辑器在画布上
 * （BoardCanvas / BoardCard）。两者之间没有父子关系，唯一共享的通道是 store ——
 * 所以共享焦点 API 由 B 落在 stores/interactive.ts（契约 §2.1）：
 *
 *   interface PendingCardFocus { boardId: string; cardId: string }
 *   requestCardFocus(boardId, cardId)
 *   consumePendingCardFocus(boardId, cardId)  // 仅匹配时消费并返回 true
 *   clearPendingCardFocus()
 *
 * 本模块是 A 侧唯一入口（不新造第四种状态、也不在组件里各存一份）：
 * 1. 共享 API 已经就绪 → 一律走 store，两张组件看到的是同一份待处理请求；
 * 2. 共享 API 还没合入（A 分支单独存在 / 合入顺序不同）→ 退回本模块的**等价一次性队列**，
 *    语义逐条一致：boardId + cardId 双键、消费一次即清空、跨板绝不消费。
 *
 * 两条硬约束（与契约一致）：
 * - 不用 setTimeout 猜时机：请求只在「目标卡实例挂载」这一件真实事件上被消费；
 * - 不跨板消费：boardId 必须与当前板面同时匹配，切板后旧请求作废（clearPendingCardFocus）。
 */

export interface PendingCardFocus {
  boardId: string;
  cardId: string;
}

/**
 * 共享焦点 API 的窄接口：只描述本模块要用的三个方法。
 * 用可选方法读取，保证「store 还没导出这三个方法」时也不会把整棵组件树卡在编译期 ——
 * 合入后 store 优先，本模块不再产生任何状态。
 */
export interface CardFocusApi {
  requestCardFocus?: (boardId: string, cardId: string) => void;
  consumePendingCardFocus?: (boardId: string, cardId: string) => boolean;
  clearPendingCardFocus?: () => void;
}

type FocusSource = CardFocusApi | object | null | undefined;

/** 未合入共享 API 时的本地队列：只保存「这一次」请求（同一时刻只保留一个目标）。 */
let localPending: PendingCardFocus | null = null;

function normalizeId(value: unknown): string {
  return typeof value === "string" ? value.trim() : value === null || value === undefined ? "" : String(value).trim();
}

function readApi(source: FocusSource): CardFocusApi {
  const candidate = source as CardFocusApi | null | undefined;
  if (!candidate || typeof candidate !== "object") return {};
  return {
    requestCardFocus:
      typeof candidate.requestCardFocus === "function" ? candidate.requestCardFocus.bind(candidate) : undefined,
    consumePendingCardFocus:
      typeof candidate.consumePendingCardFocus === "function"
        ? candidate.consumePendingCardFocus.bind(candidate)
        : undefined,
    clearPendingCardFocus:
      typeof candidate.clearPendingCardFocus === "function" ? candidate.clearPendingCardFocus.bind(candidate) : undefined,
  };
}

/** 本地队列里是否还有一个待消费请求（只用于诊断与测试；共享 API 就绪时恒为 false）。 */
export function hasLocalPendingCardFocus(): boolean {
  return localPending !== null;
}

/** 请求「目标卡挂载后进入编辑并聚焦正文」；同一时刻只保留一个目标。 */
export function requestCardFocus(source: FocusSource, boardId: string, cardId: string): void {
  const board = normalizeId(boardId);
  const card = normalizeId(cardId);
  if (!board || !card) return;
  const api = readApi(source);
  if (api.requestCardFocus) {
    // 共享 API 是唯一事实源：本地队列保持空，避免出现第二份待处理请求
    localPending = null;
    api.requestCardFocus(board, card);
    return;
  }
  localPending = { boardId: board, cardId: card };
}

/**
 * 目标卡实例挂载时调用：**只有 boardId 与 cardId 同时匹配**才消费并返回 true。
 * 返回 false 表示这次挂载与请求无关（不得打开别人的编辑器、也不得抢焦点）。
 */
export function consumePendingCardFocus(source: FocusSource, boardId: string, cardId: string): boolean {
  const board = normalizeId(boardId);
  const card = normalizeId(cardId);
  if (!board || !card) return false;
  const api = readApi(source);
  if (api.consumePendingCardFocus) {
    const consumed = Boolean(api.consumePendingCardFocus(board, card));
    if (consumed) localPending = null;
    return consumed;
  }
  const pending = localPending;
  if (!pending || pending.boardId !== board || pending.cardId !== card) return false;
  localPending = null;
  return true;
}

/** 作废待处理请求（切板 / 卸载 / 用户已经离开时调用）：绝不在很久之后突然抢焦点。 */
export function clearPendingCardFocus(source: FocusSource): void {
  localPending = null;
  readApi(source).clearPendingCardFocus?.();
}
