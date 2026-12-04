/**
 * R27-B · 提交范围 / 对象化改动 / 交付事实的纯函数（PDF 02）。
 *
 * 这里只做展示推导，权威口径仍是服务端：范围计数对象（卡片 / 组 / 关系），
 * 不把材料条数当成改动条数；改动按**真实对象 id**（cardIds / groupId / linkId）合并，
 * 同一对象的重复事件只占一行，新增 / 修改 / 删除与「为什么不算表达」分开写。
 */
import { describe, expect, it } from "vitest";
import {
  objectChangeActionLabel,
  objectChangeRows,
  sendRangeCounts,
  sendRangeText,
} from "../submission";
import type { BoardState, Expression, VisibleRange } from "../types";
import { addCard, emptyState } from "../board";
import { participationVisibleRange } from "../board";

function expression(over: Partial<Expression> & { kind: Expression["kind"] }): Expression {
  return {
    id: "e_" + Math.random().toString(36).slice(2),
    intentBearing: true,
    summary: "",
    cardIds: [],
    groupId: null,
    linkId: null,
    ...over,
  } as Expression;
}

function rangeWith(cards: number, materials: number, links = 0, groups = 0): VisibleRange {
  const make = (kind: string, index: number) => ({ id: kind + index, kind });
  return {
    cards: [
      ...Array.from({ length: cards }, (_, i) => make("text", i)),
      ...Array.from({ length: materials }, (_, i) => make("file", i)),
    ],
    groups: Array.from({ length: groups }, (_, i) => ({ id: "g" + i, members: [] })),
    links: Array.from({ length: links }, (_, i) => ({ id: "l" + i })),
    selection: [],
    empty: cards + materials + links + groups === 0,
    notVisibleCount: 0,
  } as unknown as VisibleRange;
}

describe("提交前范围：按对象计数、文案明确对象", () => {
  it("示例口径：1 文字卡 + 1 材料 + 1 关系 → 「将发送 1 文字卡 · 1 材料 · 1 关系」", () => {
    const range = rangeWith(1, 1, 1);
    expect(sendRangeCounts(range)).toMatchObject({ notes: 1, materials: 1, links: 1, groups: 0, total: 3 });
    expect(sendRangeText(range)).toBe("将发送 1 文字卡 · 1 材料 · 1 关系");
  });

  it("材料条数不是改动条数：范围里只数对象（卡片 / 组 / 关系）", () => {
    const counts = sendRangeCounts(rangeWith(2, 3, 1, 1));
    expect(counts).toMatchObject({ notes: 2, materials: 3, groups: 1, links: 1, total: 7 });
    expect(sendRangeText(rangeWith(2, 3, 1, 1))).toBe(
      "将发送 2 文字卡 · 3 材料 · 1 组 · 1 关系",
    );
  });

  it("零项就说零项，不拿「没有改动」冒充范围", () => {
    expect(sendRangeText(rangeWith(0, 0))).toBe("将发送 0 项：本次没有纳入提交的内容");
    expect(sendRangeCounts(null).empty).toBe(true);
  });

  it("范围还没读回来时如实说读不到，不编数字", () => {
    expect(sendRangeText(null)).toContain("范围还没有读回来");
    expect(sendRangeText(null)).not.toMatch(/将发送 \d/);
  });

  it("窄窗压缩成总数，完整对象清单仍可拿到（可访问名称 / 展开核对）", () => {
    const range = rangeWith(1, 1, 1);
    expect(sendRangeText(range, { compact: true })).toBe("将发送 3 项");
    expect(sendRangeText(range, { compact: true })).not.toContain("关系");
  });
});

describe("可提交的有效改动：按真实对象 id 合并，区分新增 / 修改 / 删除", () => {
  it("同一张卡的重复事件合并成一行（3 条 layout_only → 1 行「只影响显示」）", () => {
    const rows = objectChangeRows([
      expression({ kind: "layout_only", intentBearing: false, cardIds: ["c1"], summary: "移动卡片" }),
      expression({ kind: "layout_only", intentBearing: false, cardIds: ["c1"], summary: "缩放卡片" }),
      expression({ kind: "layout_only", intentBearing: false, cardIds: ["c1"], summary: "移动卡片" }),
    ]);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ objectKind: "card", objectId: "c1", action: "display-only" });
    expect(rows[0].expressions, "合并展示不许删除审计事件").toHaveLength(3);
    expect(rows[0].excludedReason).toContain("只影响显示");
  });

  it("同一张卡先改后删：一行、动作取删除，审计事件都保留", () => {
    const rows = objectChangeRows([
      expression({ kind: "note_edited", cardIds: ["c1"], summary: "修改内容" }),
      expression({ kind: "note_deleted", cardIds: ["c1"], summary: "撤回注释" }),
    ]);
    expect(rows).toHaveLength(1);
    expect(rows[0].action).toBe("removed");
    expect(objectChangeActionLabel(rows[0].action)).toBe("删除");
    expect(rows[0].expressions).toHaveLength(2);
  });

  it("关系用 linkId、组用 groupId 合并，卡片不会被当成关系", () => {
    const rows = objectChangeRows([
      expression({ kind: "link_added", linkId: "l1", cardIds: ["c1", "c2"], summary: "新增关系" }),
      expression({ kind: "link_meaning_changed", linkId: "l1", cardIds: ["c1", "c2"], summary: "修改关系含义" }),
      expression({ kind: "group_renamed", groupId: "g1", cardIds: ["c1"], summary: "组改名" }),
    ]);
    expect(rows.map((row) => [row.objectKind, row.objectId, row.action])).toEqual([
      ["link", "l1", "added"],
      ["group", "g1", "updated"],
    ]);
  });

  it("不构成表达的变化写明原因，作为表达的也写明（不靠颜色区分）", () => {
    const rows = objectChangeRows([
      expression({ kind: "material_added", intentBearing: false, cardIds: ["c1"], summary: "新增材料" }),
      expression({ kind: "note_added", intentBearing: true, cardIds: ["c2"], summary: "新增注释" }),
    ]);
    expect(rows[0].excludedReason).toContain("不作为工作请求");
    expect(rows[1].excludedReason).toBe("");
    expect(rows[1].intentBearing).toBe(true);
  });

  it("缺对象 id 的事件仍单独成行（不合并到别人身上、也不丢事件）", () => {
    const rows = objectChangeRows([
      expression({ kind: "note_added", cardIds: [], summary: "无 id 事件 A" }),
      expression({ kind: "note_added", cardIds: [], summary: "无 id 事件 B" }),
    ]);
    expect(rows).toHaveLength(2);
    expect(rows.every((row) => row.objectKind === "other")).toBe(true);
  });

  it("空输入给空结果（不编造「本次改动」）", () => {
    expect(objectChangeRows([])).toEqual([]);
    expect(objectChangeRows(null)).toEqual([]);
  });
});

describe("服务端可见范围与本地参与范围同源（范围行只读 store 派生）", () => {
  it("participationVisibleRange 是 store 的唯一来源：文字卡需参与、材料默认参与", () => {
    let state = emptyState("b1") as BoardState;
    state = addCard(state, { kind: "text", content: "参与的文字", checked: true }) as BoardState;
    state = addCard(state, { kind: "text", content: "不参与的文字", checked: false }) as BoardState;
    // 明确写成「显示但不参与」：参与状态是唯一事实源（旧 checked 只做镜像）
    state.cards[1].participation = "excluded";
    state.cards[1].hidden = false;
    state.cards[1].checked = false;
    const range = participationVisibleRange(state);
    const counts = sendRangeCounts(range);
    expect(counts.notes).toBe(1);
    expect(counts.total).toBe(1);
  });
});
