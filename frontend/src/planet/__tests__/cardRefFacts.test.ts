/**
 * 卡片引用「本机已确认事实」的纯逻辑单测（R29 契约 §3.3）。
 *
 * 守的线（聊天与星球页共用同一份规则，单独锁在纯函数层）：
 * - 回执解析：refId 以事件回执为准，缺了退回摘要自带的；
 * - 事实套用：已移除的 refId 丢弃（迟到分页不回填）、改绑过的换新摘要（不回退旧版）；
 * - 移除是终态：同一 id 之后不再接受改绑；
 * - 事实有界：保留上限之外丢最早的，不让会话内无限增长。
 */
import { describe, expect, it } from "vitest";
import {
  MAX_CARD_REF_FACTS,
  applyCardRefFacts,
  cardRefFromReceipt,
  cardRefRebaseOf,
  normalizeCardRef,
  withRebasedCardRef,
  withRemovedCardRef,
  type CardRefFact,
} from "../cardRefFacts";

const REF_V3: CardRefFact = {
  refId: "ref_1",
  archiveId: "arc_3",
  cardId: "card_1",
  version: 3,
  title: "课程笔记",
  kind: "text",
  availability: "readable",
};

const REF_OTHER: CardRefFact = {
  refId: "ref_2",
  archiveId: "arc_7",
  cardId: "card_2",
  version: 7,
  title: "会议纪要",
  kind: "text",
  availability: "readable",
};

const EMPTY = { removedCardRefIds: [] as string[], rebasedCardRefs: {} as Record<string, CardRefFact> };

describe("回执解析：refId 与字段只有一个来源", () => {
  it("事件回执的 refId 优先；缺了才退回摘要自带的", () => {
    expect(cardRefFromReceipt("ref_1", { ...REF_V3, version: 4 })?.refId).toBe("ref_1");
    expect(cardRefFromReceipt("", REF_V3)?.refId).toBe("ref_1");
    // 两者都没有 = 不构造幽灵引用
    expect(cardRefFromReceipt("  ", null)).toBeNull();
    expect(cardRefFromReceipt("", { ...REF_V3, refId: "" })).toBeNull();
  });

  it("版本取整、可用性未知按 retryable（不谎报已清理）", () => {
    const normalized = normalizeCardRef("ref_9", {
      ...REF_V3,
      refId: "",
      version: 4.9,
      availability: "unknown" as CardRefFact["availability"],
    });
    expect(normalized?.version).toBe(4);
    expect(normalized?.availability).toBe("retryable");
  });

  it("改绑回执 → 定位用的 refId + 归一化摘要", () => {
    const rebased = cardRefRebaseOf({
      refId: "ref_1",
      previousArchiveId: "arc_3",
      reference: { ...REF_V3, archiveId: "arc_4", version: 4 },
    });
    expect(rebased).toEqual({
      refId: "ref_1",
      reference: { ...REF_V3, archiveId: "arc_4", version: 4 },
    });
    // 回执缺摘要 / 缺 id：什么都不改
    expect(cardRefRebaseOf({ refId: "ref_1" })).toBeNull();
    expect(cardRefRebaseOf({ reference: { ...REF_V3, refId: "" } })).toBeNull();
  });
});

describe("事实套用：迟到响应按 refId 校正", () => {
  it("没有事实时原样返回同一个数组（不改入参、不多分配）", () => {
    const refs = [REF_V3, REF_OTHER];
    expect(applyCardRefFacts(refs, EMPTY)).toBe(refs);
  });

  it("已移除的丢弃、改绑过的换新摘要，其它引用原样保留", () => {
    const removed = withRemovedCardRef(EMPTY, "ref_2");
    const rebased = withRebasedCardRef(removed, "ref_1", { ...REF_V3, archiveId: "arc_4", version: 4 });
    const refs = [REF_V3, REF_OTHER];
    const out = applyCardRefFacts(refs, rebased.facts);
    expect(out).toHaveLength(1);
    expect(out[0]).toEqual({ ...REF_V3, archiveId: "arc_4", version: 4 });
    // 入参没被改动（迟到响应还能按原样重放）
    expect(refs).toHaveLength(2);
    expect(refs[0].version).toBe(3);
  });

  it("分页已反映改绑时，服务端状态（含已清理）优先于改绑回执", () => {
    // 改绑成功那一刻的回执：同一 refId 指向 arc_4，当时可读
    const facts = withRebasedCardRef(EMPTY, "ref_1", {
      ...REF_V3,
      archiveId: "arc_4",
      version: 4,
      availability: "readable",
    }).facts;

    // 副本后来按清理规则被清理：分页回同一 refId + 同一归档，最新状态是 cleaned
    const [cleaned] = applyCardRefFacts(
      [{ ...REF_V3, archiveId: "arc_4", version: 4, availability: "cleaned" }],
      facts,
    );
    expect(cleaned.availability).toBe("cleaned");

    // 之后重试 / 恢复可读：每次都采用这一份分页的服务端状态
    const [retryable] = applyCardRefFacts(
      [{ ...REF_V3, archiveId: "arc_4", version: 4, availability: "retryable" }],
      facts,
    );
    expect(retryable.availability).toBe("retryable");
    const [readable] = applyCardRefFacts(
      [{ ...REF_V3, archiveId: "arc_4", version: 4, availability: "readable" }],
      facts,
    );
    expect(readable.availability).toBe("readable");
  });

  it("分页仍是改绑前的归档时，按回执校正到目标（不看 version 大小）", () => {
    // 改绑到**更早**的版本：版本号大小不能表示回执先后，归档身份才算
    const facts = withRebasedCardRef(EMPTY, "ref_1", {
      ...REF_V3,
      archiveId: "arc_2",
      version: 2,
      availability: "readable",
    }).facts;
    const [corrected] = applyCardRefFacts([REF_V3], facts);
    expect(corrected).toEqual({ ...REF_V3, archiveId: "arc_2", version: 2, availability: "readable" });
    // 旧分页说旧归档已清理，也不能顺着它把新归档显示成已清理
    const [stale] = applyCardRefFacts([{ ...REF_V3, availability: "cleaned" }], facts);
    expect(stale).toEqual({ ...REF_V3, archiveId: "arc_2", version: 2, availability: "readable" });
  });

  it("移除是终态：同一 id 之后不再接受改绑", () => {
    const removed = withRemovedCardRef(EMPTY, "ref_1");
    const rebased = withRebasedCardRef(removed, "ref_1", { ...REF_V3, version: 9 });
    expect(rebased.reference).toBeNull();
    expect(rebased.facts.rebasedCardRefs["ref_1"]).toBeUndefined();
    expect(rebased.facts.removedCardRefIds).toContain("ref_1");
  });

  it("事实有界：超过保留上限丢最早的那条", () => {
    let facts = { removedCardRefIds: [] as string[], rebasedCardRefs: {} as Record<string, CardRefFact> };
    for (let index = 0; index <= MAX_CARD_REF_FACTS; index += 1) {
      facts = withRebasedCardRef(facts, `ref_${index}`, { ...REF_V3, refId: `ref_${index}` }).facts;
    }
    expect(Object.keys(facts.rebasedCardRefs)).toHaveLength(MAX_CARD_REF_FACTS);
    expect(facts.rebasedCardRefs["ref_0"]).toBeUndefined();
  });
});
