/**
 * [Phase 3B Agent C] 图片显示回执账本（纯内存，无 DOM / Vue）。
 *
 * 用途：图片比例（meta.display）首次由解码结果确定后，同一身份只允许写一次。
 * 账本由 Lead 按板持有：BoardCard 重挂载后仍记得已写过的身份；离开板时 clear/丢弃。
 * 身份 = boardId + cardId + attachmentId + attachmentVersion；新附件版本可再次写。
 */
import type { BoardCard } from "../types";

export interface ImageDisplayReceiptLedger {
  /** 首次 claim 返回 true 并记账；同一身份后续返回 false。空 / 非法身份不记账。 */
  claim(cardId: string, attachmentId: string, attachmentVersion: string): boolean;
  has(cardId: string, attachmentId: string, attachmentVersion: string): boolean;
  /** 清理某张卡的全部回执（卡删除 / 重新关联时）。 */
  forgetCard(cardId: string): void;
  clear(): void;
  size(): number;
}

const SEP = "\u001f";
function part(value: unknown): string {
  return typeof value === "string" || typeof value === "number" ? String(value).trim() : "";
}

function encode(...parts: unknown[]): string {
  return parts.map((value) => part(value).replace(/\\/g, "\\\\").replace(/\u001f/g, "\\u001f")).join(SEP);
}

/** 稳定回执键；各字段含分隔符不会碰撞。 */
export function imageDisplayReceiptKey(
  boardId: string,
  cardId: string,
  attachmentId: string,
  attachmentVersion: string,
): string {
  return encode(boardId, cardId, attachmentId, attachmentVersion);
}

function fileBlock(meta: Record<string, unknown> | null | undefined): Record<string, unknown> {
  const block = meta?.file;
  return block && typeof block === "object" ? (block as Record<string, unknown>) : {};
}

/**
 * 卡片当前附件版本：与 BoardCard / CardInlinePreview 既有口径一致，
 * 读取 meta.file.version ?? meta.file.attachmentVersion（并接受 snake_case），再回退卡片 version。
 * 不猜测内容哈希；缺省返回空串（空身份不得写回执）。
 */
export function attachmentVersionOf(card: Pick<BoardCard, "meta" | "version"> | null | undefined): string {
  if (!card) return "";
  const block = fileBlock(card.meta);
  const candidates: unknown[] = [block.version, block.attachmentVersion, block.attachment_version, card.version];
  for (const candidate of candidates) {
    if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
    if (typeof candidate === "number" && Number.isFinite(candidate)) return String(candidate);
  }
  return "";
}

export function createImageDisplayReceiptLedger(boardId: string): ImageDisplayReceiptLedger {
  const board = part(boardId);
  const receipts = new Set<string>();
  function keyFor(cardId: string, attachmentId: string, attachmentVersion: string): string | null {
    if (!board) return null;
    const c = part(cardId);
    const a = part(attachmentId);
    const v = part(attachmentVersion);
    if (!c || !a || !v) return null;
    return imageDisplayReceiptKey(board, c, a, v);
  }
  return {
    claim(cardId, attachmentId, attachmentVersion) {
      const k = keyFor(cardId, attachmentId, attachmentVersion);
      if (k === null || receipts.has(k)) return false;
      receipts.add(k);
      return true;
    },
    has(cardId, attachmentId, attachmentVersion) {
      const k = keyFor(cardId, attachmentId, attachmentVersion);
      return k !== null && receipts.has(k);
    },
    forgetCard(cardId) {
      const c = part(cardId);
      if (!c || !board) return;
      const prefix = encode(board, c);
      for (const k of [...receipts]) {
        if (k === prefix || k.startsWith(prefix + SEP)) receipts.delete(k);
      }
    },
    clear() {
      receipts.clear();
    },
    size() {
      return receipts.size;
    },
  };
}
