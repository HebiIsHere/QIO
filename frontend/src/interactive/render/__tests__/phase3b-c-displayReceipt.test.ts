// @vitest-environment node
/**
 * [Phase 3B Agent C] 图片显示回执账本：同一身份只写一次，跨 BoardCard 重挂载保留。
 */
import { describe, expect, it } from "vitest";
import {
  attachmentVersionOf,
  createImageDisplayReceiptLedger,
  imageDisplayReceiptKey,
} from "../displayReceipt";
import type { BoardCard } from "../../types";

function card(meta: Record<string, unknown> = {}, over: Partial<BoardCard> = {}): BoardCard {
  return {
    id: "c1", kind: "file", content: "", meta, x: 0, y: 0, w: 100, h: 100,
    checked: false, hidden: false, folded: false, bookmarked: false, deleted: false,
    createdAt: "", updatedAt: "", ...over,
  };
}

describe("attachmentVersionOf", () => {
  it("读取 file.version，再回退 file.attachmentVersion / attachment_version，再回退卡片 version", () => {
    expect(attachmentVersionOf(card({ file: { version: "sha256:a", attachmentVersion: "b" } }))).toBe("sha256:a");
    expect(attachmentVersionOf(card({ file: { attachmentVersion: "sha256:b" } }))).toBe("sha256:b");
    expect(attachmentVersionOf(card({ file: { attachment_version: "sha256:snake" } }))).toBe("sha256:snake");
    expect(attachmentVersionOf(card({ file: { version: 7 } }))).toBe("7");
    expect(attachmentVersionOf(card({}, { version: 3 }))).toBe("3");
    expect(attachmentVersionOf(card({ file: { version: "", attachmentVersion: "f" } }, { version: 3 }))).toBe("f");
  });
  it("缺省与非法值给空串，不凭空编造版本", () => {
    expect(attachmentVersionOf(card())).toBe("");
    expect(attachmentVersionOf(card({ file: null }, { version: Number.NaN }))).toBe("");
    expect(attachmentVersionOf(null)).toBe("");
    expect(attachmentVersionOf(card({ file: { version: null } }))).toBe("");
  });
});

describe("imageDisplayReceiptKey", () => {
  it("由 boardId + cardId + attachmentId + attachmentVersion 组成，各字段互不碰撞", () => {
    const a = imageDisplayReceiptKey("b1", "c1", "a1", "v1");
    expect(imageDisplayReceiptKey("b2", "c1", "a1", "v1")).not.toBe(a);
    expect(imageDisplayReceiptKey("b1", "c2", "a1", "v1")).not.toBe(a);
    expect(imageDisplayReceiptKey("b1", "c1", "a2", "v1")).not.toBe(a);
    expect(imageDisplayReceiptKey("b1", "c1", "a1", "v2")).not.toBe(a);
    expect(imageDisplayReceiptKey("a", "b|c", "d", "e")).not.toBe(imageDisplayReceiptKey("a", "b", "c|d", "e"));
  });
});

describe("createImageDisplayReceiptLedger", () => {
  it("同一身份首次 true、第二次 false；跨重挂载（同一账本）保留", () => {
    const ledger = createImageDisplayReceiptLedger("b1");
    expect(ledger.has("c1", "a1", "v1")).toBe(false);
    expect(ledger.claim("c1", "a1", "v1")).toBe(true);
    expect(ledger.claim("c1", "a1", "v1")).toBe(false);
    expect(ledger.has("c1", "a1", "v1")).toBe(true);
    expect(ledger.size()).toBe(1);
    // 模拟 BoardCard 卸载后重新挂载：仍用同一个板级 ledger
    const remount = ledger;
    expect(remount.claim("c1", "a1", "v1")).toBe(false);
  });

  it("新附件版本可再次写；换附件 id / 换卡仍是新回执", () => {
    const ledger = createImageDisplayReceiptLedger("b1");
    expect(ledger.claim("c1", "a1", "v1")).toBe(true);
    expect(ledger.claim("c1", "a1", "v2")).toBe(true);
    expect(ledger.claim("c1", "a2", "v2")).toBe(true);
    expect(ledger.claim("c2", "a1", "v1")).toBe(true);
    expect(ledger.size()).toBe(4);
    expect(ledger.claim("c1", "a1", "v2")).toBe(false);
  });

  it("forgetCard 清理该卡所有版本，其它卡保留；可再次 claim", () => {
    const ledger = createImageDisplayReceiptLedger("b1");
    expect(ledger.claim("c1", "a1", "v1")).toBe(true);
    expect(ledger.claim("c1", "a1", "v2")).toBe(true);
    expect(ledger.claim("c2", "a1", "v1")).toBe(true);
    ledger.forgetCard("c1");
    expect(ledger.has("c1", "a1", "v1")).toBe(false);
    expect(ledger.has("c1", "a1", "v2")).toBe(false);
    expect(ledger.has("c2", "a1", "v1")).toBe(true);
    expect(ledger.size()).toBe(1);
    expect(ledger.claim("c1", "a1", "v1")).toBe(true);
    ledger.forgetCard("nobody");
    ledger.forgetCard("");
    expect(ledger.size()).toBe(2);
  });

  it("clear 清空全部；空 / 非法身份不误写", () => {
    const ledger = createImageDisplayReceiptLedger("b1");
    for (const args of [["", "a1", "v1"], ["c1", "", "v1"], ["c1", "a1", ""], [" ", "a1", "v1"], ["c1", "  ", "v2"], ["c1", "a1", "\t"]] as const) {
      expect(ledger.claim(args[0], args[1], args[2])).toBe(false);
      expect(ledger.has(args[0], args[1], args[2])).toBe(false);
    }
    expect(ledger.claim(null as never, "a1", "v1")).toBe(false);
    expect(ledger.claim("c1", undefined as never, "v1")).toBe(false);
    expect(ledger.size()).toBe(0);
    expect(ledger.claim("c1", "a1", "v1")).toBe(true);
    expect(ledger.claim("c1", "a1", "0")).toBe(true);
    ledger.clear();
    expect(ledger.size()).toBe(0);
    expect(ledger.has("c1", "a1", "v1")).toBe(false);
    ledger.clear();
    expect(ledger.size()).toBe(0);
  });

  it("板级隔离：同一个卡 / 附件身份在不同板 ledger 各自首次 true，板级 ledger 离开释放", () => {
    const b1 = createImageDisplayReceiptLedger("b1");
    const b2 = createImageDisplayReceiptLedger("b2");
    expect(b1.claim("c1", "a1", "v1")).toBe(true);
    expect(b1.claim("c1", "a1", "v1")).toBe(false);
    expect(b2.claim("c1", "a1", "v1")).toBe(true);
    expect(b2.claim("c1", "a1", "v1")).toBe(false);
    b1.clear();
    expect(b2.has("c1", "a1", "v1")).toBe(true);
    expect(b2.claim("c1", "a1", "v1")).toBe(false);
  });

  it("同一板空 boardId 的 ledger 自身仍隔离（不跨 ledger 共享）", () => {
    const empty1 = createImageDisplayReceiptLedger("");
    const empty2 = createImageDisplayReceiptLedger("");
    expect(empty1.claim("c1", "a1", "v1")).toBe(false);
    expect(empty1.size()).toBe(0);
    expect(empty2.size()).toBe(0);
  });
});
