/**
 * 交互进行中卡片固定表（存放「此刻不能从轻量层消失」的本轮交互身份）。
 * 只存在于内存/显示态：不改 board 数据、不触发保存、不涉及普通多选。
 * conflict 的锁定键是卡片 id（冲突双方各占一个 pin）。
 */

export interface InteractionPins {
  /** 轻量卡短期激活保护：指针按下 / 双击编辑交接期间临时保留完整挂载；不是编辑态。 */
  activation: Set<string>;
  editing: Set<string>;
  dragging: Set<string>;
  resizing: Set<string>;
  composing: Set<string>;
  menuOwners: Set<string>;
  pendingFocus: Set<string>;
  activePreview: Set<string>;
  connecting: Set<string>;
  conflict: Set<string>;
}

export type InteractionPinKind = keyof InteractionPins;

export const INTERACTION_PIN_KINDS: readonly InteractionPinKind[] = [
  "activation", "editing", "dragging", "resizing", "composing", "menuOwners",
  "pendingFocus", "activePreview", "connecting", "conflict",
];

/** 每一类都是独立 Set，无共享引用。 */
export function createInteractionPins(): InteractionPins {
  return {
    activation: new Set<string>(),
    editing: new Set<string>(),
    dragging: new Set<string>(),
    resizing: new Set<string>(),
    composing: new Set<string>(),
    menuOwners: new Set<string>(),
    pendingFocus: new Set<string>(),
    activePreview: new Set<string>(),
    connecting: new Set<string>(),
    conflict: new Set<string>(),
  };
}

function validKind(kind: unknown): kind is InteractionPinKind {
  return typeof kind === "string" && (INTERACTION_PIN_KINDS as readonly string[]).includes(kind);
}

/** 规范化卡片 id：非字符串、空串、纯空白视为无效并忽略。 */
function normalizeCardId(cardId: unknown): string | null {
  if (typeof cardId !== "string") return null;
  const id = cardId.trim();
  return id.length > 0 ? id : null;
}

/** 只切换 pin 状态；invalid kind / id 一律 no-op（不抛错、不创建新类别）。 */
export function setInteractionPin(pins: InteractionPins, kind: InteractionPinKind, cardId: string, active: boolean): void {
  if (!pins || !validKind(kind)) return;
  const id = normalizeCardId(cardId);
  if (id === null) return;
  const bucket = pins[kind];
  if (!(bucket instanceof Set)) return;
  if (active) bucket.add(id);
  else bucket.delete(id);
}

/** 当前全部 pin 的只读并集（每次新建，不暴露内部可变集合）。 */
export function pinCardIds(pins: InteractionPins): ReadonlySet<string> {
  const union = new Set<string>();
  if (!pins) return union;
  for (const kind of INTERACTION_PIN_KINDS) {
    const bucket = pins[kind];
    if (!(bucket instanceof Set)) continue;
    for (const id of bucket) {
      if (normalizeCardId(id) !== null) union.add(id);
    }
  }
  return union;
}

/** 清空全部类别（保留同一批 Set 对象，调用方持有的引用仍有效）。 */
export function clearInteractionPins(pins: InteractionPins): void {
  if (!pins) return;
  for (const kind of INTERACTION_PIN_KINDS) pins[kind].clear();
}

/** 卡片删除 / 卸载时从所有类别中移除它。 */
export function removeInteractionPinCard(pins: InteractionPins, cardId: string): void {
  if (!pins) return;
  const id = normalizeCardId(cardId);
  if (id === null) return;
  for (const kind of INTERACTION_PIN_KINDS) pins[kind].delete(id);
}

/** 某张卡是否正在任一交互中（普通多选不在其中）。 */
export function isInteractionPinCard(pins: InteractionPins, cardId: string): boolean {
  const id = normalizeCardId(cardId);
  if (!pins || id === null) return false;
  for (const kind of INTERACTION_PIN_KINDS) if (pins[kind].has(id)) return true;
  return false;
}
