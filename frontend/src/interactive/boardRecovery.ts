/**
 * 板面待保存候选的本机恢复记录（第三轮返修 1）。
 *
 * 为什么需要它：卡片创建 / 正文写入先进入**板面候选**（dirty），正式保存要等防抖与回执。
 * 此时刷新页面，服务器上还没有这张卡；只恢复正文草稿无法还原卡片本身。
 *
 * 口径与草稿恢复一致：
 * - 按**板面**归属，记录自己的版本号（单调递增，跨刷新不复用）；
 * - 记录同时保存「与服务器一致的基线」和「待保存候选」，恢复时用既有三路合并，
 *   服务器上其他人的改动不被旧候选盖掉；
 * - 只有「这次保存真正覆盖的那一版」才允许删除（版本守卫），更新过的候选保留；
 * - 存储失败不阻塞正常保存，只如实返回失败（调用方不把它当成已恢复）。
 */
import type { BoardState } from "./types";

const PENDING_BOARD_PREFIX = "qio.board.pending.v1.";

export function pendingBoardStorageKey(boardId: string): string {
  return PENDING_BOARD_PREFIX + String(boardId || "default");
}

export interface PendingBoardRecord {
  boardId: string;
  /** 本机写入版本：每次写入单调递增，保存回执只允许清掉它覆盖的那一版 */
  version: number;
  /** 候选所基于的服务器版本（seq）；旧读取据此判断是否还能恢复 */
  baseSeq: number;
  /** 与服务器一致的基线（三路合并用） */
  base: BoardState;
  /** 待保存候选（卡片创建 / 正文写入 / 删除都在这里） */
  candidate: BoardState;
  updatedAt: number;
}

export interface PendingBoardWriteResult {
  ok: boolean;
  error?: string;
  /** 计划写入版本；失败时不是磁盘上的版本 */
  version: number;
  /** 真实落盘版本（失败时 undefined） */
  committedVersion?: number;
}

function storage(): Storage | null {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

export function readPendingBoard(boardId: string): PendingBoardRecord | null {
  const backend = storage();
  if (!backend) return null;
  let raw: string | null = null;
  try {
    raw = backend.getItem(pendingBoardStorageKey(boardId));
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<PendingBoardRecord>;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    if (typeof parsed.boardId !== "string" || parsed.boardId !== boardId) return null;
    if (!parsed.base || typeof parsed.base !== "object") return null;
    if (!parsed.candidate || typeof parsed.candidate !== "object") return null;
    const base = parsed.base as BoardState;
    const candidate = parsed.candidate as BoardState;
    if (!Array.isArray(base.cards) || !Array.isArray(candidate.cards)) return null;
    return {
      boardId,
      version: typeof parsed.version === "number" && Number.isFinite(parsed.version) ? parsed.version : 0,
      baseSeq: typeof parsed.baseSeq === "number" && Number.isFinite(parsed.baseSeq) ? parsed.baseSeq : 0,
      base,
      candidate,
      updatedAt: typeof parsed.updatedAt === "number" ? parsed.updatedAt : 0,
    };
  } catch {
    return null;
  }
}

/**
 * 写一版待保存候选。返回真实版本；存储不可用 / 配额满时返回失败（不伪造已恢复）。
 */
export function writePendingBoard(
  boardId: string,
  base: BoardState,
  candidate: BoardState,
): PendingBoardWriteResult {
  const backend = storage();
  const previous = readPendingBoard(boardId);
  const version = (previous?.version ?? 0) + 1;
  if (!backend) {
    return { ok: false, error: "本机存储不可用，刷新后可能无法恢复这次未保存的板面", version };
  }
  const record: PendingBoardRecord = {
    boardId,
    version,
    baseSeq: Number(base.seq ?? 0),
    base,
    candidate,
    updatedAt: Date.now(),
  };
  try {
    backend.setItem(pendingBoardStorageKey(boardId), JSON.stringify(record));
    return { ok: true, version, committedVersion: version };
  } catch (err) {
    return {
      ok: false,
      error: "板面恢复记录写入失败：" + ((err as Error)?.message || "原因未知"),
      version,
    };
  }
}

export type PendingBoardRemoveReason = "missing-record" | "version-guard" | "storage-failure";

export interface PendingBoardRemoveResult {
  ok: boolean;
  removed: boolean;
  reason?: PendingBoardRemoveReason;
  error?: string;
}

/**
 * 只删掉「版本仍等于 expectVersion」的恢复记录。
 * 更新过的候选（版本前进）必须保留 —— 那是用户在这次保存之后的新改动。
 */
export function removePendingBoardIfUnchanged(
  boardId: string,
  expectVersion: number,
): PendingBoardRemoveResult {
  const backend = storage();
  if (!backend) return { ok: false, removed: false, reason: "storage-failure", error: "本机存储不可用" };
  const current = readPendingBoard(boardId);
  if (!current) return { ok: true, removed: false, reason: "missing-record" };
  if (current.version !== expectVersion) {
    return { ok: false, removed: false, reason: "version-guard" };
  }
  try {
    backend.removeItem(pendingBoardStorageKey(boardId));
    return { ok: true, removed: true };
  } catch (err) {
    return {
      ok: false,
      removed: false,
      reason: "storage-failure",
      error: "板面恢复记录删除失败：" + ((err as Error)?.message || "原因未知"),
    };
  }
}
