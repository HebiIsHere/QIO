/**
 * R27-B · 提交范围 / 对象化改动 / 交付事实的纯函数（PDF 02）。
 *
 * 这里只做展示推导，权威口径仍是服务端：范围计数对象（卡片 / 组 / 关系），
 * 不把材料条数当成改动条数；改动按**真实对象 id**（cardIds / groupId / linkId）合并，
 * 同一对象的重复事件只占一行，新增 / 修改 / 删除与「为什么不算表达」分开写。
 */
import { describe, expect, it } from "vitest";
import {
  changeKindLabel,
  objectChangeActionLabel,
  objectChangeRows,
  sendRangeCounts,
  sendRangeText,
  submissionObjectRows,
  summarizeChanges,
  submissionSendCounts,
} from "../submission";
import type { BoardState, Expression, VisibleRange } from "../types";
import {
  addCard,
  addLink,
  createGroup,
  emptyState,
  setCardVisibilityState,
} from "../board";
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

/** 一张参与文字卡 + 一份材料 + 一张结果卡 + 一条关系 + 一个组（均有真实 id）。 */
function richBoard(): BoardState {
  let state = emptyState("b_rich") as BoardState;
  state = addCard(state, {
    kind: "text",
    content: "第一行摘要\n第二行正文",
    checked: true,
  }) as BoardState;
  const textId = state.cards[0].id;
  state = addCard(state, { kind: "file", meta: { name: "报告.pdf" } }) as BoardState;
  const fileId = state.cards[1].id;
  state = addCard(state, {
    kind: "reply",
    content: "结果正文",
    checked: true,
    participation: "included",
  }) as BoardState;
  const replyId = state.cards[2].id;
  state = addLink(state, textId, fileId, true, "来自") as BoardState;
  state = createGroup(state, [textId, fileId], "材料组") as BoardState;
  return state;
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
      expression({ kind: "note_deleted", cardIds: ["c1"], summary: "撤回文字卡" }),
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
      expression({ kind: "note_added", intentBearing: true, cardIds: ["c2"], summary: "新增文字卡" }),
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

describe("「将发送」对象清单：同一份 range 展开、真实 id、去重与收窄", () => {
  it("卡片 / 组 / 关系都按真实对象 id 展开，名称与计数同源", () => {
    const state = richBoard();
    const range = participationVisibleRange(state);
    const rows = submissionObjectRows(range, state);
    const [textId, fileId, replyId] = state.cards.map((card) => card.id);
    const group = state.groups[0];
    const link = state.links[0];
    expect(rows.map((row) => row.key)).toEqual([
      "card:" + textId,
      "card:" + fileId,
      "card:" + replyId,
      "group:" + group.id,
      "link:" + link.id,
    ]);
    const byKey = new Map(rows.map((row) => [row.key, row]));
    expect(byKey.get("card:" + textId)).toMatchObject({ role: "note", label: "第一行摘要" });
    expect(byKey.get("card:" + fileId)).toMatchObject({ role: "material", label: "报告.pdf" });
    expect(byKey.get("card:" + replyId)).toMatchObject({ role: "result", label: "结果正文" });
    expect(byKey.get("group:" + group.id)).toMatchObject({
      role: "group",
      label: "材料组",
      detail: "组 · 2 张卡片",
    });
    const linkRow = byKey.get("link:" + link.id)!;
    expect(linkRow.label).toBe("第一行摘要 → 报告.pdf");
    expect(linkRow.detail).toContain("来自");
    expect(submissionSendCounts(rows)).toMatchObject({
      notes: 1,
      materials: 1,
      results: 1,
      groups: 1,
      links: 1,
      total: 5,
    });
    // 清单行数 = sendRangeText 的计数（两者由同一次展开生成）
    expect(rows).toHaveLength(sendRangeCounts(range).total);
    expect(sendRangeText(range, { rows })).toBe(
      "将发送 1 文字卡 · 1 材料 · 1 结果卡 · 1 组 · 1 关系",
    );
    expect(sendRangeText(range, { rows, compact: true })).toBe("将发送 5 项");
  });

  it("空板：清单为空、计数为 0，不编造对象", () => {
    const state = emptyState("b_empty") as BoardState;
    const range = participationVisibleRange(state);
    expect(submissionObjectRows(range, state)).toEqual([]);
    expect(sendRangeText(range)).toBe("将发送 0 项：本次没有纳入提交的内容");
  });

  it("空白文字卡：中性标签说明空白内容，不冒充有效正文", () => {
    let state = emptyState("b_blank") as BoardState;
    state = addCard(state, { kind: "text", content: "", checked: true }) as BoardState;
    const range = participationVisibleRange(state);
    const [row] = submissionObjectRows(range, state);
    expect(row).toMatchObject({ role: "note", label: "未命名文字卡", detail: "空白内容" });
  });

  it("取消参与后卡片仍可见，但不在清单里；组保留仍在范围的成员，关系随之失效", () => {
    const initial = richBoard();
    const fileId = initial.cards[1].id;
    const state = setCardVisibilityState(initial, fileId, "displayed_excluded");
    const visible = state.cards.find((card) => card.id === fileId)!;
    expect(visible.deleted, "取消参与不是删除").toBe(false);
    expect(visible.hidden, "显示但不参与").toBe(false);
    const range = participationVisibleRange(state);
    const rows = submissionObjectRows(range, state);
    expect(rows.some((row) => row.objectId === fileId)).toBe(false);
    const groupRow = rows.find((row) => row.objectKind === "group")!;
    expect(groupRow.detail).toBe("组 · 1 张卡片");
    // 关系的一端失去参与资格 → 整条关系不在清单里
    expect(rows.some((row) => row.objectKind === "link")).toBe(false);
  });

  it("隐藏对象不出现（即使旧范围里仍带着它）", () => {
    const initial = richBoard();
    const textId = initial.cards[0].id;
    const state = setCardVisibilityState(initial, textId, "hidden_excluded");
    const range = participationVisibleRange(state);
    expect(range.cards.some((card) => card.id === textId)).toBe(false);
    // 旧范围 / 过期范围里仍带着隐藏卡时，清单也要按当前板面收窄
    const staleRange = { ...range, cards: [...range.cards, initial.cards[0]] };
    const rows = submissionObjectRows(staleRange, state);
    expect(rows.some((row) => row.objectId === textId)).toBe(false);
  });

  it("失去有效端点的关系不出现（旧范围里带着也不出现）", () => {
    const initial = richBoard();
    const fileId = initial.cards[1].id;
    const link = initial.links[0];
    const range = participationVisibleRange(initial);
    const withoutEndpoint = {
      ...initial,
      cards: initial.cards.filter((card) => card.id !== fileId),
    };
    const staleRange = { ...range, links: [link] };
    const rows = submissionObjectRows(staleRange, withoutEndpoint);
    expect(rows.some((row) => row.key === "link:" + link.id)).toBe(false);
    expect(rows.some((row) => row.objectId === fileId)).toBe(false);
  });

  it("同一对象 id 只出现一次（重复范围条目被去重，列表键稳定）", () => {
    const state = richBoard();
    const range = participationVisibleRange(state);
    const duplicated = { ...range, cards: [...range.cards, range.cards[0], range.cards[0]] };
    const rows = submissionObjectRows(duplicated, state);
    expect(rows).toHaveLength(range.cards.length + range.groups.length + range.links.length);
    expect(new Set(rows.map((row) => row.key)).size).toBe(rows.length);
  });
});

describe("改动行：用户可读映射与真实对象名", () => {
  it("blank_card_added 映射为「空白卡片，不计入提交内容」，未知枚举回退「其他变化」", () => {
    const blank = objectChangeRows([
      expression({
        kind: "blank_card_added",
        intentBearing: false,
        cardIds: ["c_blank"],
        summary: "新增空白卡（本身不计为有效提交内容）",
      }),
    ]);
    expect(blank[0]).toMatchObject({
      action: "display-only",
      excludedReason: "空白卡片，不计入提交内容",
      objectName: "未命名文字卡",
    });
    expect(blank[0].expressions).toHaveLength(1);
    expect(changeKindLabel("blank_card_added")).toBe("空白卡片");
    expect(changeKindLabel("future_event" as never)).toBe("其他变化");

    const unknown = objectChangeRows([
      expression({
        kind: "future_event" as never,
        intentBearing: true,
        cardIds: ["c9"],
        summary: "future_event",
      }),
    ]);
    expect(unknown[0].excludedReason).toBe("其他变化");
    expect(unknown[0].objectName).toBe("未命名卡片");
  });

  it("有板面状态时用真实对象名；没有时退回摘要里的对象描述，不直出枚举", () => {
    const state = richBoard();
    const textId = state.cards[0].id;
    const named = objectChangeRows(
      [expression({ kind: "note_added", cardIds: [textId], summary: "新增文字卡：第一行摘要" })],
      { state },
    );
    expect(named[0].objectName).toBe("第一行摘要");

    const fallback = objectChangeRows([
      expression({ kind: "note_added", cardIds: ["gone"], summary: "新增文字卡：本次要提交的那条" }),
    ]);
    expect(fallback[0].objectName).toBe("本次要提交的那条");

    const raw = objectChangeRows([
      expression({ kind: "future_event" as never, cardIds: ["gone"], summary: "future_event" }),
    ]);
    expect(raw[0].objectName).not.toContain("future_event");
  });

  it("摘要不把空白卡算作有效表达（即使服务端事件带了 intentBearing）", () => {
    const summary = summarizeChanges([
      expression({ kind: "blank_card_added", intentBearing: true, cardIds: ["c_blank"], summary: "新增空白卡" }),
      expression({ kind: "note_added", intentBearing: true, cardIds: ["c_note"], summary: "新增文字卡：真实内容" }),
      expression({ kind: "blank_card_added", intentBearing: true, cardIds: ["c_blank2"], summary: "新增空白卡" }),
    ]);
    expect(summary.bearingCount).toBe(1);
    expect(summary.headline).toContain("1 项有效表达");
    expect(summary.headline).toContain("2 项空白卡只保留在板面，不计入提交内容");
    expect(summary.headline).not.toContain("3 项有效表达");
  });
});
