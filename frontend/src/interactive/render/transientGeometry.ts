/**
 * 手势临时几何覆盖（R5 §10.3，纯函数，无 Vue / DOM）。
 *
 * 只有真正被手势移动 / 缩放的对象才进入覆盖表；其余卡片直接读正式几何。
 * 覆盖优先级与 S 的 displayRect 逐项一致：单卡尺寸预览 > 组缩放预览槽位 > 拖动（单卡或整组成员）。
 * 输出不写回板面、不修改输入；无手势时返回同一个空表（零分配）；单卡拖动 O(1)，组拖动 O(成员数)。
 */
import type { LayoutRect } from "../cardLayout";

export interface TransientCardLike { id: string; x: number; y: number; w: number; h: number; }
export interface TransientDragInput { cardId: string; x: number; y: number; moved: boolean; }
export interface TransientResizeInput { cardId: string; box: LayoutRect; }
export interface TransientGroupDragInput { groupId: string; moved: boolean; delta: { x: number; y: number }; }
export interface TransientGroupResizeInput { groupId: string; slots?: Readonly<Record<string, LayoutRect>> | null; }

export interface TransientGeometryInput {
  drag?: TransientDragInput | null;
  resize?: TransientResizeInput | null;
  groupDrag?: TransientGroupDragInput | null;
  groupResize?: TransientGroupResizeInput | null;
  /** 按 id 取正式卡片（O(1) 索引；拖动时只查被拖的那一张）。 */
  findCard: (id: string) => TransientCardLike | null | undefined;
  /** 整组拖动的实际成员（按 board.ts::groupOfCard 的首个有效组口径过滤；只含该组成员）。 */
  membersOfGroup: (groupId: string) => readonly TransientCardLike[];
}

export const EMPTY_TRANSIENT_CARD_RECTS: ReadonlyMap<string, LayoutRect> = new Map();

export function resolveTransientCardRects(input: TransientGeometryInput): ReadonlyMap<string, LayoutRect> {
  const moved = input.drag && input.drag.moved ? input.drag : null;
  const size = input.resize ?? null;
  const groupDragState = input.groupDrag && input.groupDrag.moved ? input.groupDrag : null;
  const groupSlots = input.groupResize?.slots ?? null;
  if (!moved && !size && !groupDragState && !groupSlots) return EMPTY_TRANSIENT_CARD_RECTS;
  const overrides = new Map<string, LayoutRect>();
  if (moved) {
    const card = input.findCard(moved.cardId);
    if (card) overrides.set(card.id, { x: finite(moved.x, card.x), y: finite(moved.y, card.y), w: card.w, h: card.h });
  } else if (groupDragState) {
    const dx = finite(groupDragState.delta.x, 0);
    const dy = finite(groupDragState.delta.y, 0);
    if (dx !== 0 || dy !== 0) {
      for (const card of input.membersOfGroup(groupDragState.groupId)) {
        overrides.set(card.id, { x: card.x + dx, y: card.y + dy, w: card.w, h: card.h });
      }
    }
  }
  if (groupSlots) {
    for (const id in groupSlots) {
      const rect = groupSlots[id];
      if (rect) overrides.set(id, rect);
    }
  }
  if (size) overrides.set(size.cardId, size.box);
  return overrides.size ? overrides : EMPTY_TRANSIENT_CARD_RECTS;
}

function finite(value: number, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}
